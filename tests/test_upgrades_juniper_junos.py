"""An upgrade campaign on Juniper Junos devices, from Prestage to Verify.

``_Device`` stands in for the switch at the SSH and SCP calls, so everything
above them runs as it does in a campaign. Its output is invented; the shapes
the vendor pages do not show are marked unconfirmed in the design
(docs/superpowers/specs/2026-12-21-upgrade-juniper-junos-design.md).
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.device_state import parse_state
from netcontrol.drivers.juniper_junos import JuniperJunosDriver
from netcontrol.routes import state_captures, upgrades

IP = "192.0.2.10"
PACKAGE = "jinstall-ex-4300-23.4R2.13.tgz"
PATH = f"/var/tmp/{PACKAGE}"
IMAGE = b"package" * 200_000  # 1.3 MB
MD5 = hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()

VALIDATE = f"request system software validate {PATH}"
CHECKSUM = f"file checksum md5 {PATH}"
DRY_RUN = "request system storage cleanup dry-run"
CLEANUP = "request system storage cleanup no-confirm"
SNAPSHOT = "request system snapshot slice alternate"
INSTALL = f"request system software add {PATH} reboot"
OLD, TARGET = "21.4R3.15", "23.4R2.13"
PROMPT = "lab@lab-sw-01"

CONFIG = "set version 21.4R3.15\nset system host-name lab-sw-01\n"
GRES = "set chassis redundancy graceful-switchover\n"
REJECTED = "syntax error, expecting <command>."
ENGINE = (
    "Routing Engine status:\n  Slot 0:\n    Current state                  Master\n"
    "    Memory utilization          45 percent\n"
    "    15 min CPU utilization:\n      Idle                      {idle} percent\n"
)
MEMBER = "{n} (FPC {n})       {status}    LAB000000{n}   ex4300-48t   128   {role}\n"
ONE_MEMBER = "Virtual Chassis ID: 0000.0000.0001\n" + MEMBER.format(n=0, status="Prsnt", role="Master*")
TWO_MEMBERS = ONE_MEMBER + MEMBER.format(n=1, status="Prsnt", role="Backup")
MAJOR = "1 alarms currently active\nAlarm time               Class  Description\n2026-01-01 00:00:00 UTC  Major  PEM 1 Not OK\n"


def _version(release: str = "21.4R3.15", model: str = "ex4300-48t") -> str:
    return f"Hostname: lab-sw-01\nModel: {model}\nJunos: {release}\nJUNOS EX  Software Suite [{release}]\n"


def _storage(avail: str = "2.0G") -> str:
    return (
        "Filesystem              Size       Used      Avail  Capacity   Mounted on\n"
        "/dev/gpt/junos          1.3G       600M       700M       46%  /.mount\n"
        f"/dev/gpt/var            2.4G       400M       {avail}       17%  /.mount/var\n"
    )


def _listing(*paths: str) -> str:
    rows = "".join(f"  11.4K Dec  8 15:00  {path}\n" for path in paths)
    return f"List of files to delete:\n\n         Size Date         Name\n{rows}"


def _ports(second: str = "up") -> str:
    return (
        "Interface               Admin Link Proto    Local                 Remote\n"
        f"ge-0/0/0                up    up\nge-0/0/1                up    {second}\n"
    )


class _Device:
    """The switch: its replies, the files on it and every command it was sent."""

    def __init__(self) -> None:
        self.replies: dict[str, str | Exception] = {
            "show version": _version(),
            "show chassis routing-engine": ENGINE.format(idle=88),
            "show virtual-chassis": ONE_MEMBER,
            "show chassis cluster status": REJECTED,
            "show configuration | display set": CONFIG,
            "show chassis fpc": "  0  Online            34     12          0\n",
            "show chassis environment": "Class Item                 Status     Measurement\nPower PEM 0      OK\n",
            "show chassis alarms": "No alarms currently active\n",
            "show system alarms": "No alarms currently active\n",
            "show system storage": _storage(),
            DRY_RUN: _listing("/var/log/messages.0.gz"),
            CLEANUP: _listing("/var/log/messages.0.gz"),
            "show interfaces terse": _ports(),
            VALIDATE: "Checking compatibility with configuration\nValidation succeeded\n",
        }
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.copies: list[dict] = []
        self.logins = 0
        self.arrives: bytes = IMAGE  # what the copy leaves on the switch
        self.copy_error: Exception | None = None
        # The install: what it prints, whether the switch then reloads, and
        # what differs once it is back (None: it never answers again).
        self.install_output = "Verified the package\nInstalling...\nRebooting\n"
        self.reloads = True
        self.after_reload: dict[str, str | Exception] | None = {"show version": _version(TARGET)}
        self.down = False

    def login(self, **_params) -> _Session:
        self.logins += 1
        if self.down and self.after_reload is None:
            raise OSError("timed out")
        if self.down:
            self.down = False
            self.replies.update(self.after_reload or {})
        return _Session(self)

    def copy(self, session: _Session, **call) -> None:
        self.copies.append(call)
        call["progress4"](PACKAGE.encode(), len(IMAGE), len(self.arrives), (IP, 22))
        self.files[f"{call['file_system']}/{call['dest_file']}"] = self.arrives
        if self.copy_error:
            session.alive = False
            raise self.copy_error


class _Session:
    def __init__(self, device: _Device) -> None:
        self.device = device
        self.alive = True
        self.base_prompt = PROMPT
        self.unread: list[str] = []

    def enable(self) -> None:
        return None

    def is_alive(self) -> bool:
        return self.alive

    def disconnect(self) -> None:
        self.alive = False

    def write_channel(self, text: str) -> None:
        if not self.alive:
            raise OSError("Socket is closed")
        command = text.strip()
        assert "software add" in command, f"only the install is written: {command}"
        self.device.commands.append(command)
        self.unread = [text, self.device.install_output]
        if not self.device.reloads and self.device.install_output.endswith("\n"):
            self.unread.append(f"{PROMPT}> ")

    def read_channel(self) -> str:
        if self.unread:
            return self.unread.pop(0)
        if self.device.reloads:
            self.alive = False
            self.device.down = True
        return ""

    def send_command(self, command: str, **_kwargs) -> str:
        if not self.alive:
            raise OSError("Socket is closed")
        self.device.commands.append(command)
        if command.startswith("file checksum md5 "):
            held = self.device.files.get(command.split()[-1])
            if held is None:
                return f"error: could not find file {command.split()[-1]}"
            return f"MD5 ({command.split()[-1]}) = {hashlib.md5(held, usedforsecurity=False).hexdigest()}"
        reply = self.device.replies.get(command)
        assert reply is not None, f"unexpected command: {command}"
        if isinstance(reply, Exception):
            self.alive = False
            raise reply
        return reply


class _Run:
    """One campaign device: the switch, the stored row and what was logged."""

    def __init__(self) -> None:
        self.switch = _Device()
        self.row: dict = {"id": 5, "host_id": 7, "ip_address": IP, "hostname": "lab-sw-01"}
        self.log: list[tuple[str, str]] = []
        self.progress: list[dict] = []
        self.backups: list[str] = []
        self.states: list[tuple[str, dict]] = []  # the state captures, oldest first

    @property
    def before(self) -> dict | None:
        return next((state for phase, state in reversed(self.states) if phase == "before"), None)

    async def phase(self, phase: str, image_map=(("EX4300", PACKAGE),), **options) -> None:
        step = {
            "prestage": upgrades._device_prestage,
            "transfer": upgrades._device_transfer,
            "activate": upgrades._device_activate,
            "verify": upgrades._device_verify,
            "check": upgrades._device_verify_prestage,
        }[phase]
        login = {"username": "lab", "password": "lab"}
        await step(1, dict(self.row), login, list(image_map), {"dest_path": "flash:", "retries": 1, **options})
        await asyncio.sleep(0)

    def logged(self, level: str, text: str) -> bool:
        return any(lvl == level and text in message for lvl, message in self.log)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path) -> _Run:
    run = _Run()
    image = tmp_path / PACKAGE
    image.write_bytes(IMAGE)

    async def update(_dev_id, **fields):
        run.row.update(fields)

    async def host(_host_id):
        return {"id": 7, "device_type": "juniper_junos"}

    async def emit(_campaign_id, _device_id, level, message, host=""):
        run.log.append((level, message))

    async def broadcast(_campaign_id, event):
        run.progress.append(event)

    async def store(_host_id, config, _full, **_kwargs):
        run.backups.append(config)
        return SimpleNamespace(backup_id=len(run.backups))

    async def quiet(*_args, **_kwargs):
        return None

    async def stored_row(_dev_id):
        return dict(run.row)

    async def before_state(_dev_id):
        return run.before

    async def capture(_dev_id, phase, conn, device_type, _host, **_kwargs):
        replies = run.switch.replies
        for command in state_captures._read_plan(device_type)[0]:
            replies.setdefault(command, REJECTED)
        state = parse_state(device_type, state_captures.read_on_session(conn, device_type))
        status, error = state_captures._outcome(state)
        run.states.append((phase, state))
        return {"capture_id": len(run.states), "status": status, "error": error, "state": state}

    async def went_down(*_args, **_kwargs):
        return run.switch.down

    monkeypatch.setattr(db, "get_upgrade_device", stored_row)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(upgrades, "capture_for_upgrade", capture)
    monkeypatch.setattr(upgrades, "_wait_for_down", went_down)
    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(db, "get_host", host)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_share_running_version", quiet)
    monkeypatch.setattr(upgrades, "store_device_config", store)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image) if name == PACKAGE else None)
    monkeypatch.setattr(upgrades, "ConnectHandler", run.switch.login)
    monkeypatch.setattr(upgrades, "file_transfer", run.switch.copy)
    monkeypatch.setattr(upgrades.asyncio, "sleep", _no_wait(asyncio.sleep))
    return run


def _no_wait(sleep):
    async def no_wait(_seconds, *_args):
        await sleep(0)

    return no_wait


def _never_installs(run: _Run) -> None:
    """No install, reboot or Cisco command went out."""
    for command in run.switch.commands:
        assert "software add" not in command and "reboot" not in command
        assert not command.startswith(("write ", "install ", "dir", "verify ", "show switch", "show processes"))
        assert "flash:" not in command


# ── A passing run ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prestage_checks_backs_up_and_cleans(run: _Run, tmp_path) -> None:
    await run.phase("prestage")

    assert run.row["prestage_status"] == "completed", run.log
    assert run.row["health_status"] == "passed"
    assert (run.row["model"], run.row["current_version"]) == ("EX4300-48T", "21.4R3.15")
    assert run.row["target_image"] == PACKAGE
    assert run.backups == [CONFIG]
    [saved] = (tmp_path / "backups").iterdir()
    assert saved.read_text() == CONFIG
    sent = run.switch.commands
    assert sent.index("show configuration | display set") < sent.index(DRY_RUN) < sent.index(CLEANUP)
    assert run.logged("info", "/var/log/messages.0.gz")
    assert SNAPSHOT not in sent
    _never_installs(run)


@pytest.mark.asyncio
async def test_transfer_copies_with_live_progress_and_checks_the_package(run: _Run) -> None:
    await run.phase("transfer")

    assert run.row["transfer_status"] == "completed", run.log
    [copy] = run.switch.copies
    assert (copy["file_system"], copy["dest_file"]) == ("/var/tmp", PACKAGE)
    [event] = [e for e in run.progress if e["type"] == "transfer_progress"]
    assert (event["percent"], event["total"]) == (100.0, len(IMAGE))
    sent = run.switch.commands
    assert sent.index("show system storage") < sent.index(VALIDATE)
    assert sent[-2:] == [CHECKSUM, VALIDATE]
    assert run.logged("success", "MD5 verified")
    _never_installs(run)


@pytest.mark.asyncio
async def test_package_already_there_is_not_copied_again(run: _Run) -> None:
    run.switch.files[PATH] = IMAGE
    # Room for 1.1 times the package, not for 2.2 times.
    run.switch.replies["show system storage"] = _storage("2.0M")
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert run.switch.copies == []
    assert VALIDATE in run.switch.commands


@pytest.mark.asyncio
async def test_skip_md5_compares_no_hash(run: _Run) -> None:
    await run.phase("transfer", skip_md5=True)
    assert run.row["transfer_status"] == "completed", run.log
    assert run.switch.commands.count(CHECKSUM) == 1  # only whether it is there
    assert not run.logged("info", "MD5")


# ── A full flash ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("storage", "reason"),
    [
        (_storage("2.0M"), "Not enough free space for /var/tmp/: 2 MB free, 3 MB needed"),
        (_storage("0B"), "0 MB free"),
        ("error: could not read", "could not be read"),
    ],
)
async def test_full_or_unreadable_storage_fails_before_the_copy(run: _Run, storage: str, reason: str) -> None:
    run.switch.replies["show system storage"] = storage
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed"
    assert reason in run.row["error_message"]
    assert run.switch.copies == [] and VALIDATE not in run.switch.commands


@pytest.mark.asyncio
async def test_every_virtual_chassis_member_needs_room(run: _Run) -> None:
    run.switch.replies["show virtual-chassis"] = TWO_MEMBERS
    run.switch.replies["show system storage all-members"] = f"fpc0:\n{_storage()}\nfpc1:\n{_storage('1.0M')}"
    await run.phase("transfer")
    assert "on a Virtual Chassis member" in run.row["error_message"]
    assert run.switch.copies == []


# ── A hash mismatch ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_hash_mismatch_after_the_copy_fails(run: _Run) -> None:
    run.switch.arrives = IMAGE[:-1] + b"x"
    await run.phase("transfer")
    assert (run.row["transfer_status"], run.row["error_message"]) == ("failed", "MD5 mismatch after transfer")
    assert VALIDATE not in run.switch.commands


@pytest.mark.asyncio
async def test_part_of_a_copy_left_by_a_restart_is_copied_again(run: _Run) -> None:
    run.switch.files[PATH] = IMAGE[:1000]
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert run.logged("warn", "will re-transfer")
    assert run.switch.files[PATH] == IMAGE


@pytest.mark.asyncio
async def test_part_of_a_copy_needs_the_room_of_a_whole_one(run: _Run) -> None:
    run.switch.files[PATH] = IMAGE[:1000]
    run.switch.replies["show system storage"] = _storage("2.0M")
    await run.phase("transfer")
    assert "3 MB needed" in run.row["error_message"]


@pytest.mark.asyncio
async def test_a_package_the_device_refuses_fails_with_its_words(run: _Run) -> None:
    run.switch.replies[VALIDATE] = "mgd: error: statement not found\nValidation failed\n"
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed"
    assert "mgd: error: statement not found" in run.row["error_message"]


@pytest.mark.asyncio
async def test_crossing_21_2_warns_instead_of_validating(run: _Run) -> None:
    run.switch.replies["show version"] = _version("20.4R3.8")
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert VALIDATE not in run.switch.commands
    assert run.logged("warn", "The configuration is not checked against 23.4R2.13")


# ── A dropped session ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, {"skip_md5": True}])
async def test_session_dropped_partway_through_the_copy_fails(run: _Run, options: dict) -> None:
    run.switch.arrives = IMAGE[:5000]
    run.switch.copy_error = OSError("Socket is closed")
    await run.phase("transfer", **options)
    assert run.row["transfer_status"] == "failed"
    assert run.row["error_message"] == "SCP transfer failed: Socket is closed"
    assert run.switch.logins == 2  # looked again on a new session
    assert VALIDATE not in run.switch.commands


@pytest.mark.asyncio
async def test_session_dropped_after_the_whole_copy_passes(run: _Run) -> None:
    run.switch.copy_error = OSError("Socket is closed")
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert run.switch.commands[-2:] == [CHECKSUM, VALIDATE]


@pytest.mark.asyncio
async def test_refused_shell_names_the_account(run: _Run) -> None:
    run.switch.arrives = b""
    run.switch.copy_error = OSError("Pattern not detected: '[\\\\$#]' in output.")
    await run.phase("transfer")
    assert "check that this account may use it" in run.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prestage", "transfer"])
async def test_session_dropped_while_reading_the_configuration_fails(run: _Run, phase: str) -> None:
    run.switch.replies["show configuration | display set"] = OSError("Socket is closed")
    await run.phase(phase)
    assert run.row[f"{phase}_status"] == "failed"
    assert "Socket is closed" in run.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["show system alarms", DRY_RUN, CLEANUP])
async def test_session_dropped_in_a_best_effort_step_fails_prestage(run: _Run, command: str) -> None:
    run.switch.replies[command] = OSError("Socket is closed")
    await run.phase("prestage")
    assert run.row["prestage_status"] == "failed"
    assert run.row["error_message"] == "The session to the device closed"


@pytest.mark.asyncio
async def test_session_dropped_during_validation_fails(run: _Run) -> None:
    run.switch.replies[VALIDATE] = OSError("Socket is closed")
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed"


# ── Refusals and health ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prestage", "transfer"])
@pytest.mark.parametrize(
    ("replies", "options", "reason"),
    [
        ({"show configuration | display set": CONFIG + GRES}, {}, "graceful Routing Engine switchover"),
        ({"show configuration | display set": ""}, {}, "configuration could not be read"),
        ({"show version": _version("24.2R1.13")}, {}, "does not downgrade"),
        ({"show version": _version(model="srx345")}, {}, "is not a package for"),
        ({}, {"issu": True}, "In-service upgrade is not supported"),
        ({}, {"dest_path": "/var/home/"}, "copied to /var/tmp/ only"),
    ],
)
async def test_refused_before_anything_changes(run: _Run, phase, replies, options, reason) -> None:
    run.switch.replies.update(replies)
    run.row["target_image"] = PACKAGE
    options = {"skip_health_check": True, "allow_degraded_chassis": True, **options}
    await run.phase(phase, image_map=[("X", PACKAGE)], **options)
    assert run.row[f"{phase}_status"] == "failed"
    assert reason in run.row["error_message"]
    assert run.switch.copies == [] and run.backups == []
    assert not any(command.startswith("request") for command in run.switch.commands)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ({"show chassis alarms": MAJOR}, "Major alarm: "),
        ({"show chassis routing-engine": ENGINE.format(idle=5)}, "CPU 95% (critical)"),
        ({"show chassis fpc": "  0  Offline\n"}, "Slot 0 is offline"),
    ],
)
async def test_health_problem_fails_prestage_unless_skipped(run: _Run, replies: dict, reason: str) -> None:
    run.switch.replies.update(replies)
    await run.phase("prestage")
    assert (run.row["prestage_status"], run.row["health_status"]) == ("failed", "failed")
    assert run.logged("error", reason)
    assert DRY_RUN not in run.switch.commands

    await run.phase("prestage", skip_health_check=True)
    assert run.row["prestage_status"] == "completed", run.log


# ── Cleanup and the alternate partition ──────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listing", [_listing(PATH), _listing("/var/sw/pkg/old.tgz"), _listing("/var/tmp"), "", REJECTED]
)
async def test_cleanup_that_would_delete_what_is_needed_is_skipped(run: _Run, listing: str) -> None:
    run.switch.replies[DRY_RUN] = listing
    await run.phase("prestage")
    assert run.row["prestage_status"] == "completed", run.log
    assert run.logged("warn", "Storage cleanup skipped")
    assert CLEANUP not in run.switch.commands


@pytest.mark.asyncio
async def test_no_matching_image_warns_and_keeps_every_file(run: _Run) -> None:
    await run.phase("prestage", image_map=[("QFX", PACKAGE)])
    assert run.row["prestage_status"] == "completed", run.log
    assert run.logged("warn", "No image map match")
    assert DRY_RUN not in run.switch.commands


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("members", "reply", "status"),
    [(1, "Copying...\n", "completed"), (2, "Copying...\n", "completed"), (1, REJECTED, "failed")],
)
async def test_copy_to_the_alternate_partition_is_optional(run: _Run, members: int, reply: str, status: str) -> None:
    command = SNAPSHOT + (" all-members" if members > 1 else "")
    run.switch.replies["show virtual-chassis"] = TWO_MEMBERS if members > 1 else ONE_MEMBER
    run.switch.replies[command] = reply
    run.switch.replies["show system snapshot media internal"] = "Information for snapshot on internal\n"
    await run.phase("prestage", copy_to_alternate=True)
    assert run.row["prestage_status"] == status, run.log
    assert command in run.switch.commands


# ── Already on the target ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_device_on_the_target_is_done(run: _Run) -> None:
    run.switch.replies["show version"] = _version("23.4R2.13")
    await run.phase("transfer")
    assert run.row["verify_status"] == "completed"
    assert run.switch.copies == []


@pytest.mark.asyncio
@pytest.mark.parametrize("activate", ["running", "failed", "cancelled", "completed"])
async def test_transfer_does_not_verify_an_activate_that_was_not_compared(run: _Run, activate: str) -> None:
    run.switch.replies["show version"] = _version("23.4R2.13")
    run.row.update(activate_status=activate, verify_status="pending")
    await run.phase("transfer")
    assert (run.row["transfer_status"], run.row["activate_status"]) == ("completed", activate)
    assert run.row["verify_status"] == "pending"
    assert run.logged("warn", "was not verified")


@pytest.mark.asyncio
async def test_a_service_release_is_not_the_target(run: _Run) -> None:
    """Part of the release text in common is not the same release."""
    run.switch.replies["show version"] = _version("23.4R2.1")
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert len(run.switch.copies) == 1


# ── Activate and Verify ──────────────────────────────────────────────────────

ONE_READ = {"state_settle_wait": 0, "chassis_health_wait": 0}
TWO_VERSIONS = "fpc0:\n{}\nfpc1:\n{}"


def _started(minutes_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()


@pytest.fixture
def ready(run: _Run) -> _Run:
    """A device that Prestage and Transfer are done with."""
    run.switch.files[PATH] = IMAGE
    run.row.update(
        target_image=PACKAGE,
        prestage_status="completed",
        transfer_status="completed",
        activate_status="pending",
        verify_status="pending",
    )
    return run


def _installs(run: _Run) -> list[str]:
    return [command for command in run.switch.commands if "software add" in command]


def _never_rolls_back(run: _Run) -> None:
    for command in run.switch.commands:
        assert "rollback" not in command and not command.startswith(("request system reboot", "commit", "install "))


@pytest.mark.asyncio
async def test_activate_installs_reloads_compares_and_verifies(ready: _Run) -> None:
    await ready.phase("activate")

    assert (ready.row["activate_status"], ready.row["verify_status"]) == ("completed", "completed"), ready.log
    assert (ready.row["phase"], ready.row["state_verdict"]) == ("completed", "passed")
    assert ready.row["current_version"] == TARGET
    sent = ready.switch.commands
    assert _installs(ready) == [INSTALL]
    assert [phase for phase, _ in ready.states] == ["before", "after"]
    at = sent.index(INSTALL)
    assert (
        sent.index("show configuration | display set") < sent.index(CHECKSUM) < sent.index("show interfaces terse") < at
    )
    assert "show interfaces terse" in sent[at:]
    assert ready.backups[0] == CONFIG
    assert ready.logged("success", f"Version verified: {TARGET}")
    assert not any(command.startswith(("dir", "show switch", "show install")) for command in sent)
    _never_rolls_back(ready)


@pytest.mark.asyncio
async def test_switch_that_does_not_come_back_fails(ready: _Run) -> None:
    ready.switch.after_reload = None
    await ready.phase("activate", verify_wait=0)
    assert (ready.row["activate_status"], ready.row["verify_status"]) == ("failed", "failed")
    assert "Switch unreachable after reboot" in ready.row["error_message"]
    assert "Do not power cycle" in ready.row["error_message"]
    assert "request system software rollback" in ready.row["error_message"]

    # It answers later: Verify judges it against the state stored before.
    ready.switch.after_reload = {"show version": _version(TARGET), "show interfaces terse": _ports("down")}
    await ready.phase("verify", **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert "Interfaces down" in ready.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("release", [OLD, "23.4R2-S4.11", "23.4R2.1"])
async def test_wrong_version_after_the_reboot_fails(ready: _Run, release: str) -> None:
    ready.switch.after_reload = {"show version": _version(release)}
    await ready.phase("activate")
    assert (ready.row["activate_status"], ready.row["verify_status"]) == ("failed", "failed")
    assert f"Version mismatch: {release}" in ready.row["error_message"]
    assert [phase for phase, _ in ready.states] == ["before"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [False, True])
async def test_failed_comparison_fails_until_the_state_is_back(ready: _Run, hold: bool) -> None:
    ready.switch.after_reload = {"show version": _version(TARGET), "show interfaces terse": _ports("down")}
    options = {"hold_before_commit": hold, **ONE_READ}
    await ready.phase("activate", **options)
    assert (ready.row["activate_status"], ready.row["verify_status"]) == ("failed", "failed")
    assert (ready.row["phase"], ready.row["state_verdict"]) == ("failed", "failed")
    assert f"This platform committed {TARGET} during the activate" in ready.row["error_message"]

    # No later step marks it done while the difference is there.
    for phase in ("activate", "verify", "transfer", "activate"):
        await ready.phase(phase, **options)
        assert ready.row["verify_status"] == "failed", phase
        assert ready.row["phase"] != "verified"
    assert _installs(ready) == [INSTALL]
    assert [phase for phase, _ in ready.states].count("before") == 1

    ready.switch.replies["show interfaces terse"] = _ports()
    await ready.phase("verify", **options)
    assert (ready.row["verify_status"], ready.row["state_verdict"]) == ("completed", "passed"), ready.log
    _never_rolls_back(ready)


@pytest.mark.asyncio
async def test_verify_with_a_reason_accepts_a_failed_comparison(ready: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    audits: list[tuple[str, str, str]] = []

    async def audit(_area, action, *, user="", detail="", **_kwargs):
        audits.append((action, user, detail))

    monkeypatch.setattr(upgrades, "_audit", audit)
    ready.switch.after_reload = {"show version": _version(TARGET), "show interfaces terse": _ports("down")}
    await ready.phase("activate", **ONE_READ)
    assert "use Accept state and give a reason" in ready.row["error_message"]
    assert await upgrades._state_override_open(ready.row, "juniper_junos")

    login = {"username": "lab", "password": "lab"}
    options = {"dest_path": "flash:", "retries": 1, **ONE_READ}
    reason = "The port was retired"
    await upgrades._device_verify(
        1, dict(ready.row), login, [("EX4300", PACKAGE)], options, override_reason=reason, user="lab-admin"
    )
    row = ready.row
    assert (row["phase"], row["verify_status"], row["activate_status"]) == ("verified", "completed", "completed")
    # What was accepted stays on record.
    assert (row["state_verdict"], row["commit_override_by"], row["commit_override_reason"]) == (
        "failed",
        "lab-admin",
        reason,
    )
    assert "Interfaces down" in row["state_reasons"]
    [(action, user, detail)] = audits
    assert (action, user) == ("upgrade_state_override", "lab-admin") and reason in detail
    assert ready.logged("warn", f"Accepted by lab-admin: {reason}")
    assert not await upgrades._state_override_open(ready.row, "juniper_junos")
    assert _installs(ready) == [INSTALL]


@pytest.mark.asyncio
async def test_state_that_cannot_be_read_after_the_reload_fails(ready: _Run) -> None:
    ready.switch.after_reload = {"show version": _version(TARGET), "show interfaces terse": ""}
    await ready.phase("activate", **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert ready.row["state_verdict"] in ("failed", "unread")


@pytest.mark.asyncio
async def test_hold_before_commit_warns_and_commit_has_nothing_to_send(
    ready: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Junos runs what it booted, so nothing waits and Commit is refused."""
    await ready.phase("activate", hold_before_commit=True)
    assert ready.logged("warn", "This platform commits during the activate; there is nothing to hold")
    assert (ready.row["verify_status"], ready.row["state_verdict"]) == ("completed", "passed"), ready.log
    assert ready.row["phase"] != "awaiting_commit"

    async def campaign(*_args, **_kwargs):
        return {"id": 1, "options": "{}", "image_map": "{}"}

    async def devices(_campaign_id):
        return [dict(ready.row)]

    monkeypatch.setattr(upgrades, "_get_session", lambda _request: {"user": "lab"})
    monkeypatch.setattr(upgrades, "_require_campaign", campaign)
    monkeypatch.setattr(db, "get_upgrade_devices", devices)
    sent = list(ready.switch.commands)
    for body in (upgrades.CampaignCommitRequest(), upgrades.CampaignCommitRequest(device_ids=[5])):
        with pytest.raises(HTTPException) as refused:
            await upgrades.commit_devices(1, body, None)
        assert refused.value.status_code == 409
        assert "waiting for Commit" in refused.value.detail
    assert ready.switch.commands == sent
    _never_rolls_back(ready)


