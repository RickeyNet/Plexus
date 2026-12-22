"""Services: the API, the evaluation loop, the status alerts and the SLA
(docs/service-monitoring.md).

A service is a named set of inventory hosts, interfaces of hosts and
synthetic probes (the rule is ``netcontrol.service_status``; storage is
``routes.db.services``).

- ``router`` (the ``monitoring`` feature; changes need ``monitoring.write``):
  list, detail, create, change and delete. Object scope: a scoped caller
  reads a service only when every member is readable to them (a host or
  interface member: its host; a probe member: the probe's host; a service
  with no members: unrestricted callers only) and changes it only when
  every member, old and new, is writable. Outside read scope answers 404.
- ``admin_router``: ``POST /api/monitoring/services/evaluate``, the status
  and SLA of every service now.
- ``evaluate_services``: the member states and the status of every service
  from a fixed number of queries; a status period is written only when the
  status changes. A status worse than the alert level already sent raises
  ``service_down`` (critical) or ``service_degraded`` (warning): a
  monitoring alert about the service (subject ``service``, ref its id, no
  host; listed under Alerts for whoever reads the service), so it can be
  acknowledged and counted; degraded turning into down replaces the open
  warning (closed without a notice) with a new critical alert. A service back ``up``
  resolves its status alert with a recovery notice; one whose status turns
  ``unknown`` (disabled, no member data) or that is deleted resolves its
  alerts without one. With ``sla``: each enabled service's uptime and
  probe latency over its ``window_days`` against its targets
  (``classify_sla_value``); a status that gets worse raises an
  ``sla_breach`` alert the same way (warn to breach escalates), a target
  met again resolves it with a recovery notice, a target removed without
  one; no data resolves nothing. An active global alert suppression of
  the alert's metric (or of every metric) silences either alert; a status
  alert silenced so is sent at the first pass after the suppression ends.
- ``service_evaluation_loop``: about once a minute while monitoring is
  enabled, the SLA no more often than every ``SLA_INTERVAL_SECONDS``; one
  app process runs each pass (``claim_scheduled_run``).
"""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Query, Request

import netcontrol.routes.state as state
from netcontrol import service_status as svc
from netcontrol.object_scope import (
    READ_ONLY_DETAIL,
    WRITE_SCOPE_DETAIL,
    readable_host_ids,
    request_scope,
    scoped,
)
from netcontrol.routes.monitoring import SLA_MET_RESOLVED_BY, _sla_alert_message, classify_sla_value
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.service_status import iso_z
from netcontrol.telemetry import configure_logging, redact_value

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.services")

NOT_FOUND = "Service not found"
SUBJECT_KIND = "service"
STATUS_ALERT_TYPE = "service_status"
RECOVERED_BY = "auto-resolved (service up)"
UNKNOWN_RESOLVED_BY = "auto-resolved (service status unknown)"
DELETED_RESOLVED_BY = "auto-resolved (service deleted)"
WORSENED_RESOLVED_BY = "auto-resolved (service down)"
TARGET_REMOVED_RESOLVED_BY = "auto-resolved (SLA target removed)"
SLA_ALERT_TYPE = "sla_breach"
EVALUATION_INTERVAL_SECONDS = 60
SLA_INTERVAL_SECONDS = 15 * 60
_SLA_RANK = {"no_data": 0, "met": 0, "warn": 1, "breach": 2}
_SLA_VALUE = {
    "uptime": ("uptime_target_pct", "uptime_warning_pct"),
    "latency": ("latency_target_ms", "latency_warning_ms"),
}


def status_dedup_key(service_id: int) -> str:
    return f"service:{int(service_id)}:status"


def sla_dedup_key(service_id: int, metric: str) -> str:
    return f"service:{int(service_id)}:sla:{metric}"


async def _resolve_alerts(service_id: int, resolved_by: str, *, notify: bool, sla: bool = True) -> int:
    """Resolve the status alert of a service (and, with ``sla``, its SLA
    alerts) as ``resolved_by``; ``notify``: a recovery, with its notice.
    Never raises; returns how many were open."""
    keys = [status_dedup_key(service_id)]
    if sla:
        keys += [sla_dedup_key(service_id, metric) for metric in _SLA_VALUE]
    resolved = 0
    for key in keys:
        try:
            resolved += await db.resolve_monitoring_alerts(key, resolved_by, notify=notify)
        except Exception as exc:  # noqa: BLE001 - retried at the next change
            LOGGER.warning("service %s: resolving %s failed: %s", service_id, key, type(exc).__name__)
    return resolved


