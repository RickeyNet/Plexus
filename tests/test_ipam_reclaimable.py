"""Local allocations that may be free to reclaim (``GET
/api/ipam/reclaimable``): each rule that keeps one off the list, how far back
``days`` may go, silent subnets, VRFs and object scope.

Every name, address, MAC and serial below is invented test data.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, scope_rule_client, user_client

NET = "192.0.2.0/24"
QUIET = "198.51.100.0/24"
V6 = "2001:db8:0:10::/64"
MAC = "00:00:5e:00:53:01"


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


async def _write(sql: str, *rows: tuple) -> None:
    db = await db_module.get_db()
    try:
        await db.executemany(sql, list(rows))
        await db.commit()
    finally:
        await db.close()


def _arp(host_id: int, ip: str, days: float = 1, interface: str = "", vrf: str = "") -> None:
    asyncio.run(
        _write(
            """INSERT INTO arp_table (host_id, ip_address, mac_address, interface_name, vrf, last_seen)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (host_id, ip, MAC, interface, vrf, _ago(days)),
        )
    )


def _allocate(admin: CsrfClient, address: str, days: float = 90, subnet: str = NET, **fields) -> int:
    """A local allocation recorded ``days`` days ago."""
    resp = admin.post(f"/api/ipam/subnets/{subnet}/allocations", json={"address": address, **fields})
    assert resp.status_code == 201, resp.text
    [row] = [
        a
        for a in asyncio.run(db_module.list_ipam_allocation_records(address=address))
        if a["vrf_name"] == fields.get("vrf_name", "")
    ]
    asyncio.run(_write("UPDATE ipam_allocations SET discovered_at = ? WHERE id = ?", (_ago(days), row["id"])))
    return int(row["id"])


