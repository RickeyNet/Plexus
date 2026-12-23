"""
Migration 0232: stored NX-OS images get their own platform.

An uploaded NX-OS image was recorded as ``iosxe`` with the first three
numbers of its name as the version (``10.6.2``). A campaign offers a device
only the images of its platform, so ``upgrade_images`` rows whose file name is
an NX-OS one become ``nxos``, with the version written as the switch writes it
(``10.6(2)``). A version someone typed in is kept. Idempotent.
"""

from __future__ import annotations

import re

from netcontrol.drivers import get_driver

VERSION = 232
DESCRIPTION = "Stored NX-OS software images get the platform nxos and the release their name carries"


async def up(db) -> None:
    driver = get_driver("cisco_nxos")
    cursor = await db.execute("SELECT id, filename, version FROM upgrade_images WHERE platform IN ('iosxe', '')")
    for row in await cursor.fetchall():
        image_id, filename, version = row["id"], row["filename"], row["version"]
        if not driver.upgrade_claims_file(filename):
            continue
        guessed = re.search(r"\d+\.\d+\.\d+", filename)
        if not version or (guessed and version == guessed.group()):
            version = driver.upgrade_image_version(filename) or version
        await db.execute(
            "UPDATE upgrade_images SET platform = ?, version = ? WHERE id = ?",
            (driver.image_platform, version or "", image_id),
        )
    await db.commit()
