"""Cisco Catalyst SD-WAN in Sources, using the offline Manager wire fixture."""

import asyncio
import json
import ssl
from datetime import UTC, date, datetime, timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.cisco_sdwan import client, normalize, sample, source
from netcontrol.integrations.software import lifecycle
from netcontrol.integrations.software.versions import advisory_applies, snapshot_device_key, snapshot_devices
from netcontrol.integrations.traffic import store_time
from netcontrol.routes import monitoring, net_guard, software, state, topology_availability, vendor_alerts

from mcp_helpers import admin_client, user_client
from saml_fake import make_key_and_cert
from source_build_wait import wait_for_build
from test_cisco_sdwan_collection import CURSOR, Manager


@pytest.fixture
def server(monkeypatch):
    manager = Manager()
    # The alarm tests drive one pass at a time; don't race the app's timer.
    monkeypatch.setattr(vendor_alerts, "TICK_SECONDS", 3600)
    monkeypatch.setattr(vendor_alerts, "_CONFIG", {})
    monkeypatch.setattr(vendor_alerts, "_LAST_CYCLE", {})

    def connect(address, **kwargs):
        return client.CiscoSdwanClient(address, transport=httpx.MockTransport(manager.reply), **kwargs)

    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [(None, None, None, "", ("192.0.2.1", 0))])
    monkeypatch.setattr(topology, "CiscoSdwanClient", connect)
    monkeypatch.setattr(topology, "_running_builds", {})
    topology._SNAPSHOT_CACHE.clear()
    return manager


@pytest.fixture
def api(monkeypatch, request, server):
    return admin_client(monkeypatch, request)


def _body(**changes):
    return {
        "name": "Orchard", "provider": "cisco_sdwan", "base_url": sample.MANAGER_URL,
        "api_key": "invented & value", "options": {"username": "observer"}, "auto_collect": False, **changes,
    }


def _add(api, **changes):
    created = api.post("/api/sources", json=_body(**changes))
    assert created.status_code == 201, created.text
    assert "invented & value" not in created.text
    return f"/api/sources/{created.json()['org']['id']}"


def _build(api, path):
    started = api.post(f"{path}/build")
    assert started.status_code == 202, started.text
    return wait_for_build(api, started.json()["job_id"])


_FEED = "/api/monitoring/vendor-alerts/cisco_sdwan"
_ENTRIES = "/api/monitoring/vendor-alerts?provider=cisco_sdwan"


def _poll_alarms(api):
    response = api.post(f"{_FEED}/poll")
    assert response.status_code == 200, response.text
    return response.json()


def _clear_alarm(alarm):
    when = alarm["update_time"] + 1000
    return {**alarm, "active": False, "update_time": when, "cleared_time": when}


def _known_fabric(api, server):
    """The tracker saw these devices before Manager recorded the sample alarm."""
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    asyncio.run(_record_at(sample.build_sample_raw(), ref, server.data["alarms"][0]["entry_time"] - 60_000))
    assert _build(api, path)["status"] == "completed"
    return path


def test_manager_alarm_replay_acknowledgement_and_explicit_clear(api, server):
    path = _known_fabric(api, server)
    alarm = server.data["alarms"][0]
    server.data["alarms"].append(dict(alarm))
    first = _poll_alarms(api)
    assert first["new"] == first["alerted"] == 1
    (entry,) = api.get(_ENTRIES).json()["alerts"]
    assert entry["entity_id"] == "d:unit-4" and entry["site"] == "Site 20"
    assert entry["vendor_event_id"] == alarm["uuid"] and entry["severity"] == "critical"
    (alert,) = api.get("/api/monitoring/alerts?source=cisco_sdwan").json()
    assert alert["alert_type"] == alert["subject_kind"] == "vendor_alert"
    assert alert["dedup_key"] == f"vendor_alert:{entry['alert_key']}"
    server.data["alarms"] = [alarm]
    alarm.update(acknowledged="true", update_time=alarm["entry_time"] + 5000)
    assert _poll_alarms(api)["alerted"] == 0
    (still_open,) = api.get(_ENTRIES).json()["alerts"]
    assert still_open["detail"]["acknowledged"] and still_open["occurrences"] == 2
    # A newer collection showing the device up is not a Manager clear.
    assert _build(api, path)["status"] == "completed"
    server.data["alarms"] = [_clear_alarm({**alarm, "update_time": alarm["entry_time"]})]
    assert _poll_alarms(api)["resolved"] == 0
    assert not asyncio.run(db.get_monitoring_alert(alert["id"]))["cleared_at"]
    server.data["alarms"] = [_clear_alarm(alarm)]
    assert _poll_alarms(api)["resolved"] == 1
    assert _poll_alarms(api)["resolved"] == 0
    server.data["alarms"] = [alarm]
    assert _poll_alarms(api)["alerted"] == 0
    assert api.get(_ENTRIES).json()["total"] == 0
    (closed,) = asyncio.run(db.get_monitoring_alerts())
    assert closed["id"] == alert["id"] and closed["cleared_at"]


def test_manager_first_seen_cleared_is_history_even_after_active_replay(api, server):
    _add(api)
    (active,) = server.data["alarms"]
    cleared = _clear_alarm(active)
    server.data["alarms"] = [cleared]
    result = _poll_alarms(api)
    assert result["new"] == result["resolved"] == 1 and result["alerted"] == 0
    for stale in (cleared, active):
        server.data["alarms"] = [stale]
        result = _poll_alarms(api)
        assert result["ok"] and result["new"] == result["resolved"] == result["alerted"] == 0
    assert api.get(_ENTRIES).json()["total"] == 0
    (history,) = api.get(f"{_ENTRIES}&include_resolved=true").json()["alerts"]
    assert history["status"] == "resolved" and history["occurrences"] == 1
    assert history["vendor_event_id"] == active["uuid"] and not history["alert_via"]
    assert history["started_at"] == store_time(datetime.fromtimestamp(active["entry_time"] / 1000, UTC))
    assert history["resolved_at"] == store_time(datetime.fromtimestamp(cleared["cleared_time"] / 1000, UTC))
    assert not history["entity_key"]  # No ownership evidence before the first collection.
    assert not asyncio.run(db.get_monitoring_alerts(source="cisco_sdwan"))


@pytest.mark.parametrize("collect_before_poll", [False, True], ids=["alarms-first", "collection-first"])
def test_manager_outage_already_notified_by_availability(api, server, collect_before_poll):
    path = _known_fabric(api, server)
    for row in (server.data["edges"][0], server.data["devices"]["data"][3]):
        row["reachability"] = "unreachable"
    assert _build(api, path)["status"] == "completed"
    (down,) = asyncio.run(db.get_monitoring_alerts())
    assert down["metric"] == "topology device"
    # An unavailable collection changes the state to unknown, not recovered.
    server.overrides["login"] = [httpx.ConnectError("unreachable")]
    assert _build(api, path)["status"] == "failed"
    if collect_before_poll:
        assert _build(api, path)["status"] == "completed"  # Same edge and IP, still down.
    alarm = server.data["alarms"][0]
    server.data["alarms"].append({**alarm, "uuid": sample.POLICY_ID, "rulename": "certificate-expired",
                                  "severity": "Major"})
    assert _poll_alarms(api)["new"] == 2
    entries = {r["title"]: r for r in api.get(_ENTRIES).json()["alerts"]}
    assert entries["vedge-connectivity"]["alert_via"] == "topology"
    assert entries["vedge-connectivity"]["entity_id"] == "d:unit-4"
    assert entries["certificate-expired"]["alert_via"] == "monitoring"
    (other,) = api.get("/api/monitoring/alerts?source=cisco_sdwan").json()
    assert other["severity"] == "warning"
    assert other["dedup_key"] == f"vendor_alert:{entries['certificate-expired']['alert_key']}"
    server.data["alarms"][0] = _clear_alarm(alarm)
    assert _poll_alarms(api)["resolved"] == 1
    assert not asyncio.run(db.get_monitoring_alert(down["id"]))["cleared_at"]


def _two_edges_at_one_site(edges, devices, up, partial):
    for row in (edges[1], devices[4], partial[0]):
        row["site-id"] = "20"
    up.append(partial.pop())


def test_manager_site_outage_requires_agreement_from_every_listed_device(api, server):
    path = _add(api)
    data = server.data
    _two_edges_at_one_site(data["edges"], data["devices"]["data"], data["siteup"]["data"], data["sitepartial"]["data"])
    assert _build(api, path)["status"] == "completed"
    data["sitedown"]["data"], data["siteup"]["data"] = data["siteup"]["data"], []
    assert _build(api, path)["status"] == "completed"
    (down,) = asyncio.run(db.get_monitoring_alerts(source="topology"))
    assert down["dedup_key"].endswith(":site:20")
    (alarm,) = data["alarms"]
    members = [{"system-ip": "192.0.2.4"}, {"system-ip": "192.0.2.5"}]
    alarm.update(rulename="site-down", devices=json.dumps(members))
    assert _poll_alarms(api)["new"] == 1
    (site,) = api.get(_ENTRIES).json()["alerts"]
    assert site["entity_type"] == "site" and site["entity_id"] == "20" and not site["host_id"]
    assert site["alert_via"] == "topology" and not asyncio.run(db.get_monitoring_alerts(source="cisco_sdwan"))
    # One member belongs to site 10. The others must not mask the conflict.
    data["alarms"].append({**alarm, "uuid": sample.POLICY_ID, "devices": [*members, {"system-ip": "192.0.2.1"}]})
    assert _poll_alarms(api)["new"] == 1
    conflict = next(r for r in api.get(_ENTRIES).json()["alerts"] if r["vendor_event_id"] == sample.POLICY_ID)
    assert not conflict["entity_key"] and not conflict["host_id"] and not conflict["site"]
    assert conflict["alert_via"] == "monitoring"


def test_manager_backfill_does_not_follow_a_system_ip_between_scoped_edges(api, server):
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    data = server.data
    (old,) = data["alarms"]
    _two_edges_at_one_site(data["edges"], data["devices"]["data"], data["siteup"]["data"], data["sitepartial"]["data"])
    raw = sample.build_sample_raw()
    _two_edges_at_one_site(raw["edges"], raw["devices"], raw["siteup"], raw["sitepartial"])
    # Both UUIDs existed before the alarm. Only the IP ownership changed.
    transfer = old["entry_time"] + 30_000
    for stamp in (old["entry_time"] - 60_000, transfer):
        for left, right in (raw["edges"], raw["devices"][3:], raw["siteup"]):
            left["system-ip"], right["system-ip"] = right["system-ip"], left["system-ip"]
        asyncio.run(_record_at(raw, ref, stamp))
    assert _build(api, path)["status"] == "completed"
    readers = {}
    for edge in ("unit-4", "unit-5"):
        imported = api.post(f"{path}/import-devices", json={
            "device_keys": [f"d:{edge}"], "new_group_name": f"Group {edge}",
        }).json()
        readers[edge] = user_client(api, f"reader-{edge}", features=["monitoring"], read_groups=[imported["group"]["id"]])
    old["update_time"] = transfer + 5000  # Updated after the transfer, opened before it.
    data["alarms"].append({**old, "uuid": sample.POLICY_ID, "entry_time": transfer + 5000})
    assert _poll_alarms(api)["new"] == 2
    previous = next(r for r in api.get(_ENTRIES).json()["alerts"] if r["vendor_event_id"] == old["uuid"])
    assert not previous["entity_key"] and not previous["host_id"] and not previous["site"]
    assert readers["unit-5"].get(_ENTRIES).json()["total"] == 0
    (current,) = readers["unit-4"].get(_ENTRIES).json()["alerts"]
    assert current["vendor_event_id"] == sample.POLICY_ID and current["entity_id"] == "d:unit-4"


