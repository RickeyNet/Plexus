"""
Migration 0163: DHCP pool utilization monitoring.

Adds ``dhcp_pools`` (``netcontrol.dhcp_pools``, ``routes.db.dhcp_pools``):
one row per DHCP pool a source reports (a Cisco IOS / IOS XE pool read over
the CLI, a Meraki appliance's DHCP subnet, a scope of an IPAM DHCP server:
Kea, Windows, Infoblox or an OPNsense firewall's ranges), keyed by a stable
``pool_key``, with its size, use and alert level. ``host_id`` (the inventory
host the pool is on, when there is one) and ``dhcp_server_id`` (the IPAM
DHCP server it comes from) cascade: the pool goes with its host or server.

Adds ``dhcp_pool_samples``: the pool's size and use at each read, kept for
the monitoring ``retention_days``; samples go with their pool.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 163
DESCRIPTION = "Add dhcp_pools and dhcp_pool_samples"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS dhcp_pools (
            id               SERIAL PRIMARY KEY,
            pool_key         TEXT    NOT NULL,
            source           TEXT    NOT NULL,
            source_ref       TEXT    NOT NULL,
            host_id          INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
            dhcp_server_id   INTEGER REFERENCES dhcp_servers(id) ON DELETE CASCADE,
            device_name      TEXT    NOT NULL DEFAULT '',
            site             TEXT    NOT NULL DEFAULT '',
            pool_name        TEXT    NOT NULL DEFAULT '',
            subnet           TEXT    NOT NULL DEFAULT '',
            address_range    TEXT    NOT NULL DEFAULT '',
            vlan             TEXT    NOT NULL DEFAULT '',
            size             INTEGER NOT NULL DEFAULT 0,
            used             INTEGER NOT NULL DEFAULT 0,
            free             INTEGER NOT NULL DEFAULT 0,
            utilization_pct  DOUBLE PRECISION NOT NULL DEFAULT 0,
            level            TEXT    NOT NULL DEFAULT 'ok',
            level_since      TIMESTAMPTZ,
            first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_dhcp_pools_key ON dhcp_pools (pool_key)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_dhcp_pools_source ON dhcp_pools (source_ref)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_dhcp_pools_host ON dhcp_pools (host_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS dhcp_pool_samples (
            id          BIGSERIAL PRIMARY KEY,
            pool_id     INTEGER NOT NULL REFERENCES dhcp_pools(id) ON DELETE CASCADE,
            sampled_at  TIMESTAMPTZ NOT NULL,
            size        INTEGER NOT NULL DEFAULT 0,
            used        INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_dhcp_pool_samples_pool ON dhcp_pool_samples (pool_id, sampled_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_dhcp_pool_samples_at ON dhcp_pool_samples (sampled_at)")
    await db.commit()
