"""Monitoring state for the topology status overlay.

``GET /api/topology/overlay/status`` (``netcontrol.routes.topology``) adds
what this module reads to its per-host findings, in the same round trip:

- per host: the reachability class of the host down root cause evaluation
  (``annotate_host_reachability``: ``down``, ``unreachable`` behind named
  root causes, else ``up``), its open monitoring alerts split into
  unacknowledged and acknowledged-but-not-cleared, each with its worst
  severity, whether an alert suppression covers it (all metrics, or some),
  and the maintenance windows in effect for its inventory group;
- per discovered link (``topology_links`` id): an end whose newest poll
  reads the interface down, an end that is a critical interface
  (``netcontrol.interface_rules``), and the open per-interface alerts of
  its ends;
- per API-collected device (Meraki, Cato, cloud and the other
  integrations; unrestricted callers only, as on the map): its stored
  availability state when down or degraded, whether its state alert is
  open, and whether it is muted.

Nothing is evaluated a second way here: reachability comes from the
monitoring module's evaluation, critical interfaces from its cached sets,
suppression matching from its matcher, the entity state from the stored
availability rows. A handful of set-based reads, never one per host.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import interface_rules
from netcontrol.routes.maintenance_windows import window_is_active
from netcontrol.routes.monitoring import annotate_host_reachability, critical_interface_sets, suppression_active
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.topology_monitoring")

# Monitoring alert severities, worst first.
_SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2}
# The open alerts that belong to one interface: critical interface down and
# the per-interface rule metrics (their dedup keys name the interface).
INTERFACE_ALERT_METRICS: tuple[str, ...] = (interface_rules.CRITICAL_DOWN_METRIC, *interface_rules.INTERFACE_METRICS)
# The availability states of an API-collected device the overlay marks.
ENTITY_PROBLEM_STATES: tuple[str, ...] = ("down", "degraded")


def worst_severity(a: str | None, b: str | None) -> str | None:
    """The worse of two monitoring severities (None: no alert)."""
    if not a:
        return b or None
    if not b:
        return a
    return a if _SEVERITY_RANK.get(a, 99) <= _SEVERITY_RANK.get(b, 99) else b


def empty_host_monitoring() -> dict[str, Any]:
    """The monitoring fields of a host with nothing to show."""
    return {
        "reachability": "up",
        "down_since": None,
        "unreachable_behind": [],
        "alerts_open": 0,
        "alerts_open_worst": None,
        "alerts_acked": 0,
        "alerts_acked_worst": None,
        "suppressed": False,
        "suppressed_metrics": [],
        "maintenance": [],
    }


def _shows_something(entry: Mapping[str, Any]) -> bool:
    return bool(
        entry["reachability"] != "up"
        or entry["alerts_open"]
        or entry["alerts_acked"]
        or entry["suppressed"]
        or entry["suppressed_metrics"]
        or entry["maintenance"]
    )


def add_alert_counts(entry: dict[str, Any], held: bool, severity: str, count: int) -> None:
    """Count ``count`` open alerts of ``severity`` on ``entry`` (a host or a
    link): unacknowledged, or acknowledged and held (``held``)."""
    prefix = "alerts_acked" if held else "alerts_open"
    entry[prefix] = int(entry.get(prefix) or 0) + int(count)
    entry[f"{prefix}_worst"] = worst_severity(entry.get(f"{prefix}_worst"), severity)


def suppression_of(suppressions: list[dict], host_id: int, group_id: int | None) -> tuple[bool, list[str]]:
    """Whether active suppressions cover every metric of a host, else the
    metrics they cover (sorted)."""
    if suppression_active(suppressions, host_id, "", group_id):
        return True, []
    metrics = sorted({str(s.get("metric") or "") for s in suppressions} - {""})
    return False, [m for m in metrics if suppression_active(suppressions, host_id, m, group_id)]


def maintenance_of(windows: list[dict], group_id: int | None) -> list[str]:
    """The names of the active maintenance windows that cover a host's
    group (a window covering no group covers every host)."""
    names = []
    for window in windows:
        groups = window.get("group_ids") or []
        if not groups or (group_id is not None and int(group_id) in {int(g) for g in groups}):
            names.append(str(window.get("name") or ""))
    return sorted(names)


def active_windows(windows: Iterable[dict], now: datetime | None = None) -> list[dict]:
    """The maintenance windows in effect now; one with a timestamp that does
    not parse is left out."""
    now = now or datetime.now(UTC)
    active = []
    for window in windows:
        try:
            if window_is_active(window, now):
                active.append(window)
        except KeyError, TypeError, ValueError:
            LOGGER.debug("maintenance window %s: unreadable times", window.get("id"))
    return active


def build_host_monitoring(
    hosts: list[dict],
    reach_rows: Mapping[int, Mapping[str, Any]],
    alert_rows: list[dict],
    suppressions: list[dict],
    windows: list[dict],
) -> dict[int, dict[str, Any]]:
    """The monitoring fields of every host of ``hosts`` (``get_all_hosts``
    rows) that has something to show, by host id. ``reach_rows``: the rows
    ``annotate_host_reachability`` filled, by host id; ``alert_rows``:
    ``count_open_alerts_by_host``; ``windows``: the active maintenance
    windows."""
    result: dict[int, dict[str, Any]] = {}
    alerts: dict[int, list[dict]] = {}
    for row in alert_rows:
        alerts.setdefault(int(row["host_id"]), []).append(row)
    for host in hosts:
        host_id = int(host["id"])
        group_id = host.get("group_id")
        entry = empty_host_monitoring()
        reach = reach_rows.get(host_id) or {}
        if reach.get("reachability") in ("down", "unreachable"):
            entry["reachability"] = reach["reachability"]
            entry["down_since"] = reach.get("down_since")
            entry["unreachable_behind"] = list(reach.get("unreachable_behind") or [])
        for row in alerts.get(host_id, ()):
            add_alert_counts(entry, bool(row["held"]), str(row["severity"]), int(row["count"]))
        entry["suppressed"], entry["suppressed_metrics"] = suppression_of(suppressions, host_id, group_id)
        entry["maintenance"] = maintenance_of(windows, group_id)
        if _shows_something(entry):
            result[host_id] = entry
    return result


def interface_of_alert(dedup_key: str) -> tuple[int, str] | None:
    """The ``(host_id, interface name)`` a per-interface alert is about, from
    its dedup key: a critical interface down alert or a rule alert on one
    interface. None for any other key (a rule's summary alert)."""
    parsed = interface_rules.parse_rule_alert_key(dedup_key)
    if parsed is not None:
        return (parsed.host_id, parsed.if_name) if parsed.if_name else None
    host, _, rest = dedup_key.partition(":")
    metric, _, if_name = rest.partition(":")
    if host.isdigit() and metric == interface_rules.CRITICAL_DOWN_METRIC and if_name:
        return int(host), if_name
    return None


def _port_key(host_id: int, if_name: str) -> tuple[int, str]:
    return int(host_id), interface_rules.normalize_interface_name(if_name)


def link_ends(link: Mapping[str, Any]) -> list[tuple[int, str]]:
    """The inventory ends of a discovered link: its source interface, and
    its neighbor's when the neighbor resolved to an inventory host."""
    ends: list[tuple[int, str]] = []
    if link.get("source_host_id") is not None and str(link.get("source_interface") or "").strip():
        ends.append((int(link["source_host_id"]), str(link["source_interface"])))
    if link.get("target_host_id") and str(link.get("target_interface") or "").strip():
        ends.append((int(link["target_host_id"]), str(link["target_interface"])))
    return ends


def build_link_monitoring(
    links: list[dict],
    down: Iterable[tuple[int, str]],
    critical: Mapping[int, interface_rules.CriticalSet],
    interface_alerts: list[dict],
) -> list[dict[str, Any]]:
    """Per link with something to show: ``link_id``, ``down`` and
    ``down_interfaces`` (ends read down), ``critical`` and
    ``critical_interfaces``, and the open alerts of its ends' interfaces.
    ``down``: ``list_down_interfaces``; ``interface_alerts``:
    ``list_open_interface_alerts``."""
    down_keys = {_port_key(h, name) for h, name in down}
    alerts: dict[tuple[int, str], list[dict]] = {}
    for row in interface_alerts:
        port = interface_of_alert(str(row.get("dedup_key") or ""))
        if port is not None and port[0] == int(row["host_id"]):
            alerts.setdefault(_port_key(*port), []).append(row)
    result = []
    for link in links:
        entry: dict[str, Any] = {
            "link_id": link["id"],
            "down": False,
            "down_interfaces": [],
            "critical": False,
            "critical_interfaces": [],
            "alerts_open": 0,
            "alerts_open_worst": None,
            "alerts_acked": 0,
            "alerts_acked_worst": None,
        }
        for host_id, if_name in link_ends(link):
            key = _port_key(host_id, if_name)
            if key in down_keys:
                entry["down"] = True
                entry["down_interfaces"].append(if_name)
            crit = critical.get(host_id)
            if crit is not None and crit.is_critical(if_name):
                entry["critical"] = True
                entry["critical_interfaces"].append(if_name)
            for row in alerts.get(key, ()):
                add_alert_counts(entry, bool(row["held"]), str(row["severity"]), 1)
        if entry["down"] or entry["critical"] or entry["alerts_open"] or entry["alerts_acked"]:
            result.append(entry)
    return result


def build_entity_monitoring(states: list[dict], muted: Callable[[dict], Any]) -> list[dict[str, Any]]:
    """Per API-collected device down or degraded: its key, name, state,
    ``alerts_open`` (1 while its state alert is open) and ``muted``."""
    return [
        {
            "provider": str(row["provider"]),
            "org_ref": int(row["org_ref"]),
            "entity_id": str(row["entity_id"]),
            "name": str(row.get("name") or ""),
            "state": str(row["state"]),
            "alerts_open": 1 if row.get("alert_state") else 0,
            "muted": bool(muted(row)),
        }
        for row in states
        if row.get("entity_type") == "device" and row.get("state") in ENTITY_PROBLEM_STATES
    ]


async def monitoring_overlay(
    *,
    readable: frozenset[int] | None,
    group_scope: dict,
    link_visible: Callable[[dict], bool] | None,
) -> dict[str, Any]:
    """``{"hosts": {host_id: fields}, "links": [...], "entities": [...]}``
    for a caller who reads ``readable`` hosts (None: every host) and the
    links ``link_visible`` keeps (None: every link). ``group_scope``: the
    caller's ``group_filter`` (the names of hosts behind a root cause are
    those of its groups only)."""
    hosts = await (db.get_all_hosts(host_ids=readable) if readable is not None else db.get_all_hosts())
    reach_rows: list[dict] = [{"host_id": int(h["id"])} for h in hosts]
    await annotate_host_reachability(reach_rows, group_scope)
    host_fields = build_host_monitoring(
        hosts,
        {int(r["host_id"]): r for r in reach_rows},
        await db.count_open_alerts_by_host(),
        await db.get_active_alert_suppressions(),
        active_windows(await db.list_maintenance_windows()),
    )

    links = await db.get_topology_links()
    if link_visible is not None:
        links = [link for link in links if link_visible(link)]
    ends = {host_id for link in links for host_id, _name in link_ends(link)}
    link_fields = build_link_monitoring(
        links,
        await db.list_down_interfaces(ends),
        await critical_interface_sets(),
        await db.list_open_interface_alerts(INTERFACE_ALERT_METRICS) if ends else [],
    )

    entities: list[dict[str, Any]] = []
    if readable is None:
        states = await db.list_topology_entity_states(entity_type="device", states=ENTITY_PROBLEM_STATES)
        if states:
            mutes = await db.load_topology_mute_index()
            entities = build_entity_monitoring(states, mutes.match)
    return {"hosts": host_fields, "links": link_fields, "entities": entities}
