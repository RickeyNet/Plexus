"""Tell the channels a workflow names that one of its approval steps waits.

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
"""

from __future__ import annotations

from datetime import UTC, datetime

import routes.database as db

from netcontrol.job_schedule_notices import _name
from netcontrol.public_url import absolute_url, load_base_url
from netcontrol.routes import notification_channels
from netcontrol.telemetry import configure_logging, increment_metric

LOGGER = configure_logging("plexus.workflows")

__all__ = ["APPROVALS_PATH", "BATCH", "EVENT", "approval_notice_pass", "build_approval_notice"]

# The ``event`` of the notice (``notification_channels.is_workflow_approval``).
EVENT = "workflow_approval"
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
