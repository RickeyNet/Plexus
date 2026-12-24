from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module
from netcontrol.routes import upgrades


class _FakeCursor:
    lastrowid = 123

    async def fetchone(self):
        return None

    async def fetchall(self):
        return []


class _FakeDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.commits = 0
        self.closed = False

    async def execute(self, sql, params=()):
        self.executed.append((sql, tuple(params)))
        return _FakeCursor()

    async def commit(self):
        self.commits += 1

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_update_upgrade_campaign_persists_scheduled_at(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeDb()

    async def fake_get_db():
        return fake

    monkeypatch.setattr(db_module, "get_db", fake_get_db)

    ok = await db_module.update_upgrade_campaign(
        7,
        status="scheduled_activate",
        scheduled_at="2026-06-06T01:00:00+00:00",
    )

    assert ok is True
    sql, params = fake.executed[0]
    assert "scheduled_at = ?" in sql
    assert params == (
        "scheduled_activate",
        "2026-06-06T01:00:00+00:00",
        7,
    )
    assert fake.commits == 1
    assert fake.closed is True


@pytest.mark.asyncio
async def test_run_phase_updates_operation_with_terminal_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    devices = [{"id": 10, "ip_address": "10.0.0.10", "activate_status": "pending"}]
    final_devices = [
        {"id": 10, "activate_status": "completed"},
        {"id": 11, "activate_status": "failed"},
        {"id": 12, "activate_status": "cancelled"},
    ]
    operation_updates: list[dict] = []
    campaign_updates: list[dict] = []

    async def fake_emit(*_args, **_kwargs):
        return None

    async def fake_broadcast(*_args, **_kwargs):
        return None

    async def fake_get_upgrade_device(_device_id):
        return {"id": 10, "activate_status": "pending"}

    async def fake_get_upgrade_devices(_campaign_id):
        return final_devices

    async def fake_update_upgrade_campaign(_campaign_id, **kwargs):
        campaign_updates.append(kwargs)

    async def fake_update_upgrade_operation(_operation_id, **kwargs):
        operation_updates.append(kwargs)

    async def fake_device_activate(*_args, **_kwargs):
        return None

    monkeypatch.setattr(upgrades, "_emit", fake_emit)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", fake_broadcast)
    monkeypatch.setattr(upgrades, "_device_activate", fake_device_activate)
    monkeypatch.setattr(upgrades.db, "get_upgrade_device", fake_get_upgrade_device)
    monkeypatch.setattr(upgrades.db, "get_upgrade_devices", fake_get_upgrade_devices)
    monkeypatch.setattr(upgrades.db, "update_upgrade_campaign", fake_update_upgrade_campaign)
    monkeypatch.setattr(upgrades.db, "update_upgrade_operation", fake_update_upgrade_operation)

    await upgrades._run_phase(
        campaign_id=1,
        phase="activate",
        devices=devices,
        credentials={},
        image_map=[],
        options={"parallel": 1},
        operation_id=99,
    )

    assert campaign_updates == [{"status": "activate_partial"}]
    assert operation_updates == [
        {
            "status": "activate_partial",
            "device_count": 3,
            "succeeded": 1,
            "failed": 1,
            "cancelled": 1,
            "completed_at": operation_updates[0]["completed_at"],
            "error_message": ("Activate phase completed with 1 failed and 1 cancelled device(s)."),
        }
    ]


@pytest.mark.asyncio
async def test_cancel_campaign_marks_running_operation_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeTask:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    task = FakeTask()
    operation_updates: list[dict] = []

    async def fake_update_upgrade_campaign(_campaign_id, **_kwargs):
        return True

    async def fake_update_upgrade_operation(_operation_id, **kwargs):
        operation_updates.append(kwargs)
        return True

    async def fake_emit(*_args, **_kwargs):
        return None

    async def fake_broadcast(*_args, **_kwargs):
        return None

    async def fake_get_upgrade_campaign(_campaign_id):
        return {"id": 5, "created_by": "alice"}

    monkeypatch.setattr(upgrades.db, "get_upgrade_campaign", fake_get_upgrade_campaign)
    monkeypatch.setattr(upgrades, "_running_campaigns", {5: task})
    monkeypatch.setattr(upgrades, "_running_campaign_operations", {5: 44})
    monkeypatch.setattr(upgrades.db, "update_upgrade_campaign", fake_update_upgrade_campaign)
    monkeypatch.setattr(upgrades.db, "update_upgrade_operation", fake_update_upgrade_operation)
    monkeypatch.setattr(upgrades, "_emit", fake_emit)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", fake_broadcast)

    result = await upgrades.cancel_campaign(5, request=None)

    assert result == {"ok": True}
    assert task.cancelled is True
    assert operation_updates == [
        {
            "status": "cancelled",
            "completed_at": operation_updates[0]["completed_at"],
            "error_message": "Campaign phase cancelled by user",
        }
    ]


@pytest.mark.asyncio
async def test_scheduled_execute_failure_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    campaign_updates: list[dict] = []
    operation_updates: list[dict] = []
    emitted: list[tuple] = []
    failed = asyncio.Event()

    async def fake_get_upgrade_campaign(_campaign_id):
        return {
            "id": 5,
            "image_map": {"C9200": "cat9k_iosxe.17.15.05.SPA.bin"},
            "options": {"credential_id": 9},
        }

    async def fake_get_credential_raw(_credential_id):
        return {"username": "u", "password": "p", "secret": ""}

    async def fake_get_upgrade_devices(_campaign_id):
        return [{"id": 10, "ip_address": "10.0.0.10"}]

    async def fake_create_upgrade_operation(*_args, **_kwargs):
        return 77

    async def fake_update_upgrade_campaign(_campaign_id, **kwargs):
        campaign_updates.append(kwargs)

    async def fake_update_upgrade_operation(_operation_id, **kwargs):
        operation_updates.append(kwargs)

    async def fake_run_phase(*_args, **_kwargs):
        raise RuntimeError("phase fire failed")

    async def fake_emit(*args, **_kwargs):
        emitted.append(args)
        if args[2] == "error":
            failed.set()

    async def fake_audit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_get_session", lambda _request: {"user": "alice"})
    monkeypatch.setattr("routes.crypto.decrypt", lambda value: value)
    monkeypatch.setattr(upgrades.db, "get_upgrade_campaign", fake_get_upgrade_campaign)
    monkeypatch.setattr(upgrades.db, "get_credential_raw", fake_get_credential_raw)

    async def fake_require_credential_access(credential_id, **_kwargs):
        return await fake_get_credential_raw(credential_id)

    monkeypatch.setattr(upgrades, "require_credential_access", fake_require_credential_access)
    monkeypatch.setattr(upgrades.db, "get_upgrade_devices", fake_get_upgrade_devices)
    monkeypatch.setattr(upgrades.db, "create_upgrade_operation", fake_create_upgrade_operation)
    monkeypatch.setattr(upgrades.db, "update_upgrade_campaign", fake_update_upgrade_campaign)
    monkeypatch.setattr(upgrades.db, "update_upgrade_operation", fake_update_upgrade_operation)
    monkeypatch.setattr(upgrades, "_run_phase", fake_run_phase)
    monkeypatch.setattr(upgrades, "_emit", fake_emit)
    monkeypatch.setattr(upgrades, "_audit", fake_audit)
    monkeypatch.setattr(upgrades, "_running_campaigns", {})
    monkeypatch.setattr(upgrades, "_running_campaign_operations", {})

    # Far enough ahead that a slow machine still asks before the time has come.
    scheduled_at = datetime.now(UTC) + timedelta(seconds=1)
    result = await upgrades.execute_phase(
        5,
        upgrades.CampaignPhaseRequest(phase="activate", scheduled_at=scheduled_at),
        request=None,
    )
    assert result["scheduled"] is True

    await asyncio.wait_for(failed.wait(), timeout=15)

    assert campaign_updates[0]["status"] == "scheduled_activate"
    assert campaign_updates[1]["status"] == "running_activate"
    assert campaign_updates[-1] == {"status": "activate_failed", "scheduled_at": None}
    assert operation_updates[-1]["status"] == "activate_failed"
    assert "Scheduled activate failed" in operation_updates[-1]["error_message"]
    assert any(args[2] == "error" and "Scheduled activate failed" in args[3] for args in emitted)


@pytest.mark.asyncio
async def test_execute_validates_credential_against_campaign_creator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A campaign binds its credential at creation, so execute must validate
    against the campaign's creator — not the operator triggering the phase —
    otherwise a different (even admin) operator running someone else's campaign
    gets a spurious 403."""

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    # The operator triggering the run is NOT the campaign creator.
    monkeypatch.setattr(upgrades, "_get_session", lambda _request: {"user": "bob", "user_id": 2})

    async def fake_get_upgrade_campaign(_campaign_id):
        return {
            "id": 7,
            "image_map": {"C9200": "cat9k_iosxe.bin"},
            "options": {"credential_id": 9},
            "created_by": "alice",
        }

    monkeypatch.setattr(upgrades.db, "get_upgrade_campaign", fake_get_upgrade_campaign)
    monkeypatch.setattr(upgrades, "_running_campaigns", {})

    captured: dict = {}

    class _Stop(Exception):
        pass

    async def fake_require_credential_access(credential_id, **kwargs):
        captured["credential_id"] = credential_id
        captured.update(kwargs)
        raise _Stop()  # short-circuit before the heavy execution machinery

    monkeypatch.setattr(upgrades, "require_credential_access", fake_require_credential_access)

    with pytest.raises(_Stop):
        await upgrades.execute_phase(7, upgrades.CampaignPhaseRequest(phase="activate"), request=None)

    assert captured["credential_id"] == 9
    # Validated against the creator (alice), via the submitter path — not the
    # live session of the triggering operator (bob).
    assert captured.get("submitter_username") == "alice"
    assert captured.get("session") is None
    # Scheduled/unattended upgrades may use a service credential.
    assert captured.get("allow_service") is True


@pytest.mark.asyncio
async def test_resolve_campaign_credential_explicit(monkeypatch):
    """An explicit campaign credential is validated against the creator."""
    captured: dict = {}

    async def fake_require(credential_id, **kwargs):
        captured["credential_id"] = credential_id
        captured.update(kwargs)
        return {"id": credential_id, "username": "u", "password": "p", "secret": ""}

    monkeypatch.setattr(upgrades, "require_credential_access", fake_require)

    cred = await upgrades._resolve_campaign_credential(9, "alice")
    assert cred["id"] == 9
    assert captured["submitter_username"] == "alice"
    assert captured["allow_service"] is True


@pytest.mark.asyncio
async def test_resolve_campaign_credential_falls_back_to_service(monkeypatch):
    """No credential set on an admin's campaign → use the configured service
    credential, with no per-user ownership check (it's the system default)."""
    monkeypatch.setattr(upgrades.state, "AUTH_CONFIG", {"service_credential_id": 42})

    async def fake_get_raw(cred_id):
        return {"id": cred_id, "username": "svc", "password": "p", "secret": "", "is_service": 1}

    async def fake_user(username):
        return {"id": 1, "username": username, "role": "admin"}

    monkeypatch.setattr(upgrades.db, "get_credential_raw", fake_get_raw)
    monkeypatch.setattr(upgrades.db, "get_user_by_username", fake_user)

    called = False

    async def fake_require(*_a, **_k):
        nonlocal called
        called = True
        raise AssertionError("ownership check must not run for the service default")

    monkeypatch.setattr(upgrades, "require_credential_access", fake_require)

    cred = await upgrades._resolve_campaign_credential(None, "alice")
    assert cred["id"] == 42
    assert called is False


@pytest.mark.asyncio
async def test_resolve_campaign_credential_uses_sole_service_credential(monkeypatch):
    """No campaign credential and none selected in Settings, but exactly one
    service credential exists → the campaign runs with it."""
    monkeypatch.setattr(upgrades.state, "AUTH_CONFIG", {})

    async def fake_list_service():
        return [{"id": 4, "name": "svc", "is_service": 1}]

    async def fake_get_raw(cred_id):
        return {"id": cred_id, "username": "svc", "password": "p", "secret": "", "is_service": 1}

    async def fake_user(username):
        return {"id": 1, "username": username, "role": "admin"}

    monkeypatch.setattr(upgrades.db, "get_service_credentials", fake_list_service)
    monkeypatch.setattr(upgrades.db, "get_credential_raw", fake_get_raw)
    monkeypatch.setattr(upgrades.db, "get_user_by_username", fake_user)

    cred = await upgrades._resolve_campaign_credential(None, "alice")
    assert cred["id"] == 4


@pytest.mark.asyncio
async def test_resolve_campaign_credential_ambiguous_service_credentials(monkeypatch):
    """Several service credentials and none selected in Settings → 400 rather
    than guessing which one to run with."""
    from fastapi import HTTPException

    monkeypatch.setattr(upgrades.state, "AUTH_CONFIG", {})

    async def fake_list_service():
        return [{"id": 4, "is_service": 1}, {"id": 7, "is_service": 1}]

    monkeypatch.setattr(upgrades.db, "get_service_credentials", fake_list_service)
    with pytest.raises(HTTPException) as exc:
        await upgrades._resolve_campaign_credential(None, "alice")
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_resolve_campaign_credential_none_configured(monkeypatch):
    """No campaign credential and no service/default configured → 400."""
    from fastapi import HTTPException

    monkeypatch.setattr(upgrades.state, "AUTH_CONFIG", {})

    async def fake_list_service():
        return []

    monkeypatch.setattr(upgrades.db, "get_service_credentials", fake_list_service)
    with pytest.raises(HTTPException) as exc:
        await upgrades._resolve_campaign_credential(None, "alice")
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_campaign_device_counts_treat_every_successful_ending_as_done() -> None:
    campaign = await db_module.create_upgrade_campaign("c-counts", "", {}, {}, "admin")
    endings = {
        "verified-sw": {"verify_status": "completed", "phase": "verified"},
        "completed-sw": {"verify_status": "completed", "phase": "completed"},
        "cpld-skipped-sw": {
            "verify_status": "completed",
            "cpld_status": "skipped",
            "phase": "cpld_not_applicable",
        },
        "failed-sw": {"verify_status": "failed", "phase": "failed"},
        # Verified, but the firmware (CPLD) step failed: not done, counts as failed.
        "cpld-failed-sw": {
            "verify_status": "completed",
            "cpld_status": "failed",
            "phase": "verified",
        },
        # Verified, firmware (CPLD) step still running: neither done nor failed.
        "cpld-running-sw": {
            "verify_status": "completed",
            "cpld_status": "running",
            "phase": "verified",
        },
        # The same for Upgrade EPLD, which can also wait for the vPC peer.
        "epld-failed-sw": {"verify_status": "completed", "epld_status": "failed", "phase": "failed"},
        "epld-held-sw": {"verify_status": "completed", "epld_status": "held", "phase": "epld_waiting"},
        "epld-done-sw": {"verify_status": "completed", "epld_status": "completed", "phase": "epld_done"},
    }
    for i, (name, fields) in enumerate(endings.items(), start=1):
        dev_id = await db_module.add_upgrade_device(campaign, None, f"192.0.2.{i}", name)
        await db_module.update_upgrade_device(dev_id, **fields)

    counts = (await db_module.get_upgrade_device_counts())[campaign]

    assert counts == {"device_count": 9, "devices_completed": 4, "devices_failed": 3}
