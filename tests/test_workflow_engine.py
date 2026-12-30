"""The engine that moves a workflow run from step to step
(``netcontrol/workflow_engine.py``, ``netcontrol/routes/workflow_runs.py``).

Each branch (success, failure, always), parallel steps and the step that
joins them, a job that reached only some hosts, cancelling, the time limit
and a restart at each point: before the first launch, before a commit,
after a job ended and while a job ran. Two servers on one database make
one job per step. Then who may start, see and cancel a run, and approval
steps: approve, deny, the time limit, who may decide (never the person who
started the run), a restart while one waits and the notice that one waits.

Each pass is called directly; the app's own loops are replaced by ones that
do nothing, so no pass runs behind a test's back. Nothing is sent to a
device: the job queue is not kicked, and a job is moved through its
statuses in the database.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import job_schedule_guard, workflow_engine as engine
from netcontrol.routes import notification_channels as nc
from routes.crypto import encrypt
from routes.database import rows_to_list
from routes.runner import BasePlaybook, LogEvent, register_playbook

from mcp_helpers import admin_client, user_client

API = "/api/workflows"
RUNS = "/api/workflow-runs"
SAVED = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write"]
OWNER = "we-owner"


@register_playbook
class _EngineEcho(BasePlaybook):
    filename = "workflow_engine_echo_test.py"
    display_name = "Workflow engine echo (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


SCHEMA = [
    {"name": "vlan", "type": "integer", "label": "VLAN", "required": True, "min": 2, "max": 4094},
    {"name": "note", "type": "string", "label": "Note"},
]
VLAN_INPUT = [{"name": "vlan_id", "type": "integer", "label": "VLAN", "required": True, "min": 2, "max": 4094}]


def _run(coro):
    return asyncio.run(coro)


async def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await conn.close()


def _jobs() -> list[dict]:
    return _run(_rows("SELECT * FROM jobs ORDER BY id"))


def _job_row(job_id: int) -> dict:
    (row,) = _run(_rows("SELECT * FROM jobs WHERE id = ?", (job_id,)))
    return row


def _steps(run_id: int) -> dict[str, dict]:
    return {row["step_key"]: row for row in _run(db.get_workflow_run_steps(run_id))}


def _states(run_id: int) -> dict[str, str]:
    return {key: row["state"] for key, row in _steps(run_id).items()}


def _job_id(run_id: int, key: str) -> int:
    job_id = _steps(run_id)[key]["job_id"]
    assert job_id is not None, f"step {key} has no job"
    return int(job_id)


def _stored(run_id: int) -> dict:
    return _run(db.get_workflow_run(run_id))


def _pass() -> list[dict]:
    return _run(engine.workflow_pass())


def _end(job_id: int, status: str, *, started: bool = True, **counts) -> None:
    """End a job in ``status``, as its runner would."""

    async def _go():
        if started:
            assert await db.start_job(job_id)
        assert await db.finish_job(job_id, status, **counts)

    _run(_go())


def _clock(monkeypatch, **ahead) -> None:
    """Set the database clock, which every deadline is compared with."""
    instant = datetime.now(UTC) + timedelta(**ahead)

    async def _fixed():
        return instant

    monkeypatch.setattr(db, "database_utc_now", _fixed)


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
    monkeypatch.setattr(app_module, "workflow_loop", _idle_loop)
    monkeypatch.setattr(app_module, "job_schedule_loop", _idle_loop)
    monkeypatch.setattr(jobs_module, "_process_job_queue", _no_queue)
    # A test before this one may have shut the app down in this process: the
    # flag stays set, and a pass that sees it moves nothing.
    monkeypatch.setattr(jobs_module, "_shutting_down", False)
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)
    ctx: dict = {"admin": admin, "owner": user_client(admin, OWNER, features=WRITE)}

    async def _seed():
        out = {}
        out["g1"] = await db.create_group("we-core")
        out["g2"] = await db.create_group("we-edge")
        out["h1"] = await db.add_host(out["g1"], "we-sw1", "192.0.2.71", address_confirmed=True)
        out["h2"] = await db.add_host(out["g1"], "we-sw2", "192.0.2.72", address_confirmed=True)
        user = await db.get_user_by_username(OWNER)
        out["owner_id"] = int(user["id"])
        out["cred"] = await db.create_credential("we-owner-cred", "dev", encrypt("pw"), owner_id=int(user["id"]))
        out["echo"] = await db.create_playbook("we-echo", _EngineEcho.filename, input_schema=SCHEMA)
        return out

    ctx.update(_run(_seed()))
    ctx["mate"] = user_client(admin, "we-mate", features=WRITE)
    ctx["edge_only"] = user_client(admin, "we-edge-only", features=WRITE, write_groups=[ctx["g2"]])

    def saved(name: str, **over) -> int:
        body = {
            "name": name,
            "playbook_id": ctx["echo"],
            "inventory_group_id": ctx["g1"],
            "inputs": {"vlan": 10},
            "visibility": "everyone",
            "prompt": {"inputs": ["vlan", "note"]},
        }
        body.update(over)
        r = ctx["owner"].post(SAVED, json=body)
        assert r.status_code == 201, r.text
        return int(r.json()["id"])

    ctx["check"] = saved("Check VLAN")
    ctx["change"] = saved("Add VLAN", commit=True)
    return ctx


def _job(env, key: str, saved: str = "check", **extra) -> dict:
    return {"key": key, "name": key.replace("_", " "), "kind": "job", "saved_job_id": env[saved], **extra}


def _link(source: str, target: str, on: str = "success") -> dict:
    return {"from": source, "to": target, "on": on}


def _workflow(env, steps: list[dict], links: list[dict], **fields) -> int:
    body = {"name": "Rollout", "graph": {"format": 1, "steps": steps, "links": links}, **fields}
    r = env["owner"].post(API, json=body)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _start(env, wid: int, client: str = "owner", **body):
    return env[client].post(
        f"{API}/{wid}/start", json={"version": 1, "credential_id": env["cred"], "commit_confirmed": True, **body}
    )


def _started(env, steps: list[dict], links: list[dict], **fields) -> int:
    """A workflow of the owner's and a run of it they started: the run's id."""
    r = _start(env, _workflow(env, steps, links, **fields))
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _branches(env) -> int:
    """One step and what follows its success, its failure and either."""
    return _started(
        env,
        [_job(env, "first"), _job(env, "on_success"), _job(env, "on_failure"), _job(env, "either")],
        [_link("first", "on_success"), _link("first", "on_failure", "failure"), _link("first", "either", "always")],
    )


# ── Each branch ──────────────────────────────────────────────────────────────


def test_a_start_launches_the_first_step_as_the_starter_and_stores_the_runs_own_copy(env):
    run_id = _branches(env)
    assert _states(run_id) == {
        "first": "queued",
        "on_success": "waiting",
        "on_failure": "waiting",
        "either": "waiting",
    }
    (job,) = _jobs()
    assert job["workflow_run_id"] == run_id and job["workflow_step"] == "first"
    assert job["launched_by"] == OWNER and job["status"] == "queued" and job["credential_id"] == env["cred"]
    assert sorted(json.loads(job["host_ids"])) == sorted([env["h1"], env["h2"]])
    # The copy the later steps launch from: the hosts as resolved now, and the credential.
    step = _steps(run_id)["on_failure"]
    assert sorted(step["host_ids"]) == sorted([env["h1"], env["h2"]]) and step["credential_id"] == env["cred"]
    assert step["spec"]["saved_job_id"] == env["check"] and step["spec"]["parameters"] == {"vlan": 10}
    assert sorted(_stored(run_id)["host_ids"]) == sorted([env["h1"], env["h2"]])


def test_a_success_fires_the_success_and_always_links_and_skips_the_failure_branch(env):
    run_id = _branches(env)
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    assert _states(run_id) == {
        "first": "success",
        "on_success": "queued",
        "on_failure": "skipped",
        "either": "queued",
    }
    assert _steps(run_id)["first"]["outputs"] == {
        "status": "success",
        "job_id": _job_id(run_id, "first"),
        "hosts_ok": 2,
        "hosts_failed": 0,
        "hosts_skipped": 0,
    }
    for key in ("on_success", "either"):
        _end(_job_id(run_id, key), "success", hosts_ok=2)
    _pass()
    run = _stored(run_id)
    assert run["state"] == "success" and run["finished_at"]
    assert len(_jobs()) == 3


def test_a_failure_fires_the_failure_and_always_links_and_skips_the_success_branch(env):
    run_id = _branches(env)
    _end(_job_id(run_id, "first"), "failed", hosts_failed=2)
    _pass()
    assert _states(run_id) == {
        "first": "failed",
        "on_success": "skipped",
        "on_failure": "queued",
        "either": "queued",
    }
    for key in ("on_failure", "either"):
        _end(_job_id(run_id, key), "success", hosts_ok=2)
    _pass()
    # The rollback succeeded, but the change is not in place.
    assert _stored(run_id)["state"] == "failed"
    assert len(_jobs()) == 3


def test_a_skip_spreads_to_the_steps_behind_it(env):
    run_id = _started(
        env,
        [_job(env, "pre_check"), _job(env, "change"), _job(env, "post_check"), _job(env, "rollback")],
        [
            _link("pre_check", "change"),
            _link("change", "post_check"),
            _link("post_check", "rollback", "failure"),
            _link("change", "rollback", "failure"),
        ],
    )
    _end(_job_id(run_id, "pre_check"), "failed", hosts_failed=2)
    _pass()
    assert _states(run_id) == {
        "pre_check": "failed",
        "change": "skipped",
        "post_check": "skipped",
        "rollback": "skipped",
    }
    assert _stored(run_id)["state"] == "failed" and len(_jobs()) == 1


# ── Parallel steps and the step that joins them ──────────────────────────────


def test_parallel_steps_start_together_and_a_join_waits_for_every_one_of_them(env):
    """A rollback fed by the failure of two parallel changes does not start
    while the second change still runs."""
    run_id = _started(
        env,
        [_job(env, "left"), _job(env, "right"), _job(env, "rollback")],
        [_link("left", "rollback", "failure"), _link("right", "rollback", "failure")],
    )
    assert _states(run_id) == {"left": "queued", "right": "queued", "rollback": "waiting"}
    assert len(_jobs()) == 2

    _end(_job_id(run_id, "left"), "failed", hosts_failed=2)
    _pass()
    _pass()
    assert _states(run_id) == {"left": "failed", "right": "queued", "rollback": "waiting"}
    assert len(_jobs()) == 2

    # The other side succeeds: one link fired, one died, and "any" is enough.
    _end(_job_id(run_id, "right"), "success", hosts_ok=2)
    _pass()
    assert _states(run_id) == {"left": "failed", "right": "success", "rollback": "queued"}
    assert len(_jobs()) == 3


@pytest.mark.parametrize(("right_ends", "join"), [("success", "queued"), ("failed", "skipped")])
def test_a_join_that_needs_all_runs_only_when_every_link_fired(env, right_ends, join):
    run_id = _started(
        env,
        [_job(env, "left"), _job(env, "right"), _job(env, "both", needs="all")],
        [_link("left", "both"), _link("right", "both")],
    )
    _end(_job_id(run_id, "left"), "success", hosts_ok=2)
    _pass()
    assert _states(run_id)["both"] == "waiting"
    _end(_job_id(run_id, "right"), right_ends)
    _pass()
    assert _states(run_id)["both"] == join
    assert len(_jobs()) == (3 if join == "queued" else 2)


# ── A job that reached only some hosts ───────────────────────────────────────


def test_a_partly_done_job_fails_its_step_unless_the_step_allows_it_and_shows_the_counts(env):
    run_id = _started(
        env,
        [
            _job(env, "strict"),
            _job(env, "after_strict_failed"),
            _job(env, "lenient", partial_ok=True),
            _job(env, "after_lenient_ok"),
        ],
        [_link("strict", "after_strict_failed", "failure"), _link("lenient", "after_lenient_ok")],
    )
    for key in ("strict", "lenient"):
        _end(_job_id(run_id, key), "partial", hosts_ok=1, hosts_failed=1)
    _pass()
    steps = _steps(run_id)
    assert steps["strict"]["state"] == "failed" and steps["lenient"]["state"] == "success"
    for key in ("strict", "lenient"):
        assert steps[key]["job_status"] == "partial" and steps[key]["reason"] == "partial"
        assert (steps[key]["hosts_ok"], steps[key]["hosts_failed"]) == (1, 1)
        assert steps[key]["outputs"]["hosts_failed"] == 1
    assert steps["after_strict_failed"]["state"] == "queued" and steps["after_lenient_ok"]["state"] == "queued"


# ── Values ───────────────────────────────────────────────────────────────────


def test_a_step_gets_the_runs_input_and_an_earlier_steps_output(env):
    wid = _workflow(
        env,
        [
            _job(env, "first", inputs={"vlan": {"from": "input", "name": "vlan_id"}}),
            _job(env, "second", inputs={"note": {"from": "step", "step": "first", "output": "status"}}),
        ],
        [_link("first", "second", "always")],
        inputs_schema=VLAN_INPUT,
    )
    r = _start(env, wid, inputs={"vlan_id": 1})
    assert r.status_code == 422 and "inputs.vlan_id" in r.json()["detail"]["fields"]
    assert _jobs() == []

    r = _start(env, wid, inputs={"vlan_id": 120})
    assert r.status_code == 201, r.text
    run_id = int(r.json()["id"])
    assert json.loads(_job_row(_job_id(run_id, "first"))["parameters"]) == {"vlan": 120}
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    # The stored value where nothing is bound, the output where it is.
    assert json.loads(_job_row(_job_id(run_id, "second"))["parameters"]) == {"vlan": 10, "note": "success"}


# ── Cancelling ───────────────────────────────────────────────────────────────


def test_cancelling_ends_the_job_and_starts_nothing_not_even_an_always_step(env):
    run_id = _branches(env)
    job_id = _job_id(run_id, "first")
    assert _run(db.start_job(job_id))
    rev = _stored(run_id)["state_rev"]

    r = env["owner"].post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev})
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["state"] == "cancelled" and view["cancelled_by"] == OWNER and view["can_cancel"] is False
    assert _job_row(job_id)["status"] == "cancelled"
    assert _states(run_id) == {
        "first": "cancelled",
        "on_success": "cancelled",
        "on_failure": "cancelled",
        "either": "cancelled",
    }
    # No rollback starts because someone pressed Cancel, now or at a later pass.
    _pass()
    assert len(_jobs()) == 1 and _stored(run_id)["state"] == "cancelled"

    # The run has ended: a second cancel is told so and changes nothing.
    r = env["owner"].post(f"{RUNS}/{run_id}/cancel", json={"state_rev": view["state_rev"]})
    assert r.status_code == 409 and r.json()["detail"]["run"]["state"] == "cancelled"


def test_a_cancel_made_from_an_old_view_of_the_run_is_refused(env):
    run_id = _branches(env)
    rev = _stored(run_id)["state_rev"]
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    r = env["owner"].post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev})
    assert r.status_code == 409
    assert _stored(run_id)["state"] == "running" and _states(run_id)["on_success"] == "queued"


def test_a_cancelled_job_cancels_the_whole_run_with_the_person_named(env):
    run_id = _branches(env)
    assert _run(db.cancel_job(_job_id(run_id, "first"), "we-mate"))
    _pass()
    run = _stored(run_id)
    assert run["state"] == "cancelled" and run["reason"] == "job_cancelled" and run["cancelled_by"] == "we-mate"
    assert set(_states(run_id).values()) == {"cancelled"} and len(_jobs()) == 1


def test_a_job_made_just_before_a_cancel_cannot_start_after_it(env):
    run_id = _branches(env)
    job = _job_row(_job_id(run_id, "first"))
    assert _run(job_schedule_guard.scheduled_start_refusal(job, [])) == ""
    # The cancel is stored; this server stops before it cancels the job.
    assert _run(db.cancel_workflow_run(run_id, cancelled_by=OWNER))
    assert "cancelled" in _run(job_schedule_guard.scheduled_start_refusal(job, []))
    # The next pass, on any server, cancels the job and closes the run.
    _pass()
    _pass()
    assert _job_row(job["id"])["status"] == "cancelled" and _stored(run_id)["state"] == "cancelled"


# ── The time limit ───────────────────────────────────────────────────────────


def test_past_the_time_limit_a_running_job_finishes_and_nothing_else_starts(env, monkeypatch):
    run_id = _branches(env)
    job_id = _job_id(run_id, "first")
    assert _run(db.start_job(job_id))
    _clock(monkeypatch, days=2)
    _pass()
    run = _stored(run_id)
    assert run["state"] == "cancelling" and run["reason"] == "time_limit"
    assert _job_row(job_id)["status"] == "running"
    assert _states(run_id)["either"] == "cancelled"

    _end(job_id, "success", started=False, hosts_ok=2)
    _pass()
    run = _stored(run_id)
    assert run["state"] == "failed" and run["reason"] == "time_limit"
    assert _states(run_id)["first"] == "success" and len(_jobs()) == 1


def test_past_the_time_limit_a_job_that_has_not_started_is_cancelled(env, monkeypatch):
    run_id = _branches(env)
    job_id = _job_id(run_id, "first")
    _clock(monkeypatch, days=2)
    _pass()
    _pass()
    assert _job_row(job_id)["status"] == "cancelled"
    run = _stored(run_id)
    assert run["state"] == "failed" and run["reason"] == "time_limit" and len(_jobs()) == 1


# ── A restart ────────────────────────────────────────────────────────────────


def test_a_server_that_stops_before_the_commit_makes_no_job_and_the_next_pass_launches_once(env, monkeypatch):
    import routes.db.jobs as jobs_db

    real_insert = jobs_db.insert_job_row

    async def _dies_after_the_insert(conn, **fields):
        await real_insert(conn, **fields)
        raise RuntimeError("the server stopped")

    monkeypatch.setattr(jobs_db, "insert_job_row", _dies_after_the_insert)
    run_id = _branches(env)
    # The run is stored with every step waiting; neither the job nor a step change was kept.
    assert _jobs() == [] and set(_states(run_id).values()) == {"waiting"}
    assert _stored(run_id)["state"] == "running"

    monkeypatch.setattr(jobs_db, "insert_job_row", real_insert)
    _pass()
    _pass()
    assert _states(run_id)["first"] == "queued" and len(_jobs()) == 1


def test_after_a_restart_a_finished_step_is_not_run_again(env):
    from netcontrol.routes import jobs as jobs_module

    run_id = _branches(env)
    first = _job_id(run_id, "first")
    # The job ended, and the server stopped before any pass saw it.
    _end(first, "success", hosts_ok=2)

    # What a server does when it starts, then its passes.
    _run(jobs_module.reap_and_resume_jobs())
    _pass()
    assert _states(run_id)["first"] == "success" and _job_id(run_id, "first") == first
    assert _states(run_id)["on_success"] == "queued"
    _run(jobs_module.reap_and_resume_jobs())
    _pass()
    _pass()
    by_step = [job["workflow_step"] for job in _jobs()]
    assert sorted(by_step) == ["either", "first", "on_success"]
    assert _job_row(first)["status"] == "success"


def test_a_restart_while_a_job_ran_holds_the_run_until_a_person_chooses(env):
    from netcontrol.routes import jobs as jobs_module

    run_id = _branches(env)
    job_id = _job_id(run_id, "first")
    assert _run(db.start_job(job_id))

    _run(jobs_module.reap_and_resume_jobs())
    job = _job_row(job_id)
    assert job["status"] == "failed" and job["end_reason"] == "interrupted"
    _pass()
    _pass()
    # Neither the next step nor the rollback starts on its own.
    assert _states(run_id) == {
        "first": "interrupted",
        "on_success": "waiting",
        "on_failure": "waiting",
        "either": "waiting",
    }
    run = _stored(run_id)
    assert run["state"] == "held" and len(_jobs()) == 1

    view = env["owner"].get(f"{RUNS}/{run_id}").json()
    held = next(s for s in view["steps"] if s["key"] == "first")
    assert held["choices"] == ["failed", "succeeded"] and held["reason_text"]
    # "Try again" is for a step that did nothing; this job may have changed devices.
    r = env["owner"].post(
        f"{RUNS}/{run_id}/steps/first/resolve", json={"choice": "retry", "state_rev": run["state_rev"]}
    )
    assert r.status_code == 409 and len(_jobs()) == 1

    r = env["owner"].post(
        f"{RUNS}/{run_id}/steps/first/resolve", json={"choice": "succeeded", "state_rev": run["state_rev"]}
    )
    assert r.status_code == 200, r.text
    assert _states(run_id) == {
        "first": "success",
        "on_success": "queued",
        "on_failure": "skipped",
        "either": "queued",
    }
    assert _stored(run_id)["state"] == "running" and _steps(run_id)["first"]["decided_by"] == OWNER


def test_a_job_the_queue_refused_blocks_its_step_and_try_again_launches_a_new_job(env):
    from netcontrol.routes import jobs as jobs_module

    run_id = _branches(env)
    refused = _job_id(run_id, "first")
    _run(jobs_module._fail_queued_job(refused, "Not started: refused in a test."))
    assert _job_row(refused)["end_reason"] == "not_started"
    _pass()
    # It did nothing, so its failure link does not fire: no rollback.
    assert _states(run_id)["first"] == "blocked" and _states(run_id)["on_failure"] == "waiting"
    run = _stored(run_id)
    assert run["state"] == "held" and len(_jobs()) == 1

    r = env["owner"].post(
        f"{RUNS}/{run_id}/steps/first/resolve", json={"choice": "retry", "state_rev": run["state_rev"]}
    )
    assert r.status_code == 200, r.text
    step = _steps(run_id)["first"]
    assert step["state"] == "queued" and step["attempt"] == 2 and step["job_id"] != refused
    # The earlier job stays in the job list.
    assert _job_row(refused)["status"] == "failed" and len(_jobs()) == 2
    assert _stored(run_id)["state"] == "running"


def test_a_step_whose_host_was_deleted_is_blocked_and_never_runs_on_fewer_hosts(env):
    run_id = _started(env, [_job(env, "first"), _job(env, "second")], [_link("first", "second")])
    _run(db.remove_host(env["h2"]))
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    step = _steps(run_id)["second"]
    assert step["state"] == "blocked" and step["reason"] == "hosts_missing" and step["job_id"] is None
    assert _stored(run_id)["state"] == "held" and len(_jobs()) == 1


def test_a_starter_who_was_disabled_blocks_the_next_step(env):
    run_id = _started(env, [_job(env, "first"), _job(env, "second")], [_link("first", "second")])
    _run(db.update_user_admin(env["owner_id"], disabled=True))
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    step = _steps(run_id)["second"]
    assert step["state"] == "blocked" and step["reason"] == "owner_disabled"
    assert _stored(run_id)["state"] == "held" and len(_jobs()) == 1


# ── Two servers on one database ──────────────────────────────────────────────


def test_two_servers_start_each_step_once(env):
    run_id = _branches(env)
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)

    async def _both():
        return await asyncio.gather(engine.workflow_pass(), engine.workflow_pass(), engine.workflow_pass())

    _run(_both())
    _pass()
    by_step = sorted(job["workflow_step"] for job in _jobs())
    assert by_step == ["either", "first", "on_success"]
    assert _states(run_id)["on_success"] == "queued" and _states(run_id)["either"] == "queued"


def test_a_server_that_prepared_from_an_old_view_stores_nothing(env):
    run_id = _branches(env)
    rev = _stored(run_id)["state_rev"]
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    moved = _stored(run_id)
    assert moved["state_rev"] > rev

    # The other server read the run before that pass and decides now.
    plan = {
        "steps": {"on_failure": {"expect": "waiting", "set": {"state": "queued"}, "job": None}},
        "run": {"state": "running", "reason": ""},
    }
    assert _run(db.apply_workflow_run_plan(run_id, rev, plan)) == {"result": "stale"}
    assert _states(run_id)["on_failure"] == "skipped" and _stored(run_id)["state_rev"] == moved["state_rev"]
    # At the current revision a step that is no longer in the state it was read in undoes the whole decision.
    plan["steps"]["either"] = {"expect": "queued", "set": {"state": "failed"}, "job": None}
    assert _run(db.apply_workflow_run_plan(run_id, moved["state_rev"], plan)) == {"result": "stale"}
    assert _states(run_id)["either"] == "queued" and _stored(run_id)["state_rev"] == moved["state_rev"]


def test_a_pass_that_changes_nothing_leaves_the_revision_a_page_holds(env):
    run_id = _branches(env)
    rev = _stored(run_id)["state_rev"]
    assert _pass() == []
    assert _stored(run_id)["state_rev"] == rev


def test_a_run_started_by_a_newer_plexus_is_left_untouched(env):
    run_id = _branches(env)

    async def _newer():
        conn = await db.get_db()
        try:
            await conn.execute(
                "UPDATE workflow_runs SET graph_json = REPLACE(graph_json, '\"format\":1', '\"format\":2') WHERE id = ?",
                (run_id,),
            )
            await conn.commit()
        finally:
            await conn.close()

    _run(_newer())
    before = _stored(run_id)
    assert before["graph"]["format"] == 2
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    assert _stored(run_id) == before and _states(run_id)["first"] == "queued" and len(_jobs()) == 1


# ── Who may start, see and cancel ────────────────────────────────────────────


def test_a_start_is_refused_whole_and_stores_nothing(env):
    wid = _workflow(env, [_job(env, "change", "change")], [])

    # A step commits: the starter must confirm it.
    r = _start(env, wid, commit_confirmed=False)
    assert r.status_code == 422 and r.json()["detail"]["commit_steps"] == ["change"]
    # No credential of the starter's own for the step.
    r = env["owner"].post(f"{API}/{wid}/start", json={"version": 1, "commit_confirmed": True})
    assert r.status_code == 422 and [e["code"] for e in r.json()["detail"]["steps"]] == ["credential"]
    # Not the version the starter was shown.
    r = _start(env, wid, version=2)
    assert r.status_code == 409 and r.json()["detail"]["workflow"]["version"] == 1
    assert _jobs() == [] and _run(db.list_workflow_runs()) == []

    assert _start(env, wid).status_code == 201
    # One run at a time, also for another person.
    r = _start(env, wid)
    assert r.status_code == 409 and "one run at a time" in r.json()["error"]["message"]
    assert len(_run(db.list_workflow_runs())) == 1 and len(_jobs()) == 1


def test_an_approval_step_waits_and_fails_at_its_deadline(env, monkeypatch):
    """The engine's side of an approval step, on a run stored without the
    start route: it waits, and its failure link fires when nobody answers."""
    wid = _workflow(
        env,
        [
            {"key": "approve", "name": "Approve", "kind": "approval", "timeout_minutes": 30},
            _job(env, "on_no"),
        ],
        [_link("approve", "on_no", "failure")],
    )
    run_id = _run(db.create_workflow_run(wid, started_by_id=env["owner_id"], started_by=OWNER))
    _pass()
    step = _steps(run_id)["approve"]
    assert step["state"] == "awaiting_approval" and step["deadline_utc"]
    _clock(monkeypatch, minutes=31)
    _pass()
    steps = _steps(run_id)
    assert steps["approve"]["state"] == "failed" and steps["approve"]["reason"] == "timed_out"
    # The step behind it has no copy to launch from in this hand-made run.
    assert steps["on_no"]["state"] == "blocked" and steps["on_no"]["reason"] == "spec_missing"


def test_only_the_starter_or_an_admin_acts_on_a_run_and_others_see_it_by_the_workflows_sharing(env):
    shared = _workflow(env, [_job(env, "first")], [], visibility="everyone", name="Shared")
    r = _start(env, shared)
    assert r.status_code == 201, r.text
    run_id = int(r.json()["id"])
    rev = _stored(run_id)["state_rev"]

    # Someone the workflow is shared with sees the run and cannot act on it.
    mate = env["mate"]
    seen = mate.get(f"{RUNS}/{run_id}")
    assert seen.status_code == 200 and seen.json()["can_cancel"] is False
    assert [run["id"] for run in mate.get(RUNS).json()] == [run_id]
    assert mate.post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev}).status_code == 403
    r = mate.post(f"{RUNS}/{run_id}/steps/first/resolve", json={"choice": "failed", "state_rev": rev})
    assert r.status_code == 403
    # Someone whose scope holds none of the run's hosts gets the unknown-id answer.
    edge = env["edge_only"]
    assert edge.get(f"{RUNS}/{run_id}").status_code == 404 and edge.get(RUNS).json() == []
    assert edge.post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev}).status_code == 404
    assert _stored(run_id)["state"] == "running" and _job_row(_job_id(run_id, "first"))["status"] == "queued"

    # A run of a workflow that is not shared: only its starter and admins.
    private = _workflow(env, [_job(env, "first")], [], name="Private")
    r = _start(env, private)
    assert r.status_code == 201, r.text
    hidden = int(r.json()["id"])
    assert mate.get(f"{RUNS}/{hidden}").status_code == 404
    assert [run["id"] for run in mate.get(RUNS).json()] == [run_id]
    assert mate.post(f"{RUNS}/{hidden}/cancel", json={"state_rev": 0}).status_code == 404
    assert mate.post(f"{API}/{private}/start", json={"version": 1}).status_code == 404

    # An admin cancels another person's run.
    r = env["admin"].post(f"{RUNS}/{hidden}/cancel", json={"state_rev": _stored(hidden)["state_rev"]})
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert _stored(run_id)["state"] == "running"


def test_a_job_no_run_made_ends_as_before_and_is_not_held_to_a_run(env):
    """Jobs from before workflows have no run and an empty end reason."""

    async def _plain():
        job_id = await db.create_job(env["echo"], env["g1"], env["cred"], None, True, OWNER)
        assert await db.start_job(job_id)
        assert await db.finish_job(job_id, "failed", hosts_failed=1)
        return job_id

    job = _job_row(_run(_plain()))
    assert job["workflow_run_id"] is None and job["end_reason"] == ""
    assert _run(job_schedule_guard.scheduled_start_refusal(job, [])) == ""


# ── Approval steps ───────────────────────────────────────────────────────────

APPROVE = ["jobs", "jobs.approve"]
APPROVER = "we-approver"
BOSS = "we-boss"
NOTE = "Read the pre-check before you answer"
HOOK = "we-hook"


def _approval(key: str = "approve", **extra) -> dict:
    return {"key": key, "name": "Approve change", "kind": "approval", "timeout_minutes": 30, "note": NOTE, **extra}


def _user_id(username: str) -> int:
    return int(_run(db.get_user_by_username(username))["id"])


def _approver(env, username: str = APPROVER, **scope):
    """A second person who may approve: ``jobs.approve`` and no ``jobs.write``."""
    if username not in env:
        env[username] = user_client(env["admin"], username, features=APPROVE, **scope)
    return env[username]


def _access_group(env, username: str) -> int:
    """The access group ``user_client`` made for ``username``."""
    groups = env["admin"].get("/api/admin/access-groups").json()
    return next(int(g["id"]) for g in groups if g["name"] == f"{username} access")


def _boss(env):
    """Someone who may start and approve, with a credential of their own."""
    if "boss" not in env:
        env["boss"] = user_client(env["admin"], BOSS, features=[*WRITE, "jobs.approve"])
        env["boss_cred"] = _run(db.create_credential("we-boss-cred", "dev", encrypt("pw"), owner_id=_user_id(BOSS)))
    return env["boss"]


def _waiting(env, client: str = "owner", step: dict | None = None, **fields) -> int:
    """A run whose first step is an approval that waits, with a step behind
    its yes (``change``) and one behind its no (``on_no``): the run's id."""
    wid = _workflow(
        env,
        [step or _approval(), _job(env, "change"), _job(env, "on_no")],
        [_link("approve", "change"), _link("approve", "on_no", "failure")],
        **fields,
    )
    body = {"credential_id": env["boss_cred"]} if client == "boss" else {}
    r = _start(env, wid, client, **body)
    assert r.status_code == 201, r.text
    run_id = int(r.json()["id"])
    # It waits from the start: nothing behind it is launched.
    assert _states(run_id) == {"approve": "awaiting_approval", "change": "waiting", "on_no": "waiting"}
    assert all(job["workflow_run_id"] != run_id for job in _jobs())
    return run_id


