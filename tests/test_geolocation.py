"""Tests for the Geolocation and Floor Plan Mapping API."""

from __future__ import annotations

import asyncio
import importlib

import netcontrol.app as app_module
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol import floor_images
from netcontrol.routes import geolocation as geolocation_routes
from netcontrol.routes.monitoring import _track_availability_from_poll

import pg_raw
from mcp_helpers import admin_client, user_client


class _AuthClient:
    def __init__(self, client, csrf_token: str):
        self._client = client
        self._csrf = csrf_token

    def _merge_headers(self, kw):
        headers = kw.pop("headers", {})
        headers["X-CSRF-Token"] = self._csrf
        kw["headers"] = headers

    def get(self, url, **kw):
        return self._client.get(url, **kw)

    def post(self, url, **kw):
        self._merge_headers(kw)
        return self._client.post(url, **kw)

    def put(self, url, **kw):
        self._merge_headers(kw)
        return self._client.put(url, **kw)

    def delete(self, url, **kw):
        self._merge_headers(kw)
        return self._client.delete(url, **kw)


def _make_client(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-geo")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("APP_ALLOW_SELF_REGISTER", "true")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "0")
    monkeypatch.setenv("PLEXUS_INITIAL_ADMIN_PASSWORD", "netcontrol")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    async def _prepare_db():
        await db_module.init_db()
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (name) VALUES ('bootstrap-sentinel')")
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_prepare_db())

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "netcontrol"},
    )
    data = response.json()
    csrf_token = data.get("csrf_token", "")
    if data.get("must_change_password"):
        client.post(
            "/api/auth/change-password",
            json={
                "current_password": "netcontrol",
                "new_password": "netcontrol-updated",
            },
            headers={"X-CSRF-Token": csrf_token},
        )
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "netcontrol-updated"},
        )
        csrf_token = response.json().get("csrf_token", "")
    return _AuthClient(client, csrf_token)


@pytest.fixture
def geo_client(monkeypatch, request):
    # _make_client registers a finalizer on `request` that exits the
    # TestClient, shutting down the app lifespan and its background loops.
    return _make_client(monkeypatch, request)


# ── Site CRUD ─────────────────────────────────────────────────────────────────


def test_create_site(geo_client):
    resp = geo_client.post("/api/geo/sites", json={"name": "Melbourne HQ", "address": "123 Main St"})
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Melbourne HQ"
    assert data["address"] == "123 Main St"
    assert "id" in data


def test_list_sites(geo_client):
    geo_client.post("/api/geo/sites", json={"name": "Site Alpha"})
    geo_client.post("/api/geo/sites", json={"name": "Site Beta"})
    resp = geo_client.get("/api/geo/sites")
    assert resp.status_code == 200
    names = [s["name"] for s in resp.json()]
    assert "Site Alpha" in names
    assert "Site Beta" in names


def test_get_site_with_floors(geo_client):
    create = geo_client.post("/api/geo/sites", json={"name": "Site Detail"})
    site_id = create.json()["id"]
    geo_client.post(f"/api/geo/sites/{site_id}/floors", json={"name": "Floor 1", "floor_number": 1})
    resp = geo_client.get(f"/api/geo/sites/{site_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "Site Detail"
    assert isinstance(data.get("floors"), list)
    assert any(f["name"] == "Floor 1" for f in data["floors"])


def test_update_site(geo_client):
    create = geo_client.post("/api/geo/sites", json={"name": "Original Name"})
    site_id = create.json()["id"]
    resp = geo_client.put(f"/api/geo/sites/{site_id}", json={"name": "Updated Name"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "Updated Name"


def test_delete_site(geo_client):
    create = geo_client.post("/api/geo/sites", json={"name": "To Delete"})
    site_id = create.json()["id"]
    resp = geo_client.delete(f"/api/geo/sites/{site_id}")
    assert resp.status_code == 200
    get_resp = geo_client.get(f"/api/geo/sites/{site_id}")
    assert get_resp.status_code == 404


def test_duplicate_site_name_returns_409(geo_client):
    geo_client.post("/api/geo/sites", json={"name": "Unique Site"})
    resp = geo_client.post("/api/geo/sites", json={"name": "Unique Site"})
    assert resp.status_code == 409


def test_invalid_lat_returns_422(geo_client):
    resp = geo_client.post("/api/geo/sites", json={"name": "Bad Lat", "lat": 999.0, "lng": 0.0})
    assert resp.status_code == 422


def test_invalid_lng_returns_422(geo_client):
    resp = geo_client.post("/api/geo/sites", json={"name": "Bad Lng", "lat": 0.0, "lng": -999.0})
    assert resp.status_code == 422


def test_missing_site_name_returns_422(geo_client):
    resp = geo_client.post("/api/geo/sites", json={"address": "No name"})
    assert resp.status_code == 422


# ── Floor CRUD ────────────────────────────────────────────────────────────────


def test_create_floor(geo_client):
    site = geo_client.post("/api/geo/sites", json={"name": "Floor Test Site"}).json()
    resp = geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "Ground Floor", "floor_number": 0})
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Ground Floor"
    assert data["floor_number"] == 0


def test_get_floor(geo_client):
    site = geo_client.post("/api/geo/sites", json={"name": "Get Floor Site"}).json()
    floor = geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "Level 2"}).json()
    resp = geo_client.get(f"/api/geo/floors/{floor['id']}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Level 2"


def test_duplicate_floor_name_returns_409(geo_client):
    site = geo_client.post("/api/geo/sites", json={"name": "Dup Floor Site"}).json()
    geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "Mezzanine"})
    resp = geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "Mezzanine"})
    assert resp.status_code == 409


