"""
_common.py - Shared helpers for playbooks.

This module is intentionally underscore-prefixed so the playbook
auto-loader in ``__init__.py`` skips it.  It contains plumbing that
would otherwise be copy-pasted across every playbook:

* a single source of truth for ``NETMIKO_AVAILABLE`` and the Netmiko
  exception classes,
* a ``connect_device`` helper that builds the device dict, opens the
  connection, handles timeout/auth errors, and yields the appropriate
  LogEvents,
* ``run_device_session``, the way a task works on one device: it
  connects, hands the task a ``DeviceSession`` (longer time limits than
  Netmiko's, a second reading of a show command the device did answer),
  reports a failure as that device's error line, says the device is still
  being waited for while a step is silent and, when the job asks for it,
  adds the record of the session to the job log,
* a ``pin_snmp_engine_id`` helper used by the SNMP-touching playbooks
  to keep SNMPv3 keys valid across config changes,
* a ``simulate_connect`` helper that mimics a real connection (with an
  occasional fake timeout) for development without devices.

Playbooks remain ordinary ``BasePlaybook`` subclasses; these helpers
simply remove the boilerplate so each playbook's file shows what is
*unique* to that workflow.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import random
import re
import threading
from collections.abc import AsyncGenerator, Buffer, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from routes.runner import BasePlaybook, LogEvent

# Copied into each host task and heartbeat iterator, never set by job inputs.
fix_runner: ContextVar[Any] = ContextVar("fix_runner", default=None)

# Netmiko is optional: when it isn't installed (typical in dev),
# playbooks fall back to simulation mode.  We import it once here so
# every playbook can read the same flag instead of repeating the try/except.
try:
    from netmiko import ConnectHandler
    from netmiko.exceptions import (
        NetmikoAuthenticationException,
        NetmikoTimeoutException,
        ReadTimeout as NetmikoReadTimeout,
    )

    NETMIKO_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without netmiko
    ConnectHandler = None  # type: ignore[assignment]
    NetmikoAuthenticationException = Exception  # type: ignore[assignment,misc]
    NetmikoTimeoutException = Exception  # type: ignore[assignment,misc]
    NETMIKO_AVAILABLE = False

    class NetmikoReadTimeout(Exception):  # type: ignore[no-redef]
        """Never raised without Netmiko; a class of its own so that
        ``except NetmikoReadTimeout`` does not catch every error."""


# Default Netmiko keepalive/banner timeouts used by every playbook.
DEFAULT_TIMEOUT = 30
DEFAULT_BANNER_TIMEOUT = 30

# How long a device gets to answer one command. Netmiko's defaults (10 s
# for a show command, 15 s for a configuration line) are too short for a
# busy switch, or for one that filters its whole running configuration.
# It is a limit, not a delay: the command returns when the prompt does.
COMMAND_READ_TIMEOUT = 120

# Writing the configuration to startup is the slowest step, on a stack above
# all. Netmiko's own limit for it depends on the platform (100 s on Cisco).
SAVE_READ_TIMEOUT = 300

# Any prompt: the device's output ends in ">" or "#".
ANY_PROMPT = r"[>#]\s*$"

# A session record keeps the end of a long session.
_TRANSCRIPT_BYTES = 256 * 1024

# How much of the device's last output an error line quotes.
_ERROR_TAIL_LINES = 5
_ERROR_TAIL_CHARS = 600

# A device step can take minutes (a save may wait SAVE_READ_TIMEOUT twice).
# While it does, the device gets a line in the job log this often, so that
# the job does not look stuck.
SESSION_HEARTBEAT_SECONDS = 30

SESSION_LOG_INPUT = "session_log"
_SESSION_LOG_LABEL = "Log the device session"
RELAXED_INPUT = "relaxed_matching"
_RELAXED_LABEL = "Relaxed prompt matching"

# The inputs a task that opens device sessions offers at launch
# (``parameters_schema``); ``run_device_session`` reads them.
SESSION_INPUTS: list[dict] = [
    {
        "name": SESSION_LOG_INPUT,
        "type": "boolean",
        "label": _SESSION_LOG_LABEL,
        "default": False,
        "help": (
            "Adds everything each device sent during its session to the job log. It can hold configuration secrets."
        ),
    },
    {
        "name": RELAXED_INPUT,
        "type": "boolean",
        "label": _RELAXED_LABEL,
        "default": False,
        "help": (
            "Does not wait for the device to repeat each command. For a device "
            "that fails with 'Pattern not detected' although it answers."
        ),
    },
]

# Probability used in simulation mode to mimic a flaky network.
SIMULATED_TIMEOUT_RATE = 0.08


def build_device_dict(
    ip: str,
    device_type: str,
    credentials: dict,
) -> dict[str, Any]:
    """Assemble the kwargs Netmiko's ``ConnectHandler`` expects.

    Centralized so every playbook uses the same shape (host, username,
    password, secret fallback, and the standard timeouts).
    """
    return {
        "device_type": device_type,
        "host": ip,
        "username": credentials.get("username"),
        "password": credentials.get("password"),
        # Fall back to the login password if no enable secret was provided.
        "secret": credentials.get("secret") or credentials.get("password"),
        "timeout": DEFAULT_TIMEOUT,
        "banner_timeout": DEFAULT_BANNER_TIMEOUT,
    }


@asynccontextmanager
async def connect_device(
    pb: BasePlaybook,
    ip: str,
    hostname: str,
    device_type: str,
    credentials: dict,
    *,
    record: io.BufferedIOBase | None = None,
    relaxed: bool = False,
    trusted_keys: list[str] | None = None,
) -> AsyncGenerator[tuple[Any | None, list[LogEvent]]]:
    """Async context manager that opens a Netmiko connection.

    ``record`` receives everything the device sends (Netmiko's session
    log, with the login password and the enable secret masked).
    ``relaxed`` turns off the wait for the echo of each command, for the
    whole session.

    Usage:
        async with connect_device(self, ip, hostname, dt, creds) as (conn, events):
            for ev in events:
                yield ev
            if conn is None:
                return  # connection failed; the error event is already in `events`
            ...use conn...

    On entry it tries to connect, drops into enable mode, and reports a
    "Connected to ..." success event.  On any failure it leaves
    ``conn`` as ``None`` and puts the appropriate error event in
    ``events`` so the caller can simply yield them and bail out.

    On exit it always disconnects cleanly if a connection was opened.
    """
    events: list[LogEvent] = []
    conn: Any = None
    device = build_device_dict(ip, device_type, credentials)
    guard = fix_runner.get()
    if guard:
        trusted_keys = guard.host_keys
    if trusted_keys is not None:
        device.update(ssh_strict=True, system_host_keys=True, port=22)
    if record is not None:
        device["session_log"] = record
    if relaxed:
        device["global_cmd_verify"] = False

    try:
        # Netmiko is blocking, so push it onto a worker thread to keep
        # the playbook's async loop responsive.
        conn = await asyncio.to_thread(ConnectHandler, **device)
    except NetmikoTimeoutException:
        events.append(pb.log_error(f"TIMEOUT connecting to {ip} - skipping.", host=hostname))
    except NetmikoAuthenticationException:
        events.append(pb.log_error(f"AUTH FAILED for {ip} - skipping.", host=hostname))
    except Exception as exc:  # noqa: BLE001 - surface any other failure to the UI
        events.append(pb.log_error(f"Connection error for {ip}: {exc}", host=hostname))

    if conn is not None:
        try:
            if trusted_keys is not None:
                from netcontrol.fix_operations import digest

                key = conn.remote_conn.get_transport().get_remote_server_key()
                if digest(key.get_base64()) not in trusted_keys:
                    raise RuntimeError("The SSH identity changed.")
            # Many show/config commands require enable mode; promote if needed.
            if not await asyncio.to_thread(conn.check_enable_mode):
                await asyncio.to_thread(conn.enable)
            # Strip the trailing prompt char so the success message is clean.
            prompt = (await asyncio.to_thread(conn.find_prompt)).replace("#", "").replace(">", "").strip()
            events.append(pb.log_success(f"Connected to {prompt} ({ip})", host=hostname))
        except Exception as exc:  # noqa: BLE001
            events.append(pb.log_error(f"Post-connect error for {ip}: {exc}", host=hostname))
            try:
                await asyncio.to_thread(conn.disconnect)
            finally:
                conn = None

    try:
        yield conn, events
    finally:
        # Always release the SSH session, even if the caller raised. The
        # logout waits on the device, so it runs on a worker thread too.
        if conn is not None:
            try:
                await asyncio.to_thread(conn.disconnect)
            except Exception:  # noqa: BLE001 - disconnect failures are non-fatal
                pass


class SessionRecord(io.BufferedIOBase):
    """What a device sent during one session, kept in memory: the sink of
    Netmiko's session log. A long session keeps its last
    ``_TRANSCRIPT_BYTES``."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._lock = threading.Lock()  # Netmiko writes from a worker thread
        self.written = 0
        self.truncated = False

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer, /) -> int:
        chunk = bytes(data)
        with self._lock:
            self._data += chunk
            self.written += len(chunk)
            excess = len(self._data) - _TRANSCRIPT_BYTES
            if excess > 0:
                del self._data[:excess]
                self.truncated = True
        return len(chunk)

    def text(self, since: int = 0) -> str:
        """The record as text, without the blank space at its end; from
        ``since`` (an earlier value of ``written``) when given."""
        with self._lock:
            data = bytes(self._data[-(self.written - since) :]) if self.written > since else b""
        text = data.decode("utf-8", errors="replace")
        return text.replace("\r\n", "\n").replace("\r", "").rstrip()

    def last_output(self) -> str:
        """The end of the record as the lines that follow a log message
        (its last ``_ERROR_TAIL_LINES`` lines, at most ``_ERROR_TAIL_CHARS``);
        empty when the device sent nothing."""
        last = "\n".join(self.text().splitlines()[-_ERROR_TAIL_LINES:])[-_ERROR_TAIL_CHARS:]
        return f"\nLast output from the device:\n{last}" if last else ""

    def event(self, pb: BasePlaybook, hostname: str) -> LogEvent | None:
        """The whole record as one job log line; ``None`` when the device
        sent nothing."""
        text = self.text()
        if not text:
            return None
        cut = " (the end of it; the start was dropped)" if self.truncated else ""
        return pb.log_info(f"Device session{cut}:\n{text}", host=hostname)


