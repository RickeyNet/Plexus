"""Meraki floor plans, AP positions and radio state for the AP planner
import (``netcontrol/ap_planner.py``). Read-only: GET only, nothing is
written back to the Dashboard.

Dashboard API v1 reads, per network imported (checked against the
published API v1 reference, not against a live organization):

* ``GET /networks/{networkId}`` (``getNetwork``; scope
  ``dashboard:general:config:read``): ``name``, for the site name.
* ``GET /networks/{networkId}/floorPlans`` (``getNetworkFloorPlans``;
  ``dashboard:general:config:read``): per floor plan ``floorPlanId``,
  ``name``, ``floorNumber``, ``width`` and ``height`` (meters),
  ``imageUrl`` (a pre-signed link that expires), ``imageExtension``,
  ``topLeftCorner``, ``topRightCorner``, ``bottomLeftCorner`` and
  ``bottomRightCorner`` (``{lat, lng}``) and ``devices[]`` (``serial``,
  ``name``, ``mac``, ``model``, ``productType``, ``lat``, ``lng``).
* ``GET /organizations/{organizationId}/devices`` (``getOrganizationDevices``;
  ``dashboard:general:config:read``; ``networkIds[]``,
  ``productTypes[]=wireless``, ``perPage`` 1000): ``serial``, ``name``,
  ``mac``, ``model``, ``networkId``, ``productType``, ``lat``, ``lng``. The
  network's access points (MR and CW, ``wireless._is_wireless``) and their
  map positions.

With ``read_radios``:

* ``GET /organizations/{organizationId}/wireless/radio/statuses/byDevice``
  (``getOrganizationWirelessRadioStatusesByDevice``, a **beta** endpoint;
  ``wireless:telemetry:read``; ``networkIds[]``, ``perPage`` 1000, rows in
  ``{"items": [...]}``): per AP ``serial`` and ``radios[]`` (``band``
  ``2.4``/``5``/``6``, ``channel.value``, ``channel.width`` in MHz,
  ``power.transmit`` in dBm, else ``power.eirp.transmit``, ``status``).
  One call for the network. An organization without early API access
  refuses it; then, one call per AP:
* ``GET /devices/{serial}/wireless/status`` (``getDeviceWirelessStatus``;
  ``wireless:telemetry:read``): ``basicServiceSets[]`` (``band`` such as
  ``"2.4 GHz"``, ``channel``, ``channelWidth`` such as ``"20 MHz"``,
  ``power`` such as ``"18 dBm"``, ``enabled``, ``broadcasting``), grouped
  per band.
* ``GET /organizations/{organizationId}/wireless/rfProfiles/assignments/byDevice``
  (``getOrganizationWirelessRfProfilesAssignmentsByDevice``;
  ``wireless:config:read``; ``networkIds[]``, ``perPage`` 1000; rows in
  ``items``, the pages themselves in a list): per AP ``serial`` and
  ``rfProfile`` (``id``, ``name``). When refused, one call per AP:
* ``GET /devices/{serial}/wireless/radio/settings``
  (``getDeviceWirelessRadioSettings``; ``wireless:config:read``):
  ``rfProfileId``, and ``twoFourGhzSettings`` / ``fiveGhzSettings``
  ``channel``, ``channelWidth`` and ``targetPower`` (null: automatic).

A failed per-AP read is a warning, never a failed import. Without
``per_ap_fallback`` (the auto-sync after a collection) no per-AP call is
made: a refused organization read is one warning and leaves those values
unread. The floor plan
image is not on a Dashboard API host: ``fetch_floor_image`` downloads it
without the API key through the outbound address guard
(``outbound_http.send_request``).

Every value is parsed defensively: missing keys, numbers given as strings
with units (``"18 dBm"``, ``"80 MHz"``), bands as ``"5 GHz"`` or ``5``.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.floor_geometry import parse_corners, valid_latlng
from netcontrol.floor_images import ALLOWED_CONTENT_TYPES, MAX_IMAGE_BYTES, content_type_of, sniff_image_type
from netcontrol.integrations.meraki.client import MerakiApiError, MerakiClient
from netcontrol.integrations.meraki.wireless import _is_wireless
from netcontrol.routes.outbound_http import OutboundRequestError, ResponseTooLargeError, send_request

FLOOR_PLANS_PATH = "networks/{network_id}/floorPlans"
DEVICES_PATH = "organizations/{org_id}/devices"
RADIO_STATUSES_PATH = "organizations/{org_id}/wireless/radio/statuses/byDevice"
RF_ASSIGNMENTS_PATH = "organizations/{org_id}/wireless/rfProfiles/assignments/byDevice"
AP_STATUS_PATH = "devices/{serial}/wireless/status"
AP_RADIO_SETTINGS_PATH = "devices/{serial}/wireless/radio/settings"
PER_PAGE = 1000
BANDS = ("2.4", "5", "6")
_BAND_ORDER = {band: i for i, band in enumerate(BANDS)}
# Radio settings keys per band.
_SETTINGS_KEYS = {"twoFourGhzSettings": "2.4", "fiveGhzSettings": "5", "sixGhzSettings": "6"}
IMAGE_TIMEOUT_SECONDS = 30.0
IMAGE_TOTAL_TIMEOUT_SECONDS = 120.0
# Content types a storage host may give a file it knows nothing about.
_GENERIC_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})
# How many AP names a grouped warning lists.
_NAMES_LISTED = 5

ProgressFn = Callable[[dict], None]


class FloorImageFetchError(RuntimeError):
    """The floor plan image could not be downloaded or is not an image."""


# ── Parsing ───────────────────────────────────────────────────────────────────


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


def _int(value: Any) -> int | None:
    result = number(value)
    return int(result) if result is not None and result == int(result) else None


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


def _radio(band: str, enabled: bool, channel: Any, width: Any, power: Any) -> dict[str, Any]:
    power_dbm = number(power)
    return {
        "band": band,
        "enabled": bool(enabled),
        "channel": _int(channel),
        "width_mhz": _int(width),
        "power_dbm": round(power_dbm, 1) if power_dbm is not None else None,
    }


def _sorted_radios(radios: Iterable[dict]) -> list[dict]:
    return sorted(radios, key=lambda r: _BAND_ORDER.get(str(r.get("band")), 9))


def parse_wireless_status(body: Any) -> list[dict[str, Any]]:
    """The radios of one AP from ``GET /devices/{serial}/wireless/status``:
    one per band, enabled when any SSID broadcasts on it, the channel,
    width and power of its first broadcasting SSID (else of its first
    SSID with a channel)."""
    sets = body.get("basicServiceSets") if isinstance(body, dict) else None
    by_band: dict[str, list[dict]] = {}
    for bss in sets if isinstance(sets, list) else []:
        if not isinstance(bss, dict):
            continue
        band = band_key(bss.get("band"))
        if band is not None:
            by_band.setdefault(band, []).append(bss)
    radios = []
    for band, rows in by_band.items():
        live = [r for r in rows if r.get("enabled") is not False and r.get("broadcasting") is not False]
        source = next((r for r in live if number(r.get("channel")) is not None), None) or next(
            (r for r in rows if number(r.get("channel")) is not None), rows[0]
        )
        radios.append(_radio(band, bool(live), source.get("channel"), source.get("channelWidth"), source.get("power")))
    return _sorted_radios(radios)


def parse_radio_statuses(items: Any) -> dict[str, list[dict[str, Any]]]:
    """``{serial: radios}`` from the organization radio statuses by device
    (rows, or pages with ``items``)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in _rows(items):
        serial = _serial(row.get("serial"))
        if not serial:
            continue
        radios = []
        for radio in row.get("radios") or []:
            if not isinstance(radio, dict):
                continue
            band = band_key(radio.get("band"))
            if band is None:
                continue
            channel = _obj(radio.get("channel"))
            power = _obj(radio.get("power"))
            eirp = _obj(power.get("eirp"))
            transmit = power.get("transmit")
            if number(transmit) is None:
                transmit = eirp.get("transmit")
            status = str(radio.get("status") or "").upper()
            radios.append(_radio(band, status == "UP", channel.get("value"), channel.get("width"), transmit))
        out[serial] = _sorted_radios(radios)
    return out


