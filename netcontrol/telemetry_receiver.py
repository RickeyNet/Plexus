"""Streaming telemetry receiver: model-driven telemetry dialed out by devices.

A device with a telemetry subscription opens a gRPC connection to Plexus
and streams its samples: the Cisco gRPC dial-out service
(``mdt_dialout.gRPCMdtDialout/MdtDialout``, the transport ``grpc-tcp`` of
Cisco IOS XE) carrying self-describing key-value GPB (``encode-kvgpb``).
Cisco IOS XE is mapped first; the paths read (any other path is counted
and ignored):

- ``Cisco-IOS-XE-interfaces-oper:interfaces/interface`` (or its
  ``/statistics`` child): the interface counters, stored as a poll's are
  (``metrics_engine.compute_interface_rates``, ``store_interface_ts_from_poll``,
  ``store_interface_error_metrics_from_poll``: ``interface_ts``,
  ``interface_stats``, ``interface_error_stats`` and the error-rate
  ``metric_samples``). Only the interfaces the host monitors are kept
  (``interface_choices.filter_monitored``). The counters are the device's
  64-bit ones, the same the SNMP poll reads, so they share the poll's
  counter source and each feeds the other's rate baseline.
- ``Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization``: ``cpu_percent``
  (its five-minute average, as the poll's Cisco CPU OID).
- ``Cisco-IOS-XE-memory-oper:memory-statistics/memory-statistic``: the
  ``Processor`` pool as ``memory_percent``, ``memory_used_mb`` and
  ``memory_total_mb``.

The protobuf messages are decoded here, by field number
(``_fields``): no generated code and no protobuf package.

**Off by default.** The switches are ``telemetry_enabled`` and
``telemetry_port`` (57500) of ``state.EVENT_RECEIVER_CONFIG``, applied by
``metrics_engine.apply_event_receiver_config``.

**Who may send.** The listener source guard (``listener_sources.GUARDS
["telemetry"]``): a stream whose peer is not an allowed source is refused at
its start, and each message takes a token of the per-source rate limit
(``telemetry_rate_limit``). Samples are stored only for a source that is an
inventory host address. No TLS yet: the stream is clear text, as a UDP trap
is.

Messages are decoded on the event loop (a message is at most
``MAX_MESSAGE_BYTES``) and queued (``QUEUE_MAX``; a full queue drops the
message and counts it); one writer task stores them in arrival order.
"""

from __future__ import annotations

import asyncio
import logging
import struct
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import interface_choices, listener_sources
from netcontrol.task_supervision import supervise_task

LOGGER = logging.getLogger("plexus.telemetry")

LISTENER = "telemetry"
DEFAULT_PORT = 57500
SERVICE = "mdt_dialout.gRPCMdtDialout"
METHOD = "MdtDialout"
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_CONCURRENT_STREAMS = 1000
QUEUE_MAX = 1000
# A device clock further than this from Plexus's: the sample is timed now.
MAX_CLOCK_SKEW_SECONDS = 300
# How deep nested fields are decoded (a message nesting deeper is refused).
MAX_DEPTH = 32

# Listen on every interface (IPv6 and IPv4); tests rebind it to loopback.
BIND_HOST = "[::]"

# Interface type names of the IOS XE model (``iana-iftype-<name>``) -> ifType.
_IF_TYPES = {
    "ethernet-csmacd": 6,
    "iso88023-csmacd": 7,
    "ppp": 23,
    "sw-loopback": 24,
    "softwareloopback": 24,
    "prop-virtual": 53,
    "propvirtual": 53,
    "tunnel": 131,
    "l2vlan": 135,
    "l3ipvlan": 136,
    "ieee8023ad-lag": 161,
}

