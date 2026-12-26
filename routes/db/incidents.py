"""Monitoring incidents: the alerts of one event grouped into one incident.

An incident (``monitoring_incidents``, migration 0206) holds the alerts of
one event, so a 50-alert outage is one line:

- the alerts of a down root cause and of the hosts behind it (a
  ``host_unreachable`` alert, a neighbor's interface or routing alert about
  the dead device): grouped whatever their time, under the root cause's
  site, or under the root cause itself when it has no site;
- the alerts of the hosts at one site raised within a time window of each
  other;
- the two alerts a correlation rule of the user names
  (``routes/db/correlation_rules.py``). A rule goes first: it brings the new
  alert to its partner's incident, or opens one, and gives it its title.

The rules that pick the root cause and the window live in
``netcontrol/incidents.py``; this module stores and reads. An alert joins
at most one incident, when it is created, and stays in it. An incident is
open while any of its alerts is not resolved (``close_finished_incidents``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.correlation_rules import alert_name_condition
from routes.db.inventory import group_ids_condition
from routes.db.scalars import fetch_scalar

__all__ = [
    "INCIDENT_STATES",
    "group_alert_into_incident",
    "close_finished_incidents",
    "list_incidents",
    "count_incidents",
    "get_incident",
    "delete_old_incidents",
]

# The states of an incident: open while any of its alerts is not resolved.
INCIDENT_STATES: tuple[str, ...] = ("open", "resolved")

# The first key of the advisory lock that serializes the grouping of one
# group key (the second is the key's hash): two alerts of one site raised at
# once open one incident, not two.
_GROUP_LOCK_SPACE = 20606
# A lock taken before that one: alone by an alert a correlation rule names
# (it may touch the alerts and incident of any key), shared by the others.
_RULE_LOCK_SPACE = 20607
# The most earlier alerts that one new alert's incident takes in.
_MAX_GATHER = 500
_SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _worse(a: str, b: str) -> str:
    return a if _SEVERITY_RANK.get(a, 1) >= _SEVERITY_RANK.get(b, 1) else b


def _title(root_hostname: str, site_name: str) -> str:
    """``core-sw-1 down at Branch 1``, ``core-sw-1 down`` or ``Alerts at Branch 1``."""
    if root_hostname:
        return f"{root_hostname} down at {site_name}" if site_name else f"{root_hostname} down"
    return f"Alerts at {site_name}" if site_name else "Related alerts"


async def _one(db, sql: str, params: tuple) -> dict | None:
    cursor = await db.execute(sql, params)
    return row_to_dict(await cursor.fetchone())


async def group_alert_into_incident(
    alert_id: int,
    *,
    root_host_id: int | None = None,
    window_minutes: int = 10,
    rules: Sequence[Mapping[str, Any]] = (),
) -> dict | None:
    """Group a new alert into an incident; returns ``{"incident_id",
    "opened", "alert_count", "title", "severity"}`` (an incident it joined:
    also ``previous_severity``, before the alert), or None when the alert
    is in none.

    ``root_host_id``: the down host the alert is behind or about (its own
    host for the root cause's ``host_down``), when there is one. The group
    is the site of the root cause, else of the alert's host
    (``site:<id>``); a root cause with no site groups on its own
    (``root:<id>``). An alert with no host, or with neither a site nor a
    root cause, is in no incident.

    The alert joins the group's open incident: any open one when it has a
    root cause, else one whose newest alert is less than ``window_minutes``
    old. With none, an incident opens when the alert has a root cause other
    than its own host, or when other open alerts of the group (not in an
    incident, raised less than ``window_minutes`` ago) are there to take in.

    ``rules``: the correlation rules that name the alert, in the order they
    are tried, each ``{"id", "title", "relation", "window_minutes",
    "partners": <names of the other alert>, "host_ids": <linked hosts>}``. The
    first with a partner (``_rule_partners``) decides: the alert joins its
    partner's open incident, else the root cause's, else a new one is opened
    with the partners. The incident takes the rule's title, unless an
    earlier rule named it. With no partner the grouping above applies.
    """
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            result = await _group_locked(db, int(alert_id), root_host_id, window_minutes, rules)
        # Also when nothing was written: ends the transaction and its lock.
        await db.commit()
        return result
    finally:
        await db.close()


async def _rule_partners(db, alert: Mapping[str, Any], rule: Mapping[str, Any]) -> list[dict]:
    """The alerts ``rule`` pairs a new alert with, raised at most its window
    apart, resolved since or not; those in an incident of this rule first,
    then those in another, then the rest, each newest first. An alert whose
    incident is over (every alert of it resolved) is none. ``replay`` in
    ``netcontrol/correlation_rules.py`` follows this: change both together."""
    relation = rule["relation"]
    if relation == "same_site":
        if alert.get("site_id") is None:
            return []
        where, params = "h.site_id = ?", (int(alert["site_id"]),)
    elif relation == "linked_devices":
        where, params = f"a.host_id IN ({','.join('?' * len(rule['host_ids']))})", tuple(rule["host_ids"])
        if not params:
            return []
    else:
        where, params = "a.host_id = ?", (int(alert["host_id"]),)
    named, name_params = alert_name_condition(rule["partners"])
    raised = datetime.strptime(str(alert["created_at"])[:19].replace("T", " "), _TIME_FORMAT)
    window = timedelta(minutes=int(rule["window_minutes"]))
    cursor = await db.execute(
        f"""SELECT a.id, a.severity, a.incident_id
            FROM monitoring_alerts a
            JOIN hosts h ON h.id = a.host_id
            LEFT JOIN alert_rules r ON r.id = a.rule_id
            LEFT JOIN monitoring_incidents i ON i.id = a.incident_id
            WHERE {where} AND {named} AND a.id <> ? AND a.created_at >= ? AND a.created_at <= ?
              AND (a.incident_id IS NULL OR (i.state = 'open' AND EXISTS (
                   SELECT 1 FROM monitoring_alerts m WHERE m.incident_id = a.incident_id AND m.state <> 'resolved')))
            ORDER BY CASE WHEN i.correlation_rule_id = ? THEN 0 WHEN i.id IS NOT NULL THEN 1 ELSE 2 END, a.id DESC
            LIMIT ?""",  # nosec B608 - fixed conditions, values bound
        (
            *params,
            *name_params,
            int(alert["id"]),
            (raised - window).strftime(_TIME_FORMAT),
            (raised + window).strftime(_TIME_FORMAT),
            int(rule["id"]),
            _MAX_GATHER,
        ),
    )
    return rows_to_list(await cursor.fetchall())


async def _group_locked(
    db, alert_id: int, root_host_id: int | None, window_minutes: int, rules: Sequence[Mapping[str, Any]]
) -> dict | None:
    """``group_alert_into_incident`` inside its transaction."""
    if rules:
        await db.execute("SELECT pg_advisory_xact_lock(?, 0)", (_RULE_LOCK_SPACE,))
    else:
        await db.execute("SELECT pg_advisory_xact_lock_shared(?, 0)", (_RULE_LOCK_SPACE,))
    alert = await _one(
        db,
        """SELECT a.id, a.host_id, a.severity, a.incident_id, a.created_at, h.site_id
           FROM monitoring_alerts a LEFT JOIN hosts h ON h.id = a.host_id
           WHERE a.id = ?""",
        (int(alert_id),),
    )
    if not alert or alert.get("incident_id") is not None or alert.get("host_id") is None:
        return None
    host_id = int(alert["host_id"])
    root = None
    if root_host_id is not None:
        root = await _one(db, "SELECT id, hostname, site_id FROM hosts WHERE id = ?", (int(root_host_id),))
    site_id = (root or alert).get("site_id")
    rule: Mapping[str, Any] | None = None
    partners: list[dict] = []
    for candidate in rules:
        if partners := await _rule_partners(db, alert, candidate):
            rule = candidate
            break
    # The incident of a partner, and the partners that are in none yet.
    partner_incident = next((int(p["incident_id"]) for p in partners if p.get("incident_id") is not None), None)
    loose = [p for p in partners if p.get("incident_id") is None]
    if rule is not None and root is None:
        key, cause = f"rule:{int(rule['id'])}", "rule"
        # Linked devices may be at two sites: that incident is at none.
        site_id = None if rule["relation"] == "linked_devices" else site_id
    elif site_id is not None:
        key, cause = f"site:{int(site_id)}", "site"
    elif root is not None:
        key, cause = f"root:{int(root['id'])}", "root_cause"
    else:
        return None
    await db.execute("SELECT pg_advisory_xact_lock(?, hashtext(?))", (_GROUP_LOCK_SPACE, key))
    severity = str(alert.get("severity") or "warning")
    window = str(max(1, int(window_minutes)))
    found = None
    columns = "id, severity, root_host_id, alert_count, title, correlation_rule_id"
    if partner_incident is not None:
        found = await _one(
            db,
            f"SELECT {columns} FROM monitoring_incidents WHERE id = ? AND state = 'open' FOR UPDATE",  # nosec B608 - fixed columns
            (partner_incident,),
        )
    if found is None and cause != "rule":
        # Also an incident of a rule that this root cause's alerts joined.
        found = await _one(
            db,
            f"""SELECT {columns} FROM monitoring_incidents
                WHERE state = 'open'
                  AND ((group_key = ? AND (? = 1 OR last_alert_at >= datetime('now', '-' || ? || ' minutes')))
                       OR root_host_id = ?)
                ORDER BY CASE WHEN group_key = ? THEN 0 ELSE 1 END, id DESC LIMIT 1 FOR UPDATE""",  # nosec B608 - fixed columns
            (key, 1 if root is not None else 0, window, int(root["id"]) if root is not None else None, key),
        )
    site_name = ""
    if site_id is not None:
        cursor = await db.execute("SELECT name FROM geo_sites WHERE id = ?", (int(site_id),))
        site_name = str(await fetch_scalar(cursor) or "")
    root_name = str(root.get("hostname") or "") if root is not None else ""
    if found is not None:
        incident_id = int(found["id"])
        new_severity = _worse(str(found.get("severity") or "warning"), severity)
        for row in loose:
            new_severity = _worse(new_severity, str(row.get("severity") or "warning"))
        title = str(found.get("title") or "")
        if found.get("correlation_rule_id") is None:  # else a rule's title stays
            if rule is not None:
                title = str(rule["title"])
            elif found.get("root_host_id") is None and root is not None:
                # A site's incident that learns its root cause is named after it.
                title = _title(root_name, site_name)
        alert_count = int(found.get("alert_count") or 0) + 1 + len(loose)
        await db.execute(
            """UPDATE monitoring_incidents
               SET alert_count = ?, last_alert_at = datetime('now'), severity = ?, title = ?,
                   root_host_id = COALESCE(root_host_id, ?),
                   correlation_rule_id = COALESCE(correlation_rule_id, ?)
               WHERE id = ?""",
            (
                alert_count,
                new_severity,
                title,
                int(root["id"]) if root is not None else None,
                int(rule["id"]) if rule is not None else None,
                incident_id,
            ),
        )
        await _put_in(db, incident_id, [int(alert_id), *(int(r["id"]) for r in loose)])
        return {
            "incident_id": incident_id,
            "opened": False,
            "alert_count": alert_count,
            "title": title,
            "severity": new_severity,
            "previous_severity": str(found.get("severity") or "warning"),
        }
    else:
        # What it takes in: a rule's partners, and the open alerts of the
        # site or root cause raised within the window.
        others = list(loose)
        if cause == "rule":
            member_sql, member_params = "", ()
        elif cause == "site":
            member_sql, member_params = "h.site_id = ?", (int(site_id),)  # type: ignore[arg-type]
        else:
            member_sql, member_params = "a.host_id = ?", (int(root["id"]),)  # type: ignore[index]
        if member_sql:
            cursor = await db.execute(
                f"""SELECT a.id, a.severity FROM monitoring_alerts a JOIN hosts h ON h.id = a.host_id
                    WHERE {member_sql} AND a.id <> ? AND a.state <> 'resolved' AND a.incident_id IS NULL
                      AND a.created_at >= datetime('now', '-' || ? || ' minutes')
                    ORDER BY a.id LIMIT ?""",  # nosec B608 - a fixed condition, values bound
                (*member_params, int(alert_id), window, _MAX_GATHER),
            )
            taken = {int(r["id"]) for r in others}
            others += [r for r in rows_to_list(await cursor.fetchall()) if int(r["id"]) not in taken]
        behind_root = root is not None and int(root["id"]) != host_id
        if not others and not behind_root:
            return None
        for row in others:
            severity = _worse(severity, str(row.get("severity") or "warning"))
        title = str(rule["title"]) if rule is not None else _title(root_name, site_name)
        cursor = await db.execute(
            """INSERT INTO monitoring_incidents
               (group_key, cause, site_id, root_host_id, title, severity, alert_count,
                correlation_rule_id, state, opened_at, last_alert_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', datetime('now'), datetime('now'))""",
            (
                key,
                cause,
                int(site_id) if site_id is not None else None,
                int(root["id"]) if root is not None else None,
                title,
                severity,
                len(others) + 1,
                int(rule["id"]) if rule is not None else None,
            ),
        )
        incident_id = int(cursor.lastrowid)
        ids = [int(alert_id), *(int(r["id"]) for r in others)]
        await _put_in(db, incident_id, ids)
        return {
            "incident_id": incident_id,
            "opened": True,
            "alert_count": len(ids),
            "title": title,
            "severity": severity,
        }


async def _put_in(db, incident_id: int, alert_ids: Sequence[int]) -> None:
    marks = ",".join("?" * len(alert_ids))
    await db.execute(
        f"UPDATE monitoring_alerts SET incident_id = ? WHERE id IN ({marks})",  # nosec B608 - placeholders only
        (int(incident_id), *alert_ids),
    )


async def close_finished_incidents() -> int:
    """Resolve the open incidents none of whose alerts is still open or
    acknowledged, at the time their last alert was resolved. Returns how
    many it resolved."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE monitoring_incidents
               SET state = 'resolved',
                   resolved_at = COALESCE(
                       (SELECT MAX(COALESCE(a.resolved_at, a.cleared_at, a.acknowledged_at, a.last_seen_at))
                        FROM monitoring_alerts a WHERE a.incident_id = monitoring_incidents.id),
                       datetime('now'))
               WHERE state = 'open'
                 AND NOT EXISTS (SELECT 1 FROM monitoring_alerts a
                                 WHERE a.incident_id = monitoring_incidents.id AND a.state <> 'resolved')"""
        )
        await db.commit()
        return int(cursor.rowcount or 0)
    finally:
        await db.close()


