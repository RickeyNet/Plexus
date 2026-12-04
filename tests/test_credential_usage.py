"""Where a credential is used, and deleting one that jobs used.

``GET /api/credentials/{id}/usage`` (owner only) and
``GET /api/credentials/service/{id}/usage`` (admins) list every kind of
record that refers to the credential with the effect of a delete; names of
records outside a scoped caller's inventory groups are counted, not given.
A delete is refused with 409 and that report while a job that uses the
credential is not finished; finished jobs keep their rows and lose the
credential, as they do when the owner's account is deleted.

Invented data only.
"""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db
from netcontrol.routes import state
from routes.crypto import encrypt
from routes.db import git_sources as git_db, sync as sync_db

from mcp_helpers import CsrfClient, admin_client, user_client

FEATURES = ["credentials", "credentials.write"]


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)
    monkeypatch.setitem(state.AUTH_CONFIG, "service_credential_id", None)


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _run(coro):
    return asyncio.run(coro)


async def _user_id(username: str) -> int:
    user = await db.get_user_by_username(username)
    assert user
    return int(user["id"])


async def _credential(owner: str | None, name: str = "lab-admin", *, service: bool = False) -> int:
    owner_id = None if owner is None else await _user_id(owner)
    return await db.create_credential(name, "netops", encrypt("Lab-Pw-1"), owner_id=owner_id, is_service=service)


async def _playbook() -> int:
    return await db.create_playbook("usage-pb", "usage_pb.py", content="print('noop')", type="python")


async def _job(playbook_id: int, group_id: int | None, cred_id: int, status: str | None = None) -> int:
    job_id = await db.create_job(playbook_id, group_id, cred_id, launched_by="owner")
    if status:
        await db.finish_job(job_id, status)
    return job_id


async def _sql(query: str, params: tuple = ()) -> list:
    conn = await db.get_db()
    try:
        cursor = await conn.execute(query, params)
        rows = await cursor.fetchall()
        await conn.commit()
        return list(rows)
    finally:
        await conn.close()


def _by_kind(report: list[dict]) -> dict[str, dict]:
    return {entry["kind"]: entry for entry in report}


def _message(resp) -> str:
    return (resp.json().get("error") or {}).get("message", "")


def test_usage_lists_each_kind_with_its_effect(admin):
    owner = user_client(admin, "owner", features=FEATURES)

    async def seed() -> dict:
        cred = await _credential("owner")
        group = await db.create_group("site-a")
        host = await db.add_host(group, "fw-1", "192.0.2.10")
        await _sql("UPDATE hosts SET fdm_credential_id = ? WHERE id = ?", (cred, host))
        pb = await _playbook()
        queued = await _job(pb, group, cred)
        await _job(pb, group, cred, "success")
        await _job(pb, group, cred, "failed")
        await db.create_config_backup_policy("nightly", group, cred)
        profile = await db.create_compliance_profile("baseline", rules="[]")
        await db.create_compliance_assignment(profile, group, cred)
        await db.create_deployment("rollout", group, cred)
        await git_db.create_git_source(
            {"name": "configs", "remote_url": "https://git.example.com/c.git", "credential_id": cred}
        )
        await sync_db.create_connection(
            {"name": "netbox", "kind": "netbox", "base_url": "https://netbox.example.com", "credential_id": cred}
        )
        await db.set_group_discovery_credential(group, cred)
        env = await db.create_lab_environment("lab-1")
        device = await db.create_lab_device(env, "twin-1")
        await _sql("UPDATE lab_devices SET runtime_credential_id = ? WHERE id = ?", (cred, device))
        await db.create_upgrade_campaign("spring", "", {}, {"credential_id": cred}, "owner")
        done = await db.create_upgrade_campaign("winter", "", {}, {"credential_id": cred}, "owner")
        await db.update_upgrade_campaign(done, status="verify_complete")
        await db.create_upgrade_campaign("other", "", {}, {"credential_id": cred + 1000}, "owner")
        return {"cred": cred, "queued": queued}

    ids = _run(seed())
    state.AUTH_CONFIG["default_credential_id"] = ids["cred"]
    resp = owner.get(f"/api/credentials/{ids['cred']}/usage")
    assert resp.status_code == 200, resp.text
    report = _by_kind(resp.json())
    expected = {
        "active_jobs": ("blocks", 1),
        "backup_policies": ("deleted", 1),
        "compliance_assignments": ("deleted", 1),
        "deployments": ("deleted", 1),
        "finished_jobs": ("cleared", 2),
        "git_sources": ("cleared", 1),
        "sync_connections": ("cleared", 1),
        "inventory_groups": ("cleared", 1),
        "fdm_hosts": ("breaks", 1),
        "lab_devices": ("breaks", 1),
        "upgrade_campaigns": ("breaks", 1),
        "default_credential": ("breaks", 1),
    }
    assert {k: (v["effect"], v["count"]) for k, v in report.items()} == expected
    assert report["active_jobs"]["items"] == [{"id": ids["queued"], "name": f"#{ids['queued']} usage-pb"}]
    assert report["finished_jobs"]["items"] == []
    assert report["backup_policies"]["items"][0]["name"] == "nightly"
    assert report["compliance_assignments"]["items"][0]["name"] == "baseline (site-a)"
    assert report["fdm_hosts"]["items"][0]["name"] == "fw-1"
    assert report["upgrade_campaigns"]["items"][0]["name"] == "spring"
    assert all(v["hidden"] == 0 for v in report.values())
    assert "netops" not in resp.text and "password" not in resp.text


