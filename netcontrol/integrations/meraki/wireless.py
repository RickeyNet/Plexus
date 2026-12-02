"""Meraki MR access points: the organization-wide wireless reads of a
collection and the snapshot's ``wireless`` section built from them.

Two organization calls per collection, made only when the organization has
wireless devices and the source's ``include_wireless`` option is on (no
per-AP call):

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

Both need the OAuth scope ``wireless:telemetry:read`` (any API key with
read access to the organization). The state of each AP comes from the
organization device statuses the collection reads already.
"""

from __future__ import annotations

from typing import Any

CLIENTS_PATH = "wireless/clients/overview/byDevice"
UTILIZATION_PATH = "wireless/devices/channelUtilization/byDevice"
UTILIZATION_PARAMS: dict[str, Any] = {"timespan": 3600, "interval": 3600}
PER_PAGE = 1000
# Raw keys of the organization data (``raw["org"]``).
CLIENTS_KEY = "wireless_clients_by_device"
UTILIZATION_KEY = "wireless_channel_utilization"

_BAND_LABELS = {"2.4": "2.4 GHz", "5": "5 GHz", "6": "6 GHz"}


def _is_wireless(device: dict) -> bool:
    from netcontrol.integrations.meraki.normalize import _device_kind

    return _device_kind(device) == "wireless"


def has_wireless(devices: list[dict]) -> bool:
    return any(isinstance(d, dict) and _is_wireless(d) for d in devices)


def _percent(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(float(value), 1) if 0 <= value <= 100 else None


def _bands(row: dict) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for band in row.get("byBand") or []:
        if not isinstance(band, dict):
            continue
        key = str(band.get("band") or "")
        out.append(
            {
                "band": key,
                "label": _BAND_LABELS.get(key, f"{key} GHz" if key else ""),
                "utilization": _percent((band.get("total") or {}).get("percentage")),
                "wifi": _percent((band.get("wifi") or {}).get("percentage")),
                "non_wifi": _percent((band.get("nonWifi") or {}).get("percentage")),
            }
        )
    return out


def access_points(raw: dict) -> list[dict[str, Any]] | None:
    """The snapshot's ``wireless`` section: one item per MR access point
    (``serial``, ``name``, ``mac``, ``model``, ``network``, ``status`` from
    the device statuses, ``clients`` online now or None when not read,
    ``bands`` with their utilization, ``utilization_read``). None when the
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
    bands = {str(r.get("serial")): _bands(r) for r in util_rows or [] if isinstance(r, dict) and r.get("serial")}
    items: list[dict[str, Any]] = []
    for device in sorted(devices, key=lambda d: str(d.get("name") or d.get("serial") or "")):
        serial = str(device.get("serial") or "")
        if not serial:
            continue
        items.append(
            {
                "serial": serial,
                "name": str(device.get("name") or device.get("mac") or serial),
                "mac": str(device.get("mac") or ""),
                "model": str(device.get("model") or ""),
                "network": networks.get(str(device.get("networkId") or ""), ""),
                "status": statuses.get(serial, ""),
                "clients": clients.get(serial, 0 if clients_rows is not None else None),
                "bands": bands.get(serial, []),
                "utilization_read": util_rows is not None,
            }
        )
    return items
