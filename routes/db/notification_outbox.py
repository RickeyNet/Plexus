"""The stored outbox of notification channel notices (migration 0197).

``netcontrol.routes.notification_channels`` adds one row per notice and
channel when an alert is raised, resolved or escalated, and each channel's
sender claims rows from it: highest ``severity_rank`` first, then oldest, a
retry only once its ``next_attempt_at`` has come. A claim is a lease
(``claimed_by``, ``claimed_until``): two app processes never send the same
row, and a row a stopped process held is sent by the next one once the
lease ends. A row is deleted when it is sent, given up on or dropped.

A notice that is not an alert's (a job schedule's run,
``routes/db/job_schedules.py``) is stored through
``insert_notification_outbox_rows`` in its owner's transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list

__all__ = [
    "add_notification_outbox",
    "claim_notification_outbox",
    "count_notification_outbox",
    "delete_notification_outbox",
    "drop_notification_outbox_channels",
    "insert_notification_outbox_rows",
    "release_notification_outbox",
    "retry_notification_outbox",
]

# A row is free when nobody holds it or its holder's lease has run out.
_FREE = "(claimed_until IS NULL OR claimed_until < NOW())"


async def insert_notification_outbox_rows(db, entries: Sequence[tuple[str, int, int]], payload: str) -> list[dict]:
    """``add_notification_outbox`` on the caller's connection ``db``, inside
    the caller's transaction: the rows are stored with whatever else that
    transaction writes, or not at all. The caller commits."""
    dropped: list[dict] = []
    for channel_id, rank, _size in entries:
        await db.execute(
            "INSERT INTO notification_outbox (channel_id, severity_rank, payload) VALUES (?, ?, ?)",
            (str(channel_id), int(rank), payload),
        )
    for channel_id, _rank, size in entries:
        cursor = await db.execute(
            f"""DELETE FROM notification_outbox
               WHERE id IN (
                   SELECT id FROM notification_outbox
                   WHERE channel_id = ? AND {_FREE}
                   ORDER BY severity_rank, id
                   LIMIT GREATEST((SELECT COUNT(*) FROM notification_outbox WHERE channel_id = ?) - ?, 0)
                   FOR UPDATE SKIP LOCKED
               )
               RETURNING channel_id, payload""",  # nosec B608 - _FREE is a constant
            (str(channel_id), str(channel_id), max(1, int(size))),
        )
        dropped.extend(rows_to_list(await cursor.fetchall()))
    return dropped


async def add_notification_outbox(entries: Sequence[tuple[str, int, int]], payload: str) -> list[dict]:
    """Store one notice (``payload``, JSON text) for each ``(channel_id,
    severity_rank, queue_size)`` of ``entries`` in one transaction. A channel
    left holding more than ``queue_size`` rows drops its lowest-ranked free
    rows, oldest first (the new notice itself when it ranks lowest). Returns
    the dropped rows: ``channel_id``, ``payload``."""
    if not entries:
        return []
    db = await _dbcore.get_db()
    try:
        dropped = await insert_notification_outbox_rows(db, entries, payload)
        await db.commit()
    finally:
        await db.close()
    return dropped


async def claim_notification_outbox(channel_id: str, limit: int, owner: str, lease_seconds: float) -> list[dict]:
    """Claim up to ``limit`` free rows of a channel that are due, highest
    severity first, then oldest, for ``lease_seconds``. Returns ``id``,
    ``payload`` and ``attempts`` (tries made before this one)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE notification_outbox
               SET claimed_by = ?, claimed_until = NOW() + make_interval(secs => ?)
               WHERE id IN (
                   SELECT id FROM notification_outbox
                   WHERE channel_id = ? AND next_attempt_at <= NOW() AND {_FREE}
                   ORDER BY severity_rank DESC, id
                   LIMIT ?
                   FOR UPDATE SKIP LOCKED
               )
               RETURNING id, severity_rank, payload, attempts""",  # nosec B608 - _FREE is a constant
            (str(owner), float(lease_seconds), str(channel_id), max(1, int(limit))),
        )
        rows = rows_to_list(await cursor.fetchall())
        await db.commit()
    finally:
        await db.close()
    rows.sort(key=lambda r: (-int(r["severity_rank"]), int(r["id"])))
    return rows


async def delete_notification_outbox(row_id: int) -> None:
    """Remove a row that was sent or given up on."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM notification_outbox WHERE id = ?", (int(row_id),))
        await db.commit()
    finally:
        await db.close()


async def retry_notification_outbox(row_id: int, attempts: int, delay_seconds: float, error: str) -> None:
    """Free a row whose send failed, to be claimed again in ``delay_seconds``
    with ``attempts`` tries made."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """UPDATE notification_outbox
               SET attempts = ?, last_error = ?, claimed_by = '', claimed_until = NULL,
                   next_attempt_at = NOW() + make_interval(secs => ?)
               WHERE id = ?""",
            (int(attempts), error[:500], float(delay_seconds), int(row_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def release_notification_outbox(owner: str, channel_id: str | None = None) -> None:
    """Free the rows ``owner`` holds (of one channel, or all): a sender that
    stops hands its unsent notices to the next one at once."""
    db = await _dbcore.get_db()
    try:
        if channel_id is None:
            await db.execute(
                "UPDATE notification_outbox SET claimed_by = '', claimed_until = NULL WHERE claimed_by = ?",
                (str(owner),),
            )
        else:
            await db.execute(
                """UPDATE notification_outbox SET claimed_by = '', claimed_until = NULL
                   WHERE claimed_by = ? AND channel_id = ?""",
                (str(owner), str(channel_id)),
            )
        await db.commit()
    finally:
        await db.close()


async def drop_notification_outbox_channels(keep_ids: Iterable[str]) -> list[dict]:
    """Delete the rows of every channel not in ``keep_ids`` (a removed
    channel). Returns them: ``channel_id``, ``payload``."""
    keep = sorted({str(c) for c in keep_ids})
    db = await _dbcore.get_db()
    try:
        if keep:
            marks = ", ".join("?" for _ in keep)
            cursor = await db.execute(
                f"DELETE FROM notification_outbox WHERE channel_id NOT IN ({marks}) RETURNING channel_id, payload",  # nosec B608 - placeholders only
                tuple(keep),
            )
        else:
            cursor = await db.execute("DELETE FROM notification_outbox RETURNING channel_id, payload")
        rows = rows_to_list(await cursor.fetchall())
        await db.commit()
    finally:
        await db.close()
    return rows


async def count_notification_outbox(channel_id: str) -> int:
    """The rows a channel has waiting, in flight included (sent ones are gone)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT COUNT(*) AS n FROM notification_outbox WHERE channel_id = ?", (str(channel_id),)
        )
        row = row_to_dict(await cursor.fetchone())
        return int(row["n"]) if row else 0
    finally:
        await db.close()
