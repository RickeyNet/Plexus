"""Invented F5 BIG-IP answers for tests and demos.

Nothing here was read from a device: every name is made up and every address
is from a documentation range (192.0.2.0/24, 198.51.100.0/24,
203.0.113.0/24). The shapes follow the vendor's published pages as the
design records them
(``docs/superpowers/specs/2026-12-31-f5-big-ip-integration-design.md``);
the field names of the status answers are the ones the design marks
``[lab]``, so they are placeholders for a recorded answer, not a statement
of what a device sends.

``collections()`` gives the items of each configuration collection by path,
``statistics()`` the body of each status read by path. Each item also
carries properties the collector must drop (``kind``, ``selfLink``,
``generation``), as a device sends them.
"""

from __future__ import annotations

import copy
from typing import Any

from netcontrol.integrations.bigip.collector import NETWORK_READS, READS, self_device, statistics_tree

BIGIP_URL = "https://bigip-a.example.com"
SAMPLE_USERNAME = "plexus-audit"
SAMPLE_PASSWORD = "invented-sample-password"
SAMPLE_VERSION = "17.1.1"

DEVICE_A = "/Common/bigip-a.example.com"
DEVICE_B = "/Common/bigip-b.example.com"
FAILOVER_GROUP = "/Common/failover-pair"
TRAFFIC_GROUP = "/Common/traffic-group-1"

VS_WWW_HTTPS = "/Common/vs_www_https"
VS_WWW_HTTP = "/Common/vs_www_http"
VS_SHOP = "/Shop/vs_shop_https"
VS_API = "/Shop/vs_api"
VS_PARKED = "/Common/vs_parked"

# Two partitions hold a pool named "web".
POOL_COMMON_WEB = "/Common/web"
POOL_SHOP_WEB = "/Shop/web"
POOL_API = "/Shop/api"

DEVICE_PATH = "/mgmt/tm/cm/device"
DEVICE_GROUP_PATH = "/mgmt/tm/cm/device-group"
TRAFFIC_GROUP_PATH = "/mgmt/tm/cm/traffic-group"
TRAFFIC_GROUP_STATUS_PATH = "/mgmt/tm/cm/traffic-group/stats"
SYNC_STATUS_PATH = "/mgmt/tm/cm/sync-status"
FAILOVER_STATUS_PATH = "/mgmt/tm/cm/failover-status"
VIRTUAL_PATH = "/mgmt/tm/ltm/virtual"
VIRTUAL_STATUS_PATH = "/mgmt/tm/ltm/virtual/stats"
POOL_PATH = "/mgmt/tm/ltm/pool"
POOL_STATUS_PATH = "/mgmt/tm/ltm/pool/members/stats"
VOLUME_PATH = "/mgmt/tm/sys/software/volume"
SELF_IP_PATH = "/mgmt/tm/net/self"
ROUTE_PATH = "/mgmt/tm/net/route"
SNAT_POOL_PATH = "/mgmt/tm/ltm/snatpool"

# The network of the pair: clients reach the virtual addresses on the
# external VLAN, the pool members are on the internal one.
VLAN_EXTERNAL = "/Common/external"
VLAN_INTERNAL = "/Common/internal"
SELF_EXTERNAL = "203.0.113.2"
SELF_INTERNAL = "198.51.100.2"
FLOATING_INTERNAL = "198.51.100.1"
GATEWAY = "203.0.113.254"
SNAT_POOL = "/Shop/snat_shop"
SNAT_POOL_ADDRESS = "198.51.100.5"


def _link(path: str, full_path: str = "") -> str:
    tail = "/" + full_path.replace("/", "~") if full_path else ""
    return f"https://localhost{path}{tail}"


def _named(path: str, full_path: str, kind: str, **properties: Any) -> dict[str, Any]:
    _, partition, name = full_path.split("/")
    return {
        "kind": kind,
        "name": name,
        "partition": partition,
        "fullPath": full_path,
        "generation": 1,
        "selfLink": _link(path, full_path) + "?ver=" + SAMPLE_VERSION,
        **properties,
    }


