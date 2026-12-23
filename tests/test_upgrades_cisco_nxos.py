"""An upgrade campaign on Cisco NX-OS, through the shared flow and a fake
switch. All switch output is invented. The vPC pairs run on the real database:
their order has to survive a restart of Plexus."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import json

import pytest
import routes.database as db
from netcontrol.device_state import _area
from netcontrol.drivers.cisco_nxos import CiscoNXOSDriver
from netcontrol.routes import state_captures, upgrades
from routes.crypto import encrypt
from routes.db import session_locks

from mcp_helpers import admin_client, user_client
from test_device_state import NXOS_ITEMS, NXOS_OUTPUT
from test_upgrade_driver_cisco_nxos import EPLD_QUESTION, _epld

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


QUESTION = "Do you want to continue with the installation (y/n)?  [n] "
RELOADING = (
    "Install is in progress, please wait.\n[####################] 100% -- SUCCESS\n"
    "Finishing the upgrade, switch will reboot in 10 seconds.\n"
)
EPLD_RESULT = (
    "Proceeding to upgrade Modules.\nModule        Type  Upgrade-Result\n"
    "------  ------------------  --------------\n     1         SUP         {}\n\nEPLDs upgraded.\n"
)
UP = {"interfaces": _area("ok", items={"Eth1/1": "up", "Eth1/2": "up"})}
PORT_LOST = {"interfaces": _area("ok", items={"Eth1/1": "up", "Eth1/2": "down"})}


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
        # What ``install all`` does: the text up to its question, the text
        # after a go-ahead, the release it then runs (None: it stays up).
        self.asks = _impact() + "\n" + QUESTION
        self.goes_on = RELOADING
        self.boots: str | None = "10.6(2)"
        self.comes_back = True
        self.state = dict(UP)
        self.state_after = dict(UP)
        self.on_install = lambda: None
        # The EPLDs: the running version, the one the switch boots after
        # ``install epld``, and what that prints after its go-ahead.
        self.epld = "0x04"
        self.epld_boots = "0x5"
        self.epld_goes_on = EPLD_RESULT.format("Success") + "Reload in 10 seconds.\n"
        self.epld_asks: str | None = None
        self.on_epld = lambda: None
        self.replies: dict[str, str | Exception | list] = {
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
            "show boot": "Current Boot Variables:\n\nsup-1\nBoot POAP Disabled\n",
            COMPATIBILITY: "Checking incompatible configuration(s):\n---------\nNo incompatible configurations\n",
            IMPACT: _impact(),
        }

    def listing(self, files: dict[str, bytes], name: str = "") -> str:
        if name and name not in files:
            return "No such file or directory\n"
        rows = [f"  {len(files[f])}    Dec 21 10:00:00 2026  {f}\n" for f in files if name in ("", f)]
        return "".join(rows) + f"\nUsage for bootflash://sup-local\n  1000 bytes used\n {self.free} bytes free\n"

    def epld_table(self) -> str:
        return _epld(required="Yes" if int(self.epld, 16) < 5 else "No").replace("0x04", self.epld)

    def answer(self, command: str) -> str:
        self.commands.append(command)
        reply = self.replies.get(command)
        if isinstance(reply, list):  # one reply a time, the last one for good
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        if isinstance(reply, Exception):
            raise reply
        if reply is not None:
            return reply
        if command == "show version":
            return (
                "Cisco Nexus Operating System (NX-OS) Software\nSoftware\n"
                f"  NXOS: version {self.version}\nHardware\n  cisco Nexus9000 C93180YC-FX Chassis\n"
            )
        if command.startswith("show install all impact epld "):
            return self.epld_table()
        if command == "show version module 1 epld":
            return f"EPLD Device                     Version\n----\nMI FPGA                 {self.epld}\nIO FPGA                 0x9\n"
        if command.endswith(".img md5sum") and command.split(":")[1].split()[0] in self.files:
            return hashlib.md5(self.files[command.split(":")[1].split()[0]], usedforsecurity=False).hexdigest() + "\n"
        if command == STANDBY_DIR:
            return self.listing(self.standby_files)
        if command.startswith("dir bootflash:"):
            return self.listing(self.files, command.removeprefix("dir bootflash:"))
        if command == CHECKSUM and IMAGE in self.files:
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

    # ``install all`` runs on the channel: it asks, and may never return.
    base_prompt = "lab-nx-01"

    def write_channel(self, text: str) -> None:
        typed = text.strip()
        self.switch.commands.append(typed)
        if typed.startswith("install all"):
            self.pending = f"{typed}\n{self.switch.asks}"
        elif typed.startswith("install epld"):
            self.installs_epld = True
            asks = self.switch.epld_asks
            self.pending = f"{typed}\n" + (self.switch.epld_table() + EPLD_QUESTION if asks is None else asks)
        elif typed == "y" and self.installs_epld:
            self.switch.on_epld()
            self.pending = f"y\n{self.switch.epld_goes_on}"
            self.switch.epld = self.switch.epld_boots
            self.closes = True
        elif typed == "y":
            self.switch.on_install()
            self.pending = f"y\n{self.switch.goes_on}"
            if self.switch.boots:
                self.switch.version, self.switch.state = self.switch.boots, self.switch.state_after
                self.closes = True
        else:
            self.pending = f"{typed}\n{self.base_prompt}# "

    pending = ""
    closes = False
    installs_epld = False

    def read_channel(self) -> str:
        if self.closed:
            raise OSError("Socket is closed")
        text, self.pending = self.pending, ""
        if not text and self.closes:
            self.closed = True
        return text

    def is_alive(self) -> bool:
        return not self.closed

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
        self.captures: list[str] = []
        self.before: dict | None = None
        self.shared: list[str] = []

    def says(self, text: str, level: str | None = None) -> bool:
        return any(text in message and level in (None, lvl) for lvl, message in self.log)


def _no_waiting(monkeypatch: pytest.MonkeyPatch, connect) -> None:
    """The reload takes no time: the switch is gone, then it answers, unless
    it does not come back."""

    async def down(*_args, **_kwargs):
        return True

    async def back(ip, *_args, **_kwargs):
        session = await connect(ip)
        return session if session.switch.comes_back else None

    monkeypatch.setattr(upgrades, "_wait_for_down", down)
    monkeypatch.setattr(upgrades, "_wait_for_reboot", back)
    for name in (
        "ACTIVATE_REPLY_POLL_INTERVAL",
        "CHASSIS_HEALTH_CHECK_INTERVAL",
        "CHASSIS_HEALTH_WAIT",
        "REDUNDANT_CHASSIS_HEALTH_WAIT",
        "STATE_SETTLE_WAIT",
        "STATE_SETTLE_INTERVAL",
        "EPLD_PAIR_WAIT",
        "EPLD_PAIR_CHECK_INTERVAL",
    ):
        monkeypatch.setattr(upgrades, name, 0)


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

    async def capture(_dev_id, phase, conn, *_args, **_kwargs):
        record.captures.append(phase)
        state = conn.switch.state
        if phase == "before":
            record.before = state
        return {"capture_id": None, "status": "success" if state else "failed", "error": "no reply", "state": state}

    async def before_state(_dev_id):
        return record.before

    async def row(_dev_id):
        return {**DEVICE, **record.device}

    async def shared(_campaign_id, _dev_id, version):
        record.shared.append(version)

    monkeypatch.setattr(upgrades, "capture_for_upgrade", capture)
    monkeypatch.setattr(db, "get_upgrade_before_state", before_state)
    monkeypatch.setattr(db, "get_upgrade_device", row)
    monkeypatch.setattr(upgrades, "_share_running_version", shared)
    _no_waiting(monkeypatch, connect)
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
@pytest.mark.parametrize("before", ["completed", "failed", "pending"])
@pytest.mark.parametrize("command", [CHECKSUM, COMPATIBILITY, IMPACT])
async def test_check_status_that_loses_the_switch_during_the_image_checks_fails(
    run: Run, switch: Switch, command: str, before: str
) -> None:
    """Without the switch's answer the image is not ready, whatever Transfer said before."""
    switch.files[IMAGE] = CONTENT
    answer = switch.replies.get(command)
    switch.replies[command] = OSError("Socket is closed")
    device = {**DEVICE, "target_image": IMAGE, "transfer_status": before}
    await upgrades._device_verify_prestage(1, device, {}, [], {})
    assert run.device["transfer_status"] == "failed"
    assert "Socket is closed" in run.device["error_message"]
    assert "completed_at" not in run.device
    assert not run.says("ready to activate", "success")
    assert all(session.closed for session in switch.sessions)

    # Checking again once the switch answers is enough: nothing is copied.
    if answer is None:
        del switch.replies[command]
    else:
        switch.replies[command] = answer
    await upgrades._device_verify_prestage(1, {**device, **run.device}, {}, [], {})
    assert (run.device["transfer_status"], run.device["error_message"]) == ("completed", "")
    assert switch.copies == []
    _nothing_risky(switch)


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["completed", "failed", "pending"])
async def test_check_status_that_cannot_connect_keeps_the_transfer_step(
    run: Run, switch: Switch, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    async def refuse(*args, **kwargs):
        raise OSError("No route to host")

    monkeypatch.setattr(upgrades, "_connect_device", refuse)
    device = {**DEVICE, "target_image": IMAGE, "transfer_status": before}
    await upgrades._device_verify_prestage(1, device, {}, [], {})
    assert run.device["transfer_status"] == before
    assert "No route to host" in run.device["error_message"]


@pytest.mark.asyncio
async def test_check_status_on_the_target_leaves_the_later_steps(run: Run, switch: Switch) -> None:
    switch.version = "10.6(2)"
    await upgrades._device_verify_prestage(1, {**DEVICE, "target_image": IMAGE}, {}, [], {})
    assert run.device["transfer_status"] == "completed"
    assert run.on_target == []


# ── Activate, Verify and Commit ─────────────────────────────────────────────

INSTALL = f"install all nxos {PATH}"


async def _activate(switch: Switch, options: dict | None = None, **device) -> None:
    switch.files.setdefault(IMAGE, CONTENT)
    dev = {**DEVICE, "target_image": IMAGE, **device}
    await upgrades._device_activate(1, dev, {}, [], {"check_interval": 0, **(options or {})})


async def _verify(options: dict | None = None) -> None:
    await upgrades._device_verify(1, {**DEVICE, "target_image": IMAGE}, {}, [], options or {})


def _installs(switch: Switch) -> list[str]:
    return [c for c in switch.commands if c.startswith("install ")]


def _verified(run: Run) -> bool:
    return run.device.get("verify_status") == "completed" or bool(run.shared)


def _not_started(run: Run, switch: Switch, reason: str) -> None:
    assert run.device["activate_status"] == "failed"
    assert reason in run.device["error_message"]
    assert "y" not in switch.commands
    assert not _verified(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [False, True])
async def test_activate_upgrades_compares_and_verifies(run: Run, switch: Switch, hold: bool) -> None:
    """NX-OS commits by itself, so Hold before commit only says so."""
    await _activate(switch, {"hold_before_commit": hold})
    assert (run.device["activate_status"], run.device["verify_status"]) == ("completed", "completed")
    assert (run.device["state_verdict"], run.device["current_version"]) == ("passed", "10.6(2)")
    assert run.shared == ["10.6(2)"]
    assert run.captures == ["before", "after"]
    # Every gate, then the save, then the install with one go-ahead.
    order = [switch.commands.index(c) for c in (CHECKSUM, "show module", IMPACT, SAVE, INSTALL, "y")]
    assert order == sorted(order)
    assert switch.commands.count("y") == 1
    assert _installs(switch) == [INSTALL]
    assert run.says("there is nothing to hold", "warn") is hold
    assert run.device["phase"] == "completed"
    # None of the IOS-XE commands of these steps.
    assert not {"show switch", "write memory", "show install summary", "install commit"} & set(switch.commands)
    assert all(session.closed for session in switch.sessions)


@pytest.mark.asyncio
async def test_a_switch_that_does_not_come_back_fails(run: Run, switch: Switch) -> None:
    switch.comes_back = False
    await _activate(switch)
    assert (run.device["activate_status"], run.device["verify_status"]) == ("failed", "failed")
    assert "Switch unreachable after reboot" in run.device["error_message"]
    assert run.captures == ["before"]
    assert not _verified(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["10.5(4)", "10.6(2s)"])
async def test_a_wrong_version_after_the_reboot_fails(run: Run, switch: Switch, version: str) -> None:
    switch.boots = version
    switch.replies["show install all failure-reason"] = "Service lab-svc refused the upgrade\n"
    await _activate(switch)
    assert (run.device["activate_status"], run.device["verify_status"]) == ("failed", "failed")
    assert f"Version mismatch: {version}" in run.device["error_message"]
    assert "lab-svc refused" in run.device["error_message"]
    assert run.captures == ["before"]
    assert not _verified(run)


@pytest.mark.asyncio
async def test_a_failed_comparison_stays_failed_until_it_passes(run: Run, switch: Switch) -> None:
    """The release alone never makes the device verified: not on another
    Activate, not on Verify, not on Check status."""
    switch.state_after = PORT_LOST
    await _activate(switch)
    for step in ("activate again", "verify", "check status"):
        assert (run.device["activate_status"], run.device["verify_status"]) == ("failed", "failed"), step
        assert run.device["state_verdict"] == "failed"
        assert "Eth1/2" in run.device["error_message"] or step == "check status"
        assert not _verified(run)
        if step == "activate again":
            await _activate(switch)
        elif step == "verify":
            await _verify()
        else:
            await upgrades._device_verify_prestage(1, {**DEVICE, "target_image": IMAGE}, {}, [], {})
            assert run.device["verify_status"] == "failed" and not _verified(run)
    assert _installs(switch) == [INSTALL], "nothing is installed twice"

    switch.state = dict(UP)
    await _verify()
    assert (run.device["verify_status"], run.device["state_verdict"]) == ("completed", "passed")
    assert run.captures.count("before") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["activate", "verify"])
