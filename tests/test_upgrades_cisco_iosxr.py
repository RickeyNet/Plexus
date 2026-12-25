"""Prestage and Transfer of a campaign on Cisco IOS-XR, through the shared flow
and a fake connection: a passing run, a full flash, a hash mismatch and a
dropped session. All router output is invented."""

# ruff: noqa: F811 - `run` is the fixture imported from the driver's tests

from __future__ import annotations

import pytest
from netcontrol.drivers.base import get_driver
from netcontrol.routes import upgrades

from test_upgrade_driver_cisco_iosxr import (
    CHECKSUM,
    IMAGE,
    ISO,
    MD5,
    OLD,
    PATH,
    REFUSED,
    STAMP,
    TARGET,
    _media,
    _nothing_installed,
    _platform,
    _redundancy,
    _Run,
    _state,
    _version,
    run,  # noqa: F401
)

LISTING = f"dir harddisk:{ISO}"
MATRIX = f"show install upgrade-matrix iso {PATH}"
FPD = "show hw-module fpd"
MISSING = f"{STAMP}dir: cannot access /harddisk:/{ISO}: No such file or directory\n"


def _fpd(status: str = "CURRENT") -> str:
    return (
        f"{STAMP}Auto-upgrade:Enabled\n"
        "Location   Card type             HWver FPD device       ATR Status   Running Programd  Reload Loc\n"
        f"0/RP0/CPU0 8201                  0.30  Bios            S   CURRENT    1.79    1.79    0/RP0/CPU0\n"
        f"0/RP0/CPU0 8201                  0.30  IoFpga              {status}    1.11    1.11    0/RP0/CPU0\n"
    )


def _copier(run: _Run, monkeypatch: pytest.MonkeyPatch, *, size: int = len(IMAGE)) -> list[str]:
    """The image is not on the router until it is copied, with progress."""
    run.router.replies[LISTING] = MISSING
    copies: list[str] = []

    def copy(_session, **call) -> None:
        copies.append(call["file_system"])
        call["progress4"](ISO, len(IMAGE), len(IMAGE))
        run.router.replies[LISTING] = f"{STAMP}  12 -rw-r--r--. 1 {size} Jan  1 00:00 {ISO}\n"

    monkeypatch.setattr(upgrades, "file_transfer", copy)
    return copies


@pytest.mark.asyncio
async def test_passing_prestage_and_transfer(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[dict] = []

    async def broadcast(_campaign_id, event):
        events.append(event)

    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    copies = _copier(run, monkeypatch)
    run.router.replies[FPD] = _fpd()

    await run.phase("prestage")
    assert run.row["prestage_status"] == "completed", run.log
    for command in ("show version", "show platform", "show redundancy summary", "show running-config", FPD):
        assert command in run.router.commands
    assert "show install committed summary" in run.router.commands
    assert MATRIX not in run.router.commands  # not on harddisk: yet
    assert not run.logged("warn", "Firmware")

    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert copies == ["harddisk:"]
    assert CHECKSUM in run.router.commands
    assert [e["percent"] for e in events if e.get("type") == "transfer_progress"] == [100.0]
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_prestage_logs_the_upgrade_path_and_warns_of_firmware_and_nsr(run: _Run) -> None:
    run.router.replies.update(
        {
            MATRIX: f"{STAMP}The upgrade path is supported\n",
            FPD: _fpd("NEED UPGD"),
            "show redundancy summary": _redundancy("Node Ready, NSR: Not Ready"),
        }
    )
    await run.phase("prestage")
    assert run.row["prestage_status"] == "completed", run.log
    assert run.logged("info", "The upgrade path is supported")
    assert run.logged("warn", "0/RP0/CPU0 IoFpga NEED UPGD"), run.log
    assert run.logged("success", "NSR is not ready"), run.log
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_prestage_goes_on_past_replies_it_cannot_read(run: _Run) -> None:
    run.router.replies["show install active summary"] = REFUSED
    await run.phase("prestage")
    assert run.row["prestage_status"] == "completed", run.log
    for text in ("Install state check skipped", "upgrade path could not be read", "Firmware state could not be read"):
        assert run.logged("warn", text), run.log


@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        (_state(TARGET, OLD), "left open"),
        ({"show install request": f"{STAMP}State: In progress\n"}, "already running"),
        ({"show platform": _platform("IN RESET")}, "Health check failed"),
        ({"show redundancy summary": _redundancy("Node Not Ready")}, "Health check failed"),
    ],
)
@pytest.mark.asyncio
async def test_prestage_refuses(run: _Run, replies: dict[str, str], reason: str) -> None:
    run.router.replies.update(replies)
    await run.phase("prestage")
    assert run.row["prestage_status"] == "failed", run.log
    assert reason in run.row["error_message"]
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_prestage_leaves_a_commit_the_campaign_allows_to_activate(run: _Run) -> None:
    run.router.replies.update({"show version": _version(TARGET), **_state(TARGET, OLD)})
    await run.phase("prestage", commit_pending_install=True)
    assert run.row["prestage_status"] == "completed", run.log
    assert run.logged("warn", "Activate commits it first")
    _nothing_installed(run)


