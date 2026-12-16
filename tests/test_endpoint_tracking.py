"""Endpoint tracking (netcontrol/endpoint_tracking.py,
netcontrol/endpoint_watch.py, netcontrol/routes/endpoint_tracking.py,
routes/db/endpoint_tracking.py).

* pure      - the access port among many, appeared / moved, rule scopes, port
              names and port status
* watch     - a watched address alerts when it appears or moves, not over an
              uplink, an idle hour or a VLAN change
* new       - an address never seen before alerts once where a rule looks; a
              first read is a starting point
* schedule  - its own interval, one run per interval, discovery leaves the
              tables to it
* ports     - free, recent and watched ports of a switch
* API       - permissions, object scope, 400 / 404 / 409

Invented names and documentation addresses only.
"""

from __future__ import annotations

import csv
import importlib
import io
from datetime import UTC, datetime, timedelta

import netcontrol.endpoint_watch as watch
import netcontrol.routes.endpoint_tracking as routes
import netcontrol.routes.mac_tracking as mac_tracking
import netcontrol.routes.state as state
import netcontrol.routes.topology as topology
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import endpoint_tracking as et
from pydantic import ValidationError

from mcp_helpers import admin_client, user_client

BASE = "/api/mac-tracking"
NOW = datetime.now(UTC)
PRINTER, LAPTOP, PHONE = "00:00:5e:00:53:01", "00:00:5e:00:53:02", "02:00:5e:00:53:03"


# ── Pure ─────────────────────────────────────────────────────────────────────


def at(key: str, *, uplink: bool = False, macs: int = 1, age: int = 0) -> et.Location:
    return et.Location(key=key, text=key, last_seen=NOW - timedelta(minutes=age), uplink=uplink, port_macs=macs)


def test_the_access_port_wins_over_uplinks_and_busy_ports():
    uplink, busy, desk = at("core", uplink=True), at("dist", macs=12), at("desk")
    assert et.best_location([uplink, busy, desk]) is desk
    # It has not left while its switch still lists it at its known port.
    assert et.best_location([uplink, busy, desk], "dist") is busy
    assert et.best_location([uplink]) is uplink
    assert et.best_location([]) is None


def test_judge_watch():
    new = {"absent_hours": 24, "location_key": "", "last_seen_at": None, "missing_since": None}
    assert et.judge_watch(new, None, NOW) == (None, {"missing_since": NOW})
    event, seen = et.judge_watch(new, at("desk"), NOW)
    assert event == et.APPEARED and seen["location_key"] == "desk" and seen["missing_since"] is None
    known = {**new, **seen}
    assert et.judge_watch(known, at("desk"), NOW)[0] is None
    assert et.judge_watch(known, at("lab"), NOW)[0] == et.MOVED
    # An uplink says it is there, not where: the known port stays.
    event, changes = et.judge_watch(known, at("core", uplink=True), NOW)
    assert event is None and "location_key" not in changes
    # From an uplink to its port is no move.
    event, changes = et.judge_watch({**known, "location_uplink": True}, at("desk2"), NOW)
    assert event is None and changes["location_key"] == "desk2"
    for hours, expected in ((23, None), (24, et.APPEARED)):
        gone = {**known, "missing_since": (NOW - timedelta(hours=hours)).isoformat()}
        assert et.judge_watch(gone, at("desk"), NOW)[0] == expected


