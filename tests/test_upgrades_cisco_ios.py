"""Every step of an upgrade campaign on classic Cisco IOS devices.

A fake session answers the show commands and holds the files on flash; the SCP
copy writes to it. All device output is invented.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from typing import Any

import pytest
import routes.database as db
from netcontrol.device_state import _area
from netcontrol.drivers.base import DriverCapabilityError, get_driver, registered_device_types
from netcontrol.drivers.cisco_ios import parse_ios_image_name
from netcontrol.routes import upgrades
from routes.crypto import encrypt

import test_upgrade_driver_cisco_ios as ios
from mcp_helpers import admin_client

IMAGE = b"new classic image" * 1000
OLD_NAME = "c2960x-universalk9-mz.152-7.E2.bin"
OLD_PATH = f"flash:/{OLD_NAME}"
PLENTY = 10**9


class IosConn:
    """A classic IOS session. ``files`` is the flash, kept across sessions."""

    def __init__(self, files: dict[str, bytes], version: str = "", boot: str = "", stack: str = "", **replies):
        self.files = files
        self.version = version or ios.switch_version(image=OLD_PATH)
        self.boot = boot or ios.switch_boot(OLD_PATH)
        self.stack = stack or ios.show_switch("Ready")
        self.free = replies.get("free", f"122185728 bytes total ({PLENTY} bytes free)")
        self.member_free = replies.get("member_free", {})
        self.cpu = replies.get("cpu", 5)
        self.commands: list[str] = []
        self.alive = True

    def send_command(self, command: str, **_kwargs) -> str:
        if not self.alive:
            raise OSError("Socket is closed")
        self.commands.append(command)
        if command.startswith("dir ") and command.endswith("| include bytes"):
            return self.member_free.get(command.split()[1], self.free)
        if command.startswith("dir "):
            name = command.split(":", 1)[1].lstrip("/")
            if name not in self.files:
                return f"%Error opening flash:/{name} (File not found)"
            size = len(self.files[name])
            return f"Directory of flash:/{name}\n\n  5  -rwx  {size}  Mar 1 2026 00:00:00 +00:00  {name}\n"
        if command.startswith("verify /md5 "):
            name = command.split(":", 1)[1].lstrip("/")
            digest = hashlib.md5(self.files[name], usedforsecurity=False).hexdigest()
            return f"......Done!\nverify /md5 (flash:{name}) = {digest}\n"
        return {
            "show version": self.version,
            "show version | include IOS": "\n".join(line for line in self.version.splitlines() if "IOS" in line),
            "show boot": self.boot,
            "show bootvar": self.boot,
            "show switch": self.stack,
            "show processes cpu | include CPU": (
                f"CPU utilization for five seconds: 5%/0%; one minute: 5%; five minutes: {self.cpu}%"
            ),
            "show running-config": ios.MODERN_CONFIG,
            "show running-config all": ios.MODERN_CONFIG,
            "write memory": "Building configuration...\n[OK]",
        }.get(command, "% Invalid input detected at '^' marker.")

    def disconnect(self) -> None:
        self.alive = False


class Rig:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {OLD_NAME: b"old image"}
        self.sessions: list[IosConn] = []
        self.opened: list[IosConn] = []
        self.updates: dict = {}
        self.log: list[tuple[str, str]] = []
        self.progress: list[dict] = []
        self.file_transfer: Any = None  # the fake SCP copy
        self.copies = 0
        self.on_target: list[str] = []
        self.scp = lambda conn, data: data  # what of the image reaches flash
        # Activate and later steps (``lab``)
        self.tmp = ""
        self.box: Box
        self.row: dict = {}
        self.states: dict = {}
        self.before: dict = {}
        self.taken: list[str] = []
        self.others: list[dict] = []
        self.comes_back = True

    def conn(self, **kwargs) -> IosConn:
        conn = IosConn(self.files, **kwargs)
        self.sessions.append(conn)
        return conn

    def said(self, level: str, text: str) -> bool:
        return any(lvl == level and text in message for lvl, message in self.log)

    def commands(self) -> list[str]:
        return [command for conn in self.opened for command in conn.commands]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Rig:
    rig = Rig()
    rig.tmp = str(tmp_path)

    async def update(_dev_id, **fields):
        rig.updates.update(fields)

    async def emit(_campaign_id, _device_id, level, message, host=""):
        rig.log.append((level, message))

    async def noop(*_args, **_kwargs):
        return None

    async def broadcast(_campaign_id, event):
        rig.progress.append(event)

    async def device_type(_dev):
        return "cisco_ios"

    async def connect(*_args, **_kwargs):
        conn = rig.sessions.pop(0)
        rig.opened.append(conn)
        return conn

    async def on_target(_campaign_id, _dev_id, version):
        rig.on_target.append(version)

    def file_transfer(conn, *, source_file, dest_file, file_system, overwrite_file, progress4, **_kwargs):
        assert (file_system, overwrite_file) == ("flash:", True)
        rig.copies += 1
        with open(source_file, "rb") as handle:
            data = handle.read()
        progress4(dest_file.encode(), len(data), len(data))
        conn.files[dest_file] = data[: len(data) // 2]  # replaced when the copy ends
        conn.files[dest_file] = rig.scp(conn, data)

    def local_image(name):
        path = tmp_path / name
        path.write_bytes(IMAGE)
        return str(path)

    async def nothing(_dev_id):
        return None

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(db, "get_upgrade_device", nothing)
    monkeypatch.setattr(db, "get_upgrade_before_state", nothing)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_mark_device_on_target_version", on_target)
    monkeypatch.setattr(upgrades, "_local_image_path", local_image)
    monkeypatch.setattr(upgrades, "file_transfer", file_transfer)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    rig.file_transfer = file_transfer
    return rig


def _dev(image: str = ios.NEW_BIN) -> dict:
    return {"id": 5, "ip_address": "192.0.2.20", "hostname": "lab-sw-01", "target_image": image}


async def transfer(rig: Rig, image: str = ios.NEW_BIN, **options) -> str:
    await upgrades._device_transfer(1, _dev(image), {}, [], options)
    for _ in range(5):  # progress events are handed over from the copy's thread
        await asyncio.sleep(0)
    return rig.updates["transfer_status"]


async def prestage(rig: Rig, image: str = ios.NEW_BIN, pattern: str = "2960X", **options) -> str:
    await upgrades._device_prestage(1, _dev(""), {}, [(pattern, image)], options)
    return rig.updates["prestage_status"]


def assert_read_only(rig: Rig) -> None:
    """Nothing sent installs, deletes, reloads or changes what is booted."""
    allowed = ("show ", "dir ", "verify /md5 ", "write memory")
    assert all(command.startswith(allowed) for command in rig.commands()), rig.commands()


# ── Prestage ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prestage_checks_backs_up_and_removes_nothing(rig: Rig, tmp_path) -> None:
    rig.conn()
    assert await prestage(rig) == "completed"
    assert rig.updates["health_status"] == "passed"
    assert rig.updates["model"] == "WS-C2960X-24TS-L"
    assert rig.updates["current_version"] == "15.2(7)E2"
    assert rig.updates["target_image"] == ios.NEW_BIN
    [backup] = (tmp_path / "backups").iterdir()
    assert "tacacs server LAB" in backup.read_text()
    commands = rig.commands()
    assert commands.index("show running-config") < commands.index("write memory")
    assert "show platform resources" not in commands
    assert_read_only(rig)
    assert rig.said("info", f"Running image: {OLD_PATH}")


@pytest.mark.asyncio
async def test_prestage_of_a_router_reads_its_own_boot_command(rig: Rig) -> None:
    rig.conn(version=ios.router_version(), boot=ios.router_boot(f"flash0:{ios.RTR_OLD}"))
    assert await prestage(rig, ios.RTR_NEW, "2911") == "completed"
    assert "show bootvar" in rig.commands()
    assert "show boot" not in rig.commands() and "show switch" not in rig.commands()
    assert rig.said("info", "configuration register 0x2102")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"cpu": 95}, "CPU 95%"),
        # A state no IOS XE parser knows must not read as an absent member.
        (
            {
                "version": ios.switch_version(image=OLD_PATH, members=2),
                "boot": ios.switch_boot(OLD_PATH, OLD_PATH),
                "stack": ios.show_switch("Ready", "Odd State"),
            },
            "Stack is not healthy: 2 Odd State",
        ),
        (
            {"version": ios.switch_version(image=OLD_PATH, members=2), "stack": "% Invalid input detected"},
            "show switch does not list every member",
        ),
    ],
)
async def test_prestage_fails_an_unhealthy_device(rig: Rig, kwargs: dict, reason: str) -> None:
    rig.conn(**kwargs)
    assert await prestage(rig) == "failed"
    assert rig.updates["health_status"] == "failed"
    assert rig.said("error", reason)
    assert "write memory" not in rig.commands()


@pytest.mark.asyncio
async def test_prestage_only_warns_when_a_lone_switch_lists_no_member(rig: Rig) -> None:
    rig.conn(stack="% Invalid input detected")
    assert await prestage(rig) == "completed"
    assert rig.said("success", "show switch does not list every member")


@pytest.mark.asyncio
async def test_prestage_refuses_manual_boot(rig: Rig) -> None:
    rig.conn(boot=ios.switch_boot(OLD_PATH, manual="yes"))
    assert await prestage(rig) == "failed"
    assert "manual boot" in rig.updates["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lost_at", "reason", "backups"),
    [
        ("show switch", "", 0),
        ("show running-config", "Config backup failed", 0),
        # The backup is whole; the next command finds the session gone.
        ("show running-config all", "Configuration not saved", 1),
        ("write memory", "Configuration not saved", 1),
    ],
)
async def test_prestage_dropped_session_fails(rig: Rig, tmp_path, lost_at: str, reason: str, backups: int) -> None:
    conn = rig.conn()
    send = conn.send_command

    def drop(command: str, **kwargs) -> str:
        if command == lost_at:
            conn.alive = False
        return send(command, **kwargs)

    conn.send_command = drop  # type: ignore[method-assign]
    assert await prestage(rig) == "failed"
    assert rig.updates["phase"] == "failed"
    assert reason in rig.updates["error_message"] and "Socket is closed" in rig.updates["error_message"]
    assert rig.said("error", reason) and not rig.said("success", "Prestage complete")
    assert len(list(tmp_path.glob("backups/*"))) == backups


@pytest.mark.asyncio
async def test_prestage_without_a_configuration_to_keep_fails(rig: Rig, monkeypatch, tmp_path) -> None:
    rig.conn()
    monkeypatch.setattr(ios, "MODERN_CONFIG", "\n")
    assert await prestage(rig) == "failed"
    assert "the device returned no configuration" in rig.updates["error_message"]
    assert "write memory" not in rig.commands()
    assert not list(tmp_path.glob("backups/*"))


@pytest.mark.asyncio
async def test_prestage_with_the_backup_skipped_still_saves(rig: Rig, tmp_path) -> None:
    rig.conn()
    assert await prestage(rig, skip_backup=True) == "completed"
    assert "show running-config" not in rig.commands() and "write memory" in rig.commands()
    assert not list(tmp_path.glob("backups/*"))


# ── Transfer ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_transfer_copies_and_verifies(rig: Rig) -> None:
    rig.conn()
    assert await transfer(rig) == "completed"
    assert rig.copies == 1
    assert rig.files == {OLD_NAME: b"old image", ios.NEW_BIN: IMAGE}
    [event] = rig.progress
    assert (event["type"], event["percent"], event["device_id"]) == ("transfer_progress", 100.0, 5)
    assert rig.said("success", "MD5 verified")
    assert rig.updates["current_version"] == "15.2(7)E2"
    assert_read_only(rig)


@pytest.mark.asyncio
async def test_transfer_again_does_not_copy_a_matching_file(rig: Rig) -> None:
    rig.files[ios.NEW_BIN] = IMAGE
    rig.conn(free="122185728 bytes total (0 bytes free)")
    assert await transfer(rig) == "completed"
    assert rig.copies == 0
    assert sum(command.startswith("verify /md5") for command in rig.commands()) == 1


@pytest.mark.asyncio
async def test_transfer_replaces_the_partial_file_of_an_interrupted_run(rig: Rig) -> None:
    rig.files[ios.NEW_BIN] = IMAGE[:100]
    rig.conn()
    assert await transfer(rig) == "completed"
    assert rig.copies == 1
    assert rig.files[ios.NEW_BIN] == IMAGE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("free", "reason"),
    [
        ("122185728 bytes total (18000 bytes free)", "18000 bytes free, 18700 needed"),
        ("% Error", "could not be read (18700 bytes needed)"),
    ],
)
async def test_transfer_full_or_unreadable_flash_refuses(rig: Rig, free: str, reason: str) -> None:
    rig.conn(free=free)
    assert await transfer(rig) == "failed"
    assert reason in rig.updates["error_message"]
    assert rig.copies == 0
    assert_read_only(rig)


@pytest.mark.asyncio
async def test_transfer_damaged_copy_does_not_count_as_room(rig: Rig) -> None:
    rig.files[ios.NEW_BIN] = IMAGE[:100]
    rig.conn(free="122185728 bytes total (18000 bytes free)")
    assert await transfer(rig) == "failed"
    assert "18700 needed" in rig.updates["error_message"]
    assert "is not the server's copy" in rig.updates["error_message"]
    assert rig.copies == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("second", "status"), [(20400, "completed"), (20399, "failed")])
async def test_transfer_archive_needs_room_on_every_stack_member(rig: Rig, second: int, status: str) -> None:
    rig.conn(
        version=ios.switch_version(image=OLD_PATH, members=2),
        boot=ios.switch_boot(OLD_PATH, OLD_PATH),
        stack=ios.show_switch("Ready", "Ready"),
        free="122185728 bytes total (37400 bytes free)",  # 2.2 times the archive
        member_free={"flash2:": f"122185728 bytes total ({second} bytes free)"},
    )
    assert await transfer(rig, ios.NEW_TAR) == status
    assert rig.copies == (1 if status == "completed" else 0)
    if status == "failed":
        assert "Not enough space on flash2:" in rig.updates["error_message"]


@pytest.mark.asyncio
async def test_transfer_refuses_a_stack_with_a_missing_member(rig: Rig) -> None:
    rig.conn(version=ios.switch_version(image=OLD_PATH, members=2))
    assert await transfer(rig, ios.NEW_TAR) == "failed"
    assert "Stack is not healthy" in rig.updates["error_message"]
    assert rig.copies == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", [None, IMAGE[:100], IMAGE], ids=["no file", "interrupted copy", "copied before"])
@pytest.mark.parametrize(
    ("image", "reason"),
    [(ios.NEW_BIN, "Use the .tar image for a stack"), (ios.RTR_TAR, "Routers take a .bin image")],
)
async def test_transfer_refuses_the_file_type_activate_would(rig: Rig, image: str, reason: str, kept) -> None:
    if kept is not None:
        rig.files[image] = kept
    before = dict(rig.files)
    if image == ios.RTR_TAR:
        rig.conn(version=ios.router_version(), boot=ios.router_boot(f"flash0:{ios.RTR_OLD}"))
    else:
        rig.conn(
            version=ios.switch_version(image=OLD_PATH, members=2),
            boot=ios.switch_boot(OLD_PATH, OLD_PATH),
            stack=ios.show_switch("Ready", "Ready"),
        )
    assert await transfer(rig, image) == "failed"
    assert rig.updates["error_message"] == reason
    assert (rig.copies, rig.files) == (0, before)
    assert_read_only(rig)
    assert "write memory" not in rig.commands()


@pytest.mark.asyncio
async def test_transfer_names_the_file_type_and_the_missing_member_at_once(rig: Rig) -> None:
    rig.conn(version=ios.switch_version(image=OLD_PATH, members=2))
    assert await transfer(rig) == "failed"
    assert rig.updates["error_message"].startswith("Use the .tar image for a stack; Stack is not healthy")
    assert rig.copies == 0


@pytest.mark.asyncio
async def test_transfer_file_type_is_no_matter_on_the_target_release(rig: Rig) -> None:
    rig.conn(
        version=ios.switch_version("15.2(7)E8", image=OLD_PATH, members=2),
        boot=ios.switch_boot(OLD_PATH, OLD_PATH),
        stack=ios.show_switch("Ready", "Ready"),
    )
    await upgrades._device_transfer(1, _dev(ios.NEW_BIN), {}, [], {})
    assert rig.on_target == ["15.2(7)E8"]
    assert (rig.updates["error_message"], rig.copies) == ("", 0)


@pytest.mark.asyncio
async def test_transfer_hash_mismatch_fails(rig: Rig) -> None:
    rig.scp = lambda _conn, data: b"X" + data[1:]  # same size, one byte off
    rig.conn()
    assert await transfer(rig) == "failed"
    assert rig.updates["error_message"] == "MD5 mismatch after transfer"
    assert "write memory" not in rig.commands()


@pytest.mark.asyncio
async def test_transfer_without_a_hash_in_the_reply_fails(rig: Rig) -> None:
    conn = rig.conn()
    send = conn.send_command
    conn.send_command = lambda command, **kw: (  # type: ignore[method-assign]
        "%Error verifying" if command.startswith("verify") else send(command, **kw)
    )
    assert await transfer(rig) == "failed"
    assert "MD5 mismatch" in rig.updates["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kept", "status"), [(len(IMAGE), "completed"), (100, "failed")])
async def test_transfer_with_md5_skipped_compares_the_size(rig: Rig, kept: int, status: str) -> None:
    rig.scp = lambda _conn, data: data[:kept]
    rig.conn()
    assert await transfer(rig, skip_md5=True) == status
    assert rig.said("warn", "MD5 check skipped")
    assert not any(command.startswith("verify") for command in rig.commands())
    if status == "failed":
        assert rig.updates["error_message"] == "Size mismatch after transfer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kept", "status", "error"),
    [
        (len(IMAGE), "completed", ""),
        (100, "failed", "MD5 mismatch after transfer"),
        (0, "failed", "SCP transfer failed: Socket is closed"),
    ],
)
async def test_transfer_dropped_session_judges_the_file_left_behind(
    rig: Rig, kept: int, status: str, error: str
) -> None:
    def drop(conn, data):
        conn.alive = False
        rig.files[ios.NEW_BIN] = data[:kept]
        raise OSError("Socket is closed")

    rig.scp = drop
    first, second = rig.conn(), rig.conn()
    assert await transfer(rig) == status
    assert rig.opened == [first, second]
    assert second.alive is False, "the second session is closed"
    if error:
        assert rig.updates["error_message"] == error


@pytest.mark.asyncio
async def test_transfer_session_lost_while_hashing_copies_nothing(rig: Rig) -> None:
    """A lost session is not a mismatch: the good file is not copied over."""
    rig.files[ios.NEW_BIN] = IMAGE
    conn = rig.conn()
    send = conn.send_command

    def drop(command: str, **kwargs) -> str:
        if command.startswith("verify"):
            conn.alive = False
        return send(command, **kwargs)

    conn.send_command = drop  # type: ignore[method-assign]
    assert await transfer(rig) == "failed"
    assert "Socket is closed" in rig.updates["error_message"]
    assert rig.copies == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [f"flash:/{ios.NEW_BIN}", f"flash1:{ios.NEW_BIN}", ""])
async def test_transfer_never_overwrites_the_running_image(rig: Rig, image: str) -> None:
    """The file name says another release than the one that runs from it."""
    rig.files[ios.NEW_BIN] = b"the running image"
    rig.conn(version=ios.switch_version(image=image))
    assert await transfer(rig) == "failed"
    assert "running image" in rig.updates["error_message"]
    assert rig.files[ios.NEW_BIN] == b"the running image"
    assert rig.copies == 0


@pytest.mark.asyncio
async def test_transfer_skips_only_the_same_release(rig: Rig) -> None:
    rig.conn(version=ios.switch_version("15.2(7)E8", image=OLD_PATH))
    await upgrades._device_transfer(1, _dev(), {}, [], {})
    assert rig.on_target == ["15.2(7)E8"]
    assert rig.copies == 0
    # 15.2(7)E is the start of 15.2(7)E8 and another release.
    rig.conn(version=ios.switch_version("15.2(7)E8", image=OLD_PATH))
    assert await transfer(rig, "c2960x-universalk9-mz.152-7E.bin") == "completed"
    assert rig.copies == 1


@pytest.mark.asyncio
async def test_transfer_refuses_an_image_of_another_platform_family(rig: Rig) -> None:
    rig.conn()
    assert await transfer(rig, "cat9k_iosxe.17.15.05.SPA.bin") == "failed"
    assert "release could not be read from the image name" in rig.updates["error_message"]
    assert rig.copies == 0


@pytest.mark.asyncio
async def test_unrecognised_show_version_refuses_both_steps(rig: Rig) -> None:
    rig.conn(version="% Authorization failed")
    rig.conn(version="% Authorization failed")
    assert await prestage(rig) == "failed"
    assert await transfer(rig) == "failed"
    assert "was not recognised as Cisco IOS" in rig.updates["error_message"]
    assert "write memory" not in rig.commands()


@pytest.mark.asyncio
async def test_check_status_after_transfer_keeps_it_done(rig: Rig) -> None:
    """There is no install add to look for on a platform that boots a file."""
    rig.files[ios.NEW_BIN] = IMAGE
    rig.conn()
    await upgrades._device_verify_prestage(1, {**_dev(), "transfer_status": "completed"}, {}, [], {})
    assert rig.updates["transfer_status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kept", "options", "status"),
    [
        (IMAGE[:100], {}, "failed"),
        (IMAGE[:100], {"skip_md5": True}, "failed"),
        (b"x" * len(IMAGE), {"skip_md5": True}, "completed"),
        (None, {}, "pending"),
    ],
)
async def test_check_status_compares_the_file_as_transfer_does(rig: Rig, kept, options: dict, status: str) -> None:
    if kept is not None:
        rig.files[ios.NEW_BIN] = kept
    rig.conn()
    await upgrades._device_verify_prestage(1, {**_dev(), "transfer_status": "completed"}, {}, [], options)
    assert rig.updates["transfer_status"] == status
    assert_read_only(rig)


@pytest.mark.asyncio
async def test_check_status_session_lost_while_hashing_keeps_the_checkmark(rig: Rig) -> None:
    rig.files[ios.NEW_BIN] = IMAGE
    conn = rig.conn()
    send = conn.send_command

    def drop(command: str, **kwargs) -> str:
        if command.startswith("verify "):
            conn.alive = False
        return send(command, **kwargs)

    conn.send_command = drop  # type: ignore[method-assign]
    await upgrades._device_verify_prestage(1, {**_dev(), "transfer_status": "completed"}, {}, [], {})
    assert rig.updates["transfer_status"] == "completed"
    assert "Socket is closed" in rig.updates["error_message"]


def test_only_classic_ios_takes_the_image_file_path() -> None:
    def capable(device_type: str) -> bool:
        try:
            get_driver(device_type).read_upgrade_state(lambda _command: "")
        except DriverCapabilityError:
            return False
        return True

    assert [name for name in registered_device_types() if capable(name)] == ["cisco_ios"]


# ── Activate, Verify, Commit and Rollback ───────────────────────────────────

NEW_PATH = f"flash:{ios.NEW_BIN}"
STATE_OK = {"interfaces": _area("ok", items={"Gi1/0/1": "up", "Gi1/0/2": "up"})}
STATE_LOSS = {"interfaces": _area("ok", items={"Gi1/0/1": "up", "Gi1/0/2": "down"})}
FAST = {"verify_wait": 5, "check_interval": 0, "state_settle_wait": 0, "chassis_health_wait": 0}
CONFIRM = "Proceed with reload? [confirm]"


class Box:
    """A device that keeps its boot variable and what it runs across sessions."""

    def __init__(self, rig: Rig, *, members: int = 1, router: bool = False) -> None:
        self.rig, self.members, self.router = rig, members, router
        self.files = rig.files  # a campaign (``Live.create``) gives each device its own
        self.old = f"flash0:{ios.RTR_OLD}" if router else OLD_PATH
        self.old_release = "15.7(3)M5" if router else "15.2(7)E2"
        self.image, self.release = self.old, self.old_release
        self.boot = [[self.old] for _ in range(members)]
        self.saved = True
        self.states = ["Ready"] * members
        self.states_after: list[str] | None = None
        self.boots_as: tuple[str, str] | None = None  # (release, image) the restart ends on
        self.missing: set[str] = set()  # paths `dir` does not find
        self.replies: dict[str, str] = {}
        self.drop_on = ""  # the session closes on this command
        self.reload_prompt = CONFIRM
        self.archive_works = True
        self.reloads = 0
        self.interfaces = {"Gi1/0/1": "up", "Gi1/0/2": "up"}
        rig.files[ios.NEW_BIN] = rig.files[ios.NEW_TAR] = rig.files[ios.RTR_NEW] = IMAGE

    def session(self) -> BoxConn:
        return BoxConn(self)

    def restart(self) -> None:
        self.reloads += 1
        path = self.boot[0][0]
        image = parse_ios_image_name(path.replace(":", "/").rsplit("/", 1)[-1])
        assert image is not None
        self.release, self.image = self.boots_as or (image.release, path)
        self.states = self.states_after or self.states


class BoxConn(IosConn):
    def __init__(self, box: Box) -> None:
        super().__init__(box.files)
        self.box, self.mode = box, "exec"

    def send_command(self, command: str, **kwargs) -> str:
        box = self.box
        if self.alive and command == box.drop_on:
            box.drop_on = ""
            self.alive = False
        if command in box.replies and self.alive:
            self.commands.append(command)
            return box.replies[command]
        if box.router:
            self.version = ios.router_version(box.release, image=box.image)
            self.boot = ios.router_boot(*box.boot[0])
        else:
            self.version = ios.switch_version(box.release, image=box.image, members=box.members)
            self.boot = ios.switch_boot(*(";".join(files) for files in box.boot))
            self.stack = ios.show_switch(*box.states)
        path = command.split()[1] if command.startswith("dir ") else ""
        if path and "|" not in command:
            assert self.alive
            self.commands.append(command)
            if path in box.missing:
                return f"%Error opening {path} (File not found)"
            name = path.replace(":", "/").rsplit("/", 1)[-1]
            return f"Directory of {path}\n\n  5  -rwx  {len(IMAGE)}  Mar 1 2026 00:00:00 +00:00  {name}\n"
        reply = super().send_command(command, **kwargs)
        if command == "show interfaces description":
            rows = "".join(f"{n:<31}{s:<15}{s}\n" for n, s in box.interfaces.items())
            return f"Interface                      Status         Protocol Description\n{rows}"
        if command == "configure terminal":
            self.mode = "config"
            return "Enter configuration commands, one per line.  End with CNTL/Z."
        if command == "end":
            self.mode = "exec"
            return ""
        if command == "no boot system":
            assert self.mode == "config"
            box.boot = [[] for _ in box.boot]
            box.saved = False
            return ""
        if command.startswith("boot system "):
            assert self.mode == "config" and kwargs["expect_string"]
            value = command.split()[2]
            if box.router:
                box.boot[0].append(value)
            else:
                box.boot = [value.split(";") for _ in box.boot]
            box.saved = False
            return ""
        if command.startswith("archive download-sw "):
            if box.archive_works:
                box.boot = [[ios.NEW_EXTRACTED] for _ in box.boot]
            return "examining image...\nAll software images installed."
        if command == "write memory":
            box.saved = True
        if command == "reload":
            return box.reload_prompt
        return reply

    def write_channel(self, text: str) -> None:
        assert (self.commands[-1], text) == ("reload", "\n")
        assert self.box.saved, "nothing is left to ask about"
        self.commands.append("<confirmed>")
        self.box.restart()
        self.alive = False


@pytest.fixture
def lab(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Rig:
    """``rig`` with the device row kept, snapshots faked and a reload that takes no time."""
    rig.row = {**_dev(), "previous_image": "", "previous_boot": "", "state_verdict": "", "state_reasons": "[]"}
    rig.states = {"before": STATE_OK, "after": STATE_OK}
    update = db.update_upgrade_device
    connect = upgrades._connect_device

    async def store(dev_id, **fields):
        rig.row.update(fields)
        await update(dev_id, **fields)

    async def snapshot(_campaign_id, dev, conn, _device_type, _ip, phase, backup_id=None):
        rig.taken.append(phase)
        conn.commands.append(f"<state {phase}>")
        state = rig.states[phase]
        if state is None:
            return {"status": "failed", "error": "nothing was read", "state": {}}, backup_id
        if phase == "before":
            rig.before[dev["id"]] = state
        return {"status": "success", "error": "", "state": state}, backup_id

    async def reconnect(*args, **kwargs):
        if not rig.sessions and not rig.comes_back:
            raise OSError("timed out")
        if not rig.sessions:
            rig.sessions.append(rig.box.session())
        return await connect(*args, **kwargs)

    async def returns(value):
        return value

    monkeypatch.setattr(db, "update_upgrade_device", store)
    monkeypatch.setattr(db, "get_upgrade_device", lambda _id: returns(dict(rig.row)))
    monkeypatch.setattr(db, "get_upgrade_devices", lambda _id: returns([rig.row, *rig.others]))
    monkeypatch.setattr(db, "get_upgrade_before_state", lambda dev_id: returns(rig.before.get(dev_id)))
    monkeypatch.setattr(upgrades, "_take_state_snapshot", snapshot)
    monkeypatch.setattr(upgrades, "_connect_device", reconnect)
    monkeypatch.setattr(upgrades, "_wait_for_down", lambda *_a, **_k: returns(True))
    monkeypatch.setattr(upgrades, "_share_running_version", lambda *_a: returns(None))
    monkeypatch.setattr(upgrades, "CHASSIS_HEALTH_CHECK_INTERVAL", 0)
    return rig


async def activate(rig: Rig, image: str = ios.NEW_BIN, **options) -> tuple[str, str]:
    """One Activate on ``rig.box``: ``(activate_status, verify_status)``."""
    rig.row["verify_status"] = "pending"
    rig.opened.clear()
    rig.log.clear()
    if not rig.sessions:
        rig.sessions.append(rig.box.session())
    await upgrades._device_activate(1, _dev(image), {}, [], {**FAST, **options})
    assert all(not conn.alive for conn in rig.opened), "every session is closed"
    return rig.row["activate_status"], rig.row["verify_status"]


def changes(rig: Rig) -> list[str]:
    """What was sent that is not a read."""
    return [c for c in rig.commands() if not c.startswith(("show ", "dir ", "verify /md5 "))]


VERIFIED = ("completed", "completed")
FAILED = ("failed", "failed")


@pytest.mark.asyncio
async def test_activate_upgrades_a_switch(lab: Rig) -> None:
    lab.box = Box(lab)
    assert await activate(lab) == VERIFIED
    assert changes(lab) == [
        "<state before>",
        "configure terminal",
        f"boot system {NEW_PATH}",
        "end",
        "write memory",
        "reload",
        "<confirmed>",
        "<state after>",
    ]
    commands = lab.commands()
    # Hashed before the change, and the boot variable read back before the reload.
    assert commands.index(f"verify /md5 {NEW_PATH}") < commands.index("<state before>")
    assert "show boot" in commands[commands.index("write memory") : commands.index("reload")]
    assert (lab.row["previous_image"], lab.row["previous_boot"]) == (OLD_PATH, OLD_PATH)
    assert (lab.row["phase"], lab.row["state_verdict"]) == ("verified", "passed")
    assert lab.row["current_version"] == "15.2(7)E8"
    assert not any("roll back" in message for _, message in lab.log)


@pytest.mark.asyncio
async def test_activate_keeps_the_old_image_as_a_routers_second_choice(lab: Rig) -> None:
    lab.box = Box(lab, router=True)
    assert await activate(lab, ios.RTR_NEW) == VERIFIED
    assert lab.box.boot == [[f"flash:{ios.RTR_NEW}", f"flash0:{ios.RTR_OLD}"]]
    assert "show switch" not in lab.commands()


@pytest.mark.asyncio
async def test_activate_upgrades_a_whole_stack(lab: Rig) -> None:
    lab.box = Box(lab, members=2)
    assert await activate(lab, ios.NEW_TAR) == VERIFIED
    assert f"archive download-sw /leave-old-sw flash:{ios.NEW_TAR}" in changes(lab)
    assert lab.said("info", "all 2 stack members reload")
    # The old image and the new one are looked for on every member.
    old = OLD_PATH.replace("flash:/", "flash2:")
    new = ios.NEW_EXTRACTED.replace("flash:/", "flash2:")
    assert f"dir {old}" in lab.commands() and f"dir {new}" in lab.commands()


@pytest.mark.asyncio
async def test_activate_stack_member_that_does_not_return_fails(lab: Rig) -> None:
    lab.box = Box(lab, members=2)
    lab.box.states_after = ["Ready", "Removed"]
    assert await activate(lab, ios.NEW_TAR) == FAILED
    assert "stack member 2" in lab.row["error_message"]
    assert lab.taken == ["before"]
    assert lab.said("warn", "switch all")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setup", "image", "reason"),
    [
        (lambda box: box.missing.add(OLD_PATH.replace(":/", ":")), ios.NEW_BIN, "the running image is not on flash"),
        (lambda box: box.missing.add(NEW_PATH), ios.NEW_BIN, "not found on flash"),
        (lambda box: box.rig.files.update({ios.NEW_BIN: b"cut"}), ios.NEW_BIN, "does not match the server copy"),
        (lambda box: box.replies.update({"show running-config": "% denied"}), ios.NEW_BIN, "configuration could not"),
        (lambda box: box.replies.update({"show boot": "% denied"}), ios.NEW_BIN, "No way back could be recorded"),
        (lambda box: None, ios.RTR_NEW, "does not match this model"),
        (lambda box: None, "cat9k_iosxe.17.15.05.SPA.bin", "could not be read from the image name"),
        (lambda box: box.rig.states.update(before=None), ios.NEW_BIN, "nothing was read"),
    ],
)
async def test_activate_refuses_before_any_change(lab: Rig, setup, image: str, reason: str) -> None:
    lab.box = Box(lab)
    setup(lab.box)
    assert (await activate(lab, image))[0] == "failed"
    assert reason in lab.row["error_message"]
    assert [c for c in changes(lab) if c != "<state before>"] == []
    assert lab.row["previous_image"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("states", "missing", "image", "reason"),
    [
        (["Ready", "Ready"], "", ios.NEW_BIN, "Use the .tar image for a stack"),
        (["Ready", "Version Mismatch"], "", ios.NEW_TAR, "Stack is not healthy"),
        (["Ready", "Ready"], OLD_PATH.replace("flash:/", "flash2:"), ios.NEW_TAR, "running image is not on flash"),
    ],
)
async def test_activate_refuses_a_stack_that_could_not_go_back(lab: Rig, states, missing, image, reason) -> None:
    lab.box = Box(lab, members=2)
    lab.box.states = states
    lab.box.missing.add(missing)
    assert (await activate(lab, image))[0] == "failed"
    assert reason in lab.row["error_message"]
    assert changes(lab) == []


@pytest.mark.asyncio
async def test_activate_switch_that_does_not_come_back_fails_with_the_way_back(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.comes_back = False
    assert await activate(lab, verify_wait=0) == FAILED
    assert "Switch unreachable after reboot" in lab.row["error_message"]
    assert lab.said("warn", f"boot system {OLD_PATH.replace(':/', ':')}")
    assert lab.taken == ["before"]


@pytest.mark.asyncio
async def test_activate_wrong_version_after_the_reboot_fails(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.box.boots_as = ("15.2(7)E2", OLD_PATH)
    assert await activate(lab) == FAILED
    assert "The switch booted the previous release" in lab.row["error_message"]
    assert f"Boot variable: active {NEW_PATH}" in lab.row["error_message"]
    # 15.2(7)E8 is not 15.2(7)E8a, nor the old one: a third release fails as well.
    lab.box = Box(lab)
    lab.box.boots_as = ("15.2(7)E8a", "flash:other.bin")
    assert await activate(lab) == FAILED
    assert "running 15.2(7)E8a, expected 15.2(7)E8" in lab.row["error_message"]
    assert "after" not in lab.taken


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [STATE_LOSS, None])
async def test_failed_comparison_is_never_finished_by_another_step(lab: Rig, after) -> None:
    lab.box = Box(lab)
    lab.states["after"] = after
    assert await activate(lab) == FAILED
    assert lab.row["state_verdict"] == ("failed" if after else "unread")
    assert lab.said("warn", "Plexus does not roll back by itself")

    # Neither a second Activate, Verify, Transfer nor Check status marks it done.
    assert await activate(lab) == FAILED
    assert changes(lab) == ["<state after>"], "it is not reloaded again"
    await upgrades._device_verify(1, _dev(), {}, [], FAST)
    assert lab.row["verify_status"] == "failed"
    await upgrades._device_transfer(1, _dev(), {}, [], FAST)
    await upgrades._device_verify_prestage(1, _dev(), {}, [], FAST)
    assert lab.row["transfer_status"] == "failed"
    assert "has not passed the comparison" in lab.row["error_message"]
    assert lab.on_target == []

    # The port is back: Verify compares again with the stored state.
    lab.states["after"] = STATE_OK
    await upgrades._device_verify(1, _dev(), {}, [], FAST)
    assert (lab.row["verify_status"], lab.row["state_verdict"]) == ("completed", "passed")
    assert lab.box.reloads == 1


@pytest.mark.asyncio
async def test_device_already_on_the_target_is_verified_without_a_reload(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.box.release = "15.2(7)E8"
    await activate(lab)
    assert lab.on_target == ["15.2(7)E8"]
    assert changes(lab) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("pending", "pending"),
        ("cancelled", "cancelled"),
        ("running", "failed"),  # Plexus stopped during Activate
        ("completed", "failed"),  # was on the target, is not any more
    ],
)
async def test_verify_fails_activate_only_when_it_ran(lab: Rig, before: str, after: str) -> None:
    lab.box = Box(lab)
    lab.row["activate_status"] = before
    await upgrades._device_verify(1, _dev(), {}, [], FAST)
    assert (lab.row["activate_status"], lab.row["verify_status"]) == (after, "failed")
    assert "running 15.2(7)E2, expected 15.2(7)E8" in lab.row["error_message"]
    assert changes(lab) == []


@pytest.mark.asyncio
async def test_verify_of_a_stack_on_the_target_never_activated_fails_only_verify(lab: Rig) -> None:
    lab.box = Box(lab, members=2)
    lab.box.release, lab.box.states = "15.2(7)E8", ["Ready", "Removed"]
    lab.row["activate_status"] = "pending"
    await upgrades._device_verify(1, _dev(ios.NEW_TAR), {}, [], FAST)
    assert (lab.row["activate_status"], lab.row["verify_status"]) == ("pending", "failed")
    assert "Stack is not healthy: 2 Removed" in lab.row["error_message"]
    # Activate on the same stack is a step that ran, and failed.
    assert await activate(lab, ios.NEW_TAR) == FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "cancelled"])
async def test_verify_after_an_activate_that_reloaded_fails_both(lab: Rig, status: str) -> None:
    """The recorded way back tells that Activate ran, whatever its status was reset to."""
    lab.box = Box(lab)
    lab.states["after"] = STATE_LOSS
    assert await activate(lab) == FAILED
    lab.row["activate_status"] = status
    await upgrades._device_verify(1, _dev(), {}, [], FAST)
    assert (lab.row["activate_status"], lab.row["verify_status"]) == FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("lose", ["file", "readback", "config"])
async def test_boot_variable_that_does_not_read_back_is_restored(lab: Rig, lose: str) -> None:
    lab.box = Box(lab, members=2)
    if lose == "file":
        lab.box.missing.add(ios.NEW_EXTRACTED.replace("flash:/", "flash2:"))
    elif lose == "readback":
        lab.box.archive_works = False
    else:
        lab.box.replies[f"archive download-sw /leave-old-sw flash:{ios.NEW_TAR}"] = "%Error: flash2: is full"
    assert (await activate(lab, ios.NEW_TAR))[0] == "failed"
    assert "Nothing was reloaded. The previous boot variable was put back" in lab.row["error_message"]
    assert "reload" not in lab.commands()
    assert [[f.replace(":/", ":") for f in files] for files in lab.box.boot] == [[OLD_PATH.replace(":/", ":")]] * 2
    assert lab.box.saved
    # The device is as before, so the next Activate starts again.
    lab.box.missing.clear()
    lab.box.replies.clear()
    lab.box.archive_works = True
    assert await activate(lab, ios.NEW_TAR) == VERIFIED


@pytest.mark.asyncio
async def test_rejected_boot_command_leaves_configuration_mode(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.box.replies[f"boot system {NEW_PATH}"] = "% Invalid input detected at '^' marker."
    assert (await activate(lab))[0] == "failed"
    assert "% Invalid input" in lab.row["error_message"]
    sent = changes(lab)
    assert sent[sent.index(f"boot system {NEW_PATH}") + 1] == "end"
    assert "reload" not in sent


@pytest.mark.asyncio
async def test_unknown_reload_prompt_is_not_answered(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.box.reload_prompt = "System configuration has been modified. Save? [yes/no]:"
    assert (await activate(lab))[0] == "failed"
    assert "not the reload confirmation" in lab.row["error_message"]
    assert lab.box.reloads == 0


@pytest.mark.asyncio
async def test_activate_goes_on_after_a_restart_before_the_reload(lab: Rig) -> None:
    """Interrupted once the boot variable was set, before it was saved."""
    lab.box = Box(lab)
    lab.box.drop_on = "write memory"
    lab.comes_back = False
    assert (await activate(lab))[0] == "failed"
    assert "could NOT be put back" in lab.row["error_message"]
    lab.comes_back = True
    lab.states["before"] = STATE_LOSS  # a new read would hide the loss
    assert await activate(lab) == VERIFIED
    assert changes(lab) == ["write memory", "reload", "<confirmed>", "<state after>"]
    assert lab.before[5] == STATE_OK
    assert lab.row["previous_image"] == OLD_PATH


@pytest.mark.asyncio
async def test_activate_after_a_restart_during_the_reload_only_compares(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.comes_back = False
    await activate(lab, verify_wait=0)
    lab.comes_back = True
    lab.states["after"] = STATE_LOSS
    assert await activate(lab) == FAILED
    lab.states["after"] = STATE_OK
    assert await activate(lab) == VERIFIED
    assert lab.box.reloads == 1
    # Without the stored state there is nothing to pass.
    lab.before.clear()
    lab.row["state_verdict"] = ""
    assert await activate(lab) == FAILED
    assert "No state was stored" in lab.row["error_message"]


@pytest.mark.asyncio
async def test_boot_variable_set_by_someone_else_during_an_interrupted_run(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.row.update(previous_image=OLD_PATH, previous_boot=OLD_PATH)
    lab.box.boot = [["flash:/c2960x-universalk9-mz.152-7.E5.bin"]]
    assert (await activate(lab))[0] == "failed"
    assert "nothing was reloaded" in lab.row["error_message"]
    assert lab.box.boot == [[OLD_PATH.replace(":/", ":")]]
    assert await activate(lab) == VERIFIED


@pytest.mark.asyncio
async def test_staged_image_of_someone_else_is_named_before_it_is_replaced(lab: Rig) -> None:
    lab.box = Box(lab)
    staged = "flash:/c2960x-universalk9-mz.152-7.E5.bin"
    lab.box.boot = [[staged]]
    assert await activate(lab) == VERIFIED
    assert lab.said("warn", f"The boot variable was {staged}")
    assert (lab.row["previous_image"], lab.row["previous_boot"]) == (OLD_PATH, staged)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("box", "image", "boot"),
    [
        ({}, ios.NEW_TAR, [OLD_PATH]),
        ({}, ios.NEW_TAR, ["flash:/c2960x-universalk9-mz.152-7.E5.bin"]),  # another image was staged
        ({"members": 2}, ios.NEW_TAR, [OLD_PATH, "flash:/spare.bin"]),
        ({"router": True}, ios.RTR_NEW, [f"flash0:{ios.RTR_OLD}", "flash0:spare.bin"]),
    ],
)
async def test_rollback_steps_lead_back_and_a_new_activate_starts_over(lab: Rig, box, image, boot) -> None:
    lab.box = Box(lab, **box)
    lab.box.boot = [list(boot) for _ in lab.box.boot]
    lab.states["after"] = STATE_LOSS
    assert await activate(lab, image) == FAILED
    [step] = [m for _, m in lab.log if m.startswith("2. Point the boot variable")]
    # The operator types the logged steps.
    conn = lab.box.session()
    for command in step.split(": ", 1)[1].split(" / "):
        conn.send_command(command, expect_string="#")
    conn.send_command("reload")
    conn.write_channel("\n")
    assert lab.box.release == lab.box.old_release
    await upgrades._device_verify(1, _dev(image), {}, [], FAST)
    assert lab.row["verify_status"] == "failed"
    assert "booted the previous release" in lab.row["error_message"]

    lab.states["after"] = STATE_OK
    assert await activate(lab, image) == VERIFIED
    assert lab.taken[-2:] == ["before", "after"]
    # The first record stands: the original list, not what the rollback left.
    assert lab.row["previous_boot"].split(";") == boot


@pytest.mark.asyncio
async def test_restore_that_leaves_another_list_is_not_called_put_back(lab: Rig) -> None:
    lab.box = Box(lab)
    lab.box.boot = [["flash:/c2960x-universalk9-mz.152-7.E5.bin"]]
    lab.row.update(previous_image=OLD_PATH, previous_boot=f"{OLD_PATH};flash:/spare.bin")
    old, spare = OLD_PATH.replace(":/", ":"), "flash:spare.bin"

    class KeepsOneFile(BoxConn):
        def send_command(self, command: str, **kwargs) -> str:
            return super().send_command(command.replace(f"{old};{spare}", old), **kwargs)

    lab.box.session = lambda: KeepsOneFile(lab.box)  # type: ignore[method-assign]
    assert (await activate(lab))[0] == "failed"
    assert "could NOT be put back" in lab.row["error_message"]
    assert lab.box.boot == [[old]]
    # It boots the running image: the next Activate does not restore again.
    assert await activate(lab) == VERIFIED


@pytest.mark.asyncio
async def test_hsrp_pair_in_one_campaign_is_warned_about(lab: Rig) -> None:
    pair = {**STATE_OK, "fhrp": _area("ok", items={"hsrp Vl10 10": "Active 192.0.2.1"})}
    lab.box = Box(lab)
    lab.states.update(before=pair, after=pair)
    lab.others = [{"id": 6, "ip_address": "192.0.2.21", "verify_status": "pending"}]
    lab.before[6] = {"fhrp": _area("ok", items={"hsrp Vl10 10": "Standby 192.0.2.1"})}
    assert await activate(lab) == VERIFIED
    assert lab.said("warn", "Shares the virtual IP 192.0.2.1 with 192.0.2.21")
    # Not once the peer was checked.
    lab.others[0]["verify_status"] = "completed"
    lab.box = Box(lab)
    assert await activate(lab) == VERIFIED
    assert not lab.said("warn", "Shares the virtual IP")


# ── Through the campaign, with the real database ────────────────────────────


class Live:
    """A campaign in the real database, run on ``Box`` devices by address."""

    def __init__(self, rig: Rig, admin) -> None:
        self.rig, self.admin = rig, admin
        self.boxes: dict[str, Box] = {}
        self.said: list[str] = []
        self.id = 0
        self.image_map: dict[str, str] = {}
        self.options: dict = {}

    def create(self, image_map: dict[str, str], options: dict | None = None, **targets) -> None:
        self.image_map, self.options = image_map, {**FAST, **(options or {})}
        for box in self.boxes.values():
            box.files = dict(self.rig.files)  # devices run side by side and share no flash
        created = self.admin.post(
            "/api/upgrades/campaigns",
            json={"name": "classic", "image_map": image_map, "options": self.options, **targets},
        )
        assert created.status_code == 200, created.text
        self.id = created.json()["id"]

    def rows(self) -> dict[str, dict]:
        return {row["ip_address"]: row for row in asyncio.run(db.get_upgrade_devices(self.id))}

    def run(self, phase: str) -> dict[str, dict]:
        devices = list(self.rows().values())
        asyncio.run(upgrades._run_phase(self.id, phase, devices, {}, list(self.image_map.items()), self.options))
        return self.rows()


@pytest.fixture
def live(rig: Rig, monkeypatch, request) -> Live:
    monkeypatch.undo()
    live = Live(rig, admin_client(monkeypatch, request))

    async def emit(_campaign_id, _device_id, _level, message, host=""):
        live.said.append(message)

    async def down(*_args, **_kwargs):
        return True

    async def connect(ip, *_args, **_kwargs):
        rig.opened.append(live.boxes[ip].session())
        return rig.opened[-1]

    def local_image(name):
        path = os.path.join(rig.tmp, name)
        if not os.path.exists(path):  # written once: another device may be hashing it
            with open(path, "wb") as handle:
                handle.write(IMAGE)
        return path

    def file_transfer(conn, **kwargs):
        rig.file_transfer(conn, **kwargs)
        conn.box.missing.discard(f"flash:{kwargs['dest_file']}")

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_wait_for_down", down)
    monkeypatch.setattr(upgrades, "_local_image_path", local_image)
    monkeypatch.setattr(upgrades, "file_transfer", file_transfer)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", os.path.join(rig.tmp, "backups"))
    asyncio.run(db.create_credential("svc", "svc-user", encrypt("svc-pass"), is_service=True))
    return live


def test_campaign_prestage_run_again_after_a_lost_session_makes_the_backup(live: Live) -> None:
    """The other device is not held up, and the failed one is not shown as done."""
    rig = live.rig

    async def host() -> int:
        return await db.add_host(await db.create_group("lab"), "lab-sw-01", "192.0.2.20", "cisco_ios")

    host_id = asyncio.run(host())
    live.boxes = {"192.0.2.20": Box(rig), "192.0.2.21": Box(rig)}
    live.boxes["192.0.2.20"].drop_on = "show running-config"  # once
    live.create({"2960X": ios.NEW_BIN}, host_ids=[host_id], ad_hoc_ips=["192.0.2.21"])

    rows = live.run("prestage")
    assert [rows[ip]["prestage_status"] for ip in live.boxes] == ["failed", "completed"]
    assert rows["192.0.2.20"]["error_message"].startswith("Config backup failed")
    assert asyncio.run(db.get_newest_host_config_backup(host_id)) is None
    campaign = live.admin.get(f"/api/upgrades/campaigns/{live.id}").json()
    assert campaign["status"] == "prestage_partial"

    rows = live.run("prestage")
    assert {row["prestage_status"] for row in rows.values()} == {"completed"}
    assert asyncio.run(db.get_newest_host_config_backup(host_id))["config_text"] == ios.MODERN_CONFIG
    names = os.listdir(os.path.join(rig.tmp, "backups"))
    assert any(name.startswith("backup_lab-sw-01_") for name in names)


def test_campaign_verify_before_activate_leaves_activate_pending(live: Live) -> None:
    live.boxes = {"192.0.2.20": Box(live.rig)}
    live.create({"2960X": ios.NEW_BIN}, ad_hoc_ips=["192.0.2.20"])
    [row] = live.run("verify").values()
    assert (row["activate_status"], row["verify_status"]) == ("pending", "failed")
    [row] = live.run("activate").values()
    assert (row["activate_status"], row["verify_status"]) == VERIFIED, row["error_message"]


def test_campaign_copies_a_bin_to_the_switch_and_not_to_the_stack(live: Live) -> None:
    """One image map row matches both, and a second run refuses the stack again."""
    rig = live.rig
    switch, stack = Box(rig), Box(rig, members=2)
    live.boxes = {"192.0.2.20": switch, "192.0.2.21": stack}
    rig.files.pop(ios.NEW_BIN)
    for box in live.boxes.values():
        box.missing.add(f"flash:{ios.NEW_BIN}")  # until Transfer copies it
    live.create({"2960X": ios.NEW_BIN}, ad_hoc_ips=list(live.boxes))
    live.run("prestage")
    for _ in range(2):
        rows = live.run("transfer")
        assert [rows[ip]["transfer_status"] for ip in live.boxes] == ["completed", "failed"]
        assert rows["192.0.2.21"]["error_message"] == "Use the .tar image for a stack"
        assert rig.copies == 1
    assert f"flash:{ios.NEW_BIN}" in stack.missing


def test_campaign_runs_every_step_on_a_switch_a_stack_and_a_router(live: Live) -> None:
    """An address typed into the campaign (the stack) is taken as IOS XE until
    the device answers; the others are ``cisco_ios`` inventory hosts."""
    rig = live.rig

    async def hosts() -> list[int]:
        group = await db.create_group("lab")
        return [
            await db.add_host(group, "lab-sw-01", "192.0.2.20", "cisco_ios"),
            await db.add_host(group, "lab-rtr-01", "192.0.2.22", "cisco_ios"),
        ]

    switch, stack, router = Box(rig), Box(rig, members=2), Box(rig, router=True)
    live.boxes = {"192.0.2.20": switch, "192.0.2.21": stack, "192.0.2.22": router}
    for box, name in ((switch, ios.NEW_TAR), (stack, ios.NEW_TAR), (router, ios.RTR_NEW)):
        box.missing.add(f"flash:{name}")  # until Transfer copies it
    live.create(
        {"2960X": ios.NEW_TAR, "2911": ios.RTR_NEW},
        {"hold_before_commit": True},
        host_ids=asyncio.run(hosts()),
        ad_hoc_ips=["192.0.2.21"],
    )

    for phase, status in (("prestage", "prestage_status"), ("transfer", "transfer_status")):
        rows = live.run(phase)
        assert {row[status] for row in rows.values()} == {"completed"}, [r["error_message"] for r in rows.values()]
        assert_read_only(rig)
        # What the Activate dialog says will reload.
        assert [rows[ip]["stack_members"] for ip in live.boxes] == [1, 2, 1]
    assert rig.copies == 3
    assert {row["transfer_status"] for row in live.run("verify_prestage").values()} == {"completed"}

    rows = live.run("activate")
    assert {row["phase"] for row in rows.values()} == {"verified"}, [r["error_message"] for r in rows.values()]
    assert {row["state_verdict"] for row in rows.values()} == {"passed"}
    assert [box.reloads for box in live.boxes.values()] == [1, 1, 1]
    assert rows["192.0.2.21"]["current_version"] == "15.2(7)E8"
    assert rows["192.0.2.22"]["current_version"] == "15.9(3)M3"
    assert (rows["192.0.2.21"]["previous_image"], rows["192.0.2.22"]["previous_image"]) == (OLD_PATH, router.old)

    # Verify only reads, and nothing of the IOS XE workflow was ever sent.
    sent = rig.commands()
    rig.opened.clear()
    assert {row["verify_status"] for row in live.run("verify").values()} == {"completed"}
    assert_read_only(rig)
    assert not any(command.startswith("install") for command in sent)
    assert any("it runs Cisco IOS - using the steps for that platform" in message for message in live.said)


@pytest.mark.parametrize("phase", ["prestage", "transfer", "verify_prestage", "activate", "verify"])
def test_every_step_stores_the_stack_size_it_read(live: Live, phase: str) -> None:
    """A device starts as not read (0, as a row from before the column), and a
    member added or removed since the last read shows after the next step."""
    rig = live.rig
    live.boxes["192.0.2.21"] = Box(rig, members=2)
    live.create({"2960X": ios.NEW_TAR}, ad_hoc_ips=["192.0.2.21"])
    [row] = live.rows().values()
    assert row["stack_members"] == 0
    live.run(phase)
    campaign = live.admin.get(f"/api/upgrades/campaigns/{live.id}").json()
    assert [device["stack_members"] for device in campaign["devices"]] == [2]

    live.boxes["192.0.2.21"] = Box(rig, members=3)
    [row] = live.run(phase).values()
    assert row["stack_members"] == 3


@pytest.mark.asyncio
async def test_a_platform_without_a_count_clears_the_earlier_one(rig: Rig) -> None:
    """A classic stack replaced by an IOS XE switch at the same address."""
    await upgrades._record_detected(5, "C9300-48P", "17.9.4", None)
    assert rig.updates == {"stack_members": 0, "model": "C9300-48P", "current_version": "17.9.4"}


@pytest.mark.parametrize("lost", [False, True])
def test_held_campaign_then_commit(live: Live, lost: bool) -> None:
    """Classic IOS has nothing to hold: the comparison alone finishes the
    device, and Commit is refused, also with an override reason."""
    rig, admin = live.rig, live.admin
    box = live.boxes["192.0.2.20"] = Box(rig)
    boot = box.restart

    def restart() -> None:
        boot()
        if lost:
            box.interfaces["Gi1/0/2"] = "down"

    box.restart = restart  # type: ignore[method-assign]
    live.create({"2960X": ios.NEW_BIN}, {"hold_before_commit": True}, ad_hoc_ips=["192.0.2.20"])
    cid = live.id
    [row] = live.run("activate").values()
    assert row["verify_status"] == ("failed" if lost else "completed"), row["error_message"]
    assert row["state_verdict"] == ("failed" if lost else "passed")
    assert (row["previous_image"], row["previous_boot"]) == (OLD_PATH, OLD_PATH)
    assert row["phase"] == ("failed" if lost else "verified")
    sent = len(rig.commands())
    reply = admin.post(
        f"/api/upgrades/campaigns/{cid}/commit",
        json={"device_ids": [row["id"]], "override_reason": "The port was retired"},
    )
    assert reply.status_code == 409
    assert "not waiting for Commit" in reply.text
    assert len(rig.commands()) == sent
    [again] = asyncio.run(db.get_upgrade_devices(cid))
    assert again["verify_status"] == row["verify_status"]
    assert "nothing to hold" in " ".join(live.said)
