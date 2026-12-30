"""Workflows API (``/api/workflows``): create, read, edit, copy, delete, validate.

A save is refused whole and names the step: a loop, a step no path leads to,
a saved job that is missing (or not the caller's to use) and too many steps.
Covered with second users: one the workflow is not shared with, one whose
access group it is shared with, one limited to other inventory groups, one
who only reads jobs and one without the feature. A run keeps the steps and
the version it started with when the workflow is edited or deleted.
"""

from __future__ import annotations

import asyncio
import json

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol import workflow_graph
from routes.crypto import encrypt
from routes.runner import BasePlaybook, LogEvent, register_playbook
from starlette.testclient import TestClient

from mcp_helpers import admin_client, user_client

API = "/api/workflows"
SAVED = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write"]


@register_playbook
class _WorkflowEcho(BasePlaybook):
    filename = "workflows_echo_test.py"
    display_name = "Workflows echo (test)"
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


async def _user_access_group(username: str) -> tuple[int, int]:
    user = await db.get_user_by_username(username)
    return int(user["id"]), int((await db.get_user_group_ids(user["id"]))[0])


@pytest.fixture
def env(monkeypatch, request):
    async def _idle_loop():
        await asyncio.Event().wait()

    # A run stored here is not moved on behind a test's back
    # (``test_workflow_engine.py`` covers the engine).
    monkeypatch.setattr(app_module, "workflow_loop", _idle_loop)
    admin = admin_client(monkeypatch, request)

    async def _groups():
        g1 = await db.create_group("wf-core")
        g2 = await db.create_group("wf-edge")
        return {
            "g1": g1,
            "g2": g2,
            "h1": await db.add_host(g1, "wf-sw1", "192.0.2.11", address_confirmed=True),
            "h2": await db.add_host(g2, "wf-sw2", "192.0.2.21", address_confirmed=True),
        }

    ctx = _run(_groups())
    ctx["admin"] = admin
    ctx["owner"] = user_client(admin, "wf-owner", features=WRITE)
    ctx["mate"] = user_client(admin, "wf-mate", features=WRITE)
    ctx["viewer"] = user_client(admin, "wf-viewer", features=["jobs"])
    ctx["scoped"] = user_client(admin, "wf-scoped", features=WRITE, write_groups=[ctx["g2"]])
    ctx["outsider"] = user_client(admin, "wf-outsider", features=["inventory"])

    async def _seed():
        out = {}
        for name in ("owner", "mate"):
            out[f"{name}_id"], out[f"{name}_group"] = await _user_access_group(f"wf-{name}")
        out["echo"] = await db.create_playbook("wf-echo", _WorkflowEcho.filename, input_schema=SCHEMA)
        return out

    ctx.update(_run(_seed()))

    def saved(client, name, **over) -> int:
        body = {
            "name": name,
            "playbook_id": ctx["echo"],
            "inventory_group_id": ctx["g1"],
            "inputs": {"vlan": 10},
            "visibility": "everyone",
            "prompt": {"inputs": ["vlan"]},
        }
        body.update(over)
        r = client.post(SAVED, json=body)
        assert r.status_code == 201, r.text
        return int(r.json()["id"])

    ctx["saved"] = saved
    # Shared with everyone, on the group the scoped user cannot read.
    ctx["check"] = saved(ctx["owner"], "Check VLAN")
    ctx["change"] = saved(ctx["owner"], "Add VLAN", commit=True)
    ctx["undo"] = saved(ctx["owner"], "Remove VLAN", commit=True)
    # The owner's alone.
    ctx["private"] = saved(ctx["owner"], "Owner only", visibility="private")
    return ctx


def _job(key: str, saved_job_id: int, **extra) -> dict:
    return {"key": key, "name": key.replace("_", " "), "kind": "job", "saved_job_id": saved_job_id, **extra}


def _link(source: str, target: str, on: str = "success") -> dict:
    return {"from": source, "to": target, "on": on}


def _graph(env, *, bind: bool = True) -> dict:
    """Pre-check, change, post-check and a rollback fed by two failures."""
    vlan = {"vlan": {"from": "input", "name": "vlan_id"}} if bind else {}
    return {
        "format": 1,
        "steps": [
            _job("pre_check", env["check"], inputs=vlan),
            _job("change", env["change"], inputs=vlan),
            _job("post_check", env["check"], inputs=vlan),
            _job("rollback", env["undo"], inputs=vlan),
        ],
        "links": [
            _link("pre_check", "change"),
            _link("change", "post_check"),
            _link("post_check", "rollback", "failure"),
            _link("change", "rollback", "failure"),
        ],
    }


def _body(env, **over) -> dict:
    body = {"name": "VLAN rollout", "graph": _graph(env), "inputs_schema": VLAN_INPUT}
    body.update(over)
    return body


def _create(client, env, **over):
    return client.post(API, json=_body(env, **over))


