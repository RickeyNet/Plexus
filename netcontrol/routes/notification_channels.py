"""
notification_channels.py -- Outbound alert notification channels.

Monitoring alerts are persisted to `monitoring_alerts` and surfaced in the SPA,
but a toast in a browser tab nobody is watching does not wake the on-call
engineer at 3 AM. This module owns the engine that turns each NEWLY created
monitoring alert into one or more outbound notifications: email (SMTP),
PagerDuty Events API v2, a generic JSON webhook, Microsoft Teams incoming
webhooks, Slack and Webex ChatOps bots, operator-managed Matrix and
Session relays, and (``netcontrol.alert_tickets``) ServiceNow incidents,
Jira issues and Opsgenie alerts that open, update and close with the alert.
Every notice is also handed to the SIEM forwarder's sinks that take alerts
(``siem_forwarder.enqueue_alert``).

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
import re
import smtplib
import socket
import ssl
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol import alert_tickets
from netcontrol.chat_relay import RELAY_PLATFORMS, valid_relay_id, valid_relay_secret
from netcontrol.routes import siem_forwarder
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

SUPPORTED_TYPES = (
    "email",
    "pagerduty",
    "webhook",
    "teams",
    "slack",
    "webex",
    *RELAY_PLATFORMS,
    *alert_tickets.TICKET_TYPES,
    *alert_tickets.PAGING_TYPES,
)
# The types whose channel can keep an inbound secret: a message signed with
# it acknowledges or resolves an alert (``netcontrol.routes.alert_inbound``).
INBOUND_TYPES = alert_tickets.INBOUND_PROVIDERS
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

DEFAULT_RATE_WINDOW = 300  # seconds
RATE_LIMIT_MAX = 10_000
RATE_WINDOW_MIN = 10
RATE_WINDOW_MAX = 86_400
# A digest carries at most this many held notices (the rest wait for the
# next one) and lists the first DIGEST_LINES of them.
DIGEST_MAX_NOTICES = 500
DIGEST_LINES = 50
TITLE_TEMPLATE_MAX = 300
BODY_TEMPLATE_MAX = 4000
# The routing rules a configuration keeps, and each rule's list sizes.
ROUTES_MAX = 200
ROUTE_LIST_MAX = 200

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

    # pagerduty: Events API v2 integration key; opsgenie: API key (secret)
    routing_key: str = ""
    opsgenie_region: str = "us"  # us | eu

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

    # servicenow / jira: the instance address, the user name (empty: the
    # token is a bearer token), the password or API token (secret), the
    # Jira project key or ServiceNow assignment group, the Jira issue type,
    # and the Jira resolve transition or ServiceNow close code.
    ticket_url: str = ""
    ticket_username: str = ""
    ticket_token: str = ""
    ticket_project: str = ""
    ticket_issue_type: str = ""
    ticket_resolve_as: str = ""
    # pagerduty / servicenow / jira: signs the messages that acknowledge or
    # resolve an alert (secret).
    inbound_secret: str = ""

    # Notice template (``render_template``): the title and the text of each
    # notice; empty keeps the built-in wording.
    title_template: str = ""
    body_template: str = ""
    # Storm control: at most ``rate_limit_count`` notices in any
    # ``rate_limit_window_seconds``; the rest go as one digest when the
    # window ends. 0: no limit.
    rate_limit_count: int = 0
    rate_limit_window_seconds: int = DEFAULT_RATE_WINDOW


@dataclass(frozen=True)
class RouteRule:
    """A routing rule: an alert that matches every condition it sets is also
    sent to its ``channel_ids``. An empty condition matches anything;
    ``group_ids`` and ``site_ids`` match only an alert of an inventory host
    in one of them. ``stop``: the rules after it are not looked at for an
    alert it matched."""

    id: str
    name: str
    enabled: bool
    channel_ids: tuple[str, ...]
    group_ids: tuple[int, ...] = ()
    site_ids: tuple[int, ...] = ()
    severities: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    stop: bool = False

    def needs_host(self) -> bool:
        return bool(self.group_ids or self.site_ids)

    def matches(self, alert: dict, host: dict | None) -> bool:
        if self.severities and _severity_label(alert.get("severity")) not in self.severities:
            return False
        if self.sources and str(alert.get("alert_type") or "") not in self.sources:
            return False
        if self.group_ids and (host is None or _int_or_none(host.get("group_id")) not in self.group_ids):
            return False
        return not self.site_ids or (host is not None and _int_or_none(host.get("site_id")) in self.site_ids)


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
    # Storm control (``_claim_pass``): when this process started each send
    # in the rate window (monotonic), whether notices are being held for a
    # digest, the wake at the window's end, and the counts.
    sent_at: deque = field(default_factory=deque)
    storm: bool = False
    window_timer: asyncio.TimerHandle | None = None
    digests_sent: int = 0
    folded: int = 0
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
        opsgenie_region=str(raw.get("opsgenie_region") or "us").strip().lower(),
        ticket_url=str(raw.get("ticket_url") or "").strip(),
        ticket_username=str(raw.get("ticket_username") or "").strip()[:200],
        ticket_token=str(raw.get("ticket_token") or "").strip(),
        ticket_project=str(raw.get("ticket_project") or "").strip()[:200],
        ticket_issue_type=str(raw.get("ticket_issue_type") or "").strip()[:100],
        ticket_resolve_as=str(raw.get("ticket_resolve_as") or "").strip()[:100],
        inbound_secret=str(raw.get("inbound_secret") or "").strip() if ctype in INBOUND_TYPES else "",
        title_template=str(raw.get("title_template") or "").strip()[:TITLE_TEMPLATE_MAX],
        body_template=str(raw.get("body_template") or "").strip()[:BODY_TEMPLATE_MAX],
        rate_limit_count=_coerce_int(raw.get("rate_limit_count"), 0, 0, RATE_LIMIT_MAX),
        rate_limit_window_seconds=_coerce_int(
            raw.get("rate_limit_window_seconds"), DEFAULT_RATE_WINDOW, RATE_WINDOW_MIN, RATE_WINDOW_MAX
        ),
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
    elif ctype in alert_tickets.TICKET_TYPES:
        if not cfg.ticket_url.lower().startswith(("http://", "https://")) or not cfg.ticket_token:
            return None
        if ctype == "jira" and not cfg.ticket_project:
            return None
    elif ctype == "opsgenie":
        if not cfg.routing_key or cfg.opsgenie_region not in alert_tickets.OPSGENIE_REGIONS:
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
        "opsgenie_region": cfg.opsgenie_region,
        "ticket_url": cfg.ticket_url,
        "ticket_username": cfg.ticket_username,
        "ticket_token": secret(cfg.ticket_token),
        "ticket_project": cfg.ticket_project,
        "ticket_issue_type": cfg.ticket_issue_type,
        "ticket_resolve_as": cfg.ticket_resolve_as,
        "inbound_secret": secret(cfg.inbound_secret),
        "title_template": cfg.title_template,
        "body_template": cfg.body_template,
        "rate_limit_count": cfg.rate_limit_count,
        "rate_limit_window_seconds": cfg.rate_limit_window_seconds,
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
    session is encrypted, the webhook or ticketing address and the
    certificate check, the Opsgenie region and the channel type (a PagerDuty
    key is not sent to Opsgenie)."""
    return {
        "type": cfg.type,
        "ticket_url": url_origin(cfg.ticket_url),
        "opsgenie_region": cfg.opsgenie_region,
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
    # The inbound secret is never sent anywhere: it only checks messages.
    moved = [f for f in reused if f not in ("relay_token", "inbound_secret")]
    refuse_secret_reuse(old, new, tuple(old), stored=moved, resent=[])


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


def _int_or_none(value: Any) -> int | None:
    try:
        return None if value is None or isinstance(value, bool) else int(value)
    except TypeError, ValueError:
        return None


# ── Notice templates ─────────────────────────────────────────────────────────

# The variables a channel's title and text templates may name, as
# ``{hostname}``: each is the alert's field of that name, except ``state``
# (Raised, Resolved, Escalated, Unacknowledged, Incident) and ``summary``
# (the built-in title).
TEMPLATE_VARIABLES = (
    "alert_id",
    "alert_type",
    "dedup_key",
    "event",
    "host_id",
    "hostname",
    "message",
    "metric",
    "previous_severity",
    "severity",
    "state",
    "subject_name",
    "summary",
    "threshold",
    "timestamp",
    "value",
)
_TEMPLATE_VAR = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
# A value put into a template is cut to this many characters.
_TEMPLATE_VALUE_MAX = 2000


def template_problem(text: str) -> str:
    """Why a template cannot be saved (it names a variable that is not one
    of ``TEMPLATE_VARIABLES``), or ''."""
    unknown = sorted({m.group(1) for m in _TEMPLATE_VAR.finditer(text or "")} - set(TEMPLATE_VARIABLES))
    if unknown:
        return f"Unknown template variable: {', '.join('{' + u + '}' for u in unknown)}. Known: {', '.join(TEMPLATE_VARIABLES)}."
    return ""


def _notice_state(alert: dict) -> str:
    if is_recovery(alert):
        return "Resolved"
    if is_escalation(alert):
        return "Escalated"
    if is_policy_step(alert):
        return "Unacknowledged"
    if is_incident(alert):
        return "Incident"
    if is_job_schedule(alert):
        return str(alert.get("result_text") or "Run ended")
    if is_workflow_approval(alert):
        return "Waits for approval"
    if is_workflow_run(alert):
        return str(alert.get("result_text") or "Run ended")
    return "Raised"


def render_template(text: str, alert: dict) -> str:
    """``text`` with each ``{variable}`` of ``TEMPLATE_VARIABLES`` replaced
    by the alert's value ('' when it has none); any other brace text is
    left as it is. Plain substitution: no attribute or index lookups."""
    values = {
        **{name: alert.get(name) for name in TEMPLATE_VARIABLES},
        "hostname": alert.get("hostname") or alert.get("subject_name") or "",
        "severity": _severity_label(alert.get("severity")),
        "state": _notice_state(alert),
        "summary": alert_summary({k: v for k, v in alert.items() if k != "notice_title"}),
    }

    def one(match: re.Match) -> str:
        name = match.group(1)
        if name not in values:
            return match.group(0)
        value = values[name]
        return "" if value is None else str(value)[:_TEMPLATE_VALUE_MAX]

    return _TEMPLATE_VAR.sub(one, text or "")


def templated_notice(cfg: ChannelConfig, alert: dict) -> dict:
    """The notice ``alert`` as ``cfg`` sends it: with its title
    (``notice_title``, one line) and text (``message``) from the channel's
    templates when it has them. A digest, a down summary, a job
    schedule's notice and a workflow's keep their own wording (the
    templates are written for alerts)."""
    if (
        is_digest(alert)
        or is_down_summary(alert)
        or is_job_schedule(alert)
        or is_workflow_approval(alert)
        or is_workflow_run(alert)
        or not (cfg.title_template or cfg.body_template)
    ):
        return alert
    out = dict(alert)
    if cfg.title_template:
        title = " ".join(render_template(cfg.title_template, alert).split())
        if title:
            out["notice_title"] = title[:1024]
    if cfg.body_template:
        out["message"] = render_template(cfg.body_template, alert)[: BODY_TEMPLATE_MAX * 2]
    return out


# ── Routing rules ────────────────────────────────────────────────────────────

_SOURCE_NAME = re.compile(r"^[a-z0-9_]{1,40}$")


def _id_list(raw: Any) -> tuple[int, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[int] = []
    for item in raw[:ROUTE_LIST_MAX]:
        value = _int_or_none(item)
        if value is not None and value > 0 and value not in out:
            out.append(value)
    return tuple(out)


def route_problem(raw: Any, channel_ids: set[str]) -> str:
    """Why a routing rule from the API cannot be saved, or ''."""
    if not isinstance(raw, dict):
        return "A routing rule must be an object."
    channels = parse_channel_ids(raw.get("channel_ids"))
    if not channels:
        return "A routing rule needs at least one channel."
    missing = [c for c in channels if c not in channel_ids]
    if missing:
        return f"Unknown channel: {', '.join(missing)}."
    bad = [s for s in raw.get("severities") or [] if str(s).strip().lower() not in SUPPORTED_SEVERITIES]
    if bad:
        return f"severities must be of: {', '.join(SUPPORTED_SEVERITIES)}."
    bad = [s for s in raw.get("sources") or [] if not _SOURCE_NAME.match(str(s).strip().lower())]
    if bad:
        return "A source is an alert type: lower-case letters, digits and _ (up to 40)."
    for name in ("group_ids", "site_ids", "severities", "sources"):
        value = raw.get(name)
        if value is not None and not isinstance(value, list):
            return f"{name} must be a list."
        if isinstance(value, list) and len(value) > ROUTE_LIST_MAX:
            return f"{name} has more than {ROUTE_LIST_MAX} entries."
    if len(str(raw.get("name") or "")) > 200:
        return "The name is longer than 200 characters."
    return ""


def sanitize_route(raw: Any, channel_ids: set[str] | None = None) -> RouteRule | None:
    """A ``RouteRule`` from a stored or API dict; None when it has no id or
    no channel (of ``channel_ids``, when given)."""
    if not isinstance(raw, dict):
        return None
    route_id = str(raw.get("id") or "").strip()[:64]
    channels = tuple(
        dict.fromkeys(c for c in parse_channel_ids(raw.get("channel_ids")) if channel_ids is None or c in channel_ids)
    )
    if not route_id or not channels:
        return None
    severities = tuple(
        dict.fromkeys(
            s for s in (str(x).strip().lower() for x in raw.get("severities") or []) if s in SUPPORTED_SEVERITIES
        )
    )
    sources = tuple(
        dict.fromkeys(
            s
            for s in (str(x).strip().lower() for x in (raw.get("sources") or [])[:ROUTE_LIST_MAX])
            if _SOURCE_NAME.match(s)
        )
    )
    return RouteRule(
        id=route_id,
        name=str(raw.get("name") or "").strip()[:200] or route_id,
        enabled=_coerce_bool(raw.get("enabled"), True),
        channel_ids=channels,
        group_ids=_id_list(raw.get("group_ids")),
        site_ids=_id_list(raw.get("site_ids")),
        severities=severities if isinstance(raw.get("severities"), list) else (),
        sources=sources if isinstance(raw.get("sources"), list) else (),
        stop=_coerce_bool(raw.get("stop"), False),
    )


def sanitize_routes(raw: Any, channel_ids: set[str] | None = None) -> list[RouteRule]:
    """The stored list of routing rules, in order; invalid and repeated ids
    skipped, at most ``ROUTES_MAX``."""
    if not isinstance(raw, list):
        return []
    out: list[RouteRule] = []
    seen: set[str] = set()
    for entry in raw:
        route = sanitize_route(entry, channel_ids)
        if route is None or route.id in seen:
            continue
        seen.add(route.id)
        out.append(route)
        if len(out) >= ROUTES_MAX:
            break
    return out


def route_to_dict(route: RouteRule) -> dict:
    return {
        "id": route.id,
        "name": route.name,
        "enabled": route.enabled,
        "channel_ids": list(route.channel_ids),
        "group_ids": list(route.group_ids),
        "site_ids": list(route.site_ids),
        "severities": list(route.severities),
        "sources": list(route.sources),
        "stop": route.stop,
    }


def routed_channel_ids(routes: list[RouteRule], alert: dict, host: dict | None) -> list[str]:
    """The channels of the enabled ``routes`` that ``alert`` (of ``host``,
    None for an alert of no inventory host) matches, in order, up to the
    first matching rule with ``stop``."""
    out: list[str] = []
    for route in routes:
        if not route.enabled or not route.matches(alert, host):
            continue
        out.extend(c for c in route.channel_ids if c not in out)
        if route.stop:
            break
    return out


# ── Formatters ───────────────────────────────────────────────────────────────


def _severity_label(severity: Any) -> str:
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


def is_digest(alert: dict) -> bool:
    """Whether the event is a channel's digest (``_send_digest``): the
    notices its rate limit held, in one; it carries ``digest_count`` and
    ``digest_items`` (the first ``DIGEST_LINES``: ``alert_id``, ``hostname``,
    ``severity``, ``metric``, ``state``, ``message``)."""
    return alert.get("event") == "digest"


def is_down_summary(alert: dict) -> bool:
    """Whether the event is the summary sent in place of many down alerts of
    one source (``queue_down_summary``): it carries ``summary_count``,
    ``summary_by_type``, ``summary_by_site`` and ``summary_url``."""
    return alert.get("event") == "down_summary"


def is_job_schedule(alert: dict) -> bool:
    """Whether the notice says how a job schedule's run ended
    (``netcontrol.job_schedule_notices``), not an alert: it carries
    ``schedule_id``, ``schedule_name``, ``saved_job_name``, ``run_id``,
    ``job_id`` (``None``: no job was made), ``result`` (``failed``,
    ``partial``, ``not_started``, ``cancelled``, ``success``) with
    ``result_text``, ``reason``, ``scheduled_for``, ``failed_devices``
    (names) with ``failed_device_count``, and ``job_path`` / ``job_url``."""
    return alert.get("event") == "job_schedule"


def is_workflow_approval(alert: dict) -> bool:
    """Whether the notice says that an approval step of a workflow run
    waits for a person (``netcontrol.workflow_notices``), not an alert: it
    carries ``workflow_id``, ``workflow_name``, ``run_id``, ``step_key``,
    ``step_name``, ``note``, ``started_by``, ``deadline_utc`` and
    ``approvals_path`` / ``approvals_url``."""
    return alert.get("event") == "workflow_approval"


def is_workflow_run(alert: dict) -> bool:
    """Whether the notice says how a workflow run ended
    (``netcontrol.workflow_notices.build_run_notice``), not an alert: it
    carries ``workflow_id``, ``workflow_name``, ``run_id``, ``result``
    (``failed`` or ``cancelled``) with ``result_text``, ``reason``,
    ``started_by``, ``started_via``, ``failed_step_count`` and
    ``run_path`` / ``run_url``."""
    return alert.get("event") == "workflow_run"


_WORKFLOW_RUN_FIELDS = (
    "workflow_id",
    "workflow_name",
    "run_id",
    "result",
    "reason",
    "started_by",
    "started_via",
    "failed_step_count",
    "run_url",
)

_WORKFLOW_APPROVAL_FIELDS = (
    "workflow_id",
    "workflow_name",
    "run_id",
    "step_key",
    "step_name",
    "note",
    "started_by",
    "deadline_utc",
    "approvals_url",
)


def _notice_fields(alert: dict) -> dict:
    """The fields of its own that a job schedule's or a workflow's notice
    carries beside an alert's keys."""
    if is_job_schedule(alert):
        return {k: alert.get(k) for k in _JOB_SCHEDULE_FIELDS}
    if is_workflow_approval(alert):
        return {k: alert.get(k) for k in _WORKFLOW_APPROVAL_FIELDS}
    if is_workflow_run(alert):
        return {k: alert.get(k) for k in _WORKFLOW_RUN_FIELDS}
    return {}


_JOB_SCHEDULE_FIELDS = (
    "schedule_id",
    "schedule_name",
    "saved_job_name",
    "workflow_name",
    "workflow_run_id",
    "run_id",
    "job_id",
    "result",
    "reason",
    "scheduled_for",
    "failed_devices",
    "failed_device_count",
    "job_url",
)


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
    """One-line human summary used as the notification title (the
    channel's title template's, ``notice_title``, when it has one)."""
    if alert.get("notice_title"):
        return str(alert["notice_title"])
    if is_digest(alert):
        count = int(alert.get("digest_count") or 0)
        sev = _severity_label(alert.get("severity", "warning")).upper()
        return f"[Plexus][{sev} DIGEST] {count} notice{'s' if count != 1 else ''} held by the rate limit"
    if is_down_summary(alert):
        sev = _severity_label(alert.get("severity", "warning")).upper()
        return f"[Plexus][{sev}] {alert.get('hostname')}: {alert.get('summary_count')} newly down"
    if is_job_schedule(alert):
        sev = _severity_label(alert.get("severity", "warning")).upper()
        return f"[Plexus][{sev}] Schedule {alert.get('schedule_name')}: {alert.get('result_text')}"
    if is_workflow_approval(alert):
        sev = _severity_label(alert.get("severity", "warning")).upper()
        return f"[Plexus][{sev}] Workflow {alert.get('workflow_name')}: {alert.get('step_name')} waits for approval"
    if is_workflow_run(alert):
        sev = _severity_label(alert.get("severity", "warning")).upper()
        return f"[Plexus][{sev}] Workflow {alert.get('workflow_name')}: run {alert.get('run_id')} {str(alert.get('result_text') or '').lower()}"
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


_CAUSE_LABELS = {
    "regional_isp_outage": "Regional ISP outage",
    "isp_link_down": "ISP link down",
    "circuit_degradation": "Circuit degradation",
    "vpn": "VPN or hub problem",
    "power": "Power problem",
    "unknown": "Unknown",
}


def outage_cause_of(alert: dict) -> dict | None:
    """The outage cause a notice carries, ready to show: ``cause``,
    ``confidence``, ``evidence`` and ``text`` (cause and confidence in words).
    ``None`` for a recovery, a digest, and a notice without a usable one."""
    if is_recovery(alert) or is_digest(alert) or is_down_summary(alert):
        return None
    stored = alert.get("outage_cause")
    try:
        found: Any = json.loads(stored) if isinstance(stored, str) else stored
        cause, confidence = str(found["cause"]), str(found["confidence"])
        evidence = [str(line) for line in found["evidence"]]
    except KeyError, TypeError, ValueError:
        return None
    text = f"{_CAUSE_LABELS.get(cause, cause)} ({confidence} confidence)"
    return {"cause": cause, "confidence": confidence, "evidence": evidence, "text": text}


def _cause_lines(alert: dict) -> list[str]:
    found = outage_cause_of(alert)
    if not found:
        return []
    return ["", f"Likely cause: {found['text']}", *(f"- {line}" for line in found["evidence"])]


_SUMMARY_FIELDS = ("summary_count", "summary_by_type", "summary_by_site", "summary_url")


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
    if found := outage_cause_of(alert):
        custom["outage_cause"] = found
    if is_digest(alert):
        custom["digest_count"] = alert.get("digest_count")
        custom["digest_items"] = alert.get("digest_items") or []
    custom.update(_notice_fields(alert))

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
    if is_down_summary(alert):
        custom.update({k: alert.get(k) for k in _SUMMARY_FIELDS})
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
            else "monitoring.digest"
            if is_digest(alert)
            else "monitoring.down_summary"
            if is_down_summary(alert)
            else "jobs.schedule.run"
            if is_job_schedule(alert)
            else "jobs.workflow.approval"
            if is_workflow_approval(alert)
            else "jobs.workflow.run"
            if is_workflow_run(alert)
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
        **({"outage_cause": found} if (found := outage_cause_of(alert)) else {}),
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
        **(
            {"digest_count": alert.get("digest_count"), "digest_items": alert.get("digest_items") or []}
            if is_digest(alert)
            else {}
        ),
        **({k: alert.get(k) for k in _SUMMARY_FIELDS} if is_down_summary(alert) else {}),
        **_notice_fields(alert),
    }


def alert_facts(alert: dict) -> list[tuple[str, str]]:
    """The label / value facts of an alert card (Teams, Slack, Webex)."""
    sev = _severity_label(alert.get("severity", "warning"))
    if is_digest(alert):
        return [
            ("Severity", f"{sev.upper()} (highest held)"),
            ("Notices", str(alert.get("digest_count") or 0)),
            ("Time", str(alert.get("timestamp") or "")),
        ]
    if is_down_summary(alert):
        return [
            ("Source", str(alert.get("hostname") or "")),
            ("Severity", sev.upper()),
            ("Newly down", str(alert.get("summary_count") or 0)),
            ("Time", str(alert.get("timestamp") or "")),
        ]
    if is_job_schedule(alert):
        facts = [
            ("Schedule", str(alert.get("schedule_name") or "")),
            ("Result", str(alert.get("result_text") or "")),
            ("Workflow", str(alert.get("workflow_name") or ""))
            if alert.get("workflow_name")
            else ("Saved job", str(alert.get("saved_job_name") or "")),
            ("Scheduled for", str(alert.get("scheduled_for") or "")),
        ]
        if alert.get("workflow_run_id") is not None:
            facts.append(("Workflow run", str(alert.get("workflow_run_id"))))
        if alert.get("failed_device_count"):
            facts.append(("Failed devices", str(alert.get("failed_device_count"))))
        if alert.get("job_id") is not None:
            facts.append(("Job", str(alert.get("job_id"))))
        return facts
    if is_workflow_approval(alert):
        return [
            ("Workflow", str(alert.get("workflow_name") or "")),
            ("Step", str(alert.get("step_name") or "")),
            ("Started by", str(alert.get("started_by") or "")),
            ("Answer by", str(alert.get("deadline_utc") or "")),
        ]
    if is_workflow_run(alert):
        return [
            ("Workflow", str(alert.get("workflow_name") or "")),
            ("Result", str(alert.get("result_text") or "")),
            ("Run", str(alert.get("run_id") or "")),
            ("Started by", str(alert.get("started_by") or "")),
        ]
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
    if found := outage_cause_of(alert):
        facts.append(("Likely cause", found["text"]))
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
                "activityTitle": "Plexus job schedule"
                if is_job_schedule(alert)
                else "Plexus workflow"
                if is_workflow_approval(alert) or is_workflow_run(alert)
                else "Plexus Network Monitoring Alert",
                "facts": facts,
                # Markdown: a blank line keeps each line of the evidence apart.
                "text": "\n\n".join([str(alert.get("message", "")), *(line for line in _cause_lines(alert) if line)]),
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


def build_email(
    alert: dict, cfg: ChannelConfig, attachments: list[tuple[str, str, bytes]] | None = None
) -> EmailMessage:
    """Build the MIME message for an email channel (``attachments``: file
    name, media type and bytes of each file sent with it)."""
    msg = EmailMessage()
    msg["Subject"] = alert_summary(alert)
    msg["From"] = cfg.mail_from
    msg["To"] = ", ".join(_parse_recipients(cfg.mail_to))
    msg["Date"] = formatdate(localtime=True)
    msg.set_content("\n".join([*notice_lines(alert), "", "-- Plexus Network Management Platform"]))
    for name, media_type, data in attachments or []:
        maintype, _, subtype = (media_type or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=name)
    return msg


def notice_lines(alert: dict) -> list[str]:
    """The text of a notice, line by line: the email body (without its
    signature), a ticket's description."""
    if (
        is_digest(alert)
        or is_down_summary(alert)
        or is_job_schedule(alert)
        or is_workflow_approval(alert)
        or is_workflow_run(alert)
    ):
        return [str(alert.get("message", ""))]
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
    lines.append(str(alert.get("message", "")))
    return lines + _cause_lines(alert)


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


async def _deliver_email(
    cfg: ChannelConfig, alert: dict, attachments: list[tuple[str, str, bytes]] | None = None
) -> None:
    msg = build_email(alert, cfg, attachments)
    await check_smtp_host(cfg)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _send_email_blocking, cfg, msg)


