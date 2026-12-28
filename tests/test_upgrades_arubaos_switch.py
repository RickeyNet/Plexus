"""The steps of an upgrade campaign on ArubaOS-Switch.

The switch is a fake SSH connection and the SFTP copy a stand-in for the
driver's upload. All output is invented. The platform is still switched off
for campaigns (``upgrade_ready``), so the steps are called directly.
"""

from __future__ import annotations

import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.device_state import _area
from netcontrol.drivers.aruba import ArubaOSSwitchDriver
from netcontrol.drivers.base import ImageUploadError
from netcontrol.routes import upgrades

_CONNECT = upgrades._connect_device  # the ``run`` fixture replaces it
_IMAGE = "WC_16_11_0002.swi"
_CONTENT = b"invented image bytes " * 500
_SIZE = len(_CONTENT)
_OLD, _NEW = "WC.16.10.0009", "WC.16.11.0002"
_IP = "192.0.2.10"
_PREVIOUS = f"primary:{_OLD}"
_SET_DEFAULT = "boot set-default flash secondary"
_BOOT = "boot system flash secondary"
_QUESTION = "The switch will boot from another image. Do you want to continue [y/n]? "
_CONFIG_FILES = """Configuration files:

 id | act pri sec | name
 ---+-------------+-----------------------
  1 |  *   *   *  | config
  2 |             |
"""
_KEEP = "copy config config config plexus-pre-upgrade"
_STATE_OK = {"interfaces": _area("ok", items={"1": "up", "2": "up"})}
_STATE_LOSS = {"interfaces": _area("ok", items={"1": "up", "2": "down"})}
_VSF_ROW = " {number}  02000{number}-00000{number} JL000A 2930F-24G-4SFP+ Switch   128 {status}\n"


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
        # Activate: the slot that runs, what a reload boots (None: the default
        # slot), and how often the switch restarts once more by itself.
        self.booted = "Primary"
        self.boots: str | None = None
        self.second_boots = 0
        self.restarts = 0  # a session does not outlive one
        self.questions = {"boot set-default": _QUESTION, "boot system": _QUESTION}
        self.typed: list[str] = []
        self.replies: dict[str, str] = {}

    def restart(self) -> None:
        self.booted = self.boots or self.default
        self.restarts += 1

    def output(self, command: str) -> str:
        if command in self.replies:
            return self.replies[command]
        if command == "show version":
            release = _OLD if self.booted == "Primary" else self.secondary[1]
            return f"Image stamp:    /ws/invented\n                {release}\nBoot Image:     {self.booted}\n"
        if command == "show config files":
            return _CONFIG_FILES
        if command in ("write memory", _KEEP):
            return ""
        if command in ("show stacking", "show vsf", "show redundancy"):
            return f"Invalid input: {command.split()[1]}"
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
    base_prompt = "access-sw-01"

    def __init__(self, switch: _Switch) -> None:
        self.switch = switch
        self.restarts = switch.restarts
        self.asked = ""
        self.text = ""

    def write_channel(self, text: str) -> None:
        line = text.strip()
        if not self.asked:
            self.switch.commands.append(line)
            question = next(q for start, q in self.switch.questions.items() if line.startswith(start))
            self.asked, self.text = line, f"{line}\n{question}"
            return
        self.switch.typed.append(line)
        command, self.asked = self.asked, ""
        if line == "y" and command.startswith("boot set-default"):
            self.switch.default = command.split()[-1].title()
        elif line == "y":
            self.switch.restart()
        self.text = f"{line}\n{self.base_prompt}# "

    def read_channel(self) -> str:
        if not self.is_alive():
            raise OSError("Socket is closed")
        text, self.text = self.text, ""
        return text

    def send_command(self, command: str, **_: object) -> str:
        assert not self.asked, "typed into a question"
        if self.switch.restarts and self.switch.second_boots and command == "show version":
            self.switch.second_boots -= 1
            self.switch.restart()
        if self.restarts != self.switch.restarts:
            raise OSError("Socket is closed")
        if command == self.switch.drop_on:
            self.switch.dropped = True
        if self.switch.dropped:
            raise OSError("Socket is closed")
        self.switch.commands.append(command)
        return self.switch.output(command)

    def is_alive(self) -> bool:
        return not self.switch.dropped and self.restarts == self.switch.restarts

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

    def upload(self, host, username, password, path, file_path, *, verify, progress, stop, session):
        assert session.is_alive()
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
async def test_an_operator_level_account_is_refused(run, monkeypatch: pytest.MonkeyPatch) -> None:
    switch, row, *_, tmp_path = run

    def operator_session(**device):
        # The session asks for manager level as it opens and stays at ">".
        raise ValueError("Failed to enter enable mode. Please ensure you pass the 'secret' argument")

    monkeypatch.setattr(upgrades, "_connect_device", _CONNECT)
    monkeypatch.setattr(upgrades, "ConnectHandler", operator_session)
    await _prestage(retries=1)
    assert row["prestage_status"] == "failed"
    assert "does not reach manager level" in row["error_message"]
    assert not (tmp_path / "backups").exists()
    assert switch.uploads == [] and switch.commands == []