def test_rule_scopes_and_known_addresses():
    sighting = {"mac_address": PRINTER, "vlan": 10, "host_id": 5, "group_id": 2}
    client = {"mac_address": PRINTER, "vlan": 10, "host_id": None, "group_id": None}

    def rule(scope, ids=(), vlans=(), **fields):
        return {"scope": scope, "scope_ids": list(ids), "vlans": list(vlans), **fields}

    assert et.rule_covers(rule("all"), sighting) and et.rule_covers(rule("all"), client)
    assert et.rule_covers(rule("groups", [2]), sighting) and not et.rule_covers(rule("groups", [3]), sighting)
    assert et.rule_covers(rule("hosts", [5]), sighting) and not et.rule_covers(rule("hosts", [5]), client)
    assert et.rule_covers(rule("meraki"), client) and not et.rule_covers(rule("meraki"), sighting)
    assert not et.rule_covers(rule("all", vlans=[20]), sighting)

    # Known elsewhere is new here, known in the scope is not.
    assert list(et.new_addresses(rule("groups", [2]), [sighting], [{**sighting, "group_id": 3}])) == [PRINTER]
    assert et.new_addresses(rule("groups", [2]), [sighting], [{**sighting, "host_id": 6}]) == {}
    private = {**sighting, "mac_address": PHONE}
    assert list(et.new_addresses(rule("all"), [private], [])) == [PHONE]
    assert et.new_addresses(rule("all", skip_randomized=True), [private], []) == {}
    assert et.new_addresses(rule("all"), [{**sighting, "mac_address": "01:00:5e:00:00:01"}], []) == {}


@pytest.mark.parametrize(
    "name",
    ["GigabitEthernet1/0/1", "Gi1/0/24", "TenGigE0/0/0/1", "Twe1/0/1", "Ethernet1/1", "Eth1/1/4", "ge-0/0/1",
     "xe-0/0/1:2", "1/1/1", "24", "A1", "swp3", "port12", "0/3"],
)  # fmt: skip
def test_physical_port_names(name):
    assert et.is_physical_port(name)


@pytest.mark.parametrize(
    "name",
    ["Vlan10", "Loopback0", "Port-channel1", "Po1", "Tunnel5", "mgmt0", "irb.10", "ae0", "ge-0/0/1.0", "Null0",
     "GigabitEthernet0/1.100", "StackSub-St1-1", "CPU Interface", "lo", "ifIndex-7", ""],
)  # fmt: skip
def test_other_interfaces_are_no_ports(name):
    assert not et.is_physical_port(name)


def test_port_status():
    since, old, new = NOW - timedelta(days=30), NOW - timedelta(days=40), NOW - timedelta(days=3)
    assert et.port_status("up", None, None, since) == et.IN_USE
    assert et.port_status("down", old, new, since) == et.RECENT
    assert et.port_status("down", old, old, since) == et.FREE
    assert et.port_status("down", old, None, since) == et.FREE
    assert et.port_status("down", new, None, since) == et.WATCHING
    assert et.port_status("", old, None, since) == et.UNKNOWN


# ── A network of three switches ──────────────────────────────────────────────


async def _exec(sql: str, params: tuple = ()) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = await db.get_db(read_only=True)
    try:
        return db.rows_to_list(await (await conn.execute(sql, params)).fetchall())
    finally:
        await conn.close()


@pytest.fixture
def network():
    """access1 and access2 (group campus) and lab1 (group lab); the uplink of
    access1 is Gi1/0/24, linked to access2's Gi1/0/24."""

    async def build() -> dict[str, int]:
        ids: dict[str, int] = {}
        for group, names in (("campus", ("access1", "access2")), ("lab", ("lab1",))):
            row = await db.create_group(group, "")
            ids[group] = int(row["id"] if isinstance(row, dict) else row)
            for name in names:
                ids[name] = await db.add_host(ids[group], name, f"192.0.2.{len(ids)}", "cisco_ios")
        await _exec(
            "INSERT INTO topology_links (source_host_id, source_ip, source_interface, target_host_id, target_ip,"
            " target_device_name, target_interface, protocol) VALUES (?, '192.0.2.1', 'GigabitEthernet1/0/24', ?,"
            " '192.0.2.2', 'access2', 'Gi1/0/24', 'cdp')",
            (ids["access1"], ids["access2"]),
        )
        return ids

    return build


async def read(host_id: int, *entries: tuple[str, str] | tuple[str, str, int]) -> None:
    """One read of a switch's whole MAC table."""
    await mac_tracking.store_mac_sightings(
        host_id,
        [
            {"mac": e[0], "port_name": e[1], "vlan": e[2] if len(e) > 2 else 10, "port_index": 1, "entry_type": "dynamic"}
            for e in entries
        ],
    )  # fmt: skip


