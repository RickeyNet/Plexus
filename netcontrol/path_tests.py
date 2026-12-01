"""Path tests: a traceroute from the Plexus server to a target, and the
pure rules that turn its runs into a stored path, a status and alerts.

Standard library only (no database, no FastAPI): the API and the
scheduler (``netcontrol.routes.path_tests``) load and store the rows, and
this module can be copied alone onto a Linux box to check the engine.

**Engine.** Plexus runs as a non-root user with no extra capabilities, so
there are no raw sockets. On Linux an unprivileged traceroute works with
datagram sockets and the socket error queue:

- ``icmp``: an ICMP datagram socket (``socket(AF_INET, SOCK_DGRAM,
  IPPROTO_ICMP)``, the "ping socket"; the kernel allows it to the groups in
  ``net.ipv4.ping_group_range``) sends an echo request; the destination's
  echo reply arrives as a normal datagram.
- ``udp``: a UDP socket sends a datagram to ``port``; the destination
  answers with an ICMP port unreachable.

Each probe goes out with a TTL (``IP_TTL`` / ``IPV6_UNICAST_HOPS``) on its
own socket with ``IP_RECVERR`` / ``IPV6_RECVERR`` set; a router on the way
answers with an ICMP time exceeded, which the kernel queues on that socket's
error queue (``recvmsg(..., MSG_ERRQUEUE)``): the control message holds a
``struct sock_extended_err`` followed by the address of the router that
sent it (``parse_extended_error``). One socket per probe: the kernel hands
an ICMP error to the socket that sent the probe, so it is matched even when
a router quotes only the first 8 bytes of it. Three probes per TTL; a hop's
``rtt_ms`` is the mean of the answers and ``loss_pct`` the share not
answered. A run stops at the destination (an echo reply, or an ICMP
destination unreachable sent by the destination), at another router's
destination unreachable, at ``max_hops``, after ``GAP_LIMIT`` TTLs in a row
with no answer at all, or at the run's time limit.

``engine_support`` says whether this server can run the engine (Linux with
the socket options) and why not. ``trace`` runs one traceroute in a worker
thread, at most ``MAX_CONCURRENT_RUNS`` at once; it calls the engine
through ``TRACE_ENGINE``, which tests replace.

**Path rules** (pure): ``signature`` / ``path_hash`` of a run's hops (a hop
that did not answer is a wildcard; trailing unanswered hops are ignored),
``paths_differ``, ``validate_fields`` of the API body and ``evaluate_run``,
which applies one run to a test's stored state and says which alerts to
raise or resolve.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import select
import socket
import struct
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

# ── Constants missing from Python's socket module on some platforms ─────────

SOL_IP = 0
SOL_IPV6 = 41
IP_TTL = 2
IP_RECVERR = 11
IPV6_UNICAST_HOPS = 16
IPV6_RECVERR = 25
MSG_ERRQUEUE = 0x2000
MSG_DONTWAIT = 0x40
IPPROTO_ICMP = 1
IPPROTO_ICMPV6 = 58
# Linux address families as they appear inside a sock_extended_err offender
# (the Windows values of socket.AF_INET6 differ).
LINUX_AF_INET = 2
LINUX_AF_INET6 = 10
SO_EE_ORIGIN_LOCAL = 1
SO_EE_ORIGIN_ICMP = 2
SO_EE_ORIGIN_ICMP6 = 3

# ICMP types the engine reads.
ICMP_ECHO_REPLY = 0
ICMP_DEST_UNREACH = 3
ICMP_ECHO_REQUEST = 8
ICMP_TIME_EXCEEDED = 11
ICMPV6_DEST_UNREACH = 1
ICMPV6_TIME_EXCEEDED = 3
ICMPV6_ECHO_REQUEST = 128
ICMPV6_ECHO_REPLY = 129

# struct sock_extended_err: ee_errno (u32), ee_origin, ee_type, ee_code,
# ee_pad (u8 each), ee_info, ee_data (u32), native byte order.
_EXTENDED_ERR = struct.Struct("=IBBBBII")

PROTOCOLS = ("icmp", "udp")
PROBES_PER_HOP = 3
# How long a TTL waits for its probes' answers, and the whole run.
PROBE_TIMEOUT_SECONDS = 2.0
RUN_TIMEOUT_SECONDS = 90.0
# A run gives up after this many TTLs in a row where no probe was answered:
# a destination that drops the probes would otherwise cost max_hops waits.
GAP_LIMIT = 5
MAX_CONCURRENT_RUNS = 4
_PAYLOAD = b"plexus-path-test"

# ── Field rules (the API contract) ──────────────────────────────────────────

NAME_MAX = 120
TARGET_MAX = 255
DEFAULT_UDP_PORT = 33434
MAX_HOPS_RANGE = (1, 64)
INTERVAL_RANGE = (300, 86400)
FAILURES_RANGE = (1, 10)
PORT_RANGE = (1, 65535)
DEFAULTS: dict[str, Any] = {
    "name": "",
    "target": "",
    "host_id": None,
    "protocol": "icmp",
    "port": None,
    "max_hops": 30,
    "interval_seconds": 900,
    "enabled": True,
    "alert_on_change": True,
    "latency_warn_ms": None,
    "failures_to_alert": 2,
}
WRITABLE_FIELDS = tuple(DEFAULTS)
# Changing one of these makes the stored path meaningless: it starts again.
PATH_FIELDS = ("target", "protocol", "port")

STATUSES = ("reached", "unreached", "error", "unknown")

# Alert metrics and their dedup keys.
METRIC_UNREACHABLE = "path_unreachable"
METRIC_CHANGED = "path_changed"
METRIC_LATENCY = "path_latency"
ALERT_TYPE = "path_test"
_KEY_SUFFIX = {METRIC_UNREACHABLE: "unreachable", METRIC_CHANGED: "changed", METRIC_LATENCY: "latency"}
METRICS = tuple(_KEY_SUFFIX)

_LABEL_RE = re.compile(r"^(?!-)[A-Za-z0-9_-]{1,63}(?<!-)$")


def dedup_key(test_id: int, metric: str) -> str:
    """``pathtest:{id}:unreachable`` / ``:changed`` / ``:latency``."""
    return f"pathtest:{int(test_id)}:{_KEY_SUFFIX[metric]}"


# ── Engine ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TraceRequest:
    """One traceroute: to ``address`` (an IP address the outbound check
    returned), with ``protocol`` (``icmp`` | ``udp``) and, for ``udp``,
    ``port``."""

    address: str
    protocol: str = "icmp"
    port: int | None = None
    max_hops: int = 30
    probe_timeout: float = PROBE_TIMEOUT_SECONDS
    run_timeout: float = RUN_TIMEOUT_SECONDS
    probes: int = PROBES_PER_HOP


@dataclass
class TraceResult:
    """The hops (``ttl``, ``address``, ``rtt_ms``, ``loss_pct``; a hop that
    did not answer has ``address`` and ``rtt_ms`` None and ``loss_pct``
    100), whether the destination answered, and ``error`` when the run
    could not be made (then ``hops`` is empty)."""

    hops: list[dict[str, Any]] = field(default_factory=list)
    reached: bool = False
    error: str = ""


@dataclass(frozen=True)
class ExtendedError:
    """A parsed ``sock_extended_err`` and its offender address."""

    errno: int
    origin: int
    icmp_type: int
    icmp_code: int
    offender: str | None


def parse_extended_error(level: int, cmsg_type: int, data: bytes) -> ExtendedError | None:
    """The ``IP_RECVERR`` / ``IPV6_RECVERR`` control message of an error
    queue read; None for any other control message or a short one. The
    offender is the address of the node that sent the ICMP error (None when
    the kernel gives none)."""
    if (level, cmsg_type) not in ((SOL_IP, IP_RECVERR), (SOL_IPV6, IPV6_RECVERR)):
        return None
    if len(data) < _EXTENDED_ERR.size:
        return None
    errno_, origin, icmp_type, icmp_code, _pad, _info, _data = _EXTENDED_ERR.unpack_from(data)
    offender: str | None = None
    rest = data[_EXTENDED_ERR.size :]
    if len(rest) >= 2:
        (family,) = struct.unpack_from("=H", rest)
        if family == LINUX_AF_INET and len(rest) >= 8:
            offender = str(ipaddress.IPv4Address(rest[4:8]))
        elif family == LINUX_AF_INET6 and len(rest) >= 24:
            offender = str(ipaddress.IPv6Address(rest[8:24]))
    return ExtendedError(errno_, origin, icmp_type, icmp_code, offender)


def engine_support() -> tuple[bool, str]:
    """Whether this server can run a traceroute, and why not (``""`` when
    it can)."""
    if not sys.platform.startswith("linux"):
        return False, f"Path tests need the Plexus server to run on Linux; this server runs on {sys.platform}."
    if not hasattr(socket.socket, "recvmsg") or not hasattr(select, "poll"):
        return False, "This Python build has no socket.recvmsg or select.poll, which the traceroute needs."
    return True, ""


def _family(address: str) -> int:
    return socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET


def _open_probe_socket(family: int, protocol: str, ttl: int) -> socket.socket:
    """A non-blocking datagram socket for one probe with the TTL and the
    error queue set. ``OSError`` when the kernel refuses it (an ICMP
    socket outside ``net.ipv4.ping_group_range``: EACCES)."""
    v6 = family == socket.AF_INET6
    proto = (IPPROTO_ICMPV6 if v6 else IPPROTO_ICMP) if protocol == "icmp" else 0
    sock = socket.socket(family, socket.SOCK_DGRAM, proto)
    try:
        sock.setblocking(False)
        if v6:
            sock.setsockopt(SOL_IPV6, IPV6_RECVERR, 1)
            sock.setsockopt(SOL_IPV6, IPV6_UNICAST_HOPS, ttl)
        else:
            sock.setsockopt(SOL_IP, IP_RECVERR, 1)
            sock.setsockopt(SOL_IP, IP_TTL, ttl)
    except OSError:
        sock.close()
        raise
    return sock


def _probe_packet(family: int, protocol: str, seq: int) -> bytes:
    if protocol != "icmp":
        return _PAYLOAD
    # The kernel fills in the identifier and the checksum of a ping socket.
    kind = ICMPV6_ECHO_REQUEST if family == socket.AF_INET6 else ICMP_ECHO_REQUEST
    return struct.pack("!BBHHH", kind, 0, 0, 0, seq & 0xFFFF) + _PAYLOAD


@dataclass
class _Answer:
    address: str | None
    rtt_ms: float
    final: bool  # the trace ends here (an echo reply or a destination unreachable)


def _read_answer(sock: socket.socket, family: int, protocol: str, sent_at: float) -> _Answer | None:
    """What one probe socket holds: an ICMP error from its error queue, or
    (``icmp``) the destination's echo reply. None when nothing usable."""
    rtt = (time.monotonic() - sent_at) * 1000.0
    v6 = family == socket.AF_INET6
    try:
        # recvmsg and select.poll exist on Linux only (engine_support checks).
        _data, ancdata, _flags, _addr = cast(Any, sock).recvmsg(512, 512, MSG_ERRQUEUE | MSG_DONTWAIT)
    except BlockingIOError, InterruptedError:
        ancdata = []
    for level, cmsg_type, cdata in ancdata:
        err = parse_extended_error(level, cmsg_type, cdata)
        if err is None or err.origin not in (SO_EE_ORIGIN_ICMP, SO_EE_ORIGIN_ICMP6):
            continue
        exceeded = ICMPV6_TIME_EXCEEDED if v6 else ICMP_TIME_EXCEEDED
        unreach = ICMPV6_DEST_UNREACH if v6 else ICMP_DEST_UNREACH
        if err.icmp_type == exceeded:
            return _Answer(err.offender, rtt, False)
        if err.icmp_type == unreach:
            return _Answer(err.offender, rtt, True)
    try:
        data, addr = sock.recvfrom(1024, MSG_DONTWAIT)
    except OSError:  # nothing queued (BlockingIOError), or a pending error
        return None
    reply = ICMPV6_ECHO_REPLY if v6 else ICMP_ECHO_REPLY
    if protocol == "icmp" and data and data[0] == reply:
        return _Answer(str(addr[0]).split("%", 1)[0], rtt, True)
    # A udp answer from the destination itself (rare): it answered.
    if protocol == "udp":
        return _Answer(str(addr[0]).split("%", 1)[0], rtt, True)
    return None