@pytest.mark.asyncio
async def test_default_boot_on_the_target_slot_refuses_the_copy(run) -> None:
    switch, row, *_ = run
    switch.default = "Secondary"
    await _prestage()
    assert row["prestage_status"] == "failed"
    assert "boot set-default flash primary" in row["error_message"]
    assert switch.uploads == []


# ── Activate, Verify, Commit and Rollback ────────────────────────────────────


@pytest.fixture
def ready(run, monkeypatch: pytest.MonkeyPatch):
    """A switch Prestage has finished with, and a call that runs one step."""
    switch, row, events, *_ = run
    switch.secondary = (_SIZE, _NEW)
    row.update(target_image=_IMAGE, transfer_status="completed", verify_status="pending")

    async def before_state(dev_id):
        return step.taken.get("before")

    async def snapshot(campaign_id, dev, conn, device_type, ip, phase, backup_id=None):
        step.order.append((phase, list(switch.commands)))
        state = step.states[phase]
        if state is None:
            return {"status": "failed", "error": "no answer", "state": {}}, None
        step.taken[phase] = state
        return {"status": "success", "error": "", "state": state}, None

    async def down(*args, **kwargs):
        return bool(switch.restarts)

    async def quiet(*args, **kwargs):
        return None

    async def audit(area, action, user="", detail="", **kwargs):
        step.audits.append((action, user, detail))

    async def step(name: str, *, reason: str | None = None, **options) -> dict:
        extra = {"override_reason": reason, "user": "operator-1"} if reason else {}
        options = {"retries": 0, "check_interval": 0, "state_settle_wait": 0, "chassis_health_wait": 0, **options}
        device = {**_DEV, **row}
        await getattr(upgrades, f"_device_{name}")(1, device, _CREDENTIALS, _MAP, options, **extra)
        return row

    step.switch, step.row, step.events = switch, row, events
    step.states = {"before": _STATE_OK, "after": _STATE_OK}
    step.taken, step.order, step.audits = {}, [], []
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_share_running_version", quiet)
    monkeypatch.setattr(upgrades, "_wait_for_down", down)
    monkeypatch.setattr(upgrades, "_audit", audit)
    monkeypatch.setattr(upgrades, "ACTIVATE_REPLY_POLL_INTERVAL", 0)
    monkeypatch.setattr(upgrades, "SECOND_BOOT_READ_INTERVAL", 0.001)
    monkeypatch.setattr(ArubaOSSwitchDriver, "upgrade_second_boot_wait", 0.002)
    return step


def _messages(step, level: str) -> str:
    return "\n".join(message for found, message in step.events if found == level)


def _boots(step) -> list[str]:
    return [command for command in step.switch.commands if command.startswith("boot ")]


def _verified(step) -> bool:
    return step.row["verify_status"] == "completed"


def _failed(step, *texts: str) -> None:
    assert step.row["activate_status"] == "failed", step.events
    assert not _verified(step)
    for text in texts:
        assert text in step.row["error_message"], step.row["error_message"]


