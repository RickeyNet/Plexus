"""Durable recovery attempts, monitoring evidence and the per-revision failure limit."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from netcontrol.integrations.traffic import parse_time

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list

__all__ = ["claim_fix_checks", "observe_fix_poll", "finish_fix_check", "fix_results"]


async def claim_fix_checks(limit: int = 4) -> list[dict]:
    """Spend a read before network I/O. Its attempt number fences late replies.
    A crashed server leaves the next attempt due, never a job to relaunch."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE fix_proposals p SET check_attempts = check_attempts + 1,
                      check_due = clock_timestamp() + INTERVAL '100 seconds', check_result = NULL
               WHERE id IN (
                 SELECT f.id FROM fix_proposals f JOIN jobs j ON j.id = f.job_id AND j.fix_proposal_id = f.id
                 WHERE f.state = 'verifying' AND f.check_attempts < 3 AND j.end_reason = ''
                   AND j.status IN ('success','partial','failed') AND f.stop_requested = 0
                   AND (f.check_due IS NULL OR f.check_due <= clock_timestamp())
                   AND j.finished_at::timestamptz BETWEEN clock_timestamp() - INTERVAL '5 minutes' AND clock_timestamp()
                 ORDER BY f.check_due NULLS FIRST, f.id LIMIT ? FOR UPDATE OF f SKIP LOCKED
               ) RETURNING id, check_attempts""", (limit,),
        )
        claims = rows_to_list(await cursor.fetchall())
        await db.commit()
        return claims
    finally:
        await db.close()


async def observe_fix_poll(
    host_id: int, poll_id: int, started_at: datetime, read_at: datetime,
    assess: Callable[[dict, dict, datetime], bool | None],
) -> None:
    """Assess the latest post-job sample, even when no alert row was mutated.
    The active-host reservation permits at most one verification on this host."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """SELECT p.id, e.evidence_json, a.fix_condition_json, j.finished_at::timestamptz AS finished,
                      m.poll_status
               FROM fix_proposals p JOIN fix_events e ON e.id = p.event_id
               JOIN jobs j ON j.id = p.job_id AND j.fix_proposal_id = p.id
               JOIN monitoring_alerts a ON a.id = p.alert_id AND a.host_id = p.host_id
               JOIN monitoring_polls m ON m.id = ? AND m.host_id = p.host_id
               WHERE p.host_id = ? AND p.state = 'verifying'
                 AND p.generation BETWEEN a.fix_occurrence_start AND a.fix_generation
                 AND NOT EXISTS (SELECT 1 FROM monitoring_alerts newer
                                 WHERE newer.dedup_key = a.dedup_key AND newer.id > a.id)
                 AND m.polled_at::timestamptz > j.finished_at::timestamptz
                 AND ?::timestamptz > j.finished_at::timestamptz AND ?::timestamptz <= clock_timestamp()
                 AND (p.check_read_at IS NULL OR p.check_read_at < ?::timestamptz)""",
            (poll_id, host_id, started_at, read_at, read_at),
        )
        row = row_to_dict(await cursor.fetchone())
        if not row:
            return
        fault = None
        # The pool's timestamptz codec returns UTC text, including for casts.
        finished = parse_time(row["finished"])
        if finished and row["poll_status"] == "ok":
            fault = assess(json.loads(row["evidence_json"]), json.loads(row["fix_condition_json"] or "{}"), finished)
        # An incomplete later read supersedes a good earlier one as well.
        await db.execute(
            """UPDATE fix_proposals SET check_poll_id = ?, check_read_at = ?, check_fault = ?
               WHERE id = ? AND state = 'verifying' AND (check_read_at IS NULL OR check_read_at < ?)""",
            (poll_id if fault is not None else None, read_at, None if fault is None else int(fault), row["id"], read_at),
        )
        await db.commit()
    finally:
        await db.close()


def _outcome(p: dict, result: str) -> str:
    if result not in ("exporting", "disabled", "unconfirmed"):
        return "unknown"
    if not p["alert_id"]:
        return {"exporting": "verified", "disabled": "still_failing"}.get(result, "unknown")
    if not p["same_occurrence"] or not p["fresh"] or not p["check_poll_id"]:
        return "unknown"
    # A stationary counter cannot prove recovery. The linked alert's own
    # fresh reading can still prove that its condition persists.
    if p["check_fault"] == 1:
        return "still_failing"
    if p["check_fault"] == 0 and result == "exporting":
        return "verified"
    return "unknown"


async def finish_fix_check(context: dict, attempt: int, result: str, sample: str | None) -> None:
    """Serialize the last three outcomes with edits and other servers.
    The rule trigger withdraws other approvals when the limit trips."""
    db = await _dbcore.get_db()
    try:
        disabled = False
        async with db.atomic():
            if context["alert_id"]:
                await db.execute("SELECT id FROM monitoring_alerts WHERE id = ? FOR SHARE", (context["alert_id"],))
            rule = (context["rule_id"], context["revision"])
            cursor = await db.execute(
                """SELECT f.id FROM fix_rules f JOIN hosts h ON h.group_id = f.inventory_group_id
                   WHERE f.id = ? AND f.revision = ? AND f.enabled = 1 AND h.id = ?
                   AND h.ip_address = ? AND h.device_type = ? AND h.serial_number = ?
                   FOR UPDATE OF f FOR SHARE OF h""",
                (*rule, context["host_id"], context["plan"]["ip_address"], context["plan"]["device_type"],
                 context["plan"]["serial_number"]),
            )
            if not await cursor.fetchone():
                result, sample = "unread", None
            cursor = await db.execute(
                """SELECT p.*, p.check_read_at >= p.check_due - INTERVAL '100 seconds' AS fresh,
                          EXISTS (SELECT 1 FROM monitoring_alerts a
                                  WHERE a.id = p.alert_id AND a.host_id = p.host_id
                                    AND p.generation BETWEEN a.fix_occurrence_start AND a.fix_generation
                                    AND NOT EXISTS (SELECT 1 FROM monitoring_alerts newer
                                        WHERE newer.dedup_key = a.dedup_key AND newer.id > a.id))
                              AS same_occurrence
                   FROM fix_proposals p JOIN jobs j ON j.id = p.job_id AND j.fix_proposal_id = p.id
                   WHERE p.id = ? AND p.state = 'verifying' AND p.check_attempts = ?
                     AND p.check_result IS NULL AND j.finished_at::timestamptz > clock_timestamp() - INTERVAL '5 minutes'
                   FOR UPDATE OF p""", (context["id"], attempt),
            )
            p = row_to_dict(await cursor.fetchone())
            if p:
                state = _outcome(p, result)
                if state != "verified" and attempt < 3:
                    await db.execute(
                        "UPDATE fix_proposals SET check_result = ?, check_counter = ? WHERE id = ?",
                        (result, sample, p["id"]),
                    )
                else:
                    if state == "still_failing":
                        # Retention can remove successes before older unresolved
                        # failures. Count final outcomes while holding the rule lock.
                        cursor = await db.execute(
                            """INSERT INTO fix_failure_streaks (rule_id, revision, failures) VALUES (?, ?, 1)
                               ON CONFLICT (rule_id) DO UPDATE SET revision = excluded.revision,
                                   failures = CASE WHEN fix_failure_streaks.revision = excluded.revision
                                       THEN fix_failure_streaks.failures + 1 ELSE 1 END
                               RETURNING failures""", rule,
                        )
                        if (await cursor.fetchone())["failures"] >= 3:
                            cursor = await db.execute(
                                """UPDATE fix_rules SET enabled = 0, revision = revision + 1, updated_at = NOW()
                                   WHERE id = ? AND revision = ? AND enabled = 1""", rule,
                            )
                            disabled = cursor.rowcount == 1
                    await db.execute(
                        """UPDATE fix_proposals SET state = ?, reason = ?, check_result = ?, rule_disabled = ?,
                                  ended_at = clock_timestamp(), actor = 'system', check_counter = NULL WHERE id = ?""",
                        (state, "repeated_failure" if disabled else state, result, int(disabled), p["id"]),
                    )
        if disabled:
            await _dbcore.add_audit_event(
                "jobs", "fix.disabled", user="system",
                detail=f"rule={rule[0]} revision={rule[1]} proposal={context['id']} reason=repeated_failure",
            )
        else:
            await db.commit()
    finally:
        await db.close()


async def fix_results(*, alert_id: int | None, recipient: int, group_ids: list[int] | None) -> list[int]:
    """Internal candidates only. The caller enforces current proposal access."""
    db = await _dbcore.get_db(read_only=True)
    try:
        if alert_id is not None:
            cursor = await db.execute(
                """SELECT p.id FROM fix_proposals p JOIN monitoring_alerts a ON a.id = p.alert_id
                   WHERE p.alert_id = ? AND p.host_id = a.host_id AND p.started_at IS NOT NULL
                     AND p.generation BETWEEN a.fix_occurrence_start AND a.fix_generation
                   ORDER BY p.id DESC LIMIT 1""", (alert_id,),
            )
        else:
            cursor = await db.execute(
                """SELECT p.id FROM fix_proposals p JOIN hosts h ON h.id = p.host_id
                   WHERE p.state IN ('still_failing','unknown') AND p.started_at IS NOT NULL
                   AND p.ended_at > NOW() - INTERVAL '24 hours'
                   AND (?::int[] IS NULL OR h.group_id = ANY(?::int[]))
                   AND (p.decided_by_id = ? OR (p.plan_json::jsonb->>'owner_id')::int = ?)
                   ORDER BY p.ended_at DESC LIMIT 20""", (group_ids, group_ids, recipient, recipient),
            )
        return [r["id"] for r in await cursor.fetchall()]
    finally:
        await db.close()
