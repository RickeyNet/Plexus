"""What a vSphere collection puts in the virtualization records
(``netcontrol.integrations.vsphere.records`` and
``netcontrol.routes.virtualization.sync_vsphere_virtual_machines``).

Every inventory is the invented one of ``netcontrol.integrations.vsphere.sample``,
changed by the test where it says so; no server is asked.

  * the mapping     - status, sizes, addresses, interfaces, host matching
  * a first sync    - clusters, machines with their values and interfaces
  * the sync rules  - a second sync changes nothing; a person's edit is
                      kept; a machine that is gone is set offline, never
                      deleted, and only after a complete read
  * identity        - a machine moved to another host, two machines with
                      one name, two machines with one identity
  * hosts           - an inventory host is linked, never added; a link is
                      written once
  * the routes      - a stored collection runs the sync; deleting the
                      source keeps the machines
"""

from __future__ import annotations

import copy

import pytest
import routes.database as db
from netcontrol.integrations.vsphere import records, sample
from netcontrol.routes.virtualization import (
    VSPHERE_SYNC_USER,
    sync_cloud_virtual_machines,
    sync_vsphere_virtual_machines,
)
from netcontrol.virtualization import NAME_MAX

from test_meraki_topology import api  # noqa: F401 - the fixture is used by name

PROD = "ClusterComputeResource:domain-c10"
LAB = "ComputeResource:domain-s30"
PROD_HOST_1 = "HostSystem:host-21"
PROD_HOST_2 = "HostSystem:host-22"
LAB_HOST = "HostSystem:host-32"
API = "/api/virtualization"


def _inventory() -> dict:
    return copy.deepcopy(sample.build_sample_raw())


def _machine(inventory: dict, name: str) -> dict:
    return next(vm for vm in inventory["virtual_machines"] if vm["name"] == name)


async def _source(name: str = "Lab vCenter") -> dict:
    org = await db.create_meraki_org(name, provider="vsphere", base_url=sample.VCENTER_URL)
    assert org is not None
    return org


async def _inventory_host(name: str, ip: str, group: str | None = None) -> int:
    group_id = await db.create_group(group or f"grp-{name}")
    return int(await db.add_host(int(group_id), name, ip, "linux"))


async def _machines(source_id: int) -> dict[str, dict]:
    """The stored machines of the source, by name."""
    return {str(v["name"]): v for v in await db.list_source_virtual_machines(source_id)}


async def _clusters(source_id: int) -> dict[str, dict]:
    """The stored clusters of the source, by the source's reference."""
    return {str(c["source_uid"]): c for c in await db.list_source_clusters(source_id)}


async def _members(cluster_id: int) -> dict[int, str]:
    """host id -> who added it, for the member hosts of a cluster."""
    return {int(h["id"]): str(h["added_by"]) for h in await db.list_cluster_hosts(cluster_id)}


async def _everything(source_id: int) -> list:
    """Every stored row the sync can write, for a before and after comparison."""
    machines = await db.list_source_virtual_machines(source_id)
    interfaces = [await db.list_vm_interfaces(int(v["id"])) for v in machines]
    return [
        await db.list_source_clusters(source_id),
        machines,
        interfaces,
        await db.list_cluster_host_links(),
        await db.list_source_host_links(source_id),
    ]


# ── The mapping ──────────────────────────────────────────────────────────────


def test_a_running_machine_gives_its_sizes_addresses_and_interfaces():
    record = records.vm_record(_machine(_inventory(), "web-01"))
    assert record["name"] == "web-01" and record["status"] == "active"
    assert record["values"] == {
        "vcpus": 4,
        "memory_mb": 8192,
        # 150323855360 bytes are 140 GiB exactly.
        "disk_gb": 140,
        "platform": "Ubuntu Linux (64-bit)",
        "primary_ip4": "192.0.2.21",
        "primary_ip6": "2001:db8:10::21",
    }
    assert record["interfaces"] == [
        {"name": "vnic-4000", "mac_address": "02:00:5e:20:01:01", "addresses": ["192.0.2.21/24", "2001:db8:10::21/64"]},
        {"name": "vnic-4001", "mac_address": "02:00:5e:20:01:02", "addresses": []},
    ]


def test_what_was_not_read_is_unknown_and_never_a_zero_or_an_empty_value():
    off = records.vm_record(_machine(_inventory(), "batch-01"))
    # Powered off: no guest reports addresses, so none is named.
    assert off["status"] == "offline"
    assert "primary_ip4" not in off["values"] and "primary_ip6" not in off["values"]
    assert off["interfaces"] == [{"name": "vnic-4000", "mac_address": "02:00:5e:20:03:01", "addresses": None}]

    bare = records.vm_record({"instance_uuid": "50210A11-0000-4000-8000-0000000000AA", "name": " "})
    assert bare["name"] == "50210a11-0000-4000-8000-0000000000aa"
    assert bare["status"] is None and bare["values"] == {} and bare["interfaces"] is None

    out_of_range = records.vm_record({"vcpus": -1, "memory_mb": True, "disk_bytes": "big", "nics": []})
    assert out_of_range["values"] == {} and out_of_range["interfaces"] == []


