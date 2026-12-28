"""A campaign on Cisco IOS-XR, through the shared flow and a fake connection:
Prestage and Transfer (a passing run, a full flash, a hash mismatch, a dropped
session), then Activate, Verify, Commit and what an operator is told about
going back. All router output is invented."""

# ruff: noqa: F811 - `run` is the fixture imported from the driver's tests

from __future__ import annotations

import pytest
from netcontrol.drivers.base import get_driver
from netcontrol.routes import upgrades

from test_upgrade_driver_cisco_iosxr import (
    CHECKSUM,
    IMAGE,
    INSTALL,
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


# ── Activate, Verify, Commit and Rollback ────────────────────────────────────

IDLE = f"{STAMP}No install operation in progress\n"
RUNNING = f"{STAMP}State: In progress since 00:00\n"
CARD_BEFORE = {"modules": {"status": "ok", "error": "", "count": 1, "items": {"0/1/CPU0": "LC-1 IOS XR RUN"}}}
CARD_LOST = {"modules": {"status": "ok", "error": "", "count": 0, "items": {}}}
REASON = "the card was taken out on purpose"


def _lost_card(run: _Run) -> None:
    run.before, run.after = CARD_BEFORE, CARD_LOST


def _committed_itself(run: _Run) -> None:
    run.router.after_reload = {"show version": _version(TARGET), **_state(TARGET, TARGET)}


def _finished(run: _Run) -> bool:
    return run.row.get("verify_status") == "completed" and run.row.get("phase") in ("verified", "completed")


@pytest.mark.asyncio
async def test_passing_upgrade_takes_its_steps_in_order(run: _Run) -> None:
    run.router.during_install = [RUNNING] * 9
    await run.phase("activate")
    assert _finished(run), run.log
    assert run.row["state_verdict"] == "passed" and run.row["current_version"] == TARGET
    order = ["(before snapshot)", INSTALL, "show install history last transaction verbose", "(after snapshot)"]
    order.append("install commit")
    places = [run.router.commands.index(command) for command in order]
    assert places == sorted(places)
    assert run.router.commands.count("install commit") == 1


@pytest.mark.asyncio
async def test_router_that_does_not_come_back(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    async def nobody(*_args, **_kwargs):
        return None

    monkeypatch.setattr(upgrades, "_wait_for_reboot", nobody)
    run.router.replies.update({"show version": _version("25.2.1"), **_state("25.2.1", "25.2.1")})
    await run.phase("activate")
    assert run.row["activate_status"] == run.row["verify_status"] == "failed", run.log
    assert "unreachable after reboot" in run.row["error_message"] and "console" in run.row["error_message"]
    assert "install commit" not in run.router.commands


@pytest.mark.parametrize("release", [OLD, "24.4.21"])
@pytest.mark.asyncio
async def test_wrong_version_after_the_reboot(run: _Run, release: str) -> None:
    run.router.after_reload = {"show version": _version(release), **_state(release, release)}
    await run.phase("activate")
    assert run.row["activate_status"] == run.row["verify_status"] == "failed", run.log
    assert f"Version mismatch: {release}" in run.row["error_message"]
    assert "(after snapshot)" not in run.router.commands and "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_failed_comparison_is_held_until_a_commit_with_a_reason(run: _Run) -> None:
    _lost_card(run)
    await run.phase("activate", state_settle_wait=0)
    assert run.row["phase"] == "awaiting_commit" and run.row["state_verdict"] == "failed", run.log
    assert "A reload returns" not in run.row["error_message"]
    assert "a reload returns to the old release" in run.row["error_message"]
    assert "abort" not in run.row["error_message"]

    await run.phase("commit")
    assert run.row["phase"] == "awaiting_commit" and not run.audits, run.log
    assert "install commit" not in run.router.commands

    await run.phase("commit", reason=REASON)
    assert _finished(run), run.log
    assert run.router.commands.count("install commit") == 1
    assert run.audits[0][0] == "upgrade_commit_override" and REASON in run.audits[0][1]
    assert run.row["commit_override_reason"] == REASON

    # Verify of it later does not take the logged decision back.
    await run.phase("verify")
    assert _finished(run), run.log


@pytest.mark.parametrize("again", ["activate", "verify"])
@pytest.mark.asyncio
async def test_failed_comparison_is_not_finished_by_another_step(run: _Run, again: str) -> None:
    _lost_card(run)
    await run.phase("activate", state_settle_wait=0)
    await run.phase(again, state_settle_wait=0)
    assert run.row["phase"] == "awaiting_commit" and run.row["state_verdict"] == "failed", run.log
    assert run.router.written == [f"{INSTALL}\n"] and "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_held_commit_then_commit(run: _Run) -> None:
    run.router.after_commit = {}
    await run.phase("activate", hold_before_commit=True)
    assert run.row["phase"] == "awaiting_commit" and run.row["state_verdict"] == "passed", run.log
    assert run.row["commit_deadline"] is None
    assert run.row["phase_detail"].startswith("No auto-rollback timer. Not committed")
    assert "install commit" not in run.router.commands

    # The commit runs on in the background: it counts once the router shows it.
    send, reads = run.router.send_command, []

    def committing(command: str, **kwargs) -> str:
        if command == "show install committed summary" and "install commit" in run.router.commands:
            reads.append(command)
            if len(reads) == 3:
                run.router.replies.update(_state(TARGET, TARGET))
        return send(command, **kwargs)

    run.router.send_command = committing
    await run.phase("commit", hold_before_commit=True)
    assert _finished(run) and len(reads) == 3, run.log
    assert run.audits[0][0] == "upgrade_commit"


@pytest.mark.asyncio
async def test_commit_the_router_never_finishes_is_not_called_committed(run: _Run) -> None:
    run.router.after_commit = {}
    await run.phase("activate")
    assert run.row["activate_status"] == "failed", run.log
    assert "is not committed" in run.row["error_message"]
    await run.phase("verify")
    assert run.row["phase"] == "awaiting_commit" and run.row["state_verdict"] == "passed", run.log


@pytest.mark.asyncio
async def test_commit_waits_for_a_running_install(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    run.router.replies["show install request"] = RUNNING
    await run.phase("commit", hold_before_commit=True)
    assert run.row["phase"] == "awaiting_commit" and "install is running" in run.row["error_message"]
    assert "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_rollback_by_reload_is_found_by_commit(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    run.router.replies.update({"show version": _version(OLD), **_state(OLD, OLD)})
    await run.phase("commit", hold_before_commit=True)
    assert run.row["phase"] == "failed" and "already rolled back" in run.row["error_message"], run.log
    assert run.row["current_version"] == OLD and "install commit" not in run.router.commands


@pytest.mark.parametrize(
    ("before", "text"),
    [("24.1.2", "returns to the old release"), ("25.4.1", "Do not reload it"), ("25.2.1", "may not return")],
)
def test_rollback_text_of_a_held_router(before: str, text: str) -> None:
    driver = get_driver("cisco_xr")
    target = "24.4.2" if before == OLD else "26.1.1"
    state = driver.parse_install_state_replies(_state(target, before))
    deadline, told = upgrades._commit_timer(state, upgrades.datetime.now(upgrades.UTC), driver, "8201")
    assert deadline is None and text in told, told


@pytest.mark.asyncio
async def test_cancel_of_a_held_router_says_what_a_reload_does(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    text = await upgrades._cancelled_hold_text(run.row)
    assert "Nothing was sent" in text and "returns to the old release" in text and "abort" not in text


@pytest.mark.asyncio
async def test_router_that_committed_itself(run: _Run) -> None:
    _committed_itself(run)
    await run.phase("activate", hold_before_commit=True)
    assert _finished(run), run.log
    assert run.logged("warn", "there was nothing to hold")
    assert "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_router_that_committed_itself_fails_on_a_lost_card(run: _Run) -> None:
    _committed_itself(run)
    _lost_card(run)
    for step in ("activate", "verify", "activate"):
        await run.phase(step, state_settle_wait=0)
        assert run.row["phase"] == "failed" and run.row["verify_status"] == "failed", run.log
        assert "Already committed: go back with" in run.row["error_message"]
    assert "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_held_router_committed_by_hand_is_still_compared(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    run.router.replies.update(_state(TARGET, TARGET))
    _lost_card(run)
    await run.phase("commit", hold_before_commit=True)
    assert run.row["phase"] == "awaiting_commit", run.log
    await run.phase("commit", hold_before_commit=True, reason=REASON)
    assert _finished(run) and run.audits[0][0] == "upgrade_commit_override", run.log
    assert "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_unread_install_state_holds_the_router(run: _Run) -> None:
    run.router.after_reload["show install committed summary"] = REFUSED
    await run.phase("activate")
    assert run.row["phase"] == "awaiting_commit" and run.row["state_verdict"] == "unread", run.log
    assert "install commit" not in run.router.commands


@pytest.mark.parametrize("before", [{}, None])
@pytest.mark.parametrize("step", ["activate", "verify"])
@pytest.mark.asyncio
async def test_open_install_found_on_the_target_is_never_committed(run: _Run, step: str, before: dict | None) -> None:
    """Plexus restarted during the reload, or the router was upgraded by hand."""
    run.before = before
    run.row["target_image"] = ISO
    run.router.replies.update(run.router.after_reload)
    await run.phase(step)
    assert run.row["phase"] == "awaiting_commit", run.log
    assert run.row["state_verdict"] == ("unread" if before is None else "passed")
    assert not run.router.written and "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_committed_target_without_a_snapshot_is_not_called_verified(run: _Run) -> None:
    run.before = None
    run.router.replies.update({"show version": _version(TARGET), **_state(TARGET, TARGET)})
    await run.phase("activate")
    assert run.row["phase"] == "not_compared" and run.row["verify_status"] == "pending", run.log


@pytest.mark.asyncio
async def test_failed_install_request_ends_the_wait(run: _Run) -> None:
    run.router.during_install = [RUNNING, f"{STAMP}State: Failure since 00:10\nReason: no space on 0/RP1/CPU0\n"]
    await run.phase("activate")
    assert run.row["activate_status"] == "failed", run.log
    assert "no space on 0/RP1/CPU0" in run.row["error_message"]
    assert "show install log detail" in run.router.commands and not run.down_windows


@pytest.mark.asyncio
async def test_verify_waits_for_an_install_still_listed_as_running(run: _Run) -> None:
    """Verify after the reload has no earlier wait for the install, as Activate's reconnect has."""
    _committed_itself(run)
    run.router.replies.update(run.router.after_reload)
    run.router.replies["show install request"] = RUNNING
    send = run.router.send_command
    reads = []

    def finishing(command: str, **kwargs) -> str:
        if command == "show install request":
            reads.append(command)
            if len(reads) == 3:
                run.router.replies[command] = IDLE
        return send(command, **kwargs)

    run.router.send_command = finishing
    await run.phase("verify")
    assert _finished(run), run.log
    assert len(reads) == 3 and run.logged("dim", "The install still runs")


@pytest.mark.asyncio
async def test_failure_listed_before_the_install_is_not_this_one(run: _Run) -> None:
    old = "State: Failure since 1999\n"
    run.router.replies["show install request"] = f"{STAMP}{old}"
    run.router.after_reload["show install request"] = IDLE
    run.router.during_install = [f"Fri Jan  2 00:00:00.000 UTC\n{old}", RUNNING]
    await run.phase("activate")
    assert _finished(run), run.log


@pytest.mark.parametrize(("release", "finished"), [(OLD, False), (TARGET, True)])
@pytest.mark.asyncio
async def test_install_that_ends_without_a_reload(run: _Run, release: str, finished: bool) -> None:
    run.router.during_install = [RUNNING, *[IDLE] * 20]
    send = run.router.send_command

    def ending(command: str, **kwargs) -> str:
        if command == "show version" and run.router.written:
            run.router.replies.update({"show version": _version(release), **_state(release, OLD)})
        return send(command, **kwargs)

    run.router.send_command = ending
    await run.phase("activate")
    assert _finished(run) is finished, run.log
    if not finished:
        assert "did not reload" in run.row["error_message"] and "install commit" not in run.router.commands


@pytest.mark.parametrize(("option", "minutes"), [(600, 10), (99999, 120), ("x", 60)])
@pytest.mark.asyncio
async def test_install_timeout_option(run: _Run, option: object, minutes: int) -> None:
    run.router.during_install = [RUNNING] * 500
    run.went_down = False
    await run.phase("activate", xr_install_timeout=option)
    assert f"did not go offline within {minutes} minutes" in run.row["error_message"], run.log
    assert run.router.commands.count("show install request") == minutes + 2


@pytest.mark.asyncio
async def test_golden_iso_with_new_fixes_is_installed_and_its_label_checked(run: _Run) -> None:
    golden = f"8000-golden-x86_64-{OLD}-1337.iso"
    run.row["target_image"] = golden
    run.router.replies.update(
        {
            "show version": _version(OLD, f"{OLD}-1200"),
            f"dir harddisk:{golden}": f"{STAMP}  12 -rw-r--r-- {len(IMAGE)} {golden}\n",
        }
    )
    run.router.after_reload = {"show version": _version(OLD, f"{OLD}-1200")}
    await run.phase("activate", skip_md5=True)
    assert run.router.written == [f"install replace /harddisk:/{golden} noprompt\n"], run.log
    assert "the running label is 24.1.2-1200" in run.row["error_message"]

    run.router.after_reload = {"show version": _version(OLD, f"{OLD}-1337")}
    await run.phase("activate", skip_md5=True)
    assert _finished(run), run.log


@pytest.mark.asyncio
async def test_firmware_is_waited_for_and_never_upgraded(run: _Run) -> None:
    run.router.after_reload[FPD] = _fpd("UPGRADING")
    send = run.router.send_command

    def upgrading(command: str, **kwargs) -> str:
        if command == FPD and run.router.commands.count(FPD) == 3:
            run.router.replies[FPD] = _fpd("RLOAD REQ")
        return send(command, **kwargs)

    run.router.send_command = upgrading
    await run.phase("activate")
    assert _finished(run), run.log
    assert run.logged("warn", "IoFpga RLOAD REQ")
    assert not any(command.startswith(("upgrade ", "reload")) for command in run.router.commands)

    run.router.replies[FPD] = _fpd("UPGRADING")
    run.router.send_command = send
    await run.phase("verify")
    assert run.row["verify_status"] == "failed" and "still being upgraded" in run.row["error_message"]


@pytest.mark.asyncio
async def test_standby_must_be_ready_again_before_the_snapshot(run: _Run) -> None:
    run.router.after_reload["show redundancy summary"] = _redundancy("Node Not Ready")
    await run.phase("activate", chassis_health_wait=0)
    assert run.row["activate_status"] == "failed", run.log
    assert "Not Ready" in run.row["error_message"] and "did not send install commit" in run.row["error_message"]
    assert "(after snapshot)" not in run.router.commands


@pytest.mark.parametrize("step", ["prestage", "activate"])
@pytest.mark.asyncio
async def test_multi_chassis_system_is_refused(run: _Run, step: str) -> None:
    run.router.replies["show platform"] = _platform() + "1/RP0/CPU0        8201-SYS(Standby)   IOS XR RUN    NSHUT\n"
    await run.phase(step, allow_degraded_chassis=True)
    assert run.row[f"{step}_status"] == "failed", run.log
    assert any("by hand" in message for _, message in run.log)
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_routers_that_share_a_virtual_ip_are_named(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    async def devices(_campaign_id):
        return [{"id": 6, "ip_address": "192.0.2.21", "verify_status": "pending"}]

    monkeypatch.setattr(upgrades.db, "get_upgrade_devices", devices)
    run.before = run.after = {
        "fhrp": {"status": "ok", "error": "", "count": 1, "items": {"hsrp Te0/0/0/1 1": "Active 192.0.2.1"}}
    }
    await run.phase("activate")
    assert run.logged("warn", "Shares the virtual IP 192.0.2.1 with 192.0.2.21"), run.log