def _new(client, env, **over) -> int:
    r = _create(client, env, **over)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _steps(r) -> set[tuple[str | None, str]]:
    """The (step, code) pairs of a refusal."""
    assert r.status_code == 422, r.text
    return {(e["step"], e["code"]) for e in r.json()["detail"]["steps"]}


def _stored(workflow_id: int) -> dict | None:
    return _run(db.get_workflow(workflow_id))


def _count() -> int:
    return len(_run(db.list_workflows()))


# ── Create, read, edit, copy, delete ─────────────────────────────────────────


def test_create_read_edit_delete(env):
    owner = env["owner"]
    wid = _new(owner, env, description="every change window")

    assert [w["id"] for w in owner.get(API).json()] == [wid]
    one = owner.get(f"{API}/{wid}").json()
    assert one["name"] == "VLAN rollout" and one["owner_name"] == "wf-owner"
    assert one["description"] == "every change window" and one["version"] == 1
    assert one["visibility"] == "private" and one["can_edit"] is True and one["access_group_ids"] == []
    assert one["exclusive"] is True and one["max_run_minutes"] == 1440 and one["notify_channel_ids"] == []
    assert [s["key"] for s in one["graph"]["steps"]] == ["pre_check", "change", "post_check", "rollback"]
    assert one["graph"]["steps"][1]["needs"] == "any" and one["graph"]["steps"][1]["partial_ok"] is False
    assert len(one["graph"]["links"]) == 4
    assert [f["name"] for f in one["inputs_schema"]] == ["vlan_id"]
    assert one["problems"] == [] and one["can_start"] is True
    assert one["saved_jobs"]["change"]["name"] == "Add VLAN" and one["saved_jobs"]["change"]["commit"] is True
    assert one["saved_jobs"]["pre_check"]["target_name"] == "wf-core"

    graph = _graph(env)
    graph["steps"].append({"key": "sign_off", "kind": "approval", "note": "look at the post-check"})
    graph["links"].append(_link("post_check", "sign_off"))
    edit = _body(env, version=1, name="VLAN rollout v2", graph=graph, exclusive=False, max_run_minutes=60)
    r = owner.put(f"{API}/{wid}", json=edit)
    assert r.status_code == 200 and r.json() == {"id": wid, "version": 2}
    one = owner.get(f"{API}/{wid}").json()
    assert one["name"] == "VLAN rollout v2" and one["version"] == 2 and one["updated_by"] == "wf-owner"
    assert one["exclusive"] is False and one["max_run_minutes"] == 60
    assert one["graph"]["steps"][-1]["timeout_minutes"] == 1440 and "sign_off" not in one["saved_jobs"]

    assert owner.delete(f"{API}/{wid}").status_code == 200
    assert owner.get(f"{API}/{wid}").status_code == 404
    assert owner.delete(f"{API}/{wid}").status_code == 404
    assert _count() == 0
    # The saved jobs of its steps are untouched.
    assert owner.get(f"{SAVED}/{env['change']}").status_code == 200


def test_copy_is_the_callers_own_and_private(env):
    owner, mate = env["owner"], env["mate"]
    wid = _new(owner, env, description="shared", visibility="everyone", max_run_minutes=90)

    r = mate.post(API, json={"from_workflow_id": wid})
    assert r.status_code == 201, r.text
    copy = mate.get(f"{API}/{r.json()['id']}").json()
    assert copy["name"] == "VLAN rollout copy" and copy["owner_name"] == "wf-mate"
    assert copy["visibility"] == "private" and copy["version"] == 1 and copy["can_edit"] is True
    assert copy["description"] == "shared" and copy["max_run_minutes"] == 90
    assert copy["graph"] == owner.get(f"{API}/{wid}").json()["graph"]
    assert copy["inputs_schema"] == owner.get(f"{API}/{wid}").json()["inputs_schema"]
    # The original is as it was, and the copy is not the owner's to see.
    assert _stored(wid)["version"] == 1 and _stored(wid)["owner_name"] == "wf-owner"
    assert owner.get(f"{API}/{copy['id']}").status_code == 404

    named = mate.post(API, json={"from_workflow_id": wid, "name": "Mine", "description": ""})
    assert named.status_code == 201 and _stored(named.json()["id"])["description"] == ""
    # The same copy again takes the same name, which the caller already has.
    again = mate.post(API, json={"from_workflow_id": wid})
    assert again.status_code == 422 and set(again.json()["detail"]["fields"]) == {"name"}

    # A copy is checked for the person copying: a step on a saved job that is not theirs refuses it.
    private = _new(owner, env, name="With a private step", visibility="everyone", graph=_private_graph(env))
    before = _count()
    refused = mate.post(API, json={"from_workflow_id": private})
    assert _steps(refused) == {("own", "saved_job_missing")} and _count() == before
    # A workflow that is not shared cannot be copied: the unknown-id answer.
    hidden = _new(owner, env, name="Hidden")
    assert mate.post(API, json={"from_workflow_id": hidden}).status_code == 404
    assert mate.post(API, json={"from_workflow_id": 987654}).status_code == 404