def _get(client: CsrfClient, **params) -> dict:
    resp = client.get("/api/ipam/reclaimable", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _listed(client: CsrfClient, **params) -> list[str]:
    return [a["address"] for a in _get(client, **params)["allocations"]]


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


@pytest.fixture
def router(admin) -> int:
    """core-r1 (managed on 203.0.113.1) with an interface in NET and one in
    the same range in VRF blue; its ARP table has .20 of NET."""
    group = admin.post("/api/inventory", json={"name": "core"}).json()["id"]
    resp = admin.post(f"/api/inventory/{group}/hosts", json={"hostname": "core-r1", "ip_address": "203.0.113.1"})
    assert resp.status_code == 201, resp.text
    host_id = int(resp.json()["id"])
    rows = [
        {
            "interface": f"Vlan{vid}",
            "interface_key": f"vlan{vid}",
            "address": address,
            "prefix_length": 24,
            "network": NET,
            "vrf_name": vrf,
            "role": "primary",
            "protocol": "",
            "svi_vid": vid,
        }
        for vid, address, vrf in ((10, "192.0.2.1", ""), (30, "192.0.2.2", "blue"))
    ]
    assert asyncio.run(db_module.replace_host_bindings(host_id, rows, {}))
    _arp(host_id, "192.0.2.20", interface="Vlan10")
    return host_id


def test_an_old_unseen_allocation_is_listed_with_its_details(admin, router):
    alloc = _allocate(admin, "192.0.2.100", hostname="old-nas", description="lab share")
    _allocate(admin, "192.0.2.9")
    body = _get(admin)
    assert (body["total"], body["days"], body["max_days"], body["silent_subnets"]) == (2, 30, 30, 0)
    assert body["current_only"] == ["dhcp", "cloud"]
    # By address value, not by its text.
    assert [a["address"] for a in body["allocations"]] == ["192.0.2.9", "192.0.2.100"]
    entry = body["allocations"][1]
    assert entry.pop("allocated_at")[:10] == _ago(90)[:10]
    assert entry == {
        "id": alloc,
        "address": "192.0.2.100",
        "subnet": NET,
        "vrf_name": "",
        "hostname": "old-nas",
        "description": "lab share",
        "tenant_id": None,
        "last_seen": None,
    }


def test_an_allocation_younger_than_the_window_is_not_listed(admin, router):
    _allocate(admin, "192.0.2.50", days=10)
    assert _listed(admin) == []
    assert _listed(admin, days=9) == ["192.0.2.50"]


def test_an_external_allocation_is_not_listed(admin, router):
    source = asyncio.run(db_module.create_ipam_source(provider="netbox", name="nb-lab", base_url="https://example.com"))
    asyncio.run(
        _write(
            "INSERT INTO ipam_allocations (source_id, prefix_subnet, address, discovered_at) VALUES (?, ?, ?, ?)",
            (source["id"], NET, "192.0.2.50", _ago(90)),
        )
    )
    assert _listed(admin) == []


def test_an_address_seen_in_the_window_is_not_listed(admin, router):
    """Past the 7 days the rest of IPAM looks back, up to ``days``."""
    _allocate(admin, "192.0.2.50")
    _arp(router, "192.0.2.50", days=20, interface="Vlan10")
    assert _listed(admin) == []
    assert _listed(admin, days=19) == ["192.0.2.50"]


def test_every_other_source_counts_as_seen_over_the_whole_window(admin, router):
    for n in (51, 52, 53, 54):
        _allocate(admin, f"192.0.2.{n}")
    server = asyncio.run(db_module.create_dhcp_server(provider="kea", name="dhcp-lab"))
    account = asyncio.run(db_module.create_cloud_account(provider="aws", name="cloud-lab"))
    org = asyncio.run(db_module.create_meraki_org("Example Branches", org_id="example-branches"))
    asyncio.run(
        _write(
            "INSERT INTO dhcp_leases (server_id, address, state, discovered_at) VALUES (?, ?, ?, ?)",
            (server["id"], "192.0.2.51", "active", _ago(20)),
            (server["id"], "192.0.2.54", "expired", _ago(1)),
        )
    )
    asyncio.run(
        _write(
            """INSERT INTO meraki_clients (org_ref, network_id, mac_address, ip_address, last_seen)
               VALUES (?, 'N_100', ?, ?, ?)""",
            (org["id"], MAC, "192.0.2.52", _ago(20)),
        )
    )
    asyncio.run(
        _write(
            """INSERT INTO cloud_resources (account_id, provider, resource_uid, resource_type, metadata_json, updated_at)
               VALUES (?, 'aws', 'aws:instance:i-0example', 'instance', ?, ?)""",
            (account["id"], json.dumps({"private_ip": "192.0.2.53"}), _ago(20)),
        )
    )
    assert _listed(admin) == ["192.0.2.54"]  # an expired lease holds nothing
    assert _listed(admin, days=19) == ["192.0.2.51", "192.0.2.52", "192.0.2.53", "192.0.2.54"]


def test_an_address_of_a_host_or_an_interface_is_not_listed(admin, router):
    _allocate(admin, "192.0.2.1")  # Vlan10 of the router
    _allocate(admin, "192.0.2.60")
    assert _listed(admin) == ["192.0.2.60"]
    group = admin.get("/api/inventory").json()[0]["id"]
    resp = admin.post(f"/api/inventory/{group}/hosts", json={"hostname": "printer-01", "ip_address": "192.0.2.60"})
    assert resp.status_code == 201, resp.text
    assert _listed(admin) == []


def test_an_interface_address_learned_over_snmp_is_not_listed(admin, router):
    """A device with no stored configuration has its other addresses only as
    aliases of the host. They have no VRF, so they may be in any."""
    _allocate(admin, "192.0.2.60")
    _allocate(admin, "192.0.2.61")
    _allocate(admin, "192.0.2.60", vrf_name="blue")
    _allocate(admin, "192.0.2.61", vrf_name="blue")
    _arp(router, "192.0.2.77", interface="Vlan30")  # blue is not silent
    assert _listed(admin) == ["192.0.2.60", "192.0.2.60", "192.0.2.61", "192.0.2.61"]
    assert asyncio.run(db_module.set_host_ip_aliases(router, "203.0.113.1", ["192.0.2.60"])) == 1
    assert _listed(admin) == ["192.0.2.61", "192.0.2.61"]


def test_an_address_of_a_recorded_virtual_machine_is_not_listed(admin, router):
    """A primary address has no VRF, so it may be in any; an interface
    address is in the VRF of its interface."""
    _arp(router, "192.0.2.77", interface="Vlan30")  # blue is not silent
    _arp(router, "2001:db8:0:10::1")  # nor is V6
    for last in (60, 61, 62):
        _allocate(admin, f"192.0.2.{last}")
        _allocate(admin, f"192.0.2.{last}", vrf_name="blue")
    _allocate(admin, "2001:db8:0:10::60", subnet=V6)
    _allocate(admin, "2001:db8:0:10::61", subnet=V6)
    every = ["192.0.2.60", "192.0.2.60", "192.0.2.61", "192.0.2.61", "192.0.2.62", "192.0.2.62"]
    assert _listed(admin) == [*every, "2001:db8:0:10::60", "2001:db8:0:10::61"]

    api = "/api/virtualization"
    resp = admin.post(f"{api}/cluster-types", json={"name": "hypervisor"})
    assert resp.status_code == 201, resp.text
    resp = admin.post(f"{api}/clusters", json={"name": "cl-east", "cluster_type_id": resp.json()["id"]})
    assert resp.status_code == 201, resp.text
    vm = {"name": "web-01", "cluster_id": resp.json()["id"], "status": "offline"}
    vm |= {"primary_ip4": "192.0.2.60", "primary_ip6": "2001:db8:0:10::60"}
    resp = admin.post(f"{api}/virtual-machines", json=vm)
    assert resp.status_code == 201, resp.text
    assert _listed(admin) == ["192.0.2.61", "192.0.2.61", "192.0.2.62", "192.0.2.62", "2001:db8:0:10::61"]

    red = admin.post("/api/ipam/vrfs", json={"name": "red"})
    assert red.status_code == 201, red.text
    interfaces = f"{api}/virtual-machines/{resp.json()['id']}/interfaces"
    for name, vrf_id, address in (("eth0", red.json()["id"], "192.0.2.61/24"), ("eth1", None, "192.0.2.62/24")):
        made = admin.post(interfaces, json={"name": name, "vrf_id": vrf_id, "addresses": [address]})
        assert made.status_code == 201, made.text
    # .61 is in red, which may be the allocation with no VRF but not the one
    # in blue; .62 is on an interface with no VRF, so in any.
    assert [(a["address"], a["vrf_name"]) for a in _get(admin)["allocations"]] == [
        ("192.0.2.61", "blue"),
        ("2001:db8:0:10::61", ""),
    ]


def test_silent_subnets_are_left_out_and_counted(admin, router):
    _allocate(admin, "198.51.100.5", subnet=QUIET)
    _allocate(admin, "198.51.100.6", subnet=QUIET)
    _allocate(admin, "2001:db8:0:10::5", subnet=V6)
    _allocate(admin, "192.0.2.50")
    body = _get(admin)
    assert [a["address"] for a in body["allocations"]] == ["192.0.2.50"]
    assert body["silent_subnets"] == 2
    # Seen before the window says nothing about it; inside it, it does.
    _arp(router, "198.51.100.77", days=25)
    assert _get(admin, days=20)["silent_subnets"] == 2
    body = _get(admin)
    assert body["silent_subnets"] == 1 and "198.51.100.5" in str(body["allocations"])
    _arp(router, "2001:db8:0:10::77")
    assert _listed(admin) == ["192.0.2.50", "198.51.100.5", "198.51.100.6", "2001:db8:0:10::5"]


def test_vrfs_are_kept_apart_and_a_blank_one_is_taken_for_any(admin, router):
    _allocate(admin, "192.0.2.50", vrf_name="blue")
    _allocate(admin, "192.0.2.51", vrf_name="blue")
    _allocate(admin, "192.0.2.51")
    body = _get(admin)
    # Only the global table's .20 was seen: blue is silent.
    assert [(a["address"], a["vrf_name"]) for a in body["allocations"]] == [("192.0.2.51", "")]
    assert body["silent_subnets"] == 1
    # Collectors store no VRF: Vlan30 says this entry is in blue.
    _arp(router, "192.0.2.77", interface="Vlan30")
    found = [(a["address"], a["vrf_name"]) for a in _get(admin)["allocations"]]
    assert found == [("192.0.2.50", "blue"), ("192.0.2.51", ""), ("192.0.2.51", "blue")]
    # In use in red: not blue's address, but the allocation with no VRF may be it.
    _arp(router, "192.0.2.51", vrf="red")
    found = [(a["address"], a["vrf_name"]) for a in _get(admin)["allocations"]]
    assert found == [("192.0.2.50", "blue"), ("192.0.2.51", "blue")]
    # An entry of an unknown interface has no VRF: it may be blue's.
    _arp(router, "192.0.2.50", interface="Vlan999")
    assert [a["address"] for a in _get(admin)["allocations"]] == ["192.0.2.51"]


def test_days_beyond_what_is_kept_are_refused(admin, router):
    resp = admin.get("/api/ipam/reclaimable", params={"days": 31})
    assert resp.status_code == 400 and "last 30 days" in resp.text
    assert admin.get("/api/ipam/reclaimable", params={"days": 10**12}).status_code == 400
    assert admin.get("/api/ipam/reclaimable", params={"days": 0}).status_code == 422


def _client_seen(org_ref: int, days: float) -> None:
    asyncio.run(
        _write(
            "INSERT INTO meraki_clients (org_ref, network_id, mac_address, ip_address, last_seen) VALUES (?, ?, ?, ?, ?)",
            (org_ref, f"N_{days}", MAC, "192.0.2.52", _ago(days)),
        )
    )


def test_a_cleanup_that_keeps_fewer_days_lowers_the_limit(admin, router):
    org = asyncio.run(db_module.create_meraki_org("Example Branches", org_id="example-branches"))

    def cleanup(days: int) -> int:
        resp = admin.post("/api/mac-tracking/cleanup", params={"days": days})
        assert resp.status_code == 200, resp.text
        return resp.json()["removed"]

    # Nothing removed, nothing forgotten.
    assert cleanup(5) == 0
    assert _get(admin)["max_days"] == 30
    _client_seen(org["id"], 12)
    assert cleanup(10) == 1
    assert admin.get("/api/ipam/reclaimable", params={"days": 30}).status_code == 400
    assert _get(admin)["days"] == 10  # left out: what the limit allows
    assert _get(admin, days=10)["max_days"] == 10
    # A later cleanup that keeps more does not bring the removed ones back.
    _client_seen(org["id"], 40)
    assert cleanup(30) == 1
    assert _get(admin, days=10)["max_days"] == 10
    # Four days later the limit has grown by four, and never past 30.
    for before, limit in ((14, 14), (300, 30)):
        value = json.dumps({"before": _ago(before)})
        asyncio.run(_write("UPDATE auth_settings SET value = ? WHERE key = 'meraki_clients_removed_before'", (value,)))
        assert _get(admin, days=1)["max_days"] == limit


def test_object_scope_and_the_ipam_feature(admin, router):
    tenant = admin.post("/api/organization/tenants", json={"name": "Example Tenant"})
    assert tenant.status_code in (200, 201), tenant.text
    tenant_id = int(tenant.json()["id"])
    _allocate(admin, "192.0.2.50", tenant_id=tenant_id)
    _allocate(admin, "192.0.2.51", tenant_id=tenant_id)
    _allocate(admin, "192.0.2.52", hostname="other-tenant")
    _allocate(admin, "198.51.100.5", subnet=QUIET)
    _arp(router, "192.0.2.51", interface="Vlan10")
    _arp(router, "192.0.2.50", days=45, interface="Vlan10")
    assert _get(admin)["silent_subnets"] == 1
    assert _get(admin)["allocations"][0]["last_seen"] is not None
    rules = [{"model": "ipam_allocation", "attribute": "tenant", "value_id": tenant_id}]
    limited = scope_rule_client(admin, "tenant-reader", rules)
    body = _get(limited)
    # .51 is in use as seen by a device out of scope, so it is not offered;
    # other tenants' allocations and silent subnets are not told of.
    assert [a["address"] for a in body["allocations"]] == ["192.0.2.50"]
    assert (body["total"], body["silent_subnets"]) == (1, 0)
    # A sighting by a device out of scope is not told of.
    assert body["allocations"][0]["last_seen"] is None
    assert "other-tenant" not in str(body)
    assert _listed(user_client(admin, "reclaim-none", features=["ipam"], read_groups=[])) == []
    no_ipam = user_client(admin, "reclaim-macs", features=["mac-tracking"])
    assert no_ipam.get("/api/ipam/reclaimable").status_code == 403


def test_an_older_sighting_is_the_last_seen(admin, router):
    _allocate(admin, "192.0.2.100")
    _arp(router, "192.0.2.100", interface="Vlan10")
    asyncio.run(_write("UPDATE arp_table SET last_seen = ? WHERE ip_address = ?", (_ago(45), "192.0.2.100")))
    assert _get(admin)["allocations"][0]["last_seen"][:10] == _ago(45)[:10]


def test_the_last_seen_of_each_source_is_read_for_the_listed_addresses_only(admin, router, monkeypatch):
    """Older sightings are asked for by address, a batch at a time; an IPv6
    address is found under any spelling."""
    from routes.db import ipam as ipam_db

    monkeypatch.setattr(ipam_db, "_SIGHTING_IN_LIMIT", 1)
    for n in (51, 52, 53, 55):
        _allocate(admin, f"192.0.2.{n}")
    _allocate(admin, "2001:db8:0:10::50", subnet=V6)
    server = asyncio.run(db_module.create_dhcp_server(provider="kea", name="dhcp-lab"))
    account = asyncio.run(db_module.create_cloud_account(provider="aws", name="cloud-lab"))
    org = asyncio.run(db_module.create_meraki_org("Example Branches", org_id="example-branches"))
    asyncio.run(
        _write(
            "INSERT INTO dhcp_leases (server_id, address, state, discovered_at) VALUES (?, ?, ?, ?)",
            (server["id"], "192.0.2.51", "active", _ago(20)),
        )
    )
    asyncio.run(
        _write(
            """INSERT INTO meraki_clients (org_ref, network_id, mac_address, ip_address, last_seen)
               VALUES (?, 'N_100', ?, ?, ?)""",
            (org["id"], MAC, "192.0.2.52", _ago(21)),
        )
    )
    asyncio.run(
        _write(
            """INSERT INTO cloud_resources (account_id, provider, resource_uid, resource_type, metadata_json, updated_at)
               VALUES (?, 'aws', 'aws:instance:i-0example', 'instance', ?, ?)""",
            (account["id"], json.dumps({"private_ip": "192.0.2.53"}), _ago(22)),
        )
    )
    _arp(router, "2001:DB8:0:10:0:0:0:50", days=23, interface="Vlan10")
    _arp(router, "2001:db8:0:10::99", interface="Vlan10")
    _arp(router, "192.0.2.77", days=24, interface="Vlan10")  # no allocation: not asked for
    seen = {a["address"]: (a["last_seen"] or "")[:10] for a in _get(admin, days=19)["allocations"]}
    assert seen == {
        "192.0.2.51": _ago(20)[:10],
        "192.0.2.52": _ago(21)[:10],
        "192.0.2.53": _ago(22)[:10],
        "192.0.2.55": "",
        "2001:db8:0:10::50": _ago(23)[:10],
    }

    async def times(*addresses: str) -> set[str]:
        import ipaddress

        conn = await db_module.get_db(read_only=True)
        try:
            found = await ipam_db._last_seen_times(conn, None, {}, [ipaddress.ip_address(a) for a in addresses])
        finally:
            await conn.close()
        return {str(addr) for addr in found}

    assert asyncio.run(times("192.0.2.51", "192.0.2.55")) == {"192.0.2.51"}
    assert asyncio.run(times()) == set()
