"""
Migration 0195: at most one open monitoring alert per dedup key.

``create_monitoring_alert`` looked for an open alert of a key and then
inserted one, so two processes (or two coroutines) could both open the same
key and both notify. This migration:

  - gives an open alert with no dedup key the key ``create_monitoring_alert``
    now always sets (``<host_id>:<metric>:<alert_type>``, with no host
    ``<subject_kind>:<subject_ref>:<metric>:<alert_type>``);
  - merges the open alerts that share a key: the newest (the one new
    occurrences were counted on) keeps the summed occurrence count and the
    earliest start, the others are closed as ``auto-resolved (duplicate of
    alert <id>)``;
  - makes ``idx_monitoring_alerts_open_dedup`` (dedup_key, open rows only)
    unique.

The base schema creates the index unique on a new database; there the
migration finds it unique and changes nothing. Running it again changes
nothing.
"""

from __future__ import annotations

VERSION = 195
DESCRIPTION = "Merge duplicate open alerts and allow one open alert per key"

_INDEX = "idx_monitoring_alerts_open_dedup"


async def _index_is_unique(db) -> bool:
    cursor = await db.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'monitoring_alerts' AND indexname = ?",
        (_INDEX,),
    )
    row = await cursor.fetchone()
    if row is None:
        return False
    definition = row[0] if isinstance(row, (list, tuple)) else row["indexdef"]
    return str(definition).upper().startswith("CREATE UNIQUE INDEX")


async def up(db) -> None:
    if not await _index_is_unique(db):
        await _merge_and_make_unique(db)
    await db.commit()


async def _merge_and_make_unique(db) -> None:
    await db.execute(
        """UPDATE monitoring_alerts
           SET dedup_key = CASE
               WHEN host_id IS NOT NULL THEN host_id || ':' || metric || ':' || alert_type
               ELSE subject_kind || ':' || subject_ref || ':' || metric || ':' || alert_type
           END
           WHERE acknowledged = 0 AND (dedup_key IS NULL OR dedup_key = '')"""
    )
    await db.execute(
        """UPDATE monitoring_alerts AS a
           SET occurrence_count = g.total, created_at = g.first_created
           FROM (SELECT dedup_key, MAX(id) AS keep_id,
                        SUM(occurrence_count) AS total, MIN(created_at) AS first_created
                 FROM monitoring_alerts
                 WHERE acknowledged = 0
                 GROUP BY dedup_key
                 HAVING COUNT(*) > 1) AS g
           WHERE a.id = g.keep_id"""
    )
    await db.execute(
        """UPDATE monitoring_alerts AS a
           SET acknowledged = 1,
               acknowledged_by = 'auto-resolved (duplicate of alert ' || g.keep_id || ')',
               acknowledged_at = datetime('now'),
               cleared_at = datetime('now')
           FROM (SELECT dedup_key, MAX(id) AS keep_id
                 FROM monitoring_alerts
                 WHERE acknowledged = 0
                 GROUP BY dedup_key
                 HAVING COUNT(*) > 1) AS g
           WHERE a.acknowledged = 0 AND a.dedup_key = g.dedup_key AND a.id <> g.keep_id"""
    )
    await db.execute("DROP INDEX IF EXISTS idx_monitoring_alerts_open_dedup")
    await db.execute(
        "CREATE UNIQUE INDEX idx_monitoring_alerts_open_dedup ON monitoring_alerts (dedup_key) WHERE acknowledged = 0"
    )