def parse_radio_settings(body: Any) -> dict[str, Any]:
    """``{"rf_profile_id", "radios"}`` from ``GET /devices/{serial}/wireless/radio/settings``.
    A radio's ``channel`` / ``width_mhz`` / ``power_dbm`` is ``None`` and
    ``auto_channel`` / ``auto_power`` true where the AP picks it itself
    (the setting is null or absent; a width of 0 is automatic too)."""
    if not isinstance(body, dict):
        return {"rf_profile_id": "", "radios": []}
    radios = []
    for key, band in _SETTINGS_KEYS.items():
        settings = body.get(key)
        if not isinstance(settings, dict):
            continue
        width = _int(settings.get("channelWidth"))
        radio = _radio(band, True, settings.get("channel"), width or None, settings.get("targetPower"))
        radio["auto_channel"] = radio["channel"] is None
        radio["auto_power"] = radio["power_dbm"] is None
        radios.append(radio)
    return {"rf_profile_id": str(body.get("rfProfileId") or ""), "radios": _sorted_radios(radios)}


def parse_rf_profile_assignments(pages: Any) -> dict[str, str]:
    """``{serial: profile name (or id)}`` from the RF profile assignments by
    device (a list of pages with ``items``, or the rows)."""
    out: dict[str, str] = {}
    for row in _rows(pages):
        serial = _serial(row.get("serial"))
        profile = _obj(row.get("rfProfile"))
        label = str(profile.get("name") or profile.get("id") or "")
        if serial and label:
            out[serial] = label
    return out


