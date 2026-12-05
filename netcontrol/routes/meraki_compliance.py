"""
meraki_compliance.py -- Compliance scans of Meraki organizations.

A compliance profile may carry rules of type ``meraki`` that name a check
from ``netcontrol.integrations.meraki.compliance`` (the Meraki equivalents of
DHCP snooping, port security, BPDU guard, storm control, IPS/AMP, SSID
security, dashboard login security, ...). Those rules are evaluated against
the Dashboard API configuration of an organization registered on the
Topology page, with its stored API key, read-only - never against an
inventory host. This module provides:

  - the check catalog for the profile editor
  - the Meraki organizations a profile can be assigned to
  - assignments (profile x organization, on a schedule) and their CRUD,
    one at a time or many profiles x many organizations at once
  - on-demand scans as background jobs with pollable progress, one
    assignment at a time or many in one bulk job (each organization is
    collected once for all of its profiles)
  - stored results per target (organization / network / switch) and the
    latest status per target
  - an export of the latest status with its findings as a workbook (a
    summary, counts per topic and per target, a remediation plan and a tab
    of findings per topic) or a CSV

Mounted under the ``compliance`` feature next to the host compliance routes.
The scheduled loop in ``compliance.py`` calls :func:`run_due_assignments`.

Object scope: a Meraki organization is no inventory host or group, so an
account limited to selected inventory groups sees none of these
organizations, assignments, scans or results (empty lists, unknown ids) and
cannot create, change or run them (403).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import UTC, datetime
from functools import partial
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import netcontrol.routes.state as state
from netcontrol import xlsx
from netcontrol.integrations.meraki import payload_cache
from netcontrol.integrations.meraki.client import DEFAULT_BASE_URL, MerakiApiError, MerakiClient, pacer_for_org
from netcontrol.integrations.meraki.collector import sanitize_options
from netcontrol.integrations.meraki.compliance import (
    CATEGORIES,
    CHECKS,
    build_sample_compliance_raw,
    catalog,
    collect_compliance_data,
    evaluate_profile,
    is_meraki_rule,
    meraki_rules,
    rule_template,
    summarise_results,
)
from netcontrol.integrations.meraki.compliance_report import build_report, report_csv, report_workbook
from netcontrol.object_scope import refuse_scoped, request_scope, scope_exempt, scoped
from netcontrol.routes import background_jobs
from netcontrol.routes.shared import _audit, _corr_id, _session_user, supervise_task
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

router = APIRouter()
LOGGER = configure_logging("plexus.compliance.meraki")

_JOB_KIND = "meraki-compliance-scan"
_BULK_JOB_KIND = "meraki-compliance-bulk-scan"
# A bulk scan runs this many organizations at a time; the profiles of one
# organization share a single collection and run one after another.
_BULK_SCAN_ORG_CONCURRENCY = 3
# A scheduled scan of a large organization is bounded so one stuck
# collection cannot hold the compliance loop forever.
_SCHEDULED_SCAN_TIMEOUT_SECONDS = 1800
# A scheduled scan takes the configuration payloads a topology collection of
# the same organization read up to this long ago instead of reading them
# again (``payload_cache``). A scan someone starts reads everything live.
_SCHEDULED_REUSE_SECONDS = 3600
# org_ref -> job_id of the scan currently running for that organization.
_running_scans: dict[int, str] = {}


# ── Models ────────────────────────────────────────────────────────────────────


class MerakiAssignmentCreate(BaseModel):
    profile_id: int
    org_ref: int
    interval_seconds: int = 86400


class MerakiBulkAssignmentCreate(BaseModel):
    profile_ids: list[int] = Field(min_length=1, max_length=50)
    org_refs: list[int] = Field(min_length=1, max_length=200)
    interval_seconds: int = 86400


class MerakiBulkScanRequest(BaseModel):
    assignment_ids: list[int] = Field(default_factory=list, max_length=500)  # empty = every enabled assignment


class MerakiAssignmentUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None


class MerakiScanRequest(BaseModel):
    profile_id: int
    org_ref: int


# ── Helpers ───────────────────────────────────────────────────────────────────


def _profile_rules(profile: dict) -> list:
    rules = profile.get("rules") or "[]"
    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except json.JSONDecodeError:
            return []
    return rules if isinstance(rules, list) else []


def validate_meraki_rules(rules: Any) -> str | None:
    """Error text when a ``meraki`` rule is malformed, else ``None``."""
    for rule in rules if isinstance(rules, list) else []:
        if not is_meraki_rule(rule):
            continue
        check_id = str(rule.get("check") or "")
        if check_id not in CHECKS:
            return f"Unknown Meraki check '{check_id}'"
        params = rule.get("params")
        if params is not None and not isinstance(params, dict):
            return f"Meraki rule '{rule.get('name') or check_id}': params must be an object"
    return None


def _is_meraki_org(org: dict) -> bool:
    return str(org.get("provider") or "meraki") == "meraki"


def _is_sample_org(org: dict) -> bool:
    return str(org.get("org_id") or "") == "sample" and not org.get("has_api_key")


async def _hidden(request: Request) -> bool:
    """True for a scoped caller: Meraki organizations are outside every
    inventory group, so their compliance data is hidden."""
    return (await request_scope(request)).restricted


def _clamp_interval(seconds: int) -> int:
    return max(state.COMPLIANCE_ASSIGNMENT_MIN_INTERVAL, min(state.COMPLIANCE_ASSIGNMENT_MAX_INTERVAL, int(seconds)))


async def _get_org_or_404(org_ref: int) -> dict:
    org = await db.get_meraki_org(org_ref)
    if not org or not _is_meraki_org(org):
        raise HTTPException(status_code=404, detail="Meraki organization not found")
    return org


async def _get_profile_or_404(profile_id: int) -> dict:
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    return profile


def _api_error_message(exc: MerakiApiError) -> str:
    if exc.status_code in (401, 403):
        return "The Meraki API key was rejected or lacks access to this organization"
    if exc.status_code == 404:
        return "Organization not found with this API key"
    if exc.status_code == 429:
        return "Meraki API rate limit exceeded; try again later"
    if exc.status_code and exc.status_code >= 500:
        return f"Meraki API error (HTTP {exc.status_code})"
    return "Could not reach the Meraki API"


# ── Scan runner ───────────────────────────────────────────────────────────────


async def run_meraki_compliance_scan(
    org: dict,
    profile: dict,
    *,
    assignment_id: int | None = None,
    user: str = "",
    progress=None,
) -> dict[str, Any]:
    """Collect what the profile's Meraki rules need, evaluate, store.

    The demo organization (no API key) is evaluated against bundled sample
    configuration. Raises ``ValueError`` for a profile without Meraki rules or
    an organization without a key, ``MerakiApiError`` when the organization
    inventory cannot be read.
    """
    rules = meraki_rules(_profile_rules(profile))
    if not rules:
        raise ValueError('This profile has no Meraki rules (type "meraki")')
    started = time.monotonic()
    raw = await collect_meraki_compliance_raw(org, rules, progress=progress)
    return await store_meraki_compliance_scan(
        org,
        profile,
        rules,
        raw,
        assignment_id=assignment_id,
        user=user,
        progress=progress,
        started=started,
    )


async def collect_meraki_compliance_raw(
    org: dict, rules: list[dict], *, progress=None, reuse_seconds: int = 0
) -> dict[str, Any]:
    """Collect the Dashboard payloads that ``rules`` need from one organization.

    The demo organization (no API key) returns the bundled sample
    configuration. ``rules`` may be the union of several profiles' Meraki
    rules: evaluating one profile against a collection made for a superset of
    its rules gives the same results as its own collection. Raises
    ``ValueError`` for an organization without a key and ``MerakiApiError``
    when the organization inventory cannot be read. ``reuse_seconds`` > 0:
    take the payloads a topology collection of this organization read up to
    that long ago (``payload_cache``); 0 reads everything live.
    """

    def report(fields: dict) -> None:
        if progress is not None:
            progress(fields)

    if _is_sample_org(org):
        report({"phase": "sample"})
        return build_sample_compliance_raw()
    api_key = await db.get_meraki_org_api_key(org["id"])
    if not api_key:
        raise ValueError(
            await db.missing_source_api_key_reason(org["id"], "No API key is stored for this organization")
        )
    options = sanitize_options(org.get("options"))
    async with MerakiClient(
        api_key,
        base_url=org.get("base_url") or DEFAULT_BASE_URL,
        max_concurrency=options["max_concurrency"],
        requests_per_second=options["requests_per_second"],
        # One budget with a topology collection of the same organization.
        pacer=pacer_for_org(org),
    ) as client:
        from netcontrol.routes.meraki_topology import _resolve_org_id

        org_id = await _resolve_org_id(client, org)
        recall = partial(payload_cache.recall, org["id"], max_age_seconds=reuse_seconds) if reuse_seconds > 0 else None
        return await collect_compliance_data(client, org_id, rules, options, report, recall=recall)


async def store_meraki_compliance_scan(
    org: dict,
    profile: dict,
    rules: list[dict],
    raw: dict[str, Any],
    *,
    assignment_id: int | None = None,
    user: str = "",
    progress=None,
    started: float | None = None,
) -> dict[str, Any]:
    """Evaluate one profile's Meraki ``rules`` against collected ``raw``,
    store the results as a new scan, record the assignment's last scan and
    audit it. Returns the scan summary.

    ``collection_warnings`` counts every collection error of ``raw``: the
    error entries name the scope and path of the failed call, not the
    endpoint key, so a collection shared by several profiles reports the
    same warnings to each of them.
    """
    if started is None:
        started = time.monotonic()

    def report(fields: dict) -> None:
        if progress is not None:
            progress(fields)

    report({"phase": "evaluating"})
    # Pure CPU over every port of every switch; kept off the event loop.
    results = await asyncio.to_thread(evaluate_profile, rules, raw)
    counts = summarise_results(results)
    scan_id = uuid.uuid4().hex
    report({"phase": "saving"})
    await db.store_meraki_compliance_results(
        scan_id=scan_id,
        assignment_id=assignment_id,
        profile_id=profile["id"],
        org_ref=org["id"],
        results=results,
    )
    warnings = len(raw.get("errors") or [])
    status = "non-compliant" if counts["non_compliant"] else ("error" if counts["errors"] else "compliant")
    message = f"{counts['targets']} targets, {counts['non_compliant']} non-compliant, {counts['errors']} unreadable" + (
        f", {warnings} collection warning(s)" if warnings else ""
    )
    reused = raw.get("reused")
    if not isinstance(reused, dict):
        reused = {}
    reused_payloads = int(reused.get("payloads") or 0)
    if reused_payloads:
        minutes = max(1, -(-int(reused.get("oldest_seconds") or 0) // 60))
        message += (
            f", {reused_payloads} payload{'' if reused_payloads == 1 else 's'} reused"
            f" from a collection up to {minutes} min old"
        )
    if assignment_id is not None:
        await db.record_meraki_compliance_assignment_scan(assignment_id, status, message)
    await _audit(
        "compliance",
        "meraki.scan",
        user=user,
        detail=f"org={org['name']} profile={profile['name']} {message}",
    )
    increment_metric("compliance.meraki.scan.success")
    return {
        "scan_id": scan_id,
        "org_ref": org["id"],
        "org_name": org["name"],
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "status": status,
        "message": message,
        "collection_warnings": warnings,
        "reused_payloads": reused_payloads,
        "duration_seconds": round(time.monotonic() - started, 1),
        **counts,
    }


def _scan_failure_message(exc: BaseException, org: dict) -> str:
    """The user-facing text for a failed organization scan (logged here)."""
    if isinstance(exc, MerakiApiError):
        LOGGER.warning("meraki compliance: scan failed for org %s: %s", org["name"], redact_value(str(exc)))
        return _api_error_message(exc)
    if isinstance(exc, TimeoutError):
        LOGGER.warning("meraki compliance: scan timed out for org %s", org["name"])
        return "Scan timed out"
    if isinstance(exc, ValueError):
        return str(exc)
    LOGGER.exception("meraki compliance: scan crashed for org %s: %s", org["name"], type(exc).__name__)
    return "Meraki compliance scan failed; see the server log for details"


async def _run_scan_job(job_id: str, org: dict, profile: dict, assignment_id: int | None, user: str) -> None:
    def progress(fields: dict) -> None:
        background_jobs.update_progress(job_id, **fields)

    error: str | None = None
    try:
        result = await run_meraki_compliance_scan(
            org, profile, assignment_id=assignment_id, user=user, progress=progress
        )
        background_jobs.finish_job(job_id, "partial" if result["collection_warnings"] else "completed", result=result)
        return
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        error = _scan_failure_message(exc, org)
    finally:
        _running_scans.pop(org["id"], None)
    increment_metric("compliance.meraki.scan.failed")
    if assignment_id is not None:
        try:
            await db.record_meraki_compliance_assignment_scan(assignment_id, "failed", error or "")
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("meraki compliance: could not record failed scan: %s", type(exc).__name__)
    background_jobs.finish_job(job_id, "failed", error=error)


def _start_scan(org: dict, profile: dict, assignment_id: int | None, user: str) -> dict:
    if not meraki_rules(_profile_rules(profile)):
        raise HTTPException(status_code=400, detail='This profile has no Meraki rules (type "meraki")')
    if not org.get("has_api_key") and not _is_sample_org(org):
        raise HTTPException(status_code=400, detail="No API key is stored for this organization")
    # Check-then-set with no await in between: atomic under asyncio.
    if org["id"] in _running_scans:
        raise HTTPException(status_code=409, detail="A compliance scan is already running for this organization")
    job = background_jobs.create_job(
        _JOB_KIND,
        {"phase": "starting", "org_ref": org["id"], "org_name": org["name"], "profile_id": profile["id"]},
    )
    _running_scans[org["id"]] = job["job_id"]
    supervise_task(
        asyncio.create_task(_run_scan_job(job["job_id"], org, profile, assignment_id, user)),
        "meraki-compliance-scan",
    )
    return {"job_id": job["job_id"], "status": "running"}


# ── Bulk scan ────────────────────────────────────────────────────────────────


def _bulk_row(assignment: dict, org: dict | None, profile: dict | None) -> dict[str, Any]:
    """The identifying fields shared by a bulk scan's skip and result rows."""
    return {
        "assignment_id": assignment["id"],
        "org_ref": assignment["org_ref"],
        "org_name": (org or {}).get("name") or assignment.get("org_name") or "",
        "profile_id": assignment["profile_id"],
        "profile_name": (profile or {}).get("name") or assignment.get("profile_name") or "",
    }


