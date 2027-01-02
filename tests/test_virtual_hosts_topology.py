"""Virtualization hosts on the topology map and at the ends of a path trace
(``netcontrol.integrations.virtual_hosts``, ``netcontrol.routes.virtual_topology``).

Built from the invented vSphere and Hyper-V samples: a link a neighbor table
names is certain, one only a MAC address table shows is marked uncertain, a
host that is not in the inventory gets a node of its own, and a trace to a
virtual machine names the machine and its host.
"""

from __future__ import annotations

import copy

import netcontrol.routes.virtual_topology as virtual_topology
import pytest
from netcontrol.integrations import virtual_hosts
from netcontrol.integrations.hyperv import sample as hyperv_sample
from netcontrol.integrations.meraki.unified import external_key
from netcontrol.integrations.vsphere import sample as vsphere_sample, source as vsphere_source

from test_hyperv_monitoring import N1, _inventory as _hyperv_inventory
from test_path_trace import _SUBNETS, _branch_and_hub, _tracer, api  # noqa: F401 - api is a fixture

ORG_REF = 7
SWITCH = 1  # the inventory host id of the switch
HOST_A = f"virt:vsphere:{ORG_REF}:{vsphere_sample.HOST_A.key}"
HOST_B = f"virt:vsphere:{ORG_REF}:{vsphere_sample.HOST_B.key}"
HOST_LAB = f"virt:vsphere:{ORG_REF}:{vsphere_sample.HOST_LAB.key}"
# web-01 runs on the first host; db-01 on the second.
WEB_MAC = "02:00:5e:20:01:01"
DB_MAC = "02:00:5e:20:02:01"
VMNIC0_A = "02:00:5e:10:00:01"


def _hosts(inventory_hosts: list[dict] | None = None) -> list[dict]:
    snapshot = vsphere_source.build_snapshot(copy.deepcopy(vsphere_sample.build_sample_raw("vcenter")))
    return virtual_hosts.vsphere_hosts(ORG_REF, snapshot, inventory_hosts or [])


def _by_key(hosts: list[dict]) -> dict[str, dict]:
    return {host["key"]: host for host in hosts}


def _inventory_node(host_id: int, label: str, category: str = "switch") -> dict:
    return {
        "id": host_id,
        "label": label,
        "ip": f"192.0.2.{host_id}",
        "device_type": "cisco_ios",
        "device_category": category,
        "status": "up",
        "in_inventory": True,
    }


def _neighbor_node(label: str, *, shared_name_ip: str = "") -> dict:
    key = external_key(label, shared_name_ip, per_address=bool(shared_name_ip))
    return {"id": key, "label": label, "ip": shared_name_ip, "device_type": "unknown", "in_inventory": False}


def _link(edge_id: int, to: object, port: str, far_port: str, protocol: str = "lldp") -> dict:
    return {
        "id": edge_id,
        "from": SWITCH,
        "to": to,
        "label": f"{port} -- {far_port}",
        "protocol": protocol,
        "source_interface": port,
        "target_interface": far_port,
    }


def _merge(nodes: dict, edges: list[dict], hosts: list[dict], sightings: dict | None = None) -> None:
    virtual_hosts.merge_virtual_hosts(
        nodes, edges, hosts, sightings or {}, host_node=lambda host_id: nodes.get(host_id)
    )


# ── The hosts of each source ─────────────────────────────────────────────────


def test_a_vsphere_host_lists_its_adapters_networks_and_machines():
    hosts = _by_key(_hosts())
    assert set(hosts) == {HOST_A, HOST_B, HOST_LAB}
    host = hosts[HOST_A]
    assert (host["name"], host["provider"], host["host_id"]) == ("esx-prod-01.example.com", "vsphere", None)
    assert host["adapters"] == [
        {"name": "vmnic0", "mac": VMNIC0_A},
        {"name": "vmnic1", "mac": "02:00:5e:10:00:02"},
    ]
    assert {"name": "vSwitch0", "kind": "virtual switch", "uplinks": ["vmnic0"]} in host["networks"]
    assert {"name": "dvs-prod", "kind": "distributed switch", "uplinks": []} in host["networks"]
    # The template and the machine that is on no host are not this host's.
    assert [m["name"] for m in host["machines"]] == ["web-01"]
    (web,) = host["machines"]
    assert web["state"] == "running" and web["addresses"] == ["192.0.2.21", "2001:db8:10::21"]
    assert WEB_MAC in web["macs"]
    # A machine that runs without its tools reports no address.
    (lab,) = hosts[HOST_LAB]["machines"]
    assert (lab["name"], lab["addresses"]) == ("lab-01", [])


