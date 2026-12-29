"""Status-only reads of the topology sources (netcontrol/routes/source_status.py).

Covers, with no network access (the vendors' sample fixtures and stand-in
clients):
  * snapshots  - a Meraki / Cato status read rebuilt with the vendor's
                 normaliser gives the ids and states of a full collection;
                 an AWS read laid over the stored discovery changes only
                 what it refreshed
  * tracking   - a status read records transitions and raises / recovers
                 alerts like a collection, never adds, removes or marks
                 missing an entity and touches nothing but its state
  * scheduling - the global interval, a source's own one, 0 = off, the
                 monitoring floor, skipping a source while it is collected,
                 back-off after a failed read
  * warnings   - a refused call is one warning; the rest is applied
  * API        - the per-source override on PUT /api/sources/{id} and the
                 read times in the availability summary
"""

from __future__ import annotations

import copy
import json
import logging

import netcontrol.routes.source_status as source_status
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations import availability
from netcontrol.integrations.aws.normalize import build_snapshot as build_aws
from netcontrol.integrations.aws.sample import build_sample as aws_sample
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato, status_snapshot as cato_status
from netcontrol.integrations.cato.sample import build_sample_raw as cato_raw
from netcontrol.integrations.meraki.client import MerakiApiError
from netcontrol.integrations.meraki.collector import STATUS_READS, read_statuses
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki, status_snapshot as meraki_status
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw
from netcontrol.routes import meraki_topology, state
from netcontrol.routes.cloud_status import StatusRows, overlay, status_snapshot as cloud_status_snapshot

from stored_notices import capture_stored_notices

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-01 00:05:00"
T2 = "2026-01-01 00:10:00"


def _states(provider: str, snapshot: dict) -> dict[tuple[str, str], str]:
    return {(e.entity_type, e.entity_id): e.state for e in availability.extract_entity_states(provider, 1, snapshot)}


def _meraki_statuses(raw: dict) -> dict:
    return {"org": {key: copy.deepcopy(raw["org"].get(key)) for key, _path, _per in STATUS_READS}, "errors": []}


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    capture_stored_notices(monkeypatch, _capture)
    return events


@pytest.fixture(autouse=True)
def _fresh_clock():
    source_status._LAST_READ.clear()
    source_status._BACKOFF.clear()
    yield
    source_status._LAST_READ.clear()
    source_status._BACKOFF.clear()


# ── Snapshots ────────────────────────────────────────────────────────────────


def test_meraki_status_snapshot_matches_the_full_collection():
    raw = meraki_raw()
    full = build_meraki(raw)
    status = meraki_status(full, _meraki_statuses(raw))
    assert _states("meraki", status) == _states("meraki", full)
    # Only state is in it: no LAN links, no clients, no configuration.
    assert not [e for e in status["edges"] if e["kind"] == "lan"]


def test_meraki_status_snapshot_reads_fresh_states():
    raw = meraki_raw()
    full = build_meraki(raw)
    statuses = _meraki_statuses(raw)
    row = statuses["org"]["device_statuses"][0]
    row["status"] = "offline"
    states = _states("meraki", meraki_status(full, statuses))
    assert states[("device", f"d:{row['serial']}")] == "down"


def test_cato_status_snapshot_matches_the_full_collection_and_reads_site_state():
    raw = cato_raw()
    full = build_cato(raw)
    sites = {"sites": copy.deepcopy(raw["sites"])}
    assert _states("cato", cato_status(full, sites)) == _states("cato", full)
    target = sites["sites"][0]
    target["connectivityStatus"] = "disconnected"
    states = _states("cato", cato_status(full, sites))
    assert states[("site", str(target["id"]))] == "down"


def _aws_rows():
    resources, connections = aws_sample()
    for row in (*resources, *connections):
        row.setdefault("account_id", 1)
    return [{"id": 1, "name": "demo", "account_identifier": "sample"}], resources, connections