def test_delete_floor(geo_client):
    site = geo_client.post("/api/geo/sites", json={"name": "Del Floor Site"}).json()
    floor = geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "To Remove"}).json()
    resp = geo_client.delete(f"/api/geo/floors/{floor['id']}")
    assert resp.status_code == 200
    assert geo_client.get(f"/api/geo/floors/{floor['id']}").status_code == 404


# ── Placements ────────────────────────────────────────────────────────────────


def _setup_site_floor_host(geo_client):
    """Helper: create a site, floor, and a host; return (site_id, floor_id, host_id)."""
    site = geo_client.post("/api/geo/sites", json={"name": "Placement Site"}).json()
    floor = geo_client.post(f"/api/geo/sites/{site['id']}/floors", json={"name": "P Floor"}).json()

    async def _create_host():
        db = await db_module.get_db()
        try:
            cur = await db.execute("INSERT INTO inventory_groups (name) VALUES ('placement-group')")
            gid = cur.lastrowid
            cur2 = await db.execute(
                "INSERT INTO hosts (group_id, hostname, ip_address, status) VALUES (?, 'sw-01', '10.1.1.1', 'up')",
                (gid,),
            )
            host_id = cur2.lastrowid
            await db.commit()
            return int(host_id)
        finally:
            await db.close()

    host_id = asyncio.run(_create_host())
    return site["id"], floor["id"], host_id


def test_upsert_placement(geo_client):
    _, floor_id, host_id = _setup_site_floor_host(geo_client)
    resp = geo_client.put(
        f"/api/geo/floors/{floor_id}/placements/{host_id}",
        json={"x_pct": 0.25, "y_pct": 0.5},
    )
    assert resp.status_code == 200


def test_get_placements(geo_client):
    _, floor_id, host_id = _setup_site_floor_host(geo_client)
    geo_client.put(
        f"/api/geo/floors/{floor_id}/placements/{host_id}",
        json={"x_pct": 0.1, "y_pct": 0.9},
    )
    resp = geo_client.get(f"/api/geo/floors/{floor_id}/placements")
    assert resp.status_code == 200
    pins = resp.json()
    assert any(p["host_id"] == host_id for p in pins)


def test_delete_placement(geo_client):
    _, floor_id, host_id = _setup_site_floor_host(geo_client)
    geo_client.put(
        f"/api/geo/floors/{floor_id}/placements/{host_id}",
        json={"x_pct": 0.5, "y_pct": 0.5},
    )
    resp = geo_client.delete(f"/api/geo/floors/{floor_id}/placements/{host_id}")
    assert resp.status_code == 200
    pins = geo_client.get(f"/api/geo/floors/{floor_id}/placements").json()
    assert not any(p["host_id"] == host_id for p in pins)


def test_placement_out_of_range_returns_422(geo_client):
    _, floor_id, host_id = _setup_site_floor_host(geo_client)
    resp = geo_client.put(
        f"/api/geo/floors/{floor_id}/placements/{host_id}",
        json={"x_pct": 1.5, "y_pct": 0.5},  # x > 1
    )
    assert resp.status_code == 422


# ── Overview ──────────────────────────────────────────────────────────────────


def test_geo_overview(geo_client):
    geo_client.post("/api/geo/sites", json={"name": "Overview Site"})
    resp = geo_client.get("/api/geo/overview")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_geo_overview_counts_pins_only(geo_client):
    """A site with no floor, or with a floor that has no pin, counts no
    device of unknown status (the empty join row is not a pin)."""
    bare = geo_client.post("/api/geo/sites", json={"name": "Overview Bare Site"}).json()["id"]
    floored = geo_client.post("/api/geo/sites", json={"name": "Overview Floor Site"}).json()["id"]
    assert geo_client.post(f"/api/geo/sites/{floored}/floors", json={"name": "Ground"}).status_code == 201
    rows = {row["id"]: row for row in geo_client.get("/api/geo/overview").json()}
    for site_id in (bare, floored):
        counts = {key: int(rows[site_id][key] or 0) for key in ("online_count", "offline_count", "unknown_count")}
        assert counts == {"online_count": 0, "offline_count": 0, "unknown_count": 0}
        assert int(rows[site_id]["placed_device_count"]) == 0