def test_manager_alarm_outage_backoff_restart_and_older_detail(api, server, monkeypatch):
    _add(api)
    assert _poll_alarms(api)["new"] == 1
    (alarm,) = server.data["alarms"]
    (before,) = asyncio.run(db.list_vendor_alert_feeds(source.PROVIDER, "alarms"))
    server.overrides["login"] = [httpx.ConnectError("private error") for _ in range(2)]
    for _ in range(2):
        failed = _poll_alarms(api)
        assert not failed["ok"] and failed["sources"][0]["feed_status"] == "unreachable"
        assert "private error" not in str(failed)
    monkeypatch.setattr(vendor_alerts, "OWNER", "replacement-worker")
    assert asyncio.run(vendor_alerts.run_poll_cycle(source.PROVIDER))["skipped"] == 1
    (failed_row,) = asyncio.run(db.list_vendor_alert_feeds(source.PROVIDER, "alarms"))
    assert failed_row["failures"] == 2 and failed_row["next_poll_at"]
    assert failed_row["feed_cursor"] == before["feed_cursor"]
    server.data["alarms"] = []
    server.overrides["alarm_detail"] = [httpx.Response(404), httpx.Response(200, json={
        "data": [{**_clear_alarm(alarm), "uuid": sample.POLICY_ID}],
    })]
    for _ in range(2):
        assert _poll_alarms(api)["sources"][0]["feed_status"] == "partial"
        assert api.get(_ENTRIES).json()["total"] == 1
    through = datetime.fromisoformat(json.loads(before["feed_cursor"])["through"])
    assert server.alarm_windows[1][0] == (through - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S UTC")
    server.data["older"] = [_clear_alarm(alarm)]
    assert _poll_alarms(api)["resolved"] == 1
    assert api.get(_ENTRIES).json()["total"] == 0
    (status,) = api.get(f"{_FEED}/settings").json()["sources"]
    assert status["feed_status"] == "ok" and not status["next_poll_at"]


def test_interrupted_alarm_scroll_does_not_apply_a_partial_clear(api, server):
    _add(api)
    assert _poll_alarms(api)["new"] == 1
    (before,) = asyncio.run(db.list_vendor_alert_feeds(source.PROVIDER, "alarms"))
    clear = _clear_alarm(server.data["alarms"][0])
    page = httpx.Response(200, json={
        "data": [clear], "pageInfo": {"hasMoreData": True, "scrollId": CURSOR, "count": 1, "totalCount": 2},
    })
    server.overrides["alarms"] = [page, httpx.ReadTimeout("interrupted")] * 2
    assert not _poll_alarms(api)["ok"]
    (after,) = asyncio.run(db.list_vendor_alert_feeds(source.PROVIDER, "alarms"))
    assert after["feed_cursor"] == before["feed_cursor"] and CURSOR not in str(after)
    assert api.get(_ENTRIES).json()["total"] == 1
    server.overrides["alarms"] = [page, httpx.Response(200, json={
        "data": [{**sample.sample_alarm(), "uuid": sample.POLICY_ID, "suppressed": True}],
        "pageInfo": {"hasMoreData": False, "count": 1, "totalCount": 2},
    })]
    result = _poll_alarms(api)
    assert result["resolved"] == result["new"] == 1 and result["alerted"] == 0
    (entry,) = api.get(_ENTRIES).json()["alerts"]
    assert entry["alert_via"] == "suppressed"


def test_manager_alarm_uuid_is_local_to_the_source(api, server):
    _add(api)
    _add(api, name="Second fabric")
    alarm = server.data["alarms"][0]
    alarm["devices"] = [{"system-ip": "192.0.2.4"}, {"system-ip": "192.0.2.5"}]
    assert _poll_alarms(api)["new"] == 2
    first, second = api.get(_ENTRIES).json()["alerts"]
    assert first["alert_key"] != second["alert_key"]
    assert not first["entity_key"] and not second["site"]
    assert api.put(f"{_FEED}/settings", json={"excluded_sources": [first["org_ref"]]}).status_code == 200
    server.data["alarms"] = [_clear_alarm(alarm)]
    assert _poll_alarms(api)["resolved"] == 1
    (remaining,) = api.get(_ENTRIES).json()["alerts"]
    assert remaining["alert_key"] == first["alert_key"]


def test_manager_alarm_matches_only_the_imported_edge_and_precedes_tracker(api, server):
    path = _known_fabric(api, server)
    imported = api.post(f"{path}/import-devices", json={
        "device_keys": ["d:unit-4"], "new_group_name": "Example branch",
    }).json()
    group = imported["group"]["id"]
    reader = user_client(api, "edge-reader", features=["monitoring"], read_groups=[group])
    other = user_client(api, "other-edge-reader", features=["monitoring"], read_groups=[])
    alarm = server.data["alarms"][0]
    alarm["message"] = "unfiltered example"
    server.data["alarms"].append({**alarm, "uuid": sample.POLICY_ID, "devices": [], "rulename": "site-down"})
    assert _poll_alarms(api)["new"] == 2
    assert other.get(_ENTRIES).json()["total"] == 0
    (visible,) = reader.get(_ENTRIES).json()["alerts"]
    assert visible["entity_id"] == "d:unit-4" and "unfiltered example" not in str(visible)
    for row in (server.data["edges"][0], server.data["devices"]["data"][3]):
        row["reachability"] = "unreachable"
    assert _build(api, path)["status"] == "completed"
    assert not asyncio.run(db.get_monitoring_alerts(source="topology"))
    assert len(asyncio.run(db.get_monitoring_alerts(source="cisco_sdwan"))) == 2


def test_add_validate_edit_collect_import_and_delete(api, server):
    path = _add(api, options={"username": "observer", "verify_tls": False, "_binding": "ignored", "password": "ignored"})
    assert api.post(f"{path}/validate").json()["ok"]
    assert api.get(f"{path}/importable-devices").json()["snapshot_id"] is None
    edited = api.put(path, json={"name": "East", "api_key": "", "options": {"username": "observer"},
                                  "collect_interval_seconds": 900}).json()["org"]
    assert edited["collect_interval_seconds"] == 900 and edited["has_api_key"]
    assert edited["options"] == {"username": "observer", "ca_pem": ""}
    assert "_binding" not in api.get("/api/sources").text
    job = _build(api, path)
    assert job["status"] == "completed", job
    snapshot = f"/api/sources/snapshots/{job['result']['snapshot_id']}"
    data = api.get(f"{snapshot}/data").json()
    assert data["org"]["name"] == "East" and data["provider"] == "cisco_sdwan"
    assert all(text not in str(data) for text in ("invented & value", "xsrf-", "session-", "_binding", "tenantId"))
    states = extract_entity_states("cisco_sdwan", edited["id"], data)
    assert {e.state for e in states if e.entity_type == "tunnel"} == {"up", "down"}
    assert {e.state for e in states if e.entity_type == "uplink"} == {"up", "down"}
    assert any(e.entity_type == "site" and e.state == "degraded" for e in states)
    assert {d["platform"] for d in snapshot_devices(data, "cisco_sdwan")} == {
        "sdwan-manager", "sdwan-controller", "sdwan-validator", "sdwan-vedge", "ios-xe",
    }
    assert api.get("/api/topology").status_code == 200
    devices = api.get(f"{path}/importable-devices").json()["devices"]
    assert {d["key"] for d in devices} == {f"d:unit-{i}" for i in range(1, 6)}
    assert all(not any(d["capabilities"].values()) for d in devices)
    keys = ["d:unit-4", "d:unit-5"]
    imported = api.post(f"{path}/import-devices", json={"device_keys": keys, "new_group_name": "WAN edges"}).json()
    assert imported["counts"] == {"added": 2, "skipped": 0, "errors": 0}
    group = imported["group"]["id"]
    hosts = api.get(f"/api/inventory/{group}/hosts").json()
    assert {h["source_device_id"] for h in hosts} == set(keys)
    assert all(h["source_provider"] == "cisco_sdwan" and h["effective_monitoring_mode"] == "source" for h in hosts)
    again = api.post(f"{path}/import-devices", json={"device_keys": keys, "group_id": group})
    assert again.json()["counts"]["skipped"] == 2
    assert api.delete(path).status_code == 200
    assert api.get(snapshot).status_code == 404 and api.post(f"{path}/validate").status_code == 404
    assert len(api.get(f"/api/inventory/{group}/hosts").json()) == 2 and server.calls[-1] == "logout"


@pytest.mark.parametrize("reason,words", [
    ("password", "user name or password"), ("certificate", "certificate is not trusted"), ("permission", "Edge read"),
])
def test_access_and_collection_failures(api, server, reason, words):
    path = _add(api)
    if reason == "certificate":
        error = httpx.ConnectError("private connection detail")
        error.__cause__ = ssl.SSLCertVerificationError()
        server.overrides["login"] = [error, error]
    elif reason == "password":
        server.overrides["login"] = [httpx.Response(200, text="<html>Sign in</html>"), httpx.Response(401)]
    else:
        server.overrides["edges"] = [httpx.Response(403), httpx.Response(403)]
    check = api.post(f"{path}/validate").json()
    assert not check["ok"] and check["reason"] == reason and words in check["message"]
    job = _build(api, path)
    assert job["status"] == "failed" and job["error"] == check["message"]
    assert "private connection detail" not in str(job) and "invented & value" not in str(job)
    assert api.get("/api/sources").json()["orgs"][0]["last_build_message"] == job["error"]


def test_partial_read_and_identity_change_keep_inventory(api, server):
    path = _add(api)
    server.overrides["siteup"] = [httpx.Response(403), httpx.Response(403)]
    check = api.post(f"{path}/validate").json()
    assert check["ok"] and "RBAC VPN read" in check["message"]
    job = _build(api, path)
    assert job["status"] == "partial" and job["result"]["warning_count"] == 1
    server.overrides["controllers"] = [httpx.Response(403)]
    assert "permission" in _build(api, path)["error"]
    server.data["controllers"]["data"][0]["uuid"] = "replacement"
    server.data["devices"]["data"][0]["uuid"] = "replacement"
    assert api.post(f"{path}/validate").json()["reason"] == "identity"
    assert _build(api, path)["status"] == "failed"
    assert api.get(f"{path}/importable-devices").json()["snapshot_id"] == job["result"]["snapshot_id"]


def test_unreachable_manager_pauses_uptime_without_an_outage_or_false_recovery(api, server):
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    assert _build(api, path)["status"] == "completed"
    server.data["tunnels"][0]["state"] = "down"
    last = _build(api, path)
    assert last["status"] == "completed"
    (alert,) = asyncio.run(db.get_monitoring_alerts())
    assert alert["metric"] == "topology tunnel" and not alert["cleared_at"]
    server.overrides["login"] = [httpx.ConnectError("unreachable")]
    assert _build(api, path)["status"] == "failed"
    rows = asyncio.run(db.list_topology_entity_states(source.PROVIDER, ref))
    assert {r["state"] for r in rows} == {"unknown"}
    assert api.get(f"{path}/importable-devices").json()["snapshot_id"] == last["result"]["snapshot_id"]
    (still_open,) = asyncio.run(db.get_monitoring_alerts())
    assert still_open["id"] == alert["id"] and not still_open["cleared_at"]
    server.data["tunnels"][0]["state"] = "up"
    assert _build(api, path)["status"] == "completed"
    assert asyncio.run(db.get_monitoring_alert(alert["id"]))["cleared_at"]


def _snapshot(raw):
    raw["observations"] = normalize.observations(raw)
    return normalize.build_snapshot(raw)


def _tracked(raw):
    devices = snapshot_devices(_snapshot(raw), source.PROVIDER)
    return {d["node_id"]: {**d, "device_key": snapshot_device_key(source.PROVIDER, 7, d)} for d in devices}


def test_sdwan_versions_keep_full_builds_and_use_only_the_same_devices_inventory():
    raw = sample.build_sample_raw()
    raw["devices"][0]["version"] = "20.18.1.2-42"
    raw["devices"][1]["version"] = " N/A "
    raw["controllers"][1]["version"] = "20.12.6.1"
    del raw["devices"][2]["version"], raw["controllers"][2]["version"]
    raw["devices"][3].update({"version": "v17.09.04a", "device-model": "vedge-C8300-1N1S-6T"})
    raw["edges"][0]["deviceModel"] = "vedge-C8300-1N1S-6T"
    raw["devices"][4]["device-model"] = raw["edges"][1]["deviceModel"] = "vedge-2000"
    devices = _tracked(raw)
    assert {key: (d["platform"], d["version"]) for key, d in devices.items()} == {
        "d:unit-1": ("sdwan-manager", "20.18.1.2-42"),
        "d:unit-2": ("sdwan-controller", "20.12.6.1"),
        "d:unit-4": ("ios-xe", "17.9.4a"),
        "d:unit-5": ("sdwan-vedge", "20.9.8"),
    }
    assert raw["observations"]["devices"]["unit-2"]["version_source"] == "inventory"
    edge = devices["d:unit-4"]
    assert edge["raw_version"] == "v17.09.04a"
    assert software._psirt_targets(list(devices.values())) == [("iosxe", "17.9.4a")]
    notice = {"source": "cisco-psirt", "platform": "ios-xe", "affected_versions": ["17.9.4a"]}
    assert advisory_applies(edge, notice)
    assert not advisory_applies(edge, {**notice, "platform": ""})
    assert not advisory_applies(edge, {**notice, "affected_versions": ["17.9.4"]})
    assert not advisory_applies(devices["d:unit-5"], {**notice, "platform": "", "affected_versions": ["20.9.8"]})


@pytest.mark.parametrize("build,model,platform", [
    ("17.18.1a-125", "vedge-C8000V", "ios-xe"),
    ("17.18.1a (custom build)", "vedge-C8000V", "sdwan-unclassified"),
    ("17.18.1a", "vedge-cloud", "sdwan-unclassified"),  # conflicting models
    ("17.18.1a", "unknown", "sdwan-unclassified"),
])
def test_sdwan_uncertain_versions_are_tracked_without_an_ios_xe_verdict(build, model, platform):
    raw = sample.build_sample_raw()
    raw["devices"][3].update({"version": build, "device-model": model})
    if model == "unknown":
        raw["edges"][0]["deviceModel"] = model
    edge = _tracked(raw)["d:unit-4"]
    assert (edge["platform"], edge["version"], edge["raw_version"]) == (platform, build, build)
    assert edge["device_key"] == "cisco_sdwan:7:d:unit-4"
    assert snapshot_device_key(source.PROVIDER, 8, edge) != edge["device_key"]
    assert software._psirt_targets([edge]) == []
    notice = {"enabled": True, "source": "cisco-psirt", "platform": "ios-xe", "affected_versions": ["17.18.1a"]}
    assert not advisory_applies(edge, notice)
    assert software._advisory_coverage([edge], [notice], {})[0]["reason"] == "no_advisory_source"


def test_sdwan_published_support_and_scoped_lifecycle_alerts():
    devices = _tracked(sample.build_sample_raw())
    edge = devices["d:unit-4"]
    host = {**edge, "source": "inventory", "device_key": "host:1"}
    fleet = [*devices.values(), host]
    today = date(2029, 9, 30)
    statuses = lifecycle.fleet_statuses(fleet, [], today)
    for device in devices.values():
        status = statuses[device["device_key"]]
        assert status["source"] == "published" and status["status"] == "end_of_life"
        assert status["url"].startswith("https://www.cisco.com/")
        if device["platform"] == "sdwan-vedge":
            assert status["date"] == "2026-09-30" and "2027-03-30" in status["basis"]
        else:
            assert status["date"] == "2029-09-30" and "2030-03-30" in status["basis"]
    assert statuses["host:1"]["status"] == "unknown"
    xe = next(a for a in lifecycle.lifecycle_advisories(fleet, [], today) if a["platform"] == "ios-xe")
    assert advisory_applies(edge, xe) and not advisory_applies(host, xe)
    assert lifecycle.evaluate("sdwan-controller", "20.18.1", today - timedelta(days=60))["status"] == "ending"
    assert lifecycle.evaluate("sdwan-vedge", "20.15.2", today)["status"] == "unknown"
    assert lifecycle.evaluate("sdwan-validator", "20.90.1", today)["status"] == "unknown"
    override = {"platform": "sdwan-manager", "series": "20.18.1", "eol_date": "2031-01-01"}
    manager = devices["d:unit-1"]
    later = {**manager, "device_key": "second", "version": "20.18.2"}
    assert lifecycle.fleet_statuses([manager], [override], today)[manager["device_key"]]["source"] == "entry"
    notice, = lifecycle.lifecycle_advisories([manager, later], [override], today)
    assert advisory_applies(later, notice) and not advisory_applies(manager, notice)


def test_sdwan_collection_tracks_changes_and_resolves_only_the_matching_advisory(api, server):
    path = _add(api)
    assert _build(api, path)["status"] == "completed"
    key = f"cisco_sdwan:{path.rsplit('/', 1)[1]}:d:unit-2"
    notice = {"advisory_id": "example-controller", "platform": "sdwan-controller",
              "affected_versions": [">=20.18.1,<20.18.2"]}
    assert api.post("/api/software/advisories", json=notice).status_code == 201

    def matches():
        overview = api.get("/api/software/overview?source=cisco_sdwan").json()
        assert len(overview["devices"]) == 5
        return [a["device_key"] for a in overview["alerts"] if a["advisory_id"] == notice["advisory_id"]]

    # Manager and Validator have the very same release, but a different platform.
    assert matches() == [key]
    server.data["devices"]["data"][1].update({"host-name": "renamed", "version": "20.18.2"})
    assert _build(api, path)["status"] == "completed"
    assert matches() == []
    topology._SNAPSHOT_CACHE.clear()
    assert api.post("/api/software/refresh").json()["changed"] == 0
    history = api.get("/api/software/history", params={"device_key": key}).json()["history"]
    assert {(h["version"], bool(h["seen_until"])) for h in history} == {("20.18.1", True), ("20.18.2", False)}


async def _record_at(raw, ref, stamp_ms):
    at = store_time(datetime.fromtimestamp(stamp_ms / 1000, UTC))
    snapshot = _snapshot(raw)
    snapshot["generated_at"] = at
    return await topology_availability.record_snapshot_states(source.PROVIDER, ref, snapshot, now=at)


async def _loss_history(ref, path):
    history = await db.get_topology_entity_metric_history(source.PROVIDER, ref, "tunnel", path.entity_id)
    return [s["loss_pct"] for s in history["samples"]]


async def test_session_shutdown_and_reactivation_exclude_replayed_loss():
    raw = sample.build_sample_raw()
    ref = 76
    local, peer = raw["tunnels"]
    peer["state"] = "up"
    raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    raw["quality"][1]["loss_percentage"] = 0
    start = raw["quality"][0]["entry_time"]
    local["lastupdated"] = peer["lastupdated"] = start
    paths = [e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw)) if e.entity_type == "tunnel"]
    await _record_at(raw, ref, start)
    target = await db.create_sla_target(
        "Orchard tunnel loss", "packet_loss", 1, 5, provider=source.PROVIDER, org_ref=ref, entity_type="tunnel",
    )
    try:
        # Only the local BFD session reports a planned shutdown.
        local.update(shutdown=True, lastupdated=start + 60_000)
        peer["state"] = "down"
        raw["transports"][1].update(bfdSessionsUp=0, bfdSessionsDown=1)
        raw["quality"] = [{**p, "entry_time": start + 60_000, "loss_percentage": 100} for p in raw["quality"]]
        stopped = await _record_at(raw, ref, start + 60_000)
        assert not stopped["alerts"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref)
        assert {r["state"] for r in rows if r["entity_type"] == "tunnel"} == {"unknown"}
        assert next(r["state"] for r in rows if r["entity_type"] == "uplink" and r["site"] == "Site 30") == "unknown"
        local.update(shutdown=False, lastupdated=start + 120_000)
        peer["state"] = "up"
        peer["lastupdated"] = start + 120_000
        raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
        # First healthy read replays the disabled window, including a late
        # point that was never seen during shutdown.
        raw["quality"] += [{**p, "id": f"late-{i}", "entry_time": start + 90_000}
                           for i, p in enumerate(raw["quality"])]
        await _record_at(raw, ref, start + 120_000)
        await monitoring.run_sla_cycle()
        results = await db.get_topology_sla_compliance(provider=source.PROVIDER, org_ref=ref, target_id=target)
        assert len(results) == 2 and all(r["status"] == "met" and r["sample_count"] == 1 for r in results)
        assert not await db.get_monitoring_alerts()
        raw["quality"] += [{**p, "id": f"back-{i}", "entry_time": start + 180_000, "loss_percentage": 1}
                           for i, p in enumerate(raw["quality"][:2])]
        await _record_at(raw, ref, start + 240_000)
        for path in paths:
            assert await _loss_history(ref, path) == [0, 1]
    finally:
        await db.delete_sla_target(target)


