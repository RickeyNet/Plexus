"""The notice of how a job schedule's run ended, for the notification
channels the schedule's creator chose.

A schedule names channels (``notify_channel_ids``) that hear when a run
fails, ends partly done, is cancelled or cannot start, and, with
``notify_on_success``, when it succeeds. The pass that decides due starts
(``netcontrol.job_schedule_dispatch``) calls ``notify_pass`` after it has
closed the runs whose job ended:

* A run that is over and not settled (``job_schedule_runs.notified_at``)
  gets one notice, built here from stored facts: the schedule, the saved
  job, the scheduled time, the result, the reason a start was not made, the
  names of the devices that failed and a link to the job.
* ``db.settle_job_schedule_run_notice`` marks the run and stores the notice
  in the notification outbox for every chosen channel in one transaction.
  A server that stops before the commit has stored nothing and the next
  pass (on either server) does it; after the commit the run is never looked
  at again, so the notice is stored once. From there the channel's sender
  delivers and retries it like an alert's notice
  (``netcontrol.routes.notification_channels``).
* A run that owes no notice (no channel chosen, a success nobody asked to
  hear of) is settled with none: a channel chosen later hears nothing about
  runs that were over before.

The channels are read when the run ends, so a change of the choice applies
to the runs that end after it.

No secret: the notice holds names, fixed wording and numbers only. It never
holds device output, a job's log lines, inputs, the credential or an error
text; every name goes through the redaction of a log line
(``telemetry.redact_text``) and is cut to one short line.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.public_url import absolute_url, load_base_url
from netcontrol.routes import notification_channels
from netcontrol.routes.job_schedules import RUN_REASONS
from netcontrol.telemetry import configure_logging, increment_metric, redact_text

LOGGER = configure_logging("plexus.job_schedules")

__all__ = ["EVENT", "RESULT_TEXT", "build_notice", "notify_pass", "run_result"]

# The ``event`` of the notice (``notification_channels.is_job_schedule``).
EVENT = "job_schedule"
# How many runs one pass settles; the rest wait for the next.
BATCH = 50
# How many failed devices a notice names; the rest are counted.
MAX_DEVICES = 20
_NAME_MAX = 120

# Each result, as a notice says it.
RESULT_TEXT = {
    "failed": "Failed",
    "partial": "Partly done",
    "not_started": "Did not start",
    "cancelled": "Cancelled",
    "success": "Succeeded",
}
_SEVERITY = {
    "failed": "critical",
    "partial": "warning",
    "not_started": "warning",
    "cancelled": "warning",
    "success": "info",
}
_JOB_REASONS = {
    "not_started": "The job did not start; its log says why",
    "denied": "Its approval was denied",
    "cancelled_early": "The job was cancelled before it started",
}


def _name(value: Any) -> str:
    """A name as a notice shows it: one line, redacted like a log line, cut
    to ``_NAME_MAX`` characters."""
    return redact_text(" ".join(str(value or "").split()))[:_NAME_MAX]


def run_result(run: dict) -> tuple[str, str]:
    """``(result, reason)`` of a run that is over (a row of
    ``db.list_job_schedule_runs_to_notify``): ``failed``, ``partial``,
    ``not_started``, ``cancelled`` or ``success``, with the reason in words
    where one is known. ``("", "")`` when how its job ended is not known
    (retention removed the job first)."""
    reason = RUN_REASONS.get(str(run.get("reason") or ""), "")
    if run.get("outcome") != "started":
        # Missed, skipped or refused: no job was made.
        return "not_started", reason
    if run.get("reason") == "start_deadline_passed":
        return "not_started", reason
    live = run.get("live_status")
    status = str(live or run.get("job_status") or "")
    # The job's own row says whether it ever ran; without it, take its status as it is.
    ran = live is None or bool(run.get("job_started_at"))
    if status in ("success", "partial"):
        return status, ""
    if status == "failed":
        return ("failed", "") if ran else ("not_started", _JOB_REASONS["not_started"])
    if status == "cancelled":
        return "cancelled", "" if ran else _JOB_REASONS["cancelled_early"]
    if status == "denied":
        return "not_started", _JOB_REASONS["denied"]
    return "", ""


def build_notice(run: dict, failed_devices: list[str], base_url: str = "") -> dict | None:
    """The notice of run ``run`` (a row of
    ``db.list_job_schedule_runs_to_notify``), in the shape a notification
    channel sends (an alert's keys, ``event`` ``job_schedule``).
    ``failed_devices``: the names of the devices that failed
    (``db.get_job_failed_hosts``). ``base_url``: the public base URL of the
    job link (``public_url``). ``None`` when the run's result is not known."""
    result, reason = run_result(run)
    if not result:
        return None
    schedule = _name(run.get("schedule_name")) or f"schedule {run.get('schedule_id')}"
    saved_job = _name(run.get("saved_job_name"))
    text = RESULT_TEXT[result]
    job_id = run.get("job_id") if run.get("live_status") is not None else None
    # The Jobs page, with the job's number; with no job, the saved jobs.
    path = f"/jobs?job={int(job_id)}" if job_id is not None else "/saved-jobs"
    url = absolute_url(base_url, path)

    devices: list[str] = []
    device_count = 0
    if result in ("failed", "partial"):
        devices = list(dict.fromkeys(filter(None, map(_name, failed_devices))))[:MAX_DEVICES]
        device_count = max(int(run.get("hosts_failed") or 0), len(devices))

    when = str(run.get("local_time") or "").replace("T", " ")
    zone = _name(run.get("time_zone"))
    scheduled_for = f"{when} ({zone}, UTC{run.get('utc_offset') or ''})" if when else str(run.get("due_utc") or "")

    lines = [f"Schedule '{schedule}'" + (f" of saved job '{saved_job}'" if saved_job else "") + f": {text.lower()}."]
    lines.append(f"Scheduled for: {scheduled_for}")
    if reason:
        lines.append(f"Reason: {reason}")
    if device_count:
        more = device_count - len(devices)
        named = ", ".join(devices) + (f" and {more} more" if more > 0 and devices else "")
        lines.append(f"Failed devices ({device_count}): {named}" if named else f"Failed devices: {device_count}")
    lines.append(f"Job {int(job_id)}: {url}" if job_id is not None else f"No job was made. Saved jobs: {url}")

    return {
        "event": EVENT,
        "alert_id": None,
        "host_id": None,
        "hostname": schedule,
        "severity": _SEVERITY[result],
        "metric": "job schedule",
        "alert_type": EVENT,
        "message": "\n".join(lines),
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": f"plexus:job-schedule:{run.get('schedule_id')}:{run.get('id')}",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "schedule_id": run.get("schedule_id"),
        "schedule_name": schedule,
        "saved_job_name": saved_job,
        "run_id": run.get("id"),
        "job_id": job_id,
        "result": result,
        "result_text": text,
        "reason": reason,
        "scheduled_for": scheduled_for,
        "due_utc": run.get("due_utc"),
        "failed_devices": devices,
        "failed_device_count": device_count,
        "job_path": path,
        "job_url": url,
    }


async def _settle(run: dict, base_url: str) -> int:
    """Settle one run's notice; how many channels it was queued for."""
    run_id = int(run["id"])
    notice = None
    if run.get("notify_channel_ids"):
        result, _reason = run_result(run)
        if result and (result != "success" or run.get("notify_on_success")):
            devices: list[str] = []
            if result in ("failed", "partial") and run.get("job_id") is not None:
                devices = await db.get_job_failed_hosts(int(run["job_id"]), MAX_DEVICES)
            notice = build_notice(run, devices, base_url)
    if notice is None:
        await db.settle_job_schedule_run_notice(run_id)
        return 0

    async def _store(entries: list[tuple[str, int, int]], payload: str) -> list[dict] | None:
        return await db.settle_job_schedule_run_notice(run_id, entries, payload)

    queued = await notification_channels.queue_chosen(run["notify_channel_ids"], notice, _store)
    if queued:
        increment_metric(f"jobs.schedule.notice.{notice['result']}")
    return queued or 0


async def notify_pass() -> int:
    """Settle the notice of every run that is over (at most ``BATCH``):
    queue it for the channels its schedule names, or mark the run as owing
    none. Returns how many notices were queued (one per channel). A run
    that fails is logged and left for the next pass; the others are still
    settled."""
    runs = await db.list_job_schedule_runs_to_notify(BATCH)
    if not runs:
        return 0
    base_url = await load_base_url()
    queued = 0
    for run in runs:
        try:
            queued += await _settle(run, base_url)
        except Exception:
            LOGGER.exception(
                "job schedule run %s: its notice could not be queued; trying again next pass", run.get("id")
            )
    return queued
