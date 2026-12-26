"""Commit of a device Activate held before ``install commit``.

The endpoint is gated like Activate (the campaign's creator or an admin),
claims each device once (two clicks cannot both commit), and refuses a
failed state comparison unless the caller gives a reason. The per-device
work reads the switch first: a timer that already rolled it back, a
commit made on the switch, a wrong version or an unhealthy chassis stop
it. A restart while devices wait, or during a Commit, loses nothing.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import routes.database as db_module
from netcontrol.device_state import _area
from netcontrol.routes import upgrades
from routes.crypto import encrypt

from mcp_helpers import admin_client, user_client

AD_HOC_IP = "192.0.2.10"
IMAGE = "cat9k_iosxe.17.15.05.SPA.bin"
IMAGE_MAP = {"C9300": IMAGE}

_STATE_OK = {"interfaces": _area("ok", items={"Gi1/0/1": "up", "Gi1/0/2": "up"})}
_STATE_LOSS = {"interfaces": _area("ok", items={"Gi1/0/1": "up", "Gi1/0/2": "down"})}

_SUMMARY_HEAD = """\
[ Switch 1 ] Installed Package(s) Information:
State (St): I - Inactive, U - Activated & Uncommitted,
            C - Activated & Committed, D - Deactivated & Uncommitted
