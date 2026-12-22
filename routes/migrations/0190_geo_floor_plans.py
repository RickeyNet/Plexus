"""
Migration 0190: a floor holds several floor plans.

Adds ``geo_floor_plans``: the plans (drawings) of a floor, each with its own
image file, a name unique on the floor and a ``sort_order``; the first by
(``sort_order``, ``id``) is the floor's main plan, and
``geo_floors.image_filename`` stays as a mirror of its file (the AP planner
reads it).

Adds ``geo_placements.plan_id``: the plan a device pin is on (0 = pinned on
a floor that has no plan; no foreign key for that reason: deleting a plan
deletes its pins, deleting a floor still cascades through ``floor_id``).

Backfill: a floor with an image and no plan gets a plan named ``Plan 1``
showing that image, and its pins move to it.

A pin was unique per floor and host (a table-level ``UNIQUE(floor_id,
host_id)``, which Postgres names ``geo_placements_floor_id_host_id_key``);
it becomes unique per floor, host and plan. Every unique index on exactly
those two columns is dropped, through its constraint when one owns it,
whatever its name, and the unique index on the three columns is made here
only (the base schema runs before this migration on an installed database,
whose ``geo_placements`` lacks ``plan_id`` until now; on a new database this
migration runs too and makes the same index). Loosening a unique constraint
never fails on existing rows.

Storage: ``routes/db/geolocation.py``; files: ``netcontrol/floor_images.py``.
Idempotent.
"""

from __future__ import annotations

VERSION = 190
DESCRIPTION = "Floors hold several floor plans (geo_floor_plans); a device pin is on one plan"

# Unique indexes of geo_placements on exactly (floor_id, host_id), with the
# constraint that owns each (NULL for a bare unique index).
_OLD_UNIQUE_SQL = """
SELECT ci.relname, c.conname
FROM pg_index i
JOIN pg_class ci ON ci.oid = i.indexrelid
LEFT JOIN pg_constraint c ON c.conindid = i.indexrelid AND c.conrelid = i.indrelid
WHERE i.indrelid = to_regclass('geo_placements')
  AND i.indisunique AND NOT i.indisprimary
  AND i.indpred IS NULL AND i.indexprs IS NULL
  AND ARRAY(SELECT a.attname::text
            FROM unnest(i.indkey::int2[]) AS k(attnum)
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
            ORDER BY a.attname) = ARRAY['floor_id', 'host_id']
"""


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS geo_floor_plans (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            floor_id        INTEGER NOT NULL REFERENCES geo_floors(id) ON DELETE CASCADE,
            name            TEXT    NOT NULL,
            image_filename  TEXT    NOT NULL,
            sort_order      INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            UNIQUE(floor_id, name)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_geo_floor_plans_floor ON geo_floor_plans (floor_id)")
    await db.execute("ALTER TABLE geo_placements ADD COLUMN IF NOT EXISTS plan_id INTEGER NOT NULL DEFAULT 0")

    # Backfill: the image a floor had becomes its first plan, with its pins.
    await db.execute(
        """
        INSERT INTO geo_floor_plans (floor_id, name, image_filename, sort_order)
        SELECT f.id, 'Plan 1', f.image_filename, 0
        FROM geo_floors f
        WHERE COALESCE(f.image_filename, '') <> ''
          AND NOT EXISTS (SELECT 1 FROM geo_floor_plans p WHERE p.floor_id = f.id)
        """
    )
    await db.execute(
        """
        UPDATE geo_placements
        SET plan_id = (SELECT p.id FROM geo_floor_plans p WHERE p.floor_id = geo_placements.floor_id
                       ORDER BY p.sort_order, p.id LIMIT 1)
        WHERE plan_id = 0
          AND EXISTS (SELECT 1 FROM geo_floor_plans p WHERE p.floor_id = geo_placements.floor_id)
        """
    )

    # One pin per floor, host and plan. Names below are read from the
    # catalog and quoted; no value from outside reaches the SQL.
    cursor = await db.execute(_OLD_UNIQUE_SQL)
    for index_name, constraint_name in await cursor.fetchall():
        if constraint_name:
            await db.execute(f"ALTER TABLE geo_placements DROP CONSTRAINT IF EXISTS {_quoted(constraint_name)}")
        else:
            await db.execute(f"DROP INDEX IF EXISTS {_quoted(index_name)}")
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_geo_placements_floor_host_plan "
        "ON geo_placements (floor_id, host_id, plan_id)"
    )
    await db.commit()
