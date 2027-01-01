"""Regression tests for the deployment status races.

Execute: two concurrent /execute calls previously both read status='planning'
and both pushed commands to the devices. claim_deployment_for_execute
atomically flips planning/failed -> pre-check; only the first caller wins.

Rollback: it starts from a finished run (verified and verification_failed
included), is refused during post-check and verification, takes the deployment in
one statement so two requests start one job, and a verification that runs
late never writes its status over a rollback's.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import routes.database as db_module
from netcontrol.routes import deployments
from routes.crypto import encrypt

from mcp_helpers import admin_client


@pytest.fixture
def dep_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-toctou")
    asyncio.run(db_module.init_db())


async def _make_deployment(status: str = "planning") -> int:
    db = await db_module.get_db()
    try:
        cur = await db.execute("INSERT INTO inventory_groups (name) VALUES ('g')")
        gid = int(cur.lastrowid)
        cur = await db.execute("INSERT INTO credentials (name, username, password) VALUES ('c', 'u', 'p')")
        cid = int(cur.lastrowid)
        await db.commit()
    finally:
        await db.close()
    dep_id = await db_module.create_deployment(
        name="d",
        group_id=gid,
        credential_id=cid,
        proposed_commands="show ver",
    )
    if status != "planning":
        await db_module.update_deployment_status(dep_id, status)
    return dep_id


def test_first_claim_wins_second_loses(dep_db):
    async def _go():
        dep_id = await _make_deployment()
        first = await db_module.claim_deployment_for_execute(dep_id)
        second = await db_module.claim_deployment_for_execute(dep_id)
        assert first is True
        assert second is False
        dep = await db_module.get_deployment(dep_id)
        assert dep["status"] == "pre-check"

    asyncio.run(_go())


def test_failed_deployment_can_be_claimed(dep_db):
    async def _go():
        dep_id = await _make_deployment(status="failed")
        assert await db_module.claim_deployment_for_execute(dep_id) is True

    asyncio.run(_go())


def test_completed_deployment_cannot_be_claimed(dep_db):
    async def _go():
        dep_id = await _make_deployment(status="completed")
        assert await db_module.claim_deployment_for_execute(dep_id) is False

    asyncio.run(_go())


# ── Rollback: which statuses, one job per deployment, late verification ──────


@pytest.fixture
def rollback_jobs(monkeypatch):
    """Record the jobs the route starts without contacting any device."""
    started: list[int] = []

    async def record(_job_id, deployment_id, *_a, **_k):
        started.append(deployment_id)

    monkeypatch.setattr(deployments, "_run_rollback_job", record)
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)
    return started


@pytest.fixture
def rollback_api(monkeypatch, request, rollback_jobs):
    """An admin client, a host and a credential, and the rollback jobs the route started."""
    api = admin_client(monkeypatch, request)

    async def seed() -> tuple[int, int, int]:
        admin = await db_module.get_user_by_username("admin")
        assert admin is not None
        gid = await db_module.create_group("rollback-claim")
        host = await db_module.add_host(gid, "lab-sw-02", "192.0.2.61", "cisco_xe", address_confirmed=True)
        cred = await db_module.create_credential(
            "own-rollback",
            "netops",
            encrypt("rollback-password-0001"),
            encrypt("rollback-enable-0001"),
            owner_id=admin["id"],
        )
        return gid, host, cred

    gid, host, cred = asyncio.run(seed())

    def make(status: str) -> int:
        async def go() -> int:
            dep = await db_module.create_deployment(
                name="ntp",
                group_id=gid,
                credential_id=cred,
                proposed_commands="ntp server 192.0.2.1",
                host_ids=json.dumps([host]),
                created_by="admin",
            )
            await db_module.update_deployment_status(dep, status)
            return dep

        return asyncio.run(go())

    return api, make, rollback_jobs


def _status(dep: int) -> tuple[str, str]:
    row = asyncio.run(db_module.get_deployment(dep))
    return row["status"], row["rollback_status"] or ""


def test_startup_allows_rollback_after_interrupted_verification(dep_db, monkeypatch, request, rollback_jobs):
    async def seed():
        gid = await db_module.create_group("interrupted-checks")
        await db_module.add_host(gid, "lab-sw-03", "192.0.2.62", "cisco_xe", address_confirmed=True)
        cred = await db_module.create_credential("rollback", "netops", encrypt("rollback-password"), is_service=True)
        dep = await db_module.create_deployment(name="ntp", group_id=gid, credential_id=cred)
        await db_module.update_deployment_status(dep, "completed")
        await db_module.update_deployment_status(dep, "verifying")
        other = await db_module.create_deployment(name="dns", group_id=gid, credential_id=cred)
        await db_module.update_deployment_status(other, "verified")
        return dep, other

    dep, other = asyncio.run(seed())
    before = asyncio.run(db_module.get_deployment(dep))
    assert before["status"] == "verifying"
    api = admin_client(monkeypatch, request)  # Enter the app lifespan with no verification task.

    assert _status(dep) == ("verification_failed", "")
    assert asyncio.run(db_module.get_deployment(dep))["finished_at"] == before["finished_at"]
    assert _status(other) == ("verified", "")
    assert rollback_jobs == []
    response = api.post(f"/api/deployments/{dep}/rollback")
    assert response.status_code == 200, response.text
    assert rollback_jobs == [dep]
    assert asyncio.run(db_module.fail_interrupted_deployment_verifications()) == 0
    assert _status(dep) == ("rolling-back", "in_progress")


@pytest.mark.asyncio
async def test_standby_startup_preserves_live_verification(dep_db, monkeypatch, request, rollback_jobs):
    dep = await _make_deployment(status="completed")
    row = await db_module.get_deployment(dep)
    orphan = await db_module.create_deployment(
        name="interrupted", group_id=row["group_id"], credential_id=row["credential_id"]
    )
    await db_module.update_deployment_status(orphan, "verifying")
    checking = asyncio.Event()
    finish = asyncio.Event()

    async def check(*_args, **_kwargs):
        checking.set()
        await finish.wait()
        return True

    monkeypatch.setattr(deployments, "_verify_state", check)
    verification = asyncio.create_task(
        deployments._run_post_deployment_verification("active-server", dep, [], "admin", {})
    )
    try:
        await asyncio.wait_for(checking.wait(), timeout=10)
        # A separate app lifespan sees both checks in the shared database.
        standby = admin_client(monkeypatch, request)
        assert (await db_module.get_deployment(orphan))["status"] == "verification_failed"
        assert (await db_module.get_deployment(dep))["status"] == "verifying"
        response = standby.post(f"/api/deployments/{dep}/rollback")
        assert response.status_code == 400, response.text
        assert "Verification is still running" in response.json()["error"]["message"]
        assert rollback_jobs == []
    finally:
        finish.set()
        await verification
    assert (await db_module.get_deployment(dep))["status"] == "verified"


@pytest.mark.parametrize("status", ["verified", "verification_failed", "completed", "failed"])
def test_rollback_starts_from_a_finished_run(rollback_api, status):
    api, make, started = rollback_api
    dep = make(status)

    r = api.post(f"/api/deployments/{dep}/rollback")

    assert r.status_code == 200, r.text
    assert r.json()["deployment_id"] == dep
    assert started == [dep]
    assert _status(dep) == ("rolling-back", "in_progress")


@pytest.mark.parametrize("status, phase", [("post-check", "Post-check"), ("verifying", "Verification")])
def test_rollback_is_refused_while_checks_run(rollback_api, status, phase):
    api, make, started = rollback_api
    dep = make(status)

    r = api.post(f"/api/deployments/{dep}/rollback")

    assert r.status_code == 400, r.text
    message = r.json()["error"]["message"]
    assert "Wait" in message and f"{phase} is still running" in message
    assert started == []
    assert _status(dep) == (status, "")


@pytest.mark.parametrize("status", ["planning", "executing", "rolled-back"])
def test_rollback_is_refused_from_other_statuses(rollback_api, status):
    api, make, started = rollback_api
    dep = make(status)

    r = api.post(f"/api/deployments/{dep}/rollback")

    assert r.status_code == 400, r.text
    assert started == [] and _status(dep)[0] == status


def test_a_second_rollback_request_starts_no_second_job(rollback_api):
    api, make, started = rollback_api
    dep = make("verified")

    first = api.post(f"/api/deployments/{dep}/rollback")
    second = api.post(f"/api/deployments/{dep}/rollback")

    assert (first.status_code, second.status_code) == (200, 409), second.text
    assert started == [dep]


def test_a_rollback_that_loses_the_race_starts_no_job(rollback_api, monkeypatch):
    """Both requests passed the status check; the other one took the
    deployment before this one got to."""
    api, make, started = rollback_api
    dep = make("verification_failed")
    real = deployments._resolve_deployment_credential

    async def other_request_wins(*args, **kwargs):
        assert await db_module.update_deployment_status(
            dep, "rolling-back", rollback_status="in_progress", only_from=deployments.ROLLBACK_FROM_STATUSES
        )
        return await real(*args, **kwargs)

    monkeypatch.setattr(deployments, "_resolve_deployment_credential", other_request_wins)

    r = api.post(f"/api/deployments/{dep}/rollback")

    assert r.status_code == 409, r.text
    assert started == []
    assert _status(dep) == ("rolling-back", "in_progress")


@pytest.mark.parametrize("initial, active", [("failed", "post-check"), ("completed", "verifying")])
def test_rollback_loses_the_claim_if_checks_begin(rollback_api, monkeypatch, initial, active):
    """A retry reaches post-check or verification begins after the initial status read."""
    api, make, started = rollback_api
    dep = make(initial)
    real = deployments._resolve_deployment_credential

    async def checks_begin(*args, **kwargs):
        assert await db_module.update_deployment_status(dep, active, only_from=(initial,))
        return await real(*args, **kwargs)

    monkeypatch.setattr(deployments, "_resolve_deployment_credential", checks_begin)

    r = api.post(f"/api/deployments/{dep}/rollback")

    assert r.status_code == 400, r.text
    assert "Wait" in r.json()["error"]["message"]
    assert started == []
    assert _status(dep) == (active, "")


def test_of_two_claims_at_once_one_wins(dep_db):
    async def _go():
        dep_id = await _make_deployment(status="verified")
        won = await asyncio.gather(
            *(
                db_module.update_deployment_status(
                    dep_id, "rolling-back", rollback_status="in_progress", only_from=("verified",)
                )
                for _ in range(2)
            )
        )
        assert sorted(won) == [False, True]
        assert await db_module.update_deployment_status(dep_id, "verified", only_from=()) is False
        assert (await db_module.get_deployment(dep_id))["status"] == "rolling-back"

    asyncio.run(_go())


@pytest.mark.parametrize("status", ["rolling-back", "rolled-back", "failed"])
def test_a_verification_that_starts_late_leaves_a_rollback_alone(dep_db, monkeypatch, status):
    """The verification is scheduled when the run completes; a rollback asked
    for before it runs has the deployment, whatever the rollback came to."""
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)

    async def _go():
        dep_id = await _make_deployment(status="completed")
        await db_module.update_deployment_status(dep_id, status, rollback_status="in_progress")
        await deployments._run_post_deployment_verification("no-such-job", dep_id, [], "admin", {})
        dep = await db_module.get_deployment(dep_id)
        assert (dep["status"], dep["rollback_status"]) == (status, "in_progress")
        assert await db_module.get_deployment_checkpoints(dep_id) == []

    asyncio.run(_go())


@pytest.mark.parametrize("fails", [False, True])
def test_a_verification_that_ends_late_leaves_a_rollback_alone(dep_db, monkeypatch, fails):
    """Should the status leave ``verifying`` under a running verification, its
    result (or its error) is not written over it."""
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)

    async def _go():
        dep_id = await _make_deployment(status="completed")

        async def rolled_back_meanwhile(*_a, **_k):
            await db_module.update_deployment_status(dep_id, "rolled-back", rollback_status="completed")
            if fails:
                raise RuntimeError("device went away")
            return True

        monkeypatch.setattr(deployments, "_verify_state", rolled_back_meanwhile)
        await deployments._run_post_deployment_verification("no-such-job", dep_id, [], "admin", {})
        assert (await db_module.get_deployment(dep_id))["status"] == "rolled-back"

    asyncio.run(_go())


def test_a_completed_run_is_still_verified(dep_db, monkeypatch):
    monkeypatch.setattr(deployments, "VERIFICATION_DELAY_SECONDS", 0)

    async def _go():
        dep_id = await _make_deployment(status="completed")

        async def passes(*_a, **_k):
            return True

        monkeypatch.setattr(deployments, "_verify_state", passes)
        await deployments._run_post_deployment_verification("no-such-job", dep_id, [], "admin", {})
        assert (await db_module.get_deployment(dep_id))["status"] == "verified"

    asyncio.run(_go())