@pytest.mark.parametrize("media", [_media(rootfs=93), _media(rootfs_free="1M", disk_free="100M")])
@pytest.mark.asyncio
async def test_full_flash_copies_nothing(run: _Run, monkeypatch: pytest.MonkeyPatch, media: str) -> None:
    copies = _copier(run, monkeypatch)
    run.router.replies["show media"] = media
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed", run.log
    assert "Not enough space" in run.row["error_message"]
    assert not copies
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_hash_mismatch_fails_the_device(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    copies = _copier(run, monkeypatch)
    run.router.replies[CHECKSUM] = f"{STAMP}{'0' * 32}\n"
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed", run.log
    assert "MD5 mismatch" in run.row["error_message"]
    assert copies == ["harddisk:"]
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_a_partial_copy_from_an_earlier_run_is_copied_again(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    copies = _copier(run, monkeypatch)
    run.router.replies[LISTING] = f"{STAMP}  12 -rw-r--r-- 100 {ISO}\n"
    replies = iter([f"{STAMP}{'0' * 32}\n", f"{STAMP}{MD5}\n"])
    send = run.router.send_command
    run.router.send_command = lambda command, **kw: next(replies) if command == CHECKSUM else send(command, **kw)
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert copies == ["harddisk:"]


@pytest.mark.parametrize(("size", "status"), [(len(IMAGE), "completed"), (100, "failed")])
@pytest.mark.asyncio
async def test_size_is_compared_when_md5_is_skipped(
    run: _Run, monkeypatch: pytest.MonkeyPatch, size: int, status: str
) -> None:
    _copier(run, monkeypatch, size=size)
    await run.phase("transfer", skip_md5=True)
    assert run.row["transfer_status"] == status, run.log
    assert CHECKSUM not in run.router.commands
    if status == "failed":
        assert "size mismatch" in run.row["error_message"]


@pytest.mark.parametrize(("label", "copied"), [("1200", True), ("1337", False)])
@pytest.mark.asyncio
async def test_a_golden_iso_with_a_new_label_is_not_already_on_target(
    run: _Run, monkeypatch: pytest.MonkeyPatch, label: str, copied: bool
) -> None:
    golden = f"8000-golden-x86_64-{OLD}-1337.iso"
    run.router.replies["show version"] = _version(OLD, f"{OLD}-{label}")
    run.router.replies[f"show md5 file /harddisk:/{golden}"] = f"{STAMP}{MD5}\n"
    run.router.replies[f"dir harddisk:{golden}"] = f"{STAMP}  12 -rw-r--r-- {len(IMAGE)} {golden}\n"
    image = upgrades._local_image_path(ISO)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: image)
    await upgrades._device_transfer(1, dict(run.row), {"username": "lab", "password": "lab"}, [("8201", golden)], {})
    assert run.row["transfer_status"] == "completed", run.log
    assert (f"show md5 file /harddisk:/{golden}" in run.router.commands) is copied


def _drop(run: _Run, at: str) -> None:
    """The session closes at the command ``at`` and stays closed."""
    send = run.router.send_command
    dead: list[str] = []

    def dropping(command: str, **kwargs) -> str:
        if dead or command == at:
            dead.append(command)
            raise OSError("Socket is closed")
        return send(command, **kwargs)

    run.router.send_command = dropping
    run.router.is_alive = lambda: not dead


@pytest.mark.parametrize("at", ["show install active summary", "show running-config", LISTING, "show hw-module fpd"])
@pytest.mark.asyncio
async def test_dropped_session_fails_prestage(run: _Run, at: str) -> None:
    _drop(run, at)
    await run.phase("prestage")
    assert run.row["prestage_status"] == "failed", run.log
    _nothing_installed(run)


@pytest.mark.parametrize("at", ["show media", LISTING, CHECKSUM])
@pytest.mark.asyncio
async def test_dropped_session_fails_transfer(run: _Run, at: str) -> None:
    _drop(run, at)
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed", run.log
    _nothing_installed(run)


def test_file_size_from_dir_replies() -> None:
    size = get_driver("cisco_xr").parse_image_size
    assert size(f"  12 -rw-r--r--. 1 500 Jan  1 00:00 {ISO}\n", ISO) == 500
    assert size(f"  45  -rw-  500  Thu Jan 1 00:00:00 2026  {ISO}\n", ISO) == 500
    assert size(MISSING, ISO) is None
