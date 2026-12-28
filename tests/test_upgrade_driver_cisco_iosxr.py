"""The Cisco IOS-XR upgrade methods, and the campaign steps that use them.

All command output is invented. The shapes follow the design
(docs/superpowers/specs/2026-12-21-upgrade-cisco-iosxr-design.md); none has
been checked against a router.
"""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
import routes.database as db
from netcontrol.drivers.base import DriverCapabilityError, DriverInputError, get_driver
from netcontrol.routes import upgrades

IP = "192.0.2.20"
ISO = "8000-x64-24.4.2.iso"
PATH = f"/harddisk:/{ISO}"
IMAGE = b"image" * 100_000
MD5 = hashlib.md5(IMAGE, usedforsecurity=False).hexdigest()
OLD, TARGET = "24.1.2", "24.4.2"
PROMPT = "RP/0/RP0/CPU0:lab-xr-01"
INSTALL = f"install replace {PATH} noprompt"
CHECKSUM = f"show md5 file {PATH}"
STAMP = "Thu Jan  1 00:00:00.000 UTC\n"
REFUSED = "% Invalid input detected at '^' marker.\n"

driver = get_driver("cisco_xr")


def _version(release: str = OLD, label: str = "") -> str:
    return (
        f"{STAMP}Cisco IOS XR Software, Version {release} LNT\n"
        "Build Information:\n"
        f" Version      : {release}\n"
        f" Label        : {label or release}\n\n"
        "cisco 8201 (VXR) processor with 32GB of memory\n"
        "lab-xr-01 uptime is 1 week\n"
    )


def _media(rootfs: int = 30, rootfs_free: str = "16G", disk_free: str = "40G") -> str:
    return (
        f"{STAMP} Media Info\n"
        " Partition        Size    Used   Percent   Avail\n"
        f" rootfs:           24G      8G       {rootfs}%   {rootfs_free}\n"
        f" harddisk:         80G     20G       25%   {disk_free}\n"
    )


def _platform(second: str = "IOS XR RUN") -> str:
    return (
        f"{STAMP}Node              Type                       State             Config state\n"
        "--------------------------------------------------------------------------------\n"
        "0/RP0/CPU0        8201-SYS(Active)           IOS XR RUN        NSHUT\n"
        f"0/RP1/CPU0        8201-SYS(Standby)          {second:<17} NSHUT\n"
        "0/FT0             FAN-1RU                    OPERATIONAL       NSHUT\n"
    )


def _redundancy(state: str = "Node Ready") -> str:
    return (
        f"{STAMP}    Active Node    Standby Node\n    -----------    ------------\n"
        f"    0/RP0/CPU0     0/RP1/CPU0 ({state}, NSR: Ready)\n"
    )


def _summary(kind: str, release: str) -> str:
    return (
        f"{STAMP}{kind} Packages: XR: 2 All: 2\nLabel: {release}\nSoftware Hash: abc{release}\n\n"
        "Package                 Version\n-------------------------------\n"
        f"xr-8000-core            {release}v1.0.0-1\nxr-bgp                  {release}v1.0.0-1\n"
    )


def _state(active: str, committed: str) -> dict[str, str]:
    return {
        "show install active summary": _summary("Active", active),
        "show install committed summary": _summary("Committed", committed),
    }


# ── Images and commands ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "release"),
    [
        ("8000-x64-24.4.2.iso", "24.4.2"),
        ("asr9k-mini-x64-7.11.2.iso", "7.11.2"),
        ("ncs5500-golden-x-7.11.21-v2.iso", "7.11.21"),
    ],
)
def test_release_comes_from_the_image_name(name: str, release: str) -> None:
    assert driver.upgrade_image_version(name) == release
    assert driver.upgrade_image_problem(name) == ""


