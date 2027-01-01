"""
Migration 0282: when a stored route table was last read and found unchanged.

A ``route_snapshots`` row is written only when the table changed, so its
``captured_at`` says when the table last changed, not how recent the reading
is. ``checked_at`` is set by every read that finds the table as stored
(``netcontrol/routes/route_capture.py``), and the design checks that read a
route table (``netcontrol/design_routing.py``) judge its age by it. NULL: no
read since the row was stored, which is what every row holds until its
device is read again; such a row is as old as ``captured_at``.

Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 282
DESCRIPTION = "When a stored route table was last confirmed"


async def up(db) -> None:
    await db.execute("ALTER TABLE route_snapshots ADD COLUMN IF NOT EXISTS checked_at TEXT")
    await db.commit()
