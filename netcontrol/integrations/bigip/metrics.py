"""The health of a BIG-IP appliance: its readings, their history values and
the built-in alerts on them.

Pure mapping, no storage. ``device_health`` reads what
``collector.collect_extras`` kept (``raw["health"]``) and returns, for the
appliance that answered:

- ``values`` by metric name (:data:`METRICS`): CPU used (%, the mean of its
  processors), memory used and TMM memory used (%), the fullest logical
  disk (%), how many power supplies, fans and interfaces are down, and the
  hottest temperature sensor (degrees C);
- ``detail``: each disk, power supply, fan, temperature sensor and
  interface by name, which the alerts and the device's tables name.

Every metric is in ``values``; one that was not read is ``None``. ``None``
is a gap in the history: it is stored as "not read", never as 0, it raises
no alert and resolves none. A part that failed or that the release or the
account does not give leaves its metrics ``None``; a Virtual Edition has no
fans, power supplies or temperature sensors, so those stay ``None`` there.

The field names are the vendor's as remembered from its REST answers, not
recorded from a device (the design's ``[lab]`` mark): every reader accepts
the spellings known and reads nothing from a field it does not know.

What is not read (gaps): how full a file system is (the device gives it
only through a shell command, which this integration never sends; the
disk value is the share of a logical disk's volume group that is in use);
a rate per interface (its counters are shown as read); a peer's health,
unless the peer is a source itself.

``entity_values`` gives the rows ``netcontrol.routes.entity_values`` judges
(one per appliance node of a snapshot that carries values), ``alert_checks``
the built-in alerts a row raises (:data:`ALERT_NAMES`) and ``cleared_alerts``
the ones whose reading was made and is fine again.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Any

from netcontrol.integrations.bigip.source import PROVIDER
from netcontrol.integrations.vsphere.metrics import Metric

__all__ = [
    "ALERT_NAMES",
    "KIND_APPLIANCE",
    "METRICS",
    "PROVIDER",
    "alert_checks",
    "cleared_alerts",
    "device_health",
    "entity_values",
    "is_metric",
]

KIND_APPLIANCE = "appliance"

CPU_PCT = "bigip_cpu_pct"
MEMORY_PCT = "bigip_memory_pct"
TMM_MEMORY_PCT = "bigip_tmm_memory_pct"
DISK_PCT = "bigip_disk_pct"
POWER_SUPPLIES_DOWN = "bigip_power_supplies_down"
FANS_DOWN = "bigip_fans_down"
TEMPERATURE_C = "bigip_temperature_c"
INTERFACES_DOWN = "bigip_interfaces_down"

# Every value kept, in the order the charts show them.
METRICS: dict[str, Metric] = {
    CPU_PCT: Metric("CPU used", "%"),
    MEMORY_PCT: Metric("Memory used", "%"),
    TMM_MEMORY_PCT: Metric("TMM memory used", "%"),
    DISK_PCT: Metric("Fullest logical disk", "%"),
    POWER_SUPPLIES_DOWN: Metric("Power supplies down", "count"),
    FANS_DOWN: Metric("Fans down", "count"),
    TEMPERATURE_C: Metric("Hottest temperature sensor", "C"),
    INTERFACES_DOWN: Metric("Interfaces down", "count"),
}

# The parts of ``raw["health"]`` (``collector.HEALTH_READS``).
_CPU, _MEMORY, _HARDWARE, _DISKS, _INTERFACES = "cpu", "memory", "hardware", "logical_disks", "interface_status"

# The processor load of the last minute, else of the last five seconds; a
# release that gives neither gives the idle share.
_CPU_USED = ("oneminavgusageratio", "oneminavgratio", "fivesecavgusageratio", "fivesecavgratio", "usageratio")
_CPU_IDLE = ("oneminavgidle", "fivesecavgidle")
_DOWN_WORDS = frozenset({"down", "bad", "failed", "fail"})
_UP_WORDS = frozenset({"up", "good", "ok"})
_INACTIVE = frozenset({"uninit", "uninitialized", "disabled", "notpresent", "absent", "empty"})
_KNOWN_STATES = _INACTIVE | _UP_WORDS | _DOWN_WORDS


def is_metric(metric: Any) -> bool:
    return metric in METRICS


def _word(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _number(value: Any) -> float | None:
    """A reading as a number; ``None`` for anything else, a negative one
    included (no reading here can be below zero but a temperature, which
    ``_signed`` reads)."""
    found = _signed(value)
    return found if found is not None and found >= 0 else None


def _signed(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    return number if math.isfinite(number) else None


def _named(fields: dict[str, Any]) -> dict[str, Any]:
    """``fields`` by their names without case or punctuation."""
    return {_word(name): value for name, value in fields.items()}


def _leaves(tree: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every object of a status tree (``collector.statistics_tree``) that
    has fields of its own, at any depth, with its key."""
    if not isinstance(tree, dict):
        return
    for key, entry in tree.items():
        if not isinstance(entry, dict):
            continue
        fields = entry.get("fields")
        # An empty leaf is still a component. Dropping it makes an
        # incomplete hardware table look like an entirely healthy one.
        if fields or not entry.get("children"):
            yield str(key), fields if isinstance(fields, dict) else {}
        yield from _leaves(entry.get("children"))


