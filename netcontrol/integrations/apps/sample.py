"""Invented API answers of the applications, shaped as their documentation
defines them, for the tests (tests/test_app_monitors.py) and the docs.

Nothing here comes from a real installation: names, versions, addresses
and ids are made up.

- Home Assistant: ``GET /api/``, ``GET /api/config`` (the fields the
  documentation example shows, shortened as it is) and the three update
  entities of a Home Assistant OS install (``GET /api/states/<entity_id>``:
  ``entity_id``, ``state``, ``attributes``, ``last_changed``,
  ``last_reported``, ``last_updated``, ``context``).
- Jellyfin: ``GET /System/Info/Public`` (``PublicSystemInfo``),
  ``GET /System/Info`` (``SystemInfo``, a subset of its properties) and
  ``GET /Sessions`` (a list; only its length is used).
- GitHub: repository security advisories as ``GET
  /repos/{owner}/{repo}/security-advisories`` returns them (the fields the
  sync reads).
"""

from __future__ import annotations

from typing import Any

HA_TOKEN = "invented-long-lived-token-0123456789abcdef"
JELLYFIN_API_KEY = "0123456789abcdef0123456789abcdef"

HA_API_ROOT: dict[str, Any] = {"message": "API running."}

HA_CONFIG: dict[str, Any] = {
    "location_name": "Example Home",
    "latitude": 52.0,
    "longitude": 4.0,
    "elevation": 0,
    "unit_system": {"length": "km", "mass": "g", "temperature": "°C", "volume": "L"},
    "time_zone": "Europe/Amsterdam",
    "version": "2026.11.3",
    "components": ["api", "frontend", "http", "sun", "hassio"],
    "state": "RUNNING",
}


def ha_update_entity(entity_id: str, title: str, installed: str, latest: str, *, skipped: str | None = None) -> dict:
    """An update entity as ``GET /api/states/<entity_id>`` returns it."""
    return {
        "entity_id": entity_id,
        "state": "on" if latest != installed and skipped != latest else "off",
        "attributes": {
            "auto_update": False,
            "installed_version": installed,
            "in_progress": False,
            "latest_version": latest,
            "release_summary": None,
            "release_url": "https://www.example.com/release-notes",
            "skipped_version": skipped,
            "title": title,
            "friendly_name": f"{title} Update",
            "supported_features": 23,
        },
        "last_changed": "2026-11-30T08:00:00.000000+00:00",
        "last_reported": "2026-11-30T09:00:00.000000+00:00",
        "last_updated": "2026-11-30T08:00:00.000000+00:00",
        "context": {"id": "01JEXAMPLE0000000000000000", "parent_id": None, "user_id": None},
    }


HA_CORE_UPDATE = ha_update_entity("update.home_assistant_core_update", "Home Assistant Core", "2026.11.3", "2026.12.0")
HA_OS_UPDATE = ha_update_entity(
    "update.home_assistant_operating_system_update", "Home Assistant Operating System", "16.3", "16.3"
)
HA_SUPERVISOR_UPDATE = ha_update_entity(
    "update.home_assistant_supervisor_update", "Home Assistant Supervisor", "2026.11.2", "2026.11.2"
)

HA_STATES: dict[str, dict[str, Any]] = {
    "update.home_assistant_core_update": HA_CORE_UPDATE,
    "update.home_assistant_operating_system_update": HA_OS_UPDATE,
    "update.home_assistant_supervisor_update": HA_SUPERVISOR_UPDATE,
}

JELLYFIN_PUBLIC_INFO: dict[str, Any] = {
    "LocalAddress": "http://192.0.2.40:8096",
    "ServerName": "media-example",
    "Version": "10.11.10",
    "ProductName": "Jellyfin Server",
    "OperatingSystem": "",
    "Id": "00000000000000000000000000000001",
    "StartupWizardCompleted": True,
}