def _probe_hop(family: int, req: TraceRequest, ttl: int, seq: int, deadline: float) -> list[_Answer | None]:
    """Send ``req.probes`` probes with ``ttl`` (one socket each) and wait
    for their answers, at most ``req.probe_timeout`` (and not past
    ``deadline``). One entry per probe, None for no answer."""
    socks: list[socket.socket] = []
    try:
        for _ in range(req.probes):
            socks.append(_open_probe_socket(family, req.protocol, ttl))
        target = (req.address, req.port or 0) if req.protocol == "udp" else (req.address, 0)
        sent: dict[int, float] = {}
        for i, sock in enumerate(socks):
            sock.sendto(_probe_packet(family, req.protocol, seq + i), target)
            sent[sock.fileno()] = time.monotonic()
        answers: dict[int, _Answer | None] = {}
        linux_select = cast(Any, select)
        poller = linux_select.poll()
        by_fd = {sock.fileno(): sock for sock in socks}
        for fd in by_fd:
            poller.register(fd, linux_select.POLLIN | linux_select.POLLERR)
        stop = min(time.monotonic() + req.probe_timeout, deadline)
        while len(answers) < len(socks):
            left = stop - time.monotonic()
            if left <= 0:
                break
            for fd, _event in poller.poll(left * 1000.0):
                if fd in answers:
                    continue
                answer = _read_answer(by_fd[fd], family, req.protocol, sent[fd])
                if answer is not None:
                    answers[fd] = answer
                    poller.unregister(fd)
        return [answers.get(sock.fileno()) for sock in socks]
    finally:
        for sock in socks:
            sock.close()


