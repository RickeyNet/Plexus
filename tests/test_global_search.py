"""The header search (``GET /api/search``): devices by name, address or model,
only those the caller may read, and only for a caller holding the feature."""

from __future__ import annotations

import pytest
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, scope_rule_client, user_client


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _group(admin: CsrfClient, name: str) -> int:
    resp = admin.post("/api/inventory", json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _host(admin: CsrfClient, gid: int, name: str, ip: str) -> int:
    body = {"hostname": name, "ip_address": ip, "device_type": "cisco_ios"}
    resp = admin.post(f"/api/inventory/{gid}/hosts", json=body)
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _titles(resp) -> list[str]:
    assert resp.status_code == 200, resp.text
    return [r["title"] for r in resp.json()["results"]]


def test_finds_devices_by_name_and_address(admin):
    gid = _group(admin, "gs-main")
    hid = _host(admin, gid, "gs-edge-rtr-01", "192.0.2.10")
    _host(admin, gid, "gs-core-sw-01", "192.0.2.20")
    found = admin.get("/api/search", params={"q": "EDGE-rtr"}).json()
    assert [r["title"] for r in found["results"]] == ["gs-edge-rtr-01"]
    assert found["results"][0]["path"] == f"/devices/{hid}"
    assert found["results"][0]["kind"] == "device"
    assert _titles(admin.get("/api/search", params={"q": "192.0.2.20"})) == ["gs-core-sw-01"]


def test_a_short_query_and_wildcards_match_nothing_extra(admin):
    gid = _group(admin, "gs-main")
    _host(admin, gid, "gs-edge-rtr-01", "192.0.2.10")
    assert _titles(admin.get("/api/search", params={"q": "g"})) == []
    assert _titles(admin.get("/api/search", params={"q": "%%"})) == []
    assert _titles(admin.get("/api/search", params={"q": "gs_edge"})) == []


def test_best_match_first_and_limit(admin):
    gid = _group(admin, "gs-main")
    _host(admin, gid, "aa-gs-lab", "192.0.2.31")
    _host(admin, gid, "gs-lab-b", "192.0.2.32")
    assert _titles(admin.get("/api/search", params={"q": "gs-lab"})) == ["gs-lab-b", "aa-gs-lab"]
    assert _titles(admin.get("/api/search", params={"q": "gs-lab", "limit": 1})) == ["gs-lab-b"]


def test_a_scoped_user_never_sees_devices_of_other_groups(admin):
    mine = _group(admin, "gs-mine")
    other = _group(admin, "gs-other")
    _host(admin, mine, "gs-visible-sw", "192.0.2.41")
    _host(admin, other, "gs-hidden-sw", "192.0.2.42")
    user_a = user_client(admin, "gs-user-a", features=["inventory"], read_groups=[mine])
    user_b = user_client(admin, "gs-user-b", features=["inventory"], read_groups=[other])
    assert _titles(user_a.get("/api/search", params={"q": "gs-"})) == ["gs-visible-sw"]
    assert _titles(user_b.get("/api/search", params={"q": "gs-"})) == ["gs-hidden-sw"]
    assert _titles(user_a.get("/api/search", params={"q": "192.0.2.42"})) == []
    assert _titles(admin.get("/api/search", params={"q": "gs-"})) == ["gs-hidden-sw", "gs-visible-sw"]


def test_no_inventory_feature_no_devices_and_no_session_is_refused(admin):
    gid = _group(admin, "gs-main")
    _host(admin, gid, "gs-edge-rtr-01", "192.0.2.10")
    plain = user_client(admin, "gs-no-inventory", features=["monitoring"])
    assert _titles(plain.get("/api/search", params={"q": "gs-edge"})) == []
    admin.raw.cookies.clear()
    assert admin.get("/api/search", params={"q": "gs-edge"}).status_code == 401


# ── Interfaces, addresses and MAC addresses ─────────────────────────────────


def _rows(resp, kind: str) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return [r for r in resp.json()["results"] if r["kind"] == kind]


async def _seed_endpoint_rows(host_id: int, *, ifname: str, alias: str, arp_ip: str, mac: str) -> None:
    import routes.database as db

    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO interface_stats (host_id, if_index, if_name) VALUES (?, ?, ?)", (host_id, 7, ifname)
        )
        await conn.execute("INSERT INTO host_ip_aliases (host_id, ip_address) VALUES (?, ?)", (host_id, alias))
        await conn.execute(
            "INSERT INTO arp_table (host_id, ip_address, mac_address) VALUES (?, ?, ?)", (host_id, arp_ip, mac)
        )
        await conn.execute(
            "INSERT INTO mac_address_table (host_id, mac_address, vlan, port_name) VALUES (?, ?, ?, ?)",
            (host_id, mac, 20, ifname),
        )
        await conn.commit()
    finally:
        await conn.close()


