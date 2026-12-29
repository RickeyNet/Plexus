"""Tests for availability tracking of topology (API-collected) entities.

Covers, with no network access:
  * extraction  - the entities and states read from the sample snapshot of
                  every integration (Meraki, Cato, FMC, Panorama, Appgate,
                  OPNsense, AWS, Azure, GCP), and the status vocabularies
                  they map
  * tracking    - baseline, transitions, alerts (notification channels and
                  monitoring alerts), no re-alert while down, recovery,
                  entities missing from a collection
  * uptime      - the time-weighted uptime and outage math
  * HTTP API    - the three /api/availability/topology routes, fed by the
                  sample collections of a Meraki org, a Cato account and an
                  AWS account; parameter validation
  * retention   - purge of old transitions and stale entities, and its call
                  from the monitoring retention cleanup
  * metrics/SLA - the latency / jitter / loss a vendor reports (OPNsense
                  gateways) stored raw and per day, the daily rows outliving
                  the raw retention, SLA targets of topology entities
                  evaluated in the SLA pass, alerting once, and their API
"""

from __future__ import annotations

import copy
from collections import Counter

import netcontrol.app as app_module
import netcontrol.routes.monitoring as monitoring_routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations import availability
from netcontrol.integrations.appgate.normalize import build_snapshot as build_appgate
from netcontrol.integrations.appgate.sample import build_sample_raw as appgate_raw
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws
from netcontrol.integrations.aws.sample import build_sample as aws_sample
from netcontrol.integrations.azure.normalize import build_snapshot as build_azure
from netcontrol.integrations.azure.sample import build_sample as azure_sample
from netcontrol.integrations.cato.normalize import _tunnel_status, build_snapshot as build_cato
from netcontrol.integrations.cato.sample import build_sample_raw as cato_raw
from netcontrol.integrations.fmc.normalize import _TUNNEL_EDGE_STATUS, build_snapshot as build_fmc
from netcontrol.integrations.fmc.sample import build_sample_raw as fmc_raw
from netcontrol.integrations.gcp.normalize import build_snapshot as build_gcp
from netcontrol.integrations.gcp.sample import build_sample as gcp_sample
from netcontrol.integrations.meraki.normalize import _STATUS_RANK, _UPLINK_STATUS, build_snapshot as build_meraki
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw
from netcontrol.integrations.opnsense.normalize import build_snapshot as build_opnsense
from netcontrol.integrations.opnsense.sample import build_sample_raw as opnsense_raw
from netcontrol.integrations.panorama.normalize import build_snapshot as build_panorama
from netcontrol.integrations.panorama.sample import build_sample_raw as panorama_raw

from stored_notices import capture_stored_notices

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
T2 = "2026-01-03 00:00:00"
T3 = "2026-01-04 00:00:00"
T4 = "2026-01-05 00:00:00"


def _cloud(build, sample) -> dict:
    resources, connections = sample()
    for row in (*resources, *connections):
        row.setdefault("account_id", 1)
    return build([{"id": 1, "name": "demo", "account_identifier": "sample"}], resources, connections, None)


SNAPSHOTS = {
    "meraki": lambda: build_meraki(meraki_raw()),
    "cato": lambda: build_cato(cato_raw()),
    "fmc": lambda: build_fmc(fmc_raw()),
    "panorama": lambda: build_panorama(panorama_raw()),
    "appgate": lambda: build_appgate(appgate_raw()),
    "opnsense": lambda: build_opnsense(opnsense_raw()),
    "aws": lambda: _cloud(build_aws, aws_sample),
    "azure": lambda: _cloud(build_azure, azure_sample),
    "gcp": lambda: _cloud(build_gcp, gcp_sample),
}


def _by_id(entities) -> dict:
    return {(e.entity_type, e.entity_id): e for e in entities}


# ── Vocabularies ─────────────────────────────────────────────────────────────


def test_state_maps_cover_every_normaliser_vocabulary():
    assert set(availability.NODE_STATES) == set(_STATUS_RANK)
    assert availability.NODE_STATES == {
        "online": "up",
        "alerting": "degraded",
        "dormant": "down",
        "offline": "down",
        "unknown": "unknown",
    }
    for raw in _UPLINK_STATUS:
        assert availability.edge_state(raw) != "unknown"
    for raw in _TUNNEL_EDGE_STATUS.values():
        assert availability.edge_state(raw) in ("up", "down")
    for site_status in ("online", "alerting", "offline"):
        for index in (0, 1):
            assert availability.edge_state(_tunnel_status(site_status, index)) != "unknown"
    assert availability.edge_state("failed") == "down"
    assert availability.edge_state("connecting") == "degraded"
    assert availability.edge_state("") == "unknown"
    assert availability.CLOUD_LINK_TYPES["Direct Connect virtual interface"] == "circuit"
    assert availability.CLOUD_LINK_TYPES["ExpressRoute connection"] == "circuit"
    assert availability.CLOUD_LINK_TYPES["VNet peering"] == "peering"
    assert availability.CLOUD_LINK_TYPES["Internet gateway"] == ""


# ── Extraction ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider", sorted(SNAPSHOTS))
def test_every_provider_yields_entities_with_valid_states(provider):
    snapshot = SNAPSHOTS[provider]()
    entities = availability.extract_entity_states(provider, 7, snapshot)
    assert entities
    keys = [(e.entity_type, e.entity_id) for e in entities]
    assert len(keys) == len(set(keys))
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    for e in entities:
        assert e.provider == provider and e.org_ref == 7
        assert e.state in availability.STATES
        assert e.entity_type in availability.ENTITY_TYPES
        assert e.name
        if e.entity_type == "device":
            kind = nodes[e.entity_id]["kind"]
            assert kind not in ("wan", "external", "users", "user", "vpc", "vpn_peer")
            assert e.state == availability.node_state(nodes[e.entity_id]["status"])
    # The same snapshot twice gives the same ids (edge ids are positional).
    again = availability.extract_entity_states(provider, 7, SNAPSHOTS[provider]())
    assert keys == [(e.entity_type, e.entity_id) for e in again]


def test_meraki_devices_uplinks_and_tunnels():
    snapshot = SNAPSHOTS["meraki"]()
    entities = availability.extract_entity_states("meraki", 1, snapshot)
    counts = Counter(e.entity_type for e in entities)
    devices = [n for n in snapshot["nodes"] if n["kind"] in ("appliance", "switch", "wireless")]
    assert counts["device"] == len(devices)
    assert counts["uplink"] == sum(1 for e in snapshot["edges"] if e["kind"] == "uplink")
    assert counts["tunnel"] == sum(1 for e in snapshot["edges"] if e["kind"] in ("vpn", "vpn3p"))
    assert "site" not in counts  # a Meraki network is only the worst of its devices
    states = Counter((e.entity_type, e.state) for e in entities)
    assert states[("device", "down")] == sum(1 for n in devices if n["status"] == "offline")
    assert states[("device", "degraded")] == sum(1 for n in devices if n["status"] == "alerting")
    assert states[("uplink", "down")] == sum(
        1 for e in snapshot["edges"] if e["kind"] == "uplink" and e["status"] == "failed"
    )
    uplink = _by_id(entities)[("uplink", "uplink:w:Q2MX-0000-0001:wan1>d:Q2MX-0000-0001:wan1")]
    assert uplink.name == "HQ-DataCenter-MX wan1" and uplink.state == "up" and uplink.site == "HQ-DataCenter"


def test_cato_sites_sockets_and_tunnels_leave_users_and_pops_out():
    snapshot = SNAPSHOTS["cato"]()
    entities = availability.extract_entity_states("cato", 2, snapshot)
    by_id = _by_id(entities)
    sites = [s for s in snapshot["sites"] if not s["id"].startswith("__")]
    assert sum(1 for e in entities if e.entity_type == "site") == len(sites)
    offline = next(s for s in sites if s["status"] == "offline")
    assert by_id[("site", offline["id"])].state == "down"
    assert not any(e.meta.get("kind") in ("user", "cloud") for e in entities if e.entity_type == "device")
    tunnels = [e for e in entities if e.entity_type == "tunnel"]
    assert {e.state for e in tunnels} == {"up", "down"}
    # The primary and secondary IPsec tunnels of a site share their ends.
    assert len({e.entity_id for e in tunnels}) == len(tunnels)


