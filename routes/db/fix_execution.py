"""Serialize fix decisions, queue claims and write permits across servers."""

from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.fix_proposals import lock_fix_source
from routes.db.jobs import begin_fix_verification, decide_job_row, insert_job_row
from routes.db.scalars import fetch_scalar

__all__ = [
    "fix_control", "set_fix_control", "fix_context", "locked_fix", "fix_cooling_down",
    "fix_capacity_full", "approve_fix_job", "end_fix", "claim_fix_job", "heartbeat_fix",
    "reconcile_fixes", "fix_source_refusal", "release_interrupted_fix", "fix_deadline_open", "has_queued_fix",
    "interrupted_fixes",
]


async def fix_control() -> dict:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT enabled, generation FROM fix_limits WHERE id = 2")
        return row_to_dict(await cursor.fetchone()) or {"enabled": 0, "generation": None}
    finally:
        await db.close()


async def set_fix_control(enabled: bool, actor: str, correlation_id: str) -> dict:
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            await db.execute("SELECT id FROM fix_limits WHERE id = 2 FOR UPDATE")
            cursor = await db.execute(
                """UPDATE fix_limits SET enabled = ?, generation = generation + 1
                   WHERE id = 2 AND enabled <> ? RETURNING generation""",
                (int(enabled), int(enabled)),
            )
            generation = await fetch_scalar(cursor)
            if not enabled:
                await db.execute(
                    """UPDATE fix_proposals SET actor = ?, reason = 'stopped', stop_requested = 1,
                       state = CASE WHEN state = 'running' THEN state ELSE 'cancelled' END,
                       ended_at = CASE WHEN state = 'running' THEN NULL ELSE NOW() END
                       WHERE state IN ('pending','approved','running')""", (actor,),
                )
        # add_audit_event uses the held connection and commits the whole
        # transaction with its chain entry. Never call it inside atomic().
        await _dbcore.add_audit_event(
            "jobs", "fix.resume" if enabled else "fix.stop", user=actor,
            detail=f"generation={generation}", correlation_id=correlation_id,
        )
        return await fix_control()
    finally:
        await db.close()


async def fix_context(proposal_id: int) -> dict | None:
    """Internal only. Keep the original source and plan even after a decision."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT p.*, e.run_id, e.evidence_json, h.poll_interval_seconds,
                      g.poll_interval_seconds AS group_seconds, f.definition_json,
                      f.owner_id, f.credential_id, f.playbook_id, u.username AS requester,
                      p.expires_at <= clock_timestamp() AS expired,
                      p.heartbeat_at < clock_timestamp() - INTERVAL '90 seconds' AS interrupted
               FROM fix_proposals p JOIN fix_events e ON e.id = p.event_id AND e.proposal_id = p.id
                 AND e.host_id = p.host_id AND e.alert_id IS NOT DISTINCT FROM p.alert_id
                 AND e.generation IS NOT DISTINCT FROM p.generation
               LEFT JOIN hosts h ON h.id = p.host_id LEFT JOIN inventory_groups g ON g.id = h.group_id
               LEFT JOIN fix_rules f ON f.id = p.rule_id AND f.revision = p.revision AND f.enabled = 1
               LEFT JOIN users u ON u.id = (p.plan_json::jsonb->>'owner_id')::int
               WHERE p.id = ?""", (proposal_id,),
        )
        p = row_to_dict(await cursor.fetchone())
        if not p:
            return None
        p["plan"] = json.loads(p.pop("plan_json"))
        p["evidence"] = json.loads(p.pop("evidence_json"))
        p["rule"] = {
            "id": p["rule_id"], "revision": p["revision"], "definition": json.loads(p.pop("definition_json") or "{}"),
            "owner_id": p["owner_id"], "credential_id": p["credential_id"], "playbook_id": p["playbook_id"],
        }
        cursor = await db.execute(
            """SELECT e.run_id, r.started_by_id, r.started_by, r.host_id, r.alert_id
               FROM fix_events e LEFT JOIN diagnosis_runs r ON r.id = e.run_id
               WHERE e.proposal_id = ? AND e.run_id IS NOT NULL""", (proposal_id,),
        )
        p["runs"] = rows_to_list(await cursor.fetchall())
        return p
    finally:
        await db.close()


_INTERRUPTED = "state = 'running' AND heartbeat_at < clock_timestamp() - INTERVAL '90 seconds'"


