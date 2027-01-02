"""The engine that moves a workflow run from step to step
(``netcontrol/workflow_engine.py``, ``netcontrol/routes/workflow_runs.py``).

Each branch (success, failure, always), parallel steps and the step that
joins them, a job that reached only some hosts, cancelling, the time limit
and a restart at each point: before the first launch, before a commit,
after a job ended and while a job ran. Two servers on one database make
one job per step. Then who may start, see and cancel a run, and approval
steps: approve, deny, the time limit, who may decide (never the person who
started the run), a restart while one waits and the notice that one waits.
Last, the three ways a run starts (by hand, by a schedule, from chat), each
refused when the person it runs as may not start it, and the notice of how
a run ended: one about the whole run, never one per step.

Each pass is called directly; the app's own loops are replaced by ones that
do nothing, so no pass runs behind a test's back. Nothing is sent to a
device: the job queue is not kicked, and a job is moved through its
statuses in the database.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import job_schedule_dispatch as dispatch, job_schedule_guard, workflow_engine as engine
from netcontrol.chatops import commands as chat_commands, dispatcher as chat
from netcontrol.routes import jobs as jobs_module, notification_channels as nc
from routes.crypto import encrypt
from routes.database import rows_to_list
from routes.runner import BasePlaybook, LogEvent, register_playbook
from starlette.testclient import TestClient

from mcp_helpers import admin_client, user_client
from pg_raw import connect as pg_connect
from routes import runner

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

    outputs_schema = [
        {"name": "new_vlan", "type": "integer", "label": "New VLAN"},
        {"name": "ticket", "type": "string", "label": "Ticket"},
    ]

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


@pytest.mark.parametrize("limit", ["workflow", "total"])
def test_two_simultaneous_starts_only_store_one_run_in_the_last_slot(env, limit):
    wid = _workflow(env, [_job(env, "check")], [], exclusive=False)
    for _ in range(4):
        assert _start(env, wid).status_code == 201
    other = wid
    if limit == "total":
        other = _workflow(env, [_job(env, "check")], [], name="Other", exclusive=False)
        # Held runs still count after their workflows have been deleted.
        _run(_write("INSERT INTO workflow_runs (state) SELECT 'held' FROM generate_series(1, 45)"))
    before = {row["id"] for row in _workflow_runs() if row["state"] in db.WORKFLOW_RUN_OPEN_STATES}
    assert len(before) == (4 if limit == "workflow" else 49)

    async def race():
        gate = await pg_connect()
        try:
            async with gate.transaction():
                # Allow counts but hold back inserts until both requests are
                # waiting. Without the fix both have already counted by then.
                await gate.execute("LOCK TABLE workflow_runs IN SHARE MODE")
                starts = asyncio.gather(asyncio.to_thread(_start, env, wid), asyncio.to_thread(_start, env, other))
                async with asyncio.timeout(10):
                    while True:
                        waits = await gate.fetch(
                            "SELECT pid, pg_blocking_pids(pid) AS blockers FROM pg_locks WHERE NOT granted"
                        )
                        direct = {r["pid"] for r in waits if gate.get_server_pid() in r["blockers"]}
                        # Either both wait on the gate, or the second waits on the first.
                        if len(direct) == 2 or any(direct.intersection(r["blockers"]) for r in waits):
                            break
                        await asyncio.sleep(0.01)
            return await starts
        finally:
            await gate.close()

    created, refused = sorted(_run(race()), key=lambda response: response.status_code)
    assert (created.status_code, refused.status_code) == (201, 409), (created.text, refused.text)
    expected = "5 runs of this workflow" if limit == "workflow" else "50 workflow runs"
    assert expected in refused.json()["error"]["message"]
    assert created.json()["id"] not in before
    assert {row["id"] for row in _workflow_runs()} == before | {created.json()["id"]}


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


def test_run_limit_counts_only_runs_the_caller_can_see(env):
    edge_host = _run(db.add_host(env["g2"], "we-edge1", "192.0.2.73", address_confirmed=True))
    shared = _workflow(env, [_job(env, "first")], [], visibility="everyone", exclusive=False)
    private = _workflow(env, [_job(env, "first")], [], name="Private")

    def run_for(workflow_id, *hosts):
        return _run(
            db.create_workflow_run(
                workflow_id,
                started_by_id=env["owner_id"],
                started_by=OWNER,
                steps=[{"step_key": "first", "kind": "job", "host_ids": hosts}],
            )
        )

    visible = run_for(shared, edge_host)
    mixed = run_for(shared, edge_host, env["h1"])
    hidden = run_for(private, edge_host)
    # Two newer runs exceed the limit: one has an unreadable host, one is private.
    response = env["edge_only"].get(f"{RUNS}?limit=1")
    assert response.status_code == 200, response.text
    assert [run["id"] for run in response.json()] == [visible]
    assert [run["id"] for run in env["mate"].get(f"{RUNS}?workflow_id={shared}&limit=1").json()] == [mixed]
    assert [run["id"] for run in env["owner"].get(f"{RUNS}?limit=1").json()] == [hidden]


def test_a_shared_run_shows_only_saved_jobs_the_viewer_can_still_use(env):
    run_id = _started(
        env,
        [_job(env, "first"), _job(env, "second", "change")],
        [_link("first", "second")],
        visibility="everyone",
    )
    url = f"{RUNS}/{run_id}"
    mate, owner = env["mate"], env["owner"]
    assert _shown(mate.get(url).json(), "second")["saved_job_name"] == "Add VLAN"

    # The run keeps its original copy, but the owner stops sharing one job.
    saved = f"{SAVED}/{env['change']}"
    edit = {
        "version": 1,
        "name": "Private change",
        "playbook_id": env["echo"],
        "inventory_group_id": env["g1"],
        "inputs": {"vlan": 10},
        "commit": True,
        "visibility": "private",
    }
    updated = owner.put(saved, json=edit)
    assert updated.status_code == 200, updated.text
    assert mate.get(saved).status_code == 404
    response = mate.get(url)
    assert response.status_code == 200, response.text
    view = response.json()
    assert _shown(view, "second")["state"] == "waiting"
    assert _shown(view, "second")["saved_job_name"] == ""
    assert _shown(view, "second").get("saved_job_id") is None
    assert "Add VLAN" not in response.text and "Private change" not in response.text
    assert _shown(view["graph"], "second")["saved_job_id"] is None
    assert _shown(view, "first")["saved_job_name"] == "Check VLAN"
    assert _shown(view["graph"], "first")["saved_job_id"] == env["check"]
    workflow = mate.get(f"{API}/{view['workflow_id']}").json()
    assert _shown(workflow["graph"], "second")["saved_job_id"] is None

    own = owner.get(url).json()
    assert _shown(own, "second")["saved_job_name"] == "Add VLAN"
    assert _shown(own["graph"], "second")["saved_job_id"] == env["change"]
    assert owner.delete(saved).status_code == 200
    after = owner.get(url).json()
    assert _shown(after, "second")["saved_job_name"] == ""
    assert _shown(after["graph"], "second")["saved_job_id"] is None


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


def test_server_api_token_cannot_list_or_approve_waiting_steps(env, monkeypatch):
    import netcontrol.app as app_module

    run_id = _waiting(env)
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "workflow-test-token")
    with closing(TestClient(app_module.app, headers={"X-API-Token": app_module.APP_API_TOKEN})) as token:
        listed = token.get(f"{RUNS}/approvals")
        assert listed.status_code == 403 and "server API token" in listed.json()["error"]["message"], listed.text
        answer = _answer(token, run_id)
        assert answer.status_code == 403 and "server API token" in answer.json()["error"]["message"], answer.text

    step = _steps(run_id)["approve"]
    assert step["state"] == "awaiting_approval" and step["decided_by"] == "" and _jobs() == []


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


# ── Values and device lists handed from step to step ─────────────────────────

CRED_PASSWORD = "InventedDevicePass42"
VARIABLE_VALUE = "InventedVariableKey77"


def _handed(run_id: int, key: str = "first") -> dict:
    """What the step stored of its job's outputs."""
    return _steps(run_id)[key]["outputs"]


