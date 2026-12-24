"""A scheduled upgrade phase resolves its credential again when its time comes.

A phase scheduled for later is checked against the campaign's credential in
the request that schedules it. Between then and the scheduled time the
account the campaign runs for can be disabled or deleted, lose the admin
role a service credential needs, or lose the credential. The run therefore
resolves the credential a second time as it starts
(``upgrades._start_scheduled_phase``), for the phase scheduled through the
API and for the one resumed after a restart: a refusal records the phase as
failed with the reason and no device is contacted, and a run that goes ahead
signs in with the credential's values as they are then.

Invented data only.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import routes.database as db
from netcontrol.routes import state, upgrades
from routes.crypto import encrypt

from mcp_helpers import admin_client

AD_HOC_IP = "203.0.113.84"
IMAGE_MAP = {"C9200": "cat9k_iosxe.17.15.05.SPA.bin"}
OWNER = "sched-owner"
# How far ahead a phase is scheduled before the restart is resumed. A time
# already past when the resume reads it is recorded as missed, so this has to
# outlast the resume's database work on a loaded runner.
RESUME_LEAD = timedelta(seconds=5)


@pytest.fixture
def runs(monkeypatch):
    """The phase runs that were started, in place of the device work."""
    seen: list[SimpleNamespace] = []

    async def fake_run_phase(
        _cid, phase, _devices, credentials, _imap, _opts, *, operation_id=None, credential_row=None, deferred=False
    ):
        seen.append(SimpleNamespace(phase=phase, login=credentials, row=credential_row, deferred=deferred))

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_run_phase", fake_run_phase)
    monkeypatch.setattr(upgrades, "_emit", noop)
    return seen


async def _seed(*, role: str = "user", own_credential: bool = True) -> SimpleNamespace:
    """A campaign of ``OWNER`` with one device and a scheduled activate.
    ``own_credential``: the campaign names the owner's personal credential;
    otherwise it names none and runs with the service credential."""
    await db.create_user(OWNER, "x" * 64, "s" * 16, role=role)
    owner = await db.get_user_by_username(OWNER)
    assert owner
    if own_credential:
        cred_id = await db.create_credential("owner-device", "owner-login", encrypt("Owner-Pw-1"), owner_id=owner["id"])
        options: dict = {"credential_id": cred_id}
    else:
        cred_id = await db.create_credential("svc-sched", "svc-login", encrypt("Svc-Pw-1"), is_service=True)
        options = {"credential_id": None}
    cid = await db.create_upgrade_campaign("c-sched", "", IMAGE_MAP, options, OWNER)
    await db.add_upgrade_device(cid, None, AD_HOC_IP, "")
    return SimpleNamespace(owner=owner, cred_id=cred_id, cid=cid, options=options)


async def _scheduled_operation(cid: int) -> int:
    return await db.create_upgrade_operation(cid, "activate", "scheduled", requested_by=OWNER, device_count=1)


async def _fire(env: SimpleNamespace, operation_id: int) -> None:
    await upgrades._start_scheduled_phase(
        env.cid,
        "activate",
        await db.get_upgrade_devices(env.cid),
        [],
        env.options,
        operation_id,
        created_by=OWNER,
        started_message="Starting scheduled activate phase now",
    )


async def _state(cid: int) -> tuple[dict, dict]:
    campaign = await db.get_upgrade_campaign(cid)
    operation = await db.get_latest_upgrade_operation(cid, phase="activate")
    assert campaign and operation
    return campaign, operation


def _assert_refused(campaign: dict, operation: dict, reason: str) -> None:
    assert campaign["status"] == "activate_failed"
    assert not campaign.get("scheduled_at")
    assert operation["status"] == "activate_failed"
    assert operation["completed_at"]
    message = operation["error_message"]
    assert "did not run" in message and "No device was contacted" in message
    assert reason in message


# ── The check as the scheduled time comes ───────────────────────────────────


async def test_run_signs_in_with_the_credential_as_it_is_at_run_time(runs, monkeypatch):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed()
    operation_id = await _scheduled_operation(env.cid)
    # The password is changed after the phase was scheduled.
    await db.update_credential(env.cred_id, enc_password=encrypt("Rotated-Pw-2"))

    await _fire(env, operation_id)

    assert len(runs) == 1
    assert runs[0].phase == "activate" and runs[0].deferred is True
    assert runs[0].login == {"username": "owner-login", "password": "Rotated-Pw-2", "secret": ""}
    assert int(runs[0].row["id"]) == env.cred_id
    campaign, operation = await _state(env.cid)
    assert campaign["status"] == "running_activate"
    assert operation["status"] == "running" and operation["started_at"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("disable", "disabled"),
        ("delete_account", "Credential not found"),
        ("delete_credential", "Credential not found"),
    ],
)
async def test_run_is_refused_when_the_owner_can_no_longer_use_the_credential(runs, monkeypatch, change, reason):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed()
    operation_id = await _scheduled_operation(env.cid)
    if change == "disable":
        await db.update_user_admin(env.owner["id"], disabled=True)
    elif change == "delete_account":
        await db.delete_user(env.owner["id"])
    else:
        await db.delete_credential(env.cred_id)

    await _fire(env, operation_id)

    assert runs == []
    _assert_refused(*await _state(env.cid), reason)


async def test_service_credential_run_is_refused_once_the_creator_is_no_admin(runs, monkeypatch):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed(role="admin", own_credential=False)
    first = await _scheduled_operation(env.cid)
    await _fire(env, first)
    assert len(runs) == 1 and int(runs[0].row["id"]) == env.cred_id

    await db.update_user_admin(env.owner["id"], role="user")
    second = await _scheduled_operation(env.cid)
    await _fire(env, second)

    assert len(runs) == 1
    _assert_refused(*await _state(env.cid), "service credential")


# ── The name held in memory since the phase was scheduled ───────────────────


async def test_run_is_refused_when_the_creators_name_passed_to_another_account(runs, monkeypatch):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed(role="admin", own_credential=False)
    operation_id = await _scheduled_operation(env.cid)
    # The creator is deleted and another admin takes the name before the
    # time comes; the waiting task still holds the name.
    await db.delete_user(env.owner["id"])
    await db.create_user(OWNER, "y" * 64, "t" * 16, role="admin")

    await _fire(env, operation_id)

    assert runs == []
    _assert_refused(*await _state(env.cid), "service credential")


async def test_run_for_the_scheduling_user_is_refused_when_that_name_passed_to_another_account(runs, monkeypatch):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    scheduler_id = await db.create_user(OWNER, "x" * 64, "s" * 16, role="admin")
    await db.create_credential("svc-sched", "svc-login", encrypt("Svc-Pw-1"), is_service=True)
    options = {"credential_id": None}
    # Created through the API token (recorded as "unknown"): the run is for
    # the user who scheduled it.
    cid = await db.create_upgrade_campaign("c-token", "", IMAGE_MAP, options, "unknown")
    await db.add_upgrade_device(cid, None, AD_HOC_IP, "")
    devices = await db.get_upgrade_devices(cid)

    async def fire() -> None:
        await upgrades._start_scheduled_phase(
            cid,
            "activate",
            devices,
            [],
            options,
            await _scheduled_operation(cid),
            created_by="unknown",
            scheduled_by=OWNER,
            scheduled_by_id=scheduler_id,
            started_message="Starting scheduled activate phase now",
        )

    await fire()
    assert len(runs) == 1

    await db.delete_user(scheduler_id)
    await db.create_user(OWNER, "y" * 64, "t" * 16, role="admin")
    await fire()

    assert len(runs) == 1
    _assert_refused(*await _state(cid), "service credential")


# ── Both scheduled paths go through the check ───────────────────────────────


async def test_activate_resumed_after_a_restart_is_refused_when_the_owner_was_disabled(runs, monkeypatch):
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed()
    await _scheduled_operation(env.cid)
    soon = (datetime.now(UTC) + RESUME_LEAD).isoformat()
    await db.update_upgrade_campaign(env.cid, status="scheduled_activate", scheduled_at=soon)

    await upgrades.rehydrate_scheduled_upgrades()
    task = upgrades._running_campaigns[env.cid]
    # Enabled when the server came back up, disabled before the time came.
    await db.update_user_admin(env.owner["id"], disabled=True)
    await task

    assert runs == []
    _assert_refused(*await _state(env.cid), "disabled")


@pytest.mark.parametrize(("requested_by", "ran"), [("api-token", True), ("unknown", False), (OWNER, False)])
async def test_activate_of_a_token_campaign_resumed_after_a_restart(runs, monkeypatch, requested_by, ran):
    """A campaign the server API token created names no account, so its
    scheduled phase runs for whoever scheduled it. After a restart that is
    read from the stored operation, and only the token's reserved name is
    taken from it: a user's name there is a name, not an account."""
    monkeypatch.setattr(state, "AUTH_CONFIG", {})
    await db.init_db()
    env = await _seed()
    cid = await db.create_upgrade_campaign("c-token-sched", "", IMAGE_MAP, env.options, "unknown")
    await db.add_upgrade_device(cid, None, AD_HOC_IP, "")
    await db.create_upgrade_operation(cid, "activate", "scheduled", requested_by=requested_by, device_count=1)
    soon = (datetime.now(UTC) + RESUME_LEAD).isoformat()
    await db.update_upgrade_campaign(cid, status="scheduled_activate", scheduled_at=soon)

    await upgrades.rehydrate_scheduled_upgrades()
    task = upgrades._running_campaigns.get(cid)
    if task is not None:
        await task

    assert [run.row["id"] for run in runs] == ([env.cred_id] if ran else [])
    campaign, operation = await _state(cid)
    assert (campaign["status"] == "activate_failed") is not ran
    assert (operation["status"] == "activate_failed") is not ran


