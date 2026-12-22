"""Flow depth: IPv6 and sampled flows, application names from the exporter's
options data and user definitions, hourly summaries past the raw records,
DSCP and AS views, and threshold alerts on a talker, application or
interface (netcontrol/routes/flow_collector.py, routes/db/flows.py).

Packets are built byte by byte here; addresses are documentation ranges.
"""

from __future__ import annotations

import socket
import struct
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import routes.database as db_module
from netcontrol.routes import flow_collector

from mcp_helpers import admin_client, user_client

EXPORTER = ("192.0.2.70", 2055)
V6_SRC = "2001:db8::10"
V6_DST = "2001:db8:1::20"


@pytest.fixture
def unscoped(monkeypatch):
    """The flow views called in process as an unrestricted caller."""
    monkeypatch.setattr(flow_collector, "_flow_scope", AsyncMock(return_value={}))


@pytest.fixture(autouse=True)
def _fresh_decoder_state():
    """Each test starts with no cached templates, samplers or names."""
    for cache in (
        flow_collector._nf9_templates,
        flow_collector._nf9_options_templates,
        flow_collector._nf9_sampling,
        flow_collector._nf9_app_names,
    ):
        cache.clear()
    flow_collector._app_names_pending.clear()
    yield
    flow_collector._app_names_pending.clear()


# ── packet builders ─────────────────────────────────────────────────────────


def _v9_packet(*flowsets: bytes) -> bytes:
    # version, count, sys_uptime, unix_secs, sequence, source id
    return struct.pack("!HHIIII", 9, len(flowsets), 0, 1_700_000_000, 1, 0) + b"".join(flowsets)


def _flowset(set_id: int, body: bytes) -> bytes:
    pad = (-(4 + len(body))) % 4
    body += b"\x00" * pad
    return struct.pack("!HH", set_id, 4 + len(body)) + body


def _v9_template(tpl_id: int, fields: list[tuple[int, int]]) -> bytes:
    specs = b"".join(struct.pack("!HH", t, n) for t, n in fields)
    return _flowset(0, struct.pack("!HH", tpl_id, len(fields)) + specs)


def _v9_options_template(tpl_id: int, scope: list[tuple[int, int]], options: list[tuple[int, int]]) -> bytes:
    scope_specs = b"".join(struct.pack("!HH", t, n) for t, n in scope)
    option_specs = b"".join(struct.pack("!HH", t, n) for t, n in options)
    return _flowset(1, struct.pack("!HHH", tpl_id, len(scope_specs), len(option_specs)) + scope_specs + option_specs)


def _app_id(engine: int, selector: int) -> bytes:
    return bytes([engine]) + selector.to_bytes(3, "big")


def _ipfix_packet(*sets: bytes) -> bytes:
    body = b"".join(sets)
    return struct.pack("!HHIII", 10, 16 + len(body), 1_700_000_000, 0, 1) + body


def _ipfix_set(set_id: int, body: bytes) -> bytes:
    return struct.pack("!HH", set_id, 4 + len(body)) + body


# ── decoding ────────────────────────────────────────────────────────────────


def test_v9_ipv6_record_with_application_id_and_dscp():
    fields = [(27, 16), (28, 16), (7, 2), (11, 2), (4, 1), (195, 1), (1, 4), (2, 4), (95, 4)]
    record = (
        socket.inet_pton(socket.AF_INET6, V6_SRC)
        + socket.inet_pton(socket.AF_INET6, V6_DST)
        + struct.pack("!HHBBII", 40000, 443, 6, 46, 9000, 6)
        + _app_id(13, 453)
    )
    pkt = _v9_packet(_v9_template(300, fields), _flowset(300, record))
    [rec] = flow_collector.parse_netflow_v9(pkt, EXPORTER)
    assert rec["src_ip"] == V6_SRC and rec["dst_ip"] == V6_DST
    assert (rec["src_port"], rec["dst_port"], rec["protocol"]) == (40000, 443, 6)
    assert (rec["bytes"], rec["packets"]) == (9000, 6)
    assert rec["application_id"] == "13:453"
    assert rec["tos"] == 46 << 2  # DSCP EF