def test_the_saved_status_follows_the_power_state_of_a_connected_machine():
    assert records.vm_status({"power_state": "poweredOn", "connection_state": "connected"}) == "active"
    assert records.vm_status({"power_state": "poweredOn", "connection_state": None}) == "active"
    assert records.vm_status({"power_state": "poweredOff", "connection_state": "connected"}) == "offline"
    assert records.vm_status({"power_state": "suspended", "connection_state": "connected"}) == "offline"
    for lost in ("disconnected", "orphaned", "inaccessible", "invalid"):
        assert records.vm_status({"power_state": "poweredOff", "connection_state": lost}) is None
    assert records.vm_status({"power_state": None, "connection_state": "connected"}) is None
    assert records.vm_status({"power_state": "resetting", "connection_state": "connected"}) is None


def test_disk_is_whole_gib_rounded_up_once():
    assert records.disk_gb(0) == 0
    assert records.disk_gb(1) == 1
    assert records.disk_gb(2**30) == 1
    assert records.disk_gb(2**30 + 1) == 2
    assert records.disk_gb(None) is None and records.disk_gb(-5) is None and records.disk_gb(True) is None
    assert records.disk_gb(2**70) is None


def test_adapters_that_cannot_be_told_apart_leave_the_interfaces_unknown():
    nic = {"key": 4000, "mac": "02:00:5e:20:01:01", "connected": True, "addresses": []}
    assert records.vm_interfaces({"nics": None}) is None
    assert records.vm_interfaces({"nics": [nic, dict(nic)]}) is None
    assert records.vm_interfaces({"nics": [{**nic, "key": None}]}) is None
    assert records.vm_interfaces({"nics": ["not an adapter"]}) is None
    told = records.vm_interfaces(
        {
            "tools_running": True,
            "nics": [{**nic, "mac": None, "addresses": ["192.0.2.9/24", "192.0.2.9/24", "not an address"]}],
        }
    )
    assert told == [{"name": "vnic-4000", "mac_address": "", "addresses": ["192.0.2.9/24"]}]


def test_the_primary_addresses_are_the_guests_own_first_and_no_link_local_ipv6():
    vm = {
        "tools_running": True,
        "ip_address": "192.0.2.50",
        "nics": [{"key": 4000, "mac": None, "addresses": ["192.0.2.7/24", "fe80::1/64", "2001:db8::7/64"]}],
    }
    values = records.vm_record(vm)["values"]
    assert values["primary_ip4"] == "192.0.2.50" and values["primary_ip6"] == "2001:db8::7"
    # Tools run but report no address at all: nothing is said about the addresses.
    assert "primary_ip4" not in records.vm_record({"tools_running": True, "ip_address": None, "nics": []})["values"]
    # Only an IPv4 address is reported: the machine has no IPv6 one.
    only4 = records.vm_record({"tools_running": True, "ip_address": "192.0.2.50", "nics": []})["values"]
    assert only4["primary_ip4"] == "192.0.2.50" and only4["primary_ip6"] == ""


def test_an_inventory_host_is_matched_by_name_or_address_and_only_when_one_fits():
    hosts = [
        {"id": 1, "hostname": "ESX-01.example.com", "ip_address": "192.0.2.11"},
        {"id": 2, "hostname": "esx-02", "ip_address": "192.0.2.12"},
        {"id": 3, "hostname": "twin.example.com", "ip_address": "192.0.2.13"},
        {"id": 4, "hostname": "twin.example.com", "ip_address": "192.0.2.14"},
        {"id": 5, "hostname": "192.0.2.15", "ip_address": "192.0.2.15"},
    ]
    assert records.match_inventory_host("esx-01.example.com", hosts) == 1
    assert records.match_inventory_host("esx-01", hosts) == 1
    assert records.match_inventory_host("esx-02.example.com", hosts) == 2
    assert records.match_inventory_host("192.0.2.12", hosts) == 2
    assert records.match_inventory_host("192.0.2.15", hosts) == 5
    # Two inventory hosts fit: neither is taken.
    assert records.match_inventory_host("twin.example.com", hosts) is None
    assert records.match_inventory_host("twin", hosts) is None
    # Two full names that differ are two hosts, whatever their first label.
    assert records.match_inventory_host("esx-01.example.net", hosts) is None
    # An address is never read as a name with labels.
    assert records.match_inventory_host("192.0.2.99", hosts) is None
    assert records.match_inventory_host("", hosts) is None and records.match_inventory_host(None, hosts) is None


def test_names_and_identities():
    assert records.vm_uid({"instance_uuid": " 50210A11-AAAA "}) == "50210a11-aaaa"
    assert records.vm_uid({}) == ""
    same = [{"instance_uuid": "a"}, {"instance_uuid": "A"}, {"instance_uuid": "b"}, {"instance_uuid": None}]
    assert records.duplicate_uids(same) == {"a"}
    assert records.suffixed("web-01", "50210a11") == "web-01 (50210a11)"
    long = records.suffixed("x" * 200, "Lab vCenter")
    assert len(long) == NAME_MAX and long.endswith(" (Lab vCenter)")
    assert records.cluster_name({"ref": PROD, "name": " prod-cluster "}) == "prod-cluster"
    assert records.cluster_name({"ref": PROD, "name": None}) == "domain-c10"


# ── A first sync ─────────────────────────────────────────────────────────────


