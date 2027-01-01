"""Cisco ACI in Sources: real API and storage with an offline APIC transport."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import httpx
import netcontrol.routes.meraki_topology as topology
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from fastapi import HTTPException
from netcontrol.integrations.cisco_aci import client, config, metrics, sample, source
from netcontrol.integrations.cisco_aci.normalize import build_snapshot
from netcontrol.routes import (
    entity_values,
    monitoring,
    net_guard,
    software,
    state,
    topology_availability,
    topology_sla,
    vendor_alerts,
)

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
    monkeypatch.setattr(vendor_alerts, "TICK_SECONDS", 3600)
    monkeypatch.setattr(vendor_alerts, "_CONFIG", {})
    monkeypatch.setattr(vendor_alerts, "_LAST_CYCLE", {})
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


def test_aci_config_history_search_change_and_masking(api, server):
    path = _add(api)
    ref = int(path.rsplit("/", 1)[1])
    history = f"{path}/config-versions"
    rule = server.data["vzEntry"][0]
    rule.update(pwd="example-private", token="example-token", descr="example-description",
                privateKey="example-key", children=[{"secret": "example-child"}])
    assert api.post(f"{path}/validate").json()["ok"]
    assert api.get(history).json()["versions"] == []
    first_job = _collect(api, path)
    assert first_job["status"] == "completed"
    first, = api.get(history).json()["versions"]
    version = f"{history}/{first['id']}"
    found = api.get(version, params={"q": "e-tls"}).json()
    entry, = found["objects"]
    assert found["secrets_masked"] and entry["after"]["dToPort"] == "443"
    assert entry["tenant"] == "Sample" and entry["dn"] == rule["dn"] and not entry["audit"]
    assert first["object_count"] == api.get(version).json()["total"]
    assert "example-" not in str(api.raw.portal.call(db.latest_aci_config, ref))
    assert not api.get(history, params={"q": "example-private"}).json()["versions"]

    # An unchanged read after a restart updates freshness, even with changes
    # to health, learned endpoints, relation state, timestamps and secrets.
    topology._SNAPSHOT_CACHE.clear()
    server.data["fabricHealthTotal"][0]["cur"] = "85"
    server.data["fvRsCtx"][0]["state"] = "unformed"
    server.data["fvIp"] = []
    rule.update(modTs="2026-01-01T00:00:00Z", pwd="rotated-example")
    assert _collect(api, path)["status"] == "completed"
    unchanged, = api.get(history).json()["versions"]
    assert unchanged["id"] == first["id"] and unchanged["captured_at"] == first["captured_at"]
    assert unchanged["checked_at"] > first["checked_at"] and not server.pages("aaaModLR")

    rule["dToPort"] = "8443"
    now = datetime.now(UTC).isoformat()
    server.data["aaaModLR"] = [
        sample.sample_change(rule["dn"], now),
        sample.sample_change(rule["dn"] + "/child", now, "different-object"),
        sample.sample_change(rule["dn"], "2020-01-01T00:00:00Z", "earlier-editor"),
    ]
    job = _collect(api, path)
    assert job["status"] == "completed"
    latest, = api.get(history, params={"q": "8443"}).json()["versions"]
    assert latest["id"] != first["id"] and len(api.get(history).json()["versions"]) == 2
    change = api.get(f"{history}/{latest['id']}", params={"compare_to": first["id"]}).json()
    diff, = change["objects"]
    assert diff["tenant"] == "Sample" and diff["dn"] == rule["dn"] and diff["class"] == "vzEntry"
    assert diff["change"] == "modified" and diff["before"]["dToPort"] == "443" and diff["after"]["dToPort"] == "8443"
    assert diff["audit"] == [{"user": "policy-editor", "created": now}]
    assert api.get(history, params={"q": "POLICY-editor"}).json()["versions"] == [latest]
    stored = api.raw.portal.call(db.aci_config_range, ref, first["id"], latest["id"])
    assert all(s not in str(stored) for s in ("example-", "rotated-example", "Example private", "invented-session"))
    assert "policy-editor" not in api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").text
    assert api.delete(f"/api/sources/snapshots/{first_job['result']['snapshot_id']}").status_code == 200
    assert api.get(version, params={"q": "e-tls"}).json() == found


@pytest.mark.parametrize("name,field,before,after", [
    ("fvBD", "arpFlood", "no", "yes"),
    ("vzRsSubjGraphAtt", "tnVnsAbsGraphName", "OriginalGraph", "ReplacementGraph"),
])
def test_aci_config_same_dn_edit_outside_map_fields(api, server, name, field, before, after):
    path = _add(api)
    history = f"{path}/config-versions"
    if name == "vzRsSubjGraphAtt":
        server.data[name].append({"dn": server.data["vzSubj"][0]["dn"] + "/rsSubjGraphAtt"})
    obj = server.data[name][0]
    obj.update({field: before, "pwd": "hidden-password", "descr": "hidden-text"})
    assert _collect(api, path)["status"] == "completed"
    first, = api.get(history).json()["versions"]
    obj[field] = after
    server.data["aaaModLR"] = [sample.sample_change(obj["dn"], datetime.now(UTC).isoformat())]
    job = _collect(api, path)
    assert job["status"] == "completed"
    latest, previous = api.get(history).json()["versions"]
    assert previous == first and server.pages("aaaModLR") == [0]
    assert field not in api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").text
    version = f"{history}/{latest['id']}"
    detail = api.get(version, params={"q": field})
    entry, = detail.json()["objects"]
    assert entry["dn"] == obj["dn"] and entry["after"][field] == after
    diff, = api.get(version, params={"compare_to": first["id"]}).json()["objects"]
    assert diff["change"] == "modified" and diff["before"][field] == before and diff["after"][field] == after
    assert [event["user"] for event in diff["audit"]] == ["policy-editor"]
    assert "hidden-" not in detail.text and not api.get(history, params={"q": "hidden-"}).json()["versions"]


@pytest.mark.parametrize("early_edit", [True, False])
def test_aci_config_audit_uses_object_page_boundaries(api, server, monkeypatch, early_edit):
    """Page one already returned when a second user edits its rule."""
    path = _add(api)
    history = f"{path}/config-versions"
    collector = topology.aci_collector
    now = datetime(2026, 12, 2, tzinfo=UTC)
    monkeypatch.setattr(collector, "datetime", SimpleNamespace(now=lambda tz: now))
    monkeypatch.setattr(collector, "collect_cisco_aci", partial(collector.collect_cisco_aci, page_size=1))
    rule = server.data["vzEntry"][0]
    server.data["vzEntry"].append({**rule, "dn": rule["dn"] + "Z", "name": "TLSZ"})
    assert _collect(api, path)["status"] == "completed"
    first, = api.get(history).json()["versions"]
    now += timedelta(minutes=1)
    log = server.data["aaaModLR"] = []
    if early_edit:
        rule["dToPort"] = "8443"
        log.append(sample.sample_change(rule["dn"], now.isoformat(), "first-editor"))
    now += timedelta(minutes=1)
    handle = server.handle

    def edit_before_second_page(request):
        nonlocal now
        if request.url.path == "/api/class/vzEntry.json" and request.url.params["page"] == "1":
            now += timedelta(minutes=1)
            rule["dToPort"] = "9443"
            log.append(sample.sample_change(rule["dn"], now.isoformat(), "next-editor"))
            now += timedelta(minutes=1)
        return handle(request)

    monkeypatch.setattr(server, "handle", edit_before_second_page)
    assert _collect(api, path)["status"] == "completed"
    middle = api.get(history).json()["versions"][0]
    if early_edit:
        intermediate, = api.get(f"{history}/{middle['id']}?compare_to={first['id']}").json()["objects"]
        assert intermediate["after"]["dToPort"] == "8443"
        assert [event["user"] for event in intermediate["audit"]] == ["first-editor"]
    else:
        assert middle["id"] == first["id"] and middle["checked_at"] > first["checked_at"]
    monkeypatch.setattr(server, "handle", handle)
    topology._SNAPSHOT_CACHE.clear()
    now += timedelta(minutes=1)
    assert _collect(api, path)["status"] == "completed"
    latest = api.get(history).json()["versions"][0]
    final, = api.get(f"{history}/{latest['id']}?compare_to={middle['id']}").json()["objects"]
    assert final["after"]["dToPort"] == "9443"
    assert [event["user"] for event in final["audit"]] == ["next-editor"]


def test_aci_config_incomplete_read_and_missing_audit(api, server):
    path = _add(api)
    history = f"{path}/config-versions"
    assert _collect(api, path)["status"] == "completed"
    first, = api.get(history).json()["versions"]
    server.overrides["vzEntry"] = [error("403", "denied")]
    assert _collect(api, path)["status"] == "partial"
    assert api.get(history).json()["versions"] == [first]
    removed = server.data["vzEntry"].pop()
    added = {"dn": "uni/tn-West", "name": "West"}
    server.data["fvTenant"].append(added)
    server.overrides["aaaModLR"] = [error("403", "private audit denial")]
    assert _collect(api, path)["status"] == "partial"
    latest, prior = api.get(history).json()["versions"]
    assert prior == first
    diff = api.get(f"{history}/{latest['id']}", params={"compare_to": first["id"]}).json()
    assert {(r["dn"], r["tenant"], r["change"]) for r in diff["objects"]} == {
        (removed["dn"], "Sample", "removed"), (added["dn"], "West", "added"),
    }
    assert all(not r["audit"] for r in diff["objects"])


def test_aci_config_access_and_source_isolation(api, server):
    path = _add(api)
    history = f"{path}/config-versions"
    assert _collect(api, path)["status"] == "completed"
    first, = api.get(history).json()["versions"]
    version = f"{history}/{first['id']}"
    features = ["topology", "config-backups"]
    reader = user_client(api, "policy-viewer", features=features)
    assert reader.get(version).json()["secrets_masked"]
    scoped_reader = user_client(api, "policy-restricted", features=features, read_groups=[])
    assert scoped_reader.get(history).status_code == scoped_reader.get(version).status_code == 404
    assert user_client(api, "map-only", features=["topology"]).get(version).status_code == 403
    demo = api.post("/api/sources/sample?provider=cisco_aci").json()
    other = f"/api/sources/{demo['org_ref']}/config-versions"
    second, = api.get(other).json()["versions"]
    assert api.get(f"{other}/{first['id']}").status_code == 404
    assert api.get(f"{other}/{second['id']}?compare_to={first['id']}").status_code == 404
    assert api.put(path, json={"name": "Renamed"}).status_code == 200
    assert api.get(history).json()["versions"] == [first]
    server.username = "limited"
    assert api.put(path, json={"options": {"username": server.username}}).status_code == 200
    assert api.get(history).json()["versions"] == [] and api.get(version).status_code == 404
    assert api.delete(f"/api/sources/{demo['org_ref']}").status_code == 200
    assert api.raw.portal.call(db.latest_aci_config, demo["org_ref"]) is None


async def test_aci_config_stale_publication_is_atomic():
    org = await db.create_meraki_org(**_body())
    scan = {}
    raw = sample.build_sample_raw(scan=scan)
    stale = config.prepare(raw, None, scan)
    dn = raw["fvBD"][0]["dn"]
    scan["fvBD"][""].attributes[dn]["arpFlood"] = "yes"
    await db.create_meraki_snapshot(org["id"], {}, expected=org, aci_config=config.prepare(raw, None, scan))
    with pytest.raises(db.MerakiOrgChanged):
        await db.create_meraki_snapshot(org["id"], {}, expected=org, aci_config=stale)
    assert len(await db.list_meraki_snapshots(org["id"])) == 1
    latest = await db.latest_aci_config(org["id"])
    assert json.loads(latest["config_json"])[dn]["attributes"]["arpFlood"] == "yes"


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


_FAULTS = "/api/monitoring/vendor-alerts?provider=cisco_aci"
_POLL = "/api/monitoring/vendor-alerts/cisco_aci/poll"
_ALERTS = "/api/monitoring/alerts?source=cisco_aci"


def _poll_faults(api):
    response = api.post(_POLL)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] and result["polled"] == 1, result
    return result


def test_aci_fault_replay_change_ack_and_explicit_clear(api, server, monkeypatch):
    _add(api)
    fault = {**sample.sample_fault(), "severity": "minor", "ack": "yes"}
    server.data["faultInst"] = [fault]
    first = _poll_faults(api)
    assert first["new"] == first["alerted"] == 1
    entry, = api.get(_FAULTS).json()["alerts"]
    assert entry["severity"] == "warning" and entry["event_sub_type"] == "minor"
    assert entry["entity_id"] == sample.LEAF and entry["detail"]["ack"] and entry["detail"]["confirmed"]
    assert entry["detail"]["age_seconds"] > 0 and fault["descr"] not in str(entry)
    alert, = api.get(_ALERTS).json()
    assert alert["severity"] == "warning" and alert["subject_kind"] == "vendor_alert"
    assert fault["descr"] not in str(alert)
    monkeypatch.setattr(vendor_alerts, "OWNER", "replacement-worker")
    assert _poll_faults(api)["alerted"] == 0
    fault.update(ack="no", occur="4")
    assert _poll_faults(api)["alerted"] == 0
    changed, = api.get(_FAULTS).json()["alerts"]
    assert not changed["detail"]["ack"] and changed["detail"]["occur"] == 4
    assert changed["occurrences"] == 1
    fault.update(severity="major", lastTransition="2026-12-01T00:00:01.004Z")
    assert _poll_faults(api)["alerted"] == 1
    escalated, = api.get(_ALERTS).json()
    assert escalated["id"] == alert["id"] and escalated["severity"] == "critical"
    fault.update(severity="warning", lastTransition="2026-12-01T00:00:01.006Z")
    assert _poll_faults(api)["alerted"] == 0
    current, = api.get(_FAULTS).json()["alerts"]
    assert current["alert_key"] == entry["alert_key"] and current["severity"] == "warning"
    clear = {**fault, "lc": "retaining", "severity": "cleared"}
    for when in ("003", "006", "007"):
        server.data["faultInst"] = [{**clear, "lastTransition": f"2026-12-01T00:00:01.{when}Z"}]
        assert _poll_faults(api)["resolved"] == int(when == "007")
    assert _poll_faults(api)["resolved"] == 0
    server.data["faultInst"] = [fault]
    assert not _poll_faults(api)["alerted"] and not api.get(_FAULTS).json()["alerts"]
    closed, = api.get(_FAULTS + "&include_resolved=true").json()["alerts"]
    assert closed["status"] == "resolved" and closed["detail"]["lc"] == "retaining"
    assert api.raw.portal.call(db.get_monitoring_alert, alert["id"])["cleared_at"]


@pytest.mark.parametrize("lifecycle", ["soaking", "raised-clearing", "unknown"])
def test_aci_first_hold_blocks_stale_raises_across_restart(api, server, monkeypatch, lifecycle):
    _add(api)
    fault = sample.sample_fault()
    server.data["faultInst"] = [{**fault, "lc": lifecycle, "lastTransition": "2026-12-01T00:02:00Z"}]
    assert not _poll_faults(api)["new"]
    monkeypatch.setattr(vendor_alerts, "OWNER", "replacement-worker")
    for minute in (1, 2):
        server.data["faultInst"] = [{**fault, "lastTransition": f"2026-12-01T00:0{minute}:00Z"}]
        result = _poll_faults(api)
        assert result["new"] == result["alerted"] == 0
    hidden = api.get(_FAULTS + "&include_resolved=true").json()
    assert hidden == {"alerts": [], "sources": [], "total": 0}
    assert not api.get(_ALERTS).json()
    server.data["faultInst"] = [{**fault, "lastTransition": "2026-12-01T00:03:00Z"}]
    result = _poll_faults(api)
    assert result["new"] == result["alerted"] == 1
    assert api.get(_FAULTS).json()["total"] == 1


def test_aci_fault_pending_conflict_and_missing_evidence(api, server):
    _add(api)
    fault = sample.sample_fault()
    server.data["faultInst"] = [{**fault, "lc": "soaking", "lastTransition": "2026-12-01T00:00:00.002Z"}]
    assert not _poll_faults(api)["new"]
    server.data["faultInst"] = [fault]
    assert _poll_faults(api)["alerted"] == 1
    for second, (lc, severity) in enumerate((
        ("raised-clearing", "major"), ("soaking-clearing", "cleared"), ("unknown", "cleared"),
        ("raised", "cleared"), ("retaining", "major"), ("raised", "unfamiliar"),
    ), 2):
        server.data["faultInst"] = [{
            **fault, "lastTransition": f"2026-12-01T00:00:0{second}Z", "lc": lc, "severity": severity,
        }]
        assert not _poll_faults(api)["resolved"]
        held, = api.get(_FAULTS).json()["alerts"]
        assert not held["detail"]["confirmed"] and held["severity"] == "critical"
    server.data["faultInst"] = []
    assert not _poll_faults(api)["resolved"]
    assert not api.get(_FAULTS).json()["alerts"][0]["detail"]["confirmed"]
    server.overrides["faultInst"] = [error("403", "private error")]
    failed = api.post(_POLL).json()
    assert failed["failed"] == 1 and "private error" not in str(failed)
    assert not api.get(_FAULTS).json()["alerts"][0]["detail"]["confirmed"]
    server.data["faultInst"] = [{**fault, "severity": "cleared", "lc": "retaining",
                                 "lastTransition": "2026-12-01T00:00:05Z"}]
    assert not _poll_faults(api)["resolved"]
    server.data["faultInst"][0].update(lastTransition="2026-12-01T00:00:09Z", lc="")
    assert _poll_faults(api)["resolved"] == 1


def test_aci_short_fault_and_old_clear_do_not_page_or_close_new_occurrence(api, server):
    _add(api)
    fault = sample.sample_fault()
    old = {**fault, "lc": "retaining", "severity": "cleared"}
    server.data["faultInst"] = [old]
    history = _poll_faults(api)
    assert history["resolved"] == 1 and not history["alerted"] and not api.get(_ALERTS).json()
    fresh = {**fault, "created": "2026-12-01T00:00:01.005Z", "lastTransition": "2026-12-01T00:00:01.006Z"}
    server.data["faultInst"] = [fresh]
    assert _poll_faults(api)["alerted"] == 1
    server.data["faultInst"] = [{**old, "lastTransition": "2026-12-01T00:00:03Z"}]
    assert not _poll_faults(api)["resolved"]
    active, = api.get(_FAULTS).json()["alerts"]
    assert not active["detail"]["confirmed"] and active["severity"] == "critical"
    assert api.get(_FAULTS + "&include_resolved=true").json()["total"] == 2


def test_aci_restart_finishes_committed_clear_after_fault_disappears(api, server, monkeypatch):
    _add(api)
    fault = sample.sample_fault()
    server.data["faultInst"] = [fault]
    _poll_faults(api)
    alert, = api.get(_ALERTS).json()
    fault.update(lc="retaining", severity="cleared", lastTransition="2026-12-01T00:01:00Z")

    async def interrupted(*args):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(db, "resolve_cleared_vendor_alerts", interrupted)
        assert api.post(_POLL).json()["failed"] == 1
    assert not api.get(_FAULTS).json()["total"]
    assert not api.raw.portal.call(db.get_monitoring_alert, alert["id"])["cleared_at"]
    server.data["faultInst"] = []
    monkeypatch.setattr(vendor_alerts, "OWNER", "replacement-worker")
    _poll_faults(api)
    assert api.raw.portal.call(db.get_monitoring_alert, alert["id"])["cleared_at"]


def test_aci_fault_matches_only_explicit_host_down(api, server, monkeypatch):
    path = _add(api)
    assert _collect(api, path)["status"] == "completed"
    imported = api.post(f"{path}/import-devices", json={"device_keys": [sample.LEAF], "new_group_name": "East"}).json()
    group = imported["group"]["id"]
    host, = api.get(f"/api/inventory/{group}/hosts").json()

    async def down():
        return {host["id"]: host["hostname"]}

    monkeypatch.setattr(vendor_alerts, "reported_down_hosts", down)
    server.data["fabricNode"] = [n for n in server.data["fabricNode"] if n["dn"] != sample.LEAF]
    server.data["faultInst"] = [sample.sample_fault(), sample.sample_fault(sample.SPINE)]
    assert _poll_faults(api)["alerted"] == 1
    reader = user_client(api, "leaf-reader", features=["monitoring"], read_groups=[group])
    entry, = reader.get(_FAULTS).json()["alerts"]
    assert entry["alert_via"] == "host_down" and entry["host_id"] == host["id"]
    assert entry["entity_id"] == sample.LEAF
    assert not reader.get(_ALERTS).json()


def test_aci_fault_on_missing_leaf_matches_tracked_outage(api, server):
    ref = int(_add(api).rsplit("/", 1)[1])
    raw = sample.build_sample_raw()
    portal = api.raw.portal
    portal.call(_record_aci, ref, raw, 0)
    raw["fabricNode"][1]["fabricSt"] = "inactive"
    raw["topSystem"][1]["state"] = "out-of-service"
    portal.call(_record_aci, ref, raw, 1)
    assert f"topo:cisco_aci:{ref}:device:{sample.LEAF}" in portal.call(db.list_open_monitoring_alert_keys, None)
    server.data["fabricNode"] = [n for n in server.data["fabricNode"] if n["dn"] != sample.LEAF]
    server.data["faultInst"] = [sample.sample_fault()]
    assert not _poll_faults(api)["alerted"]
    entry, = api.get(_FAULTS).json()["alerts"]
    assert entry["alert_via"] == "topology" and entry["entity_type"] == "device"
    assert entry["entity_id"] == sample.LEAF and not api.get(_ALERTS).json()


@pytest.mark.parametrize("evidence", ["omitted", "denied", "clearing", "still-raised"])
def test_aci_fault_covers_only_the_same_confirmed_outage(api, server, evidence):
    ref = int(_add(api).rsplit("/", 1)[1])
    raw = sample.build_sample_raw()
    link = raw["fabricLink"][0]["dn"]
    key = f"topo:cisco_aci:{ref}:link:{link}"
    portal = api.raw.portal
    portal.call(_record_aci, ref, raw, 0)
    fault = {**sample.sample_fault(link), "cause": "link-down"}
    server.data["faultInst"] = [fault]
    assert _poll_faults(api)["alerted"] == 1
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    portal.call(_record_aci, ref, raw, 1)
    assert key not in portal.call(db.list_open_monitoring_alert_keys, None)
    if evidence == "omitted":
        server.data["faultInst"] = []
    elif evidence == "denied":
        server.overrides["faultInst"] = [error("403", "restricted")]
    elif evidence == "clearing":
        fault.update(lc="raised-clearing", lastTransition="2026-12-01T01:10:00Z")
    assert api.post(_POLL).json()["ok"] == (evidence != "denied")
    confirmed = evidence == "still-raised"
    assert portal.call(db.vendor_alert_covers_entity, "cisco_aci", ref, "link", link, "") == confirmed
    raw["ethpmPhysIf"][1]["operSt"] = "up"
    portal.call(_record_aci, ref, raw, 2)
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    portal.call(_record_aci, ref, raw, 3)
    assert key in portal.call(db.list_open_monitoring_alert_keys, None)
    entry, = api.get(_FAULTS).json()["alerts"]
    assert entry["status"] == "open" and entry["detail"]["confirmed"] == confirmed


def test_aci_reopened_fault_covers_only_the_next_outage(api, server, monkeypatch):
    ref = int(_add(api).rsplit("/", 1)[1])
    raw = sample.build_sample_raw()
    link = raw["fabricLink"][0]["dn"]
    key = f"topo:cisco_aci:{ref}:link:{link}"
    portal = api.raw.portal

    def record_link(state, hour):
        raw["ethpmPhysIf"][1]["operSt"] = state
        portal.call(_record_aci, ref, raw, hour)

    record_link("up", 0)
    fault = {**sample.sample_fault(link), "cause": "link-down"}
    server.data["faultInst"] = [fault]
    assert _poll_faults(api)["alerted"] == 1
    original, = api.get(_FAULTS).json()["alerts"]
    record_link("down", 1)
    assert key not in portal.call(db.list_open_monitoring_alert_keys, None)
    record_link("up", 2)
    fault.update(lc="retaining", severity="cleared", lastTransition="2026-12-01T02:05:00Z")
    assert _poll_faults(api)["resolved"] == 1

    fault.update(lc="raised", severity="major", lastTransition="2026-12-01T02:30:00Z")
    assert _poll_faults(api)["alerted"] == 1
    monkeypatch.setattr(vendor_alerts, "OWNER", "replacement-worker")
    assert _poll_faults(api)["alerted"] == 0
    reopened, = api.get(_FAULTS).json()["alerts"]
    assert reopened["alert_key"] == original["alert_key"]
    assert reopened["started_at"] == original["started_at"]
    record_link("down", 3)
    assert key not in portal.call(db.list_open_monitoring_alert_keys, None)

    record_link("up", 4)
    assert _poll_faults(api)["alerted"] == 0
    assert not portal.call(db.vendor_alert_covers_entity, "cisco_aci", ref, "link", link, "")
    fault.update(severity="minor", lastTransition="2026-12-01T04:30:00Z")
    assert _poll_faults(api)["alerted"] == 0
    record_link("down", 5)
    assert key in portal.call(db.list_open_monitoring_alert_keys, None)


@pytest.mark.parametrize("next_read", ["omitted", "denied"])
def test_aci_fault_covers_link_during_multibatch_publication(api, server, monkeypatch, next_read):
    ref = int(_add(api).rsplit("/", 1)[1])
    portal = api.raw.portal
    raw = sample.build_sample_raw()
    link = raw["fabricLink"][0]["dn"]
    portal.call(_record_aci, ref, raw, 0)
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    # APIC sorts by DN: the topology link precedes all 500 uni objects.
    server.data["faultInst"] = [{**sample.sample_fault(link), "cause": "link-down"}] + [
        {**sample.sample_fault(f"uni/tn-Sample/ap-App/epg-Web{i}"), "severity": "info"} for i in range(500)
    ]
    notices = []
    paused, resume, projected = asyncio.Event(), asyncio.Event(), asyncio.Event()
    save = db.save_vendor_alert_feed_cursor
    apply_states = db.apply_topology_entity_states

    async def capture(event):
        notices.append(event["dedup_key"])

    async def pause_between_batches(*args, **kwargs):
        saved = await save(*args, **kwargs)
        if kwargs["events"] == 500:
            paused.set()
            await resume.wait()
        return saved

    async def record_down(*args, **kwargs):
        result = await apply_states(*args, **kwargs)
        projected.set()
        return result

    async def overlap():
        async with asyncio.timeout(20), asyncio.TaskGroup() as tasks:
            poll = tasks.create_task(vendor_alerts.run_poll_cycle("cisco_aci", force=True))
            await paused.wait()
            assert len(notices) == 1 and notices[0].startswith(f"vendor_alert:cisco_aci:{ref}:")
            snapshot = tasks.create_task(_record_aci(ref, raw, 1))
            await projected.wait()
            # The state has committed, but its publisher must wait for the scan.
            done, _ = await asyncio.wait({snapshot}, timeout=0.5)
            resume.set()
        assert not done
        assert poll.result()["ok"] and poll.result()["sources"][0]["pages"] == 2
        assert any(t["entity_id"] == link and t["new_state"] == "down" for t in snapshot.result()["alerts"])

    with monkeypatch.context() as patch:
        patch.setattr(db_monitoring, "_alert_created_hook", capture)
        patch.setattr(db_monitoring, "_alert_grouping_hook", None)
        patch.setattr(db, "save_vendor_alert_feed_cursor", pause_between_batches)
        patch.setattr(db, "apply_topology_entity_states", record_down)
        portal.call(overlap)
    assert len(notices) == 1
    assert portal.call(db.list_open_monitoring_alert_keys, None) == notices
    assert portal.call(db.vendor_alert_covers_entity, "cisco_aci", ref, "link", link, "")
    server.data["faultInst"] = []
    if next_read == "denied":
        server.overrides["faultInst"] = [error("403", "restricted")]
    assert api.post(_POLL).json()["ok"] == (next_read == "omitted")
    assert not portal.call(db.vendor_alert_covers_entity, "cisco_aci", ref, "link", link, "")


def test_aci_fault_only_deduplicates_outage_on_exact_parent(api, server):
    ref = int(_add(api).rsplit("/", 1)[1])
    raw = sample.build_sample_raw()
    link = raw["fabricLink"][0]["dn"]
    portal = api.raw.portal
    portal.call(_record_aci, ref, raw, 0)
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    portal.call(_record_aci, ref, raw, 1)
    assert f"topo:cisco_aci:{ref}:link:{link}" in portal.call(db.list_open_monitoring_alert_keys, None)
    server.data["faultInst"] = [
        {**sample.sample_fault(link), "cause": "link-down"},
        {**sample.sample_fault(link), "dn": link + "/fault-F1234", "code": "F1234", "cause": "configuration-error"},
        {**sample.sample_fault(link + "/child"), "cause": "link-down"},
    ]
    result = _poll_faults(api)
    assert result["new"] == 3 and result["alerted"] == 2
    covered, = [r for r in api.get(_FAULTS).json()["alerts"] if r["alert_via"] == "topology"]
    assert covered["entity_id"] == link and covered["message"] == "link-down"
    raw["ethpmPhysIf"][1]["operSt"] = "up"
    portal.call(_record_aci, ref, raw, 2)
    assert not _poll_faults(api)["alerted"]
    assert api.get(_FAULTS).json()["total"] == 3


def test_aci_fault_burst_across_pages_and_torn_read(api, server):
    _add(api)
    faults = [
        {**sample.sample_fault(f"uni/tn-Sample/ap-App/epg-Web{i}"), "severity": "info"} for i in range(2601)
    ]
    faults[-1]["severity"] = "critical"
    server.data["faultInst"] = faults
    server.overrides["faultInst"] = [None, error("403", "partial")]
    assert api.post(_POLL).json()["failed"] == 1
    assert not api.get(_FAULTS).json()["total"]
    first = _poll_faults(api)
    assert server.pages("faultInst")[-6:] == list(range(6))
    assert first["new"] == len(faults) and first["alerted"] == 1
    assert api.get(_FAULTS + "&limit=1").json()["total"] == len(faults)
    server.data["faultInst"] = [faults[0], dict(faults[0])]
    assert api.post(_POLL).json()["failed"] == 1  # duplicate DNs make the page incomplete
    server.data["faultInst"] = faults
    replay = _poll_faults(api)
    assert replay["new"] == replay["alerted"] == 0
    for fault in faults:
        fault.update(severity="cleared", lc="retaining", lastTransition="2026-12-01T00:02:00Z")
    server.data["faultInst"] = faults
    assert _poll_faults(api)["resolved"] == len(faults)
    assert not api.get(_FAULTS).json()["total"]


def test_aci_fault_access_change_fences_inflight_poll(api, server, monkeypatch):
    path = _add(api)
    server.data["faultInst"] = [sample.sample_fault()]
    assert _poll_faults(api)["alerted"] == 1
    other = user_client(api, "fault-reader", features=["monitoring"], read_groups=[])
    assert not other.get(_FAULTS).json()["total"] and not other.get(_ALERTS).json()
    assert other.post(_POLL).status_code == 403
    portal = api.raw.portal
    paused, resume = asyncio.Event(), asyncio.Event()
    collect = topology.aci_collector.collect_faults

    async def delayed(*args):
        result = await collect(*args)
        paused.set()
        await asyncio.wait_for(resume.wait(), 20)
        return result

    monkeypatch.setattr(topology.aci_collector, "collect_faults", delayed)

    async def poll():
        return await vendor_alerts.run_poll_cycle("cisco_aci", force=True)

    task = portal.start_task_soon(poll)
    try:
        portal.call(asyncio.wait_for, paused.wait(), 10)
        server.username = "limited"
        assert api.put(path, json={"options": {"username": server.username}}).status_code == 200
    finally:
        portal.call(resume.set)
    assert task.result(timeout=10)["failed"] == 1
    assert not api.get(_FAULTS + "&include_resolved=true").json()["total"]
    assert not any(k.startswith("vendor_alert:cisco_aci:") for k in portal.call(db.list_open_monitoring_alert_keys, None))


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