# IOS XE statistics leaf -> the poll's if_details key.
_STAT_FIELDS = {
    "in-octets": "in_octets",
    "out-octets": "out_octets",
    "in-errors": "in_errors",
    "out-errors": "out_errors",
    "in-discards": "in_discards",
    "out-discards": "out_discards",
    "in-crc-errors": "in_crc_errors",
    "in-broadcast-pkts": "in_broadcast_pkts",
    "out-broadcast-pkts": "out_broadcast_pkts",
    "in-multicast-pkts": "in_multicast_pkts",
    "out-multicast-pkts": "out_multicast_pkts",
}

PATH_INTERFACES = "interfaces/interface"
PATH_INTERFACE_STATS = "interfaces/interface/statistics"
PATH_CPU = "cpu-usage/cpu-utilization"
PATH_MEMORY = "memory-statistics/memory-statistic"
PATHS: tuple[str, ...] = (PATH_INTERFACES, PATH_INTERFACE_STATS, PATH_CPU, PATH_MEMORY)


class DecodeError(ValueError):
    """A message that is not valid protobuf (or nests too deep)."""


# ── Protobuf wire format ─────────────────────────────────────────────────────


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise DecodeError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise DecodeError("varint too long")


def _fields(data: bytes) -> list[tuple[int, int, Any]]:
    """The fields of one protobuf message: ``(number, wire type, value)``;
    a varint as an int, a 64- or 32-bit field as its raw bytes, a
    length-delimited field as bytes."""
    out: list[tuple[int, int, Any]] = []
    pos = 0
    end = len(data)
    while pos < end:
        key, pos = _varint(data, pos)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise DecodeError("field number 0")
        value: int | bytes
        if wire == 0:
            value, pos = _varint(data, pos)
        elif wire == 1:
            value, pos = data[pos : pos + 8], pos + 8
        elif wire == 2:
            length, pos = _varint(data, pos)
            value, pos = data[pos : pos + length], pos + length
        elif wire == 5:
            value, pos = data[pos : pos + 4], pos + 4
        else:
            raise DecodeError(f"wire type {wire}")
        if pos > end:
            raise DecodeError("truncated field")
        out.append((number, wire, value))
    return out


def _zigzag(value: int) -> int:
    return (value >> 1) ^ -(value & 1)


