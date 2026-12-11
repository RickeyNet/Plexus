"""What the Meraki wireless reads share: the numbers, bands and rows of their
answers, and the radios of an access point that are off.

A radio set to **Off** on the dashboard's Radio settings page is an override
of the AP, over its RF profile. Only the override reads say so
(``parse_radio_overrides``): the status and utilization reads go on listing
the band. The RF profile of an AP turns bands off too
(``rf_profile_bands_off``), and a radio may be down by its status
(``parse_radios_down``). Used by the AP planner import (``floor_plans.py``)
and by the access points of a collection (``wireless.py``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

BANDS = ("2.4", "5", "6")
# ``getOrganizationWirelessRadioOverridesByDevice``, under the organization.
OVERRIDES_PATH = "wireless/radio/overrides/byDevice"
# That list allows 100 rows a page at most.
OVERRIDES_PER_PAGE = 100
# ``getOrganizationWirelessRadioStatusesByDevice`` (beta), under the organization.
STATUSES_PATH = "wireless/radio/statuses/byDevice"
# ``getOrganizationWirelessRfProfilesAssignmentsByDevice``, under the organization.
RF_ASSIGNMENTS_PATH = "wireless/rfProfiles/assignments/byDevice"
# The bands an RF profile's ``bandOperationMode`` turns off. ``dual`` is
# older than 6 GHz and ``multi`` names no band: they say none is off.
_MODE_BANDS_OFF = {
    "2.4ghz": frozenset({"5", "6"}),
    "5ghz": frozenset({"2.4", "6"}),
    "6ghz": frozenset({"2.4", "5"}),
}


def number(value: Any) -> float | None:
    """A finite number from ``18``, ``18.5``, ``"18 dBm"`` or ``"80 MHz"``;
    ``None`` otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        result = float(value)
    elif isinstance(value, str):
        match = re.match(r"\s*(-?\d+(?:\.\d+)?)", value)
        if not match:
            return None
        result = float(match.group(1))
    else:
        return None
    return result if math.isfinite(result) else None


def band_key(value: Any) -> str | None:
    """``"2.4"``, ``"5"`` or ``"6"`` from ``"2.4 GHz"``, ``"5"``, ``5``,
    ``"6 GHz"`` and the like; ``None`` for anything else."""
    result = number(value)
    if result is None:
        return None
    for band in BANDS:
        if abs(result - float(band)) < 0.05:
            return band
    return None


def list_rows(value: Any) -> list[dict]:
    """Rows of a list response: rows themselves, or pages wrapping them in ``items``."""
    if isinstance(value, dict):
        value = value.get("items") if isinstance(value.get("items"), list) else [value]
    rows: list[dict] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and isinstance(item.get("items"), list):
            rows.extend(r for r in item["items"] if isinstance(r, dict))
        elif isinstance(item, dict):
            rows.append(item)
    return rows


def serial_key(value: Any) -> str:
    return str(value or "").strip().upper()


def parse_radio_overrides(pages: Any) -> dict[str, frozenset[str]]:
    """``{serial: bands turned off}`` from the radio overrides by device
    (rows, or pages with ``items``): the bands whose override radios all
    have ``enabled`` false (``_bands_all_off``)."""
    return _bands_all_off(pages, lambda radio: radio.get("enabled") is False)


def parse_radios_down(pages: Any) -> dict[str, frozenset[str]]:
    """``{serial: bands down}`` from the radio statuses by device (rows, or
    pages with ``items``): the bands whose radios are all off the air
    (``DOWN_ADMIN``, ``DOWN_AUTO``, ``DOWN_FAILURE``, ``NO_SSID``). A null
    status (Meraki could not determine it) is not known to be down."""

    def down(radio: dict) -> bool:
        status = str(radio.get("status") or "").upper()
        return status.startswith("DOWN") or status == "NO_SSID"

    return _bands_all_off(pages, down)


