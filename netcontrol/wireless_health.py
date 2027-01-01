"""Wireless controller and access point health.

Two sources feed one store (``routes.db.wireless``) and one set of rules:

* **Controller hosts over SNMP**, read by the monitoring poll on its own
  cadence (``collect_in_poll``): Cisco AireOS WLCs and Catalyst 9800
  (AIRESPACE-WIRELESS-MIB, CISCO-LWAPP-AP-MIB), ArubaOS mobility
  controllers (WLSX-WLAN-MIB), Ruckus SmartZone controllers
  (RUCKUS-CTRL-MIB) and Extreme wireless controllers
  (HIPATH-WIRELESS-HWC-MIB). The APs a controller manages are not
  inventory hosts; each is a ``wireless_aps`` row under the controller
  (``scope_ref`` ``host:<id>``). A Ubiquiti UniFi access point
  (UBNT-UniFi-MIB) is an inventory host that has no controller to be read
  from: it is read as the one AP of itself.
* **Meraki MR access points**, from the organization-wide wireless reads of
  the Meraki collection (``record_meraki_snapshot``; the snapshot section
  is built by ``integrations.meraki.wireless``), under ``meraki:<source>``.

Per AP: its state (``up`` joined, ``down``, ``disabled`` by an operator,
``joining`` while it downloads its image, ``unknown``), its clients and its
radios (band, channel, channel utilization, clients, and whether it is on:
``enabled`` True, False, or None when the source does not say). A radio that
is off has no utilization: the one its table still holds is not on the air
and must not alert. The memory the rules
need (an AP seen joined, how many reads in a row a radio was busy, which
alert an AP is down under) is the AP row itself, in the database: a
restart forgets nothing.

Rules (``plan_read``), each alert on the controller host, through the
poll's built-in checks (suppressions, cooldown and acknowledgement hold as
for every poll alert):

* ``wireless_ap_down`` (warning): an AP that was joined and now reads not
  operational, or is absent from a complete read of the controller. One
  alert per AP; when ``wireless_down_summary_min`` (5) or more APs of a
  controller go down in the same read, one summary alert (critical) names
  the count and the first few instead. An AP disabled by an operator is
  not an alert and clears one. An AP absent for ``FORGET_DAYS`` is
  forgotten (its alert resolves).
* ``wireless_channel_util`` (warning): a radio at or above
  ``wireless_util_threshold`` (80 %) at ``wireless_util_consecutive`` (3)
  reads in a row.
* ``wireless_ap_clients`` (warning): an AP with ``wireless_clients_threshold``
  clients or more (0, the default: off).

Each clears at the first read that finds the condition gone. Meraki APs
take the utilization and client rules (their down state alerts through the
topology availability tracker already), delivered like the tracker's
alerts.

Sources, checked against the MIB texts (see docs/monitoring.md
"Wireless access points" for what was not checked against a live device):

  AIRESPACE-WIRELESS-MIB bsnAPTable 1.3.6.1.4.1.14179.2.2.1.1, indexed by
  bsnAPDot3MacAddress (six sub-identifiers):
    .3 bsnAPName  .4 bsnAPLocation  .6 bsnAPOperationStatus associated(1)
    disassociating(2) downloading(3)  .16 bsnAPModel  .17 bsnAPSerialNumber
    .37 bsnAPAdminStatus enable(1) disable(2)
  bsnAPIfTable .2.2.2.1, indexed by MAC.bsnAPIfSlotId: .2 bsnAPIfType
    dot11b(1) dot11a(2) uwb(4) dot116ghz(6) dot11xor56ghz(7),
    .4 bsnAPIfPhyChannelNumber .12 bsnAPIfOperStatus down(1) up(2) (down for
    a radio an operator disabled; the radio's own admin status, .34, is
    deprecated and not read)
  bsnAPIfLoadParametersTable .2.2.13.1, indexed by MAC.slot:
    .3 bsnAPIfLoadChannelUtilization (0..100) .4 bsnAPIfLoadNumOfClients
  CISCO-LWAPP-AP-MIB cLApTable 1.3.6.1.4.1.9.9.513.1.1.1.1, indexed by
    cLApSysMacAddress: .7 cLLwappUpTime (hundredths of a second since the
    AP joined)
  WLSX-WLAN-MIB wlsxWlanAPTable 1.3.6.1.4.1.14823.2.2.1.5.2.1.4.1, indexed
    by wlanAPMacAddress: .3 wlanAPName .6 wlanAPSerialNumber .12
    wlanAPUpTime .13 wlanAPModelName .14 wlanAPLocation .19 wlanAPStatus
    up(1) down(2)
  wlsxWlanRadioTable .5.1, indexed by MAC.wlanAPRadioNumber: .2
    wlanAPRadioType (ARUBA-TC ArubaPhyType) dot11a(1) dot11b(2) dot11g(3)
    dot11ag(4) wired(5) dot11ax6ghz(6) .3 wlanAPRadioChannel .6
    wlanAPRadioUtilization (percent) .7 wlanAPRadioNumAssociatedClients.
    The table has no status column: a radio on channel 0 is on no channel,
    so it reads off
  RUCKUS-CTRL-MIB (RUCKUS SmartZone SNMP Reference Guide, 7.2.0)
  ruckusCtrlApTable 1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1, indexed by ApMac
    as a string: its length, "always 6", then the six octets. .28
    ruckusCtrlApName .30 ruckusCtrlApStatus ("No Such Instance: Offline
    AP/Not Connected AP, 1: Online AP") .31 ruckusCtrlApModel .32
    ruckusCtrlApSerialNumber .34 ruckusCtrlApLocation .65
    ruckusCtrlApNumAssocClients
  ruckusCtrlApRadioTable .2.3.1, indexed by ApMac and RadioIndex ("0:
    2.4G 1: 5G 2: 6G"): .10 ruckusCtrlApRadioChannel .41
    ruckusCtrlApRadioStatsNumAssocClients. The airtime objects (.29 to
    .32) have no unit in the guide: no utilization is read
  HIPATH-WIRELESS-HWC-MIB (Extreme Networks MIB package) apTable
    1.3.6.1.4.1.4329.15.3.5.1.2.1, indexed by apIndex: .2 apName .4
    apSerialNumber .22 apState active(1) inactive(2) .30 apLocation
  apStatsTable .5.2.2.1, by apIndex: .16 .17 .18 .19 .20 .24
    apTotalStationsA, B, G, N50, N24, AC (clients "currently associated"
    by connection mode; their sum is the AP's clients)
  apRadioTable .5.1.3.1, by apIndex and ifIndex: .1 apRadioFrequency
    freq50GHz(1) freq24GHz(2) .2 apRadioNumber (from 1 within the AP)
  apRadioStatusTable .5.2.4.1, by ifIndex: .1 apRadioStatusChannel (the
    lowest 20 MHz channel the radio operates on)
  apPerformanceReportByRadioTable .5.2.5.1, by apIndex and apRadioIndex:
    .5 apPerfRadioCurrentChannelUtilization ("in %"). The MIB does not say
    that apRadioIndex is apRadioNumber; both number the radios of an AP
    from 1, and they are joined on that
  UBNT-UniFi-MIB unifiApSystemModel 1.3.6.1.4.1.41112.1.6.3.3
  unifiRadioTable .6.1.1.1, by unifiRadioIndex: .3 unifiRadioRadio
  unifiVapTable .6.1.2.1, by unifiVapIndex: .4 unifiVapChannel .8
    unifiVapNumStations .9 unifiVapRadio .22 unifiVapUp (TruthValue).
    Every description in the module is empty: a BSS is put under the radio
    whose unifiRadioRadio text its unifiVapRadio equals, and the channel
    use objects (unifiRadioCuTotal and its like) have no unit and are not
    read as a utilization
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import snmp_health as sh
from netcontrol.routes.snmp import oid_sort_key, snmp_int
from netcontrol.telemetry import redact_value

LOGGER = logging.getLogger("plexus.wireless_health")

# ── Alerts and rule metrics ──────────────────────────────────────────────────

METRIC_AP_DOWN = "wireless_ap_down"
METRIC_CHANNEL_UTIL = "wireless_channel_util"
METRIC_AP_CLIENTS = "wireless_ap_clients"
ALERT_METRICS = (METRIC_AP_DOWN, METRIC_CHANNEL_UTIL, METRIC_AP_CLIENTS)
SUMMARY_KEY_PART = "summary"
# Rule metrics (user alert rules on the controller host).
METRIC_APS_DOWN = "wireless_aps_down"
METRIC_CLIENTS = "wireless_clients"
METRIC_MAX_UTIL = "wireless_max_channel_util"
METRICS = frozenset({METRIC_APS_DOWN, METRIC_CLIENTS, METRIC_MAX_UTIL})
RESULT_KEY = "wireless"

# ── States ───────────────────────────────────────────────────────────────────

UP = "up"
DOWN = "down"
DISABLED = "disabled"
JOINING = "joining"
UNKNOWN = "unknown"

VENDOR_CISCO = "cisco"
VENDOR_ARUBA = "aruba"
VENDOR_MERAKI = "meraki"
VENDOR_RUCKUS = "ruckus"
VENDOR_EXTREME = "extreme"
VENDOR_UBIQUITI = "ubiquiti"
SOURCE_SNMP = "snmp"
SOURCE_MERAKI = "meraki"

# Controller read results.
RESULT_OK = "ok"
RESULT_NONE = "none"
RESULT_NOT_READ = "not_read"

# ── Cadence and bounds ───────────────────────────────────────────────────────

# A column walk may return up to this many rows (a radio table of a large
# controller holds two or three rows per AP); one that reaches it is cut
# short and the read is "not read".
WALK_MAX_ROWS = 20000
# How long a host that answered neither controller table is left alone; a
# host whose category is "wlc" is asked again sooner.
NOT_CONTROLLER_RECHECK = timedelta(hours=24)
WLC_CATEGORY_RECHECK = timedelta(hours=1)
# A read not completed (a walk cut short) is tried again after this.
NOT_READ_RETRY = timedelta(minutes=5)
# Model, serial and location are walked at most this often (and when a
# read lists an AP not stored yet).
INVENTORY_INTERVAL = timedelta(hours=6)
# An AP absent from every read for this long is forgotten.
FORGET_DAYS = 7
# APs a summary alert names before "and N more".
SUMMARY_NAMES = 5

# Device types asked for the controller tables, besides any host whose
# category is "wlc" and any host that answered them before.
CONTROLLER_TYPES = frozenset(
    {
        "cisco_wlc",
        "cisco_wlc_ssh",
        "cisco_xe",
        "aruba_os",
        "ruckus_smartzone",
        "extreme_wireless",
        "ubiquiti_unifi_ap",
    }
)
WLC_CATEGORY = "wlc"
# The device types read with one vendor's tables alone (device definitions
# ``ruckus_smartzone``, ``extreme_wireless`` and ``ubiquiti_unifi_ap``). Any
# other candidate is asked the Cisco table, then the Aruba one, as before.
TYPE_VENDORS = {
    "ruckus_smartzone": VENDOR_RUCKUS,
    "extreme_wireless": VENDOR_EXTREME,
    "ubiquiti_unifi_ap": VENDOR_UBIQUITI,
}
# The key of the one AP a UniFi access point is of itself.
SELF_AP_KEY = "self"

# ── OIDs ─────────────────────────────────────────────────────────────────────

BSN_AP = "1.3.6.1.4.1.14179.2.2.1.1"
BSN_AP_NAME = f"{BSN_AP}.3"
BSN_AP_LOCATION = f"{BSN_AP}.4"
BSN_AP_OPER = f"{BSN_AP}.6"
BSN_AP_MODEL = f"{BSN_AP}.16"
BSN_AP_SERIAL = f"{BSN_AP}.17"
BSN_AP_ADMIN = f"{BSN_AP}.37"
BSN_IF_TYPE = "1.3.6.1.4.1.14179.2.2.2.1.2"
BSN_IF_CHANNEL = "1.3.6.1.4.1.14179.2.2.2.1.4"
BSN_IF_OPER = "1.3.6.1.4.1.14179.2.2.2.1.12"
BSN_LOAD_UTIL = "1.3.6.1.4.1.14179.2.2.13.1.3"
BSN_LOAD_CLIENTS = "1.3.6.1.4.1.14179.2.2.13.1.4"
CLAP_JOIN_UPTIME = "1.3.6.1.4.1.9.9.513.1.1.1.1.7"

ARUBA_AP = "1.3.6.1.4.1.14823.2.2.1.5.2.1.4.1"
ARUBA_AP_NAME = f"{ARUBA_AP}.3"
ARUBA_AP_SERIAL = f"{ARUBA_AP}.6"
ARUBA_AP_UPTIME = f"{ARUBA_AP}.12"
ARUBA_AP_MODEL = f"{ARUBA_AP}.13"
ARUBA_AP_LOCATION = f"{ARUBA_AP}.14"
ARUBA_AP_STATUS = f"{ARUBA_AP}.19"
ARUBA_RADIO = "1.3.6.1.4.1.14823.2.2.1.5.2.1.5.1"
ARUBA_RADIO_TYPE = f"{ARUBA_RADIO}.2"
ARUBA_RADIO_CHANNEL = f"{ARUBA_RADIO}.3"
ARUBA_RADIO_UTIL = f"{ARUBA_RADIO}.6"
ARUBA_RADIO_CLIENTS = f"{ARUBA_RADIO}.7"

RUCKUS_AP = "1.3.6.1.4.1.25053.1.8.1.1.1.2.1.1"
RUCKUS_AP_NAME = f"{RUCKUS_AP}.28"
RUCKUS_AP_STATUS = f"{RUCKUS_AP}.30"
RUCKUS_AP_MODEL = f"{RUCKUS_AP}.31"
RUCKUS_AP_SERIAL = f"{RUCKUS_AP}.32"
RUCKUS_AP_LOCATION = f"{RUCKUS_AP}.34"
RUCKUS_AP_CLIENTS = f"{RUCKUS_AP}.65"
RUCKUS_RADIO = "1.3.6.1.4.1.25053.1.8.1.1.1.2.3.1"
RUCKUS_RADIO_CHANNEL = f"{RUCKUS_RADIO}.10"
RUCKUS_RADIO_CLIENTS = f"{RUCKUS_RADIO}.41"

EXTREME_AP = "1.3.6.1.4.1.4329.15.3.5.1.2.1"
EXTREME_AP_NAME = f"{EXTREME_AP}.2"
EXTREME_AP_SERIAL = f"{EXTREME_AP}.4"
EXTREME_AP_STATE = f"{EXTREME_AP}.22"
EXTREME_AP_LOCATION = f"{EXTREME_AP}.30"
EXTREME_STATS = "1.3.6.1.4.1.4329.15.3.5.2.2.1"
# apTotalStationsA, B, G, N50, N24 and AC.
EXTREME_STATIONS = tuple(f"{EXTREME_STATS}.{column}" for column in (16, 17, 18, 19, 20, 24))
EXTREME_RADIO_FREQUENCY = "1.3.6.1.4.1.4329.15.3.5.1.3.1.1"
EXTREME_RADIO_NUMBER = "1.3.6.1.4.1.4329.15.3.5.1.3.1.2"
EXTREME_RADIO_CHANNEL = "1.3.6.1.4.1.4329.15.3.5.2.4.1.1"
EXTREME_RADIO_UTIL = "1.3.6.1.4.1.4329.15.3.5.2.5.1.5"

UNIFI_MODEL = "1.3.6.1.4.1.41112.1.6.3.3"
UNIFI_RADIO_RADIO = "1.3.6.1.4.1.41112.1.6.1.1.1.3"
UNIFI_VAP = "1.3.6.1.4.1.41112.1.6.1.2.1"
UNIFI_VAP_CHANNEL = f"{UNIFI_VAP}.4"
UNIFI_VAP_STATIONS = f"{UNIFI_VAP}.8"
UNIFI_VAP_RADIO = f"{UNIFI_VAP}.9"
UNIFI_VAP_UP = f"{UNIFI_VAP}.22"

CISCO_OPER = {1: (UP, "associated"), 2: (DOWN, "disassociating"), 3: (JOINING, "downloading")}
CISCO_ADMIN_DISABLE = 2
CISCO_RADIO_OPER = {1: False, 2: True}
CISCO_BANDS = {1: "2.4 GHz", 2: "5 GHz", 6: "6 GHz", 7: "2.4/5 GHz"}
ARUBA_STATUS = {1: (UP, "up"), 2: (DOWN, "down")}
# dot11ag (4) is either of two bands: the channel tells which.
ARUBA_BANDS = {1: "5 GHz", 2: "2.4 GHz", 3: "2.4 GHz", 6: "6 GHz"}
RUCKUS_ONLINE = 1
# ruckusCtrlApRadioIndex, the last part of a radio row's index.
RUCKUS_BANDS = {"0": "2.4 GHz", "1": "5 GHz", "2": "6 GHz"}
EXTREME_STATE = {1: (UP, "active"), 2: (DOWN, "inactive")}
EXTREME_BANDS = {1: "5 GHz", 2: "2.4 GHz"}
TRUTH_FALSE = 2

WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]


# ── Settings ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    interval_seconds: int = 900
    util_threshold: float = 80.0
    util_consecutive: int = 3
    clients_threshold: int = 0
    down_summary_min: int = 5


def settings_from(config: dict, defaults: dict) -> Settings:
    """The wireless settings of the monitoring config."""

    def get(key: str) -> Any:
        return config.get(key, defaults.get(key))

    return Settings(
        enabled=bool(get("wireless_health_enabled")),
        interval_seconds=int(get("wireless_interval_seconds") or 900),
        util_threshold=float(get("wireless_util_threshold") or 80),
        util_consecutive=max(1, int(get("wireless_util_consecutive") or 3)),
        clients_threshold=max(0, int(get("wireless_clients_threshold") or 0)),
        down_summary_min=max(2, int(get("wireless_down_summary_min") or 5)),
    )


def current_settings() -> Settings:
    import netcontrol.routes.state as state

    return settings_from(state.MONITORING_CONFIG, state.MONITORING_DEFAULTS)


# ── What a read lists ────────────────────────────────────────────────────────


@dataclass
class ApRead:
    """One AP as a read lists it. ``key``: the MAC without separators
    (SNMP), the serial (Meraki). ``radios``: ``{slot, band, channel,
    utilization, clients, enabled}``. ``utilization_read``: whether the radio load
    was read (a read without it keeps the utilization streak)."""

    key: str
    name: str
    state: str
    raw_status: str
    mac: str = ""
    model: str = ""
    serial: str = ""
    location: str = ""
    network: str = ""
    clients: int | None = None
    radios: list[dict[str, Any]] = field(default_factory=list)
    joined_seconds: int | None = None
    utilization_read: bool = True

    @property
    def max_utilization(self) -> float | None:
        values = [float(r["utilization"]) for r in self.radios if r.get("utilization") is not None]
        return max(values) if values else None


def mac_of_index(index: str) -> str:
    """``aa:bb:cc:dd:ee:ff`` of a six sub-identifier table index; "" else."""
    parts = index.split(".")
    if len(parts) != 6 or not all(p.isdigit() and int(p) < 256 for p in parts):
        return ""
    return ":".join(f"{int(p):02x}" for p in parts)


def mac_key(mac: str) -> str:
    return re.sub(r"[^0-9a-f]", "", str(mac or "").lower())


def band_of_channel(channel: int | None) -> str:
    """The band a channel number is in when the device names none (2.4 GHz
    for 1..14, else 5 GHz; a 6 GHz channel cannot be told apart)."""
    if channel is None:
        return ""
    return "2.4 GHz" if 1 <= channel <= 14 else "5 GHz"


def _leading_int(raw: Any) -> int | None:
    value = snmp_int(raw)
    if value is not None:
        return value
    match = re.match(r"\s*(\d+)", sh.text(raw))
    return int(match.group(1)) if match else None


def _percent(raw: Any) -> float | None:
    value = snmp_int(raw)
    return float(value) if value is not None and 0 <= value <= 100 else None


def _split_radio(index: str) -> tuple[str, str] | None:
    """``(ap index, slot)`` of a radio row index (six MAC parts, slot)."""
    parts = index.split(".")
    if len(parts) != 7:
        return None
    return ".".join(parts[:6]), parts[6]


def _radios(
    types: dict[str, Any],
    channels: dict[str, Any],
    utils: dict[str, Any],
    clients: dict[str, Any],
    *,
    bands: dict[int, str] | None = None,
    opers: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """The radios of each AP index, by slot. ``opers``: their operational
    status, where the device has one; without it a radio on channel 0 is
    off, and nothing says that another is on."""
    out: dict[str, list[dict[str, Any]]] = {}
    indexes = set(types) | set(channels) | set(utils) | set(clients)
    for index in sorted(indexes, key=oid_sort_key):
        split = _split_radio(index)
        if split is None:
            continue
        ap, slot = split
        number = _leading_int(channels.get(index))
        channel = number or None
        enabled = CISCO_RADIO_OPER.get(snmp_int((opers or {}).get(index)) or -1)
        if enabled is None and number == 0:
            enabled = False
        band = (bands or {}).get(snmp_int(types.get(index)) or -1) or band_of_channel(channel)
        out.setdefault(ap, []).append(
            {
                "slot": slot,
                "band": band,
                "channel": channel,
                "utilization": None if enabled is False else _percent(utils.get(index)),
                "clients": snmp_int(clients.get(index)),
                "enabled": enabled,
            }
        )
    return out


def _sum_clients(radios: list[dict[str, Any]]) -> int | None:
    counts = [int(r["clients"]) for r in radios if r.get("clients") is not None]
    return sum(counts) if counts else None


def parse_cisco(columns: dict[str, dict[str, Any] | None]) -> list[ApRead]:
    """The APs of the walked Cisco columns (``{column oid: {index: value}}``;
    a column not walked is None or absent). The name column lists the
    APs. On a Catalyst 9800 an AP is listed once joined, so an AP without
    an operation status reads joined."""

    def col(oid: str) -> dict[str, Any]:
        return columns.get(oid) or {}

    radios = _radios(
        col(BSN_IF_TYPE),
        col(BSN_IF_CHANNEL),
        col(BSN_LOAD_UTIL),
        col(BSN_LOAD_CLIENTS),
        bands=CISCO_BANDS,
        opers=col(BSN_IF_OPER),
    )
    load_read = columns.get(BSN_LOAD_UTIL) is not None
    aps: list[ApRead] = []
    for index in sorted(col(BSN_AP_NAME), key=oid_sort_key):
        mac = mac_of_index(index)
        if not mac:
            continue
        oper = snmp_int(col(BSN_AP_OPER).get(index))
        admin = snmp_int(col(BSN_AP_ADMIN).get(index))
        if admin == CISCO_ADMIN_DISABLE:
            state, raw = DISABLED, "disabled"
        elif oper is None:
            state, raw = UP, "joined"
        else:
            state, raw = CISCO_OPER.get(oper, (UNKNOWN, f"state {oper}"))
        uptime = snmp_int(col(CLAP_JOIN_UPTIME).get(index))
        ap_radios = radios.get(index, [])
        aps.append(
            ApRead(
                key=mac_key(mac),
                name=sh.text(col(BSN_AP_NAME).get(index)) or mac,
                state=state,
                raw_status=raw,
                mac=mac,
                model=sh.text(col(BSN_AP_MODEL).get(index)),
                serial=sh.text(col(BSN_AP_SERIAL).get(index)),
                location=sh.text(col(BSN_AP_LOCATION).get(index)),
                clients=_sum_clients(ap_radios) if state == UP else None,
                radios=ap_radios if state == UP else [],
                joined_seconds=uptime // 100 if uptime is not None and state == UP else None,
                utilization_read=load_read,
            )
        )
    return aps


def parse_aruba(columns: dict[str, dict[str, Any] | None]) -> list[ApRead]:
    """The APs of the walked ArubaOS columns, like ``parse_cisco``. The
    controller lists an AP that went down with status down(2)."""

    def col(oid: str) -> dict[str, Any]:
        return columns.get(oid) or {}

    radios = _radios(
        col(ARUBA_RADIO_TYPE),
        col(ARUBA_RADIO_CHANNEL),
        col(ARUBA_RADIO_UTIL),
        col(ARUBA_RADIO_CLIENTS),
        bands=ARUBA_BANDS,
    )
    util_read = columns.get(ARUBA_RADIO_UTIL) is not None
    aps: list[ApRead] = []
    for index in sorted(col(ARUBA_AP_NAME), key=oid_sort_key):
        mac = mac_of_index(index)
        if not mac:
            continue
        status = snmp_int(col(ARUBA_AP_STATUS).get(index))
        state, raw = ARUBA_STATUS.get(status or -1, (UNKNOWN, f"state {status}" if status is not None else "unknown"))
        uptime = snmp_int(col(ARUBA_AP_UPTIME).get(index))
        ap_radios = radios.get(index, [])
        aps.append(
            ApRead(
                key=mac_key(mac),
                name=sh.text(col(ARUBA_AP_NAME).get(index)) or mac,
                state=state,
                raw_status=raw,
                mac=mac,
                model=sh.text(col(ARUBA_AP_MODEL).get(index)),
                serial=sh.text(col(ARUBA_AP_SERIAL).get(index)),
                location=sh.text(col(ARUBA_AP_LOCATION).get(index)),
                clients=_sum_clients(ap_radios) if state == UP else None,
                radios=ap_radios if state == UP else [],
                joined_seconds=uptime // 100 if uptime is not None and state == UP else None,
                utilization_read=util_read,
            )
        )
    return aps


def ruckus_mac(index: str) -> str:
    """The MAC of a RUCKUS-CTRL-MIB AP index: the string's length ("always
    6"), then its six octets; "" for any other index."""
    length, _, rest = index.partition(".")
    return mac_of_index(rest) if length == "6" else ""