# ── Availability ─────────────────────────────────────────────────────────────


def _probe_ids(service: dict) -> list[int]:
    return [int(m["probe_id"]) for m in service["members"] if m["member_type"] == "probe" and m.get("probe_id")]


def _means(service: dict, sums: dict[int, dict[str, float]]) -> tuple[float | None, float | None]:
    """The mean latency and mean loss of the checks of the service's probe
    members (None without any)."""
    totals = {"latency_count": 0.0, "latency_sum": 0.0, "loss_count": 0.0, "loss_sum": 0.0}
    for probe_id in _probe_ids(service):
        for key in totals:
            totals[key] += float((sums.get(probe_id) or {}).get(key) or 0)
    latency = round(totals["latency_sum"] / totals["latency_count"], 2) if totals["latency_count"] else None
    loss = round(totals["loss_sum"] / totals["loss_count"], 2) if totals["loss_count"] else None
    return latency, loss


async def _availability(services: list[dict], days: int, now: datetime) -> dict[int, dict[str, Any]]:
    """The availability of each service over the last ``days``: three
    queries whatever the number of services."""
    start = now - timedelta(days=days)
    periods = await db.get_service_periods([s["id"] for s in services], start)
    probe_ids = {p for s in services for p in _probe_ids(s)}
    sums = await db.get_synthetic_probe_metric_sums(probe_ids, start, now) if probe_ids else {}
    out: dict[int, dict[str, Any]] = {}
    for service in services:
        uptime = svc.periods_uptime(periods.get(int(service["id"]), []), start, now)
        latency, loss = _means(service, sums)
        out[int(service["id"])] = {
            "days": days,
            "uptime_pct": uptime["uptime_pct"],
            "latency_avg_ms": latency,
            "packet_loss_avg_pct": loss,
            "down_seconds": uptime["down_seconds"],
            "degraded_seconds": uptime["degraded_seconds"],
            "unknown_seconds": uptime["unknown_seconds"],
        }
    return out


def _sla_status(service: dict) -> dict[str, dict[str, Any]]:
    stored = service.get("sla_status") or {}
    out: dict[str, dict[str, Any]] = {}
    for metric, (target_key, _warning_key) in _SLA_VALUE.items():
        entry = stored.get(metric) if service["sla"].get(target_key) is not None else None
        if isinstance(entry, dict) and entry.get("status") in _SLA_RANK:
            out[metric] = {"status": entry["status"], "value": entry.get("value")}
        else:
            out[metric] = {"status": "no_data", "value": None}
    return out


def _member_payload(member: dict) -> dict[str, Any]:
    is_probe = member["member_type"] == "probe"
    return {
        "id": int(member["id"]),
        "member_type": member["member_type"],
        "host_id": member.get("host_id"),
        "hostname": member.get("hostname") if member.get("host_id") is not None else None,
        "if_name": member.get("if_name") or "",
        "probe_id": member.get("probe_id"),
        "probe_name": member.get("probe_name") if is_probe else None,
        "group_name": member.get("group_name") or "",
        "state": member.get("state") or "unknown",
        "detail": member.get("detail") or "",
    }


def service_payload(service: dict, availability: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(service["id"]),
        "name": service["name"],
        "description": service.get("description") or "",
        "enabled": bool(service.get("enabled")),
        "status": service.get("status") or "unknown",
        "status_since": iso_z(service.get("status_since")),
        "members": [_member_payload(m) for m in service["members"]],
        "sla": {
            **{k: service["sla"].get(k) for k in svc.SLA_FIELDS if k != "window_days"},
            "window_days": int(service["sla"].get("window_days") or svc.DEFAULT_WINDOW_DAYS),
        },
        "sla_status": _sla_status(service),
        "availability": availability,
        "created_by": service.get("created_by") or "",
        "created_at": iso_z(service.get("created_at")),
        "updated_at": iso_z(service.get("updated_at")),
    }


# ── Evaluation ───────────────────────────────────────────────────────────────


