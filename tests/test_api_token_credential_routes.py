"""The server API token passes the credential rule at the routes that take a
credential.

A request made with the token has no session cookie. A handler that gave the
credential rule the cookie session gave it nobody for the token, and the
request was refused with 401 although the token is an admin-equivalent
caller that the rule lets use any credential. The routes give the rule the
token's session, and a record the token creates for later runs (a compliance
assignment, a backup policy, a deployment) is stored under the token's
reserved name, which the scheduled run checks the credential against.

Most routes go on to sign in to a device. For those the test stops the
request right after the rule has answered: the real rule runs, then the
request ends with ``CHECKED`` in place of the device work.

Invented data only.
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.account_rules import API_TOKEN_USER, UNKNOWN_USER
from netcontrol.routes import (
    compliance,
    config_backups,
    config_drift,
    deployments,
    inventory,
    inventory_collection,
    risk_analysis,
    state,
    upgrades,
)
from netcontrol.routes.shared import require_credential_access
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, create_user

API_TOKEN = "test-credential-routes-token-0123456789"
HOST_IP = "192.0.2.81"
CHECKED = 418


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


@pytest.fixture
def token(admin, monkeypatch) -> TestClient:
    """A client with the server API token and no session cookie."""
    monkeypatch.setattr(app_module, "APP_API_TOKEN", API_TOKEN)
    return TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Token": API_TOKEN})


@pytest.fixture
def ctx(admin) -> dict:
    """A personal credential of an ordinary user, and the objects the routes
    look up before the credential."""
    owner_id = create_user(admin, "cred-owner")

    async def _seed() -> dict:
        cred = await db.create_credential("owner-cred", "netops", "x", owner_id=owner_id)
        group = await db.create_group("token-cred-group")
        host = await db.add_host(group, "token-sw1", HOST_IP, device_type="cisco_ios")
        profile = await db.create_compliance_profile("token-profile", rules="[]")
        other_profile = await db.create_compliance_profile("token-profile-2", rules="[]")
        backup = await db.create_config_backup(None, host, "hostname token-sw1")
        assignment = await db.create_compliance_assignment(profile, group, cred, assigned_by="cred-owner")
        policy = await db.create_config_backup_policy("token-policy", group, cred, created_by="cred-owner")
        snapshot = await db.create_config_snapshot(host, "hostname changed")
        baseline = await db.create_config_baseline(host, config_text="hostname token-sw1")
        event = await db.create_config_drift_event(host, snapshot, baseline, "-hostname token-sw1\n+hostname changed")
        return {
            "cred": cred,
            "group": group,
            "host": host,
            "profile": profile,
            "other_profile": other_profile,
            "backup": backup,
            "assignment": assignment,
            "policy": policy,
            "event": event,
        }

    return asyncio.run(_seed())


def _stop_after_the_rule(monkeypatch, module) -> list[dict | None]:
    """Make ``module``'s credential rule end the request with ``CHECKED``
    once the real rule has let the caller through. Returns the sessions the
    rule was given."""
    sessions: list[dict | None] = []

    async def _checked(credential_id, **kwargs):
        await require_credential_access(credential_id, **kwargs)
        sessions.append(kwargs.get("session"))
        raise HTTPException(status_code=CHECKED, detail="credential accepted")

    monkeypatch.setattr(module, "require_credential_access", _checked)
    return sessions


def _device_routes(ctx: dict) -> list[tuple[object, str, str, dict]]:
    """(module, method, path, body) of each route that takes a credential
    and then works on a device."""
    cred, host, group = ctx["cred"], ctx["host"], ctx["group"]
    return [
        (risk_analysis, "post", "/api/risk-analysis/analyze", {"credential_id": cred}),
        (inventory, "post", f"/api/hosts/{host}/fetch-serial", {"credential_id": cred}),
        (inventory, "post", f"/api/groups/{group}/fetch-serials", {"credential_id": cred}),
        (
            inventory,
            "post",
            f"/api/inventory/{group}/discovery/scan",
            {"cidrs": [f"{HOST_IP}/32"], "credential_id": cred},
        ),
        (
            inventory,
            "post",
            f"/api/inventory/{group}/discovery/sync",
            {"cidrs": [f"{HOST_IP}/32"], "credential_id": cred},
        ),
        (inventory_collection, "post", "/api/topology/inventory/collect", {"host_ids": [host], "credential_id": cred}),
        (config_drift, "post", "/api/config-drift/snapshots/capture", {"host_id": host, "credential_id": cred}),
        (config_drift, "post", "/api/config-drift/events/revert", {"event_id": ctx["event"], "credential_id": cred}),
        (config_backups, "post", "/api/config-backups/restore", {"backup_id": ctx["backup"], "credential_id": cred}),
        (config_backups, "post", f"/api/config-backups/policies/{ctx['policy']}/run-now", {}),
        (config_backups, "put", f"/api/config-backups/policies/{ctx['policy']}", {"credential_id": cred}),
        (
            compliance,
            "post",
            "/api/compliance/scan",
            {"host_id": host, "profile_id": ctx["profile"], "credential_id": cred},
        ),
        (compliance, "post", "/api/compliance/scan-bulk", {"profile_id": ctx["profile"], "credential_id": cred}),
        (compliance, "post", f"/api/compliance/assignments/{ctx['assignment']}/scan-now", {}),
        (compliance, "put", f"/api/compliance/assignments/{ctx['assignment']}", {"credential_id": cred}),
    ]


def test_the_token_passes_the_credential_rule_at_each_route(token, ctx, monkeypatch):
    for module, method, path, body in _device_routes(ctx):
        with monkeypatch.context() as patched:
            sessions = _stop_after_the_rule(patched, module)
            resp = getattr(token, method)(path, json=body)
        assert resp.status_code == CHECKED, f"{path}: {resp.status_code} {resp.text}"
        assert [s and s.get("auth_mode") for s in sessions] == ["token"], path

    uses = asyncio.run(db.get_audit_events(limit=200, category="credential"))
    assert {e["action"] for e in uses} == {"use"}
    assert {e["user"] for e in uses} == {API_TOKEN_USER}


def test_a_wrong_token_and_another_user_are_still_refused(admin, ctx, monkeypatch):
    """The rule is unchanged for everyone else: a caller with no valid token
    is nobody, and an admin with a session is not the credential's owner."""
    monkeypatch.setattr(app_module, "APP_API_TOKEN", API_TOKEN)
    nobody = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Token": API_TOKEN + "x"})
    for _module, method, path, body in _device_routes(ctx):
        assert getattr(nobody, method)(path, json=body).status_code == 401, path
    for _module, method, path, body in _device_routes(ctx):
        if "credential_id" not in body:
            continue  # a stored credential: checked for its recorded owner
        resp = getattr(admin, method)(path, json=body)
        assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text}"


