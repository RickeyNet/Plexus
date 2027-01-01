"""Certificate inventory: the API, the scheduler and the alerts
(docs/certificate-monitoring.md).

The rules are ``netcontrol.cert_inventory``; storage is
``routes.db.tls_certificates``.

- Reads (``router``, the ``monitoring`` feature): the certificate list (the
  checked certificates of inventory hosts, the manual entries, and the
  OPNsense certificates and the certificates of BIG-IP virtual servers the
  topology availability tracker follows, read only), one certificate with
  its chain and change history. Object scope
  (model ``tls_certificate``): a certificate follows its inventory host;
  one without a host is for unrestricted callers only.
- Changes (``router``, ``monitoring.write``): "check now" of one host the
  caller may read, and the manual entries (their host must be writable).
- Settings and the per group / per host overrides (``admin_router``):
  admin only.
- ``certificate_scan_loop``: wakes every ``TICK_SECONDS`` while monitoring
  and the certificate checks are enabled, gives new hosts a schedule
  (first check at a random time within one interval), claims the due hosts
  (``claim_due_cert_scans``: one app process checks each) and checks them,
  at most ``concurrency`` at once; every ``MANUAL_EVERY_SECONDS`` it
  evaluates the manual entries.
- Alerts (``deliver_alert``, like the synthetic probes): a certificate with
  a host raises ``monitoring_alerts`` rows on it (honouring its alert
  suppressions) that resolve when the condition clears; one without (a
  manual entry) goes to the notification channels once per condition.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Query, Request

import netcontrol.routes.state as state
from netcontrol import cert_inventory as ci
from netcontrol.integrations.availability import certificate_tier
from netcontrol.object_scope import (
    ScopeModel,
    filter_rows,
    register_model,
    require_host,
    require_new_row,
    require_row,
    scoped,
)
from netcontrol.routes.net_guard import OutboundRequestError
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import deliver_alert
from netcontrol.service_status import iso_z, parse_utc
from netcontrol.sso import CONTROL_CHARS
from netcontrol.synthetic_probes import AlertAction
from netcontrol.telemetry import configure_logging, redact_value

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.tls_certificates")

NOT_FOUND = "Certificate not found"
CERT_MODEL = register_model(
    ScopeModel(
        "tls_certificate",
        {"host": "host_id"},
        not_found=NOT_FOUND,
        description="Certificate inventory (by the inventory host it is on; none: unrestricted callers only)",
    )
)

TICK_SECONDS = 300.0
MANUAL_EVERY_SECONDS = 3600.0
CLAIM_BATCH = 64
# A claimed host whose check did not finish is taken over after this long.
STALE_CLAIM_SECONDS = 3600
NAME_MAX = 120
TEXT_MAX = 500
NOTES_MAX = 2000

_manual_checked_at = float("-inf")


# ── Settings ─────────────────────────────────────────────────────────────────


async def current_settings() -> dict[str, Any]:
    return ci.load_settings(await db.get_auth_setting(ci.SETTINGS_KEY))


def _cooldown_minutes() -> int:
    # Imported here: netcontrol.routes.monitoring is large and imports much.
    from netcontrol.routes.monitoring import _default_cooldown_minutes

    return _default_cooldown_minutes()


# ── What one pass needs ──────────────────────────────────────────────────────


@dataclass
class PassContext:
    """Read once per pass: the overrides, the synthetic probes and the
    OPNsense certificates, for the coverage rules."""

    host_overrides: dict[int, dict] = field(default_factory=dict)
    group_overrides: dict[int, dict] = field(default_factory=dict)
    probes: list[dict] = field(default_factory=list)
    opnsense: dict[int, list[dict]] = field(default_factory=dict)


async def load_context() -> PassContext:
    ctx = PassContext()
    for row in await db.list_cert_scan_overrides():
        if row.get("host_id") is not None:
            ctx.host_overrides[int(row["host_id"])] = row
        elif row.get("group_id") is not None:
            ctx.group_overrides[int(row["group_id"])] = row
    ctx.probes = await db.list_synthetic_probes(enabled_only=True)
    for row in await db.list_topology_entity_states("opnsense", entity_type="certificate"):
        if row.get("host_id") is not None and not row.get("missing"):
            ctx.opnsense.setdefault(int(row["host_id"]), []).append(row)
    return ctx


def covered_by(cert: dict, ctx: PassContext) -> str:
    """What already alerts on this checked certificate's expiry: ``probe
    '<name>'``, ``OPNsense`` or ``""`` (``cert_inventory.probe_covers`` /
    ``opnsense_covers``)."""
    if cert.get("source") != "scan" or cert.get("host_id") is None:
        return ""
    host = {"id": cert["host_id"], "ip_address": cert.get("ip_address"), "hostname": cert.get("hostname")}
    for probe in ctx.probes:
        if ci.probe_covers(probe, host, int(cert.get("port") or 0)):
            return f"probe '{probe.get('name')}'"
    if ci.opnsense_covers(ctx.opnsense.get(int(cert["host_id"]), []), cert):
        return "OPNsense"
    return ""


def _view(row: dict) -> dict:
    """A stored row with its times as aware datetimes."""
    out = dict(row)
    for column in ("not_before", "not_after"):
        out[column] = parse_utc(row.get(column))
    return out


# ── Alerts ───────────────────────────────────────────────────────────────────


async def _deliver(cert: dict, action: AlertAction) -> None:
    host_id = cert.get("host_id")
    await deliver_alert(
        host_id=host_id,
        name=str(cert.get("hostname") or ci.label(cert)),
        alert_type=ci.ALERT_TYPE,
        metric=ci.metric_of(action.kind),
        message=action.message,
        severity=action.severity,
        dedup_key=ci.dedup_key(int(cert["id"]), action.kind),
        value=action.value,
        threshold=action.threshold,
        cooldown_minutes=_cooldown_minutes(),
        hold_acknowledged=True,
    )


async def _resolve(cert: dict, kind: str, reason: str) -> int:
    if cert.get("host_id") is None:
        return 0  # a hostless entry's alerts went to the channels only
    return await db.resolve_monitoring_alerts(ci.dedup_key(int(cert["id"]), kind), f"auto-resolved ({reason})")


async def resolve_all(cert: dict, reason: str) -> int:
    """Resolve every open alert a certificate's ``alert_state`` says it has."""
    alert_state = cert.get("alert_state") or {}
    resolved = 0
    if alert_state.get("expiry"):
        resolved += await _resolve(cert, f"expiry:{alert_state['expiry']}", reason)
    if alert_state.get("weak"):
        resolved += await _resolve(cert, "weak", reason)
    return resolved


