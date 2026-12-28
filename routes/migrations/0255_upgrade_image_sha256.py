"""
Migration 0255: the SHA-256 of an upgrade image.

Adds ``upgrade_images.sha256_hash``, what a platform that checks images by
SHA-256 compares the copy on the device with. No backfill: '' until the next
upload, or the first transfer, computes it from the file. Idempotent.
"""

from __future__ import annotations

VERSION = 255
DESCRIPTION = "Upgrade images: SHA-256 of the server's copy"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_images ADD COLUMN IF NOT EXISTS sha256_hash TEXT NOT NULL DEFAULT ''")
    await db.commit()
