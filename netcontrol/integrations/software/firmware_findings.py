"""Firmware status findings of a device, as generated advisories, with no I/O.

A device whose collector read its firmware status (Meraki's
``firmware_status``: ``current``, ``release_type``, ``latest_stable``,
``behind``, ``trains_behind``, ``next_upgrade``) gets up to three findings:
it is behind the latest stable release, it runs a beta or candidate release,
or an upgrade is scheduled. Each is an advisory of the source ``firmware``
scoped to that one device and its running version, so the tracker alerts on
it like any advisory and the alert resolves when the device's version
changes; a finding that no longer holds is withdrawn (no affected versions),
as :mod:`netcontrol.integrations.software.lifecycle` does.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["ADVISORY_PREFIX", "ADVISORY_SOURCE", "firmware_advisories"]

ADVISORY_SOURCE = "firmware"
ADVISORY_PREFIX = f"{ADVISORY_SOURCE}:"
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")


def firmware_advisory_id(kind: str, device_key: str) -> str:
    return f"{ADVISORY_PREFIX}{kind}:{_ID_UNSAFE.sub('-', device_key)}"[:120]


def _finding(status: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(kind, severity, text)`` of each finding of one status."""
    current = status.get("current") or ""
    found: list[tuple[str, str, str]] = []
    if current and status.get("behind"):
        trains = int(status.get("trains_behind") or 0)
        found.append(
            (
                "behind",
                "low" if trains >= 2 else "info",
                f"runs {current}, behind the latest stable release {status.get('latest_stable')}"
                + (f" ({trains} release trains)" if trains >= 2 else ""),
            )
        )
    release_type = status.get("release_type") or ""
    if current and release_type and release_type != "stable":
        found.append(("prerelease", "info", f"runs {current}, a {release_type} release (not stable)"))
    upcoming = status.get("next_upgrade") or {}
    if upcoming:
        target = f" to {upcoming['to']}" if upcoming.get("to") else ""
        when = f" at {upcoming['time']}" if upcoming.get("time") else ""
        found.append(("scheduled", "info", f"an upgrade{target} is scheduled{when}"))
    return found


_TITLES = {
    "behind": "Firmware behind the latest stable release",
    "prerelease": "Running a beta or candidate firmware",
    "scheduled": "Firmware upgrade scheduled",
}


def firmware_advisories(devices: list[dict]) -> list[dict[str, Any]]:
    """The advisories of the devices (``device_key``, ``name``, ``platform``,
    ``version``, ``firmware_status``) that have a finding."""
    advisories: list[dict[str, Any]] = []
    for device in devices:
        status = device.get("firmware_status")
        if not isinstance(status, dict) or not device.get("device_key") or not device.get("version"):
            continue
        for kind, severity, text in _finding(status):
            advisories.append(
                {
                    "advisory_id": firmware_advisory_id(kind, str(device["device_key"])),
                    "source": ADVISORY_SOURCE,
                    "title": f"{_TITLES[kind]}: {device.get('name') or device['device_key']}",
                    "severity": severity,
                    "cvss": None,
                    "platform": device.get("platform") or "",
                    "product_match": "",
                    "affected_versions": [str(device["version"])],
                    "fixed_versions": [status["latest_stable"]]
                    if kind == "behind" and status.get("latest_stable")
                    else [],
                    "cves": [],
                    "device_keys": [str(device["device_key"])],
                    "url": "",
                    "published": "",
                    "summary": f"{device.get('name') or device['device_key']} {text}.",
                    "enabled": True,
                }
            )
    return advisories
