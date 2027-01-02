"""Tell the channels a workflow names that one of its approval steps waits,
and how a run of it ended.

Design: ``docs/superpowers/specs/2026-12-30-workflows-design.md``
("Notices", "Approval steps").

The engine's pass (``netcontrol.workflow_engine.workflow_pass``) calls
``approval_notice_pass`` after it moved the runs on. It settles every
approval step that waits and has no notice yet: the notice is stored in the
notification outbox in the transaction that marks the step
(``db.settle_workflow_approval_notice``), so two servers, or a server that
stops in between, send each notice once. The channels are read from the
workflow as it is now; a deleted workflow, or one that names none, owes no
notice and its step is only marked.

A notice names the workflow, the step, its note, who started the run and
the time the answer is due. It carries no input value and no device name.

``run_notice_pass`` does the same for a run that ended ``failed`` or
``cancelled`` (``workflow_runs.notified_at``,
``db.settle_workflow_run_notice``): one notice about the whole run, however
many steps failed, whoever started it and however (by hand, a schedule,
chat). It says how the run ended, why when the time limit ended it, how
many steps failed, and links to the run. A run that succeeded, one whose
workflow names no channel or was deleted, and one that ended more than a
day ago are only marked. A schedule and its workflow share the channels
already queued for this result. A run that is run again from a step owes
a new notice when it ends again.
"""

from __future__ import annotations

from datetime import UTC, datetime

import routes.database as db

from netcontrol.job_schedule_notices import RUN_PATH, _name
from netcontrol.public_url import absolute_url, load_base_url
from netcontrol.routes import notification_channels
from netcontrol.telemetry import configure_logging, increment_metric

LOGGER = configure_logging("plexus.workflows")

__all__ = [
    "APPROVALS_PATH",
    "BATCH",
    "EVENT",
    "RUN_EVENT",
    "approval_notice_pass",
    "build_approval_notice",
    "build_run_notice",
    "run_notice_pass",
]

# The ``event`` of the notice (``notification_channels.is_workflow_approval``).
EVENT = "workflow_approval"
# The ``event`` of the notice of a run's end (``notification_channels.is_workflow_run``).
RUN_EVENT = "workflow_run"
# How a run that owes a notice ended, as the notice says it, and how severe that is.
_RUN_RESULT = {"failed": ("Failed", "critical"), "cancelled": ("Cancelled", "warning")}
_STARTED_VIA = {"schedule": "a schedule", "chat": "a chat command"}
# How many steps one pass settles; the rest wait for the next.
BATCH = 50
# Where a person decides: the Approvals page.
APPROVALS_PATH = "/approvals"


def build_approval_notice(step: dict, base_url: str = "") -> dict:
    """The notice that ``step`` (a row of
    ``db.list_waiting_workflow_approvals``) waits for a person, in the
    shape a notification channel sends (an alert's keys, ``event``
    ``workflow_approval``). ``base_url``: the public base URL of the link."""
    key = str(step.get("step_key") or "")
    graph_step: dict = next((s for s in (step.get("graph") or {}).get("steps") or [] if s.get("key") == key), {})
    workflow = _name(step.get("workflow_name")) or f"workflow {step.get('workflow_id')}"
    step_name = _name(graph_step.get("name")) or key
    note = _name(graph_step.get("note"))
    started_by = _name(step.get("started_by"))
    deadline = str(step.get("deadline_utc") or "")
    url = absolute_url(base_url, APPROVALS_PATH)

    lines = [f"Workflow '{workflow}': step '{step_name}' of run {step.get('run_id')} waits for approval."]
    if started_by:
        lines.append(f"Started by: {started_by}")
    if note:
        lines.append(f"Note: {note}")
    if deadline:
        lines.append(f"Answer by: {deadline} (UTC). Without an answer the step ends as failed.")
    lines.append(f"Approve or deny: {url}")

    return {
        "event": EVENT,
        "alert_id": None,
        "host_id": None,
        "hostname": workflow,
        "severity": "warning",
        "metric": "workflow approval",
        "alert_type": EVENT,
        "message": "\n".join(lines),
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": f"plexus:workflow-approval:{step.get('run_id')}:{key}",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "workflow_id": step.get("workflow_id"),
        "workflow_name": workflow,
        "run_id": step.get("run_id"),
        "step_key": key,
        "step_name": step_name,
        "note": note,
        "started_by": started_by,
        "deadline_utc": deadline,
        "approvals_path": APPROVALS_PATH,
        "approvals_url": url,
    }


