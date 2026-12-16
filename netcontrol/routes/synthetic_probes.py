"""Synthetic probes: the API, the scheduler and the alerts
(docs/service-monitoring.md).

What a probe is and what one check does is ``netcontrol.synthetic_probes``;
storage is ``routes.db.synthetic_probes``.

- Reads (``router``, the ``monitoring`` feature): the probe list and the
  checks of one probe. Object scope (model ``synthetic_probe``): a probe
  with a ``host_id`` follows that host; one without is visible to
  unrestricted callers only.
- Changes, tests and on-demand runs (``admin_router``): admin only. A probe
  makes the server send traffic to an address an operator chose, and every
  target (and DNS server) goes through the outbound address guard when it
  is saved and at every check.
- ``probe_scheduler_loop``: wakes every ``TICK_SECONDS`` while monitoring is
  enabled, claims the probes that are due (``claim_due_synthetic_probes``:
  one app process runs each check, also with several processes) and runs
  each in a task of its own, at most ``CONCURRENCY`` at once, each bounded
  by the probe's timeout; the tick never waits for a check.
- Credentials (``app`` probes): the body's ``credential`` is write-only
  (left out or null keeps the stored one, ``""`` clears it), stored
  encrypted, and the payload says only ``has_credential``. A stored one is
  not reused when the address (scheme, host, port), the application or the
  TLS verification (turned off) changes unless the request sends it again
  (``secret_fields.refuse_secret_reuse``). A test may name ``probe_id`` to
  use that probe's stored credential under the same rule.
- Remote pollers (``poller_id``, docs/remote-pollers.md): a probe may run
  from a remote poller's site. The scheduler leaves it to the poller (or,
  while the poller is failed, to its failover: central, a backup poller or
  nobody); the poller's checks reach ``record_check`` through the poller
  API and are stored and alerted on as central checks. An ``app`` probe's
  stored credential is not reused when the probe moves to another poller
  (or back) unless the request sends it again. **Test** always runs here;
  **Run now** of a probe a poller runs answers 409.
- Application facts: a check of an ``app`` probe that read a different
  version than the one before refreshes the software tracker
  (``software.refresh_after_collection``).
- Alerts (``deliver_alert``): a probe raises ``monitoring_alerts`` rows
  whose subject is the probe (``subject_kind`` ``probe``), on its host when
  it has one (honouring that host's alert suppressions), else with no host
  (listed for unrestricted callers only, as the probe is). They resolve
  when the condition clears, which sends a recovery notice.
"""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Query, Request

import netcontrol.routes.state as state
from netcontrol import remote_pollers, synthetic_probes as probes
from netcontrol.integrations import apps
from netcontrol.object_scope import ScopeModel, filter_rows, register_model, require_row, scoped
from netcontrol.routes.net_guard import OutboundRequestError
from netcontrol.routes.outbound_http import guard_host, guard_url
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import deliver_alert
from netcontrol.secret_fields import compared_tls_verify, refuse_secret_reuse, url_origin
from netcontrol.service_status import iso_z, parse_utc
from netcontrol.telemetry import configure_logging, redact_value
from netcontrol.trace_source import trace_sources

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.synthetic_probes")

NOT_FOUND = "Probe not found"
PROBE_MODEL = register_model(
    ScopeModel(
        "synthetic_probe",
        {"host": "host_id"},
        not_found=NOT_FOUND,
        description="Synthetic probes (by the inventory host they belong to; none: unrestricted callers only)",
    )
)

TICK_SECONDS = 5.0
CONCURRENCY = 20
RESULTS_LIMIT = 2000

# The checks running now (a reference keeps each task alive).
_RUNNING: set[asyncio.Task] = set()