def test_aws_overlay_changes_only_what_the_read_refreshed():
    accounts, resources, connections = _aws_rows()
    before = _states("aws", build_aws(accounts, resources, connections))
    fresh = StatusRows()
    vpn = next(r for r in resources if r["resource_type"] == "vpn_connection")
    meta = vpn.get("metadata") or json.loads(vpn.get("metadata_json") or "{}")
    tunnels = [{**t, "status": "DOWN"} for t in meta["tunnels"]]
    fresh.resources.append(
        {"resource_uid": vpn["resource_uid"], "status": "available", "metadata": {"tunnels": tunnels}}
    )
    vif = next(c for c in connections if c["connection_type"] == "direct_connect_virtual_interface")
    keys = ("source_resource_uid", "target_resource_uid", "connection_type")
    fresh.connections.append({**{k: vif[k] for k in keys}, "state": "down"})
    # A row the discovery never stored is not added.
    fresh.resources.append({"resource_uid": "aws:instance:i-0new", "status": "running"})
    after = _states("aws", cloud_status_snapshot(build_aws, accounts, resources, connections, fresh))
    assert after.keys() == before.keys()
    changed = {key for key in after if after[key] != before[key]}
    assert {t for t, _ in changed} == {"vpn_connection", "circuit"}
    assert all(after[key] == "down" for key in changed)


def test_overlay_keeps_stored_metadata_and_rows():
    resources = [{"resource_uid": "aws:vpc:vpc-1", "status": "available", "metadata_json": '{"a": 1}'}]
    fresh = StatusRows()
    fresh.resources.append({"resource_uid": "aws:vpc:vpc-1", "status": "pending", "metadata": {"b": 2}})
    merged, links = overlay(resources, [], fresh)
    assert merged == [{**resources[0], "status": "pending", "metadata": {"a": 1, "b": 2}}] and links == []
    assert resources[0]["status"] == "available"  # the stored rows are not changed


def _stored(rows: list[dict]) -> list[dict]:
    """Rows as the database hands them out: metadata as JSON text."""
    return [
        {**{k: v for k, v in r.items() if k != "metadata"}, "metadata_json": json.dumps(r.get("metadata") or {})}
        for r in rows
    ]


class _Pager:
    def __init__(self, calls: list, answers: dict) -> None:
        self.calls, self.answers = calls, answers

    def list_all(self):
        self.calls.append(("circuits",))
        return self.answers.get(("circuits",), [])

    def list(self, *args):
        self.calls.append(args)
        return self.answers.get(args, [])


def test_azure_read_asks_only_the_stored_groups_and_vnets(monkeypatch):
    from netcontrol.integrations.azure.normalize import build_snapshot as build_azure
    from netcontrol.integrations.azure.sample import build_sample as azure_sample
    from netcontrol.routes import cloud_status

    resources, connections = azure_sample()
    accounts = [{"id": 1, "name": "demo", "account_identifier": "sample"}]
    stored_resources, stored_connections = _stored(resources), _stored(connections)
    before = _states("azure", build_azure(accounts, resources, connections))
    hub = "/subscriptions/sample/resourceGroups/rg-hub/providers/Microsoft.Network"
    calls: list = []
    answers = {
        # A site-to-site connection whose provisioning failed.
        ("rg-hub",): [
            {
                "id": f"{hub}/connections/hq-s2s",
                "name": "hq-s2s",
                "connection_type": "IPsec",
                "provisioning_state": "Failed",
                "virtual_network_gateway1": {"id": f"{hub}/virtualNetworkGateways/vgw-hub"},
                "local_network_gateway2": {"id": f"{hub}/localNetworkGateways/lng-hq"},
            }
        ],
        # The hub VNet's peering to the prod VNet went down.
        ("rg-hub", "hub-vnet"): [
            {
                "name": "hub-to-prod",
                "peering_state": "Disconnected",
                "remote_virtual_network": {
                    "id": "/subscriptions/sample/resourceGroups/rg-prod/providers/Microsoft.Network/virtualNetworks/prod-vnet"
                },
            }
        ],
    }

    class _Network:
        express_route_circuits = _Pager(calls, answers)
        virtual_network_gateway_connections = _Pager(calls, answers)
        virtual_network_peerings = _Pager(calls, answers)

    monkeypatch.setattr(cloud_status, "_azure_network_client", lambda *_a: _Network())
    account = {"id": 1, "auth_config": {"subscription_id": "sample"}}
    fresh = cloud_status.read_azure_status(account, stored_resources, stored_connections)
    assert fresh.warnings == []
    # One list per resource group with a gateway connection, one per peered VNet.
    assert sorted(calls) == sorted(
        [("circuits",), ("rg-hub",), ("rg-hub", "hub-vnet"), ("rg-prod", "prod-vnet"), ("rg-west", "apps-west-vnet")]
    )
    after = _states("azure", cloud_status_snapshot(build_azure, accounts, stored_resources, stored_connections, fresh))
    changed = {key: after[key] for key in after if after[key] != before.get(key)}
    assert sorted(t for t, _ in changed) == ["peering", "vpn_connection"]
    assert set(changed.values()) == {"down"}


