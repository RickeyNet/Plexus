"""The topology around one alert or incident: the API.

``GET /api/monitoring/alerts/{alert_id}/topology`` and
``GET /api/monitoring/incidents/{incident_id}/topology`` return the affected
devices, their neighbors up to ``MAX_HOPS`` hops, the links among them and
each device's present state and open alert counts, at most ``MAX_DEVICES``
devices, nearest first; and ``changes``: what changed on those devices in the
``CHANGE_HOURS`` before the first alert, newest first. Everything is read from what is stored; no device or
vendor API is contacted:

- devices and links: the topology map's graph (``topology.topology_graph``,
  so the caller sees what the map shows them) plus the manual "depends on"
  parents;
- state and alert counts: the map's status overlay
  (``topology_monitoring.monitoring_overlay``);
- affected: the hosts (or collected devices) the alerts are about, and what
  is down behind them now (``host_reachability``, the stored ``behind`` of
  collected entities);
- changes: config drift events (``config-drift``), deployments
  (``deployments``), upgrade events (``upgrades``) and topology link changes,
  each kind only for a caller who may read it.

Registered in ``app.py`` behind the ``monitoring`` and ``topology`` features,
with object scope: an alert or incident the caller cannot read is a 404, and
a device outside the caller's inventory groups is left out, is not counted
and is not walked through.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request

from netcontrol.integrations.entity_dependencies import entity_key, host_of_key
from netcontrol.integrations.traffic import parse_time
from netcontrol.object_scope import group_filter, readable_host_ids, request_scope, scoped
from netcontrol.routes import topology_monitoring
from netcontrol.routes.monitoring import _current_host_reachability, _require_alert_row
from netcontrol.routes.topology import link_scope, topology_graph

router = APIRouter()


async def _no_feature(request: Request, feature_key: str) -> bool:
    return False


_has_feature = _no_feature


def init_problem_map(has_feature) -> None:
    """``has_feature(request, key)``: whether the caller holds a feature."""
    global _has_feature
    _has_feature = has_feature


# How far before the first alert a change is listed, and the most listed.
CHANGE_HOURS = 24
MAX_CHANGES = 100

# The most devices one answer holds, and how far from an affected one it looks.
MAX_DEVICES = 150
MAX_HOPS = 2
# The most alerts of an incident that are read for its affected devices.
_INCIDENT_ALERTS = 2000
# The protocol of a link that is a manual "depends on" parent.
DEPENDENCY_PROTOCOL = "depends-on"

_LINK_STATE = {
    "down": False,
    "critical": False,
    "alerts_open": 0,
    "alerts_open_worst": None,
    "alerts_acked": 0,
    "alerts_acked_worst": None,
}

# (provider, org_ref, entity_type, entity_id)
EntityKey = tuple[str, int, str, str]


def nearest(
    subjects: Iterable[Any], affected: Iterable[Any], adjacency: dict[Any, set[Any]], label: dict[Any, str]
) -> list[tuple[Any, int]]:
    """``(node, hops from the closest affected node)`` of every node within
    ``MAX_HOPS`` of ``affected``, nearest first; among the affected ones the
    ``subjects`` (what the alert itself is about) come first, then by name."""
    subjects = set(subjects)
    distance = dict.fromkeys([*subjects, *affected], 0)
    frontier = list(distance)
    for hop in range(1, MAX_HOPS + 1):
        found = {n for node in frontier for n in adjacency.get(node, ()) if n not in distance}
        distance.update(dict.fromkeys(found, hop))
        frontier = list(found)
    order = sorted(distance, key=lambda n: (distance[n], n not in subjects, label.get(n, "").lower(), str(n)))
    return [(n, distance[n]) for n in order]


def _short_name(name: Any) -> str:
    return str(name or "").strip().lower().split(".")[0]


def _entity_of_ref(ref: str) -> EntityKey | None:
    """An entity alert's ``subject_ref``
    (``<provider>:<org_ref>:<entity_type>:<entity_id>``)."""
    parts = str(ref or "").split(":", 3)
    if len(parts) != 4 or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1]), parts[2], parts[3]


async def _alert_subjects(alert: dict) -> tuple[set[int], set[EntityKey]]:
    """The hosts and collected entities an alert is about."""
    if alert.get("host_id") is not None:
        return {int(alert["host_id"])}, set()
    ref = str(alert.get("subject_ref") or "")
    if alert.get("subject_kind") == "service" and ref.isdigit():
        service = await db.get_service(int(ref)) or {}
        members = (m.get("host_id") or m.get("probe_host_id") for m in service.get("members") or [])
        return {int(h) for h in members if h is not None}, set()
    if alert.get("subject_kind") == "entity" and (entity := _entity_of_ref(ref)):
        return set(), {entity}
    return set(), set()


async def _behind_now(hosts: set[int], entities: set[EntityKey]) -> tuple[set[int], set[EntityKey]]:
    """What is down behind these hosts and entities now, and for a host that
    is only unreachable, the root causes it is behind."""
    down, classes = await _current_host_reachability()
    found_hosts: set[int] = set()
    for host_id in hosts:
        cls = classes.get(host_id)
        if cls is None or not down[host_id]["reported"]:
            continue
        others = cls.unreachable if cls.root_cause else cls.behind
        found_hosts |= {int(h) for h in others if down[h]["reported"]}
    found_entities: set[EntityKey] = set()
    for row in await db.list_topology_entity_states(states=("down",)):
        behind = db.parse_behind(row.get("behind_json"))
        if not behind:
            continue
        source = (str(row["provider"]), int(row["org_ref"]))
        keys = set(behind.get("keys") or [])
        behind_hosts = {int(h) for h in behind.get("hosts") or []}
        behind_hosts |= {h for h in map(host_of_key, keys) if h is not None}
        if not (
            behind_hosts & hosts
            or any((p, o) == source and entity_key(kind, ident) in keys for p, o, kind, ident in entities)
        ):
            continue
        if row.get("host_id") is not None:
            found_hosts.add(int(row["host_id"]))
        else:
            found_entities.add((*source, str(row["entity_type"]), str(row["entity_id"])))
    return found_hosts, found_entities


async def _entity_devices(entities: set[EntityKey]) -> tuple[set[int], dict[tuple[str, int, str], dict]]:
    """The devices these entities are: the inventory hosts they are matched
    to, else their state rows by ``(provider, org_ref, entity_id)``. An
    uplink, tunnel or other edge stands for the devices at its ends."""
    hosts: set[int] = set()
    devices: dict[tuple[str, int, str], dict] = {}
    if not entities:
        return hosts, devices
    rows = {
        (str(r["provider"]), int(r["org_ref"]), str(r["entity_type"]), str(r["entity_id"])): r
        for r in await db.list_topology_entity_states()
    }
    for key in entities:
        row = rows.get(key)
        if row is None:
            continue
        found = [row]
        if key[2] != "device":
            meta = row.get("meta") or {}
            ends = (rows.get((key[0], key[1], "device", str(meta.get(end) or ""))) for end in ("a", "b"))
            found = [r for r in ends if r is not None]
        for device in found:
            if device.get("host_id") is not None:
                hosts.add(int(device["host_id"]))
            elif device.get("entity_type") == "device":
                devices[(key[0], key[1], str(device["entity_id"]))] = device
    return hosts, devices


async def _changes_before(request: Request, names: dict[int, str], first: datetime) -> list[dict[str, Any]]:
    """What changed on the hosts of ``names`` (id to name) from
    ``CHANGE_HOURS`` before ``first`` up to it, newest first, of the kinds
    the caller may read."""
    since = first - timedelta(hours=CHANGE_HOURS)
    ids = set(names)
    groups = await group_filter(request)
    changes: list[dict[str, Any]] = []

    def add(kind: str, ref: Any, at: Any, title: str, hosts: Iterable[int], status: str = "") -> None:
        if (moment := parse_time(at)) is None:
            return
        devices = sorted((str(names[h]) for h in hosts), key=str.lower)
        changes.append(
            {"kind": kind, "id": ref, "at": moment.isoformat(), "title": title, "devices": devices, "status": status}
        )

    links = await link_scope(await request_scope(request))
    for row in await db.get_topology_changes_for_hosts(ids, since, first):
        if links is not None and not links.visible(row):
            continue
        source = int(row["source_host_id"])
        ports = " ".join(p for p in (row.get("source_interface"), "to", row.get("target_device_name")) if p)
        verb = str(row.get("change_type") or "changed").replace("_", " ")
        add("topology", row["id"], row["detected_at"], f"Link {verb}: {ports}", [source])
    if await _has_feature(request, "config-drift"):
        for row in await db.get_config_change_marks(ids, since, first):
            lines = f"+{row['diff_lines_added']} / -{row['diff_lines_removed']} lines"
            add(
                "config",
                row["id"],
                row["detected_at"],
                f"Configuration changed ({lines})",
                [row["host_id"]],
                row["status"],
            )
    if await _has_feature(request, "deployments"):
        for row in await db.get_deployment_marks(ids, since, first, group_ids=groups.get("group_ids")):
            title = f"Deployment: {row['name']}"
            add("deployment", row["id"], row["started_at"], title, row["host_ids"], row["status"])
    if await _has_feature(request, "upgrades"):
        # A scoped caller: only the campaigns it may open.
        campaigns = None
        if "group_ids" in groups:
            campaigns = [c["id"] for c in await db.get_all_upgrade_campaigns(**groups)]
        work: dict[int, list[dict]] = {}  # newest first, so the first row dates the campaign
        for row in await db.get_upgrade_activity(ids, since, first, campaign_ids=campaigns):
            work.setdefault(row["campaign_id"], []).append(row)
        for campaign_id, rows in work.items():
            hosts = [r["host_id"] for r in rows]
            add("upgrade", campaign_id, rows[0]["at"], f"Upgrade: {rows[0]['name']}", hosts)
    changes.sort(key=lambda c: datetime.fromisoformat(c["at"]), reverse=True)
    return changes


async def problem_topology(
    request: Request, subjects: set[int], entities: set[EntityKey], first_alert_at: Any
) -> dict[str, Any]:
    """The devices within ``MAX_HOPS`` of what is affected and the links
    among them, as the caller may see them. ``subjects`` / ``entities``: the
    hosts and collected entities the alerts are about."""
    scope = await request_scope(request)
    readable = await readable_host_ids(request)
    behind_hosts, behind_entities = await _behind_now(subjects, entities)
    subject_hosts, subject_devices = await _entity_devices(entities)
    subject_hosts |= subjects
    other_hosts, other_devices = await _entity_devices(behind_entities)
    other_hosts |= behind_hosts
    if readable is not None:
        # Collected entities with no inventory host are for unrestricted callers.
        subject_hosts &= readable
        other_hosts &= readable
        subject_devices, other_devices = {}, {}

    graph = await topology_graph(None, scope)
    nodes: dict[Any, dict] = {n["id"]: n for n in graph["nodes"]}  # cached: never changed
    parents = {
        child: {p for p in found if readable is None or p in readable}
        for child, found in (await db.get_effective_host_parents()).items()
        if readable is None or child in readable
    }

    # The graph node of each inventory host: the map draws hosts of one name
    # as one node, and leaves out a host that has no discovered link.
    node_of: dict[int, Any] = {i: i for i in nodes if isinstance(i, int)}
    by_name = {_short_name(n.get("label")): i for i, n in nodes.items() if isinstance(i, int)}
    wanted = subject_hosts | other_hosts
    wanted |= {h for child, found in parents.items() if found for h in (child, *found)}
    missing = sorted(wanted - node_of.keys())
    rows = {int(h["id"]): h for h in await db.get_hosts_by_ids(missing)} if missing else {}
    renamed: dict[Any, Any] = {}
    affected_hosts = subject_hosts | other_hosts
    # Affected hosts first: a node takes the identity of the affected one.
    for host_id in sorted(rows, key=lambda h: (h not in subject_hosts, h not in other_hosts, h)):
        row = rows[host_id]
        twin = by_name.get(_short_name(row.get("hostname")))
        if twin is not None and host_id not in affected_hosts:
            node_of[host_id] = node_of[twin]
            continue
        node = {
            "id": host_id,
            "label": row.get("hostname"),
            "ip": row.get("ip_address"),
            "device_category": row.get("device_category", ""),
            "in_inventory": True,
        }
        if twin is not None and node_of[twin] == twin and twin not in affected_hosts:
            del nodes[twin]
            renamed[twin] = host_id
            node_of[twin] = host_id
        nodes[host_id] = node
        node_of[host_id] = host_id
        by_name.setdefault(_short_name(row.get("hostname")), host_id)

    # The graph node of each collected device.
    vendor_node: dict[tuple[str, int, str], Any] = {}
    for node_id, node in nodes.items():
        for ref in (node.get("meraki"), *(node.get("also_refs") or [])):
            if not ref:
                continue
            for ident in (ref.get("serial"), ref.get("node_id")):
                if ident:
                    vendor_node.setdefault((str(ref.get("provider")), int(ref["org_ref"]), str(ident)), node_id)

    def node_for_device(key: tuple[str, int, str], row: dict) -> Any:
        if key in vendor_node:
            return vendor_node[key]
        node_id = f"entity:{key[0]}:{key[1]}:{key[2]}"
        nodes[node_id] = {"id": node_id, "label": row.get("name") or key[2], "ip": "", "in_inventory": False}
        vendor_node[key] = node_id
        return node_id

    subject_ids = {node_of[h] for h in subject_hosts if h in node_of}
    affected = {node_of[h] for h in other_hosts if h in node_of}
    stored_state: dict[Any, str] = {}  # of the affected collected devices
    for devices, ids in ((subject_devices, subject_ids), (other_devices, affected)):
        for key, row in devices.items():
            node_id = node_for_device(key, row)
            ids.add(node_id)
            stored_state[node_id] = str(row.get("state") or "")
    affected |= subject_ids

    # Phones and stations are left out, as on the map.
    hidden = {i for i, n in nodes.items() if n.get("end_device")} - affected
    edges: list[dict] = []
    for edge in graph["edges"]:
        a = renamed.get(edge["from"], edge["from"])
        b = renamed.get(edge["to"], edge["to"])
        if a in nodes and b in nodes:
            edges.append({**edge, "from": a, "to": b})
    for child, found in sorted(parents.items()):
        for parent in sorted(found):
            a, b = node_of.get(child), node_of.get(parent)
            if a is not None and b is not None and a != b:
                edges.append({"from": a, "to": b, "protocol": DEPENDENCY_PROTOCOL})
    edges = [e for e in edges if e["from"] not in hidden and e["to"] not in hidden]
    adjacency: dict[Any, set[Any]] = {}
    for edge in edges:
        adjacency.setdefault(edge["from"], set()).add(edge["to"])
        adjacency.setdefault(edge["to"], set()).add(edge["from"])

    labels = {i: str(n.get("label") or "") for i, n in nodes.items()}
    reached = nearest(subject_ids, affected, adjacency, labels)
    kept = dict(reached[:MAX_DEVICES])

    links = await link_scope(scope)
    overlay = await topology_monitoring.monitoring_overlay(
        readable=readable,
        group_scope=await group_filter(request),
        link_visible=links.visible if links is not None else None,
    )
    entity_states = {(e["provider"], e["org_ref"], e["entity_id"]): e for e in overlay["entities"]}
    node_entity = {vendor_node[k]: e for k, e in entity_states.items() if k in vendor_node}
    link_states = {row["link_id"]: row for row in overlay["links"]}

    def described(node_id: Any, hops: int) -> dict[str, Any]:
        node = nodes[node_id]
        host_id = node_id if isinstance(node_id, int) else None
        monitoring = topology_monitoring.empty_host_monitoring()
        entity = node_entity.get(node_id)
        if host_id is not None:
            monitoring.update(overlay["hosts"].get(host_id) or {})
            state = monitoring["reachability"]
            if entity and state == "up":
                state = entity["state"]
        else:
            # A collected device's stored state; a neighbor nothing monitors.
            state = entity["state"] if entity else stored_state.get(node_id) or node.get("status") or "unknown"
            if entity:
                monitoring["alerts_open"] = entity["alerts_open"]
        del monitoring["reachability"]
        return {
            "id": node_id,
            "host_id": host_id,
            "label": labels[node_id],
            "ip": node.get("ip") or "",
            "device_category": node.get("device_category") or "",
            "in_inventory": bool(node.get("in_inventory")),
            "distance": hops,
            "affected": node_id in affected,
            "subject": node_id in subject_ids,
            "state": state,
            **monitoring,
        }

    out_links = []
    for edge in edges:
        if edge["from"] not in kept or edge["to"] not in kept:
            continue
        link_state = link_states.get(edge.get("id")) or {}
        out_links.append(
            {
                "from": edge["from"],
                "to": edge["to"],
                "protocol": edge.get("protocol") or "",
                "source_interface": edge.get("source_interface") or "",
                "target_interface": edge.get("target_interface") or "",
                "status": edge.get("status") or "",
                **{key: link_state.get(key, default) for key, default in _LINK_STATE.items()},
            }
        )
    # A node can stand for several inventory records of one device name.
    shown = {h: str(labels[n]) for h, n in node_of.items() if n in kept and (readable is None or h in readable)}
    first = parse_time(first_alert_at)
    changes = await _changes_before(request, shown, first) if first is not None and shown else []

    return {
        "nodes": [described(node_id, hops) for node_id, hops in kept.items()],
        "links": out_links,
        "total": len(reached),
        "limit": MAX_DEVICES,
        "truncated": len(reached) > len(kept),
        "omitted": len(reached) - len(kept),
        "changes": changes[:MAX_CHANGES],
        "changes_total": len(changes),
        "changes_hours": CHANGE_HOURS,
    }


@router.get("/api/monitoring/alerts/{alert_id}/topology")
@scoped("alert")
async def alert_topology(alert_id: int, request: Request):
    """The topology around one alert: ``{"nodes", "links", "total", "limit",
    "truncated", "omitted", "changes", "changes_total", "changes_hours"}``. An alert the caller cannot read is a 404, as
    an unknown one."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await _require_alert_row(request, alert)
    subjects, entities = await _alert_subjects(alert)
    return await problem_topology(request, subjects, entities, alert.get("created_at"))


@router.get("/api/monitoring/incidents/{incident_id}/topology")
@scoped("incident")
async def incident_topology(incident_id: int, request: Request):
    """The topology around one incident, as for an alert: around the devices
    of the incident's alerts the caller may read, and its root cause."""
    groups: dict[str, Any] = dict(await group_filter(request))
    incident = await db.get_incident(incident_id, **groups)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    alerts = await db.get_monitoring_alerts(limit=_INCIDENT_ALERTS, incident_id=incident_id, **groups)
    hosts = {int(a["host_id"]) for a in alerts if a.get("host_id") is not None}
    if incident.get("root_host_id") is not None:
        hosts.add(int(incident["root_host_id"]))
    # The first alert the caller may read; the incident itself when it has none.
    times = [t for a in alerts if (t := parse_time(a.get("created_at"))) is not None]
    first = min(times).isoformat() if times else incident.get("created_at")
    return await problem_topology(request, hosts, set(), first)
