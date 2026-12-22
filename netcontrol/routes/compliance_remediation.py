"""
compliance_remediation.py -- fix failed host compliance rules on devices.

- ``POST /api/compliance/remediate``: one host, from one scan result
  (``dry_run`` previews).
- ``GET /api/compliance/remediation/rules``: a profile's fixable rules with
  what each fix does, its impact and risk (``netcontrol.compliance_guidance``).
- ``GET /api/compliance/remediation/hosts``: the hosts whose latest scan for
  a profile fails a rule, with the related lines of their latest config
  backup (masked).
- ``POST /api/compliance/remediate-bulk``: fix one rule on chosen hosts as a
  background job, polled at ``GET /api/compliance/remediation-jobs/{id}``.

Every push goes through ``apply_rule_fix``: fit the commands to the host (a
fix for every VTY line names the VTY blocks the host has) and push them (saving to
startup-config unless ``save_config`` is false), audit, re-scan the host and
say whether the rule now passes. Editing the commands before a push needs
``deployments.write`` (the permission that pushes arbitrary configuration
through Deployments); commands that still hold example values
(documentation addresses, ``<placeholders>``) are refused.

Object scope: a scoped caller lists the hosts of its groups and fixes only
hosts it may change.
"""

from __future__ import annotations

import asyncio

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

import netcontrol.routes.compliance as compliance
import netcontrol.routes.state as state
from netcontrol.compliance_guidance import (
    MAX_COMMANDS,
    clean_commands,
    commands_for_every_vty,
    every_vty_settings,
    find_rule,
    missing_router_sections,
    parse_rules,
    related_config_lines,
    remediation_placeholders,
    rule_condition,
    rules_with_guidance,
)
from netcontrol.object_scope import group_filter, request_scope, require_hosts, scope_exempt, scoped
from netcontrol.routes import background_jobs
from netcontrol.routes.config_visibility import holds_mask, mask_config_text, mask_lines
from netcontrol.routes.device_config import ON_DEMAND_MAX_AGE_SECONDS, get_device_config
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    _push_config_to_device,
    caller_features,
    credential_session,
    require_credential_access,
    supervise_task,
)
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.compliance.remediation")

REMEDIATION_JOB_KIND = "compliance-remediation"
# The permission that lets a caller change the commands before a push: the
# one that pushes arbitrary configuration (Deployments).
EDIT_COMMANDS_FEATURES = ("deployments", "deployments.write")
BULK_HOSTS_MAX = 500
# Hosts of one host listing that get related config lines (the rest: None).
_CONFIG_LINES_HOSTS_MAX = 100
_JOB_NOT_FOUND = "Remediation job not found (it may have expired)"
_PUSH_FAILED = "The push failed; see the server log for details"

# The fields of a rule a fix preview shows.
_RULE_VIEW_FIELDS = (
    "name",
    "type",
    "pattern",
    "remediation",
    "remediation_description",
    "remediation_impact",
    "remediation_risk",
    "remediation_needs_edit",
    "remediation_placeholders",
)


class ComplianceRemediateRequest(BaseModel):
    result_id: int
    rule_name: str
    credential_id: int
    dry_run: bool = True
    # Edited commands to push instead of the rule's (needs deployments.write).
    commands: list[str] | None = Field(default=None, max_length=MAX_COMMANDS)
    # False: running config only, so a reload reverts the fix.
    save_config: bool = True


class ComplianceBulkRemediateRequest(BaseModel):
    profile_id: int
    rule_name: str = Field(min_length=1, max_length=500)
    host_ids: list[int] = Field(min_length=1, max_length=BULK_HOSTS_MAX)
    credential_id: int
    commands: list[str] | None = Field(default=None, max_length=MAX_COMMANDS)
    save_config: bool = True
    # Required for a high-risk fix: the caller confirmed it.
    acknowledge_risk: bool = False


# ── Helpers ───────────────────────────────────────────────────────────────


def rule_finding_state(findings: object, rule_name: str) -> str:
    """``passed``, ``failed`` or ``missing``: the rule's outcome in a scan
    result's findings (JSON text or a list)."""
    for finding in parse_rules(findings):
        if finding.get("name") == rule_name:
            return "passed" if finding.get("passed") else "failed"
    return "missing"


