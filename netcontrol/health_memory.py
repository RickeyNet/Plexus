"""The polled health checks' per-host memory, saved to the database so it
survives a restart.

The state-based checks remember things between polls: BGP peers seen
established, OSPF / EIGRP / IS-IS neighbors and IP SLA probes seen healthy
and the rows not healthy at the last poll (``routing_health``), HA units
seen OK, rows in a ``confirm`` state, HA roles and FortiGate cluster sizes
(``ha_health``), IPsec peers seen up and peers no longer tracked
(``ipsec_health``), LACP members seen bundled, spanning tree roots,
topology change counts and storm streaks (``layer2_health``), and the
counters and drop streaks of the last QoS read (``qos_health``, registered
with ``register``). Without it, a restart would hide a peer down across it,
resolve a gone neighbor's alert, miss a role change, and clear an open QoS
drop or storm alert only to raise it again.

A counter or streak is only worth comparing with while it is a few poll
intervals old (``poll_schedule.saved_state_fresh``): its part's
``restore`` drops an older one, so the first poll after a long downtime
gives no delta rather than one over the whole downtime.

The modules keep their memory in process (their rules stay synchronous)
and each exposes it as a part (``routing_health.MEMORIES``,
``ha_health.MEMORY``): ``dump(host_id)`` gives the host's rows
``{(kind, key): (value, time)}`` (value JSON-able, time on the module's
``time.monotonic()`` clock, or None for a row without one) and
``restore(...)`` puts one back, saying False for a row to drop (expired).
One table holds every part (``health_memory``, migration 0151): scope
``<part name>:<kind>``, key, JSON value and the time as a wall-clock
instant.

* ``ensure_loaded()`` reads the table once, before the first health read
  of the process. A row is put back only where the memory has none (what
  the process saw since is newer); expired rows are deleted. A failed load
  is tried again at the next poll.
* ``flush(host_id)`` after a host's health read writes the rows that
  changed: a row new or with another value, a row gone from memory
  (deleted), and a row whose time in memory is more than
  ``REFRESH_SECONDS`` (an hour) past the stored one. A poll that changed
  nothing writes nothing; "last seen" moves the stored time at most once
  an hour, against memory windows of 24 hours and 7 days.

Not saved: the empty-table memory of ``health_checks`` (columns a host
answered empty). After a restart a table read empty is "not read" for a
few polls (it raises and resolves nothing) and a device without a MIB is
walked again: extra walks, no wrong alert.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Protocol

import routes.database as db

from netcontrol import ha_health, ipsec_health, layer2_health, routing_health
from netcontrol.telemetry import redact_value

LOGGER = logging.getLogger("plexus.health_memory")

# How far the time in memory may run ahead of the stored one before the row
# is written again.
REFRESH_SECONDS = 3600.0

Rows = dict[tuple[str, str], tuple[Any, float | None]]


class MemoryPart(Protocol):
    name: str

    def dump(self, host_id: int) -> Rows: ...

    def restore(self, host_id: int, kind: str, key: str, value: Any, at: float | None) -> bool: ...


_PART_LIST: list[MemoryPart] = [
    *routing_health.MEMORIES,
    ha_health.MEMORY,
    ipsec_health.MEMORY,
    layer2_health.MEMORY,
]
PARTS: dict[str, MemoryPart] = {part.name: part for part in _PART_LIST}


def register(part: MemoryPart) -> None:
    """Add the part of a module this one cannot import (it imports
    ``health_checks``, which imports this module): called by that module
    when it is imported (``qos_health``)."""
    PARTS[part.name] = part


# What the table holds, as this process last read or wrote it:
# ``{host_id: {(scope, key): (value JSON, wall-clock time)}}``.
_STORED: dict[int, dict[tuple[str, str], tuple[str, float]]] = {}
_LOADED = False
_LOCK: asyncio.Lock | None = None


def forget() -> None:
    """Forget what was loaded, so the next poll loads again (tests). The
    table is left alone."""
    global _LOADED, _LOCK
    _LOADED = False
    _LOCK = None
    _STORED.clear()


def _clock_offset() -> float:
    """Wall-clock time minus the monotonic clock, now."""
    return time.time() - time.monotonic()


def _encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _host_rows(host_id: int, offset: float, wall_now: float) -> dict[tuple[str, str], tuple[str, float, bool]]:
    """A host's memory as table rows: ``{(scope, key): (value JSON, wall
    time, timed)}``; a row without a time gets ``wall_now``."""
    rows: dict[tuple[str, str], tuple[str, float, bool]] = {}
    for part in PARTS.values():
        for (kind, key), (value, at) in part.dump(host_id).items():
            timed = at is not None
            rows[(f"{part.name}:{kind}", key)] = (_encode(value), at + offset if at is not None else wall_now, timed)
    return rows


async def ensure_loaded() -> None:
    """Load the table into the memories once per process (see the module
    docstring). Never raises: a failure is logged and tried again."""
    global _LOADED, _LOCK
    if _LOADED:
        return
    lock = _LOCK
    if lock is None:
        lock = _LOCK = asyncio.Lock()
    async with lock:
        if _LOADED:
            return
        try:
            stored = await db.load_health_memory()
        except Exception as exc:  # noqa: BLE001 - the poll goes on with the memory it has
            LOGGER.warning("health memory: loading failed, trying again at the next poll: %s", redact_value(str(exc)))
            return
        offset = _clock_offset()
        drop: list[tuple[int, str, str]] = []
        for row in stored:
            host_id, scope, key = int(row["host_id"]), str(row["scope"]), str(row["item_key"])
            name, _, kind = scope.partition(":")
            part = PARTS.get(name)
            try:
                value = json.loads(row["value"])
            except (TypeError, ValueError):
                part = None
                value = None
            wall = float(row["seen_at"])
            if part is None or not part.restore(host_id, kind, key, value, wall - offset):
                drop.append((host_id, scope, key))
                continue
            _STORED.setdefault(host_id, {})[(scope, key)] = (_encode(value), wall)
        if drop:
            try:
                await db.save_health_memory((), drop)
            except Exception as exc:  # noqa: BLE001 - deleted again at the next load
                LOGGER.warning("health memory: deleting %d expired row(s) failed: %s", len(drop), redact_value(str(exc)))
        _LOADED = True
        LOGGER.info("health memory: loaded %d row(s), dropped %d", len(stored) - len(drop), len(drop))


async def flush(host_id: int) -> int:
    """Write what changed in a host's memory since it was last stored (see
    the module docstring); the number of rows written or deleted. Nothing
    before the table is loaded. Never raises."""
    if not _LOADED:
        return 0
    offset = _clock_offset()
    current = _host_rows(host_id, offset, time.time())
    stored = _STORED.get(host_id, {})
    upserts: list[tuple[int, str, str, str, float]] = []
    for (scope, key), (value, wall, timed) in current.items():
        old = stored.get((scope, key))
        if old is None or old[0] != value or (timed and wall - old[1] > REFRESH_SECONDS):
            upserts.append((host_id, scope, key, value, wall))
    deletes = [(host_id, scope, key) for scope, key in stored if (scope, key) not in current]
    if not upserts and not deletes:
        return 0
    try:
        written = await db.save_health_memory(upserts, deletes)
    except Exception as exc:  # noqa: BLE001 - written again at the next poll
        LOGGER.warning("health memory: saving host %s failed: %s", host_id, redact_value(str(exc)))
        return 0
    kept = {k: v for k, v in stored.items() if k in current}
    kept.update({(scope, key): (value, wall) for _host, scope, key, value, wall in upserts})
    if kept:
        _STORED[host_id] = kept
    else:
        _STORED.pop(host_id, None)
    return written