def _save_config(conn: Any, *, verify_echo: bool) -> None:
    """``conn.save_config()`` under ``SAVE_READ_TIMEOUT``. Netmiko's save
    takes no time limit and no echo switch, so both are set on the
    connection for the call and put back."""
    limit = getattr(conn, "read_timeout_override", None)
    echo = getattr(conn, "global_cmd_verify", None)
    conn.read_timeout_override = SAVE_READ_TIMEOUT
    if not verify_echo:
        conn.global_cmd_verify = False
    try:
        conn.save_config()
    finally:
        conn.read_timeout_override = limit
        conn.global_cmd_verify = echo


class DeviceSession:
    """One device's SSH session, as a task uses it.

    * ``show``, ``configure`` and ``save`` give the device
      ``COMMAND_READ_TIMEOUT`` (``SAVE_READ_TIMEOUT`` for the save) instead
      of Netmiko's defaults.
    * When Netmiko gives up on a show command or on the save although the
      device's last output is a prompt, the step is done once more with the
      strict checks off: up to any prompt, without the wait for the echo.
      Both are safe to send twice. A configuration push is not, and is
      never sent again: its error line names the relaxed input instead.
    * ``notices`` are the warnings of those second attempts;
      ``run_device_session`` puts them in the log.
    """

    def __init__(
        self,
        pb: BasePlaybook,
        conn: Any,
        ip: str,
        hostname: str,
        record: SessionRecord,
        *,
        relaxed: bool = False,
        log_output: bool = False,
    ) -> None:
        self.conn = conn
        self.ip = ip
        self.hostname = hostname
        self.record = record
        # Configuration was sent, and not (yet) written to startup.
        self.changed = False
        self.saved = False
        self.notices: list[LogEvent] = []
        self._pb = pb
        self._relaxed = relaxed
        # The operator's opt-in to device output in the job log.
        self._log_output = log_output

    def _answered(self, since: int = 0) -> bool:
        """True when the device's output (from ``since``) ends in a prompt:
        it answered and waits for the next command."""
        return re.search(ANY_PROMPT, self.record.text(since)) is not None

    async def show(self, command: str) -> str:
        """The output of a show command."""
        mark = self.record.written
        try:
            return str(await asyncio.to_thread(self.conn.send_command, command, read_timeout=COMMAND_READ_TIMEOUT))
        except NetmikoReadTimeout:
            if not self._answered(mark):
                raise
        self.notices.append(
            self._pb.log_warn(
                f"The device answered '{command}', but not in the form expected. Reading it again, up to any prompt.",
                host=self.hostname,
            )
        )
        return str(
            await asyncio.to_thread(
                self.conn.send_command,
                command,
                expect_string=ANY_PROMPT,
                cmd_verify=False,
                read_timeout=COMMAND_READ_TIMEOUT,
            )
        )

    async def configure(self, commands: list[str]) -> str:
        """Send configuration lines; the device's output."""
        guard = fix_runner.get()
        if guard:
            output = []
            for index, command in enumerate(commands):
                await guard.before_write()
                self.changed, self.saved = True, False
                output.append(str(await asyncio.to_thread(
                    self.conn.send_config_set, [command], enter_config_mode=index == 0,
                    exit_config_mode=index == len(commands) - 1, read_timeout=COMMAND_READ_TIMEOUT,
                )))
            return "\n".join(output)
        self.changed, self.saved = True, False
        return str(await asyncio.to_thread(self.conn.send_config_set, commands, read_timeout=COMMAND_READ_TIMEOUT))

    async def save(self) -> None:
        """Write the running configuration to startup."""
        guard = fix_runner.get()
        if guard:
            await guard.before_write()
            await asyncio.to_thread(_save_config, self.conn, verify_echo=True)
            self.saved = True
            return
        mark = self.record.written
        try:
            await asyncio.to_thread(_save_config, self.conn, verify_echo=True)
        except NetmikoReadTimeout:
            if not self._answered(mark):
                raise
            self.notices.append(
                self._pb.log_warn(
                    "The device answered the save, but not in the form expected. "
                    "Saving again without the wait for the command's echo.",
                    host=self.hostname,
                )
            )
            await asyncio.to_thread(_save_config, self.conn, verify_echo=False)
        self.saved = True

    def take_notices(self) -> list[LogEvent]:
        notices, self.notices = self.notices, []
        return notices

    def error_event(self, exc: Exception) -> LogEvent:
        """A failure of the session as the device's error line.

        The first line says what failed and whether configuration may be
        left unsaved on the device: the job summary repeats that line. The
        device's last output follows it when the operator opted in to the
        session log; it can hold secrets, so without that the line only says
        it was withheld.
        """
        timed_out = isinstance(exc, NetmikoReadTimeout)
        # Netmiko follows its first sentence with general advice.
        text = str(exc).split("\n\n")[0] if timed_out else str(exc)
        detail = " ".join(text.split()).rstrip(".") or type(exc).__name__
        unsaved = (
            " after commands were sent (part of the configuration may be on the device and may not be saved)"
            if self.changed and not self.saved
            else ""
        )
        hint = ""
        if timed_out and not self._relaxed and self._answered():
            hint = f" The device's last output is a prompt: '{_RELAXED_LABEL}' at launch may help."
        message = f"Error configuring {self.hostname} ({self.ip}){unsaved}: {detail}.{hint}"
        last = self.record.last_output()
        if last and not self._log_output:
            message += f" The device's output is withheld: '{_SESSION_LOG_LABEL}' at launch adds it."
        elif last:
            message += last
        return self._pb.log_error(message, host=self.hostname)


