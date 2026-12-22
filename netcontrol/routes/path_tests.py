"""
path_tests.py -- Path tests: the API and the scheduler of the traceroutes
``netcontrol.path_tests`` runs from the Plexus server (docs/path-tests.md).

Reads (the list and a test's runs) follow the ``monitoring`` feature;
creating, changing, deleting and running a test is admin-only, because a
test makes the server send traffic to an address an operator chose. Every
target goes through the outbound address check
(``net_guard.validate_outbound_host``) when it is saved and before each run,
and the probes go to the first address the check returned.

A run (``run_path_test``) stores one ``path_test_runs`` row with its hops
(each hop address matched to the inventory host that owns it, one query per
run), updates the test's status and path state in the same transaction and
raises or resolves its alerts (``path_unreachable``, ``path_changed``,
``path_latency``) through ``topology_availability.deliver_alert``: a
monitoring alert whose subject is the test (``subject_kind`` ``path_test``),
on its inventory host when it has one (honouring the alert suppressions of
that host and metric), else with no host (listed for unrestricted callers
only, as the test is). A resolve sends a recovery notice.

The scheduler (``path_test_loop``) wakes every ``TICK_SECONDS`` while
monitoring is enabled, claims the due tests in the database (so several app
processes never run the same test) up to the free run slots, and runs each
in its own task: a slow test never delays the others.

Remote pollers (``poller_id``, docs/remote-pollers.md): a test may run
from a remote poller's site. The scheduler leaves it to the poller (or,
while the poller is failed, to its failover); the poller traces and sends
the hops, and ``record_run`` stores and evaluates them here as a run of its
own. **Run now** of a test a poller runs answers 409.

Object scope (model ``host_record``): a test with a ``host_id`` is visible
to a scoped caller who can read that host; one with none to unrestricted
callers only. Outside the read scope a test answers 404.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request

import netcontrol.routes.state as state
from netcontrol import path_tests as engine, remote_pollers
from netcontrol.object_scope import filter_rows, require_row, scoped
from netcontrol.routes.net_guard import OutboundRequestError, validate_outbound_host
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.telemetry import configure_logging
from netcontrol.trace_source import trace_sources

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.path_tests")

NOT_FOUND = "Path test not found"
RUN_NOT_FOUND = "Path test run not found"
SCOPE_MODEL = "host_record"
MAX_PATH_TESTS = 200
MAX_RUNS_RETURNED = 500
HOURS_RANGE = (1, 720)
TICK_SECONDS = 15.0
# A claim older than this is a run that died with its process: taken over.
CLAIM_STALE_SECONDS = int(engine.RUN_TIMEOUT_SECONDS) + 120


# ── Payloads ─────────────────────────────────────────────────────────────────


def _hop_payload(hop: dict) -> dict:
    return {
        "ttl": int(hop.get("ttl") or 0),
        "address": hop.get("address"),
        "host_id": hop.get("host_id"),
        "hostname": hop.get("hostname"),
        "rtt_ms": hop.get("rtt_ms"),
        "loss_pct": hop.get("loss_pct", 100.0),
    }


def payload(row: dict) -> dict:
    """The PathTest object of the API. A disabled test's status is
    ``unknown``."""
    enabled = bool(row.get("enabled"))
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "target": row["target"],
        "host_id": row.get("host_id"),
        "hostname": row.get("hostname") if row.get("host_id") else None,
        "protocol": row["protocol"],
        "port": row.get("port"),
        "max_hops": int(row["max_hops"]),
        "interval_seconds": int(row["interval_seconds"]),
        "enabled": enabled,
        "alert_on_change": bool(row.get("alert_on_change")),
        "latency_warn_ms": row.get("latency_warn_ms"),
        "failures_to_alert": int(row["failures_to_alert"]),
        "status": (row.get("status") or "unknown") if enabled else "unknown",
        "status_since": row.get("status_since"),
        "last_run_at": row.get("last_run_at"),
        "last_rtt_ms": row.get("last_rtt_ms"),
        "last_hop_count": row.get("last_hop_count"),
        "last_error": row.get("last_error") or "",
        "last_changed_at": row.get("last_changed_at"),
        "hops": [_hop_payload(h) for h in row.get("hops") or []],
        # The remote poller that runs it (None: this server).
        "poller_id": row.get("poller_id"),
        "poller_name": row.get("poller_name") if row.get("poller_id") is not None else None,
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _run_payload(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "started_at": row["started_at"],
        "status": row["status"],
        "hop_count": int(row.get("hop_count") or 0),
        "rtt_ms": row.get("rtt_ms"),
        "changed": bool(row.get("changed")),
        "path_hash": row.get("path_hash") or "",
        "hops": [_hop_payload(h) for h in row.get("hops") or []],
    }


async def _scope_hops(request: Request, payloads: list[dict]) -> list[dict]:
    """The payloads with the inventory host of a hop removed where the
    caller cannot read that host (the hop's address stays: it is what the
    trace saw). An unrestricted caller keeps every name."""
    ids = sorted({int(h["host_id"]) for p in payloads for h in p["hops"] if h.get("host_id")})
    if not ids:
        return payloads
    readable = {r["host_id"] for r in await filter_rows(SCOPE_MODEL, [{"host_id": i} for i in ids], request)}
    for p in payloads:
        for hop in p["hops"]:
            if hop.get("host_id") and hop["host_id"] not in readable:
                hop["host_id"] = None
                hop["hostname"] = None
    return payloads


# ── Running a test ───────────────────────────────────────────────────────────


def _resolve_target(target: str) -> str:
    """The address the probes go to: the first one the outbound check
    returned. ``OutboundRequestError`` when refused or unresolved."""
    addresses = validate_outbound_host(target)
    if not addresses:
        raise OutboundRequestError(f"host '{target}' does not resolve")
    return str(addresses[0])


async def _name_hops(hops: list[dict]) -> list[dict]:
    """The hops with the inventory host that owns each address (one query)."""
    try:
        owners = await db.find_hosts_by_ips(h["address"] for h in hops if h.get("address"))
    except Exception as exc:  # noqa: BLE001 - the run is stored without names
        LOGGER.warning("path tests: hop owner lookup failed: %s", type(exc).__name__)
        owners = {}
    named = []
    for hop in hops:
        owner = owners.get(str(hop.get("address") or "")) or {}
        named.append({**hop, "host_id": owner.get("host_id"), "hostname": owner.get("hostname")})
    return named


async def _resolve_alerts(test: dict, metrics: tuple[str, ...] | list[str]) -> int:
    """Resolve the open (or held) alerts of these metrics of a test, with
    or without a host (the dedup key names the test)."""
    resolved = 0
    try:
        for metric in metrics:
            resolved += await db.resolve_monitoring_alerts(engine.dedup_key(int(test["id"]), metric))
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("path tests: resolving alerts of test %s failed: %s", test.get("id"), type(exc).__name__)
    return resolved


async def _apply_alerts(test: dict, evaluation: engine.RunEvaluation) -> engine.PathState:
    """Raise and resolve what the run decided. A raise that a suppression
    holds back (or that fails) is not marked raised, so a later run raises
    it. Returns the state to store."""
    st = evaluation.state
    resolves = [a.metric for a in evaluation.actions if a.action == "resolve"]
    if resolves:
        await _resolve_alerts(test, resolves)
    raises = [a for a in evaluation.actions if a.action == "raise"]
    if not raises:
        return st
    host = await db.get_host(int(test["host_id"])) if test.get("host_id") else None
    for action in raises:
        if await alert_suppressed(host, action.metric):
            st.alerted[action.metric] = False
            continue
        try:
            await deliver_alert(
                host_id=host["id"] if host else None,
                name=str(host.get("hostname") if host else test["name"]),
                alert_type=engine.ALERT_TYPE,
                metric=action.metric,
                message=action.message,
                severity=action.severity,
                dedup_key=engine.dedup_key(int(test["id"]), action.metric),
                value=action.value,
                threshold=action.threshold,
                hold_acknowledged=True,
                subject_kind="path_test",
                subject_ref=str(int(test["id"])),
                subject_name=str(test.get("name") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - delivery never fails the run
            st.alerted[action.metric] = False
            LOGGER.warning("path tests: alert %s of test %s failed: %s", action.metric, test["id"], type(exc).__name__)
    return st


async def run_path_test(test: dict) -> dict:
    """Run one test now: check its target, trace, store the run and the
    test's new state, evaluate its alerts. Returns the stored run's
    outcome. Never raises for a failed trace (that is an ``error`` run)."""
    started = datetime.now(UTC)
    try:
        address = await asyncio.to_thread(_resolve_target, str(test["target"]))
    except OutboundRequestError as exc:
        result = engine.TraceResult(error=f"Target refused by the outbound address check: {exc}")
    else:
        result = await engine.trace(
            engine.TraceRequest(
                address=address,
                protocol=str(test["protocol"]),
                port=int(test["port"]) if test.get("port") is not None else None,
                max_hops=int(test["max_hops"]),
            )
        )
    return await record_run(test, started, result)


async def record_run(test: dict, started: datetime, result: engine.TraceResult) -> dict:
    """Store one traceroute of a test (run here, or by a remote poller):
    the run with its hops named, the test's new state, its alerts. Returns
    the stored run's outcome."""
    hops = await _name_hops(result.hops)
    evaluation = engine.evaluate_run(
        test, engine.state_from_row(test), engine.TraceResult(hops, result.reached, result.error)
    )
    state_cols: dict[str, Any] | None = None
    if evaluation.status != "error":
        st = await _apply_alerts(test, evaluation)
        state_cols = {
            **engine.state_columns(st),
            "path_hash": engine.path_hash(st.path) if st.path is not None else "",
        }
    run_id = await db.record_path_test_run(
        int(test["id"]),
        started_at=started,
        status=evaluation.status,
        hops=hops,
        hop_count=evaluation.hop_count,
        rtt_ms=evaluation.rtt_ms,
        changed=evaluation.changed,
        path_hash=evaluation.path_hash if evaluation.status != "error" else "",
        error=result.error,
        state=state_cols,
    )
    return {"run_id": run_id, "status": evaluation.status, "changed": evaluation.changed}


