"""Custom OID profiles read by the monitoring poll (netcontrol/custom_oids.py):
validation at save, which profiles apply to a host, the GETs of the poll,
gauge and counter values, the metric samples and rollups, alert rules on a
custom metric, and the admin-only writes. Invented hosts and public MIB-II
OIDs only."""

from __future__ import annotations

import json

import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.monitoring as monitoring
import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol import custom_oids, snmp_health
from netcontrol.routes import reporting

import pg_raw
from mcp_helpers import admin_client, user_client
from snmp_health_fakes import NO_SUCH, SYS_UPTIME, Agent, poll

TCP_ESTAB = "1.3.6.1.2.1.6.9.0"  # tcpCurrEstab (gauge)
UDP_IN = "1.3.6.1.2.1.7.1.0"  # udpInDatagrams (counter)
IP_FORWARDING = "1.3.6.1.2.1.4.1.0"  # ipForwarding


def _entry(oid: str, name: str, kind: str = "gauge", label: str = "") -> dict:
    return {"oid": oid, "metric_name": name, "label": label, "type": kind}


def _profile(device_type: str = "", vendor: str = "", entries: tuple = ()) -> custom_oids.Profile:
    return custom_oids.Profile(id=1, vendor=vendor, device_type=device_type, entries=entries)


@pytest.fixture(autouse=True)
def _fresh_state():
    custom_oids.clear_cache()
    custom_oids._COUNTERS.clear()
    yield
    custom_oids.clear_cache()
    custom_oids._COUNTERS.clear()


async def _clear_profiles() -> None:
    await db.init_db()
    await pg_raw.execute("DELETE FROM custom_oid_profiles")


# ── Validation ───────────────────────────────────────────────────────────────


def test_valid_entries_are_normalized():
    entries = custom_oids.parse_entries(
        json.dumps([{"oid": "." + TCP_ESTAB, "metric_name": "tcp_estab"}, _entry(UDP_IN, "udp_in", "counter", "UDP")])
    )
    assert [(e.oid, e.metric_name, e.type, e.label) for e in entries] == [
        (TCP_ESTAB, "tcp_estab", "gauge", ""),
        (UDP_IN, "udp_in", "counter", "UDP"),
    ]
    assert entries[0].metric == "custom_tcp_estab"
    stored = json.loads(custom_oids.entries_json(entries))
    assert stored[0] == {"oid": TCP_ESTAB, "metric_name": "tcp_estab", "label": "", "type": "gauge"}
    assert custom_oids.parse_entries("[]") == []

    full = {
        "oid": IF_IN,
        "metric_name": "if_in_mbps",
        "label": "In",
        "type": "counter",
        "table": True,
        "label_oid": "." + IF_DESCR,
        "aggregate": "sum",
        "transform": " x * 8 / 1000000 ",
    }
    enum = {**_entry(IP_FORWARDING, "fwd", "enum"), "enum": {"01": "forwarding", "2": "notForwarding"}}
    parsed = custom_oids.parse_entries([full, enum, _entry("1.3.6.1.2.1.1.5.0", "name", "text")])
    assert json.loads(custom_oids.entries_json(parsed)) == [
        {**full, "label_oid": IF_DESCR, "transform": "x * 8 / 1000000"},
        {**enum, "enum": {"1": "forwarding", "2": "notForwarding"}},
        _entry("1.3.6.1.2.1.1.5.0", "name", "text"),
    ]


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("not json", "valid JSON"),
        ('{"oid": "1.3"}', "JSON list"),
        ('["1.3.6"]', "must be an object"),
        (json.dumps([_entry("1.3.6.x", "a")]), "dotted numeric"),
        (json.dumps([_entry("", "a")]), "dotted numeric"),
        (json.dumps([_entry("1", "a")]), "dotted numeric"),
        (json.dumps([_entry(TCP_ESTAB, "Bad-Name")]), "metric_name"),
        (json.dumps([_entry(TCP_ESTAB, "9lives")]), "metric_name"),
        (json.dumps([_entry(TCP_ESTAB, "a" * 49)]), "metric_name"),
        (json.dumps([_entry(TCP_ESTAB, "a", "histogram")]), "type must be one of"),
        (json.dumps([_entry(TCP_ESTAB, "a"), _entry(UDP_IN, "a")]), "used twice"),
        (json.dumps([_entry(TCP_ESTAB, "a", label="x" * 101)]), "label"),
        (json.dumps([_entry(f"1.3.6.1.2.1.6.{i}.0", f"m{i}") for i in range(51)]), "at most 50"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "transform": "__import__('os')"}]), "transform"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "transform": "x.real"}]), "transform"),
        (json.dumps([{**_entry(TCP_ESTAB, "a", "text"), "transform": "x * 2"}]), "gauge or a counter"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "label_oid": IP_FORWARDING}]), "table entry only"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "table": "yes"}]), "true or false"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "table": True, "aggregate": "median"}]), "aggregate"),
        (json.dumps([{**_entry(TCP_ESTAB, "a", "enum"), "enum": {"up": "1"}}]), "whole numbers"),
        (json.dumps([{**_entry(TCP_ESTAB, "a"), "enum": {"1": "up"}}]), "enum entry only"),
    ],
)
def test_invalid_entries_are_refused(raw, reason):
    with pytest.raises(ValueError, match=reason):
        custom_oids.parse_entries(raw)


