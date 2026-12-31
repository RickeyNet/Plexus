"""Software tools: versions per device and the advisories that affect them.

Every tracked device is returned whatever collected it (inventory, Meraki,
Cato, cloud accounts, firewall managers); rows name their ``source`` and the
end-of-life status of the release series they run (``lifecycle``). A
platform with devices but no advisory to check them against is reported as a
gap, not left out.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import routes.database as db

from netcontrol.integrations.software.versions import ADVISORY_KINDS, FIELD_NOTICE, normalize_bug_id
from netcontrol.mcp.auth import McpContext
from netcontrol.mcp.dispatch import no_data, page_args
from netcontrol.mcp.registry import Tool, ToolError, register
from netcontrol.mcp.tools._common import PAGING, db_time, parse_time, schema
from netcontrol.routes.software_eol import device_statuses

SOURCE = "software versions"
MAX_AFFECTED_HOSTS = 100


async def list_software_versions(_ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    if not await db.list_software_versions():
        return no_data(SOURCE)
    vendor = str(args.get("vendor") or "").strip().lower()
    version = str(args.get("version") or "").strip().lower()
    changed_since = parse_time(args.get("changed_since"), "changed_since")
    open_alerts = await db.count_open_alerts_by_device()
    lifecycle = await device_statuses(await db.list_software_versions())
    rows = []
    for device in await db.list_software_versions(search=str(args.get("host") or "")):
        if vendor and vendor not in f"{device.get('platform')} {device.get('source')}".lower():
            continue
        if version and version not in str(device.get("version") or "").lower():
            continue
        if changed_since is not None:
            changed = db_time(device.get("changed_at"))
            if changed is None or changed < changed_since:
                continue
        alerts = open_alerts.get(device["device_key"], {})
        rows.append(
            {
                "name": device.get("name"),
                "platform": device.get("platform"),
                "version": device.get("version"),
                "previous_version": device.get("previous_version") or None,
                "changed_at": device.get("changed_at") or None,
                "model": device.get("model"),
                "site": device.get("site"),
                "organization": device.get("org_name"),
                "host_id": device.get("host_id"),
                "open_advisories": int(alerts.get("count", 0)),
                "worst_severity": alerts.get("worst") if alerts else None,
                "lifecycle": _lifecycle(lifecycle.get(device["device_key"])),
                "last_seen": device.get("last_seen"),
                "source": device.get("source"),
            }
        )
    return page_args(rows, args)


def _lifecycle(status: dict | None) -> dict[str, Any] | None:
    """The end-of-life fields an assistant needs: the series, its status
    (supported, ending, end_of_life, unknown), the date and how it is known."""
    if not status:
        return None
    return {key: status.get(key) for key in ("series", "status", "date", "days", "source", "estimate", "basis")}


async def list_advisories(_ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    devices = await db.list_software_versions()
    advisories = await db.list_software_advisories()
    if not devices and not advisories:
        return no_data(SOURCE)
    severity = str(args.get("severity") or "").strip().lower()
    cve = str(args.get("cve") or "").strip().lower()
    host = str(args.get("host") or "").strip().lower()
    exploited_only = args.get("known_exploited") is True
    kind = str(args.get("kind") or "").strip().lower()
    bug_id = normalize_bug_id(args.get("bug_id"))
    if str(args.get("bug_id") or "").strip() and not bug_id:
        raise ToolError("Invalid bug_id: use a Cisco bug ID such as CSCwf67316.")

    affected: dict[str, list[dict[str, Any]]] = {}
    for alert in await db.list_software_alerts(limit=10_000):
        affected.setdefault(str(alert["advisory_id"]), []).append(
            {"name": alert.get("device_name"), "version": alert.get("version"), "source": alert.get("device_source")}
        )
    rows = []
    for advisory in advisories:
        hosts = affected.get(str(advisory["advisory_id"]), [])
        if severity and str(advisory.get("severity") or "").lower() != severity:
            continue
        if cve and cve not in [str(c).lower() for c in advisory.get("cves") or []]:
            continue
        if exploited_only and not advisory.get("known_exploited"):
            continue
        if kind and advisory.get("kind") != kind:
            continue
        if bug_id and bug_id not in (advisory.get("bug_ids") or []):
            continue
        if host and not any(host in str(h.get("name") or "").lower() for h in hosts):
            continue
        rows.append(
            {
                "id": advisory["advisory_id"],
                # advisory (a security advisory) or field-notice (a Cisco field notice).
                "kind": advisory.get("kind") or "advisory",
                "title": advisory.get("title"),
                "severity": advisory.get("severity"),
                # default, enriched (from NVD / CISA KEV), vendor or admin.
                "severity_source": advisory.get("severity_source") or "default",
                "cvss": advisory.get("cvss"),
                "cvss_from_nvd": advisory.get("cvss_source") == "nvd",
                "known_exploited": bool(advisory.get("known_exploited")),
                "kev_date_added": advisory.get("kev_date_added") or None,
                "kev_due_date": advisory.get("kev_due_date") or None,
                "kev_ransomware": advisory.get("kev_ransomware") or None,
                "cves": advisory.get("cves") or [],
                "bug_ids": advisory.get("bug_ids") or [],
                "platform": advisory.get("platform"),
                "affected_versions": advisory.get("affected_versions") or [],
                "fixed_in": advisory.get("fixed_versions") or [],
                "published": advisory.get("published"),
                "url": advisory.get("url"),
                "enabled": advisory.get("enabled"),
                "affected_hosts": hosts[:MAX_AFFECTED_HOSTS],
                "affected_host_count": len(hosts),
                "source": advisory.get("source"),
            }
        )
    # A field notice is no vulnerability source: it covers no platform.
    covered = {str(a.get("platform") or "") for a in advisories if a.get("enabled") and a.get("kind") != FIELD_NOTICE}
    tracked = Counter(str(d.get("platform") or "unknown") for d in devices)
    result = page_args(rows, args)
    result["platforms_without_advisories"] = [
        {"platform": platform, "advisory_source": "none", "devices": count}
        for platform, count in sorted(tracked.items())
        if platform not in covered
    ]
    return result


register(
    Tool(
        name="list_software_versions",
        description=(
            "Lists the software version of every tracked device from every source (inventory, Meraki, "
            "Cato, cloud accounts, firewall managers): platform, version, the previous version and when "
            "it changed, how many open advisories affect it and the end-of-life status of its release series "
            "(lifecycle: supported, ending, end_of_life or unknown, with the date and whether it is an "
            "administrator entry, an estimate, the vendor's published date or reported by the device). 'vendor' matches part of the platform "
            "or source, 'version' part of the version, 'host' part of the name, model, serial or site. "
            "changed_since lists only devices whose version changed after that time."
        ),
        category="software",
        input_schema=schema(
            {
                "vendor": {"type": "string", "maxLength": 60},
                "version": {"type": "string", "maxLength": 60},
                "host": {"type": "string", "maxLength": 255},
                "changed_since": {"type": "string", "maxLength": 40, "description": "ISO 8601 time."},
                **PAGING,
            }
        ),
        handler=list_software_versions,
    )
)
register(
    Tool(
        name="list_advisories",
        description=(
            "Lists the security advisories, Cisco field notices and CVEs Plexus checks versions against "
            "(kind: advisory or field-notice), each with the devices it currently affects and the versions "
            "that fix it, the Cisco bug IDs it names, the CVSS score, and whether a CVE is in the "
            "CISA Known Exploited Vulnerabilities catalogue (known_exploited, with the date added and the "
            "remediation due date). Filter by severity, CVE id, Cisco bug ID (bug_id, such as CSCwf67316), "
            "kind, known_exploited, or part of an affected device's name. platforms_without_advisories names "
            "platforms that have devices but no advisory source, so their absence from the list is not a "
            "clean bill of health."
        ),
        category="software",
        input_schema=schema(
            {
                "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "info"]},
                "cve": {"type": "string", "maxLength": 40},
                "bug_id": {"type": "string", "maxLength": 40, "description": "A Cisco bug ID, such as CSCwf67316."},
                "kind": {"type": "string", "enum": list(ADVISORY_KINDS)},
                "known_exploited": {
                    "type": "boolean",
                    "description": "true: only advisories with a CVE in the CISA KEV catalogue.",
                },
                "host": {"type": "string", "maxLength": 255},
                **PAGING,
            }
        ),
        handler=list_advisories,
    )
)