def test_usage_names_ten_records_and_counts_all(admin):
    owner = user_client(admin, "owner", features=FEATURES)

    async def seed() -> int:
        cred = await _credential("owner")
        group = await db.create_group("site-a")
        for i in range(12):
            await db.create_config_backup_policy(f"policy-{i:02d}", group, cred)
        return cred

    cred = _run(seed())
    entry = _by_kind(owner.get(f"/api/credentials/{cred}/usage").json())["backup_policies"]
    assert entry["count"] == 12
    assert [i["name"] for i in entry["items"]] == [f"policy-{i:02d}" for i in range(10)]


def test_unused_credential_has_an_empty_report(admin):
    owner = user_client(admin, "owner", features=FEATURES)
    cred = _run(_credential("owner"))
    assert owner.get(f"/api/credentials/{cred}/usage").json() == []


def test_usage_is_for_the_owner_and_service_usage_for_admins(admin):
    owner = user_client(admin, "owner", features=FEATURES)
    other = user_client(admin, "other", features=FEATURES)
    cred = _run(_credential("owner"))
    service = _run(_credential(None, "svc-poll", service=True))

    assert other.get(f"/api/credentials/{cred}/usage").status_code == 403
    assert owner.get("/api/credentials/999999/usage").status_code == 404
    assert owner.get(f"/api/credentials/{service}/usage").status_code == 403
    anonymous = CsrfClient(type(admin.raw)(admin.raw.app, raise_server_exceptions=False), "")
    assert anonymous.get(f"/api/credentials/{cred}/usage").status_code == 401

    assert owner.get(f"/api/credentials/service/{service}/usage").status_code == 403
    assert admin.get(f"/api/credentials/service/{service}/usage").json() == []
    assert admin.get(f"/api/credentials/service/{cred}/usage").status_code == 404
    assert admin.get("/api/credentials/service/999999/usage").status_code == 404


def test_scoped_caller_gets_names_only_within_scope(admin):
    async def groups() -> tuple[int, int]:
        return await db.create_group("site-a"), await db.create_group("site-b")

    group_a, group_b = _run(groups())
    scoped = user_client(admin, "scoped", features=FEATURES, read_groups=[group_a])

    async def seed() -> int:
        cred = await _credential("scoped")
        await db.create_config_backup_policy("policy-a", group_a, cred)
        await db.create_config_backup_policy("policy-b", group_b, cred)
        await db.create_deployment("rollout-b", group_b, cred)
        host_b = await db.add_host(group_b, "fw-hidden", "198.51.100.20")
        await _sql("UPDATE hosts SET fdm_credential_id = ? WHERE id = ?", (cred, host_b))
        await db.set_group_discovery_credential(group_b, cred)
        pb = await _playbook()
        await _job(pb, group_b, cred, "success")
        return cred

    cred = _run(seed())
    resp = scoped.get(f"/api/credentials/{cred}/usage")
    assert resp.status_code == 200, resp.text
    report = _by_kind(resp.json())
    assert report["backup_policies"]["count"] == 2
    assert report["backup_policies"]["items"] == [
        {"id": report["backup_policies"]["items"][0]["id"], "name": "policy-a"}
    ]
    assert report["backup_policies"]["hidden"] == 1
    for kind in ("deployments", "fdm_hosts", "inventory_groups"):
        assert report[kind]["count"] == 1 and report[kind]["items"] == [] and report[kind]["hidden"] == 1, kind
    for secret_name in ("policy-b", "rollout-b", "fw-hidden", "site-b"):
        assert secret_name not in resp.text