def test_ipfix_ipv6_record():
    template = _ipfix_set(2, struct.pack("!HH", 400, 3) + struct.pack("!HHHHHH", 27, 16, 28, 16, 1, 8))
    data = _ipfix_set(
        400,
        socket.inet_pton(socket.AF_INET6, V6_SRC) + socket.inet_pton(socket.AF_INET6, V6_DST) + (77).to_bytes(8, "big"),
    )
    [rec] = flow_collector.parse_netflow_v9(_ipfix_packet(template, data), EXPORTER)
    assert (rec["flow_type"], rec["src_ip"], rec["dst_ip"], rec["bytes"]) == ("ipfix", V6_SRC, V6_DST, 77)


def test_v9_options_data_names_applications_once():
    name = b"secure-web".ljust(24, b"\x00")
    description = b"Web over TLS".ljust(32, b"\x00")
    options = _v9_options_template(310, [(1, 4)], [(95, 4), (96, 24), (94, 32)])
    data = _flowset(310, struct.pack("!I", 1) + _app_id(13, 453) + name + description)
    assert flow_collector.parse_netflow_v9(_v9_packet(options, data), EXPORTER) == []
    assert list(flow_collector._app_names_pending) == [(EXPORTER[0], "13:453", "secure-web", "Web over TLS")]
    # The same name again is not queued twice.
    flow_collector.parse_netflow_v9(_v9_packet(data), EXPORTER)
    assert len(flow_collector._app_names_pending) == 1


def test_ipfix_options_template_names_applications():
    # scope: applicationId (95); option: applicationName (96), variable length.
    template = _ipfix_set(3, struct.pack("!HHH", 410, 2, 1) + struct.pack("!HHHH", 95, 4, 96, 65535))
    data = _ipfix_set(410, _app_id(3, 80) + bytes([4]) + b"http")
    assert flow_collector.parse_netflow_v9(_ipfix_packet(template, data), EXPORTER) == []
    assert list(flow_collector._app_names_pending) == [(EXPORTER[0], "3:80", "http", "")]


def test_v9_sampler_options_scale_the_records_of_that_sampler():
    options = _v9_options_template(320, [(1, 4)], [(48, 1), (34, 4)])
    samplers = _flowset(320, struct.pack("!IBI", 1, 1, 100) + struct.pack("!IBI", 1, 2, 10))
    flows = _v9_template(321, [(8, 4), (12, 4), (1, 4), (2, 4), (48, 1)])
    data = _flowset(
        321,
        socket.inet_aton("198.51.100.1")
        + socket.inet_aton("203.0.113.1")
        + struct.pack("!IIB", 500, 5, 1)
        + socket.inet_aton("198.51.100.2")
        + socket.inet_aton("203.0.113.1")
        + struct.pack("!IIB", 500, 5, 2),
    )
    first, second = flow_collector.parse_netflow_v9(_v9_packet(options, samplers, flows, data), EXPORTER)
    assert (first["bytes"], first["packets"]) == (50000, 500)
    assert (second["bytes"], second["packets"]) == (5000, 50)
    assert flow_collector._latest_nf9_sampling_rate(EXPORTER[0]) == 100


def test_ipfix_exporter_rate_and_per_record_interval():
    options = _ipfix_set(3, struct.pack("!HHH", 420, 2, 1) + struct.pack("!HHHH", 149, 4, 305, 4))
    rate = _ipfix_set(420, struct.pack("!II", 1, 64))
    flows = _ipfix_set(2, struct.pack("!HH", 421, 3) + struct.pack("!HHHHHH", 8, 4, 1, 4, 34, 4))
    data = _ipfix_set(
        421,
        socket.inet_aton("198.51.100.3")
        + struct.pack("!II", 10, 0)
        + socket.inet_aton("198.51.100.4")
        + struct.pack("!II", 10, 4),
    )
    exporter_rate, own_rate = flow_collector.parse_netflow_v9(_ipfix_packet(options, rate, flows, data), EXPORTER)
    assert exporter_rate["bytes"] == 640  # no interval of its own: the exporter's 1:64
    assert own_rate["bytes"] == 40  # its own samplingInterval of 4 wins


def test_a_flow_template_replaces_an_options_template_of_its_id():
    flow_collector.parse_netflow_v9(_v9_packet(_v9_options_template(330, [(1, 4)], [(34, 4)])), EXPORTER)
    assert 330 in flow_collector._nf9_options_templates[EXPORTER[0]]
    flow_collector.parse_netflow_v9(_v9_packet(_v9_template(330, [(8, 4), (1, 4)])), EXPORTER)
    assert 330 not in flow_collector._nf9_options_templates[EXPORTER[0]]
    assert 330 in flow_collector._nf9_templates[EXPORTER[0]]