def test_geo_overview_states_readable_host_health(monkeypatch, request):
    """A site is stated by the health of the readable hosts standing in it,
    pinned or not: a host that answers with a warning open stays online, an
    empty site has no state and a host outside the caller's groups counts
    for nothing."""
    admin = admin_client(monkeypatch, request)

    async def _world() -> dict[str, int]:
        mine = await db_module.create_group("geo-mine")
        other = await db_module.create_group("geo-other")
        ids = {"mine": mine}
        for key, group, address in (
            ("warn", mine, "192.0.2.11"),
            ("silent", mine, "192.0.2.12"),
            ("hidden", other, "192.0.2.13"),
            ("elsewhere", other, "192.0.2.14"),
        ):
            ids[key] = await db_module.add_host(group, f"{key}-01", address, address_confirmed=True)
        for key in ("warn", "hidden", "elsewhere"):
            await db_module.create_monitoring_poll(ids[key], poll_status="ok")
        ids["alert"] = await db_module.create_monitoring_alert(
            ids["warn"], None, "threshold", "cpu", "CPU 95%", "warning", dedup_key=f"{ids['warn']}:cpu:threshold"
        )
        await db_module.create_monitoring_alert(
            ids["hidden"], None, "threshold", "cpu", "CPU 99%", "critical", dedup_key=f"{ids['hidden']}:cpu:threshold"
        )
        await db_module.create_monitoring_alert(
            ids["elsewhere"],
            None,
            "threshold",
            "cpu",
            "CPU 98%",
            "critical",
            dedup_key=f"{ids['elsewhere']}:cpu:threshold",
        )
        return ids

    ids = admin.raw.portal.call(_world)
    site = admin.post("/api/geo/sites", json={"name": "Health Site"}).json()["id"]
    empty = admin.post("/api/geo/sites", json={"name": "Health Empty Site"}).json()["id"]
    elsewhere = admin.post("/api/geo/sites", json={"name": "Health Elsewhere Site"}).json()["id"]
    floor = admin.post(f"/api/geo/sites/{site}/floors", json={"name": "Ground"}).json()["id"]
    for key in ("warn", "hidden"):
        placed = admin.put(f"/api/geo/floors/{floor}/placements/{ids[key]}", json={"x_pct": 0.5, "y_pct": 0.5})
        assert placed.status_code == 200, placed.text

    async def _assign() -> None:
        await pg_raw.execute("UPDATE hosts SET site_id = $1 WHERE id = $2", site, ids["silent"])
        await pg_raw.execute("UPDATE hosts SET site_id = $1 WHERE id = $2", elsewhere, ids["elsewhere"])

    admin.raw.portal.call(_assign)

    def _rows(client) -> dict[int, dict]:
        response = client.get("/api/geo/overview")
        assert response.status_code == 200, response.text
        return {row["id"]: row for row in response.json()}

    def _counts(**found: int) -> dict[str, int]:
        return {state: found.get(state, 0) for state in ("down", "unreachable", "critical", "warning", "ok", "unknown")}

    rows = _rows(admin)
    assert rows[site]["health_state"] == "critical"
    assert rows[site]["health_counts"] == _counts(critical=1, warning=1, unknown=1)
    assert (rows[site]["online_count"], rows[site]["offline_count"], rows[site]["unknown_count"]) == (2, 0, 0)

    viewer = user_client(admin, "geo-viewer", features=["floor-plan"], read_groups=[ids["mine"]])
    seen = _rows(viewer)
    assert seen[site]["health_state"] == "warning"
    assert seen[site]["health_counts"] == _counts(warning=1, unknown=1)
    assert (seen[site]["online_count"], seen[site]["offline_count"], seen[site]["placed_device_count"]) == (1, 0, 1)

    def _flagged(client, site_id: int) -> dict:
        response = client.get(f"/api/geo/sites/{site_id}/flagged-hosts")
        assert response.status_code == 200, response.text
        return response.json()

    # The list is the site's own flagged hosts and agrees with the map counts:
    # a flagged host of another site is not on it, nor is one with an unknown state.
    operator = user_client(admin, "geo-operator", features=["floor-plan", "monitoring"], read_groups=[ids["mine"]])
    admin_list = _flagged(admin, site)
    assert [(h["host_id"], h["state"]) for h in admin_list["hosts"]] == [
        (ids["hidden"], "critical"),
        (ids["warn"], "warning"),
    ]
    assert admin_list["health_counts"] == rows[site]["health_counts"]
    assert admin_list["name"] == "Health Site"

    viewer_list = _flagged(viewer, site)
    assert viewer_list["health_counts"] == seen[site]["health_counts"]
    assert viewer_list["hosts"] == [
        {"host_id": ids["warn"], "hostname": "warn-01", "ip_address": "192.0.2.11", "state": "warning"}
    ]
    operator_list = _flagged(operator, site)
    assert operator_list["health_counts"] == _rows(operator)[site]["health_counts"]
    assert len(operator_list["hosts"]) == 1
    operator_host = dict(operator_list["hosts"][0])
    details = operator_host.pop("monitoring")
    assert operator_host == viewer_list["hosts"][0]
    assert details["reason_count"] == 1
    assert details["top_reason"]["alert_id"] == ids["alert"]
    assert details["top_reason"]["message"] == "CPU 95%"
    assert _flagged(admin, empty) == {
        "site_id": empty,
        "name": "Health Empty Site",
        "health_counts": _counts(),
        "hosts": [],
    }
    assert [h["host_id"] for h in _flagged(admin, elsewhere)["hosts"]] == [ids["elsewhere"]]
    # A site with none of the caller's hosts reads like one that does not exist.
    missing = viewer.get("/api/geo/sites/999999/flagged-hosts")
    outside = viewer.get(f"/api/geo/sites/{elsewhere}/flagged-hosts")
    assert missing.status_code == outside.status_code == 404
    assert missing.json() == outside.json()

    assert rows[empty]["health_state"] is None
    assert rows[empty]["health_counts"] == _counts()
    assert (rows[empty]["online_count"], rows[empty]["offline_count"], rows[empty]["unknown_count"]) == (0, 0, 0)


