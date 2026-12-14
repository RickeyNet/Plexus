"""
notification_channels.py -- Outbound alert notification channels.

Monitoring alerts are persisted to `monitoring_alerts` and surfaced in the SPA,
but a toast in a browser tab nobody is watching does not wake the on-call
engineer at 3 AM. This module owns the engine that turns each NEWLY created
monitoring alert into one or more outbound notifications: email (SMTP),
PagerDuty Events API v2, a generic JSON webhook, Microsoft Teams incoming
webhooks, Slack and Webex ChatOps bots, and operator-managed Matrix and
Session relays.

Architecture (mirrors ``siem_forwarder``)
-----------------------------------------
- Configuration is a JSON list of "channels" persisted in `auth_settings`
  under the key `notification_channels`, alongside a list of default channel
  ids used for alerts that aren't tied to a user rule (built-in thresholds,
  baseline deviations, route churn).
- Each notice waits in the stored outbox (``notification_outbox``, one row per
  notice and channel), so a restart or a channel edit loses none. The
  dispatcher is a set of per-channel async tasks started in the FastAPI
  lifespan; each claims rows (a lease: two processes never send the same
  row), highest severity first, and sends up to ``concurrency`` at once, so
  one slow endpoint does not hold the channel's other notices.
- A failed send frees its row for a retry after an exponential backoff, up to
  ``max_retries``; the row is not held while it waits. When a channel holds
  ``queue_size`` notices, its lowest-severity oldest one is dropped. Every
  drop and give-up is kept on the alert's timeline
  (``monitoring_alert_notifications``). Alert *creation* never waits on a
  wedged notification endpoint: it only stores the rows.
- Per-channel runtime stats (`delivered`, `dropped`, `last_error`, ...) are
  exposed via the admin API so operators can see at a glance whether
  notifications are healthy.

Dedup / suppression
-------------------
The engine is fed only when ``create_monitoring_alert`` performs a *new*
insert -- repeated occurrences of the same condition bump the existing alert's
occurrence count and do NOT re-fire the hook, so a flapping interface does not
generate a notification storm. Suppression windows are enforced upstream in
the alert evaluator (``is_alert_suppressed``), so a suppressed condition never
reaches this module.

Failure model
-------------
Each stored notice is sent once: a sender deletes its row as soon as the send
returns, and a sender stopped mid-send (a restart, a channel edit) frees the
rows it held for the next one. A process that dies between a send and the
delete leaves the row to be sent again when its lease ends
(``_CLAIM_LEASE_SECONDS``). The `monitoring_alerts` row is the source of
truth; alert inserts are never gated on notification delivery.
"""

from __future__ import annotations

