"""software.py -- Software version tracker and vulnerability alerts.

What runs what:

* :func:`refresh_software` gathers the software version of every device
  Plexus knows - inventory hosts (what SNMP or SSH stored on the host), the
  UPS behind an APC card (firmware from the monitoring poll), the devices
  of the latest topology collection of every Meraki, Cato, Cisco FMC, Catalyst SD-WAN,
  Panorama, Appgate and OPNsense source, the ESXi hosts and the vCenter of
  every vSphere source (``snapshot_devices``), the version of Windows of
  every Hyper-V server that reports through its agent
  (``hyperv_monitoring.tracked_devices``), and the
  applications of application probes (``netcontrol.integrations.apps``) -
  stores them as the tracked set, records version changes, then matches
  every device against the advisories and opens, reopens or resolves
  alerts. It runs on a schedule, after each
  topology collection, and on **Refresh**.
* Advisories come from five places: entered by hand, imported as JSON,
  synced from Cisco PSIRT (openVuln), which asks Cisco about every distinct
  eligible version of each supported Cisco platform, synced from the
  GitHub repository security advisories of the monitored applications
  (:mod:`software_ghsa`), or generated for release series that are ending
  or end of life (:mod:`software_eol`, source ``lifecycle``). Cisco field
  notices (kind ``field-notice``) are entered by hand or imported only:
  Cisco has no public field notice feed. Every entry may name Cisco bug
  IDs, which the overview search matches.
* When turned on, the advisories' CVE ids are enriched from NVD (CVSS) and
  the CISA KEV catalogue (known exploited); see :mod:`software_cve`.
* A new or reopened alert at or above the configured severity floor is
  handed to the notification channels like a monitoring alert.

Permissions: the ``software`` feature to read, ``software.write`` to
refresh, acknowledge and manage advisories, admin for the settings, the
PSIRT credentials (stored encrypted, write-only) and the feed connectivity
check (:mod:`software_connectivity`).

Object scope: a caller limited to selected inventory groups sees the tracked
devices, history, version changes and alerts of the hosts of those groups
(no organization or account devices), acknowledges the alerts of hosts it
can change, and reads the advisory catalogue, which only unrestricted
callers change; a refresh (every device) is refused to it.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from netcontrol import xlsx
from netcontrol.integrations import apps as app_monitors
from netcontrol.integrations.apc.snmp import STATUS_KIND as UPS_STATUS_KIND
from netcontrol.integrations.meraki.enrich import load_inventory_index
from netcontrol.integrations.pathtrace.source_user import clean_source_user
from netcontrol.integrations.provider_keys import provider_key
from netcontrol.integrations.software.cve_enrichment import CveFeedError
from netcontrol.integrations.software.lifecycle import (
    MAX_WARN_DAYS,
    STATUSES as SERIES_STATUSES,
    WARN_DAYS_SETTING,
    warn_days_setting,
)
from netcontrol.integrations.software.meraki_advisories import (
    FAMILY_PLATFORMS,
    NO_CSAF_NOTE,
    NvdVersionSource,
    advisory_with_meraki_versions,
    families_or_unknown,
    fill_ranges_from_nvd,
)
from netcontrol.integrations.software.psirt import OS_TYPES, AciReleaseUnlisted, PsirtApiError, PsirtClient
from netcontrol.integrations.software.versions import (
    ADVISORY_KINDS,
    APIC_ADVISORY_SOURCE,
    EVERY_VERSION,
    FIELD_NOTICE,
    MERAKI_ADVISORY_SOURCE,
    PLATFORMS,
    SEVERITIES,
    UNCONFIRMED,
    UPS_FIRMWARE_PLATFORM,
    aci_release,
    advisory_match_confidence,
    advisory_matches_search,
    classify_host,
    compare_versions,
    normalize_bug_ids,
    normalize_field_notice_id,
    normalize_severity,
    psirt_release_key,
    psirt_releases,
    sdwan_psirt_eligible,
    severity_at_least,
    snapshot_device_key,
    snapshot_devices,
    validate_version_spec,
    version_affected,
    version_spread,
    version_tokens,
)
from netcontrol.object_scope import (
    filter_rows,
    group_filter,
    refuse_scoped,
    request_scope,
    require_model_write,
    require_row,
    scope_exempt,
    scoped,
)
from netcontrol.payload_cache import JsonPayload, PayloadCache, encoded_json, json_response
from netcontrol.routes import (
    background_jobs,
    hyperv_monitoring,
    notification_channels,
    software_connectivity,
    software_cve,
    software_ghsa,
)
from netcontrol.routes.meraki_topology import latest_snapshots
from netcontrol.routes.shared import _audit, _corr_id, _session_user, admin_session, supervise_task
from netcontrol.routes.software_eol import device_statuses, router as eol_router, sync_lifecycle_advisories
from netcontrol.routes.software_firmware import sync_firmware_advisories
from netcontrol.routes.software_hardware import ENABLED_SETTING as EOX_ALERTS_SETTING, sync_hardware_advisories
from netcontrol.software_export import software_workbook
from netcontrol.telemetry import configure_logging

router = APIRouter()
# The end-of-life entries: under this router, so they share its feature gate.
router.include_router(eol_router)
LOGGER = configure_logging("plexus.software")

_JOB_KIND = "software-psirt-sync"
_refresh_lock = asyncio.Lock()
_psirt_running = False
# Injectable for tests (httpx.MockTransport).
_PSIRT_TRANSPORT: Any = None
# Transport for the Meraki advisories' CSAF documents (tests only).
_CSAF_TRANSPORT: Any = None

DEFAULT_REFRESH_INTERVAL = 6 * 60 * 60
MIN_REFRESH_INTERVAL = 5 * 60
MAX_REFRESH_INTERVAL = 7 * 24 * 60 * 60
DEFAULT_PSIRT_INTERVAL = 24 * 60 * 60
MIN_PSIRT_INTERVAL = 60 * 60
INITIAL_REFRESH_DELAY = 120
# Pages of one Cisco product search for a Meraki family (clamped 1-20).
DEFAULT_MERAKI_MAX_PAGES = 5
MAX_MERAKI_MAX_PAGES = 20

SETTING_DEFAULTS = {
    "refresh_interval_seconds": str(DEFAULT_REFRESH_INTERVAL),
    "notify_enabled": "true",
    "notify_min_severity": "high",
    "psirt_enabled": "false",
    "psirt_client_id": "",
    "psirt_interval_seconds": str(DEFAULT_PSIRT_INTERVAL),
    "meraki_advisories_enabled": "false",
    "meraki_firmware_status_enabled": "true",
    EOX_ALERTS_SETTING: "false",
    "meraki_nvd_enabled": "false",
    "meraki_max_pages": str(DEFAULT_MERAKI_MAX_PAGES),
    WARN_DAYS_SETTING: "60",
    **software_ghsa.SETTING_DEFAULTS,
    **software_connectivity.SETTING_DEFAULTS,
}
_PSIRT_PLATFORMS = {key: entry["psirt"] for key, entry in PLATFORMS.items() if entry.get("psirt")}
_PLATFORM_OF_OS_TYPE = {os_type: key for key, os_type in _PSIRT_PLATFORMS.items()}
# The platforms the Meraki family search feeds (``meraki``: family unknown).
_MERAKI_PLATFORMS = frozenset({*FAMILY_PLATFORMS.values(), "meraki"})
# Settings holding the start time of the last sync in which Cisco answered a
# query of that part (``run_psirt_sync``); never a credential.
PSIRT_LAST_SUCCESS = "psirt_last_success_at"
APIC_LAST_SUCCESS = "psirt_apic_last_success_at"
# Suffix each key with the exact release. A failed check retains the
# release's earlier success timestamp and its stored findings.
ACI_SWITCH_LAST_SUCCESS = "psirt_aci_switch_success:"
ACI_SWITCH_STATUS = "psirt_aci_switch_status:"
APIC_STATUS = "psirt_apic_status"
MERAKI_LAST_SUCCESS = "meraki_last_success_at"
_ADVISORY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,119}$")
# Alert severities the notification channels know.
_NOTIFY_SEVERITY = {"critical": "critical", "high": "critical", "medium": "warning", "low": "info", "info": "info"}
_MAX_IMPORT = 1000
# The open alerts the overview lists, most severe first; with a search they
# are filtered from every open alert first.
_OVERVIEW_ALERT_LIMIT = 500
_SEARCH_ALERT_LIMIT = 100_000

# The /api/software/overview payload per (platform, search, source) query, for
# unrestricted callers only: a scoped caller's payload is filtered by its
# groups, so it is always built and never stored. Writes made here clear it
# (_overview_changed); the TTL bounds writes made elsewhere (lifecycle data,
# alerts acknowledged from another page, another process). A build that
# started before a write does not store what it read (``PayloadCache``).
# Entries keep their JSON body and ETag.
_OVERVIEW_CACHE_TTL_SECONDS = 20.0
_overview_cache: PayloadCache[JsonPayload] = PayloadCache(
    "software-overview", ttl=_OVERVIEW_CACHE_TTL_SECONDS, max_entries=64
)


def _overview_changed() -> None:
    _overview_cache.clear()


invalidate_software_overview = _overview_changed


def _true(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except TypeError, ValueError:
        number = default
    return max(low, min(high, number))


# ── Models ───────────────────────────────────────────────────────────────────


class AdvisoryBody(BaseModel):
    advisory_id: str = Field(min_length=1, max_length=120)
    title: str = Field(default="", max_length=300)
    severity: str = Field(default="medium", max_length=20)
    cvss: float | None = Field(default=None, ge=0, le=10)
    platform: str = Field(default="", max_length=40)
    product_match: str = Field(default="", max_length=120)
    affected_versions: list[str] = Field(default_factory=list, max_length=200)
    fixed_versions: list[str] = Field(default_factory=list, max_length=200)
    cves: list[str] = Field(default_factory=list, max_length=200)
    url: str = Field(default="", max_length=500)
    published: str = Field(default="", max_length=40)
    summary: str = Field(default="", max_length=4000)
    enabled: bool = True
    # "admin": the severity is the administrator's and CVE enrichment keeps
    # it; "default": enrichment may set it. Omitted: inferred (see
    # ``_severity_source``).
    severity_source: Literal["admin", "default"] | None = None
    # "field-notice": a Cisco field notice, whose ID is its FN number. On an
    # edit, omitted keeps the stored kind.
    kind: Literal["advisory", "field-notice"] = "advisory"
    # Cisco bug IDs (CSCwf67316). On an edit, omitted keeps the stored ones.
    bug_ids: list[str] = Field(default_factory=list, max_length=200)


class AdvisoryImportBody(BaseModel):
    advisories: list[AdvisoryBody] = Field(max_length=_MAX_IMPORT)


class SettingsBody(BaseModel):
    refresh_interval_seconds: int | None = None
    notify_enabled: bool | None = None
    notify_min_severity: str | None = Field(default=None, max_length=20)
    psirt_enabled: bool | None = None
    psirt_client_id: str | None = Field(default=None, max_length=200)
    # Write-only: omitted keeps the stored secret, "" clears it.
    psirt_client_secret: str | None = Field(default=None, max_length=400)
    psirt_interval_seconds: int | None = None
    # Also ask Cisco about the Meraki families of the tracked devices.
    meraki_advisories_enabled: bool | None = None
    meraki_firmware_status_enabled: bool | None = None
    meraki_eox_alerts_enabled: bool | None = None
    meraki_nvd_enabled: bool | None = None
    meraki_max_pages: int | None = None
    # Days before a release series' end of life that it counts as ending.
    eol_warn_days: int | None = None
    # NVD / CISA KEV enrichment (``software_cve``). The API key is
    # write-only: omitted keeps it, "" clears it. A URL "" means the default.
    cve_enrichment_enabled: bool | None = None
    nvd_api_key: str | None = Field(default=None, max_length=200)
    nvd_base_url: str | None = Field(default=None, max_length=500)
    kev_url: str | None = Field(default=None, max_length=500)
    # GitHub security advisories of the monitored applications (no token).
    ghsa_enabled: bool | None = None
    # The Plexus server's address on its network, where the connectivity
    # check's path traces start ("" clears it).
    connectivity_source_address: str | None = Field(default=None, max_length=64)
    # The user the network knows the server's traffic by (a name or an
    # e-mail), whom the traces are from ("" clears it).
    connectivity_source_user: str | None = Field(default=None, max_length=256)


class SourcesCheckBody(BaseModel):
    # Replace (and are saved as) the stored source address and user; omitted
    # uses the stored one, "" clears it.
    source_address: str | None = Field(default=None, max_length=64)
    source_user: str | None = Field(default=None, max_length=256)


def _severity_source(body: AdvisoryBody, existing: dict | None, severity: str) -> str:
    """Where an advisory's severity comes from after an administrator's
    create, edit or import: the body's ``severity_source`` when given;
    otherwise ``admin`` when the body sets a severity (on an edit: one that
    differs from the stored one), else ``default`` (a create or import) or
    the stored source (an edit)."""
    if body.severity_source:
        return body.severity_source
    if existing is None:
        return "admin" if "severity" in body.model_fields_set else "default"
    if "severity" in body.model_fields_set and severity != existing.get("severity"):
        return "admin"
    return str(existing.get("severity_source") or "default")


def _clean_advisory(body: AdvisoryBody, kind: str | None = None) -> dict[str, Any]:
    """The catalogue entry of an administrator's create, edit or import, of
    ``kind`` (default: the body's). A field notice's ID is its ``FN``
    number; bug IDs are stored in Cisco's spelling, each once."""
    kind = kind or body.kind
    if kind == FIELD_NOTICE:
        advisory_id = normalize_field_notice_id(body.advisory_id)
        if not advisory_id:
            raise HTTPException(
                status_code=400, detail="advisory_id must be a Cisco field notice number such as FN74035"
            )
    else:
        advisory_id = body.advisory_id.strip()
        if not _ADVISORY_ID_RE.match(advisory_id):
            raise HTTPException(
                status_code=400, detail="advisory_id may only contain letters, digits, '.', '_', ':' and '-'"
            )
    bug_ids, invalid = normalize_bug_ids(body.bug_ids)
    if invalid:
        raise HTTPException(
            status_code=400, detail=f"Bug ID {invalid[0][:40]!r} is not a Cisco bug ID such as CSCwf67316"
        )
    platform = body.platform.strip().lower()
    if platform and platform not in PLATFORMS:
        raise HTTPException(status_code=400, detail=f"Unknown platform {platform!r}")
    specs = [spec.strip() for spec in body.affected_versions if spec and spec.strip()]
    if not specs:
        raise HTTPException(status_code=400, detail="At least one affected version is required")
    for spec in specs:
        problem = validate_version_spec(spec)
        if problem:
            raise HTTPException(status_code=400, detail=f"Affected version {spec!r}: {problem}")
    if EVERY_VERSION in specs and not platform and not body.product_match.strip():
        # "*" alone with nothing else would match every device Plexus tracks.
        raise HTTPException(
            status_code=400, detail="An affected version of * (every version) needs a platform or a model"
        )
    url = body.url.strip()
    if url and not url.lower().startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="url must start with https:// or http://")
    return {
        "advisory_id": advisory_id,
        "source": "manual",
        "title": body.title.strip() or advisory_id,
        "severity": normalize_severity(body.severity),
        "cvss": body.cvss,
        "platform": platform,
        "product_match": body.product_match.strip(),
        "affected_versions": specs,
        "fixed_versions": [v.strip() for v in body.fixed_versions if v and v.strip()],
        "cves": [c.strip().upper() for c in body.cves if c and c.strip()],
        "url": url,
        "published": body.published.strip(),
        "summary": body.summary.strip(),
        "enabled": body.enabled,
        "kind": kind,
        "bug_ids": bug_ids,
    }


