"""Wireless controller and access point health (netcontrol/wireless_health.py).

* Parsing   - invented AIRESPACE-WIRELESS-MIB / CISCO-LWAPP-AP-MIB walks
              (AireOS and a Catalyst 9800 without the operation status) and
              WLSX-WLAN-MIB walks, in the MIBs' real shape.
* Rules     - AP joined, AP gone, admin-disabled AP, the mass drop summary,
              utilization over consecutive reads, the client threshold.
* Stored    - the poll's read stored, the memory surviving a restart (it
              is the AP rows), cadence and the non-controller skip.
* Meraki    - the snapshot section from the organization reads, recorded.
* API       - listing, history, forgetting, object scope.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import wireless_health as wh
from netcontrol.integrations.meraki import floor_plans, radios, wireless as meraki_wireless
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.meraki.collector import collect_organization
from netcontrol.integrations.meraki.sample import (
    SAMPLE_RF_PROFILE_AP,
    build_sample_floor_plan_raw,
    build_sample_raw,
)

from mcp_helpers import admin_client, user_client

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SETTINGS = wh.Settings()

# Invented AP MACs as table indexes (six decimal sub-identifiers).
AP1 = "0.17.34.51.68.1"  # 00:11:22:33:44:01
AP2 = "0.17.34.51.68.2"
AP3 = "0.17.34.51.68.3"


def mac_key(index: str) -> str:
    return wh.mac_key(wh.mac_of_index(index))


def cisco_walk(aps: dict[str, dict], *, oper: bool = True) -> dict[str, dict[str, object]]:
    """``{column oid: {full oid: value}}`` of a Cisco controller listing
    ``aps`` (``{index: {name, oper, admin, radios: [(slot, type, channel,
    util, clients)]}}``); ``oper`` False: a 9800 that answers no operation
    status."""
    cols: dict[str, dict[str, object]] = {
        oid: {}
        for oid in (
            wh.BSN_AP_NAME,
            wh.BSN_AP_OPER,
            wh.BSN_AP_ADMIN,
            wh.BSN_AP_MODEL,
            wh.BSN_AP_SERIAL,
            wh.BSN_AP_LOCATION,
            wh.BSN_IF_TYPE,
            wh.BSN_IF_CHANNEL,
            wh.BSN_IF_OPER,
            wh.BSN_LOAD_UTIL,
            wh.BSN_LOAD_CLIENTS,
            wh.CLAP_JOIN_UPTIME,
        )
    }
    for index, ap in aps.items():
        cols[wh.BSN_AP_NAME][f"{wh.BSN_AP_NAME}.{index}"] = ap["name"]
        if oper:
            cols[wh.BSN_AP_OPER][f"{wh.BSN_AP_OPER}.{index}"] = ap.get("oper", 1)
        cols[wh.BSN_AP_ADMIN][f"{wh.BSN_AP_ADMIN}.{index}"] = ap.get("admin", 1)
        cols[wh.BSN_AP_MODEL][f"{wh.BSN_AP_MODEL}.{index}"] = "AIR-AP-EXAMPLE"
        cols[wh.BSN_AP_SERIAL][f"{wh.BSN_AP_SERIAL}.{index}"] = f"SN{index.rsplit('.', 1)[-1]}"
        cols[wh.BSN_AP_LOCATION][f"{wh.BSN_AP_LOCATION}.{index}"] = "Floor 2"
        cols[wh.CLAP_JOIN_UPTIME][f"{wh.CLAP_JOIN_UPTIME}.{index}"] = 360000
        for slot, kind, channel, util, clients in ap.get("radios", []):
            radio = f"{index}.{slot}"
            cols[wh.BSN_IF_TYPE][f"{wh.BSN_IF_TYPE}.{radio}"] = kind
            cols[wh.BSN_IF_CHANNEL][f"{wh.BSN_IF_CHANNEL}.{radio}"] = channel
            cols[wh.BSN_LOAD_UTIL][f"{wh.BSN_LOAD_UTIL}.{radio}"] = util
            cols[wh.BSN_LOAD_CLIENTS][f"{wh.BSN_LOAD_CLIENTS}.{radio}"] = clients
        for slot, status in ap.get("radio_oper", {}).items():
            cols[wh.BSN_IF_OPER][f"{wh.BSN_IF_OPER}.{index}.{slot}"] = status
    return cols


def walker(cols: dict[str, dict[str, object]], *, cut: frozenset[str] = frozenset()):
    calls: list[str] = []

    async def walk_table(oid: str, cap: int = 5000) -> tuple[dict, bool]:
        calls.append(oid)
        return dict(cols.get(oid, {})), oid not in cut

    walk_table.calls = calls  # type: ignore[attr-defined]
    return walk_table


def by_index(cols: dict[str, dict[str, object]]) -> dict[str, dict[str, object] | None]:
    return {oid: wh.sh.rows_by_index(rows, oid) for oid, rows in cols.items()}


# ── Parsing ──────────────────────────────────────────────────────────────────


def test_parse_cisco_aireos():
    cols = cisco_walk(
        {
            AP1: {"name": "ap-lobby", "radios": [(0, 1, 6, 42, 7), (1, 2, 36, 81, 12)]},
            AP2: {"name": "ap-hall", "admin": 2},
            AP3: {"name": "ap-new", "oper": 3},
        }
    )
    aps = {a.name: a for a in wh.parse_cisco(by_index(cols))}
    lobby = aps["ap-lobby"]
    assert lobby.state == wh.UP and lobby.mac == "00:11:22:33:44:01" and lobby.key == "001122334401"
    assert lobby.clients == 19 and lobby.max_utilization == 81.0 and lobby.joined_seconds == 3600
    assert [(r["band"], r["channel"], r["utilization"]) for r in lobby.radios] == [
        ("2.4 GHz", 6, 42.0),
        ("5 GHz", 36, 81.0),
    ]
    assert lobby.model == "AIR-AP-EXAMPLE" and lobby.location == "Floor 2"
    assert aps["ap-hall"].state == wh.DISABLED
    assert aps["ap-new"].state == wh.JOINING and aps["ap-new"].clients is None


def test_parse_catalyst_9800_without_operation_status():
    """A 9800 lists joined APs only and may answer no bsnAPOperationStatus:
    a listed AP reads joined."""
    cols = cisco_walk({AP1: {"name": "ap-9800", "radios": [(0, 1, 11, 10, 2), (1, 2, 149, 20, 3)]}}, oper=False)
    (ap,) = wh.parse_cisco(by_index(cols))
    assert ap.state == wh.UP and ap.raw_status == "joined" and ap.clients == 5


def test_parse_cisco_reads_a_radio_that_is_off():
    """A radio turned off still has a channel and the load of its last
    reading: it is off, and its load does not count."""
    radios = [(0, 1, 6, 91, 0), (1, 2, 36, 20, 5)]
    cols = cisco_walk({AP1: {"name": "ap-a", "radios": radios, "radio_oper": {0: 1, 1: 2}}})
    (ap_a,) = wh.parse_cisco(by_index(cols))
    off, on = ap_a.radios
    assert (off["band"], off["enabled"], off["utilization"]) == ("2.4 GHz", False, None)
    assert (on["band"], on["enabled"], on["utilization"]) == ("5 GHz", True, 20.0)
    assert ap_a.max_utilization == 20.0 and ap_a.clients == 5
    # A controller that does not answer the status: not known, as read.
    (ap_a,) = wh.parse_cisco(by_index(cisco_walk({AP1: {"name": "ap-a", "radios": radios}})))
    assert [r["enabled"] for r in ap_a.radios] == [None, None] and ap_a.max_utilization == 91.0
    assert wh.BSN_IF_OPER in wh.CISCO_TABLES.optional


def test_parse_aruba_radio_on_no_channel_is_off():
    base, radio = wh.ARUBA_AP, wh.ARUBA_RADIO
    cols = {
        wh.ARUBA_AP_NAME: {f"{base}.3.{AP1}": "ap-east"},
        wh.ARUBA_AP_STATUS: {f"{base}.19.{AP1}": 1},
        wh.ARUBA_RADIO_CHANNEL: {f"{radio}.3.{AP1}.1": 36, f"{radio}.3.{AP1}.2": 0},
        wh.ARUBA_RADIO_UTIL: {f"{radio}.6.{AP1}.1": 55, f"{radio}.6.{AP1}.2": 0},
        wh.ARUBA_RADIO_CLIENTS: {f"{radio}.7.{AP1}.1": 9, f"{radio}.7.{AP1}.2": 0},
    }
    (ap_east,) = wh.parse_aruba(by_index(cols))
    assert [(r["band"], r["channel"], r["utilization"], r["enabled"]) for r in ap_east.radios] == [
        ("5 GHz", 36, 55.0, None),
        ("", None, None, False),
    ]


def test_parse_aruba():
    base, radio = wh.ARUBA_AP, wh.ARUBA_RADIO
    cols = {
        wh.ARUBA_AP_NAME: {f"{base}.3.{AP1}": "ap-east", f"{base}.3.{AP2}": "ap-west"},
        wh.ARUBA_AP_STATUS: {f"{base}.19.{AP1}": 1, f"{base}.19.{AP2}": 2},
        wh.ARUBA_RADIO_CHANNEL: {f"{radio}.3.{AP1}.1": "36", f"{radio}.3.{AP1}.2": "11"},
        wh.ARUBA_RADIO_UTIL: {f"{radio}.6.{AP1}.1": 55, f"{radio}.6.{AP1}.2": 30},
        wh.ARUBA_RADIO_CLIENTS: {f"{radio}.7.{AP1}.1": 9, f"{radio}.7.{AP1}.2": 4},
    }
    aps = {a.name: a for a in wh.parse_aruba(by_index(cols))}
    assert aps["ap-east"].state == wh.UP and aps["ap-east"].clients == 13
    assert sorted(r["band"] for r in aps["ap-east"].radios) == ["2.4 GHz", "5 GHz"]
    assert aps["ap-west"].state == wh.DOWN


def test_parse_aruba_reads_the_band_from_the_radio_type():
    """A 6 GHz channel number is a 2.4 or 5 GHz one too, so the radio type
    names the band; the channel does for a type that names none."""
    base, radio = wh.ARUBA_AP, wh.ARUBA_RADIO
    # slot: (ArubaPhyType, channel)
    radios = {1: (1, 149), 2: (3, 6), 3: (6, 5), 4: (6, 37), 5: (4, 11), 6: (None, 36), 7: (6, 0)}
    cols = {
        wh.ARUBA_AP_NAME: {f"{base}.3.{AP1}": "ap-east"},
        wh.ARUBA_AP_STATUS: {f"{base}.19.{AP1}": 1},
        wh.ARUBA_RADIO_TYPE: {f"{radio}.2.{AP1}.{n}": kind for n, (kind, _) in radios.items() if kind},
        wh.ARUBA_RADIO_CHANNEL: {f"{radio}.3.{AP1}.{n}": channel for n, (_, channel) in radios.items()},
    }
    (ap_east,) = wh.parse_aruba(by_index(cols))
    assert [(r["slot"], r["band"], r["channel"]) for r in ap_east.radios] == [
        ("1", "5 GHz", 149),
        ("2", "2.4 GHz", 6),
        ("3", "6 GHz", 5),
        ("4", "6 GHz", 37),
        ("5", "2.4 GHz", 11),
        ("6", "5 GHz", 36),
        ("7", "6 GHz", None),
    ]
    assert ap_east.radios[6]["enabled"] is False
    assert wh.ARUBA_RADIO_TYPE in wh.ARUBA_TABLES.optional


def test_parse_ruckus_smartzone():
    """The AP index is the MAC as a string (its length, six octets); an AP
    without a status instance is offline; the radio index names the band."""
    ap, radio = wh.RUCKUS_AP, wh.RUCKUS_RADIO
    east, west = f"6.{AP1}", f"6.{AP2}"
    cols = {
        wh.RUCKUS_AP_NAME: {f"{ap}.28.{east}": "ap-east", f"{ap}.28.{west}": "ap-west"},
        wh.RUCKUS_AP_STATUS: {f"{ap}.30.{east}": 1},
        wh.RUCKUS_AP_CLIENTS: {f"{ap}.65.{east}": 9},
        wh.RUCKUS_AP_SERIAL: {f"{ap}.32.{east}": "EXAMPLE0001"},
        wh.RUCKUS_RADIO_CHANNEL: {f"{radio}.10.{east}.0": 6, f"{radio}.10.{east}.1": 36, f"{radio}.10.{east}.2": 37},
        wh.RUCKUS_RADIO_CLIENTS: {f"{radio}.41.{east}.0": 4, f"{radio}.41.{east}.1": 5},
    }
    aps = {a.name: a for a in wh.parse_ruckus(by_index(cols))}
    ap_east, ap_west = aps["ap-east"], aps["ap-west"]
    assert (ap_east.state, ap_east.raw_status, ap_east.clients) == (wh.UP, "online", 9)
    identity = (ap_east.key, ap_east.mac, ap_east.serial)
    assert identity == (mac_key(AP1), "00:11:22:33:44:01", "EXAMPLE0001")
    assert [(r["slot"], r["band"], r["channel"], r["clients"]) for r in ap_east.radios] == [
        ("0", "2.4 GHz", 6, 4),
        ("1", "5 GHz", 36, 5),
        ("2", "6 GHz", 37, None),
    ]
    # The guide gives the airtime objects no unit: no utilization is read.
    assert ap_east.max_utilization is None and not ap_east.utilization_read
    assert (ap_west.state, ap_west.raw_status, ap_west.radios) == (wh.DOWN, "offline", [])
    assert wh.RUCKUS_TABLES.key_of is not None and wh.RUCKUS_TABLES.key_of(east) == mac_key(AP1)
    # An index that is not a six-octet string is no AP.
    assert wh.ruckus_mac(AP1) == "" and wh.ruckus_mac(f"5.{AP1}") == ""


def test_parse_ruckus_without_any_status_reads_unknown_not_down():
    ap = wh.RUCKUS_AP
    cols = {wh.RUCKUS_AP_NAME: {f"{ap}.28.6.{AP1}": "ap-east"}, wh.RUCKUS_AP_STATUS: {}}
    (ap_east,) = wh.parse_ruckus(by_index(cols))
    assert ap_east.state == wh.UNKNOWN
    cols[wh.RUCKUS_AP_STATUS] = {f"{ap}.30.6.{AP1}": 3}
    (ap_east,) = wh.parse_ruckus(by_index(cols))
    assert (ap_east.state, ap_east.raw_status) == (wh.UNKNOWN, "state 3")


def test_parse_extreme_controller():
    """An AP is known by its serial number; its clients are the stations of
    every connection mode; a radio takes its channel from its interface row
    and its utilization from the row of its number in the AP."""
    ap = wh.EXTREME_AP
    mode_a, _b, _g, mode_n50, _n24, mode_ac = wh.EXTREME_STATIONS
    cols = {
        wh.EXTREME_AP_NAME: {f"{ap}.2.3": "ap-east", f"{ap}.2.4": "ap-west", f"{ap}.2.5": "ap-new"},
        wh.EXTREME_AP_SERIAL: {f"{ap}.4.3": "EXAMPLE0001", f"{ap}.4.4": "EXAMPLE0002"},
        wh.EXTREME_AP_STATE: {f"{ap}.22.3": 1, f"{ap}.22.4": 2, f"{ap}.22.5": 1},
        wh.EXTREME_AP_LOCATION: {f"{ap}.30.3": "Floor 2"},
        mode_a: {f"{mode_a}.3": 2},
        mode_n50: {f"{mode_n50}.3": 5},
        mode_ac: {f"{mode_ac}.3": 4},
        wh.EXTREME_RADIO_NUMBER: {
            f"{wh.EXTREME_RADIO_NUMBER}.3.102": 2,
            f"{wh.EXTREME_RADIO_NUMBER}.3.101": 1,
        },
        wh.EXTREME_RADIO_FREQUENCY: {
            f"{wh.EXTREME_RADIO_FREQUENCY}.3.101": 2,
            f"{wh.EXTREME_RADIO_FREQUENCY}.3.102": 1,
        },
        wh.EXTREME_RADIO_CHANNEL: {f"{wh.EXTREME_RADIO_CHANNEL}.101": 6, f"{wh.EXTREME_RADIO_CHANNEL}.102": 36},
        wh.EXTREME_RADIO_UTIL: {f"{wh.EXTREME_RADIO_UTIL}.3.1": 40, f"{wh.EXTREME_RADIO_UTIL}.3.2": 85},
    }
    aps = {a.name: a for a in wh.parse_extreme(by_index(cols))}
    # An AP without a serial number has no key: it is left out.
    assert sorted(aps) == ["ap-east", "ap-west"]
    ap_east, ap_west = aps["ap-east"], aps["ap-west"]
    identity = (ap_east.key, ap_east.serial, ap_east.mac, ap_east.location)
    assert identity == ("example0001", "EXAMPLE0001", "", "Floor 2")
    assert (ap_east.state, ap_east.raw_status, ap_east.clients) == (wh.UP, "active", 11)
    assert [(r["slot"], r["band"], r["channel"], r["utilization"]) for r in ap_east.radios] == [
        ("1", "2.4 GHz", 6, 40.0),
        ("2", "5 GHz", 36, 85.0),
    ]
    assert ap_east.max_utilization == 85.0 and ap_east.utilization_read
    assert (ap_west.state, ap_west.raw_status, ap_west.clients, ap_west.radios) == (wh.DOWN, "inactive", None, [])


def test_parse_unifi_access_point_as_the_one_ap_of_itself():
    vap = wh.UNIFI_VAP
    cols = {
        wh.UNIFI_MODEL: {f"{wh.UNIFI_MODEL}.0": "EXAMPLE-AP"},
        wh.UNIFI_RADIO_RADIO: {f"{wh.UNIFI_RADIO_RADIO}.1": "radio-a", f"{wh.UNIFI_RADIO_RADIO}.2": "radio-b"},
        wh.UNIFI_VAP_RADIO: {f"{vap}.9.1": "radio-a", f"{vap}.9.2": "radio-b", f"{vap}.9.3": "radio-b"},
        wh.UNIFI_VAP_CHANNEL: {f"{vap}.4.1": 6, f"{vap}.4.2": 36, f"{vap}.4.3": 36},
        wh.UNIFI_VAP_STATIONS: {f"{vap}.8.1": 7, f"{vap}.8.2": 12, f"{vap}.8.3": 20},
        # The third BSS is down: its stations are not counted.
        wh.UNIFI_VAP_UP: {f"{vap}.22.1": 1, f"{vap}.22.2": 1, f"{vap}.22.3": 2},
    }
    (itself,) = wh.parse_unifi(by_index(cols))
    identity = (itself.key, itself.name, itself.state, itself.model)
    assert identity == (wh.SELF_AP_KEY, "", wh.UP, "EXAMPLE-AP")
    assert itself.clients == 19
    assert [(r["slot"], r["band"], r["channel"], r["clients"]) for r in itself.radios] == [
        ("1", "2.4 GHz", 6, 7),
        ("2", "5 GHz", 36, 12),
    ]
    # The channel use objects have no unit in the module: never a utilization.
    assert itself.max_utilization is None and not itself.utilization_read
    assert wh.parse_unifi({}) == []


async def test_a_new_kind_is_asked_for_its_own_table_only():
    """A device type with tables of its own is asked for those alone; any
    other candidate is asked the Cisco table, then the Aruba one, as before."""
    for device_type, name_oid in (
        ("ruckus_smartzone", wh.RUCKUS_AP_NAME),
        ("extreme_wireless", wh.EXTREME_AP_NAME),
        ("ubiquiti_unifi_ap", wh.UNIFI_MODEL),
    ):
        empty = walker({})
        found = await wh.read_controller(empty, None, inventory=True, known=set(), device_type=device_type)
        assert found.vendor == "" and found.aps == []
        assert empty.calls == [name_oid]
        assert wh.is_candidate({"device_type": device_type, "device_category": ""}, None)
    # The vendor a host answered before is asked first, whatever its type now.
    stored = walker({})
    await wh.read_controller(stored, {"vendor": "cisco"}, inventory=True, known=set(), device_type="ruckus_smartzone")
    assert stored.calls == [wh.BSN_AP_NAME]


async def test_extreme_inventory_is_walked_at_every_read():
    """The row index does not give the AP's key (its serial number), so a
    new AP cannot be told from the index: the location is always walked."""
    ap = wh.EXTREME_AP
    cols = {
        wh.EXTREME_AP_NAME: {f"{ap}.2.3": "ap-east"},
        wh.EXTREME_AP_SERIAL: {f"{ap}.4.3": "EXAMPLE0001"},
        wh.EXTREME_AP_STATE: {f"{ap}.22.3": 1},
    }
    walk = walker(cols)
    found = await wh.read_vendor(wh.EXTREME_TABLES, walk, inventory=False, known={"example0001"})
    assert found.inventory and wh.EXTREME_AP_LOCATION in walk.calls
    # The serial number column cut short: nothing is known, so nothing is read.
    cut = await wh.read_vendor(
        wh.EXTREME_TABLES, walker(cols, cut=frozenset({wh.EXTREME_AP_SERIAL})), inventory=False, known=set()
    )
    assert cut.aps is None


async def test_read_vendor_stops_at_an_empty_name_column_and_skips_inventory():
    empty = walker({})
    found = await wh.read_controller(empty, None, inventory=True, known=set())
    assert found.vendor == "" and found.aps == []
    assert empty.calls == [wh.BSN_AP_NAME, wh.ARUBA_AP_NAME]

    cols = cisco_walk({AP1: {"name": "ap-a"}})
    walk = walker(cols)
    found = await wh.read_vendor(wh.CISCO_TABLES, walk, inventory=False, known={mac_key(AP1)})
    assert found.vendor == wh.VENDOR_CISCO and not found.inventory
    assert wh.BSN_AP_SERIAL not in walk.calls
    # A new AP brings the inventory columns.
    walk = walker(cols)
    found = await wh.read_vendor(wh.CISCO_TABLES, walk, inventory=False, known=set())
    assert found.inventory and wh.BSN_AP_SERIAL in walk.calls


async def test_a_required_column_cut_short_is_not_read():
    cols = cisco_walk({AP1: {"name": "ap-a"}})
    found = await wh.read_vendor(wh.CISCO_TABLES, walker(cols, cut=frozenset({wh.BSN_AP_OPER})), inventory=True)
    assert found.aps is None


# ── Rules ────────────────────────────────────────────────────────────────────

BASE = {"host_id": 7, "org_ref": None, "source": "snmp", "vendor": "cisco", "controller_name": "wlc-1"}


def ap(index: str, name: str, state: str = wh.UP, util: float | None = 10, clients: int = 3) -> wh.ApRead:
    radios = [{"slot": "1", "band": "5 GHz", "channel": 36, "utilization": util, "clients": clients}]
    return wh.ApRead(
        key=mac_key(index),
        name=name,
        state=state,
        raw_status=state,
        mac=wh.mac_of_index(index),
        clients=clients if state == wh.UP else None,
        radios=radios if state == wh.UP else [],
    )


def stored_from(plan: wh.Plan) -> list[dict]:
    """The plan's rows as the next read finds them stored."""
    rows = []
    for i, row in enumerate(plan.rows, start=1):
        rows.append({**row, "id": row.get("id") or i})
    return rows


