"""
Migration 0149: add users.last_active_at for the idle rule of external accounts.

An enabled account of an external sign-in (LDAP, RADIUS, TACACS+, OIDC,
SAML) without activity for ``external_idle_days`` is disabled
(``netcontrol.idle_accounts``). The column holds the last sign-in, or the
time an admin re-enabled the account (UTC ``YYYY-MM-DD HH:MM:SS``, '' =
none yet).

Every row without a value gets the time of the upgrade, so the idle clock
of existing accounts starts then and nobody is disabled before the limit
has passed after it. Running it again changes nothing: the rows have a
value.
"""

from __future__ import annotations

from datetime import UTC, datetime

VERSION = 149
DESCRIPTION = "Add users.last_active_at, set to the time of the upgrade"


async def up(db) -> None:
    await db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_at TEXT NOT NULL DEFAULT ''")
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute("UPDATE users SET last_active_at = ? WHERE last_active_at = ''", (now,))
    await db.commit()