def test_v5_header_sampling_scales_the_records():
    header = struct.pack("!HHIIIIBBH", 5, 1, 1_000_000, 1_700_000_000, 0, 0, 0, 0, 0x4000 | 10)
    record = struct.pack(
        "!IIIHHIIIIHHBBBBHHBBH",
        struct.unpack("!I", socket.inet_aton("198.51.100.5"))[0],
        struct.unpack("!I", socket.inet_aton("203.0.113.5"))[0],
        0, 1, 2, 3, 300, 900_000, 999_000, 1000, 80, 0, 0, 6, 0, 0, 0, 0, 0, 0,
    )  # fmt: skip
    [rec] = flow_collector.parse_netflow_v5(header + record, EXPORTER)
    assert (rec["bytes"], rec["packets"]) == (3000, 30)
    assert flow_collector._latest_nf9_sampling_rate(EXPORTER[0]) == 10


def test_sflow_ipv6_header_with_traffic_class():
    eth = b"\xaa" * 6 + b"\xbb" * 6 + b"\x86\xdd"
    # version 6, traffic class 0xB8 (DSCP 46), payload 8 bytes, next header UDP
    ipv6 = (
        bytes([0x6B, 0x80, 0, 0])
        + struct.pack("!HBB", 8, 17, 64)
        + socket.inet_pton(socket.AF_INET6, V6_SRC)
        + socket.inet_pton(socket.AF_INET6, V6_DST)
    )
    udp = struct.pack("!HHHH", 5353, 53, 8, 0)
    decoded = flow_collector._decode_raw_packet_header(eth + ipv6 + udp)
    assert decoded["src_ip"] == V6_SRC and decoded["dst_ip"] == V6_DST
    assert (decoded["src_port"], decoded["dst_port"], decoded["protocol"], decoded["tos"]) == (5353, 53, 17, 0xB8)


# ── database: names, definitions, views ─────────────────────────────────────


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S+00")


