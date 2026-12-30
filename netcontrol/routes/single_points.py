"""The single point of failure check as a background run: what
``/api/topology/failure/single-points`` in
``netcontrol.routes.meraki_topology`` starts, shows and cancels. The logic
is ``netcontrol.single_points``, the rows ``routes.db.single_points``.

- ``survey``: the check itself over loaded data. It fails every device,
  link and circuit of the map alone, works out the devices and services
  each takes away without a tracer, and simulates only the saved paths a
  candidate could change. All heavy work runs in worker threads, in small
  steps, so the pages stay served. After each step it asks ``beat`` whether
  to go on, and it stops at ``RUN_SECONDS``: what it had not reached is
  listed as not checked, never as redundant.
- ``start``: claims the one running slot (a database row, so one run on
  every server of a database) and starts the task. A second start answers
  409 while one runs.
- ``status``: the run in progress, the newest run, and the newest list.
- ``cancel``: the user who started the run, or an administrator, asks it to
  stop; it keeps what it has finished.
- ``single_points_loop``: starts a run every ``interval_hours`` of the
  setting (``state.SINGLE_POINT_SCHEDULE_CONFIG``, auth setting
  ``single_point_schedule``) while it is enabled, once between the servers
  of a database. A scheduled run that died with its server is started again
  once, not a whole interval later.

A run that ends hands what it decided of every candidate to
``single_point_watch.judge``, which alerts when a backup is lost and resolves
the alert when it is back. Only a run that checked services and circuits is
judged: one started by an account without them sees less and would call
redundant what is not.

A server that stops mid-run leaves its row ``running``; its claim goes
stale after ``STALE_SECONDS`` and the next look marks it ``interrupted``.
Nothing of such a run is kept: running the check again starts it afresh.
It reads stored rows only: nothing is sent to a device. Closed to a caller
limited to some inventory groups, as saved paths are: it reads the whole map.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import HTTPException

import netcontrol.routes.state as state
from netcontrol import failure_impact, single_points
from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.offline import graph_node_id
from netcontrol.routes import single_point_watch
from netcontrol.routes.failure_simulation import simulate_flow
from netcontrol.routes.shared import _audit, _corr_id, _session_user, caller_features, caller_is_admin
from netcontrol.schedule_wake import ScheduleWake, claim_gap, run_on_schedule
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging

__all__ = [
    "CANCELLED",
    "DONE",
    "INCOMPLETE",
    "LOOP_NAME",
    "RUN_SECONDS",
    "SCHEDULED_BY",
    "STALE_SECONDS",
    "cancel",
    "scheduled_pass",
    "single_points_loop",
    "start",
    "status",
    "survey",
    "wake_schedule",
]

LOGGER = configure_logging("plexus.single_points")

RUNNING = "running"
DONE, CANCELLED, INCOMPLETE, INTERRUPTED, FAILED = "done", "cancelled", "incomplete", "interrupted", "failed"
# How long one run may take; what it has not reached by then is not checked.
RUN_SECONDS = 600.0
# How often a run records its progress and looks for a request to cancel.
BEAT_SECONDS = 2.0
# A running row whose progress is older than this died with its server.
STALE_SECONDS = 120
KEEP_RUNS = 20
# Candidates worked out in one step off the event loop.
STEP = 100
READING, TRACING, WEIGHING, SIMULATING = (
    "Reading the map",
    "Tracing the saved paths as they are now",
    "Working out what each failure cuts off",
    "Simulating the saved paths each failure could change",
)
NONE_RUNNING = "No check is running."
NOT_YOURS = "Only the user who started the check, or an administrator, can cancel it."
NO_SERVICES = "Services were not checked: the account that started the run has no access to Monitoring."
NO_CIRCUITS = "Circuits were not checked: the account that started the run has no access to Circuits."
HIDDEN_SERVICES = "Services are not named: your account has no access to Monitoring."
HIDDEN_CIRCUITS = "Circuits are not listed: your account has no access to Circuits."
# Who a scheduled run is started by, in its row and the audit log.
SCHEDULED_BY = "schedule"
# The claim of the scheduled start between the servers of a database (``db.claim_scheduled_run``).
RUN_NAME = "single_points"
# The loop's heartbeat name (System health, ``poller_health``).
LOOP_NAME = "Single points of failure"
# How often the loop looks whether a scheduled run is due.
CHECK_SECONDS = 300.0
SCHEDULE_WAKE = ScheduleWake()
_NO_MARK: dict[str, Any] = {"lost_backup": False, "since": None, "alerted": False, "accepted": None}

Beat = Callable[[int, int, str], Awaitable[bool]]


def _flow(path: dict) -> dict[str, Any]:
    return {
        "source_node": graph_node_id(path.get("source_node") or None),
        "destination_node": graph_node_id(path.get("destination_node") or None),
        "protocol": str(path.get("protocol") or ""),
        "port": path.get("port"),
    }


def _by_host(services: list[dict]) -> dict[int, list[dict]]:
    """Inventory host id -> the services with a member on it or tied to it."""
    found: dict[int, list[dict]] = {}
    for service in services:
        for member in service.get("members") or []:
            host = member.get("probe_host_id") if member.get("member_type") == "probe" else member.get("host_id")
            if host is not None and service not in found.setdefault(int(host), []):
                found[int(host)].append(service)
    return found


def _prepare(
    sources: dict[str, Any], circuits: list[dict]
) -> tuple[single_points.Survey, list[single_points.Candidate], list[str], Tracer]:
    graph = sources["graph"]
    found, untied = single_points.candidates(graph, circuits)
    kept: list[single_points.Candidate] = []
    for candidate in found:
        if candidate.kind == single_points.CIRCUIT:
            try:
                # A termination may name an interface the map does not have.
                failure.FailureTracer(sources, list(candidate.failures), failure.Collected())
            except failure.PickError:
                untied.append(candidate.label)
                continue
        kept.append(candidate)
    tracer = Tracer(
        graph,
        sources["snapshots"],
        sources["clouds"],
        sources["host_forwarding"],
        sources["subnets"],
        placements=sources.get("placements"),
    )
    return single_points.Survey(graph), kept, untied, tracer


async def survey(
    sources: dict[str, Any],
    paths: list[dict],
    services: list[dict],
    circuits: list[dict],
    *,
    beat: Beat,
    seconds: float = RUN_SECONDS,
) -> tuple[dict[str, Any], str]:
    """The list of single points of failure over ``sources``
    (``_trace_sources`` of the whole map), the saved ``paths``, the enabled
    ``services`` with their members and the ``circuits`` with their
    terminations: ``(the list, DONE, CANCELLED or INCOMPLETE)``.

    ``beat(done, total, phase)`` is awaited after every step; when it
    answers false the run is cancelled, and after ``seconds`` it is
    incomplete. Either way the list holds what was finished, and every
    candidate not looked at in full is in ``not_checked`` unless what was
    seen of it already cuts something off. ``verdicts`` in the list is what
    the run decided of every candidate (``single_points.verdicts``), for the
    watch; the run takes it out before it stores the list.
    ``saved_paths.untraced`` counts the saved paths whose trace as the
    network stands could not start."""
    deadline = time.monotonic() + seconds
    ended = DONE
    done = total = 0

    async def go_on(phase: str) -> bool:
        nonlocal ended
        if ended == DONE and time.monotonic() > deadline:
            ended = INCOMPLETE
        if ended == DONE and not await beat(done, total, phase):
            ended = CANCELLED
        return ended == DONE

    await go_on(READING)
    plan, found, untied, tracer = await asyncio.to_thread(_prepare, sources, circuits)
    tallies = [single_points.Tally(candidate) for candidate in found]
    total = len(found)

    # The saved paths as they travel now: what each rests on decides which failures are simulated for it.
    index = single_points.PathIndex(sources, tracer.ip_owner)
    usable: dict[int, dict] = {}
    skipped: list[dict] = []
    untraced = 0
    for path in paths:
        why = failure_impact.unsimulated(path)
        if not why and not await go_on(TRACING):
            why = "The run ended before it."
        if not why:
            try:
                present = await asyncio.to_thread(
                    tracer.trace, str(path["source"]), str(path["destination"]), **_flow(path)
                )
            except ValueError as exc:
                # What a trace says of a flow it cannot start (an end that is in no network, ...).
                why = str(exc)
                untraced += 1
        if why:
            skipped.append(failure_impact.path_skipped(path, why))
            continue
        index.add(int(path["id"]), path, present)
        usable[int(path["id"])] = path

    # What each candidate takes away on the map, and the saved paths to simulate for it.
    members = _by_host(services)
    pairs: list[tuple[int, int]] = []
    failed_of: dict[int, set[Any]] = {}

    def weigh(first: int, last: int) -> None:
        for at in range(first, last):
            removed = plan.removal(found[at])
            reached = plan.reach(removed)
            touched: list[dict] = []
            for host in (*reached.failed, *reached.cut_off, *reached.ports):
                for service in members.get(host, []) if isinstance(host, int) else []:
                    if service not in touched:
                        touched.append(service)
            rows = failure_impact.service_rows(touched, reached, include_unavailable=True)
            tallies[at].weigh(reached, plan.labels, rows)
            mine = index.paths_for(found[at], removed)
            if mine:
                tallies[at].pending = len(mine)
                failed_of[at] = removed[0]
                pairs.extend((path_id, at) for path_id in mine)

    for first in range(0, len(found), STEP):
        if not await go_on(WEIGHING):
            break
        last = min(first + STEP, len(found))
        await asyncio.to_thread(weigh, first, last)
        done = last
    total = len(found) + len(pairs)

    # One saved path after the other, so that its trace as the network stands is made once.
    collected = failure.Collected()
    dates: set[str] = set()
    for path_id, at in sorted(pairs, key=lambda pair: (pair[0], pair[1])):
        if not await go_on(SIMULATING):
            break
        path = usable[path_id]
        try:
            result = await simulate_flow(
                sources,
                list(found[at].failures),
                str(path["source"]),
                str(path["destination"]),
                **_flow(path),
                collected=collected,
            )
        except ValueError as exc:
            row: dict | None = failure_impact.path_skipped(path, str(exc))
        else:
            if result.get("oldest_capture"):
                dates.add(result["oldest_capture"])
            row = failure_impact.path_row(path, result, failed_of[at])
        tallies[at].pending -= 1
        if row is not None:
            tallies[at].paths.append(row)
        done += 1

    body = await asyncio.to_thread(single_points.report, tallies)
    left_out: list[str] = []
    if ended == INCOMPLETE:
        left_out.append(
            f"The time limit of {seconds / 60:g} minutes was reached: what had not been looked at in full is "
            "listed as not checked."
        )
    if ended == CANCELLED:
        left_out.append("The run was cancelled: what had not been looked at in full is listed as not checked.")
    if untied:
        names = ", ".join(sorted(untied)[: single_points.ROWS_LISTED])
        left_out.append(
            f"{len(untied)} circuit(s) name no interface of a device on the map and were not checked: {names}. "
            "Give a termination a device and an interface."
        )
    if skipped:
        left_out.append(
            f"{len(skipped)} saved path(s) were not checked against any failure: saved_paths.not_checked says why."
        )
    if index.has_broken_path or untraced:
        left_out.append("A saved path is not working or could not be traced. This run cannot confirm any backups.")
    body.update(
        saved_paths={"total": len(paths), "checked": len(usable), "not_checked": skipped, "untraced": untraced},
        verdicts=single_points.verdicts(tallies, paths_complete=not index.has_broken_path and not untraced),
        services_checked=len(services),
        progress={"done": done, "total": total},
        left_out=left_out,
        notes=[single_points.RANKED, failure.SETTLED, failure_impact.CUT_OFF],
        oldest_capture=min(dates, default=None),
    )
    return body, ended


# ── The run ──────────────────────────────────────────────────────────────────


def _beat_of(run_id: int) -> Beat:
    """Progress written to the run's row at most every ``BEAT_SECONDS``;
    false once someone asked to cancel it or it is no longer the run."""
    last = 0.0

    async def beat(done: int, total: int, phase: str) -> bool:
        nonlocal last
        now = time.monotonic()
        if last and now - last < BEAT_SECONDS:
            return True
        last = now
        return await db.beat_single_point_run(run_id, done, total, phase, datetime.now(UTC))

    return beat


async def _run(
    run_id: int, load_sources: Callable[[], Awaitable[dict[str, Any]]], *, with_services: bool, with_circuits: bool
) -> None:
    try:
        sources = await load_sources()
        paths = await db.list_saved_paths()
        services = await db.list_services(enabled_only=True) if with_services else []
        circuits = await db.list_circuits() if with_circuits else []
        body, ended = await survey(sources, paths, services, circuits, beat=_beat_of(run_id))
        verdicts = body.pop("verdicts")
        if not with_services:
            body["left_out"].append(NO_SERVICES)
        if not with_circuits:
            body["left_out"].append(NO_CIRCUITS)
        progress = body["progress"]
        await db.beat_single_point_run(run_id, progress["done"], progress["total"], "", datetime.now(UTC))
        stored = await db.finish_single_point_run(run_id, ended, datetime.now(UTC), result=body)
        if stored and with_services and with_circuits:
            await _judge(run_id, verdicts, restores=ended == DONE and not body["saved_paths"]["untraced"])
    except asyncio.CancelledError:
        # The server is stopping: say so now rather than leave the row to go stale.
        try:
            await asyncio.shield(
                db.finish_single_point_run(
                    run_id,
                    INTERRUPTED,
                    datetime.now(UTC),
                    error="The server stopped while the check was running. Run it again.",
                )
            )
        except Exception:
            LOGGER.warning("single points: run %s could not be marked interrupted", run_id)
        raise
    except Exception:
        LOGGER.exception("single points: run %s failed", run_id)
        await db.finish_single_point_run(
            run_id, FAILED, datetime.now(UTC), error="The check failed. The server log says why."
        )


async def _judge(run_id: int, verdicts: list[dict], *, restores: bool) -> None:
    """Hand a stored run to the watch. Its list stands whatever happens
    here: the next run judges again."""
    try:
        counts = await single_point_watch.judge(verdicts, restores=restores)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the list is stored either way
        LOGGER.warning("single points: run %s was not judged: %s", run_id, type(exc).__name__)
        return
    if any(counts.values()):
        LOGGER.info(
            "single points: run %s: alerts raised %d, resolved %d, losses held for the next run %d",
            run_id,
            counts["raised"],
            counts["resolved"],
            counts["held"],
        )


def _launch(run: Coroutine[Any, Any, None]) -> None:
    """Start a run as a task of this server, held until it ends."""
    supervise_task(asyncio.create_task(run), "single-points-run")


def _public(run: dict | None) -> dict | None:
    if run is None:
        return None
    return {key: value for key, value in run.items() if key not in ("claimed_at", "result")}


async def _runs() -> tuple[list[dict], dict | None]:
    runs = await db.list_single_point_runs(datetime.now(UTC), STALE_SECONDS)
    return runs, next((run for run in runs if run["status"] == RUNNING), None)


async def start(request: Any, load_sources: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Start a run for the caller and answer its row. 409 while one runs.
    Services and circuits are checked when the caller may read them."""
    features = await caller_features(request)
    user = _session_user(request)
    run_id = await db.start_single_point_run(user, datetime.now(UTC), STALE_SECONDS, KEEP_RUNS)
    if run_id is None:
        _all, running = await _runs()
        who = (running or {}).get("started_by") or "another user"
        who = "the schedule" if who == SCHEDULED_BY else who
        raise HTTPException(
            status_code=409,
            detail=f"A check started by {who} is running. Wait for it to end, or cancel it, then start again.",
        )
    _launch(
        _run(
            run_id,
            load_sources,
            with_services=features is None or "monitoring" in features,
            with_circuits=features is None or "circuits" in features,
        )
    )
    await _audit(
        "topology",
        "single_points.started",
        user=user,
        detail=f"run_id={run_id}",
        correlation_id=_corr_id(request),
    )
    runs, _running = await _runs()
    return {"run": _public(next((run for run in runs if run["id"] == run_id), None))}