@pytest.mark.parametrize("both_missing", [False, True])
async def test_missing_shutdown_report_keeps_only_the_stopped_pair_paused(both_missing):
    raw = sample.build_sample_raw()
    ref = 81
    local, peer = raw["tunnels"]
    link = raw["transports"][1]
    peer["state"] = "up"
    link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    point = raw["quality"][1]
    start = point["entry_time"]
    local["lastupdated"] = peer["lastupdated"] = start
    raw["quality"] = []
    await _record_at(raw, ref, start)
    reverse = next(e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw))
                   if e.entity_type == "tunnel" and e.meta["a"] == "d:unit-5")

    local.update(shutdown=True, lastupdated=start + 30_000)
    peer["state"] = "down"
    link.update(bfdSessionsUp=0, bfdSessionsDown=1)
    await _record_at(raw, ref, start + 30_000)
    # The peer's own administrative state is up throughout the local shutdown.
    peer.update({"admin-state": "up", "shutdown": False})
    raw["tunnels"] = [] if both_missing else [peer]
    raw["quality"] = [{**point, "entry_time": start + 45_000, "loss_percentage": 100}]
    await _record_at(raw, ref, start + 60_000)
    raw["tunnels"] = [peer]
    raw["quality"].append({**point, "id": "late", "entry_time": start + 80_000, "loss_percentage": 100})
    await _record_at(raw, ref, start + 90_000)
    rows = await db.list_topology_entity_states(source.PROVIDER, ref)
    assert [r["state"] for r in rows if r["entity_type"] == "tunnel"] == ["unknown", "unknown"]
    assert next(r["state"] for r in rows if r["entity_type"] == "uplink" and r["site"] == "Site 30") == "unknown"
    assert not await db.get_monitoring_alerts()
    assert not await db.get_topology_outages(source.PROVIDER, ref)
    assert await _loss_history(ref, reverse) == []

    # The reporting end is still missing. Independent evidence must still count.
    if both_missing:
        raw["tunnels"].append({**peer, "vdevice-dataKey": "other", "proto": "gre"})
        link["bfdSessionsDown"] = 2
    else:
        link.update(controlConnectionsUp=0, controlConnectionsDown=1)
    failure = await _record_at(raw, ref, start + 120_000)
    assert [(t["entity_type"], t["new_state"]) for t in failure["alerts"]] == [("uplink", "down")]
    (alert,) = await db.get_monitoring_alerts()
    assert not alert["cleared_at"]
    rows = await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")
    assert next(r["state"] for r in rows if r["entity_id"] == reverse.entity_id) == "unknown"
    if both_missing:
        assert next(r["state"] for r in rows if r["model"].endswith("(gre)")) == "down"

    local.update(shutdown=False, lastupdated=start + 150_000)
    peer.update(state="up", lastupdated=start + 150_000)
    raw["tunnels"] = [local, peer]
    link.update(bfdSessionsUp=1, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0)
    await _record_at(raw, ref, start + 150_000)
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    raw["quality"].append({**point, "id": "healthy", "entry_time": start + 180_000, "loss_percentage": 0})
    await _record_at(raw, ref, start + 210_000)
    assert await _loss_history(ref, reverse) == [0]


async def test_failed_one_sided_session_restart_alerts_and_recovers():
    raw = sample.build_sample_raw()
    ref = 84
    local, peer = raw["tunnels"]
    link, remote = raw["transports"]
    peer["state"] = "up"
    remote.update(bfdSessionsUp=1, bfdSessionsDown=0)
    start = raw["quality"][0]["entry_time"]
    local["lastupdated"] = peer["lastupdated"] = start
    await _record_at(raw, ref, start)

    local.update({"admin-state": "down", "shutdown": True, "state": "down", "lastupdated": start + 30_000})
    link.update(bfdSessionsUp=0, bfdSessionsDown=1)
    await _record_at(raw, ref, start + 30_000)
    # The peer alone cannot lift the local shutdown, even if it is enabled.
    peer.update({"admin-state": "up", "shutdown": False, "state": "down"})
    raw["tunnels"] = [peer]
    await _record_at(raw, ref, start + 60_000)
    # Nor can stale evidence from the right end.
    raw["tunnels"] = [local]
    local.update({"admin-state": "up", "shutdown": False})
    for offset, stamp in ((75_000, 0), (90_000, start + 30_000)):
        local["lastupdated"] = stamp
        await _record_at(raw, ref, start + offset)
    assert not await db.get_monitoring_alerts()
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    local["lastupdated"] = start + 120_000
    failed = await _record_at(raw, ref, start + 120_000)
    assert {(t["entity_type"], t["site"], t["new_state"]) for t in failed["alerts"]} == {
        ("tunnel", "Site 20", "down"), ("uplink", "Site 20", "down"),
    }
    alerts = await db.get_monitoring_alerts()
    assert {a["metric"] for a in alerts} == {"topology tunnel", "topology uplink"}
    assert all(not a["cleared_at"] for a in alerts)
    local["state"] = "up"
    link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    await _record_at(raw, ref, start + 180_000)
    for alert in alerts:
        assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    outages = await db.get_topology_outages(source.PROVIDER, ref)
    assert {(o["entity_type"], o["duration_seconds"]) for o in outages} == {("tunnel", 60), ("uplink", 60)}


@pytest.mark.parametrize("failure", ["control", "extra_session"])
async def test_transport_shutdown_loses_both_tunnel_rows_immediately(failure):
    raw = sample.build_sample_raw()
    ref = 85
    tunnels = raw["tunnels"]
    tunnels[1]["state"] = "up"
    local, peer = raw["transports"]
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0)
    start = raw["quality"][0]["entry_time"]
    await _record_at(raw, ref, start)

    local["admin-state"] = "down"
    raw["tunnels"] = []
    peer.update(bfdSessionsUp=0, bfdSessionsDown=1)
    for offset in (30_000, 60_000):
        await _record_at(raw, ref, start + offset)
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert [r["state"] for r in rows] == ["unknown", "unknown"]
    assert not await db.get_monitoring_alerts()
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    if failure == "control":
        peer.update(controlConnectionsUp=0, controlConnectionsDown=1)
    else:
        peer["bfdSessionsDown"] = 2
    failed = await _record_at(raw, ref, start + 120_000)
    (transition,) = failed["alerts"]
    assert (transition["entity_type"], transition["site"], transition["new_state"]) == ("uplink", "Site 30", "down")
    (alert,) = await db.get_monitoring_alerts()
    assert alert["metric"] == "topology uplink" and not alert["cleared_at"]
    local["admin-state"] = "up"
    raw["tunnels"] = tunnels
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0)
    await _record_at(raw, ref, start + 180_000)
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    (outage,) = await db.get_topology_outages(source.PROVIDER, ref)
    assert outage["entity_type"] == "uplink" and outage["duration_seconds"] == 60


async def test_cached_transport_row_cannot_undo_a_planned_shutdown():
    raw = sample.build_sample_raw()
    ref = 89
    start = raw["quality"][0]["entry_time"]
    raw["tunnels"][1]["state"] = "up"
    local, peer = raw["transports"]
    local.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start)
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0)
    await _record_at(raw, ref, start)

    working = dict(local)
    raw["transports"] = [{**local, "admin-state": "down", "lastupdated": start + 30_000}, peer]
    raw["tunnels"] = []
    peer.update(bfdSessionsUp=0, bfdSessionsDown=1)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    # The working row from before the stop is still within its freshness window.
    raw["transports"] = [working, peer]
    for offset in (60_000, 90_000):
        assert not (await _record_at(raw, ref, start + offset))["alerts"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert [r["state"] for r in rows] == ["unknown", "unknown"]
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    # The same row with a later date is a restart, so the peer's loss counts.
    working["lastupdated"] = start + 120_000
    (failure,) = (await _record_at(raw, ref, start + 120_000))["alerts"]
    assert (failure["site"], failure["entity_type"], failure["new_state"]) == ("Site 30", "uplink", "down")
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0)
    (recovery,) = (await _record_at(raw, ref, start + 180_000))["recoveries"]
    assert recovery["entity_id"] == failure["entity_id"]


def _healthy_restart_sample():
    raw = sample.build_sample_raw()
    start = raw["quality"][0]["entry_time"]
    router = raw["edges"][0]
    router.pop("reachability")
    live = next(row for row in raw["devices"] if row["uuid"] == router["uuid"])
    raw["tunnels"][1]["state"] = "up"
    raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    raw["transports"][0].update(controlConnectionsUp=1, controlConnectionsDown=0)
    for row in (router, live, *raw["transports"], *raw["tunnels"]):
        row["lastupdated"] = start
    return raw, start, router, live