def parse_ruckus(columns: dict[str, dict[str, Any] | None]) -> list[ApRead]:
    """The APs of the walked SmartZone columns, like ``parse_cisco``. An AP
    whose status is 1 is online; the guide gives an offline AP no status
    instance, so a listed AP without one is down. A controller that answers
    no status at all says nothing: its APs read unknown, never all down."""

    def col(oid: str) -> dict[str, Any]:
        return columns.get(oid) or {}

    channels, radio_clients = col(RUCKUS_RADIO_CHANNEL), col(RUCKUS_RADIO_CLIENTS)
    radios: dict[str, list[dict[str, Any]]] = {}
    for index in sorted(set(channels) | set(radio_clients), key=oid_sort_key):
        ap_index, _, slot = index.rpartition(".")
        channel = _leading_int(channels.get(index)) or None
        radios.setdefault(ap_index, []).append(
            {
                "slot": slot,
                "band": RUCKUS_BANDS.get(slot) or band_of_channel(channel),
                "channel": channel,
                "utilization": None,
                "clients": snmp_int(radio_clients.get(index)),
                "enabled": None,
            }
        )
    statuses = col(RUCKUS_AP_STATUS)
    aps: list[ApRead] = []
    for index in sorted(col(RUCKUS_AP_NAME), key=oid_sort_key):
        mac = ruckus_mac(index)
        if not mac:
            continue
        status = snmp_int(statuses.get(index))
        if status == RUCKUS_ONLINE:
            state, raw = UP, "online"
        elif not statuses:
            state, raw = UNKNOWN, "unknown"
        elif status is None:
            state, raw = DOWN, "offline"
        else:
            state, raw = UNKNOWN, f"state {status}"
        ap_radios = radios.get(index, [])
        clients = snmp_int(col(RUCKUS_AP_CLIENTS).get(index))
        aps.append(
            ApRead(
                key=mac_key(mac),
                name=sh.text(col(RUCKUS_AP_NAME).get(index)) or mac,
                state=state,
                raw_status=raw,
                mac=mac,
                model=sh.text(col(RUCKUS_AP_MODEL).get(index)),
                serial=sh.text(col(RUCKUS_AP_SERIAL).get(index)),
                location=sh.text(col(RUCKUS_AP_LOCATION).get(index)),
                clients=(clients if clients is not None else _sum_clients(ap_radios)) if state == UP else None,
                radios=ap_radios if state == UP else [],
                utilization_read=False,
            )
        )
    return aps


