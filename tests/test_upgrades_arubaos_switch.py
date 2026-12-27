"""The Prestage and Transfer steps of a campaign on ArubaOS-Switch.

The switch is a fake SSH connection and the SFTP copy a stand-in for the
driver's upload. All output is invented. The platform is still switched off
for campaigns (``upgrade_ready``), so the steps are called directly.
"""

from __future__ import annotations

import pytest
import routes.database as db
from netcontrol.drivers.aruba import ArubaOSSwitchDriver
from netcontrol.drivers.base import ImageUploadError
from netcontrol.routes import upgrades

_IMAGE = "WC_16_11_0002.swi"
_CONTENT = b"invented image bytes " * 500
_SIZE = len(_CONTENT)
_OLD, _NEW = "WC.16.10.0009", "WC.16.11.0002"
_IP = "192.0.2.10"


class _Switch:
    """What the fake switch holds, whichever session asks."""

    def __init__(self) -> None:
        self.default = "Primary"
        self.secondary = (_SIZE, "WC.16.08.0001")
        self.signature = "Signature is valid"
        self.commands: list[str] = []
        self.uploads: list[str] = []
        # What an upload stores, and what it raises afterwards.
        self.stored = (_SIZE, _NEW)
        self.upload_error: Exception | None = None
        self.dropped = False
        self.drop_after_upload = False
        self.drop_on = ""

    def output(self, command: str) -> str:
        if command == "show version":
            return f"Image stamp:    /ws/invented\n                {_OLD}\nBoot Image:     Primary\n"
        if command == "show flash":
            size, release = self.secondary
            return (
                f"Primary Image   : {_SIZE} 12/21/26 {_OLD}\n"
                f"Secondary Image : {size} 12/21/26 {release}\n"
                f"Default Boot    : {self.default}\n"
            )
        if command == "show modules":
            return "  Chassis: 2930F-24G-4SFP+  JL000A\n"
        if command == "show system information":
            return (
                "  Up Time : 5 days      Memory   - Total   : 300,000,000\n"
                "  CPU Util (%)       : 4                  Free    : 200,000,000\n"
            )
        if command == "show running-config":
            return 'hostname "access-sw-01"\n'
        if command.startswith("verify signature flash"):
            return self.signature
        raise AssertionError(f"unexpected command: {command}")


class _Conn:
    def __init__(self, switch: _Switch) -> None:
        self.switch = switch

    def send_command(self, command: str, **_: object) -> str:
        if command == self.switch.drop_on:
            self.switch.dropped = True
        if self.switch.dropped:
            raise OSError("Socket is closed")
        self.switch.commands.append(command)
        return self.switch.output(command)

    def is_alive(self) -> bool:
        return not self.switch.dropped

    def disconnect(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """The fake switch and what the run recorded on the device row."""
    switch = _Switch()
    row: dict = {}
    events: list[tuple[str, str]] = []
    progress: list[dict] = []
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)

    async def update(dev_id, **fields):
        row.update(fields)

    async def get_row(dev_id):
        return dict(row)

    async def no_before(dev_id):
        return None

    async def emit(campaign_id, device_id, level, message, host=""):
        events.append((level, message))

    async def quiet(*args, **kwargs):
        return None

    async def broadcast(campaign_id, event):
        progress.append(event)

    async def device_type(dev):
        return "aruba_osswitch"

    async def connect(*args, **kwargs):
        if switch.dropped:
            raise ConnectionError("no route")
        return _Conn(switch)

    def upload(self, host, username, password, path, file_path, *, verify, progress, stop):
        switch.uploads.append(path)
        progress(_IMAGE, _SIZE, _SIZE)
        if switch.upload_error:
            raise switch.upload_error
        switch.secondary = switch.stored
        switch.dropped = switch.drop_after_upload

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(db, "get_upgrade_device", get_row)
    monkeypatch.setattr(db, "get_upgrade_before_state", no_before)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", quiet)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(upgrades, "SLOT_SETTLE_INTERVAL", 0)
    monkeypatch.setattr(ArubaOSSwitchDriver, "upgrade_upload_image", upload)
    return switch, row, events, progress, tmp_path