def _hop(ttl: int, answers: list[_Answer | None]) -> dict[str, Any]:
    got = [a for a in answers if a is not None]
    loss = round(100.0 * (len(answers) - len(got)) / len(answers), 1) if answers else 100.0
    if not got:
        return {"ttl": ttl, "address": None, "rtt_ms": None, "loss_pct": 100.0}
    # The most common answering address (a load-balanced hop answers from several).
    addresses = [a.address for a in got if a.address]
    address = max(addresses, key=addresses.count) if addresses else None
    rtt = round(sum(a.rtt_ms for a in got) / len(got), 2)
    return {"ttl": ttl, "address": address, "rtt_ms": rtt, "loss_pct": loss}


def run_traceroute(req: TraceRequest) -> TraceResult:
    """The traceroute engine (blocking; Linux only). Never raises: a run
    that cannot be made returns ``error``."""
    ok, reason = engine_support()
    if not ok:
        return TraceResult(error=reason)
    if req.protocol not in PROTOCOLS:
        return TraceResult(error=f"Unknown protocol {req.protocol!r}.")
    try:
        family = _family(req.address)
    except ValueError:
        return TraceResult(error="The target did not resolve to an IP address.")
    destination = str(ipaddress.ip_address(req.address))
    deadline = time.monotonic() + req.run_timeout
    hops: list[dict[str, Any]] = []
    silent = 0
    seq = (os.getpid() & 0xFF) << 8
    for ttl in range(1, req.max_hops + 1):
        if time.monotonic() >= deadline:
            break
        try:
            answers = _probe_hop(family, req, ttl, seq, deadline)
        except PermissionError as exc:
            if req.protocol == "icmp":
                return TraceResult(
                    error=(
                        "The server refused an ICMP datagram socket (" + (exc.strerror or "permission denied") + "): "
                        "the Plexus user's group is outside net.ipv4.ping_group_range. "
                        "Widen that range or use the udp protocol."
                    )
                )
            return TraceResult(error=f"The server refused the probe socket ({exc.strerror or 'permission denied'}).")
        except OSError as exc:
            return TraceResult(error=f"The probe could not be sent ({exc.strerror or type(exc).__name__}).")
        seq = (seq + req.probes) & 0xFFFF
        hop = _hop(ttl, answers)
        hops.append(hop)
        final = [a for a in answers if a is not None and a.final]
        if final:
            reached = any(a.address == destination for a in final)
            return TraceResult(hops=hops, reached=reached)
        if hop["address"] == destination:
            return TraceResult(hops=hops, reached=True)
        silent = silent + 1 if hop["address"] is None else 0
        if silent >= GAP_LIMIT:
            break
    return TraceResult(hops=hops, reached=False)