@pytest.mark.parametrize(
    "name",
    [
        "ncs540l-giso-x64.iso",  # no release
        "8000-x64-24.4.2.tar",
        "8000-x64-24.4.2.iso;reload",
        "8000 x64 24.4.2.iso",
        "../8000-x64-24.4.2.iso",
        "8000-x64-24.4.2.iso\nreload",
        "",
    ],
)
def test_bad_image_name_builds_no_command(name: str) -> None:
    assert driver.upgrade_image_version(name) is None
    assert "ISO or golden ISO" in driver.upgrade_image_problem(name)
    for build in (driver.upgrade_activate_commands, driver.upgrade_checksum_show_command):
        with pytest.raises(DriverInputError):
            build(f"harddisk:{name}")


def test_commands_hold_the_harddisk_path_only() -> None:
    for given in (f"harddisk:{ISO}", PATH, f"harddisk:/{ISO}"):
        assert driver.upgrade_activate_commands(given) == [INSTALL]
        assert driver.upgrade_checksum_show_command(given) == CHECKSUM
    for given in (ISO, f"flash:{ISO}", f"disk0:{ISO}", f"harddisk:/sub/{ISO}"):
        with pytest.raises(DriverInputError):
            driver.upgrade_activate_commands(given)


def test_what_the_platform_does_and_does_not_do() -> None:
    assert not driver.upgrade_has_discrete_prestage()
    assert driver.upgrade_supports_commit_hold()
    assert not driver.upgrade_supports_issu()
    assert driver.upgrade_commit_command() == "install commit"
    assert driver.image_filesystem == "harddisk:"
    with pytest.raises(DriverCapabilityError):
        driver.upgrade_install_add_command(PATH)
    with pytest.raises(DriverCapabilityError):
        driver.upgrade_activate_commands(PATH, issu=True)


def test_every_show_command_is_allowed() -> None:
    commands = [
        driver.show_version_command(),
        driver.upgrade_redundancy_show_command(),
        driver.upgrade_module_show_command(),
        driver.upgrade_install_status_show_command(),
        *driver.upgrade_install_state_show_commands(),
        *driver.upgrade_storage_commands(),
        f"show md5 file harddisk:/{ISO}",
        f"show install upgrade-matrix iso harddisk:/{ISO}",
        "show install log detail",
        "show install history last transaction verbose",
        "show hw-module fpd",
    ]
    assert [command for command in commands if not driver.show_commands.allows(command)] == []
    for command in ("install replace x.iso", "install commit", "show install"):
        assert not driver.show_commands.allows(command)


# ── Releases and labels ──────────────────────────────────────────────────────


def test_running_release_is_compared_whole() -> None:
    assert driver.upgrade_running_version(_version("7.11.21")) == "7.11.21"
    assert not driver.upgrade_on_target("asr9k-mini-x64-7.11.2.iso", _version("7.11.21"))
    assert driver.upgrade_running_version("Cisco IOS XE Software, Version 17.9.4") is None
    assert driver.upgrade_running_version("") is None


def test_golden_iso_needs_the_same_label() -> None:
    name = "8000-golden-x86_64-24.1.2-1337.iso"
    assert driver.upgrade_on_target(name, _version(label="24.1.2-1337"))
    assert not driver.upgrade_on_target(name, _version(label="24.1.2-1200"))
    assert not driver.upgrade_on_target(name, _version().replace(" Label        : 24.1.2\n", ""))
    assert driver.upgrade_on_target("8000-x64-24.1.2.iso", _version(label="24.1.2-1200"))


def test_release_refusals() -> None:
    assert driver.upgrade_release_problem("24.1.2", "24.4.2") == ""
    assert "too old" in driver.upgrade_release_problem("6.4.2", "7.5.2")
    assert "could not be read" in driver.upgrade_release_problem(None, "7.5.2")
    assert "ISSU" in driver.upgrade_release_problem("24.1.2", "24.4.2", issu=True)