# ── Scheduler ────────────────────────────────────────────────────────────────

# The runs this process has going (strong references; the loop cancels them
# when it is cancelled at shutdown).
_RUNNING: set[asyncio.Task] = set()


async def _run_claimed(test_id: int) -> None:
    try:
        test = await db.get_path_test(test_id)
        if test is not None and test.get("enabled"):
            await run_path_test(test)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one test never stops the others
        LOGGER.warning("path tests: run of test %s failed: %s", test_id, type(exc).__name__)


async def run_due_path_tests(now: datetime | None = None) -> list[asyncio.Task]:
    """Claim the due tests, up to the free run slots, and start a task for
    each. Nothing while monitoring is off. Returns the started tasks."""
    if not state.MONITORING_CONFIG.get("enabled"):
        return []
    free = engine.MAX_CONCURRENT_RUNS - len(_RUNNING)
    if free <= 0:
        return []
    skips = await remote_pollers.central_check_skips()
    ids = await db.claim_due_path_tests(
        now or datetime.now(UTC), CLAIM_STALE_SECONDS, limit=free, exclude_poller_ids=skips
    )
    started = []
    for test_id in ids:
        task = asyncio.create_task(_run_claimed(test_id), name=f"path-test-{test_id}")
        _RUNNING.add(task)
        task.add_done_callback(_RUNNING.discard)
        started.append(task)
    return started