@pytest.mark.asyncio
async def test_activate_upgrades_and_verifies(ready) -> None:
    row = await ready("activate")
    assert (row["activate_status"], row["verify_status"], row["state_verdict"]) == ("completed", "completed", "passed")
    assert (row["previous_image"], row["current_version"]) == (_PREVIOUS, _NEW)
    assert ready.switch.booted == ready.switch.default == "Secondary"
    assert ready.switch.typed == ["y", "y"]
    # The snapshot, the save, the copy for the old release, the default slot, the reload.
    (before, sent_before), (after, sent_after) = ready.order
    assert (before, after) == ("before", "after")
    assert "write memory" not in sent_before
    changes = [c for c in sent_after if c.startswith(("write ", "copy ", "boot "))]
    assert changes == ["write memory", _KEEP, _SET_DEFAULT, _BOOT]


@pytest.mark.asyncio
async def test_a_switch_that_restarts_twice_is_checked_after_the_second(ready) -> None:
    ready.switch.second_boots = 1
    await ready("activate")
    assert _verified(ready), ready.events
    assert ready.switch.restarts == 2
    assert "waiting for the switch again" in _messages(ready, "info")
    assert [phase for phase, _ in ready.order] == ["before", "after"]


@pytest.mark.asyncio
async def test_the_switch_does_not_come_back(ready) -> None:
    await ready("activate", verify_wait=0)
    _failed(ready, "Switch unreachable after reboot", "run Verify")
    assert "boot system flash primary config plexus-pre-upgrade" in _messages(ready, "warn")
    # It answers later: Verify compares, and only that verifies it.
    await ready("verify")
    assert _verified(ready), ready.events
    assert _boots(ready) == [_SET_DEFAULT, _BOOT]


@pytest.mark.asyncio
async def test_a_wrong_version_after_the_reboot(ready) -> None:
    ready.switch.boots = "Primary"
    await ready("activate")
    _failed(ready, "Version mismatch", "came back on the release it ran before", "runs from the primary slot")
    assert [phase for phase, _ in ready.order] == ["before"]


@pytest.mark.asyncio
async def test_verify_after_a_fallback_names_the_booted_slot(ready) -> None:
    ready.switch.boots = "Primary"
    await ready("activate")
    await ready("verify")
    _failed(ready, "Version mismatch", "It runs from the primary slot")


@pytest.mark.asyncio
async def test_a_failed_comparison_never_finishes_the_upgrade(ready) -> None:
    ready.states["after"] = _STATE_LOSS
    await ready("activate")
    _failed(ready, "differs from the state before Activate", "Accept state", "boot set-default flash primary")
    assert ready.row["state_verdict"] == "failed"
    for phase in ("activate", "verify", "transfer", "verify_prestage", "prestage"):
        await ready(phase)
        assert not _verified(ready), phase
        assert ready.row["state_verdict"] == "failed"
    assert _boots(ready) == [_SET_DEFAULT, _BOOT]
    assert [phase for phase, _ in ready.order].count("before") == 1

    ready.states["after"] = _STATE_OK
    await ready("verify")
    assert _verified(ready) and ready.row["state_verdict"] == "passed"


@pytest.mark.asyncio
async def test_an_unread_state_after_the_reload_is_not_done(ready) -> None:
    ready.states["after"] = None
    await ready("activate")
    _failed(ready, "could not be read")
    assert ready.row["state_verdict"] == "unread"


@pytest.mark.asyncio
async def test_a_difference_is_accepted_only_with_a_logged_reason(ready) -> None:
    ready.states["after"] = _STATE_LOSS
    await ready("activate")
    assert await upgrades._state_override_open({**_DEV, **ready.row}, "aruba_osswitch")
    # A reason lifts the comparison only, not the slot or the default slot.
    ready.switch.default = "Primary"
    await ready("verify", reason="port 2 was unplugged")
    _failed(ready, "Default Boot names primary")
    assert ready.audits == []

    ready.switch.default = "Secondary"
    row = await ready("verify", reason="port 2 was unplugged")
    assert _verified(ready), ready.events
    assert (row["state_verdict"], row["commit_override_by"]) == ("failed", "operator-1")
    assert row["commit_override_reason"] == "port 2 was unplugged"
    [(action, user, detail)] = ready.audits
    assert (action, user) == ("upgrade_state_override", "operator-1") and "port 2 was unplugged" in detail
    assert "Accepted by operator-1: port 2 was unplugged" in _messages(ready, "warn")
    # Another Verify keeps it, and there is nothing left to accept.
    await ready("verify")
    assert _verified(ready) and row["state_verdict"] == "failed"
    assert not await upgrades._state_override_open({**_DEV, **row}, "aruba_osswitch")