@pytest.mark.parametrize(
    ("running", "target", "model", "committed", "rollback"),
    [
        ("24.1.2", "24.4.2", "8201", False, "returns to the old release"),
        ("24.4.2", "25.2.1", "8201", True, "Already committed"),
        ("25.2.1", "25.3.1", "8201", False, "may not return"),
        ("25.2.1", "25.4.1", None, False, "may not return"),
        ("25.4.1", "26.1.1", "8201", False, "Do not reload"),
        ("26.1.1", "25.4.1", "8201", False, "Do not reload"),
        ("25.3.1", "25.2.1", "8201", True, "Already committed"),
        ("24.4.2", "24.1.2", "", True, "Already committed"),
        ("24.4.2", "25.2.1", "ASR-9006", False, "may not return"),
    ],
)
def test_self_commit_and_rollback_text(running, target, model, committed: bool, rollback: str) -> None:
    verdict = driver.upgrade_self_commit(running, target, model)
    assert bool(verdict.case) is committed
    assert rollback in driver.upgrade_reload_rollback_text(running, target, model)
    assert bool(verdict.note) is bool(model and model.startswith("ASR"))


def test_advice_for_a_router_that_does_not_return() -> None:
    assert driver.upgrade_no_return_advice("24.1.2", "24.4.2") == ""
    assert "console" in driver.upgrade_no_return_advice("24.4.2", "25.2.1")
    assert "console" in driver.upgrade_no_return_advice("25.2.1", "24.4.2")


def test_downgrade_across_encryption_warns_of_the_erased_disk() -> None:
    text = " ".join(driver.upgrade_release_warnings("25.2.1", "24.4.2", ISO, "8201"))
    assert "Type 6" in text and "erases harddisk:" in text
    assert driver.upgrade_release_warnings("24.1.2", "24.4.2", ISO, "8201") == []
    assert "golden ISO" in driver.upgrade_release_warnings("7.5.2", "7.11.2", "asr9k-mini-x64-7.11.2.iso")[0]


# ── Storage, checksum, health and install state ──────────────────────────────


def _room(media: str, size: int = 2 * 1024**3) -> str:
    return driver.upgrade_storage_problem({"show media": media}, driver.upgrade_storage_needed(size))


def test_full_flash_is_refused() -> None:
    assert _room(_media()) == ""
    assert "93% used" in _room(_media(rootfs=93))
    assert "rootfs: has" in _room(_media(rootfs_free="3G"))
    assert "harddisk: has" in _room(_media(disk_free="2.5G"))
    assert "Remove old .iso" in _room(_media(disk_free="100M"))


def test_unreadable_media_warns_and_is_not_refused() -> None:
    for reply in (REFUSED, "", STAMP):
        assert _room(reply) == ""
        assert "could not be read" in driver.upgrade_storage_warning({"show media": reply})
    assert driver.upgrade_storage_warning({"show media": _media()}) == ""


def test_checksum_is_the_line_under_the_timestamp() -> None:
    assert driver.parse_checksum(f"{STAMP}{MD5.upper()}\n") == MD5
    assert driver.parse_checksum(f"{STAMP}{REFUSED}") is None


def test_redundancy_and_nodes() -> None:
    ready = driver.parse_redundancy_state(_redundancy())
    assert ready["redundant"] and ready["standby_hot"] and ready["nsr_ready"]
    waiting = driver.parse_redundancy_state(_redundancy("Node Not Ready"))
    assert waiting["redundant"] and not waiting["standby_hot"]
    single = driver.parse_redundancy_state(f"{STAMP}    0/RP0/CPU0     N/A\n")
    assert not single["redundant"]
    modules = driver.parse_module_state(_platform("IN RESET"))["modules"]
    assert [m["status"] for m in modules] == ["ok", "IN RESET", "ok"]
    assert [m["role"] for m in modules] == ["active", "standby", None]
    assert driver.parse_module_state(REFUSED) == {}


def test_install_request_and_state() -> None:
    status = driver.parse_install_status
    assert status(f"{STAMP}User request: install replace\nState: In progress since 00:00\n") == "running"
    assert status(f"{STAMP}The install operation 6 is 30% complete\n") == "running"
    assert status(f"{STAMP}State: Failure since 00:00\n") == "failed"
    assert status(f"{STAMP}No install operation in progress\n") == ""
    assert status(REFUSED) == ""

    read = driver.parse_install_state_replies
    same = read(_state(OLD, OLD))
    assert same["committed"] == [OLD] and same["uncommitted"] == []
    open_install = read(_state(TARGET, OLD))
    assert open_install["committed"] == [OLD] and open_install["uncommitted"] == [TARGET]
    assert read({**_state(OLD, OLD), "show install committed summary": REFUSED}) == {}