def checks(rows: list[dict], settings: wh.Settings = SETTINGS) -> list[dict]:
    return wh.alert_checks(7, rows, "wlc-1", settings)


def test_ap_joined_then_gone_raises_one_alert_and_clears_on_return():
    first = wh.plan_read([], [ap(AP1, "ap-a"), ap(AP2, "ap-b")], SETTINGS, now=NOW, base=BASE)
    assert checks(first.rows) == []
    assert [t[2] for t in first.transitions] == [wh.UP, wh.UP]
    gone = wh.plan_read(stored_from(first), [ap(AP1, "ap-a")], SETTINGS, now=NOW, base=BASE)
    (check,) = checks(gone.rows)
    assert check["dedup_key"] == f"7:wireless_ap_down:{mac_key(AP2)}"
    assert "ap-b on wlc-1 is down (not joined (absent from the controller))" in check["message"]
    missing = next(r for r in gone.rows if r["name"] == "ap-b")
    assert missing["missing"] and missing["state"] == wh.DOWN
    back = wh.plan_read(stored_from(gone), [ap(AP1, "ap-a"), ap(AP2, "ap-b")], SETTINGS, now=NOW, base=BASE)
    assert checks(back.rows) == []
    res = {wh.RESULT_KEY: {"checks": checks(back.rows)}}
    open_keys = [check["dedup_key"], "7:wireless_ap_down:rule:4", "8:wireless_ap_down:x"]
    assert wh.cleared_keys(7, res, open_keys) == [check["dedup_key"]]


