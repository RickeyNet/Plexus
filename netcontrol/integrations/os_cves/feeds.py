"""The vendor security feeds Plexus downloads (docs/os-cve-feeds.md).

Each feed is the distribution's own machine-readable security data, at a
fixed HTTPS address on the distribution's own host. A feed key names one
distribution release (``ubuntu:noble``, ``debian:bookworm``) or a rolling
distribution (``arch``); the Debian releases share one download.

``windows`` is Microsoft's security update data for every Windows Server
release: one CVRF document a month from the Microsoft Security Response
Center, the newest ``WINDOWS_DOCUMENTS`` of them (``document_ids``),
downloaded one by one and parsed together.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

MIB = 1024 * 1024
UBUNTU_RELEASES = {"22.04": "jammy", "24.04": "noble", "26.04": "resolute"}
DEBIAN_RELEASES = {"12": "bookworm", "13": "trixie"}
ARCH_FEED_URL = "https://security.archlinux.org/issues/all.json"
DEBIAN_FEED_URL = "https://security-tracker.debian.org/tracker/data/json"
UBUNTU_FEED_URL = "https://security-metadata.canonical.com/oval/com.ubuntu.{codename}.cve.oval.xml.bz2"
# One document a month, named by year and English month (``2026-Nov``).
WINDOWS_FEED_URL = "https://api.msrc.microsoft.com/cvrf/v3.0/cvrf/"
# How many monthly documents are kept. A server whose build is older than
# the oldest of them is judged on these months only, and told so.
WINDOWS_DOCUMENTS = 4
# Microsoft releases a month's document on its second Tuesday, the 14th at
# the latest; until then the address of the current month may not exist.
WINDOWS_RELEASED_BY_DAY = 14
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Feed:
    key: str
    family: str  # ubuntu, debian, arch, windows
    label: str
    url: str  # with ``documents``, the address the document names are added to
    format: str  # feed_parser format
    argument: str  # the release codename the parser reads, "" for none
    max_bytes: int  # the most the download (with ``documents``, each one) may be
    manager: str  # the package manager of the inventory it matches
    documents: int = 0  # the monthly documents the feed is made of, 0 for one file


def _feeds() -> dict[str, Feed]:
    feeds = [
        Feed(
            f"ubuntu:{codename}",
            "ubuntu",
            f"Ubuntu {release} ({codename})",
            UBUNTU_FEED_URL.format(codename=codename),
            "ubuntu-oval",
            codename,
            64 * MIB,
            "dpkg",
        )
        for release, codename in UBUNTU_RELEASES.items()
    ]
    feeds += [
        Feed(
            f"debian:{codename}",
            "debian",
            f"Debian {release} ({codename})",
            DEBIAN_FEED_URL,
            "debian-tracker",
            codename,
            192 * MIB,
            "dpkg",
        )
        for release, codename in DEBIAN_RELEASES.items()
    ]
    feeds.append(Feed("arch", "arch", "Arch Linux", ARCH_FEED_URL, "arch-json", "", 32 * MIB, "pacman"))
    feeds.append(
        Feed(
            "windows",
            "windows",
            "Windows Server",
            WINDOWS_FEED_URL,
            "msrc-cvrf",
            "",
            128 * MIB,
            "windows",
            WINDOWS_DOCUMENTS,
        )
    )
    return {feed.key: feed for feed in feeds}


FEEDS = _feeds()


def feed_for(distro: str, release: str, codename: str) -> Feed | None:
    """The feed of a host's os-release ``ID``, ``VERSION_ID`` and
    ``VERSION_CODENAME``, or ``None`` when no feed covers it (the dnf
    family reads its advisories from the host's own repository metadata)."""
    distro = (distro or "").strip().lower()
    release = (release or "").strip()
    codename = (codename or "").strip().lower()
    if distro == "ubuntu":
        codename = codename if codename in UBUNTU_RELEASES.values() else UBUNTU_RELEASES.get(release, "")
    elif distro == "debian":
        codename = codename if codename in DEBIAN_RELEASES.values() else DEBIAN_RELEASES.get(release, "")
    elif distro == "arch":
        return FEEDS["arch"]
    elif distro == "windows":
        # One feed for every release: the build a server reports picks its rows.
        return FEEDS["windows"]
    else:
        return None
    return FEEDS.get(f"{distro}:{codename}") if codename else None


def document_ids(now: datetime, count: int) -> list[str]:
    """The names of the ``count`` monthly documents up to the month of
    ``now``, oldest first (the order the parser is given them in)."""
    month = now.year * 12 + now.month - 1
    return [f"{m // 12}-{_MONTHS[m % 12]}" for m in range(month - count + 1, month + 1)]