def test_geo_overview_counts_a_down_host_offline(monkeypatch, request):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    admin = admin_client(monkeypatch, request)

    async def _world() -> int:
        group = await db_module.create_group("geo-down")
        host = await db_module.add_host(group, "dead-01", "192.0.2.21", address_confirmed=True)
        for _ in range(2):
            poll = await db_module.create_monitoring_poll(host, poll_status="error")
            await _track_availability_from_poll({"host_id": host, "poll_status": "error", "if_details": []}, poll)
        return host

    host = admin.raw.portal.call(_world)
    site = admin.post("/api/geo/sites", json={"name": "Down Site"}).json()["id"]
    floor = admin.post(f"/api/geo/sites/{site}/floors", json={"name": "Ground"}).json()["id"]
    placed = admin.put(f"/api/geo/floors/{floor}/placements/{host}", json={"x_pct": 0.5, "y_pct": 0.5})
    assert placed.status_code == 200, placed.text

    row = next(r for r in admin.get("/api/geo/overview").json() if r["id"] == site)
    assert row["health_state"] == "down" and row["health_counts"]["down"] == 1
    assert (row["online_count"], row["offline_count"], row["unknown_count"]) == (0, 1, 0)
    listed = admin.get(f"/api/geo/sites/{site}/flagged-hosts").json()
    assert [(h["host_id"], h["state"], h["monitoring"]["top_reason"]["kind"]) for h in listed["hosts"]] == [
        (host, "down", "host_down")
    ]


# ── Floor plans (several per floor) ───────────────────────────────────────────


@pytest.fixture
def plan_dir(tmp_path, monkeypatch):
    """Floor plan images go to a temporary folder."""
    monkeypatch.setattr(floor_images, "IMAGE_DIR", str(tmp_path))
    return tmp_path


def _png(tag: str) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + tag.encode()


def _new_floor(geo_client, site: str = "Plan Site", floor: str = "Warehouse") -> int:
    site_row = geo_client.post("/api/geo/sites", json={"name": site})
    assert site_row.status_code == 201, site_row.text
    floor_row = geo_client.post(f"/api/geo/sites/{site_row.json()['id']}/floors", json={"name": floor})
    assert floor_row.status_code == 201, floor_row.text
    return int(floor_row.json()["id"])


def _add_plan(geo_client, floor_id: int, data: bytes, filename: str = "plan.png", name=None, content_type="image/png"):
    return geo_client.post(
        f"/api/geo/floors/{floor_id}/plans",
        params={"name": name} if name is not None else None,
        files={"file": (filename, data, content_type)},
    )


def _plan(geo_client, floor_id: int, data: bytes, filename: str = "plan.png", **kw) -> dict:
    resp = _add_plan(geo_client, floor_id, data, filename, **kw)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _host(name: str, address: str) -> int:
    async def _create() -> int:
        db = await db_module.get_db()
        try:
            cur = await db.execute("INSERT INTO inventory_groups (name) VALUES (?)", (f"group-{name}",))
            cur2 = await db.execute(
                "INSERT INTO hosts (group_id, hostname, ip_address, status) VALUES (?, ?, ?, 'up')",
                (cur.lastrowid, name, address),
            )
            await db.commit()
            return int(cur2.lastrowid)
        finally:
            await db.close()

    return asyncio.run(_create())


def _message(resp) -> str:
    """The message of an error answer."""
    return resp.json()["error"]["message"]