# The engine the scheduler and the API call (tests replace it).
TRACE_ENGINE: Callable[[TraceRequest], TraceResult] = run_traceroute
_RUN_SLOTS: asyncio.Semaphore | None = None
_RUN_SLOTS_LOOP: asyncio.AbstractEventLoop | None = None


def _slots() -> asyncio.Semaphore:
    """The semaphore of the running loop (a test suite runs several loops)."""
    global _RUN_SLOTS, _RUN_SLOTS_LOOP
    loop = asyncio.get_running_loop()
    if _RUN_SLOTS is None or _RUN_SLOTS_LOOP is not loop:
        _RUN_SLOTS, _RUN_SLOTS_LOOP = asyncio.Semaphore(MAX_CONCURRENT_RUNS), loop
    return _RUN_SLOTS


async def trace(req: TraceRequest) -> TraceResult:
    """Run ``TRACE_ENGINE`` in a worker thread, at most
    ``MAX_CONCURRENT_RUNS`` at once. Never raises."""
    async with _slots():
        try:
            return await asyncio.to_thread(TRACE_ENGINE, req)
        except Exception as exc:  # noqa: BLE001 - a run that fails is an error run
            return TraceResult(error=f"The traceroute failed ({type(exc).__name__}).")


# ── Path signature ──────────────────────────────────────────────────────────