def parse_extreme(columns: dict[str, dict[str, Any] | None]) -> list[ApRead]:
    """The APs of the walked Extreme controller columns. An AP is known by
    its serial number (its table has no MAC address); one without a serial
    is left out. Its clients are the sum of the stations of each connection
    mode. A radio's band is its frequency, its channel the one of its
    interface row, its utilization the row of its number in the AP."""

    def col(oid: str) -> dict[str, Any]:
        return columns.get(oid) or {}

    utils = col(EXTREME_RADIO_UTIL)
    channels = col(EXTREME_RADIO_CHANNEL)
    frequencies = col(EXTREME_RADIO_FREQUENCY)
    radios: dict[str, list[dict[str, Any]]] = {}
    for index, raw_number in col(EXTREME_RADIO_NUMBER).items():
        ap_index, _, interface = index.partition(".")
        number = snmp_int(raw_number)
        if number is None or not interface:
            continue
        channel = snmp_int(channels.get(interface)) or None
        band = EXTREME_BANDS.get(snmp_int(frequencies.get(index)) or -1) or band_of_channel(channel)
        radios.setdefault(ap_index, []).append(
            {
                "slot": str(number),
                "band": band,
                "channel": channel,
                "utilization": _percent(utils.get(f"{ap_index}.{number}")),
                "clients": None,
                "enabled": None,
            }
        )
    util_read = columns.get(EXTREME_RADIO_UTIL) is not None
    aps: list[ApRead] = []
    for index in sorted(col(EXTREME_AP_NAME), key=oid_sort_key):
        serial = sh.text(col(EXTREME_AP_SERIAL).get(index)).strip()
        if not serial:
            continue
        status = snmp_int(col(EXTREME_AP_STATE).get(index))
        state, raw = EXTREME_STATE.get(status or -1, (UNKNOWN, f"state {status}" if status is not None else "unknown"))
        stations = [snmp_int(col(oid).get(index)) for oid in EXTREME_STATIONS]
        counted = [count for count in stations if count is not None]
        ap_radios = sorted(radios.get(index, []), key=lambda radio: int(radio["slot"]))
        aps.append(
            ApRead(
                key=serial.lower(),
                name=sh.text(col(EXTREME_AP_NAME).get(index)) or serial,
                state=state,
                raw_status=raw,
                serial=serial,
                location=sh.text(col(EXTREME_AP_LOCATION).get(index)),
                clients=(sum(counted) if counted else None) if state == UP else None,
                radios=ap_radios if state == UP else [],
                utilization_read=util_read,
            )
        )
    return aps


