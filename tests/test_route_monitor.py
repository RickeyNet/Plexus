"""Route table monitoring (netcontrol/route_monitor.py).

* Platforms - each parsed platform's sample capture (the path trace's
              samples) read into one entry per prefix, and a withdrawn
              default route / changed next hop found by the diff.
* Rules     - watched prefixes (withdrawn, next hop with and without an
              expected one), the default route, mass withdrawal, churn,
              partial captures, the memory and its expiry.
* Storage   - the capture path end to end: history rows, alerts raised and
              resolved, suppressions, the memory saved, retention.
* API       - current table, history, diff, watches and object scope.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import health_memory, route_monitor as rm
from netcontrol.routes import route_capture

from mcp_helpers import admin_client, user_client
from test_path_trace_fortios import ROUTES as FORTIOS_ROUTES
from test_path_trace_inventory import ASA, EOS, IOS, NXOS
from test_path_trace_ios_family import AOS_SWITCH_ROUTES, AOSCX_ROUTES, XR_ROUTES
from test_path_trace_junos import SHOW_ROUTE as JUNOS_ROUTES

# An invented IOS table: a default, a connected network, a BGP and two OSPF routes.
TABLE = """\
Gateway of last resort is 192.0.2.1 to network 0.0.0.0

S*    0.0.0.0/0 [1/0] via 192.0.2.1
C        192.0.2.0/24 is directly connected, GigabitEthernet0/0
B     198.51.100.0/24 [20/0] via 192.0.2.10, 1w2d
O     203.0.113.0/25 [110/2] via 192.0.2.20, 00:01:02, GigabitEthernet0/0
O     203.0.113.128/25 [110/2] via 192.0.2.20, 00:01:02, GigabitEthernet0/0
"""
DEFAULT_LINE = "S*    0.0.0.0/0 [1/0] via 192.0.2.1\n"
BGP = "198.51.100.0/24"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    rm.forget_all()
    health_memory.forget()
    for key, value in {
        "route_monitoring_enabled": True,
        "route_alert_default_lost": True,
        "route_mass_withdraw_pct": 20,
        "route_mass_withdraw_count": 100,
        "route_mass_withdraw_min_routes": 10,
        "route_churn_threshold": 50,
        "default_cooldown_minutes": 0,
    }.items():
        monkeypatch.setitem(rm.state.MONITORING_CONFIG, key, value)
    yield
    rm.forget_all()
    health_memory.forget()


def _table(text: str, device_type: str = "cisco_ios") -> rm.Table:
    table = rm.read_table(text, device_type)
    assert table is not None
    return table


def _bgp_table(count: int, hop: str = "192.0.2.10") -> str:
    lines = [f"B     198.51.100.{i}/32 [20/0] via {hop}, 1w2d" for i in range(count)]
    return DEFAULT_LINE + "\n".join(lines) + "\n"


# ── Platforms ────────────────────────────────────────────────────────────────

# (sample, device type, the lines of its global default route, a prefix it has)
PLATFORM_SAMPLES = [
    (IOS, "cisco_ios", "S*    0.0.0.0/0 [1/0] via 10.0.0.1\n", "172.16.0.0/16"),
    (NXOS, "cisco_nxos", "0.0.0.0/0, ubest/mbest: 1/0\n    *via 10.0.0.1, [1/0], 1w2d, static\n", "10.3.0.0/16"),
    (ASA, "cisco_asa", "S*       0.0.0.0 0.0.0.0 [1/0] via 203.0.113.1, outside\n", "10.70.0.0/16"),
    (EOS, "arista_eos", " S        0.0.0.0/0 [1/0] via 10.0.0.1, Ethernet1\n", "10.3.0.0/16"),
    (XR_ROUTES, "cisco_xr", "S*   0.0.0.0/0 [1/0] via 10.0.0.1, 2w0d\n", "172.16.0.0/16"),
    (
        AOSCX_ROUTES,
        "aruba_aoscx",
        "0.0.0.0/0           10.0.0.2         1/1/1         -                 S        [1/0]        01h:02m:03s\n",
        "172.16.0.0/16",
    ),
    (
        AOS_SWITCH_ROUTES,
        "hp_procurve",
        "  0.0.0.0/0          10.0.0.2        1    static               1          1\n",
        "10.2.0.0/16",
    ),
    (
        JUNOS_ROUTES,
        "juniper_junos",
        "0.0.0.0/0          *[Static/5] 3w2d 04:11:20\n                    >  to 192.0.2.254 via ge-0/0/0.0\n",
        "172.20.0.0/16",
    ),
    (
        FORTIOS_ROUTES,
        "fortinet",
        "S*      0.0.0.0/0 [10/0] via 203.0.113.1, wan1, [1/0]\n"
        "                  [10/0] via 198.51.100.254, wan2, [1/0]\n",
        "10.70.0.0/16",
    ),
]


@pytest.mark.parametrize(("sample", "device_type", "default_lines", "prefix"), PLATFORM_SAMPLES)
def test_each_parsed_platform_reads_its_table_and_a_withdrawn_default(sample, device_type, default_lines, prefix):
    assert rm.applies(device_type)
    old = _table(sample, device_type)
    assert ("", "0.0.0.0/0") in old.routes and ("", prefix) in old.routes
    assert old.routes[("", "0.0.0.0/0")].next_hops
    assert default_lines in sample
    new = _table(sample.replace(default_lines, "", 1), device_type)
    changes = rm.diff(old, new)
    assert [(c.vrf, c.prefix, c.change) for c in changes] == [("", "0.0.0.0/0", rm.WITHDRAWN)]
    outcome = rm.evaluate(7, new, changes, {}, [], rm.settings(), old=old)
    assert [(r["metric"], r["dedup_key"]) for r in outcome.raises] == [
        (rm.WITHDRAWN_METRIC, "7:route_withdrawn:|0.0.0.0/0")
    ]


def test_ecmp_distance_metric_and_next_hop_changes_are_read():
    nxos = _table(NXOS, "cisco_nxos")
    ospf = nxos.routes[("", "10.2.0.0/16")]
    assert (ospf.protocol, ospf.next_hops, ospf.distance, ospf.metric) == ("OSPF", ("10.0.0.3", "10.0.0.4"), 110, 41)
    assert nxos.routes[("tenant-a", "10.20.0.0/24")].next_hops == ("Vlan200",)
    ios = _table(IOS)
    assert ios.routes[("", "10.9.0.0/16")].next_hops == ("Null0",)
    assert ios.routes[("", "192.168.50.0/24")].distance == 170
    moved = _table(IOS.replace("via 192.0.2.1, 1w2d", "via 192.0.2.9, 1w2d"))
    [change] = rm.diff(ios, moved)
    assert (change.prefix, change.change) == ("172.16.0.0/16", rm.CHANGED)
    assert (change.before.next_hops, change.after.next_hops) == (("192.0.2.1",), ("192.0.2.9",))
    row = rm.change_row(change)
    assert row[:7] == ("", "172.16.0.0/16", rm.CHANGED, "BGP", "BGP", "192.0.2.1", "192.0.2.9")
    assert row[7:] == (20, 20, 0, 0)


def test_unparsed_platforms_and_formats():
    assert not rm.applies("paloalto_panos")
    assert rm.read_table("Destination  Nexthop\n0.0.0.0/0  192.0.2.1  A S\n", "paloalto_panos") is None
    assert rm.read_table("", "cisco_ios") is None
    assert rm.read_table("nothing like a route table", "cisco_ios") is None


# ── Rules ────────────────────────────────────────────────────────────────────


def test_watched_prefix_withdrawn_raises_and_resolves_when_back():
    conf = rm.settings()
    old = _table(TABLE)
    gone = _table(TABLE.replace("B     198.51.100.0/24 [20/0] via 192.0.2.10, 1w2d\n", ""))
    watches = {("", BGP): ""}
    key = rm.alert_key(5, rm.WITHDRAWN_METRIC, "", BGP)
    out = rm.evaluate(5, gone, rm.diff(old, gone), watches, [], conf, old=old)
    [raised] = out.raises
    assert raised["dedup_key"] == key and raised["severity"] == "critical"
    assert raised["message"] == f"Watched route {BGP} was withdrawn (was via 192.0.2.10)"
    # Still missing at a re-check: raised again (deduplicated by the key).
    again = rm.evaluate(5, gone, None, watches, [key], conf)
    assert [r["dedup_key"] for r in again.raises] == [key] and "is not in the route table" in again.raises[0]["message"]
    back = rm.evaluate(5, old, rm.diff(gone, old), watches, [key], conf, old=gone)
    assert back.raises == [] and back.resolves == [(key, rm.RESOLVED_BACK)]
    # No longer watched: its alert resolves.
    unwatched = rm.evaluate(5, gone, None, {}, [key], conf)
    assert unwatched.resolves == [(key, rm.RESOLVED_UNWATCHED)]


def test_partial_capture_says_nothing_about_missing_prefixes():
    old = _table(TABLE)
    partial = rm.Table(dict(old.routes), complete=False)
    del partial.routes[("", BGP)]
    assert rm.diff(old, partial) == []
    key = rm.alert_key(5, rm.WITHDRAWN_METRIC, "", BGP)
    out = rm.evaluate(5, partial, [], {("", BGP): ""}, [key], rm.settings(), old=old)
    assert out.raises == [] and out.resolves == []


def test_default_route_lost_alerts_once_and_stays_until_back(monkeypatch):
    conf = rm.settings()
    old = _table(TABLE)
    gone = _table(TABLE.replace(DEFAULT_LINE, ""))
    key = rm.alert_key(5, rm.WITHDRAWN_METRIC, "", "0.0.0.0/0")
    out = rm.evaluate(5, gone, rm.diff(old, gone), {}, [], conf, old=old)
    assert [(r["dedup_key"], r["message"]) for r in out.raises] == [
        (key, "Default route 0.0.0.0/0 was withdrawn (was via 192.0.2.1)")
    ]
    # Unchanged since: kept open, not raised again.
    still = rm.evaluate(5, gone, [], {}, [key], conf, old=gone)
    assert still.raises == [] and still.resolves == []
    back = rm.evaluate(5, old, rm.diff(gone, old), {}, [key], conf, old=gone)
    assert back.resolves == [(key, rm.RESOLVED_BACK)]
    # The setting off: no alert, and an open one resolves.
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_alert_default_lost", False)
    off = rm.settings()
    assert rm.evaluate(5, gone, rm.diff(old, gone), {}, [], off, old=old).raises == []
    assert rm.evaluate(5, gone, [], {}, [key], off, old=gone).resolves == [(key, rm.RESOLVED_UNWATCHED)]


def test_expected_next_hop():
    conf = rm.settings()
    table = _table(TABLE)
    key = rm.alert_key(5, rm.NEXT_HOP_METRIC, "", BGP)
    wrong = rm.evaluate(5, table, None, {("", BGP): "192.0.2.11"}, [], conf)
    assert [r["message"] for r in wrong.raises] == [f"Watched route {BGP} is via 192.0.2.10, expected via 192.0.2.11"]
    assert wrong.raises[0]["severity"] == "warning"
    right = rm.evaluate(5, table, None, {("", BGP): "192.0.2.10"}, [key], conf)
    assert right.raises == [] and right.resolves == [(key, rm.RESOLVED_BACK)]


def test_next_hop_change_of_a_watched_prefix_without_an_expected_one():
    conf = rm.settings()
    watches = {("", BGP): ""}
    key = rm.alert_key(5, rm.NEXT_HOP_METRIC, "", BGP)
    first = _table(TABLE)
    moved = _table(TABLE.replace("via 192.0.2.10", "via 192.0.2.11"))
    again = _table(TABLE.replace("via 192.0.2.10", "via 192.0.2.12"))
    out = rm.evaluate(5, moved, rm.diff(first, moved), watches, [], conf, old=first, now=100.0)
    assert [r["message"] for r in out.raises] == [f"Watched route {BGP} next hop changed from 192.0.2.10 to 192.0.2.11"]
    # A second change keeps the first baseline.
    out = rm.evaluate(5, again, rm.diff(moved, again), watches, [key], conf, old=moved, now=200.0)
    assert "from 192.0.2.10 to 192.0.2.12" in out.raises[0]["message"]
    back = rm.evaluate(5, first, rm.diff(again, first), watches, [key], conf, old=again, now=300.0)
    assert back.raises == [] and back.resolves == [(key, rm.RESOLVED_BACK)]
    assert rm.MEMORY.dump(5) == {}
    # A new next hop that holds for 24 hours is accepted.
    rm.evaluate(5, moved, rm.diff(first, moved), watches, [], conf, old=first, now=1000.0)
    assert rm.MEMORY.dump(5) == {("next_hop", f"|{BGP}"): (["192.0.2.10"], 1000.0)}
    assert rm.expire(5, [key], now=1000.0 + rm.MEMORY_SECONDS / 2).resolves == []
    assert rm.expire(5, [key], now=1001.0 + rm.MEMORY_SECONDS).resolves == [(key, rm.RESOLVED_ACCEPTED)]
    # Unwatched: its alert resolves and the memory goes.
    rm.evaluate(5, moved, rm.diff(first, moved), watches, [], conf, old=first, now=5000.0)
    out = rm.evaluate(5, moved, [], {}, [key], conf, old=moved, now=5001.0)
    assert out.resolves == [(key, rm.RESOLVED_UNWATCHED)] and rm.MEMORY.dump(5) == {}


def test_mass_withdrawal_by_count_and_percentage_and_recovery(monkeypatch):
    conf = rm.settings()
    full = _table(_bgp_table(60))
    half = _table(_bgp_table(30))
    key = rm.alert_key(5, rm.MASS_METRIC)
    # 30 of 61 is over 20 %.
    out = rm.evaluate(5, half, rm.diff(full, half), {}, [], conf, old=full, now=10.0)
    [raised] = out.raises
    assert (raised["dedup_key"], raised["severity"], raised["value"]) == (key, "critical", 30.0)
    assert raised["message"] == "30 of 61 routes withdrawn since the previous read (31 left)"
    assert out.mass  # no churn alert besides it
    # Partly back (55 of 61): within the bounds, resolved.
    most = _table(_bgp_table(54))
    back = rm.evaluate(5, most, rm.diff(half, most), {}, [key], conf, old=half, now=20.0)
    assert back.raises == [] and back.resolves == [(key, rm.RESOLVED_RECOVERED)]
    # A small drop is not one.
    assert (
        rm.evaluate(5, half, rm.diff(_table(_bgp_table(33)), half), {}, [], conf, old=_table(_bgp_table(33))).raises
        == []
    )
    # By count: 100 prefixes of a large table (under 20 %).
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_mass_withdraw_count", 5)
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_mass_withdraw_pct", 0)
    by_count = rm.settings()
    out = rm.evaluate(
        6, _table(_bgp_table(54)), rm.diff(full, _table(_bgp_table(54))), {}, [], by_count, old=full, now=0.0
    )
    assert [r["metric"] for r in out.raises] == [rm.MASS_METRIC]
    # Not back after 24 hours: resolved.
    assert rm.expire(6, [], now=rm.MEMORY_SECONDS + 1.0).resolves == [
        (rm.alert_key(6, rm.MASS_METRIC), rm.RESOLVED_EXPIRED)
    ]


def test_churn_threshold_and_route_count_fallback(monkeypatch):
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_churn_threshold", 3)
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_mass_withdraw_count", 0)
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_mass_withdraw_pct", 0)
    conf = rm.settings()
    old = _table(_bgp_table(10))
    two = _table(
        _bgp_table(10).replace("198.51.100.0/32 [20/0] via 192.0.2.10", "198.51.100.0/32 [20/0] via 192.0.2.11")
    )
    assert rm.evaluate(5, two, rm.diff(old, two), {}, [], conf, old=old).raises == []
    moved = _table(_bgp_table(10, hop="192.0.2.11"))
    [churn] = rm.evaluate(5, moved, rm.diff(old, moved), {}, [], conf, old=old).raises
    assert (churn["metric"], churn["alert_type"], churn["dedup_key"]) == ("route_churn", "churn", "5:route_churn:churn")
    assert churn["message"] == "Route table changed: 10 changed (11 -> 11 routes)"
    assert churn["severity"] == "warning"
    # Fifteen changes are five times the threshold: critical.
    many = _table(_bgp_table(25, hop="192.0.2.11"))
    [big] = rm.evaluate(5, many, rm.diff(old, many), {}, [], conf, old=old).raises
    assert big["severity"] == "critical" and big["value"] == 25.0
    # A table that is not parsed: its route count.
    assert rm.count_churn(5, conf, 100, 102).raises == []
    assert rm.count_churn(5, conf, 100, 90).raises[0]["message"] == "Route table changed: 100 -> 90 routes"
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_churn_threshold", 0)
    assert rm.count_churn(5, rm.settings(), 0, 1000).raises == []


def test_net_diff_over_stored_rows():
    def row(prefix, change, before="", after=""):
        return {
            "vrf": "",
            "prefix": prefix,
            "change": change,
            "protocol_before": "BGP" if before else "",
            "protocol_after": "BGP" if after else "",
            "next_hops_before": before,
            "next_hops_after": after,
            "distance_before": 20 if before else None,
            "distance_after": 20 if after else None,
            "metric_before": 0 if before else None,
            "metric_after": 0 if after else None,
        }

    rows = [
        row("192.0.2.0/24", rm.WITHDRAWN, before="198.51.100.1"),
        row("192.0.2.0/24", rm.ADDED, after="198.51.100.1"),  # back where it started
        row("203.0.113.0/24", rm.CHANGED, before="198.51.100.1", after="198.51.100.2"),
        row("203.0.113.0/24", rm.CHANGED, before="198.51.100.2", after="198.51.100.3, 198.51.100.4"),
        row("198.51.100.0/24", rm.ADDED, after="192.0.2.9"),
    ]
    diff = rm.net_diff(rows)
    assert [(d["prefix"], d["change"]) for d in diff] == [("198.51.100.0/24", rm.ADDED), ("203.0.113.0/24", rm.CHANGED)]
    assert diff[0]["before"] is None and diff[0]["after"]["next_hops"] == ["192.0.2.9"]
    assert diff[1]["before"]["next_hops"] == ["198.51.100.1"]
    assert diff[1]["after"]["next_hops"] == ["198.51.100.3", "198.51.100.4"]
    payload = rm.change_payload({**rows[0], "id": 1, "changed_at": "2026-12-01T00:00:00Z"})
    assert payload["after"] is None and payload["before"]["protocol"] == "BGP"


def test_watch_cleaning():
    assert rm.clean_prefix("default") == "0.0.0.0/0" and rm.clean_prefix("default6") == "::/0"
    assert rm.clean_prefix(" 192.0.2.7/24 ") == "192.0.2.0/24"
    assert rm.clean_prefix("2001:DB8::/32") == "2001:db8::/32"
    watches = rm.clean_watches(
        [
            {"prefix": "198.51.100.0/24", "vrf": "BLUE", "expected_next_hop": "192.0.2.1", "note": "uplink"},
            {"prefix": "198.51.100.0/24", "vrf": "BLUE"},
            {"prefix": "default"},
        ]
    )
    assert watches == [
        {"prefix": "198.51.100.0/24", "vrf": "BLUE", "expected_next_hop": "192.0.2.1", "note": "uplink"},
        {"prefix": "0.0.0.0/0", "vrf": "", "expected_next_hop": "", "note": ""},
    ]
    for bad in ([{"prefix": "nope"}], [{"prefix": "192.0.2.0/24", "expected_next_hop": "x"}], [{"prefix": ""}], "x"):
        with pytest.raises(ValueError):
            rm.clean_watches(bad)
    with pytest.raises(ValueError):
        rm.clean_watches([{"prefix": "192.0.2.0/24", "vrf": "a b"}])
    with pytest.raises(ValueError):
        rm.clean_watches([{"prefix": f"192.0.2.{i}/32"} for i in range(rm.MAX_WATCHES + 1)])
    # A host's own watch wins over its group's.
    rows = [
        {"group_id": 1, "host_id": None, "vrf": "", "prefix": BGP, "expected_next_hop": "192.0.2.1"},
        {"group_id": None, "host_id": 2, "vrf": "", "prefix": BGP, "expected_next_hop": ""},
    ]
    assert rm.watched(rows) == {("", BGP): ""}


def test_memory_round_trip_and_expiry():
    rm._NEXT_HOP[3] = {f"|{BGP}": (("192.0.2.10",), 50.0)}
    rm._MASS[3] = (500, 60.0)
    dumped = rm.MEMORY.dump(3)
    assert dumped == {("next_hop", f"|{BGP}"): (["192.0.2.10"], 50.0), ("mass", ""): (500, 60.0)}
    rm.forget_all()
    now = rm.time.monotonic()
    assert rm.MEMORY.restore(3, "next_hop", f"|{BGP}", ["192.0.2.10"], now)
    assert rm.MEMORY.restore(3, "mass", "", 500, now)
    assert not rm.MEMORY.restore(3, "mass", "", 500, now - rm.MEMORY_SECONDS - 10)
    assert not rm.MEMORY.restore(3, "other", "", 1, now)
    assert not rm.MEMORY.restore(3, "mass", "", 500, None)
    assert rm._NEXT_HOP[3][f"|{BGP}"] == (("192.0.2.10",), now) and rm._MASS[3] == (500, now)
    assert health_memory.PARTS[rm.MEMORY.name] is rm.MEMORY


def test_history_is_capped_with_watched_prefixes_first(monkeypatch):
    monkeypatch.setattr(rm, "MAX_CHANGES_PER_READ", 2)
    changes = [rm.Change("", f"198.51.100.{i}/32", rm.ADDED, None, rm.Route("BGP", ())) for i in range(4)]
    changes.append(rm.Change("", "0.0.0.0/0", rm.WITHDRAWN, rm.Route("Static route", ("192.0.2.1",)), None))
    kept = rm._ordered_changes(changes, {("", "198.51.100.3/32"): ""})
    assert [c.prefix for c in kept] == ["198.51.100.3/32", "0.0.0.0/0"]


# ── Storage: the capture path end to end ─────────────────────────────────────


async def _host(device_type: str = "cisco_ios") -> tuple[int, int]:
    await db.init_db()
    group_id = await db.create_group("route-monitor")
    host_id = await db.add_host(group_id, "edge-r1", "192.0.2.50", device_type)
    return group_id, host_id


async def _open(host_id: int) -> dict[str, dict]:
    return {a["dedup_key"]: a for a in await db.get_monitoring_alerts(host_id, acknowledged=False)}


async def test_capture_records_history_and_raises_and_clears_alerts():
    group_id, host_id = await _host()
    await db.replace_route_watches([{"prefix": BGP, "vrf": ""}], group_id=group_id, created_by="t")
    # The first capture: nothing to compare with.
    assert await route_capture.store_route_snapshot(host_id, TABLE, 5) == (True, None)
    assert await db.list_route_changes(host_id) == []
    # The default route is withdrawn and the watched BGP route moves.
    second = TABLE.replace(DEFAULT_LINE, "").replace("via 192.0.2.10", "via 192.0.2.11")
    written, previous = await route_capture.store_route_snapshot(host_id, second, 4)
    assert written and previous is not None
    changes = await db.list_route_changes(host_id)
    assert {(c["prefix"], c["change"]) for c in changes} == {("0.0.0.0/0", "withdrawn"), (BGP, "changed")}
    moved = next(c for c in changes if c["prefix"] == BGP)
    assert (moved["next_hops_before"], moved["next_hops_after"], moved["changed_at"].endswith("Z")) == (
        "192.0.2.10",
        "192.0.2.11",
        True,
    )
    alerts = await _open(host_id)
    default_key = rm.alert_key(host_id, rm.WITHDRAWN_METRIC, "", "0.0.0.0/0")
    hop_key = rm.alert_key(host_id, rm.NEXT_HOP_METRIC, "", BGP)
    assert set(alerts) == {default_key, hop_key}
    assert alerts[default_key]["severity"] == "critical" and alerts[default_key]["metric"] == "route_withdrawn"
    # The memory is saved for a restart.
    stored = {(r["scope"], r["item_key"]) for r in await db.load_health_memory() if int(r["host_id"]) == host_id}
    assert ("route_table:next_hop", f"|{BGP}") in stored
    # An unchanged read changes nothing.
    assert (await route_capture.store_route_snapshot(host_id, second, 4))[0] is False
    assert set(await _open(host_id)) == {default_key, hop_key}
    # Both back: both resolved, and the diff over the window is empty.
    await route_capture.store_route_snapshot(host_id, TABLE, 5)
    assert await _open(host_id) == {}
    assert len(await db.list_route_changes(host_id)) == 4
    assert len(await db.list_route_changes(host_id, prefix=BGP)) == 2
    # Retention.
    assert await db.purge_route_changes(30) == 0
    db_conn = await db.get_db()
    try:
        await db_conn.execute("UPDATE route_changes SET changed_at = NOW() - INTERVAL '40 days'")
        await db_conn.commit()
    finally:
        await db_conn.close()
    assert await db.purge_route_changes(30) == 4


async def test_suppression_and_the_setting_off(monkeypatch):
    group_id, host_id = await _host()
    await db.create_alert_suppression("routes", "2999-01-01 00:00:00", host_id=host_id, metric=rm.WITHDRAWN_METRIC)
    await route_capture.store_route_snapshot(host_id, TABLE, 5)
    await route_capture.store_route_snapshot(host_id, TABLE.replace(DEFAULT_LINE, ""), 4)
    assert await _open(host_id) == {}
    assert len(await db.list_route_changes(host_id)) == 1
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_monitoring_enabled", False)
    await route_capture.store_route_snapshot(host_id, TABLE, 5)
    assert len(await db.list_route_changes(host_id)) == 1


async def test_poll_path_counts_its_alerts_and_unparsed_platforms_use_the_count(monkeypatch):
    monkeypatch.setitem(rm.state.MONITORING_CONFIG, "route_churn_threshold", 5)
    _group_id, host_id = await _host("paloalto_panos")
    host = await db.get_host(host_id)
    assert await rm.process_capture(host_id, "routes v1", 100, None, True, host=host) == 0
    previous = {"route_count": 100, "routes_text": "routes v1"}
    assert await rm.process_capture(host_id, "routes v2", 90, previous, True, host=host) == 1
    [churn] = (await _open(host_id)).values()
    assert churn["metric"] == "route_churn" and churn["message"] == "Route table changed: 100 -> 90 routes"


async def test_watch_recheck_raises_at_once_and_resolves_unwatched():
    group_id, host_id = await _host()
    await route_capture.store_route_snapshot(host_id, TABLE, 5)
    host = await db.get_host(host_id)
    await db.replace_route_watches([{"prefix": "192.0.2.128/25", "vrf": ""}], host_id=host_id)
    assert await rm.recheck_watches(host) == 1
    key = rm.alert_key(host_id, rm.WITHDRAWN_METRIC, "", "192.0.2.128/25")
    assert set(await _open(host_id)) == {key}
    await db.replace_route_watches([], host_id=host_id)
    assert await rm.recheck_watches(host) == 0
    assert await _open(host_id) == {}
    watches = await db.list_route_watches_for_host(host_id, group_id)
    assert watches == []
    with pytest.raises(ValueError):
        await db.list_route_watches()


# ── API ──────────────────────────────────────────────────────────────────────


def test_route_endpoints_and_scope(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group = int(admin.post("/api/inventory", json={"name": "routes-east"}).json()["id"])
    other_group = int(admin.post("/api/inventory", json={"name": "routes-west"}).json()["id"])
    host_id = int(
        admin.post(
            f"/api/inventory/{group}/hosts",
            json={"hostname": "edge-r2", "ip_address": "192.0.2.61", "device_type": "cisco_xe"},
        ).json()["id"]
    )
    base = f"/api/monitoring/hosts/{host_id}"

    empty = admin.get(f"{base}/routes")
    assert empty.status_code == 200, empty.text
    assert (empty.json()["applies"], empty.json()["parsed"], empty.json()["routes"]) == (True, False, [])

    async def _capture(text: str, count: int):
        await route_capture.store_route_snapshot(host_id, text, count)

    asyncio.run(_capture(TABLE, 5))
    asyncio.run(_capture(TABLE.replace("via 192.0.2.10", "via 192.0.2.11"), 5))

    table = admin.get(f"{base}/routes").json()
    assert table["parsed"] and table["complete"] and table["total"] == 5
    bgp = next(r for r in table["routes"] if r["prefix"] == BGP)
    assert (bgp["protocol"], bgp["next_hops"], bgp["distance"], bgp["watched"]) == ("BGP", ["192.0.2.11"], 20, False)
    assert admin.get(f"{base}/routes", params={"q": "ospf"}).json()["total"] == 2

    history = admin.get(f"{base}/routes/history").json()["changes"]
    assert [(c["prefix"], c["change"]) for c in history] == [(BGP, "changed")]
    assert history[0]["before"]["next_hops"] == ["192.0.2.10"]
    assert admin.get(f"{base}/routes/history", params={"prefix": "203.0.113.0/25"}).json()["changes"] == []
    assert admin.get(f"{base}/routes/history", params={"prefix": "nope"}).status_code == 400
    assert admin.get(f"{base}/routes/history", params={"since": "yesterday"}).status_code == 400

    yesterday = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    diff = admin.get(f"{base}/routes/diff", params={"since": yesterday})
    assert diff.status_code == 200, diff.text
    assert [(d["prefix"], d["change"]) for d in diff.json()["diff"]] == [(BGP, "changed")]
    assert diff.json()["changes_read"] == 1
    assert admin.get(f"{base}/routes/diff", params={"since": "2999-01-01T00:00:00Z"}).status_code == 400
    assert admin.get(f"{base}/routes/diff", params={"since": "2000-01-01T00:00:00Z"}).status_code == 400
    # No since: the last day.
    assert [d["prefix"] for d in admin.get(f"{base}/routes/diff").json()["diff"]] == [BGP]

    put = admin.put(
        f"{base}/route-watches",
        json={"watches": [{"prefix": BGP, "expected_next_hop": "192.0.2.10"}, {"prefix": "default"}]},
    )
    assert put.status_code == 200, put.text
    assert [w["prefix"] for w in put.json()["watches"]] == ["0.0.0.0/0", BGP]
    alerts = admin.get("/api/monitoring/alerts", params={"metric": "route_next_hop_changed"}).json()
    assert any(a["host_id"] == host_id for a in alerts)
    assert admin.put(f"{base}/route-watches", json={"watches": [{"prefix": "x"}]}).status_code == 400
    assert admin.put(f"{base}/route-watches", json={}).status_code == 400

    group_put = admin.put(
        f"/api/monitoring/groups/{group}/route-watches", json={"watches": [{"prefix": "192.0.2.0/24"}]}
    )
    assert group_put.status_code == 200, group_put.text
    watches = admin.get(f"{base}/route-watches").json()
    assert [w["prefix"] for w in watches["group_watches"]] == ["192.0.2.0/24"]
    assert watches["group_id"] == group and watches["default_route_alert"] is True
    assert [w["prefix"] for w in admin.get(f"/api/monitoring/groups/{group}/route-watches").json()["watches"]] == [
        "192.0.2.0/24"
    ]

    # A caller scoped to the other group sees neither the host nor the group.
    user = user_client(admin, "routes-reader", features=["monitoring"], read_groups=[other_group])
    for path in (f"{base}/routes", f"{base}/routes/history", f"{base}/route-watches"):
        assert user.get(path).status_code == 404, path
    assert user.get(f"/api/monitoring/groups/{group}/route-watches").status_code == 404
    assert user.get(f"/api/monitoring/groups/{other_group}/route-watches").status_code == 200
    assert user.put(f"/api/monitoring/groups/{other_group}/route-watches", json={"watches": []}).status_code == 403
