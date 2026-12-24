"""The two reads of a campaign device: its state before and after the reload,
and a held device's auto-abort timer."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
import routes.database as db_module
from netcontrol.device_state import _area
from netcontrol.routes import upgrades
from routes.crypto import encrypt

from mcp_helpers import admin_client, user_client

AD_HOC_IP = "192.0.2.10"

_SUMMARY = """\
[ Switch 1 ] Installed Package(s) Information:
State (St): I - Inactive, U - Activated & Uncommitted,
            C - Activated & Committed, D - Deactivated & Uncommitted
--------------------------------------------------------------------------------
Type  St   Filename/Version
--------------------------------------------------------------------------------
IMG   U    17.15.05.0.2
--------------------------------------------------------------------------------
Auto abort timer: active on install_activate, time before rollback - 01:10:00
--------------------------------------------------------------------------------
"""


class _Switch:
    def __init__(self, summary: str = _SUMMARY) -> None:
        self.summary = summary
        self.version = "Cisco IOS XE Software, Version 17.15.05"
        self.commands: list[str] = []
        self.closed = False

    def send_command(self, command: str, **_: object) -> str:
        self.commands.append(command)
        return self.version if command == "show version" else self.summary

    def disconnect(self) -> None:
        self.closed = True


@pytest.fixture
def env(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    alice = user_client(admin, "alice", features=["upgrades", "upgrades.write"])
    bob = user_client(admin, "bob", features=["upgrades", "upgrades.write"])
    switch = _Switch()

    async def fake_connect(*_a, **_k):
        return switch

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_connect_device", fake_connect)
    owner = asyncio.run(db_module.get_user_by_username("alice"))["id"]
    cred = asyncio.run(db_module.create_credential("alice-ssh", "svc", encrypt("pw"), owner_id=owner))
    resp = alice.post(
        "/api/upgrades/campaigns",
        json={"name": "view", "ad_hoc_ips": [AD_HOC_IP], "image_map": {}, "credential_id": cred},
    )
    assert resp.status_code == 200, resp.text
    cid = int(resp.json()["id"])
    did = int(alice.get(f"/api/upgrades/campaigns/{cid}").json()["devices"][0]["id"])
    base = f"/api/upgrades/campaigns/{cid}/devices/{did}"
    return {"admin": admin, "alice": alice, "bob": bob, "cid": cid, "did": did, "base": base, "switch": switch}


def _capture(did: int, phase: str, interfaces: dict[str, str], *, finish: bool = True) -> None:
    async def store() -> None:
        capture_id, rows = await db_module.create_state_capture(
            name="",
            group_id=None,
            created_by="",
            hosts=[{"hostname": "", "ip_address": AD_HOC_IP}],
            upgrade_device_id=did,
            phase=phase,
        )
        if not finish:
            return
        state = {"interfaces": _area("ok", items=interfaces)}
        await db_module.finish_state_capture_host(next(iter(rows.values())), "success", "", {}, state)
        await db_module.finish_state_capture(capture_id)

    asyncio.run(store())


def _device(did: int) -> dict:
    return asyncio.run(db_module.get_upgrade_device(did))


def _hold(did: int, phase: str = "awaiting_commit") -> None:
    asyncio.run(db_module.update_upgrade_device(did, phase=phase, held_at="2000-01-01T00:00:00+00:00"))


def test_state_of_an_address_only_device_before_and_after(env):
    url, did = f"{env['base']}/state", env["did"]
    empty = env["bob"].get(url)
    assert empty.status_code == 200, empty.text
    assert (empty.json()["before"], empty.json()["after"], empty.json()["hosts"]) == (None, None, [])

    _capture(did, "before", {"Gi1/0/1": "up"})
    _capture(did, "after", {}, finish=False)
    running = env["bob"].get(url).json()
    assert running["after"]["status"] == "running" and running["hosts"] == []

    _capture(did, "after", {"Gi1/0/1": "down"})
    asyncio.run(
        db_module.update_upgrade_device(
            did,
            state_verdict="failed",
            state_reasons=json.dumps(["1 interface down"]),
            commit_override_by="alice",
            commit_override_reason="Port is being moved",
        )
    )
    body = env["bob"].get(url).json()
    assert body["before"]["phase"] == "before" and body["after"]["phase"] == "after"
    host = body["hosts"][0]
    assert host["host_id"] is None and host["hostname"] == AD_HOC_IP
    row = next(a for a in host["areas"] if a["area"] == "interfaces")
    assert row["items"] == [{"item": "Gi1/0/1", "before": "up", "after": "down", "worse": True}]
    assert body["verdict"] == "failed" and body["reasons"] == ["1 interface down"]
    assert body["override"] == {"by": "alice", "reason": "Port is being moved"}
    assert body["before_backup_id"] is None and body["after_backup_id"] is None


def test_state_and_timer_need_the_device_to_be_in_the_campaign(env):
    other = f"/api/upgrades/campaigns/{env['cid']}/devices/{env['did'] + 999}"
    assert env["alice"].get(f"{other}/state").status_code == 404
    assert env["alice"].post(f"{other}/install-state").status_code == 404
    assert env["alice"].get(f"/api/upgrades/campaigns/999999/devices/{env['did']}/state").status_code == 404


def test_read_timer_stores_the_deadline(env):
    _hold(env["did"])
    resp = env["alice"].post(f"{env['base']}/install-state")
    assert resp.status_code == 200, resp.text
    device = _device(env["did"])
    assert resp.json() == {"commit_deadline": device["commit_deadline"], "phase_detail": device["phase_detail"]}
    left = datetime.fromisoformat(device["commit_deadline"]) - datetime.fromisoformat(device["held_at"])
    assert left.total_seconds() == 4200
    assert device["phase"] == "awaiting_commit"
    # The address was typed in, so the switch is asked for its OS first.
    assert env["switch"].commands == ["show version", "show install summary"] and env["switch"].closed


def test_read_timer_is_gated_like_commit(env):
    url = f"{env['base']}/install-state"
    assert env["alice"].post(url).status_code == 409  # not waiting
    _hold(env["did"])
    assert env["bob"].post(url).status_code == 403
    assert env["switch"].commands == []


def test_read_timer_that_cannot_be_read_keeps_what_was_stored(env):
    _hold(env["did"])
    env["switch"].summary = "% Invalid input"
    assert env["alice"].post(f"{env['base']}/install-state").status_code == 502
    assert _device(env["did"])["held_at"] == "2000-01-01T00:00:00+00:00"
    assert env["switch"].closed


def test_read_timer_asks_a_typed_address_what_it_runs(env):
    _hold(env["did"])
    env["switch"].version = "Cisco Nexus Operating System (NX-OS) Software"
    resp = env["alice"].post(f"{env['base']}/install-state")
    assert resp.status_code == 409 and "does not report IOS XE" in resp.text
    assert env["switch"].commands == ["show version"] and env["switch"].closed
    assert _device(env["did"])["held_at"] == "2000-01-01T00:00:00+00:00"


def test_read_timer_does_not_overwrite_a_commit_that_started(env, monkeypatch):
    _hold(env["did"])
    read = upgrades._read_install_state

    async def commit_claims_meanwhile(conn, device_type):
        await db_module.claim_upgrade_device_commit(env["did"])
        return await read(conn, device_type)

    monkeypatch.setattr(upgrades, "_read_install_state", commit_claims_meanwhile)
    assert env["alice"].post(f"{env['base']}/install-state").status_code == 409
    device = _device(env["did"])
    assert device["phase"] == "committing" and device["commit_deadline"] is None