BASELINE = ("00:00:5e:00:53:aa", "Gi1/0/9")


@pytest.fixture(autouse=True)
def raised(monkeypatch):
    """The notices of new alerts."""
    out: list[dict] = []

    async def _raised(alert: dict) -> None:
        out.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _raised)
    monkeypatch.setattr(state, "MAC_TRACKING_CONFIG", dict(state.MAC_TRACKING_DEFAULTS))
    monkeypatch.setattr(state, "TOPOLOGY_DISCOVERY_CONFIG", dict(state.TOPOLOGY_DISCOVERY_DEFAULTS))
    return out


async def add_watch(mac: str = PRINTER, **fields) -> int:
    start = await watch.starting_state(mac, datetime.now(UTC))
    watch_id = await db.create_mac_watch(mac, {"name": "Lobby printer", **fields, **start})
    assert watch_id
    return watch_id


def messages(alerts: list[dict]) -> list[str]:
    return [alert["message"] for alert in alerts]


# ── The watch list ───────────────────────────────────────────────────────────


async def test_a_watched_address_alerts_when_it_appears_and_moves(network, raised):
    ids = await network()
    await read(ids["access1"], BASELINE)
    watch_id = await add_watch()
    assert await watch.evaluate() == 0

    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    # The uplink of the other switch lists it too: not a second place.
    await read(ids["access2"], (PRINTER, "GigabitEthernet1/0/24"))
    assert await watch.evaluate() == 1
    assert messages(raised) == [f"Watched address Lobby printer ({PRINTER}) appeared on access1 port Gi1/0/3, VLAN 10."]
    alert = raised[0]
    assert (alert["alert_type"], alert["metric"], alert["host_id"]) == ("watched_address", "mac_appeared", None)
    assert (alert["subject_kind"], alert["subject_ref"]) == ("endpoint", PRINTER)

    # The long spelling of the same port and another VLAN are no move.
    await read(ids["access1"], BASELINE, (PRINTER, "GigabitEthernet1/0/3", 20))
    assert await watch.evaluate() == 0

    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/24"))
    await read(ids["access2"], (PRINTER, "Gi1/0/7"))
    assert await watch.evaluate() == 1
    assert "moved from access1 port GigabitEthernet1/0/3 to access2 port Gi1/0/7" in raised[-1]["message"]
    assert await watch.evaluate() == 0
    row = await db.get_mac_watch(watch_id)
    assert (row["location_text"], row["host_id"]) == ("access2 port Gi1/0/7", ids["access2"])


async def test_a_watch_starts_from_where_the_address_is(network, raised):
    ids = await network()
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    watch_id = await add_watch()
    assert (await db.get_mac_watch(watch_id))["location_text"] == "access1 port Gi1/0/3"
    assert await watch.evaluate() == 0 and raised == []


async def test_an_absence_shorter_than_chosen_is_an_idle_device(network, raised):
    ids = await network()
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    watch_id = await add_watch(absent_hours=8)
    await read(ids["access1"], BASELINE)
    await watch.evaluate()
    assert (await db.get_mac_watch(watch_id))["missing_since"]

    for hours, count in ((7, 0), (9, 1)):
        await db.update_mac_watch(watch_id, {"missing_since": datetime.now(UTC) - timedelta(hours=hours)})
        await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
        assert await watch.evaluate() == count
    assert raised[0]["message"].endswith("It was last seen on access1 port Gi1/0/3.")


async def test_the_table_of_a_switch_not_read_any_more_is_not_a_place(network):
    ids = await network()
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    assert await watch.locate([PRINTER], datetime.now(UTC))
    assert not await watch.locate([PRINTER], datetime.now(UTC) + timedelta(hours=25))
    state.MAC_TRACKING_CONFIG.update(enabled=True, interval_seconds=7200)
    assert await watch.locate([PRINTER], datetime.now(UTC) + timedelta(hours=3))
    assert not await watch.locate([PRINTER], datetime.now(UTC) + timedelta(hours=5))