def _share(used: float | None, total: float | None) -> float | None:
    if used is None or total is None or total <= 0 or used > total:
        return None
    return round(used / total * 100.0, 1)


def _cpu(tree: Any) -> float | None:
    loads: list[float] = []
    for _key, fields in _leaves(tree):
        named = _named(fields)
        used = next((v for name in _CPU_USED if (v := _number(named.get(name))) is not None), None)
        if used is None:
            idle = next((v for name in _CPU_IDLE if (v := _number(named.get(name))) is not None), None)
            used = 100.0 - idle if idle is not None and idle <= 100 else None
        if used is not None and used <= 100:
            loads.append(used)
    return round(sum(loads) / len(loads), 1) if loads else None


def _memory(tree: Any) -> tuple[float | None, float | None]:
    memory = tmm = None
    for _key, fields in _leaves(tree):
        named = _named(fields)
        if "memorytotal" in named:
            memory = _share(_number(named.get("memoryused")), _number(named.get("memorytotal")))
        if "tmmmemorytotal" in named:
            tmm = _share(_number(named.get("tmmmemoryused")), _number(named.get("tmmmemorytotal")))
    return memory, tmm


def _disks(rows: Any) -> list[dict[str, Any]] | None:
    if not isinstance(rows, list):
        return None
    found: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        size, free, used = _number(row.get("size")), _number(row.get("vgFree")), _number(row.get("vgInUse"))
        if size is not None and free is not None and free <= size:
            used = size - free
        found.append({"name": str(row.get("name") or "?"), "size_mb": size, "pct": _share(used, size)})
    return found


def _table(hardware: Any, word: str) -> list[tuple[str, dict[str, Any]]] | None:
    """The rows of the hardware table whose name holds ``word`` (``fan``,
    ``powersupply``, ``temperature``); ``None`` when the device has no such
    table (a Virtual Edition), which is not a table without rows that are
    down."""
    if not isinstance(hardware, dict):
        return None
    rows: list[tuple[str, dict[str, Any]]] = []
    for key, entry in hardware.items():
        if not isinstance(entry, dict):
            continue
        if word in _word(key):
            rows.extend((name, _named(fields)) for name, fields in _leaves({key: entry}))
        else:
            rows.extend(_table(entry.get("children"), word) or [])
    return rows or None


def _components(hardware: Any, word: str) -> list[dict[str, Any]] | None:
    rows = _table(hardware, word)
    if rows is None:
        return None
    return [
        {"name": str(fields.get("index", name)), "status": str(fields.get("status") or fields.get(f"{word}status") or "")}
        for name, fields in rows
    ]


def _temperatures(hardware: Any) -> list[dict[str, Any]] | None:
    rows = _table(hardware, "temperature")
    if rows is None:
        return None
    found: list[dict[str, Any]] = []
    for name, fields in rows:
        value = _signed(next((v for k, v in fields.items() if k.startswith("temp")), None))
        limit = _signed(next((v for k, v in fields.items() if k.startswith(("hilimit", "highlimit"))), None))
        label = str(fields.get("location") or fields.get("index") or name)
        # A limit of 0 is the device's way of saying it has none.
        found.append({
            "name": label,
            "value": value,
            "limit": limit if limit and limit > 0 else None,
            "unlimited": limit == 0,
        })
    return found


def _interfaces(tree: Any) -> list[dict[str, Any]] | None:
    if not isinstance(tree, dict):
        return None
    found: list[dict[str, Any]] = []
    for key, fields in _leaves(tree):
        named = _named(fields)
        found.append(
            {
                "name": str(fields.get("tmName") or key),
                "status": str(named.get("status") or ""),
                "bits_in": _number(fields.get("counters.bitsIn")),
                "bits_out": _number(fields.get("counters.bitsOut")),
                "errors": (
                    None
                    if (e_in := _number(fields.get("counters.errorsIn"))) is None
                    or (e_out := _number(fields.get("counters.errorsOut"))) is None
                    else e_in + e_out
                ),
            }
        )
    return found


def _down(rows: list[dict[str, Any]] | None) -> list[str] | None:
    """A known failure counts even in a partial table. Report zero only
    when every participating component is known to be healthy."""
    if rows is None:
        return None
    judged = [row for row in rows if _word(row["status"]) not in _INACTIVE]
    if not judged:
        return None
    down = [row["name"] for row in judged if _word(row["status"]) in _DOWN_WORDS]
    if not down and any(_word(row["status"]) not in _UP_WORDS for row in judged):
        return None
    return down


