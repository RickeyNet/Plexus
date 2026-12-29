"""WAN diagnostics for a Meraki MX, Z (teleworker) or MG alert.

When a Meraki alert that explains a topology availability alert
(``incident_match``) is about an appliance's or cellular gateway's WAN, the
alert detail adds what the last collection knew of **the uplink or tunnel the
alert names**, and only the readings that bear on the alert. Nothing is
called live: the readings come from the cached topology snapshot, which holds
the uplink statuses (``GET /organizations/{organizationId}/uplinks/statuses``:
``interface``, ``status``, ``ip``, ``provider``, ``signalType``,
``signalStat`` with ``rsrp`` and ``rsrq`` on a cellular uplink), the uplink
loss and latency buckets (``.../devices/uplinksLossAndLatency``) and the
AutoVPN statistics (``.../appliance/vpn/stats``), on the WAN nodes and edges.

The uplink comes from the Meraki alert's own data (``uplink``, ``interface``
or ``wan`` in its alert data, scope or resources) or, failing that, from
"WAN 2" or "cellular" in its text. The tunnel peer comes from the alert's
data only (``peerNetworkId``, ``peerNetworkName`` and similar). Without
one, nothing uplink- or tunnel-specific is shown: another uplink or another
peer is never substituted. A reading Meraki did not give reads "not
reported", never zero. Which readings are shown follows the alert:

  - failover: the named uplink's status, and which uplink carries traffic now;
  - loss, latency: the uplink's newest loss and latency bucket;
  - signal: the cellular uplink's RSRP, RSRQ, signal type and provider;
  - tunnel: the named peer's reachability and newest loss and latency;
  - otherwise (down, up, connectivity): the uplink's status and address.

Pure: no I/O.
"""

from __future__ import annotations

import re
from typing import Any

WAN_TITLE = "WAN uplink"
TABLE_TITLE = "WAN uplinks"
_TEXT_FIELDS = ("alert_type", "title", "message", "condition")
_IFACE_KEYS = ("uplink", "uplinkName", "uplink_interface", "uplinkInterface", "interface", "wan")
_PEER_KEYS = ("peerNetworkId", "peerNetworkName", "peerName", "peer", "vpnPeer", "peerNetwork")
_DETAIL_PARTS = ("alert_data", "scope", "resources", "extra")
_IFACE_TEXT_RE = re.compile(r"\b(wan\s*[-_]?\s*([123])|cellular|lte|(?:uplink|interface)\s*([123]))\b", re.I)
_MAX_DEPTH = 4
_ACTIVE = ("active", "ready")

KINDS: dict[str, re.Pattern[str]] = {
    "failover": re.compile(r"\b(failover\w*|fail\s*over|failback|switched|active uplink|primary)\b", re.I),
    "quality": re.compile(r"\b(loss|latency|jitter|packet\w*|slow|degrad\w*|quality|high ping)\b", re.I),
    "signal": re.compile(r"\b(signal|rsrp|rsrq|sinr|coverage|dbm)\b", re.I),
    "tunnel": re.compile(r"\b(vpn|tunnel\w*|ipsec|autovpn|peer\w*)\b", re.I),
}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


_DEVICE_SUFFIX_RE = re.compile(r"\s*\([^()]*\)\s*$")


def _own_text(match: dict, field: str) -> str:
    """A text field of Meraki's alert. A webhook alert's message ends with
    ``(<device name>)``, which is the device's name, not Meraki's wording: it
    is left out, so "store-LTE-mx" never names an uplink."""
    text = _text(match.get(field))
    return _DEVICE_SUFFIX_RE.sub("", text) if field == "message" else text


def _words(match: dict) -> str:
    return " ".join(_own_text(match, f).replace("_", " ") for f in _TEXT_FIELDS)


def norm_iface(value: Any) -> str:
    """``wan1`` / ``wan2`` / ``wan3`` / ``cellular`` for any spelling of an
    uplink ("WAN 1", "wan1", "Cellular", "LTE"); ``""`` for anything else."""
    hit = _IFACE_TEXT_RE.fullmatch(_text(value))
    if not hit:
        return ""
    if hit.group(2):
        return f"wan{hit.group(2)}"
    if hit.group(3):
        return f"wan{hit.group(3)}"
    return "cellular"


def kinds_of(match: dict) -> list[str]:
    """The kinds of reading the alert is about, in ``KINDS`` order; ``link``
    when none of the words says more."""
    words = _words(match)
    found = [k for k, rx in KINDS.items() if rx.search(words)]
    return found or ["link"]