async def test_choices_and_suppressions_hold_an_alert_back(network, raised):
    ids = await network()
    await read(ids["access1"], BASELINE)
    await add_watch(alert_appears=False)
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    assert await watch.evaluate() == 0
    start, end = (NOW + timedelta(hours=h) for h in (-1, 1))
    await db.create_alert_suppression(
        host_id=ids["access1"],
        group_id=None,
        name="Moves",
        reason="",
        metric="",
        starts_at=start.strftime("%Y-%m-%d %H:%M:%S"),
        ends_at=end.strftime("%Y-%m-%d %H:%M:%S"),
        created_by="tests",
    )
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/4"))
    assert await watch.evaluate() == 0 and raised == []


async def test_one_watch_that_fails_does_not_stop_the_others(network, raised, monkeypatch):
    ids = await network()
    await read(ids["access1"], BASELINE)
    await add_watch(PRINTER, name="A")
    await add_watch(LAPTOP, name="B")
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"), (LAPTOP, "Gi1/0/4"))
    deliver = watch.deliver_alert

    async def flaky(**fields):
        if fields["subject_ref"] == PRINTER:
            raise RuntimeError("down")
        return await deliver(**fields)

    monkeypatch.setattr(watch, "deliver_alert", flaky)
    assert await watch.evaluate() == 1
    monkeypatch.setattr(watch, "deliver_alert", deliver)
    # Its state was not written: the next pass raises it.
    assert await watch.evaluate() == 1
    assert [a["subject_ref"] for a in raised] == [LAPTOP, PRINTER]


async def test_a_meraki_client_is_followed(network, raised):
    org = await db.create_meraki_org(name="Branches")

    def client(mac: str, port: str, serial: str = "Q2AA", ssid: str = "", hour: int = 0) -> dict:
        return {
            "network_id": "N1", "network_name": "Branch", "mac_address": mac, "ip_address": "192.0.2.50",
            "ip6_address": "", "vlan": 10, "device_serial": serial, "device_name": f"sw-{serial}", "port_name": port,
            "description": "", "manufacturer": "", "ssid": ssid, "status": "Online",
            "first_seen": "2026-01-01 00:00:00",
            "last_seen": (datetime.now(UTC) - timedelta(hours=hour)).strftime("%Y-%m-%d %H:%M:%S"),
        }  # fmt: skip

    await db.upsert_meraki_clients(org["id"], [client(LAPTOP, "1")])
    await add_watch()
    await db.create_mac_new_rule({"name": "Branches", "scope": "meraki"})
    await db.upsert_meraki_clients(org["id"], [client(LAPTOP, "1"), client(PRINTER, "5")])
    assert await watch.evaluate() == 2
    assert "sw-Q2AA port 5 (Meraki network Branch), VLAN 10, IP 192.0.2.50" in raised[0]["message"]
    await db.upsert_meraki_clients(org["id"], [client(LAPTOP, "1"), client(PRINTER, "6")])
    assert await watch.evaluate() == 1 and raised[-1]["metric"] == "mac_moved"
    # Roaming between access points is no move.
    for serial, count in (("Q2AP", 1), ("Q2BP", 0)):
        await db.upsert_meraki_clients(org["id"], [client(PRINTER, "", serial=serial, ssid="Staff")])
        assert await watch.evaluate() == count
    await db.delete_meraki_org(org["id"])
    assert not await _rows("SELECT id FROM mac_known_addresses WHERE place LIKE 'm:%'")


# ── Addresses never seen before ──────────────────────────────────────────────


