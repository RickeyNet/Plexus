"""F5 BIG-IP through Sources, with the collector's invented iControl REST server."""

from __future__ import annotations

import ssl
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.meraki_topology as topology
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.bigip import sample
from netcontrol.integrations.bigip.client import BigIpClient
from netcontrol.integrations.software.versions import snapshot_devices

from mcp_helpers import admin_client, user_client
from saml_fake import make_key_and_cert
from source_build_wait import wait_for_build
from test_bigip_collection import _FakeBigIp


@pytest.fixture
def server(monkeypatch):
    fake = _FakeBigIp()

    def connect(base_url, **kwargs):
        return BigIpClient(
            base_url, transport=httpx.MockTransport(fake.handler), requests_per_second=1000, **kwargs
        )

    monkeypatch.setattr(topology, "BigIpClient", connect)
    monkeypatch.setattr(topology, "_running_builds", {})
    topology._SNAPSHOT_CACHE.clear()
    return fake


@pytest.fixture
def api(monkeypatch, request, server):
    return admin_client(monkeypatch, request)


def _body(**changes):
    return {
        "name": "East pair",
        "provider": "bigip",
        "base_url": sample.BIGIP_URL,
        "api_key": sample.SAMPLE_PASSWORD,
        "options": {"username": sample.SAMPLE_USERNAME},
        "auto_collect": False,
        **changes,
    }


def _add(api, **changes):
    created = api.post("/api/sources", json=_body(**changes))
    assert created.status_code == 201, created.text
    assert sample.SAMPLE_PASSWORD not in created.text
    return created.json()["org"]


def _build(api, path):
    started = api.post(f"{path}/build")
    assert started.status_code == 202, started.text
    return wait_for_build(api, started.json()["job_id"])


def test_add_check_edit_collect_import_and_remove(api, server):
    org = _add(api, options={"username": sample.SAMPLE_USERNAME, "verify_tls": False, "password": "ignored"})
    assert org["has_api_key"] and org["provider"] == "bigip"
    assert org["options"] == {"username": sample.SAMPLE_USERNAME, "login_provider": "tmos", "ca_pem": ""}
    path = f"/api/sources/{org['id']}"
    assert api.post(f"{path}/validate").json()["ok"]
    assert not server.tokens
    assert sample.SAMPLE_PASSWORD not in api.get("/api/sources").text
    edited = api.put(path, json={"name": "West pair", "collect_interval_seconds": 900, "api_key": ""})
    assert edited.json()["org"]["collect_interval_seconds"] == 900
    assert api.post(f"{path}/validate").json()["ok"]
    assert api.get(f"{path}/importable-devices").json()["devices"] == []

    job = _build(api, path)
    assert job["status"] == "completed", job
    snapshot = f"/api/sources/snapshots/{job['result']['snapshot_id']}"
    data = api.get(f"{snapshot}/data").json()
    assert data["provider"] == "bigip" and data["org"]["name"] == "West pair"
    assert len(data["bigip"]["pools"]) == 3 and len(data["bigip"]["virtual_servers"]) == 5
    assert not server.tokens and "TOKEN-" not in str(data) and sample.SAMPLE_PASSWORD not in str(data)
    entities = extract_entity_states("bigip", org["id"], data)
    assert [e.state for e in entities if e.entity_type == "device"] == ["up", "up"]
    assert {e.entity_type for e in entities} == {"device", "link", "service", "certificate"}
    assert [(d["platform"], d["version"]) for d in snapshot_devices(data, "bigip")] == [
        ("bigip", sample.SAMPLE_VERSION), ("bigip", sample.SAMPLE_VERSION)
    ]
    assert api.get("/api/topology").status_code == 200
    devices = api.get(f"{path}/importable-devices").json()["devices"]
    assert [d["ip"] for d in devices] == ["192.0.2.11", "192.0.2.12"]
    assert all(d["device_type"] == "icmp_only" and not d["existing"] for d in devices)
    keys = [d["key"] for d in devices]
    result = api.post(f"{path}/import-devices", json={"device_keys": keys, "new_group_name": "Pair"}).json()
    assert result["counts"] == {"added": 2, "skipped": 0, "errors": 0}
    group = result["group"]["id"]
    again = api.post(f"{path}/import-devices", json={"device_keys": keys, "group_id": group})
    assert again.json()["counts"] == {"added": 0, "skipped": 2, "errors": 0}
    assert api.delete(path).status_code == 200
    assert api.get(snapshot).status_code == 404 and api.post(f"{path}/validate").status_code == 404
    assert len(api.get(f"/api/inventory/{group}/hosts").json()) == 2