def test_alert_rule_metric_validation():
    assert monitoring._validate_alert_rule_fields({"metric": "custom_tcp_estab"})["metric"] == "custom_tcp_estab"
    with pytest.raises(HTTPException) as exc:
        monitoring._validate_alert_rule_fields({"metric": "custom_Bad-Name"})
    assert exc.value.status_code == 400
    # Built-in metrics are unchanged.
    assert monitoring._validate_alert_rule_fields({"metric": "cpu"})["metric"] == "cpu"


# ── Matching ─────────────────────────────────────────────────────────────────


def test_matching_by_assignment():
    assigned = custom_oids.Profile(
        id=1, vendor="", device_type="", entries=(), host_ids=frozenset({5}), group_ids=frozenset({9})
    )
    assert custom_oids.profile_applies(assigned, "cisco_ios", "Cisco", host_id=5, group_id=1)
    assert custom_oids.profile_applies(assigned, "juniper", "Juniper", host_id=6, group_id=9)
    assert not custom_oids.profile_applies(assigned, "cisco_ios", "Cisco", host_id=6, group_id=1)
    assert not custom_oids.profile_applies(assigned, "cisco_ios", "Cisco")
    # A device type still narrows an assigned profile.
    narrowed = custom_oids.Profile(id=2, vendor="", device_type="juniper", entries=(), group_ids=frozenset({9}))
    assert not custom_oids.profile_applies(narrowed, "cisco_ios", "Cisco", host_id=6, group_id=9)
    assert custom_oids.profile_applies(narrowed, "juniper", "Juniper", host_id=6, group_id=9)


def test_matching_by_device_type_then_vendor_then_everyone():
    by_type = _profile(device_type="Cisco_IOS", vendor="Juniper")
    assert custom_oids.profile_applies(by_type, "cisco_ios", "Cisco")
    assert custom_oids.profile_applies(by_type, "cisco_ios_telnet", "Cisco")
    # The device type wins: its vendor is not looked at.
    assert not custom_oids.profile_applies(by_type, "juniper", "Juniper")

    by_vendor = _profile(vendor=" juniper ")
    assert custom_oids.profile_applies(by_vendor, "juniper_junos", "Juniper")
    assert not custom_oids.profile_applies(by_vendor, "cisco_ios", "Cisco")

    everyone = _profile()
    assert custom_oids.profile_applies(everyone, "arista_eos", "Arista")
    assert custom_oids.profile_applies(everyone, "", "Generic")


async def test_entries_for_host_skips_invalid_profiles_dedups_and_caps():
    await _clear_profiles()
    await db.create_custom_oid_profile(name="broken", oids_json='[{"oid": "x"}]')
    await db.create_custom_oid_profile(
        name="all", oids_json=json.dumps([_entry(TCP_ESTAB, "tcp_estab"), _entry(UDP_IN, "udp_in", "counter")])
    )
    await db.create_custom_oid_profile(
        name="juniper", vendor="Juniper", oids_json=json.dumps([_entry(IP_FORWARDING, "tcp_estab")])
    )
    await db.create_custom_oid_profile(
        name="ios", device_type="cisco_ios", oids_json=json.dumps([_entry(IP_FORWARDING, "ip_forwarding")])
    )
    entries = await custom_oids.entries_for_host("juniper", "Juniper")
    # The first profile (by id) that names tcp_estab keeps it.
    assert [(e.oid, e.metric_name) for e in entries] == [(TCP_ESTAB, "tcp_estab"), (UDP_IN, "udp_in")]
    ios = await custom_oids.entries_for_host("cisco_ios", "Cisco")
    assert [e.metric_name for e in ios] == ["tcp_estab", "udp_in", "ip_forwarding"]

    # Cached: a profile written behind the API is not seen until the cache
    # is cleared (the API clears it on every write).
    await db.create_custom_oid_profile(name="late", oids_json=json.dumps([_entry(IP_FORWARDING, "late_one")]))
    assert len(await custom_oids.entries_for_host("arista_eos", "Arista")) == 2
    custom_oids.clear_cache()
    assert len(await custom_oids.entries_for_host("arista_eos", "Arista")) == 3