async def test_a_new_address_alerts_once_where_a_rule_looks(network, raised):
    ids = await network()
    await db.create_mac_new_rule({"name": "Campus", "scope": "groups", "scope_ids": [ids["campus"]]})
    # The first read of a switch is its starting point.
    await read(ids["access1"], BASELINE, (LAPTOP, "Gi1/0/2"))
    await read(ids["access2"], BASELINE)
    await read(ids["lab1"], BASELINE)
    assert await watch.evaluate() == 0

    await read(ids["lab1"], BASELINE, (PRINTER, "Gi0/1"))  # outside the rule
    await read(ids["access2"], BASELINE, (LAPTOP, "Gi1/0/2"))  # known on access1
    assert await watch.evaluate() == 0

    # New for the rule, though the lab knows it; on both switches, one alert.
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/24"))
    await read(ids["access2"], BASELINE, (PRINTER, "Gi1/0/7"))
    assert await watch.evaluate() == 1
    assert messages(raised) == [
        f"New address {PRINTER} on access2 port Gi1/0/7, VLAN 10. The rule Campus had never seen it before."
    ]
    assert (raised[0]["alert_type"], raised[0]["metric"]) == ("new_address", "new_mac")
    await read(ids["access2"], BASELINE, (PRINTER, "Gi1/0/8", 30))
    assert await watch.evaluate() == 0


async def test_retention_does_not_make_an_address_new_again(network, raised):
    ids = await network()
    await db.create_mac_new_rule({"name": "All"})
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    for table in ("mac_address_table", "mac_tracking_history"):
        await _exec(f"DELETE FROM {table}")
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    assert await watch.evaluate() == 0


async def test_a_rule_learns_before_it_alerts(network, raised):
    ids = await network()
    rule_id = await db.create_mac_new_rule({"name": "All", "learn_until": datetime.now(UTC) + timedelta(hours=1)})
    await read(ids["access1"], BASELINE)
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    assert await watch.evaluate() == 0
    await db.update_mac_new_rule(rule_id, {"learn_until": None})
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"), (LAPTOP, "Gi1/0/4"))
    assert await watch.evaluate() == 1 and raised[0]["subject_ref"] == LAPTOP


async def test_many_new_addresses_give_a_bounded_number_of_alerts(network, raised):
    ids = await network()
    await db.create_mac_new_rule({"name": "All"})
    await read(ids["access1"], BASELINE)
    many = [(f"00:00:5e:00:54:{n:02x}", f"Gi1/0/{n}") for n in range(1, 36)]
    await read(ids["access1"], BASELINE, *many)
    assert await watch.evaluate() == watch.MAX_NEW_ALERTS + 1
    assert raised[-1]["message"].startswith("15 more new addresses") and "and others." in raised[-1]["message"]


async def test_a_rule_that_fails_judges_again(network, raised, monkeypatch):
    ids = await network()
    await db.create_mac_new_rule({"name": "All"})
    await read(ids["access1"], BASELINE)
    await read(ids["access1"], BASELINE, (PRINTER, "Gi1/0/3"))
    deliver = watch.deliver_alert

    async def down(**_fields):
        raise RuntimeError("down")

    monkeypatch.setattr(watch, "deliver_alert", down)
    assert await watch.evaluate() == 0
    monkeypatch.setattr(watch, "deliver_alert", deliver)
    assert await watch.evaluate() == 1


async def test_the_migration_knows_what_was_seen_before(network):
    ids = await network()
    await read(ids["access1"], (PRINTER, "Gi1/0/3"))
    await _exec("DELETE FROM mac_known_addresses")
    migration = importlib.import_module("routes.migrations.0221_endpoint_tracking")
    for _ in range(2):
        conn = await db.get_db()
        try:
            await migration.up(conn)
        finally:
            await conn.close()
    rows = await _rows("SELECT mac_address, place, vlan, pending FROM mac_known_addresses")
    assert rows == [{"mac_address": PRINTER, "place": f"h:{ids['access1']}", "vlan": 10, "pending": 0}]


# ── The schedule ─────────────────────────────────────────────────────────────


