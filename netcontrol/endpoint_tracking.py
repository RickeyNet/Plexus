"""Endpoint tracking, the part with no database and no network: where a MAC
address is, whether a watched one appeared or moved, which new-address rule
covers a sighting, and which switch ports are free.

Used by ``netcontrol/routes/endpoint_tracking.py`` (docs/network-tools.md,
"Watch an address"). A location is judged from the newest table of every
switch at once, never switch by switch: an address is normally in the table
of its access switch and of every uplink on the way.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from netcontrol.interface_rules import normalize_interface_name

# A port reporting more distinct MACs than this in one collection is treated as
# an uplink/trunk rather than an access port. MACs seen there are recorded but
# excluded from move detection — every switch upstream of a host's real access
# port also sees that MAC on its uplink, so counting those as "moves" floods
# the move log with noise. 20 comfortably clears a busy access port (phones +
# PCs + a few VMs) while catching aggregation/uplink ports.
UPLINK_MAC_THRESHOLD = 20

APPEARED: Final = "appeared"
MOVED: Final = "moved"

# What a new-address rule looks at.
SCOPE_ALL, SCOPE_GROUPS, SCOPE_HOSTS, SCOPE_MERAKI = "all", "groups", "hosts", "meraki"

# The status of a port in the free-port report.
IN_USE, RECENT, FREE, WATCHING, UNKNOWN = "in_use", "recent", "free", "watching", "unknown"
STATUSES: tuple[str, ...] = (IN_USE, RECENT, FREE, WATCHING, UNKNOWN)


def as_time(value: Any) -> datetime | None:
    """A stored time (TEXT or TIMESTAMPTZ) as an aware UTC time."""
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


# ── Addresses ────────────────────────────────────────────────────────────────


def is_station(mac: str) -> bool:
    """Whether a canonical MAC can be a device's own: not a group (multicast,
    broadcast) address and not all zeros."""
    try:
        first = int(mac[:2], 16)
    except ValueError:
        return False
    return not first & 1 and mac != "00:00:00:00:00:00"


def is_randomized(mac: str) -> bool:
    """Whether the locally administered bit is set: the private Wi-Fi
    addresses of phones and laptops (and the addresses of some virtual
    machines and containers)."""
    try:
        return bool(int(mac[:2], 16) & 2)
    except ValueError:
        return False


# ── Where an address is ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Location:
    """One place an address is seen at in the newest tables."""

    key: str  # the same place gives the same key, however a read spells the port
    text: str  # "access-sw1 port Gi1/0/3"
    last_seen: datetime
    uplink: bool = False
    port_macs: int = 1
    host_id: int | None = None
    group_id: int | None = None
    vlan: int = 0
    ip_address: str = ""

    @property
    def sentence(self) -> str:
        parts = [self.text]
        if self.vlan:
            parts.append(f"VLAN {self.vlan}")
        if self.ip_address:
            parts.append(f"IP {self.ip_address}")
        return ", ".join(parts)


_EPOCH = datetime.fromtimestamp(0, UTC)


def host_location(row: Mapping[str, Any], *, uplink: bool) -> Location:
    """The location of a switch row of ``db.get_mac_locations``."""
    host_id, port = int(row["host_id"]), str(row.get("port_name") or "")
    return Location(
        key=f"h:{host_id}:{normalize_interface_name(port)}",
        text=f"{row.get('hostname') or f'host-{host_id}'} port {port or 'unknown'}",
        last_seen=as_time(row["last_seen"]) or _EPOCH,
        uplink=uplink,
        port_macs=int(row.get("port_macs") or 1),
        host_id=host_id,
        group_id=row.get("group_id"),
        vlan=int(row.get("vlan") or 0),
        ip_address=str(row.get("ip_address") or ""),
    )


def meraki_location(row: Mapping[str, Any]) -> Location:
    """The location of a Meraki client. A wireless one roams between access
    points all day, so its place is its network, not the access point."""
    device = str(row.get("device_name") or row.get("device_serial") or "a Meraki device")
    network = str(row.get("network_name") or "")
    org, ssid = row["org_ref"], str(row.get("ssid") or "")
    if ssid:
        key, text = f"m:{org}:{row['network_id']}:wifi", f"{device}, SSID {ssid}"
    else:
        port = str(row.get("port_name") or "")
        key, text = f"m:{org}:{row.get('device_serial') or ''}:{port.lower()}", f"{device} port {port or 'unknown'}"
    return Location(
        key=key,
        text=f"{text} (Meraki network {network})" if network else text,
        last_seen=as_time(row["last_seen"]) or _EPOCH,
        vlan=int(row.get("vlan") or 0),
        ip_address=str(row.get("ip_address") or row.get("ip6_address") or ""),
    )


def best_location(locations: Iterable[Location], current_key: str = "") -> Location | None:
    """The access port among the places an address is seen at: no uplink, then
    the place it is known to be at (it has not left while its switch still
    lists it there), then the port with the fewest addresses, then the newest."""
    return min(
        locations,
        key=lambda at: (at.uplink, at.key != current_key, at.port_macs, -at.last_seen.timestamp()),
        default=None,
    )


def judge_watch(watch: Mapping[str, Any], at: Location | None, now: datetime) -> tuple[str | None, dict[str, Any]]:
    """What a watched address did (``APPEARED``, ``MOVED`` or None) and the
    columns of its row to write. ``at``: where it is seen now, None: nowhere.

    It appeared when it had never been seen, or when every pass of the last
    ``absent_hours`` missed it; a shorter silence is an idle device. It moved
    when its access port is another one. A sighting on an uplink alone says
    it is there, not where: it never replaces a known access port."""
    if at is None:
        return None, {"missing_since": as_time(watch.get("missing_since")) or now}
    missing = as_time(watch.get("missing_since"))
    absent = timedelta(hours=int(watch.get("absent_hours") or 24))
    appeared = not watch.get("last_seen_at") or (missing is not None and now - missing >= absent)
    known, known_uplink = str(watch.get("location_key") or ""), bool(watch.get("location_uplink"))
    event = None
    if appeared:
        event = APPEARED
    elif known and not known_uplink and not at.uplink and at.key != known:
        event = MOVED
    changes: dict[str, Any] = {"missing_since": None, "last_seen_at": at.last_seen}
    if appeared or not known or known_uplink or not at.uplink:
        changes.update(
            location_key=at.key,
            location_text=at.text,
            location_uplink=at.uplink,
            host_id=at.host_id,
            vlan=at.vlan,
            ip_address=at.ip_address,
        )
    return event, changes


# ── New-address rules ────────────────────────────────────────────────────────


def rule_covers(rule: Mapping[str, Any], sighting: Mapping[str, Any]) -> bool:
    """Whether a new-address rule looks at the place and VLAN of a sighting
    (a ``mac_known_addresses`` row with its host's ``group_id``; a Meraki
    client has no ``host_id``)."""
    vlans = rule.get("vlans") or []
    if vlans and int(sighting.get("vlan") or 0) not in vlans:
        return False
    scope, ids, host_id = rule["scope"], rule.get("scope_ids") or [], sighting.get("host_id")
    if scope == SCOPE_ALL:
        return True
    if scope == SCOPE_MERAKI:
        return host_id is None
    if host_id is None:
        return False
    return (host_id if scope == SCOPE_HOSTS else sighting.get("group_id")) in ids


def new_addresses(
    rule: Mapping[str, Any], pending: Iterable[Mapping[str, Any]], known: Iterable[Mapping[str, Any]]
) -> dict[str, Mapping[str, Any]]:
    """The addresses of ``pending`` (sightings not judged yet) never seen
    before where ``rule`` looks, each with its first sighting. ``known``: the
    judged sightings of the same addresses."""
    seen = {row["mac_address"] for row in known if rule_covers(rule, row)}
    found: dict[str, Mapping[str, Any]] = {}
    for row in pending:
        mac = str(row["mac_address"])
        if mac in seen or mac in found or not is_station(mac) or not rule_covers(rule, row):
            continue
        if rule.get("skip_randomized") and is_randomized(mac):
            continue
        found[mac] = row
    return found


# ── Free ports ───────────────────────────────────────────────────────────────

# The names of physical switch ports by vendor (Cisco, Arista, Aruba,
# Juniper, Netgear, Fortinet, Linux based). Everything else a device lists
# (VLAN, loopback, tunnel, port-channel, management, stack and internal
# interfaces) is no port a cable goes into.
_PHYSICAL = re.compile(
    r"""^(?:
        (?:gi|gigabitethernet|gigaethernet|fa|fastethernet|te|tengigabitethernet|tengige|tw|twogigabitethernet
          |fi|fivegigabitethernet|twe|twentyfivegige|twentyfivegigabitethernet|fo|fortygige|fortygigabitethernet
          |fif|fiftygige|fiftygigabitethernet|hu|hundredgige|hundredgigabitethernet|fou|fourhundredgige
          |eth|ethernet|et|port|swp|g|xg|mg)\s*\d+(?:[/:]\d+)*
      | (?:ge|xe|et|mge|fe)-\d+(?:/\d+)+(?::\d+)?
      | [a-z]?\d+(?:/[a-z]?\d+)*
    )$""",
    re.IGNORECASE | re.VERBOSE,
)
_LINK_UP = frozenset({"up", "testing", "dormant"})
_LINK_DOWN = frozenset({"down", "lowerlayerdown", "notpresent"})
# A port the newest read of its switch no longer lists (a removed stack
# member) keeps its row: one read this long before the newest is left out.
_GONE_AFTER = timedelta(days=1)


def is_physical_port(name: str) -> bool:
    return bool(_PHYSICAL.match(str(name or "").strip()))


def has_link(oper_state: Any) -> bool:
    return str(oper_state or "").strip().lower() in _LINK_UP


def port_status(oper_state: Any, first_read: datetime | None, last_used: datetime | None, since: datetime) -> str:
    """``in_use`` (link up), ``recent`` (no link now, used after ``since``),
    ``free`` (no link and not used since then), ``watching`` (no link and no
    use seen, but read for less long than that) or ``unknown``."""
    if has_link(oper_state):
        return IN_USE
    if str(oper_state or "").strip().lower() not in _LINK_DOWN:
        return UNKNOWN
    if last_used is not None:
        return RECENT if last_used > since else FREE
    return FREE if first_read is not None and first_read <= since else WATCHING


def port_rows(
    inventory: Iterable[Mapping[str, Any]], use: Mapping[str, Mapping[str, Any]], days: int, now: datetime
) -> list[dict[str, Any]]:
    """The physical ports of one switch with their status. ``inventory``: its
    ``interface_inventory`` rows; ``use``: its ``switch_port_use`` rows by
    port key."""
    since = now - timedelta(days=days)
    read = [(row, as_time(row.get("collected_at")) or _EPOCH) for row in inventory if is_physical_port(row["name"])]
    newest = max((at for _, at in read), default=_EPOCH)
    ports: dict[str, dict[str, Any]] = {}
    for row, at in sorted(read, key=lambda item: item[1]):
        if newest - at > _GONE_AFTER:
            continue
        key = normalize_interface_name(str(row["name"]))
        record = use.get(key) or {}
        first_read, last_used = as_time(record.get("first_read_at")), as_time(record.get("last_used_at"))
        ports[key] = {
            "port": str(row["name"]),
            "description": str(row.get("description") or ""),
            "status": port_status(row.get("oper_state"), first_read, last_used, since),
            "shut_down": str(row.get("admin_state") or "").lower() == "down",
            "vlan": int(row.get("access_vlan") or 0),
            "speed_mbps": int(row.get("speed_mbps") or 0),
            "last_used_at": last_used.isoformat() if last_used else None,
            "watched_since": first_read.isoformat() if first_read else None,
            "read_at": at.isoformat(),
        }
    return sorted(ports.values(), key=lambda port: natural_key(port["port"]))


def natural_key(text: str) -> list[tuple[int, int, str]]:
    """Sorts Gi1/0/2 before Gi1/0/10."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.findall(r"\d+|\D+", text)]


def port_summary(ports: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The count of each status and the newest read."""
    rows = list(ports)
    counts = {name: sum(row["status"] == name for row in rows) for name in STATUSES}
    return {"ports": len(rows), **counts, "read_at": max((row["read_at"] for row in rows), default=None)}