async def test_entries_per_host_are_capped(monkeypatch):
    await _clear_profiles()
    for p in range(3):
        oids = [_entry(f"1.3.6.1.2.1.6.{i}.0", f"p{p}_m{i}") for i in range(50)]
        await db.create_custom_oid_profile(name=f"big{p}", oids_json=json.dumps(oids))
    entries = await custom_oids.entries_for_host("cisco_ios", "Cisco")
    assert len(entries) == custom_oids.MAX_OIDS_PER_HOST


# ── Values ───────────────────────────────────────────────────────────────────


def _scalars(host_id, entries, answers, now):
    read = custom_oids.CustomRead()
    custom_oids.scalar_values(host_id, entries, answers, now, read)
    return read.metrics


def test_gauge_and_counter_values():
    gauge = custom_oids.OidEntry(TCP_ESTAB, "tcp_estab", "", "gauge")
    text = custom_oids.OidEntry(IP_FORWARDING, "text_value", "", "gauge")
    counter = custom_oids.OidEntry(UDP_IN, "udp_in", "", "counter")
    entries = [gauge, text, counter]

    first = _scalars(7, entries, {TCP_ESTAB: 12, IP_FORWARDING: "12.5", UDP_IN: 1000}, 100.0)
    # A counter has no rate at its first reading.
    assert first == {"custom_tcp_estab": 12.0, "custom_text_value": 12.5}

    second = _scalars(7, entries, {TCP_ESTAB: NO_SUCH, IP_FORWARDING: "n/a", UDP_IN: 4000}, 400.0)
    # A missing instance and a value that is not a number are skipped.
    assert second == {"custom_udp_in": 10.0}

    # A 32-bit wrap is a delta; a reset (a 64-bit value going back) is none.
    custom_oids._COUNTERS[(7, "custom_udp_in", UDP_IN)] = (2**32 - 1000, 400.0)
    assert _scalars(7, [counter], {UDP_IN: 3000}, 500.0) == {"custom_udp_in": 40.0}
    custom_oids._COUNTERS[(7, "custom_udp_in", UDP_IN)] = (5_000_000_000, 500.0)
    assert _scalars(7, [counter], {UDP_IN: 10}, 600.0) == {}
    # Another host keeps its own previous reading.
    assert _scalars(8, [counter], {UDP_IN: 10}, 600.0) == {}


def test_transform_enum_and_text_values():
    scaled = custom_oids.OidEntry(TCP_ESTAB, "scaled", "", "gauge", transform="x / 100")
    rate = custom_oids.OidEntry(UDP_IN, "mbps", "", "counter", transform="x * 8 / 1000000")
    state = custom_oids.OidEntry(
        IP_FORWARDING, "forwarding", "", "enum", enum={"1": "forwarding", "2": "notForwarding"}
    )
    name = custom_oids.OidEntry("1.3.6.1.2.1.1.5.0", "sys_name", "", "text")
    entries = [scaled, rate, state, name]
    read = custom_oids.CustomRead()
    answers = {TCP_ESTAB: 1250, UDP_IN: 0, IP_FORWARDING: 2, "1.3.6.1.2.1.1.5.0": "edge-a.example.com"}
    custom_oids.scalar_values(7, entries, answers, 100.0, read)
    assert read.metrics == {"custom_scaled": 12.5, "custom_forwarding": 2.0}
    assert read.values == [
        ["custom_scaled", "", 12.5, None],
        ["custom_forwarding", "", 2.0, "notForwarding"],
        ["custom_sys_name", "", None, "edge-a.example.com"],
    ]
    later = custom_oids.CustomRead()
    custom_oids.scalar_values(7, [rate, state], {UDP_IN: 1_000_000, IP_FORWARDING: 7}, 200.0, later)
    # 1,000,000 bytes in 100 s is 80,000 bit/s: 0.08 Mbit/s. A number the
    # enum does not name is shown as the number.
    assert later.values == [["custom_mbps", "", 0.08, None], ["custom_forwarding", "", 7.0, "7"]]
    # A transform that cannot be evaluated (division by zero) stores nothing.
    broken = custom_oids.OidEntry(TCP_ESTAB, "broken", "", "gauge", transform="x / (x - x)")
    assert _scalars(7, [broken], {TCP_ESTAB: 3}, 300.0) == {}


