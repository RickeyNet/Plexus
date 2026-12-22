"""
Migration 0191: alerts whose subject is not an inventory host.

``monitoring_alerts.host_id`` may be NULL: the alert is about something
else, named by three new columns (``create_monitoring_alert``):

  - subject_kind - what the alert is about when that is not (only) an
    inventory host: ``probe`` (a synthetic probe), ``path_test``,
    ``vendor_alert`` (an entry of a vendor alert feed, Meraki included).
    ``''``: a host alert, as every alert before this migration.
  - subject_ref - the subject's id in its own store: the probe or path
    test id, ``<provider>:<alert key>`` for a feed entry.
  - subject_name - the subject's name when the alert was raised.

An alert of a probe or path test that belongs to a host keeps its
``host_id`` and also carries its subject. A check constraint keeps every
row about something: a host, a subject or both. It is added ``NOT VALID``
(rows written before it all have a host; no table scan at startup).

The open alerts of one subject are found by an index on
(subject_kind, subject_ref). Catalog changes only: nullable column, new
columns with constant defaults. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 191
DESCRIPTION = "Let monitoring_alerts hold an alert about a probe, path test or vendor feed entry with no host"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ALTER COLUMN host_id DROP NOT NULL")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS subject_kind TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS subject_ref TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS subject_name TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "DO $$ BEGIN "
        "ALTER TABLE monitoring_alerts ADD CONSTRAINT ck_monitoring_alerts_host_or_subject "
        "CHECK (host_id IS NOT NULL OR subject_kind <> '') NOT VALID; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_subject
           ON monitoring_alerts (subject_kind, subject_ref) WHERE subject_kind <> ''"""
    )
    await db.commit()
