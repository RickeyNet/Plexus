"""Certificate inventory: what a certificate check of an inventory host is,
and the rules (docs/certificate-monitoring.md).

Storage is ``routes.db.tls_certificates``; the scheduler, the alerts and the
API are ``netcontrol.routes.tls_certificates``. The certificate parser is
``netcontrol.tls_pem`` and the TLS handshake ``synthetic_probes.tls_peer_chain``
(shared with the synthetic probes).

- Settings (``validate_settings`` / ``load_settings``): stored as the
  ``certificate_monitoring`` setting; the ports every host is checked on,
  the schedule, the thresholds and which findings alert.
- ``plan_host_scan``: which ports of a host are checked, or why the host is
  skipped (no address, an address awaiting an admin's confirmation, opted
  out by its own or its inventory group's override).
- ``read_port``: one TLS handshake per port, trust store first, then
  without verification (most devices present a self-signed certificate);
  nothing is sent after the handshake. A port that refuses, times out or
  does not speak TLS has "no certificate": never an alert.
- ``evaluate_alerts``: the expiry tier (``availability.certificate_tier``
  with the settings' thresholds), the weak key / signature finding and what
  to raise and resolve; ``change_action`` for a certificate replaced.
- ``probe_covers`` / ``opnsense_covers``: the rules that keep one
  certificate from raising two expiry alerts.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import ssl
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from netcontrol import synthetic_probes
from netcontrol.integrations.availability import CERTIFICATE_TIER_SEVERITY, certificate_tier
from netcontrol.managed_targets import ADDRESS_AWAITING_CONFIRMATION, address_confirmed
from netcontrol.routes.net_guard import OutboundRequestError, validate_outbound_host
from netcontrol.sso import single_line
from netcontrol.synthetic_probes import AlertAction
from netcontrol.tls_pem import certificate_details, load_der_certificate, name_matches

SETTINGS_KEY = "certificate_monitoring"
ALERT_TYPE = "certificate"
METRICS: dict[str, str] = {"expiry": "cert_expiry", "weak": "cert_weak", "changed": "cert_changed"}
EXPIRY_TIERS: tuple[str, ...] = tuple(CERTIFICATE_TIER_SEVERITY)  # expiring, critical, expired

MAX_PORTS = 16  # per list: the global one, a group's, a host's
MAX_PORTS_TOTAL = 32  # checked on one host
MAX_ADDRESSES = synthetic_probes.MAX_ADDRESSES
INTERVAL_HOURS_RANGE = (1, 168)
CONCURRENCY_RANGE = (1, 32)
TIMEOUT_RANGE = (1, 30)
DAYS_RANGE = (1, 365)
CRITICAL_DAYS_RANGE = (0, 364)
# A host's next check is its interval later, give or take this share of it,
# so hosts added together drift apart.
JITTER_FRACTION = 0.1
WEAK_RSA_BITS = 2048
WEAK_HASHES = {"sha1": "SHA-1", "md5": "MD5"}

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "interval_hours": 24,
    "concurrency": 8,
    "timeout_seconds": 5,
    "ports": [443],
    "warning_days": 30,
    "critical_days": 7,
    "weak_alerts": True,
    "change_alerts": False,
}

# Why a host was not contacted (``plan_host_scan``).
SKIP_NO_ADDRESS = "no management address"
SKIP_OPTED_OUT = "opted out"
SKIP_UNCONFIRMED = ADDRESS_AWAITING_CONFIRMATION

_HOST_LABEL_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


class CertSettingsError(ValueError):
    """A setting or an override is not valid; the message says which."""


# ── Settings ─────────────────────────────────────────────────────────────────


def _int_in(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise CertSettingsError(f"{name} must be a whole number from {low} to {high}")
    if not low <= value <= high:
        raise CertSettingsError(f"{name} must be from {low} to {high}")
    return int(value)


def parse_ports(value: Any, name: str = "ports") -> list[int]:
    """A list of TCP ports (1 to 65535, at most ``MAX_PORTS``), sorted
    without repeats. Raises ``CertSettingsError``."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise CertSettingsError(f"{name} must be a list of port numbers")
    ports: set[int] = set()
    for item in value:
        ports.add(_int_in(f"{name}: port", item, 1, 65535))
    if len(ports) > MAX_PORTS:
        raise CertSettingsError(f"{name}: at most {MAX_PORTS} ports")
    return sorted(ports)