def _answer(client, run_id: int, verb: str = "approve", key: str = "approve", **body):
    """Approve or deny from the view of the run as it is now."""
    body.setdefault("state_rev", _stored(run_id)["state_rev"])
    return client.post(f"{RUNS}/{run_id}/steps/{key}/{verb}", json=body)


def _shown(view: dict, key: str = "approve") -> dict:
    return next(step for step in view["steps"] if step["key"] == key)


def test_an_approved_step_lets_the_run_go_on_and_keeps_who_decided(env):
    run_id = _waiting(env)
    approver = _approver(env)

    # What the approver is asked: the run, the note, the deadline and what follows each answer.
    (item,) = approver.get(f"{RUNS}/approvals").json()
    assert item["run_id"] == run_id and item["step"] == "approve" and item["step_name"] == "Approve change"
    assert item["note"] == NOTE and item["started_by"] == OWNER and item["deadline_utc"] and item["host_count"] == 2
    assert [(f["step"], f["on"]) for f in item["follows"]] == [("change", "success"), ("on_no", "failure")]
    # The workflow is not shared with them; the step they are asked about lets them read its run.
    seen = approver.get(f"{RUNS}/{run_id}")
    assert seen.status_code == 200 and _shown(seen.json())["can_decide"] is True
    own = env["owner"].get(f"{RUNS}/{run_id}").json()
    assert _shown(own)["can_decide"] is False and _shown(own)["note"] == NOTE

    r = _answer(approver, run_id, comment="  the pre-check is clean ")
    assert r.status_code == 200, r.text
    step = _shown(r.json())
    assert step["state"] == "success" and step["decided_by"] == APPROVER and step["decided_at"]
    assert step["comment"] == "the pre-check is clean" and step["outputs"] == {"status": "approved"}
    assert step["can_decide"] is False
    assert _states(run_id) == {"approve": "success", "change": "queued", "on_no": "skipped"}
    stored = _steps(run_id)["approve"]
    assert stored["decided_by_id"] == _user_id(APPROVER) and stored["reason"] == "approved"
    assert _job_row(_job_id(run_id, "change"))["launched_by"] == OWNER

    # It is decided once: a second answer changes nothing. The owner, who sees the run, is shown it as it is.
    assert approver.get(f"{RUNS}/approvals").json() == []
    r = env["admin"].post(f"{RUNS}/{run_id}/steps/approve/deny", json={"state_rev": 0})
    assert r.status_code == 409 and _shown(r.json()["detail"]["run"])["state"] == "success"
    assert _steps(run_id)["approve"]["reason"] == "approved" and len(_jobs()) == 1


