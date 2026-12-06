"""A job runs only the template text it was launched with.

A job stores the digest of its template's text (the selected body and every
device-type variant of its name) when its row is created: at launch, retry,
rerun and from a ChatOps preset. The queue does not start a job whose
template text changed since; it fails the job with one line and moves on to
the next. A job stored before the digest was recorded runs as before.

Invented data only: documentation address ranges, made-up names.
"""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db_module
from routes.crypto import encrypt
from routes.runner import BasePlaybook, LogEvent, register_playbook

HOST_IP = "192.0.2.71"
FIRST_TEXT = "interface Loopback71\n description first"
SECOND_TEXT = "interface Loopback71\n description second"


@register_playbook
class _TemplatePinEcho(BasePlaybook):
    filename = "job_template_pin_echo_test.py"
    display_name = "Job template pin echo (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


@pytest.fixture
def env(monkeypatch, request):
    import netcontrol.app as app_module
    from netcontrol.routes import jobs as jobs_module
    from starlette.testclient import TestClient

    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    async def _no_queue():
        return None

    # The queue is run by hand (``_drain``); a started job records the
    # template text it was given instead of opening a device session.
    started: dict[int, list[str]] = {}

    async def fake_run_job(job_id, _cls, _hosts, _credentials, template_commands, *_a, **_k):
        started[job_id] = list(template_commands)

    monkeypatch.setattr(jobs_module, "_process_job_queue", _no_queue)
    monkeypatch.setattr(jobs_module, "_run_job", fake_run_job)
    # An earlier app shutdown in this process leaves the queue draining.
    monkeypatch.setattr(jobs_module, "_shutting_down", False)

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))

    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    admin = {"X-CSRF-Token": resp.json().get("csrf_token", "")}
    r = client.post(
        "/api/admin/users",
        json={"username": "pin-approver", "password": "password123", "role": "user"},
        headers=admin,
    )
    assert r.status_code == 201, r.text

    async def _seed():
        owner = await db_module.get_user_by_username("admin")
        approver = await db_module.get_user_by_username("pin-approver")
        approvers = await db_module.create_access_group(
            "pin-approvers", "", ["jobs", "jobs.write", "jobs.approve", "playbooks"]
        )
        await db_module.set_user_groups(approver["id"], [approvers])
        cred = await db_module.create_credential("pin-cred", "dev", encrypt("pw"), owner_id=owner["id"])
        inv = await db_module.create_group("pin-group")
        host = await db_module.add_host(inv, "pin-sw1", HOST_IP, address_confirmed=True)
        template = await db_module.create_template("pin-loopback", FIRST_TEXT)
        other = await db_module.create_template("pin-other", "show version")
        free = await db_module.create_playbook("pin-free", _TemplatePinEcho.filename)
        gated = await db_module.create_playbook("pin-gated", _TemplatePinEcho.filename, approval_required=True)
        return {"cred": cred, "host": host, "template": template, "other": other, "free": free, "gated": gated}

    ctx = asyncio.run(_seed())
    ctx.update(client=client, admin=admin, started=started)
    return ctx


def _launch(env, playbook: int, template: int) -> int:
    payload = {
        "playbook_id": playbook,
        "host_ids": [env["host"]],
        "credential_id": env["cred"],
        "template_id": template,
    }
    r = env["client"].post("/api/jobs/launch", json=payload, headers=env["admin"])
    assert r.status_code == 201, r.text
    return r.json()["job_id"]


def _change_template(env, text: str = SECOND_TEXT) -> None:
    r = env["client"].put(
        f"/api/templates/{env['template']}", json={"name": "pin-loopback", "content": text}, headers=env["admin"]
    )
    assert r.status_code == 200, r.text


def _drain() -> None:
    """Run the queue until no queued job can start, then let the started
    (fake) runners record what they were given."""
    from netcontrol.routes import jobs as jobs_module

    async def _run():
        while await jobs_module._process_job_queue_inner():
            pass
        await asyncio.sleep(0.05)

    asyncio.run(_run())


def _job(job_id: int) -> dict:
    return asyncio.run(db_module.get_job(job_id))


def _messages(job_id: int) -> list[str]:
    return [e["message"] for e in asyncio.run(db_module.get_job_events(job_id))]


def _refusal() -> str:
    return (
        'Not started: template "pin-loopback" was changed after this job was launched. '
        "Launch the job again to run the new text."
    )


def test_job_stores_the_digest_of_its_template_text(env):
    job_id = _launch(env, env["free"], env["template"])
    expected = asyncio.run(db_module.get_template_digest(env["template"]))
    assert expected and len(expected) == 64
    assert _job(job_id)["template_sha256"] == expected


def test_unchanged_template_runs(env):
    job_id = _launch(env, env["free"], env["template"])
    _drain()
    assert env["started"][job_id] == FIRST_TEXT.splitlines()
    assert _job(job_id)["status"] == "running"


def test_template_changed_after_launch_is_refused_and_the_queue_moves_on(env):
    refused = _launch(env, env["free"], env["template"])
    behind = _launch(env, env["free"], env["other"])
    _change_template(env)
    _drain()

    assert refused not in env["started"]
    assert _job(refused)["status"] == "failed"
    assert _refusal() in _messages(refused)
    # The next queued job still starts.
    assert env["started"][behind] == ["show version"]


def test_a_changed_variant_counts_as_a_change(env):
    job_id = _launch(env, env["free"], env["template"])
    asyncio.run(db_module.create_template("pin-loopback", "interface Loopback71", device_type="cisco_nxos"))
    _drain()
    assert job_id not in env["started"]
    assert _job(job_id)["status"] == "failed"


def test_template_changed_after_approval_is_refused(env):
    job_id = _launch(env, env["gated"], env["template"])
    assert _job(job_id)["status"] == "pending_approval"
    r = env["client"].post("/api/auth/login", json={"username": "pin-approver", "password": "password123"})
    approver = {"X-CSRF-Token": r.json().get("csrf_token", "")}
    r = env["client"].post(f"/api/jobs/{job_id}/approve", json={}, headers=approver)
    assert r.status_code == 200, r.text
    env["client"].post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})

    asyncio.run(db_module.update_template(env["template"], "pin-loopback", SECOND_TEXT))
    _drain()
    assert job_id not in env["started"]
    assert _job(job_id)["status"] == "failed"
    assert _refusal() in _messages(job_id)


def test_job_without_a_stored_digest_runs_the_current_text(env):
    job_id = _launch(env, env["free"], env["template"])

    async def _forget():
        conn = await db_module.get_db()
        try:
            await conn.execute("UPDATE jobs SET template_sha256 = NULL WHERE id = ?", (job_id,))
            await conn.commit()
        finally:
            await conn.close()

    asyncio.run(_forget())
    _change_template(env)
    _drain()
    assert env["started"][job_id] == SECOND_TEXT.splitlines()


def test_retry_after_the_change_runs_the_new_text(env):
    first = _launch(env, env["free"], env["template"])
    _change_template(env)
    _drain()
    assert _job(first)["status"] == "failed"

    r = env["client"].post(f"/api/jobs/{first}/retry", headers=env["admin"])
    assert r.status_code == 201, r.text
    retried = r.json()["job_id"]
    assert _job(retried)["template_sha256"] == asyncio.run(db_module.get_template_digest(env["template"]))
    _drain()
    assert env["started"][retried] == SECOND_TEXT.splitlines()