async def evaluate(row: dict, settings: dict, ctx: PassContext, now: datetime, *, old: dict | None = None) -> dict:
    """Raise and resolve the alerts of one stored certificate and store its
    new ``alert_state``. ``old``: the row before its certificate was
    replaced (the change event). Returns the new state."""
    cert = _view(row)
    alert_state, actions = ci.evaluate_alerts(cert, now, settings, covered=bool(covered_by(cert, ctx)))
    if old is not None:
        change = ci.change_action(cert, {**old, "not_after": parse_utc(old.get("not_after"))}, settings)
        if change is not None:
            actions.append(change)
    for action in actions:
        try:
            if action.action == "resolve":
                await _resolve(cert, action.kind, "certificate renewed or finding cleared")
                continue
            host_id = cert.get("host_id")
            if host_id is not None and await db.is_alert_suppressed(
                int(host_id), ci.metric_of(action.kind), cert.get("group_id")
            ):
                # Not raised, so not marked raised: raised once the
                # suppression ends while the condition holds.
                if action.kind.startswith("expiry:"):
                    alert_state["expiry"] = ""
                elif action.kind == "weak":
                    alert_state["weak"] = False
                continue
            await _deliver(cert, action)
        except Exception as exc:  # noqa: BLE001 - one failed alert must not stop the others
            LOGGER.warning(
                "certificate %s: %s alert not delivered: %s", cert["id"], action.kind, redact_value(type(exc).__name__)
            )
    if alert_state != (row.get("alert_state") or {}):
        await db.set_tls_certificate_alert_state(int(row["id"]), alert_state)
    return alert_state


# ── Checking a host ──────────────────────────────────────────────────────────


def _next_due(now: datetime, settings: dict) -> datetime:
    interval = int(settings["interval_hours"]) * 3600
    spread = interval * ci.JITTER_FRACTION
    return now + timedelta(seconds=interval + random.uniform(-spread, spread))  # nosec B311 - spreading, not security