def test_delete_with_only_finished_jobs_keeps_them_without_the_credential(admin):
    owner = user_client(admin, "owner", features=FEATURES)

    async def seed() -> tuple[int, list[int]]:
        cred = await _credential("owner")
        group = await db.create_group("site-a")
        pb = await _playbook()
        jobs = [await _job(pb, group, cred, status) for status in ("success", "cancelled", db.JOB_DENIED)]
        await db.create_config_backup_policy("nightly", group, cred)
        return cred, jobs

    cred, jobs = _run(seed())
    resp = owner.delete(f"/api/credentials/{cred}")
    assert resp.status_code == 200, resp.text

    async def check() -> None:
        assert await db.get_credential_raw(cred, resolve_external=False) is None
        for job_id in jobs:
            job = await db.get_job(job_id)
            assert job and job["credential_id"] is None
        assert await _sql("SELECT id FROM config_backup_policies") == []
        audit = await _sql("SELECT detail FROM audit_events WHERE action = ?", ("credential.delete",))
        assert audit and "finished_jobs=3 cleared" in audit[-1][0] and "backup_policies=1 deleted" in audit[-1][0]

    _run(check())


def test_delete_with_a_queued_job_is_refused_and_changes_nothing(admin):
    owner = user_client(admin, "owner", features=FEATURES)

    async def seed() -> tuple[int, int, int]:
        cred = await _credential("owner")
        group = await db.create_group("site-a")
        pb = await _playbook()
        queued = await _job(pb, group, cred)
        finished = await _job(pb, group, cred, "success")
        await db.create_config_backup_policy("nightly", group, cred)
        return cred, queued, finished

    cred, queued, finished = _run(seed())
    resp = owner.delete(f"/api/credentials/{cred}")
    assert resp.status_code == 409, resp.text
    assert _message(resp) == (
        f'Credential "lab-admin" is used by 1 queued or running job (#{queued}). '
        "Cancel the job or wait for it to finish, then delete it."
    )
    detail = resp.json()["detail"]
    assert detail["affected"] == 1
    assert _by_kind(detail["usage"])["active_jobs"]["items"][0]["id"] == queued

    async def check() -> None:
        assert await db.get_credential_raw(cred, resolve_external=False)
        job = await db.get_job(finished)
        assert job and job["credential_id"] == cred
        assert len(await _sql("SELECT id FROM config_backup_policies")) == 1

    _run(check())


def test_a_job_queued_after_the_check_still_blocks_with_the_message(admin, monkeypatch):
    owner = user_client(admin, "owner", features=FEATURES)

    async def seed() -> tuple[int, int]:
        cred = await _credential("owner")
        return cred, await _playbook()

    cred, pb = _run(seed())
    calls = {"n": 0}
    real = db.credential_usage

    async def usage_then_queue(cred_id: int) -> list[dict]:
        calls["n"] += 1
        report = await real(cred_id)
        if calls["n"] == 1:
            await _job(pb, None, cred_id)
        return report

    monkeypatch.setattr(db, "credential_usage", usage_then_queue)
    resp = owner.delete(f"/api/credentials/{cred}")
    assert resp.status_code == 409, resp.text
    assert "is used by 1 queued or running job" in _message(resp)


def test_service_credential_usage_and_delete(admin):
    async def seed() -> tuple[int, int]:
        service = await _credential(None, "svc-poll", service=True)
        group = await db.create_group("site-a")
        pb = await _playbook()
        queued = await _job(pb, group, service)
        await _job(pb, group, service, "partial")
        return service, queued

    service, queued = _run(seed())
    state.AUTH_CONFIG["service_credential_id"] = service
    report = _by_kind(admin.get(f"/api/credentials/service/{service}/usage").json())
    assert report["active_jobs"]["count"] == 1
    assert report["service_credential"]["effect"] == "breaks"

    resp = admin.delete(f"/api/credentials/service/{service}")
    assert resp.status_code == 409
    assert f"(#{queued})" in _message(resp)

    _run(db.cancel_job(queued, "admin"))
    assert admin.delete(f"/api/credentials/service/{service}").status_code == 200
    assert _run(db.get_credential_raw(service, resolve_external=False)) is None


def test_deleting_a_user_whose_credential_finished_jobs_used(admin):
    async def seed() -> tuple[list[int], list[int]]:
        jobs: list[int] = []
        users: list[int] = []
        pb = await _playbook()
        for name in ("leaver", "mover"):
            await db.create_user(name, "x" * 64, "s" * 16, role="user")
            cred = await _credential(name, f"{name}-cred")
            jobs.append(await _job(pb, None, cred, "success"))
            users.append(await _user_id(name))
        return users, jobs

    users, jobs = _run(seed())
    _run(db.delete_user(users[0]))
    assert _run(db.delete_user_guarded(users[1])) == "deleted"

    async def check() -> None:
        for user_id, job_id in zip(users, jobs, strict=True):
            assert await db.get_user_by_id(user_id) is None
            job = await db.get_job(job_id)
            assert job and job["credential_id"] is None

    _run(check())