async def test_a_collection_appears_as_clusters_and_machines():
    await db.init_db()
    source = await _source()
    summary = await sync_vsphere_virtual_machines(source, _inventory())
    assert summary["clusters_created"] == 2 and summary["created"] == 4
    assert summary["failed"] == 0 and summary["skipped"] == 0 and summary["offline"] == 0

    clusters = await _clusters(source["id"])
    assert set(clusters) == {PROD, LAB}
    assert clusters[PROD]["name"] == "prod-cluster" and clusters[LAB]["name"] == "esx-lab-01.example.com"
    for cluster in clusters.values():
        assert cluster["origin"] == "discovered" and cluster["cloud_key"] == ""
        shown = await db.get_cluster(int(cluster["id"]))
        assert shown["cluster_type_name"] == records.CLUSTER_TYPE

    machines = await _machines(source["id"])
    assert set(machines) == {"web-01", "db-01", "batch-01", "lab-01"}
    web = machines["web-01"]
    assert web["origin"] == "discovered" and web["status"] == "active"
    assert web["cluster_id"] == clusters[PROD]["id"] and machines["lab-01"]["cluster_id"] == clusters[LAB]["id"]
    assert (web["vcpus"], web["memory_mb"], web["disk_gb"]) == (4, 8192, 140)
    assert web["platform"] == "Ubuntu Linux (64-bit)"
    assert web["primary_ip4"] == "192.0.2.21" and web["primary_ip6"] == "2001:db8:10::21"
    assert web["source_uid"] == "50210a11-1111-4aaa-8aaa-000000000101"
    # The cloud columns stay empty: they belong to the cloud sync.
    assert web["cloud_resource_uid"] == "" and web["cloud_account_id"] is None and web["cloud_resource_id"] is None
    assert machines["batch-01"]["status"] == "offline" and machines["batch-01"]["primary_ip4"] == ""
    assert machines["db-01"]["disk_gb"] == 200 and machines["lab-01"]["disk_gb"] == 30

    interfaces = {i["name"]: i for i in await db.list_vm_interfaces(int(web["id"]))}
    assert set(interfaces) == {"vnic-4000", "vnic-4001"}
    assert interfaces["vnic-4000"]["mac_address"] == "02:00:5e:20:01:01"
    assert sorted(interfaces["vnic-4000"]["addresses"]) == ["192.0.2.21/24", "2001:db8:10::21/64"]
    assert interfaces["vnic-4001"]["addresses"] == []

    # A full cloud sync does not take them for the machines of a deleted cloud account.
    assert (await sync_cloud_virtual_machines())["offline"] == 0
    assert (await db.get_virtual_machine(int(web["id"])))["status"] == "active"


async def test_a_single_esxi_host_is_a_cluster_of_its_own():
    await db.init_db()
    source = await _source("Solo host")
    inventory = copy.deepcopy(sample.build_sample_raw("esxi"))
    summary = await sync_vsphere_virtual_machines(source, inventory)
    assert summary["clusters_created"] == 1 and summary["created"] == len(inventory["virtual_machines"])
    (cluster,) = (await _clusters(source["id"])).values()
    assert cluster["name"] == "esx-solo.example.com" and "Standalone host" in cluster["description"]


# ── The rules of the cloud sync ──────────────────────────────────────────────


async def test_a_second_sync_with_nothing_new_changes_nothing():
    await db.init_db()
    source = await _source()
    await _inventory_host("esx-prod-01.example.com", "192.0.2.201")
    await sync_vsphere_virtual_machines(source, _inventory())
    before = await _everything(source["id"])
    machines_before = len(await db.list_virtual_machines())

    second = await sync_vsphere_virtual_machines(source, _inventory())
    assert second["unchanged"] == 4
    for count in ("clusters_created", "hosts_linked", "hosts_unlinked", "created", "updated", "offline", "skipped"):
        assert second[count] == 0, count
    assert second["failed"] == 0 and second["kept_manual"] == 0
    # Not a row, a name, an interface, an address or a time stamp moved.
    assert await _everything(source["id"]) == before
    assert len(await db.list_virtual_machines()) == machines_before


async def test_a_machine_a_person_edited_is_never_overwritten():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    web = (await _machines(source["id"]))["web-01"]
    # What the edit route does: the values and the origin together.
    await db.update_virtual_machine(
        int(web["id"]), {"name": "renamed", "vcpus": 2, "status": "planned", "origin": "manual"}, "admin"
    )
    interface = (await db.list_vm_interfaces(int(web["id"])))[0]
    await db.update_vm_interface(int(interface["id"]), {"description": "uplink"}, ["192.0.2.99/24"], user="admin")

    changed = _inventory()
    machine = _machine(changed, "web-01")
    machine.update(vcpus=16, memory_mb=65536, power_state="poweredOff", host=LAB_HOST, cluster=LAB, name="web-01-new")
    machine["nics"] = []
    third = await sync_vsphere_virtual_machines(source, changed)
    assert third["kept_manual"] == 1 and third["created"] == 0
    kept = await db.get_virtual_machine(int(web["id"]))
    assert (kept["name"], kept["vcpus"], kept["memory_mb"], kept["status"]) == ("renamed", 2, 8192, "planned")
    assert kept["cluster_id"] == web["cluster_id"] and kept["origin"] == "manual"
    assert kept["current_host"] == web["current_host"]
    stored = {i["name"]: i for i in await db.list_vm_interfaces(int(web["id"]))}
    assert set(stored) == {"vnic-4000", "vnic-4001"}
    assert stored[interface["name"]]["description"] == "uplink"
    assert stored[interface["name"]]["addresses"] == ["192.0.2.99/24"]

    # Gone from vCenter: a machine a person owns keeps its status too.
    changed["virtual_machines"] = [vm for vm in changed["virtual_machines"] if vm is not machine]
    fourth = await sync_vsphere_virtual_machines(source, changed)
    assert fourth["offline"] == 0
    assert (await db.get_virtual_machine(int(web["id"])))["status"] == "planned"