@pytest.fixture
def api(monkeypatch, request):
    return admin_client(monkeypatch, request)


def test_phase_scheduled_through_the_api_is_refused_when_the_owner_was_disabled(api, runs):
    env = asyncio.run(_seed())
    try:
        # Far enough ahead that the owner is disabled before the time comes,
        # even on a loaded runner.
        at = (datetime.now(UTC) + timedelta(seconds=2)).isoformat()
        r = api.post(f"/api/upgrades/campaigns/{env.cid}/execute", json={"phase": "activate", "scheduled_at": at})
        assert r.status_code == 200, r.text
        assert r.json()["scheduled"] is True
        asyncio.run(db.update_user_admin(env.owner["id"], disabled=True))

        # The timer runs on the test client's event loop, which a busy CI
        # worker can hold up for seconds: wait on a deadline, not a count.
        campaign: dict = {}
        operation: dict = {}
        deadline = time.monotonic() + 30.0
        while True:
            campaign, operation = asyncio.run(_state(env.cid))
            # The operation is marked before its campaign: wait for both.
            settled = operation["status"] != "scheduled" and campaign["status"] != "scheduled_activate"
            if settled or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert runs == []
        _assert_refused(campaign, operation, "disabled")
    finally:
        upgrades._running_campaigns.pop(env.cid, None)
