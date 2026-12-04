"""Synology NAS (DSM) state over SNMP (Synology MIBs, enterprise 6574).

The monitoring poll reads these objects from a host of type ``synology_dsm``
(``netcontrol/routes/monitoring.py``), stores the result as the host's
vendor status (``host_vendor_status``, shown on the device page), emits the
numbers as metric samples (kept and rolled up like CPU and memory) and
raises the built-in NAS alerts below into ``monitoring_alerts``. CPU,
memory, uptime and interfaces come from the poll's generic HOST-RESOURCES /
IF-MIB read, as for any Linux SNMP agent; nothing here reads them again.

Every object identifier and enum value is from Synology's "DSM SNMP MIB
Guide" (MIB_Guide, last updated Nov 17, 2026) and the MIB files Synology
publishes beside it (Synology_MIB_File.zip):

SYNOLOGY-SYSTEM-MIB, scalars (the poll GETs the ``.0`` instance):

  systemStatus      1.3.6.1.4.1.6574.1.1    Normal(1) Failed(2): system partition
  temperature       1.3.6.1.4.1.6574.1.2    Integer, °C (the MIB: "uses Celsius degree")
  powerStatus       1.3.6.1.4.1.6574.1.3    Normal(1) Failed(2): a power supply failed
  systemFanStatus   1.3.6.1.4.1.6574.1.4.1  Normal(1) Failed(2)
  cpuFanStatus      1.3.6.1.4.1.6574.1.4.2  Normal(1) Failed(2)
  modelName         1.3.6.1.4.1.6574.1.5.1  String
  serialNumber      1.3.6.1.4.1.6574.1.5.2  String
  version           1.3.6.1.4.1.6574.1.5.3  String ("The version of this DSM"; format not documented)
  upgradeAvailable  1.3.6.1.4.1.6574.1.5.4  Available(1) Unavailable(2) Connecting(3) Disconnected(4) Others(5)
  thermalStatus     1.3.6.1.4.1.6574.1.8    Normal(1) Failed(2)

SYNOLOGY-DISK-MIB, diskTable (entry 1.3.6.1.4.1.6574.2.1.1, walked once):

  .3 diskModel  .4 diskType  .5 diskStatus (Table 3-4)  .6 diskTemperature (°C)
  .7 diskRole (data, hotspare, ssd_cache, none, unknown)  .8 diskRetry
  .9 diskBadSector  .10 diskIdentifyFail  .11 diskRemainLife  .12 diskName
  .13 diskHealthStatus (Table 3-6)

SYNOLOGY-RAID-MIB, raidTable (entry 1.3.6.1.4.1.6574.3.1.1, walked once): one
row per volume, storage pool and dual pool:

  .2 raidName  .3 raidStatus (Table 3-8)  .4 raidFreeSize (bytes)
  .5 raidTotalSize (bytes)  .6 raidHotspareCnt (below 0: an error)
  .7 raidSummary (Table 3-9, DSM Enterprise; used instead of raidStatus)

SYNOLOGY-EBOX-MIB, eboxTable (entry 1.3.6.1.4.1.6574.105.1.1): expansion units

  .2 eboxModel  .3 eboxPower  .4 eboxRedundantPower (Table 3-18)

SYNOLOGY-SHA-MIB, scalars of a High Availability cluster:

  clusterStatus    1.3.6.1.4.1.6574.106.5  normal(0) warning(1) critical(2) upgrading(3) processing(4)
  heartbeatStatus  1.3.6.1.4.1.6574.106.6  normal(0) abnormal(1) disconnected(2) empty(3)

Every enum value is put in one class: ``ok``; ``degraded`` and ``failed``
(both alert, as a warning and as critical); ``action`` (an operator task
running: repairing, expanding, scrubbing, upgrading); ``unused`` (not in
use or not present: a drive not initialized, an HA box without a passive
server); ``unknown`` (a value the guide does not list). An ``action`` or
``unknown`` item neither raises nor clears its check's alert.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from netcontrol.integrations.opnsense.normalize import DISK_FULL_PCT
from netcontrol.integrations.software.versions import dsm_version
from netcontrol.routes.snmp import (
    SYNOLOGY_DEVICE_TYPE,
    SYNOLOGY_MODEL_OID,
    SYNOLOGY_SERIAL_OID,
    SYNOLOGY_VERSION_OID,
    _snmp_str,
    oid_sort_key,
    real_serial,
    snmp_int,
)
from netcontrol.snmp_health import get_all, rows_by_index

# The kind of the vendor status row (``host_vendor_status.kind``) and the
# key of the poll result that carries the state.
STATUS_KIND = SYNOLOGY_DEVICE_TYPE
RESULT_KEY = "synology"

SYSTEM_OIDS: dict[str, str] = {
    "system_status": "1.3.6.1.4.1.6574.1.1",  # systemStatus
    "temperature": "1.3.6.1.4.1.6574.1.2",  # temperature
    "power_status": "1.3.6.1.4.1.6574.1.3",  # powerStatus
    "system_fan_status": "1.3.6.1.4.1.6574.1.4.1",  # systemFanStatus
    "cpu_fan_status": "1.3.6.1.4.1.6574.1.4.2",  # cpuFanStatus
    "model": SYNOLOGY_MODEL_OID,  # modelName
    "serial": SYNOLOGY_SERIAL_OID,  # serialNumber
    "version": SYNOLOGY_VERSION_OID,  # version
    "upgrade_available": "1.3.6.1.4.1.6574.1.5.4",  # upgradeAvailable
    "thermal_status": "1.3.6.1.4.1.6574.1.8",  # thermalStatus
    "ha_cluster_status": "1.3.6.1.4.1.6574.106.5",  # clusterStatus (SYNOLOGY-SHA-MIB)
    "ha_heartbeat_status": "1.3.6.1.4.1.6574.106.6",  # heartbeatStatus (SYNOLOGY-SHA-MIB)
}
DISK_ENTRY_OID = "1.3.6.1.4.1.6574.2.1.1"
DISK_COLUMNS: dict[str, int] = {
    "model": 3,
    "type": 4,
    "status": 5,
    "temperature": 6,
    "role": 7,
    "retries": 8,
    "bad_sectors": 9,
    "identify_failures": 10,
    "remaining_life": 11,
    "name": 12,
    "health_status": 13,
}
RAID_ENTRY_OID = "1.3.6.1.4.1.6574.3.1.1"
RAID_COLUMNS: dict[str, int] = {"name": 2, "status": 3, "free": 4, "total": 5, "hotspares": 6, "summary": 7}
EBOX_ENTRY_OID = "1.3.6.1.4.1.6574.105.1.1"
EBOX_COLUMNS: dict[str, int] = {"model": 2, "power": 3, "redundant_power": 4}
# The rows a table walk may return: a NAS with expansion units holds a few
# hundred drives at most, 11 columns each.
TABLE_MAX_ROWS = 4096

# Item classes.
OK = "ok"
DEGRADED = "degraded"
FAILED = "failed"
ACTION = "action"
UNUSED = "unused"
UNKNOWN = "unknown"
_SEVERITY = {DEGRADED: "warning", FAILED: "critical"}
_PROBLEMS = frozenset(_SEVERITY)
_HOLD = frozenset({ACTION, UNKNOWN})

# code -> (label, class), one table per enum of the guide.
NORMAL_FAILED: dict[int, tuple[str, str]] = {1: ("Normal", OK), 2: ("Failed", FAILED)}
# upgradeAvailable: shown, never alerted (the software tracker follows DSM).
UPGRADE_AVAILABLE: dict[int, str] = {
    1: "Update available",
    2: "Up to date",
    3: "Checking for updates",
    4: "Cannot reach the update server",
    5: "Updating or downloading",
}
# Table 3-4.
DISK_STATUS: dict[int, tuple[str, str]] = {
    1: ("Normal", OK),
    2: ("Initialized", UNUSED),  # system partitions, no data
    3: ("Not initialized", UNUSED),
    4: ("System partition failed", DEGRADED),
    5: ("Crashed", FAILED),
    6: ("Disconnected", DEGRADED),  # from one of the controllers (DSM Enterprise)
}
# Table 3-6. Failing (4) is put with Critical (3): the guide lists it after
# Critical, and DSM's word for it is "failing".
DISK_HEALTH: dict[int, tuple[str, str]] = {
    1: ("Normal", OK),
    2: ("Warning", DEGRADED),
    3: ("Critical", FAILED),
    4: ("Failing", FAILED),
}
# Table 3-5 (strings). The MIB file also lists "cache"; "unknown" is "an error occurred".
DISK_ROLES: dict[str, tuple[str, str]] = {
    "data": ("Data", OK),
    "hotspare": ("Hot spare", OK),
    "ssd_cache": ("SSD cache", OK),
    "cache": ("Cache", OK),
    "none": ("Not in use", UNUSED),
    "unknown": ("Error", DEGRADED),
}
# Table 3-8.
RAID_STATUS: dict[int, tuple[str, str]] = {
    1: ("Normal", OK),
    2: ("Repairing", ACTION),
    3: ("Migrating", ACTION),
    4: ("Expanding", ACTION),
    5: ("Deleting", ACTION),
    6: ("Creating", ACTION),
    7: ("Syncing", ACTION),
    8: ("Parity checking", ACTION),
    9: ("Assembling", ACTION),
    10: ("Canceling", ACTION),
    11: ("Degraded", DEGRADED),
    12: ("Crashed", FAILED),  # crashed or read-only
    13: ("Data scrubbing", ACTION),
    14: ("Creating a volume", ACTION),
    15: ("Removing a volume", ACTION),
    16: ("Creating an SSD cache", ACTION),
    17: ("Removing an SSD cache", ACTION),
    18: ("Expanding after an interruption", ACTION),
    19: ("Converting to multiple volumes", ACTION),
    20: ("Changing SHR-1 to SHR-2", ACTION),
    21: ("Unknown status", UNKNOWN),
}
# Table 3-9 (DSM Enterprise).
RAID_SUMMARY: dict[int, tuple[str, str]] = {
    0: ("Not responding", DEGRADED),  # "not responding or returning abnormal information"
    1: ("Healthy", OK),
    2: ("Crashed", FAILED),
    3: ("Read only", FAILED),
    4: ("Degraded", DEGRADED),
    5: ("Abnormal", DEGRADED),
    6: ("Locked", ACTION),  # encrypted and locked
    7: ("Repairing", ACTION),
    8: ("Processing", ACTION),
    9: ("Updating drive firmware", ACTION),
}
# Table 3-18 (eboxPower and eboxRedundantPower).
EBOX_POWER: dict[int, tuple[str, str]] = {
    1: ("Normal", OK),
    2: ("Poor", DEGRADED),
    3: ("Disconnected", FAILED),
}
# A redundant supply that is not connected leaves the unit on one supply.
EBOX_REDUNDANT_POWER: dict[int, tuple[str, str]] = {**EBOX_POWER, 3: ("Disconnected", DEGRADED)}
# Table 3-20 and 3-21 (SYNOLOGY-SHA-MIB ClusterStatusType, HeartbeatStatusType).
HA_CLUSTER: dict[int, tuple[str, str]] = {
    0: ("Normal", OK),
    1: ("Warning", DEGRADED),
    2: ("Critical", FAILED),
    3: ("Upgrading", ACTION),
    4: ("Processing", ACTION),
}
HA_HEARTBEAT: dict[int, tuple[str, str]] = {
    0: ("Normal", OK),
    1: ("Abnormal", DEGRADED),
    2: ("Disconnected", FAILED),  # lost the passive server, or split-brain
    3: ("No passive server", UNUSED),
}

# The metric samples the poll emits for a NAS (and that user alert rules may
# name). The per-disk and per-volume ones carry a ``disk`` / ``volume``
# label; as a rule's value they are the highest of the poll.
METRICS: tuple[str, ...] = (
    "synology_temperature_c",
    "synology_disk_temperature_c",
    "synology_volume_used_pct",
    "synology_disks_problem",
    "synology_storage_problem",
)

# Built-in alerts: one metric per condition, deduplicated per host like the
# poll's other built-in checks and resolved when the condition clears.
ALERT_SYSTEM = "synology_system"
ALERT_POWER = "synology_power"
ALERT_FAN = "synology_fan"
ALERT_THERMAL = "synology_thermal"
ALERT_TEMPERATURE = "synology_temperature"
ALERT_DISK = "synology_disk"
ALERT_DISK_BAD_SECTORS = "synology_disk_bad_sectors"
ALERT_DISK_TEMPERATURE = "synology_disk_temperature"
ALERT_STORAGE = "synology_storage"
ALERT_VOLUME_FULL = "synology_volume_full"
ALERT_EXPANSION = "synology_expansion_power"
ALERT_HA = "synology_ha"
ALERT_METRICS = (
    ALERT_SYSTEM,
    ALERT_POWER,
    ALERT_FAN,
    ALERT_THERMAL,
    ALERT_TEMPERATURE,
    ALERT_DISK,
    ALERT_DISK_BAD_SECTORS,
    ALERT_DISK_TEMPERATURE,
    ALERT_STORAGE,
    ALERT_VOLUME_FULL,
    ALERT_EXPANSION,
    ALERT_HA,
)
_THRESHOLD_ALERTS = frozenset({ALERT_TEMPERATURE, ALERT_DISK_TEMPERATURE, ALERT_VOLUME_FULL})

# Temperature alert levels, °C: (warning at or above, critical at or above).
# Plexus defaults, not Synology figures: the guide gives none (DSM's own
# verdict is thermalStatus, its own alert). Hard drives are commonly rated
# for 60 °C in operation.
SYSTEM_TEMPERATURE_C = (60.0, 70.0)
DISK_TEMPERATURE_C = (55.0, 60.0)
# A volume nearly full: the file system level the OPNsense health uses.
VOLUME_FULL_PCT = DISK_FULL_PCT


def alert_type(metric: str) -> str:
    """The ``alert_type`` of a built-in NAS alert."""
    return "threshold" if metric in _THRESHOLD_ALERTS else "status"


def alert_dedup_key(host_id: int, metric: str) -> str:
    """The dedup key of a built-in NAS alert, the one the poll's built-in
    checks use (``host:metric:alert_type``)."""
    return f"{host_id}:{metric}:{alert_type(metric)}"


# ── Parsing ──────────────────────────────────────────────────────────────────


def _text(raw: Any) -> str:
    return _snmp_str(raw) if raw is not None else ""


def _coded(code: int | None, table: dict[int, tuple[str, str]]) -> tuple[str, str]:
    """(label, class) of a code; ``("", "")`` when it was not read."""
    if code is None:
        return "", ""
    return table.get(code, (f"Unknown ({code})", UNKNOWN))


def _enum(prefix: str, raw: Any, table: dict[int, tuple[str, str]]) -> dict[str, Any]:
    code = snmp_int(raw)
    label, kind = _coded(code, table)
    return {prefix: code, f"{prefix}_label": label, f"{prefix}_class": kind}


def _table_rows(rows: dict[str, Any] | None, entry_oid: str, columns: dict[str, int]) -> dict[str, dict[str, Any]]:
    """``{row index: {column key: raw value}}`` of a walked table."""
    out: dict[str, dict[str, Any]] = {}
    for key, column in columns.items():
        for index, value in rows_by_index(rows or {}, f"{entry_oid}.{column}").items():
            out.setdefault(index, {})[key] = value
    return dict(sorted(out.items(), key=lambda item: oid_sort_key(item[0])))


def _disk(index: str, raw: dict[str, Any]) -> dict[str, Any]:
    role = _text(raw.get("role"))
    # A role the guide does not list is shown, not judged.
    role_label, role_class = DISK_ROLES.get(role.lower(), (role, ""))
    disk = {
        "index": index,
        "name": _text(raw.get("name")) or f"Disk {index}",
        "model": _text(raw.get("model")),
        "type": _text(raw.get("type")),
        "role": role,
        "role_label": role_label,
        "role_class": role_class,
        "temperature_c": snmp_int(raw.get("temperature")),
        "bad_sectors": snmp_int(raw.get("bad_sectors")),
        "retries": snmp_int(raw.get("retries")),
        "identify_failures": snmp_int(raw.get("identify_failures")),
        "remaining_life": snmp_int(raw.get("remaining_life")),
    }
    disk.update(_enum("status", raw.get("status"), DISK_STATUS))
    disk.update(_enum("health", raw.get("health_status"), DISK_HEALTH))
    return disk


def _volume(index: str, raw: dict[str, Any]) -> dict[str, Any]:
    name = _text(raw.get("name")) or f"Storage {index}"
    free, total = snmp_int(raw.get("free")), snmp_int(raw.get("total"))
    used_pct = round((total - free) / total * 100, 1) if free is not None and total and total > 0 else None
    volume = {
        "index": index,
        "name": name,
        # The table has no column that tells a volume from a storage pool;
        # DSM's Storage Manager names them "Volume 1", "Storage Pool 1".
        "is_volume": "volume" in name.lower(),
        "free_bytes": free,
        "total_bytes": total,
        "used_pct": used_pct,
        "hotspares": snmp_int(raw.get("hotspares")),
    }
    volume.update(_enum("status", raw.get("status"), RAID_STATUS))
    volume.update(_enum("summary", raw.get("summary"), RAID_SUMMARY))
    return volume


def _expansion_unit(index: str, raw: dict[str, Any]) -> dict[str, Any]:
    unit = {"index": index, "model": _text(raw.get("model"))}
    unit.update(_enum("power", raw.get("power"), EBOX_POWER))
    unit.update(_enum("redundant_power", raw.get("redundant_power"), EBOX_REDUNDANT_POWER))
    return unit


def parse_nas_status(
    values: dict[str, Any],
    disk_rows: dict[str, Any] | None = None,
    raid_rows: dict[str, Any] | None = None,
    ebox_rows: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The NAS state from the read scalars (``SYSTEM_OIDS`` key -> raw value)
    and the walked disk, RAID and expansion unit tables (``{oid: value}``;
    None for a table not read to its end, so its alerts are neither raised
    from part of it nor cleared). ``{}`` when the device answered none of
    the Synology objects. A reading the NAS did not answer is None, never 0."""
    answered = any(values.get(key) is not None and _text(values[key]) for key in SYSTEM_OIDS)
    if not answered and not disk_rows and not raid_rows:
        return {}
    version = _text(values.get("version"))
    upgrade = snmp_int(values.get("upgrade_available"))
    status: dict[str, Any] = {
        "model": _text(values.get("model")),
        "serial": real_serial(values.get("serial")),
        "version": version,
        "dsm_version": dsm_version(version),
        "upgrade_available": upgrade,
        "upgrade_available_label": UPGRADE_AVAILABLE.get(upgrade, f"Unknown ({upgrade})") if upgrade else "",
        "temperature_c": snmp_int(values.get("temperature")),
    }
    for key in ("system_status", "power_status", "system_fan_status", "cpu_fan_status", "thermal_status"):
        status.update(_enum(key, values.get(key), NORMAL_FAILED))
    status.update(_enum("ha_cluster_status", values.get("ha_cluster_status"), HA_CLUSTER))
    status.update(_enum("ha_heartbeat_status", values.get("ha_heartbeat_status"), HA_HEARTBEAT))
    status["disks"] = (
        None
        if disk_rows is None
        else [_disk(i, raw) for i, raw in _table_rows(disk_rows, DISK_ENTRY_OID, DISK_COLUMNS).items()]
    )
    status["volumes"] = (
        None
        if raid_rows is None
        else [_volume(i, raw) for i, raw in _table_rows(raid_rows, RAID_ENTRY_OID, RAID_COLUMNS).items()]
    )
    status["expansion_units"] = (
        None
        if ebox_rows is None
        else [_expansion_unit(i, raw) for i, raw in _table_rows(ebox_rows, EBOX_ENTRY_OID, EBOX_COLUMNS).items()]
    )
    return status


WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]


async def read_nas_status(get: Callable[[tuple[str, ...]], Awaitable[dict]], walk_table: WalkTable) -> dict[str, Any]:
    """Read and parse the NAS state with the monitoring poll's SNMP requests:
    ``get(instance oids) -> {oid: value}`` for the scalars and
    ``walk_table(oid, cap) -> ({oid: value}, ran to its end)`` for the
    tables. ``{}`` when the scalar GET went unanswered: the tables are then
    not asked for."""
    keys = list(SYSTEM_OIDS)
    answers = await get_all(get, [f"{SYSTEM_OIDS[key]}.0" for key in keys])
    if not answers:
        return {}
    values = {key: answers.get(f"{SYSTEM_OIDS[key]}.0") for key in keys}
    tables: list[dict | None] = []
    for entry in (DISK_ENTRY_OID, RAID_ENTRY_OID, EBOX_ENTRY_OID):
        rows, complete = await walk_table(entry, TABLE_MAX_ROWS)
        tables.append({str(oid).lstrip("."): value for oid, value in rows.items()} if complete else None)
    return parse_nas_status(values, *tables)


def host_identity(status: dict[str, Any]) -> tuple[str, str, str]:
    """The (model, software version, serial) a NAS state gives its host:
    the version as the MIB reports it (the software tracker reads it with
    ``dsm_version``)."""
    return str(status.get("model") or ""), str(status.get("version") or ""), str(status.get("serial") or "")


