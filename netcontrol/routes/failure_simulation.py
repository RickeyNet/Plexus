"""Failure simulation: what ``GET /api/topology/path/failure`` (one flow) and
``GET /api/topology/failure/impact`` (everything a failure affects) in
``netcontrol.routes.meraki_topology`` run.

``parse_picks`` reads the picks of the request and ``resolve_picks`` adds the
sites and circuits failed as a whole: each as the devices and interfaces that
belong to it (``netcontrol.failure_impact``), and only one the caller may
read in full. ``impact`` lists the saved paths, services, sites and devices a
failure affects, confined to what the caller may read, and says what it left
out. ``simulate_flow`` runs
``pathtrace.failure.simulate`` off the event loop and loads what it asks for
(``Collected.wanted``): the newest routing state captures (OSPF, BGP, gateway
groups, port channels, spanning tree, firewall pair) and the newest
configuration backup of the inventory hosts whose routes or takeovers the
failure may change, and only those. It reads stored rows only: nothing is
sent to a device and nothing is written.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

import routes.database as db
from fastapi import HTTPException

from netcontrol import failure_impact
from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.offline import graph_node_id
from netcontrol.object_scope import filter_rows, readable_host_ids, request_scope, require_row
from netcontrol.routes.shared import caller_features

__all__ = ["IMPACT_SECONDS", "MAX_LOADS", "Picks", "impact", "parse_picks", "resolve_picks", "simulate_flow"]

# How long the saved paths of one impact report are simulated for; the ones
# not reached by then are listed as not checked.
IMPACT_SECONDS = 60.0
SITE_NOT_FOUND, CIRCUIT_NOT_FOUND = "Site not found", "Circuit not found"

# How often the simulation may ask for more hosts before it answers with
# what it has: each round reads the hosts the last one named.
MAX_LOADS = 12
_KINDS = ("ospf", "bgp", "gateway", "port_channel", "spanning_tree", "pair")


def parse_picks(
    devices: list[str],
    links: list[str],
    interfaces: list[str],
    members: list[str] | None = None,
    *,
    wholes: int = 0,
) -> list[failure.Failure]:
    """The failure set of a request: graph node ids, link (edge) ids,
    interfaces as ``<node id>|<interface name>`` and stack members as
    ``<node id>|<member number>``. Raises ``failure.PickError`` for one that
    is not in that form, for none and for more than ``failure.MAX_ELEMENTS``.
    ``wholes``: how many sites and circuits are picked besides (each counts
    as one; with one, no other pick is needed)."""
    members = list(members or [])
    if len(devices) + len(links) + len(interfaces) + len(members) + wholes > failure.MAX_ELEMENTS:
        raise failure.PickError(
            f"At most {failure.MAX_ELEMENTS} devices, links, interfaces or stack members can be failed together."
        )
    if any(not text.strip() or len(text) > 600 for text in (*devices, *links, *interfaces, *members)):
        raise failure.PickError("Each pick must be between 1 and 600 characters.")
    picks = [failure.Failure(failure.DEVICE, node=graph_node_id(node)) for node in devices]
    picks += [failure.Failure(failure.LINK_PICK, edge=edge) for edge in links]
    for text in interfaces:
        node, separator, name = text.partition("|")
        if not separator or not node.strip() or not name.strip():
            raise failure.PickError("An interface to fail is given as <node id>|<interface name>.")
        picks.append(failure.Failure(failure.INTERFACE, node=graph_node_id(node.strip()), interface=name.strip()))
    for text in members:
        node, separator, number = text.partition("|")
        if not separator or not node.strip() or not number.strip().isdigit():
            raise failure.PickError("A stack member to fail is given as <node id>|<member number>.")
        picks.append(failure.Failure(failure.MEMBER, node=graph_node_id(node.strip()), member=number.strip()))
    if not picks and not wholes:
        raise failure.PickError("Pick at least one device, link, interface or stack member to fail.")
    return picks


@dataclass
class Picks:
    """A resolved failure set: the ``failures`` the simulation takes, the
    ids of the ``sites`` failed as a whole and every host placed at one of
    them (``hosts``), on the map or not."""

    failures: list[failure.Failure] = field(default_factory=list)
    sites: set[int] = field(default_factory=set)
    hosts: set[int] = field(default_factory=set)


def _hosts_of(terminations: list[dict]) -> set[int]:
    return {int(t["host_id"]) for t in terminations if t.get("host_id") is not None}


async def resolve_picks(
    request: Any,
    sources: dict[str, Any],
    devices: list[str],
    links: list[str],
    interfaces: list[str],
    members: list[str],
    sites: list[int],
    circuits: list[int],
) -> Picks:
    """The failure set of a request with its ``sites`` and ``circuits``
    (ids) failed as a whole. Raises ``failure.PickError`` as ``parse_picks``
    does and for a site or circuit tied to nothing on the map.

    A caller limited to some inventory groups fails a site or a circuit only
    when it may read it and every device placed at it or named by its
    terminations: otherwise 404, as for one that does not exist. A circuit
    also needs the ``circuits`` feature."""
    sites, circuits = list(dict.fromkeys(sites)), list(dict.fromkeys(circuits))
    picks = Picks(parse_picks(devices, links, interfaces, members, wholes=len(sites) + len(circuits)))
    if not sites and not circuits:
        return picks
    allowed = await readable_host_ids(request)
    on_map = {node["id"] for node in sources["graph"].get("nodes") or [] if isinstance(node, dict) and "id" in node}
    for site_id in sites:
        site = await require_row(request, "site", await db.get_geo_site(site_id) or None, not_found=SITE_NOT_FOUND)
        hosts = {int(row["host_id"]) for row in await db.get_geo_site_hosts(site_id=site_id)}
        ends = [
            end
            for circuit in await db.list_circuits(site_id=site_id)
            for end in circuit["terminations"]
            if end.get("site_id") is not None and int(end["site_id"]) == site_id
        ]
        if allowed is not None and not (hosts | _hosts_of(ends)) <= allowed:
            raise HTTPException(status_code=404, detail=SITE_NOT_FOUND)
        picks.failures += failure_impact.site_failures(site, hosts, ends, on_map)
        picks.sites.add(site_id)
        picks.hosts |= hosts
    if circuits:
        from netcontrol.routes.circuits import _require_circuit

        features = await caller_features(request)
        if features is not None and "circuits" not in features:
            raise HTTPException(status_code=404, detail=CIRCUIT_NOT_FOUND)
        for circuit_id in circuits:
            circuit = await _require_circuit(request, circuit_id)
            if allowed is not None and not _hosts_of(circuit.get("terminations") or []) <= allowed:
                raise HTTPException(status_code=404, detail=CIRCUIT_NOT_FOUND)
            picks.failures += failure_impact.circuit_failures(circuit, on_map)
    return picks


def _read(
    hosts: list[int], types: dict[int, str], states: dict[int, dict[str, dict]], backups: dict[int, dict]
) -> tuple[dict[int, dict[str, dict]], dict[int, failure.HostConfig | None]]:
    """The stored rows as ``failure.Collected`` holds them (CPU-bound: the
    JSON of the captures and the configuration parsers)."""
    routing: dict[int, dict[str, dict]] = {}
    configs: dict[int, failure.HostConfig | None] = {}
    for host in hosts:
        routing[host] = {}
        for kind, row in (states.get(host) or {}).items():
            status, reason = str(row.get("status") or ""), str(row.get("reason") or "")
            try:
                data = json.loads(row.get("state_json") or "{}")
            except ValueError:
                data, status, reason = {}, "unknown", "the stored capture cannot be read"
            routing[host][kind] = {
                "status": status,
                "reason": reason,
                "truncated": bool(row.get("truncated")),
                "data": data if isinstance(data, dict) else {},
                "captured_at": str(row.get("captured_at") or ""),
            }
        backup = backups.get(host)
        configs[host] = (
            failure.host_config(types.get(host, ""), str(backup.get("config_text") or "")) if backup else None
        )
        if (config := configs[host]) and backup:
            config.captured_at = str(backup.get("captured_at") or "")
    return routing, configs


async def simulate_flow(
    sources: dict[str, Any],
    picks: list[failure.Failure],
    source: str,
    destination: str,
    *,
    source_node: Any = None,
    destination_node: Any = None,
    protocol: str = "",
    port: int | None = None,
    collected: failure.Collected | None = None,
) -> dict[str, Any]:
    """``failure.simulate`` over ``sources`` (``_trace_sources``), with the
    routing state and configuration it needs loaded as it names them. Raises
    ``failure.PickError`` and ``ValueError`` as it does. ``collected``: what
    earlier flows of the same run loaded, kept and added to."""
    collected = failure.Collected() if collected is None else collected
    types = {
        node["id"]: str(node.get("device_type") or "")
        for node in sources["graph"].get("nodes") or []
        if isinstance(node, dict) and isinstance(node.get("id"), int)
    }
    for attempt in range(MAX_LOADS + 1):
        result = await asyncio.to_thread(
            failure.simulate,
            sources,
            picks,
            collected,
            source,
            destination,
            source_node=source_node,
            destination_node=destination_node,
            protocol=protocol,
            port=port,
        )
        wanted = sorted(host for host in collected.wanted if isinstance(host, int) and not collected.has(host))
        collected.wanted.clear()
        if not wanted or attempt == MAX_LOADS:
            return result
        states = await db.get_latest_routing_state_for_hosts(wanted, _KINDS)
        backups = await db.get_latest_config_texts_for_hosts(wanted)
        routing, configs = await asyncio.to_thread(_read, wanted, types, states, backups)
        collected.routing.update(routing)
        collected.configs.update(configs)
    return result


async def _saved_paths(
    sources: dict[str, Any], picks: list[failure.Failure], collected: failure.Collected, failed: set[Any]
) -> tuple[dict[str, Any], set[str], bool]:
    """Every saved path simulated against ``picks``: ``(the counts and the
    affected rows, the capture dates used, whether the time limit cut it)``.
    A path the simulation does not take, or one not reached within
    ``IMPACT_SECONDS``, is listed as not checked: none is left out."""
    rows: list[dict[str, Any]] = []
    dates: set[str] = set()
    paths = await db.list_saved_paths()
    deadline = time.monotonic() + IMPACT_SECONDS
    late = False
    for path in paths:
        why = failure_impact.unsimulated(path)
        if not why and time.monotonic() > deadline:
            why, late = "The time limit was reached before it.", True
        if why:
            rows.append(failure_impact.path_skipped(path, why))
            continue
        try:
            result = await simulate_flow(
                sources,
                picks,
                str(path["source"]),
                str(path["destination"]),
                source_node=graph_node_id(path.get("source_node") or None),
                destination_node=graph_node_id(path.get("destination_node") or None),
                protocol=str(path.get("protocol") or ""),
                port=path.get("port"),
                collected=collected,
            )
        except ValueError as exc:
            # What a trace says of a flow it cannot start (an end that is in no network, ...).
            rows.append(failure_impact.path_skipped(path, str(exc)))
            continue
        if result.get("oldest_capture"):
            dates.add(result["oldest_capture"])
        if (row := failure_impact.path_row(path, result, failed)) is not None:
            rows.append(row)
    skipped = sum(1 for row in rows if not row["checked"])
    counts = {"available": True, "checked": len(paths) - skipped, "not_checked": skipped}
    return {**counts, "not_affected": len(paths) - len(rows), "affected": rows}, dates, late


async def impact(request: Any, sources: dict[str, Any], picks: Picks) -> dict[str, Any]:
    """What the failure set ``picks`` affects over ``sources`` (the map the
    caller sees, ``_trace_sources``): ``failed``, ``saved_paths`` (the
    counts and the ``affected`` ones), ``services`` (with their ``sla``
    targets), ``sites`` and ``devices``, each with ``before`` and ``after``.
    Raises ``failure.PickError`` for a pick that is not on the map.

    ``left_out`` says what is not listed and why. A caller limited to some
    inventory groups (``limited``) gets no saved paths, only the devices,
    sites and services it may read, and ``unknown`` where a device loses
    every link it can see; a caller without the ``monitoring`` feature gets
    no services."""
    scope = await request_scope(request)
    limited = scope.restricted
    allowed = await readable_host_ids(scope)
    collected = failure.Collected()
    tracer = await asyncio.to_thread(failure.FailureTracer, sources, picks.failures, collected)
    left_out: list[str] = []
    paths: dict[str, Any] = {"available": False, "checked": 0, "not_checked": 0, "not_affected": 0, "affected": []}
    dates: set[str] = set()
    if limited:
        left_out += [failure_impact.LEFT_OUT_PATHS, failure_impact.LEFT_OUT_HIDDEN, failure_impact.LEFT_OUT_LINKS]
    else:
        failed = tracer.removed()[0] | picks.hosts
        paths, dates, late = await _saved_paths(sources, picks.failures, collected, failed)
        if late:
            left_out.append(failure_impact.LEFT_OUT_TIME)
        # Again, with what the paths had loaded: a port channel that goes down takes more links.
        tracer = await asyncio.to_thread(failure.FailureTracer, sources, picks.failures, collected)
    graph = sources["graph"]
    found = await asyncio.to_thread(failure_impact.reach, graph, tracer, certain=not limited)
    found.failed |= picks.hosts if allowed is None else picks.hosts & allowed

    sites = await filter_rows("site", await db.list_geo_sites(), scope)
    members = await db.get_geo_site_hosts(None if allowed is None else scope.read_groups)
    features = await caller_features(request)
    services: list[dict] = []
    if features is None or "monitoring" in features:
        from netcontrol.routes.services import service_readable

        services = [s for s in await db.list_services(enabled_only=True) if service_readable(s, allowed)]
    else:
        left_out.append(failure_impact.LEFT_OUT_SERVICES)
    hosts = {n["id"] for n in graph.get("nodes") or [] if isinstance(n, dict) and isinstance(n.get("id"), int)}
    hosts |= {int(m["host_id"]) for m in members}
    states = (await db.get_service_member_inputs(hosts, []))["host_states"]
    return {
        "failed": failure.failed_elements(tracer),
        "saved_paths": paths,
        "services": failure_impact.service_rows(services, found),
        "sites": failure_impact.site_rows(sites, members, found, states, picks.sites),
        "devices": failure_impact.device_rows(graph, found, states),
        "limited": limited,
        "left_out": left_out,
        "notes": [failure.SETTLED, failure_impact.CUT_OFF],
        "oldest_capture": min(dates, default=None),
    }