def _rows(value: Any) -> list[dict]:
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


def _obj(value: Any) -> dict[str, Any]:
    """``value`` when it is an object, else an empty one."""
    return value if isinstance(value, dict) else {}


def _serial(value: Any) -> str:
    return str(value or "").strip().upper()


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_floor_plan(raw: Any) -> dict[str, Any] | None:
    """A floor plan as the import uses it: ``id``, ``name``,
    ``floor_number``, ``width_m``, ``height_m``, ``image_url``,
    ``image_extension``, ``corners`` (or None) and ``device_serials``
    with their floor plan positions. None without a ``floorPlanId``."""
    if not isinstance(raw, dict) or not raw.get("floorPlanId"):
        return None
    corners = parse_corners(
        {
            "top_left": raw.get("topLeftCorner"),
            "top_right": raw.get("topRightCorner"),
            "bottom_left": raw.get("bottomLeftCorner"),
            "bottom_right": raw.get("bottomRightCorner"),
        }
    )
    width, height = number(raw.get("width")), number(raw.get("height"))
    devices: dict[str, dict] = {}
    for device in raw.get("devices") or []:
        if not isinstance(device, dict) or not _serial(device.get("serial")):
            continue
        devices[_serial(device.get("serial"))] = _device(device)
    plan_id = _text(raw.get("floorPlanId"))
    return {
        "id": plan_id,
        "name": (_text(raw.get("name")) or plan_id)[:200],
        "floor_number": _int(raw.get("floorNumber")) or 0,
        "width_m": width if width and width > 0 else None,
        "height_m": height if height and height > 0 else None,
        "image_url": _text(raw.get("imageUrl")),
        "image_extension": _text(raw.get("imageExtension")).lower().lstrip("."),
        "corners": corners,
        "devices": devices,
    }


def _device(raw: dict) -> dict[str, Any]:
    position = valid_latlng(raw.get("lat"), raw.get("lng"))
    serial = _serial(raw.get("serial"))
    return {
        "serial": serial,
        "name": (_text(raw.get("name")) or _text(raw.get("mac")) or serial)[:200],
        "mac": _text(raw.get("mac")).lower(),
        "model": _text(raw.get("model")),
        "network_id": _text(raw.get("networkId")),
        "lat": position[0] if position else None,
        "lng": position[1] if position else None,
        "wireless": _is_wireless(raw),
    }


