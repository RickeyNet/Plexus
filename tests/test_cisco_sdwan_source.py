"""Cisco Catalyst SD-WAN in Sources, using the offline Manager wire fixture."""

import asyncio
import ssl
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.cisco_sdwan import client, sample, source
from netcontrol.integrations.software.versions import snapshot_devices
from netcontrol.routes import net_guard, state

from mcp_helpers import admin_client, user_client
from saml_fake import make_key_and_cert
from source_build_wait import wait_for_build
from test_cisco_sdwan_collection import Manager


@pytest.fixture
def server(monkeypatch):
    manager = Manager()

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


def _devices(api, path):
    return {d["key"]: d for d in api.get(f"{path}/importable-devices").json()["devices"]}


def _fabric_nodes(api):
    return {
        (n["meraki"]["org_ref"], n["meraki"]["node_id"]): n
        for n in api.get("/api/topology").json()["nodes"]
        if (n.get("meraki") or {}).get("provider") == "cisco_sdwan"
    }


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