def test_azure_refused_call_is_a_warning_and_throttling_raises(monkeypatch):
    from netcontrol.routes import cloud_status

    class _Refused(Exception):
        def __init__(self, status: int) -> None:
            super().__init__(f"HTTP {status}")
            self.status_code = status

    class _Network:
        def __init__(self, status: int) -> None:
            self.status = status

        @property
        def express_route_circuits(self):
            raise _Refused(self.status)

        virtual_network_gateway_connections = _Pager([], {})
        virtual_network_peerings = _Pager([], {})

    account = {"id": 1, "auth_config": {"subscription_id": "sample"}}
    monkeypatch.setattr(cloud_status, "_azure_network_client", lambda *_a: _Network(403))
    found = cloud_status.read_azure_status(account, [], [])
    assert len(found.warnings) == 1 and "expressRouteCircuits" in found.warnings[0]
    monkeypatch.setattr(cloud_status, "_azure_network_client", lambda *_a: _Network(429))
    with pytest.raises(cloud_status.CloudStatusThrottled):
        cloud_status.read_azure_status(account, [], [])
    monkeypatch.setattr(cloud_status, "_azure_network_client", lambda *_a: _Network(500))
    with pytest.raises(_Refused):
        cloud_status.read_azure_status(account, [], [])


class _ClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "no"}}


class _AwsClient:
    """A stand-in boto3 client: each operation answers from ``answers``
    (an exception instance is raised)."""

    def __init__(self, calls: list, answers: dict) -> None:
        self.calls, self.answers = calls, answers

    def can_paginate(self, _operation: str) -> bool:
        return False

    def __getattr__(self, operation: str):
        def call(**kwargs):
            self.calls.append((operation, kwargs))
            answer = self.answers.get(operation, {})
            if isinstance(answer, Exception):
                raise answer
            return answer

        return call


def _stand_in_aws(monkeypatch, answers: dict) -> list:
    from netcontrol.routes import cloud_status

    calls: list = []
    monkeypatch.setattr(cloud_status, "aws_sdk_errors", lambda: (OSError, _ClientError))
    monkeypatch.setattr(cloud_status, "aws_account", lambda *_a: object())
    monkeypatch.setattr(cloud_status, "_aws_regions", lambda *_a: ["us-east-1"])
    monkeypatch.setattr(cloud_status, "region_client", lambda _s, _service, _r: _AwsClient(calls, answers))
    return calls


