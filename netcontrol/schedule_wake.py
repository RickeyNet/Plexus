"""The wait of a background loop whose schedule an admin can change.

A loop that runs a pass every N seconds of a setting waits on an
``asyncio.Event`` between passes. When an admin saves a new schedule the
route sets the event (``ScheduleWake.wake``), the loop reads the setting
again and measures the new interval from its last pass, so a shorter
interval that has already passed runs at once. ``run_on_schedule`` is that
loop; the IPAM sync (``_ipam_sync_loop`` in ``netcontrol/app.py``) and the
IPAM utilization snapshots (``netcontrol/ipam_snapshots.py``) use it.

This module imports nothing from the route layer, so route modules and the
modules they import can both use it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.schedule")


class ScheduleWake:
    """The event one scheduled loop waits on between passes. The loop makes
    it on its own event loop (``new``); a schedule change calls ``wake``."""

    def __init__(self) -> None:
        self._event: asyncio.Event | None = None

    def new(self) -> asyncio.Event:
        """A fresh event for the loop starting now (the last one is dropped)."""
        self._event = asyncio.Event()
        return self._event

    def wake(self) -> None:
        """Ask the loop to read its schedule again now (no loop yet: nothing)."""
        if self._event is not None:
            try:
                self._event.set()
            except RuntimeError:  # pragma: no cover - the loop that made it is gone
                pass


# The wait of the workflow engine's loop (``netcontrol.workflow_engine``).
# Here, and not in that module, because the job queue wakes it when a job
# ends and the engine imports the job queue.
WORKFLOW_ENGINE_WAKE = ScheduleWake()
FIX_MATCH_WAKE = ScheduleWake()


def claim_gap(interval_seconds: float, margin_seconds: float = 60.0) -> int:
    """The ``min_gap_seconds`` of ``db.claim_scheduled_run`` for a loop
    whose passes come every ``interval_seconds``: the interval less
    ``margin_seconds``, never under half of it. Servers that share the
    database then run one pass per interval between them, and the one
    whose pass comes a little early (sleep and jitter) still gets its
    claim."""
    interval = max(0.0, float(interval_seconds))
    return int(max(interval / 2, interval - max(0.0, float(margin_seconds))))


async def run_on_schedule(
    wake: ScheduleWake,
    interval_seconds: Callable[[], float],
    enabled: Callable[[], bool],
    run_pass: Callable[[], Awaitable[object]],
    *,
    name: str,
    pass_on_wake: bool = False,
) -> None:
    """Run ``run_pass`` every ``interval_seconds()`` while ``enabled()``,
    until cancelled. Both are read again at each wake and before each pass;
    the interval counts from the last pass (the first one comes a full
    interval after the start). ``pass_on_wake``: a wake runs a pass at once
    (a pass that decides itself whether it is due). A pass that fails is
    logged as ``name`` and the loop goes on."""
    event = wake.new()
    last_pass = time.monotonic()
    while True:
        event.clear()
        remaining = last_pass + max(0.0, float(interval_seconds())) - time.monotonic()
        if remaining > 0:
            try:
                await asyncio.wait_for(event.wait(), timeout=remaining)
                if not pass_on_wake:
                    continue
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(0)  # yield to the event loop even with no wait
        last_pass = time.monotonic()
        if not enabled():
            continue
        # Its heartbeat under ``name`` (System health); imported here, as
        # this module imports nothing from the route layer at load.
        from netcontrol import poller_health

        try:
            await poller_health.timed_pass(name, run_pass)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("%s: scheduled pass failed: %s", name, type(exc).__name__)