def test_an_ap_never_seen_joined_raises_nothing():
    plan = wh.plan_read([], [ap(AP1, "ap-a", state=wh.DOWN)], SETTINGS, now=NOW, base=BASE)
    assert checks(plan.rows) == []


def test_admin_disabled_ap_does_not_alert_and_clears():
    first = wh.plan_read([], [ap(AP1, "ap-a")], SETTINGS, now=NOW, base=BASE)
    down = wh.plan_read(stored_from(first), [ap(AP1, "ap-a", state=wh.DOWN)], SETTINGS, now=NOW, base=BASE)
    assert len(checks(down.rows)) == 1
    disabled = wh.plan_read(stored_from(down), [ap(AP1, "ap-a", state=wh.DISABLED)], SETTINGS, now=NOW, base=BASE)
    assert checks(disabled.rows) == []
    # A disabled AP that leaves the controller is forgotten.
    gone = wh.plan_read(stored_from(disabled), [], SETTINGS, now=NOW, base=BASE)
    assert gone.deletes == [1] and gone.rows == []


def test_mass_drop_raises_one_summary_alert():
    indexes = [f"0.17.34.51.68.{i}" for i in range(1, 9)]
    first = wh.plan_read([], [ap(i, f"ap-{n}") for n, i in enumerate(indexes)], SETTINGS, now=NOW, base=BASE)
    dropped = wh.plan_read(stored_from(first), [ap(indexes[0], "ap-0")], SETTINGS, now=NOW, base=BASE)
    (summary,) = checks(dropped.rows)
    assert summary["dedup_key"] == "7:wireless_ap_down:summary" and summary["severity"] == "critical"
    assert summary["message"] == "7 access points down on wlc-1: ap-1, ap-2, ap-3, ap-4, ap-5 and 2 more"
    # The APs stay under the summary while down; one coming back shrinks it.
    later = wh.plan_read(
        stored_from(dropped), [ap(indexes[0], "ap-0"), ap(indexes[1], "ap-1")], SETTINGS, now=NOW, base=BASE
    )
    (summary,) = checks(later.rows)
    assert summary["value"] == 6.0
    # Below the summary threshold: one alert per AP.
    few = wh.plan_read(
        stored_from(first), [ap(i, f"ap-{n}") for n, i in enumerate(indexes[:6])], SETTINGS, now=NOW, base=BASE
    )
    assert sorted(c["dedup_key"].rsplit(":", 1)[1] for c in checks(few.rows)) == sorted(mac_key(i) for i in indexes[6:])


