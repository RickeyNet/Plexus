"""Availability of what the Windows agents of Hyper-V servers report: the
servers, their failover clusters, datastores and virtual machines.

Pure mapping, no storage. Every server reports only itself, so the picture
is put together first: ``build_inventory`` takes the stored report of every
server (``routes.db.hyperv.domain_reports``) and every bound machine
(``held_machines``) and gives one inventory of the whole installation.
``entity_records`` then returns one record per tracked entity with its
state (``up`` / ``degraded`` / ``down`` / ``unknown``) and the words that
explain it. ``netcontrol.integrations.availability.extract_entity_states``
turns the records into the entities the shared tracker follows: state
changes, outage history, uptime, SLA targets and alerts use the same
tracker as a vSphere source, with Hyper-V's own state rules.

``down`` is an outage: it counts against uptime and raises an alert.
``unknown`` is time nothing is known about: it counts neither for nor
against uptime, raises no alert and closes none. So:

- **Off is an outage.** Hyper-V does not say why a machine is off. A
  saved machine, a paused machine without failed health and a server
  paused in its failover cluster are ``unknown``.
- **Silence is not an outage.** A server whose report is older than
  ``VIRTUALIZATION_STALE_SECONDS`` is ``unknown``, and so is every machine
  it holds: an agent that stopped says nothing about Hyper-V. The server is
  ``down`` only when another node of its failover cluster, in a current
  report, says that node is down while no node says it is up.
- **A missing machine is not off.** If the provider read fails or the
  server does not list a machine exactly once, its state is ``unknown``.
  Without a health reading the reported power state still applies.

A running or paused machine is also ``down`` when Hyper-V reports failed health.
``degraded`` is a running machine with degraded health, a reporting server
its cluster has down or with a virtual switch that is not healthy, and a
cluster with a node down; it counts as available. A cluster is ``down``
only when no node is up and at least one is down. A machine that is being
moved keeps the state of the server that holds it.

A machine is one entity by its Hyper-V identity, so it keeps its history
when it moves between servers. A server on its own has no cluster entity
(as a standalone vSphere host has none). Virtual switches are not tracked
apart from their server.
"""

from __future__ import annotations

import hashlib
from typing import Any

from netcontrol.integrations.hyperv import records

PROVIDER = "hyperv"
# The one source every Hyper-V server reports into (``org_ref``): a machine
# can move between any two servers, so they are tracked as one installation.
DOMAIN = 1
SOURCE_NAME = "Microsoft Hyper-V"
INVENTORY_KEY = "inventory"

# ``meta["kind"]`` of each tracked entity.
KIND_HOST = "host"
KIND_VM = "virtual_machine"
KIND_CLUSTER = "cluster"
KIND_DATASTORE = "datastore"

_CLUSTER_PREFIX = "cluster:"
_RELEASE_LABEL = "Windows Server"


def host_entity_id(host_id: int) -> str:
    return f"host:{int(host_id)}"


def vm_entity_id(uid: str) -> str:
    return f"vm:{uid}"


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _hyperv(row: dict[str, Any]) -> dict[str, Any]:
    return _dict(_dict(row.get("report")).get("hyperv"))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value >= 0 else None


def _fresh(age: Any, stale_seconds: int) -> bool:
    """Whether something that came ``age`` seconds ago is current. An age
    that is not known is not current."""
    seconds = _number(age)
    return seconds is not None and seconds <= stale_seconds


def _os(row: dict[str, Any]) -> dict[str, str]:
    """The Windows release and version of a server from its agent's
    reports: the posture report names the version with its update revision
    (``10.0.20348.2227``), the health report without it."""
    health, posture = _dict(row.get("health")), _dict(row.get("posture"))
    base = _text(health.get("kernel"))
    patched = _text(posture.get("kernel"))
    # A posture report from before an upgrade names another build: the health report is newer.
    version = patched if patched and (not base or patched == base or patched.startswith(base + ".")) else base
    release = _text(health.get("release")) or _text(posture.get("release"))
    return {
        "release": "" if release == "unknown" else release,
        "version": "" if version == "unknown" else version,
    }