def _member_states(service: dict, inputs: dict[str, Any]) -> list[tuple[dict, str, str]]:
    out = []
    for member in service["members"]:
        kind = member["member_type"]
        host_state = inputs["host_states"].get(int(member["host_id"])) if member.get("host_id") else None
        if kind == "host":
            state_, detail = svc.host_member_state(host_state)
        elif kind == "interface":
            interfaces = inputs["interfaces"].get(int(member["host_id"])) if member.get("host_id") else None
            state_, detail = svc.interface_member_state(host_state, interfaces, str(member.get("if_name") or ""))
        else:
            probe = inputs["probes"].get(int(member["probe_id"])) if member.get("probe_id") else None
            state_, detail = svc.probe_member_state(probe)
        out.append((member, state_, detail[:200]))
    return out


async def _send_status_alert(service: dict, status: str) -> None:
    severity = "critical" if status == "down" else "warning"
    down = [m for m in service["members"] if m.get("state") == "down"]
    names = ", ".join(_member_label(m) for m in down[:5])
    more = f" and {len(down) - 5} more" if len(down) > 5 else ""
    message = f"Service '{service['name']}' is {status}" + (f": {names}{more} down" if names else "")
    if status == "down":
        # One open status alert per service: the degraded warning (if open)
        # makes way for the critical one, which notifies as a new alert.
        await db.resolve_monitoring_alerts(status_dedup_key(int(service["id"])), WORSENED_RESOLVED_BY, notify=False)
    await deliver_alert(
        host_id=None,
        name=str(service["name"]),
        alert_type=STATUS_ALERT_TYPE,
        metric=f"service_{status}",
        message=message,
        severity=severity,
        dedup_key=status_dedup_key(int(service["id"])),
        subject_kind=SUBJECT_KIND,
        subject_ref=str(int(service["id"])),
        subject_name=str(service["name"]),
    )


def _member_label(member: dict) -> str:
    if member["member_type"] == "probe":
        return f"probe {member.get('probe_name') or member.get('probe_id')}"
    host = member.get("hostname") or f"host {member.get('host_id')}"
    if member["member_type"] == "interface":
        return f"{host} {member.get('if_name')}"
    return str(host)


async def _evaluate_sla(services: list[dict], now: datetime) -> int:
    """Evaluate and store the SLA of each enabled service over its own
    window; alert on a status that got worse. Returns the alerts sent."""
    by_window: dict[int, list[dict]] = {}
    for service in services:
        if service.get("enabled"):
            by_window.setdefault(int(service["sla"].get("window_days") or svc.DEFAULT_WINDOW_DAYS), []).append(service)
    alerts = 0
    # The open (or held) service SLA alerts, read once: what met or a
    # removed target has to resolve.
    open_keys = (
        {
            k
            for k in await db.list_open_monitoring_alert_keys(None, alert_type=SLA_ALERT_TYPE, include_held=True)
            if k.startswith("service:")
        }
        if by_window
        else set()
    )
    for days, group in by_window.items():
        availability = await _availability(group, days, now)
        for service in group:
            values = {
                "uptime": availability[int(service["id"])]["uptime_pct"],
                "latency": availability[int(service["id"])]["latency_avg_ms"],
            }
            previous = service.get("sla_status") or {}
            result: dict[str, dict[str, Any]] = {}
            for metric, (target_key, warning_key) in _SLA_VALUE.items():
                target, warning = service["sla"].get(target_key), service["sla"].get(warning_key)
                before = str((previous.get(metric) or {}).get("status") or "no_data")
                key = sla_dedup_key(int(service["id"]), metric)
                if target is None or warning is None:
                    result[metric] = {"status": "no_data", "value": None}
                    if key in open_keys:
                        # The target was removed: no recovery, no notice.
                        await db.resolve_monitoring_alerts(key, TARGET_REMOVED_RESOLVED_BY, notify=False)
                    continue
                value = values[metric]
                status = classify_sla_value(metric, value, float(target), float(warning))
                result[metric] = {"status": status, "value": value}
                if status == "met" and key in open_keys:
                    # Met again: the open SLA alert resolves, with its recovery notice.
                    await db.resolve_monitoring_alerts(key, SLA_MET_RESOLVED_BY)
                if (
                    status in ("warn", "breach")
                    and value is not None
                    and _SLA_RANK[status] > _SLA_RANK.get(before, 0)
                    and not await alert_suppressed(None, f"sla_{metric}")
                ):
                    target_row = {
                        "name": service["name"],
                        "metric": metric,
                        "target_value": float(target),
                        "warning_value": float(warning),
                    }
                    try:
                        await deliver_alert(
                            host_id=None,
                            name=str(service["name"]),
                            alert_type=SLA_ALERT_TYPE,
                            metric=f"sla_{metric}",
                            message=f"Service {service['name']}: "
                            + _sla_alert_message(target_row, status, float(value), days),
                            severity="critical" if status == "breach" else "warning",
                            dedup_key=sla_dedup_key(int(service["id"]), metric),
                            value=float(value),
                            threshold=float(warning) if status == "breach" else float(target),
                            subject_kind=SUBJECT_KIND,
                            subject_ref=str(int(service["id"])),
                            subject_name=str(service["name"]),
                            escalate=True,
                        )
                        alerts += 1
                    except Exception as exc:  # noqa: BLE001 - one failed alert must not stop the pass
                        LOGGER.warning("service %s: SLA alert failed: %s", service["id"], type(exc).__name__)
            await db.record_service_sla(int(service["id"]), result, now)
    return alerts