async def test_a_cluster_a_person_changed_is_found_again_and_left_alone():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    cluster = (await _clusters(source["id"]))[PROD]
    await db.update_cluster(int(cluster["id"]), {"name": "Production", "description": "mine"}, user="admin")

    renamed_in_vcenter = _inventory()
    renamed_in_vcenter["clusters"][0]["name"] = "prod-cluster-renamed"
    again = await sync_vsphere_virtual_machines(source, renamed_in_vcenter)
    assert again["clusters_created"] == 0 and again["unchanged"] == 4
    kept = (await _clusters(source["id"]))[PROD]
    assert kept["id"] == cluster["id"] and kept["name"] == "Production" and kept["description"] == "mine"
    assert len(await db.list_clusters()) == 2


async def test_a_machine_that_is_gone_is_set_offline_and_not_deleted():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    web = (await _machines(source["id"]))["web-01"]

    without = _inventory()
    without["virtual_machines"] = [vm for vm in without["virtual_machines"] if vm["name"] != "web-01"]
    gone = await sync_vsphere_virtual_machines(source, without)
    assert gone["offline"] == 1 and gone["unchanged"] == 3
    vanished = await db.get_virtual_machine(int(web["id"]))
    assert vanished is not None and vanished["status"] == "offline"
    # Its values and interfaces are kept as they were last read.
    assert (vanished["vcpus"], vanished["primary_ip4"]) == (4, "192.0.2.21")
    assert len(await db.list_vm_interfaces(int(web["id"]))) == 2
    assert len(await db.list_source_virtual_machines(source["id"])) == 4

    # Still gone: nothing changes a second time.
    assert (await sync_vsphere_virtual_machines(source, without))["offline"] == 0

    # It comes back: the same record, active again.
    back = await sync_vsphere_virtual_machines(source, _inventory())
    assert back["updated"] == 1 and back["created"] == 0
    assert (await db.get_virtual_machine(int(web["id"])))["status"] == "active"


async def test_a_read_that_failed_is_not_a_removal():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    before = await _everything(source["id"])

    # The machines could not be read at all: the list is empty and marked incomplete.
    failed = _inventory()
    failed["virtual_machines"] = []
    failed["complete_lists"]["virtual_machines"] = False
    summary = await sync_vsphere_virtual_machines(source, failed)
    assert summary["offline"] == 0 and summary["updated"] == 0
    assert await _everything(source["id"]) == before

    # A result that says nothing about completeness is not complete either.
    failed.pop("complete_lists")
    assert (await sync_vsphere_virtual_machines(source, failed))["offline"] == 0

    # The clusters and hosts could not be read: the machines stay where they are.
    unplaced = _inventory()
    unplaced["clusters"], unplaced["hosts"] = [], []
    for vm in unplaced["virtual_machines"]:
        vm["cluster"] = None
    summary = await sync_vsphere_virtual_machines(source, unplaced)
    assert summary["unchanged"] == 4 and summary["skipped"] == 0
    assert await _everything(source["id"]) == before


async def test_a_value_that_did_not_come_back_keeps_the_stored_one():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    web = (await _machines(source["id"]))["web-01"]

    partial = _inventory()
    machine = _machine(partial, "web-01")
    machine.update(
        host=None,
        vcpus=None,
        memory_mb=None,
        disk_bytes=None,
        nics=None,
        guest_os=None,
        ip_address=None,
        tools_running=False,
        power_state=None,
        connection_state="disconnected",
    )
    summary = await sync_vsphere_virtual_machines(source, partial)
    assert summary["unchanged"] == 4 and summary["updated"] == 0
    kept = await db.get_virtual_machine(int(web["id"]))
    for key in ("current_host", "status", "vcpus", "memory_mb", "disk_gb", "platform", "primary_ip4", "primary_ip6"):
        assert kept[key] == web[key], key
    assert len(await db.list_vm_interfaces(int(web["id"]))) == 2

    # The tools stopped: the adapters are still read, their addresses are not, and stay.
    stopped = _inventory()
    machine = _machine(stopped, "web-01")
    machine.update(tools_running=False, ip_address=None)
    for nic in machine["nics"]:
        nic["addresses"] = []
    assert (await sync_vsphere_virtual_machines(source, stopped))["unchanged"] == 4
    interfaces = {i["name"]: i for i in await db.list_vm_interfaces(int(web["id"]))}
    assert sorted(interfaces["vnic-4000"]["addresses"]) == ["192.0.2.21/24", "2001:db8:10::21/64"]