@pytest.mark.parametrize("kind", ["device", "uplink", "tunnel"])
async def test_repeated_shutdown_does_not_hide_a_failed_restart(kind):
    raw, start, router, live = _healthy_restart_sample()
    ref = 98
    link, local = raw["transports"][0], raw["tunnels"][0]
    del link["bfdSessionsUp"], link["bfdSessionsDown"]
    await _record_at(raw, ref, start)

    # Manager repeats minute one's stop at minute three. The next report
    # is newer than the stop, but older than the collection that repeated it.
    owner = {"device": router, "uplink": link, "tunnel": local}[kind]
    owner.update(shutdown=True, lastupdated=start + 60_000)
    for minute in (1, 3):
        assert not (await _record_at(raw, ref, start + minute * 60_000))["alerts"]
    owner.update(shutdown=False, lastupdated=start + 120_000)
    if kind == "device":
        live.update(reachability="unreachable", lastupdated=start + 120_000)
    elif kind == "uplink":
        link.update(controlConnectionsUp=0, controlConnectionsDown=1)
    else:
        local["state"] = "down"
    (failure,) = (await _record_at(raw, ref, start + 240_000))["alerts"]
    assert (failure["entity_type"], failure["site"], failure["new_state"]) == (kind, "Site 20", "down")
    # The reverse direction still has only its pre-stop working reading.
    tunnels = await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")
    assert next(r["state"] for r in tunnels if r["site"] == "Site 30") == "unknown"

    live.update(reachability="reachable", lastupdated=start + 270_000)
    link.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start + 270_000)
    local.update(state="up", lastupdated=start + 270_000)
    (recovery,) = (await _record_at(raw, ref, start + 270_000))["recoveries"]
    assert recovery["entity_id"] == failure["entity_id"]


@pytest.mark.parametrize(("stopped", "kind"), [("router", "device"), ("transport", "uplink"), ("session", "tunnel")])
async def test_replayed_shutdown_cannot_hide_a_new_failure(stopped, kind):
    raw, start, router, live = _healthy_restart_sample()
    ref = 92
    link, peer = raw["transports"]
    local, remote = raw["tunnels"]
    owner = {"router": router, "transport": link, "session": local}[stopped]
    await _record_at(raw, ref, start)

    owner.update(shutdown=True, lastupdated=start + 30_000)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    owner["shutdown"] = False
    for row in (router, live, link, peer, local, remote):
        row["lastupdated"] = start + 60_000
    assert not (await _record_at(raw, ref, start + 60_000))["alerts"]
    rows = await db.list_topology_entity_states(source.PROVIDER, ref, kind)
    assert next(r for r in rows if r["site"] == "Site 20")["state"] == "up"

    # A current device or reverse session must not lend its timestamp to
    # an old stop, even when the latter falls outside the freshness window.
    for offset, original in ((90_000, 30_000), (100_000, -1_500_000)):
        live["lastupdated"] = remote["lastupdated"] = start + offset
        owner.update(shutdown=True, lastupdated=start + original)
        assert not (await _record_at(raw, ref, start + offset))["alerts"]

    # No further administrative enable or working reading precedes the fault.
    del owner["shutdown"]
    owner["lastupdated"] = start + 120_000
    if stopped == "router":
        live.update(reachability="unreachable", lastupdated=start + 120_000)
    elif stopped == "transport":
        link.update(bfdSessionsUp=0, bfdSessionsDown=1, controlConnectionsUp=0, controlConnectionsDown=1)
    else:
        local["state"] = "down"
    failed = await _record_at(raw, ref, start + 120_000)
    assert [(t["entity_type"], t["site"], t["new_state"]) for t in failed["alerts"]] == [(kind, "Site 20", "down")]
    live.update(reachability="reachable", lastupdated=start + 150_000)
    link.update(bfdSessionsUp=1, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0,
                lastupdated=start + 150_000)
    local.update(state="up", lastupdated=start + 150_000)
    (recovery,) = (await _record_at(raw, ref, start + 150_000))["recoveries"]
    assert recovery["entity_id"] == failed["alerts"][0]["entity_id"]


@pytest.mark.parametrize("healthy", [True, False])
async def test_inventory_enable_waits_for_the_routers_own_reading(healthy):
    raw = sample.build_sample_raw()
    ref = 90
    start = raw["quality"][0]["entry_time"]
    edge = raw["edges"][0]
    current = next(row for row in raw["devices"] if row["uuid"] == edge["uuid"])
    edge.pop("reachability", None)
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    raw["tunnels"][1]["state"] = "up"
    raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    edge["lastupdated"] = current["lastupdated"] = start
    await _record_at(raw, ref, start)

    edge.update(shutdown=True, lastupdated=start + 30_000)
    current.update(reachability="unreachable", lastupdated=start + 30_000)
    site = next(r for r in raw["siteup"] if r["uuid"] == edge["uuid"])
    raw["siteup"].remove(site)
    raw["sitedown"] = [site]
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    # The inventory shows the restart first; the device row is from the stop.
    edge.update(shutdown=False, lastupdated=start + 60_000)
    for offset in (60_000, 90_000):
        assert not (await _record_at(raw, ref, start + offset))["alerts"]
        (row,) = await db.list_topology_entity_states(source.PROVIDER, ref, "device", entity_id="d:unit-4")
        assert row["state"] == "unknown"
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    current["lastupdated"] = start + 120_000
    if healthy:
        current["reachability"] = "reachable"
        raw["siteup"].append(site)
        raw["sitedown"] = []
    result = await _record_at(raw, ref, start + 120_000)
    (row,) = await db.list_topology_entity_states(source.PROVIDER, ref, "device", entity_id="d:unit-4")
    assert row["state"] == ("up" if healthy else "down")
    failed = {(t["entity_type"], t["entity_id"]) for t in result["alerts"]}
    assert failed == (set() if healthy else {("device", "d:unit-4"), ("site", "20")})


@pytest.mark.parametrize("stopped", ["router", "transport", "session"])
@pytest.mark.parametrize("failed_controls", [False, True])
async def test_restart_does_not_redate_shutdown_readings(stopped, failed_controls):
    raw = sample.build_sample_raw()
    ref = 91
    start = raw["quality"][0]["entry_time"]
    router = raw["edges"][0]
    router.pop("reachability")
    current = next(row for row in raw["devices"] if row["uuid"] == router["uuid"])
    router["lastupdated"] = current["lastupdated"] = start
    link, peer = raw["transports"]
    local, remote = raw["tunnels"]
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    for session in raw["tunnels"]:
        session.update(state="up", lastupdated=start)
    for transport in raw["transports"]:
        transport.update(bfdSessionsUp=1, bfdSessionsDown=0, lastupdated=start)
    await _record_at(raw, ref, start)

    owner = {"router": router, "transport": link, "session": local}[stopped]
    owner.update(shutdown=True, lastupdated=start + 30_000)
    if stopped == "router":
        current.update(reachability="unreachable", lastupdated=start + 30_000)
    raw["sitedown"], raw["siteup"] = raw["siteup"], []
    for site in raw["sitedown"]:
        site["lastupdated"] = start + 30_000
    for session in raw["tunnels"]:
        session.update(state="down", lastupdated=start + 30_000)
    for transport in raw["transports"]:
        transport.update(bfdSessionsUp=0, bfdSessionsDown=1, lastupdated=start + 30_000)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]

    # Manager refreshes only the owner. The other observations, even one
    # taken after the stop, still describe the shutdown. The peer's control
    # connections were never switched off and can independently fail.
    owner.update(shutdown=False, lastupdated=start + 90_000)
    if stopped == "router":
        current["lastupdated"] = start + 60_000
    elif stopped == "transport":
        link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    else:
        local["state"] = "up"
    if failed_controls:
        peer.update(controlConnectionsUp=0, controlConnectionsDown=1, lastupdated=start + 60_000)
    result = await _record_at(raw, ref, start + 90_000)
    assert [(t["entity_type"], t["site"], t["new_state"]) for t in result["alerts"]] == (
        [("uplink", "Site 30", "down")] if failed_controls else []
    )
    assert not (await _record_at(raw, ref, start + 100_000))["alerts"]
    rows = await db.list_topology_entity_states(source.PROVIDER, ref)
    assert {r["state"] for r in rows if r["entity_type"] == "site"} == {"unknown"}
    assert next(r["state"] for r in rows if r["entity_type"] == "tunnel" and r["site"] == "Site 30") == "unknown"
    if stopped == "router":
        assert next(r["state"] for r in rows if r["entity_id"] == "d:unit-4") == "unknown"

    # The very same failure dated after the restart is real.
    remote["lastupdated"] = peer["lastupdated"] = start + 120_000
    failed = await _record_at(raw, ref, start + 120_000)
    assert {t["entity_type"] for t in failed["alerts"]} == ({"tunnel"} if failed_controls else {"tunnel", "uplink"})
    current.update(reachability="reachable", lastupdated=start + 150_000)
    raw["siteup"], raw["sitedown"] = raw["sitedown"], []
    for site in raw["siteup"]:
        site["lastupdated"] = start + 150_000
    for session in raw["tunnels"]:
        session.update(state="up", lastupdated=start + 150_000)
    for transport in raw["transports"]:
        transport.update(bfdSessionsUp=1, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0,
                         lastupdated=start + 150_000)
    recovered = await _record_at(raw, ref, start + 150_000)
    assert {t["entity_type"] for t in recovered["recoveries"]} == {"uplink", "tunnel"}
    assert all(a["cleared_at"] for a in await db.get_monitoring_alerts())


async def test_disabled_transport_before_first_tunnel_excludes_shutdown_loss_both_ways():
    raw = sample.build_sample_raw()
    ref = 82
    tunnels, points = raw["tunnels"], raw["quality"]
    start = points[0]["entry_time"]
    raw["transports"][0]["shutdown"] = True
    raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    raw["tunnels"], raw["quality"] = [], []
    await _record_at(raw, ref, start)
    assert not await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")

    raw["transports"][0]["shutdown"] = False
    tunnels[1]["state"] = "up"
    raw["tunnels"] = tunnels
    raw["quality"] = [{**p, "entry_time": start + 30_000, "loss_percentage": 100} for p in points]
    paths = [e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw)) if e.entity_type == "tunnel"]
    await _record_at(raw, ref, start + 60_000)
    target = await db.create_sla_target(
        "Orchard first readings", "packet_loss", 1, 5, provider=source.PROVIDER, org_ref=ref, entity_type="tunnel",
    )
    try:
        await monitoring.run_sla_cycle()
        results = await db.get_topology_sla_compliance(provider=source.PROVIDER, org_ref=ref, target_id=target)
        assert len(results) == 2 and all(r["status"] == "no_data" for r in results)
        for path in paths:
            assert await _loss_history(ref, path) == []
        raw["quality"] += [{**p, "id": f"new-{i}", "entry_time": start + 120_000, "loss_percentage": 0}
                           for i, p in enumerate(points)]
        await _record_at(raw, ref, start + 180_000)
        await monitoring.run_sla_cycle()
        for path in paths:
            assert await _loss_history(ref, path) == [0]
        results = await db.get_topology_sla_compliance(provider=source.PROVIDER, org_ref=ref, target_id=target)
        assert len(results) == 2 and all(r["status"] == "met" and r["sample_count"] == 1 for r in results)
        assert not await db.get_monitoring_alerts()
    finally:
        await db.delete_sla_target(target)


@pytest.mark.parametrize("late_peer", [False, True])
async def test_first_reverse_after_shutdown_excludes_replayed_loss(late_peer):
    raw = sample.build_sample_raw()
    ref = 79
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    raw["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    peer = raw["tunnels"].pop()
    local = raw["tunnels"][0]
    local["shutdown"] = True
    point = raw["quality"][1]
    start = point["entry_time"]
    local["lastupdated"] = start
    raw["quality"] = []
    await _record_at(raw, ref, start)
    (only,) = await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")
    assert only["state"] == "unknown" and only["meta"]["a"] == "d:unit-4"

    local.update(shutdown=False, lastupdated=start + 60_000)
    if late_peer:
        await _record_at(raw, ref, start + 60_000)
    peer.update(state="up", lastupdated=start + 120_000)
    raw["tunnels"].append(peer)
    loss = {**point, "entry_time": start + 30_000, "loss_percentage": 100}
    raw["quality"] = [loss]
    await _record_at(raw, ref, start + 120_000)
    reverse = next(e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw))
                   if e.entity_type == "tunnel" and e.meta["a"] == "d:unit-5")
    assert await _loss_history(ref, reverse) == []
    target = await db.create_sla_target(
        "Orchard return loss", "packet_loss", 1, 5, provider=source.PROVIDER, org_ref=ref,
        entity_type="tunnel", entity_id=reverse.entity_id,
    )
    try:
        await monitoring.run_sla_cycle()
        (row,) = await db.get_topology_sla_compliance(provider=source.PROVIDER, org_ref=ref, target_id=target)
        assert (row["status"], row["sample_count"]) == ("no_data", 0)
        assert not await db.get_monitoring_alerts()

        raw["quality"].append({**point, "id": "healthy", "entry_time": start + 180_000, "loss_percentage": 0})
        await _record_at(raw, ref, start + 240_000)
        assert await _loss_history(ref, reverse) == [0]
        await monitoring.run_sla_cycle()
        (row,) = await db.get_topology_sla_compliance(provider=source.PROVIDER, org_ref=ref, target_id=target)
        assert (row["status"], row["sample_count"], row["value"]) == ("met", 1, 0)
        assert not await db.get_monitoring_alerts()
    finally:
        await db.delete_sla_target(target)