def test_an_approver_reads_a_run_they_do_not_see_only_while_its_step_waits(env):
    """The workflow is private: an approver's only way to its run is a step
    that waits. A refused answer never hands them the run."""
    run_id = _waiting(env)
    approver = _approver(env)
    other = _approver(env, "we-second-approver")

    # While it waits, a stale view gets the run as it is.
    r = _answer(other, run_id, state_rev=999)
    assert r.status_code == 409 and _shown(r.json()["detail"]["run"])["state"] == "awaiting_approval"
    assert _answer(approver, run_id).status_code == 200

    # Decided: for everyone who does not see the workflow the run is unknown again, whatever they send.
    for client in (other, approver):
        for verb in ("approve", "deny"):
            for rev in (0, _stored(run_id)["state_rev"]):
                r = _answer(client, run_id, verb, state_rev=rev)
                assert r.status_code == 404 and r.json()["error"]["message"] == "Workflow run not found", r.text
        assert client.get(f"{RUNS}/{run_id}").status_code == 404
    assert _steps(run_id)["approve"]["decided_by"] == APPROVER and len(_jobs()) == 1

    # The same for a run that was cancelled, and for one that ended.
    cancelled = _waiting(env, name="Stopped")
    rev = _stored(cancelled)["state_rev"]
    assert env["owner"].post(f"{RUNS}/{cancelled}/cancel", json={"state_rev": rev}).status_code == 200
    assert _stored(cancelled)["state"] == "cancelled"
    for rev in (0, rev, _stored(cancelled)["state_rev"]):
        assert _answer(other, cancelled, state_rev=rev).status_code == 404
    assert _steps(cancelled)["approve"]["decided_by"] == ""

    # And for a step the links have not reached yet.
    wid = _workflow(
        env, [_job(env, "first"), _approval(), _job(env, "change")], [_link("first", "approve")], name="Later"
    )
    r = _start(env, wid)
    assert r.status_code == 201, r.text
    later = int(r.json()["id"])
    assert _states(later)["approve"] == "waiting"
    assert _answer(other, later).status_code == 404
    assert _states(later)["approve"] == "waiting"