def test_aws_read_asks_the_state_calls_and_warns_on_a_denied_one(monkeypatch):
    from netcontrol.routes import cloud_status

    calls = _stand_in_aws(
        monkeypatch,
        {
            "describe_instance_status": {
                "InstanceStatuses": [{"InstanceId": "i-0f7d001", "InstanceState": {"Name": "stopped"}}]
            },
            "describe_vpn_connections": {"VpnConnections": []},
            "describe_transit_gateway_attachments": {"TransitGatewayAttachments": []},
            "describe_vpc_peering_connections": _ClientError("UnauthorizedOperation"),
            "describe_connections": {"connections": []},
            "describe_virtual_interfaces": {"virtualInterfaces": []},
        },
    )
    found = cloud_status.read_aws_status({"id": 1, "auth_config": {}})
    assert [c[0] for c in calls] == [
        "describe_instance_status",
        "describe_vpn_connections",
        "describe_transit_gateway_attachments",
        "describe_vpc_peering_connections",
        "describe_connections",
        "describe_virtual_interfaces",
    ]
    assert calls[0][1] == {"IncludeAllInstances": True}
    assert found.resources == [{"resource_uid": "aws:instance:i-0f7d001", "status": "stopped"}]
    assert len(found.warnings) == 1 and "DescribeVpcPeeringConnections in us-east-1" in found.warnings[0]


@pytest.mark.parametrize(
    ("error", "raised"),
    [("Throttling", "CloudStatusThrottled"), ("InternalError", "_ClientError")],
)
def test_aws_throttling_or_failure_fails_the_read(monkeypatch, error, raised):
    from netcontrol.routes import cloud_status

    _stand_in_aws(monkeypatch, {"describe_instance_status": _ClientError(error)})
    with pytest.raises(Exception) as caught:
        cloud_status.read_aws_status({"id": 1, "auth_config": {}})
    assert type(caught.value).__name__ == raised


# ── Tracking ─────────────────────────────────────────────────────────────────


async def test_status_read_alerts_recovers_and_never_removes(notifications):
    raw = meraki_raw()
    full = build_meraki(raw)
    await tracking.record_snapshot_states("meraki", 21, full, snapshot_ref="snapshot:1", now=T0)
    stored = {(r["entity_type"], r["entity_id"]): r for r in await db_module.list_topology_entity_states("meraki", 21)}

    statuses = _meraki_statuses(raw)
    row = statuses["org"]["device_statuses"][0]
    row["status"] = "offline"
    # A device the status read does not report, and one it reports that the
    # tracker has never seen.
    statuses["org"]["device_statuses"].pop()
    status = meraki_status(full, statuses)
    status["nodes"] = [n for n in status["nodes"] if n["id"] != f"d:{raw['devices'][-1]['serial']}"]
    status["nodes"].append({**status["nodes"][0], "id": "d:NEW-0000-0001", "label": "brand new"})
    status["org"]["name"] = "renamed by a status read"

    result = await tracking.record_snapshot_states(
        "meraki", 21, status, snapshot_ref="status read", now=T1, status_read=True, base_snapshot=full
    )
    device = ("device", f"d:{row['serial']}")
    assert [(t["entity_id"], t["old_state"], t["new_state"]) for t in result["transitions"]] == [
        (device[1], "up", "down")
    ]
    assert result["removed"] == 0 and result["missing"] == 0 and result["new"] == 0
    assert len(notifications) == 1 and notifications[0]["dedup_key"] == f"topo:meraki:21:device:{device[1]}"

    after = {(r["entity_type"], r["entity_id"]): r for r in await db_module.list_topology_entity_states("meraki", 21)}
    assert after.keys() == stored.keys()  # nothing added, nothing removed
    assert not any(r["missing"] for r in after.values())
    assert after[device]["state"] == "down" and after[device]["state_since"] == T1
    for key, before in stored.items():
        for column in ("name", "site", "model", "meta", "last_seen", "org_name"):
            assert after[key][column] == before[column], (key, column)
    transitions = await db_module.get_topology_transitions(
        provider="meraki", org_ref=21, entity_id=device[1], days=3650
    )
    assert transitions[0]["snapshot_ref"] == "status read"

    # Recovered at the next status read.
    back = await tracking.record_snapshot_states(
        "meraki", 21, meraki_status(full, _meraki_statuses(raw)), now=T2, status_read=True, base_snapshot=full
    )
    assert [t["entity_id"] for t in back["recoveries"]] == [device[1]]
    assert len(notifications) == 1