async def deliver(cfg: ChannelConfig, alert: dict, attachments: list[tuple[str, str, bytes]] | None = None) -> None:
    """Format and send one alert through one channel (with the channel's
    notice templates, ``templated_notice``). Raises on failure. Only an email
    channel sends ``attachments`` (file name, media type, bytes)."""
    alert = templated_notice(cfg, alert)
    if cfg.type in CHAT_TYPES:
        # Imported here: the ChatOps package imports the MCP tools.
        from netcontrol.chatops.notify import deliver_chat_alert

        await deliver_chat_alert(cfg.type, cfg.chat_channel, alert)
    elif cfg.type == "email":
        await _deliver_email(cfg, alert, attachments)
    elif cfg.type == "pagerduty":
        await _deliver_pagerduty(cfg, alert)
    elif cfg.type == "webhook":
        await _deliver_webhook(cfg, alert)
    elif cfg.type == "teams":
        await _deliver_teams(cfg, alert)
    elif cfg.type in RELAY_PLATFORMS:
        await _deliver_relay(cfg, alert)
    elif cfg.type in alert_tickets.TICKET_TYPES:
        await alert_tickets.deliver_ticket(cfg, alert)
    elif cfg.type == "opsgenie":
        await alert_tickets.deliver_opsgenie(cfg, alert)
    else:
        raise ValueError(f"unsupported channel type: {cfg.type}")


