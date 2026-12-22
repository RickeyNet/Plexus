"""
Migration 0213: the discovery crawl's finds.

- ``discovery_crawl_finds``: devices outside the inventory that the CDP /
  LLDP discovery crawl (``netcontrol/discovery_crawl.py``) saw as neighbors,
  one row per address, listed for review (status ``new``, ``added``,
  ``dismissed``) before they are added to the inventory.

The table is also in the base schema (``routes.database.SCHEMA``), which
runs first. New table and index only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 213
DESCRIPTION = "Discovery crawl finds listed for review"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS discovery_crawl_finds (
               id                  INTEGER PRIMARY KEY AUTOINCREMENT,
               ip_address          TEXT    NOT NULL UNIQUE,
               hostname            TEXT    NOT NULL DEFAULT '',
               platform            TEXT    NOT NULL DEFAULT '',
               protocol            TEXT    NOT NULL DEFAULT '',
               seen_from_host_id   INTEGER DEFAULT NULL,
               seen_from_name      TEXT    NOT NULL DEFAULT '',
               seen_from_ip        TEXT    NOT NULL DEFAULT '',
               local_interface     TEXT    NOT NULL DEFAULT '',
               remote_interface    TEXT    NOT NULL DEFAULT '',
               hops                INTEGER NOT NULL DEFAULT 1,
               snmp_answered       INTEGER NOT NULL DEFAULT 0,
               status              TEXT    NOT NULL DEFAULT 'new',
               added_host_id       INTEGER DEFAULT NULL,
               first_seen          TEXT    NOT NULL DEFAULT (datetime('now')),
               last_seen           TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_discovery_crawl_finds_status ON discovery_crawl_finds(status)")
    await db.commit()
