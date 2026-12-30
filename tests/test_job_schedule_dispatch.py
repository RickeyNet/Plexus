"""The pass that starts the saved job of a due schedule
(``netcontrol.job_schedule_dispatch``): one job per start with two servers
on one database and across a restart, a missed start, an overlap, a run
that cannot start (disabled creator, lost right, deleted credential,
blocking maintenance window) kept in the history with its reason, and a job
that waits for approval.

The database clock is set to a fixed instant and each pass is called
directly; the app's own loop is replaced by one that does nothing, so no
pass runs behind a test's back. Nothing is sent to a device: the job queue
is not kicked, and a job is moved through its statuses in the database.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
import routes.database as db
from netcontrol import job_schedule_dispatch as dispatch
from routes.crypto import encrypt
from routes.database import rows_to_list
from routes.runner import BasePlaybook, LogEvent, register_playbook

from mcp_helpers import admin_client, user_client

API = "/api/job-schedules"
SAVED = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write"]
HOURLY = {"kind": "hourly", "minute": 0}


@register_playbook
class _DispatchEcho(BasePlaybook):
    filename = "job_schedule_dispatch_echo_test.py"
    display_name = "Job schedule dispatch echo (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


def _run(coro):
    return asyncio.run(coro)


def _clock(monkeypatch, text: str) -> None:
    """Set the database clock the schedules count from."""
    instant = datetime.fromisoformat(text).replace(tzinfo=UTC)

    async def _fixed():
        return instant

    monkeypatch.setattr(db, "database_utc_now", _fixed)


def _utc(text: str) -> str:
    return datetime.fromisoformat(text).replace(tzinfo=UTC).isoformat()


async def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await conn.close()


async def _write(sql: str, params: tuple = ()) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


def _jobs() -> list[dict]:
    return _run(_rows("SELECT * FROM jobs ORDER BY id"))


def _runs(schedule_id: int) -> list[dict]:
    """The stored history of a schedule, oldest start first."""
    return _run(_rows("SELECT * FROM job_schedule_runs WHERE schedule_id = ? ORDER BY due_utc", (schedule_id,)))


def _stored(schedule_id: int) -> dict:
    return _run(db.get_job_schedule(schedule_id))


def _pass() -> list[dict]:
    return _run(dispatch.dispatch_pass())


@pytest.fixture
def env(monkeypatch, request):
    import netcontrol.app as app_module
    import netcontrol.routes.state as state
    from netcontrol.routes import jobs as jobs_module

    async def _idle_loop():
        await asyncio.Event().wait()

    async def _no_queue():
        return None

    # The passes are the test's to call, and no job is run.
    monkeypatch.setattr(app_module, "job_schedule_loop", _idle_loop)
    monkeypatch.setattr(jobs_module, "_process_job_queue", _no_queue)
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)
    ctx: dict = {"admin": admin, "owner": user_client(admin, "jd-owner", features=WRITE)}

    async def _seed():
        out = {}
        out["group"] = await db.create_group("jd-core")
        await db.add_host(out["group"], "jd-sw1", "192.0.2.61", address_confirmed=True)
        user = await db.get_user_by_username("jd-owner")
        out["owner_id"] = int(user["id"])
        out["owner_cred"] = await db.create_credential("jd-owner-cred", "dev", encrypt("pw"), owner_id=int(user["id"]))
        out["echo"] = await db.create_playbook("jd-echo", _DispatchEcho.filename)
        out["gated"] = await db.create_playbook("jd-gated", _DispatchEcho.filename, approval_required=True)
        return out

    ctx.update(_run(_seed()))
    return ctx


def _schedule(env, monkeypatch, *, created_at: str = "2027-03-01T08:50:00", playbook: str = "echo", **saved) -> int:
    """An hourly schedule in UTC, made by the owner at ``created_at``: its
    first start is the next full hour."""
    _clock(monkeypatch, created_at)
    body = {"name": "Hourly check", "playbook_id": env[playbook], "inventory_group_id": env["group"]}
    body.update(saved)
    r = env["owner"].post(SAVED, json=body)
    assert r.status_code == 201, r.text
    r = env["owner"].post(
        API,
        json={
            "name": "Every hour",
            "saved_job_id": int(r.json()["id"]),
            "saved_job_version": 1,
            "credential_id": env["owner_cred"],
            "time_zone": "UTC",
            "rule": HOURLY,
            "confirm_commit": bool(saved.get("commit")),
        },
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


# ── One job per start ────────────────────────────────────────────────────────


def test_a_due_schedule_starts_its_saved_job_once_as_its_creator(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    assert _stored(schedule_id)["next_due_utc"] == _utc("2027-03-01T09:00:00")

    _clock(monkeypatch, "2027-03-01T08:59:59")
    assert _pass() == [] and _jobs() == []

    _clock(monkeypatch, "2027-03-01T09:00:20")
    decided = _pass()
    assert [d["outcome"] for d in decided] == ["started"]
    jobs = _jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job["status"] == "queued" and job["launched_by"] == "jd-owner"
    assert job["credential_id"] == env["owner_cred"] and job["dry_run"] == 1
    assert job["saved_job_id"] is not None and job["id"] == decided[0]["job_id"]

    stored = _stored(schedule_id)
    assert stored["state"] == "enabled" and stored["revision"] == 1
    assert stored["next_due_utc"] == _utc("2027-03-01T10:00:00")
    assert stored["last_consumed_utc"] == _utc("2027-03-01T09:00:00")
    assert stored["active_run_id"] == decided[0]["run_id"]

    # Another pass, a moment later: the start is used up.
    assert _pass() == [] and len(_jobs()) == 1

    r = env["owner"].get(f"{API}/{schedule_id}/runs")
    assert r.status_code == 200, r.text
    (entry,) = r.json()
    assert entry["outcome"] == "started" and entry["job_id"] == job["id"] and entry["job_status"] == "queued"
    assert entry["local"] == "2027-03-01T09:00" and entry["offset"] == "+00:00"
    assert entry["deadline_utc"] == _utc("2027-03-01T10:00:00")


def test_two_servers_on_one_database_make_one_job(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:05")

    async def _both():
        return await asyncio.gather(dispatch.dispatch_pass(), dispatch.dispatch_pass(), dispatch.dispatch_pass())

    decided = [d for server in _run(_both()) for d in server]
    assert [d["outcome"] for d in decided] == ["started"]
    assert len(_jobs()) == 1 and len(_runs(schedule_id)) == 1


def test_a_server_that_prepared_the_same_start_stores_nothing_after_the_other(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:05")

    async def _prepared_twice():
        row = await db.get_job_schedule(schedule_id)
        decision = await dispatch._decision(row, await db.database_utc_now())
        assert decision["outcome"] == "launch"
        first = await db.decide_job_schedule_run(schedule_id, decision)
        second = await db.decide_job_schedule_run(schedule_id, decision)
        return first, second

    first, second = _run(_prepared_twice())
    assert first["result"] == "decided" and first["outcome"] == "started"
    assert second == {"result": "stale"}
    assert len(_jobs()) == 1 and len(_runs(schedule_id)) == 1


# ── A restart ────────────────────────────────────────────────────────────────


def test_a_server_that_stops_before_the_commit_leaves_the_start_due(env, monkeypatch):
    import routes.db.jobs as jobs_db

    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:05")
    real_insert = jobs_db.insert_job_row

    async def _dies_after_the_insert(conn, **fields):
        await real_insert(conn, **fields)
        raise RuntimeError("the server stopped")

    monkeypatch.setattr(jobs_db, "insert_job_row", _dies_after_the_insert)
    assert _pass() == []
    # Neither the job nor the run was kept, and the schedule did not move on.
    assert _jobs() == [] and _runs(schedule_id) == []
    assert _stored(schedule_id)["next_due_utc"] == _utc("2027-03-01T09:00:00")

    # The server is back two minutes later: the start is still in time.
    monkeypatch.setattr(jobs_db, "insert_job_row", real_insert)
    _clock(monkeypatch, "2027-03-01T09:02:00")
    assert [d["outcome"] for d in _pass()] == ["started"]
    assert len(_jobs()) == 1


def test_a_restart_after_the_commit_starts_nothing_twice(env, monkeypatch):
    from netcontrol.routes import jobs as jobs_module

    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:05")
    assert [d["outcome"] for d in _pass()] == ["started"]

    # What a server does when it starts, then its first pass.
    _run(jobs_module.reap_and_resume_jobs())
    _clock(monkeypatch, "2027-03-01T09:00:40")
    assert _pass() == []
    (job,) = _jobs()
    assert job["status"] == "queued"
    assert len(_runs(schedule_id)) == 1


# ── Late and missed ──────────────────────────────────────────────────────────


def test_after_an_outage_only_the_latest_start_runs_and_the_older_are_missed(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch, created_at="2027-03-01T08:55:00")
    # Down from 08:55 to 11:03: 09:00 and 10:00 are missed, 11:00 runs once.
    _clock(monkeypatch, "2027-03-01T11:03:00")
    assert [d["outcome"] for d in _pass()] == ["started"]
    (run,) = _runs(schedule_id)
    assert run["due_utc"] == _utc("2027-03-01T11:00:00") and run["outcome"] == "started"
    assert run["missed_from_utc"] == _utc("2027-03-01T09:00:00")
    assert run["missed_to_utc"] == _utc("2027-03-01T10:00:00")
    assert len(_jobs()) == 1
    assert _stored(schedule_id)["next_due_utc"] == _utc("2027-03-01T12:00:00")


def test_a_start_seen_more_than_five_minutes_late_is_missed_and_makes_no_job(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch, created_at="2027-03-01T08:55:00")
    _clock(monkeypatch, "2027-03-01T11:05:01")
    decided = _pass()
    assert [(d["outcome"], d["reason"], d["job_id"]) for d in decided] == [("missed", "seen_too_late", None)]
    assert _jobs() == []
    (run,) = _runs(schedule_id)
    assert run["due_utc"] == _utc("2027-03-01T11:00:00") and run["job_id"] is None
    assert run["missed_from_utc"] == _utc("2027-03-01T09:00:00")
    assert run["missed_to_utc"] == _utc("2027-03-01T10:00:00")
    stored = _stored(schedule_id)
    assert stored["state"] == "enabled" and stored["next_due_utc"] == _utc("2027-03-01T12:00:00")
    assert stored["active_run_id"] is None

    (entry,) = env["owner"].get(f"{API}/{schedule_id}/runs").json()
    assert entry["outcome"] == "missed" and entry["job_id"] is None and entry["message"].startswith("Missed")

    # No delayed launch later on, and the next start runs as usual.
    _clock(monkeypatch, "2027-03-01T11:30:00")
    assert _pass() == []
    _clock(monkeypatch, "2027-03-01T12:00:10")
    assert [d["outcome"] for d in _pass()] == ["started"]


def test_a_start_exactly_five_minutes_late_still_runs(env, monkeypatch):
    _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:05:00")
    assert [d["outcome"] for d in _pass()] == ["started"]


# ── Busy ─────────────────────────────────────────────────────────────────────


def test_a_start_is_skipped_while_the_run_before_it_has_not_ended(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (first,) = _pass()
    job_id = first["job_id"]
    assert _run(db.start_job(job_id))

    # Still running an hour later: no second job, and no backlog.
    _clock(monkeypatch, "2027-03-01T10:00:10")
    (second,) = _pass()
    assert (second["outcome"], second["reason"], second["job_id"]) == ("skipped", "previous_run_active", None)
    assert len(_jobs()) == 1
    assert _stored(schedule_id)["active_run_id"] == first["run_id"]

    # It ran, and ended at 11:02: the 11:00 start still fell inside it.
    async def _finish():
        await db.finish_job(job_id, "success", hosts_ok=1)
        await _write("UPDATE jobs SET finished_at = ? WHERE id = ?", (_utc("2027-03-01T11:02:00"), job_id))

    _run(_finish())
    _clock(monkeypatch, "2027-03-01T11:03:00")
    (third,) = _pass()
    assert (third["outcome"], third["reason"]) == ("skipped", "previous_run_active")
    stored = _stored(schedule_id)
    assert stored["active_run_id"] is None and stored["last_release_utc"] == _utc("2027-03-01T11:02:00")
    assert len(_jobs()) == 1

    # The start after it is free again.
    _clock(monkeypatch, "2027-03-01T12:00:10")
    (fourth,) = _pass()
    assert fourth["outcome"] == "started" and len(_jobs()) == 2

    history = env["owner"].get(f"{API}/{schedule_id}/runs").json()
    assert [(e["outcome"], e["job_status"]) for e in history] == [
        ("started", "queued"),
        ("skipped", ""),
        ("skipped", ""),
        ("started", "success"),
    ]
    assert history[3]["closed_at"] == _utc("2027-03-01T11:02:00")


# ── Runs that cannot start ───────────────────────────────────────────────────


def test_a_disabled_creator_gets_no_job_and_the_schedule_pauses_with_the_reason(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _run(db.update_user_admin(env["owner_id"], disabled=True))
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert (decided["outcome"], decided["reason"], decided["job_id"]) == ("refused", "owner_disabled", None)
    assert decided["paused"] == "owner_disabled"
    assert _jobs() == []

    stored = _stored(schedule_id)
    assert stored["state"] == "paused" and stored["reason"] == "owner_disabled"
    assert stored["next_due_utc"] is None and stored["revision"] == 2
    assert stored["last_consumed_utc"] == _utc("2027-03-01T09:00:00")

    r = env["admin"].get(f"{API}/{schedule_id}/runs")
    assert r.status_code == 200, r.text
    (entry,) = r.json()
    assert entry["outcome"] == "refused" and entry["reason"] == "owner_disabled"
    assert entry["message"] == "The account it runs as is disabled" and entry["job_id"] is None

    # Enabling the account again resumes nothing: the creator must review it.
    _run(db.update_user_admin(env["owner_id"], disabled=False))
    _clock(monkeypatch, "2027-03-01T10:00:10")
    assert _pass() == [] and _jobs() == []
    assert _stored(schedule_id)["state"] == "paused"


def test_a_creator_who_lost_the_right_gets_no_job(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _run(db.set_user_groups(env["owner_id"], []))
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert (decided["outcome"], decided["reason"]) == ("refused", "right_lost")
    assert _jobs() == []
    assert _stored(schedule_id)["state"] == "paused" and _stored(schedule_id)["reason"] == "right_lost"
    assert [(r["outcome"], r["reason"]) for r in _runs(schedule_id)] == [("refused", "right_lost")]


def test_a_deleted_credential_gets_no_job(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _run(db.delete_credential(env["owner_cred"]))
    assert _stored(schedule_id)["credential_id"] is None
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert (decided["outcome"], decided["reason"]) == ("refused", "credential_deleted")
    assert _jobs() == []
    assert _stored(schedule_id)["state"] == "paused" and _stored(schedule_id)["reason"] == "credential_deleted"
    assert [(r["outcome"], r["reason"]) for r in _runs(schedule_id)] == [("refused", "credential_deleted")]


def test_a_blocking_maintenance_window_skips_a_live_start_and_the_schedule_goes_on(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch, commit=True)
    # Changes to the group are allowed only between 20:00 and 21:00.
    _run(
        db.create_maintenance_window(
            name="jd-evening",
            start_at="2027-03-01T20:00:00+00:00",
            end_at="2027-03-01T21:00:00+00:00",
            policy="block_outside_window",
            group_ids=[env["group"]],
        )
    )
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert (decided["outcome"], decided["reason"], decided["job_id"]) == ("skipped", "maintenance_window", None)
    assert _jobs() == []
    stored = _stored(schedule_id)
    assert stored["state"] == "enabled" and stored["next_due_utc"] == _utc("2027-03-01T10:00:00")

    # Inside the window the same schedule runs, live.
    _clock(monkeypatch, "2027-03-01T20:00:10")
    (inside,) = _pass()
    assert inside["outcome"] == "started"
    (job,) = _jobs()
    assert job["dry_run"] == 0
    reasons = [(r["outcome"], r["reason"]) for r in _runs(schedule_id)]
    assert reasons[0] == ("skipped", "maintenance_window") and reasons[-1] == ("started", "")


# ── Approval ─────────────────────────────────────────────────────────────────


def test_a_job_that_waits_for_approval_holds_the_schedule_and_can_be_approved(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch, playbook="gated")
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert decided["outcome"] == "started" and decided["job_status"] == "pending_approval"
    (job,) = _jobs()
    assert job["status"] == "pending_approval" and job["approval_status"] == "pending"
    assert job["launched_by"] == "jd-owner"
    (entry,) = env["owner"].get(f"{API}/{schedule_id}/runs").json()
    assert entry["job_status"] == "pending_approval"

    # Approved by someone else, in time: it is queued as the creator's job.
    _clock(monkeypatch, "2027-03-01T09:30:00")
    r = env["admin"].post(f"/api/jobs/{job['id']}/approve", json={})
    assert r.status_code == 200, r.text
    (job,) = _jobs()
    assert job["status"] == "queued" and job["launched_by"] == "jd-owner"

    # It never started: it is cancelled at its deadline, and the start that
    # came due while it was held is skipped. Nothing is approved in advance.
    _clock(monkeypatch, "2027-03-01T10:00:10")
    (second,) = _pass()
    assert (second["outcome"], second["reason"]) == ("skipped", "previous_run_active")
    (job,) = _jobs()
    assert job["status"] == "cancelled" and job["cancelled_by"] == "schedule"
    assert _stored(schedule_id)["active_run_id"] is None


def test_a_forgotten_approval_ends_at_the_start_deadline_and_cannot_be_approved_late(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch, playbook="gated")
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    job_id = decided["job_id"]

    # A minute before the deadline it still waits.
    _clock(monkeypatch, "2027-03-01T09:59:00")
    assert _pass() == []
    assert _jobs()[0]["status"] == "pending_approval"

    # A late approval, before any pass has seen the deadline, revives nothing.
    _clock(monkeypatch, "2027-03-01T10:00:00")
    r = env["admin"].post(f"/api/jobs/{job_id}/approve", json={})
    assert r.status_code == 409, r.text
    (job,) = _jobs()
    assert job["status"] == "cancelled" and job["cancelled_by"] == "schedule"

    # The pass frees the schedule as of the deadline, so the start at that
    # instant is not held up and asks for an approval of its own.
    _clock(monkeypatch, "2027-03-01T10:00:10")
    assert [d["outcome"] for d in _pass()] == ["started"]
    first = _runs(schedule_id)[0]
    assert first["reason"] == "start_deadline_passed" and first["job_status"] == "cancelled"
    assert first["closed_at"] == _utc("2027-03-01T10:00:00")
    assert [j["status"] for j in _jobs()] == ["cancelled", "pending_approval"]


def test_the_pass_cancels_a_queued_job_that_did_not_start_before_its_deadline(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:10")
    _pass()
    _clock(monkeypatch, "2027-03-01T10:00:10")
    (second,) = _pass()
    assert (second["outcome"], second["reason"]) == ("skipped", "previous_run_active")
    (job,) = _jobs()
    assert job["status"] == "cancelled" and job["cancelled_by"] == "schedule"
    first = _runs(schedule_id)[0]
    assert first["reason"] == "start_deadline_passed" and first["job_status"] == "cancelled"


# ── At the start of a queued job ─────────────────────────────────────────────


def test_a_queued_scheduled_job_does_not_start_once_its_creator_is_disabled(env, monkeypatch):
    from netcontrol import job_schedule_guard

    _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:10")
    _pass()
    (job,) = _jobs()
    hosts = _run(db.get_hosts_for_group(env["group"]))
    assert _run(job_schedule_guard.scheduled_start_refusal(job, hosts)) == ""

    _run(db.update_user_admin(env["owner_id"], disabled=True))
    assert "is disabled" in _run(job_schedule_guard.scheduled_start_refusal(job, hosts))
    _run(db.update_user_admin(env["owner_id"], disabled=False))

    _clock(monkeypatch, "2027-03-01T10:00:00")
    assert "Start deadline passed" in _run(job_schedule_guard.scheduled_start_refusal(job, hosts))


def test_a_job_no_schedule_made_is_not_held_to_a_deadline(env, monkeypatch):
    from netcontrol import job_schedule_guard

    async def _plain():
        job_id = await db.create_job(env["echo"], env["group"], env["owner_cred"], launched_by="jd-owner")
        return await job_schedule_guard.scheduled_start_refusal(await db.get_job(job_id), [])

    assert _run(_plain()) == ""


# ── A one-time schedule ──────────────────────────────────────────────────────


def test_a_one_time_schedule_runs_once_and_has_no_next_start(env, monkeypatch):
    _clock(monkeypatch, "2027-03-01T08:50:00")
    r = env["owner"].post(
        SAVED, json={"name": "One off", "playbook_id": env["echo"], "inventory_group_id": env["group"]}
    )
    assert r.status_code == 201, r.text
    r = env["owner"].post(
        API,
        json={
            "name": "Once",
            "saved_job_id": int(r.json()["id"]),
            "saved_job_version": 1,
            "credential_id": env["owner_cred"],
            "time_zone": "UTC",
            "rule": {"kind": "once", "date": "2027-03-01", "time": "09:15"},
        },
    )
    assert r.status_code == 201, r.text
    schedule_id = int(r.json()["id"])

    _clock(monkeypatch, "2027-03-01T09:15:30")
    (decided,) = _pass()
    assert decided["outcome"] == "started" and decided["paused"] == "once_done"
    stored = _stored(schedule_id)
    assert stored["state"] == "paused" and stored["reason"] == "once_done" and stored["next_due_utc"] is None
    _clock(monkeypatch, "2027-03-02T09:15:30")
    assert _pass() == [] and len(_jobs()) == 1