def _collected(monkeypatch, *, macs: int = 1) -> dict[str, list[int]]:
    calls: dict[str, list[int]] = {"tables": [], "ports": []}

    async def tables(host_id, *_args, **_kw):
        calls["tables"].append(host_id)
        return {"macs_found": macs, "arps_found": 0, "errors": []}

    async def ports(host_id, *_args, **_kw):
        calls["ports"].append(host_id)
        return {}

    monkeypatch.setattr(mac_tracking, "collect_mac_arp_tables", tables)
    monkeypatch.setattr(mac_tracking, "collect_interface_inventory", ports)
    monkeypatch.setattr(state, "_hosts_with_snmp_config", lambda hosts, _g: [(h, {"enabled": True}) for h in hosts])
    return calls


async def test_the_schedule_collects_once_per_interval(network, monkeypatch):
    ids = await network()
    calls = _collected(monkeypatch)
    state.MAC_TRACKING_CONFIG.update(enabled=True, interval_seconds=300)
    assert await routes.scheduled_collection() is True
    assert sorted(calls["tables"]) == sorted(ids[n] for n in ("access1", "access2", "lab1"))
    assert sorted(calls["ports"]) == sorted(calls["tables"])
    assert not mac_tracking.full_collection_running()
    # Another app process, or a restart, finds the run of this interval done.
    assert await routes.scheduled_collection() is False
    assert len(calls["tables"]) == 3


async def test_the_schedule_waits_for_a_collection_by_hand(network, monkeypatch):
    await network()
    calls = _collected(monkeypatch, macs=0)
    monkeypatch.setattr(mac_tracking, "_full_collection_running", True)
    assert await routes.scheduled_collection() is False
    assert (await mac_tracking.collect_fleet())["hosts_collected"] == 0 and calls["tables"] == []
    monkeypatch.setattr(mac_tracking, "_full_collection_running", False)
    assert await routes.scheduled_collection() is True
    assert calls["tables"] and calls["ports"] == []  # no tables: not a switch


async def test_discovery_leaves_the_tables_to_the_schedule(network, monkeypatch):
    ids = await network()
    calls = _collected(monkeypatch)
    host = await db.get_host(ids["access1"])
    for enabled, reads in ((True, 0), (False, 1)):
        state.MAC_TRACKING_CONFIG["enabled"] = enabled
        await topology._discovery_follow_up(host, [], [], {"enabled": False})
        assert len(calls["tables"]) == reads


async def test_a_pass_that_fails_does_not_fail_the_collection(monkeypatch):
    async def broken():
        raise RuntimeError("down")

    monkeypatch.setattr(watch, "evaluate", broken)
    await watch.after_collection()


def test_the_schedule_setting_is_bounded():
    assert state._sanitize_mac_tracking_config(None) == {"enabled": False, "interval_seconds": 1800}
    assert state._sanitize_mac_tracking_config({"enabled": 1, "interval_seconds": 5})["interval_seconds"] == 300


# ── Free ports ───────────────────────────────────────────────────────────────


async def add_ports(host_id: int, **states: str) -> None:
    rows = [
        {
            "name": name.replace("_", "/"), "description": "", "admin_state": "up", "oper_state": oper,
            "speed_mbps": 1000, "duplex": "", "access_vlan": 10, "trunk_vlans": "",
        }
        for name, oper in states.items()
    ]  # fmt: skip
    await db.replace_interface_inventory_by_name(host_id, rows)
    await db.record_port_use(
        host_id, {mac_tracking.normalize_interface_name(r["name"]): et.has_link(r["oper_state"]) for r in rows}
    )


async def age_ports(host_id: int, days: int) -> None:
    await _exec(
        "UPDATE switch_port_use SET first_read_at = ?, last_used_at = CASE WHEN last_used_at IS NULL"
        " THEN NULL ELSE CAST(? AS TIMESTAMPTZ) END WHERE host_id = ?",
        (NOW - timedelta(days=days), NOW - timedelta(days=days), host_id),
    )


