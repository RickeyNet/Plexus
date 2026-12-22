"""
Migration 0211: flow depth.

- ``flow_records.application_id``: the exporter's application ID (IPFIX /
  NetFlow v9 element 95), '' when a record carries none.
- ``flow_applications``: the application names exporters send in their
  options data; ``flow_app_definitions``: names users give a protocol and
  port range.
- ``flow_hourly``: hourly per-exporter summaries of the flow views, kept
  past the raw records.
- ``flow_alert_rules``: threshold alerts on a talker, application or
  interface.

The tables are also in the base schema (``routes.database.SCHEMA``), which
runs first; the column is added here for installed databases. New tables
and a new column only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 211
DESCRIPTION = "Keep flow application names, hourly flow summaries and flow alert rules"


async def up(db) -> None:
    await db.execute("ALTER TABLE flow_records ADD COLUMN IF NOT EXISTS application_id TEXT NOT NULL DEFAULT ''")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS flow_applications (
               exporter_ip     TEXT    NOT NULL,
               application_id  TEXT    NOT NULL,
               name            TEXT    NOT NULL DEFAULT '',
               description     TEXT    NOT NULL DEFAULT '',
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               PRIMARY KEY (exporter_ip, application_id)
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_flow_applications_id ON flow_applications(application_id)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS flow_app_definitions (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL,
               protocol        INTEGER NOT NULL DEFAULT 0,
               port_low        INTEGER NOT NULL DEFAULT 0,
               port_high       INTEGER NOT NULL DEFAULT 0,
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS flow_hourly (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               hour            TEXT    NOT NULL,
               exporter_ip     TEXT    NOT NULL,
               host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
               dim             TEXT    NOT NULL,
               key1            TEXT    NOT NULL DEFAULT '',
               key2            TEXT    NOT NULL DEFAULT '',
               num1            BIGINT  NOT NULL DEFAULT 0,
               num2            BIGINT  NOT NULL DEFAULT 0,
               bytes           BIGINT  NOT NULL DEFAULT 0,
               packets         BIGINT  NOT NULL DEFAULT 0,
               flows           BIGINT  NOT NULL DEFAULT 0
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_flow_hourly_dim_hour ON flow_hourly(dim, hour)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_flow_hourly_hour ON flow_hourly(hour)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS flow_alert_rules (
               id              INTEGER PRIMARY KEY AUTOINCREMENT,
               name            TEXT    NOT NULL,
               kind            TEXT    NOT NULL,
               match_value     TEXT    NOT NULL DEFAULT '',
               match_label     TEXT    NOT NULL DEFAULT '',
               direction       TEXT    NOT NULL DEFAULT 'any',
               host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
               if_index        BIGINT,
               threshold_mbps  REAL    NOT NULL,
               window_minutes  INTEGER NOT NULL DEFAULT 5,
               severity        TEXT    NOT NULL DEFAULT 'warning',
               enabled         INTEGER NOT NULL DEFAULT 1,
               channel_ids     TEXT    NOT NULL DEFAULT '',
               last_mbps       REAL,
               last_evaluated_at TEXT,
               created_by      TEXT    NOT NULL DEFAULT '',
               created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.commit()