# ── Metrics ──────────────────────────────────────────────────────────────────


def _volume_rows(status: dict[str, Any]) -> list[dict[str, Any]]:
    return [v for v in status.get("volumes") or [] if v.get("is_volume")]


def _problems(items: list[dict[str, Any]] | None, *fields: str) -> list[dict[str, Any]]:
    return [item for item in items or [] if any(item.get(f"{f}_class") in _PROBLEMS for f in fields)]


def metric_samples(host_id: int, status: dict[str, Any]) -> list[tuple]:
    """The ``metric_samples`` rows of one NAS poll (host, metric, labels, value)."""
    if not status:
        return []
    rows: list[tuple] = []
    if status.get("temperature_c") is not None:
        rows.append((host_id, "synology_temperature_c", "{}", float(status["temperature_c"])))
    disks = status.get("disks")
    for disk in disks or []:
        if disk.get("temperature_c") is not None:
            labels = json.dumps({"disk": disk["name"]})
            rows.append((host_id, "synology_disk_temperature_c", labels, float(disk["temperature_c"])))
    volumes = status.get("volumes")
    for volume in volumes or []:
        if volume.get("used_pct") is not None:
            labels = json.dumps({"volume": volume["name"]})
            rows.append((host_id, "synology_volume_used_pct", labels, float(volume["used_pct"])))
    if disks is not None:
        rows.append((host_id, "synology_disks_problem", "{}", float(len(_problems(disks, "status", "health")))))
    if volumes is not None:
        rows.append(
            (host_id, "synology_storage_problem", "{}", float(len(_problems(volumes, "status", "summary"))))
        )
    return rows