def network_data(raw: dict[str, Any], network_id: str) -> dict[str, Any]:
    """The import's view of one network from its raw reads (``network``,
    ``floor_plans``, ``devices``, and with radios ``radio_statuses`` /
    ``rf_profile_assignments``): ``name``, ``floor_plans`` (normalized, by
    floor number then name), ``aps`` (the network's access points by
    name, with the map position of the organization device list, else of
    the floor plan), ``floor_of`` (serial -> floor plan id), ``radios``
    (serial -> radios) and ``rf_profiles`` (serial -> profile)."""
    network = _obj(raw.get("network"))
    plans = [p for p in (normalize_floor_plan(r) for r in raw.get("floor_plans") or []) if p]
    plans.sort(key=lambda p: (p["floor_number"], p["name"].lower()))
    aps: dict[str, dict] = {}
    for device in raw.get("devices") or []:
        if not isinstance(device, dict):
            continue
        ap = _device(device)
        if not ap["serial"] or not ap["wireless"]:
            continue
        if ap["network_id"] and ap["network_id"] != network_id:
            continue
        aps[ap["serial"]] = ap
    floor_of: dict[str, str] = {}
    for plan in plans:
        for serial, placed in plan["devices"].items():
            if serial in floor_of:
                continue
            known = aps.get(serial)
            if known is None:
                # On the floor plan but not in the device list (its
                # product type unknown there): an AP by model only.
                if not placed["wireless"]:
                    continue
                known = aps[serial] = dict(placed)
            if known["lat"] is None and placed["lat"] is not None:
                known["lat"], known["lng"] = placed["lat"], placed["lng"]
            floor_of[serial] = plan["id"]
    return {
        "name": _text(network.get("name")) or network_id,
        "floor_plans": plans,
        "aps": sorted(aps.values(), key=lambda a: (a["name"].lower(), a["serial"])),
        "floor_of": floor_of,
        "radios": parse_radio_statuses(raw.get("radio_statuses")) if raw.get("radio_statuses") is not None else {},
        "rf_profiles": parse_rf_profile_assignments(raw.get("rf_profile_assignments")),
    }


# ── Live reads ────────────────────────────────────────────────────────────────


def _http_reason(exc: Exception) -> str:
    if isinstance(exc, MerakiApiError) and exc.status_code:
        return f"HTTP {exc.status_code}"
    return "no answer" if isinstance(exc, MerakiApiError) else type(exc).__name__


def grouped_warnings(what: str, failures: list[tuple[str, str]]) -> list[str]:
    """One warning per failure reason: ``"<what> not read for 3 APs (HTTP 403): AP-1, AP-2, AP-3"``."""
    by_reason: dict[str, list[str]] = {}
    for name, reason in failures:
        by_reason.setdefault(reason, []).append(name)
    out = []
    for reason, names in sorted(by_reason.items()):
        listed = ", ".join(names[:_NAMES_LISTED])
        if len(names) > _NAMES_LISTED:
            listed += f" and {len(names) - _NAMES_LISTED} more"
        count = f"{len(names)} AP" + ("s" if len(names) != 1 else "")
        out.append(f"{what} not read for {count} ({reason}): {listed}")
    return out


