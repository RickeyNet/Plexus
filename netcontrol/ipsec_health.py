"""Cisco IPsec tunnel state read by the monitoring poll over SNMP.

CISCO-IPSEC-FLOW-MONITOR-MIB lists the *active* tunnels only: a row is
created when a security association comes up and deleted when it goes
(``cipSecTunStatus`` always reads ``active(1)``). A failed tunnel and an
idle one whose SAs expired look the same: absent. So the read is paired
with the set of peers that should be up, and a peer missing from it is
judged by why it was expected:

* **Seen up** (the memory, saved in the database through
  ``netcontrol.health_memory``): a peer that had an IPsec SA at an earlier
  poll and has none now. It is down when it is a tunnel-interface peer
  (always on), or when it was carrying traffic at the last poll that saw it
  (its octet counters had moved): a tunnel that vanishes in use failed.
  One that vanishes after its traffic had stopped is ``idle``: an
  on-demand crypto map tunnel whose SAs expired. A peer is remembered for
  ``IPSEC_MEMORY_SECONDS`` (7 days) after it was last seen up.
* **Configured** (the host's newest configuration backup, read through
  ``routes.database``; no SSH session of its own): ``tunnel destination``
  on a tunnel interface with ``tunnel protection ipsec`` or ``tunnel mode
  ipsec`` (a VTI: always on), crypto map ``set peer``, an IKEv2 profile's
  ``match identity remote address`` and an ASA ``tunnel-group <peer> type
  ipsec-l2l`` (on demand). A configured always-on peer that has never been
  seen up is down (``not established``); a configured on-demand peer never
  seen up is ``idle`` and never alerts: a crypto map tunnel with no
  interesting traffic is legitimately down. A tunnel interface that is
  ``shutdown`` is not expected.
* **Stopped tracking** (``forget_peer``): an operator removed a peer on
  purpose. It is dropped from the memory and ignored, even when still in
  the configuration, until it is seen up again.

A peer absent from the phase-2 table but with an IKE SA is judged the same
way, its status saying so. The gone and configured rules apply at the
second poll in a row (one poll may catch a rekey).

One alert per peer down on the existing ``vpn_down`` metric (dedup key
``<host id>:vpn_down:<peer address octets>``, warning as the CLI's
``vpn_down``), and the read fills the poll's ``vpn_tunnels_up`` /
``vpn_tunnels_down`` / ``vpn_details`` (``apply_to_result``): when the SNMP
read has a state for a host, it wins over the CLI read (``show crypto
isakmp sa`` lists IKE SAs only, and knows no peer that vanished); the CLI
fields stand when the MIB was not read or is not there. The per-host CLI
alert (``<host id>:vpn_down:status``) is then resolved.

Traffic: the per-tunnel counters give each peer's rates since the previous
poll, written as labelled metric samples (``TRAFFIC_METRICS``, label
``peer``) by ``metric_sample_rows``.

Sources, checked against the MIB text (CISCO-IPSEC-FLOW-MONITOR-MIB,
ciscoIpSecFlowMonitorMIB 1.3.6.1.4.1.9.9.171, cipSecMIBObjects .1):
  cikeGlobalActiveTunnels  .1.2.1.1.0   Gauge32
  cikeTunnelTable .1.2.3.1, INDEX cikeTunIndex:
    cikeTunRemoteAddr       .8   IPSIpAddress (OCTET STRING 4 or 16)
  cipSecGlobalActiveTunnels .1.3.1.1.0  Gauge32
  cipSecTunnelTable .1.3.2.1, INDEX cipSecTunIndex (one row per phase-2
  tunnel, several per peer):
    cipSecTunRemoteAddr     .5   IPSIpAddress
    cipSecTunInOctets       .26  Counter32
    cipSecTunHcInOctets     .27  Counter64
    cipSecTunInDropPkts     .33  Counter32
    cipSecTunOutOctets      .39  Counter32
    cipSecTunHcOutOctets    .40  Counter64
    cipSecTunOutDropPkts    .46  Counter32
Cisco's ASA support list names the MIB for every ASA release; FTD runs the
same engine but Cisco documents no support for it; NX-OS and IOS XR have
no crypto MIB. Not checked against a live device.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import routes.database as db

from netcontrol import snmp_health as sh
from netcontrol.integrations.pathtrace.ios_config import blocks
from netcontrol.routes.snmp import oid_sort_key, snmp_int
from netcontrol.snmp_health import DOWN, OK, TRANSITIONAL, HealthCheck

LOGGER = logging.getLogger("plexus.ipsec_health")

KIND = "ipsec_tunnel"
# Where the read's state sits in the poll result; ``vpn_source`` says the
# VPN fields came from it.
RESULT_KEY = "ipsec_health"
SOURCE = "snmp"
CHECK = HealthCheck(
    metric="vpn_down",
    result_key=RESULT_KEY,
    kind=KIND,
    severity="warning",
    noun="IPsec peer",
)
# The per-host alert of the CLI read, resolved when the SNMP read wins.
CLI_ALERT_SUFFIX = "vpn_down:status"

MIB = "1.3.6.1.4.1.9.9.171.1"
IKE_ACTIVE_TUNNELS = f"{MIB}.2.1.1.0"
IKE_REMOTE_ADDR = f"{MIB}.2.3.1.8"
IPSEC_ACTIVE_TUNNELS = f"{MIB}.3.1.1.0"
_TUN = f"{MIB}.3.2.1"
TUN_REMOTE_ADDR = f"{_TUN}.5"
TUN_IN_OCTETS = f"{_TUN}.26"
TUN_HC_IN_OCTETS = f"{_TUN}.27"
TUN_IN_DROPS = f"{_TUN}.33"
TUN_OUT_OCTETS = f"{_TUN}.39"
TUN_HC_OUT_OCTETS = f"{_TUN}.40"
TUN_OUT_DROPS = f"{_TUN}.46"

# How long a peer seen up is remembered.
IPSEC_MEMORY_SECONDS = 7 * 24 * 3600
# How long the configured peers of a host are kept before the newest backup
# id is checked again; how long a host whose agent has no such MIB is not
# asked again.
CONFIG_TTL_SECONDS = 600.0
NO_MIB_SECONDS = 3600.0

# Item states (the alert's value).
STATE_UP = 1
STATE_DOWN = 2
STATE_IDLE = 3

STATUS_UP = "up"
STATUS_GONE = "gone from the tunnel table"
STATUS_NOT_ESTABLISHED = "not established"
STATUS_IDLE = "idle (its SAs expired with no traffic)"
STATUS_IDLE_ON_DEMAND = "idle (on demand, not seen up)"
IKE_ONLY = ", IKE SA up without an IPsec SA"

# The rate samples of each peer, per second.
TRAFFIC_METRICS = (
    "vpn_tunnel_in_bps",
    "vpn_tunnel_out_bps",
    "vpn_tunnel_in_drops_ps",
    "vpn_tunnel_out_drops_ps",
)
_RATE_FIELDS = ("in_bps", "out_bps", "in_drops_ps", "out_drops_ps")

_NEVER = float("-inf")


# ── Peers ────────────────────────────────────────────────────────────────────


def peer_index(address: str) -> str:
    """A peer's item index: its address octets, dotted (an IPv4 address
    reads as itself). "" for anything that is not an address."""
    try:
        packed = ipaddress.ip_address(address.strip()).packed
    except ValueError:
        return ""
    return ".".join(str(b) for b in packed)


def address_of_octets(data: bytes | None) -> str:
    """An IPSIpAddress value as text; "" for none or a length the MIB does
    not allow."""
    if not data or len(data) not in (4, 16):
        return ""
    return str(ipaddress.ip_address(data))


def address_of_index(index: str) -> str:
    parts = [int(p) for p in index.split(".") if p.isdigit()]
    if len(parts) not in (4, 16) or any(p > 255 for p in parts):
        return index
    return str(ipaddress.ip_address(bytes(parts)))


@dataclass(frozen=True)
class ConfiguredPeer:
    """A peer the configuration names: ``always_on`` for a tunnel interface
    (VTI), else on demand; ``where`` names the line it came from."""

    address: str
    always_on: bool
    where: str


def _add(found: dict[str, ConfiguredPeer], token: str, always_on: bool, where: str) -> None:
    index = peer_index(token)
    if not index or not any(int(p) for p in index.split(".")):
        return  # a host name, a keyword, or a wildcard (0.0.0.0, ::)
    known = found.get(index)
    if known is None or (always_on and not known.always_on):
        found[index] = ConfiguredPeer(address_of_index(index), always_on, where)


def configured_peers_of(text: str) -> dict[str, ConfiguredPeer]:
    """The IPsec peers a Cisco IOS, IOS XE or ASA configuration names,
    ``{peer index: ConfiguredPeer}`` (see the module docstring)."""
    found: dict[str, ConfiguredPeer] = {}
    for block in blocks(text):
        tokens = block.header.split()
        words = [t.lower() for t in tokens]
        children = [line.split() for _indent, line in block.children]
        lowered = [[w.lower() for w in line] for line in children]
        if words[0] == "interface" and len(tokens) > 1 and words[1].startswith("tunnel"):
            ipsec = any(
                line[:3] == ["tunnel", "protection", "ipsec"] or line[:3] == ["tunnel", "mode", "ipsec"]
                for line in lowered
            )
            if not ipsec or ["shutdown"] in lowered:
                continue
            for line, raw in zip(lowered, children, strict=True):
                if line[:2] == ["tunnel", "destination"] and len(raw) > 2:
                    _add(found, raw[2], True, f"interface {tokens[1]}")
        elif words[:2] == ["crypto", "map"] and len(tokens) > 3:
            where = f"crypto map {tokens[2]} {tokens[3]}"
            if len(words) > 5 and words[4:6] == ["set", "peer"]:  # ASA: one line
                for token in tokens[6:]:
                    _add(found, token, False, where)
            for line, raw in zip(lowered, children, strict=True):  # IOS: the block
                if line[:2] == ["set", "peer"] and len(raw) > 2:
                    _add(found, raw[2], False, where)
        elif words[:3] == ["crypto", "ikev2", "profile"] and len(tokens) > 3:
            for line, raw in zip(lowered, children, strict=True):
                if line[:4] == ["match", "identity", "remote", "address"] and len(raw) > 4:
                    mask = line[5] if len(line) > 5 else ""
                    if mask in ("", "255.255.255.255"):
                        _add(found, raw[4], False, f"IKEv2 profile {tokens[3]}")
        elif words[0] == "tunnel-group" and len(words) > 3 and words[2:4] == ["type", "ipsec-l2l"]:
            _add(found, tokens[1], False, f"tunnel-group {tokens[1]}")
    return found


# ``{host_id: (monotonic time read, backup id, peers)}``
_CONFIG: dict[int, tuple[float, int | None, dict[str, ConfiguredPeer]]] = {}


async def configured_peers(host_id: int) -> dict[str, ConfiguredPeer]:
    """The peers of the host's newest successful configuration backup,
    parsed again only when that backup changed (its id is checked at most
    every ``CONFIG_TTL_SECONDS``). ``{}`` without a backup; on a failure
    the last peers read. Never raises."""
    now = time.monotonic()
    cached = _CONFIG.get(host_id)
    if cached is not None and now - cached[0] < CONFIG_TTL_SECONDS:
        return cached[2]
    try:
        backup_id = (await db.get_latest_config_backup_ids_for_hosts([host_id])).get(host_id)
        if cached is not None and cached[1] == backup_id:
            peers = cached[2]
        elif backup_id is None:
            peers = {}
        else:
            backup = (await db.get_latest_config_texts_for_hosts([host_id])).get(host_id) or {}
            peers = configured_peers_of(str(backup.get("config_text") or ""))
    except Exception as exc:  # noqa: BLE001 - the poll goes on with the peers it had
        LOGGER.warning("ipsec: configuration of host %s not read: %s", host_id, type(exc).__name__)
        return cached[2] if cached is not None else {}
    _CONFIG[host_id] = (now, backup_id, peers)
    return peers


# Where the read gets the configured peers (tests replace it).
CONFIGURED_PEERS: Callable[[int], Awaitable[dict[str, ConfiguredPeer]]] = configured_peers


# ── Memory ───────────────────────────────────────────────────────────────────


@dataclass
class _Seen:
    name: str
    # Whether its octet counters moved at the last poll that saw it.
    traffic: bool
    at: float


@dataclass
class _HostMemory:
    seen: dict[str, _Seen] = field(default_factory=dict)
    # Peers not healthy at the last poll (the two-poll rule).
    pending: set[str] = field(default_factory=set)
    # Peers an operator stopped tracking, until seen up again.
    ignored: set[str] = field(default_factory=set)
    # ``{tunnel index: (peer index, in octets, out octets, in drops, out
    # drops, monotonic time)}`` of the last read (in process only).
    counters: dict[str, tuple[str, int | None, int | None, int | None, int | None, float]] = field(default_factory=dict)
    # Whether this process has read the host's tunnels before.
    read_before: bool = False


_HOSTS: dict[int, _HostMemory] = {}
# ``{host_id: monotonic time}``: hosts whose agent answered no such MIB.
_NO_MIB: dict[int, float] = {}
# ``{host_id: {peer index: its state at the last read}}`` for the listing
# (in process only: empty until the first read after a start).
_LAST: dict[int, dict[str, dict[str, Any]]] = {}


def forget_all() -> None:
    """Drop the per-host memory (tests). The saved copy is left alone."""
    _HOSTS.clear()
    _NO_MIB.clear()
    _CONFIG.clear()
    _LAST.clear()


class _IpsecMemory:
    """The memory as rows for ``netcontrol.health_memory``: ``seen`` (value
    ``[name, traffic]``, the time last seen up), ``pending`` and
    ``ignored`` (no value, no time)."""

    name = KIND

    def dump(self, host_id: int) -> dict[tuple[str, str], tuple[Any, float | None]]:
        memory = _HOSTS.get(host_id)
        if memory is None:
            return {}
        rows: dict[tuple[str, str], tuple[Any, float | None]] = {
            ("seen", index): ([seen.name, seen.traffic], seen.at) for index, seen in memory.seen.items()
        }
        rows.update({("pending", index): (None, None) for index in memory.pending})
        rows.update({("ignored", index): (None, None) for index in memory.ignored})
        return rows

    def restore(self, host_id: int, kind: str, key: str, value: Any, at: float | None) -> bool:
        memory = _HOSTS.setdefault(host_id, _HostMemory())
        if kind == "pending":
            memory.pending.add(key)
        elif kind == "ignored":
            memory.ignored.add(key)
        elif kind == "seen" and isinstance(value, list) and len(value) == 2 and at is not None:
            if time.monotonic() - at > IPSEC_MEMORY_SECONDS:
                return False
            memory.seen.setdefault(key, _Seen(str(value[0]), bool(value[1]), at))
        else:
            return False
        return True


MEMORY = _IpsecMemory()


def forget_peer(host_id: int, address: str) -> bool:
    """Stop tracking a peer removed on purpose: drop it from the memory and
    ignore it (even when still configured) until it is seen up again. False
    for an address that is not one."""
    index = peer_index(address)
    if not index:
        return False
    memory = _HOSTS.setdefault(host_id, _HostMemory())
    memory.seen.pop(index, None)
    memory.pending.discard(index)
    memory.ignored.add(index)
    return True


def alert_key(host_id: int, address: str) -> str:
    """The dedup key of a peer's alert."""
    return sh.alert_dedup_key(CHECK, host_id, peer_index(address))