async def test_free_ports_of_a_switch(network):
    ids = await network()
    host = ids["access1"]
    await add_ports(host, Gi1_0_1="up", Gi1_0_2="up", Gi1_0_3="down", Gi1_0_10="up", Vlan10="up")
    await age_ports(host, 40)
    # Gi1/0/2 lost its device 40 days ago, Gi1/0/10 today; Gi1/0/4 is new.
    await read(host, (PRINTER, "GigabitEthernet1/0/10"))
    await add_ports(host, Gi1_0_1="up", Gi1_0_2="down", Gi1_0_3="down", Gi1_0_4="down", Gi1_0_10="down", Vlan10="up")
    [switch] = await routes.free_port_switches(30)
    assert {p["port"]: p["status"] for p in switch["port_list"]} == {
        "Gi1/0/1": et.IN_USE,
        "Gi1/0/2": et.FREE,
        "Gi1/0/3": et.FREE,
        "Gi1/0/4": et.WATCHING,
        "Gi1/0/10": et.RECENT,
    }
    assert [p["port"] for p in switch["port_list"]][-1] == "Gi1/0/10"
    assert (switch["ports"], switch["free"], switch["in_use"], switch["recent"], switch["watching"]) == (5, 2, 1, 1, 1)
    # A device with ports and no MAC table is no switch.
    await add_ports(ids["lab1"], Gi0_1="up")
    assert len(await routes.free_port_switches(30)) == 1


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    client = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    return client


def test_api_watches(admin, network, raised):
    ids = admin.raw.portal.call(network)
    url = f"{BASE}/watches"
    created = admin.post(url, json={"mac_address": "0000.5e00.5301", "name": " Lobby  printer "})
    assert created.status_code == 201
    row = created.json()
    assert (row["mac_address"], row["name"], row["last_seen_at"]) == (PRINTER, "Lobby printer", None)
    assert "location_key" not in row
    assert admin.post(url, json={"mac_address": PRINTER, "name": "Again"}).status_code == 409
    for bad in ("ff:ff:ff:ff:ff:ff", "01:00:5e:00:00:01", "not-an-address"):
        assert admin.post(url, json={"mac_address": bad, "name": "x"}).status_code == 400
    assert admin.post(url, json={"mac_address": LAPTOP, "name": "  "}).status_code == 422
    assert admin.put(f"{url}/999", json={"name": "x"}).status_code == 404

    admin.raw.portal.call(read, ids["access1"], (PRINTER, "Gi1/0/3"))
    admin.raw.portal.call(watch.evaluate)

    def open_alerts() -> int:
        found = admin.raw.portal.call(_rows, "SELECT id FROM monitoring_alerts WHERE acknowledged = 0")
        return len(found)

    assert open_alerts() == 1
    changed = admin.put(f"{url}/{row['id']}", json={"name": "Printer", "alert_appears": False, "absent_hours": 2})
    assert changed.json()["absent_hours"] == 2 and changed.json()["location_text"] == "access1 port Gi1/0/3"
    assert open_alerts() == 0  # it no longer asks for them
    assert admin.delete(f"{url}/{row['id']}").json() == {"ok": True}
    assert admin.get(url).json() == {"watches": [], "available": True}


def test_api_new_address_rules(admin, network):
    ids = admin.raw.portal.call(network)
    url = f"{BASE}/new-address-rules"
    body = {"name": "Campus", "scope": "groups", "scope_ids": [ids["campus"]], "vlans": [20, 10, 10]}
    rule = admin.post(url, json=body).json()
    assert rule["vlans"] == [10, 20] and rule["learn_until"] and rule["scope_ids"] == [ids["campus"]]
    assert admin.post(url, json={**body, "name": "CAMPUS"}).status_code == 409
    for bad in ({"scope_ids": []}, {"scope_ids": [9999]}, {"scope": "hosts", "scope_ids": [9999]}):
        assert admin.post(url, json={**body, "name": "Other", **bad}).status_code == 400
    assert admin.post(url, json={**body, "name": "Other", "vlans": [5000]}).status_code == 422
    other = admin.post(url, json={"name": "All", "scope_ids": [3], "learn_hours": 0}).json()
    assert other["learn_until"] is None and other["scope_ids"] == []
    assert admin.put(f"{url}/{other['id']}", json={"name": "campus"}).status_code == 409
    changed = admin.put(f"{url}/{rule['id']}", json={**body, "enabled": False, "severity": "critical"}).json()
    assert changed["enabled"] is False and changed["learn_until"] == rule["learn_until"]
    assert admin.put(f"{url}/999", json=body).status_code == 404
    assert admin.delete(f"{url}/{rule['id']}").json() == {"ok": True}
    assert [r["name"] for r in admin.get(url).json()["rules"]] == ["All"]


