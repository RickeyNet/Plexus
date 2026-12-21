"""Exporting a custom dashboard as a file and importing one: a round trip keeps
the panels, an import is its caller's own and private, and a file that is
malformed or names a host or group the caller may not read stores nothing."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest
import routes.database as db

import pg_raw
from mcp_helpers import CsrfClient, admin_client, user_client

FEATURES = ["dashboard", "monitoring"]


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _board(client: CsrfClient, query: str = '{"metric": "cpu_percent", "host": "*"}') -> int:
    board = client.post(
        "/api/dashboards",
        json={
            "name": "Core view",
            "description": "Edge routers",
            "variables_json": '[{"name": "host", "type": "host"}]',
            "layout_json": '{"cols": 12}',
        },
    ).json()
    for title, chart in (("CPU", "line"), ("Note", "text")):
        made = client.post(
            f"/api/dashboards/{board['id']}/panels",
            json={
                "title": title,
                "chart_type": chart,
                "metric_query_json": query if chart == "line" else '{"text": "hello"}',
                "grid_x": 2,
                "grid_y": 3,
                "grid_w": 5,
                "grid_h": 4,
                "options_json": '{"unit": "%"}',
            },
        )
        assert made.status_code == 201, made.text
    return board["id"]


def _count(owner: str | None = None) -> int:
    return len(asyncio.run(db.list_dashboards()))


def _panel_summary(dashboard: dict) -> list[tuple]:
    return [
        (
            p["title"],
            p["chart_type"],
            json.loads(p["metric_query_json"]),
            json.loads(p["options_json"]),
            (p["grid_x"], p["grid_y"], p["grid_w"], p["grid_h"]),
        )
        for p in sorted(dashboard["panels"], key=lambda p: p["title"])
    ]


def test_a_round_trip_keeps_the_panels_and_makes_a_private_copy(admin) -> None:
    source = _board(admin)
    admin.put(f"/api/dashboards/{source}", json={"shared_with": {"roles": ["user"], "groups": []}})
    exported = admin.get(f"/api/dashboards/{source}/export")
    assert exported.status_code == 200, exported.text
    doc = exported.json()
    assert doc["format"] == "plexus-dashboard" and doc["version"] == 1
    # No ids, owner or sharing travel with the file.
    assert "id" not in doc and "owner" not in doc and "shared_with" not in doc
    assert all("id" not in p for p in doc["panels"])

    owner = user_client(admin, "imp-owner", features=FEATURES)
    made = owner.post("/api/dashboards/import", json=doc)
    assert made.status_code == 201, made.text
    copy_ = made.json()
    assert copy_["id"] != source and copy_["owner"] == "imp-owner" and copy_["can_edit"] is True
    assert copy_["shared_with"] == {"roles": [], "groups": []}
    original = admin.get(f"/api/dashboards/{source}").json()
    assert (copy_["name"], copy_["description"]) == ("Core view", "Edge routers")
    assert json.loads(copy_["variables_json"]) == json.loads(original["variables_json"])
    assert json.loads(copy_["layout_json"]) == json.loads(original["layout_json"])
    assert _panel_summary(copy_) == _panel_summary(original)
    # Exporting the copy again gives the same file.
    assert owner.get(f"/api/dashboards/{copy_['id']}/export").json() == doc
    # Importing twice makes two dashboards; the first is untouched.
    assert owner.post("/api/dashboards/import", json=doc).status_code == 201
    assert owner.get(f"/api/dashboards/{copy_['id']}").status_code == 200


def test_export_follows_who_may_open_the_dashboard(admin) -> None:
    owner = user_client(admin, "exp-owner", features=FEATURES)
    viewer = user_client(admin, "exp-viewer", features=FEATURES)
    board = _board(owner)
    url = f"/api/dashboards/{board}/export"
    assert viewer.get(url).status_code == 403
    assert admin.get("/api/dashboards/999999/export").status_code == 404
    owner.put(f"/api/dashboards/{board}", json={"shared_with": {"roles": ["user"], "groups": []}})
    assert viewer.get(url).status_code == 200


def test_a_damaged_stored_dashboard_still_exports(admin) -> None:
    board = _board(admin)
    asyncio.run(
        pg_raw.execute("UPDATE dashboards SET layout_json = $1, variables_json = $2 WHERE id = $3", "{oops", "7", board)
    )
    asyncio.run(
        pg_raw.execute(
            "UPDATE dashboard_panels SET metric_query_json = $1, options_json = $2 WHERE dashboard_id = $3",
            "",
            "[]",
            board,
        )
    )
    doc = admin.get(f"/api/dashboards/{board}/export").json()
    assert doc["layout"] == {} and doc["variables"] == []
    assert all(p["metric_query"] == {} and p["options"] == {} for p in doc["panels"])
    assert admin.post("/api/dashboards/import", json=doc).status_code == 201


def _doc(admin: CsrfClient) -> dict:
    return admin.get(f"/api/dashboards/{_board(admin)}/export").json()


def _mutations(doc: dict) -> list[dict]:
    def with_(fn) -> dict:
        d = copy.deepcopy(doc)
        fn(d)
        return d

    return [
        with_(lambda d: d.update(format="other")),
        with_(lambda d: d.update(version=2)),
        with_(lambda d: d.pop("version")),
        with_(lambda d: d.update(name="  ")),
        with_(lambda d: d.update(name="x" * 201)),
        with_(lambda d: d.update(variables={"a": 1})),
        with_(lambda d: d.update(layout=[])),
        with_(lambda d: d.update(panels="nope")),
        with_(lambda d: d["panels"].__setitem__(1, 5)),
        with_(lambda d: d["panels"][1].update(chart_type="pie")),
        with_(lambda d: d["panels"][1].update(metric_query="x")),
        with_(lambda d: d["panels"][1]["grid"].update(w=0)),
        with_(lambda d: d["panels"][1]["grid"].update(x="3")),
        with_(lambda d: d.update(panels=d["panels"] * 51)),
    ]


def test_malformed_files_are_refused_and_store_nothing(admin) -> None:
    doc = _doc(admin)
    before = _count()
    for bad in _mutations(doc):
        resp = admin.post("/api/dashboards/import", json=bad)
        assert resp.status_code == 422, (resp.status_code, resp.text[:200])
        assert resp.json()["detail"]["fields"]
    # A body that is not an object at all.
    assert admin.post("/api/dashboards/import", json=[1, 2]).status_code == 422
    assert (
        admin.post(
            "/api/dashboards/import", content=b"not json", headers={"content-type": "application/json"}
        ).status_code
        == 422
    )
    assert _count() == before


def test_every_failing_field_is_named_in_one_answer(admin) -> None:
    doc = _doc(admin)
    doc["name"] = ""
    doc["panels"][0]["chart_type"] = "pie"
    doc["panels"][1]["grid"]["h"] = -1
    fields = admin.post("/api/dashboards/import", json=doc).json()["detail"]["fields"]
    assert set(fields) == {"name", "panels[0].chart_type", "panels[1].grid.h"}


def test_a_failure_while_storing_leaves_no_partial_dashboard(admin) -> None:
    good = {
        "title": "CPU",
        "chart_type": "line",
        "metric_query_json": "{}",
        "options_json": "{}",
        "grid_x": 0,
        "grid_y": 0,
        "grid_w": 6,
        "grid_h": 4,
    }
    before = _count()
    # The second panel lacks a column value: the dashboard row and the first panel were already written.
    with pytest.raises(Exception, match="not-null"):
        asyncio.run(db.import_dashboard("Half", "", "someone", "{}", "[]", [good, {**good, "title": None}]))
    with pytest.raises(KeyError):
        asyncio.run(db.import_dashboard("Half", "", "someone", "{}", "[]", [good, {"title": "x"}]))
    assert _count() == before
    assert asyncio.run(pg_raw.fetchval("SELECT count(*) FROM dashboard_panels")) == 0


def test_a_host_or_group_of_odd_digits_is_not_a_server_error(admin) -> None:
    """A superscript digit is a name, and thousands of digits an id that
    names nothing: neither makes int() raise into a 500."""
    doc = _doc(admin)
    before = _count()
    for query, status in (
        ({"host": "\u00b2"}, 201),
        ({"group": "\u0663"}, 201),
        ({"host": "1" * 5000}, 422),
        ({"group": "9" * 19}, 422),
    ):
        d = copy.deepcopy(doc)
        d["panels"][0]["metric_query"].update(query)
        resp = admin.post("/api/dashboards/import", json=d)
        assert resp.status_code == status, (query, resp.text)
        if status == 422:
            key = next(iter(query))
            assert f"panels[0].metric_query.{key}" in resp.json()["detail"]["fields"]
    assert _count() == before + 2


def test_a_host_or_group_the_caller_may_not_read_is_refused(admin) -> None:
    async def seed() -> tuple[int, int, int, int]:
        shown, hidden = await db.create_group("imp-shown"), await db.create_group("imp-hidden")
        a = await db.add_host(shown, "shown.example.com", "192.0.2.81")
        b = await db.add_host(hidden, "hidden.example.com", "192.0.2.82")
        return shown, hidden, a, b

    shown, hidden, host_a, host_b = asyncio.run(seed())
    viewer = user_client(admin, "imp-viewer", features=FEATURES, read_groups=[shown])
    doc = _doc(admin)
    before = _count()

    def refused(**query) -> dict:
        d = copy.deepcopy(doc)
        d["panels"][0]["metric_query"].update(query)
        resp = viewer.post("/api/dashboards/import", json=d)
        assert resp.status_code == 422, resp.text
        assert "hidden.example.com" not in resp.text
        return resp.json()["detail"]["fields"]

    assert set(refused(host=str(host_b))) == {"panels[0].metric_query.host"}
    assert set(refused(group=str(hidden))) == {"panels[0].metric_query.group"}
    # An id that does not exist answers the same as one the caller may not read.
    assert refused(host="999999") == {"panels[0].metric_query.host": "The host 999999 is not available here."}
    assert refused(host=str(host_b), group=str(hidden)).keys() == {
        "panels[0].metric_query.host",
        "panels[0].metric_query.group",
    }
    assert _count() == before

    ok = copy.deepcopy(doc)
    ok["panels"][0]["metric_query"].update(host=str(host_a), group=str(shown))
    assert viewer.post("/api/dashboards/import", json=ok).status_code == 201
    # An unrestricted caller may name any host, but not one that is gone.
    ok["panels"][0]["metric_query"].update(host=str(host_b), group=str(hidden))
    assert admin.post("/api/dashboards/import", json=ok).status_code == 201
    ok["panels"][0]["metric_query"].update(host="999999")
    assert admin.post("/api/dashboards/import", json=ok).status_code == 422


def test_a_variable_default_naming_an_unreadable_host_or_group_is_refused(admin) -> None:
    async def seed() -> tuple[int, int, int, int]:
        shown, hidden = await db.create_group("impv-shown"), await db.create_group("impv-hidden")
        a = await db.add_host(shown, "shown-v.example.com", "192.0.2.83")
        b = await db.add_host(hidden, "hidden-v.example.com", "192.0.2.84")
        return shown, hidden, a, b

    shown, hidden, host_a, host_b = asyncio.run(seed())
    viewer = user_client(admin, "impv-viewer", features=FEATURES, read_groups=[shown])
    doc = _doc(admin)
    before = _count()

    def post(client, *variables):
        d = copy.deepcopy(doc)
        d["variables"] = list(variables)
        return client.post("/api/dashboards/import", json=d)

    resp = post(
        viewer,
        {"name": "h", "type": "host", "default": str(host_b)},
        {"name": "g", "type": "group", "default": str(hidden)},
        {"name": "x", "type": "host", "default": "999999"},
    )
    assert resp.status_code == 422, resp.text
    assert set(resp.json()["detail"]["fields"]) == {
        "variables[0].default",
        "variables[1].default",
        "variables[2].default",
    }
    assert "hidden-v.example.com" not in resp.text
    assert _count() == before
    # Readable ids, names, "*" and blanks are stored as they are.
    ok = post(
        viewer,
        {"name": "h", "type": "host", "default": str(host_a)},
        {"name": "g", "type": "group", "default": str(shown)},
        {"name": "n", "type": "host", "default": "*"},
        {"name": "b", "type": "group"},
    )
    assert ok.status_code == 201, ok.text


def test_import_needs_the_dashboard_feature_and_is_audited(admin) -> None:
    doc = _doc(admin)
    plain = user_client(admin, "imp-nofeature", features=["inventory"])
    before = _count()
    assert plain.post("/api/dashboards/import", json=doc).status_code == 403
    assert _count() == before
    assert admin.post("/api/dashboards/import", json=doc).status_code == 201
    events = admin.get("/api/admin/audit-events", params={"limit": 1000})
    assert events.status_code == 200, events.text
    assert "imported with 2 panels" in events.text
