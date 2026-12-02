"""
Migration 0167: monitoring mode per inventory group and host, and the link
from a host to the topology source entity it was imported from.

Adds:
  - inventory_groups.monitoring_mode - how the group's hosts are monitored:
    ``full`` (ping, SNMP and SSH as before), ``ping`` (ICMP only),
    ``source`` (not polled: up/down from the topology source entity) or
    ``off`` (inventory record only). Existing groups get ``full``, so
    nothing changes on upgrade.
  - hosts.monitoring_mode - the host's own mode, or NULL to use its
    group's.
  - hosts.source_provider, hosts.source_org_ref, hosts.source_device_id -
    the topology source device the host is (provider key, ``meraki_orgs``
    id of the source, node id of the device; ``entity_id`` of its
    ``topology_entity_state`` device row). Set by the source import
    (``netcontrol/routes/source_import.py``) and by the best-effort match
    of ``netcontrol.monitored_hosts.backfill_source_links``. Empty / NULL:
    no link.

The effective mode and its rules are ``netcontrol.monitoring_mode``.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 167
DESCRIPTION = "Add monitoring mode per group and host, and the host's topology source link"


async def up(db) -> None:
    await db.execute(
        "ALTER TABLE inventory_groups ADD COLUMN IF NOT EXISTS monitoring_mode TEXT NOT NULL DEFAULT 'full'"
    )
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS monitoring_mode TEXT")
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS source_provider TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS source_org_ref INTEGER")
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS source_device_id TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_hosts_source_link ON hosts (source_provider, source_org_ref, source_device_id)"
    )
    await db.commit()
