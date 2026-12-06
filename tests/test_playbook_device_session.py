"""The device session the built-in job tasks share.

``templates/playbooks/_common.py`` opens one SSH session per device for
every task that changes devices. It gives a device more time to answer than
Netmiko's defaults, keeps a record of what the device sent, reads a show
command again when the device answered but the answer was not recognised,
and reports a failure as that device's error line.

Every name and address below is invented.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import threading

import pytest
import templates.playbooks  # noqa: F401 - registers the tasks
import templates.playbooks._common as common
from netcontrol import job_inputs
from routes.runner import BasePlaybook, execute_playbook, get_playbook_class

IP = "192.0.2.21"
HOST = {"id": 1, "hostname": "sw1", "ip_address": IP, "device_type": "cisco_ios"}
CREDENTIALS = {"username": "u", "password": "p", "secret": ""}
SWITCHPORT = "Name: Gi0/1\nAdministrative Mode: static access\nAccess Mode VLAN: 1 (default)\n"

# The tasks that open device sessions, with inputs and commands that take
# each one to its change step.
TASKS = [
    ("netflow_enable.py", {"collector_ip": "192.0.2.10", "collector_port": 2055}, None),
    ("snmpv3_configurator.py", {}, ["snmp-server group EXAMPLE v3 priv"]),
    ("template_configurator.py", {}, ["snmp-server location lab", "ntp server 192.0.2.1"]),
    ("vlan1_destroyer.py", {}, ["switchport access vlan 999"]),
]


class ReadTimeout(Exception):
    """Stands in for Netmiko's: the text it waited for did not come in time."""


def _read_timeout() -> ReadTimeout:
    # Netmiko follows its first sentence with general advice.
    return ReadTimeout("Pattern not detected: 'sw1\\#' in output.\n\nThings you might try to fix this:\n1. ...")


