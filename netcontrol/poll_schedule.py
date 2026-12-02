"""Per-host monitoring poll intervals and the scheduler's "which hosts are due".

A host is polled every *effective interval*: its own override
(``hosts.poll_interval_seconds``), else its inventory group's
(``inventory_groups.poll_interval_seconds``), else the global
``interval_seconds`` of the monitoring settings. Every interval respects the
admin-set floor (``min_interval_seconds``, never below
``HARD_MIN_INTERVAL_SECONDS``) and ``MAX_INTERVAL_SECONDS``. The API refuses
an override under the floor; a stored override under a floor raised later is
clamped here, at poll time.

Why: medical and other fragile devices can fail under aggressive polling and
want a long interval; core devices want a short one.

The decision itself is pure (``effective_interval``, ``is_due``,
``due_host_ids``, ``wake_interval``, ``seconds_to_next_due``,
``sleep_before_sweep``) so another poller can import it. The
due state (``PollSchedule``) is the time each host was last polled, in
wall-clock seconds: it is seeded from the newest stored poll of each host
after a restart, so a restart neither delays a host on a long interval by a
whole interval nor polls a fragile device twice in quick succession.
Wall-clock, not ``time.monotonic()``, because the seed comes from stored
poll times.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

# The floor itself never goes below this, whatever the admin sets.
HARD_MIN_INTERVAL_SECONDS = 30
# The floor of a new install: the global interval's lower bound before
# overrides existed, so nothing changes until an admin lowers it.
DEFAULT_MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 86400

SOURCE_HOST = "host"
SOURCE_GROUP = "group"
SOURCE_GLOBAL = "global"

# A host polled this many seconds before its interval has fully elapsed still
# counts as due: absorbs the clock difference between a stored poll time
# (the database's clock) and this process's clock after a restart.
DUE_SLACK_SECONDS = 2.0
# The scheduler never sleeps less than this between two sweeps, however close
# the due times of two hosts on different intervals are.
MIN_WAKE_SECONDS = 10


def floor_of(config: Mapping[str, object]) -> int:
    """The floor of a monitoring settings dict (``min_interval_seconds``)."""
    value = config.get("min_interval_seconds", DEFAULT_MIN_INTERVAL_SECONDS)
    seconds = _override(value) or DEFAULT_MIN_INTERVAL_SECONDS
    return max(HARD_MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, seconds))


def clamp_interval(seconds: int | float, floor: int | float) -> int:
    """``seconds`` within ``[floor, MAX_INTERVAL_SECONDS]`` (the floor itself
    at least ``HARD_MIN_INTERVAL_SECONDS``)."""
    low = max(HARD_MIN_INTERVAL_SECONDS, int(floor))
    return max(low, min(MAX_INTERVAL_SECONDS, int(seconds)))


def _override(value: object) -> int | None:
    """A stored override as whole seconds; None (inherit) when unset or not a
    positive number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = int(value)  # type: ignore[call-overload]
    except TypeError, ValueError:
        return None
    return seconds if seconds > 0 else None


def effective_interval(
    host_seconds: object, group_seconds: object, global_seconds: int | float, floor: int | float
) -> tuple[int, str]:
    """The interval a host is polled at and where it comes from (``host``,
    ``group`` or ``global``), clamped to the floor and the upper bound."""
    own = _override(host_seconds)
    if own is not None:
        return clamp_interval(own, floor), SOURCE_HOST
    inherited = _override(group_seconds)
    if inherited is not None:
        return clamp_interval(inherited, floor), SOURCE_GROUP
    return clamp_interval(global_seconds, floor), SOURCE_GLOBAL


def global_interval(config: Mapping[str, object], default: object) -> int:
    """The global poll interval of a monitoring settings dict
    (``interval_seconds``, else ``default``), clamped to its floor."""
    floor = floor_of(config)
    return clamp_interval(_override(config.get("interval_seconds")) or _override(default) or floor, floor)


# Per-host state saved before a restart (``netcontrol.health_memory``: a
# counter, a streak of polls) is compared with only while it is at most this
# many poll intervals old: an older counter would give one delta over the
# whole downtime, not one poll's.
FRESH_POLLS = 3
# The age of saved state is a wall-clock difference across a restart
# (``health_memory``), so it can come out slightly negative: jitter between
# the clock reads, or the wall clock stepped back a little at boot. State
# up to this far "in the future" counts as just saved.
CLOCK_SKEW_SECONDS = 5.0


def saved_state_fresh(age_seconds: float, *intervals: float) -> bool:
    """Whether state saved ``age_seconds`` ago is still worth comparing with:
    at most ``FRESH_POLLS`` of the longest of ``intervals``, and not more
    than ``CLOCK_SKEW_SECONDS`` in the future."""
    return -CLOCK_SKEW_SECONDS <= age_seconds <= FRESH_POLLS * max(intervals, default=0.0)