def _first(value: Any, keys: tuple[str, ...], depth: int = 0) -> str:
    if depth > _MAX_DEPTH:
        return ""
    if isinstance(value, dict):
        for key in keys:
            got = value.get(key)
            if isinstance(got, str | int) and not isinstance(got, bool) and _text(got):
                return _text(got)
        for key, got in value.items():
            if key not in keys and isinstance(got, dict | list):
                inner = _first(got, keys, depth + 1)
                if inner:
                    return inner
    elif isinstance(value, list):
        for item in value[:10]:
            inner = _first(item, keys, depth + 1)
            if inner:
                return inner
    return ""


def _detail(match: dict) -> dict:
    raw = match.get("detail")
    return raw if isinstance(raw, dict) else {}


def listed_serials(match: dict) -> set[str]:
    """The serials of the devices an alert's data lists (``scope.devices[]``,
    ``resources[]``), upper-cased."""
    found: set[str] = set()
    detail = _detail(match)
    for part in _DETAIL_PARTS:
        value = detail.get(part)
        lists = [value] if isinstance(value, list) else [v for v in (value or {}).values() if isinstance(v, list)] if isinstance(value, dict) else []
        for items in lists:
            for item in items[:50]:
                serial = _text(item.get("serial")) if isinstance(item, dict) else ""
                if serial:
                    found.add(serial.upper())
    return found


def _only_device(value: Any, serial: str) -> Any:
    """``value`` with every list of serial-bearing entries cut to the entries
    of ``serial``, so another listed device's uplink is never read."""
    if isinstance(value, list):
        keep = [
            i for i in value if not (isinstance(i, dict) and _text(i.get("serial"))) or _text(i.get("serial")).upper() == serial
        ]
        return [_only_device(i, serial) for i in keep]
    if isinstance(value, dict):
        return {k: _only_device(v, serial) for k, v in value.items()}
    return value


def for_device(match: dict, serial: str) -> dict:
    """``match`` as it reads for the device ``serial``: when the alert lists
    several devices, only that device's entries stay in its data."""
    if len(listed_serials(match)) < 2:
        return match
    return {**match, "detail": _only_device(_detail(match), serial.upper())}


def name_device(match: dict, serial: str, diag: dict[str, Any]) -> dict[str, Any]:
    """``diag`` with its text led by the device the readings are for, when
    that is not the device the alert is shown for."""
    serial = serial.upper()
    if serial == _text(match.get("device_serial")).upper():
        return diag
    label = serial
    detail = _detail(match)
    for part in _DETAIL_PARTS:
        value = detail.get(part)
        lists = [value] if isinstance(value, list) else [v for v in value.values() if isinstance(v, list)] if isinstance(value, dict) else []
        for items in lists:
            for item in items[:50]:
                if isinstance(item, dict) and _text(item.get("serial")).upper() == serial and _text(item.get("name")):
                    label = f"{_text(item.get('name'))} ({serial})"
    return {**diag, "device": label, "text": f"On {label}: {diag['text']}"}


def interface_of(match: dict) -> str:
    """The uplink the alert is about (``wan1``, ``wan2``, ``wan3`` or
    ``cellular``), ``""`` when it names none."""
    detail = _detail(match)
    for part in _DETAIL_PARTS:
        found = norm_iface(_first(detail.get(part), _IFACE_KEYS))
        if found:
            return found
    hit = _IFACE_TEXT_RE.search(_words(match))
    return norm_iface(hit.group(0)) if hit else ""


_PEERS_LIST_KEYS = ("networkId", "networkName", "name")


def _listed_peer(value: Any) -> str:
    """The first peer of a ``peers`` list (``scope.peers[]``) directly in the
    detail part ``value``: its network id, else its network name or name."""
    peers = value.get("peers") if isinstance(value, dict) else None
    for item in peers[:10] if isinstance(peers, list) else []:
        found = _first(item, _PEERS_LIST_KEYS) if isinstance(item, dict) else ""
        if found:
            return found
    return ""


def peer_of(match: dict) -> str:
    """The VPN peer the alert names in its data, ``""`` when it names none."""
    detail = _detail(match)
    for part in _DETAIL_PARTS:
        found = _first(detail.get(part), _PEER_KEYS) or _listed_peer(detail.get(part))
        if found:
            return found
    return ""


