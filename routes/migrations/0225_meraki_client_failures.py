"""
Migration 0225: Meraki clients, the onboarding failures the vendor reported.

Adds to ``meraki_clients``:

- ``onboarding_failures``: JSON text of the client's failed association,
  authentication and DHCP counts and latest failure, from its network's
  failed connections read (NULL = not read: unknown, which zero counts are
  not).

No backfill: NULL until the next collection that reads the network. A
collection that does not read it clears the stored one, like ``signal_dbm``.

Written by ``netcontrol/integrations/meraki/clients.py`` (``client_records``)
through ``routes/db/meraki.py``; read by the wireless client search
(``netcontrol/routes/wireless.py``). Idempotent.
"""

from __future__ import annotations

VERSION = 225
DESCRIPTION = "Meraki clients: the onboarding failures the vendor reported (onboarding_failures)"


async def up(db) -> None:
    # meraki_clients is created by migration 0065, not the base SCHEMA, so
    # its columns live in the migrations alone (a fresh database runs them too).
    # rules: allow migration-column-in-schema -- meraki_clients is not in the base SCHEMA (migration 0065)
    await db.execute("ALTER TABLE meraki_clients ADD COLUMN IF NOT EXISTS onboarding_failures TEXT")
    await db.commit()