def test_fmc_panorama_and_appgate_track_ha_and_peer_links():
    fmc = availability.extract_entity_states("fmc", 3, SNAPSHOTS["fmc"]())
    assert ("link", "down") in {(e.entity_type, e.state) for e in fmc}  # the failed cluster link
    assert not any(e.meta.get("kind") == "manage" and e.raw_status == "" for e in fmc)
    panorama = availability.extract_entity_states("panorama", 4, SNAPSHOTS["panorama"]())
    assert ("uplink", "down") in {(e.entity_type, e.state) for e in panorama}
    appgate = availability.extract_entity_states("appgate", 5, SNAPSHOTS["appgate"]())
    kinds = Counter((e.entity_type, e.state) for e in appgate)
    assert kinds[("link", "down")] == 1 and kinds[("site", "degraded")] == 1
    assert not any("user" in e.entity_id for e in appgate)


def test_opnsense_gateways_and_tunnels_map_every_state():
    entities = availability.extract_entity_states("opnsense", 6, SNAPSHOTS["opnsense"]())
    by_name = {(e.entity_type, e.name): e.state for e in entities}
    host = "fw-edge-1.example.com"
    # Gateways: online, down, latency alarm, not monitored.
    assert by_name[("uplink", f"{host} WAN_GW")] == "up"
    assert by_name[("uplink", f"{host} WAN2_GW")] == "down"
    assert by_name[("uplink", f"{host} WAN_GW6")] == "degraded"
    assert by_name[("uplink", f"{host} CORE_GW")] == "unknown"
    tunnels = Counter(e.state for e in entities if e.entity_type == "tunnel")
    # IPsec up, down and up without an installed child SA, WireGuard online and
    # stale, OpenVPN connected and reconnecting.
    assert tunnels == {"up": 3, "down": 1, "degraded": 3}
    devices = {e.entity_id: e.state for e in entities if e.entity_type == "device"}
    assert devices == {f"d:{host}": "up", "ovpn:server:1": "up", "ovpn:server:3": "down"}
    # Gateway stubs and VPN peers are no devices; no site entities.
    assert not any(e.entity_type == "site" for e in entities)


def test_opnsense_info_warnings_keep_the_collection_clean():
    snapshot = SNAPSHOTS["opnsense"]()
    assert snapshot["collection"]["errors"] and all(e["info"] for e in snapshot["collection"]["errors"])
    assert availability.clean_entity_types("opnsense", snapshot) == set(availability.ENTITY_TYPES)
    assert availability.clean_entity_types("opnsense", _with_errors(snapshot)) == frozenset()


def test_cloud_connections_circuits_and_peerings():
    aws = Counter(e.entity_type for e in availability.extract_entity_states("aws", -1, SNAPSHOTS["aws"]()))
    assert aws["vpn_connection"] == 1 and aws["circuit"] >= 1 and aws["peering"] >= 1
    azure = availability.extract_entity_states("azure", -2, SNAPSHOTS["azure"]())
    vpns = {e.name: e.state for e in azure if e.entity_type == "vpn_connection"}
    assert sorted(vpns.values()) == ["down", "up"]
    assert any(e.entity_type == "circuit" and "ExpressRoute" in e.name for e in azure)
    gcp = Counter(e.entity_type for e in availability.extract_entity_states("gcp", -3, SNAPSHOTS["gcp"]()))
    assert gcp["circuit"] >= 1 and gcp["vpn_connection"] == 2


def test_failed_cloud_connection_is_down():
    snapshot = SNAPSHOTS["aws"]()
    for edge in snapshot["edges"]:
        edge["status"] = "failed" if edge["kind"] == "attach" else edge["status"]
    states = {e.state for e in availability.extract_entity_states("aws", -1, snapshot) if e.entity_type == "circuit"}
    assert states == {"down"}


# ── Cloud managed services ───────────────────────────────────────────────────

_CLOUD_SAMPLES = {"aws": (build_aws, aws_sample), "azure": (build_azure, azure_sample), "gcp": (build_gcp, gcp_sample)}


def _services_with(provider: str, change) -> dict[str, availability.EntityState]:
    """The service entities of a cloud sample after ``change(resources)``."""
    build, sample = _CLOUD_SAMPLES[provider]

    def changed():
        resources, connections = sample()
        change(resources)
        return resources, connections

    snapshot = _cloud(build, changed)
    return {
        e.entity_id: e for e in availability.extract_entity_states(provider, -1, snapshot) if e.entity_type == "service"
    }


def _set(resource_type: str, *, name: str = "", status: str | None = None, **meta):
    def change(resources):
        found = [r for r in resources if r["resource_type"] == resource_type and (not name or r["name"] == name)]
        assert found, (resource_type, name)
        for r in found:
            if status is not None:
                r["status"] = status
            r["metadata"].update(meta)

    return change


def _state_of(provider: str, change, resource_type: str, name: str = "") -> availability.EntityState:
    services = _services_with(provider, change)
    return next(e for e in services.values() if e.meta["type"] == resource_type and (not name or e.name == name))


@pytest.mark.parametrize("provider", sorted(_CLOUD_SAMPLES))
def test_cloud_services_are_tracked_with_their_network(provider):
    services = _services_with(provider, lambda resources: None)
    assert services
    for entity in services.values():
        assert entity.state == "up" and entity.site and entity.model and entity.raw_status
        assert entity.entity_id.startswith(f"{provider}:")
    # A clean collection (no error, every network collected) proves a missing service is gone.
    assert "service" in availability.clean_entity_types(provider, {"sites": [], "collection": {"errors": []}})


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("active", "up"),
        ("active_impaired", "degraded"),
        ("failed", "down"),
        ("provisioning", "unknown"),
    ],
)
def test_aws_load_balancer_state(raw, state):
    assert (
        _state_of("aws", _set("load_balancer", name="core-api", status=raw), "load_balancer", "core-api").state == state
    )


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("available", "up"),
        ("backing-up", "up"),
        ("modifying", "up"),
        ("storage-full", "degraded"),
        ("rebooting", "degraded"),
        ("starting", "unknown"),
        ("stopped", "down"),
        ("failed", "down"),
        ("inaccessible-encryption-credentials", "down"),
    ],
)
def test_aws_database_state(raw, state):
    assert _state_of("aws", _set("rds_db_instance", status=raw), "rds_db_instance").state == state


def test_aws_classic_load_balancer_without_state_is_not_tracked():
    services = _services_with("aws", _set("load_balancer", name="core-api", status=""))
    assert not any(e.name == "core-api" for e in services.values())


@pytest.mark.parametrize(
    ("raw", "state"),
    [("running", "up"), ("stopped", "down"), ("starting", "unknown"), ("stopping", "unknown")],
)
def test_azure_application_gateway_operational_state(raw, state):
    assert _state_of("azure", _set("application_gateway", status=raw), "application_gateway").state == state


@pytest.mark.parametrize(
    ("raw", "state"),
    [("succeeded", "up"), ("updating", "up"), ("deleting", "unknown"), ("failed", "down")],
)
def test_azure_provisioning_state(raw, state):
    assert _state_of("azure", _set("load_balancer", status=raw), "load_balancer").state == state


@pytest.mark.parametrize(
    ("connection", "state"),
    [("Approved", "up"), ("Pending", "unknown"), ("Rejected", "down"), ("Disconnected", "down")],
)
def test_azure_private_endpoint_connection_state(connection, state):
    entity = _state_of("azure", _set("private_endpoint", connection_state=connection), "private_endpoint")
    assert entity.state == state
    assert entity.raw_status == f"succeeded; connection {connection.lower()}"
    # A failed provisioning is down whatever the connection says.
    failed = _set("private_endpoint", status="failed", connection_state="Approved")
    assert _state_of("azure", failed, "private_endpoint").state == "down"


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("accepted", "up"),
        ("pending", "unknown"),
        ("needs_attention", "degraded"),
        ("rejected", "down"),
        ("closed", "down"),
    ],
)
def test_gcp_psc_endpoint_state(raw, state):
    change = _set("psc_endpoint", name="psc-db", status=raw, psc_connection_status=raw.upper())
    assert _state_of("gcp", change, "psc_endpoint", "psc-db").state == state