def _job_hosts(run_id: int, key: str) -> list[int]:
    return sorted(json.loads(_job_row(_job_id(run_id, key))["host_ids"]))


def _two_lists(env, link: str = "always") -> int:
    """A step, and one step for each of its device lists behind it."""
    return _started(
        env,
        [
            _job(env, "first"),
            _job(env, "on_ok", devices={"step": "first", "list": "ok"}),
            _job(env, "on_failed", devices={"step": "first", "list": "failed"}),
        ],
        [_link("first", "on_ok", link), _link("first", "on_failed", link)],
    )


def test_a_step_gets_a_value_the_task_of_an_earlier_step_declared(env):
    steps = [
        _job(env, "first"),
        _job(env, "second", inputs={"vlan": {"from": "step", "step": "first", "output": "new_vlan"}}),
    ]
    # A name the task does not declare is refused when the workflow is saved.
    undeclared = [steps[0], _job(env, "second", inputs={"vlan": {"from": "step", "step": "first", "output": "nope"}})]
    r = env["owner"].post(
        API,
        json={"name": "Undeclared", "graph": {"format": 1, "steps": undeclared, "links": [_link("first", "second")]}},
    )
    assert r.status_code == 422 and "does not give" in r.text

    run_id = _started(env, steps, [_link("first", "second")])
    _end(
        _job_id(run_id, "first"),
        "success",
        hosts_ok=2,
        outputs={"values": {"new_vlan": 300, "status": "forged", "job_id": 1}, "devices_ok": [], "devices_failed": []},
    )
    _pass()
    assert json.loads(_job_row(_job_id(run_id, "second"))["parameters"]) == {"vlan": 300}
    handed = _handed(run_id)
    # The value is kept on the step; a task's value never replaces a built-in one.
    assert handed["new_vlan"] == 300 and handed["status"] == "success"
    assert handed["job_id"] == _job_id(run_id, "first")
    view = env["owner"].get(f"{RUNS}/{run_id}").json()
    assert next(s for s in view["steps"] if s["key"] == "first")["outputs"]["new_vlan"] == 300


@pytest.mark.parametrize("value", ["not-a-number", 1, True, ["300"]])
def test_a_value_of_the_wrong_type_blocks_the_step_and_launches_nothing(env, value):
    """Checked like typed input: the VLAN input takes a whole number from 2
    to 4094."""
    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(env, "second", inputs={"vlan": {"from": "step", "step": "first", "output": "ticket"}}),
        ],
        [_link("first", "second")],
    )
    _end(_job_id(run_id, "first"), "success", hosts_ok=2, outputs={"values": {"ticket": value}})
    _pass()
    step = _steps(run_id)["second"]
    if isinstance(value, list):
        # Not a value at all: it is not kept, and the saved job's own value is used.
        assert "ticket" not in _handed(run_id)
        assert json.loads(_job_row(int(step["job_id"]))["parameters"]) == {"vlan": 10}
        return
    assert step["state"] == "blocked" and step["reason"] == "input_invalid" and step["job_id"] is None
    assert _stored(run_id)["state"] == "held" and len(_jobs()) == 1


def test_a_later_step_runs_only_on_the_devices_that_finished_or_only_on_the_ones_that_failed(env):
    run_id = _two_lists(env)
    _end(
        _job_id(run_id, "first"),
        "partial",
        hosts_ok=1,
        hosts_failed=1,
        outputs={"values": {}, "devices_ok": [env["h1"]], "devices_failed": [env["h2"]]},
    )
    _pass()
    assert _handed(run_id)["devices_ok"] == [env["h1"]] and _handed(run_id)["devices_failed"] == [env["h2"]]
    assert _job_hosts(run_id, "on_ok") == [env["h1"]]
    assert _job_hosts(run_id, "on_failed") == [env["h2"]]
    # The step keeps the hosts it was started for: a list narrows one launch.
    assert sorted(_steps(run_id)["on_ok"]["host_ids"]) == sorted([env["h1"], env["h2"]])


def test_a_list_never_adds_a_device_the_step_was_not_started_for(env):
    async def _outside():
        return await db.add_host(env["g2"], "we-edge1", "192.0.2.90", address_confirmed=True)

    outside = _run(_outside())
    run_id = _two_lists(env)
    _end(
        _job_id(run_id, "first"),
        "success",
        hosts_ok=2,
        outputs={"values": {}, "devices_ok": [env["h1"], outside], "devices_failed": []},
    )
    _pass()
    assert _job_hosts(run_id, "on_ok") == [env["h1"]]


def test_a_step_whose_list_is_empty_is_skipped_and_the_run_goes_on(env):
    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(env, "on_ok", devices={"step": "first", "list": "ok"}),
            _job(env, "on_failed", devices={"step": "first", "list": "failed"}),
            _job(env, "after_failed"),
        ],
        [_link("first", "on_ok"), _link("first", "on_failed"), _link("on_failed", "after_failed", "always")],
    )
    _end(
        _job_id(run_id, "first"),
        "success",
        hosts_ok=2,
        outputs={"values": {}, "devices_ok": [env["h1"], env["h2"]], "devices_failed": []},
    )
    _pass()
    step = _steps(run_id)["on_failed"]
    assert step["state"] == "skipped" and step["reason"] == "no_devices" and step["job_id"] is None
    assert _job_hosts(run_id, "on_ok") == sorted([env["h1"], env["h2"]])
    assert _stored(run_id)["state"] == "running"
    _end(_job_id(run_id, "on_ok"), "success", hosts_ok=2)
    _pass()
    # Nothing ran on no device, so nothing follows it, and nothing failed.
    assert _states(run_id)["after_failed"] == "skipped"
    assert _stored(run_id)["state"] == "success" and len(_jobs()) == 2


