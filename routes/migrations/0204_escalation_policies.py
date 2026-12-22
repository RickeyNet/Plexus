"""
Migration 0204: escalation policies, on-call rotations and the steps each
alert reached (netcontrol/escalation_policies.py).

- ``oncall_rotations``: members (JSON ``[{name, channel_id}]``) who take
  turns of ``shift_hours`` from ``starts_at``.
- ``escalation_policies``: steps (JSON ``[{after_minutes, channel_ids,
  rotation_id}]``) notified while an alert stays open and unacknowledged,
  repeated ``repeat_count`` times ``repeat_after_minutes`` after the last
  step; ``is_default`` covers alerts whose rule names no policy.
- ``alert_escalation_steps``: one row per alert, repeat and step reached,
  the alert's timeline; removed with its alert.
- ``alert_rules.escalation_policy_id``: the policy a rule's alerts follow
  (NULL: the default policy). Existing rules keep NULL.

New tables, index and a nullable column only; running it again changes
nothing.
"""

from __future__ import annotations

VERSION = 204
DESCRIPTION = "Escalation policies with steps and repeats, on-call rotations and alert escalation steps"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS oncall_rotations (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL DEFAULT '',
               description     TEXT    NOT NULL DEFAULT '',
               members         TEXT    NOT NULL DEFAULT '[]',
               shift_hours     INTEGER NOT NULL DEFAULT 168,
               starts_at       TEXT    NOT NULL DEFAULT (datetime('now')),
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS escalation_policies (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL DEFAULT '',
               description     TEXT    NOT NULL DEFAULT '',
               steps           TEXT    NOT NULL DEFAULT '[]',
               repeat_after_minutes INTEGER NOT NULL DEFAULT 0,
               repeat_count    INTEGER NOT NULL DEFAULT 0,
               is_default      INTEGER NOT NULL DEFAULT 0,
               enabled         INTEGER NOT NULL DEFAULT 1,
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS alert_escalation_steps (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
               policy_id       INTEGER,
               policy_name     TEXT    NOT NULL DEFAULT '',
               cycle           INTEGER NOT NULL DEFAULT 0,
               step            INTEGER NOT NULL DEFAULT 0,
               cycle_started_at TEXT   NOT NULL DEFAULT '',
               channel_ids     TEXT    NOT NULL DEFAULT '[]',
               rotation_name   TEXT    NOT NULL DEFAULT '',
               oncall_name     TEXT    NOT NULL DEFAULT '',
               note            TEXT    NOT NULL DEFAULT '',
               fired_at        TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_escalation_steps_alert
           ON alert_escalation_steps (alert_id, cycle, step)"""
    )
    await db.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS escalation_policy_id INTEGER DEFAULT NULL")
    await db.commit()
