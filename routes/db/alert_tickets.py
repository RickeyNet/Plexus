"""The tickets ticketing notification channels open for alerts (migration 0208).

``netcontrol.alert_tickets`` keeps here the ServiceNow incident or Jira issue
a channel opened for an alert (one per alert and channel), so the alert's
later notices update and close that ticket, and the inbound acknowledge /
resolve route (``netcontrol.routes.alert_inbound``) finds the alert a
ticketing system's message names.
"""

from __future__ import annotations

import routes.database as _dbcore
from routes.database import row_to_dict

__all__ = [
    "find_alert_ticket",
    "get_alert_ticket",
    "get_unresolved_alert_by_dedup_key",
    "save_alert_ticket",
    "set_alert_ticket_status",
]

# The states a ticket is kept in.
TICKET_STATUSES = ("open", "closed")


async def get_alert_ticket(alert_id: int, channel_id: str) -> dict | None:
    """The ticket ``channel_id`` opened for the alert, or None."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM alert_external_tickets WHERE alert_id = ? AND channel_id = ?",
            (int(alert_id), str(channel_id)),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def save_alert_ticket(alert_id: int, channel_id: str, provider: str, external_id: str, external_key: str) -> None:
    """Keep the ticket ``channel_id`` opened for the alert (``external_id``:
    the ticketing system's id, ``external_key``: the number people read);
    a second one for the same alert and channel replaces the first."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO alert_external_tickets (alert_id, channel_id, provider, external_id, external_key)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (alert_id, channel_id) DO UPDATE SET
                   provider = excluded.provider, external_id = excluded.external_id,
                   external_key = excluded.external_key, status = 'open', updated_at = datetime('now')""",
            (int(alert_id), str(channel_id), str(provider), str(external_id)[:200], str(external_key)[:200]),
        )
        await db.commit()
    finally:
        await db.close()


async def set_alert_ticket_status(ticket_id: int, status: str) -> None:
    """Mark a kept ticket ``open`` or ``closed``."""
    if status not in TICKET_STATUSES:
        raise ValueError(f"unknown ticket status: {status}")
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE alert_external_tickets SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (status, int(ticket_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def find_alert_ticket(provider: str, channel_ids: list[str], reference: str) -> dict | None:
    """The newest kept ticket of ``provider`` opened by one of ``channel_ids``
    whose id or number is ``reference``, or None."""
    if not reference or not channel_ids:
        return None
    placeholders = ",".join("?" for _ in channel_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT * FROM alert_external_tickets
               WHERE provider = ? AND channel_id IN ({placeholders})
                 AND (external_id = ? OR external_key = ?)
               ORDER BY id DESC LIMIT 1""",  # nosec B608 - placeholders only
            (str(provider), *[str(c) for c in channel_ids], str(reference), str(reference)),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def get_unresolved_alert_by_dedup_key(dedup_key: str) -> dict | None:
    """The newest open or acknowledged alert of ``dedup_key`` (``id``,
    ``state``), or None."""
    if not dedup_key:
        return None
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, state FROM monitoring_alerts
               WHERE dedup_key = ? AND state <> 'resolved'
               ORDER BY id DESC LIMIT 1""",
            (str(dedup_key),),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()
