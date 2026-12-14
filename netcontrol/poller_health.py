"""Plexus reports its own poller (System health).

What is stored (migration 0196, ``routes/db/poller_health.py``):

- **Sweep figures.** Every monitoring sweep (``_run_monitoring_poll_once``
  in ``netcontrol/routes/monitoring.py``, scheduled or manual) stores one
  ``poll_sweeps`` row: how long it took and how many hosts were targets,
  due, polled, failed, backed off, late (due more than one whole interval
  ago) or left to remote pollers. Kept for ``retention_days``.
- **Heartbeats.** A background loop that reports its passes (``timed_pass``)
  updates its ``loop_heartbeats`` row: when its last pass finished and how
  long it took, when one last failed and the exception class. Every loop
  ``lifespan`` starts is also registered here (``register_tasks``), so the
  view says, for this process, whether its task still runs or died; a
  task's heartbeat is shown on its row (``reports_as``, else learnt at its
  first ``timed_pass``), and only a heartbeat no task here reports under is
  another process's row.

What is read: ``snapshot`` returns the newest sweeps, the heartbeats, the
trap / syslog / flow receivers' drop counters and the delivery queues'
depths (notification channels, SIEM sinks, event webhooks), for the admin
API ``GET /api/admin/system-health`` (Settings > System > System health).

The alert: ``evaluate_poll_loop`` (run every ``WATCHDOG_SECONDS`` by
``poller_watchdog_loop``, not by the poll loop, which may be the one stuck)
raises one ``poller_behind`` alert about Plexus itself (``subject_kind``
``system``) when monitoring is on and the poll loop has not finished a
scheduled sweep in ``poll_behind_after_intervals`` poll intervals, and
resolves it when one finishes. Any process that shares the database and
finishes a sweep counts: the heartbeat row is shared.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.poller_health")

# The heartbeat names of the loops that report their passes.
LOOP_POLL = "monitoring_poll"
LOOP_WATCHDOG = "poller_watchdog"

METRIC = "poller_behind"
ALERT_TYPE = "poller_behind"
SUBJECT_KIND = "system"
SUBJECT_REF = "poll_loop"
SUBJECT_NAME = "poll loop"
ALERT_KEY = f"{SUBJECT_KIND}:{SUBJECT_REF}:{METRIC}:{ALERT_TYPE}"
SETTING = "poll_behind_after_intervals"
MIN_INTERVALS = 2
MAX_INTERVALS = 20
RESOLVED_CAUGHT_UP = "auto-resolved (the poll loop finished a sweep)"
RESOLVED_DISABLED = "auto-resolved (polling turned off)"

# Seconds between two checks of the poll loop.
WATCHDOG_SECONDS = 60.0
# Sweeps the System health view lists.
SWEEPS_SHOWN = 20

# When this process started counting (the poll loop of a fresh process has
# not swept yet: it gets its intervals from here).
_STARTED_AT = time.time()
# The scheduled loop's last planned sleep before a sweep (``note_poll_sleep``):
# with interval overrides it can be longer than the global interval.
_planned_sleep: float = 0.0
# The background tasks ``lifespan`` started, by task name.
_TASKS: dict[str, asyncio.Task] = {}
# The heartbeat name a task reports its passes under (``timed_pass``), by
# task name: the task's row and its heartbeat are one loop, not two.
_REPORTS_AS: dict[str, str] = {}


def register_tasks(tasks: Iterable[asyncio.Task], reports_as: Mapping[str, str] | None = None) -> None:
    """Remember the background loop tasks of this process (``lifespan``);
    ``reports_as`` maps a task name to the heartbeat name its loop reports
    under, so the row says so before the first pass. A task that runs
    ``timed_pass`` is matched to its heartbeat at that pass anyway."""
    for task in tasks:
        _TASKS[task.get_name()] = task
    _REPORTS_AS.update(reports_as or {})


def note_poll_sleep(seconds: float) -> None:
    """The poll loop's planned sleep before its next sweep."""
    global _planned_sleep
    _planned_sleep = max(0.0, float(seconds))


async def record_pass(name: str, duration_seconds: float | None, error: str = "") -> None:
    """Store a finished (``error`` empty) or failed pass of loop ``name``.
    A heartbeat that cannot be stored is logged, never raised."""
    try:
        await db.record_loop_pass(name, duration_seconds, error)
    except Exception as exc:
        LOGGER.warning("poller health: storing the heartbeat of %s failed: %s", name, type(exc).__name__)


async def timed_pass[T](name: str, run: Callable[[], Awaitable[T]]) -> T:
    """Run one pass of loop ``name`` and store its heartbeat: finished, or
    failed with the exception's class (the exception is raised again)."""
    task = asyncio.current_task()
    if task is not None and _TASKS.get(task.get_name()) is task:
        _REPORTS_AS[task.get_name()] = name
    started = time.monotonic()
    try:
        result = await run()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        await record_pass(name, None, type(exc).__name__)
        raise
    await record_pass(name, round(time.monotonic() - started, 3))
    return result


