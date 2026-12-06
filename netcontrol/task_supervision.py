"""Supervision of fire-and-forget asyncio tasks.

asyncio keeps only a weak reference to a pending task, so a task nobody
holds can be garbage-collected before it runs, and an exception it raises
is reported only when the task object is collected, if at all.
``supervise_task`` holds a strong reference until the task is done and logs
an exception that escapes it. Every task the code starts and does not await
or cancel itself goes through it.

This module imports nothing from the route layer, so low-level modules and
route modules can both use it; ``netcontrol.routes.shared`` re-exports it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.tasks")

# Strong references to supervised tasks that have no owner set of their own.
# Tasks remove themselves on completion.
_supervised_tasks: set[asyncio.Future[Any]] = set()


def supervise_task[F: asyncio.Future[Any]](task: F, label: str, *, group: set[asyncio.Future[Any]] | None = None) -> F:
    """Hold a strong reference to ``task`` until it is done and log an
    exception that escapes it, named by ``label``. A cancelled task is not
    logged. ``group`` is a set the caller keeps (to wait for its tasks at
    shutdown, for example); the reference is held there instead of in the
    module's set. Returns ``task``."""
    refs = _supervised_tasks if group is None else group
    refs.add(task)

    def _done(t: asyncio.Future[Any]) -> None:
        refs.discard(t)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            LOGGER.error("%s crashed: %s", label, exc, exc_info=exc)

    task.add_done_callback(_done)
    return task