def _bulk_skip_reason(org: dict | None, profile: dict | None) -> str | None:
    """Why an assignment cannot join a bulk scan now, ``None`` when it can."""
    if not org or not profile:
        return "The organization or profile no longer exists"
    if org["id"] in _running_scans:
        return "A compliance scan is already running for this organization"
    if not org.get("has_api_key") and not _is_sample_org(org):
        return "No API key is stored for this organization"
    if not meraki_rules(_profile_rules(profile)):
        return 'This profile has no Meraki rules (type "meraki")'
    return None


async def _scan_org_group(
    org: dict,
    items: list[tuple[dict, dict]],
    user: str | None,
    done: dict[int, dict],
    on_row,
    progress=None,
    reuse_seconds: int = 0,
) -> None:
    """Collect one organization once for the union of its profiles' Meraki
    rules, then evaluate and store each (assignment, profile) separately.
    Each finished scan is put in ``done`` (by assignment id) and passed to
    ``on_row``. ``user`` ``None`` (the scheduler): each scan is attributed to
    who made its assignment. ``progress`` receives the collection's progress.
    ``reuse_seconds``: see ``collect_meraki_compliance_raw``."""
    union = [rule for _assignment, profile in items for rule in meraki_rules(_profile_rules(profile))]
    raw = await collect_meraki_compliance_raw(org, union, progress=progress, reuse_seconds=reuse_seconds)
    for assignment, profile in items:
        result = await store_meraki_compliance_scan(
            org,
            profile,
            meraki_rules(_profile_rules(profile)),
            raw,
            assignment_id=assignment["id"],
            user=user if user is not None else assignment.get("assigned_by") or "scheduler",
        )
        done[assignment["id"]] = result
        on_row(org, assignment, profile, result)