_VOLUME_STATES = {
    "online": ("up", "online"),
    "redirected": ("degraded", "redirected access"),
    "degraded": ("degraded", "degraded"),
    "no_access": ("down", "no access"),
    "failed": ("down", "failed"),
    "maintenance": ("unknown", "in maintenance"),
}


def _datastores(
    reports: list[dict[str, Any]],
    hosts: dict[int, dict[str, Any]],
    clusters: list[dict[str, Any]],
    previous: list[dict[str, Any]],
    stale_seconds: int,
) -> list[dict[str, Any]]:
    """Compare receipt times, never tracker write times. A node's latest
    report can replace its storage section with silence or a failed read.
    Neither lets a peer's earlier report undo a newer decision."""
    found: dict[str, dict[str, Any]] = {}
    complete: dict[str, float] = {}
    for old in previous:
        meta = _dict(old.get("meta"))
        uid = _text(old.get("entity_id"))
        if meta.get("kind") == KIND_CLUSTER and meta.get("storage_complete_epoch"):
            complete[uid] = float(meta["storage_complete_epoch"])
        if meta.get("kind") != KIND_DATASTORE or old.get("missing"):
            continue
        # Retain the state, not a new sample. Health reads the existing
        # measurement from history until the original observation expires.
        found[uid] = {
            "uid": uid,
            "owner": meta["owner"],
            "name": old["name"],
            "reporter_id": None,
            "observed_epoch": float(meta.get("observed_epoch") or 0),
            "state": (old["state"], old["raw_status"]),
            "unread": bool(meta.get("unread")),
        }

    owners: set[str] = set()
    attempted: dict[str, tuple[float, int]] = {}
    now = 0.0
    for row in reports:
        host_id = int(row["host_id"])
        host = hosts.get(host_id)
        owner = _text(row.get("cluster_uid"))
        if not host or not owner or row.get("cluster_id") is None:
            continue
        owners.add(owner)
        stamp = float(row["received_epoch"])
        # Receipt plus age is the database clock at the inventory read,
        # including when a newer agent report says nothing about storage.
        now = max(now, stamp + float(row.get("age_seconds") or 0))
        hyperv = host["hyperv"]
        storage = _dict(hyperv.get("storage"))
        if not storage:
            continue  # omission has no observation time of its own
        claim = records.claimed_cluster(host_id, hyperv)
        if not claim or claim[0] != owner:
            storage = {"status": "failed"}
        if host["fresh"] and (owner not in attempted or stamp > attempted[owner][0]):
            attempted[owner] = (stamp, host_id)
        if storage.get("status") == "ok" and host["fresh"]:
            complete[owner] = max(complete.get(owner, 0), stamp)
        if storage.get("status") not in ("ok", "partial"):
            continue
        for volume in _rows(storage, "rows"):
            identity = _text(volume.get("id")).casefold().rstrip("\\")
            if not identity:
                continue
            # Bound the key and keep Windows device paths out of alert keys and URLs.
            uid = "datastore:" + hashlib.sha256(f"{owner}\0{identity}".encode()).hexdigest()
            if uid in found and found[uid]["observed_epoch"] > stamp:
                continue
            reading = volume if host["fresh"] else {}
            state = _VOLUME_STATES.get(_text(reading.get("state")), ("unknown", "volume state not read"))
            found[uid] = {
                "uid": uid,
                "owner": owner,
                "name": f"{host['cluster'] or host['name']} · {_text(volume.get('name')) or identity}",
                "reporter_id": host_id,
                "observed_epoch": stamp,
                "state": state if host["fresh"] else ("unknown", "no recent report"),
                "unread": not host["fresh"],
                "capacity_bytes": reading.get("capacity_bytes"),
                "free_bytes": reading.get("free_bytes"),
            }
    # Remember a complete list even after it removed the last volume. An
    # older node must not bring it back if the next list cannot be read.
    for cluster in clusters:
        if cluster["uid"] in complete:
            cluster["storage_complete_epoch"] = complete[cluster["uid"]]
    result = []
    for uid in sorted(found):
        item = found[uid]
        owner, observed = item["owner"], item["observed_epoch"]
        if owner not in owners or complete.get(owner, 0) > observed:
            continue
        attempt = attempted.get(owner)
        if attempt and attempt[0] > observed:
            # A newer incomplete list didn't read this volume. Record a
            # gap once for its witness, and keep any open breach.
            item["observed_epoch"], item["reporter_id"] = attempt
            item.update(state=("unknown", "volumes not read"), unread=True, capacity_bytes=None, free_bytes=None)
        elif attempt and attempt[0] == observed and item["unread"] and item["reporter_id"] is None:
            # A state-only pass may have recorded the failure before the
            # sync claimed this report. Only its claimant stores the gap.
            item["reporter_id"] = attempt[1]
        elif now - observed > stale_seconds:
            item.update(state=("unknown", "no recent report"), unread=True, capacity_bytes=None, free_bytes=None)
        result.append(item)
    return result


