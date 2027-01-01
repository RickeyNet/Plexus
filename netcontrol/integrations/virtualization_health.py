"""The health of the Virtualization page's records: the state, load and
open alerts of every host, cluster, datastore and virtual machine a VMware
vSphere source or the Hyper-V servers report.

Pure joining, no storage. ``build_health`` takes what is already stored
about the tracked entities (their state rows, their newest measured values
and their unresolved alerts) and the records of the page, and says which
record each entity is:

- a **cluster** record is the cluster entity of its source (vSphere: the
  record's ``source_id`` and ``source_uid``; Hyper-V: the bound failover
  cluster). A stand-alone host has no cluster entity: its record then takes
  the health of its one host;
- a **virtual machine** record is the machine entity with its identity;
- **hosts** and **datastores** are listed as the sources report them, a
  host with the inventory device it is (``host_id``) when it is one.

A record nothing reports (typed by hand, or mirrored from a cloud account)
is in none of the maps: the page shows it as before, without a state.

``load`` holds the values of the entity's last collection under the same
names for both sources; a value that collection did not read is ``None``
(a gap, never 0), and a value the source never gives is absent. A
cluster's load is the mean of its hosts that gave the value.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from netcontrol.integrations.hyperv import availability as hyperv_availability, metrics as hyperv_metrics
from netcontrol.integrations.vsphere import availability as vsphere_availability, metrics as vsphere_metrics

PROVIDER_VSPHERE = vsphere_metrics.PROVIDER
PROVIDER_HYPERV = hyperv_availability.PROVIDER
PROVIDERS = (PROVIDER_VSPHERE, PROVIDER_HYPERV)

KIND_HOST = vsphere_availability.KIND_HOST
KIND_VM = vsphere_availability.KIND_VM
KIND_CLUSTER = vsphere_availability.KIND_CLUSTER
KIND_DATASTORE = vsphere_availability.KIND_DATASTORE

_VM_PREFIX = "vm:"
_SEVERITY_RANK = {"critical": 3, "warning": 2, "info": 1}

# ``(provider, kind)`` -> load name -> the stored metric it is read from.
_LOAD_METRICS: dict[tuple[str, str], dict[str, str]] = {
    (PROVIDER_VSPHERE, KIND_HOST): {
        "cpu_pct": vsphere_metrics.CPU_PCT,
        "memory_pct": vsphere_metrics.MEMORY_PCT,
        "storage_pct": vsphere_metrics.STORAGE_USED_PCT,
    },
    (PROVIDER_VSPHERE, KIND_VM): {
        "cpu_mhz": vsphere_metrics.CPU_MHZ,
        "memory_mb": vsphere_metrics.MEMORY_MB,
        "storage_bytes": vsphere_metrics.STORAGE_USED_BYTES,
    },
    (PROVIDER_VSPHERE, KIND_DATASTORE): {
        "storage_pct": vsphere_metrics.STORAGE_USED_PCT,
        "capacity_bytes": vsphere_metrics.STORAGE_CAPACITY_BYTES,
        "free_bytes": vsphere_metrics.STORAGE_FREE_BYTES,
    },
    (PROVIDER_HYPERV, KIND_HOST): {
        "cpu_pct": hyperv_metrics.CPU_PCT,
        "memory_pct": hyperv_metrics.MEMORY_PCT,
        "running_machines": hyperv_metrics.RUNNING_MACHINES,
    },
    (PROVIDER_HYPERV, KIND_VM): {
        "cpu_pct": hyperv_metrics.CPU_PCT,
        "memory_mb": hyperv_metrics.MEMORY_ASSIGNED_MB,
    },
    (PROVIDER_HYPERV, KIND_DATASTORE): {
        "storage_pct": hyperv_metrics.STORAGE_USED_PCT,
        "storage_bytes": hyperv_metrics.STORAGE_USED_BYTES,
        "capacity_bytes": hyperv_metrics.STORAGE_CAPACITY_BYTES,
        "free_bytes": hyperv_metrics.STORAGE_FREE_BYTES,
    },
}
# What a cluster's load averages over its hosts.
_CLUSTER_LOAD = ("cpu_pct", "memory_pct")

EntityKey = tuple[str, int, str, str]


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def entity_key(row: Mapping[str, Any]) -> EntityKey:
    return (_text(row["provider"]), int(row["org_ref"]), _text(row["entity_type"]), _text(row["entity_id"]))


def entity_ref(key: EntityKey) -> str:
    """``<provider>:<org_ref>:<entity_type>:<entity_id>``: the key the
    entity's own page opens by, and the subject of its alerts."""
    return f"{key[0]}:{key[1]}:{key[2]}:{key[3]}"