def metric_value(status: dict[str, Any] | None, metric: str) -> float | None:
    """The value of one ``METRICS`` metric in a poll's NAS state: the
    highest disk temperature and volume use for the per-item ones."""
    status = status or {}
    values: list[float] = []
    if metric == "synology_temperature_c" and status.get("temperature_c") is not None:
        values = [float(status["temperature_c"])]
    elif metric == "synology_disk_temperature_c":
        values = [float(d["temperature_c"]) for d in status.get("disks") or [] if d.get("temperature_c") is not None]
    elif metric == "synology_volume_used_pct":
        values = [float(v["used_pct"]) for v in _volume_rows(status) if v.get("used_pct") is not None]
    elif metric == "synology_disks_problem" and status.get("disks") is not None:
        values = [float(len(_problems(status["disks"], "status", "health")))]
    elif metric == "synology_storage_problem" and status.get("volumes") is not None:
        values = [float(len(_problems(status["volumes"], "status", "summary")))]
    return max(values) if values else None


# ── Built-in alerts ──────────────────────────────────────────────────────────


def _check(metric: str, message: str, severity: str, value: float, threshold: float | None = None) -> dict[str, Any]:
    return {
        "metric": metric,
        "alert_type": alert_type(metric),
        "message": message,
        "severity": severity,
        "value": float(value),
        "threshold": threshold,
    }