def _scope(group_ids: Iterable[int] | None) -> tuple[str, str, tuple[int, ...]]:
    """The object scope of an incident ``i``: it is listed when the caller
    may read the host of one of its alerts, and its counts are of those
    alerts. Returns the incident condition, the alert condition (over
    ``monitoring_alerts a`` joined to ``hosts h``) and their parameters."""
    if group_ids is None:
        return "", "", ()
    cond, params = group_ids_condition("h.group_id", group_ids)
    exists = f"EXISTS (SELECT 1 FROM monitoring_alerts a JOIN hosts h ON h.id = a.host_id WHERE a.incident_id = i.id AND {cond})"
    return exists, cond, params


def _select(alert_cond: str) -> str:
    where = f" AND {alert_cond}" if alert_cond else ""
    return f"""SELECT i.*, COALESCE(s.name, '') AS site_name, COALESCE(rh.hostname, '') AS root_hostname,
                      (SELECT COUNT(*) FROM monitoring_alerts a LEFT JOIN hosts h ON h.id = a.host_id
                       WHERE a.incident_id = i.id{where}) AS alerts,
                      (SELECT COUNT(*) FROM monitoring_alerts a LEFT JOIN hosts h ON h.id = a.host_id
                       WHERE a.incident_id = i.id AND a.state <> 'resolved'{where}) AS unresolved_alerts,
                      (SELECT COUNT(DISTINCT a.host_id) FROM monitoring_alerts a LEFT JOIN hosts h ON h.id = a.host_id
                       WHERE a.incident_id = i.id{where}) AS hosts
               FROM monitoring_incidents i
               LEFT JOIN geo_sites s ON s.id = i.site_id
               LEFT JOIN hosts rh ON rh.id = i.root_host_id"""  # nosec B608 - fixed conditions