def validate_override(value: object, floor: int | float) -> int | None:
    """An override from the API: None (inherit) for null or an empty string,
    else whole seconds within ``[floor, MAX_INTERVAL_SECONDS]``. Raises
    ``ValueError`` with the message to show otherwise."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("Poll interval must be a whole number of seconds")
    try:
        seconds = int(value)  # type: ignore[call-overload]
    except TypeError, ValueError:
        raise ValueError("Poll interval must be a whole number of seconds") from None
    if isinstance(value, float) and value != seconds:
        raise ValueError("Poll interval must be a whole number of seconds")
    low = max(HARD_MIN_INTERVAL_SECONDS, int(floor))
    if seconds < low:
        raise ValueError(
            f"Poll interval must be at least {low} seconds (the minimum poll interval in Settings > Monitoring)"
        )
    if seconds > MAX_INTERVAL_SECONDS:
        raise ValueError(f"Poll interval must be at most {MAX_INTERVAL_SECONDS} seconds (one day)")
    return seconds


def is_due(last_polled: float | None, interval: float, now: float) -> bool:
    """Whether a host last polled at ``last_polled`` (None: never) is due at
    ``now`` on ``interval``: never early, but for ``DUE_SLACK_SECONDS``."""
    return last_polled is None or now - last_polled >= interval - DUE_SLACK_SECONDS


def due_host_ids(intervals: Mapping[int, float], last_polled: Mapping[int, float], now: float) -> list[int]:
    """The hosts of ``intervals`` (host id -> effective interval) due at
    ``now``, in the order given."""
    return [host_id for host_id, interval in intervals.items() if is_due(last_polled.get(host_id), interval, now)]


def wake_interval(global_seconds: int | float, overrides: Iterable[object], floor: int | float) -> int:
    """How long the scheduler sleeps between sweeps: the shortest interval in
    use, never longer than the global interval (a host added on it is picked
    up in time). With no override this is the global interval."""
    shortest = clamp_interval(global_seconds, floor)
    for value in overrides:
        seconds = _override(value)
        if seconds is not None:
            shortest = min(shortest, clamp_interval(seconds, floor))
    return shortest


def seconds_to_next_due(intervals: Mapping[int, float], last_polled: Mapping[int, float], now: float) -> float | None:
    """Seconds from ``now`` until the first host of ``intervals`` (host id ->
    effective interval) is due: 0 when one is due now, None with no host."""
    waits = [
        0.0 if host_id not in last_polled else max(0.0, last_polled[host_id] + interval - now)
        for host_id, interval in intervals.items()
    ]
    return min(waits) if waits else None


def sleep_before_sweep(shortest: int | float, to_next_due: float | None) -> float:
    """How long the scheduler sleeps when hosts are on different intervals:
    until the first host is due (``seconds_to_next_due``), so each host is
    polled at its own interval and not at the next multiple of the shortest
    one. Never longer than ``shortest`` (``wake_interval``: a new host is
    picked up in time), never shorter than ``MIN_WAKE_SECONDS``."""
    if to_next_due is None:
        return float(shortest)
    return max(float(MIN_WAKE_SECONDS), min(float(shortest), to_next_due))


class PollSchedule:
    """When each host was last polled (wall-clock seconds), for the due
    decision. ``seeded`` is False until the stored poll times were read."""

    def __init__(self) -> None:
        self.last_polled: dict[int, float] = {}
        self.seeded = False

    def seed(self, stored: Mapping[int, datetime | float | None], now: float) -> None:
        """Take the newest stored poll time of each host (a later one already
        known is kept). A stored time in the future counts as now."""
        for host_id, at in stored.items():
            if at is None:
                continue
            seconds = at.timestamp() if isinstance(at, datetime) else float(at)
            seconds = min(seconds, now)
            if seconds > self.last_polled.get(int(host_id), float("-inf")):
                self.last_polled[int(host_id)] = seconds
        self.seeded = True

    def mark(self, host_ids: Iterable[int], at: float) -> None:
        """These hosts were polled (or their poll was skipped by the backoff)
        at ``at``: each is next due one interval later."""
        for host_id in host_ids:
            self.last_polled[int(host_id)] = at

    def forget(self, keep: Iterable[int]) -> None:
        """Drop the hosts not in ``keep`` (deleted hosts)."""
        wanted = {int(h) for h in keep}
        for host_id in [h for h in self.last_polled if h not in wanted]:
            del self.last_polled[host_id]

    def clear(self) -> None:
        self.last_polled.clear()
        self.seeded = False


# The scheduled monitoring cycle's state (netcontrol.routes.monitoring).
SCHEDULE = PollSchedule()