def _partial_metrics(detail: dict[str, Any]) -> set[str]:
    """On a partial table the observed maximum or count is only a lower bound."""
    partial = set()
    if any(d.get("pct") is None for d in detail.get("disks") or []):
        partial.add(DISK_PCT)
    if any(t.get("value") is None for t in detail.get("temperatures") or []):
        partial.add(TEMPERATURE_C)
    for alert, (metric, _) in _COUNTS.items():
        rows = detail.get(_DETAIL_KEYS[alert]) or []
        if any(_word(r.get("status")) not in _KNOWN_STATES for r in rows):
            partial.add(metric)
    return partial


def device_health(raw: dict[str, Any]) -> dict[str, Any] | None:
    """The health of the appliance that answered: ``values`` (every metric
    of :data:`METRICS`, ``None`` when not read) and ``detail`` (``disks``,
    ``power_supplies``, ``fans``, ``temperatures``, ``interfaces``: a list,
    or ``None`` when not read). ``None`` when the collection made no health
    read at all (an older stored collection, a pass that ended early)."""
    health = raw.get("health")
    if not isinstance(health, dict):
        return None
    values: dict[str, float | None] = dict.fromkeys(METRICS)
    values[CPU_PCT] = _cpu(health.get(_CPU))
    values[MEMORY_PCT], values[TMM_MEMORY_PCT] = _memory(health.get(_MEMORY))
    disks = _disks(health.get(_DISKS))
    filled = [disk["pct"] for disk in disks or [] if disk["pct"] is not None]
    values[DISK_PCT] = max(filled, default=None)
    hardware = health.get(_HARDWARE)
    supplies, fans = _components(hardware, "powersupply"), _components(hardware, "fan")
    temperatures = _temperatures(hardware)
    interfaces = _interfaces(health.get(_INTERFACES))
    for metric, rows in ((POWER_SUPPLIES_DOWN, supplies), (FANS_DOWN, fans), (INTERFACES_DOWN, interfaces)):
        down = _down(rows)
        values[metric] = float(len(down)) if down is not None else None
    values[TEMPERATURE_C] = max((t["value"] for t in temperatures or [] if t["value"] is not None), default=None)
    return {
        "values": values,
        "detail": {
            "disks": disks,
            "power_supplies": supplies,
            "fans": fans,
            "temperatures": temperatures,
            "interfaces": interfaces,
        },
    }


def entity_values(snapshot: object) -> list[dict[str, Any]]:
    """One row per appliance of a snapshot that carries health values (the
    device that answered, ``normalize.build_snapshot``): ``entity_type``
    (``device``), ``entity_id`` (the node's), ``name``, ``kind``, ``site``,
    ``host_id`` (the inventory host it is), ``values`` and ``detail``."""
    if not isinstance(snapshot, dict):
        return []
    rows: list[dict[str, Any]] = []
    for node in snapshot.get("nodes") or []:
        if not isinstance(node, dict) or node.get("kind") != KIND_APPLIANCE or not node.get("id"):
            continue
        if not isinstance(node.get("values"), dict):
            continue
        host_id = (node.get("inventory") or {}).get("host_id") if isinstance(node.get("inventory"), dict) else None
        detail = node["health"] if isinstance(node.get("health"), dict) else {}
        rows.append(
            {
                "entity_type": "device",
                "entity_id": str(node["id"]),
                "name": str(node.get("label") or node["id"]),
                "kind": KIND_APPLIANCE,
                "site": str(node.get("site") or ""),
                "host_id": host_id,
                "values": {metric: node["values"].get(metric) for metric in METRICS},
                "detail": detail,
                "partial_metrics": _partial_metrics(detail),
            }
        )
    return rows


# ── built-in alerts ──────────────────────────────────────────────────────────

CPU = "cpu"
MEMORY = "memory"
TMM_MEMORY = "tmm_memory"
DISK = "disk"
POWER_SUPPLY = "power_supply"
FAN = "fan"
TEMPERATURE = "temperature"
INTERFACE = "interface"