# ── The read ─────────────────────────────────────────────────────────────────


def _rows(walked: dict[str, Any], column: str) -> dict[str, Any]:
    return sh.rows_by_index(walked, column)


def _peers_of(rows: dict[str, Any]) -> dict[str, str]:
    """``{row index: peer index}`` of a walked remote address column."""
    out: dict[str, str] = {}
    for index, raw in rows.items():
        address = address_of_octets(sh.octets(raw))
        if address:
            out[index] = peer_index(address)
    return out


def _rate(new: int | None, old: int | None, seconds: float) -> float | None:
    if new is None or old is None or new < old or seconds <= 0:
        return None
    return (new - old) / seconds


def _traffic(
    memory: _HostMemory, tunnels: dict[str, str], counters: dict[str, tuple[int | None, ...]], now: float
) -> tuple[dict[str, dict[str, float | None]], dict[str, bool]]:
    """Per peer, its rates since the last read (``_RATE_FIELDS``; None when
    no row of it was read twice) and whether its octet counters moved (a
    row new since the last read counts when its octets are not zero).
    Updates the counter memory."""
    rates: dict[str, dict[str, float | None]] = {}
    moved: dict[str, bool] = {}
    previous = memory.counters
    current: dict[str, tuple[str, int | None, int | None, int | None, int | None, float]] = {}
    for index, peer in tunnels.items():
        in_oct, out_oct, in_drop, out_drop = (counters.get(index) or (None, None, None, None))[:4]
        current[index] = (peer, in_oct, out_oct, in_drop, out_drop, now)
        sums = rates.setdefault(peer, dict.fromkeys(_RATE_FIELDS))
        old = previous.get(index)
        if old is None or old[0] != peer:
            # A row new since a read of this process (a rekey, a new SA);
            # at the first read after a start every row is new, so the
            # saved flag stands (``settle``).
            if memory.read_before and (in_oct or 0) + (out_oct or 0) > 0:
                moved[peer] = True
            continue
        seconds = now - old[5]
        for name, new_value, old_value, scale in (
            ("in_bps", in_oct, old[1], 8),
            ("out_bps", out_oct, old[2], 8),
            ("in_drops_ps", in_drop, old[3], 1),
            ("out_drops_ps", out_drop, old[4], 1),
        ):
            rate = _rate(new_value, old_value, seconds)
            if rate is not None:
                sums[name] = (sums[name] or 0.0) + rate * scale
        if (in_oct is not None and old[1] is not None and in_oct > old[1]) or (
            out_oct is not None and old[2] is not None and out_oct > old[2]
        ):
            moved[peer] = True
    memory.counters = current
    memory.read_before = True
    return rates, moved


