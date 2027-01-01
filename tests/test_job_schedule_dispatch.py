"""The pass that starts the saved job of a due schedule
(``netcontrol.job_schedule_dispatch``): one job per start with two servers
on one database and across a restart, a missed start, an overlap, a run
that cannot start (disabled creator, lost right, deleted credential,
blocking maintenance window) kept in the history with its reason, and a job
that waits for approval. Then the notice of how a run ended
(``netcontrol.job_schedule_notices``): one in the notification outbox per
chosen channel for a run that failed, ended partly done, was cancelled or
never started, for a success only when asked, once with two servers and
across a restart, and with no secret in it. No channel sender runs: the
tests read the stored outbox.

The schedule clock is fixed and each pass is called directly. Heartbeats
use the real database clock; age the stored timestamp instead of sleeping.
Nothing is sent to a device: the queue is disabled and the two-queue race
uses a stand-in for the runner.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest
import routes.database as db
from netcontrol import job_schedule_dispatch as dispatch, job_schedule_guard, job_schedule_notices as notices
from netcontrol.routes import notification_channels as nc
from netcontrol.routes.job_schedules import RUN_REASONS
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
    monkeypatch.setattr(jobs_module, "_running_job_tasks", {})
    # A test before this one may have shut the app down in this process: the
    # flag stays set, and a pass that sees it decides nothing.
    monkeypatch.setattr(jobs_module, "_shutting_down", False)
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


def _schedule(
    env,
    monkeypatch,
    *,
    created_at: str = "2027-03-01T08:50:00",
    playbook: str = "echo",
    notify: dict | None = None,
    saved_by: str = "owner",
    **saved,
) -> int:
    """An hourly schedule in UTC, made by the owner at ``created_at``: its
    first start is the next full hour. ``notify``: its notice fields."""
    _clock(monkeypatch, created_at)
    body = {"name": "Hourly check", "playbook_id": env[playbook], "inventory_group_id": env["group"]}
    body.update(saved)
    r = env[saved_by].post(SAVED, json=body)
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
            **(notify or {}),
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
    from netcontrol.routes import jobs as jobs_module

    schedule_id = _schedule(env, monkeypatch)
    _clock(monkeypatch, "2027-03-01T09:00:05")

    async def _both():
        return await asyncio.gather(dispatch.dispatch_pass(), dispatch.dispatch_pass(), dispatch.dispatch_pass())

    decided = [d for server in _run(_both()) for d in server]
    assert [d["outcome"] for d in decided] == ["started"]
    assert len(_jobs()) == 1 and len(_runs(schedule_id)) == 1

    # Both queues picked the same row. Only one starts a runner.
    started = []

    async def _race():
        async def _runner(job_id, *args, **kwargs):
            started.append(job_id)
            await db.finish_job(job_id, "success")

        monkeypatch.setattr(jobs_module, "_run_job", _runner)
        (job,) = await db.get_queued_jobs()
        winners = await asyncio.gather(*(jobs_module._start_queued_job(dict(job)) for _ in range(2)))
        assert sorted(winners) == [False, True]
        await asyncio.gather(*jobs_module._running_job_tasks.values())

    _run(_race())
    assert started == [decided[0]["job_id"]]


def test_boot_queue_renews_while_startup_is_still_busy(env, monkeypatch):
    from netcontrol.routes import jobs as jobs_module

    _channels(monkeypatch, HOOK)
    schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    monkeypatch.setattr(jobs_module, "_JOB_HEARTBEAT_SECONDS", 0.01)

    async def _boot():
        aged, renewed = asyncio.Event(), asyncio.Event()
        renew = db.renew_job_runner

        async def _observe_renewal(jid):
            periodic = aged.is_set()
            result = await renew(jid)
            if periodic:
                renewed.set()
            return result

        async def _runner(jid, *args, **kwargs):
            await _age_heartbeat(jid)
            aged.set()
            await asyncio.wait_for(renewed.wait(), 5)
            assert await dispatch.dispatch_pass() == []
            assert (await db.get_job(jid))["status"] == "running"
            assert (await db.get_job_schedule(schedule_id))["active_run_id"] is not None
            await db.finish_job(jid, "success")

        async def _drain():
            # No app background loops have started yet. Leave startup
            # inside the queue until the silent runner renews on its own.
            if queued := await db.get_queued_jobs():
                assert await jobs_module._start_queued_job(queued[0])
                await jobs_module._running_job_tasks[job_id]

        with monkeypatch.context() as patch:
            patch.setattr(jobs_module, "_run_job", _runner)
            patch.setattr(db, "renew_job_runner", _observe_renewal)
            patch.setattr(jobs_module, "_process_job_queue", _drain)
            await jobs_module.reap_and_resume_jobs()
        assert renewed.is_set()

    _run(_boot())
    assert _queued() == []


async def _age_heartbeat(job_id: int) -> None:
    await _write(
        "UPDATE jobs SET runner_heartbeat_at = clock_timestamp() - INTERVAL '91 seconds' WHERE id = ?", (job_id,)
    )


@pytest.mark.parametrize("ansible", [False, True])
def test_recovery_during_start_announcement_prevents_execution(env, monkeypatch, ansible):
    from netcontrol.routes import jobs as jobs_module

    if ansible:
        monkeypatch.setattr(jobs_module, "ANSIBLE_RUNNER_AVAILABLE", True)
        admin = env["admin"]
        owner = _run(db.get_user_by_username("admin"))
        credential = _run(db.create_credential("jd-admin", "dev", encrypt("pw"), owner_id=owner["id"]))
        task = admin.post("/api/playbooks", json={
            "name": "Read interfaces", "type": "ansible", "filename": "read_interfaces.yml",
            "content": "- hosts: all\n  tasks: []\n",
        })
        assert task.status_code == 201, task.text
        env = dict(env, owner=admin, owner_cred=credential, echo=task.json()["id"])

    _channels(monkeypatch, HOOK)
    schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    announce = jobs_module._announce_job_start
    executed = []

    async def _delayed(jid, started):
        assert await announce(jid, started)
        await _age_heartbeat(jid)
        assert await dispatch.dispatch_pass() == []
        assert (await db.get_job(jid))["status"] == "failed"
        return True

    async def _runner(jid, *args, **kwargs):
        executed.append(jid)

    async def _launch():
        (job,) = await db.get_queued_jobs()
        await jobs_module._start_queued_job(job)
        await asyncio.gather(*jobs_module._running_job_tasks.values())

    monkeypatch.setattr(jobs_module, "_announce_job_start", _delayed)
    monkeypatch.setattr(jobs_module, "_run_job", _runner)
    monkeypatch.setattr(jobs_module, "_run_ansible_job", _runner)
    _run(_launch())
    assert executed == []
    assert _jobs()[0]["end_reason"] == "interrupted"
    assert _stored(schedule_id)["active_run_id"] is None
    (notice,) = _queued()
    assert (notice["job_id"], notice["result"]) == (job_id, "failed")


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


def test_a_joining_server_keeps_a_running_job_and_skips_the_next_start(env, monkeypatch):
    from netcontrol.routes import jobs as jobs_module

    _channels(monkeypatch, HOOK)
    schedule_id = _schedule(env, monkeypatch, notify=TO_HOOK)
    _clock(monkeypatch, "2027-03-01T09:00:05")
    (first,) = _pass()
    assert _run(db.start_job(first["job_id"]))

    # A manual launch of the same saved job is still subject to restart cleanup.
    manual_id = _run(db.create_job(env["echo"], env["group"], saved_job_id=_stored(schedule_id)["saved_job_id"]))
    assert _run(db.start_job(manual_id))

    # The joining server has no local task for either job.
    _clock(monkeypatch, "2027-03-01T09:30:00")
    _run(jobs_module.reap_and_resume_jobs())
    assert _pass() == [] and _queued() == []
    scheduled, manual = _jobs()
    assert scheduled["id"] == first["job_id"] and scheduled["status"] == "running"
    assert scheduled["finished_at"] is None
    assert (manual["id"], manual["status"], manual["end_reason"]) == (manual_id, "failed", "interrupted")

    _clock(monkeypatch, "2027-03-01T10:00:05")
    (second,) = _pass()
    assert (second["outcome"], second["reason"], second["job_id"]) == ("skipped", "previous_run_active", None)
    assert _stored(schedule_id)["active_run_id"] == first["run_id"]
    active = _runs(schedule_id)[0]
    assert active["closed_at"] is None and active["notified_at"] is None
    assert [(n["run_id"], n["result"]) for n in _queued()] == [(second["run_id"], "not_started")]
    assert len(_jobs()) == 2


@pytest.mark.parametrize("expired_at_boot", [True, False])
def test_a_stopped_runner_fails_once_without_restarting(env, monkeypatch, expired_at_boot):
    from netcontrol.routes import jobs as jobs_module

    _channels(monkeypatch, HOOK, "jsn-backup", "jsn-other")
    schedule_id, job_id = _started(env, monkeypatch, notify={"notify_channel_ids": [HOOK, "jsn-backup"]})
    assert _run(db.start_job(job_id))
    if not expired_at_boot:
        # The other server comes up before the runner stops reporting.
        _run(jobs_module.reap_and_resume_jobs())
        assert _jobs()[0]["status"] == "running"
    _run(_age_heartbeat(job_id))
    if expired_at_boot:
        _run(jobs_module.reap_and_resume_jobs())
        assert _jobs()[0]["status"] == "failed"

    async def _both():
        return await asyncio.gather(dispatch.dispatch_pass(), dispatch.dispatch_pass())

    assert _run(_both()) == [[], []]
    assert _run(db.get_running_job_count()) == 0
    assert not _run(db.start_job(job_id))
    # Neither late output nor another restart can change the result.
    assert not _run(db.finish_job(job_id, "success"))
    _run(jobs_module.reap_and_resume_jobs())
    assert _pass() == []
    (job,) = _jobs()
    assert (job["status"], job["end_reason"]) == ("failed", "interrupted")
    assert job["finished_at"] and not _run(db.get_queued_jobs())
    assert len([e for e in _run(db.get_job_events(job_id)) if "interrupted" in e["message"]]) == 1
    assert _stored(schedule_id)["active_run_id"] is None
    (run,) = _runs(schedule_id)
    assert run["job_status"] == "failed" and run["closed_at"] and run["notified_at"]
    for channel in (HOOK, "jsn-backup"):
        (notice,) = _queued(channel)
        assert (notice["run_id"], notice["job_id"], notice["result"]) == (run["id"], job_id, "failed")
    assert _queued("jsn-other") == []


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

    # The list and the schedule itself show the latest start, without the job's number.
    for shown in (env["owner"].get(API).json()[0], env["owner"].get(f"{API}/{schedule_id}").json()):
        last = shown["last_run"]
        assert (last["outcome"], last["job_status"], last["due_utc"]) == ("started", "queued", history[0]["due_utc"])
        assert "job_id" not in last


# ── Runs that cannot start ───────────────────────────────────────────────────


def test_disabling_then_deleting_creator_pauses_then_archives_before_dispatch(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    account = f"/api/admin/users/{env['owner_id']}"
    original = _stored(schedule_id)
    assert original["state"] == "enabled" and original["next_due_utc"] == _utc("2027-03-01T09:00:00")
    _clock(monkeypatch, "2027-03-01T09:00:05")
    now = _run(db.database_utc_now())
    decision = _run(dispatch._decision(original, now))
    assert decision["outcome"] == "launch"

    response = env["admin"].put(account, json={"disabled": True})
    assert response.status_code == 200, response.text
    paused = _stored(schedule_id)
    assert (paused["state"], paused["reason"], paused["revision"]) == ("paused", "owner_disabled", 2)
    assert paused["next_due_utc"] is None and paused["creator_id"] == env["owner_id"]
    assert _run(db.decide_job_schedule_run(schedule_id, decision)) == {"result": "stale"}

    response = env["admin"].delete(account)
    assert response.status_code == 200, response.text
    archived = _stored(schedule_id)
    assert (archived["state"], archived["reason"], archived["revision"]) == ("archived", "owner_deleted", 3)
    assert archived["next_due_utc"] is None and archived["creator_id"] is None
    assert archived["creator_name"] == original["creator_name"] and archived["last_consumed_utc"] is None
    assert _pass() == [] and _jobs() == [] and _runs(schedule_id) == []


def test_reenabling_creator_does_not_resume_the_schedule(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    _run(db.update_user_admin(env["owner_id"], disabled=True))
    _run(db.update_user_admin(env["owner_id"], disabled=False))
    _clock(monkeypatch, "2027-03-01T09:00:10")
    assert _pass() == [] and _jobs() == []
    assert _stored(schedule_id)["state"] == "paused"


def test_dispatch_still_refuses_an_enabled_schedule_with_a_disabled_creator(env, monkeypatch):
    schedule_id = _schedule(env, monkeypatch)
    # Simulate an account changed outside Plexus, bypassing the automatic pause.
    _run(_write("UPDATE users SET disabled = 1 WHERE id = ?", (env["owner_id"],)))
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


def test_pause_cancels_a_queued_job_even_if_the_queue_already_picked_it(env, monkeypatch):
    schedule_id, job_id = _started(env, monkeypatch)
    (picked,) = _jobs()
    assert picked["status"] == "queued"
    hosts = _run(db.get_hosts_for_group(env["group"]))
    assert _run(job_schedule_guard.scheduled_start_refusal(picked, hosts)) == ""

    url = f"{API}/{schedule_id}"
    paused = env["owner"].post(f"{url}/pause")
    assert paused.status_code == 200, paused.text
    assert _stored(schedule_id)["active_run_id"] is None
    (run,) = _runs(schedule_id)
    assert run["job_status"] == "cancelled" and run["closed_at"] is not None
    assert run["reason"] == "schedule_changed"
    assert not _run(db.start_job(job_id))

    # Neither resuming nor another server's pass within the hour revives it.
    resumed = env["owner"].post(f"{url}/resume", json={"revision": paused.json()["revision"], "saved_job_version": 1})
    assert resumed.status_code == 200, resumed.text
    assert _pass() == []
    assert _run(job_schedule_guard.scheduled_start_refusal(picked, hosts))
    (job,) = _jobs()
    assert job["status"] == "cancelled" and job["started_at"] is None


def test_archiving_cancels_a_pending_job_before_an_approver_can_start_it(env, monkeypatch):
    schedule_id, job_id = _started(env, monkeypatch, playbook="gated")
    assert _jobs()[0]["status"] == "pending_approval"
    archived = env["admin"].delete(f"{API}/{schedule_id}")
    assert archived.status_code == 200, archived.text
    assert _stored(schedule_id)["state"] == "archived"
    assert _jobs()[0]["status"] == "cancelled"
    approval = env["admin"].post(f"/api/jobs/{job_id}/approve", json={})
    assert approval.status_code == 400, approval.text
    # An approver who had already read the pending row also loses the write.
    assert not _run(db.decide_job_approval(job_id, approve=True, decided_by="reviewer"))
    assert not _run(db.start_job(job_id))
    (job,) = _jobs()
    assert job["status"] == "cancelled" and job["started_at"] is None
    assert _runs(schedule_id)[0]["job_status"] == "cancelled"


def test_edit_cancels_only_the_waiting_job_of_the_revision_it_replaces(env, monkeypatch):
    schedule_id, job_id = _started(env, monkeypatch, playbook="gated")
    assert env["admin"].post(f"/api/jobs/{job_id}/approve", json={}).status_code == 200
    body = {
        "name": "Quarter past",
        "saved_job_version": 1,
        "revision": 1,
        "credential_id": env["owner_cred"],
        "time_zone": "UTC",
        "rule": {"kind": "hourly", "minute": 15},
    }
    url = f"{API}/{schedule_id}"
    edited = env["owner"].put(url, json=body)
    assert edited.status_code == 200, edited.text
    assert _jobs()[0]["status"] == "cancelled"
    assert not _run(db.start_job(job_id))

    _clock(monkeypatch, "2027-03-01T09:15:10")
    (next_run,) = _pass()
    assert next_run["job_status"] == "pending_approval"
    assert env["owner"].put(url, json=body).status_code == 409
    assert [job["status"] for job in _jobs()] == ["cancelled", "pending_approval"]
    assert _stored(schedule_id)["active_run_id"] == next_run["run_id"]


def test_pause_after_start_leaves_the_running_job_and_its_hold(env, monkeypatch):
    schedule_id, job_id = _started(env, monkeypatch)
    assert _run(db.start_job(job_id))
    assert env["owner"].post(f"{API}/{schedule_id}/pause").status_code == 200
    assert _jobs()[0]["status"] == "running"
    (run,) = _runs(schedule_id)
    assert run["closed_at"] is None and _stored(schedule_id)["active_run_id"] == run["id"]


@pytest.mark.parametrize("lost", ["jobs.write", "saved_job", "target_write"])
def test_queued_scheduled_job_does_not_start_after_creator_loses_access(env, monkeypatch, lost):
    from netcontrol.routes import jobs

    owner_id = env["owner_id"]
    (group_id,) = _run(db.get_user_group_ids(owner_id))
    saved = {}
    if lost == "saved_job":
        saved = {"saved_by": "admin", "visibility": "groups", "access_group_ids": [group_id]}
    _, job_id = _started(env, monkeypatch, **saved)
    (job,) = _run(db.get_queued_jobs())
    hosts = _run(db.get_hosts_for_group(env["group"]))
    assert _run(job_schedule_guard.scheduled_start_refusal(job, hosts)) == ""

    if lost == "jobs.write":
        # Like a change on another server, this leaves the dispatcher's cache warm.
        _run(_write("DELETE FROM access_group_features WHERE group_id = ? AND feature_key = ?", (group_id, lost)))
        assert _run(db.get_user_effective_features(owner_id)) == ["jobs"]
    else:
        # Keep Jobs Modify, but lose the share or retain only read access to the devices.
        scope = {}
        if lost == "target_write":
            scope = {
                "object_scope": "groups",
                "inventory_scopes": [{"inventory_group_id": env["group"], "can_write": False}],
            }
        replacement = _run(db.create_access_group("jd-replacement", "", WRITE, **scope))
        _run(db.set_user_groups(owner_id, [replacement]))

    refusal = _run(job_schedule_guard.scheduled_start_refusal(job, hosts))
    assert refusal.startswith("Not started:")
    assert _run(jobs._prepare_and_start(job))
    failed = _run(db.get_job(job_id))
    assert failed["status"] == "failed" and failed["end_reason"] == "not_started" and failed["started_at"] is None
    assert any(event["message"] == refusal for event in _run(db.get_job_events(job_id)))


def test_a_queued_scheduled_job_does_not_start_once_its_creator_is_disabled(env, monkeypatch):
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
    hosts = _run(db.get_hosts_for_group(env["group"]))
    assert _run(job_schedule_guard.scheduled_start_refusal(_jobs()[0], hosts)) == ""
    _clock(monkeypatch, "2027-03-02T09:15:30")
    assert _pass() == [] and len(_jobs()) == 1


# ── Notices of how a run ended ───────────────────────────────────────────────

HOOK = "jsn-hook"
TO_HOOK = {"notify_channel_ids": [HOOK]}
# A value that must never reach a notice.
SECRET = "invented-test-value"


def _channels(monkeypatch, *ids: str, **fields) -> None:
    """Configure webhook channels with these ids. No sender runs for them:
    what is queued stays in the outbox for the test to read."""
    import netcontrol.routes.state as state

    configs = [
        nc.sanitize_channel(
            {"id": cid, "name": f"NOC {cid}", "type": "webhook", "webhook_url": "https://example.com/h", **fields}
        )
        for cid in ids
    ]
    assert all(configs)
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", configs)


def _queued(channel_id: str = HOOK) -> list[dict]:
    """The notices waiting in the outbox for a channel, oldest first."""
    rows = _run(_rows("SELECT payload FROM notification_outbox WHERE channel_id = ? ORDER BY id", (channel_id,)))
    return [json.loads(row["payload"]) for row in rows]


def _end(job_id: int, status: str, *, started: bool = True, failed: tuple[str, ...] = (), **counts) -> None:
    """End a job in ``status``; ``failed``: the devices an error names."""

    async def _go():
        if started:
            assert await db.start_job(job_id)
        for host in failed:
            await db.add_job_event(job_id, "error", f"FAILED: login - bad password {SECRET}", host)
        assert await db.finish_job(job_id, status, **counts)

    _run(_go())


def _started(env, monkeypatch, **schedule) -> tuple[int, int]:
    """A schedule whose 09:00 start made a job: ``(schedule_id, job_id)``."""
    schedule_id = _schedule(env, monkeypatch, **schedule)
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (first,) = _pass()
    assert first["outcome"] == "started"
    return schedule_id, int(first["job_id"])


def test_a_failed_run_tells_the_chosen_channel_once_with_the_devices_and_a_link(env, monkeypatch):
    async def _base():
        return "https://plexus.example.com"

    monkeypatch.setattr(notices, "load_base_url", _base)
    _channels(monkeypatch, HOOK, "jsn-other")
    schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    # The job has not ended: nothing to tell yet.
    assert _queued() == []

    _end(job_id, "failed", failed=("jd-sw1",), hosts_failed=1)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    (notice,) = _queued()
    assert (notice["event"], notice["result"], notice["severity"]) == ("job_schedule", "failed", "critical")
    assert notice["schedule_id"] == schedule_id and notice["schedule_name"] == "Every hour"
    assert notice["saved_job_name"] == "Hourly check"
    assert notice["failed_devices"] == ["jd-sw1"] and notice["failed_device_count"] == 1
    assert notice["job_id"] == job_id
    assert notice["job_url"] == f"https://plexus.example.com/jobs?job={job_id}"
    message = notice["message"]
    assert "Schedule 'Every hour'" in message and "failed" in message
    assert "Failed devices (1): jd-sw1" in message and notice["job_url"] in message
    assert "2027-03-01 09:00 (UTC, UTC+00:00)" in message
    # Only the chosen channel hears of it.
    assert _queued("jsn-other") == []

    # Later passes find the run settled.
    _pass()
    _pass()
    assert len(_queued()) == 1
    assert _runs(schedule_id)[0]["notified_at"] is not None


def test_a_run_that_ends_partly_done_names_the_failed_devices_and_counts_the_rest(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    _end(job_id, "partial", failed=("jd-sw1",), hosts_ok=1, hosts_failed=3)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    (notice,) = _queued()
    assert (notice["result"], notice["result_text"], notice["severity"]) == ("partial", "Partly done", "warning")
    assert notice["failed_devices"] == ["jd-sw1"] and notice["failed_device_count"] == 3
    assert "Failed devices (3): jd-sw1 and 2 more" in notice["message"]
    # With no public base URL the link is the path in the app.
    assert notice["job_url"] == f"/jobs?job={job_id}"


@pytest.mark.parametrize("on_success", [False, True])
def test_a_success_is_told_only_when_the_creator_asked(env, monkeypatch, on_success):
    _channels(monkeypatch, HOOK)
    schedule_id, job_id = _started(env, monkeypatch, notify={**TO_HOOK, "notify_on_success": on_success})
    _end(job_id, "success", hosts_ok=1)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    queued = _queued()
    if on_success:
        (notice,) = queued
        assert (notice["result"], notice["severity"]) == ("success", "info")
        assert notice["failed_devices"] == [] and "Failed devices" not in notice["message"]
    else:
        assert queued == []
    # Settled either way: nothing is told about it later.
    assert _runs(schedule_id)[0]["notified_at"] is not None
    _pass()
    assert len(_queued()) == len(queued)


def test_a_cancelled_run_is_told(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)

    async def _cancel():
        assert await db.start_job(job_id)
        assert await db.cancel_job(job_id, "jd-owner")

    _run(_cancel())
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    (notice,) = _queued()
    assert (notice["result"], notice["reason"], notice["severity"]) == ("cancelled", "", "warning")


def test_a_start_that_made_no_job_is_told_with_the_reason(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    schedule_id = _schedule(env, monkeypatch, notify=TO_HOOK)
    _run(db.set_user_groups(env["owner_id"], []))
    _clock(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _pass()
    assert (decided["outcome"], decided["job_id"]) == ("refused", None)
    # Decided and told in the same pass.
    (notice,) = _queued()
    assert (notice["result"], notice["result_text"]) == ("not_started", "Did not start")
    assert notice["reason"] == RUN_REASONS["right_lost"] and notice["job_id"] is None
    assert notice["job_path"] == "/saved-jobs" and notice["failed_devices"] == []
    assert f"Reason: {RUN_REASONS['right_lost']}" in notice["message"]
    assert "No job was made" in notice["message"]
    _pass()
    assert len(_queued()) == 1 and _runs(schedule_id)[0]["notified_at"] is not None


def test_a_start_seen_too_late_is_told_as_not_started(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule(env, monkeypatch, notify=TO_HOOK)
    _clock(monkeypatch, "2027-03-01T09:10:00")
    (decided,) = _pass()
    assert decided["outcome"] == "missed" and _jobs() == []
    (notice,) = _queued()
    assert (notice["result"], notice["reason"]) == ("not_started", RUN_REASONS["seen_too_late"])


def test_a_job_that_never_started_is_told_as_not_started(env, monkeypatch):
    """Its job was made but did not run: the start deadline passed while it
    was queued, and the start after it was skipped behind it."""
    _channels(monkeypatch, HOOK)
    _started(env, monkeypatch, notify=TO_HOOK)
    _clock(monkeypatch, "2027-03-01T10:00:10")
    (second,) = _pass()
    assert (second["outcome"], second["reason"]) == ("skipped", "previous_run_active")
    first, later = _queued()
    assert (first["result"], first["reason"]) == ("not_started", RUN_REASONS["start_deadline_passed"])
    assert first["job_id"] is not None and first["failed_devices"] == []
    assert (later["result"], later["reason"]) == ("not_started", RUN_REASONS["previous_run_active"])
    assert later["job_id"] is None


def test_a_job_the_queue_refused_to_start_is_told_as_not_started(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    # As the queue fails a job before it starts: failed, never running.
    _end(job_id, "failed", started=False)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    (notice,) = _queued()
    assert notice["result"] == "not_started" and "did not start" in notice["reason"]
    assert notice["job_id"] == job_id


def test_a_notice_holds_no_secret(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    # The log holds a secret in an error's text, and one device is named like a config line.
    _end(job_id, "failed", failed=("jd-sw1", f"password {SECRET}"), hosts_failed=2)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    (stored,) = _run(_rows("SELECT payload FROM notification_outbox WHERE channel_id = ?", (HOOK,)))
    assert SECRET not in stored["payload"] and "bad password" not in stored["payload"]
    notice = json.loads(stored["payload"])
    assert "jd-sw1" in notice["failed_devices"] and len(notice["failed_devices"]) == 2
    # Names, fixed wording and numbers only: no log, input or credential.
    assert set(notice) == {
        "event",
        "alert_id",
        "host_id",
        "hostname",
        "severity",
        "metric",
        "alert_type",
        "message",
        "value",
        "threshold",
        "rule_id",
        "dedup_key",
        "timestamp",
        "schedule_id",
        "schedule_name",
        "saved_job_name",
        "run_id",
        "job_id",
        "result",
        "result_text",
        "reason",
        "scheduled_for",
        "due_utc",
        "failed_devices",
        "failed_device_count",
        "job_path",
        "job_url",
        "workflow_run_id",
        "workflow_name",
    }
    # What each channel type sends is made of the same notice.
    for sent in (nc.format_webhook(notice), nc.format_teams(notice), nc.notice_lines(notice), nc.alert_facts(notice)):
        assert SECRET not in json.dumps(sent)


def test_a_secret_in_a_name_is_masked():
    run = {
        "id": 4,
        "schedule_id": 2,
        "schedule_name": f"Nightly token={SECRET}",
        "saved_job_name": f"Backup password {SECRET}",
        "outcome": "started",
        "live_status": "failed",
        "job_started_at": "2027-03-01T09:00:11+00:00",
        "job_id": 9,
        "hosts_failed": 1,
        "local_time": "2027-03-01T09:00",
        "utc_offset": "+00:00",
        "time_zone": "UTC",
    }
    notice = notices.build_notice(run, [f"secret {SECRET}\nsecond line"], "https://plexus.example.com")
    assert notice is not None and SECRET not in json.dumps(notice)
    assert notice["schedule_name"].startswith("Nightly") and len(notice["failed_devices"]) == 1


def test_two_servers_queue_one_notice(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    _schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    _end(job_id, "failed", failed=("jd-sw1",), hosts_failed=1)

    async def _both():
        assert await db.release_finished_job_schedule_runs() == 1
        return await asyncio.gather(notices.notify_pass(), notices.notify_pass(), notices.notify_pass())

    assert sum(_run(_both())) == 1
    assert len(_queued()) == 1


def test_a_full_batch_of_failing_notices_does_not_block_the_next_run(env, monkeypatch):
    _channels(monkeypatch, HOOK, queue_size=100)
    schedule_id = _schedule(env, monkeypatch, notify=TO_HOOK)
    _run(
        _write(
            """INSERT INTO job_schedule_runs (schedule_id, due_utc, decided_at, outcome, job_status, closed_at)
               SELECT ?, t, t, 'started', 'failed', t
               FROM (SELECT (timestamp '2027-03-01 09:00' + n * interval '1 hour')::text AS t
                     FROM generate_series(0, 50) AS n) AS starts ORDER BY t""",
            (schedule_id,),
        )
    )
    ids = [run["id"] for run in _runs(schedule_id)]
    assert len(ids) == 51
    settle = db.settle_job_schedule_run_notice
    failed = []

    async def _fail_oldest(run_id, *args):
        if run_id in ids[:50]:
            failed.append(run_id)
            raise RuntimeError("notice could not be stored")
        return await settle(run_id, *args)

    with monkeypatch.context() as patch:
        patch.setattr(db, "settle_job_schedule_run_notice", _fail_oldest)
        assert _run(notices.notify_pass()) == 0
        assert failed == ids[:50]
        assert _run(notices.notify_pass()) == 1
        assert [notice["run_id"] for notice in _queued()] == [ids[50]]
        assert [run["id"] for run in _runs(schedule_id) if run["notified_at"] is None] == ids[:50]

    # Once storage recovers, the earlier runs get their turn again, exactly once.
    assert _run(notices.notify_pass()) == 50
    assert sorted(notice["run_id"] for notice in _queued()) == ids


def test_a_server_that_stops_before_the_notice_is_stored_leaves_it_for_the_next_pass(env, monkeypatch):
    import routes.db.job_schedules as schedules_db

    _channels(monkeypatch, HOOK)
    schedule_id, job_id = _started(env, monkeypatch, notify=TO_HOOK)
    _end(job_id, "failed", failed=("jd-sw1",), hosts_failed=1)
    store = schedules_db.insert_notification_outbox_rows
    stopped = []

    async def _stop_once(conn, entries, payload):
        if not stopped:
            stopped.append(True)
            raise RuntimeError("the server stopped")
        return await store(conn, entries, payload)

    monkeypatch.setattr(schedules_db, "insert_notification_outbox_rows", _stop_once)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    # Neither the mark nor the outbox row was stored.
    assert stopped and _queued() == []
    assert _runs(schedule_id)[0]["notified_at"] is None

    # The restart: the next pass stores it, once.
    _pass()
    _pass()
    assert len(_queued()) == 1


def test_a_channel_chosen_later_hears_only_of_the_runs_that_end_after(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    schedule_id, job_id = _started(env, monkeypatch)
    _end(job_id, "failed", failed=("jd-sw1",), hosts_failed=1)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    assert _queued() == [] and _runs(schedule_id)[0]["notified_at"] is not None

    shown = env["owner"].get(f"{API}/{schedule_id}").json()
    assert shown["notify_channel_ids"] == [] and shown["notify_on_success"] is False
    body = {
        "name": shown["name"],
        "saved_job_version": shown["saved_job_version"],
        "credential_id": env["owner_cred"],
        "time_zone": "UTC",
        "rule": HOURLY,
        "revision": shown["revision"],
    }
    r = env["owner"].put(f"{API}/{schedule_id}", json={**body, **TO_HOOK, "notify_on_success": True})
    assert r.status_code == 200, r.text
    assert r.json()["notify_channel_ids"] == [HOOK] and r.json()["notify_on_success"] is True
    # The run that was over before the choice stays untold.
    _pass()
    assert _queued() == []

    # An edit that leaves the choice out keeps it.
    r = env["owner"].put(f"{API}/{schedule_id}", json={**body, "revision": r.json()["revision"]})
    assert r.status_code == 200, r.text
    assert r.json()["notify_channel_ids"] == [HOOK] and r.json()["notify_on_success"] is True

    _clock(monkeypatch, "2027-03-01T10:00:10")
    (second,) = _pass()
    _end(int(second["job_id"]), "failed", failed=("jd-sw1",), hosts_failed=1)
    _clock(monkeypatch, "2027-03-01T10:01:00")
    _pass()
    (notice,) = _queued()
    assert notice["job_id"] == second["job_id"] and notice["result"] == "failed"


def test_a_channel_that_was_removed_or_turned_off_gets_nothing(env, monkeypatch):
    _channels(monkeypatch, HOOK, "jsn-gone")
    schedule_id, job_id = _started(env, monkeypatch, notify={"notify_channel_ids": [HOOK, "jsn-gone"]})
    # One is turned off and the other removed before the run ends.
    _channels(monkeypatch, HOOK, enabled=False)
    _end(job_id, "failed", failed=("jd-sw1",), hosts_failed=1)
    _clock(monkeypatch, "2027-03-01T09:01:00")
    _pass()
    assert _queued() == [] and _queued("jsn-gone") == []
    assert _runs(schedule_id)[0]["notified_at"] is not None
    shown = env["owner"].get(f"{API}/{schedule_id}").json()
    assert "notify_channel_ids" in [p["field"] for p in shown["problems"]]


def test_only_a_configured_channel_can_be_chosen_and_the_list_shows_no_destination(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    r = env["owner"].get(f"{API}/notification-channels")
    assert r.status_code == 200, r.text
    assert r.json() == [{"id": HOOK, "name": f"NOC {HOOK}", "type": "webhook", "enabled": True}]
    assert "example.com" not in r.text

    _clock(monkeypatch, "2027-03-01T08:50:00")
    r = env["owner"].post(
        SAVED, json={"name": "Hourly check", "playbook_id": env["echo"], "inventory_group_id": env["group"]}
    )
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
            "notify_channel_ids": ["jsn-unknown"],
        },
    )
    assert r.status_code == 422, r.text
    assert "notify_channel_ids" in r.json()["detail"]["fields"]


def test_each_channel_type_sends_the_notice_in_its_own_words():
    notice = notices.build_notice(
        {
            "id": 4,
            "schedule_id": 2,
            "schedule_name": "Every hour",
            "saved_job_name": "Hourly check",
            "outcome": "started",
            "live_status": "partial",
            "job_started_at": "2027-03-01T09:00:11+00:00",
            "job_id": 9,
            "hosts_failed": 1,
            "local_time": "2027-03-01T09:00",
            "utc_offset": "+00:00",
            "time_zone": "UTC",
        },
        ["sw1"],
        "https://plexus.example.com",
    )
    assert notice is not None and nc.is_job_schedule(notice)
    assert nc.alert_summary(notice) == "[Plexus][WARNING] Schedule Every hour: Partly done"
    hook = nc.format_webhook(notice)
    assert hook["event"] == "jobs.schedule.run" and hook["failed_devices"] == ["sw1"]
    assert hook["job_url"] == "https://plexus.example.com/jobs?job=9"
    assert nc.notice_lines(notice) == [notice["message"]]
    assert ("Result", "Partly done") in nc.alert_facts(notice)
    # A channel's alert templates do not reword it.
    templated = nc.sanitize_channel(
        {
            "id": "t",
            "name": "T",
            "type": "webhook",
            "webhook_url": "https://example.com/h",
            "title_template": "{hostname}: {metric}",
            "body_template": "{message}",
        }
    )
    assert templated is not None and nc.templated_notice(templated, notice) == notice


def test_migration_0267_settles_the_runs_that_were_already_over(env, monkeypatch):
    import importlib

    _channels(monkeypatch, HOOK)
    schedule_id, _job_id = _started(env, monkeypatch, notify=TO_HOOK)
    _clock(monkeypatch, "2027-03-01T10:00:10")
    _pass()  # the first run ends at its deadline, the second is skipped
    _run(_write("UPDATE job_schedule_runs SET notified_at = NULL"))
    _run(_write("DELETE FROM notification_outbox"))

    async def _migrate():
        conn = await db.get_db()
        try:
            migration = importlib.import_module("routes.migrations.0267_job_schedule_notices")
            await migration.up(conn)
            await migration.up(conn)
        finally:
            await conn.close()

    _run(_migrate())
    assert all(run["notified_at"] is not None for run in _runs(schedule_id))
    _pass()
    assert _queued() == []