@pytest.mark.parametrize("stopped_side", ["local", "peer"])
@pytest.mark.parametrize("reports", ["present", "reporter gone", "both gone", "cached peer"])
@pytest.mark.parametrize(("other_session", "failed_controls", "expected"), [
    (False, 0, "unknown"), (False, 1, "degraded"), (False, 2, "down"),
    (True, 0, "up"), (True, 1, "degraded"), (True, 2, "degraded"),
])
async def test_shutdown_and_control_recovery_matrix(stopped_side, reports, other_session, failed_controls, expected):
    raw = sample.build_sample_raw()
    ref = 80
    start = raw["quality"][0]["entry_time"]
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    local, peer = raw["tunnels"]
    peer["state"] = "up"
    local["lastupdated"] = peer["lastupdated"] = start
    link, remote = raw["transports"]
    remote.update(bfdSessionsUp=1, bfdSessionsDown=0)
    if other_session:
        raw["tunnels"].append({**local, "vdevice-dataKey": "independent", "proto": "gre"})
    link.update(bfdSessionsUp=1 + int(other_session), controlConnectionsUp=2, controlConnectionsDown=0)
    await _record_at(raw, ref, start)

    reporter, other = (local, peer) if stopped_side == "local" else (peer, local)
    reporter.update(shutdown=True, state="down", lastupdated=start + 30_000)
    if reports != "cached peer":
        other.update(state="down", lastupdated=start + 30_000)
    raw["sitedown"], raw["siteup"] = raw["siteup"], []
    remote.update(bfdSessionsUp=0, bfdSessionsDown=1)
    link.update(bfdSessionsUp=int(other_session), bfdSessionsDown=1)
    stopped = await _record_at(raw, ref, start + 30_000)
    assert not stopped["alerts"]
    if reports == "both gone":
        del raw["tunnels"][:2]
    elif reports in ("reporter gone", "cached peer"):
        raw["tunnels"].remove(reporter)
    if reports == "cached peer":
        # A still-fresh, unchanged up row predates the stop. It must not
        # remove the pause or admit loss from the subsequent down report.
        cached = await _record_at(raw, ref, start + 40_000)
        assert not cached["alerts"] and not cached["recoveries"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")
        assert [r["state"] for r in rows if r["model"].endswith("(ipsec)")] == ["unknown", "unknown"]
        other.update(state="down", lastupdated=start + 50_000)
    link.update(controlConnectionsUp=2 - failed_controls, controlConnectionsDown=failed_controls)
    raw["quality"] = [{**p, "entry_time": start + 45_000, "loss_percentage": 100} for p in raw["quality"]]
    result = await _record_at(raw, ref, start + 60_000)
    links = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
    assert {r["site"]: r["state"] for r in links} == {"Site 20": expected, "Site 30": "unknown"}
    sites = await db.list_topology_entity_states(source.PROVIDER, ref, "site")
    assert all(r["state"] == "unknown" for r in sites)
    tunnels = await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel")
    assert sorted(t["state"] for t in tunnels if t["model"].endswith("(ipsec)")) == ["unknown", "unknown"]
    assert [t["state"] for t in tunnels if t["model"].endswith("(gre)")] == (["up"] if other_session else [])
    if failed_controls:
        (transition,) = result["alerts"]
        assert (transition["entity_type"], transition["site"], transition["new_state"]) == ("uplink", "Site 20", expected)
        (alert,) = await db.get_monitoring_alerts()
        assert alert["metric"] == "topology uplink" and not alert["cleared_at"]
        if other_session and failed_controls == 2:
            # The independent GRE session is still up. Losing one or both
            # totals cannot escalate the control incident to a full outage.
            for offset, field in ((75_000, "bfdSessionsUp"), (90_000, "bfdSessionsDown")):
                del link[field]
                partial = await _record_at(raw, ref, start + offset)
                assert not partial["alerts"] and not partial["recoveries"]
                links = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
                assert next(r["state"] for r in links if r["site"] == "Site 20") == "degraded"
            link.update(bfdSessionsUp=1, bfdSessionsDown=1)
        # Only the controls recover. Stale or incomplete counts cannot
        # clear the alert or change which evidence must recover.
        link.update(controlConnectionsUp=2, controlConnectionsDown=0)
        if reports == "reporter gone":
            del link["bfdSessionsDown"]
        else:
            link["lastupdated"] = 0
        stale = await _record_at(raw, ref, start + 120_000)
        assert not stale["recoveries"] and not stale["alerts"]
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        link.pop("lastupdated", None)
        link["bfdSessionsDown"] = 1
        recovered = await _record_at(raw, ref, start + 180_000)
        (recovery,) = recovered["recoveries"]
        assert recovery["entity_id"] == transition["entity_id"] and recovery["new_state"] == "up"
        assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    else:
        assert not result["alerts"] and not await db.get_monitoring_alerts()
        assert not await db.get_topology_outages(source.PROVIDER, ref)

    reporter.pop("shutdown")
    local.update(state="up", lastupdated=start + 240_000)
    peer.update(state="up", lastupdated=start + 240_000)
    raw["siteup"], raw["sitedown"] = raw["sitedown"], []
    raw["tunnels"] = [local, peer, *(t for t in raw["tunnels"] if t["proto"] == "gre")]
    link.update(bfdSessionsUp=1 + int(other_session), bfdSessionsDown=0)
    remote.update(bfdSessionsUp=1, bfdSessionsDown=0)
    resumed = await _record_at(raw, ref, start + 240_000)
    assert not resumed["alerts"]
    assert all(r["state"] == "up" for r in await db.list_topology_entity_states(source.PROVIDER, ref, "uplink"))
    assert all(r["state"] == "up" for r in await db.list_topology_entity_states(source.PROVIDER, ref, "tunnel"))
    for path in extract_entity_states(source.PROVIDER, ref, _snapshot(raw)):
        if path.entity_type == "tunnel" and path.model.endswith("(ipsec)"):
            assert await _loss_history(ref, path) == ([0] if path.meta["a"] == "d:unit-4" else [6.5])


@pytest.mark.parametrize(("restarted", "still_stopped"), [
    ("router", "peer session"), ("transport", "peer session"),
    ("local session", "peer session"), ("router", "transport"),
])
async def test_restart_cannot_lift_a_different_owners_shutdown(restarted, still_stopped):
    raw = sample.build_sample_raw()
    ref = 94
    start = raw["quality"][0]["entry_time"]
    router = raw["edges"][0]
    live = next(row for row in raw["devices"] if row["uuid"] == router["uuid"])
    link, peer_link = raw["transports"]
    local, peer = raw["tunnels"]
    peer["state"] = "up"
    peer_link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    link.update(controlConnectionsUp=1, controlConnectionsDown=0)
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    for row in (router, live, local, peer, link, peer_link):
        row["lastupdated"] = start
    await _record_at(raw, ref, start)

    rows = {"router": router, "transport": link, "local session": local, "peer session": peer}
    first, second = rows[restarted], rows[still_stopped]
    first.update(shutdown=True, lastupdated=start + 30_000)
    raw["tunnels"] = [local] if first is local else []
    for transport in (link, peer_link):
        transport.update(bfdSessionsUp=0, bfdSessionsDown=1, lastupdated=start + 30_000)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]

    # A separate stop took place during the first one. Manager only shows
    # it on the first collection after the original owner was enabled.
    raw["tunnels"] = [local, peer]
    for row in (live, local, peer, link, peer_link):
        row["lastupdated"] = start + 90_000
    local["state"] = peer["state"] = "down"
    first.update(shutdown=False, lastupdated=start + 90_000)
    second.update(shutdown=True, lastupdated=start + 60_000)
    raw["sitedown"], raw["siteup"] = raw["siteup"], []
    assert not (await _record_at(raw, ref, start + 90_000))["alerts"]
    # Even losing the new owner's row again must not expose the other
    # direction as an outage. Its independent control connections still count.
    if second is peer:
        raw["tunnels"] = [local]
        independent = link
    else:
        raw["transports"] = [peer_link]
        independent = peer_link
    assert not (await _record_at(raw, ref, start + 120_000))["alerts"]
    states = await db.list_topology_entity_states(source.PROVIDER, ref)
    assert {r["state"] for r in states if r["entity_type"] in ("uplink", "tunnel", "site")} == {"unknown"}
    assert not await db.get_topology_outages(source.PROVIDER, ref)
    independent.update(controlConnectionsUp=0, controlConnectionsDown=1, lastupdated=start + 150_000)
    (failed,) = (await _record_at(raw, ref, start + 150_000))["alerts"]
    assert (failed["entity_type"], failed["new_state"]) == ("uplink", "down")
    independent.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start + 180_000)
    (recovered,) = (await _record_at(raw, ref, start + 180_000))["recoveries"]
    assert recovered["entity_id"] == failed["entity_id"]

    second["shutdown"] = False
    raw["tunnels"], raw["transports"] = [local, peer], [link, peer_link]
    raw["siteup"], raw["sitedown"] = raw["sitedown"], []
    for session in raw["tunnels"]:
        session.update(state="up", lastupdated=start + 210_000)
    for transport in raw["transports"]:
        transport.update(bfdSessionsUp=1, bfdSessionsDown=0, lastupdated=start + 210_000)
    assert not (await _record_at(raw, ref, start + 210_000))["alerts"]
    states = await db.list_topology_entity_states(source.PROVIDER, ref)
    assert {r["state"] for r in states if r["entity_type"] in ("uplink", "tunnel")} == {"up"}


@pytest.mark.parametrize("legacy", [False, True])
async def test_stopped_router_and_its_paths_disappear_before_peer_control_failure(legacy):
    raw = sample.build_sample_raw()
    ref = 86
    start = raw["quality"][0]["entry_time"]
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    raw["tunnels"][1]["state"] = "up"
    peer = raw["transports"][1]
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0)
    if legacy:
        # Before path metadata was stored, the two colors and protocol
        # were in the tunnel label, and the endpoints in the shared metadata.
        rows = [e.as_dict() for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw))]
        await db.apply_topology_entity_states(
            source.PROVIDER, ref, rows, now=store_time(datetime.fromtimestamp(start / 1000, UTC)),
        )
    else:
        await _record_at(raw, ref, start)

    # The shutdown is seen only on the device. Neither a transport row nor
    # a BFD row remains to repeat it, even on this first reading.
    raw["edges"][0]["shutdown"] = True
    raw["transports"] = [peer]
    raw["tunnels"] = []
    peer.update(bfdSessionsUp=0, bfdSessionsDown=1)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    for name in ("edges", "devices", "siteup"):
        raw[name] = [r for r in raw[name] if r["uuid"] != "unit-4"]
    assert not (await _record_at(raw, ref, start + 60_000))["alerts"]
    assert not await db.get_topology_outages(source.PROVIDER, ref)
    peer.update(controlConnectionsUp=0, controlConnectionsDown=1)
    (failure,) = (await _record_at(raw, ref, start + 120_000))["alerts"]
    assert (failure["site"], failure["entity_type"], failure["new_state"]) == ("Site 30", "uplink", "down")
    peer.update(controlConnectionsUp=1, controlConnectionsDown=0)
    (recovery,) = (await _record_at(raw, ref, start + 180_000))["recoveries"]
    assert recovery["entity_id"] == failure["entity_id"]


@pytest.mark.parametrize("failed_controls", [False, True])
async def test_restart_boundary_survives_missing_router_and_paths(failed_controls):
    raw = sample.build_sample_raw()
    ref = 95
    start = raw["quality"][0]["entry_time"]
    router = raw["edges"][0]
    live = next(r for r in raw["devices"] if r["uuid"] == router["uuid"])
    router["lastupdated"] = live["lastupdated"] = start
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    raw["tunnels"][1]["state"] = "up"
    peer = raw["transports"][1]
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0, lastupdated=start)
    await _record_at(raw, ref, start)

    # No tunnel or local transport remains to record the restart.
    raw["transports"] = [peer]
    raw["tunnels"] = []
    router.update(shutdown=True, lastupdated=start + 30_000)
    peer.update(bfdSessionsUp=0, bfdSessionsDown=1, lastupdated=start + 30_000,
                controlConnectionsUp=int(not failed_controls), controlConnectionsDown=int(failed_controls))
    stopped = await _record_at(raw, ref, start + 30_000)
    assert [(t["entity_type"], t["site"]) for t in stopped["alerts"]] == (
        [("uplink", "Site 30")] if failed_controls else []
    )
    router.update(shutdown=False, lastupdated=start + 60_000)
    for offset in (60_000, 90_000, 120_000):
        if offset == 90_000:
            for name in ("edges", "devices", "siteup"):
                raw[name] = [r for r in raw[name] if r["uuid"] != router["uuid"]]
        result = await _record_at(raw, ref, start + offset)
        assert not result["alerts"] and not result["recoveries"]
        links = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert next(r["state"] for r in links if r["site"] == "Site 30") == ("down" if failed_controls else "unknown")

    if not failed_controls:
        assert not await db.get_topology_outages(source.PROVIDER, ref)
        # Only a new count from after the restart can establish the outage.
        peer["lastupdated"] = start + 150_000
        (failure,) = (await _record_at(raw, ref, start + 150_000))["alerts"]
        assert (failure["entity_type"], failure["site"]) == ("uplink", "Site 30")
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0,
                lastupdated=start + 180_000)
    (recovery,) = (await _record_at(raw, ref, start + 180_000))["recoveries"]
    assert (recovery["entity_type"], recovery["site"]) == ("uplink", "Site 30")