def test_appliance_health_and_expiring_virtual_server_certificate_are_scoped(api, server):
    ref = _add(api)["id"]
    path = f"/api/sources/{ref}"
    server.collections[sample.SSL_CERT_PATH] = sample.ssl_certificates(datetime.now(UTC).timestamp())
    server.collections[sample.LOGICAL_DISK_PATH][0]["vgFree"] = 0
    server.max_page = 1
    assert api.post(f"{path}/validate").json()["ok"]
    result = _build(api, path)
    assert result["status"] == "completed"
    assert result["result"]["summary"]["certificates_tracked"] == 3
    for request in server.requests:
        if request.url.path in (sample.CLIENT_SSL_PATH, sample.SERVER_SSL_PATH, sample.SSL_CERT_PATH):
            selected = set(request.url.params["$select"].split(","))
            assert "fullPath" in selected and not selected.intersection({"key", "passphrase"})
    metrics = "/api/availability/topology/metrics"
    params = {"provider": "bigip", "org_ref": ref, "entity_type": "device", "entity_id": "d:invented-chassis-a"}
    values = api.get(metrics, params=params).json()["values"]
    history = {v["metric"]: v["samples"][0]["value"] for v in values}
    assert history["bigip_cpu_pct"] == 26 and history["bigip_disk_pct"] == 100
    alerts = "/api/monitoring/alerts"
    disk, = api.get(alerts, params={"metric": "bigip_disk_pct"}).json()
    assert disk["severity"] == "critical" and "HD1" in disk["message"]
    url = "/api/monitoring/certificates"
    listed = [c for c in api.get(url).json()["certificates"] if c["source"] == "bigip"]
    assert len(listed) == 3 and all(c["read_only"] and c["id"] is None for c in listed)
    cert = listed[0]
    assert cert["key"] == f"bigip:{ref}:cert:{sample.CERT_BACKEND}"
    assert cert["tier"] == "expiring" and cert["days_left"] == 20
    assert cert["issuer_common_name"] == "Example Issuing CA" and sample.VS_API in cert["location"]
    subject = {"subject_kind": "certificate", "subject_ref": cert["key"]}
    warning, = api.get(alerts, params=subject).json()
    assert warning["metric"] == "topology certificate" and warning["severity"] == "warning"
    other_group = api.post("/api/inventory", json={"name": "Other devices"}).json()["id"]
    scoped = user_client(api, "other-operator", features=["monitoring"], read_groups=[other_group])
    assert scoped.get(metrics, params=params).status_code == 404
    assert scoped.get(url).json()["certificates"] == []
    assert scoped.get(alerts, params=subject).json() == []
    assert warning["host_id"] is None and disk["host_id"] is None
    devices = api.get(f"{path}/importable-devices").json()["devices"]
    local = next(d for d in devices if d["ip"] == "192.0.2.11")
    imported = api.post(f"{path}/import-devices", json={"device_keys": [local["key"]], "new_group_name": "East"}).json()
    group = imported["group"]["id"]
    reader = user_client(api, "east-reader", features=["monitoring"], read_groups=[group])
    assert _build(api, path)["status"] == "completed"
    matched = next(c for c in reader.get(url).json()["certificates"] if c["key"] == cert["key"])
    assert matched["host_id"] is not None
    # The expiry tier hasn't changed. The disk alert was counted again.
    # Both original alerts must follow the new host, without duplicates.
    for params_, previous in ((subject, warning), ({"metric": "bigip_disk_pct"}, disk)):
        (current,) = reader.get(alerts, params=params_).json()
        assert current["id"] == previous["id"] and current["host_id"] == matched["host_id"]
        assert scoped.get(alerts, params=params_).json() == []
    assert scoped.get(url).json()["certificates"] == []
    assert api.delete(path).status_code == 200
    assert api.get(url).json()["certificates"] == []
    assert not api.get(alerts, params={**subject, "state": "unresolved"}).json()