def _signed64(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


def decode_dialout_args(data: bytes) -> tuple[int, bytes, str]:
    """``MdtDialoutArgs``: (ReqId, data, errors)."""
    req_id, payload, errors = 0, b"", ""
    for number, wire, value in _fields(data):
        if number == 1 and wire == 0:
            req_id = _signed64(value)
        elif number == 2 and wire == 2:
            payload = bytes(value)
        elif number == 3 and wire == 2:
            errors = bytes(value).decode("utf-8", "replace")
    return req_id, payload, errors


def _telemetry_field(data: bytes, depth: int) -> tuple[str, Any, list]:
    """One ``TelemetryField``: (name, value, children)."""
    if depth > MAX_DEPTH:
        raise DecodeError("nested too deep")
    name = ""
    value: Any = None
    children: list = []
    for number, wire, raw in _fields(data):
        if number == 2 and wire == 2:
            name = bytes(raw).decode("utf-8", "replace")
        elif number == 4 and wire == 2:
            value = bytes(raw)
        elif number == 5 and wire == 2:
            value = bytes(raw).decode("utf-8", "replace")
        elif number == 6 and wire == 0:
            value = bool(raw)
        elif number in (7, 8) and wire == 0:
            value = raw
        elif number in (9, 10) and wire == 0:
            value = _zigzag(raw)
        elif number == 11 and wire == 1:
            value = struct.unpack("<d", raw)[0]
        elif number == 12 and wire == 5:
            value = struct.unpack("<f", raw)[0]
        elif number == 15 and wire == 2:
            children.append(_telemetry_field(bytes(raw), depth + 1))
    return name, value, children


def _to_dict(children: list) -> dict[str, Any]:
    """Children as a dict: a container as a nested dict, a repeated name as a list."""
    out: dict[str, Any] = {}
    for name, value, kids in children:
        item = _to_dict(kids) if kids else value
        if name in out:
            if not isinstance(out[name], list):
                out[name] = [out[name]]
            out[name].append(item)
        else:
            out[name] = item
    return out


@dataclass
class TelemetryMessage:
    node_id: str = ""
    subscription: str = ""
    encoding_path: str = ""
    msg_timestamp_ms: int = 0
    # Each row: its keys and content merged into one dict.
    rows: list[dict[str, Any]] = field(default_factory=list)
    # The message carried compact GPB (data_gpb), which is not decoded.
    compact: bool = False


def decode_telemetry(data: bytes) -> TelemetryMessage:
    """A ``Telemetry`` message with its key-value GPB rows. A row of the
    keys / content form (each top-level field holding ``keys`` and
    ``content``) is merged into one dict; a row without them is its fields."""
    msg = TelemetryMessage()
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            msg.node_id = bytes(value).decode("utf-8", "replace")
        elif number == 3 and wire == 2:
            msg.subscription = bytes(value).decode("utf-8", "replace")
        elif number == 6 and wire == 2:
            msg.encoding_path = bytes(value).decode("utf-8", "replace")
        elif number == 10 and wire == 0:
            msg.msg_timestamp_ms = value
        elif number == 11 and wire == 2:
            _name, _value, children = _telemetry_field(bytes(value), 0)
            parts = {name: kids for name, _v, kids in children if name in ("keys", "content")}
            if parts:
                row = _to_dict(parts.get("keys") or [])
                row.update(_to_dict(parts.get("content") or []))
            else:
                row = _to_dict(children)
            msg.rows.append(row)
        elif number == 12 and wire == 2:
            msg.compact = True
    return msg


# ── Samples ──────────────────────────────────────────────────────────────────


def normalize_path(path: str) -> str:
    """An encoding path without its leading ``/`` and module prefix
    (``Cisco-IOS-XE-interfaces-oper:interfaces/interface`` ->
    ``interfaces/interface``) and without list keys."""
    text = path.strip().lstrip("/")
    if ":" in text.split("/", 1)[0]:
        text = text.split(":", 1)[1]
    parts = [part.split("[", 1)[0].split(":")[-1] for part in text.split("/")]
    return "/".join(part for part in parts if part)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _if_type(value: Any) -> int | None:
    text = str(value or "").lower()
    if text.startswith("iana-iftype-"):
        text = text[len("iana-iftype-") :]
    return _IF_TYPES.get(text)


def _status(row: dict) -> str:
    oper = str(row.get("oper-status") or "").lower()
    admin = str(row.get("admin-status") or "").lower()
    if oper.endswith("ready") or oper == "up":
        return "up"
    if admin.endswith("down"):
        return "admin_down"
    return "down"


def interface_row(row: dict, *, statistics_only: bool = False) -> dict[str, Any] | None:
    """One IOS XE interface row as a poll's ``if_details`` entry (a counter
    not sent is None, never 0). None without a name."""
    name = str(row.get("name") or "").strip()
    if not name:
        return None
    stats = row if statistics_only else row.get("statistics")
    if not isinstance(stats, dict):
        stats = {}
    out: dict[str, Any] = {"if_index": _int(row.get("if-index")) or None, "name": name}
    if not statistics_only:
        speed = _int(row.get("speed"))
        out["speed_mbps"] = speed // 1_000_000 if speed else 0
        out["status"] = _status(row)
        out["alias"] = str(row.get("description") or "").strip()
        out["if_type"] = _if_type(row.get("interface-type"))
    for leaf, key in _STAT_FIELDS.items():
        out[key] = _int(stats.get(leaf))
    return out


@dataclass
class Samples:
    """What one message carries for a host."""

    interfaces: list[dict[str, Any]] = field(default_factory=list)
    # (metric name, value)
    metrics: list[tuple[str, float]] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.interfaces or self.metrics)


