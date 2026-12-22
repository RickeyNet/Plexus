"""
Migration 0205: the alert lifecycle - open, acknowledged and resolved as
distinct states, an owner, an acknowledgement that expires, and notes.

``monitoring_alerts`` gains:

- ``state``: ``open``, ``acknowledged`` or ``resolved``. ``acknowledged``
  stays the "not open" flag (0 exactly when the state is open), so the
  open-alert indexes and queries keep working unchanged.
- ``owner``: the user who owns the alert ('' for none).
- ``ack_expires_at``: when an acknowledgement runs out and the alert opens
  again (NULL: never).
- ``resolved_at`` / ``resolved_by``: when and by whom it was resolved.

Today's rows: an unacknowledged alert is open. An acknowledged one whose
condition has not cleared and that no source closed (an operator's
acknowledgement: held, or of an alert no source clears) is acknowledged.
Every other acknowledged row is resolved, at the time it cleared (else when
it was acknowledged), by its source (``auto-resolved...``) or, for an alert
no source clears, by the operator who acknowledged it.

``monitoring_alert_notes``: operators' notes on an alert, removed with it.

The index of the acknowledgements that can expire is partial and small.
Running it again changes nothing (only rows still at the default are
backfilled, and an open row has nothing to backfill).
"""

from __future__ import annotations

VERSION = 205
DESCRIPTION = "Alert lifecycle: open, acknowledged and resolved states, owner, acknowledgement expiry and notes"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT 'open'")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS owner TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS ack_expires_at TEXT")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS resolved_at TEXT")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS resolved_by TEXT NOT NULL DEFAULT ''")
    # Acknowledged by an operator and not cleared: still acknowledged.
    await db.execute(
        """UPDATE monitoring_alerts SET state = 'acknowledged'
           WHERE acknowledged = 1 AND state = 'open' AND cleared_at IS NULL
             AND COALESCE(acknowledged_by, '') NOT LIKE 'auto-resolved%'"""
    )
    # Every other closed alert: resolved.
    await db.execute(
        """UPDATE monitoring_alerts
           SET state = 'resolved',
               resolved_at = COALESCE(cleared_at, acknowledged_at, last_seen_at, created_at),
               resolved_by = CASE
                   WHEN COALESCE(acknowledged_by, '') LIKE 'auto-resolved%' THEN acknowledged_by
                   WHEN auto_clear = 1 THEN 'auto-resolved'
                   ELSE COALESCE(acknowledged_by, '') END
           WHERE acknowledged = 1 AND state = 'open'"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_alert_notes (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
               author          TEXT    NOT NULL DEFAULT '',
               body            TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alert_notes_alert
           ON monitoring_alert_notes (alert_id, id)"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_ack_expiry
           ON monitoring_alerts (ack_expires_at) WHERE state = 'acknowledged' AND ack_expires_at IS NOT NULL"""
    )
    await db.commit()
