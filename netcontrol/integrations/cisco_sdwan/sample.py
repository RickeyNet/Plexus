"""Invented Manager responses for offline collection, with both WAN edge families."""

import time

from . import forwarding
from .normalize import observations

MANAGER_URL = "https://manager.example.com"
POLICY_ID = "00000000-0000-4000-8000-000000000020"


def sample_alarm() -> dict:
    stamp = int(time.time() * 1000) - 60_000
    return {
        "uuid": "00000000-0000-4000-8000-000000000041",
        "entry_time": stamp, "update_time": stamp, "active": "true", "suppressed": "false",
        "acknowledged": False, "severity": "Critical", "rulename": "vedge-connectivity",
        "message": "WAN edge unreachable", "devices": '[{"system-ip":"192.0.2.4"}]', "site_id": "20",
    }


def sample_data() -> dict:
    stamp = int(time.time() * 1000)
    controllers: list[dict] = []
    edges: list[dict] = []
    devices: list[dict] = []
    for num, role, model, site, version in (
        (1, "vmanage", "vmanage", "10", "20.18.1"),
        (2, "vsmart", "vsmart", "10", "20.18.1"),
        (3, "vbond", "vbond", "10", "20.18.1"),
        (4, "vedge", "vedge-C8000V", "20", "17.18.1a"),
        (5, "vedge", "vedge-cloud", "30", "20.9.8"),
    ):
        common = {
            "uuid": f"unit-{num}", "system-ip": f"192.0.2.{num}", "host-name": f"orchard-{num}",
            "site-id": site, "version": version, "reachability": "reachable", "lastupdated": stamp,
        }
        inventory = edges if role == "vedge" else controllers
        inventory.append({**common, "deviceType": role, "deviceModel": model})
        devices.append({**common, "device-type": role, "device-model": model, "status": "normal"})

    def member(index: int) -> dict:
        return {k: edges[index][k] for k in ("site-id", "uuid", "system-ip", "lastupdated")}

    tables = {}
    for local, remote, color, subnet, far in (
        (4, 5, "biz-internet", "198.51.100.0/25", "198.51.100.128/25"),
        (5, 4, "mpls", "198.51.100.128/25", "198.51.100.0/25"),
    ):
        address = f"192.0.2.{local}"
        base = {"vdevice-name": address, "vpn-id": 10, "address-family": "ipv4", "rstatus": "F S", "lastupdated": stamp}
        tables[address] = {"data": [
            {**base, "prefix": subnet, "protocol": "connected", "nexthop-ifname": "ge0/1"},
            {**base, "prefix": far, "protocol": "omp", "nexthop-type": "ipv4-indirect",
             "ip": f"192.0.2.{remote}", "color": color, "encap": "ipsec"},
            {**base, "vpn-id": 0, "prefix": "0.0.0.0/0", "protocol": "static",
             "nexthop-ifname": "ge0/0", "nexthop-type": "ipv4", "nexthop-addr": "192.0.2.254"},
        ]}
    sequence = {"sequenceType": "data", "sequenceIpType": "ipv4", "actions": []}
    return {
        "routes": tables,
        "central": {"data": [{
            "isPolicyActivated": True, "policyType": "feature",
            "policyDefinition": {"assembly": [{
                "type": "data", "definitionId": POLICY_ID,
                "entries": [{"direction": "service", "siteLists": ["branches"], "vpnLists": ["staff"]}],
            }]},
        }]},
        "site": {"data": [{"listId": "branches", "entries": [{"siteId": "20"}]}]},
        "vpn": {"data": [{"listId": "staff", "entries": [{"vpn": "10"}]}]},
        "dataprefix": {"data": [{"listId": "external", "entries": [{"ipPrefix": "203.0.113.0/24"}]}]},
        "definition": {
            "definitionId": POLICY_ID, "name": "Orchard staff", "type": "data", "defaultAction": {"type": "accept"},
            "sequences": [
                {**sequence, "sequenceId": 10, "baseAction": "drop", "match": {"entries": [
                    {"field": "protocol", "value": "6"}, {"field": "destinationPort", "value": "23"},
                ]}},
                {**sequence, "sequenceId": 20, "baseAction": "accept",
                 "match": {"entries": [{"field": "destinationDataPrefixList", "ref": "external"}]},
                 "actions": [{"type": "nat", "parameter": {"field": "useVpn", "value": "0"}}]},
            ],
        },
        "server": {"data": {"platformVersion": "20.18.1", "tenancyMode": "SingleTenant", "tenantId": "default"}},
        "controllers": {"data": controllers},
        "edges": edges,
        "devices": {"data": devices},
        "siteup": {"data": [member(0)]},
        "sitepartial": {"data": [member(1)]},
        "sitedown": {"data": []},
        "transports": [
            {"system-ip": "192.0.2.4", "color": "mpls", "bfdSessionsUp": 1, "bfdSessionsDown": 0},
            {"system-ip": "192.0.2.5", "color": "biz-internet", "bfdSessionsUp": 0, "bfdSessionsDown": 1,
             "controlConnectionsUp": 1, "controlConnectionsDown": "0"},
        ],
        "tunnels": [
            {"vdevice-dataKey": "path-A", "vdevice-name": "192.0.2.4", "system-ip": "192.0.2.5",
             "local-color": "mpls", "color": "biz-internet", "proto": "ipsec", "state": "up", "lastupdated": stamp},
            {"vdevice-dataKey": "path-B", "vdevice-name": "192.0.2.5", "system-ip": "192.0.2.4",
             "local-color": "biz-internet", "color": "mpls", "proto": "ipsec", "state": "down", "lastupdated": stamp},
        ],
        "quality": [
            {"id": "sample-a", "entry_time": stamp - 300_000, "app_probe_class": "default",
             "local_system_ip": "192.0.2.4", "remote_system_ip": "192.0.2.5",
             "local_color": "mpls", "remote_color": "biz-internet", "proto": "ipsec",
             "latency": 24.5, "jitter": 2.5, "loss_percentage": 0},
            {"id": "sample-b", "entry_time": stamp - 300_000, "app_probe_class": "default",
             "local_system_ip": "192.0.2.5", "remote_system_ip": "192.0.2.4",
             "local_color": "biz-internet", "remote_color": "mpls", "proto": "ipsec",
             "latency": 53, "jitter": 8, "loss_percentage": 6.5},
        ],
    }


def build_sample_raw() -> dict:
    """Use the same inventory and state joins as a live collection, without a session."""
    data = sample_data()
    tables = data.pop("routes")
    definition = data.pop("definition")
    bindings = forwarding.active(data.pop("central")["data"])
    lists = {name: data.pop(name)["data"] for name in ("site", "vpn", "dataprefix")}
    raw = {key: value["data"] if isinstance(value, dict) else value for key, value in data.items()}
    raw["policies"] = forwarding.centralized(bindings, lists, {POLICY_ID: definition})
    raw["routes"] = {
        edge["uuid"]: forwarding.installed(tables[edge["system-ip"]]["data"], edge["system-ip"])
        for edge in raw["edges"]
    }
    raw.update(address=MANAGER_URL, inventory_complete=True, complete=True, parts={}, stats={})
    raw["observations"] = observations(raw)
    return raw