# ── Dispatcher ───────────────────────────────────────────────────────────────

_runtime_lock = asyncio.Lock()
_channels: dict[str, ChannelRuntime] = {}
_default_channel_ids: list[str] = []
_routes: list[RouteRule] = []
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


# From this many new down alerts of one source in one collection, a channel
# gets one summary (``queue_down_summary``). 0: always one notice each.
DEFAULT_DOWN_SUMMARY_LIMIT = 10
MAX_DOWN_SUMMARY_LIMIT = 10_000
DOWN_SUMMARY_SITES = 20  # sites a summary names; the rest are counted
_down_summary_limit = DEFAULT_DOWN_SUMMARY_LIMIT


def down_summary_limit_of(value: Any) -> int:
    """A stored down summary limit as a number (the default when unset or
    unreadable)."""
    return _coerce_int(value, DEFAULT_DOWN_SUMMARY_LIMIT, 0, MAX_DOWN_SUMMARY_LIMIT)


def down_summary_limit() -> int:
    return _down_summary_limit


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
            try:
                await _claim_pass(rt)
            except Exception as exc:  # noqa: BLE001 - the next pass tries again
                LOGGER.warning("notify channel %s: outbox not read: %s", cfg.id, type(exc).__name__)
            await _wait_for_work(rt)
    except asyncio.CancelledError:
        LOGGER.info("notify channel %s: stopping", cfg.id)
        await _stop_sending(rt)
        raise