async def _insert(rows: list[dict]) -> None:
    db = await db_module.get_db()
    try:
        await db.executemany(
            """INSERT INTO flow_records
               (exporter_ip, host_id, flow_type, src_ip, dst_ip, src_port, dst_port, protocol, bytes,
                packets, input_if, output_if, tos, src_as, dst_as, application_id, received_at)
               VALUES (?, ?, 'ipfix', ?, ?, 1000, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    r.get("exporter_ip", "192.0.2.70"),
                    r.get("host_id"),
                    r.get("src_ip", "198.51.100.1"),
                    r.get("dst_ip", "203.0.113.1"),
                    r.get("dst_port", 443),
                    r.get("protocol", 6),
                    r["bytes"],
                    r.get("input_if", 1),
                    r.get("output_if", 2),
                    r.get("tos", 0),
                    r.get("src_as", 0),
                    r.get("dst_as", 0),
                    r.get("application_id", ""),
                    _stamp(r.get("at") or datetime.now(UTC) - timedelta(minutes=1)),
                )
                for r in rows
            ],
        )
        await db.commit()
    finally:
        await db.close()


async def _add_host(name: str, ip: str) -> int:
    db = await db_module.get_db()
    try:
        cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES (?)", (f"group-{name}",))
        group_id = cursor.lastrowid
        cursor = await db.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, ?)", (group_id, name, ip)
        )
        await db.commit()
        return int(cursor.lastrowid)
    finally:
        await db.close()


async def test_names_from_the_exporter_and_user_definitions_name_the_applications(monkeypatch, unscoped):
    await db_module.init_db()
    flow_collector._app_names_pending.append((EXPORTER[0], "13:453", "secure-web", "Web over TLS"))
    assert await flow_collector._flush_application_names() == 1
    def_id = await db_module.create_flow_app_definition("Build cache", 6, 8000, 8100)
    await _insert(
        [
            {"bytes": 5000, "application_id": "13:453", "dst_port": 443},
            {"bytes": 3000, "dst_port": 8080},
            {"bytes": 2000, "dst_port": 8090},
            {"bytes": 1000, "dst_port": 8090, "protocol": 17},  # UDP: outside the definition
            {"bytes": 500, "application_id": "13:999"},  # no name sent
        ]
    )
    monkeypatch.setattr(flow_collector, "lookup_flow_asns", lambda ips: _no_asns())
    reply = await flow_collector.api_flow_overview(
        host_id=None, hours=1, limit=10, bucket_minutes=5, parts="top_applications", request=None
    )
    apps = {r["service_name"]: r for r in reply["top_applications"]}
    assert apps["secure-web"]["total_bytes"] == 5000
    assert apps["secure-web"]["application_source"] == "exporter"
    assert apps["secure-web"]["description"] == "Web over TLS"
    assert apps["Build cache"]["total_bytes"] == 5000  # 8080 and 8090 together
    assert apps["Build cache"]["application_source"] == "custom"
    assert apps["Build cache"]["app_key"] == f"d:{def_id}"
    assert apps["port-8090"]["protocol"] == 17
    assert apps["application 13:999"]["total_bytes"] == 500
    assert reply["source"] == "raw"


async def _no_asns():
    return {}


async def test_dscp_and_as_views(unscoped):
    await db_module.init_db()
    await _insert(
        [
            {"bytes": 700, "tos": 46 << 2, "src_as": 64500, "dst_as": 64510},
            {"bytes": 300, "tos": 0, "src_as": 64501, "dst_as": 64510},
            {"bytes": 200, "tos": 46 << 2, "src_as": 64500, "dst_as": 64511},
        ]
    )
    reply = await flow_collector.api_flow_overview(
        host_id=None, hours=1, limit=10, bucket_minutes=5, parts="top_dscp,top_src_as,top_dst_as", request=None
    )
    assert [(r["dscp"], r["dscp_name"], r["total_bytes"]) for r in reply["top_dscp"]] == [
        (46, "EF", 900),
        (0, "Default (CS0)", 300),
    ]
    assert [(r["asn"], r["total_bytes"]) for r in reply["top_src_as"]] == [(64500, 900), (64501, 300)]
    assert [(r["asn"], r["total_bytes"]) for r in reply["top_dst_as"]] == [(64510, 1000), (64511, 200)]


async def test_hourly_summaries_carry_the_views_past_the_raw_records():
    await db_module.init_db()
    host_id = await _add_host("edge-h", "192.0.2.80")
    now = datetime.now(UTC)
    rows = []
    for hours_ago, src, port, nbytes in (
        (3, "198.51.100.1", 443, 1000),
        (3, "198.51.100.2", 53, 400),
        (5, "198.51.100.1", 22, 600),
    ):
        rows.append(
            {
                "exporter_ip": "192.0.2.80",
                "host_id": host_id,
                "src_ip": src,
                "dst_port": port,
                "bytes": nbytes,
                "tos": 26 << 2,
                "src_as": 64500,
                "at": now - timedelta(hours=hours_ago, minutes=-30),
            }
        )
    await _insert(rows)

    # No cursor yet: every complete hour back to the raw retention.
    assert await db_module.summarize_flow_hours(48, now=now) >= 46
    # A second pass has nothing left to write.
    assert await db_module.summarize_flow_hours(48, now=now) == 0

    raw = await db_module.get_flow_overview(hours=24, limit=10)
    hourly = await db_module.get_flow_overview(hours=24, limit=10, raw_hours=12)
    for part in ("top_src", "top_dst", "top_applications", "top_conversations", "top_dscp", "top_src_as", "top_dst_as"):
        assert hourly[part] == raw[part], part
    assert hourly["top_interfaces"] == raw["top_interfaces"]
    assert sum(p["total_bytes"] for p in hourly["timeline"]) == 2000
    assert all(p["bucket"].endswith(":00:00") for p in hourly["timeline"])
    # The object scope applies to the summaries too.
    assert await db_module.get_flow_overview(hours=24, limit=10, raw_hours=12, group_ids=[], parts=["top_src"]) == {
        "top_src": []
    }

    # Rewriting an hour (the cursor lost) keeps one copy.
    await db_module.set_auth_setting("flow_hourly", {})
    await db_module.summarize_flow_hours(48, now=now)
    again = await db_module.get_flow_overview(hours=24, limit=10, raw_hours=12, parts=["timeline"])
    assert sum(p["total_bytes"] for p in again["timeline"]) == 2000

    # Past the summary retention the rows go.
    assert await db_module.cleanup_old_flow_hourly(1) == 0
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE flow_hourly SET hour = '2000-01-01 00:00:00'")
        await db.commit()
    finally:
        await db.close()
    assert await db_module.cleanup_old_flow_hourly(1) > 0


async def test_the_overview_reads_summaries_past_the_raw_retention(monkeypatch, unscoped):
    await db_module.init_db()
    await _insert([{"bytes": 100}])
    monkeypatch.setitem(flow_collector.FLOW_COLLECTOR_CONFIG, "retention_hours", 48)
    reply = await flow_collector.api_flow_overview(
        host_id=None, hours=720, limit=10, bucket_minutes=15, parts="timeline", request=None
    )
    assert (reply["source"], reply["bucket_minutes"], reply["timeline"]) == ("hourly", 60, [])
    # The single-view endpoints read the summaries past the retention too.
    monkeypatch.setattr(db_module, "get_flow_top_talkers", AsyncMock(side_effect=AssertionError("raw read")))
    assert await flow_collector.api_top_talkers(host_id=None, hours=720, direction="src", limit=10) == []


# ── flow alerts ─────────────────────────────────────────────────────────────


async def _open_alerts(key: str) -> list[dict]:
    db = await db_module.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM monitoring_alerts WHERE dedup_key = ? AND acknowledged = 0", (key,))
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def test_talker_application_and_interface_rules_raise_and_resolve():
    await db_module.init_db()
    host_id = await _add_host("edge-a", "192.0.2.90")
    # 7.5 MB in the last 5 minutes = 0.2 Mbps.
    await _insert(
        [
            {
                "exporter_ip": "192.0.2.90",
                "host_id": host_id,
                "src_ip": "198.51.100.9",
                "bytes": 7_500_000,
                "input_if": 3,
            },
        ]
    )
    talker = await db_module.create_flow_alert_rule(
        {
            "name": "heavy sender",
            "kind": "talker",
            "match_value": "198.51.100.9",
            "direction": "src",
            "threshold_mbps": 0.1,
        }
    )
    app = await db_module.create_flow_alert_rule(
        {"name": "web", "kind": "application", "match_value": "p:443/6", "threshold_mbps": 0.1, "severity": "critical"}
    )
    iface = await db_module.create_flow_alert_rule(
        {
            "name": "uplink",
            "kind": "interface",
            "host_id": host_id,
            "if_index": 3,
            "direction": "in",
            "threshold_mbps": 0.1,
        }
    )
    quiet = await db_module.create_flow_alert_rule(
        {
            "name": "other side",
            "kind": "talker",
            "match_value": "198.51.100.9",
            "direction": "dst",
            "threshold_mbps": 0.1,
        }
    )

    counts = await flow_collector.evaluate_flow_alert_rules()
    assert counts["evaluated"] == 4 and counts["raised"] == 3
    [talker_alert] = await _open_alerts(flow_collector.flow_alert_key(talker))
    assert talker_alert["alert_type"] == "flow" and talker_alert["host_id"] is None
    assert (talker_alert["subject_kind"], talker_alert["subject_ref"]) == ("flow", str(talker))
    assert "198.51.100.9 as source" in talker_alert["message"]
    [app_alert] = await _open_alerts(flow_collector.flow_alert_key(app))
    assert app_alert["severity"] == "critical"
    [iface_alert] = await _open_alerts(flow_collector.flow_alert_key(iface))
    assert iface_alert["host_id"] == host_id
    assert await _open_alerts(flow_collector.flow_alert_key(quiet)) == []
    rule = await db_module.get_flow_alert_rule(talker)
    assert rule["last_mbps"] == pytest.approx(0.2)

    # A second pass bumps, it does not add.
    await flow_collector.evaluate_flow_alert_rules()
    assert len(await _open_alerts(flow_collector.flow_alert_key(talker))) == 1

    # Raised over the rate: it resolves.
    await db_module.update_flow_alert_rule(talker, {"threshold_mbps": 50.0})
    counts = await flow_collector.evaluate_flow_alert_rules()
    assert counts["resolved"] == 1
    assert await _open_alerts(flow_collector.flow_alert_key(talker)) == []


async def test_the_rule_api_checks_its_fields_and_closes_the_alert_of_a_removed_rule(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    bad = admin.post("/api/admin/flows/alert-rules", json={"name": "x", "kind": "nope", "threshold_mbps": 1})
    assert bad.status_code == 400 and "kind" in bad.text
    bad = admin.post(
        "/api/admin/flows/alert-rules",
        json={"name": "x", "kind": "talker", "match_value": "not-an-ip", "threshold_mbps": 1},
    )
    assert bad.status_code == 400
    bad = admin.post(
        "/api/admin/flows/alert-rules", json={"name": "x", "kind": "interface", "if_index": 1, "threshold_mbps": 1}
    )
    assert bad.status_code == 400 and "host_id" in bad.text
    made = admin.post(
        "/api/admin/flows/alert-rules",
        json={"name": "sender", "kind": "talker", "match_value": "2001:db8::10", "threshold_mbps": 0.000001},
    )
    assert made.status_code == 201, made.text
    rule_id = made.json()["id"]
    assert [r["id"] for r in admin.get("/api/flows/alert-rules").json()["rules"]] == [rule_id]

    await _insert([{"src_ip": "2001:db8::10", "bytes": 1000}])
    assert admin.post("/api/admin/flows/alert-rules/evaluate").json()["raised"] == 1
    assert admin.delete(f"/api/admin/flows/alert-rules/{rule_id}").status_code == 200
    assert await _open_alerts(flow_collector.flow_alert_key(rule_id)) == []

    definition = admin.post(
        "/api/admin/flows/applications/definitions",
        json={"name": "Build cache", "protocol": 6, "port_low": 8000, "port_high": 8100},
    )
    assert definition.status_code == 201
    assert (
        admin.post(
            "/api/admin/flows/applications/definitions", json={"name": "Bad", "port_low": 9000, "port_high": 10}
        ).status_code
        == 400
    )
    assert [d["name"] for d in admin.get("/api/flows/applications/definitions").json()["definitions"]] == [
        "Build cache"
    ]


def test_who_may_read_and_change_the_rules_and_definitions(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    rules, definitions = "/api/admin/flows/alert-rules", "/api/admin/flows/applications/definitions"
    groups, made = {}, {}
    for number, name in enumerate(("mine", "theirs"), start=91):
        groups[name] = int(admin.post("/api/inventory", json={"name": f"flow-{name}"}).json()["id"])
        host = admin.post(
            f"/api/inventory/{groups[name]}/hosts", json={"hostname": f"flow-{name}", "ip_address": f"192.0.2.{number}"}
        )
        body = {"name": name, "kind": "interface", "host_id": host.json()["id"], "if_index": 1, "threshold_mbps": 5}
        made[name] = admin.post(rules, json=body)
    everywhere = {"name": "everywhere", "kind": "talker", "match_value": "2001:db8::10", "threshold_mbps": 5}
    made["everywhere"] = admin.post(rules, json=everywhere)
    assert {r.status_code for r in made.values()} == {201}, [r.text for r in made.values()]
    ids = {name: resp.json()["id"] for name, resp in made.items()}
    definition = {"name": "Build cache", "protocol": 6, "port_low": 8000, "port_high": 8100}
    definition_id = admin.post(definitions, json=definition).json()["id"]
    before = admin.get("/api/flows/alert-rules").json()
    assert {r["id"] for r in before["rules"]} == set(ids.values())

    reader = user_client(admin, "flow-reader", features=["traffic-analysis"])
    scoped = user_client(admin, "flow-scoped", features=["traffic-analysis"], write_groups=[groups["mine"]])
    outsider = user_client(admin, "flow-outsider", features=["inventory"])
    assert reader.get("/api/flows/alert-rules").json() == before
    assert [r["id"] for r in scoped.get("/api/flows/alert-rules").json()["rules"]] == [ids["mine"]]
    for path in ("/api/flows/alert-rules", "/api/flows/applications/definitions"):
        assert outsider.get(path).status_code == 403

    for user in (reader, scoped):
        for refused in (
            user.post(rules, json=everywhere),
            user.put(f"{rules}/{ids['mine']}", json=everywhere),
            user.delete(f"{rules}/{ids['mine']}"),
            user.post(f"{rules}/evaluate"),
            user.post(definitions, json=definition),
            user.put(f"{definitions}/{definition_id}", json={**definition, "name": "Taken"}),
            user.delete(f"{definitions}/{definition_id}"),
        ):
            assert refused.status_code == 403, refused.request.url
    assert admin.get("/api/flows/alert-rules").json() == before
    listed = admin.get("/api/flows/applications/definitions").json()["definitions"]
    assert [(d["id"], d["name"]) for d in listed] == [(definition_id, "Build cache")]
