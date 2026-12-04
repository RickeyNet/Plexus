"""Synthetic probes: scheduled HTTP, TCP, DNS and ICMP checks from the
Plexus server (docs/service-monitoring.md).

This module holds what a probe *is* and what one check does; storage is
``routes.db.synthetic_probes`` and the scheduler, alerts and API are
``netcontrol.routes.synthetic_probes``.

- ``validate_probe``: the writable fields of a probe and its ``options``
  per type (a missing option takes its default, an unknown one is an
  error), as the API takes them.
- ``check_app`` (type ``app``): an application read over its own HTTP API
  (``netcontrol.integrations.apps``: Home Assistant, Jellyfin) through the
  same outbound path as an HTTP check; the result also carries what the
  application reports about itself (``app``: version, update available,
  health facts), stored on the probe as ``app_json``. Its credential is
  stored encrypted (``credential_enc``) and never in ``detail``.
- ``run_check``: one check of a probe. Every target address goes through
  the outbound address guard (``netcontrol.routes.net_guard``) and the
  traffic goes to the addresses it approved: HTTP through
  ``netcontrol.routes.outbound_http.send_request`` (no redirects, body
  capped), TCP and TLS to the first approved address that accepts, ICMP to
  the first approved address (``netcontrol.routes.icmp.ping_host``), DNS
  to the approved server address. The result is ``{"status": "up" |
  "down", "latency_ms", "packet_loss_pct", "detail", "cert_expires_at"}``;
  ``detail`` is short text safe to show (never a body, a header or a
  credential).
- ``evaluate_check``: the state machine. A probe is ``down`` after
  ``failures_to_alert`` failed checks in a row and ``up`` at the first
  check that passes; its latency alert needs ``failures_to_alert`` checks
  in a row above ``latency_warn_ms``; its certificate alert is raised when
  a certificate read expires within ``cert_warn_days``. It says which
  alerts to raise and which to resolve; each alert is raised once per
  episode (the ``alert_*`` flags of the probe row).
- The DNS packet code: a small stdlib client (``build_dns_query``,
  ``parse_dns_response``, name compression included) over UDP, retried
  over TCP when the answer is truncated.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import secrets
import socket
import ssl
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.integrations import apps
from netcontrol.integrations.apps.base import CREDENTIAL_MAX, AppContext
from netcontrol.routes import outbound_http
from netcontrol.routes.icmp import ping_host
from netcontrol.routes.net_guard import OutboundRequestError
from netcontrol.telemetry import redact_text
from netcontrol.tls_pem import load_der_certificate

# ── Field rules ──────────────────────────────────────────────────────────────

PROBE_TYPES: tuple[str, ...] = ("http", "tcp", "dns", "icmp", "app")
SEVERITIES: tuple[str, ...] = ("critical", "warning")
STATUSES: tuple[str, ...] = ("up", "down", "unknown")
MAX_PROBES = 500
NAME_MAX = 120
TARGET_MAX = 255
URL_MAX = 2000
INTERVAL_RANGE = (30, 86400)
TIMEOUT_RANGE = (1, 30)
FAILURES_RANGE = (1, 10)
CERT_WARN_RANGE = (0, 365)
ICMP_COUNT_RANGE = (1, 10)
BODY_CONTAINS_MAX = 500
EXPECTED_MAX = 255
EXPECTED_STATUS_MAX = 200
DETAIL_MAX = 200
# The most decoded body a check with ``body_contains`` reads.
BODY_READ_MAX_BYTES = 1024 * 1024

WRITABLE_FIELDS: tuple[str, ...] = (
    "name",
    "probe_type",
    "target",
    "port",
    "host_id",
    "enabled",
    "interval_seconds",
    "timeout_seconds",
    "failures_to_alert",
    "severity",
    "latency_warn_ms",
    "options",
)
# The fields that define what a check does: changing one starts the probe's
# state over (status unknown, counters cleared, its alerts resolved).
CHECK_FIELDS: tuple[str, ...] = ("probe_type", "target", "port", "host_id", "options")

DEFAULTS: dict[str, Any] = {
    "port": None,
    "host_id": None,
    "enabled": True,
    "interval_seconds": 60,
    "timeout_seconds": 5,
    "failures_to_alert": 2,
    "severity": "critical",
    "latency_warn_ms": None,
    "options": {},
}

OPTION_DEFAULTS: dict[str, dict[str, Any]] = {
    "http": {
        "method": "GET",
        "expected_status": "200-399",
        "body_contains": "",
        "verify_tls": True,
        "cert_warn_days": 21,
    },
    "tcp": {"tls": False, "verify_tls": True, "cert_warn_days": 21},
    "dns": {"server": "", "record_type": "A", "expected": ""},
    "icmp": {"count": 3},
    # ``app``: the application (a key of ``netcontrol.integrations.apps.APPS``).
    "app": {"app": "", "verify_tls": True, "cert_warn_days": 21},
}

DNS_RECORD_TYPES: dict[str, int] = {
    "A": 1,
    "NS": 2,
    "CNAME": 5,
    "SOA": 6,
    "PTR": 12,
    "MX": 15,
    "TXT": 16,
    "AAAA": 28,
}
_DNS_TYPE_NAMES = {code: name for name, code in DNS_RECORD_TYPES.items()}
# Record types the server's own resolver can answer (getaddrinfo).
SYSTEM_RESOLVER_TYPES: tuple[str, ...] = ("A", "AAAA")

_HOST_RE = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,253}[A-Za-z0-9_.])?$")
_DNS_NAME_RE = re.compile(r"^[A-Za-z0-9_*](?:[A-Za-z0-9_.*-]{0,253}[A-Za-z0-9_.])?$")


class ProbeValidationError(ValueError):
    """A writable field or option is not valid; the message says which."""


def _int_in(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise ProbeValidationError(f"{name} must be a whole number from {low} to {high}")
    if not low <= value <= high:
        raise ProbeValidationError(f"{name} must be from {low} to {high}")
    return int(value)


def _bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ProbeValidationError(f"{name} must be true or false")
    return value


def _text(name: str, value: Any, max_len: int, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ProbeValidationError(f"{name} must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise ProbeValidationError(f"{name} is required")
    if len(value) > max_len:
        raise ProbeValidationError(f"{name} must be at most {max_len} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ProbeValidationError(f"{name} must not contain control characters")
    return value


def parse_expected_status(text: str) -> list[tuple[int, int]]:
    """``"200,301-302"`` -> ``[(200, 200), (301, 302)]``: the HTTP status
    codes a check accepts, as codes and ranges of codes from 100 to 599.
    Raises ``ProbeValidationError`` for anything else."""
    if not isinstance(text, str) or not text.strip():
        raise ProbeValidationError("expected_status must list status codes or ranges, e.g. 200-399")
    if len(text) > EXPECTED_STATUS_MAX:
        raise ProbeValidationError(f"expected_status must be at most {EXPECTED_STATUS_MAX} characters")
    ranges: list[tuple[int, int]] = []
    for part in text.split(","):
        part = part.strip()
        match = re.fullmatch(r"(\d{3})(?:\s*-\s*(\d{3}))?", part)
        if not match:
            raise ProbeValidationError(f"expected_status: '{part}' is not a status code or a range like 200-399")
        low = int(match.group(1))
        high = int(match.group(2) or low)
        if not (100 <= low <= 599 and 100 <= high <= 599) or high < low:
            raise ProbeValidationError(f"expected_status: '{part}' must be codes from 100 to 599, low to high")
        ranges.append((low, high))
    return ranges


def status_expected(code: int, ranges: list[tuple[int, int]]) -> bool:
    return any(low <= code <= high for low, high in ranges)


def _validate_host(name: str, value: Any) -> str:
    """A host name or an IP address."""
    text = _text(name, value, TARGET_MAX, allow_empty=False)
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    if not _HOST_RE.match(text) or ".." in text:
        raise ProbeValidationError(f"{name} must be a host name or an IP address")
    return text


def _validate_url(value: Any) -> str:
    text = _text("target", value, URL_MAX, allow_empty=False)
    if any(ch.isspace() for ch in text):
        raise ProbeValidationError("target must be a URL without spaces")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https"):
        raise ProbeValidationError("target must be an http:// or https:// URL")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise ProbeValidationError("target must not hold a user name or password (user:pass@)")
    try:
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ProbeValidationError("target has an invalid port") from exc
    if not host:
        raise ProbeValidationError("target URL has no host")
    if port == 0:
        raise ProbeValidationError("target has an invalid port")
    return text


def _validate_base_url(value: Any) -> str:
    """The base URL of an application (``https://ha.example.com:8123``, or
    a path it is served under): no query, no fragment, no trailing ``/``."""
    text = _validate_url(value)
    parts = urlsplit(text)
    if parts.query or parts.fragment or text.endswith(("?", "#")):
        raise ProbeValidationError("target must be the application's base URL, without a query or fragment")
    return text.rstrip("/")


def validate_credential(value: Any) -> str:
    """An application's token or API key as sent (``""``: none). Raises
    ``ProbeValidationError`` (never with the value in the message)."""
    if not isinstance(value, str):
        raise ProbeValidationError("credential must be text")
    value = value.strip()
    if len(value) > CREDENTIAL_MAX:
        raise ProbeValidationError(f"credential must be at most {CREDENTIAL_MAX} characters")
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise ProbeValidationError("credential must not contain spaces or control characters")
    return value


def _validate_dns_name(value: Any) -> str:
    """The name a DNS probe looks up (an IP address for a PTR lookup is
    accepted and turned into its reverse name at check time)."""
    text = _text("target", value, TARGET_MAX, allow_empty=False)
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    if not _DNS_NAME_RE.match(text) or ".." in text or any(len(label) > 63 for label in text.split(".")):
        raise ProbeValidationError("target must be a DNS name to look up")
    return text


def validate_options(probe_type: str, options: Any) -> dict[str, Any]:
    """The options of a probe of ``probe_type`` as given (keys left out take
    their default when the check runs). Unknown keys and invalid values
    raise ``ProbeValidationError``."""
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ProbeValidationError("options must be an object")
    allowed = OPTION_DEFAULTS[probe_type]
    unknown = sorted(set(options) - set(allowed))
    if unknown:
        raise ProbeValidationError(f"options: unknown for a {probe_type} probe: {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for key, value in options.items():
        if key == "method":
            if value not in ("GET", "HEAD"):
                raise ProbeValidationError("options.method must be GET or HEAD")
            out[key] = value
        elif key == "expected_status":
            parse_expected_status(value)
            out[key] = value.strip()
        elif key == "body_contains":
            out[key] = _text("options.body_contains", value, BODY_CONTAINS_MAX)
        elif key in ("verify_tls", "tls"):
            out[key] = _bool(f"options.{key}", value)
        elif key == "cert_warn_days":
            out[key] = _int_in("options.cert_warn_days", value, *CERT_WARN_RANGE)
        elif key == "server":
            server = _text("options.server", value, 64)
            if server:
                try:
                    server = str(ipaddress.ip_address(server))
                except ValueError as exc:
                    raise ProbeValidationError("options.server must be an IP address (or empty)") from exc
            out[key] = server
        elif key == "record_type":
            if value not in DNS_RECORD_TYPES:
                raise ProbeValidationError(f"options.record_type must be one of {', '.join(DNS_RECORD_TYPES)}")
            out[key] = value
        elif key == "expected":
            out[key] = _text("options.expected", value, EXPECTED_MAX)
        elif key == "count":
            out[key] = _int_in("options.count", value, *ICMP_COUNT_RANGE)
        elif key == "app":
            if value not in apps.APPS:
                raise ProbeValidationError(f"options.app must be one of {', '.join(apps.APPS)}")
            out[key] = value
    merged = {**allowed, **out}
    if probe_type == "app" and not merged["app"]:
        raise ProbeValidationError(f"options.app is required: one of {', '.join(apps.APPS)}")
    if probe_type == "http" and merged["body_contains"] and merged["method"] != "GET":
        raise ProbeValidationError("options.body_contains needs method GET (a HEAD answer has no body)")
    if probe_type == "dns" and not merged["server"] and merged["record_type"] not in SYSTEM_RESOLVER_TYPES:
        raise ProbeValidationError(
            "options.record_type: without a server only A and AAAA can be looked up (set options.server)"
        )
    return out


def effective_options(probe: dict) -> dict[str, Any]:
    """The options of a probe with the defaults filled in."""
    return {**OPTION_DEFAULTS[str(probe["probe_type"])], **(probe.get("options") or {})}


def validate_probe(body: Any, current: dict | None = None) -> dict[str, Any]:
    """The writable fields of a probe from a request body, checked.

    Without ``current`` (a create, or a test check) every field is taken
    from ``body`` or its default; ``name``, ``probe_type`` and ``target``
    are required. With ``current`` (an update) the body's fields replace
    the current ones; when ``probe_type`` changes and the body has no
    ``options`` (or ``port``), those start empty. Keys that are not
    writable are ignored. ``host_id`` is only checked for its type here (the
    route checks the host exists). Raises ``ProbeValidationError``."""
    if not isinstance(body, dict):
        raise ProbeValidationError("The body must be a JSON object")
    given = {k: body[k] for k in WRITABLE_FIELDS if k in body}
    if current is None:
        merged = {**DEFAULTS, **given}
    else:
        merged = {k: current.get(k, DEFAULTS.get(k)) for k in WRITABLE_FIELDS}
        if "probe_type" in given and given["probe_type"] != current.get("probe_type"):
            merged["options"] = {}
            merged["port"] = None
        merged.update(given)
    out: dict[str, Any] = {}
    if merged.get("name") is None:
        raise ProbeValidationError("name is required")
    out["name"] = _text("name", merged["name"], NAME_MAX, allow_empty=False)
    probe_type = merged.get("probe_type")
    if probe_type not in PROBE_TYPES:
        raise ProbeValidationError(f"probe_type must be one of {', '.join(PROBE_TYPES)}")
    out["probe_type"] = probe_type
    if merged.get("target") is None:
        raise ProbeValidationError("target is required")
    if probe_type == "http":
        out["target"] = _validate_url(merged["target"])
    elif probe_type == "app":
        out["target"] = _validate_base_url(merged["target"])
    elif probe_type == "dns":
        out["target"] = _validate_dns_name(merged["target"])
    else:
        out["target"] = _validate_host("target", merged["target"])
    if probe_type == "tcp":
        if merged.get("port") is None:
            raise ProbeValidationError("port is required for a tcp probe")
        out["port"] = _int_in("port", merged["port"], 1, 65535)
    else:
        out["port"] = None
    host_id = merged.get("host_id")
    if host_id is not None:
        if isinstance(host_id, bool) or not isinstance(host_id, int) or host_id <= 0:
            raise ProbeValidationError("host_id must be an inventory host id or null")
    out["host_id"] = host_id
    out["enabled"] = _bool("enabled", merged.get("enabled"))
    out["interval_seconds"] = _int_in("interval_seconds", merged.get("interval_seconds"), *INTERVAL_RANGE)
    out["timeout_seconds"] = _int_in("timeout_seconds", merged.get("timeout_seconds"), *TIMEOUT_RANGE)
    out["failures_to_alert"] = _int_in("failures_to_alert", merged.get("failures_to_alert"), *FAILURES_RANGE)
    if merged.get("severity") not in SEVERITIES:
        raise ProbeValidationError(f"severity must be one of {', '.join(SEVERITIES)}")
    out["severity"] = merged["severity"]
    warn = merged.get("latency_warn_ms")
    if warn is not None:
        if isinstance(warn, bool) or not isinstance(warn, (int, float)) or not warn > 0 or warn > 600000:
            raise ProbeValidationError("latency_warn_ms must be a number above 0 (milliseconds) or null")
        warn = float(warn)
    out["latency_warn_ms"] = warn
    out["options"] = validate_options(probe_type, merged.get("options"))
    return out


def hard_limit_seconds(probe: dict) -> float:
    """How long one check of ``probe`` may take in all: its timeout, plus,
    for ICMP, a second per echo (they are sent a second apart), and twice
    it for an application (the reachability request has the timeout; the
    reads of what the application reports share a second one)."""
    limit = float(probe.get("timeout_seconds") or DEFAULTS["timeout_seconds"])
    if probe.get("probe_type") == "icmp":
        limit += int(effective_options(probe)["count"])
    if probe.get("probe_type") == "app":
        limit *= APP_BUDGET_FACTOR
    return limit + 1.0


# An application check's time budget, in timeouts (``hard_limit_seconds``).
APP_BUDGET_FACTOR = 2


# ── Check results ────────────────────────────────────────────────────────────


def check_result(
    status: str,
    detail: str,
    *,
    latency_ms: float | None = None,
    packet_loss_pct: float | None = None,
    cert_expires_at: datetime | None = None,
    secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "status": status,
        "latency_ms": round(float(latency_ms), 2) if latency_ms is not None else None,
        "packet_loss_pct": packet_loss_pct,
        "detail": _safe_detail(detail, secrets),
        "cert_expires_at": cert_expires_at,
    }


def _safe_detail(text: str, secrets: tuple[str, ...] = ()) -> str:
    return redact_text(" ".join(str(text or "").split()), [s for s in secrets if s])[:DETAIL_MAX]


def _elapsed_ms(started: float) -> float:
    return (time.monotonic() - started) * 1000.0


def error_detail(exc: BaseException) -> str:
    """Short text for a failed connection, safe to show."""
    if isinstance(exc, OutboundRequestError):
        return f"refused by the outbound address guard: {exc}"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, socket.timeout)):
        return "timeout"
    text = f"{exc}"
    lowered = text.lower()
    if isinstance(exc, ssl.SSLCertVerificationError) or "certificate_verify_failed" in lowered:
        return "certificate verify failed"
    if isinstance(exc, ssl.SSLError) or "ssl" in lowered or "tls" in lowered:
        return "TLS handshake failed"
    if isinstance(exc, ConnectionRefusedError) or "refused" in lowered:
        return "connection refused"
    if isinstance(exc, ConnectionResetError) or "reset" in lowered:
        return "connection reset"
    if isinstance(exc, socket.gaierror) or "name or service not known" in lowered or "getaddrinfo" in lowered:
        return "name does not resolve"
    if isinstance(exc, (OSError, httpx.ConnectError)) and ("unreachable" in lowered):
        return "network unreachable"
    if isinstance(exc, (httpx.ConnectError, OSError)):
        return "connection failed"
    return type(exc).__name__


def cert_expiry_from_der(der: bytes | None) -> datetime | None:
    """The expiry (aware UTC) of a DER certificate, or None."""
    cert = load_der_certificate(der)
    return cert.not_valid_after_utc if cert is not None else None


def _cert_expiry_of_ssl_object(ssl_object: Any) -> datetime | None:
    if ssl_object is None:
        return None
    try:
        return cert_expiry_from_der(ssl_object.getpeercert(binary_form=True))
    except ValueError, AttributeError, ssl.SSLError:
        return None


def _probe_tls_context(verify: bool, *, check_hostname: bool = True) -> ssl.SSLContext:
    """The TLS context of a TCP probe with ``tls``: the system trust store,
    or no verification (the certificate is still read). ``check_hostname``
    false (with ``verify``): the chain is verified against the trust store
    but not the name (the certificate inventory checks names itself)."""
    if verify and not check_hostname:

        def build_trust_only() -> ssl.SSLContext:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False  # the chain is verified; the name is matched by the caller
            return ctx

        return outbound_http.cached_ssl_context(("probe-tls", True, False), build_trust_only)
    if verify:
        return outbound_http.cached_ssl_context(("probe-tls", True), ssl.create_default_context)

    def build() -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the operator chose verify_tls false
        return ctx

    return outbound_http.cached_ssl_context(("probe-tls", False), build)


# ── HTTP ─────────────────────────────────────────────────────────────────────


async def check_http(probe: dict, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """One HTTP check: a GET or HEAD through ``outbound_http.send_request``
    (guarded, pinned, no redirects). The body is read only for
    ``body_contains`` (at most ``BODY_READ_MAX_BYTES``) and never kept; the
    certificate of an https target is read from the same connection."""
    options = effective_options(probe)
    url = str(probe["target"])
    timeout_s = float(probe.get("timeout_seconds") or DEFAULTS["timeout_seconds"])
    needle = str(options.get("body_contains") or "")
    cert: dict[str, datetime | None] = {"expires": None}

    def inspect(response: httpx.Response) -> None:
        stream = response.extensions.get("network_stream")
        if stream is not None and url.lower().startswith("https"):
            cert["expires"] = _cert_expiry_of_ssl_object(stream.get_extra_info("ssl_object"))

    started = time.monotonic()
    try:
        response = await outbound_http.send_request(
            str(options["method"]),
            url,
            headers={"User-Agent": "Plexus-Probe/1.0"},
            verify=bool(options["verify_tls"]),
            timeout_s=timeout_s,
            total_timeout_s=timeout_s,
            transport=transport,
            max_bytes=BODY_READ_MAX_BYTES if needle else 0,
            truncate=True,
            inspect=inspect,
        )
    except Exception as exc:  # noqa: BLE001 - every failure is a down check
        return check_result("down", error_detail(exc), latency_ms=None)
    latency = _elapsed_ms(started)
    code = int(response.status_code)
    if not status_expected(code, parse_expected_status(str(options["expected_status"]))):
        return check_result("down", f"HTTP {code}", latency_ms=latency, cert_expires_at=cert["expires"])
    if needle and needle.encode("utf-8") not in response.content:
        return check_result(
            "down", "body does not contain the expected text", latency_ms=latency, cert_expires_at=cert["expires"]
        )
    return check_result("up", f"HTTP {code}", latency_ms=latency, cert_expires_at=cert["expires"])


# ── Applications ─────────────────────────────────────────────────────────────


def probe_credential(probe: dict) -> str:
    """The credential of an ``app`` probe in clear: ``credential`` (a test
    of unsaved settings) or the stored ``credential_enc`` decrypted. Raises
    ``RuntimeError`` when the stored one cannot be decrypted."""
    if probe.get("credential") is not None:
        return str(probe["credential"])
    sealed = str(probe.get("credential_enc") or "")
    if not sealed:
        return ""
    from routes.crypto import decrypt

    return decrypt(sealed)


async def check_app(probe: dict, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """One application check: the application's module
    (``netcontrol.integrations.apps``) reads its API through
    ``outbound_http.send_request`` like an HTTP check (guarded, pinned, no
    redirects, bodies capped and never kept); the certificate of an https
    target is read from the reachability request's connection. The result
    has ``app``: the facts read (``None`` when none were)."""
    options = effective_options(probe)
    app = apps.get_app(options.get("app"))
    if app is None:
        return {**check_result("down", "unknown application"), "app": None}
    try:
        credential = probe_credential(probe)
    except RuntimeError:
        return {**check_result("down", "the stored credential cannot be decrypted: enter it again"), "app": None}
    if app.credential_required and not credential:
        return {**check_result("down", f"no {app.credential_label.lower()} is set"), "app": None}
    url = str(probe["target"])
    timeout_s = float(probe.get("timeout_seconds") or DEFAULTS["timeout_seconds"])
    cert: dict[str, datetime | None] = {"expires": None}

    def inspect(response: httpx.Response) -> None:
        stream = response.extensions.get("network_stream")
        if stream is not None and url.lower().startswith("https"):
            cert["expires"] = _cert_expiry_of_ssl_object(stream.get_extra_info("ssl_object"))

    ctx = AppContext(
        base_url=url,
        credential=credential,
        verify=bool(options["verify_tls"]),
        timeout_s=timeout_s,
        budget_s=timeout_s * APP_BUDGET_FACTOR,
        transport=transport,
        auth=app.auth_headers,
        inspect=inspect,
    )
    secrets = (credential,)
    try:
        verdict = await app.check(ctx)
    except Exception as exc:  # noqa: BLE001 - every failure is a down check
        return {**check_result("down", error_detail(exc), secrets=secrets), "app": None}
    result = check_result(
        verdict.status, verdict.detail, latency_ms=verdict.latency_ms, cert_expires_at=cert["expires"], secrets=secrets
    )
    return {**result, "app": verdict.facts}


# ── TCP ──────────────────────────────────────────────────────────────────────

# How many approved addresses a TCP check tries (as ``PinnedTransport``).
MAX_ADDRESSES = outbound_http.MAX_PINNED_ADDRESSES


async def check_tcp(probe: dict) -> dict[str, Any]:
    """One TCP check: a connection to the first approved address of the
    target that accepts it, then, with ``tls``, a TLS handshake (the
    certificate is read; verified unless ``verify_tls`` is false)."""
    options = effective_options(probe)
    host = str(probe["target"])
    port = int(probe["port"])
    timeout_s = float(probe.get("timeout_seconds") or DEFAULTS["timeout_seconds"])
    try:
        ips = await outbound_http.guard_host(host)
    except OutboundRequestError as exc:
        return check_result("down", error_detail(exc))
    if not ips:
        return check_result("down", "name does not resolve")
    use_tls = bool(options["tls"])
    context = _probe_tls_context(bool(options["verify_tls"])) if use_tls else None
    started = time.monotonic()
    last: BaseException | None = None
    for ip in ips[:MAX_ADDRESSES]:
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout_s):
                reader, writer = await asyncio.open_connection(
                    str(ip),
                    port,
                    ssl=context,
                    server_hostname=host if use_tls else None,
                )
        except Exception as exc:  # noqa: BLE001 - try the next address
            last = exc
            if use_tls and isinstance(exc, ssl.SSLError):
                break  # the server answered: another address would not help
            continue
        latency = _elapsed_ms(started)
        expires = _cert_expiry_of_ssl_object(writer.get_extra_info("ssl_object")) if use_tls else None
        await _close_quietly(writer)
        detail = "TLS handshake ok" if use_tls else "connected"
        return check_result("up", detail, latency_ms=latency, cert_expires_at=expires)
    return check_result("down", error_detail(last) if last else "connection failed")


async def _close_quietly(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        async with asyncio.timeout(1.0):
            await writer.wait_closed()
    except Exception:  # noqa: BLE001 - closing a finished check
        pass


def _peer_chain(ssl_object: Any) -> list[bytes]:
    """The certificates the peer sent (DER, its own first), or only its own
    when the chain cannot be read."""
    if ssl_object is None:
        return []
    try:
        chain = [bytes(c) for c in ssl_object.get_unverified_chain() or []]
    except AttributeError, ValueError, ssl.SSLError:
        chain = []
    if not chain:
        try:
            leaf = ssl_object.getpeercert(binary_form=True)
        except AttributeError, ValueError, ssl.SSLError:
            leaf = None
        chain = [leaf] if leaf else []
    return chain


async def tls_peer_chain(
    address: str, port: int, *, server_name: str | None, verify: bool, timeout_s: float
) -> list[bytes]:
    """A TLS handshake with ``address`` (an address the caller's guard
    approved) on ``port`` and the certificate chain the peer sent (DER, its
    own first). Nothing is sent after the handshake: no request, no
    credential. ``server_name``: the SNI name (None: none). ``verify``: the
    chain must verify against the system trust store
    (``ssl.SSLCertVerificationError`` otherwise); the name is not checked.
    Raises what the connection raises."""
    context = _probe_tls_context(verify, check_hostname=False) if verify else _probe_tls_context(False)
    async with asyncio.timeout(timeout_s):
        _reader, writer = await asyncio.open_connection(address, port, ssl=context, server_hostname=server_name or "")
    try:
        return _peer_chain(writer.get_extra_info("ssl_object"))
    finally:
        await _close_quietly(writer)


# ── DNS ──────────────────────────────────────────────────────────────────────


class DnsError(ValueError):
    """A DNS message that cannot be parsed."""


def _encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.rstrip(".").split("."):
        if not label:
            raise DnsError("empty label")
        raw = label.encode("idna") if not label.isascii() else label.encode("ascii")
        if len(raw) > 63:
            raise DnsError("label longer than 63 bytes")
        out.append(len(raw))
        out += raw
    out.append(0)
    if len(out) > 255:
        raise DnsError("name longer than 255 bytes")
    return bytes(out)


def build_dns_query(name: str, record_type: str, txid: int) -> bytes:
    """A DNS query message: one question for ``name`` / ``record_type``,
    recursion desired."""
    header = struct.pack("!HHHHHH", txid & 0xFFFF, 0x0100, 1, 0, 0, 0)
    return header + _encode_name(name) + struct.pack("!HH", DNS_RECORD_TYPES[record_type], 1)


def _read_name(message: bytes, offset: int) -> tuple[str, int]:
    """The name at ``offset`` (following compression pointers) and the
    offset just after it in the original position."""
    labels: list[str] = []
    end: int | None = None
    jumps = 0
    while True:
        if offset >= len(message):
            raise DnsError("name runs past the message")
        length = message[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(message):
                raise DnsError("truncated pointer")
            pointer = ((length & 0x3F) << 8) | message[offset + 1]
            if end is None:
                end = offset + 2
            jumps += 1
            if jumps > 32 or pointer >= len(message):
                raise DnsError("bad compression pointer")
            offset = pointer
            continue
        if length & 0xC0:
            raise DnsError("unsupported label type")
        offset += 1
        if length == 0:
            break
        if offset + length > len(message):
            raise DnsError("label runs past the message")
        labels.append(message[offset : offset + length].decode("ascii", "replace"))
        offset += length
        if sum(len(label) + 1 for label in labels) > 255:
            raise DnsError("name too long")
    return ".".join(labels), (end if end is not None else offset)


def _rdata_text(message: bytes, rtype: int, start: int, length: int) -> str | None:
    data = message[start : start + length]
    if rtype == 1 and length == 4:
        return str(ipaddress.IPv4Address(data))
    if rtype == 28 and length == 16:
        return str(ipaddress.IPv6Address(data))
    if rtype in (2, 5, 12):
        return _read_name(message, start)[0]
    if rtype == 15 and length >= 3:
        preference = struct.unpack("!H", data[:2])[0]
        return f"{preference} {_read_name(message, start + 2)[0]}"
    if rtype == 16:
        parts: list[str] = []
        pos = 0
        while pos < len(data):
            size = data[pos]
            parts.append(data[pos + 1 : pos + 1 + size].decode("utf-8", "replace"))
            pos += 1 + size
        return "".join(parts)
    if rtype == 6:
        mname, pos = _read_name(message, start)
        rname, pos = _read_name(message, pos)
        if pos + 20 > start + length:
            raise DnsError("short SOA record")
        serial, refresh, retry, expire, minimum = struct.unpack("!IIIII", message[pos : pos + 20])
        return f"{mname} {rname} {serial} {refresh} {retry} {expire} {minimum}"
    return None


@dataclass(frozen=True)
class DnsResponse:
    txid: int
    rcode: int
    truncated: bool
    answers: list[tuple[str, str]]  # (record type name, value)


_RCODES = {1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}


def parse_dns_response(message: bytes) -> DnsResponse:
    """The header and the answer records of a DNS response (record types
    this client knows; others are skipped). Raises ``DnsError`` for a
    message that is not a well-formed response."""
    if len(message) < 12:
        raise DnsError("message shorter than a header")
    txid, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", message[:12])
    if not flags & 0x8000:
        raise DnsError("not a response")
    offset = 12
    for _ in range(qdcount):
        _name, offset = _read_name(message, offset)
        offset += 4
    answers: list[tuple[str, str]] = []
    for _ in range(ancount):
        _name, offset = _read_name(message, offset)
        if offset + 10 > len(message):
            raise DnsError("record header runs past the message")
        rtype, _rclass, _ttl, rdlength = struct.unpack("!HHIH", message[offset : offset + 10])
        offset += 10
        if offset + rdlength > len(message):
            raise DnsError("record data runs past the message")
        value = _rdata_text(message, rtype, offset, rdlength)
        if value is not None and rtype in _DNS_TYPE_NAMES:
            answers.append((_DNS_TYPE_NAMES[rtype], value))
        offset += rdlength
    return DnsResponse(txid=txid, rcode=flags & 0x000F, truncated=bool(flags & 0x0200), answers=answers)


def reverse_name(address: str) -> str:
    return ipaddress.ip_address(address).reverse_pointer


class _UdpExchange(asyncio.DatagramProtocol):
    def __init__(self, txid: int) -> None:
        self.txid = txid
        self.answer: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if len(data) >= 2 and struct.unpack("!H", data[:2])[0] == self.txid and not self.answer.done():
            self.answer.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.answer.done():
            self.answer.set_exception(exc)


async def _dns_udp(server: str, query: bytes, txid: int) -> bytes:
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(lambda: _UdpExchange(txid), remote_addr=(server, 53))
    try:
        transport.sendto(query)
        return await protocol.answer
    finally:
        transport.close()


async def _dns_tcp(server: str, query: bytes) -> bytes:
    reader, writer = await asyncio.open_connection(server, 53)
    try:
        writer.write(struct.pack("!H", len(query)) + query)
        await writer.drain()
        size = struct.unpack("!H", await reader.readexactly(2))[0]
        return await reader.readexactly(size)
    finally:
        writer.close()


# The DNS transports (tests replace them; no test sends a real query).
DNS_UDP: Callable[[str, bytes, int], Any] = _dns_udp
DNS_TCP: Callable[[str, bytes], Any] = _dns_tcp


async def _system_resolve(name: str, record_type: str) -> list[str]:
    family = socket.AF_INET6 if record_type == "AAAA" else socket.AF_INET
    infos = await asyncio.get_running_loop().getaddrinfo(name, None, family=family, type=socket.SOCK_STREAM)
    out: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        if address not in out:
            out.append(address)
    return out


# The server's own resolver (tests replace it).
SYSTEM_RESOLVE: Callable[[str, str], Any] = _system_resolve


def _dns_verdict(values: list[str], record_type: str, expected: str, latency: float) -> dict[str, Any]:
    if not values:
        return check_result("down", f"no {record_type} record", latency_ms=latency)
    if expected and not any(expected.lower() in v.lower() for v in values):
        return check_result("down", "no answer contains the expected text", latency_ms=latency)
    count = len(values)
    return check_result("up", f"{count} {record_type} answer{'s' if count != 1 else ''}", latency_ms=latency)


async def check_dns(probe: dict) -> dict[str, Any]:
    """One DNS check: the lookup of ``target`` for ``record_type``, from
    ``server`` (over UDP, again over TCP when the answer is truncated), or
    from the server's own resolver (A / AAAA). Up when an answer of the type
    came back (and, with ``expected``, one contains it)."""
    options = effective_options(probe)
    record_type = str(options["record_type"])
    expected = str(options.get("expected") or "")
    name = str(probe["target"])
    server = str(options.get("server") or "")
    if record_type == "PTR":
        try:
            name = reverse_name(name)
        except ValueError:
            pass
    started = time.monotonic()
    if not server:
        try:
            values = await SYSTEM_RESOLVE(name, record_type)
        except socket.gaierror:
            return check_result("down", "name does not resolve", latency_ms=_elapsed_ms(started))
        except Exception as exc:  # noqa: BLE001 - a failed lookup is a down check
            return check_result("down", error_detail(exc))
        return _dns_verdict(values, record_type, expected, _elapsed_ms(started))
    try:
        ips = await outbound_http.guard_host(server)
    except OutboundRequestError as exc:
        return check_result("down", error_detail(exc))
    address = str(ips[0]) if ips else server
    txid = secrets.randbelow(0x10000)
    try:
        query = build_dns_query(name, record_type, txid)
    except DnsError, UnicodeError:
        return check_result("down", "the name cannot be sent in a DNS query")
    started = time.monotonic()
    try:
        raw = await DNS_UDP(address, query, txid)
        response = parse_dns_response(raw)
        if response.truncated:
            response = parse_dns_response(await DNS_TCP(address, query))
    except DnsError:
        return check_result("down", "malformed DNS answer", latency_ms=_elapsed_ms(started))
    except Exception as exc:  # noqa: BLE001 - a failed lookup is a down check
        return check_result("down", error_detail(exc))
    latency = _elapsed_ms(started)
    if response.txid != txid:
        return check_result("down", "malformed DNS answer", latency_ms=latency)
    if response.rcode:
        return check_result("down", _RCODES.get(response.rcode, f"DNS error {response.rcode}"), latency_ms=latency)
    values = [value for rtype, value in response.answers if rtype == record_type]
    return _dns_verdict(values, record_type, expected, latency)


# ── ICMP ─────────────────────────────────────────────────────────────────────


async def check_icmp(probe: dict, *, privileged: bool = False) -> dict[str, Any]:
    """One ICMP check: ``count`` echoes to the first approved address of
    the target (``ping_host``; ``privileged`` is the monitoring setting
    ``icmp_privileged``). Up when any echo was answered."""
    options = effective_options(probe)
    count = int(options["count"])
    timeout_s = float(probe.get("timeout_seconds") or DEFAULTS["timeout_seconds"])
    try:
        ips = await outbound_http.guard_host(str(probe["target"]))
    except OutboundRequestError as exc:
        return check_result("down", error_detail(exc))
    if not ips:
        return check_result("down", "name does not resolve")
    result = await ping_host(str(ips[0]), count=count, timeout=timeout_s, privileged=privileged)
    loss = result.get("packet_loss_pct")
    loss = float(loss) if loss is not None else 100.0
    if result.get("error") and not result.get("alive"):
        return check_result("down", str(result["error"]), packet_loss_pct=loss)
    if not result.get("alive"):
        return check_result("down", "no reply", packet_loss_pct=loss)
    return check_result("up", f"{loss:g}% loss", latency_ms=result.get("rtt_ms"), packet_loss_pct=loss)


async def run_check(probe: dict, *, icmp_privileged: bool = False) -> dict[str, Any]:
    """One check of ``probe``, never longer than ``hard_limit_seconds``.
    Never raises: a failure is a ``down`` result."""
    checks = {"http": check_http, "tcp": check_tcp, "dns": check_dns, "app": check_app}
    try:
        async with asyncio.timeout(hard_limit_seconds(probe)):
            if probe["probe_type"] == "icmp":
                return await check_icmp(probe, privileged=icmp_privileged)
            return await checks[str(probe["probe_type"])](probe)
    except TimeoutError:
        return check_result("down", "timeout")
    except Exception as exc:  # noqa: BLE001 - a check never takes the scheduler down
        return check_result("down", error_detail(exc))


# ── State machine ────────────────────────────────────────────────────────────

ALERT_KINDS: tuple[str, ...] = ("down", "latency", "cert")
METRICS: dict[str, str] = {"down": "probe_down", "latency": "probe_latency", "cert": "probe_cert_expiry"}
ALERT_TYPE = "synthetic_probe"


def dedup_key(probe_id: int, kind: str) -> str:
    return f"probe:{int(probe_id)}:{kind}"


@dataclass(frozen=True)
class AlertAction:
    """An alert ``evaluate_check`` wants raised (``raise``) or resolved
    (``resolve``)."""

    action: str
    kind: str
    message: str = ""
    severity: str = "warning"
    value: float | None = None
    threshold: float | None = None


def _cert_window(probe: dict, expires: datetime | None, now: datetime) -> bool | None:
    """Whether a certificate read expires within ``cert_warn_days`` (None:
    no certificate read, or no certificate alert for this probe)."""
    if expires is None:
        return None
    options = effective_options(probe)
    days = int(options.get("cert_warn_days") or 0)
    if not days:
        return False
    if probe["probe_type"] in ("http", "app") and not str(probe["target"]).lower().startswith("https"):
        return None
    return expires - now <= timedelta(days=days)


def _cert_message(name: str, expires: datetime, now: datetime) -> str:
    left = (expires - now).total_seconds() / 86400
    when = expires.astimezone(UTC).strftime("%Y-%m-%d")
    if left < 0:
        return f"Probe '{name}': the certificate expired on {when}"
    return f"Probe '{name}': the certificate expires on {when} (in {int(left)} days)"


def evaluate_check(probe: dict, result: dict, now: datetime) -> tuple[dict[str, Any], list[AlertAction]]:
    """The new state columns of ``probe`` after ``result``, and the alerts
    to raise or resolve.

    ``probe`` carries the stored state (``status``, ``consecutive_failures``,
    ``latency_streak``, ``alert_down``, ``alert_latency``, ``alert_cert``,
    ``cert_expires_at`` as an aware datetime or None) and its settings."""
    name = str(probe.get("name") or "")
    needed = int(probe.get("failures_to_alert") or DEFAULTS["failures_to_alert"])
    warn = probe.get("latency_warn_ms")
    status = str(probe.get("status") or "unknown")
    failures = int(probe.get("consecutive_failures") or 0)
    streak = int(probe.get("latency_streak") or 0)
    flags = {kind: bool(probe.get(f"alert_{kind}")) for kind in ALERT_KINDS}
    actions: list[AlertAction] = []
    up = result["status"] == "up"
    latency = result.get("latency_ms")

    if up:
        failures = 0
        new_status = "up"
        if warn is not None and latency is not None and float(latency) > float(warn):
            streak += 1
        else:
            streak = 0
    else:
        failures += 1
        streak = 0
        new_status = "down" if failures >= needed else status

    if failures >= needed and not flags["down"]:
        actions.append(
            AlertAction(
                "raise",
                "down",
                f"Probe '{name}' is down: {result.get('detail') or 'check failed'} ({failures} checks in a row)",
                str(probe.get("severity") or "critical"),
                value=float(failures),
                threshold=float(needed),
            )
        )
        flags["down"] = True
    elif up and flags["down"]:
        actions.append(AlertAction("resolve", "down"))
        flags["down"] = False

    if warn is not None and streak >= needed and not flags["latency"]:
        actions.append(
            AlertAction(
                "raise",
                "latency",
                f"Probe '{name}': latency {float(latency or 0):g} ms is above {float(warn):g} ms "
                f"({streak} checks in a row)",
                "warning",
                value=float(latency) if latency is not None else None,
                threshold=float(warn),
            )
        )
        flags["latency"] = True
    elif flags["latency"] and (streak == 0 or warn is None):
        actions.append(AlertAction("resolve", "latency"))
        flags["latency"] = False

    expires = result.get("cert_expires_at")
    in_window = _cert_window(probe, expires, now)
    if in_window is True and not flags["cert"] and expires is not None:
        days_left = round((expires - now).total_seconds() / 86400, 1)
        actions.append(
            AlertAction(
                "raise",
                "cert",
                _cert_message(name, expires, now),
                "warning",
                value=days_left,
                threshold=float(effective_options(probe).get("cert_warn_days") or 0),
            )
        )
        flags["cert"] = True
    elif in_window is False and flags["cert"]:
        actions.append(AlertAction("resolve", "cert"))
        flags["cert"] = False

    state: dict[str, Any] = {
        "status": new_status,
        "consecutive_failures": failures,
        "latency_streak": streak,
        "last_checked_at": now,
        "last_latency_ms": latency,
        "last_packet_loss_pct": result.get("packet_loss_pct") if probe.get("probe_type") == "icmp" else None,
        "last_detail": str(result.get("detail") or ""),
        "cert_expires_at": expires if expires is not None else probe.get("cert_expires_at"),
        **{f"alert_{kind}": flags[kind] for kind in ALERT_KINDS},
    }
    if result.get("app") is not None:
        # What the application reported; kept from the last check that read it.
        state["app_json"] = json.dumps({**result["app"], "checked_at": now.astimezone(UTC).isoformat()}, sort_keys=True)
    if new_status != status:
        state["status_since"] = now
    return state, actions