def validate_settings(body: Any, current: dict | None = None) -> dict[str, Any]:
    """The settings from a request body over ``current`` (unknown keys are
    an error, missing ones keep their value). Raises ``CertSettingsError``."""
    if not isinstance(body, dict):
        raise CertSettingsError("The body must be a JSON object")
    unknown = sorted(set(body) - set(DEFAULTS))
    if unknown:
        raise CertSettingsError(f"Unknown settings: {', '.join(unknown)}")
    merged = {**DEFAULTS, **(current or {}), **body}
    out: dict[str, Any] = {}
    for key in ("enabled", "weak_alerts", "change_alerts"):
        if not isinstance(merged[key], bool):
            raise CertSettingsError(f"{key} must be true or false")
        out[key] = merged[key]
    out["interval_hours"] = _int_in("interval_hours", merged["interval_hours"], *INTERVAL_HOURS_RANGE)
    out["concurrency"] = _int_in("concurrency", merged["concurrency"], *CONCURRENCY_RANGE)
    out["timeout_seconds"] = _int_in("timeout_seconds", merged["timeout_seconds"], *TIMEOUT_RANGE)
    out["ports"] = parse_ports(merged["ports"])
    out["warning_days"] = _int_in("warning_days", merged["warning_days"], *DAYS_RANGE)
    out["critical_days"] = _int_in("critical_days", merged["critical_days"], *CRITICAL_DAYS_RANGE)
    if out["critical_days"] >= out["warning_days"]:
        raise CertSettingsError("critical_days must be below warning_days")
    return out


def load_settings(stored: Any) -> dict[str, Any]:
    """The stored settings, each invalid or missing value at its default
    (never raises: a bad stored value must not stop the checks)."""
    out = dict(DEFAULTS)
    if not isinstance(stored, dict):
        return out
    for key in DEFAULTS:
        if key not in stored:
            continue
        try:
            out[key] = validate_settings({key: stored[key]}, out)[key]
        except CertSettingsError:
            continue
    if out["critical_days"] >= out["warning_days"]:
        out["critical_days"], out["warning_days"] = DEFAULTS["critical_days"], DEFAULTS["warning_days"]
    return out


def validate_override(body: Any) -> dict[str, Any]:
    """A host or group override: ``enabled`` (true, false: opted out, null:
    as its group / the global setting) and extra ``ports``. Raises
    ``CertSettingsError``."""
    if not isinstance(body, dict):
        raise CertSettingsError("The body must be a JSON object")
    unknown = sorted(set(body) - {"enabled", "ports"})
    if unknown:
        raise CertSettingsError(f"Unknown fields: {', '.join(unknown)}")
    enabled = body.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise CertSettingsError("enabled must be true, false or null")
    return {"enabled": enabled, "ports": parse_ports(body.get("ports"))}


# ── What a host check covers ─────────────────────────────────────────────────


def plan_host_scan(
    host: dict, settings: dict, host_override: dict | None = None, group_override: dict | None = None
) -> tuple[list[int], str]:
    """``(ports, "")``: the ports of ``host`` to check (the global ports,
    plus its group's and its own extra ports), or ``([], reason)`` when the
    host is not contacted: no address, an address that awaits an admin's
    confirmation (``managed_targets``), or opted out (its own override
    decides; without one, its group's)."""
    if not str(host.get("ip_address") or "").strip():
        return [], SKIP_NO_ADDRESS
    if not address_confirmed(host):
        return [], SKIP_UNCONFIRMED
    enabled: bool | None = (host_override or {}).get("enabled")
    if enabled is None:
        enabled = (group_override or {}).get("enabled")
    if enabled is False:
        return [], SKIP_OPTED_OUT
    ports = set(settings.get("ports") or [])
    ports.update((group_override or {}).get("ports") or [])
    ports.update((host_override or {}).get("ports") or [])
    return sorted(ports)[:MAX_PORTS_TOTAL], ""


def server_name(host: dict) -> str | None:
    """The SNI name sent to a host: its host name when it is a DNS name
    with a dot (an inventory label such as ``core-sw1`` is not), else none."""
    name = str(host.get("hostname") or "").strip().rstrip(".")
    try:
        ipaddress.ip_address(name)
        return None
    except ValueError:
        pass
    return name if _HOST_LABEL_RE.match(name) else None