@pytest.mark.parametrize(
    ("health", "state", "raw"),
    [
        ({"healthy": 3, "unhealthy": 0}, "up", "active; 3/3 backends healthy"),
        ({"healthy": 2, "unhealthy": 1}, "degraded", "active; 2/3 backends healthy"),
        ({"healthy": 0, "unhealthy": 2}, "down", "active; 0/2 backends healthy"),
        ({"healthy": 0, "unhealthy": 0}, "up", "active"),
    ],
)
def test_gcp_load_balancer_backend_health(health, state, raw):
    entity = _state_of("gcp", _set("load_balancer", name="ilb-db", backend_health=health), "load_balancer", "ilb-db")
    assert (entity.state, entity.raw_status) == (state, raw)


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("RUNNABLE", "up"),
        ("ONLINE_MAINTENANCE", "up"),
        ("PENDING_CREATE", "unknown"),
        ("SUSPENDED", "down"),
        ("FAILED", "down"),
        ("READY", "up"),
        ("REPAIRING", "degraded"),
    ],
)
def test_gcp_database_and_cache_states(raw, state):
    from netcontrol.integrations.cloud_services import service_status
    from netcontrol.integrations.gcp.normalize import _status as gcp_status

    assert availability.node_state(service_status(raw, gcp_status)) == state


def test_backend_health_alone_makes_a_stateless_service_tracked():
    change = _set("load_balancer", name="core-api", status="", backend_health={"healthy": 0, "unhealthy": 4})
    entity = _state_of("aws", change, "load_balancer", "core-api")
    assert (entity.state, entity.raw_status) == ("down", "0/4 backends healthy")


async def test_cloud_service_going_down_alerts_and_is_removed_when_gone(notifications):
    base = _cloud(build_aws, aws_sample)
    await tracking.record_snapshot_states("aws", 13, base, now=T0)
    lb = next(s for s in base["services"] if s["name"] == "core-api")

    down = copy.deepcopy(base)
    next(s for s in down["services"] if s["id"] == lb["id"])["status"] = "offline"
    result = await tracking.record_snapshot_states("aws", 13, down, now=T1)
    assert [(t["entity_type"], t["new_state"]) for t in result["transitions"] if not t["baseline"]] == [
        ("service", "down")
    ]
    assert len(notifications) == 1
    assert notifications[0]["dedup_key"] == f"topo:aws:13:service:{lb['id']}"
    assert notifications[0]["message"].startswith("Service core-api at prod-core-vpc")

    gone = copy.deepcopy(base)
    gone["services"] = [s for s in gone["services"] if s["id"] != lb["id"]]
    await tracking.record_snapshot_states("aws", 13, gone, now=T2)
    states = {s["entity_id"] for s in await db_module.list_topology_entity_states("aws", 13, "service")}
    assert lb["id"] not in states and len(states) == len(gone["services"])


# ── Uptime math ──────────────────────────────────────────────────────────────


def test_uptime_is_time_weighted_and_ignores_unknown_time():
    # Window of 4 days: unknown for day 1, up day 2, down day 3, degraded day 4.
    stats = db_module.topology_uptime(
        "unknown",
        [(T1, "up"), (T2, "down"), (T3, "degraded")],
        window_start=T0,
        now=T4,
    )
    assert stats["unknown_seconds"] == 86400 and stats["down_seconds"] == 86400
    assert stats["uptime_pct"] == pytest.approx(66.667, abs=0.001)
    assert stats["outages"] == [(T2, T3)]
    # Down since before the window: the outage starts at the window start and is ongoing.
    ongoing = db_module.topology_uptime("down", [], window_start=T0, now=T1)
    assert ongoing["uptime_pct"] == 0 and ongoing["outages"] == [(T0, None)]
    assert db_module.topology_uptime("unknown", [], window_start=T0, now=T1)["uptime_pct"] is None


# ── Tracking ─────────────────────────────────────────────────────────────────


def _cato_with(snapshot: dict, site_status: dict[str, str]) -> dict:
    snapshot = copy.deepcopy(snapshot)
    for site in snapshot["sites"]:
        if site["id"] in site_status:
            site["status"] = site_status[site["id"]]
    return snapshot


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    capture_stored_notices(monkeypatch, _capture)
    return events


async def test_status_flip_records_transition_alerts_once_and_recovers(notifications):
    base = SNAPSHOTS["cato"]()
    site_id = next(s["id"] for s in base["sites"] if s["status"] == "online" and not s["id"].startswith("__"))
    first = await tracking.record_snapshot_states("cato", 11, base, snapshot_ref="snapshot:1", now=T0)
    assert first["tracked"] == len(availability.extract_entity_states("cato", 11, base))
    assert first["alerts"] == [] and notifications == []  # the first sighting is a baseline

    down = _cato_with(base, {site_id: "offline"})
    second = await tracking.record_snapshot_states("cato", 11, down, snapshot_ref="snapshot:2", now=T1)
    changed = [t for t in second["transitions"] if t["entity_type"] == "site"]
    assert [(t["entity_id"], t["old_state"], t["new_state"]) for t in changed] == [(site_id, "up", "down")]
    assert len(notifications) == 1
    event = notifications[0]
    assert event["severity"] == "critical" and event["alert_type"] == "topology_availability"
    assert event["dedup_key"] == f"topo:cato:11:site:{site_id}"
    assert event["host_id"] is None and "is down" in event["message"]

    # Still down: no second alert.
    await tracking.record_snapshot_states("cato", 11, down, now=T2)
    assert len(notifications) == 1
    # Recovered, then down again: alerts again.
    third = await tracking.record_snapshot_states("cato", 11, base, now=T3)
    assert [t["entity_id"] for t in third["recoveries"]] == [site_id]
    await tracking.record_snapshot_states("cato", 11, _cato_with(base, {site_id: "alerting"}), now=T4)
    assert len(notifications) == 2 and notifications[1]["severity"] == "warning"

    transitions = await db_module.get_topology_transitions(provider="cato", org_ref=11, entity_id=site_id, days=3650)
    assert [t["new_state"] for t in transitions] == ["degraded", "up", "down", "up"]
    assert transitions[-1]["snapshot_ref"] == "snapshot:1" and transitions[-2]["snapshot_ref"] == "snapshot:2"

    summary = await db_module.get_topology_availability_summary("cato", 11, "site", 4, now=T4)
    row = next(e for e in summary["entities"] if e["entity_id"] == site_id)
    # Up day 1, down days 2-3, up day 4 (the change to degraded is at the window end).
    assert row["down_seconds"] == 2 * 86400 and row["uptime_pct"] == pytest.approx(50.0)
    assert row["outage_count"] == 1 and row["current_state"] == "degraded" and row["last_change"] == T4
    outages = await db_module.get_topology_outages("cato", 11, "site", site_id, days=4, now=T4)
    assert [(o["started_at"], o["ended_at"], o["duration_seconds"]) for o in outages] == [(T1, T3, 2 * 86400)]


def _with_errors(snapshot: dict) -> dict:
    """The snapshot of a collection where a call failed: not clean."""
    snapshot = copy.deepcopy(snapshot)
    snapshot.setdefault("collection", {})["errors"] = [{"scope": "controller", "path": "/x", "message": "timeout"}]
    return snapshot


async def test_entity_missing_from_a_collection_turns_unknown(notifications):
    base = SNAPSHOTS["appgate"]()
    await tracking.record_snapshot_states("appgate", 12, base, now=T0)
    gone = _with_errors(base)
    node = next(n for n in gone["nodes"] if n["kind"] == "appliance" and n["status"] == "online")
    gone["nodes"].remove(node)
    result = await tracking.record_snapshot_states("appgate", 12, gone, now=T1)
    assert result["missing"] == 1 and result["removed"] == 0 and notifications == []
    states = {s["entity_id"]: s for s in await db_module.list_topology_entity_states("appgate", 12, "device")}
    assert states[node["id"]]["state"] == "unknown" and states[node["id"]]["missing"] is True
    # Back in the next collection.
    await tracking.record_snapshot_states("appgate", 12, base, now=T2)
    states = {s["entity_id"]: s for s in await db_module.list_topology_entity_states("appgate", 12, "device")}
    assert states[node["id"]]["state"] == "up" and states[node["id"]]["missing"] is False


async def test_entity_gone_from_a_clean_collection_is_removed(notifications):
    base = SNAPSHOTS["appgate"]()
    await tracking.record_snapshot_states("appgate", 12, base, now=T0)
    gone = copy.deepcopy(base)
    node = next(n for n in gone["nodes"] if n["kind"] == "appliance" and n["status"] == "online")
    gone["nodes"].remove(node)
    result = await tracking.record_snapshot_states("appgate", 12, gone, now=T1)
    assert result["removed"] >= 1 and result["missing"] == 0 and notifications == []
    states = {s["entity_id"] for s in await db_module.list_topology_entity_states("appgate", 12, "device")}
    assert node["id"] not in states