@pytest.mark.parametrize("color_present", [False, True])
@pytest.mark.parametrize("restart", ["explicit", "live"])
async def test_router_restart_exposes_failed_transport_and_both_directions(color_present, restart):
    raw = sample.build_sample_raw()
    ref = 88
    start = raw["quality"][0]["entry_time"]
    raw["siteup"].extend(raw["sitepartial"])
    raw["sitepartial"] = []
    edge = raw["edges"][0]
    current = next(row for row in raw["devices"] if row["uuid"] == edge["uuid"])
    edge["lastupdated"] = current["lastupdated"] = start
    local, peer = raw["transports"]
    local.update(controlConnectionsUp=1, controlConnectionsDown=0)
    peer.update(bfdSessionsUp=1, bfdSessionsDown=0)
    raw["tunnels"][1]["state"] = "up"
    await _record_at(raw, ref, start)

    # Only the router was disabled. Its color has no administrative flag.
    edge.update(shutdown=True, lastupdated=start + 30_000)
    local.update(bfdSessionsUp=0, bfdSessionsDown=1, controlConnectionsUp=0, controlConnectionsDown=1)
    peer.update(bfdSessionsUp=0, bfdSessionsDown=1)
    for row in raw["tunnels"]:
        row.update(state="down", lastupdated=start + 30_000)
    if not color_present:
        raw["transports"] = [peer]
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    # The pre-stop reachable device row is still fresh, but its inventory,
    # transport and BFD reports disappear. The peer's loss is still planned.
    raw["edges"].remove(edge)
    raw["transports"] = [peer]
    tunnels, raw["tunnels"] = raw["tunnels"], []
    cached = await _record_at(raw, ref, start + 40_000)
    assert not cached["alerts"] and not cached["recoveries"]
    rows = await db.list_topology_entity_states(source.PROVIDER, ref)
    assert next(r["state"] for r in rows if r["entity_id"] == "d:unit-4") == "unknown"
    assert {r["state"] for r in rows if r["entity_type"] == "uplink"} == {"unknown"}

    # An unrelated inventory refresh cannot lend its timestamp to the
    # cached live status, even if the latter also carries an enable flag.
    edge.pop("shutdown")
    edge["lastupdated"] = start + 50_000
    current["shutdown"] = False
    raw["edges"].append(edge)
    raw["tunnels"] = tunnels
    raw["transports"] = [local, peer]
    assert not (await _record_at(raw, ref, start + 50_000))["alerts"]
    assert not await db.get_topology_outages(source.PROVIDER, ref)

    if restart == "explicit":
        edge.update(shutdown=False, lastupdated=start + 60_000)
    else:
        current.pop("shutdown")
        current["lastupdated"] = start + 60_000
    for row in raw["tunnels"]:
        row["lastupdated"] = start + 60_000
    failed = await _record_at(raw, ref, start + 60_000)
    assert {(t["entity_type"], t["site"], t["new_state"]) for t in failed["alerts"]} == {
        (kind, site, "down") for kind in ("uplink", "tunnel") for site in ("Site 20", "Site 30")
    }
    # Once BFD works again the independent control failure is still visible.
    for link in raw["transports"]:
        link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    for row in raw["tunnels"]:
        row.update(state="up", lastupdated=start + 120_000)
    await _record_at(raw, ref, start + 120_000)
    links = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
    assert {r["site"]: r["state"] for r in links} == {"Site 20": "degraded", "Site 30": "up"}
    local.update(controlConnectionsUp=1, controlConnectionsDown=0)
    (cleared,) = (await _record_at(raw, ref, start + 180_000))["recoveries"]
    assert (cleared["entity_type"], cleared["site"]) == ("uplink", "Site 20")


@pytest.mark.parametrize(("totals", "failure_ms", "recovery"), [
    ("missing", 30_000, "session"),
    ("missing", 30_000, "control gap"),
    ("missing", 30_000, "partial controls"),
    ("cached", 75_000, "session"),
    ("cached", 60_000, "session"),  # Simultaneous, contradictory readings.
    ("cached", 45_000, "new total"),
    ("undated", 60_000, "session"),
])
async def test_control_alert_remembers_an_independent_session_failure(totals, failure_ms, recovery):
    raw = sample.build_sample_raw()
    ref = 96
    start = raw["quality"][0]["entry_time"]
    local = raw["tunnels"][0]
    failing = {**local, "vdevice-dataKey": "independent", "proto": "gre", "lastupdated": start}
    if totals != "missing":
        raw["tunnels"].append({**failing, "vdevice-dataKey": "working", "color": "public-internet"})
    raw["tunnels"].append(failing)
    local.update(shutdown=True, state="down", lastupdated=start)
    link = raw["transports"][0]
    link.update(bfdSessionsUp=1 if totals == "missing" else 2, bfdSessionsDown=0,
                controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start)
    await _record_at(raw, ref, start)

    # Without totals both faults start together. With totals the alert
    # starts on controls alone, before any session failure is known.
    if totals == "missing":
        del link["bfdSessionsUp"], link["bfdSessionsDown"]
        failing.update(state="down", lastupdated=start + failure_ms)
    link.update(controlConnectionsUp=0, controlConnectionsDown=1, lastupdated=start + 30_000)
    await _record_at(raw, ref, start + 30_000)
    alert = next(a for a in await db.get_monitoring_alerts() if a["metric"] == "topology uplink")

    link.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start + 60_000)
    if totals != "missing":
        failing.update(state="down", lastupdated=start + failure_ms)
    if totals == "undated":
        del link["lastupdated"]
    for offset in (90_000, 120_000):
        # First the failed session contradicts the healthy reading, then
        # the detail disappears. The transport row is identical both times.
        result = await _record_at(raw, ref, start + offset)
        assert not result["recoveries"]
        links = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert next(r["state"] for r in links if r["site"] == "Site 20") == "unknown"
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        if offset == 90_000:
            raw["tunnels"].remove(failing)

    if recovery == "new total":
        # The number is unchanged, but a new reading can resolve the
        # transport while the missing direction's own alert stays open.
        link["lastupdated"] = start + 135_000
        result = await _record_at(raw, ref, start + 135_000)
        assert [r["entity_type"] for r in result["recoveries"]] == ["uplink"]
        assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    elif recovery in ("control gap", "partial controls"):
        del link["controlConnectionsDown"]
        if recovery == "control gap":
            del link["controlConnectionsUp"]

    # The exact failed session can prove recovery even without totals.
    failing.update(state="up", lastupdated=start + 150_000)
    raw["tunnels"].append(failing)
    result = await _record_at(raw, ref, start + 150_000)
    expected = {"uplink", "tunnel"} if recovery == "session" else {"tunnel"}
    assert {r["entity_type"] for r in result["recoveries"]} == expected
    if recovery in ("control gap", "partial controls"):
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        # Recovery of the direction must survive until controls are readable.
        # No BFD total has ever failed, and none is available to clear it.
        link.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start + 180_000)
        result = await _record_at(raw, ref, start + 180_000)
        assert [r["entity_type"] for r in result["recoveries"]] == ["uplink"]
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]


@pytest.mark.parametrize("gap_state", ["down", "up"])
async def test_missing_transport_remembers_tunnel_failure_or_recovery(gap_state):
    raw = sample.build_sample_raw()
    ref = 97
    start = raw["quality"][0]["entry_time"]
    local = raw["tunnels"][0]
    active = {**local, "vdevice-dataKey": "independent", "proto": "gre", "lastupdated": start}
    raw["tunnels"].append(active)
    local.update(shutdown=True, state="down", lastupdated=start)
    link, peer = raw["transports"]
    link.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start)
    await _record_at(raw, ref, start)

    # Start a control incident, with or without a separate tunnel failure.
    del link["bfdSessionsUp"], link["bfdSessionsDown"]
    link.update(controlConnectionsUp=0, controlConnectionsDown=1, lastupdated=start + 30_000)
    if gap_state == "up":
        active.update(state="down", lastupdated=start + 30_000)
    await _record_at(raw, ref, start + 30_000)
    alert = next(a for a in await db.get_monitoring_alerts() if a["metric"] == "topology uplink")

    # Only the tunnel reports its change. Then both readings disappear.
    raw["transports"] = [peer]
    active.update(state=gap_state, lastupdated=start + 60_000)
    for offset in (60_000, 90_000):
        await _record_at(raw, ref, start + offset)
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        missing = next(r for r in rows if r["site"] == "Site 20")
        assert missing["missing"] and missing["state"] == "unknown"
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        if offset == 60_000:
            raw["tunnels"].remove(active)

    raw["transports"] = [link, peer]
    link.update(controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start + 120_000)
    result = await _record_at(raw, ref, start + 120_000)
    rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
    state = next(r["state"] for r in rows if r["site"] == "Site 20")
    if gap_state == "down":
        assert state == "unknown" and not result["recoveries"]
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        active.update(state="up", lastupdated=start + 150_000)
        raw["tunnels"].append(active)
        result = await _record_at(raw, ref, start + 150_000)
        assert {r["entity_type"] for r in result["recoveries"]} == {"uplink", "tunnel"}
    else:
        assert state == "up"
        assert [r["entity_type"] for r in result["recoveries"]] == ["uplink"]
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]


async def test_healthy_counts_cannot_clear_an_identified_active_tunnel_failure():
    raw = sample.build_sample_raw()
    ref = 93
    start = raw["quality"][0]["entry_time"]
    local = raw["tunnels"][0]
    working = {**local, "vdevice-dataKey": "working", "color": "public-internet", "lastupdated": start}
    failing = {**working, "vdevice-dataKey": "failing", "color": "private1"}
    raw["tunnels"].extend([working, failing])
    local.update(shutdown=True, state="down", lastupdated=start)
    link, other_link = raw["transports"]
    link.update(bfdSessionsUp=2, bfdSessionsDown=0, controlConnectionsUp=1, controlConnectionsDown=0, lastupdated=start)
    healthy = dict(link)
    await _record_at(raw, ref, start)

    failing.update(state="down", lastupdated=start + 60_000)
    link.update(bfdSessionsUp=1, bfdSessionsDown=1, lastupdated=start + 45_000)
    failed = await _record_at(raw, ref, start + 60_000)
    assert {(t["entity_type"], t["new_state"]) for t in failed["alerts"]} == {
        ("uplink", "degraded"), ("tunnel", "down"),
    }
    alert = next(a for a in await db.get_monitoring_alerts() if a["metric"] == "topology uplink")
    # Losing just the failed path after a contradictory read cannot make
    # the same old healthy total evidence of recovery. Losing the entire
    # aggregate in between replays cannot erase the fault's date either.
    paths = raw["tunnels"]
    for offset, stamp, detail in (
        (90_000, start, True), (100_000, start, False), (110_000, None, False),
        (115_000, start + 50_000, False),  # After the total, before the failed path.
        (120_000, start + 120_000, True),
        (135_000, start + 120_000, False),  # Same contradicted total, no detail.
    ):
        raw["tunnels"] = paths if detail else paths[:-1]
        raw["transports"] = [link, other_link] if stamp else [other_link]
        if stamp:
            link.update(healthy, lastupdated=stamp)
        reading = await _record_at(raw, ref, start + offset)
        assert not reading["recoveries"] and not reading["alerts"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert next(r["state"] for r in rows if r["site"] == "Site 20") == "unknown"
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]

    raw["tunnels"] = paths
    failing.update(state="up", lastupdated=start + 150_000)
    link["lastupdated"] = start + 150_000
    recovered = await _record_at(raw, ref, start + 150_000)
    assert {t["entity_type"] for t in recovered["recoveries"]} == {"uplink", "tunnel"}
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]


@pytest.mark.parametrize("control_failure", [False, True])
async def test_control_recovery_cannot_clear_an_unconfirmed_bfd_recovery(control_failure):
    raw = sample.build_sample_raw()
    ref = 87
    start = raw["quality"][0]["entry_time"]
    link = raw["transports"][0]
    local = raw["tunnels"][0]
    raw["tunnels"].append({**local, "vdevice-dataKey": "working", "proto": "gre"})
    link.update(bfdSessionsUp=3, controlConnectionsUp=2, controlConnectionsDown=0)
    await _record_at(raw, ref, start)
    link.update(bfdSessionsUp=2, bfdSessionsDown=1,
                controlConnectionsUp=2 - int(control_failure), controlConnectionsDown=int(control_failure))
    (failure,) = (await _record_at(raw, ref, start + 60_000))["alerts"]
    assert failure["new_state"] == "degraded"
    (alert,) = await db.get_monitoring_alerts()
    # Stop a working path and lose the remaining detail. The failed one
    # could still be down if Manager omitted the stopped path from its total.
    local["shutdown"] = True
    raw["tunnels"] = [local]
    link.update(controlConnectionsUp=2, controlConnectionsDown=0)
    for offset, up, down in ((90_000, 1, 1), (120_000, 0, 1), (150_000, 0, 0), (180_000, 1, 1)):
        link.update(bfdSessionsUp=up, bfdSessionsDown=down)
        reading = await _record_at(raw, ref, start + offset)
        assert not reading["recoveries"] and not reading["alerts"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert next(r["state"] for r in rows if r["site"] == "Site 20") == "unknown"
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        raw["tunnels"] = []
    # At least one session is working even without detail, so a control
    # failure is degraded. Restoring controls cannot clear the BFD fault.
    link.update(bfdSessionsUp=2, bfdSessionsDown=1, controlConnectionsUp=0, controlConnectionsDown=2)
    for offset, expected in ((200_000, "degraded"), (220_000, "unknown")):
        reading = await _record_at(raw, ref, start + offset)
        assert not reading["alerts"] and not reading["recoveries"]
        rows = await db.list_topology_entity_states(source.PROVIDER, ref, "uplink")
        assert next(r["state"] for r in rows if r["site"] == "Site 20") == expected
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        link.update(controlConnectionsUp=2, controlConnectionsDown=0)
    link.update(bfdSessionsUp=2, bfdSessionsDown=0)
    (recovery,) = (await _record_at(raw, ref, start + 240_000))["recoveries"]
    assert recovery["entity_id"] == failure["entity_id"]
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]


async def test_replacement_edge_cannot_inherit_a_previous_owners_quality():
    raw = sample.build_sample_raw()
    ref = 77
    start = raw["quality"][0]["entry_time"]
    for point in raw["quality"]:
        point["loss_percentage"] = 100
    await _record_at(raw, ref, start)
    for row in (raw["edges"][0], raw["devices"][3], raw["siteup"][0]):
        row["uuid"] = "replacement"
    paths = [e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw)) if e.entity_type == "tunnel"]
    assert len(paths) == 2 and all("d:replacement" in p.entity_id for p in paths)
    await _record_at(raw, ref, start + 60_000)
    for path in paths:
        assert await _loss_history(ref, path) == []
    # A second overlapping window has both old and new samples, in both directions.
    raw["quality"] += [{**p, "id": f"new-{i}", "entry_time": start + 120_000, "loss_percentage": 0}
                       for i, p in enumerate(raw["quality"])]
    await _record_at(raw, ref, start + 180_000)
    for path in paths:
        assert await _loss_history(ref, path) == [0]