async def read_network(
    client: MerakiClient,
    org_id: str,
    network_id: str,
    *,
    read_radios: bool = True,
    per_ap_fallback: bool = True,
    progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """Read one network for the import (``network_data`` plus ``warnings``
    and ``radios_read``). The network, its floor plans and its devices are
    required (``MerakiApiError`` when refused); radio reads add warnings.
    ``per_ap_fallback`` False: no per-AP call (see the module docstring)."""

    def report(phase: str, done: int, total: int) -> None:
        if progress is not None:
            progress({"phase": phase, "done": done, "total": total})

    report("reading floor plans", 0, 3)
    raw: dict[str, Any] = {"network": await client.get(f"networks/{network_id}")}
    report("reading floor plans", 1, 3)
    raw["floor_plans"] = await client.get_all(FLOOR_PLANS_PATH.format(network_id=network_id))
    report("reading floor plans", 2, 3)
    raw["devices"] = await client.get_all(
        DEVICES_PATH.format(org_id=org_id),
        params={"networkIds[]": [network_id], "productTypes[]": ["wireless"]},
        per_page=PER_PAGE,
    )
    report("reading floor plans", 3, 3)
    data = network_data(raw, network_id)
    data["warnings"] = []
    data["radios_read"] = 0
    if read_radios and data["aps"]:
        await _read_radios(client, org_id, network_id, data, report, per_ap_fallback=per_ap_fallback)
    return data


async def _read_radios(
    client: MerakiClient,
    org_id: str,
    network_id: str,
    data: dict[str, Any],
    report: Callable[[str, int, int], None],
    *,
    per_ap_fallback: bool = True,
) -> None:
    aps = data["aps"]
    scope = {"networkIds[]": [network_id]}
    radios: dict[str, list[dict]] | None
    try:
        radios = parse_radio_statuses(
            await client.get_all(RADIO_STATUSES_PATH.format(org_id=org_id), params=scope, per_page=PER_PAGE)
        )
    except MerakiApiError:
        radios = None  # the beta endpoint is not open to this organization: read per AP
    try:
        profiles: dict[str, str] | None = parse_rf_profile_assignments(
            await client.get_all(RF_ASSIGNMENTS_PATH.format(org_id=org_id), params=scope, per_page=PER_PAGE)
        )
    except MerakiApiError:
        profiles = None
    if not per_ap_fallback:
        data["radios"] = radios or {}
        data["rf_profiles"] = profiles or {}
        data["radios_read"] = sum(1 for ap in aps if ap["serial"] in data["radios"])
        refused = [what for what, got in (("radio status", radios), ("RF profile", profiles)) if got is None]
        if refused:
            data["warnings"].append(
                f"The organization {' and '.join(refused)} read was refused; per-AP reads are left to a manual Sync"
            )
        return
    status_failures: list[tuple[str, str]] = []
    settings_failures: list[tuple[str, str]] = []
    per_ap = [ap for ap in aps if radios is None or ap["serial"] not in radios or profiles is None]
    done = 0
    report("reading radios", done, len(per_ap))
    found_radios: dict[str, list[dict]] = dict(radios or {})
    found_profiles: dict[str, str] = dict(profiles or {})

    async def one(ap: dict) -> None:
        nonlocal done
        serial = ap["serial"]
        if serial not in found_radios:
            try:
                found_radios[serial] = parse_wireless_status(await client.get(AP_STATUS_PATH.format(serial=serial)))
            except MerakiApiError as exc:
                status_failures.append((ap["name"], _http_reason(exc)))
        if profiles is None:
            try:
                settings = parse_radio_settings(await client.get(AP_RADIO_SETTINGS_PATH.format(serial=serial)))
                if settings["rf_profile_id"]:
                    found_profiles[serial] = settings["rf_profile_id"]
            except MerakiApiError as exc:
                settings_failures.append((ap["name"], _http_reason(exc)))
        done += 1
        report("reading radios", done, len(per_ap))

    # The client paces and caps the calls; every AP is one task.
    await asyncio.gather(*(one(ap) for ap in per_ap))
    data["radios"] = found_radios
    data["rf_profiles"] = found_profiles
    data["radios_read"] = sum(1 for ap in aps if ap["serial"] in found_radios)
    data["warnings"].extend(grouped_warnings("Radio status", status_failures))
    data["warnings"].extend(grouped_warnings("RF profile", settings_failures))


# ── Floor plan image ──────────────────────────────────────────────────────────


async def fetch_floor_image(
    url: str, *, transport: httpx.AsyncBaseTransport | None = None, max_bytes: int = MAX_IMAGE_BYTES
) -> tuple[bytes, str]:
    """Download a floor plan image from its pre-signed link: https only,
    no credentials (the link carries its own signature; the Dashboard API
    key never goes to a storage host), through the outbound address guard,
    no redirects, at most ``max_bytes`` read in chunks. Returns the bytes
    and the image content type (the server's, or sniffed when it names a
    generic type). ``FloorImageFetchError`` for anything else."""
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname:
        raise FloorImageFetchError("the floor plan image link is not an https URL")
    try:
        response = await send_request(
            "GET",
            url,
            headers={"Accept": "image/*", "User-Agent": "Plexus-FloorPlans/1.0"},
            timeout_s=IMAGE_TIMEOUT_SECONDS,
            total_timeout_s=IMAGE_TOTAL_TIMEOUT_SECONDS,
            max_bytes=max_bytes,
            transport=transport,
        )
    except OutboundRequestError as exc:
        raise FloorImageFetchError("the outbound address guard refused the image host") from exc
    except ResponseTooLargeError as exc:
        raise FloorImageFetchError(f"the image is larger than {max_bytes // (1024 * 1024)} MB") from exc
    except httpx.TimeoutException as exc:
        raise FloorImageFetchError("the image host did not answer in time") from exc
    except httpx.HTTPError as exc:
        raise FloorImageFetchError(f"the download failed ({type(exc).__name__})") from exc
    if response.status_code != 200:
        raise FloorImageFetchError(f"the image host answered HTTP {response.status_code}")
    data = response.content
    declared = content_type_of(response.headers.get("content-type"))
    sniffed = sniff_image_type(data)
    if declared in ALLOWED_CONTENT_TYPES:
        content_type = declared
    elif declared in _GENERIC_TYPES and sniffed:
        content_type = sniffed
    else:
        raise FloorImageFetchError("the download is not a JPEG, PNG, GIF, WebP or SVG image")
    if not data:
        raise FloorImageFetchError("the image is empty")
    return data, content_type