@pytest.mark.parametrize("after", [UP, PORT_LOST])
async def test_a_restart_during_the_reload_still_compares(run: Run, switch: Switch, step: str, after: dict) -> None:
    run.before, switch.version, switch.state = dict(UP), "10.6(2)", after
    run.device = {"activate_status": "running", "state_verdict": ""}
    await (_activate(switch) if step == "activate" else _verify())
    assert _installs(switch) == []
    assert run.captures == ["after"]
    assert run.device["verify_status"] == ("completed" if after is UP else "failed")


@pytest.mark.asyncio
async def test_on_target_without_a_state_from_before_is_not_verified(run: Run, switch: Switch) -> None:
    switch.version = "10.6(2)"
    await _activate(switch)
    assert (run.device["phase"], run.device["verify_status"]) == ("not_compared", "pending")
    assert run.says("On target, not compared", "warn")
    assert _installs(switch) == [] and not _verified(run)


@pytest.mark.asyncio
async def test_rollback_is_an_upgrade_to_the_earlier_image(run: Run, switch: Switch) -> None:
    old = "nxos64-cs.10.5.4.M.bin"
    path = f"bootflash:{old}"
    switch.version, switch.boots = "10.6(2)", "10.5(4)"
    switch.files[old] = CONTENT
    switch.replies |= {
        f"show file {path} md5sum": f"{MD5}\n",
        f"show incompatibility-all nxos {path}": "No incompatible configurations\n",
        f"show install all impact nxos {path}": _impact(),
    }
    await _activate(switch, {"issu": True}, target_image=old)
    _not_started(run, switch, "is a downgrade, which is never in-service")

    await _activate(switch, target_image=old)
    assert _installs(switch) == [f"install all nxos {path}"]
    assert (run.device["verify_status"], run.device["current_version"]) == ("completed", "10.5(4)")
    assert run.captures == ["before", "after"]


@pytest.mark.asyncio
async def test_a_rollback_cisco_does_not_support_is_refused(run: Run, switch: Switch) -> None:
    old = "nxos64-cs.10.4.6.M.bin"
    switch.version, switch.files[old] = "10.5(3)", CONTENT
    await _activate(switch, target_image=old)
    _not_started(run, switch, "go to 10.5(4)M or later first")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "options", "reason"),
    [
        ({"files": {"other.bin": b""}}, {}, "not found on flash"),
        ({"files": {IMAGE: CONTENT[:300]}}, {}, "MD5 mismatch: run Transfer again"),
        ({"files": {IMAGE: CONTENT[:300]}}, {"skip_md5": True}, "Image size mismatch"),
        ({"state": {}}, {}, "The state before Activate could not be read"),
        ({"show install all status": "There is an on-going installation...\n"}, {}, "already running"),
        ({"show configuration session summary": "lab-s1 admin\n"}, {}, "configuration session is open"),
        ({"show module": CHASSIS.format(card="failure", standby="ha-standby")}, {}, "is failure"),
        ({"show module": ""}, {"allow_degraded_chassis": True}, "Module check failed"),
        ({"show system redundancy status": _redundancy("Initializing")}, {}, "Initializing"),
        ({"show system redundancy status": OSError("closed")}, {}, "Redundancy check failed"),
        ({"show system resources": "CPU states  :   95.00% user,   5.00% kernel,   0.00% idle\n"}, {}, "critical"),
        ({"show version": "Cisco IOS XE Software, Version 17.12.04\n"}, {}, "does not show a Cisco NX-OS release"),
        ({COMPATIBILITY: "Service : lab\n"}, {}, "Service : lab"),
        ({IMPACT: "Pre-upgrade check failed. Return code 0x40930011\n"}, {}, "Pre-upgrade check failed"),
        ({SAVE: "Configuration update aborted\n"}, {}, "was not saved"),
        ({"show feature": ""}, {}, "Whether vPC is on could not be read"),
        ({"show feature": "vpc                   1         enabled\n"}, {}, "role of this switch could not be read"),
        ({f"{IMPACT} non-disruptive": _impact()}, {"issu": True}, "Turn the ISSU option off"),
        ({"show feature": "onep                  1         enabled\n"}, {"issu": True}, "onePK is on"),
        ({"show boot": "Boot POAP Enabled\n"}, {"issu": True}, "POAP is turned on"),
        ({"show boot": ""}, {"issu": True}, "show boot could not be read"),
    ],
)
async def test_nothing_is_installed_when_a_gate_says_no(run: Run, switch: Switch, change, options, reason) -> None:
    for name, value in change.items():
        if hasattr(switch, name):
            setattr(switch, name, value)
        else:
            switch.replies[name] = value
    if "files" in change:
        switch.files.setdefault(IMAGE, b"") if IMAGE in change["files"] else None
        dev = {**DEVICE, "target_image": IMAGE}
        await upgrades._device_activate(1, dev, {}, [], options)
    else:
        await _activate(switch, options)
    _not_started(run, switch, reason)
    assert _installs(switch) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asks", "options", "reason", "typed"),
    [
        (_impact() + QUESTION, {"issu": True}, "not non-disruptive", "n"),
        ("Module 1 cannot be read\n" + QUESTION, {}, "no compatibility table", "n"),
        (_impact() + "Erase the startup configuration (y/n)? ", {}, "does not answer", "n"),
        ("Password: ", {}, "does not answer", None),
        ("Pre-upgrade check failed. Return code 0x40930011\nlab-nx-01# ", {}, "Pre-upgrade check failed", None),
        ("% Invalid command at '^' marker.\nlab-nx-01# ", {}, "refused the command", None),
        ("Nothing to do\nlab-nx-01# ", {}, "without asking", None),
    ],
)
async def test_the_go_ahead_is_given_to_the_expected_question_only(
    run: Run, switch: Switch, asks: str, options: dict, reason: str, typed: str | None
) -> None:
    switch.asks = asks
    clean = "1       yes  non-disruptive         reset"
    switch.replies[f"{IMPACT} non-disruptive"] = _impact(clean)
    await _activate(switch, options)
    _not_started(run, switch, reason)
    assert "nothing was changed" in run.device["error_message"]
    assert ("n" in switch.commands) is (typed == "n")
    assert len(_installs(switch)) == 1


