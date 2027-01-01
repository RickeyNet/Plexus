"""
config_drift.py -- Config drift detection routes: baselines, snapshots, drift events, revert, analysis.

Device secrets: snapshots, baselines and drift diffs are device
configuration, read under the rule of ``netcontrol.routes.config_visibility``
(as captured for ``config-backups.write`` with write access to the device,
masked for every other reader). Drift detection compares the stored text on
the server. A baseline saved from masked text gets its masked lines back from
the configuration it was read from, so the mask is never stored as the
intended configuration.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

import netcontrol.routes.state as state
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.bounded_map import BoundedDict
from netcontrol.db_errors import client_error_for
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    ObjectScope,
    group_filter,
    request_scope,
    require_group,
    require_host,
    require_hosts,
    require_object_host,
    scoped,
    ws_scope,
)
from netcontrol.routes import bigip_backup, opnsense_masking
from netcontrol.routes.auth import _get_user_features
from netcontrol.routes.config_visibility import (
    mask_commands,
    mask_config_record,
    mask_config_rows,
    mask_off_loop,
    restore_masked_lines,
    sees_raw_config,
    text_size,
)
from netcontrol.routes.device_config import get_device_config
from netcontrol.routes.shared import (
    LIVE_STREAMS,
    _audit,
    _compute_config_diff,
    _corr_id,
    _get_session,
    _push_config_to_device,
    caller_is_admin,
    credential_session,
    limit_websocket,
    require_credential_access,
    supervise_task,
    time_window,
    verify_ws_session,
)
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

LOGGER = configure_logging("plexus.config_drift")

router = APIRouter()
admin_router = APIRouter()  # /api/admin/* routes - registered with require_admin
ws_router = APIRouter()  # WebSocket routes - registered without HTTP auth dependency

# ── Pydantic Models ──────────────────────────────────────────────────────────


class ConfigBaselineCreate(BaseModel):
    host_id: int
    name: str = ""
    config_text: str
    source: str = "manual"


class ConfigBaselineUpdate(BaseModel):
    name: str | None = None
    config_text: str | None = None
    source: str | None = None


class ConfigDriftStatusUpdate(BaseModel):
    status: str  # "resolved" or "accepted"


# A capture's credential_id may be left out (None): OPNsense and BIG-IP
# are never read over SSH (their snapshot is the newest backup), and
# any other host of the capture then fails with NO_CREDENTIAL_MESSAGE.
class ConfigSnapshotCaptureRequest(BaseModel):
    host_id: int
    credential_id: int | None = None


class ConfigGroupCaptureRequest(BaseModel):
    group_id: int
    credential_id: int | None = None


class ConfigDriftAnalyzeRequest(BaseModel):
    host_id: int


class ConfigDriftAnalyzeGroupRequest(BaseModel):
    group_id: int


class ConfigDriftCheckRequest(BaseModel):
    host_id: int
    credential_id: int | None = None


class ConfigDriftBulkEventsRequest(BaseModel):
    event_ids: list[int]


class ConfigDriftRevertRequest(BaseModel):
    event_id: int
    credential_id: int


# ── Module-level state ────────────────────────────────────────────────────────

# Config capture job state (in-memory)
# capture_job_id -> {job_id, status, started_at, finished_at, output_lines}
_capture_jobs: dict[str, dict] = {}
_capture_job_sockets: dict[str, list] = {}

_revert_jobs: dict[str, dict] = {}
_revert_job_sockets: dict[str, list] = {}

_capture_jobs_lock = asyncio.Lock()
_revert_jobs_lock = asyncio.Lock()

_capture_sockets_lock = asyncio.Lock()
_revert_sockets_lock = asyncio.Lock()


# ── Helpers ──────────────────────────────────────────────────────────────────

# Object-level permissions: a record addressed by its own id answers what an
# unknown id answers when its host is outside the caller's read scope.
_BASELINE_NOT_FOUND = "Baseline not found"
_SNAPSHOT_NOT_FOUND = "Snapshot not found"
_EVENT_NOT_FOUND = "Drift event not found"
_NO_GROUP_HOSTS = "No hosts found in group"


def _job_visible(scope: ObjectScope, job: dict) -> bool:
    """Whether the caller may see a capture or revert job's device output:
    every host it touches must be readable (``group_ids`` is recorded when
    the job starts)."""
    group_ids = job.get("group_ids")
    if group_ids is None:
        return scope.unrestricted
    return all(scope.can_read_group(g) for g in group_ids)


def _group_ids(hosts: list[dict]) -> list[int | None]:
    return sorted({h.get("group_id") for h in hosts}, key=lambda g: (g is None, g or 0))


def _launcher(session: dict | None) -> dict:
    """Who started a capture or revert job, as its record holds it: the name
    (the server API token's for a request without a session) and the user
    id. The job is matched to its launcher by the id (``_is_launcher``): the
    record stays listed after the job ends, and in that time a name can pass
    to another account, an id cannot."""
    return {
        "launched_by": session["user"] if session else API_TOKEN_USER,
        "launched_by_id": session.get("user_id") if session else None,
    }


def _is_launcher(job: dict, session: dict | None) -> bool:
    """Whether ``session`` is the account that started ``job``. A job of the
    server API token has no launcher account: it is for admins."""
    launcher_id = job.get("launched_by_id")
    return launcher_id is not None and session is not None and session.get("user_id") == launcher_id


NO_CREDENTIAL_MESSAGE = (
    "No credential chosen: this device is read over SSH and needs one. "
    "Without a credential only OPNsense and BIG-IP devices are captured (from their newest backup)"
)


class CaptureCredentialMissing(ValueError):
    """A host read over SSH was captured without a credential."""


async def _capture_credential(request: Request, credential_id: int | None) -> dict | None:
    """The credential a capture uses, or None when none was chosen."""
    if credential_id is None:
        return None
    return await require_credential_access(credential_id, session=credential_session(request))


async def _capture_for_drift(host: dict, credentials: dict | None, *, max_age_seconds: int = 0) -> str:
    """The configuration text a drift snapshot of ``host`` stores. BIG-IP
    uses its latest complete API backup. An
    OPNsense firewall is never read over SSH: its snapshot is its newest
    config.xml backup, normalized and with secrets masked (raises
    ``OpnsenseBackupMissing`` without one). Any other host is read from the
    device the usual way, which needs ``credentials`` (raises
    ``CaptureCredentialMissing`` without them); ``max_age_seconds`` accepts
    a backup the device confirmed within that window instead
    (``get_device_config``)."""
    if bigip_backup.is_host(host):
        return await bigip_backup.snapshot_text(host["id"])
    if opnsense_masking.is_opnsense_host(host):
        return await opnsense_masking.drift_snapshot_text(host)
    if not credentials:
        raise CaptureCredentialMissing(NO_CREDENTIAL_MESSAGE)
    stored = await get_device_config(host, credentials, capture_method="drift", max_age_seconds=max_age_seconds)
    return stored.config_text


async def _save_snapshot(host_id: int, config_text: str, *, capture_method: str) -> int:
    # Persist the read-only origin even if the inventory link changes later.
    if bigip_backup.is_config(config_text):
        capture_method = f"bigip-{capture_method}"
    return await db.create_config_snapshot(host_id=host_id, config_text=config_text, capture_method=capture_method)


async def snapshot_and_analyze(host_id: int, config_text: str, *, capture_method: str) -> dict:
    """Store ``config_text`` as the host's newest drift snapshot and compare
    it with the host's baseline (``_analyze_drift_for_host``). The result
    also carries ``snapshot_id``."""
    snapshot_id = await _save_snapshot(
        host_id=host_id,
        config_text=config_text,
        capture_method=capture_method,
    )
    result = await _analyze_drift_for_host(host_id)
    result["snapshot_id"] = snapshot_id
    return result


def _drift_form(text: str) -> str:
    """An OPNsense config.xml in the normalized, masked form drift stores
    and compares; any other text unchanged."""
    return opnsense_masking.drift_form(text) if opnsense_masking.is_opnsense_text(text) else text


def _capture_failed(host: dict, exc: Exception) -> HTTPException:
    if isinstance(exc, bigip_backup.BackupError):
        return HTTPException(status_code=409, detail=bigip_backup.NO_BACKUP)
    if isinstance(exc, opnsense_masking.OpnsenseBackupMissing):
        return HTTPException(status_code=409, detail=opnsense_masking.NO_BACKUP_MESSAGE)
    if isinstance(exc, CaptureCredentialMissing):
        return HTTPException(status_code=400, detail=NO_CREDENTIAL_MESSAGE)
    LOGGER.error("config-drift: capture failed for host %s: %s", host["ip_address"], exc)
    return HTTPException(status_code=502, detail="SSH capture failed; see server logs")


_MAX_OUTPUT_LINES = 10_000
_MAX_OUTPUT_SIZE = 10 * 1024 * 1024  # 10 MB cap on revert output string


async def _broadcast_capture_line(job_id: str, text: str) -> None:
    """Send a text line to all WebSocket subscribers of a capture job."""
    job = _capture_jobs.get(job_id)
    if job:
        if len(job["output_lines"]) < _MAX_OUTPUT_LINES:
            job["output_lines"].append(text)
        elif len(job["output_lines"]) == _MAX_OUTPUT_LINES:
            job["output_lines"].append("[output truncated at 10k lines]\n")
    async with _capture_sockets_lock:
        sockets = list(_capture_job_sockets.get(job_id, []))
    dead = []
    for ws in sockets:
        try:
            await asyncio.wait_for(ws.send_json({"type": "line", "text": text}), timeout=5)
        except Exception:
            LOGGER.debug("capture broadcast: dropping dead WS for job %s", job_id)
            dead.append(ws)
    if dead:
        async with _capture_sockets_lock:
            for ws in dead:
                try:
                    _capture_job_sockets[job_id].remove(ws)
                except (ValueError, KeyError) as exc:
                    LOGGER.debug("capture broadcast: WS already removed for job %s: %s", job_id, exc)


async def _finish_capture_job(job_id: str, status: str) -> None:
    """Mark a capture job done, notify all WebSocket subscribers."""
    job = _capture_jobs.get(job_id)
    if job:
        job["status"] = status
        job["finished_at"] = datetime.now(UTC).isoformat()
    done_msg = {"type": "job_complete", "job_id": job_id, "status": status}
    async with _capture_sockets_lock:
        sockets = _capture_job_sockets.pop(job_id, [])
    for ws in sockets:
        try:
            await asyncio.wait_for(ws.send_json(done_msg), timeout=5)
        except Exception:
            LOGGER.debug("capture finish: dropping dead WS for job %s", job_id)

    # Schedule cleanup of in-memory job state after 5 minutes
    async def _deferred_capture_cleanup() -> None:
        await asyncio.sleep(300)
        async with _capture_jobs_lock:
            _capture_jobs.pop(job_id, None)

    supervise_task(asyncio.ensure_future(_deferred_capture_cleanup()), f"config-capture job {job_id} cleanup")


async def _run_config_capture_job(
    job_id: str,
    hosts: list[dict],
    credentials: dict | None,
    user: str,
) -> None:
    """Background task: capture running-config from hosts, streaming progress.

    Wrapped so the job is always finalized: if anything after the per-host
    loop (drift-analysis broadcasts, finish) raises, the job is still marked
    terminal and its in-memory record scheduled for cleanup - otherwise WS
    subscribers would stream forever and the record would leak.
    """
    status = "failed"
    try:
        status = await _capture_job_body(job_id, hosts, credentials, user)
    except Exception as exc:
        LOGGER.exception("config-drift: capture job %s crashed: %s", job_id, exc)
    finally:
        try:
            await _finish_capture_job(job_id, status)
        except Exception as exc:
            LOGGER.error("config-drift: could not finalize capture job %s: %s", job_id, exc)


async def _capture_job_body(
    job_id: str,
    hosts: list[dict],
    credentials: dict | None,
    user: str,
) -> str:
    """Capture running-config from hosts, streaming progress. Returns the
    terminal status; _run_config_capture_job owns finalization."""
    total = len(hosts)
    ok_count = 0
    fail_count = 0

    await _broadcast_capture_line(
        job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Starting config capture for {total} host(s)...\n"
    )

    sem = state.device_op_semaphore()

    captured_host_ids = []

    async def _capture_one(idx: int, h: dict):
        nonlocal ok_count, fail_count
        hostname = h.get("hostname", h.get("ip_address", "unknown"))
        ip = h.get("ip_address", "")
        async with sem:
            await _broadcast_capture_line(
                job_id,
                f"[{datetime.now(UTC).strftime('%H:%M:%S')}] ({idx}/{total}) Connecting to {hostname} ({ip})...\n",
            )
            try:
                config_text = await _capture_for_drift(h, credentials)
                sid = await _save_snapshot(
                    host_id=h["id"],
                    config_text=config_text,
                    capture_method="manual",
                )
                ok_count += 1
                captured_host_ids.append(h["id"])
                # Auto-set baseline if none exists for this host
                baseline = await db.get_config_baseline_for_host(h["id"])
                if not baseline:
                    await db.create_config_baseline(
                        host_id=h["id"],
                        name=f"{hostname} baseline",
                        config_text=config_text,
                        source="auto-capture",
                        created_by=user,
                    )
                    await _broadcast_capture_line(
                        job_id,
                        f"[{datetime.now(UTC).strftime('%H:%M:%S')}] ({idx}/{total}) \u2713 {hostname} \u2014 captured ({len(config_text)} chars, snapshot #{sid}) [baseline set]\n",
                    )
                else:
                    await _broadcast_capture_line(
                        job_id,
                        f"[{datetime.now(UTC).strftime('%H:%M:%S')}] ({idx}/{total}) \u2713 {hostname} \u2014 captured ({len(config_text)} chars, snapshot #{sid})\n",
                    )
            except Exception as exc:
                fail_count += 1
                await _broadcast_capture_line(
                    job_id,
                    f"[{datetime.now(UTC).strftime('%H:%M:%S')}] ({idx}/{total}) \u2717 {hostname} \u2014 FAILED: {exc}\n",
                )

    tasks = [asyncio.create_task(_capture_one(i + 1, h)) for i, h in enumerate(hosts)]
    await asyncio.gather(*tasks)

    await _broadcast_capture_line(
        job_id,
        f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Capture complete: {ok_count} succeeded, {fail_count} failed out of {total} host(s).\n",
    )

    # Run drift analysis for each successfully captured host
    if captured_host_ids:
        await _broadcast_capture_line(job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Running drift analysis...\n")
        drift_count = 0
        compliant_count = 0
        skip_count = 0
        for hid in captured_host_ids:
            try:
                result = await _analyze_drift_for_host(hid)
                if result.get("diff_summary") == "No baseline set":
                    skip_count += 1
                elif result.get("drifted"):
                    drift_count += 1
                else:
                    compliant_count += 1
            except Exception as exc:
                LOGGER.error("config-drift: analysis failed for host %s: %s", hid, exc)
        await _broadcast_capture_line(
            job_id,
            f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Analysis complete: {compliant_count} compliant, {drift_count} drifted, {skip_count} skipped (no baseline).\n",
        )

    return "completed" if fail_count == 0 else ("partial" if ok_count > 0 else "failed")


# host_id -> (key of the baseline/snapshot pair last compared, its diff). The
# scheduled check compares every baselined host each interval, and a large
# config takes about a second of difflib, so an unchanged pair reuses its
# diff. Only the diff is reused: the open/duplicate event handling in
# _analyze_drift_for_host still runs every time. The key holds the texts'
# digests beside the ids because a baseline is edited in place (same id) and
# ids can repeat after a database restore.
# Past the limit the hosts compared longest ago are dropped.
_DRIFT_DIFF_CACHE_MAX = 5000
_DRIFT_DIFF_CACHE: BoundedDict = BoundedDict(_DRIFT_DIFF_CACHE_MAX)


def _text_digest(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8", "surrogatepass")).hexdigest()


def _compare_drift_texts(baseline_text: str, snapshot_text: str) -> tuple[str, int, int]:
    """Diff a baseline and a snapshot. An OPNsense baseline or snapshot
    stored before masking (or pasted by hand) is compared in drift form too,
    so the diff never holds a secret."""
    return _compute_config_diff(
        _drift_form(baseline_text),
        _drift_form(snapshot_text),
        baseline_label="baseline",
        actual_label="running-config",
    )


async def _drift_diff(host_id: int, baseline: dict, snapshot: dict) -> tuple[str, int, int]:
    """``(diff_text, added, removed)`` of a host's baseline against its
    snapshot, computed in a worker thread unless this exact pair was the
    last one compared for the host."""
    key = (
        int(baseline["id"]),
        _text_digest(baseline.get("config_text")),
        int(snapshot["id"]),
        _text_digest(snapshot.get("config_text")),
    )
    cached = _DRIFT_DIFF_CACHE.get(host_id)
    if cached is not None and cached[0] == key:
        return cached[1]
    result = await asyncio.to_thread(_compare_drift_texts, baseline["config_text"], snapshot["config_text"])
    _DRIFT_DIFF_CACHE[host_id] = (key, result)
    return result


async def _analyze_drift_for_host(host_id: int) -> dict:
    """Compare latest snapshot vs baseline for a single host.

    Returns {drifted: bool, event_id: int|None, diff_summary: str}.
    """
    baseline = await db.get_config_baseline_for_host(host_id)
    if not baseline:
        return {"drifted": False, "event_id": None, "diff_summary": "No baseline set"}
    snapshot = await db.get_latest_config_snapshot(host_id)
    if not snapshot:
        return {"drifted": False, "event_id": None, "diff_summary": "No snapshot available"}

    diff_text, added, removed = await _drift_diff(host_id, baseline, snapshot)
    if not diff_text:
        return {"drifted": False, "event_id": None, "diff_summary": "In compliance"}

    # The scheduled check re-analyzes the same baseline/snapshot every
    # interval; without this guard one drifted host opens a duplicate event
    # (plus a history row) per cycle forever. Reuse the existing open event
    # when the drift is unchanged; a different diff is genuinely new drift.
    open_events = await db.get_config_drift_events(status="open", host_id=host_id, limit=20)
    for existing in open_events:
        if existing.get("baseline_id") == baseline["id"] and existing.get("diff_text") == diff_text:
            return {
                "drifted": True,
                "event_id": existing["id"],
                "diff_summary": f"+{added} -{removed} lines changed (already reported)",
            }

    event_id = await db.create_config_drift_event(
        host_id=host_id,
        snapshot_id=snapshot["id"],
        baseline_id=baseline["id"],
        diff_text=diff_text,
        diff_lines_added=added,
        diff_lines_removed=removed,
    )
    await db.create_config_drift_event_history(
        event_id=event_id,
        host_id=host_id,
        action="detected",
        from_status="",
        to_status="open",
        actor="system",
        details=f"+{added} -{removed} lines changed",
    )
    return {
        "drifted": True,
        "event_id": event_id,
        "diff_summary": f"+{added} -{removed} lines changed",
    }


async def _broadcast_revert_line(job_id: str, line: str):
    job = _revert_jobs[job_id]
    if len(job["output"]) < _MAX_OUTPUT_SIZE:
        job["output"] += line
    elif not job["output"].endswith("[output truncated]\n"):
        job["output"] += "[output truncated]\n"
    async with _revert_sockets_lock:
        sockets = list(_revert_job_sockets.get(job_id, []))
    dead = []
    for ws in sockets:
        try:
            await asyncio.wait_for(ws.send_json({"type": "line", "data": line}), timeout=5)
        except Exception:
            LOGGER.debug("revert broadcast: dropping dead WS for job %s", job_id)
            dead.append(ws)
    if dead:
        async with _revert_sockets_lock:
            for ws in dead:
                try:
                    _revert_job_sockets[job_id].remove(ws)
                except (ValueError, KeyError) as exc:
                    LOGGER.debug("revert broadcast: WS already removed for job %s: %s", job_id, exc)


async def _finish_revert_job(job_id: str, status: str = "completed"):
    _revert_jobs[job_id]["status"] = status
    async with _revert_sockets_lock:
        sockets = _revert_job_sockets.pop(job_id, [])
    for ws in sockets:
        try:
            await asyncio.wait_for(ws.send_json({"type": "job_complete", "status": status}), timeout=5)
        except Exception:
            LOGGER.debug("revert finish: dropping dead WS for job %s", job_id)

    # Schedule cleanup of in-memory job state after 5 minutes
    async def _deferred_revert_cleanup() -> None:
        await asyncio.sleep(300)
        async with _revert_jobs_lock:
            _revert_jobs.pop(job_id, None)

    supervise_task(asyncio.ensure_future(_deferred_revert_cleanup()), f"config-revert job {job_id} cleanup")


def _build_revert_commands(diff_text: str, baseline_text: str = "") -> list[str]:
    """Parse a unified diff and build the minimal set of config commands to revert drift.

    In the diff (baseline -> running-config):
      - Lines starting with '-' (not '---') = in baseline but missing from device -> re-add them
      - Lines starting with '+' (not '+++') = on device but not in baseline -> negate with 'no' prefix

    Context lines (unchanged, starting with ' ') are tracked so that indented
    sub-commands are emitted inside their correct config section (e.g.
    'interface GigabitEthernet0/1').  The optional *baseline_text* provides a
    fallback section lookup when the diff context window is too small.
    """
    # Build a section map from baseline text: indented line -> parent section header
    _section_map: dict[str, str] = {}
    if baseline_text:
        _cur = None
        for bline in baseline_text.splitlines():
            s = bline.strip()
            if not s or s.startswith("!") or s == "end":
                continue
            if not bline[0:1].isspace():
                _cur = bline.rstrip()
            elif _cur:
                _section_map[s] = _cur

    commands: list[str] = []
    current_section: str | None = None
    section_emitted = False

    def _ensure_section(cmd: str) -> None:
        """Emit the section header before an indented sub-command if needed."""
        nonlocal current_section, section_emitted
        if not (cmd and cmd[0].isspace()):
            return
        section = current_section or _section_map.get(cmd.strip())
        if section and not section_emitted:
            commands.append(section)
            section_emitted = True
            if not current_section:
                current_section = section

    for line in diff_text.splitlines():
        if line.startswith("---") or line.startswith("+++") or line.startswith("@@"):
            current_section = None
            section_emitted = False
            continue

        # Context line -- track section headers for proper config hierarchy
        if line.startswith(" "):
            ctx = line[1:]  # strip the leading diff space
            if ctx and not ctx[0].isspace():
                current_section = ctx.rstrip()
                section_emitted = False
            continue

        if line.startswith("-"):
            # Missing from device -- re-add the baseline line
            cmd = line[1:]  # strip the leading '-'
            stripped = cmd.strip()
            if not stripped or stripped.startswith("!") or stripped == "end":
                continue
            if stripped.startswith("Building configuration") or stripped.startswith("Current configuration"):
                continue
            # A non-indented command is itself a section header
            if not cmd[0:1].isspace():
                current_section = cmd.rstrip()
                section_emitted = True  # the command itself enters the section
            else:
                _ensure_section(cmd)
            commands.append(cmd.rstrip())
        elif line.startswith("+"):
            # Present on device but not in baseline -- negate it
            cmd = line[1:]  # strip the leading '+'
            stripped = cmd.strip()
            if not stripped or stripped.startswith("!") or stripped == "end":
                continue
            if stripped.startswith("Building configuration") or stripped.startswith("Current configuration"):
                continue
            _ensure_section(cmd)
            # Add 'no' prefix to remove the line, preserving indentation
            indent = cmd[: len(cmd) - len(cmd.lstrip())]
            if stripped.startswith("no "):
                # "no ..." line was added -- removing it means re-adding without "no"
                commands.append(indent + stripped[3:])
            else:
                commands.append(indent + "no " + stripped)
    return commands


async def _run_revert_job(
    job_id: str,
    event: dict,
    host: dict,
    baseline: dict,
    credentials: dict,
    user: str,
    *,
    mask_output: bool = False,
):
    """Background task: push only the changed lines back to the device, then re-capture and re-analyze.

    ``mask_output``: the launcher may not read the device's secrets, so the
    commands are pushed as built but shown with their secrets masked."""
    hostname = host.get("hostname", host["ip_address"])
    try:
        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Analyzing diff for {hostname}...\n"
        )

        diff_text = event.get("diff_text", "")
        config_lines = _build_revert_commands(diff_text, baseline.get("config_text", ""))

        if not config_lines:
            await _broadcast_revert_line(
                job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] No config changes to revert.\n"
            )
            await _finish_revert_job(job_id, "completed")
            return

        # Log what will be pushed
        await _broadcast_revert_line(
            job_id,
            f"[{datetime.now(UTC).strftime('%H:%M:%S')}] {len(config_lines)} lines to revert (only changed lines, not full config):\n",
        )
        for cmd in mask_commands(config_lines) if mask_output else config_lines:
            await _broadcast_revert_line(job_id, f"  {cmd}\n")

        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Connecting to {hostname} ({host['ip_address']})...\n"
        )

        output = await _push_config_to_device(host, credentials, config_lines)
        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Config pushed successfully.\n"
        )

        # Re-capture the running config to verify
        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Re-capturing running config to verify...\n"
        )
        new_config = (await get_device_config(host, credentials, capture_method="drift")).config_text
        sid = await db.create_config_snapshot(
            host_id=host["id"],
            config_text=new_config,
            capture_method="post-revert",
        )
        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Snapshot #{sid} captured ({len(new_config)} chars).\n"
        )

        # Re-analyze drift
        result = await _analyze_drift_for_host(host["id"])
        if result.get("drifted"):
            await _broadcast_revert_line(
                job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Warning: device still shows drift after revert.\n"
            )
        else:
            await _broadcast_revert_line(
                job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Device is now compliant with baseline.\n"
            )

        # Mark original event as resolved
        prev_status = event.get("status", "open")
        await db.update_config_drift_event_status(event["id"], "resolved", resolved_by=user)
        await db.create_config_drift_event_history(
            event_id=event["id"],
            host_id=event["host_id"],
            action="status_change",
            from_status=prev_status,
            to_status="resolved",
            actor=user,
            details="resolved after revert job completion",
        )
        await _broadcast_revert_line(
            job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Drift event marked as resolved.\n"
        )

        await _broadcast_revert_line(job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] Revert complete.\n")
        await _finish_revert_job(job_id, "completed")
    except Exception as exc:
        LOGGER.error("config-drift revert failed for %s: %s", hostname, exc)
        try:
            await db.create_config_drift_event_history(
                event_id=event["id"],
                host_id=event["host_id"],
                action="revert_failed",
                from_status=event.get("status", ""),
                to_status=event.get("status", ""),
                actor=user,
                details="revert job failed; see server logs",
            )
        except Exception as hist_exc:
            LOGGER.warning(
                "config-drift: failed to record revert_failed history for event %s: %s", event["id"], hist_exc
            )
        await _broadcast_revert_line(job_id, f"[{datetime.now(UTC).strftime('%H:%M:%S')}] FAILED: {exc}\n")
        await _finish_revert_job(job_id, "failed")


# ── Background loops ─────────────────────────────────────────────────────────


async def _refresh_api_snapshot(host_id: int) -> int | None:
    """Snapshot an API host only when its latest good backup changed."""
    host = await db.get_host(host_id)
    if not host or not (bigip_backup.is_host(host) or opnsense_masking.is_opnsense_host(host)):
        return None
    try:
        text = await _capture_for_drift(host, None)
    except (bigip_backup.BackupError, opnsense_masking.OpnsenseBackupMissing):
        return None
    latest = await db.get_latest_config_snapshot(host_id)
    if latest and latest.get("config_text") == text:
        return None
    return await _save_snapshot(host_id=host_id, config_text=text, capture_method="scheduled")


async def _run_config_drift_check_once() -> dict:
    """Run drift analysis on all hosts that have baselines."""
    if not state.CONFIG_DRIFT_CHECK_CONFIG.get("enabled"):
        return {"enabled": False, "hosts_checked": 0, "drifted": 0, "errors": 0}

    # Only the host_ids are needed to fan out; get_baselined_host_ids avoids
    # loading every baseline's full config_text blob (fetched again per host
    # inside _analyze_drift_for_host).
    host_ids = await db.get_baselined_host_ids()
    hosts_checked = 0
    drifted = 0
    errors = 0

    semaphore = state.device_op_semaphore()

    async def _check_one(host_id: int) -> dict:
        async with semaphore:
            await _refresh_api_snapshot(host_id)
            return await _analyze_drift_for_host(host_id)

    results = await asyncio.gather(
        *[_check_one(hid) for hid in host_ids],
        return_exceptions=True,
    )
    for hid, result in zip(host_ids, results):
        if isinstance(result, BaseException):
            errors += 1
            LOGGER.warning("config drift check failed for host_id=%s: %s", hid, result)
            continue
        hosts_checked += 1
        if result.get("drifted"):
            drifted += 1

    # Retention cleanup
    retention_days = int(
        state.CONFIG_DRIFT_CHECK_CONFIG.get(
            "snapshot_retention_days", state.CONFIG_DRIFT_CHECK_DEFAULTS["snapshot_retention_days"]
        )
    )
    try:
        await db.delete_old_config_snapshots(retention_days)
        await db.delete_old_config_drift_events(retention_days)
    except Exception as exc:
        LOGGER.warning("config drift retention cleanup failed: %s", exc)

    if hosts_checked > 0:
        LOGGER.info("config drift check: checked %d hosts, %d drifted, %d errors", hosts_checked, drifted, errors)
        increment_metric("config_drift.check.scheduled.success")

    return {
        "enabled": True,
        "hosts_checked": hosts_checked,
        "drifted": drifted,
        "errors": errors,
    }


async def _config_drift_check_loop() -> None:
    """Infinite loop that runs drift checks at configurable intervals."""
    while True:
        try:
            await asyncio.sleep(
                int(
                    state.CONFIG_DRIFT_CHECK_CONFIG.get(
                        "interval_seconds", state.CONFIG_DRIFT_CHECK_DEFAULTS["interval_seconds"]
                    )
                )
            )
            await _run_config_drift_check_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("config drift check loop failure: %s", redact_value(str(exc)))
            increment_metric("config_drift.check.scheduled.failed")
            await asyncio.sleep(state.CONFIG_DRIFT_CHECK_DEFAULTS["interval_seconds"])


# ── Routes: Baselines ────────────────────────────────────────────────────────


async def _require_baseline(request: Request | None, baseline_id: int, *, write: bool = False) -> dict:
    baseline = await db.get_config_baseline(baseline_id)
    if not baseline:
        raise HTTPException(status_code=404, detail=_BASELINE_NOT_FOUND)
    await require_object_host(request, baseline.get("host_id"), write=write, not_found=_BASELINE_NOT_FOUND)
    return baseline


async def _require_snapshot(request: Request, snapshot_id: int, *, write: bool = False) -> dict:
    snapshot = await db.get_config_snapshot(snapshot_id)
    if not snapshot:
        raise HTTPException(status_code=404, detail=_SNAPSHOT_NOT_FOUND)
    await require_object_host(request, snapshot.get("host_id"), write=write, not_found=_SNAPSHOT_NOT_FOUND)
    return snapshot


async def _require_event(request: Request, event_id: int, *, write: bool = False) -> dict:
    event = await db.get_config_drift_event(event_id)
    if not event:
        raise HTTPException(status_code=404, detail=_EVENT_NOT_FOUND)
    await require_object_host(request, event.get("host_id"), write=write, not_found=_EVENT_NOT_FOUND)
    return event


@router.get("/api/config-drift/baselines")
@scoped("list")
async def list_config_baselines(request: Request, host_id: int | None = Query(default=None)):
    """List config baselines, optionally filtered by host."""
    scope_filter = await group_filter(request)
    try:
        rows = await db.get_config_baselines(host_id=host_id, **scope_filter)
        return await mask_config_rows(request, rows, "config_text")
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("config-drift: list baselines error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list config baselines")


@router.get("/api/config-drift/baselines/{baseline_id}")
@scoped("baseline")
async def get_config_baseline(baseline_id: int, request: Request = None):
    """Get a single config baseline."""
    return await mask_config_record(request, await _require_baseline(request, baseline_id), "config_text")


@router.post("/api/config-drift/baselines", status_code=201)
@scoped("host")
async def create_config_baseline(body: ConfigBaselineCreate, request: Request):
    """Create or replace a config baseline for a host."""
    host = await require_host(request, body.host_id, write=True)
    session = _get_session(request)
    user = session["user"] if session else ""
    config_text = body.config_text
    if not await sees_raw_config(request, body.host_id):
        # Taken from the masked view of the newest snapshot: store its lines.
        latest = str((await db.get_latest_config_snapshot(body.host_id) or {}).get("config_text") or "")
        config_text = await mask_off_loop(len(config_text) + len(latest), restore_masked_lines, config_text, latest)
    if opnsense_masking.is_opnsense_host(host) or opnsense_masking.is_opnsense_text(config_text):
        config_text = await mask_off_loop(len(config_text), opnsense_masking.drift_form, config_text)
    baseline_id = await db.create_config_baseline(
        host_id=body.host_id,
        name=body.name,
        config_text=config_text,
        source=body.source,
        created_by=user,
    )
    await _audit(
        "config-drift",
        "baseline.created",
        user=user,
        detail=f"host_id={body.host_id} name={body.name!r}",
        correlation_id=_corr_id(request),
    )
    return {"id": baseline_id}


@router.put("/api/config-drift/baselines/{baseline_id}")
@scoped("baseline")
async def update_config_baseline_endpoint(baseline_id: int, body: ConfigBaselineUpdate, request: Request):
    """Update a config baseline."""
    existing = await _require_baseline(request, baseline_id, write=True)
    config_text = body.config_text
    if config_text is not None and not await sees_raw_config(request, existing.get("host_id")):
        # Edited from the masked view of this baseline: keep its secret lines.
        stored = str(existing.get("config_text") or "")
        config_text = await mask_off_loop(len(config_text) + len(stored), restore_masked_lines, config_text, stored)
    if config_text is not None:
        config_text = await mask_off_loop(len(config_text), _drift_form, config_text)
    await db.update_config_baseline(
        baseline_id,
        name=body.name,
        config_text=config_text,
        source=body.source,
    )
    session = _get_session(request)
    await _audit(
        "config-drift",
        "baseline.updated",
        user=session["user"] if session else "",
        detail=f"baseline_id={baseline_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.delete("/api/config-drift/baselines/{baseline_id}")
@scoped("baseline")
async def delete_config_baseline_endpoint(baseline_id: int, request: Request):
    """Delete a config baseline."""
    existing = await _require_baseline(request, baseline_id, write=True)
    await db.delete_config_baseline(baseline_id)
    session = _get_session(request)
    await _audit(
        "config-drift",
        "baseline.deleted",
        user=session["user"] if session else "",
        detail=f"baseline_id={baseline_id} host_id={existing.get('host_id')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Routes: Snapshots ────────────────────────────────────────────────────────


@router.get("/api/config-drift/snapshots")
@scoped("host")
async def list_config_snapshots(
    request: Request, host_id: int = Query(), limit: int = Query(default=50, ge=1, le=10000)
):
    """List config snapshots for a host (none for a host outside the
    caller's read scope, as for an unknown host)."""
    scope = await request_scope(request)
    if scope.restricted:
        host = await db.get_host(host_id)
        if not host or not scope.can_read_group(host.get("group_id")):
            return []
    return await db.get_config_snapshots_for_host(host_id, limit=limit)


@router.get("/api/config-drift/snapshots/{snapshot_id}")
@scoped("snapshot")
async def get_config_snapshot(snapshot_id: int, request: Request):
    """Get a single snapshot with full config text."""
    return await mask_config_record(request, await _require_snapshot(request, snapshot_id), "config_text")


@router.post("/api/config-drift/snapshots/capture")
@scoped("host")
async def capture_config_snapshot(body: ConfigSnapshotCaptureRequest, request: Request):
    """SSH to a device and capture its running-config."""
    host = await require_host(request, body.host_id, write=True)
    cred = await _capture_credential(request, body.credential_id)
    try:
        config_text = await _capture_for_drift(host, cred)
    except Exception as exc:
        raise _capture_failed(host, exc) from None
    snapshot_id = await _save_snapshot(
        host_id=body.host_id,
        config_text=config_text,
        capture_method="manual",
    )
    session = _get_session(request)
    await _audit(
        "config-drift",
        "snapshot.captured",
        user=session["user"] if session else "",
        detail=f"host_id={body.host_id} snapshot_id={snapshot_id}",
        correlation_id=_corr_id(request),
    )
    return {"snapshot_id": snapshot_id, "config_length": len(config_text)}


async def _require_capture_group(request: Request, group_id: int) -> None:
    """A caller limited to selected inventory groups captures only a group
    it may write (an unreadable one answers like an empty group)."""
    if (await request_scope(request)).restricted:
        await require_group(request, group_id, write=True, not_found=_NO_GROUP_HOSTS)


@router.post("/api/config-drift/snapshots/capture-group")
@scoped("group")
async def capture_group_config_snapshots(body: ConfigGroupCaptureRequest, request: Request):
    """Capture running-config for all hosts in a group."""
    await _require_capture_group(request, body.group_id)
    hosts = await db.get_hosts_for_group(body.group_id)
    if not hosts:
        raise HTTPException(status_code=404, detail="No hosts found in group")
    cred = await _capture_credential(request, body.credential_id)

    results = []
    sem = state.device_op_semaphore()

    async def _capture_one(h):
        async with sem:
            try:
                config_text = await _capture_for_drift(h, cred)
                sid = await _save_snapshot(
                    host_id=h["id"],
                    config_text=config_text,
                    capture_method="manual",
                )
                return {"host_id": h["id"], "hostname": h["hostname"], "ok": True, "snapshot_id": sid}
            except Exception as exc:
                return {"host_id": h["id"], "hostname": h["hostname"], "ok": False, "error": str(exc)}

    tasks = [asyncio.create_task(_capture_one(h)) for h in hosts]
    results = await asyncio.gather(*tasks)
    session = _get_session(request)
    await _audit(
        "config-drift",
        "snapshot.captured_group",
        user=session["user"] if session else "",
        detail=f"group_id={body.group_id} hosts={len(hosts)}",
        correlation_id=_corr_id(request),
    )
    return {"results": list(results)}


# ── Routes: Capture Jobs (background with WebSocket streaming) ───────────────


@router.post("/api/config-drift/snapshots/capture-job")
@scoped("group")
async def capture_config_job(body: ConfigGroupCaptureRequest, request: Request):
    """Start a background config capture job for a group, returning a job_id for WebSocket streaming."""
    await _require_capture_group(request, body.group_id)
    hosts = await db.get_hosts_for_group(body.group_id)
    if not hosts:
        raise HTTPException(status_code=404, detail="No hosts found in group")
    cred = await _capture_credential(request, body.credential_id)

    launcher = _launcher(_get_session(request))
    launched_by = launcher["launched_by"]
    job_id = str(uuid.uuid4())
    _capture_jobs[job_id] = {
        "job_id": job_id,
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": None,
        "output_lines": [],
        **launcher,
        "group_ids": _group_ids(hosts),
    }

    supervise_task(
        asyncio.create_task(_run_config_capture_job(job_id, hosts, cred, launched_by)),
        f"config-capture job {job_id}",
    )

    await _audit(
        "config-drift",
        "snapshot.capture_job",
        user=launched_by,
        detail=f"group_id={body.group_id} hosts={len(hosts)} job_id={job_id}",
        correlation_id=_corr_id(request),
    )
    return {"job_id": job_id, "host_count": len(hosts)}


@router.post("/api/config-drift/snapshots/capture-single-job")
@scoped("host")
async def capture_config_single_job(body: ConfigSnapshotCaptureRequest, request: Request):
    """Start a background config capture job for a single host, returning a job_id for WebSocket streaming."""
    host = await require_host(request, body.host_id, write=True)
    cred = await _capture_credential(request, body.credential_id)

    launcher = _launcher(_get_session(request))
    launched_by = launcher["launched_by"]
    job_id = str(uuid.uuid4())
    _capture_jobs[job_id] = {
        "job_id": job_id,
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": None,
        "output_lines": [],
        **launcher,
        "group_ids": _group_ids([host]),
    }

    supervise_task(
        asyncio.create_task(_run_config_capture_job(job_id, [host], cred, launched_by)),
        f"config-capture job {job_id}",
    )

    await _audit(
        "config-drift",
        "snapshot.capture_job",
        user=launched_by,
        detail=f"host_id={body.host_id} job_id={job_id}",
        correlation_id=_corr_id(request),
    )
    return {"job_id": job_id, "host_count": 1}


@router.get("/api/config-drift/capture-job/{job_id}")
@scoped("job")
async def get_capture_job(job_id: str, request: Request):
    """Return status and output for a config capture job (not found for a
    caller who may not read every host it captures, or who is neither its
    launcher nor an admin, as the WebSocket twin)."""
    job = _capture_jobs.get(job_id)
    if (
        not job
        or not (_is_launcher(job, _get_session(request)) or await caller_is_admin(request))
        or not _job_visible(await request_scope(request), job)
    ):
        raise HTTPException(status_code=404, detail="Capture job not found")
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
        "output": "".join(job["output_lines"]),
    }


@ws_router.websocket("/ws/config-capture/{job_id}")
@scoped("job")
@limit_websocket(LIVE_STREAMS)
async def websocket_config_capture(websocket: WebSocket, job_id: str):
    """Stream config capture job output in real-time."""
    token = websocket.cookies.get("session")
    session = await verify_ws_session(token, websocket)
    if not session:
        await websocket.close(code=1008)
        return

    user = await db.get_user_by_id(session["user_id"])
    if not user:
        await websocket.close(code=1008)
        return

    features = await _get_user_features(user)
    if user.get("role") != "admin" and "config-drift" not in features:
        await websocket.close(code=1008)
        return

    job = _capture_jobs.get(job_id)
    # Object-level permissions: a job touching a host the caller may not
    # read answers like an unknown job.
    if job and not _job_visible(await ws_scope(session), job):
        job = None
    if not job:
        await websocket.accept()
        await websocket.send_json({"type": "error", "message": "Job not found"})
        await websocket.close()
        return
    # Object-level authz: only the job's launcher (or an admin) may stream its
    # device output. UUID keys already make cross-user enumeration impractical;
    # this closes the gap for defense in depth (matches the jobs WS).
    if user.get("role") != "admin" and not _is_launcher(job, session):
        await websocket.close(code=1008)
        return

    await websocket.accept()

    # Replay accumulated output
    for line in list(job.get("output_lines", [])):
        await websocket.send_json({"type": "line", "text": line})

    # If already done, notify and close
    if job["status"] not in ("running", "pending"):
        await websocket.send_json({"type": "job_complete", "job_id": job_id, "status": job["status"]})
        await websocket.close()
        return

    # Subscribe to live events
    async with _capture_sockets_lock:
        if job_id not in _capture_job_sockets:
            _capture_job_sockets[job_id] = []
        _capture_job_sockets[job_id].append(websocket)

    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=120)
            except TimeoutError:
                try:
                    await websocket.send_json({"type": "ping"})
                except Exception:
                    break
    except WebSocketDisconnect as exc:
        LOGGER.debug("capture WS disconnected for job %s: %s", job_id, exc)
    finally:
        async with _capture_sockets_lock:
            if job_id in _capture_job_sockets and websocket in _capture_job_sockets[job_id]:
                _capture_job_sockets[job_id].remove(websocket)


