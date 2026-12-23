"""Prestage and Transfer of an upgrade campaign on Cisco NX-OS, through the
shared flow and a fake switch. All switch output is invented."""

from __future__ import annotations

import hashlib

import pytest
import routes.database as db
from netcontrol.routes import upgrades

IMAGE = "nxos64-cs.10.6.2.F.bin"
PATH = f"bootflash:{IMAGE}"
CONTENT = b"nx-os image" * 100
SIZE = len(CONTENT)
MD5 = hashlib.md5(CONTENT, usedforsecurity=False).hexdigest()
IP = "192.0.2.10"

SAVE = "copy running-config startup-config"
COMPATIBILITY = f"show incompatibility-all nxos {PATH}"
IMPACT = f"show install all impact nxos {PATH}"
CHECKSUM = f"show file {PATH} md5sum"
STANDBY_DIR = "dir bootflash://sup-standby/"

SINGLE = "Mod Ports             Module-Type                      Model           Status\n" + (
    "--- ----- ------------------------------------- --------------------- ---------\n"
    "1    54   48x25G + 6x100G Ethernet Module       N9K-C93180YC-FX       active *\n"
)
CHASSIS = "Mod Ports             Module-Type                      Model           Status\n" + (
    "--- ----- ------------------------------------- --------------------- ---------\n"
    "1    36   36x100G Ethernet Module               N9K-X9736C-FX         {card}\n"
    "27   0    Supervisor Module                     N9K-SUP-B+            active *\n"
    "28   0    Supervisor Module                     N9K-SUP-B+            {standby}\n"
)


def _redundancy(state: str) -> str:
    return (
        "Redundancy mode\n---------------\n      administrative:   HA\n         operational:   HA\n\n"
        "This supervisor (sup-1)\n-----------------------\n    Redundancy state:   Active\n\n"
        "Other supervisor (sup-2)\n------------------------\n    Redundancy state:   Standby\n"
        f"    Supervisor state:   {state}\n"
    )


def _impact(row: str = "1       yes      disruptive         reset  default upgrade is not hitless") -> str:
    return (
        "Compatibility check is done:\nModule  bootable          Impact  Install-type  Reason\n"
        f"------  --------  --------------  ------------  ------\n     {row}\n"
    )


class Switch:
    """The switch itself: what is on its bootflash and what it answers.
    Sessions to it come and go. A reply that is an exception is raised."""

    def __init__(self) -> None:
        self.version = "10.5(4)"
        self.files: dict[str, bytes] = {}
        self.standby_files: dict[str, bytes] = {}
        self.free = SIZE * 10
        self.commands: list[str] = []
        self.copies: list[dict] = []
        self.drop_copy_after: int | None = None
        self.corrupt = False
        self.sessions: list[Session] = []
        self.replies: dict[str, str | Exception] = {
            "show module": SINGLE,
            "show system redundancy status": "",
            "show system resources": (
                "CPU states  :   5.00% user,   2.50% kernel,   92.50% idle\n"
                "Memory usage:   24000000K total,   9000000K used,   15000000K free\n"
            ),
            "show environment": "",
            "show configuration session summary": "There are no active configuration sessions\n",
            "show install all status": "There is no on-going installation...\n",
            "show running-config": "hostname lab-nx-01\n",
            "show running-config all": "hostname lab-nx-01\nno shutdown\n",
            SAVE: "[########################################] 100%\nCopy complete.\n",
            "show feature": "Feature Name          Instance  State\nscpServer             1         enabled\n",
            COMPATIBILITY: "Checking incompatible configuration(s):\n---------\nNo incompatible configurations\n",
            IMPACT: _impact(),
        }

    def listing(self, files: dict[str, bytes], name: str = "") -> str:
        if name and name not in files:
            return "No such file or directory\n"
        rows = [f"  {len(files[f])}    Dec 21 10:00:00 2026  {f}\n" for f in files if name in ("", f)]
        return "".join(rows) + f"\nUsage for bootflash://sup-local\n  1000 bytes used\n {self.free} bytes free\n"

    def answer(self, command: str) -> str:
        self.commands.append(command)
        reply = self.replies.get(command)
        if isinstance(reply, Exception):
            raise reply
        if reply is not None:
            return reply
        if command == "show version":
            return (
                "Cisco Nexus Operating System (NX-OS) Software\nSoftware\n"
                f"  NXOS: version {self.version}\nHardware\n  cisco Nexus9000 C93180YC-FX Chassis\n"
            )
        if command == STANDBY_DIR:
            return self.listing(self.standby_files)
        if command.startswith("dir bootflash:"):
            return self.listing(self.files, command.removeprefix("dir bootflash:"))
        if command == CHECKSUM:
            return hashlib.md5(self.files[IMAGE], usedforsecurity=False).hexdigest() + "\n"
        return "                       ^\n% Invalid command at '^' marker.\n"


