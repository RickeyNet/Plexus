"""Azure alerts for the vendor alert feed (``netcontrol.routes.azure_alerts``):
the mapping of Azure Monitor fired alerts and Resource Health availability
statuses to alert events. Pure: the provider makes the ARM calls and hands
the answers here; the tests hand the invented answers of ``azure.sample``.

Sources, with the Azure REST API reference (``azure-rest-api-specs``) each
field is read from:

- **Azure Monitor alerts** (Alerts Management, ``Alerts_GetAll``:
  ``GET /subscriptions/{id}/providers/Microsoft.AlertsManagement/alerts``,
  api-version ``2019-03-01``, with ``monitorCondition=Fired``,
  ``timeRange=30d`` (the default is one day) and ``pageCount`` (1 to 250);
  ``nextLink`` paging). Per alert ``id`` and ``properties.essentials``:
  ``severity`` (``Sev0`` highest to ``Sev4`` lowest), ``signalType``
  (``Metric`` / ``Log`` / ``Unknown``), ``alertState`` (``New`` /
  ``Acknowledged`` / ``Closed``, set by a user), ``monitorCondition``
  (``Fired`` / ``Resolved``: whether the rule's condition holds),
  ``monitorService`` (``Platform``, ``Log Analytics``, ``ActivityLog
  Administrative``, ``ServiceHealth``, ``Resource Health``...),
  ``targetResource`` (the full ARM ID of the resource the alert fired on),
  ``targetResourceName``, ``targetResourceType``, ``targetResourceGroup``,
  ``alertRule``, ``startDateTime``, ``lastModifiedDateTime``,
  ``monitorConditionResolvedDateTime`` and ``description``; the alert's
  ``name`` is the rule's name. A fired alert is open until its monitor
  condition is ``Resolved`` or a user closes it.
- **Resource Health** (``AvailabilityStatuses_ListBySubscriptionId``:
  ``GET /subscriptions/{id}/providers/Microsoft.ResourceHealth/
  availabilityStatuses``, api-version ``2025-05-01``; ``nextLink``
  paging; "the current availability status for all the resources in the
  subscription"). Per status ``id`` (the resource's ARM ID followed by
  ``/providers/Microsoft.ResourceHealth/availabilityStatuses/current``),
  ``properties.availabilityState`` (``Available`` / ``Unavailable`` /
  ``Degraded`` / ``Unknown``), ``title``, ``summary``, ``reasonType``,
  ``reasonChronicity``, ``occuredTime`` (the last change of the health
  status), ``reportedTime``, ``resolutionETA``.

- **Azure Backup failure detail** (only for a fired alert on a Recovery
  Services vault of the ``Azure Backup`` monitor service, and only when the
  poll could ask for it; see ``routes.azure_alerts``): the alert's own
  ``properties.context`` (``Alerts_GetById``, the list may leave it out) and
  the vault's backup job (``Jobs_Get`` / ``BackupJobs_List``:
  ``GET {vault}/backupJobs/{jobName}``, api-version ``2024-10-01``, per job
  ``name``, ``properties.entityFriendlyName``, ``operation``, ``status``,
  ``startTime``, ``endTime``, ``errorDetails[]`` with ``errorCode``,
  ``errorTitle``, ``errorString`` and ``recommendations``). A job is used
  only when it is matched reliably: by the job ID the alert context names, or
  as the one failed job of the protected item the context names that
  started within ``JOB_WINDOW_HOURS`` of the alert. Every detail key says
  where it came from in ``detail_sources`` (``alert_rule``, ``alert_context``
  or ``backup_job``): the rule's description is never presented as the job's
  error. Without this detail, or when the lookup is refused, the alert is
  the one it always was (same key, condition, title and resolution).

Each alert names the tracked entity of its resource when the topology
availability tracker follows it (``cloud_alerts.match_entity``: a VM is the
device ``vm:<subscription>:<group>:<name>``, a VPN gateway ``vng:...``, a
load balancer the service ``azure:load_balancer:...``), else it is a
subscription-level alert.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from netcontrol.integrations.azure.collect import resource_uid, rid_of
from netcontrol.integrations.cloud_alerts import (
    alert_event,
    key_part,
    match_entity,
    scope_prefix,
    text,
    utc_text,
)
from netcontrol.integrations.traffic import parse_time

PROVIDER = "azure"
PART_MONITOR = "monitor_alerts"
PART_HEALTH = "resource_health"
PARTS: tuple[tuple[str, str], ...] = (
    (PART_MONITOR, "Azure Monitor fired alerts (metric, log, activity log, Resource Health alert rules)"),
    (PART_HEALTH, "Resource Health: resources Unavailable or Degraded"),
)
ARM_HOST = "management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
ALERTS_API_VERSION = "2019-03-01"
RESOURCE_HEALTH_API_VERSION = "2025-05-01"
ALERTS_PAGE_COUNT = 250
ALERTS_TIME_RANGE = "30d"
BACKUP_API_VERSION = "2024-10-01"
# At most this many failure alerts are looked into per poll (each can cost
# an alert read and a job read), and a job is the alert's only when it
# started this close to the alert.
BACKUP_LOOKUP_LIMIT = 10
JOB_WINDOW_HOURS = 6
_VAULT_TYPE = "microsoft.recoveryservices/vaults"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FAILED_JOB = ("failed", "completedwithwarnings")

# Severity of an Azure Monitor alert: Sev0 (critical) and Sev1 (error) are
# critical, Sev2 (warning) a warning, Sev3 (informational) and Sev4
# (verbose) are listed only.
SEVERITY_MAP = {"Sev0": "critical", "Sev1": "critical", "Sev2": "warning", "Sev3": "info", "Sev4": "info"}
# Resource Health: ``Unknown`` (no health signal) neither opens nor
# resolves an alert; ``Available`` resolves it.
HEALTH_SEVERITY = {"Unavailable": "critical", "Degraded": "warning"}
HEALTH_UNDETERMINED = "Unknown"
_HEALTH_SUFFIX = "/providers/microsoft.resourcehealth/availabilitystatuses/current"

# Snapshot node prefix of each Cloud Visibility kind the map draws as a
# device (``azure.normalize``: ``vm:<sub>:<group>:<name>``...).
_DEVICE_PREFIX = {
    "vm": "vm",
    "nat_gateway": "nat",
    "firewall": "fw",
    "virtual_network_gateway": "vng",
    "expressroute": "er",
    "local_network_gateway": "lng",
}


def alerts_path(subscription_id: str) -> str:
    return (
        f"/subscriptions/{subscription_id}/providers/Microsoft.AlertsManagement/alerts"
        f"?api-version={ALERTS_API_VERSION}&monitorCondition=Fired&timeRange={ALERTS_TIME_RANGE}"
        f"&pageCount={ALERTS_PAGE_COUNT}"
    )


def resource_health_path(subscription_id: str) -> str:
    return (
        f"/subscriptions/{subscription_id}/providers/Microsoft.ResourceHealth/availabilityStatuses"
        f"?api-version={RESOURCE_HEALTH_API_VERSION}"
    )


def candidates(resource_id: Any) -> list[str]:
    """The entity ids an ARM resource ID may have on the map: its Cloud
    Visibility uid (a service) and, for a kind drawn as a device, its node id."""
    uid = resource_uid(text(resource_id, 1000))
    if not uid:
        return []
    kind = uid.split(":", 2)[1]
    found = [uid]
    if kind in _DEVICE_PREFIX:
        found.append(f"{_DEVICE_PREFIX[kind]}:{rid_of(uid)}")
    return found


def health_resource_id(status_id: Any) -> str:
    """The ARM ID of the resource an availability status is about."""
    raw = text(status_id, 1000)
    if raw.lower().endswith(_HEALTH_SUFFIX):
        return raw[: -len(_HEALTH_SUFFIX)]
    return raw


def _resource_name(resource_id: str) -> str:
    return resource_id.rstrip("/").rsplit("/", 1)[-1]


# ── Azure Backup failure detail ──────────────────────────────────────────────


def _ctx_get(context: Any, *names: str) -> Any:
    """The first non-empty value of a context key, whatever its case."""
    if not isinstance(context, dict):
        return None
    lowered = {str(k).lower(): v for k, v in context.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value not in (None, "", [], {}) and not isinstance(value, dict):
            return value
    return None


def alert_short_id(alert: dict) -> str:
    return text(alert.get("id"), 1000).rsplit("/", 1)[-1]


def is_backup_failure(alert: Any) -> bool:
    """A fired, open Azure Backup alert on a Recovery Services vault."""
    if not isinstance(alert, dict):
        return False
    essentials = ((alert.get("properties") or {}).get("essentials")) or {}
    if essentials.get("monitorCondition") != "Fired" or essentials.get("alertState") == "Closed":
        return False
    service = text(essentials.get("monitorService"), 80).lower()
    target_type = text(essentials.get("targetResourceType"), 200).lower()
    return "backup" in service and target_type == _VAULT_TYPE


def vault_id(alert: dict, subscription_id: str) -> str:
    """The ARM ID of the alert's vault when it is one of this subscription's
    (else ``""``: nothing is asked for it)."""
    essentials = ((alert.get("properties") or {}).get("essentials")) or {}
    target = text(essentials.get("targetResource"), 1000)
    low = target.lower()
    head = f"/subscriptions/{subscription_id}/resourcegroups/".lower()
    if not low.startswith(head) or f"/providers/{_VAULT_TYPE}/" not in low:
        return ""
    if any(ch in target for ch in "?#\\") or ".." in target or target.count("/") != 8:
        return ""
    return target


def alert_detail_path(subscription_id: str, alert: dict) -> str:
    short = alert_short_id(alert)
    if not _SAFE_NAME.match(short):
        return ""
    return (
        f"/subscriptions/{subscription_id}/providers/Microsoft.AlertsManagement/alerts/{short}"
        f"?api-version={ALERTS_API_VERSION}"
    )


def backup_job_path(vault: str, job_name: str) -> str:
    return f"{vault}/backupJobs/{job_name}?api-version={BACKUP_API_VERSION}" if _SAFE_NAME.match(job_name) else ""


def backup_jobs_path(vault: str) -> str:
    # No status filter: the matcher accepts every status in _FAILED_JOB (a job
    # that completed with warnings too) and a single-status filter would hide
    # the others; the response is narrowed by _job_failed instead.
    return f"{vault}/backupJobs?api-version={BACKUP_API_VERSION}"


def context_of(alert_body: Any) -> dict:
    """The ``properties.context`` of an alert (from the list or from
    ``Alerts_GetById``); ``{}`` when there is none."""
    if not isinstance(alert_body, dict):
        return {}
    context = (alert_body.get("properties") or {}).get("context")
    return context if isinstance(context, dict) else {}


def context_hints(context: Any) -> dict[str, str]:
    """What an alert context says of the failed job, by field."""
    pairs = (
        ("job_id", ("jobId", "jobName", "backupJobId")),
        (
            "item",
            ("protectedItemName", "backupItemName", "backupItemFriendlyName", "dataSourceFriendlyName", "itemName"),
        ),
        ("operation", ("operation", "operationName")),
        ("error_code", ("errorCode",)),
        ("error_message", ("errorMessage", "errorString", "errorDescription")),
    )
    found: dict[str, str] = {}
    for field, names in pairs:
        value = _ctx_get(context, *names)
        if value is not None:
            found[field] = text(value, 500)
    return found


def _job_props(job: Any) -> dict:
    props = (job.get("properties") if isinstance(job, dict) else None) or {}
    return props if isinstance(props, dict) else {}


def _job_failed(job: Any) -> bool:
    return text(_job_props(job).get("status"), 40).lower() in _FAILED_JOB


def match_job(jobs: list[dict], vault: str, hints: dict[str, str], started_at: str) -> dict | None:
    """The backup job of the alert, only when it is certain: the job named by
    the context's job ID (in this vault, failed), else the one failed job of
    the context's protected item that started near the alert."""
    vault_low = vault.lower() + "/backupjobs/"
    wanted = hints.get("job_id", "")
    if wanted:
        for job in jobs:
            if isinstance(job, dict) and text(job.get("name"), 200).lower() == wanted.lower():
                if text(job.get("id"), 1000).lower().startswith(vault_low) and _job_failed(job):
                    return job
        return None
    item = hints.get("item", "").lower()
    alert_time = parse_time(started_at) if started_at else None
    if not item or alert_time is None:
        return None
    window = timedelta(hours=JOB_WINDOW_HOURS)
    near: list[dict] = []
    for job in jobs:
        if not isinstance(job, dict) or not _job_failed(job):
            continue
        if not text(job.get("id"), 1000).lower().startswith(vault_low):
            continue
        props = _job_props(job)
        if text(props.get("entityFriendlyName"), 200).lower() != item:
            continue
        job_time = parse_time(utc_text(props.get("startTime")))
        if job_time is not None and abs(job_time - alert_time) <= window:
            near.append(job)
    return near[0] if len(near) == 1 else None