def _device(full_path: str, *, is_self: bool, management_ip: str, state: str, chassis: str) -> dict[str, Any]:
    return _named(
        DEVICE_PATH,
        full_path,
        "tm:cm:device:devicestate",
        hostname=full_path.rsplit("/", 1)[1],
        selfDevice="true" if is_self else "false",
        managementIp=management_ip,
        version=SAMPLE_VERSION,
        build="0.0.6",
        edition="Point Release 1",
        product="BIG-IP",
        platformId="Z100",
        marketingName="BIG-IP Virtual Edition",
        chassisId=chassis,
        chassisType="individual",
        baseMac="00:00:5e:00:53:0a" if is_self else "00:00:5e:00:53:0b",
        failoverState=state,
        configsyncIp="192.0.2.21" if is_self else "192.0.2.22",
        unicastAddress=[{"ip": "192.0.2.21" if is_self else "192.0.2.22", "port": 1026}],
        mirrorIp="any6",
        activeModules=["Local Traffic Manager, VE"],
        timeZone="UTC",
    )


def _virtual(full_path: str, destination: str, *, pool: str = "", disabled: bool = False) -> dict[str, Any]:
    item = _named(
        VIRTUAL_PATH,
        full_path,
        "tm:ltm:virtual:virtualstate",
        destination=destination,
        mask="255.255.255.255",
        source="0.0.0.0/0",
        ipProtocol="tcp",
        translateAddress="enabled",
        translatePort="enabled",
        sourcePort="preserve",
        sourceAddressTranslation={"type": "automap"},
        vlansDisabled=True,
        rules=["/Common/redirect_to_https"] if destination.endswith(":80") else [],
        profilesReference={
            "link": _link(VIRTUAL_PATH, full_path) + "/profiles",
            "isSubcollection": True,
            "items": [
                {
                    "kind": "tm:ltm:virtual:profiles:profilesstate",
                    "name": "tcp",
                    "partition": "Common",
                    "fullPath": "/Common/tcp",
                    "context": "all",
                    "generation": 1,
                }
            ],
        },
    )
    item["disabled" if disabled else "enabled"] = True
    if pool:
        item["pool"] = pool
    return item


def _member(name: str, address: str, *, session: str = "monitor-enabled", state: str = "up") -> dict[str, Any]:
    return {
        "kind": "tm:ltm:pool:members:membersstate",
        "name": name,
        "partition": "Common",
        "fullPath": f"/Common/{name}",
        "generation": 1,
        "address": address,
        "session": session,
        "state": state,
        "priorityGroup": 0,
        "ratio": 1,
        "connectionLimit": 0,
        "monitor": "default",
        "ephemeral": "false",
    }


def _pool(full_path: str, members: list[dict[str, Any]], monitor: str = "/Common/http") -> dict[str, Any]:
    return _named(
        POOL_PATH,
        full_path,
        "tm:ltm:pool:poolstate",
        monitor=monitor,
        loadBalancingMode="round-robin",
        minActiveMembers=0,
        minUpMembers=0,
        allowNat="yes",
        allowSnat="yes",
        membersReference={
            "link": _link(POOL_PATH, full_path) + "/members",
            "isSubcollection": True,
            "items": members,
        },
    )


_DEVICES = [
    _device(DEVICE_A, is_self=True, management_ip="192.0.2.11", state="active", chassis="invented-chassis-a"),
    _device(DEVICE_B, is_self=False, management_ip="192.0.2.12", state="standby", chassis="invented-chassis-b"),
]