@pytest.mark.asyncio
async def test_rollback_is_by_hand_and_can_be_upgraded_again(ready: _Run) -> None:
    ready.switch.after_reload = {"show version": _version(TARGET), "show interfaces terse": _ports("down")}
    await ready.phase("activate", copy_to_alternate=True, **ONE_READ)
    message = ready.row["error_message"]
    assert "Plexus sent no rollback" in message
    assert "'request system software rollback'" in message and "'request system reboot'" in message
    assert "'request system reboot slice alternate'" in message
    _never_rolls_back(ready)

    # The operator rolls it back; Verify says so and Activate starts over.
    ready.switch.replies.update({"show version": _version(OLD), "show interfaces terse": _ports()})
    await ready.phase("verify")
    assert f"running {OLD}, expected {TARGET}" in ready.row["error_message"]
    ready.switch.after_reload = {"show version": _version(TARGET)}
    await ready.phase("activate")
    assert ready.row["verify_status"] == "completed", ready.log
    assert _installs(ready) == [INSTALL, INSTALL]
    assert [phase for phase, _ in ready.states].count("before") == 2


# ── The install command ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("error: not enough space to install\n", "Activate failed on the switch: error: not enough space"),
        ("Done\n", "did not go offline"),
        ("Overwrite the package? [yes,no] ", "asked a question Plexus does not answer"),
    ],
)
async def test_install_that_does_not_reload_fails(ready: _Run, output: str, reason: str) -> None:
    ready.switch.reloads = False
    ready.switch.install_output = output
    await ready.phase("activate")
    assert ready.row["activate_status"] == "failed"
    assert reason in ready.row["error_message"]
    assert _installs(ready) == [INSTALL]
    assert ready.switch.logins == 1