async def evaluate_services(
    *, service_ids: set[int] | None = None, sla: bool = False, now: datetime | None = None
) -> dict[str, Any]:
    """Compute the member states and status of every service (or of
    ``service_ids``), store what changed and send the status alerts; with
    ``sla``, evaluate the SLA of each enabled one too. Five reads whatever
    the number of services and members."""
    now = now or datetime.now(UTC)
    services = await db.list_services()
    if service_ids is not None:
        services = [s for s in services if int(s["id"]) in service_ids]
    host_ids = {int(m["host_id"]) for s in services for m in s["members"] if m.get("host_id")}
    iface_hosts = {
        int(m["host_id"])
        for s in services
        for m in s["members"]
        if m["member_type"] == "interface" and m.get("host_id")
    }
    inputs = await db.get_service_member_inputs(host_ids, iface_hosts)
    changed = sent = 0
    for service in services:
        states = _member_states(service, inputs)
        status = svc.service_status(
            ((state_, str(member.get("group_name") or "")) for member, state_, _d in states),
            enabled=bool(service.get("enabled")),
        )
        updates = [
            (int(member["id"]), state_, detail)
            for member, state_, detail in states
            if member.get("state") != state_ or (member.get("detail") or "") != detail
        ]
        for member, state_, detail in states:
            member["state"], member["detail"] = state_, detail
        level = svc.ALERT_LEVELS.get(status, 0)
        stored_level = int(service.get("alert_level") or 0)
        new_level: int | None = None
        if level > stored_level and await alert_suppressed(None, f"service_{status}"):
            # Silenced: the level is not stored, so the alert is sent at the
            # first pass after the suppression ends if the status lasts.
            pass
        elif level > stored_level:
            try:
                await _send_status_alert(service, status)
                sent += 1
                new_level = level
            except Exception as exc:  # noqa: BLE001 - retried at the next pass
                LOGGER.warning("service %s: status alert failed: %s", service["id"], type(exc).__name__)
        elif level < stored_level:
            new_level = level
            if level == 0:
                # Back up: the status alert resolves with its recovery
                # notice. Unknown (disabled, no member data) is no recovery:
                # its alerts resolve without one.
                if status == "up":
                    await _resolve_alerts(int(service["id"]), RECOVERED_BY, notify=True, sla=False)
                else:
                    await _resolve_alerts(
                        int(service["id"]), UNKNOWN_RESOLVED_BY, notify=False, sla=not service.get("enabled")
                    )
        if status == service.get("status") and not updates and new_level is None:
            continue
        if await db.apply_service_evaluation(int(service["id"]), status, updates, now, alert_level=new_level):
            changed += 1
        service["status"] = status
    sla_alerts = await _evaluate_sla(services, now) if sla else 0
    return {
        "services": len(services),
        "changed": changed,
        "alerts": sent,
        "sla_alerts": sla_alerts,
        "evaluated_at": iso_z(now),
    }


