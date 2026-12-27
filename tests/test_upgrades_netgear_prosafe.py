"""Netgear ProSAFE campaigns against a fake switch: Prestage, Transfer, Activate
and Verify, with what stops each of them.

All output is invented, from the manual's command forms.
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.device_state import _area
from netcontrol.routes import upgrades
from netmiko.exceptions import NetmikoAuthenticationException

_RUNNING = "14.0.6.19"
_TARGET = "14.0.9.10"
_IMAGE = f"M4350-v{_TARGET}.stk"
_CONTENT = b"invented image" * 100
_MAP = [("M4350-", _IMAGE)]
_PROMPT = "(switch) #"
_STATE_OK = {"interfaces": _area("ok", items={"0/1": "up", "0/2": "up"})}
_STATE_LOSS = {"interfaces": _area("ok", items={"0/1": "up", "0/2": "down"})}
_CONFIRM = "Are you sure you want to reload the stack? (y/n)"


class _Switch:
    """The switch itself; every session reads and changes the same state."""

    def __init__(self, *, free: int = 500_000_000, verify: str = "Image verification successful.") -> None:
        self.backup = "none"
        self.free = free
        self.verify = verify
        self.scp_server = False
        self.commands: list[str] = []
        self.sessions: list[_Session] = []
        self.model = "M4350-24X4V"
        self.image1 = _RUNNING
        self.current = self.next = "image1"
        self.units = 1
        self.members: dict[int, str] = {}  # a unit's status, when it is not OK
        self.reloads = True  # False: it takes the reload and stays up
        self.boots = ""  # the slot it comes back on when that is not the selected one
        self.replies: dict[str, str] = {}  # command: what it answers instead
        self.on: dict = {}  # command: called when it is sent

    @property
    def running(self) -> str:
        return self.image1 if self.current == "image1" else self.backup

    def reload(self) -> None:
        for session in self.sessions:
            session.alive = False
        self.current = self.boots or self.next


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
        if command in switch.on:
            switch.on[command]()
        if command in switch.replies:
            return switch.replies[command]
        if command == "show version":
            return f"Machine Model.................. {switch.model}\nSoftware Version............... {switch.running}\n"
        if command == "show bootvar":
            return "unit    image1     image2     current-active    next-active\n" + "".join(
                f"{unit}       {switch.image1}    {switch.backup}    {switch.current}    {switch.next}\n"
                for unit in range(1, switch.units + 1)
            )
        if command.startswith("boot system "):
            switch.next = command.removeprefix("boot system ")
            return _PROMPT
        if command == "write memory confirm":
            return "Configuration Saved!"
        if command == "update bootcode":
            return "Boot code updated successfully."
        if command == "reload":
            return _CONFIRM
        if command == "dir":
            return f" 0  -rw-  1000  Jan 01 2026 00:00:00  image1\nBytes Free: {switch.free}\n"
        if command == "show switch":
            return "".join(
                f"{unit}    {'Mgmt Sw' if unit == 1 else 'Stack Mbr'}    {switch.model}    {switch.model}    "
                f"{switch.members.get(unit, 'OK')}    {switch.running}\n"
                for unit in range(1, switch.units + 1)
            )
        if command.startswith("show running-config"):
            server = "ip scp server enable\n" if switch.scp_server else ""
            return f'hostname "switch"\n{server}'
        if command.endswith("ip scp server enable"):
            switch.scp_server = not command.startswith("no ")
            return _PROMPT
        if command == "image verify image2":
            return switch.verify
        return _PROMPT

    def write_channel(self, text: str) -> None:
        self.switch.commands.append(text)
        if text == "y" and self.switch.reloads:
            self.switch.reload()

    def is_alive(self) -> bool:
        return self.alive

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

    # What each snapshot reads, the ones stored, and the commands sent by then.
    record.update(states={"before": _STATE_OK, "after": _STATE_OK}, taken={}, order=[], back=True)

    async def before_state(dev_id):
        return record["taken"].get("before")

    async def snapshot(campaign_id, dev, conn, device_type, ip, phase, backup_id=None):
        state = record["states"][phase]
        record["order"].append((phase, list(record["switch"].commands)))
        if state is None:
            return {"status": "failed", "error": "no answer", "state": {}}, None
        record["taken"][phase] = state
        return {"status": "success", "error": "", "state": state}, None

    async def down(*args, **kwargs):
        return record["switch"].reloads

    async def back(*args, **kwargs):
        return _Session(record["switch"]) if record["back"] else None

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
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_wait_for_down", down)
    monkeypatch.setattr(upgrades, "_wait_for_reboot", back)
    monkeypatch.setattr(upgrades, "_share_running_version", noop)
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
@pytest.mark.parametrize("running", ["14.0.5.7", "13.0.4.9"])
async def test_prestage_warns_when_the_upgrade_starts_the_password_policy(run, running: str) -> None:
    switch = run["switch"]
    switch.image1 = running
    await _prestage(run)
    assert run["row"]["prestage_status"] == "completed", run["emits"]
    assert any(
        level == "warn" and "must be replaced at the first sign-in" in message for level, message in run["emits"]
    ), run["emits"]
    assert all(command == "dir" or command.startswith("show ") for command in switch.commands)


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
async def test_a_rejected_scp_server_line_leaves_configuration_mode(run) -> None:
    run["switch"].replies["ip scp server enable"] = "% Invalid input detected at '^' marker."
    await _transfer(run)
    commands = run["switch"].commands
    assert commands[commands.index("ip scp server enable") + 1] == "exit"
    assert run["row"]["transfer_status"] == "failed"
    assert "did not accept 'ip scp server enable'" in run["row"]["error_message"]
    assert run["pushes"] == []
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


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edit", "delete"])
async def test_a_switch_with_the_scp_server_left_on_is_not_removed(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    row = {"id": 5, "ip_address": "192.0.2.10", "hostname": "switch", "scp_server_enabled": 1}
    changed: list[str] = []

    async def allow(*args, **kwargs):
        return None

    async def devices(campaign_id):
        return [dict(row)]

    async def change(*args, **kwargs):
        changed.append("changed")

    monkeypatch.setattr(upgrades, "_get_session", lambda request: None)
    monkeypatch.setattr(upgrades, "_require_campaign", allow)
    monkeypatch.setattr(upgrades, "_require_campaign_targets", allow)
    monkeypatch.setattr(upgrades.apc_upgrade, "campaign_mix_error", allow)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)
    for name in ("update_upgrade_campaign", "delete_upgrade_devices_by_campaign", "delete_upgrade_campaign"):
        monkeypatch.setattr(db, name, change)

    with pytest.raises(HTTPException) as refused:
        if action == "edit":
            body = upgrades.CampaignUpdate(name="campaign", host_ids=[], ad_hoc_ips=["192.0.2.11"])
            await upgrades.update_campaign(1, body, None)
        else:
            await upgrades.delete_campaign(1, None)
    assert refused.value.status_code == 409
    assert "switch (192.0.2.10)" in refused.value.detail
    assert changed == []


# ── Activate, Verify, Commit and Rollback ──

_SAVE = "write memory confirm"
_POINT = "boot system image2"
_POINT_BACK = "boot system image1"
_BOOT_CODE = "update bootcode"


@pytest.fixture
def ready(run):
    """A switch Transfer has finished with."""
    run["switch"].backup = _TARGET
    return run


async def _phase(record: dict, phase: str, **options) -> None:
    dev = {"target_image": _IMAGE, **record["row"]}
    options = {"retries": 1, "state_settle_wait": 0, "chassis_health_wait": 0, **options}
    await getattr(upgrades, f"_device_{phase}")(1, dev, {}, _MAP, options)


def _changed(switch: _Switch) -> list[str]:
    """What was sent that changes something, in order."""
    return [
        c for c in switch.commands if c.startswith(("boot ", "write ", "update ", "reload", "configure")) or c == "y"
    ]


def _said(record: dict, text: str) -> bool:
    return any(text in message for _level, message in record["emits"])


def _failed(record: dict, *texts: str) -> None:
    row = record["row"]
    assert row["activate_status"] == "failed", record["emits"]
    assert row.get("verify_status") != "completed"
    for text in texts:
        assert text in row["error_message"], row["error_message"]


def _verified(record: dict) -> bool:
    row = record["row"]
    return (row["activate_status"], row["verify_status"], row["state_verdict"]) == ("completed", "completed", "passed")


@pytest.mark.asyncio
async def test_activate_upgrades_and_verifies(ready) -> None:
    switch = ready["switch"]
    await _phase(ready, "activate")
    assert _verified(ready), ready["emits"]
    assert _changed(switch) == [_SAVE, _POINT, _BOOT_CODE, "reload", "y"]
    sent = switch.commands
    assert sent.index("image verify image2") < sent.index(_SAVE)
    assert "show bootvar" in sent[sent.index(_POINT) : sent.index(_BOOT_CODE)]
    # The state is stored before anything is changed, and compared after.
    assert [phase for phase, _ in ready["order"]] == ["before", "after"]
    assert _SAVE not in ready["order"][0][1] and "reload" in ready["order"][1][1]
    assert (ready["row"]["previous_image"], ready["row"]["current_version"]) == ("image1", _TARGET)


@pytest.mark.asyncio
async def test_the_switch_does_not_come_back(ready) -> None:
    ready["back"] = False
    await _phase(ready, "activate")
    _failed(ready, "Switch unreachable after reboot", "run Verify")
    assert ready["row"]["verify_status"] == "failed"
    assert _said(ready, _POINT_BACK)
    # It answers later: Verify compares, and only that verifies it.
    await _phase(ready, "verify")
    assert _verified(ready), ready["emits"]


@pytest.mark.asyncio
async def test_refused_sign_ins_stop_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    tries = []

    async def connect(*args, **kwargs):
        tries.append(1)
        raise ConnectionError("Failed to connect") from NetmikoAuthenticationException("Authentication failed")

    async def sleep(seconds):
        return None

    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades.asyncio, "sleep", sleep)

    async def emit(*args, **kwargs):
        return None

    monkeypatch.setattr(upgrades, "_emit", emit)
    with pytest.raises(upgrades._SignInRefusedError, match="refuses the sign-in"):
        await upgrades._wait_for_reboot("192.0.2.10", {}, {}, 600, 30, 1, 5, device_type="netgear_prosafe")
    assert len(tries) == 3


@pytest.mark.asyncio
async def test_a_refused_sign_in_fails_the_device_until_verify_compares(ready, monkeypatch) -> None:
    async def refused(*args, **kwargs):
        raise upgrades._SignInRefusedError

    answers = upgrades._wait_for_reboot
    monkeypatch.setattr(upgrades, "_wait_for_reboot", refused)
    await _phase(ready, "activate")
    _failed(ready, "refuses the sign-in", "run Verify")
    assert ready["row"]["state_verdict"] == ""
    monkeypatch.setattr(upgrades, "_wait_for_reboot", answers)
    await _phase(ready, "verify")
    assert _verified(ready), ready["emits"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"boots": "image1"}, "came back on the release it ran before"),
        ({"reloads": False}, "show bootvar names image2"),
    ],
)
async def test_a_wrong_version_after_the_reboot(ready, change: dict, why: str) -> None:
    vars(ready["switch"]).update(change)
    await _phase(ready, "activate")
    _failed(ready, f"Version mismatch: {_RUNNING}", why, "Previous image: image1")
    assert [phase for phase, _ in ready["order"]] == ["before"]


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [_STATE_LOSS, None])
async def test_a_failed_comparison_never_finishes_the_upgrade(ready, after) -> None:
    ready["states"]["after"] = after
    await _phase(ready, "activate")
    _failed(ready, "The state after the reload", "image1")
    assert ready["row"]["state_verdict"] == ("failed" if after else "unread")
    for phase in ("activate", "verify", "transfer", "prestage"):
        await _phase(ready, phase)
        assert not _verified(ready), phase
    assert _changed(ready["switch"]).count("reload") == 1
    ready["states"]["after"] = _STATE_OK
    await _phase(ready, "verify")
    assert _verified(ready), ready["emits"]


@pytest.mark.asyncio
async def test_a_held_commit_then_commit(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    """These switches keep what they boot: the hold only warns, and Commit has
    nothing to do, before a passed comparison as after a failed one."""

    async def campaign(request, campaign_id, write=False):
        return {"id": 1, "options": "{}", "image_map": "{}"}

    async def devices(campaign_id):
        return [dict(ready["row"])]

    monkeypatch.setattr(upgrades, "_require_campaign", campaign)
    monkeypatch.setattr(upgrades, "_get_session", lambda request: {"user": "tester"})
    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)

    async def commit() -> None:
        body = upgrades.CampaignCommitRequest(device_ids=[5], override_reason="accepted by the tester")
        with pytest.raises(HTTPException) as refused:
            await upgrades.commit_devices(1, body, None)  # type: ignore[arg-type]
        assert refused.value.status_code == 409 and "not waiting for Commit" in refused.value.detail

    ready["states"]["after"] = _STATE_LOSS
    await _phase(ready, "activate", hold_before_commit=True)
    assert _said(ready, "there is nothing to hold")
    await commit()
    _failed(ready)
    ready["states"]["after"] = _STATE_OK
    await _phase(ready, "verify", hold_before_commit=True)
    assert _verified(ready), ready["emits"]
    await commit()


@pytest.mark.asyncio
async def test_rollback_by_hand_then_activate_again(ready) -> None:
    switch = ready["switch"]
    ready["states"]["after"] = _STATE_LOSS
    await _phase(ready, "activate")
    assert _said(ready, "Plexus does not roll back by itself")
    steps = [message for _level, message in ready["emits"] if message[:3] in ("1. ", "2. ", "3. ")]
    assert steps == [f"1. {_POINT_BACK}", f"2. {_BOOT_CODE}", "3. reload"]
    assert _POINT_BACK not in switch.commands

    switch.next = "image1"  # the operator does it
    switch.reload()
    await _phase(ready, "verify")
    assert ready["row"]["verify_status"] == "failed"
    assert ready["row"]["state_verdict"] == ""
    ready["states"]["after"] = _STATE_OK
    await _phase(ready, "activate")
    assert _verified(ready), ready["emits"]
    assert _changed(switch).count("reload") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["activate", "verify"])
@pytest.mark.parametrize("after", [_STATE_OK, _STATE_LOSS])
async def test_a_restart_during_the_reload_still_compares(ready, phase: str, after: dict) -> None:
    switch = ready["switch"]
    switch.current = switch.next = "image2"
    ready["row"].update(previous_image="image1", activate_status="running", state_verdict="")
    ready["taken"]["before"] = _STATE_OK
    ready["states"]["after"] = after
    await _phase(ready, phase)
    assert _verified(ready) is (after is _STATE_OK), ready["emits"]
    assert _changed(switch) == []


@pytest.mark.asyncio
async def test_a_reload_whose_state_before_is_gone_is_not_verified(ready) -> None:
    ready["switch"].current = ready["switch"].next = "image2"
    ready["row"].update(previous_image="image1", activate_status="running", state_verdict="")
    await _phase(ready, "activate")
    _failed(ready, "no longer stored")


@pytest.mark.asyncio
async def test_a_failed_boot_code_update_stops_and_the_next_activate_goes_on(ready) -> None:
    """As after a restart between the selection and the reload."""
    switch = ready["switch"]
    switch.replies[_BOOT_CODE] = "Error: update failed."
    await _phase(ready, "activate")
    _failed(ready, "update bootcode did not report success", "any restart boots", f"{_POINT_BACK}, {_BOOT_CODE}")
    assert "reload" not in switch.commands and switch.next == "image2"

    switch.replies.clear()
    switch.commands.clear()
    await _phase(ready, "activate")
    assert _verified(ready), ready["emits"]
    assert "image verify image2" in switch.commands
    assert _changed(switch) == [_SAVE, _BOOT_CODE, "reload", "y"]


@pytest.mark.asyncio
async def test_a_selection_that_did_not_take_is_put_back(ready) -> None:
    switch = ready["switch"]
    switch.replies[_POINT] = _PROMPT
    await _phase(ready, "activate")
    _failed(ready, "not set to boot", "Boot image put back to image1")
    assert _changed(switch) == [_SAVE, _POINT, _POINT_BACK]


@pytest.mark.asyncio
async def test_an_unknown_reload_question_is_not_answered(ready) -> None:
    switch = ready["switch"]
    switch.replies["reload"] = "The system has unsaved changes. Save them now? (y/n)"
    await _phase(ready, "activate")
    _failed(ready, "did not accept the reload", "unsaved changes")
    assert "y" not in switch.commands


@pytest.mark.asyncio
async def test_cancel_before_the_reload(ready) -> None:
    """While the slot is selected it is put back; once the boot code was
    updated the selection stays, and the log says how to go back."""
    switch = ready["switch"]
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(_phase(ready, "activate"))
    switch.on[_POINT] = lambda: loop.call_soon_threadsafe(task.cancel)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert switch.next == "image1" and _BOOT_CODE not in switch.commands

    switch.on = {_BOOT_CODE: lambda: ready["row"].update(activate_status="cancelled")}
    await _phase(ready, "activate")
    assert ready["row"]["activate_status"] == "cancelled"
    assert switch.next == "image2" and "reload" not in switch.commands
    assert "any restart boots the new release" in ready["row"]["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"backup": "14.0.7.1"}, "Run Transfer"),
        ({"verify": "Error: image digest does not match."}, "image verify did not report success"),
        ({"backup": "none", "next": "image2"}, "neither slot is free"),
        ({"image1": "14.0.10.2"}, "does not downgrade"),
        ({"units": 2, "members": {2: "Code Mismatch"}}, "Stack unit 2 is Code Mismatch"),
        ({"replies": {"show bootvar": "Boot table: image1"}}, "could not be read"),
        ({"replies": {_SAVE: "Error: not saved"}}, "was not saved: "),
    ],
)
async def test_activate_refuses_before_the_boot_image_changes(ready, change: dict, why: str) -> None:
    switch = ready["switch"]
    vars(switch).update(change)
    await _phase(ready, "activate")
    if why == "was not saved: ":
        _failed(ready, "write memory did not report success", "Activate was NOT sent")
    else:
        _failed(ready, why)
        assert _changed(switch) == []
    assert not {_POINT, _BOOT_CODE, "reload"} & set(switch.commands)


@pytest.mark.asyncio
async def test_no_reload_without_the_state_before(ready) -> None:
    ready["states"]["before"] = None
    await _phase(ready, "activate")
    _failed(ready, "The state before Activate could not be read")
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
async def test_a_stack_unit_that_is_missing_after_the_reload(ready) -> None:
    switch = ready["switch"]
    switch.units = 2
    ready["states"] = dict.fromkeys(
        ("before", "after"), {**_STATE_OK, "stack": _area("ok", items={"switch 1": "OK", "switch 2": "OK"})}
    )
    switch.on["reload"] = lambda: setattr(switch, "units", 1)
    await _phase(ready, "activate", allow_degraded_chassis=True)
    assert _said(ready, "all 2 stack members reload")
    _failed(ready, "1 of 2 units")
    await _phase(ready, "verify", allow_degraded_chassis=True)
    assert ready["row"]["verify_status"] == "failed"
    switch.units = 2
    await _phase(ready, "verify")
    assert _verified(ready), ready["emits"]


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [False, True])
async def test_an_m4300_upgrade_that_drops_passwords_needs_the_option(ready, accepted: bool) -> None:
    switch = ready["switch"]
    switch.model, switch.image1, switch.backup = "M4300-28G", "12.0.15.7", "12.0.19.24"
    ready["row"]["target_image"] = "M4300-v12.0.19.24.stk"
    await _phase(ready, "activate", accept_password_reset=accepted)
    if accepted:
        assert _verified(ready), ready["emits"]
    else:
        _failed(ready, "sign-in passwords survive")
        assert _changed(switch) == []
    assert not any(command.startswith("image verify") for command in switch.commands)


@pytest.mark.asyncio
async def test_activate_turns_off_the_scp_server_a_cut_off_transfer_left_on(ready) -> None:
    ready["switch"].scp_server = True
    ready["row"]["scp_server_enabled"] = 1
    await _phase(ready, "activate")
    assert _verified(ready), ready["emits"]
    assert ready["switch"].scp_server is False and ready["row"]["scp_server_enabled"] == 0


@pytest.mark.asyncio
async def test_start_up_tells_of_a_cut_off_activate(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    ready["row"].update(campaign_id=1, previous_image="image1", target_image=_IMAGE, restart_note="")

    async def interrupted():
        return [dict(ready["row"])]

    monkeypatch.setattr(db, "get_interrupted_boot_changes", interrupted)
    await upgrades._warn_interrupted_boot_changes()
    assert _said(ready, f"show bootvar may name {_IMAGE}")
    assert _said(ready, f"to point back: {_POINT_BACK}, {_BOOT_CODE}")
    assert ready["row"]["restart_note"] == "told"


# ── Check status ──


@pytest.mark.asyncio
async def test_check_status_reads_the_backup_slot_and_changes_nothing(ready) -> None:
    await _phase(ready, "verify_prestage")
    assert ready["row"]["transfer_status"] == "completed", ready["emits"]
    assert ready["row"]["stack_members"] == 1
    assert ready["row"].get("verify_status") != "completed"
    assert "image verify image2" in ready["switch"].commands
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, status, why",
    [
        ({"backup": "none"}, "pending", "does not hold"),
        ({"verify": "Image verification failed."}, "failed", "Run Transfer"),
    ],
)
async def test_check_status_of_a_slot_that_is_not_ready(ready, change: dict, status: str, why: str) -> None:
    for name, value in change.items():
        setattr(ready["switch"], name, value)
    await _phase(ready, "verify_prestage")
    assert ready["row"]["transfer_status"] == status, ready["emits"]
    assert _said(ready, why)
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
async def test_check_status_does_not_pass_an_upgrade_that_was_not_compared(ready) -> None:
    ready["switch"].current = ready["switch"].next = "image2"
    ready["row"].update(previous_image="image1", state_verdict="")
    ready["taken"]["before"] = _STATE_OK
    await _phase(ready, "verify_prestage")
    assert _said(ready, "has not passed the comparison")
    assert ready["row"].get("verify_status") != "completed"
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("members, done", [(1, True), (2, False)])
async def test_check_status_on_the_target_counts_the_stack(ready, members: int, done: bool) -> None:
    ready["switch"].current = ready["switch"].next = "image2"
    ready["row"]["stack_members"] = members
    await _phase(ready, "verify_prestage")
    assert (ready["row"].get("verify_status") == "completed") is done, ready["emits"]
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
async def test_check_status_again_still_misses_the_stack_unit(ready) -> None:
    ready["switch"].current = ready["switch"].next = "image2"
    ready["row"]["stack_members"] = 2
    for _ in range(2):
        await _phase(ready, "verify_prestage")
        assert ready["row"].get("verify_status") != "completed", ready["emits"]
        assert ready["row"]["stack_members"] == 2
    assert _changed(ready["switch"]) == []


@pytest.mark.asyncio
async def test_prestage_records_how_many_units_a_reload_takes_down(run) -> None:
    run["switch"].units = 2
    await _prestage(run)
    assert run["row"]["stack_members"] == 2, run["emits"]