def _worst(classes: list[str]) -> str:
    return "critical" if FAILED in classes else "warning"


def _listing(parts: list[str], limit: int = 5) -> str:
    more = len(parts) - limit
    return ", ".join(parts[:limit]) + (f" and {more} more" if more > 0 else "")


def _level(value: float, levels: tuple[float, float]) -> tuple[str, float] | None:
    warning, critical = levels
    if value >= critical:
        return "critical", critical
    if value >= warning:
        return "warning", warning
    return None


def _scalar_checks(status: dict[str, Any], checks: list[dict[str, Any]], held: set[str]) -> None:
    for metric, key, message in (
        (ALERT_SYSTEM, "system_status", "NAS system status failed (system partition)"),
        (ALERT_POWER, "power_status", "NAS power supply failed"),
    ):
        kind = status.get(f"{key}_class")
        if kind in _PROBLEMS:
            checks.append(_check(metric, message, _SEVERITY[kind], status[key]))
        elif kind == UNKNOWN:
            held.add(metric)

    fans = []
    for key, name in (("system_fan_status", "system fan"), ("cpu_fan_status", "CPU fan")):
        kind = status.get(f"{key}_class")
        if kind in _PROBLEMS:
            fans.append((name, kind))
        elif kind == UNKNOWN:
            held.add(ALERT_FAN)
    if fans:
        checks.append(
            _check(
                ALERT_FAN,
                "NAS fan failed: " + ", ".join(name for name, _kind in fans),
                _worst([kind for _name, kind in fans]),
                len(fans),
            )
        )

    temperature = status.get("temperature_c")
    thermal = status.get("thermal_status_class")
    if thermal in _PROBLEMS:
        reading = f" (system temperature {temperature:g} °C)" if temperature is not None else ""
        checks.append(
            _check(ALERT_THERMAL, f"NAS thermal status abnormal{reading}", _SEVERITY[thermal], status["thermal_status"])
        )
    elif thermal == UNKNOWN:
        held.add(ALERT_THERMAL)
    level = _level(temperature, SYSTEM_TEMPERATURE_C) if temperature is not None else None
    if level and temperature is not None:
        severity, threshold = level
        checks.append(
            _check(
                ALERT_TEMPERATURE,
                f"NAS system temperature {temperature:g} °C (threshold {threshold:g} °C)",
                severity,
                temperature,
                threshold,
            )
        )

    cluster, heartbeat = status.get("ha_cluster_status_class"), status.get("ha_heartbeat_status_class")
    ha = [
        (f"{what} {status[f'{key}_label'].lower()}", kind)
        for what, key, kind in (("cluster", "ha_cluster_status", cluster), ("heartbeat", "ha_heartbeat_status", heartbeat))
        if kind in _PROBLEMS
    ]
    if ha:
        checks.append(
            _check(
                ALERT_HA,
                "NAS High Availability cluster: " + ", ".join(text for text, _kind in ha),
                _worst([kind for _text, kind in ha]),
                len(ha),
            )
        )
    elif cluster in _HOLD or heartbeat in _HOLD:
        held.add(ALERT_HA)