def parse_unifi(columns: dict[str, dict[str, Any] | None]) -> list[ApRead]:
    """A UniFi access point as the one AP of itself: it answered, so it is
    up (a host that does not answer is the poll's own alert). Its clients
    are the stations of its BSSs that are not down; each radio holds the
    BSSs that name it, with their first channel and their stations. The
    name is left empty: the read gives it the host's."""

    def col(oid: str) -> dict[str, Any]:
        return columns.get(oid) or {}

    models = col(UNIFI_MODEL)
    if not models:
        return []
    stations, channels, ups = col(UNIFI_VAP_STATIONS), col(UNIFI_VAP_CHANNEL), col(UNIFI_VAP_UP)
    live = [
        index
        for index in sorted(set(stations) | set(channels) | set(col(UNIFI_VAP_RADIO)), key=oid_sort_key)
        if snmp_int(ups.get(index)) != TRUTH_FALSE
    ]
    radios: list[dict[str, Any]] = []
    for index in sorted(col(UNIFI_RADIO_RADIO), key=oid_sort_key):
        radio_name = sh.text(col(UNIFI_RADIO_RADIO).get(index))
        own = [vap for vap in live if radio_name and sh.text(col(UNIFI_VAP_RADIO).get(vap)) == radio_name]
        channel = next((number for vap in own if (number := snmp_int(channels.get(vap)))), None)
        counts = [count for vap in own if (count := snmp_int(stations.get(vap))) is not None]
        radios.append(
            {
                "slot": index,
                "band": band_of_channel(channel),
                "channel": channel,
                "utilization": None,
                "clients": sum(counts) if counts else None,
                "enabled": None,
            }
        )
    counted = [count for vap in live if (count := snmp_int(stations.get(vap))) is not None]
    return [
        ApRead(
            key=SELF_AP_KEY,
            name="",
            state=UP,
            raw_status="answering",
            model=sh.text(next(iter(models.values()))),
            clients=sum(counted) if counted else None,
            radios=radios,
            utilization_read=False,
        )
    ]