def test_a_denied_step_fires_its_failure_link_and_does_not_cancel_the_run(env):
    run_id = _waiting(env)
    r = _answer(_approver(env), run_id, "deny", comment="not during the freeze")
    assert r.status_code == 200, r.text
    step = _shown(r.json())
    assert step["state"] == "failed" and step["reason"] == "denied" and step["outputs"] == {"status": "denied"}
    assert step["decided_by"] == APPROVER and step["comment"] == "not during the freeze"
    # The "no" is a branch of the graph: its step runs, the step behind the "yes" never does.
    assert _states(run_id) == {"approve": "failed", "change": "skipped", "on_no": "queued"}
    assert _stored(run_id)["state"] == "running"
    assert [job["workflow_step"] for job in _jobs()] == ["on_no"]

    _end(_job_id(run_id, "on_no"), "success", hosts_ok=2)
    _pass()
    run = _stored(run_id)
    assert run["state"] == "failed" and run["cancelled_by"] in (None, "")


def test_a_step_nobody_answers_times_out_onto_its_failure_link_and_a_late_answer_is_refused(env, monkeypatch):
    run_id = _waiting(env)
    approver = _approver(env)
    rev = _stored(run_id)["state_rev"]

    # Past the step's time limit, before any pass has looked: the answer comes too late.
    # The step is closed then and there; the approver, who does not see the workflow, no longer reads the run.
    _clock(monkeypatch, minutes=31)
    r = _answer(approver, run_id, state_rev=rev)
    assert r.status_code == 404, r.text
    step = _shown(env["owner"].get(f"{RUNS}/{run_id}").json())
    assert step["state"] == "failed" and step["reason"] == "timed_out" and step["decided_by"] == ""
    assert step["outputs"] == {"status": "timed_out"}
    assert _states(run_id) == {"approve": "failed", "change": "skipped", "on_no": "queued"}
    _pass()
    assert _answer(approver, run_id).status_code == 404
    # Someone who sees the run is told it has moved on.
    r = env["admin"].post(f"{RUNS}/{run_id}/steps/approve/approve", json={"state_rev": _stored(run_id)["state_rev"]})
    assert r.status_code == 409 and _shown(r.json()["detail"]["run"])["reason"] == "timed_out"
    assert _steps(run_id)["approve"]["reason"] == "timed_out"
    assert [job["workflow_step"] for job in _jobs()] == ["on_no"]
    assert approver.get(f"{RUNS}/approvals").json() == []