IF_DESCR = "1.3.6.1.2.1.2.2.1.2"
IF_IN = "1.3.6.1.2.1.2.2.1.10"
IF_OPER = "1.3.6.1.2.1.2.2.1.8"


async def test_tables_are_walked_with_row_labels_and_aggregated():
    rows = {
        f"{IF_DESCR}.1": "uplink",
        f"{IF_DESCR}.2": "access",
        f"{IF_DESCR}.3": "access",
        f"{IF_IN}.1": 1000,
        f"{IF_IN}.2": 2000,
        f"{IF_IN}.3": 3000,
        f"{IF_OPER}.1": 1,
        f"{IF_OPER}.2": 2,
    }
    agent = Agent(rows)
    octets = custom_oids.OidEntry(IF_IN, "if_in", "In", "counter", table=True, label_oid=IF_DESCR, aggregate="sum")
    oper = custom_oids.OidEntry(
        IF_OPER, "if_oper", "", "enum", table=True, enum={"1": "up", "2": "down"}, aggregate="max"
    )
    first = await custom_oids.read_entries(7, [octets, oper], agent.get, agent.walk_table)
    # A counter table has no rate at its first reading; the enum rows do,
    # named by their index (no label column), and the rule value is the
    # highest.
    assert first["custom_metrics"] == {"custom_if_oper": 2.0}
    assert first["custom_values"] == [["custom_if_oper", "1", 1.0, "up"], ["custom_if_oper", "2", 2.0, "down"]]
    assert agent.gets == []  # no scalar: no GET

    for index in ("1", "2", "3"):
        # Each row's previous reading: 1000 octets and 10 seconds ago.
        key = (7, "custom_if_in", f"{IF_IN}.{index}")
        count, at = custom_oids._COUNTERS[key]
        custom_oids._COUNTERS[key] = (count - 1000, at - 10)
    second = await custom_oids.read_entries(7, [octets], agent.get, agent.walk_table)
    by_row = {row: value for _metric, row, value, _text in second["custom_values"]}
    # Two rows share the label "access": each gets its index after it.
    assert set(by_row) == {"uplink", "access (2)", "access (3)"}
    assert all(value == pytest.approx(100.0, rel=0.05) for value in by_row.values())
    assert second["custom_metrics"]["custom_if_in"] == pytest.approx(sum(by_row.values()))

    # A walk cut short (a timeout) gives no rows; one cut at the row cap
    # keeps the rows it read.
    cut = Agent(rows, cut={IF_OPER})
    assert await custom_oids.read_entries(7, [oper], cut.get, cut.walk_table) == {}
    big = Agent({f"{IF_OPER}.{i}": 1 for i in range(1, custom_oids.MAX_TABLE_ROWS + 50)})
    capped = await custom_oids.read_entries(8, [oper], big.get, big.walk_table)
    assert len(capped["custom_values"]) == custom_oids.MAX_TABLE_ROWS


async def test_read_for_host_chunks_its_gets_and_never_raises():
    await _clear_profiles()
    oids = [_entry(f"1.3.6.1.2.1.6.{i}.0", f"m{i}") for i in range(1, 46)]
    await db.create_custom_oid_profile(name="many", oids_json=json.dumps(oids))
    host = {"id": 1, "group_id": None}
    agent = Agent({}, {f"1.3.6.1.2.1.6.{i}.0": i for i in range(1, 46)})
    values = (await custom_oids.read_for_host(host, "cisco_ios", "Cisco", agent.get))["custom_metrics"]
    assert values == {f"custom_m{i}": float(i) for i in range(1, 46)}
    assert [len(g) for g in agent.gets] == [snmp_health.OIDS_PER_GET, snmp_health.OIDS_PER_GET, 5]

    silent = Agent({}, silent_gets=True)
    assert await custom_oids.read_for_host(host, "cisco_ios", "Cisco", silent.get) == {}
    assert len(silent.gets) == 1  # the read stops at the first unanswered request

    async def broken(_oids):
        raise RuntimeError("agent went away")

    assert await custom_oids.read_for_host(host, "cisco_ios", "Cisco", broken) == {}

    # A remote poller's host reads the entries its work gave it, not the profiles.
    remote = {"id": 1, custom_oids.REMOTE_ENTRIES_KEY: [custom_oids.OidEntry(TCP_ESTAB, "tcp", "", "gauge")]}
    agent = Agent({}, {TCP_ESTAB: 5})
    assert (await custom_oids.read_for_host(remote, "cisco_ios", "Cisco", agent.get))["custom_metrics"] == {
        "custom_tcp": 5.0
    }


