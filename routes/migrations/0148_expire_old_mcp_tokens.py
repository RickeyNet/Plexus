"""
Migration 0148: give every active AI access (MCP) token an expiry date.

A token created before an expiry date was required has ``expires_at = ''``
and never expires. Every such token that is not revoked
(``revoked_at = ''``) gets an expiry date 90 days from the day this
migration runs (UTC, ``YYYY-MM-DD``), the same lifetime a new token gets
by default. Revoked tokens are left as they are.

Running it again changes nothing: the updated rows have a date.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

VERSION = 148
DESCRIPTION = "Give active MCP tokens without an expiry date one 90 days ahead"

# Frozen copy of netcontrol.mcp.auth.TOKEN_DEFAULT_DAYS at the time of writing.
_DEFAULT_DAYS = 90


async def up(db) -> None:
    expires_at = (datetime.now(UTC).date() + timedelta(days=_DEFAULT_DAYS)).isoformat()
    await db.execute(
        "UPDATE mcp_tokens SET expires_at = ? WHERE expires_at = '' AND revoked_at = ''",
        (expires_at,),
    )
    await db.commit()