def test_the_person_who_started_the_run_cannot_decide_its_approval_step(env):
    boss = _boss(env)
    run_id = _waiting(env, "boss", visibility="everyone")

    # They hold the right to approve, and still may not answer their own run.
    for verb in ("approve", "deny"):
        r = _answer(boss, run_id, verb)
        assert r.status_code == 403 and "four-eyes" in r.json()["error"]["message"], r.text
    assert boss.get(f"{RUNS}/approvals").json() == []
    assert _shown(boss.get(f"{RUNS}/{run_id}").json())["can_decide"] is False
    # Someone who sees the run without the right to approve is refused too.
    assert _answer(env["mate"], run_id).status_code == 403
    assert env["mate"].get(f"{RUNS}/approvals").status_code == 403
    step = _steps(run_id)["approve"]
    assert step["state"] == "awaiting_approval" and step["decided_by"] == "" and _jobs() == []
    assert _stored(run_id)["state"] == "running"

    # A second person decides it; the job behind it still runs as the starter.
    assert _answer(_approver(env), run_id).status_code == 200
    assert _job_row(_job_id(run_id, "change"))["launched_by"] == BOSS


def test_only_the_steps_access_groups_and_writers_of_every_host_decide_it(env):
    approver = _approver(env)
    run_id = _waiting(
        env, step=_approval(access_group_ids=[_access_group(env, APPROVER)]), visibility="everyone", name="Guarded"
    )

    # Not in a group the step names: the right to approve is not enough, for an admin too.
    outsider = _approver(env, "we-outsider")
    assert _answer(outsider, run_id).status_code == 403 and outsider.get(f"{RUNS}/approvals").json() == []
    assert _answer(env["admin"], run_id).status_code == 403
    assert _steps(run_id)["approve"]["state"] == "awaiting_approval"
    assert [item["run_id"] for item in approver.get(f"{RUNS}/approvals").json()] == [run_id]

    # A step that names no group: every host of the run must be writable by the approver.
    open_run = _waiting(env, visibility="everyone", name="Open")
    reader = _approver(env, "we-reader", read_groups=[env["g1"]])
    r = _answer(reader, open_run)
    assert r.status_code == 403 and "write access" in r.json()["error"]["message"]
    # Someone whose scope holds none of its hosts gets the unknown-id answer.
    elsewhere = _approver(env, "we-elsewhere", write_groups=[env["g2"]])
    assert _answer(elsewhere, open_run).status_code == 404
    assert reader.get(f"{RUNS}/approvals").json() == [] and elsewhere.get(f"{RUNS}/approvals").json() == []
    assert _steps(open_run)["approve"]["state"] == "awaiting_approval"
    writer = _approver(env, "we-writer", write_groups=[env["g1"]])
    assert _answer(writer, open_run).status_code == 200
    assert _steps(open_run)["approve"]["decided_by"] == "we-writer"

    assert _answer(approver, run_id).status_code == 200
    assert _steps(run_id)["approve"]["decided_by"] == APPROVER
    # Not an approval step, or no step at all.
    assert _answer(approver, run_id, key="change").status_code == 404
    assert _answer(approver, run_id, key="nope").status_code == 404


