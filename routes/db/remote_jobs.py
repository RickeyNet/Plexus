"""Single-release job ledger. Only centrally masked output reaches job history."""

import json
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.db.change_events import emit_object_change, fetch_object_snapshot, wants_object_type
from routes.db.jobs import announce_job_created, insert_job_row
from routes.runner import host_concurrency_limit

__all__ = [
    "set_job_policy", "set_job_pin", "job_pins", "create_remote_job", "take_job_dispatcher",
    "admit_remote_job", "remote_job_offer", "remote_job_attempt", "remote_job_transition",
    "settle_remote_job", "remote_job_results", "uncertain_attempts", "job_input_versions", "remote_job_environment",
    "JOB_ENVIRONMENT_REFUSALS",
]

_OPEN = ("checking", "waiting", "offered", "issued")
JOB_ENVIRONMENT_REFUSALS = {
    "environment_missing": "Not started. No image is installed and approved at this site for the selected Ansible environment.",
    "environment_mismatch": "Not started. The site's Ansible environment failed the version or dependency check.",
    "runner_unavailable": "Not started. The site's isolated Ansible runner is unavailable. Check its service and capacity.",
    "relay_unavailable": "Not started. The site runner cannot restrict SSH to the assigned device.",
}
_MESSAGES = {
    **JOB_ENVIRONMENT_REFUSALS,
    "issued": "Released once to the assigned worker.",
    "success": "Succeeded.",
    "failed": "Device task failed.",
    "not_started": "Not started. Check the poller, permissions and device assignment.",
    "unknown": "Outcome unknown — check the device before retrying.",
    "cancelled": "Cancelled. Changes already made were not reversed.",
    "connecting": "Opening a verified SSH session.",
    "connected": "SSH connected.",
    "configuring": "Applying configuration.",
    "saving": "Saving configuration.",
    "waiting": "Waiting for the device.",
    "ansible_task": "Running an isolated Ansible task.",
    "ansible_ok": "Ansible task completed.",
    "runner_refused": "Not started. The site runner refused the isolated Ansible run. Check its image and capacity.",
    "gap": "Output incomplete. Some job output was lost.",
}


@asynccontextmanager
async def _transaction():
    conn = await _dbcore.get_db()
    try:
        async with conn.atomic():
            yield conn
        await conn.commit()
    finally:
        await conn.close()


async def _one(conn, sql, params=()):
    row = await (await conn.execute(sql, params)).fetchone()
    return dict(row) if row else None


async def _now(conn) -> int:
    row = await _one(conn, "SELECT FLOOR(EXTRACT(EPOCH FROM clock_timestamp())) AS seconds")
    return int(row["seconds"])


async def set_job_policy(poller_id: int, generation: int, peer: str, groups: list[int], grants: list[int]) -> bool:
    async with _transaction() as conn:
        updated = await conn.execute(
            """UPDATE remote_pollers SET job_peer=?, job_groups=?, job_secrets=?, job_generation=job_generation+1,
               job_seen=NULL, job_contract='' WHERE id=? AND job_generation=? AND (enabled=1 OR ?='')""",
            (peer, json.dumps(groups), json.dumps(grants), poller_id, generation, peer),
        )
        return updated.rowcount == 1


async def set_job_pin(host_id: int, address: str, port: int, fingerprint: str) -> None:
    async with _transaction() as conn:
        await conn.execute(
            """INSERT INTO job_ssh_pins(host_id,address,port,fingerprint) VALUES(?,?,?,?)
               ON CONFLICT(host_id) DO UPDATE SET address=excluded.address,port=excluded.port,
               fingerprint=excluded.fingerprint""", (host_id, address, port, fingerprint),
        )


async def job_pins(host_ids: list[int]) -> dict[int, dict]:
    conn = await _dbcore.get_db(read_only=True)
    try:
        cursor = await conn.execute(
            "SELECT * FROM job_ssh_pins WHERE host_id = ANY(CAST(? AS INTEGER[]))", (host_ids,)
        )
        return {row["host_id"]: dict(row) for row in await cursor.fetchall()}
    finally:
        await conn.close()


