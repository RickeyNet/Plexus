"""Prestage and Transfer of an upgrade campaign on classic Cisco IOS devices.

A fake session answers the show commands and holds the files on flash; the SCP
copy writes to it. All device output is invented.
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import routes.database as db
from netcontrol.drivers.base import DriverCapabilityError, get_driver, registered_device_types
from netcontrol.routes import upgrades

import test_upgrade_driver_cisco_ios as ios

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
        self.copies = 0
        self.on_target: list[str] = []
        self.scp = lambda conn, data: data  # what of the image reaches flash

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
        rig.files[dest_file] = data[: len(data) // 2]  # replaced when the copy ends
        rig.files[dest_file] = rig.scp(conn, data)

    def local_image(name):
        path = tmp_path / name
        path.write_bytes(IMAGE)
        return str(path)

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", noop)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_mark_device_on_target_version", on_target)
    monkeypatch.setattr(upgrades, "_local_image_path", local_image)
    monkeypatch.setattr(upgrades, "file_transfer", file_transfer)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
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
async def test_prestage_dropped_session_fails(rig: Rig) -> None:
    conn = rig.conn()
    send = conn.send_command

    def drop(command: str, **kwargs) -> str:
        if command == "show switch":
            conn.alive = False
        return send(command, **kwargs)

    conn.send_command = drop  # type: ignore[method-assign]
    assert await prestage(rig) == "failed"
    assert "Socket is closed" in rig.updates["error_message"]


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


def test_only_classic_ios_takes_the_image_file_path() -> None:
    def capable(device_type: str) -> bool:
        try:
            get_driver(device_type).read_upgrade_state(lambda _command: "")
        except DriverCapabilityError:
            return False
        return True

    assert [name for name in registered_device_types() if capable(name)] == ["cisco_ios"]