def _start_send(rt: ChannelRuntime, coro: Any) -> None:
    task = asyncio.create_task(coro)
    rt.sending.add(task)

    def _ended(done: asyncio.Task) -> None:
        # The wake, not the task, tells the sender: a send can end before
        # the sender starts to wait.
        rt.sending.discard(done)
        rt.wake.set()

    task.add_done_callback(_ended)


def _rate_room(rt: ChannelRuntime, now: float) -> int | None:
    """How many more notices the channel's rate limit lets this process
    start now (None: no limit), after forgetting the sends older than the
    window."""
    cfg = rt.config
    if cfg.rate_limit_count <= 0:
        return None
    while rt.sent_at and rt.sent_at[0] <= now - cfg.rate_limit_window_seconds:
        rt.sent_at.popleft()
    return cfg.rate_limit_count - len(rt.sent_at)


def _wake_at_window_end(rt: ChannelRuntime, now: float) -> None:
    """Wake the sender when the oldest send in the window leaves it."""
    if not rt.sent_at:
        return
    delay = max(0.0, rt.sent_at[0] + rt.config.rate_limit_window_seconds - now) + 0.05
    if rt.window_timer is not None:
        rt.window_timer.cancel()
    rt.window_timer = asyncio.get_running_loop().call_later(delay, rt.wake.set)


