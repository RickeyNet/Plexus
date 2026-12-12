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
  per band. Its rows are the SSIDs of the AP, not its radios: they list a
  band whose radio is turned off like any other.
* ``GET /organizations/{organizationId}/wireless/radio/overrides/byDevice``
  (``getOrganizationWirelessRadioOverridesByDevice``; ``networkIds[]``,
  ``perPage`` 100, rows in ``items``): per AP ``serial`` and ``radios[]``
  (``band``, ``enabled``). The radio a person set to **Off** on the
  dashboard's Radio settings page (an override of the AP, over its RF
  profile) has ``enabled`` false here; neither status read is trusted to
  say so. A band with every override radio off is off in the reading
  (``apply_radio_overrides``). One call for the network. When refused,
  one call per AP that has a reading:
* ``GET /devices/{serial}/wireless/radio/overrides``
  (``getDeviceWirelessRadioOverrides``): the same fields for one AP.
* ``GET /organizations/{organizationId}/wireless/rfProfiles/assignments/byDevice``
  (``getOrganizationWirelessRfProfilesAssignmentsByDevice``;
  ``wireless:config:read``; ``networkIds[]``, ``perPage`` 1000; rows in
  ``items``, the pages themselves in a list): per AP ``serial`` and
  ``rfProfile`` (``id``, ``name``). When refused, one call per AP:
* ``GET /devices/{serial}/wireless/radio/settings``
  (``getDeviceWirelessRadioSettings``; ``wireless:config:read``):
  ``rfProfileId``, and ``twoFourGhzSettings`` / ``fiveGhzSettings``
  ``channel``, ``channelWidth`` and ``targetPower`` (null: automatic).
* ``GET /networks/{networkId}/wireless/rfProfiles``
  (``getNetworkWirelessRfProfiles``; ``wireless:config:read``;
  ``includeTemplateProfiles`` true), when an AP with a reading is on a
  profile: the bands each profile turns off (``radios.rf_profile_bands_off``),
  which neither status read is trusted to say. A band the reading has is
  off in it; one it lacks is not added (a profile leaves out the bands the
  AP has no radio for too). With a profile that picks the bands per SSID:
* ``GET /networks/{networkId}/wireless/ssids`` (``getNetworkWirelessSsids``;
  ``wireless:config:read``): which SSIDs are ``enabled``.

A failed per-AP read is a warning, never a failed import. Without
``per_ap_fallback`` (the auto-sync after a collection) no per-AP call is
made: a refused organization read is one warning and leaves those values
unread. An AP whose overrides no read answered is in the result's
``overrides_unread``, one whose RF profile none did in ``profiles_unread``:
the import keeps the radios it last read as turned off there
(``keep_set_off``), so an auto-sync does not turn on again what a
manual Sync read as off. The floor plan image is not on a Dashboard API host: ``fetch_floor_image`` downloads it
without the API key through the outbound address guard
(``outbound_http.send_request``).

Every value is parsed defensively: missing keys, numbers given as strings
with units (``"18 dBm"``, ``"80 MHz"``), bands as ``"5 GHz"`` or ``5``.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.floor_geometry import parse_corners, valid_latlng
from netcontrol.floor_images import ALLOWED_CONTENT_TYPES, MAX_IMAGE_BYTES, content_type_of, sniff_image_type
from netcontrol.integrations.meraki.client import MerakiApiError, MerakiClient
from netcontrol.integrations.meraki.radios import (
    BANDS,
    OVERRIDES_PATH,
    OVERRIDES_PER_PAGE,
    RF_ASSIGNMENTS_PATH as _RF_ASSIGNMENTS_PATH,
    STATUSES_PATH,
    band_key,
    chooses_bands_per_ssid,
    list_rows as _rows,
    number,
    parse_radio_overrides,
    parse_rf_profile_ids,
    profiles_bands_off,
    serial_key as _serial,
)
from netcontrol.integrations.meraki.wireless import RF_PROFILES_PARAMS, RF_PROFILES_PATH, _is_wireless
from netcontrol.routes.outbound_http import (
    OutboundRequestError,
    ResponseTooLargeError,
    inspection_remedy,
    send_request,
)

FLOOR_PLANS_PATH = "networks/{network_id}/floorPlans"
DEVICES_PATH = "organizations/{org_id}/devices"
RADIO_STATUSES_PATH = "organizations/{org_id}/" + STATUSES_PATH
RADIO_OVERRIDES_PATH = "organizations/{org_id}/" + OVERRIDES_PATH
RF_ASSIGNMENTS_PATH = "organizations/{org_id}/" + _RF_ASSIGNMENTS_PATH
NETWORK_RF_PROFILES_PATH = "networks/{network_id}/" + RF_PROFILES_PATH
SSIDS_PATH = "networks/{network_id}/wireless/ssids"
AP_STATUS_PATH = "devices/{serial}/wireless/status"
AP_RADIO_SETTINGS_PATH = "devices/{serial}/wireless/radio/settings"
AP_RADIO_OVERRIDES_PATH = "devices/{serial}/wireless/radio/overrides"
PER_PAGE = 1000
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


