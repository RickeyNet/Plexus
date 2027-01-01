"""Persist remote request pauses across Manager collection handoffs."""

VERSION = 287
DESCRIPTION = "Share Manager rate limits across successive collection leases"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS session_lock_cooldowns (
               lock_space   INTEGER NOT NULL,
               lock_name    TEXT NOT NULL,
               until_epoch  DOUBLE PRECISION NOT NULL,
               PRIMARY KEY (lock_space, lock_name)
           )"""
    )
    await db.commit()