class Session:
    def __init__(self, switch: Switch) -> None:
        self.switch = switch
        self.closed = False
        switch.sessions.append(self)

    def send_command(self, command: str, **_: object) -> str:
        if self.closed:
            raise OSError("Socket is closed")
        return self.switch.answer(command)

    def disconnect(self) -> None:
        self.closed = True


class Run:
    """The campaign device's row and log after a phase."""

    def __init__(self) -> None:
        self.device: dict = {}
        self.log: list[tuple[str, str]] = []
        self.progress: list[dict] = []
        self.on_target: list[str] = []
        self.stored: list[tuple] = []

    def says(self, text: str, level: str | None = None) -> bool:
        return any(text in message and level in (None, lvl) for lvl, message in self.log)


@pytest.fixture
def switch() -> Switch:
    return Switch()


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path, switch: Switch) -> Run:
    record = Run()
    local = tmp_path / IMAGE
    local.write_bytes(CONTENT)

    async def update(_dev_id, **fields):
        record.device.update(fields)

    async def emit(_campaign_id, _dev_id, level, message, host=""):
        record.log.append((level, message))

    async def nothing(*_args, **_kwargs):
        return None

    async def broadcast(_campaign_id, event):
        record.progress.append(event)

    async def device_type(_dev):
        return "cisco_nxos"

    async def connect(*_args, **_kwargs):
        return Session(switch)

    async def on_target(_campaign_id, _dev_id, version):
        record.on_target.append(version)

    async def store(host_id, config, config_full, **_kwargs):
        record.stored.append((host_id, config, config_full))

    def file_transfer(conn, *, source_file, dest_file, file_system, progress4, **_kwargs):
        switch.copies.append({"file": dest_file, "file_system": file_system})
        content = CONTENT[: switch.drop_copy_after]
        progress4(dest_file, SIZE, len(content))
        switch.files[dest_file] = b"X" * SIZE if switch.corrupt else content
        if switch.drop_copy_after is not None:
            conn.closed = True
            raise OSError("Socket is closed")

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_emit_device_status", nothing)
    monkeypatch.setattr(upgrades, "_broadcast_upgrade_event", broadcast)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_mark_device_on_target_version", on_target)
    monkeypatch.setattr(upgrades, "store_device_config", store)
    monkeypatch.setattr(upgrades, "file_transfer", file_transfer, raising=False)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: str(local))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    return record


DEVICE = {"id": 5, "ip_address": IP, "hostname": "lab-nx-01", "host_id": 7}


async def _prestage(options: dict | None = None) -> None:
    await upgrades._device_prestage(1, DEVICE, {}, [("C93180", IMAGE)], options or {})


async def _transfer(options: dict | None = None, **device) -> None:
    await upgrades._device_transfer(1, {**DEVICE, "target_image": IMAGE, **device}, {}, [], options or {})


def _nothing_risky(switch: Switch) -> None:
    """Whatever happened, neither step installs, removes or configures."""
    allowed = ("show ", "dir ", SAVE)
    assert [c for c in switch.commands if not c.startswith(allowed)] == []
    assert all(session.closed for session in switch.sessions)


def _refused(run: Run, switch: Switch, reason: str) -> None:
    assert run.device["transfer_status"] == "failed"
    assert reason in run.device["error_message"]
    assert switch.copies == []
    assert IMPACT not in switch.commands
    _nothing_risky(switch)