def test_a_vsphere_host_is_the_inventory_host_of_its_name():
    inventory = [{"id": 5, "hostname": "esx-prod-02", "ip_address": "192.0.2.12"}]
    hosts = _by_key(_hosts(inventory))
    assert hosts[HOST_B]["host_id"] == 5
    assert hosts[HOST_A]["host_id"] is None


def test_a_hyperv_server_lists_the_machines_it_holds_and_its_switches():
    hosts = {host["host_id"]: host for host in virtual_hosts.hyperv_hosts(_hyperv_inventory())}
    node = hosts[N1]
    assert (node["name"], node["provider"], node["adapters"]) == (hyperv_sample.NODE_1, "hyperv", None)
    assert sorted(m["name"] for m in node["machines"]) == ["files-01", "web-01"]
    web = next(m for m in node["machines"] if m["name"] == "web-01")
    assert web["state"] == "running" and web["addresses"] == ["192.0.2.121", "2001:db8:20::121"]
    assert "00:15:5d:00:01:01" in web["macs"]
    assert node["networks"] and all(n["kind"] == "virtual switch" for n in node["networks"])


# ── The map ──────────────────────────────────────────────────────────────────


def test_a_link_a_neighbor_table_names_is_certain():
    nodes = {
        SWITCH: _inventory_node(SWITCH, "access-sw1"),
        **{n["id"]: n for n in [_neighbor_node("esx-prod-01.example.com")]},
    }
    edges = [_link(11, "ext_esx-prod-01", "Gi1/0/1", "vmnic0")]
    _merge(nodes, edges, _hosts())

    # The neighbor the switch saw is the host: one node, with the link.
    assert "ext_esx-prod-01" not in nodes and HOST_A in nodes
    (edge,) = edges
    assert (edge["from"], edge["to"], edge["source_interface"]) == (SWITCH, HOST_A, "Gi1/0/1")
    assert edge["certainty"] == "certain" and edge["host_adapter"] == "vmnic0"
    # Counted, not tested with ``in``: a host name looked for inside a text reads as a URL check.
    assert "LLDP" in edge["certainty_reason"] and edge["certainty_reason"].count("esx-prod-01.example.com") == 1


def test_a_host_name_alone_cannot_claim_neighbors_at_different_addresses():
    host = _by_key(_hosts())[HOST_A]
    first = _neighbor_node(host["name"], shared_name_ip="192.0.2.11")
    second = _neighbor_node(host["name"], shared_name_ip="192.0.2.12")
    nodes = {SWITCH: _inventory_node(SWITCH, "access-sw1"), first["id"]: first, second["id"]: second}
    edges = [_link(11, first["id"], "Gi1/0/1", "vmnic0"), _link(12, second["id"], "Gi1/0/2", "vmnic0")]
    original_links = copy.deepcopy(edges)

    _merge(nodes, edges, [host])

    assert set(nodes) == {SWITCH, HOST_A, "ext_esx-prod-01@192.0.2.11", "ext_esx-prod-01@192.0.2.12"}
    assert edges == original_links


def test_a_neighbor_named_by_an_adapter_address_is_the_host():
    neighbor = {"id": "ext_0200", "label": "0200.5e10.0001", "ip": "", "in_inventory": False}
    nodes = {SWITCH: _inventory_node(SWITCH, "access-sw1"), neighbor["id"]: neighbor}
    edges = [_link(12, neighbor["id"], "Gi1/0/2", VMNIC0_A, protocol="cdp")]
    _merge(nodes, edges, _hosts())

    assert neighbor["id"] not in nodes
    assert (edges[0]["to"], edges[0]["certainty"], edges[0]["host_adapter"]) == (HOST_A, "certain", "vmnic0")


def test_a_link_only_the_mac_address_table_shows_is_marked_uncertain():
    nodes = {SWITCH: _inventory_node(SWITCH, "access-sw1")}
    edges: list[dict] = []
    sightings = {
        WEB_MAC: {"host_id": SWITCH, "port_name": "Gi1/0/5"},
        VMNIC0_A: {"host_id": SWITCH, "port_name": "Gi1/0/6"},
    }
    _merge(nodes, edges, _hosts(), sightings)

    by_port = {edge["source_interface"]: edge for edge in edges}
    assert set(by_port) == {"Gi1/0/5", "Gi1/0/6"}
    machine_port, adapter_port = by_port["Gi1/0/5"], by_port["Gi1/0/6"]
    for edge in edges:
        assert (edge["from"], edge["to"]) == (SWITCH, HOST_A)
        assert edge["certainty"] == "uncertain" and edge["protocol"] == "inferred-fdb"
        assert "no CDP or LLDP neighbor" in edge["certainty_reason"]
    assert "1 virtual machine" in machine_port["certainty_reason"] and "host_adapter" not in machine_port
    assert adapter_port["host_adapter"] == "vmnic0" and adapter_port["target_interface"] == "vmnic0"