@pytest.mark.asyncio
async def test_no_question_in_time_is_a_failure_and_not_a_wait(run: Run, switch: Switch, monkeypatch) -> None:
    switch.asks = "Verifying image bootflash:/lab\n"
    monkeypatch.setattr(upgrades, "IMAGE_CHECK_READ_TIMEOUT", 0)
    await _activate(switch)
    _not_started(run, switch, "did not ask whether to go on")


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["Service lab-svc refused the upgrade", "No space left on device"])
async def test_an_install_that_fails_partway_says_why_and_what_runs(run: Run, switch: Switch, reason: str) -> None:
    switch.boots = None
    switch.goes_on = "Install has failed. Return code 0x40930011 (lab).\nlab-nx-01# "
    switch.replies["show install all failure-reason"] = f"{reason}\n"
    await _activate(switch)
    assert run.device["activate_status"] == "failed"
    for text in ("Install has failed", reason, "The switch runs 10.5(4) now"):
        assert text in run.device["error_message"]
    assert not _verified(run)


@pytest.mark.asyncio
async def test_a_second_question_never_gets_a_second_go_ahead(run: Run, switch: Switch) -> None:
    switch.boots, switch.goes_on = None, f"{_impact()}{QUESTION}"
    await _activate(switch)
    assert switch.commands.count("y") == 1
    assert "n" in switch.commands
    assert run.device["activate_status"] == "failed"


@pytest.mark.asyncio
async def test_a_switch_that_answers_while_its_install_runs_is_waited_for(run: Run, switch: Switch) -> None:
    running = "There is an on-going installation...\n"
    switch.replies["show install all status"] = [
        "No installation\n",
        running,
        running,
        "Install has been successful.\n",
    ]
    await _activate(switch, {"check_interval": 0, "verify_wait": 60})
    assert run.says("its install still runs", "dim")
    assert run.device["verify_status"] == "completed"


@pytest.mark.asyncio
async def test_an_install_the_switch_calls_failed_is_not_verified(run: Run, switch: Switch) -> None:
    switch.replies["show install all status"] = ["No installation\n", "Install has failed. Return code 0x1\n"]
    await _activate(switch)
    assert "its install failed" in run.device["error_message"]
    assert run.device["verify_status"] == "failed" and not _verified(run)


def _with_releases(card: str, supervisor: str) -> str:
    return CHASSIS.format(card="ok", standby="ha-standby") + (
        "\nMod  Sw                       Hw    Slot\n---  ----------------------  ------ ----\n"
        f"1    {card}    1.0    LC1\n27   {supervisor}    1.0    SUP1\n28   {supervisor}    1.0    SUP2\n"
    )


@pytest.mark.parametrize(
    ("card", "target", "problems"),
    [
        ("10.6(3)", "10.6(3s)", ["Slot 1 (N9K-X9736C-FX) runs 10.6(3), not 10.6(3s)"]),
        ("10.6(3s)", "10.6(3)", ["Slot 1 (N9K-X9736C-FX) runs 10.6(3s), not 10.6(3)"]),
        ("10.5(4)", "10.6(3)", ["Slot 1 (N9K-X9736C-FX) runs 10.5(4), not 10.6(3)"]),
        ("10.6(3s)", "10.6(3s)", []),
        ("10.6(3)F", "10.6(3)", []),
        ("NA", "10.6(3s)", []),
    ],
)
def test_a_module_must_run_exactly_the_target(card: str, target: str, problems: list[str]) -> None:
    state = upgrades.get_driver("cisco_nxos").parse_module_state(_with_releases(card, target))
    assert upgrades._module_problems(state, target, device_type="cisco_nxos") == problems


@pytest.mark.asyncio
async def test_a_module_left_on_another_release_is_not_verified(run: Run, switch: Switch) -> None:
    """Neither by Activate nor by a Verify afterwards; once the module runs
    the target, Verify passes."""
    switch.replies["show system redundancy status"] = _redundancy("HA standby")
    switch.replies["show module"] = [_with_releases("10.5(4)", "10.5(4)"), _with_releases("10.6(2s)", "10.6(2)")]
    await _activate(switch, {"chassis_health_wait": 0})
    assert run.device["verify_status"] == "failed" and not _verified(run)
    assert "Slot 1 (N9K-X9736C-FX) runs 10.6(2s), not 10.6(2)" in run.device["error_message"]

    await _verify({"chassis_health_wait": 0})
    assert run.device["verify_status"] == "failed" and not _verified(run)

    switch.replies["show module"] = _with_releases("10.6(2)", "10.6(2)")
    await _verify({"chassis_health_wait": 0})
    assert _verified(run)


@pytest.mark.asyncio
async def test_a_standby_supervisor_that_stays_away_fails_the_device(run: Run, switch: Switch) -> None:
    switch.replies["show module"] = CHASSIS.format(card="ok", standby="ha-standby")
    switch.replies["show system redundancy status"] = [_redundancy("HA standby")] * 1 + [_redundancy("Not present")]
    await _activate(switch)
    message = run.device["error_message"]
    assert run.device["verify_status"] == "failed" and "standby supervisor" in message
    assert "install commit" not in message and "install abort" not in message
    assert "campaign with the earlier image" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(("skip_epld", "says"), [(False, "BIOS and EPLD"), (True, "the new BIOS takes")])
async def test_issu_that_drops_no_session_still_needs_a_reload(run: Run, switch: Switch, skip_epld, says) -> None:
    clean = _impact("1       yes  non-disruptive         reset")
    switch.replies[f"{IMPACT} non-disruptive"] = clean
    switch.asks = clean + QUESTION
    switch.goes_on = "Install has been successful.\nlab-nx-01# "
    switch.boots = None
    switch.on_install = lambda: setattr(switch, "version", "10.6(2)")
    options = {"issu": True, "skip_epld": skip_epld}
    await _activate(switch, options)
    assert _installs(switch) == [f"{INSTALL} non-disruptive" + (" skip-epld" if skip_epld else "")]
    assert run.device["verify_status"] == "completed"
    assert run.says(says, "warn")
    # Verify, after a restart say, takes it from the campaign's options.
    run.log.clear()
    await _verify(options)
    assert run.device["verify_status"] == "completed" and run.says(says, "warn")


# ── vPC pairs, on the real database ─────────────────────────────────────────

FIRST, SECOND = "192.0.2.11", "192.0.2.12"
MACS = {FIRST: "0000.5e00.5311", SECOND: "0000.5e00.5312"}
REASON = "Hosts are single homed to neither switch"


class Peer(Switch):
    """One switch of a vPC pair. While the two run different releases the
    peer-link is down, unless ``steady``; ``vpc_lost`` keeps a vPC down once
    this switch is upgraded."""

    def __init__(self, ip: str, macs: dict[str, str], primary: bool) -> None:
        super().__init__()
        self.ip, self.macs, self.primary = ip, macs, primary
        self.other: Peer = self
        self.steady = self.vpc_lost = False
        self.vpc = "enabled"
        self.link = "up"  # vPC 50 on this switch
        self.role = "primary" if primary else "secondary"
        self.files[IMAGE] = CONTENT

    def answer(self, command: str) -> str:
        healthy = self.steady or self.version == self.other.version
        if command == "show feature":
            reply = "Feature Name          Instance  State\nscpServer             1         enabled\n"
            reply += f"vpc                   1         {self.vpc}\n"
        elif command == "show vpc brief":
            reply = (
                "vPC domain id                     : 10\n"
                f"Peer status                       : {'peer adjacency formed ok' if healthy else 'peer link is down'}\n"
                "vPC keep-alive status             : peer is alive\n"
                "Configuration consistency status  : success\n\n"
                "vPC Peer-link status\nid    Port   Status Active vlans\n"
                f"1     Po1    {'up' if healthy else 'down'}   10,20\n\n"
                "vPC status\nId    Port          Status Consistency Reason                Active vlans\n"
                f"50    Po50          {self.link}     success     success               10\n"
            )
        elif command == "show vpc role":
            other = next(mac for ip, mac in self.macs.items() if ip != self.ip)
            reply = (
                f"vPC role                        : {self.role}\n"
                "vPC system-mac                  : 00:00:5e:00:53:0a\n"
                f"vPC local system-mac            : {self.macs[self.ip]}\n"
                f"vPC peer system-mac             : {other if healthy else '0000.0000.0000'}\n"
            )
        else:
            return super().answer(command)
        self.commands.append(command)
        return reply

    def read_state(self) -> dict:
        healthy = self.steady or self.version == self.other.version
        lost = self.vpc_lost and self.version == "10.6(2)"
        items = {
            "vpc peer": f"{'peer adjacency formed ok' if healthy else 'peer link is down'}, peer is alive",
            "vpc 50": "vpc down" if lost or not healthy else "vpc up",
        }
        return {**self.state, "stack": _area("ok", items=items)}


class Stopped(BaseException):
    """Plexus is stopped here: nothing after it runs."""


class Pair:
    def __init__(self) -> None:
        self.switches: dict[str, Peer] = {}
        self.log: list[tuple[int | None, str, str]] = []
        self.audits: list[tuple[str, str]] = []
        self.installs: list[str] = []
        self.eplds: list[str] = []
        self.busy = 0
        self.most_busy = 0

    def add(self, first: str, second: str, macs: dict[str, str]) -> None:
        peers = [Peer(first, macs, True), Peer(second, macs, False)]
        for peer, other in (peers, peers[::-1]):
            peer.other = other
            peer.on_install = lambda ip=peer.ip: self.installs.append(ip)  # type: ignore[misc]
            peer.on_epld = lambda ip=peer.ip: self.eplds.append(ip)  # type: ignore[misc]
            self.switches[peer.ip] = peer

    async def campaign(self, *ips: str) -> int:
        cid = await db.create_upgrade_campaign(f"lab {ips}", "", {"C93180": IMAGE}, {}, "admin")
        for ip in ips:
            did = await db.add_upgrade_device(cid, None, ip, "")
            await db.update_upgrade_device(did, target_image=IMAGE)
        return cid

    async def upgraded(self, *ips: str) -> int:
        """A campaign whose switches run the target and are verified."""
        cid = await self.campaign(*ips)
        for device in await db.get_upgrade_devices(cid):
            self.switches[device["ip_address"]].version = "10.6(2)"
            await db.update_upgrade_device(device["id"], verify_status="completed", phase="verified")
        return cid

    async def phase(self, cid: int, phase: str, only: str = "", options: dict | None = None, **kwargs):
        """Run a phase from what is stored, as after a restart, and return
        the rows by address. The secondary is handed over first."""
        devices = sorted(await db.get_upgrade_devices(cid), key=lambda d: d["ip_address"], reverse=True)
        devices = [d for d in devices if only in ("", d["ip_address"])]
        await upgrades._run_phase(cid, phase, devices, {}, [], {"check_interval": 0, **(options or {})}, **kwargs)
        return {d["ip_address"]: d for d in await db.get_upgrade_devices(cid)}

    def says(self, text: str) -> bool:
        return any(text in message for _, _, message in self.log)


