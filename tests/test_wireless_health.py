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

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import wireless_health as wh
from netcontrol.integrations.meraki import wireless as meraki_wireless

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