@pytest.mark.parametrize(
    "output",
    [
        "Do you want to continue? [yes/no]:",
        "Please confirm the operation [y/n]\n",
        "Destination filename?",
    ],
)
def test_unexpected_prompt_is_never_answered(output: str) -> None:
    asked = driver.upgrade_activate_prompt(output)
    assert asked is not None and asked.answer == "" and "does not answer" in asked.reason


def test_ordinary_output_is_no_question_or_failure() -> None:
    output = f"{STAMP}Install replace operation 6 has started\n"
    assert driver.upgrade_activate_prompt(output) is None
    assert driver.upgrade_activate_failure(output) == ""
    assert driver.upgrade_activate_failure(REFUSED).startswith("%")


# ── A campaign ───────────────────────────────────────────────────────────────


class _Router:
    def __init__(self) -> None:
        self.replies: dict[str, str] = {
            "show version": _version(),
            "show media": _media(),
            "show platform": _platform(),
            "show redundancy summary": _redundancy(),
            "show install request": f"{STAMP}No install operation in progress\n",
            "show running-config": "hostname lab-xr-01\n",
            CHECKSUM: f"{STAMP}{MD5}\n",
            f"dir harddisk:{ISO}": f"{STAMP}Directory of harddisk:\n  12 -rw-r--r-- {len(IMAGE)} {ISO}\n",
            **_state(OLD, OLD),
        }
        self.commands: list[str] = []
        self.written: list[str] = []
        self.install_output = f"{STAMP}Install replace operation 6 has started\n{PROMPT}#"
        self.after_reload: dict[str, str] = {"show version": _version(TARGET), **_state(TARGET, OLD)}
        self.after_commit = _state(TARGET, TARGET)
        self.down = False
        self.unread: list[str] = []
        self.base_prompt = PROMPT
        # What `show install request` says while the install runs; the
        # session drops when nothing is left.
        self.requests: list[str] | None = None
        self.during_install = [f"{STAMP}State: In progress since 00:00\n"]
        self.alive = True

    def login(self, **_params) -> _Router:
        self.alive, self.requests = True, None
        if self.down:
            self.down = False
            self.replies.update(self.after_reload)
        return self

    def enable(self) -> None:
        return None

    def is_alive(self) -> bool:
        return self.alive

    def disconnect(self) -> None:
        return None

    def write_channel(self, text: str) -> None:
        self.written.append(text)
        self.commands.append(text.strip())
        self.unread = [self.install_output]
        self.requests = list(self.during_install)

    def read_channel(self) -> str:
        return self.unread.pop(0) if self.unread else ""

    def send_command(self, command: str, **_kwargs) -> str:
        self.commands.append(command)
        if command == "show install request" and self.requests is not None:
            self.alive = bool(self.requests)
            if not self.alive:
                raise OSError("Socket is closed")
            return self.requests.pop(0)
        if command == "install commit":
            self.replies.update(self.after_commit)
            return f"{STAMP}Install commit operation has started\n"
        return self.replies.get(command, REFUSED)


