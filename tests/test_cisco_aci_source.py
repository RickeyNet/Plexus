"""Cisco ACI in Sources: real API and storage with an offline APIC transport."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
from fastapi import HTTPException
from netcontrol.integrations.cisco_aci import client, metrics, sample, source
from netcontrol.integrations.cisco_aci.normalize import build_snapshot
from netcontrol.routes import entity_values, monitoring, net_guard, software, state, topology_availability, topology_sla

from mcp_helpers import admin_client, user_client
from source_build_wait import wait_for_build
from test_cisco_aci_collection import Apic, error


@pytest.fixture
def server(monkeypatch):
    apic = Apic()

    def connect(address, **kwargs):
        session = client.CiscoAciClient(address, transport=httpx.MockTransport(apic.handle), **kwargs)
        # Skip pacing on this transport only, not the app's event loop.
        session._interval = session._pacer._min_interval = 0
        return session

    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [(None, None, None, "", ("192.0.2.1", 0))])
    monkeypatch.setattr(client, "_origin_lease", lambda origin: apic.lease)
    monkeypatch.setattr(topology, "CiscoAciClient", connect)
    monkeypatch.setattr(topology, "_running_builds", {})
    monkeypatch.setattr(topology, "_SNAPSHOT_CACHE", {})
    return apic


@pytest.fixture
def api(monkeypatch, request, server):
    return admin_client(monkeypatch, request)


def _body(**changes):
    return {
        "provider": "cisco_aci", "name": "East fabric", "base_url": sample.APIC_URL,
        "options": {"username": "observer"}, "api_key": "invented value", "auto_collect": False, **changes,
    }


def _add(api, **changes):
    result = api.post("/api/sources", json=_body(**changes))
    assert result.status_code == 201, result.text
    org = result.json()["org"]
    assert "invented value" not in result.text and org["has_api_key"]
    assert org["options"] == {"username": "observer", "ca_pem": ""}
    return f"/api/sources/{org['id']}"


def _collect(api, path):
    started = api.post(f"{path}/build")
    assert started.status_code == 202, started.text
    return wait_for_build(api, started.json()["job_id"])


def test_aci_source_lifecycle(api, server):
    path = _add(api, options={"username": "observer", "verify_tls": False, "_binding": "ignored", "_access_revision": 7})
    assert api.post(f"{path}/validate").json()["ok"]
    assert not api.get(f"{path}/importable-devices").json()["devices"]
    edited = api.put(path, json={"name": "Orchard", "options": {"username": "observer"}, "api_key": "",
                                 "collect_interval_seconds": 900}).json()["org"]
    assert edited["collect_interval_seconds"] == 900 and edited["has_api_key"]
    assert "_binding" not in api.get("/api/sources").text
    job = _collect(api, path)
    assert job["status"] == "completed", job
    snapshot = f"/api/sources/snapshots/{job['result']['snapshot_id']}"
    data = api.get(f"{snapshot}/data").json()
    assert data["provider"] == "cisco_aci" and data["org"]["name"] == "Orchard"
    assert all(word not in str(data) for word in ("invented value", "invented-session", "_binding"))
    assert api.get("/api/topology").status_code == 200
    devices = api.get(f"{path}/importable-devices").json()["devices"]
    assert {d["key"] for d in devices} == {sample.CONTROLLER, sample.LEAF, sample.SPINE}
    assert {d["platform"] for d in devices} == {"aci-apic", "aci-switch"}
    assert all(not any(d["capabilities"].values()) for d in devices)
    keys = [sample.LEAF, sample.CONTROLLER]
    imported = api.post(f"{path}/import-devices", json={"device_keys": keys, "new_group_name": "East"}).json()
    assert imported["counts"] == {"added": 2, "skipped": 0, "errors": 0}
    group = imported["group"]["id"]
    hosts = api.get(f"/api/inventory/{group}/hosts").json()
    assert {h["source_device_id"] for h in hosts} == set(keys)
    assert all(h["source_provider"] == "cisco_aci" and h["effective_monitoring_mode"] == "source" for h in hosts)
    again = api.post(f"{path}/import-devices", json={"device_keys": keys, "group_id": group})
    assert again.json()["counts"]["skipped"] == 2
    assert api.delete(path).status_code == 200
    assert api.get(snapshot).status_code == api.post(f"{path}/validate").status_code == 404
    assert len(api.get(f"/api/inventory/{group}/hosts").json()) == 2
    assert server.pages("logout") == [0, 0]


@pytest.mark.parametrize("reason,words", [
    ("password", "user name or password"), ("certificate", "certificate is not trusted"),
    ("permission", "permission to read infraCont"),
])
def test_aci_login_and_build_errors(api, server, reason, words):
    path = _add(api)
    if reason == "certificate":
        server.overrides["login"] = [httpx.ConnectError("certificate_verify_failed private detail") for _ in range(2)]
    elif reason == "password":
        server.overrides["login"] = [error("401", "private detail"), httpx.Response(401)]
    else:
        server.overrides["infraCont"] = [error("403", "private detail"), httpx.Response(403)]
    check = api.post(f"{path}/validate").json()
    assert not check["ok"] and check["reason"] == reason and words in check["message"]
    job = _collect(api, path)
    assert job["status"] == "failed" and job["error"] == check["message"]
    assert all(word not in str([check, job]) for word in ("private detail", "invented value", "invented-session"))
    assert api.get("/api/sources").json()["orgs"][0]["last_build_message"] == job["error"]


def test_optional_right_is_a_named_warning(api, server):
    path = _add(api)
    server.overrides["fabricPathEp"] = [error("403", "private detail") for _ in range(2)]
    check = api.post(f"{path}/validate").json()
    assert check["ok"] and "permission to read fabricPathEp" in check["message"]
    job = _collect(api, path)
    assert job["status"] == "partial"
    warnings = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/warnings")
    assert "permission to read fabricPathEp" in warnings.text and "private detail" not in warnings.text
    assert len(api.get(f"{path}/importable-devices").json()["devices"]) == 3


def test_aci_edit_checks_identity_and_invalidates_old_imports(api, server):
    path = _add(api)
    snapshot = _collect(api, path)["result"]["snapshot_id"]
    assert api.get("/api/topology").status_code == 200
    assert api.put(path, json={"base_url": "https://other.example.com"}).status_code == 400
    assert api.put(path, json={"options": {"ca_pem": "not a certificate"}}).status_code == 400
    server.password = "rejected"
    server.overrides["login"] = [httpx.Response(401)]
    failed = api.put(path, json={"api_key": server.password, "name": "Changed"})
    assert failed.status_code == 400 and "password" in failed.text
    server.password = "invented value"
    assert api.post(f"{path}/validate").json()["ok"]
    server.data["fabricNode"][0]["serial"] = "OTHER"
    rejected = api.put(path, json={"api_key": "invented value", "name": "Changed"})
    assert rejected.status_code == 400 and "fabric" in rejected.text
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "East fabric"
    assert api.get(f"{path}/importable-devices").json()["snapshot_id"] == snapshot
    server.data = sample.sample_data()
    server.password = " rotated value "
    changed = api.put(path, json={"api_key": server.password})
    assert changed.status_code == 200 and server.password not in changed.text
    assert api.get(f"/api/sources/snapshots/{snapshot}/data").status_code == 404
    assert not api.get(f"{path}/importable-devices").json()["devices"]
    stale = api.post(f"{path}/import-devices", json={"device_keys": [sample.LEAF], "new_group_name": "Old"})
    assert stale.status_code == 409 and "Collect Now" in stale.text
    assert _collect(api, path)["status"] == "completed"
    assert api.get(f"{path}/importable-devices").json()["devices"]


def test_aci_narrower_login_retires_monitoring_even_on_partial_read(api, server):
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    summary = f"/api/availability/topology/summary?provider=cisco_aci&org_ref={ref}"
    snapshot_id = _collect(api, path)["result"]["snapshot_id"]
    old = api.get(f"/api/sources/snapshots/{snapshot_id}/data").json()
    scores = f"/api/availability/topology/metrics?provider=cisco_aci&org_ref={ref}&entity_type=health&entity_id=topology"
    assert api.get(scores).json()["values"][0]["samples"][0]["value"] == 99
    body = {"device_keys": [sample.LEAF], "new_group_name": "Keep inventory"}
    group = api.post(f"{path}/import-devices", json=body).json()["group"]["id"]
    assert api.put(path, json={"collect_interval_seconds": 900}).status_code == 200
    assert sample.LEAF in {e["entity_id"] for e in api.get(summary).json()["entities"]}
    server.username = "limited"
    server.data["fabricNode"] = [n for n in server.data["fabricNode"] if n["dn"] != sample.LEAF]
    assert api.put(path, json={"options": {"username": server.username}}).status_code == 200
    assert api.get(summary).json()["entities"] == []
    # A worker finishing its post-snapshot steps late cannot undo the edit.
    api.raw.portal.call(topology._availability_changed, "cisco_aci", ref, old, f"snapshot:{snapshot_id}")
    assert api.get(summary).json()["entities"] == []
    assert api.get(scores).json()["values"] == []
    server.overrides["fabricPathEp"] = [error("403", "restricted")]
    assert _collect(api, path)["status"] == "partial"
    visible = api.get(summary).json()["entities"]
    assert {e["entity_id"] for e in visible if e["entity_type"] != "health"} == {sample.CONTROLLER, sample.SPINE}
    assert "border-leaf" not in str(visible)
    host, = api.get(f"/api/inventory/{group}/hosts").json()
    assert host["source_device_id"] == sample.LEAF and host["source_org_ref"] == ref


@pytest.mark.parametrize("change", ["login", "delete"])
def test_aci_access_retires_software_and_rejects_delayed_refresh(api, server, monkeypatch, change):
    path = _add(api)
    portal = api.raw.portal
    assert _collect(api, path)["status"] == "completed"
    advisory = {"advisory_id": "example-aci", "platform": "aci-switch", "affected_versions": ["16.1(2a)"]}
    assert api.post("/api/software/advisories", json=advisory).status_code == 201
    url = "/api/software/overview"
    overview = api.get(url).json()  # Prime the unrestricted cache.
    leaf = next(d["device_key"] for d in overview["devices"] if d["name"] == "border-leaf")
    assert any(a["device_key"] == leaf for a in overview["alerts"])
    paused, resume = asyncio.Event(), asyncio.Event()
    collect = software.collect_software_entries

    async def delayed():
        entries = await collect()
        assert any(d["device_key"] == leaf for d in entries)
        paused.set()
        await asyncio.wait_for(resume.wait(), 20)
        return entries

    with monkeypatch.context() as patch:
        patch.setattr(software, "collect_software_entries", delayed)
        task = portal.start_task_soon(software.refresh_software)
        try:
            portal.call(asyncio.wait_for, paused.wait(), 10)
            if change == "login":
                server.username = "limited"
                server.data["fabricNode"] = [n for n in server.data["fabricNode"] if n["dn"] != sample.LEAF]
                assert api.put(path, json={"options": {"username": server.username}}).status_code == 200
            else:
                assert api.delete(path).status_code == 200
            retired = api.get(url).json()
            assert not retired["devices"] and not retired["alerts"]
            assert not software._psirt_targets(portal.call(db.list_software_versions))
            history, = portal.call(db.get_software_history, leaf)
            assert history["seen_until"] and history["version"] == "16.1(2a)"
        finally:
            portal.call(resume.set)
        with pytest.raises(HTTPException) as error:
            task.result(timeout=10)
        assert error.value.status_code == 409
    assert not portal.call(db.list_software_versions) and not portal.call(db.list_software_alerts)
    if change == "login":
        _collect(api, path)
        fresh = api.get(url).json()
        assert len(fresh["devices"]) == 2 and all(d["device_key"] != leaf for d in fresh["devices"])


def test_aci_unreachable_is_unknown_and_does_not_clear_an_outage(api, server):
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    summary = f"/api/availability/topology/summary?provider=cisco_aci&org_ref={ref}"
    assert _collect(api, path)["status"] == "completed"
    server.data["tunnelIf"][0]["operSt"] = "down"
    assert _collect(api, path)["status"] == "completed"
    key = f"topo:cisco_aci:{ref}:tunnel:{server.data['tunnelIf'][0]['dn']}"

    def open_keys():
        return set(api.raw.portal.call(db.list_open_monitoring_alert_keys, None))

    assert key in open_keys()
    server.overrides["login"] = [httpx.ConnectError("unreachable") for _ in range(2)]
    assert not api.post(f"{path}/validate").json()["ok"]
    assert api.get(summary).json()["down"] == 1  # a login check isn't a collection
    assert _collect(api, path)["status"] == "failed"
    rows = api.get(summary).json()["entities"]
    assert {r["current_state"] for r in rows} == {"unknown"}
    assert {k for k in open_keys() if k.startswith(f"topo:cisco_aci:{ref}:")} == {key}
    server.data["tunnelIf"][0]["operSt"] = "up"
    assert _collect(api, path)["status"] == "completed"
    assert key not in open_keys()


async def _record_aci(ref, raw, hour):
    return await topology_availability.record_snapshot_states(
        "cisco_aci", ref, build_snapshot(raw), now=f"2026-12-01 {hour:02d}:00:00",
    )


async def test_aci_uptime_outage_and_scheduled_sla():
    ref = (await db.create_meraki_org(**_body()))["id"]
    raw = sample.build_sample_raw()
    link = raw["fabricLink"][0]["dn"]
    target = await db.create_sla_target(
        "Fabric uptime", "uptime", 90, 80, provider="cisco_aci", org_ref=ref, window_days=1,
    )
    await _record_aci(ref, raw, 0)
    raw["l1PhysIf"][1]["adminSt"] = "down"
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    assert not (await _record_aci(ref, raw, 1))["alerts"]
    raw["l1PhysIf"][1]["adminSt"] = "up"
    await _record_aci(ref, raw, 2)
    state_key = f"topo:cisco_aci:{ref}:link:{link}"
    assert state_key in await db.list_open_monitoring_alert_keys(None)
    raw["ethpmPhysIf"][1]["operSt"] = "up"
    await _record_aci(ref, raw, 3)
    assert state_key not in await db.list_open_monitoring_alert_keys(None)
    now = "2026-12-01 04:00:00"
    outage, = await db.get_topology_outages("cisco_aci", ref, "link", link, now=now)
    assert outage["duration_seconds"] == 3600 and not outage["ongoing"]
    await monitoring.run_sla_cycle(datetime(2026, 12, 1, 4, tzinfo=UTC))
    rows = await db.get_topology_sla_compliance(provider="cisco_aci", org_ref=ref, target_id=target)
    assert {r["entity_type"] for r in rows} == {"device", "link", "uplink", "peering", "tunnel"}
    failed, = [r for r in rows if r["status"] == "breach"]
    assert failed["entity_id"] == link and failed["value"] == pytest.approx(66.667)
    sla_key = f"sla:topo:{target}:cisco_aci:{ref}:link:{link}"
    assert sla_key in await db.list_open_monitoring_alert_keys(None)
    await monitoring.run_sla_cycle(datetime(2026, 12, 2, 4, tzinfo=UTC))
    assert sla_key not in await db.list_open_monitoring_alert_keys(None)


@pytest.mark.parametrize("change", ["login", "delete"])
@pytest.mark.parametrize("stage", ["collection", "sla"])
def test_aci_access_changed_before_publication(api, server, monkeypatch, stage, change):
    """Pause a different worker after its read, then invalidate its access via Sources."""
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    portal = api.raw.portal
    raw = sample.build_sample_raw()
    portal.call(_record_aci, ref, raw, 0)
    raw["tunnelIf"][0]["operSt"] = "down"
    raw["fabricHealthTotal"][0]["cur"] = "0"
    paused, resume = asyncio.Event(), asyncio.Event()
    if stage == "sla":
        portal.call(_record_aci, ref, raw, 1)
        target = api.post("/api/sla/targets", json={
            "name": "Tunnel uptime", "provider": "cisco_aci", "org_ref": ref, "entity_type": "tunnel",
            "metric": "uptime", "window_days": 1, "target_value": 99, "warning_value": 95,
        }).json()["id"]
        module, function = topology_sla, "_entities"
    else:
        portal.call(db.create_alert_rule, "Low fabric score", metrics.FABRIC, "threshold", "<", 80)
        module, function = db, "apply_topology_entity_states"
    original = getattr(module, function)

    async def pause(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not paused.is_set():
            assert result if stage == "sla" else result["alerts"]
            paused.set()
            await asyncio.wait_for(resume.wait(), 20)
        return result

    monkeypatch.setattr(module, function, pause)
    expected_status, expected_history = [], []
    if stage == "sla":
        targets = [portal.call(db.get_sla_target, target)]
        task = portal.start_task_soon(
            topology_sla.evaluate_topology_sla_targets, targets, datetime(2026, 12, 1, 3, tzinfo=UTC),
        )
    else:
        task = portal.start_task_soon(_record_aci, ref, raw, 1)
    try:
        portal.call(asyncio.wait_for, paused.wait(), 10)
        if change == "delete":
            assert api.delete(path).status_code == 200
        else:
            server.username = "limited"
            server.data["healthInst"] = []
            assert api.put(path, json={"options": {"username": server.username}}).status_code == 200
            # Same tunnel and fabric IDs under the new login: matching IDs
            # alone must not validate the older breach or zero score.
            assert _collect(api, path)["status"] == "completed"
            if stage == "sla":
                fresh = portal.call(
                    topology_sla.evaluate_topology_sla_targets, targets, datetime.now(UTC) + timedelta(minutes=1),
                )
                assert fresh["met"] == 1
                expected_status = portal.call(db.get_topology_sla_compliance, "cisco_aci", ref)
                expected_history = portal.call(db.get_topology_sla_compliance_history, target)
                assert expected_status and expected_history
    finally:
        portal.call(resume.set)
    stale = task.result(timeout=10)
    assert stale["evaluated" if stage == "sla" else "tracked"] == 0
    assert not [k for k in portal.call(db.list_open_monitoring_alert_keys, None) if f":cisco_aci:{ref}:" in k]
    assert portal.call(db.get_topology_sla_compliance, "cisco_aci", ref) == expected_status
    if stage == "sla":
        assert portal.call(db.get_topology_sla_compliance_history, target) == expected_history


@pytest.mark.parametrize("family,index,metric,entity", [
    ("fabricHealthTotal", 0, metrics.FABRIC, "topology"),
    ("healthInst", 0, metrics.TENANT_SCORE, sample.TENANT),
    ("healthInst", 1, metrics.EPG_SCORE, sample.EPG),
])
async def test_aci_score_history_rule_restart_gap_and_recovery(family, index, metric, entity):
    ref = (await db.create_meraki_org(**_body()))["id"]
    rule = await db.create_alert_rule("Poor health", metric, operator="<", value=80, consecutive=2)
    key = f"topo:cisco_aci:{ref}:health:{entity}:rule:{rule}"
    raw = sample.build_sample_raw()
    raw["healthInst"].append({"dn": sample.EPG + "/cep-sample/health", "cur": "0"})
    row = raw[family][index]
    row["cur"] = "70"
    await _record_aci(ref, raw, 0)
    assert key not in await db.list_open_monitoring_alert_keys(None)
    entity_values._RULE_STATES.clear()  # simulate a restart between the two bad readings
    row["cur"] = "0"
    await _record_aci(ref, raw, 1)
    assert {k for k in await db.list_open_monitoring_alert_keys(None) if ":rule:" in k} == {key}
    await _record_aci(ref, sample.build_sample_raw(), 0)  # delayed old collection cannot clear it
    assert key in await db.list_open_monitoring_alert_keys(None)
    row["cur"] = "101"
    await _record_aci(ref, raw, 2)
    await _record_aci(ref, {**raw, family: None}, 3)
    assert key in await db.list_open_monitoring_alert_keys(None)
    row["cur"] = "100"
    await _record_aci(ref, raw, 4)
    assert key not in await db.list_open_monitoring_alert_keys(None)
    history = await db.get_topology_entity_value_history("cisco_aci", ref, "health", entity, now="2026-12-01 05:00:00")
    assert [s["value"] for s in history[metric]["samples"]] == [70, 0, None, None, 100]
    assert history[metric]["daily"][0]["samples"] == 3
    assert not await db.get_topology_outages("cisco_aci", ref, now="2026-12-01 05:00:00")


@pytest.mark.parametrize("same_fabric", [True, False])
def test_aci_setup_joins_scheduled_first_read(api, server, monkeypatch, same_fabric):
    """Pause the scheduled read after it saw no pin, then let validation pin first."""
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": False, "interval_seconds": 3600})
    path = _add(api, auto_collect=True)
    started, resume = asyncio.Event(), asyncio.Event()
    check = topology.aci_collector.check_access
    collect = topology.aci_collector.collect_cisco_aci
    tasks = []

    async def overlap(*args, **kwargs):
        result = await check(*args, **kwargs)
        state.SOURCE_COLLECTION_SYNC_CONFIG["enabled"] = True
        tasks.append(asyncio.create_task(topology.run_scheduled_collections()))
        await asyncio.wait_for(started.wait(), 10)
        return result

    async def pause(client, progress=None, **kwargs):
        if progress is not None:
            assert kwargs["binding"] is None
            started.set()
            await asyncio.wait_for(resume.wait(), 10)
        return await collect(client, progress, **kwargs)

    monkeypatch.setattr(topology.aci_collector, "check_access", overlap)
    monkeypatch.setattr(topology.aci_collector, "collect_cisco_aci", pause)
    try:
        assert api.post(f"{path}/validate").json()["ok"]
        joined = api.post(f"{path}/build")
        assert joined.status_code == 202
        job_id = joined.json()["job_id"]
        assert job_id == topology._running_builds[int(path.rsplit("/", 1)[1])]
        if not same_fabric:
            server.data["fabricNode"][0]["serial"] = "OTHER"
    finally:
        api.raw.portal.call(resume.set)
    job = wait_for_build(api, job_id)
    assert len(tasks) == 1
    if same_fabric:
        assert job["status"] == "completed", job
        assert len(api.get(f"{path}/importable-devices").json()["devices"]) == 3
        assert api.get("/api/sources").json()["orgs"][0]["last_build_status"] == "success"
    else:
        assert job["status"] == "failed" and "changed" in job["error"]
        assert not api.get(f"{path}/importable-devices").json()["devices"]


def test_aci_import_excludes_duplicate_and_reserved_addresses(api, server):
    path = _add(api)
    controller, leaf, spine = server.data["fabricNode"]
    controller["address"] = "0.0.0.0"
    leaf["address"] = spine["address"]
    assert _collect(api, path)["status"] == "completed"
    picker = api.get(f"{path}/importable-devices").json()
    assert not picker["devices"] and "unique" in picker["reason"]
    body = {"device_keys": [sample.LEAF], "new_group_name": "Ambiguous"}
    assert api.post(f"{path}/import-devices", json=body).status_code == 400


async def test_aci_schedule_restart_and_stale_build(server, monkeypatch):
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    org = await db.create_meraki_org(**_body(auto_collect=True, collect_interval_seconds=900))
    off = await db.create_meraki_org(**_body(name="Off"))
    topology._running_builds[org["id"]] = "manual"
    assert (await topology.run_scheduled_collections())["started"] == 0
    topology._running_builds.clear()
    counts = await topology.run_scheduled_collections()
    assert counts["started"] == 1 and not counts["errors"]
    stored = await db.get_meraki_org(org["id"])
    assert source.binding(stored["options"])["controllers"] == ["SAMPLE-C1"]
    assert "SAMPLE-C1" not in str(stored["options"]) and not await db.list_meraki_snapshots(off["id"])
    last = topology._parse_stamp(stored["last_build_at"])
    assert not topology.collection_due(stored, last + timedelta(minutes=14))
    topology._SNAPSHOT_CACHE.clear()
    server.data["fabricNode"][0]["serial"] = "OTHER"
    counts = await topology.run_scheduled_collections(last + timedelta(minutes=16))
    assert counts["started"] == counts["errors"] == 1
    with pytest.raises(db.MerakiOrgChanged):
        await db.create_meraki_snapshot(org["id"], {}, expected=stored)
    assert len(await db.list_meraki_snapshots(org["id"])) == 1


def test_aci_sample_reload_and_conflicting_fabrics(api, server):
    url = "/api/sources/sample?provider=cisco_aci"
    demo = api.post(url).json()
    assert demo["summary"]["devices"] == 3 and api.post(url).json()["org_ref"] == demo["org_ref"]
    row = next(r for r in api.get("/api/topology/sources").json()["sources"] if r["type"] == "cisco_aci")
    assert row["demo"] and not row["can_collect"] and not row["next_collection_at"]
    path = f"/api/sources/{demo['org_ref']}"
    assert api.put(path, json={"api_key": "invented value"}).status_code == 400
    body = {"device_keys": [sample.SPINE], "new_group_name": "Demo"}
    assert api.post(f"{path}/import-devices", json=body).json()["counts"]["added"] == 1
    assert api.delete(path).status_code == 200
    live = _add(api, name=topology.SAMPLE_ACI_NAME)
    assert api.post(url).status_code == 409 and not server.calls
    assert _collect(api, live)["status"] == "completed"
    collision = api.post(f"{live}/import-devices", json={**body, "new_group_name": "Live"})
    assert collision.status_code == 409 and "No link" in collision.text


def test_aci_map_contracts_and_html_export(api, server, tmp_path, monkeypatch):
    from netcontrol.integrations.pathtrace import offline

    from test_path_trace import _export_data, _fake_pyodide, _subnet_pick, _unpack
    from viewer_harness import run_viewer

    path = _add(api)
    assert _collect(api, path)["status"] == "completed"
    graph = api.get("/api/topology").json()
    ids = {node["meraki"]["node_id"]: node["id"] for node in graph["nodes"]
           if (node.get("meraki") or {}).get("provider") == "cisco_aci"}
    leaf, spine, web, backend, routed, bridged = (
        ids[key] for key in (sample.LEAF, sample.SPINE, sample.EPG, sample.BACKEND, sample.ROUTED, sample.BRIDGED)
    )
    links = {(e["from"], e["to"]): e for e in graph["edges"] if e.get("provider") == "cisco_aci"}
    assert set(links) == {(leaf, spine), (web, leaf), (backend, leaf), (routed, leaf), (bridged, leaf)}
    assert links[leaf, spine]["protocol"] == "fabric" and links[leaf, spine]["source_interface"] == "eth1/49"
    assert links[web, leaf]["target_interface"] == "eth1/6" and "static binding" in links[web, leaf]["label"]
    assert links[bridged, leaf]["status"] == "unknown"  # protected pair, not a physical member
    params = {"source": sample.WEB_IP, "destination": sample.BACKEND_IP, "protocol": "tcp", "port": 443}
    allowed = api.get("/api/topology/path", params=params).json()
    assert allowed["verdict"] == "allowed", allowed
    assert [h["node"] for h in allowed["request"]["hops"]] == [web, leaf, backend]
    assert [h["node"] for h in allowed["reply"]["hops"]] == [backend, leaf, web]
    assert "WebAccess" in str(allowed["request"]["hops"][1]["items"])
    blocked = api.get("/api/topology/path", params={**params, "port": 22}).json()
    assert blocked["verdict"] == "blocked" and "No contract term" in blocked["summary"]
    outside = api.get("/api/topology/path", params={**params, "destination": "203.0.113.9"}).json()
    assert [h["node"] for h in outside["request"]["hops"]] == [web, leaf, routed]
    assert outside["verdict"] == "unknown" and "return path" in outside["summary"]

    _fake_pyodide(tmp_path, monkeypatch)
    query = {"traffic": {"protocol": "tcp", "port": 443}, "picks": [
        _subnet_pick(api, sample.WEB_IP, sample.EPG), _subnet_pick(api, sample.BACKEND_IP, sample.BACKEND),
    ]}
    page = api.get("/api/topology/export.html", params={"path": json.dumps(query)})
    exported = _export_data(page)
    assert {s["cidr"] for s in exported["subnets"] if s["node_id"] in (web, backend)} == {
        sample.WEB_IP + "/32", sample.BACKEND_IP + "/32",
    }
    leg = exported["path"]["legs"][0]["forward"]
    assert leg["verdict"] == "allowed"
    edges = {e["gid"]: e["id"] for e in exported["edges"]}
    assert [h["edge"] for h in leg["request"]["hops"]] == [
        None, edges[links[web, leaf]["id"]], edges[links[backend, leaf]["id"]],
    ]
    assert "netcontrol/integrations/pathtrace/aci.py" in json.loads(_unpack(page.text, "tracer-modules"))
    trace = offline.build(json.loads(_unpack(page.text, "tracer-inputs"))).trace
    assert trace(**params)["verdict"] == "allowed"
    assert trace(**{**params, "port": 22})["verdict"] == "blocked"

    # Enter an unowned address in the actual viewer, then give its request
    # to the offline session with this file's inputs and remapped links.
    address = "203.0.113.9"
    asked = run_viewer(page.text, tmp_path, [{"enter": address}])["asked"]
    request, = (r for r in asked if r["source"] == sample.WEB_IP and r.get("destination") == address)
    assert request["source_node"] == web and request["destination_node"] is None
    inputs = tmp_path / "inputs.json"
    inputs.write_bytes(_unpack(page.text, "tracer-inputs"))
    offline_leg = json.loads(offline.open_session(str(inputs))(json.dumps(request)))
    assert offline_leg["verdict"] == "unknown" and "return path" in offline_leg["summary"]
    assert [h["node"] for h in offline_leg["request"]["hops"]] == [web, leaf, routed]
    assert offline_leg["request"]["hops"][-1]["edge"] == edges[links[routed, leaf]["id"]]

    # A file with only the saved trace must restore that same leg too.
    query["picks"][1] = {"key": f"i:{address}", "label": address, "address": address}
    saved = api.get("/api/topology/export.html", params={"path": json.dumps(query), "engine": "0"})
    embedded = _export_data(saved)["path"]
    assert embedded["picks"][1]["node"] is None and embedded["picks"][1]["address"] == address
    saved_leg = embedded["legs"][0]["forward"]
    assert saved_leg["verdict"] == "unknown" and "return path" in saved_leg["summary"]
    assert [h["node"] for h in saved_leg["request"]["hops"]] == [web, leaf, routed]
    shown, = run_viewer(saved.text, tmp_path, [{"look": True}])["seen"]
    assert "L3Out Transit" in shown["text"] and address in shown["text"]


def test_aci_viewer_cannot_change_login_or_import(api, server):
    path = _add(api)
    reader = user_client(api, "aci-reader", features=["topology"])
    assert reader.post(f"{path}/validate").status_code == 403
    assert reader.put(path, json={"name": "Changed"}).status_code == 403
    assert reader.post(f"{path}/import-devices", json={"device_keys": [sample.LEAF], "group_id": 1}).status_code == 403
    assert reader.delete(path).status_code == 403
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "East fabric" and not server.calls