# ── Prestage ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prestage_checks_backs_up_and_saves(run: Run, switch: Switch) -> None:
    await _prestage()
    assert run.device["prestage_status"] == "completed"
    assert run.device["health_status"] == "passed"
    assert (run.device["current_version"], run.device["target_image"]) == ("10.5(4)", IMAGE)
    assert run.stored == [(7, "hostname lab-nx-01\n", "hostname lab-nx-01\nno shutdown\n")]
    for command in ("show module", "show system resources", "show configuration session summary"):
        assert switch.commands.index(command) < switch.commands.index("show running-config")
    assert switch.commands[-1] == SAVE
    # None of the IOS-XE commands of these steps.
    assert not {"write memory", "install remove inactive", "show switch", "show platform resources"} & set(
        switch.commands
    )
    _nothing_risky(switch)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ({"show module": CHASSIS.format(card="failure", standby="ha-standby")}, "Slot 1 (N9K-X9736C-FX) is failure"),
        ({"show module": CHASSIS.format(card="ok", standby="powered-dn")}, "none is in the standby role"),
        ({"show system redundancy status": _redundancy("Initializing")}, "Initializing"),
        ({"show module": ""}, "show module reply not recognised"),
        ({"show system redundancy status": OSError("Socket is closed")}, "Redundancy check failed"),
        (
            {"show system resources": "CPU states  :   90.00% user,   5.00% kernel,   5.00% idle\n"},
            "CPU 95.0% (critical)",
        ),
    ],
)
async def test_prestage_stops_on_an_unhealthy_switch(run: Run, switch: Switch, replies: dict, reason: str) -> None:
    switch.replies.update(replies)
    await _prestage()
    assert run.device["prestage_status"] == "failed"
    assert run.says(reason, "error")
    assert SAVE not in switch.commands
    _nothing_risky(switch)


@pytest.mark.asyncio
async def test_prestage_passes_a_healthy_two_supervisor_chassis(run: Run, switch: Switch) -> None:
    switch.replies["show module"] = CHASSIS.format(card="ok", standby="ha-standby")
    switch.replies["show system redundancy status"] = _redundancy("HA standby")
    await _prestage()
    assert run.device["prestage_status"] == "completed"


@pytest.mark.asyncio
async def test_prestage_with_issu_does_not_ask_a_fixed_switch_for_a_standby(run: Run, switch: Switch) -> None:
    await _prestage({"issu": True})
    assert run.device["prestage_status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "reply", "reason"),
    [
        ("show configuration session summary", "Name     Owner\nlab-s1   admin\n", "configuration session is open"),
        ("show install all status", "There is an on-going installation...\n", "already running"),
        ("show version", "Cisco IOS XE Software, Version 17.12.04\n", "does not show a Cisco NX-OS release"),
        (SAVE, "Configuration update aborted: request was aborted\n", "was not saved"),
        (SAVE, OSError("Socket is closed"), "Socket is closed"),
    ],
)
async def test_prestage_failures_no_option_skips(run: Run, switch: Switch, command, reply, reason) -> None:
    switch.replies[command] = reply
    await _prestage({"skip_health_check": True})
    assert run.device["prestage_status"] == "failed"
    assert reason in run.device["error_message"]
    _nothing_risky(switch)


# ── Transfer ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, {"dest_path": "flash:"}, {"dest_path": "bootflash:"}])
async def test_transfer_copies_checks_and_asks_the_switch(run: Run, switch: Switch, options: dict) -> None:
    await _transfer(options)
    assert run.device["transfer_status"] == "completed"
    assert run.device["error_message"] == ""
    assert switch.copies == [{"file": IMAGE, "file_system": "bootflash:"}]
    order = [
        switch.commands.index(c) for c in ("dir bootflash:", "show feature", CHECKSUM, SAVE, COMPATIBILITY, IMPACT)
    ]
    assert order == sorted(order)
    assert run.progress[-1]["type"] == "transfer_progress"
    assert run.progress[-1]["percent"] == 100.0
    # The operator can read the whole reply of the impact check.
    assert run.says(_impact().strip(), "info")
    assert run.says("module 1 disruptive", "success")
    _nothing_risky(switch)


