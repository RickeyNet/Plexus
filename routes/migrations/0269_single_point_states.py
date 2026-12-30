"""
Migration 0269: what the single point of failure check last decided for each
device, link and circuit (``netcontrol/routes/single_point_watch.py``,
``routes/db/single_points.py``).

``single_point_states`` holds one row per element the check has judged:
whether its loss alone cuts something off (``single_point``) or not
(``redundant``), whether it had a backup before and lost it (``lost``),
whether its alert is open (``alerted``), and who accepted it as a known
single point, when and why. A run compares its list with these rows, so an
alert is raised once when a backup is lost and resolved when it is back.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 269
DESCRIPTION = "Add single_point_states"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS single_point_states (
               kind            TEXT    NOT NULL,
               ref             TEXT    NOT NULL,
               label           TEXT    NOT NULL DEFAULT '',
               state           TEXT    NOT NULL DEFAULT 'redundant',
               lost            INTEGER NOT NULL DEFAULT 0,
               suspect         INTEGER NOT NULL DEFAULT 0,
               alerted         INTEGER NOT NULL DEFAULT 0,
               host_id         INTEGER,
               summary         TEXT    NOT NULL DEFAULT '',
               changed_at      TIMESTAMPTZ,
               absent_since    TIMESTAMPTZ,
               accepted_reason TEXT    NOT NULL DEFAULT '',
               accepted_by     TEXT    NOT NULL DEFAULT '',
               accepted_at     TIMESTAMPTZ,
               PRIMARY KEY (kind, ref)
           )"""
    )
    await db.commit()