# ── Settings ─────────────────────────────────────────────────────────────────


async def _settings() -> dict[str, str]:
    raw = {**SETTING_DEFAULTS, **await db.get_software_settings()}
    return raw


def _admin_settings(raw: dict[str, str]) -> dict[str, Any]:
    """The settings view of the admin settings routes: the public view and
    the connectivity check's source address and user (the server's own
    address and identity, kept out of the overview every reader gets)."""
    return {**_public_settings(raw), **software_connectivity.public_settings(raw)}


def _public_settings(raw: dict[str, str]) -> dict[str, Any]:
    return {
        "refresh_interval_seconds": _clamp(
            raw.get("refresh_interval_seconds"), DEFAULT_REFRESH_INTERVAL, MIN_REFRESH_INTERVAL, MAX_REFRESH_INTERVAL
        ),
        "notify_enabled": _true(raw.get("notify_enabled")),
        "notify_min_severity": normalize_severity(raw.get("notify_min_severity"), "high"),
        "psirt_enabled": _true(raw.get("psirt_enabled")),
        "psirt_client_id": raw.get("psirt_client_id") or "",
        "has_psirt_secret": bool(raw.get("psirt_client_secret_enc")),
        "psirt_interval_seconds": _clamp(
            raw.get("psirt_interval_seconds"), DEFAULT_PSIRT_INTERVAL, MIN_PSIRT_INTERVAL, MAX_REFRESH_INTERVAL * 4
        ),
        "meraki_advisories_enabled": _true(raw.get("meraki_advisories_enabled")),
        "meraki_firmware_status_enabled": _true(raw.get("meraki_firmware_status_enabled")),
        "meraki_eox_alerts_enabled": _true(raw.get(EOX_ALERTS_SETTING)),
        "meraki_nvd_enabled": _true(raw.get("meraki_nvd_enabled")),
        "meraki_max_pages": _clamp(raw.get("meraki_max_pages"), DEFAULT_MERAKI_MAX_PAGES, 1, MAX_MERAKI_MAX_PAGES),
        "psirt_last_sync_at": raw.get("psirt_last_sync_at") or "",
        "psirt_last_sync_status": raw.get("psirt_last_sync_status") or "",
        "psirt_last_sync_message": raw.get("psirt_last_sync_message") or "",
        "psirt_platforms": sorted(_PSIRT_PLATFORMS),
        "last_refresh_at": raw.get("last_refresh_at") or "",
        "eol_warn_days": warn_days_setting(raw.get(WARN_DAYS_SETTING)),
        **software_cve.public_settings(raw),
        **software_ghsa.public_settings(raw),
    }


# ── Collection ───────────────────────────────────────────────────────────────


