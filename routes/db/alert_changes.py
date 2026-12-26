"""Undo of a bulk acknowledge or resolve of alerts.

``alert_bulk_changes`` is one "acknowledge all" or "resolve all" (migration
0250) and ``alert_bulk_change_items`` each alert it changed, with what it was
before and what the change made it. An undo restores only the alerts that
still are what the change made them, then drops their items.

``routes.db.monitoring`` records through this module, so what this module
takes from it is imported inside the functions.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import routes.database as _dbcore
from routes.database import _is_unique_violation, rows_to_list

__all__ = ["get_alert_bulk_changes", "undo_alert_bulk_change"]

# How many changes are kept for undo; older ones are dropped.
_CHANGES_KEPT = 20
# Ids per statement, under the driver's limit of bound values.
_IDS_PER_STATEMENT = 10_000

# The columns an acknowledge or resolve writes. ``new_*`` of the item keeps
# what the change wrote (all but ``acknowledged`` and ``cleared_at``).
_PREVIOUS = (
    "state",
    "acknowledged",
    "acknowledged_by",
    "acknowledged_at",
    "ack_expires_at",
    "resolved_at",
    "resolved_by",
    "cleared_at",
)
_COMPARED = ("state", "acknowledged_by", "acknowledged_at", "ack_expires_at", "resolved_at", "resolved_by")

# Alert ``a`` is still what change ``c`` (item ``i``) made it: nothing wrote it
# since, its source did not clear it, its rule is still there, its key was not
# raised again, and reopening it would not be a second open alert of its key.
# Each key lookup names ``acknowledged`` so that it uses a partial index.
_UNDOABLE_SQL = " AND ".join(
    [f"a.{col} IS NOT DISTINCT FROM i.new_{col}" for col in _COMPARED]
    + [
        "i.closed_since = 0",
        "a.rule_id IS NOT DISTINCT FROM i.rule_id",
        "NOT EXISTS (SELECT 1 FROM monitoring_alerts b WHERE b.dedup_key = a.dedup_key"
        " AND b.acknowledged = 1 AND b.id > c.newest_alert_id AND a.dedup_key <> '')",
        "NOT EXISTS (SELECT 1 FROM monitoring_alerts b WHERE b.dedup_key = a.dedup_key"
        " AND b.acknowledged = 0 AND b.id <> a.id"
        " AND (i.prev_state = 'open' OR b.id > c.newest_alert_id))",
    ]
)
_FROM_SQL = """alert_bulk_change_items i
    JOIN alert_bulk_changes c ON c.id = i.change_id
    JOIN monitoring_alerts a ON a.id = i.alert_id
    LEFT JOIN hosts h ON h.id = a.host_id"""


async def record_bulk_change(
    db, action: str, created_by: str, *, matching: str, params: Iterable[Any], set_sql: str, set_params: Iterable[Any]
) -> tuple[int, int | None]:
    """Apply ``set_sql`` to the alerts matching ``matching`` (a condition on
    ``monitoring_alerts``) and keep what each was, on the caller's
    transaction. Returns how many changed and the change's id (None: none).
    Both fragments are fixed SQL of the caller, with ``?`` placeholders."""
    cursor = await db.execute(
        """INSERT INTO alert_bulk_changes (action, created_by, newest_alert_id)
           SELECT ?, ?, COALESCE(MAX(id), 0) FROM monitoring_alerts RETURNING id""",
        (action, created_by),
    )
    change_id = int((await cursor.fetchone())["id"])
    # The rows are locked as they are read, so what is kept is what is replaced.
    cursor = await db.execute(
        f"""INSERT INTO alert_bulk_change_items (change_id, alert_id, rule_id, {", ".join(f"prev_{c}" for c in _PREVIOUS)})
            SELECT CAST(? AS BIGINT), id, rule_id, {", ".join(_PREVIOUS)} FROM monitoring_alerts
            WHERE {matching} FOR UPDATE""",  # nosec B608 - fixed clauses, placeholders only
        (change_id, *params),
    )
    count = int(cursor.rowcount or 0)
    if not count:
        await db.execute("DELETE FROM alert_bulk_changes WHERE id = ?", (change_id,))
        return 0, None
    await db.execute(
        f"""UPDATE monitoring_alerts SET {set_sql}
            WHERE id IN (SELECT alert_id FROM alert_bulk_change_items WHERE change_id = ?)""",  # nosec B608 - as above
        (*set_params, change_id),
    )
    await db.execute(
        f"""UPDATE alert_bulk_change_items SET {", ".join(f"new_{c} = a.{c}" for c in _COMPARED)}
            FROM monitoring_alerts a
            WHERE a.id = alert_bulk_change_items.alert_id AND alert_bulk_change_items.change_id = ?""",  # nosec B608 - fixed columns
        (change_id,),
    )
    await db.execute(
        "DELETE FROM alert_bulk_changes WHERE id NOT IN "
        "(SELECT id FROM alert_bulk_changes ORDER BY id DESC LIMIT ?)",
        (_CHANGES_KEPT,),
    )
    return count, change_id


async def mark_closed_since(db, where: str, params: Iterable[Any]) -> None:
    """A source closes the alerts matching ``where``: those of them already
    resolved (by a bulk change, say) are not written, so note it on their
    items, and an undo leaves them resolved. On the caller's transaction."""
    await db.execute(
        f"""UPDATE alert_bulk_change_items SET closed_since = 1
            WHERE closed_since = 0 AND alert_id IN (
                SELECT id FROM monitoring_alerts
                WHERE acknowledged = 1 AND state = 'resolved' AND ({where}))""",  # nosec B608 - a caller's fixed clauses
        tuple(params),
    )