@pytest.mark.asyncio
async def test_install_that_never_ends_fails(ready: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    ready.switch.reloads = False
    ready.switch.install_output = "Installing the package"  # no prompt after it
    monkeypatch.setattr(JuniperJunosDriver, "upgrade_reboot_wait", lambda _self, members=1: 0)
    await ready.phase("activate")
    assert ready.row["activate_status"] == "failed"
    assert "may still be running" in ready.row["error_message"]


@pytest.mark.asyncio
async def test_crossing_21_2_installs_without_validation_and_warns(ready: _Run) -> None:
    ready.switch.replies["show version"] = _version("20.4R3.8")
    await ready.phase("activate")
    assert _installs(ready) == [f"request system software add {PATH} no-validate reboot"]
    assert ready.logged("warn", "The configuration is not checked against")


# ── Refused before anything changes ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "held", "options", "reason"),
    [
        ({"show configuration | display set": CONFIG + GRES}, IMAGE, {}, "graceful Routing Engine switchover"),
        ({"show version": _version("24.2R1.13")}, IMAGE, {}, "does not downgrade"),
        ({}, IMAGE, {"issu": True}, "In-service upgrade is not supported"),
        ({}, None, {}, "Run Transfer first"),
        ({}, IMAGE[:1000], {}, "does not match the server copy"),
        ({"show chassis alarms": MAJOR}, IMAGE, {}, "Major alarm: PEM 1 Not OK"),
        ({"show chassis fpc": "  0  Offline\n"}, IMAGE, {}, "Slot 0 is offline"),
        ({"show system alarms": OSError("Socket is closed")}, IMAGE, {}, "Socket is closed"),
        ({"show interfaces terse": OSError("Socket is closed")}, IMAGE, {}, ""),
    ],
)
async def test_activate_refused_before_the_install(ready: _Run, replies, held, options, reason) -> None:
    ready.switch.replies.update(replies)
    ready.switch.files = {PATH: held} if held else {}
    await ready.phase("activate", **options)
    assert ready.row["activate_status"] == "failed"
    assert reason in ready.row["error_message"]
    assert _installs(ready) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe_name", [False, True])
