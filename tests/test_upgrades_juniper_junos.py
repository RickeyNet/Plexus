"""Prestage and Transfer of an upgrade campaign on Juniper Junos devices.

``_Device`` stands in for the switch at the SSH and SCP calls, so everything
above them runs as it does in a campaign. Its output is invented; the shapes
the vendor pages do not show are marked unconfirmed in the design
(docs/superpowers/specs/2026-12-21-upgrade-juniper-junos-design.md).
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import routes.database as db
from netcontrol.routes import upgrades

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
            VALIDATE: "Checking compatibility with configuration\nValidation succeeded\n",
        }
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.copies: list[dict] = []
        self.logins = 0
        self.arrives: bytes = IMAGE  # what the copy leaves on the switch
        self.copy_error: Exception | None = None

    def login(self, **_params) -> _Session:
        self.logins += 1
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

    def enable(self) -> None:
        return None

    def is_alive(self) -> bool:
        return self.alive

    def disconnect(self) -> None:
        self.alive = False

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

    async def phase(self, phase: str, image_map=(("EX4300", PACKAGE),), **options) -> None:
        step = {"prestage": upgrades._device_prestage, "transfer": upgrades._device_transfer}[phase]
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

    async def quiet(*_args, **_kwargs):
        return None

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
