"""Saved jobs API (``/api/saved-jobs``): create, read, edit, delete, launch.

A launch makes every check a normal launch makes, for the person launching:
the ``jobs`` feature and its write level, the task's run and commit rules,
object scope, their own credential, secret rules and approval. A field that
is not open at launch is refused, never ignored. Covered with second users:
one the saved job is not shared with, one whose access group it is shared
with, one limited to other inventory groups and one who only reads jobs.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import routes.database as db
from netcontrol.chatops import dispatcher
from routes.crypto import encrypt
from routes.db.change_events import current_actor
from routes.runner import BasePlaybook, LogEvent, PlaybookResult, register_playbook

from mcp_helpers import admin_client, user_client
from query_counter import statements_counted

API = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write"]


@register_playbook
class _SavedJobEcho(BasePlaybook):
    filename = "saved_jobs_echo_test.py"
    display_name = "Saved jobs echo (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


@register_playbook
class _SavedJobOnce(_SavedJobEcho):
    # A task of its own file name: deleting it leaves no other task to link to.
    filename = "saved_jobs_once_test.py"
    display_name = "Saved jobs once (test)"


SCHEMA = [
    {"name": "vlan", "type": "integer", "label": "VLAN", "required": True, "min": 2, "max": 4094},
    {"name": "note", "type": "string", "label": "Note"},
    {"name": "key", "type": "secret", "label": "Key"},
]


def _run(coro):
    return asyncio.run(coro)


async def _user_access_group(username: str) -> tuple[int, int]:
    user = await db.get_user_by_username(username)
    return int(user["id"]), int((await db.get_user_group_ids(user["id"]))[0])


@pytest.fixture
def env(monkeypatch, request):
    import netcontrol.routes.state as state
    from netcontrol.routes import jobs as jobs_module

    admin = admin_client(monkeypatch, request)

    async def _no_queue():
        return None

    # These tests check what a launch accepts and stores; nothing is run.
    monkeypatch.setattr(jobs_module, "_process_job_queue", _no_queue)
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)

    async def _groups():
        g1 = await db.create_group("sj-core")
        g2 = await db.create_group("sj-edge")
        g3 = await db.create_group("sj-lab")
        return {
            "g1": g1,
            "g2": g2,
            "g3": g3,
            "h1": await db.add_host(g1, "sj-sw1", "192.0.2.11", address_confirmed=True),
            "h1b": await db.add_host(g1, "sj-sw2", "192.0.2.12", address_confirmed=True),
            "h2": await db.add_host(g2, "sj-sw3", "192.0.2.21", address_confirmed=True),
            "h3": await db.add_host(g3, "sj-sw4", "192.0.2.31", address_confirmed=True),
        }

    ctx = _run(_groups())
    ctx["admin"] = admin
    ctx["owner"] = user_client(admin, "sj-owner", features=WRITE)
    # Also manages their own credentials: one test deletes the one they chose.
    ctx["mate"] = user_client(admin, "sj-mate", features=[*WRITE, "credentials", "credentials.write", "chatops"])
    ctx["viewer"] = user_client(admin, "sj-viewer", features=["jobs"])
    ctx["scoped"] = user_client(admin, "sj-scoped", features=WRITE, write_groups=[ctx["g2"]])
    ctx["outsider"] = user_client(admin, "sj-outsider", features=["inventory"])

    async def _seed():
        out = {}
        for name in ("owner", "mate", "scoped"):
            user_id, group_id = await _user_access_group(f"sj-{name}")
            out[f"{name}_id"], out[f"{name}_group"] = user_id, group_id
            out[f"{name}_cred"] = await db.create_credential(f"sj-{name}-cred", "dev", encrypt("pw"), owner_id=user_id)
        admin_row = await db.get_user_by_username("admin")
        out["admin_cred"] = await db.create_credential("sj-admin-cred", "dev", encrypt("pw"), owner_id=admin_row["id"])
        out["echo"] = await db.create_playbook("sj-echo", _SavedJobEcho.filename, input_schema=SCHEMA)
        # Only the owner's access group may run this one.
        out["limited"] = await db.create_playbook(
            "sj-limited",
            _SavedJobEcho.filename,
            input_schema=SCHEMA,
            permissions={"run": {"roles": [], "groups": [out["owner_group"]]}},
        )
        # Everyone may dry-run this one; only the owner's access group commits.
        out["guarded"] = await db.create_playbook(
            "sj-guarded",
            _SavedJobEcho.filename,
            input_schema=SCHEMA,
            permissions={"commit": {"roles": [], "groups": [out["owner_group"]]}},
        )
        out["gated"] = await db.create_playbook(
            "sj-gated", _SavedJobEcho.filename, input_schema=SCHEMA, approval_required=True
        )
        out["tpl"] = await db.create_template("sj-plain", "show version")
        out["tpl2"] = await db.create_template("sj-other", "show clock")
        await db.create_secret_variable(
            "sj_admin_key", encrypt("Invented-Value-91"), usable_by={"roles": ["admin"], "groups": []}
        )
        return out

    ctx.update(_run(_seed()))
    return ctx


def _fields(r) -> dict:
    return r.json()["detail"]["fields"]


def _create(client, env, **over):
    body = {"name": "Nightly VLAN", "playbook_id": env["echo"], "inventory_group_id": env["g1"], "inputs": {"vlan": 10}}
    body.update(over)
    return client.post(API, json=body)


def _new(client, env, **over) -> int:
    r = _create(client, env, **over)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _launch(client, saved_job_id: int, version: int = 1, **body):
    return client.post(f"{API}/{saved_job_id}/launch", json={"version": version, **body})


def _job_count() -> int:
    return len(_run(db.get_all_jobs(limit=500)))


def _job(job_id: int) -> dict:
    return _run(db.get_job(job_id))


def _stored(saved_job_id: int) -> dict | None:
    return _run(db.get_saved_job(saved_job_id))


@pytest.fixture
def ansible_task(env, monkeypatch):
    from netcontrol.routes import jobs

    seen = []

    async def execute(**kwargs):
        seen.append(kwargs["selected_environment"])
        return PlaybookResult(status="success", hosts_ok=1, hosts_failed=0, hosts_skipped=0)

    monkeypatch.setattr(jobs, "ANSIBLE_RUNNER_AVAILABLE", True)
    monkeypatch.setattr(jobs, "execute_ansible_playbook", execute, raising=False)
    admin = env["admin"]
    task = admin.post("/api/playbooks", json={
        "name": "Read interfaces", "type": "ansible", "filename": "read_interfaces.yml",
        "content": "- hosts: all\n  tasks: []\n",
    })
    assert task.status_code == 201, task.text
    return task.json()["id"], seen


def _start_ansible(admin, job_id):
    from netcontrol.routes import jobs

    async def start():
        assert await jobs._prepare_and_start(await db.get_job(job_id))
        task = jobs._running_job_tasks.get(job_id)
        if task:
            await task

    admin.raw.portal.call(start)
    return _job(job_id)


def test_ansible_task_default_and_legacy_null_use_builtin(env, ansible_task):
    admin = env["admin"]
    task, seen = ansible_task
    assert admin.get(f"/api/playbooks/{task}").json()["ansible_environment_id"] == 0

    async def legacy_task():
        conn = await db.get_db()
        try:
            await conn.execute("UPDATE playbooks SET ansible_environment_id=NULL WHERE id=?", (task,))
            await conn.commit()
        finally:
            await conn.close()

    admin.raw.portal.call(legacy_task)
    launch = admin.post("/api/jobs/launch", json={
        "playbook_id": task, "inventory_group_id": env["g1"], "credential_id": env["admin_cred"],
    })
    assert launch.status_code == 201, launch.text
    job = _start_ansible(admin, launch.json()["job_id"])
    assert job["status"] == "success" and job["ansible_environment_id"] == 0
    assert job["ansible_environment_name"] == "Built-in"
    assert job["ansible_environment_version"] == seen[0]["version"] > 0


def test_saved_ansible_job_inherits_or_overrides_and_snapshots_at_start(env, ansible_task):
    admin = env["admin"]
    task, seen = ansible_task
    pins = {"ansible_core": "2.22.1", "collections": [], "packages": []}
    custom, _ = _run(db.save_ansible_environment("Network", "", pins))
    inherited = _new(admin, env, playbook_id=task, inputs={})
    assert admin.put(f"/api/playbooks/{task}", json={"ansible_environment_id": custom}).status_code == 200
    explicit = _new(admin, env, name="Use release", playbook_id=task, inputs={}, ansible_environment_id=0)
    assert admin.get(f"{API}/{explicit}").json()["ansible_environment_id"] == 0
    first = _launch(admin, inherited, credential_id=env["admin_cred"]).json()["job_id"]
    second = _launch(admin, explicit, credential_id=env["admin_cred"]).json()["job_id"]
    # A task edit doesn't redirect the queue. New pins before start do take effect.
    assert admin.put(f"/api/playbooks/{task}", json={"ansible_environment_id": 0}).status_code == 200
    updated = {**pins, "ansible_core": "2.21.1"}
    _run(db.save_ansible_environment("Network", "", updated, custom, 1))
    assert _start_ansible(admin, first)["status"] == "success"
    assert _start_ansible(admin, second)["status"] == "success"
    assert _run(db.start_ansible_job(first)) is None
    assert [s["id"] for s in seen] == [custom, 0]
    assert seen[0]["pins"] == updated
    _run(db.delete_ansible_environment(custom, 2))
    history = admin.get(f"/api/jobs/{first}").json()
    assert history["ansible_environment_id"] == custom
    assert history["ansible_environment_name"] == "Network" and history["ansible_environment_version"] == 2


def test_saved_ansible_override_requires_admin_and_never_falls_back_after_removal(env, ansible_task):
    task, seen = ansible_task
    admin, mate = env["admin"], env["mate"]
    pins = {"ansible_core": "2.22.1", "collections": [], "packages": []}
    custom, _ = _run(db.save_ansible_environment("Lab", "", pins))
    fields = dict(playbook_id=task, inputs={}, ansible_environment_id=custom, visibility="everyone")
    assert _create(mate, env, **fields).status_code == 403
    saved = _new(admin, env, **fields)
    assert _launch(mate, saved, credential_id=env["mate_cred"]).status_code == 403
    queued = _launch(admin, saved, credential_id=env["admin_cred"]).json()["job_id"]
    assert _job(queued)["ansible_environment_id"] == custom
    _run(db.delete_ansible_environment(custom, 1))
    count = _job_count()
    assert _launch(admin, saved, credential_id=env["admin_cred"]).status_code == 409
    assert _job_count() == count
    assert _start_ansible(admin, queued)["end_reason"] == "not_started"
    assert not seen
    edit = {**fields, "version": 1, "name": "Use default", "inventory_group_id": env["g1"]}
    assert admin.put(f"{API}/{saved}", json=edit).status_code == 404
    edit["ansible_environment_id"] = None
    assert admin.put(f"{API}/{saved}", json=edit).status_code == 200
    assert _launch(admin, saved, version=1).status_code == 409
    replacement = _launch(admin, saved, version=2, credential_id=env["admin_cred"]).json()["job_id"]
    assert _job(replacement)["ansible_environment_id"] == 0
    assert _run(db.cancel_job(replacement, "admin"))
    assert _run(db.start_ansible_job(replacement)) is None
    assert _job(replacement)["ansible_environment_version"] is None


def _delete_task(filename: str) -> None:
    """Delete every task with ``filename``: the one a test made and the one
    the first start adds for each registered task class."""

    async def _all():
        for row in await db.get_all_playbooks():
            if row["filename"] == filename:
                await db.delete_playbook(row["id"])

    _run(_all())


def _edit_body(env, version: int, **over) -> dict:
    body = {
        "version": version,
        "name": "Nightly VLAN",
        "playbook_id": env["echo"],
        "inventory_group_id": env["g1"],
        "inputs": {"vlan": 10},
    }
    body.update(over)
    return body


# ── ChatOps presets ─────────────────────────────────────────────────────────

PRESETS = "/api/admin/chatops/presets"


@pytest.fixture
def chat(env, monkeypatch):
    from netcontrol.routes import state

    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    _run(
        db.create_chatops_user_mapping(
            platform="slack", chat_user_id="U0LABMATE", chat_label="", user_id=env["mate_id"], created_by="admin"
        )
    )

    async def send(command):
        user = await dispatcher.resolve_user("slack", ["U0LABMATE"])
        return await dispatcher.handle(user, command, ["run", "job"])

    return lambda command: _run(send(command))


def test_chat_saved_job_uses_mapped_credential_and_preset_mode(env, chat):
    sid = _new(
        env["owner"],
        env,
        visibility="groups",
        access_group_ids=[env["mate_group"]],
        credential_id=env["owner_cred"],
        commit=True,
        priority=3,
        template_id=env["tpl"],
    )
    body = {"name": "lab preview", "saved_job_id": sid}
    assert env["mate"].post(PRESETS, json=body).status_code == 403
    assert not chat("run lab preview").ok
    admin = env["admin"]
    assert admin.post(PRESETS, json={"name": "empty"}).status_code == 422
    assert admin.post(PRESETS, json={**body, "job_id": 1}).status_code == 422
    assert admin.post(PRESETS, json={**body, "saved_job_version": 2}).status_code == 409
    created = admin.post(PRESETS, json={**body, "saved_job_version": 1})
    assert created.status_code == 201, created.text
    assert created.json()["saved_job_id"] == sid and created.json()["source_job_id"] is None
    assert chat("run").items == ["lab preview (dry run): sj-echo"]
    before = _job_count()
    refused = chat("run lab preview")
    assert not refused.ok and "credential" in refused.text and _job_count() == before
    assert env["mate"].put(f"{API}/{sid}/credential", json={"credential_id": env["mate_cred"]}).status_code == 200
    reply = chat("run Lab Preview")
    assert reply.ok and reply.public and _job_count() == before + 1
    job = _job(int(reply.actions[0].command.split()[1]))
    assert job["saved_job_id"] == sid and job["launched_by"] == "sj-mate"
    assert job["dry_run"] and job["credential_id"] == env["mate_cred"]
    assert job["template_id"] == env["tpl"] and job["priority"] == 3
    assert json.loads(job["parameters"]) == {"vlan": 10}
    assert _stored(sid)["last_launched_at"]


def test_chat_private_and_deleted_saved_job(env, chat):
    sid = _new(env["owner"], env)
    body = {"name": "private task", "saved_job_id": sid, "commit": True}
    assert env["admin"].post(PRESETS, json=body).status_code == 201
    before = _job_count()
    assert not chat("run").items
    for command in ("run private task", "run private task confirm"):
        denied = chat(command)
        assert not denied.ok and "no approved job preset" in denied.text and not denied.actions
    assert env["owner"].delete(f"{API}/{sid}").status_code == 200
    preset = env["admin"].get(PRESETS).json()[0]
    assert preset["saved_job_id"] is None and preset["saved_job_missing"]
    assert "no longer exists" in chat("run private task confirm").text
    assert _job_count() == before


@pytest.mark.parametrize("task", ["gated", "guarded", "limited"])
def test_chat_commit_confirmation_checks_launcher_and_approval(env, chat, task):
    sid = _new(env["owner"], env, visibility="everyone", playbook_id=env[task])
    assert _run(db.set_saved_job_credential(sid, env["mate_id"], env["mate_cred"]))
    body = {"name": "change lab", "saved_job_id": sid, "commit": True}
    assert env["admin"].post(PRESETS, json=body).status_code == 201
    preset = env["admin"].get(PRESETS).json()[0]
    before = _job_count()
    prompt = chat("run change lab")
    assert prompt.actions[0].danger and prompt.actions[0].command == (
        f'run "change lab" confirm:{preset["id"]}:{sid}:1'
    )
    assert _job_count() == before
    reply = chat(prompt.actions[0].command)
    if task == "gated":
        assert reply.ok and "awaiting approval" in reply.title and _job_count() == before + 1
        job = _job(int(reply.actions[0].command.split()[1]))
        assert not job["dry_run"] and job["status"] == "pending_approval"
    else:
        assert not reply.ok and "not allowed" in reply.text and _job_count() == before


def test_chat_saved_job_checks_secret_use_without_echoing_inputs(env, chat):
    sid = _new(env["admin"], env, visibility="everyone", inputs={"vlan": 10, "key": "sj_admin_key"})
    assert _run(db.set_saved_job_credential(sid, env["mate_id"], env["mate_cred"]))
    assert env["admin"].post(PRESETS, json={"name": "lab key", "saved_job_id": sid}).status_code == 201
    before = _job_count()
    reply = chat("run lab key")
    assert not reply.ok and "sj_admin_key" not in reply.plain() and _job_count() == before


def test_chat_confirmation_does_not_authorize_an_edit(env, chat):
    sid = _new(env["owner"], env, visibility="everyone")
    assert _run(db.set_saved_job_credential(sid, env["mate_id"], env["mate_cred"]))
    body = {"name": "change lab", "saved_job_id": sid, "commit": True}
    assert env["admin"].post(PRESETS, json=body).status_code == 201
    before = _job_count()
    confirm = chat("run change lab").actions[0].command
    edit = _edit_body(env, 1, inventory_group_id=env["g2"], visibility="everyone")
    assert env["owner"].put(f"{API}/{sid}", json=edit).status_code == 200
    assert env["admin"].get(PRESETS).json()[0]["saved_job_changed"]
    refused = chat(confirm)
    assert not refused.ok and "changed" in refused.text and _job_count() == before


# ── Create, read, edit, delete ───────────────────────────────────────────────


def test_saved_job_reads_skip_updates_when_tasks_are_linked(env, monkeypatch):
    owner = env["owner"]
    sid = _new(owner, env)
    # Count the owner's requests, excluding unrelated writes by background loops.
    with statements_counted(monkeypatch, only=lambda _: current_actor.get() == "sj-owner") as statements:
        assert [row["id"] for row in owner.get(API).json()] == [sid]
        assert owner.get(f"{API}/{sid}").json()["playbook_id"] == env["echo"]
    assert any("from saved_jobs" in sql.lower() for sql in statements)
    assert not [sql for sql in statements if sql.lstrip().upper().startswith("UPDATE")]


def test_create_read_edit_delete(env):
    owner = env["owner"]
    sid = _new(owner, env, description="every night", credential_id=env["owner_cred"], template_id=env["tpl"])

    listed = owner.get(API).json()
    assert [s["id"] for s in listed] == [sid]
    one = owner.get(f"{API}/{sid}").json()
    assert one["name"] == "Nightly VLAN" and one["owner_name"] == "sj-owner"
    assert one["visibility"] == "private" and one["can_edit"] is True and one["access_group_ids"] == []
    assert one["playbook_name"] == "sj-echo" and one["target_name"] == "sj-core" and one["template_name"] == "sj-plain"
    assert one["parameters"] == {"vlan": 10} and one["commit"] is False and one["priority"] == 2
    assert one["prompt"] == {"targets": False, "template": False, "priority": False, "inputs": []}
    assert one["problems"] == [] and one["version"] == 1
    assert one["my_credential"] == {"id": env["owner_cred"], "name": "sj-owner-cred"}
    assert [f["name"] for f in one["input_schema"]] == ["vlan", "note", "key"]
    # No credential is stored on the saved job itself.
    assert "credential_id" not in _stored(sid)

    r = owner.put(f"{API}/{sid}", json=_edit_body(env, 1, name="Weekly VLAN", inputs={"vlan": 20}, priority=3))
    assert r.status_code == 200, r.text
    assert r.json() == {"id": sid, "version": 2}
    after = owner.get(f"{API}/{sid}").json()
    assert after["name"] == "Weekly VLAN" and after["parameters"] == {"vlan": 20} and after["priority"] == 3
    assert after["template_id"] is None and after["updated_by"] == "sj-owner"
    # An edit keeps the owner and every user's remembered credential.
    assert after["owner_name"] == "sj-owner" and after["my_credential"]["id"] == env["owner_cred"]

    assert owner.delete(f"{API}/{sid}").status_code == 200
    assert owner.get(f"{API}/{sid}").status_code == 404
    assert owner.get(API).json() == []


def test_name_rules(env):
    owner, mate = env["owner"], env["mate"]
    _new(owner, env)
    r = _create(owner, env, name="nightly vlan")
    assert r.status_code == 422 and set(_fields(r)) == {"name"}
    # Another owner may use the same name: a private saved job is not revealed.
    _new(mate, env)
    for bad in ("", " ", "-starts-with-dash", "x" * 81, "semi;colon"):
        r = _create(owner, env, name=bad)
        assert r.status_code == 422, bad


def test_save_refuses_what_its_author_could_not_launch(env):
    owner, mate = env["owner"], env["mate"]
    # An unknown task, a missing required input, two target forms, no target.
    assert _create(owner, env, name="a", playbook_id=987654).status_code == 404
    r = _create(owner, env, name="b", inputs={})
    assert r.status_code == 422 and set(_fields(r)) == {"vlan"}
    r = _create(owner, env, name="c", host_ids=[env["h1"]])
    assert r.status_code == 422 and set(_fields(r)) == {"targets"}
    r = owner.post(API, json={"name": "d", "playbook_id": env["echo"], "inputs": {"vlan": 10}})
    assert r.status_code == 422 and set(_fields(r)) == {"targets"}
    # A changeable input the task does not have.
    r = _create(owner, env, name="e", prompt={"inputs": ["nope"]})
    assert r.status_code == 422 and set(_fields(r)) == {"prompt"}
    # A missing inventory group, instruction set and access group.
    assert _create(owner, env, name="f", inventory_group_id=987654).status_code == 404
    assert _create(owner, env, name="g", template_id=987654).status_code == 404
    r = _create(owner, env, name="h", visibility="groups", access_group_ids=[987654])
    assert r.status_code == 422 and set(_fields(r)) == {"access_group_ids"}
    # A task the saver may not run; a commit default the saver may not commit.
    assert _create(mate, env, name="i", playbook_id=env["limited"]).status_code == 403
    assert _create(mate, env, name="j", playbook_id=env["guarded"], commit=True).status_code == 403
    assert _create(mate, env, name="k", playbook_id=env["guarded"]).status_code == 201
    # A secret the saver may not use reads as one that does not exist.
    r = _create(owner, env, name="l", inputs={"vlan": 10, "key": "sj_admin_key"})
    assert r.status_code == 422 and set(_fields(r)) == {"key"}
    # Another user's credential is never remembered.
    assert _create(mate, env, name="m", credential_id=env["owner_cred"]).status_code == 403
    assert [s["name"] for s in owner.get(API).json()] == []


# ── Feature permissions ──────────────────────────────────────────────────────


def test_feature_and_write_level(env):
    owner, viewer, outsider = env["owner"], env["viewer"], env["outsider"]
    sid = _new(owner, env, visibility="everyone")
    before = _stored(sid)

    # Without the jobs feature: nothing.
    assert outsider.get(API).status_code == 403
    assert outsider.get(f"{API}/{sid}").status_code == 403
    assert _launch(outsider, sid).status_code == 403

    # jobs without its write level: read only.
    assert [s["id"] for s in viewer.get(API).json()] == [sid]
    assert viewer.get(f"{API}/{sid}").json()["can_edit"] is False
    jobs = _job_count()
    assert _create(viewer, env, name="mine").status_code == 403
    assert viewer.put(f"{API}/{sid}", json=_edit_body(env, 1, name="taken")).status_code == 403
    assert viewer.delete(f"{API}/{sid}").status_code == 403
    assert _launch(viewer, sid).status_code == 403
    assert viewer.put(f"{API}/{sid}/credential", json={"credential_id": None}).status_code == 403
    assert _stored(sid) == before and _job_count() == jobs


# ── Who may see, use and edit ────────────────────────────────────────────────


def test_private_saved_job_is_unknown_to_a_second_user(env):
    owner, mate, admin = env["owner"], env["mate"], env["admin"]
    sid = _new(owner, env)
    before = _stored(sid)
    unknown = mate.get(f"{API}/987654")
    assert unknown.status_code == 404

    jobs = _job_count()
    assert mate.get(API).json() == []
    for r in (
        mate.get(f"{API}/{sid}"),
        mate.put(f"{API}/{sid}", json=_edit_body(env, 1, name="stolen")),
        mate.delete(f"{API}/{sid}"),
        _launch(mate, sid, credential_id=env["mate_cred"]),
        mate.put(f"{API}/{sid}/credential", json={"credential_id": env["mate_cred"]}),
    ):
        assert r.status_code == 404, r.text
        assert r.json() == unknown.json()
    assert _stored(sid) == before and _job_count() == jobs
    assert _run(db.get_saved_job(sid, viewer_id=env["mate_id"]))["my_credential_id"] is None

    # An admin sees and edits every saved job.
    assert [s["id"] for s in admin.get(API).json()] == [sid]
    assert admin.get(f"{API}/{sid}").json()["can_edit"] is True
    assert admin.put(f"{API}/{sid}", json=_edit_body(env, 1, description="checked")).status_code == 200
    assert _stored(sid)["owner_id"] == env["owner_id"]


def test_shared_with_an_access_group(env):
    owner, mate, scoped = env["owner"], env["mate"], env["scoped"]
    sid = _new(owner, env, inventory_group_id=env["g2"], visibility="groups", access_group_ids=[env["mate_group"]])

    # The member sees and uses it, cannot edit it, and is not told who else it is shared with.
    seen = mate.get(f"{API}/{sid}").json()
    assert seen["can_edit"] is False and "access_group_ids" not in seen
    assert [s["id"] for s in mate.get(API).json()] == [sid]
    assert mate.put(f"{API}/{sid}", json=_edit_body(env, 1, name="mine now")).status_code == 403
    assert mate.delete(f"{API}/{sid}").status_code == 403
    assert _stored(sid)["name"] == "Nightly VLAN"
    r = _launch(mate, sid, credential_id=env["mate_cred"])
    assert r.status_code == 201, r.text

    # A user in another access group: unknown, though the targets are theirs.
    assert scoped.get(API).json() == []
    assert scoped.get(f"{API}/{sid}").status_code == 404
    jobs = _job_count()
    assert _launch(scoped, sid, credential_id=env["scoped_cred"]).status_code == 404
    assert _job_count() == jobs

    # Only an admin gives it a new owner.
    assert owner.put(f"{API}/{sid}", json=_edit_body(env, 1, owner_id=env["mate_id"])).status_code == 403
    assert _stored(sid)["owner_id"] == env["owner_id"]

    # The last access group deleted: back to its owner and admins, not open to all.
    _run(db.delete_access_group(env["mate_group"]))
    assert _stored(sid)["visibility"] == "groups" and _stored(sid)["access_group_ids"] == []
    assert mate.get(f"{API}/{sid}").status_code in (403, 404)
    assert [s["id"] for s in owner.get(API).json()] == [sid]


def test_object_scope_hides_a_saved_job_on_other_groups(env):
    owner, scoped = env["owner"], env["scoped"]
    core = _new(owner, env, name="core", visibility="everyone")
    hosts = _new(
        owner, env, name="hosts", visibility="everyone", inventory_group_id=None, host_ids=[env["h1"], env["h2"]]
    )
    edge = _new(owner, env, name="edge", visibility="everyone", inventory_group_id=env["g2"], prompt={"targets": True})
    before = _stored(core)

    # Shared with everyone, but a target is outside the user's inventory groups.
    assert [s["id"] for s in scoped.get(API).json()] == [edge]
    jobs = _job_count()
    unknown = scoped.get(f"{API}/987654").json()
    for sid in (core, hosts):
        for r in (
            scoped.get(f"{API}/{sid}"),
            _launch(scoped, sid, credential_id=env["scoped_cred"]),
            scoped.put(f"{API}/{sid}/credential", json={"credential_id": env["scoped_cred"]}),
            scoped.delete(f"{API}/{sid}"),
        ):
            assert r.status_code == 404, r.text
            assert r.json() == unknown
    assert _stored(core) == before and _job_count() == jobs

    # In scope: launched by them, on their own credential.
    r = _launch(scoped, edge, credential_id=env["scoped_cred"])
    assert r.status_code == 201, r.text
    job = _job(r.json()["job_id"])
    assert job["launched_by"] == "sj-scoped" and job["credential_id"] == env["scoped_cred"]

    # An open targets field does not reach past the launcher's scope.
    jobs = _job_count()
    r = _launch(scoped, edge, credential_id=env["scoped_cred"], targets={"inventory_group_id": env["g1"]})
    assert r.status_code == 404, r.text
    r = _launch(scoped, edge, credential_id=env["scoped_cred"], targets={"ad_hoc_ips": ["203.0.113.9"]})
    assert r.status_code == 403, r.text
    assert _job_count() == jobs

    # Nor does saving one.
    assert _create(scoped, env, name="reach").status_code == 404
    assert _create(scoped, env, name="mine", inventory_group_id=env["g2"]).status_code == 201


# ── Launching ────────────────────────────────────────────────────────────────


def test_launch_stores_an_ordinary_job_of_the_launcher(env):
    owner = env["owner"]
    sid = _new(owner, env, credential_id=env["owner_cred"], template_id=env["tpl"], priority=3)

    r = _launch(owner, sid)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "queued" and r.json()["saved_job_id"] == sid
    job = _job(r.json()["job_id"])
    assert job["saved_job_id"] == sid and job["launched_by"] == "sj-owner"
    assert job["playbook_id"] == env["echo"] and job["inventory_group_id"] == env["g1"]
    assert job["credential_id"] == env["owner_cred"] and job["template_id"] == env["tpl"]
    assert job["dry_run"] == 1 and job["priority"] == 3 and job["template_sha256"]
    assert json.loads(job["parameters"]) == {"vlan": 10}
    assert owner.get(f"{API}/{sid}").json()["last_launched_at"]

    # The mode is always the launcher's choice.
    live = _job(_launch(owner, sid, commit=True).json()["job_id"])
    assert live["dry_run"] == 0

    # Deleting the saved job leaves its jobs, without the link.
    assert owner.delete(f"{API}/{sid}").status_code == 200
    assert _job(job["id"])["saved_job_id"] is None and _job(job["id"])["status"] == "queued"


def test_task_run_and_commit_rules_are_the_launchers(env):
    owner, mate = env["owner"], env["mate"]
    limited = _new(owner, env, name="limited", playbook_id=env["limited"], visibility="everyone")
    guarded = _new(owner, env, name="guarded", playbook_id=env["guarded"], visibility="everyone", commit=True)

    jobs = _job_count()
    # The task's run rule does not allow the launcher.
    assert _launch(mate, limited, credential_id=env["mate_cred"]).status_code == 403
    # Its commit rule does not either: the saved default is commit.
    assert _launch(mate, guarded, credential_id=env["mate_cred"]).status_code == 403
    assert _launch(mate, guarded, credential_id=env["mate_cred"], commit=True).status_code == 403
    assert _job_count() == jobs
    # A dry run is theirs to make.
    r = _launch(mate, guarded, credential_id=env["mate_cred"], commit=False)
    assert r.status_code == 201, r.text
    assert _job(r.json()["job_id"])["dry_run"] == 1
    # The owner passes both.
    assert _launch(owner, limited, credential_id=env["owner_cred"]).status_code == 201
    assert _job(_launch(owner, guarded, credential_id=env["owner_cred"]).json()["job_id"])["dry_run"] == 0


def test_each_launcher_uses_their_own_credential(env, monkeypatch):
    import netcontrol.routes.state as state

    owner, mate, admin = env["owner"], env["mate"], env["admin"]
    sid = _new(owner, env, visibility="everyone", credential_id=env["owner_cred"])

    # No credential of theirs yet: asked for one, nothing queued.
    jobs = _job_count()
    r = _launch(mate, sid)
    assert r.status_code == 422 and set(_fields(r)) == {"credential_id"}
    # Never the owner's.
    assert _launch(mate, sid, credential_id=env["owner_cred"]).status_code == 403
    assert mate.put(f"{API}/{sid}/credential", json={"credential_id": env["owner_cred"]}).status_code == 403
    assert _job_count() == jobs
    assert mate.get(f"{API}/{sid}").json()["my_credential"] is None

    # One launch without remembering it, then one that does.
    r = _launch(mate, sid, credential_id=env["mate_cred"], remember_credential=False)
    assert r.status_code == 201 and _job(r.json()["job_id"])["credential_id"] == env["mate_cred"]
    assert mate.get(f"{API}/{sid}").json()["my_credential"] is None
    assert _launch(mate, sid, credential_id=env["mate_cred"]).status_code == 201
    r = _launch(mate, sid)
    assert r.status_code == 201, r.text
    job = _job(r.json()["job_id"])
    assert job["credential_id"] == env["mate_cred"] and job["launched_by"] == "sj-mate"

    # Each reader is answered only their own.
    assert mate.get(f"{API}/{sid}").json()["my_credential"] == {"id": env["mate_cred"], "name": "sj-mate-cred"}
    assert owner.get(f"{API}/{sid}").json()["my_credential"]["id"] == env["owner_cred"]
    assert admin.get(f"{API}/{sid}").json()["my_credential"] is None
    assert [s["my_credential"] for s in admin.get(API).json()] == [None]

    # The default credential counts only for the user who owns it.
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", env["owner_cred"])
    r = _launch(admin, sid)
    assert r.status_code == 422 and set(_fields(r)) == {"credential_id"}
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", env["admin_cred"])
    r = _launch(admin, sid)
    assert r.status_code == 201, r.text
    assert _job(r.json()["job_id"])["credential_id"] is None

    # Forgetting it asks again.
    assert mate.put(f"{API}/{sid}/credential", json={"credential_id": None}).json() == {"my_credential": None}
    assert _launch(mate, sid).status_code == 422


def test_a_deleted_credential_is_asked_for_again(env):
    owner, mate = env["owner"], env["mate"]
    sid = _new(owner, env, visibility="everyone", credential_id=env["owner_cred"])
    assert mate.put(f"{API}/{sid}/credential", json={"credential_id": env["mate_cred"]}).status_code == 200

    usage = {u["kind"]: u for u in mate.get(f"/api/credentials/{env['mate_cred']}/usage").json()}
    assert usage["saved_jobs"]["count"] == 1 and usage["saved_jobs"]["effect"] == "cleared"
    assert usage["saved_jobs"]["items"] == []

    assert mate.delete(f"/api/credentials/{env['mate_cred']}").status_code == 200
    assert mate.get(f"{API}/{sid}").json()["my_credential"] is None
    r = _launch(mate, sid)
    assert r.status_code == 422 and set(_fields(r)) == {"credential_id"}
    # A credential that does not exist.
    assert _launch(mate, sid, credential_id=env["mate_cred"]).status_code == 404
    # The owner's choice is untouched.
    assert _launch(owner, sid).status_code == 201


def test_a_field_that_is_not_open_is_refused(env):
    owner = env["owner"]
    sid = _new(owner, env, credential_id=env["owner_cred"])
    jobs = _job_count()
    for body, field in (
        ({"priority": 4}, "priority"),
        ({"targets": {"inventory_group_id": env["g2"]}}, "targets"),
        ({"template_id": env["tpl"]}, "template_id"),
        ({"template_id": None}, "template_id"),
        ({"inputs": {"vlan": 20}}, "vlan"),
        ({"inputs": {"note": "x"}}, "note"),
    ):
        r = _launch(owner, sid, **body)
        assert r.status_code == 422, r.text
        assert set(_fields(r)) == {field}
    r = _launch(owner, sid, priority=4, inputs={"vlan": 20})
    assert set(_fields(r)) == {"priority", "vlan"}
    # Fields a launch never takes.
    for extra in ({"name": "other"}, {"playbook_id": env["limited"]}, {"visibility": "everyone"}):
        assert _launch(owner, sid, **extra).status_code == 422
    assert _job_count() == jobs
    stored = _stored(sid)
    assert stored["priority"] == 2 and stored["parameters"] == {"vlan": 10} and stored["version"] == 1


def test_open_fields_take_the_launchers_values(env):
    owner = env["owner"]
    sid = _new(
        owner,
        env,
        credential_id=env["owner_cred"],
        template_id=env["tpl"],
        inputs={"vlan": 10, "note": "kept"},
        prompt={"targets": True, "template": True, "priority": True, "inputs": ["vlan"]},
    )
    r = _launch(
        owner,
        sid,
        priority=4,
        template_id=env["tpl2"],
        inputs={"vlan": 20},
        targets={"host_ids": [env["h2"]]},
    )
    assert r.status_code == 201, r.text
    job = _job(r.json()["job_id"])
    assert job["priority"] == 4 and job["template_id"] == env["tpl2"]
    assert json.loads(job["host_ids"]) == [env["h2"]]
    assert json.loads(job["parameters"]) == {"vlan": 20, "note": "kept"}

    # An input that stays fixed is still refused, and a bad value is the launch's 422.
    assert set(_fields(_launch(owner, sid, inputs={"note": "x"}))) == {"note"}
    r = _launch(owner, sid, inputs={"vlan": 99999})
    assert r.status_code == 422 and set(_fields(r)) == {"vlan"}
    assert _launch(owner, sid, targets={"inventory_group_id": env["g1"], "host_ids": [env["h1"]]}).status_code == 422
    # The saved job itself is unchanged.
    stored = _stored(sid)
    assert stored["inventory_group_id"] == env["g1"] and stored["template_id"] == env["tpl"]
    assert stored["parameters"] == {"vlan": 10, "note": "kept"} and stored["version"] == 1


def test_secret_rule_and_approval_are_the_launchers(env):
    admin, mate = env["admin"], env["mate"]
    secret = _new(admin, env, name="keyed", visibility="everyone", inputs={"vlan": 10, "key": "sj_admin_key"})
    # The reference is stored, never a value.
    assert _stored(secret)["parameters"] == {"vlan": 10, "key": "sj_admin_key"}
    jobs = _job_count()
    r = _launch(mate, secret, credential_id=env["mate_cred"])
    assert r.status_code == 422 and set(_fields(r)) == {"key"}
    assert "sj_admin_key" not in r.text
    assert _job_count() == jobs
    r = _launch(admin, secret, credential_id=env["admin_cred"])
    assert r.status_code == 201, r.text
    assert json.loads(_job(r.json()["job_id"])["parameters"])["key"] == "{{secret.sj_admin_key}}"

    gated = _new(admin, env, name="gated", playbook_id=env["gated"], visibility="everyone")
    r = _launch(mate, gated, credential_id=env["mate_cred"])
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending_approval"
    assert _job(r.json()["job_id"])["status"] == "pending_approval"


def test_changed_since_the_launcher_looked(env):
    owner, mate, admin = env["owner"], env["mate"], env["admin"]
    sid = _new(owner, env, visibility="everyone", credential_id=env["owner_cred"])
    assert (
        owner.put(f"{API}/{sid}", json=_edit_body(env, 1, visibility="everyone", inputs={"vlan": 30})).status_code
        == 200
    )

    jobs = _job_count()
    r = _launch(mate, sid, version=1, credential_id=env["mate_cred"], commit=True)
    assert r.status_code == 409, r.text
    assert "sj-owner" in r.json()["detail"]["message"]
    assert r.json()["detail"]["saved_job"]["version"] == 2
    assert r.json()["detail"]["saved_job"]["parameters"] == {"vlan": 30}
    assert _job_count() == jobs
    # A second editor does not overwrite the first.
    r = admin.put(f"{API}/{sid}", json=_edit_body(env, 1, name="overwritten"))
    assert r.status_code == 409 and _stored(sid)["name"] == "Nightly VLAN"
    assert (
        _run(db.update_saved_job(sid, {"name": "raced"}, expected_version=1, updated_by="x", access_group_ids=[]))
        is False
    )
    assert _stored(sid)["version"] == 2 and _stored(sid)["name"] == "Nightly VLAN"

    assert _launch(mate, sid, version=2, credential_id=env["mate_cred"]).status_code == 201
    # Un-shared while the other user has it open: unknown.
    assert owner.put(f"{API}/{sid}", json=_edit_body(env, 2)).status_code == 200
    assert _launch(mate, sid, version=3).status_code == 404


# ── When something it points to is gone ──────────────────────────────────────


def test_missing_task(env):
    owner = env["owner"]
    once = _run(db.create_playbook("sj-once", _SavedJobOnce.filename, input_schema=SCHEMA))
    sid = _new(owner, env, playbook_id=once, credential_id=env["owner_cred"])
    _delete_task(_SavedJobOnce.filename)

    one = owner.get(f"{API}/{sid}").json()
    assert one["playbook_id"] is None
    assert one["problems"] == [{"field": "playbook_id", "message": "Its task 'sj-once' was deleted"}]
    assert owner.get(API).json()[0]["problems"] == one["problems"]
    jobs = _job_count()
    r = _launch(owner, sid)
    assert r.status_code == 409 and r.json()["detail"]["field"] == "playbook_id"
    assert _job_count() == jobs

    # An edit that picks a task clears it.
    assert owner.put(f"{API}/{sid}", json=_edit_body(env, 1, playbook_id=env["echo"])).status_code == 200
    assert owner.get(f"{API}/{sid}").json()["problems"] == []
    assert _launch(owner, sid, version=2).status_code == 201


def test_deleted_task_is_not_replaced_by_another_task_on_the_same_file(env):
    owner = env["owner"]
    filename = _SavedJobOnce.filename
    _delete_task(filename)  # Remove the task seeded for this class.
    first = _run(db.create_playbook("sj-review", filename, input_schema=SCHEMA, approval_required=True))
    _run(db.create_playbook("sj-other", filename, input_schema=SCHEMA))
    sid = _new(owner, env, playbook_id=first, credential_id=env["owner_cred"])
    _run(db.delete_playbook(first))

    # Workflow validation resolves missing tasks without writing the link.
    assert _run(db.get_saved_job(sid, resolve_playbook=True))["playbook_id"] is None
    one = owner.get(f"{API}/{sid}").json()
    assert one["playbook_id"] is None
    assert one["problems"] == [{"field": "playbook_id", "message": "Its task 'sj-review' was deleted"}]
    assert owner.get(API).json()[0]["problems"] == one["problems"]
    refused = _launch(owner, sid)
    assert refused.status_code == 409 and refused.json()["detail"]["field"] == "playbook_id"

    # The original can still come back even though the other task has a lower id.
    restored = _run(db.create_playbook("sj-review", filename, input_schema=SCHEMA, approval_required=True))
    assert _run(db.get_saved_job(sid, resolve_playbook=True))["playbook_id"] == restored
    assert owner.get(f"{API}/{sid}").json()["playbook_id"] == restored


def test_a_task_that_comes_back_is_linked_again(env):
    owner = env["owner"]
    once = _run(db.create_playbook("sj-once", _SavedJobOnce.filename, input_schema=SCHEMA))
    sid = _new(owner, env, playbook_id=once, credential_id=env["owner_cred"])
    _delete_task(_SavedJobOnce.filename)
    assert owner.get(f"{API}/{sid}").json()["problems"][0]["field"] == "playbook_id"

    again = _run(db.create_playbook("sj-once", _SavedJobOnce.filename, input_schema=SCHEMA))
    one = owner.get(f"{API}/{sid}").json()
    assert one["playbook_id"] == again and one["problems"] == [] and one["version"] == 1
    assert _launch(owner, sid).status_code == 201


def test_missing_target_group(env):
    owner = env["owner"]
    sid = _new(owner, env, inventory_group_id=env["g3"], credential_id=env["owner_cred"], prompt={"targets": True})
    _run(db.delete_group(env["g3"]))

    one = owner.get(f"{API}/{sid}").json()
    assert one["inventory_group_id"] is None
    assert one["problems"] == [{"field": "targets", "message": "Its target group 'sj-lab' was deleted"}]
    jobs = _job_count()
    r = _launch(owner, sid)
    assert r.status_code == 409 and r.json()["detail"]["field"] == "targets"
    assert _job_count() == jobs
    # The field is open at launch, so the launcher may name new targets.
    r = _launch(owner, sid, targets={"inventory_group_id": env["g1"]})
    assert r.status_code == 201, r.text
    assert _job(r.json()["job_id"])["inventory_group_id"] == env["g1"]
    # The saved job itself stays broken until it is edited.
    assert owner.get(f"{API}/{sid}").json()["problems"] != []


def test_missing_host_and_instruction_set(env):
    owner = env["owner"]
    sid = _new(
        owner,
        env,
        inventory_group_id=None,
        host_ids=[env["h1"], env["h1b"]],
        template_id=env["tpl"],
        credential_id=env["owner_cred"],
    )
    assert _stored(sid)["host_ids"] == [env["h1"], env["h1b"]] and _stored(sid)["inventory_group_id"] is None
    _run(db.remove_host(env["h1b"]))
    one = owner.get(f"{API}/{sid}").json()
    assert one["problems"] == [{"field": "targets", "message": "1 of its hosts no longer exist"}]
    jobs = _job_count()
    # Never on the hosts that are left.
    r = _launch(owner, sid)
    assert r.status_code == 409 and r.json()["detail"]["field"] == "targets"

    assert (
        owner.put(
            f"{API}/{sid}",
            json=_edit_body(env, 1, inventory_group_id=None, host_ids=[env["h1"]], template_id=env["tpl"]),
        ).status_code
        == 200
    )
    _run(db.delete_template(env["tpl"]))
    one = owner.get(f"{API}/{sid}").json()
    assert one["template_id"] is None
    assert one["problems"] == [{"field": "template_id", "message": "Its instruction set 'sj-plain' was deleted"}]
    # Never run without the instruction set it had.
    r = _launch(owner, sid, version=2)
    assert r.status_code == 409 and r.json()["detail"]["field"] == "template_id"
    assert _job_count() == jobs


def test_task_inputs_changed(env):
    owner = env["owner"]
    sid = _new(owner, env, credential_id=env["owner_cred"], inputs={"vlan": 10, "note": "old"})
    stricter = [
        {"name": "vlan", "type": "integer", "label": "VLAN", "required": True, "min": 100, "max": 200},
        {"name": "site", "type": "string", "label": "Site", "required": True},
    ]
    _run(db.update_playbook(env["echo"], input_schema=stricter))
    problems = {p["field"] for p in owner.get(f"{API}/{sid}").json()["problems"]}
    assert problems == {"vlan", "site"}
    r = _launch(owner, sid)
    assert r.status_code == 422 and set(_fields(r)) == {"vlan", "site"}


def test_owner_deleted(env):
    owner, mate, admin = env["owner"], env["mate"], env["admin"]
    sid = _new(owner, env, visibility="everyone", credential_id=env["owner_cred"])
    twin = _new(mate, env, visibility="everyone")
    _run(db.delete_user(env["owner_id"]))
    _run(db.delete_user(env["mate_id"]))

    # Both stay, as shared as they were, though they now share a name and no owner.
    rows = {s["id"]: s for s in admin.get(API).json()}
    assert set(rows) == {sid, twin}
    assert rows[sid]["owner_name"] == "sj-owner" and _stored(sid)["owner_id"] is None
    assert env["scoped"].get(f"{API}/{sid}").status_code == 404  # its targets are outside that user's groups
    assert env["viewer"].get(f"{API}/{sid}").json()["can_edit"] is False
    # An admin gives it a new owner.
    r = admin.put(f"{API}/{sid}", json=_edit_body(env, 1, visibility="everyone", owner_id=env["scoped_id"]))
    assert r.status_code == 200, r.text
    assert _stored(sid)["owner_id"] == env["scoped_id"] and _stored(sid)["owner_name"] == "sj-scoped"


# ── From a job ───────────────────────────────────────────────────────────────


def test_create_from_a_job(env):
    owner, mate = env["owner"], env["mate"]
    launched = owner.post(
        "/api/jobs/launch",
        json={
            "playbook_id": env["echo"],
            "host_ids": [env["h1"]],
            "credential_id": env["owner_cred"],
            "template_id": env["tpl"],
            "priority": 3,
            "inputs": {"vlan": 44, "note": "from a job"},
        },
    )
    assert launched.status_code == 201, launched.text
    job_id = launched.json()["job_id"]

    # Another user's job is not theirs to copy (the rule of Retry).
    assert mate.post(API, json={"name": "copied", "from_job_id": job_id}).status_code == 403
    assert mate.get(API).json() == []

    r = owner.post(API, json={"name": "copied", "from_job_id": job_id})
    assert r.status_code == 201, r.text
    one = owner.get(f"{API}/{r.json()['id']}").json()
    assert one["playbook_id"] == env["echo"] and one["host_ids"] == [env["h1"]]
    assert one["inventory_group_id"] is None and one["template_id"] == env["tpl"] and one["priority"] == 3
    assert one["parameters"] == {"vlan": 44, "note": "from a job"}
    assert one["my_credential"]["id"] == env["owner_cred"]
    assert owner.post(API, json={"name": "none", "from_job_id": 987654}).status_code == 404


# ── Queries ──────────────────────────────────────────────────────────────────


def test_list_query_filters_sharing_and_scope_in_sql(env):
    owner = env["owner"]
    private = _new(owner, env, name="private")
    everyone = _new(owner, env, name="everyone", visibility="everyone", inventory_group_id=env["g2"])
    grouped = _new(owner, env, name="grouped", visibility="groups", access_group_ids=[env["mate_group"]])
    adhoc = _new(
        env["admin"], env, name="adhoc", visibility="everyone", inventory_group_id=None, ad_hoc_ips=["203.0.113.9"]
    )

    def ids(**kw) -> set[int]:
        return {s["id"] for s in _run(db.list_saved_jobs(**kw))}

    assert ids() == {private, everyone, grouped, adhoc}
    assert ids(user_id=env["owner_id"]) == {private, everyone, grouped, adhoc}
    assert ids(user_id=env["mate_id"]) == {everyone, adhoc}
    assert ids(user_id=env["mate_id"], access_group_ids=[env["mate_group"]]) == {everyone, grouped, adhoc}
    # Object scope: every stored target readable, and never an ad-hoc address.
    assert ids(user_id=env["owner_id"], group_ids=[env["g2"]]) == {everyone}
    assert ids(user_id=env["owner_id"], group_ids=[env["g1"], env["g2"]]) == {private, everyone, grouped}
    assert ids(group_ids=[]) == set()