async def test_activate_cannot_compare_without_the_server_copy(
    ready: _Run, monkeypatch: pytest.MonkeyPatch, unsafe_name: bool
) -> None:
    def lookup(_name: str) -> None:
        if unsafe_name:
            raise HTTPException(status_code=400, detail="Invalid filename")

    monkeypatch.setattr(upgrades, "_local_image_path", lookup)
    await ready.phase("activate")
    assert ready.row["activate_status"] == "failed", ready.log
    assert "not stored on the server, so its MD5 cannot be compared" in ready.row["error_message"]
    assert _installs(ready) == []


@pytest.mark.asyncio
async def test_accepted_alarm_is_not_held_against_the_upgrade_but_a_new_one_is(ready: _Run) -> None:
    ready.switch.replies["show chassis alarms"] = MAJOR
    # The same alarm again, raised at the boot.
    ready.switch.after_reload = {
        "show version": _version(TARGET),
        "show chassis alarms": MAJOR.replace("2026-01-01", "2026-01-02"),
    }
    options = {"allow_degraded_chassis": True, **ONE_READ}
    await ready.phase("activate", **options)
    assert ready.row["verify_status"] == "completed", ready.log


@pytest.mark.asyncio
async def test_new_major_alarm_after_the_reload_fails(ready: _Run) -> None:
    ready.switch.after_reload = {"show version": _version(TARGET), "show chassis alarms": MAJOR}
    await ready.phase("activate", **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert "Major alarm: PEM 1 Not OK" in ready.row["error_message"]
    assert "install commit" not in ready.row["error_message"]


# ── Virtual Chassis ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_virtual_chassis_is_verified_member_by_member(ready: _Run) -> None:
    ready.switch.replies["show virtual-chassis"] = TWO_MEMBERS
    ready.switch.replies["show version all-members"] = REJECTED
    swapped = TWO_MEMBERS.replace("Master*", "Backup*", 1)
    ready.switch.after_reload = {
        "show version": TWO_VERSIONS.format(_version(TARGET), _version(TARGET)),
        "show virtual-chassis": swapped,  # another primary is not a loss
    }
    await ready.phase("activate", **ONE_READ)
    assert ready.row["verify_status"] == "completed", ready.log
    assert _installs(ready) == [INSTALL]
    assert ready.logged("info", "all 2 Virtual Chassis members reload")
    assert ready.logged("info", "Allowing up to 45 minutes")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after", "reason"),
    [
        (
            {"show virtual-chassis": ONE_MEMBER + MEMBER.format(n=1, status="NotPrsnt", role="")},
            "Virtual Chassis member 1 is not present",
        ),
        ({"show virtual-chassis": ONE_MEMBER}, "1 of 2 Virtual Chassis members are present"),
        ({}, "1 of 2 Virtual Chassis members show the release they run"),
        ({"show version all-members": TWO_VERSIONS.format(_version(TARGET), _version(OLD))}, f"A member runs {OLD}"),
        ({"show version": TWO_VERSIONS.format(_version(TARGET), _version(OLD))}, "Version mismatch"),
    ],
)
async def test_virtual_chassis_member_left_behind_fails(ready: _Run, after: dict, reason: str) -> None:
    ready.switch.replies["show virtual-chassis"] = TWO_MEMBERS
    ready.switch.replies["show version all-members"] = REJECTED
    ready.switch.after_reload = {"show version": _version(TARGET), **after}
    await ready.phase("activate", **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert reason in ready.row["error_message"]


# ── An Activate that was cut off ─────────────────────────────────────────────


async def _cut_off(run: _Run, minutes_ago: float, status: str = "running") -> None:
    """Plexus stopped after the install was sent, ``minutes_ago``."""
    await upgrades.capture_for_upgrade(5, "before", run.switch.login(), "juniper_junos", {})
    run.row.update(activate_status=status, started_at=_started(minutes_ago))
    run.switch.commands.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["activate", "verify"])