def _visible(report: dict | None, features: frozenset[str] | None) -> dict | None:
    """The stored list as the caller may read it: no service names without
    ``monitoring``, no circuits without ``circuits``; ``left_out`` says so."""
    if report is None:
        return None
    body = dict(report.get("result") or {})
    left_out = list(body.get("left_out") or [])
    if features is not None and "monitoring" not in features:
        for key in ("single_points", "undecided"):
            body[key] = [{**row, "services": {**row["services"], "rows": []}} for row in body.get(key) or []]
        left_out.append(HIDDEN_SERVICES)
    if features is not None and "circuits" not in features:
        for key in ("single_points", "undecided", "not_checked"):
            body[key] = [row for row in body.get(key) or [] if row.get("kind") != single_points.CIRCUIT]
        left_out.append(HIDDEN_CIRCUITS)
    body["left_out"] = left_out
    return {**(_public(report) or {}), **body}


async def status(request: Any) -> dict[str, Any]:
    """``running``: the run in progress with ``done``, ``total`` and
    ``phase`` (``None``: none). ``last``: the newest run, whatever its end.
    ``report``: the newest list, with the run it is from; each of its
    ``single_points`` has ``watch`` (``single_point_watch.marks``).
    ``schedule``: the setting of the scheduled run."""
    runs, running = await _runs()
    report = _visible(await db.get_single_point_report(), await caller_features(request))
    if report is not None:
        # What the watch holds of each single point now: it may have been accepted since the run.
        held = await single_point_watch.marks()
        report["single_points"] = [
            {**row, "watch": held.get((str(row["kind"]), str(row["id"])), _NO_MARK)}
            for row in report.get("single_points") or []
        ]
    return {
        "available": True,
        "running": _public(running),
        "last": _public(runs[0]) if runs else None,
        "report": report,
        "time_limit_seconds": RUN_SECONDS,
        "schedule": dict(state.SINGLE_POINT_SCHEDULE_CONFIG),
    }


