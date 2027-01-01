"""
Migration 0285: design checks can be suggested from the network as it is.

- ``design_check_suggestions``: one row per suggestion someone decided on,
  by its key (``netcontrol/design_suggestions.py``): ``rejected``, so that it
  is not offered again, or ``accepted``, with the check it became
  (``routes/db/design_checks.py``). The row of an accepted suggestion goes
  with its check. It starts empty: nothing was suggested before this
  migration, and no existing check is changed.

The table is also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 285
DESCRIPTION = "Design checks: the suggestions someone accepted or rejected"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS design_check_suggestions (
               suggestion_key  TEXT    PRIMARY KEY,
               decision        TEXT    NOT NULL,
               check_id        INTEGER REFERENCES design_checks(id) ON DELETE CASCADE,
               name            TEXT    NOT NULL DEFAULT '',
               kind            TEXT    NOT NULL DEFAULT '',
               question_json   TEXT    NOT NULL DEFAULT '{}',
               decided_by      TEXT    NOT NULL DEFAULT '',
               decided_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_design_check_suggestions_check ON design_check_suggestions (check_id)"
    )
    await db.commit()