def _private_graph(env) -> dict:
    return {"steps": [_job("first", env["check"]), _job("own", env["private"])], "links": [_link("first", "own")]}


def test_name_rules(env):
    owner = env["owner"]
    _new(owner, env)
    r = _create(owner, env, name="vlan ROLLOUT")
    assert r.status_code == 422 and set(r.json()["detail"]["fields"]) == {"name"}
    assert _create(owner, env, name=" ").status_code == 422
    assert _create(owner, env, name="x" * 81).status_code == 422
    # Another user may use the same name.
    assert _create(env["mate"], env).status_code == 201


# ── Refusals name the step ───────────────────────────────────────────────────


def test_a_loop_is_refused_naming_its_steps(env):
    owner = env["owner"]
    graph = _graph(env, bind=False)
    graph["links"].append(_link("rollback", "change", "always"))
    r = _create(owner, env, graph=graph, inputs_schema=[])
    assert _steps(r) == {("change", "cycle"), ("post_check", "cycle"), ("rollback", "cycle")}
    detail = r.json()["detail"]
    assert "'change'" in detail["message"] and "loop" in detail["message"]
    assert _count() == 0


def test_a_step_no_path_leads_to_is_refused_by_name(env):
    owner = env["owner"]
    graph = {
        "steps": [
            _job("first", env["check"]),
            _job("c", env["check"]),
            _job("d", env["check"]),
            _job("tail", env["check"]),
        ],
        "links": [_link("c", "d"), _link("d", "c"), _link("d", "tail")],
    }
    r = _create(owner, env, graph=graph, inputs_schema=[])
    assert _steps(r) == {("c", "cycle"), ("d", "cycle"), ("tail", "unreachable")}
    messages = [e["message"] for e in r.json()["detail"]["steps"] if e["code"] == "unreachable"]
    assert "'tail'" in messages[0]
    assert _count() == 0


def test_an_all_join_of_opposite_branches_is_unreachable(env):
    graph = {
        "steps": [
            _job("start", env["check"]),
            _job("yes", env["change"]),
            _job("no", env["undo"]),
            _job("finish", env["check"], needs="all"),
        ],
        "links": [
            _link("start", "yes"),
            _link("start", "no", "failure"),
            _link("yes", "finish", "always"),
            _link("no", "finish", "always"),
        ],
    }
    refused = _create(env["owner"], env, graph=graph)
    assert _steps(refused) == {("finish", "unreachable")}
    assert "'finish'" in refused.json()["detail"]["message"] and _count() == 0
    graph["steps"][-1]["needs"] = "any"
    check = env["owner"].post(f"{API}/validate", json={"graph": graph}).json()
    assert check["valid"] and check["warnings"] == []


def test_out_of_range_saved_job_id_names_the_step(env):
    graph = {"steps": [_job("too_big", 2147483648)]}
    assert _steps(_create(env["owner"], env, graph=graph)) == {("too_big", "saved_job_missing")}
    check = env["owner"].post(f"{API}/validate", json={"graph": graph}).json()
    assert not check["valid"]
    assert [(e["step"], e["code"]) for e in check["errors"]] == [("too_big", "saved_job_missing")]


def test_a_missing_saved_job_is_refused_naming_the_step(env):
    owner, mate = env["owner"], env["mate"]
    # Unknown id, for the owner.
    graph = {"steps": [_job("first", env["check"]), _job("gone", 987654)], "links": [_link("first", "gone")]}
    r = _create(owner, env, graph=graph, inputs_schema=[])
    assert _steps(r) == {("gone", "saved_job_missing")}
    unknown = r.json()["detail"]["steps"][0]["message"]
    assert "'gone'" in unknown

    # Another user's private saved job reads exactly like an unknown one.
    r = _create(mate, env, graph=_private_graph(env), inputs_schema=[])
    assert _steps(r) == {("own", "saved_job_missing")}
    assert r.json()["detail"]["steps"][0]["message"] == unknown.replace("'gone'", "'own'")
    assert "Owner only" not in r.text
    # Its owner may use it.
    assert _create(owner, env, graph=_private_graph(env), inputs_schema=[]).status_code == 201

    # A step with no saved job at all.
    r = _create(owner, env, name="None", graph={"steps": [{"key": "empty", "kind": "job"}]}, inputs_schema=[])
    assert _steps(r) == {("empty", "saved_job_missing")}
    assert _count() == 1


