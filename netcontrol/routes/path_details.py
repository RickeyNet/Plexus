"""What Plexus has measured around a traced path, added to the trace's result.

``attach_path_details`` is called by ``GET /api/topology/path`` once the
tracer is done. It adds, from stored data only (nothing is read live, and no
export or sweep carries it):

  - ``access`` on the trace's ``source`` and ``destination``, when that end
    is one address: the switch and port it was last seen on
    (``_end_access``). Left out for a caller without the MAC tracking
    feature;
  - ``interfaces`` on each hop through an inventory device: the interfaces
    the flow comes in and goes out on, each with its utilization, errors and
    drops per second from the last two counter reads (``_hop_interfaces``);
  - a note naming the hops whose interface counters Plexus does not collect.
"""

from __future__ import annotations

import ipaddress
from typing import Any

import routes.database as db

from netcontrol.integrations.cloud_addresses import held_addresses
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.name_owner import network_of
from netcontrol.integrations.pathtrace.route_tables import interface_key
from netcontrol.object_scope import group_filter
from netcontrol.routes.metrics_engine import _counter_delta, _parse_db_time
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.path_details")

_ERROR_RATES = (
    ("in_errors", "in_errors_per_sec"),
    ("out_errors", "out_errors_per_sec"),
    ("in_discards", "in_drops_per_sec"),
    ("out_discards", "out_drops_per_sec"),
)


async def attach_path_details(result: dict[str, Any], tracer: Tracer, request: Any) -> dict[str, Any]:
    """Add the details to ``result`` and return it. What cannot be read is
    logged and left out: details never break a trace."""
    if not result.get("applies"):
        return result
    for attach in (_attach_access, _attach_interfaces):
        try:
            await attach(result, tracer, request)
        except Exception as exc:  # noqa: BLE001 - details never break a trace
            LOGGER.warning("path trace: %s failed: %s", attach.__name__, redact_value(str(exc)))
    return result


# ── The access switch and port of each end ───────────────────────────────────


async def _attach_access(result: dict[str, Any], tracer: Tracer, request: Any) -> None:
    from netcontrol.routes.ipam import sees_mac_tracking  # imports the topology routes

    if not await sees_mac_tracking(request):
        return
    scope = await group_filter(request)
    for name in ("source", "destination"):
        end = result.get(name) or {}
        try:
            address = ipaddress.ip_address(str(end.get("address") or ""))
        except ValueError:
            continue  # a network or an application: no one port
        access = await _end_access(str(address), end.get("node"), tracer, scope)
        if access is not None:
            end["access"] = access


async def _end_access(address: str, node: Any, tracer: Tracer, scope: dict[str, Any]) -> dict[str, Any] | None:
    """Where ``address`` is plugged in: ``mac_address``, ``host_id``,
    ``hostname``, ``port_name``, ``vlan``, ``last_seen`` and ``text``, the
    same in a sentence. ``None``: nothing to say of an internet address.

    An address can be in use at several sites, so it is looked up from the
    device the end is on: that device's ARP table gives the MAC address, or
    the Meraki client table of its network the port. Only then is every
    device's data searched, and ``text`` says so."""
    mac, location, by_address = "", None, False
    if isinstance(node, int):
        rows = [r for r in await db.get_arp_table_for_host(node) if r.get("ip_address") == address]
        if rows:
            mac = str(max(rows, key=lambda r: str(r.get("last_seen") or "")).get("mac_address") or "").lower()
    if not mac and not scope:
        for org_ref, node_id, provider in tracer.refs_of.get(node, []):
            network = str((tracer.snap_nodes.get((org_ref, node_id)) or {}).get("site") or "")
            if provider == "meraki" and network:
                client = await db.get_meraki_client_location(org_ref, network, address)
                if client is not None:
                    mac, location = client["mac_address"], client["location"]
                    break
    cloud = None
    if not mac:
        seen = await db.get_seen_addresses(address, mac_details=True, **scope)
        if seen:
            mac, location, cloud = seen[0]["mac_address"], seen[0]["location"], seen[0]["cloud"]
            by_address = True
    if cloud:
        cloud = _cloud_holder_at(address, node, tracer, cloud)
    if mac and not by_address:
        found = await db.get_mac_endpoint_locations([mac], **scope)
        location = found.get(mac) or location
    access: dict[str, Any] = {
        "mac_address": mac,
        "host_id": None,
        "hostname": "",
        "port_name": "",
        "vlan": 0,
        "last_seen": None,
    }
    if location:
        access.update({key: location.get(key) for key in access if key != "mac_address"})
        port = f"{access['hostname']} {access['port_name']}".strip()
        vlan = f", VLAN {access['vlan']}" if access["vlan"] else ""
        seen_at = f", last seen {str(access['last_seen'])[:16]} UTC" if access["last_seen"] else ""
        access["text"] = f"{port}{vlan} (MAC {mac}{seen_at})."
        if by_address:
            access["text"] += " Found by the address alone, which another site may use too."
    elif cloud:
        access["text"] = f"No switch port: held by the cloud resource {cloud['name']}."
    elif mac:
        access["text"] = f"MAC {mac}, not learned on an access port of any switch Plexus reads."
    elif ipaddress.ip_address(address).is_global:
        return None
    else:
        access["text"] = "Not known: no ARP, DHCP or client table entry holds this address."
    return access