def _mac_index_key(index: str) -> str:
    return mac_key(mac_of_index(index))


@dataclass(frozen=True)
class VendorTables:
    vendor: str
    name_oid: str
    # Walked at every read; None from one of these is "not read".
    required: tuple[str, ...]
    # Walked at every read; one cut short only lacks its values.
    optional: tuple[str, ...]
    # Walked when the inventory is due.
    inventory: tuple[str, ...]
    parse: Callable[[dict[str, dict[str, Any] | None]], list[ApRead]]
    # The AP key of a row index of the name column, to tell that a read
    # lists an AP not stored yet. None: the index does not give the key, and
    # the inventory columns are walked at every read.
    key_of: Callable[[str], str] | None = _mac_index_key


CISCO_TABLES = VendorTables(
    vendor=VENDOR_CISCO,
    name_oid=BSN_AP_NAME,
    required=(BSN_AP_OPER, BSN_AP_ADMIN),
    optional=(BSN_IF_TYPE, BSN_IF_CHANNEL, BSN_IF_OPER, BSN_LOAD_UTIL, BSN_LOAD_CLIENTS, CLAP_JOIN_UPTIME),
    inventory=(BSN_AP_MODEL, BSN_AP_SERIAL, BSN_AP_LOCATION),
    parse=parse_cisco,
)
ARUBA_TABLES = VendorTables(
    vendor=VENDOR_ARUBA,
    name_oid=ARUBA_AP_NAME,
    required=(ARUBA_AP_STATUS,),
    optional=(ARUBA_RADIO_TYPE, ARUBA_RADIO_CHANNEL, ARUBA_RADIO_UTIL, ARUBA_RADIO_CLIENTS, ARUBA_AP_UPTIME),
    inventory=(ARUBA_AP_MODEL, ARUBA_AP_SERIAL, ARUBA_AP_LOCATION),
    parse=parse_aruba,
)
RUCKUS_TABLES = VendorTables(
    vendor=VENDOR_RUCKUS,
    name_oid=RUCKUS_AP_NAME,
    required=(RUCKUS_AP_STATUS,),
    optional=(RUCKUS_AP_CLIENTS, RUCKUS_RADIO_CHANNEL, RUCKUS_RADIO_CLIENTS),
    inventory=(RUCKUS_AP_MODEL, RUCKUS_AP_SERIAL, RUCKUS_AP_LOCATION),
    parse=parse_ruckus,
    key_of=lambda index: mac_key(ruckus_mac(index)),
)
EXTREME_TABLES = VendorTables(
    vendor=VENDOR_EXTREME,
    name_oid=EXTREME_AP_NAME,
    # The serial number is the AP's key: without it nothing is known.
    required=(EXTREME_AP_STATE, EXTREME_AP_SERIAL),
    optional=(
        *EXTREME_STATIONS,
        EXTREME_RADIO_FREQUENCY,
        EXTREME_RADIO_NUMBER,
        EXTREME_RADIO_CHANNEL,
        EXTREME_RADIO_UTIL,
    ),
    inventory=(EXTREME_AP_LOCATION,),
    parse=parse_extreme,
    key_of=None,
)
UNIFI_TABLES = VendorTables(
    vendor=VENDOR_UBIQUITI,
    name_oid=UNIFI_MODEL,
    required=(),
    optional=(UNIFI_RADIO_RADIO, UNIFI_VAP_CHANNEL, UNIFI_VAP_STATIONS, UNIFI_VAP_RADIO, UNIFI_VAP_UP),
    inventory=(),
    parse=parse_unifi,
    key_of=None,
)
VENDORS = {t.vendor: t for t in (CISCO_TABLES, ARUBA_TABLES, RUCKUS_TABLES, EXTREME_TABLES, UNIFI_TABLES)}


async def _walk(walk_table: WalkTable, oid: str) -> dict[str, Any] | None:
    """One column as ``{index: value}``; None when cut short."""
    rows, complete = await walk_table(oid, WALK_MAX_ROWS)
    if not complete:
        return None
    return sh.rows_by_index({str(k).lstrip("."): v for k, v in rows.items()}, oid)


@dataclass
class ControllerRead:
    """``aps`` None: not read (a walk cut short); ``[]`` with ``vendor`` ""
    : the host answered no controller table."""

    vendor: str
    aps: list[ApRead] | None
    inventory: bool = False


async def read_vendor(
    tables: VendorTables, walk_table: WalkTable, *, inventory: bool, known: set[str] | None = None
) -> ControllerRead:
    """One controller read with one vendor's tables: the name column first
    (an empty one ends the read), then the others at the same time. The
    inventory columns are walked when ``inventory`` is due or the read lists
    an AP not in ``known``, and at every read of a vendor whose row index
    does not give the AP's key."""
    names = await _walk(walk_table, tables.name_oid)
    if names is None:
        return ControllerRead(tables.vendor, None)
    if not names:
        return ControllerRead("", [])
    key_of = tables.key_of
    new_ap = key_of is None or (known is not None and any(key_of(i) not in known for i in names))
    with_inventory = inventory or new_ap
    oids = (*tables.required, *tables.optional, *(tables.inventory if with_inventory else ()))
    walked = await asyncio.gather(*(_walk(walk_table, oid) for oid in oids))
    columns: dict[str, dict[str, Any] | None] = dict(zip(oids, walked, strict=True))
    if any(columns[oid] is None for oid in tables.required):
        return ControllerRead(tables.vendor, None)
    columns[tables.name_oid] = names
    return ControllerRead(tables.vendor, tables.parse(columns), inventory=with_inventory)


# ── Rules ────────────────────────────────────────────────────────────────────