Signature = list[str | None]


def signature(hops: list[dict[str, Any]]) -> Signature:
    """The hop addresses in TTL order, None for a hop that did not answer,
    trailing unanswered hops dropped."""
    sig: Signature = [h.get("address") or None for h in sorted(hops, key=lambda h: int(h.get("ttl") or 0))]
    while sig and sig[-1] is None:
        sig.pop()
    return sig


def path_hash(sig: Signature) -> str:
    """A short stable id of a signature (``*`` for an unanswered hop)."""
    text = "|".join(a or "*" for a in sig)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def paths_differ(a: Signature, b: Signature) -> bool:
    """Whether two paths differ: in length, or at a hop where both answered
    with different addresses. An unanswered hop matches any address, so
    one lost answer is not a change."""
    if len(a) != len(b):
        return True
    return any(x is not None and y is not None and x != y for x, y in zip(a, b))


def merge_paths(base: Signature, new: Signature) -> Signature:
    """``base`` with its unanswered hops filled from ``new`` (same length,
    not differing): the stored path learns a hop a lost answer hid."""
    return [x if x is not None else y for x, y in zip(base, new)]


def load_signature(raw: Any) -> Signature | None:
    """A stored signature (JSON text or list); None when none is stored."""
    if raw is None or raw == "":
        return None
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, list):
        return None
    return [str(a) if a else None for a in value]


# ── Field validation ────────────────────────────────────────────────────────


class FieldError(ValueError):
    """A body field a user can fix (the API answers 400 with its text)."""


def _int(body: dict, key: str, low: int, high: int) -> int:
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise FieldError(f"{key} must be a whole number from {low} to {high}")
    if not low <= value <= high:
        raise FieldError(f"{key} must be from {low} to {high}")
    return value


