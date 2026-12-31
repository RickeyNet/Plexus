"""CPU and memory from the poll's SNMP walks (``_poll_host_monitoring``).

Each vendor family of ``metrics_engine.VENDOR_OID_DEFAULTS`` answers in its
own shape, and the shape is told from the OIDs themselves, so an operator's
OID override and a remote poller's OID map are read the same way:

* **CPU** is the mean of the processor rows, and each row's value is kept
  (``PER_CPU_KEY``, by the row's index). A processor row is every row of the
  CPU column (``cpmCPUTotal`` one per CPU, ``hrProcessorLoad`` one per core),
  except on Juniper: ``jnxOperatingCPU`` has a row for every component of the
  chassis (midplane, power supplies, FPCs ...), most of them 0, and only the
  rows whose ``jnxOperatingDescr`` names a Routing Engine are processors.
  Huawei's ``hwEntityCpuUsage`` has a row for every physical entity too
  (ports, fans, optics ...), and its MIB names no column that tells the
  boards with a processor: the rows that read above 0 are taken as them.
* **Memory**:

  - ``hrStorageUsed`` / ``hrStorageSize`` (Arista, Palo Alto, the generic
    fallback): the row ``hrStorageType`` marks ``hrStorageRam``, its used and
    size times its ``hrStorageAllocationUnits`` (bytes per unit). Never the
    first row of the table whatever it is (a disk, swap, a buffer).
  - ``jnxOperatingBuffer`` (Juniper): the first Routing Engine row's percent;
    its ``jnxOperatingMemory`` (MB) gives the sizes.
  - ``fgSysMemUsage`` (Fortinet): a percent; ``fgSysMemCapacity`` (KB) gives
    the sizes.
  - used and free in bytes (Cisco memory pools, the enhanced mempool of an
    ASA or FTD, HP / Aruba switch memory): the first pool row, the processor
    pool (management module), used + free its size.
  - used and total of an unknown OID pair: bytes, the first row both answer.
  - free and total with no used OID: used is total less free, the first row
    both answer; bytes, except the pairs their MIB gives in Kbytes
    (``KBYTE_TOTALS``: ExtremeXOS, Ubiquiti EdgeSwitch and UCD-SNMP-MIB).
  - ``hwEntityMemUsage`` (Huawei): a percent, of the first entity that
    reads above 0; its ``hwEntityMemSizeMega`` (MB), when it is the total
    OID, gives the sizes.
  - used alone of an unknown OID: a percent.

* A scalar OID given with its ``.0`` instance (Fortinet's) is walked from its
  object OID (``walk_oid``): a walk returns the rows *under* its base, so a
  walk of ``x.0`` itself returns nothing.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

# Where the poll result keeps every processor row's value: {row index: percent}.
PER_CPU_KEY = "cpu_per_cpu"
# The metric sample of one processor row (label ``cpu``: the row index).
PER_CPU_METRIC = "cpu_core_percent"

HR_PROCESSOR_LOAD = "1.3.6.1.2.1.25.3.3.1.2"
HR_STORAGE_TYPE = "1.3.6.1.2.1.25.2.3.1.2"
HR_STORAGE_UNITS = "1.3.6.1.2.1.25.2.3.1.4"
HR_STORAGE_SIZE = "1.3.6.1.2.1.25.2.3.1.5"
HR_STORAGE_USED = "1.3.6.1.2.1.25.2.3.1.6"
HR_STORAGE_RAM = "1.3.6.1.2.1.25.2.1.2"

JNX_OPERATING_DESCR = "1.3.6.1.4.1.2636.3.1.13.1.5"
JNX_OPERATING_CPU = "1.3.6.1.4.1.2636.3.1.13.1.8"
JNX_OPERATING_BUFFER = "1.3.6.1.4.1.2636.3.1.13.1.11"
JNX_OPERATING_MEMORY = "1.3.6.1.4.1.2636.3.1.13.1.15"  # MB
_JNX_PROCESSOR_WORDS = ("routing engine",)

FG_SYS_MEM_USAGE = "1.3.6.1.4.1.12356.101.4.1.4"  # percent
FG_SYS_MEM_CAPACITY = "1.3.6.1.4.1.12356.101.4.1.5"  # KB

# EXTREME-SOFTWARE-MONITOR-MIB extremeMemoryMonitorSystemTotal: "Total amount
# of DRAM in Kbytes"; extremeMemoryMonitorSystemFree is in Kbytes too.
EXTREME_MEM_TOTAL = "1.3.6.1.4.1.1916.1.32.2.2.1.2"
# EdgeSwitch-SWITCHING-MIB agentSwitchCpuProcessMemAvailable: "The total
# memory available in KBytes"; agentSwitchCpuProcessMemFree is in KBytes too.
EDGESWITCH_MEM_AVAILABLE = "1.3.6.1.4.1.4413.1.1.1.1.4.2"
# Fireware: WATCHGUARD-SYSTEM-STATISTICS-MIB wgSystemCpuUtil1 is in
# hundredths of one percent; UCD-SNMP-MIB memTotalReal and memSysAvail in KB.
WG_CPU_UTIL_1 = "1.3.6.1.4.1.3097.6.3.77"
UCD_MEM_TOTAL_REAL = "1.3.6.1.4.1.2021.4.5"
# The total OIDs whose pair (total, free) is in Kbytes, not bytes.
KBYTE_TOTALS = frozenset({EXTREME_MEM_TOTAL, EDGESWITCH_MEM_AVAILABLE, UCD_MEM_TOTAL_REAL})

# HUAWEI-ENTITY-EXTENT-MIB hwEntityStateTable, a row per physical entity
# (entPhysicalIndex): percents, and "the size of the entity SDRAM" in M bytes.
HW_ENTITY_CPU_USAGE = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.5"
HW_ENTITY_MEM_USAGE = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.7"
HW_ENTITY_MEM_SIZE_MEGA = "1.3.6.1.4.1.2011.5.25.31.1.1.1.1.19"

_MB = 1048576


def walk_oid(oid: str) -> str:
    """The OID to walk for ``oid``: a scalar's ``.0`` instance is walked from
    its object OID, whose one row it is."""
    oid = (oid or "").strip().lstrip(".")
    return oid[:-2] if oid.endswith(".0") else oid


def _same(oid: str, column: str) -> bool:
    return walk_oid(oid) == column


def extra_walks(oid_map: Mapping[str, Any]) -> list[str]:
    """The columns read besides the map's own OIDs: which rows are
    processors or RAM, and the allocation unit / size of the RAM row."""
    cpu_oid = str(oid_map.get("cpu_oid") or "")
    used_oid = str(oid_map.get("mem_used_oid") or "")
    out: list[str] = []
    if _same(cpu_oid, JNX_OPERATING_CPU) or _same(used_oid, JNX_OPERATING_BUFFER):
        out.append(JNX_OPERATING_DESCR)
    if _same(used_oid, JNX_OPERATING_BUFFER):
        out.append(JNX_OPERATING_MEMORY)
    if _same(used_oid, HR_STORAGE_USED):
        out.extend([HR_STORAGE_TYPE, HR_STORAGE_UNITS])
        if not str(oid_map.get("mem_total_oid") or ""):
            out.append(HR_STORAGE_SIZE)
    if _same(used_oid, FG_SYS_MEM_USAGE) and not str(oid_map.get("mem_total_oid") or ""):
        out.append(FG_SYS_MEM_CAPACITY)
    return out


def _rows(walked: Mapping[str, Any] | None, column: str) -> dict[str, Any]:
    """``{row index: value}`` of a walk of ``column`` (the index is what
    follows the column OID, ``9.1.0.0`` for a Juniper Routing Engine)."""
    prefix = walk_oid(column) + "."
    out: dict[str, Any] = {}
    for oid, value in (walked or {}).items():
        name = str(oid).lstrip(".")
        if name.startswith(prefix):
            out[name[len(prefix) :]] = value
    return out


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except ValueError, TypeError:
        try:
            return int(str(value).strip())
        except ValueError, TypeError:
            return None


def _juniper_processors(descr: Mapping[str, Any]) -> list[str]:
    """The rows of the Juniper operating table that are Routing Engines."""
    return [idx for idx, text in descr.items() if any(w in str(text).lower() for w in _JNX_PROCESSOR_WORDS)]


def read_cpu(
    cpu_oid: str, cpu_walk: Mapping[str, Any] | None, extra: Mapping[str, Mapping[str, Any]]
) -> tuple[float | None, dict[str, float]]:
    """The CPU percent (mean of the processor rows) and each processor
    row's percent, or (None, {}) when no processor row was read."""
    rows = _rows(cpu_walk, cpu_oid)
    if _same(cpu_oid, WG_CPU_UTIL_1):
        hundredths = _int(rows.get("0"))
        if hundredths is None or not 0 <= hundredths <= 10000:
            return None, {}
        return hundredths / 100, {"0": hundredths / 100}
    if _same(cpu_oid, JNX_OPERATING_CPU):
        keep = set(_juniper_processors(_rows(extra.get(JNX_OPERATING_DESCR), JNX_OPERATING_DESCR)))
        rows = {idx: value for idx, value in rows.items() if idx in keep}
    elif _same(cpu_oid, HW_ENTITY_CPU_USAGE):
        rows = {idx: value for idx, value in rows.items() if (_int(value) or 0) > 0}
    per_cpu: dict[str, float] = {}
    for idx, value in rows.items():
        number = _int(value)
        if number is not None and 0 <= number <= 100:
            per_cpu[idx] = float(number)
    if not per_cpu:
        return None, {}
    return round(sum(per_cpu.values()) / len(per_cpu), 1), per_cpu