@pytest.mark.parametrize("status", ["running", "pending"])  # a cancelled run is pending when run again
@pytest.mark.parametrize("second", ["up", "down"])
async def test_cut_off_on_the_target_is_compared_not_just_marked_done(
    ready: _Run, phase: str, status: str, second: str
) -> None:
    await _cut_off(ready, 5, status)
    ready.switch.replies.update({"show version": _version(TARGET), "show interfaces terse": _ports(second)})
    await ready.phase(phase, **ONE_READ)
    assert _installs(ready) == []
    assert ready.row["verify_status"] == ("completed" if second == "up" else "failed"), ready.log
    assert ready.row["state_verdict"] == ("passed" if second == "up" else "failed")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["activate", "verify"])
async def test_cut_off_with_no_state_stored_is_not_verified(ready: _Run, phase: str) -> None:
    ready.row.update(activate_status="running", started_at=_started(5))
    ready.switch.replies["show version"] = _version(TARGET)
    await ready.phase(phase, **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert "was not compared" in ready.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("minutes_ago", "waits"), [(5, True), (60, False)])
async def test_cut_off_on_the_old_release_waits_before_it_installs(
    ready: _Run, monkeypatch: pytest.MonkeyPatch, minutes_ago: float, waits: bool
) -> None:
    await _cut_off(ready, minutes_ago)
    began = ready.row["started_at"]
    slept: list[tuple[float, str, int]] = []
    plain = asyncio.sleep

    async def sleep(seconds, *_args):
        if seconds > 600:
            slept.append((seconds, ready.row["started_at"], len(_installs(ready))))
        await plain(0)

    monkeypatch.setattr(upgrades.asyncio, "sleep", sleep)
    await ready.phase("activate")
    assert ready.row["verify_status"] == "completed", ready.log
    assert _installs(ready) == [INSTALL]
    if waits:
        [(seconds, started_at, installs)] = slept
        assert 24 * 60 < seconds <= 40 * 60 and installs == 0
        assert started_at == began  # another restart does not extend the wait
    else:
        assert slept == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, ""])