def build_inventory(
    reports: list[dict[str, Any]],
    machines: list[dict[str, Any]],
    *,
    stale_seconds: int,
    health_stale_seconds: int,
    misses_limit: int,
    previous_services: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One inventory of every Hyper-V server that reports.

    ``reports``: the rows of ``routes.db.hyperv.domain_reports``;
    ``machines``: those of ``held_machines``. Returns ``hosts`` (every
    server whose report says it has the role, or whose role could not be
    read after the sync placed it), ``clusters`` (the failover clusters the
    sync placed servers in) and ``virtual_machines`` (every bound machine a
    reporting server holds that the sync has not counted gone), and
    ``datastores`` (cluster or standalone volumes, with known identities
    from ``previous_services`` when enumeration fails).

    A report older than ``stale_seconds`` is kept and marked not ``fresh``:
    what it says is no longer evidence. A server without the role, a server
    whose agent is no longer enrolled (it has no stored report) and a
    machine missed ``misses_limit`` times are left out, so the tracker
    stops following them.
    """
    hosts: dict[int, dict[str, Any]] = {}
    members: dict[str, list[dict[str, Any]]] = {}
    holders = {int(bound["holder_id"]) for bound in machines if bound.get("holder_id") is not None}
    for row in reports:
        hyperv = _hyperv(row)
        role = _text(hyperv.get("status"))
        host_id = int(row["host_id"])
        placed = row.get("cluster_id") is not None and bool(_text(row.get("cluster_uid")))
        if role != "ok" and not (role == "failed" and (placed or host_id in holders)):
            continue  # no role, or one that was never read: nothing to follow
        fresh = _fresh(row.get("age_seconds"), stale_seconds)
        rows, complete = records.machine_rows(hyperv) if role == "ok" else (None, False)
        uid = _text(row.get("cluster_uid")) if placed else ""
        clustered = uid.startswith(_CLUSTER_PREFIX)
        health = _dict(row.get("health"))
        health_fresh = _fresh(row.get("health_age_seconds"), health_stale_seconds)
        switches = (hyperv.get("switches") or {}) if role == "ok" else {}
        host: dict[str, Any] = {
            "host_id": host_id,
            "name": _text(row.get("hostname")) or _text(row.get("ip_address")) or f"host {host_id}",
            "inventory": {"id": host_id, "hostname": row.get("hostname"), "ip_address": row.get("ip_address")},
            "fresh": fresh,
            "role": role,
            "machines": rows,
            "machines_complete": complete,
            "duplicates": sorted(records.duplicate_uids(rows or [])),
            "switches": [s for s in switches.get("rows") or [] if isinstance(s, dict)]
            if switches.get("status") == "ok"
            else None,
            "cluster_uid": uid if clustered else "",
            "cluster": _text(row.get("cluster_name")) if clustered else "",
            "hyperv": hyperv,
            "os": _os(row),
            "cpu_percent": _number(health.get("cpu_percent")) if health_fresh else None,
            "memory_percent": _number(health.get("memory_percent")) if health_fresh else None,
            # What the nodes of its cluster say of it, itself included.
            "node_states": [],
        }
        hosts[host_id] = host
        if clustered:
            members.setdefault(uid, []).append(host)

    clusters: list[dict[str, Any]] = []
    for uid in sorted(members):
        # Only a current report of a server that read its cluster is evidence.
        witnesses = [
            h
            for h in members[uid]
            if h["fresh"] and h["role"] == "ok" and (h["hyperv"].get("cluster") or {}).get("status") == "ok"
        ]
        nodes: dict[str, dict[str, Any]] = {}
        for witness in witnesses:
            for node in (witness["hyperv"].get("cluster") or {}).get("nodes") or []:
                name = _text(node.get("name")) if isinstance(node, dict) else ""
                if not name:
                    continue
                entry = nodes.setdefault(name.lower(), {"name": name, "states": []})
                entry["states"].append(_text(node.get("state")) or "unknown")
            for host in members[uid]:
                state = records.node_state(witness["hyperv"], host["inventory"])
                if state is not None:
                    host["node_states"].append(state)
        clusters.append(
            {
                "uid": uid,
                "name": next((h["cluster"] for h in members[uid] if h["cluster"]), "") or uid[len(_CLUSTER_PREFIX) :],
                "hosts": sorted(h["host_id"] for h in members[uid]),
                "witnesses": len(witnesses),
                "nodes": [nodes[key] for key in sorted(nodes)],
            }
        )

    virtual_machines: list[dict[str, Any]] = []
    for bound in machines:
        uid = _text(bound.get("vm_uid")).lower()
        holder = hosts.get(int(bound["holder_id"])) if bound.get("holder_id") is not None else None
        if not uid or holder is None or int(bound.get("misses") or 0) >= misses_limit:
            continue
        listed = [row for row in holder["machines"] or [] if records.vm_uid(row) == uid]
        virtual_machines.append(
            {
                "uid": uid,
                "name": _text(bound.get("name")) or uid,
                "holder_id": holder["host_id"],
                "host": holder["name"],
                "cluster": holder["cluster"],
                # What its server says of it; None: the server does not list it (or lists it twice).
                "reported": listed[0] if len(listed) == 1 else None,
            }
        )
    datastores = _datastores(reports, hosts, clusters, previous_services or [], stale_seconds)
    for host in hosts.values():
        del host["hyperv"], host["inventory"]
    return {
        "hosts": [hosts[key] for key in sorted(hosts)],
        "clusters": clusters,
        "virtual_machines": virtual_machines,
        "datastores": datastores,
    }


def _node_verdict(states: list[str]) -> str:
    """What several current reports say of one node together: the state
    they agree on, or ``unknown`` when one says up and another down."""
    seen = set(states)
    if "up" in seen and "down" in seen:
        return "unknown"
    for state in ("down", "paused", "joining", "up"):
        if state in seen:
            return state
    return "unknown"


def host_state(host: dict[str, Any]) -> tuple[str, str]:
    """``(state, raw_status)`` of one server of the inventory."""
    cluster_says = _node_verdict(host.get("node_states") or []) if host.get("node_states") else ""
    if not host.get("fresh"):
        if cluster_says == "down":
            return "down", "its cluster reports the node down"
        return "unknown", "no recent report"
    if host.get("role") != "ok":
        return "unknown", "hyper-v could not be read"
    if cluster_says == "paused":
        return "unknown", "paused in its cluster"
    if cluster_says == "down":
        return "degraded", "reporting, down in its cluster"
    switches = host.get("switches")
    for health, words in (("failed", "failed"), ("degraded", "degraded")):
        bad = sorted(_text(s.get("name")) or _text(s.get("id")) for s in switches or [] if s.get("health") == health)
        if bad:
            return "degraded", f"virtual switch {bad[0]} {words}"
    return "up", "reporting"


def vm_state(vm: dict[str, Any], holder: dict[str, Any] | None) -> tuple[str, str]:
    """``(state, raw_status)`` of one machine, by the server that holds it."""
    if holder is None or not holder.get("fresh"):
        return "unknown", "its server has not reported"
    if holder.get("role") != "ok" or holder.get("machines") is None:
        return "unknown", "machines not read"
    reported = vm.get("reported")
    if not isinstance(reported, dict):
        return "unknown", "not listed by its server"
    state, health = _text(reported.get("state")), _text(reported.get("health"))
    if state == "running":
        if health == "failed":
            return "down", "running, failed health"
        if health == "degraded":
            return "degraded", "running, degraded health"
        return "up", "running"
    if state == "paused":
        # Hyper-V pauses a machine itself when it cannot go on (its storage is full or gone).
        return ("down", "paused, failed health") if health == "failed" else ("unknown", "paused")
    if state == "off":
        return "down", "off"
    if state == "saved":
        return "unknown", "saved"
    return "unknown", "changing state"


def cluster_state(cluster: dict[str, Any]) -> tuple[str, str]:
    """``(state, raw_status)`` of one failover cluster."""
    nodes = [_node_verdict(node.get("states") or []) for node in cluster.get("nodes") or []]
    if not cluster.get("witnesses") or not nodes:
        return "unknown", "no recent report from a node"
    up, down = nodes.count("up"), nodes.count("down")
    if down and not up:
        return "down", "no node up"
    if down:
        return "degraded", f"{down} of {len(nodes)} nodes down"
    if not up:
        return "unknown", "no node up"
    return "up", f"{up} of {len(nodes)} nodes up"


def _rows(inventory: dict[str, Any], key: str) -> list[dict[str, Any]]:
    found = inventory.get(key)
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def host_model(host: dict[str, Any]) -> str:
    release = _text((host.get("os") or {}).get("release"))
    return f"{_RELEASE_LABEL} {release}" if release else "Hyper-V server"


def entity_records(inventory: object) -> list[dict[str, Any]]:
    """The tracked entities of one inventory, each ``entity_type``
    (``device`` for a server or a virtual machine, ``service`` for a
    failover cluster or datastore), ``entity_id`` (``host:<inventory host id>``,
    ``cluster:<name>``, ``vm:<Hyper-V identity>``), ``name``, ``state``,
    ``raw_status``, ``site`` (none: Hyper-V names no place), ``model``,
    ``host_id`` (the inventory host a server is) and ``meta``."""
    if not isinstance(inventory, dict):
        return []
    records_out: list[dict[str, Any]] = []

    def add(entity_type: str, entity_id: str, name: str, state: tuple[str, str], **more: Any) -> None:
        records_out.append(
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "name": name or entity_id,
                "state": state[0],
                "raw_status": state[1],
                "site": "",
                "model": _text(more.pop("model", "")),
                "host_id": more.pop("host_id", None),
                "meta": {key: value for key, value in more.items() if value},
            }
        )

    hosts = {int(h["host_id"]): h for h in _rows(inventory, "hosts") if h.get("host_id") is not None}
    for host_id in sorted(hosts):
        host = hosts[host_id]
        add(
            "device",
            host_entity_id(host_id),
            _text(host.get("name")),
            host_state(host),
            model=host_model(host),
            host_id=host_id,
            kind=KIND_HOST,
            cluster=_text(host.get("cluster")),
        )
    for cluster in _rows(inventory, "clusters"):
        uid = _text(cluster.get("uid"))
        if uid:
            add(
                "service",
                uid,
                _text(cluster.get("name")),
                cluster_state(cluster),
                model="Failover cluster",
                kind=KIND_CLUSTER,
                storage_complete_epoch=cluster.get("storage_complete_epoch"),
            )
    for volume in _rows(inventory, "datastores"):
        add(
            "service",
            volume["uid"],
            volume["name"],
            volume["state"],
            model="Cluster Shared Volume" if volume["owner"].startswith(_CLUSTER_PREFIX) else "Local volume",
            kind=KIND_DATASTORE,
            owner=volume["owner"],
            observed_epoch=volume["observed_epoch"],
            unread=volume["unread"],
        )
    for vm in _rows(inventory, "virtual_machines"):
        uid = _text(vm.get("uid"))
        if not uid:
            continue
        holder = hosts.get(int(vm["holder_id"])) if vm.get("holder_id") is not None else None
        add(
            "device",
            vm_entity_id(uid),
            _text(vm.get("name")),
            vm_state(vm, holder),
            kind=KIND_VM,
            host=_text(vm.get("host")),
            cluster=_text(vm.get("cluster")),
        )
    return records_out