def test_a_restart_while_an_approval_step_waits_keeps_it_waiting_with_its_deadline(env, monkeypatch):
    from netcontrol.routes import jobs as jobs_module

    run_id = _waiting(env)
    before = _steps(run_id)["approve"]
    rev = _stored(run_id)["state_rev"]

    # What a server does when it starts, then its passes: nothing in memory held the wait.
    _run(jobs_module.reap_and_resume_jobs())
    _pass()
    _pass()
    after = _steps(run_id)["approve"]
    assert after["state"] == "awaiting_approval" and after["deadline_utc"] == before["deadline_utc"]
    assert _stored(run_id)["state"] == "running" and _stored(run_id)["state_rev"] == rev and _jobs() == []
    # The view a person held before the restart still answers.
    r = _answer(_approver(env), run_id, state_rev=rev)
    assert r.status_code == 200, r.text
    assert _states(run_id) == {"approve": "success", "change": "queued", "on_no": "skipped"}

    # A deadline that passed while the server was down ends the step at the first pass.
    late = _waiting(env, name="Late")
    _clock(monkeypatch, minutes=31)
    _run(jobs_module.reap_and_resume_jobs())
    _pass()
    step = _steps(late)["approve"]
    assert step["state"] == "failed" and step["reason"] == "timed_out"
    assert _states(late)["on_no"] == "queued" and _states(late)["change"] == "skipped"


