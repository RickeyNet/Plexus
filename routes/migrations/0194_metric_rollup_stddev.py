"""
Migration 0194: the spread of the samples behind each metric rollup.

``metric_rollups.val_stddev`` is the population standard deviation of the
samples a rollup row summarises. Baselines learn from the hourly rollups
(raw samples are kept 48 hours, the learning window is days) and pool each
hour's spread with the spread between hours. Rows rolled up before keep
``NULL``: a baseline estimates their spread from the 95th percentile. New
column only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 194
DESCRIPTION = "Record the standard deviation of each metric rollup"


async def up(db) -> None:
    await db.execute("ALTER TABLE metric_rollups ADD COLUMN IF NOT EXISTS val_stddev REAL")
    await db.commit()
