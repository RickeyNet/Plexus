"""Ticketing and paging notification channels, and the messages they send back.

Three channel types of ``netcontrol.routes.notification_channels`` live here:

- ``servicenow``: an alert opens a ServiceNow incident (Table API,
  ``/api/now/table/incident``); its escalation and policy step notices add a
  work note (an escalation raises urgency and impact); its recovery notice
  resolves the incident (state 6, the channel's close code).
- ``jira``: an alert opens a Jira issue (``/rest/api/2/issue``) in the
  channel's project; later notices add a comment; the recovery notice moves
  the issue through the channel's resolve transition (``Done``).
- ``opsgenie``: an alert opens an Opsgenie alert whose alias is the Plexus
  dedup key (``/v2/alerts``); escalations add a note and raise its priority;
  the recovery notice closes it. Opsgenie finds its alert by the alias, so
  nothing is kept.

The ServiceNow incident and Jira issue a channel opened are kept per alert
(``alert_external_tickets``, ``db.save_alert_ticket``): the alert's later
notices update that ticket, and the inbound route finds the alert by it.

Every request goes through ``outbound_http.send_request`` (the outbound
address guard, a pinned connection, no redirects).

The inbound side (``netcontrol.routes.alert_inbound``) uses
``verify_signature`` and ``parse_inbound`` from here: a PagerDuty, ServiceNow
or Jira message signed with a channel's inbound secret acknowledges or
resolves the Plexus alert it names.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from netcontrol.routes.outbound_http import DELIVERY_RESPONSE_MAX_BYTES, OutboundRequestError, send_request, tls_verify

if TYPE_CHECKING:
    from netcontrol.routes.notification_channels import ChannelConfig

# The channel types this module delivers.
TICKET_TYPES = ("servicenow", "jira")
PAGING_TYPES = ("opsgenie",)
# The providers whose messages the inbound route takes, and the channel type
# whose inbound secret signs each.
INBOUND_PROVIDERS = ("pagerduty", "servicenow", "jira")

HTTP_TIMEOUT = 15.0
# The most characters of a ticket's title and description.
TITLE_MAX = 250
DESCRIPTION_MAX = 30_000

SERVICENOW_RESOLVED_STATE = "6"
DEFAULT_SERVICENOW_CLOSE_CODE = "Solved (Permanently)"
DEFAULT_JIRA_ISSUE_TYPE = "Task"
DEFAULT_JIRA_RESOLVE_TRANSITION = "Done"

# Opsgenie API address per region; the channel picks one.
OPSGENIE_API = {"us": "https://api.opsgenie.com", "eu": "https://api.eu.opsgenie.com"}
OPSGENIE_REGIONS = tuple(OPSGENIE_API)
_OPSGENIE_PRIORITY = {"critical": "P1", "warning": "P3", "info": "P5"}
# ServiceNow urgency and impact (1 high, 3 low) per alert severity.
_SERVICENOW_LEVEL = {"critical": "1", "warning": "2", "info": "3"}

# One ticket change at a time per alert and channel (in this process): a
# recovery notice sent at once with the raise waits for the ticket it closes.
_ticket_locks: dict[tuple[str, int], tuple[asyncio.Lock, list[int]]] = {}


def _nc():
    # Imported here: the channel engine imports this module.
    from netcontrol.routes import notification_channels

    return notification_channels


def _db():
    from routes import database as db

    return db


# ── Shared request helpers ───────────────────────────────────────────────────


def _auth_header(cfg: ChannelConfig) -> dict[str, str]:
    """Basic sign-in with the user name and token (a ServiceNow password, a
    Jira API token), or a bearer token when there is no user name."""
    if cfg.ticket_username:
        pair = f"{cfg.ticket_username}:{cfg.ticket_token}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode("ascii")}
    return {"Authorization": f"Bearer {cfg.ticket_token}"}


async def _send(
    cfg: ChannelConfig, method: str, url: str, headers: dict[str, str], body: dict | None = None
) -> dict | list:
    """Send one request and return its JSON answer ({} when it has none).
    Raises ``RuntimeError`` on a refused target or an HTTP error."""
    try:
        resp = await send_request(
            method,
            url,
            json=body,
            headers={"Accept": "application/json", **headers},
            verify=tls_verify(cfg.verify_tls),
            timeout_s=HTTP_TIMEOUT,
            max_bytes=DELIVERY_RESPONSE_MAX_BYTES,
            truncate=True,
        )
    except OutboundRequestError as exc:
        raise RuntimeError(f"{cfg.type} target rejected: {exc}") from exc
    if resp.status_code >= 400:
        raise RuntimeError(f"{cfg.type} HTTP {resp.status_code}: {resp.text[:200]}")
    if not resp.content:
        return {}
    try:
        answer = resp.json()
    except ValueError:
        return {}
    return answer if isinstance(answer, dict | list) else {}


def _base(cfg: ChannelConfig) -> str:
    return cfg.ticket_url.rstrip("/")


def _stored_alert_id(alert: dict) -> int | None:
    """The id of the stored alert a notice is about (a test probe and a digest
    have none): only those get a kept ticket."""
    alert_id = alert.get("alert_id")
    if isinstance(alert_id, int) and not isinstance(alert_id, bool) and alert_id > 0:
        return alert_id
    return None


def _title(alert: dict) -> str:
    return _nc().alert_summary(alert)[:TITLE_MAX]


def _description(alert: dict) -> str:
    nc = _nc()
    lines = nc.notice_lines(alert)
    if alert.get("dedup_key"):
        lines += ["", f"Plexus alert key: {alert.get('dedup_key')}"]
    if _stored_alert_id(alert) is not None:
        lines.append(f"Plexus alert id: {alert.get('alert_id')}")
    return "\n".join(lines)[:DESCRIPTION_MAX]


def _update_text(alert: dict) -> str:
    """The work note or comment a later notice adds to the ticket."""
    return "\n".join([_title(alert), "", *_nc().notice_lines(alert)])[:DESCRIPTION_MAX]


# ── Ticketing channels (ServiceNow, Jira) ────────────────────────────────────


async def deliver_ticket(cfg: ChannelConfig, alert: dict) -> None:
    """Open, update or close the ticket of the alert a notice is about.

    A raise or new incident opens a ticket (once: a second raise of the same
    alert adds to it); an escalation or policy step adds to the open ticket
    (opening one when there is none); a recovery closes it (nothing when
    there is no open one). Raises on failure (the channel retries)."""
    nc = _nc()
    alert_id = _stored_alert_id(alert)
    if alert_id is None:
        await _create_ticket(cfg, alert)
        return
    key = (cfg.id, alert_id)
    lock, users = _ticket_locks.setdefault(key, (asyncio.Lock(), [0]))
    users[0] += 1
    try:
        async with lock:
            ticket = await _db().get_alert_ticket(alert_id, cfg.id)
            is_open = ticket is not None and ticket.get("status") == "open"
            if nc.is_recovery(alert):
                if ticket is not None and is_open:
                    await _close_ticket(cfg, ticket, alert)
                    await _db().set_alert_ticket_status(int(ticket["id"]), "closed")
                return
            if ticket is not None and is_open:
                await _update_ticket(cfg, ticket, alert)
                return
            external_id, external_key = await _create_ticket(cfg, alert)
            if external_id:
                await _db().save_alert_ticket(alert_id, cfg.id, cfg.type, external_id, external_key)
    finally:
        users[0] -= 1
        if users[0] <= 0:
            _ticket_locks.pop(key, None)


async def _create_ticket(cfg: ChannelConfig, alert: dict) -> tuple[str, str]:
    """Open a ticket for the notice; returns its id and number."""
    sev = _nc()._severity_label(alert.get("severity"))
    if cfg.type == "servicenow":
        body: dict[str, Any] = {
            "short_description": _title(alert),
            "description": _description(alert),
            "urgency": _SERVICENOW_LEVEL[sev],
            "impact": _SERVICENOW_LEVEL[sev],
            "correlation_id": str(alert.get("dedup_key") or "")[:100],
            "correlation_display": "Plexus",
        }
        if cfg.ticket_project:
            body["assignment_group"] = cfg.ticket_project
        answer = await _send(cfg, "POST", f"{_base(cfg)}/api/now/table/incident", _auth_header(cfg), body)
        result = answer.get("result") if isinstance(answer, dict) else None
        result = result if isinstance(result, dict) else {}
        return str(result.get("sys_id") or ""), str(result.get("number") or "")
    fields: dict[str, Any] = {
        "project": {"key": cfg.ticket_project},
        "summary": _title(alert),
        "description": _description(alert),
        "issuetype": {"name": cfg.ticket_issue_type or DEFAULT_JIRA_ISSUE_TYPE},
        "labels": ["plexus", f"plexus-{sev}"],
    }
    answer = await _send(cfg, "POST", f"{_base(cfg)}/rest/api/2/issue", _auth_header(cfg), {"fields": fields})
    answer = answer if isinstance(answer, dict) else {}
    return str(answer.get("id") or ""), str(answer.get("key") or "")


async def _update_ticket(cfg: ChannelConfig, ticket: dict, alert: dict) -> None:
    if cfg.type == "servicenow":
        body: dict[str, Any] = {"work_notes": _update_text(alert)}
        if _nc().is_escalation(alert):
            level = _SERVICENOW_LEVEL[_nc()._severity_label(alert.get("severity"))]
            body.update({"urgency": level, "impact": level})
        url = f"{_base(cfg)}/api/now/table/incident/{quote(str(ticket['external_id']), safe='')}"
        await _send(cfg, "PATCH", url, _auth_header(cfg), body)
        return
    key = quote(str(ticket.get("external_key") or ticket["external_id"]), safe="")
    await _send(
        cfg, "POST", f"{_base(cfg)}/rest/api/2/issue/{key}/comment", _auth_header(cfg), {"body": _update_text(alert)}
    )


async def _close_ticket(cfg: ChannelConfig, ticket: dict, alert: dict) -> None:
    if cfg.type == "servicenow":
        url = f"{_base(cfg)}/api/now/table/incident/{quote(str(ticket['external_id']), safe='')}"
        body = {
            "state": SERVICENOW_RESOLVED_STATE,
            "close_code": cfg.ticket_resolve_as or DEFAULT_SERVICENOW_CLOSE_CODE,
            "close_notes": _update_text(alert),
        }
        await _send(cfg, "PATCH", url, _auth_header(cfg), body)
        return
    key = quote(str(ticket.get("external_key") or ticket["external_id"]), safe="")
    base = f"{_base(cfg)}/rest/api/2/issue/{key}"
    await _send(cfg, "POST", f"{base}/comment", _auth_header(cfg), {"body": _update_text(alert)})
    answer = await _send(cfg, "GET", f"{base}/transitions", _auth_header(cfg))
    wanted = (cfg.ticket_resolve_as or DEFAULT_JIRA_RESOLVE_TRANSITION).casefold()
    transitions = answer.get("transitions") if isinstance(answer, dict) else None
    for transition in transitions if isinstance(transitions, list) else []:
        if not isinstance(transition, dict):
            continue
        target = _obj(transition.get("to"))
        names = {str(transition.get("name") or "").casefold(), str(target.get("name") or "").casefold()}
        if wanted in names:
            await _send(
                cfg, "POST", f"{base}/transitions", _auth_header(cfg), {"transition": {"id": transition.get("id")}}
            )
            return
    raise RuntimeError(
        f"jira: the issue has no transition named {cfg.ticket_resolve_as or DEFAULT_JIRA_RESOLVE_TRANSITION}"
    )


# ── Opsgenie ─────────────────────────────────────────────────────────────────


def opsgenie_alias(alert: dict) -> str:
    """The Opsgenie alias of an alert: its dedup key (the same condition is
    one Opsgenie alert), else its id."""
    return str(alert.get("dedup_key") or f"plexus:alert:{alert.get('alert_id')}")[:512]


def format_opsgenie(alert: dict) -> dict:
    """The body of the Opsgenie create-alert request."""
    nc = _nc()
    sev = nc._severity_label(alert.get("severity"))
    details = {
        "alert_id": str(alert.get("alert_id") or ""),
        "host_id": str(alert.get("host_id") or ""),
        "metric": str(alert.get("metric") or ""),
        "alert_type": str(alert.get("alert_type") or ""),
    }
    if alert.get("value") is not None:
        details["value"] = str(alert.get("value"))
    if alert.get("threshold") is not None:
        details["threshold"] = str(alert.get("threshold"))
    entity = alert.get("hostname") or alert.get("subject_name") or ""
    return {
        "message": _title(alert)[:130],
        "alias": opsgenie_alias(alert),
        "description": "\n".join(nc.notice_lines(alert))[:15000],
        "priority": _OPSGENIE_PRIORITY[sev],
        "source": "Plexus",
        "entity": str(entity)[:512],
        "tags": ["plexus", sev],
        "details": details,
    }


async def deliver_opsgenie(cfg: ChannelConfig, alert: dict) -> None:
    """Create, add a note to, or close the Opsgenie alert of a notice."""
    nc = _nc()
    base = OPSGENIE_API.get(cfg.opsgenie_region, OPSGENIE_API["us"])
    headers = {"Authorization": f"GenieKey {cfg.routing_key}"}
    alias = quote(opsgenie_alias(alert), safe="")
    by_alias = f"{base}/v2/alerts/{alias}"
    if nc.is_recovery(alert):
        await _send(
            cfg, "POST", f"{by_alias}/close?identifierType=alias", headers, {"source": "Plexus", "note": _title(alert)}
        )
        return
    if nc.is_escalation(alert) or nc.is_policy_step(alert):
        await _send(
            cfg,
            "POST",
            f"{by_alias}/notes?identifierType=alias",
            headers,
            {"source": "Plexus", "note": _update_text(alert)[:25000]},
        )
        if nc.is_escalation(alert):
            priority = _OPSGENIE_PRIORITY[nc._severity_label(alert.get("severity"))]
            await _send(cfg, "PUT", f"{by_alias}/priority?identifierType=alias", headers, {"priority": priority})
        return
    await _send(cfg, "POST", f"{base}/v2/alerts", headers, format_opsgenie(alert))


# ── Inbound acknowledge / resolve ────────────────────────────────────────────


def _hmac_hex(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def sign_body(secret: str, body: bytes) -> str:
    """The ``X-Plexus-Signature`` value of a body: ``sha256=<hex HMAC>``."""
    return "sha256=" + _hmac_hex(secret, body)


def verify_signature(provider: str, secret: str, headers: Any, body: bytes) -> bool:
    """Whether ``body`` is signed with ``secret`` the way ``provider`` signs:
    PagerDuty ``X-PagerDuty-Signature: v1=<hex>`` (several, comma
    separated, while a secret is rotated), Jira ``X-Hub-Signature:
    sha256=<hex>``; every provider may send ``X-Plexus-Signature:
    sha256=<hex>`` instead (the ServiceNow business rule does). All are an
    HMAC-SHA256 of the raw body."""
    if not secret:
        return False
    expected = _hmac_hex(secret, body)
    offered: list[str] = []
    plexus = str(headers.get("x-plexus-signature") or "")
    if plexus.startswith("sha256="):
        offered.append(plexus[len("sha256=") :])
    if provider == "pagerduty":
        for part in str(headers.get("x-pagerduty-signature") or "").split(","):
            part = part.strip()
            if part.startswith("v1="):
                offered.append(part[3:])
    elif provider == "jira":
        hub = str(headers.get("x-hub-signature") or "")
        if hub.startswith("sha256="):
            offered.append(hub[len("sha256=") :])
    return any(hmac.compare_digest(expected.encode(), value.strip().lower().encode()) for value in offered)


# ServiceNow incident states (number or label) that acknowledge or resolve.
_SERVICENOW_ACK = {"2", "3", "in progress", "on hold"}
_SERVICENOW_RESOLVE = {"6", "7", "resolved", "closed"}


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_inbound(provider: str, payload: Any) -> tuple[str, str, str]:
    """What an inbound message asks: ``(action, reference, actor)``.

    ``action`` is ``acknowledge``, ``resolve`` or '' (an event Plexus does
    not act on); ``reference`` names the alert (PagerDuty: the incident key,
    which is the Plexus dedup key; ServiceNow: the incident's sys_id or
    number; Jira: the issue key or id); ``actor`` the person who acted, when
    the message names one."""
    if not isinstance(payload, dict):
        return "", "", ""
    if provider == "pagerduty":
        event = _obj(payload.get("event"))
        kind = _text(event.get("event_type"))
        action = {"incident.acknowledged": "acknowledge", "incident.resolved": "resolve"}.get(kind, "")
        data = _obj(event.get("data"))
        reference = _text(data.get("incident_key")) or _text(data.get("dedup_key"))
        agent = _obj(event.get("agent"))
        return action, reference, _text(agent.get("summary"))
    if provider == "servicenow":
        state = _text(str(payload.get("state") or "")).lower()
        action = "resolve" if state in _SERVICENOW_RESOLVE else "acknowledge" if state in _SERVICENOW_ACK else ""
        reference = _text(payload.get("sys_id")) or _text(payload.get("number"))
        return action, reference, _text(payload.get("user"))
    if provider == "jira":
        issue = _obj(payload.get("issue"))
        fields = _obj(issue.get("fields"))
        status = _obj(fields.get("status"))
        category = _obj(status.get("statusCategory"))
        action = {"done": "resolve", "indeterminate": "acknowledge"}.get(_text(category.get("key")).lower(), "")
        user = _obj(payload.get("user"))
        reference = _text(issue.get("key")) or _text(str(issue.get("id") or ""))
        return action, reference, _text(user.get("displayName"))
    return "", "", ""


def provider_label(provider: str) -> str:
    return {"pagerduty": "PagerDuty", "servicenow": "ServiceNow", "jira": "Jira"}.get(provider, provider)


def parse_body(body: bytes) -> Any:
    """The JSON of an inbound body, or None."""
    try:
        return json.loads(body.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return None