async def test_entity_of_an_inventory_host_raises_a_monitoring_alert(notifications):
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (931, 'Edge')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9311, 931, 'hq-mx', '10.0.0.1', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()
    base = SNAPSHOTS["meraki"]()
    node = next(n for n in base["nodes"] if n["id"] == "d:Q2MX-0000-0001")
    node["inventory"] = {"host_id": 9311}
    await tracking.record_snapshot_states("meraki", 13, base, now=T0)
    down = copy.deepcopy(base)
    next(n for n in down["nodes"] if n["id"] == node["id"])["status"] = "offline"
    await tracking.record_snapshot_states("meraki", 13, down, now=T1)
    alerts = await db_module.get_monitoring_alerts(host_id=9311)
    assert len(alerts) == 1
    assert alerts[0]["alert_type"] == "topology_availability" and alerts[0]["severity"] == "critical"
    assert alerts[0]["dedup_key"] == f"topo:meraki:13:device:{node['id']}"
    assert notifications == []  # the monitoring alert's own hook notifies
    # The entity's detail finds its alerts by its dedup key (and the keys under it), not a key it prefixes.
    found = await db_module.get_monitoring_alerts(dedup_key=f"topo:meraki:13:device:{node['id']}")
    assert [a["id"] for a in found] == [alerts[0]["id"]]
    assert await db_module.get_monitoring_alerts(dedup_key=f"topo:meraki:13:device:{node['id'][:-1]}") == []


async def test_recovery_of_an_inventory_host_entity_resolves_its_alert_with_a_notice(notifications, monkeypatch):
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (932, 'Edge')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9321, 932, 'branch-mx.example.com', '192.0.2.32', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()
    resolved: list[dict] = []

    async def _capture_resolved(event: dict) -> None:
        resolved.append(event)

    from routes.db import monitoring as db_monitoring

    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _capture_resolved)
    base = SNAPSHOTS["meraki"]()
    node = next(n for n in base["nodes"] if n["id"] == "d:Q2MX-0000-0001")
    node["inventory"] = {"host_id": 9321}
    await tracking.record_snapshot_states("meraki", 14, base, now=T0)
    down = copy.deepcopy(base)
    next(n for n in down["nodes"] if n["id"] == node["id"])["status"] = "offline"
    await tracking.record_snapshot_states("meraki", 14, down, now=T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=9321)
    assert not alert["acknowledged"]
    result = await tracking.record_snapshot_states("meraki", 14, base, now=T2)
    assert [t["entity_id"] for t in result["recoveries"]] == [node["id"]]
    (alert,) = await db_module.get_monitoring_alerts(host_id=9321)
    assert alert["acknowledged"] and alert["acknowledged_by"] == "auto-resolved"
    assert len(resolved) == 1  # the recovery notice
    # Down again: a new alert, not the held old one.
    await tracking.record_snapshot_states("meraki", 14, down, now=T3)
    assert len([a for a in await db_module.get_monitoring_alerts(host_id=9321) if not a["acknowledged"]]) == 1


async def test_summary_says_what_a_down_entity_is_behind(notifications):
    base = SNAPSHOTS["cato"]()
    await tracking.record_snapshot_states("cato", 14, base, now=T0)
    site = next(s["id"] for s in base["sites"] if not s["id"].startswith("__"))
    await db_module.set_topology_entities_behind(
        "cato", 14, {("site", site): {"keys": ["host:1"], "names": ["core-sw-1"], "hosts": [1]}}
    )
    summary = await db_module.get_topology_availability_summary("cato", 14, "site", 1, now=T1, entity_id=site)
    assert [e["entity_id"] for e in summary["entities"]] == [site]
    assert summary["entities"][0]["behind"] == {"keys": ["host:1"], "names": ["core-sw-1"], "hosts": [1]}
    others = await db_module.get_topology_availability_summary("cato", 14, "site", 1, now=T1)
    assert all(e["behind"] is None for e in others["entities"] if e["entity_id"] != site)


async def test_a_scoped_caller_is_told_only_the_root_causes_it_reads(notifications):
    """An entity's ``behind`` names an inventory host or an entity of
    another group only to a caller who reads it; the rest are counted."""
    from netcontrol.routes.entity_root_cause import scope_behind

    base = SNAPSHOTS["cato"]()
    await tracking.record_snapshot_states("cato", 15, base, now=T0)
    site, other = [s["id"] for s in base["sites"] if not s["id"].startswith("__")][:2]
    mine = await db_module.add_host(await db_module.create_group("behind-mine"), "core-mine", "192.0.2.61")
    theirs = await db_module.add_host(await db_module.create_group("behind-theirs"), "core-theirs", "192.0.2.62")
    stored = {
        "keys": [f"host:{mine}", f"host:{theirs}", f"site:{other}"],
        "names": ["core-mine", "core-theirs", "Other site"],
        "hosts": [mine, theirs],
    }
    await db_module.set_topology_entities_behind("cato", 15, {("site", site): stored})

    async def behind(readable):
        found = await db_module.get_topology_availability_summary("cato", 15, "site", 1, now=T1, entity_id=site)
        await scope_behind(found["entities"], readable)
        return found["entities"][0]["behind"]

    assert await behind(None) == stored
    assert await behind(frozenset({mine})) == {
        "keys": [f"host:{mine}"],
        "names": ["core-mine", "2 others outside your groups"],
        "hosts": [mine],
    }
    assert (await behind(frozenset()))["names"] == ["3 others outside your groups"]


async def test_tracking_never_raises(monkeypatch):
    async def _boom(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_module, "apply_topology_entity_states", _boom)
    result = await tracking.record_snapshot_states("meraki", 1, SNAPSHOTS["meraki"]())
    assert result["tracked"] == 0 and result["alerts"] == []


# ── Mutes ────────────────────────────────────────────────────────────────────


def _online_cato_site(snapshot: dict) -> str:
    return next(s["id"] for s in snapshot["sites"] if s["status"] == "online" and not s["id"].startswith("__"))


async def _mute_site_entity(org_ref: int, site_id: str) -> dict:
    return await db_module.create_topology_mute(
        "cato", org_ref, "entity", entity_type="site", entity_id=site_id, reason="not installed", created_by="admin"
    )


async def test_muted_entity_raises_no_alert_but_records_transition(notifications):
    base = SNAPSHOTS["cato"]()
    site_id = _online_cato_site(base)
    await tracking.record_snapshot_states("cato", 16, base, now=T0)
    await _mute_site_entity(16, site_id)
    result = await tracking.record_snapshot_states("cato", 16, _cato_with(base, {site_id: "offline"}), now=T1)
    assert result["alerted"] == 0 and result["muted_alerts"] == 1 and notifications == []
    transitions = await db_module.get_topology_transitions(provider="cato", org_ref=16, entity_id=site_id, days=3650)
    assert [t["new_state"] for t in transitions] == ["down", "up"]
    (row,) = await db_module.list_topology_entity_states("cato", 16, "site", entity_id=site_id)
    assert row["state"] == "down" and row["alert_state"] == "down"


async def test_unmute_does_not_alert_while_state_unchanged(notifications):
    base = SNAPSHOTS["cato"]()
    site_id = _online_cato_site(base)
    down = _cato_with(base, {site_id: "offline"})
    await tracking.record_snapshot_states("cato", 17, base, now=T0)
    mute = await _mute_site_entity(17, site_id)
    await tracking.record_snapshot_states("cato", 17, down, now=T1)
    assert await db_module.delete_topology_mute(mute["id"])
    again = await tracking.record_snapshot_states("cato", 17, down, now=T2)
    assert again["alerted"] == 0 and again["muted_alerts"] == 0 and notifications == []