_DEVICE_GROUPS = [
    _named(
        DEVICE_GROUP_PATH,
        FAILOVER_GROUP,
        "tm:cm:device-group:device-groupstate",
        type="sync-failover",
        autoSync="disabled",
        networkFailover="enabled",
        hidden="false",
        devicesReference={
            "link": _link(DEVICE_GROUP_PATH, FAILOVER_GROUP) + "/devices",
            "isSubcollection": True,
            "items": [
                {"name": path.rsplit("/", 1)[1], "partition": "Common", "fullPath": path, "generation": 1}
                for path in (DEVICE_A, DEVICE_B)
            ],
        },
    ),
    _named(
        DEVICE_GROUP_PATH,
        "/Common/device_trust_group",
        "tm:cm:device-group:device-groupstate",
        type="sync-only",
        autoSync="enabled",
        networkFailover="disabled",
        hidden="true",
        devicesReference={
            "link": _link(DEVICE_GROUP_PATH, "/Common/device_trust_group") + "/devices",
            "isSubcollection": True,
            "items": [
                {"name": path.rsplit("/", 1)[1], "partition": "Common", "fullPath": path, "generation": 1}
                for path in (DEVICE_A, DEVICE_B)
            ],
        },
    ),
]

_TRAFFIC_GROUPS = [
    _named(
        TRAFFIC_GROUP_PATH,
        TRAFFIC_GROUP,
        "tm:cm:traffic-group:traffic-groupstate",
        isFloating="true",
        failoverMethod="ha-order",
        mac="none",
        unitId=1,
        autoFailbackEnabled="false",
    ),
    _named(
        TRAFFIC_GROUP_PATH,
        "/Common/traffic-group-local-only",
        "tm:cm:traffic-group:traffic-groupstate",
        isFloating="false",
        failoverMethod="ha-order",
        mac="none",
        unitId=0,
        autoFailbackEnabled="false",
    ),
]

_VIRTUALS = [
    _virtual(VS_WWW_HTTPS, "/Common/203.0.113.10:443", pool=POOL_COMMON_WEB),
    _virtual(VS_WWW_HTTP, "/Common/203.0.113.10:80"),
    _virtual(VS_SHOP, "/Shop/203.0.113.20:443", pool=POOL_SHOP_WEB),
    _virtual(VS_API, "/Shop/203.0.113.21:443", pool=POOL_API),
    _virtual(VS_PARKED, "/Common/203.0.113.30:443", pool=POOL_COMMON_WEB, disabled=True),
]

_POOLS = [
    _pool(
        POOL_COMMON_WEB,
        [_member("198.51.100.11:80", "198.51.100.11"), _member("198.51.100.12:80", "198.51.100.12")],
    ),
    _pool(
        POOL_SHOP_WEB,
        [
            _member("198.51.100.21:8080", "198.51.100.21"),
            _member("198.51.100.22:8080", "198.51.100.22", state="down"),
            _member("198.51.100.23:8080", "198.51.100.23", session="user-disabled"),
        ],
    ),
    _pool(POOL_API, [_member("198.51.100.31:8443", "198.51.100.31")], monitor="/Common/https"),
]

_VOLUMES = [
    {
        "kind": "tm:sys:software:volume:volumestate",
        "name": "HD1.1",
        "active": True,
        "product": "BIG-IP",
        "version": SAMPLE_VERSION,
        "build": "0.0.6",
        "basebuild": "0.0.6",
        "status": "complete",
        "generation": 1,
    },
    {
        "kind": "tm:sys:software:volume:volumestate",
        "name": "HD1.2",
        "product": "BIG-IP",
        "version": "16.1.4",
        "build": "0.0.5",
        "basebuild": "0.0.5",
        "status": "complete",
        "generation": 1,
    },
]


def _self_ip(name: str, address: str, vlan: str, *, floating: bool = False) -> dict[str, Any]:
    return _named(
        SELF_IP_PATH,
        f"/Common/{name}",
        "tm:net:self:selfstate",
        address=address,
        vlan=vlan,
        floating="enabled" if floating else "disabled",
        trafficGroup=TRAFFIC_GROUP if floating else "/Common/traffic-group-local-only",
    )