import asyncio
import json
import os
import smtplib
import socket
import ssl
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.chat_relay import RELAY_PLATFORMS, valid_relay_id, valid_relay_secret
from netcontrol.routes.outbound_http import (
    DELIVERY_RESPONSE_MAX_BYTES,
    OutboundRequestError,
    delivery_error_text,
    guard_host,
    guard_url,
    send_request,
    tls_verify,
)
from netcontrol.secret_fields import (
    NOTIFICATION_CHANNEL_SECRET_FIELDS,
    SECRET_MASK,
    compared_tls_verify,
    refuse_secret_reuse,
    url_origin,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.notify")

# ── Constants ────────────────────────────────────────────────────────────────

SUPPORTED_TYPES = ("email", "pagerduty", "webhook", "teams", "slack", "webex", *RELAY_PLATFORMS)
# Delivered through the ChatOps bot of the same platform (docs/chatops.md).
CHAT_TYPES = ("slack", "webex")
# Alerts only ever carry these three severities (see monitoring evaluator),
# but we accept "info" as a floor so a channel can opt in to everything.
SUPPORTED_SEVERITIES = ("info", "warning", "critical")
_SEVERITY_ORDER = {name: i for i, name in enumerate(SUPPORTED_SEVERITIES)}

REDACTION_MASK = SECRET_MASK

DEFAULT_QUEUE_SIZE = 1000
DEFAULT_CONCURRENCY = 4  # sends of one channel at once
MAX_CONCURRENCY = 16
DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_BASE = 1.0  # seconds
DEFAULT_BACKOFF_CAP = 60.0  # seconds
DEFAULT_HTTP_TIMEOUT = 10.0  # seconds
DEFAULT_SMTP_TIMEOUT = 15.0  # seconds

PAGERDUTY_ENQUEUE_URL = "https://events.pagerduty.com/v2/enqueue"

# Map our alert severity to the PagerDuty Events API v2 severity vocabulary.
_PAGERDUTY_SEVERITY = {"critical": "critical", "warning": "warning", "info": "info"}
# Teams MessageCard theme colour per severity (hex, no leading #).
_TEAMS_COLOR = {"critical": "D13438", "warning": "F7A700", "info": "0078D4"}


# ── Channel config + runtime stats ───────────────────────────────────────────


@dataclass
class ChannelConfig:
    """Validated, in-memory representation of one notification channel."""

    id: str
    name: str
    enabled: bool
    type: str  # SUPPORTED_TYPES
    severity_floor: str  # info | warning | critical
    queue_size: int
    max_retries: int
    backoff_base: float
    backoff_cap: float
    concurrency: int = DEFAULT_CONCURRENCY

    # email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_use_tls: bool = True  # STARTTLS
    smtp_use_ssl: bool = False  # implicit TLS (SMTPS)
    smtp_username: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    mail_to: str = ""  # comma/space separated recipient list

    # pagerduty
    routing_key: str = ""  # Events API v2 integration key (secret)

    # webhook
    webhook_url: str = ""
    webhook_auth_header: str = ""  # header name, e.g. "Authorization"
    webhook_auth_value: str = ""  # header value (secret)
    verify_tls: bool = True

    # teams
    teams_webhook_url: str = ""

    # Slack/Webex: native ChatOps destination. Matrix/Session: relay destination.
    chat_channel: str = ""
    relay_url: str = ""
    relay_token: str = ""


@dataclass
class ChannelRuntime:
    """Per-channel runtime state - counters, last error, the sender task.
    The notices themselves wait in the stored outbox."""

    config: ChannelConfig
    task: asyncio.Task | None = None
    # Set when a notice is stored for the channel or a retry comes due.
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    queue_depth: int = 0  # stored notices waiting, as of the last pass
    sending: set = field(default_factory=set)  # send tasks in flight
    finishing: set = field(default_factory=set)  # sent/given-up rows being removed
    delivered: int = 0
    dropped_queue_full: int = 0
    dropped_below_severity: int = 0
    delivery_failures: int = 0
    last_error: str = ""
    last_delivery_at: str = ""
    last_failure_at: str = ""
    _stop_event: asyncio.Event = field(default_factory=asyncio.Event)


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
    return max(low, min(high, ival))


def _coerce_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        fval = float(value)
    except TypeError, ValueError:
        return default
    return max(low, min(high, fval))


def _valid_relay_url(url: str) -> bool:
    if not url or any(ch.isspace() or not ch.isprintable() or ch in "\\?#" for ch in url):
        return False
    try:
        parsed = urlsplit(url)
        return bool(parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.port != 0)
    except ValueError:
        return False


def sanitize_channel(raw: dict | None) -> ChannelConfig | None:
    """Validate a single channel dict; return a ChannelConfig or None.

    Invalid channels are dropped silently here - the admin API surfaces a 400
    on create/update, this is the safety net on load.
    """
    if not isinstance(raw, dict):
        return None
    channel_id = str(raw.get("id") or "").strip()
    if not channel_id:
        return None
    ctype = str(raw.get("type") or "").strip().lower()
    if ctype not in SUPPORTED_TYPES:
        return None
    name = str(raw.get("name") or "").strip() or channel_id
    severity = str(raw.get("severity_floor") or "warning").strip().lower()
    if severity not in SUPPORTED_SEVERITIES:
        severity = "warning"

    cfg = ChannelConfig(
        id=channel_id,
        name=name,
        enabled=_coerce_bool(raw.get("enabled"), True),
        type=ctype,
        severity_floor=severity,
        queue_size=_coerce_int(raw.get("queue_size"), DEFAULT_QUEUE_SIZE, 10, 100_000),
        max_retries=_coerce_int(raw.get("max_retries"), DEFAULT_MAX_RETRIES, 0, 20),
        backoff_base=_coerce_float(raw.get("backoff_base"), DEFAULT_BACKOFF_BASE, 0.1, 30.0),
        backoff_cap=_coerce_float(raw.get("backoff_cap"), DEFAULT_BACKOFF_CAP, 1.0, 600.0),
        concurrency=_coerce_int(raw.get("concurrency"), DEFAULT_CONCURRENCY, 1, MAX_CONCURRENCY),
        smtp_host=str(raw.get("smtp_host") or "").strip(),
        smtp_port=_coerce_int(raw.get("smtp_port"), 587, 1, 65535),
        smtp_use_tls=_coerce_bool(raw.get("smtp_use_tls"), True),
        smtp_use_ssl=_coerce_bool(raw.get("smtp_use_ssl"), False),
        smtp_username=str(raw.get("smtp_username") or "").strip(),
        smtp_password=str(raw.get("smtp_password") or ""),
        mail_from=str(raw.get("mail_from") or "").strip(),
        mail_to=str(raw.get("mail_to") or "").strip(),
        routing_key=str(raw.get("routing_key") or "").strip(),
        webhook_url=str(raw.get("webhook_url") or "").strip(),
        webhook_auth_header=str(raw.get("webhook_auth_header") or "").strip(),
        webhook_auth_value=str(raw.get("webhook_auth_value") or ""),
        verify_tls=_coerce_bool(raw.get("verify_tls"), True),
        teams_webhook_url=str(raw.get("teams_webhook_url") or "").strip(),
        chat_channel=str(raw.get("chat_channel") or "").strip(),
        relay_url=str(raw.get("relay_url") or "").strip(),
        relay_token=str(raw.get("relay_token") or "").strip(),
    )

    # Type-specific required fields. A channel that can't possibly deliver is
    # rejected so it never silently swallows alerts.
    if ctype == "email":
        if not cfg.smtp_host or not cfg.mail_from or not _parse_recipients(cfg.mail_to):
            return None
    elif ctype == "pagerduty":
        if not cfg.routing_key:
            return None
    elif ctype == "webhook":
        if not cfg.webhook_url.lower().startswith(("http://", "https://")):
            return None
    elif ctype == "teams":
        if not cfg.teams_webhook_url.lower().startswith(("http://", "https://")):
            return None
    elif ctype in CHAT_TYPES:
        if not cfg.chat_channel or len(cfg.chat_channel) > 200:
            return None
    elif ctype in RELAY_PLATFORMS:
        if not (
            cfg.verify_tls
            and _valid_relay_url(cfg.relay_url)
            and valid_relay_secret(cfg.relay_token)
            and valid_relay_id(ctype, cfg.chat_channel, destination=True)
        ):
            return None
    return cfg


def sanitize_channels(raw: Any) -> list[ChannelConfig]:
    """Sanitize the persisted list of channels. Skips invalid / duplicate rows."""
    if not isinstance(raw, list):
        return []
    out: list[ChannelConfig] = []
    seen: set[str] = set()
    for entry in raw:
        cfg = sanitize_channel(entry)
        if cfg is None or cfg.id in seen:
            continue
        seen.add(cfg.id)
        out.append(cfg)
    return out


def channel_config_to_dict(cfg: ChannelConfig, *, redact_secrets: bool = True) -> dict:
    """Serialize a ChannelConfig to a JSON-able dict. Optionally redacts the
    secret fields for API responses."""

    def secret(value: str) -> str:
        return REDACTION_MASK if (redact_secrets and value) else value

    return {
        "id": cfg.id,
        "name": cfg.name,
        "enabled": cfg.enabled,
        "type": cfg.type,
        "severity_floor": cfg.severity_floor,
        "queue_size": cfg.queue_size,
        "max_retries": cfg.max_retries,
        "backoff_base": cfg.backoff_base,
        "backoff_cap": cfg.backoff_cap,
        "concurrency": cfg.concurrency,
        "smtp_host": cfg.smtp_host,
        "smtp_port": cfg.smtp_port,
        "smtp_use_tls": cfg.smtp_use_tls,
        "smtp_use_ssl": cfg.smtp_use_ssl,
        "smtp_username": cfg.smtp_username,
        "smtp_password": secret(cfg.smtp_password),
        "mail_from": cfg.mail_from,
        "mail_to": cfg.mail_to,
        "routing_key": secret(cfg.routing_key),
        "webhook_url": cfg.webhook_url,
        "webhook_auth_header": cfg.webhook_auth_header,
        "webhook_auth_value": secret(cfg.webhook_auth_value),
        "verify_tls": cfg.verify_tls,
        "teams_webhook_url": cfg.teams_webhook_url,
        "chat_channel": cfg.chat_channel,
        "relay_url": cfg.relay_url,
        "relay_token": secret(cfg.relay_token),
    }


_SECRET_FIELDS = NOTIFICATION_CHANNEL_SECRET_FIELDS


def merge_secrets(new: dict, existing: ChannelConfig | None) -> dict:
    """If the client posts the redaction sentinel for a secret field, keep the
    previously stored value instead of overwriting it with the mask."""
    if existing is None:
        return new
    for fname in _SECRET_FIELDS:
        if new.get(fname) == REDACTION_MASK:
            new[fname] = getattr(existing, fname)
    return new


def reused_secrets(new: dict, existing: ChannelConfig | None) -> list[str]:
    """The stored secrets a submitted channel keeps by sending the mask."""
    if existing is None:
        return []
    return [f for f in _SECRET_FIELDS if new.get(f) == REDACTION_MASK and getattr(existing, f)]


def _secret_destination(cfg: ChannelConfig) -> dict:
    """Where a channel's secrets are sent: the SMTP server and whether the
    session is encrypted, the webhook address and its certificate check."""
    return {
        "smtp_host": cfg.smtp_host.lower(),
        "smtp_port": cfg.smtp_port,
        "smtp_tls": cfg.smtp_use_tls or cfg.smtp_use_ssl,
        "webhook_url": url_origin(cfg.webhook_url),
        "verify_tls": cfg.verify_tls,
    }


def refuse_moved_secrets(existing: ChannelConfig, cfg: ChannelConfig, reused: list[str]) -> None:
    """Raise ``ValueError`` when the update ``cfg`` sends the ``reused``
    stored secrets somewhere else than ``existing`` did (another server or
    address, encryption or certificate checks turned off): they must be
    entered again (``secret_fields.refuse_secret_reuse``)."""
    if "relay_token" in reused:
        refuse_secret_reuse(
            vars(existing), vars(cfg), ("type", "relay_url", "chat_channel"), stored=["relay_token"], resent=[]
        )
    old = _secret_destination(existing)
    new = _secret_destination(cfg)
    for flag in ("smtp_tls", "verify_tls"):
        new[flag] = compared_tls_verify(old[flag], new[flag])
    refuse_secret_reuse(old, new, tuple(old), stored=[f for f in reused if f != "relay_token"], resent=[])


def _parse_recipients(raw: str) -> list[str]:
    """Split a comma/whitespace/semicolon separated recipient string."""
    if not raw:
        return []
    parts = raw.replace(";", ",").replace("\n", ",").split(",")
    out = []
    for p in parts:
        for tok in p.split():
            tok = tok.strip()
            if tok:
                out.append(tok)
    return out


def parse_channel_ids(raw: Any) -> list[str]:
    """Normalize a channel-id assignment into a list of strings.

    Accepts a JSON list, a JSON-encoded list string, or a comma-separated
    string (the alert_rules column is TEXT).
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except (ValueError, TypeError) as exc:
                LOGGER.warning("notify: channel_ids JSON parse failed, falling back to comma split: %s", exc)
        return [t.strip() for t in s.split(",") if t.strip()]
    return []


# ── Formatters ───────────────────────────────────────────────────────────────


def _severity_label(severity: str) -> str:
    s = (severity or "warning").lower()
    return s if s in SUPPORTED_SEVERITIES else "warning"


def is_recovery(alert: dict) -> bool:
    """Whether the event is a recovery notice (``on_alert_resolved``): the
    alert it names was resolved by its source."""
    return alert.get("event") == "resolved"


def is_escalation(alert: dict) -> bool:
    """Whether the event is an escalation notice (``db.escalate_alert``):
    the alert it names was raised to a higher severity, carried as
    ``severity`` (each channel's floor is checked against it) with the
    one before as ``previous_severity``."""
    return alert.get("event") == "escalated"


def is_policy_step(alert: dict) -> bool:
    """Whether the event is an escalation policy step's notice
    (``netcontrol.escalation_policies``): the alert is still open and
    unacknowledged; it carries ``policy_name``, ``step_number`` (from 1),
    ``repeat`` (0 the first time through) and ``oncall_name``."""
    return alert.get("event") == "policy_step"


def is_incident(alert: dict) -> bool:
    """Whether the event is a new incident's notice (``netcontrol.incidents``):
    the alerts of one event grouped into one incident; it carries
    ``incident_id``, ``incident_title``, ``incident_alerts`` (how many so
    far) and ``incident_path``, and names the alert that opened it."""
    return alert.get("event") == "incident"


def policy_step_text(alert: dict) -> str:
    """``step 2, repeat 1, on call: Alex`` for a policy step's notice, else ''."""
    if not is_policy_step(alert):
        return ""
    parts = [f"step {alert.get('step_number') or 1}"]
    if int(alert.get("repeat") or 0) > 0:
        parts.append(f"repeat {alert.get('repeat')}")
    if alert.get("oncall_name"):
        parts.append(f"on call: {alert.get('oncall_name')}")
    return ", ".join(parts)


def alert_summary(alert: dict) -> str:
    """One-line human summary used as the notification title."""
    host = alert.get("hostname") or f"host {alert.get('host_id', '?')}"
    sev = "RESOLVED" if is_recovery(alert) else _severity_label(alert.get("severity", "warning")).upper()
    metric = alert.get("metric", "alert")
    if is_escalation(alert):
        sev = f"ESCALATED {sev}"
    elif is_policy_step(alert):
        sev = f"{sev}, UNACKNOWLEDGED {policy_step_text(alert).upper()}"
    elif is_incident(alert):
        count = int(alert.get("incident_alerts") or 1)
        return (
            f"[Plexus][{sev} INCIDENT] {alert.get('incident_title') or host}: {count} alert{'s' if count != 1 else ''}"
        )
    return f"[Plexus][{sev}] {host}: {metric}"


def format_pagerduty(alert: dict, cfg: ChannelConfig) -> dict:
    """PagerDuty Events API v2 ``trigger`` payload.

    The alert's dedup_key is reused as PagerDuty's dedup_key so repeated
    Plexus alerts collapse onto the same PagerDuty incident.
    """
    sev = _PAGERDUTY_SEVERITY.get(_severity_label(alert.get("severity", "warning")), "warning")
    host = alert.get("hostname") or f"host {alert.get('host_id', '?')}"
    custom: dict[str, Any] = {
        "alert_id": alert.get("alert_id"),
        "host_id": alert.get("host_id"),
        "metric": alert.get("metric"),
        "alert_type": alert.get("alert_type"),
        "message": alert.get("message"),
    }
    if alert.get("value") is not None:
        custom["value"] = alert.get("value")
    if alert.get("threshold") is not None:
        custom["threshold"] = alert.get("threshold")
    if alert.get("rule_id") is not None:
        custom["rule_id"] = alert.get("rule_id")

    payload: dict[str, Any] = {
        "routing_key": cfg.routing_key,
        "event_action": "resolve" if is_recovery(alert) else "trigger",
        "payload": {
            "summary": (alert.get("message") or alert_summary(alert))[:1024],
            "source": host,
            "severity": sev,
            "component": alert.get("metric", ""),
            "group": "plexus-monitoring",
            "custom_details": custom,
        },
    }
    dedup = alert.get("dedup_key") or ""
    if dedup:
        payload["dedup_key"] = dedup
    if alert.get("timestamp"):
        payload["payload"]["timestamp"] = alert.get("timestamp")
    return payload


def format_webhook(alert: dict) -> dict:
    """Generic webhook JSON body. Stable, source-tagged shape."""
    return {
        "source": "plexus",
        "event": (
            "monitoring.alert.resolved"
            if is_recovery(alert)
            else "monitoring.alert.escalated"
            if is_escalation(alert)
            else "monitoring.alert.policy_step"
            if is_policy_step(alert)
            else "monitoring.incident"
            if is_incident(alert)
            else "monitoring.alert"
        ),
        "alert_id": alert.get("alert_id"),
        "host_id": alert.get("host_id"),
        "hostname": alert.get("hostname", ""),
        "severity": _severity_label(alert.get("severity", "warning")),
        "metric": alert.get("metric", ""),
        "alert_type": alert.get("alert_type", ""),
        "message": alert.get("message", ""),
        "value": alert.get("value"),
        "threshold": alert.get("threshold"),
        "rule_id": alert.get("rule_id"),
        "previous_severity": alert.get("previous_severity", "") if is_escalation(alert) else "",
        "dedup_key": alert.get("dedup_key", ""),
        "subject_kind": alert.get("subject_kind", ""),
        "subject_ref": alert.get("subject_ref", ""),
        "timestamp": alert.get("timestamp", ""),
        **(
            {
                "policy_name": alert.get("policy_name", ""),
                "step_number": alert.get("step_number"),
                "repeat": alert.get("repeat", 0),
                "oncall_name": alert.get("oncall_name", ""),
            }
            if is_policy_step(alert)
            else {}
        ),
        **(
            {
                "incident_id": alert.get("incident_id"),
                "incident_title": alert.get("incident_title", ""),
                "incident_alerts": alert.get("incident_alerts"),
                "incident_path": alert.get("incident_path", ""),
            }
            if is_incident(alert)
            else {}
        ),
    }


def alert_facts(alert: dict) -> list[tuple[str, str]]:
    """The label / value facts of an alert card (Teams, Slack, Webex)."""
    sev = _severity_label(alert.get("severity", "warning"))
    host = alert.get("hostname") or f"host {alert.get('host_id', '?')}"
    facts = [("Host", str(host)), ("Severity", sev.upper()), ("Metric", str(alert.get("metric", "")))]
    if is_recovery(alert):
        facts.append(("State", "Resolved"))
    elif is_escalation(alert):
        before = str(alert.get("previous_severity") or "").lower()
        facts.append(("State", f"Escalated from {before}" if before else "Escalated"))
    elif is_policy_step(alert):
        facts.append(
            ("State", f"Unacknowledged ({alert.get('policy_name') or 'escalation policy'}, {policy_step_text(alert)})")
        )
    elif is_incident(alert):
        facts.append(("State", f"Incident {alert.get('incident_id')}, {alert.get('incident_alerts') or 1} alert(s)"))
    if alert.get("value") is not None:
        facts.append(("Value", str(alert.get("value"))))
    if alert.get("threshold") is not None:
        facts.append(("Threshold", str(alert.get("threshold"))))
    if alert.get("timestamp"):
        facts.append(("Time", str(alert.get("timestamp"))))
    return facts


def format_teams(alert: dict) -> dict:
    """Microsoft Teams legacy MessageCard (Office 365 connector) payload.

    MessageCard is what incoming-webhook connectors render; the newer Adaptive
    Card flow requires Workflows/Power Automate and is out of scope for v1.
    """
    sev = _severity_label(alert.get("severity", "warning"))
    facts = [{"name": name, "value": value} for name, value in alert_facts(alert)]
    return {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": _TEAMS_COLOR.get(sev, "F7A700"),
        "summary": alert_summary(alert),
        "title": alert_summary(alert),
        "sections": [
            {
                "activityTitle": "Plexus Network Monitoring Alert",
                "facts": facts,
                "text": str(alert.get("message", "")),
            }
        ],
    }


def _escalated_note(alert: dict) -> str:
    """`` (escalated from warning)`` for an escalation notice, `` (unacknowledged:
    step 2 of Network on call)`` for a policy step's, `` (incident 7, 12
    alerts)`` for a new incident's, else nothing."""
    if is_incident(alert):
        return f" (incident {alert.get('incident_id')}, {alert.get('incident_alerts') or 1} alert(s))"
    if is_policy_step(alert):
        return f" (unacknowledged: {policy_step_text(alert)} of {alert.get('policy_name') or 'its escalation policy'})"
    if not is_escalation(alert):
        return ""
    before = str(alert.get("previous_severity") or "").lower()
    return f" (escalated from {before})" if before else " (escalated)"


def build_email(alert: dict, cfg: ChannelConfig) -> EmailMessage:
    """Build the MIME message for an email channel."""
    msg = EmailMessage()
    msg["Subject"] = alert_summary(alert)
    msg["From"] = cfg.mail_from
    msg["To"] = ", ".join(_parse_recipients(cfg.mail_to))
    msg["Date"] = formatdate(localtime=True)
    sev = _severity_label(alert.get("severity", "warning")).upper()
    host = alert.get("hostname") or f"host {alert.get('host_id', '?')}"
    # An alert of no inventory host (a vendor site, a floor-plan site) has no id.
    host_id = f" (id {alert['host_id']})" if alert.get("host_id") is not None else ""
    lines = [
        f"Severity:  {sev}" + (" (resolved)" if is_recovery(alert) else _escalated_note(alert)),
        f"Host:      {host}{host_id}",
        f"Metric:    {alert.get('metric', '')}",
        f"Type:      {alert.get('alert_type', '')}",
    ]
    if alert.get("value") is not None:
        lines.append(f"Value:     {alert.get('value')}")
    if alert.get("threshold") is not None:
        lines.append(f"Threshold: {alert.get('threshold')}")
    if alert.get("timestamp"):
        lines.append(f"Time:      {alert.get('timestamp')}")
    lines.append("")
    lines.append(alert.get("message", ""))
    lines.append("")
    lines.append("-- Plexus Network Management Platform")
    msg.set_content("\n".join(lines))
    return msg


# ── Channel drivers ──────────────────────────────────────────────────────────


def _httpx_verify(cfg: ChannelConfig) -> Any:
    return tls_verify(cfg.verify_tls)


async def _deliver_pagerduty(cfg: ChannelConfig, alert: dict) -> None:
    body = format_pagerduty(alert, cfg)
    async with httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT) as client:
        resp = await client.post(PAGERDUTY_ENQUEUE_URL, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"pagerduty HTTP {resp.status_code}: {resp.text[:200]}")


async def _guard_url(url: str) -> None:
    """SSRF pre-check for admin-configured webhook targets."""
    try:
        await guard_url(url)
    except OutboundRequestError as exc:
        raise RuntimeError(f"webhook target rejected: {exc}") from exc


async def _deliver_webhook(cfg: ChannelConfig, alert: dict) -> None:
    body = format_webhook(alert)
    headers = {"Content-Type": "application/json"}
    if cfg.webhook_auth_header and cfg.webhook_auth_value:
        headers[cfg.webhook_auth_header] = cfg.webhook_auth_value
    await _guard_url(cfg.webhook_url)
    resp = await send_request(
        "POST",
        cfg.webhook_url,
        json=body,
        headers=headers,
        verify=_httpx_verify(cfg),
        timeout_s=DEFAULT_HTTP_TIMEOUT,
        max_bytes=DELIVERY_RESPONSE_MAX_BYTES,
        truncate=True,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"webhook HTTP {resp.status_code}: {resp.text[:200]}")


async def _deliver_relay(cfg: ChannelConfig, alert: dict) -> None:
    response = await send_request(
        "POST",
        cfg.relay_url,
        json={**format_webhook(alert), "version": 1, "platform": cfg.type, "destination": cfg.chat_channel},
        headers={"Authorization": f"Bearer {cfg.relay_token}"},
        verify=True,
        timeout_s=DEFAULT_HTTP_TIMEOUT,
        max_bytes=DELIVERY_RESPONSE_MAX_BYTES,
        truncate=True,
    )
    if not 200 <= response.status_code < 300:
        # A relay may echo private data in its response. Never surface the body.
        raise RuntimeError(f"{cfg.type} relay HTTP {response.status_code}")


async def _deliver_teams(cfg: ChannelConfig, alert: dict) -> None:
    body = format_teams(alert)
    await _guard_url(cfg.teams_webhook_url)
    resp = await send_request(
        "POST",
        cfg.teams_webhook_url,
        json=body,
        verify=_httpx_verify(cfg),
        timeout_s=DEFAULT_HTTP_TIMEOUT,
        max_bytes=DELIVERY_RESPONSE_MAX_BYTES,
        truncate=True,
    )
    # Teams connectors return 200 with body "1" on success.
    if resp.status_code >= 400:
        raise RuntimeError(f"teams HTTP {resp.status_code}: {resp.text[:200]}")


def _send_email_blocking(cfg: ChannelConfig, msg: EmailMessage) -> None:
    """Synchronous SMTP send. Runs in a thread executor (smtplib is blocking).

    Honours implicit TLS (SMTPS) vs STARTTLS, optional auth.
    """
    recipients = _parse_recipients(cfg.mail_to)
    if cfg.smtp_use_ssl:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=DEFAULT_SMTP_TIMEOUT, context=context) as server:
            if cfg.smtp_username:
                server.login(cfg.smtp_username, cfg.smtp_password)
            server.send_message(msg, from_addr=cfg.mail_from, to_addrs=recipients)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=DEFAULT_SMTP_TIMEOUT) as server:
            server.ehlo()
            if cfg.smtp_use_tls:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            if cfg.smtp_username:
                server.login(cfg.smtp_username, cfg.smtp_password)
            server.send_message(msg, from_addr=cfg.mail_from, to_addrs=recipients)