def probe_payload(row: dict) -> dict[str, Any]:
    """A stored probe as the API returns it."""
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "probe_type": row["probe_type"],
        "target": row["target"],
        "port": row.get("port"),
        "host_id": row.get("host_id"),
        "hostname": row.get("hostname") if row.get("host_id") is not None else None,
        "enabled": bool(row.get("enabled")),
        "interval_seconds": int(row["interval_seconds"]),
        "timeout_seconds": int(row["timeout_seconds"]),
        "failures_to_alert": int(row["failures_to_alert"]),
        "severity": row["severity"],
        "latency_warn_ms": row.get("latency_warn_ms"),
        "options": row.get("options") or {},
        "status": row.get("status") or "unknown",
        "status_since": iso_z(row.get("status_since")),
        "last_checked_at": iso_z(row.get("last_checked_at")),
        "last_latency_ms": row.get("last_latency_ms"),
        "last_packet_loss_pct": row.get("last_packet_loss_pct"),
        "last_detail": row.get("last_detail") or "",
        "consecutive_failures": int(row.get("consecutive_failures") or 0),
        "cert_expires_at": iso_z(row.get("cert_expires_at")),
        # ``app`` probes: whether a credential is stored (never the value)
        # and what the application reported at the last check that read it.
        "has_credential": bool(row.get("credential_enc")),
        # The remote poller that runs it (None: this server).
        "poller_id": row.get("poller_id"),
        "poller_name": row.get("poller_name") if row.get("poller_id") is not None else None,
        "app": row.get("app") if row.get("probe_type") == "app" else None,
        "created_by": row.get("created_by") or "",
        "created_at": iso_z(row.get("created_at")),
        "updated_at": iso_z(row.get("updated_at")),
    }


def result_payload(result: dict) -> dict[str, Any]:
    payload = {
        "status": result["status"],
        "latency_ms": result.get("latency_ms"),
        "packet_loss_pct": result.get("packet_loss_pct"),
        "detail": result.get("detail") or "",
        "cert_expires_at": iso_z(result.get("cert_expires_at")),
    }
    if "app" in result:
        payload["app"] = result["app"]
    return payload


def _icmp_privileged() -> bool:
    return bool(state.MONITORING_CONFIG.get("icmp_privileged", False))


def _cooldown_minutes() -> int:
    # Imported here: netcontrol.routes.monitoring is large and imports much.
    from netcontrol.routes.monitoring import _default_cooldown_minutes

    return _default_cooldown_minutes()


# ── Alerts ───────────────────────────────────────────────────────────────────


async def _suppressed(probe: dict, metric: str) -> bool:
    """Whether an alert suppression covers this metric on the probe's host
    (the poll's rule: the host, its inventory group or every host)."""
    host_id = probe.get("host_id")
    if host_id is None:
        return False
    return await db.is_alert_suppressed(int(host_id), metric, probe.get("host_group_id"))


async def resolve_probe_alerts(probe: dict, kinds: tuple[str, ...] = probes.ALERT_KINDS, reason: str = "") -> int:
    """Resolve the open alerts of a probe (with or without a host)."""
    resolved = 0
    for kind in kinds:
        resolved += await db.resolve_monitoring_alerts(
            probes.dedup_key(int(probe["id"]), kind), f"auto-resolved{f' ({reason})' if reason else ''}"
        )
    return resolved


async def _deliver(probe: dict, action: probes.AlertAction) -> None:
    host_id = probe.get("host_id")
    await deliver_alert(
        host_id=host_id,
        name=str(probe.get("hostname") or probe.get("name") or "") if host_id else str(probe.get("name") or ""),
        alert_type=probes.ALERT_TYPE,
        metric=probes.METRICS[action.kind],
        message=action.message,
        severity=action.severity,
        dedup_key=probes.dedup_key(int(probe["id"]), action.kind),
        value=action.value,
        threshold=action.threshold,
        cooldown_minutes=_cooldown_minutes(),
        hold_acknowledged=True,
        subject_kind="probe",
        subject_ref=str(int(probe["id"])),
        subject_name=str(probe.get("name") or ""),
    )