# name -> (metric, warning level, critical level or None). The levels of CPU
# and memory are those of a vSphere host or a Hyper-V server. A disk counts
# later than a datastore: its value is the volume group's share in use, and
# an appliance with two software volumes is well filled by design.
_LEVELS: dict[str, tuple[str, float, float | None]] = {
    CPU: (CPU_PCT, 90.0, 95.0),
    MEMORY: (MEMORY_PCT, 90.0, 95.0),
    TMM_MEMORY: (TMM_MEMORY_PCT, 90.0, 95.0),
    DISK: (DISK_PCT, 90.0, 98.0),
}
# name -> (metric, severity): raised while at least one is down.
_COUNTS: dict[str, tuple[str, str]] = {
    POWER_SUPPLY: (POWER_SUPPLIES_DOWN, "critical"),
    FAN: (FANS_DOWN, "warning"),
    INTERFACE: (INTERFACES_DOWN, "warning"),
}
_DETAIL_KEYS = {POWER_SUPPLY: "power_supplies", FAN: "fans", INTERFACE: "interfaces"}
_NOUNS = {
    CPU: "CPU",
    MEMORY: "memory",
    TMM_MEMORY: "TMM memory",
    POWER_SUPPLY: "power supply",
    FAN: "fan",
    INTERFACE: "interface",
}
ALERT_NAMES: tuple[str, ...] = (*_LEVELS, *_COUNTS, TEMPERATURE)


def _check(name: str, metric: str, severity: str, value: float, threshold: float, message: str) -> dict[str, Any]:
    return {
        "name": name,
        "metric": metric,
        "severity": severity,
        "value": float(value),
        "threshold": float(threshold),
        "message": message,
    }


def _detail(row: dict[str, Any], key: str) -> list[dict[str, Any]]:
    found = (row.get("detail") or {}).get(key)
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def _names(items: list[str]) -> str:
    shown = ", ".join(items[:5])
    return f"{shown} and {len(items) - 5} more" if len(items) > 5 else shown


def alert_checks(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The built-in alerts the values of one ``entity_values`` row raise:
    ``name``, ``metric``, ``severity``, ``value``, ``threshold`` and
    ``message``. A value that was not read raises nothing."""
    name, values = row["name"], row["values"]
    checks: list[dict[str, Any]] = []
    for alert, (metric, warning, critical) in _LEVELS.items():
        value = values.get(metric)
        if value is None or value < warning:
            continue
        is_critical = critical is not None and value >= critical
        level = critical if is_critical and critical is not None else warning
        if alert == DISK:
            full = [d["name"] for d in _detail(row, "disks") if d.get("pct") is not None and d["pct"] >= warning]
            named = f" ({_names(full)})" if full else ""
            message = f"BIG-IP {name}: a logical disk{named} is {value:.1f}% in use"
        else:
            message = f"BIG-IP {name} is using {value:.1f}% of its {_NOUNS[alert]}"
        checks.append(_check(alert, metric, "critical" if is_critical else "warning", value, level, message))
    for alert, (metric, severity) in _COUNTS.items():
        value = values.get(metric)
        if value is None or value < 1:
            continue
        down = [
            str(item.get("name") or "")
            for item in _detail(row, _DETAIL_KEYS[alert])
            if _word(item.get("status")) in _DOWN_WORDS
        ]
        noun = _NOUNS[alert]
        which = f" {_names(down)}" if down else ""
        verb = "is" if value == 1 else "are"
        plural = noun if value == 1 else ("power supplies" if alert == POWER_SUPPLY else f"{noun}s")
        checks.append(_check(alert, metric, severity, value, 1.0, f"BIG-IP {name}: {plural}{which} {verb} down"))
    hot = [
        t
        for t in _detail(row, "temperatures")
        if isinstance(t.get("value"), (int, float))
        and isinstance(t.get("limit"), (int, float))
        and t["value"] >= t["limit"]
    ]
    if hot and values.get(TEMPERATURE_C) is not None:
        worst = max(hot, key=lambda t: t["value"] - t["limit"])
        checks.append(
            _check(
                TEMPERATURE,
                TEMPERATURE_C,
                "critical",
                worst["value"],
                worst["limit"],
                f"BIG-IP {name}: temperature sensor {worst.get('name') or '?'} reads {worst['value']:.0f} C, "
                f"at or over its limit of {worst['limit']:.0f} C",
            )
        )
    return checks


def cleared_alerts(row: dict[str, Any]) -> list[str]:
    """The built-in alerts of one row whose value was read and raises
    nothing: only these resolve. A value that was not read clears nothing."""
    values = row["values"]
    raised = {check["name"] for check in alert_checks(row)}
    metric_of = {
        **{alert: metric for alert, (metric, _w, _c) in _LEVELS.items()},
        **{alert: metric for alert, (metric, _s) in _COUNTS.items()},
        TEMPERATURE: TEMPERATURE_C,
    }
    # A partial table proves a failure but cannot confirm recovery.
    if any(t.get("limit") is None and not t.get("unlimited") for t in _detail(row, "temperatures")):
        metric_of.pop(TEMPERATURE)
    partial = row.get("partial_metrics", ())
    return [
        alert for alert, metric in metric_of.items()
        if alert not in raised and metric not in partial and values.get(metric) is not None
    ]