async def _settle(step: dict, base_url: str) -> int:
    """Settle one step's notice; how many channels it was queued for."""
    run_id, key = int(step["run_id"]), str(step["step_key"])
    channels = step.get("notify_channel_ids") or []
    if not channels:
        await db.settle_workflow_approval_notice(run_id, key)
        return 0
    notice = build_approval_notice(step, base_url)

    async def _store(entries: list[tuple[str, int, int]], payload: str) -> list[dict] | None:
        return await db.settle_workflow_approval_notice(run_id, key, entries, payload)

    queued = await notification_channels.queue_chosen(channels, notice, _store)
    if queued:
        increment_metric("jobs.workflow_run.notice.approval")
    return queued or 0


async def approval_notice_pass() -> int:
    """Settle the notice of every approval step that waits and has none yet
    (at most ``BATCH``). Returns how many notices were queued (one per
    channel). A step that fails is logged and left for the next pass; the
    others are still settled."""
    steps = await db.list_waiting_workflow_approvals(BATCH, to_notify=True)
    if not steps:
        return 0
    base_url = await load_base_url()
    queued = 0
    for step in steps:
        try:
            queued += await _settle(step, base_url)
        except Exception:
            LOGGER.exception(
                "workflow run %s: the notice of its approval step could not be queued; trying again next pass",
                step.get("run_id"),
            )
    return queued


def build_run_notice(run: dict, base_url: str = "") -> dict | None:
    """The notice of how ``run`` (a row of
    ``db.list_workflow_runs_to_notify``) ended, in the shape a notification
    channel sends (an alert's keys, ``event`` ``workflow_run``); ``None``
    for a run that owes none (it succeeded). It speaks of the run as a
    whole: no step is named, and no job, device or input value."""
    state = str(run.get("state") or "")
    if state not in _RUN_RESULT:
        return None
    text, severity = _RUN_RESULT[state]
    workflow = _name(run.get("workflow_name")) or f"workflow {run.get('workflow_id')}"
    started_by = _name(run.get("started_by"))
    via = _STARTED_VIA.get(str(run.get("started_via") or ""), "")
    reason = "The run passed its time limit" if run.get("reason") == "time_limit" else ""
    cancelled_by = _name(run.get("cancelled_by")) if state == "cancelled" else ""
    failed_steps = int(run.get("failed_steps") or 0)
    path = RUN_PATH.format(run_id=int(run["id"]))
    url = absolute_url(base_url, path)

    lines = [f"Workflow '{workflow}': run {run['id']} {text.lower()}."]
    if started_by:
        lines.append(f"Started by: {started_by}" + (f", through {via}" if via else ""))
    if reason:
        lines.append(f"Reason: {reason}")
    if cancelled_by:
        lines.append(f"Cancelled by: {cancelled_by}")
    if failed_steps:
        lines.append(f"Failed steps: {failed_steps}")
    lines.append(f"Workflow run {run['id']}: {url}")

    return {
        "event": RUN_EVENT,
        "alert_id": None,
        "host_id": None,
        "hostname": workflow,
        "severity": severity,
        "metric": "workflow run",
        "alert_type": RUN_EVENT,
        "message": "\n".join(lines),
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": f"plexus:workflow-run:{run['id']}:{run.get('state_rev')}",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "workflow_id": run.get("workflow_id"),
        "workflow_name": workflow,
        "run_id": run["id"],
        "result": state,
        "result_text": text,
        "reason": reason,
        "started_by": started_by,
        "started_via": str(run.get("started_via") or ""),
        "failed_step_count": failed_steps,
        "run_path": path,
        "run_url": url,
    }


async def _settle_run(run: dict, base_url: str) -> int:
    """Settle one run's notice; how many channels it was queued for."""
    run_id = int(run["id"])
    channels = run.get("notify_channel_ids") or []
    notice = None if run.get("stale") or not channels else build_run_notice(run, base_url)

    async def _store(entries: list[tuple[str, int, int]] | None = None, payload: str = "") -> list[dict] | None:
        return await db.settle_workflow_run_notice(run_id, entries, payload, state_rev=run["state_rev"])

    if notice is None:
        await _store()
        return 0

    queued = await notification_channels.queue_chosen(channels, notice, _store)
    if queued:
        increment_metric(f"jobs.workflow_run.notice.{notice['result']}")
    return queued or 0


async def run_notice_pass() -> int:
    """Settle the notice of every run that ended and has none yet (at most
    ``BATCH``). Returns how many notices were queued (one per channel). A
    run that fails is logged and left for the next pass; the others are
    still settled."""
    runs = await db.list_workflow_runs_to_notify(BATCH)
    if not runs:
        return 0
    base_url = await load_base_url()
    queued = 0
    for run in runs:
        try:
            queued += await _settle_run(run, base_url)
        except Exception:
            LOGGER.exception(
                "workflow run %s: the notice of its end could not be queued; trying again next pass", run.get("id")
            )
    return queued
