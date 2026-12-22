"""Client records of a Meraki collection, for MAC tracking.

A topology snapshot carries clients only as capped display tables. MAC
tracking wants every client, as rows it can upsert and search, so this reads
them straight from the raw collection (``networks_detail[...]["clients"]``).
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.meraki.wireless import FAILURES_HOURS, FAILURES_KEY, SIGNAL_KEY

_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def normalize_mac(raw: Any) -> str:
    """Canonical ``aa:bb:cc:dd:ee:ff``, or ``""`` when ``raw`` is not a MAC."""
    hex_only = "".join(c for c in str(raw or "").lower() if c in "0123456789abcdef")
    if len(hex_only) != 12:
        return ""
    return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))


def _stamp(raw: Any, fallback: str) -> str:
    """Meraki timestamp (ISO 8601 text or epoch seconds) as UTC text."""
    try:
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            moment = datetime.fromtimestamp(raw, UTC)
        else:
            moment = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
            moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    except ValueError, OverflowError, OSError:
        return fallback
    return moment.strftime(_STAMP_FORMAT)


def _vlan(raw: Any) -> int:
    try:
        vlan = int(str(raw).strip())
    except TypeError, ValueError:
        return 0
    return vlan if 1 <= vlan <= 4094 else 0


def _text(raw: Any, limit: int = 200) -> str:
    return str(raw if raw is not None else "").strip()[:limit]


def _global_ipv6(raw: Any) -> str:
    """The canonical text of a client's IPv6 address (Meraki's ``ip6``), or
    ``""`` when ``raw`` is none or one no subnet holds: link-local (Meraki's
    ``ip6Local`` is one), unspecified, or with a zone."""
    try:
        addr = ipaddress.IPv6Address(str(raw or "").strip())
    except ValueError:
        return ""
    if addr.is_link_local or addr.is_unspecified or addr.scope_id:
        return ""
    return str(addr)


# The client list (``networks/{id}/clients``) carries no signal. Meraki gives
# it in the beta organization read ``wireless/devices/signalQuality/byClient``
# (``wireless.SIGNAL_PATH``): rows of ``{"client": {"mac"}, "network": {"id"},
# "rssi", "snr"}``. A reading outside this range is not a signal strength.
_SIGNAL_RANGE = (-120, -1)


def signal_by_client(pages: Any) -> dict[tuple[str, str], int]:
    """``{(network id, MAC): rssi dBm}`` from the signal quality by client
    read (rows, or pages with ``items``). A row with no readable ``rssi``, or
    one outside -120..-1 dBm, is left out: its client's signal is unknown."""
    rows: list[Any] = []
    for page in pages if isinstance(pages, list) else [pages]:
        if isinstance(page, dict) and isinstance(page.get("items"), list):
            rows.extend(page["items"])
        else:
            rows.append(page)
    out: dict[tuple[str, str], int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        client: Any = row.get("client")
        network: Any = row.get("network")
        if not isinstance(client, dict) or not isinstance(network, dict):
            continue
        mac = normalize_mac(client.get("mac"))
        raw = row.get("rssi")
        if not mac or not network.get("id") or raw is None or isinstance(raw, bool):
            continue
        try:
            value = round(float(raw))
        except TypeError, ValueError, OverflowError:
            continue
        if _SIGNAL_RANGE[0] <= value <= _SIGNAL_RANGE[1]:
            out[(str(network["id"]), mac)] = value
    return out


# Meraki's ``failureStep`` of a failed connection to the count it goes in.
# ``auth`` is the authentication step (802.1X or a key; the row's ``type``
# says which). ``dns`` comes after onboarding and is not counted.
FAILURE_STEPS = {"assoc": "association", "auth": "authentication", "dhcp": "dhcp"}


def no_failures() -> dict[str, Any]:
    return {**dict.fromkeys(FAILURE_STEPS.values(), 0), "last": None}


def failures_by_client(rows: Any) -> dict[str, dict[str, Any]] | None:
    """``{MAC: counts and the latest failure}`` of a network's failed
    connections read (``wireless.FAILURES_PATH``). ``None`` when there is no
    read (``rows`` is not a list): failures are unknown. A client absent from
    a read that was made (``{}`` included) had none."""
    if not isinstance(rows, list):
        return None
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        mac = normalize_mac(row.get("clientMac"))
        step = FAILURE_STEPS.get(str(row.get("failureStep") or "").strip().lower())
        if not mac or not step:
            continue
        entry = out.setdefault(mac, no_failures())
        entry[step] += 1
        at = _stamp(row.get("ts"), "")
        if entry["last"] is None or at > entry["last"]["at"]:
            entry["last"] = {"step": step, "type": _text(row.get("type")), "at": at}
    return out


def search_entry(row: dict[str, Any]) -> dict[str, Any]:
    """A stored client in the shape of a MAC tracking search result.

    ``hostname`` is the Meraki device the client was last seen on, and
    ``(org_ref, node_id)`` is that device's node on the topology map.
    """
    serial = row.get("device_serial") or ""
    return {
        "id": row.get("id"),
        "source": "meraki",
        "host_id": None,
        "hostname": row.get("device_name") or serial,
        "host_ip": "",
        "mac_address": row.get("mac_address") or "",
        "ip_address": row.get("ip_address") or "",
        "ip6_address": row.get("ip6_address") or "",
        "vlan": row.get("vlan") or 0,
        "port_name": row.get("port_name") or "",
        "port_index": 0,
        "entry_type": "wireless" if row.get("ssid") else "wired",
        "first_seen": row.get("first_seen") or "",
        "last_seen": row.get("last_seen") or "",
        "org_ref": row.get("org_ref"),
        "org_name": row.get("org_name") or "",
        "node_id": f"d:{serial}" if serial else "",
        "network_name": row.get("network_name") or "",
        "description": row.get("description") or "",
        "manufacturer": row.get("manufacturer") or "",
        "ssid": row.get("ssid") or "",
        "status": row.get("status") or "",
    }


def client_records(raw: dict[str, Any], collected_at: datetime | None = None) -> list[dict[str, Any]]:
    """One record per (network, MAC) of a raw collection.

    ``last_seen`` / ``first_seen`` are Meraki's own times when it reports
    them, else the time of the collection. A MAC listed twice in one network
    keeps its most recent sighting. ``ip_address`` is Meraki's ``ip`` (IPv4)
    and ``ip6_address`` its ``ip6``, the global IPv6 address
    (``_global_ipv6``); the link-local ``ip6Local`` is not kept.
    ``signal_dbm`` is the client's rssi from the organization's signal
    quality read (``signal_by_client``), ``None`` when it has none.
    ``onboarding_failures`` is the client's counts from its network's failed
    connections read (``failures_by_client``) with the ``window_hours`` read
    and ``read_at``, ``None`` when that network's read was not made.
    """
    now = (collected_at or datetime.now(UTC)).astimezone(UTC).strftime(_STAMP_FORMAT)
    network_names = {n.get("id"): n.get("name") for n in raw.get("networks") or [] if isinstance(n, dict)}
    device_names = {d.get("serial"): d.get("name") for d in raw.get("devices") or [] if isinstance(d, dict)}
    signals = signal_by_client((raw.get("org") or {}).get(SIGNAL_KEY))
    records: dict[tuple[str, str], dict[str, Any]] = {}
    for net_id, detail in (raw.get("networks_detail") or {}).items():
        failures = failures_by_client((detail or {}).get(FAILURES_KEY))
        for client in (detail or {}).get("clients") or []:
            if not isinstance(client, dict):
                continue
            mac = normalize_mac(client.get("mac"))
            if not mac:
                continue
            serial = _text(client.get("recentDeviceSerial"))
            record: dict[str, Any] = {
                "network_id": _text(net_id),
                "network_name": _text(network_names.get(net_id)),
                "mac_address": mac,
                "ip_address": _text(client.get("ip")),
                "ip6_address": _global_ipv6(client.get("ip6")),
                "vlan": _vlan(client.get("vlan")),
                "device_serial": serial,
                "device_name": _text(client.get("recentDeviceName") or device_names.get(serial)),
                "port_name": _text(client.get("switchport")),
                "description": _text(client.get("description") or client.get("user")),
                "manufacturer": _text(client.get("manufacturer")),
                "ssid": _text(client.get("ssid")),
                "status": _text(client.get("status")),
                "signal_dbm": signals.get((_text(net_id), mac)),
                "onboarding_failures": None
                if failures is None
                else {**(failures.get(mac) or no_failures()), "window_hours": FAILURES_HOURS, "read_at": now},
                "first_seen": _stamp(client.get("firstSeen"), now),
                "last_seen": _stamp(client.get("lastSeen"), now),
            }
            key = (record["network_id"], mac)
            if key not in records or record["last_seen"] > records[key]["last_seen"]:
                records[key] = record
    return list(records.values())