def backup_detail(vault: str, rule_description: str, context: dict, job: dict | None) -> dict[str, Any]:
    """The detail keys of a backup failure and where each came from
    (``detail_sources``). The job wins over the alert context for a field
    both give; the rule description is its own key."""
    values: dict[str, tuple[Any, str]] = {}
    if vault:
        values["backup_vault"] = (_resource_name(vault), "alert_rule")
    if rule_description:
        values["rule_description"] = (rule_description, "alert_rule")
    hints = context_hints(context)
    for field, key in (
        ("item", "backup_item"),
        ("operation", "backup_operation"),
        ("job_id", "backup_job_id"),
        ("error_code", "backup_error_code"),
        ("error_message", "backup_error_message"),
    ):
        if hints.get(field):
            values[key] = (hints[field], "alert_context")
    if job:
        props = _job_props(job)
        errors = [e for e in (props.get("errorDetails") or []) if isinstance(e, dict)]
        first = errors[0] if errors else {}
        recommendations: list[str] = []
        for error in errors:
            recommendations += [text(r, 300) for r in (error.get("recommendations") or []) if isinstance(r, str)]
        job_values = {
            "backup_item": props.get("entityFriendlyName"),
            "backup_operation": props.get("operation"),
            "backup_job_id": job.get("name"),
            "backup_job_status": props.get("status"),
            "backup_job_time": utc_text(props.get("startTime")),
            "backup_job_end": utc_text(props.get("endTime")),
            "backup_error_code": text(first.get("errorCode"), 80),
            "backup_error_title": first.get("errorTitle"),
            "backup_error_message": first.get("errorString"),
            "backup_recommendations": recommendations,
        }
        for key, value in job_values.items():
            if value not in (None, "", []):
                values[key] = (value, "backup_job")
    detail: dict[str, Any] = {key: value for key, (value, _) in values.items()}
    if len(values) > (1 if vault else 0) + (1 if rule_description else 0):
        detail["detail_sources"] = [f"{key}={source}" for key, (_, source) in values.items()]
    return detail