def samples_from_message(msg: TelemetryMessage) -> Samples | None:
    """The samples of a message; None for a path that is not mapped."""
    path = normalize_path(msg.encoding_path)
    samples = Samples()
    if path in (PATH_INTERFACES, PATH_INTERFACE_STATS):
        for row in msg.rows:
            iface = interface_row(row, statistics_only=path == PATH_INTERFACE_STATS)
            if iface is not None:
                samples.interfaces.append(iface)
        return samples
    if path == PATH_CPU:
        for row in msg.rows:
            value = _float(row.get("five-minutes"))
            if value is not None:
                samples.metrics.append(("cpu_percent", value))
                break
        return samples
    if path == PATH_MEMORY:
        for row in msg.rows:
            if str(row.get("name") or "").strip().lower() != "processor":
                continue
            total = _int(row.get("total-memory"))
            used = _int(row.get("used-memory"))
            if total is None and used is not None and _int(row.get("free-memory")) is not None:
                total = used + (_int(row.get("free-memory")) or 0)
            if used is None or not total:
                continue
            samples.metrics.extend(
                [
                    ("memory_percent", round(used * 100.0 / total, 2)),
                    ("memory_used_mb", round(used / (1024 * 1024), 2)),
                    ("memory_total_mb", round(total / (1024 * 1024), 2)),
                ]
            )
            break
        return samples
    return None


def read_time(msg_timestamp_ms: int, now: float | None = None) -> datetime:
    """The message's time, or now when it is missing or the device clock is
    off by more than ``MAX_CLOCK_SKEW_SECONDS``."""
    now = time.time() if now is None else now
    at = msg_timestamp_ms / 1000.0 if msg_timestamp_ms else 0.0
    if not at or abs(at - now) > MAX_CLOCK_SKEW_SECONDS:
        at = now
    return datetime.fromtimestamp(at, UTC)


async def _fill_if_indexes(host_id: int, interfaces: list[dict]) -> list[dict]:
    """Rows without an if-index (the statistics path) take the one the
    poll stored for the interface name; a row with none is left out."""
    if all(iface.get("if_index") for iface in interfaces):
        return interfaces
    by_name = {
        str(row.get("if_name") or ""): row.get("if_index") for row in await db.get_interface_stats_for_host(host_id)
    }
    out = []
    for iface in interfaces:
        if not iface.get("if_index"):
            iface["if_index"] = by_name.get(iface["name"])
            if not iface["if_index"]:
                continue
            # The statistics path carries no speed: keep the poll's.
        out.append(iface)
    return out


async def store_samples(host_id: int, samples: Samples, read_at: datetime) -> int:
    """Store one message's samples for ``host_id`` in the poll's tables,
    timed ``read_at``. Returns the rows written."""
    from netcontrol.routes import metrics_engine  # noqa: PLC0415 - metrics_engine imports this module

    written = 0
    sampled_at = metrics_engine.db_time_text(read_at)
    if samples.metrics:
        rows = [(host_id, name, "{}", value) for name, value in samples.metrics]
        written += await db.create_metric_samples_batch(rows, sampled_at=sampled_at)
    interfaces = [dict(iface) for iface in samples.interfaces]
    if interfaces:
        interfaces = await _fill_if_indexes(host_id, interfaces)
        interfaces = await interface_choices.filter_monitored(host_id, interfaces)
    if interfaces:
        speeds = None
        for iface in interfaces:
            if "speed_mbps" not in iface:
                if speeds is None:
                    speeds = {
                        row.get("if_index"): row.get("if_speed_mbps") or 0
                        for row in await db.get_interface_stats_for_host(host_id)
                    }
                iface["speed_mbps"] = speeds.get(iface["if_index"], 0)
        rates = await metrics_engine.compute_interface_rates(host_id, interfaces, read_at=read_at)
        written += await metrics_engine.store_interface_ts_from_poll(host_id, interfaces, rates, backfill=True)
        written += await metrics_engine.store_interface_error_metrics_from_poll(
            host_id, interfaces, rates, backfill=True
        )
    return written


