"""Invented Hyper-V reports for tests: no server was read for any of it.

``CLUSTER`` is a failover cluster of two nodes, ``NODE_1`` and ``NODE_2``;
``LAB`` is a server on its own. Names, identities and addresses are made up
(documentation ranges only). ``report`` builds the report one of the servers
sends; a test changes a copy where it says so. ``health`` and ``posture``
are what the same server's agent says of Windows itself.
"""

from __future__ import annotations

import copy
from typing import Any

CLUSTER = "hv-prod"
NODE_1 = "hv-node-01"
NODE_2 = "hv-node-02"
LAB = "hv-lab-01"
ADDRESSES = {NODE_1: "192.0.2.41", NODE_2: "192.0.2.42", LAB: "192.0.2.61"}

WEB = "11111111-aaaa-4bbb-8ccc-000000000001"
DB = "11111111-aaaa-4bbb-8ccc-000000000002"
FILES = "11111111-aaaa-4bbb-8ccc-000000000003"
BUILD = "22222222-aaaa-4bbb-8ccc-000000000001"

_GIB = 2**30


def _adapter(machine: str, number: int, mac: str, addresses: list[tuple[str, str]] | None) -> dict[str, Any]:
    adapter: dict[str, Any] = {
        "id": f"Microsoft:{machine.upper()}\\0000000{number}-ADAP-4000-8000-00000000000{number}",
        "name": "Network Adapter",
        "mac": mac,
    }
    if addresses is not None:
        adapter["ip_addresses"] = [address for address, _ in addresses]
        adapter["subnets"] = [subnet for _, subnet in addresses]
    return adapter


_MACHINES: dict[str, dict[str, Any]] = {
    WEB: {
        "id": WEB.upper(),
        "name": "web-01",
        "state": "running",
        "health": "ok",
        "vcpus": 4,
        "memory_mb": 8192,
        "dynamic_memory": False,
        "cpu_percent": 25,
        "memory_assigned_mb": 8192,
        "disks": 2,
        "disk_bytes": 140 * _GIB,
        "adapters": [
            _adapter(WEB, 1, "00155D000101", [("192.0.2.121", "255.255.255.0"), ("2001:db8:20::121", "/64")]),
            # Two adapters with one label: each stays its own interface.
            _adapter(WEB, 2, "00155D000102", []),
        ],
    },
    DB: {
        "id": DB.upper(),
        "name": "db-01",
        "state": "running",
        "health": "ok",
        "vcpus": 8,
        "memory_mb": 32768,
        "dynamic_memory": True,
        "cpu_percent": 70,
        # Dynamic memory: what is assigned now, not the startup memory.
        "memory_assigned_mb": 20480,
        "disks": 1,
        # One byte over 500 GiB: rounded up once, to 501.
        "disk_bytes": 500 * _GIB + 1,
        "adapters": [_adapter(DB, 1, "00155D000201", [("192.0.2.122", "255.255.255.0")])],
    },
    FILES: {
        "id": FILES.upper(),
        "name": "files-01",
        "state": "off",
        "health": "ok",
        "vcpus": 2,
        "memory_mb": 4096,
        "dynamic_memory": False,
        "disks": 1,
        "disk_bytes": 60 * _GIB,
        # A stopped machine: its guest reports nothing.
        "adapters": [_adapter(FILES, 1, "00155D000301", None)],
    },
    BUILD: {
        "id": BUILD.upper(),
        "name": "build-01",
        "state": "running",
        "health": "ok",
        "vcpus": 2,
        "memory_mb": 2048,
        "dynamic_memory": False,
        "cpu_percent": 5,
        "memory_assigned_mb": 2048,
        "disks": 1,
        "disk_bytes": 40 * _GIB,
        "adapters": [_adapter(BUILD, 1, "00155D000401", [("198.51.100.21", "255.255.255.0")])],
    },
}
# Where each machine runs at first.
PLACEMENT = {NODE_1: (WEB, FILES), NODE_2: (DB,), LAB: (BUILD,)}


def machine(uid: str) -> dict[str, Any]:
    """A copy of one invented machine, as an agent lists it."""
    return copy.deepcopy(_MACHINES[uid])


def report(server: str, machines: tuple[str, ...] | None = None, *, storage: bool = False) -> dict[str, Any]:
    """The report ``server`` sends while it runs ``machines`` (default: the
    ones of ``PLACEMENT``). With storage, both nodes see the same volume."""
    clustered = server in (NODE_1, NODE_2)
    cluster: dict[str, Any] = {"status": "absent"}
    if clustered:
        cluster = {
            "status": "ok",
            "name": CLUSTER,
            # Windows gives a node its short name in capitals.
            "nodes": [{"name": NODE_1.upper(), "state": "up"}, {"name": NODE_2.upper(), "state": "up"}],
        }
    listed = PLACEMENT[server] if machines is None else machines
    volume = {
        "id": r"\\?\Volume{44444444-aaaa-4bbb-8ccc-000000000001}" if clustered else "local-data",
        "name": r"C:\ClusterStorage\Blue" if clustered else "D:",
        "state": "online",
        "capacity_bytes": 1_000_000_000_000,
        "free_bytes": 250_000_000_000,
    }
    return {
        "schema_version": 1,
        "kind": "virtualization",
        "distro": "windows",
        "hyperv": {
            "status": "ok",
            "machines": {"status": "ok", "rows": [machine(uid) for uid in listed]},
            "switches": {
                "status": "ok",
                "rows": [
                    {
                        "id": "33333333-AAAA-4BBB-8CCC-00000000000" + ("1" if clustered else "2"),
                        "name": "External",
                        "health": "ok",
                    }
                ],
            },
            "cluster": cluster,
            **({"storage": {"status": "ok", "rows": [volume]}} if storage else {}),
        },
    }


# Windows Server 2022 with a cumulative update, as the agent's reports name it.
RELEASE = "2022"
BASE_VERSION = "10.0.20348"
PATCHED_VERSION = "10.0.20348.2227"


def health(cpu: float | None = 35.0, memory: float | None = 60.0) -> dict[str, Any]:
    """What a server's agent says of Windows itself in its health report
    (the fields monitoring reads; a real report holds more)."""
    return {
        "schema_version": 1,
        "kind": "health",
        "distro": "windows",
        "release": RELEASE,
        "kernel": BASE_VERSION,
        "cpu_percent": cpu,
        "memory_percent": memory,
        "mounts": {},
        "services": {},
        "docker": {"status": "unavailable"},
    }


def posture() -> dict[str, Any]:
    """The fields of the agent's posture report that name the version of
    Windows with its update revision."""
    return {"schema_version": 1, "kind": "posture", "distro": "windows", "release": RELEASE, "kernel": PATCHED_VERSION}


def without_role() -> dict[str, Any]:
    """The report of a Windows server that has no Hyper-V role."""
    return {"schema_version": 1, "kind": "virtualization", "distro": "windows", "hyperv": {"status": "absent"}}
