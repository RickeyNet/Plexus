"""
Migration 0277: bind clusters and virtual machines to the source that found
them.

A cluster or a virtual machine a hypervisor source (a VMware vCenter or an
ESXi host, ``meraki_orgs`` provider ``vsphere``) found is told apart from
every other record by the source and by the identity the source gives it,
never by its name, its host or an address. The cloud columns stay empty on
these records: ``cloud_key`` and ``cloud_resource_uid`` belong to the cloud
sync.

Adds:

  - clusters.source_id, virtual_machines.source_id - the source
    (``meraki_orgs.id``); cleared when the source is deleted, so the record
    stays.
  - clusters.source_uid - the source's reference of the compute resource
    (``ClusterComputeResource:domain-c10``); ``''`` for every other cluster.
  - virtual_machines.source_uid - the machine's instance UUID, lower case;
    ``''`` for every other machine.
  - one record per ``(source_id, source_uid)`` when the identity is set.
  - cluster_host_sources - where the sync last placed a host a source
    reports: ``source_id`` and ``host_uid`` (the source's reference of the
    host), the ``cluster_id`` and the inventory ``host_id`` it linked. The
    sync writes a membership only when this placement changes, so a
    membership a person removed is not put back. Rows go with the source,
    the cluster or the host.

Existing rows get NULL and ``''``. Every step is idempotent.
"""

from __future__ import annotations

VERSION = 277
DESCRIPTION = "Bind clusters and virtual machines to the source that found them"

_TABLES = ("clusters", "virtual_machines")


async def up(db) -> None:
    # clusters and virtual_machines are created by migration 0100, not the
    # base SCHEMA, so their columns live in the migrations alone (a fresh
    # database runs them too).
    await db.execute(
        # rules: allow migration-column-in-schema -- clusters is not in the base SCHEMA (migration 0100)
        "ALTER TABLE clusters ADD COLUMN IF NOT EXISTS source_id INTEGER REFERENCES meraki_orgs(id) ON DELETE SET NULL"
    )
    # rules: allow migration-column-in-schema -- clusters is not in the base SCHEMA (migration 0100)
    await db.execute("ALTER TABLE clusters ADD COLUMN IF NOT EXISTS source_uid TEXT NOT NULL DEFAULT ''")
    await db.execute(
        # rules: allow migration-column-in-schema -- virtual_machines is not in the base SCHEMA (migration 0100)
        "ALTER TABLE virtual_machines ADD COLUMN IF NOT EXISTS source_id INTEGER "
        "REFERENCES meraki_orgs(id) ON DELETE SET NULL"
    )
    # rules: allow migration-column-in-schema -- virtual_machines is not in the base SCHEMA (migration 0100)
    await db.execute("ALTER TABLE virtual_machines ADD COLUMN IF NOT EXISTS source_uid TEXT NOT NULL DEFAULT ''")
    for table in _TABLES:
        await db.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_source_uid "
            f"ON {table} (source_id, source_uid) WHERE source_uid <> ''"
        )
        await db.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_source_id ON {table} (source_id)")

    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS cluster_host_sources (
            source_id  INTEGER NOT NULL REFERENCES meraki_orgs(id) ON DELETE CASCADE,
            host_uid   TEXT NOT NULL,
            cluster_id INTEGER NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
            host_id    INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (source_id, host_uid)
        )
        """
    )
    await db.commit()
