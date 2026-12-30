"""
Migration 0262: what a device reports over SNMP about its make and kind
(``netcontrol.device_recognition``, docs/monitoring.md "Device definitions").

Adds ``hosts.type_recognition``: the device type read from the device, how
sure that is and why, and whether it was applied, waits for a person as a
suggestion, or was accepted or dismissed (JSON; '' when nothing was read).
No host's device type changes.

Idempotent.
"""

from __future__ import annotations

VERSION = 262
DESCRIPTION = "Add the device type read from a device over SNMP and its suggestion"


async def up(db) -> None:
    await db.execute("ALTER TABLE hosts ADD COLUMN IF NOT EXISTS type_recognition TEXT NOT NULL DEFAULT ''")
    await db.commit()
