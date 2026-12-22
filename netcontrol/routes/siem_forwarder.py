"""
siem_forwarder.py -- Audit-event and alert forwarding to external SIEM systems.

Plexus audit events are tamper-evident at the database layer (migration 0037),
but auditors and SOC teams still need the events to land in their SIEM. This
module owns the engine that turns each `audit_events` row into one or more
outbound deliveries.

Architecture
------------
- Configuration is a JSON list of "sinks" persisted in `auth_settings` under
  the key `siem_sinks`. Each sink declares a protocol (udp / tcp / tls /
  https), a format (cef / json), a destination, the sources it takes
  (``audit`` events, monitoring ``alerts``: each alert notice, raised,
  escalated, incident, policy step or resolved, ``enqueue_alert``), and
  optional knobs (TLS bundle, bearer token, severity floor, etc.).
- The dispatcher is a single async task started in the FastAPI lifespan. It
  watches a per-sink bounded `asyncio.Queue`. Each enqueued event is rendered
  by the appropriate formatter and delivered by the appropriate sink driver.
- Delivery failures are retried with exponential backoff up to a configurable
  cap. When a queue is full and a new event arrives, the OLDEST queued event
  is dropped and counted; live audit inserts must never block on a wedged
  SIEM.
- Per-sink runtime stats (`delivered`, `dropped`, `last_error`, etc.) are
  exposed via the admin API so operators can see whether forwarding is
  healthy at a glance.

Failure model
-------------
This is "best effort with a memory of failure," not a durable outbox. The
audit hash chain in the database remains the source of truth: if an event was inserted but
never reached the SIEM (process crash, indefinite SIEM outage), the chain
is intact and the events can be replayed manually from the database. We
deliberately do not gate audit inserts on SIEM delivery - losing the
database-side audit trail is worse than losing SIEM forwarding.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from netcontrol.client_cache import fingerprint
from netcontrol.routes.net_guard import (
    OutboundRequestError,
    validate_outbound_host,
)
from netcontrol.routes.outbound_http import (
    DELIVERY_RESPONSE_MAX_BYTES,
    MAX_PINNED_ADDRESSES,
    cached_ssl_context,
    delivery_error_text,
    send_request,
    tls_verify,
)
from netcontrol.secret_fields import SECRET_MASK, SIEM_SINK_SECRET_FIELDS
from netcontrol.telemetry import configure_logging
from netcontrol.tls_pem import load_cert_chain_pem

LOGGER = configure_logging("plexus.siem")

# Replaces the network layer of HTTPS sinks (tests); None in production.
HTTP_TRANSPORT: httpx.AsyncBaseTransport | None = None

# ── Constants ────────────────────────────────────────────────────────────────

SUPPORTED_PROTOCOLS = ("udp", "tcp", "tls", "https")
SUPPORTED_FORMATS = ("cef", "json")
SUPPORTED_SEVERITIES = ("debug", "info", "notice", "warning", "error", "critical")
# What a sink takes: audit events, monitoring alert notices, or both.
SUPPORTED_SOURCES = ("audit", "alerts")
DEFAULT_SOURCES = ("audit",)

DEFAULT_QUEUE_SIZE = 1000
DEFAULT_MAX_RETRIES = 5
DEFAULT_BACKOFF_BASE = 1.0  # seconds
DEFAULT_BACKOFF_CAP = 60.0  # seconds
DEFAULT_HTTPS_TIMEOUT = 10.0  # seconds
DEFAULT_TCP_TIMEOUT = 10.0
DEFAULT_TLS_TIMEOUT = 10.0

# Category → severity floor used when a sink declares `severity: "info"`.
# Anything below the floor is dropped before enqueue.
_SEVERITY_ORDER = {name: i for i, name in enumerate(SUPPORTED_SEVERITIES)}
_DEFAULT_EVENT_SEVERITY = "info"

# RFC 5424 facility/severity numerics for syslog PRI computation.
# We pin facility = local0 (16) and severity = informational (6) by default.
SYSLOG_FACILITY_LOCAL0 = 16
SYSLOG_SEVERITY_BY_NAME = {
    "emerg": 0,
    "alert": 1,
    "critical": 2,
    "error": 3,
    "warning": 4,
    "notice": 5,
    "info": 6,
    "debug": 7,
}


# ── Sink config + runtime stats ──────────────────────────────────────────────


@dataclass
class SinkConfig:
    """Validated, in-memory representation of one sink row."""

    id: str
    name: str
    enabled: bool
    protocol: str  # udp | tcp | tls | https
    format: str  # cef | json
    host: str
    port: int
    url: str  # https only
    bearer_token: str  # https only
    tls_verify: bool  # tls + https
    tls_ca_pem: str  # tls + https (optional)
    tls_client_cert_pem: str  # tls (optional)
    tls_client_key_pem: str  # tls (optional)
    severity_floor: str  # debug | info | notice | warning | error | critical
    queue_size: int
    max_retries: int
    backoff_base: float
    backoff_cap: float
    sources: tuple[str, ...] = DEFAULT_SOURCES


@dataclass
class SinkRuntime:
    """Per-sink runtime state - counters, last error, in-flight task."""

    config: SinkConfig
    queue: asyncio.Queue
    task: asyncio.Task | None = None
    delivered: int = 0
    dropped_queue_full: int = 0
    dropped_below_severity: int = 0
    delivery_failures: int = 0
    last_error: str = ""
    last_delivery_at: str = ""
    last_failure_at: str = ""
    _stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    # The open TCP / TLS stream, reused across events (unused by udp / https).
    connection: StreamConnection = field(default_factory=lambda: StreamConnection())


# ── Validation / sanitization ────────────────────────────────────────────────


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _coerce_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        ival = int(value)
    except TypeError, ValueError:
        return default
    if ival < low:
        return low
    if ival > high:
        return high
    return ival


def _coerce_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        fval = float(value)
    except TypeError, ValueError:
        return default
    if fval < low:
        return low
    if fval > high:
        return high
    return fval


def sanitize_sink(raw: dict | None) -> SinkConfig | None:
    """Validate a single sink dict; return a SinkConfig or None if invalid.

    Invalid sinks are dropped silently here - the admin API surfaces a 400 on
    create/update, this function is the safety net on load.
    """
    if not isinstance(raw, dict):
        return None
    sink_id = str(raw.get("id") or "").strip()
    if not sink_id:
        return None
    name = str(raw.get("name") or "").strip() or sink_id
    protocol = str(raw.get("protocol") or "").strip().lower()
    if protocol not in SUPPORTED_PROTOCOLS:
        return None
    fmt = str(raw.get("format") or "json").strip().lower()
    if fmt not in SUPPORTED_FORMATS:
        return None
    severity = str(raw.get("severity_floor") or _DEFAULT_EVENT_SEVERITY).strip().lower()
    if severity not in SUPPORTED_SEVERITIES:
        severity = _DEFAULT_EVENT_SEVERITY

    host = str(raw.get("host") or "").strip()
    url = str(raw.get("url") or "").strip()
    port = _coerce_int(raw.get("port"), 514, 1, 65535)
    if protocol == "https":
        if not url.lower().startswith(("http://", "https://")):
            return None
    else:
        if not host:
            return None
    raw_sources = raw.get("sources")
    sources = (
        tuple(src for src in SUPPORTED_SOURCES if isinstance(raw_sources, list | tuple) and src in raw_sources)
        or DEFAULT_SOURCES
    )

    return SinkConfig(
        id=sink_id,
        name=name,
        enabled=_coerce_bool(raw.get("enabled"), True),
        protocol=protocol,
        format=fmt,
        host=host,
        port=port,
        url=url,
        bearer_token=str(raw.get("bearer_token") or ""),
        tls_verify=_coerce_bool(raw.get("tls_verify"), True),
        tls_ca_pem=str(raw.get("tls_ca_pem") or ""),
        tls_client_cert_pem=str(raw.get("tls_client_cert_pem") or ""),
        tls_client_key_pem=str(raw.get("tls_client_key_pem") or ""),
        severity_floor=severity,
        queue_size=_coerce_int(raw.get("queue_size"), DEFAULT_QUEUE_SIZE, 10, 100_000),
        max_retries=_coerce_int(raw.get("max_retries"), DEFAULT_MAX_RETRIES, 0, 20),
        backoff_base=_coerce_float(raw.get("backoff_base"), DEFAULT_BACKOFF_BASE, 0.1, 30.0),
        backoff_cap=_coerce_float(raw.get("backoff_cap"), DEFAULT_BACKOFF_CAP, 1.0, 600.0),
        sources=sources,
    )


def sanitize_sinks(raw: Any) -> list[SinkConfig]:
    """Sanitize the persisted list of sinks. Skips invalid rows."""
    if not isinstance(raw, list):
        return []
    out: list[SinkConfig] = []
    seen_ids: set[str] = set()
    for entry in raw:
        sc = sanitize_sink(entry)
        if sc is None:
            continue
        if sc.id in seen_ids:
            continue
        seen_ids.add(sc.id)
        out.append(sc)
    return out


def sink_config_to_dict(sc: SinkConfig, *, redact_secrets: bool = True) -> dict:
    """Serialize a SinkConfig back to JSON-able dict. Optionally redacts
    secrets (bearer tokens and private keys) for API responses."""
    payload = {
        "id": sc.id,
        "name": sc.name,
        "enabled": sc.enabled,
        "protocol": sc.protocol,
        "format": sc.format,
        "host": sc.host,
        "port": sc.port,
        "url": sc.url,
        "bearer_token": SECRET_MASK if redact_secrets and sc.bearer_token else sc.bearer_token,
        "tls_verify": sc.tls_verify,
        "tls_ca_pem": sc.tls_ca_pem,
        "tls_client_cert_pem": sc.tls_client_cert_pem,
        "tls_client_key_pem": SECRET_MASK if redact_secrets and sc.tls_client_key_pem else sc.tls_client_key_pem,
        "severity_floor": sc.severity_floor,
        "queue_size": sc.queue_size,
        "max_retries": sc.max_retries,
        "backoff_base": sc.backoff_base,
        "backoff_cap": sc.backoff_cap,
        "sources": list(sc.sources),
    }
    return payload


# ── Formatters ───────────────────────────────────────────────────────────────


def _category_to_severity(category: str, action: str) -> str:
    """Map an audit category/action to a SIEM severity name.

    The chain itself doesn't carry severity; we derive one for SIEM filtering.
    Authentication failures and security-relevant events get warning/error,
    everything else gets info. This is a pragmatic default - operators can
    bump or lower the per-sink floor to control noise.
    """
    cat = (category or "").lower()
    act = (action or "").lower()
    if cat == "auth":
        if "fail" in act or "lock" in act or "denied" in act:
            return "warning"
        return "info"
    if cat == "security" or "tamper" in act:
        return "critical"
    if "delete" in act or "destroy" in act:
        return "notice"
    return "info"


def _cef_escape(value: str) -> str:
    """CEF escapes backslashes and pipes; also escape newlines."""
    return (value or "").replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n").replace("\r", "\\r")


def _cef_extension_escape(value: str) -> str:
    """CEF extension fields escape backslash, equals, and newline."""
    return (value or "").replace("\\", "\\\\").replace("=", "\\=").replace("\n", "\\n").replace("\r", "\\r")


def _cef_severity(name: str) -> int:
    """Map our severity name to CEF severity 0-10."""
    table = {
        "debug": 1,
        "info": 3,
        "notice": 4,
        "warning": 6,
        "error": 8,
        "critical": 10,
    }
    return table.get(name, 3)


# An alert notice's event name and SIEM severity (``alert_event``).
_ALERT_ACTIONS = ("raised", "resolved", "escalated", "policy_step", "incident")
_ALERT_SEVERITY = {"critical": "critical", "warning": "warning", "info": "info"}


def alert_event(alert: dict) -> dict:
    """The SIEM event of an alert notice (``notification_channels``): source
    ``alert``, category ``alert``, action the notice's event (``raised``,
    ``resolved``, ``escalated``, ``policy_step``, ``incident``), severity
    the alert's (a recovery: ``notice``)."""
    action = str(alert.get("event") or "raised")
    action = action if action in _ALERT_ACTIONS else "raised"
    severity = "notice" if action == "resolved" else _ALERT_SEVERITY.get(str(alert.get("severity") or ""), "warning")
    fields = {
        name: alert.get(name)
        for name in (
            "alert_id",
            "host_id",
            "hostname",
            "subject_kind",
            "subject_name",
            "alert_type",
            "metric",
            "value",
            "threshold",
            "rule_id",
            "dedup_key",
            "previous_severity",
            "incident_id",
            "policy_name",
            "step_number",
        )
        if alert.get(name) not in (None, "")
    }
    fields["severity"] = str(alert.get("severity") or "")
    return {
        "source": "alert",
        "id": alert.get("alert_id"),
        "timestamp": str(alert.get("timestamp") or _utc_now_iso()),
        "category": "alert",
        "action": action,
        "user": str(alert.get("resolved_by") or ""),
        "detail": str(alert.get("message") or ""),
        "correlation_id": str(alert.get("dedup_key") or ""),
        "severity": severity,
        "alert": fields,
    }


