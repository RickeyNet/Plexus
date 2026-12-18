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
