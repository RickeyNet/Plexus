"""
Migration 0212: custom pollers.

- ``custom_oid_profiles.host_ids_json`` / ``group_ids_json``: a profile
  assigned to hosts or inventory groups (JSON lists of ids).
- ``snmp_mibs`` and ``snmp_mib_objects``: uploaded MIB modules and the
  objects resolved from them, so an OID is picked by name.
- ``custom_oid_values``: the latest value of each custom OID (and table
  row) per host, text values included.

The tables and columns are also in the base schema
(``routes.database.SCHEMA``), which runs first; the columns are added here
for installed databases. New tables and columns only; running it again
changes nothing.
"""

from __future__ import annotations

VERSION = 212
DESCRIPTION = "Custom pollers: profile assignment, uploaded MIBs and the latest custom values"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE custom_oid_profiles ADD COLUMN IF NOT EXISTS host_ids_json TEXT NOT NULL DEFAULT '[]'"
    )
    await db.execute(
        "ALTER TABLE custom_oid_profiles ADD COLUMN IF NOT EXISTS group_ids_json TEXT NOT NULL DEFAULT '[]'"
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS snmp_mibs (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               module          TEXT    NOT NULL UNIQUE,
               filename        TEXT    NOT NULL DEFAULT '',
               object_count    INTEGER NOT NULL DEFAULT 0,
               unresolved      TEXT    NOT NULL DEFAULT '',
               uploaded_by     TEXT    NOT NULL DEFAULT '',
               uploaded_at     TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS snmp_mib_objects (
               mib_id          INTEGER NOT NULL REFERENCES snmp_mibs(id) ON DELETE CASCADE,
               name            TEXT    NOT NULL,
               oid             TEXT    NOT NULL,
               kind            TEXT    NOT NULL DEFAULT '',
               syntax          TEXT    NOT NULL DEFAULT '',
               enum_json       TEXT    NOT NULL DEFAULT '{}',
               PRIMARY KEY (mib_id, name)
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_snmp_mib_objects_name ON snmp_mib_objects(name)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_snmp_mib_objects_oid ON snmp_mib_objects(oid)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS custom_oid_values (
               host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               metric          TEXT    NOT NULL,
               row_label       TEXT    NOT NULL DEFAULT '',
               label           TEXT    NOT NULL DEFAULT '',
               num_value       DOUBLE PRECISION DEFAULT NULL,
               text_value      TEXT    DEFAULT NULL,
               read_at         TEXT    NOT NULL DEFAULT (datetime('now')),
               PRIMARY KEY (host_id, metric, row_label)
           )"""
    )
    await db.commit()