def test_a_compliance_assignment_of_the_token_runs_on_schedule(token, ctx):
    """The scheduled scan checks the credential against the name stored as
    ``assigned_by``. With no name the check sees nobody."""
    one = token.post(
        "/api/compliance/assignments",
        json={"profile_id": ctx["other_profile"], "group_id": ctx["group"], "credential_id": ctx["cred"]},
    )
    assert one.status_code == 201, one.text
    other_group = asyncio.run(db.create_group("token-cred-group-2"))
    many = token.post(
        "/api/compliance/assignments/bulk",
        json={"profile_ids": [ctx["other_profile"]], "group_ids": [other_group], "credential_id": ctx["cred"]},
    )
    assert many.status_code == 201, many.text
    assert many.json()["created_count"] == 1

    async def _check():
        rows = await db.get_compliance_assignments(profile_id=ctx["other_profile"])
        assert [r["assigned_by"] for r in rows] == [API_TOKEN_USER, API_TOKEN_USER]
        for row in rows:
            cred = await require_credential_access(
                row["credential_id"], submitter_username=row["assigned_by"] or None, allow_service=True
            )
            assert cred["id"] == ctx["cred"]

    asyncio.run(_check())


def test_a_backup_policy_of_the_token_runs_on_schedule(token, ctx):
    made = token.post(
        "/api/config-backups/policies",
        json={"name": "token-made-policy", "group_id": ctx["group"], "credential_id": ctx["cred"]},
    )
    assert made.status_code == 201, made.text
    assert made.json()["created_by"] == API_TOKEN_USER

    async def _check():
        policy = await db.get_config_backup_policy(int(made.json()["id"]))
        cred = await config_backups._policy_credential(policy)
        assert cred and cred["id"] == ctx["cred"]

    asyncio.run(_check())


