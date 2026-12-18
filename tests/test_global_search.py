"""The header search (``GET /api/search``): devices by name, address or model,
only those the caller may read, and only for a caller holding the feature."""

from __future__ import annotations

import pytest
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client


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
    assert arp[0]["path"] == "/network-tools/mac?mac=203.0.113.7"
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