def _kind(row: Mapping[str, Any]) -> str:
    meta = row.get("meta")
    return _text(meta.get("kind")) if isinstance(meta, Mapping) else ""


def _meta(row: Mapping[str, Any], name: str) -> str:
    meta = row.get("meta")
    return _text(meta.get(name)) if isinstance(meta, Mapping) else ""


def alert_counts(alerts: Iterable[Mapping[str, Any]], known: Iterable[str]) -> dict[str, dict[str, Any]]:
    """By entity ref, ``{"count", "severity"}`` of its unresolved alerts
    (``severity``: the worst of them). An alert names its entity as its
    subject, or by its key ``topo:<entity ref>`` with an optional
    ``:<name>`` behind it; an entity id may hold colons itself, so the
    longest known ref the key starts with is taken. An alert of no known
    entity is left out."""
    refs = set(known)
    counts: dict[str, dict[str, Any]] = {}
    for alert in alerts:
        ref = ""
        subject = _text(alert.get("subject_ref"))
        if _text(alert.get("subject_kind")) == "entity" and subject in refs:
            ref = subject
        else:
            rest = _text(alert.get("dedup_key")).removeprefix("topo:")
            while rest:
                if rest in refs:
                    ref = rest
                    break
                if ":" not in rest:
                    break
                rest = rest.rsplit(":", 1)[0]
        if not ref:
            continue
        entry = counts.setdefault(ref, {"count": 0, "severity": ""})
        entry["count"] += 1
        severity = _text(alert.get("severity")).lower()
        if _SEVERITY_RANK.get(severity, 0) > _SEVERITY_RANK.get(entry["severity"], 0):
            entry["severity"] = severity
    return counts


def _load(provider: str, kind: str, sample: Mapping[str, Any] | None) -> dict[str, float | None]:
    names = _LOAD_METRICS.get((provider, kind), {})
    values = (sample or {}).get("values") or {}
    return {name: values.get(metric) for name, metric in names.items()}


def _mean_load(members: list[dict[str, Any]]) -> dict[str, float | None]:
    load: dict[str, float | None] = {}
    for name in _CLUSTER_LOAD:
        read = [m["load"][name] for m in members if m["load"].get(name) is not None]
        load[name] = round(sum(read) / len(read), 1) if read else None
    return load


