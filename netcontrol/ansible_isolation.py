"""The app's side of an isolated Ansible run: the setting that decides where
a playbook runs, and the connection to the runner service on the host
(``deploy/plexus-runner-broker.py``).

The app never gets the Docker socket. It holds a unix socket of the runner
service, mounted read-only, for status, a fixed image check or a run.
One connection carries one request:

- the app sends one JSON line (the header) and, for a run, the transmit
  stream (``netcontrol.ansible_stream``) behind it;
- the service answers in frames: its own messages (``started``, ``refused``,
  ``ended``) and the worker's output, unread;
- the app may send the line ``cancel``; closing the connection stops the run
  as well. A run lives no longer than its connection.

Design: ``docs/superpowers/specs/2026-12-30-ansible-environments-design.md``.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import AsyncIterator

from netcontrol.ansible_stream import (
    FRAME_BROKER,
    FRAME_HEAD_BYTES,
    StreamError,
    decode_broker_message,
    decode_frame_head,
)

MODE_AUTO = "auto"
MODE_REQUIRED = "required"

PROTOCOL_VERSION = 1
# The environment every install has (the pins the release ships).
BUILTIN_ENVIRONMENT_ID = 0

DEFAULT_SOCKET_PATH = "/app/state/runner/broker.sock"

_CONNECT_TIMEOUT_SECONDS = 5.0
_HELLO_TIMEOUT_SECONDS = 10.0
# The worker writes a keep-alive line every 30 seconds while a playbook is
# quiet (the service's fixed command). Three missed intervals: the run is lost.
KEEPALIVE_SECONDS = 30.0
IDLE_TIMEOUT_SECONDS = KEEPALIVE_SECONDS * 3

NOT_ANSWERING = "the runner service does not answer on this server"


class BrokerUnavailable(Exception):
    """The runner service cannot be reached; the message says why."""


class BrokerClosed(Exception):
    """The connection ended before the service said how the run ended."""


class StopConfirmed(asyncio.CancelledError):
    """The broker confirmed that the isolated container is gone."""


class BrokerSilent(Exception):
    """Nothing arrived from the run for ``IDLE_TIMEOUT_SECONDS``."""


def isolation_mode() -> str:
    """``APP_ANSIBLE_ISOLATION``: ``required`` (an Ansible task runs isolated
    or not at all) or ``auto`` (isolated where the runner service answers,
    else inside the server as before). A typo must not disable isolation."""
    value = os.environ.get("APP_ANSIBLE_ISOLATION", "").strip().lower()
    return MODE_AUTO if value in ("", MODE_AUTO) else MODE_REQUIRED


def broker_socket_path() -> str:
    return os.environ.get("APP_ANSIBLE_BROKER_SOCKET", "").strip() or DEFAULT_SOCKET_PATH


def broker_expected() -> bool:
    """Whether this server is set up for a runner service: the folder its
    socket lives in exists (the compose install mounts it). A development
    run has none, and says nothing about it in a job log."""
    return os.path.isdir(os.path.dirname(broker_socket_path()))


async def _connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    opener = getattr(asyncio, "open_unix_connection", None)
    if opener is None:
        # Windows: no unix sockets in asyncio, and Ansible does not run there.
        raise BrokerUnavailable(NOT_ANSWERING)
    try:
        return await asyncio.wait_for(opener(broker_socket_path()), _CONNECT_TIMEOUT_SECONDS)
    except (OSError, TimeoutError) as exc:
        raise BrokerUnavailable(NOT_ANSWERING) from exc


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 2.0)
    except OSError, TimeoutError:
        writer.transport.abort()


async def _read_frame(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    try:
        head = await reader.readexactly(FRAME_HEAD_BYTES)
        kind, length = decode_frame_head(head)
        return kind, await reader.readexactly(length)
    except (asyncio.IncompleteReadError, OSError) as exc:
        raise BrokerClosed() from exc


async def hello() -> dict:
    """What the runner service says about itself: its version, the
    environments it can run and its limits. Raises ``BrokerUnavailable``."""
    reader, writer = await _connect()
    try:
        writer.write(json.dumps({"op": "hello", "protocol": PROTOCOL_VERSION}).encode("utf-8") + b"\n")
        await writer.drain()
        kind, payload = await asyncio.wait_for(_read_frame(reader), _HELLO_TIMEOUT_SECONDS)
        if kind != FRAME_BROKER:
            raise BrokerUnavailable(NOT_ANSWERING)
        answer = decode_broker_message(payload)
    except (BrokerClosed, StreamError, OSError, TimeoutError) as exc:
        raise BrokerUnavailable(NOT_ANSWERING) from exc
    finally:
        await _close(writer)
    if answer.get("type") != "hello" or answer.get("protocol") != PROTOCOL_VERSION:
        raise BrokerUnavailable("the runner service on this server is not the version this Plexus works with")
    return answer


def environment_of(answer: dict, environment_id: int = BUILTIN_ENVIRONMENT_ID) -> dict | None:
    """The environment ``environment_id`` in a ``hello`` answer, when the
    service can run it."""
    listed = answer.get("environments")
    for entry in listed if isinstance(listed, list) else []:
        if isinstance(entry, dict) and entry.get("id") == environment_id:
            return entry
    return None


class RunConnection:
    """One run on the runner service."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self._reading: asyncio.Task[tuple[bytes, bytes]] | None = None

    @classmethod
    async def open(cls, header: dict, payload: bytes) -> RunConnection:
        """Connect and hand over the run. Raises ``BrokerUnavailable``."""
        # A broker replaced after hello must refuse a checked run if it
        # predates image binding, rather than ignoring an unfamiliar field.
        op = "run_checked" if "expected_image" in header else "run"
        return await cls._request({**header, "op": op, "payload_bytes": len(payload)}, payload)

    @classmethod
    async def site(cls, header: dict, payload: bytes, device: socket.socket | None) -> RunConnection:
        """Older brokers must refuse, never ignore the network restriction."""
        return await cls._request({**header, "op": "run_site", "payload_bytes": len(payload)}, payload, device)

    @classmethod
    async def check(cls, environment_id: int, digest: str) -> RunConnection:
        """Ask the host to inspect a listed environment, never to run user input."""
        return await cls._request({"op": "check", "environment_id": environment_id, "digest": digest}, b"")

    @classmethod
    async def check_run(cls, environment_id: int, digest: str) -> RunConnection:
        """An offline probe restricted to the host's run list. Older brokers refuse it."""
        return await cls._request({"op": "check_run", "environment_id": environment_id, "digest": digest}, b"")

    @classmethod
    async def _request(cls, header: dict, payload: bytes, device: socket.socket | None = None) -> RunConnection:
        reader, writer = await _connect()
        try:
            request = {**header, "protocol": PROTOCOL_VERSION}
            line = json.dumps(request).encode("utf-8") + b"\n"
            if device is not None:
                # Send the descriptor with the first byte on this otherwise
                # unused Unix connection. Never ask the broker to dial out.
                send_fds = getattr(socket, "send_fds", None)
                with writer.get_extra_info("socket").dup() as channel:
                    if not send_fds or send_fds(channel, [line[:1]], [device.fileno()]) != 1:
                        raise OSError
                line = line[1:]
            writer.write(line)
            writer.write(payload)
            await asyncio.wait_for(writer.drain(), IDLE_TIMEOUT_SECONDS)
        except OSError as exc:
            writer.transport.abort()
            if header["op"] == "run_site":
                # A failed drain need not mean the broker got no payload.
                raise BrokerClosed() from exc
            raise BrokerUnavailable(NOT_ANSWERING) from exc
        except BaseException:
            # Don't flush a queued payload after the caller cancelled.
            writer.transport.abort()
            raise
        return cls(reader, writer)

    async def frames(self, idle_timeout: float = IDLE_TIMEOUT_SECONDS) -> AsyncIterator[tuple[bytes, bytes]]:
        """Each frame as it arrives, until the service's ``ended`` or
        ``refused`` message (which is still yielded). Raises ``BrokerClosed``
        when the connection ends first, ``BrokerSilent`` when nothing comes
        for ``idle_timeout`` and ``StreamError`` for a frame that is not one."""
        while True:
            # A stop can interrupt a read after its header. Resume that same
            # frame when draining for confirmation, never interpret worker
            # output in the middle of a frame as a broker acknowledgement.
            if self._reading is None:
                self._reading = asyncio.create_task(_read_frame(self._reader))
            try:
                kind, payload = await asyncio.wait_for(asyncio.shield(self._reading), idle_timeout)
            except TimeoutError as exc:
                raise BrokerSilent() from exc
            self._reading = None
            yield kind, payload
            if kind == FRAME_BROKER and decode_broker_message(payload).get("type") in ("ended", "refused"):
                return

    async def cancel(self, wait_seconds: float) -> bool:
        """Ask the service to stop the run and give it ``wait_seconds`` to
        say it did. The service finishes the stop alone when that runs out:
        closing the connection has the same effect as ``cancel``."""
        try:
            async with asyncio.timeout(wait_seconds):
                self._writer.write(b"cancel\n")
                await self._writer.drain()
                async for kind, payload in self.frames(idle_timeout=wait_seconds):
                    if kind == FRAME_BROKER:
                        message = decode_broker_message(payload)
                        if message.get("type") == "refused" or (
                                message.get("type") == "ended" and message.get("stopped") is True):
                            return True
        except BrokerClosed, BrokerSilent, StreamError, OSError, TimeoutError:
            pass
        return False

    async def close(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
        await _close(self._writer)
