"""
Migration 0179: a status column for the upgrade campaign's Firmware (CPLD) phase.

Adds to ``upgrade_devices``:
  - cpld_status - the device's state in the optional "Firmware (CPLD)"
    phase (``pending``, ``running``, ``completed``, ``skipped`` when the
    phase does not apply to the device, ``manual`` when a person must act
    on the switch first, ``failed``, ``cancelled``).

Existing rows get ``pending``. Idempotent.
"""

from __future__ import annotations

VERSION = 179
DESCRIPTION = "Status column for the upgrade campaign's Firmware (CPLD) phase"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS cpld_status TEXT NOT NULL DEFAULT 'pending'")
    await db.commit()