async def test_tunnel_probe_class_stays_pinned_across_windows():
    raw = sample.build_sample_raw()
    ref = 78
    point = raw["quality"][0]
    start = point["entry_time"]
    path = next(e for e in extract_entity_states(source.PROVIDER, ref, _snapshot(raw))
                if e.entity_type == "tunnel" and e.meta["a"] == "d:unit-4")
    await _record_at(raw, ref, start)
    raw["quality"] = []
    await _record_at(raw, ref, start + 60_000)
    raw["quality"] = [{**point, "id": "voice", "app_probe_class": "voice",
                       "entry_time": start + 120_000, "loss_percentage": 100}]
    await _record_at(raw, ref, start + 120_000)
    assert await _loss_history(ref, path) == [0]
    raw["quality"] = [{**point, "id": "default-again", "entry_time": start + 180_000, "loss_percentage": 1}]
    await _record_at(raw, ref, start + 180_000)
    assert await _loss_history(ref, path) == [0, 1]


@pytest.mark.parametrize("color_present", [False, True])
@pytest.mark.parametrize("other_color", ["none", "up", "down"])
async def test_disabled_color_and_site_outage_without_tunnel_detail(color_present, other_color):
    raw = sample.build_sample_raw()
    ref = 83
    start = raw["quality"][0]["entry_time"]
    stopped = raw["transports"][0]
    active = {**stopped, "color": "other"}
    if other_color != "none":
        raw["transports"].append(active)
    raw["tunnels"] = None
    await _record_at(raw, ref, start)

    raw["sitedown"], raw["siteup"] = raw["siteup"], []
    stopped.update(shutdown=True, bfdSessionsUp=0, bfdSessionsDown=1)
    assert not (await _record_at(raw, ref, start + 30_000))["alerts"]
    if not color_present:
        raw["transports"].remove(stopped)
    assert not (await _record_at(raw, ref, start + 60_000))["alerts"]
    (site,) = await db.list_topology_entity_states(source.PROVIDER, ref, "site", entity_id="20")
    assert site["state"] == "unknown"
    if other_color == "down":
        active.update(bfdSessionsUp=0, bfdSessionsDown=1)
    result = await _record_at(raw, ref, start + 120_000)
    (site,) = await db.list_topology_entity_states(source.PROVIDER, ref, "site", entity_id="20")
    if other_color != "down":
        assert site["state"] == "unknown" and not result["alerts"]
        assert not await db.get_monitoring_alerts()
        assert not await db.get_topology_outages(source.PROVIDER, ref, "site", "20")
        return

    assert site["state"] == "down"
    assert any(t["entity_type"] == "site" and t["entity_id"] == "20" and t["new_state"] == "down"
               for t in result["alerts"])
    alert = next(a for a in await db.get_monitoring_alerts() if a["metric"] == "topology site")
    assert not alert["cleared_at"]
    raw["siteup"], raw["sitedown"] = raw["sitedown"], []
    active.update(bfdSessionsUp=1, bfdSessionsDown=0)
    await _record_at(raw, ref, start + 180_000)
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    (outage,) = await db.get_topology_outages(source.PROVIDER, ref, "site", "20")
    assert outage["duration_seconds"] == 60


