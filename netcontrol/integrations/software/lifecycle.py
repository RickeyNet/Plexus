"""Software end of life: the release series of a version and whether that
series still gets security fixes, with no I/O.

A **series** is the release line a version belongs to. OPNsense names it in
the version itself: the year and the month of the major release
(``25.1.4_1`` -> ``25.1``, business edition ``24.10.2`` -> ``24.10``; the
firmware status calls it ``product_series``). For every other platform the
series is what an administrator's entry names: an entry ``17.9`` covers
``17.9.4a`` but not ``17.90.1`` (a prefix on a version component boundary,
as the advisory specification ``17.9.*``), and the longest matching entry
wins.

An **entry** (``software_eol_entries``) gives one series of one platform its
end-of-life date: the day security fixes stop. It is how every platform
gets a status, and it overrides a built-in date where one exists.

Cisco ACI and Catalyst SD-WAN use the published end of vulnerability/security
support. The later contract support date is informational only. IOS XE
shares its platform with inventory, so the built-in rule and its generated
advisories are scoped to Manager sources.

VMware ESXi and vCenter Server need no entry for the releases in
``VSPHERE_GENERAL_SUPPORT``. Their series is the first two numbers of the
version (``8.0.3-24022510`` -> ``8.0``), and the date is the end of general
support the vendor **published** for that release: the day it stops
receiving new security patches (source ``published``, not an estimate). A
release that is not in the table (9.0: no published date was confirmed when
it was written) is ``unknown`` until an administrator's entry names it.

OPNsense needs no entry. Its release engineering (``Makefile`` of
opnsense/core, ``CORE_NEXT``) knows two major series a year per edition:
community ``YY.1`` -> ``YY.7`` -> ``YY+1.1`` and business ``YY.4`` ->
``YY.10`` -> ``YY+1.4``, and a series is maintained until its successor is
released. The successor's release day is not known in advance, but every
community major so far shipped inside its month (between the 2nd and the
31st, most in the last week), so the **estimate** is the last day of the
successor's release month: never early (a firewall on the newest series is
not called end of life before its successor exists), at most about a month
late. The ``ending`` window warns before it. A firewall that reports a
newer major release as available (``upgrade_major_version`` of
``core/firmware/status``, carried as ``major_upgrade``) **reports** its
series superseded, which makes it end of life on the day the successor is
offered, before the estimated date (its ``date`` stays the estimate, so
``days`` may still be positive; the basis says why). An administrator's
entry wins over both.

``evaluate`` folds this into one status per device: ``supported``,
``ending`` (the date is within the warning window), ``end_of_life`` (the
date has come) or ``unknown`` (no entry and no built-in rule); the source
is ``entry``, ``estimate``, ``reported`` or ``published``. ``lifecycle_advisories`` turns
the series that are ending or end of life into generated advisories of the
source ``lifecycle`` that the software tracker matches, alerts and notifies
on like any other (``netcontrol.routes.software_eol``).
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from netcontrol.hardware_lifecycle import MAX_WARN_DAYS, days_until
from netcontrol.integrations.software.versions import (
    ACI_PLATFORMS,
    PLATFORMS,
    SDWAN_PLATFORMS,
    SDWAN_XE_LIFECYCLE_PREFIX,
    aci_version,
    canonical_version,
    compare_versions,
    extract_version,
    sdwan_version,
    version_matches,
)

__all__ = [
    "ADVISORY_PREFIX",
    "ADVISORY_SOURCE",
    "DEFAULT_WARN_DAYS",
    "ENTRY_SOURCES",
    "MAX_WARN_DAYS",
    "STATUSES",
    "VSPHERE_GENERAL_SUPPORT",
    "VSPHERE_PLATFORMS",
    "WINDOWS_SERVER",
    "WINDOWS_SERVER_SUPPORT",
    "WARN_DAYS_SETTING",
    "evaluate",
    "fleet_statuses",
    "lifecycle_advisories",
    "lifecycle_advisory_id",
    "opnsense_estimate",
    "opnsense_successor",
    "series_evidence",
    "series_matches",
    "series_of",
    "series_spec",
    "status_counts",
    "status_text",
    "warn_days_setting",
]

STATUSES = ("supported", "ending", "end_of_life", "unknown")
ENTRY_SOURCES = ("manual", "import")
DEFAULT_WARN_DAYS = 60
# The software setting that holds the warning window.
WARN_DAYS_SETTING = "eol_warn_days"
ADVISORY_SOURCE = "lifecycle"
ADVISORY_PREFIX = f"{ADVISORY_SOURCE}:"
OPNSENSE = "opnsense"
OPNSENSE_RELEASES_URL = "https://docs.opnsense.org/releases.html"

# Table 1 of each Cisco release bulletin: End of Vulnerability/Security
# Support, Last Date of Support. The two product lines have separate notices.
_CISCO_BULLETINS = "https://www.cisco.com/c/en/us/products/collateral/"
_ACI_BULLETINS = _CISCO_BULLETINS + "cloud-systems-management/application-policy-infrastructure-controller-apic/"
_ACI_SUPPORT = {
    **dict.fromkeys(("5.0", "5.1", "15.0", "15.1"), ("2023-03-15", "2023-12-31", "apic-5x-15x-sw-eol.pdf")),
    **dict.fromkeys(("5.2", "15.2"), ("2025-12-31", "2026-12-31", "aci-software-releases-5-2-and-15-2-eol.html")),
    **dict.fromkeys(("5.3", "15.3"), ("2025-12-31", "2026-12-31", "aci-software-releases-5-3-and-15-3-eol.html")),
}
_SDWAN_SUPPORT = {
    "20.6": ("2024-09-30", "2026-03-30"),
    "20.9": ("2026-09-30", "2027-03-30"),
    "20.12": ("2027-09-30", "2028-03-31"),
    "20.15": ("2028-09-30", "2029-03-30"),
    "20.18": ("2029-09-30", "2030-03-30"),
}
_SDWAN_XE_SUPPORT = {
    "17.6": ("2024-09-30", "2026-03-31"),
    "17.9": ("2026-09-30", "2027-03-31"),
    "17.12": ("2027-09-30", "2028-03-31"),
    "17.15": ("2028-09-30", "2029-03-31"),
    "17.18": ("2029-09-30", "2030-03-30"),
}

# A major release's minor number -> (its successor's minor number, years
# to add), as ``CORE_NEXT`` of opnsense/core's Makefile computes it.
_OPNSENSE_SUCCESSOR = {1: (7, 0), 7: (1, 1), 4: (10, 0), 10: (4, 1)}
_OPNSENSE_SERIES = re.compile(r"^(\d{2})\.(\d{1,2})(?!\d)")
# VMware ESXi and vCenter Server: release -> the end of general support the
# vendor published for it (both products share a release's date). Sources:
# the vendor's knowledge base articles "End of General Support for vSphere
# 6.5 and vSphere 6.7" (89305), "... for vSphere 7.0" (415405, moved from
# 2025-04-02) and "... for vSphere 8.0" (459135). Add a release only with
# its published date; a release left out reads as unknown.
VSPHERE_PLATFORMS = ("esxi", "vcenter")
VSPHERE_GENERAL_SUPPORT = {
    "6.5": "2022-10-15",
    "6.7": "2022-10-15",
    "7.0": "2025-10-02",
    "8.0": "2027-10-11",
}
VSPHERE_LIFECYCLE_URL = "https://support.broadcom.com/group/ecx/productlifecycle"
# Windows Server (a Hyper-V server's own system): build -> (release, the end
# of extended support the vendor published for it, after which it gets no
# security update). Source: the vendor's "Windows Server release
# information" table of long-term servicing releases. Add a release only
# with its published date; a build left out reads as unknown.
WINDOWS_SERVER = "windows-server"
WINDOWS_SERVER_SUPPORT = {
    "10.0.14393": ("2016", "2027-01-12"),
    "10.0.17763": ("2019", "2029-01-09"),
    "10.0.20348": ("2022", "2031-10-14"),
    "10.0.26100": ("2025", "2034-11-14"),
}
WINDOWS_SERVER_LIFECYCLE_URL = "https://learn.microsoft.com/windows/release-health/windows-server-release-info"
_WINDOWS_SERIES = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?!\d)")
_VSPHERE_SERIES = re.compile(r"^(\d+)\.(\d+)(?!\d)")
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._\-]+")
# What the title of an end-of-life advisory says (an ending one says
# "reaches end of life").
_EOL_TITLE = " is end of life"


# ── Series ───────────────────────────────────────────────────────────────────


def series_matches(version: Any, series: str) -> bool:
    """Whether ``version`` belongs to ``series``: the series is a prefix of
    the version on a component boundary (``17.9`` covers ``17.9.4a``, not
    ``17.90.1``)."""
    return bool(str(series or "").strip()) and version_matches(version, series_spec(series))


def series_spec(series: str) -> str:
    """The version specification of every version of ``series``."""
    return f"{str(series).strip()}.*"


def _opnsense_series(version: Any) -> str:
    match = _OPNSENSE_SERIES.match(canonical_version(version))
    return f"{int(match.group(1))}.{int(match.group(2))}" if match else ""


def _vsphere_series(version: Any) -> str:
    match = _VSPHERE_SERIES.match(extract_version(version))
    return f"{int(match.group(1))}.{int(match.group(2))}" if match else ""


def _windows_series(version: Any) -> str:
    match = _WINDOWS_SERIES.match(str(version or "").strip())
    return ".".join(str(int(part)) for part in match.groups()) if match else ""


def _cisco_support(platform: str, series: str, source: str) -> tuple[str, str, str] | None:
    if platform in ACI_PLATFORMS and series in _ACI_SUPPORT:
        security, last, bulletin = _ACI_SUPPORT[series]
        return security, last, _ACI_BULLETINS + bulletin
    if platform not in SDWAN_PLATFORMS and platform != "ios-xe":
        return None
    release = series.replace(".", "-")
    if platform == "ios-xe" and source == "cisco_sdwan" and series in _SDWAN_XE_SUPPORT:
        path = f"ios-nx-os-software/ios-xe-17/ios-xe-{release}-x-eol.html"
        return (*_SDWAN_XE_SUPPORT[series], _CISCO_BULLETINS + path)
    if platform == "ios-xe" or series not in _SDWAN_SUPPORT:
        return None
    # 20.9 was the last vEdge release. Later notices cover control components.
    if platform == "sdwan-vedge" and series not in ("20.6", "20.9"):
        return None
    bulletin = "viptela-software-release-20-6-v" if series == "20.6" else f"sdwan-release-{release}-x"
    return (*_SDWAN_SUPPORT[series], f"{_CISCO_BULLETINS}routers/sd-wan/{bulletin}-eol.html")


def series_of(platform: str, version: Any, entries: list[dict] | None = None, *, source: str = "") -> str:
    """The release series of ``version`` on ``platform`` (``""`` when there
    is none): OPNsense by its own rule, every other platform by the longest
    enabled entry of the platform the version belongs to. ESXi and vCenter
    take such an entry when one matches, else the release (``8.0``);
    Windows Server likewise, else its build (``10.0.20348``); Catalyst
    SD-WAN and Cisco ACI likewise, else their major and minor release."""
    if platform == OPNSENSE:
        return _opnsense_series(version)
    if platform == "aci-unverified" or (platform in ACI_PLATFORMS and not aci_version(platform, version)):
        return ""
    if platform == "sdwan-unclassified" and not sdwan_version(version):
        return ""
    best = ""
    for entry in entries or []:
        series = str(entry.get("series") or "").strip()
        if (
            entry.get("platform") == platform
            and entry.get("enabled", True)
            and len(series) > len(best)
            and series_matches(version, series)
        ):
            best = series
    if not best and platform in VSPHERE_PLATFORMS:
        return _vsphere_series(version)
    if not best and platform == WINDOWS_SERVER:
        return _windows_series(version)
    if not best and platform in ACI_PLATFORMS:
        return aci_version(platform, version).partition("(")[0]
    if not best and (platform in SDWAN_PLATFORMS or (platform == "ios-xe" and source == "cisco_sdwan")):
        return ".".join(sdwan_version(version).split(".")[:2])
    return best


def opnsense_successor(series: str) -> str:
    """The OPNsense major series released after ``series`` (``""`` for a
    series that is not ``YY.1``, ``YY.4``, ``YY.7`` or ``YY.10``)."""
    match = _OPNSENSE_SERIES.match(str(series or ""))
    if not match:
        return ""
    year, minor = int(match.group(1)), int(match.group(2))
    if minor not in _OPNSENSE_SUCCESSOR:
        return ""
    next_minor, years = _OPNSENSE_SUCCESSOR[minor]
    return f"{year + years}.{next_minor}"


def opnsense_estimate(series: str) -> str:
    """The estimated end of life of an OPNsense series as ``YYYY-MM-DD``:
    the last day of its successor's release month (``""`` when the series
    has no known successor). Never early, at most about a month late; the
    firewall's own report of the new major release ends the series on the
    exact day, earlier."""
    successor = opnsense_successor(series)
    if not successor:
        return ""
    year_text, month_text = successor.split(".")
    year, month = 2000 + int(year_text), int(month_text)
    return date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def _newer_series(platform: str, series: str, reported: Any) -> str:
    """The series of a reported major release when it is newer than
    ``series`` (``""`` otherwise)."""
    found = series_of(platform, reported)
    if not found or not series or found == series:
        return ""
    return found if compare_versions(found, series) > 0 else ""


# ── Status ───────────────────────────────────────────────────────────────────


def warn_days_setting(raw: Any) -> int:
    """The warning window of the software settings, in days (the default
    when unset or out of range)."""
    try:
        days = int(raw)
    except TypeError, ValueError:
        return DEFAULT_WARN_DAYS
    return days if 1 <= days <= MAX_WARN_DAYS else DEFAULT_WARN_DAYS


def _entry_for(platform: str, series: str, entries: list[dict] | None) -> dict | None:
    if not series:
        return None
    return next(
        (
            e
            for e in entries or []
            if e.get("platform") == platform and str(e.get("series") or "").strip() == series and e.get("enabled", True)
        ),
        None,
    )


def evaluate(
    platform: str,
    version: Any,
    today: date,
    entries: list[dict] | None = None,
    *,
    reported: Any = "",
    source: str = "",
    warn_days: int = DEFAULT_WARN_DAYS,
) -> dict[str, Any]:
    """The end-of-life status of one device on ``today``.

    ``entries``: the administrator's entries (any platform); ``reported``:
    a newer major release the device itself reports as available.
    Returns ``series``, ``status`` (one of ``STATUSES``), ``date`` (the end
    of life, ``YYYY-MM-DD``, or ``None``), ``days`` (to that date; negative
    once passed), ``source`` (``entry``, ``estimate``, ``reported``,
    ``published`` or ``""``), ``estimate`` (whether the date is an estimate), ``basis`` (one
    line saying why), ``successor`` (the series that supersedes it, when
    known) and the entry's ``url`` and ``release_date``.
    """
    series = series_of(platform, version, entries, source=source)
    result: dict[str, Any] = {
        "series": series,
        "status": "unknown",
        "date": None,
        "days": None,
        "source": "",
        "estimate": False,
        "basis": "",
        "successor": "",
        "url": "",
        "release_date": "",
    }
    if not series:
        result["basis"] = "No end-of-life entry covers this version."
        return result
    label = PLATFORMS.get(platform, PLATFORMS["other"])["label"]
    entry = _entry_for(platform, series, entries)
    if entry and entry.get("eol_date"):
        result.update(
            date=str(entry["eol_date"]),
            source="entry",
            url=str(entry.get("url") or ""),
            release_date=str(entry.get("release_date") or ""),
            basis=f"Administrator entry: {label} {series} ends on {entry['eol_date']}.",
        )
    elif support := _cisco_support(platform, series, source):
        published, last_support, url = support
        result.update(
            date=published,
            source="published",
            url=url,
            basis=f"Cisco security fixes for {label} {series} end on {published}. "
            f"Last date of contract support: {last_support}.",
        )
    elif platform == OPNSENSE:
        estimate = opnsense_estimate(series)
        successor = _newer_series(platform, series, reported)
        result["successor"] = successor or opnsense_successor(series)
        result["url"] = OPNSENSE_RELEASES_URL
        if successor:
            result.update(
                date=estimate or None,
                source="reported",
                basis=f"The firewall reports major release {canonical_version(reported)} is available: "
                f"{label} {series} is superseded.",
            )
        elif estimate:
            result.update(
                date=estimate,
                source="estimate",
                estimate=True,
                basis=f"Estimate: {label} {series} is maintained until {result['successor']} is released, "
                f"due in {date.fromisoformat(estimate).strftime('%B %Y')}.",
            )
        else:
            result["basis"] = f"{label} {series} is not a known major series."
            return result
    elif platform in VSPHERE_PLATFORMS and series in VSPHERE_GENERAL_SUPPORT:
        published = VSPHERE_GENERAL_SUPPORT[series]
        result.update(
            date=published,
            source="published",
            url=VSPHERE_LIFECYCLE_URL,
            basis=f"The vendor's published end of general support for {label} {series} is {published}: "
            "no new security patches after it.",
        )
    elif platform == WINDOWS_SERVER and series in WINDOWS_SERVER_SUPPORT:
        release, published = WINDOWS_SERVER_SUPPORT[series]
        result.update(
            date=published,
            source="published",
            url=WINDOWS_SERVER_LIFECYCLE_URL,
            basis=f"The vendor's published end of extended support for {label} {release} ({series}) is "
            f"{published}: no security updates after it.",
        )
    else:
        result["basis"] = f"No end-of-life entry for {label} {series}."
        return result
    days = days_until(result["date"], today)
    result["days"] = days
    if result["source"] == "reported" or (days is not None and days <= 0):
        result["status"] = "end_of_life"
    elif days is not None and days <= warn_days:
        result["status"] = "ending"
    elif days is not None:
        result["status"] = "supported"
    return result


def status_text(status: dict[str, Any]) -> str:
    """One line for a status: ``End of life since 2026-01-31 (estimate)``,
    ``Ends on 2026-12-01, in 10 days (entry)``."""
    when, days = status.get("date"), status.get("days")
    kind = status.get("status")
    if kind == "end_of_life":
        if status.get("source") == "reported":
            return f"End of life: {str(status.get('basis') or '').rstrip('.')}"
        text = f"End of life since {when}"
    elif kind == "ending":
        text = f"Ends on {when}, in {days} day{'s' if days != 1 else ''}"
    elif kind == "supported":
        text = f"Supported until {when}"
    else:
        return "Unknown: " + str(status.get("basis") or "no end-of-life information").rstrip(".")
    if status.get("source") == "published":
        return f"{text} (the vendor's published date)"
    return f"{text} ({'estimate' if status.get('estimate') else 'administrator entry'})"


def series_evidence(devices: list[dict]) -> dict[tuple[str, str], str]:
    """``(platform, series) -> the newest major release`` any device of that
    series reports as available. A newer major series is a fact about the
    series, so one firewall's report counts for every device on it."""
    found: dict[tuple[str, str], str] = {}
    for device in devices:
        reported = canonical_version(device.get("major_upgrade"))
        platform = str(device.get("platform") or "")
        if not reported or platform != OPNSENSE:
            continue
        key = (platform, series_of(platform, device.get("version")))
        if key[1] and (key not in found or compare_versions(reported, found[key]) > 0):
            found[key] = reported
    return found