def _bool(body: dict, key: str) -> bool:
    value = body[key]
    if not isinstance(value, bool):
        raise FieldError(f"{key} must be true or false")
    return value


def valid_target(target: str) -> bool:
    """An IP address or a DNS host name."""
    try:
        ipaddress.ip_address(target)
        return True
    except ValueError:
        pass
    name = target[:-1] if target.endswith(".") else target
    labels = name.split(".")
    return bool(name) and len(name) <= 253 and all(_LABEL_RE.match(label) for label in labels)


def validate_fields(body: dict, current: dict | None = None) -> dict[str, Any]:
    """The writable fields of a create (``current`` None: missing fields
    take their defaults) or an update (only the fields in ``body``, checked
    against the stored ``current``). Fields that are not writable are
    ignored. Raises ``FieldError``."""
    if not isinstance(body, dict):
        raise FieldError("The body must be a JSON object")
    given = {k: body[k] for k in WRITABLE_FIELDS if k in body}
    out: dict[str, Any] = {}
    if "name" in given or current is None:
        name = given.get("name", "")
        if not isinstance(name, str) or not name.strip():
            raise FieldError("name is required")
        if len(name.strip()) > NAME_MAX:
            raise FieldError(f"name must be at most {NAME_MAX} characters")
        out["name"] = name.strip()
    if "target" in given or current is None:
        target = given.get("target", "")
        if not isinstance(target, str) or not target.strip():
            raise FieldError("target is required: a host name or an IP address")
        target = target.strip()
        if len(target) > TARGET_MAX:
            raise FieldError(f"target must be at most {TARGET_MAX} characters")
        if not valid_target(target):
            raise FieldError("target must be a host name or an IP address")
        out["target"] = target
    if "host_id" in given:
        host_id = given["host_id"]
        if host_id is not None and (isinstance(host_id, bool) or not isinstance(host_id, int) or host_id <= 0):
            raise FieldError("host_id must be an inventory host id or null")
        out["host_id"] = host_id
    elif current is None:
        out["host_id"] = None
    protocol = given.get("protocol", (current or DEFAULTS)["protocol"])
    if protocol not in PROTOCOLS:
        raise FieldError("protocol must be icmp or udp")
    if "protocol" in given or current is None:
        out["protocol"] = protocol
    if protocol == "udp":
        port = given.get("port") if "port" in given else (current or {}).get("port")
        if port is None:
            port = DEFAULT_UDP_PORT
        out_port = _int({"port": port}, "port", *PORT_RANGE)
        if current is None or "port" in given or "protocol" in given or current.get("port") != out_port:
            out["port"] = out_port
    else:
        if given.get("port") is not None:
            raise FieldError("port is only used with the udp protocol; leave it null for icmp")
        if current is None or current.get("port") is not None:
            out["port"] = None
    for key, (low, high) in (
        ("max_hops", MAX_HOPS_RANGE),
        ("interval_seconds", INTERVAL_RANGE),
        ("failures_to_alert", FAILURES_RANGE),
    ):
        if key in given:
            out[key] = _int(given, key, low, high)
        elif current is None:
            out[key] = DEFAULTS[key]
    for key in ("enabled", "alert_on_change"):
        if key in given:
            out[key] = _bool(given, key)
        elif current is None:
            out[key] = DEFAULTS[key]
    if "latency_warn_ms" in given:
        value = given["latency_warn_ms"]
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
                raise FieldError("latency_warn_ms must be a number above 0, or null")
            value = float(value)
        out["latency_warn_ms"] = value
    elif current is None:
        out["latency_warn_ms"] = None
    return out


# ── Applying a run ──────────────────────────────────────────────────────────


@dataclass
class PathState:
    """The state columns of a test that a run updates."""

    path: Signature | None = None  # the stored (confirmed) path
    pending: Signature | None = None  # a new path seen once, waiting for a second run
    baseline: Signature | None = None  # the path before the change an open path_changed alert reports
    consecutive_unreached: int = 0
    consecutive_slow: int = 0
    alerted: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(METRICS, False))