def _disk_checks(disks: list[dict[str, Any]], checks: list[dict[str, Any]], held: set[str]) -> None:
    problems: list[tuple[str, str]] = []
    for disk in disks:
        for field in ("status", "health", "role"):
            kind = disk.get(f"{field}_class")
            if kind in _PROBLEMS:
                problems.append((f"{disk['name']} {field} {disk[f'{field}_label'].lower()}", kind))
            elif kind == UNKNOWN:
                held.add(ALERT_DISK)
    if problems:
        checks.append(
            _check(
                ALERT_DISK,
                "NAS disk problem: " + _listing([text for text, _kind in problems]),
                _worst([kind for _text, kind in problems]),
                len(problems),
            )
        )

    bad = [(d["name"], d["bad_sectors"]) for d in disks if (d.get("bad_sectors") or 0) > 0]
    if bad:
        checks.append(
            _check(
                ALERT_DISK_BAD_SECTORS,
                "NAS disk bad sectors: " + _listing([f"{name} ({count})" for name, count in bad]),
                "warning",
                sum(count for _name, count in bad),
            )
        )

    temperatures = [(d["temperature_c"], d["name"]) for d in disks if d.get("temperature_c") is not None]
    if temperatures:
        hottest, name = max(temperatures, key=lambda item: item[0])
        level = _level(hottest, DISK_TEMPERATURE_C)
        if level:
            severity, threshold = level
            hot = [n for t, n in temperatures if t >= DISK_TEMPERATURE_C[0]]
            checks.append(
                _check(
                    ALERT_DISK_TEMPERATURE,
                    f"NAS disk temperature {hottest:g} °C on {name} (threshold {threshold:g} °C"
                    + (f"; {len(hot)} disks at or above {DISK_TEMPERATURE_C[0]:g} °C)" if len(hot) > 1 else ")"),
                    severity,
                    hottest,
                    threshold,
                )
            )