async def cancel(request: Any) -> dict[str, Any]:
    """Ask the run in progress to stop. 409 when none runs; 403 for a caller
    who neither started it nor is an administrator."""
    _all, running = await _runs()
    if running is None:
        raise HTTPException(status_code=409, detail=NONE_RUNNING)
    user = _session_user(request)
    if running["started_by"] != user and not await caller_is_admin(request):
        raise HTTPException(status_code=403, detail=NOT_YOURS)
    if not await db.cancel_single_point_run(int(running["id"])):
        raise HTTPException(status_code=409, detail=NONE_RUNNING)
    await _audit(
        "topology",
        "single_points.cancelled",
        user=user,
        detail=f"run_id={running['id']} started_by='{running['started_by']}'",
        correlation_id=_corr_id(request),
    )
    return {"run": {**(_public(running) or {}), "cancel_requested": True}}


# ── The schedule ─────────────────────────────────────────────────────────────


def wake_schedule() -> None:
    """Have the loop read its setting again now (after a change of it)."""
    SCHEDULE_WAKE.wake()


def _died(run: dict) -> bool:
    return run["status"] == INTERRUPTED and run["started_by"] == SCHEDULED_BY


async def scheduled_pass(load_sources: Callable[[], Awaitable[dict[str, Any]]] | None = None) -> int | None:
    """Start the scheduled run when it is due and return its id; ``None``
    when it is not due, a run is in progress or another server took it.

    Due: ``interval_hours`` have passed since the last scheduled start of
    any server (``db.claim_scheduled_run``). Also when the newest run is a
    scheduled one that died with its server: it is started again once, and
    not a second time in a row."""
    runs, running = await _runs()
    if running is not None:
        return None
    again = bool(runs) and _died(runs[0]) and not (len(runs) > 1 and _died(runs[1]))
    interval = float(state.SINGLE_POINT_SCHEDULE_CONFIG["interval_hours"]) * 3600
    if not again and not await db.claim_scheduled_run(RUN_NAME, claim_gap(interval, CHECK_SECONDS)):
        return None
    if load_sources is None:
        from netcontrol.routes import meraki_topology

        load_sources = meraki_topology._trace_sources
    run_id = await db.start_single_point_run(SCHEDULED_BY, datetime.now(UTC), STALE_SECONDS, KEEP_RUNS)
    if run_id is None:
        return None
    _launch(_run(run_id, load_sources, with_services=True, with_circuits=True))
    await _audit("topology", "single_points.started", user=SCHEDULED_BY, detail=f"run_id={run_id} scheduled")
    return run_id


async def single_points_loop() -> None:
    """Start the check once per ``interval_hours`` of the setting while it
    is enabled (``scheduled_pass``, looked at every ``CHECK_SECONDS`` and at
    once when the setting changes)."""
    await run_on_schedule(
        SCHEDULE_WAKE,
        lambda: CHECK_SECONDS,
        lambda: bool(state.SINGLE_POINT_SCHEDULE_CONFIG.get("enabled")),
        lambda: scheduled_pass(),
        name=LOOP_NAME,
        pass_on_wake=True,
    )