def _item(index: str, name: str, model: str, status: str, state: int, klass: str) -> dict[str, Any]:
    return {
        "index": index,
        "kind": KIND,
        "name": name,
        "model": model,
        "status": status,
        "state": state,
        "class": klass,
        "severity": None,
        "peer": address_of_index(index),
    }


def settle(
    host_id: int,
    tunnels: dict[str, str],
    ike_peers: set[str],
    configured: dict[str, ConfiguredPeer],
    counters: dict[str, tuple[int | None, ...]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """The items of one read: ``tunnels`` the phase-2 rows ``{tunnel index:
    peer index}``, ``ike_peers`` the peers with an IKE SA, ``configured``
    the configuration's peers, ``counters`` ``{tunnel index: (in octets,
    out octets, in drops, out drops)}``. Applies and updates the memory
    (see the module docstring)."""
    now = time.monotonic() if now is None else now
    memory = _HOSTS.setdefault(host_id, _HostMemory())
    first_read = not memory.read_before
    rates, moved = _traffic(memory, tunnels, counters or {}, now)
    up: dict[str, int] = {}
    for peer in tunnels.values():
        up[peer] = up.get(peer, 0) + 1
    items: list[dict[str, Any]] = []
    not_healthy: set[str] = set()
    for peer in sorted(up, key=oid_sort_key):
        memory.ignored.discard(peer)
        where = configured[peer].where if peer in configured else ""
        name = f"IPsec peer {address_of_index(peer)}"
        known = memory.seen.get(peer)
        traffic = moved.get(peer, False) or bool(first_read and known is not None and known.traffic)
        memory.seen[peer] = _Seen(name, traffic, now)
        item = _item(peer, name, where, STATUS_UP, STATE_UP, OK)
        item["tunnels"] = up[peer]
        item.update(rates.get(peer) or {})
        items.append(item)
    for peer, seen in list(memory.seen.items()):
        if peer in up:
            continue
        if now - seen.at > IPSEC_MEMORY_SECONDS:
            del memory.seen[peer]
    expected = set(memory.seen) | {p for p, c in configured.items() if c.always_on}
    for peer in sorted(expected | set(configured), key=oid_sort_key):
        if peer in up or peer in memory.ignored:
            continue
        config = configured.get(peer)
        seen_before = memory.seen.get(peer)
        always_on = bool(config and config.always_on)
        ike = IKE_ONLY if peer in ike_peers else ""
        name = seen_before.name if seen_before else f"IPsec peer {address_of_index(peer)}"
        model = config.where if config else ""
        if seen_before is not None and (always_on or seen_before.traffic):
            status, klass = STATUS_GONE + ike, DOWN
        elif seen_before is None and always_on:
            status, klass = STATUS_NOT_ESTABLISHED + ike, DOWN
        else:
            status = (STATUS_IDLE if seen_before is not None else STATUS_IDLE_ON_DEMAND) + ike
            items.append(_item(peer, name, model, status, STATE_IDLE, OK))
            continue
        not_healthy.add(peer)
        if peer not in memory.pending:
            klass = TRANSITIONAL
        items.append(_item(peer, name, model, status, STATE_DOWN, klass))
    memory.pending = not_healthy
    _LAST[host_id] = {item["index"]: _last_state(item) for item in items}
    return {"source": "cisco_ipsec_flow", "vendor": "Cisco", "items": items}


def _last_state(item: dict[str, Any]) -> dict[str, Any]:
    """What the listing shows of a peer's item at the last read."""
    if item["state"] == STATE_UP:
        status = "up"
    elif item["class"] == DOWN:
        status = "down"
    elif item["class"] == TRANSITIONAL:
        status = "pending"
    else:
        status = "idle"
    return {
        "status": status,
        "detail": item["status"],
        "tunnels": item.get("tunnels"),
        "in_bps": item.get("in_bps"),
        "out_bps": item.get("out_bps"),
    }


async def _counter_columns(walk: sh.Walk, wanted: bool) -> dict[str, dict[str, Any]] | None:
    """The walked counter columns ``{column: {index: value}}``: the 64-bit
    octet counters, else the 32-bit ones; None when a walk was cut short."""
    if not wanted:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for column, fallback in (
        (TUN_HC_IN_OCTETS, TUN_IN_OCTETS),
        (TUN_HC_OUT_OCTETS, TUN_OUT_OCTETS),
        (TUN_IN_DROPS, ""),
        (TUN_OUT_DROPS, ""),
    ):
        walked = await sh.walk_column(walk, column)
        if walked is None:
            return None
        rows = _rows(walked, column)
        if not rows and fallback:
            walked = await sh.walk_column(walk, fallback)
            if walked is None:
                return None
            rows = _rows(walked, fallback)
        out[column] = rows
    return out


async def _mib_answers(get: sh.Get, host_id: int, now: float) -> bool:
    """Whether the agent has the MIB (it answers the active tunnel count),
    asked at most every ``NO_MIB_SECONDS`` of a host that had none."""
    if _NO_MIB.get(host_id, _NEVER) > now:
        return False
    answer = await get((IPSEC_ACTIVE_TUNNELS,))
    if snmp_int((answer or {}).get(IPSEC_ACTIVE_TUNNELS)) is not None:
        _NO_MIB.pop(host_id, None)
        return True
    _NO_MIB[host_id] = now + NO_MIB_SECONDS
    return False


@dataclass(frozen=True)
class IpsecTunnels:
    """The read of CISCO-IPSEC-FLOW-MONITOR-MIB: a walk of the phase-2 and
    the IKE tables' remote address columns, the counters when there are
    tunnels, and the rules of ``settle``. A device type's chain
    (``health_checks``) gives the empty-table memory: a host whose tables
    stay empty, with nothing expected, is walked once an hour."""

    key: str = "cisco_ipsec_flow"
    vendor: str = "Cisco"
    kinds: frozenset[str] = frozenset({KIND})

    async def read(self, get: sh.Get, walk: sh.Walk, host_id: int) -> dict[str, Any] | None:
        ipsec = await sh.walk_column(walk, TUN_REMOTE_ADDR)
        ike = await sh.walk_column(walk, IKE_REMOTE_ADDR)
        if ipsec is None or ike is None:
            return None
        tunnels = _peers_of(_rows(ipsec, TUN_REMOTE_ADDR))
        ike_peers = set(_peers_of(_rows(ike, IKE_REMOTE_ADDR)).values())
        memory = _HOSTS.get(host_id)
        # Cached: one query for the newest backup id every few minutes.
        configured = await CONFIGURED_PEERS(host_id)
        always_on = any(c.always_on for c in configured.values())
        if not tunnels and not ike_peers:
            if not (memory and memory.seen) and not always_on:
                return sh.empty_table(self.key, self.vendor)
            if not await _mib_answers(get, host_id, time.monotonic()):
                return None
        columns = await _counter_columns(walk, bool(tunnels))
        if columns is None:
            return None
        counters: dict[str, tuple[int | None, ...]] = {
            index: tuple(snmp_int(columns.get(column, {}).get(index)) for column in _COUNTER_ORDER) for index in tunnels
        }
        return settle(host_id, tunnels, ike_peers, configured, counters)


_COUNTER_ORDER = (TUN_HC_IN_OCTETS, TUN_HC_OUT_OCTETS, TUN_IN_DROPS, TUN_OUT_DROPS)

IPSEC_TUNNELS = IpsecTunnels()


# ── The poll result, alerts and samples ─────────────────────────────────────


def _state(res: dict) -> dict[str, Any]:
    state = res.get(RESULT_KEY) or {}
    return state if state and not state.get("empty") else {}


def apply_to_result(result: dict, collect_vpn: bool = True) -> bool:
    """Fill the poll's VPN fields from the SNMP read when it has a state
    (it wins over the CLI read; see the module docstring). With
    ``collect_vpn`` off the state is dropped: no field, no alert. Returns
    whether the fields came from it."""
    if not collect_vpn:
        result.pop(RESULT_KEY, None)
        return False
    state = _state(result)
    if not state:
        return False
    items = state.get("items") or []
    result["vpn_tunnels_up"] = sum(1 for i in items if i["state"] == STATE_UP)
    result["vpn_tunnels_down"] = sum(1 for i in items if i["class"] == DOWN)
    result["vpn_details"] = [
        {
            "peer": i["peer"],
            "status": "up" if i["state"] == STATE_UP else ("down" if i["class"] == DOWN else "idle"),
            "detail": i["status"],
            "where": i.get("model") or "",
            "source": SOURCE,
        }
        for i in items
    ]
    result["vpn_read"] = True
    result["vpn_source"] = SOURCE
    return True


def alert_checks(host_id: int, res: dict) -> list[dict[str, Any]]:
    """One ``vpn_down`` alert per peer down (``snmp_health`` shape)."""
    return sh.alert_checks(CHECK, host_id, _state(res))


def cleared_keys(host_id: int, res: dict, open_keys: list[str]) -> list[str]:
    """The open per-peer alerts the read clears, and the CLI's per-host
    alert when the SNMP read has the host's VPN fields. None without a
    state (the poll read nothing); an empty state (no tunnel, none
    expected) clears every peer's alert."""
    state = res.get(RESULT_KEY) or {}
    if not state:
        return []
    keys = sh.cleared_keys(CHECK, host_id, state, open_keys)
    cli_key = f"{host_id}:{CLI_ALERT_SUFFIX}"
    if res.get("vpn_source") == SOURCE and cli_key in open_keys:
        keys.append(cli_key)
    return keys


def metric_sample_rows(res: dict) -> list[tuple]:
    """``(host_id, metric, labels, value)`` rows: each peer's rates
    (``TRAFFIC_METRICS``, label ``peer``), for the peers up with a rate."""
    rows: list[tuple] = []
    for item in _state(res).get("items") or []:
        if item["state"] != STATE_UP:
            continue
        labels = json.dumps({"peer": item["peer"]})
        for metric, name in zip(TRAFFIC_METRICS, _RATE_FIELDS, strict=True):
            value = item.get(name)
            if value is not None:
                rows.append((res["host_id"], metric, labels, float(value)))
    return rows


def peers_listing(host_id: int, configured: dict[str, ConfiguredPeer]) -> list[dict[str, Any]]:
    """The peers Plexus tracks for a host, for the API: each seen, ignored
    or configured peer with where it comes from and, when this process has
    read the host, its state at the last read (``status`` up / down /
    pending / idle, ``detail``, ``tunnels``, ``in_bps``, ``out_bps``; all
    None before the first read). A peer no longer tracked has no state."""
    memory = _HOSTS.get(host_id) or _HostMemory()
    last = _LAST.get(host_id, {})
    now = time.monotonic()
    out: list[dict[str, Any]] = []
    for index in sorted(set(memory.seen) | memory.ignored | set(configured) | set(last), key=oid_sort_key):
        seen = memory.seen.get(index)
        config = configured.get(index)
        tracked = index not in memory.ignored
        state = (last.get(index) if tracked else None) or dict.fromkeys(_LAST_FIELDS)
        out.append(
            {
                "peer": address_of_index(index),
                "seen_up_seconds_ago": round(now - seen.at) if seen else None,
                "configured": config.where if config else "",
                "always_on": bool(config and config.always_on),
                "tracked": tracked,
                **state,
            }
        )
    return out


_LAST_FIELDS = ("status", "detail", "tunnels", "in_bps", "out_bps")