def test_too_many_steps_is_refused_naming_the_first_over_the_limit(env):
    owner = env["owner"]
    steps = [{"key": f"s{i}", "kind": "approval"} for i in range(50)]
    assert _create(owner, env, name="Fifty", graph={"steps": steps}, inputs_schema=[]).status_code == 201
    r = _create(owner, env, name="Fifty one", graph={"steps": [*steps, _job("extra", env["check"])]}, inputs_schema=[])
    assert _steps(r) == {("extra", "too_many_steps")}
    assert "'extra'" in r.json()["detail"]["message"] and "at most 50" in r.json()["detail"]["message"]
    assert _count() == 1


def test_graph_size_limit_matches_stored_bytes(env):
    async def stored_text(wid):
        conn = await db.get_db(read_only=True)
        try:
            cursor = await conn.execute("SELECT graph_json FROM workflows WHERE id = ?", (wid,))
            return (await cursor.fetchone())["graph_json"]
        finally:
            await conn.close()

    graph, errors = workflow_graph.check_graph({"steps": [{"kind": "approval", "key": f"s{i}"} for i in range(50)]})
    assert errors == []
    # Fill the notes to exactly 64 KiB in compact JSON, counting the escapes
    # of non-ASCII characters. Each note stays within 500 characters.
    remaining = 65536 - len(json.dumps(graph, separators=(",", ":")).encode())
    for step in graph["steps"]:
        size = min(remaining, 1500)
        step["note"] = "é" * (size // 6) + "x" * (size % 6)
        remaining -= size
    assert remaining == 0
    wid = _new(env["owner"], env, graph=graph)
    assert len(_run(stored_text(wid)).encode()) == 65536
    graph["steps"][-1]["note"] += "x"
    assert _steps(_create(env["owner"], env, name="Too large", graph=graph)) == {(None, "too_large")}


def test_other_refusals(env):
    owner = env["owner"]

    def refused(graph, inputs_schema=None):
        return _steps(_create(owner, env, graph=graph, inputs_schema=inputs_schema or []))

    one = [_job("only", env["check"])]
    assert _create(owner, env, graph=None).status_code == 422
    assert refused({"steps": []}) == {(None, "no_steps")}
    assert refused({"steps": one, "links": [_link("only", "ghost")]}) == {(None, "link")}
    # A value for an input the saved job keeps locked at launch.
    locked = [_job("only", env["check"], inputs={"note": {"from": "input", "name": "vlan_id"}})]
    assert refused({"steps": locked}, VLAN_INPUT) == {("only", "binding_locked")}
    # A value from a workflow input that does not exist.
    assert refused(_graph(env)) == {(k, "binding") for k in ("pre_check", "change", "post_check", "rollback")}
    # An approval step for an access group that does not exist.
    gate = [{"key": "gate", "kind": "approval", "access_group_ids": [987654]}]
    assert refused({"steps": gate}) == {("gate", "access_group_missing")}
    # A saved job on an address outside the inventory.
    adhoc = env["saved"](env["admin"], "Ad hoc", inventory_group_id=None, ad_hoc_ips=["192.0.2.99"])
    assert ("only", "ad_hoc") in refused({"steps": [_job("only", adhoc)]})

    secret = [{"name": "key", "type": "secret", "label": "Key"}]
    r = _create(owner, env, graph={"steps": one}, inputs_schema=secret)
    assert r.status_code == 422 and set(r.json()["detail"]["fields"]) == {"inputs_schema.0.type"}
    r = _create(owner, env, graph={"steps": one}, inputs_schema=[], visibility="groups", access_group_ids=[987654])
    assert r.status_code == 422 and set(r.json()["detail"]["fields"]) == {"access_group_ids"}
    r = _create(owner, env, graph={"steps": one}, inputs_schema=[], notify_channel_ids=["no-such-channel"])
    assert r.status_code == 422 and set(r.json()["detail"]["fields"]) == {"notify_channel_ids"}
    assert _create(owner, env, max_run_minutes=4).status_code == 422
    assert _create(owner, env, colour="red").status_code == 422
    assert _count() == 0


def test_a_refused_edit_keeps_the_stored_workflow(env):
    owner = env["owner"]
    wid = _new(owner, env)
    before = _stored(wid)
    graph = _graph(env)
    graph["links"].append(_link("rollback", "pre_check"))
    r = owner.put(f"{API}/{wid}", json=_body(env, version=1, name="Broken", graph=graph))
    assert ("pre_check", "cycle") in _steps(r)
    assert _stored(wid) == before


def test_a_saved_job_deleted_later_shows_as_a_problem(env):
    owner = env["owner"]
    wid = _new(owner, env)
    assert owner.delete(f"{SAVED}/{env['undo']}").status_code == 200
    one = owner.get(f"{API}/{wid}").json()
    assert [(p["step"], p["code"]) for p in one["problems"]] == [("rollback", "saved_job_missing")]
    assert one["can_start"] is False and one["saved_jobs"]["rollback"] is None
    assert one["saved_jobs"]["change"]["name"] == "Add VLAN"
    assert owner.get(API).json()[0]["problems"] == one["problems"]
    # Saving it again as it is names the step; a new saved job for the step is accepted.
    assert _steps(owner.put(f"{API}/{wid}", json=_body(env, version=1))) == {("rollback", "saved_job_missing")}
    env["undo"] = env["saved"](owner, "Remove VLAN again", commit=True)
    assert owner.put(f"{API}/{wid}", json=_body(env, version=1)).status_code == 200
    assert owner.get(f"{API}/{wid}").json()["problems"] == []


def test_bound_input_does_not_hide_a_deleted_target(env):
    owner = env["owner"]
    field = {"name": "targets", "type": "integer", "label": "Number"}
    _run(db.update_playbook(env["echo"], input_schema=[*SCHEMA, field]))
    sid = env["saved"](owner, "With targets input", prompt={"inputs": ["targets"]})
    # A missing required value may be supplied later by a binding.
    _run(db.update_playbook(env["echo"], input_schema=[*SCHEMA, {**field, "required": True}]))
    step = _job("apply", sid)
    graph = {"steps": [step]}
    assert _steps(_create(owner, env, graph=graph)) == {("apply", "saved_job_problem")}
    step["inputs"] = {"targets": {"from": "input", "name": "vlan_id"}}
    wid = _new(owner, env, graph=graph)
    _run(db.delete_group(env["g1"]))
    seen = owner.get(f"{API}/{wid}").json()
    assert not seen["can_start"] and "target group" in seen["problems"][0]["message"]
    edit = owner.put(f"{API}/{wid}", json=_body(env, version=1, graph=graph))
    assert _steps(edit) == {("apply", "saved_job_problem")}
    assert _stored(wid)["version"] == 1


def test_inspection_resolves_returning_tasks_without_relinking_saved_jobs(env):
    owner = env["owner"]
    other = env["saved"](env["mate"], "Other private job", visibility="private")
    graph = {"steps": [_job("check", env["check"])]}
    wid = _new(owner, env, graph=graph)
    # The registered class can also have a row created at server startup.
    for task in _run(db.get_all_playbooks()):
        if task["filename"] == _WorkflowEcho.filename:
            _run(db.delete_playbook(task["id"]))
    assert not owner.post(f"{API}/validate", json={"graph": graph}).json()["valid"]
    _run(db.create_playbook("wf-echo", _WorkflowEcho.filename, input_schema=SCHEMA))
    assert owner.post(f"{API}/validate", json={"graph": graph}).json()["valid"]
    assert owner.get(f"{API}/{wid}").json()["can_start"]
    assert owner.get(API).json()[0]["problems"] == []
    for sid in (other, env["check"]):
        assert _run(db.get_saved_job(sid))["playbook_id"] is None


def test_validate_stores_nothing_and_warns(env):
    owner = env["owner"]
    ok = owner.post(f"{API}/validate", json={"graph": _graph(env), "inputs_schema": VLAN_INPUT})
    assert ok.status_code == 200
    assert ok.json() == {"valid": True, "fields": {}, "errors": [], "warnings": []}

    # Two changes of the same group with no order between them.
    side = {"steps": [_job("first", env["change"]), _job("second", env["undo"])], "links": []}
    warned = owner.post(f"{API}/validate", json={"graph": side}).json()
    assert warned["valid"] is True
    assert [(w["step"], w["code"]) for w in warned["warnings"]] == [("second", "parallel_commit")]

    for host, overlaps in ((env["h1"], True), (env["h2"], False)):
        sid = env["saved"](owner, f"Host {host}", inventory_group_id=None, host_ids=[host], commit=True)
        side["steps"][1] = _job("host", sid)
        result = owner.post(f"{API}/validate", json={"graph": side}).json()
        assert result["valid"]
        assert [w["code"] for w in result["warnings"]] == (["parallel_commit"] if overlaps else [])

    bad = owner.post(f"{API}/validate", json={"graph": {"steps": [_job("gone", 987654)]}}).json()
    assert bad["valid"] is False and [(e["step"], e["code"]) for e in bad["errors"]] == [("gone", "saved_job_missing")]
    assert _count() == 0
    assert env["viewer"].post(f"{API}/validate", json={"graph": _graph(env)}).status_code == 403


# ── Who may see, edit and delete ─────────────────────────────────────────────


def test_feature_and_write_level(env):
    owner, viewer, outsider = env["owner"], env["viewer"], env["outsider"]
    wid = _new(owner, env, visibility="everyone")

    # Even a workflow shared with everyone requires sign-in and the jobs feature.
    assert TestClient(app_module.app).get(API).status_code == 401
    assert outsider.get(API).status_code == 403
    assert outsider.get(f"{API}/{wid}").status_code == 403
    assert _create(outsider, env, name="No feature").status_code == 403

    # A reader sees it and changes nothing.
    assert [w["id"] for w in viewer.get(API).json()] == [wid]
    seen = viewer.get(f"{API}/{wid}").json()
    assert seen["can_edit"] is False and "access_group_ids" not in seen
    assert seen["can_start"] is False and seen["problems"] == []
    assert _create(viewer, env, name="Read only").status_code == 403
    assert viewer.post(API, json={"from_workflow_id": wid}).status_code == 403
    assert viewer.put(f"{API}/{wid}", json=_body(env, version=1, name="Changed")).status_code == 403
    assert viewer.delete(f"{API}/{wid}").status_code == 403
    assert _stored(wid)["name"] == "VLAN rollout" and _stored(wid)["version"] == 1 and _count() == 1


def test_read_only_owner_and_server_token_flags(env, monkeypatch):
    wid = _new(env["owner"], env)
    viewer_id, _ = _run(_user_access_group("wf-viewer"))
    edit = _body(env, version=1, owner_id=viewer_id)
    assert env["admin"].put(f"{API}/{wid}", json=edit).status_code == 200
    seen = env["viewer"].get(f"{API}/{wid}").json()
    assert not seen["can_edit"] and not seen["can_start"] and "access_group_ids" not in seen
    assert env["viewer"].delete(f"{API}/{wid}").status_code == 403

    monkeypatch.setattr(app_module, "APP_API_TOKEN", "workflow-test-token")
    token = TestClient(app_module.app, headers={"X-API-Token": "workflow-test-token"})
    for row in (token.get(API).json()[0], token.get(f"{API}/{wid}").json()):
        assert row["can_edit"] and not row["can_start"] and row["problems"] == []


@pytest.mark.parametrize("restriction", ["target", "run", "commit", "secret", "template", "runner"])
def test_shared_step_requires_launch_rights(env, restriction):
    owner, caller = env["owner"], env["mate"]
    sid = env["change"]
    if restriction == "target":
        caller = user_client(env["admin"], "wf-read-group", features=WRITE, read_groups=[env["g1"]])
    elif restriction in ("secret", "template"):
        _run(
            db.create_secret_variable(
                "wf_key", encrypt("Invented-Value-91"), usable_by={"roles": ["admin"], "groups": []}
            )
        )
        if restriction == "secret":
            _run(db.update_playbook(env["echo"], input_schema=[*SCHEMA, {"name": "key", "type": "secret"}]))
            sid = env["saved"](env["admin"], "Stored key", inputs={"vlan": 10, "key": "wf_key"})
        else:
            template = _run(db.create_template("wf-secret", "set key {{secret.wf_key}}"))
            sid = env["saved"](env["admin"], "Template key", template_id=template)
        owner = env["admin"]
    graph = {"steps": [_job("apply", sid)]}
    wid = _new(owner, env, visibility="everyone", graph=graph)
    if restriction in ("run", "commit"):
        rules = {restriction: {"roles": [], "groups": [env["owner_group"]]}}
        _run(db.update_playbook(env["echo"], permissions=rules))
        assert owner.get(f"{API}/{wid}").json()["can_start"]
    elif restriction == "runner":
        _run(db.update_playbook(env["echo"], filename="wf_missing_runner.py"))

    seen = caller.get(f"{API}/{wid}").json()
    assert seen["saved_jobs"]["apply"]["id"] == sid and not seen["can_start"]
    result = caller.post(f"{API}/validate", json={"graph": graph})
    assert not result.json()["valid"] and result.json()["errors"] == seen["problems"]
    assert "wf_key" not in result.text
    expected = {("apply", "saved_job_problem")}
    assert _steps(_create(caller, env, graph=graph)) == expected
    assert _steps(caller.post(API, json={"from_workflow_id": wid})) == expected
    assert _count() == 1


def test_a_private_workflow_is_unknown_to_another_user(env):
    owner, mate = env["owner"], env["mate"]
    wid = _new(owner, env)
    before = _stored(wid)

    assert mate.get(API).json() == []
    assert mate.get(f"{API}/{wid}").status_code == 404
    assert mate.get(f"{API}/{wid}").json() == mate.get(f"{API}/987654").json()
    assert mate.put(f"{API}/{wid}", json=_body(env, version=1, name="Taken")).status_code == 404
    assert mate.delete(f"{API}/{wid}").status_code == 404
    assert _stored(wid) == before

    # An admin sees, edits and deletes it; the owner stays.
    admin = env["admin"]
    assert [w["id"] for w in admin.get(API).json()] == [wid]
    assert admin.put(f"{API}/{wid}", json=_body(env, version=1, name="By admin")).status_code == 200
    stored = _stored(wid)
    assert stored["name"] == "By admin" and stored["owner_id"] == env["owner_id"] and stored["updated_by"] == "admin"
    assert admin.delete(f"{API}/{wid}").status_code == 200


def test_shared_with_an_access_group(env):
    owner, mate, viewer = env["owner"], env["mate"], env["viewer"]
    wid = _new(owner, env, visibility="groups", access_group_ids=[env["mate_group"]])

    assert [w["id"] for w in mate.get(API).json()] == [wid]
    seen = mate.get(f"{API}/{wid}").json()
    assert seen["can_edit"] is False and "access_group_ids" not in seen and seen["can_start"] is True
    # Seeing is not editing.
    assert mate.put(f"{API}/{wid}", json=_body(env, version=1, name="Mine now")).status_code == 403
    assert mate.delete(f"{API}/{wid}").status_code == 403
    assert _stored(wid)["name"] == "VLAN rollout"
    # Someone in no group it is shared with.
    assert viewer.get(API).json() == [] and viewer.get(f"{API}/{wid}").status_code == 404
    assert owner.get(f"{API}/{wid}").json()["access_group_ids"] == [env["mate_group"]]

    # Omitting sharing keeps it. Only an explicit change hides it.
    r = owner.put(f"{API}/{wid}", json=_body(env, version=1))
    assert r.status_code == 200 and _stored(wid)["visibility"] == "groups"
    assert _stored(wid)["access_group_ids"] == [env["mate_group"]]
    assert mate.get(f"{API}/{wid}").json()["version"] == 2
    r = owner.put(f"{API}/{wid}", json=_body(env, version=2, visibility="private"))
    assert r.status_code == 200 and _stored(wid)["access_group_ids"] == []
    assert mate.get(f"{API}/{wid}").status_code == 404 and mate.get(API).json() == []

    # A deleted access group leaves a shared workflow its owner's alone.
    edit = _body(env, version=3, visibility="groups", access_group_ids=[env["mate_group"]])
    assert owner.put(f"{API}/{wid}", json=edit).status_code == 200
    _run(db.delete_access_group(env["mate_group"]))
    assert _stored(wid)["visibility"] == "groups" and _stored(wid)["access_group_ids"] == []
    # Their features came with that group, so the feature check may answer first.
    assert mate.get(f"{API}/{wid}").status_code in (403, 404)
    assert owner.get(f"{API}/{wid}").status_code == 200


def test_a_step_outside_the_callers_scope_is_shown_without_its_saved_job(env):
    owner, scoped = env["owner"], env["scoped"]
    wid = _new(owner, env, visibility="everyone")

    seen = scoped.get(f"{API}/{wid}").json()
    assert seen["id"] == wid and seen["can_edit"] is False and seen["can_start"] is False
    assert set(seen["saved_jobs"].values()) == {None}
    assert {(p["step"], p["code"]) for p in seen["problems"]} == {
        (key, "saved_job_missing") for key in ("pre_check", "change", "post_check", "rollback")
    }
    text = scoped.get(f"{API}/{wid}").text + scoped.get(API).text
    assert "Add VLAN" not in text and "wf-core" not in text and "wf-echo" not in text

    # They cannot build a workflow on those saved jobs either, also not as a copy.
    assert _steps(_create(scoped, env, name="Out of scope")) >= {("change", "saved_job_missing")}
    assert _steps(scoped.post(API, json={"from_workflow_id": wid})) >= {("change", "saved_job_missing")}
    assert _count() == 1
    # One on a saved job in their own group is theirs to make.
    own = env["saved"](scoped, "Edge check", inventory_group_id=env["g2"])
    assert _create(scoped, env, graph={"steps": [_job("only", own)]}, inputs_schema=[]).status_code == 201


def test_only_an_admin_gives_a_new_owner(env):
    owner, admin = env["owner"], env["admin"]
    wid = _new(owner, env)
    r = owner.put(f"{API}/{wid}", json=_body(env, version=1, owner_id=env["mate_id"]))
    assert r.status_code == 403 and _stored(wid)["owner_id"] == env["owner_id"]
    r = admin.put(f"{API}/{wid}", json=_body(env, version=1, owner_id=987654))
    assert r.status_code == 422 and set(r.json()["detail"]["fields"]) == {"owner_id"}
    assert admin.put(f"{API}/{wid}", json=_body(env, version=1, owner_id=env["mate_id"])).status_code == 200
    stored = _stored(wid)
    assert stored["owner_id"] == env["mate_id"] and stored["owner_name"] == "wf-mate" and stored["version"] == 2
    assert owner.get(f"{API}/{wid}").status_code == 404
    assert env["mate"].get(f"{API}/{wid}").json()["can_edit"] is True


def test_delete_rechecks_access_after_ownership_changes(env, monkeypatch):
    wid = _new(env["owner"], env)
    delete = db.delete_workflow

    async def transfer_then_delete(workflow_id, **kwargs):
        # Interleave a real transfer between the route's read and its DELETE.
        row = await db.get_workflow(workflow_id)
        assert await db.update_workflow(
            workflow_id,
            row,
            expected_version=1,
            updated_by="admin",
            access_group_ids=None,
            owner=(env["mate_id"], "wf-mate"),
        )
        return await delete(workflow_id, **kwargs)

    monkeypatch.setattr(db, "delete_workflow", transfer_then_delete)
    assert env["owner"].delete(f"{API}/{wid}").status_code == 404
    assert env["mate"].get(f"{API}/{wid}").json()["version"] == 2


# ── Two editors, and an edit during a run ────────────────────────────────────


def test_an_edit_from_an_old_version_is_refused_with_the_new_content(env):
    owner, admin = env["owner"], env["admin"]
    wid = _new(owner, env)
    assert admin.put(f"{API}/{wid}", json=_body(env, version=1, name="Second editor")).status_code == 200

    r = owner.put(f"{API}/{wid}", json=_body(env, version=1, name="First editor"))
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "admin" in detail["message"]
    assert detail["workflow"]["name"] == "Second editor" and detail["workflow"]["version"] == 2
    assert _stored(wid)["name"] == "Second editor" and _stored(wid)["version"] == 2
    # After reading the new content the save goes through.
    assert owner.put(f"{API}/{wid}", json=_body(env, version=2, name="First editor")).status_code == 200
    # The database refuses a stale version too, when the edit lands after the read.
    fields = {**_stored(wid), "name": "raced"}
    assert not _run(db.update_workflow(wid, fields, expected_version=1, updated_by="x", access_group_ids=[]))
    assert _stored(wid)["name"] == "First editor" and _stored(wid)["version"] == 3


def _start(env, wid: int, **kw) -> int | None:
    return _run(db.create_workflow_run(wid, started_by_id=env["owner_id"], started_by="wf-owner", **kw))


def test_a_run_keeps_the_version_it_started_with(env):
    owner = env["owner"]
    wid = _new(owner, env)
    stored_graph = _stored(wid)["graph"]

    run_id = _start(env, wid, inputs={"vlan_id": 120}, expected_version=1)
    assert run_id is not None
    run = _run(db.get_workflow_run(run_id))
    assert run["workflow_id"] == wid and run["workflow_name"] == "VLAN rollout" and run["workflow_version"] == 1
    assert run["graph"] == stored_graph and run["inputs"] == {"vlan_id": 120}
    assert run["state"] == "running" and run["started_by"] == "wf-owner" and run["started_by_id"] == env["owner_id"]
    assert run["deadline_utc"] > run["started_at"]
    assert _stored(wid)["last_started_at"]

    # An admin edits the workflow while the owner's run has not ended.
    graph = _graph(env)
    graph["steps"] = graph["steps"][:3]
    graph["links"] = graph["links"][:2]
    edit = _body(env, version=1, name="VLAN rollout without rollback", graph=graph, exclusive=False)
    assert env["admin"].put(f"{API}/{wid}", json=edit).status_code == 200
    assert len(_stored(wid)["graph"]["steps"]) == 3 and _stored(wid)["version"] == 2

    after = _run(db.get_workflow_run(run_id))
    assert after == run
    assert [s["key"] for s in after["graph"]["steps"]] == ["pre_check", "change", "post_check", "rollback"]
    assert len(after["graph"]["links"]) == 4 and after["exclusive"] is True

    # A later start uses the new version; a start made from the old one is not stored.
    assert _start(env, wid, expected_version=1) is None
    later = _run(db.get_workflow_run(_start(env, wid, expected_version=2)))
    assert later["workflow_version"] == 2 and later["workflow_name"] == "VLAN rollout without rollback"
    assert len(later["graph"]["steps"]) == 3 and later["exclusive"] is False

    # The saved job of a step is deleted: the run's copy still names its steps.
    assert owner.delete(f"{SAVED}/{env['undo']}").status_code == 200
    assert _run(db.get_workflow_run(run_id)) == run

    # The workflow is deleted: both runs stay, with its name as text and no link.
    assert owner.delete(f"{API}/{wid}").status_code == 200
    gone = _run(db.get_workflow_run(run_id))
    assert gone["workflow_id"] is None and gone["workflow_name"] == "VLAN rollout"
    assert gone["workflow_version"] == 1 and gone["graph"] == run["graph"] and gone["state"] == "running"
    assert _run(db.get_workflow_run(later["id"]))["workflow_version"] == 2
    assert _start(env, wid) is None


def test_one_unfinished_run_of_an_exclusive_workflow(env):
    owner = env["owner"]
    wid = _new(owner, env)
    first = _start(env, wid)
    assert first is not None
    with pytest.raises(ValueError):
        _start(env, wid)
    # The refused start changed nothing, and an edit is still possible while the run goes on.
    assert _run(db.get_workflow_run(first))["state"] == "running"
    assert owner.put(f"{API}/{wid}", json=_body(env, version=1, exclusive=False)).status_code == 200
    # The run that exists is as it started; the new rule holds for later starts.
    assert _run(db.get_workflow_run(first))["exclusive"] is True
    later = _start(env, wid)
    assert later is not None and _run(db.get_workflow_run(later))["exclusive"] is False