# ── The poll, the samples, the rollups and alert rules ───────────────────────


async def test_poll_reads_custom_oids_and_stores_samples(monkeypatch):
    await _clear_profiles()
    await db.create_custom_oid_profile(
        name="tcp", vendor="Juniper", oids_json=json.dumps([_entry(TCP_ESTAB, "tcp_estab")])
    )
    await db.create_custom_oid_profile(
        name="ios only", device_type="cisco_ios", oids_json=json.dumps([_entry(IP_FORWARDING, "ip_forwarding")])
    )
    group_id = await db.create_group("custom-oid-test")
    host_id = await db.add_host(group_id, "edge-a", "192.0.2.91", "juniper")
    host = await db.get_host(host_id)
    agent = Agent({SYS_UPTIME + ".0": 12345}, {TCP_ESTAB: 42})

    result = await poll(monkeypatch, host, agent)

    assert result["custom_metrics"] == {"custom_tcp_estab": 42.0}
    assert TCP_ESTAB in agent.asked()
    assert IP_FORWARDING not in agent.asked()  # the cisco_ios profile does not apply
    assert monitoring._metric_value_from_poll(result, "custom_tcp_estab") == 42.0
    assert monitoring._metric_value_from_poll(result, "custom_not_read") is None

    await metrics_engine.emit_metric_samples_from_poll(result)
    rows = await pg_raw.fetch(
        "SELECT metric_name, labels_json, value FROM metric_samples WHERE host_id = $1 AND metric_name LIKE 'custom%'",
        host_id,
    )
    assert [(r["metric_name"], r["labels_json"], r["value"]) for r in rows] == [("custom_tcp_estab", "{}", 42.0)]

    # The rollups take every custom_ metric (the prefix is matched literally).
    await db.create_metric_samples_batch([(host_id, "customXtcp", "{}", 1.0)])
    await metrics_engine._downsample_window(
        "hourly", "2000-01-01 00:00:00", "2999-01-01 00:00:00", history_checked=True
    )
    rolled = await pg_raw.fetch(
        "SELECT metric_name FROM metric_rollups WHERE host_id = $1 AND metric_name LIKE 'custom%'", host_id
    )
    assert [r["metric_name"] for r in rolled] == ["custom_tcp_estab"]


async def test_poll_without_profiles_asks_nothing_extra(monkeypatch):
    await _clear_profiles()
    group_id = await db.create_group("custom-oid-none")
    host_id = await db.add_host(group_id, "edge-b", "192.0.2.92", "juniper")
    agent = Agent({SYS_UPTIME + ".0": 12345})
    result = await poll(monkeypatch, await db.get_host(host_id), agent)
    assert "custom_metrics" not in result
    assert TCP_ESTAB not in agent.asked()


# ── The API ──────────────────────────────────────────────────────────────────


def test_profile_writes_are_on_the_admin_router():
    def routes(router) -> set:
        return {(m, r.path) for r in router.routes for m in getattr(r, "methods", set()) or set()}

    admin, public = routes(reporting.oid_profiles_admin_router), routes(reporting.oid_profiles_router)
    for method, path in (
        ("POST", "/api/oid-profiles"),
        ("PUT", "/api/oid-profiles/{profile_id}"),
        ("DELETE", "/api/oid-profiles/{profile_id}"),
    ):
        assert (method, path) in admin
        assert (method, path) not in public
    assert ("GET", "/api/oid-profiles") in public