JELLYFIN_SYSTEM_INFO: dict[str, Any] = {
    **JELLYFIN_PUBLIC_INFO,
    "PackageName": "invented-package",
    "HasPendingRestart": True,
    "IsShuttingDown": False,
    "SupportsLibraryMonitor": True,
    "WebSocketPortNumber": 8096,
    "CompletedInstallations": [],
    "CanSelfRestart": True,
    "CanLaunchWebBrowser": False,
    "CastReceiverApplications": [],
    "HasUpdateAvailable": False,
}

JELLYFIN_SESSIONS: list[dict[str, Any]] = [
    {"Id": "session-1", "UserName": "viewer-a", "Client": "Example Client", "DeviceName": "tv-example"},
    {"Id": "session-2", "UserName": "viewer-b", "Client": "Example Client", "DeviceName": "tablet-example"},
]


def github_advisory(
    ghsa_id: str,
    packages: list[tuple[str, str, str | None, str | None]],
    *,
    severity: str | None = "high",
    cve_id: str | None = None,
    score: float | None = None,
    summary: str = "Invented advisory",
    withdrawn: bool = False,
) -> dict[str, Any]:
    """A repository security advisory as the GitHub REST API lists it;
    ``packages``: ``(ecosystem, name, vulnerable_version_range,
    patched_versions)`` per vulnerability."""
    return {
        "ghsa_id": ghsa_id,
        "cve_id": cve_id,
        "url": f"https://api.github.com/repos/example/example/security-advisories/{ghsa_id}",
        "html_url": f"https://github.com/example/example/security/advisories/{ghsa_id}",
        "summary": summary,
        "description": "An invented description.",
        "severity": severity,
        "identifiers": [{"type": "GHSA", "value": ghsa_id}] + ([{"type": "CVE", "value": cve_id}] if cve_id else []),
        "state": "withdrawn" if withdrawn else "published",
        "published_at": "2026-10-01T12:00:00Z",
        "withdrawn_at": "2026-10-02T12:00:00Z" if withdrawn else None,
        "vulnerabilities": [
            {
                "package": {"ecosystem": ecosystem, "name": name},
                "vulnerable_version_range": affected,
                "patched_versions": patched,
                "vulnerable_functions": [],
            }
            for ecosystem, name, affected, patched in packages
        ],
        "cvss_severities": {
            "cvss_v3": {"vector_string": None, "score": score},
            "cvss_v4": {"vector_string": None, "score": None},
        },
        "cwe_ids": [],
    }


HA_ADVISORIES: list[dict[str, Any]] = [
    github_advisory(
        "GHSA-aaaa-bbbb-cccc", [("", "Home Assistant Core", "< 2026.12.0", "2026.12.0")], cve_id="CVE-2099-0001"
    ),
    github_advisory(
        "GHSA-dddd-eeee-ffff",
        [
            ("", "Home Assistant Operating System", "<= 16.3", "16.4"),
            ("", "Home Assistant Supervisor", "≤ 2026.11.1", "2026.11.2"),
        ],
        severity="critical",
        score=9.6,
    ),
    # A companion app: not the server, never mapped.
    github_advisory("GHSA-gggg-hhhh-jjjj", [("android", "Home Assistant Companion app", "<2026.5.0", "2026.5.0")]),
    # A free-text range: not mapped (no approximation).
    github_advisory("GHSA-kkkk-mmmm-nnnn", [("pip", "homeassistant", "2025.02 to 2026.01", "2026.01")]),
    # No upper bound: not mapped.
    github_advisory("GHSA-pppp-qqqq-rrrr", [("pip", "homeassistant", ">=2025.1.0", ">=2025.6.0")], severity="medium"),
]

JELLYFIN_ADVISORIES: list[dict[str, Any]] = [
    github_advisory("GHSA-ssss-tttt-vvvv", [("", "", "< 10.11.11, > 10.9.0", "10.11.11")], severity="medium"),
    github_advisory("GHSA-wwww-xxxx-yyyy", [("", "Jellyfin", "<=10.10.6", "10.10.7")], score=7.5),
    # A pre-release in the range: not mapped.
    github_advisory("GHSA-zzzz-2222-3333", [("", "", "<= 12.0-RC5", "12.0")]),
]