def _finding_detail(findings: object, rule_name: str) -> str:
    for finding in parse_rules(findings):
        if finding.get("name") == rule_name:
            return str(finding.get("detail") or "")
    return ""


def _rule_view(rule: dict) -> dict:
    return {field: rule.get(field) for field in _RULE_VIEW_FIELDS}


async def can_edit_commands(request: object) -> bool:
    """Whether the caller may push commands other than the rule's: an
    admin, the API token, or a holder of deployments.write. A call with no
    HTTP request is a server-side caller."""
    if not isinstance(request, Request):
        return True
    features = await caller_features(request)
    return features is None or all(key in features for key in EDIT_COMMANDS_FEATURES)


async def _require_profile(profile_id: int) -> dict:
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    return profile


def _require_fixable_rule(profile: dict, rule_name: str) -> dict:
    """The profile's rule with its guidance; 404 when unknown, 400 when it has no commands."""
    rule = find_rule(profile.get("rules"), rule_name, profile.get("name") or "")
    if rule is None:
        raise HTTPException(status_code=404, detail=f"Rule '{rule_name}' not found in profile")
    if not rule.get("remediation"):
        raise HTTPException(
            status_code=400,
            detail=f"Rule '{rule_name}' has no remediation commands defined - this issue requires manual intervention",
        )
    return rule


async def _commands_to_push(request: object, rule: dict, commands: list[str] | None) -> tuple[list[str], bool]:
    """The commands to push and whether they differ from the rule's. 403
    when edited by a caller without the edit permission; 400 when they are
    malformed or hold a masked secret."""
    try:
        stored = clean_commands(rule["remediation"])
        pushed = stored if commands is None else clean_commands(commands)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if pushed == stored:
        return stored, False
    if not await can_edit_commands(request):
        raise HTTPException(
            status_code=403,
            detail="Editing remediation commands needs the deployments.write permission",
        )
    if holds_mask("\n".join(pushed)):
        raise HTTPException(status_code=400, detail="The commands hold a masked secret; type the real value")
    return pushed, True


def _refuse_placeholders(commands: list[str]) -> None:
    """400 when the commands still hold example values."""
    placeholders = remediation_placeholders(commands)
    if placeholders:
        raise HTTPException(
            status_code=400,
            detail=(
                "The commands still hold example values ("
                + ", ".join(placeholders[:5])
                + "); edit them to your own values before applying"
            ),
        )