async def test_summary_marks_muted_and_excludes_it_from_totals():
    entity = {
        "entity_type": "device",
        "entity_id": "gw-1",
        "name": "Example Gateway",
        "state": "down",
        "site": "Branch-12",
    }
    other = {**entity, "entity_id": "gw-2", "name": "Other Gateway", "state": "up", "site": "Hub"}
    await db_module.apply_topology_entity_states("appgate", 40, [entity, other], now=T0)
    mute = await db_module.create_topology_mute(
        "appgate", 40, "entity", entity_type="device", entity_id="gw-1", reason="not installed", created_by="admin"
    )
    summary = await db_module.get_topology_availability_summary("appgate", 40, days=4, now=T1)
    by_id = {e["entity_id"]: e for e in summary["entities"]}
    assert by_id["gw-1"]["muted"] is True
    assert by_id["gw-1"]["mute"] == {
        "id": mute["id"],
        "scope": "entity",
        "site": "",
        "reason": "not installed",
        "created_by": "admin",
        "created_at": mute["created_at"],
        "through_device": False,
        "device_name": "",
    }
    assert by_id["gw-2"]["muted"] is False and by_id["gw-2"]["mute"] is None
    assert summary["down"] == 0 and summary["up"] == 1 and summary["muted"] == 1
    assert summary["entity_count"] == 2
    assert summary["avg_uptime_pct"] == 100.0 and summary["total_outages"] == 0
    # A site mute names its site, so the UI can say what unmuting it covers.
    await db_module.delete_topology_mute(mute["id"])
    site_mute = await db_module.create_topology_mute(
        "appgate", 40, "site", site="Branch-12", reason="r", created_by="a"
    )
    summary = await db_module.get_topology_availability_summary("appgate", 40, days=4, now=T1)
    gw = next(e for e in summary["entities"] if e["entity_id"] == "gw-1")
    assert gw["mute"]["id"] == site_mute["id"] and gw["mute"]["scope"] == "site" and gw["mute"]["site"] == "Branch-12"
    assert gw["mute"]["through_device"] is False


async def test_summary_says_when_a_mute_comes_through_the_device():
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (947, 'Branches')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9471, 947, 'hub-mx.example.com', '192.0.2.47', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()
    device = {"entity_type": "device", "entity_id": "d:Q2XX-AAAA-0001", "name": "Branch MX", "state": "down"}
    tunnel = {
        "entity_type": "tunnel",
        "entity_id": "vpn:d:Q2XX-AAAA-0002>d:Q2XX-AAAA-0001",
        "name": "Hub MX - Branch MX",
        "state": "down",
        "host_id": 9471,
        "meta": {"kind": "vpn", "a": "d:Q2XX-AAAA-0002", "b": "d:Q2XX-AAAA-0001"},
    }
    await db_module.apply_topology_entity_states("meraki", 47, [device, tunnel], now=T0)
    mute = await db_module.create_topology_mute(
        "meraki", 47, "entity", entity_type="device", entity_id=device["entity_id"], reason="r", created_by="a"
    )

    async def mutes(**filters) -> dict[str, dict]:
        summary = await db_module.get_topology_availability_summary("meraki", 47, days=4, now=T1, **filters)
        return {e["entity_type"]: e["mute"] for e in summary["entities"]}

    # The tunnel is muted by its device's mute: unmuting it there unmutes the device.
    both = await mutes()
    assert both["tunnel"]["id"] == both["device"]["id"] == mute["id"]
    assert (both["tunnel"]["through_device"], both["tunnel"]["device_name"]) == (True, "Branch MX")
    assert (both["device"]["through_device"], both["device"]["device_name"]) == (False, "")
    # The device is named when the type filter leaves it out of the list too.
    assert (await mutes(entity_type="tunnel"))["tunnel"]["device_name"] == "Branch MX"
    # An account that may not see the device is not told its name.
    scoped = await mutes(host_ids=[9471])
    assert list(scoped) == ["tunnel"]
    assert (scoped["tunnel"]["through_device"], scoped["tunnel"]["device_name"]) == (True, "")


async def test_outages_say_muted_and_can_leave_them_out_before_the_limit():
    def gateway(n: int, state: str, site: str) -> dict:
        return {"entity_type": "device", "entity_id": f"gw-{n}", "name": f"Gateway {n}", "state": state, "site": site}

    sites = {1: "Branch-12", 2: "Branch-14", 3: "Hub"}
    # gw-3 is down from the start; gw-1 and gw-2 go down a day later.
    await db_module.apply_topology_entity_states(
        "appgate", 41, [gateway(n, "down" if n == 3 else "up", sites[n]) for n in sites], now=T0
    )
    await db_module.apply_topology_entity_states("appgate", 41, [gateway(n, "down", sites[n]) for n in sites], now=T1)
    await db_module.create_topology_mute(
        "appgate", 41, "entity", entity_type="device", entity_id="gw-1", reason="r", created_by="a"
    )
    await db_module.create_topology_mute("appgate", 41, "site", site="Branch-14", reason="r", created_by="a")
    every = await db_module.get_topology_outages("appgate", 41, days=4, now=T2)
    assert {o["entity_id"]: (o["started_at"], o["muted"]) for o in every} == {
        "gw-1": (T1, True),
        "gw-2": (T1, True),
        "gw-3": (T0, False),
    }
    # The muted outages are the newest: they fill a limit of two...
    newest = await db_module.get_topology_outages("appgate", 41, days=4, limit=2, now=T2)
    assert {o["entity_id"] for o in newest} == {"gw-1", "gw-2"}
    # ...unless they are left out first.
    left = await db_module.get_topology_outages("appgate", 41, days=4, limit=2, now=T2, include_muted=False)
    assert [(o["entity_id"], o["muted"]) for o in left] == [("gw-3", False)]


# ── Removal ──────────────────────────────────────────────────────────────────


def test_clean_types_meraki_devices_always_edges_need_org_calls():
    snapshot = SNAPSHOTS["meraki"]()
    assert availability.clean_entity_types("meraki", snapshot) == {"device", "uplink", "tunnel", "link"}
    snapshot["collection"]["errors"] = [{"scope": "network:Branch-12", "path": "networks/N_1/appliance/vlans"}]
    assert availability.clean_entity_types("meraki", snapshot) == {"device", "uplink", "tunnel", "link"}
    snapshot["collection"]["errors"].append({"scope": "org", "path": "organizations/1/uplinks/statuses"})
    assert availability.clean_entity_types("meraki", snapshot) == {"device"}


def test_clean_types_other_providers_all_or_nothing():
    for provider in ("cato", "fmc", "panorama", "appgate", "opnsense", "aws"):
        snapshot = SNAPSHOTS[provider]()
        assert availability.clean_entity_types(provider, snapshot) == set(availability.ENTITY_TYPES)
        assert availability.clean_entity_types(provider, _with_errors(snapshot)) == frozenset()
    assert availability.clean_entity_types("cato", None) == frozenset()
    assert availability.clean_entity_types("meraki", {}) == frozenset()


def test_clean_types_empty_when_a_site_is_not_collected():
    snapshot = SNAPSHOTS["cato"]()
    snapshot["sites"][0]["not_collected"] = True
    assert availability.clean_entity_types("cato", snapshot) == frozenset()
    meraki = SNAPSHOTS["meraki"]()
    meraki["sites"][0]["not_collected"] = True
    assert availability.clean_entity_types("meraki", meraki) == frozenset()


def _site_snapshot(*sites: tuple[str, str, str]) -> dict:
    """Appgate-style snapshot from (site id, gateway id, gateway status) rows."""
    return {
        "sites": [{"id": site, "name": f"Site {site}", "status": "online"} for site in sorted({s[0] for s in sites})],
        "nodes": [
            {"id": gw, "kind": "appliance", "label": f"Gateway {gw}", "status": status, "site": site}
            for site, gw, status in sites
            if gw
        ],
        "edges": [],
        "collection": {"errors": []},
    }


TWO_UP = (("s1", "gw-1", "online"), ("s1", "gw-2", "online"))
ONLY_GW2 = (("s1", "gw-2", "online"),)


async def test_clean_collection_removes_absent_entity_and_its_mute(notifications):
    await tracking.record_snapshot_states("appgate", 41, _site_snapshot(*TWO_UP), now=T0)
    down = _site_snapshot(("s1", "gw-1", "offline"), ("s1", "gw-2", "online"))
    await tracking.record_snapshot_states("appgate", 41, down, now=T1)
    await db_module.create_topology_mute(
        "appgate", 41, "entity", entity_type="device", entity_id="gw-1", reason="decommissioned", created_by="admin"
    )
    result = await tracking.record_snapshot_states("appgate", 41, _site_snapshot(*ONLY_GW2), now=T2)
    assert result["removed"] == 1 and result["missing"] == 0 and result["transitions"] == []
    assert await db_module.list_topology_entity_states("appgate", 41, "device", entity_id="gw-1") == []
    assert await db_module.list_topology_mutes("appgate", 41) == []
    transitions = await db_module.get_topology_transitions(provider="appgate", org_ref=41, entity_id="gw-1", days=3650)
    assert [t["new_state"] for t in transitions] == ["down", "up"]