async def _claim_pass(rt: ChannelRuntime) -> None:
    """Claim and start sending the channel's due notices, as many as its
    free sends allow. With a rate limit: once it has started
    ``rate_limit_count`` notices in the window, the rest wait (a storm);
    when the window lets one more go, the waiting ones go as one digest
    (``_send_digest``) and the limit counts it as one notice."""
    cfg = rt.config
    db = _db()
    active = sum(1 for t in rt.sending if not t.done())
    free = cfg.concurrency - active
    now = time.monotonic()
    room = _rate_room(rt, now)
    if room is not None and room <= 0:
        rt.queue_depth = await db.count_notification_outbox(cfg.id)
        if rt.queue_depth > active:
            rt.storm = True
        _wake_at_window_end(rt, now)
        return
    if room is not None and rt.storm and free > 0:
        rows = await db.claim_notification_outbox(cfg.id, DIGEST_MAX_NOTICES, _OWNER, _CLAIM_LEASE_SECONDS)
        rt.queue_depth = await db.count_notification_outbox(cfg.id)
        if len(rows) > 1:
            rt.sent_at.append(now)
            _start_send(rt, _send_digest(rt, rows))
        elif rows:
            rt.sent_at.append(now)
            _start_send(rt, _send_one(rt, rows[0]))
        # Held notices still waiting (a retry's backoff) keep the storm on.
        rt.storm = bool(rows) and rt.queue_depth > len(rows)
        return
    elif room is not None:
        free = min(free, room)
    if free > 0:
        rows = await db.claim_notification_outbox(cfg.id, free, _OWNER, _CLAIM_LEASE_SECONDS)
        for row in rows:
            if room is not None:
                rt.sent_at.append(now)
            _start_send(rt, _send_one(rt, row))
    rt.queue_depth = await db.count_notification_outbox(cfg.id)