def test_a_link_discovery_inferred_from_the_mac_address_table_is_marked_uncertain():
    inventory = [{"id": 5, "hostname": "esx-prod-02", "ip_address": "192.0.2.12"}]
    nodes = {SWITCH: _inventory_node(SWITCH, "access-sw1"), 5: _inventory_node(5, "esx-prod-02", "")}
    edges = [_link(13, 5, "Gi1/0/9", "", protocol="inferred-fdb")]
    _merge(nodes, edges, _hosts(inventory))

    assert edges[0]["certainty"] == "uncertain"
    assert "MAC address table" in edges[0]["certainty_reason"]


def test_a_port_that_shows_two_hosts_or_already_has_a_link_gets_none():
    nodes = {
        SWITCH: _inventory_node(SWITCH, "access-sw1"),
        2: _inventory_node(2, "core-sw1"),
    }
    uplink = _link(14, 2, "Te1/1/1", "Te1/0/1")
    edges = [uplink]
    sightings = {
        # One port with the machines of two hosts: an uplink to another switch.
        WEB_MAC: {"host_id": SWITCH, "port_name": "Gi1/0/48"},
        DB_MAC: {"host_id": SWITCH, "port_name": "Gi1/0/48"},
        # A port that already leads to another device.
        VMNIC0_A: {"host_id": SWITCH, "port_name": "TenGigabitEthernet1/1/1"},
    }
    _merge(nodes, edges, _hosts(), sightings)

    assert edges == [uplink] and "certainty" not in uplink


def test_a_host_that_is_not_in_the_inventory_gets_a_node_of_its_own():
    nodes: dict = {}
    edges: list[dict] = []
    _merge(nodes, edges, _hosts())

    assert set(nodes) == {HOST_A, HOST_B, HOST_LAB} and edges == []
    node = nodes[HOST_A]
    assert (node["label"], node["in_inventory"], node["device_category"]) == (
        "esx-prod-01.example.com",
        False,
        "server",
    )
    assert node["device_type"] == "vsphere" and node["group_id"] is None
    block = node["virtualization"]
    assert (block["host"], block["provider"], block["provider_name"]) == (
        "esx-prod-01.example.com",
        "vsphere",
        "VMware vSphere",
    )
    assert block["machines"] == [{"name": "web-01", "state": "running", "addresses": ["192.0.2.21", "2001:db8:10::21"]}]
    assert {n["name"] for n in block["networks"]} == {"vSwitch0", "dvs-prod"}


def test_a_host_that_is_in_the_inventory_is_that_hosts_node():
    inventory = [{"id": 5, "hostname": "esx-prod-02", "ip_address": "192.0.2.12"}]
    nodes = {5: _inventory_node(5, "esx-prod-02", "")}
    _merge(nodes, [], _hosts(inventory))

    assert HOST_B not in nodes
    assert nodes[5]["in_inventory"] is True and nodes[5]["source_category"] == "server"
    assert nodes[5]["virtualization"]["host"] == "esx-prod-02.example.com"
    assert [m["name"] for m in nodes[5]["virtualization"]["machines"]] == ["db-01"]


def test_two_hosts_of_one_name_leave_the_neighbor_node_alone():
    hosts = _hosts()
    twin = {**copy.deepcopy(_by_key(hosts)[HOST_A]), "key": "virt:vsphere:8:HostSystem:host-21", "adapters": None}
    neighbor = _neighbor_node("esx-prod-01.example.com")
    nodes = {SWITCH: _inventory_node(SWITCH, "access-sw1"), neighbor["id"]: neighbor}
    edges = [_link(15, neighbor["id"], "Gi1/0/1", "eth0")]
    _merge(nodes, edges, [*hosts, twin])

    assert neighbor["id"] in nodes and edges[0]["to"] == neighbor["id"] and "certainty" not in edges[0]


# ── The ends of a trace ──────────────────────────────────────────────────────