async def test_transport_history_cause_and_recovery():
    raw = sample.build_sample_raw()
    link = raw["transports"][0]
    raw["transports"].append({**link, "color": "backup"})
    provider, ref = source.PROVIDER, 74
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=4)
    times = [(start + timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S") for h in range(5)]

    async def record(index):
        snapshot = _snapshot(raw)
        snapshot["generated_at"] = times[index]
        return await topology_availability.record_snapshot_states(provider, ref, snapshot, now=times[index])

    assert (await record(0))["alerts"] == []
    link.update(bfdSessionsUp=0, bfdSessionsDown=1, shutdown=True)
    assert (await record(1))["alerts"] == []
    assert not await db.get_monitoring_alerts()
    link["shutdown"] = False
    (transition,) = (await record(2))["alerts"]
    assert transition["entity_type"] == "uplink"
    (alert,) = await db.get_monitoring_alerts()
    assert alert["subject_kind"] == "entity" and alert["metric"] == "topology uplink"
    cause = json.loads(alert["outage_cause"])
    assert cause["cause"] == "isp_link_down" and "backup" in str(cause["evidence"])
    link.update(bfdSessionsUp=1, bfdSessionsDown=0)
    await record(3)
    assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    summary = await db.get_topology_availability_summary(provider, ref, "uplink", 1, now=times[4])
    entity_id = transition["entity_id"]
    row = next(r for r in summary["entities"] if r["entity_id"] == entity_id)
    assert row["down_seconds"] == 3600 and row["uptime_pct"] == pytest.approx(66.67, abs=0.01)
    (outage,) = await db.get_topology_outages(provider, ref, "uplink", entity_id, days=1, now=times[4])
    assert (outage["started_at"], outage["ended_at"]) == (times[2], times[3])


@pytest.mark.parametrize(("metric", "target", "warning", "value"), [
    ("latency", 30, 40, 53), ("jitter", 5, 6, 8), ("packet_loss", 4, 5, 6.5),
])
async def test_directional_quality_history_and_scheduled_sla_recovery(metric, target, warning, value):
    raw = sample.build_sample_raw()
    provider, ref = source.PROVIDER, 75
    snapshot = _snapshot(raw)
    paths = [e for e in extract_entity_states(provider, ref, snapshot) if e.entity_type == "tunnel"]
    reverse = next(e for e in paths if e.meta["a"] == "d:unit-5")
    await topology_availability.record_snapshot_states(provider, ref, snapshot)
    # A new pass rereads the same hour, in a different order.
    raw["tunnels"].reverse()
    await topology_availability.record_snapshot_states(provider, ref, _snapshot(raw))
    for path in paths:
        history = await db.get_topology_entity_metric_history(provider, ref, "tunnel", path.entity_id, days=7)
        (point,) = history["samples"]
        assert point["sampled_at"] == path.metric_samples[0]["at"]
        expected = (53, 8, 6.5) if path == reverse else (24.5, 2.5, 0)
        assert (point["latency_ms"], point["jitter_ms"], point["loss_pct"]) == expected
        assert history["daily"][0]["jitter"]["samples"] == 1
    target_id = await db.create_sla_target(
        "Orchard return path", metric, target, warning, window_days=7, provider=provider,
        org_ref=ref, entity_type="tunnel", entity_id=reverse.entity_id,
    )
    try:
        await monitoring.run_sla_cycle()
        (row,) = await db.get_topology_sla_compliance(provider=provider, org_ref=ref, target_id=target_id)
        assert (row["entity_id"], row["status"], row["value"]) == (reverse.entity_id, "breach", value)
        (alert,) = await db.get_monitoring_alerts()
        assert alert["alert_type"] == "sla_breach" and alert["metric"] == f"sla_{metric}"
        raw["quality"] = None
        await topology_availability.record_snapshot_states(provider, ref, _snapshot(raw))
        await monitoring.run_sla_cycle()
        assert not (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
        earlier = sample.build_sample_raw()["quality"][1]
        raw["quality"] = [{**earlier, "id": "later", "entry_time": earlier["entry_time"] + 240_000,
                           "latency": 1, "jitter": 0, "loss_percentage": 0}]
        await topology_availability.record_snapshot_states(provider, ref, _snapshot(raw))
        await monitoring.run_sla_cycle()
        (row,) = await db.get_topology_sla_compliance(provider=provider, org_ref=ref, target_id=target_id)
        assert row["sample_count"] == 2 and row["status"] == "met"
        assert (await db.get_monitoring_alert(alert["id"]))["cleared_at"]
    finally:
        await db.delete_sla_target(target_id)


def _devices(api, path):
    return {d["key"]: d for d in api.get(f"{path}/importable-devices").json()["devices"]}


def _fabric_nodes(api):
    return {
        (n["meraki"]["org_ref"], n["meraki"]["node_id"]): n
        for n in api.get("/api/topology").json()["nodes"]
        if (n.get("meraki") or {}).get("provider") == "cisco_sdwan"
    }


def _build_two_way_overlay(api, server):
    server.data["tunnels"][1]["state"] = "up"
    server.data["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    path = _add(api)
    assert _build(api, path)["status"] == "completed"
    return int(path.rsplit("/", 1)[1])


def test_sdwan_map_and_export_trace_the_directed_overlay(api, server, tmp_path, monkeypatch):
    from netcontrol.integrations.pathtrace import offline

    from test_path_trace import _export_data, _fake_pyodide, _subnet_pick, _unpack

    ref = _build_two_way_overlay(api, server)
    nodes = _fabric_nodes(api)
    left, right = (nodes[ref, f"d:unit-{i}"] for i in (4, 5))
    assert [n["meraki"]["site_name"] for n in (left, right)] == ["Site 20", "Site 30"]
    assert left["device_category"] == right["device_category"] == "router"
    a, b = left["id"], right["id"]
    graph = api.get("/api/topology").json()
    links = [e for e in graph["edges"] if e.get("provider") == source.PROVIDER]
    assert {(e["from"], e["to"], e["target_interface"]) for e in links if e["protocol"] == "wan"} == {
        (nodes[ref, "wan:unit-4:mpls"]["id"], a, "mpls"),
        (nodes[ref, "wan:unit-5:biz-internet"]["id"], b, "biz-internet"),
    }
    tunnels = {(e["from"], e["to"]): e for e in links if e["protocol"] == "vpn"}
    assert set(tunnels) == {(a, b), (b, a)}
    assert tunnels[a, b]["label"] == "mpls → biz-internet (ipsec)"
    src, dst = "198.51.100.9", "198.51.100.140"
    params = {"source": src, "destination": dst, "protocol": "tcp", "port": 443}
    allowed = api.get("/api/topology/path", params=params).json()
    assert allowed["verdict"] == "allowed", allowed
    assert allowed["request"]["hops"][1]["edge"] == tunnels[a, b]["id"]
    assert allowed["reply"]["hops"][1]["edge"] == tunnels[b, a]["id"]
    blocked = api.get("/api/topology/path", params={**params, "port": 23}).json()
    assert blocked["verdict"] == "blocked" and "Sequence 10" in blocked["summary"]
    assert len(blocked["request"]["hops"]) == 1

    _fake_pyodide(tmp_path, monkeypatch)
    picks = [_subnet_pick(api, src, "d:unit-4"), _subnet_pick(api, dst, "d:unit-5")]
    query = {"traffic": {"protocol": "tcp", "port": 443}, "picks": picks}
    page = api.get("/api/topology/export.html", params={"path": json.dumps(query)})
    exported = _export_data(page)
    assert {s["cidr"] for s in exported["subnets"] if s["node_id"] in (a, b)} == {
        "198.51.100.0/25", "198.51.100.128/25",
    }
    embedded = exported["path"]["legs"][0]["forward"]
    assert embedded["verdict"] == "allowed"
    forward = next(e for e in exported["edges"] if e["gid"] == tunnels[a, b]["id"])
    assert forward["directed"] and embedded["request"]["hops"][1]["edge"] == forward["id"]
    inputs = json.loads(_unpack(page.text, "tracer-inputs"))
    offline_trace = offline.build(inputs).trace
    assert offline_trace(src, dst, protocol="tcp", port=23)["verdict"] == "blocked"
    assert offline_trace(**params)["verdict"] == "allowed"


def test_sdwan_export_device_picks_cannot_traverse_a_tunnel_backwards(api, tmp_path):
    from viewer_harness import run_viewer

    assert api.post("/api/sources/sample?provider=cisco_sdwan").status_code == 201
    page = api.get("/api/topology/export.html", params={"engine": "false"})
    assert page.status_code == 200
    reverse, forward = run_viewer(page.text, tmp_path, [
        {"device": "orchard-5"}, {"device": "orchard-4", "look": True},
        {"device": "orchard-5"}, {"device": "orchard-5", "look": True},
    ])["seen"]
    assert "No path over links that are up." in reverse["text"]
    assert any("(1 hop)" in heading for heading in forward["headings"])


def test_sdwan_history_matches_direction_and_transport_after_reordering(api):
    from netcontrol.integrations.meraki.subnets import subnet_index
    from netcontrol.integrations.pathtrace.engine import Tracer
    from netcontrol.routes import past_paths

    ref = api.post("/api/sources/sample?provider=cisco_sdwan").json()["org_ref"]
    graph = api.get("/api/topology").json()
    raw = sample.build_sample_raw()
    raw["tunnels"].reverse()
    kept = _snapshot(raw)
    subnets = [{"org_ref": ref, **row} for row in subnet_index(kept)]

    def trace():
        links = past_paths._links(graph["edges"], {ref: kept}, graph["nodes"])
        tracer = Tracer({**graph, "edges": links}, {ref: kept}, {}, {}, subnets)
        return tracer.trace("198.51.100.9", "198.51.100.140", protocol="tcp", port=443)

    result = trace()
    assert result["request"]["verdict"] == "allowed" and result["reply"]["verdict"] == "unreachable"
    session = next(e for e in kept["edges"] if e["kind"] == "vpn" and e["a"] == "d:unit-4")
    for field in ("a_port", "b_port", "encap"):
        original = session.pop(field)
        assert trace()["request"]["verdict"] == "unknown"
        session[field] = original
    kept["edges"].append(dict(session))
    assert trace()["request"]["verdict"] == "unknown"


@pytest.mark.parametrize("destination", ["198.51.100.25", "203.0.113.12"])
def test_failed_sdwan_edge_cannot_forward_locally_or_to_the_internet(api, destination):
    ref = api.post("/api/sources/sample?provider=cisco_sdwan").json()["org_ref"]
    edge = _fabric_nodes(api)[ref, "d:unit-4"]["id"]
    result = api.get("/api/topology/path/failure", params={
        "source": "198.51.100.9", "destination": destination, "device": edge, "protocol": "tcp", "port": 443,
    }).json()
    assert result["present"]["request"]["verdict"] == "allowed"
    assert result["result"] == result["simulated"]["request"]["verdict"] == "unknown"
    assert "down in this simulation" in result["simulated"]["summary"]
    assert [hop["node"] for hop in result["simulated"]["request"]["hops"]] == [edge]


@pytest.mark.parametrize(("router", "side"), [("d:unit-4", "in"), ("d:unit-5", "out")])
def test_failed_sdwan_service_interface_stops_the_request(api, server, router, side):
    ref = _build_two_way_overlay(api, server)
    edge = _fabric_nodes(api)[ref, router]["id"]
    result = api.get("/api/topology/path/failure", params={
        "source": "198.51.100.9", "destination": "198.51.100.140", "protocol": "tcp", "port": 443,
        "interface": f"{edge}|ge0/1",
    }).json()
    assert result["present"]["verdict"] == "allowed"
    assert result["result"] == "unknown"
    request = result["simulated"]["request"]
    assert request["verdict"] == "unknown" and "ge0/1" in request["summary"]
    assert request["hops"][-1]["node"] == edge
    assert request["hops"][-1][side] == "ge0/1"
    assert not result["simulated"]["reply"]["hops"]


def test_sdwan_internet_exit_and_failed_return_tunnel(api):
    assert api.post("/api/sources/sample?provider=cisco_sdwan").status_code == 201
    params = {"source": "198.51.100.9", "destination": "203.0.113.12", "protocol": "tcp", "port": 443}
    internet = api.get("/api/topology/path", params=params).json()
    assert internet["request"]["verdict"] == "allowed"
    assert internet["request"]["hops"][-1]["label"] == "Internet"
    assert "use NAT in VPN 0" in str(internet["request"])
    assert internet["reply"]["verdict"] == "unknown"
    assert internet["verdict"] == "unknown" and "translated public address" in internet["summary"]
    assert "replies" in internet["summary"] and internet["ports"]["unknown"]["tcp"] == "443"
    assert api.get("/api/topology/path", params={**params, "port": 23}).json()["verdict"] == "blocked"
    overlay = api.get("/api/topology/path", params={**params, "destination": "198.51.100.140"}).json()
    assert overlay["request"]["verdict"] == "allowed"
    assert overlay["reply"]["verdict"] == "unreachable"


def test_sdwan_incomplete_policy_is_not_an_empty_policy(api, server):
    server.data["tunnels"][1]["state"] = "up"
    server.data["transports"][1].update(bfdSessionsUp=1, bfdSessionsDown=0)
    server.data["central"] = {"data": [], "pageInfo": {"count": 0, "totalCount": 1, "moreEntries": False}}
    assert _build(api, _add(api))["status"] == "partial"
    flow = {"source": "198.51.100.9", "destination": "198.51.100.140", "protocol": "tcp", "port": 23}
    result = api.get("/api/topology/path", params=flow).json()
    assert result["verdict"] == "unknown" and "active policy" in result["summary"]


def test_sdwan_partial_service_vpn_overlap_prevents_a_subnet_verdict(api, server):
    routes = server.data["routes"]["192.0.2.4"]["data"]
    routes.append({**routes[0], "prefix": "198.51.100.0/26", "vpn-id": 11, "nexthop-ifname": "ge0/2"})
    assert _build(api, _add(api))["status"] == "completed"
    params = {"destination": "198.51.100.140", "protocol": "tcp", "port": 23}
    for address, expected in (("198.51.100.0/25", "unknown"), ("198.51.100.9", "unknown"), ("198.51.100.90", "blocked")):
        trace = api.get("/api/topology/path", params={**params, "source": address}).json()
        assert trace["request"]["verdict"] == expected, trace


@pytest.mark.parametrize("gap", ["policy", "match", "route", "color", "vpn", "direction", "duplicate", "stale"])
def test_sdwan_uncertainty_stops_before_a_default_allow(api, server, gap):
    routes = server.data["routes"]["192.0.2.4"]["data"]
    if gap == "policy":
        server.overrides["central"] = [httpx.Response(403)]
    elif gap == "match":
        server.data["definition"]["sequences"][0]["match"]["entries"] = [{"field": "appList", "ref": "unknown"}]
    elif gap == "route":
        routes.pop(1)
    elif gap == "color":
        routes[1]["color"] = "other"
    elif gap == "vpn":
        routes[1]["vpn-id"] = 11
    elif gap == "direction":
        server.data["tunnels"].pop(0)
        server.data["tunnels"][0]["state"] = "up"
    elif gap == "duplicate":
        routes.append({**routes[1], "color": "other"})
    else:
        server.data["tunnels"][0]["lastupdated"] = 1
    _build(api, _add(api))
    params = {"source": "198.51.100.9", "destination": "198.51.100.140", "protocol": "tcp", "port": 443}
    trace = api.get("/api/topology/path", params=params).json()
    assert trace["applies"] and trace["verdict"] == "unknown", trace
    assert "Could not be decided" in trace["summary"]


def test_system_ip_and_name_collisions_never_link_unselected_hosts(api):
    group = api.post("/api/inventory", json={"name": "Local hosts", "description": ""}).json()["id"]
    hosts = f"/api/inventory/{group}/hosts"
    for name, ip in (("unrelated", "192.0.2.4"), ("orchard-3", "198.51.100.30")):
        assert api.post(hosts, json={"hostname": name, "ip_address": ip, "device_type": "cisco_ios"}).status_code == 201
    ref = api.post("/api/sources/sample?provider=cisco_sdwan").json()["org_ref"]
    path = f"/api/sources/{ref}"
    devices = _devices(api, path)
    graph = _fabric_nodes(api)
    for key, field in (("d:unit-4", "system IP"), ("d:unit-3", "name")):
        assert devices[key]["existing"] is None and field in devices[key]["conflict"]
        assert not graph[ref, key]["in_inventory"]
    imported = api.post(f"{path}/import-devices", json={"group_id": group, "device_keys": ["d:unit-5"]}).json()
    assert imported["source_links"] == {"linked": 1, "backfilled": 0}
    assert api.post("/api/sources/link-inventory-hosts").status_code == 200
    # The shared bulk importer also sees interface aliases, which are not
    # present in the picker. A late collision must never become a link.
    local = next(h for h in api.get(hosts).json() if h["hostname"] == "unrelated")
    asyncio.run(db.set_host_ip_aliases(local["id"], local["ip_address"], ["192.0.2.2"]))
    late = api.post(f"{path}/import-devices", json={"group_id": group, "device_keys": ["d:unit-2"]}).json()
    assert late["counts"] == {"added": 0, "skipped": 0, "errors": 1}
    assert "conflict" in late["errors"][0]["error"] and late["source_links"]["linked"] == 0
    for key in ("d:unit-3", "d:unit-4"):
        refused = api.post(f"{path}/import-devices", json={"group_id": group, "device_keys": [key]})
        assert refused.status_code == 409 and "No link" in refused.text
    by_ip = {h["ip_address"]: h for h in api.get(hosts).json()}
    assert len(by_ip) == 3 and by_ip["192.0.2.5"]["source_device_id"] == "d:unit-5"
    for ip in ("192.0.2.4", "198.51.100.30"):
        assert not by_ip[ip].get("source_provider") and not by_ip[ip].get("source_device_id")
        assert by_ip[ip]["device_type"] == "cisco_ios" and by_ip[ip]["effective_monitoring_mode"] == "full"


def test_same_uuid_and_system_ip_in_two_fabrics_only_match_the_importing_source(api, server):
    sample_ref = api.post("/api/sources/sample?provider=cisco_sdwan").json()["org_ref"]
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    key = "d:unit-4"
    assert _build(api, path)["status"] == "completed"
    imported = api.post(f"{path}/import-devices", json={"device_keys": [key], "new_group_name": "Live edges"}).json()
    host_id = imported["added"][0]["id"]
    other = _devices(api, f"/api/sources/{sample_ref}")[key]
    assert other["existing"] is None and "system IP" in other["conflict"]
    graph = _fabric_nodes(api)
    assert graph[ref, key]["id"] == host_id and not graph[sample_ref, key]["in_inventory"]
    # The same UUID in the live fabric stays linked even if both hints change.
    for row in (server.data["edges"][0], server.data["devices"]["data"][3]):
        row.update({"system-ip": "198.51.100.40", "host-name": "renamed"})
    tables = server.data["routes"]
    tables["198.51.100.40"] = tables.pop("192.0.2.4")
    for row in tables["198.51.100.40"]["data"]:
        row["vdevice-name"] = "198.51.100.40"
    assert _build(api, path)["status"] == "completed"
    assert _devices(api, path)[key]["existing"]["host_id"] == host_id
    assert _fabric_nodes(api)[ref, key]["id"] == host_id


def test_changed_login_requires_new_collection_for_listing_and_direct_import(api, server):
    path = _add(api, auto_collect=False)
    old = _build(api, path)["result"]["snapshot_id"]
    listing = f"{path}/importable-devices"
    submit = f"{path}/import-devices"
    hidden = {"device_keys": ["d:unit-5"], "new_group_name": "Hidden edge"}
    assert "d:unit-5" in _devices(api, path)
    server.username = "limited"
    change = {"options": {"username": server.username}}
    server.overrides["login"] = [httpx.Response(401)]
    assert api.put(path, json=change).status_code == 400
    assert api.put(path, json={"collect_interval_seconds": 900}).status_code == 200
    assert api.get(listing).json()["snapshot_id"] == old
    kept = api.post(submit, json={"device_keys": ["d:unit-1"], "new_group_name": "Managers"})
    assert kept.json()["counts"]["added"] == 1

    server.data["edges"].pop()
    server.data["devices"]["data"].pop()
    server.data["sitepartial"]["data"].clear()
    assert api.put(path, json=change).status_code == 200
    topology._SNAPSHOT_CACHE.clear()
    stale = api.get(listing).json()
    assert stale["devices"] == [] and stale["snapshot_id"] is None and "Collect Now" in stale["reason"]
    assert api.post(submit, json=hidden).status_code == 409
    server.overrides["edges"] = [httpx.Response(403)]
    assert _build(api, path)["status"] == "failed"
    assert not _devices(api, path) and api.post(submit, json=hidden).status_code == 409
    assert _build(api, path)["status"] == "completed"
    visible = _devices(api, path)
    assert "d:unit-4" in visible and "d:unit-5" not in visible
    assert api.post(submit, json=hidden).status_code == 400
    added = api.post(submit, json={"device_keys": ["d:unit-4"], "new_group_name": "Visible edge"})
    assert added.json()["counts"]["added"] == 1


def test_secret_destination_and_failed_edit(api, server):
    for changes in ({"api_key": " "}, {"options": {}}, {"base_url": "http://manager.example.com"}):
        assert api.post("/api/sources", json=_body(**changes)).status_code == 400
    path = _add(api)
    for changes in ({"base_url": "https://other.example.com"}, {"options": {"ca_pem": make_key_and_cert()[1]}},
                    {"options": {"ca_pem": "invalid"}}):
        assert api.put(path, json=changes).status_code == 400
    assert not server.calls and api.post(f"{path}/validate").json()["ok"]
    server.password = "incorrect"
    server.overrides["login"] = [httpx.Response(401)]
    edit = api.put(path, json={"name": "Rejected change", "api_key": server.password})
    assert edit.status_code == 400 and "password" in edit.text
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "Orchard"
    server.password = "invented & value"
    assert api.post(f"{path}/validate").json()["ok"]
    server.password = " updated password "
    rotated = api.put(path, json={"api_key": server.password})
    assert rotated.status_code == 200 and server.password not in rotated.text
    assert api.post(f"{path}/validate").json()["ok"]


async def test_scheduler_after_restart_and_overlap(server, monkeypatch):
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    org = await db.create_meraki_org(**_body(auto_collect=True, collect_interval_seconds=900))
    off = await db.create_meraki_org(**_body(name="Off"))
    assert org and off
    topology._running_builds[org["id"]] = "manual"
    assert (await topology.run_scheduled_collections())["started"] == 0
    topology._running_builds.clear()
    counts = await topology.run_scheduled_collections(datetime.now(UTC))
    assert counts["started"] == 1 and not counts["errors"]
    stored = await db.get_meraki_org(org["id"])
    assert stored and source.binding(stored["options"])["managers"] == ["unit-1"]
    assert "unit-1" not in str(stored["options"])
    last = topology._parse_stamp(stored["last_build_at"])
    assert last and not topology.collection_due(stored, last + timedelta(minutes=14))
    assert topology.collection_due(stored, last + timedelta(minutes=16))
    assert not await db.list_meraki_snapshots(off["id"]) and server.logins == 1


def test_sample_reload_and_live_collision(api, server):
    url = "/api/sources/sample?provider=cisco_sdwan"
    demo = api.post(url).json()
    assert demo["summary"]["devices"] == 5
    assert api.post(url).json()["org_ref"] == demo["org_ref"]
    row = next(r for r in api.get("/api/topology/sources").json()["sources"] if r["type"] == "cisco_sdwan")
    assert row["demo"] and not row["can_collect"] and not row["next_collection_at"]
    path = f"/api/sources/{demo['org_ref']}"
    assert len(api.get(f"{path}/importable-devices").json()["devices"]) == 5
    assert api.delete(path).status_code == 200
    _add(api, name=topology.SAMPLE_SDWAN_NAME)
    assert api.post(url).status_code == 409 and not server.calls


def test_viewer_cannot_change_login_or_import(api, server):
    path = _add(api)
    viewer = user_client(api, "fabric-viewer", features=["topology"])
    assert viewer.put(path, json={"name": "Changed"}).status_code == 403
    assert viewer.post(f"{path}/validate").status_code == 403
    assert viewer.post(f"{path}/import-devices", json={"device_keys": ["d:unit-4"], "group_id": 1}).status_code == 403
    assert viewer.delete(path).status_code == 403
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "Orchard" and not server.calls