async def get_alert_bulk_changes(*, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The bulk changes that can still be undone by a caller who may change
    the hosts of ``group_ids`` (None: every alert), newest first. Each has
    ``id``, ``action``, ``created_by``, ``created_at`` and, of its alerts not
    yet undone: ``alerts`` (an undo would restore them), ``skipped`` (the
    caller may not) and ``changed_since``."""
    from routes.db.monitoring import _alert_scope_condition

    scope_sql, scope_params = _alert_scope_condition(group_ids)
    may = scope_sql or "1 = 1"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT t.id, t.action, t.created_by, t.created_at,
                       SUM(CASE WHEN t.may = 1 AND t.undoable = 1 THEN 1 ELSE 0 END) AS alerts,
                       SUM(CASE WHEN t.may = 0 THEN 1 ELSE 0 END) AS skipped,
                       SUM(CASE WHEN t.may = 1 AND t.undoable = 0 THEN 1 ELSE 0 END) AS changed_since
                FROM (SELECT c.id, c.action, c.created_by, c.created_at,
                             CASE WHEN {may} THEN 1 ELSE 0 END AS may,
                             CASE WHEN {_UNDOABLE_SQL} THEN 1 ELSE 0 END AS undoable
                      FROM {_FROM_SQL}) AS t
                GROUP BY t.id, t.action, t.created_by, t.created_at
                ORDER BY t.id DESC""",  # nosec B608 - fixed clauses, placeholders only
            scope_params,
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        for key in ("alerts", "skipped", "changed_since"):
            row[key] = int(row[key])
    return [row for row in rows if row["alerts"]]


async def undo_alert_bulk_change(change_id: int, *, group_ids: Iterable[int] | None = None) -> dict | None:
    """Give the alerts of one bulk change the state they had before it, for
    those the caller may change (``group_ids`` as ``get_alert_bulk_changes``)
    and nothing changed since. No notice is sent, and escalation steps that
    fell due meanwhile are not sent for the alerts that open again. Returns
    ``restored``, ``skipped``, ``changed_since`` and ``action``; None for an
    unknown change or one with no alert the caller may change."""
    scope = None if group_ids is None else list(group_ids)
    for attempt in range(3):
        try:
            return await _undo(change_id, scope)
        except Exception as exc:
            # A source opened a key again while this ran: the next try leaves it.
            if attempt == 2 or not _is_unique_violation(exc):
                raise
    return None


async def _undo(change_id: int, group_ids: list[int] | None) -> dict | None:
    from routes.db.monitoring import _alert_scope_condition

    scope_sql, scope_params = _alert_scope_condition(group_ids)
    may = f" AND {scope_sql}" if scope_sql else ""
    db = await _dbcore.get_db()
    try:
        # A write first: it opens the transaction that holds the row locks
        # below, and two undos of one change take turns.
        await db.execute("UPDATE alert_bulk_changes SET action = action WHERE id = ?", (int(change_id),))
        cursor = await db.execute(
            f"""SELECT c.action, COUNT(*) AS total,
                       SUM(CASE WHEN {scope_sql or "1 = 1"} THEN 1 ELSE 0 END) AS may
                FROM {_FROM_SQL} WHERE i.change_id = ? GROUP BY c.action""",  # nosec B608 - fixed clauses, placeholders only
            (*scope_params, int(change_id)),
        )
        head = await cursor.fetchone()
        if head is None or not int(head["may"]):
            return None
        action, total, allowed = head["action"], int(head["total"]), int(head["may"])
        cursor = await db.execute(
            f"""SELECT a.id FROM {_FROM_SQL}
                WHERE i.change_id = ?{may} AND {_UNDOABLE_SQL}
                ORDER BY a.id FOR UPDATE OF a""",  # nosec B608 - fixed clauses, placeholders only
            (int(change_id), *scope_params),
        )
        ids = [int(row["id"]) for row in await cursor.fetchall()]
        restore = ", ".join(f"{col} = i.prev_{col}" for col in _PREVIOUS)
        for start in range(0, len(ids), _IDS_PER_STATEMENT):
            chunk = ids[start : start + _IDS_PER_STATEMENT]
            marks = ", ".join("?" for _ in chunk)
            await db.execute(
                f"""UPDATE monitoring_alerts SET {restore},
                        notices_quiet_before = CASE WHEN i.prev_state = 'open' THEN datetime('now')
                                                    ELSE notices_quiet_before END
                    FROM alert_bulk_change_items i
                    WHERE i.change_id = ? AND i.alert_id = monitoring_alerts.id
                      AND monitoring_alerts.id IN ({marks})""",  # nosec B608 - fixed columns, placeholders only
                (int(change_id), *chunk),
            )
            # An incident that resolved with these alerts is open again.
            await db.execute(
                f"""UPDATE monitoring_incidents SET state = 'open', resolved_at = NULL
                    WHERE state = 'resolved' AND id IN (
                        SELECT incident_id FROM monitoring_alerts
                        WHERE id IN ({marks}) AND state <> 'resolved' AND incident_id IS NOT NULL)""",  # nosec B608 - as above
                tuple(chunk),
            )
            await db.execute(
                f"DELETE FROM alert_bulk_change_items WHERE change_id = ? AND alert_id IN ({marks})",  # nosec B608 - as above
                (int(change_id), *chunk),
            )
        await db.execute(
            "DELETE FROM alert_bulk_changes WHERE id = ? AND NOT EXISTS "
            "(SELECT 1 FROM alert_bulk_change_items WHERE change_id = ?)",
            (int(change_id), int(change_id)),
        )
        await db.commit()
        return {
            "action": action,
            "restored": len(ids),
            "skipped": total - allowed,
            "changed_since": allowed - len(ids),
        }
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