def _trace_hosts() -> list[dict]:
    """One host that is not in the inventory, with a machine in the hub's
    network of the path trace sample."""
    return [
        {
            "key": "virt:vsphere:7:HostSystem:host-90",
            "provider": "vsphere",
            "source": "vcenter-east",
            "name": "esx-hub-01.example.com",
            "status": "up",
            "model": "",
            "host_id": None,
            "adapters": None,
            "networks": None,
            "machines": [
                {"uid": "u1", "name": "App-01", "state": "running", "addresses": ["10.0.10.20"], "macs": []},
                {"uid": "u2", "name": "off-01", "state": "off", "addresses": [], "macs": []},
            ],
        }
    ]


def test_a_trace_to_a_virtual_machine_names_the_machine_and_its_host():
    hosts = _trace_hosts()
    destination, machine = virtual_hosts.resolve_end(hosts, "app-01")
    assert destination == "10.0.10.20" and machine is not None

    result = _tracer(_branch_and_hub(), subnets=_SUBNETS).trace("10.1.10.5", destination, protocol="tcp", port=443)
    result = virtual_topology.attach_machines(result, {"destination": machine})

    assert result["applies"] and result["destination"]["label"] == "Hub 01 MX"
    end = result["destination"]["virtual_machine"]
    assert (end["name"], end["host"], end["host_node"]) == ("App-01", "esx-hub-01.example.com", hosts[0]["key"])
    assert end["text"] == "Virtual machine App-01 on host esx-hub-01.example.com (VMware vSphere)"
    assert "virtual_machine" not in result["source"]


def test_an_end_given_by_address_is_named_when_a_machine_reports_it():
    hosts = _trace_hosts()
    text, machine = virtual_hosts.resolve_end(hosts, "10.0.10.20")
    assert text == "10.0.10.20" and machine is not None and machine["name"] == "App-01"
    assert virtual_hosts.resolve_end(hosts, "10.0.10.21") == ("10.0.10.21", None)
    # Anything that is no machine is traced as it was typed.
    assert virtual_hosts.resolve_end(hosts, "db.example.com") == ("db.example.com", None)
    # An address two machines report names neither.
    twin = copy.deepcopy(hosts[0]) | {"key": "virt:vsphere:8:HostSystem:host-90"}
    assert virtual_hosts.machine_at([*hosts, twin], "10.0.10.20") is None


def test_a_machine_without_an_address_or_with_a_shared_name_is_refused():
    hosts = _trace_hosts()
    with pytest.raises(ValueError, match="reports no address"):
        virtual_hosts.resolve_end(hosts, "off-01")
    twin = copy.deepcopy(hosts[0]) | {"key": "virt:vsphere:8:HostSystem:host-90", "name": "esx-hub-02.example.com"}
    with pytest.raises(ValueError, match="Several virtual machines are named app-01"):
        virtual_hosts.resolve_end([*hosts, twin], "app-01")


def test_api_traces_to_a_service_whose_dns_name_two_virtual_machines_share(api, monkeypatch):  # noqa: F811
    assert api.post("/api/sources/sample?provider=azure").status_code == 201
    name = "stsampledata.blob.example.com"

    async def stored() -> list[dict]:
        hosts = _trace_hosts()
        machines = hosts[0]["machines"]
        for machine in machines:
            machine["name"] = name
        machines.append({"uid": "u3", "name": "client", "state": "running", "addresses": ["10.231.10.21"], "macs": []})
        return hosts

    monkeypatch.setattr(virtual_topology, "load_virtual_hosts", stored)
    response = api.get(
        "/api/topology/path", params={"source": "client", "destination": name, "protocol": "tcp", "port": 443}
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["source"]["virtual_machine"]["name"] == "client"
    assert result["destination"]["address"] == "10.231.20.40"
    assert "virtual_machine" not in result["destination"]
    assert any(f"{name} is the DNS name of Private endpoint pe-sampledata-blob" in note for note in result["notes"])


async def test_the_ends_of_a_trace_are_resolved_from_the_stored_hosts(monkeypatch):
    async def stored() -> list[dict]:
        return _trace_hosts()

    monkeypatch.setattr(virtual_topology, "load_virtual_hosts", stored)
    source, destination, machines = await virtual_topology.resolve_ends("10.1.10.5", "App-01")
    assert (source, destination) == ("10.1.10.5", "10.0.10.20")
    assert set(machines) == {"destination"} and machines["destination"]["host"] == "esx-hub-01.example.com"
    # A trace to an application has no destination to resolve.
    assert await virtual_topology.resolve_ends("10.0.10.20", None) == (
        "10.0.10.20",
        None,
        {"source": machines["destination"]},
    )