async def scan_host(host: dict, settings: dict, ctx: PassContext, *, now: datetime | None = None) -> dict[str, Any]:
    """Check the ports of one inventory host (``plan_host_scan``), store
    what was read, drop the certificates of ports no longer checked and
    evaluate the alerts. Returns ``{"host_id", "skipped", "ports": [{"port",
    "status", "detail"}]}``; never contacts a skipped host."""
    now = now or datetime.now(UTC)
    host_id = int(host["id"])
    group_id = host.get("group_id")
    ports, skipped = ci.plan_host_scan(
        host,
        settings,
        ctx.host_overrides.get(host_id),
        ctx.group_overrides.get(int(group_id)) if group_id is not None else None,
    )
    addresses: list[str] = []
    if not skipped:
        try:
            addresses = await ci.guard_address(str(host["ip_address"]).strip())
        except OutboundRequestError as exc:
            skipped, ports = ci.outbound_refusal(exc), []
    for gone in await db.delete_scanned_certificates_except(host_id, ports):
        await resolve_all({**gone, "host_id": host_id}, "port no longer checked")
    if skipped:
        return {"host_id": host_id, "skipped": skipped, "ports": []}
    results: list[dict[str, Any]] = []
    sni = ci.server_name(host)
    for port in ports:
        found = await ci.read_port(addresses, port, sni=sni, timeout_s=float(settings["timeout_seconds"]))
        record = None
        if found["status"] == "ok":
            record = ci.certificate_record(found["chain"], trusted=found["trusted"], names=ci.match_names(host))
            if record is None:
                found = ci.none_result("the certificate cannot be parsed")
        if record is not None:
            cert_id, old = await db.upsert_scanned_certificate(host_id, port, record, now)
        else:
            missing = await db.mark_certificate_missing(host_id, port, str(found["detail"]), now)
            if missing is None:
                results.append({"port": port, "status": "none", "detail": found["detail"]})
                continue
            cert_id, old = missing, None
        row = await db.get_tls_certificate(cert_id)
        if row is not None:
            await evaluate(row, settings, ctx, now, old=old)
        results.append({"port": port, "status": "ok" if record is not None else "missing", "detail": found["detail"]})
    return {"host_id": host_id, "skipped": "", "ports": results}


def _result_text(result: dict) -> str:
    if result.get("skipped"):
        return f"skipped: {result['skipped']}"
    read = sum(1 for p in result["ports"] if p["status"] == "ok")
    return f"{read} of {len(result['ports'])} ports served a certificate"


async def check_host_and_record(host: dict, settings: dict, ctx: PassContext) -> dict[str, Any]:
    """``scan_host`` and its schedule row (next due one interval later)."""
    now = datetime.now(UTC)
    try:
        result = await scan_host(host, settings, ctx, now=now)
    except Exception as exc:  # noqa: BLE001 - a failed host never stops the pass
        LOGGER.warning("certificate check of host %s failed: %s", host.get("id"), redact_value(type(exc).__name__))
        result = {"host_id": int(host["id"]), "skipped": "check failed", "ports": []}
    await db.finish_cert_scan(int(host["id"]), now, _next_due(now, settings), _result_text(result))
    return result


async def run_due_scans(settings: dict) -> int:
    """One pass: schedule new hosts, claim the due ones and check them, at
    most ``concurrency`` at once. Returns how many hosts were checked."""
    now = datetime.now(UTC)
    await db.ensure_cert_scan_state(int(settings["interval_hours"]) * 3600, now)
    ids = await db.claim_due_cert_scans(now, STALE_CLAIM_SECONDS, CLAIM_BATCH)
    if not ids:
        return 0
    ctx = await load_context()
    gate = asyncio.Semaphore(int(settings["concurrency"]))

    async def one(host_id: int) -> None:
        async with gate:
            host = await db.get_host(host_id)
            if host is not None:
                await check_host_and_record(host, settings, ctx)

    await asyncio.gather(*(one(h) for h in ids))
    return len(ids)