def _volume_checks(volumes: list[dict[str, Any]], checks: list[dict[str, Any]], held: set[str]) -> None:
    problems: list[tuple[str, str]] = []
    for volume in volumes:
        # DSM Enterprise: raidSummary is the consolidated status.
        field = "summary" if volume.get("summary") is not None else "status"
        kind = volume.get(f"{field}_class")
        if kind in _PROBLEMS:
            problems.append((f"{volume['name']} {volume[f'{field}_label'].lower()}", kind))
        elif kind in _HOLD:
            held.add(ALERT_STORAGE)
        hotspares = volume.get("hotspares")
        if hotspares is not None and hotspares < 0:
            problems.append((f"{volume['name']} hot spare error", DEGRADED))
    if problems:
        checks.append(
            _check(
                ALERT_STORAGE,
                "NAS storage problem: " + _listing([text for text, _kind in problems]),
                _worst([kind for _text, kind in problems]),
                len(problems),
            )
        )

    full = [v for v in volumes if v.get("is_volume") and v.get("used_pct") is not None]
    if full:
        fullest = max(full, key=lambda v: v["used_pct"])
        level = _level(fullest["used_pct"], VOLUME_FULL_PCT)
        if level:
            severity, threshold = level
            listed = [f"{v['name']} {v['used_pct']:g}%" for v in full if v["used_pct"] >= VOLUME_FULL_PCT[0]]
            checks.append(
                _check(
                    ALERT_VOLUME_FULL,
                    f"NAS volume nearly full: {_listing(listed)} (threshold {threshold:g}%)",
                    severity,
                    fullest["used_pct"],
                    threshold,
                )
            )