async def test_cut_off_with_no_start_time_waits_the_whole_time(
    ready: _Run, monkeypatch: pytest.MonkeyPatch, stored: str | None
) -> None:
    await _cut_off(ready, 5)
    ready.row["started_at"] = stored
    slept: list[tuple[float, str, int]] = []
    plain = asyncio.sleep

    async def sleep(seconds, *_args):
        if seconds > 600:
            slept.append((seconds, ready.row["started_at"], len(_installs(ready))))
        await plain(0)

    monkeypatch.setattr(upgrades.asyncio, "sleep", sleep)
    began = datetime.now(UTC)
    await ready.phase("activate")
    [(seconds, started_at, installs)] = slept
    assert 29 * 60 < seconds <= 30 * 60 and installs == 0  # one member: 30 minutes
    assert datetime.fromisoformat(started_at) >= began  # another restart counts from here
    assert _installs(ready) == [INSTALL]


@pytest.mark.asyncio
async def test_install_that_ends_during_the_wait_is_compared_not_sent_again(
    ready: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _cut_off(ready, 5)
    plain = asyncio.sleep

    async def sleep(seconds, *_args):
        if seconds > 600:
            ready.switch.replies["show version"] = _version(TARGET)
        await plain(0)

    monkeypatch.setattr(upgrades.asyncio, "sleep", sleep)
    await ready.phase("activate")
    assert ready.row["verify_status"] == "completed", ready.log
    assert _installs(ready) == []


@pytest.mark.asyncio
async def test_transfer_does_not_verify_a_cancelled_activate(ready: _Run) -> None:
    await _cut_off(ready, 5, "pending")
    ready.switch.replies["show version"] = _version(TARGET)
    await ready.phase("transfer")
    assert (ready.row["transfer_status"], ready.row["verify_status"]) == ("completed", "pending")
    assert ready.logged("warn", "was not verified")


@pytest.mark.asyncio
async def test_verify_during_a_cut_off_install_keeps_the_wait(ready: _Run) -> None:
    await _cut_off(ready, 5)
    await ready.phase("verify")
    assert (ready.row["activate_status"], ready.row["verify_status"]) == ("running", "failed")
    assert "may still be installing" in ready.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["activate", "verify"])