async def uncertain_attempts(host_ids: list[int], exclude: int = 0) -> dict[int, int]:
    """A replacement job must acknowledge the last unresolved change to each device."""
    conn = await _dbcore.get_db(read_only=True)
    try:
        cursor = await conn.execute("""SELECT DISTINCT ON (k.host_id) k.host_id,a.job_id,a.state
            FROM job_ssh_pins k JOIN job_attempts a ON a.device_key=k.fingerprint OR a.host_id=k.host_id
            WHERE k.host_id=ANY(CAST(? AS INTEGER[])) AND a.issued_at IS NOT NULL AND a.job_id<>?
            ORDER BY k.host_id,a.issued_at DESC,a.job_id DESC""", (host_ids, exclude))
        return {r["host_id"]: r["job_id"] for r in await cursor.fetchall() if r["state"] == "unknown"}
    finally:
        await conn.close()


async def remote_job_environment(env_id: int) -> dict | None:
    """Read only the immutable requirements, never a different host's image ID."""
    conn = await _dbcore.get_db(read_only=True)
    try:
        row = await _one(conn, """SELECT e.id,e.name,e.version,v.pins FROM ansible_environments e
            JOIN ansible_environment_versions v ON v.environment_id=e.id AND v.version=e.version
            WHERE e.id=?""", (env_id,))
        if row:
            row["pins"] = json.loads(row["pins"])
        return row
    finally:
        await conn.close()


async def create_remote_job(plan: dict, nonce: str, *, saved_job_id: int | None = None) -> int | None:
    """Consume one confirmation and freeze the deduplicated host list in the same commit."""
    async with _transaction() as conn:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (nonce,))
        if await _one(conn, "SELECT id FROM jobs WHERE remote_nonce=?", (nonce,)):
            return None
        job_id = await insert_job_row(conn, **plan["job"], remote_nonce=nonce, saved_job_id=saved_job_id,
                                      remote_plan=None if plan.get("central_only") else plan)
    await announce_job_created(job_id)
    return job_id


async def insert_attempts(conn, job_id: int, plan: dict) -> None:
    """In the parent insert transaction, including when a workflow owns it."""
    if env := plan.get("environment"):
        await conn.execute("UPDATE jobs SET ansible_environment_name=?,ansible_environment_version=? WHERE id=?",
                           (env["name"], env["version"], job_id))
    await conn.executemany(
        "INSERT INTO job_attempts(attempt,job_id,host_id,poller_id,generation,device_key) VALUES(?,?,?,?,?,?)",
        [(secrets.token_hex(24), job_id, h["id"], h["poller"], h["generation"], h["fingerprint"])
         for h in plan["targets"]],
    )


async def _dispatcher(conn, epoch: int) -> bool:
    return bool(await _one(conn, "SELECT id FROM job_dispatcher WHERE id=1 AND epoch=? FOR SHARE", (epoch,)))


async def take_job_dispatcher() -> int:
    """A takeover fences the old dispatcher and resolves its running parents before admitting more."""
    async with _transaction() as conn:
        row = await _one(conn, """INSERT INTO job_dispatcher(id,epoch) VALUES(1,1)
            ON CONFLICT(id) DO UPDATE SET epoch=job_dispatcher.epoch+1 RETURNING epoch""")
        cursor = await conn.execute(
            "SELECT * FROM jobs WHERE remote_plan IS NOT NULL AND status='running' ORDER BY id FOR UPDATE"
        )
        for parent in await cursor.fetchall():
            await _settle(conn, dict(parent), fence=True)
        return int(row["epoch"])


async def admit_remote_job(job_id: int, epoch: int) -> bool:
    async with _transaction() as conn:
        if not await _one(conn, "SELECT id FROM job_dispatcher WHERE id=1 AND epoch=? FOR UPDATE", (epoch,)):
            return False
        conflict = await _one(conn, """SELECT old.host_id FROM job_attempts next_attempt
            JOIN job_attempts old ON (old.host_id=next_attempt.host_id OR old.device_key=next_attempt.device_key)
                AND old.job_id<>next_attempt.job_id
            JOIN jobs j ON j.id=old.job_id WHERE next_attempt.job_id=?
            AND (j.status='running' OR (old.state='unknown' AND old.deadline>?)) LIMIT 1""",
            (job_id, await _now(conn)))
        if conflict:
            raise ValueError("Previous device lease still active")
        changed = await conn.execute(
            """UPDATE jobs SET status='running',started_at=? WHERE id=? AND remote_plan IS NOT NULL
               AND status='queued' AND approval_status IN ('approved','not_required')""",
            (datetime.now(UTC).isoformat(), job_id),
        )
        if changed.rowcount != 1:
            return False
        # Probe each destination, including central, before reserving any
        # execution slot. Even a concurrency limit of one must allow every
        # site to report readiness without a login leaving central.
        await conn.execute("""UPDATE job_attempts SET epoch=?,deadline=?,
            state=CASE WHEN EXISTS (SELECT 1 FROM jobs WHERE id=? AND ansible_environment_id IS NOT NULL)
                       THEN 'checking' ELSE 'waiting' END
            WHERE job_id=? AND state='waiting'""", (epoch, await _now(conn) + 900, job_id, job_id))
        return True