@pytest.fixture
def seeded(admin):
    import asyncio

    mine = _group(admin, "gs-mine")
    other = _group(admin, "gs-other")
    visible = _host(admin, mine, "gs-visible-sw", "192.0.2.41")
    hidden = _host(admin, other, "gs-hidden-sw", "192.0.2.42")
    asyncio.run(
        _seed_endpoint_rows(
            visible, ifname="GigabitEthernet1/0/7", alias="198.51.100.7", arp_ip="203.0.113.7", mac="aa:bb:cc:00:00:07"
        )
    )
    asyncio.run(
        _seed_endpoint_rows(
            hidden, ifname="GigabitEthernet2/0/9", alias="198.51.100.9", arp_ip="203.0.113.9", mac="aa:bb:cc:00:00:09"
        )
    )
    return {"mine": mine, "other": other, "visible": visible, "hidden": hidden}


def test_arp_entry_without_forwarding_row_opens_the_device(admin, seeded):
    import asyncio

    import routes.database as db

    async def add_arp_only():
        conn = await db.get_db()
        try:
            await conn.execute(
                "INSERT INTO arp_table (host_id, ip_address, mac_address) VALUES (?, ?, ?)",
                (seeded["visible"], "203.0.113.55", "aa:bb:cc:00:00:55"),
            )
            await conn.commit()
        finally:
            await conn.close()

    asyncio.run(add_arp_only())
    arp = _rows(admin.get("/api/search", params={"q": "203.0.113.55"}), "address")
    assert [r["path"] for r in arp] == [f"/devices/{seeded['visible']}"]


def test_arp_mac_known_only_to_unreadable_hosts_opens_the_device(admin, seeded):
    import asyncio

    import routes.database as db

    async def add_arp():
        conn = await db.get_db()
        try:
            # The MAC is in the forwarding table of the other group's host only.
            await conn.execute(
                "INSERT INTO arp_table (host_id, ip_address, mac_address) VALUES (?, ?, ?)",
                (seeded["visible"], "203.0.113.56", "aa:bb:cc:00:00:09"),
            )
            await conn.commit()
        finally:
            await conn.close()

    asyncio.run(add_arp())
    user = user_client(
        admin, "gs-arp-scoped", features=["inventory", "monitoring", "mac-tracking"], read_groups=[seeded["mine"]]
    )
    scoped = _rows(user.get("/api/search", params={"q": "203.0.113.56"}), "address")
    assert [r["path"] for r in scoped] == [f"/devices/{seeded['visible']}"]
    full = _rows(admin.get("/api/search", params={"q": "203.0.113.56"}), "address")
    assert [r["path"] for r in full] == ["/network-tools/mac?mac=aa%3Abb%3Acc%3A00%3A00%3A09"]


def test_finds_interfaces_addresses_and_macs(admin, seeded):
    hid = seeded["visible"]
    iface = _rows(admin.get("/api/search", params={"q": "gigabitethernet1/0/7"}), "interface")
    assert [(r["title"], r["detail"], r["path"]) for r in iface] == [
        ("GigabitEthernet1/0/7", "gs-visible-sw", f"/devices/{hid}/interfaces?if=GigabitEthernet1%2F0%2F7")
    ]
    alias = _rows(admin.get("/api/search", params={"q": "198.51.100.7"}), "address")
    assert [(r["title"], r["path"]) for r in alias] == [("198.51.100.7", f"/devices/{hid}")]
    arp = _rows(admin.get("/api/search", params={"q": "203.0.113.7"}), "address")
    assert [r["title"] for r in arp] == ["203.0.113.7"]
    assert arp[0]["path"] == "/network-tools/mac?mac=aa%3Abb%3Acc%3A00%3A00%3A07"
    for query in ("aa:bb:cc:00:00:07", "AABB.CC00.0007", "aa-bb-cc-00-00-07", "cc000007"):
        macs = _rows(admin.get("/api/search", params={"q": query}), "mac")
        assert [r["title"] for r in macs] == ["aa:bb:cc:00:00:07"], query
    assert macs[0]["detail"] == "gs-visible-sw · GigabitEthernet1/0/7 · VLAN 20"


