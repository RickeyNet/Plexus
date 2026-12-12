"""The alerts the neighbors of a dead device raise about it, tied to its
host down alert (``GET /api/monitoring/alerts/{id}/correlation``).

When device A stops answering, its neighbors raise their own alerts about
it: "BGP peer 192.0.2.1 is idle" on B, "2 interface(s) down: Gi0/1, Gi0/2"
on C. Each such alert names its subject:

- a routing neighbor alert (BGP, OSPF, EIGRP, IS-IS, HA peer; polled,
  syslog or trap: a metric that names a peer, neighbor or adjacency) names
  the neighbor's address: the IPv4 / IPv6 addresses in its message and in
  the item index of its dedup key, matched to an inventory host by
  management address, recorded interface IP or stored interface address
  (``find_hosts_by_ips``);
- an interface alert (``interface_down``, ``interface_critical_down``,
  ``if_down``) names the interfaces: the one in its dedup key or the list
  in its message, matched to the stored neighbor links of its host
  (``topology_links``, both directions) to the host at the other end.

``subjects`` returns the hosts an alert is about; ``correlate`` finds, for
a host down / unreachable alert, the open neighbor alerts about its host,
and for a neighbor alert, the open host down alerts of the hosts it names.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import Any

import routes.database as db

from netcontrol import host_reachability
from netcontrol.interface_rules import CRITICAL_DOWN_METRIC, IF_DOWN_METRIC, normalize_interface_name

INTERFACE_METRICS: tuple[str, ...] = ("interface_down", CRITICAL_DOWN_METRIC, IF_DOWN_METRIC)
_ROUTING_WORDS = re.compile(r"bgp|ospf|eigrp|isis|neighbor|peer|adjacency", re.I)
_ADDRESS_TOKEN = re.compile(r"[0-9A-Fa-f:.]{3,}")
# The interface list of the per-host interface_down message.
_DOWN_LIST = re.compile(r"interface\(s\) down:\s*(.+)$", re.I)


def is_routing_metric(metric: str) -> bool:
    return bool(_ROUTING_WORDS.search(metric or "")) and metric not in host_reachability.METRICS


def is_neighbor_alert(alert: Mapping[str, Any]) -> bool:
    metric = str(alert.get("metric") or "")
    return metric in INTERFACE_METRICS or is_routing_metric(metric)


def _address(token: str) -> str | None:
    token = token.strip(".:")
    for candidate in (token, ".".join(token.split(".")[:4])):
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
    return None


def alert_addresses(alert: Mapping[str, Any]) -> list[str]:
    """The IP addresses a routing neighbor alert names (message, then the
    item index of its dedup key: ``<host>:<metric>:<index>``, whose first
    four parts are the address in the BGP4-MIB and OSPF-MIB tables)."""
    if not is_routing_metric(str(alert.get("metric") or "")):
        return []
    text = str(alert.get("message") or "")
    key = str(alert.get("dedup_key") or "")
    index = key.split(":", 2)[2] if key.count(":") >= 2 else ""
    found: list[str] = []
    for token in [*_ADDRESS_TOKEN.findall(text), index]:
        address = _address(token) if token else None
        if address and address not in found and not ipaddress.ip_address(address).is_unspecified:
            found.append(address)
    return found


def alert_interfaces(alert: Mapping[str, Any]) -> list[str]:
    """The interface names an interface alert names (normalized)."""
    metric = str(alert.get("metric") or "")
    if metric not in INTERFACE_METRICS:
        return []
    names: list[str] = []
    key = str(alert.get("dedup_key") or "")
    if metric == CRITICAL_DOWN_METRIC and key.count(":") >= 2:
        names.append(key.split(":", 2)[2])
    elif metric == IF_DOWN_METRIC and key.count(":") >= 4:
        names.append(key.split(":", 4)[4])
    else:
        match = _DOWN_LIST.search(str(alert.get("message") or ""))
        if match:
            names.extend(n for n in match.group(1).split(",") if n.strip())
    return [normalize_interface_name(n) for n in names if n.strip()]


def linked_hosts(host_id: int, interfaces: Iterable[str], links: Iterable[Mapping[str, Any]]) -> set[int]:
    """The hosts at the other end of ``host_id``'s stored links on these
    (normalized) interfaces, whichever side discovered the link."""
    wanted = set(interfaces)
    found: set[int] = set()
    for link in links:
        source, target = link.get("source_host_id"), link.get("target_host_id")
        if source is None or target is None:
            continue
        if int(source) == host_id and normalize_interface_name(str(link.get("source_interface") or "")) in wanted:
            found.add(int(target))
        elif int(target) == host_id and normalize_interface_name(str(link.get("target_interface") or "")) in wanted:
            found.add(int(source))
    found.discard(host_id)
    return found


async def subjects(alert: Mapping[str, Any]) -> set[int]:
    """The inventory hosts a neighbor alert is about (never its own host)."""
    host_id = alert.get("host_id")
    if host_id is None:
        return set()
    host_id = int(host_id)
    addresses = alert_addresses(alert)
    if addresses:
        owners = await db.find_hosts_by_ips(addresses)
        return {int(o["host_id"]) for o in owners.values()} - {host_id}
    interfaces = alert_interfaces(alert)
    if interfaces:
        return linked_hosts(host_id, interfaces, await db.get_topology_links_for_host(host_id))
    return set()


def _brief(alert: Mapping[str, Any]) -> dict[str, Any]:
    return {k: alert.get(k) for k in ("id", "host_id", "hostname", "metric", "message", "dedup_key")}


async def correlate(alert: Mapping[str, Any], readable: frozenset[int] | None) -> dict[str, list[dict]]:
    """``{"down_host_alerts": [...], "neighbor_alerts": [...]}`` for one
    alert: for a neighbor alert, the open host down / unreachable alerts of
    the hosts it names; for a host down / unreachable alert, the open
    neighbor alerts that name its host. ``readable``: the host ids the
    caller may read (``None``: all); alerts of other hosts are left out."""
    result: dict[str, list[dict]] = {"down_host_alerts": [], "neighbor_alerts": []}

    def visible(row: Mapping[str, Any]) -> bool:
        return row.get("host_id") is not None and (readable is None or int(row["host_id"]) in readable)

    metric = str(alert.get("metric") or "")
    if metric in host_reachability.METRICS:
        host_id = alert.get("host_id")
        if host_id is None:
            return result
        candidates = [
            row
            for row in await db.list_open_monitoring_alerts_by_metric(await _neighbor_metrics())
            if visible(row) and int(row["host_id"]) != int(host_id) and is_neighbor_alert(row)
        ]
        for row in candidates:
            if int(host_id) in await subjects(row):
                result["neighbor_alerts"].append(_brief(row))
        return result
    if is_neighbor_alert(alert):
        about = await subjects(alert)
        if about:
            rows = await db.list_open_monitoring_alerts_by_metric(host_reachability.METRICS, include_held=True)
            result["down_host_alerts"] = [_brief(r) for r in rows if visible(r) and int(r["host_id"]) in about]
    return result


async def _neighbor_metrics() -> list[str]:
    """The metrics of the open alerts that may name a neighbor."""
    return [m for m in await db.list_open_monitoring_alert_metrics() if m in INTERFACE_METRICS or is_routing_metric(m)]
