"""Storage systems of other makers, read into the Synology NAS state.

A TrueNAS system and a NetApp ONTAP system are recognised by their device
definitions (``netcontrol/device_definitions/<type>.yaml``, which also cite
every object below). The monitoring poll reads their pools, volumes, disks
and space here, in the shape
``netcontrol.integrations.synology.snmp.parse_nas_status`` gives a Synology
NAS, so the same code stores it (``host_vendor_status``, kind
``synology_dsm``: "a NAS's state", whatever the maker), emits the
``synology_*`` metric samples and raises and clears the built-in NAS alerts
(storage problem, volume nearly full, disk temperature).

Two readers, one per source:

* ``truenas``: the TRUENAS-MIB file TrueNAS publishes (enterprise 50536).
  ``zpoolTable`` gives each pool's name and health; the pool's space is the
  ``used`` and ``available`` of the dataset that carries the pool's name in
  ``datasetTable``; ``hddTempTable`` gives each drive's temperature.
* ``netapp``: the objects of NetApp's custom MIB that NetApp's knowledge
  base names without a sign-in: five columns of the ``df`` table, one row
  per volume or aggregate, its capacity in use and its size.

A QNAP NAS has a definition and no reader: QNAP publishes its MIB only as a
download from the NAS itself, so none of its storage objects was reviewed.

What this module adds to the Synology state: ``reader``. Every Synology
key is there; one the maker's source does not give is None or empty, never
0, so it raises no alert and clears none. A table not read to its end is
None, as in a Synology state.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from netcontrol.integrations.synology import snmp as synology
from netcontrol.power_units import _rows, _text
from netcontrol.routes.snmp import snmp_int

Get = Callable[[tuple[str, ...]], Awaitable[dict]]
WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]

# The vendor status row and the poll result key these states are kept
# under: the Synology NAS's, read by the device page, the host health
# reasons, the metric samples and the alert checks alike.
STATUS_KIND = synology.STATUS_KIND
RESULT_KEY = synology.RESULT_KEY
WALK_ROWS = synology.TABLE_MAX_ROWS
MAX_LABEL = 40

# ── TRUENAS-MIB ──────────────────────────────────────────────────────────────

_TRUENAS = "1.3.6.1.4.1.50536"
ZPOOL_NAME = f"{_TRUENAS}.1.1.1.1.2"  # zpoolName
ZPOOL_HEALTH = f"{_TRUENAS}.1.1.1.1.3"  # zpoolHealth: "The health of the zpool", a text
DATASET_DESCR = f"{_TRUENAS}.1.6.1.1.2"  # datasetDescr
DATASET_USED = f"{_TRUENAS}.1.6.1.1.3"  # datasetUsedBytes: "The zfs used property value"
DATASET_AVAILABLE = f"{_TRUENAS}.1.6.1.1.4"  # datasetAvailableBytes
HDD_TEMP_DEVICE = f"{_TRUENAS}.3.1.2"  # hddTempDevice
HDD_TEMP_VALUE = f"{_TRUENAS}.3.1.3"  # hddTempValue: "The temperature of this HDD in mC"
# The MIB lists no value of zpoolHealth. OpenZFS zpoolconcepts(7): "A
# pool's health status is described by one of three states: online,
# degraded, or faulted." Any other text is shown and held, not judged.
ZPOOL_HEALTH_CLASSES: dict[str, tuple[str, str]] = {
    "online": ("Online", synology.OK),
    "degraded": ("Degraded", synology.DEGRADED),
    "faulted": ("Faulted", synology.FAILED),
}

# ── NetApp custom MIB (the df table) ─────────────────────────────────────────

_NETAPP_DF = "1.3.6.1.4.1.789.1.5.4.1"
DF_FILE_SYS = f"{_NETAPP_DF}.2"  # dfFileSys: the volume's or aggregate's name
DF_PERCENT_CAPACITY = f"{_NETAPP_DF}.6"  # dfPerCentKBytesCapacity
DF64_TOTAL_KBYTES = f"{_NETAPP_DF}.29"  # df64TotalKBytes
DF64_USED_KBYTES = f"{_NETAPP_DF}.30"  # df64UsedKBytes
DF64_AVAIL_KBYTES = f"{_NETAPP_DF}.31"  # df64AvailKBytes
_KBYTE = 1024
# ONTAP keeps a volume's Snapshot copies under its ``.snapshot`` directory;
# such a row is the Snapshot reserve, which may hold more than its size. It
# is left out: Plexus's choice, the knowledge base says nothing of the row.
_SNAPSHOT_SUFFIX = ".snapshot"

_ENUM_KEYS = (
    "system_status",
    "power_status",
    "system_fan_status",
    "cpu_fan_status",
    "thermal_status",
    "ha_cluster_status",
    "ha_heartbeat_status",
)


def _enum(prefix: str, label: str = "", kind: str = "") -> dict[str, Any]:
    """A state the source gives as text or not at all: no code."""
    return {prefix: None, f"{prefix}_label": label, f"{prefix}_class": kind}


def _state(reader: str, disks: list[dict[str, Any]] | None, volumes: list[dict[str, Any]] | None) -> dict[str, Any]:
    """A storage system's state: every key of a Synology NAS state (None or
    empty where the source has no such reading) and ``reader``."""
    status: dict[str, Any] = {
        "reader": reader,
        "model": "",
        "serial": "",
        "version": "",
        "dsm_version": "",
        "upgrade_available": None,
        "upgrade_available_label": "",
        "temperature_c": None,
    }
    for key in _ENUM_KEYS:
        status.update(_enum(key))
    status.update({"disks": disks, "volumes": volumes, "expansion_units": None})
    return status


def _disk(index: str, name: str, temperature_c: float | None) -> dict[str, Any]:
    disk: dict[str, Any] = {
        "index": index,
        "name": name or f"Disk {index}",
        "model": "",
        "type": "",
        "role": "",
        "role_label": "",
        "role_class": "",
        "temperature_c": temperature_c,
        "bad_sectors": None,
        "retries": None,
        "identify_failures": None,
        "remaining_life": None,
    }
    disk.update(_enum("status"))
    disk.update(_enum("health"))
    return disk


def _volume(
    index: str,
    name: str,
    *,
    free: int | None = None,
    total: int | None = None,
    used_pct: float | None = None,
    label: str = "",
    kind: str = "",
) -> dict[str, Any]:
    if used_pct is None and free is not None and total and total > 0:
        used_pct = round((total - free) / total * 100, 1)
    volume: dict[str, Any] = {
        "index": index,
        "name": name or f"Storage {index}",
        # Each row is judged for space: a pool and a volume alike.
        "is_volume": True,
        "free_bytes": free,
        "total_bytes": total,
        "used_pct": used_pct,
        "hotspares": None,
    }
    volume.update(_enum("status", label, kind))
    volume.update(_enum("summary"))
    return volume


async def _table(walk_table: WalkTable, *columns: str) -> list[dict[str, Any]] | None:
    """The walked columns by row index, in the order given; None when one
    of them was not read to its end."""
    out = []
    for column in columns:
        rows, complete = await walk_table(column, WALK_ROWS)
        if not complete:
            return None
        out.append(_rows(rows, column))
    return out


def _whole(raw: Any) -> int | None:
    """A reading that is a whole number and not negative."""
    value = snmp_int(raw)
    return value if value is not None and value >= 0 else None


async def read_truenas(_get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """A TrueNAS system's pools, their space and its drive temperatures
    (TRUENAS-MIB); ``{}`` when it answers none of them."""
    pools = await _table(walk_table, ZPOOL_NAME, ZPOOL_HEALTH)
    datasets = await _table(walk_table, DATASET_DESCR, DATASET_USED, DATASET_AVAILABLE)
    drives = await _table(walk_table, HDD_TEMP_DEVICE, HDD_TEMP_VALUE)
    if not any(column for table in (pools, datasets, drives) for column in table or ()):
        return {}

    volumes: list[dict[str, Any]] | None = None
    # The pools' health without their space would clear a "nearly full"
    # alert unread: both tables, or neither.
    if pools is not None and datasets is not None:
        names, health = pools
        descr, used, available = datasets
        # The dataset that carries a pool's name holds the pool's own
        # ``used`` and ``available`` (every dataset below it included).
        by_name = {_text(raw): index for index, raw in descr.items()}
        volumes = []
        for index in {**names, **health}:
            name = _text(names.get(index))
            word = _text(health.get(index))
            label, kind = ZPOOL_HEALTH_CLASSES.get(word.lower(), (word[:MAX_LABEL], synology.UNKNOWN if word else ""))
            root = by_name.get(name) if name else None
            used_bytes = _whole(used.get(root)) if root is not None else None
            free_bytes = _whole(available.get(root)) if root is not None else None
            total = used_bytes + free_bytes if used_bytes is not None and free_bytes is not None else None
            volumes.append(
                _volume(
                    index, name, free=free_bytes if total is not None else None, total=total, label=label, kind=kind
                )
            )

    disks: list[dict[str, Any]] | None = None
    if drives is not None:
        devices, values = drives
        disks = []
        for index in {**devices, **values}:
            milli = _whole(values.get(index))
            disks.append(_disk(index, _text(devices.get(index)), round(milli / 1000, 1) if milli is not None else None))
    return _state("truenas", disks, volumes)


async def read_netapp(_get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """A NetApp ONTAP system's volumes and aggregates with their space (the
    ``df`` table of NetApp's custom MIB); ``{}`` when it answers no row."""
    table = await _table(
        walk_table, DF_FILE_SYS, DF_PERCENT_CAPACITY, DF64_TOTAL_KBYTES, DF64_USED_KBYTES, DF64_AVAIL_KBYTES
    )
    if table is None:
        # Asked and cut short: a state that neither raises nor clears.
        return _state("netapp", None, None)
    names, percent, totals, _used, available = table
    if not names:
        return {}
    volumes = []
    for index, raw in names.items():
        name = _text(raw)
        if name.rstrip("/").endswith(_SNAPSHOT_SUFFIX):
            continue
        total, free = _whole(totals.get(index)), _whole(available.get(index))
        pct = _whole(percent.get(index))
        volumes.append(
            _volume(
                index,
                name,
                free=free * _KBYTE if free is not None else None,
                total=total * _KBYTE if total is not None else None,
                # The system's own figure where it gives one within range.
                used_pct=float(pct) if pct is not None and pct <= 100 else None,
            )
        )
    return _state("netapp", None, volumes)


# Device type -> its reader. The types are the device definitions' own.
READERS: dict[str, Callable[[Get, WalkTable], Awaitable[dict[str, Any]]]] = {
    "truenas": read_truenas,
    "netapp_ontap": read_netapp,
}
DEVICE_TYPES: frozenset[str] = frozenset(READERS)


async def read_status(device_type: str, get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """The storage state of a host of one of ``DEVICE_TYPES`` with the
    poll's ``get`` and ``walk_table``; ``{}`` when it answered nothing."""
    return await READERS[device_type](get, walk_table)