def wants_wan(match: dict) -> bool:
    """Whether ``match`` is about the WAN: it names an uplink or peer, or its
    text says so."""
    if interface_of(match) or peer_of(match):
        return True
    return bool(
        re.search(r"\b(wan|uplink|cellular|internet|vpn|tunnel\w*|failover\w*|connectivity)\b", _words(match), re.I)
    )


# ── What the snapshot holds ──────────────────────────────────────────────────


def _kv(node: dict, title: str) -> dict[str, str]:
    for section in node.get("sections") or []:
        if isinstance(section, dict) and section.get("title") == title and section.get("kind") == "kv":
            return {str(r[0]): _text(r[1]) for r in section.get("rows") or [] if isinstance(r, list) and len(r) >= 2}
    return {}


def _table(node: dict) -> dict[str, dict[str, str]]:
    for section in node.get("sections") or []:
        if isinstance(section, dict) and section.get("title") == TABLE_TITLE:
            columns = [str(c) for c in section.get("columns") or []]
            rows: dict[str, dict[str, str]] = {}
            for row in section.get("rows") or []:
                if isinstance(row, list) and row:
                    cells = {c: _text(row[i]) for i, c in enumerate(columns) if i < len(row)}
                    if cells.get("Interface"):
                        rows[norm_iface(cells["Interface"]) or cells["Interface"].lower()] = cells
            return rows
    return {}


def _newest(samples: Any) -> dict[str, Any] | None:
    rows = [s for s in samples or [] if isinstance(s, dict)]
    return max(rows, key=lambda s: _text(s.get("at"))) if rows else None


