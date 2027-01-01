"""Cisco ACI in Sources: real API and storage with an offline APIC transport."""

import asyncio
from datetime import timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
from netcontrol.integrations.cisco_aci import client, sample, source
from netcontrol.routes import net_guard, state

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
    server.overrides["fabricPathEp"] = [error("403", "restricted")]
    assert _collect(api, path)["status"] == "partial"
    visible = api.get(summary).json()["entities"]
    assert {e["entity_id"] for e in visible} == {sample.CONTROLLER, sample.SPINE}
    assert "border-leaf" not in str(visible)
    host, = api.get(f"/api/inventory/{group}/hosts").json()
    assert host["source_device_id"] == sample.LEAF and host["source_org_ref"] == ref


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


def test_aci_viewer_cannot_change_login_or_import(api, server):
    path = _add(api)
    reader = user_client(api, "aci-reader", features=["topology"])
    assert reader.post(f"{path}/validate").status_code == 403
    assert reader.put(path, json={"name": "Changed"}).status_code == 403
    assert reader.post(f"{path}/import-devices", json={"device_keys": [sample.LEAF], "group_id": 1}).status_code == 403
    assert reader.delete(path).status_code == 403
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "East fabric" and not server.calls
