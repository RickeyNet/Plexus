"""MCP monitoring and topology tools, including the stored-data path trace."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import routes.database as db
from netcontrol.mcp import registry

import pg_raw
from mcp_helpers import call, db_ctx

RTR_CONFIG = """\
hostname edge-rtr-01
interface GigabitEthernet0/0
 ip address 192.0.2.1 255.255.255.128
interface GigabitEthernet0/1
 ip address 192.0.2.129 255.255.255.128
"""


@pytest.fixture(autouse=True)
def _tools():
    registry.load_tools()


async def _hosts() -> dict[str, int]:
    group = await db.create_group("Campus", "")
    return {
        "rtr": await db.add_host(group, "edge-rtr-01", "192.0.2.1", "cisco_ios"),
        "sw": await db.add_host(group, "core-sw-01", "192.0.2.2", "cisco_ios"),
    }


# ── Monitoring ───────────────────────────────────────────────────────────────


async def _seed_alerts(ids: dict[str, int]) -> None:
    poll = await db.create_monitoring_poll(ids["rtr"], cpu_percent=95.0)
    await db.create_monitoring_alert(ids["rtr"], poll, "threshold", "cpu_percent", "CPU above 90%", "critical", 95, 90)
    acked = await db.create_monitoring_alert(
        ids["sw"], None, "threshold", "memory_percent", "Memory above 80%", "warning", 85, 80, dedup_key="m"
    )
    await pg_raw.execute("UPDATE monitoring_alerts SET acknowledged = 1 WHERE id = $1", acked)
    from netcontrol.integrations.meraki import alerts, alerts_sample as sample

    org = await db.create_meraki_org("Example Retail", org_id=sample.ORG_ID, api_key="k")
    event = alerts.from_assurance_alert(sample.assurance_alert(), org_ref=org["id"], org={"name": "Example Retail"})
    await db.apply_meraki_alert_events([event])


async def test_alerts_default_to_active():
    ids = await _hosts()
    await _seed_alerts(ids)
    ctx = await db_ctx()
    data, is_error = await call(ctx, "list_alerts", {})
    assert is_error is False
    inventory = [r for r in data["items"] if r["source"] == "inventory"]
    assert [r["host"]["hostname"] for r in inventory] == ["edge-rtr-01"]
    assert inventory[0]["severity"] == "critical" and inventory[0]["message"] == "CPU above 90%"
    assert inventory[0]["acknowledged"] is False
    # What to check (MC-17): a key per row, each key's entry once per page.
    assert inventory[0]["guidance_key"] == "type:threshold"
    meraki = [r for r in data["items"] if r["source"] == "meraki"]
    assert meraki and meraki[0]["guidance_key"] == "type:meraki_alert"
    assert set(data["what_to_check"]) == {r["guidance_key"] for r in data["items"]}
    assert data["what_to_check"]["type:threshold"]["checks"]

    data, _ = await call(ctx, "list_alerts", {"state": "all"})
    assert {r["host"]["hostname"] for r in data["items"] if r["source"] == "inventory"} == {
        "edge-rtr-01",
        "core-sw-01",
    }
    data, _ = await call(ctx, "list_alerts", {"state": "all", "host": "core-sw-01"})
    assert [r["message"] for r in data["items"]] == ["Memory above 80%"]
    data, _ = await call(ctx, "list_alerts", {"severity": "warning", "state": "all", "host": "edge-rtr-01"})
    assert data["items"] == []
    data, _ = await call(ctx, "list_alerts", {"state": "all", "until": "2020-01-01T00:00:00Z"})
    assert data["items"] == []


async def test_alerts_by_source_and_search():
    ids = await _hosts()
    await _seed_alerts(ids)
    # Alerts the integrations raised on the inventory hosts.
    for host, metric, message, key in (
        ("rtr", "meraki appliance", "Uplink down at Branch-West", "m1"),
        ("sw", "cato connectivity", "Site Example-HQ disconnected", "c1"),
    ):
        await db.create_monitoring_alert(ids[host], None, "meraki", metric, message, "warning", 0, 0, dedup_key=key)
    ctx = await db_ctx()

    data, is_error = await call(ctx, "list_alerts", {"source": "cato"})
    assert is_error is False
    # Only the alert Cato raised: no Meraki records, no device alerts.
    assert [(r["source"], r["metric"]) for r in data["items"]] == [("inventory", "cato connectivity")]

    data, _ = await call(ctx, "list_alerts", {"source": "meraki"})
    assert [r["metric"] for r in data["items"] if r["source"] == "inventory"] == ["meraki appliance"]
    assert [r["source"] for r in data["items"] if r["source"] != "inventory"] == ["meraki"]

    # The search looks in the device name, message and metric, and in the
    # Meraki records' name, device, network and organization.
    data, _ = await call(ctx, "list_alerts", {"search": "branch-west"})
    assert [r["message"] for r in data["items"]] == ["Uplink down at Branch-West"]
    data, _ = await call(ctx, "list_alerts", {"search": "Example Retail"})
    assert [r["source"] for r in data["items"]] == ["meraki"]
    data, _ = await call(ctx, "list_alerts", {"search": "core-sw-01", "state": "all"})
    assert {r["message"] for r in data["items"]} == {"Memory above 80%", "Site Example-HQ disconnected"}
    data, _ = await call(ctx, "list_alerts", {"source": "aws"})
    assert data["items"] == []

    _, is_error = await call(ctx, "list_alerts", {"source": "snmp"})
    assert is_error is True


def _feed_event(key: str, **fields) -> dict:
    """An invented open vendor alert feed event."""
    return {
        "key": key,
        "state": "open",
        "org_ref": 7,
        "org_name": "Example Org A",
        "entity_type": "site",
        "entity_name": "Branch-Austin",
        "site": "Branch-Austin",
        "event_type": "Connectivity",
        "title": "Site disconnected",
        "severity": "warning",
        "started_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        **fields,
    }


async def test_alerts_include_the_vendor_feeds():
    ids = await _hosts()
    await _seed_alerts(ids)
    await db.apply_vendor_alert_events("cato", [_feed_event("c1", condition="site_disconnected")])
    await db.apply_vendor_alert_events(
        "aws",
        [
            _feed_event(
                "a1",
                org_name="Example AWS",
                entity_type="instance",
                entity_name="web-01",
                site="us-east-1",
                title="Instance status check failed",
                severity="critical",
            ),
            _feed_event("a2", org_name="Example AWS", entity_name="db-01", site="us-east-1", title="Volume degraded"),
        ],
    )
    await db.apply_vendor_alert_events("aws", [{"key": "a2", "state": "resolved"}])
    # The Cato alert was raised on an inventory host.
    await pg_raw.execute("UPDATE vendor_alerts SET host_id = $1 WHERE alert_key = 'c1'", ids["sw"])
    ctx = await db_ctx()

    data, is_error = await call(ctx, "list_alerts", {})
    assert is_error is False
    feeds = {r["source"]: r for r in data["items"] if r["source"] in ("cato", "aws", "azure")}
    # Active only: the resolved AWS alert is left out.
    assert set(feeds) == {"cato", "aws"}
    assert feeds["aws"]["entity"] == "web-01" and feeds["aws"]["severity"] == "critical"
    assert feeds["cato"]["type"] == "site_disconnected" and feeds["cato"]["host_id"] == ids["sw"]
    assert feeds["cato"]["site"] == "Branch-Austin" and feeds["cato"]["organization"] == "Example Org A"

    data, _ = await call(ctx, "list_alerts", {"source": "aws", "state": "all"})
    assert sorted((r["entity"], r["status"]) for r in data["items"]) == [("db-01", "resolved"), ("web-01", "open")]
    data, _ = await call(ctx, "list_alerts", {"source": "azure"})
    assert data["items"] == []

    # Search, severity and device reach the feed records too.
    data, _ = await call(ctx, "list_alerts", {"search": "branch-austin"})
    assert [r["source"] for r in data["items"]] == ["cato"]
    data, _ = await call(ctx, "list_alerts", {"severity": "critical", "source": "aws"})
    assert [r["entity"] for r in data["items"]] == ["web-01"]
    data, _ = await call(ctx, "list_alerts", {"host": "core-sw-01"})
    assert [r["source"] for r in data["items"]] == ["cato"]
    data, _ = await call(ctx, "list_alerts", {"source": "meraki"})
    assert {r["source"] for r in data["items"]} == {"meraki"}


async def test_alert_window_is_read_in_sql(monkeypatch):
    import netcontrol.mcp.tools.monitoring as monitoring_tools

    ids = await _hosts()
    await db.create_monitoring_poll(ids["rtr"], cpu_percent=5.0)
    stamps = {
        "in window": ("2026-03-01 08:00:00", "2026-03-01 12:00:00"),
        "created before, seen in window": ("2026-02-01 00:00:00", "2026-03-01 10:00:00"),
        "last second of the window": ("2026-03-01 09:00:00", "2026-03-01 13:00:00"),
        "after the window": ("2026-03-02 00:00:00", "2026-03-02 00:00:00"),
        "before the window": ("2026-02-27 00:00:00", "2026-02-27 06:00:00"),
    }
    for message, (created, seen) in stamps.items():
        alert = await db.create_monitoring_alert(
            ids["rtr"], None, "threshold", "cpu_percent", message, "warning", 95, 90, dedup_key=message
        )
        await pg_raw.execute(
            "UPDATE monitoring_alerts SET created_at = $1, last_seen_at = $2 WHERE id = $3", created, seen, alert
        )
    # A cap smaller than the alerts outside the window: the window is applied
    # before the cap, so the newer alerts outside it do not crowd it out.
    monkeypatch.setattr(monitoring_tools, "_ROWS", 3)
    ctx = await db_ctx()
    data, is_error = await call(
        ctx,
        "list_alerts",
        {"state": "all", "since": "2026-03-01T00:00:00Z", "until": "2026-03-01T13:00:00.5Z"},
    )
    assert is_error is False
    assert [r["message"] for r in data["items"]] == [
        "last second of the window",
        "in window",
        "created before, seen in window",
    ]
    # The database bounds are whole seconds, widened: a bound inside a
    # second keeps that second's alerts.
    rows = await db.get_monitoring_alerts(
        seen_since=datetime(2026, 3, 1, 12, 0, 1, tzinfo=UTC), seen_until=datetime(2026, 3, 1, 13, tzinfo=UTC)
    )
    assert [r["message"] for r in rows] == ["last second of the window"]
    rows = await db.get_monitoring_alerts(
        seen_since=datetime(2026, 3, 1, 12, 0, 0, 1, tzinfo=UTC), seen_until=datetime(2026, 3, 1, 12, 59, 59, 5)
    )
    assert [r["message"] for r in rows] == ["in window"]

    # A time as ``datetime('now')`` stores it, with a fraction and ``+00``,
    # in the window's last second: found by the SQL window, and kept or
    # dropped by the exact instant.
    await pg_raw.execute(
        "UPDATE monitoring_alerts SET last_seen_at = '2026-03-01 13:00:00.4+00' WHERE message = 'after the window'"
    )
    for until, expected in (
        ("2026-03-01T13:00:00.5Z", ["after the window", "last second of the window"]),
        ("2026-03-01T13:00:00.3Z", ["last second of the window"]),
    ):
        data, _ = await call(ctx, "list_alerts", {"state": "all", "since": "2026-03-01T12:30:00Z", "until": until})
        assert [r["message"] for r in data["items"]] == expected, until
    assert (
        await db.count_monitoring_alerts(
            seen_since=datetime(2026, 3, 1, tzinfo=UTC), seen_until=datetime(2026, 3, 1, 12, tzinfo=UTC)
        )
        == 2
    )


async def test_alerts_include_meraki_source():
    ids = await _hosts()
    await _seed_alerts(ids)
    data, _ = await call(await db_ctx(), "list_alerts", {})
    meraki = [r for r in data["items"] if r["source"] == "meraki"]
    assert len(meraki) == 1
    assert meraki[0]["organization"] == "Example Retail" and meraki[0]["status"] == "open"
    assert meraki[0]["message"]


async def test_health_summarises_history():
    ids = await _hosts()
    for n in range(100):
        await db.create_monitoring_poll(ids["rtr"], cpu_percent=float(n), memory_percent=50.0, response_time_ms=10.0)
    await db.create_monitoring_poll(ids["rtr"], poll_status="error", poll_error="timeout")
    data, is_error = await call(await db_ctx(), "get_device_health", {"host": "edge-rtr-01"})
    assert is_error is False
    assert data["host"]["hostname"] == "edge-rtr-01"
    assert data["polls_in_window"] == 101 and data["failed_polls_in_window"] == 1
    assert data["summary"]["cpu_percent"] == {"min": 0.0, "avg": 49.5, "max": 99.0, "samples": 100}
    assert data["summary"]["memory_percent"]["avg"] == 50.0
    assert "polled_at" in data["latest_poll"] and "if_details" not in data["latest_poll"]
    assert "polls" not in data and len(str(data)) < 4000


async def test_never_polled_is_no_data():
    await _hosts()
    ctx = await db_ctx()
    data, is_error = await call(ctx, "get_device_health", {"host": "edge-rtr-01"})
    assert is_error is False and data["no_data"] is True and "edge-rtr-01" in data["message"]
    data, _ = await call(ctx, "list_alerts", {})
    assert data["no_data"] is True
    data, _ = await call(ctx, "get_sla_status", {})
    assert data["no_data"] is True


async def test_get_sla_status():
    ids = await _hosts()
    await db.create_monitoring_poll(ids["rtr"], cpu_percent=5.0, response_time_ms=12.0)
    await db.create_sla_target("Core uptime", "uptime", 99.9, 99.5, host_id=ids["rtr"])
    await db.create_sla_target("Branch latency", "latency", 50, 80)
    ctx = await db_ctx()
    data, is_error = await call(ctx, "get_sla_status", {})
    assert is_error is False
    assert {t["name"] for t in data["targets"]} == {"Core uptime", "Branch latency"}
    core = next(t for t in data["targets"] if t["name"] == "Core uptime")
    assert core["metric"] == "uptime" and core["target_value"] == 99.9
    assert isinstance(core["breaching_hosts"], list)
    assert "period_days" in data["summary"] and "hosts" not in data["summary"]
    data, _ = await call(ctx, "get_sla_status", {"target": "branch"})
    assert [t["name"] for t in data["targets"]] == ["Branch latency"]


async def test_list_outages_shape():
    await _hosts()
    data, is_error = await call(await db_ctx(), "list_outages", {"since": "2026-01-01T00:00:00Z"})
    assert is_error is False
    assert data["items"] == [] and data["transitions"] == [] and data["transition_count"] == 0
    text, is_error = await call(
        await db_ctx(name="b2"), "list_outages", {"since": "2026-02-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"}
    )
    assert is_error is True and "earlier" in text


# ── Topology ─────────────────────────────────────────────────────────────────


async def test_get_neighbors_from_both_ends():
    ids = await _hosts()
    await db.upsert_topology_link(
        ids["rtr"], "192.0.2.1", "Gi0/1", ids["sw"], "192.0.2.2", "core-sw-01", "Te1/0/1", "lldp", "cisco C9300"
    )
    ctx = await db_ctx()
    data, is_error = await call(ctx, "get_neighbors", {"host": "edge-rtr-01"})
    assert is_error is False
    (link,) = data["neighbors"]
    assert link["local_interface"] == "Gi0/1" and link["remote_device"] == "core-sw-01"
    assert link["remote_interface"] == "Te1/0/1" and link["protocol"] == "lldp"
    data, _ = await call(ctx, "get_neighbors", {"host": "core-sw-01"})
    (link,) = data["neighbors"]
    assert link["local_interface"] == "Te1/0/1" and link["remote_device"] == "edge-rtr-01"
    assert link["remote_interface"] == "Gi0/1"


async def test_get_interfaces():
    ids = await _hosts()
    await db.upsert_interface_inventory(ids["sw"], 1, "Gi1/0/1", "user port", "up", "up", 1000, "full", "", 20, "")
    await db.upsert_interface_inventory(ids["sw"], 2, "Te1/1/1", "uplink", "up", "down", 10000, "full", "", 0, "10,20")
    ctx = await db_ctx()
    data, is_error = await call(ctx, "get_interfaces", {"host": "core-sw-01"})
    assert is_error is False
    assert [i["name"] for i in data["interfaces"]] == ["Gi1/0/1", "Te1/1/1"]
    assert data["interfaces"][1]["oper_state"] == "down" and data["interfaces"][0]["access_vlan"] == 20
    assert "host_id" not in data["interfaces"][0]
    data, _ = await call(ctx, "get_interfaces", {"host": "core-sw-01", "name": "te1"})
    assert [i["name"] for i in data["interfaces"]] == ["Te1/1/1"]
    data, _ = await call(ctx, "get_interfaces", {"host": "edge-rtr-01"})
    assert data["no_data"] is True
    data, _ = await call(ctx, "get_neighbors", {"host": "edge-rtr-01"})
    assert data["no_data"] is True


async def test_list_topology_changes():
    ids = await _hosts()
    await pg_raw.execute(
        "INSERT INTO topology_changes (change_type, source_host_id, source_hostname, source_interface,"
        " target_device_name, target_interface, target_ip, protocol)"
        " VALUES ('removed', $1, 'edge-rtr-01', 'Gi0/1', 'core-sw-01', 'Te1/0/1', '192.0.2.2', 'lldp')",
        ids["rtr"],
    )
    ctx = await db_ctx()
    data, is_error = await call(ctx, "list_topology_changes", {})
    assert is_error is False
    (change,) = data["items"]
    assert change["kind"] == "link" and change["change_type"] == "removed"
    assert change["source_hostname"] == "edge-rtr-01"
    data, _ = await call(ctx, "list_topology_changes", {"until": "2020-01-01T00:00:00Z"})
    assert data["items"] == []


async def _seed_trace() -> dict[str, int]:
    ids = await _hosts()
    await db.create_config_backup(None, ids["rtr"], RTR_CONFIG)
    return ids


def _trace_over_http(monkeypatch, request, arguments: dict) -> dict:
    """Load the built-in Panorama sample (invented data) and trace through
    the MCP endpoint, as a client would."""
    import json

    from mcp_helpers import admin_client, create_token, enable_mcp
    from test_mcp_protocol import bare_client, rpc

    admin = admin_client(monkeypatch, request)
    assert admin.post("/api/sources/sample?provider=panorama").status_code == 201
    enable_mcp(admin)
    token = create_token(admin, categories=("topology",))
    result = rpc(bare_client(admin), token, "tools/call", {"name": "trace_path", "arguments": arguments})
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


def test_trace_path_returns_hops_from_stored_data(monkeypatch, request):
    allowed = _trace_over_http(
        monkeypatch,
        request,
        {"source": "10.130.10.0/24", "destination": "10.131.10.0/24", "protocol": "tcp", "port": 443},
    )
    assert allowed["verdict"] == "allowed", allowed["summary"]
    assert len(allowed["request"]["hops"]) == 2 and len(allowed["reply"]["hops"]) == 2
    assert any("Allow-HQ-to-Branch" in item["text"] for item in allowed["request"]["hops"][0]["items"])


def test_trace_path_names_the_blocking_rule(monkeypatch, request):
    denied = _trace_over_http(
        monkeypatch,
        request,
        {"source": "10.130.10.0/24", "destination": "10.130.50.25", "protocol": "tcp", "port": 22},
    )
    assert denied["verdict"] == "blocked", denied["summary"]
    (hop,) = denied["request"]["hops"]
    blocked = next(item for item in hop["items"] if item["status"] == "blocked")
    assert "interzone-default" in blocked["text"]


async def test_trace_path_accepts_a_device_name():
    await _seed_trace()
    data, is_error = await call(await db_ctx(), "trace_path", {"source": "edge-rtr-01", "destination": "192.0.2.200"})
    assert is_error is False, data
    assert data["source"]["address"] == "192.0.2.1" and data["destination"]["address"] == "192.0.2.200"


def test_trace_path_never_collects(monkeypatch, request):
    import httpx
    import netmiko

    def _refuse(*args, **kwargs):
        raise AssertionError("the path trace must not contact a device or an API")

    monkeypatch.setattr(netmiko, "ConnectHandler", _refuse)
    monkeypatch.setattr(httpx.AsyncClient, "send", _refuse)
    traced = _trace_over_http(
        monkeypatch, request, {"source": "10.130.10.0/24", "destination": "10.131.10.0/24", "protocol": "tcp"}
    )
    assert traced["verdict"] in ("allowed", "blocked")


async def test_trace_unknown_endpoint_is_tool_error():
    await _seed_trace()
    ctx = await db_ctx()
    text, is_error = await call(ctx, "trace_path", {"source": "no-such-device", "destination": "192.0.2.200"})
    assert is_error is True and text.startswith("source: No host matches 'no-such-device'")
    text, is_error = await call(ctx, "trace_path", {"source": "192.0.2.10", "destination": "also-missing"})
    assert is_error is True and text.startswith("destination: No host matches")
    text, is_error = await call(ctx, "trace_path", {"source": "192.0.2.10", "destination": "x", "protocol": "gre"})
    assert is_error is True


async def test_trace_path_traces_as_the_user_asked_about():
    await _seed_trace()
    ctx = await db_ctx()
    ends = {"source": "edge-rtr-01", "destination": "192.0.2.200"}
    data, is_error = await call(ctx, "trace_path", {**ends, "source_user": " alice@example.com "})
    assert is_error is False, data
    assert data["source_user"] == "alice@example.com"
    for plain in (ends, {**ends, "source_user": "  "}):
        data, is_error = await call(ctx, "trace_path", plain)
        assert is_error is False and "source_user" not in data
    text, is_error = await call(ctx, "trace_path", {**ends, "source_user": "alice\x07"})
    assert is_error is True and text == "source_user: The source user must not contain control characters"
    text, is_error = await call(ctx, "trace_path", {**ends, "source_user": "x" * 129})
    assert is_error is True and text.startswith("Invalid arguments for trace_path: source_user")


async def test_hidden_without_category():
    monitoring_only = await db_ctx(categories=["monitoring"], name="m-bot")
    topology_only = await db_ctx(categories=["topology"], name="t-bot")
    monitoring = ("list_alerts", "get_device_health", "get_sla_status", "list_outages")
    topology = ("get_neighbors", "get_interfaces", "list_topology_changes", "trace_path")
    for name in monitoring:
        assert await call(topology_only, name, {}) == (f"Unknown tool: {name}", True)
        assert (await call(monitoring_only, name, {}))[0] != f"Unknown tool: {name}"
    for name in topology:
        assert await call(monitoring_only, name, {}) == (f"Unknown tool: {name}", True)
        assert (await call(topology_only, name, {}))[0] != f"Unknown tool: {name}"
