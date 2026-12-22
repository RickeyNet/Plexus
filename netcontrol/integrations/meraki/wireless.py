"""Meraki MR access points: the organization-wide wireless reads of a
collection and the snapshot's ``wireless`` section built from them.

Six organization calls per collection and one per network with an RF
profile in use, made only when the organization has wireless devices and the
source's ``include_wireless`` option is on (no per-AP call):

* ``GET /organizations/{organizationId}/wireless/clients/overview/byDevice``
  (Dashboard API v1, ``getOrganizationWirelessClientsOverviewByDevice``;
  ``perPage`` 3..1000, paginated, rows wrapped in ``{"items": [...],
  "meta": ...}``): per AP ``serial``, ``network.id`` and
  ``counts.byStatus.online``, the clients connected now.
* ``GET /organizations/{organizationId}/wireless/devices/channelUtilization/byDevice``
  (``getOrganizationWirelessDevicesChannelUtilizationByDevice``; ``perPage``
  3..1000; ``timespan`` up to 90 days, ``interval`` 300, 600, 3600, 7200,
  14400 or 21600 seconds): per AP ``serial``, ``mac``, ``network.id`` and
  ``byBand`` (``band``, ``wifi.percentage``, ``nonWifi.percentage``,
  ``total.percentage``). Read over the last hour in one interval, so each
  band is the hour's average total utilization.
* ``GET /organizations/{organizationId}/wireless/radio/overrides/byDevice``
  (``getOrganizationWirelessRadioOverridesByDevice``; ``perPage`` 100, so a
  call per 100 APs): the bands a person turned off on an AP
  (``radios.parse_radio_overrides``). The utilization read says nothing of
  whether a radio is on, so without it a radio set to **Off** lists like
  any other. Such a band has ``enabled`` False and no utilization; every
  other band ``enabled`` None (not known to be off).
* ``GET /organizations/{organizationId}/wireless/radio/statuses/byDevice``
  (``getOrganizationWirelessRadioStatusesByDevice``, **beta**; ``perPage``
  3..1000): the bands whose radio is down (``radios.parse_radios_down``),
  like a radio set to **Off**; the AP planner import reads it too. An
  organization without early API access refuses it: then no radio is
  known to be down, and the refusal is no collection warning.
* ``GET /organizations/{organizationId}/wireless/rfProfiles/assignments/byDevice``
  (``getOrganizationWirelessRfProfilesAssignmentsByDevice``; ``perPage``
  3..1000): the RF profile of each AP. Then, in each network where an AP is
  on one, ``GET /networks/{networkId}/wireless/rfProfiles``
  (``getNetworkWirelessRfProfiles``, with the profiles of its template):
  the bands each profile turns off (``radios.rf_profile_bands_off``, with
  the SSIDs the collection reads already), like a radio set to **Off**. A
  built-in (basic) profile is not listed and turns none off.

* ``GET /organizations/{organizationId}/wireless/devices/signalQuality/byClient``
  (``getOrganizationWirelessDevicesSignalQualityByClient``, **beta**;
  ``perPage`` 3..1000; ``timespan`` in seconds): per wireless client
  ``client.mac``, ``network.id`` and ``rssi`` / ``snr``, the average over
  the last hour (``timespan`` 3600). The client list carries no signal, so
  this is the only source of it: a client missing from it (not on air that
  hour, or an organization without early API access, which refuses it with
  no collection warning) has no known signal.

Also one call per wireless network, when both the source's
``include_wireless`` and ``include_clients`` options are on:
``GET /networks/{networkId}/wireless/failedConnections``
(``getNetworkWirelessFailedConnections``; ``timespan`` up to 7 days, read
over the last day): one row per failed connection, ``clientMac``,
``failureStep`` (``assoc``, ``auth``, ``dhcp``, ``dns``), ``type`` and
``ts``; ``clients.failures_by_client``.

The clients, the failed connections, the utilization and the radio statuses need the OAuth scope
``wireless:telemetry:read``, the RF profiles ``wireless:config:read`` (any
API key with read access to the organization). The state of each AP comes from the organization device
statuses the collection reads already.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.meraki.radios import (
    BANDS,
    OVERRIDES_PATH as OVERRIDES_PATH,
    OVERRIDES_PER_PAGE as OVERRIDES_PER_PAGE,
    RF_ASSIGNMENTS_PATH as RF_ASSIGNMENTS_PATH,
    STATUSES_PATH as RADIO_STATUSES_PATH,
    parse_radio_overrides,
    parse_radios_down,
    parse_rf_profile_ids,
    rf_profile_bands_off,
    serial_key,
)

CLIENTS_PATH = "wireless/clients/overview/byDevice"
UTILIZATION_PATH = "wireless/devices/channelUtilization/byDevice"
UTILIZATION_PARAMS: dict[str, Any] = {"timespan": 3600, "interval": 3600}
PER_PAGE = 1000
SIGNAL_PATH = "wireless/devices/signalQuality/byClient"
SIGNAL_PARAMS: dict[str, Any] = {"timespan": 3600}
# Raw keys of the organization data (``raw["org"]``).
CLIENTS_KEY = "wireless_clients_by_device"
UTILIZATION_KEY = "wireless_channel_utilization"
OVERRIDES_KEY = "wireless_radio_overrides"
RADIO_STATUSES_KEY = "wireless_radio_statuses"
RF_ASSIGNMENTS_KEY = "wireless_rf_profile_assignments"
SIGNAL_KEY = "wireless_signal_by_client"
# The failed client connections of a network: raw key of
# ``raw["networks_detail"][id]``, path under the network, the hours read.
FAILURES_KEY = "wireless_failed_connections"
FAILURES_PATH = "wireless/failedConnections"
FAILURES_HOURS = 24
FAILURES_PARAMS: dict[str, Any] = {"timespan": FAILURES_HOURS * 3600}
# The RF profiles of a network: raw key of ``raw["networks_detail"][id]``,
# path under the network.
RF_PROFILES_KEY = "rf_profiles"
RF_PROFILES_PATH = "wireless/rfProfiles"
RF_PROFILES_PARAMS = {"includeTemplateProfiles": "true"}

_BAND_LABELS = {"2.4": "2.4 GHz", "5": "5 GHz", "6": "6 GHz"}


def _is_wireless(device: dict) -> bool:
    from netcontrol.integrations.meraki.normalize import _device_kind

    return _device_kind(device) == "wireless"


def has_wireless(devices: list[dict]) -> bool:
    return any(isinstance(d, dict) and _is_wireless(d) for d in devices)


def rf_profile_networks(raw: dict) -> set[str]:
    """The ids of the networks with an AP on an RF profile."""
    assigned = parse_rf_profile_ids((raw.get("org") or {}).get(RF_ASSIGNMENTS_KEY))
    return {
        str(d.get("networkId"))
        for d in raw.get("devices") or []
        if isinstance(d, dict) and d.get("networkId") and serial_key(d.get("serial")) in assigned
    }


def _rf_profiles_off(raw: dict) -> dict[tuple[str, str], frozenset[str]]:
    """``{(network id, RF profile id): bands it turns off}``."""
    out: dict[tuple[str, str], frozenset[str]] = {}
    for net_id, detail in (raw.get("networks_detail") or {}).items():
        profiles = detail.get(RF_PROFILES_KEY) if isinstance(detail, dict) else None
        for profile in profiles if isinstance(profiles, list) else []:
            if isinstance(profile, dict) and profile.get("id"):
                out[str(net_id), str(profile["id"])] = rf_profile_bands_off(profile, detail.get("ssids"))
    return out


def _percent(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(float(value), 1) if 0 <= value <= 100 else None


def _bands(row: dict, radio_off: frozenset[str], profile_off: frozenset[str]) -> list[dict[str, Any]]:
    """The bands of an AP's utilization row. One whose radio is off
    (``radio_off``: turned off on the AP, or down by its status) is off,
    and is added when the row lacks it. One its RF
    profile turns off (``profile_off``) is off when the row has it: the
    profile also leaves out a band the AP has no radio for."""
    rows = [b for b in row.get("byBand") or [] if isinstance(b, dict)]
    listed = {str(b.get("band") or "") for b in rows}
    rows.extend({"band": key} for key in BANDS if key in radio_off and key not in listed)
    off = radio_off | profile_off
    out: list[dict[str, Any]] = []
    for band in rows:
        key = str(band.get("band") or "")
        share = {} if key in off else band
        out.append(
            {
                "band": key,
                "label": _BAND_LABELS.get(key, f"{key} GHz" if key else ""),
                "enabled": False if key in off else None,
                "utilization": _percent((share.get("total") or {}).get("percentage")),
                "wifi": _percent((share.get("wifi") or {}).get("percentage")),
                "non_wifi": _percent((share.get("nonWifi") or {}).get("percentage")),
            }
        )
    return sorted(out, key=lambda b: BANDS.index(b["band"]) if b["band"] in BANDS else len(BANDS))


def access_points(raw: dict) -> list[dict[str, Any]] | None:
    """The snapshot's ``wireless`` section: one item per MR access point
    (``serial``, ``name``, ``mac``, ``model``, ``network``, ``status`` from
    the device statuses, ``clients`` online now or None when not read,
    ``bands`` with their utilization and ``enabled`` (False: turned off on
    the AP or by its RF profile, or down), ``utilization_read``). None when the
    collection did not read the wireless data (the option off, no wireless
    device): the stored APs are left as they are."""
    org = raw.get("org") or {}
    clients_rows = org.get(CLIENTS_KEY)
    util_rows = org.get(UTILIZATION_KEY)
    devices = [d for d in raw.get("devices") or [] if isinstance(d, dict) and _is_wireless(d)]
    if not devices or (clients_rows is None and util_rows is None and not org.get("device_statuses")):
        return None
    networks = {str(n.get("id")): str(n.get("name") or "") for n in raw.get("networks") or [] if isinstance(n, dict)}
    statuses = {
        str(s.get("serial")): str(s.get("status") or "")
        for s in org.get("device_statuses") or []
        if isinstance(s, dict) and s.get("serial")
    }
    clients: dict[str, int] = {}
    for row in clients_rows or []:
        if not isinstance(row, dict):
            continue
        online = ((row.get("counts") or {}).get("byStatus") or {}).get("online")
        if row.get("serial") and isinstance(online, int) and not isinstance(online, bool):
            clients[str(row["serial"])] = online
    util = {str(r.get("serial")): r for r in util_rows or [] if isinstance(r, dict) and r.get("serial")}
    off = parse_radio_overrides(org.get(OVERRIDES_KEY))
    down = parse_radios_down(org.get(RADIO_STATUSES_KEY))
    rf_profiles = parse_rf_profile_ids(org.get(RF_ASSIGNMENTS_KEY))
    rf_off = _rf_profiles_off(raw)
    items: list[dict[str, Any]] = []
    for device in sorted(devices, key=lambda d: str(d.get("name") or d.get("serial") or "")):
        serial = str(device.get("serial") or "")
        if not serial:
            continue
        key = serial_key(serial)
        profile_off = rf_off.get((str(device.get("networkId") or ""), rf_profiles.get(key, "")), frozenset())
        items.append(
            {
                "serial": serial,
                "name": str(device.get("name") or device.get("mac") or serial),
                "mac": str(device.get("mac") or ""),
                "model": str(device.get("model") or ""),
                "network": networks.get(str(device.get("networkId") or ""), ""),
                "status": statuses.get(serial, ""),
                "clients": clients.get(serial, 0 if clients_rows is not None else None),
                "bands": _bands(
                    util.get(serial, {}), off.get(key, frozenset()) | down.get(key, frozenset()), profile_off
                ),
                "utilization_read": util_rows is not None,
            }
        )
    return items