@pytest.mark.asyncio
async def test_transfer_to_a_full_flash_is_refused(run: Run, switch: Switch) -> None:
    switch.free = SIZE
    await _transfer()
    _refused(run, switch, "Not enough free space on bootflash:")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dir_reply", "reason"),
    [
        (f" {SIZE} bytes free\n", "Not enough free space on bootflash://sup-standby/"),
        ("% Invalid command\n", "The free space on bootflash://sup-standby/ could not be read"),
        (OSError("Socket is closed"), "Socket is closed"),
    ],
)
async def test_the_standby_supervisor_needs_room_too(run: Run, switch: Switch, dir_reply, reason: str) -> None:
    # The redundancy reply is empty: the second supervisor is known from the modules.
    switch.replies["show module"] = CHASSIS.format(card="ok", standby="ha-standby")
    switch.replies[STANDBY_DIR] = dir_reply
    await _transfer()
    _refused(run, switch, reason)


@pytest.mark.asyncio
async def test_a_switch_that_cannot_say_how_many_supervisors_it_has_is_refused(run: Run, switch: Switch) -> None:
    switch.replies["show system redundancy status"] = OSError("timed out")
    switch.replies["show module"] = ""
    await _transfer()
    _refused(run, switch, "second supervisor could not be read")


@pytest.mark.asyncio
async def test_transfer_with_a_hash_mismatch_fails(run: Run, switch: Switch) -> None:
    switch.corrupt = True
    await _transfer()
    assert run.device["transfer_status"] == "failed"
    assert run.device["error_message"] == "MD5 mismatch after transfer"
    assert COMPATIBILITY not in switch.commands
    _nothing_risky(switch)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["", "% Permission denied\n", OSError("Socket is closed")])
async def test_an_unreadable_hash_is_not_a_match(run: Run, switch: Switch, reply) -> None:
    switch.replies[CHECKSUM] = reply
    await _transfer()
    assert run.device["transfer_status"] == "failed"
    assert "could not be checked" in run.device["error_message"]
    assert IMPACT not in switch.commands


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "reason"), [({}, "MD5 mismatch after transfer"), ({"skip_md5": True}, "Image size mismatch: 300 bytes")]
)
async def test_session_dropped_partway_leaves_a_partial_image_that_fails(
    run: Run, switch: Switch, options: dict, reason: str
) -> None:
    switch.drop_copy_after = 300
    await _transfer(options)
    assert len(switch.sessions) == 2, "the flash is read again on a new session"
    assert run.device["transfer_status"] == "failed"
    assert reason in run.device["error_message"]
    assert COMPATIBILITY not in switch.commands
    _nothing_risky(switch)


@pytest.mark.asyncio
async def test_session_dropped_after_the_last_byte_goes_on(run: Run, switch: Switch) -> None:
    switch.drop_copy_after = SIZE
    await _transfer()
    assert run.device["transfer_status"] == "completed"
    assert IMPACT in switch.commands
    _nothing_risky(switch)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [COMPATIBILITY, IMPACT])