async def test_what_changed_on_the_server_is_written_to_a_discovered_machine():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    web = (await _machines(source["id"]))["web-01"]

    grown = _inventory()
    machine = _machine(grown, "web-01")
    machine.update(vcpus=8, memory_mb=16384, disk_bytes=150323855360 + 1, name="web-01-renamed")
    machine["nics"] = [
        {"key": 4000, "mac": "02:00:5e:20:01:01", "connected": True, "addresses": ["192.0.2.31/24"]},
        {"key": 4002, "mac": "02:00:5e:20:01:03", "connected": True, "addresses": []},
    ]
    machine["ip_address"] = "192.0.2.31"
    summary = await sync_vsphere_virtual_machines(source, grown)
    assert summary["updated"] == 1 and summary["unchanged"] == 3
    now = await db.get_virtual_machine(int(web["id"]))
    assert (now["name"], now["vcpus"], now["memory_mb"], now["disk_gb"]) == ("web-01-renamed", 8, 16384, 141)
    assert now["primary_ip4"] == "192.0.2.31" and now["primary_ip6"] == "" and now["updated_by"] == VSPHERE_SYNC_USER
    interfaces = {i["name"]: i for i in await db.list_vm_interfaces(int(web["id"]))}
    assert set(interfaces) == {"vnic-4000", "vnic-4002"}
    assert interfaces["vnic-4000"]["addresses"] == ["192.0.2.31/24"]

    # Only an address moved: the machine counts as updated, its own row is not written.
    moved = copy.deepcopy(grown)
    _machine(moved, "web-01-renamed")["nics"][1]["addresses"] = ["192.0.2.32/24"]
    assert (await sync_vsphere_virtual_machines(source, moved))["updated"] == 1
    assert (await sync_vsphere_virtual_machines(source, moved))["updated"] == 0


# ── Identity ─────────────────────────────────────────────────────────────────


async def test_a_machine_moved_to_another_host_stays_one_record():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    clusters = await _clusters(source["id"])
    web = (await _machines(source["id"]))["web-01"]
    assert web["current_host"] == "esx-prod-01.example.com"

    # Only the host changed: update the same record once, even without an inventory link.
    same_cluster = _inventory()
    _machine(same_cluster, "web-01")["host"] = PROD_HOST_2
    summary = await sync_vsphere_virtual_machines(source, same_cluster)
    assert summary["updated"] == 1 and summary["unchanged"] == 3
    assert summary["created"] == 0 and summary["offline"] == 0
    moved = await db.get_virtual_machine(int(web["id"]))
    assert moved["cluster_id"] == web["cluster_id"] and moved["current_host"] == "esx-prod-02.example.com"
    assert (await sync_vsphere_virtual_machines(source, same_cluster))["unchanged"] == 4

    # To a host of another cluster: the same record, in that cluster.
    other_cluster = _inventory()
    _machine(other_cluster, "web-01").update(host=LAB_HOST, cluster=LAB)
    summary = await sync_vsphere_virtual_machines(source, other_cluster)
    assert summary["updated"] == 1 and summary["created"] == 0 and summary["offline"] == 0
    machines = await _machines(source["id"])
    assert len(machines) == 4
    moved = machines["web-01"]
    assert moved["id"] == web["id"] and moved["cluster_id"] == clusters[LAB]["id"]
    assert moved["current_host"] == "esx-lab-01.example.com"
    assert moved["status"] == "active" and moved["source_uid"] == web["source_uid"]
    assert len(await db.list_vm_interfaces(int(web["id"]))) == 2

    # vCenter gave it a new reference on the way (a re-registration): still the same machine.
    _machine(other_cluster, "web-01")["ref"] = "VirtualMachine:vm-901"
    assert (await sync_vsphere_virtual_machines(source, other_cluster))["unchanged"] == 4

    # Host and resource pool disagree while it moves: it waits where it is.
    _machine(other_cluster, "web-01").update(host=PROD_HOST_1, cluster=None, placement_conflict=True)
    assert (await sync_vsphere_virtual_machines(source, other_cluster))["unchanged"] == 4
    kept = await db.get_virtual_machine(int(web["id"]))
    assert kept["cluster_id"] == clusters[LAB]["id"] and kept["current_host"] == moved["current_host"]

    # Only the pool places it back in the first cluster. The old host no longer applies.
    _machine(other_cluster, "web-01").update(host=None, cluster=PROD, placement_conflict=False)
    await sync_vsphere_virtual_machines(source, other_cluster)
    returned = await db.get_virtual_machine(int(web["id"]))
    assert returned["cluster_id"] == web["cluster_id"] and returned["current_host"] is None