@dataclass
class AlertAction:
    """Raise or resolve one alert of a test."""

    action: str  # "raise" | "resolve"
    metric: str
    severity: str = "warning"
    message: str = ""
    value: float | None = None
    threshold: float | None = None


@dataclass
class RunEvaluation:
    state: PathState
    status: str
    changed: bool
    path_hash: str
    rtt_ms: float | None
    hop_count: int
    actions: list[AlertAction]


def destination_rtt(hops: list[dict[str, Any]], reached: bool) -> float | None:
    """The round trip time of the destination: the last hop's, when the
    run reached it."""
    if not reached or not hops:
        return None
    last = max(hops, key=lambda h: int(h.get("ttl") or 0))
    rtt = last.get("rtt_ms")
    return float(rtt) if rtt is not None else None


def _raise(metric: str, message: str, value: float | None = None, threshold: float | None = None) -> AlertAction:
    return AlertAction("raise", metric, "warning", message, value, threshold)


def evaluate_run(
    test: dict[str, Any], state: PathState, result: TraceResult, *, name: str | None = None
) -> RunEvaluation:
    """Apply one run to a test's state: its status, whether it confirmed a
    new path, and the alerts to raise or resolve. Pure.

    - ``error``: nothing changes, nothing is raised or resolved.
    - The path is compared only on runs that reached the destination. A
      path that differs from the stored one (``paths_differ``) is pending;
      the next reached run with the same path confirms it (``changed``),
      it becomes the stored path and, with ``alert_on_change``, raises
      ``path_changed``. The alert resolves when a confirmed path is the one
      from before the change again (``baseline``); otherwise an operator
      clears it. A reached run with the stored path drops a pending one.
    - ``path_unreachable`` after ``failures_to_alert`` runs in a row that
      did not reach the destination, resolved by the first that does.
    - ``path_latency`` after ``failures_to_alert`` reached runs in a row
      whose destination round trip time is above ``latency_warn_ms``,
      resolved by the first reached run at or below it (or when the
      threshold is removed). An unreached run leaves the count as it is.

    An alert is raised once (``state.alerted``) until it is resolved.
    """
    label = name or str(test.get("name") or test.get("target") or "")
    target = str(test.get("target") or "")
    hops = result.hops
    sig = signature(hops)
    h = path_hash(sig)
    hop_count = len(sig)
    if result.error:
        return RunEvaluation(state, "error", False, h, None, hop_count, [])
    st = PathState(
        path=state.path,
        pending=state.pending,
        baseline=state.baseline,
        consecutive_unreached=state.consecutive_unreached,
        consecutive_slow=state.consecutive_slow,
        alerted=dict(state.alerted),
    )
    actions: list[AlertAction] = []
    failures = max(1, int(test.get("failures_to_alert") or 1))
    changed = False
    rtt = destination_rtt(hops, result.reached)

    if result.reached:
        status = "reached"
        if st.alerted.get(METRIC_UNREACHABLE):
            actions.append(AlertAction("resolve", METRIC_UNREACHABLE))
            st.alerted[METRIC_UNREACHABLE] = False
        st.consecutive_unreached = 0
        # The path.
        if st.path is None:
            st.path, st.pending = sig, None
        elif not paths_differ(sig, st.path):
            st.path, st.pending = merge_paths(st.path, sig), None
        elif st.pending is not None and not paths_differ(sig, st.pending):
            changed = True
            old = st.path
            st.path, st.pending = merge_paths(sig, st.pending), None
            if st.alerted.get(METRIC_CHANGED) and st.baseline is not None and not paths_differ(st.path, st.baseline):
                actions.append(AlertAction("resolve", METRIC_CHANGED))
                st.alerted[METRIC_CHANGED] = False
                st.baseline = None
            elif test.get("alert_on_change", True):
                if not st.alerted.get(METRIC_CHANGED):
                    st.baseline = old
                actions.append(
                    _raise(
                        METRIC_CHANGED,
                        f"Path test {label}: the path to {target} changed ({len(old)} hops before, {len(sig)} now)",
                        float(len(sig)),
                    )
                )
                st.alerted[METRIC_CHANGED] = True
        else:
            st.pending = sig
        # The latency.
        warn = test.get("latency_warn_ms")
        if warn is None or rtt is None or rtt <= float(warn):
            if warn is None or rtt is not None:
                st.consecutive_slow = 0
                if st.alerted.get(METRIC_LATENCY):
                    actions.append(AlertAction("resolve", METRIC_LATENCY))
                    st.alerted[METRIC_LATENCY] = False
        else:
            st.consecutive_slow += 1
            if st.consecutive_slow >= failures and not st.alerted.get(METRIC_LATENCY):
                actions.append(
                    _raise(
                        METRIC_LATENCY,
                        f"Path test {label}: round trip to {target} is {rtt:.1f} ms "
                        f"(above {float(warn):g} ms for {st.consecutive_slow} runs)",
                        rtt,
                        float(warn),
                    )
                )
                st.alerted[METRIC_LATENCY] = True
    else:
        status = "unreached"
        st.consecutive_unreached += 1
        if st.consecutive_unreached >= failures and not st.alerted.get(METRIC_UNREACHABLE):
            actions.append(
                _raise(
                    METRIC_UNREACHABLE,
                    f"Path test {label}: {target} did not answer for {st.consecutive_unreached} runs in a row",
                    float(st.consecutive_unreached),
                    float(failures),
                )
            )
            st.alerted[METRIC_UNREACHABLE] = True
        if test.get("latency_warn_ms") is None and st.alerted.get(METRIC_LATENCY):
            actions.append(AlertAction("resolve", METRIC_LATENCY))
            st.alerted[METRIC_LATENCY] = False
    if not test.get("alert_on_change", True) and st.alerted.get(METRIC_CHANGED):
        actions.append(AlertAction("resolve", METRIC_CHANGED))
        st.alerted[METRIC_CHANGED] = False
        st.baseline = None
    return RunEvaluation(st, status, changed, h, rtt, hop_count, actions)