async def _with_heartbeat(
    events: AsyncGenerator[LogEvent],
    interval: float,
    beat: Callable[[int], LogEvent],
) -> AsyncGenerator[LogEvent]:
    """The events of ``events``, with ``beat(seconds)`` in between each time
    ``events`` has produced nothing for ``interval`` seconds (``seconds``
    since its last event, or since it started).

    One step of ``events`` runs as a task that each heartbeat waits on
    again, never a second one beside it. An error of ``events`` is raised
    here as it is. When this generator is closed or cancelled while a step
    runs, the step is cancelled and awaited and ``events`` is closed, so
    that nothing is left running.
    """
    loop = asyncio.get_running_loop()
    last = loop.time()
    step: asyncio.Future[LogEvent] | None = None
    try:
        while True:
            step = asyncio.ensure_future(anext(events))
            while not (await asyncio.wait({step}, timeout=interval))[0]:
                yield beat(int(loop.time() - last))
            done, step = step, None
            try:
                event = done.result()
            except StopAsyncIteration:
                return
            last = loop.time()
            yield event
    finally:
        if step is not None:
            step.cancel()
            # Its outcome no longer matters; retrieving it keeps asyncio from
            # warning that an exception was never retrieved.
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await step
        await events.aclose()


async def run_device_session(
    pb: BasePlaybook,
    ip: str,
    hostname: str,
    device_type: str,
    credentials: dict,
    work: Callable[[DeviceSession], AsyncGenerator[LogEvent]],
) -> AsyncGenerator[LogEvent]:
    """Connect to one device and run ``work(session)`` on it.

    ``work`` is an async generator of the task's log events. An error it
    raises ends this device only, as the device's error line. While it is
    silent for ``SESSION_HEARTBEAT_SECONDS``, an info line says the device
    is still being waited for. The job's inputs ``SESSION_INPUTS`` choose
    relaxed prompt matching and whether the record of the session is added
    to the job log; with the record on, the waiting line also quotes the
    end of it.
    """
    options = pb.inputs or {}
    relaxed = bool(options.get(RELAXED_INPUT))
    # Device output reaches the job log only on the operator's opt-in: it
    # can hold secrets.
    log_output = bool(options.get(SESSION_LOG_INPUT))
    record = SessionRecord()

    def still_waiting(seconds: int) -> LogEvent:
        message = f"Still waiting for {hostname} ({ip}) to answer: {seconds}s so far."
        if log_output:
            message += record.last_output()
        return pb.log_info(message, host=hostname)

    async with connect_device(pb, ip, hostname, device_type, credentials, record=record, relaxed=relaxed) as (
        conn,
        events,
    ):
        for ev in events:
            yield ev
        if conn is not None:
            session = DeviceSession(pb, conn, ip, hostname, record, relaxed=relaxed, log_output=log_output)
            try:
                # Closed here, not left to the garbage collector, when the job
                # is cancelled or the caller stops early: a step may be running.
                steps = _with_heartbeat(work(session), SESSION_HEARTBEAT_SECONDS, still_waiting)
                async with contextlib.aclosing(steps):
                    async for ev in steps:
                        for notice in session.take_notices():
                            yield notice
                        yield ev
            except Exception as exc:  # noqa: BLE001 - reported against this device
                yield session.error_event(exc)
            for notice in session.take_notices():
                yield notice
    # After the disconnect, so that the record holds the whole session; a
    # login that failed is in it too.
    if log_output:
        logged = record.event(pb, hostname)
        if logged is not None:
            yield logged


