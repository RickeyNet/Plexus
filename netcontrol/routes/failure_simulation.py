"""Failure simulation of one flow: what ``GET /api/topology/path/failure`` in
``netcontrol.routes.meraki_topology`` runs.

``parse_picks`` reads the picks of the request. ``simulate_flow`` runs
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
from typing import Any

import routes.database as db

from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.offline import graph_node_id

__all__ = ["MAX_LOADS", "parse_picks", "simulate_flow"]

# How often the simulation may ask for more hosts before it answers with
# what it has: each round reads the hosts the last one named.
MAX_LOADS = 12
_KINDS = ("ospf", "bgp", "gateway", "port_channel", "spanning_tree", "pair")


def parse_picks(
    devices: list[str], links: list[str], interfaces: list[str], members: list[str] | None = None
) -> list[failure.Failure]:
    """The failure set of a request: graph node ids, link (edge) ids,
    interfaces as ``<node id>|<interface name>`` and stack members as
    ``<node id>|<member number>``. Raises ``failure.PickError`` for one that
    is not in that form, for none and for more than ``failure.MAX_ELEMENTS``."""
    members = list(members or [])
    if len(devices) + len(links) + len(interfaces) + len(members) > failure.MAX_ELEMENTS:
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
    if not picks:
        raise failure.PickError("Pick at least one device, link, interface or stack member to fail.")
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
) -> dict[str, Any]:
    """``failure.simulate`` over ``sources`` (``_trace_sources``), with the
    routing state and configuration it needs loaded as it names them. Raises
    ``failure.PickError`` and ``ValueError`` as it does."""
    collected = failure.Collected()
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
