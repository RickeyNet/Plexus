"""The steps of an upgrade campaign on Aruba AOS-CX.

The switch is a fake SSH connection and its REST API a mock transport. All
output is invented.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import time

import httpx
import pytest
import routes.database as db
from fastapi import HTTPException, UploadFile
from netcontrol.device_state import _area
from netcontrol.drivers import aoscx_rest
from netcontrol.drivers.base import ImageUploadError, image_file_driver
from netcontrol.routes import upgrades

_IMAGE = "FL_10_13_1000.swi"
_CONTENT = b"invented image bytes " * 5000
_SHA = hashlib.sha256(_CONTENT).hexdigest()
_OLD_SHA = "b2" * 32
_IP = "192.0.2.10"
_PASSWORD = "invented-secret"
_PREVIOUS = "primary:10.12.0006"
_PREVIOUS_TEXT = "Previous image: primary slot, release 10.12.0006"
_CONTINUE = "This will reboot the entire switch.\nContinue (y/n)? "
_SAVE = "Do you want to save the current configuration (y/n)? "
_STATE_OK = {"interfaces": _area("ok", items={"1/1/1": "up", "1/1/2": "up"})}
_STATE_LOSS = {"interfaces": _area("ok", items={"1/1/1": "up", "1/1/2": "down"})}
_VSF = "Member ID  MAC Address        Type    Status\n1  02:00:00:00:00:01  JL000A  Conductor\n"
_VSF_BOTH = _VSF + "2  02:00:00:00:00:02  JL000A  Standby\n"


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
        self.replies: dict[str, str] = {}  # command: what it answers instead
        # ``boot system``: its questions in order, what was typed at them, and
        # the slot the switch then boots (None: the one asked for).
        self.questions = [_CONTINUE]
        self.typed: list[str] = []
        self.boots: str | None = None
        self.comes_back = True
        self.after_reload = lambda: None

    def boot(self) -> None:
        self.booted = self.boots or self.default
        self.after_reload()

    def output(self, command: str) -> str:
        if command in self.replies:
            return self.replies[command]
        if command == "show version":
            return f"ArubaOS-CX\nVersion      : FL.{self.slots[self.booted][0]}\nActive Image : {self.booted}\n"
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
    base_prompt = "example-switch"

    def __init__(self, switch: _Switch) -> None:
        self.switch = switch
        self.closed = False
        self.output = ""
        self.questions: list[str] = []
        switch.sessions += 1

    def write_channel(self, text: str) -> None:
        line = text.strip()
        if self.questions:
            self.switch.typed.append(line)
            self.questions.pop(0)
            self.output += f"{line}\n"
            if line != "y":
                self.questions = []
                self.output += "example-switch#"
            elif self.questions:
                self.output += self.questions[0]
            elif self.switch.commands[-1].startswith("boot system"):
                self.closed = True
                self.switch.boot()
            else:
                self.output += "example-switch(config)#"
            return
        self.switch.commands.append(line)
        if line.startswith("boot system "):
            self.switch.default = line.removeprefix("boot system ")
            self.questions = list(self.switch.questions)
        else:
            self.questions = [_CONTINUE]
        self.output += f"{line}\n{self.questions[0]}"

    def read_channel(self) -> str:
        if self.closed:
            raise OSError("Socket is closed")
        output, self.output = self.output, ""
        return output

    def is_alive(self) -> bool:
        return not self.closed

    def send_command(self, command: str, **kwargs) -> str:
        if self.closed:
            raise OSError("Socket is closed")
        assert not self.questions, "typed into a question"
        self.switch.commands.append(command)
        if command == self.switch.drop_on:
            raise OSError("Socket is closed")
        return self.switch.output(command)

    def disconnect(self) -> None:
        return None


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path):
    switch = _Switch()
    # ``states``: what each snapshot reads; ``taken``: the snapshots stored,
    # with what had been sent by then in ``order``.
    record: dict = {
        "row": {},
        "events": [],
        "states": {"before": _STATE_OK, "after": _STATE_OK},
        "taken": {},
        "order": [],
        "image": {"id": 1, "filename": _IMAGE, "sha256_hash": ""},
    }
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)

    async def update(dev_id, **fields):
        record["row"].update(fields)

    async def image_row(filename):
        return dict(record["image"])

    async def update_image(image_id, **fields):
        record["image"].update(fields)

    async def emit(campaign_id, device_id, level, message, host=""):
        record["events"].append((level, message))

    async def noop(*args, **kwargs):
        return None

    async def connect(*args, **kwargs):
        return _Conn(switch)

    async def device_type(dev):
        return "aruba_aoscx"

    async def device(dev_id):
        return {"id": 5, "ip_address": _IP, **record["row"]}

    async def before_state(dev_id):
        return record["taken"].get("before")

    async def snapshot(campaign_id, dev, conn, device_type, ip, phase, backup_id=None):
        record["order"].append((phase, list(switch.commands)))
        state = record["states"][phase]
        if state is None:
            return {"status": "failed", "error": "no answer", "state": {}}, None
        record["taken"][phase] = state
        return {"status": "success", "error": "", "state": state}, None

    async def down(*args, **kwargs):
        return True

    async def back(*args, **kwargs):
        return _Conn(switch) if switch.comes_back else None

    monkeypatch.setattr(db, "get_upgrade_image_by_filename", image_row)
    monkeypatch.setattr(db, "update_upgrade_image", update_image)
    monkeypatch.setattr(db, "get_upgrade_device", device)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_share_running_version", noop)
    monkeypatch.setattr(upgrades, "_wait_for_down", down)
    monkeypatch.setattr(upgrades, "_wait_for_reboot", back)
    monkeypatch.setattr(upgrades, "ACTIVATE_REPLY_POLL_INTERVAL", 0)
    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", noop)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(aoscx_rest, "_transport", httpx.MockTransport(switch.rest))

    async def phase(name: str, images=(("6300M", _IMAGE),), **options):
        dev = {"id": 5, "ip_address": _IP, "hostname": "example-switch", "target_image": "", **record["row"]}
        step = getattr(upgrades, f"_device_{name}")
        options = {"state_settle_wait": 0, "chassis_health_wait": 0, **options}
        credentials = {"username": "admin", "password": _PASSWORD}
        await step(1, dev, credentials, list(images), options)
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
    assert "show needed-updates next-boot secondary" in run.switch.commands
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


def _count_file_hashes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    hashed: list[str] = []
    compute = upgrades._compute_checksum

    def counted(path: str, algorithm: str) -> str:
        hashed.append(algorithm)
        return compute(path, algorithm)

    monkeypatch.setattr(upgrades, "_compute_checksum", counted)
    return hashed


@pytest.mark.asyncio
async def test_transfer_uses_the_hash_stored_at_upload(run, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    async def nothing_stored(filename):
        return None

    async def create(**fields):
        run.record["image"] = {"id": 1, **fields}
        return 1

    async def audit(*args, **kwargs):
        return None

    images = tmp_path / "images"
    images.mkdir()
    with monkeypatch.context() as upload:
        upload.setattr(upgrades, "SOFTWARE_IMAGES_DIR", str(images))
        upload.setattr(upgrades, "_verify_software_images_writable", lambda: None)
        upload.setattr(upgrades, "_get_session", lambda request: None)
        upload.setattr(upgrades, "_audit", audit)
        upload.setattr(db, "get_upgrade_image_by_filename", nothing_stored)
        upload.setattr(db, "create_upgrade_image", create)
        await upgrades._store_uploaded_image(None, UploadFile(io.BytesIO(_CONTENT), filename=_IMAGE))
    assert run.record["image"]["sha256_hash"] == _SHA

    hashed = _count_file_hashes(monkeypatch)
    for _ in range(2):
        row = await run("transfer")
        assert row["transfer_status"] == "completed", _messages(run, "error")
    assert hashed == []
    assert run.switch.requests == ["/login", "/firmware", "/logout"]


@pytest.mark.asyncio
async def test_an_image_without_a_stored_hash_is_hashed_once(run, monkeypatch: pytest.MonkeyPatch) -> None:
    hashed = _count_file_hashes(monkeypatch)
    for _ in range(2):
        row = await run("transfer")
        assert row["transfer_status"] == "completed", _messages(run, "error")
    assert hashed == ["sha256"]
    assert run.record["image"]["sha256_hash"] == _SHA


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


def test_cancel_while_the_switch_has_not_replied(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    switch = _Switch()
    stop = threading.Event()

    async def rest(request: httpx.Request) -> httpx.Response:
        response = switch.rest(request)
        if request.url.path.endswith("/firmware"):
            stop.set()  # the whole image has arrived
            await asyncio.sleep(30)
        return response

    monkeypatch.setattr(aoscx_rest, "_transport", httpx.MockTransport(rest))
    image = tmp_path / _IMAGE
    image.write_bytes(_CONTENT)
    started = time.monotonic()
    with pytest.raises(ImageUploadError, match="The upload was cancelled"):
        aoscx_rest.upload_firmware(_IP, "admin", _PASSWORD, "secondary", _IMAGE, str(image), stop=stop)
    assert time.monotonic() - started < 5
    assert switch.requests == ["/login", "/firmware", "/logout"]


# ── Activate, Verify, Commit and Rollback ────────────────────────────────────


@pytest.fixture
def ready(run):
    """A switch Transfer has finished with."""
    run.switch.slots["secondary"] = ("10.13.1000", _SHA)
    run.record["row"].update(target_image=_IMAGE, transfer_status="completed")
    return run


def _boots(run) -> list[str]:
    return [c for c in run.switch.commands if c.startswith("boot ")]


def _verified(run) -> bool:
    return run.record["row"].get("verify_status") == "completed"


def _failed(run, *texts: str) -> None:
    row = run.record["row"]
    assert row["activate_status"] == "failed", run.record["events"]
    assert not _verified(run)
    for text in texts:
        assert text in row["error_message"], row["error_message"]


@pytest.mark.asyncio
async def test_activate_upgrades_and_verifies(ready) -> None:
    row = await ready("activate")
    assert (row["activate_status"], row["verify_status"], row["state_verdict"]) == ("completed", "completed", "passed")
    assert row["previous_image"] == _PREVIOUS
    assert row["current_version"] == "10.13.1000"
    assert ready.switch.booted == "secondary"
    assert _boots(ready) == ["boot system secondary"]
    assert ready.switch.typed == ["y"]
    # The snapshot first, then the save, then the reload, then the comparison.
    (before, sent_before), (after, sent_after) = ready.record["order"]
    assert (before, after) == ("before", "after")
    assert "write memory" not in sent_before and not [c for c in sent_before if c.startswith("boot ")]
    assert sent_after.index("write memory") < sent_after.index("boot system secondary")
    assert "show switch" not in ready.switch.commands


@pytest.mark.asyncio
async def test_the_save_question_is_answered_before_the_go_ahead(ready) -> None:
    ready.switch.questions = [_SAVE, _CONTINUE]
    await ready("activate")
    assert ready.switch.typed == ["y", "y"]
    assert _verified(ready)


@pytest.mark.asyncio
async def test_an_unknown_question_stops_the_reload(ready) -> None:
    """The slot is the default by then, and the message says so."""
    ready.switch.questions = ["Erase everything (y/n)? "]
    await ready("activate")
    _failed(ready, "Erase everything", "secondary slot is the default now")
    assert ready.switch.typed == ["n"]
    assert ready.switch.booted == "primary"


@pytest.mark.asyncio
async def test_no_reload_without_the_state_before(ready) -> None:
    ready.record["states"]["before"] = None
    await ready("activate")
    _failed(ready, "state before Activate could not be read")
    assert _boots(ready) == []
    assert "previous_image" not in ready.record["row"]


@pytest.mark.asyncio
async def test_no_reload_when_the_slot_does_not_hold_the_image(ready) -> None:
    ready.switch.slots["secondary"] = ("10.13.1000", _OLD_SHA)
    await ready("activate")
    _failed(ready, "SHA-256", "Run Transfer first")
    assert _boots(ready) == []


@pytest.mark.asyncio
async def test_no_reload_when_the_configuration_is_not_saved(ready) -> None:
    ready.switch.replies["write memory"] = "Copying configuration: failed\n"
    await ready("activate")
    _failed(ready, "Activate was NOT sent")
    assert _boots(ready) == []


@pytest.mark.asyncio
async def test_the_switch_does_not_come_back(ready) -> None:
    ready.switch.comes_back = False
    await ready("activate")
    _failed(ready, "Switch unreachable after reboot", "run Verify")
    assert ready.record["row"]["verify_status"] == "failed"
    assert "boot system primary" in _messages(ready, "warn")
    # It answers later: Verify compares, and only that verifies it.
    ready.switch.comes_back = True
    await ready("verify")
    assert _verified(ready)
    assert len(_boots(ready)) == 1


@pytest.mark.asyncio
async def test_a_wrong_version_after_the_reboot(ready) -> None:
    ready.switch.boots = "primary"
    await ready("activate")
    _failed(ready, "Version mismatch", "came back on the release it ran before", _PREVIOUS_TEXT)
    assert "To go back to 10.12.0006, run 'boot system primary'" in _messages(ready, "warn")
    assert [phase for phase, _ in ready.record["order"]] == ["before"]


@pytest.mark.asyncio
async def test_the_target_release_from_the_old_slot_does_not_count(ready) -> None:
    ready.switch.boots = "primary"
    ready.switch.after_reload = lambda: ready.switch.slots.update(primary=("10.13.1000", _SHA))
    await ready("activate")
    _failed(ready, "booted the primary slot", "did not take")


@pytest.mark.asyncio
async def test_a_failed_comparison_never_finishes_the_upgrade(ready) -> None:
    """Not by Activate, Verify, Transfer or Check status: only by a state that matches."""
    ready.record["states"]["after"] = _STATE_LOSS
    await ready("activate")
    _failed(ready, "differs from the state before Activate", _PREVIOUS_TEXT)
    assert ready.record["row"]["state_verdict"] == "failed"
    for phase in ("activate", "verify"):
        await ready(phase)
        assert not _verified(ready), phase
        assert ready.record["row"]["state_verdict"] == "failed"
    for phase in ("transfer", "verify_prestage"):
        ready.record["events"].clear()
        row = await ready(phase)
        assert (row["transfer_status"], row["verify_status"]) == ("completed", "failed"), phase
        assert "has not passed the comparison" in _messages(ready, "warn")
    assert _boots(ready) == ["boot system secondary"]
    # The before snapshot is the one from before the reload, never a new one.
    assert [phase for phase, _ in ready.record["order"]].count("before") == 1

    ready.record["states"]["after"] = _STATE_OK
    await ready("activate")
    assert _verified(ready)
    assert _boots(ready) == ["boot system secondary"]


@pytest.mark.asyncio
async def test_a_held_commit_then_commit(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    """AOS-CX keeps the release it boots: the hold only warns, and Commit has
    nothing to commit."""
    row = await ready("activate", hold_before_commit=True)
    assert "commits during the activate; there is nothing to hold" in _messages(ready, "warn")
    assert (row["phase"], row["verify_status"]) == ("completed", "completed")

    async def campaign(request, campaign_id, write=False):
        return {"id": 1, "options": "{}", "image_map": "{}"}

    async def devices(campaign_id):
        return [{"id": 5, "ip_address": _IP, **ready.record["row"]}]

    monkeypatch.setattr(upgrades, "_require_campaign", campaign)
    monkeypatch.setattr(upgrades, "_get_session", lambda request: {"user": "tester"})
    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)
    sent = list(ready.switch.commands)
    with pytest.raises(HTTPException) as refused:
        await upgrades.commit_devices(1, upgrades.CampaignCommitRequest(device_ids=[5]), None)
    assert refused.value.status_code == 409 and "not waiting for Commit" in refused.value.detail
    assert ready.switch.commands == sent


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "failed", "cancelled"])
@pytest.mark.parametrize("phase", ["activate", "verify"])
@pytest.mark.parametrize("after", [_STATE_OK, _STATE_LOSS])
async def test_a_restart_during_the_reload(ready, status: str, phase: str, after: dict) -> None:
    ready.switch.booted = ready.switch.default = "secondary"
    ready.record["row"].update(activate_status=status, previous_image=_PREVIOUS, state_verdict="")
    ready.record["taken"]["before"] = _STATE_OK
    ready.record["states"]["after"] = after
    await ready("verify_prestage")
    assert not _verified(ready)
    assert "Run Activate or Verify" in _messages(ready, "warn")
    await ready(phase)
    assert _verified(ready) == (after is _STATE_OK)
    assert _boots(ready) == []
    assert [taken for taken, _ in ready.record["order"]] == ["after"]


@pytest.mark.asyncio
async def test_a_restart_before_the_reload_activates_as_usual(ready) -> None:
    ready.record["row"].update(activate_status="running", previous_image=_PREVIOUS, state_verdict="")
    ready.record["taken"]["before"] = _STATE_LOSS
    await ready("activate")
    assert _verified(ready), ready.record["events"]
    assert _boots(ready) == ["boot system secondary"]
    assert [taken for taken, _ in ready.record["order"]] == ["before", "after"]


@pytest.mark.asyncio
async def test_a_reload_whose_state_before_is_gone_fails(ready) -> None:
    ready.switch.booted = "secondary"
    ready.record["row"].update(activate_status="running", previous_image=_PREVIOUS, state_verdict="")
    await ready("verify")
    _failed(ready, "The reload was not compared")


@pytest.mark.asyncio
async def test_rollback_by_hand_then_activate_again(ready) -> None:
    """After a rollback the old verdict and snapshot count for nothing."""
    await ready("activate")
    assert _verified(ready)
    ready.switch.booted = ready.switch.default = "primary"
    await ready("verify")
    _failed(ready, "Version mismatch")
    assert ready.record["row"]["state_verdict"] == ""
    assert "run 'boot system primary'" in _messages(ready, "warn")
    ready.record["states"]["after"] = _STATE_LOSS
    await ready("activate")
    _failed(ready, "differs")
    assert [phase for phase, _ in ready.record["order"]] == ["before", "after"] * 2


@pytest.mark.asyncio
async def test_a_stack_member_that_is_missing(ready) -> None:
    ready.switch.replies["show vsf"] = _VSF_BOTH
    ready.switch.after_reload = lambda: ready.switch.replies.update({"show vsf": _VSF})
    await ready("activate")
    _failed(ready, "stack member 2 is missing", "run Verify")
    assert "all 2 stack members reload" in _messages(ready, "info")
    # The list comes from the stored state once Activate is over.
    ready.record["taken"]["before"] = {
        **_STATE_OK,
        "stack": _area("ok", items={"member 1": "Ready", "member 2": "Ready"}),
    }
    await ready("verify")
    _failed(ready, "stack member 2 is missing")


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True])
async def test_an_unhealthy_stack_before_activate(ready, allowed: bool) -> None:
    ready.switch.replies["show vsf"] = _VSF + "2  02:00:00:00:00:02  JL000A  Not Present\n"
    await ready("activate", allow_degraded_chassis=allowed)
    if allowed:
        assert _verified(ready), ready.record["events"]
    else:
        _failed(ready, "Stack not healthy", "member 2")
        assert _boots(ready) == []


@pytest.mark.asyncio
async def test_a_vsx_member_is_refused(ready) -> None:
    ready.switch.replies["show vsx status"] = "ISL channel : In-Sync\n"
    await ready("activate", allow_degraded_chassis=True)
    _failed(ready, "VSX pairs cannot be upgraded yet")
    assert _boots(ready) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True])
async def test_updates_that_cannot_recover(ready, allowed: bool) -> None:
    ready.switch.replies["show needed-updates next-boot secondary"] = "Module 1/1 CPLD  non-failsafe\n"
    await ready("activate", allow_unsafe_updates=allowed)
    sent = [c for c in ready.switch.commands if c.startswith(("allow-", "boot "))]
    if allowed:
        assert _verified(ready), ready.record["events"]
        assert sent == ["allow-unsafe-updates 30", "boot system secondary"]
    else:
        _failed(ready, "Module 1/1 CPLD", "Allow non-failsafe component updates")
        assert sent == []


@pytest.mark.asyncio
async def test_check_status_reads_the_slot(run) -> None:
    run.record["row"].update(target_image=_IMAGE)
    row = await run("verify_prestage")
    assert row["transfer_status"] == "pending"
    run.switch.slots["secondary"] = ("10.13.1000", _OLD_SHA)
    row = await run("verify_prestage")
    assert row["transfer_status"] == "failed"
    run.switch.slots["secondary"] = ("10.13.1000", _SHA)
    row = await run("verify_prestage")
    assert row["transfer_status"] == "completed"
    assert "activate_status" not in row


# The image library


@pytest.mark.asyncio
async def test_prestage_names_a_misnamed_image(run) -> None:
    name = "FL_10.13.1000.swi"
    listed = upgrades._with_version({"filename": name, "platform": "iosxe", "version": ""})
    assert listed["platform"] == "iosxe"
    images = upgrades._images_for_device([("6300M", name)], {name: "iosxe"}, "aruba_aoscx")
    row = await run("prestage", images=images)
    assert row["prestage_status"] == "failed"
    assert name in row["error_message"] and "not an AOS-CX image name" in row["error_message"]


def test_a_misnamed_image_never_wins_over_a_fitting_one() -> None:
    platforms = {"renamed.swi": "iosxe", _IMAGE: "aos-cx", "switch.bin": "iosxe"}
    image_map = [("6300M", "renamed.swi"), ("63", _IMAGE), ("6", "switch.bin")]
    images = upgrades._images_for_device(image_map, platforms, "aruba_aoscx")
    assert images == [("63", _IMAGE), ("6300M", "renamed.swi")]
    assert upgrades._resolve_image("6300M", images) == _IMAGE


@pytest.mark.parametrize(
    ("filename", "pattern"), [("FL_10_13_1000.swi", ""), ("ArubaOS-CX_6400-6300_10_13_1000.swi", "6400-6300")]
)
def test_an_aos_cx_file_name_is_claimed(filename: str, pattern: str) -> None:
    driver = image_file_driver(filename)
    assert driver is not None and driver.image_platform == "aos-cx"
    assert driver.upgrade_image_model_pattern(filename) == pattern


def test_an_arista_image_name_is_not_claimed() -> None:
    assert image_file_driver("EOS-4.32.1F.swi") is None


@pytest.mark.parametrize("platform", ["iosxe", "", "aos-cx"])
def test_an_image_stored_earlier_is_still_offered_to_aos_cx(platform: str) -> None:
    listed = upgrades._with_version({"filename": _IMAGE, "platform": platform, "version": ""})
    assert (listed["platform"], listed["version"]) == ("aos-cx", "10.13.1000")
    platforms = {_IMAGE: listed["platform"]}
    assert upgrades._images_for_device([("6300M", _IMAGE)], platforms, "aruba_aoscx") == [("6300M", _IMAGE)]
    assert upgrades._images_for_device([("6300M", _IMAGE)], platforms, "cisco_xe") == []