async def _run_bulk_scan_job(
    job_id: str,
    groups: dict[int, tuple[dict, list[tuple[dict, dict]]]],
    skipped: list[dict],
    user: str,
) -> None:
    """Scan the assignments of ``groups`` (org_ref -> (org, [(assignment,
    profile)])) as background job ``job_id``, up to
    ``_BULK_SCAN_ORG_CONCURRENCY`` organizations at a time. Every
    organization in ``groups`` was reserved in ``_running_scans`` for this job
    by the caller. One organization failing never stops the others."""
    sem = asyncio.Semaphore(_BULK_SCAN_ORG_CONCURRENCY)
    rows: list[dict] = []
    counts = {
        "assignments_done": 0,
        "orgs_done": 0,
        "non_compliant": 0,
        "errors": 0,
        "failed": 0,
    }
    # Collection errors per organization: its profiles share one collection,
    # so each of their scans reports the same count; it is counted once.
    warnings_by_org: dict[int, int] = {}
    running_orgs: list[str] = []
    # org_ref -> (API calls done, API calls known) of its collection.
    calls_by_org: dict[int, tuple[int, int]] = {}

    def publish() -> None:
        background_jobs.update_progress(
            job_id,
            calls_done=sum(done for done, _total in calls_by_org.values()),
            calls_total=sum(total for _done, total in calls_by_org.values()),
            assignments_done=counts["assignments_done"],
            orgs_done=counts["orgs_done"],
            non_compliant=counts["non_compliant"],
            errors=counts["errors"],
            failed=counts["failed"],
            running_orgs=list(running_orgs),
        )

    def on_row(org: dict, assignment: dict, profile: dict, result: dict) -> None:
        rows.append(
            {
                **_bulk_row(assignment, org, profile),
                "status": result["status"],
                "message": result["message"],
                "scan_id": result["scan_id"],
                "targets": result["targets"],
                "non_compliant": result["non_compliant"],
                "errors": result["errors"],
            }
        )
        counts["assignments_done"] += 1
        counts["non_compliant"] += result["non_compliant"]
        counts["errors"] += result["errors"]
        warnings_by_org[org["id"]] = result["collection_warnings"]
        publish()

    async def run_org(org: dict, items: list[tuple[dict, dict]]) -> None:
        done: dict[int, dict] = {}

        def on_collect(fields: dict) -> None:
            if "calls_done" in fields:
                calls_by_org[org["id"]] = (int(fields["calls_done"]), int(fields.get("calls_total") or 0))
                publish()

        try:
            async with sem:
                running_orgs.append(org["name"])
                publish()
                try:
                    await asyncio.wait_for(
                        _scan_org_group(org, items, user, done, on_row, on_collect),
                        timeout=_SCHEDULED_SCAN_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - one organization must not stop the others
                    message = _scan_failure_message(exc, org)
                    # Scans already stored before the failure keep their result.
                    for assignment, profile in items:
                        if assignment["id"] in done:
                            continue
                        rows.append(
                            {
                                **_bulk_row(assignment, org, profile),
                                "status": "failed",
                                "message": message,
                                "scan_id": None,
                                "targets": 0,
                                "non_compliant": 0,
                                "errors": 0,
                            }
                        )
                        counts["assignments_done"] += 1
                        counts["failed"] += 1
                        increment_metric("compliance.meraki.scan.failed")
                        try:
                            await db.record_meraki_compliance_assignment_scan(assignment["id"], "failed", message)
                        except Exception as rec_exc:  # noqa: BLE001
                            LOGGER.warning(
                                "meraki compliance: could not record failed scan: %s", type(rec_exc).__name__
                            )
                finally:
                    if org["name"] in running_orgs:
                        running_orgs.remove(org["name"])
                    counts["orgs_done"] += 1
                    publish()
        finally:
            if _running_scans.get(org["id"]) == job_id:
                _running_scans.pop(org["id"], None)

    total = sum(len(items) for _org, items in groups.values())
    try:
        await asyncio.gather(*(run_org(org, items) for org, items in groups.values()))
        rows.sort(key=lambda r: (str(r["org_name"]).lower(), str(r["profile_name"]).lower()))
        failed = counts["failed"]
        collection_warnings = sum(warnings_by_org.values())
        result = {
            "bulk": True,
            "assignments_total": total,
            "assignments_scanned": total - failed,
            "assignments_failed": failed,
            "orgs_total": len(groups),
            "targets": sum(r["targets"] for r in rows),
            "non_compliant": counts["non_compliant"],
            "errors": counts["errors"],
            "collection_warnings": collection_warnings,
            "results": rows,
            "skipped": skipped,
        }
        if failed and failed == total:
            first = next((r["message"] for r in rows if r["status"] == "failed"), "")
            background_jobs.finish_job(
                job_id, "failed", result=result, error=f"Every assignment failed to scan: {first}"
            )
        elif failed or collection_warnings:
            background_jobs.finish_job(job_id, "partial", result=result)
        else:
            background_jobs.finish_job(job_id, "completed", result=result)
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        LOGGER.exception("meraki compliance: bulk scan job %s crashed: %s", job_id, type(exc).__name__)
        background_jobs.finish_job(
            job_id, "failed", error="Meraki compliance scan failed; see the server log for details"
        )
        return
    finally:
        for org_ref, owner in list(_running_scans.items()):
            if owner == job_id:
                _running_scans.pop(org_ref, None)
    try:
        await _audit(
            "compliance",
            "meraki.scan.bulk",
            user=user,
            detail=(
                f"orgs={len(groups)} assignments={total} scanned={total - counts['failed']} "
                f"failed={counts['failed']} skipped={len(skipped)} non_compliant={counts['non_compliant']} "
                f"errors={counts['errors']}"
            ),
        )
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("meraki compliance: could not audit bulk scan: %s", type(exc).__name__)


async def run_due_assignments() -> dict[str, int]:
    """Run every enabled Meraki assignment whose interval has elapsed.

    Called by the compliance loop. The due assignments of one organization
    share a single collection (as a bulk scan does), and organizations run
    one after another. Never raises.
    """
    stats = {"assignments_run": 0, "targets_scanned": 0, "violations": 0, "errors": 0}
    try:
        due = await db.get_meraki_compliance_assignments_due()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("meraki compliance: could not list due assignments: %s", type(exc).__name__)
        return stats
    by_org: dict[int, list[dict]] = {}
    for assignment in due:
        by_org.setdefault(assignment["org_ref"], []).append(assignment)
    for org_ref, assignments in by_org.items():
        if org_ref in _running_scans:
            continue
        try:
            await _run_due_org(org_ref, assignments, stats)
        except Exception as exc:  # noqa: BLE001 - one organization must not stop the loop
            stats["errors"] += 1
            LOGGER.warning("meraki compliance: scheduled scan of org %s failed: %s", org_ref, type(exc).__name__)
    return stats


async def _run_due_org(org_ref: int, assignments: list[dict], stats: dict[str, int]) -> None:
    """Scan the due ``assignments`` of one organization with one collection,
    adding to ``stats``. An assignment that cannot run, or whose organization
    fails, is recorded as failed."""

    async def failed(assignment: dict, message: str) -> None:
        stats["errors"] += 1
        try:
            await db.record_meraki_compliance_assignment_scan(assignment["id"], "failed", message)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("meraki compliance: could not record failed scan: %s", type(exc).__name__)

    org = await db.get_meraki_org(org_ref)
    if not org or not _is_meraki_org(org):
        stats["errors"] += len(assignments)
        return
    items: list[tuple[dict, dict]] = []
    for assignment in assignments:
        profile = await db.get_compliance_profile(assignment["profile_id"])
        if not profile:
            stats["errors"] += 1
            continue
        reason = _bulk_skip_reason(org, profile)
        if reason:
            await failed(assignment, reason)
            continue
        items.append((assignment, profile))
    if not items:
        return

    done: dict[int, dict] = {}

    def on_row(_org: dict, _assignment: dict, _profile: dict, result: dict) -> None:
        stats["assignments_run"] += 1
        stats["targets_scanned"] += result["targets"]
        stats["violations"] += result["non_compliant"]
        stats["errors"] += result["errors"]

    _running_scans[org_ref] = "scheduled"
    try:
        await asyncio.wait_for(
            _scan_org_group(org, items, None, done, on_row, reuse_seconds=_SCHEDULED_REUSE_SECONDS),
            timeout=_SCHEDULED_SCAN_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - the scans stored before the failure keep their result
        message = _scan_failure_message(exc, org)
        for assignment, _profile in items:
            if assignment["id"] not in done:
                await failed(assignment, message)
    finally:
        _running_scans.pop(org_ref, None)


# ── Catalog and organizations ────────────────────────────────────────────────


@router.get("/api/compliance/meraki/checks")
@scope_exempt("static Meraki check catalogue")
async def list_meraki_checks_api():
    """The Meraki check catalog, with the rule JSON that selects each check."""
    checks = catalog()
    for item in checks:
        item["rule"] = rule_template(item["id"])
    return {"checks": checks, "categories": CATEGORIES}


@router.get("/api/compliance/meraki/orgs")
@scoped("hidden")
async def list_meraki_compliance_orgs_api(request: Request):
    """Meraki organizations a profile can be scanned against (no credentials)."""
    orgs: list[dict] = []
    if await _hidden(request):
        return orgs
    for org in await db.list_meraki_orgs():
        if not _is_meraki_org(org):
            continue
        orgs.append(
            {
                "id": org["id"],
                "name": org["name"],
                "org_id": org.get("org_id") or "",
                "has_api_key": bool(org.get("has_api_key")),
                "is_sample": _is_sample_org(org),
                "scanning": org["id"] in _running_scans,
                "last_build_at": org.get("last_build_at"),
            }
        )
    return orgs


# ── Assignments ──────────────────────────────────────────────────────────────


@router.get("/api/compliance/meraki/assignments")
@scoped("hidden")
async def list_meraki_assignments_api(
    request: Request,
    profile_id: int | None = Query(default=None),
    org_ref: int | None = Query(default=None),
):
    if await _hidden(request):
        return []
    items = await db.list_meraki_compliance_assignments(profile_id=profile_id, org_ref=org_ref)
    for item in items:
        item["scanning"] = item["org_ref"] in _running_scans
    return items


@router.post("/api/compliance/meraki/assignments/bulk", status_code=201)
@scoped("refused")
async def bulk_create_meraki_assignments_api(body: MerakiBulkAssignmentCreate, request: Request):
    """Assign every listed profile to every listed organization.

    Everything is validated before anything is created; a pair that is
    already assigned is skipped, not refused.
    """
    await refuse_scoped(request)
    profile_ids = list(dict.fromkeys(body.profile_ids))
    org_refs = list(dict.fromkeys(body.org_refs))
    profiles = [await _get_profile_or_404(pid) for pid in profile_ids]
    orgs = [await _get_org_or_404(ref) for ref in org_refs]
    for profile in profiles:
        if not meraki_rules(_profile_rules(profile)):
            raise HTTPException(
                status_code=400,
                detail=f'Profile "{profile["name"]}" has no Meraki rules (type "meraki")',
            )
    user = _session_user(request)
    interval = _clamp_interval(body.interval_seconds)
    created: list[dict] = []
    skipped: list[dict] = []
    for profile in profiles:
        for org in orgs:
            assignment_id = await db.create_meraki_compliance_assignment(
                profile["id"], org["id"], interval_seconds=interval, assigned_by=user
            )
            if assignment_id is None:
                skipped.append({"profile_id": profile["id"], "org_ref": org["id"]})
            else:
                created.append({"id": assignment_id, "profile_id": profile["id"], "org_ref": org["id"]})
    await _audit(
        "compliance",
        "meraki.assignment.bulk_created",
        user=user,
        detail=(
            f"created={len(created)} skipped={len(skipped)} "
            f"profiles={', '.join(p['name'] for p in profiles)} orgs={', '.join(o['name'] for o in orgs)}"
        ),
        correlation_id=_corr_id(request),
    )
    return {"created": created, "skipped": skipped, "created_count": len(created), "skipped_count": len(skipped)}


@router.post("/api/compliance/meraki/assignments", status_code=201)
@scoped("refused")
async def create_meraki_assignment_api(body: MerakiAssignmentCreate, request: Request):
    await refuse_scoped(request)
    profile = await _get_profile_or_404(body.profile_id)
    org = await _get_org_or_404(body.org_ref)
    if not meraki_rules(_profile_rules(profile)):
        raise HTTPException(status_code=400, detail='This profile has no Meraki rules (type "meraki")')
    user = _session_user(request)
    assignment_id = await db.create_meraki_compliance_assignment(
        body.profile_id,
        body.org_ref,
        interval_seconds=_clamp_interval(body.interval_seconds),
        assigned_by=user,
    )
    if assignment_id is None:
        raise HTTPException(status_code=409, detail="This profile is already assigned to that organization")
    await _audit(
        "compliance",
        "meraki.assignment.created",
        user=user,
        detail=f"assignment_id={assignment_id} profile={profile['name']} org={org['name']}",
        correlation_id=_corr_id(request),
    )
    return {"id": assignment_id}


@router.put("/api/compliance/meraki/assignments/{assignment_id}")
@scoped("refused")
async def update_meraki_assignment_api(assignment_id: int, body: MerakiAssignmentUpdate, request: Request):
    await refuse_scoped(request)
    assignment = await db.get_meraki_compliance_assignment(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")
    updates: dict[str, Any] = {}
    if body.enabled is not None:
        updates["enabled"] = 1 if body.enabled else 0
    if body.interval_seconds is not None:
        updates["interval_seconds"] = _clamp_interval(body.interval_seconds)
    await db.update_meraki_compliance_assignment(assignment_id, **updates)
    await _audit(
        "compliance",
        "meraki.assignment.updated",
        user=_session_user(request),
        detail=f"assignment_id={assignment_id} fields={list(updates)}",
        correlation_id=_corr_id(request),
    )
    return await db.get_meraki_compliance_assignment(assignment_id)


@router.delete("/api/compliance/meraki/assignments/{assignment_id}")
@scoped("refused")
async def delete_meraki_assignment_api(assignment_id: int, request: Request):
    await refuse_scoped(request)
    assignment = await db.get_meraki_compliance_assignment(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")
    await db.delete_meraki_compliance_assignment(assignment_id)
    await _audit(
        "compliance",
        "meraki.assignment.deleted",
        user=_session_user(request),
        detail=f"assignment_id={assignment_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/compliance/meraki/assignments/{assignment_id}/scan-now", status_code=202)
@scoped("refused")
async def scan_meraki_assignment_now_api(assignment_id: int, request: Request):
    """Start a scan of one assignment. Poll ``/api/compliance/meraki/scans/{job_id}``."""
    await refuse_scoped(request)
    assignment = await db.get_meraki_compliance_assignment(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")
    org = await _get_org_or_404(assignment["org_ref"])
    profile = await _get_profile_or_404(assignment["profile_id"])
    return _start_scan(org, profile, assignment_id, _session_user(request))


# ── On-demand scan ───────────────────────────────────────────────────────────


@router.post("/api/compliance/meraki/scan", status_code=202)
@scoped("refused")
async def run_meraki_scan_api(body: MerakiScanRequest, request: Request):
    """Start a scan of an organization against a profile. Poll ``/api/compliance/meraki/scans/{job_id}``."""
    await refuse_scoped(request)
    profile = await _get_profile_or_404(body.profile_id)
    org = await _get_org_or_404(body.org_ref)
    return _start_scan(org, profile, None, _session_user(request))


@router.post("/api/compliance/meraki/scan-bulk", status_code=202)
@scoped("refused")
async def run_meraki_scan_bulk_api(body: MerakiBulkScanRequest, request: Request):
    """Scan several assignments (empty list: every enabled assignment) as one
    background job. Each organization is collected once for all of its
    profiles. Poll ``/api/compliance/meraki/scans/{job_id}``."""
    await refuse_scoped(request)
    candidates: list[dict] = []
    if body.assignment_ids:
        for assignment_id in dict.fromkeys(body.assignment_ids):
            assignment = await db.get_meraki_compliance_assignment(assignment_id)
            if not assignment:
                raise HTTPException(status_code=404, detail="Assignment not found")
            candidates.append(assignment)
    else:
        candidates = [a for a in await db.list_meraki_compliance_assignments() if a["enabled"]]
    if not candidates:
        raise HTTPException(status_code=400, detail="No Meraki assignments to scan")

    orgs: dict[int, dict | None] = {}
    profiles: dict[int, dict | None] = {}
    for assignment in candidates:
        if assignment["org_ref"] not in orgs:
            org = await db.get_meraki_org(assignment["org_ref"])
            orgs[assignment["org_ref"]] = org if org and _is_meraki_org(org) else None
        if assignment["profile_id"] not in profiles:
            profiles[assignment["profile_id"]] = await db.get_compliance_profile(assignment["profile_id"])

    # From here to the reservation there is no await: check-then-set is
    # atomic under asyncio, as in ``_start_scan``.
    skipped: list[dict] = []
    groups: dict[int, tuple[dict, list[tuple[dict, dict]]]] = {}
    for assignment in candidates:
        org = orgs[assignment["org_ref"]]
        profile = profiles[assignment["profile_id"]]
        reason = _bulk_skip_reason(org, profile)
        if reason is not None or org is None or profile is None:
            skipped.append({**_bulk_row(assignment, org, profile), "reason": reason})
            continue
        groups.setdefault(org["id"], (org, []))[1].append((assignment, profile))
    if not groups:
        running = "A compliance scan is already running for this organization"
        status_code = 409 if all(s["reason"] == running for s in skipped) else 400
        raise HTTPException(status_code=status_code, detail=skipped[0]["reason"])

    total = sum(len(items) for _org, items in groups.values())
    job = background_jobs.create_job(
        _BULK_JOB_KIND,
        {
            "bulk": True,
            "phase": "starting",
            "assignments_total": total,
            "assignments_done": 0,
            "orgs_total": len(groups),
            "orgs_done": 0,
            "non_compliant": 0,
            "errors": 0,
            "failed": 0,
            "running_orgs": [],
        },
    )
    for org_ref in groups:
        _running_scans[org_ref] = job["job_id"]
    supervise_task(
        asyncio.create_task(_run_bulk_scan_job(job["job_id"], groups, skipped, _session_user(request))),
        "meraki-compliance-bulk-scan",
    )
    return {"job_id": job["job_id"], "status": "running", "assignments_total": total, "skipped": skipped}


@router.get("/api/compliance/meraki/scans/{job_id}")
@scoped("hidden")
async def get_meraki_scan_job_api(job_id: str, request: Request):
    """Progress and result of a single or a bulk Meraki scan job."""
    job = background_jobs.get_job(job_id)
    if job is not None and job["kind"] not in (_JOB_KIND, _BULK_JOB_KIND):
        job = None
    if job is None or await _hidden(request):
        raise HTTPException(status_code=404, detail="Scan job not found (it may have expired)")
    return job


# ── Results and status ───────────────────────────────────────────────────────


@router.get("/api/compliance/meraki/results")
@scoped("hidden")
async def list_meraki_results_api(
    request: Request,
    org_ref: int | None = Query(default=None),
    profile_id: int | None = Query(default=None),
    assignment_id: int | None = Query(default=None),
    scan_id: str | None = Query(default=None, max_length=64),
    status: str | None = Query(default=None, max_length=20),
    target_kind: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=200, ge=1, le=2000),
):
    if await _hidden(request):
        return []
    return await db.list_meraki_compliance_results(
        org_ref=org_ref,
        profile_id=profile_id,
        assignment_id=assignment_id,
        scan_id=scan_id,
        status=status,
        target_kind=target_kind,
        limit=limit,
    )


@router.get("/api/compliance/meraki/results/{result_id}")
@scoped("hidden")
async def get_meraki_result_api(result_id: int, request: Request):
    result = await db.get_meraki_compliance_result(result_id)
    if not result or await _hidden(request):
        raise HTTPException(status_code=404, detail="Scan result not found")
    try:
        result["findings"] = json.loads(result.get("findings") or "[]")
    except json.JSONDecodeError:
        result["findings"] = []
    return result


@router.delete("/api/compliance/meraki/results/{result_id}")
@scoped("refused")
async def delete_meraki_result_api(result_id: int, request: Request):
    await refuse_scoped(request)
    result = await db.get_meraki_compliance_result(result_id)
    if not result:
        raise HTTPException(status_code=404, detail="Scan result not found")
    await db.delete_meraki_compliance_result(result_id)
    await _audit(
        "compliance",
        "meraki.result.deleted",
        user=_session_user(request),
        detail=f"result_id={result_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.get("/api/compliance/meraki/status")
@scoped("hidden")
async def get_meraki_status_api(
    request: Request,
    profile_id: int | None = Query(default=None),
    org_ref: int | None = Query(default=None),
):
    """Latest status per (target, profile)."""
    if await _hidden(request):
        return []
    return await db.get_meraki_compliance_status(profile_id=profile_id, org_ref=org_ref)


@router.get("/api/compliance/meraki/summary")
@scoped("hidden")
async def get_meraki_summary_api(request: Request):
    if await _hidden(request):
        return {
            "active_assignments": 0,
            "targets_scanned": 0,
            "targets_non_compliant": 0,
            "targets_error": 0,
            "last_scan_at": None,
            "scans_running": 0,
        }
    summary = await db.get_meraki_compliance_summary()
    summary["scans_running"] = len(_running_scans)
    return summary


@router.get("/api/compliance/meraki/export")
@scoped("hidden")
async def export_meraki_compliance_api(
    request: Request,
    format: str = Query(default="xlsx", pattern="^(xlsx|csv)$"),
    org_ref: int | None = Query(default=None),
    profile_id: int | None = Query(default=None),
    category: str | None = Query(default=None, max_length=40),
    include_passed: bool = Query(default=False),
):
    """The latest result per target and profile with its findings, as a
    workbook (Summary, By topic, By target, Remediation plan, one tab of
    findings per topic) or, for ``format=csv``, the findings as one CSV.
    ``org_ref``, ``profile_id`` and ``category`` (a topic of the check
    catalog) narrow it; ``include_passed`` lists passing checks as well as
    the ones to fix. A scoped caller gets an export with no rows."""
    if category and category not in CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Unknown topic '{category}'")
    results = (
        []
        if await _hidden(request)
        else await db.get_meraki_compliance_status(profile_id=profile_id, org_ref=org_ref, with_findings=True)
    )
    now = datetime.now(UTC)
    report = build_report(
        results,
        generated_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        include_passed=include_passed,
        category=category,
    )
    parts = ["meraki-compliance"]
    if org_ref is not None:
        org_name = next((r.get("org_name") for r in results if r.get("org_name")), None)
        parts.append(str(org_name or f"org-{org_ref}"))
    if category:
        parts.append(category)
    parts.append(now.strftime("%Y%m%d-%H%M"))
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", "-".join(parts)).strip("_")
    if format == "csv":
        payload, media_type = report_csv(report), "text/csv; charset=utf-8"
    else:
        payload, media_type = report_workbook(report), xlsx.XLSX_MEDIA_TYPE
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{stem}.{format}"'},
    )