@pytest.fixture
def pair(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Pair:
    lab = Pair()
    lab.add(FIRST, SECOND, MACS)
    local = tmp_path / IMAGE
    local.write_bytes(CONTENT)

    async def emit(_campaign_id, dev_id, level, message, host=""):
        lab.log.append((dev_id, level, message))

    async def nothing(*_args, **_kwargs):
        return None

    async def device_type(_dev):
        return "cisco_nxos"

    async def connect(ip, *_args, **_kwargs):
        return Session(lab.switches[ip])

    async def audit(_category, action, user="", detail="", **_kwargs):
        lab.audits.append((action, f"{user}: {detail}"))

    real_activate = upgrades._device_activate

    async def activate(*args, **kwargs):
        lab.busy += 1
        lab.most_busy = max(lab.most_busy, lab.busy)
        try:
            await asyncio.sleep(0.05)
            await real_activate(*args, **kwargs)
        finally:
            lab.busy -= 1

    monkeypatch.setattr(upgrades, "_device_activate", activate)
    monkeypatch.setattr(upgrades, "_emit", emit)
    monkeypatch.setattr(upgrades, "_audit", audit)
    monkeypatch.setattr(upgrades, "_share_running_version", nothing)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: str(local))
    monkeypatch.setattr(state_captures, "read_on_session", lambda conn, _type: conn.switch.read_state())
    monkeypatch.setattr(state_captures, "parse_state", lambda _type, state: state)
    _no_waiting(monkeypatch, connect)
    return lab


def _states(rows: dict[str, dict]) -> dict[str, tuple[str, str]]:
    return {ip: (row["verify_status"], row["pair_state"]) for ip, row in rows.items()}


@pytest.mark.asyncio
async def test_a_healthy_pair_goes_one_at_a_time_primary_first(pair: Pair) -> None:
    for peer in pair.switches.values():
        peer.steady = True
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == [FIRST, SECOND]
    assert pair.most_busy == 1
    assert _states(rows) == {FIRST: ("completed", "passed"), SECOND: ("completed", "passed")}
    # The second one's state was read before the first one was touched.
    before = [message for _, _, message in pair.log]
    assert before.index("Reading the switch state before the pair is upgraded...") < before.index(
        "The switch asked whether to go on; answered y"
    )
    assert pair.says("Comparing with the state read before its peer was upgraded")


@pytest.mark.asyncio
async def test_operational_primary_goes_first(pair: Pair) -> None:
    pair.switches[FIRST].role = "primary, operational secondary"
    pair.switches[SECOND].role = "secondary, operational primary"
    for peer in pair.switches.values():
        peer.steady = True
    await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == [SECOND, FIRST]


@pytest.mark.asyncio
async def test_the_held_second_peer_goes_on_after_commit(pair: Pair) -> None:
    """The pair is not healthy on two releases: the first switch is not
    failed for it, the second waits, also through a restart, until Commit."""
    cid = await pair.campaign(FIRST, SECOND)
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST]
    assert (rows[FIRST]["activate_status"], rows[FIRST]["phase"]) == ("completed", "pair_check_pending")
    assert _states(rows) == {FIRST: ("pending", "pending"), SECOND: ("pending", "waiting")}
    held = rows[SECOND]
    assert (held["phase"], held["activate_status"], held["state_verdict"]) == ("awaiting_commit", "held", "")
    assert "peer link is down" in held["error_message"] and "Hosts may lose connectivity" in held["error_message"]
    assert (await db.get_upgrade_campaign(cid))["status"] == "activate_complete"

    # Another Activate looks again and still waits; nothing else runs on it.
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST] and rows[SECOND]["phase"] == "awaiting_commit"
    await pair.phase(cid, "verify", SECOND)
    assert pair.says(upgrades._PAIR_WAITS)

    assert await db.claim_upgrade_device_commit(rows[SECOND]["id"])
    rows = await pair.phase(cid, "commit", SECOND, override_reason=REASON, requested_by="admin")
    assert pair.installs == [FIRST, SECOND]
    assert _states(rows) == {FIRST: ("completed", "passed"), SECOND: ("completed", "passed")}
    assert (rows[SECOND]["commit_override_by"], rows[SECOND]["commit_override_reason"]) == ("admin", REASON)
    ((action, detail),) = pair.audits
    assert action == "upgrade_pair_override" and REASON in detail and "peer link is down" in detail
    assert not any("install commit" in peer.commands for peer in pair.switches.values())


@pytest.mark.asyncio
async def test_a_confirmation_lifts_no_other_gate(pair: Pair) -> None:
    cid = await pair.campaign(FIRST, SECOND)
    await pair.phase(cid, "activate")
    pair.switches[SECOND].replies["show module"] = SINGLE.replace("active *", "failure")
    rows = await pair.phase(cid, "commit", SECOND, override_reason=REASON, requested_by="admin")
    assert pair.installs == [FIRST]
    assert (rows[SECOND]["activate_status"], rows[SECOND]["verify_status"]) == ("failed", "failed")


@pytest.mark.asyncio
async def test_a_first_peer_that_failed_blocks_the_second(pair: Pair) -> None:
    pair.switches[FIRST].replies["show module"] = [SINGLE, SINGLE.replace("active *", "failure")]
    cid = await pair.campaign(FIRST, SECOND)
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST]
    assert (rows[FIRST]["activate_status"], rows[FIRST]["pair_state"]) == ("failed", "failed")
    assert f"Its vPC peer {FIRST} did not upgrade cleanly" in rows[SECOND]["error_message"]
    # Also when it runs alone later, and from another campaign.
    await pair.phase(cid, "activate", SECOND)
    rows = await pair.phase(await pair.campaign(SECOND), "activate")
    assert "did not upgrade cleanly" in rows[SECOND]["error_message"]
    assert pair.installs == [FIRST]


@pytest.mark.asyncio
async def test_a_vpc_still_down_at_the_end_fails_the_peer_that_shows_it(pair: Pair) -> None:
    pair.switches[FIRST].vpc_lost = True
    cid = await pair.campaign(FIRST, SECOND)
    await pair.phase(cid, "activate")
    rows = await pair.phase(cid, "commit", SECOND, override_reason=REASON, requested_by="admin")
    assert _states(rows) == {FIRST: ("failed", "lost"), SECOND: ("completed", "passed")}
    assert "vpc 50" in rows[FIRST]["error_message"]
    pair.switches[FIRST].vpc_lost = False
    rows = await pair.phase(cid, "verify", FIRST)
    assert _states(rows)[FIRST] == ("completed", "passed")


@pytest.mark.asyncio
async def test_two_campaigns_never_upgrade_the_pair_at_once(pair: Pair) -> None:
    for peer in pair.switches.values():
        peer.steady = True
    one, two = await pair.campaign(FIRST), await pair.campaign(SECOND)
    await asyncio.gather(pair.phase(one, "activate"), pair.phase(two, "activate"))
    assert sorted(pair.installs) == [FIRST, SECOND]
    assert pair.most_busy == 1
    assert pair.says("Waiting: its vPC pair is being upgraded")
    # The one that went first is compared in full by Verify.
    first = one if pair.installs[0] == FIRST else two
    ((_, state),) = _states({"it": (await db.get_upgrade_devices(first))[0]}).values()
    assert state == "pending"
    rows = await pair.phase(first, "verify")
    assert set(_states(rows).values()) == {("completed", "passed")}


PAIR_KEY = "10/00005e00530a/00005e005311-00005e005312"


async def _drop_pair_lock() -> None:
    """End the connection that holds the pair, as a database restart does."""
    conn = await db.asyncpg.connect(db.APP_DATABASE_URL)
    try:
        ended = await conn.fetch(
            "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype = 'advisory' AND classid = $1 "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
            upgrades._PAIR_LOCK_SPACE,
        )
        assert len(ended) == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_a_pair_another_plexus_process_works_on_is_waited_for(pair: Pair, monkeypatch) -> None:
    """The other process has a connection of its own to this database. When it
    dies, nothing it held stays behind."""
    monkeypatch.setattr(session_locks, "_RETRY_SECONDS", 0.05)
    pair.switches[SECOND].steady = pair.switches[FIRST].steady = True
    other_process = db.SessionLock(upgrades._PAIR_LOCK_SPACE, PAIR_KEY)
    await other_process.acquire()
    cid = await pair.campaign(SECOND)
    run = asyncio.create_task(pair.phase(cid, "activate"))
    for _ in range(200):
        await asyncio.sleep(0.05)
        if pair.says("Waiting: its vPC pair is being upgraded"):
            break
    await asyncio.sleep(0.3)
    assert pair.says("Waiting: its vPC pair is being upgraded") and pair.most_busy == 0 and not run.done()
    other_process._conn.terminate()
    await run
    assert pair.installs == [SECOND]
    # Nothing is left locked, and the run said once that it waits.
    assert upgrades._pair_holds == {}
    assert len([1 for _, _, message in pair.log if message.startswith("Waiting: its vPC pair")]) == 1
    await asyncio.wait_for(other_process.acquire(), 5)
    await other_process.release()


@pytest.mark.asyncio
async def test_nothing_is_installed_once_the_pair_lock_was_lost(pair: Pair, monkeypatch) -> None:
    save = upgrades._save_running_config

    async def lose_then_save(*args):
        await _drop_pair_lock()
        return await save(*args)

    monkeypatch.setattr(upgrades, "_save_running_config", lose_then_save)
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == []
    assert rows[FIRST]["error_message"] == upgrades._PAIR_NOT_LOCKED and rows[FIRST]["pair_state"] == ""
    assert "did not upgrade cleanly" in rows[SECOND]["error_message"]