def test_api_validates_and_needs_admin(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    body = {"name": "tcp", "vendor": "Juniper", "oids_json": json.dumps([_entry("." + TCP_ESTAB, "tcp_estab")])}

    bad = admin.post("/api/oid-profiles", json={**body, "oids_json": json.dumps([_entry(TCP_ESTAB, "Bad")])})
    assert bad.status_code == 400, bad.text
    assert admin.post("/api/oid-profiles", json={**body, "name": "  "}).status_code == 400

    created = admin.post("/api/oid-profiles", json=body)
    assert created.status_code == 201, created.text
    profile = created.json()
    assert json.loads(profile["oids_json"])[0]["oid"] == TCP_ESTAB  # stored as validated

    writer = user_client(admin, "oid-writer", features=["monitoring", "monitoring.write"])
    assert writer.get("/api/oid-profiles").status_code == 200
    assert writer.post("/api/oid-profiles", json=body).status_code == 403
    assert writer.put(f"/api/oid-profiles/{profile['id']}", json={"name": "x"}).status_code == 403
    assert writer.delete(f"/api/oid-profiles/{profile['id']}").status_code == 403

    updated = admin.put(f"/api/oid-profiles/{profile['id']}", json={"oids_json": "[1]"})
    assert updated.status_code == 400
    assert admin.delete(f"/api/oid-profiles/{profile['id']}").status_code == 200


# ── Tables in the poll, assignment, the latest values ────────────────────────


async def test_poll_reads_assigned_tables_and_stores_row_samples_and_latest_values(monkeypatch):
    await _clear_profiles()
    await pg_raw.execute("DELETE FROM custom_oid_values")
    group_id = await db.create_group("custom-oid-table")
    host_id = await db.add_host(group_id, "edge-t", "192.0.2.93", "juniper")
    other_id = await db.add_host(group_id, "edge-u", "192.0.2.94", "juniper")
    entries = [
        {**_entry(IF_OPER, "if_oper", "enum", "Oper"), "table": True, "label_oid": IF_DESCR, "enum": {"1": "up"}},
        _entry("1.3.6.1.2.1.1.5.0", "sys_name", "text", "Name"),
    ]
    await db.create_custom_oid_profile(
        name="assigned", oids_json=json.dumps(entries), host_ids_json=json.dumps([host_id])
    )
    rows = {
        SYS_UPTIME + ".0": 12345,
        f"{IF_DESCR}.1": "uplink",
        f"{IF_DESCR}.2": "spare",
        f"{IF_OPER}.1": 1,
        f"{IF_OPER}.2": 2,
    }
    host = await db.get_host(host_id)
    result = await poll(monkeypatch, host, Agent(dict(rows), {"1.3.6.1.2.1.1.5.0": "edge-t"}))
    assert result["custom_metrics"] == {"custom_if_oper": 2.0}
    assert monitoring._metric_value_from_poll(result, "custom_if_oper") == 2.0
    assert sorted(result["custom_values"]) == [
        ["custom_if_oper", "spare", 2.0, "2"],
        ["custom_if_oper", "uplink", 1.0, "up"],
        ["custom_sys_name", "", None, "edge-t"],
    ]
    # The other host of the group is not assigned.
    other = await poll(monkeypatch, await db.get_host(other_id), Agent(dict(rows)))
    assert "custom_values" not in other

    await metrics_engine.emit_metric_samples_from_poll(result)
    samples = await pg_raw.fetch(
        "SELECT labels_json, value FROM metric_samples WHERE host_id = $1 AND metric_name = 'custom_if_oper' "
        "ORDER BY value",
        host_id,
    )
    assert [(json.loads(r["labels_json"]), r["value"]) for r in samples] == [
        ({"row": "uplink"}, 1.0),
        ({"row": "spare"}, 2.0),
    ]

    await custom_oids.store_latest(host_id, result, "2026-01-01 00:00:00")
    stored = await db.get_custom_oid_values(host_id)
    assert [(r["metric"], r["row_label"], r["label"], r["num_value"], r["text_value"]) for r in stored] == [
        ("custom_if_oper", "spare", "Oper", 2.0, "2"),
        ("custom_if_oper", "uplink", "Oper", 1.0, "up"),
        ("custom_sys_name", "", "Name", None, "edge-t"),
    ]
    # A failed poll keeps them; an ok poll that read none clears them; a
    # profile change drops the values of the metrics no profile names.
    await custom_oids.store_latest(host_id, {"poll_status": "error"})
    assert len(await db.get_custom_oid_values(host_id)) == 3
    await custom_oids.store_latest(host_id, result)
    await pg_raw.execute("DELETE FROM custom_oid_profiles")
    await custom_oids.prune_values()
    assert await db.get_custom_oid_values(host_id) == []
    await custom_oids.store_latest(host_id, {**result, "custom_values": [["custom_sys_name", "", None, "x"]]})
    await custom_oids.store_latest(host_id, {"poll_status": "ok"})
    assert await db.get_custom_oid_values(host_id) == []


# ── MIBs, names and the walk tool ────────────────────────────────────────────

EXAMPLE_MIB = """
EXAMPLE-FAN-MIB DEFINITIONS ::= BEGIN
IMPORTS MODULE-IDENTITY, OBJECT-TYPE, Integer32, enterprises FROM SNMPv2-SMI;
exampleFanMIB MODULE-IDENTITY
    LAST-UPDATED "202601010000Z"
    ORGANIZATION "Example"
    DESCRIPTION "Invented for the tests"
    ::= { enterprises 64999 }
fanTable OBJECT-TYPE
    SYNTAX SEQUENCE OF FanEntry
    ::= { exampleFanMIB 1 }
fanEntry OBJECT-TYPE
    SYNTAX FanEntry
    INDEX { fanIndex }
    ::= { fanTable 1 }
FanEntry ::= SEQUENCE { fanIndex Integer32, fanName OCTET STRING, fanState INTEGER }
fanIndex OBJECT-TYPE SYNTAX Integer32 ::= { fanEntry 1 }
fanName OBJECT-TYPE SYNTAX OCTET STRING ::= { fanEntry 2 }
fanState OBJECT-TYPE SYNTAX INTEGER { ok(1), failed(2) } ::= { fanEntry 3 }
fanCount OBJECT-TYPE SYNTAX Integer32 ::= { exampleFanMIB 2 }
END
"""
FAN = "1.3.6.1.4.1.64999"


def test_mibs_names_profiles_and_the_walk(monkeypatch, request):
    import asyncio

    import netcontrol.routes.snmp as snmp_module
    import netcontrol.routes.state as state

    asyncio.run(_clear_profiles())
    asyncio.run(pg_raw.execute("DELETE FROM snmp_mibs"))
    admin = admin_client(monkeypatch, request)
    reader = user_client(admin, "mib-reader", features=["monitoring"])

    assert admin.post("/api/snmp-mibs", json={"filename": "x.txt", "content": "hello"}).status_code == 400
    assert reader.post("/api/snmp-mibs", json={"content": EXAMPLE_MIB}).status_code == 403
    uploaded = admin.post("/api/snmp-mibs", json={"filename": "../EXAMPLE-FAN-MIB.my", "content": EXAMPLE_MIB})
    assert uploaded.status_code == 201, uploaded.text
    mib = uploaded.json()
    assert mib["module"] == "EXAMPLE-FAN-MIB" and mib["filename"] == "EXAMPLE-FAN-MIB.my" and mib["unresolved"] == []
    assert [m["module"] for m in reader.get("/api/snmp-mibs").json()["mibs"]] == ["EXAMPLE-FAN-MIB"]
    found = reader.get("/api/snmp-mibs/objects", params={"q": "fanstate"}).json()["objects"]
    assert found == [
        {
            "module": "EXAMPLE-FAN-MIB",
            "name": "fanState",
            "oid": f"{FAN}.1.1.3",
            "kind": "column",
            "syntax": "INTEGER",
            "enums": {"1": "ok", "2": "failed"},
        }
    ]

    # A profile names its OIDs by name: stored as numbers, the enum's names
    # taken from the MIB; an unknown name is refused.
    entries = [
        {
            "oid": "EXAMPLE-FAN-MIB::fanState",
            "metric_name": "fan_state",
            "type": "enum",
            "table": True,
            "label_oid": "fanName",
        },
        {"oid": "fanCount.0", "metric_name": "fan_count"},
    ]
    group_id = int(admin.post("/api/inventory", json={"name": "fans"}).json()["id"])
    host = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": "fan-a", "ip_address": "192.0.2.95"})
    host_id = int(host.json()["id"])
    body = {"name": "fans", "oids_json": json.dumps(entries), "group_ids": [group_id]}
    created = admin.post("/api/oid-profiles", json=body)
    assert created.status_code == 201, created.text
    profile = created.json()
    stored = json.loads(profile["oids_json"])
    assert stored[0]["oid"] == f"{FAN}.1.1.3" and stored[0]["label_oid"] == f"{FAN}.1.1.2"
    assert stored[0]["enum"] == {"1": "ok", "2": "failed"} and stored[1]["oid"] == f"{FAN}.2.0"
    assert profile["group_ids"] == [group_id] and profile["host_ids"] == []
    bad = [{"oid": "noSuchThing", "metric_name": "x"}]
    assert admin.post("/api/oid-profiles", json={**body, "oids_json": json.dumps(bad)}).status_code == 400
    assert admin.post("/api/oid-profiles", json={**body, "host_ids": [999999]}).status_code == 400
    assert admin.post("/api/oid-profiles", json={**body, "group_ids": [0]}).status_code == 400
    cleared = admin.put(f"/api/oid-profiles/{profile['id']}", json={"group_ids": [], "host_ids": [host_id]})
    assert cleared.json()["group_ids"] == [] and cleared.json()["host_ids"] == [host_id]

    # The walk: admin only, names each row from the MIB.
    async def walk(_ip, _timeout, _cfg, oid, max_rows=500, return_errors=False, engine=None):
        rows = {f".{FAN}.1.1.3.1": 1, f".{FAN}.1.1.3.2": 2}
        return (rows, None) if return_errors else rows

    monkeypatch.setattr(snmp_module, "_snmp_walk", walk)
    monkeypatch.setattr(snmp_module, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(state, "_resolve_host_snmp_config", lambda _host: {"enabled": True})
    walk_body = {"host_id": host_id, "oid": "fanState"}
    assert reader.post("/api/oid-profiles/walk", json=walk_body).status_code == 403
    walked = admin.post("/api/oid-profiles/walk", json=walk_body)
    assert walked.status_code == 200, walked.text
    assert walked.json()["oid"] == f"{FAN}.1.1.3"
    assert walked.json()["rows"] == [
        {"oid": f"{FAN}.1.1.3.1", "value": "1", "name": "EXAMPLE-FAN-MIB::fanState.1", "enum": "ok"},
        {"oid": f"{FAN}.1.1.3.2", "value": "2", "name": "EXAMPLE-FAN-MIB::fanState.2", "enum": "failed"},
    ]
    assert admin.post("/api/oid-profiles/walk", json={**walk_body, "oid": "nothing"}).status_code == 400
    assert admin.post("/api/oid-profiles/walk", json={**walk_body, "host_id": 999999}).status_code == 404
    monkeypatch.setattr(state, "_resolve_host_snmp_config", lambda _host: {"enabled": False})
    assert admin.post("/api/oid-profiles/walk", json=walk_body).status_code == 409

    # The latest values of a host: read with monitoring.
    values = reader.get(f"/api/monitoring/hosts/{host_id}/custom-values")
    assert values.status_code == 200 and values.json() == {"host_id": host_id, "values": []}

    assert reader.delete(f"/api/snmp-mibs/{mib['id']}").status_code == 403
    assert admin.delete(f"/api/snmp-mibs/{mib['id']}").status_code == 200
    assert admin.delete(f"/api/snmp-mibs/{mib['id']}").status_code == 404
    assert reader.get("/api/snmp-mibs/objects", params={"q": "fan"}).json()["objects"] == []


def test_a_scoped_reader_sees_only_the_profiles_of_its_devices(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    mine, other = (
        int(admin.post("/api/inventory", json={"name": name}).json()["id"])
        for name in ("profiles-mine", "profiles-other")
    )
    my_host, other_host = (
        int(
            admin.post(
                f"/api/inventory/{g}/hosts", json={"hostname": f"profiles-{n}", "ip_address": f"192.0.2.{n}"}
            ).json()["id"]
        )
        for g, n in ((mine, 81), (other, 82))
    )

    def create(name: str, **assigned) -> int:
        created = admin.post(
            "/api/oid-profiles",
            json={"name": name, "oids_json": json.dumps([_entry(TCP_ESTAB, "scoped_value")]), **assigned},
        )
        assert created.status_code == 201, created.text
        return int(created.json()["id"])

    shared = create("profiles shared", group_ids=[mine, other], host_ids=[my_host, other_host])
    by_host = create("profiles by host", host_ids=[my_host])
    hidden = create("profiles hidden", group_ids=[other], host_ids=[other_host])
    everywhere = create("profiles everywhere")

    reader = user_client(admin, "profiles-scoped", features=["monitoring"], read_groups=[mine])
    listed = {p["id"]: p for p in reader.get("/api/oid-profiles").json()["profiles"]}
    assert {shared, by_host, everywhere} <= set(listed) and hidden not in listed
    for seen in (listed[shared], reader.get(f"/api/oid-profiles/{shared}").json()):
        assert (seen["group_ids"], seen["host_ids"]) == ([mine], [my_host])
    unknown = reader.get("/api/oid-profiles/999999")
    out_of_scope = reader.get(f"/api/oid-profiles/{hidden}")
    assert out_of_scope.status_code == unknown.status_code == 404
    assert out_of_scope.json() == unknown.json()
    full = admin.get(f"/api/oid-profiles/{shared}").json()
    assert (full["group_ids"], full["host_ids"]) == ([mine, other], [my_host, other_host])
