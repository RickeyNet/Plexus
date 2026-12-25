"""Correlation rules: which two alerts a user wants in one incident.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

Table (migration 0244): ``incident_correlation_rules``. ``alert_a`` and
``alert_b`` each name an alert (its metric, its type or the name of its
alert rule, any case), ``relation`` is one of ``CORRELATION_RELATIONS`` and
``title`` is what the incident is called. A rule that is turned off
(``enabled`` 0) is kept and groups nothing. Checking a rule and replaying it:
``netcontrol/correlation_rules.py``; grouping by it:
``routes/db/incidents.py``, which notes the rule on the incident
(``correlation_rule_id``, no foreign key: an incident keeps the title a rule
gave it when that rule is deleted).

Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text.
"""

from __future__ import annotations

from collections.abc import Collection

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list

__all__ = [
    "CORRELATION_RELATIONS",
    "create_correlation_rule",
    "delete_correlation_rule",
    "get_correlation_rule",
    "list_correlation_rule_alerts",
    "list_correlation_rules",
    "set_correlation_rule_enabled",
    "update_correlation_rule",
]

# How the devices of the two alerts are related: the same one, two joined by
# a neighbor link, or two (or one) at the same site.
CORRELATION_RELATIONS: tuple[str, ...] = ("same_device", "linked_devices", "same_site")

_COLUMNS = "id, title, alert_a, alert_b, relation, window_minutes, enabled, created_by, created_at, updated_at"


def alert_name_condition(names: Collection[str]) -> tuple[str, tuple[str, ...]]:
    """The SQL condition (and its parameters) that keeps the alerts which go
    by one of ``names`` (lower case, at least one), over ``monitoring_alerts
    a`` LEFT JOINed to ``alert_rules r``: the metric, the type or the alert
    rule's name, as ``netcontrol.routes.running_checks.alert_names``."""
    marks = ", ".join("?" for _ in names)
    fields = (
        "LOWER(a.metric)",
        "LOWER(a.alert_type)",
        "LOWER(TRIM(REGEXP_REPLACE(COALESCE(r.name, ''), '[[:space:]]+', ' ', 'g')))",
    )
    return "(" + " OR ".join(f"{field} IN ({marks})" for field in fields) + ")", tuple(names) * len(fields)


async def _one(sql: str, params: tuple, *, write: bool = False) -> dict | None:
    db = await _dbcore.get_db(read_only=not write)
    try:
        cursor = await db.execute(sql, params)
        row = row_to_dict(await cursor.fetchone())
        if write:
            await db.commit()
        return row
    finally:
        await db.close()


async def create_correlation_rule(
    *, title: str, alert_a: str, alert_b: str, relation: str, window_minutes: int, created_by: str = ""
) -> dict:
    """Store a rule, turned on. Its fields are checked by the caller
    (``netcontrol.correlation_rules.clean_rule``)."""
    row = await _one(
        f"""INSERT INTO incident_correlation_rules
            (title, alert_a, alert_b, relation, window_minutes, created_by)
            VALUES (?, ?, ?, ?, ?, ?) RETURNING {_COLUMNS}""",  # nosec B608 - fixed columns
        (title, alert_a, alert_b, relation, int(window_minutes), created_by),
        write=True,
    )
    assert row is not None  # nosec B101 - an INSERT ... RETURNING returns its row
    return row


async def update_correlation_rule(
    rule_id: int, *, title: str, alert_a: str, alert_b: str, relation: str, window_minutes: int
) -> dict | None:
    """Replace what a rule says; it keeps its id and author and stays on or
    off. Incidents it already made stay as they are. None when it is gone."""
    return await _one(
        f"""UPDATE incident_correlation_rules
            SET title = ?, alert_a = ?, alert_b = ?, relation = ?, window_minutes = ?, updated_at = datetime('now')
            WHERE id = ? RETURNING {_COLUMNS}""",  # nosec B608 - fixed columns
        (title, alert_a, alert_b, relation, int(window_minutes), int(rule_id)),
        write=True,
    )


async def set_correlation_rule_enabled(rule_id: int, enabled: bool) -> dict | None:
    """Turn a rule on or off. None when it is gone."""
    return await _one(
        f"""UPDATE incident_correlation_rules SET enabled = ?, updated_at = datetime('now')
            WHERE id = ? RETURNING {_COLUMNS}""",  # nosec B608 - fixed columns
        (1 if enabled else 0, int(rule_id)),
        write=True,
    )


async def get_correlation_rule(rule_id: int) -> dict | None:
    return await _one(
        f"SELECT {_COLUMNS} FROM incident_correlation_rules WHERE id = ?",  # nosec B608 - fixed columns
        (int(rule_id),),
    )


async def list_correlation_rules(*, enabled_only: bool = False) -> list[dict]:
    """The rules, oldest first: the order they are tried in."""
    where = "WHERE enabled = 1" if enabled_only else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_COLUMNS} FROM incident_correlation_rules {where} ORDER BY id"  # nosec B608 - fixed columns
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_correlation_rule(rule_id: int) -> dict | None:
    """Delete a rule and return it, or None when it was gone. Its incidents
    keep their alerts and title."""
    return await _one(
        f"DELETE FROM incident_correlation_rules WHERE id = ? RETURNING {_COLUMNS}",  # nosec B608 - fixed columns
        (int(rule_id),),
        write=True,
    )


async def list_correlation_rule_alerts(names: Collection[str], *, days: int, limit: int) -> list[dict]:
    """The alerts on inventory hosts raised in the last ``days`` that go by
    one of ``names`` (lower case), newest first, at most ``limit``: what a
    rule is replayed on. ``ended_at``: when a resolved one was resolved (None:
    not resolved)."""
    if not names:
        return []
    named, params = alert_name_condition(names)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT a.id, a.host_id, h.hostname, h.site_id, a.metric, a.alert_type,
                       COALESCE(r.name, '') AS rule_name, a.message, a.severity, a.created_at, a.incident_id,
                       CASE WHEN a.state = 'resolved' THEN
                           COALESCE(a.resolved_at, a.cleared_at, a.acknowledged_at, a.last_seen_at)
                       END AS ended_at
                FROM monitoring_alerts a
                JOIN hosts h ON h.id = a.host_id
                LEFT JOIN alert_rules r ON r.id = a.rule_id
                WHERE a.created_at >= datetime('now', '-' || ? || ' days') AND {named}
                ORDER BY a.created_at DESC, a.id DESC LIMIT ?""",  # nosec B608 - fixed fields, values bound
            (str(int(days)), *params, int(limit)),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
