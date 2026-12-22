"""Host health over time: each change of an inventory host's health state,
with its top reason then, kept in ``host_health_transitions``.

``record`` runs with the fleet checks at the end of each poll sweep
(``netcontrol.routes.monitoring._record_host_health``), once the sweep's
polls, alerts and reachability are stored. It works out the health of the
polled hosts as the pages do (``netcontrol.host_health.health_for_hosts``)
and stores a row for each host whose state is not its newest stored one. The
previous state is read from the database, never kept in memory, so a restart
adds nothing. A host's first row has the old state ``unknown``. A new top
reason at the same state is not a change.

``history`` reads one host's line over a window for the device Overview
(``GET /api/monitoring/hosts/{id}/health-history``): the state carried in at
the left edge, the changes inside it, and how far the host is tracked.
``trend`` is the Dashboard's network health figure and its line over time
(``GET /api/monitoring/health-trend``); ``rollup`` is the same history per
group, site or device type.

Covered: the hosts Plexus polls (monitoring mode ``full`` or ``ping``, address
confirmed) that have a poll. Nothing is recorded while polling is off.

What a reader must know about the stored reason (the keys of
``host_health.reason_fields``): it is worked out for every host, not for one
caller. It names only hosts of the host's own group, but a ``service`` reason
names a service that some readers of the host may not read
(``netcontrol.routes.services.service_readable`` on its ``subject`` id).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import host_health
from netcontrol.managed_targets import address_confirmed, split_by_confirmation
from netcontrol.routes import state
from netcontrol.routes.monitoring import annotate_host_reachability
from netcontrol.routes.services import service_readable
from netcontrol.service_status import iso_z, parse_utc

# The old state of a host's first row.
UNKNOWN = "unknown"


def stored_reason(health: Mapping[str, Any]) -> str | None:
    """The top reason of a host's health as stored: JSON with the common
    reason keys only. None when it has no reason."""
    reasons = health.get("reasons") or []
    if not reasons:
        return None
    return json.dumps({key: reasons[0].get(key) for key in host_health.reason_fields()})


async def record(host_ids: Iterable[int] | None = None) -> int:
    """Store the health state changes of the polled hosts (``host_ids``:
    only those). Returns how many changes were found. A fixed number of
    reads for any number of hosts, and a write only on a change."""
    rows, _awaiting = split_by_confirmation(await db.list_host_health_states(host_ids))
    if not rows:
        return 0
    await annotate_host_reachability(rows, {}, own_group=True)
    health = await host_health.health_for_hosts(rows, None)
    changes = []
    for row in rows:
        host_id = int(row["host_id"])
        old_state = str(row["last_state"] or UNKNOWN)
        new_state = health[host_id]["state"]
        if new_state != old_state:
            changes.append((host_id, int(row["last_id"] or 0), old_state, new_state, stored_reason(health[host_id])))
    await db.record_host_health_transitions(changes)
    return len(changes)


# What a reason that names a service the caller may not read says instead.
HIDDEN_SERVICE_MESSAGE = "A service this account cannot read"


async def _readable_reason(stored: str | None, readable: frozenset[int] | None, cache: dict[int, bool]) -> dict | None:
    """A stored top reason for a caller who reads ``readable`` hosts (None:
    every host). A ``service`` reason names a service by id; unless every
    member sits on a host the caller reads, only its kind and severity are
    kept (``cache``: the answer per service id, for one response)."""
    if not stored:
        return None
    try:
        reason = json.loads(stored)
    except ValueError:
        return None
    if not isinstance(reason, dict):
        return None
    subject = reason.get("subject") or {}
    if subject.get("type") != "service":
        return reason
    service_id = subject.get("id")
    if isinstance(service_id, int) and service_id not in cache:
        service = await db.get_service(service_id)
        cache[service_id] = service is not None and service_readable(service, readable)
    if isinstance(service_id, int) and cache[service_id]:
        return reason
    return {
        **host_health.reason_fields(),
        "kind": reason.get("kind"),
        "severity": reason.get("severity"),
        "since": reason.get("since"),
        "message": HIDDEN_SERVICE_MESSAGE,
    }


async def history(host_id: int, hours: int, readable: frozenset[int] | None, now: datetime | None = None) -> dict:
    """One host's health line over the last ``hours`` for a caller who reads
    ``readable`` hosts (None: every host).

    ``state_at_start`` is the state the window opens with: the newest change
    before it (None: none stored, the line starts at the first change, or is
    empty). ``changes`` are the changes inside it, oldest first, each with
    its ``reason``. ``tracked_until`` is how far the line may be drawn: the
    window's end while changes are recorded for the host; otherwise the host's
    newest poll (a stored state does not hold while nothing records changes:
    mode Source or Off, an unconfirmed address, or polling off), None when
    it was never polled."""
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=hours)
    data = await db.get_host_health_history(host_id, start)
    cache: dict[int, bool] = {}
    carried = data["carried"]
    # Changes are stored only while the host is polled, its address confirmed
    # and polling on; otherwise a stored state does not hold up to now.
    recording = bool(
        data["polled"]
        and address_confirmed({"address_confirmed": data["address_confirmed"]})
        and state.MONITORING_CONFIG.get("enabled")
    )
    tracked_until = now if recording else parse_utc(data["last_poll_at"])
    if tracked_until is not None:
        tracked_until = min(tracked_until, now)
    return {
        "host_id": host_id,
        "start": iso_z(start),
        "end": iso_z(now),
        "polled": recording,
        "tracked_until": iso_z(tracked_until),
        "state_at_start": carried["new_state"] if carried else None,
        "reason_at_start": await _readable_reason(carried["top_reason"], readable, cache) if carried else None,
        "changes": [
            {
                "at": iso_z(row["transition_at"]),
                "old_state": row["old_state"],
                "new_state": row["new_state"],
                "reason": await _readable_reason(row["top_reason"], readable, cache),
            }
            for row in data["changes"]
        ],
    }


# Worst last: the order a bucket's worst state is taken in.
STATE_ORDER = tuple(reversed(host_health.STATES))
ROLLUP_BY = ("group", "site", "device_type")


def _host_segments(
    data: Mapping[str, Any], start: datetime, now: datetime
) -> list[tuple[dict, list[tuple[datetime, str]]]]:
    """The ``(since, state)`` segments of each host of
    ``get_host_health_rollup_rows`` that is polled now (confirmed address,
    polling on), as its line runs to ``now``. A segment lasts until the next
    one. A host with no state at ``start`` begins at its first change, and one
    with no stored change at all has no segment."""
    if not state.MONITORING_CONFIG.get("enabled"):
        return []
    changes: dict[int, list[tuple[datetime, str]]] = {}
    for row in data["changes"]:
        at = parse_utc(row["transition_at"])
        if at is not None:
            changes.setdefault(int(row["host_id"]), []).append((min(at, now), row["new_state"]))
    lines = []
    for host in data["hosts"]:
        if not address_confirmed(host):
            continue
        opening = [(start, host["carried_state"])] if host["carried_state"] else []
        lines.append((host, opening + changes.get(int(host["host_id"]), [])))
    return lines


# Points of a health trend, whatever the window.
TREND_POINTS = 30


def _trend_points(lines: list[tuple[dict, list[tuple[datetime, str]]]], start: datetime, now: datetime) -> list[dict]:
    """The window from ``start`` to ``now`` cut into ``TREND_POINTS`` equal
    stretches for the hosts of ``lines`` (``_host_segments``), oldest first:
    ``at`` (the stretch's end), ``score`` (the percentage of the host time with
    a known state that was ``ok``; None: none known) and ``hosts`` (how many
    had a known state in it)."""
    width = (now - start) / TREND_POINTS
    ok_seconds = [0.0] * TREND_POINTS
    known_seconds = [0.0] * TREND_POINTS
    seen = [0] * TREND_POINTS
    for _host, segments in lines:
        in_stretch: set[int] = set()
        for index, (since, segment_state) in enumerate(segments):
            until = segments[index + 1][0] if index + 1 < len(segments) else now
            if segment_state not in STATE_ORDER or until <= since:
                continue
            first = max(int((since - start) / width), 0)
            for point in range(first, TREND_POINTS):
                left = start + width * point
                if left >= until:
                    break
                seconds = (min(until, left + width) - max(since, left)).total_seconds()
                if seconds <= 0:
                    continue
                in_stretch.add(point)
                known_seconds[point] += seconds
                if segment_state == "ok":
                    ok_seconds[point] += seconds
        for point in in_stretch:
            seen[point] += 1
    return [
        {
            "at": iso_z(start + width * (point + 1)),
            "score": round(100 * ok_seconds[point] / known_seconds[point], 1) if known_seconds[point] else None,
            "hosts": seen[point],
        }
        for point in range(TREND_POINTS)
    ]


async def trend(hours: int, readable: frozenset[int] | None, now: datetime | None = None) -> dict:
    """The network health figure and its trend over the last ``hours`` for the
    hosts the caller reads (``readable``; None: every host) that are polled
    now.

    ``score`` is the percentage of the hosts with a stored state that are
    ``ok`` now (None: no host has one). ``hosts`` counts the polled hosts,
    ``known`` those with a stored state and ``healthy`` those ``ok``;
    ``current`` is hosts per state (``unknown``: none stored yet). ``points``
    cuts the window into ``TREND_POINTS`` equal stretches, oldest first:
    ``at`` (the stretch's end), ``score`` (the percentage of the host time
    with a known state that was ``ok``; None: none known) and ``hosts`` (how
    many had a known state in it)."""
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=hours)
    lines = _host_segments(await db.get_host_health_rollup_rows(readable, start), start, now)
    current = dict.fromkeys((*STATE_ORDER, UNKNOWN), 0)
    for _host, segments in lines:
        latest = segments[-1][1] if segments else UNKNOWN
        current[latest if latest in current else UNKNOWN] += 1
    known = len(lines) - current[UNKNOWN]
    return {
        "hours": hours,
        "start": iso_z(start),
        "end": iso_z(now),
        "hosts": len(lines),
        "known": known,
        "healthy": current["ok"],
        "score": round(100 * current["ok"] / known, 1) if known else None,
        "current": current,
        "points": _trend_points(lines, start, now),
    }


def _latest_changes(data: Mapping[str, Any]) -> dict[int, tuple[Any, str | None]]:
    """``(at, top_reason)`` of the newest stored change of each host of
    ``get_host_health_rollup_rows``: the one its current state comes from."""
    latest = {
        int(host["host_id"]): (host["carried_at"], host["carried_reason"])
        for host in data["hosts"]
        if host["carried_state"]
    }
    for row in data["changes"]:
        latest[int(row["host_id"])] = (row["transition_at"], row["top_reason"])
    return latest


async def rollup(by: str, hours: int, readable: frozenset[int] | None, now: datetime | None = None) -> dict:
    """The stored health of the hosts the caller reads (``readable``; None:
    every host) over the last ``hours``, rolled up by inventory group
    (``by="group"``), site (``"site"``; hosts with no site are one bucket) or
    device type (``"device_type"``: ``id`` and ``name`` are the stored type,
    such as ``cisco_ios``).

    Only hosts Plexus polls now (confirmed address, polling on) are counted,
    as their line runs to the window's end. Per bucket: ``hosts``, ``current``
    (hosts per state now; ``unknown``: none stored yet), ``worst`` (the worst
    current state), ``seconds`` (host time in each state; a host counts from
    its state at the window's start, or its first stored change) and
    ``share`` (those as a percentage of the host time with a known state,
    None when there is none), ``points`` (the bucket's trend, as ``trend``'s)
    and ``flagged``: the hosts that are not ``ok`` now, worst first, the very
    hosts ``current`` counts in those states, each with ``host_id``,
    ``hostname``, ``ip_address``, ``state``, ``since`` (when it changed to
    that state) and ``reason`` (the top reason then; a ``service`` reason the
    caller may not read is blanked). Worst buckets first."""
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=hours)
    data = await db.get_host_health_rollup_rows(readable, start)
    buckets: dict[int | str | None, dict] = {}
    lines: dict[int | str | None, list] = {}
    changed = _latest_changes(data)
    cache: dict[int, bool] = {}
    for host, segments in _host_segments(data, start, now):
        if by == "group":
            key, name = host["group_id"], host["group_name"]
        elif by == "site":
            key, name = host["site_id"], host["site_name"] or "No site"
        else:
            key = name = host["device_type"]
        bucket = buckets.setdefault(
            key,
            {
                "id": key,
                "name": name,
                "hosts": 0,
                "current": dict.fromkeys((*STATE_ORDER, UNKNOWN), 0),
                "seconds": dict.fromkeys(STATE_ORDER, 0.0),
                "flagged": [],
            },
        )
        lines.setdefault(key, []).append((host, segments))
        bucket["hosts"] += 1
        current = segments[-1][1] if segments else UNKNOWN
        bucket["current"][current if current in bucket["current"] else UNKNOWN] += 1
        if current in STATE_ORDER and current != "ok":
            at, reason = changed[int(host["host_id"])]
            bucket["flagged"].append(
                {
                    "host_id": int(host["host_id"]),
                    "hostname": host["hostname"],
                    "ip_address": host["ip_address"],
                    "state": current,
                    "since": iso_z(at),
                    "reason": await _readable_reason(reason, readable, cache),
                }
            )
        for index, (since, segment_state) in enumerate(segments):
            until = segments[index + 1][0] if index + 1 < len(segments) else now
            if segment_state in bucket["seconds"]:
                bucket["seconds"][segment_state] += max((until - since).total_seconds(), 0.0)
    rows = []
    for key, bucket in buckets.items():
        bucket["points"] = _trend_points(lines[key], start, now)
        bucket["flagged"].sort(
            key=lambda h: (-STATE_ORDER.index(h["state"]), str(h["hostname"] or h["ip_address"]).lower(), h["host_id"])
        )
        total = sum(bucket["seconds"].values())
        bucket["share"] = {s: round(100 * v / total, 1) for s, v in bucket["seconds"].items()} if total else None
        bucket["seconds"] = {s: round(v) for s, v in bucket["seconds"].items()}
        present = [s for s in STATE_ORDER if bucket["current"][s]]
        bucket["worst"] = present[-1] if present else None
        rows.append(bucket)
    rows.sort(key=lambda b: (-(STATE_ORDER.index(b["worst"]) if b["worst"] else -1), str(b["name"]).lower()))
    return {"by": by, "hours": hours, "start": iso_z(start), "end": iso_z(now), "buckets": rows}