_SELF_IPS = [
    _self_ip("self_external", f"{SELF_EXTERNAL}/24", VLAN_EXTERNAL),
    _self_ip("self_internal", f"{SELF_INTERNAL}/24", VLAN_INTERNAL),
    _self_ip("float_internal", f"{FLOATING_INTERNAL}/24", VLAN_INTERNAL, floating=True),
]

_ROUTES = [
    _named(ROUTE_PATH, "/Common/default_gateway", "tm:net:route:routestate", network="default", gw=GATEWAY),
]

_SNAT_POOLS = [
    _named(
        SNAT_POOL_PATH, SNAT_POOL, "tm:ltm:snatpool:snatpoolstate", members=[f"/Common/{SNAT_POOL_ADDRESS}"]
    ),
]


def collections() -> dict[str, list[dict[str, Any]]]:
    """The items of each configuration collection, by path (a fresh copy)."""
    return copy.deepcopy(
        {
            DEVICE_PATH: _DEVICES,
            DEVICE_GROUP_PATH: _DEVICE_GROUPS,
            TRAFFIC_GROUP_PATH: _TRAFFIC_GROUPS,
            VIRTUAL_PATH: _VIRTUALS,
            POOL_PATH: _POOLS,
            VOLUME_PATH: _VOLUMES,
            SELF_IP_PATH: _SELF_IPS,
            ROUTE_PATH: _ROUTES,
            SNAT_POOL_PATH: _SNAT_POOLS,
        }
    )


def _fields(**fields: Any) -> dict[str, Any]:
    """One object of a status answer: text as ``description``, a number as
    ``value``."""
    return {
        "nestedStats": {
            "entries": {
                name: ({"value": value} if isinstance(value, int) else {"description": value})
                for name, value in fields.items()
            }
        }
    }


def _status(availability: str, enabled: str, reason: str) -> dict[str, Any]:
    return {
        "status.availabilityState": availability,
        "status.enabledState": enabled,
        "status.statusReason": reason,
    }


def _stats_link(path: str, full_path: str) -> str:
    return _link(path, full_path) + "/stats"


def _virtual_status() -> dict[str, Any]:
    rows = {
        VS_WWW_HTTPS: _status("available", "enabled", "The virtual server is available"),
        VS_WWW_HTTP: _status("unknown", "enabled", "The children pool member(s) either don't have service checking"),
        VS_SHOP: _status("available", "enabled", "The virtual server is available"),
        VS_API: _status("offline", "enabled", "The children pool member(s) are down"),
        VS_PARKED: _status("available", "disabled", "The virtual server is available"),
    }
    return {
        "kind": "tm:ltm:virtual:virtualcollectionstats",
        "selfLink": _link(VIRTUAL_STATUS_PATH),
        "entries": {
            _stats_link(VIRTUAL_PATH, path): _fields(
                tmName=path, **{"clientside.bitsIn": 8000, "clientside.bitsOut": 64000, "clientside.curConns": 5}, **row
            )
            for path, row in rows.items()
        },
    }


def _member_status(pool: str, address: str, port: int, monitor: str, row: dict[str, Any]) -> dict[str, Any]:
    return _fields(addr=address, port=port, nodeName=f"/Common/{address}", poolName=pool, monitorStatus=monitor, **row)