def build_digest(cfg: ChannelConfig, alerts: list[dict]) -> dict:
    """The digest notice of the held ``alerts`` (``is_digest``): the
    highest severity among them, how many, and one line for each of the
    first ``DIGEST_LINES``."""
    severity = max((_severity_label(a.get("severity")) for a in alerts), key=lambda s: _SEVERITY_ORDER[s])
    items = []
    lines = []
    for alert in alerts[:DIGEST_LINES]:
        host = alert.get("hostname") or alert.get("subject_name") or f"host {alert.get('host_id', '?')}"
        state = _notice_state(alert)
        sev = _severity_label(alert.get("severity"))
        message = str(alert.get("message") or "")[:300]
        items.append(
            {
                "alert_id": alert.get("alert_id"),
                "hostname": host,
                "severity": sev,
                "metric": alert.get("metric", ""),
                "state": state,
                "message": message,
            }
        )
        lines.append(f"- {sev.upper()} {state}: {host}: {alert.get('metric', '')}: {message}")
    more = len(alerts) - len(items)
    if more > 0:
        lines.append(f"... and {more} more")
    window = cfg.rate_limit_window_seconds
    head = (
        f"{len(alerts)} notices arrived while this channel was at its limit of "
        f"{cfg.rate_limit_count} in {window} seconds:"
    )
    return {
        "event": "digest",
        "alert_id": None,
        "host_id": None,
        "hostname": "",
        "severity": severity,
        "metric": "digest",
        "alert_type": "digest",
        "message": "\n".join([head, *lines]),
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": f"plexus:digest:{cfg.id}",
        "digest_count": len(alerts),
        "digest_items": items,
        "timestamp": _utc_now_iso(),
    }