@pytest.mark.asyncio
async def test_a_held_commit_then_commit(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform has no commit: the hold only warns, and Commit has nothing to commit."""
    row = await ready("activate", hold_before_commit=True)
    assert "commits during the activate; there is nothing to hold" in _messages(ready, "warn")
    assert _verified(ready) and row["phase"] == "completed"

    async def campaign(request, campaign_id, write=False):
        return {"id": 1, "options": "{}", "image_map": "{}"}

    async def devices(campaign_id):
        return [{**_DEV, **row}]

    monkeypatch.setattr(upgrades, "_require_campaign", campaign)
    monkeypatch.setattr(upgrades, "_get_session", lambda request: {"user": "operator-1"})
    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)
    sent = list(ready.switch.commands)
    with pytest.raises(HTTPException) as refused:
        await upgrades.commit_devices(1, upgrades.CampaignCommitRequest(device_ids=[5]), None)
    assert refused.value.status_code == 409 and "not waiting for Commit" in refused.value.detail
    assert ready.switch.commands == sent


@pytest.mark.asyncio
async def test_rollback_by_hand_then_activate_again(ready) -> None:
    """Plexus names the commands and sends none; the old verdict then counts for nothing."""
    ready.states["after"] = _STATE_LOSS
    await ready("activate")
    await ready("verify", reason="port 2 was unplugged")
    assert _verified(ready)
    ready.switch.booted = ready.switch.default = "Primary"
    await ready("verify")
    _failed(ready, "Version mismatch")
    assert (ready.row["state_verdict"], ready.row["commit_override_by"]) == ("", "")
    warned = _messages(ready, "warn")
    assert "Run 'boot set-default flash primary'" in warned
    assert "Run 'boot system flash primary config plexus-pre-upgrade'" in warned
    assert _boots(ready) == [_SET_DEFAULT, _BOOT]

    await ready("activate")
    _failed(ready, "differs")
    assert [phase for phase, _ in ready.order].count("before") == 2


@pytest.mark.parametrize("asked_by", ["boot set-default", "boot system"])
@pytest.mark.asyncio
async def test_an_unknown_question_puts_the_default_slot_back(ready, asked_by) -> None:
    unknown = "Erase the other image [y/n]? "
    ready.switch.questions[asked_by] = unknown
    if asked_by == "boot set-default":
        ready.switch.questions = {_SET_DEFAULT: unknown, **{"boot set-default": _QUESTION, "boot system": _QUESTION}}
    await ready("activate")
    _failed(ready, "Erase the other image", "Nothing was reloaded", f"Boot image put back to {_PREVIOUS}")
    assert ready.switch.default == ready.switch.booted == "Primary"
    assert "n" in ready.switch.typed and ready.switch.restarts == 0


@pytest.mark.parametrize(
    ("command", "reply", "text"),
    [
        ("write memory", "Invalid input: memory", "refused to save"),
        (_KEEP, "Unable to copy: no free configuration slot", "no free configuration slot"),
        ("show config files", "", "active configuration file could not be read"),
        ("verify signature flash secondary", "Signature is invalid", "signature"),
    ],
)
@pytest.mark.asyncio
async def test_nothing_boots_after_a_failed_step(ready, command, reply, text) -> None:
    ready.switch.replies[command] = reply
    await ready("activate")
    _failed(ready, text)
    assert _boots(ready) == []


@pytest.mark.asyncio
async def test_no_reload_without_the_state_before(ready) -> None:
    ready.states["before"] = None
    await ready("activate")
    _failed(ready, "state before Activate could not be read")
    assert _boots(ready) == [] and "write memory" not in ready.switch.commands


@pytest.mark.parametrize(
    ("statuses", "text"),
    [
        (("Commander", "Standby"), "cannot be activated yet"),
        (("Commander", "Missing"), "Stack not healthy: member 2 is Missing"),
        (("Commander", "Resetting"), "could not be read"),
        (("Commander",), ""),
    ],
)
@pytest.mark.asyncio
async def test_a_stack_is_refused_before_the_reload(ready, statuses, text) -> None:
    rows = "".join(_VSF_ROW.format(number=number, status=status) for number, status in enumerate(statuses, 1))
    ready.switch.replies["show vsf"] = rows
    await ready("activate", allow_degraded_chassis=True)
    if text:
        _failed(ready, text, "Nothing was changed or reloaded")
        assert _boots(ready) == []
    else:
        assert _verified(ready), ready.events


@pytest.mark.parametrize("phase", ["activate", "verify"])
@pytest.mark.parametrize("after", [_STATE_OK, _STATE_LOSS, None])
@pytest.mark.asyncio
async def test_a_restart_of_plexus_during_the_reload(ready, phase, after) -> None:
    ready.switch.booted = ready.switch.default = "Secondary"
    ready.row.update(activate_status="running", previous_image=_PREVIOUS, state_verdict="")
    ready.taken["before"] = _STATE_OK
    ready.states["after"] = after
    verdict = "unread" if after is None else "passed" if after is _STATE_OK else "failed"
    await ready("verify_prestage")
    assert not _verified(ready)
    assert "Run Activate or Verify" in _messages(ready, "warn")
    await ready(phase)
    assert _verified(ready) == (after is _STATE_OK)
    assert ready.row["state_verdict"] == verdict
    assert _boots(ready) == []
    assert [taken for taken, _ in ready.order] == ["after"]


@pytest.mark.asyncio
async def test_a_restart_of_plexus_before_the_reload(ready) -> None:
    """Default Boot names the new slot already: Activate goes on with a new snapshot."""
    ready.switch.default = "Secondary"
    ready.row.update(activate_status="running", previous_image=_PREVIOUS, state_verdict="")
    ready.taken["before"] = _STATE_LOSS
    await ready("activate")
    assert _verified(ready), ready.events
    assert _boots(ready) == [_BOOT]
    assert [taken for taken, _ in ready.order] == ["before", "after"]


@pytest.mark.asyncio
async def test_a_cancel_before_the_reload_puts_the_default_slot_back(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    set_next_boot = upgrades._set_next_boot

    async def cancelled_meanwhile(*args) -> None:
        await set_next_boot(*args)
        ready.row["activate_status"] = "cancelled"

    monkeypatch.setattr(upgrades, "_set_next_boot", cancelled_meanwhile)
    await ready("activate")
    assert ready.row["activate_status"] == "cancelled"
    assert ready.switch.default == "Primary" and ready.switch.restarts == 0
    assert "Cancelled before the reload" in ready.row["error_message"]


@pytest.mark.parametrize(
    ("device_type", "failed"), [("aruba_osswitch", True), ("hp_procurve", True), ("cisco_xe", False)]
)
@pytest.mark.asyncio
async def test_a_stale_run_fails_only_this_platform(monkeypatch: pytest.MonkeyPatch, device_type, failed) -> None:
    """After a restart the row says what to do; IOS-XE rows are held as before."""

    async def resolved(dev):
        return device_type

    monkeypatch.setattr(upgrades, "_resolve_device_type", resolved)
    campaign_id = await db.create_upgrade_campaign("aos-switch", "", {"2930F": _IMAGE}, {}, "admin")
    device_id = await db.add_upgrade_device(campaign_id, None, _IP, "")
    await db.update_upgrade_device(device_id, activate_status="running", phase="activate")
    await upgrades._repair_stale_running_campaign({"id": campaign_id, "status": "running_activate"})
    row = await db.get_upgrade_device(device_id)
    assert row["activate_status"] == ("failed" if failed else "running")
    assert ("Default Boot may already name the new release" in (row["error_message"] or "")) == failed
    # A row that has moved on is left alone.
    await db.update_upgrade_device(device_id, activate_status="completed")
    assert not await db.fail_interrupted_upgrade_step(device_id, "activate_status", "late")


# ── The image library ────────────────────────────────────────────────────────


@pytest.mark.parametrize("stored", ["aos-cx", "iosxe", ""])
def test_an_image_stored_earlier_is_read_as_aos_switch(stored: str) -> None:
    listed = upgrades._with_version({"filename": "WC_16_07_0002.swi", "platform": stored, "version": ""})
    assert listed["platform"] == "aos-switch"


def test_an_aos_cx_image_is_not_read_as_aos_switch() -> None:
    listed = upgrades._with_version({"filename": "FL_10_13_1000.swi", "platform": "aos-cx", "version": ""})
    assert listed["platform"] == "aos-cx"