BACKUP_JOBS_HINT = (
    "Azure gave no specific reason for this failure. Open the vault's Backup Jobs view in the Azure portal "
    "(Recovery Services vault > Monitoring > Backup jobs) and open the failed job."
)
_SOURCE_LABELS = {"backup_job": "Azure Backup job", "alert_context": "Azure alert", "alert_rule": "Azure alert rule"}
_DEFAULT_SOURCE = "Azure alert"


def backup_evidence(detail: Any, started_at: str = "") -> dict[str, Any] | None:
    """What an Azure Backup failure alert says, by who said it, for the alert
    page and the feed: where it failed (vault, item, operation, job ID,
    time), the error and recommendations Azure reported (never the rule's
    description, never a Plexus suggestion), and, when Azure gave no reason,
    where to look. ``None`` for any alert that is not a backup failure."""
    if not isinstance(detail, dict) or not detail.get("backup_vault"):
        return None
    sources = {}
    for entry in detail.get("detail_sources") or []:
        key, _, source = str(entry).partition("=")
        sources[key] = source

    def field(label: str, key: str, is_time: bool = False) -> dict[str, Any] | None:
        value = detail.get(key)
        if value in (None, "", []):
            return None
        return {
            "label": label, "value": str(value),
            "source": _SOURCE_LABELS.get(sources.get(key, ""), _DEFAULT_SOURCE), "is_time": is_time,
        }

    fields = [
        {"label": "Vault", "value": str(detail["backup_vault"]),
         "source": _SOURCE_LABELS.get(sources.get("backup_vault", ""), _DEFAULT_SOURCE), "is_time": False},
        field("Backup item", "backup_item"),
        field("Operation", "backup_operation"),
        field("Job ID", "backup_job_id"),
        field("Job started", "backup_job_time", is_time=True),
    ]
    if not detail.get("backup_job_time") and started_at:
        fields.append({"label": "Alert fired", "value": started_at, "source": _DEFAULT_SOURCE, "is_time": True})
    error = {
        "code": str(detail.get("backup_error_code") or ""),
        "title": str(detail.get("backup_error_title") or ""),
        "message": str(detail.get("backup_error_message") or ""),
        "source": _SOURCE_LABELS.get(
            sources.get("backup_error_message") or sources.get("backup_error_code") or "", _DEFAULT_SOURCE
        ),
    }
    has_error = bool(error["code"] or error["title"] or error["message"])
    recommendations = [str(r) for r in (detail.get("backup_recommendations") or []) if r]
    return {
        "source": "azure",
        "kind": "backup_failure",
        "fields": [f for f in fields if f],
        "error": error if has_error else None,
        "recommendations": recommendations,
        "rule_description": str(detail.get("rule_description") or ""),
        "has_reason": has_error,
        "jobs_hint": "" if has_error else BACKUP_JOBS_HINT,
    }