async def run_probe(probe: dict, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Run one check of a stored probe here and record it (``record_check``).
    Returns the check result (None when the probe was deleted meanwhile)."""
    result = await probes.run_check(probe, icmp_privileged=_icmp_privileged())
    return await record_check(probe, result, now or datetime.now(UTC))


async def record_check(probe: dict, result: dict[str, Any], checked_at: datetime) -> dict[str, Any] | None:
    """Store one check result of a stored probe (run here, or by a remote
    poller): the result, the day's rollup and the new state in one
    transaction, then raise and resolve its alerts. Returns the result
    (None when the probe was deleted meanwhile)."""
    stored_state = {**probe, "cert_expires_at": parse_utc(probe.get("cert_expires_at"))}
    new_state, actions = probes.evaluate_check(stored_state, result, checked_at)
    kept: list[probes.AlertAction] = []
    for action in actions:
        if action.action == "raise" and await _suppressed(probe, probes.METRICS[action.kind]):
            # Not raised, so not marked raised: it is raised when the
            # suppression ends while the condition holds.
            new_state[f"alert_{action.kind}"] = False
            continue
        kept.append(action)
    if not await db.record_synthetic_probe_check(int(probe["id"]), result, new_state, checked_at):
        return None
    if result.get("app") is not None and _versions(result["app"]) != _versions(probe.get("app")):
        await _refresh_software()
    for action in kept:
        try:
            if action.action == "raise":
                await _deliver(probe, action)
            else:
                await db.resolve_monitoring_alerts(
                    probes.dedup_key(int(probe["id"]), action.kind), "auto-resolved (probe recovered)"
                )
        except Exception as exc:  # noqa: BLE001 - one failed alert must not stop the others
            LOGGER.warning(
                "probe %s: %s alert not delivered: %s", probe["id"], action.kind, redact_value(type(exc).__name__)
            )
    return result


def _versions(facts: Any) -> list[tuple[str, str, str]]:
    """The installed and latest version of each component an application
    reported (what the software tracker shows of it)."""
    if not isinstance(facts, dict):
        return []
    return sorted(
        (str(c.get("key") or ""), str(c.get("installed") or ""), str(c.get("latest") or ""))
        for c in facts.get("components") or []
        if isinstance(c, dict)
    )


async def _refresh_software() -> None:
    # Imported here: the software tracker imports much; it never raises.
    from netcontrol.routes.software import refresh_after_collection

    await refresh_after_collection()


# ── Scheduler ────────────────────────────────────────────────────────────────


async def _run_scheduled(probe: dict) -> None:
    try:
        await run_probe(probe)
    except Exception as exc:  # noqa: BLE001 - a failed check never stops the scheduler
        LOGGER.warning("probe %s: check failed: %s", probe.get("id"), type(exc).__name__)


async def run_due_probes() -> list[asyncio.Task]:
    """Claim the due probes there is room for (``CONCURRENCY`` checks at
    once) and start a task for each. Returns the tasks started; the caller
    does not wait for them."""
    free = CONCURRENCY - len(_RUNNING)
    if free <= 0:
        return []
    started: list[asyncio.Task] = []
    skips = await remote_pollers.central_check_skips()
    for probe in await db.claim_due_synthetic_probes(limit=free, exclude_poller_ids=skips):
        task = asyncio.create_task(_run_scheduled(probe), name=f"probe-{probe['id']}")
        _RUNNING.add(task)
        task.add_done_callback(_RUNNING.discard)
        started.append(task)
    return started


async def probe_scheduler_loop() -> None:
    """Background loop: run the due probes while monitoring is enabled."""
    while True:
        try:
            await asyncio.sleep(TICK_SECONDS + random.uniform(0, 0.5))
            if state.MONITORING_CONFIG.get("enabled"):
                await run_due_probes()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("probe scheduler failure: %s", redact_value(type(exc).__name__))
            await asyncio.sleep(30)


# ── Validation helpers ───────────────────────────────────────────────────────


def _validated(body: Any, current: dict | None = None) -> dict[str, Any]:
    try:
        return probes.validate_probe(body, current)
    except probes.ProbeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _check_target(fields: dict) -> None:
    """400 when the outbound address guard refuses the target (or the DNS
    server of a DNS probe). A probe a remote poller runs is checked at its
    site, by the poller's guard, at every check."""
    if fields.get("poller_id") is not None:
        return
    try:
        if fields["probe_type"] in ("http", "app"):
            await guard_url(fields["target"])
        elif fields["probe_type"] == "dns":
            server = str((fields.get("options") or {}).get("server") or "")
            if server:
                await guard_host(server)
        else:
            await guard_host(fields["target"])
    except OutboundRequestError as exc:
        raise HTTPException(status_code=400, detail=f"Refused by the outbound address guard: {exc}") from exc


def _destination(fields: dict | None) -> dict[str, Any] | None:
    """Where an ``app`` probe sends its credential (for the reuse rule)."""
    if fields is None or fields.get("probe_type") != "app":
        return None
    options = fields.get("options") or {}
    return {
        "address": url_origin(fields.get("target")),
        "application": str(options.get("app") or ""),
        "TLS verification": bool(options.get("verify_tls", True)),
        # Where the check runs: a remote poller receives the credential.
        "poller": fields.get("poller_id"),
    }


def _credential(fields: dict, body: Any, current: dict | None) -> str | None:
    """The clear credential the probe in ``fields`` is to use: the body's
    ``credential`` (``""``: none), else the stored one of ``current`` when
    the reuse rule allows it, else ``""``. ``None`` for a probe that is not
    an ``app`` probe. 400 for an invalid or refused credential, or a
    missing required one."""
    if fields["probe_type"] != "app":
        return None
    sent = body.get("credential") if isinstance(body, dict) else None
    old, new = _destination(current), _destination(fields)
    stored = bool(current and current.get("credential_enc")) and old is not None
    try:
        if old is not None and new is not None:
            new = {**new, "TLS verification": compared_tls_verify(old["TLS verification"], new["TLS verification"])}
            refuse_secret_reuse(
                old,
                new,
                ("address", "application", "TLS verification", "poller"),
                stored=["credential"] if stored else [],
                resent=["credential"] if sent is not None else [],
            )
        if sent is not None:
            credential = probes.validate_credential(sent)
        elif stored and current is not None:
            credential = probes.probe_credential(current)
        else:
            credential = ""
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    app = apps.get_app((fields.get("options") or {}).get("app"))
    if app is not None and app.credential_required and not credential:
        raise HTTPException(status_code=400, detail=f"credential: {app.label} needs a {app.credential_label.lower()}")
    return credential


def _sealed(credential: str | None) -> str:
    if not credential:
        return ""
    from routes.crypto import encrypt

    return encrypt(credential)


async def _with_poller(fields: dict, body: Any, current: dict | None = None) -> dict:
    """``fields`` with ``poller_id`` (400 for an unknown poller)."""
    try:
        return {**fields, "poller_id": await remote_pollers.checked_poller_id(body, current)}
    except remote_pollers.PollerFieldError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _check_host(fields: dict) -> None:
    host_id = fields.get("host_id")
    if host_id is not None and not await db.get_host(int(host_id)):
        raise HTTPException(status_code=400, detail="host_id: no such inventory host")


def _stored_credential(current: dict) -> str:
    try:
        return probes.probe_credential(current) if current.get("probe_type") == "app" else ""
    except RuntimeError:
        return ""


async def _check_name(name: str, exclude_id: int | None = None) -> None:
    if await db.synthetic_probe_name_taken(name, exclude_id):
        raise HTTPException(status_code=409, detail=f"A probe named '{name}' already exists")


async def _require_probe(request: Request, probe_id: int) -> dict:
    return await require_row(request, PROBE_MODEL.name, await db.get_synthetic_probe(probe_id), not_found=NOT_FOUND)


async def _stored_probe(probe_id: int) -> dict:
    probe = await db.get_synthetic_probe(probe_id)
    if probe is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return probe


# ── Reads ────────────────────────────────────────────────────────────────────


@router.get("/api/monitoring/probes")
@scoped("list")
async def list_probes(request: Request):
    rows = await filter_rows(PROBE_MODEL.name, await db.list_synthetic_probes(), request)
    # ``trace_source``: where a path trace of the same way starts ("" when not known).
    source_of = await trace_sources(r.get("poller_id") for r in rows)
    return {"probes": [{**probe_payload(r), "trace_source": source_of(r.get("poller_id"))} for r in rows]}


@router.get("/api/monitoring/probes/{probe_id}/results")
@scoped("probe")
async def probe_results(request: Request, probe_id: int, hours: int = Query(default=24, ge=1, le=720)):
    probe = await _require_probe(request, probe_id)
    since = datetime.now(UTC) - timedelta(hours=hours)
    found = await db.get_synthetic_probe_results(int(probe["id"]), since, RESULTS_LIMIT)
    return {
        "probe_id": int(probe["id"]),
        "hours": hours,
        "results": [
            {
                "checked_at": iso_z(r["checked_at"]),
                "status": r["status"],
                "latency_ms": r.get("latency_ms"),
                "packet_loss_pct": r.get("packet_loss_pct"),
                "detail": r.get("detail") or "",
            }
            for r in found["results"]
        ],
        "summary": found["summary"],
    }


# ── Changes (admin) ──────────────────────────────────────────────────────────


@admin_router.post("/api/monitoring/probes", status_code=201)
async def create_probe(request: Request, body: Any = Body(default=None)):
    fields = await _with_poller(_validated(body), body)
    if await db.count_synthetic_probes() >= probes.MAX_PROBES:
        raise HTTPException(status_code=400, detail=f"At most {probes.MAX_PROBES} probes")
    await _check_host(fields)
    await _check_name(fields["name"])
    await _check_target(fields)
    credential = _credential(fields, body, None)
    user = _session_user(request)
    probe_id = await db.create_synthetic_probe(fields, created_by=user, credential_enc=_sealed(credential))
    await _audit(
        "monitoring",
        "probe.created",
        user=user,
        detail=f"probe_id={probe_id} name='{fields['name']}' type={fields['probe_type']}",
        correlation_id=_corr_id(request),
    )
    return probe_payload(await _stored_probe(probe_id))


@admin_router.post("/api/monitoring/probes/test")
async def test_probe(request: Request, body: Any = Body(default=None)):
    """Run one check of the probe in the body; nothing is stored and no
    alert is raised. ``probe_id`` (optional): the stored probe whose
    credential an ``app`` probe may use when the body sends none."""
    if isinstance(body, dict) and not body.get("name"):
        body = {**body, "name": "test"}
    current = None
    if isinstance(body, dict) and body.get("probe_id") is not None:
        try:
            current = await _stored_probe(int(body["probe_id"]))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="probe_id must be a probe id") from exc
    fields = _validated(body)
    await _check_host(fields)
    await _check_target(fields)
    # A test runs here; the stored credential's rule compares the probe's own place.
    credential = _credential({**fields, "poller_id": (current or {}).get("poller_id")}, body, current)
    result = await probes.run_check({**fields, "credential": credential}, icmp_privileged=_icmp_privileged())
    await _audit(
        "monitoring",
        "probe.tested",
        user=_session_user(request),
        detail=f"type={fields['probe_type']} status={result['status']}",
        correlation_id=_corr_id(request),
    )
    return result_payload(result)