async def check_smtp_host(cfg: ChannelConfig) -> None:
    """The outbound address guard on an email channel's SMTP server (a no-op
    for other channel types). Raises ``OutboundRequestError`` (a
    ``ValueError``) naming the guard when the server is refused; the admin
    save route turns it into a 400."""
    if cfg.type != "email" or not cfg.smtp_host:
        return
    try:
        await guard_host(cfg.smtp_host)
    except OutboundRequestError as exc:
        raise OutboundRequestError(f"SMTP server refused by the outbound address guard: {exc}") from None


async def _deliver_email(cfg: ChannelConfig, alert: dict) -> None:
    msg = build_email(alert, cfg)
    await check_smtp_host(cfg)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _send_email_blocking, cfg, msg)


async def deliver(cfg: ChannelConfig, alert: dict) -> None:
    """Format and send one alert through one channel. Raises on failure."""
    if cfg.type in CHAT_TYPES:
        # Imported here: the ChatOps package imports the MCP tools.
        from netcontrol.chatops.notify import deliver_chat_alert

        await deliver_chat_alert(cfg.type, cfg.chat_channel, alert)
    elif cfg.type == "email":
        await _deliver_email(cfg, alert)
    elif cfg.type == "pagerduty":
        await _deliver_pagerduty(cfg, alert)
    elif cfg.type == "webhook":
        await _deliver_webhook(cfg, alert)
    elif cfg.type == "teams":
        await _deliver_teams(cfg, alert)
    elif cfg.type in RELAY_PLATFORMS:
        await _deliver_relay(cfg, alert)
    else:
        raise ValueError(f"unsupported channel type: {cfg.type}")