def test_utilization_alerts_after_consecutive_reads_and_clears():
    rows: list[dict] = []
    keys = []
    for _ in range(3):
        plan = wh.plan_read(rows, [ap(AP1, "ap-a", util=91)], SETTINGS, now=NOW, base=BASE)
        rows = stored_from(plan)
        keys.append([c["dedup_key"] for c in checks(rows)])
    assert keys == [[], [], [f"7:wireless_channel_util:{mac_key(AP1)}"]]
    (check,) = checks(rows)
    assert check["value"] == 91.0 and "91% on 5 GHz channel 36" in check["message"]
    # A read without the radio load keeps the streak and the alert.
    unread = ap(AP1, "ap-a", util=None)
    unread.utilization_read = False
    plan = wh.plan_read(rows, [unread], SETTINGS, now=NOW, base=BASE)
    assert plan.rows[0]["alert_state"].get("util") and plan.rows[0]["util_streak"] == 3
    plan = wh.plan_read(rows, [ap(AP1, "ap-a", util=40)], SETTINGS, now=NOW, base=BASE)
    assert checks(stored_from(plan)) == [] and plan.rows[0]["util_streak"] == 0


def test_client_threshold_is_off_by_default():
    plan = wh.plan_read([], [ap(AP1, "ap-a", clients=60)], SETTINGS, now=NOW, base=BASE)
    assert checks(plan.rows) == []
    busy = wh.Settings(clients_threshold=50)
    plan = wh.plan_read([], [ap(AP1, "ap-a", clients=60)], busy, now=NOW, base=BASE)
    (check,) = checks(plan.rows, busy)
    assert check["metric"] == wh.METRIC_AP_CLIENTS and check["threshold"] == 50.0


def test_an_ap_absent_for_a_week_is_forgotten():
    first = wh.plan_read([], [ap(AP1, "ap-a")], SETTINGS, now=NOW - timedelta(days=8), base=BASE)
    plan = wh.plan_read(stored_from(first), [], SETTINGS, now=NOW, base=BASE)
    assert plan.deletes == [1]


def test_settings_are_sanitized():
    cfg = state._sanitize_monitoring_config(
        {"wireless_util_threshold": 500, "wireless_interval_seconds": 5, "wireless_down_summary_min": 1}
    )
    assert cfg["wireless_util_threshold"] == 100 and cfg["wireless_interval_seconds"] == 60
    assert cfg["wireless_down_summary_min"] == 2 and cfg["wireless_health_enabled"] is True
    assert wh.settings_from(cfg, state.MONITORING_DEFAULTS).util_threshold == 100


def test_cadence():
    host = {"id": 1, "device_type": "cisco_ios", "device_category": ""}
    assert not wh.is_candidate(host, None)
    assert wh.is_candidate({**host, "device_category": "wlc"}, None)
    assert wh.is_candidate({**host, "device_type": "cisco_xe"}, None)
    assert wh.is_due(host, None, SETTINGS, NOW)
    none = {"result": wh.RESULT_NONE, "attempted_at": (NOW - timedelta(hours=2)).isoformat()}
    assert not wh.is_due(host, none, SETTINGS, NOW)
    assert wh.is_due({**host, "device_category": "wlc"}, none, SETTINGS, NOW)
    ok = {"result": wh.RESULT_OK, "attempted_at": NOW.isoformat(), "read_at": (NOW - timedelta(minutes=10)).isoformat()}
    assert not wh.is_due(host, ok, SETTINGS, NOW)
    assert wh.is_due(host, ok, wh.Settings(interval_seconds=300), NOW)


# ── Stored reads ─────────────────────────────────────────────────────────────


async def _controller() -> dict:
    await db.init_db()
    group = await db.create_group("wl-site")
    host_id = await db.add_host(group, "wlc-1", "192.0.2.50")
    return {**(await db.get_host(host_id)), "device_type": "cisco_xe", "device_category": "wlc"}


async def _poll(host: dict, cols: dict) -> dict | None:
    # Every read is due: clear the stored read time.
    await db.save_wireless_controller(host["id"], read_at=None, attempted_at=None)
    return await wh.collect_in_poll(host, walker(cols))


async def test_poll_read_is_stored_and_the_memory_survives_a_restart(monkeypatch):
    host = await _controller()
    joined = cisco_walk(
        {AP1: {"name": "ap-a", "radios": [(1, 2, 36, 20, 5)]}, AP2: {"name": "ap-b", "radios": [(1, 2, 40, 30, 6)]}}
    )
    first = await _poll(host, joined)
    assert first is not None and first["checks"] == [] and first["metrics"][wh.METRIC_CLIENTS] == 11
    controller = await db.get_wireless_controller(host["id"])
    assert controller["result"] == wh.RESULT_OK and controller["aps_joined"] == 2 and controller["vendor"] == "cisco"
    rows = await db.list_wireless_aps(f"host:{host['id']}")
    assert [r["name"] for r in rows] == ["ap-a", "ap-b"] and rows[0]["serial"] == "SN1"
    # "Restart": nothing in process carries over; the AP rows are the memory.
    wh._APPLYING.clear()
    second = await _poll(host, cisco_walk({AP1: {"name": "ap-a"}}))
    assert [c["dedup_key"] for c in second["checks"]] == [f"{host['id']}:wireless_ap_down:{mac_key(AP2)}"]
    ap_b = next(r for r in await db.list_wireless_aps(f"host:{host['id']}") if r["name"] == "ap-b")
    history = await db.list_wireless_ap_transitions([ap_b["id"]], NOW - timedelta(days=400))
    assert [new for _at, new in history[ap_b["id"]]["changes"]] == [wh.UP, wh.DOWN]
    samples = await db.list_wireless_ap_samples(ap_b["id"], datetime.now(UTC) - timedelta(hours=1))
    assert samples[0]["clients"] == 6 and samples[0]["radios"][0]["channel"] == 40


async def test_unifi_access_point_is_stored_under_its_own_host_name():
    host = {**(await _controller()), "device_type": "ubiquiti_unifi_ap", "device_category": "wireless"}
    vap = wh.UNIFI_VAP
    cols = {
        wh.UNIFI_MODEL: {f"{wh.UNIFI_MODEL}.0": "EXAMPLE-AP"},
        wh.UNIFI_RADIO_RADIO: {f"{wh.UNIFI_RADIO_RADIO}.1": "radio-a"},
        wh.UNIFI_VAP_RADIO: {f"{vap}.9.1": "radio-a"},
        wh.UNIFI_VAP_CHANNEL: {f"{vap}.4.1": 6},
        wh.UNIFI_VAP_STATIONS: {f"{vap}.8.1": 7},
    }
    read = await _poll(host, cols)
    assert read is not None and read["checks"] == [] and read["vendor"] == wh.VENDOR_UBIQUITI
    assert read["metrics"][wh.METRIC_CLIENTS] == 7 and read["aps_joined"] == 1
    (row,) = await db.list_wireless_aps(f"host:{host['id']}")
    assert (row["ap_key"], row["name"], row["state"], row["model"]) == (wh.SELF_AP_KEY, "wlc-1", wh.UP, "EXAMPLE-AP")
    # The next read finds the same one AP, not a second one.
    wh._APPLYING.clear()
    assert await _poll(host, cols) is not None
    assert len(await db.list_wireless_aps(f"host:{host['id']}")) == 1


async def test_ruckus_controller_read_raises_and_clears_an_ap_down_alert():
    host = {**(await _controller()), "device_type": "ruckus_smartzone"}
    ap = wh.RUCKUS_AP
    east, west = f"6.{AP1}", f"6.{AP2}"
    names = {f"{ap}.28.{east}": "ap-east", f"{ap}.28.{west}": "ap-west"}
    both = {wh.RUCKUS_AP_NAME: names, wh.RUCKUS_AP_STATUS: {f"{ap}.30.{east}": 1, f"{ap}.30.{west}": 1}}
    first = await _poll(host, both)
    assert first is not None and first["checks"] == [] and first["vendor"] == wh.VENDOR_RUCKUS
    # The guide: an offline AP has no status instance.
    wh._APPLYING.clear()
    second = await _poll(host, {wh.RUCKUS_AP_NAME: names, wh.RUCKUS_AP_STATUS: {f"{ap}.30.{east}": 1}})
    assert [c["dedup_key"] for c in second["checks"]] == [f"{host['id']}:wireless_ap_down:{mac_key(AP2)}"]
    wh._APPLYING.clear()
    third = await _poll(host, both)
    assert third is not None and third["checks"] == []


async def test_a_host_without_the_tables_is_skipped_after_one_empty_answer():
    host = await _controller()
    walk = walker({})
    assert await wh.collect_in_poll(host, walk) is None
    assert (await db.get_wireless_controller(host["id"]))["result"] == wh.RESULT_NONE
    again = walker({})
    assert await wh.collect_in_poll(host, again) is None
    assert again.calls == []


async def test_read_off_resolves(monkeypatch):
    host = await _controller()
    monkeypatch.setitem(state.MONITORING_CONFIG, "wireless_health_enabled", False)
    res = {wh.RESULT_KEY: await wh.collect_in_poll(host, walker({}))}
    assert wh.cleared_keys(host["id"], res, [f"{host['id']}:wireless_channel_util:abc"]) == [
        f"{host['id']}:wireless_channel_util:abc"
    ]