def _certificate_refusal(exc: BaseException) -> ssl.SSLCertVerificationError | None:
    """The failed TLS certificate check behind a failed connect, if that is
    what it was: the error ``httpx`` raises wraps the ``ssl`` one."""
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return cause
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return None


def _connect_failure(exc: httpx.ConnectError, host: str, port: int) -> str:
    """Why the image host was not reached, naming the host: the Dashboard
    API answering proves nothing about it, and an administrator needs the
    name to allow it. The exception's own text is not shown, but for a
    refused certificate the reason of the check is (OpenSSL's fixed words,
    such as "unable to get local issuer certificate"): it tells a CA this
    server does not know from a certificate no added CA will make it
    accept."""
    refusal = _certificate_refusal(exc)
    if refusal is not None:
        reason = str(getattr(refusal, "verify_message", "") or "")
        return (
            f"this server does not trust the certificate of the image host {host}"
            + (f" ({reason})" if reason else "")
            + f": a firewall or proxy that inspects HTTPS re-signs it; {inspection_remedy(host)}"
        )
    return (
        f"this server could not connect to the image host {host} on port {port} "
        f"({type(exc).__name__}): allow outbound HTTPS to it"
    )


# ── Parsing ───────────────────────────────────────────────────────────────────


def _int(value: Any) -> int | None:
    result = number(value)
    return int(result) if result is not None and result == int(result) else None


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