def _is_alert(event: dict) -> bool:
    return event.get("source") == "alert"


def _format_alert_cef(event: dict) -> str:
    """An alert event as a CEF 1.0 line: ``alert.<action>``, the host as
    ``dhost``, the metric, alert id and dedup key as custom strings."""
    alert = event.get("alert") or {}
    action = event.get("action", "raised")
    header = "|".join(
        [
            "CEF:0",
            "Plexus",
            "NMS",
            "1.0",
            _cef_escape(f"alert.{action}"),
            _cef_escape(str(alert.get("metric") or "alert")),
            str(_cef_severity(event.get("severity", "warning"))),
        ]
    )
    extensions = {
        "rt": event.get("timestamp", ""),
        "act": action,
        "cat": "alert",
        "dhost": alert.get("hostname", ""),
        "msg": event.get("detail", ""),
        "externalId": str(event.get("id") or ""),
        "cs1": event.get("correlation_id", ""),
        "cs1Label": "dedupKey",
        "cs2": alert.get("metric", ""),
        "cs2Label": "metric",
        "cs3": alert.get("alert_type", ""),
        "cs3Label": "alertType",
        "cs4": alert.get("severity", ""),
        "cs4Label": "alertSeverity",
    }
    return f"{header}|{' '.join(f'{k}={_cef_extension_escape(str(v))}' for k, v in extensions.items())}"