def _pool_status() -> dict[str, Any]:
    def pool(path: str, row: dict[str, Any], members: list[tuple[str, str, int, str, dict[str, Any]]]) -> Any:
        entry = _fields(
            tmName=path,
            activeMemberCnt=sum(1 for member in members if member[3] == "up"),
            availableMemberCnt=len(members),
            memberCnt=len(members),
            **{"serverside.bitsIn": 4000, "serverside.bitsOut": 32000, "serverside.curConns": 3},
            **row,
        )
        nested: dict[str, Any] = {}
        for name, address, port, monitor, member_row in members:
            nested[f"{_link(POOL_PATH, path)}/members/~Common~{name}/stats"] = _member_status(
                path, address, port, monitor, member_row
            )
        entry["nestedStats"]["entries"]["members"] = {"nestedStats": {"entries": nested}}
        return entry

    up = _status("available", "enabled", "Pool member is available")
    down = _status("offline", "enabled", "Pool member has been marked down by a monitor")
    parked = _status("available", "disabled", "Pool member is available, user disabled")
    return {
        "kind": "tm:ltm:pool:members:memberscollectionstats",
        "selfLink": _link(POOL_STATUS_PATH),
        "entries": {
            _stats_link(POOL_PATH, POOL_COMMON_WEB): pool(
                POOL_COMMON_WEB,
                _status("available", "enabled", "The pool is available"),
                [
                    ("198.51.100.11:80", "198.51.100.11", 80, "up", up),
                    ("198.51.100.12:80", "198.51.100.12", 80, "up", up),
                ],
            ),
            _stats_link(POOL_PATH, POOL_SHOP_WEB): pool(
                POOL_SHOP_WEB,
                _status("available", "enabled", "The pool is available"),
                [
                    ("198.51.100.21:8080", "198.51.100.21", 8080, "up", up),
                    ("198.51.100.22:8080", "198.51.100.22", 8080, "down", down),
                    ("198.51.100.23:8080", "198.51.100.23", 8080, "up", parked),
                ],
            ),
            _stats_link(POOL_PATH, POOL_API): pool(
                POOL_API,
                _status("offline", "enabled", "The children pool member(s) are down"),
                [("198.51.100.31:8443", "198.51.100.31", 8443, "down", down)],
            ),
        },
    }


def statistics() -> dict[str, dict[str, Any]]:
    """The body of each status read, by path (a fresh copy)."""
    return copy.deepcopy(
        {
            VIRTUAL_STATUS_PATH: _virtual_status(),
            POOL_STATUS_PATH: _pool_status(),
            TRAFFIC_GROUP_STATUS_PATH: {
                "kind": "tm:cm:traffic-group:traffic-groupcollectionstats",
                "entries": {
                    f"{_link(TRAFFIC_GROUP_PATH, TRAFFIC_GROUP)}:{device.replace('/', '~')}/stats": _fields(
                        deviceName=device, trafficGroup=TRAFFIC_GROUP, failoverState=state, next="false"
                    )
                    for device, state in ((DEVICE_A, "active"), (DEVICE_B, "standby"))
                },
            },
            SYNC_STATUS_PATH: {
                "kind": "tm:cm:sync-status:sync-statusstats",
                "entries": {
                    _link(SYNC_STATUS_PATH) + "/0": _fields(
                        color="green", mode="high-availability", status="In Sync", summary="All devices in sync"
                    )
                },
            },
            FAILOVER_STATUS_PATH: {
                "kind": "tm:cm:failover-status:failover-statusstats",
                "entries": {
                    _link(FAILOVER_STATUS_PATH) + "/0": _fields(color="green", status="ACTIVE", summary="1/1 active")
                },
            },
        }
    )


def build_sample_raw() -> dict[str, Any]:
    """Use the same field allow-lists as a live read, without any connection."""
    config, status = collections(), statistics()
    raw: dict[str, Any] = {"address": BIGIP_URL, "complete": True}
    for read in READS:
        path = read.paths[0]
        if read.shape:
            raw[read.key] = [read.shape(item) for item in config[path]]
        else:
            raw[read.key] = statistics_tree(status[path]["entries"])
    raw["source"] = self_device(raw["devices"])
    raw["network"] = {"parts": {}}
    for read in NETWORK_READS:
        assert read.shape is not None
        raw["network"][read.key] = [read.shape(item) for item in config[read.paths[0]]]
    return raw