def _bands_all_off(pages: Any, is_off: Callable[[dict], bool]) -> dict[str, frozenset[str]]:
    """``{serial: bands}`` where the AP has ``radios`` on the band and every
    one is off (an AP with two radios on a band keeps the band while one is
    on). APs with no such band are left out."""
    out: dict[str, frozenset[str]] = {}
    for row in list_rows(pages):
        serial = serial_key(row.get("serial"))
        by_band: dict[str, list[bool]] = {}
        for radio in row.get("radios") or []:
            band = band_key(radio.get("band")) if isinstance(radio, dict) else None
            if band is not None:
                by_band.setdefault(band, []).append(is_off(radio))
        off = frozenset(band for band, states in by_band.items() if all(states))
        if serial and off:
            out[serial] = off
    return out


def parse_rf_profile_ids(pages: Any) -> dict[str, str]:
    """``{serial: RF profile id}`` from the RF profile assignments by device
    (rows, or pages with ``items``)."""
    out: dict[str, str] = {}
    for row in list_rows(pages):
        serial = serial_key(row.get("serial"))
        profile = row.get("rfProfile")
        ident = profile.get("id") if isinstance(profile, dict) else None
        if serial and ident:
            out[serial] = str(ident)
    return out


def _bands_off(settings: Any) -> frozenset[str]:
    """The bands a band choice of an RF profile (its ``apBandSettings``, or
    the entry of one SSID) leaves out; none when it does not name the bands
    it uses."""
    if not isinstance(settings, dict):
        return frozenset()
    bands = settings.get("bands")
    listed = bands.get("enabled") if isinstance(bands, dict) else None
    enabled = {key for key in map(band_key, listed if isinstance(listed, list) else []) if key}
    if enabled:
        return frozenset(BANDS) - enabled
    return _MODE_BANDS_OFF.get(str(settings.get("bandOperationMode") or "").lower(), frozenset())


def _band_selection(profile: dict) -> str:
    return str(profile.get("bandSelectionType") or "").lower()


def chooses_bands_per_ssid(profile: dict) -> bool:
    """Whether the bands an RF profile turns off depend on the SSIDs of the network."""
    return _band_selection(profile) == "ssid"


def rf_profile_bands_off(profile: Any, ssids: Any) -> frozenset[str]:
    """The bands an RF profile (``getNetworkWirelessRfProfiles``) turns off:
    all of them when its radios do not transmit, the ones its **All SSIDs**
    band choice leaves out, or with a choice per SSID the ones no enabled
    SSID of the network (``ssids``) is on. An AP may have no radio for such
    a band. None is off where the profile does not say."""
    if not isinstance(profile, dict):
        return frozenset()
    transmission = profile.get("transmission")
    if isinstance(transmission, dict) and transmission.get("enabled") is False:
        return frozenset(BANDS)
    if _band_selection(profile) == "ap":
        return _bands_off(profile.get("apBandSettings"))
    if not chooses_bands_per_ssid(profile):
        return frozenset()
    per_ssid = profile.get("perSsidSettings")
    settings = per_ssid if isinstance(per_ssid, dict) else {}
    off = [_bands_off(settings.get(str(ssid.get("number")))) for ssid in list_rows(ssids) if ssid.get("enabled")]
    return frozenset.intersection(*off) if off else frozenset()


def profiles_bands_off(profile_ids: dict[str, str], profiles: Any, ssids: Any) -> dict[str, frozenset[str]]:
    """``{serial: bands its RF profile turns off}`` of one network's APs:
    ``profile_ids`` names the profile of each (``parse_rf_profile_ids``),
    ``profiles`` and ``ssids`` are the network's. An AP on a profile that is
    not listed (a built-in one), or that turns none off, is left out."""
    off = {str(p["id"]): rf_profile_bands_off(p, ssids) for p in list_rows(profiles) if p.get("id")}
    return {serial: off[ident] for serial, ident in profile_ids.items() if off.get(ident)}