async def test_device_upgraded_by_hand_is_done(ready: _Run, phase: str) -> None:
    """No Activate was ever run here, so there is nothing to compare."""
    ready.switch.replies["show version"] = _version(TARGET)
    await ready.phase(phase)
    assert ready.row["verify_status"] == "completed", ready.log
    assert _installs(ready) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prestage", "transfer", "check"])
async def test_nothing_is_changed_while_a_cut_off_install_may_run(ready: _Run, phase: str) -> None:
    await _cut_off(ready, 5)
    began = ready.row["started_at"]
    await ready.phase(phase, copy_to_alternate=True)
    assert "may still be installing" in ready.row["error_message"]
    key = "prestage_status" if phase == "prestage" else "transfer_status"
    assert ready.row[key] == ("completed" if phase == "check" else "failed")  # a check keeps what it was
    assert ready.row["activate_status"] == "running"
    assert ready.row["started_at"] == began  # the wait still counts from the install
    assert ready.switch.copies == []
    assert not any(command.startswith("request ") for command in ready.switch.commands)


@pytest.mark.asyncio
async def test_steps_run_again_once_a_cut_off_install_had_its_time(ready: _Run) -> None:
    await _cut_off(ready, 60, "pending")
    began = ready.row["started_at"]
    for phase in ("prestage", "transfer", "check"):
        await ready.phase(phase)
        assert ready.row["error_message"] == "", ready.log
    assert (ready.row["prestage_status"], ready.row["transfer_status"]) == ("completed", "completed")
    assert ready.row["started_at"] == began  # none of them starts the wait over


@pytest.mark.asyncio
async def test_prestage_after_the_upgrade_keeps_the_old_release_on_the_alternate_partition(ready: _Run) -> None:
    ready.switch.replies["show version"] = _version(TARGET)
    await ready.phase("prestage", copy_to_alternate=True)
    assert ready.row["prestage_status"] == "completed", ready.log
    assert SNAPSHOT not in ready.switch.commands
    assert ready.logged("warn", "already runs the target release")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["activate", "transfer", "check"])
async def test_a_later_verify_that_failed_is_not_passed_over(ready: _Run, phase: str) -> None:
    """The state was good after the reload, then Verify found a new alarm."""
    await ready.phase("activate", **ONE_READ)
    ready.switch.replies["show chassis alarms"] = MAJOR
    await ready.phase("verify", **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    await ready.phase(phase, **ONE_READ)
    assert ready.row["verify_status"] == "failed"
    assert len(_installs(ready)) == 1


# ── Check status ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_check_status_reads_the_package_and_changes_nothing(ready: _Run) -> None:
    await ready.phase("check")
    assert ready.row["transfer_status"] == "completed", ready.log
    assert ready.logged("success", f"Image transferred for {TARGET} - ready to activate")
    assert CHECKSUM in ready.switch.commands
    assert ready.switch.copies == []
    assert not any(command.startswith("request ") for command in ready.switch.commands)
    _never_installs(ready)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("held", "earlier", "replies", "status", "text"),
    [
        (None, "completed", {}, "pending", "is not in /var/tmp/ - run Transfer"),
        (IMAGE[:1000], "completed", {}, "failed", "does not match the server copy"),
        (IMAGE, "failed", {}, "pending", "will not be copied again"),
        (IMAGE, "running", {}, "pending", "will not be copied again"),  # Transfer cut off by a restart
        # Nothing for the device to check on this move, so nothing is left for Transfer.
        (IMAGE, "failed", {"show version": _version("20.4R3.8")}, "completed", "ready to activate"),
        (IMAGE, "completed", {"show configuration | display set": CONFIG + GRES}, "failed", "GRES"),
        (IMAGE, "completed", {"show version": _version("24.2R1.17")}, "failed", "does not downgrade"),
        (IMAGE, "completed", {"show version": OSError("Socket is closed")}, "completed", "could not complete"),
    ],
)
async def test_check_status_outcomes(ready: _Run, held, earlier: str, replies: dict, status: str, text: str) -> None:
    ready.switch.files = {PATH: held} if held else {}
    ready.switch.replies.update(replies)
    ready.row["transfer_status"] = earlier
    await ready.phase("check")
    assert ready.row["transfer_status"] == status, ready.log
    assert any(text in message for _, message in ready.log), ready.log
    _never_installs(ready)


