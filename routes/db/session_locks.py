"""A named lock that every Plexus process on this database respects.

PostgreSQL drops it when the holder's connection ends, so a process that dies
leaves nothing to clean up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import routes.database as _dbcore
from routes.database import _LOGGER

__all__ = ["SessionLock"]

_RETRY_SECONDS = 5.0
_ANSWER_SECONDS = 15.0


class SessionLock:
    """``pg_try_advisory_lock(space, hashtext(name))`` on a connection of its
    own: it can be held for hours, so it takes none from the pool, and none of
    the ``get_db()`` rules (nesting, reset on release) apply to it.

    The lock is gone when that connection drops, and the holder is not told.
    Ask ``held()`` right before a step that must not run without it."""

    def __init__(self, space: int, name: str) -> None:
        self._space, self._name = space, name
        self._conn = None

    async def acquire(self, on_wait: Callable[[], Awaitable[None]] | None = None) -> None:
        """Wait for the lock; ``on_wait`` is called once when it is taken.
        Raises when the database cannot be reached."""
        await self.release()
        self._conn = conn = await _dbcore.asyncpg.connect(
            _dbcore.APP_DATABASE_URL,
            timeout=_ANSWER_SECONDS,
            command_timeout=_ANSWER_SECONDS,
            # An idle connection is kept open on the way, and the server soon
            # notices a holder that vanished without closing it.
            server_settings={"tcp_keepalives_idle": "60", "tcp_keepalives_interval": "15"},
        )
        try:
            while not await conn.fetchval("SELECT pg_try_advisory_lock($1, hashtext($2))", self._space, self._name):
                if on_wait is not None:
                    await on_wait()
                    on_wait = None
                await asyncio.sleep(_RETRY_SECONDS)
        except BaseException:
            await self.release()
            raise

    async def held(self) -> bool:
        """Whether the lock was held without a break since ``acquire``."""
        if self._conn is None:
            return False
        try:
            await self._conn.execute("SELECT 1")
        except Exception as exc:
            _LOGGER.warning("lock %s: its database connection was lost: %s", self._name, type(exc).__name__)
            await self.release()
            return False
        return True

    async def release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            await conn.close(timeout=5)
        except Exception as exc:
            _LOGGER.debug("lock %s: close failed: %s", self._name, exc)
            conn.terminate()