@pytest.mark.parametrize("denied", [sample.MEMORY_PATH, sample.CLIENT_SSL_PATH, sample.SSL_CERT_PATH])
def test_test_login_checks_health_and_certificate_permissions_without_blocking_the_rest(api, server, denied):
    server.refused.add(denied)
    path = f"/api/sources/{_add(api)['id']}"
    assert api.post(f"{path}/validate").json()["reason"] == "permission"
    result = _build(api, path)
    assert result["status"] == "partial"
    data = api.get(f"/api/sources/snapshots/{result['result']['snapshot_id']}/data").json()
    assert data["summary"]["availability_complete"]
    assert data["summary"]["certificates_complete"] == (denied == sample.MEMORY_PATH)
    device = next(n for n in data["nodes"] if n.get("values"))
    assert device["values"]["bigip_cpu_pct"] == 26
    if denied == sample.MEMORY_PATH:
        assert device["values"]["bigip_memory_pct"] is None
    else:
        assert "certificates" not in data


def test_password_cannot_follow_an_address_or_ca_change(api):
    org = _add(api)
    path = f"/api/sources/{org['id']}"
    for change in ({"base_url": "https://other.example.com"}, {"options": {"ca_pem": make_key_and_cert()[1]}}):
        assert api.put(path, json=change).status_code == 400
    assert api.put(path, json={"options": {"ca_pem": "not a certificate"}}).status_code == 400
    assert api.post(f"{path}/validate").json()["ok"]
    moved = api.put(path, json={"base_url": "https://other.example.com", "api_key": "new-password"})
    assert moved.status_code == 200 and "new-password" not in moved.text
    assert api.post(f"{path}/validate").json()["reason"] == "password"


def test_rejects_incomplete_login_and_insecure_addresses_before_saving(api, server):
    for changes in ({"api_key": " "}, {"options": {}}, {"base_url": "http://bigip-a.example.com"}):
        assert api.post("/api/sources", json=_body(**changes)).status_code == 400
    assert not api.get("/api/sources").json()["orgs"] and not server.requests


async def test_stale_settings_cannot_send_a_new_password_to_the_previous_device(server):
    org = await db.create_meraki_org(**_body())
    await db.update_meraki_org(org["id"], base_url="https://other.example.com", api_key="replacement")
    check = await topology._validate_bigip(org, "replacement")
    assert not check["ok"] and check["reason"] == "changed" and not server.requests


@pytest.mark.parametrize("move", ["address", "ca"])
def test_overlapping_interval_save_cannot_restore_an_old_destination(api, server, monkeypatch, move):
    org = _add(api, api_key="previous-password")
    path = f"/api/sources/{org['id']}"
    address = "https://other.example.com" if move == "address" else org["base_url"]
    options = dict(org["options"])
    if move == "ca":
        options["ca_pem"] = make_key_and_cert("ca.example.com")[1]

    # Interleave a second committed save after the interval edit's destination
    # check but before its write. Both writes go through the real database.
    save = db.update_meraki_org

    async def interleave(ref, **changes):
        await save(ref, base_url=address, options=options, api_key=sample.SAMPLE_PASSWORD)
        return await save(ref, **changes)

    monkeypatch.setattr(db, "update_meraki_org", interleave)
    stale = {"base_url": org["base_url"], "options": org["options"], "collect_interval_seconds": 900}
    refused = api.put(path, json=stale)
    assert refused.status_code == 409 and "Reopen Edit" in refused.text
    current = api.get("/api/sources").json()["orgs"][0]
    assert current["base_url"] == address
    assert current["options"]["ca_pem"].strip() == options["ca_pem"].strip()
    assert current["collect_interval_seconds"] == org["collect_interval_seconds"]
    assert api.post(f"{path}/validate").json()["ok"]
    assert str(server.requests[0].url).startswith(address + "/")