@pytest.mark.asyncio
async def test_a_lock_lost_during_the_first_reload_is_taken_again_for_the_second(pair: Pair, monkeypatch) -> None:
    for peer in pair.switches.values():
        peer.steady = True
    activate = upgrades._device_activate

    async def activate_then_lose(campaign_id, dev, *args, **kwargs):
        await activate(campaign_id, dev, *args, **kwargs)
        if dev["ip_address"] == FIRST:
            await _drop_pair_lock()

    monkeypatch.setattr(upgrades, "_device_activate", activate_then_lose)
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == [FIRST, SECOND]
    assert set(_states(rows).values()) == {("completed", "passed")}


@pytest.mark.asyncio
async def test_a_pair_that_cannot_be_locked_is_left_alone(pair: Pair, monkeypatch) -> None:
    async def no_database(*_args):
        raise OSError("connection refused")

    monkeypatch.setattr(db.SessionLock, "acquire", no_database)
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == [] and pair.most_busy == 0
    assert {row["error_message"] for row in rows.values()} == {upgrades._PAIR_NOT_LOCKED}


@pytest.mark.asyncio
@pytest.mark.parametrize("status, says", [("running", "was cut off"), ("cancelled", "did not upgrade cleanly")])
async def test_a_peer_cut_off_on_the_way_to_another_release_blocks_too(pair: Pair, status: str, says: str) -> None:
    """The lock ends with the process; what is stored must hold the pair."""
    other = await pair.campaign(FIRST)
    (row,) = await db.get_upgrade_devices(other)
    await db.update_upgrade_device(
        row["id"],
        target_image="nxos64-cs.10.5.3.F.bin",
        pair_key=PAIR_KEY,
        pair_state="touched",
        activate_status=status,
    )
    rows = await pair.phase(await pair.campaign(SECOND), "activate")
    assert says in rows[SECOND]["error_message"]
    assert pair.installs == []


@pytest.mark.asyncio
async def test_no_epld_upgrade_is_sent_once_the_pair_lock_was_lost(pair: Pair, monkeypatch) -> None:
    cid = await pair.upgraded(FIRST, SECOND)
    save = upgrades._save_running_config

    async def lose_then_save(*args):
        await _drop_pair_lock()
        return await save(*args)

    monkeypatch.setattr(upgrades, "_save_running_config", lose_then_save)
    rows = await pair.phase(cid, "epld")
    assert pair.eplds == []
    assert rows[FIRST]["error_message"] == upgrades._PAIR_NOT_LOCKED


@pytest.mark.asyncio
async def test_a_peer_cut_off_by_a_restart_blocks_the_other_until_it_is_checked(pair: Pair) -> None:
    cid = await pair.campaign(FIRST, SECOND)
    rows = {d["ip_address"]: d for d in await db.get_upgrade_devices(cid)}
    key = "10/00005e00530a/00005e005311-00005e005312"
    await db.update_upgrade_device(rows[FIRST]["id"], pair_key=key, pair_state="touched", activate_status="running")
    rows = await pair.phase(cid, "activate", SECOND)
    assert "was cut off; run Activate or Verify on it first" in rows[SECOND]["error_message"]
    assert pair.installs == []


@pytest.mark.asyncio
@pytest.mark.parametrize("now_primary", [FIRST, SECOND])
async def test_a_pair_whose_first_peer_failed_can_be_started_again(pair: Pair, now_primary: str) -> None:
    """The blocked switch does not block the other one on the next run, also
    when the roles changed in between."""
    first, second = pair.switches[FIRST], pair.switches[SECOND]
    first.steady = second.steady = True
    first.boots = "10.5(4)"
    cid = await pair.campaign(FIRST, SECOND)
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST]
    assert [row["activate_status"] for row in rows.values()] == ["failed", "failed"]

    first.boots = "10.6(2)"
    first.role, second.role = ("primary", "secondary") if now_primary == FIRST else ("secondary", "primary")
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST, FIRST, SECOND]
    assert _states(rows) == {FIRST: ("completed", "passed"), SECOND: ("completed", "passed")}


@pytest.mark.asyncio
async def test_a_pair_stopped_before_anything_was_sent_can_be_started_again(pair: Pair) -> None:
    for peer in pair.switches.values():
        peer.steady = True
    first = pair.switches[FIRST]
    first.replies["show configuration session summary"] = "lab-s1 admin\n"
    cid = await pair.campaign(FIRST, SECOND)
    rows = await pair.phase(cid, "activate")
    assert pair.installs == []
    assert "did not upgrade cleanly" in rows[SECOND]["error_message"]
    first.replies["show configuration session summary"] = "There are no active configuration sessions\n"
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST, SECOND]
    assert set(_states(rows).values()) == {("completed", "passed")}


@pytest.mark.asyncio
async def test_a_first_peer_cut_off_during_its_reload_is_compared_then_the_second_goes(pair: Pair) -> None:
    """Plexus stopped while the first switch reloaded; Activate on both."""
    for peer in pair.switches.values():
        peer.steady = True
    first = pair.switches[FIRST]

    def stop() -> None:
        pair.installs.append(FIRST)
        raise Stopped

    first.on_install = stop  # type: ignore[assignment]
    cid = await pair.campaign(FIRST, SECOND)
    with contextlib.suppress(Stopped):
        await pair.phase(cid, "activate")
    first.version = "10.6(2)"
    rows = {d["ip_address"]: d for d in await db.get_upgrade_devices(cid)}
    assert (rows[FIRST]["activate_status"], rows[FIRST]["pair_state"]) == ("running", "touched")
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST, SECOND]
    assert set(_states(rows).values()) == {("completed", "passed")}


@pytest.mark.asyncio
async def test_a_first_peer_upgraded_outside_plexus_still_makes_the_second_wait(pair: Pair) -> None:
    pair.switches[FIRST].version = "10.6(2)"
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == []
    assert (rows[FIRST]["phase"], rows[FIRST]["verify_status"]) == ("not_compared", "pending")
    assert (rows[SECOND]["phase"], rows[SECOND]["pair_state"]) == ("awaiting_commit", "waiting")


async def _finished_then_moved_back(pair: Pair) -> int:
    """A campaign that upgraded the pair, which then went back by hand."""
    for peer in pair.switches.values():
        peer.steady = True
    cid = await pair.campaign(FIRST, SECOND)
    rows = await pair.phase(cid, "activate")
    assert set(_states(rows).values()) == {("completed", "passed")}
    for peer in pair.switches.values():
        peer.version = "10.5(4)"
        peer.steady = False
    pair.installs.clear()
    pair.log.clear()
    return cid