def state_from_row(row: dict[str, Any]) -> PathState:
    """A test's ``PathState`` from its stored columns."""
    alerted_raw = row.get("alert_state") or "{}"
    try:
        alerted = json.loads(alerted_raw) if isinstance(alerted_raw, str) else dict(alerted_raw)
    except ValueError:
        alerted = {}
    return PathState(
        path=load_signature(row.get("path_signature")),
        pending=load_signature(row.get("pending_signature")),
        baseline=load_signature(row.get("baseline_signature")),
        consecutive_unreached=int(row.get("consecutive_unreached") or 0),
        consecutive_slow=int(row.get("consecutive_slow") or 0),
        alerted={m: bool(alerted.get(m)) for m in METRICS},
    )


def state_columns(state: PathState) -> dict[str, Any]:
    """The stored columns of a ``PathState``."""

    def dump(sig: Signature | None) -> str:
        return "" if sig is None else json.dumps(sig)

    return {
        "path_signature": dump(state.path),
        "pending_signature": dump(state.pending),
        "baseline_signature": dump(state.baseline),
        "consecutive_unreached": state.consecutive_unreached,
        "consecutive_slow": state.consecutive_slow,
        "alert_state": json.dumps({m: bool(state.alerted.get(m)) for m in METRICS}),
    }


if __name__ == "__main__":  # pragma: no cover - a manual check of the engine on Linux
    import argparse

    parser = argparse.ArgumentParser(description="Run one path test traceroute")
    parser.add_argument("address")
    parser.add_argument("--protocol", default="icmp", choices=PROTOCOLS)
    parser.add_argument("--port", type=int, default=DEFAULT_UDP_PORT)
    parser.add_argument("--max-hops", type=int, default=30)
    args = parser.parse_args()
    print(engine_support())
    res = run_traceroute(
        TraceRequest(args.address, args.protocol, args.port if args.protocol == "udp" else None, args.max_hops)
    )
    print(json.dumps({"reached": res.reached, "error": res.error, "hops": res.hops}, indent=2))