def apply_radio_overrides(
    radios: dict[str, list[dict[str, Any]]],
    off: dict[str, frozenset[str]],
    profile_off: dict[str, frozenset[str]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """The radio readings with the bands turned off on an AP
    (``parse_radio_overrides``) or by its RF profile (``profile_off``,
    ``profiles_bands_off``) as off: a read radio of such a band keeps its
    channel, width and power and is not enabled. It is marked ``set_off``
    and ``profile_off`` after what turned it off. A band turned off on the
    AP that the reading lacks is added, off; one the profile turns off is
    not (the AP may have no radio for it). Only APs with a reading are
    returned."""
    out: dict[str, list[dict[str, Any]]] = {}
    for serial, found in radios.items():
        by_mark = {"set_off": off.get(serial, frozenset()), "profile_off": (profile_off or {}).get(serial, frozenset())}
        read = {r.get("band") for r in found}
        rows = [*found, *(_radio(band, False, None, None, None) for band in by_mark["set_off"] - read)]
        marked = [(r, {mark: True for mark, bands in by_mark.items() if r.get("band") in bands}) for r in rows]
        out[serial] = _sorted_radios({**r, "enabled": False, **marks} if marks else r for r, marks in marked)
    return out


# The mark of a radio that was turned off -> the key of ``read_network``'s
# result with the APs no read could say it of.
UNREAD_KEYS = {"set_off": "overrides_unread", "profile_off": "profiles_unread"}


def keep_set_off(
    observed: list[dict[str, Any]],
    previous: Iterable[dict[str, Any]] | None,
    marks: Iterable[str] = ("set_off",),
) -> list[dict[str, Any]]:
    """A reading of an AP whose overrides (``set_off`` in ``marks``) or RF
    profile (``profile_off``) were not read, with the bands the reading
    before it (``previous``) knew to be turned off there still off."""
    before = list(previous or [])
    off = {mark: frozenset(str(r.get("band")) for r in before if r.get(mark)) for mark in marks}
    return apply_radio_overrides(
        {"": observed}, {"": off.get("set_off", frozenset())}, {"": off.get("profile_off", frozenset())}
    )[""]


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


def _obj(value: Any) -> dict[str, Any]:
    """``value`` when it is an object, else an empty one."""
    return value if isinstance(value, dict) else {}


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
    ``floor_plans``, ``devices``, and with radios ``radio_statuses``,
    ``radio_overrides``, ``rf_profile_assignments``, ``rf_profiles`` and
    ``ssids``): ``name``,
    ``floor_plans`` (normalized, by floor number then name), ``aps`` (the
    network's access points by
    name, with the map position of the organization device list, else of
    the floor plan), ``floor_of`` (serial -> floor plan id), ``radios``
    (serial -> radios, a band turned off on the AP or by its RF profile
    off) and ``rf_profiles`` (serial -> profile)."""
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
        "radios": apply_radio_overrides(
            parse_radio_statuses(raw.get("radio_statuses")) if raw.get("radio_statuses") is not None else {},
            parse_radio_overrides(raw.get("radio_overrides")),
            profiles_bands_off(
                parse_rf_profile_ids(raw.get("rf_profile_assignments")), raw.get("rf_profiles"), raw.get("ssids")
            ),
        ),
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
    """Read one network for the import (``network_data`` plus ``warnings``,
    ``radios_read``, ``overrides_unread`` and ``profiles_unread``). The network, its floor plans and its devices are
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
    data["overrides_unread"] = set()
    data["profiles_unread"] = set()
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
    profiles: dict[str, str] | None
    profile_ids: dict[str, str] = {}
    try:
        assignments = await client.get_all(RF_ASSIGNMENTS_PATH.format(org_id=org_id), params=scope, per_page=PER_PAGE)
        profiles, profile_ids = parse_rf_profile_assignments(assignments), parse_rf_profile_ids(assignments)
    except MerakiApiError:
        profiles = None
    off: dict[str, frozenset[str]] = {}
    overrides_refused: MerakiApiError | None = None
    try:
        off = parse_radio_overrides(
            await client.get_all(RADIO_OVERRIDES_PATH.format(org_id=org_id), params=scope, per_page=OVERRIDES_PER_PAGE)
        )
    except MerakiApiError as exc:
        overrides_refused = exc
    if not per_ap_fallback:
        if overrides_refused is not None:
            data["overrides_unread"] = {ap["serial"] for ap in aps}
            data["warnings"].append(
                f"The radios set to Off in Meraki were not read ({_http_reason(overrides_refused)}): one last read as "
                "off stays off, another may show as on; a manual Sync reads each access point"
            )
        if profiles is None:
            data["profiles_unread"] = {ap["serial"] for ap in aps}
        profile_off = await _read_profiles_off(client, network_id, profile_ids, radios or {}, data)
        data["radios"] = apply_radio_overrides(radios or {}, off, profile_off)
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
    override_failures: list[tuple[str, str]] = []
    per_ap = [
        ap
        for ap in aps
        if radios is None or ap["serial"] not in radios or profiles is None or overrides_refused is not None
    ]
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
        # Without a reading there is no radio to turn off.
        if overrides_refused is not None and serial in found_radios:
            try:
                body = await client.get(AP_RADIO_OVERRIDES_PATH.format(serial=serial))
                off.update(parse_radio_overrides([{**_obj(body), "serial": serial}]))
            except MerakiApiError as exc:
                data["overrides_unread"].add(serial)
                override_failures.append((ap["name"], _http_reason(exc)))
        if profiles is None:
            try:
                settings = parse_radio_settings(await client.get(AP_RADIO_SETTINGS_PATH.format(serial=serial)))
                if settings["rf_profile_id"]:
                    found_profiles[serial] = profile_ids[serial] = settings["rf_profile_id"]
            except MerakiApiError as exc:
                data["profiles_unread"].add(serial)
                settings_failures.append((ap["name"], _http_reason(exc)))
        done += 1
        report("reading radios", done, len(per_ap))

    # The client paces and caps the calls; every AP is one task.
    await asyncio.gather(*(one(ap) for ap in per_ap))
    profile_off = await _read_profiles_off(client, network_id, profile_ids, found_radios, data)
    data["radios"] = apply_radio_overrides(found_radios, off, profile_off)
    data["rf_profiles"] = found_profiles
    data["radios_read"] = sum(1 for ap in aps if ap["serial"] in found_radios)
    data["warnings"].extend(grouped_warnings("Radio status", status_failures))
    data["warnings"].extend(grouped_warnings("RF profile", settings_failures))
    data["warnings"].extend(
        f"{warning}; a radio set to Off in Meraki may show as on there"
        for warning in grouped_warnings("Radios set to Off", override_failures)
    )


async def _read_profiles_off(
    client: MerakiClient,
    network_id: str,
    profile_ids: dict[str, str],
    radios: dict[str, list[dict]],
    data: dict[str, Any],
) -> dict[str, frozenset[str]]:
    """``{serial: bands its RF profile turns off}`` of the network's APs
    that have a reading (``radios``) and an RF profile (``profile_ids``):
    one call for the profiles, one more for the SSIDs when a profile in use
    picks the bands per SSID. Refused: a warning, and the APs go to
    ``data["profiles_unread"]``."""
    on_profile = {serial: ident for serial, ident in profile_ids.items() if serial in radios}
    if not on_profile:
        return {}
    ssids: Any = None
    try:
        listed = await client.get(NETWORK_RF_PROFILES_PATH.format(network_id=network_id), params=RF_PROFILES_PARAMS)
        used = set(on_profile.values())
        profiles = [p for p in _rows(listed) if str(p.get("id") or "") in used]
        if any(chooses_bands_per_ssid(p) for p in profiles):
            ssids = await client.get(SSIDS_PATH.format(network_id=network_id))
    except MerakiApiError as exc:
        data["profiles_unread"].update(on_profile)
        data["warnings"].append(
            f"The bands the RF profiles turn off were not read ({_http_reason(exc)}): one last read as off stays off, "
            "another may show as on"
        )
        return {}
    return profiles_bands_off(on_profile, profiles, ssids)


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
    host = parts.hostname
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise FloorImageFetchError("the floor plan image link has no usable port") from exc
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
        raise FloorImageFetchError(f"the image host {host} did not answer in time") from exc
    except httpx.ConnectError as exc:
        raise FloorImageFetchError(_connect_failure(exc, host, port)) from exc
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