@pytest.mark.asyncio
async def test_check_status_without_the_server_copy(ready: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: None)
    await ready.phase("check")
    assert ready.row["transfer_status"] == "completed"  # kept: the check could not tell
    assert "not stored on the server" in ready.row["error_message"]
    await ready.phase("check", skip_md5=True)
    assert (ready.row["transfer_status"], ready.row["error_message"]) == ("completed", "")


@pytest.mark.asyncio
async def test_check_status_warns_of_an_alarm(ready: _Run) -> None:
    ready.switch.replies["show chassis alarms"] = MAJOR
    await ready.phase("check")
    assert ready.row["transfer_status"] == "completed"
    assert ready.logged("warn", "Major alarm")


@pytest.mark.asyncio
@pytest.mark.parametrize("activate", ["running", "failed", "cancelled"])
async def test_check_status_does_not_verify_an_activate(ready: _Run, activate: str) -> None:
    await _cut_off(ready, 5, activate)
    ready.switch.replies["show version"] = _version(TARGET)
    await ready.phase("check")
    assert (ready.row["activate_status"], ready.row["verify_status"]) == (activate, "pending")
    assert "run Verify" in ready.row["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("second", [TARGET, OLD])
async def test_check_status_on_the_target_reads_every_member(ready: _Run, second: str) -> None:
    ready.switch.replies.update(
        {
            "show version": _version(TARGET),
            "show virtual-chassis": TWO_MEMBERS,
            "show version all-members": TWO_VERSIONS.format(_version(TARGET), _version(second)),
        }
    )
    await ready.phase("check")
    if second == TARGET:
        assert ready.row["verify_status"] == "completed", ready.log
    else:
        assert (ready.row["transfer_status"], ready.row["verify_status"]) == ("failed", "pending")
        assert f"A member runs {OLD}" in ready.row["error_message"]


# ── A whole campaign ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_campaign_from_prestage_to_verify(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Four devices through the phase runner, with the campaign, the state
    captures and the config backups in the database. Only the SSH and SCP
    calls and the waits are replaced. One switch loses a port in the reload."""
    srx_package = "junos-srxsme-23.4R2.13.tgz"
    images = {"EX4300": PACKAGE, "SRX": srx_package}
    for name in images.values():
        (tmp_path / name).write_bytes(IMAGE)
        await db.create_upgrade_image(name, name, len(IMAGE), MD5, "", "", "iosxe", "", "lab")

    switches = {f"192.0.2.{n}": _Device() for n in (11, 12, 13, 14)}
    alone, stack, firewall, lossy = switches.values()
    stack.replies["show virtual-chassis"] = TWO_MEMBERS
    stack.replies["show system storage all-members"] = f"fpc0:\n{_storage()}fpc1:\n{_storage()}"
    stack.replies["show version all-members"] = REJECTED
    stack.after_reload = {"show version": TWO_VERSIONS.format(_version(TARGET), _version(TARGET))}
    firewall.replies.update(
        {
            "show version": _version(model="srx345"),
            "show virtual-chassis": REJECTED,
            "show chassis cluster status": "error: Chassis cluster is not enabled.\n",
            f"request system software validate /var/tmp/{srx_package}": "Validation succeeded\n",
        }
    )
    firewall.after_reload = {"show version": _version(TARGET, "srx345")}
    lossy.after_reload = {"show version": _version(TARGET), "show interfaces terse": _ports("down")}
    for switch in switches.values():
        for command in state_captures._read_plan("juniper_junos")[0]:
            switch.replies.setdefault(command, REJECTED)

    async def went_down(ip, **_kwargs):
        return switches[ip].down

    monkeypatch.setattr(upgrades, "ConnectHandler", lambda **login: switches[login["host"]].login())
    monkeypatch.setattr(upgrades, "file_transfer", lambda session, **call: session.device.copy(session, **call))
    monkeypatch.setattr(upgrades, "_wait_for_down", went_down)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(tmp_path / name))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(upgrades.asyncio, "sleep", _no_wait(asyncio.sleep))

    group = await db.create_group("Junos lab")
    campaign = await db.create_upgrade_campaign("Junos", "", images, {}, "lab")
    for number, ip in enumerate(switches):
        host = await db.add_host(group, f"lab-{number}", ip, "juniper_junos", address_confirmed=True)
        await db.add_upgrade_device(campaign, host, ip, f"lab-{number}")

    async def run_phase(phase: str) -> list[dict]:
        options = {"dest_path": "flash:", "retries": 1, "hold_before_commit": True, **ONE_READ}
        devices = await db.get_upgrade_devices(campaign)
        login = {"username": "lab", "password": "lab"}
        await upgrades._run_phase(campaign, phase, devices, login, list(images.items()), options)
        return sorted(await db.get_upgrade_devices(campaign), key=lambda dev: dev["ip_address"])

    for phase, key in (("prestage", "prestage_status"), ("transfer", "transfer_status")):
        rows = await run_phase(phase)
        assert [row[key] for row in rows] == ["completed"] * 4, [row["error_message"] for row in rows]
    rows = await run_phase("verify_prestage")
    assert [row["transfer_status"] for row in rows] == ["completed"] * 4, [row["error_message"] for row in rows]
    assert [row["target_image"] for row in rows] == [PACKAGE, PACKAGE, srx_package, PACKAGE]

    rows = await run_phase("activate")
    assert [row["verify_status"] for row in rows] == ["completed"] * 3 + ["failed"], [r["error_message"] for r in rows]
    assert [row["state_verdict"] for row in rows] == ["passed"] * 3 + ["failed"]
    assert "request system software rollback" in rows[3]["error_message"]
    assert not any(row["phase"] in upgrades._HELD_PHASES for row in rows)  # nothing to hold
    assert (await db.get_upgrade_campaign(campaign))["status"] == "activate_partial"
    for row in rows:
        before, after = await db.get_upgrade_state_captures(row["id"])
        assert before and after

    # A check does not pass the switch that differs; Verify does once its port is back.
    assert (await run_phase("verify_prestage"))[3]["verify_status"] == "failed"
    lossy.replies["show interfaces terse"] = _ports()
    rows = await run_phase("verify")
    assert [row["verify_status"] for row in rows] == ["completed"] * 4, [row["error_message"] for row in rows]
    assert [row["current_version"] for row in rows] == [TARGET] * 4
    rows = await run_phase("cpld")
    assert [row["cpld_status"] for row in rows] == ["skipped"] * 4

    for switch in switches.values():
        assert len([command for command in switch.commands if "software add" in command]) == 1
        for command in switch.commands:
            assert command.startswith(("show ", "file checksum md5 ", "request system s")), command
            assert "rollback" not in command and "flash:" not in command and "show install" not in command
