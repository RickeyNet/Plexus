"""What the server API token starts is stored under the token's own name.

A request made with the server API token has no user. A job it retried and a
configuration capture it started were stored as launched by ``admin``, so
they belonged to whichever account held that name and ran with that
account's rights. They are stored under the token's reserved name
(``account_rules.API_TOKEN_USER``), which no account can take: at the queue
such a job counts as the token, and only an admin or the token reads or
controls it. The upgrade pages record ``unknown`` for the token; that name
is reserved as well.

Capture and revert jobs stay listed in memory for a few minutes after they
end. They are matched to their launcher by user id, never by name.

Invented data only.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import netcontrol.app as app_module
import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol import account_rules, job_inputs
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.routes import config_drift, jobs as jobs_module, state
from netcontrol.routes.shared import require_credential_access
from routes.crypto import encrypt
from routes.runner import BasePlaybook, LogEvent, register_playbook
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from mcp_helpers import CsrfClient, admin_client, create_user, user_client

API_TOKEN = "test-server-api-token-0123456789"
HOST_IP = "192.0.2.71"


@register_playbook
class _TokenWorkRecorder(BasePlaybook):
    filename = "api_token_work_recorder_test.py"
    display_name = "API token work recorder (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


async def _user(username: str, role: str = "user") -> dict:
    await db.create_user(username, "x" * 64, "s" * 16, role=role)
    user = await db.get_user_by_username(username)
    assert user
    return user


async def _job_of(launched_by: str, *, status: str = "queued", approval_required: bool = False) -> tuple[int, int]:
    """A job on one inventory host with the personal credential of a user
    named ``tok-alice``, stored as launched by ``launched_by``. Returns the
    job id and the credential id."""
    alice = await db.get_user_by_username("tok-alice") or await _user("tok-alice")
    cred = await db.create_credential("alice-ssh", "alice-login", encrypt("Alice-Pw-1"), owner_id=alice["id"])
    gid = await db.create_group("tok-edge")
    host = await db.add_host(gid, "tok-edge1", HOST_IP, address_confirmed=True)
    playbook_id = await db.create_playbook("tok-recorder", _TokenWorkRecorder.filename)
    job_id = await db.create_job(
        playbook_id,
        gid,
        cred,
        None,
        True,
        launched_by=launched_by,
        host_ids=[host],
        approval_required=approval_required,
    )
    if status != "queued":
        await db.finish_job(job_id, status=status)
    return job_id, cred


# ── The names ───────────────────────────────────────────────────────────────


def test_the_names_recorded_for_the_token_are_reserved():
    for name in ("api-token", "unknown", "Unknown", " UNKNOWN "):
        assert account_rules.is_reserved_username(name), name
        assert account_rules.username_problem(name.strip()) == "This username is reserved"
    assert account_rules.username_problem("unknown-device") is None


async def test_a_job_stored_without_a_launcher_belongs_to_nobody():
    """Not to "admin", a name an account can hold."""
    await db.init_db()
    await _user("admin", role="admin")
    playbook_id = await db.create_playbook("tok-recorder", _TokenWorkRecorder.filename)
    job = await db.get_job(await db.create_job(playbook_id, None))
    assert job

    assert job["launched_by"] == ""
    assert await jobs_module._launcher_is_admin(job["launched_by"]) is False
    assert await job_inputs.launcher_permissions(job["launched_by"]) == ("", [])


# ── At the queue ────────────────────────────────────────────────────────────


async def test_a_token_job_counts_as_the_token_not_as_the_account_named_admin():
    await db.init_db()
    # The first admin has another name here, and a plain user took "admin".
    await _user("tok-root", role="admin")
    await _user("admin")
    _job, cred = await _job_of(API_TOKEN_USER)

    assert await jobs_module._launcher_is_admin(API_TOKEN_USER) is True
    assert await jobs_module._launcher_is_admin("admin") is False
    assert await job_inputs.launcher_permissions(API_TOKEN_USER) == ("admin", [])
    assert await job_inputs.launcher_permissions("admin") == ("user", [])

    assert (await require_credential_access(cred, submitter_username=API_TOKEN_USER))["id"] == cred
    with pytest.raises(HTTPException) as exc:
        await require_credential_access(cred, submitter_username="admin")
    assert exc.value.status_code == 403
    # The grant is recorded as the token's.
    uses = [e for e in await db.get_audit_events(limit=50, category="credential") if e["action"] == "use"]
    assert [e["user"] for e in uses] == [API_TOKEN_USER]
    assert f"override={API_TOKEN_USER}" in uses[0]["detail"]


async def test_an_account_that_carries_the_reserved_name_is_not_the_token():
    """Such an account can only date from before the name was reserved."""
    await db.init_db()
    _job, cred = await _job_of("tok-setup")
    await _user(API_TOKEN_USER)

    assert await jobs_module._launcher_is_admin(API_TOKEN_USER) is False
    assert await job_inputs.launcher_permissions(API_TOKEN_USER) == ("user", [])
    with pytest.raises(HTTPException) as exc:
        await require_credential_access(cred, submitter_username=API_TOKEN_USER)
    assert exc.value.status_code == 403


@pytest.mark.parametrize(("launched_by", "runs"), [(API_TOKEN_USER, True), ("admin", False)])
async def test_the_queue_starts_a_token_job_and_refuses_one_of_a_user_named_admin(monkeypatch, launched_by, runs):
    started: list[str] = []

    async def fake_run_job(_job_id, _cls, hosts, credentials, *_a, **_k):
        started.append(credentials["username"])

    monkeypatch.setattr(jobs_module, "_run_job", fake_run_job)
    monkeypatch.setattr(jobs_module, "_shutting_down", False)
    monkeypatch.setattr(state, "AUTH_CONFIG", {})

    await db.init_db()
    await _user("tok-root", role="admin")
    await _user("admin")
    job_id, _cred = await _job_of(launched_by)

    await jobs_module._process_job_queue_inner()
    for _ in range(50):
        if started:
            break
        await asyncio.sleep(0.01)

    if runs:
        assert started == ["alice-login"]
    else:
        assert started == []
        job = await db.get_job(job_id)
        assert job and job["status"] == "failed"
        events = [e["message"] for e in await db.get_job_events(job_id)]
        assert any("not owned by the task submitter" in message for message in events), events


# ── Through the API ─────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


@pytest.fixture
def token(admin, monkeypatch) -> TestClient:
    """A client with the server API token and no session cookie."""
    monkeypatch.setattr(app_module, "APP_API_TOKEN", API_TOKEN)
    return TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Token": API_TOKEN})


def _sign_in(username: str) -> CsrfClient:
    client = TestClient(app_module.app, raise_server_exceptions=False)
    resp = client.post("/api/auth/login", json={"username": username, "password": "password123"})
    assert resp.status_code == 200, resp.text
    return CsrfClient(client, resp.json().get("csrf_token", ""))


@pytest.mark.parametrize("action", ["retry", "rerun"])
def test_a_job_started_again_with_the_token_is_the_tokens(admin, token, monkeypatch, action):
    async def _idle():
        return None

    # The new job stays queued: the test reads the row, not a run.
    monkeypatch.setattr(jobs_module, "_process_job_queue", _idle)
    job_id, _cred = asyncio.run(_job_of("tok-alice", status="failed"))
    operator = user_client(admin, "tok-operator", features=["jobs", "jobs.write"])

    again = token.post(f"/api/jobs/{job_id}/{action}")
    assert again.status_code == 201, again.text
    new_id = int(again.json()["job_id"])

    assert admin.get(f"/api/jobs/{new_id}").json()["launched_by"] == API_TOKEN_USER
    assert token.get(f"/api/jobs/{new_id}").status_code == 200
    assert operator.get(f"/api/jobs/{new_id}").status_code == 403
    assert operator.post(f"/api/jobs/{new_id}/cancel").status_code == 403
    events = asyncio.run(db.get_audit_events(limit=50, category="jobs"))
    launches = [e for e in events if f"new job {new_id}" in e["detail"] or f"live job {new_id}" in e["detail"]]
    assert [e["user"] for e in launches] == [API_TOKEN_USER]


def test_the_token_cannot_approve_a_job_the_token_started(admin, token, monkeypatch):
    async def _idle():
        return None

    monkeypatch.setattr(jobs_module, "_process_job_queue", _idle)
    own, _cred = asyncio.run(_job_of(API_TOKEN_USER, approval_required=True))

    # Its own request is not offered to it and cannot be decided by it.
    assert own not in [j["id"] for j in token.get("/api/jobs/approvals").json()]
    for decision in ("approve", "deny"):
        refused = token.post(f"/api/jobs/{own}/{decision}", json={})
        assert refused.status_code == 403, refused.text
        assert "four-eyes" in refused.text
    assert asyncio.run(db.get_job(own))["status"] == db.JOB_PENDING_APPROVAL

    # A signed-in admin decides it.
    assert own in [j["id"] for j in admin.get("/api/jobs/approvals").json()]
    assert admin.post(f"/api/jobs/{own}/approve", json={}).status_code == 200


def test_the_token_still_approves_a_users_job(admin, token, monkeypatch):
    async def _idle():
        return None

    monkeypatch.setattr(jobs_module, "_process_job_queue", _idle)
    theirs, _cred = asyncio.run(_job_of("tok-alice", approval_required=True))

    assert theirs in [j["id"] for j in token.get("/api/jobs/approvals").json()]
    assert token.post(f"/api/jobs/{theirs}/approve", json={}).status_code == 200


def _capture_host(admin: CsrfClient) -> int:
    group = admin.post("/api/inventory", json={"name": "tok-capture"})
    assert group.status_code == 201, group.text
    host = admin.post(
        f"/api/inventory/{int(group.json()['id'])}/hosts", json={"hostname": "tok-cap1", "ip_address": HOST_IP}
    )
    assert host.status_code == 201, host.text
    return int(host.json()["id"])


def test_a_capture_started_with_the_token_is_for_admins(admin, token, monkeypatch):
    monkeypatch.setattr(config_drift, "_run_config_capture_job", AsyncMock())
    host_id = _capture_host(admin)
    viewer = user_client(admin, "admin-viewer", features=["config-drift"])

    started = token.post("/api/config-drift/snapshots/capture-single-job", json={"host_id": host_id})
    assert started.status_code == 200, started.text
    job_id = started.json()["job_id"]
    try:
        record = config_drift._capture_jobs[job_id]
        assert (record["launched_by"], record["launched_by_id"]) == (API_TOKEN_USER, None)
        url = f"/api/config-drift/capture-job/{job_id}"
        assert admin.get(url).status_code == 200
        assert token.get(url).status_code == 200
        assert viewer.get(url).status_code == 404
    finally:
        config_drift._capture_jobs.pop(job_id, None)


def test_a_capture_is_not_read_by_a_later_account_of_its_launchers_name(admin, monkeypatch):
    monkeypatch.setattr(config_drift, "_run_config_capture_job", AsyncMock())
    host_id = _capture_host(admin)
    features = ["config-drift", "config-drift.write"]
    carol = user_client(admin, "tok-carol", features=features)
    account = next(u for u in admin.get("/api/admin/users").json() if u["username"] == "tok-carol")

    started = carol.post("/api/config-drift/snapshots/capture-single-job", json={"host_id": host_id})
    assert started.status_code == 200, started.text
    job_id = started.json()["job_id"]
    try:
        url = f"/api/config-drift/capture-job/{job_id}"
        assert config_drift._capture_jobs[job_id]["launched_by_id"] == account["id"]
        assert carol.get(url).status_code == 200

        # The launcher is deleted; the name is taken again, same access group.
        assert admin.delete(f"/api/admin/users/{account['id']}").status_code == 200
        body = {"username": "tok-carol", "password": "password123", "role": "user", "group_ids": account["group_ids"]}
        again = admin.post("/api/admin/users", json=body)
        assert again.status_code == 201, again.text
        new_carol = _sign_in("tok-carol")

        assert new_carol.get(url).status_code == 404
        with pytest.raises(WebSocketDisconnect), new_carol.raw.websocket_connect(f"/ws/config-capture/{job_id}"):
            pass
        assert admin.get(url).status_code == 200
    finally:
        config_drift._capture_jobs.pop(job_id, None)


def test_the_token_cannot_be_impersonated_by_a_new_account(admin):
    for name in (API_TOKEN_USER, "unknown"):
        resp = admin.post("/api/admin/users", json={"username": name, "password": "password123", "role": "user"})
        assert resp.status_code == 400, name
    user_id = create_user(admin, "tok-rename")
    assert admin.put(f"/api/admin/users/{user_id}", json={"username": "Unknown"}).status_code == 400
