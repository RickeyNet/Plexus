"""
Migration 0206: one incident for one event.

``monitoring_incidents``: the alerts of one event grouped into one incident
(``netcontrol/incidents.py``): a down root cause and the alerts behind it,
or the alerts of one site in a time window. ``monitoring_alerts`` gains
``incident_id``, the incident an alert is grouped into (NULL: none), and
its partial index.

Today's alerts are in no incident. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 206
DESCRIPTION = "Monitoring incidents: alerts of one event grouped by root cause, site and time window"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_incidents (
               id              BIGINT PRIMARY KEY AUTOINCREMENT,
               group_key       TEXT    NOT NULL,
               cause           TEXT    NOT NULL DEFAULT 'site',
               site_id         INTEGER DEFAULT NULL,
               root_host_id    INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
               title           TEXT    NOT NULL DEFAULT '',
               severity        TEXT    NOT NULL DEFAULT 'warning',
               alert_count     INTEGER NOT NULL DEFAULT 0,
               state           TEXT    NOT NULL DEFAULT 'open',
               opened_at       TEXT    NOT NULL DEFAULT (datetime('now')),
               last_alert_at   TEXT    NOT NULL DEFAULT (datetime('now')),
               resolved_at     TEXT
           )"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_incidents_open_key
           ON monitoring_incidents (group_key) WHERE state = 'open'"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_monitoring_incidents_state ON monitoring_incidents (state, id)")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS incident_id BIGINT")
    # The name schema init gives this constraint (``_extract_postgres_fks``),
    # which skipped it on a database that had no such column yet.
    await db.execute(
        """DO $$ BEGIN
           ALTER TABLE monitoring_alerts ADD CONSTRAINT
               fk_monitoring_alerts_incident_id_monitoring_incidents
               FOREIGN KEY (incident_id) REFERENCES monitoring_incidents(id) ON DELETE SET NULL;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_incident
           ON monitoring_alerts (incident_id) WHERE incident_id IS NOT NULL"""
    )
    await db.commit()