async def interrupted_fixes() -> list[dict]:
    """Admin inspection uses only retained identity, even after inventory deletion."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, revision, job_id, host_id, started_at,
                      plan_json::jsonb->>'ip_address' AS ip_address,
                      plan_json::jsonb->>'serial_number' AS serial_number
               FROM fix_proposals WHERE """ + _INTERRUPTED + " ORDER BY id"  # nosec B608 - fixed condition
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


@asynccontextmanager
async def locked_fix(proposal_id: int, *, inspection: bool = False):
    """Lock source before proposal (the same order as clear and disable).
    No credential resolution or device calls inside this transaction."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            if inspection:
                # No live references are required to retire a lost runner.
                # This reduced row cannot be used to authorize a launch.
                cursor = await db.execute(
                    f"""SELECT id, revision, state, job_id, alert_id, host_id, ({_INTERRUPTED}) AS interrupted
                        FROM fix_proposals WHERE id = ? FOR UPDATE""",  # nosec B608 - fixed condition
                    (proposal_id,),
                )
                p = row_to_dict(await cursor.fetchone())
            else:
                p = await fix_context(proposal_id)
                if p:
                    await lock_fix_source(db, p, p["rule"], None)
                    await db.execute("SELECT id FROM fix_limits WHERE id = 2 FOR UPDATE")
                    await db.execute("SELECT id FROM fix_proposals WHERE id = ? FOR UPDATE", (proposal_id,))
                    p = await fix_context(proposal_id)
            if p and p["job_id"]:
                await db.execute("SELECT id FROM jobs WHERE id = ? FOR UPDATE", (p["job_id"],))
            yield db, p
        if p and p.get("audit"):
            await _dbcore.add_audit_event("jobs", **p["audit"])
        else:
            await db.commit()
    finally:
        await db.close()


async def fix_source_refusal(db, p: dict, port_age: int | None) -> str:
    control = await fix_control()
    if (
        not control["enabled"] or control["generation"] != p["plan"].get("switch_generation")
        or p["stop_requested"] or p["expired"]
    ):
        return "stopped"
    return await lock_fix_source(db, p, p["rule"], port_age)


async def fix_cooling_down(db, host_id: int) -> bool:
    cursor = await db.execute(
        """SELECT COUNT(*) >= 20 OR COUNT(*) FILTER (
               WHERE host_id = ? AND started_at > clock_timestamp() - INTERVAL '30 minutes') > 0
           FROM fix_proposals WHERE started_at > clock_timestamp() - INTERVAL '1 hour'""", (host_id,),
    )
    return bool(await fetch_scalar(cursor))


async def fix_deadline_open(proposal_id: int) -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT expires_at > clock_timestamp() FROM fix_proposals WHERE id = ?", (proposal_id,))
        return bool(await fetch_scalar(cursor))
    finally:
        await db.close()


async def fix_capacity_full(max_jobs: int) -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT (SELECT COUNT(*) FROM fix_proposals WHERE state = 'running') >= 4
                   OR (SELECT COUNT(*) FROM jobs WHERE status = 'running') >= ?""", (max_jobs,),
        )
        return bool(await fetch_scalar(cursor))
    finally:
        await db.close()


async def has_queued_fix() -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT EXISTS (SELECT 1 FROM jobs WHERE fix_proposal_id IS NOT NULL AND status = 'queued')")
        return bool(await fetch_scalar(cursor))
    finally:
        await db.close()


async def approve_fix_job(db, p: dict, user_id: int, actor: str, warning: str, comment: str) -> int:
    plan = p["plan"]
    job_id = await insert_job_row(
        db, playbook_id=plan["playbook_id"], inventory_group_id=p["evidence"]["group_id"],
        credential_id=plan["credential_id"], template_id=None, dry_run=False, launched_by=p["requester"],
        host_ids=[p["host_id"]], parameters=plan["inputs"], priority=plan["priority"],
        saved_job_id=plan["saved_job_id"], approval_required=True, fix_proposal_id=p["id"],
    )
    if not await decide_job_row(db, job_id, approve=True, decided_by=actor, comment=comment, fix_id=p["id"]):
        raise RuntimeError("Lost fix approval")
    cursor = await db.execute(
        """UPDATE fix_proposals SET state = 'approved', actor = ?, decided_by_id = ?, decided_by = ?,
                  decided_at = clock_timestamp(), warning_ack = ?, job_id = ?
           WHERE id = ? AND state = 'pending' AND expires_at > clock_timestamp()""",
        (actor, user_id, actor, warning, job_id, p["id"]),
    )
    if cursor.rowcount != 1:
        raise TimeoutError("Fix expired")
    return job_id


