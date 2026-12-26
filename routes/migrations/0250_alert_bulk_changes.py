"""
Migration 0250: what each bulk acknowledge or resolve of alerts replaced.

``alert_bulk_changes`` is one "acknowledge all" or "resolve all" (who, when)
and ``alert_bulk_change_items`` the alerts it changed with their state before
and after, so the change can be undone (``routes/db/alert_changes.py``).
Changes made before have no record. ``monitoring_alerts.notices_quiet_before``
is set by an undo: escalation notices due before it are not sent.

Idempotent.
"""

from __future__ import annotations

VERSION = 250
DESCRIPTION = "Keep what each bulk acknowledge or resolve of alerts replaced"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS notices_quiet_before TEXT")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS alert_bulk_changes (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    action          TEXT    NOT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    newest_alert_id BIGINT  NOT NULL DEFAULT 0
)"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS alert_bulk_change_items (
    change_id            BIGINT  NOT NULL REFERENCES alert_bulk_changes(id) ON DELETE CASCADE,
    alert_id             BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    rule_id              INTEGER,
    prev_state           TEXT    NOT NULL DEFAULT 'open',
    prev_acknowledged    INTEGER NOT NULL DEFAULT 0,
    prev_acknowledged_by TEXT,
    prev_acknowledged_at TEXT,
    prev_ack_expires_at  TEXT,
    prev_resolved_at     TEXT,
    prev_resolved_by     TEXT,
    prev_cleared_at      TEXT,
    new_state            TEXT,
    new_acknowledged_by  TEXT,
    new_acknowledged_at  TEXT,
    new_ack_expires_at   TEXT,
    new_resolved_at      TEXT,
    new_resolved_by      TEXT,
    closed_since         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (change_id, alert_id)
)"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_alert_bulk_change_items_alert ON alert_bulk_change_items (alert_id)"
    )
    await db.commit()