async def _send_digest(rt: ChannelRuntime, rows: list[dict]) -> None:
    """Send the claimed ``rows`` as one digest. Sent: each row is removed
    and kept on its alert's timeline as sent in the digest. Failed: every
    row waits for a retry after the backoff (the next pass sends a digest
    again), or, past ``max_retries``, is given up on."""
    cfg = rt.config
    alerts = [_payload(r) for r in rows]
    digest = build_digest(cfg, [a for a in alerts if a])
    attempt = max(int(r.get("attempts") or 0) for r in rows) + 1
    try:
        await deliver(cfg, digest)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        rt.delivery_failures += 1
        rt.last_error = _error_text(cfg, exc)
        rt.last_failure_at = _utc_now_iso()
        if attempt > cfg.max_retries:
            LOGGER.warning("notify channel %s: giving up on a digest of %d: %s", cfg.id, len(rows), rt.last_error)
            for row, alert in zip(rows, alerts, strict=True):
                await _finish(rt, int(row["id"]), (alert, False, attempt, f"Digest: {rt.last_error}"))
            return
        delay = min(cfg.backoff_cap, cfg.backoff_base * (2 ** (attempt - 1)))
        for row in rows:
            try:
                await _db().retry_notification_outbox(int(row["id"]), attempt, delay, rt.last_error)
            except Exception as db_exc:  # noqa: BLE001 - the lease frees the row later
                LOGGER.warning("notify channel %s: retry not stored: %s", cfg.id, type(db_exc).__name__)
        rt.storm = True
        asyncio.get_running_loop().call_later(delay + 0.05, rt.wake.set)
        return
    rt.delivered += 1
    rt.digests_sent += 1
    rt.folded += len(rows)
    rt.last_delivery_at = _utc_now_iso()
    note = f"In a digest of {len(rows)} notices"
    for row, alert in zip(rows, alerts, strict=True):
        await _finish(rt, int(row["id"]), (alert, True, attempt, note) if alert else None)


async def _wait_for_work(rt: ChannelRuntime) -> None:
    """Until a notice is stored, a retry comes due or a send ends (a free
    slot, maybe more rows), all of which set ``rt.wake``, or
    ``_IDLE_LOOK_SECONDS`` pass."""
    try:
        async with asyncio.timeout(_IDLE_LOOK_SECONDS):
            await rt.wake.wait()
    except TimeoutError:
        pass


async def _stop_sending(rt: ChannelRuntime) -> None:
    """End the channel's sends, let a sent row's removal finish, then free
    every row this process still holds for the channel: the next sender
    (this process after an edit, another after a restart) sends each once."""
    if rt.window_timer is not None:
        rt.window_timer.cancel()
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
    ``attempts`` (0). Never raises: a failed write must not stop the channel.

    A notice that stands for stored alerts it has no ids for (``record_keys``,
    ``queue_down_summary``) is kept on the newest alert of each key."""
    if alert.get("record_keys"):
        note = f"In a summary of {alert['summary_count']} alerts" if is_down_summary(alert) else ""
        try:
            rows = await _db().get_monitoring_alerts(dedup_keys=alert["record_keys"], limit=None)
        except Exception as exc:  # noqa: BLE001 - best effort, like delivery
            LOGGER.warning("notify channel %s: notice not recorded: %s", channel[0], type(exc).__name__)
            return
        newest: dict[str, int] = {}
        for row in rows:
            key = str(row.get("dedup_key"))
            newest[key] = max(int(row["id"]), newest.get(key, 0))
        for stored_id in newest.values():
            one = {"alert_id": stored_id}
            await _record_delivery(channel, one, ok=ok, attempts=attempts, error=error or note)
        return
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

    Channel resolution (``target_channel_ids``):
      - ``alert["channel_ids"]`` (the alert rule's assignment, an escalation
        policy step's channels), else a syslog or trap alert's rule's
        channels (``syslog_rules.rule_channel_ids``);
      - plus the channels of every routing rule the alert matches (not for
        a policy step, which names its own);
      - when neither names one, the global default channel set (built-in
        thresholds, baseline deviations, route churn -- alerts with no rule).

    Each notice also goes to the SIEM sinks that take alerts
    (``siem_forwarder.enqueue_alert``), whatever its channels.
    """
    await siem_forwarder.enqueue_alert(alert)
    try:
        targets = await target_channel_ids(alert)
        async with _runtime_lock:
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


async def queue_chosen(channel_ids: Any, notice: dict, store: Any) -> int | None:
    """Queue ``notice`` for the channels a person chose for it by id (a job
    schedule's, ``netcontrol.job_schedule_notices``), not by an alert's
    routing: every configured, enabled channel among ``channel_ids``,
    whatever its severity floor, since the choice was made for this kind of
    notice. A removed or disabled channel gets nothing.

    ``store(entries, payload)`` stores the outbox rows (the arguments of
    ``db.add_notification_outbox``) together with the caller's own mark
    that the notice is queued, in one transaction, and is called even with
    no entries. It may remove entries in place for channels already queued
    by another notice pass. It returns the rows a full channel dropped, or ``None``
    when it stored nothing because the notice had been queued before.

    Returns how many channels the notice was queued for; ``None`` when it
    had been queued before."""
    # Imported here: the settings module is loaded with the routes.
    from netcontrol.routes import state

    wanted = set(parse_channel_ids(channel_ids))
    rank = _severity_rank(notice.get("severity"))
    entries = [
        (str(cfg.id), rank, int(cfg.queue_size))
        for cfg in state.NOTIFICATION_CHANNELS
        if str(cfg.id) in wanted and cfg.enabled
    ]
    dropped = await store(entries, json.dumps(notice, default=str))
    if dropped is None:
        return None
    for cid, _rank, _size in entries:
        rt = _channels.get(cid)
        if rt is not None:
            # A sender on this server looks now; any other within _IDLE_LOOK_SECONDS.
            rt.wake.set()
    await _record_drops(dropped, DROP_QUEUE_FULL)
    return len(entries)