async def pin_snmp_engine_id(
    pb: BasePlaybook,
    session: DeviceSession,
    hostname: str,
    driver: Any,
) -> AsyncGenerator[LogEvent]:
    """Pin the device's current SNMP engine ID before SNMP changes.

    Cisco IOS regenerates the engine ID when certain ``snmp-server``
    lines are added or removed.  Because SNMPv3 auth/priv keys are
    *localized* to the engine ID, regeneration silently invalidates
    every existing user - monitoring then breaks until the keys are
    re-cut.  Reading the current engine ID and pinning it with the
    driver-supplied pin command keeps the keys valid across the change.

    Drivers whose platform persists the engine ID by default (e.g.
    NX-OS) return an empty ``snmpv3_engine_id_show_command()``; the
    helper short-circuits in that case and emits an info-level event
    so the operator can see why the step was skipped.
    """
    show_cmd = driver.snmpv3_engine_id_show_command()
    if not show_cmd:
        yield pb.log_info(
            f"{driver.display_name}: engine ID is platform-managed; skipping pin.",
            host=hostname,
        )
        return
    try:
        output = await session.show(show_cmd)
        # Typical output: "Local SNMP engineID: 80000009030050568D9CDFC0"
        match = re.search(r"[Ll]ocal\s+.*[Ee]ngine\s*ID[:\s]+([0-9A-Fa-f]+)", output)
        if not match:
            yield pb.log_info(
                "Could not detect SNMP engine ID - skipping pin.",
                host=hostname,
            )
            return
        engine_id = match.group(1).strip()
        pin_cmd = driver.snmpv3_engine_id_pin_command(engine_id)
        if not pin_cmd:
            yield pb.log_info(
                f"{driver.display_name}: engine ID {engine_id} is not pinnable; skipping.",
                host=hostname,
            )
            return
        yield pb.log_info(
            f"Pinning SNMP engine ID ({engine_id}) to prevent SNMPv3 key invalidation.",
            host=hostname,
        )
        await session.configure([pin_cmd])
    except Exception as exc:  # noqa: BLE001
        yield pb.log_warn(f"Could not pin SNMP engine ID: {exc}", host=hostname)


async def simulate_connect(
    pb: BasePlaybook,
    ip: str,
    hostname: str,
) -> AsyncGenerator[LogEvent]:
    """Pretend to open a connection for dev/testing without real devices.

    Sleeps a short random interval, occasionally yields a fake timeout
    error (controlled by ``SIMULATED_TIMEOUT_RATE``), and otherwise
    yields a "Connected to ..." success event.

    Callers should treat the first yielded ``error`` event as a signal
    to ``return`` from their host loop (mirroring the real connect
    helper's contract).
    """
    await asyncio.sleep(random.uniform(0.2, 0.6))
    if random.random() < SIMULATED_TIMEOUT_RATE:
        yield pb.log_error(f"TIMEOUT connecting to {ip} - skipping.", host=hostname)
        return
    yield pb.log_success(f"Connected to {hostname} ({ip})", host=hostname)
