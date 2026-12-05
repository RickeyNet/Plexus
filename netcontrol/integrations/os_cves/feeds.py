"""The vendor security feeds Plexus downloads (docs/os-cve-feeds.md).

Each feed is the distribution's own machine-readable security data, at a
fixed HTTPS address on the distribution's own host. A feed key names one
distribution release (``ubuntu:noble``, ``debian:bookworm``) or a rolling
distribution (``arch``); the Debian releases share one download.
"""

from __future__ import annotations

from dataclasses import dataclass

MIB = 1024 * 1024
UBUNTU_RELEASES = {"22.04": "jammy", "24.04": "noble", "26.04": "resolute"}
DEBIAN_RELEASES = {"12": "bookworm", "13": "trixie"}
ARCH_FEED_URL = "https://security.archlinux.org/issues/all.json"
DEBIAN_FEED_URL = "https://security-tracker.debian.org/tracker/data/json"
UBUNTU_FEED_URL = "https://security-metadata.canonical.com/oval/com.ubuntu.{codename}.cve.oval.xml.bz2"


@dataclass(frozen=True)
class Feed:
    key: str
    family: str  # ubuntu, debian, arch
    label: str
    url: str
    format: str  # feed_parser format
    argument: str  # the release codename the parser reads, "" for none
    max_bytes: int  # the most the download may be
    manager: str  # the package manager of the inventory it matches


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
    else:
        return None
    return FEEDS.get(f"{distro}:{codename}") if codename else None