@dataclass
class Plan:
    """What one read changes: the AP rows to write, ids to forget,
    ``(ap_key, old, new)`` transitions, the keys sampled, and the alert
    keys of forgotten APs to resolve."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    deletes: list[int] = field(default_factory=list)
    transitions: list[tuple[str, str, str]] = field(default_factory=list)
    samples: list[str] = field(default_factory=list)
    newly_down: list[str] = field(default_factory=list)
    raised: list[dict[str, Any]] = field(default_factory=list)
    cleared: list[dict[str, Any]] = field(default_factory=list)


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def plan_read(
    stored: list[dict[str, Any]],
    read: list[ApRead],
    settings: Settings,
    *,
    now: datetime,
    base: dict[str, Any],
    inventory: bool = True,
    alert_down: bool = True,
    forget_absent: bool = False,
) -> Plan:
    """What a complete read at ``now`` changes against the stored AP rows of
    one controller or organization. ``base``: the columns every row gets
    (``host_id``, ``org_ref``, ``source``, ``vendor``, ``controller_name``).
    ``inventory``: whether the read carries model, serial and location
    (else the stored ones are kept). ``alert_down``: whether AP down is
    alerted on (not for Meraki: the availability tracker does).
    ``forget_absent``: an AP the read does not list is gone, not down (a
    Meraki organization lists every MR it has).

    Each row's ``alert_state`` says which alerts are open for it now:
    ``down`` (``ap`` or ``summary``), ``util`` and ``clients``; ``raised``
    and ``cleared`` list the changes (for a source that delivers alerts on
    change, Meraki)."""
    plan = Plan()
    by_key = {str(r["ap_key"]): r for r in stored}
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []

    def finish(row: dict[str, Any], old: dict[str, Any] | None) -> None:
        old_alerts = dict((old or {}).get("alert_state") or {})
        new_alerts = row["alert_state"]
        for kind in ("util", "clients"):
            if new_alerts.get(kind) and not old_alerts.get(kind):
                plan.raised.append({"kind": kind, "row": row})
            elif old_alerts.get(kind) and not new_alerts.get(kind):
                plan.cleared.append({"kind": kind, "row": row})
        plan.rows.append(row)

    for ap in read:
        if not ap.key or ap.key in seen:
            continue
        seen.add(ap.key)
        old = by_key.get(ap.key)
        old_state = str(old["state"]) if old else UNKNOWN
        was_up = bool(old and old.get("ever_up"))
        alerts: dict[str, Any] = {}
        prior = dict((old or {}).get("alert_state") or {})
        streak = int((old or {}).get("util_streak") or 0)
        peak = ap.max_utilization
        if ap.state == UP and ap.utilization_read:
            streak = streak + 1 if peak is not None and peak >= settings.util_threshold else 0
            if streak >= settings.util_consecutive:
                alerts["util"] = True
        elif ap.state == UP:
            if prior.get("util"):
                alerts["util"] = True
        else:
            streak = 0
        if ap.state == UP and settings.clients_threshold > 0 and (ap.clients or 0) >= settings.clients_threshold:
            alerts["clients"] = True
        if alert_down and ap.state == DOWN and was_up:
            alerts["down"] = prior.get("down") or "pending"
        row: dict[str, Any] = {
            **base,
            "id": old["id"] if old else None,
            "ap_key": ap.key,
            "name": ap.name,
            "mac": ap.mac or (old or {}).get("mac") or "",
            "model": ap.model if inventory or not old else (ap.model or old.get("model") or ""),
            "serial": ap.serial if inventory or not old else (ap.serial or old.get("serial") or ""),
            "location": ap.location if inventory or not old else (ap.location or old.get("location") or ""),
            "network": ap.network or (old or {}).get("network") or "",
            "state": ap.state,
            "raw_status": ap.raw_status,
            "ever_up": was_up or ap.state == UP,
            "missing": False,
            "clients": ap.clients,
            "radios": ap.radios,
            "max_utilization": peak,
            "util_streak": streak,
            "alert_state": alerts,
            "joined_seconds": ap.joined_seconds,
            "last_seen": now,
            "state_since": now if old_state != ap.state or not old else _parse_time(old.get("state_since")) or now,
        }
        if old_state != ap.state:
            plan.transitions.append((ap.key, old_state, ap.state))
        if alerts.get("down") == "pending":
            candidates.append(row)
        plan.samples.append(ap.key)
        finish(row, old)

    forget_before = now - timedelta(days=FORGET_DAYS)
    for key, old in by_key.items():
        if key in seen:
            continue
        old_state = str(old.get("state") or UNKNOWN)
        last_seen = _parse_time(old.get("last_seen")) or now
        if forget_absent or not old.get("ever_up") or old_state == DISABLED or last_seen < forget_before:
            plan.deletes.append(int(old["id"]))
            prior = dict(old.get("alert_state") or {})
            for kind in ("util", "clients"):
                if prior.get(kind):
                    plan.cleared.append({"kind": kind, "row": old})
            continue
        prior = dict(old.get("alert_state") or {})
        alerts = {}
        if alert_down:
            alerts["down"] = prior.get("down") or "pending"
        row = {
            **base,
            **{k: old.get(k) for k in ("id", "ap_key", "name", "mac", "model", "serial", "location", "network")},
            "state": DOWN,
            "raw_status": "not joined (absent from the controller)",
            "ever_up": True,
            "missing": True,
            "clients": None,
            "radios": [],
            "max_utilization": None,
            "util_streak": 0,
            "alert_state": alerts,
            "joined_seconds": None,
            "last_seen": last_seen,
            "state_since": now if old_state != DOWN else _parse_time(old.get("state_since")) or now,
        }
        if old_state != DOWN:
            plan.transitions.append((key, old_state, DOWN))
        if alerts.get("down") == "pending":
            candidates.append(row)
        finish(row, old)

    mode = "summary" if len(candidates) >= settings.down_summary_min else "ap"
    for row in candidates:
        row["alert_state"]["down"] = mode
        plan.newly_down.append(str(row["name"]))
    return plan


def alert_key(host_id: int, metric: str, ap_key: str) -> str:
    return f"{host_id}:{metric}:{ap_key}"


def ap_alert_keys(row: dict[str, Any]) -> list[str]:
    """Every dedup key an access point's own alerts may have (``row``: its
    ``wireless_aps`` row): down, channel utilization and clients on its
    controller host, utilization and clients of a Meraki AP. The Alerts
    list filters by these (``?subject_kind=ap``), not by the AP's name."""
    ap_key = str(row.get("ap_key") or "")
    if not ap_key:
        return []
    if row.get("source") == SOURCE_MERAKI and row.get("org_ref") is not None:
        return [meraki_alert_key(int(row["org_ref"]), kind, ap_key) for kind in ("util", "clients")]
    if row.get("host_id") is None:
        return []
    host_id = int(row["host_id"])
    return [alert_key(host_id, metric, ap_key) for metric in (METRIC_AP_DOWN, METRIC_CHANNEL_UTIL, METRIC_AP_CLIENTS)]


def summary_key(host_id: int) -> str:
    return alert_key(host_id, METRIC_AP_DOWN, SUMMARY_KEY_PART)


def _radio_text(row: dict[str, Any], threshold: float) -> str:
    busy = [r for r in row.get("radios") or [] if r.get("utilization") is not None and r["utilization"] >= threshold]
    parts = []
    for radio in busy or row.get("radios") or []:
        where = " ".join(
            p for p in (radio.get("band") or "", f"channel {radio['channel']}" if radio.get("channel") else "") if p
        )
        parts.append(f"{radio.get('utilization'):.0f}%" + (f" on {where}" if where else ""))
    return ", ".join(parts)


def alert_checks(host_id: int, rows: list[dict[str, Any]], controller: str, settings: Settings) -> list[dict[str, Any]]:
    """The poll's built-in checks of a controller's AP rows (their
    ``alert_state``), each with its ``dedup_key``."""
    checks: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    for row in rows:
        alerts = row.get("alert_state") or {}
        name = str(row.get("name") or row.get("mac") or row.get("ap_key"))
        if row.get("state") == DOWN and alerts.get("down") == "ap":
            checks.append(
                {
                    "metric": METRIC_AP_DOWN,
                    "alert_type": "status",
                    "message": f"Access point {name} on {controller} is down ({row.get('raw_status') or 'not joined'})",
                    "severity": "warning",
                    "value": 1.0,
                    "threshold": None,
                    "dedup_key": alert_key(host_id, METRIC_AP_DOWN, str(row["ap_key"])),
                }
            )
        elif row.get("state") == DOWN and alerts.get("down") == "summary":
            summary.append(row)
        if alerts.get("util") and row.get("max_utilization") is not None:
            checks.append(
                {
                    "metric": METRIC_CHANNEL_UTIL,
                    "alert_type": "threshold",
                    "message": (
                        f"Access point {name} on {controller}: channel utilization {_radio_text(row, settings.util_threshold)}"
                        f" (threshold {settings.util_threshold:.0f}%, {settings.util_consecutive} reads in a row)"
                    ),
                    "severity": "warning",
                    "value": float(row["max_utilization"]),
                    "threshold": float(settings.util_threshold),
                    "dedup_key": alert_key(host_id, METRIC_CHANNEL_UTIL, str(row["ap_key"])),
                }
            )
        if alerts.get("clients"):
            checks.append(
                {
                    "metric": METRIC_AP_CLIENTS,
                    "alert_type": "threshold",
                    "message": (
                        f"Access point {name} on {controller} has {row.get('clients')} clients"
                        f" (threshold {settings.clients_threshold})"
                    ),
                    "severity": "warning",
                    "value": float(row.get("clients") or 0),
                    "threshold": float(settings.clients_threshold),
                    "dedup_key": alert_key(host_id, METRIC_AP_CLIENTS, str(row["ap_key"])),
                }
            )
    if summary:
        names = sorted(str(r.get("name") or r.get("ap_key")) for r in summary)
        shown = ", ".join(names[:SUMMARY_NAMES])
        more = f" and {len(names) - SUMMARY_NAMES} more" if len(names) > SUMMARY_NAMES else ""
        checks.append(
            {
                "metric": METRIC_AP_DOWN,
                "alert_type": "status",
                "message": f"{len(names)} access points down on {controller}: {shown}{more}",
                "severity": "critical",
                "value": float(len(names)),
                "threshold": None,
                "dedup_key": summary_key(host_id),
            }
        )
    return checks