@router.delete("/api/config-drift/snapshots/{snapshot_id}")
@scoped("snapshot")
async def delete_config_snapshot_endpoint(snapshot_id: int, request: Request):
    """Delete a config snapshot."""
    existing = await _require_snapshot(request, snapshot_id, write=True)
    await db.delete_config_snapshot(snapshot_id)
    session = _get_session(request)
    user = session["user"] if session else ""
    await _audit(
        "config_drift",
        "snapshot.deleted",
        user=user,
        detail=f"snapshot_id={snapshot_id} host_id={existing.get('host_id', '')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Routes: Drift Events ─────────────────────────────────────────────────────


@router.get("/api/config-drift/hosts/{host_id}/change-marks")
@scoped("host")
async def host_config_change_marks(
    request: Request,
    host_id: int,
    start: str | None = Query(default=None, max_length=64),
    end: str | None = Query(default=None, max_length=64),
):
    """The config changes detected on one host from ``start`` to ``end``
    (ISO 8601; both kept; no offset: UTC; 400 for anything else; default the last day), for the
    marks on the device charts: no diff text, and no other host's changes."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    since, until = time_window(start, end)
    return {"changes": await db.get_host_config_change_marks(host_id, since, until)}


@router.get("/api/config-drift/events")
@scoped("list")
async def list_config_drift_events(
    request: Request,
    status: str | None = Query(default=None),
    host_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=10000),
) -> list[dict]:
    """List drift events with optional filters, without their diffs: each
    row carries ``diff_size`` (characters of the diff as this caller may
    read it) and ``diff_key`` (equal for events with the same added and
    removed lines, to group them). ``GET /api/config-drift/events/{id}``
    returns one event's diff."""
    rows = await db.get_config_drift_events(status=status, host_id=host_id, limit=limit, **await group_filter(request))
    await mask_config_rows(request, rows, "diff_text", keep_lines=True)
    await mask_off_loop(text_size(*rows), _summarize_drift_diffs, rows)
    return rows


def _summarize_drift_diffs(rows: list[dict]) -> None:
    """Replace each event's (masked) ``diff_text`` with its ``diff_size``
    and ``diff_key``, in place."""
    for row in rows:
        diff_text = str(row.pop("diff_text", "") or "")
        row["diff_size"] = len(diff_text)
        row["diff_key"] = _drift_change_key(diff_text)


def _drift_change_key(diff_text: str) -> str:
    """A short digest of the added and removed lines of a unified diff (not
    its ``---``/``+++`` headers, hunk lines or context, which carry per-host
    text), so the same change on several hosts has one key; ``""`` for an
    empty diff."""
    changed = "\n".join(
        line for line in diff_text.split("\n") if line[:1] in ("+", "-") and not line.startswith(("---", "+++"))
    ).strip()
    return hashlib.sha256(changed.encode()).hexdigest()[:16] if changed else ""


async def _bulk_close_drift_events(event_ids: list[int], to_status: str, request: Request) -> int:
    """Move the open events among ``event_ids`` to ``to_status``.

    ``accepted`` also makes each event's snapshot the host's new baseline;
    ``resolved`` leaves the baselines alone. Events that are not open are
    skipped. Returns the number of events changed.
    """
    if not event_ids:
        raise HTTPException(status_code=400, detail="event_ids required")
    session = _get_session(request)
    user = session["user"] if session else ""
    unique_ids = list(dict.fromkeys(event_ids))
    events = await db.get_config_drift_events_by_ids(unique_ids)
    if (await request_scope(request)).restricted:
        # Every event must be known and its host writable, else nothing changes.
        if len(events) != len(unique_ids):
            raise HTTPException(status_code=404, detail=_EVENT_NOT_FOUND)
        await require_hosts(request, [e["host_id"] for e in events], write=True, not_found=_EVENT_NOT_FOUND)
    open_events = [e for e in events if e.get("status") == "open"]
    snapshots_by_id: dict = {}
    if to_status == "accepted":
        snapshot_ids = [e["snapshot_id"] for e in open_events if e.get("snapshot_id")]
        snapshots_by_id = {s["id"]: s for s in await db.get_config_snapshots_by_ids(snapshot_ids)}
    verb = "accept" if to_status == "accepted" else "resolve"
    changed = 0
    for event in open_events:
        from_status = event.get("status", "")
        await db.update_config_drift_event_status(event["id"], to_status, resolved_by=user)
        snapshot = snapshots_by_id.get(event.get("snapshot_id"))
        if snapshot and snapshot.get("config_text"):
            hostname = event.get("hostname") or f"host-{event['host_id']}"
            await db.create_config_baseline(
                host_id=event["host_id"],
                name=f"{hostname} baseline",
                config_text=snapshot["config_text"],
                source="accepted-drift",
                created_by=user,
            )
        await db.create_config_drift_event_history(
            event_id=event["id"],
            host_id=event["host_id"],
            action="status_change",
            from_status=from_status,
            to_status=to_status,
            actor=user,
            details=f"bulk {verb}",
        )
        changed += 1
    await _audit(
        "config-drift",
        f"drift.bulk_{to_status}",
        user=user,
        detail=f"count={changed} ids={event_ids[:20]}",
        correlation_id=_corr_id(request),
    )
    return changed


@router.post("/api/config-drift/events/bulk-accept")
@scoped("hosts")
async def bulk_accept_drift_events(body: ConfigDriftBulkEventsRequest, request: Request):
    """Accept multiple drift events at once, updating baselines for each."""
    accepted = await _bulk_close_drift_events(body.event_ids, "accepted", request)
    return {"ok": True, "accepted": accepted}


@router.post("/api/config-drift/events/bulk-resolve")
@scoped("hosts")
async def bulk_resolve_drift_events(body: ConfigDriftBulkEventsRequest, request: Request):
    """Mark multiple drift events resolved at once; baselines are unchanged."""
    resolved = await _bulk_close_drift_events(body.event_ids, "resolved", request)
    return {"ok": True, "resolved": resolved}


@router.get("/api/config-drift/events/{event_id}")
@scoped("event")
async def get_config_drift_event(event_id: int, request: Request):
    """Get a single drift event with diff text."""
    return await mask_config_record(request, await _require_event(request, event_id), "diff_text", keep_lines=True)


@router.get("/api/config-drift/events/{event_id}/history")
@scoped("event")
async def get_config_drift_event_history(
    event_id: int, request: Request, limit: int = Query(default=200, ge=1, le=2000)
):
    """Return lifecycle history entries for a single drift event."""
    await _require_event(request, event_id)
    return await db.get_config_drift_event_history(event_id, limit=limit)


@router.put("/api/config-drift/events/{event_id}/status")
@scoped("event")
async def update_config_drift_event_status(event_id: int, body: ConfigDriftStatusUpdate, request: Request):
    """Update drift event status to resolved or accepted."""
    if body.status not in ("resolved", "accepted", "open"):
        raise HTTPException(status_code=400, detail="Status must be 'open', 'resolved', or 'accepted'")
    event = await _require_event(request, event_id, write=True)
    session = _get_session(request)
    user = session["user"] if session else ""
    from_status = event.get("status", "")
    await db.update_config_drift_event_status(event_id, body.status, resolved_by=user)

    # When accepting, update the baseline to match the snapshot (the new config is now the standard)
    if body.status == "accepted" and event.get("snapshot_id"):
        snapshot = await db.get_config_snapshot(event["snapshot_id"])
        if snapshot and snapshot.get("config_text"):
            host = await db.get_host(event["host_id"])
            hostname = host["hostname"] if host else f"host-{event['host_id']}"
            await db.create_config_baseline(
                host_id=event["host_id"],
                name=f"{hostname} baseline",
                config_text=snapshot["config_text"],
                source="accepted-drift",
                created_by=user,
            )
            LOGGER.info(
                "config-drift: baseline updated for host %s after accepting event %s", event["host_id"], event_id
            )

    await db.create_config_drift_event_history(
        event_id=event_id,
        host_id=event["host_id"],
        action="status_change",
        from_status=from_status,
        to_status=body.status,
        actor=user,
        details="single status update",
    )

    await _audit(
        "config-drift",
        f"drift.{body.status}",
        user=user,
        detail=f"event_id={event_id} host_id={event.get('host_id')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Routes: Revert ───────────────────────────────────────────────────────────


@router.post("/api/config-drift/events/revert")
@scoped("event")
async def revert_drift_event(body: ConfigDriftRevertRequest, request: Request):
    """Revert a device to its baseline config by pushing the baseline via SSH."""
    event = await _require_event(request, body.event_id, write=True)

    host = await db.get_host(event["host_id"])
    if not host:
        raise HTTPException(status_code=404, detail="Host not found")

    baseline = await db.get_config_baseline_for_host(event["host_id"])
    if (
        bigip_backup.is_host(host) or bigip_backup.is_config((baseline or {}).get("config_text"))
        or bigip_backup.is_capture(event)
    ):
        raise HTTPException(status_code=400, detail=bigip_backup.READ_ONLY)
    # No write path to an OPNsense firewall: its drift is accepted or fixed
    # on the firewall, never pushed back from Plexus.
    if opnsense_masking.is_opnsense_host(host) or opnsense_masking.is_opnsense_text(
        (baseline or {}).get("config_text")
    ):
        raise HTTPException(status_code=400, detail=opnsense_masking.REVERT_REFUSED_MESSAGE)
    if not baseline or not baseline.get("config_text"):
        raise HTTPException(status_code=400, detail="No baseline config found for this host")

    session = _get_session(request)
    credentials = await require_credential_access(body.credential_id, session=credential_session(request))
    user = session["user"] if session else ""

    job_id = str(uuid.uuid4())
    _revert_jobs[job_id] = {
        "status": "running",
        "output": "",
        "event_id": body.event_id,
        "host_id": event["host_id"],
        **_launcher(session),
        "group_ids": _group_ids([host]),
    }
    _revert_job_sockets[job_id] = []

    mask_output = not await sees_raw_config(request, event["host_id"])
    supervise_task(
        asyncio.create_task(_run_revert_job(job_id, event, host, baseline, credentials, user, mask_output=mask_output)),
        f"config-revert job {job_id}",
    )
    await db.create_config_drift_event_history(
        event_id=body.event_id,
        host_id=event["host_id"],
        action="revert_started",
        from_status=event.get("status", ""),
        to_status=event.get("status", ""),
        actor=user,
        details=f"revert job started id={job_id}",
    )

    await _audit(
        "config-drift",
        "drift.revert",
        user=user,
        detail=f"event_id={body.event_id} host_id={event['host_id']} job_id={job_id}",
        correlation_id=_corr_id(request),
    )
    return {"job_id": job_id}


@ws_router.websocket("/ws/config-revert/{job_id}")
@scoped("job")
@limit_websocket(LIVE_STREAMS)
async def ws_config_revert(websocket: WebSocket, job_id: str):
    """WebSocket for streaming revert job output."""
    token = websocket.cookies.get("session")
    session = await verify_ws_session(token, websocket)
    if not session:
        await websocket.close(code=1008)
        return

    user = await db.get_user_by_id(session["user_id"])
    if not user:
        await websocket.close(code=1008)
        return

    features = await _get_user_features(user)
    if user.get("role") != "admin" and "config-drift" not in features:
        await websocket.close(code=1008)
        return

    job = _revert_jobs.get(job_id)
    # Object-level permissions: a job on a host the caller may not read
    # answers like an unknown job.
    if job and not _job_visible(await ws_scope(session), job):
        job = None
    if not job:
        await websocket.accept()
        await websocket.send_json({"type": "error", "data": "Job not found"})
        await websocket.close()
        return
    # Object-level authz: only the job's launcher (or an admin) may stream it.
    if user.get("role") != "admin" and not _is_launcher(job, session):
        await websocket.close(code=1008)
        return

    await websocket.accept()

    # Replay history
    if job["output"]:
        for line in job["output"].splitlines(keepends=True):
            await websocket.send_json({"type": "line", "data": line})

    if job["status"] != "running":
        await websocket.send_json({"type": "job_complete", "status": job["status"]})
        await websocket.close()
        return

    async with _revert_sockets_lock:
        _revert_job_sockets.setdefault(job_id, []).append(websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=120)
            except TimeoutError:
                try:
                    await websocket.send_json({"type": "ping"})
                except Exception:
                    break
    except WebSocketDisconnect as exc:
        LOGGER.debug("revert WS disconnected for job %s: %s", job_id, exc)
    finally:
        async with _revert_sockets_lock:
            if websocket in _revert_job_sockets.get(job_id, []):
                _revert_job_sockets[job_id].remove(websocket)


# ── Routes: Analysis ─────────────────────────────────────────────────────────


@router.post("/api/config-drift/analyze")
@scoped("host")
async def analyze_config_drift(body: ConfigDriftAnalyzeRequest, request: Request):
    """Run drift analysis for a single host (it may open a drift event: a
    write)."""
    host = await require_host(request, body.host_id, write=True)
    result = await _analyze_drift_for_host(body.host_id)
    session = _get_session(request)
    await _audit(
        "config-drift",
        "drift.analyzed",
        user=session["user"] if session else "",
        detail=f"host_id={body.host_id} drifted={result['drifted']}",
        correlation_id=_corr_id(request),
    )
    result["host_id"] = body.host_id
    result["hostname"] = host["hostname"]
    return result


@router.post("/api/config-drift/analyze-group")
@scoped("group")
async def analyze_group_config_drift(body: ConfigDriftAnalyzeGroupRequest, request: Request):
    """Run drift analysis for all hosts in a group."""
    await _require_capture_group(request, body.group_id)
    hosts = await db.get_hosts_for_group(body.group_id)
    if not hosts:
        raise HTTPException(status_code=404, detail="No hosts found in group")
    results = []
    for h in hosts:
        r = await _analyze_drift_for_host(h["id"])
        r["host_id"] = h["id"]
        r["hostname"] = h["hostname"]
        results.append(r)
    session = _get_session(request)
    drifted_count = sum(1 for r in results if r["drifted"])
    await _audit(
        "config-drift",
        "drift.analyzed_group",
        user=session["user"] if session else "",
        detail=f"group_id={body.group_id} hosts={len(results)} drifted={drifted_count}",
        correlation_id=_corr_id(request),
    )
    return {"results": results}


@router.post("/api/config-drift/check")
@scoped("host")
async def full_config_drift_check(body: ConfigDriftCheckRequest, request: Request):
    """Full cycle: capture running-config then analyze drift for one host."""
    host = await require_host(request, body.host_id, write=True)
    cred = await _capture_credential(request, body.credential_id)
    try:
        config_text = await _capture_for_drift(host, cred)
    except Exception as exc:
        raise _capture_failed(host, exc) from None
    result = await snapshot_and_analyze(body.host_id, config_text, capture_method="manual")
    result["host_id"] = body.host_id
    result["hostname"] = host["hostname"]
    session = _get_session(request)
    await _audit(
        "config-drift",
        "drift.check",
        user=session["user"] if session else "",
        detail=f"host_id={body.host_id} drifted={result['drifted']}",
        correlation_id=_corr_id(request),
    )
    return result


# ── Routes: Summary ──────────────────────────────────────────────────────────


@router.get("/api/config-drift/summary")
@scoped("list")
async def get_config_drift_summary(request: Request = None):
    """Return drift detection summary stats (over the hosts the caller may
    read)."""
    return await db.get_config_drift_summary(**await group_filter(request))


# ── Routes: Admin Config Drift Schedule ──────────────────────────────────────


@admin_router.get("/api/admin/config-drift")
async def admin_get_config_drift_config():
    """Get the scheduled drift check configuration."""
    return state.CONFIG_DRIFT_CHECK_CONFIG


@admin_router.put("/api/admin/config-drift")
async def admin_update_config_drift_config(body: dict, request: Request):
    """Update drift check schedule settings."""
    state.CONFIG_DRIFT_CHECK_CONFIG = state._sanitize_config_drift_check_config(body)
    await db.set_auth_setting("config_drift_check", state.CONFIG_DRIFT_CHECK_CONFIG)
    session = _get_session(request)
    await _audit(
        "config-drift",
        "config.updated",
        user=session["user"] if session else "",
        detail=f"enabled={state.CONFIG_DRIFT_CHECK_CONFIG['enabled']} interval={state.CONFIG_DRIFT_CHECK_CONFIG['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return state.CONFIG_DRIFT_CHECK_CONFIG


@admin_router.post("/api/admin/config-drift/run-now")
async def admin_run_config_drift_check_now(request: Request):
    """Trigger an immediate scheduled drift check."""
    result = await _run_config_drift_check_once()
    session = _get_session(request)
    await _audit(
        "config-drift",
        "check.manual",
        user=session["user"] if session else "",
        detail=f"hosts_checked={result.get('hosts_checked', 0)} drifted={result.get('drifted', 0)}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "result": result}