async def test_two_machines_with_one_name_are_two_records():
    await db.init_db()
    source = await _source()
    inventory = _inventory()
    twin = copy.deepcopy(_machine(inventory, "web-01"))
    twin.update(ref="VirtualMachine:vm-201", instance_uuid="50210A11-2222-4bbb-8bbb-000000000201", vcpus=2)
    # Listed first: the names do not depend on the order of the read.
    inventory["virtual_machines"].insert(0, twin)

    first = await sync_vsphere_virtual_machines(source, inventory)
    assert first["created"] == 5 and first["skipped"] == 0
    machines = await _machines(source["id"])
    assert {"web-01", "web-01 (50210a11)"} <= set(machines) and len(machines) == 5
    # The lower identity keeps the bare name, on every run.
    assert machines["web-01"]["source_uid"] == "50210a11-1111-4aaa-8aaa-000000000101"
    assert machines["web-01 (50210a11)"]["source_uid"] == "50210a11-2222-4bbb-8bbb-000000000201"
    assert machines["web-01"]["vcpus"] == 4 and machines["web-01 (50210a11)"]["vcpus"] == 2
    assert machines["web-01"]["cluster_id"] == machines["web-01 (50210a11)"]["cluster_id"]

    before = await _everything(source["id"])
    inventory["virtual_machines"].reverse()
    second = await sync_vsphere_virtual_machines(source, inventory)
    assert second["unchanged"] == 5 and second["updated"] == 0
    assert await _everything(source["id"]) == before

    # One of the two is gone: the other one is not taken for it.
    inventory["virtual_machines"] = [vm for vm in inventory["virtual_machines"] if vm is not twin]
    third = await sync_vsphere_virtual_machines(source, inventory)
    assert third["offline"] == 1
    assert (await db.get_virtual_machine(int(machines["web-01 (50210a11)"]["id"])))["status"] == "offline"
    assert (await db.get_virtual_machine(int(machines["web-01"]["id"])))["status"] == "active"

    # A machine a person added by hand under the name is not adopted.
    await db.create_virtual_machine({"name": "lab-02", "cluster_id": machines["lab-01"]["cluster_id"]}, user="admin")
    newcomer = copy.deepcopy(_machine(inventory, "lab-01"))
    newcomer.update(ref="VirtualMachine:vm-301", instance_uuid="50210a11-3333-4ccc-8ccc-000000000301", name="lab-02")
    inventory["virtual_machines"].append(newcomer)
    assert (await sync_vsphere_virtual_machines(source, inventory))["created"] == 1
    lab = [v for v in await db.list_virtual_machines() if v["name"].startswith("lab-02")]
    assert {v["name"]: v["origin"] for v in lab} == {"lab-02": "manual", "lab-02 (50210a11)": "discovered"}


@pytest.mark.parametrize("name", ["web-01", "x" * NAME_MAX])
async def test_three_machines_with_one_name_and_uuid_prefix_are_three_records(name):
    await db.init_db()
    source = await _source()
    inventory = _inventory()
    machines = [vm for vm in inventory["virtual_machines"] if vm["cluster"] == PROD]
    inventory["virtual_machines"] = machines
    for vm in machines:
        vm["name"] = name
    uids = sorted(vm["instance_uuid"] for vm in machines)
    assert {uid[:8] for uid in uids} == {"50210a11"}

    first = await sync_vsphere_virtual_machines(source, inventory)
    assert first["created"] == 3 and first["skipped"] == 0 and first["failed"] == 0
    stored = await _machines(source["id"])
    assert {key: vm["source_uid"] for key, vm in stored.items()} == {
        name: uids[0],
        records.suffixed(name, "50210a11"): uids[1],
        records.suffixed(name, uids[2]): uids[2],
    }

    machines.reverse()
    second = await sync_vsphere_virtual_machines(source, inventory)
    assert second["unchanged"] == 3 and second["skipped"] == 0
    assert await _machines(source["id"]) == stored


async def test_machines_that_cannot_be_told_apart_or_placed_are_not_written():
    await db.init_db()
    source = await _source()
    await sync_vsphere_virtual_machines(source, _inventory())
    web = (await _machines(source["id"]))["web-01"]

    inventory = _inventory()
    clone = copy.deepcopy(_machine(inventory, "web-01"))
    clone.update(ref="VirtualMachine:vm-202", name="web-01-clone", vcpus=32)
    nameless = copy.deepcopy(_machine(inventory, "db-01"))
    nameless.update(ref="VirtualMachine:vm-203", instance_uuid=None, name="no-identity")
    unplaced = copy.deepcopy(_machine(inventory, "db-01"))
    unplaced.update(ref="VirtualMachine:vm-204", instance_uuid="50210a11-4444-4ddd-8ddd-000000000204", cluster=None)
    stateless = copy.deepcopy(_machine(inventory, "db-01"))
    stateless.update(
        ref="VirtualMachine:vm-205", instance_uuid="50210a11-5555-4eee-8eee-000000000205", power_state=None
    )
    inventory["virtual_machines"] += [clone, nameless, unplaced, stateless, "not a machine"]

    summary = await sync_vsphere_virtual_machines(source, inventory)
    # Both carriers of the shared identity, and the three others.
    assert summary["skipped"] == 5 and summary["created"] == 0 and summary["failed"] == 0
    assert summary["unchanged"] == 3 and summary["offline"] == 0
    machines = await _machines(source["id"])
    assert len(machines) == 4
    # The record with the shared identity is neither rewritten nor taken for gone.
    kept = await db.get_virtual_machine(int(web["id"]))
    assert (kept["name"], kept["vcpus"], kept["status"]) == ("web-01", 4, "active")

    # Once it has a state and a place, the machine is added.
    stateless["power_state"] = "poweredOff"
    unplaced["cluster"] = LAB
    summary = await sync_vsphere_virtual_machines(source, inventory)
    assert summary["created"] == 2 and summary["skipped"] == 3