def test_an_address_query_does_not_list_macs(admin, seeded):
    assert _rows(admin.get("/api/search", params={"q": "203.0.113"}), "mac") == []
    assert _rows(admin.get("/api/search", params={"q": "aa"}), "mac") == []


def test_scoped_user_gets_each_kind_only_for_readable_hosts(admin, seeded):
    user = user_client(
        admin, "gs-user-kinds", features=["inventory", "monitoring", "mac-tracking"], read_groups=[seeded["mine"]]
    )
    for query, kind, title in (
        ("GigabitEthernet", "interface", "GigabitEthernet1/0/7"),
        ("198.51.100", "address", "198.51.100.7"),
        ("203.0.113", "address", "203.0.113.7"),
        ("aa:bb:cc", "mac", "aa:bb:cc:00:00:07"),
    ):
        assert [r["title"] for r in _rows(user.get("/api/search", params={"q": query}), kind)] == [title], query
    assert [r["title"] for r in _rows(admin.get("/api/search", params={"q": "GigabitEthernet"}), "interface")] == [
        "GigabitEthernet1/0/7",
        "GigabitEthernet2/0/9",
    ]
    for query in ("2/0/9", "198.51.100.9", "203.0.113.9", "aa:bb:cc:00:00:09"):
        assert user.get("/api/search", params={"q": query}).json()["results"] == [], query


def test_each_kind_needs_its_own_feature(admin, seeded):
    cases = {
        "gs-only-monitoring": (["monitoring"], {"interface"}),
        "gs-only-inventory": (["inventory"], {"device", "address"}),
        "gs-only-mac": (["mac-tracking"], {"address", "mac"}),
    }
    for name, (features, kinds) in cases.items():
        client = user_client(admin, name, features=features)
        got = set()
        for query in ("gs-visible", "GigabitEthernet1/0/7", "198.51.100.7", "203.0.113.7", "aa:bb:cc:00:00:07"):
            got |= {r["kind"] for r in client.get("/api/search", params={"q": query}).json()["results"]}
        assert got == kinds, name
    # An inventory-only user sees the interface address but not the ARP entry.
    inv = user_client(admin, "gs-inv-b", features=["inventory"])
    assert [r["title"] for r in _rows(inv.get("/api/search", params={"q": "203.0.113.7"}), "address")] == []


def test_a_deleted_host_leaves_no_results(admin, seeded):
    resp = admin.delete(f"/api/hosts/{seeded['visible']}")
    assert resp.status_code in (200, 204), resp.text
    assert admin.get("/api/search", params={"q": "GigabitEthernet1/0/7"}).json()["results"] == []


# ── Sites and integration entities ──────────────────────────────────────────


async def _seed_entities() -> dict:
    import routes.database as db

    mine = await db.create_geo_site("gs-site-north", address="1 Example Way")
    other = await db.create_geo_site("gs-site-south", address="2 Example Way")
    account = await db.create_cloud_account("aws", "gs-cloud-prod", account_identifier="111122223333")
    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO cloud_resources (account_id, provider, resource_uid, resource_type, name, cidr)"
            " VALUES (?, 'aws', 'vpc-0abc', 'vpc', 'gs-core-vpc', '10.99.0.0/16')",
            (account["id"],),
        )
        await conn.commit()
    finally:
        await conn.close()
    return {"mine": int(mine["id"]), "other": int(other["id"]), "account": int(account["id"])}


@pytest.fixture
def entities(admin):
    import asyncio

    return asyncio.run(_seed_entities())


def test_finds_sites_and_integration_entities(admin, entities):
    sites = _rows(admin.get("/api/search", params={"q": "gs-site"}), "site")
    # The path carries the site id so the Sites list opens that site.
    assert [(r["title"], r["detail"], r["path"]) for r in sites] == [
        ("gs-site-north", "1 Example Way", f"/organization/sites?site={sites[0]['id']}"),
        ("gs-site-south", "2 Example Way", f"/organization/sites?site={sites[1]['id']}"),
    ]
    assert sites[0]["id"] == entities["mine"]
    got = _rows(admin.get("/api/search", params={"q": "gs-cloud"}), "integration")
    assert [(r["title"], r["detail"], r["path"]) for r in got] == [
        ("gs-cloud-prod", "AWS · account", "/cloud-visibility/accounts")
    ]
    assert [r["title"] for r in _rows(admin.get("/api/search", params={"q": "111122223333"}), "integration")] == [
        "gs-cloud-prod"
    ]
    res = _rows(admin.get("/api/search", params={"q": "10.99.0"}), "integration")
    assert [(r["title"], r["detail"], r["path"]) for r in res] == [
        ("gs-core-vpc", "AWS · vpc · gs-cloud-prod", f"/cloud-visibility/topology?resource={res[0]['id']}")
    ]
    assert "gs-site-north" not in _titles(admin.get("/api/search", params={"q": "gs-site-n_"}))


