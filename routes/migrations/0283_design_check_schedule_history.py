"""
Migration 0283: design checks run on a schedule and keep a history.

- ``design_checks.run_claim`` and ``run_claimed_at``: the evaluation under
  way, so that two servers on one database never evaluate one check together
  (``routes/db/design_checks.py`` ``claim_due_design_checks``). Empty on every
  existing check: none is running.
- ``design_check_results.differing_since``: since when a subject differs,
  kept while it cannot be read. An existing failing result starts at its
  ``status_since``, the best the stored row knows.
- ``design_check_history``: one row per stretch of time a subject held one
  result (``netcontrol/routes/design_checks.py``). It starts empty: an
  existing result gets its first row at the next run of its check, which
  begins at the result's ``status_since``.

The table is also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 283
DESCRIPTION = "Design checks: the run claim and the history of results"


async def up(db) -> None:
    await db.execute("ALTER TABLE design_checks ADD COLUMN IF NOT EXISTS run_claim TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE design_checks ADD COLUMN IF NOT EXISTS run_claimed_at TIMESTAMPTZ")
    await db.execute("ALTER TABLE design_check_results ADD COLUMN IF NOT EXISTS differing_since TIMESTAMPTZ")
    await db.execute(
        """UPDATE design_check_results SET differing_since = status_since
            WHERE differing_since IS NULL AND result IN ('fail', 'excepted')"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS design_check_history (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
               subject_key     TEXT    NOT NULL,
               subject_kind    TEXT    NOT NULL DEFAULT '',
               host_ids_json   TEXT    NOT NULL DEFAULT '[]',
               result          TEXT    NOT NULL,
               difference_key  TEXT    NOT NULL DEFAULT '',
               summary         TEXT    NOT NULL DEFAULT '',
               began_at        TIMESTAMPTZ NOT NULL,
               differing_since TIMESTAMPTZ,
               ended_at        TIMESTAMPTZ
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_design_check_history_open
               ON design_check_history (check_id, subject_key) WHERE ended_at IS NULL"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_design_check_history_check ON design_check_history (check_id, began_at)"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_design_check_history_ended ON design_check_history (ended_at)")
    await db.commit()