def test_api_permissions_and_object_scope(admin, network):
    ids = admin.raw.portal.call(network)
    for name in ("access1", "lab1"):
        admin.raw.portal.call(read, ids[name], (LAPTOP, "Gi1/0/1"))
        admin.raw.portal.call(lambda host=ids[name]: add_ports(host, Gi1_0_1="up", Gi1_0_2="down"))
        admin.raw.portal.call(age_ports, ids[name], 40)
    watch_body, rule_body = {"mac_address": PRINTER, "name": "Printer"}, {"name": "All"}
    paths = {
        f"{BASE}/watches": (watch_body, admin.post(f"{BASE}/watches", json=watch_body).json()["id"]),
        f"{BASE}/new-address-rules": (rule_body, admin.post(f"{BASE}/new-address-rules", json=rule_body).json()["id"]),
    }
    reader = user_client(admin, "mac-reader", features=["mac-tracking"])
    none = user_client(admin, "no-mac", features=["inventory", "inventory.write"])
    features = ["mac-tracking", "inventory", "inventory.write"]
    limited = user_client(admin, "one-group", features=features, write_groups=[ids["campus"]])
    for url, (body, row_id) in paths.items():
        assert reader.get(url).json()["available"] is True and none.get(url).status_code == 403
        listed = limited.get(url).json()
        assert listed.pop("available") is False and list(listed.values()) == [[]]
        assert reader.post(url, json=body).status_code == limited.post(url, json=body).status_code == 403
        for user, code in ((reader, 403), (limited, 404), (none, 403)):
            assert user.put(f"{url}/{row_id}", json=body).status_code == code
            assert user.delete(f"{url}/{row_id}").status_code == code

    ports = f"{BASE}/free-ports"
    assert none.get(ports).status_code == 403
    assert [s["hostname"] for s in reader.get(ports).json()["switches"]] == ["access1", "lab1"]
    assert [s["hostname"] for s in limited.get(ports).json()["switches"]] == ["access1"]
    assert limited.get(f"{ports}/{ids['access1']}").json()["ports"][1]["status"] == "free"
    for outside in (
        f"{ports}/{ids['lab1']}",
        f"{ports}?group_id={ids['lab']}",
        f"{ports}/export?group_id={ids['lab']}",
        f"{ports}/export?host_id={ids['lab1']}",
    ):
        assert limited.get(outside).status_code == 404
    assert reader.get(f"{ports}/{ids['access2']}").json() == {"days": 30, "switch": None, "ports": []}  # none read
    exported = limited.get(f"{ports}/export")
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert [(r["hostname"], r["port"], r["last_used_at"]) for r in rows] == [
        ("access1", "Gi1/0/2", "never seen in use")
    ]

    schedule = "/api/admin/mac-tracking"
    assert limited.get(schedule).status_code == 403
    assert admin.put(schedule, json={"enabled": True, "interval_seconds": 60}).status_code == 422
    saved = admin.put(schedule, json={"enabled": False, "interval_seconds": 900}).json()
    assert saved == admin.get(schedule).json() == {"enabled": False, "interval_seconds": 900}


def test_limits(admin, monkeypatch):
    monkeypatch.setattr(routes, "MAX_WATCHES", 0)
    monkeypatch.setattr(routes, "MAX_RULES", 0)
    assert admin.post(f"{BASE}/watches", json={"mac_address": PRINTER, "name": "x"}).status_code == 400
    assert admin.post(f"{BASE}/new-address-rules", json={"name": "x"}).status_code == 400
    with pytest.raises(ValidationError):
        routes.RuleUpdate(name=" ")