def build_down_summary(source: str, key: str, alerts: list[dict], folded: list[dict], url: str) -> dict:
    """The summary (``is_down_summary``) of ``alerts``, the new down alerts
    of ``source`` one channel takes, sent in place of the notices of
    ``folded`` (those of ``alerts`` that get none of their own). ``alerts``
    name their kind (``type_label``) and site (``site``)."""
    by_type = dict(Counter(str(a.get("type_label") or "Other") for a in alerts).most_common())
    by_site = dict(Counter(str(a.get("site") or "No site") for a in alerts).most_common())
    sites = [f"{name} {n}" for name, n in list(by_site.items())[:DOWN_SUMMARY_SITES]]
    if len(by_site) > DOWN_SUMMARY_SITES:
        sites.append(f"and {len(by_site) - DOWN_SUMMARY_SITES} more sites")
    lines = [
        f"{len(alerts)} new down alerts from {source} in one collection.",
        "By type: " + ", ".join(f"{name} {n}" for name, n in by_type.items()),
        "By site: " + ", ".join(sites),
    ]
    own = len(alerts) - len(folded)
    if own:
        lines.append(f"Critical alerts on inventory devices, also sent on their own: {own}")
    lines.append(f"List: {url}")
    stamp = _utc_now_iso()
    return {
        "event": "down_summary",
        "alert_id": None,
        "host_id": None,
        "hostname": source,
        "severity": max((_severity_label(a.get("severity")) for a in alerts), key=lambda s: _SEVERITY_ORDER[s]),
        "metric": "down summary",
        "alert_type": str(alerts[0].get("alert_type") or ""),
        "message": "\n".join(lines),
        "value": None,
        "threshold": None,
        "rule_id": None,
        "dedup_key": f"plexus:down:{key}:{stamp}",
        "summary_count": len(alerts),
        "summary_by_type": by_type,
        "summary_by_site": by_site,
        "summary_url": url,
        "record_keys": [a["dedup_key"] for a in folded],
        "timestamp": stamp,
    }


async def queue_down_summary(
    source: str, key: str, alerts: list[dict], folded: list[dict], url: str
) -> list[ChannelRuntime]:
    """Store, for each channel, one notice in place of the own notices of
    ``folded`` (of ``alerts``, all the new down alerts of one source's
    collection; the rest send their own). Routing rules and each channel's
    severity floor apply to every alert; a channel that takes only one of
    them gets that alert's notice. Returns the channels to wake once the
    alerts are stored (``wake_channels``)."""
    folded_keys = {a["dedup_key"] for a in folded}
    taken: dict[str, list[dict]] = {}
    for alert in alerts:
        for cid in dict.fromkeys(await target_channel_ids(alert)):
            taken.setdefault(cid, []).append(alert)
    woken: list[ChannelRuntime] = []
    for cid, routed in taken.items():
        rt = _channels.get(cid)
        if rt is None or not rt.config.enabled:
            continue
        mine = [a for a in routed if _passes_floor(rt, a.get("severity", "warning"))]
        rt.dropped_below_severity += sum(1 for a in routed if a["dedup_key"] in folded_keys and a not in mine)
        held = [a for a in mine if a["dedup_key"] in folded_keys]
        if not held:
            continue
        if len(mine) == 1:
            notice = {**held[0], "record_keys": [held[0]["dedup_key"]]}
        else:
            notice = build_down_summary(source, key, mine, held, url)
        dropped = await _db().add_notification_outbox(
            [(cid, _severity_rank(notice["severity"]), rt.config.queue_size)], json.dumps(notice, default=str)
        )
        woken.append(rt)
        await _record_drops(dropped, DROP_QUEUE_FULL)
    return woken


def wake_channels(runtimes: list[ChannelRuntime]) -> None:
    for rt in runtimes:
        rt.wake.set()


async def _event_rule_channel_ids(alert: dict) -> list[str]:
    """The channels a syslog or trap alert's rule names (none for another alert)."""
    if str(alert.get("alert_type") or "") not in ("syslog", "trap"):
        return []
    # Imported here: the syslog engine imports the database facade.
    from netcontrol import syslog_rules

    return await syslog_rules.rule_channel_ids(str(alert.get("metric") or ""))


async def _alert_host(alert: dict) -> dict | None:
    host_id = _int_or_none(alert.get("host_id"))
    if host_id is None:
        return None
    hosts = await _db().get_hosts_by_ids([host_id])
    return hosts[0] if hosts else None


async def target_channel_ids(alert: dict) -> list[str]:
    """The channel ids a notice goes to, before each channel's floor (see
    ``on_alert_created``)."""
    targets = parse_channel_ids(alert.get("channel_ids"))
    if not targets and not is_policy_step(alert):
        targets = await _event_rule_channel_ids(alert)
    routes = [] if is_policy_step(alert) else [r for r in _routes if r.enabled]
    if routes:
        host = await _alert_host(alert) if any(r.needs_host() for r in routes) else None
        targets = [*targets, *(c for c in routed_channel_ids(routes, alert, host) if c not in targets)]
    return targets or list(_default_channel_ids)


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
        "opsgenie_region",
        "ticket_url",
        "ticket_username",
        "ticket_token",
        "ticket_project",
        "ticket_issue_type",
        "ticket_resolve_as",
        "inbound_secret",
        "title_template",
        "body_template",
        "rate_limit_count",
        "rate_limit_window_seconds",
    ):
        if getattr(old, fname) != getattr(new, fname):
            return True
    return False


async def apply_channels(
    configs: list[ChannelConfig],
    default_channel_ids: list[str] | None = None,
    routes: list[RouteRule] | None = None,
    down_summary_limit: int | None = None,
) -> None:
    """Reconcile the running channel set against a new desired config list.

    New channels get a sender task; removed/changed channels are stopped
    (changed ones are recreated). A changed channel keeps its stored
    notices; a removed channel's are dropped and kept on their alerts'
    timelines. The default-channel-id list and the routing rules (when
    given) are updated too.
    """
    global _default_channel_ids, _routes, _down_summary_limit
    async with _runtime_lock:
        if down_summary_limit is not None:
            _down_summary_limit = down_summary_limit_of(down_summary_limit)
        if default_channel_ids is not None:
            _default_channel_ids = [str(c).strip() for c in default_channel_ids if str(c).strip()]
        if routes is not None:
            _routes = list(routes)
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


async def start_dispatcher(
    configs: list[ChannelConfig],
    default_channel_ids: list[str] | None = None,
    routes: list[RouteRule] | None = None,
    down_summary_limit: int | None = None,
) -> None:
    """Lifespan entry point. Idempotent."""
    global _started
    await apply_channels(configs, default_channel_ids or [], routes or [], down_summary_limit)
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
                "rate_limited": rt.storm,
                "digests_sent": rt.digests_sent,
                "folded": rt.folded,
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