async def path_test_loop() -> None:
    """The path test scheduler: every ``TICK_SECONDS``, start the due runs."""
    try:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                await run_due_path_tests()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop never dies
                LOGGER.warning("path test loop failed: %s", type(exc).__name__)
    finally:
        for task in list(_RUNNING):
            task.cancel()


# ── Validation helpers ───────────────────────────────────────────────────────


def _fields(body: Any, current: dict | None = None) -> dict:
    try:
        return engine.validate_fields(body, current)
    except engine.FieldError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _with_poller(fields: dict, body: Any, current: dict | None = None) -> dict:
    """``fields`` with ``poller_id`` when the body sends one (a create
    always has it): 400 for an unknown poller."""
    if current is not None and not (isinstance(body, dict) and "poller_id" in body):
        return fields
    try:
        return {**fields, "poller_id": await remote_pollers.checked_poller_id(body, current)}
    except remote_pollers.PollerFieldError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _check_fields(fields: dict, exclude_id: int | None = None, *, remote: bool = False) -> None:
    """400 for an unknown host or a refused target, 409 for a taken name.
    ``remote``: a remote poller runs the test, and checks the target at its
    site (a name only the site's DNS knows is not looked up here)."""
    if fields.get("host_id") is not None and not await db.get_host(int(fields["host_id"])):
        raise HTTPException(status_code=400, detail="host_id names no inventory host")
    if "name" in fields and await db.path_test_name_taken(fields["name"], exclude_id):
        raise HTTPException(status_code=409, detail=f"A path test named '{fields['name']}' already exists")
    if "target" in fields and not remote:
        try:
            await asyncio.to_thread(_resolve_target, fields["target"])
        except OutboundRequestError as exc:
            raise HTTPException(
                status_code=400, detail=f"Target refused by the outbound address check: {exc}"
            ) from None


async def _get_or_404(test_id: int) -> dict:
    test = await db.get_path_test(test_id)
    if test is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return test


# ── Read routes (monitoring) ─────────────────────────────────────────────────


@router.get("/api/monitoring/path-tests")
@scoped("list")
async def list_path_tests(request: Request):
    supported, reason = engine.engine_support()
    rows = await filter_rows(SCOPE_MODEL, await db.list_path_tests(), request)
    tests = await _scope_hops(request, [payload(r) for r in rows])
    # Where a path trace of the same way starts ("" when not known).
    source_of = await trace_sources(t["poller_id"] for t in tests)
    for test in tests:
        test["trace_source"] = source_of(test["poller_id"])
    return {"path_tests": tests, "supported": supported, "unsupported_reason": reason}