async def _peer(conn, peer: dict) -> bool:
    if not peer["id"]:
        return True  # Only the local supervisor can supply id zero.
    return bool(await _one(conn, """SELECT id FROM remote_pollers WHERE id=? AND enabled=1
        AND job_generation=? AND job_peer=? AND job_peer<>'' AND token_hash=? FOR SHARE""",
        (peer["id"], peer["job_generation"], peer["job_peer"], peer["token_hash"])))


async def remote_job_offer(peer: dict, epoch: int, contract: str, free: bool, *, local_job: int = 0) -> str | None:
    """A check-in is independent of monitoring. One outstanding slot per site; no host details."""
    pid = peer["id"]
    async with _transaction() as conn:
        if not await _one(conn, "SELECT id FROM job_dispatcher WHERE id=1 AND epoch=? FOR UPDATE", (epoch,)):
            raise LookupError
        if not await _peer(conn, peer):
            raise LookupError
        if pid:
            await conn.execute("UPDATE remote_pollers SET job_seen=NOW(),job_contract=? WHERE id=?", (contract, pid))
        if not free or not contract:
            return None
        now = await _now(conn)
        row = await _one(conn, """SELECT a.* FROM job_attempts a JOIN jobs j ON j.id=a.job_id
            WHERE a.poller_id=? AND a.generation=? AND a.epoch=? AND j.status='running' AND j.cancelled_at IS NULL
            AND (?=0 OR j.id=?) AND a.state IN ('checking','waiting','offered','issued')
            AND (a.state<>'waiting' OR NOT EXISTS (
                SELECT 1 FROM job_attempts pending WHERE pending.job_id=a.job_id AND pending.state='checking'))
            ORDER BY a.issued_at IS NULL, a.state<>'offered', a.job_id,a.host_id LIMIT 1 FOR UPDATE OF a""",
            (pid, peer["job_generation"], epoch, local_job, local_job))
        if not row or row["state"] == "issued" or now >= row["deadline"]:
            return None
        if row["state"] == "waiting":
            capacity = await _one(conn, """SELECT COUNT(*) AS total,
                COUNT(*) FILTER (WHERE job_id=?) AS parent_count FROM job_attempts
                WHERE epoch=? AND state IN ('issued','offered')""", (row["job_id"], epoch))
            if capacity["parent_count"] >= host_concurrency_limit() or capacity["total"] >= 32:
                return None
            await conn.execute("UPDATE job_attempts SET state='offered',deadline=? WHERE attempt=?",
                               (min(now + 30, row["deadline"]), row["attempt"]))
        return str(row["attempt"])


async def remote_job_attempt(peer: dict, attempt: str, epoch: int) -> dict | None:
    conn = await _dbcore.get_db()
    try:
        row = await _one(conn, """SELECT a.*, CASE WHEN j.ansible_environment_id IS NOT NULL
            AND a.issued_at IS NULL THEN CAST(j.remote_plan AS JSONB)->>'environment' END AS environment
            FROM job_attempts a JOIN jobs j ON j.id=a.job_id WHERE a.attempt=? AND a.poller_id=? AND a.generation=?
            AND a.epoch=?""", (attempt, peer["id"], peer["job_generation"], epoch))
        if row and row["environment"]:
            row["environment"] = json.loads(row["environment"])
        return row
    finally:
        await conn.close()


async def _record(conn, row: dict, state: str, receipt: str | None = None) -> None:
    """Only a typed terminal receipt can settle a device, never a log line."""
    await conn.execute("UPDATE job_attempts SET state=?,receipt=? WHERE attempt=?", (state, receipt, row["attempt"]))
    await _event(conn, row, receipt if state == "not_started" and receipt else state)
    row["state"] = state


