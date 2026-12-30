"""The Software Versions workbook, in the same layout as the IPAM export."""

from collections import Counter, defaultdict

from netcontrol import xlsx
from netcontrol.integrations.meraki import eox as meraki_eox
from netcontrol.integrations.software.versions import PLATFORMS, SEVERITIES, UNCONFIRMED

_SOURCES = {
    "inventory": "Inventory",
    "meraki": "Meraki",
    "cato": "Cato",
    "fmc": "Cisco FMC",
    "panorama": "Palo Alto Panorama",
    "appgate": "Appgate SDP",
    "opnsense": "OPNsense",
    "probe": "Application probe",
}
_PLATFORM_LABELS = {key: platform["label"] for key, platform in PLATFORMS.items()}
_LIFECYCLE_LABELS = {
    **meraki_eox.LABELS,
    "end_of_life": "Ended",
    "ending": "Ending soon",
    "supported": "Supported",
    "unknown": "Unknown",
}
_FILTER_LABELS = {
    "Platform": _PLATFORM_LABELS,
    "Source": _SOURCES,
    "End-of-life status": _LIFECYCLE_LABELS,
}
_DEVICE_COLUMNS = (
    "Device",
    "Source",
    "Platform",
    "Model",
    "Serial",
    "Site",
    "Organization",
    "Version",
    "End-of-life status",
    "Software status",
    "Software end of life",
    "Hardware status",
    "Hardware end of sale",
    "Hardware end of support",
)
_ALERT_COLUMNS = (
    "Alert",
    "Advisory ID",
    "Title",
    "Severity",
    "CVSS",
    "CVEs",
    "Bug IDs",
    "Known exploited",
    "Unconfirmed",
    "Fixed versions",
    "Link",
    "Acknowledged",
    "Acknowledged by",
    "Acknowledged at",
)


def _alert_cells(alert: dict) -> list:
    return [
        "Open",
        alert["advisory_id"],
        alert["title"],
        alert["severity"].capitalize(),
        alert["cvss"],
        ", ".join(alert["cves"]),
        ", ".join(alert["bug_ids"]),
        "Yes" if alert["known_exploited"] else "No",
        "Yes" if alert["match_confidence"] == UNCONFIRMED else "No",
        ", ".join(alert["fixed_versions"]),
        alert["url"],
        "Yes" if alert["acknowledged"] else "No",
        alert["acknowledged_by"],
        alert["acknowledged_at"],
    ]


def software_workbook(devices: list[dict], alerts: list[dict], generated_at: str, filters: dict[str, str]) -> bytes:
    """Count each device once per source and each exported open alert once per severity."""
    by_device: dict[str, list[dict]] = defaultdict(list)
    for alert in alerts:
        by_device[alert["device_key"]].append(alert)

    rows: list[list] = []
    by_source: dict[str, list[list]] = defaultdict(list)
    source_counts: Counter[str] = Counter()
    severities: Counter[str] = Counter()
    for device in devices:
        source = _SOURCES.get(device["source"], device["source"])
        source_counts[source] += 1
        series = device.get("lifecycle") or {}
        status = device["lifecycle_status"]
        software = series.get("status") or ""
        hardware = device.get("eox_status") or ""
        fields = [
            device["name"],
            source,
            _PLATFORM_LABELS.get(device["platform"], _PLATFORM_LABELS["other"]),
            device.get("model"),
            device.get("serial"),
            device.get("site"),
            device.get("org_name"),
            device.get("version"),
            _LIFECYCLE_LABELS.get(status, status),
            _LIFECYCLE_LABELS.get(software, software),
            series.get("date"),
            _LIFECYCLE_LABELS.get(hardware, hardware),
            device.get("eox_end_of_sale"),
            device.get("eox_end_of_support"),
        ]
        open_alerts = by_device[device["device_key"]]
        device_rows = [fields + _alert_cells(a) for a in open_alerts]
        if not device_rows:
            device_rows.append([*fields, "No open alerts"])
        rows.extend(device_rows)
        by_source[source].extend(device_rows)
        severities.update(a["severity"] for a in open_alerts)

    sources = sorted(by_source, key=str.casefold)
    summary: list[list] = [
        ["Generated (UTC)", generated_at],
        *([name, _FILTER_LABELS.get(name, {}).get(value, value) or "All"] for name, value in filters.items()),
        ["Devices", len(devices)],
        ["Open alerts", severities.total()],
        *([f"Open alerts: {severity.capitalize()}", severities[severity]] for severity in SEVERITIES),
        *([f"Devices: {source}", source_counts[source]] for source in sources),
    ]
    columns = _DEVICE_COLUMNS + _ALERT_COLUMNS
    return xlsx.workbook_of(
        [
            xlsx.Sheet("Devices", columns, rows, banded=True),
            xlsx.Sheet("Summary", ("Metric", "Value"), summary, banded=True),
            *(xlsx.Sheet(source, columns, by_source[source], banded=True) for source in sources),
        ]
    )