def _sizes(used_bytes: float, total_bytes: float) -> dict[str, float] | None:
    if total_bytes <= 0 or used_bytes < 0:
        return None
    return {
        "memory_used_mb": round(used_bytes / _MB, 1),
        "memory_total_mb": round(total_bytes / _MB, 1),
        "memory_percent": round(min(used_bytes / total_bytes * 100, 100.0), 1),
    }


def _percent_of(percent: int | None, total_mb: float | None) -> dict[str, float] | None:
    if percent is None or not 0 <= percent <= 100:
        return None
    out: dict[str, float] = {"memory_percent": float(percent)}
    if total_mb and total_mb > 0:
        out["memory_total_mb"] = round(total_mb, 1)
        out["memory_used_mb"] = round(total_mb * percent / 100, 1)
    return out


def _first_common(used: Mapping[str, Any], other: Mapping[str, Any]) -> str | None:
    return next((idx for idx in used if idx in other), None)


def read_memory(
    oid_map: Mapping[str, Any],
    used_walk: Mapping[str, Any] | None,
    free_walk: Mapping[str, Any] | None,
    total_walk: Mapping[str, Any] | None,
    extra: Mapping[str, Mapping[str, Any]],
) -> dict[str, float] | None:
    """``memory_percent`` (and ``memory_used_mb`` / ``memory_total_mb`` when
    the sizes are known), or None when the walks gave no memory row."""
    used_oid = str(oid_map.get("mem_used_oid") or "")
    free_oid = str(oid_map.get("mem_free_oid") or "")
    total_oid = str(oid_map.get("mem_total_oid") or "")
    if not used_oid and free_oid and total_oid:
        free, total = _rows(free_walk, free_oid), _rows(total_walk, total_oid)
        idx = _first_common(total, free)
        if idx is None:
            return None
        free_units, total_units = _int(free[idx]), _int(total[idx])
        if free_units is None or total_units is None:
            return None
        scale = 1024 if walk_oid(total_oid) in KBYTE_TOTALS else 1
        return _sizes((total_units - free_units) * scale, total_units * scale)

    used = _rows(used_walk, used_oid)
    if not used:
        return None

    if _same(used_oid, HR_STORAGE_USED):
        kinds = _rows(extra.get(HR_STORAGE_TYPE), HR_STORAGE_TYPE)
        units = _rows(extra.get(HR_STORAGE_UNITS), HR_STORAGE_UNITS)
        size = _rows(total_walk, total_oid) if total_oid else _rows(extra.get(HR_STORAGE_SIZE), HR_STORAGE_SIZE)
        ram = next((idx for idx, kind in kinds.items() if walk_oid(str(kind)) == HR_STORAGE_RAM and idx in used), None)
        if ram is None:
            return None
        used_units, size_units = _int(used[ram]), _int(size.get(ram))
        if used_units is None or not size_units:
            return None
        unit = _int(units.get(ram))
        if not unit:
            # Without the unit the percent still holds; the sizes do not.
            return {"memory_percent": round(min(used_units / size_units * 100, 100.0), 1)}
        return _sizes(used_units * unit, size_units * unit)

    if _same(used_oid, JNX_OPERATING_BUFFER):
        descr = _rows(extra.get(JNX_OPERATING_DESCR), JNX_OPERATING_DESCR)
        engine = next((idx for idx in _juniper_processors(descr) if idx in used), None)
        if engine is None:
            return None
        total_mb = _int(_rows(extra.get(JNX_OPERATING_MEMORY), JNX_OPERATING_MEMORY).get(engine))
        return _percent_of(_int(used[engine]), float(total_mb) if total_mb else None)

    if _same(used_oid, HW_ENTITY_MEM_USAGE):
        entity = next((idx for idx, value in used.items() if (_int(value) or 0) > 0), None)
        if entity is None:
            return None
        size_mb = _int(_rows(total_walk, total_oid).get(entity)) if _same(total_oid, HW_ENTITY_MEM_SIZE_MEGA) else None
        return _percent_of(_int(used[entity]), float(size_mb) if size_mb else None)

    if _same(used_oid, FG_SYS_MEM_USAGE):
        capacity = (
            _rows(total_walk, total_oid) if total_oid else _rows(extra.get(FG_SYS_MEM_CAPACITY), FG_SYS_MEM_CAPACITY)
        )
        capacity_kb = _int(next(iter(capacity.values()), None))
        return _percent_of(_int(next(iter(used.values()))), capacity_kb / 1024 if capacity_kb else None)

    if free_oid:
        free = _rows(free_walk, free_oid)
        idx = _first_common(used, free)
        if idx is None:
            return None
        used_bytes, free_bytes = _int(used[idx]), _int(free[idx])
        if used_bytes is None or free_bytes is None:
            return None
        return _sizes(used_bytes, used_bytes + free_bytes)

    if total_oid:
        total = _rows(total_walk, total_oid)
        idx = _first_common(used, total)
        if idx is None:
            return None
        used_bytes, total_bytes = _int(used[idx]), _int(total[idx])
        if used_bytes is None or total_bytes is None:
            return None
        return _sizes(used_bytes, total_bytes)

    return _percent_of(_int(next(iter(used.values()))), None)


def metric_sample_rows(res: Mapping[str, Any]) -> list[tuple]:
    """``(host_id, metric, labels, value)`` rows: each processor row's
    percent (``PER_CPU_METRIC``, label ``cpu``), on a device with more than
    one (with one, it is ``cpu_percent`` itself)."""
    per_cpu = res.get(PER_CPU_KEY) or {}
    if not isinstance(per_cpu, Mapping) or len(per_cpu) < 2:
        return []
    rows: list[tuple] = []
    for idx, value in per_cpu.items():
        if isinstance(value, int | float) and not isinstance(value, bool):
            rows.append((res["host_id"], PER_CPU_METRIC, json.dumps({"cpu": str(idx)}), float(value)))
    return rows