def test_a_step_behind_a_skipped_step_has_no_devices_from_it(env):
    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(env, "rollback"),
            _job(env, "tidy", devices={"step": "rollback", "list": "ok"}),
        ],
        [_link("first", "rollback", "failure"), _link("first", "tidy", "always"), _link("rollback", "tidy", "always")],
    )
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    _pass()
    assert _states(run_id) == {"first": "success", "rollback": "skipped", "tidy": "skipped"}
    assert _steps(run_id)["tidy"]["reason"] == "no_devices" and len(_jobs()) == 1


def test_a_job_that_did_not_name_its_devices_holds_the_step_that_needs_the_list(env):
    """A job from before the lists were kept, or one whose end no runner
    reported: never a run on every device instead."""
    run_id = _two_lists(env)
    _end(_job_id(run_id, "first"), "success", hosts_ok=2)
    assert _job_row(_job_id(run_id, "first"))["outputs_json"] is None
    _pass()
    for key in ("on_ok", "on_failed"):
        step = _steps(run_id)[key]
        assert step["state"] == "blocked" and step["reason"] == "devices_unknown" and step["job_id"] is None
    assert _stored(run_id)["state"] == "held" and len(_jobs()) == 1
    view = env["owner"].get(f"{RUNS}/{run_id}").json()
    assert "did not say which devices" in next(s for s in view["steps"] if s["key"] == "on_ok")["reason_text"]


def test_after_a_restart_a_step_still_gets_the_value_and_the_list_stored_with_the_job(env):
    """The job's end and what it hands on are one write, and the step copies
    them once: a pass on any server, any time later, reads the same."""
    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(
                env,
                "second",
                devices={"step": "first", "list": "ok"},
                inputs={"vlan": {"from": "step", "step": "first", "output": "new_vlan"}},
            ),
            _job(env, "third", devices={"step": "first", "list": "ok"}),
        ],
        [_link("first", "second", "always"), _link("second", "third", "always")],
    )
    first = _job_id(run_id, "first")
    _end(
        first,
        "partial",
        hosts_ok=1,
        hosts_failed=1,
        outputs={"values": {"new_vlan": 44}, "devices_ok": [env["h2"]], "devices_failed": [env["h1"]]},
    )
    _pass()
    _pass()
    # The first job is gone (retention): the step's own copy still serves.
    _end(
        _job_id(run_id, "second"), "success", hosts_ok=1, outputs={"values": {}, "devices_ok": [], "devices_failed": []}
    )

    async def _forget():
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE jobs SET outputs_json = NULL WHERE id = ?", (first,))
            await conn.commit()
        finally:
            await conn.close()

    _run(_forget())
    _pass()
    assert json.loads(_job_row(_job_id(run_id, "second"))["parameters"]) == {"vlan": 44}
    assert _job_hosts(run_id, "second") == [env["h2"]] and _job_hosts(run_id, "third") == [env["h2"]]
    assert len(_jobs()) == 3


@register_playbook
class _EngineOutputs(BasePlaybook):
    filename = "workflow_engine_outputs_test.py"
    display_name = "Workflow engine outputs (test)"
    description = "test only"
    tags: list[str] = []
    outputs_schema = [
        {"name": "new_vlan", "type": "integer", "label": "New VLAN"},
        {"name": "ticket", "type": "string"},
        {"name": "leaked", "type": "string"},
        {"name": "saved", "type": "boolean"},
    ]

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield self.output("new_vlan", 7)
        yield self.output("new_vlan", 300)
        yield self.output("ticket", 12)
        yield self.output("saved", True)
        yield self.output("undeclared", "x")
        yield self.output("leaked", f"enable secret {credentials['password']}")
        yield self.log_success("Finished processing", host="we-sw1")
        yield self.log_error("no route to host", host="we-sw2")


def _executed(hosts: list[dict]) -> tuple[runner.PlaybookResult, list[LogEvent]]:
    events: list[LogEvent] = []

    async def _keep(event):
        events.append(event)

    result = _run(runner.execute_playbook(_EngineOutputs, hosts, {"password": CRED_PASSWORD}, [], True, _keep))
    return result, events


def test_a_task_hands_on_its_declared_values_and_names_the_devices_it_finished_and_failed_on():
    hosts = [
        {"id": 11, "hostname": "we-sw1", "ip_address": "192.0.2.71"},
        {"id": 12, "hostname": "we-sw2", "ip_address": "192.0.2.72"},
        {"id": 13, "hostname": "we-sw3", "ip_address": "192.0.2.73"},
    ]
    result, events = _executed(hosts)
    # The last value of a name; the wrong type and the undeclared name are dropped.
    assert {k: v for k, v in result.outputs.items() if k != "leaked"} == {"new_vlan": 300, "saved": True}
    lines = [e.message for e in events]
    assert any("'new_vlan' was set more than once" in line for line in lines)
    assert any("'ticket' was dropped" in line and "not text" in line for line in lines)
    assert any("'undeclared' is not declared" in line for line in lines)
    # No value is written to the log, and no event of the value's own kind reaches it.
    assert not any(CRED_PASSWORD in line or "300" in line for line in lines)
    assert all(type(e) is LogEvent for e in events)
    assert result.ok_hosts == ["we-sw1"] and result.failed_hosts == ["we-sw2"]

    outputs, dropped = jobs_module.job_outputs(result, hosts, {CRED_PASSWORD}, python_playbook=True)
    # The device that reported nothing is in neither list.
    assert outputs == {"values": {"new_vlan": 300, "saved": True}, "devices_ok": [11], "devices_failed": [12]}
    assert dropped == ["leaked"]


def test_job_outputs_keep_ansible_devices_with_the_same_hostname_separate():
    hosts = [
        {"id": 11, "hostname": "we-sw", "ip_address": "192.0.2.71"},
        {"id": 12, "hostname": "we-sw", "ip_address": "192.0.2.72"},
    ]
    result = runner.PlaybookResult(
        status="failed", hosts_ok=1, hosts_failed=1, ok_hosts=["we-sw_192.0.2.72"], failed_hosts=["we-sw"]
    )

    outputs, _ = jobs_module.job_outputs(result, hosts, None)
    assert outputs["devices_ok"] == [12]
    assert outputs["devices_failed"] == [11]


def test_a_task_that_declares_too_much_or_a_built_in_name_has_no_outputs():
    def declared(schema):
        return runner.declared_outputs(type("T", (BasePlaybook,), {"outputs_schema": schema}))

    assert declared([{"name": "ticket"}, {"name": "count", "type": "integer"}]) == {
        "ticket": "string",
        "count": "integer",
    }
    assert declared([{"name": f"v{i}"} for i in range(runner.MAX_OUTPUTS)]) != {}
    for schema in (
        [{"name": f"v{i}"} for i in range(runner.MAX_OUTPUTS + 1)],
        [{"name": "status"}],
        [{"name": "devices_ok"}],
        [{"name": "ticket"}, {"name": "ticket"}],
        [{"name": "key", "type": "secret"}],
        [{"name": "9lives"}],
        ["ticket"],
    ):
        assert declared(schema) == {}, schema
    assert runner.declared_outputs(None) == {}