def test_a_site_scoped_user_sees_only_readable_sites_and_no_counts(admin, entities):
    user = scope_rule_client(
        admin,
        "gs-site-reader",
        [{"model": "site", "attribute": "site", "value_id": entities["mine"]}],
        features=["organization", "cloud-visibility"],
    )
    found = user.get("/api/search", params={"q": "gs-"}).json()["results"]
    assert [r["title"] for r in found] == ["gs-site-north"]
    assert set(found[0]) == {"kind", "id", "title", "detail", "path"}
    assert user.get("/api/search", params={"q": "gs-site-south"}).json()["results"] == []
    assert user.get("/api/search", params={"q": "2 Example"}).json()["results"] == []


def test_cloud_accounts_hidden_from_group_limited_users_and_need_their_features(admin, entities):
    group = _group(admin, "gs-cloud-group")
    limited = user_client(admin, "gs-limited", features=["organization", "cloud-visibility"], read_groups=[group])
    assert limited.get("/api/search", params={"q": "gs-cloud"}).json()["results"] == []
    assert limited.get("/api/search", params={"q": "gs-core-vpc"}).json()["results"] == []
    no_cloud = user_client(admin, "gs-no-cloud", features=["organization"])
    assert _titles(no_cloud.get("/api/search", params={"q": "gs-cloud"})) == []
    assert _titles(no_cloud.get("/api/search", params={"q": "gs-site-north"})) == ["gs-site-north"]
    no_org = user_client(admin, "gs-no-org", features=["cloud-visibility"])
    assert _titles(no_org.get("/api/search", params={"q": "gs-site"})) == []
    assert _titles(no_org.get("/api/search", params={"q": "gs-cloud"})) == ["gs-cloud-prod"]


def test_a_deleted_site_and_account_leave_no_results(admin, entities):
    import asyncio

    import routes.database as db

    assert _titles(admin.get("/api/search", params={"q": "gs-site-north"})) == ["gs-site-north"]
    asyncio.run(db.delete_geo_site(entities["mine"]))
    assert admin.get("/api/search", params={"q": "gs-site-north"}).json()["results"] == []
    assert _titles(admin.get("/api/search", params={"q": "gs-site-south"})) == ["gs-site-south"]
    asyncio.run(db.delete_cloud_account(entities["account"]))
    assert admin.get("/api/search", params={"q": "gs-cloud"}).json()["results"] == []
    assert admin.get("/api/search", params={"q": "gs-core-vpc"}).json()["results"] == []


# ── Tracked integration entities ────────────────────────────────────────────


async def _seed_tracked(rows: list[tuple]) -> None:
    import routes.database as db

    conn = await db.get_db()
    try:
        for entity_id, name, host_id, missing in rows:
            await conn.execute(
                "INSERT INTO topology_entity_state (provider, org_ref, entity_type, entity_id, name, site, host_id,"
                " missing) VALUES ('meraki', 9, 'device', ?, ?, 'Example Campus', ?, ?)",
                (entity_id, name, host_id, missing),
            )
        await conn.commit()
    finally:
        await conn.close()


@pytest.fixture
def tracked(admin, seeded):
    import asyncio

    asyncio.run(
        _seed_tracked(
            [
                ("d:GS-AAA", "gs-ent-mapped-mine", seeded["visible"], 0),
                ("d:GS-BBB", "gs-ent-mapped-other", seeded["hidden"], 0),
                ("d:GS-CCC", "gs-ent-unmapped", None, 0),
                ("d:GS-DDD", "gs-ent-gone", seeded["visible"], 1),
            ]
        )
    )
    return seeded


def test_finds_tracked_entities_with_a_link_to_their_view(admin, tracked):
    found = _rows(admin.get("/api/search", params={"q": "gs-ent"}), "integration")
    assert [r["title"] for r in found] == ["gs-ent-mapped-mine", "gs-ent-mapped-other", "gs-ent-unmapped"]
    first = found[0]
    assert first["detail"] == "Meraki · device · Example Campus"
    assert first["path"] == "/monitoring/availability/integrations?entity=meraki%3A9%3Adevice%3Ad%3AGS-AAA"
    assert _rows(admin.get("/api/search", params={"q": "GS-AAA"}), "integration")[0]["title"] == "gs-ent-mapped-mine"
    summary = admin.get(
        "/api/availability/topology/entity",
        params={"provider": "meraki", "org_ref": 9, "entity_type": "device", "entity_id": "d:GS-AAA"},
    )
    assert summary.status_code in (200, 404)  # the link's target route exists (404: no collected data yet)