async def _event(conn, row: dict, state: str) -> None:
    error = state in ("unknown", "failed", "not_started", "runner_refused") or state in JOB_ENVIRONMENT_REFUSALS
    level = "error" if error else "warning" if state == "gap" else "info"
    await conn.execute("INSERT INTO job_events(job_id,level,host,message) VALUES(?,?,?,?)",
                       (row["job_id"], level, f"Device #{row['host_id']}", _MESSAGES[state]))


async def job_input_versions(plan: dict, target: dict) -> list[tuple]:
    """Compare row revisions across slow external resolution without retaining secret data."""
    conn = await _dbcore.get_db(read_only=True)
    try:
        cursor = await conn.execute("""SELECT 'login' AS kind,id,xmin::text FROM credentials WHERE id=?
            UNION ALL SELECT 'secret',id,xmin::text FROM secret_variables WHERE id=ANY(CAST(? AS INTEGER[]))
            UNION ALL SELECT 'task',id,xmin::text FROM playbooks WHERE id=? ORDER BY 1,2""",
            (plan["job"]["credential_id"], target["secrets"], plan["job"]["playbook_id"]))
        return [tuple(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()


async def _lock_plan(conn, plan: dict) -> None:
    # Prevent new grants, scope rules, overrides or template variants from
    # changing a negative lookup. Only lock the selected hosts and sites.
    await conn.execute("""LOCK TABLE users, auth_settings, access_groups, access_group_features,
        user_group_memberships, access_group_inventory_scopes, access_group_scope_rules,
        inventory_groups, host_poller_assignments, group_poller_assignments, job_ssh_pins,
        templates, playbooks, credentials, secret_variables IN SHARE MODE""")
    await conn.execute("SELECT id FROM hosts WHERE id=ANY(CAST(? AS INTEGER[])) ORDER BY id FOR SHARE",
                       (plan["job"]["host_ids"],))
    if env := plan.get("environment"):
        await conn.execute("SELECT id FROM ansible_environments WHERE id=? FOR SHARE", (env["id"],))
    await conn.execute("SELECT id FROM remote_pollers WHERE id=ANY(CAST(? AS INTEGER[])) ORDER BY id FOR SHARE",
                       (sorted({h["poller"] for h in plan["targets"] if h["poller"]}),))


async def _release_audit(conn, job, row, target) -> None:
    # Deliberately separate from forwarded application events. Accessible
    # only to the central database operator, even after job retention.
    await conn.execute("""INSERT INTO job_release_audit
        (job_id,host_id,poller_id,generation,launcher,approver,credential_id,secret_ids,released_at)
        VALUES(?,?,?,?,?,?,?,?,clock_timestamp())""",
        (job["id"], row["host_id"], row["poller_id"], row["generation"], job["launched_by"],
         job.get("approved_by"), job["credential_id"], json.dumps(target["secrets"])))


async def _output(conn, row, mask, frame) -> None:
    for released in mask(frame):
        if isinstance(released, str):
            await _event(conn, row, released)
        else:
            level, text = released
            await conn.execute("INSERT INTO job_events(job_id,level,host,message) VALUES(?,?,?,?)",
                               (row["job_id"], level, f"Device #{row['host_id']}", text))


async def _progress(conn, row, sequence, codes, mask) -> int:
    """Ack the contiguous prefix. Only an explicit gap can skip missing numbers."""
    last = row["last_sequence"]
    for number, code in enumerate(codes, sequence):
        if number <= last:
            continue
        if number != last + 1 and code != "gap":
            break
        if mask:
            await _output(conn, row, mask, code)
        elif isinstance(code, dict):
            raise LookupError
        if not mask or code == "gap":
            await _event(conn, row, code)
        last = number
    if last != row["last_sequence"]:
        await conn.execute("UPDATE job_attempts SET last_sequence=? WHERE attempt=?", (last, row["attempt"]))
    return last


async def remote_job_transition(peer: dict, attempt: str, epoch: int, job_id: int, action: str, *,
                                validate=None, versions=None, sequence: int = 0, codes=(), mask=None,
                                environment_digest: str = "") -> int | None:
    """Commit issue *before* returning. A lost response never makes a second claim possible."""
    async with _transaction() as conn:
        if not await _dispatcher(conn, epoch) or not await _peer(conn, peer):
            return None
        job = await _one(conn, "SELECT * FROM jobs WHERE id=? FOR UPDATE", (job_id,))
        row = await _one(conn, """SELECT * FROM job_attempts WHERE attempt=? AND job_id=? AND poller_id=?
            AND generation=? AND epoch=? FOR UPDATE""", (attempt, job_id, peer["id"], peer["job_generation"], epoch))
        if not row or not job:
            return None
        if row["receipt"] == action and row["last_sequence"] == sequence:
            return 0
        now = await _now(conn)
        if job["status"] != "running" or now >= row["deadline"]:
            return None
        if action == "environment_ready":
            if (row["state"] != "checking" or job["cancelled_at"] or not environment_digest
                    or json.loads(job["remote_plan"])["environment"]["digest"] != environment_digest):
                return None
            await conn.execute("""UPDATE job_attempts SET state='waiting' WHERE job_id=? AND epoch=?
                AND poller_id=? AND generation=? AND state='checking'""",
                (job_id, epoch, peer["id"], peer["job_generation"]))
            return 0
        if action in JOB_ENVIRONMENT_REFUSALS:
            if row["state"] not in ("checking", "offered") or job["cancelled_at"] or job["ansible_environment_id"] is None:
                return None
            await _record(conn, row, "not_started", action)
            if not await _one(conn, "SELECT 1 FROM job_attempts WHERE job_id=? AND issued_at IS NOT NULL LIMIT 1",
                              (job_id,)):
                await _settle(conn, job, fence=True, finalize=False)
            return 0
        if action == "claim":
            if (row["state"] != "offered" or job["cancelled_at"] or not validate
                    or job["approval_status"] not in ("approved", "not_required")):
                return None
            plan = json.loads(job["remote_plan"])
            if plan.get("environment") and (environment_digest != plan["environment"]["digest"] or await _one(
                    conn, "SELECT 1 FROM job_attempts WHERE job_id=? AND state='checking' LIMIT 1", (job_id,))):
                return None
            target = next(h for h in plan["targets"] if h["id"] == row["host_id"])
            await _lock_plan(conn, plan)
            if (target["poller"] != peer["id"] or target["fingerprint"] != row["device_key"]
                    or versions != await job_input_versions(plan, target) or not await validate(job)):
                await _settle(conn, job, fence=True, finalize=False)
                return None
            if not await _one(conn, "SELECT 1 FROM job_attempts WHERE job_id=? AND issued_at IS NOT NULL LIMIT 1",
                              (job_id,)) and await _settle(conn, job, finalize=False) != "running":
                return None
            now = await _now(conn)
            if now >= row["deadline"]:
                return None
            await conn.execute("UPDATE job_attempts SET issued_at=?,deadline=? WHERE attempt=?", (now, now + 30, attempt))
            await _release_audit(conn, job, row, target)
            await _record(conn, row, "issued")
            return 30
        if row["state"] != "issued":
            return None
        if action == "progress":
            ack = await _progress(conn, row, sequence, codes, mask)
            # Stop immediately, but still acknowledge buffered pre-stop lines.
            return -(ack + 1) if job["cancelled_at"] else ack
        if action in ("success", "failed", "unknown", "cancelled", "runner_refused"):
            if sequence < row["last_sequence"]:
                return None
            if sequence > row["last_sequence"] and bool(job["cancelled_at"]) == (action == "cancelled"):
                await _progress(conn, row, sequence, ("gap",), mask)
        if job["cancelled_at"]:
            if action == "cancelled":
                if mask:
                    await _output(conn, row, mask, action)
                await _record(conn, row, action, action)
                return 0
            if mask and action in ("success", "failed", "unknown", "runner_refused"):
                # Cancellation won the parent lock. A worker reconnecting
                # with a final result must still acknowledge the stop.
                return -1
            return None
        if action == "renew":
            until = min(now + 30, row["issued_at"] + 900)
            await conn.execute("UPDATE job_attempts SET deadline=? WHERE attempt=?", (until, attempt))
            return until - now
        if action == "runner_refused" and job["ansible_environment_id"] is not None:
            await _record(conn, row, "not_started", action)
            return 0
        if action in ("success", "failed", "unknown"):
            if mask:
                await _output(conn, row, mask, action)
            await _record(conn, row, action, action)
            return 0
        return None


async def _settle(conn, job: dict, *, fence: bool = False, finalize: bool = True) -> str:
    cursor = await conn.execute("""SELECT a.*, p.job_generation AS current_generation,
        (p.enabled=1 AND p.job_peer<>'' AND p.job_contract=? AND
         p.job_seen > clock_timestamp() - INTERVAL '15 seconds') AS fresh FROM job_attempts a
        LEFT JOIN remote_pollers p ON p.id=a.poller_id WHERE job_id=? ORDER BY host_id FOR UPDATE OF a""",
        (json.loads(job["remote_plan"])["contract"], job["id"]))
    rows = [dict(row) for row in await cursor.fetchall()]
    now = await _now(conn)
    cancelled = bool(job["cancelled_at"])
    if not cancelled and not any(r["issued_at"] for r in rows):
        fence |= any((r["poller_id"] and (not r["fresh"] or r["generation"] != r["current_generation"]))
                     or (r["deadline"] is not None and r["deadline"] <= now) for r in rows)
    for row in rows:
        if row["state"] not in _OPEN:
            continue
        revoked = row["poller_id"] and row["generation"] != row["current_generation"]
        stale = row["poller_id"] and row["state"] == "waiting" and not row["fresh"]
        if fence or revoked or stale or (row["deadline"] is not None and row["deadline"] <= now):
            await _record(conn, row, "unknown" if row["state"] == "issued" else "not_started")
        elif cancelled and row["state"] != "issued":
            await _record(conn, row, "cancelled")
    counts = Counter(r["state"] for r in rows)
    if any(counts[k] for k in _OPEN):
        return "cancelling" if cancelled else "running"
    ok = counts["success"]
    reason = "interrupted" if counts["unknown"] else ""
    if cancelled:
        status = "cancelled"
    elif counts["not_started"] == len(rows) or not any(r["issued_at"] for r in rows):
        status, reason = "failed", "not_started"
    elif reason or not ok:
        status = "failed"
    else:
        status = "success" if ok == len(rows) else "partial"
    if not finalize:
        # A claim can withdraw all attempts. Leave the parent to its
        # watcher, which also emits the completion notification once.
        return status
    outputs = {"values": {}, "devices_ok": [r["host_id"] for r in rows if r["state"] == "success"],
               "devices_failed": [r["host_id"] for r in rows if r["state"] == "failed"]}
    await conn.execute("""UPDATE jobs SET status=?,end_reason=?,finished_at=?,hosts_ok=?,hosts_failed=?,
        hosts_skipped=?,outputs_json=? WHERE id=?""", (status, reason, datetime.now(UTC).isoformat(), ok,
        counts["failed"] + counts["unknown"], counts["not_started"] + counts["cancelled"], json.dumps(outputs), job["id"]))
    return status


async def settle_remote_job(job_id: int, epoch: int, *, cancel: str = "", fence: bool = False) -> str | None:
    async with _transaction() as conn:
        if not await _dispatcher(conn, epoch):
            return None
        job = await _one(conn, "SELECT * FROM jobs WHERE id=? AND remote_plan IS NOT NULL FOR UPDATE", (job_id,))
        if not job or job["status"] not in ("queued", "pending_approval", "running"):
            return job["status"] if job else None
        if cancel and not job["cancelled_at"]:
            if await _one(conn, """SELECT attempt FROM job_attempts WHERE job_id=?
                    AND state IN ('checking','waiting','offered','issued') LIMIT 1""", (job_id,)):
                job["cancelled_at"] = datetime.now(UTC).isoformat()
                await conn.execute("UPDATE jobs SET cancelled_at=?,cancelled_by=? WHERE id=?",
                                   (job["cancelled_at"], cancel, job_id))
                await conn.execute("INSERT INTO job_events(job_id,message) VALUES(?,?)", (job_id, "Cancelling."))
        status = await _settle(conn, job, fence=fence)
    if status not in ("running", "cancelling") and wants_object_type("job"):
        after = await fetch_object_snapshot("job", job_id)
        if after:
            await emit_object_change("job", "update", job_id, before={**after, "status": job["status"]}, after=after)
    return status


async def remote_job_results(job_id: int) -> list[dict]:
    conn = await _dbcore.get_db(read_only=True)
    try:
        cursor = await conn.execute(
            "SELECT host_id,poller_id,state,issued_at FROM job_attempts WHERE job_id=? ORDER BY host_id", (job_id,))
        return _dbcore.rows_to_list(await cursor.fetchall())
    finally:
        await conn.close()