def fleet_statuses(
    devices: list[dict], entries: list[dict], today: date, *, warn_days: int = DEFAULT_WARN_DAYS
) -> dict[str, dict[str, Any]]:
    """``device_key -> evaluate(...)`` for every tracked device."""
    evidence = series_evidence(devices)
    statuses: dict[str, dict[str, Any]] = {}
    for device in devices:
        platform = str(device.get("platform") or "")
        series = series_of(platform, device.get("version"), entries) if platform == OPNSENSE else ""
        statuses[str(device.get("device_key") or "")] = evaluate(
            platform,
            device.get("version"),
            today,
            entries,
            reported=evidence.get((platform, series), ""),
            source=str(device.get("source") or ""),
            warn_days=warn_days,
        )
    return statuses


def status_counts(statuses: list[dict[str, Any]]) -> dict[str, int]:
    """How many of ``statuses`` are in each of ``STATUSES``."""
    counts = dict.fromkeys(STATUSES, 0)
    for status in statuses:
        counts[status.get("status") or "unknown"] += 1
    return counts


# ── Generated advisories ─────────────────────────────────────────────────────


def lifecycle_advisory_id(platform: str, series: str) -> str:
    """``lifecycle:<platform>:<series>`` (characters an advisory id cannot
    hold become ``-``)."""
    return f"{ADVISORY_PREFIX}{platform}:{_ID_UNSAFE.sub('-', series)}"[:120]