def _is_own_key(host_id: int, key: str) -> bool:
    if ":rule:" in key:
        return False
    return any(key.startswith(f"{host_id}:{metric}:") for metric in ALERT_METRICS)


def poll_alert_checks(res: dict) -> list[dict[str, Any]]:
    """The checks a poll result's wireless read raised (none when the poll
    did not read the controller)."""
    return list((res.get(RESULT_KEY) or {}).get("checks") or [])


def cleared_keys(host_id: int, res: dict, open_keys: list[str]) -> list[str]:
    """Of a host's open alert keys, the wireless ones the poll's read
    clears: every one it did not raise again. None when the poll did not
    read the controller; all of them when the read is turned off."""
    wireless = res.get(RESULT_KEY)
    if not wireless:
        return []
    keep = {c["dedup_key"] for c in wireless.get("checks") or []}
    return [k for k in open_keys if _is_own_key(host_id, k) and k not in keep]


def metric_value(res: dict, metric: str) -> float | None:
    """A wireless rule metric of a poll result; None when not read."""
    value = ((res.get(RESULT_KEY) or {}).get("metrics") or {}).get(metric)
    return float(value) if value is not None else None


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    joined = sum(1 for r in rows if r.get("state") == UP)
    clients = sum(int(r.get("clients") or 0) for r in rows if r.get("state") == UP)
    utils = [float(r["max_utilization"]) for r in rows if r.get("max_utilization") is not None]
    return {
        "aps_total": len(rows),
        "aps_joined": joined,
        "aps_down": sum(1 for r in rows if r.get("state") == DOWN),
        "clients": clients,
        "max_utilization": max(utils) if utils else None,
    }


# ── Reading a controller host in the poll ────────────────────────────────────

# Hosts whose read is being stored (a manual and a scheduled poll at once).
_APPLYING: set[int] = set()


def is_candidate(host: dict, stored: dict | None) -> bool:
    """Whether the poll asks a host for the controller tables: its category
    is ``wlc``, its device type is a controller's, or it answered them
    before."""
    if stored and (stored.get("result") == RESULT_OK or stored.get("vendor")):
        return True
    category = str(host.get("device_category") or "").strip().lower()
    device_type = str(host.get("device_type") or "").strip().lower()
    return category == WLC_CATEGORY or device_type in CONTROLLER_TYPES


def is_due(host: dict, stored: dict | None, settings: Settings, now: datetime) -> bool:
    """Whether the poll reads a candidate host now: never read, its last
    read older than the interval, a read not completed older than
    ``NOT_READ_RETRY``, and a host that answered no controller table once
    ``NOT_CONTROLLER_RECHECK`` (an hour for category ``wlc``) is past."""
    if not stored:
        return True
    attempted = _parse_time(stored.get("attempted_at"))
    if attempted is None:
        return True
    result = stored.get("result")
    if result == RESULT_NONE:
        wlc = str(host.get("device_category") or "").strip().lower() == WLC_CATEGORY
        return now - attempted >= (WLC_CATEGORY_RECHECK if wlc else NOT_CONTROLLER_RECHECK)
    if result == RESULT_NOT_READ:
        return now - attempted >= min(NOT_READ_RETRY, timedelta(seconds=settings.interval_seconds))
    read_at = _parse_time(stored.get("read_at"))
    return read_at is None or now - read_at >= timedelta(seconds=settings.interval_seconds)


def _inventory_due(stored: dict | None, now: datetime) -> bool:
    at = _parse_time((stored or {}).get("inventory_at"))
    return at is None or now - at >= INVENTORY_INTERVAL


async def read_controller(
    walk_table: WalkTable, stored: dict | None, *, inventory: bool, known: set[str], device_type: str = ""
) -> ControllerRead:
    """Read a host with the vendor it answered before, else the one its
    device type names (``TYPE_VENDORS``), else Cisco then Aruba. ``vendor``
    "" with ``aps == []``: it answered none of them."""
    first = (stored or {}).get("vendor") or ""
    by_type = TYPE_VENDORS.get(device_type.strip().lower(), "")
    if first in VENDORS:
        order = [VENDORS[first]]
    elif by_type:
        order = [VENDORS[by_type]]
    else:
        order = [CISCO_TABLES, ARUBA_TABLES]
    for tables in order:
        found = await read_vendor(tables, walk_table, inventory=inventory, known=known)
        if found.aps is None or found.aps:
            return found
    # A known controller that lists no AP is a controller with none.
    return ControllerRead(first, [])


async def collect_in_poll(host: dict, walk_table: WalkTable) -> dict | None:
    """The monitoring poll's wireless read of a host that answered SNMP:
    read, stored and judged when due. Returns the poll result entry
    (``{"checks", "metrics", ...}``), ``{"disabled": True, "checks": []}``
    when the read is turned off (its alerts resolve), or None when not read
    this poll. Never raises."""
    host_id = int(host["id"])
    settings = current_settings()
    if not settings.enabled:
        return {"disabled": True, "checks": []}
    if host_id in _APPLYING:
        return None
    try:
        stored = await db.get_wireless_controller(host_id)
        if not is_candidate(host, stored):
            return None
        now = datetime.now(UTC)
        if not is_due(host, stored, settings, now):
            return None
        _APPLYING.add(host_id)
        try:
            return await _read_and_store(host, stored, settings, walk_table, now)
        finally:
            _APPLYING.discard(host_id)
    except Exception as exc:  # noqa: BLE001 - the poll goes on without it
        LOGGER.warning("wireless: read of host %s failed: %s", host.get("hostname") or host_id, redact_value(str(exc)))
        return None


async def _read_and_store(
    host: dict, stored: dict | None, settings: Settings, walk_table: WalkTable, now: datetime
) -> dict | None:
    host_id = int(host["id"])
    scope = f"host:{host_id}"
    rows = await db.list_wireless_aps(scope)
    found = await read_controller(
        walk_table,
        stored,
        inventory=_inventory_due(stored, now),
        known={str(r["ap_key"]) for r in rows},
        device_type=str(host.get("device_type") or ""),
    )
    if found.aps is None:
        await db.save_wireless_controller(
            host_id,
            vendor=(stored or {}).get("vendor") or "",
            result=RESULT_NOT_READ,
            message="A controller table walk was cut short (a timeout or the row limit); nothing was changed.",
            attempted_at=now,
        )
        return None
    if not found.vendor and not rows:
        await db.save_wireless_controller(
            host_id,
            result=RESULT_NONE,
            message="The host answered none of the access point tables it was asked for.",
            attempted_at=now,
        )
        return None
    controller = str(host.get("hostname") or host.get("ip_address") or host_id)
    for ap in found.aps:
        # An access point read as the one AP of itself carries the host's name.
        ap.name = ap.name or controller
    base = {
        "host_id": host_id,
        "org_ref": None,
        "source": SOURCE_SNMP,
        "vendor": found.vendor or (stored or {}).get("vendor") or "",
        "controller_name": controller,
    }
    plan = plan_read(rows, found.aps, settings, now=now, base=base, inventory=found.inventory)
    await db.apply_wireless_read(scope, plan.rows, plan.deletes, plan.transitions, now=now, samples=plan.samples)
    summary = totals(plan.rows)
    fields: dict[str, Any] = {
        "vendor": base["vendor"],
        "result": RESULT_OK,
        "message": f"Read {summary['aps_total']} access points ({summary['aps_joined']} joined).",
        "attempted_at": now,
        "read_at": now,
        "aps_total": summary["aps_total"],
        "aps_joined": summary["aps_joined"],
        "clients": summary["clients"],
    }
    if found.inventory:
        fields["inventory_at"] = now
    await db.save_wireless_controller(host_id, **fields)
    if plan.newly_down:
        LOGGER.info("wireless: %d access point(s) down on %s", len(plan.newly_down), controller)
    return {
        "vendor": base["vendor"],
        "checks": alert_checks(host_id, plan.rows, controller, settings),
        "metrics": {
            METRIC_APS_DOWN: summary["aps_down"],
            METRIC_CLIENTS: summary["clients"],
            METRIC_MAX_UTIL: summary["max_utilization"],
        },
        "aps_total": summary["aps_total"],
        "aps_joined": summary["aps_joined"],
    }