def backup_notice(detail: Any) -> str:
    """One short sentence for a notification: what failed and what Azure
    reported, or that it gave no reason; ``""`` for any other alert."""
    ev = backup_evidence(detail)
    if ev is None:
        return ""
    by_label = {f["label"]: f["value"] for f in ev["fields"]}
    parts = [f"{label}: {by_label[label]}" for label in ("Backup item", "Operation", "Job ID") if label in by_label]
    error = ev["error"]
    if error:
        said = " ".join(x for x in (error["code"], error["title"] or error["message"]) if x)
        parts.append(f"Azure reported: {said}")
    else:
        parts.append("Azure gave no specific reason; see the vault's Backup Jobs view")
    return "; ".join(parts)


def monitor_alert_events(
    account_id: int,
    account_name: str,
    subscription_id: str,
    alerts: list[dict],
    index: dict[str, dict],
    enrichment: dict[str, dict] | None = None,
) -> list[dict]:
    """The open alert of every fired, not closed Azure Monitor alert.
    ``enrichment`` maps an alert's short ID to what the poll learned of an
    Azure Backup failure (``{"context": {...}, "job": {...}}``); it only adds
    detail keys: the alert is the same without it."""
    prefix = scope_prefix(PROVIDER, account_id, PART_MONITOR)
    found: list[dict] = []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        essentials = ((alert.get("properties") or {}).get("essentials")) or {}
        if essentials.get("monitorCondition") != "Fired" or essentials.get("alertState") == "Closed":
            continue
        alert_id = text(alert.get("id"), 1000)
        if not alert_id:
            continue
        target = text(essentials.get("targetResource"), 1000)
        entity = match_entity(index, candidates(target)) if target else None
        service = text(essentials.get("monitorService"), 80)
        rule = text(alert.get("name"), 200) or _resource_name(text(essentials.get("alertRule"), 1000))
        severity = text(essentials.get("severity"), 8)
        extra: dict[str, Any] = {}
        if is_backup_failure(alert):
            learned = (enrichment or {}).get(alert_short_id(alert)) or {}
            context = learned.get("context") or context_of(alert)
            extra = backup_detail(
                vault_id(alert, subscription_id), text(essentials.get("description")), context, learned.get("job")
            )
        found.append(
            alert_event(
                key=prefix + key_part(alert_id.rsplit("/", 1)[-1]),
                org_ref=0,
                org_name=account_name,
                condition="azure_monitor_alert",
                title=rule or "Azure Monitor alert",
                message=text(essentials.get("description")) or f"{severity} {service} alert".strip(),
                severity=SEVERITY_MAP.get(severity, "warning"),
                started_at=utc_text(essentials.get("startDateTime")),
                event_type="Azure Monitor alert",
                event_sub_type=f"{service} {severity}".strip(),
                entity=entity,
                entity_name=text(essentials.get("targetResourceName"), 200),
                vendor_event_id=alert_id.rsplit("/", 1)[-1],
                detail={
                    "subscription": subscription_id,
                    "severity": severity,
                    "signal_type": essentials.get("signalType"),
                    "alert_state": essentials.get("alertState"),
                    "monitor_service": service,
                    "target_resource": target,
                    "target_type": essentials.get("targetResourceType"),
                    "resource_group": essentials.get("targetResourceGroup"),
                    "rule": essentials.get("alertRule"),
                    "last_modified": utc_text(essentials.get("lastModifiedDateTime")),
                    **extra,
                },
            )
        )
    return found