@pytest.mark.parametrize("reason,words", [
    ("password", "user name or password"), ("certificate", "certificate is not trusted"),
    ("permission", "lacks permission"),
])
def test_test_login_and_collection_explain_the_failure(api, server, monkeypatch, reason, words):
    def untrusted(_request):
        raise httpx.ConnectError("TLS failed") from ssl.SSLCertVerificationError(1, "certificate verify failed")

    if reason == "certificate":
        monkeypatch.setattr(server, "handler", untrusted)
    if reason == "permission":
        server.refused.add(sample.DEVICE_PATH)
    org = _add(api, api_key="wrong-password" if reason == "password" else sample.SAMPLE_PASSWORD)
    path = f"/api/sources/{org['id']}"
    check = api.post(f"{path}/validate").json()
    assert not check["ok"] and check["reason"] == reason and words in check["message"]
    job = _build(api, path)
    assert job["status"] == "failed" and job["error"] == check["message"]
    assert api.get("/api/sources").json()["orgs"][0]["last_build_message"] == job["error"]
    assert not server.tokens and "wrong-password" not in str(job) and sample.SAMPLE_PASSWORD not in str(job)


def test_an_optional_permission_is_checked_and_partial_collection_keeps_devices(api, server):
    server.refused.add(sample.POOL_PATH)
    path = f"/api/sources/{_add(api)['id']}"
    assert api.post(f"{path}/validate").json()["reason"] == "permission"
    job = _build(api, path)
    assert job["status"] == "partial" and job["result"]["summary"]["devices"] == 2
    data = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").json()
    assert data["bigip"]["pools"] is None and "permission" in data["collection"]["errors"][0]["message"]


def test_login_checks_software_volume_right_only_when_local_version_is_missing(api, server):
    path = f"/api/sources/{_add(api)['id']}/validate"
    server.refused.add(sample.VOLUME_PATH)
    assert api.post(path).json()["ok"]
    assert sample.VOLUME_PATH not in server.paths()
    del server.collections[sample.DEVICE_PATH][0]["version"]
    check = api.post(path).json()
    assert not check["ok"] and check["reason"] == "permission" and "lacks permission" in check["message"]
    assert sample.VOLUME_PATH in server.paths() and not server.tokens


def test_login_and_collection_reject_an_unsupported_active_volume(api, server):
    path = f"/api/sources/{_add(api)['id']}"
    del server.collections[sample.DEVICE_PATH][0]["version"]
    server.collections[sample.VOLUME_PATH][0]["version"] = "12.1.6"
    check = api.post(f"{path}/validate").json()
    assert not check["ok"] and check["reason"] == "version"
    job = _build(api, path)
    assert job["status"] == "failed" and job["error"] == check["message"]
    assert not server.tokens and not api.get("/api/sources/snapshots").json()["snapshots"]


def test_an_empty_inventory_does_not_replace_the_last_good_collection(api, server):
    path = f"/api/sources/{_add(api)['id']}"
    first = _build(api, path)["result"]["snapshot_id"]
    server.collections[sample.DEVICE_PATH].clear()
    assert api.post(f"{path}/validate").json()["reason"] == "permission"
    assert _build(api, path)["status"] == "failed"
    assert api.get(f"{path}/importable-devices").json()["snapshot_id"] == first


def test_unreachable_source_keeps_observations_and_history(api, server, monkeypatch):
    ref = _add(api)["id"]
    path = f"/api/sources/{ref}"
    assert _build(api, path)["status"] == "completed"
    query = {"provider": "bigip", "org_ref": ref}
    summary = "/api/availability/topology/summary"
    metrics = "/api/availability/topology/metrics"

    def readings():
        rows = api.get(summary, params=query).json()["entities"]
        return {r["entity_id"]: (r["current_state"], r["last_seen"]) for r in rows}

    before = readings()
    pool = f"pool:{sample.POOL_COMMON_WEB}"
    assert before[pool][0] == "up"
    params = {**query, "entity_type": "service", "entity_id": pool}
    values = api.get(metrics, params=params).json()["values"]
    assert [(v["label"], v["samples"][0]["value"]) for v in values] == [("Current connections", 3)]
    scoped = user_client(api, "limited-reader", features=["monitoring"], read_groups=[])
    assert scoped.get(metrics, params=params).status_code == 404

    def unreachable(request):
        raise httpx.ConnectError("Connection refused", request=request)

    monkeypatch.setattr(server, "handler", unreachable)
    assert _build(api, path)["status"] == "failed"
    assert readings() == before
    assert api.get(metrics, params=params).json()["values"] == values