async def test_two_sources_and_taken_names_do_not_mix():
    await db.init_db()
    type_id = int((await db.create_cluster_type(name="Hand made", user="admin"))["id"])
    mine = await db.create_cluster({"name": "prod-cluster", "cluster_type_id": type_id}, user="admin")
    first, second = await _source("Lab vCenter"), await _source("Other vCenter")

    one = await sync_vsphere_virtual_machines(first, _inventory())
    two = await sync_vsphere_virtual_machines(second, _inventory())
    assert one["clusters_created"] == 2 and two["clusters_created"] == 2
    assert one["created"] == 4 and two["created"] == 4

    # The person's cluster is not taken over; each source gets its own.
    assert (await db.get_cluster(int(mine["id"])))["origin"] == "manual"
    assert (await db.get_cluster(int(mine["id"])))["vm_count"] == 0
    first_clusters, second_clusters = await _clusters(first["id"]), await _clusters(second["id"])
    assert first_clusters[PROD]["name"] == "prod-cluster (Lab vCenter)"
    assert second_clusters[PROD]["name"] == "prod-cluster (Other vCenter)"
    assert first_clusters[LAB]["name"] == "esx-lab-01.example.com"
    assert second_clusters[LAB]["name"] == "esx-lab-01.example.com (Other vCenter)"
    # One cluster type for both, found again and not made twice.
    types = [t for t in await db.list_cluster_types() if t["name"] == records.CLUSTER_TYPE]
    assert len(types) == 1

    # The same identities under two sources are eight machines.
    assert len(await db.list_source_virtual_machines(first["id"])) == 4
    assert len(await db.list_source_virtual_machines(second["id"])) == 4
    # A machine gone from one source is not gone from the other.
    without = _inventory()
    without["virtual_machines"] = without["virtual_machines"][1:]
    assert (await sync_vsphere_virtual_machines(first, without))["offline"] == 1
    assert all(v["status"] != "offline" or v["name"] == "batch-01" for v in (await _machines(second["id"])).values())

    # A third same-named cluster in one source is told apart by its reference.
    third = _inventory()
    third["clusters"].append({**third["clusters"][0], "ref": "ClusterComputeResource:domain-c77", "hosts": []})
    assert (await sync_vsphere_virtual_machines(first, third))["clusters_created"] == 1
    assert (await _clusters(first["id"]))["ClusterComputeResource:domain-c77"]["name"] == (
        "prod-cluster (Lab vCenter domain-c77)"
    )


# ── Hosts ────────────────────────────────────────────────────────────────────


async def test_a_host_in_the_inventory_is_linked_and_not_added_twice():
    await db.init_db()
    source = await _source()
    full = await _inventory_host("esx-prod-01.example.com", "192.0.2.201")
    short = await _inventory_host("ESX-PROD-02", "192.0.2.202")
    hosts_before = len(await db.get_all_hosts())

    first = await sync_vsphere_virtual_machines(source, _inventory())
    assert first["hosts_linked"] == 2 and first["hosts_unlinked"] == 0
    clusters = await _clusters(source["id"])
    assert await _members(int(clusters[PROD]["id"])) == {full: VSPHERE_SYNC_USER, short: VSPHERE_SYNC_USER}
    # The lab host is not an inventory host: it is neither linked nor added.
    assert await _members(int(clusters[LAB]["id"])) == {}
    assert len(await db.get_all_hosts()) == hosts_before

    second = await sync_vsphere_virtual_machines(source, _inventory())
    assert second["hosts_linked"] == 0 and second["hosts_unlinked"] == 0
    assert len(await _members(int(clusters[PROD]["id"]))) == 2
    assert len(await db.get_all_hosts()) == hosts_before

    # The lab host is added to the inventory later: the next collection links it.
    lab = await _inventory_host("esx-lab-01.example.com", "192.0.2.203")
    third = await sync_vsphere_virtual_machines(source, _inventory())
    assert third["hosts_linked"] == 1
    assert await _members(int(clusters[LAB]["id"])) == {lab: VSPHERE_SYNC_USER}
    assert len(await db.get_all_hosts()) == hosts_before + 1


async def test_a_host_that_two_inventory_hosts_could_be_is_not_linked():
    await db.init_db()
    source = await _source()
    await _inventory_host("esx-prod-01.example.com", "192.0.2.201", "site-a")
    await _inventory_host("esx-prod-01.example.com", "192.0.2.211", "site-b")
    summary = await sync_vsphere_virtual_machines(source, _inventory())
    assert summary["hosts_linked"] == 0
    assert await db.list_cluster_host_links() == []