def match_names(host: dict) -> list[str]:
    """The names a host's certificate should be issued for: its address and
    its host name."""
    return [n for n in (str(host.get("ip_address") or "").strip(), str(host.get("hostname") or "").strip()) if n]


# ── Reading a port ───────────────────────────────────────────────────────────

Handshake = Callable[..., Awaitable[list[bytes]]]
# The TLS handshake (tests replace it): ``(address, port, *, server_name,
# verify, timeout_s) -> [DER, ...]``.
HANDSHAKE: Handshake = synthetic_probes.tls_peer_chain


async def guard_address(address: str) -> list[str]:
    """The addresses of an inventory host's address the checks may contact:
    the outbound address guard's rules (cloud metadata, link-local,
    multicast, reserved and unspecified addresses refused; ``APP_SSRF_ALLOW``
    honoured) except that private and loopback addresses stay allowed, as
    for the monitoring poll of the same host. Raises
    ``OutboundRequestError``."""
    ips = await asyncio.to_thread(validate_outbound_host, address, block_private=False)
    return [str(ip) for ip in ips] or [address]


def none_result(detail: str) -> dict[str, Any]:
    return {"status": "none", "detail": synthetic_probes._safe_detail(detail), "chain": [], "trusted": None}


async def read_port(addresses: Sequence[str], port: int, *, sni: str | None, timeout_s: float) -> dict[str, Any]:
    """The certificate chain on ``port`` of the first address that answers:
    ``{"status": "ok", "chain": [DER, ...], "trusted": bool, "detail"}``, or
    ``{"status": "none", "detail"}`` when no certificate was read (refused,
    timed out, no TLS). Trusted: the chain verified against the system
    trust store (one handshake); otherwise a second handshake reads it
    without verification."""
    last: BaseException | None = None
    for address in list(addresses)[:MAX_ADDRESSES]:
        try:
            chain = await HANDSHAKE(address, port, server_name=sni, verify=True, timeout_s=timeout_s)
            return {"status": "ok", "chain": chain, "trusted": True, "detail": "TLS handshake ok"}
        except ssl.SSLCertVerificationError:
            pass
        except ssl.SSLError as exc:
            # The port answered but no TLS session came up (not TLS, or no
            # protocol version in common): another address would not help.
            return none_result(synthetic_probes.error_detail(exc))
        except Exception as exc:  # noqa: BLE001 - try the next address
            last = exc
            continue
        try:
            chain = await HANDSHAKE(address, port, server_name=sni, verify=False, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - the second handshake failed: nothing read
            return none_result(synthetic_probes.error_detail(exc))
        return {"status": "ok", "chain": chain, "trusted": False, "detail": "TLS handshake ok (not trusted)"}
    return none_result(synthetic_probes.error_detail(last) if last else "connection failed")


def _chain_entry(details: dict[str, Any]) -> dict[str, Any]:
    return {
        "subject": details["subject"],
        "issuer": details["issuer"],
        "not_after": details["not_after"].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fingerprint_sha256": details["fingerprint_sha256"],
        "key_type": details["key_type"],
        "key_bits": details["key_bits"],
        "signature_algorithm": details["signature_algorithm"],
        "self_signed": details["self_signed"],
        "is_ca": details["is_ca"],
    }


def certificate_record(chain: Sequence[bytes], *, trusted: bool | None, names: Iterable[str]) -> dict[str, Any] | None:
    """The stored fields of a chain read from a port: the leaf's details
    (``tls_pem.certificate_details``), ``chain`` (a short entry per
    certificate sent, the leaf first), ``trusted`` and ``name_matches``.
    None when the leaf cannot be parsed."""
    leaf = load_der_certificate(chain[0]) if chain else None
    if leaf is None:
        return None
    details = certificate_details(leaf)
    entries = [_chain_entry(details)]
    for der in list(chain)[1:10]:
        cert = load_der_certificate(der)
        if cert is not None:
            entries.append(_chain_entry(certificate_details(cert)))
    return {**details, "chain": entries, "trusted": trusted, "name_matches": name_matches(details, names)}


# ── Classification and alerts ────────────────────────────────────────────────


def days_left(not_after: datetime | None, now: datetime) -> int | None:
    """Whole days to the end (toward zero), negative once expired."""
    if not_after is None:
        return None
    return int((not_after - now).total_seconds() / 86400)


def expiry_tier(not_after: datetime | None, now: datetime, settings: dict) -> str:
    """``valid``, ``expiring``, ``critical``, ``expired`` or ``unknown``
    (``availability.certificate_tier`` with the settings' thresholds)."""
    return certificate_tier(
        not_after.timestamp() if not_after is not None else None,
        now.timestamp(),
        warning_days=int(settings["warning_days"]),
        critical_days=int(settings["critical_days"]),
    )


def weak_findings(cert: dict) -> list[str]:
    """What is weak about a certificate: an RSA (or DSA) key under 2048
    bits, an SHA-1 or MD5 signature."""
    found: list[str] = []
    bits = cert.get("key_bits")
    if cert.get("key_type") in ("RSA", "DSA") and isinstance(bits, int) and bits < WEAK_RSA_BITS:
        found.append(f"{cert['key_type']} key of {bits} bits (under {WEAK_RSA_BITS})")
    digest = str(cert.get("signature_hash") or "").lower()
    if digest in WEAK_HASHES:
        found.append(f"{WEAK_HASHES[digest]} signature")
    return found


def dedup_key(cert_id: int, kind: str) -> str:
    """``tlscert:<id>:expiry:<tier>``, ``tlscert:<id>:weak``,
    ``tlscert:<id>:changed:<fingerprint prefix>``."""
    return f"{alert_key_prefix(cert_id)}:{kind}"


def alert_key_prefix(cert_id: int) -> str:
    """``tlscert:<id>``: the key every alert of one certificate starts with
    (the Alerts list filters a certificate's alerts by it)."""
    return f"tlscert:{int(cert_id)}"


def metric_of(kind: str) -> str:
    return METRICS[kind.split(":", 1)[0]]


# The most characters of a certificate's name or common name in an alert.
ALERT_NAME_MAX = 200


def label(cert: dict) -> str:
    """How a certificate is named in an alert: ``host:port`` or its name,
    on one line (a name may come from a served certificate or a form)."""
    if cert.get("source") == "manual":
        return single_line(cert.get("name") or "certificate", ALERT_NAME_MAX)
    host = single_line(cert.get("hostname") or cert.get("ip_address") or f"host {cert.get('host_id')}", ALERT_NAME_MAX)
    return f"{host}:{cert.get('port')}"


def _expiry_message(cert: dict, tier: str, left: int | None, not_after: datetime) -> str:
    when = not_after.astimezone(UTC).strftime("%Y-%m-%d")
    common_name = single_line(cert.get("common_name"), ALERT_NAME_MAX)
    subject = f" ({common_name})" if common_name else ""
    if tier == "expired":
        ago = -(left or 0)
        return f"Certificate {label(cert)}{subject} expired on {when}" + (f" ({ago} days ago)" if ago > 0 else "")
    return f"Certificate {label(cert)}{subject} expires on {when} (in {left} days)"


def evaluate_alerts(
    cert: dict, now: datetime, settings: dict, *, covered: bool = False
) -> tuple[dict[str, Any], list[AlertAction]]:
    """The new ``alert_state`` of a certificate and the alerts to raise or
    resolve. ``cert`` carries ``id``, ``source``, ``status`` (``ok`` or
    ``missing`` for a checked one), ``not_after`` (aware), the key and
    signature fields and ``alert_state`` (``{"expiry": tier or "", "weak":
    bool}``). ``covered``: a synthetic probe or the OPNsense tracker
    already alerts on this certificate's expiry (``probe_covers`` /
    ``opnsense_covers``): no expiry alert here.

    Expiry: one alert per tier (``expiring`` a warning, ``critical`` and
    ``expired`` critical, as the OPNsense tracker): a worse tier raises its
    own and resolves the one before; a renewed certificate (a better tier)
    resolves it. A certificate no longer served (``missing``) resolves
    everything. Weak key or signature: one ``info`` alert while the finding
    stands, when ``weak_alerts`` is on."""
    state = dict(cert.get("alert_state") or {})
    current = str(state.get("expiry") or "")
    actions: list[AlertAction] = []
    served = cert.get("status") != "missing"
    not_after = cert.get("not_after")
    tier = expiry_tier(not_after, now, settings) if served else "unknown"
    wanted = tier if tier in EXPIRY_TIERS and not covered and not_after is not None else ""
    if wanted != current:
        if current:
            actions.append(AlertAction("resolve", f"expiry:{current}"))
        if wanted and not_after is not None:
            left = days_left(not_after, now)
            critical = wanted != "expiring"
            actions.append(
                AlertAction(
                    "raise",
                    f"expiry:{wanted}",
                    _expiry_message(cert, wanted, left, not_after),
                    CERTIFICATE_TIER_SEVERITY[wanted],
                    value=float(left) if left is not None else None,
                    threshold=float(settings["critical_days"] if critical else settings["warning_days"]),
                )
            )
    state["expiry"] = wanted
    findings = weak_findings(cert) if served and cert.get("source") != "manual" else []
    weak = bool(findings) and bool(settings.get("weak_alerts"))
    if weak and not state.get("weak"):
        actions.append(AlertAction("raise", "weak", f"Certificate {label(cert)}: weak {', '.join(findings)}", "info"))
    elif not weak and state.get("weak"):
        actions.append(AlertAction("resolve", "weak"))
    state["weak"] = weak
    return state, actions


def change_action(cert: dict, old: dict, settings: dict) -> AlertAction | None:
    """The informational alert of a certificate replaced on its port (only
    with ``change_alerts`` on): the old and new fingerprint and end date."""
    if not settings.get("change_alerts"):
        return None
    new_fp = str(cert.get("fingerprint_sha256") or "")
    before = old.get("not_after")
    after = cert.get("not_after")
    ends = ""
    if isinstance(before, datetime) and isinstance(after, datetime):
        ends = f"; valid until {before:%Y-%m-%d} before, {after:%Y-%m-%d} now"
    return AlertAction(
        "raise",
        f"changed:{new_fp[:16]}",
        f"Certificate {label(cert)} changed: fingerprint {str(old.get('fingerprint_sha256') or '')[:16]}... "
        f"replaced by {new_fp[:16]}...{ends}",
        "info",
    )


# ── One alert per certificate ────────────────────────────────────────────────


def _same_host_name(a: str, b: str) -> bool:
    a, b = a.strip().lower().rstrip("."), b.strip().lower().rstrip(".")
    if not a or not b:
        return False
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return a == b


def probe_target(probe: dict) -> tuple[str, int] | None:
    """The (host, port) whose certificate a synthetic probe alerts on, or
    None when it raises no certificate alert (not https / TLS, disabled,
    ``cert_warn_days`` 0)."""
    if not probe.get("enabled"):
        return None
    options = synthetic_probes.effective_options(probe)
    if not int(options.get("cert_warn_days") or 0):
        return None
    if probe.get("probe_type") in ("http", "app"):
        parts = urlsplit(str(probe.get("target") or ""))
        if parts.scheme.lower() != "https" or not parts.hostname:
            return None
        try:
            port = parts.port or 443
        except ValueError:
            return None
        return parts.hostname, port
    if probe.get("probe_type") == "tcp" and options.get("tls") and probe.get("port"):
        return str(probe.get("target") or ""), int(probe["port"])
    return None


def probe_covers(probe: dict, host: dict, port: int) -> bool:
    """Whether a synthetic probe already raises ``probe_cert_expiry`` for
    the certificate on ``port`` of ``host``: an enabled https or TLS probe
    with certificate alerts on the same port whose inventory host is this
    host, or whose target is the host's address or host name."""
    found = probe_target(probe)
    if found is None or found[1] != int(port):
        return False
    if probe.get("host_id") is not None and int(probe["host_id"]) == int(host.get("id") or 0):
        return True
    return any(_same_host_name(found[0], str(host.get(k) or "")) for k in ("ip_address", "hostname"))


def opnsense_covers(records: Iterable[dict], cert: dict) -> bool:
    """Whether the OPNsense certificate tracker already alerts on this
    certificate: one of the firewall's tracked certificates (topology
    ``certificate`` entities of the same inventory host, ``meta``
    ``valid_to`` / ``common_name``) ends at the same second and has the
    same common name (or none)."""
    not_after = cert.get("not_after")
    if not isinstance(not_after, datetime):
        return False
    for record in records:
        meta = record.get("meta") or {}
        try:
            valid_to = datetime.fromisoformat(str(meta.get("valid_to") or ""))
        except ValueError:
            continue
        if valid_to.tzinfo is None:
            valid_to = valid_to.replace(tzinfo=UTC)
        if int(valid_to.timestamp()) != int(not_after.timestamp()):
            continue
        name = str(meta.get("common_name") or "")
        if not name or name == str(cert.get("common_name") or ""):
            return True
    return False


def outbound_refusal(exc: OutboundRequestError) -> str:
    return f"refused by the outbound address guard: {exc}"
