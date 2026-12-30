"""
Migration 0270: workflows, saved jobs run as steps
(``netcontrol/routes/workflows.py``, ``routes/db/workflows.py``).

``workflows``: a name, who it is shared with (``visibility``,
``workflow_access_groups``), its steps and links (``graph_json``), the inputs
asked for at a start and ``version``, which goes up with every saved change.
``workflow_runs``: a run with its own copy of the steps and links and the
version it started from. A unique index lets one run of an ``exclusive``
workflow be unfinished at a time.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 270
DESCRIPTION = "Workflows: saved jobs run as steps, and the runs that keep the version they started from"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS workflows (
               id                 INTEGER PRIMARY KEY AUTOINCREMENT,
               name               TEXT    NOT NULL,
               description        TEXT    NOT NULL DEFAULT '',
               owner_id           INTEGER REFERENCES users(id) ON DELETE SET NULL,
               owner_name         TEXT    NOT NULL DEFAULT '',
               visibility         TEXT    NOT NULL DEFAULT 'private',
               graph_json         TEXT    NOT NULL DEFAULT '{}',
               inputs_schema_json TEXT    NOT NULL DEFAULT '[]',
               exclusive          INTEGER NOT NULL DEFAULT 1,
               max_run_minutes    INTEGER NOT NULL DEFAULT 1440,
               notify_channel_ids TEXT    NOT NULL DEFAULT '[]',
               version            INTEGER NOT NULL DEFAULT 1,
               created_at         TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at         TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_by         TEXT    NOT NULL DEFAULT '',
               last_started_at    TEXT
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_workflows_owner_name
           ON workflows (owner_id, LOWER(name)) WHERE owner_id IS NOT NULL"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS workflow_access_groups (
               workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
               group_id    INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
               PRIMARY KEY (workflow_id, group_id)
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS workflow_runs (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               workflow_id      INTEGER REFERENCES workflows(id) ON DELETE SET NULL,
               workflow_name    TEXT    NOT NULL DEFAULT '',
               workflow_version INTEGER NOT NULL DEFAULT 0,
               exclusive        INTEGER NOT NULL DEFAULT 1,
               graph_json       TEXT    NOT NULL DEFAULT '{}',
               inputs_json      TEXT    NOT NULL DEFAULT '{}',
               started_by_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
               started_by       TEXT    NOT NULL DEFAULT '',
               state            TEXT    NOT NULL DEFAULT 'running',
               reason           TEXT    NOT NULL DEFAULT '',
               state_rev        INTEGER NOT NULL DEFAULT 0,
               host_ids         TEXT    DEFAULT NULL,
               started_at       TEXT    NOT NULL DEFAULT (datetime('now')),
               deadline_utc     TEXT,
               advanced_at      TEXT,
               finished_at      TEXT,
               cancelled_by     TEXT    NOT NULL DEFAULT '',
               notified_at      TEXT
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_runs_exclusive
           ON workflow_runs (workflow_id)
           WHERE exclusive = 1 AND state IN ('running', 'held', 'cancelling')"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_workflow_runs_open
           ON workflow_runs (advanced_at) WHERE state IN ('running', 'held', 'cancelling')"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_workflow_runs_workflow ON workflow_runs (workflow_id)")
    await db.commit()