async def evaluate_manual(settings: dict, now: datetime | None = None) -> int:
    """Evaluate the expiry of the manual entries (no check reads them)."""
    now = now or datetime.now(UTC)
    ctx = PassContext()
    count = 0
    for row in await db.list_tls_certificates():
        if row.get("source") == "manual":
            await evaluate(row, settings, ctx, now)
            count += 1
    return count


async def certificate_scan_loop() -> None:
    """Background loop: check the due hosts while monitoring and the
    certificate checks are enabled, and the manual entries every hour."""
    global _manual_checked_at
    while True:
        try:
            await asyncio.sleep(TICK_SECONDS + random.uniform(0, 30))  # nosec B311 - spreading, not security
            if not state.MONITORING_CONFIG.get("enabled"):
                continue
            settings = await current_settings()
            if not settings["enabled"]:
                continue
            await run_due_scans(settings)
            if time.monotonic() - _manual_checked_at >= MANUAL_EVERY_SECONDS:
                _manual_checked_at = time.monotonic()
                await evaluate_manual(settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("certificate scan loop failure: %s", redact_value(type(exc).__name__))
            await asyncio.sleep(60)


# ── Payloads ─────────────────────────────────────────────────────────────────


def cert_payload(row: dict, settings: dict, ctx: PassContext, now: datetime) -> dict[str, Any]:
    cert = _view(row)
    not_after = cert.get("not_after")
    served = cert.get("status") != "missing"
    tier = ci.expiry_tier(not_after, now, settings) if served else "unknown"
    return {
        "key": f"{row['source']}:{row['id']}",
        "id": int(row["id"]),
        "source": row["source"],
        "host_id": row.get("host_id"),
        "hostname": row.get("hostname"),
        "ip_address": row.get("ip_address"),
        "port": row.get("port"),
        "name": row.get("name") or "",
        "location": row.get("location") or "",
        "notes": row.get("notes") or "",
        "status": row.get("status") or "",
        "detail": row.get("detail") or "",
        "subject": row.get("subject") or "",
        "common_name": row.get("common_name") or "",
        "issuer": row.get("issuer") or "",
        "issuer_common_name": row.get("issuer_common_name") or "",
        "sans": row.get("sans") or [],
        "serial": row.get("serial") or "",
        "signature_algorithm": row.get("signature_algorithm") or "",
        "signature_hash": row.get("signature_hash") or "",
        "key_type": row.get("key_type") or "",
        "key_bits": row.get("key_bits"),
        "not_before": iso_z(cert.get("not_before")),
        "not_after": iso_z(not_after),
        "days_left": ci.days_left(not_after, now),
        "tier": tier,
        "fingerprint_sha256": row.get("fingerprint_sha256") or "",
        "trusted": row.get("trusted"),
        "self_signed": bool(row.get("self_signed")),
        "name_matches": row.get("name_matches"),
        "weak": ci.weak_findings(row) if row["source"] == "scan" else [],
        "covered_by": covered_by(cert, ctx),
        "first_seen_at": iso_z(row.get("first_seen_at")),
        "last_seen_at": iso_z(row.get("last_seen_at")),
        "last_checked_at": iso_z(row.get("last_checked_at")),
        "changed_at": iso_z(row.get("changed_at")),
        "created_by": row.get("created_by") or "",
        "read_only": False,
    }


def _tracked_location(provider: str, kind: str, meta: dict) -> str:
    if provider == "bigip":
        users = [str(user) for user in meta.get("used_by") or [] if user]
        return f"BIG-IP virtual server {', '.join(users)}".strip()
    return "OPNsense trust store" + (" (CA)" if kind == "authority" else "")


def tracked_payload(row: dict, now: datetime) -> dict[str, Any]:
    """A certificate a source's collection tracks (a topology
    ``certificate`` entity of an OPNsense firewall or a BIG-IP, by the
    row's ``provider``; OPNsense without one), listed read only; its tier
    uses the tracker's own fixed thresholds, which its alerts follow."""
    meta = row.get("meta") or {}
    provider = str(row.get("provider") or "opnsense")
    valid_to = parse_utc(meta.get("valid_to"))
    tier = certificate_tier(valid_to.timestamp() if valid_to else None, now.timestamp())
    kind = str(meta.get("kind") or "certificate")
    return {
        "key": f"{provider}:{row['org_ref']}:{row['entity_id']}",
        "id": None,
        "source": provider,
        "host_id": row.get("host_id"),
        "hostname": None,
        "ip_address": None,
        "port": None,
        "name": row.get("name") or "",
        "location": _tracked_location(provider, kind, meta),
        "notes": "",
        "status": "tracked",
        "detail": "",
        "subject": "",
        "common_name": str(meta.get("common_name") or ""),
        "issuer": str(meta.get("issuer") or ""),
        "issuer_common_name": str(meta.get("issuer") or ""),
        "sans": [],
        "serial": "",
        "signature_algorithm": "",
        "signature_hash": "",
        "key_type": "",
        "key_bits": None,
        "not_before": None,
        "not_after": iso_z(valid_to),
        "days_left": ci.days_left(valid_to, now),
        "tier": tier,
        "fingerprint_sha256": "",
        "trusted": None,
        "self_signed": False,
        "name_matches": None,
        "weak": [],
        "covered_by": "",
        "first_seen_at": iso_z(row.get("first_seen")),
        "last_seen_at": iso_z(row.get("last_seen")),
        "last_checked_at": iso_z(row.get("last_seen")),
        "changed_at": None,
        "created_by": "",
        "read_only": True,
    }


def sort_key(item: dict) -> tuple:
    days = item.get("days_left")
    return (days is None, days if days is not None else 0, str(item.get("hostname") or item.get("name") or ""))


# ── Validation of manual entries ─────────────────────────────────────────────


def _text(name: str, value: Any, max_len: int, *, required: bool = False, multiline: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{name} must be text")
    value = value.strip()
    if required and not value:
        raise HTTPException(status_code=400, detail=f"{name} is required")
    if len(value) > max_len:
        raise HTTPException(status_code=400, detail=f"{name} must be at most {max_len} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise HTTPException(status_code=400, detail=f"{name} must not contain control characters")
    # Names reach alert text, where a line break would start a line of its own.
    if not multiline and CONTROL_CHARS.search(value):
        raise HTTPException(status_code=400, detail=f"{name} must be one line without control characters")
    return value


def validate_manual(body: Any) -> dict[str, Any]:
    """The fields of a manual entry: ``name`` and ``not_after`` (an ISO
    date or time) required; ``host_id``, ``location``, ``notes``,
    ``common_name``, ``issuer`` optional."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="The body must be a JSON object")
    allowed = {"name", "host_id", "not_after", "location", "notes", "common_name", "issuer"}
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown fields: {', '.join(unknown)}")
    host_id = body.get("host_id")
    if host_id is not None and (isinstance(host_id, bool) or not isinstance(host_id, int) or host_id <= 0):
        raise HTTPException(status_code=400, detail="host_id must be an inventory host id or null")
    not_after = parse_utc(body.get("not_after")) if isinstance(body.get("not_after"), str) else None
    if not_after is None:
        raise HTTPException(status_code=400, detail="not_after must be a date such as 2027-06-30")
    return {
        "name": _text("name", body.get("name"), NAME_MAX, required=True),
        "host_id": host_id,
        "not_after": not_after,
        "location": _text("location", body.get("location"), TEXT_MAX),
        "notes": _text("notes", body.get("notes"), NOTES_MAX, multiline=True),
        "common_name": _text("common_name", body.get("common_name"), TEXT_MAX),
        "issuer": _text("issuer", body.get("issuer"), TEXT_MAX),
    }


async def _require_cert(request: Request, cert_id: int, *, write: bool = False) -> dict:
    return await require_row(
        request, CERT_MODEL.name, await db.get_tls_certificate(cert_id), write=write, not_found=NOT_FOUND
    )


# ── Reads ────────────────────────────────────────────────────────────────────


@router.get("/api/monitoring/certificates")
@scoped("list")
async def list_certificates(request: Request, host_id: int | None = Query(default=None, ge=1)):
    """Every certificate the caller may see, soonest end first; ``host_id``
    keeps one host's."""
    settings = await current_settings()
    ctx = await load_context()
    now = datetime.now(UTC)
    rows = await filter_rows(CERT_MODEL.name, await db.list_tls_certificates(host_id), request)
    items = [cert_payload(r, settings, ctx, now) for r in rows]
    tracked = [r for rows_ in ctx.opnsense.values() for r in rows_]
    if host_id is None:
        tracked += [
            r
            for r in await db.list_topology_entity_states("opnsense", entity_type="certificate")
            if r.get("host_id") is None and not r.get("missing")
        ]
    tracked.extend(
        r for r in await db.list_topology_entity_states("bigip", entity_type="certificate") if not r.get("missing")
    )
    if host_id is not None:
        tracked = [r for r in tracked if int(r.get("host_id") or 0) == host_id]
    visible = await filter_rows(CERT_MODEL.name, tracked, request)
    items += [tracked_payload(r, now) for r in visible]
    items.sort(key=sort_key)
    return {
        "certificates": items,
        "warning_days": settings["warning_days"],
        "critical_days": settings["critical_days"],
        "enabled": settings["enabled"],
    }


@router.get("/api/monitoring/certificates/{cert_id}")
@scoped("row")
async def get_certificate(request: Request, cert_id: int):
    """One certificate with its chain, its change history and, for a
    checked one, its host's schedule."""
    row = await _require_cert(request, cert_id)
    settings = await current_settings()
    payload = cert_payload(row, settings, await load_context(), datetime.now(UTC))
    payload["chain"] = row.get("chain") or []
    payload["changes"] = [
        {
            "changed_at": iso_z(c.get("changed_at")),
            "old_fingerprint": c.get("old_fingerprint") or "",
            "new_fingerprint": c.get("new_fingerprint") or "",
            "old_not_after": iso_z(c.get("old_not_after")),
            "new_not_after": iso_z(c.get("new_not_after")),
            "old_issuer": c.get("old_issuer") or "",
            "new_issuer": c.get("new_issuer") or "",
        }
        for c in await db.list_tls_certificate_changes(cert_id)
    ]
    schedule = await db.get_cert_scan_state(int(row["host_id"])) if row.get("host_id") is not None else None
    payload["schedule"] = (
        {
            "next_scan_at": iso_z(schedule.get("next_scan_at")),
            "last_scan_at": iso_z(schedule.get("last_scan_at")),
            "last_result": schedule.get("last_result") or "",
        }
        if schedule
        else None
    )
    return payload


# ── Changes (monitoring.write) ───────────────────────────────────────────────


@router.post("/api/monitoring/certificates/hosts/{host_id}/check")
@scoped("host")
async def check_host_now(request: Request, host_id: int):
    """Check the certificates of one host now (its schedule moves one
    interval on). The checks of the host's plan apply: a host that is opted
    out or whose address awaits confirmation is not contacted (``skipped``)."""
    host = await require_host(request, host_id)
    settings = await current_settings()
    result = await check_host_and_record(host, settings, await load_context())
    await _audit(
        "monitoring",
        "certificate.checked",
        user=_session_user(request),
        detail=f"host_id={host_id} {_result_text(result)}",
        correlation_id=_corr_id(request),
    )
    return result


@router.post("/api/monitoring/certificates", status_code=201)
@scoped("create")
async def create_manual(request: Request, body: Any = Body(default=None)):
    fields = validate_manual(body)
    if fields["host_id"] is not None and not await db.get_host(int(fields["host_id"])):
        raise HTTPException(status_code=400, detail="host_id: no such inventory host")
    await require_new_row(request, CERT_MODEL.name, {"host_id": fields["host_id"]})
    user = _session_user(request)
    cert_id = await db.create_manual_certificate(fields, created_by=user)
    row = await db.get_tls_certificate(cert_id)
    assert row is not None
    settings = await current_settings()
    now = datetime.now(UTC)
    await evaluate(row, settings, PassContext(), now)
    await _audit(
        "monitoring",
        "certificate.created",
        user=user,
        detail=f"certificate_id={cert_id} name='{fields['name']}'",
        correlation_id=_corr_id(request),
    )
    return cert_payload(await db.get_tls_certificate(cert_id) or row, settings, PassContext(), now)


@router.put("/api/monitoring/certificates/{cert_id}")
@scoped("row")
async def update_manual(request: Request, cert_id: int, body: Any = Body(default=None)):
    current = await _require_cert(request, cert_id, write=True)
    if current["source"] != "manual":
        raise HTTPException(status_code=409, detail="Only a manual entry can be changed; a checked one is read")
    fields = validate_manual(body)
    if fields["host_id"] is not None and not await db.get_host(int(fields["host_id"])):
        raise HTTPException(status_code=400, detail="host_id: no such inventory host")
    if fields["host_id"] != current.get("host_id"):
        await require_new_row(request, CERT_MODEL.name, {"host_id": fields["host_id"]})
        await resolve_all(current, "entry moved")
        await db.set_tls_certificate_alert_state(cert_id, {})
    await db.update_manual_certificate(cert_id, fields)
    settings = await current_settings()
    now = datetime.now(UTC)
    row = await db.get_tls_certificate(cert_id)
    assert row is not None
    await evaluate(row, settings, PassContext(), now)
    await _audit(
        "monitoring",
        "certificate.updated",
        user=_session_user(request),
        detail=f"certificate_id={cert_id} name='{fields['name']}'",
        correlation_id=_corr_id(request),
    )
    return cert_payload(await db.get_tls_certificate(cert_id) or row, settings, PassContext(), now)


@router.delete("/api/monitoring/certificates/{cert_id}")
@scoped("row")
async def delete_certificate(request: Request, cert_id: int):
    """Delete an entry and resolve its alerts. A checked certificate comes
    back at its host's next check while the port serves it."""
    current = await _require_cert(request, cert_id, write=True)
    resolved = await resolve_all(current, "certificate deleted")
    await db.delete_tls_certificate(cert_id)
    await _audit(
        "monitoring",
        "certificate.deleted",
        user=_session_user(request),
        detail=f"certificate_id={cert_id} source={current['source']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


# ── Settings and overrides (admin) ───────────────────────────────────────────


@admin_router.get("/api/admin/monitoring/certificates/settings")
async def get_settings():
    return await current_settings()


@admin_router.put("/api/admin/monitoring/certificates/settings")
async def put_settings(request: Request, body: Any = Body(default=None)):
    try:
        settings = ci.validate_settings(body, await current_settings())
    except ci.CertSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await db.set_auth_setting(ci.SETTINGS_KEY, settings)
    await _audit(
        "monitoring",
        "certificate.settings_updated",
        user=_session_user(request),
        detail=f"enabled={settings['enabled']} ports={settings['ports']} interval={settings['interval_hours']}h",
        correlation_id=_corr_id(request),
    )
    return settings


def _override_payload(row: dict) -> dict[str, Any]:
    return {
        "scope": "host" if row.get("host_id") is not None else "group",
        "host_id": row.get("host_id"),
        "group_id": row.get("group_id"),
        "name": row.get("hostname") if row.get("host_id") is not None else row.get("group_name"),
        "enabled": row.get("enabled"),
        "ports": row.get("ports") or [],
        "updated_by": row.get("updated_by") or "",
        "updated_at": iso_z(row.get("updated_at")),
    }


@admin_router.get("/api/admin/monitoring/certificates/overrides")
async def list_overrides():
    return {"overrides": [_override_payload(r) for r in await db.list_cert_scan_overrides()]}


@admin_router.put("/api/admin/monitoring/certificates/overrides/{scope}/{ref_id}")
async def put_override(request: Request, scope: str, ref_id: int, body: Any = Body(default=None)):
    """Set the override of one host or inventory group (``scope`` ``host``
    or ``group``); ``enabled`` null and no ports removes it."""
    if scope not in ("host", "group"):
        raise HTTPException(status_code=404, detail="Unknown override scope")
    try:
        fields = ci.validate_override(body)
    except ci.CertSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if scope == "host" and not await db.get_host(ref_id):
        raise HTTPException(status_code=404, detail="Host not found")
    if scope == "group" and not await db.get_group(ref_id):
        raise HTTPException(status_code=404, detail="Group not found")
    await db.set_cert_scan_override(
        host_id=ref_id if scope == "host" else None,
        group_id=ref_id if scope == "group" else None,
        enabled=fields["enabled"],
        ports=fields["ports"],
        user=_session_user(request),
    )
    await _audit(
        "monitoring",
        "certificate.override_updated",
        user=_session_user(request),
        detail=f"{scope}_id={ref_id} enabled={fields['enabled']} ports={fields['ports']}",
        correlation_id=_corr_id(request),
    )
    return await list_overrides()