@pytest.mark.asyncio
@pytest.mark.parametrize("same_campaign", [True, False])
async def test_an_earlier_upgrade_does_not_count_after_the_pair_moved_back(pair: Pair, same_campaign: bool) -> None:
    """The first switch is again judged as the first one, and the second waits."""
    old = await _finished_then_moved_back(pair)
    rows = await pair.phase(old if same_campaign else await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == [FIRST]
    assert _states(rows) == {FIRST: ("pending", "pending"), SECOND: ("pending", "waiting")}


@pytest.mark.asyncio
@pytest.mark.parametrize("verify_in_old", [True, False])
async def test_a_peer_that_may_have_moved_back_is_read_first(pair: Pair, verify_in_old: bool) -> None:
    """Only one switch is selected, so nobody read the other. The refusal is
    stored: it holds on a second try, as after a restart."""
    old = await _finished_then_moved_back(pair)
    new = await pair.campaign(FIRST, SECOND)
    for _ in range(2):
        rows = await pair.phase(new, "activate", FIRST)
        assert f"Its vPC peer {SECOND} was upgraded to 10.6(2) earlier" in rows[FIRST]["error_message"]
    assert pair.installs == []
    rows = await pair.phase(old if verify_in_old else new, "verify", SECOND)
    assert "Version mismatch" in rows[SECOND]["error_message"] and rows[SECOND]["pair_state"] == ""
    rows = await pair.phase(new, "activate", FIRST)
    assert pair.installs == [FIRST] and rows[FIRST]["pair_state"] == "pending"


@pytest.mark.asyncio
async def test_a_peer_that_did_not_move_back_still_counts_after_verify(pair: Pair) -> None:
    old = await _finished_then_moved_back(pair)
    pair.switches[FIRST].version = "10.6(2)"
    new = await pair.campaign(SECOND)
    rows = await pair.phase(new, "activate")
    assert "Run Verify on it" in rows[SECOND]["error_message"]
    rows = await pair.phase(old, "verify", FIRST)
    assert rows[FIRST]["pair_state"] == "pending"
    rows = await pair.phase(new, "activate")
    assert pair.installs == [] and rows[SECOND]["pair_state"] == "waiting"


@pytest.mark.asyncio
@pytest.mark.parametrize(("seen", "goes"), [("10.5(4)", False), ("10.6(2)", True), ("", True)])
async def test_a_verified_peer_the_inventory_saw_on_another_release_is_read_first(
    pair: Pair, seen: str, goes: bool
) -> None:
    """The other switch was never upgraded by Plexus, so only the inventory
    can tell that the first one was moved back."""
    for peer in pair.switches.values():
        peer.steady = True
    old = await pair.campaign(FIRST)
    await pair.phase(old, "activate")
    rows = await pair.phase(old, "verify")
    assert _states(rows)[FIRST] == ("completed", "passed")
    group = await db.create_group("lab", "")
    host = await db.add_host(group, "lab-sw1", FIRST, "cisco_nxos")
    await db.update_host_device_info(host, "C93180", seen)
    conn = await db.get_db()
    try:
        await conn.execute("UPDATE upgrade_devices SET host_id = ? WHERE id = ?", (host, rows[FIRST]["id"]))
        await conn.commit()
    finally:
        await conn.close()
    rows = await pair.phase(await pair.campaign(SECOND), "activate")
    assert (SECOND in pair.installs) is goes
    assert ("may have been moved back" in rows[SECOND]["error_message"]) is not goes


@pytest.mark.asyncio
async def test_verify_before_activate_does_not_change_the_order(pair: Pair) -> None:
    """Both were seen in the pair by an Activate that sent nothing."""
    for peer in pair.switches.values():
        peer.steady = True
    first = pair.switches[FIRST]
    first.replies["show configuration session summary"] = "lab-s1 admin\n"
    cid = await pair.campaign(FIRST, SECOND)
    await pair.phase(cid, "activate")
    rows = await pair.phase(cid, "verify", SECOND)
    assert _states(rows)[SECOND] == ("failed", "")
    first.replies["show configuration session summary"] = "There are no active configuration sessions\n"
    rows = await pair.phase(cid, "activate")
    assert pair.installs == [FIRST, SECOND]
    assert set(_states(rows).values()) == {("completed", "passed")}


@pytest.mark.asyncio
async def test_verify_after_a_cut_off_install_that_did_not_take_still_blocks_the_peer(pair: Pair) -> None:
    cid = await pair.campaign(FIRST, SECOND)
    rows = {d["ip_address"]: d for d in await db.get_upgrade_devices(cid)}
    key = "10/00005e00530a/00005e005311-00005e005312"
    await db.update_upgrade_device(rows[FIRST]["id"], pair_key=key, pair_state="touched", activate_status="running")
    for _ in range(2):
        rows = await pair.phase(cid, "verify", FIRST)
        assert rows[FIRST]["pair_state"] == "failed"
    rows = await pair.phase(cid, "activate", SECOND)
    assert "did not upgrade cleanly" in rows[SECOND]["error_message"]
    assert pair.installs == []


@pytest.mark.asyncio
async def test_a_peer_whose_state_cannot_be_read_stops_both(pair: Pair) -> None:
    pair.switches[SECOND].read_state = dict  # type: ignore[method-assign]
    rows = await pair.phase(await pair.campaign(FIRST, SECOND), "activate")
    assert pair.installs == []
    assert {row["activate_status"] for row in rows.values()} == {"failed"}
    assert "so neither is upgraded" in rows[FIRST]["error_message"]


@pytest.mark.asyncio
async def test_pairs_that_share_a_domain_number_are_told_apart(pair: Pair) -> None:
    """The vPC system MAC follows from the domain number, so another site's
    pair can show the same one."""
    third, fourth = "192.0.2.21", "192.0.2.22"
    pair.add(third, fourth, {third: "0000.5e00.5321", fourth: "0000.5e00.5322"})
    for peer in pair.switches.values():
        peer.steady = True
    rows = await pair.phase(await pair.campaign(FIRST, SECOND, third, fourth), "activate")
    assert set(_states(rows).values()) == {("completed", "passed")}
    assert pair.installs.index(FIRST) < pair.installs.index(SECOND)
    assert pair.installs.index(third) < pair.installs.index(fourth)
    assert len({row["pair_key"] for row in rows.values()}) == 2


def test_the_second_peer_is_confirmed_like_a_commit(monkeypatch, request) -> None:
    """The campaign's creator or an admin, with a reason, and only when the
    device is named: Commit all must not reload a switch."""
    admin = admin_client(monkeypatch, request)
    bob = user_client(admin, "bob", features=["upgrades", "upgrades.write"])
    started: list[list[int]] = []

    def fake_run_phase(_cid, _phase, devices, *_args, **_kwargs):
        started.append([d["id"] for d in devices])
        return asyncio.sleep(0)

    monkeypatch.setattr(upgrades, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(upgrades, "_run_phase", fake_run_phase)
    asyncio.run(db.create_credential("svc", "svc-user", encrypt("svc-pass"), is_service=True))
    created = admin.post(
        "/api/upgrades/campaigns", json={"name": "pair", "ad_hoc_ips": [SECOND], "image_map": {"C93180": IMAGE}}
    )
    cid = int(created.json()["id"])
    did = int(admin.get(f"/api/upgrades/campaigns/{cid}").json()["devices"][0]["id"])
    asyncio.run(
        db.update_upgrade_device(
            did,
            phase="awaiting_commit",
            activate_status="held",
            pair_state="waiting",
            state_reasons=json.dumps(["vPC peer: peer link is down"]),
        )
    )
    url = f"/api/upgrades/campaigns/{cid}/commit"
    named = {"device_ids": [did], "override_reason": REASON}
    assert bob.post(url, json=named).status_code == 403
    assert admin.post(url, json={"override_reason": REASON}).status_code == 409
    refused = admin.post(url, json={"device_ids": [did]})
    assert refused.status_code == 409 and "The vPC pair is not healthy" in refused.text
    timer = admin.post(f"/api/upgrades/campaigns/{cid}/devices/{did}/install-state")
    assert timer.status_code == 409
    assert started == []
    assert admin.post(url, json=named).status_code == 202
    assert started == [[did]]


# ── Upgrade EPLD, on the real database ──────────────────────────────────────

EPLD_IMAGE = "n9000-epld.10.5.2.F.img"


@pytest.fixture
def lone(pair: Pair) -> Peer:
    """A switch that is in no vPC pair."""
    pair.switches[FIRST].vpc = "disabled"
    return pair.switches[FIRST]


def _epld_installs(switch: Switch) -> list[str]:
    return [c for c in switch.commands if c.startswith("install ")]


def _epld_failed(row: dict, switch: Switch, reason: str) -> None:
    assert (row["epld_status"], row["verify_status"]) == ("failed", "completed")
    assert reason in row["error_message"]
    assert "y" not in switch.commands


@pytest.mark.asyncio
async def test_epld_is_upgraded_from_the_nxos_image_and_checked(pair: Pair, lone: Peer) -> None:
    cid = await pair.upgraded(FIRST)
    row = (await pair.phase(cid, "epld"))[FIRST]
    assert (row["epld_status"], row["error_message"], row["phase"]) == ("completed", "", "epld_done")
    assert json.loads(row["epld_state"])["step"] == "passed"
    assert _epld_installs(lone) == [f"install epld {PATH} module all"]
    assert lone.commands.count("y") == 1
    # Read first, then the configuration saved, then the install.
    order = [f"show install all impact epld {PATH}", SAVE, f"install epld {PATH} module all"]
    assert sorted(order, key=lone.commands.index) == order
    assert pair.says("EPLD upgraded: module 1 MI FPGA 0x05")
    assert (await db.get_upgrade_campaign(cid))["status"] == "epld_complete"


@pytest.mark.asyncio
async def test_epld_sends_nothing_when_nothing_needs_it(pair: Pair, lone: Peer) -> None:
    lone.epld = "0x5"
    row = (await pair.phase(await pair.upgraded(FIRST), "epld", options={"issu": True}))[FIRST]
    assert row["epld_status"] == "completed"
    assert _epld_installs(lone) == [] and SAVE not in lone.commands
    # After an ISSU the reload is still to come.
    assert pair.says("Reload still needed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda s: setattr(s, "version", "10.5(4)"), "Not on the target release"),
        (lambda s: s.replies.update({"show configuration session summary": "lab-s1 admin\n"}), "session is open"),
        (lambda s: s.replies.update({"show install all status": "There is an on-going installation\n"}), "running"),
        (lambda s: s.replies.update({"show module": CHASSIS.format(card="ok", standby="ha-standby")}), "by hand"),
        (lambda s: s.replies.update({f"show install all impact epld {PATH}": "garbled\n"}), "could not be read"),
        (lambda s: s.replies.update({f"show install all impact epld {PATH}": _epld(" No")}), "not upgradable"),
        (lambda s: s.replies.update({SAVE: "% Permission denied\n"}), "was not sent"),
        (lambda s: setattr(s, "epld_asks", _epld(" No") + EPLD_QUESTION), "not upgradable on module 1"),
        (lambda s: setattr(s, "epld_asks", "Module 1 is busy\nlab-nx-01# "), "without asking"),
        (lambda s: setattr(s, "epld_asks", "Retrieving EPLD versions.... Please wait.\n"), "did not ask whether"),
    ],
)
async def test_epld_is_not_sent_when_a_gate_says_no(pair: Pair, lone: Peer, monkeypatch, change, reason: str) -> None:
    if reason == "did not ask whether":
        monkeypatch.setattr(upgrades, "IMAGE_CHECK_READ_TIMEOUT", 0)
    cid = await pair.upgraded(FIRST)
    change(lone)
    row = (await pair.phase(cid, "epld"))[FIRST]
    _epld_failed(row, lone, reason)
    assert json.loads(row["epld_state"]) == {}


@pytest.mark.asyncio
async def test_epld_needs_a_verified_device(pair: Pair, lone: Peer) -> None:
    row = (await pair.phase(await pair.campaign(FIRST), "epld"))[FIRST]
    assert row["epld_status"] == "failed" and "run Verify first" in row["error_message"]
    assert _epld_installs(lone) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"epld_boots": "0x04"}, "MI FPGA is 0x04, not 0x05"),
        ({"epld_boots": "none"}, "version of MI FPGA could not be read"),
        ({"epld_goes_on": EPLD_RESULT.format("Failed")}, "module 1: Failed"),
        ({"comes_back": False}, "No SSH within"),
    ],
)
async def test_epld_that_did_not_go_well_fails(pair: Pair, lone: Peer, change: dict, reason: str) -> None:
    cid = await pair.upgraded(FIRST)
    for name, value in change.items():
        setattr(lone, name, value)
    row = (await pair.phase(cid, "epld"))[FIRST]
    assert (row["epld_status"], json.loads(row["epld_state"])["step"]) == ("failed", "failed")
    assert reason in row["error_message"]


@pytest.mark.asyncio
async def test_epld_image_of_its_own_is_copied_checked_and_installed(pair: Pair, lone: Peer, monkeypatch) -> None:
    def file_transfer(_conn, *, dest_file, **_kwargs):
        lone.files[dest_file] = CONTENT

    monkeypatch.setattr(upgrades, "file_transfer", file_transfer, raising=False)
    cid = await pair.upgraded(FIRST)
    (device,) = await db.get_upgrade_devices(cid)
    await db.update_upgrade_device(device["id"], target_image="nxos64-cs.10.5.2.F.bin")
    lone.version = "10.5(2)"
    row = (await pair.phase(cid, "epld"))[FIRST]
    _epld_failed(row, lone, "the campaign has no EPLD image for")
    row = (await pair.phase(cid, "epld", options={"epld_image_map": {"C93180": IMAGE}}))[FIRST]
    _epld_failed(row, lone, "is not the name of an EPLD image")
    row = (await pair.phase(cid, "epld", options={"epld_image_map": {"C93": IMAGE, "C93180": EPLD_IMAGE}}))[FIRST]
    assert row["epld_status"] == "completed", row["error_message"]
    assert _epld_installs(lone) == [f"install epld bootflash:{EPLD_IMAGE} module all"]


