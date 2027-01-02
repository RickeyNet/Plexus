"""A path trace as of a past date (``docs/path-trace.md``, "A trace as of a
past date").

``past_tracer`` builds the ``Tracer`` of today's map with what Plexus kept
from then: for an inventory host the route table and the configuration backup
in force at that time, for an API source its newest collection by then. What
was not kept is never filled in with today's data: such a device has no route
table, no access lists or no forwarding data, so the trace says *Check
incomplete* there, and ``PastMap.describe`` names it.

Not kept at all, and so never read: the state of links (only a kept
collection has it) and of interfaces, OPNsense alias tables, what cloud
discovery found, MAC and client tables. The devices and the links between them
are those on the map today.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.meraki.subnets import subnet_index
from netcontrol.integrations.pathtrace.engine import Tracer, graph_refs
from netcontrol.object_scope import ObjectScope
from netcontrol.routes.path_details import trace_hops
from netcontrol.trace_compare import LINK_STATE_NOT_KEPT

__all__ = ["PastMap", "parse_as_of", "past_tracer"]

# (host id, capture id, backup id, group, group name) -> its forwarding block
# and subnets: both rows never change once stored.
_FORWARDING: BoundedDict = BoundedDict(5000)
# snapshot id -> the parsed snapshot: several megabytes each, so only a few.
_SNAPSHOTS: BoundedDict = BoundedDict(8)


def parse_as_of(text: str | None) -> datetime | None:
    """``text`` (ISO 8601; no zone: UTC) as a UTC time, ``None`` when empty.
    ``ValueError`` when it is no time or not in the past."""
    if not str(text or "").strip():
        return None
    try:
        moment = datetime.fromisoformat(str(text).strip())
        moment = moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)
    except ValueError, OverflowError:
        raise ValueError("as_of must be a date and time (ISO 8601)") from None
    if moment >= datetime.now(UTC):
        raise ValueError("as_of must be in the past")
    return moment


def forget_clouds(lookup: dict[str, Any]) -> None:
    """Drop what a trace that read no cloud collection cannot say of a looked-up
    name: that nothing owns its address, and who sets its DNS record."""
    if lookup.get("address"):
        lookup["note"] = ""
    lookup["dns"] = None


@dataclass
class PastMap:
    """What ``past_tracer`` read, and what it found was not kept."""

    as_of: datetime
    make_tracer: Callable[[], Tracer]
    no_routes: set[int] = field(default_factory=set)
    no_backup: set[int] = field(default_factory=set)

    def describe(self, result: dict[str, Any]) -> dict[str, Any]:
        """``result`` with ``as_of`` and the notes of what it rests on: the
        hosts it passes with no data from then, and what is today's."""
        result["as_of"] = self.as_of.strftime("%Y-%m-%dT%H:%M:%SZ")
        passed = {h["node"]: h["label"] for hops in trace_hops(result) for h in hops}
        notes = []
        for lacking, what in ((self.no_routes, "route table"), (self.no_backup, "configuration backup")):
            names = sorted({str(label) for node, label in passed.items() if node in lacking})
            if names:
                notes.append(f"No {what} from that time is kept for {', '.join(names)}.")
        notes.append(
            "The devices and the links between them are those on the map today; "
            "routes and rules are those Plexus kept from that time."
        )
        result["notes"] = [*(result.get("notes") or []), *notes]
        if result.get("lookup"):
            forget_clouds(result["lookup"])
        return result


async def _snapshot(snapshot_id: int) -> dict | None:
    from netcontrol.routes.meraki_topology import _SNAPSHOT_CACHE, read_snapshot

    latest = _SNAPSHOT_CACHE.get(snapshot_id)
    if latest is not None:
        return latest["snapshot"]
    if snapshot_id not in _SNAPSHOTS:
        snapshot = await read_snapshot(snapshot_id)
        if snapshot is None:
            return None
        _SNAPSHOTS[snapshot_id] = snapshot
    return _SNAPSHOTS[snapshot_id]


async def _sources(entries: list[tuple[int, dict]], as_of: datetime) -> tuple[dict[int, dict], list[dict]]:
    """The snapshot of each source of the map at ``as_of`` (a stub that says
    none is kept, else) and the subnet rows its path ends are found in."""
    from netcontrol.routes.meraki_topology import _subnets_of

    kept = await db.get_meraki_snapshot_ids_as_of(as_of) if entries else {}
    snapshots: dict[int, dict] = {}
    subnets: list[dict] = []
    for org_ref, entry in entries:
        latest = entry["snapshot"]
        provider = str(latest.get("provider") or "meraki")
        snapshot = await _snapshot(kept[org_ref]) if org_ref in kept else None
        if provider == "cisco_aci" and snapshot is not None:
            # A retained snapshot can already be in either cache when the
            # login changes. Only use the current account's endpoint data.
            if (snapshot.get("collection") or {}).get("access_revision", 0) != (
                latest.get("collection") or {}
            ).get("access_revision", 0):
                snapshot = None
        if snapshot is None:
            name = str((latest.get("org") or {}).get("name") or provider)
            snapshot = {
                "provider": provider,
                "org": latest.get("org") or {},
                "nodes": [],
                "not_kept": f"{name}: no collection from that time is kept, so its devices are not evaluated.",
            }
            # Only where an end sits: none of today's routes or rules.
            rows = await _subnets_of(entry)
        else:
            rows = await asyncio.to_thread(subnet_index, snapshot)
        snapshots[org_ref] = snapshot
        subnets.extend({"org_ref": org_ref, "provider": provider, **row} for row in rows)
    return snapshots, subnets


