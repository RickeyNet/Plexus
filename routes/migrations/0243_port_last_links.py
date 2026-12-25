"""
Migration 0243: what each port was last connected to.

Adds ``port_last_links``: one row per port of an inventory host or a Meraki
device, with the CDP / LLDP neighbors last seen on it and the port-channel it
is a member of. ``topology_links`` holds only what the neighbor tables show
now, so a lost uplink leaves it within minutes; this keeps it, for the
interface down alert scope "Links between network devices".

Backfill: the CDP and LLDP rows of ``topology_links``, so an uplink known
before the update is known after it. A port that already has a row keeps it.

Logic: ``netcontrol/port_links.py``; storage: ``routes/db/port_links.py``.
Idempotent.
"""

from __future__ import annotations

import json

VERSION = 243
DESCRIPTION = "Remember the last neighbor and port-channel of each port (port_last_links)"


async def up(db) -> None:
    from netcontrol.interface_rules import port_key

    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS port_last_links (
            owner       TEXT    NOT NULL,
            host_id     INTEGER DEFAULT NULL REFERENCES hosts(id) ON DELETE CASCADE,
            org_ref     INTEGER DEFAULT NULL,
            device_id   TEXT    NOT NULL DEFAULT '',
            port_key    TEXT    NOT NULL,
            neighbors   TEXT    NOT NULL DEFAULT '[]',
            channel     TEXT    NOT NULL DEFAULT '',
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (owner, port_key)
        )
        """
    )
    # The base schema made the table without this key (meraki_orgs is a
    # migration table); named like the keys routes.database adds.
    await db.execute(
        "DO $$ BEGIN "
        "ALTER TABLE port_last_links ADD CONSTRAINT fk_port_last_links_org_ref_meraki_orgs "
        "FOREIGN KEY (org_ref) REFERENCES meraki_orgs(id) ON DELETE CASCADE; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_port_last_links_host ON port_last_links (host_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_port_last_links_org ON port_last_links (org_ref)")
    cursor = await db.execute(
        """SELECT source_host_id, source_interface, target_device_name, target_ip,
                  target_platform, target_capabilities, protocol
           FROM topology_links WHERE LOWER(protocol) IN ('cdp', 'lldp') ORDER BY id"""
    )
    ports: dict[tuple[int, str], list[dict]] = {}
    for host_id, interface, name, ip, platform, capabilities, protocol in await cursor.fetchall():
        key = port_key(str(interface or ""))
        if key:
            ports.setdefault((int(host_id), key), []).append(
                {
                    "name": name or "",
                    "ip": ip or "",
                    "platform": platform or "",
                    "capabilities": capabilities or "",
                    "protocol": str(protocol).lower(),
                }
            )
    if ports:
        await db.executemany(
            """INSERT INTO port_last_links (owner, host_id, port_key, neighbors) VALUES (?, ?, ?, ?)
               ON CONFLICT (owner, port_key) DO NOTHING""",
            [(f"host:{host}", host, key, json.dumps(found, sort_keys=True)) for (host, key), found in ports.items()],
        )
    await db.commit()