def parse_snapshot(snapshot: Any, *, tunnels_without_uplinks: bool = False) -> dict[str, dict[str, Any]]:
    """``{SERIAL: {"table": {iface: row}, "wan": {iface: {"rows", "sample"}},
    "tunnels": [{"peer_ids", "status", "sample", "ours_first"}]}}`` of the
    appliances and cellular gateways of a topology snapshot body.

    A device the collection holds no uplink rows for is left out, unless
    ``tunnels_without_uplinks`` asks for those that have VPN tunnels; their
    ``table`` and ``wan`` are empty."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    nodes = {str(n.get("id")): n for n in snap.get("nodes") or [] if isinstance(n, dict)}
    site_names = {
        _text(x.get("id")): _text(x.get("name")) for x in snap.get("sites") or [] if isinstance(x, dict)
    }
    out: dict[str, dict[str, Any]] = {}
    for node_id, node in nodes.items():
        if node_id.startswith("d:"):
            out[node_id[2:].upper()] = {"table": _table(node), "wan": {}, "tunnels": []}
    for edge in snap.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        a, b, kind = _text(edge.get("a")), _text(edge.get("b")), edge.get("kind")
        if kind == "uplink" and b.startswith("d:") and b[2:].upper() in out:
            iface = norm_iface(edge.get("b_port")) or _text(edge.get("b_port")).lower()
            wan = nodes.get(a) or {}
            out[b[2:].upper()]["wan"][iface] = {
                "rows": _kv(wan, WAN_TITLE),
                "sample": _newest(edge.get("metric_samples")),
            }
        elif kind in ("vpn", "vpn3p"):
            for ours, other in ((a, b), (b, a)):
                if ours.startswith("d:") and ours[2:].upper() in out:
                    peer = nodes.get(other) or {}
                    out[ours[2:].upper()]["tunnels"].append(
                        {
                            "peer_ids": {
                                x.lower()
                                for x in (
                                    other,
                                    _text(peer.get("site")),
                                    site_names.get(_text(peer.get("site")), ""),
                                    _text(peer.get("label")),
                                )
                                if x
                            },
                            "label": _text(peer.get("label")) or other,
                            "status": _text(edge.get("status")),
                            "sample": _newest(edge.get("metric_samples")) if ours == a else None,
                            "sample_other_end": ours != a and bool(edge.get("metric_samples")),
                            "third_party": kind == "vpn3p",
                        }
                    )
    return {k: v for k, v in out.items() if v["table"] or (tunnels_without_uplinks and v["tunnels"])}


# ── The diagnosis ────────────────────────────────────────────────────────────


def _reading(label: str, value: Any, empty: str = "not reported") -> dict[str, str]:
    return {"label": label, "value": _text(value) or empty}


def _quality(sample: dict | None, label: str = "") -> list[dict[str, str]]:
    prefix = f"{label} " if label else ""
    if not sample:
        return [_reading(f"{prefix}loss", ""), _reading(f"{prefix}latency", "")]

    def num(key: str, unit: str) -> str:
        v = sample.get(key)
        return f"{v:.1f} {unit}" if isinstance(v, int | float) and not isinstance(v, bool) else ""

    window = f" (to {_text(sample.get('at'))[:16]} UTC)"
    loss, lat = num("loss_pct", "%"), num("latency_ms", "ms")
    return [
        _reading(f"{prefix}loss", f"{loss}{window}" if loss else ""),
        _reading(f"{prefix}latency", f"{lat}{window}" if lat else ""),
    ]


def _uplink_readings(kind: str, iface: str, entry: dict, table: dict) -> list[dict[str, str]]:
    row = table.get(iface) or {}
    rows = (entry or {}).get("rows") or {}
    status = row.get("Status") or rows.get("Status", "")
    if kind == "failover":
        active = sorted(i for i, r in table.items() if r.get("Status", "").lower() in _ACTIVE and i != iface)
        carrying = iface if status.lower() in _ACTIVE else ""
        return [
            _reading("Status", status),
            _reading("Carrying traffic now", carrying or ", ".join(active), "no uplink reported"),
        ]
    if kind == "quality":
        return _quality((entry or {}).get("sample"))
    if kind == "signal":
        if iface != "cellular":
            return []
        return [
            _reading("Signal type", rows.get("Signal type", "")),
            _reading("RSRP (dBm)", rows.get("RSRP (dBm)", "")),
            _reading("RSRQ (dB)", rows.get("RSRQ (dB)", "")),
            _reading("Provider", rows.get("Provider", "")),
        ]
    return [_reading("Status", status), _reading("IP", row.get("IP") or rows.get("IP", ""))]


def _tunnel(peer: str, tunnels: list[dict]) -> tuple[dict | None, list[dict[str, str]]]:
    want = peer.lower()
    hit = next((t for t in tunnels if want in t["peer_ids"]), None)
    if hit is None:
        return None, []
    out = [_reading("Tunnel status", hit["status"])]
    if hit["third_party"]:
        out.append(_reading("Loss and latency", "", "Meraki reports none for a non-Meraki peer"))
    elif hit["sample"]:
        out += _quality(hit["sample"])
    else:
        out.append(
            _reading(
                "Loss and latency",
                "",
                "reported from the other end only" if hit["sample_other_end"] else "not reported",
            )
        )
    return hit, out


def diagnosis(match: dict, view: dict[str, Any] | None, observed_at: str) -> dict[str, Any]:
    """The reading of the uplink or tunnel ``match`` is about, from the
    ``parse_snapshot`` entry ``view`` of its device and the collection time
    ``observed_at``. ``status`` is ``ok``, ``no_target`` (the alert names no
    uplink or peer), ``no_data`` (the collection holds no WAN reading for the
    device) or ``missing`` (the uplink or peer is not in it); only ``ok``
    carries readings."""
    iface, peer, kinds = interface_of(match), peer_of(match), kinds_of(match)
    tunnel_alert = "tunnel" in kinds and bool(peer)
    out: dict[str, Any] = {
        "interface": iface,
        "peer": peer if tunnel_alert else "",
        "observed_at": observed_at,
        "kinds": kinds,
        "readings": [],
    }
    if not iface and not tunnel_alert:
        return {**out, "status": "no_target", "text": "Meraki does not say which uplink or tunnel this alert is about."}
    if view is None:
        return {**out, "status": "no_data", "text": "The last collection holds no WAN reading for this device."}
    readings: list[dict[str, str]] = []
    if tunnel_alert:
        hit, found = _tunnel(peer, view["tunnels"])
        if hit is None:
            return {**out, "status": "missing", "text": f"Peer {peer} is not in the last collection's VPN tunnels."}
        readings += found
        subject = f"Tunnel to {hit['label']}"
    else:
        if iface not in view["table"] and iface not in view["wan"]:
            return {**out, "status": "missing", "text": f"Uplink {iface} is not in the last collection."}
        entry = view["wan"].get(iface) or {}
        for kind in kinds:
            if kind == "tunnel":
                continue
            for item in _uplink_readings(kind, iface, entry, view["table"]):
                if item not in readings:
                    readings.append(item)
        if not readings:
            readings = _uplink_readings("link", iface, entry, view["table"])
        subject = f"Uplink {iface}"
    out |= {"status": "ok", "readings": readings}
    shown = "; ".join(f"{r['label']}: {r['value']}" for r in readings)
    out["text"] = f"{subject}: {shown or 'nothing to show'}."
    return out