@pytest.mark.asyncio
async def test_epld_missing_from_the_server_is_not_installed(pair: Pair, lone: Peer, monkeypatch) -> None:
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: None)
    row = (await pair.phase(await pair.upgraded(FIRST), "epld"))[FIRST]
    _epld_failed(row, lone, "is not stored on the server")


@pytest.mark.asyncio
async def test_epld_does_not_apply_to_other_platforms(pair: Pair, lone: Peer, monkeypatch) -> None:
    async def xe(_dev):
        return "cisco_xe"

    cid = await pair.upgraded(FIRST)
    monkeypatch.setattr(upgrades, "_resolve_device_type", xe)
    row = (await pair.phase(cid, "epld"))[FIRST]
    assert row["epld_status"] == "skipped" and lone.commands == []


@pytest.mark.asyncio
async def test_epld_on_a_pair_goes_one_at_a_time_primary_first(pair: Pair) -> None:
    rows = await pair.phase(await pair.upgraded(FIRST, SECOND), "epld")
    assert pair.eplds == [FIRST, SECOND]
    assert {row["epld_status"] for row in rows.values()} == {"completed"}
    assert json.loads(rows[FIRST]["epld_state"]) == {"vpcs": ["vpc 50"], "peer_vpcs": ["vpc 50"], "step": "passed"}


@pytest.mark.asyncio
async def test_epld_waits_for_a_healthy_pair_and_no_confirmation_lifts_it(pair: Pair) -> None:
    second = pair.switches[SECOND]
    cid = await pair.upgraded(FIRST, SECOND)
    second.version = "10.5(4)"  # the peer-link is down on both
    rows = await pair.phase(cid, "epld", FIRST)
    assert (rows[FIRST]["epld_status"], rows[FIRST]["phase"]) == ("held", "epld_waiting")
    assert "vPC peer-link: down" in rows[FIRST]["error_message"]
    assert (await db.get_upgrade_campaign(cid))["status"] == "epld_partial"
    assert not upgrades._waits_for_peer(rows[FIRST])
    # Healthy again: both, in their order.
    second.version = "10.6(2)"
    rows = await pair.phase(cid, "epld")
    assert pair.eplds == [FIRST, SECOND] and {r["epld_status"] for r in rows.values()} == {"completed"}


@pytest.mark.asyncio
async def test_epld_first_peer_that_waits_keeps_the_second_waiting(pair: Pair, monkeypatch) -> None:
    cid = await pair.upgraded(FIRST, SECOND)
    real = upgrades._epld_pair_gate

    async def gate(conn, dev, *args):
        assert dev["ip_address"] == FIRST, "the second switch must not get here"
        refusal, lacks, up = await real(conn, dev, *args)
        return refusal, [*lacks, "vPC peer-link: down"], up

    monkeypatch.setattr(upgrades, "_epld_pair_gate", gate)
    rows = await pair.phase(cid, "epld")
    assert pair.eplds == []
    assert {row["epld_status"] for row in rows.values()} == {"held"}
    assert "goes first" in rows[SECOND]["error_message"]


@pytest.mark.asyncio
async def test_epld_second_peer_waits_until_the_first_ones_vpcs_are_back(pair: Pair, monkeypatch) -> None:
    first, second = pair.switches[FIRST], pair.switches[SECOND]

    def went() -> None:
        pair.eplds.append(FIRST)
        first.link = "down"

    first.on_epld = went  # type: ignore[assignment]
    cid = await pair.upgraded(FIRST, SECOND)
    rows = await pair.phase(cid, "epld")
    assert pair.eplds == [FIRST]
    assert (rows[FIRST]["epld_status"], rows[SECOND]["epld_status"]) == ("completed", "held")
    assert f"vpc 50 is not up again on {FIRST}" in rows[SECOND]["error_message"]
    # Read from what is stored, as after a restart of Plexus: still waiting.
    rows = await pair.phase(cid, "epld", SECOND)
    assert pair.eplds == [FIRST] and rows[SECOND]["epld_status"] == "held"

    # Within the wait it goes on by itself.
    monkeypatch.setattr(upgrades, "EPLD_PAIR_WAIT", 30)
    real, looks = upgrades._epld_pair_gate, []

    async def gate(*args):
        looks.append(1)
        if len(looks) == 3:
            first.link = "up"
        return await real(*args)

    monkeypatch.setattr(upgrades, "_epld_pair_gate", gate)
    rows = await pair.phase(cid, "epld", SECOND)
    assert len(looks) == 3 and pair.eplds == [FIRST, SECOND]
    assert rows[SECOND]["epld_status"] == "completed"
    assert second.epld == "0x5"


@pytest.mark.asyncio
async def test_epld_cancelled_while_it_waits_sends_nothing(pair: Pair, monkeypatch) -> None:
    pair.switches[FIRST].on_epld = lambda: setattr(pair.switches[FIRST], "link", "down")  # type: ignore[assignment]
    monkeypatch.setattr(upgrades, "EPLD_PAIR_WAIT", 30)
    cid = await pair.upgraded(FIRST, SECOND)
    second = next(d for d in await db.get_upgrade_devices(cid) if d["ip_address"] == SECOND)
    real = upgrades._epld_pair_gate

    async def gate(conn, dev, *args):
        if dev["ip_address"] == SECOND:
            await db.update_upgrade_device(second["id"], epld_status="cancelled")
            pair.switches[FIRST].link = "up"
        return await real(conn, dev, *args)

    monkeypatch.setattr(upgrades, "_epld_pair_gate", gate)
    rows = await pair.phase(cid, "epld")
    assert rows[SECOND]["epld_status"] == "cancelled"
    assert _epld_installs(pair.switches[SECOND]) == []


@pytest.mark.asyncio
async def test_epld_first_peer_that_failed_blocks_the_second(pair: Pair) -> None:
    first = pair.switches[FIRST]
    first.epld_boots = "0x04"
    cid = await pair.upgraded(FIRST)
    other = await pair.upgraded(SECOND)
    await pair.phase(cid, "epld")
    rows = await pair.phase(other, "epld")  # across campaigns, from what is stored
    assert "did not pass Upgrade EPLD" in rows[SECOND]["error_message"]
    assert pair.eplds == [FIRST]
    # The first one again, then the second goes.
    first.epld_boots = "0x5"
    await pair.phase(cid, "epld")
    rows = await pair.phase(other, "epld")
    assert pair.eplds == [FIRST, FIRST, SECOND] and rows[SECOND]["epld_status"] == "completed"