@pytest.mark.parametrize(
    "leak",
    [
        CRED_PASSWORD,
        f"username netops secret {CRED_PASSWORD} privilege 15",
        CRED_PASSWORD.upper(),
        VARIABLE_VALUE,
    ],
)
def test_a_value_that_holds_a_secret_is_not_stored_shown_or_passed_on(env, leak):
    """Left out whole, in any form the log scrubber knows: not masked and
    kept, because a masked value would still be passed to the next job."""
    result = runner.PlaybookResult(status="success", hosts_ok=2, outputs={"ticket": leak, "new_vlan": 300})
    hosts = [{"id": env["h1"], "hostname": "we-sw1", "ip_address": "192.0.2.71"}]
    outputs, dropped = jobs_module.job_outputs(result, hosts, {CRED_PASSWORD, VARIABLE_VALUE})
    assert outputs["values"] == {"new_vlan": 300} and dropped == ["ticket"]
    # The run did not name its devices: no list is made up.
    assert "devices_ok" not in outputs and "devices_failed" not in outputs

    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(env, "second", inputs={"note": {"from": "step", "step": "first", "output": "ticket"}}),
        ],
        [_link("first", "second")],
    )
    first = _job_id(run_id, "first")
    _run(db.start_job(first))
    _run(jobs_module._finish_with_outputs(first, result, hosts, {CRED_PASSWORD, VARIABLE_VALUE}))
    _pass()
    second = _job_row(_job_id(run_id, "second"))
    # The saved job's own value is used; the secret reached no table and no answer.
    assert json.loads(second["parameters"]) == {"vlan": 10}
    stored = json.dumps([_jobs(), _run(_rows("SELECT * FROM workflow_run_steps")), _stored(run_id)], default=str)
    view = env["owner"].get(f"{RUNS}/{run_id}").text
    events = json.dumps(_run(_rows("SELECT * FROM job_events")), default=str)
    for text in (stored, view, events):
        assert leak not in text and leak.lower() not in text.lower()
    assert "'ticket' was dropped" in events


def test_a_secret_reference_handed_on_as_a_value_blocks_the_step(env):
    """A value is data: it cannot make the next job read a secret variable."""
    _run(db.create_secret_variable("we_key", encrypt(VARIABLE_VALUE)))
    run_id = _started(
        env,
        [
            _job(env, "first"),
            _job(env, "second", inputs={"note": {"from": "step", "step": "first", "output": "ticket"}}),
        ],
        [_link("first", "second")],
    )
    _end(_job_id(run_id, "first"), "success", hosts_ok=2, outputs={"values": {"ticket": "{{secret.we_key}}"}})
    _pass()
    step = _steps(run_id)["second"]
    assert step["state"] == "blocked" and step["reason"] == "input_invalid" and step["job_id"] is None
    assert len(_jobs()) == 1


def test_a_value_cannot_fill_a_secret_input_and_a_run_input_cannot_name_a_secret(env):
    _run(db.update_playbook(env["echo"], input_schema=[*SCHEMA, {"name": "key", "type": "secret", "label": "Key"}]))
    r = env["owner"].post(
        SAVED,
        json={
            "name": "Keyed",
            "playbook_id": env["echo"],
            "inventory_group_id": env["g1"],
            "inputs": {"vlan": 10},
            "visibility": "everyone",
            "prompt": {"inputs": ["vlan", "note", "key"]},
        },
    )
    assert r.status_code == 201, r.text
    env["keyed"] = int(r.json()["id"])
    for binding in ({"from": "step", "step": "first", "output": "ticket"}, {"from": "input", "name": "which"}):
        graph = {
            "format": 1,
            "steps": [_job(env, "first"), _job(env, "second", "keyed", inputs={"key": binding})],
            "links": [_link("first", "second")],
        }
        r = env["owner"].post(
            API,
            json={"name": "Keyed rollout", "graph": graph, "inputs_schema": [{"name": "which", "type": "string"}]},
        )
        assert r.status_code == 422, r.text
        assert {(e["step"], e["code"]) for e in r.json()["detail"]["steps"]} == {("second", "binding_secret")}

    # A run input that is a secret reference is refused at the start, and stored nowhere.
    wid = _workflow(
        env,
        [_job(env, "first", inputs={"note": {"from": "input", "name": "which"}})],
        [],
        inputs_schema=[{"name": "which", "type": "string"}],
    )
    r = _start(env, wid, inputs={"which": "{{secret.we_key}}"})
    assert r.status_code == 422 and "inputs.which" in r.json()["detail"]["fields"]
    assert _jobs() == [] and _run(_rows("SELECT id FROM workflow_runs")) == []


# ── A failed run again from a failed step, past runs and retention ───────────


async def _write(sql: str, params: tuple = ()) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


def _failed_change(env, **fields) -> int:
    """A check, a change, then a verify after its success or a rollback
    after its failure. The change failed and the rollback ran: the run
    ended ``failed``."""
    run_id = _started(
        env,
        [_job(env, "check"), _job(env, "change"), _job(env, "verify"), _job(env, "rollback")],
        [_link("check", "change"), _link("change", "verify"), _link("change", "rollback", "failure")],
        **fields,
    )
    _end(_job_id(run_id, "check"), "success", hosts_ok=2)
    _pass()
    _end(_job_id(run_id, "change"), "failed", hosts_failed=2)
    _pass()
    _end(_job_id(run_id, "rollback"), "success", hosts_ok=2)
    _pass()
    assert _stored(run_id)["state"] == "failed"
    assert _states(run_id) == {"check": "success", "change": "failed", "verify": "skipped", "rollback": "success"}
    return run_id


def _offered(client, run_id: int) -> dict[str, bool]:
    r = client.get(f"{RUNS}/{run_id}")
    assert r.status_code == 200, r.text
    return {step["key"]: step["can_rerun"] for step in r.json()["steps"]}


def test_a_failed_run_runs_again_from_its_failed_step_and_keeps_the_earlier_results(env):
    run_id = _failed_change(env)
    before = _steps(run_id)
    ended = _stored(run_id)
    # Offered on the step that failed, and on no other.
    assert _offered(env["owner"], run_id) == {"check": False, "change": True, "verify": False, "rollback": False}

    r = env["owner"].post(f"{RUNS}/{run_id}/steps/change/rerun", json={"state_rev": ended["state_rev"]})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "running"
    run = _stored(run_id)
    assert run["state"] == "running" and run["finished_at"] is None
    assert run["state_rev"] > ended["state_rev"] and run["deadline_utc"] > ended["deadline_utc"]
    after = _steps(run_id)
    # The step before it keeps its result and its job: it is not run again.
    assert after["check"]["state"] == "success" and after["check"]["job_id"] == before["check"]["job_id"]
    assert after["check"]["attempt"] == 1 and after["check"]["outputs"] == before["check"]["outputs"]
    # The failed step has a new job; its earlier one stays in the job list.
    assert after["change"]["state"] == "queued" and after["change"]["attempt"] == 2
    assert after["change"]["job_id"] not in (None, before["change"]["job_id"])
    assert _job_row(int(before["change"]["job_id"]))["status"] == "failed" and len(_jobs()) == 4
    # The steps behind it wait for its new result, the rollback that ran too.
    assert after["verify"]["state"] == "waiting" and after["rollback"]["state"] == "waiting"
    assert after["rollback"]["job_id"] is None and after["rollback"]["attempt"] == 2 and after["verify"]["attempt"] == 1
    assert _offered(env["owner"], run_id) == {"check": False, "change": False, "verify": False, "rollback": False}

    _end(_job_id(run_id, "change"), "success", hosts_ok=2)
    _pass()
    assert _states(run_id) == {"check": "success", "change": "success", "verify": "queued", "rollback": "skipped"}
    _end(_job_id(run_id, "verify"), "success", hosts_ok=2)
    _pass()
    run = _stored(run_id)
    assert run["state"] == "success" and run["finished_at"] is not None and len(_jobs()) == 5