def test_a_cancel_and_an_answer_that_meet_keep_one_of_them(env):
    run_id = _waiting(env)
    approver = _approver(env)
    rev = _stored(run_id)["state_rev"]
    assert env["owner"].post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev}).status_code == 200
    # The approver's page still showed the wait. They do not see the workflow, so the run is unknown now.
    r = _answer(approver, run_id, state_rev=rev)
    assert r.status_code == 404
    step = _steps(run_id)["approve"]
    assert step["state"] == "cancelled" and step["decided_by"] == ""
    assert _stored(run_id)["state"] == "cancelled" and _jobs() == []

    # The other way round: the answer was first, and the cancel came from an old view.
    other = _waiting(env, name="Other")
    rev = _stored(other)["state_rev"]
    assert _answer(approver, other, state_rev=rev).status_code == 200
    r = env["owner"].post(f"{RUNS}/{other}/cancel", json={"state_rev": rev})
    assert r.status_code == 409 and _shown(r.json()["detail"]["run"])["decided_by"] == APPROVER
    assert _stored(other)["state"] == "running" and _states(other)["change"] == "queued"


def test_a_job_whose_task_needs_approval_still_waits_for_its_own_after_the_step(env):
    async def _require_approval():
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE playbooks SET approval_required = 1 WHERE id = ?", (env["echo"],))
            await conn.commit()
        finally:
            await conn.close()

    _run(_require_approval())
    boss = _boss(env)
    run_id = _waiting(env, "boss", visibility="everyone")
    approver = _approver(env)
    assert _answer(approver, run_id).status_code == 200

    # The approval step did not stand in for the task's own approval.
    job_id = _job_id(run_id, "change")
    assert _job_row(job_id)["status"] == db.JOB_PENDING_APPROVAL
    # Four-eyes holds there as before: the starter launched the job.
    r = boss.post(f"/api/jobs/{job_id}/approve", json={"comment": ""})
    assert r.status_code == 403 and "four-eyes" in r.json()["error"]["message"]
    assert _job_row(job_id)["status"] == db.JOB_PENDING_APPROVAL
    _pass()
    assert _states(run_id)["change"] == "queued"
    r = approver.post(f"/api/jobs/{job_id}/approve", json={"comment": ""})
    assert r.status_code == 200, r.text
    assert _job_row(job_id)["status"] == "queued" and _job_row(job_id)["approved_by"] == APPROVER


