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


def test_gauge_and_counter_values():
    gauge = custom_oids.OidEntry(TCP_ESTAB, "tcp_estab", "", "gauge")
    text = custom_oids.OidEntry(IP_FORWARDING, "text_value", "", "gauge")
    counter = custom_oids.OidEntry(UDP_IN, "udp_in", "", "counter")
    entries = [gauge, text, counter]

    first = custom_oids.values_from_answers(7, entries, {TCP_ESTAB: 12, IP_FORWARDING: "12.5", UDP_IN: 1000}, 100.0)
    # A counter has no rate at its first reading.
    assert first == {"custom_tcp_estab": 12.0, "custom_text_value": 12.5}

    second = custom_oids.values_from_answers(
        7, entries, {TCP_ESTAB: NO_SUCH, IP_FORWARDING: "n/a", UDP_IN: 4000}, 400.0
    )
    # A missing instance and a value that is not a number are skipped.
    assert second == {"custom_udp_in": 10.0}

    # A 32-bit wrap is a delta; a reset (a 64-bit value going back) is none.
    custom_oids._COUNTERS[(7, "custom_udp_in", UDP_IN)] = (2**32 - 1000, 400.0)
    wrapped = custom_oids.values_from_answers(7, [counter], {UDP_IN: 3000}, 500.0)
    assert wrapped == {"custom_udp_in": 40.0}
    custom_oids._COUNTERS[(7, "custom_udp_in", UDP_IN)] = (5_000_000_000, 500.0)
    assert custom_oids.values_from_answers(7, [counter], {UDP_IN: 10}, 600.0) == {}
    # Another host keeps its own previous reading.
    assert custom_oids.values_from_answers(8, [counter], {UDP_IN: 10}, 600.0) == {}


async def test_read_for_host_chunks_its_gets_and_never_raises():
    await _clear_profiles()
    oids = [_entry(f"1.3.6.1.2.1.6.{i}.0", f"m{i}") for i in range(1, 46)]
    await db.create_custom_oid_profile(name="many", oids_json=json.dumps(oids))
    agent = Agent({}, {f"1.3.6.1.2.1.6.{i}.0": i for i in range(1, 46)})
    values = await custom_oids.read_for_host(1, "cisco_ios", "Cisco", agent.get)
    assert values == {f"custom_m{i}": float(i) for i in range(1, 46)}
    assert [len(g) for g in agent.gets] == [snmp_health.OIDS_PER_GET, snmp_health.OIDS_PER_GET, 5]

    silent = Agent({}, silent_gets=True)
    assert await custom_oids.read_for_host(1, "cisco_ios", "Cisco", silent.get) == {}
    assert len(silent.gets) == 1  # the read stops at the first unanswered request

    async def broken(_oids):
        raise RuntimeError("agent went away")

    assert await custom_oids.read_for_host(1, "cisco_ios", "Cisco", broken) == {}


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