@pytest.mark.parametrize("legacy", [False, True])
def test_a_run_that_fails_again_can_be_run_again_once_more(env, monkeypatch, legacy):
    run_id = _failed_change(env, max_run_minutes=45)
    original = _stored(run_id)
    started = datetime.fromisoformat(original["started_at"])
    if not legacy:
        # The run keeps its own limit even if its workflow is gone.
        assert _run(db.delete_workflow(original["workflow_id"], expected_version=original["workflow_version"]))
    first = started + timedelta(days=1)
    _at(monkeypatch, first.isoformat())
    r = env["owner"].post(f"{RUNS}/{run_id}/steps/change/rerun", json={"state_rev": _stored(run_id)["state_rev"]})
    assert r.status_code == 200, r.text
    assert datetime.fromisoformat(_stored(run_id)["deadline_utc"]) == first + timedelta(minutes=45)
    _end(_job_id(run_id, "change"), "failed", hosts_failed=2)
    _pass()
    assert _states(run_id)["rollback"] == "queued"
    _end(_job_id(run_id, "rollback"), "success", hosts_ok=2)
    _pass()
    assert _stored(run_id)["state"] == "failed"
    assert _offered(env["owner"], run_id)["change"] is True
    if legacy:
        # Simulate an upgrade after the first rerun already moved the deadline.
        _run(_write("UPDATE workflow_runs SET max_run_minutes = NULL WHERE id = ?", (run_id,)))
    second = first + timedelta(days=1)
    _at(monkeypatch, second.isoformat())
    r = env["owner"].post(f"{RUNS}/{run_id}/steps/change/rerun", json={"state_rev": _stored(run_id)["state_rev"]})
    assert r.status_code == 200, r.text
    run = _stored(run_id)
    assert _steps(run_id)["change"]["attempt"] == 3 and run["state"] == "running"
    assert run["started_at"] == original["started_at"]
    assert datetime.fromisoformat(run["deadline_utc"]) == second + timedelta(minutes=45)


def test_only_the_starter_or_an_admin_runs_a_failed_run_again(env):
    run_id = _failed_change(env, visibility="everyone")
    rev = _stored(run_id)["state_rev"]
    url = f"{RUNS}/{run_id}/steps/change/rerun"
    nobody = {"check": False, "change": False, "verify": False, "rollback": False}

    # Someone with View only reads the run and is offered nothing.
    viewer = user_client(env["admin"], "we-viewer", features=["jobs"])
    assert _offered(viewer, run_id) == nobody
    assert viewer.get(f"{RUNS}/{run_id}").json()["can_cancel"] is False
    assert viewer.post(url, json={"state_rev": rev}).status_code == 403
    assert viewer.post(f"{RUNS}/{run_id}/cancel", json={"state_rev": rev}).status_code == 403
    # Someone with Modify who did not start it sees it and cannot run it again.
    assert _offered(env["mate"], run_id) == nobody
    assert env["mate"].post(url, json={"state_rev": rev}).status_code == 403
    # Someone whose scope holds none of its hosts gets the unknown-id answer.
    assert env["edge_only"].post(url, json={"state_rev": rev}).status_code == 404
    assert _stored(run_id)["state"] == "failed" and _stored(run_id)["state_rev"] == rev and len(_jobs()) == 3

    # An old view of the run, and a step that did not fail, change nothing.
    assert env["owner"].post(url, json={"state_rev": rev - 1}).status_code == 409
    for key in ("check", "verify", "rollback", "no_such_step"):
        assert env["owner"].post(f"{RUNS}/{run_id}/steps/{key}/rerun", json={"state_rev": rev}).status_code == 409
    assert _stored(run_id)["state"] == "failed" and len(_jobs()) == 3

    # An admin runs another person's run again; the step still runs as its starter.
    r = env["admin"].post(url, json={"state_rev": rev})
    assert r.status_code == 200, r.text
    assert _job_row(_job_id(run_id, "change"))["launched_by"] == OWNER
    # A second request from the view of the ended run is refused: it runs already.
    assert env["owner"].post(url, json={"state_rev": rev}).status_code == 409
    assert len(_jobs()) == 4


def test_a_run_its_time_limit_ended_is_not_offered_again(env, monkeypatch):
    run_id = _branches(env)
    _end(_job_id(run_id, "first"), "failed", hosts_failed=2)
    _pass()
    _clock(monkeypatch, days=2)
    _pass()
    _pass()
    run = _stored(run_id)
    assert run["state"] == "failed" and run["reason"] == "time_limit" and _states(run_id)["first"] == "failed"
    # Steps never got their turn: there is no result to go on from.
    assert not any(_offered(env["owner"], run_id).values())
    r = env["owner"].post(f"{RUNS}/{run_id}/steps/first/rerun", json={"state_rev": run["state_rev"]})
    assert r.status_code == 409
    assert _stored(run_id)["state"] == "failed" and len(_jobs()) == 3


def test_a_failed_run_is_not_run_again_while_another_run_of_its_workflow_has_not_ended(env):
    run_id = _failed_change(env)
    rev = _stored(run_id)["state_rev"]
    # The workflow allows one run at a time, and a new one was started.
    r = _start(env, int(_stored(run_id)["workflow_id"]))
    assert r.status_code == 201, r.text
    other = int(r.json()["id"])
    r = env["owner"].post(f"{RUNS}/{run_id}/steps/change/rerun", json={"state_rev": rev})
    assert r.status_code == 409
    assert _stored(run_id)["state"] == "failed" and _states(run_id)["change"] == "failed"
    assert _stored(other)["state"] == "running" and len(_jobs()) == 4


