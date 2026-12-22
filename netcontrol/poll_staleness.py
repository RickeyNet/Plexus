"""Hosts the central poller has not polled for too long (``not_polled``).

A host the central server should poll (a target of the scheduled sweep:
not in monitoring mode ``source`` or ``off``, its address confirmed, not
assigned to a remote poller) whose newest stored poll is older than
``not_polled_after_intervals`` of its own poll intervals raises one
``not_polled`` alert: "Not polled since ...". Its host health shows it as
a reason (``netcontrol.host_health``, an open alert). The alert resolves
at the end of the first sweep after which the host's newest poll is a good
one, and when the host stops being a central target (its mode, a remote
poller, its address, the host deleted) or monitoring is turned off.

A failed or timed-out poll, and a poll the failure backoff skips, store a
failed poll row (``netcontrol.routes.monitoring``): such a host is not
"not polled", it is down. This check catches the rest: a host the sweep
never reaches.

A host first seen as a target by this process counts from then, not from
its last stored poll: right after a restart, or when a host comes back to
the central poller, it gets its intervals before it is flagged.

A host found overdue also gets an ``unknown`` availability transition
(``mark_unknown``), dated one interval after its newest poll: its uptime
(``routes.db.metrics.get_host_uptime``, SLA and Availability) shows that
time as unknown and leaves it out, where it used to count as its last
state. Its next poll records the change back to up or down. Suppression
blocks the alert, not this record.

Evaluated after each sweep over the whole fleet (``evaluate``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import host_reachability

LOGGER = logging.getLogger(__name__)

METRIC = "not_polled"
ALERT_TYPE = host_reachability.ALERT_TYPE
SETTING = "not_polled_after_intervals"
MIN_INTERVALS = 2
MAX_INTERVALS = 50
RESOLVED_POLLED = "auto-resolved (polled again)"
RESOLVED_NOT_TARGET = "auto-resolved (no longer polled by this server)"
RESOLVED_DISABLED = "auto-resolved (polling turned off)"

# host id -> epoch this process first saw it as a central target.
_FIRST_SEEN: dict[int, float] = {}


def after_intervals() -> int:
    """How many of its poll intervals a host may go without a stored poll."""
    raw = state.MONITORING_CONFIG.get(SETTING, state.MONITORING_DEFAULTS[SETTING])
    try:
        value = int(str(raw))
    except TypeError, ValueError:
        value = int(str(state.MONITORING_DEFAULTS[SETTING]))
    return max(MIN_INTERVALS, min(MAX_INTERVALS, value))


def alert_key(host_id: int) -> str:
    return f"{int(host_id)}:{METRIC}:{ALERT_TYPE}"


def _epoch(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def overdue(
    intervals: Mapping[int, float],
    last_polled: Mapping[int, datetime | None],
    now: float,
    after: int,
) -> dict[int, datetime | None]:
    """The targets (``{host_id: effective interval in seconds}``) whose
    newest poll, or the moment this process first saw them, is more than
    ``after`` intervals ago: ``{host_id: newest poll time or None}``. Keeps
    the first-seen times of these targets only."""
    for host_id in [h for h in _FIRST_SEEN if h not in intervals]:
        del _FIRST_SEEN[host_id]
    found: dict[int, datetime | None] = {}
    for host_id, interval in intervals.items():
        first = _FIRST_SEEN.setdefault(int(host_id), now)
        last = last_polled.get(host_id)
        since = max(_epoch(last) or 0.0, first)
        if now - since > after * max(1.0, float(interval)):
            found[int(host_id)] = last
    return found


def unknown_since(last: datetime | None, interval: float, now: float) -> str:
    """When an overdue host's state stopped being known, as stored text
    (UTC): one interval after its newest poll, never later than ``now``;
    ``now`` for a host never polled."""
    at = now if last is None else min(now, (_epoch(last) or now) + max(1.0, float(interval)))
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S")


async def mark_unknown(late: Mapping[int, datetime | None], intervals: Mapping[int, float], now: float) -> int:
    """Record an ``unknown`` host state for each overdue host whose last
    state is not unknown already. Returns how many were recorded."""
    recorded = 0
    for host_id, last in sorted(late.items()):
        states = await db.get_last_availability_states(host_id, "host")
        prev = states.get("")
        if prev is None or prev == "unknown":
            continue
        await db.record_availability_transitions_batch(
            [(host_id, "host", "", prev, "unknown", None)],
            transition_at=unknown_since(last, intervals[host_id], now),
        )
        recorded += 1
    return recorded


def _message(last: datetime | None, interval: float, after: int) -> str:
    expected = f"expected every {int(interval)} s; flagged after {after} intervals"
    if last is None:
        return f"Not polled since monitoring started ({expected})"
    when = (last if last.tzinfo else last.replace(tzinfo=UTC)).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return f"Not polled since {when} ({expected})"


async def evaluate(
    hosts: Iterable[Mapping],
    intervals: Mapping[int, float],
    last_polls: Mapping[int, tuple[datetime | None, str]],
    suppressions: list[dict],
    is_suppressed: Callable[[list[dict], int, str, int | None], bool],
    now: float,
) -> int:
    """Raise the ``not_polled`` alert of each central target overdue
    (``overdue``) and resolve the rest: a host whose newest poll is good, a
    host no longer a target. A host overdue but suppressed raises nothing
    and keeps an alert already open; a host whose newest poll failed keeps
    its open alert (it is down; the alert clears on a good poll). Returns
    how many alerts were raised or changed.

    ``hosts``: the central targets (``id``, ``hostname``, ``group_id``);
    ``intervals``: their effective intervals; ``last_polls``: ``{host_id:
    (newest poll time, its poll_status)}``."""
    after = after_intervals()
    rows = {int(h["id"]): h for h in hosts}
    late = overdue(intervals, {h: t for h, (t, _s) in last_polls.items()}, now, after)
    try:
        await mark_unknown(late, intervals, now)
    except Exception as exc:  # the alerts below still run
        LOGGER.warning("monitoring: recording unknown host state failed: %s", type(exc).__name__)
    open_rows = await db.list_open_monitoring_alerts_by_metric([METRIC], include_held=True)
    open_by_key = {str(r.get("dedup_key") or ""): r for r in open_rows}
    cooldown = int(
        str(
            state.MONITORING_CONFIG.get(
                "default_cooldown_minutes", state.MONITORING_DEFAULTS["default_cooldown_minutes"]
            )
        )
    )
    raised = 0
    keep: set[str] = set()
    for host_id, last in sorted(late.items()):
        key = alert_key(host_id)
        keep.add(key)
        host = rows.get(host_id) or {}
        if is_suppressed(suppressions, host_id, METRIC, host.get("group_id")):
            continue
        message = _message(last, intervals[host_id], after)
        existing = open_by_key.get(key)
        if existing is not None and existing.get("message") == message:
            continue
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type=ALERT_TYPE,
            metric=METRIC,
            message=message,
            severity="warning",
            value=float(after),
            dedup_key=key,
            hostname=str(host.get("hostname") or ""),
            cooldown_minutes=cooldown,
            hold_acknowledged=True,
        )
        raised += 1
        LOGGER.warning("monitoring: host %s %s", host.get("hostname") or host_id, message.lower())
    for key, alert in open_by_key.items():
        if not key or key in keep:
            continue
        alert_host = alert.get("host_id")
        if alert_host is None or int(alert_host) not in rows:
            await db.resolve_monitoring_alerts(key, RESOLVED_NOT_TARGET, notify=False)
            continue
        _when, status = last_polls.get(int(alert_host), (None, ""))
        if status == "ok":
            await db.resolve_monitoring_alerts(key, RESOLVED_POLLED)
    return raised


async def resolve_all(resolved_by: str = RESOLVED_DISABLED) -> int:
    """Resolve every open ``not_polled`` alert (polling turned off)."""
    _FIRST_SEEN.clear()
    resolved = 0
    for alert in await db.list_open_monitoring_alerts_by_metric([METRIC], include_held=True):
        key = str(alert.get("dedup_key") or "")
        if key:
            resolved += await db.resolve_monitoring_alerts(key, resolved_by, notify=False)
    return resolved
