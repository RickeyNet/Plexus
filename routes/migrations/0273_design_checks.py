"""
Migration 0273: design checks, which compare several devices.

- ``design_checks``: what is compared (a kind and its settings), on which
  selection of devices, how often and how severe a failure is
  (``netcontrol/routes/design_checks.py``, ``routes/db/design_checks.py``).
- ``design_check_results``: the newest result of each check per subject (a
  link, a pair, a set of devices), with the devices it involves.
- ``design_check_exceptions``: a failure accepted until a date, with the
  reason and who accepted it. One open exception per check, subject and
  difference.

All are also in the base schema (``routes.database.SCHEMA``), which runs
first. No existing table changes. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 273
DESCRIPTION = "Design checks, their results and exceptions"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS design_checks (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL,
               description     TEXT    NOT NULL DEFAULT '',
               enabled         INTEGER NOT NULL DEFAULT 1,
               kind            TEXT    NOT NULL,
               params_json     TEXT    NOT NULL DEFAULT '{}',
               selection_json  TEXT    NOT NULL DEFAULT '{}',
               max_age_hours   INTEGER NOT NULL DEFAULT 48,
               severity        TEXT    NOT NULL DEFAULT 'warning',
               interval_minutes INTEGER NOT NULL DEFAULT 60,
               revision        INTEGER NOT NULL DEFAULT 1,
               last_run_at     TIMESTAMPTZ,
               created_by      TEXT    NOT NULL DEFAULT '',
               updated_by      TEXT    NOT NULL DEFAULT '',
               created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               updated_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS design_check_results (
               check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
               subject_key     TEXT    NOT NULL,
               subject_kind    TEXT    NOT NULL DEFAULT '',
               host_ids_json   TEXT    NOT NULL DEFAULT '[]',
               result          TEXT    NOT NULL,
               values_json     TEXT    NOT NULL DEFAULT '{}',
               summary         TEXT    NOT NULL DEFAULT '',
               to_confirm      INTEGER NOT NULL DEFAULT 0,
               checked_at      TIMESTAMPTZ NOT NULL,
               status_since    TIMESTAMPTZ NOT NULL,
               absent_since    TIMESTAMPTZ,
               PRIMARY KEY (check_id, subject_key)
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS design_check_exceptions (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
               subject_key     TEXT    NOT NULL,
               difference_key  TEXT    NOT NULL,
               reason          TEXT    NOT NULL,
               ends_at         TIMESTAMPTZ NOT NULL,
               granted_by      TEXT    NOT NULL DEFAULT '',
               granted_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               ended_at        TIMESTAMPTZ,
               ended_by        TEXT    NOT NULL DEFAULT ''
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_design_check_exceptions_open
               ON design_check_exceptions (check_id, subject_key, difference_key) WHERE ended_at IS NULL"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_design_check_exceptions_check ON design_check_exceptions (check_id, ends_at)"
    )
    await db.commit()
