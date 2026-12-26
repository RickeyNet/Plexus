"""Prestage and Transfer of an upgrade campaign on Aruba AOS-CX.

The switch is a fake SSH connection and its REST API a mock transport. All
output is invented.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading

import httpx
import pytest
import routes.database as db
from netcontrol.drivers import aoscx_rest
from netcontrol.drivers.base import ImageUploadError
from netcontrol.routes import upgrades

_IMAGE = "FL_10_13_1000.swi"
_CONTENT = b"invented image bytes " * 5000
_SHA = hashlib.sha256(_CONTENT).hexdigest()
_OLD_SHA = "b2" * 32
_IP = "192.0.2.10"
_PASSWORD = "invented-secret"


class _Switch:
    """What the fake switch holds, whichever session asks."""

    def __init__(self) -> None:
        self.booted = "primary"
        self.default = "primary"
        self.slots = {"primary": ("10.12.0006", _OLD_SHA), "secondary": ("10.11.1000", _OLD_SHA)}
        self.cpu = 12
        self.commands: list[str] = []
        self.requests: list[str] = []
        self.sessions = 0
        # What an upload does: stores the image, or one of these.
        self.stored_sha = _SHA
        self.upload_reply: httpx.Response | None = None
        self.upload_error: Exception | None = None
        self.store_before_error = False
        self.drop_on: str | None = None

    def output(self, command: str) -> str:
        if command == "show version":
            return f"ArubaOS-CX\nVersion      : FL.10.12.0006\nActive Image : {self.booted}\n"
        if command == "show system":
            return f"Product Name : JL000A 6300M 48G\nCPU Util (%)  : {self.cpu}\nMemory Usage (%) : 30\n"
        if command == "show images":
            blocks = [
                f"ArubaOS-CX {slot.title()} Image\nVersion : FL.{release}\nSHA-256 : {sha}\n"
                for slot, (release, sha) in self.slots.items()
            ]
            return "\n".join(blocks) + f"\nDefault Image : {self.default}\n"
        if command == "show images verify":
            return "Primary : signed, compatible\nSecondary : signed, compatible\n"
        if command.startswith("show needed-updates"):
            return "No component updates are needed"
        if command.startswith("show running-config"):
            return "hostname example-switch\n"
        return ""

    def store(self) -> None:
        self.slots["secondary"] = ("10.13.1000", self.stored_sha)

    def rest(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(aoscx_rest.REST_PATH)
        self.requests.append(path)
        if path != "/firmware":
            return httpx.Response(200)
        assert request.url.params["image"] == "secondary"
        assert _CONTENT in request.read()
        if self.upload_error:
            if self.store_before_error:
                self.store()
            raise self.upload_error
        if self.upload_reply:
            return self.upload_reply
        self.store()
        return httpx.Response(200)


class _Conn:
    def __init__(self, switch: _Switch) -> None:
        self.switch = switch
        switch.sessions += 1

    def send_command(self, command: str, **kwargs) -> str:
        self.switch.commands.append(command)
        if command == self.switch.drop_on:
            raise OSError("Socket is closed")
        return self.switch.output(command)

    def disconnect(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    switch = _Switch()
    record: dict = {"row": {}, "events": []}
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)

    async def update(dev_id, **fields):
        record["row"].update(fields)

    async def emit(campaign_id, device_id, level, message, host=""):
        record["events"].append((level, message))

    async def noop(*args, **kwargs):
        return None

    async def connect(*args, **kwargs):
        return _Conn(switch)

    async def device_type(dev):
        return "aruba_aoscx"

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", noop)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(aoscx_rest, "_transport", httpx.MockTransport(switch.rest))

    async def phase(name: str, **options):
        dev = {"id": 5, "ip_address": _IP, "hostname": "example-switch", "target_image": ""}
        step = upgrades._device_prestage if name == "prestage" else upgrades._device_transfer
        credentials = {"username": "admin", "password": _PASSWORD}
        await step(1, dev, credentials, [("6300M", _IMAGE)], options)
        assert all(_PASSWORD not in message for _level, message in record["events"])
        return record["row"]

    phase.switch = switch
    phase.record = record
    phase.backups = tmp_path / "backups"
    return phase


def _messages(run, level: str) -> str:
    return "\n".join(message for found, message in run.record["events"] if found == level)


@pytest.mark.asyncio
async def test_passing_run(run) -> None:
    row = await run("prestage")
    assert row["prestage_status"] == "completed", _messages(run, "error")
    assert row["model"] == "JL000A 6300M 48G"
    assert row["target_image"] == _IMAGE
    assert row["health_status"] == "passed"
    assert len(list(run.backups.iterdir())) == 1
    assert "write memory" in run.switch.commands
    # No other vendor's commands.
    assert not [c for c in run.switch.commands if c.startswith(("show switch", "show processes", "show platform"))]

    row = await run("transfer")
    assert row["transfer_status"] == "completed", _messages(run, "error")
    assert run.switch.requests == ["/login", "/firmware", "/logout"]
    assert run.switch.slots["primary"] == ("10.12.0006", _OLD_SHA)
    assert "show needed-updates secondary" in run.switch.commands
    assert not [c for c in run.switch.commands if c.startswith("boot ")]


@pytest.mark.asyncio
async def test_high_cpu_fails_the_health_check(run) -> None:
    run.switch.cpu = 95
    row = await run("prestage")
    assert row["prestage_status"] == "failed"
    assert "write memory" not in run.switch.commands


@pytest.mark.asyncio
async def test_live_progress(run, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[dict] = []

    async def broadcast(campaign_id, event):
        events.append(event)

    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    await run("transfer")
    await asyncio.sleep(0.05)
    assert events[-1]["type"] == "transfer_progress"
    assert events[-1]["sent"] == events[-1]["total"] == len(_CONTENT)


@pytest.mark.asyncio
async def test_slot_that_holds_the_image_is_not_uploaded_again(run) -> None:
    run.switch.slots["secondary"] = ("10.13.1000", _SHA)
    row = await run("transfer")
    assert row["transfer_status"] == "completed"
    assert run.switch.requests == []


@pytest.mark.asyncio
async def test_skipped_checksum_sends_the_image_again(run) -> None:
    run.switch.slots["secondary"] = ("10.13.1000", _OLD_SHA)
    row = await run("transfer", skip_md5=True)
    assert row["transfer_status"] == "completed"
    assert "/firmware" in run.switch.requests


@pytest.mark.asyncio
async def test_full_flash(run) -> None:
    run.switch.upload_reply = httpx.Response(500, text=f"No space left on device ({_PASSWORD})")
    row = await run("transfer", retries=2)
    assert row["transfer_status"] == "failed"
    assert "No space left on device" in row["error_message"]
    assert run.switch.requests.count("/firmware") == 1


@pytest.mark.asyncio
async def test_read_only_rest_api_names_the_setting(run) -> None:
    run.switch.upload_reply = httpx.Response(403)
    row = await run("transfer")
    assert "access-mode read-write" in row["error_message"]


@pytest.mark.asyncio
async def test_hash_mismatch(run) -> None:
    run.switch.stored_sha = "c3" * 32
    row = await run("transfer")
    assert row["transfer_status"] == "failed"
    assert "SHA-256" in row["error_message"]
    assert not [c for c in run.switch.commands if c.startswith("show needed-updates")]


@pytest.mark.asyncio
async def test_dropped_upload(run, monkeypatch: pytest.MonkeyPatch) -> None:
    run.switch.upload_error = httpx.ReadError("connection reset")

    async def no_wait(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    row = await run("transfer", retries=1)
    assert row["transfer_status"] == "failed"
    assert "connection to the switch's REST API failed" in row["error_message"]
    assert run.switch.requests.count("/firmware") == 2


@pytest.mark.asyncio
async def test_upload_that_dropped_after_the_switch_stored_it(run) -> None:
    run.switch.upload_error = httpx.ReadError("connection reset")
    run.switch.store_before_error = True
    row = await run("transfer")
    assert row["transfer_status"] == "completed"


@pytest.mark.asyncio
async def test_dropped_session_during_the_image_check(run) -> None:
    run.switch.drop_on = "show images verify"
    row = await run("transfer", skip_md5=True)
    assert row["transfer_status"] == "failed"
    assert "Socket is closed" in row["error_message"]


@pytest.mark.asyncio
async def test_session_that_cannot_be_reopened(run, monkeypatch: pytest.MonkeyPatch) -> None:
    async def connect(*args, **kwargs):
        if run.switch.sessions:
            raise ConnectionError("timed out")
        return _Conn(run.switch)

    monkeypatch.setattr(upgrades, "_connect_device", connect)
    row = await run("transfer")
    assert row["transfer_status"] == "failed"
    assert "run Transfer again" in row["error_message"]


@pytest.mark.asyncio
async def test_image_for_another_series_is_not_sent(run) -> None:
    run.switch.booted = "primary"
    other = "ML_10_13_1000.swi"
    dev = {"id": 5, "ip_address": _IP, "target_image": other}
    await upgrades._device_transfer(1, dev, {"username": "admin", "password": _PASSWORD}, [], {})
    assert "another series" in run.record["row"]["error_message"]
    assert run.switch.requests == []


@pytest.mark.parametrize(
    ("kwargs", "text"),
    [({"verify": True}, None), ({"stop": threading.Event()}, "cancelled")],
)
def test_upload_client(monkeypatch: pytest.MonkeyPatch, tmp_path, kwargs: dict, text: str | None) -> None:
    switch = _Switch()
    monkeypatch.setattr(aoscx_rest, "_transport", httpx.MockTransport(switch.rest))
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)
    if text is None:
        aoscx_rest.upload_firmware("2001:db8::1", "admin", _PASSWORD, "secondary", _IMAGE, str(image), **kwargs)
        assert switch.slots["secondary"] == ("10.13.1000", _SHA)
        return
    kwargs["stop"].set()
    with pytest.raises(ImageUploadError, match=text):
        aoscx_rest.upload_firmware(_IP, "admin", _PASSWORD, "secondary", _IMAGE, str(image), **kwargs)
    assert switch.requests[-1] == "/logout"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["verify_prestage", "activate", "verify"])
async def test_unbuilt_phase_keeps_earlier_results(run, monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    dev = {"id": 5, "ip_address": _IP, "transfer_status": "completed", "phase": "transfer_done", "host_id": None}

    async def one(*args, **kwargs):
        return dict(dev)

    async def all_devices(*args, **kwargs):
        return [dict(dev)]

    async def none(*args, **kwargs):
        return []

    async def noop(*args, **kwargs):
        return None

    async def not_ups(device):
        return False

    monkeypatch.setattr(db, "get_upgrade_device", one)
    monkeypatch.setattr(db, "get_upgrade_devices", all_devices)
    monkeypatch.setattr(db, "get_all_upgrade_images", none)
    monkeypatch.setattr(db, "update_upgrade_campaign", noop)
    monkeypatch.setattr(upgrades.apc_upgrade, "is_ups_device", not_ups)
    await upgrades._run_phase(1, phase, [dict(dev)], {"username": "a", "password": _PASSWORD}, [], {})
    assert run.record["row"] == {}
    assert "only run Prestage and Transfer" in _messages(run, "warn")
    assert run.switch.sessions == 0