async def test_unclean_collection_keeps_missing_entities(notifications):
    await tracking.record_snapshot_states("appgate", 42, _site_snapshot(*TWO_UP), now=T0)
    result = await tracking.record_snapshot_states("appgate", 42, _with_errors(_site_snapshot(*ONLY_GW2)), now=T1)
    assert result["removed"] == 0 and result["missing"] == 1
    (row,) = await db_module.list_topology_entity_states("appgate", 42, "device", entity_id="gw-1")
    assert row["state"] == "unknown" and row["missing"] is True


async def test_removed_entity_with_open_alert_is_auto_resolved(notifications):
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (943, 'Gateways')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9431, 943, 'gw-1.example.com', '192.0.2.31', 'appgate')"
        )
        await db.commit()
    finally:
        await db.close()
    base = _site_snapshot(*TWO_UP)
    base["nodes"][0]["inventory"] = {"host_id": 9431}
    await tracking.record_snapshot_states("appgate", 43, base, now=T0)
    down = copy.deepcopy(base)
    down["nodes"][0]["status"] = "offline"
    await tracking.record_snapshot_states("appgate", 43, down, now=T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=9431)
    assert not alert["acknowledged"]
    result = await tracking.record_snapshot_states("appgate", 43, _site_snapshot(*ONLY_GW2), now=T2)
    assert result["removed"] == 1
    (alert,) = await db_module.get_monitoring_alerts(host_id=9431)
    assert alert["acknowledged"] and alert["acknowledged_by"] == "auto-resolved"


async def test_site_mute_survives_empty_site_and_goes_with_the_site(notifications):
    two_sites = _site_snapshot(("s1", "gw-1", "online"), ("s2", "gw-2", "online"))
    await tracking.record_snapshot_states("appgate", 44, two_sites, now=T0)
    await db_module.create_topology_mute("appgate", 44, "site", site="Site s1", reason="not installed", created_by="a")
    # s1 is still listed but has no gateway left: the mute stays.
    empty_s1 = _site_snapshot(("s1", "", ""), ("s2", "gw-2", "online"))
    await tracking.record_snapshot_states("appgate", 44, empty_s1, now=T1)
    assert [m["site"] for m in await db_module.list_topology_mutes("appgate", 44)] == ["Site s1"]
    # s1 is gone from the site list: so is its mute.
    await tracking.record_snapshot_states("appgate", 44, _site_snapshot(("s2", "gw-2", "online")), now=T2)
    assert await db_module.list_topology_mutes("appgate", 44) == []


async def test_reappearing_entity_is_a_new_baseline(notifications):
    await tracking.record_snapshot_states("appgate", 45, _site_snapshot(*TWO_UP), now=T0)
    await tracking.record_snapshot_states("appgate", 45, _site_snapshot(*ONLY_GW2), now=T1)
    back = _site_snapshot(("s1", "gw-1", "offline"), ("s1", "gw-2", "online"))
    result = await tracking.record_snapshot_states("appgate", 45, back, now=T2)
    assert result["new"] == 1 and result["alerts"] == [] and notifications == []
    (row,) = await db_module.list_topology_entity_states("appgate", 45, "device", entity_id="gw-1")
    assert row["state"] == "down" and row["first_seen"] == T2


async def test_remove_topology_entities_takes_edges_and_mutes():
    device = {"entity_type": "device", "entity_id": "d:Q2XX-AAAA-0001", "name": "Branch MX", "state": "down"}
    hub = {"entity_type": "device", "entity_id": "d:Q2XX-AAAA-0002", "name": "Hub MX", "state": "up"}
    tunnel = {
        "entity_type": "tunnel",
        "entity_id": "vpn:d:Q2XX-AAAA-0002>d:Q2XX-AAAA-0001",
        "name": "Hub MX - Branch MX",
        "state": "down",
        "meta": {"kind": "vpn", "a": "d:Q2XX-AAAA-0002", "b": "d:Q2XX-AAAA-0001"},
    }
    await db_module.apply_topology_entity_states("meraki", 46, [device, hub, tunnel], now=T0)
    await db_module.create_topology_mute(
        "meraki", 46, "entity", entity_type="device", entity_id=device["entity_id"], reason="r", created_by="a"
    )
    rows = await db_module.remove_topology_entities("meraki", 46, [device["entity_id"]])
    assert sorted(r["entity_id"] for r in rows) == sorted([device["entity_id"], tunnel["entity_id"]])
    assert [r["entity_id"] for r in await db_module.list_topology_entity_states("meraki", 46)] == [hub["entity_id"]]
    assert await db_module.list_topology_mutes("meraki", 46) == []
    assert await db_module.remove_topology_entities("meraki", 46, []) == []


# ── Retention ────────────────────────────────────────────────────────────────


async def test_purge_drops_old_transitions_and_stale_entities():
    old = "2000-01-01 00:00:00"
    await tracking.record_snapshot_states("panorama", 14, SNAPSHOTS["panorama"](), now=old)
    await tracking.record_snapshot_states("fmc", 15, SNAPSHOTS["fmc"]())
    deleted = await db_module.purge_topology_availability(30)
    assert deleted > 0
    assert await db_module.list_topology_entity_states("panorama", 14) == []
    assert await db_module.list_topology_entity_states("fmc", 15)
    assert await db_module.get_topology_transitions(provider="fmc", org_ref=15)


async def test_monitoring_retention_cleanup_purges_topology_availability(monkeypatch):
    calls: list[tuple[int, int]] = []

    async def _purge(days: int, sla_days: int) -> int:
        calls.append((days, sla_days))
        return 0

    async def _noop(*_args, **_kwargs):
        return 0

    for name in (
        "delete_old_monitoring_polls",
        "delete_old_monitoring_alerts",
        "delete_old_route_snapshots",
        "delete_expired_suppressions",
    ):
        monkeypatch.setattr(db_module, name, _noop)
    monkeypatch.setattr(monitoring_routes, "metrics_retention_cleanup", _noop)
    monkeypatch.setattr(db_module, "purge_topology_availability", _purge)
    monkeypatch.setitem(monitoring_routes.state.MONITORING_CONFIG, "retention_days", 21)
    monkeypatch.setitem(monitoring_routes.state.MONITORING_CONFIG, "sla_retention_days", 400)
    await monitoring_routes.run_retention_cleanup()
    # The transitions are the entities' SLA record: kept as long as a host's.
    assert calls == [(21, 400)]


# ── HTTP API ─────────────────────────────────────────────────────────────────