def lifecycle_advisories(
    devices: list[dict], entries: list[dict], today: date, *, warn_days: int = DEFAULT_WARN_DAYS
) -> list[dict[str, Any]]:
    """One advisory per series that is ending or end of life and runs on at
    least one tracked device: ``high`` once end of life (no more security
    fixes), ``low`` while ending. It normally matches the series on the
    platform (``<series>.*``), names no CVE, and carries the status it
    was generated for as ``status``."""
    statuses = fleet_statuses(devices, entries, today, warn_days=warn_days)
    by_series: dict[tuple[str, str], dict[str, Any]] = {}
    exact_versions: dict[tuple[str, str], set[str]] = {}
    for device in devices:
        status = statuses.get(str(device.get("device_key") or ""))
        if not status or status["status"] not in ("ending", "end_of_life"):
            continue
        key = (str(device.get("platform") or ""), status["series"])
        by_series.setdefault(key, status)
        if key[0] in ACI_PLATFORMS or (status["source"] == "published" and (key[0] in SDWAN_PLATFORMS or key[0] == "ios-xe")):
            # A more specific administrator entry may extend support for
            # just one rebuild. Do not alert it through the broader series.
            exact_versions.setdefault(key, set()).add(device["version"])
    advisories: list[dict[str, Any]] = []
    for (platform, series), status in sorted(by_series.items()):
        label = PLATFORMS.get(platform, PLATFORMS["other"])["label"]
        advisory_id = lifecycle_advisory_id(platform, series)
        if platform == "ios-xe" and status["source"] == "published":
            advisory_id = SDWAN_XE_LIFECYCLE_PREFIX + series
            label = f"{label} (Catalyst SD-WAN)"
        ended = status["status"] == "end_of_life"
        when = status["date"] or ""
        if ended:
            title = f"{label} {series}{_EOL_TITLE}"
        else:
            title = f"{label} {series} reaches end of life on {when}" + (" (estimate)" if status["estimate"] else "")
        successor = status.get("successor") or ""
        advisories.append(
            {
                "advisory_id": advisory_id,
                "source": ADVISORY_SOURCE,
                "title": title,
                "severity": "high" if ended else "low",
                "cvss": None,
                "platform": platform,
                "product_match": "",
                "affected_versions": sorted(exact_versions.get((platform, series), ())) or [series_spec(series)],
                "fixed_versions": [successor] if successor else [],
                "cves": [],
                "device_keys": [],
                "url": status.get("url") or "",
                "published": when,
                "summary": f"{status_text(status)}. {status['basis']}"
                + (" No more security fixes are released for this series." if ended else ""),
                "enabled": True,
                "status": status["status"],
            }
        )
    return advisories