async def test_poll_alerts_raise_and_resolve_through_the_poll(monkeypatch):
    from netcontrol.routes import monitoring

    host = await _controller()
    await _poll(host, cisco_walk({AP1: {"name": "ap-a"}, AP2: {"name": "ap-b"}}))
    res = monitoring_result(host["id"], await _poll(host, cisco_walk({AP1: {"name": "ap-a"}})))
    await monitoring._evaluate_alerts_for_poll(res, None, None, [])
    open_alerts = await db.get_monitoring_alerts(host_id=host["id"], acknowledged=False)
    assert [a["metric"] for a in open_alerts] == [wh.METRIC_AP_DOWN]
    assert monitoring._metric_value_from_poll(res, wh.METRIC_APS_DOWN) == 1.0
    res = monitoring_result(host["id"], await _poll(host, cisco_walk({AP1: {"name": "ap-a"}, AP2: {"name": "ap-b"}})))
    await monitoring._evaluate_alerts_for_poll(res, None, None, [])
    assert await db.get_monitoring_alerts(host_id=host["id"], acknowledged=False) == []


def monitoring_result(host_id: int, wireless: dict | None) -> dict:
    return {
        "host_id": host_id,
        "poll_status": "ok",
        "cpu_percent": None,
        "memory_percent": None,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        wh.RESULT_KEY: wireless,
    }


# ── Meraki ───────────────────────────────────────────────────────────────────


def meraki_raw(*, util: float = 35.0) -> dict:
    return {
        "devices": [
            {
                "serial": "Q2AA-AAAA-0001",
                "name": "mr-lobby",
                "mac": "02:00:00:00:00:01",
                "model": "MR46",
                "networkId": "N_1",
                "productType": "wireless",
            },
            {
                "serial": "Q2AA-AAAA-0002",
                "name": "mr-cafe",
                "mac": "02:00:00:00:00:02",
                "model": "MR36",
                "networkId": "N_1",
                "productType": "wireless",
            },
            {
                "serial": "Q2BB-BBBB-0001",
                "name": "ms-core",
                "model": "MS120-8",
                "networkId": "N_1",
                "productType": "switch",
            },
        ],
        "networks": [{"id": "N_1", "name": "Branch One"}],
        "org": {
            "device_statuses": [
                {"serial": "Q2AA-AAAA-0001", "status": "online"},
                {"serial": "Q2AA-AAAA-0002", "status": "offline"},
            ],
            # The overview rows as get_all returns them (its "items" unwrapped).
            meraki_wireless.CLIENTS_KEY: [
                {"network": {"id": "N_1"}, "serial": "Q2AA-AAAA-0001", "counts": {"byStatus": {"online": 14}}}
            ],
            meraki_wireless.UTILIZATION_KEY: [
                {
                    "serial": "Q2AA-AAAA-0001",
                    "mac": "02:00:00:00:00:01",
                    "network": {"id": "N_1"},
                    "byBand": [
                        {
                            "band": "2.4",
                            "wifi": {"percentage": 20.0},
                            "nonWifi": {"percentage": 3.0},
                            "total": {"percentage": 23.0},
                        },
                        {
                            "band": "5",
                            "wifi": {"percentage": util - 1},
                            "nonWifi": {"percentage": 1.0},
                            "total": {"percentage": util},
                        },
                    ],
                }
            ],
        },
    }


def test_meraki_section_from_the_organization_reads():
    section = meraki_wireless.access_points(meraki_raw())
    assert [a["name"] for a in section] == ["mr-cafe", "mr-lobby"]
    lobby = section[1]
    assert lobby["clients"] == 14 and lobby["status"] == "online" and lobby["network"] == "Branch One"
    assert [(b["label"], b["utilization"]) for b in lobby["bands"]] == [("2.4 GHz", 23.0), ("5 GHz", 35.0)]
    assert section[0]["clients"] == 0 and section[0]["status"] == "offline"
    assert meraki_wireless.access_points({"devices": [], "org": {}}) is None
    reads = {a.name: a for a in wh.meraki_reads(section)}
    assert reads["mr-lobby"].state == wh.UP and reads["mr-lobby"].max_utilization == 35.0
    assert reads["mr-cafe"].state == wh.DOWN


def test_meraki_radio_set_to_off_reads_off():
    """The utilization read lists the band of a radio a person set to Off
    like any other; the radio overrides say it is off."""
    raw = meraki_raw(util=35.0)
    raw["devices"][1]["serial"] = "q2aa-aaaa-0002"  # matched whatever the case
    raw["org"]["device_statuses"].append({"serial": "q2aa-aaaa-0002", "status": "online"})
    raw["org"][meraki_wireless.OVERRIDES_KEY] = [
        {"serial": "Q2AA-AAAA-0001", "radios": [{"enabled": False, "band": "5"}, {"enabled": True, "band": "2.4"}]},
        {"serial": "Q2AA-AAAA-0002", "radios": [{"enabled": False, "band": "2.4"}]},
    ]
    reads = {a.name: a for a in wh.meraki_reads(meraki_wireless.access_points(raw))}
    lobby = reads["mr-lobby"]
    assert [(r["band"], r["enabled"], r["utilization"]) for r in lobby.radios] == [
        ("2.4 GHz", None, 23.0),
        ("5 GHz", False, None),
    ]
    assert lobby.max_utilization == 23.0
    # A band the utilization read lacks is listed, off.
    assert [(r["band"], r["enabled"]) for r in reads["mr-cafe"].radios] == [("2.4 GHz", False)]


