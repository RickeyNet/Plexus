"""One incident for one event: the alerts of one outage on one line.

When a site's WAN fails, a core switch dies or the power goes, many
devices raise alerts at once. Each new alert is grouped
(``group_new_alert``, registered with ``db.set_alert_grouping_hook``) into
an incident (``routes/db/incidents.py``) by:

- **root cause**: a down host's ``host_down`` alert, the
  ``host_unreachable`` alerts of the hosts behind it (``root_host_id`` from
  ``_evaluate_host_reachability``), and a neighbor's interface or routing
  alert about it (``neighbor_alerts.subjects``, when the host it names has
  an open ``host_down`` alert) share one incident, whenever they come;
- **site and time window**: the alerts of the hosts at one site raised
  within ``incident_window_minutes`` of each other share one.

A **correlation rule** of the user (``netcontrol.correlation_rules``) goes
before both: alert A and alert B, raised within its minutes on the same
device, on linked devices or at the same site, share one incident under the
rule's title. With no rule, or no partner, the grouping is as above.

An incident opens with its second alert, or with the first alert behind a
down root cause. Its notice (``event: incident``) replaces the notice of
the alert that opened it; an alert that joins an open incident sends no
notice of its own unless it is worse than the incident was, or it is the
down alert that follows flapping (``own_notice``). Settings >
Monitoring: ``incidents_enabled``, ``incident_window_minutes``.
"""

from __future__ import annotations

import logging
from typing import Any

import routes.database as db

from netcontrol import correlation_rules, host_reachability, neighbor_alerts
from netcontrol.routes import state

LOGGER = logging.getLogger(__name__)

NOTICE_EVENT = "incident"
_SEVERITY_RANK = state.ALERT_SEVERITY_RANK


def enabled() -> bool:
    return bool(state.MONITORING_CONFIG.get("incidents_enabled", state.MONITORING_DEFAULTS["incidents_enabled"]))


def window_minutes() -> int:
    value = state.MONITORING_CONFIG.get("incident_window_minutes", state.MONITORING_DEFAULTS["incident_window_minutes"])
    return max(1, int(value)) if isinstance(value, (int, float, str)) and str(value).strip() else 1


def incident_path(incident_id: int) -> str:
    """The in-app path of an incident's page."""
    return f"/monitoring/incidents/{int(incident_id)}"


async def _down_subject(alert: dict) -> int | None:
    """The host a neighbor alert is about that has an open ``host_down``
    alert (the lowest id of several), or None."""
    about = await neighbor_alerts.subjects(alert)
    if not about:
        return None
    rows = await db.list_open_monitoring_alerts_by_metric((host_reachability.METRIC_DOWN,), include_held=True)
    down = sorted(int(r["host_id"]) for r in rows if r.get("host_id") is not None and int(r["host_id"]) in about)
    return down[0] if down else None


async def _rules_for(alert: dict) -> list[dict[str, Any]]:
    """The correlation rules that name a new alert, oldest first, as
    ``db.group_alert_into_incident`` takes them."""
    rules = await db.list_correlation_rules(enabled_only=True)
    if not rules:
        return []
    # Imported here: that module imports the monitoring routes, which import this one.
    from netcontrol.routes.running_checks import alert_names

    names = await alert_names(alert)
    host_id = int(alert["host_id"])
    linked: list[int] | None = None
    found = []
    for rule in rules:
        partners = correlation_rules.partner_names(rule, names)
        if not partners:
            continue
        if rule["relation"] == "linked_devices" and linked is None:
            pairs = await db.get_topology_host_pairs(host_reachability.LINK_PROTOCOLS, host_id)
            linked = sorted(host_reachability.neighbor_map(pairs).get(host_id, set()))
        found.append({**rule, "partners": sorted(partners), "host_ids": linked or []})
    return found


def incident_notice(alert: dict, grouped: dict) -> dict[str, Any]:
    """The notice of a new incident, on the alert that opened it: the
    channels that alert goes to hear one notice for the incident."""
    count = int(grouped.get("alert_count") or 1)
    title = str(grouped.get("title") or "Related alerts")
    path = incident_path(int(grouped["incident_id"]))
    return {
        **alert,
        "event": NOTICE_EVENT,
        "incident_id": int(grouped["incident_id"]),
        "incident_title": title,
        "incident_alerts": count,
        "incident_path": path,
        "hostname": title,
        "metric": "incident",
        "severity": str(grouped.get("severity") or alert.get("severity") or "warning"),
        "message": (
            f"Incident {grouped['incident_id']}: {title}, {count} alert{'s' if count != 1 else ''} so far "
            f"(newest: {alert.get('hostname') or 'a device'}: {alert.get('message') or alert.get('metric')}). "
            f"Further alerts of this event join the incident without a notice of their own: {path}"
        ),
    }


async def group_new_alert(alert: dict, root_host_id: int | None = None) -> dict | None:
    """The grouping hook (``db.set_alert_grouping_hook``) for one new
    alert's event: groups it into an incident and returns ``{"quiet",
    "notice"}`` (``create_monitoring_alert``), or None when it is in none
    or incidents are off."""
    if not enabled() or alert.get("host_id") is None or alert.get("alert_id") is None:
        return None
    if root_host_id is None and neighbor_alerts.is_neighbor_alert(alert):
        root_host_id = await _down_subject(alert)
    grouped = await db.group_alert_into_incident(
        int(alert["alert_id"]),
        root_host_id=root_host_id,
        window_minutes=window_minutes(),
        rules=await _rules_for(alert),
    )
    if grouped is None:
        return None
    if grouped["opened"]:
        return {"quiet": True, "notice": incident_notice(alert, grouped)}
    # Joined: quiet unless the alert is worse than the incident was.
    before = _SEVERITY_RANK.get(str(grouped.get("previous_severity") or "warning"), 1)
    worse = _SEVERITY_RANK.get(str(alert.get("severity") or "warning"), 1) > before
    return {"quiet": not worse, "notice": None}


async def close_finished() -> int:
    """Resolve the incidents whose alerts are all resolved (the escalation
    pass runs it). Never raises."""
    try:
        return await db.close_finished_incidents()
    except Exception as exc:  # noqa: BLE001 - a background pass must keep going
        LOGGER.warning("incidents: closing finished incidents failed: %s", type(exc).__name__)
        return 0