# ── Dispatcher ───────────────────────────────────────────────────────────────

_runtime_lock = asyncio.Lock()
_channels: dict[str, ChannelRuntime] = {}
_default_channel_ids: list[str] = []
_started = False


def _error_text(cfg: ChannelConfig, exc: Exception) -> str:
    """What is kept of a failed delivery to ``cfg``
    (``outbound_http.delivery_error_text``), without the channel's stored
    secrets."""
    return delivery_error_text(exc, (getattr(cfg, name) for name in _SECRET_FIELDS))


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# How long a claimed notice is held: longer than one send can take (the HTTP
# and SMTP timeouts), so a live sender never loses a row it is sending. A
# row a dead process held is sent by another once this runs out.
_CLAIM_LEASE_SECONDS = 300.0
# How often an idle sender looks at the outbox anyway: rows another process
# stored, a lease that ran out.
_IDLE_LOOK_SECONDS = 5.0
# This process, as the holder of the rows it claims.
_OWNER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

DROP_QUEUE_FULL = "the channel's queue was full"
DROP_CHANNEL_REMOVED = "the channel was removed"


def _db():
    # Imported here: the database facade imports the alert hooks' owners.
    from routes import database as db

    return db


def _severity_rank(severity: Any) -> int:
    """Outbox order: critical 2, warning 1, info 0."""
    return _SEVERITY_ORDER.get(_severity_label(severity), 1)