class _Run:
    def __init__(self) -> None:
        self.router = _Router()
        self.row: dict = {"id": 5, "host_id": 7, "ip_address": IP, "hostname": "lab-xr-01"}
        self.log: list[tuple[str, str]] = []
        self.went_down = True
        self.down_windows: list[int] = []
        # The states stored before and read after the reload.
        self.before: dict | None = {}
        self.after: dict = {}
        self.audits: list[tuple[str, str]] = []

    async def phase(self, phase: str, **options) -> None:
        login = {"username": "lab", "password": "lab"}
        options = {"dest_path": "flash:", "retries": 1, **options}
        if phase == "commit":
            reason = options.pop("reason", None)
            await upgrades._device_commit(1, dict(self.row), login, options, override_reason=reason, user="lab-admin")
        else:
            step = {
                "prestage": upgrades._device_prestage,
                "transfer": upgrades._device_transfer,
                "activate": upgrades._device_activate,
                "verify": upgrades._device_verify,
            }[phase]
            await step(1, dict(self.row), login, [("8201", ISO)], options)
        await asyncio.sleep(0)

    def logged(self, level: str, text: str) -> bool:
        return any(lvl == level and text in message for lvl, message in self.log)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path) -> _Run:
    run = _Run()
    image = tmp_path / ISO
    image.write_bytes(IMAGE)

    async def update(_dev_id, **fields):
        run.row.update(fields)

    async def host(_host_id):
        return {"id": 7, "device_type": "cisco_xr"}

    async def emit(_campaign_id, _device_id, level, message, host=""):
        run.log.append((level, message))

    async def quiet(*_args, **_kwargs):
        return None

    async def store(*_args, **_kwargs):
        return SimpleNamespace(backup_id=1)

    async def stored_row(_dev_id):
        return dict(run.row)

    async def capture(_dev_id, phase, *_args, **_kwargs):
        run.router.commands.append(f"({phase} snapshot)")
        return {"capture_id": 1, "status": "ok", "error": "", "state": run.before if phase == "before" else run.after}

    async def audit(_category, action, *, detail="", **_kwargs):
        run.audits.append((action, detail))

    async def before_state(_dev_id):
        return run.before

    async def went_down(*_args, **kwargs):
        run.down_windows.append(kwargs["timeout"])
        run.router.down = run.went_down
        return run.went_down

    async def no_wait(_seconds, *_args, sleep=asyncio.sleep):
        await sleep(0)

    monkeypatch.setattr(db, "get_upgrade_device", stored_row)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(db, "delete_upgrade_state_capture", quiet)
    monkeypatch.setattr(db, "get_host", host)
    monkeypatch.setattr(upgrades, "_audit", audit)
    monkeypatch.setattr(upgrades, "capture_for_upgrade", capture)
    monkeypatch.setattr(upgrades, "_wait_for_down", went_down)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", quiet)
    monkeypatch.setattr(upgrades, "_share_running_version", quiet)
    monkeypatch.setattr(upgrades, "store_device_config", store)
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(image) if name == ISO else None)
    monkeypatch.setattr(upgrades, "ConnectHandler", run.router.login)
    monkeypatch.setattr(upgrades.asyncio, "sleep", no_wait)
    return run


def _nothing_installed(run: _Run) -> None:
    assert not run.router.written
    assert not any(command.startswith(("install ", "write ")) for command in run.router.commands)