_DEV = {"id": 5, "ip_address": _IP, "hostname": "access-sw-01", "target_image": _IMAGE}
_CREDENTIALS = {"username": "operator", "password": "invented-secret"}
_MAP = [("2930F", _IMAGE)]


async def _prestage(**options) -> None:
    await upgrades._device_prestage(1, dict(_DEV), _CREDENTIALS, _MAP, {"retries": 0, **options})


async def _transfer(**options) -> None:
    await upgrades._device_transfer(1, dict(_DEV), _CREDENTIALS, _MAP, {"retries": 0, **options})


@pytest.mark.asyncio
async def test_a_passing_prestage_and_transfer(run) -> None:
    switch, row, events, progress, tmp_path = run
    await _prestage()
    assert row["prestage_status"] == "completed" and row["health_status"] == "passed"
    assert "transfer_status" not in row
    assert switch.uploads == [f"secondary:{_IMAGE}"]
    assert [p["percent"] for p in progress if p.get("type") == "transfer_progress"] == [100.0]
    assert len(list((tmp_path / "backups").iterdir())) == 1
    assert ("warn", "Secondary holds WC.16.08.0001; a copy to it overwrites that") in events
    assert "write memory" not in switch.commands
    assert not any(c.startswith(("boot ", "show processes", "show switch")) for c in switch.commands)

    await _transfer(skip_md5=True)
    assert row["transfer_status"] == "completed"
    assert len(switch.uploads) == 1  # the slot already held it


@pytest.mark.asyncio
async def test_transfer_alone_copies_and_checks_the_image(run) -> None:
    switch, row, _events, progress, _ = run
    await _transfer()
    assert row["transfer_status"] == "completed" and switch.uploads == [f"secondary:{_IMAGE}"]
    assert progress and "verify signature flash secondary" in switch.commands


@pytest.mark.asyncio
async def test_a_full_flash_fails_with_the_switch_message(run) -> None:
    switch, row, *_ = run
    switch.upload_error = ImageUploadError("The copy failed: No space left on flash", retry=True)
    await _transfer()
    assert row["transfer_status"] == "failed"
    assert "No space left on flash" in row["error_message"]


@pytest.mark.parametrize(
    ("stored", "signature", "text"),
    [((_SIZE - 1, _NEW), "Signature is valid", "bytes"), ((_SIZE, _NEW), "Signature is invalid", "signature")],
)
@pytest.mark.asyncio
async def test_a_copy_that_does_not_match_is_not_staged(run, stored, signature, text) -> None:
    switch, row, *_ = run
    switch.stored, switch.signature = stored, signature
    await _prestage(skip_md5=True)  # no hash is compared, so the option changes nothing
    assert row["prestage_status"] == "failed"
    assert text in row["error_message"] and "not staged" in row["error_message"]


@pytest.mark.asyncio
async def test_a_session_dropped_during_the_copy(run) -> None:
    switch, row, *_ = run
    switch.drop_after_upload = True
    await _transfer()
    assert row["transfer_status"] == "failed"
    assert "could not be checked" in row["error_message"]
    assert "run Transfer again" in row["error_message"]


@pytest.mark.asyncio
async def test_a_session_dropped_before_the_backup_copies_nothing(run) -> None:
    switch, row, *_ = run
    switch.drop_on = "show running-config"
    await _prestage()
    assert row["prestage_status"] == "failed" and "Config backup failed" in row["error_message"]
    assert switch.uploads == []


@pytest.mark.asyncio
async def test_default_boot_on_the_target_slot_refuses_the_copy(run) -> None:
    switch, row, *_ = run
    switch.default = "Secondary"
    await _prestage()
    assert row["prestage_status"] == "failed"
    assert "boot set-default flash primary" in row["error_message"]
    assert switch.uploads == []