async def test_status_read_does_not_touch_the_stored_snapshot(monkeypatch, notifications):
    raw = meraki_raw()
    full = build_meraki(raw)
    org = await db_module.create_meraki_org("Branch org", org_id="123456", api_key="k-123")
    snapshot_id = await db_module.create_meraki_snapshot(org["id"], full)
    await tracking.record_snapshot_states("meraki", org["id"], full, now=T0)
    statuses = _meraki_statuses(raw)
    statuses["org"]["device_statuses"][0]["status"] = "offline"
    _stand_in_meraki(monkeypatch, statuses)

    source = next(s for s in await source_status.status_sources() if s.org_ref == org["id"])
    result = await source_status.read_source(source)
    assert result["ok"] and result["changes"] == 1
    assert (await db_module.get_meraki_snapshot(snapshot_id))["snapshot"] == json.loads(json.dumps(full))
    assert [r["id"] for r in await db_module.list_meraki_snapshots(org["id"], 10)] == [snapshot_id]


# ── Reads, warnings and scheduling ───────────────────────────────────────────


class _FakeMeraki:
    """Answers ``get_all`` from ``answers`` by path suffix; an int answer is
    the HTTP status of a refusal."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.paths: list[str] = []
        self.stats = {"requests": 0}

    async def get_all(self, path: str, params=None, per_page=None):
        self.paths.append(path)
        for suffix, answer in self.answers.items():
            if path.endswith(suffix):
                if isinstance(answer, int):
                    raise MerakiApiError(f"HTTP {answer}", status_code=answer)
                return copy.deepcopy(answer)
        raise AssertionError(f"unexpected call {path}")

    async def get(self, path: str, params=None):
        return await self.get_all(path, params=params)


def _stand_in_meraki(monkeypatch, statuses: dict, refused: dict[str, int] | None = None) -> _FakeMeraki:
    answers: dict[str, object] = {suffix: statuses["org"][key] for key, suffix, _per in STATUS_READS}
    answers.update(refused or {})
    fake = _FakeMeraki(answers)

    async def _poll_client(org: dict):
        return fake, str(org.get("org_id"))

    import netcontrol.routes.meraki_alerts as meraki_alerts

    monkeypatch.setattr(meraki_alerts, "_poll_client", _poll_client)
    return fake


async def test_read_statuses_asks_three_calls_and_records_a_refused_one():
    raw = meraki_raw()
    statuses = _meraki_statuses(raw)
    fake = _FakeMeraki(
        {
            "devices/statuses": statuses["org"]["device_statuses"],
            "uplinks/statuses": 403,
            "appliance/vpn/statuses": statuses["org"]["vpn_statuses"],
        }
    )
    found = await read_statuses(fake, "123456")
    assert sorted(fake.paths) == sorted(f"organizations/123456/{suffix}" for _k, suffix, _p in STATUS_READS)
    assert "uplink_statuses" not in found["org"] and found["org"]["vpn_statuses"]
    assert [(e["scope"], e["status"]) for e in found["errors"]] == [("org", 403)]


async def test_read_statuses_needs_the_device_statuses():
    fake = _FakeMeraki({"devices/statuses": 401})
    with pytest.raises(MerakiApiError):
        await read_statuses(fake, "123456")


async def test_refused_call_is_one_warning_and_the_rest_applies(monkeypatch, notifications, caplog):
    raw = meraki_raw()
    full = build_meraki(raw)
    org = await db_module.create_meraki_org("Refused org", org_id="123457", api_key="k-123")
    await db_module.create_meraki_snapshot(org["id"], full)
    await tracking.record_snapshot_states("meraki", org["id"], full, now=T0)
    statuses = _meraki_statuses(raw)
    statuses["org"]["device_statuses"][0]["status"] = "offline"
    _stand_in_meraki(monkeypatch, statuses, refused={"uplinks/statuses": 403})

    source = next(s for s in await source_status.status_sources() if s.org_ref == org["id"])
    with caplog.at_level(logging.WARNING, logger="plexus.source_status"):
        result = await source_status.read_source(source)
    assert result["ok"] and result["changes"] == 1
    assert len(result["warnings"]) == 1 and "uplinks/statuses" in result["warnings"][0]
    assert len([r for r in caplog.records if "refused" in r.getMessage()]) == 1
    # The uplinks were not read: they keep their state, and stay tracked.
    uplinks = await db_module.list_topology_entity_states("meraki", org["id"], "uplink")
    assert uplinks and not any(u["missing"] for u in uplinks)
    (row,) = [r for r in await db_module.list_source_status_reads() if r["org_ref"] == org["id"]]
    assert row["last_ok_at"] and row["last_error"] == "" and len(row["warnings"]) == 1
    assert row["change_count"] == 1 and row["entity_count"] > 0


async def test_failed_read_backs_off_and_is_recorded(monkeypatch, notifications):
    raw = meraki_raw()
    org = await db_module.create_meraki_org("Throttled org", org_id="123458", api_key="k-123")
    await db_module.create_meraki_snapshot(org["id"], build_meraki(raw))
    _stand_in_meraki(monkeypatch, _meraki_statuses(raw), refused={"devices/statuses": 429})
    result = await source_status.run_status_reads(now=1000.0)
    assert result["failed"] == 1 and result["read"] == 0
    key = ("meraki", org["id"])
    assert source_status._BACKOFF[key]["next_at"] > 1000.0
    (row,) = await db_module.list_source_status_reads()
    assert "429" in row["last_error"] and row["last_ok_at"] is None
    # Not due again while backing off, though its interval has passed.
    later = await source_status.run_status_reads(now=1000.0 + 301)
    assert later["due"] == 0


def test_interval_global_override_and_floor(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 60)
    monkeypatch.setitem(state.MONITORING_CONFIG, "source_status_interval_seconds", 300)
    assert source_status.global_interval() == 300
    assert source_status.source_interval({"status_interval_seconds": None}) == 300
    assert source_status.source_interval({"status_interval_seconds": 120}) == 120
    assert source_status.source_interval({"status_interval_seconds": 10}) == 60  # the monitoring floor
    assert source_status.source_interval({"status_interval_seconds": 0}) == 0  # off for this source
    monkeypatch.setitem(state.MONITORING_CONFIG, "source_status_interval_seconds", 0)
    assert source_status.source_interval({"status_interval_seconds": None}) == 0
    assert source_status.source_interval({"status_interval_seconds": 120}) == 120


def test_settings_sanitizer_bounds_the_interval():
    sanitize = state._sanitize_monitoring_config
    assert sanitize(None)["source_status_interval_seconds"] == 300
    assert sanitize({"source_status_interval_seconds": 0})["source_status_interval_seconds"] == 0
    assert (
        sanitize({"min_interval_seconds": 120, "source_status_interval_seconds": 30})["source_status_interval_seconds"]
        == 120
    )
    assert sanitize({"source_status_interval_seconds": 10**9})["source_status_interval_seconds"] == 86400


def _source(interval: int, *, busy: bool = False) -> source_status.StatusSource:
    return source_status.StatusSource("meraki", 7, "org", interval, busy=busy)


def test_due_respects_interval_off_busy_and_backoff():
    assert source_status._due(_source(300), 1000.0)  # never read
    source_status._LAST_READ[("meraki", 7)] = 1000.0
    assert not source_status._due(_source(300), 1299.0)
    assert source_status._due(_source(300), 1300.0)
    assert not source_status._due(_source(0), 5000.0)  # 0 = off
    assert not source_status._due(_source(300, busy=True), 5000.0)  # its collection runs
    source_status._BACKOFF[("meraki", 7)] = {"failures": 1, "next_at": 6000.0}
    assert not source_status._due(_source(300), 5000.0)


async def test_source_being_collected_is_skipped(monkeypatch, notifications):
    raw = meraki_raw()
    org = await db_module.create_meraki_org("Busy org", org_id="123459", api_key="k-123")
    await db_module.create_meraki_snapshot(org["id"], build_meraki(raw))
    fake = _stand_in_meraki(monkeypatch, _meraki_statuses(raw))
    monkeypatch.setitem(meraki_topology._running_builds, org["id"], "job-1")
    result = await source_status.run_status_reads(now=1000.0)
    assert result["due"] == 0 and fake.paths == []


async def test_global_zero_turns_reads_off_and_source_override_wins(monkeypatch, notifications):
    raw = meraki_raw()
    org = await db_module.create_meraki_org("Own interval org", org_id="123460", api_key="k-123")
    await db_module.create_meraki_snapshot(org["id"], build_meraki(raw))
    fake = _stand_in_meraki(monkeypatch, _meraki_statuses(raw))
    monkeypatch.setitem(state.MONITORING_CONFIG, "source_status_interval_seconds", 0)
    assert (await source_status.run_status_reads(now=1000.0))["due"] == 0 and fake.paths == []
    await db_module.update_meraki_org(org["id"], status_interval_seconds=120)
    assert (await source_status.run_status_reads(now=1000.0))["read"] == 1
    assert (await source_status.run_status_reads(now=1100.0))["due"] == 0
    assert (await source_status.run_status_reads(now=1120.0))["read"] == 1
    await db_module.update_meraki_org(org["id"], status_interval_seconds=0)
    assert (await source_status.run_status_reads(now=5000.0))["due"] == 0


async def test_never_collected_source_reads_nothing(monkeypatch):
    await db_module.create_meraki_org("New org", org_id="123461", api_key="k-123")
    fake = _stand_in_meraki(monkeypatch, _meraki_statuses(meraki_raw()))
    result = await source_status.run_status_reads(now=1000.0)
    assert result["read"] == 0 and result["failed"] == 0 and fake.paths == []


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def api(monkeypatch, request):
    import netcontrol.app as app_module
    from starlette.testclient import TestClient

    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    csrf = resp.json().get("csrf_token", "")
    return client, {"X-CSRF-Token": csrf}


async def test_source_override_on_put_and_read_times_in_summary(api, notifications):
    client, headers = api
    org = await db_module.create_meraki_org("Api org", org_id="123462", api_key="k-123")
    resp = client.put(f"/api/sources/{org['id']}", json={"status_interval_seconds": 120}, headers=headers)
    assert resp.status_code == 200 and resp.json()["org"]["status_interval_seconds"] == 120
    # Left out: unchanged.
    resp = client.put(f"/api/sources/{org['id']}", json={"name": "Api org 2"}, headers=headers)
    assert resp.json()["org"]["status_interval_seconds"] == 120
    # null: back to the global interval.
    resp = client.put(f"/api/sources/{org['id']}", json={"status_interval_seconds": None}, headers=headers)
    assert resp.json()["org"]["status_interval_seconds"] is None
    assert (
        client.put(f"/api/sources/{org['id']}", json={"status_interval_seconds": -5}, headers=headers).status_code
        == 422
    )

    await db_module.update_meraki_org(org["id"], last_build_at="2026-01-01T00:00:00+00:00")
    await tracking.record_snapshot_states("meraki", org["id"], build_meraki(meraki_raw()), now=T0)
    await db_module.record_source_status_read("meraki", org["id"], ok=True, entity_count=3)
    summary = client.get(f"/api/availability/topology/summary?provider=meraki&org_ref={org['id']}").json()
    (row,) = [o for o in summary["orgs"] if o["org_ref"] == org["id"]]
    assert row["last_collection_at"].startswith("2026-01-01T00:00:00")
    assert row["last_status_read_at"] and row["last_status_ok_at"] and row["status_read_error"] == ""

    assert client.delete(f"/api/sources/{org['id']}", headers=headers).status_code == 200
    assert [r for r in await db_module.list_source_status_reads() if r["org_ref"] == org["id"]] == []