@pytest.mark.asyncio
async def test_transfer_of_an_image_already_there(run: _Run) -> None:
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert CHECKSUM in run.router.commands and "show media" in run.router.commands
    assert not any(command.startswith("verify ") for command in run.router.commands)
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_transfer_of_an_image_already_there_needs_no_room_for_a_copy(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1 GB free: the margin, but not the image on top of it.
    run.router.replies["show media"] = _media(disk_free="1.0G")
    monkeypatch.setattr(upgrades, "file_transfer", lambda *_args, **_kwargs: pytest.fail("copied"))
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert CHECKSUM in run.router.commands and "show media" in run.router.commands
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_transfer_to_a_full_flash_copies_nothing(run: _Run, monkeypatch: pytest.MonkeyPatch) -> None:
    run.router.replies["show media"] = _media(rootfs=97)
    del run.router.replies[f"dir harddisk:{ISO}"]
    monkeypatch.setattr(upgrades, "file_transfer", lambda *_args, **_kwargs: pytest.fail("copied"))
    await run.phase("transfer")
    assert run.row["transfer_status"] == "failed"
    assert "97% used" in run.row["error_message"]


@pytest.mark.asyncio
async def test_activate_installs_waits_for_the_reload_and_commits(run: _Run) -> None:
    await run.phase("activate")
    assert run.row["activate_status"] == "completed", run.log
    assert run.router.written == [f"{INSTALL}\n"]
    assert run.down_windows == [3600]
    assert "install commit" in run.router.commands
    assert not any(command.startswith("write ") for command in run.router.commands)


@pytest.mark.asyncio
async def test_hold_before_commit_holds_the_open_install(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    assert run.row["phase"] == "awaiting_commit", run.log
    assert run.row.get("commit_deadline") is None
    assert "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_a_question_at_the_install_fails_the_device_unanswered(run: _Run) -> None:
    run.router.install_output = "Proceed with the install? [yes/no]:"
    await run.phase("activate")
    assert run.row["activate_status"] == "failed"
    assert "does not answer" in run.row["error_message"], run.log
    assert run.router.written == [f"{INSTALL}\n"]


@pytest.mark.asyncio
async def test_a_router_that_never_goes_offline_is_not_called_upgraded(run: _Run) -> None:
    run.went_down = False
    await run.phase("activate")
    assert run.row["activate_status"] == "failed"
    assert "show install request" in run.row["error_message"]


@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ({"show install request": f"{STAMP}State: In progress\n"}, "already running"),
        (_state(TARGET, OLD), "not committed"),
        ({"show platform": _platform("IN RESET")}, "IN RESET"),
        ({CHECKSUM: f"{STAMP}{'0' * 32}\n"}, "MD5 mismatch"),
    ],
)
@pytest.mark.asyncio
async def test_refused_before_the_install(run: _Run, replies: dict[str, str], reason: str) -> None:
    run.router.replies.update(replies)
    await run.phase("activate")
    assert run.row["activate_status"] == "failed", run.log
    assert reason in run.row["error_message"]
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_an_upgrade_that_commits_itself_cannot_be_held(run: _Run) -> None:
    run.router.replies.update({"show version": _version("25.2.1"), **_state("25.2.1", "25.2.1")})
    await run.phase("activate", hold_before_commit=True)
    assert "commits itself and cannot be held" in run.row["error_message"], run.log
    _nothing_installed(run)

    run.log.clear()
    run.router.after_reload = {"show version": _version(TARGET), **_state(TARGET, TARGET)}
    await run.phase("activate")
    assert run.logged("warn", "commits itself"), run.log
    assert run.router.written == [f"{INSTALL}\n"]


@pytest.mark.asyncio
async def test_prestage_changes_nothing_on_the_router(run: _Run) -> None:
    await run.phase("prestage")
    assert run.row["prestage_status"] == "completed", run.log
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_transfer_copies_to_harddisk_and_warns_of_unread_space(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = run.router.replies.pop(f"dir harddisk:{ISO}")
    run.router.replies["show media"] = REFUSED
    targets: list[str] = []

    def copy(_session, **call) -> None:
        targets.append(call["file_system"])
        run.router.replies[f"dir harddisk:{ISO}"] = listing

    monkeypatch.setattr(upgrades, "file_transfer", copy)
    await run.phase("transfer")
    assert run.row["transfer_status"] == "completed", run.log
    assert targets == ["harddisk:"]
    assert run.logged("warn", "could not be read"), run.log
    _nothing_installed(run)


@pytest.mark.asyncio
async def test_activate_run_again_after_a_restart_installs_nothing(run: _Run) -> None:
    run.router.replies.update(run.router.after_reload)
    await run.phase("activate", hold_before_commit=True)
    assert run.row["phase"] == "awaiting_commit", run.log
    assert not run.router.written and "install commit" not in run.router.commands


@pytest.mark.asyncio
async def test_commit_of_a_held_router(run: _Run) -> None:
    await run.phase("activate", hold_before_commit=True)
    await run.phase("commit", hold_before_commit=True)
    assert "install commit" in run.router.commands, run.log
    assert run.row["activate_status"] == "completed", run.log
    assert run.router.written == [f"{INSTALL}\n"]