def resource_health_events(
    account_id: int,
    account_name: str,
    subscription_id: str,
    statuses: list[dict],
    index: dict[str, dict],
    now: str,
) -> tuple[list[dict], list[str]]:
    """The open alert of every resource ``Unavailable`` or ``Degraded``, and
    the keys of the resources ``Unknown`` (left as they are)."""
    prefix = scope_prefix(PROVIDER, account_id, PART_HEALTH)
    found: list[dict] = []
    unknown: list[str] = []
    for status in statuses:
        if not isinstance(status, dict):
            continue
        resource_id = health_resource_id(status.get("id"))
        if not resource_id:
            continue
        props = status.get("properties") or {}
        state = text(props.get("availabilityState"), 20)
        key = prefix + key_part(resource_id.lower())
        if state == HEALTH_UNDETERMINED:
            unknown.append(key)
            continue
        severity = HEALTH_SEVERITY.get(state)
        if severity is None:
            continue
        entity = match_entity(index, candidates(resource_id))
        found.append(
            alert_event(
                key=key,
                org_ref=0,
                org_name=account_name,
                condition=f"resource_health_{state.lower()}",
                title=f"Resource Health: {state}",
                message=text(props.get("summary")) or text(props.get("title")) or state,
                severity=severity,
                started_at=utc_text(props.get("occuredTime")) or now,
                event_type="Resource Health",
                event_sub_type=text(props.get("reasonType"), 80) or state,
                entity=entity,
                entity_name=_resource_name(resource_id),
                vendor_event_id=text(props.get("healthEventId"), 200),
                detail={
                    "subscription": subscription_id,
                    "resource": resource_id,
                    "state": state,
                    "title": props.get("title"),
                    "reason": props.get("reasonType"),
                    "chronicity": props.get("reasonChronicity"),
                    "reported": utc_text(props.get("reportedTime")),
                    "resolution_eta": utc_text(props.get("resolutionETA")),
                },
                # The resource is down or degraded: the tracker's entity.
                tracker_scope="entity",
            )
        )
    return found, unknown
