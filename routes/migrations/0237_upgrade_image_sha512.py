"""
Migration 0237: the SHA-512 of an upgrade image.

Adds ``upgrade_images.sha512_hash``, what a platform that checks images by
SHA-512 compares the copy on the device with. No backfill: '' until the next
upload, or the first transfer, computes it from the file. Idempotent.
"""

from __future__ import annotations

VERSION = 237
DESCRIPTION = "Upgrade images: SHA-512 of the server's copy"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_images ADD COLUMN IF NOT EXISTS sha512_hash TEXT NOT NULL DEFAULT ''")
    await db.commit()