async def record_sweep(duration_seconds: float, manual: bool, counts: dict[str, int]) -> None:
    """Store one sweep's figures (``db.POLL_SWEEP_COUNTS``); logged, never raised."""
    try:
        await db.record_poll_sweep(round(duration_seconds, 3), manual, counts)
    except Exception as exc:
        LOGGER.warning("poller health: storing a sweep failed: %s", type(exc).__name__)


def _epoch(value: object) -> float | None:
    """A stored timestamp (a datetime, or its ISO text) as epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _iso(epoch: float | None) -> str | None:
    return datetime.fromtimestamp(epoch, UTC).isoformat() if epoch else None


def after_intervals() -> int:
    """How many poll intervals the poll loop may go without a finished sweep."""
    raw = state.MONITORING_CONFIG.get(SETTING, state.MONITORING_DEFAULTS[SETTING])
    try:
        value = int(str(raw))
    except TypeError, ValueError:
        value = int(str(state.MONITORING_DEFAULTS[SETTING]))
    return max(MIN_INTERVALS, min(MAX_INTERVALS, value))


def poll_interval_seconds() -> float:
    """The poll loop's interval: the global one, or its last planned sleep
    when that was longer (interval overrides)."""
    raw = state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    try:
        configured = float(str(raw))
    except TypeError, ValueError:
        configured = float(str(state.MONITORING_DEFAULTS["interval_seconds"]))
    return max(configured, _planned_sleep)


def poll_loop_state(heartbeats: dict[str, dict], now: float) -> dict[str, Any]:
    """Whether the poll loop is behind: monitoring on, and no sweep finished
    (by any process; for this process, since it started) within
    ``after_intervals`` poll intervals."""
    enabled = bool(state.MONITORING_CONFIG.get("enabled"))
    row = heartbeats.get(LOOP_POLL) or {}
    last = _epoch(row.get("last_finished_at"))
    since = max(last or 0.0, _STARTED_AT)
    interval = poll_interval_seconds()
    after = after_intervals()
    behind_seconds = now - since
    return {
        "enabled": enabled,
        "interval_seconds": interval,
        "behind_after_intervals": after,
        "last_sweep_finished_at": _iso(last),
        "seconds_since_sweep": round(behind_seconds, 1) if last is not None else None,
        "behind": enabled and behind_seconds > after * interval,
    }


async def evaluate_poll_loop(now: float | None = None) -> int:
    """Raise the ``poller_behind`` alert while the poll loop is behind,
    resolve it otherwise. Returns 1 when a new alert was raised."""
    now = time.time() if now is None else now
    loop_state = poll_loop_state(await db.get_loop_heartbeats(), now)
    open_rows = await db.list_open_monitoring_alerts_by_metric([METRIC], include_held=True)
    is_open = any(str(r.get("dedup_key") or "") == ALERT_KEY for r in open_rows)
    if not loop_state["behind"]:
        if is_open:
            reason = RESOLVED_CAUGHT_UP if loop_state["enabled"] else RESOLVED_DISABLED
            await db.resolve_monitoring_alerts(ALERT_KEY, reason)
        return 0
    if is_open or _suppressed(await db.get_active_alert_suppressions()):
        return 0
    last = loop_state["last_sweep_finished_at"]
    since_text = f"since {last[:19].replace('T', ' ')} UTC" if last else "since Plexus started"
    interval = int(loop_state["interval_seconds"])
    await db.create_monitoring_alert(
        host_id=None,
        poll_id=None,
        alert_type=ALERT_TYPE,
        metric=METRIC,
        message=(
            f"Plexus's poll loop has not finished a sweep {since_text} "
            f"({loop_state['behind_after_intervals']} intervals of {interval} s): "
            "devices are not polled on time. See Settings > System > System health."
        ),
        severity="critical",
        value=loop_state["seconds_since_sweep"],
        dedup_key=ALERT_KEY,
        hold_acknowledged=True,
        subject_kind=SUBJECT_KIND,
        subject_ref=SUBJECT_REF,
        subject_name=SUBJECT_NAME,
    )
    LOGGER.warning("poller health: the poll loop has not finished a sweep %s", since_text)
    return 1


def _suppressed(rows: list[dict]) -> bool:
    """A global suppression (no host, no group) of every metric or of this one."""
    return any(
        r.get("host_id") is None and r.get("group_id") is None and (r.get("metric") or "") in ("", METRIC) for r in rows
    )


async def poller_watchdog_loop() -> None:
    """Check every ``WATCHDOG_SECONDS`` whether the poll loop is behind
    (``evaluate_poll_loop``)."""
    while True:
        await asyncio.sleep(WATCHDOG_SECONDS)
        try:
            await timed_pass(LOOP_WATCHDOG, evaluate_poll_loop)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("poller health: poll loop check failed: %s", type(exc).__name__)


# ── The System health view ──────────────────────────────────────────────────


def _task_state(task: asyncio.Task | None) -> tuple[str, str]:
    """``running``, ``died`` (with the exception class), ``stopped`` or
    ``unknown`` (not started by this process)."""
    if task is None:
        return "unknown", ""
    if not task.done():
        return "running", ""
    if task.cancelled():
        return "stopped", ""
    exc = task.exception()
    return ("died", type(exc).__name__) if exc is not None else ("stopped", "")


def loops_view(heartbeats: dict[str, dict]) -> list[dict[str, Any]]:
    """One row per loop this process started (its heartbeat folded in) or
    any other process reported."""
    heartbeat_of = {task: beat for task, beat in _REPORTS_AS.items() if task in _TASKS}
    claimed = set(heartbeat_of.values())
    out = []
    for name in sorted(set(_TASKS) | (set(heartbeats) - claimed)):
        row = heartbeats.get(heartbeat_of.get(name, name)) or {}
        task_state, died_with = _task_state(_TASKS.get(name))
        out.append(
            {
                "name": name,
                "task": task_state,
                "died_with": died_with,
                "reports_passes": bool(row),
                "last_finished_at": _iso(_epoch(row.get("last_finished_at"))),
                "last_duration_seconds": row.get("last_duration_seconds"),
                "last_failed_at": _iso(_epoch(row.get("last_failed_at"))),
                "last_error": row.get("last_error") or "",
                "passes": int(row.get("passes") or 0),
                "failures": int(row.get("failures") or 0),
            }
        )
    return out


def receivers_view() -> dict[str, dict[str, Any]]:
    """The trap, syslog and flow receivers' drop counters and backlogs, since
    Plexus started."""
    from netcontrol.routes import flow_collector, metrics_engine

    snap = metrics_engine.event_receiver_snapshot()
    out: dict[str, dict[str, Any]] = {}
    for kind in ("syslog", "trap"):
        entry = {
            "running": bool(snap.get(f"{kind}_running")),
            "received": int(snap.get(f"{kind}_received") or 0),
            "errors": int(snap.get(f"{kind}_errors") or 0),
            "dropped_source": int(snap.get(f"{kind}_dropped_source") or 0),
            "dropped_rate": int(snap.get(f"{kind}_dropped_rate") or 0),
        }
        if kind == "trap":
            entry.update(
                dropped_community=int(snap.get("trap_dropped_community") or 0),
                dropped_v3=int(snap.get("trap_dropped_v3") or 0),
                decode_dropped=int(snap.get("trap_decode_dropped") or 0),
                decode_backlog=int(snap.get("trap_decode_backlog") or 0),
            )
        out[kind] = entry
    # Trap and syslog events share one buffer before the database.
    out["events"] = {
        "pending": int(snap.get("events_pending") or 0),
        "dropped": int(snap.get("events_dropped") or 0),
    }
    out["flow"] = dict(flow_collector.receiver_stats())
    return out


def queues_view() -> list[dict[str, Any]]:
    """The depth of every delivery queue: notification channels, SIEM sinks
    and event webhooks."""
    from netcontrol.routes import notification_channels, siem_forwarder, webhooks

    out: list[dict[str, Any]] = []
    for kind, stats in (
        ("notification", notification_channels.get_stats()),
        ("siem", siem_forwarder.get_stats()),
        ("webhook", webhooks.get_stats()),
    ):
        for row in stats:
            out.append(
                {
                    "kind": kind,
                    "id": str(row.get("id") or ""),
                    "name": str(row.get("name") or row.get("id") or ""),
                    "depth": int(row.get("queue_depth") or 0),
                    "size": int(row.get("queue_size") or 0),
                    "dropped_queue_full": int(row.get("dropped_queue_full") or 0),
                }
            )
    return out


async def snapshot(now: float | None = None) -> dict[str, Any]:
    """Everything the System health view shows."""
    now = time.time() if now is None else now
    heartbeats = await db.get_loop_heartbeats()
    sweeps = await db.list_poll_sweeps(SWEEPS_SHOWN)
    open_rows = await db.list_open_monitoring_alerts_by_metric([METRIC], include_held=True)
    alert = next((r for r in open_rows if str(r.get("dedup_key") or "") == ALERT_KEY), None)
    return {
        "poll_loop": {**poll_loop_state(heartbeats, now), "alert_id": alert.get("id") if alert else None},
        "sweeps": [
            {**row, "finished_at": _iso(_epoch(row.get("finished_at"))), "manual": bool(row.get("manual"))}
            for row in sweeps
        ],
        "loops": loops_view(heartbeats),
        "receivers": receivers_view(),
        "queues": queues_view(),
    }
