"""
Migration 0216: command runs.

- ``command_runs``, ``command_run_hosts``, ``command_run_outputs``:
  read-only show commands run on inventory hosts and what each host answered
  (``netcontrol/routes/command_runs.py``, ``routes/db/command_runs.py``).

The tables are also in the base schema (``routes.database.SCHEMA``), which
runs first. New tables only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 216
DESCRIPTION = "Command runs: show command output stored per host"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS command_runs (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL DEFAULT '',
               group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
               sets_json       TEXT    NOT NULL DEFAULT '[]',
               commands_json   TEXT    NOT NULL DEFAULT '[]',
               status          TEXT    NOT NULL DEFAULT 'running',
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               finished_at     TEXT
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS command_run_hosts (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               run_id          INTEGER NOT NULL REFERENCES command_runs(id) ON DELETE CASCADE,
               host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
               hostname        TEXT    NOT NULL DEFAULT '',
               ip_address      TEXT    NOT NULL DEFAULT '',
               device_type     TEXT    NOT NULL DEFAULT '',
               status          TEXT    NOT NULL DEFAULT 'queued',
               error           TEXT    NOT NULL DEFAULT '',
               started_at      TEXT,
               finished_at     TEXT
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_command_run_hosts_run ON command_run_hosts (run_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_command_run_hosts_host ON command_run_hosts (host_id)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS command_run_outputs (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               run_host_id     INTEGER NOT NULL REFERENCES command_run_hosts(id) ON DELETE CASCADE,
               position        INTEGER NOT NULL DEFAULT 0,
               command         TEXT    NOT NULL,
               status          TEXT    NOT NULL DEFAULT 'ok',
               output          TEXT    NOT NULL DEFAULT '',
               error           TEXT    NOT NULL DEFAULT '',
               truncated       INTEGER NOT NULL DEFAULT 0,
               digest          TEXT    NOT NULL DEFAULT ''
           )"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_command_run_outputs_host ON command_run_outputs (run_host_id, position)"
    )
    await db.commit()
