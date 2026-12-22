"""
Migration 0196: Plexus reports its own poller.

Creates:
  - poll_sweeps - one row per monitoring sweep (``_run_monitoring_poll_once``):
    how long it took and how many hosts were targets, due, polled, failed,
    backed off, late or left to remote pollers. Kept for ``retention_days``.
  - loop_heartbeats - per background loop name, when its last pass finished
    and failed, the error class of the last failure, and pass counts
    (``netcontrol.poller_health``).

New tables only. Idempotent.
"""

from __future__ import annotations

VERSION = 196
DESCRIPTION = "Store monitoring sweep figures and background loop heartbeats"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS poll_sweeps (
            id                BIGINT PRIMARY KEY AUTOINCREMENT,
            finished_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
            duration_seconds  REAL    NOT NULL DEFAULT 0,
            manual            INTEGER NOT NULL DEFAULT 0,
            targets           INTEGER NOT NULL DEFAULT 0,
            due               INTEGER NOT NULL DEFAULT 0,
            polled            INTEGER NOT NULL DEFAULT 0,
            failed            INTEGER NOT NULL DEFAULT 0,
            backed_off        INTEGER NOT NULL DEFAULT 0,
            late              INTEGER NOT NULL DEFAULT 0,
            not_due           INTEGER NOT NULL DEFAULT 0,
            remote            INTEGER NOT NULL DEFAULT 0,
            alerts_created    INTEGER NOT NULL DEFAULT 0
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_poll_sweeps_finished ON poll_sweeps (finished_at)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS loop_heartbeats (
            name                   TEXT    PRIMARY KEY,
            last_finished_at       TIMESTAMPTZ,
            last_duration_seconds  REAL,
            last_failed_at         TIMESTAMPTZ,
            last_error             TEXT    NOT NULL DEFAULT '',
            passes                 BIGINT  NOT NULL DEFAULT 0,
            failures               BIGINT  NOT NULL DEFAULT 0
        )"""
    )
    await db.commit()