async def collect_software_entries() -> list[dict[str, Any]]:
    """The tracked set: one entry per device with a known version.

    A topology device that is also an inventory host is listed once, under
    the collection (the controller knows the exact firmware) with the host
    attached; the host's own row is skipped.
    """
    entries: list[dict[str, Any]] = []
    claimed_hosts: set[int] = set()
    inventory = None
    for org_ref, snapshot in await latest_snapshots():
        # A snapshot stored under a legacy key (migration 0070 renamed the
        # stored rows, not the snapshots) keys its devices as the current one.
        provider = provider_key(snapshot.get("provider")) or "meraki"
        org_name = str((snapshot.get("org") or {}).get("name") or "")
        for device in snapshot_devices(snapshot, provider):
            host_id = device.get("host_id")
            if provider == "cisco_aci":
                # Imports may postdate the snapshot. Fabric addresses and node
                # names can recur across sources; only use the explicit link.
                if inventory is None:
                    inventory = await load_inventory_index()
                host = inventory.match_source(provider, org_ref, device["node_id"])
                host_id = host["id"] if host else None
            # Absent from a snapshot collected before the status was read: ''.
            eox = device.get("hardware_eox") or {}
            if host_id:
                claimed_hosts.add(int(host_id))
            entries.append(
                {
                    "device_key": snapshot_device_key(provider, org_ref, device),
                    **({"access_revision": (snapshot.get("collection") or {}).get("access_revision", 0)}
                       if provider == "cisco_aci" else {}),
                    "source": provider,
                    "org_ref": org_ref,
                    "host_id": int(host_id) if host_id else None,
                    "name": device["name"],
                    "model": device["model"],
                    "serial": device["serial"],
                    "site": device["site"],
                    "org_name": org_name,
                    "platform": device["platform"],
                    "version": device["version"],
                    "raw_version": device["raw_version"],
                    "major_upgrade": device.get("major_upgrade") or "",
                    "eox_status": str(eox.get("status") or ""),
                    "eox_end_of_sale": str(eox.get("end_of_sale") or ""),
                    "eox_end_of_support": str(eox.get("end_of_support") or ""),
                }
            )
    # A Hyper-V server: the version of Windows its agent reports. Like a
    # collected device it stands for its inventory host, which is listed once.
    for device in await hyperv_monitoring.tracked_devices():
        claimed_hosts.add(int(device["host_id"]))
        entries.append(device)
    for host in await db.list_hosts_for_software():
        if host["id"] in claimed_hosts:
            continue
        platform, version = classify_host(host.get("device_type"), host.get("model"), host.get("software_version"))
        if not version:
            continue
        entries.append(
            {
                "device_key": f"host:{host['id']}",
                "source": "inventory",
                "org_ref": 0,
                "host_id": host["id"],
                "name": host.get("hostname") or host.get("ip_address") or f"host {host['id']}",
                "model": host.get("model") or "",
                "serial": host.get("serial_number") or "",
                "site": host.get("group_name") or "",
                "org_name": "",
                "platform": platform,
                "version": version,
                "raw_version": host.get("software_version") or "",
            }
        )
    # An APC UPS host: the UPS behind the card is a device of its own, with
    # the firmware the monitoring poll last read (the host is the card).
    for row in await db.list_host_vendor_status(UPS_STATUS_KIND):
        status = row.get("status") or {}
        version = str(status.get("firmware_version") or "")
        # ``reader``: another maker's unit kept under the same kind
        # (netcontrol/power_units.py); its host's own version is its entry.
        if row["host_id"] in claimed_hosts or not version or status.get("reader"):
            continue
        entries.append(
            {
                "device_key": f"host:{row['host_id']}:ups",
                "source": "inventory",
                "org_ref": 0,
                "host_id": row["host_id"],
                "name": f"{row.get('hostname') or row.get('ip_address') or 'host ' + str(row['host_id'])} (UPS)",
                "model": str(status.get("model") or ""),
                "serial": str(status.get("serial") or ""),
                "site": row.get("group_name") or "",
                "org_name": "",
                "platform": UPS_FIRMWARE_PLATFORM,
                "version": version,
                "raw_version": str(status.get("firmware") or ""),
            }
        )
    # An application probe: the application and the components it reports
    # (``probe:<id>``, ``probe:<id>:<component>``), linked to the probe's
    # inventory host when it has one (object scope), never claiming it.
    for probe in await db.list_synthetic_probes():
        entries.extend(app_monitors.tracked_devices(probe))
    return entries