--------------------------------------------------------------------------------
Type  St   Filename/Version
--------------------------------------------------------------------------------
"""


def _summary(packages: str, timer: str = "inactive") -> str:
    return f"{_SUMMARY_HEAD}{packages}{'-' * 80}\nAuto abort timer: {timer}\n{'-' * 80}\n"


_TARGET_OPEN = _summary("IMG   U    17.15.05.0.2\n", "active on install_activate, time before rollback - 01:10:00")
_TARGET_COMMITTED = _summary("IMG   C    17.15.05.0.2\n")
_ROLLED_BACK = _summary("IMG   I    17.15.05.0.2\nIMG   C    17.15.04.0.1\n")


# -- The endpoint ---------------------------------------------------------------


def _campaign(client, name: str) -> int:
    resp = client.post(
        "/api/upgrades/campaigns",
        json={"name": name, "ad_hoc_ips": [AD_HOC_IP], "image_map": IMAGE_MAP},
    )
    assert resp.status_code == 200, resp.text
    return int(resp.json()["id"])


def _device_id(client, cid: int) -> int:
    return int(client.get(f"/api/upgrades/campaigns/{cid}").json()["devices"][0]["id"])


def _hold(device_id: int, verdict: str = "passed", reasons: list[str] | None = None) -> None:
    asyncio.run(
        db_module.update_upgrade_device(
            device_id,
            activate_status="held",
            verify_status="pending",
            phase="awaiting_commit",
            state_verdict=verdict,
            state_reasons=json.dumps(reasons or []),
        )
    )


@pytest.fixture
def env(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    alice = user_client(admin, "alice", features=["upgrades", "upgrades.write"])
    bob = user_client(admin, "bob", features=["upgrades", "upgrades.write"])
    started: list[dict] = []

    def fake_run_phase(cid, phase, devices, credentials, *_a, **kw):
        started.append({"phase": phase, "devices": [d["id"] for d in devices], **kw})
        return asyncio.sleep(0)

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_run_phase", fake_run_phase)
    asyncio.run(db_module.create_credential("svc", "svc-user", encrypt("svc-pass"), is_service=True))
    return {"admin": admin, "alice": alice, "bob": bob, "started": started}


def test_commit_is_gated_like_activate(env):
    admin, alice, bob = env["admin"], env["alice"], env["bob"]
    cid = _campaign(admin, "core-upgrade")
    did = _device_id(admin, cid)
    _hold(did)

    # Another upgrades user may follow the campaign but not commit it.
    assert bob.post(f"/api/upgrades/campaigns/{cid}/commit", json={"device_ids": [did]}).status_code == 403
    assert alice.post(f"/api/upgrades/campaigns/{cid}/commit", json={}).status_code == 403
    assert env["started"] == []

    resp = admin.post(f"/api/upgrades/campaigns/{cid}/commit", json={"device_ids": [did]})
    assert resp.status_code == 202, resp.text
    (run,) = env["started"]
    assert (run["phase"], run["devices"], run["override_reason"], run["requested_by"]) == (
        "commit",
        [did],
        None,
        "admin",
    )
    dev = asyncio.run(db_module.get_upgrade_device(did))
    assert dev["phase"] == "committing"
    # Commit is not a phase /execute runs.
    assert admin.post(f"/api/upgrades/campaigns/{cid}/execute", json={"phase": "commit"}).status_code == 400


def test_commit_sent_twice_runs_once(env):
    admin = env["admin"]
    cid = _campaign(admin, "twice")
    did = _device_id(admin, cid)
    _hold(did)
    first = admin.post(f"/api/upgrades/campaigns/{cid}/commit", json={"device_ids": [did]})
    second = admin.post(f"/api/upgrades/campaigns/{cid}/commit", json={"device_ids": [did]})
    assert (first.status_code, second.status_code) == (202, 409), second.text
    assert len(env["started"]) == 1


@pytest.mark.asyncio
async def test_two_claims_at_once_one_wins():
    cid = await db_module.create_upgrade_campaign("race", "", IMAGE_MAP, {}, "admin")
    did = await db_module.add_upgrade_device(cid, None, AD_HOC_IP, "")
    await db_module.update_upgrade_device(did, phase="awaiting_commit")
    results = await asyncio.gather(*(db_module.claim_upgrade_device_commit(did) for _ in range(4)))
    assert sorted(results) == [False, False, False, True]


def test_commit_refusals(env):
    admin = env["admin"]
    cid = _campaign(admin, "refusals")
    did = _device_id(admin, cid)
    other = _campaign(admin, "other")
    other_did = _device_id(admin, other)

    url = f"/api/upgrades/campaigns/{cid}/commit"
    assert admin.post(url, json={"device_ids": [did]}).status_code == 409  # not waiting
    assert admin.post(url, json={}).status_code == 409  # nobody waiting
    assert admin.post(url, json={"device_ids": [other_did]}).status_code == 404

    _hold(did, "failed", ["Interfaces down: Gi1/0/2"])
    refused = admin.post(url, json={"device_ids": [did]})
    assert refused.status_code == 409 and "Gi1/0/2" in refused.text
    assert admin.post(url, json={"device_ids": [did], "override_reason": "  short "}).status_code == 400

    upgrades._running_campaigns[cid] = object()  # type: ignore[assignment]
    try:
        assert admin.post(url, json={"device_ids": [did], "override_reason": "checked by hand"}).status_code == 409
    finally:
        upgrades._running_campaigns.pop(cid, None)
    assert env["started"] == []

    ok = admin.post(url, json={"device_ids": [did], "override_reason": "  Gi1/0/2 is a spare port  "})
    assert ok.status_code == 202, ok.text
    assert env["started"][0]["override_reason"] == "Gi1/0/2 is a spare port"


def test_a_campaign_saved_without_verify_is_stored_as_held(env):
    admin = env["admin"]
    resp = admin.post(
        "/api/upgrades/campaigns",
        json={"name": "old-script", "ad_hoc_ips": [AD_HOC_IP], "options": {"verify_upgrade": False}},
    )
    assert resp.status_code == 200, resp.text
    stored = json.loads(asyncio.run(db_module.get_upgrade_campaign(int(resp.json()["id"])))["options"])
    assert stored["hold_before_commit"] is True and "verify_upgrade" not in stored
    bad = admin.post(
        "/api/upgrades/campaigns",
        json={"name": "bad-rule", "ad_hoc_ips": [AD_HOC_IP], "options": {"state_rule": {"no_such": 1}}},
    )
    assert bad.status_code == 400


# -- The per-device work --------------------------------------------------------


class _Switch:
    """A switch held for Commit, on the netmiko calls ``_device_commit`` makes."""

    def __init__(self, version: str, summaries: list[str]) -> None:
        self.version = version
        self.summaries = list(summaries)
        self.commands: list[str] = []

    def send_command(self, command: str, **_: object) -> str:
        self.commands.append(command)
        if command == "show version":
            return f"Cisco IOS XE Software, Version {self.version}\n"
        if command == "show install summary":
            return self.summaries.pop(0) if len(self.summaries) > 1 else self.summaries[0]
        if command == "install commit":
            return "SUCCESS: install_commit"
        return ""

    def disconnect(self) -> None:
        pass


@pytest.fixture
async def held(monkeypatch):
    cid = await db_module.create_upgrade_campaign("held", "", IMAGE_MAP, {"hold_before_commit": True}, "admin")
    did = await db_module.add_upgrade_device(cid, None, AD_HOC_IP, "")
    await db_module.update_upgrade_device(
        did, target_image=IMAGE, activate_status="held", phase="committing", state_verdict="passed"
    )
    capture_id, rows = await db_module.create_state_capture(
        name="",
        group_id=None,
        created_by="",
        hosts=[{"hostname": "", "ip_address": AD_HOC_IP}],
        upgrade_device_id=did,
        phase="before",
    )
    await db_module.finish_state_capture_host(next(iter(rows.values())), "success", "", {}, _STATE_OK)
    await db_module.finish_state_capture(capture_id)

    emits: list[tuple[str, str]] = []
    audits: list[tuple[str, str]] = []
    after = {"state": _STATE_OK}
    switch = {"conn": None}

    async def fake_emit(_cid, _did, level, message, host=""):
        emits.append((level, message))

    async def fake_status(*_a, **_k):
        return None

    async def fake_audit(_category, action, user="", detail="", **_k):
        audits.append((action, detail))

    async def fake_snapshot(_cid, _dev, _conn, _type, _ip, phase, backup_id=None):
        return {"status": "success", "error": "", "state": after["state"]}, None

    async def fake_connect(*_a, **_k):
        return switch["conn"]

    async def fake_type(_dev):
        return "cisco_xe"

    monkeypatch.setattr(upgrades, "_emit", fake_emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", fake_status)
    monkeypatch.setattr(upgrades, "_audit", fake_audit)
    monkeypatch.setattr(upgrades, "_take_state_snapshot", fake_snapshot)
    monkeypatch.setattr(upgrades, "_connect_device", fake_connect)
    monkeypatch.setattr(upgrades, "_resolve_device_type", fake_type)
    return {"cid": cid, "did": did, "emits": emits, "audits": audits, "after": after, "switch": switch}


async def _commit(held, switch: _Switch, reason: str | None = None) -> dict:
    held["switch"]["conn"] = switch
    dev = await db_module.get_upgrade_device(held["did"])
    await upgrades._device_commit(held["cid"], dev, {}, {}, override_reason=reason, user="admin")
    return await db_module.get_upgrade_device(held["did"])


@pytest.mark.asyncio
async def test_commit_of_a_matching_state_commits_and_verifies(held):
    switch = _Switch("17.15.05", [_TARGET_OPEN, _TARGET_COMMITTED])
    dev = await _commit(held, switch)
    assert "install commit" in switch.commands
    assert (dev["phase"], dev["verify_status"], dev["activate_status"]) == ("verified", "completed", "completed")
    assert dev["state_verdict"] == "passed"
    assert [a for a, _ in held["audits"]] == ["upgrade_commit"]


@pytest.mark.asyncio
async def test_a_failed_comparison_waits_again_without_a_reason(held):
    held["after"]["state"] = _STATE_LOSS
    switch = _Switch("17.15.05", [_TARGET_OPEN])
    dev = await _commit(held, switch)
    assert "install commit" not in switch.commands
    assert (dev["phase"], dev["verify_status"], dev["state_verdict"]) == ("awaiting_commit", "pending", "failed")
    assert "Gi1/0/2" in dev["error_message"]


@pytest.mark.asyncio
async def test_an_override_commits_and_is_recorded(held):
    held["after"]["state"] = _STATE_LOSS
    switch = _Switch("17.15.05", [_TARGET_OPEN, _TARGET_COMMITTED])
    dev = await _commit(held, switch, reason="Gi1/0/2 is a spare port")
    assert "install commit" in switch.commands
    assert dev["phase"] == "verified"
    assert (dev["commit_override_by"], dev["commit_override_reason"]) == ("admin", "Gi1/0/2 is a spare port")
    action, detail = held["audits"][0]
    assert action == "upgrade_commit_override" and "Gi1/0/2 is a spare port" in detail and "failed:" in detail
    assert any(
        lvl == "warn" and m == "Committed over a failed state comparison by admin: Gi1/0/2 is a spare port"
        for lvl, m in held["emits"]
    )


@pytest.mark.asyncio
async def test_a_timer_that_already_rolled_back_fails_the_device(held):
    switch = _Switch("17.15.04", [_ROLLED_BACK])
    dev = await _commit(held, switch, reason="the override does not lift this")
    assert "install commit" not in switch.commands
    assert dev["phase"] == "failed" and dev["verify_status"] == "failed"
    assert dev["error_message"].startswith("Nothing to commit: the switch already rolled back")


@pytest.mark.asyncio
async def test_a_commit_made_on_the_switch_is_recorded_as_verified(held):
    switch = _Switch("17.15.05", [_TARGET_COMMITTED])
    dev = await _commit(held, switch)
    assert "install commit" not in switch.commands
    assert (dev["phase"], dev["verify_status"]) == ("verified", "completed")
    assert any("committed outside Plexus" in m for _, m in held["emits"])


@pytest.mark.asyncio
async def test_an_unhealthy_chassis_is_not_lifted_by_a_reason(held, monkeypatch):
    async def unhealthy(*_a, **_k):
        return ["standby supervisor is STANDBY COLD, not STANDBY HOT"], None, None

    monkeypatch.setattr(upgrades, "_chassis_outstanding", unhealthy)
    switch = _Switch("17.15.05", [_TARGET_OPEN])
    dev = await _commit(held, switch, reason="I accept the risk here")
    assert "install commit" not in switch.commands
    assert dev["phase"] == "awaiting_commit"
    assert dev["error_message"].startswith("Chassis not healthy")


# -- Restarts -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_up_puts_an_interrupted_commit_back_to_waiting(held):
    await db_module.update_upgrade_device(held["did"], verify_status="running")
    await upgrades._recover_interrupted_commits()
    dev = await db_module.get_upgrade_device(held["did"])
    assert (dev["phase"], dev["verify_status"]) == ("awaiting_commit", "pending")
    assert any("Commit interrupted" in m for _, m in held["emits"])


@pytest.mark.asyncio
async def test_devices_waiting_through_a_restart_keep_their_hold(held):
    await db_module.update_upgrade_device(held["did"], phase="awaiting_commit")
    await db_module.update_upgrade_campaign(held["cid"], status="running_activate")
    campaign = await upgrades._repair_stale_running_campaign(await db_module.get_upgrade_campaign(held["cid"]))
    assert campaign["status"] == "activate_complete"
    assert (await db_module.get_upgrade_device(held["did"]))["phase"] == "awaiting_commit"


@pytest.mark.asyncio
async def test_activate_on_a_waiting_device_refuses(held, monkeypatch):
    await db_module.update_upgrade_device(held["did"], phase="awaiting_commit")
    ran: list[int] = []

    async def fake_activate(_cid, dev, *_a):
        ran.append(dev["id"])

    monkeypatch.setattr(upgrades, "_device_activate", fake_activate)
    devices = await db_module.get_upgrade_devices(held["cid"])
    await upgrades._run_phase(held["cid"], "activate", devices, {}, [], {"verify_upgrade": False})
    assert ran == []
    assert any(m == upgrades._WAITING_FOR_COMMIT for _, m in held["emits"])
    assert any("saved with 'Verify upgrade after reboot' off" in m for _, m in held["emits"])
    dev = await db_module.get_upgrade_device(held["did"])
    assert (dev["phase"], dev["activate_status"]) == ("awaiting_commit", "held")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "summary, mode, held_for_commit",
    [
        ("% Invalid input detected", "INSTALL", True),
        (OSError("read timed out"), "INSTALL", True),
        ("", "BUNDLE", False),
    ],
)
async def test_activate_on_target_with_an_unreadable_install_state(held, summary, mode, held_for_commit):
    """Unread is not committed: only a BUNDLE-mode switch is marked done."""
    await db_module.update_upgrade_device(held["did"], phase="failed", activate_status="failed")

    class Unreadable(_Switch):
        def send_command(self, command: str, **_: object) -> str:
            if command.startswith("show version"):
                self.commands.append(command)
                return (
                    f"Cisco IOS XE Software, Version 17.15.05\n"
                    "Switch Ports Model SW Version SW Image Mode\n"
                    f"* 1 41 C9300-48P 17.15.05 CAT9K_IOSXE {mode}\n"
                )
            if command == "show install summary" and isinstance(summary, Exception):
                raise summary
            return super().send_command(command)

    switch = Unreadable("17.15.05", ["" if isinstance(summary, Exception) else summary])
    held["switch"]["conn"] = switch
    dev = await db_module.get_upgrade_device(held["did"])
    await upgrades._device_activate(held["cid"], dev, {}, IMAGE_MAP, {})
    dev = await db_module.get_upgrade_device(held["did"])
    expected = ("awaiting_commit", "held") if held_for_commit else ("verified", "completed")
    assert (dev["phase"], dev["activate_status"]) == expected
    assert "install commit" not in switch.commands