async def end_fix(db, p: dict, state: str, reason: str, actor: str = "system", user_id: int | None = None) -> None:
    if p["state"] == "running":
        await db.execute(
            "UPDATE fix_proposals SET stop_requested = 1, actor = ?, reason = ? WHERE id = ?",
            (actor, reason, p["id"]),
        )
    elif p["state"] in ("pending", "approved"):
        await db.execute(
            """UPDATE fix_proposals SET state = ?, reason = ?, actor = ?, ended_at = clock_timestamp(),
                      decided_by_id = COALESCE(decided_by_id, ?), decided_by = COALESCE(decided_by, ?),
                      decided_at = COALESCE(decided_at, clock_timestamp()) WHERE id = ?""",
            (state, reason, actor, user_id, actor, p["id"]),
        )


async def claim_fix_job(db, p: dict) -> str | None:
    token = secrets.token_hex(24)
    cursor = await db.execute(
        """UPDATE fix_proposals SET state = 'running', started_at = clock_timestamp(), actor = 'system',
                  heartbeat_at = clock_timestamp(), runner_token = ?
           WHERE id = ? AND state = 'approved' AND stop_requested = 0 AND expires_at > clock_timestamp()""",
        (token, p["id"]),
    )
    if cursor.rowcount != 1:
        return None
    cursor = await db.execute(
        """UPDATE jobs SET status = 'running', started_at = clock_timestamp()::text
           WHERE id = ? AND fix_proposal_id = ? AND status = 'queued' AND approval_status = 'approved'""",
        (p["job_id"], p["id"]),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("Lost fix job claim")
    return token


async def heartbeat_fix(proposal_id: int, token: str) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE fix_proposals SET heartbeat_at = clock_timestamp()
               WHERE id = ? AND runner_token = ? AND state = 'running'
               AND heartbeat_at >= clock_timestamp() - INTERVAL '90 seconds'""", (proposal_id, token),
        )
        await db.commit()
        return cursor.rowcount == 1
    finally:
        await db.close()


async def release_interrupted_fix(db, p: dict, actor: str) -> None:
    await db.execute(
        """UPDATE jobs SET status = 'failed', finished_at = NOW()::text, end_reason = 'interrupted'
           WHERE id = ? AND fix_proposal_id = ? AND status = 'running'""", (p["job_id"], p["id"]),
    )
    await db.execute(
        """UPDATE fix_proposals SET state = 'unknown', reason = 'inspected', actor = ?, ended_at = NOW(),
                   stop_requested = 1, runner_token = NULL WHERE id = ?""", (actor, p["id"]),
    )


async def reconcile_fixes() -> None:
    """No replay on restart. A lost heartbeat holds both slots until inspected."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """UPDATE fix_proposals SET state = 'expired', reason = 'deadline', actor = 'system', ended_at = NOW()
               WHERE state = 'approved' AND expires_at <= clock_timestamp()"""
        )
        await begin_fix_verification(db)
        await db.execute(
            """UPDATE fix_proposals p SET state = CASE WHEN p.state = 'approved' THEN 'stale' ELSE 'unknown' END,
                     reason = CASE WHEN p.stop_requested = 1 THEN 'inspect_device' ELSE j.status END, actor = 'system',
                     ended_at = NOW()
               FROM jobs j WHERE p.state IN ('approved','running') AND p.job_id = j.id AND j.fix_proposal_id = p.id
               AND j.status IN ('cancelled','failed','partial','success')
               AND (p.state = 'approved' OR p.stop_requested = 1 OR p.started_at IS NULL
                    OR j.end_reason <> '' OR j.status = 'cancelled')"""
        )
        await db.execute(
            """UPDATE fix_proposals SET stop_requested = 1, reason = 'runner_missing', actor = 'system'
               WHERE state = 'running' AND stop_requested = 0 AND heartbeat_at < clock_timestamp() - INTERVAL '90 seconds'"""
        )
        # Never infer recovery from job success or leave its slot occupied
        # indefinitely when no fresh verification evidence arrives.
        await db.execute(
            """UPDATE fix_proposals p SET state = 'unknown', reason = 'verification_missing',
                   actor = 'system', ended_at = NOW()
               WHERE p.state = 'verifying' AND NOT EXISTS (
                   SELECT 1 FROM jobs j WHERE j.id = p.job_id AND j.fix_proposal_id = p.id
                   AND j.status IN ('success','partial','failed') AND j.end_reason = ''
                   AND j.finished_at::timestamptz > clock_timestamp() - INTERVAL '5 minutes'
               )"""
        )
        await db.commit()
    finally:
        await db.close()