class FakeConn:
    """A Netmiko connection: records its calls, and writes what the 'device'
    sends into the session log it was opened with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.log = kwargs.get("session_log")
        self.global_cmd_verify = kwargs.get("global_cmd_verify")
        self.read_timeout_override = None
        self.calls: list[tuple[str, object, dict]] = []
        # Per method: what the device sends before each failing call.
        self.failures: dict[str, list[str]] = {}
        self.disconnected = False
        self.enable_check_threads: list[int] = []
        self.disconnect_threads: list[int] = []

    def device_sends(self, text: str) -> None:
        if self.log is not None:
            self.log.write(text.encode())

    def _call(self, name: str, arg, kwargs: dict) -> str:
        seen = dict(kwargs, override=self.read_timeout_override, verify=self.global_cmd_verify)
        self.calls.append((name, arg, seen))
        pending = self.failures.get(name)
        if pending:
            self.device_sends(pending.pop(0))
            raise _read_timeout()
        self.device_sends(f"{arg or name}\nok\nsw1#")
        if name == "send_command" and "switchport" in str(arg):
            return SWITCHPORT
        return f"<{name}>"

    def named(self, name: str) -> list[tuple[object, dict]]:
        return [(arg, kw) for called, arg, kw in self.calls if called == name]

    def check_enable_mode(self) -> bool:
        # A blocking read in Netmiko: it must not run on the event loop.
        self.enable_check_threads.append(threading.get_ident())
        return True

    def find_prompt(self) -> str:
        return "sw1#"

    def send_command(self, cmd, **kwargs):
        return self._call("send_command", cmd, kwargs)

    def send_config_set(self, cmds, **kwargs):
        return self._call("send_config_set", list(cmds), kwargs)

    def save_config(self):
        return self._call("save_config", None, {})

    def disconnect(self) -> None:
        # The logout waits on the device: it must not run on the event loop.
        self.disconnect_threads.append(threading.get_ident())
        self.disconnected = True


@pytest.fixture
def device(monkeypatch):
    """The live path of ``_common`` against a fake device. ``device.conn``
    is the connection of the last session; ``device.prepare`` runs on each
    new connection before the task uses it."""

    class Device:
        conn: FakeConn | None = None
        prepare = staticmethod(lambda conn: None)

    def connect(**kwargs):
        Device.conn = FakeConn(**kwargs)
        Device.conn.device_sends("Example banner\nsw1#")
        Device.prepare(Device.conn)
        return Device.conn

    monkeypatch.setattr(common, "NETMIKO_AVAILABLE", True)
    monkeypatch.setattr(common, "ConnectHandler", connect)
    monkeypatch.setattr(common, "NetmikoReadTimeout", ReadTimeout)
    return Device


class _Task(BasePlaybook):
    filename = "example_task.py"


async def _session(work, inputs: dict | None = None) -> list:
    """The events of one device session that runs ``work(pb, session)``."""
    pb = _Task()
    pb.inputs = inputs or {}

    def bound(session):
        return work(pb, session)

    return [ev async for ev in common.run_device_session(pb, IP, "sw1", "cisco_ios", CREDENTIALS, bound)]


async def _show_version(pb, session):
    output = await session.show("show version")
    yield pb.log_info(output, host="sw1")


async def _push_and_save(pb, session):
    await session.configure(["ntp server 192.0.2.1"])
    await session.save()
    yield pb.log_success("Finished processing sw1.", host="sw1")


# ── Time ─────────────────────────────────────────────────────────────────────


async def test_commands_get_the_long_time_limit(device):
    events = await _session(_push_and_save)
    conn = device.conn
    assert conn.named("send_config_set")[0][1]["read_timeout"] == common.COMMAND_READ_TIMEOUT
    # The save takes longest: its limit is set for the save and put back.
    assert conn.named("save_config")[0][1]["override"] == common.SAVE_READ_TIMEOUT
    assert conn.read_timeout_override is None
    assert [e.level for e in events] == ["success", "success"]
    assert conn.disconnected

    await _session(_show_version)
    assert device.conn.named("send_command")[0][1]["read_timeout"] == common.COMMAND_READ_TIMEOUT


@pytest.mark.parametrize("filename,params,commands", TASKS)
async def test_every_task_gives_the_device_the_long_time_limit(device, monkeypatch, filename, params, commands):
    cls = get_playbook_class(filename)
    monkeypatch.setattr(importlib.import_module(cls.__module__), "NETMIKO_AVAILABLE", True)

    result = await execute_playbook(cls, [HOST], CREDENTIALS, commands, False, None, params)

    conn = device.conn
    assert result.status == "success"
    assert conn.named("send_config_set") and conn.named("save_config")
    for name in ("send_command", "send_config_set"):
        for arg, seen in conn.named(name):
            assert seen.get("read_timeout") == common.COMMAND_READ_TIMEOUT, (filename, name, arg)
    assert [seen["override"] for _arg, seen in conn.named("save_config")] == [common.SAVE_READ_TIMEOUT]


# ── A failure is the device's error line ─────────────────────────────────────


@pytest.mark.parametrize("filename,params,commands", TASKS)
async def test_every_task_reports_a_failed_push_as_the_device_error(device, monkeypatch, filename, params, commands):
    cls = get_playbook_class(filename)
    monkeypatch.setattr(importlib.import_module(cls.__module__), "NETMIKO_AVAILABLE", True)
    # The device takes the first line and then sends nothing more.
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_config_set=["sw1(config)#ntp ser"]))
    events = []

    async def collect(event):
        events.append(event)

    result = await execute_playbook(cls, [HOST], CREDENTIALS, commands, False, collect, params)

    assert result.status == "failed"
    errors = [e for e in events if e.level == "error" and e.host == "sw1"]
    first_line = errors[0].message.splitlines()[0]
    assert first_line.startswith("Error configuring sw1 (192.0.2.21) after commands were sent")
    assert "may not be saved" in first_line
    assert "Pattern not detected: 'sw1\\#' in output." in first_line
    assert "Things you might try" not in errors[0].message
    assert "Traceback" not in errors[0].message
    assert not device.conn.named("save_config")
    assert device.conn.disconnected


async def test_error_line_quotes_the_last_device_output_only_with_the_session_log(device):
    device.prepare = staticmethod(
        lambda conn: conn.failures.update(send_command=["show version\nDestination filename [example]? "])
    )

    events = await _session(_show_version, {"session_log": True})

    error = next(e for e in events if e.level == "error")
    first_line, _, rest = error.message.partition("\n")
    assert first_line == "Error configuring sw1 (192.0.2.21): Pattern not detected: 'sw1\\#' in output."
    assert rest.startswith("Last output from the device:\n")
    assert rest.rstrip().endswith("Destination filename [example]?")
    # The device asked a question: reading again would not help.
    assert len(device.conn.named("send_command")) == 1

    # Without the opt-in the line says what failed, and that output was held back.
    events = await _session(_show_version)
    error = next(e for e in events if e.level == "error")
    assert error.message.splitlines() == [
        "Error configuring sw1 (192.0.2.21): Pattern not detected: 'sw1\\#' in output. "
        "The device's output is withheld: 'Log the device session' at launch adds it."
    ]
    assert "Destination filename" not in error.message and "Example banner" not in error.message


async def test_error_line_says_when_relaxed_matching_may_help(device):
    async def push(pb, session):
        await session.configure(["ntp server 192.0.2.1"])
        yield pb.log_success("Finished processing sw1.", host="sw1")

    answered = "ntp server 192.0.2.1\n%SYS-5-CONFIG_I: example\nsw1(config)#"
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_config_set=[answered]))
    first_line = (await _session(push))[-1].message.splitlines()[0]
    assert "The device's last output is a prompt" in first_line
    assert "Relaxed prompt matching" in first_line
    # A push is never sent a second time.
    assert len(device.conn.named("send_config_set")) == 1

    # Already relaxed: nothing more to suggest.
    first_line = (await _session(push, {"relaxed_matching": True}))[-1].message.splitlines()[0]
    assert "Relaxed prompt matching" not in first_line


# ── Relaxed prompt matching ──────────────────────────────────────────────────


async def test_show_command_is_read_again_when_the_device_answered(device):
    answered = "show version\nExample Software, Version 1.0\nsw1#"
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_command=[answered]))

    events = await _session(_show_version)

    first, second = device.conn.named("send_command")
    assert "expect_string" not in first[1]
    assert second[0] == "show version"
    assert second[1]["expect_string"] == common.ANY_PROMPT
    assert second[1]["cmd_verify"] is False
    assert second[1]["read_timeout"] == common.COMMAND_READ_TIMEOUT
    assert [e.level for e in events] == ["success", "warn", "info"]
    assert "show version" in events[1].message and events[1].host == "sw1"


async def test_show_command_is_not_read_again_when_the_device_went_silent(device):
    # The command was echoed and nothing followed.
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_command=["show version\n"]))

    events = await _session(_show_version)

    assert len(device.conn.named("send_command")) == 1
    assert [e.level for e in events] == ["success", "error"]
    assert "Relaxed prompt matching" not in events[-1].message


async def test_save_is_tried_again_without_the_echo_check(device):
    device.prepare = staticmethod(lambda conn: conn.failures.update(save_config=["write memory\n[OK]\nsw1#"]))

    events = await _session(_push_and_save)

    first, second = device.conn.named("save_config")
    assert first[1]["verify"] is None and second[1]["verify"] is False
    assert second[1]["override"] == common.SAVE_READ_TIMEOUT
    assert device.conn.global_cmd_verify is None
    assert [e.level for e in events] == ["success", "warn", "success"]


async def test_relaxed_matching_input_turns_the_echo_check_off(device):
    await _session(_push_and_save)
    assert "global_cmd_verify" not in device.conn.kwargs

    await _session(_push_and_save, {"relaxed_matching": True})
    assert device.conn.kwargs["global_cmd_verify"] is False


# ── Session log ──────────────────────────────────────────────────────────────


async def test_session_log_input_adds_the_session_to_the_job_log(device):
    events = await _session(_show_version)
    assert not [e for e in events if e.message.startswith("Device session")]

    events = await _session(_show_version, {"session_log": True})
    record = events[-1]
    assert (record.level, record.host) == ("info", "sw1")
    assert record.message == "Device session:\nExample banner\nsw1#show version\nok\nsw1#"


async def test_session_log_follows_the_error_of_a_failed_session(device):
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_command=["show version\r\n"]))

    events = await _session(_show_version, {"session_log": True})

    assert [e.level for e in events] == ["success", "error", "info"]
    assert events[-1].message == "Device session:\nExample banner\nsw1#show version"


async def test_session_log_covers_a_failed_login(device, monkeypatch):
    def refuse(**kwargs):
        kwargs["session_log"].write(b"Example banner\nPassword: ")
        raise common.NetmikoAuthenticationException("refused")

    monkeypatch.setattr(common, "ConnectHandler", refuse)

    events = await _session(_show_version, {"session_log": True})

    assert [e.level for e in events] == ["error", "info"]
    assert events[-1].message == "Device session:\nExample banner\nPassword:"


def test_session_record_keeps_the_end_of_a_long_session(monkeypatch):
    monkeypatch.setattr(common, "_TRANSCRIPT_BYTES", 10)
    record = common.SessionRecord()
    record.write(b"0123456789")
    assert (record.text(), record.truncated) == ("0123456789", False)
    record.write(b"abc\r\n")
    assert (record.text(), record.truncated) == ("56789abc", True)


async def test_session_log_says_when_it_is_cut(device, monkeypatch):
    monkeypatch.setattr(common, "_TRANSCRIPT_BYTES", 16)
    events = await _session(_show_version, {"session_log": True})
    assert events[-1].message.startswith("Device session (the end of it; the start was dropped):\n")


# ── A silent step ────────────────────────────────────────────────────────────

# The heartbeat interval in these tests; a slow step lasts several of them.
BEAT = 0.03
WAITING = re.compile(r"Still waiting for sw1 \(192\.0\.2\.21\) to answer: \d+s so far\.")


@pytest.fixture
def heartbeat(monkeypatch):
    monkeypatch.setattr(common, "SESSION_HEARTBEAT_SECONDS", BEAT)


def _is_heartbeat(event) -> bool:
    return event.message.startswith("Still waiting for ")


async def _slow_show(pb, session):
    await asyncio.sleep(BEAT * 5)
    output = await session.show("show version")
    yield pb.log_info(output, host="sw1")


async def test_a_silent_step_gets_waiting_lines_before_its_event(device, heartbeat):
    events = await _session(_slow_show)

    beats = [e for e in events if _is_heartbeat(e)]
    assert len(beats) >= 2
    assert events[0].level == "success"
    assert events[1 : 1 + len(beats)] == beats
    assert events[-1].message == "<send_command>"
    for beat in beats:
        assert (beat.level, beat.host) == ("info", "sw1")
        assert WAITING.fullmatch(beat.message)
        # The executor counts a device as done from this text.
        assert "Finished processing" not in beat.message

    # A step that answers in time gets none.
    events = await _session(_show_version)
    assert not [e for e in events if _is_heartbeat(e)]


async def test_waiting_line_quotes_the_device_only_with_the_session_log(device, heartbeat):
    events = await _session(_slow_show, {"session_log": True})
    beat = next(e for e in events if _is_heartbeat(e))
    first_line, _, rest = beat.message.partition("\n")
    assert WAITING.fullmatch(first_line)
    assert rest == "Last output from the device:\nExample banner\nsw1#"

    events = await _session(_slow_show)
    beat = next(e for e in events if _is_heartbeat(e))
    assert "\n" not in beat.message and "Example banner" not in beat.message


async def test_a_failure_after_waiting_lines_is_the_same_device_error(device, heartbeat):
    device.prepare = staticmethod(
        lambda conn: conn.failures.update(send_command=["show version\nDestination filename [example]? "])
    )
    expected = (await _session(_show_version))[-1]

    events = await _session(_slow_show)

    assert [e.level for e in events if not _is_heartbeat(e)] == ["success", "error"]
    assert any(_is_heartbeat(e) for e in events)
    assert events[-1].level == "error"
    assert events[-1].message == expected.message


async def test_notices_still_come_before_the_event_that_follows_them(device, heartbeat):
    answered = "show version\nExample Software, Version 1.0\nsw1#"
    device.prepare = staticmethod(lambda conn: conn.failures.update(send_command=[answered]))

    async def show_then_wait(pb, session):
        output = await session.show("show version")
        await asyncio.sleep(BEAT * 4)
        yield pb.log_info(output, host="sw1")

    events = [e for e in await _session(show_then_wait) if not _is_heartbeat(e)]

    assert [e.level for e in events] == ["success", "warn", "info"]
    assert "show version" in events[1].message


async def test_cancelling_the_job_during_a_step_leaves_nothing_running(device, heartbeat):
    started = asyncio.Event()
    step_cancelled = asyncio.Event()
    events: list = []

    async def never_answers(pb, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            step_cancelled.set()
            raise
        yield pb.log_info("never", host="sw1")

    async def consume():
        pb = _Task()
        pb.inputs = {}
        async for ev in common.run_device_session(
            pb, IP, "sw1", "cisco_ios", CREDENTIALS, lambda session: never_answers(pb, session)
        ):
            events.append(ev)

    job = asyncio.create_task(consume())
    await started.wait()
    await asyncio.sleep(BEAT * 3)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job

    assert step_cancelled.is_set()
    assert any(_is_heartbeat(e) for e in events)
    assert device.conn.disconnected
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_closing_the_session_early_during_a_step_leaves_nothing_running(device, heartbeat):
    step_cancelled = asyncio.Event()

    async def never_answers(pb, session):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            step_cancelled.set()
            raise
        yield pb.log_info("never", host="sw1")

    pb = _Task()
    pb.inputs = {}
    session = common.run_device_session(
        pb, IP, "sw1", "cisco_ios", CREDENTIALS, lambda session: never_answers(pb, session)
    )
    assert (await anext(session)).level == "success"
    assert _is_heartbeat(await anext(session))
    await session.aclose()

    assert step_cancelled.is_set()
    assert device.conn.disconnected
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_enable_mode_check_does_not_block_the_event_loop(device):
    await _session(_show_version)
    threads = device.conn.enable_check_threads
    assert threads and threading.get_ident() not in threads


async def test_logout_does_not_block_the_event_loop(device):
    await _session(_show_version)
    threads = device.conn.disconnect_threads
    assert threads and threading.get_ident() not in threads


async def test_logout_after_a_post_connect_error_does_not_block_the_event_loop(device):
    def no_prompt() -> str:
        raise OSError("socket closed")

    device.prepare = staticmethod(lambda conn: setattr(conn, "find_prompt", no_prompt))

    events = await _session(_show_version)

    assert [e.level for e in events] == ["error"]
    assert "Post-connect error" in events[0].message
    threads = device.conn.disconnect_threads
    assert threads and threading.get_ident() not in threads


# ── The inputs ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("filename", [task[0] for task in TASKS])
def test_every_task_offers_the_session_inputs(filename):
    schema = job_inputs.normalize_schema(get_playbook_class(filename).parameters_schema)
    fields = {field["name"]: field for field in schema}
    for name in ("session_log", "relaxed_matching"):
        assert fields[name]["type"] == "boolean"
        assert fields[name]["default"] is False
        assert fields[name]["required"] is False