def _channels(monkeypatch, *ids: str) -> None:
    """Configure webhook channels with these ids. No sender runs for them:
    what is queued stays in the outbox for the test to read."""
    import netcontrol.routes.state as state

    configs = [
        nc.sanitize_channel(
            {"id": cid, "name": f"NOC {cid}", "type": "webhook", "webhook_url": "https://example.com/h"}
        )
        for cid in ids
    ]
    assert all(configs)
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", configs)


def _queued(channel_id: str = HOOK) -> list[dict]:
    rows = _run(_rows("SELECT payload FROM notification_outbox WHERE channel_id = ? ORDER BY id", (channel_id,)))
    return [json.loads(row["payload"]) for row in rows]


def test_a_waiting_approval_step_tells_the_workflows_channels_once(env, monkeypatch):
    _channels(monkeypatch, HOOK, "we-other")
    run_id = _waiting(env, notify_channel_ids=[HOOK])
    _pass()
    (notice,) = _queued()
    assert notice["event"] == "workflow_approval" and notice["run_id"] == run_id
    assert notice["workflow_name"] == "Rollout" and notice["step_key"] == "approve"
    assert notice["step_name"] == "Approve change" and notice["note"] == NOTE and notice["started_by"] == OWNER
    assert notice["deadline_utc"] == _steps(run_id)["approve"]["deadline_utc"]
    assert notice["approvals_url"] == "/approvals" and "waits for approval" in notice["message"]
    assert nc.alert_summary(notice) == "[Plexus][WARNING] Workflow Rollout: Approve change waits for approval"
    # Only the channels the workflow names, and once: later passes and a second server add nothing.
    assert _queued("we-other") == []
    _pass()
    _run(engine.workflow_notices.approval_notice_pass())
    assert len(_queued()) == 1

    # A workflow that names no channel owes none, and its step is not looked at again.
    quiet = _waiting(env, name="Quiet")
    _pass()
    assert len(_queued()) == 1 and _steps(quiet)["approve"]["notified_at"]