async def _notify(alerts: list[dict], raw_settings: dict[str, str]) -> int:
    """Hand new alerts to the notification channels. Never raises."""
    if not alerts or not _true(raw_settings.get("notify_enabled")):
        return 0
    floor = normalize_severity(raw_settings.get("notify_min_severity"), "high")
    devices = {d["device_key"]: d for d in await db.list_software_versions()}
    advisories = {a["advisory_id"]: a for a in await db.list_software_advisories()}
    sent = 0
    for alert in alerts:
        # Check the evaluated match as well as the current advisory below:
        # a feed may have changed the range since the alert was evaluated.
        if alert.get("match_confidence") == UNCONFIRMED or not severity_at_least(alert["severity"], floor):
            continue
        device = devices.get(alert["device_key"]) or {}
        advisory = advisories.get(alert["advisory_id"]) or {}
        if advisory and advisory_match_confidence(advisory) == UNCONFIRMED:
            continue  # the affected version is not stated: shown, never sent
        label = PLATFORMS.get(device.get("platform") or "", PLATFORMS["other"])["label"]
        fixed = advisory.get("fixed_versions") or []
        bug_ids = advisory.get("bug_ids") or []
        entry = alert["advisory_id"]
        if advisory.get("kind") == FIELD_NOTICE:
            entry = f"field notice {entry}"
        message = (
            f"{device.get('name') or alert['device_key']} ({device.get('model') or 'unknown model'}) runs "
            f"{label} {device.get('version') or '?'}, affected by {entry}: "
            f"{advisory.get('title') or alert['advisory_id']} [{alert['severity']}]"
        )
        if fixed:
            message += f" - fixed in {', '.join(fixed[:3])}"
        if bug_ids:
            message += f" - bug IDs {', '.join(bug_ids[:3])}"
        if advisory.get("known_exploited"):
            added = advisory.get("kev_date_added")
            message += " - known exploited (CISA KEV" + (f", added {added})" if added else ")")
        event = {
            "alert_id": f"software-{alert['id']}",
            "host_id": device.get("host_id"),
            "hostname": device.get("name") or "",
            "poll_id": None,
            "rule_id": None,
            "alert_type": "software_vulnerability",
            "metric": f"software: {alert['advisory_id']}",
            "message": message,
            "severity": _NOTIFY_SEVERITY.get(alert["severity"], "warning"),
            "value": advisory.get("cvss"),
            "threshold": None,
            "dedup_key": f"software:{alert['device_key']}:{alert['advisory_id']}",
            "channel_ids": "",
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        try:
            await notification_channels.on_alert_created(event)
            sent += 1
        except Exception as exc:  # noqa: BLE001 - delivery must never break the refresh
            LOGGER.warning("software: notification failed for alert %s: %s", alert["id"], type(exc).__name__)
    return sent


async def evaluate_software_alerts(
    *, notify: bool = True, renotify_advisories: set[str] | None = None
) -> dict[str, Any]:
    """Match every tracked device against the enabled advisories and bring
    the alerts up to date. ``renotify_advisories``: advisories that have
    just become known exploited, whose open alerts are notified again
    (CVE enrichment)."""
    result = await db.sync_software_alerts(None)
    _overview_changed()
    notified = 0
    to_notify = [*result["new"], *result["reopened"], *result["escalated"]]
    if notify and renotify_advisories:
        listed = {alert["id"] for alert in to_notify}
        to_notify.extend(
            alert
            for alert in await db.list_software_alerts(include_resolved=False, limit=100_000)
            if alert["advisory_id"] in renotify_advisories and alert["id"] not in listed
        )
    if notify and to_notify:
        notified = await _notify(to_notify, await _settings())
    return {
        "open": result["open"],
        "new": len(result["new"]),
        "reopened": len(result["reopened"]),
        "resolved": result["resolved"],
        "notified": notified,
    }


async def refresh_software(*, notify: bool = True) -> dict[str, Any]:
    """Collect, store, match, alert. One at a time."""
    async with _refresh_lock:
        revisions = await db.aci_access_revisions()
        entries = await collect_software_entries()
        # A full replacement can both reintroduce obsolete devices and
        # remove newly visible ones. Fence the whole publication, including
        # sources whose previous login now yields no snapshot.
        observed = {d["org_ref"]: d["access_revision"] for d in entries if d["source"] == "cisco_aci"}
        async with db.aci_monitoring_lock(set(revisions) | set(observed)):
            if revisions != await db.aci_access_revisions() or not observed.items() <= revisions.items():
                raise HTTPException(status_code=409, detail="Cisco ACI access changed. Refresh software versions again.")
            result = await db.replace_software_versions(entries)
        # The end-of-life advisories of the series the devices now run.
        result["lifecycle"] = await sync_lifecycle_advisories()
        result["firmware"] = await sync_firmware_advisories()
        result["hardware"] = await sync_hardware_advisories()
        result["alerts"] = await evaluate_software_alerts(notify=notify)
        await db.set_software_settings(
            {
                "last_refresh_at": result["refreshed_at"],
                "last_refresh_summary": json.dumps(
                    {key: result[key] for key in ("devices", "added", "changed", "removed")}
                ),
            }
        )
        _overview_changed()
        return result


async def _sync_hardware_alerts() -> None:
    """The Meraki end-of-support advisories and the alerts, up to date. Under
    the refresh lock: a refresh that read the old settings or monitoring
    choices cannot write its advisories after these."""
    async with _refresh_lock:
        await sync_hardware_advisories()
        await evaluate_software_alerts(notify=True)


async def refresh_after_monitoring_choice() -> None:
    """Called when a choice of what is monitored was saved: the end-of-support
    alert of a device no longer monitored closes now. Never raises."""
    try:
        if str((await db.get_software_settings()).get(EOX_ALERTS_SETTING) or "").lower() != "true":
            return
        await _sync_hardware_alerts()
    except Exception as exc:  # noqa: BLE001 - the choice is already stored; the next refresh catches up
        LOGGER.warning("software: refresh after a monitoring choice failed: %s", type(exc).__name__, exc_info=True)


async def refresh_after_collection() -> None:
    """Called when a topology collection or an inventory discovery sync was
    stored, or one host's version was recorded. Never raises."""
    try:
        result = await refresh_software(notify=True)
        LOGGER.info(
            "software: refreshed after collection - %d devices, %d changed, %d open alerts",
            result["devices"],
            result["changed"],
            result["alerts"]["open"],
        )
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("software: refresh after collection failed: %s", type(exc).__name__, exc_info=True)


async def record_host_version(host_id: int, version: str) -> bool:
    """Store the version one device was just seen running on its inventory
    host, and bring the tracker and its alerts along.

    The host is the record the Inventory page, this tracker, reports and
    the API all read, so a caller that read a device outside a discovery
    sync (the upgrade tool, after a verified upgrade) writes it here rather
    than keeping a copy of its own. Returns whether the host changed: the
    release the host already has, however it is spelled, costs one read.
    """
    if not version_tokens(version):
        return False
    host = await db.get_host(host_id)
    if not host or compare_versions(host.get("software_version"), version) == 0:
        return False
    await db.update_host_device_info(host_id, host.get("model") or "", str(version).strip())
    await refresh_after_collection()
    return True


# ── Cisco PSIRT sync ─────────────────────────────────────────────────────────


def _psirt_error_message(exc: PsirtApiError) -> str:
    # ``detail`` is the message Cisco answered with.
    detail = f": {exc.detail}" if exc.detail else ""
    if exc.status_code in (401, 403):
        return f"Cisco PSIRT rejected the client ID or secret (HTTP {exc.status_code}){detail}"
    if exc.status_code == 0:
        return f"{exc}{detail}"
    return f"Cisco PSIRT API error (HTTP {exc.status_code}){detail}"


def _psirt_client(client_id: str, secret: str) -> PsirtClient:
    return PsirtClient(client_id, secret, transport=_PSIRT_TRANSPORT)


async def _psirt_credentials() -> tuple[str, str]:
    raw = await db.get_software_settings()
    client_id = (raw.get("psirt_client_id") or "").strip()
    secret_enc = raw.get("psirt_client_secret_enc") or ""
    if not client_id or not secret_enc:
        raise HTTPException(status_code=400, detail="Store a Cisco PSIRT client ID and secret first")
    from routes.crypto import decrypt

    try:
        return client_id, decrypt(secret_enc)
    except RuntimeError as exc:
        # Stored under another encryption key (or damaged): say how to fix it.
        LOGGER.warning("software: the stored Cisco PSIRT client secret cannot be decrypted: %s", exc)
        raise HTTPException(
            status_code=400, detail="The stored Cisco PSIRT client secret cannot be decrypted; enter it again"
        ) from exc


def _psirt_targets(devices: list[dict]) -> list[tuple[str, str]]:
    """Distinct ``(os_type, version)`` pairs Cisco can be asked about."""
    targets = {
        (_PSIRT_PLATFORMS[d["platform"]], d["version"])
        for d in devices
        if d.get("platform") in _PSIRT_PLATFORMS
        and d.get("version")
        and (d.get("source") != "cisco_sdwan" or sdwan_psirt_eligible(d))
        and (d["platform"] != "aci-switch" or aci_release(d))
    }
    return sorted(targets)


def _meraki_queries(devices: list[dict]) -> list[tuple[str, str]]:
    """``(platform, search text)`` for each Meraki family with a tracked version."""
    texts = {platform: f"Meraki {family.upper()}" for family, platform in FAMILY_PLATFORMS.items()}
    texts["meraki"] = "Meraki"  # devices whose family is unknown (CW and newer types)
    tracked = sorted({d["platform"] for d in devices if d.get("platform") in texts and d.get("version")})
    return [(platform, texts[platform]) for platform in tracked]


async def _store_meraki_advisory(
    advisory: dict[str, Any], stored: dict[str, dict], nvd: NvdVersionSource | None = None
) -> int:
    """Store one Meraki advisory answered by the product search, one record
    per family it names (``<id>:<platform>`` when it names several, each
    family having its own affected versions; the plain ID for one), by ID, so
    a second run replaces rather than adds. Returns the records written."""
    base = advisory["advisory_id"]
    found = await advisory_with_meraki_versions(advisory, transport=_CSAF_TRANSPORT)
    if nvd is not None:
        # Second source: only families the CSAF left without a range.
        found = await fill_ranges_from_nvd(found, advisory, nvd)
    platforms = found["platforms"]
    # No document (a timeout, a 5xx): what is stored from an earlier good fetch
    # stays, rather than being rewritten with every version affected.
    fetch_failed = found.get("note") == NO_CSAF_NOTE
    wanted: dict[str, str] = {}
    # The plain ID belongs to a record of another source (an advisory that
    # also covers IOS XE, say) when one exists: never replace it.
    plain_taken = stored.get(base, {}).get("source", MERAKI_ADVISORY_SOURCE) != MERAKI_ADVISORY_SOURCE
    for platform, item in platforms.items():
        advisory_id = f"{base}:{platform}" if len(platforms) > 1 or plain_taken else base
        wanted[advisory_id] = platform
        if not _ADVISORY_ID_RE.match(advisory_id):
            continue
        existing = stored.get(advisory_id)
        fixed = item["fixed_versions"] or ([] if advisory_id != base else advisory.get("fixed_versions") or [])
        affected = item["affected_versions"]
        product_match = item.get("product_match") or ""
        if (
            fetch_failed
            and existing
            and existing.get("source") == MERAKI_ADVISORY_SOURCE
            and existing.get("affected_versions") not in ([], [EVERY_VERSION])
            and item.get("match_confidence") == UNCONFIRMED
        ):
            affected = existing["affected_versions"]
            fixed = existing.get("fixed_versions") or fixed
            product_match = existing.get("product_match") or product_match
        record = await db.upsert_software_advisory(
            {
                **advisory,
                "advisory_id": advisory_id,
                "source": MERAKI_ADVISORY_SOURCE,
                "platform": platform,
                "product_match": product_match,
                "affected_versions": affected,
                "fixed_versions": fixed,
                "bug_ids": normalize_bug_ids(advisory.get("bug_ids") or [])[0],
                "severity_source": "vendor",
                # An administrator's switch-off survives the sync.
                "enabled": existing.get("enabled", True) if existing else True,
            }
        )
        if record:
            stored[advisory_id] = record
    # A record of an earlier run under the other spelling of the ID is stale
    # (not judged on a failed fetch, which cannot say which families it names).
    for advisory_id, record in list(stored.items()):
        if (
            not fetch_failed
            and record.get("source") == MERAKI_ADVISORY_SOURCE
            and (advisory_id == base or advisory_id.startswith(f"{base}:"))
            and advisory_id not in wanted
        ):
            await db.delete_software_advisory(advisory_id)
            del stored[advisory_id]
    return len(wanted)


async def _sync_meraki_advisories(
    client: PsirtClient,
    devices: list[dict],
    max_pages: int,
    errors: list[str],
    job_id: str,
    done: int,
    nvd: NvdVersionSource | None = None,
) -> tuple[int, int]:
    """Ask Cisco for the advisories of each tracked Meraki family and store
    them. A failed query only skips its family. Returns the records written and
    the searches Cisco answered."""
    stored = {a["advisory_id"]: a for a in await db.list_software_advisories()}
    seen: set[str] = set()
    written = 0
    answered = 0
    for platform, text in _meraki_queries(devices):
        background_jobs.update_progress(job_id, done=done, current=text)
        done += 1
        try:
            advisories = await client.advisories_by_product(text, max_pages=max_pages)
        except PsirtApiError as exc:
            errors.append(f"{text}: {_psirt_error_message(exc)}")
            if exc.status_code in (401, 403):
                break
            continue
        answered += 1
        for advisory in advisories:
            # The search is a wildcard: keep what names this family (or, for the
            # family-unknown search, names Meraki with no family).
            named = [platform in families_or_unknown(name) for name in advisory.get("product_names") or []]
            if not any(named) or advisory["advisory_id"] in seen:
                continue
            seen.add(advisory["advisory_id"])
            written += await _store_meraki_advisory(advisory, stored, nvd)
    return written, answered


async def _meraki_nvd_source(raw: dict[str, str], stack: AsyncExitStack, errors: list[str]) -> NvdVersionSource | None:
    """NVD as the second source of Meraki version ranges: only when the
    Meraki NVD setting and CVE enrichment are both on (no request is made
    otherwise). A refused address or unreadable key skips it and says why."""
    if not _true(raw.get("meraki_nvd_enabled")):
        return None
    try:
        opened = await software_cve.open_nvd_client(raw)
    except CveFeedError as exc:
        errors.append(f"NVD: {exc}")
        return None
    if opened is None:
        return None
    client, budget = opened
    await stack.enter_async_context(client)
    return NvdVersionSource(client.fetch, budget)


async def _sync_apic_advisories(client: PsirtClient) -> int:
    """Keep product candidates separate from version answers, even for a shared Cisco ID."""
    written = 0
    for item in await client.apic_advisories():
        key = f"{item['advisory_id']}:aci-apic"
        existing = await db.get_software_advisory(key)
        if existing and (
            existing["source"] != APIC_ADVISORY_SOURCE or existing["affected_versions"] != [EVERY_VERSION]
        ):
            # An operator has supplied reviewed affected versions.
            continue
        await db.upsert_software_advisory({
            **item, "advisory_id": key, "source": APIC_ADVISORY_SOURCE, "platform": "aci-apic",
            "affected_versions": [EVERY_VERSION], "fixed_versions": [],
            "bug_ids": normalize_bug_ids(item.get("bug_ids") or [])[0], "severity_source": "vendor",
        }, merge_lists=True)
        written += 1
    return written


async def run_psirt_sync(job_id: str, user: str, *, cisco_versions: bool = True) -> dict[str, Any]:
    """Ask Cisco PSIRT about every tracked Cisco version and store the
    advisories it answers with, then re-evaluate the alerts. With
    ``cisco_versions`` off only the Meraki product searches run (the scheduled
    pass when the Cisco PSIRT sync itself is switched off)."""
    global _psirt_running
    _psirt_running = True
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    errors: list[str] = []
    found = 0
    apic_found = 0
    meraki_found = 0
    # Which parts asked Cisco and were answered: the advisory coverage of the overview
    # shows the time of the last such run of each (``_advisory_coverage``).
    succeeded: dict[str, str] = {}
    aci_status: dict[str, str] = {}
    meraki_queries: list[tuple[str, str]] = []
    targets: list[tuple[str, str]] = []
    status = "completed"
    try:
        client_id, secret = await _psirt_credentials()
        devices = await db.list_software_versions()
        targets = _psirt_targets(devices) if cisco_versions else []
        apic = cisco_versions and any(d.get("platform") == "aci-apic" and aci_release(d) for d in devices)
        aci_status = {ACI_SWITCH_STATUS + v: "aci_check_failed" for os_type, v in targets if os_type == "aci"}
        if apic:
            aci_status[APIC_STATUS] = "aci_check_failed"
        raw_settings = await _settings()
        meraki_on = _true(raw_settings.get("meraki_advisories_enabled"))
        if meraki_on:
            meraki_queries = _meraki_queries(devices)
        total = len(targets) + int(apic) + len(meraki_queries)
        background_jobs.update_progress(job_id, phase="querying", done=0, total=total)
        async with _psirt_client(client_id, secret) as client:
            # A refused login fails the whole sync; a failed query only skips its version.
            await client.authenticate()
            # Counted, not inferred from the errors: a refused query ends the
            # loop, so the ones after it have neither an answer nor an error.
            answered = 0
            for index, (os_type, version) in enumerate(targets):
                background_jobs.update_progress(job_id, done=index, current=f"{os_type} {version}")
                try:
                    advisories = await client.advisories_by_version(os_type, version)
                except PsirtApiError as exc:
                    errors.append(f"{os_type} {version}: {_psirt_error_message(exc)}")
                    if isinstance(exc, AciReleaseUnlisted):
                        aci_status[ACI_SWITCH_STATUS + version] = "aci_unlisted"
                    if exc.status_code in (401, 403):
                        break
                    continue
                answered += 1
                os_platform = _PLATFORM_OF_OS_TYPE[os_type]
                if os_type == "aci":
                    succeeded[ACI_SWITCH_LAST_SUCCESS + version] = started
                    aci_status[ACI_SWITCH_STATUS + version] = "ok"
                for advisory in advisories:
                    if os_type == "aci":
                        # A shared Cisco ID can list different fixes for other
                        # operating systems. Do not mix their version lists.
                        advisory = {**advisory, "advisory_id": f"{advisory['advisory_id']}:aci-switch", "fixed_versions": []}
                    existing = await db.get_software_advisory(advisory["advisory_id"])
                    if os_type == "aci" and existing and existing["source"] != "cisco-psirt":
                        continue
                    if existing and existing.get("source") == MERAKI_ADVISORY_SOURCE:
                        # The Meraki part stored this ID first. It keeps its
                        # own record (moved to the per-family ID the Meraki
                        # part uses when the plain ID is taken); the IOS
                        # answer gets a record of its own: never merge into
                        # it or blank its platform.
                        moved = f"{existing['advisory_id']}:{existing.get('platform') or 'meraki'}"
                        # A rename, not a copy: the KEV fields and the alerts
                        # (acknowledged ones included) stay with the record.
                        await db.rename_software_advisory(existing["advisory_id"], moved)
                        existing = None
                    platform = os_platform
                    if existing and existing.get("platform") != os_platform:
                        # Answered for more than one platform (now or by an
                        # earlier sync): keep one shared catalogue ID. The
                        # per-query evidence below survives this merge.
                        platform = ""
                    await db.upsert_software_advisory(
                        {
                            **advisory,
                            "source": "cisco-psirt",
                            "platform": platform,
                            "affected_versions": [version],
                            "psirt_releases": [psirt_release_key(os_platform, version)],
                            # Cisco's bugIDs in its spelling; merged across versions.
                            "bug_ids": normalize_bug_ids(advisory.get("bug_ids") or [])[0],
                            # Cisco's Security Impact Rating: enrichment keeps it.
                            "severity_source": "vendor",
                        },
                        merge_lists=True,
                    )
                    found += 1
            # With nothing to ask or nothing answered, the time of an earlier
            # sync stays.
            if answered:
                succeeded[PSIRT_LAST_SUCCESS] = started
            if apic:
                background_jobs.update_progress(job_id, done=len(targets), current="Cisco APIC")
                try:
                    apic_found = await _sync_apic_advisories(client)
                    succeeded[APIC_LAST_SUCCESS] = started
                    aci_status[APIC_STATUS] = "ok"
                except PsirtApiError as exc:
                    errors.append(f"APIC: {_psirt_error_message(exc)}")
            if meraki_queries:
                async with AsyncExitStack() as stack:
                    nvd = await _meraki_nvd_source(raw_settings, stack, errors)
                    meraki_found, meraki_answered = await _sync_meraki_advisories(
                        client,
                        devices,
                        _clamp(raw_settings.get("meraki_max_pages"), DEFAULT_MERAKI_MAX_PAGES, 1, MAX_MERAKI_MAX_PAGES),
                        errors,
                        job_id,
                        len(targets) + int(apic),
                        nvd,
                    )
                    if meraki_answered:
                        succeeded[MERAKI_LAST_SUCCESS] = started
                    if nvd is not None:
                        errors.extend(nvd.errors[:5])
        background_jobs.update_progress(job_id, phase="matching", done=total)
        alerts = await evaluate_software_alerts(notify=True)
        if errors:
            status = "partial"
        parts: list[str] = []
        # Skipped Cisco version queries are left out: "0 checked" reads as a failure.
        if cisco_versions:
            parts.append(f"{answered} version(s) checked, {found} advisory match(es)")
        if apic:
            parts.append(f"{apic_found} APIC product advisory record(s)")
        if meraki_queries:
            parts.append(f"{len(meraki_queries)} Meraki family search(es), {meraki_found} Meraki advisory record(s)")
        if errors:
            parts.append(f"{len(errors)} query failure(s)")
        message = ", ".join(parts) or "No Meraki devices to check"
        result = {
            "versions_checked": answered,
            "advisories": found,
            "apic_advisories": apic_found,
            "meraki_advisories": meraki_found,
            "errors": errors[:20],
            "alerts": alerts,
            "message": message,
        }
    except HTTPException as exc:
        status, message = "failed", str(exc.detail)
        result = {"message": message, "errors": [message]}
    except PsirtApiError as exc:
        status, message = "failed", _psirt_error_message(exc)
        result = {"message": message, "errors": [message]}
    except Exception as exc:  # noqa: BLE001 - the job must reach a terminal state
        status, message = "failed", "Cisco PSIRT sync failed; see the server log for details"
        result = {"message": message, "errors": [message]}
        LOGGER.exception("software: PSIRT sync crashed: %s", type(exc).__name__)
    finally:
        _psirt_running = False
    try:
        await db.set_software_settings(
            {
                # Kept before the status below replaces what an older sync's time is read from.
                PSIRT_LAST_SUCCESS: _psirt_last_success(await _settings()),
                "psirt_last_sync_at": started,
                "psirt_last_sync_status": status,
                "psirt_last_sync_message": message,
                **{key: "aci_check_failed" if status == "failed" else value for key, value in aci_status.items()},
                **(succeeded if status != "failed" else {}),
            }
        )
        _overview_changed()
    finally:
        # Last: whoever sees the job end then reads this sync's status, not the one before.
        if status == "failed":
            background_jobs.finish_job(job_id, "failed", error=message)
        else:
            background_jobs.finish_job(job_id, status, result=result)
    await _audit("software", "psirt_sync", user=user, detail=f"status={status} {message}")
    return result


def _start_psirt_sync(user: str) -> dict:
    if _psirt_running:
        raise HTTPException(status_code=409, detail="A Cisco PSIRT sync is already running")
    job = background_jobs.create_job(_JOB_KIND, {"phase": "starting"})
    supervise_task(asyncio.create_task(run_psirt_sync(job["job_id"], user)), "software-psirt-sync")
    return job


# ── Background loop ──────────────────────────────────────────────────────────


async def _software_refresh_loop() -> None:
    """Refresh the tracked set on the configured interval, sync Cisco PSIRT
    and run the NVD / CISA KEV enrichment when enabled and due."""
    await asyncio.sleep(INITIAL_REFRESH_DELAY)
    while True:
        interval = DEFAULT_REFRESH_INTERVAL
        try:
            raw = await _settings()
            interval = _clamp(
                raw.get("refresh_interval_seconds"),
                DEFAULT_REFRESH_INTERVAL,
                MIN_REFRESH_INTERVAL,
                MAX_REFRESH_INTERVAL,
            )
            await refresh_software(notify=True)
            psirt_on = _true(raw.get("psirt_enabled"))
            # The Meraki advisory check rides on the same scheduled sync.
            if (
                (psirt_on or _true(raw.get("meraki_advisories_enabled")))
                and raw.get("psirt_client_id")
                and not _psirt_running
            ):
                due_after = _clamp(
                    raw.get("psirt_interval_seconds"),
                    DEFAULT_PSIRT_INTERVAL,
                    MIN_PSIRT_INTERVAL,
                    MAX_REFRESH_INTERVAL * 4,
                )
                last = raw.get("psirt_last_sync_at") or ""
                try:
                    last_at = datetime.strptime(last, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC) if last else None
                except ValueError:
                    last_at = None
                if last_at is None or (datetime.now(UTC) - last_at).total_seconds() >= due_after:
                    job = background_jobs.create_job(_JOB_KIND, {"phase": "starting", "scheduled": True})
                    await run_psirt_sync(job["job_id"], "scheduler", cisco_versions=psirt_on)
            if software_ghsa.scheduled_run_due(await _settings()):
                try:
                    await software_ghsa.sync(evaluate_software_alerts)
                except RuntimeError:
                    pass  # an on-demand sync is running
            if software_cve.scheduled_run_due(await _settings()):
                # A background job: NVD's pace must not hold the next refresh up.
                software_cve.start_job("scheduler", evaluate_software_alerts)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            LOGGER.warning("software: scheduled refresh failed: %s", type(exc).__name__, exc_info=True)
        await asyncio.sleep(interval)


# ── Routes ───────────────────────────────────────────────────────────────────


async def _readable_devices(request: Request, rows: list[dict]) -> list[dict]:
    """The tracked devices the caller may read: for a scoped caller, the
    inventory hosts of its groups (organization devices have no host)."""
    return await filter_rows("host_record", rows, request)


@router.get("/api/software/overview")
@scoped("list")
async def software_overview_api(
    request: Request,
    platform: str = Query(default="", max_length=40),
    search: str = Query(default="", max_length=200),
    source: str = Query(default="", max_length=20),
):
    # Only an unrestricted caller's payload is cached: a scoped one is
    # filtered by the caller's groups and is never stored or served from here.
    # Either way the response carries the ETag of the body this caller gets.
    unscoped = (await request_scope(request)).unrestricted
    # Another server may have retired a login since this process cached the overview.
    revisions = tuple(sorted((await db.aci_access_revisions()).items())) if unscoped else ()
    cache_key = (platform, search, source, *revisions)
    if unscoped:
        cached = _overview_cache.peek(cache_key)
        if cached is not None:
            return json_response(request, cached)
    raw = await _initial_tracker_settings()

    async def build() -> JsonPayload:
        # The body as this handler (no return annotation) has always written it.
        return JsonPayload(await _overview_payload(request, raw, platform, search, source), encoded_json)

    # The cache's build starts after the first-visit refresh, whose own clear
    # would otherwise keep this build from being stored.
    payload = await _overview_cache.get_or_build(cache_key, build) if unscoped else await build()
    return json_response(request, payload)


def _psirt_last_success(raw: dict[str, str]) -> str:
    """When Cisco last answered a version query, or ``""``. Syncs stored before
    that time was kept: the last one asked about the Cisco versions whenever
    the Cisco sync is on."""
    if PSIRT_LAST_SUCCESS in raw:
        return raw[PSIRT_LAST_SUCCESS]
    ok = raw.get("psirt_last_sync_status") in ("completed", "partial")
    return (raw.get("psirt_last_sync_at") or "") if ok and _true(raw.get("psirt_enabled")) else ""


def _feed_status(raw: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Each synced advisory source: the platforms it feeds, why it is not
    checking them (``reason``, empty when it is switched on and able to run)
    and the time of its last successful sync. Read from the stored settings;
    says whether credentials exist, never what they are."""
    no_credentials = not ((raw.get("psirt_client_id") or "").strip() and raw.get("psirt_client_secret_enc"))
    psirt_on = _true(raw.get("psirt_enabled"))
    github = software_ghsa.public_settings(raw)
    return {
        "cisco-psirt": {
            "platforms": frozenset(_PSIRT_PLATFORMS),
            "reason": "psirt_sync_off" if not psirt_on else "psirt_credentials_missing" if no_credentials else "",
            "last_sync_at": _psirt_last_success(raw),
        },
        APIC_ADVISORY_SOURCE: {
            "platforms": frozenset({"aci-apic"}),
            "reason": "psirt_sync_off" if not psirt_on else "psirt_credentials_missing" if no_credentials else "",
            "last_sync_at": raw.get(APIC_LAST_SUCCESS) or "",
        },
        MERAKI_ADVISORY_SOURCE: {
            "platforms": _MERAKI_PLATFORMS,
            "reason": (
                "meraki_advisories_off"
                if not _true(raw.get("meraki_advisories_enabled"))
                else "psirt_credentials_missing"
                if no_credentials
                else ""
            ),
            "last_sync_at": raw.get(MERAKI_LAST_SUCCESS) or "",
        },
        software_ghsa.ADVISORY_SOURCE: {
            "platforms": software_ghsa.platforms(),
            "reason": "" if github["ghsa_enabled"] else "github_sync_off",
            "last_sync_at": software_ghsa.last_success_at(raw),
        },
    }


# The sources the coverage counts: what an administrator enters or imports,
# and the synced feeds (``_feed_status``). Findings made on a device
# itself (firmware status, an audit, end of life) are not advisory sources.
_ENTERED_SOURCES = ("manual", "import")


def _advisory_coverage(devices: list[dict], advisories: list[dict], raw: dict[str, str]) -> list[dict[str, Any]]:
    """What checks each platform of ``devices`` (the tracked devices the
    caller may read) for advisories: the enabled advisories that concern it,
    how many of those are unconfirmed, and its sources with the time of
    their last successful sync. ACI switch results are grouped by release.
    A failed ACI check reports a gap even if earlier findings remain.
    Otherwise ``reason`` is empty when an advisory concerns it or one of its feeds has run,
    else the reason of its feed (``no_sync_yet`` for one that is ready but
    has not run), or ``no_advisory_source`` when no feed covers it."""
    feeds = _feed_status(raw)
    counted = (*_ENTERED_SOURCES, *feeds)
    # One ACI switch may have no Cisco catalogue entry even when its
    # neighbor on a different maintenance build has a confirmed result.
    keys: dict[tuple[str, str], set[str]] = {}
    for device in devices:
        platform = str(device.get("platform") or "other")
        version = str(device.get("version") or "") if platform == "aci-switch" else ""
        keys.setdefault((platform, version), set()).add(str(device["device_key"]))
    # A successful query for another OS must not imply coverage of an
    # IOS XE platform consisting entirely of unqueryable Manager builds.
    xe = [d for d in devices if d.get("platform") == "ios-xe"]
    manager_xe_only = bool(xe) and all(d.get("source") == "cisco_sdwan" for d in xe)
    manager_releases = {
        psirt_release_key("ios-xe", d["version"]) for d in xe if manager_xe_only and sdwan_psirt_eligible(d)
    }
    if manager_xe_only and not manager_releases:
        feeds["cisco-psirt"]["platforms"] -= {"ios-xe"}
    stored = {advisory.get("source") for advisory in advisories}
    usable = [a for a in advisories if a.get("enabled") and a.get("source") in counted]

    def _concerns(advisory: dict, platform: str, version: str) -> bool:
        named = advisory.get("platform") or ""
        if platform == "aci-unverified":
            return False
        if platform == "aci-switch":
            if advisory["source"] == "cisco-psirt" and psirt_release_key(platform, version) not in psirt_releases(advisory):
                return False
            if not version_affected(version, advisory.get("affected_versions") or []):
                return False
        if advisory["source"] == "cisco-psirt" and platform == "ios-xe" and manager_xe_only:
            if manager_releases.isdisjoint(psirt_releases(advisory)):
                return False
        if platform == "sdwan-unclassified" and not named:
            return False
        if named:
            if named != platform:
                return False
        elif advisory["source"] in feeds and platform not in feeds[advisory["source"]]["platforms"]:
            # A synced advisory answered for several platforms names none: it
            # concerns the platforms its feed covers, not every platform.
            return False
        # One found on given devices concerns only their platforms.
        return not advisory.get("device_keys") or bool(keys[platform, version].intersection(advisory["device_keys"]))

    coverage: list[dict[str, Any]] = []
    for (platform, version), device_keys in sorted(keys.items()):
        concerning = [a for a in usable if _concerns(a, platform, version)]
        sources: list[dict[str, Any]] = []
        reason = ""
        gap = ""
        for source in counted:
            count = sum(1 for a in concerning if a["source"] == source)
            feed = feeds.get(source)
            if not count and (feed is None or platform not in feed["platforms"]):
                continue
            status = ""
            if feed is not None:
                is_switch = platform == "aci-switch" and source == "cisco-psirt"
                if is_switch or source == APIC_ADVISORY_SOURCE:
                    success_key = ACI_SWITCH_LAST_SUCCESS + version if is_switch else APIC_LAST_SUCCESS
                    status_key = ACI_SWITCH_STATUS + version if is_switch else APIC_STATUS
                    feed = {**feed, "last_sync_at": raw.get(success_key, "")}
                    outcome = raw.get(status_key)
                    if outcome in ("aci_check_failed", "aci_unlisted"):
                        gap = outcome
                    status = gap or ("" if feed["last_sync_at"] else feed["reason"] or "no_sync_yet")
                else:
                    # Older feeds can have stored answers without a timestamp.
                    status = feed["reason"] or ("" if feed["last_sync_at"] or source in stored else "no_sync_yet")
                if platform in feed["platforms"]:
                    reason = reason or status
            sources.append(
                {
                    "source": source,
                    "advisories": count,
                    "status": status or "ok",
                    "last_sync_at": feed["last_sync_at"] if feed else "",
                }
            )
        checked = bool(concerning) or any(s["status"] == "ok" for s in sources)
        coverage.append(
            {
                "platform": platform,
                **({"version": version} if version else {}),
                "label": PLATFORMS.get(platform, PLATFORMS["other"])["label"] + (f" {version}" if version else ""),
                "devices": len(device_keys),
                "advisories": len(concerning),
                "unconfirmed": sum(1 for a in concerning if advisory_match_confidence(a) == UNCONFIRMED),
                "sources": sources,
                "reason": gap or ("" if checked else reason or "no_advisory_source"),
            }
        )
    return coverage


def _search_catalogue(
    search: str, devices: list[dict], open_alerts: list[dict], advisories: list[dict]
) -> tuple[list[dict], list[dict]]:
    """The open alerts and catalogue entries an overview ``search`` shows:
    the alerts of the ``devices`` it found (already narrowed to what the
    caller may read), and the entries it names (ID, title, CVE or Cisco bug
    ID) or that have one of those alerts."""
    shown = {device["device_key"] for device in devices}
    alerts = [alert for alert in open_alerts if alert["device_key"] in shown]
    alerted = {alert["advisory_id"] for alert in alerts}
    entries = [
        entry for entry in advisories if entry["advisory_id"] in alerted or advisory_matches_search(entry, search)
    ]
    return alerts[:_OVERVIEW_ALERT_LIMIT], entries


def _lifecycle_filter_status(series: dict | None, hardware: str | None) -> str:
    """The worse of the two badges, for the Versions filter only."""
    status = series.get("status") if series else None
    if status == "end_of_life" or hardware == "end_of_support":
        return "end_of_life"
    if status == "ending" or hardware == "near_end_of_support":
        return "ending"
    if hardware == "end_of_sale":
        return "end_of_sale"
    return "supported" if status == "supported" else "unknown"


async def _initial_tracker_settings() -> dict:
    raw = await _settings()
    if not raw.get("last_refresh_at"):
        # First visit: build the tracked set from what is already stored.
        await refresh_software(notify=False)
        raw = await _settings()
    return raw


async def _version_rows(platform: str, search: str, source: str) -> tuple[list[dict], list[dict] | None]:
    if not (platform or search or source):
        return await db.list_software_versions(), None
    every, matching = await asyncio.gather(
        db.list_software_versions(),
        db.list_software_versions(platform=platform, source=source, search=search, match_advisories=True),
    )
    return every, matching


async def _attach_lifecycle(devices: list[dict], tracked: list[dict]) -> None:
    lifecycle = await device_statuses(devices, all_devices=tracked)
    for device in devices:
        device["lifecycle"] = lifecycle.get(device["device_key"])
        device["lifecycle_status"] = _lifecycle_filter_status(device["lifecycle"], device.get("eox_status"))


@router.get("/api/software/export")
@scoped("list")
async def export_software_api(
    request: Request,
    platform: str = Query(default="", max_length=40),
    search: str = Query(default="", max_length=200),
    source: str = Query(default="", max_length=20),
    eol_status: str = Query(default="", max_length=40),
) -> Response:
    await _initial_tracker_settings()
    scope_kwargs: dict[str, Any] = await group_filter(request)
    (tracked, matching), alerts = await asyncio.gather(
        _version_rows(platform, search, source),
        db.list_software_alerts(limit=None, **scope_kwargs),
    )
    devices = await _readable_devices(request, tracked if matching is None else matching)
    await _attach_lifecycle(devices, tracked)
    if eol_status:
        devices = [d for d in devices if d["lifecycle_status"] == eol_status]
    now = datetime.now(UTC)
    payload = await asyncio.to_thread(
        software_workbook, devices, alerts, now.strftime("%Y-%m-%d %H:%M:%S"),
        {"Search": search, "Platform": platform, "Source": source, "End-of-life status": eol_status},
    )
    return Response(
        content=payload, media_type=xlsx.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="software-vulnerabilities-{now:%Y%m%d-%H%M}.xlsx"'},
    )


async def _overview_payload(request: Request, raw: dict, platform: str, search: str, source: str) -> dict:
    """The overview of the tracked software the caller of ``request`` may read.

    ``platform``, ``source`` and ``search`` narrow the device list; a
    ``search`` also finds the devices with an open alert for an advisory or
    field notice whose ID, CVE or Cisco bug ID it names, and narrows the
    alert and catalogue lists to what it found (``_search_catalogue``)."""
    scope_kwargs: dict[str, Any] = await group_filter(request)
    searching = bool(search.strip())

    # The independent reads run at once, each on its own pooled connection.
    (tracked, filtered_rows), alerts_by_device, alert_summary, advisories, open_alerts, changes = await asyncio.gather(
        _version_rows(platform, search, source),
        db.count_open_alerts_by_device(),
        db.software_alert_summary(**scope_kwargs),
        db.list_software_advisories(),
        db.list_software_alerts(
            include_resolved=False,
            limit=_SEARCH_ALERT_LIMIT if searching else _OVERVIEW_ALERT_LIMIT,
            **scope_kwargs,
        ),
        db.list_recent_version_changes(50, **scope_kwargs),
    )
    every = await _readable_devices(request, tracked)
    filtered = every if filtered_rows is None else await _readable_devices(request, filtered_rows)
    catalogue = advisories
    if searching:
        open_alerts, catalogue = _search_catalogue(search, filtered, open_alerts, advisories)
    spread = version_spread(every)
    newest = {entry["platform"]: entry["newest_version"] for entry in spread}
    await _attach_lifecycle(filtered, tracked)
    lifecycle_counts = dict.fromkeys((*SERIES_STATUSES, "end_of_sale"), 0)
    # The newer release an application reports as available (application probes).
    updates = (
        app_monitors.update_versions(await db.list_synthetic_probes())
        if any(d["source"] == app_monitors.TRACKER_SOURCE for d in filtered)
        else {}
    )
    for device in filtered:
        if device["device_key"] in updates:
            device["update_available"] = updates[device["device_key"]]
        lifecycle_counts[device["lifecycle_status"]] += 1
        counts = alerts_by_device.get(device["device_key"]) or {}
        latest = newest.get(device["platform"])
        device["behind_newest"] = bool(latest and device["version"]) and device["version"] != latest
        device["platform_label"] = PLATFORMS.get(device["platform"], PLATFORMS["other"])["label"]
        device["alert_count"] = counts.get("count", 0)
        device["alerts_by_severity"] = counts.get("by_severity", {})
        device["unacknowledged_alerts"] = counts.get("unacknowledged", 0)
        device["worst_severity"] = counts.get("worst", "")
    sources: dict[str, int] = {}
    for device in every:
        sources[device["source"]] = sources.get(device["source"], 0) + 1
    by_severity = alert_summary["by_severity"]
    return {
        "summary": {
            "devices": len(every),
            "platforms": len(spread),
            "versions": sum(entry["version_count"] for entry in spread),
            "behind_newest": sum(entry["behind_newest"] for entry in spread),
            "open_alerts": alert_summary["open"],
            "unacknowledged_alerts": alert_summary["unacknowledged"],
            "critical_alerts": by_severity.get("critical", 0) + by_severity.get("high", 0),
            "alerts_by_severity": by_severity,
            "advisories": len(advisories),
            "enabled_advisories": sum(1 for a in advisories if a["enabled"]),
            # Of the catalogue entries above, the Cisco field notices.
            "field_notices": sum(1 for a in advisories if a["kind"] == FIELD_NOTICE),
            "sources": sources,
            # The filter counts exactly the rows returned, including during a search.
            "lifecycle": lifecycle_counts,
            "last_refresh_at": raw.get("last_refresh_at") or "",
        },
        "platforms": spread,
        "platform_catalog": [
            {"key": key, "label": entry["label"], "psirt": bool(entry.get("psirt"))} for key, entry in PLATFORMS.items()
        ],
        "severities": list(SEVERITIES),
        "devices": filtered,
        "alerts": open_alerts,
        "advisories": catalogue,
        # The whole catalogue's size, before a search narrowed ``advisories``.
        "advisories_total": len(advisories),
        # What checks each platform of the caller's devices (never narrowed).
        "advisory_coverage": _advisory_coverage(every, advisories, raw),
        "changes": changes,
        "settings": _public_settings(raw),
    }


@router.post("/api/software/refresh")
@scoped("refused")
async def software_refresh_api(request: Request):
    # Refreshes (and reports on) every tracked device.
    await refuse_scoped(request)
    result = await refresh_software(notify=True)
    await _audit(
        "software",
        "refresh",
        user=_session_user(request),
        detail=f"devices={result['devices']} changed={result['changed']} open_alerts={result['alerts']['open']}",
        correlation_id=_corr_id(request),
    )
    return result


@router.get("/api/software/history")
@scoped("list")
async def software_history_api(
    request: Request,
    device_key: str = Query(min_length=1, max_length=300),
    limit: int = Query(default=100, ge=1, le=1000),
):
    if (await request_scope(request)).restricted:
        # A device the caller cannot read has no history, as an unknown one.
        readable = {d["device_key"] for d in await _readable_devices(request, await db.list_software_versions())}
        if device_key not in readable:
            return {"device_key": device_key, "history": []}
    return {"device_key": device_key, "history": await db.get_software_history(device_key, limit=limit)}


@router.get("/api/software/advisories")
@scope_exempt("the shared advisory catalogue: no host or inventory group data")
async def list_advisories_api(
    kind: str = Query(default="", max_length=20),
    search: str = Query(default="", max_length=200),
):
    """The catalogue; ``kind`` (``advisory`` or ``field-notice``) keeps one
    kind, ``search`` the entries whose ID, title, CVE or bug ID it names."""
    if kind and kind not in ADVISORY_KINDS:
        raise HTTPException(status_code=400, detail="kind must be 'advisory' or 'field-notice'")
    return {
        "advisories": [
            entry
            for entry in await db.list_software_advisories()
            if (not kind or entry["kind"] == kind) and advisory_matches_search(entry, search)
        ]
    }


@router.post("/api/software/advisories", status_code=201)
@scoped("catalog")
async def create_advisory_api(body: AdvisoryBody, request: Request):
    await require_model_write(request)
    advisory = _clean_advisory(body)
    existing = await db.get_software_advisory(advisory["advisory_id"])
    if existing:
        raise HTTPException(status_code=409, detail="An advisory with this ID already exists")
    advisory["severity_source"] = _severity_source(body, None, advisory["severity"])
    await db.upsert_software_advisory(advisory, override_severity=True)
    # CVEs already looked up apply at once (no request is sent).
    await software_cve.apply_cached_enrichment({advisory["advisory_id"]})
    stored = await db.get_software_advisory(advisory["advisory_id"])
    alerts = await evaluate_software_alerts(notify=True)
    await _audit(
        "software",
        "advisory_create",
        user=_session_user(request),
        detail=f"advisory={advisory['advisory_id']} kind={advisory['kind']} severity={advisory['severity']}",
        correlation_id=_corr_id(request),
    )
    return {"advisory": stored, "alerts": alerts}


@router.put("/api/software/advisories/{advisory_id}")
@scoped("catalog")
async def update_advisory_api(advisory_id: str, body: AdvisoryBody, request: Request):
    await require_model_write(request)
    existing = await db.get_software_advisory(advisory_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Advisory not found")
    # A body without ``kind`` or ``bug_ids`` (an older client) keeps the stored ones.
    kind = body.kind if "kind" in body.model_fields_set else existing.get("kind")
    advisory = _clean_advisory(body, kind)
    if "bug_ids" not in body.model_fields_set:
        del advisory["bug_ids"]
    if advisory["advisory_id"] != advisory_id:
        raise HTTPException(status_code=400, detail="advisory_id cannot be changed")
    advisory["source"] = existing.get("source") or "manual"
    if "severity" not in body.model_fields_set and not body.severity_source:
        advisory["severity"] = existing.get("severity") or advisory["severity"]
    advisory["severity_source"] = _severity_source(body, existing, advisory["severity"])
    if existing.get("cvss_source") == "nvd" and advisory["cvss"] == existing.get("cvss"):
        advisory["cvss_source"] = "nvd"  # the enriched score sent back unchanged
    await db.upsert_software_advisory(advisory, override_severity=True)
    await software_cve.apply_cached_enrichment({advisory_id})
    stored = await db.get_software_advisory(advisory_id)
    alerts = await evaluate_software_alerts(notify=True)
    await _audit(
        "software",
        "advisory_update",
        user=_session_user(request),
        detail=f"advisory={advisory_id}",
        correlation_id=_corr_id(request),
    )
    return {"advisory": stored, "alerts": alerts}


@router.delete("/api/software/advisories/{advisory_id}")
@scoped("catalog")
async def delete_advisory_api(advisory_id: str, request: Request):
    await require_model_write(request)
    if not await db.delete_software_advisory(advisory_id):
        raise HTTPException(status_code=404, detail="Advisory not found")
    _overview_changed()
    await _audit(
        "software",
        "advisory_delete",
        user=_session_user(request),
        detail=f"advisory={advisory_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/software/advisories/import")
@scoped("catalog")
async def import_advisories_api(body: AdvisoryImportBody, request: Request):
    await require_model_write(request)
    if not body.advisories:
        raise HTTPException(status_code=400, detail="No advisories to import")
    cleaned = [_clean_advisory(item) for item in body.advisories]
    for item, advisory in zip(body.advisories, cleaned, strict=True):
        advisory["source"] = "import"
        advisory["severity_source"] = _severity_source(item, None, advisory["severity"])
        await db.upsert_software_advisory(advisory, override_severity=True)
    await software_cve.apply_cached_enrichment({advisory["advisory_id"] for advisory in cleaned})
    alerts = await evaluate_software_alerts(notify=True)
    await _audit(
        "software",
        "advisory_import",
        user=_session_user(request),
        detail=f"count={len(cleaned)}",
        correlation_id=_corr_id(request),
    )
    return {"imported": len(cleaned), "alerts": alerts}


@router.get("/api/software/alerts")
@scoped("list")
async def list_alerts_api(
    request: Request,
    include_resolved: bool = Query(default=False),
    limit: int = Query(default=500, ge=1, le=5000),
    device_key: str = Query(default="", max_length=300),
):
    """Alerts with their advisory fields; ``device_key`` keeps one tracked
    device's. A scoped caller gets those of the hosts in its inventory groups,
    so a device outside them lists nothing, as an unknown one."""
    scope_kwargs: dict[str, Any] = await group_filter(request)
    return {
        "alerts": await db.list_software_alerts(
            include_resolved=include_resolved, limit=limit, device_key=device_key or None, **scope_kwargs
        )
    }


_ALERT_NOT_FOUND = "Open alert not found"


@router.post("/api/software/alerts/{alert_id}/acknowledge")
@scoped("alert")
async def acknowledge_alert_api(alert_id: int, request: Request):
    if (await request_scope(request)).restricted:
        rows = await db.list_software_alerts(include_resolved=False, limit=1, alert_id=alert_id)
        await require_row(request, "host_record", rows[0] if rows else None, write=True, not_found=_ALERT_NOT_FOUND)
    user = _session_user(request)
    if not await db.acknowledge_software_alert(alert_id, user):
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    _overview_changed()
    await _audit(
        "software", "alert_acknowledge", user=user, detail=f"alert_id={alert_id}", correlation_id=_corr_id(request)
    )
    return {"ok": True}


@router.get("/api/software/settings", dependencies=[Depends(admin_session)])
@scoped("admin")
async def get_settings_api():
    return {"settings": _admin_settings(await _settings())}


@router.put("/api/software/settings", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_settings_api(body: SettingsBody, request: Request):
    values: dict[str, str] = {}
    if body.refresh_interval_seconds is not None:
        if not MIN_REFRESH_INTERVAL <= body.refresh_interval_seconds <= MAX_REFRESH_INTERVAL:
            raise HTTPException(
                status_code=400,
                detail=f"refresh_interval_seconds must be between {MIN_REFRESH_INTERVAL} and {MAX_REFRESH_INTERVAL}",
            )
        values["refresh_interval_seconds"] = str(body.refresh_interval_seconds)
    if body.notify_enabled is not None:
        values["notify_enabled"] = "true" if body.notify_enabled else "false"
    if body.notify_min_severity is not None:
        severity = body.notify_min_severity.strip().lower()
        if severity not in SEVERITIES:
            raise HTTPException(status_code=400, detail=f"notify_min_severity must be one of {', '.join(SEVERITIES)}")
        values["notify_min_severity"] = severity
    if body.psirt_enabled is not None:
        values["psirt_enabled"] = "true" if body.psirt_enabled else "false"
    if body.psirt_client_id is not None:
        values["psirt_client_id"] = body.psirt_client_id.strip()
    if body.psirt_client_secret is not None:
        if body.psirt_client_secret:
            from routes.crypto import encrypt

            values["psirt_client_secret_enc"] = encrypt(body.psirt_client_secret)
        else:
            values["psirt_client_secret_enc"] = ""
    if body.psirt_interval_seconds is not None:
        if not MIN_PSIRT_INTERVAL <= body.psirt_interval_seconds <= MAX_REFRESH_INTERVAL * 4:
            raise HTTPException(
                status_code=400,
                detail=f"psirt_interval_seconds must be between {MIN_PSIRT_INTERVAL} and {MAX_REFRESH_INTERVAL * 4}",
            )
        values["psirt_interval_seconds"] = str(body.psirt_interval_seconds)
    if body.meraki_advisories_enabled is not None:
        values["meraki_advisories_enabled"] = "true" if body.meraki_advisories_enabled else "false"
    if body.meraki_firmware_status_enabled is not None:
        values["meraki_firmware_status_enabled"] = "true" if body.meraki_firmware_status_enabled else "false"
    if body.meraki_eox_alerts_enabled is not None:
        values[EOX_ALERTS_SETTING] = "true" if body.meraki_eox_alerts_enabled else "false"
    if body.meraki_nvd_enabled is not None:
        values["meraki_nvd_enabled"] = "true" if body.meraki_nvd_enabled else "false"
    if body.meraki_max_pages is not None:
        if not 1 <= body.meraki_max_pages <= MAX_MERAKI_MAX_PAGES:
            raise HTTPException(
                status_code=400, detail=f"meraki_max_pages must be between 1 and {MAX_MERAKI_MAX_PAGES}"
            )
        values["meraki_max_pages"] = str(body.meraki_max_pages)
    if body.eol_warn_days is not None:
        if not 1 <= body.eol_warn_days <= MAX_WARN_DAYS:
            raise HTTPException(status_code=400, detail=f"eol_warn_days must be between 1 and {MAX_WARN_DAYS}")
        values[WARN_DAYS_SETTING] = str(body.eol_warn_days)
    try:
        values.update(
            await software_cve.settings_update(
                await db.get_software_settings(),
                enabled=body.cve_enrichment_enabled,
                api_key=body.nvd_api_key,
                nvd_base_url=body.nvd_base_url,
                kev_url=body.kev_url,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    values.update(software_ghsa.settings_update(body.ghsa_enabled))
    try:
        if body.connectivity_source_address is not None:
            values[software_connectivity.SOURCE_ADDRESS_SETTING] = software_connectivity.clean_source_address(
                body.connectivity_source_address
            )
        if body.connectivity_source_user is not None:
            values[software_connectivity.SOURCE_USER_SETTING] = clean_source_user(body.connectivity_source_user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await db.set_software_settings(values)
    _overview_changed()
    if WARN_DAYS_SETTING in values:
        # A wider or narrower window changes which series are ending now.
        await sync_lifecycle_advisories()
        await evaluate_software_alerts(notify=True)
    if EOX_ALERTS_SETTING in values:
        await _sync_hardware_alerts()
    changed = sorted(key.replace("_enc", "") for key in values)
    await _audit(
        "software",
        "settings_update",
        user=_session_user(request),
        detail=f"fields={','.join(changed)}",
        correlation_id=_corr_id(request),
    )
    return {"settings": _admin_settings(await _settings())}


@router.post("/api/software/psirt/test", dependencies=[Depends(admin_session)])
@scoped("admin")
async def test_psirt_api():
    client_id, secret = await _psirt_credentials()
    try:
        async with _psirt_client(client_id, secret) as client:
            await client.authenticate()
    except PsirtApiError as exc:
        raise HTTPException(status_code=400, detail=_psirt_error_message(exc)) from exc
    return {"ok": True, "message": "Signed in to Cisco PSIRT", "os_types": list(OS_TYPES)}


@router.post("/api/software/sources/check", dependencies=[Depends(admin_session)])
@scoped("admin")
async def check_sources_api(request: Request, body: SourcesCheckBody | None = None):
    """Check whether each advisory feed can be reached from this server, stage
    by stage (``software_connectivity``); the answer waits for it. A given
    ``source_address`` or ``source_user`` is saved as the stored one."""
    raw = await _settings()
    source = raw.get(software_connectivity.SOURCE_ADDRESS_SETTING) or ""
    source_user = raw.get(software_connectivity.SOURCE_USER_SETTING) or ""
    try:
        if body is not None and body.source_address is not None:
            source = software_connectivity.clean_source_address(body.source_address)
        if body is not None and body.source_user is not None:
            source_user = clean_source_user(body.source_user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    given = {
        software_connectivity.SOURCE_ADDRESS_SETTING: source,
        software_connectivity.SOURCE_USER_SETTING: source_user,
    }
    await db.set_software_settings({key: value for key, value in given.items() if value != (raw.get(key) or "")})
    report = await software_connectivity.check_sources(
        raw, source, source_user=source_user, scope=await request_scope(request)
    )
    counts = report["counts"]
    await _audit(
        "software",
        "sources_check",
        user=_session_user(request),
        detail=(
            f"source={source or '-'} source_user={source_user or '-'} "
            f"ok={counts['ok']} warn={counts['warn']} fail={counts['fail']}"
        ),
        correlation_id=_corr_id(request),
    )
    return report


@router.post("/api/software/psirt/sync", status_code=202, dependencies=[Depends(admin_session)])
@scoped("admin")
async def start_psirt_sync_api(request: Request):
    await _psirt_credentials()
    job = _start_psirt_sync(_session_user(request))
    return {"job_id": job["job_id"], "status": "running"}


@router.post("/api/software/ghsa/sync", dependencies=[Depends(admin_session)])
@scoped("admin")
async def sync_ghsa_api(request: Request):
    """List the GitHub security advisories of the monitored applications
    now (a few requests; the answer waits for it)."""
    if not software_ghsa.public_settings(await _settings())["ghsa_enabled"]:
        raise HTTPException(status_code=400, detail="Turn the GitHub advisory sync on first")
    try:
        result = await software_ghsa.sync(evaluate_software_alerts)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _overview_changed()
    await _audit(
        "software",
        "ghsa_sync",
        user=_session_user(request),
        detail=f"status={result['status']} {result['message']}",
        correlation_id=_corr_id(request),
    )
    return {key: result[key] for key in ("status", "upserted", "withdrawn", "unmapped", "errors", "message")}


@router.post("/api/software/cve-enrichment/run", status_code=202, dependencies=[Depends(admin_session)])
@scoped("admin")
async def start_cve_enrichment_api(request: Request):
    if not software_cve.public_settings(await _settings())["cve_enrichment_enabled"]:
        raise HTTPException(status_code=400, detail="Turn CVE enrichment (NVD and CISA KEV) on first")
    try:
        job = software_cve.start_job(_session_user(request), evaluate_software_alerts)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job_id": job["job_id"], "status": "running"}


@router.get("/api/software/cve-enrichment/jobs/{job_id}")
@scoped("job")
async def get_cve_enrichment_job_api(job_id: str, request: Request):
    # A run covers every advisory (and only an administrator starts one).
    restricted = (await request_scope(request)).restricted
    job = None if restricted else software_cve.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Enrichment job not found (it may have expired)")
    return job


@router.get("/api/software/psirt/jobs/{job_id}")
@scoped("job")
async def get_psirt_job_api(job_id: str, request: Request):
    # A sync covers every device (and only an administrator starts one).
    restricted = (await request_scope(request)).restricted
    job = None if restricted else background_jobs.get_job(job_id, kind=_JOB_KIND)
    if job is None:
        raise HTTPException(status_code=404, detail="Sync job not found (it may have expired)")
    return job
