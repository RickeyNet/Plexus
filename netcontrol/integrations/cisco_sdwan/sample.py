"""Invented Manager responses for offline collection, with both WAN edge families."""

import time

from .normalize import observations

MANAGER_URL = "https://manager.example.com"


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
        (5, "vedge", "vedge-cloud", "30", "20.15.2"),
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

    return {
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
    raw = {key: value["data"] if isinstance(value, dict) else value for key, value in data.items()}
    raw.update(address=MANAGER_URL, inventory_complete=True, complete=True, parts={}, stats={})
    raw["observations"] = observations(raw)
    return raw
