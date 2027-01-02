"""The measured values of the Hyper-V servers, datastores and virtual machines the
availability tracker follows, and the alerts on them.

Pure mapping, no storage: ``entity_values`` reads the inventory of
``availability.build_inventory`` and returns, for every server and virtual
machine (the same ``entity_type`` and ``entity_id`` as
``availability.entity_records``), the values of this pass by metric name
(:data:`METRICS`):

- a **server**: CPU used and memory used (%, of Windows itself, from the
  health report of the same agent), how many of its machines run, and the
  memory assigned to them (MB);
- a **virtual machine**: CPU used (%, the mean load of its virtual
  processors) and the memory Hyper-V has assigned to it (MB);
- a **datastore**: capacity, free and used bytes and percentage used.

Every metric of an entity's kind is in its ``values``; one that was not read
is ``None``. ``None`` is a gap in the history: it is stored as "not read",
never as 0, it raises no alert and resolves none. A machine that does not
run has no CPU and no assigned memory; a server whose report is not current
has no value at all; a count needs the server's whole list of machines, and
a sum needs the value of every running one.

What Windows does not give here (gaps): a machine's disk latency, its
network traffic, the memory its guest is using and the space its files take;
a server-wide storage total; the age of a checkpoint. A failover cluster has no values
of its own.

``alert_checks`` gives the built-in alerts a set of values raises
(:data:`ALERTS`: a server short of CPU or memory, a datastore filling up) and ``cleared_alerts``
the ones whose value was read and is back under its level.
``netcontrol.routes.entity_values`` stores the values and raises and
resolves the alerts.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.hyperv.availability import (
    KIND_DATASTORE,
    KIND_HOST,
    KIND_VM,
    PROVIDER,
    entity_records,
    host_entity_id,
    vm_entity_id,
)
from netcontrol.integrations.vsphere.metrics import Alert, Metric, datastore_values

__all__ = [
    "ALERTS",
    "ALERT_NAMES",
    "KIND_METRICS",
    "METRICS",
    "PROVIDER",
    "alert_checks",
    "cleared_alerts",
    "entity_values",
    "is_metric",
]

CPU_PCT = "hyperv_cpu_pct"
MEMORY_PCT = "hyperv_memory_pct"
MEMORY_ASSIGNED_MB = "hyperv_memory_assigned_mb"
RUNNING_MACHINES = "hyperv_running_machines"
STORAGE_USED_PCT = "hyperv_storage_used_pct"
STORAGE_USED_BYTES = "hyperv_storage_used_bytes"
STORAGE_FREE_BYTES = "hyperv_storage_free_bytes"
STORAGE_CAPACITY_BYTES = "hyperv_storage_capacity_bytes"

# Every value kept, in the order the charts show them.
METRICS: dict[str, Metric] = {
    CPU_PCT: Metric("CPU used", "%"),
    MEMORY_PCT: Metric("Memory used", "%"),
    MEMORY_ASSIGNED_MB: Metric("Memory assigned to virtual machines", "MB"),
    RUNNING_MACHINES: Metric("Virtual machines running", "count"),
    STORAGE_USED_PCT: Metric("Storage used", "%"),
    STORAGE_USED_BYTES: Metric("Storage used", "bytes"),
    STORAGE_FREE_BYTES: Metric("Storage free", "bytes"),
    STORAGE_CAPACITY_BYTES: Metric("Storage capacity", "bytes"),
}

# The metrics each kind of entity has. A failover cluster has none of its own.
KIND_METRICS: dict[str, tuple[str, ...]] = {
    KIND_HOST: (CPU_PCT, MEMORY_PCT, MEMORY_ASSIGNED_MB, RUNNING_MACHINES),
    KIND_VM: (CPU_PCT, MEMORY_ASSIGNED_MB),
    KIND_DATASTORE: (STORAGE_USED_PCT, STORAGE_USED_BYTES, STORAGE_FREE_BYTES, STORAGE_CAPACITY_BYTES),
}


def is_metric(metric: Any) -> bool:
    return metric in METRICS


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value >= 0 else None


def _rows(inventory: dict[str, Any], key: str) -> list[dict[str, Any]]:
    found = inventory.get(key)
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def _host_values(host: dict[str, Any]) -> dict[str, float | None]:
    values: dict[str, float | None] = dict.fromkeys(KIND_METRICS[KIND_HOST])
    if not host.get("fresh"):
        return values  # an old report measures nothing now
    values[CPU_PCT] = _number(host.get("cpu_percent"))
    values[MEMORY_PCT] = _number(host.get("memory_percent"))
    machines = host.get("machines")
    if host.get("role") != "ok" or not isinstance(machines, list) or not host.get("machines_complete"):
        return values  # a list that failed or was cut gives no count and no sum
    running = [row for row in machines if row.get("state") == "running"]
    values[RUNNING_MACHINES] = float(len(running))
    assigned = [_number(row.get("memory_assigned_mb")) for row in running]
    if all(value is not None for value in assigned):
        values[MEMORY_ASSIGNED_MB] = float(sum(value or 0.0 for value in assigned))
    return values


def _vm_values(vm: dict[str, Any], holder: dict[str, Any] | None) -> dict[str, float | None]:
    values: dict[str, float | None] = dict.fromkeys(KIND_METRICS[KIND_VM])
    reported = vm.get("reported")
    if holder is None or not holder.get("fresh") or not isinstance(reported, dict):
        return values
    if reported.get("state") != "running":
        return values  # a machine that does not run uses nothing that is read
    values[CPU_PCT] = _number(reported.get("cpu_percent"))
    values[MEMORY_ASSIGNED_MB] = _number(reported.get("memory_assigned_mb"))
    return values


def entity_values(inventory: object) -> list[dict[str, Any]]:
    """One row per tracked server, datastore and virtual machine of an inventory:
    ``entity_type``, ``entity_id``, ``name``, ``kind``, ``site``,
    ``host_id`` (the inventory host a server is), ``values``
    (``{metric: number or None}``, every metric of its kind) and ``detail``
    (empty: the alerts name nothing besides the value)."""
    if not isinstance(inventory, dict):
        return []
    hosts = {int(h["host_id"]): h for h in _rows(inventory, "hosts") if h.get("host_id") is not None}
    by_id: dict[str, dict[str, float | None]] = {
        host_entity_id(host_id): _host_values(host) for host_id, host in hosts.items()
    }
    for vm in _rows(inventory, "virtual_machines"):
        holder = hosts.get(int(vm["holder_id"])) if vm.get("holder_id") is not None else None
        by_id[vm_entity_id(str(vm.get("uid") or ""))] = _vm_values(vm, holder)
    for volume in _rows(inventory, "datastores"):
        by_id[volume["uid"]] = datastore_values(volume, KIND_METRICS[KIND_DATASTORE])
    out: list[dict[str, Any]] = []
    for record in entity_records(inventory):
        kind = str((record.get("meta") or {}).get("kind") or "")
        values = by_id.get(str(record["entity_id"]))
        if kind not in KIND_METRICS or values is None:
            continue
        out.append(
            {
                "entity_type": record["entity_type"],
                "entity_id": record["entity_id"],
                "name": record["name"],
                "kind": kind,
                "site": record.get("site") or "",
                "host_id": record.get("host_id"),
                "values": {metric: values.get(metric) for metric in KIND_METRICS[kind]},
                "detail": {},
            }
        )
    return out


# ── built-in alerts ──────────────────────────────────────────────────────────

HOST_CPU = "host_cpu"
HOST_MEMORY = "host_memory"
DATASTORE_FULL = "datastore_full"

# The levels of the same alerts on a vSphere host.
ALERTS: tuple[Alert, ...] = (
    Alert(HOST_CPU, KIND_HOST, CPU_PCT, 90.0, 95.0),
    Alert(HOST_MEMORY, KIND_HOST, MEMORY_PCT, 90.0, 95.0),
    Alert(DATASTORE_FULL, KIND_DATASTORE, STORAGE_USED_PCT, 85.0, 95.0),
)
ALERT_NAMES: tuple[str, ...] = tuple(alert.name for alert in ALERTS)


def _message(alert: Alert, row: dict[str, Any], value: float) -> str:
    if alert.name == DATASTORE_FULL:
        return f"Hyper-V datastore {row['name']} is filling up ({value:.1f}% used)"
    what = "CPU" if alert.name == HOST_CPU else "memory"
    return f"Hyper-V server {row['name']} is using {value:.1f}% of its {what}"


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
