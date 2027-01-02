"""The measured values of what a vSphere collection read, and the alerts on
them.

Pure mapping, no storage: ``entity_values`` reads the collector's result
(stored as ``snapshot["inventory"]``) and returns, for every host, virtual
machine and datastore the availability tracker follows
(``availability.entity_records``: the same ``entity_type`` and
``entity_id``), the values of this collection by metric name
(:data:`METRICS`):

- a **host**: CPU used (MHz, and % of all its cores), memory used (MB, and
  % of its memory), the space used on the datastores it mounts (bytes and
  %), disk latency and network traffic in and out;
- a **virtual machine**: CPU used (MHz), memory its host gives it and
  memory the guest is using (MB), the space its files take (bytes), disk
  latency, network traffic in and out, and the age of its oldest snapshot
  in days (0 when it has none);
- a **datastore**: capacity, free and used space (bytes) and % used.

Every metric of an entity's kind is in its ``values``; one this collection
did not read is ``None``. ``None`` is a gap in the history: it is stored as
"not read", never as 0, it raises no alert and resolves none. A host that
is not connected and a machine that is not running have no CPU, memory,
latency or traffic; a share needs both the use and the capacity; a host's
storage needs every datastore it mounts.

``alert_checks`` gives the built-in alerts a set of values raises
(:data:`ALERTS`: a datastore filling up, a host short of CPU or of memory,
a machine with an old snapshot) and ``cleared_alerts`` the ones whose value
was read and is back under its level. ``netcontrol.routes.entity_values``
stores the values and raises and resolves the alerts.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, NamedTuple

from netcontrol.integrations.vsphere.availability import (
    KIND_DATASTORE,
    KIND_HOST,
    KIND_VM,
    entity_records,
)
from netcontrol.integrations.vsphere.records import vm_uid

PROVIDER = "vsphere"

CPU_MHZ = "vsphere_cpu_mhz"
CPU_PCT = "vsphere_cpu_pct"
MEMORY_MB = "vsphere_memory_mb"
MEMORY_PCT = "vsphere_memory_pct"
GUEST_MEMORY_MB = "vsphere_guest_memory_mb"
STORAGE_USED_BYTES = "vsphere_storage_used_bytes"
STORAGE_FREE_BYTES = "vsphere_storage_free_bytes"
STORAGE_CAPACITY_BYTES = "vsphere_storage_capacity_bytes"
STORAGE_USED_PCT = "vsphere_storage_used_pct"
DISK_LATENCY_MS = "vsphere_disk_latency_ms"
NET_IN_BPS = "vsphere_net_in_bps"
NET_OUT_BPS = "vsphere_net_out_bps"
SNAPSHOT_AGE_DAYS = "vsphere_snapshot_age_days"


class Metric(NamedTuple):
    label: str
    # ``%``, ``MHz``, ``MB``, ``bytes``, ``ms``, ``bps`` or ``days``.
    unit: str


# Every value kept, in the order the charts show them.
METRICS: dict[str, Metric] = {
    CPU_PCT: Metric("CPU used", "%"),
    CPU_MHZ: Metric("CPU used", "MHz"),
    MEMORY_PCT: Metric("Memory used", "%"),
    MEMORY_MB: Metric("Memory used", "MB"),
    GUEST_MEMORY_MB: Metric("Memory the guest is using", "MB"),
    STORAGE_USED_PCT: Metric("Storage used", "%"),
    STORAGE_USED_BYTES: Metric("Storage used", "bytes"),
    STORAGE_FREE_BYTES: Metric("Storage free", "bytes"),
    STORAGE_CAPACITY_BYTES: Metric("Storage capacity", "bytes"),
    DISK_LATENCY_MS: Metric("Disk latency", "ms"),
    NET_IN_BPS: Metric("Network traffic in", "bps"),
    NET_OUT_BPS: Metric("Network traffic out", "bps"),
    SNAPSHOT_AGE_DAYS: Metric("Age of the oldest snapshot", "days"),
}

# The metrics each kind of entity has. A cluster has none of its own.
KIND_METRICS: dict[str, tuple[str, ...]] = {
    KIND_HOST: (
        CPU_PCT,
        CPU_MHZ,
        MEMORY_PCT,
        MEMORY_MB,
        STORAGE_USED_PCT,
        STORAGE_USED_BYTES,
        DISK_LATENCY_MS,
        NET_IN_BPS,
        NET_OUT_BPS,
    ),
    KIND_VM: (
        CPU_MHZ,
        MEMORY_MB,
        GUEST_MEMORY_MB,
        STORAGE_USED_BYTES,
        DISK_LATENCY_MS,
        NET_IN_BPS,
        NET_OUT_BPS,
        SNAPSHOT_AGE_DAYS,
    ),
    KIND_DATASTORE: (STORAGE_USED_PCT, STORAGE_USED_BYTES, STORAGE_FREE_BYTES, STORAGE_CAPACITY_BYTES),
}

KIND_LABELS = {KIND_HOST: "Host", KIND_VM: "Virtual machine", KIND_DATASTORE: "Datastore"}


def is_metric(metric: Any) -> bool:
    return metric in METRICS


# ── values ───────────────────────────────────────────────────────────────────


def _number(value: Any) -> float | None:
    """A reading as a number; ``None`` for anything else and for a negative
    one (the vendor's "no value")."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value >= 0 else None


def _share(used: float | None, capacity: float | None) -> float | None:
    if used is None or capacity is None or capacity <= 0:
        return None
    return round(min(100.0, used * 100.0 / capacity), 2)


def _rows(inventory: dict[str, Any], key: str) -> list[dict[str, Any]]:
    found = inventory.get(key)
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def snapshot_age(snapshots: Any, now: datetime) -> tuple[float | None, str, int]:
    """``(age in days of the oldest snapshot, its name, how many there
    are)``. No snapshot is an age of 0. The age is ``None`` when the list
    was not read, or when it has snapshots and none of them has a creation
    time that can be read."""
    if not isinstance(snapshots, list):
        return None, "", 0
    rows = [row for row in snapshots if isinstance(row, dict)]
    if not rows:
        return 0.0, "", 0
    dated = [(created, str(row.get("name") or "")) for row in rows if (created := _parse_time(row.get("created")))]
    if not dated:
        return None, "", len(rows)
    created, name = min(dated, key=lambda item: item[0])
    return round(max(0.0, (now - created).total_seconds() / 86400.0), 2), name, len(rows)


def datastore_values(
    datastore: dict[str, Any], names: tuple[str, ...] = KIND_METRICS[KIND_DATASTORE]
) -> dict[str, float | None]:
    """Storage readings in chart order, under the provider's metric names."""
    capacity, free = _number(datastore.get("capacity_bytes")), _number(datastore.get("free_bytes"))
    used = capacity - free if capacity is not None and free is not None and free <= capacity else None
    return dict(zip(names, (_share(used, capacity), used, free, capacity), strict=True))


def _host_storage(host: dict[str, Any], datastores: dict[str, dict[str, float | None]] | None) -> tuple[Any, Any]:
    """``(bytes used, capacity)`` over the datastores the host mounts;
    ``(None, None)`` unless every one of them was read with its sizes."""
    refs = [str(ref) for ref in host.get("datastores") or []]
    if not refs or datastores is None:
        return None, None
    used = capacity = 0.0
    for ref in refs:
        values = datastores.get(ref)
        if values is None or values[STORAGE_USED_BYTES] is None or values[STORAGE_CAPACITY_BYTES] is None:
            return None, None
        used += values[STORAGE_USED_BYTES] or 0.0
        capacity += values[STORAGE_CAPACITY_BYTES] or 0.0
    return used, capacity


def _host_values(host: dict[str, Any], datastores: dict[str, dict[str, float | None]] | None) -> dict[str, Any]:
    cpu, memory = _number(host.get("cpu_usage_mhz")), _number(host.get("memory_usage_mb"))
    used, capacity = _host_storage(host, datastores)
    return {
        CPU_PCT: _share(cpu, _number(host.get("cpu_capacity_mhz"))),
        CPU_MHZ: cpu,
        MEMORY_PCT: _share(memory, _number(host.get("memory_capacity_mb"))),
        MEMORY_MB: memory,
        STORAGE_USED_PCT: _share(used, capacity),
        STORAGE_USED_BYTES: used,
        DISK_LATENCY_MS: _number(host.get("disk_latency_ms")),
        NET_IN_BPS: _number(host.get("net_in_bps")),
        NET_OUT_BPS: _number(host.get("net_out_bps")),
    }


def _vm_values(vm: dict[str, Any], now: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    age, name, count = snapshot_age(vm.get("snapshots"), now)
    values = {
        CPU_MHZ: _number(vm.get("cpu_usage_mhz")),
        MEMORY_MB: _number(vm.get("host_memory_mb")),
        GUEST_MEMORY_MB: _number(vm.get("guest_memory_mb")),
        STORAGE_USED_BYTES: _number(vm.get("storage_committed_bytes")),
        DISK_LATENCY_MS: _number(vm.get("disk_latency_ms")),
        NET_IN_BPS: _number(vm.get("net_in_bps")),
        NET_OUT_BPS: _number(vm.get("net_out_bps")),
        SNAPSHOT_AGE_DAYS: age,
    }
    return values, {"snapshot_name": name, "snapshot_count": count}


def entity_values(inventory: object, now: datetime | None = None) -> list[dict[str, Any]]:
    """One row per tracked host, virtual machine and datastore of a
    collected inventory: ``entity_type``, ``entity_id``, ``name``, ``kind``,
    ``site``, ``host_id`` (the inventory host a host is, if any), ``values``
    (``{metric: number or None}``, every metric of its kind) and
    ``detail`` (what an alert's text names besides the value)."""
    if not isinstance(inventory, dict):
        return []
    now = now or datetime.now(UTC)
    found = inventory.get("complete_lists")
    complete: dict[str, Any] = found if isinstance(found, dict) else {}
    datastore_rows = {str(d.get("ref")): d for d in _rows(inventory, "datastores") if d.get("ref")}
    storage = {ref: datastore_values(row) for ref, row in datastore_rows.items()}
    hosts = {str(h.get("ref")): h for h in _rows(inventory, "hosts") if h.get("ref")}
    machines = {f"vm:{uid}": vm for vm in _rows(inventory, "virtual_machines") if (uid := vm_uid(vm))}
    out: list[dict[str, Any]] = []
    for record in entity_records(inventory):
        kind = str((record.get("meta") or {}).get("kind") or "")
        entity_id = str(record["entity_id"])
        detail: dict[str, Any] = {}
        if kind == KIND_HOST and entity_id in hosts:
            # A datastore list with a part missing proves nothing about a sum.
            values = _host_values(hosts[entity_id], storage if complete.get("datastores") else None)
        elif kind == KIND_VM and entity_id in machines:
            values, detail = _vm_values(machines[entity_id], now)
        elif kind == KIND_DATASTORE and entity_id in storage:
            values = storage[entity_id]
        else:
            continue
        out.append(
            {
                "entity_type": record["entity_type"],
                "entity_id": entity_id,
                "name": record["name"],
                "kind": kind,
                "site": record.get("site") or "",
                "host_id": record.get("host_id"),
                "values": {metric: values.get(metric) for metric in KIND_METRICS[kind]},
                "detail": detail,
            }
        )
    return out


# ── built-in alerts ──────────────────────────────────────────────────────────


class Alert(NamedTuple):
    """One built-in alert: the kind of entity, the value it watches and the
    levels (a value at or above ``warning`` raises it, at or above
    ``critical`` raises it to critical; ``None``: no critical level)."""

    name: str
    kind: str
    metric: str
    warning: float
    critical: float | None


DATASTORE_FULL = "datastore_full"
HOST_CPU = "host_cpu"
HOST_MEMORY = "host_memory"
OLD_SNAPSHOT = "old_snapshot"

ALERTS: tuple[Alert, ...] = (
    Alert(DATASTORE_FULL, KIND_DATASTORE, STORAGE_USED_PCT, 85.0, 95.0),
    Alert(HOST_CPU, KIND_HOST, CPU_PCT, 90.0, 95.0),
    Alert(HOST_MEMORY, KIND_HOST, MEMORY_PCT, 90.0, 95.0),
    Alert(OLD_SNAPSHOT, KIND_VM, SNAPSHOT_AGE_DAYS, 7.0, None),
)
ALERT_NAMES: tuple[str, ...] = tuple(alert.name for alert in ALERTS)


def alert_dedup_key(entity_key: str, name: str) -> str:
    """The dedup key of built-in alert ``name`` of the entity whose state
    alert has the key ``entity_key`` (``topo:vsphere:<source>:<type>:<id>``)."""
    return f"{entity_key}:value:{name}"


def rule_dedup_key(entity_key: str, rule_id: int) -> str:
    """The dedup key of the alert of alert rule ``rule_id`` on that entity."""
    return f"{entity_key}:rule:{int(rule_id)}"


def _gigabytes(value: Any) -> str:
    return f"{float(value) / 2**30:.1f} GB" if isinstance(value, (int, float)) else "?"


def _message(alert: Alert, row: dict[str, Any], value: float) -> str:
    name, values, detail = row["name"], row["values"], row.get("detail") or {}
    if alert.name == DATASTORE_FULL:
        return (
            f"Datastore {name} is {value:.1f}% full ({_gigabytes(values.get(STORAGE_FREE_BYTES))} free of "
            f"{_gigabytes(values.get(STORAGE_CAPACITY_BYTES))})"
        )
    if alert.name == HOST_CPU:
        return f"Host {name} is using {value:.1f}% of its CPU"
    if alert.name == HOST_MEMORY:
        return f"Host {name} is using {value:.1f}% of its memory"
    count = int(detail.get("snapshot_count") or 0)
    named = f' ("{detail["snapshot_name"]}")' if detail.get("snapshot_name") else ""
    more = f", {count} snapshots in all" if count > 1 else ""
    return f"Virtual machine {name} has a snapshot{named} that is {value:.0f} days old{more}"


def alert_checks(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The built-in alerts the values of one ``entity_values`` row raise:
    ``name``, ``metric``, ``severity``, ``value``, ``threshold`` and
    ``message``. A value that was not read raises nothing."""
    checks: list[dict[str, Any]] = []
    for alert in ALERTS:
        value = row["values"].get(alert.metric) if alert.kind == row["kind"] else None
        if value is None or value < alert.warning:
            continue
        critical = alert.critical is not None and value >= alert.critical
        checks.append(
            {
                "name": alert.name,
                "metric": alert.metric,
                "severity": "critical" if critical else "warning",
                "value": float(value),
                "threshold": float(alert.critical if critical and alert.critical is not None else alert.warning),
                "message": _message(alert, row, float(value)),
            }
        )
    return checks


def cleared_alerts(row: dict[str, Any]) -> list[str]:
    """The built-in alerts of one row whose value was read and is under its
    level: only these resolve. A value that was not read clears nothing."""
    return [
        alert.name
        for alert in ALERTS
        if alert.kind == row["kind"]
        and (value := row["values"].get(alert.metric)) is not None
        and value < alert.warning
    ]
