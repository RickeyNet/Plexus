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

The name rules are written out here, not taken from the NX-OS driver: a later
change to the driver must not change what this migration does.
"""

from __future__ import annotations

import re

VERSION = 233
DESCRIPTION = "Upgrade EPLD step of upgrade devices, and stored EPLD images get the platform nxos_epld"

# ``n9000-epld.10.5.2.F.img``, ``n9000-epld.7.0.3.I7.9.img``.
_EPLD_NAME = re.compile(
    r"n9000-epld\.([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})([a-z]{0,2})"
    r"(?:\.([A-Z][0-9]{1,2})\.([0-9]{1,4})([a-z]{0,2}))?(?:\.[FM])?\.img"
)


def _release(filename: str) -> str | None:
    """The release an EPLD file name carries, as the switch writes it, None
    for any other file."""
    found = _EPLD_NAME.fullmatch(filename)
    if not found:
        return None
    major, minor, maintenance, letters, train, rebuild, rebuild_letters = found.groups()
    release = f"{int(major)}.{int(minor)}({int(maintenance)}{letters})"
    return f"{release}{train}({int(rebuild)}{rebuild_letters})" if train else release


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS epld_status TEXT NOT NULL DEFAULT 'pending'")
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS epld_state TEXT NOT NULL DEFAULT '{}'")
    cursor = await db.execute(
        "SELECT id, filename, version FROM upgrade_images WHERE platform IN ('iosxe', 'nxos', '')"
    )
    for row in await cursor.fetchall():
        release = _release(row["filename"])
        if release is None:
            continue
        guessed = re.search(r"\d+\.\d+\.\d+", row["filename"])
        version = row["version"]
        if not version or (guessed and version == guessed.group()):
            version = release
        await db.execute(
            "UPDATE upgrade_images SET platform = 'nxos_epld', version = ? WHERE id = ?",
            (version, row["id"]),
        )
    await db.commit()