def build_health(
    states: Iterable[Mapping[str, Any]],
    values: Mapping[EntityKey, Mapping[str, Any]],
    alerts: Iterable[Mapping[str, Any]],
    *,
    clusters: Iterable[Mapping[str, Any]],
    machines: Iterable[Mapping[str, Any]],
    cluster_members: Mapping[int, Iterable[int]],
    hyperv_clusters: Mapping[str, int],
    hyperv_machines: Mapping[str, int],
) -> dict[str, Any]:
    """``{"clusters": {record id: health}, "virtual_machines": {record id:
    health}, "hosts": [health], "datastores": [health]}``.

    ``states``: the state rows of the tracked vSphere and Hyper-V entities;
    ``values``: their newest values by entity key; ``alerts``: their
    unresolved alerts; ``clusters`` / ``machines``: the records the caller
    may read (``id``, ``source_id``, ``source_uid``); ``cluster_members``:
    cluster record id -> the inventory hosts in it; ``hyperv_clusters`` /
    ``hyperv_machines``: Hyper-V identity -> record id.

    A health is ``entity`` (its ref), ``provider``, ``source`` (the
    source's name), ``kind``, ``name``, ``state``, ``raw_status``,
    ``state_since``, ``last_seen``, ``host_id`` (the inventory device a
    host is, else ``None``), ``cluster`` and ``host`` (the names the source
    gives), ``cluster_id`` (the cluster record of a host, else ``None``),
    ``sampled_at`` (when its load was read, ``""`` for never), ``load``,
    ``alerts`` and ``alert_severity``. A cluster record that stands for one
    stand-alone host carries ``via_host``: that host's name."""
    rows = [dict(row) for row in states if _text(row.get("provider")) in PROVIDERS]
    keys = {id(row): entity_key(row) for row in rows}
    counts = alert_counts(alerts, [entity_ref(key) for key in keys.values()])

    def health(row: dict[str, Any]) -> dict[str, Any]:
        key = keys[id(row)]
        ref = entity_ref(key)
        kind = _kind(row)
        sample = values.get(key)
        # Silence changes availability without storing a second copy of the last sample.
        if key[0] == PROVIDER_HYPERV and kind == KIND_DATASTORE and _meta(row, "unread"):
            sample = None
        found = counts.get(ref, {})
        host_id = row.get("host_id")
        return {
            "entity": ref,
            "provider": key[0],
            "source": _text(row.get("org_name")),
            "kind": kind,
            "name": _text(row.get("name")) or key[3],
            "state": _text(row.get("state")) or "unknown",
            "raw_status": _text(row.get("raw_status")),
            "state_since": row.get("state_since") or None,
            "last_seen": row.get("last_seen") or None,
            "host_id": int(host_id) if host_id is not None else None,
            "cluster": _meta(row, "cluster"),
            "host": _meta(row, "host"),
            "cluster_id": None,
            "sampled_at": _text((sample or {}).get("sampled_at")),
            "load": _load(key[0], kind, sample),
            "alerts": int(found.get("count", 0)),
            "alert_severity": _text(found.get("severity")),
        }

    by_kind: dict[str, list[tuple[EntityKey, dict[str, Any]]]] = {}
    for row in rows:
        kind = _kind(row)
        # Missing rows remain in availability history, but are no longer reported.
        if kind in (KIND_HOST, KIND_DATASTORE) and row.get("missing"):
            continue
        by_kind.setdefault(kind, []).append((keys[id(row)], health(row)))

    # Which record a cluster entity is.
    vsphere_records = {
        (int(c["source_id"]), _text(c.get("source_uid"))): int(c["id"])
        for c in clusters
        if c.get("source_id") is not None and _text(c.get("source_uid"))
    }
    readable_clusters = {int(c["id"]) for c in clusters}
    hosts = by_kind.get(KIND_HOST, [])
    cluster_health: dict[int, dict[str, Any]] = {}
    record_of_name: dict[tuple[str, int, str], int] = {}
    for key, item in by_kind.get(KIND_CLUSTER, []):
        record = vsphere_records.get((key[1], key[3])) if key[0] == PROVIDER_VSPHERE else hyperv_clusters.get(key[3])
        if record is None or record not in readable_clusters:
            continue
        members = [h for host_key, h in hosts if host_key[:2] == key[:2] and h["cluster"] == item["name"]]
        item["load"] = _mean_load(members)
        item["sampled_at"] = max((m["sampled_at"] for m in members), default="")
        cluster_health[record] = item
        record_of_name[(key[0], key[1], item["name"])] = record

    # A discovered cluster record without a cluster entity is a stand-alone
    # host's: it takes the health of the one tracked host in it.
    hosts_by_device: dict[int, list[dict[str, Any]]] = {}
    for _key, item in hosts:
        if item["host_id"] is not None:
            hosts_by_device.setdefault(item["host_id"], []).append(item)
    discovered = set(vsphere_records.values()) | {int(v) for v in hyperv_clusters.values()}
    for record in sorted((discovered & readable_clusters) - set(cluster_health)):
        members = [h for device in cluster_members.get(record, ()) for h in hosts_by_device.get(int(device), [])]
        if len(members) == 1:
            cluster_health[record] = {**members[0], "kind": KIND_CLUSTER, "via_host": members[0]["name"]}

    for key, item in hosts:
        item["cluster_id"] = record_of_name.get((key[0], key[1], item["cluster"]))
        if item["cluster_id"] is None and item["host_id"] is not None:
            alone = [
                r for r, found in cluster_health.items() if found.get("via_host") and found["entity"] == item["entity"]
            ]
            item["cluster_id"] = alone[0] if alone else None

    vsphere_machines = {
        (int(m["source_id"]), _text(m.get("source_uid"))): int(m["id"])
        for m in machines
        if m.get("source_id") is not None and _text(m.get("source_uid"))
    }
    readable_machines = {int(m["id"]) for m in machines}
    machine_health: dict[int, dict[str, Any]] = {}
    for key, item in by_kind.get(KIND_VM, []):
        uid = key[3].removeprefix(_VM_PREFIX)
        record = vsphere_machines.get((key[1], uid)) if key[0] == PROVIDER_VSPHERE else hyperv_machines.get(uid)
        if record is not None and record in readable_machines:
            machine_health[record] = item

    def ordered(items: list[tuple[EntityKey, dict[str, Any]]]) -> list[dict[str, Any]]:
        return sorted((item for _key, item in items), key=lambda h: (h["name"].lower(), h["entity"]))

    return {
        "clusters": {str(record): item for record, item in sorted(cluster_health.items())},
        "virtual_machines": {str(record): item for record, item in sorted(machine_health.items())},
        "hosts": ordered(hosts),
        "datastores": ordered(by_kind.get(KIND_DATASTORE, [])),
    }