def _expansion_checks(units: list[dict[str, Any]], checks: list[dict[str, Any]], held: set[str]) -> None:
    problems: list[tuple[str, str]] = []
    for unit in units:
        name = f"{unit['model'] or 'expansion unit'} #{unit['index']}"
        for field, what in (("power", "power"), ("redundant_power", "redundant power")):
            kind = unit.get(f"{field}_class")
            if kind in _PROBLEMS:
                problems.append((f"{name} {what} {unit[f'{field}_label'].lower()}", kind))
            elif kind == UNKNOWN:
                held.add(ALERT_EXPANSION)
    if problems:
        checks.append(
            _check(
                ALERT_EXPANSION,
                "NAS expansion unit power: " + _listing([text for text, _kind in problems]),
                _worst([kind for _text, kind in problems]),
                len(problems),
            )
        )


def _evaluate(status: dict[str, Any]) -> tuple[list[dict[str, Any]], set[str]]:
    """The checks a state raises, and the alerts it holds (an item in an
    operator task or an unknown state: neither raised nor cleared)."""
    checks: list[dict[str, Any]] = []
    held: set[str] = set()
    if not status:
        return checks, held
    _scalar_checks(status, checks, held)
    if status.get("disks") is not None:
        _disk_checks(status["disks"], checks, held)
    if status.get("volumes") is not None:
        _volume_checks(status["volumes"], checks, held)
    if status.get("expansion_units") is not None:
        _expansion_checks(status["expansion_units"], checks, held)
    return checks, held


def alert_checks(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The built-in alerts a NAS state raises, in the shape of the poll's
    built-in checks (``metric``, ``alert_type``, ``message``, ``severity``,
    ``value``, ``threshold``). An empty state raises none."""
    return _evaluate(status or {})[0]


def _read(status: dict[str, Any], metric: str) -> bool:
    """Whether the poll read what ``metric``'s alert is judged from."""
    scalars = {
        ALERT_SYSTEM: ("system_status",),
        ALERT_POWER: ("power_status",),
        ALERT_FAN: ("system_fan_status", "cpu_fan_status"),
        ALERT_THERMAL: ("thermal_status",),
        ALERT_TEMPERATURE: ("temperature_c",),
        ALERT_HA: ("ha_cluster_status", "ha_heartbeat_status"),
    }
    tables = {
        ALERT_DISK: "disks",
        ALERT_DISK_BAD_SECTORS: "disks",
        ALERT_DISK_TEMPERATURE: "disks",
        ALERT_STORAGE: "volumes",
        ALERT_VOLUME_FULL: "volumes",
        ALERT_EXPANSION: "expansion_units",
    }
    if metric in scalars:
        return any(status.get(key) is not None for key in scalars[metric])
    return status.get(tables[metric]) is not None


def cleared_alerts(status: dict[str, Any] | None, checks: list[dict[str, Any]]) -> list[str]:
    """The built-in NAS alerts a poll's state clears: each one the poll read
    the objects of and did not raise, unless an item it is judged from is
    in an operator task or an unknown state. None for an empty state (the
    poll read nothing), nor for a table not read to its end."""
    if not status:
        return []
    raised = {check["metric"] for check in checks}
    _checks, held = _evaluate(status)
    return [m for m in ALERT_METRICS if m not in raised and m not in held and _read(status, m)]
