"""Deterministic sample organization in raw-collector shape.

Lets operators preview the topology map (and tests exercise the full
normalize -> export pipeline) without a Meraki API key. The payload mirrors
what ``collector.collect_organization`` returns, so it flows through exactly
the same code as a live build.

``build_sample_floor_plan_raw`` and ``sample_floor_image`` add invented
floor plans of the HQ network for the AP planner import
(``floor_plans.network_data``): two floors with their corners on the map,
nine access points and their radios, and a floor drawing made in code.
Every other sample network gives the access points ``build_sample_raw``
puts there, with their radios and no floor plan. Each access point's map
position (``lat``, ``lng``) is on its ``build_sample_raw`` device, as the
live organization device list carries it; the floor plan reads copy it.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from netcontrol.floor_geometry import EARTH_RADIUS_M, pct_to_latlng
from netcontrol.integrations.meraki.wireless import (
    CLIENTS_KEY,
    FAILURES_KEY,
    OVERRIDES_KEY,
    RADIO_STATUSES_KEY,
    RF_ASSIGNMENTS_KEY,
    RF_PROFILES_KEY,
    UTILIZATION_KEY,
)

SAMPLE_ORG_ID = "sample"

_BRANCH_CITIES = (
    "Atlanta", "Boston", "Chicago", "Dallas", "Denver", "Houston", "Miami", "Nashville",
    "Phoenix", "Portland", "Raleigh", "Seattle", "Tampa", "Austin", "Detroit", "Omaha",
)  # fmt: skip


def _mac(site: int, unit: int) -> str:
    return f"e0:55:3d:{site:02x}:{unit:02x}:01"


def _link(a_serial: str, a_port: str, b_serial: str, b_port: str) -> dict:
    return {
        "ends": [
            {"device": {"serial": a_serial}, "discovered": {"lldp": {"portId": a_port}}},
            {"device": {"serial": b_serial}, "discovered": {"lldp": {"portId": b_port}}},
        ],
        "lastReportedAt": "2026-01-01T00:00:00Z",
    }


def _rule(policy: str, protocol: str, src: str, dst: str, dst_port: str = "Any", comment: str = "") -> dict:
    return {
        "policy": policy,
        "protocol": protocol,
        "srcCidr": src,
        "srcPort": "Any",
        "destCidr": dst,
        "destPort": dst_port,
        "comment": comment,
        "syslogEnabled": False,
    }


_DEFAULT_RULE = _rule("allow", "Any", "Any", "Any", comment="Default rule")


def _nat_rules(idx: int) -> dict[str, Any]:
    """1:1 NAT, port forwarding, 1:Many NAT and the inbound firewall rules
    of a site: the first hub publishes a web server, an SSH bastion and a
    mail relay; every other site publishes nothing."""
    if idx != 0:
        return {
            "one_to_one_nat": {"rules": []},
            "port_forwarding": {"rules": []},
            "one_to_many_nat": {"rules": []},
            "inbound_firewall": {"rules": [dict(_DEFAULT_RULE)], "syslogDefaultRule": False},
        }
    return {
        "one_to_one_nat": {
            "rules": [
                {
                    "name": "Web server",
                    "publicIp": "198.51.100.150",
                    "lanIp": "10.0.10.80",
                    "uplink": "internet1",
                    "allowedInbound": [{"protocol": "tcp", "destinationPorts": ["443"], "allowedIps": ["any"]}],
                }
            ]
        },
        "port_forwarding": {
            "rules": [
                {
                    "name": "SSH bastion",
                    "lanIp": "10.0.10.22",
                    "uplink": "both",
                    "publicPort": "2222",
                    "localPort": "22",
                    "allowedIps": ["203.0.113.0/24"],
                    "protocol": "tcp",
                }
            ]
        },
        "one_to_many_nat": {
            "rules": [
                {
                    "publicIp": "198.51.100.151",
                    "uplink": "internet1",
                    "portRules": [
                        {
                            "name": "Mail relay",
                            "protocol": "tcp",
                            "publicPort": "25",
                            "localIp": "10.0.10.25",
                            "localPort": "25",
                            "allowedIps": ["any"],
                        }
                    ],
                }
            ]
        },
        "inbound_firewall": {
            "rules": [
                _rule("allow", "tcp", "Any", "10.0.10.80/32", "443", "Web server (1:1 NAT)"),
                _rule("deny", "Any", "Any", "Any", comment="Deny all other inbound"),
                dict(_DEFAULT_RULE),
            ],
            "syslogDefaultRule": False,
        },
    }


def _switch_acl(idx: int) -> dict[str, Any]:
    return {
        "rules": [
            {
                "comment": "Guest to servers",
                "policy": "deny",
                "ipVersion": "ipv4",
                "protocol": "any",
                "srcCidr": f"10.{idx}.30.0/24",
                "srcPort": "any",
                "dstCidr": f"10.{idx}.100.0/24",
                "dstPort": "any",
                "vlan": "any",
            },
            {
                "comment": "Default rule",
                "policy": "allow",
                "ipVersion": "any",
                "protocol": "any",
                "srcCidr": "any",
                "srcPort": "any",
                "dstCidr": "any",
                "dstPort": "any",
                "vlan": "any",
            },
        ]
    }


# The windows of the sample uplink loss and latency: twelve five-minute
# windows ending here (``collector._uplink_loss_latency``).
SAMPLE_METRICS_END = "2026-01-01T00:00:00Z"
_SAMPLE_WINDOWS = 12
_SAMPLE_PROBE_IP = "192.0.2.8"


def _stamp(minutes_before_end: int) -> str:
    """``SAMPLE_METRICS_END`` minus ``minutes_before_end`` minutes."""
    if minutes_before_end <= 0:
        return SAMPLE_METRICS_END
    hours, minutes = divmod(24 * 60 - minutes_before_end, 60)
    return f"2025-12-31T{hours:02d}:{minutes:02d}:00Z"


def uplink_loss_latency(uplinks: list[dict]) -> list[dict[str, Any]]:
    """The ``uplinksLossAndLatency`` answers of the sample uplinks that are
    up, newest window first, in the API's shape: one row per uplink and
    destination with a point a minute. ``wan2`` of the branches loses a
    few packets now and then; a failed uplink reports full loss and no
    latency."""
    windows = []
    for index in range(_SAMPLE_WINDOWS):
        end = index * 5
        rows = []
        for entry in uplinks:
            for n, uplink in enumerate(entry.get("uplinks") or []):
                if uplink.get("status") not in ("active", "ready", "failed"):
                    continue
                failed = uplink.get("status") == "failed"
                base = 12.0 + int(str(entry["networkId"])[-2:]) + 9.0 * n
                points = [
                    {
                        "ts": _stamp(end + 4 - minute),
                        "lossPercent": 100.0 if failed else (2.0 if n and (index + minute) % 4 == 0 else 0.0),
                        "latencyMs": None if failed else round(base + (index * 3 + minute) % 5 * 0.7, 1),
                    }
                    for minute in range(5)
                ]
                rows.append(
                    {
                        "networkId": entry["networkId"],
                        "serial": entry["serial"],
                        "uplink": uplink.get("interface"),
                        "ip": _SAMPLE_PROBE_IP,
                        "timeSeries": points,
                    }
                )
        windows.append({"t0": _stamp(end + 5), "t1": _stamp(end), "rows": rows})
    return windows


_SAMPLE_VPN_WINDOWS = 3


def vpn_stats(vpn_statuses: list[dict]) -> list[dict[str, Any]]:
    """The ``appliance/vpn/stats`` answers of the sample AutoVPN peers,
    newest 20-minute window first, the newest ending 30 minutes before
    ``SAMPLE_METRICS_END``, in the API's shape: per network, per peer, the
    usage and one summary per uplink pair (wan1 to wan1, and wan2 to wan1
    for a hub). An unreachable peer loses every packet and moves nothing."""
    windows = []
    for index in range(_SAMPLE_VPN_WINDOWS):
        end = 30 + 20 * index
        rows = []
        for entry in vpn_statuses:
            own = int(str(entry["networkId"])[-2:])
            peers = []
            for peer in entry.get("merakiVpnPeers") or []:
                down = peer.get("reachability") == "unreachable"
                other = int(str(peer["networkId"])[-2:])
                pairs = [("wan1", "wan1"), ("wan2", "wan1")] if entry.get("vpnMode") == "hub" else [("wan1", "wan1")]
                latency = 20 + own + other
                peers.append(
                    {
                        "networkId": peer["networkId"],
                        "networkName": peer.get("networkName"),
                        "usageSummary": {
                            "receivedInKilobytes": 0 if down else 150_000 + 1_000 * other,
                            "sentInKilobytes": 0 if down else 60_000 + 1_000 * own,
                        },
                        "latencySummaries": [
                            {
                                "senderUplink": s,
                                "receiverUplink": r,
                                "avgLatencyMs": latency + 6 * n,
                                "minLatencyMs": latency - 2,
                                "maxLatencyMs": latency + 9 * (n + 1),
                            }
                            for n, (s, r) in enumerate(pairs)
                            if not down
                        ],
                        "lossPercentageSummaries": [
                            {
                                "senderUplink": s,
                                "receiverUplink": r,
                                "avgLossPercentage": 100.0 if down else 0.2 * n,
                                "minLossPercentage": 100.0 if down else 0.0,
                                "maxLossPercentage": 100.0 if down else 1.0,
                            }
                            for n, (s, r) in enumerate(pairs)
                        ],
                        "jitterSummaries": [
                            {
                                "senderUplink": s,
                                "receiverUplink": r,
                                "avgJitter": 1.5 + n,
                                "minJitter": 0.4,
                                "maxJitter": 4.0,
                            }
                            for n, (s, r) in enumerate(pairs)
                            if not down
                        ],
                        "mosSummaries": [
                            {"senderUplink": s, "receiverUplink": r, "avgMos": 4.3, "minMos": 4.1, "maxMos": 4.4}
                            for s, r in pairs
                            if not down
                        ],
                    }
                )
            rows.append({"networkId": entry["networkId"], "networkName": entry["networkName"], "merakiVpnPeers": peers})
        windows.append({"t0": _stamp(end + 20), "t1": _stamp(end), "rows": rows})
    return windows


def _network_names(branches: int) -> list[str]:
    """The sample network names, network ``N_<1000 + index>`` each."""
    return ["HQ-DataCenter", "DR-DataCenter"] + [f"Branch-{c}" for c in _BRANCH_CITIES[:branches]]


def _client_seen(now: datetime | None) -> str:
    """When Meraki last saw a sample client (``lastSeen``): ``now``, else the
    fixed sample date."""
    if now is None:
        return SAMPLE_METRICS_END
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sample_firmware(idx: int) -> dict[str, Any]:
    """The firmware upgrade status of a sample network: most are current, the
    switches of the second one are behind a newer stable release, the access
    points of the third run a beta release and the appliance of the fourth has
    an upgrade scheduled."""

    def release(name: str, kind: str = "stable") -> dict[str, str]:
        return {"id": name, "shortName": name, "releaseType": kind}

    def product(current: str, available: list[str], kind: str = "stable", upcoming: dict | None = None) -> dict:
        return {
            "currentVersion": release(current, kind),
            "availableVersions": [release(v) for v in available],
            "nextUpgrade": upcoming or {},
        }

    return {
        "products": {
            "appliance": product(
                "MX 18.2.11",
                ["MX 18.2.12"] if idx == 3 else [],
                upcoming={"time": "2027-01-10T03:00:00Z", "toVersion": release("MX 18.2.12")} if idx == 3 else None,
            ),
            "switch": product("MS 17.1.4", ["MS 17.1.6"] if idx == 1 else []),
            "wireless": product("MR 31.1.4", [], "beta" if idx == 2 else "stable"),
        }
    }


def build_sample_raw(branches: int = 10, *, now: datetime | None = None) -> dict[str, Any]:
    """Two VPN hubs plus ``branches`` spoke sites.

    ``now`` (an aware time) is when Meraki last saw the clients: the demo
    build passes the time of the build, so its clients are fresh in MAC
    tracking and count as seen in IPAM. Without it they keep the fixed
    sample date and the payload is the same on every call."""
    branches = max(1, min(int(branches), len(_BRANCH_CITIES)))
    client_seen = _client_seen(now)
    names = _network_names(branches)
    networks: list[dict] = []
    devices: list[dict] = []
    statuses: list[dict] = []
    uplinks: list[dict] = []
    vpn_statuses: list[dict] = []
    switch_ports: list[dict] = []
    networks_detail: dict[str, dict] = {}
    devices_detail: dict[str, dict] = {}

    for idx, name in enumerate(names):
        is_hub = idx < 2
        net_id = f"N_{1000 + idx}"
        networks.append(
            {
                "id": net_id,
                "name": name,
                "productTypes": ["appliance", "switch", "wireless"],
                "timeZone": "America/New_York",
                "tags": ["hub", "datacenter"] if is_hub else ["branch"],
                "url": f"https://dashboard.meraki.com/o/sample/n/{net_id}",
            }
        )
        mx = f"Q2MX-{idx:04d}-0001"
        switch_count = 3 if is_hub else 1 + idx % 2
        # The floor plan network has the APs of its floors and its annex.
        ap_count = _floor_network_ap_count() if net_id == SAMPLE_FLOOR_NETWORK_ID else 4 if is_hub else 2 + idx % 3
        switches = [f"Q2SW-{idx:04d}-{n:04d}" for n in range(1, switch_count + 1)]
        aps = [f"Q2AP-{idx:04d}-{n:04d}" for n in range(1, ap_count + 1)]
        # One branch is down and one is degraded so status colouring is visible.
        site_status = "offline" if idx == 5 else "online"

        def add_device(
            serial: str,
            model: str,
            label: str,
            product: str,
            unit: int,
            status: str,
            position: tuple[float | None, float | None] | None = None,
            _net=net_id,
            _idx=idx,
        ) -> None:
            lan_ip = f"10.{_idx}.0.{unit}"
            devices.append(
                {
                    "serial": serial,
                    "name": label,
                    "model": model,
                    "mac": _mac(_idx, unit),
                    "networkId": _net,
                    "productType": product,
                    "firmware": {
                        "appliance": "wired-18-2-11",
                        "switch": "switch-17-1-4",
                        "wireless": "wireless-31-1-4",
                    }[product],
                    "lanIp": lan_ip,
                    "tags": ["sample"],
                    "address": f"{100 + _idx} Main St",
                }
                | ({"lat": position[0], "lng": position[1]} if position else {})
            )
            statuses.append(
                {
                    "serial": serial,
                    "status": status,
                    "lanIp": lan_ip,
                    "publicIp": f"198.51.100.{10 + _idx}",
                    "gateway": f"10.{_idx}.0.1",
                    "primaryDns": "10.0.0.53",
                    "lastReportedAt": "2026-01-01T00:00:00Z",
                }
            )
            devices_detail[serial] = {}

        add_device(mx, "MX250" if is_hub else "MX68", f"{name}-MX", "appliance", 1, site_status)
        # ``appliance/dhcp/subnets``: the DHCP VLANs below, branch 2's data
        # VLAN nearly full (DHCP pool monitoring).
        devices_detail[mx]["dhcp_subnets"] = [
            {
                "subnet": f"10.{idx}.10.0/24",
                "vlanId": 10,
                "usedCount": 248 if idx == 2 else 40 + idx,
                "freeCount": 5 if idx == 2 else 213 - idx,
            },
            {"subnet": f"10.{idx}.20.0/24", "vlanId": 20, "usedCount": 12, "freeCount": 241},
            {"subnet": f"10.{idx}.30.0/24", "vlanId": 30, "usedCount": 3, "freeCount": 250},
        ]
        for n, serial in enumerate(switches, start=1):
            status = "alerting" if (idx == 3 and n == 1) else site_status
            add_device(serial, "MS390-48" if is_hub else "MS120-24P", f"{name}-SW{n}", "switch", 10 + n, status)
        # Where each AP is on the map, as the live device list carries it.
        positions = _sample_ap_positions(net_id)
        for n, serial in enumerate(aps, start=1):
            add_device(serial, "MR46", f"{name}-AP{n}", "wireless", 50 + n, site_status, positions[n])

        links = [_link(mx, "3", switches[0], "24")]
        for n in range(1, len(switches)):
            links.append(_link(switches[n - 1], "23", switches[n], "24"))
        for n, serial in enumerate(aps, start=1):
            links.append(_link(switches[n % len(switches)], str(n), serial, "0"))

        detail: dict[str, Any] = {
            "link_layer": {"nodes": [], "links": links},
            "appliance_settings": {"clientTrackingMethod": "MAC address", "deploymentMode": "routed"},
            "vlans": [
                {
                    "id": 10,
                    "name": "Data",
                    "subnet": f"10.{idx}.10.0/24",
                    "applianceIp": f"10.{idx}.10.1",
                    "dhcpHandling": "Run a DHCP server",
                },
                {
                    "id": 20,
                    "name": "Voice",
                    "subnet": f"10.{idx}.20.0/24",
                    "applianceIp": f"10.{idx}.20.1",
                    "dhcpHandling": "Run a DHCP server",
                },
                {
                    "id": 30,
                    "name": "Guest",
                    "subnet": f"10.{idx}.30.0/24",
                    "applianceIp": f"10.{idx}.30.1",
                    "dhcpHandling": "Run a DHCP server",
                },
                {
                    "id": 99,
                    "name": "Management",
                    "subnet": f"10.{idx}.0.0/24",
                    "applianceIp": f"10.{idx}.0.1",
                    "dhcpHandling": "Do not respond to DHCP requests",
                },
            ],
            "static_routes": [
                {
                    "name": "Lab",
                    "subnet": f"172.16.{idx}.0/24",
                    "gatewayIp": f"10.{idx}.0.11",
                    "enabled": True,
                    "inVpn": is_hub,
                }
            ],
            "site_to_site_vpn": {
                "mode": "hub" if is_hub else "spoke",
                "hubs": []
                if is_hub
                else [{"hubId": "N_1000", "useDefaultRoute": False}, {"hubId": "N_1001", "useDefaultRoute": False}],
                "subnets": [
                    {"localSubnet": f"10.{idx}.10.0/24", "useVpn": True},
                    {"localSubnet": f"10.{idx}.20.0/24", "useVpn": True},
                    {"localSubnet": f"10.{idx}.30.0/24", "useVpn": False},
                ],
            },
            "appliance_ports": [
                {
                    "number": 3,
                    "enabled": True,
                    "type": "trunk",
                    "vlan": 99,
                    "allowedVlans": "all",
                    "dropUntaggedTraffic": False,
                },
                {"number": 4, "enabled": True, "type": "access", "vlan": 10, "dropUntaggedTraffic": False},
            ],
            "l3_firewall": {
                "rules": [
                    {
                        "policy": "deny",
                        "protocol": "any",
                        "srcCidr": "VLAN(30).*",
                        "srcPort": "Any",
                        "destCidr": "10.0.0.0/8",
                        "destPort": "Any",
                        "comment": "Guest isolation",
                        "syslogEnabled": True,
                    },
                    {
                        "policy": "allow",
                        "protocol": "any",
                        "srcCidr": "Any",
                        "srcPort": "Any",
                        "destCidr": "Any",
                        "destPort": "Any",
                        "comment": "Default rule",
                        "syslogEnabled": False,
                    },
                ]
            },
            **_nat_rules(idx),
            "switch_acl": _switch_acl(idx),
            "stp": {"rstpEnabled": True, "stpBridgePriority": [{"stpPriority": 4096, "switches": [switches[0]]}]},
            "ssids": [
                {
                    "number": 0,
                    "name": "Corp",
                    "enabled": True,
                    "authMode": "8021x-radius",
                    "encryptionMode": "wpa-eap",
                    "ipAssignmentMode": "Bridge mode",
                    "useVlanTagging": True,
                    "defaultVlanId": 10,
                    "bandSelection": "Dual band operation",
                    "visible": True,
                },
                {
                    "number": 1,
                    "name": "Guest",
                    "enabled": True,
                    "authMode": "psk",
                    "encryptionMode": "wpa",
                    "ipAssignmentMode": "Bridge mode",
                    "useVlanTagging": True,
                    "defaultVlanId": 30,
                    "bandSelection": "Dual band operation",
                    "visible": True,
                },
            ],
        }
        if SAMPLE_RF_PROFILE_AP in aps:
            detail[RF_PROFILES_KEY] = [_SAMPLE_RF_PROFILE]
        if is_hub:
            detail["stacks"] = [{"id": f"stack-{idx}", "name": f"{name}-core-stack", "serials": switches[:2]}]
            detail["bgp"] = {
                "enabled": True,
                "asNumber": 65000 + idx,
                "ibgpHoldTimer": 240,
                "neighbors": [
                    {
                        "ip": f"10.{idx}.0.250",
                        "remoteAsNumber": 65100,
                        "receiveLimit": 150,
                        "allowTransit": True,
                        "ebgpHoldTimer": 180,
                        "ebgpMultihop": 2,
                    }
                ],
            }
            devices_detail[switches[0]]["routing_interfaces"] = [
                {
                    "name": "Servers",
                    "vlanId": 100,
                    "subnet": f"10.{idx}.100.0/24",
                    "interfaceIp": f"10.{idx}.100.1",
                    "defaultGateway": f"10.{idx}.0.1",
                }
            ]
            devices_detail[switches[0]]["routing_static_routes"] = [
                {"name": "Default", "subnet": "0.0.0.0/0", "nextHopIp": f"10.{idx}.0.1"}
            ]
        if idx == 0:
            # A non-Meraki core switch seen over LLDP - the kind of node that
            # correlates with Plexus inventory for SNMP/SSH enrichment.
            devices_detail[switches[0]]["lldp_cdp"] = {
                "ports": {
                    "48": {
                        "lldp": {
                            "systemName": "core-sw1.example.net",
                            "portId": "TenGigabitEthernet1/0/1",
                            "managementAddress": "10.0.0.2",
                            "systemDescription": "Cisco IOS XE Software, Catalyst 9500",
                        },
                        "cdp": {
                            "deviceId": "core-sw1.example.net",
                            "portId": "TenGigabitEthernet1/0/1",
                            "address": "10.0.0.2",
                            "platform": "cisco C9500-24Y4C",
                        },
                    }
                }
            }
        detail["clients"] = [
            {
                "mac": f"3c:22:fb:{idx:02x}:{n:02x}:{c:02x}",
                "ip": f"10.{idx}.{20 if c == 2 else 10}.{50 + n * 10 + c}",
                # The laptops are dual stack; a phone has no IPv6 address.
                "ip6": None if c == 2 else f"2001:db8:{idx}:10::{50 + n * 10 + c}",
                "ip6Local": f"fe80::3e22:fbff:fe{idx:02x}:{n:02x}{c:02x}",
                "vlan": 20 if c == 2 else 10,
                "switchport": str(c),
                "description": f"{'phone' if c == 2 else 'laptop'}-{idx}-{n}-{c}",
                "manufacturer": "Cisco" if c == 2 else "Dell",
                "status": "Online",
                "lastSeen": client_seen,
                "recentDeviceSerial": serial,
                "recentDeviceName": f"{name}-SW{n}",
            }
            for n, serial in enumerate(switches, start=1)
            for c in (1, 2, 3)
        ] + [
            {
                "mac": f"a4:83:e7:{idx:02x}:{n:02x}:01",
                "ip": f"10.{idx}.30.{100 + n}",
                "vlan": 30,
                "description": f"guest-{idx}-{n}",
                "manufacturer": "Apple",
                "ssid": "Guest",
                "status": "Online",
                "lastSeen": client_seen,
                "recentDeviceSerial": serial,
                "recentDeviceName": f"{name}-AP{n}",
            }
            for n, serial in enumerate(aps, start=1)
        ]
        # The first network's first guest failed to get on twice; every other
        # client of a network with access points had no failure.
        if aps:
            detail[FAILURES_KEY] = (
                [
                    {
                        "ssidNumber": 1,
                        "vlan": 30,
                        "clientMac": f"a4:83:e7:{idx:02x}:01:01",
                        "serial": aps[0],
                        "failureStep": step,
                        "type": kind,
                        "ts": client_seen,
                    }
                    for step, kind in (("auth", "802.1X auth fail"), ("dhcp", "no DHCP response"))
                ]
                if idx == 0
                else []
            )
        detail["firmware_upgrades"] = _sample_firmware(idx)
        networks_detail[net_id] = detail

        wan2_status = "active" if is_hub else ("failed" if idx == 3 else "ready")
        uplinks.append(
            {
                "serial": mx,
                "networkId": net_id,
                "uplinks": [
                    {
                        "interface": "wan1",
                        "status": "failed" if site_status == "offline" else "active",
                        "ip": f"198.51.100.{10 + idx}",
                        "gateway": "198.51.100.1",
                        "publicIp": f"198.51.100.{10 + idx}",
                        "primaryDns": "8.8.8.8",
                        "ipAssignedBy": "static",
                    },
                    {
                        "interface": "wan2",
                        "status": wan2_status,
                        "ip": f"203.0.113.{10 + idx}",
                        "gateway": "203.0.113.1",
                        "publicIp": f"203.0.113.{10 + idx}",
                        "primaryDns": "1.1.1.1",
                        "ipAssignedBy": "dhcp",
                    },
                ],
            }
        )
        reach = "unreachable" if site_status == "offline" else "reachable"
        peers = [
            {"networkId": f"N_{1000 + p}", "networkName": names[p], "reachability": "unreachable" if p == 5 else reach}
            for p in (range(len(names)) if is_hub else range(2))
            if p != idx
        ]
        vpn_statuses.append(
            {
                "networkId": net_id,
                "networkName": name,
                "deviceSerial": mx,
                "deviceStatus": site_status,
                "vpnMode": "hub" if is_hub else "spoke",
                "exportedSubnets": [
                    {"subnet": f"10.{idx}.10.0/24", "name": "Data"},
                    {"subnet": f"10.{idx}.20.0/24", "name": "Voice"},
                ],
                "merakiVpnPeers": peers,
                "thirdPartyVpnPeers": [{"name": "AWS-Transit", "publicIp": "192.0.2.50", "reachability": "reachable"}]
                if is_hub
                else [],
            }
        )
        for serial in switches:
            switch_ports.append(
                {
                    "serial": serial,
                    "ports": [
                        {
                            "portId": str(p),
                            "name": "Uplink" if p >= 23 else f"Access {p}",
                            "enabled": True,
                            "type": "trunk" if p >= 23 else "access",
                            "vlan": 99 if p >= 23 else 10,
                            "voiceVlan": None if p >= 23 else 20,
                            "allowedVlans": "all" if p >= 23 else "10,20",
                            "poeEnabled": p < 23,
                            "rstpEnabled": True,
                            "stpGuard": "disabled" if p >= 23 else "bpdu guard",
                        }
                        for p in range(1, 25)
                    ],
                }
            )

    return {
        "organization": {
            "id": SAMPLE_ORG_ID,
            "name": "Sample Organization (demo data)",
            "url": "https://dashboard.meraki.com/o/sample",
        },
        "networks": networks,
        "devices": devices,
        "org": {
            "device_statuses": statuses,
            # Hardware end of sale / end of support (``meraki.eox``): invented
            # dates for the first three devices, none for the rest.
            "inventory_eox": [
                {"serial": d["serial"], "eox": eox}
                for d, eox in zip(
                    devices,
                    (
                        {
                            "status": "endOfSale",
                            "endOfSaleAt": "2026-03-31T00:00:00Z",
                            "endOfSupportAt": "2031-03-31T00:00:00Z",
                        },
                        {
                            "status": "nearEndOfSupport",
                            "endOfSaleAt": "2022-06-30T00:00:00Z",
                            "endOfSupportAt": "2027-06-30T00:00:00Z",
                        },
                        {
                            "status": "endOfSupport",
                            "endOfSaleAt": "2020-01-31T00:00:00Z",
                            "endOfSupportAt": "2025-01-31T00:00:00Z",
                        },
                    ),
                    strict=False,
                )
            ],
            **_sample_wireless_reads(devices, {s["serial"] for s in statuses if s["status"] != "offline"}),
            "uplink_statuses": uplinks,
            "uplink_loss_latency": uplink_loss_latency(uplinks),
            "vpn_statuses": vpn_statuses,
            "vpn_stats": vpn_stats(vpn_statuses),
            "third_party_vpn_peers": {
                "peers": [
                    {
                        "name": "AWS-Transit",
                        "publicIp": "192.0.2.50",
                        "privateSubnets": ["172.21.0.0/16"],
                        "ikeVersion": "2",
                        "networkTags": ["hub"],
                    }
                ]
            },
            "switch_ports": switch_ports,
            # Organisation-wide, applied to traffic leaving over AutoVPN.
            "vpn_firewall": {
                "rules": [
                    _rule(
                        "deny",
                        "Any",
                        "10.1.30.0/24,10.2.30.0/24",
                        "10.0.0.0/8",
                        comment="Block guest VLANs over the VPN",
                    ),
                    dict(_DEFAULT_RULE),
                ]
            },
        },
        "networks_detail": networks_detail,
        "devices_detail": devices_detail,
        "errors": [],
        "stats": {"requests": 0, "retries": 0, "rate_limited": 0},
        "options": {"sample": True},
    }


# ── Floor plans (AP planner import) ───────────────────────────────────────────

# The network with floor plans: the first hub of ``build_sample_raw``.
SAMPLE_FLOOR_NETWORK_ID = "N_1000"
# An invented spot for the invented building (open farmland).
_SITE_CENTER = (40.0, -100.0)
# Each floor: id, name, number, meters across and down, rotation (degrees
# counter-clockwise), center offset east/north in meters, and its APs
# (number, x_pct, y_pct) on the drawing.
_SAMPLE_FLOORS = (
    (
        "fp_sample_0001",
        "Ground Floor",
        0,
        60.0,
        30.0,
        12.0,
        (0.0, 0.0),
        ((1, 0.15, 0.30), (2, 0.50, 0.25), (3, 0.82, 0.70)),
    ),
    (
        "fp_sample_0002",
        "First Floor",
        1,
        60.0,
        30.0,
        12.0,
        (0.0, 0.0),
        ((4, 0.20, 0.55), (5, 0.55, 0.40), (6, 0.85, 0.30)),
    ),
)
# APs in an annex with no floor plan: on a line, the middle one halfway
# (an annex 40 m by 20 m, 90 m east of the main building).
_ANNEX = (40.0, 20.0, 0.0, (90.0, 0.0), ((7, 0.20, 0.50), (8, 0.80, 0.50), (9, 0.50, 0.50)))
_IMAGE_PX_PER_M = 20
# The networks with no floor plan: an invented spot each (index 1 is the
# second hub, then the branches in ``_BRANCH_CITIES`` order), a building
# 30 m by 15 m there, and where on it the network's APs are (x_pct, y_pct),
# the first two far apart: the anchors of a calibration.
_OTHER_SITE_CENTERS = (
    (41.0, -96.0), (33.7, -84.4), (42.4, -71.1), (41.9, -87.6), (32.8, -96.8), (39.7, -105.0),
    (29.8, -95.4), (25.8, -80.2), (36.2, -86.8), (33.4, -112.1), (45.5, -122.7), (35.8, -78.6),
    (47.6, -122.3), (28.0, -82.5), (30.3, -97.7), (42.3, -83.0), (41.3, -95.9),
)  # fmt: skip
_OTHER_BUILDING = (30.0, 15.0)
_OTHER_AP_SPOTS = ((0.15, 0.30), (0.85, 0.70), (0.50, 0.25), (0.50, 0.80))


def _floor_network_ap_count() -> int:
    return sum(len(floor[-1]) for floor in _SAMPLE_FLOORS) + len(_ANNEX[-1])


def _sample_corners(
    width_m: float,
    height_m: float,
    rotation: float,
    offset: tuple[float, float],
    center: tuple[float, float] = _SITE_CENTER,
) -> dict:
    lat0, lng0 = center
    theta = math.radians(rotation)
    across = (math.cos(theta), math.sin(theta))  # the top edge, left to right
    down = (math.sin(theta), -math.cos(theta))  # the left edge, top to bottom

    def at(fx: float, fy: float) -> dict[str, float]:
        east = offset[0] + fx * width_m * across[0] + fy * height_m * down[0]
        north = offset[1] + fx * width_m * across[1] + fy * height_m * down[1]
        return {
            "lat": round(lat0 + math.degrees(north / EARTH_RADIUS_M), 8),
            "lng": round(lng0 + math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(lat0)))), 8),
        }

    return {
        "top_left": at(-0.5, -0.5),
        "top_right": at(0.5, -0.5),
        "bottom_left": at(-0.5, 0.5),
        "bottom_right": at(0.5, 0.5),
    }


def _sample_ap_positions(network_id: str) -> dict[int, tuple[float | None, float | None]]:
    """``(lat, lng)`` of the network's sample APs by AP number: on the
    floors and the annex of ``SAMPLE_FLOOR_NETWORK_ID``, on the network's
    one building everywhere else. ``build_sample_raw`` puts them on its
    devices; the floor plan reads copy them from there."""
    if network_id == SAMPLE_FLOOR_NETWORK_ID:
        positions: dict[int, tuple[float | None, float | None]] = {}
        for width_m, height_m, rotation, offset, aps in (*(floor[3:] for floor in _SAMPLE_FLOORS), _ANNEX):
            corners = _sample_corners(width_m, height_m, rotation, offset)
            for n, x, y in aps:
                positions[n] = pct_to_latlng(x, y, corners) or (None, None)
        return positions
    center = _OTHER_SITE_CENTERS[int(network_id.removeprefix("N_")) - 1001]
    corners = _sample_corners(*_OTHER_BUILDING, 0.0, (0.0, 0.0), center)
    return {n: pct_to_latlng(x, y, corners) or (None, None) for n, (x, y) in enumerate(_OTHER_AP_SPOTS, start=1)}


def _sample_network_aps(network_id: str) -> list[dict[str, Any]]:
    """The access points ``build_sample_raw`` gives the network, in AP
    number order, in the shape the floor plan reads carry."""
    keys = ("serial", "name", "mac", "model", "productType", "networkId", "lat", "lng")
    devices = build_sample_raw(len(_BRANCH_CITIES))["devices"]
    return [{k: d[k] for k in keys} for d in devices if d["networkId"] == network_id and d["productType"] == "wireless"]


def _ap_serial(n: int) -> str:
    return f"Q2AP-0000-{n:04d}"


def _sample_radios(n: int) -> list[dict[str, Any]]:
    """The radios of AP ``n`` in the organization radio status shape."""
    radios: list[dict[str, Any]] = [
        {
            "band": "2.4",
            "channel": {"value": (1, 6, 11)[n % 3], "width": 20, "dfs": {"isRadarDetected": False}},
            "power": {"transmit": 14 + n % 3, "eirp": {"transmit": 18 + n % 3}, "mode": "standard power"},
            "status": "UP",
        },
        {
            "band": "5",
            "channel": {"value": (36, 52, 100, 149, 44, 157)[n % 6], "width": 80 if n % 2 else 40},
            "power": {"transmit": 18 + n % 4},
            # One AP has its 5 GHz radio turned off.
            "status": "DOWN_ADMIN" if n == 3 else "UP",
        },
    ]
    if n in (5, 6):
        radios.append({"band": "6", "channel": {"value": 37 + 16 * (n - 5), "width": 160}, "power": {"transmit": 21}})
        radios[-1]["status"] = "UP"
    return radios


# The AP of the floor plan network whose 2.4 GHz radio a person set to Off on
# the dashboard's Radio settings page: its radio status still says UP.
SAMPLE_RADIO_OFF_AP = 2


# The AP whose RF profile turns its 2.4 GHz radio off, and that profile.
SAMPLE_RF_PROFILE_AP = "Q2AP-0002-0001"
_SAMPLE_RF_PROFILE: dict[str, Any] = {
    "id": "sample-rf-3",
    "networkId": "N_1002",
    "name": "5 GHz only",
    "bandSelectionType": "ap",
    "apBandSettings": {"bandOperationMode": "5ghz", "bands": {"enabled": ["5"]}, "bandSteeringEnabled": False},
    "transmission": {"enabled": True},
}


def _sample_wireless_reads(devices: list[dict], online: set[str]) -> dict[str, Any]:
    """The organization wireless reads (``wireless.py``) of the sample's
    access points: clients, channel utilization and radio status of the
    online ones, one AP with a radio set to Off and one whose RF profile
    turns a band off."""

    def share(wifi: int, other: int) -> dict[str, Any]:
        return {
            "wifi": {"percentage": wifi},
            "nonWifi": {"percentage": other},
            "total": {"percentage": wifi + other},
        }

    clients: list[dict[str, Any]] = []
    utilization: list[dict[str, Any]] = []
    radios: list[dict[str, Any]] = []
    for n, ap in enumerate(d for d in devices if d["productType"] == "wireless"):
        if ap["serial"] not in online:
            continue
        network = {"id": ap["networkId"]}
        clients.append({"serial": ap["serial"], "network": network, "counts": {"byStatus": {"online": 4 + n * 7 % 29}}})
        # The serial ends in the number of the AP in its network.
        radios.append({"serial": ap["serial"], "network": network, "radios": _sample_radios(int(ap["serial"][-4:]))})
        utilization.append(
            {
                "serial": ap["serial"],
                "mac": ap["mac"],
                "network": network,
                "byBand": [
                    {"band": "2.4", **share(18 + n * 7 % 30, 3 + n % 5)},
                    {"band": "5", **share(8 + n * 5 % 25, 1 + n % 3)},
                ],
            }
        )
    return {
        CLIENTS_KEY: clients,
        UTILIZATION_KEY: utilization,
        OVERRIDES_KEY: _sample_radio_overrides(SAMPLE_FLOOR_NETWORK_ID),
        RADIO_STATUSES_KEY: radios,
        RF_ASSIGNMENTS_KEY: [
            {
                "serial": SAMPLE_RF_PROFILE_AP,
                "network": {"id": _SAMPLE_RF_PROFILE["networkId"]},
                "rfProfile": {"id": _SAMPLE_RF_PROFILE["id"], "name": _SAMPLE_RF_PROFILE["name"]},
            }
        ],
    }


def _sample_radio_overrides(network_id: str) -> list[dict[str, Any]]:
    """The radio overrides of the floor plan network, in the shape of the
    organization radio overrides by device: one AP with 2.4 GHz off."""
    return [
        {
            "serial": _ap_serial(SAMPLE_RADIO_OFF_AP),
            "network": {"id": network_id},
            "rfProfile": {"id": "sample-rf-2"},
            "radios": [
                {
                    "enabled": False,
                    "index": "0",
                    "band": "2.4",
                    "channel": None,
                    "channelWidth": None,
                    "targetPower": -1,
                }
            ],
        }
    ]


def _add_sample_network_aps(raw: dict[str, Any], network_id: str, name: str) -> None:
    """Add the access points ``build_sample_raw`` gives the network (its
    device list is the one source of them and of their map position),
    their radios and RF profile."""
    aps = _sample_network_aps(network_id)
    for n, device in enumerate(aps, start=1):
        raw["devices"].append(dict(device))
        raw["radio_statuses"].append(
            {
                "network": {"id": network_id, "name": name},
                "serial": device["serial"],
                "lastReportedAt": "2026-01-01T00:00:00Z",
                "radios": _sample_radios(n),
            }
        )
    if not aps:
        return
    if network_id == _SAMPLE_RF_PROFILE["networkId"]:
        raw["rf_profiles"] = [_SAMPLE_RF_PROFILE]
    own = {SAMPLE_RF_PROFILE_AP: {key: _SAMPLE_RF_PROFILE[key] for key in ("id", "name")}}
    raw["rf_profile_assignments"] = [
        {
            "items": [
                {
                    "serial": device["serial"],
                    "name": device["name"],
                    "model": device["model"],
                    "network": {"id": network_id},
                    "rfProfile": own.get(device["serial"], {"id": "sample-rf-2", "name": "Branch standard"}),
                }
                for device in aps
            ],
            "meta": {"counts": {"items": {"total": len(aps), "remaining": 0}}},
        }
    ]


def build_sample_floor_plan_raw(network_id: str) -> dict[str, Any]:
    """The raw reads of one sample network, as ``floor_plans.read_network``
    gathers them (``network``, ``floor_plans``, ``devices``,
    ``radio_statuses``, ``radio_overrides``, ``rf_profile_assignments``,
    ``rf_profiles``: the one that turns a band off). Only
    ``SAMPLE_FLOOR_NETWORK_ID`` has floor plans; every other network has
    the access points of ``build_sample_raw`` (the ones the network picker
    counts), with a map position and on no floor plan, as a live network
    without floor plans reads."""
    names = _network_names(len(_BRANCH_CITIES))
    try:
        name = names[int(str(network_id).removeprefix("N_")) - 1000]
    except ValueError, IndexError:
        name = str(network_id)
    raw: dict[str, Any] = {
        "network": {"id": network_id, "name": name},
        "floor_plans": [],
        "devices": [],
        "radio_statuses": [],
        "radio_overrides": [],
        "rf_profile_assignments": [],
        "rf_profiles": [],
    }
    if network_id != SAMPLE_FLOOR_NETWORK_ID:
        _add_sample_network_aps(raw, network_id, name)
        return raw
    # AP number -> its ``build_sample_raw`` device, map position included.
    by_number = dict(enumerate(_sample_network_aps(network_id), start=1))
    for plan_id, plan_name, number, width_m, height_m, rotation, offset, aps in _SAMPLE_FLOORS:
        corners = _sample_corners(width_m, height_m, rotation, offset)
        plan_devices = [dict(by_number[n]) for n, _x, _y in aps]
        raw["floor_plans"].append(
            {
                "floorPlanId": plan_id,
                "name": plan_name,
                "floorNumber": number,
                "width": width_m,
                "height": height_m,
                "imageUrl": f"https://floorplans.example.com/sample/{plan_id}.svg?signature=sample",
                "imageExtension": "svg",
                "topLeftCorner": corners["top_left"],
                "topRightCorner": corners["top_right"],
                "bottomLeftCorner": corners["bottom_left"],
                "bottomRightCorner": corners["bottom_right"],
                "devices": plan_devices,
            }
        )
    # The annex APs are on no floor plan; the device list has every AP.
    for n, device in sorted(by_number.items()):
        raw["devices"].append(device | {"address": "1 Example Way"})
        raw["radio_statuses"].append(
            {
                "network": {"id": network_id, "name": name},
                "serial": _ap_serial(n),
                "lastReportedAt": "2026-01-01T00:00:00Z",
                "radios": _sample_radios(n),
            }
        )
    raw["radio_overrides"] = _sample_radio_overrides(network_id)
    raw["rf_profile_assignments"] = [
        {
            "items": [
                {
                    "serial": _ap_serial(n),
                    "name": f"{name}-AP{n}",
                    "model": "MR46",
                    "network": {"id": network_id},
                    "rfProfile": {"id": "sample-rf-1", "name": "Office high density"},
                }
                for n in sorted(by_number)
            ],
            "meta": {"counts": {"items": {"total": len(by_number), "remaining": 0}}},
        }
    ]
    return raw


def sample_floor_image(floor_plan_id: str) -> tuple[bytes, str] | None:
    """An invented floor drawing (SVG) for a sample floor plan: the outer
    walls, a corridor and rooms, at ``_IMAGE_PX_PER_M`` pixels a meter."""
    plan = next((p for p in _SAMPLE_FLOORS if p[0] == floor_plan_id), None)
    if plan is None:
        return None
    _plan_id, name, number, width_m, height_m, *_rest = plan
    w, h = int(width_m * _IMAGE_PX_PER_M), int(height_m * _IMAGE_PX_PER_M)
    corridor_y, corridor_h = int(h * 0.42), int(h * 0.16)
    rooms = []
    for i in range(6):
        x = int(w * i / 6)
        label_x = x + w // 12
        rooms.append(f'<rect x="{x}" y="0" width="{w // 6}" height="{corridor_y}" class="room"/>')
        rooms.append(f'<text x="{label_x}" y="{corridor_y // 2}">{number}.{i + 1:02d}</text>')
        rooms.append(
            f'<rect x="{x}" y="{corridor_y + corridor_h}" width="{w // 6}" height="{h - corridor_y - corridor_h}" class="room"/>'
        )
        rooms.append(
            f'<text x="{label_x}" y="{corridor_y + corridor_h + (h - corridor_y - corridor_h) // 2}">{number}.{i + 7:02d}</text>'
        )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        "<style>.room{fill:#f8fafc;stroke:#64748b;stroke-width:3}"
        "text{font:600 22px sans-serif;fill:#475569;text-anchor:middle}</style>"
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#ffffff"/>'
        + "".join(rooms)
        + f'<rect x="0" y="{corridor_y}" width="{w}" height="{corridor_h}" fill="#e2e8f0"/>'
        f'<text x="{w // 2}" y="{corridor_y + corridor_h // 2 + 8}">{name} (sample)</text>'
        f'<rect x="1.5" y="1.5" width="{w - 3}" height="{h - 3}" fill="none" stroke="#0f172a" stroke-width="6"/>'
        "</svg>"
    )
    return svg.encode("utf-8"), "image/svg+xml"