async def test_session_dropped_during_the_image_checks_fails(run: Run, switch: Switch, command: str) -> None:
    switch.replies[command] = OSError("Socket is closed")
    await _transfer()
    assert run.device["transfer_status"] == "failed"
    assert "Socket is closed" in run.device["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, {"skip_md5": True}])
async def test_a_rerun_copies_over_a_partial_image(run: Run, switch: Switch, options: dict) -> None:
    """Plexus was restarted during the copy: the file there is cut short."""
    switch.files[IMAGE] = CONTENT[:300]
    await _transfer(options)
    assert len(switch.copies) == 1
    assert switch.files[IMAGE] == CONTENT
    assert run.device["transfer_status"] == "completed"


@pytest.mark.asyncio
async def test_a_rerun_keeps_a_good_image(run: Run, switch: Switch) -> None:
    """Room for a second copy and an SCP server are needed only for a copy."""
    switch.files[IMAGE] = CONTENT
    switch.standby_files[IMAGE] = CONTENT
    switch.free = SIZE // 5
    switch.replies["show module"] = CHASSIS.format(card="ok", standby="ha-standby")
    switch.replies["show feature"] = "Feature Name          Instance  State\nscpServer             1         disabled\n"
    await _transfer()
    assert switch.copies == []
    assert run.device["transfer_status"] == "completed"
    assert IMPACT in switch.commands


@pytest.mark.asyncio
async def test_scp_server_that_is_off_is_named_and_left_alone(run: Run, switch: Switch) -> None:
    switch.replies["show feature"] = "Feature Name          Instance  State\nscpServer             1         disabled\n"
    await _transfer()
    _refused(run, switch, "'feature scp-server'")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("image", "version", "options", "reason"),
    [
        ("cat9k_iosxe.17.15.05.SPA.bin", "10.5(4)", {}, "is not the name of an NX-OS image"),
        ("nxos64-s1.10.6.2.F.bin", "10.5(4)", {}, "does not fit the"),
        (IMAGE, "10.4(6)", {}, "go to 10.5(4)M first"),
        (IMAGE, "10.5(4)", {"dest_path": "usb1:"}, "on bootflash:"),
    ],
)
async def test_an_image_that_does_not_fit_is_not_copied(
    run: Run, switch: Switch, image, version, options, reason
) -> None:
    switch.version = version
    await _transfer(options, target_image=image)
    _refused(run, switch, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "reply", "reason"),
    [
        (COMPATIBILITY, "The following configurations are not compatible:\n1) Service : lab\n", "Service : lab"),
        (IMPACT, _impact("1        no             n/a           n/a  Incompatible image"), "cannot boot the image"),
        (IMPACT, "Pre-upgrade check failed. Return code 0x40930011\n", "Pre-upgrade check failed"),
        (IMPACT, "", "no compatibility table"),
    ],
)
async def test_an_image_the_switch_does_not_accept_fails(run: Run, switch: Switch, command, reply, reason) -> None:
    switch.replies[command] = reply
    await _transfer()
    assert run.device["transfer_status"] == "failed"
    assert reason in run.device["error_message"]
    assert run.says(reply.strip() or "(no reply)", "info")
    _nothing_risky(switch)


@pytest.mark.asyncio
async def test_a_disruptive_table_with_issu_on_is_a_warning(run: Run, switch: Switch) -> None:
    switch.replies[f"{IMPACT} non-disruptive"] = _impact()
    await _transfer({"issu": True})
    assert run.device["transfer_status"] == "completed"
    assert run.says("not non-disruptive", "warn")


@pytest.mark.asyncio
async def test_on_the_target_only_the_transfer_is_done(run: Run, switch: Switch) -> None:
    """The switch commits by itself, so its release does not say that the
    upgrade passed its comparison."""
    switch.version = "10.6(2)"
    await _transfer()
    assert run.device["transfer_status"] == "completed"
    assert run.on_target == []
    assert not {"activate_status", "verify_status"} & set(run.device)
    assert switch.copies == []


@pytest.mark.asyncio
async def test_a_release_that_only_starts_alike_is_not_the_target(run: Run, switch: Switch) -> None:
    switch.version = "10.6(2s)"
    await _transfer()
    assert len(switch.copies) == 1


# ── Check status, which sets the Transfer step again ────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "impact", "status", "text"),
    [
        (CONTENT, _impact(), "completed", ""),
        (CONTENT[:300], _impact(), "failed", "does not match the server copy"),
        (CONTENT, "", "failed", "no compatibility table"),
        (CONTENT, OSError("Socket is closed"), "completed", "Socket is closed"),
        (None, _impact(), "pending", ""),
    ],
)
async def test_check_status_reads_the_image_on_the_switch(run: Run, switch: Switch, content, impact, status, text):
    if content is not None:
        switch.files[IMAGE] = content
    switch.replies[IMPACT] = impact
    device = {**DEVICE, "target_image": IMAGE, "transfer_status": "completed"}
    await upgrades._device_verify_prestage(1, device, {}, [], {})
    assert run.device["transfer_status"] == status
    assert text in run.device["error_message"]
    assert switch.copies == []
    _nothing_risky(switch)


@pytest.mark.asyncio
async def test_check_status_on_the_target_leaves_the_later_steps(run: Run, switch: Switch) -> None:
    switch.version = "10.6(2)"
    await upgrades._device_verify_prestage(1, {**DEVICE, "target_image": IMAGE}, {}, [], {})
    assert run.device["transfer_status"] == "completed"
    assert run.on_target == []
