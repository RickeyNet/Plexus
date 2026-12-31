"""
Migration 0279: what the Windows agents of Hyper-V servers report, and what
binds a cluster and a virtual machine to it.

A Windows server agent sends a ``virtualization`` report about the server it
runs on (``netcontrol.integrations.hyperv``). A machine is known by its
Hyper-V identity (its GUID), never by its name or by the server that reports
it, so a machine that moves between servers stays one record. The source and
cloud columns of ``clusters`` and ``virtual_machines`` stay empty on these
records: they belong to the vSphere and the cloud sync.

Adds:

  - hyperv_reports - the latest report of one enrolled agent: when it came
    (``received_at``), when its list of machines was last read in full
    (``complete_at``; NULL: never), the report as sent (``report_json``),
    what the last sync did (``sync_json``), the arrival time of the report
    that sync used (``synced_at``; a report that came later still waits,
    also after a restart) and where the sync placed the server
    (``cluster_uid``, ``cluster_id``). Rows go with the agent's
    enrollment, so a revoked agent no longer holds a machine in place.
  - hyperv_sightings - the machines a server listed, each with the time it
    was last listed (``seen_at``). A complete read removes the ones it did
    not list; a read that failed or was cut removes none.
  - hyperv_clusters - the cluster record of a failover cluster
    (``cluster:<name>``) or of a server on its own (``host:<host id>``).
  - hyperv_machines - the virtual machine record of a Hyper-V identity, the
    server that holds it (``host_id``; NULL: that server was deleted) and how
    many complete reads of that server in a row did not list it (``misses``).

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 279
DESCRIPTION = "Store Hyper-V reports of Windows agents and bind clusters and machines to them"


async def up(db) -> None:
    # clusters and virtual_machines are created by migration 0100, not the
    # base SCHEMA, so the tables that point at them live in the migrations
    # alone (a fresh database runs them too), as cluster_host_sources does.
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS hyperv_reports (
            host_id     INTEGER PRIMARY KEY REFERENCES server_agents(host_id) ON DELETE CASCADE,
            received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            complete_at TIMESTAMPTZ,
            report_json TEXT NOT NULL,
            sync_json   TEXT,
            synced_at   TIMESTAMPTZ,
            cluster_uid TEXT NOT NULL DEFAULT '',
            cluster_id  INTEGER REFERENCES clusters(id) ON DELETE SET NULL
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_hyperv_reports_cluster_uid ON hyperv_reports (cluster_uid)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS hyperv_sightings (
            host_id INTEGER NOT NULL REFERENCES hyperv_reports(host_id) ON DELETE CASCADE,
            vm_uid  TEXT NOT NULL,
            seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (host_id, vm_uid)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_hyperv_sightings_vm_uid ON hyperv_sightings (vm_uid)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS hyperv_clusters (
            cluster_uid TEXT PRIMARY KEY,
            cluster_id  INTEGER NOT NULL UNIQUE REFERENCES clusters(id) ON DELETE CASCADE
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS hyperv_machines (
            vm_uid  TEXT PRIMARY KEY,
            vm_id   INTEGER NOT NULL UNIQUE REFERENCES virtual_machines(id) ON DELETE CASCADE,
            host_id INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
            misses  INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_hyperv_machines_host_id ON hyperv_machines (host_id)")
    await db.commit()
