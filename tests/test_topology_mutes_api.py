"""HTTP tests for the topology mute routes (``/api/availability/topology/mutes``).

Covers create / list / delete, reason validation, unknown targets, the
acknowledgement of open alerts on mute, the monitoring feature gate and the
audit trail; the bulk mute and unmute routes (``/mutes/bulk``,
``/mutes/bulk-delete``): all or nothing, duplicates, one acknowledgement
pass per source, the write gate and object scope. All names, serials and
addresses are invented.
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module

from mcp_helpers import CsrfClient, user_client

MUTES = "/api/availability/topology/mutes"
BULK = f"{MUTES}/bulk"
BULK_DELETE = f"{MUTES}/bulk-delete"
DEVICE = {
    "entity_type": "device",
    "entity_id": "d:Q2XX-AAAA-0001",
    "name": "Branch-12 MX",
    "state": "down",
    "site": "Branch-12",
    "host_id": 9411,
}
# Expected-down partner tunnels of the same source: no inventory host.
TUNNELS = [
    {
        "entity_type": "tunnel",
        "entity_id": f"vpn:d:Q2XX-AAAA-0001>peer:{n}",
        "name": f"Partner VPN {n}",
        "state": "down",
        "site": "Branch-12",
    }
    for n in (1, 2, 3)
]
# A device of a second source, in a second inventory group.
OTHER = {
    "entity_type": "device",
    "entity_id": "d:Q2XX-BBBB-0001",
    "name": "Branch-14 MX",
    "state": "down",
    "site": "Branch-14",
    "host_id": 9421,
}


async def _seed() -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (941, 'Branches')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9411, 941, 'branch-12-mx.example.com', '192.0.2.12', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()
    await db_module.apply_topology_entity_states("meraki", 7, [DEVICE], org_name="Example Org")


@pytest.fixture
def client(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-topology-mutes")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    from starlette.testclient import TestClient

    test_client = TestClient(app_module.app, raise_server_exceptions=False)
    test_client.__enter__()
    request.addfinalizer(lambda: test_client.__exit__(None, None, None))
    asyncio.run(_seed())
    resp = test_client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert resp.status_code == 200, resp.text
    return test_client, {"X-CSRF-Token": resp.json().get("csrf_token", "")}


async def _seed_more() -> None:
    """Add the partner tunnels to source meraki:7, and OTHER (host 9421 in
    group 942) as source meraki:8."""
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (942, 'Partners')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            "VALUES (9421, 942, 'branch-14-mx.example.com', '192.0.2.14', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()
    await db_module.apply_topology_entity_states("meraki", 7, [DEVICE, *TUNNELS], org_name="Example Org")
    await db_module.apply_topology_entity_states("meraki", 8, [OTHER], org_name="Example Partner Org")


def _entity(entity: dict, org_ref: int = 7) -> dict:
    """A bulk mute target."""
    return {
        "provider": "meraki",
        "org_ref": org_ref,
        "entity_type": entity["entity_type"],
        "entity_id": entity["entity_id"],
    }


def _open_alert(entity: dict, org_ref: int) -> None:
    asyncio.run(
        db_module.create_monitoring_alert(
            host_id=entity["host_id"],
            poll_id=None,
            alert_type=tracking.ALERT_TYPE,
            metric="topology device",
            message=f"Device {entity['name']} is down",
            severity="critical",
            dedup_key=tracking.dedup_key({"provider": "meraki", "org_ref": org_ref, **entity}),
            hostname=entity["name"],
        )
    )


def _audit_details(action: str) -> list[str]:
    events = asyncio.run(db_module.get_audit_events(1000, "monitoring"))
    return sorted(e["detail"] for e in events if e["action"] == action)


def _body(**fields) -> dict:
    return {
        "provider": "meraki",
        "org_ref": 7,
        "scope": "entity",
        "entity_type": "device",
        "entity_id": DEVICE["entity_id"],
        "reason": "not installed yet",
        **fields,
    }


def test_create_list_delete_mute(client):
    test_client, headers = client
    resp = test_client.post(MUTES, json=_body(reason="  not installed yet  "), headers=headers)
    assert resp.status_code == 201, resp.text
    mute = resp.json()["mute"]
    assert mute["scope"] == "entity" and mute["reason"] == "not installed yet" and mute["created_by"] == "admin"
    assert resp.json()["acknowledged"] == 0
    listed = test_client.get(MUTES).json()["mutes"]
    assert [m["id"] for m in listed] == [mute["id"]]
    site = test_client.post(
        MUTES, json=_body(scope="site", entity_type="", entity_id="", site="Branch-12"), headers=headers
    )
    assert site.status_code == 201, site.text
    assert site.json()["mute"]["site"] == "Branch-12" and site.json()["mute"]["entity_id"] == ""
    assert test_client.delete(f"{MUTES}/{mute['id']}", headers=headers).json() == {"ok": True}
    assert test_client.delete(f"{MUTES}/{mute['id']}", headers=headers).status_code == 404
    assert [m["id"] for m in test_client.get(MUTES).json()["mutes"]] == [site.json()["mute"]["id"]]


def test_reason_required_and_bounded(client):
    test_client, headers = client
    for reason in ("", "   ", "x" * 501):
        assert test_client.post(MUTES, json=_body(reason=reason), headers=headers).status_code == 400
    assert test_client.post(MUTES, json=_body(reason="x" * 500), headers=headers).status_code == 201
    assert test_client.post(MUTES, json=_body(provider="bogus"), headers=headers).status_code == 422
    assert test_client.post(MUTES, json=_body(scope="org"), headers=headers).status_code == 422
    assert test_client.post(MUTES, json=_body(entity_type="vpc"), headers=headers).status_code == 422


def test_unknown_entity_or_site_is_404(client):
    test_client, headers = client
    for body in (
        _body(entity_id="d:Q2XX-AAAA-0999"),
        _body(org_ref=8),
        _body(provider="cato"),
        _body(entity_id=""),
        _body(entity_type=""),
        _body(scope="site", entity_type="", entity_id="", site="Nowhere"),
        _body(scope="site", entity_type="", entity_id="", site=""),
    ):
        assert test_client.post(MUTES, json=body, headers=headers).status_code == 404, body
    assert test_client.get(MUTES).json() == {"mutes": []}


def test_mute_acknowledges_open_host_alert(client):
    test_client, headers = client
    _open_alert(DEVICE, 7)
    resp = test_client.post(MUTES, json=_body(), headers=headers)
    assert resp.status_code == 201, resp.text
    assert resp.json()["acknowledged"] == 1
    (alert,) = asyncio.run(db_module.get_monitoring_alerts(host_id=9411))
    assert alert["acknowledged"] and alert["acknowledged_by"] == "muted"


def test_mute_requires_monitoring_feature(client):
    test_client, headers = client
    group_id = asyncio.run(db_module.create_access_group("viewer group", "", ["dashboard"]))
    resp = test_client.post(
        "/api/admin/users",
        json={"username": "viewer", "password": "password123", "role": "user", "group_ids": [group_id]},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    resp = test_client.post("/api/auth/login", json={"username": "viewer", "password": "password123"})
    assert resp.status_code == 200, resp.text
    viewer = {"X-CSRF-Token": resp.json().get("csrf_token", "")}
    assert test_client.get(MUTES).status_code == 403
    assert test_client.post(MUTES, json=_body(), headers=viewer).status_code == 403
    assert test_client.delete(f"{MUTES}/1", headers=viewer).status_code == 403


def test_mute_and_unmute_are_audited(client):
    test_client, headers = client
    mute = test_client.post(MUTES, json=_body(reason="secret plan"), headers=headers).json()["mute"]
    assert test_client.delete(f"{MUTES}/{mute['id']}", headers=headers).status_code == 200
    events = asyncio.run(db_module.get_audit_events(50, "monitoring"))
    actions = {e["action"]: e for e in events if e["action"].startswith("topology.")}
    assert set(actions) == {"topology.muted", "topology.unmuted"}
    expected = f"meraki:7 entity device:{DEVICE['entity_id']}"
    assert actions["topology.muted"]["detail"] == expected and actions["topology.unmuted"]["detail"] == expected
    assert actions["topology.muted"]["user"] == "admin"
    assert all("secret plan" not in str(e.get("detail")) for e in events)


# ── Bulk mute and unmute ─────────────────────────────────────────────────────


def test_bulk_mute_stores_each_entity_once_and_audits_each(client):
    test_client, headers = client
    asyncio.run(_seed_more())
    entities = [_entity(DEVICE), *(_entity(t) for t in TUNNELS), _entity(DEVICE), _entity(OTHER, 8)]
    resp = test_client.post(BULK, json={"reason": "  partner side not built  ", "entities": entities}, headers=headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    mutes = body["mutes"]
    expected = [DEVICE["entity_id"], *(t["entity_id"] for t in TUNNELS), OTHER["entity_id"]]
    assert [m["entity_id"] for m in mutes] == expected
    assert {(m["scope"], m["site"], m["reason"], m["created_by"]) for m in mutes} == {
        ("entity", "", "partner side not built", "admin")
    }
    assert body["acknowledged"] == 0
    assert sorted(m["id"] for m in test_client.get(MUTES).json()["mutes"]) == sorted(m["id"] for m in mutes)
    assert _audit_details("topology.muted") == sorted(
        f"meraki:{m['org_ref']} entity {m['entity_type']}:{m['entity_id']}" for m in mutes
    )
    # Muting the same entities again skips them: id, reason, author and time stay.
    other_admin_audit = _audit_details("topology.muted")
    again = test_client.post(BULK, json={"reason": "moved", "entities": entities[:2]}, headers=headers)
    assert again.status_code == 201, again.text
    assert [(m["id"], m["created_at"], m["reason"], m["created"]) for m in again.json()["mutes"]] == [
        (m["id"], m["created_at"], "partner side not built", False) for m in mutes[:2]
    ]
    assert _audit_details("topology.muted") == other_admin_audit
    # A replay with a different reason skips every entity already muted.
    mixed = test_client.post(BULK, json={"reason": "late", "entities": [*entities[:2], _entity(TUNNELS[2])]}, headers=headers)
    assert mixed.status_code == 201, mixed.text
    assert [m["created"] for m in mixed.json()["mutes"]] == [False, False, False]


def test_bulk_mute_replay_adds_only_new_rows(client):
    test_client, headers = client
    asyncio.run(_seed_more())
    first = test_client.post(BULK, json={"reason": "first", "entities": [_entity(DEVICE)]}, headers=headers).json()
    assert [m["created"] for m in first["mutes"]] == [True]
    resp = test_client.post(
        BULK, json={"reason": "second", "entities": [_entity(DEVICE), _entity(TUNNELS[0])]}, headers=headers
    )
    mutes = resp.json()["mutes"]
    assert [(m["reason"], m["created"]) for m in mutes] == [("first", False), ("second", True)]
    assert mutes[0]["id"] == first["mutes"][0]["id"]
    assert len(test_client.get(MUTES).json()["mutes"]) == 2
    assert len(_audit_details("topology.muted")) == 2


def test_bulk_mute_501_tunnels_in_batches_leaves_the_rest_unchanged(client):
    """What Mute selected sends for 501 tunnels: 500 then 1, one reason. A
    batch repeated after an interruption adds nothing; the entities not
    selected (devices, an uplink, other tunnels) stay unmuted."""
    test_client, headers = client
    asyncio.run(_seed_more())
    many = [
        {"entity_type": "tunnel", "entity_id": f"vpn:d:Q2XX-AAAA-0001>peer:bulk{n}", "name": f"Bulk VPN {n}",
         "state": "down", "site": "Branch-12"}
        for n in range(501)
    ]
    uplink = {"entity_type": "uplink", "entity_id": "u:Q2XX-AAAA-0001:wan1", "name": "Branch-12 WAN 1",
              "state": "down", "site": "Branch-12"}
    asyncio.run(db_module.apply_topology_entity_states("meraki", 7, [DEVICE, *TUNNELS, *many, uplink], org_name="Example Org"))
    refs = [_entity(t) for t in many]
    first = test_client.post(BULK, json={"reason": "Peer gone", "entities": refs[:500]}, headers=headers)
    assert first.status_code == 201, first.text
    # The page is closed after the first request: the whole selection is sent again.
    replay = test_client.post(BULK, json={"reason": "Peer gone", "entities": refs[:500]}, headers=headers)
    assert [m["created"] for m in replay.json()["mutes"]] == [False] * 500
    last = test_client.post(BULK, json={"reason": "Peer gone", "entities": refs[500:]}, headers=headers)
    assert last.status_code == 201, last.text
    muted = test_client.get(MUTES).json()["mutes"]
    assert sorted(m["entity_id"] for m in muted) == sorted(t["entity_id"] for t in many)
    assert {(m["entity_type"], m["reason"], m["scope"]) for m in muted} == {("tunnel", "Peer gone", "entity")}
    assert len(_audit_details("topology.muted")) == 501
    # Nothing outside the selection was muted: the device, the uplink and the other tunnels.
    outside = {DEVICE["entity_id"], uplink["entity_id"], *(t["entity_id"] for t in TUNNELS)}
    assert not outside & {m["entity_id"] for m in muted}


def test_bulk_mute_is_all_or_nothing(client):
    test_client, headers = client
    asyncio.run(_seed_more())
    good = [_entity(DEVICE), _entity(TUNNELS[0])]
    for stray in (
        _entity({"entity_type": "tunnel", "entity_id": "vpn:missing"}),
        _entity(DEVICE, 8),
        {**_entity(OTHER, 8), "provider": "cato"},
    ):
        resp = test_client.post(BULK, json={"reason": "r", "entities": [*good, stray]}, headers=headers)
        assert resp.status_code == 404 and resp.json()["error"]["message"] == "No such tracked entity", stray
    single = test_client.post(MUTES, json=_body(reason=" "), headers=headers)
    assert single.status_code == 400
    for reason in ("", "   ", "x" * 501):
        resp = test_client.post(BULK, json={"reason": reason, "entities": good}, headers=headers)
        assert resp.status_code == 400 and resp.json()["error"] == single.json()["error"]
    for body in (
        {"reason": "r", "entities": []},
        {"reason": "r", "entities": [_entity(DEVICE)] * 501},
        {"reason": "r", "entities": [{**_entity(DEVICE), "entity_type": ""}]},
        {"reason": "r", "entities": [{**_entity(DEVICE), "entity_type": "vpc"}]},
        {"reason": "r", "entities": [{**_entity(DEVICE), "entity_id": ""}]},
        {"reason": "r", "entities": [{**_entity(DEVICE), "entity_id": "x" * 501}]},
        {"reason": "r", "entities": [{**_entity(DEVICE), "provider": "bogus"}]},
        {"reason": "r"},
    ):
        assert test_client.post(BULK, json=body, headers=headers).status_code == 422, body
    assert test_client.get(MUTES).json() == {"mutes": []}
    assert _audit_details("topology.muted") == []
    # 500 is the most one call takes; the same entity 500 times is one mute.
    resp = test_client.post(BULK, json={"reason": "r", "entities": [_entity(DEVICE)] * 500}, headers=headers)
    assert resp.status_code == 201 and len(resp.json()["mutes"]) == 1


def test_bulk_mute_acknowledges_once_per_source(client, monkeypatch):
    test_client, headers = client
    asyncio.run(_seed_more())
    _open_alert(DEVICE, 7)
    _open_alert(OTHER, 8)
    sources: list[tuple[str, int]] = []
    real = tracking.mute_entities

    async def _counting(mute: dict) -> int:
        sources.append((mute["provider"], mute["org_ref"]))
        return await real(mute)

    monkeypatch.setattr(tracking, "mute_entities", _counting)
    entities = [_entity(DEVICE), *(_entity(t) for t in TUNNELS), _entity(OTHER, 8)]
    resp = test_client.post(BULK, json={"reason": "r", "entities": entities}, headers=headers)
    assert resp.status_code == 201, resp.text
    assert sorted(sources) == [("meraki", 7), ("meraki", 8)]
    assert resp.json()["acknowledged"] == 2
    for host_id in (9411, 9421):
        (alert,) = asyncio.run(db_module.get_monitoring_alerts(host_id=host_id))
        assert alert["acknowledged"] and alert["acknowledged_by"] == "muted"


def test_bulk_unmute_skips_ids_already_gone(client):
    test_client, headers = client
    asyncio.run(_seed_more())
    mutes = test_client.post(
        BULK, json={"reason": "r", "entities": [_entity(DEVICE), _entity(TUNNELS[0])]}, headers=headers
    ).json()["mutes"]
    site = test_client.post(
        MUTES, json=_body(scope="site", entity_type="", entity_id="", site="Branch-12"), headers=headers
    ).json()["mute"]
    ids = [mutes[0]["id"], site["id"], 999999, mutes[0]["id"]]
    resp = test_client.post(BULK_DELETE, json={"ids": ids}, headers=headers)
    assert resp.status_code == 200 and resp.json() == {"ok": True, "deleted": 2}
    assert [m["id"] for m in test_client.get(MUTES).json()["mutes"]] == [mutes[1]["id"]]
    # Unmuted already (another operator): nothing to do, no error.
    assert test_client.post(BULK_DELETE, json={"ids": ids}, headers=headers).json() == {"ok": True, "deleted": 0}
    assert _audit_details("topology.unmuted") == sorted(
        [f"meraki:7 entity device:{DEVICE['entity_id']}", "meraki:7 site :Branch-12"]
    )
    for bad in ([], list(range(1, 502)), ["x"]):
        assert test_client.post(BULK_DELETE, json={"ids": bad}, headers=headers).status_code == 422
    assert test_client.post(BULK_DELETE, json={}, headers=headers).status_code == 422


def test_bulk_routes_need_monitoring_write(client):
    test_client, headers = client
    admin = CsrfClient(test_client, headers["X-CSRF-Token"])
    reader = user_client(admin, "mute-reader", features=["monitoring"])
    assert reader.get(MUTES).status_code == 200
    assert reader.post(BULK, json={"reason": "r", "entities": [_entity(DEVICE)]}).status_code == 403
    assert reader.post(BULK_DELETE, json={"ids": [1]}).status_code == 403


def test_bulk_routes_follow_object_scope(client):
    """The user may change group 941 (DEVICE) and only read group 942
    (OTHER); the tunnels have no inventory host, so are out of its scope."""
    test_client, headers = client
    asyncio.run(_seed_more())
    admin = CsrfClient(test_client, headers["X-CSRF-Token"])
    scoped = user_client(
        admin, "branch-ops", features=["monitoring", "monitoring.write"], read_groups=[942], write_groups=[941]
    )

    def mute(*entities: dict):
        return scoped.post(BULK, json={"reason": "r", "entities": list(entities)})

    # Out of scope is a 404 even next to a read-only entity; nothing stored.
    assert mute(_entity(DEVICE), _entity(TUNNELS[0])).status_code == 404
    assert mute(_entity(OTHER, 8), _entity(TUNNELS[0])).status_code == 404
    assert mute(_entity(DEVICE), _entity(OTHER, 8)).status_code == 403
    assert test_client.get(MUTES).json() == {"mutes": []}
    resp = mute(_entity(DEVICE))
    assert resp.status_code == 201, resp.text
    (mine,) = resp.json()["mutes"]
    # A repeat keeps the stored mute; a mixed-permission repeat is still refused
    # and changes nothing.
    assert mute(_entity(DEVICE)).json()["mutes"][0]["id"] == mine["id"]
    assert mute(_entity(DEVICE), _entity(OTHER, 8)).status_code == 403
    assert [(m["id"], m["reason"]) for m in test_client.get(MUTES).json()["mutes"]] == [(mine["id"], "r")]

    other, tunnel = admin.post(BULK, json={"reason": "r", "entities": [_entity(OTHER, 8), _entity(TUNNELS[0])]}).json()[
        "mutes"
    ]
    site = admin.post(MUTES, json=_body(scope="site", entity_type="", entity_id="", site="Branch-12")).json()["mute"]
    # A mute it may read but not change refuses the whole request.
    assert scoped.post(BULK_DELETE, json={"ids": [mine["id"], other["id"]]}).status_code == 403
    assert len(test_client.get(MUTES).json()["mutes"]) == 4
    # Mutes it may not see (no inventory host, a site) are skipped like absent ones.
    resp = scoped.post(BULK_DELETE, json={"ids": [mine["id"], tunnel["id"], site["id"], 999999]})
    assert resp.status_code == 200 and resp.json() == {"ok": True, "deleted": 1}
    assert {m["id"] for m in test_client.get(MUTES).json()["mutes"]} == {other["id"], tunnel["id"], site["id"]}
    # The single routes keep the same rules.
    assert scoped.delete(f"{MUTES}/{other['id']}").status_code == 403
    assert scoped.delete(f"{MUTES}/{tunnel['id']}").status_code == 404
    assert scoped.delete(f"{MUTES}/{site['id']}").status_code == 404
    site_body = _body(scope="site", entity_type="", entity_id="", site="Branch-12")
    assert scoped.post(MUTES, json=site_body).status_code == 403
    assert scoped.post(MUTES, json=_body(**_entity(TUNNELS[1]))).status_code == 404
