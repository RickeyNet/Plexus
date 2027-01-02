"""Topology source provider keys of earlier releases, read as their current key.

A source's provider key is stored in ``meraki_orgs.provider``, in its
snapshots and in ``software_versions.source``. A renamed key keeps a legacy
alias here so rows and snapshots written by an older release still read as
the current provider (migration 0070 renamed the stored rows; snapshots and
API callers may still carry the old key).

No imports: the source routes, the device import and the software tracker
all read keys through this module without importing each other.
"""

from __future__ import annotations

# An FMC was "anyconnect" while it only drew remote access VPN headends.
LEGACY_PROVIDERS: dict[str, str] = {"anyconnect": "fmc"}

# Fabric addresses identify devices only inside one source. Import and
# topology must use an explicit source link, never an IP or name match.
FABRIC_PROVIDERS = ("cisco_sdwan", "cisco_aci")


def provider_key(provider: str | None) -> str:
    """A provider key as stored now: legacy keys map to their current one."""
    key = str(provider or "").strip().lower()
    return LEGACY_PROVIDERS.get(key, key)