def test_ended_runs_stay_listed_until_the_job_retention_deletes_them_and_an_unfinished_run_stays(env, monkeypatch):
    import netcontrol.app as app_module

    old = _failed_change(env, name="Old")
    recent = _failed_change(env, name="Recent")
    unfinished = _started(env, [_job(env, "first"), _job(env, "second")], [_link("first", "second")], name="Open")
    first_job = _job_id(unfinished, "first")
    _end(first_job, "success", hosts_ok=2)
    _pass()
    assert _states(unfinished) == {"first": "success", "second": "queued"}
    old_jobs = [int(row["id"]) for row in _run(_rows("SELECT id FROM jobs WHERE workflow_run_id = ?", (old,)))]
    assert len(old_jobs) == 3

    # Past runs are listed, newest first, with how each ended.
    listed = env["owner"].get(RUNS).json()
    assert [(run["id"], run["state"]) for run in listed] == [
        (unfinished, "running"),
        (recent, "failed"),
        (old, "failed"),
    ]

    # Forty days pass for the first run and for the run that has not ended.
    long_ago = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    _run(_write("UPDATE workflow_runs SET started_at = ?, finished_at = ? WHERE id = ?", (long_ago, long_ago, old)))
    _run(_write("UPDATE workflow_runs SET started_at = ? WHERE id = ?", (long_ago, unfinished)))
    _run(
        _write(
            "UPDATE jobs SET queued_at = ?, started_at = ?, finished_at = ? WHERE workflow_run_id = ? OR id = ?",
            (long_ago, long_ago, long_ago, old, first_job),
        )
    )
    monkeypatch.setattr(app_module, "_effective_job_retention_days", lambda: 30)
    _run(app_module._cleanup_expired_jobs())

    # The old run went with its steps and its jobs, as old jobs do.
    assert [run["id"] for run in env["owner"].get(RUNS).json()] == [unfinished, recent]
    assert env["owner"].get(f"{RUNS}/{old}").status_code == 404
    assert _run(_rows("SELECT step_key FROM workflow_run_steps WHERE run_id = ?", (old,))) == []
    assert _run(_rows("SELECT id FROM jobs WHERE id IN (?, ?, ?)", tuple(old_jobs))) == []
    # A run that ended within the period stays with its steps and jobs.
    assert env["owner"].get(f"{RUNS}/{recent}").status_code == 200
    assert len(_run(_rows("SELECT id FROM jobs WHERE workflow_run_id = ?", (recent,)))) == 3
    # A run that has not ended is never deleted, however old, nor is the job a step of it points at.
    assert _stored(unfinished)["state"] == "running"
    assert _steps(unfinished)["first"]["job_id"] == first_job and _job_row(first_job)["status"] == "success"
    _end(_job_id(unfinished, "second"), "success", hosts_ok=2)
    _pass()
    assert _stored(unfinished)["state"] == "success"


# ── Started by hand, by a schedule and from chat; the notice of a run's end ──

SCHEDULES = "/api/job-schedules"
PRESETS = "/api/admin/chatops/presets"
CHAT_USER = "we-chat"
CHAT_COMMANDS = frozenset(c.name for c in chat_commands.catalogue())


def _at(monkeypatch, text: str) -> None:
    """Set the database clock to a fixed instant, as a schedule counts from it."""
    instant = datetime.fromisoformat(text).replace(tzinfo=UTC)

    async def _fixed():
        return instant

    monkeypatch.setattr(db, "database_utc_now", _fixed)


def _two_steps(env, **fields) -> int:
    """A workflow of two dry-run steps, the second after the first succeeds."""
    return _workflow(env, [_job(env, "first"), _job(env, "second")], [_link("first", "second")], **fields)


def _scheduled(env, monkeypatch, wid: int, client: str = "owner", **body):
    """Schedule workflow ``wid`` every full hour in UTC, at 08:50: the answer."""
    _at(monkeypatch, "2027-03-01T08:50:00")
    return env[client].post(
        SCHEDULES,
        json={
            "name": "Hourly rollout",
            "workflow_id": wid,
            "workflow_version": 1,
            "credential_id": env["cred"],
            "time_zone": "UTC",
            "rule": {"kind": "hourly", "minute": 0},
            **body,
        },
    )


def _dispatch() -> list[dict]:
    return _run(dispatch.dispatch_pass())


def _workflow_runs() -> list[dict]:
    return _run(_rows("SELECT * FROM workflow_runs ORDER BY id"))


def _schedule_runs(schedule_id: int) -> list[dict]:
    return _run(_rows("SELECT * FROM job_schedule_runs WHERE schedule_id = ? ORDER BY due_utc", (schedule_id,)))


def test_a_run_started_by_hand_that_fails_tells_the_workflows_channels_once_about_the_whole_run(env, monkeypatch):
    _channels(monkeypatch, HOOK, "we-other")
    wid = _workflow(
        env,
        [_job(env, "first"), _job(env, "second"), _job(env, "cleanup")],
        [_link("first", "second"), _link("first", "cleanup", "failure")],
        notify_channel_ids=[HOOK],
    )
    r = _start(env, wid)
    assert r.status_code == 201, r.text
    run_id = int(r.json()["id"])
    assert r.json()["started_via"] == "" and _stored(run_id)["started_by"] == OWNER

    # A step fails and the run goes on to the step behind its failure: nothing is told yet.
    _end(_job_id(run_id, "first"), "failed", hosts_failed=2)
    _pass()
    assert _states(run_id) == {"first": "failed", "second": "skipped", "cleanup": "queued"}
    assert _queued() == []
    _end(_job_id(run_id, "cleanup"), "failed", hosts_failed=1)
    _pass()
    assert _stored(run_id)["state"] == "failed"

    # One notice for the run, although two steps failed.
    (notice,) = _queued()
    assert notice["event"] == "workflow_run" and notice["run_id"] == run_id and notice["workflow_name"] == "Rollout"
    assert (notice["result"], notice["result_text"], notice["severity"]) == ("failed", "Failed", "critical")
    assert notice["failed_step_count"] == 2 and notice["started_by"] == OWNER and notice["started_via"] == ""
    assert notice["run_url"] == f"/job-workflows/runs/{run_id}"
    assert notice["message"].splitlines()[0] == f"Workflow 'Rollout': run {run_id} failed."
    # It names no step, job or device.
    for word in ("first", "cleanup", "we-sw1", "Job "):
        assert word not in notice["message"]
    assert "job_id" not in notice and "failed_devices" not in notice
    assert nc.alert_summary(notice) == f"[Plexus][CRITICAL] Workflow Rollout: run {run_id} failed"
    # Only the channels the workflow names, and once: later passes and a second server add nothing.
    assert _queued("we-other") == []
    _pass()
    _run(engine.workflow_notices.run_notice_pass())
    assert len(_queued()) == 1 and _stored(run_id)["notified_at"]