def _where(state: str, group_ids: Iterable[int] | None) -> tuple[str, str, list[Any]]:
    """The WHERE of the list and its count, the alert condition, and the
    parameters in the order the list's SQL takes them."""
    if state and state not in INCIDENT_STATES:
        raise ValueError(f"unknown incident state {state!r}")
    exists, alert_cond, scope_params = _scope(group_ids)
    clauses: list[str] = []
    params: list[Any] = []
    if state:
        clauses.append("i.state = ?")
        params.append(state)
    if exists:
        clauses.append(exists)
        params.extend(scope_params)
    return (" AND ".join(clauses) or "1=1"), alert_cond, params


async def list_incidents(
    state: str = "",
    *,
    group_ids: Iterable[int] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Incidents, newest first (``state``: those in it). Each row carries
    ``site_name``, ``root_hostname`` and, over the alerts the caller may
    read (``group_ids``, object scope; None: all), ``alerts``,
    ``unresolved_alerts`` and ``hosts``."""
    where, alert_cond, params = _where(state, group_ids)
    scope_params = list(_scope(group_ids)[2])
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_select(alert_cond)} WHERE {where} ORDER BY i.id DESC LIMIT ? OFFSET ?",  # nosec B608 - fixed conditions
            (*scope_params * 3, *params, int(limit), int(offset)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_incidents(state: str = "", *, group_ids: Iterable[int] | None = None) -> int:
    """How many incidents ``list_incidents`` lists in all."""
    where, _alert_cond, params = _where(state, group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        sql = f"SELECT COUNT(*) FROM monitoring_incidents i WHERE {where}"  # nosec B608 - fixed conditions
        value = await fetch_scalar(await db.execute(sql, tuple(params)))
        return int(value or 0)
    finally:
        await db.close()


async def get_incident(incident_id: int, *, group_ids: Iterable[int] | None = None) -> dict | None:
    """One incident as ``list_incidents`` gives it; None when there is none
    or the caller may read none of its alerts."""
    exists, alert_cond, scope_params = _scope(group_ids)
    where = "i.id = ?" + (f" AND {exists}" if exists else "")
    db = await _dbcore.get_db(read_only=True)
    try:
        return await _one(
            db,
            f"{_select(alert_cond)} WHERE {where}",  # nosec B608 - fixed conditions
            (*scope_params * 3, int(incident_id), *scope_params),
        )
    finally:
        await db.close()


async def delete_old_incidents(retention_days: int) -> int:
    """Delete the incidents resolved more than ``retention_days`` ago (their
    alerts, if any are left, keep no incident)."""
    return await _dbcore.chunked_delete(
        "monitoring_incidents",
        "state = 'resolved' AND resolved_at < datetime('now', '-' || ? || ' days')",
        (retention_days,),
    )
