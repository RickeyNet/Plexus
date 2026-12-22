"""
Migration 0180: store IPAM address history under canonical addresses.

``ipam_ip_history.address`` held the text an inventory host or an IPAM
allocation was given (``2001:0DB8:0:0::1``, ``2001:db8::1``, or an
interface such as ``192.0.2.1/24``), so the history of one address was
split by spelling and a lookup in another spelling found nothing. The
history now keeps and looks up the canonical text
(``routes.db.ipam._history_address``); this rewrites the rows stored
before. Text that is no address is left as it is. Idempotent: a second
run finds every address already canonical.
"""

from __future__ import annotations

import ipaddress

VERSION = 180
DESCRIPTION = "Store IPAM address history under canonical addresses"


def _canonical(text: str) -> str | None:
    stripped = text.strip()
    try:
        if "/" in stripped:
            return str(ipaddress.ip_interface(stripped).ip)
        return str(ipaddress.ip_address(stripped))
    except ValueError:
        return None


async def up(db) -> None:
    cursor = await db.execute("SELECT DISTINCT address FROM ipam_ip_history")
    for row in await cursor.fetchall():
        stored = row[0]
        canonical = _canonical(stored or "")
        if canonical is not None and canonical != stored:
            await db.execute("UPDATE ipam_ip_history SET address = ? WHERE address = ?", (canonical, stored))
    await db.commit()