@router.get("/api/monitoring/path-tests/{test_id}/runs")
@scoped("host_record")
async def list_path_test_runs(request: Request, test_id: int, hours: int = 24, changes_only: bool = False):
    if not HOURS_RANGE[0] <= hours <= HOURS_RANGE[1]:
        raise HTTPException(status_code=400, detail=f"hours must be from {HOURS_RANGE[0]} to {HOURS_RANGE[1]}")
    await require_row(request, SCOPE_MODEL, await db.get_path_test(test_id), not_found=NOT_FOUND)
    since = datetime.now(UTC) - timedelta(hours=hours)
    runs = await db.list_path_test_runs(test_id, since, changes_only=changes_only, limit=MAX_RUNS_RETURNED)
    shown = await _scope_hops(request, [_run_payload(r) for r in runs])
    return {"path_test_id": test_id, "hours": hours, "runs": shown}


@router.get("/api/monitoring/path-tests/{test_id}/runs/{run_id}")
@scoped("host_record")
async def get_path_test_run(request: Request, test_id: int, run_id: int):
    """One run of a test: what the topology map draws from a link."""
    await require_row(request, SCOPE_MODEL, await db.get_path_test(test_id), not_found=NOT_FOUND)
    run = await db.get_path_test_run(test_id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=RUN_NOT_FOUND)
    return (await _scope_hops(request, [_run_payload(run)]))[0]


# ── Admin routes ─────────────────────────────────────────────────────────────


@admin_router.post("/api/monitoring/path-tests", status_code=201)
@scoped("admin")
async def create_path_test(body: dict, request: Request):
    fields = await _with_poller(_fields(body), body)
    if await db.count_path_tests() >= MAX_PATH_TESTS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_PATH_TESTS} path tests can be defined")
    await _check_fields(fields, remote=fields.get("poller_id") is not None)
    user = _session_user(request)
    test_id = await db.create_path_test(fields, created_by=user)
    await _audit(
        "monitoring",
        "path_test.created",
        user=user,
        detail=f"path_test_id={test_id} name='{fields['name']}' target={fields['target']} protocol={fields['protocol']}",
        correlation_id=_corr_id(request),
    )
    return payload(await _get_or_404(test_id))


@admin_router.put("/api/monitoring/path-tests/{test_id}")
@scoped("admin")
async def update_path_test(test_id: int, body: dict, request: Request):
    current = await _get_or_404(test_id)
    fields = await _with_poller(_fields(body, current), body, current)
    remote = fields.get("poller_id", current.get("poller_id")) is not None
    await _check_fields(fields, exclude_id=test_id, remote=remote)
    changed = {k: v for k, v in fields.items() if current.get(k) != v}
    # Traced from another place: another path.
    reset = any(k in changed for k in (*engine.PATH_FIELDS, "host_id", "poller_id"))
    disabled = changed.get("enabled") is False
    if reset or disabled:
        # A new target (or host) makes the stored path and streaks mean
        # nothing; a disabled test raises nothing: its alerts resolve.
        await _resolve_alerts(current, engine.METRICS)
    await db.update_path_test(
        test_id,
        changed,
        reset_path=reset or disabled,
        status="unknown" if (disabled or reset) else None,
    )
    await _audit(
        "monitoring",
        "path_test.updated",
        user=_session_user(request),
        detail=f"path_test_id={test_id} fields={','.join(sorted(changed)) or 'none'}",
        correlation_id=_corr_id(request),
    )
    return payload(await _get_or_404(test_id))


@admin_router.delete("/api/monitoring/path-tests/{test_id}")
@scoped("admin")
async def delete_path_test(test_id: int, request: Request):
    test = await _get_or_404(test_id)
    resolved = await _resolve_alerts(test, engine.METRICS)
    await db.delete_path_test(test_id)
    await _audit(
        "monitoring",
        "path_test.deleted",
        user=_session_user(request),
        detail=f"path_test_id={test_id} name='{test['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


@admin_router.post("/api/monitoring/path-tests/{test_id}/run")
@scoped("admin")
async def run_path_test_now(test_id: int, request: Request):
    test = await _get_or_404(test_id)
    if not test.get("enabled"):
        # A disabled test raises nothing and keeps no path: a run would do both.
        raise HTTPException(status_code=409, detail="The path test is disabled: enable it to run it")
    if test.get("poller_id") is not None:
        raise HTTPException(
            status_code=409, detail="The path test runs from a remote poller, which runs it at its interval"
        )
    outcome = await run_path_test(test)
    await _audit(
        "monitoring",
        "path_test.run",
        user=_session_user(request),
        detail=f"path_test_id={test_id} status={outcome['status']}",
        correlation_id=_corr_id(request),
    )
    return payload(await _get_or_404(test_id))