@pytest.mark.asyncio
async def test_epld_first_peer_that_failed_in_the_same_run_leaves_the_second_alone(pair: Pair) -> None:
    pair.switches[FIRST].epld_boots = "0x04"
    rows = await pair.phase(await pair.upgraded(FIRST, SECOND), "epld")
    assert pair.eplds == [FIRST]
    assert rows[SECOND]["epld_status"] == "failed" and rows[SECOND]["activate_status"] == "pending"
    assert "not touched" in rows[SECOND]["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("took", [True, False])
async def test_epld_cut_off_by_a_restart_is_checked_before_the_second_goes(pair: Pair, took: bool) -> None:
    """Plexus stopped while the first switch reloaded for its EPLDs."""
    first = pair.switches[FIRST]

    def stop() -> None:
        pair.eplds.append(FIRST)
        raise Stopped

    first.on_epld = stop  # type: ignore[assignment]
    cid = await pair.upgraded(FIRST, SECOND)
    with contextlib.suppress(Stopped):
        await pair.phase(cid, "epld")
    rows = {d["ip_address"]: d for d in await db.get_upgrade_devices(cid)}
    assert (rows[FIRST]["epld_status"], json.loads(rows[FIRST]["epld_state"])["step"]) == ("running", "sent")
    first.on_epld = lambda: pair.eplds.append(FIRST)  # type: ignore[assignment]

    # Neither step touches the second one before the first is looked at.
    rows = await pair.phase(cid, "epld", SECOND)
    assert "was cut off; run Upgrade EPLD on it first" in rows[SECOND]["error_message"]
    assert pair.eplds == [FIRST]

    if took:
        first.epld = "0x5"
        first.link = "down"  # it is not back in the pair yet
        rows = await pair.phase(cid, "epld")
        assert (rows[FIRST]["epld_status"], rows[SECOND]["epld_status"]) == ("completed", "held")
        first.link = "up"
    rows = await pair.phase(cid, "epld")
    assert pair.eplds == ([FIRST, SECOND] if took else [FIRST, FIRST, SECOND])
    assert {row["epld_status"] for row in rows.values()} == {"completed"}


@pytest.mark.asyncio
async def test_epld_cut_off_that_shows_other_versions_is_not_done(pair: Pair) -> None:
    cid = await pair.upgraded(FIRST, SECOND)
    first = pair.switches[FIRST]
    first.epld = "0x5"
    first.replies["show version module 1 epld"] = "MI FPGA                 0x4\nIO FPGA                 0x9\n"
    rows = await pair.phase(cid, "epld")
    assert "MI FPGA is 0x4, not 0x5" in rows[FIRST]["error_message"]
    assert pair.eplds == [] and rows[SECOND]["epld_status"] == "failed"


@pytest.mark.asyncio
async def test_epld_and_activate_never_run_on_a_pair_at_once(pair: Pair) -> None:
    one, two = await pair.upgraded(FIRST), await pair.upgraded(SECOND)
    busy: list[str] = []
    real = upgrades._device_epld

    async def step(campaign_id, dev, *args):
        assert busy == []
        busy.append(dev["ip_address"])
        await asyncio.sleep(0.05)
        await real(campaign_id, dev, *args)
        busy.remove(dev["ip_address"])

    upgrades._device_epld = step
    try:
        await asyncio.gather(pair.phase(one, "epld"), pair.phase(two, "epld"))
    finally:
        upgrades._device_epld = real
    assert sorted(pair.eplds) == [FIRST, SECOND]
    assert pair.says("Waiting: its vPC pair is being upgraded")


@pytest.mark.asyncio
async def test_epld_waits_for_a_peer_whose_activate_was_cut_off(pair: Pair) -> None:
    one, two = await pair.upgraded(FIRST), await pair.upgraded(SECOND)
    (device,) = await db.get_upgrade_devices(one)
    key = "10/00005e00530a/00005e005311-00005e005312"
    await db.update_upgrade_device(device["id"], pair_key=key, activate_status="running")
    rows = await pair.phase(two, "epld")
    assert "was cut off; run Activate or Verify on it first" in rows[SECOND]["error_message"]
    assert pair.eplds == []


@pytest.mark.asyncio
async def test_activate_waits_for_a_peer_cut_off_in_its_epld_upgrade(pair: Pair) -> None:
    one, two = await pair.upgraded(FIRST), await pair.campaign(SECOND)  # SECOND still runs the old release
    (device,) = await db.get_upgrade_devices(one)
    key = "10/00005e00530a/00005e005311-00005e005312"
    await db.update_upgrade_device(device["id"], pair_key=key, epld_state='{"step": "sent"}')
    rows = await pair.phase(two, "activate")
    assert "The EPLD upgrade of its vPC peer" in rows[SECOND]["error_message"]
    assert pair.installs == []


@pytest.mark.asyncio
async def test_a_new_install_starts_the_epld_step_over(pair: Pair, lone: Peer) -> None:
    lone.steady = True
    cid = await pair.campaign(FIRST)
    (device,) = await db.get_upgrade_devices(cid)
    await db.update_upgrade_device(device["id"], epld_status="completed", epld_state='{"step": "passed"}')
    row = (await pair.phase(cid, "activate"))[FIRST]
    assert pair.installs == [FIRST] and row["verify_status"] == "completed"
    assert (row["epld_status"], row["epld_state"]) == ("pending", "{}")


# ── A whole campaign: inventory, image library, state reads, all real ───────

EARLIER = "nxos64-cs.10.5.4.M.bin"
STATE_REPLIES = {
    **NXOS_OUTPUT,
    "show module": CHASSIS.format(card="ok", standby="ha-standby"),
    "show system redundancy status": _redundancy("HA standby"),
    "show environment": NXOS_OUTPUT["show environment"].replace("Not Ok", "Ok").replace("Shutdown", "Ok"),
}


class Chassis(Switch):
    """Answers every command itself; only its reload takes no time."""

    def __init__(self) -> None:
        super().__init__()
        self.files[EARLIER] = CONTENT  # the release it runs, kept for recovery
        self.standby_files[EARLIER] = CONTENT
        self.replies.update(STATE_REPLIES)

    def answer(self, command: str) -> str:
        for name in self.files:
            path = f"bootflash:{name}"
            known = {
                f"show file {path} md5sum": MD5 + "\n",
                f"show incompatibility-all nxos {path}": self.replies[COMPATIBILITY],
                f"show install all impact nxos {path}": self.replies[IMPACT],
            }
            if command in known:
                self.commands.append(command)
                return known[command]
        return super().answer(command)


@pytest.mark.asyncio
async def test_a_whole_campaign_there_and_back(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    switch = Chassis()
    group = await db.create_group("lab")
    host = await db.add_host(group, "lab-nx-01", IP, device_type="cisco_nxos")
    for name, version in ((IMAGE, "10.6(2)"), (EARLIER, "10.5(4)")):
        (tmp_path / name).write_bytes(CONTENT)
        await db.create_upgrade_image(name, name, SIZE, MD5, "", version, "nxos", "", "admin")

    async def connect(*_args, **_kwargs):
        return Session(switch)

    def file_transfer(_conn, *, dest_file, file_system, **_kwargs):
        switch.copies.append({"file": dest_file, "file_system": file_system})
        switch.files[dest_file] = CONTENT

    monkeypatch.setattr(upgrades, "_connect_device", connect)
    monkeypatch.setattr(upgrades, "file_transfer", file_transfer, raising=False)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda name: str(tmp_path / name))
    monkeypatch.setattr(upgrades, "BACKUPS_DIR", str(tmp_path / "backups"))
    _no_waiting(monkeypatch, connect)

    async def campaign(image: str) -> dict:
        """Every phase of a campaign for ``image``, each from what is stored."""
        options = {"hold_before_commit": True, "check_interval": 0}
        # The pattern of an IOS-XE image also matches: that image is not for this switch.
        await db.create_upgrade_image(f"cat9k-{image}", "", 1, "", "", "", "iosxe", "", "admin")
        images = {"C93180YC-FX": f"cat9k-{image}", "C93180": image}
        cid = await db.create_upgrade_campaign(image, "", images, options, "admin")
        did = await db.add_upgrade_device(cid, host, IP, "lab-nx-01")
        for phase in ("prestage", "transfer", "verify_prestage", "activate", "verify"):
            await upgrades._run_phase(cid, phase, await db.get_upgrade_devices(cid), {}, list(images.items()), options)
            row = await db.get_upgrade_device(did)
            assert row["error_message"] == "", phase
        assert [row[f"{p}_status"] for p in ("prestage", "transfer", "activate", "verify")] == ["completed"] * 4
        assert (row["target_image"], row["state_verdict"], row["phase"]) == (image, "passed", "verified")
        before, after = await db.get_upgrade_state_captures(did)
        assert before["id"] != after["id"] and "failed" not in (before["status"], after["status"])
        state = await db.get_upgrade_before_state(did)
        assert {name for name, area in state.items() if area["status"] == "ok"} >= set(NXOS_ITEMS)
        return row

    assert (await campaign(IMAGE))["current_version"] == "10.6(2)"
    assert switch.copies == [{"file": IMAGE, "file_system": "bootflash:"}]

    # Rolling back is a campaign with the earlier image, which is still there.
    switch.boots = "10.5(4)"
    assert (await campaign(EARLIER))["current_version"] == "10.5(4)"
    assert len(switch.copies) == 1

    assert _installs(switch) == [f"install all nxos {PATH}", f"install all nxos bootflash:{EARLIER}"]
    # Besides the two installs, nothing but reads and saves.
    others = [c for c in switch.commands if not c.startswith(("show ", "dir ", "install all nxos bootflash:"))]
    assert set(others) == {SAVE, "y"} and others.count("y") == 2


@pytest.fixture
def changed_name_rules(monkeypatch) -> None:
    """The driver as a later release could have it. A migration must do what it
    did when it was written, whatever the driver says by then."""
    monkeypatch.setattr(CiscoNXOSDriver, "image_platform", "later")
    monkeypatch.setattr(CiscoNXOSDriver, "epld_image_platform", "later_epld")
    monkeypatch.setattr(CiscoNXOSDriver, "upgrade_claims_file", lambda self, name: "iosxe" in name)
    monkeypatch.setattr(CiscoNXOSDriver, "upgrade_image_version", lambda self, name: "later")
    monkeypatch.setattr(CiscoNXOSDriver, "upgrade_epld_image_version", lambda self, name: "later")


@pytest.mark.asyncio
async def test_an_epld_image_stored_as_software_is_corrected(changed_name_rules) -> None:
    async def add(name: str, version: str, platform: str) -> int:
        return await db.create_upgrade_image(name, name, 1, "", "", version, platform, "", "admin")

    ids = {
        await add(EPLD_IMAGE, "10.5.2", "iosxe"): ("nxos_epld", "10.5(2)"),
        await add("n9000-epld.7.0.3.I7.9.img", "", ""): ("nxos_epld", "7.0(3)I7(9)"),
        await add("n9000-epld.10.4.3.F.img", "typed in", "nxos"): ("nxos_epld", "typed in"),
        await add(IMAGE, "10.6(2)", "nxos"): ("nxos", "10.6(2)"),
        await add("cat9k_iosxe.17.15.05.SPA.bin", "17.15.05", "iosxe"): ("iosxe", "17.15.05"),
    }
    migration = importlib.import_module("routes.migrations.0233_upgrade_epld_step")
    for _ in range(2):  # run again, it changes nothing
        conn = await db.get_db()
        try:
            await migration.up(conn)
        finally:
            await conn.close()
        rows = {row["id"]: (row["platform"], row["version"]) for row in await db.get_all_upgrade_images()}
        assert rows == ids


@pytest.mark.parametrize("mapped", [["C93180"], {"C93180": 5}, {" ": EPLD_IMAGE}, {"C93180": ""}])
def test_a_bad_epld_image_map_is_refused(mapped) -> None:
    with pytest.raises(upgrades.HTTPException) as refused:
        upgrades._normalise_options({"epld_image_map": mapped})
    assert refused.value.status_code == 400
    assert upgrades._normalise_options({"epld_image_map": {"C93180": EPLD_IMAGE}})["epld_image_map"]


@pytest.mark.asyncio
async def test_an_image_stored_before_nxos_had_a_platform_is_corrected(changed_name_rules) -> None:
    async def add(name: str, version: str, platform: str = "iosxe") -> int:
        return await db.create_upgrade_image(name, name, 1, "", "", version, platform, "", "admin")

    ids = {
        await add(IMAGE, "10.6.2"): ("nxos", "10.6(2)"),
        await add("nxos.7.0.3.I7.9.bin", "", ""): ("nxos", "7.0(3)I7(9)"),
        await add("nxos.9.3.16.bin", "typed in"): ("nxos", "typed in"),
        await add("nxos64-cs.10.6.3s.F.bin", "10.6.3"): ("nxos", "10.6(3s)"),
        await add("nxos-renamed.10.6.2.bin", "10.6.2"): ("nxos", "10.6.2"),
        await add(EPLD_IMAGE, "10.5.2"): ("nxos", "10.5.2"),
        await add("cat9k_iosxe.17.15.05.SPA.bin", "17.15.05"): ("iosxe", "17.15.05"),
    }
    migration = importlib.import_module("routes.migrations.0232_nxos_image_platform")
    for _ in range(2):  # run again, it changes nothing
        conn = await db.get_db()
        try:
            await migration.up(conn)
        finally:
            await conn.close()
        rows = {row["id"]: (row["platform"], row["version"]) for row in await db.get_all_upgrade_images()}
        assert rows == ids
