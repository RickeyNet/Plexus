"""
Migration 0231: which pair an upgrade device belongs to.

Adds to ``upgrade_devices``:
  - pair_key - what both switches of a pair (Cisco vPC) show for it, so that
    two campaigns never upgrade the two at once. Empty for a device that is
    not in a pair.
  - pair_state - how far the device is in the pair's upgrade: ``waiting`` (the
    second switch, until someone confirms), ``touched`` (the install was
    sent), ``pending`` (upgraded, the comparison with its peer upgraded too
    still to come), ``passed``, ``lost`` (that comparison failed),
    ``failed`` (its own checks failed) or ``recheck`` (upgraded, but its peer
    has left that release since).

Both are stored so that the order survives a restart. Existing rows get an
empty text. Idempotent.
"""

from __future__ import annotations

VERSION = 231
DESCRIPTION = "Pair columns of upgrade devices (Cisco vPC peers are upgraded one at a time)"


async def up(db) -> None:
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS pair_key TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS pair_state TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_upgrade_devices_pair ON upgrade_devices (pair_key) WHERE pair_key <> ''"
    )
    await db.commit()
