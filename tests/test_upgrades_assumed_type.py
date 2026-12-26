"""A switch whose device type nobody recorded is taken as IOS XE only when it
says so itself: any other one gets no command but ``show version``."""

from types import SimpleNamespace

import pytest
import routes.database as db
from netcontrol.routes import upgrades

IP = "192.0.2.10"
IMAGE = "cat9k_iosxe.17.15.05.SPA.bin"
IOS_XE = "Cisco IOS XE Software, Version 17.12.04"
NX_OS = "Cisco Nexus Operating System (NX-OS) Software\n  NXOS: version 10.5(3)"
ASA = "Cisco Adaptive Security Appliance Software Version 9.18(3)"
CLASSIC_IOS = "Cisco IOS Software, C2960X Software (C2960X-UNIVERSALK9-M), Version 15.2(7)E"

# Phase -> the call, and the status column it reports in.
PHASES = {
    "prestage": (upgrades._device_prestage, "prestage_status"),
    "transfer": (upgrades._device_transfer, "transfer_status"),
    "check status": (upgrades._device_verify_prestage, "transfer_status"),
    "activate": (upgrades._device_activate, "activate_status"),
    "verify": (upgrades._device_verify, "verify_status"),
    "cpld": (upgrades._device_cpld, "cpld_status"),
}


class _Conn:
    """Answers ``show version`` only; anything else is a command too many."""

    def __init__(self, show_version: str | Exception) -> None:
        self.show_version = show_version
        self.commands: list[str] = []
        self.closed = False

    def send_command(self, cmd: str, **_kwargs) -> str:
        self.commands.append(cmd)
        if cmd != "show version":
            raise AssertionError(f"sent to a switch of unknown type: {cmd}")
        if isinstance(self.show_version, Exception):
            raise self.show_version
        return self.show_version

    def __getattr__(self, name):
        raise AssertionError(f"used on a switch of unknown type: {name}")

    def disconnect(self) -> None:
        self.closed = True


def _device(**fields) -> dict:
    # Every earlier step done, as a campaign that ran before this check has it.
    done = {"transfer_status": "completed", "activate_status": "completed", "verify_status": "completed"}
    return {"id": 5, "ip_address": IP, "hostname": "", "host_id": None, "target_image": IMAGE, **done, **fields}


@pytest.fixture
def rec(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    record = SimpleNamespace(updates={}, conn=None, connected_as=[])

    async def update(_dev_id, **fields):
        record.updates.update(fields)

    async def nothing(*_args, **_kwargs):
        return None

    async def connect(*_args, device_type="", **_kwargs):
        record.connected_as.append(device_type)
        return record.conn

    monkeypatch.setattr(db, "update_upgrade_device", update)
    monkeypatch.setattr(upgrades, "_emit", nothing)
    monkeypatch.setattr(upgrades, "_emit_device_status", nothing)
    monkeypatch.setattr(upgrades, "_connect_device", connect)
    return record


def _hosts(monkeypatch: pytest.MonkeyPatch, answer: dict | None | Exception) -> None:
    async def get_host(_host_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(db, "get_host", get_host)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
async def test_typed_nxos_switch_gets_no_iosxe_command(rec: SimpleNamespace, phase: str) -> None:
    run, column = PHASES[phase]
    rec.conn = _Conn(NX_OS)
    await run(1, _device(), {}, [("9", IMAGE)], {})
    assert rec.conn.commands == ["show version"] and rec.conn.closed
    # Check status reaches no verdict: it keeps what Transfer recorded.
    assert rec.updates[column] == ("completed" if phase == "check status" else "failed")
    error = rec.updates["error_message"]
    assert "not in the inventory" in error and "reports cisco_nxos" in error
    assert "with device type cisco_nxos" in error


@pytest.mark.asyncio
async def test_typed_nxos_switch_gets_no_commit(rec: SimpleNamespace) -> None:
    rec.conn = _Conn(NX_OS)
    await upgrades._device_commit(1, _device(phase="awaiting_commit"), {}, {})
    assert rec.conn.commands == ["show version"]
    assert rec.updates["phase"] == "awaiting_commit"
    assert "reports cisco_nxos" in rec.updates["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ("", "does not say that it runs IOS XE"),
        (OSError("Socket is closed"), "does not say that it runs IOS XE"),
        (ASA, "Plexus cannot upgrade that platform"),
    ],
)
async def test_typed_switch_that_does_not_report_iosxe_is_refused(rec: SimpleNamespace, answer, said: str) -> None:
    rec.conn = _Conn(answer)
    await upgrades._device_prestage(1, _device(), {}, [("9", IMAGE)], {})
    assert rec.conn.commands == ["show version"]
    assert rec.updates["prestage_status"] == "failed"
    assert said in rec.updates["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [RuntimeError("database is down"), None, {"id": 7, "device_type": ""}])
async def test_inventory_switch_with_unread_type_is_asked(
    monkeypatch: pytest.MonkeyPatch, rec: SimpleNamespace, answer
) -> None:
    _hosts(monkeypatch, answer)
    rec.conn = _Conn(NX_OS)
    await upgrades._device_activate(1, _device(host_id=7), {}, [("9", IMAGE)], {})
    assert rec.connected_as == ["cisco_xe"]
    assert rec.conn.commands == ["show version"]
    assert "could not be read from the inventory" in rec.updates["error_message"]
    assert "Add it to the inventory" not in rec.updates["error_message"]


@pytest.mark.asyncio
async def test_typed_iosxe_switch_keeps_working() -> None:
    dev = _device()
    device_type = await upgrades._resolve_device_type(dev)
    conn = _Conn(IOS_XE)
    assert await upgrades._upgrade_device_type(conn, device_type, 1, dev) == "cisco_xe"


@pytest.mark.asyncio
async def test_typed_classic_ios_switch_gets_its_own_steps() -> None:
    dev = _device()
    device_type = await upgrades._resolve_device_type(dev)
    conn = _Conn(CLASSIC_IOS)
    assert await upgrades._upgrade_device_type(conn, device_type, 1, dev) == "cisco_ios"
    assert conn.commands == ["show version"]


@pytest.mark.asyncio
async def test_recorded_type_is_not_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    # A row read again after its type became known is no longer assumed.
    dev = _device(host_id=7, device_type_assumed=True)
    _hosts(monkeypatch, {"id": 7, "device_type": "cisco_nxos"})
    conn = _Conn(NX_OS)
    assert await upgrades._resolve_device_type(dev) == "cisco_nxos"
    assert await upgrades._upgrade_device_type(conn, "cisco_nxos", 1, dev) == "cisco_nxos"
    assert conn.commands == []
