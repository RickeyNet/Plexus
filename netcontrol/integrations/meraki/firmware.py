"""Meraki firmware status: what a network's devices run, what the Dashboard
offers and what is scheduled, with no I/O.

Two reads feed it (``GET /networks/{networkId}/firmwareUpgrades`` for the
running and available releases per product, ``GET
/organizations/{organizationId}/firmware/upgrades`` for the upgrades
scheduled across every network in one call). The collector keeps them as
``networks_detail[id]["firmware_upgrades"]`` and ``org["firmware_upgrades"]``;
:func:`device_status` folds them into the status stored on a device node
(``firmware_status``), which the software tracker turns into alerts
(``netcontrol.integrations.software.firmware_findings``).
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.software.versions import canonical_version, compare_versions, version_tokens

__all__ = [
    "NETWORK_KEY",
    "ORG_KEY",
    "device_status",
    "network_path",
    "org_path",
]

NETWORK_KEY = "firmware_upgrades"
ORG_KEY = "firmware_upgrades"
_ORG_SUFFIX = "firmware/upgrades"
# The network read has a different path from the organization one.
_NETWORK_SUFFIX = "firmwareUpgrades"

STABLE = "stable"
# Upgrade states of the organization list that still lie ahead or are running.
# The Dashboard does not document the values, so spacing, case and ``_``/``-``
# are ignored ("In Progress", "in_progress").
_OPEN_STATES = frozenset({"scheduled", "started", "pending", "inprogress"})


def _state(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def network_path(network_id: str) -> str:
    return f"networks/{network_id}/{_NETWORK_SUFFIX}"


def org_path(org_path_base: str) -> str:
    return f"{org_path_base}/{_ORG_SUFFIX}"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _release(value: Any) -> dict[str, str]:
    """``{"version", "type"}`` of a Dashboard firmware version object."""
    item = _dict(value)
    version = canonical_version(item.get("shortName") or item.get("firmware") or item.get("id"))
    return {"version": version, "type": str(item.get("releaseType") or "").strip().lower()}


def _train(version: str) -> tuple:
    return version_tokens(version)[:2]


def _scheduled_from_org(org_rows: Any, network_id: str, product: str) -> dict[str, str]:
    for row in org_rows if isinstance(org_rows, list) else []:
        item = _dict(row)
        if str(_dict(item.get("network")).get("id") or "") != network_id:
            continue
        if product not in [str(p) for p in item.get("productTypes") or []]:
            continue
        if _state(item.get("status")) not in _OPEN_STATES:
            continue
        return {"time": str(item.get("time") or ""), "to": _release(item.get("toVersion"))["version"]}
    return {}


def device_status(network_payload: Any, org_rows: Any, network_id: str, product: str) -> dict[str, Any]:
    """The firmware status of one product of one network, ``{}`` when the
    Dashboard gave nothing for it.

    ``current`` and ``release_type`` are the running release, ``latest_stable``
    the newest stable release available (or the running one), ``trains_behind``
    how many release trains (the first two numbers) newer than the running one
    carry a stable release, and ``next_upgrade`` the upgrade scheduled
    (``time`` and target ``to``), from the network read, else the organization
    list."""
    block = _dict(_dict(_dict(network_payload).get("products")).get(product))
    current = _release(block.get("currentVersion"))
    scheduled: dict[str, str] = {}
    upcoming = _dict(block.get("nextUpgrade"))
    if upcoming and (upcoming.get("time") or upcoming.get("toVersion")):
        scheduled = {"time": str(upcoming.get("time") or ""), "to": _release(upcoming.get("toVersion"))["version"]}
    if not scheduled:
        scheduled = _scheduled_from_org(org_rows, network_id, product)
    if not current["version"]:
        # An upgrade can still be known from the organization list alone.
        return {"next_upgrade": scheduled} if scheduled else {}
    stable = [
        r["version"]
        for r in (_release(v) for v in block.get("availableVersions") or [])
        if r["version"] and r["type"] == STABLE
    ]
    if current["type"] == STABLE:
        stable.append(current["version"])
    latest = ""
    for version in stable:
        if not latest or compare_versions(version, latest) > 0:
            latest = version
    newer_trains = {
        _train(v)
        for v in stable
        if compare_versions(v, current["version"]) > 0 and _train(v) != _train(current["version"])
    }
    return {
        "current": current["version"],
        "release_type": current["type"],
        "latest_stable": latest,
        "behind": bool(latest) and compare_versions(latest, current["version"]) > 0,
        "trains_behind": len(newer_trains),
        "next_upgrade": scheduled,
    }
