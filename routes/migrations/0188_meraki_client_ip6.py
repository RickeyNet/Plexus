"""
Migration 0188: Meraki clients, the client's IPv6 address.

Adds to ``meraki_clients``:

- ``ip6_address``: the client's global IPv6 address, Meraki's ``ip6`` of the
  network's client list, as canonical text ('' = none). Its link-local
  address (``ip6Local``) is not stored: no subnet holds it.

No backfill: '' until the next collection that reads the network's clients.
A collection that reports no IPv6 address keeps the stored one, as for
``ip_address``.

Written by ``netcontrol/integrations/meraki/clients.py`` (``client_records``)
through ``routes/db/meraki.py``; IPAM counts it as an address seen live
(``routes/db/ipam.py``). Idempotent.
"""

from __future__ import annotations

VERSION = 188
DESCRIPTION = "Meraki clients: the client's IPv6 address (ip6_address)"


async def up(db) -> None:
    # meraki_clients is created by migration 0065, not the base SCHEMA, so
    # its columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- meraki_clients is not in the base SCHEMA (migration 0065)
    await db.execute("ALTER TABLE meraki_clients ADD COLUMN IF NOT EXISTS ip6_address TEXT NOT NULL DEFAULT ''")
    await db.commit()