def test_a_run_that_succeeds_and_one_of_a_workflow_without_channels_tell_nobody(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    won = int(_start(env, _workflow(env, [_job(env, "only")], [], notify_channel_ids=[HOOK])).json()["id"])
    _end(_job_id(won, "only"), "success", hosts_ok=2)
    quiet = int(_start(env, _workflow(env, [_job(env, "only")], [], name="Quiet")).json()["id"])
    _end(_job_id(quiet, "only"), "failed", hosts_failed=2)
    _pass()
    assert (_stored(won)["state"], _stored(quiet)["state"]) == ("success", "failed")
    # Both are settled, so neither is looked at again.
    assert _queued() == [] and _stored(won)["notified_at"] and _stored(quiet)["notified_at"]


def test_a_cancelled_run_is_told_with_who_cancelled_it(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    r = _start(env, _two_steps(env, notify_channel_ids=[HOOK]))
    run_id = int(r.json()["id"])
    r = env["owner"].post(f"{RUNS}/{run_id}/cancel", json={"state_rev": _stored(run_id)["state_rev"]})
    assert r.status_code == 200, r.text
    _pass()
    _pass()
    assert _stored(run_id)["state"] == "cancelled"
    (notice,) = _queued()
    assert (notice["result"], notice["severity"]) == ("cancelled", "warning")
    assert f"Cancelled by: {OWNER}" in notice["message"]


def test_a_due_schedule_starts_one_workflow_run_as_its_creator_and_waits_for_the_whole_run(env, monkeypatch):
    _channels(monkeypatch, HOOK)
    wid = _two_steps(env)
    r = _scheduled(env, monkeypatch, wid, notify_channel_ids=[HOOK])
    assert r.status_code == 201, r.text
    schedule = r.json()
    schedule_id = int(schedule["id"])
    assert (schedule["target_kind"], schedule["workflow_id"], schedule["workflow_name"]) == ("workflow", wid, "Rollout")
    assert schedule["saved_job_id"] is None and schedule["commit"] is False and schedule["problems"] == []

    _at(monkeypatch, "2027-03-01T08:59:59")
    assert _dispatch() == [] and _workflow_runs() == []

    # Three servers see the start at once: one run, and its first step is launched as the creator.
    _at(monkeypatch, "2027-03-01T09:00:10")

    async def _servers():
        return await asyncio.gather(dispatch.dispatch_pass(), dispatch.dispatch_pass(), dispatch.dispatch_pass())

    (decided,) = [d for server in _run(_servers()) for d in server]
    assert (decided["outcome"], decided["job_id"]) == ("started", None)
    (run,) = _workflow_runs()
    run_id = int(run["id"])
    assert decided["workflow_run_id"] == run_id
    assert (run["started_via"], run["started_by"], run["started_by_id"]) == ("schedule", OWNER, env["owner_id"])
    assert _states(run_id) == {"first": "queued", "second": "waiting"}
    first = _job_row(_job_id(run_id, "first"))
    assert first["launched_by"] == OWNER and first["credential_id"] == env["cred"] and first["dry_run"] == 1
    # Startup on another server must also spare a job linked through the workflow.
    assert _run(db.start_job(first["id"]))
    _run(jobs_module.reap_and_resume_jobs())
    assert _job_row(first["id"])["status"] == "running"
    assert _dispatch() == [] and len(_workflow_runs()) == 1

    # The first step's job ends, but the run has not: the next start is passed over.
    _end(int(first["id"]), "success", started=False, hosts_ok=2)
    _pass()
    _at(monkeypatch, "2027-03-01T10:00:10")
    (skipped,) = _dispatch()
    assert (skipped["outcome"], skipped["reason"]) == ("skipped", "previous_run_active")
    # A start that made no run is told as such, at once.
    assert len(_workflow_runs()) == 1 and [n["result"] for n in _queued()] == ["not_started"]
    assert "No run was started" in _queued()[0]["message"]

    # The run ends failed: the schedule is free and tells its channel once, about the run.
    _end(_job_id(run_id, "second"), "failed", hosts_failed=2)
    _pass()
    assert _stored(run_id)["state"] == "failed"
    assert _dispatch() == []
    (notice,) = [n for n in _queued() if n["result"] == "failed"]
    assert notice["event"] == "job_schedule" and notice["schedule_id"] == schedule_id
    assert (notice["workflow_name"], notice["workflow_run_id"], notice["job_id"]) == ("Rollout", run_id, None)
    assert notice["failed_devices"] == [] and notice["failed_device_count"] == 0
    assert notice["job_url"] == f"/job-workflows/runs/{run_id}"
    assert notice["message"].splitlines()[0] == "Schedule 'Hourly rollout' of workflow 'Rollout': failed."
    for word in ("second", "we-sw1", "Failed devices"):
        assert word not in notice["message"]
    # The skipped start is told as its own start; the steps' jobs add nothing.
    assert sorted(n["result"] for n in _queued()) == ["failed", "not_started"]
    _dispatch()
    assert len(_queued()) == 2

    r = env["owner"].get(f"{SCHEDULES}/{schedule_id}/runs")
    assert r.status_code == 200, r.text
    latest, earlier = r.json()
    assert (latest["outcome"], latest["workflow_run_id"]) == ("skipped", None)
    assert (earlier["outcome"], earlier["workflow_run_id"], earlier["job_status"]) == ("started", run_id, "failed")
    assert earlier["job_id"] is None
    # Someone who may not see the schedule gets the unknown-id answer.
    assert env["mate"].get(f"{SCHEDULES}/{schedule_id}/runs").status_code == 404
    assert env["mate"].get(f"{SCHEDULES}/{schedule_id}").status_code == 404


def test_a_schedule_is_refused_when_its_creator_could_not_start_the_workflow_by_hand(env, monkeypatch):
    # It asks for an input at its start: nobody is there to give it.
    asks = _workflow(
        env,
        [_job(env, "first", inputs={"vlan": {"from": "input", "name": "vlan_id"}})],
        [],
        name="Asks",
        inputs_schema=VLAN_INPUT,
    )
    r = _scheduled(env, monkeypatch, asks)
    assert r.status_code == 422 and "workflow_id" in r.json()["detail"]["fields"], r.text

    # A step commits: the schedule needs the creator's word, as a start by hand does.
    commits = _workflow(env, [_job(env, "change", "change")], [], name="Commits")
    r = _scheduled(env, monkeypatch, commits)
    assert r.status_code == 422 and "confirm_commit" in r.json()["detail"]["fields"], r.text
    r = _scheduled(env, monkeypatch, commits, confirm_commit=True)
    assert r.status_code == 201 and r.json()["commit"] is True, r.text

    # Not shared with them: unknown. Shared, but with another person's credential: refused.
    private = _two_steps(env, name="Private")
    assert _scheduled(env, monkeypatch, private, "mate").status_code == 404
    shared = _two_steps(env, name="Shared", visibility="everyone")
    assert _scheduled(env, monkeypatch, shared, "mate").status_code in (403, 404)
    # The reviewed version must be the one stored, and a schedule starts one thing.
    assert _scheduled(env, monkeypatch, shared, workflow_version=2).status_code == 409
    assert _scheduled(env, monkeypatch, shared, saved_job_id=env["check"], saved_job_version=1).status_code == 422
    assert len(env["owner"].get(SCHEDULES).json()) == 1 and _workflow_runs() == []


def test_a_due_start_is_refused_and_the_schedule_pauses_when_its_creator_may_no_longer_start_it(env, monkeypatch):
    r = _scheduled(env, monkeypatch, _two_steps(env))
    assert r.status_code == 201, r.text
    schedule_id = int(r.json()["id"])
    # The creator loses the right to launch anything.
    _run(db.set_user_groups(env["owner_id"], []))
    _at(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _dispatch()
    assert (decided["outcome"], decided["reason"], decided["workflow_run_id"]) == ("refused", "right_lost", None)
    assert _workflow_runs() == [] and _jobs() == []
    stored = _run(db.get_job_schedule(schedule_id))
    assert (stored["state"], stored["reason"], stored["next_due_utc"]) == ("paused", "right_lost", None)
    assert [(row["outcome"], row["reason"]) for row in _schedule_runs(schedule_id)] == [("refused", "right_lost")]
    # Nothing is retried on its own.
    _at(monkeypatch, "2027-03-01T10:00:10")
    assert _dispatch() == [] and _workflow_runs() == []


def test_a_due_start_is_skipped_while_a_run_started_by_hand_has_not_ended(env, monkeypatch):
    wid = _two_steps(env)
    r = _scheduled(env, monkeypatch, wid)
    assert r.status_code == 201, r.text
    by_hand = _start(env, wid)
    assert by_hand.status_code == 201, by_hand.text
    _at(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _dispatch()
    assert (decided["outcome"], decided["reason"]) == ("skipped", "workflow_run_active")
    assert [run["id"] for run in _workflow_runs()] == [by_hand.json()["id"]]
    assert _run(db.get_job_schedule(int(r.json()["id"])))["state"] == "enabled"


def test_a_workflow_changed_after_its_schedule_was_reviewed_starts_no_run(env, monkeypatch):
    wid = _two_steps(env)
    r = _scheduled(env, monkeypatch, wid)
    assert r.status_code == 201, r.text
    _run(_write("UPDATE workflows SET version = version + 1 WHERE id = ?", (wid,)))
    shown = env["owner"].get(f"{SCHEDULES}/{r.json()['id']}").json()
    assert shown["needs_review"] is True and [p["field"] for p in shown["problems"]] == ["workflow_version"]
    _at(monkeypatch, "2027-03-01T09:00:10")
    (decided,) = _dispatch()
    assert (decided["outcome"], decided["reason"]) == ("refused", "workflow_changed")
    assert _workflow_runs() == []


def _chat_user(env, monkeypatch, username: str = CHAT_USER, features: tuple[str, ...] = ("chatops", *WRITE)):
    """A Plexus user linked to a chat account, with a credential of their
    own as the default one: ``(chat user, credential id)``."""
    import netcontrol.routes.state as state

    user_client(env["admin"], username, features=list(features))

    async def _seed():
        user = await db.get_user_by_username(username)
        cred = await db.create_credential(f"{username}-cred", "dev", encrypt("pw"), owner_id=int(user["id"]))
        await db.create_chatops_user_mapping(
            platform="slack",
            chat_user_id=f"U0{username.upper()}",
            chat_label="",
            user_id=int(user["id"]),
            created_by="admin",
        )
        return await chat.resolve_user("slack", [f"U0{username.upper()}"]), cred

    who, cred = _run(_seed())
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", cred)
    return who, cred


def _say(who, text: str):
    return _run(chat.handle(who, text, CHAT_COMMANDS))


def _preset(env, name: str, wid: int, **body):
    return env["admin"].post(PRESETS, json={"name": name, "workflow_id": wid, "workflow_version": 1, **body})


def test_a_chat_command_starts_an_approved_workflow_as_the_linked_user(env, monkeypatch):
    wid = _two_steps(env, visibility="everyone")
    r = _preset(env, "rollout", wid)
    assert r.status_code == 201, r.text
    preset = r.json()
    assert (preset["workflow_id"], preset["workflow_name"], preset["targets"]) == (wid, "Rollout", "2 steps")
    assert preset["saved_job_id"] is None and preset["workflow_changed"] is False
    # One thing per preset, and only the version the admin reviewed.
    assert _preset(env, "both", wid, saved_job_id=env["check"]).status_code == 422
    assert _preset(env, "stale", wid, workflow_version=2).status_code == 409
    assert _preset(env, "gone", 999999).status_code == 404

    who, cred = _chat_user(env, monkeypatch)
    assert _say(who, "run").items == ["rollout (dry run): workflow Rollout"]
    reply = _say(who, "run rollout")
    assert reply.ok and reply.public, reply.text
    (run,) = _workflow_runs()
    run_id = int(run["id"])
    assert reply.title == f"Workflow run #{run_id} started: rollout"
    assert (run["started_via"], run["started_by"]) == ("chat", CHAT_USER)
    first = _job_row(_job_id(run_id, "first"))
    assert first["launched_by"] == CHAT_USER and first["credential_id"] == cred and first["dry_run"] == 1

    # The workflow allows one run at a time: the second ask starts nothing.
    reply = _say(who, "run rollout")
    assert reply.ok is False and "one run at a time" in reply.text
    assert len(_workflow_runs()) == 1


def test_a_chat_start_is_refused_for_someone_who_could_not_start_the_workflow_by_hand(env, monkeypatch):
    import netcontrol.routes.state as state

    shared = _two_steps(env, visibility="everyone")
    assert _preset(env, "rollout", shared).status_code == 201
    private = _two_steps(env, name="Private")
    assert _preset(env, "private rollout", private).status_code == 201
    commits = _workflow(env, [_job(env, "change", "change")], [], name="Commits", visibility="everyone")
    assert _preset(env, "change vlan", commits).status_code == 201
    assert _preset(env, "change vlan live", commits, commit=True).status_code == 201

    who, cred = _chat_user(env, monkeypatch)
    # A workflow that is not shared with them is not listed and reads as unknown.
    assert "private rollout" not in " ".join(_say(who, "run").items)
    reply = _say(who, "run private rollout")
    assert reply.ok is False and "no approved job preset" in reply.text
    # A workflow that commits, approved as a dry run, does not start.
    reply = _say(who, "run change vlan")
    assert reply.ok is False and "approved as a dry run" in reply.text
    # Approved with commit, it asks first and starts nothing until confirmed.
    reply = _say(who, "run change vlan live")
    assert reply.ok and "with commit?" in reply.title and _workflow_runs() == []
    # Without a credential of their own nothing starts, and the answer names no credential.
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)
    reply = _say(who, "run rollout")
    assert reply.ok is False and "your own credential" in reply.text and "we-owner-cred" not in reply.text
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", cred)
    # Someone who may read jobs but not launch them is stopped at the command.
    reader, _ = _chat_user(env, monkeypatch, "we-reader", ("chatops", "jobs"))
    assert _say(reader, "run rollout").ok is False
    # The workflow changed after the admin approved it: nobody starts it from chat.
    _run(_write("UPDATE workflows SET version = version + 1 WHERE id = ?", (shared,)))
    reply = _say(who, "run rollout")
    assert reply.ok is False and "approve it for chat again" in reply.text
    assert _workflow_runs() == [] and _jobs() == []