# ── Meraki access points ─────────────────────────────────────────────────────

MERAKI_STATES = {
    "online": (UP, "online"),
    "alerting": (UP, "alerting"),
    "offline": (DOWN, "offline"),
    "dormant": (UNKNOWN, "dormant"),
}


def meraki_reads(section: list[dict[str, Any]] | None) -> list[ApRead]:
    """The APs of a snapshot's ``wireless`` section
    (``integrations.meraki.wireless.access_points``)."""
    aps: list[ApRead] = []
    for item in section or []:
        if not isinstance(item, dict) or not item.get("serial"):
            continue
        state, raw = MERAKI_STATES.get(str(item.get("status") or "").lower(), (UNKNOWN, str(item.get("status") or "")))
        bands = [b for b in item.get("bands") or [] if isinstance(b, dict)]
        radios = [
            {
                "slot": str(b.get("band") or ""),
                "band": b.get("label") or "",
                "channel": None,
                "utilization": b.get("utilization"),
                "clients": None,
                "enabled": b.get("enabled"),
            }
            for b in bands
        ]
        aps.append(
            ApRead(
                key=str(item["serial"]),
                name=str(item.get("name") or item.get("mac") or item["serial"]),
                state=state,
                raw_status=raw,
                mac=str(item.get("mac") or ""),
                model=str(item.get("model") or ""),
                serial=str(item["serial"]),
                network=str(item.get("network") or ""),
                clients=item.get("clients") if isinstance(item.get("clients"), int) else None,
                radios=radios if state == UP else [],
                utilization_read=bool(item.get("utilization_read")),
            )
        )
    return aps


def _meraki_message(kind: str, row: dict[str, Any], settings: Settings, org_name: str) -> str:
    where = f" in {row.get('network')}" if row.get("network") else ""
    name = f"Access point {row.get('name') or row.get('ap_key')}{where} (Meraki {org_name})".replace(" ()", "")
    if kind == "util":
        return (
            f"{name}: channel utilization {_radio_text(row, settings.util_threshold)}"
            f" (threshold {settings.util_threshold:.0f}%, {settings.util_consecutive} collections in a row)"
        )
    return f"{name} has {row.get('clients')} clients (threshold {settings.clients_threshold})"


def meraki_alert_key(org_ref: int, kind: str, ap_key: str) -> str:
    metric = METRIC_CHANNEL_UTIL if kind == "util" else METRIC_AP_CLIENTS
    return f"wireless:meraki:{org_ref}:{metric}:{ap_key}"


async def record_meraki_snapshot(org_ref: int, snapshot: dict | None) -> dict[str, int]:
    """Store the APs of a Meraki collection and raise or clear their
    utilization and client alerts (on change, like the topology
    availability tracker: a monitoring alert on the matched inventory host,
    else the notification channels). Never raises."""
    section = (snapshot or {}).get("wireless")
    if section is None:
        return {"aps": 0}
    try:
        settings = current_settings()
        scope = f"meraki:{int(org_ref)}"
        org_name = str(((snapshot or {}).get("org") or {}).get("name") or "")
        now = datetime.now(UTC)
        rows = await db.list_wireless_aps(scope)
        base = {
            "host_id": None,
            "org_ref": int(org_ref),
            "source": SOURCE_MERAKI,
            "vendor": VENDOR_MERAKI,
            "controller_name": org_name or "Meraki",
        }
        # The section lists every MR of the organization: one absent was removed.
        plan = plan_read(
            rows, meraki_reads(section), settings, now=now, base=base, alert_down=False, forget_absent=True
        )
        await db.apply_wireless_read(scope, plan.rows, plan.deletes, plan.transitions, now=now, samples=plan.samples)
        if settings.enabled:
            await _deliver_meraki_alerts(int(org_ref), plan, settings, org_name)
        return {"aps": len(plan.rows), "raised": len(plan.raised), "cleared": len(plan.cleared)}
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("wireless: Meraki source %s not recorded: %s", org_ref, type(exc).__name__)
        return {"aps": 0}


async def _deliver_meraki_alerts(org_ref: int, plan: Plan, settings: Settings, org_name: str) -> None:
    from netcontrol.routes.topology_availability import deliver_alert

    for change in plan.raised:
        row, kind = change["row"], change["kind"]
        try:
            await deliver_alert(
                host_id=None,
                name=str(row.get("name") or row.get("ap_key")),
                alert_type="threshold",
                metric=METRIC_CHANNEL_UTIL if kind == "util" else METRIC_AP_CLIENTS,
                message=_meraki_message(kind, row, settings, org_name),
                severity="warning",
                dedup_key=meraki_alert_key(org_ref, kind, str(row["ap_key"])),
                value=float(row.get("max_utilization") if kind == "util" else row.get("clients") or 0),
                threshold=float(settings.util_threshold if kind == "util" else settings.clients_threshold),
            )
        except Exception as exc:  # noqa: BLE001 - delivery must never break the collection
            LOGGER.warning("wireless: Meraki alert for %s failed: %s", row.get("ap_key"), type(exc).__name__)
    for change in plan.cleared:
        # Only an AP matched to an inventory host has an alert row to resolve.
        try:
            await db.resolve_monitoring_alerts(meraki_alert_key(org_ref, change["kind"], str(change["row"]["ap_key"])))
        except Exception as exc:  # noqa: BLE001 - best effort
            LOGGER.warning("wireless: clearing a Meraki alert failed: %s", type(exc).__name__)


# ── Listing ──────────────────────────────────────────────────────────────────


def ap_payload(row: dict[str, Any]) -> dict[str, Any]:
    """The AccessPoint object of the API."""
    alerts = row.get("alert_state") or {}
    return {
        "id": int(row["id"]),
        "source": row.get("source") or SOURCE_SNMP,
        "vendor": row.get("vendor") or "",
        "host_id": row.get("host_id"),
        "org_ref": row.get("org_ref"),
        "controller": row.get("controller_hostname") or row.get("controller_name") or "",
        "name": row.get("name") or "",
        "mac": row.get("mac") or "",
        "model": row.get("model") or "",
        "serial": row.get("serial") or "",
        "location": row.get("location") or "",
        "network": row.get("network") or "",
        "state": row.get("state") or UNKNOWN,
        "raw_status": row.get("raw_status") or "",
        "missing": bool(row.get("missing")),
        "clients": row.get("clients"),
        "radios": row.get("radios") or [],
        "max_utilization": row.get("max_utilization"),
        "joined_seconds": row.get("joined_seconds"),
        "alerting": sorted(k for k, v in alerts.items() if v),
        "first_seen": row.get("first_seen"),
        "last_seen": row.get("last_seen"),
        "state_since": row.get("state_since"),
    }


def uptime_state(state: str) -> str:
    """A wireless state as the uptime computation counts it."""
    return state if state in (UP, DOWN) else UNKNOWN
