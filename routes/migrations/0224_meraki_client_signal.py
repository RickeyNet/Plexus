"""
Migration 0224: Meraki clients, the signal the vendor reported.

Adds to ``meraki_clients``:

- ``signal_dbm``: the client's signal strength in dBm as the collection's
  client record gave it (NULL = the vendor reported none: unknown, never 0).

No backfill: NULL until the next collection that reads the network's clients.
Unlike an address, a collection that reports no signal clears the stored one,
so a stale reading is not shown as current.

Written by ``netcontrol/integrations/meraki/clients.py`` (``client_records``)
through ``routes/db/meraki.py``; read by the wireless client search
(``netcontrol/routes/wireless.py``). Idempotent.
"""

from __future__ import annotations

VERSION = 224
DESCRIPTION = "Meraki clients: the signal strength the vendor reported (signal_dbm)"


async def up(db) -> None:
    # meraki_clients is created by migration 0065, not the base SCHEMA, so
    # its columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- meraki_clients is not in the base SCHEMA (migration 0065)
    await db.execute("ALTER TABLE meraki_clients ADD COLUMN IF NOT EXISTS signal_dbm INTEGER")
    await db.commit()