def _payload(row: dict) -> dict:
    try:
        alert = json.loads(row.get("payload") or "{}")
    except TypeError, ValueError:
        return {}
    return alert if isinstance(alert, dict) else {}


async def _channel_loop(rt: ChannelRuntime) -> None:
    """One asyncio task per channel. Claims the channel's due notices from
    the stored outbox, highest severity first, and sends up to
    ``concurrency`` of them at once (``_send_one``). Stopped (a restart, a
    channel edit), it ends its sends and frees the rows it held."""
    cfg = rt.config
    LOGGER.info(
        "notify channel %s: started (type=%s, floor=%s, concurrency=%d)",
        cfg.id,
        cfg.type,
        cfg.severity_floor,
        cfg.concurrency,
    )
    db = _db()
    try:
        while True:
            rt.wake.clear()
            free = cfg.concurrency - sum(1 for t in rt.sending if not t.done())
            if free > 0:
                try:
                    rows = await db.claim_notification_outbox(cfg.id, free, _OWNER, _CLAIM_LEASE_SECONDS)
                    for row in rows:
                        task = asyncio.create_task(_send_one(rt, row))
                        rt.sending.add(task)
                        task.add_done_callback(rt.sending.discard)
                    rt.queue_depth = await db.count_notification_outbox(cfg.id)
                except Exception as exc:  # noqa: BLE001 - the next pass tries again
                    LOGGER.warning("notify channel %s: outbox not read: %s", cfg.id, type(exc).__name__)
            await _wait_for_work(rt)
    except asyncio.CancelledError:
        LOGGER.info("notify channel %s: stopping", cfg.id)
        await _stop_sending(rt)
        raise


