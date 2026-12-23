"""
Migration 0233: the upgrade campaign's Upgrade EPLD step (Cisco NX-OS).

Adds to ``upgrade_devices``:
  - epld_status - the device's state in the optional step (``pending``,
    ``running``, ``completed``, ``skipped`` when the step does not apply,
    ``held`` when it waits for its vPC pair to be healthy, ``failed``,
    ``cancelled``).
  - epld_state - JSON: ``step`` (``sent``, ``passed`` or ``failed`` once the
    install was sent) and the vPCs that were up before the first switch of the
    pair reloaded, so that the order of a pair survives a restart.

An EPLD image uploaded before Plexus knew them was stored as a software image
(``iosxe``, or ``nxos`` after migration 0232). It gets the platform
``nxos_epld``, so that no campaign offers it as the NX-OS image, and the
release its name carries; a version someone typed in is kept. Idempotent.
"""

from __future__ import annotations

import re

from netcontrol.drivers import get_driver

VERSION = 233
DESCRIPTION = "Upgrade EPLD step of upgrade devices, and stored EPLD images get the platform nxos_epld"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS epld_status TEXT NOT NULL DEFAULT 'pending'")
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS epld_state TEXT NOT NULL DEFAULT '{}'")
    driver = get_driver("cisco_nxos")
    cursor = await db.execute(
        "SELECT id, filename, version FROM upgrade_images WHERE platform IN ('iosxe', 'nxos', '')"
    )
    for row in await cursor.fetchall():
        release = driver.upgrade_epld_image_version(row["filename"])
        if release is None:
            continue
        guessed = re.search(r"\d+\.\d+\.\d+", row["filename"])
        version = row["version"]
        if not version or (guessed and version == guessed.group()):
            version = release
        await db.execute(
            "UPDATE upgrade_images SET platform = ?, version = ? WHERE id = ?",
            (driver.epld_image_platform, version, row["id"]),
        )
    await db.commit()