# ── The receiver ─────────────────────────────────────────────────────────────


def peer_address(peer: str) -> str:
    """The IP address of a gRPC peer string (``ipv4:192.0.2.1:57000``,
    ``ipv6:[2001:db8::1]:57000``, percent-encoded or not); "" when none."""
    text = urllib.parse.unquote(str(peer or ""))
    if text.startswith("ipv4:"):
        return text[5:].rsplit(":", 1)[0]
    if text.startswith("ipv6:"):
        rest = text[5:]
        if rest.startswith("["):
            return listener_sources.canonical_address(rest[1:].split("]", 1)[0])
        return listener_sources.canonical_address(rest.rsplit(":", 1)[0])
    return ""


class Stats:
    __slots__ = (
        "received",
        "errors",
        "stored",
        "unknown_path",
        "unknown_host",
        "queue_dropped",
        "streams",
        "streams_refused",
        "last_message_at",
        "started_at",
    )

    def __init__(self) -> None:
        self.reset(0.0)

    def reset(self, started_at: float) -> None:
        self.received = 0
        self.errors = 0
        self.stored = 0
        self.unknown_path = 0
        self.unknown_host = 0
        self.queue_dropped = 0
        self.streams = 0
        self.streams_refused = 0
        self.last_message_at = 0.0
        self.started_at = started_at