def _links(edges: list[dict], snapshots: dict[int, dict], nodes: list[dict] | None = None) -> list[dict]:
    """The map's links with the state a kept collection gives them; the
    state of today says nothing about then."""
    state: dict[str | tuple, str | None] = {}
    # Manager row numbers change between collections. Resolve the retained
    # endpoints through today's map, including devices imported into inventory.
    graph_of = None
    for org_ref, snapshot in snapshots.items():
        for edge in snapshot.get("edges") or []:
            if not isinstance(edge, dict):
                continue
            if snapshot.get("provider") != "cisco_sdwan":
                state[f"meraki:{org_ref}:{edge.get('id')}"] = edge.get("status")
                continue
            if graph_of is None:
                graph_of, _ = graph_refs({n["id"]: n for n in nodes or []})
            a = graph_of.get((org_ref, str(edge.get("a") or "")))
            b = graph_of.get((org_ref, str(edge.get("b") or "")))
            tunnel = edge.get("kind") == "vpn"
            if a is None or b is None or (tunnel and not all(edge.get(k) for k in ("a_port", "b_port", "encap"))):
                continue
            key = (
                f"meraki:{org_ref}", "vpn" if tunnel else "wan", a, b,
                edge.get("a_port") or "", edge.get("b_port") or "", edge.get("encap") or "",
            )
            state[key] = None if key in state else edge.get("status")

    def status(link: dict) -> str:
        ident = str(link.get("id"))
        if link.get("provider") == "cisco_sdwan":
            key = (
                ident.rpartition(":")[0], link.get("protocol"), link.get("from"), link.get("to"),
                link.get("source_interface") or "", link.get("target_interface") or "", link.get("encap") or "",
            )
            return state.get(key) or LINK_STATE_NOT_KEPT
        return state.get(ident) or LINK_STATE_NOT_KEPT

    return [{**edge, "status": status(edge)} for edge in edges]


async def _hosts(
    nodes: list[dict], as_of: datetime
) -> tuple[dict[int, dict[str, Any]], dict[int, int], dict[int, int]]:
    """``host id -> {"block", "subnets"}`` of the inventory hosts with the
    route table and backup in force at ``as_of``, and the ids of both."""
    from netcontrol.routes.meraki_topology import _parse_host_forwarding

    hosts = {n["id"]: n for n in nodes if isinstance(n.get("id"), int) and n.get("in_inventory", True)}
    if not hosts:
        return {}, {}, {}
    stamp = as_of.strftime("%Y-%m-%d %H:%M:%S")
    captures = await db.get_route_snapshot_ids_as_of(list(hosts), stamp)
    backups = await db.get_config_backup_ids_as_of(list(hosts), stamp)
    keys = {
        host_id: (host_id, captures.get(host_id), backups.get(host_id), node.get("group_id"), node.get("group_name"))
        for host_id, node in hosts.items()
    }
    entries = {host_id: _FORWARDING[key] for host_id, key in keys.items() if key in _FORWARDING}
    missing = [host_id for host_id in hosts if host_id not in entries]
    if missing:
        capture_rows = await db.get_route_snapshots_by_ids([captures[h] for h in missing if h in captures])
        backup_rows = await db.get_config_texts_by_ids([backups[h] for h in missing if h in backups])
        aliases: dict[int, list[str]] = {}
        for row in await db.get_ip_aliases_for_hosts(missing):
            aliases.setdefault(int(row["host_id"]), []).append(str(row.get("ip_address") or ""))
        interfaces = await db.get_interface_inventory_for_hosts(missing)
        jobs = [
            (
                host_id,
                hosts[host_id],
                {
                    "aliases": aliases.get(host_id, []),
                    "capture": capture_rows.get(host_id),
                    # Their names only: whether one is up is today's state.
                    "interfaces": [{"name": i.get("name")} for i in interfaces.get(host_id, [])],
                    "backup": backup_rows.get(host_id),
                    "alias_tables": None,
                },
            )
            for host_id in missing
        ]
        for host_id, entry in (await asyncio.to_thread(_parse_host_forwarding, jobs)).items():
            entries[host_id] = _FORWARDING[keys[host_id]] = entry
    return entries, captures, backups


async def past_tracer(as_of: datetime, scope: ObjectScope | None = None) -> PastMap:
    """What a trace as of ``as_of`` reads over the map ``scope`` sees, and
    the builder of its ``Tracer`` (CPU-bound: run it off the event loop)."""
    from netcontrol.routes.meraki_topology import _inventory_subnets, _latest_entries
    from netcontrol.routes.topology import topology_graph

    graph = await topology_graph(None, scope)
    nodes = graph.get("nodes") or []
    # As in ``meraki_topology._trace_sources``: no sources for a scoped caller.
    entries = await _latest_entries() if scope is None or scope.unrestricted else []
    snapshots, subnets = await _sources(entries, as_of)
    hosts, captures, backups = await _hosts(nodes, as_of)
    unread = [n for n in nodes if n.get("id") in hosts and n["id"] not in captures and n["id"] not in backups]
    for entry in hosts.values():
        subnets.extend(entry["subnets"])
    if unread:
        # Only where an end sits, as for a source.
        subnets.extend(await _inventory_subnets(unread))
    past_graph = {**graph, "edges": _links(graph.get("edges") or [], snapshots, nodes)}
    blocks = {host_id: entry["block"] for host_id, entry in hosts.items()}
    return PastMap(
        as_of=as_of,
        make_tracer=lambda: Tracer(past_graph, snapshots, {}, blocks, subnets),
        no_routes={h for h in hosts if h not in captures},
        no_backup={h for h in hosts if h not in backups},
    )