def test_replacement_requires_confirmation_and_an_active_build_is_protected(api, server):
    org = _add(api)
    path = f"/api/sources/{org['id']}"
    assert _build(api, path)["status"] == "completed"
    edited = api.put(path, json={"collect_interval_seconds": 900})
    assert edited.json()["org"]["org_id"] == "invented-chassis-a"
    server.collections[sample.DEVICE_PATH][0]["chassisId"] = "replacement"
    assert _build(api, path)["status"] == "failed"
    assert len(api.get("/api/sources/snapshots").json()["snapshots"]) == 1
    topology._running_builds[org["id"]] = "busy"
    assert api.put(path, json={"org_id": ""}).status_code == 409
    assert api.delete(path).status_code == 409
    assert api.post(f"{path}/build").status_code == 409
    topology._running_builds.clear()
    assert api.put(path, json={"org_id": ""}).status_code == 200
    assert _build(api, path)["status"] == "completed"


async def test_schedule_uses_stored_settings_after_restart_and_skips_opted_out(server, monkeypatch):
    monkeypatch.setattr(state, "SOURCE_COLLECTION_SYNC_CONFIG", {"enabled": True, "interval_seconds": 3600})
    due = await db.create_meraki_org(**_body(auto_collect=True, collect_interval_seconds=900))
    off = await db.create_meraki_org(**_body(name="Off"))
    assert due and off
    counts = await topology.run_scheduled_collections(datetime.now(UTC))
    assert counts["started"] == 1 and counts["errors"] == 0
    snapshots = await db.list_meraki_snapshots(due["id"])
    assert len(snapshots) == 1 and snapshots[0]["built_by"] == topology.SCHEDULER_USER
    assert not await db.list_meraki_snapshots(off["id"])
    stored = await db.get_meraki_org(due["id"])
    assert stored and stored["org_id"] == "invented-chassis-a"
    last = topology._parse_stamp(stored["last_build_at"])
    assert last and not topology.collection_due(stored, last + timedelta(minutes=14))
    assert topology.collection_due(stored, last + timedelta(minutes=16))
    assert server.issued == 1 and not server.tokens


def test_sample_can_be_reloaded_but_cannot_replace_a_live_source(api, server):
    url = "/api/sources/sample?provider=bigip"
    built = api.post(url)
    assert built.status_code == 201 and built.json()["summary"]["devices"] == 2
    ref = built.json()["org_ref"]
    assert api.post(url).json()["org_ref"] == ref
    row = next(r for r in api.get("/api/topology/sources").json()["sources"] if r["type"] == "bigip")
    assert row["demo"] and not row["can_collect"] and not row["next_collection_at"]
    assert api.delete(f"/api/sources/{ref}").status_code == 200
    _add(api, name=topology.SAMPLE_BIGIP_NAME)
    assert api.post(url).status_code == 409 and not server.requests


def test_viewer_cannot_change_test_or_import_a_source(api, server):
    path = f"/api/sources/{_add(api)['id']}"
    viewer = user_client(api, "bigip-viewer", features=["topology"])
    assert viewer.put(path, json={"name": "Changed"}).status_code == 403
    assert viewer.post(f"{path}/validate").status_code == 403
    assert viewer.post(f"{path}/import-devices", json={"device_keys": ["d:1"], "group_id": 1}).status_code == 403
    assert viewer.delete(path).status_code == 403
    assert api.get("/api/sources").json()["orgs"][0]["name"] == "East pair" and not server.requests