async def test_a_host_link_is_written_once_and_a_persons_change_to_it_stays():
    await db.init_db()
    source = await _source()
    one = await _inventory_host("esx-prod-01.example.com", "192.0.2.201")
    two = await _inventory_host("esx-prod-02.example.com", "192.0.2.202")
    await sync_vsphere_virtual_machines(source, _inventory())
    clusters = await _clusters(source["id"])
    prod, lab = int(clusters[PROD]["id"]), int(clusters[LAB]["id"])

    # A person removes a link the sync made: it is not put back.
    assert await db.remove_cluster_host(prod, one)
    again = await sync_vsphere_virtual_machines(source, _inventory())
    assert again["hosts_linked"] == 0
    assert await _members(prod) == {two: VSPHERE_SYNC_USER}

    # The host moves to another cluster in vCenter: the link the sync made follows it.
    moved = _inventory()
    host = next(h for h in moved["hosts"] if h["ref"] == PROD_HOST_2)
    host["cluster"] = LAB
    summary = await sync_vsphere_virtual_machines(source, moved)
    assert summary["hosts_unlinked"] == 1 and summary["hosts_linked"] == 1
    assert await _members(prod) == {} and await _members(lab) == {two: VSPHERE_SYNC_USER}
    assert (await sync_vsphere_virtual_machines(source, moved))["hosts_linked"] == 0

    # A link a person added is never taken away, and the sync does not claim it.
    assert await db.remove_cluster_host(lab, two)
    assert await db.add_cluster_host(lab, two, user="admin")
    back = await sync_vsphere_virtual_machines(source, _inventory())
    assert back["hosts_unlinked"] == 0 and back["hosts_linked"] == 1
    assert await _members(lab) == {two: "admin"} and await _members(prod) == {two: VSPHERE_SYNC_USER}

    # A host the source no longer reports keeps its membership.
    fewer = _inventory()
    fewer["hosts"] = [h for h in fewer["hosts"] if h["ref"] != PROD_HOST_2]
    await sync_vsphere_virtual_machines(source, fewer)
    assert await _members(prod) == {two: VSPHERE_SYNC_USER}


# ── The routes ───────────────────────────────────────────────────────────────


def test_api_vm_list_follows_a_move_within_one_cluster(api, monkeypatch):  # noqa: F811
    def sync_and_list():
        response = api.post("/api/sources/sample?provider=vsphere")
        assert response.status_code == 201, response.text
        return api.get(f"{API}/virtual-machines").json()

    before = _machine(sync_and_list(), "web-01")
    assert before["current_host"] == "esx-prod-01.example.com"

    moved = _inventory()
    _machine(moved, "web-01")["host"] = PROD_HOST_2
    monkeypatch.setattr("netcontrol.routes.meraki_topology.build_vsphere_sample_raw", lambda: moved)
    after = sync_and_list()["virtual_machines"]
    assert len(after) == 4
    web = next(vm for vm in after if vm["id"] == before["id"])
    assert web["cluster_id"] == before["cluster_id"] and web["current_host"] == "esx-prod-02.example.com"


def test_api_a_stored_collection_runs_the_sync_and_a_deleted_source_keeps_its_machines(api):  # noqa: F811
    built = api.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    org_ref = built.json()["org_ref"]
    listed = api.get(f"{API}/virtual-machines?origin=discovered").json()["virtual_machines"]
    assert {vm["name"] for vm in listed} == {"web-01", "db-01", "batch-01", "lab-01"}
    assert all(vm["source_id"] == org_ref and vm["cluster_type_name"] == records.CLUSTER_TYPE for vm in listed)
    web = next(vm for vm in listed if vm["name"] == "web-01")
    assert (web["vcpus"], web["memory_mb"], web["disk_gb"], web["status"]) == (4, 8192, 140, "active")
    names = {c["name"] for c in api.get(f"{API}/clusters").json()["clusters"]}
    assert names == {"prod-cluster", "esx-lab-01.example.com"}

    # An edit through the API makes the machine manual; the next collection keeps it.
    edited = api.put(f"{API}/virtual-machines/{web['id']}", json={"name": "web-01-mine", "vcpus": 1})
    assert edited.status_code == 200, edited.text
    assert edited.json()["origin"] == "manual"
    # So does a change to one of its interfaces.
    db_vm = next(vm for vm in listed if vm["name"] == "db-01")
    interface = api.get(f"{API}/virtual-machines/{db_vm['id']}/interfaces").json()["interfaces"][0]
    changed = api.put(
        f"{API}/virtual-machines/{db_vm['id']}/interfaces/{interface['id']}", json={"addresses": ["192.0.2.77/24"]}
    )
    assert changed.status_code == 200, changed.text

    assert api.post("/api/sources/sample?provider=vsphere").json()["org_ref"] == org_ref
    after = {vm["id"]: vm for vm in api.get(f"{API}/virtual-machines").json()["virtual_machines"]}
    assert len(after) == 4
    assert (after[web["id"]]["name"], after[web["id"]]["vcpus"]) == ("web-01-mine", 1)
    assert after[db_vm["id"]]["origin"] == "manual"
    kept = api.get(f"{API}/virtual-machines/{db_vm['id']}/interfaces").json()["interfaces"][0]
    assert kept["addresses"] == ["192.0.2.77/24"]

    # Deleting the source deletes no record: its discovered machines go offline.
    assert api.delete(f"/api/sources/{org_ref}").status_code == 200
    left = {vm["id"]: vm for vm in api.get(f"{API}/virtual-machines").json()["virtual_machines"]}
    assert len(left) == 4 and all(vm["source_id"] is None for vm in left.values())
    assert {vm["status"] for vm in left.values() if vm["origin"] == "discovered"} == {"offline"}
    assert left[web["id"]]["status"] == "active" and left[web["id"]]["name"] == "web-01-mine"
    assert len(api.get(f"{API}/clusters").json()["clusters"]) == 2

    # The sample again is a new source: new records, the old ones are not adopted.
    again = api.post("/api/sources/sample?provider=vsphere").json()["org_ref"]
    assert again != org_ref
    everything = api.get(f"{API}/virtual-machines").json()["virtual_machines"]
    assert len(everything) == 8 and sum(1 for vm in everything if vm["source_id"] == again) == 4