async def _fit_to_host(
    host: dict, profile: dict, rule_name: str, commands: list[str], cred: dict, *, edited: bool
) -> tuple[list[str], str]:
    """The commands to push to ``host``, and why they must not be pushed
    ("" when they may). Reads the host's configuration where the fix depends
    on it, and refuses when it cannot be read:

    - a rule with a condition (``rule_condition``): the configuration must
      match it, and the commands may not start a routing process the host
      does not run;
    - a fix for every VTY line, unless edited: it is pushed to the VTY
      blocks the host has (``commands_for_every_vty``)."""
    rule = find_rule(profile.get("rules"), rule_name, profile.get("name") or "")
    conditional = rule if rule is not None and rule_condition(rule)[0] else None
    every_vty = not edited and bool(every_vty_settings(commands))
    if conditional is None and not every_vty:
        return commands, ""
    try:
        stored = await asyncio.wait_for(
            get_device_config(host, cred, capture_method="compliance", max_age_seconds=ON_DEMAND_MAX_AGE_SECONDS),
            timeout=compliance._SCAN_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - any failure to read refuses the push
        LOGGER.warning("compliance: config of host_id=%s unreadable before a fix: %s", host["id"], exc)
        return commands, "The configuration could not be read to check that the fix applies; nothing was changed"
    if conditional is not None:
        if not compliance.rule_applies(conditional, stored.config_text):
            return commands, (
                f"{compliance.not_applicable_detail(conditional)}; nothing was changed. "
                "Scan the host again to clear the finding"
            )
        missing = missing_router_sections(commands, stored.config_text)
        if missing:
            return commands, (
                f"The host has no '{missing[0]}': the fix would start a new routing process, so nothing was changed. "
                "Edit the command to the process the host runs"
            )
    return (commands_for_every_vty(commands, stored.config_text) if every_vty else commands), ""


async def apply_rule_fix(
    host: dict,
    profile: dict,
    rule_name: str,
    commands: list[str],
    cred: dict,
    *,
    save_config: bool,
    edited: bool,
    user: str,
    correlation_id: str,
) -> dict:
    """Push ``commands``, fitted to ``host`` (``_fit_to_host``), audit it,
    re-scan the host against ``profile`` and report: the ``commands``
    pushed and ``outcome``: ``applied`` (the rule now passes),
    ``still_failing``, ``failed`` (the push did not complete; ``error``
    says why, ``timeout`` when it timed out) or ``skipped`` (nothing was
    pushed: the fix does not suit the host, ``error`` says why). Shared by
    the single and the bulk remediation."""
    commands, refusal = await _fit_to_host(host, profile, rule_name, commands, cred, edited=edited)
    if refusal:
        await _audit(
            "compliance",
            "remediate.skipped",
            user=user,
            detail=f"host_id={host['id']} rule={rule_name} reason={refusal}",
            correlation_id=correlation_id,
        )
        return {"outcome": "skipped", "error": refusal}
    detail = (
        f"host_id={host['id']} rule={rule_name} commands={len(commands)} "
        f"edited={str(edited).lower()} saved={str(save_config).lower()}"
    )
    timeout = compliance._SCAN_TIMEOUT_SECONDS
    try:
        output = await asyncio.wait_for(_push_config_to_device(host, cred, commands, save=save_config), timeout=timeout)
    except TimeoutError:
        await _audit(
            "compliance",
            "remediate.failed",
            user=user,
            detail=f"{detail} error=timeout after {timeout}s",
            correlation_id=correlation_id,
        )
        LOGGER.error("Remediation timed out for host_id=%s rule %s", host["id"], rule_name)
        return {
            "outcome": "failed",
            "timeout": True,
            "error": f"Timed out after {timeout}s - the device may not have responded",
        }
    except Exception as exc:
        await _audit(
            "compliance",
            "remediate.failed",
            user=user,
            detail=f"{detail} error={type(exc).__name__}",
            correlation_id=correlation_id,
        )
        LOGGER.error("Remediation failed for host_id=%s rule %s: %s", host["id"], rule_name, exc)
        return {"outcome": "failed", "timeout": False, "error": _PUSH_FAILED}

    await _audit("compliance", "remediate.applied", user=user, detail=detail, correlation_id=correlation_id)

    rescan = await compliance._evaluate_host_compliance(host, profile, cred, max_age_seconds=0)
    rescan_id = await db.create_compliance_scan_result(
        assignment_id=None, profile_id=profile["id"], host_id=host["id"], **rescan
    )
    passes = rule_finding_state(rescan.get("findings"), rule_name) == "passed"
    return {
        "outcome": "applied" if passes else "still_failing",
        "commands": commands,
        "output": mask_config_text(output or ""),
        "rule_now_passes": passes,
        "rescan_id": rescan_id,
        "rescan_status": rescan["status"],
        "rescan_passed": rescan["passed_rules"],
        "rescan_total": rescan["total_rules"],
        "error": None,
    }


# ── Single host ──────────────────────────────────────────────────────────


@router.post("/api/compliance/remediate")
@scoped("host_record")
async def remediate_compliance_finding(body: ComplianceRemediateRequest, request: Request):
    """Push the fix of one failed rule to the host of one scan result.

    ``dry_run`` (the default) returns the commands (fitted to the host's
    latest config backup), the rule's guidance and the host without
    touching the device. A live push saves to
    startup-config unless ``save_config`` is false, then re-scans the host
    against the same profile and returns the new score. ``commands``
    replaces the rule's commands (needs deployments.write).
    """
    # A scoped caller: the result's host readable; writable to push.
    scan_result = await compliance._require_scan_result(request, body.result_id, write=not body.dry_run)
    host = await db.get_host(scan_result["host_id"])
    if not host:
        raise HTTPException(404, "Host not found")
    profile = await _require_profile(scan_result["profile_id"])
    rule = _require_fixable_rule(profile, body.rule_name)
    if rule_finding_state(scan_result.get("findings"), body.rule_name) == "passed":
        raise HTTPException(400, f"Rule '{body.rule_name}' already passes - no remediation needed")

    # Credential ownership enforced: a user cannot remediate with another
    # user's credential.
    session = _get_session(request)
    user = session["user"] if session else ""
    cred = await require_credential_access(body.credential_id, session=credential_session(request))
    commands, edited = await _commands_to_push(request, rule, body.commands)
    base = {
        "host": host["hostname"],
        "ip_address": host["ip_address"],
        "rule": body.rule_name,
        "commands": commands,
        "edited": edited,
        "save_config": body.save_config,
        "guidance": _rule_view(rule),
    }

    if body.dry_run:
        if not edited and every_vty_settings(commands):
            backup = (await db.get_latest_config_texts_for_hosts([host["id"]])).get(host["id"]) or {}
            commands = commands_for_every_vty(commands, str(backup.get("config_text") or ""))
            base["commands"] = commands
        await _audit(
            "compliance",
            "remediate.dryrun",
            user=user,
            detail=f"host_id={host['id']} rule={body.rule_name} commands={len(commands)}",
            correlation_id=_corr_id(request),
        )
        return {
            "dry_run": True,
            **base,
            "message": f"Would push {len(commands)} command(s) to {host['hostname']}",
        }

    _refuse_placeholders(commands)
    outcome = await apply_rule_fix(
        host,
        profile,
        body.rule_name,
        commands,
        cred,
        save_config=body.save_config,
        edited=edited,
        user=user,
        correlation_id=_corr_id(request),
    )
    if outcome["outcome"] == "skipped":
        raise HTTPException(status_code=400, detail=outcome["error"])
    if outcome["outcome"] == "failed":
        if outcome["timeout"]:
            raise HTTPException(
                500,
                f"Remediation timed out after {compliance._SCAN_TIMEOUT_SECONDS}s - the device may not have responded",
            )
        raise HTTPException(500, "Remediation failed - see server logs for details")
    passes = outcome["rule_now_passes"]
    return {
        "dry_run": False,
        **base,
        **{k: outcome[k] for k in ("commands", "output", "rule_now_passes", "rescan_id", "rescan_status")},
        "rescan_passed": outcome["rescan_passed"],
        "rescan_total": outcome["rescan_total"],
        "message": f"Remediation applied to {host['hostname']}. "
        f"{'Rule now PASSES.' if passes else 'Rule still failing - review output.'} "
        f"New score: {outcome['rescan_passed']}/{outcome['rescan_total']}",
    }


# ── Guidance and failing hosts ─────────────────────────────────────────────


@router.get("/api/compliance/remediation/rules")
@scope_exempt("shared compliance profile catalogue: no host or inventory group data")
async def list_remediation_rules(request: Request, profile_id: int = Query()):
    """The profile's rules that carry remediation commands, each with what
    its fix does, its impact and risk; ``can_edit_commands``: whether the
    caller may change commands before a push."""
    profile = await _require_profile(profile_id)
    rules = [
        _rule_view(rule)
        for rule in rules_with_guidance(profile.get("rules"), profile.get("name") or "")
        if rule.get("remediation")
    ]
    return {
        "profile_id": profile["id"],
        "profile_name": profile.get("name") or "",
        "can_edit_commands": await can_edit_commands(request),
        "rules": rules,
    }


@router.get("/api/compliance/remediation/hosts")
@scoped("list")
async def list_remediation_hosts(
    request: Request,
    profile_id: int = Query(),
    rule_name: str = Query(min_length=1, max_length=500),
):
    """Every host (a scoped caller: of its groups) whose latest scan against
    the profile fails ``rule_name``, with ``writable`` (the caller may fix
    it), the finding's detail, and the lines of its latest config backup the
    fix touches (secrets masked; ``None`` with no backup, or past the first
    100 hosts). Also the rule with its guidance. ``commands_per_host``: the
    fix is fitted to each host, whose ``commands`` are those its backup
    gives (``None`` as for the lines)."""
    profile = await _require_profile(profile_id)
    rule = find_rule(profile.get("rules"), rule_name, profile.get("name") or "")
    if rule is None:
        raise HTTPException(status_code=404, detail=f"Rule '{rule_name}' not found in profile")
    rows = await db.get_compliance_host_findings(profile_id, **await group_filter(request))
    failing = [
        r for r in rows if r.get("status") != "error" and rule_finding_state(r.get("findings"), rule_name) == "failed"
    ]
    failing.sort(key=lambda r: str(r.get("hostname") or "").lower())
    configs = await db.get_latest_config_texts_for_hosts([r["host_id"] for r in failing[:_CONFIG_LINES_HOSTS_MAX]])
    scope = await request_scope(request)
    commands = [str(command) for command in rule.get("remediation") or []]
    per_host = bool(every_vty_settings(commands))
    hosts = []
    for row in failing:
        backup = configs.get(row["host_id"])
        config_text = str(backup.get("config_text") or "") if backup else ""
        lines = related_config_lines(rule, config_text) if backup else None
        hosts.append(
            {
                "host_id": row["host_id"],
                "hostname": row.get("hostname") or "",
                "ip_address": row.get("ip_address") or "",
                "group_id": row.get("group_id"),
                "result_id": row.get("result_id"),
                "scanned_at": row.get("scanned_at"),
                "detail": _finding_detail(row.get("findings"), rule_name),
                "writable": scope.can_write_group(row.get("group_id")),
                "config_lines": mask_lines(lines) if lines is not None else None,
                "config_captured_at": backup.get("captured_at") if backup else None,
                "commands": commands_for_every_vty(commands, config_text) if per_host and backup else None,
            }
        )
    return {
        "profile_id": profile["id"],
        "profile_name": profile.get("name") or "",
        "rule": _rule_view(rule),
        "can_edit_commands": await can_edit_commands(request),
        "commands_per_host": per_host,
        "hosts": hosts,
    }


# ── Bulk ───────────────────────────────────────────────────────────────────


async def _run_bulk_remediation_job(
    job_id: str,
    *,
    hosts: list[dict],
    profile: dict,
    rule_name: str,
    commands: list[str],
    edited: bool,
    cred: dict,
    save_config: bool,
    user: str,
    correlation_id: str,
) -> None:
    """Fix ``rule_name`` on each of ``hosts`` (bounded by the shared device
    semaphore) as background job ``job_id``. A host whose latest scan does
    not fail the rule is skipped. Each host ends ``applied``,
    ``still_failing``, ``failed`` or ``skipped``; the job only fails if the
    runner itself crashes."""
    sem = state.device_op_semaphore()
    counts = {"hosts_done": 0, "applied": 0, "still_failing": 0, "failed": 0, "skipped": 0}

    async def _fix_host(host: dict, latest: dict | None) -> dict:
        row = {"host_id": host["id"], "hostname": host.get("hostname") or "", "ip_address": host.get("ip_address")}
        if latest is None:
            reason = "The host has no scan result for this profile"
        elif latest.get("status") == "error":
            reason = "The latest scan of the host failed; scan it again first"
        elif rule_finding_state(latest.get("findings"), rule_name) != "failed":
            reason = "The rule does not fail in the host's latest scan"
        else:
            reason = ""
        if reason:
            row.update(outcome="skipped", error=reason)
            await _audit(
                "compliance",
                "remediate.skipped",
                user=user,
                detail=f"host_id={host['id']} rule={rule_name} reason={reason}",
                correlation_id=correlation_id,
            )
        else:
            async with sem:
                try:
                    outcome = await apply_rule_fix(
                        host,
                        profile,
                        rule_name,
                        commands,
                        cred,
                        save_config=save_config,
                        edited=edited,
                        user=user,
                        correlation_id=correlation_id,
                    )
                except Exception as exc:  # noqa: BLE001 - one host must not end the others
                    LOGGER.warning("compliance: remediation of host_id=%s failed after the push: %s", host["id"], exc)
                    outcome = {"outcome": "failed", "error": "The re-scan after the push failed; scan the host again"}
            outcome.pop("timeout", None)
            row.update(outcome)
        counts["hosts_done"] += 1
        counts[row["outcome"]] += 1
        background_jobs.update_progress(job_id, **counts)
        return row

    try:
        latest_rows = await db.get_compliance_host_findings(profile["id"])
        latest = {r["host_id"]: r for r in latest_rows}
        rows = list(await asyncio.gather(*[_fix_host(h, latest.get(h["id"])) for h in hosts]))
        summary = {k: counts[k] for k in ("applied", "still_failing", "failed", "skipped")}
        await _audit(
            "compliance",
            "remediate.bulk",
            user=user,
            detail=(
                f"profile_id={profile['id']} rule={rule_name} hosts={len(hosts)} "
                + " ".join(f"{k}={v}" for k, v in summary.items())
            ),
            correlation_id=correlation_id,
        )
        status = "partial" if counts["failed"] else "completed"
        background_jobs.finish_job(job_id, status, result={**summary, "hosts_total": len(hosts), "results": rows})
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        LOGGER.exception("compliance: remediation job %s crashed: %s", job_id, type(exc).__name__)
        background_jobs.finish_job(job_id, "failed", error="Remediation failed; see the server log for details")


@router.post("/api/compliance/remediate-bulk", status_code=202)
@scoped("hosts")
async def remediate_bulk(body: ComplianceBulkRemediateRequest, request: Request):
    """Fix one rule of a profile on the chosen hosts as a background job.

    Every host must be writable by the caller (a scoped caller: else
    404/403 for the whole request). A high-risk fix needs
    ``acknowledge_risk``; commands holding example values are refused.
    Each host whose latest scan fails the rule gets the push (saved unless
    ``save_config`` is false), an audit event and a re-scan. Returns
    ``{job_id, status, hosts_total}``; poll
    ``/api/compliance/remediation-jobs/{job_id}``.
    """
    profile = await _require_profile(body.profile_id)
    rule = _require_fixable_rule(profile, body.rule_name)
    hosts = await require_hosts(request, body.host_ids, write=True)
    if not hosts:
        raise HTTPException(status_code=400, detail="No hosts found to fix")
    cred = await require_credential_access(body.credential_id, session=credential_session(request))
    commands, edited = await _commands_to_push(request, rule, body.commands)
    _refuse_placeholders(commands)
    if rule.get("remediation_risk") == "high" and not body.acknowledge_risk:
        raise HTTPException(
            status_code=400,
            detail="This fix is high risk: confirm it (acknowledge_risk) before applying",
        )

    job = background_jobs.create_job(
        REMEDIATION_JOB_KIND,
        {
            "hosts_total": len(hosts),
            "hosts_done": 0,
            "applied": 0,
            "still_failing": 0,
            "failed": 0,
            "skipped": 0,
            "profile_id": profile["id"],
            "profile_name": profile.get("name") or "",
            "rule_name": body.rule_name,
        },
    )
    # Object scope: visible to callers who may read every host it fixes.
    job["group_ids"] = compliance.host_job_group_ids(hosts)
    session = _get_session(request)
    user = session["user"] if session else ""
    await _audit(
        "compliance",
        "remediate.bulk_started",
        user=user,
        detail=(
            f"profile_id={profile['id']} rule={body.rule_name} hosts={len(hosts)} "
            f"edited={str(edited).lower()} saved={str(body.save_config).lower()}"
        ),
        correlation_id=_corr_id(request),
    )
    supervise_task(
        asyncio.create_task(
            _run_bulk_remediation_job(
                job["job_id"],
                hosts=hosts,
                profile=profile,
                rule_name=body.rule_name,
                commands=commands,
                edited=edited,
                cred=cred,
                save_config=body.save_config,
                user=user,
                correlation_id=_corr_id(request),
            )
        ),
        "compliance-remediation",
    )
    return {"job_id": job["job_id"], "status": "running", "hosts_total": len(hosts)}


@router.get("/api/compliance/remediation-jobs/{job_id}")
@scoped("job")
async def get_remediation_job(job_id: str, request: Request):
    """Poll a bulk remediation job (not found for a scoped caller who may
    not read every host it fixes)."""
    return await compliance.require_readable_host_job(request, job_id, REMEDIATION_JOB_KIND, _JOB_NOT_FOUND)
