"""
routing_state_capture.py -- Read a device's routing state over SSH and store it.

Shared by the monitoring poll (``netcontrol.routes.monitoring``) and the
topology inventory collection (``netcontrol.routes.inventory_collection``):
both read it on the session they already hold, after the route table, with
the commands ``netcontrol.routing_state`` names for the platform (each on
the driver's allow list), and write a ``routing_state_captures`` row per
kind only when the parsed state changed since the host's latest of that
kind. No session is opened here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from typing import Any

import routes.database as db

from netcontrol import routing_state
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.routing_state")

# The least time worth starting a read with.
_MIN_BUDGET_SECONDS = 5.0


def read_routing_state(
    conn: Any,
    device_type: str | None,
    read_timeout: float,
    *,
    budget_seconds: float | None = None,
    max_chars: int | None = None,
) -> routing_state.Outputs | None:
    """Blocking: send the routing state commands of ``device_type`` on an
    open session. Returns ``{command: (output, error type)}``: empty for a
    platform with nothing to read, which is still stored (every kind
    ``unknown``). ``None``: the budget was too small to start, so nothing was
    asked and nothing is to be stored.

    Best effort and bounded: with ``budget_seconds`` the reads stop when it
    is spent, with ``max_chars`` when that much was read, and after the
    first command that fails (a timed-out read leaves the session mid
    answer). What was not read is marked ``NotRead``, so its kind is not
    stored and the host's last capture of it stays.
    """
    if budget_seconds is not None and budget_seconds < _MIN_BUDGET_SECONDS:
        return None
    deadline = None if budget_seconds is None else time.monotonic() + budget_seconds
    outputs: routing_state.Outputs = {}
    stopped = False
    read_chars = 0
    for _round in range(routing_state.MAX_ROUNDS):
        commands = routing_state.next_commands(device_type, outputs)
        if not commands:
            break
        for command in commands:
            remaining = None if deadline is None else deadline - time.monotonic()
            if stopped or (remaining is not None and remaining <= 1.0) or (max_chars and read_chars >= max_chars):
                outputs[command] = ("", "NotRead")
                continue
            timeout = read_timeout if remaining is None else min(read_timeout, remaining)
            try:
                text = str(conn.send_command(command, read_timeout=timeout) or "")
            except Exception as exc:  # noqa: BLE001 - the kinds already read are still stored
                LOGGER.debug("routing state: '%s' not read: %s", command, type(exc).__name__)
                outputs[command] = ("", type(exc).__name__)
                stopped = True
                continue
            read_chars += len(text)
            outputs[command] = (text, "")
    return outputs


async def store_routing_state(
    host_id: int, device_type: str | None, outputs: routing_state.Outputs, keep: Iterable[str] = ()
) -> dict[str, str]:
    """Parse what ``read_routing_state`` returned and write a row for each
    kind whose state differs from the host's latest of it.

    Returns, per kind: ``written``; ``unchanged`` (the latest row's
    ``checked_at`` is set); ``not_read`` (the device did not answer: nothing
    is written, and the last capture stays). A platform the kind cannot be
    read from is written once as ``unknown``, like any other state.
    """
    # Parsing a large link-state database or BGP table is CPU work.
    records = await asyncio.to_thread(routing_state.parse, device_type, outputs, tuple(keep))
    latest = await db.get_latest_routing_state(host_id)
    outcome: dict[str, str] = {}
    for kind, record in records.items():
        if record is None:
            outcome[kind] = "not_read"
            continue
        state_hash = routing_state.state_hash(record)
        previous = latest.get(kind)
        if previous is not None and previous["state_hash"] == state_hash:
            await db.touch_routing_state_capture(int(previous["id"]))
            outcome[kind] = "unchanged"
            continue
        await db.create_routing_state_capture(
            host_id,
            kind,
            str(record["status"]),
            str(record["reason"])[:500],
            bool(record["truncated"]),
            routing_state.state_json(record),
            state_hash,
        )
        outcome[kind] = "written"
    return outcome
