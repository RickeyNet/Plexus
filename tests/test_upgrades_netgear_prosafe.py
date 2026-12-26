"""Netgear ProSAFE Prestage and Transfer against a fake switch: a passing run,
a full flash, an image that fails its check and a dropped session.

All output is invented, from the manual's command forms.
"""

from __future__ import annotations

import hashlib

import pytest
import routes.database as db
from netcontrol.routes import upgrades

_RUNNING = "14.0.6.19"
_TARGET = "14.0.9.10"
_IMAGE = f"M4350-v{_TARGET}.stk"
_CONTENT = b"invented image" * 100
_MAP = [("M4350-", _IMAGE)]
_PROMPT = "(switch) #"


class _Switch:
    """The switch itself; every session reads and changes the same state."""

    def __init__(self, *, free: int = 500_000_000, verify: str = "Image verification successful.") -> None:
        self.backup = "none"
        self.free = free
        self.verify = verify
        self.scp_server = False
        self.commands: list[str] = []
        self.sessions: list[_Session] = []


class _Session:
    def __init__(self, switch: _Switch) -> None:
        self.switch = switch
        self.alive = True
        switch.sessions.append(self)

    def send_command(self, command: str, **_: object) -> str:
        if not self.alive:
            raise OSError("Socket is closed")
        switch = self.switch
        switch.commands.append(command)
        if command == "show version":
            return f"Machine Model.................. M4350-24X4V\nSoftware Version............... {_RUNNING}\n"
        if command == "show bootvar":
            return (
                "unit    image1     image2     current-active    next-active\n"
                f"1       {_RUNNING}    {switch.backup}    image1    image1\n"
            )
        if command == "dir":
            return f" 0  -rw-  1000  Jan 01 2026 00:00:00  image1\nBytes Free: {switch.free}\n"
        if command == "show switch":
            return f"1    Mgmt Sw    M4350-24X4V    M4350-24X4V    OK    {_RUNNING}\n"
        if command.startswith("show running-config"):
            server = "ip scp server enable\n" if switch.scp_server else ""
            return f'hostname "switch"\n{server}'
        if command.endswith("ip scp server enable"):
            switch.scp_server = not command.startswith("no ")
            return _PROMPT
        if command == "image verify image2":
            return switch.verify
        return _PROMPT

    def disconnect(self) -> None:
        self.alive = False


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Stub the database, the sign-in and the SCP library around one switch."""
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)
    row: dict = {
        "id": 5,
        "ip_address": "192.0.2.10",
        "hostname": "switch",
        "host_id": None,
        "device_type": "netgear_prosafe",
    }
    record: dict = {"row": row, "emits": [], "pushes": [], "drop": False, "switch": _Switch()}

    async def update_device(dev_id, **fields):
        row.update(fields)

    async def get_device(dev_id):
        return dict(row)

    async def before_state(dev_id):
        return None

    async def get_image(filename):
        return {"id": 1, "md5_hash": hashlib.md5(_CONTENT, usedforsecurity=False).hexdigest()}

    async def emit(campaign_id, device_id, level, message, host=""):
        record["emits"].append((level, message))

    async def noop(*args, **kwargs):
        return None

    async def connect(*args, **kwargs):
        return _Session(record["switch"])

    async def device_type(dev):
        return "netgear_prosafe"

    def scp_put(conn, local_path, remote_path, progress, timeout):
        switch = record["switch"]
        assert switch.scp_server, "pushed with the SCP server off"
        record["pushes"].append(remote_path)
        progress(local_path, len(_CONTENT), len(_CONTENT) // 2)
        if record["drop"]:
            for session in switch.sessions:
                session.alive = False
            raise OSError("Socket is closed")
        switch.backup = _TARGET

    monkeypatch.setattr(db, "update_upgrade_device", update_device)
    monkeypatch.setattr(db, "get_upgrade_device", get_device)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(db, "get_upgrade_image_by_filename", get_image)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", noop)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))
    monkeypatch.setattr(upgrades, "scp_put", scp_put)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    return record


async def _prestage(record: dict) -> None:
    await upgrades._device_prestage(1, dict(record["row"]), {}, _MAP, {"retries": 0})


async def _transfer(record: dict) -> None:
    dev = {**record["row"], "target_image": _IMAGE}
    await upgrades._device_transfer(1, dev, {}, _MAP, {"retries": 0})


@pytest.mark.asyncio
async def test_passing_run_changes_nothing_in_prestage_and_fills_the_backup_slot(run) -> None:
    switch = run["switch"]
    await _prestage(run)
    assert run["row"]["prestage_status"] == "completed", run["emits"]
    assert run["row"]["health_status"] == "passed"
    assert all(command == "dir" or command.startswith("show ") for command in switch.commands)

    await _transfer(run)
    assert run["row"]["transfer_status"] == "completed", run["emits"]
    assert run["pushes"] == ["backup"]
    assert "image verify image2" in switch.commands
    assert switch.scp_server is False
    assert run["row"]["scp_server_enabled"] == 0
    assert not any(command.startswith(("boot ", "reload", "write ", "delete ")) for command in switch.commands)


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [_prestage, _transfer])
async def test_full_flash_refuses_before_anything_changes(run, step) -> None:
    run["switch"] = switch = _Switch(free=10)
    await step(run)
    status = "prestage_status" if step is _prestage else "transfer_status"
    assert run["row"][status] == "failed"
    assert "Not enough free space" in run["row"]["error_message"]
    assert run["pushes"] == []
    assert "configure" not in switch.commands


@pytest.mark.asyncio
async def test_hash_mismatch_fails_the_transfer(run) -> None:
    run["switch"] = switch = _Switch(verify="Error: image digest does not match the signature.")
    await _transfer(run)
    assert run["row"]["transfer_status"] == "failed"
    assert "image verify did not report success" in run["row"]["error_message"]
    assert switch.scp_server is False


@pytest.mark.asyncio
async def test_dropped_session_fails_and_turns_the_scp_server_off_again(run) -> None:
    run["drop"] = True
    await _transfer(run)
    assert run["row"]["transfer_status"] == "failed"
    assert "SCP transfer failed" in run["row"]["error_message"]
    assert run["switch"].scp_server is False
    assert run["row"]["scp_server_enabled"] == 0


@pytest.mark.asyncio
async def test_server_left_on_by_a_cut_off_run_is_turned_off(run) -> None:
    run["switch"].scp_server = True
    run["switch"].backup = _TARGET
    run["row"]["scp_server_enabled"] = 1
    await _transfer(run)
    assert run["row"]["transfer_status"] == "completed", run["emits"]
    assert run["pushes"] == []
    assert run["switch"].scp_server is False
    assert run["row"]["scp_server_enabled"] == 0