@admin_router.put("/api/monitoring/probes/{probe_id}")
async def update_probe(probe_id: int, request: Request, body: Any = Body(default=None)):
    current = await _stored_probe(probe_id)
    fields = await _with_poller(_validated(body, current), body, current)
    await _check_host(fields)
    await _check_name(fields["name"], exclude_id=probe_id)
    changed_check = any(fields.get(k) != current.get(k) for k in probes.CHECK_FIELDS)
    # Run from another place: another check (its latency is another path's).
    changed_check = changed_check or fields["poller_id"] != current.get("poller_id")
    if changed_check:
        await _check_target(fields)
    credential = _credential(fields, body, current)
    sent = isinstance(body, dict) and body.get("credential") is not None
    # A new credential is a new check; another type drops the stored one.
    changed_check = changed_check or (sent and credential != _stored_credential(current))
    reset = changed_check or (current["enabled"] and not fields["enabled"])
    if reset:
        # Its alerts are about what it checked, on the host it had.
        await resolve_probe_alerts(current, reason="probe changed")
    # Not an app probe: no credential. Sent: the new one (or none). Else kept.
    sealed = "" if credential is None else _sealed(credential) if sent else None
    await db.update_synthetic_probe(probe_id, fields, reset_state=reset, credential_enc=sealed)
    await _audit(
        "monitoring",
        "probe.updated",
        user=_session_user(request),
        detail=f"probe_id={probe_id} name='{fields['name']}'",
        correlation_id=_corr_id(request),
    )
    return probe_payload(await _stored_probe(probe_id))


@admin_router.delete("/api/monitoring/probes/{probe_id}")
async def delete_probe(probe_id: int, request: Request):
    current = await _stored_probe(probe_id)
    resolved = await resolve_probe_alerts(current, reason="probe deleted")
    await db.delete_synthetic_probe(probe_id)
    await _audit(
        "monitoring",
        "probe.deleted",
        user=_session_user(request),
        detail=f"probe_id={probe_id} name='{current['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


@admin_router.post("/api/monitoring/probes/{probe_id}/run")
async def run_probe_now(probe_id: int, request: Request):
    """Run one check now: stored and evaluated like a scheduled one."""
    current = await _stored_probe(probe_id)
    if not current["enabled"]:
        raise HTTPException(status_code=409, detail="The probe is disabled: enable it, or use Test")
    if current.get("poller_id") is not None:
        raise HTTPException(
            status_code=409,
            detail="The probe runs from a remote poller, which checks it at its interval: use Test to check it from here",
        )
    await run_probe(current)
    await _audit(
        "monitoring",
        "probe.run",
        user=_session_user(request),
        detail=f"probe_id={probe_id}",
        correlation_id=_corr_id(request),
    )
    return probe_payload(await _stored_probe(probe_id))
