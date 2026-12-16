"""
Migration 0221: endpoint tracking (``netcontrol/routes/endpoint_tracking.py``,
``routes/db/endpoint_tracking.py``).

- ``mac_known_addresses``: every MAC address ever seen, per switch (or Meraki
  network) and VLAN. Filled here with what the MAC tables, the MAC history
  and the Meraki clients hold, so nothing already seen counts as new.
- ``mac_watches``: the watch list. ``mac_new_rules``: the new-address rules.
- ``switch_port_use``: when each switch port was first read and last used.

All are also in the base schema (``routes.database.SCHEMA``), which runs
first. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 221
DESCRIPTION = "Endpoint tracking"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS mac_known_addresses (
               id               BIGINT PRIMARY KEY AUTOINCREMENT,
               mac_address      TEXT    NOT NULL,
               place            TEXT    NOT NULL,
               vlan             INTEGER NOT NULL DEFAULT 0,
               host_id          INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
               first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               pending          INTEGER NOT NULL DEFAULT 0,
               UNIQUE (mac_address, place, vlan)
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_mac_known_place ON mac_known_addresses (place)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_mac_known_host ON mac_known_addresses (host_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_mac_known_pending ON mac_known_addresses (id) WHERE pending = 1")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS mac_watches (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               mac_address      TEXT    NOT NULL UNIQUE,
               name             TEXT    NOT NULL,
               alert_appears    INTEGER NOT NULL DEFAULT 1,
               alert_moves      INTEGER NOT NULL DEFAULT 1,
               absent_hours     INTEGER NOT NULL DEFAULT 24,
               severity         TEXT    NOT NULL DEFAULT 'warning',
               location_key     TEXT    NOT NULL DEFAULT '',
               location_text    TEXT    NOT NULL DEFAULT '',
               location_uplink  INTEGER NOT NULL DEFAULT 0,
               host_id          INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
               vlan             INTEGER NOT NULL DEFAULT 0,
               ip_address       TEXT    NOT NULL DEFAULT '',
               last_seen_at     TIMESTAMPTZ,
               missing_since    TIMESTAMPTZ,
               created_by       TEXT    NOT NULL DEFAULT '',
               created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_mac_watches_host ON mac_watches (host_id)")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS mac_new_rules (
               id               INTEGER PRIMARY KEY AUTOINCREMENT,
               name             TEXT    NOT NULL,
               enabled          INTEGER NOT NULL DEFAULT 1,
               scope            TEXT    NOT NULL DEFAULT 'all',
               scope_ids        TEXT    NOT NULL DEFAULT '[]',
               vlans            TEXT    NOT NULL DEFAULT '[]',
               skip_randomized  INTEGER NOT NULL DEFAULT 0,
               severity         TEXT    NOT NULL DEFAULT 'warning',
               learn_until      TIMESTAMPTZ,
               created_by       TEXT    NOT NULL DEFAULT '',
               created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_mac_new_rules_name ON mac_new_rules (LOWER(name))")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS switch_port_use (
               host_id          INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               port_key         TEXT    NOT NULL,
               first_read_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
               last_used_at     TIMESTAMPTZ,
               PRIMARY KEY (host_id, port_key)
           )"""
    )
    for table in ("mac_address_table", "mac_tracking_history"):
        await db.execute(
            f"""INSERT INTO mac_known_addresses (mac_address, place, vlan, host_id)
                SELECT DISTINCT LOWER(mac_address), 'h:' || CAST(host_id AS TEXT), COALESCE(vlan, 0), host_id
                FROM {table} WHERE mac_address <> ''
                ON CONFLICT DO NOTHING"""  # nosec B608 - fixed table names
        )
    await db.execute(
        """INSERT INTO mac_known_addresses (mac_address, place, vlan)
           SELECT DISTINCT LOWER(mac_address), 'm:' || CAST(org_ref AS TEXT) || ':' || network_id, COALESCE(vlan, 0)
           FROM meraki_clients WHERE mac_address <> ''
           ON CONFLICT DO NOTHING"""
    )
    await db.commit()