def test_a_scoped_user_finds_only_entities_mapped_to_a_readable_host(admin, tracked):
    user = user_client(admin, "gs-ent-user", features=["monitoring"], read_groups=[tracked["mine"]])
    got = user.get("/api/search", params={"q": "gs-ent"}).json()["results"]
    assert [r["title"] for r in got] == ["gs-ent-mapped-mine"]
    for query in ("gs-ent-mapped-other", "gs-ent-unmapped", "GS-BBB", "GS-CCC"):
        assert user.get("/api/search", params={"q": query}).json()["results"] == [], query


def test_tracked_entities_need_the_monitoring_feature(admin, tracked):
    plain = user_client(admin, "gs-ent-plain", features=["inventory"])
    assert _rows(plain.get("/api/search", params={"q": "gs-ent"}), "integration") == []


# ── Alerts ──────────────────────────────────────────────────────────────────


async def _seed_alerts(visible: int, hidden: int) -> dict:
    import routes.database as db

    ids = {
        "mine": await db.create_monitoring_alert(
            visible, None, "threshold", "cpu", "gs-alert cpu high", severity="critical"
        ),
        "other": await db.create_monitoring_alert(hidden, None, "threshold", "cpu", "gs-alert other cpu high"),
        "nohost": await db.create_monitoring_alert(
            None, None, "threshold", "cpu", "gs-alert no host", subject_kind="probe", subject_ref="1"
        ),
    }
    return ids


@pytest.fixture
def alerts(admin, seeded):
    import asyncio

    return {**seeded, "alerts": asyncio.run(_seed_alerts(seeded["visible"], seeded["hidden"]))}


def test_finds_alerts_and_opens_the_alert_page(admin, alerts):
    found = _rows(admin.get("/api/search", params={"q": "gs-alert"}), "alert")
    assert {r["id"] for r in found} == set(alerts["alerts"].values())
    mine = next(r for r in found if r["id"] == alerts["alerts"]["mine"])
    assert mine["title"] == "gs-alert cpu high"
    assert mine["detail"].startswith("Critical") and "gs-visible-sw" in mine["detail"]
    assert mine["path"] == f"/monitoring/alerts/{mine['id']}"
    assert admin.get(mine["path"].replace("/monitoring/alerts/", "/api/monitoring/alerts/")).status_code == 200
    assert [r["id"] for r in _rows(admin.get("/api/search", params={"q": "gs-visible"}), "alert")] == [mine["id"]]


def test_a_scoped_user_finds_only_alerts_of_readable_hosts(admin, alerts):
    user = user_client(admin, "gs-alert-user", features=["monitoring"], read_groups=[alerts["mine"]])
    got = _rows(user.get("/api/search", params={"q": "gs-alert"}), "alert")
    assert [r["id"] for r in got] == [alerts["alerts"]["mine"]]
    for key in ("other", "nohost"):
        assert user.get(f"/api/monitoring/alerts/{alerts['alerts'][key]}").status_code == 404


def test_alerts_need_the_monitoring_feature(admin, alerts):
    plain = user_client(admin, "gs-alert-plain", features=["inventory"])
    assert _rows(plain.get("/api/search", params={"q": "gs-alert"}), "alert") == []


@pytest.mark.parametrize("text", ["001.122", "0011.2233", "300.123", "aa:bb:cc", "00-11-22"])
def test_mac_fragments_in_dotted_form_are_macs(text):
    from netcontrol.routes.global_search import _looks_like_mac

    assert _looks_like_mac(text)


@pytest.mark.parametrize("text", ["192.168", "10.0.0.1", "203.0.113.", "198.51.100.12", "1.2.3"])
def test_address_fragments_are_not_macs(text):
    from netcontrol.routes.global_search import _looks_like_mac

    assert not _looks_like_mac(text)


def test_tracked_entity_detail_uses_the_vendor_display_name():
    from netcontrol.routes.global_search import _entity_result

    row = {"id": 1, "provider": "opnsense", "org_ref": 1, "entity_type": "vpn_connection", "entity_id": "x", "name": "n", "site": "Lab"}
    assert _entity_result(row)["detail"] == "OPNsense · vpn connection · Lab"
    assert _entity_result({**row, "provider": "newvendor"})["detail"].startswith("Newvendor")