async def _wait_for_work(rt: ChannelRuntime) -> None:
    """Until a notice is stored or a retry comes due (``rt.wake``), a send
    ends (a free slot, maybe more rows) or ``_IDLE_LOOK_SECONDS`` pass."""
    waiter = asyncio.create_task(rt.wake.wait())
    try:
        await asyncio.wait({waiter, *rt.sending}, timeout=_IDLE_LOOK_SECONDS, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()


async def _stop_sending(rt: ChannelRuntime) -> None:
    """End the channel's sends, let a sent row's removal finish, then free
    every row this process still holds for the channel: the next sender
    (this process after an edit, another after a restart) sends each once."""
    sending = list(rt.sending)
    for task in sending:
        task.cancel()
    await asyncio.gather(*sending, return_exceptions=True)
    await asyncio.gather(*list(rt.finishing), return_exceptions=True)
    try:
        await _db().release_notification_outbox(_OWNER, rt.config.id)
    except Exception as exc:  # noqa: BLE001 - the lease frees them later
        LOGGER.warning("notify channel %s: claims not freed: %s", rt.config.id, type(exc).__name__)


async def _send_one(rt: ChannelRuntime, row: dict) -> None:
    """Send one claimed notice. Sent, or failed for the last time: the row
    is removed and the notice kept on the alert's timeline. Failed with
    retries left: the row is freed until its backoff has passed, so the
    channel's other notices go meanwhile."""
    cfg = rt.config
    row_id = int(row["id"])
    alert = _payload(row)
    attempt = int(row.get("attempts") or 0) + 1
    if not alert:
        await _finish(rt, row_id, None)
        return
    try:
        await deliver(cfg, alert)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        rt.delivery_failures += 1
        rt.last_error = _error_text(cfg, exc)
        rt.last_failure_at = _utc_now_iso()
        if attempt > cfg.max_retries:
            LOGGER.warning(
                "notify channel %s: giving up on alert id=%s after %d attempts: %s",
                cfg.id,
                alert.get("alert_id"),
                attempt,
                rt.last_error,
            )
            await _finish(rt, row_id, (alert, False, attempt, rt.last_error))
            return
        delay = min(cfg.backoff_cap, cfg.backoff_base * (2 ** (attempt - 1)))
        try:
            await _db().retry_notification_outbox(row_id, attempt, delay, rt.last_error)
        except Exception as db_exc:  # noqa: BLE001 - the lease frees the row later
            LOGGER.warning("notify channel %s: retry not stored: %s", cfg.id, type(db_exc).__name__)
        # A little after the row is due: the database clock decides.
        asyncio.get_running_loop().call_later(delay + 0.05, rt.wake.set)
        return
    rt.delivered += 1
    rt.last_delivery_at = _utc_now_iso()
    await _finish(rt, row_id, (alert, True, attempt, ""))


async def _finish(rt: ChannelRuntime, row_id: int, notice: tuple[dict, bool, int, str] | None) -> None:
    """Remove a sent or given-up row and keep the notice (``alert``, ``ok``,
    ``attempts``, ``error``) on its alert's timeline. Shielded: a stop that
    arrives now must not leave a sent row to be sent again."""

    async def _now() -> None:
        try:
            await _db().delete_notification_outbox(row_id)
        except Exception as exc:  # noqa: BLE001 - logged; the lease frees it
            LOGGER.warning("notify channel %s: sent notice not removed: %s", rt.config.id, type(exc).__name__)
        if notice is not None:
            alert, ok, attempts, error = notice
            await _record_delivery(_channel_ref(rt.config), alert, ok=ok, attempts=attempts, error=error)

    task = asyncio.ensure_future(_now())
    rt.finishing.add(task)
    task.add_done_callback(rt.finishing.discard)
    await asyncio.shield(task)


def _channel_ref(cfg: ChannelConfig) -> tuple[str, str, str]:
    return (cfg.id, cfg.name, cfg.type)


async def _record_delivery(
    channel: tuple[str, str, str], alert: dict, *, ok: bool, attempts: int, error: str = ""
) -> None:
    """Keep the notice on its alert's timeline (``monitoring_alert_notifications``):
    only a stored monitoring alert (a whole-number ``alert_id``) has one.
    ``channel`` is its id, name and type. A dropped notice has no
    ``attempts`` (0). Never raises: a failed write must not stop the channel."""
    alert_id = alert.get("alert_id")
    if not isinstance(alert_id, int) or isinstance(alert_id, bool):
        return
    channel_id, channel_name, channel_type = channel
    try:
        await _db().record_alert_notification(
            alert_id,
            channel_id=channel_id,
            channel_name=channel_name,
            channel_type=channel_type,
            event=str(alert.get("event"))
            if alert.get("event") in ("resolved", "escalated", "policy_step", "incident")
            else "raised",
            ok=ok,
            attempts=attempts,
            error=error,
        )
    except Exception as exc:  # noqa: BLE001 - best effort, like delivery
        LOGGER.warning("notify channel %s: notice not recorded: %s", channel_id, type(exc).__name__)


async def _record_drops(rows: list[dict], reason: str, known: dict[str, ChannelConfig] | None = None) -> None:
    """Count and keep on each alert's timeline the outbox rows dropped
    (``reason``): a full queue, a removed channel. Never raises."""
    for row in rows:
        cid = str(row.get("channel_id") or "")
        rt = _channels.get(cid)
        cfg = (known or {}).get(cid) or (rt.config if rt is not None else None)
        if rt is not None and reason == DROP_QUEUE_FULL:
            rt.dropped_queue_full += 1
        LOGGER.warning("notify channel %s: notice dropped: %s", cid, reason)
        ref = _channel_ref(cfg) if cfg is not None else (cid, cid, "")
        await _record_delivery(ref, _payload(row), ok=False, attempts=0, error=f"Dropped: {reason}")


def _passes_floor(rt: ChannelRuntime, severity: str) -> bool:
    sev = _severity_label(severity)
    return _SEVERITY_ORDER.get(sev, 1) >= _SEVERITY_ORDER.get(rt.config.severity_floor, 1)


async def on_alert_created(alert: dict) -> None:
    """Hook target registered with ``db.set_alert_created_hook``.

    Resolves the set of target channels for this alert, applies the per-channel
    severity floor, and stores one outbox row per channel (a full channel
    drops its lowest-severity oldest notice, kept on that alert's timeline).
    Never raises - alert inserts must not break.

    Channel resolution:
      - ``alert["channel_ids"]`` (the rule's assignment, if any) wins.
      - Otherwise the global default channel set is used (built-in thresholds,
        baseline deviations, route churn -- alerts with no rule).
    """
    try:
        targets = parse_channel_ids(alert.get("channel_ids"))
        async with _runtime_lock:
            if not targets:
                targets = list(_default_channel_ids)
            # Resolve to runtimes, de-duplicating ids.
            seen: set[str] = set()
            runtimes: list[ChannelRuntime] = []
            for cid in targets:
                if cid in seen:
                    continue
                seen.add(cid)
                rt = _channels.get(cid)
                if rt is not None:
                    runtimes.append(rt)
        severity = alert.get("severity", "warning")
        chosen: list[ChannelRuntime] = []
        for rt in runtimes:
            if not rt.config.enabled:
                continue
            if not _passes_floor(rt, severity):
                rt.dropped_below_severity += 1
                continue
            chosen.append(rt)
        if not chosen:
            return
        rank = _severity_rank(severity)
        dropped = await _db().add_notification_outbox(
            [(rt.config.id, rank, rt.config.queue_size) for rt in chosen], json.dumps(alert, default=str)
        )
        for rt in chosen:
            rt.wake.set()
        await _record_drops(dropped, DROP_QUEUE_FULL)
    except Exception as exc:  # pragma: no cover - defensive
        LOGGER.warning("notify: on_alert_created failed: %s", type(exc).__name__)


async def on_alert_resolved(alert: dict) -> None:
    """Hook target registered with ``db.set_alert_resolved_hook``: the
    recovery notice of an alert its source resolved (a host's, or one
    about a probe, path test, vendor feed entry, service or integration
    entity). Goes where the alert went (the owning rule's ``channel_ids``,
    else the default channels; ``on_alert_created``'s severity floor), marked
    ``event: resolved``: the formatters title it RESOLVED, PagerDuty
    resolves the incident of its dedup key. Never raises."""
    await on_alert_created({**alert, "event": "resolved"})


def _config_changed(old: ChannelConfig, new: ChannelConfig) -> bool:
    """Field-by-field compare to decide whether to recreate the channel task."""
    for fname in (
        "name",
        "enabled",
        "type",
        "severity_floor",
        "queue_size",
        "concurrency",
        "max_retries",
        "backoff_base",
        "backoff_cap",
        "smtp_host",
        "smtp_port",
        "smtp_use_tls",
        "smtp_use_ssl",
        "smtp_username",
        "smtp_password",
        "mail_from",
        "mail_to",
        "routing_key",
        "webhook_url",
        "webhook_auth_header",
        "webhook_auth_value",
        "verify_tls",
        "teams_webhook_url",
        "chat_channel",
        "relay_url",
        "relay_token",
    ):
        if getattr(old, fname) != getattr(new, fname):
            return True
    return False


async def apply_channels(configs: list[ChannelConfig], default_channel_ids: list[str] | None = None) -> None:
    """Reconcile the running channel set against a new desired config list.

    New channels get a sender task; removed/changed channels are stopped
    (changed ones are recreated). A changed channel keeps its stored
    notices; a removed channel's are dropped and kept on their alerts'
    timelines. The default-channel-id list is updated too.
    """
    global _default_channel_ids
    async with _runtime_lock:
        if default_channel_ids is not None:
            _default_channel_ids = [str(c).strip() for c in default_channel_ids if str(c).strip()]
        desired = {c.id: c for c in configs}
        to_remove = [
            cid for cid, rt in _channels.items() if cid not in desired or _config_changed(rt.config, desired[cid])
        ]
        removed: dict[str, ChannelConfig] = {}
        for cid in to_remove:
            rt = _channels.pop(cid)
            if cid not in desired:
                removed[cid] = rt.config
            if rt.task and not rt.task.done():
                rt.task.cancel()
                try:
                    await rt.task
                except (asyncio.CancelledError, Exception) as exc:
                    LOGGER.debug("notify channel %s: task cancel: %s", cid, exc)
        for cid, cfg in desired.items():
            if cid in _channels:
                continue
            rt = ChannelRuntime(config=cfg)
            rt.task = asyncio.create_task(_channel_loop(rt))
            _channels[cid] = rt
    try:
        dropped = await _db().drop_notification_outbox_channels(desired)
    except Exception as exc:  # noqa: BLE001 - the next apply tries again
        LOGGER.warning("notify: removed channels' notices not dropped: %s", type(exc).__name__)
        return
    await _record_drops(dropped, DROP_CHANNEL_REMOVED, removed)


async def start_dispatcher(configs: list[ChannelConfig], default_channel_ids: list[str] | None = None) -> None:
    """Lifespan entry point. Idempotent."""
    global _started
    await apply_channels(configs, default_channel_ids or [])
    _started = True


async def stop_dispatcher() -> None:
    """Cancel every channel task (each frees the rows it held). Used by
    lifespan shutdown and tests."""
    global _started
    async with _runtime_lock:
        runtimes = list(_channels.values())
        _channels.clear()
    for rt in runtimes:
        if rt.task and not rt.task.done():
            rt.task.cancel()
            try:
                await rt.task
            except (asyncio.CancelledError, Exception) as exc:
                LOGGER.debug("notify channel %s: task cancel: %s", rt.config.id, exc)
    _started = False


def get_stats() -> list[dict]:
    """Snapshot of per-channel runtime stats for the admin API.
    ``queue_depth`` is the stored notices waiting as of the channel's last
    look at the outbox; ``sending`` the sends in flight now."""
    out = []
    for rt in _channels.values():
        out.append(
            {
                "id": rt.config.id,
                "name": rt.config.name,
                "enabled": rt.config.enabled,
                "type": rt.config.type,
                "queue_depth": rt.queue_depth,
                "queue_size": rt.config.queue_size,
                "concurrency": rt.config.concurrency,
                "sending": sum(1 for t in rt.sending if not t.done()),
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


def _probe_alert() -> dict:
    return {
        "alert_id": 0,
        "host_id": 0,
        "hostname": "plexus-test",
        "severity": "warning",
        "metric": "notification.test",
        "alert_type": "test",
        "message": "Plexus notification channel test - if you received this, the channel is configured correctly.",
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": "plexus:notification:test",
        "timestamp": _utc_now_iso(),
    }


async def send_test_event(channel_id: str) -> dict:
    """Deliver a synthetic probe alert directly (no queue, no retry) so the
    operator gets an immediate pass/fail. Returns {ok, error}."""
    async with _runtime_lock:
        rt = _channels.get(channel_id)
    if rt is None:
        return {"ok": False, "error": f"channel {channel_id} not running"}
    try:
        await deliver(rt.config, _probe_alert())
        return {"ok": True, "error": ""}
    except Exception as exc:
        return {"ok": False, "error": _error_text(rt.config, exc)}