@pytest.mark.parametrize(
    ("profile", "off"),
    [
        # One band choice for the whole AP.
        ({"bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["5"]}}}, {"2.4", "6"}),
        ({"bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["2.4", "5", "6"]}}}, set()),
        ({"bandSelectionType": "ap", "apBandSettings": {"bandOperationMode": "5ghz"}}, {"2.4", "6"}),
        # "dual" is older than 6 GHz, and "multi" names no band: neither says one is off.
        ({"bandSelectionType": "ap", "apBandSettings": {"bandOperationMode": "dual"}}, set()),
        ({"bandSelectionType": "ap", "apBandSettings": {"bandOperationMode": "multi"}}, set()),
        ({"bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["disabled"]}}}, set()),
        # The choice of the other kind is not in use.
        (
            {"bandSelectionType": "ssid", "apBandSettings": {"bands": {"enabled": ["5"]}}, "perSsidSettings": {}},
            set(),
        ),
        # A choice per SSID: a band no enabled SSID (0 and 1) is on. SSID 2 is disabled.
        (
            {
                "bandSelectionType": "ssid",
                "perSsidSettings": {
                    "0": {"bands": {"enabled": ["5"]}},
                    "1": {"bands": {"enabled": ["5", "6"]}},
                    "2": {"bands": {"enabled": ["2.4"]}},
                },
            },
            {"2.4"},
        ),
        # An enabled SSID the profile does not list may be on any band.
        ({"bandSelectionType": "ssid", "perSsidSettings": {"0": {"bands": {"enabled": ["5"]}}}}, set()),
        # No radio transmits at all.
        ({"bandSelectionType": "ap", "transmission": {"enabled": False}}, {"2.4", "5", "6"}),
        (None, set()),
        ({"bandSelectionType": "ap", "apBandSettings": None}, set()),
    ],
)
def test_bands_an_rf_profile_turns_off(profile, off):
    ssids = [
        {"number": 0, "enabled": True},
        {"number": 1, "enabled": True},
        {"number": 2, "enabled": False},
    ]
    assert radios.rf_profile_bands_off(profile, ssids) == off


def test_rf_profile_without_the_ssids_or_an_enabled_one_turns_nothing_off():
    profile = {"bandSelectionType": "ssid", "perSsidSettings": {"0": {"bands": {"enabled": ["5"]}}}}
    assert radios.rf_profile_bands_off(profile, None) == set()
    assert radios.rf_profile_bands_off(profile, [{"number": 0, "enabled": False}]) == set()


def test_meraki_band_turned_off_by_the_rf_profile_reads_off():
    """The utilization read lists a band the RF profile of the AP turns off
    like any other. A band the read does not list is not added: the profile
    also leaves out the bands the AP has no radio for."""
    raw = meraki_raw(util=35.0)
    raw["org"]["device_statuses"][1]["status"] = "online"
    raw["org"][meraki_wireless.RF_ASSIGNMENTS_KEY] = [
        {"serial": "q2aa-aaaa-0001", "network": {"id": "N_1"}, "rfProfile": {"id": "501", "name": "5 GHz only"}},
        {"serial": "Q2AA-AAAA-0002", "network": {"id": "N_1"}, "rfProfile": {"id": "999", "name": "Basic"}},
    ]
    raw["networks_detail"] = {
        "N_1": {
            meraki_wireless.RF_PROFILES_KEY: [
                {"id": "501", "bandSelectionType": "ap", "apBandSettings": {"bands": {"enabled": ["5"]}}},
            ]
        }
    }
    reads = {a.name: a for a in wh.meraki_reads(meraki_wireless.access_points(raw))}
    assert [(r["band"], r["enabled"], r["utilization"]) for r in reads["mr-lobby"].radios] == [
        ("2.4 GHz", False, None),
        ("5 GHz", None, 35.0),
    ]
    # Its profile is not among those read (a built-in one): nothing is known to be off.
    assert reads["mr-cafe"].radios == []
    # Over a band a person set to Off on the AP, which is listed either way.
    raw["org"][meraki_wireless.OVERRIDES_KEY] = [
        {"serial": "Q2AA-AAAA-0001", "radios": [{"enabled": False, "band": "5"}]},
    ]
    (lobby,) = [a for a in wh.meraki_reads(meraki_wireless.access_points(raw)) if a.name == "mr-lobby"]
    assert [r["enabled"] for r in lobby.radios] == [False, False] and lobby.max_utilization is None


async def test_meraki_collection_reads_the_rf_profiles_of_the_networks_that_use_them():
    calls: list[str] = []

    def network(n: int) -> dict:
        return {"id": f"N_{n}", "name": f"Branch {n}", "productTypes": ["wireless"]}

    payloads = {
        "organizations/1": {"id": "1", "name": "Example Org"},
        "organizations/1/networks": [network(1), network(2)],
        "organizations/1/devices": [
            {"serial": f"Q2AA-AAAA-000{n}", "model": "MR46", "networkId": f"N_{n}", "productType": "wireless"}
            for n in (1, 2)
        ],
        "organizations/1/wireless/rfProfiles/assignments/byDevice": {
            "items": [
                {"serial": "Q2AA-AAAA-0001", "network": {"id": "N_1"}, "rfProfile": {"id": "501", "name": "Floor"}},
                {"serial": "Q2AA-AAAA-0002", "network": {"id": "N_2"}, "rfProfile": {"id": None, "name": None}},
            ]
        },
        "networks/N_1/wireless/rfProfiles": [{"id": "501", "bandSelectionType": "ap"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        calls.append(path)
        if path == "networks/N_1/wireless/rfProfiles":
            # A network bound to a template may use a profile of the template.
            assert request.url.params["includeTemplateProfiles"] == "true"
        if path in payloads:
            return httpx.Response(200, json=payloads[path])
        return httpx.Response(404, json={"errors": ["n/a"]})

    def client() -> MerakiClient:
        return MerakiClient("test-key", transport=httpx.MockTransport(handler), requests_per_second=10, max_retries=0)

    async with client() as meraki:
        raw = await collect_organization(meraki, "1")
    assert raw["networks_detail"]["N_1"][meraki_wireless.RF_PROFILES_KEY][0]["id"] == "501"
    assert "networks/N_2/wireless/rfProfiles" not in calls

    # With the Wireless option off, neither read.
    calls.clear()
    async with client() as meraki:
        await collect_organization(meraki, "1", {"include_wireless": False})
    assert not [c for c in calls if "rfProfiles" in c]


def test_meraki_radio_that_is_down_reads_off():
    """The utilization read lists the band of a radio that is down like any
    other; the radio status says it is. A status that could not be
    determined, or a second radio that is up on the band, is not off."""
    raw = meraki_raw(util=35.0)
    raw["org"]["device_statuses"][1]["status"] = "online"
    raw["org"][meraki_wireless.RADIO_STATUSES_KEY] = [
        {
            "serial": "q2aa-aaaa-0001",
            "radios": [{"band": "2.4", "status": "UP"}, {"band": "5", "status": "DOWN_ADMIN"}],
        },
        {
            "serial": "Q2AA-AAAA-0002",
            "radios": [
                {"band": "2.4", "status": "NO_SSID"},
                {"band": "5", "status": "DOWN_AUTO"},
                {"band": "5", "status": "UP"},
                {"band": "6", "status": None},
            ],
        },
    ]
    reads = {a.name: a for a in wh.meraki_reads(meraki_wireless.access_points(raw))}
    assert [(r["band"], r["enabled"], r["utilization"]) for r in reads["mr-lobby"].radios] == [
        ("2.4 GHz", None, 23.0),
        ("5 GHz", False, None),
    ]
    assert reads["mr-lobby"].max_utilization == 23.0
    # The radio is there, so the band is listed though the utilization read lacks it.
    assert [(r["band"], r["enabled"]) for r in reads["mr-cafe"].radios] == [("2.4 GHz", False)]


@pytest.mark.parametrize(("refusal", "recorded"), [(403, []), (404, []), (500, [500])])
async def test_meraki_collection_without_the_beta_radio_status(refusal, recorded):
    """The radio status is an early-access read: an organization that may
    not use it must not get a collection warning each time."""
    path = "organizations/1/wireless/radio/statuses/byDevice"
    payloads = {
        "organizations/1": {"id": "1", "name": "Example Org"},
        "organizations/1/networks": [{"id": "N_1", "name": "Branch 1", "productTypes": ["wireless"]}],
        "organizations/1/devices": [
            {"serial": "Q2AA-AAAA-0001", "model": "MR46", "networkId": "N_1", "productType": "wireless"}
        ],
    }
    status = refusal

    def handler(request: httpx.Request) -> httpx.Response:
        called = request.url.path.removeprefix("/api/v1/")
        if called == path:
            calls.append(called)
            if status != 200:
                return httpx.Response(status, json={"errors": ["refused"]})
            return httpx.Response(200, json={"items": [{"serial": "Q2AA-AAAA-0001", "radios": []}]})
        if called in payloads:
            return httpx.Response(200, json=payloads[called])
        return httpx.Response(404, json={"errors": ["n/a"]})

    async def collect(**options) -> dict:
        async with MerakiClient(
            "test-key", transport=httpx.MockTransport(handler), requests_per_second=10, max_retries=0
        ) as meraki:
            return await collect_organization(meraki, "1", options)

    calls: list[str] = []
    raw = await collect()
    assert len(calls) == 1 and meraki_wireless.RADIO_STATUSES_KEY not in raw["org"]
    assert [e["status"] for e in raw["errors"] if e["path"] == path] == recorded
    status = 200
    raw = await collect()
    assert raw["org"][meraki_wireless.RADIO_STATUSES_KEY] == [{"serial": "Q2AA-AAAA-0001", "radios": []}]
    # With the Wireless option off it is not read.
    calls.clear()
    await collect(include_wireless=False)
    assert calls == []


async def test_meraki_collection_reads_the_signal_by_client_and_joins_it():
    """The signal quality read is early access (a refusal is no warning) and
    its rows join the client list by network and MAC."""
    path = "organizations/1/wireless/devices/signalQuality/byClient"
    payloads = {
        "organizations/1": {"id": "1", "name": "Example Org"},
        "organizations/1/networks": [{"id": "N_1", "name": "Branch 1", "productTypes": ["wireless"]}],
        "organizations/1/devices": [
            {"serial": "Q2AA-AAAA-0001", "model": "MR46", "networkId": "N_1", "productType": "wireless"}
        ],
        "networks/N_1/clients": [
            {"mac": "aa:bb:cc:00:03:01", "ssid": "Staff", "description": "with"},
            {"mac": "aa:bb:cc:00:03:02", "ssid": "Staff", "description": "without"},
        ],
    }
    refused = False
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called = request.url.path.removeprefix("/api/v1/")
        if called == path:
            seen.append(dict(request.url.params))
            if refused:
                return httpx.Response(403, json={"errors": ["refused"]})
            row = {"client": {"id": "k", "mac": "AA:BB:CC:00:03:01"}, "network": {"id": "N_1"}, "rssi": -58, "snr": 35}
            return httpx.Response(200, json={"items": [row]})
        if called in payloads:
            return httpx.Response(200, json=payloads[called])
        return httpx.Response(404, json={"errors": ["n/a"]})

    async def collect() -> dict:
        async with MerakiClient(
            "test-key", transport=httpx.MockTransport(handler), requests_per_second=10, max_retries=0
        ) as meraki:
            return await collect_organization(meraki, "1", {})

    from netcontrol.integrations.meraki.clients import client_records

    raw = await collect()
    assert seen[0]["timespan"] == "3600"
    assert {r["description"]: r["signal_dbm"] for r in client_records(raw)} == {"with": -58, "without": None}
    refused = True
    raw = await collect()
    assert meraki_wireless.SIGNAL_KEY not in raw["org"]
    assert not [e for e in raw["errors"] if e["path"] == path]
    assert {r["signal_dbm"] for r in client_records(raw)} == {None}


def test_meraki_sample_radios_are_off_in_the_planner_and_in_wireless_alike():
    raw = build_sample_raw(16)
    section = {a["serial"]: a for a in meraki_wireless.access_points(raw)}
    compared = 0
    for network in raw["networks"]:
        planner = floor_plans.network_data(build_sample_floor_plan_raw(network["id"]), network["id"])
        for serial, read in planner["radios"].items():
            on = {r["band"]: r["enabled"] for r in read}
            for band in section[serial]["bands"]:
                assert (band["enabled"] is False) == (on[band["band"]] is False), (serial, band["band"])
                compared += 1
    assert compared


def test_meraki_sample_has_a_band_turned_off_by_its_rf_profile():
    section = {a["serial"]: a for a in meraki_wireless.access_points(build_sample_raw())}
    bands = {serial: {b["band"]: b["enabled"] for b in ap["bands"]} for serial, ap in section.items()}
    assert bands[SAMPLE_RF_PROFILE_AP] == {"2.4": False, "5": None}
    # The radio a person set to Off, one its status says is down, and an AP with neither.
    assert bands["Q2AP-0000-0002"] == {"2.4": False, "5": None}
    assert bands["Q2AP-0000-0003"] == {"2.4": None, "5": False}
    assert bands["Q2AP-0000-0001"] == {"2.4": None, "5": None}
    assert section["Q2AP-0000-0001"]["clients"] > 0
    # None of the demo radios is busy enough for a utilization alert.
    assert max(b["utilization"] or 0 for ap in section.values() for b in ap["bands"]) < wh.Settings().util_threshold


async def test_meraki_snapshot_is_recorded_and_alerts_on_change(monkeypatch):
    await db.init_db()
    delivered: list[dict] = []

    async def fake_deliver(**kwargs):
        delivered.append(kwargs)
        return "notification"

    import netcontrol.routes.topology_availability as ta

    monkeypatch.setattr(ta, "deliver_alert", fake_deliver)
    monkeypatch.setitem(state.MONITORING_CONFIG, "wireless_util_consecutive", 2)
    hot = {"org": {"name": "Example Org"}, "wireless": meraki_wireless.access_points(meraki_raw(util=90.0))}
    for _ in range(3):
        await wh.record_meraki_snapshot(41, hot)
    assert [d["metric"] for d in delivered] == [wh.METRIC_CHANNEL_UTIL]
    assert delivered[0]["dedup_key"] == "wireless:meraki:41:wireless_channel_util:Q2AA-AAAA-0001"
    rows = await db.list_wireless_aps("meraki:41")
    assert {r["name"]: r["state"] for r in rows} == {"mr-cafe": wh.DOWN, "mr-lobby": wh.UP}
    assert rows[0]["host_id"] is None and rows[0]["controller_name"] == "Example Org"
    # A snapshot without the section leaves the APs alone.
    assert await wh.record_meraki_snapshot(41, {"org": {}}) == {"aps": 0}


# ── API ──────────────────────────────────────────────────────────────────────

API = "/api/monitoring/wireless"


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _group(admin, name: str) -> int:
    resp = admin.post("/api/inventory", json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _host(admin, group_id: int, name: str, ip: str) -> int:
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": ip})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _seed(admin, scope: str, host_id: int | None, org_ref: int | None, name: str) -> None:
    row = {
        "ap_key": name,
        "host_id": host_id,
        "org_ref": org_ref,
        "source": "snmp" if host_id else "meraki",
        "vendor": "cisco" if host_id else "meraki",
        "name": name,
        "state": wh.UP,
        "ever_up": True,
        "clients": 4,
        "radios": [{"slot": "1", "band": "5 GHz", "channel": 36, "utilization": 12.0, "clients": 4}],
        "max_utilization": 12.0,
        "alert_state": {},
        "controller_name": "Example Org",
    }
    # Joined five minutes ago: the uptime window has up time in it.
    now = datetime.now(UTC) - timedelta(minutes=5)

    async def store() -> None:
        await db.apply_wireless_read(scope, [row], [], [(name, "unknown", "up")], now=now, samples=[name])
        if host_id:
            await db.save_wireless_controller(host_id, vendor="cisco", result="ok", read_at=now)

    admin.raw.portal.call(store)


def test_api_lists_history_scope_and_forget(admin):
    a, b = _group(admin, "wl-a"), _group(admin, "wl-b")
    wlc_a, wlc_b = _host(admin, a, "wlc-a", "192.0.2.61"), _host(admin, b, "wlc-b", "198.51.100.62")
    _seed(admin, f"host:{wlc_a}", wlc_a, None, "ap-on-a")
    _seed(admin, f"host:{wlc_b}", wlc_b, None, "ap-on-b")
    _seed(admin, "meraki:5", None, 5, "mr-cloud")

    body = admin.get(API).json()
    assert sorted(a["name"] for a in body["access_points"]) == ["ap-on-a", "ap-on-b", "mr-cloud"]
    controllers = {c["name"]: c for c in body["controllers"]}
    assert controllers["wlc-a"]["aps_joined"] == 1 and controllers["Example Org"]["source"] == "meraki"
    assert body["settings"]["util_threshold"] == 80

    ids = {ap["name"]: ap["id"] for ap in body["access_points"]}
    history = admin.get(f"{API}/access-points/{ids['ap-on-a']}/history").json()
    assert history["samples"][0]["clients"] == 4 and history["uptime_pct"] == 100.0
    assert admin.get(f"{API}/hosts/{wlc_a}/access-points").json()["access_points"][0]["name"] == "ap-on-a"

    scoped = user_client(admin, "wl-scoped", features=["monitoring", "monitoring.write"], read_groups=[a])
    seen = scoped.get(API).json()
    assert [ap["name"] for ap in seen["access_points"]] == ["ap-on-a"]
    assert [c["name"] for c in seen["controllers"]] == ["wlc-a"]
    assert scoped.get(f"{API}/access-points/{ids['ap-on-b']}/history").status_code == 404
    assert scoped.get(f"{API}/access-points/{ids['mr-cloud']}/history").status_code == 404
    assert scoped.get(f"{API}/hosts/{wlc_b}/access-points").status_code == 404
    assert scoped.delete(f"{API}/access-points/{ids['ap-on-b']}").status_code == 404

    reader = user_client(admin, "wl-reader", features=["monitoring"])
    assert reader.get(API).status_code == 200
    assert reader.delete(f"{API}/access-points/{ids['ap-on-a']}").status_code == 403
    outsider = user_client(admin, "wl-outsider", features=["inventory"])
    assert outsider.get(API).status_code == 403

    assert admin.delete(f"{API}/access-points/{ids['ap-on-a']}").json() == {"ok": True}
    assert admin.get(f"{API}/access-points/{ids['ap-on-a']}/history").status_code == 404


def test_client_search_resolves_the_ap_and_hides_clients_from_a_scoped_caller(admin):
    group = _group(admin, "wl-clients")
    _host(admin, group, "wlc-clients", "192.0.2.71")

    def meraki_client(mac: str, ssid: str, serial: str, name: str) -> dict:
        return {
            "network_id": "N1", "network_name": "Branch", "mac_address": mac, "ip_address": "192.0.2.80",
            "ip6_address": "", "vlan": 10, "device_serial": serial, "device_name": "", "port_name": "",
            "description": name, "manufacturer": "", "ssid": ssid, "status": "Online",
            "first_seen": "2026-01-01 00:00:00", "last_seen": "2026-01-02 00:00:00",
        }  # fmt: skip

    async def store() -> int:
        org = await db.create_meraki_org(name="Clients Org")
        row = {
            "ap_key": "mr-lobby", "host_id": None, "org_ref": org["id"], "source": "meraki", "vendor": "meraki",
            "name": "mr-lobby", "serial": "Q2AA-AAAA-0001", "state": wh.UP, "ever_up": True, "clients": 1,
            "radios": [], "alert_state": {}, "controller_name": "Clients Org",
        }  # fmt: skip
        await db.apply_wireless_read(
            f"meraki:{org['id']}", [row], [], [("mr-lobby", "unknown", "up")], now=datetime.now(UTC)
        )
        await db.upsert_meraki_clients(
            org["id"],
            [
                meraki_client("aa:bb:cc:00:00:01", "Staff", "Q2AA-AAAA-0001", "alice-laptop"),
                meraki_client("aa:bb:cc:00:00:02", "", "Q2AA-AAAA-0002", "wired-printer"),
            ],
        )
        return int(org["id"])

    org_ref = admin.raw.portal.call(store)
    found = admin.get(f"{API}/clients", params={"query": "alice"}).json()
    assert found["total"] == 1
    (client,) = found["clients"]
    assert client["mac_address"] == "aa:bb:cc:00:00:01" and client["ssid"] == "Staff"
    assert client["ap_name"] == "mr-lobby" and client["ap_id"] and client["ap_state"] == wh.UP
    assert client["org_ref"] == org_ref and client["signal_dbm"] is None and client["wired"] is None
    # A wired client is not a wireless one; the AP's MAC format does not matter.
    assert admin.get(f"{API}/clients", params={"query": "AABB.CC00.0001"}).json()["total"] == 1
    assert admin.get(f"{API}/clients", params={"query": "printer"}).json()["total"] == 0

    scoped = user_client(admin, "wl-clients-scoped", features=["monitoring"], read_groups=[group])
    assert scoped.get(f"{API}/clients").json()["clients"] == []
    outsider = user_client(admin, "wl-clients-outsider", features=["inventory"])
    assert outsider.get(f"{API}/clients").status_code == 403


def test_client_search_joins_the_wired_port_from_mac_tracking(admin):
    group, other = _group(admin, "wl-wired"), _group(admin, "wl-wired-other")
    switch = _host(admin, group, "acc-sw-wired", "192.0.2.72")
    known, unknown = "aa:bb:cc:00:01:01", "aa:bb:cc:00:01:02"

    def meraki_client(mac: str, name: str) -> dict:
        return {
            "network_id": "N1", "network_name": "Branch", "mac_address": mac, "ip_address": "192.0.2.81",
            "ip6_address": "", "vlan": 10, "device_serial": "Q2AA-AAAA-0009", "device_name": "", "port_name": "",
            "description": name, "manufacturer": "", "ssid": "Staff", "status": "Online",
            "first_seen": "2026-01-01 00:00:00", "last_seen": "2026-01-02 00:00:00",
        }  # fmt: skip

    async def store() -> None:
        org = await db.create_meraki_org(name="Wired Org")
        await db.upsert_meraki_clients(
            org["id"], [meraki_client(known, "wired-known"), meraki_client(unknown, "wired-unknown")]
        )
        seen = {
            "mac": known,
            "vlan": 10,
            "port_name": "Gi1/0/7",
            "port_index": 7,
            "entry_type": "dynamic",
            "is_uplink": False,
        }
        await db.record_mac_sightings_batch(switch, [seen])

    admin.raw.portal.call(store)
    clients = {c["name"]: c for c in admin.get(f"{API}/clients").json()["clients"]}
    wired = clients["wired-known"]["wired"]
    assert (wired["host_id"], wired["hostname"], wired["port_name"], wired["vlan"]) == (
        switch,
        "acc-sw-wired",
        "Gi1/0/7",
        10,
    )
    assert clients["wired-unknown"]["wired"] is None

    # A switch outside the caller's groups is no port to show.
    async def lookup(groups: set[int]) -> dict:
        return await db.get_mac_endpoint_locations([known], group_ids=groups)

    assert admin.raw.portal.call(lookup, {other}) == {}
    assert known in admin.raw.portal.call(lookup, {group})


def test_client_signal_is_the_vendor_reading_and_unknown_when_missing(admin):
    from netcontrol.integrations.meraki.clients import client_records

    def client(mac: str, name: str) -> dict:
        return {"mac": mac, "ssid": "Staff", "description": name}

    # The client list has no signal; the organization's signalQuality/byClient
    # read (paged, rows under ``items``) does.
    def reading(mac: str, rssi: object, network: str = "N1") -> dict:
        return {
            "client": {"id": "k1", "mac": mac},
            "network": {"id": network, "name": "Branch"},
            "rssi": rssi,
            "snr": 30,
        }

    raw = {
        "networks": [{"id": "N1", "name": "Branch"}, {"id": "N2", "name": "Other"}],
        "devices": [],
        "org": {
            meraki_wireless.SIGNAL_KEY: [
                {
                    "items": [
                        reading("AA:BB:CC:00:02:01", -61),
                        reading("aa:bb:cc:00:02:03", 0),
                        reading("aa:bb:cc:00:02:05", "n/a"),
                        reading("aa:bb:cc:00:02:06", -55, network="N2"),
                    ]
                },
                reading("aa:bb:cc:00:02:04", -70.4),
            ]
        },
        "networks_detail": {
            "N1": {
                "clients": [
                    client("aa:bb:cc:00:02:01", "sig-with"),
                    client("aa:bb:cc:00:02:02", "sig-without"),
                    client("aa:bb:cc:00:02:03", "sig-zero"),
                    client("aa:bb:cc:00:02:04", "sig-float"),
                    client("aa:bb:cc:00:02:05", "sig-junk"),
                    client("aa:bb:cc:00:02:06", "sig-other-network"),
                ]
            }
        },
    }  # fmt: skip
    records = {r["description"]: r["signal_dbm"] for r in client_records(raw)}
    assert records == {
        "sig-with": -61,
        "sig-without": None,
        "sig-zero": None,
        "sig-float": -70,
        "sig-junk": None,
        "sig-other-network": None,
    }
    # No signal read at all (not wireless, or the beta read refused): all unknown.
    no_read = {**raw, "org": {}}
    assert {r["signal_dbm"] for r in client_records(no_read)} == {None}

    async def store(rows: list[dict]) -> int:
        org = await db.create_meraki_org(name="Signal Org")
        await db.upsert_meraki_clients(org["id"], rows)
        return int(org["id"])

    admin.raw.portal.call(store, client_records(raw))
    found = {c["name"]: c for c in admin.get(f"{API}/clients").json()["clients"]}
    assert found["sig-with"]["signal_dbm"] == -61
    assert found["sig-without"]["signal_dbm"] is None and found["sig-zero"]["signal_dbm"] is None

    # A later collection without a reading clears it: never a stale signal.
    later = [dict(r, signal_dbm=None) for r in client_records(raw) if r["description"] == "sig-with"]
    org_ref = found["sig-with"]["org_ref"]
    admin.raw.portal.call(db.upsert_meraki_clients, org_ref, later)
    again = {c["name"]: c for c in admin.get(f"{API}/clients").json()["clients"]}
    assert again["sig-with"]["signal_dbm"] is None


@pytest.mark.parametrize("status", [200, 403, 404])
async def test_meraki_collection_reads_failed_connections_per_client(status):
    """A read that answered gives every client of the network counts (zeros
    included); a refused or absent one leaves them unknown."""
    from netcontrol.integrations.meraki.clients import client_records

    path = "networks/N_1/wireless/failedConnections"
    payloads = {
        "organizations/1": {"id": "1", "name": "Example Org"},
        "organizations/1/networks": [{"id": "N_1", "name": "Branch 1", "productTypes": ["wireless"]}],
        "organizations/1/devices": [
            {"serial": "Q2AA-AAAA-0001", "model": "MR46", "networkId": "N_1", "productType": "wireless"}
        ],
        "networks/N_1/clients": [
            {"mac": "aa:bb:cc:00:04:01", "ssid": "Staff", "description": "failing"},
            {"mac": "aa:bb:cc:00:04:02", "ssid": "Staff", "description": "clean"},
        ],
    }
    seen: list[dict] = []

    def failure(step: str, kind: str, minute: int) -> dict:
        return {
            "ssidNumber": 0, "vlan": 10, "clientMac": "AA:BB:CC:00:04:01", "serial": "Q2AA-AAAA-0001",
            "failureStep": step, "type": kind, "ts": f"2026-03-04T03:{minute:02d}:00Z",
        }  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        called = request.url.path.removeprefix("/api/v1/")
        if called == path:
            seen.append(dict(request.url.params))
            if status != 200:
                return httpx.Response(status, json={"errors": ["refused"]})
            rows = [
                failure("assoc", "association rejected", 1),
                failure("auth", "802.1X auth fail", 9),
                failure("auth", "802.1X auth fail", 2),
                failure("dhcp", "no DHCP response", 3),
                failure("dns", "no DNS response", 30),
                {"failureStep": "auth"},
            ]
            return httpx.Response(200, json=rows)
        if called in payloads:
            return httpx.Response(200, json=payloads[called])
        return httpx.Response(404, json={"errors": ["n/a"]})

    async def collect(**options) -> dict:
        async with MerakiClient(
            "test-key", transport=httpx.MockTransport(handler), requests_per_second=10, max_retries=0
        ) as meraki:
            return await collect_organization(meraki, "1", options)

    found = {r["description"]: r["onboarding_failures"] for r in client_records(await collect())}
    assert seen == [{"timespan": "86400"}]
    if status != 200:
        assert found == {"failing": None, "clean": None}
        return
    failing = found["failing"]
    assert (failing["association"], failing["authentication"], failing["dhcp"]) == (1, 2, 1)
    assert failing["last"] == {"step": "authentication", "type": "802.1X auth fail", "at": "2026-03-04 03:09:00"}
    assert failing["window_hours"] == 24 and failing["read_at"]
    clean = found["clean"]
    assert (clean["association"], clean["authentication"], clean["dhcp"], clean["last"]) == (0, 0, 0, None)
    # Not read with either option off.
    for option in ("include_wireless", "include_clients"):
        seen.clear()
        await collect(**{option: False})
        assert seen == []


def test_client_search_gives_failures_from_the_sample_and_unknown_is_not_zero(admin):
    from netcontrol.integrations.meraki.clients import client_records
    from netcontrol.integrations.meraki.sample import build_sample_raw

    raw = build_sample_raw(branches=1)
    records = [r for r in client_records(raw) if r["ssid"]]
    first = records[0]["network_id"]

    async def store(rows: list[dict]) -> None:
        if not org:
            org.append((await db.create_meraki_org(name="Failures Org"))["id"])
        await db.upsert_meraki_clients(org[0], rows)

    org: list[int] = []

    def search() -> dict[str, dict | None]:
        clients = admin.get(f"{API}/clients", params={"limit": 2000}).json()["clients"]
        return {c["name"]: c["failures"] for c in clients if c["org_ref"] == org[0]}

    admin.raw.portal.call(store, records)
    found = search()
    failed = found["guest-0-1"]
    assert (failed["association"], failed["authentication"], failed["dhcp"]) == (0, 1, 1)
    clean = found["guest-1-1"]
    assert (clean["association"], clean["authentication"], clean["dhcp"]) == (0, 0, 0)

    # A collection that did not read one network's failures: unknown there,
    # not zero, and the earlier counts are not left behind.
    del raw["networks_detail"][first][meraki_wireless.FAILURES_KEY]
    admin.raw.portal.call(store, [r for r in client_records(raw) if r["ssid"]])
    again = search()
    assert again["guest-0-1"] is None
    assert again["guest-1-1"]["dhcp"] == 0