async def service_evaluation_loop() -> None:
    """Background loop: evaluate the services about once a minute while
    monitoring is enabled; their SLA at most every ``SLA_INTERVAL_SECONDS``.
    One app process runs each pass."""
    while True:
        try:
            await asyncio.sleep(EVALUATION_INTERVAL_SECONDS + random.uniform(0, 5))
            if not state.MONITORING_CONFIG.get("enabled"):
                continue
            if not await db.claim_scheduled_run("service_status", EVALUATION_INTERVAL_SECONDS - 10):
                continue
            sla_due = await db.claim_scheduled_run("service_sla", SLA_INTERVAL_SECONDS - 30)
            await evaluate_services(sla=sla_due)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("service evaluation failure: %s", redact_value(type(exc).__name__))


# ── Scope ────────────────────────────────────────────────────────────────────


def _member_hosts(service: dict) -> list[int | None]:
    """The inventory host each member is placed by: its host, or its
    probe's host (None for a probe with none)."""
    out: list[int | None] = []
    for member in service["members"]:
        if member["member_type"] == "probe":
            host = member.get("probe_host_id")
        else:
            host = member.get("host_id")
        out.append(int(host) if host is not None else None)
    return out


def _within(hosts: list[int | None], allowed: frozenset[int] | None) -> bool:
    if allowed is None:
        return True
    return bool(hosts) and all(h is not None and h in allowed for h in hosts)


def service_readable(service: dict, allowed: frozenset[int] | None) -> bool:
    """Whether a caller who reads ``allowed`` hosts (None: every host) may
    read the service: every member placed on a host they read."""
    return _within(_member_hosts(service), allowed)


async def _visible(request: Request, services: list[dict]) -> list[dict]:
    allowed = await readable_host_ids(request)
    return [s for s in services if service_readable(s, allowed)]


async def _require_service(
    request: Request, service_id: int, *, write: bool = False, not_found: str = NOT_FOUND
) -> dict:
    service = await db.get_service(service_id)
    if service is None or not _within(_member_hosts(service), await readable_host_ids(request)):
        raise HTTPException(status_code=404, detail=not_found)
    if write and not _within(_member_hosts(service), await readable_host_ids(request, write=True)):
        raise HTTPException(status_code=403, detail=READ_ONLY_DETAIL)
    return service


async def require_alert_service(request: Request, subject_ref: str, *, not_found: str, write: bool = False) -> None:
    """For an alert about a service (``subject_kind`` ``service``, ref its
    id): 404 ``not_found`` unless the caller reads the service (every
    member on a readable host), 403 on ``write`` unless they change it.
    Nothing is read for an unrestricted caller (``readable_host_ids`` None)."""
    if await readable_host_ids(request) is None:
        return
    ref = str(subject_ref or "")
    if not ref.isdigit():
        raise HTTPException(status_code=404, detail=not_found)
    await _require_service(request, int(ref), write=write, not_found=not_found)


async def _check_members(request: Request, members: list[dict]) -> None:
    """The hosts and probes of new members exist (and are readable), and a
    scoped caller may change each: 400 for an unknown one, 403 for one not
    writable; a scoped caller cannot save a service with no members."""
    readable = await readable_host_ids(request)
    writable = await readable_host_ids(request, write=True)
    host_ids = sorted({int(m["host_id"]) for m in members if m.get("host_id") is not None})
    probe_ids = sorted({int(m["probe_id"]) for m in members if m.get("probe_id") is not None})
    known_hosts = {int(h["id"]) for h in await db.get_hosts_by_ids(host_ids)} if host_ids else set()
    probes_by_id = {int(p["id"]): p for p in await db.list_synthetic_probes()} if probe_ids else {}
    placed: list[int | None] = []
    for index, member in enumerate(members):
        if member.get("host_id") is not None:
            host = int(member["host_id"])
            if host not in known_hosts or (readable is not None and host not in readable):
                raise HTTPException(status_code=400, detail=f"members[{index}]: no such inventory host")
            placed.append(host)
        if member.get("probe_id") is not None:
            probe = probes_by_id.get(int(member["probe_id"]))
            probe_host = probe.get("host_id") if probe else None
            if probe is None or (readable is not None and (probe_host is None or int(probe_host) not in readable)):
                raise HTTPException(status_code=400, detail=f"members[{index}]: no such probe")
            placed.append(int(probe_host) if probe_host is not None else None)
    if writable is None:
        return
    if not members:
        raise HTTPException(status_code=403, detail=WRITE_SCOPE_DETAIL)
    if not all(h is not None and h in writable for h in placed):
        raise HTTPException(status_code=403, detail=READ_ONLY_DETAIL)


