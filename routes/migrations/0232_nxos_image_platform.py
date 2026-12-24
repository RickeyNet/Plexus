"""
Migration 0232: stored NX-OS images get their own platform.

An uploaded NX-OS image was recorded as ``iosxe`` with the first three
numbers of its name as the version (``10.6.2``). A campaign offers a device
only the images of its platform, so ``upgrade_images`` rows whose file name is
an NX-OS one become ``nxos``, with the version written as the switch writes it
(``10.6(2)``). A version someone typed in is kept. Idempotent.

The name rules are written out here, not taken from the NX-OS driver: a later
change to the driver must not change what this migration does.
"""

from __future__ import annotations

import re

VERSION = 232
DESCRIPTION = "Stored NX-OS software images get the platform nxos and the release their name carries"

# ``nxos64-cs.10.6.2.F.bin``, ``nxos.9.3.16.bin``, ``nxos.7.0.3.I7.9.bin``.
_IMAGE_NAME = re.compile(
    r"(?:nxos64-cs|nxos64-msll|nxos64-s1|nxos64-s1-dpu|nxos64-msx|nxos)"
    r"\.([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})([a-z]{0,2})"
    r"(?:\.([A-Z][0-9]{1,2})\.([0-9]{1,4})([a-z]{0,2}))?(?:\.[FM])?\.bin"
)


def _release(filename: str) -> str | None:
    """The release a file name carries, as the switch writes it: ``10.6(2)``,
    ``7.0(3)I7(9)``."""
    found = _IMAGE_NAME.fullmatch(filename)
    if not found:
        return None
    major, minor, maintenance, letters, train, rebuild, rebuild_letters = found.groups()
    release = f"{int(major)}.{int(minor)}({int(maintenance)}{letters})"
    return f"{release}{train}({int(rebuild)}{rebuild_letters})" if train else release


async def up(db) -> None:
    cursor = await db.execute("SELECT id, filename, version FROM upgrade_images WHERE platform IN ('iosxe', '')")
    for row in await cursor.fetchall():
        image_id, filename, version = row["id"], row["filename"], row["version"]
        if not filename.lower().startswith(("nxos", "n9000-epld")):
            continue
        guessed = re.search(r"\d+\.\d+\.\d+", filename)
        if not version or (guessed and version == guessed.group()):
            version = _release(filename) or version
        await db.execute(
            "UPDATE upgrade_images SET platform = 'nxos', version = ? WHERE id = ?",
            (version or "", image_id),
        )
    await db.commit()