def _cloud_holder_at(address: str, node: Any, tracer: Tracer, newest: dict) -> dict | None:
    """The cloud resource holding ``address`` in the VPC or VNet ``node``, as
    networks and accounts may reuse a private address. ``newest``, the holder
    of any network, when ``node`` is no cloud network or no network is known
    to hold it; ``None`` when only other networks do."""
    elsewhere = False
    for org_ref, node_id, _provider in tracer.refs_of.get(node, []):
        adapter = tracer.clouds.get(org_ref)
        if adapter is None:
            continue
        for row in adapter.engine.resources():
            network = network_of(row["meta"])
            if not network or ipaddress.ip_address(address) not in held_addresses(row["resource_type"], row["meta"]):
                continue
            if adapter.node_of(network) == node_id:
                return {"name": row.get("name") or row["rid"]}
            elsewhere = True
    return None if elsewhere else newest


# ── The interfaces of each hop ───────────────────────────────────────────────


def trace_hops(result: dict[str, Any]) -> list[list[dict]]:
    """The hop lists of a trace: both directions and their equal-cost paths."""
    found = []
    for name in ("request", "reply"):
        direction = result.get(name) or {}
        found += [path.get("hops") or [] for path in (direction, *(direction.get("paths") or []))]
    return found


async def _attach_interfaces(result: dict[str, Any], tracer: Tracer, _request: Any) -> None:
    paths = trace_hops(result)
    hosts = sorted({h["node"] for hops in paths for h in hops if isinstance(h["node"], int)})
    unread = {h["label"]: None for hops in paths for h in hops if h["node"] is not None and h["node"] not in hosts}
    if unread:
        result.setdefault("notes", []).append(
            f"Interface utilization, errors and drops are collected from inventory devices only, not for {', '.join(unread)}."
        )
    if not hosts:
        return
    stats: dict[int, dict[str, dict]] = {host: {} for host in hosts}
    for row in await db.get_interface_stats_by_hosts(hosts):
        stats[row["host_id"]].setdefault(interface_key(row["if_name"]), {}).update(traffic=row)
    for host in hosts:
        for row in await db.get_interface_error_stats_for_host(host):
            stats[host].setdefault(interface_key(row["if_name"]), {}).update(errors=row)
        for name, row in (await db.get_interface_settings(host)).items():
            stats[host].setdefault(interface_key(name), {}).update(settings=row)
    edges = {edge.get("id"): edge for found in tracer.between.values() for edge in found}
    for hops in paths:
        for index, hop in enumerate(hops):
            if hop["node"] in stats:
                onward = hops[index + 1]["edge"] if index + 1 < len(hops) else None
                hop["interfaces"] = _hop_interfaces(hop, edges.get(hop["edge"]), edges.get(onward), tracer, stats)


def _hop_interfaces(
    hop: dict, arrives: dict | None, leaves: dict | None, tracer: Tracer, stats: dict[int, dict[str, dict]]
) -> list[dict[str, Any]]:
    """The state of the interfaces a flow crosses at a hop: the one its route
    names, and the port of the link on the map when that is another one (a
    VLAN interface's traffic leaves by a switch port). One Plexus has no
    counters for is listed as not measured."""
    host = hop["node"]
    block = tracer.forwarding(host)[0] or {}
    known = {interface_key(str(i.get("name") or "")) for i in block.get("interfaces") or []}
    found: list[dict[str, Any]] = []
    for direction, routed, edge in (("in", hop.get("in"), arrives), ("out", hop.get("out"), leaves)):
        # ``Vlan10 (HSRP 10.1.10.1)`` is Vlan10.
        names = [str(routed or "").split(" (", 1)[0]]
        if interface_key(names[0]) not in known | set(stats[host]):
            names = []  # "Tunnel from ..." names no interface
        if edge is not None:
            side = "source_interface" if edge.get("from") == host else "target_interface"
            names.append(str(edge.get(side) or ""))
        done: set[str] = set()
        for name in names:
            key = interface_key(name)
            if key and key not in done:
                done.add(key)
                found.append({"direction": direction, "name": name, **_state(stats[host].get(key) or {})})
    return found


def _state(rows: dict[str, dict]) -> dict[str, Any]:
    """An interface's latest rates from its stored counter rows; ``None``
    where two reads do not give one."""
    from netcontrol.routes.topology import _calc_interface_utilization

    traffic, errors, settings = rows.get("traffic"), rows.get("errors"), rows.get("settings") or {}
    rate = _calc_interface_utilization(traffic) if traffic else None
    state: dict[str, Any] = {
        "utilization_pct": rate["utilization_pct"] if rate else None,
        "in_bps": rate["in_bps"] if rate else None,
        "out_bps": rate["out_bps"] if rate else None,
        "speed_mbps": (traffic or {}).get("if_speed_mbps") or None,
        "polled_at": (traffic or errors or {}).get("polled_at"),
    }
    if rate and rate["speed_mbps"]:
        # An operator's bandwidth for the interface, as the poll applies it.
        shares = [
            rate[f"{way}_bps"] / ((settings.get(f"{way}_bandwidth_mbps") or rate["speed_mbps"]) * 10_000)
            for way in ("in", "out")
        ]
        state["utilization_pct"] = round(min(max(shares), 100.0), 1)
    start = _parse_db_time((errors or {}).get("prev_polled_at"))
    end = _parse_db_time((errors or {}).get("polled_at"))
    seconds = (end - start).total_seconds() if start and end else 0
    for field, name in _ERROR_RATES:
        state[name] = None
        if errors and seconds > 0 and errors.get(field) is not None and errors.get(f"prev_{field}") is not None:
            delta = _counter_delta(
                errors[f"prev_{field}"], errors[field], bits=db.INTERFACE_COUNTER_BITS.get(field, 32)
            )
            state[name] = round(delta / seconds, 3) if delta is not None else None
    state["measured"] = any(state[key] is not None for key in ("utilization_pct", *(n for _f, n in _ERROR_RATES)))
    return state