def _validated(body: Any, current: dict | None = None) -> dict[str, Any]:
    try:
        return svc.validate_service(body, current)
    except svc.ServiceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _payload_of(service_id: int, days: int = 30) -> dict[str, Any]:
    service = await db.get_service(service_id)
    if service is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    availability = await _availability([service], days, datetime.now(UTC))
    return service_payload(service, availability[int(service["id"])])


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("/api/monitoring/services")
@scoped("list")
async def list_services(request: Request, days: int = Query(default=30, ge=1, le=365)):
    services = await _visible(request, await db.list_services())
    availability = await _availability(services, days, datetime.now(UTC)) if services else {}
    return {"services": [service_payload(s, availability[int(s["id"])]) for s in services]}


@router.get("/api/monitoring/services/{service_id}")
@scoped("service")
async def get_service(request: Request, service_id: int, days: int = Query(default=30, ge=1, le=365)):
    service = await _require_service(request, service_id)
    now = datetime.now(UTC)
    start = now - timedelta(days=days)
    availability = await _availability([service], days, now)
    periods = (await db.get_service_periods([service_id], start)).get(service_id, [])
    history = await db.get_service_history(service_id, 200)
    return {
        **service_payload(service, availability[service_id]),
        "history": [
            {"status": h["status"], "started_at": iso_z(h["started_at"]), "ended_at": iso_z(h.get("ended_at"))}
            for h in history
        ],
        "daily": svc.daily_uptime(periods, start, now),
    }


@router.post("/api/monitoring/services", status_code=201)
@scoped("create")
async def create_service(request: Request, body: Any = Body(default=None)):
    fields = _validated(body)
    if await db.count_services() >= svc.MAX_SERVICES:
        raise HTTPException(status_code=400, detail=f"At most {svc.MAX_SERVICES} services")
    await _check_members(request, fields["members"])
    if await db.service_name_taken(fields["name"]):
        raise HTTPException(status_code=409, detail=f"A service named '{fields['name']}' already exists")
    user = _session_user(request)
    service_id = await db.create_service(fields, created_by=user)
    await evaluate_services(service_ids={service_id})
    await _audit(
        "monitoring",
        "service.created",
        user=user,
        detail=f"service_id={service_id} name='{fields['name']}' members={len(fields['members'])}",
        correlation_id=_corr_id(request),
    )
    return await _payload_of(service_id)


@router.put("/api/monitoring/services/{service_id}")
@scoped("service")
async def update_service(request: Request, service_id: int, body: Any = Body(default=None)):
    current = await _require_service(request, service_id, write=True)
    fields = _validated(body, current)
    if "members" in fields:
        await _check_members(request, fields["members"])
    if "name" in fields and await db.service_name_taken(fields["name"], exclude_id=service_id):
        raise HTTPException(status_code=409, detail=f"A service named '{fields['name']}' already exists")
    await db.update_service(service_id, fields)
    await evaluate_services(service_ids={service_id}, sla="sla" in fields)
    await _audit(
        "monitoring",
        "service.updated",
        user=_session_user(request),
        detail=f"service_id={service_id} fields={','.join(sorted(fields))}",
        correlation_id=_corr_id(request),
    )
    return await _payload_of(service_id)


@router.delete("/api/monitoring/services/{service_id}")
@scoped("service")
async def delete_service(request: Request, service_id: int):
    current = await _require_service(request, service_id, write=True)
    await db.delete_service(service_id)
    await _resolve_alerts(service_id, DELETED_RESOLVED_BY, notify=False)
    await _audit(
        "monitoring",
        "service.deleted",
        user=_session_user(request),
        detail=f"service_id={service_id} name='{current['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@admin_router.post("/api/monitoring/services/evaluate")
async def evaluate_services_now(request: Request):
    result = await evaluate_services(sla=True)
    await _audit(
        "monitoring",
        "service.evaluated",
        user=_session_user(request),
        detail=f"services={result['services']}",
        correlation_id=_corr_id(request),
    )
    return {"services": result["services"], "evaluated_at": result["evaluated_at"]}
