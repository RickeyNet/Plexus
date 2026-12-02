"""Dashboard API payloads a topology collection read, kept for a compliance scan.

A topology collection (``collector.collect_organization``) and a compliance
scan (``compliance.collect_compliance_data``) of the same organization read
some of the same configuration objects with the same call. A scheduled
compliance scan may take those from the last topology collection instead of
reading them again, which spares the organization's API budget.

Only the paths of :func:`is_reusable` are kept: configuration that both
collectors read the same way. Never the inventory (organization, networks,
devices: always read live) and never anything live by nature (port statuses,
clients, uplink metrics). A "not applicable" answer (HTTP 400/404, which both
collectors turn into ``None``) is kept as a ``None`` payload; a failed call is
never kept. Entries are kept per organization entry (the source row id, not
the Dashboard organization id) for at most :data:`RETENTION_SECONDS`.

The store is in memory and per process: after a restart a scan reads live.
This module imports nothing from the collectors, which import it.
"""

from __future__ import annotations

import time
from typing import Any

# The longest a payload is kept. A reader asks for a shorter maximum age.
RETENTION_SECONDS = 3600

# Path suffixes after ``organizations/{id}/`` ...
_ORG_SUFFIXES = frozenset({"switch/ports/bySwitch"})
# ... and after ``networks/{id}/``. ``wireless/ssids`` is the SSID list only,
# not the per-SSID sub paths.
_NETWORK_SUFFIXES = frozenset(
    {
        "switch/stp",
        "appliance/firewall/l3FirewallRules",
        "appliance/firewall/portForwardingRules",
        "appliance/firewall/oneToOneNatRules",
        "wireless/ssids",
    }
)

# Monotonic clock, a module attribute so tests can move time.
_clock = time.monotonic

# org_ref -> path -> (monotonic time stored, scrubbed payload or None)
_entries: dict[int, dict[str, tuple[float, Any]]] = {}


def is_reusable(path: str) -> bool:
    """Whether a payload read from ``path`` (relative to the API base URL,
    e.g. ``networks/N1/switch/stp``) may be kept for a compliance scan."""
    parts = path.strip("/").split("/", 2)
    if len(parts) != 3 or not parts[1]:
        return False
    prefix, _ident, suffix = parts
    if prefix == "organizations":
        return suffix in _ORG_SUFFIXES
    if prefix == "networks":
        return suffix in _NETWORK_SUFFIXES
    return False


def _purge(now: float) -> None:
    for org_ref in list(_entries):
        kept = {p: e for p, e in _entries[org_ref].items() if now - e[0] <= RETENTION_SECONDS}
        if kept:
            _entries[org_ref] = kept
        else:
            del _entries[org_ref]


def remember(org_ref: int, path: str, payload: Any) -> None:
    """Keep the scrubbed ``payload`` (``None`` = not applicable) read from
    ``path`` for organization entry ``org_ref``. Other paths are ignored.

    The payload is kept as given, not copied (a deep copy of every switch
    port of a large organization would stall the event loop): the caller
    hands over an object it does not use again."""
    if not is_reusable(path):
        return
    now = _clock()
    _purge(now)
    _entries.setdefault(org_ref, {})[path] = (now, payload)


def recall(org_ref: int, path: str, max_age_seconds: float) -> tuple[bool, Any, float]:
    """``(True, payload, age_seconds)`` for a payload of ``path`` kept at most
    ``max_age_seconds`` (and :data:`RETENTION_SECONDS`) ago, where ``payload``
    may be ``None`` (not applicable); ``(False, None, 0.0)`` otherwise.

    The kept object itself is handed out, not a copy: the compliance
    collector and ``evaluate_profile`` only read payloads (they build new
    lists and dicts around them and never assign into, pop from or sort
    one), so a reader cannot change what a later reader gets."""
    entry = _entries.get(org_ref, {}).get(path)
    if entry is None:
        return False, None, 0.0
    age = max(0.0, _clock() - entry[0])
    if age > min(max_age_seconds, RETENTION_SECONDS):
        return False, None, 0.0
    return True, entry[1], age


def forget(org_ref: int) -> None:
    """Drop every payload kept for organization entry ``org_ref``."""
    _entries.pop(org_ref, None)


def clear() -> None:
    """Drop everything (tests)."""
    _entries.clear()