def test_a_deployment_of_the_token_is_the_tokens(admin, token, ctx):
    """Stored under the token's name: execute and rollback check the
    credential against it, and the plan belongs to admins and the token."""
    made = token.post(
        "/api/deployments",
        json={
            "name": "token-plan",
            "group_id": ctx["group"],
            "credential_id": ctx["cred"],
            "proposed_commands": ["hostname token-sw1"],
        },
    )
    assert made.status_code in (200, 201), made.text
    deployment_id = int(made.json()["id"])

    async def _check():
        dep = await db.get_deployment(deployment_id)
        assert dep["created_by"] == API_TOKEN_USER
        cred = await deployments._resolve_deployment_credential(dep, None)
        assert cred["id"] == ctx["cred"]

    asyncio.run(_check())
    assert token.get(f"/api/deployments/{deployment_id}").status_code == 200
    assert admin.get(f"/api/deployments/{deployment_id}").status_code == 200


def test_an_upgrade_campaign_of_the_token_takes_a_credential(token, ctx, monkeypatch):
    made = token.post("/api/upgrades/campaigns", json={"name": "token-campaign", "credential_id": ctx["cred"]})
    assert made.status_code in (200, 201), made.text
    campaign_id = int(made.json()["id"])
    campaign = asyncio.run(db.get_upgrade_campaign(campaign_id))
    assert campaign["created_by"] == UNKNOWN_USER

    changed = token.patch(
        f"/api/upgrades/campaigns/{campaign_id}", json={"name": "token-campaign", "credential_id": ctx["cred"]}
    )
    assert changed.status_code == 200, changed.text

    # A run the token starts resolves the campaign's credential as the token.
    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    sessions = _stop_after_the_rule(monkeypatch, upgrades)
    run = token.post(f"/api/upgrades/campaigns/{campaign_id}/execute", json={"phase": "prestage"})
    assert run.status_code == CHECKED, run.text
    assert [s and s.get("auth_mode") for s in sessions] == ["token"]


def test_a_phase_the_token_schedules_runs_as_the_tokens(ctx):
    """A scheduled phase resolves the credential again when its time comes,
    with no request. The campaign of the token names no account, so the run
    is for whoever scheduled it: the token is recorded under its own name."""
    options = {"credential_id": ctx["cred"]}

    async def _check():
        cred = await upgrades._scheduled_run_credential(options, UNKNOWN_USER, API_TOKEN_USER)
        assert cred["id"] == ctx["cred"]
        with pytest.raises(HTTPException) as refused:
            await upgrades._scheduled_run_credential(options, UNKNOWN_USER, UNKNOWN_USER)
        assert refused.value.status_code == 401

    asyncio.run(_check())


def test_the_token_uses_the_lab_as_an_admin(admin, token):
    """The lab routes read the caller's session to decide who sees an
    environment. They read the cookie only, so the token was refused."""
    owner = admin.post("/api/lab/environments", json={"name": "admin-lab"})
    assert owner.status_code in (200, 201), owner.text
    made = token.post("/api/lab/environments", json={"name": "token-lab"})
    assert made.status_code in (200, 201), made.text
    env_id = int(made.json()["id"])
    # No account owns it: an environment of admins (and the token).
    assert asyncio.run(db.get_lab_environment(env_id))["owner_id"] is None

    listed = token.get("/api/lab/environments")
    assert listed.status_code == 200, listed.text
    assert {"admin-lab", "token-lab"} <= {e["name"] for e in listed.json()}
    assert token.get(f"/api/lab/environments/{env_id}").status_code == 200
    assert token.get(f"/api/lab/environments/{int(owner.json()['id'])}").status_code == 200