def _format_alert_json(event: dict) -> str:
    """An alert event as ECS-shaped JSON (``event.kind: alert``)."""
    alert = event.get("alert") or {}
    payload = {
        "@timestamp": event.get("timestamp", ""),
        "event": {
            "kind": "alert",
            "category": ["network"],
            "action": f"alert.{event.get('action', 'raised')}",
            "severity": _cef_severity(event.get("severity", "warning")),
            "module": "plexus",
            "dataset": "plexus.alert",
            "id": event.get("id"),
        },
        "host": {"name": alert.get("hostname", "")},
        "trace": {"id": event.get("correlation_id", "")},
        "message": event.get("detail", ""),
        "plexus": {"alert": alert},
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def format_cef(event: dict) -> str:
    """Render an audit event as a CEF 1.0 line.

    Layout: ``CEF:0|Plexus|NMS|1.0|<category.action>|<action>|<sev>|<exts>``
    (an alert event: ``_format_alert_cef``).
    """
    if _is_alert(event):
        return _format_alert_cef(event)
    category = event.get("category", "")
    action = event.get("action", "")
    severity_name = event.get("severity") or _category_to_severity(category, action)
    sev = _cef_severity(severity_name)

    header = "|".join(
        [
            "CEF:0",
            _cef_escape("Plexus"),
            _cef_escape("NMS"),
            _cef_escape("1.0"),
            _cef_escape(f"{category}.{action}" or "audit.event"),
            _cef_escape(action or "event"),
            str(sev),
        ]
    )

    extensions = {
        "rt": event.get("timestamp", ""),
        "suser": event.get("user", ""),
        "act": action,
        "cs1": event.get("correlation_id", ""),
        "cs1Label": "correlationId",
        "cs2": event.get("row_hash", ""),
        "cs2Label": "rowHash",
        "msg": event.get("detail", ""),
        "cat": category,
        "externalId": str(event.get("id", "")),
    }
    ext_parts = []
    for key, value in extensions.items():
        ext_parts.append(f"{key}={_cef_extension_escape(str(value))}")
    return f"{header}|{' '.join(ext_parts)}"


def format_json(event: dict) -> str:
    """Render an audit event as ECS-shaped JSON (one line, no trailing newline).

    Field naming follows Elastic Common Schema where reasonable. SIEM platforms
    (Splunk, Sentinel, Elastic) all accept ECS shape natively. An alert
    event: ``_format_alert_json``.
    """
    if _is_alert(event):
        return _format_alert_json(event)
    category = event.get("category", "")
    action = event.get("action", "")
    severity_name = event.get("severity") or _category_to_severity(category, action)
    payload = {
        "@timestamp": event.get("timestamp", ""),
        "event": {
            "kind": "event",
            "category": [category] if category else [],
            "action": action,
            "outcome": "success",
            "severity": _cef_severity(severity_name),
            "module": "plexus",
            "dataset": "plexus.audit",
            "id": event.get("id"),
        },
        "user": {"name": event.get("user", "")},
        "trace": {"id": event.get("correlation_id", "")},
        "message": event.get("detail", ""),
        "plexus": {
            "row_hash": event.get("row_hash", ""),
            "prev_hash": event.get("prev_hash", ""),
        },
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def render_event(event: dict, fmt: str) -> str:
    if fmt == "cef":
        return format_cef(event)
    return format_json(event)


# ── Syslog framing ───────────────────────────────────────────────────────────


def _syslog_pri(severity_name: str) -> int:
    sev = SYSLOG_SEVERITY_BY_NAME.get(severity_name, 6)
    return SYSLOG_FACILITY_LOCAL0 * 8 + sev


def _syslog_header(severity_name: str, timestamp: str, msgid: str = "audit") -> str:
    """RFC 5424 header. Note: timestamp string is forwarded as-is; SIEMs are
    generally tolerant of either RFC 3339 or the legacy syslog date.
    """
    pri = _syslog_pri(severity_name)
    iso = timestamp or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    hostname = "-"
    app_name = "plexus"
    procid = "-"
    return f"<{pri}>1 {iso} {hostname} {app_name} {procid} {msgid} -"


def wrap_syslog(event: dict, payload: str) -> str:
    severity_name = event.get("severity") or _category_to_severity(event.get("category", ""), event.get("action", ""))
    msgid = "alert" if _is_alert(event) else "audit"
    return f"{_syslog_header(severity_name, event.get('timestamp', ''), msgid)} {payload}"


def frame_octet_counting(message: str) -> bytes:
    """RFC 6587 §3.4.1: ``<len> SP <message>`` for TCP/TLS framing."""
    encoded = message.encode("utf-8")
    return f"{len(encoded)} ".encode("ascii") + encoded


# ── Sink drivers ─────────────────────────────────────────────────────────────


async def _deliver_udp(sink: SinkConfig, message: str, address: str) -> None:
    """Best-effort UDP send. We don't open a long-lived socket because UDP is
    connectionless and per-event create/close is cheap relative to the SIEM
    latency itself. ``address`` is the IP the SSRF check approved."""
    loop = asyncio.get_running_loop()
    transport, _proto = await loop.create_datagram_endpoint(
        lambda: asyncio.DatagramProtocol(),
        remote_addr=(address, sink.port),
    )
    try:
        transport.sendto(message.encode("utf-8"))
    finally:
        transport.close()


async def _open_approved(
    addresses: list[str], port: int, timeout_s: float, **kwargs: Any
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    """A connection to the first of ``addresses`` (the IPs the SSRF check
    approved, at most ``MAX_PINNED_ADDRESSES``) that accepts one, so a sink
    name with an unreachable IPv6 answer still works over IPv4, and the
    address it went to. A TLS failure is not a reason to try another
    address."""
    tried = addresses[:MAX_PINNED_ADDRESSES]
    for index, address in enumerate(tried):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port, **kwargs), timeout=timeout_s)
            return reader, writer, address
        except ssl.SSLError:
            raise
        except OSError:
            if index == len(tried) - 1:
                raise
    raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises


# A stream sink's connection is dropped after this long without an event, so
# a receiver's idle timeout or a silent network drop does not eat the next
# event, and an idle sink holds no socket.
STREAM_IDLE_SECONDS = 120.0


@dataclass
class StreamConnection:
    """The open TCP / TLS stream of one sink, reused across its events.

    It is only reused for an event when it is still open, was used within
    ``STREAM_IDLE_SECONDS`` and goes to an address that event's SSRF check
    approved; otherwise it is closed and a new one opened. A failed write
    closes it, so the retry reconnects. A sink's settings never change under
    it: a changed sink gets a new runtime (``apply_sinks``)."""

    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    address: str = ""
    last_used: float = 0.0

    def usable(self, addresses: list[str], now: float) -> bool:
        reader, writer = self.reader, self.writer
        if reader is None or writer is None or writer.is_closing():
            return False
        # A receiver that closed its side has sent EOF: nothing else arrives
        # on a syslog stream.
        if reader.at_eof() or now - self.last_used > STREAM_IDLE_SECONDS:
            return False
        return self.address in addresses[:MAX_PINNED_ADDRESSES]

    def close(self) -> None:
        """Close the stream without waiting (also safe while cancelled)."""
        writer = self.writer
        self.reader = self.writer = None
        self.address = ""
        if writer is not None:
            writer.close()


async def _close_stream(sink: SinkConfig, writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await writer.wait_closed()
    except Exception as exc:
        LOGGER.debug("siem sink %s: %s close failed: %s", sink.id, sink.protocol, exc)


async def _deliver_stream(
    sink: SinkConfig,
    message: str,
    addresses: list[str],
    timeout_s: float,
    conn: StreamConnection | None,
    **kwargs: Any,
) -> None:
    """Send one octet-counted frame to one of ``addresses`` (the IPs the SSRF
    check approved for this event). With ``conn`` the sink's open stream is
    reused when it still fits (``StreamConnection.usable``); without it a
    connection is opened and closed for this event alone."""
    frame = frame_octet_counting(message)
    if conn is None:
        _reader, writer, _address = await _open_approved(addresses, sink.port, timeout_s, **kwargs)
        try:
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=timeout_s)
        finally:
            await _close_stream(sink, writer)
        return
    now = time.monotonic()
    if not conn.usable(addresses, now):
        conn.close()
        conn.reader, conn.writer, conn.address = await _open_approved(addresses, sink.port, timeout_s, **kwargs)
    stream = conn.writer
    assert stream is not None
    try:
        stream.write(frame)
        await asyncio.wait_for(stream.drain(), timeout=timeout_s)
    except BaseException:
        conn.close()
        raise
    conn.last_used = now


async def _deliver_tcp(
    sink: SinkConfig, message: str, addresses: list[str], conn: StreamConnection | None = None
) -> None:
    """TCP with RFC 6587 octet-counting framing, to one of ``addresses``
    (the IPs the SSRF check approved), over the sink's open stream ``conn``
    when there is one."""
    await _deliver_stream(sink, message, addresses, DEFAULT_TCP_TIMEOUT, conn)


def _build_tls_context(sink: SinkConfig) -> ssl.SSLContext:
    """The SSLContext for the sink's TLS bundle, built once per distinct
    bundle (``outbound_http.cached_ssl_context``).

    - tls_verify=False disables certificate verification entirely (DEV ONLY).
    - tls_ca_pem, when set, is used as the only trust anchor.
    - Client cert/key, when both set, are loaded for mutual TLS.
    """
    key = (
        "siem-tls",
        sink.tls_verify,
        fingerprint(sink.tls_ca_pem, sink.tls_client_cert_pem, sink.tls_client_key_pem),
    )
    return cached_ssl_context(key, lambda: _new_tls_context(sink))


def _new_tls_context(sink: SinkConfig) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not sink.tls_verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if sink.tls_ca_pem.strip():
        ctx.load_verify_locations(cadata=sink.tls_ca_pem)
    if sink.tls_client_cert_pem.strip() and sink.tls_client_key_pem.strip():
        load_cert_chain_pem(ctx, sink.tls_client_cert_pem, sink.tls_client_key_pem)
    return ctx


async def _deliver_tls(
    sink: SinkConfig, message: str, addresses: list[str], conn: StreamConnection | None = None
) -> None:
    """RFC 5425: syslog over TLS with octet-counting framing. Connects to
    one of ``addresses`` (the IPs the SSRF check approved); the TLS server
    name and certificate check use the configured host name. Reuses the
    sink's open stream ``conn`` when there is one."""
    ctx = _build_tls_context(sink)
    await _deliver_stream(sink, message, addresses, DEFAULT_TLS_TIMEOUT, conn, ssl=ctx, server_hostname=sink.host)


async def _deliver_https(sink: SinkConfig, message: str) -> None:
    """POST JSON body to the configured URL. CEF is sent as text/plain.

    Splunk HEC, Sentinel custom log ingestion, Datadog, and Elastic all accept
    a single JSON body per request. Bulk batching is intentionally out of
    scope for v1 - audit volume is low.
    """
    headers = {}
    if sink.bearer_token:
        headers["Authorization"] = f"Bearer {sink.bearer_token}"
    if sink.format == "cef":
        headers["Content-Type"] = "text/plain; charset=utf-8"
    else:
        headers["Content-Type"] = "application/json"

    # send_request runs the SSRF check and connects to the approved address.
    verify = tls_verify(sink.tls_verify, sink.tls_ca_pem)
    try:
        resp = await send_request(
            "POST",
            sink.url,
            content=message.encode("utf-8"),
            headers=headers,
            verify=verify,
            timeout_s=DEFAULT_HTTPS_TIMEOUT,
            transport=HTTP_TRANSPORT,
            max_bytes=DELIVERY_RESPONSE_MAX_BYTES,
            truncate=True,
        )
    except OutboundRequestError as exc:
        raise RuntimeError(f"siem sink {sink.id}: target rejected: {exc}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(f"https sink {sink.id}: HTTP {resp.status_code} {resp.text[:200]}")


async def deliver(sink: SinkConfig, event: dict, conn: StreamConnection | None = None) -> None:
    """Format and send one event. Raises on failure. ``conn`` is the sink's
    open TCP / TLS stream, reused across its events (the sink loop passes
    its own); without it the event gets a connection of its own."""
    rendered = render_event(event, sink.format)
    # For syslog-family sinks we wrap with a header; HTTPS sends the raw payload.
    if sink.protocol in ("udp", "tcp", "tls"):
        message = wrap_syslog(event, rendered)
    else:
        message = rendered

    if sink.protocol == "https":
        await _deliver_https(sink, message)  # guarded and pinned by send_request
        return

    # SSRF guard: reject metadata/link-local targets for admin-configured
    # sinks (the raw socket protocols make this an internal connect
    # primitive otherwise), then connect to the address it approved so a
    # second DNS answer cannot redirect the event.
    try:
        ips = await asyncio.to_thread(validate_outbound_host, sink.host)
    except OutboundRequestError as exc:
        raise RuntimeError(f"siem sink {sink.id}: target rejected: {exc}") from exc
    # Only an allow-listed name that does not resolve has no address.
    addresses = [str(ip) for ip in ips] or [sink.host]

    if sink.protocol == "udp":
        # Connectionless: there is no failed connect to fall back from.
        await _deliver_udp(sink, message, addresses[0])
    elif sink.protocol == "tcp":
        await _deliver_tcp(sink, message, addresses, conn)
    elif sink.protocol == "tls":
        await _deliver_tls(sink, message, addresses, conn)
    else:
        raise ValueError(f"unsupported protocol: {sink.protocol}")


# ── Dispatcher ───────────────────────────────────────────────────────────────

_runtime_lock = asyncio.Lock()
_sinks: dict[str, SinkRuntime] = {}
_started = False


def _error_text(sink: SinkConfig, exc: Exception) -> str:
    """What is kept of a failed delivery to ``sink``
    (``outbound_http.delivery_error_text``), without the sink's stored
    secrets."""
    return delivery_error_text(exc, (getattr(sink, name) for name in SIEM_SINK_SECRET_FIELDS))


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _sink_loop(rt: SinkRuntime) -> None:
    """One asyncio task per sink. Pulls events from the queue, formats,
    sends, and retries with exponential backoff. Bounded by max_retries."""
    sink = rt.config
    LOGGER.info(
        "siem sink %s: started (%s %s:%s, fmt=%s)",
        sink.id,
        sink.protocol,
        sink.host or sink.url,
        sink.port,
        sink.format,
    )
    try:
        while True:
            event = await rt.queue.get()
            try:
                attempt = 0
                while True:
                    try:
                        await deliver(sink, event, rt.connection)
                        rt.delivered += 1
                        rt.last_delivery_at = _utc_now_iso()
                        break
                    except Exception as exc:
                        attempt += 1
                        rt.delivery_failures += 1
                        rt.last_error = _error_text(sink, exc)
                        rt.last_failure_at = _utc_now_iso()
                        if attempt > sink.max_retries:
                            LOGGER.warning(
                                "siem sink %s: giving up on event id=%s after %d attempts: %s",
                                sink.id,
                                event.get("id"),
                                attempt,
                                rt.last_error,
                            )
                            break
                        delay = min(sink.backoff_cap, sink.backoff_base * (2 ** (attempt - 1)))
                        await asyncio.sleep(delay)
            finally:
                rt.queue.task_done()
    except asyncio.CancelledError:
        LOGGER.info("siem sink %s: stopping", sink.id)
        raise
    finally:
        rt.connection.close()


async def enqueue_alert(alert: dict) -> None:
    """Fan an alert notice (``alert_event``) out to every enabled sink that
    takes alerts. Never raises."""
    try:
        await enqueue_event(alert_event(alert))
    except Exception as exc:  # noqa: BLE001 - an alert must never wait on a SIEM
        LOGGER.warning("siem: alert not queued: %s", type(exc).__name__)


async def enqueue_event(event: dict) -> None:
    """Fan the event out to every enabled sink that takes its source
    (an audit event, or an alert's from ``enqueue_alert``). Never raises."""
    source = "alerts" if _is_alert(event) else "audit"
    async with _runtime_lock:
        sinks = list(_sinks.values())
    for rt in sinks:
        if not rt.config.enabled or source not in rt.config.sources:
            continue
        # Severity floor - drop events below the per-sink threshold.
        sev = event.get("severity") or _category_to_severity(event.get("category", ""), event.get("action", ""))
        if _SEVERITY_ORDER.get(sev, 1) < _SEVERITY_ORDER.get(rt.config.severity_floor, 1):
            rt.dropped_below_severity += 1
            continue
        try:
            rt.queue.put_nowait(event)
        except asyncio.QueueFull:
            # Drop oldest to make room. This is the documented bounded-queue
            # policy - protect the audit insert path from SIEM backpressure.
            try:
                rt.queue.get_nowait()
                rt.queue.task_done()
                rt.dropped_queue_full += 1
            except asyncio.QueueEmpty as exc:
                LOGGER.warning("siem sink %s: queue full, drop-oldest raced empty: %s", rt.config.id, exc)
            try:
                rt.queue.put_nowait(event)
            except asyncio.QueueFull:
                rt.dropped_queue_full += 1


async def apply_sinks(configs: list[SinkConfig]) -> None:
    """Reconcile the running sink set against a new desired config list.

    - New sinks: create queue + task.
    - Removed sinks: cancel task, drain queue.
    - Changed sinks: cancel-and-recreate. Cheap because the queues are
      small. (We could be smarter, but reconfigures are rare.)
    """
    async with _runtime_lock:
        desired: dict[str, SinkConfig] = {sc.id: sc for sc in configs}
        # Cancel removed or changed.
        to_remove: list[str] = []
        for sink_id, rt in _sinks.items():
            new_cfg = desired.get(sink_id)
            if new_cfg is None or _config_changed(rt.config, new_cfg):
                to_remove.append(sink_id)
        for sink_id in to_remove:
            rt = _sinks.pop(sink_id)
            if rt.task and not rt.task.done():
                rt.task.cancel()
                try:
                    await rt.task
                except (asyncio.CancelledError, Exception) as exc:
                    LOGGER.debug("siem sink %s: task cancel: %s", sink_id, exc)

        # Start fresh ones.
        for sink_id, cfg in desired.items():
            if sink_id in _sinks:
                continue
            rt = SinkRuntime(
                config=cfg,
                queue=asyncio.Queue(maxsize=cfg.queue_size),
            )
            rt.task = asyncio.create_task(_sink_loop(rt))
            _sinks[sink_id] = rt


def _config_changed(old: SinkConfig, new: SinkConfig) -> bool:
    """Cheap field-by-field compare. dataclass __eq__ would also work, but
    being explicit guards against forgetting to refresh the loop on a new
    field."""
    for f in (
        "enabled",
        "protocol",
        "format",
        "host",
        "port",
        "url",
        "bearer_token",
        "tls_verify",
        "tls_ca_pem",
        "tls_client_cert_pem",
        "tls_client_key_pem",
        "severity_floor",
        "queue_size",
        "max_retries",
        "backoff_base",
        "backoff_cap",
        "sources",
    ):
        if getattr(old, f) != getattr(new, f):
            return True
    return False


async def start_dispatcher(configs: list[SinkConfig]) -> None:
    """Lifespan entry point. Idempotent - safe to call twice."""
    global _started
    await apply_sinks(configs)
    _started = True


async def stop_dispatcher() -> None:
    """Cancel every sink task. Used by lifespan shutdown and by tests."""
    global _started
    async with _runtime_lock:
        runtimes = list(_sinks.values())
        _sinks.clear()
    for rt in runtimes:
        if rt.task and not rt.task.done():
            rt.task.cancel()
            try:
                await rt.task
            except (asyncio.CancelledError, Exception) as exc:
                LOGGER.debug("siem sink %s: task cancel: %s", rt.config.id, exc)
    _started = False


def get_stats() -> list[dict]:
    """Snapshot of per-sink runtime stats for the admin API."""
    out = []
    for rt in _sinks.values():
        out.append(
            {
                "id": rt.config.id,
                "name": rt.config.name,
                "enabled": rt.config.enabled,
                "protocol": rt.config.protocol,
                "queue_depth": rt.queue.qsize(),
                "queue_size": rt.config.queue_size,
                "delivered": rt.delivered,
                "delivery_failures": rt.delivery_failures,
                "dropped_queue_full": rt.dropped_queue_full,
                "dropped_below_severity": rt.dropped_below_severity,
                "last_error": rt.last_error,
                "last_delivery_at": rt.last_delivery_at,
                "last_failure_at": rt.last_failure_at,
            }
        )
    return out


async def send_test_event(sink_id: str) -> dict:
    """Synthesize a probe event and deliver it directly (no queue, no retry)
    so the operator gets an immediate pass/fail. Returns {ok, error}."""
    async with _runtime_lock:
        rt = _sinks.get(sink_id)
    if rt is None:
        return {"ok": False, "error": f"sink {sink_id} not running"}
    probe = {
        "id": 0,
        "timestamp": _utc_now_iso(),
        "category": "system",
        "action": "siem.test",
        "user": "system",
        "detail": f"Plexus SIEM probe to sink {sink_id}",
        "correlation_id": "",
        "prev_hash": "",
        "row_hash": "",
        "severity": "info",
    }
    try:
        await deliver(rt.config, probe)
        return {"ok": True, "error": ""}
    except Exception as exc:
        return {"ok": False, "error": _error_text(rt.config, exc)}
