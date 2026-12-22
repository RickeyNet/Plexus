"""Inbound acknowledge / resolve: PagerDuty, ServiceNow and Jira act on alerts.

No session and no CSRF (the sender can do neither); rate limited per source
address as webhook paths (``netcontrol/app.py`` ``WEBHOOK_PATHS``).

- ``POST /api/notifications/inbound/pagerduty``  PagerDuty webhook (V3):
  ``incident.acknowledged`` / ``incident.resolved``; the incident key is the
  Plexus alert's dedup key (``format_pagerduty`` sends it).
- ``POST /api/notifications/inbound/servicenow`` A ServiceNow business rule's
  REST message: ``{"sys_id", "number", "state", "user"}``; state In Progress
  or On Hold acknowledges, Resolved or Closed resolves the incident's alert.
- ``POST /api/notifications/inbound/jira``       Jira webhook (issue
  updated): a status in the In Progress category acknowledges, one in the
  Done category resolves the issue's alert.

Each message is checked, in order:

1. Its source address passes the outbound address guard's rules
   (``net_guard.validate_outbound_host``: never a metadata, link-local,
   multicast or reserved address; with ``APP_SSRF_BLOCK_PRIVATE`` no private
   one unless ``APP_SSRF_ALLOW`` names it), else 403.
2. A channel of that type keeps an inbound secret, else 404.
3. Its body (at most ``MAX_BODY_BYTES``) is signed with one of those secrets
   (``alert_tickets.verify_signature``), else 401; a signature seen before is
   answered without acting again.
4. ServiceNow and Jira: the ticket is one the signing channel opened for an
   alert. The alert, open or acknowledged, is acknowledged or resolved as
   ``<Provider> (<person>)``, with a note on it and an audit event; no
   notice goes out (an operator's action sends none).

Anything else (another event, an unknown alert) is answered 200 with
``action: ignored`` so the sender does not retry it. See
docs/alert-notification-channels.md (Acknowledge and resolve from PagerDuty,
ServiceNow and Jira).
"""

from __future__ import annotations

import asyncio

import routes.database as db
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from netcontrol import alert_tickets
from netcontrol.chatops.signatures import ReplayGuard
from netcontrol.routes import state
from netcontrol.routes.net_guard import OutboundRequestError, validate_outbound_host
from netcontrol.routes.shared import _audit, _corr_id, read_bounded_body
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.alert_inbound")

router = APIRouter()

PAGERDUTY_PATH = "/api/notifications/inbound/pagerduty"
SERVICENOW_PATH = "/api/notifications/inbound/servicenow"
JIRA_PATH = "/api/notifications/inbound/jira"
WEBHOOK_PATHS = frozenset({PAGERDUTY_PATH, SERVICENOW_PATH, JIRA_PATH})

MAX_BODY_BYTES = 256 * 1024
# The longest name an action is kept under (``acknowledged_by``, ``resolved_by``).
_ACTOR_MAX = 150

# A captured signed message sent again acts once.
_SEEN = ReplayGuard()


def reset_replay_guard() -> None:
    _SEEN.clear()


def _status(code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"detail": detail})


async def _source_allowed(request: Request) -> bool:
    """Whether the sender's address passes the outbound address guard's rules."""
    host = request.client.host if request.client else ""
    if not host:
        return False
    try:
        await asyncio.to_thread(validate_outbound_host, host)
    except OutboundRequestError:
        return False
    return True


def _inbound_channels(provider: str) -> list:
    return [c for c in state.NOTIFICATION_CHANNELS if c.type == provider and c.inbound_secret]


async def _alert_id_for(provider: str, channel_id: str, reference: str) -> tuple[int | None, dict | None]:
    """The alert a message names and, for ServiceNow and Jira, its kept ticket."""
    if provider == "pagerduty":
        row = await db.get_unresolved_alert_by_dedup_key(reference)
        return (int(row["id"]) if row else None), None
    ticket = await db.find_alert_ticket(provider, [channel_id], reference)
    return (int(ticket["alert_id"]) if ticket else None), ticket


async def _receive(provider: str, request: Request) -> JSONResponse | dict:
    if not await _source_allowed(request):
        return _status(403, "Forbidden")
    channels = _inbound_channels(provider)
    if not channels:
        return _status(404, "Not Found")
    body = await read_bounded_body(request, MAX_BODY_BYTES)
    if body is None:
        return _status(413, "Payload Too Large")
    channel = next(
        (c for c in channels if alert_tickets.verify_signature(provider, c.inbound_secret, request.headers, body)),
        None,
    )
    if channel is None:
        return _status(401, "Unauthorized")
    signature = (
        request.headers.get("x-plexus-signature")
        or request.headers.get("x-pagerduty-signature")
        or request.headers.get("x-hub-signature")
        or ""
    )
    if _SEEN.seen(f"{provider}:{signature}"):
        return {"ok": True, "action": "duplicate"}
    payload = alert_tickets.parse_body(body)
    if payload is None:
        return _status(400, "Body is not JSON")
    action, reference, person = alert_tickets.parse_inbound(provider, payload)
    if not action or not reference:
        return {"ok": True, "action": "ignored"}
    alert_id, ticket = await _alert_id_for(provider, channel.id, reference)
    if alert_id is None:
        return {"ok": True, "action": "ignored"}
    label = alert_tickets.provider_label(provider)
    actor = (f"{label} ({person})" if person else label)[:_ACTOR_MAX]
    if action == "resolve":
        done = bool(await db.resolve_alerts_by_operator([alert_id], actor))
        if ticket is not None:
            # Closed at its source: the alert's recovery leaves it alone.
            await db.set_alert_ticket_status(int(ticket["id"]), "closed")
    else:
        done = await db.acknowledge_monitoring_alert(alert_id, actor)
    if done:
        verb = "Resolved" if action == "resolve" else "Acknowledged"
        where = f" {ticket.get('external_key') or reference}" if ticket else ""
        await db.add_alert_note(alert_id, actor, f"{verb} in {label}{where}" + (f" by {person}" if person else ""))
    await _audit(
        "monitoring",
        f"alert.{'resolved' if action == 'resolve' else 'acknowledged'}",
        user=actor,
        detail=f"alert_id={alert_id} via={provider} channel={channel.id} changed={done}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "action": action if done else "unchanged", "alert_id": alert_id}


@router.post(PAGERDUTY_PATH, include_in_schema=False)
async def pagerduty_inbound(request: Request):
    return await _receive("pagerduty", request)


@router.post(SERVICENOW_PATH, include_in_schema=False)
async def servicenow_inbound(request: Request):
    return await _receive("servicenow", request)


@router.post(JIRA_PATH, include_in_schema=False)
async def jira_inbound(request: Request):
    return await _receive("jira", request)