class TelemetryReceiver:
    """The gRPC dial-out server, its queue and its writer task."""

    def __init__(self) -> None:
        self.stats = Stats()
        self.port = 0
        self.error = ""
        self._server: Any = None
        self._queue: asyncio.Queue | None = None
        self._writer: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self, port: int, host: str | None = None) -> bool:
        """Listen on ``port``. True when listening; a failure is logged,
        kept in ``error`` and returns False (never raises)."""
        if self._server is not None:
            return True
        try:
            import grpc  # noqa: PLC0415 - optional at import time; needed only while listening
        except ImportError:
            self.error = "The grpcio package is not installed."
            LOGGER.warning("telemetry: receiver not started: grpcio is not installed")
            return False
        handler = grpc.method_handlers_generic_handler(
            SERVICE, {METHOD: grpc.stream_stream_rpc_method_handler(self._stream)}
        )
        server = grpc.aio.server(
            handlers=[handler],
            options=[
                ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
                ("grpc.max_send_message_length", 1024 * 1024),
            ],
            maximum_concurrent_rpcs=MAX_CONCURRENT_STREAMS,
        )
        address = f"{host or BIND_HOST}:{port}"
        try:
            bound = server.add_insecure_port(address)
            if not bound:
                raise RuntimeError("port not bound")
            await server.start()
        except Exception as exc:  # noqa: BLE001 - a bind failure is reported, not raised
            self.error = f"Could not listen on TCP port {port}."
            LOGGER.warning("telemetry: receiver not started on TCP port %d: %s", port, type(exc).__name__)
            try:
                await server.stop(None)
            except Exception:  # noqa: BLE001, S110 - nothing more to clean up
                pass
            return False
        self._server = server
        self.port = int(bound)
        self.error = ""
        self.stats.reset(time.time())
        self._queue = asyncio.Queue(QUEUE_MAX)
        self._writer = supervise_task(asyncio.ensure_future(self._write_loop()), "telemetry writer")
        await listener_sources.refresh_inventory()
        LOGGER.info("telemetry: receiver listening on TCP port %d", self.port)
        return True

    async def stop(self) -> bool:
        """Stop listening (open streams are cancelled). True when it was running."""
        server, self._server = self._server, None
        if server is None:
            return False
        writer, self._writer = self._writer, None
        try:
            await server.stop(1.0)
        except Exception as exc:  # noqa: BLE001 - stopping goes on
            LOGGER.debug("telemetry: stop: %s", type(exc).__name__)
        if writer is not None:
            writer.cancel()
            try:
                await writer
            except asyncio.CancelledError, Exception:  # noqa: BLE001 - it was cancelled
                pass
        self._queue = None
        self.port = 0
        LOGGER.info("telemetry: receiver stopped")
        return True

    async def _stream(self, request_iterator: Any, context: Any) -> None:
        """One device's dial-out stream: every message is decoded and queued."""
        import grpc  # noqa: PLC0415

        source = peer_address(context.peer())
        guard = listener_sources.guard(LISTENER)
        if not source or not guard.allow_source(source):
            self.stats.streams_refused += 1
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "source not allowed")
            return
        self.stats.streams += 1
        try:
            async for request in request_iterator:
                self.handle_message(bytes(request), source)
        finally:
            self.stats.streams -= 1

    def handle_message(self, data: bytes, source: str) -> None:
        """One ``MdtDialoutArgs`` from ``source``: counted, decoded and its
        samples queued for the writer."""
        if not listener_sources.guard(LISTENER).admit(source):
            return
        stats = self.stats
        stats.received += 1
        stats.last_message_at = time.time()
        try:
            _req_id, payload, errors = decode_dialout_args(data)
            if errors and not payload:
                LOGGER.debug("telemetry: %s reported: %s", source, errors[:200])
                return
            msg = decode_telemetry(payload)
        except DecodeError, struct.error, IndexError:
            stats.errors += 1
            return
        samples = samples_from_message(msg)
        if samples is None or (msg.compact and not samples):
            stats.unknown_path += 1
            return
        if not samples:
            return
        host_id = listener_sources.inventory_host_id(source)
        if host_id is None:
            stats.unknown_host += 1
            return
        queue = self._queue
        if queue is None:
            return
        try:
            queue.put_nowait((host_id, samples, read_time(msg.msg_timestamp_ms)))
        except asyncio.QueueFull:
            stats.queue_dropped += 1

    async def _write_loop(self) -> None:
        queue = self._queue
        if queue is None:
            return
        while True:
            host_id, samples, read_at = await queue.get()
            try:
                self.stats.stored += await store_samples(host_id, samples, read_at)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad write never stops the receiver
                LOGGER.warning("telemetry: storing samples of host %s failed: %s", host_id, type(exc).__name__)
            finally:
                queue.task_done()

    async def drain(self) -> None:
        """Wait until every queued message is stored (tests)."""
        if self._queue is not None:
            await self._queue.join()

    def snapshot(self) -> dict[str, Any]:
        stats = self.stats
        drops = listener_sources.guard(LISTENER).stats()

        def iso(value: float) -> str:
            return datetime.fromtimestamp(value, UTC).isoformat() if value else ""

        return {
            "telemetry_running": self.running,
            "telemetry_listening_port": self.port if self.running else None,
            "telemetry_received": stats.received,
            "telemetry_errors": stats.errors,
            "telemetry_samples_stored": stats.stored,
            "telemetry_unknown_path": stats.unknown_path,
            "telemetry_unknown_host": stats.unknown_host,
            "telemetry_queue_dropped": stats.queue_dropped,
            "telemetry_streams": stats.streams,
            "telemetry_streams_refused": stats.streams_refused,
            "telemetry_last_message_at": iso(stats.last_message_at),
            "telemetry_started_at": iso(stats.started_at),
            "telemetry_dropped_source": drops["dropped_source"],
            "telemetry_dropped_rate": drops["dropped_rate"],
            "telemetry_error": self.error,
        }


RECEIVER = TelemetryReceiver()


async def apply_config(cfg: dict) -> None:
    """Start, stop or rebind the receiver to ``telemetry_enabled`` /
    ``telemetry_port`` of ``cfg``."""
    enabled = bool(cfg.get("telemetry_enabled"))
    port = int(cfg.get("telemetry_port") or DEFAULT_PORT)
    if RECEIVER.running and (not enabled or RECEIVER.port != port):
        await RECEIVER.stop()
    if not enabled:
        RECEIVER.error = ""
        return
    if not RECEIVER.running:
        await RECEIVER.start(port)