def _pin(geo_client, floor_id: int, host_id: int, x: float = 0.5, plan_id=None):
    body = {"x_pct": x, "y_pct": 0.5, **({"plan_id": plan_id} if plan_id is not None else {})}
    return geo_client.put(f"/api/geo/floors/{floor_id}/placements/{host_id}", json=body)


def _pins(geo_client, floor_id: int, plan_id=None) -> list[dict]:
    params = {"plan_id": plan_id} if plan_id is not None else None
    resp = geo_client.get(f"/api/geo/floors/{floor_id}/placements", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_plan_name_from_filename():
    assert floor_images.plan_name_from_filename("Ground floor.png") == "Ground floor"
    assert floor_images.plan_name_from_filename("C:\\drawings\\Racks.v2.svg") == "Racks.v2"
    assert floor_images.plan_name_from_filename("/tmp/a/b/Dock.jpg") == "Dock"
    assert floor_images.plan_name_from_filename("Bay\x00 1\x1f.png") == "Bay 1"
    assert floor_images.plan_name_from_filename("   .png") == ""
    assert floor_images.plan_name_from_filename(None) == ""
    assert floor_images.plan_name_from_filename("x" * 300 + ".png") == "x" * 200


def test_floor_holds_several_plans(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    first = _plan(geo_client, floor_id, _png("a"), "Ground floor.png")
    assert first["name"] == "Ground floor" and first["is_main"] and first["floor_id"] == floor_id
    assert set(first) == {
        "id",
        "floor_id",
        "name",
        "image_filename",
        "sort_order",
        "is_main",
        "created_at",
        "updated_at",
    }
    # An automatic name already used gets a suffix; an empty one is "Plan N".
    second = _plan(geo_client, floor_id, _png("b"), "Ground floor.png")
    assert second["name"] == "Ground floor (2)" and not second["is_main"]
    third = _plan(geo_client, floor_id, _png("c"), "   .png")
    assert third["name"] == "Plan 3"
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    racks = _plan(geo_client, floor_id, svg, "Racks.svg", content_type="image/svg+xml")
    assert racks["name"] == "Racks"

    floor = geo_client.get(f"/api/geo/floors/{floor_id}").json()
    assert [p["id"] for p in floor["plans"]] == [first["id"], second["id"], third["id"], racks["id"]]
    assert [p["is_main"] for p in floor["plans"]] == [True, False, False, False]
    assert floor["image_filename"] == first["image_filename"]
    # Each plan's image is served; an SVG under the restrictive CSP.
    image = geo_client.get(f"/api/geo/floors/{floor_id}/plans/{second['id']}/image")
    assert image.status_code == 200 and image.content == _png("b")
    image = geo_client.get(f"/api/geo/floors/{floor_id}/plans/{racks['id']}/image")
    assert image.status_code == 200 and image.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in image.headers["content-security-policy"]
    assert geo_client.get(f"/api/geo/floors/{floor_id}/image").content == _png("a")
    # The site's floors count their plans; the floor PUT answers with them.
    site_id = floor["site_id"]
    floors = geo_client.get(f"/api/geo/sites/{site_id}").json()["floors"]
    assert [(f["id"], f["plan_count"]) for f in floors] == [(floor_id, 4)]
    updated = geo_client.put(f"/api/geo/floors/{floor_id}", json={"floor_number": 2})
    assert updated.status_code == 200 and len(updated.json()["plans"]) == 4


def test_plan_names_given_and_changed(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    racks = _plan(geo_client, floor_id, _png("a"), name="  Racks  ")
    assert racks["name"] == "Racks"
    taken = _add_plan(geo_client, floor_id, _png("b"), name="Racks")
    assert taken.status_code == 409
    assert _message(taken) == "A plan named 'Racks' already exists on this floor."
    assert len(list(plan_dir.iterdir())) == 1  # the refused upload's file is gone
    for bad in ("   ", "x" * 201):
        assert _add_plan(geo_client, floor_id, _png("b"), name=bad).status_code == 422, bad
    # An automatic name never conflicts.
    assert _plan(geo_client, floor_id, _png("b"), "Racks.png")["name"] == "Racks (2)"
    dock = _plan(geo_client, floor_id, _png("c"), name="Dock")

    url = f"/api/geo/floors/{floor_id}/plans/{dock['id']}"
    assert geo_client.put(url, json={}).status_code == 422
    assert geo_client.put(url, json={"name": " "}).status_code == 422
    clash = geo_client.put(url, json={"name": "Racks"})
    assert clash.status_code == 409 and _message(clash) == "A plan named 'Racks' already exists on this floor."
    renamed = geo_client.put(url, json={"name": "Loading dock"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Loading dock"
    assert geo_client.put(url, json={"name": "Loading dock"}).status_code == 200  # its own name


def test_make_a_plan_the_main_plan(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    first = _plan(geo_client, floor_id, _png("a"), "One.png")
    second = _plan(geo_client, floor_id, _png("b"), "Two.png")
    third = _plan(geo_client, floor_id, _png("c"), "Three.png")
    made = geo_client.put(f"/api/geo/floors/{floor_id}/plans/{third['id']}", json={"main": True})
    assert made.status_code == 200 and made.json()["is_main"]
    floor = geo_client.get(f"/api/geo/floors/{floor_id}").json()
    assert [p["id"] for p in floor["plans"]] == [third["id"], first["id"], second["id"]]
    assert floor["image_filename"] == third["image_filename"]
    assert geo_client.get(f"/api/geo/floors/{floor_id}/image").content == _png("c")
    # Only the plan writes set the mirror.
    asyncio.run(db_module.update_geo_floor(floor_id, image_filename="floor_1_elsewhere.png"))
    assert geo_client.get(f"/api/geo/floors/{floor_id}").json()["image_filename"] == third["image_filename"]


def test_replace_a_plan_image_keeps_its_pins(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    plan = _plan(geo_client, floor_id, _png("a"))
    host = _host("sw-plan-01", "192.0.2.11")
    assert _pin(geo_client, floor_id, host, 0.2).status_code == 200
    resp = geo_client.post(
        f"/api/geo/floors/{floor_id}/plans/{plan['id']}/image", files={"file": ("new.png", _png("z"), "image/png")}
    )
    assert resp.status_code == 200, resp.text
    replaced = resp.json()
    assert replaced["id"] == plan["id"] and replaced["name"] == plan["name"]
    assert replaced["image_filename"] != plan["image_filename"]
    assert sorted(p.name for p in plan_dir.iterdir()) == [replaced["image_filename"]]
    assert geo_client.get(f"/api/geo/floors/{floor_id}").json()["image_filename"] == replaced["image_filename"]
    assert [(p["host_id"], p["plan_id"], p["x_pct"]) for p in _pins(geo_client, floor_id)] == [(host, plan["id"], 0.2)]


def test_delete_a_plan_removes_its_pins_and_promotes_the_next(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    first = _plan(geo_client, floor_id, _png("a"), "One.png")
    second = _plan(geo_client, floor_id, _png("b"), "Two.png")
    host = _host("sw-plan-02", "192.0.2.12")
    assert _pin(geo_client, floor_id, host, 0.1, plan_id=first["id"]).status_code == 200
    assert _pin(geo_client, floor_id, host, 0.9, plan_id=second["id"]).status_code == 200

    assert geo_client.delete(f"/api/geo/floors/{floor_id}/plans/{first['id']}").json() == {"ok": True}
    floor = geo_client.get(f"/api/geo/floors/{floor_id}").json()
    assert [(p["id"], p["is_main"]) for p in floor["plans"]] == [(second["id"], True)]
    assert floor["image_filename"] == second["image_filename"]
    assert sorted(p.name for p in plan_dir.iterdir()) == [second["image_filename"]]
    assert [(p["plan_id"], p["x_pct"]) for p in _pins(geo_client, floor_id)] == [(second["id"], 0.9)]
    assert geo_client.delete(f"/api/geo/floors/{floor_id}/plans/{first['id']}").status_code == 404

    # The last plan: the floor has no image again.
    assert geo_client.delete(f"/api/geo/floors/{floor_id}/plans/{second['id']}").status_code == 200
    floor = geo_client.get(f"/api/geo/floors/{floor_id}").json()
    assert floor["plans"] == [] and floor["image_filename"] is None
    assert geo_client.get(f"/api/geo/floors/{floor_id}/image").status_code == 404
    assert list(plan_dir.iterdir()) == [] and _pins(geo_client, floor_id) == []


def test_plans_with_the_same_bytes_share_a_file(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    first = _plan(geo_client, floor_id, _png("same"), "One.png")
    second = _plan(geo_client, floor_id, _png("same"), "Two.png")
    assert first["image_filename"] == second["image_filename"]
    assert geo_client.delete(f"/api/geo/floors/{floor_id}/plans/{first['id']}").status_code == 200
    assert [p.name for p in plan_dir.iterdir()] == [second["image_filename"]]
    assert geo_client.get(f"/api/geo/floors/{floor_id}/plans/{second['id']}/image").status_code == 200
    # Replacing one image of two that share a file keeps the file.
    third = _plan(geo_client, floor_id, _png("same"), "Three.png")
    resp = geo_client.post(
        f"/api/geo/floors/{floor_id}/plans/{third['id']}/image", files={"file": ("x.png", _png("other"), "image/png")}
    )
    assert resp.status_code == 200
    assert second["image_filename"] in {p.name for p in plan_dir.iterdir()}


def test_pins_are_per_plan(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    first = _plan(geo_client, floor_id, _png("a"), "One.png")
    second = _plan(geo_client, floor_id, _png("b"), "Two.png")
    host = _host("sw-plan-03", "192.0.2.13")
    placed = _pin(geo_client, floor_id, host, 0.3)  # no plan_id: the main plan
    assert placed.status_code == 200 and placed.json()["plan_id"] == first["id"]
    assert _pin(geo_client, floor_id, host, 0.7, plan_id=second["id"]).json()["plan_id"] == second["id"]
    assert _pin(geo_client, floor_id, host, 0.4, plan_id=first["id"]).status_code == 200  # moved, not added

    assert [(p["plan_id"], p["x_pct"]) for p in _pins(geo_client, floor_id)] == [(first["id"], 0.4)]
    assert [(p["plan_id"], p["x_pct"]) for p in _pins(geo_client, floor_id, second["id"])] == [(second["id"], 0.7)]
    assert len(asyncio.run(db_module.get_geo_placements(floor_id))) == 2  # every pin of the floor

    url = f"/api/geo/floors/{floor_id}/placements/{host}"
    assert geo_client.delete(url, params={"plan_id": second["id"]}).status_code == 200
    assert _pins(geo_client, floor_id, second["id"]) == []
    assert geo_client.delete(url, params={"plan_id": second["id"]}).status_code == 404
    assert geo_client.delete(url).status_code == 200  # the main plan's pin
    assert _pins(geo_client, floor_id, first["id"]) == []


def test_pins_on_a_floor_without_plans_move_to_its_first_plan(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    host = _host("sw-plan-04", "192.0.2.14")
    placed = _pin(geo_client, floor_id, host, 0.6)
    assert placed.status_code == 200 and placed.json()["plan_id"] == 0
    assert [p["plan_id"] for p in _pins(geo_client, floor_id)] == [0]
    assert [p["plan_id"] for p in _pins(geo_client, floor_id, 0)] == [0]

    plan = _plan(geo_client, floor_id, _png("a"))
    assert [(p["plan_id"], p["x_pct"]) for p in _pins(geo_client, floor_id)] == [(plan["id"], 0.6)]
    # 0 is no plan of a floor that has plans.
    assert geo_client.get(f"/api/geo/floors/{floor_id}/placements", params={"plan_id": 0}).status_code == 404
    assert _pin(geo_client, floor_id, host, plan_id=0).status_code == 404


def test_floor_image_route_sets_the_main_plan(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    created = geo_client.post(
        f"/api/geo/floors/{floor_id}/image", files={"file": ("Level 1.png", _png("a"), "image/png")}
    )
    assert created.status_code == 200, created.text
    assert set(created.json()) == {"ok", "filename"}
    plans = geo_client.get(f"/api/geo/floors/{floor_id}").json()["plans"]
    assert [(p["name"], p["image_filename"]) for p in plans] == [("Level 1", created.json()["filename"])]
    _plan(geo_client, floor_id, _png("b"), "Other.png")

    replaced = geo_client.post(f"/api/geo/floors/{floor_id}/image", files={"file": ("x.png", _png("c"), "image/png")})
    assert replaced.status_code == 200
    floor = geo_client.get(f"/api/geo/floors/{floor_id}").json()
    assert [p["name"] for p in floor["plans"]] == ["Level 1", "Other"]
    assert floor["plans"][0]["image_filename"] == replaced.json()["filename"] == floor["image_filename"]
    assert created.json()["filename"] not in {p.name for p in plan_dir.iterdir()}
    assert geo_client.get(f"/api/geo/floors/{floor_id}/image").content == _png("c")


def test_deleting_a_floor_or_site_removes_every_plan_file(geo_client, plan_dir):
    floor_id = _new_floor(geo_client)
    _plan(geo_client, floor_id, _png("a"))
    _plan(geo_client, floor_id, _png("b"))
    assert len(list(plan_dir.iterdir())) == 2
    assert geo_client.delete(f"/api/geo/floors/{floor_id}").status_code == 200
    assert list(plan_dir.iterdir()) == []

    other = _new_floor(geo_client, site="Plan Site 2")
    _plan(geo_client, other, _png("c"))
    _plan(geo_client, other, _png("d"))
    site_id = geo_client.get(f"/api/geo/floors/{other}").json()["site_id"]
    assert geo_client.delete(f"/api/geo/sites/{site_id}").status_code == 200
    assert list(plan_dir.iterdir()) == []


def test_a_floor_holds_at_most_so_many_plans(geo_client, plan_dir, monkeypatch):
    assert floor_images.MAX_PLANS_PER_FLOOR == 50
    monkeypatch.setattr(floor_images, "MAX_PLANS_PER_FLOOR", 2)
    floor_id = _new_floor(geo_client)
    _plan(geo_client, floor_id, _png("a"))
    _plan(geo_client, floor_id, _png("b"))
    full = _add_plan(geo_client, floor_id, _png("c"))
    assert full.status_code == 409 and _message(full) == "A floor holds at most 2 plans."
    assert len(list(plan_dir.iterdir())) == 2


def test_plan_routes_answer_404_for_a_plan_of_another_floor(geo_client, plan_dir):
    floor_a = _new_floor(geo_client)
    floor_b = _new_floor(geo_client, site="Plan Site B")
    plan = _plan(geo_client, floor_a, _png("a"))
    _plan(geo_client, floor_b, _png("b"))
    host = _host("sw-plan-05", "192.0.2.15")
    base = f"/api/geo/floors/{floor_b}/plans/{plan['id']}"
    answers = [
        geo_client.put(base, json={"name": "Moved"}),
        geo_client.post(f"{base}/image", files={"file": ("x.png", _png("c"), "image/png")}),
        geo_client.get(f"{base}/image"),
        geo_client.delete(base),
        geo_client.get(f"/api/geo/floors/{floor_b}/placements", params={"plan_id": plan["id"]}),
        _pin(geo_client, floor_b, host, plan_id=plan["id"]),
        geo_client.delete(f"/api/geo/floors/{floor_b}/placements/{host}", params={"plan_id": plan["id"]}),
    ]
    for resp in answers:
        assert (resp.status_code, _message(resp)) == (404, "Floor plan not found"), resp.request.url
    missing = _add_plan(geo_client, 999999, _png("d"))
    assert (missing.status_code, _message(missing)) == (404, "Floor not found")
    assert geo_client.get(f"/api/geo/floors/{floor_a}").json()["plans"][0]["name"] == plan["name"]


def test_plan_upload_refuses_a_type_or_size_it_does_not_take(geo_client, plan_dir, monkeypatch):
    floor_id = _new_floor(geo_client)
    resp = _add_plan(geo_client, floor_id, b"just text", "notes.txt", content_type="text/plain")
    assert (resp.status_code, _message(resp)) == (400, floor_images.UNSUPPORTED_TYPE)
    monkeypatch.setattr(geolocation_routes, "_MAX_IMAGE_BYTES", 8)
    resp = _add_plan(geo_client, floor_id, _png("too big"))
    assert (resp.status_code, _message(resp)) == (413, floor_images.TOO_LARGE)
    assert list(plan_dir.iterdir()) == []
    assert geo_client.get(f"/api/geo/floors/{floor_id}").json()["plans"] == []


def test_migration_0190_makes_a_plan_of_each_floor_image(geo_client):
    with_image = _new_floor(geo_client)
    without = _new_floor(geo_client, site="Plan Site 2")
    host_a = _host("sw-mig-01", "192.0.2.21")
    host_b = _host("sw-mig-02", "192.0.2.22")

    async def before_0190():
        # An installed database: pins unique per floor and host (under any
        # name, by a constraint or a bare index), an image on the floor and
        # no plans.
        await pg_raw.execute("DROP INDEX idx_geo_placements_floor_host_plan")
        await pg_raw.execute("ALTER TABLE geo_placements ADD CONSTRAINT pins_once UNIQUE (floor_id, host_id)")
        await pg_raw.execute("CREATE UNIQUE INDEX idx_pins_once ON geo_placements (host_id, floor_id)")
        await pg_raw.execute("UPDATE geo_floors SET image_filename = 'floor_1_0123abcd.png' WHERE id = $1", with_image)
        await pg_raw.execute(
            "INSERT INTO geo_placements (floor_id, host_id) VALUES ($1, $3), ($1, $4), ($2, $3)",
            with_image,
            without,
            host_a,
            host_b,
        )

    asyncio.run(before_0190())
    migration = importlib.import_module("routes.migrations.0190_geo_floor_plans")

    async def migrate():
        conn = await db_module.get_db()
        try:
            await migration.up(conn)
            await migration.up(conn)  # again: nothing changes
        finally:
            await conn.close()

    asyncio.run(migrate())
    [plan] = asyncio.run(db_module.list_geo_floor_plans(with_image))
    assert (plan["name"], plan["image_filename"], plan["is_main"]) == ("Plan 1", "floor_1_0123abcd.png", True)
    assert asyncio.run(db_module.list_geo_floor_plans(without)) == []
    pins = asyncio.run(db_module.get_geo_placements(with_image))
    assert sorted((p["host_id"], p["plan_id"]) for p in pins) == [(host_a, plan["id"]), (host_b, plan["id"])]
    assert [p["plan_id"] for p in asyncio.run(db_module.get_geo_placements(without))] == [0]

    async def uniques() -> list[str]:
        rows = await pg_raw.fetch(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'geo_placements' AND indexdef LIKE 'CREATE UNIQUE%'"
        )
        return sorted(r[0] for r in rows)

    assert asyncio.run(uniques()) == ["geo_placements_pkey", "idx_geo_placements_floor_host_plan"]
    assert migration.VERSION == 190