@pytest.fixture
def api(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-topology-availability")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    import netcontrol.routes.meraki_topology as topology_routes

    topology_routes._SNAPSHOT_CACHE.clear()

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    csrf = resp.json().get("csrf_token", "")
    return client, {"X-CSRF-Token": csrf}


def test_api_summary_outages_and_transitions_after_sample_collections(api):
    client, headers = api
    for provider in ("meraki", "cato", "aws"):
        resp = client.post(f"/api/sources/sample?provider={provider}", headers=headers)
        assert resp.status_code == 201, resp.text

    resp = client.get("/api/availability/topology/summary?days=7")
    assert resp.status_code == 200
    body = resp.json()
    assert {o["provider"] for o in body["orgs"]} == {"meraki", "cato", "aws"}
    assert body["entity_count"] == len(body["entities"]) == sum(o["entity_count"] for o in body["orgs"])
    assert body["down"] > 0 and body["up"] > 0

    cato = client.get("/api/availability/topology/summary?provider=cato&entity_type=site").json()
    assert cato["entities"] and {e["entity_type"] for e in cato["entities"]} == {"site"}
    expected = sum(
        1
        for e in availability.extract_entity_states("cato", 0, SNAPSHOTS["cato"]())
        if e.entity_type == "site" and e.state == "down"
    )
    assert cato["down"] == expected
    org_ref = cato["entities"][0]["org_ref"]

    outages = client.get(f"/api/availability/topology/outages?provider=cato&org_ref={org_ref}").json()["outages"]
    assert outages and all(o["ongoing"] for o in outages)

    aws = client.get("/api/availability/topology/summary?provider=aws").json()
    assert aws["entities"] and aws["entities"][0]["org_ref"] == -1
    assert {"vpn_connection", "circuit"} <= {e["entity_type"] for e in aws["entities"]}

    transitions = client.get("/api/availability/topology/transitions?provider=meraki&limit=5").json()["transitions"]
    assert len(transitions) == 5 and all(t["old_state"] == "unknown" for t in transitions)


def test_api_validates_parameters(api):
    client, _headers = api
    assert client.get("/api/availability/topology/summary?provider=bogus").status_code == 422
    assert client.get("/api/availability/topology/summary?entity_type=vpc").status_code == 422
    assert client.get("/api/availability/topology/summary?entity_type=service").status_code == 200
    assert client.get("/api/availability/topology/summary?days=0").status_code == 422
    assert client.get("/api/availability/topology/outages?limit=0").status_code == 422
    assert client.get("/api/availability/topology/outages?include_muted=maybe").status_code == 422
    assert client.get("/api/availability/topology/transitions?days=366").status_code == 422
    assert client.get("/api/availability/topology/entity?provider=cato&org_ref=1").status_code == 422


def test_api_entity_detail_of_every_sample_provider(api, monkeypatch):
    client, headers = api
    # One entity's detail reads that entity's measurements, not its whole type's.
    metric_reads: list[dict] = []
    read_metrics = db_module.get_topology_entity_metric_values

    async def _metrics(days, **kwargs):
        metric_reads.append(kwargs)
        return await read_metrics(days, **kwargs)

    monkeypatch.setattr(db_module, "get_topology_entity_metric_values", _metrics)
    for provider in ("meraki", "cato", "aws"):
        assert client.post(f"/api/sources/sample?provider={provider}", headers=headers).status_code == 201
        listed = client.get(f"/api/availability/topology/summary?provider={provider}").json()["entities"]
        down = next((e for e in listed if e["current_state"] == "down"), listed[0])
        key = {k: down[k] for k in ("provider", "org_ref", "entity_type", "entity_id")}
        resp = client.get("/api/availability/topology/entity", params={**key, "days": 7})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        entity = body["entity"]
        assert {k: entity[k] for k in key} == key
        assert entity["raw_status"] == down["raw_status"] and entity["current_state"] == down["current_state"]
        assert "behind" in entity and "sla_status" in entity and "avg_latency_ms" in entity
        assert body["sla"] == [] and body["alerts"] == [] and body["period_days"] == 7
        assert body["host"] is None or isinstance(body["host"]["id"], int)
        assert metric_reads[-1]["entity_id"] == key["entity_id"]
        missing = client.get("/api/availability/topology/entity", params={**key, "entity_id": "no-such-entity"})
        assert missing.status_code == 404


def test_api_outages_mark_muted_entities_and_can_leave_them_out(api):
    client, headers = api
    assert client.post("/api/sources/sample?provider=cato", headers=headers).status_code == 201
    url = "/api/availability/topology/outages?provider=cato"
    outages = client.get(url).json()["outages"]
    assert len(outages) >= 2 and not any(o["muted"] for o in outages)
    first = outages[0]
    target = {k: first[k] for k in ("provider", "org_ref", "entity_type", "entity_id")}
    resp = client.post(
        "/api/availability/topology/mutes/bulk", json={"reason": "expected down", "entities": [target]}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    marked = client.get(url).json()["outages"]
    key = (first["entity_type"], first["entity_id"])
    assert {o["muted"] for o in marked if (o["entity_type"], o["entity_id"]) == key} == {True}
    unmuted = [o for o in marked if not o["muted"]]
    assert unmuted and len(unmuted) < len(marked)

    # An ongoing outage's duration grows with the clock, so two requests a
    # second apart differ in it; compare everything else.
    def _steady(rows):
        return [{k: v for k, v in o.items() if k != "duration_seconds"} for o in rows]

    assert _steady(client.get(f"{url}&include_muted=false").json()["outages"]) == _steady(unmuted)
    assert _steady(client.get(f"{url}&include_muted=false&limit=1").json()["outages"]) == _steady(unmuted[:1])


# ── Metrics and SLA targets of topology entities ─────────────────────────────

_GW = "uplink:w:{name}>d:fw-edge-1.example.com:Gateway"


async def test_reported_metrics_are_stored_and_outlive_the_raw_retention(notifications):
    snapshot = SNAPSHOTS["opnsense"]()
    await tracking.record_snapshot_states("opnsense", 31, snapshot, now=T0)
    await tracking.record_snapshot_states("opnsense", 31, snapshot, now=T1)
    values = await db_module.get_topology_entity_metric_values(7, now=T2, provider="opnsense", org_ref=31)
    wan = values["entities"][("opnsense", 31, "uplink", _GW.format(name="WAN_GW"))]
    assert wan["avg_latency_ms"] == 4.2 and wan["jitter_ms"] == 0.3 and wan["avg_packet_loss_pct"] == 0.0
    assert wan["latency_samples"] == 2 and wan["packet_loss_samples"] == 2
    down = values["entities"][("opnsense", 31, "uplink", _GW.format(name="WAN2_GW"))]
    assert down["avg_latency_ms"] is None and down["avg_packet_loss_pct"] == 100.0
    # Gateways without monitor data and tunnels report nothing.
    assert ("opnsense", 31, "uplink", _GW.format(name="CORE_GW")) not in values["entities"]
    assert all(key[2] == "uplink" for key in values["entities"])

    history = await db_module.get_topology_entity_metric_history(
        "opnsense", 31, "uplink", _GW.format(name="WAN_GW6"), days=7, now=T2
    )
    assert [s["latency_ms"] for s in history["samples"]] == [182.5, 182.5]
    assert [d["day"] for d in history["daily"]] == ["2026-01-01", "2026-01-02"]
    assert history["daily"][0]["latency"] == {"avg": 182.5, "min": 182.5, "max": 182.5, "samples": 1}

    # The raw samples are gone after the monitoring retention; the daily rows stay.
    await db_module.purge_topology_entity_metrics(30, 3650)
    history = await db_module.get_topology_entity_metric_history(
        "opnsense", 31, "uplink", _GW.format(name="WAN_GW"), days=365, now=T2
    )
    assert history["samples"] == [] and len(history["daily"]) == 2
    assert history["summary"]["avg_latency_ms"] == 4.2 and history["summary"]["latency_samples"] == 2


async def test_topology_sla_targets_are_evaluated_and_alert_once(notifications, monkeypatch):
    from datetime import UTC, datetime

    import routes.db.monitoring as db_monitoring

    async def _created(event: dict) -> None:
        notifications.append(event)

    # An entity with no inventory host gets an alert row about the entity:
    # its notice comes through the alert-created hook.
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _created)

    snapshot = SNAPSHOTS["opnsense"]()
    await tracking.record_snapshot_states("opnsense", 32, snapshot, now=T0)
    await tracking.record_snapshot_states("opnsense", 32, snapshot, now=T1)
    latency = await db_module.create_sla_target(
        "Gateway latency", "latency", 50.0, 100.0, window_days=7, provider="opnsense", org_ref=32, entity_type="uplink"
    )
    uptime = await db_module.create_sla_target(
        "Gateway uptime", "uptime", 99.0, 95.0, window_days=7, provider="opnsense", org_ref=32, entity_type="uplink"
    )
    try:
        result = await monitoring_routes.run_sla_cycle(datetime(2026, 1, 2, 12, tzinfo=UTC))
        topology = result["topology_evaluation"]
        assert topology["targets"] >= 2 and topology["breach"] >= 2
        # A topology target is never evaluated for inventory hosts.
        assert await db_module.get_sla_compliance(target_id=latency) == []

        rows = await db_module.get_topology_sla_compliance(provider="opnsense", org_ref=32, target_id=latency)
        by_name = {r["name"]: (r["status"], r["value"], r["sample_count"]) for r in rows}
        assert by_name["fw-edge-1.example.com WAN_GW"] == ("met", 4.2, 2)
        assert by_name["fw-edge-1.example.com WAN_GW6"] == ("breach", 182.5, 2)
        assert by_name["fw-edge-1.example.com WAN2_GW"][0] == "no_data"
        assert by_name["fw-edge-1.example.com CORE_GW"][0] == "no_data"
        uptimes = {
            r["name"]: r["status"]
            for r in await db_module.get_topology_sla_compliance(provider="opnsense", org_ref=32, target_id=uptime)
        }
        assert uptimes["fw-edge-1.example.com WAN2_GW"] == "breach"  # down the whole window
        assert uptimes["fw-edge-1.example.com WAN_GW"] == "met"

        alerts = [e for e in notifications if e["alert_type"] == "sla_breach" and ":opnsense:32:" in e["dedup_key"]]
        assert {e["dedup_key"] for e in alerts} == {
            f"sla:topo:{latency}:opnsense:32:uplink:{_GW.format(name='WAN_GW6')}",
            f"sla:topo:{uptime}:opnsense:32:uplink:{_GW.format(name='WAN2_GW')}",
        }
        assert all(e["severity"] == "critical" and e["host_id"] is None for e in alerts)
        assert {e["subject_kind"] for e in alerts} == {"entity"}
        rows_open = await db_module.get_monitoring_alerts(acknowledged=False, metric="sla_latency")
        assert [(r["subject_kind"], r["subject_ref"]) for r in rows_open if ":opnsense:32:" in r["dedup_key"]] == [
            ("entity", f"opnsense:32:uplink:{_GW.format(name='WAN_GW6')}")
        ]
        assert "Gateway latency" in next(e["message"] for e in alerts if str(latency) in e["dedup_key"])

        # Unchanged status: no second alert; the history has one row per entity.
        await monitoring_routes.run_sla_cycle(datetime(2026, 1, 2, 13, tzinfo=UTC))
        again = [e for e in notifications if e["alert_type"] == "sla_breach" and ":opnsense:32:" in e["dedup_key"]]
        assert len(again) == len(alerts)
        history = await db_module.get_topology_sla_compliance_history(target_id=latency)
        assert len(history) == len(rows)
    finally:
        await db_module.delete_sla_target(latency)
        await db_module.delete_sla_target(uptime)
    assert await db_module.get_topology_sla_compliance(provider="opnsense", org_ref=32) == []


def test_api_topology_sla_targets_metrics_and_compliance(api):
    import netcontrol.routes.meraki_topology as topology_routes

    client, headers = api
    built = client.post("/api/sources/sample?provider=opnsense", headers=headers)
    assert built.status_code == 201, built.text
    org_ref = built.json()["org_ref"]

    bad = {"name": "x", "metric": "latency", "provider": "opnsense", "host_id": 1}
    assert client.post("/api/sla/targets", json=bad, headers=headers).status_code == 400
    bad = {"name": "x", "metric": "latency", "provider": "bogus"}
    assert client.post("/api/sla/targets", json=bad, headers=headers).status_code == 400
    bad = {"name": "x", "metric": "latency", "provider": "opnsense", "entity_type": "vpc"}
    assert client.post("/api/sla/targets", json=bad, headers=headers).status_code == 400
    body = {
        "name": "OPNsense gateway latency",
        "metric": "latency",
        "target_value": 50,
        "warning_value": 100,
        "window_days": 7,
        "provider": "opnsense",
        "org_ref": org_ref,
        "entity_type": "uplink",
    }
    created = client.post("/api/sla/targets", json=body, headers=headers)
    assert created.status_code == 201, created.text
    target_id = created.json()["id"]
    try:
        target = next(t for t in client.get("/api/sla/targets").json() if t["id"] == target_id)
        assert (target["provider"], target["org_ref"], target["entity_type"]) == ("opnsense", org_ref, "uplink")
        assert client.post("/api/sla/evaluate", headers=headers).status_code == 200

        rows = client.get(f"/api/sla/compliance?scope=topology&provider=opnsense&org_ref={org_ref}").json()
        statuses = {r["name"]: r["status"] for r in rows if r["target_id"] == target_id}
        assert statuses["fw-edge-1.example.com WAN_GW"] == "met"
        assert statuses["fw-edge-1.example.com WAN_GW6"] == "breach"
        assert all(r["target_id"] != target_id for r in client.get("/api/sla/compliance").json())
        history = client.get(f"/api/sla/compliance/history?scope=topology&target_id={target_id}").json()
        assert len(history) == len(statuses)

        summary = client.get(f"/api/availability/topology/summary?provider=opnsense&org_ref={org_ref}").json()
        gw6 = next(e for e in summary["entities"] if e["name"] == "fw-edge-1.example.com WAN_GW6")
        assert gw6["avg_latency_ms"] == 182.5 and gw6["jitter_ms"] == 40.1 and gw6["sla_status"] == "breach"
        tunnel = next(e for e in summary["entities"] if e["entity_type"] == "tunnel")
        assert tunnel["avg_latency_ms"] is None and tunnel["sla_status"] is None

        metrics = client.get(
            "/api/availability/topology/metrics",
            params={"provider": "opnsense", "org_ref": org_ref, "entity_type": "uplink", "entity_id": gw6["entity_id"]},
        )
        assert metrics.status_code == 200, metrics.text
        found = metrics.json()
        assert found["samples"][-1]["latency_ms"] == 182.5 and found["daily"] and found["summary"]["jitter_ms"] == 40.1
        assert client.get("/api/availability/topology/metrics?provider=opnsense").status_code == 422

        detail = client.get(
            "/api/availability/topology/entity",
            params={"provider": "opnsense", "org_ref": org_ref, "entity_type": "uplink", "entity_id": gw6["entity_id"]},
        ).json()
        missed = next(r for r in detail["sla"] if r["target_id"] == target_id)
        assert missed["status"] == "breach" and missed["value"] == 182.5 and missed["target_value"] == 50
        assert missed["metric"] == "latency" and missed["window_days"] == 7
        assert detail["entity"]["sla_status"] == "breach"
    finally:
        assert client.delete(f"/api/sla/targets/{target_id}", headers=headers).status_code == 200
        # The demo firewall's subnets must not reach other test files' maps.
        assert client.delete(f"/api/sources/{org_ref}", headers=headers).status_code == 200
        topology_routes._SNAPSHOT_CACHE.clear()


# ── A WAN link that reads as an empty port ───────────────────────────────────


def _meraki_wans(lost: bool) -> dict:
    """The sample with one working uplink (``lost``: reading as not
    connected) and, on the same appliance, a port that never had a link."""
    raw = meraki_raw()
    row = next(r for r in raw["org"]["uplink_statuses"] if r["uplinks"][0]["status"] == "active")
    if lost:
        row["uplinks"][0] = {"interface": "wan1", "status": "not connected"}
    row["uplinks"].append({"interface": "cellular", "status": "not connected"})
    return build_meraki(raw)


def _cato_wans(lost: bool) -> dict:
    """The sample with one working WAN link (``lost``: disconnected with no
    address) and, on the same Socket, a port that never had a link."""
    raw = cato_raw()
    interfaces = next(
        d["interfaces"] for s in raw["sites"] for d in s.get("devices") or [] if d.get("interfaces")
    )
    link = next(i for i in interfaces if i["connected"])
    if lost:
        link.update(connected=False, tunnelRemoteIP=None, tunnelRemoteIPInfo=None)
    interfaces.append({"id": "unused", "name": "Unused port", "connected": False})
    return build_cato(raw)


@pytest.mark.parametrize(("provider", "build"), [("meraki", _meraki_wans), ("cato", _cato_wans)])
async def test_a_tracked_link_that_reads_as_an_empty_port_is_down(notifications, provider, build):
    base, lost = build(False), build(True)
    await tracking.record_snapshot_states(provider, 61, base, now=T0)
    result = await tracking.record_snapshot_states(provider, 61, lost, now=T1)

    changed = [t for t in result["alerts"] if t["entity_type"] == "uplink"]
    assert [(t["old_state"], t["new_state"]) for t in changed] == [("up", "down")]
    assert result["removed"] == 0
    assert any(e["dedup_key"].endswith(changed[0]["entity_id"]) for e in notifications)

    # Still down at the next collection, and the empty port was never added.
    again = await tracking.record_snapshot_states(provider, 61, lost, now=T2)
    assert again["alerts"] == [] and again["removed"] == 0
    rows = await db_module.list_topology_entity_states(provider, 61)
    states = {r["entity_id"]: r["state"] for r in rows if r["entity_type"] == "uplink"}
    assert states[changed[0]["entity_id"]] == "down"
    assert len(states) == sum(1 for e in availability.extract_entity_states(provider, 61, base) if e.entity_type == "uplink")
