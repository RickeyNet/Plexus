"""Tunnel traffic and link quality of the API-collected vendors.

Covers, with no network access (the samples of each integration's
``sample`` module, stand-ins for boto3 / azure-monitor-query and mock
transports):
  * link_metrics - traffic in a bucketed sample, windows of another size
  * Cato         - accountMetrics traffic on Socket WAN links and IPsec
                   site tunnels, matched by address, role or the only link
  * AWS          - CloudWatch VPN and Direct Connect traffic: one
                   GetMetricData call per region, a refusal is a
                   measurement warning that does not hold back removals
  * Azure        - Azure Monitor batch reads per type, region and 50
                   resources, on gateway connections and circuits
  * Meraki       - appliance/vpn/stats windows on the AutoVPN tunnels
  * tracking     - each bucket stored once, traffic in the rollups, SLA
                   targets on tunnel latency evaluated on the server
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.cloud_collectors as collectors_module
import netcontrol.routes.monitoring as monitoring_routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations import availability, link_metrics
from netcontrol.integrations.aws import collect as aws_collect, link_metrics as aws_metrics
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws
from netcontrol.integrations.aws.sample import SampleCloudWatch, build_sample as aws_sample
from netcontrol.integrations.azure import link_metrics as azure_metrics
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure
from netcontrol.integrations.azure.sample import SampleMetricsClient, build_sample as azure_sample
from netcontrol.integrations.cato import link_metrics as cato_metrics
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato
from netcontrol.integrations.cato.sample import build_sample_raw as cato_raw
from netcontrol.integrations.meraki import vpn_stats
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.meraki.collector import collect_organization, sanitize_options
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw

ACCOUNT = {"id": 1, "name": "Prod", "last_sync_at": "2026-10-01T12:00:00+00:00", "last_sync_status": "success"}
NOW = datetime(2026, 1, 1, 0, 3, 30, tzinfo=UTC)


def _entities(provider: str, snapshot: dict, entity_type: str | None = None) -> dict[str, availability.EntityState]:
    return {
        e.entity_id: e
        for e in availability.extract_entity_states(provider, 1, snapshot)
        if entity_type is None or e.entity_type == entity_type
    }


def _aws_snapshot(resources: list[dict], connections: list[dict]) -> dict:
    return build_aws(
        [ACCOUNT], [{**r, "account_id": 1} for r in resources], [{**c, "account_id": 1} for c in connections]
    )


def _azure_snapshot(resources: list[dict], connections: list[dict]) -> dict:
    return build_azure(
        [ACCOUNT], [{**r, "account_id": 1} for r in resources], [{**c, "account_id": 1} for c in connections]
    )


# ── link_metrics ─────────────────────────────────────────────────────────────


def test_a_sample_keeps_traffic_only_as_a_non_negative_pair():
    start, end = NOW, NOW + timedelta(minutes=5)
    assert link_metrics.make_sample(start, end, in_bps=1000) is None  # half a pair
    assert link_metrics.make_sample(start, end, in_bps=-1, out_bps=5) is None
    sample = link_metrics.make_sample(start, end, in_bps=1000.123, out_bps=0)
    assert sample == {
        "start": "2026-01-01 00:03:30",
        "at": "2026-01-01 00:08:30",
        "latency_ms": None,
        "jitter_ms": None,
        "loss_pct": None,
        "in_bps": 1000.12,
        "out_bps": 0.0,
    }
    # Kept by the edge reader; a quality-only sample has no traffic keys.
    assert link_metrics.edge_samples({"metric_samples": [sample]}) == [sample]
    assert "in_bps" not in link_metrics.make_sample(start, end, latency_ms=5)
    assert link_metrics.latest_text([sample]) == "in 1.00 Kbps, out 0 bps (5 min to 2026-01-01 00:08 UTC)"


def test_windows_of_another_size_are_aligned_on_it():
    windows = link_metrics.aligned_windows(NOW, 3600, delay_seconds=1800, window_seconds=1200)
    # 00:03:30 minus 30 minutes is 23:33:30: the last whole 20 minutes end at 23:20.
    assert [(s.strftime("%H:%M"), e.strftime("%H:%M")) for s, e in windows] == [
        ("23:00", "23:20"),
        ("22:40", "23:00"),
        ("22:20", "22:40"),
    ]


# ── Cato ─────────────────────────────────────────────────────────────────────


def test_cato_ipsec_tunnels_and_socket_links_carry_traffic():
    snapshot = build_cato(cato_raw())
    tunnels = _entities("cato", snapshot, "tunnel")
    primary = tunnels["vpn3p:s:1004>pop:Ashburn:IPsec tunnel (primary)"]
    assert len(primary.metric_samples) == 12
    # bytesDownstream (to the site) is in, bytesUpstream (from it) out, x 8.
    assert primary.metric_samples[0]["in_bps"] == 1_000_000.0 and primary.metric_samples[0]["out_bps"] == 400_000.0
    # No RTT for the tunnel: no latency, jitter or loss is made up.
    assert {s["latency_ms"] for s in primary.metric_samples} == {None}
    assert {s["loss_pct"] for s in primary.metric_samples} == {None}
    secondary = tunnels["vpn3p:s:1004>pop:Ashburn:IPsec tunnel (secondary)"]
    assert {s["in_bps"] for s in secondary.metric_samples} == {0.0}
    madison = _entities("cato", snapshot, "uplink")["uplink:w:5003:1>d:5003:WAN 01"]
    assert madison.metric_samples[0]["latency_ms"] == 24.0 and madison.metric_samples[0]["in_bps"] == 8_000_000.0
    edge = next(e for e in snapshot["edges"] if e.get("label") == "IPsec tunnel (primary)")
    rows = dict(edge["sections"][0]["rows"])
    assert rows["Loss / RTT / jitter / traffic"].startswith("in 1.00 Mbps, out 400.00 Kbps")


def test_cato_ipsec_tunnels_match_by_role_or_the_only_link():
    raw = cato_raw()
    site = next(s for s in raw["link_metrics"]["sites"] if s["id"] == "1004")
    for interface in site["interfaces"]:
        interface["ipsecInfo"].pop("catoIP")  # no address to match: the role decides
    tunnels = _entities("cato", build_cato(raw), "tunnel")
    assert tunnels["vpn3p:s:1004>pop:Ashburn:IPsec tunnel (primary)"].metric_samples[0]["in_bps"] == 1_000_000.0
    # Without ipsecInfo, two interfaces and two tunnels cannot be told apart.
    for interface in site["interfaces"]:
        interface.pop("ipsecInfo")
    found = cato_metrics.LinkMetrics(raw["link_metrics"])
    assert found.for_ipsec("1004", {"catoIP": "192.0.2.80"}, primary=True, tunnels=2) == []
    site["interfaces"] = site["interfaces"][:1]
    found = cato_metrics.LinkMetrics(raw["link_metrics"])
    assert len(found.for_ipsec("1004", {"catoIP": "192.0.2.80"}, primary=True, tunnels=1)) == 12


def test_cato_traffic_in_another_unit_is_not_misread():
    raw = cato_raw()
    site = next(s for s in raw["link_metrics"]["sites"] if s["id"] == "1004")
    for series in site["interfaces"][0]["timeseries"]:
        if series["label"] == "bytesUpstream":
            series["units"] = "packets"
    tunnels = _entities("cato", build_cato(raw), "tunnel")
    # Half a pair is no traffic; nothing else was measured: no sample.
    assert tunnels["vpn3p:s:1004>pop:Ashburn:IPsec tunnel (primary)"].metric_samples == []


def test_cato_query_asks_for_traffic_per_second_and_the_ipsec_addresses():
    assert {"bytesUpstream", "bytesDownstream"} <= set(cato_metrics.LABELS)
    assert "ipsecInfo { catoIP remoteIP isPrimary }" in cato_metrics.LINK_METRICS_QUERY
    assert "ipsecInfo" not in cato_metrics.LINK_METRICS_QUERY_BASIC
    assert "data(perSecond: true)" in cato_metrics.LINK_METRICS_QUERY_BASIC


# ── AWS ──────────────────────────────────────────────────────────────────────


def test_aws_queries_name_the_documented_metrics_and_statistics():
    queries, meta = aws_metrics.metric_queries({"vpn": ["vpn-1", "vpn-1"], "dx": ["dxcon-1"]})
    stats = {
        (q["MetricStat"]["Metric"]["Namespace"], q["MetricStat"]["Metric"]["MetricName"], q["MetricStat"]["Stat"])
        for q in queries
    }
    assert stats == {
        ("AWS/VPN", "TunnelDataIn", "Sum"),
        ("AWS/VPN", "TunnelDataOut", "Sum"),
        ("AWS/DX", "ConnectionBpsIngress", "Average"),
        ("AWS/DX", "ConnectionBpsEgress", "Average"),
    }
    assert len(queries) == 4  # a repeated id is read once
    assert {q["MetricStat"]["Metric"]["Dimensions"][0]["Name"] for q in queries} == {"VpnId", "ConnectionId"}
    assert all(q["MetricStat"]["Period"] == 300 for q in queries)
    assert meta["vpn0in"] == ("vpn", "vpn-1", "in")


def test_aws_vpn_bytes_become_rates_and_dx_averages_are_kept():
    client = SampleCloudWatch()
    found = aws_metrics.read_link_metrics(client, {"vpn": ["vpn-0d4c0001"], "dx": ["dxcon-0pr1mary"]}, NOW)
    assert len(client.calls) == 1
    call = client.calls[0]
    # Three hours up to ten minutes ago, on whole five-minute periods.
    assert call["EndTime"] == datetime(2025, 12, 31, 23, 50, tzinfo=UTC)
    assert call["StartTime"] == datetime(2025, 12, 31, 20, 50, tzinfo=UTC)
    vpn = found[("vpn", "vpn-0d4c0001")]
    # 37.5 MB in five minutes: 1 Mbps. The last period has no TunnelDataOut: no sample.
    assert [(s["in_bps"], s["out_bps"]) for s in vpn] == [(1_000_000.0, 200_000.0), (2_000_000.0, 400_000.0)]
    assert vpn[0]["start"] == "2026-09-30 11:00:00" and vpn[0]["at"] == "2026-09-30 11:05:00"
    assert [s["in_bps"] for s in found[("dx", "dxcon-0pr1mary")]] == [250_000_000.0, 260_000_000.0, 240_000_000.0]


def test_aws_traffic_lands_on_the_vpn_edge_and_the_direct_connect_node():
    entities = _entities("aws", _aws_snapshot(*aws_sample()))
    vpn = next(e for e in entities.values() if e.entity_type == "vpn_connection")
    assert [s["in_bps"] for s in vpn.metric_samples] == [1_000_000.0, 2_000_000.0]
    dx = entities["dx:dxcon-0pr1mary"]
    assert dx.entity_type == "device" and len(dx.metric_samples) == 3
    # No latency, jitter or loss: CloudWatch has none for either.
    assert {s["latency_ms"] for s in [*vpn.metric_samples, *dx.metric_samples]} == {None}


class _FakeCloudWatchSession:
    def __init__(self, cloudwatch):
        self.cloudwatch = cloudwatch
        self.asked: list[tuple[str, str]] = []

    def client(self, name, region_name="", **_kwargs):
        self.asked.append((name, region_name))
        return self.cloudwatch


class _Refused(Exception):
    response = {"Error": {"Code": "AccessDenied", "Message": "not authorized"}}


class _RefusingCloudWatch:
    def get_metric_data(self, **_kwargs):
        raise _Refused()


def _region_resources() -> list[dict]:
    def resource(uid: str, kind: str, region: str = "us-east-1", status: str = "available") -> dict:
        return collectors_module._normalize_resource("aws", uid, kind, region=region, status=status)

    return [
        resource("aws:vpn_connection:vpn-0d4c0001", "vpn_connection"),
        resource("aws:vpn_connection:vpn-gone", "vpn_connection", status="deleted"),
        resource("aws:direct_connect:dxcon-0pr1mary", "direct_connect"),
        resource("aws:vpn_connection:vpn-west", "vpn_connection", region="us-west-2"),
    ]


def test_aws_collector_reads_one_region_and_stores_the_samples():
    resources = _region_resources()
    cloudwatch = SampleCloudWatch()
    session = _FakeCloudWatchSession(cloudwatch)
    collectors_module._collect_aws_link_metrics(session, "us-east-1", None, resources)
    assert session.asked == [("cloudwatch", "us-east-1")] and len(cloudwatch.calls) == 1
    ids = {q["MetricStat"]["Metric"]["Dimensions"][0]["Value"] for q in cloudwatch.calls[0]["MetricDataQueries"]}
    # The region's live connections only.
    assert ids == {"vpn-0d4c0001", "dxcon-0pr1mary"}
    assert len(resources[0]["metadata"][aws_metrics.SAMPLES_KEY]) == 2
    assert aws_metrics.SAMPLES_KEY not in resources[3]["metadata"]
    # A region with neither makes no call.
    session = _FakeCloudWatchSession(SampleCloudWatch())
    collectors_module._collect_aws_link_metrics(session, "eu-west-1", None, resources)
    assert session.asked == []


def test_aws_refused_cloudwatch_is_a_measurement_warning_only():
    resources = _region_resources()
    collectors_module._collect_aws_link_metrics(
        _FakeCloudWatchSession(_RefusingCloudWatch()), "us-east-1", None, resources
    )
    warning = resources[-1]
    assert warning["resource_type"] == aws_collect.WARNING_TYPE
    assert warning["metadata"]["actions"] == ["cloudwatch:GetMetricData"]
    assert warning["metadata"]["measurement"] is True
    assert collectors_module.AWS_OPTIONAL_SECTIONS[aws_metrics.SECTION][1] == ("cloudwatch:GetMetricData",)
    resources, connections = aws_sample()
    snapshot = _aws_snapshot([*resources, warning], connections)
    entry = next(e for e in snapshot["collection"]["errors"] if aws_metrics.SECTION in e["path"])
    assert entry["measurement"] is True and "cloudwatch:GetMetricData" in entry["message"]
    # The discovery still proves what is gone.
    assert "vpn_connection" in availability.clean_entity_types("aws", snapshot)


# ── Azure ────────────────────────────────────────────────────────────────────


def _arm(kind: str, name: str, subscription: str = "sub-a") -> str:
    return f"/subscriptions/{subscription}/resourceGroups/rg/providers/Microsoft.Network/{kind}/{name}"


def test_azure_batches_are_per_type_region_subscription_and_fifty():
    targets = [(azure_metrics.CONNECTION_TYPE, "eastus", _arm("connections", f"c{n}")) for n in range(51)]
    targets += [
        (azure_metrics.CONNECTION_TYPE, "westus2", _arm("connections", "w1")),
        (azure_metrics.CONNECTION_TYPE, "eastus", _arm("connections", "other", "sub-b")),
        (azure_metrics.CIRCUIT_TYPE, "eastus", _arm("expressRouteCircuits", "er1")),
        ("Microsoft.Compute/virtualMachines", "eastus", "/subscriptions/sub-a/vm"),  # not read
    ]
    found = [(kind, location, len(ids)) for kind, location, ids in azure_metrics.batches(targets)]
    assert found == [
        (azure_metrics.CONNECTION_TYPE, "eastus", 50),
        (azure_metrics.CONNECTION_TYPE, "eastus", 1),
        (azure_metrics.CONNECTION_TYPE, "westus2", 1),
        (azure_metrics.CONNECTION_TYPE, "eastus", 1),
        (azure_metrics.CIRCUIT_TYPE, "eastus", 1),
    ]
    assert azure_metrics.regional_endpoint("East US") == "https://eastus.metrics.monitor.azure.com"


def test_an_azure_region_that_is_not_a_region_name_is_never_a_host():
    # The region stands in the host the access token is sent to.
    for bad in ("example.com/x", "eastus.example.com", "eastus@example.com", "east-us", "", None):
        assert azure_metrics.region_name(bad) == ""
        with pytest.raises(ValueError):
            azure_metrics.regional_endpoint(bad)
    target = (azure_metrics.CONNECTION_TYPE, "example.com/x", _arm("connections", "c1"))
    assert azure_metrics.batches([target]) == []


def test_azure_circuit_minutes_add_up_over_series_and_average_per_bucket():
    circuit = _arm("expressRouteCircuits", "er1")
    start = datetime(2026, 9, 30, 11, 0, tzinfo=UTC)

    def metric(name: str, series: list[list[float]]) -> dict:
        return {
            "id": f"{circuit}/providers/Microsoft.Insights/metrics/{name}",
            "name": name,
            "timeseries": [
                {"data": [{"timestamp": start + timedelta(minutes=n), "total": v} for n, v in enumerate(values)]}
                for values in series
            ],
        }

    answer = [
        {
            "metrics": [
                # Two series (the primary and secondary link) add up per minute.
                metric("BitsInPerSecond", [[10.0] * 6, [30.0] * 6]),
                metric("BitsOutPerSecond", [[5.0] * 6]),
            ]
        }
    ]
    found = azure_metrics.result_samples(answer, "Total")[circuit.lower()]
    # Minutes 0-4 are one bucket; minute 5 opens the next.
    assert [(s["start"], s["in_bps"], s["out_bps"]) for s in found] == [
        ("2026-09-30 11:00:00", 40.0, 5.0),
        ("2026-09-30 11:05:00", 40.0, 5.0),
    ]
    assert azure_metrics.metric_resource_id({"id": "no metric id"}) == ""


def test_azure_traffic_lands_on_the_connections_and_the_circuit():
    entities = _entities("azure", _azure_snapshot(*azure_sample()))
    vpn = next(e for e in entities.values() if e.entity_type == "vpn_connection" and e.metric_samples)
    assert [s["in_bps"] for s in vpn.metric_samples] == [4_000_000.0, 4_000_000.0]
    circuit = next(e for e in entities.values() if e.entity_type == "circuit")
    assert circuit.metric_samples[0]["out_bps"] == 80_000_000.0
    assert entities["er:sample:rg-hub:er-primary"].metric_samples[0]["in_bps"] == 60_000_000.0
    # The DR connection is down and reports nothing: no sample, nothing made up.
    dr = next(e for e in entities.values() if e.entity_type == "vpn_connection" and "lng-dr" in e.entity_id)
    assert dr.metric_samples == []


def test_azure_collector_reads_through_one_client_per_region():
    resources, connections = azure_sample()
    for record in [*resources, *connections]:
        record["metadata"].pop(azure_metrics.SAMPLES_KEY, None)
    made: list[str] = []
    client = SampleMetricsClient()

    def client_for(location: str):
        made.append(location)
        return client

    collectors_module._collect_azure_link_metrics(client_for, resources, connections)
    assert made == ["eastus"]
    assert sorted(c["metric_namespace"] for c in client.calls) == sorted(
        [azure_metrics.CIRCUIT_TYPE, azure_metrics.CONNECTION_TYPE]
    )
    circuit_call = next(c for c in client.calls if c["metric_namespace"] == azure_metrics.CIRCUIT_TYPE)
    assert circuit_call["aggregations"] == ["Total"] and circuit_call["granularity"] == timedelta(minutes=1)
    assert circuit_call["metric_names"] == ["BitsInPerSecond", "BitsOutPerSecond"]
    hq = next(c for c in connections if c["metadata"].get("name") == "hq-s2s")
    assert len(hq["metadata"][azure_metrics.SAMPLES_KEY]) == 2


def test_azure_refused_monitor_is_a_measurement_warning_only():
    resources, connections = azure_sample()

    class _Refused(Exception):
        status_code = 403

    def client_for(_location: str):
        raise _Refused()

    collectors_module._collect_azure_link_metrics(client_for, resources, connections)
    warning = resources[-1]
    assert warning["metadata"]["section"] == azure_metrics.SECTION
    assert warning["metadata"]["actions"] == ["Microsoft.Insights/Metrics/Read"]
    snapshot = _azure_snapshot(resources, connections)
    entry = next(e for e in snapshot["collection"]["errors"] if e["path"] == azure_metrics.SECTION)
    assert entry["measurement"] is True
    # The discovery still proves what is gone (the sample's peered VNet of an
    # uncollected subscription aside, which holds removal back on its own).
    for site in snapshot["sites"]:
        site.pop("not_collected", None)
    assert "vpn_connection" in availability.clean_entity_types("azure", snapshot)


# ── Meraki ───────────────────────────────────────────────────────────────────


def test_meraki_autovpn_tunnels_carry_loss_latency_jitter_and_usage():
    snapshot = build_meraki(meraki_raw(branches=4))
    tunnels = _entities("meraki", snapshot, "tunnel")
    hub = tunnels["vpn:d:Q2MX-0000-0001>d:Q2MX-0001-0001:AutoVPN"]
    assert len(hub.metric_samples) == 3
    newest = hub.metric_samples[-1]
    assert newest["start"] == "2025-12-31 23:10:00" and newest["at"] == "2025-12-31 23:30:00"
    # The worse of the hub's two uplink pairs.
    assert newest["latency_ms"] == 27.0 and newest["loss_pct"] == 0.2 and newest["jitter_ms"] == 2.5
    # 151,000 kB received in 20 minutes, from the hub's side.
    assert newest["in_bps"] == round(151_000 * 8000 / 1200, 2)
    down = tunnels["vpn:d:Q2MX-0000-0001>d:Q2MX-0005-0001:AutoVPN"]
    assert {s["loss_pct"] for s in down.metric_samples} == {100.0}
    assert {s["latency_ms"] for s in down.metric_samples} == {None}
    # Non-Meraki peers have no statistics.
    assert all(not e.metric_samples for e in tunnels.values() if e.entity_id.startswith("vpn3p:"))


def test_meraki_tunnel_seen_only_from_the_peer_swaps_in_and_out():
    stats = {("N_1", "N_2"): [{"start": "a", "at": "b", "in_bps": 10.0, "out_bps": 2.0, "latency_ms": 5.0}]}
    assert vpn_stats.tunnel_samples(stats, "N_1", "N_2")[0]["in_bps"] == 10.0
    swapped = vpn_stats.tunnel_samples(stats, "N_2", "N_1")[0]
    assert (swapped["in_bps"], swapped["out_bps"], swapped["latency_ms"]) == (2.0, 10.0, 5.0)
    assert vpn_stats.tunnel_samples(stats, "N_3", "N_1") == []


_INVENTORY = {
    "organizations/1": {"id": "1", "name": "Acme"},
    "organizations/1/networks": [{"id": "N1", "name": "HQ", "productTypes": ["appliance"]}],
    "organizations/1/devices": [{"serial": "Q2", "name": "hq-mx", "model": "MX68", "networkId": "N1"}],
}


def _meraki_client(handler) -> MerakiClient:
    return MerakiClient("test-key", transport=httpx.MockTransport(handler), requests_per_second=10, max_retries=0)


@pytest.mark.asyncio
async def test_meraki_vpn_stats_read_one_call_per_twenty_minutes():
    asked: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        if path in _INVENTORY:
            return httpx.Response(200, json=_INVENTORY[path])
        if path == "organizations/1/appliance/vpn/stats":
            params = request.url.params
            asked.append((params["t0"], params["t1"], params["perPage"]))
            return httpx.Response(200, json=[{"networkId": "N1", "networkName": "HQ", "merakiVpnPeers": []}])
        return httpx.Response(404)

    async with _meraki_client(handler) as client:
        raw = await collect_organization(client, "1", metrics_lookback_seconds=3600, now=NOW)
    assert sorted(asked) == [
        ("2025-12-31T22:20:00Z", "2025-12-31T22:40:00Z", "300"),
        ("2025-12-31T22:40:00Z", "2025-12-31T23:00:00Z", "300"),
        ("2025-12-31T23:00:00Z", "2025-12-31T23:20:00Z", "300"),
    ]
    assert len(raw["org"]["vpn_stats"]) == 3 and raw["errors"] == []


@pytest.mark.asyncio
async def test_meraki_refused_vpn_stats_cost_one_call_and_can_be_turned_off():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        calls.append(path)
        if path in _INVENTORY:
            return httpx.Response(200, json=_INVENTORY[path])
        if path == "organizations/1/appliance/vpn/stats":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        return httpx.Response(404)

    async with _meraki_client(handler) as client:
        raw = await collect_organization(client, "1", metrics_lookback_seconds=3600, now=NOW)
    assert calls.count("organizations/1/appliance/vpn/stats") == 1
    assert "vpn_stats" not in raw["org"]
    assert [(e["scope"], e["status"]) for e in raw["errors"]] == [("vpn stats", 403)]

    assert sanitize_options(None)["include_vpn_stats"] is True
    calls.clear()
    async with _meraki_client(handler) as client:
        await collect_organization(client, "1", {"include_vpn_stats": False}, now=NOW)
    assert "organizations/1/appliance/vpn/stats" not in calls


# ── Tracking and SLA ─────────────────────────────────────────────────────────


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def test_traffic_buckets_are_stored_once_and_rolled_up(notifications):
    snapshot = _aws_snapshot(*aws_sample())
    await tracking.record_snapshot_states("aws", 61, snapshot, now="2026-09-30 12:00:00")
    # The next discovery reads the same periods again: nothing is stored twice.
    await tracking.record_snapshot_states("aws", 61, snapshot, now="2026-09-30 13:00:00")
    history = await db_module.get_topology_entity_metric_history(
        "aws", 61, "device", "dx:dxcon-0pr1mary", days=2, now="2026-09-30 14:00:00"
    )
    assert [s["sampled_at"] for s in history["samples"]] == [
        "2026-09-30 11:05:00",
        "2026-09-30 11:10:00",
        "2026-09-30 11:15:00",
    ]
    assert history["summary"]["avg_in_bps"] == 250_000_000.0 and history["summary"]["traffic_in_samples"] == 3
    assert history["daily"][0]["traffic_out"]["samples"] == 3
    newest = await db_module.latest_topology_entity_metric_times("aws", 61)
    assert newest[("device", "dx:dxcon-0pr1mary")] == "2026-09-30 11:15:00"


async def test_topology_sla_targets_evaluate_meraki_tunnel_latency(notifications):
    await tracking.record_snapshot_states("meraki", 62, build_meraki(meraki_raw(branches=4)), now="2026-01-01 00:10:00")
    target = await db_module.create_sla_target(
        "Tunnel latency", "latency", 28.0, 40.0, window_days=7, provider="meraki", org_ref=62, entity_type="tunnel"
    )
    try:
        await monitoring_routes.run_sla_cycle(datetime(2026, 1, 1, 12, tzinfo=UTC))
        rows = await db_module.get_topology_sla_compliance(provider="meraki", org_ref=62, target_id=target)
        by_id = {r["entity_id"]: (r["status"], r["sample_count"]) for r in rows}
        assert by_id["vpn:d:Q2MX-0000-0001>d:Q2MX-0001-0001:AutoVPN"] == ("met", 3)
        assert by_id["vpn:d:Q2MX-0001-0001>d:Q2MX-0004-0001:AutoVPN"][0] in ("warn", "breach")
        # A tunnel that lost every packet measured no latency.
        assert by_id["vpn:d:Q2MX-0000-0001>d:Q2MX-0005-0001:AutoVPN"][0] == "no_data"
        assert json.dumps(rows)  # stored rows are plain data
    finally:
        await db_module.delete_sla_target(target)
