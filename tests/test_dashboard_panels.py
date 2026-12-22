"""Dashboard panel edits stay inside the dashboard named in the URL
(``netcontrol.routes.dashboards``, ``routes.db.metrics``): the owner check
runs on that dashboard, so a panel id from another dashboard must miss.
Also the annotation feed's ``start``/``end`` window, compared as times."""

from __future__ import annotations

import asyncio

import pytest
import routes.database as db

import pg_raw
from mcp_helpers import CsrfClient, admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


async def _two_dashboards() -> tuple[dict, dict, dict]:
    mine = await db.create_dashboard("Mine", owner="admin")
    theirs = await db.create_dashboard("Theirs", owner="someone-else")
    panel = await db.create_dashboard_panel(theirs["id"], title="Their panel")
    return mine, theirs, panel


async def test_a_panel_of_another_dashboard_is_not_updated_or_deleted() -> None:
    mine, theirs, panel = await _two_dashboards()
    assert await db.update_dashboard_panel(mine["id"], panel["id"], title="Hijacked") is None
    assert await db.delete_dashboard_panel(mine["id"], panel["id"]) is False
    [kept] = (await db.get_dashboard(theirs["id"]))["panels"]
    assert kept["title"] == "Their panel"


async def test_a_panel_of_its_own_dashboard_is_updated_and_deleted() -> None:
    _, theirs, panel = await _two_dashboards()
    updated = await db.update_dashboard_panel(theirs["id"], panel["id"], title="Renamed")
    assert updated is not None and updated["title"] == "Renamed"
    assert await db.delete_dashboard_panel(theirs["id"], panel["id"]) is True
    assert (await db.get_dashboard(theirs["id"]))["panels"] == []


def test_the_api_answers_404_for_a_panel_of_another_dashboard(admin) -> None:
    mine = admin.post("/api/dashboards", json={"name": "Mine"}).json()
    other = admin.post("/api/dashboards", json={"name": "Other"}).json()
    panel = admin.post(f"/api/dashboards/{other['id']}/panels", json={"title": "Other panel"}).json()
    url = f"/api/dashboards/{mine['id']}/panels/{panel['id']}"
    assert admin.put(url, json={"title": "Hijacked"}).status_code == 404
    assert admin.delete(url).status_code == 404
    assert admin.get(f"/api/dashboards/{other['id']}").json()["panels"][0]["title"] == "Other panel"


def test_an_empty_panel_update_answers_with_the_unchanged_panel(admin) -> None:
    mine = admin.post("/api/dashboards", json={"name": "Mine"}).json()
    other = admin.post("/api/dashboards", json={"name": "Other"}).json()
    panel = admin.post(f"/api/dashboards/{mine['id']}/panels", json={"title": "Kept"}).json()
    resp = admin.put(f"/api/dashboards/{mine['id']}/panels/{panel['id']}", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == panel["id"] and resp.json()["title"] == "Kept"
    # Still a miss for a panel of another dashboard or one that does not exist.
    assert admin.put(f"/api/dashboards/{other['id']}/panels/{panel['id']}", json={}).status_code == 404
    assert admin.put(f"/api/dashboards/{mine['id']}/panels/{panel['id'] + 1000}", json={}).status_code == 404


def test_a_new_dashboard_belongs_to_its_creator(admin) -> None:
    """The owner is the session user (it used to be stored empty, which
    locked the creator out of their own dashboard)."""
    from mcp_helpers import user_client

    creator = user_client(admin, "dash-creator", features=["dashboard"])
    created = creator.post("/api/dashboards", json={"name": "Creator board"})
    assert created.status_code == 201, created.text
    assert created.json()["owner"] == "dash-creator"
    assert creator.get(f"/api/dashboards/{created.json()['id']}").status_code == 200
    assert [d["name"] for d in creator.get("/api/dashboards").json()["dashboards"]] == ["Creator board"]

    stranger = user_client(admin, "dash-stranger", features=["dashboard"])
    assert stranger.get(f"/api/dashboards/{created.json()['id']}").status_code == 403
    assert admin.get(f"/api/dashboards/{created.json()['id']}").status_code == 200


def test_annotations_start_and_end_compare_as_times(admin) -> None:
    """Audit events store ``2026-01-02 10:00:00`` (UTC, a space); ``start``
    and ``end`` are times in any ISO 8601 form (the dashboard sends
    ``toISOString()``), so an event on the boundary day is kept or left out
    by its time, not by how the two texts sort."""
    for at, action in (
        ("2026-01-01 23:30:00", "annotation-before"),
        ("2026-01-02 10:00:00", "annotation-boundary"),
        ("2026-01-03 01:00:00", "annotation-after"),
    ):
        asyncio.run(
            pg_raw.execute(
                "INSERT INTO audit_events (timestamp, category, action, detail) VALUES ($1, 'config', $2, '')",
                at,
                action,
            )
        )

    def actions(**window: str) -> list[str]:
        resp = admin.get("/api/annotations", params={"categories": "config", **window})
        assert resp.status_code == 200, resp.text
        return [a["title"] for a in resp.json()["annotations"] if a["title"].startswith("annotation-")]

    # The boundary day is inside a start at its midnight (toISOString form).
    assert actions(start="2026-01-02T00:00:00.000Z", end="2026-01-02T23:59:59.999Z") == ["annotation-boundary"]
    # An offset counts: 11:00+02:00 is 09:00 UTC, before the 10:00 event.
    assert actions(start="2026-01-02T11:00:00+02:00", end="2026-01-03T00:00:00Z") == ["annotation-boundary"]
    assert actions(start="2026-01-01T00:00:00Z", end="2026-01-02T11:00:00+02:00") == ["annotation-before"]
    # A space for the T, and no offset (UTC).
    assert actions(start="2026-01-02 09:00:00", end="2026-01-02 11:00:00") == ["annotation-boundary"]

    for name in ("start", "end"):
        resp = admin.get("/api/annotations", params={name: "yesterday"})
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["message"] == f"Invalid {name}: give an ISO 8601 time such as 2026-07-09T10:00:00Z"


def test_annotations_name_the_host_an_event_is_about(admin) -> None:
    """An event whose detail names a host (``host_id=5``) carries its id and
    name, so the Dashboard feed links it to the device page; an event about
    no host, or a host since deleted, carries no name."""

    async def seed() -> int:
        group = await db.create_group("annotation-group")
        host = await db.add_host(group, "annotated-rtr.example.com", "192.0.2.60")
        for action, detail in (
            ("annotation-host", f"host_id={host} interface Gi0/1"),
            ("annotation-gone", "host_id=999999"),
            ("annotation-none", "settings saved"),
        ):
            await pg_raw.execute(
                "INSERT INTO audit_events (timestamp, category, action, detail) VALUES ($1, 'config', $2, $3)",
                "2026-02-01 10:00:00",
                action,
                detail,
            )
        return host

    host = asyncio.run(seed())
    resp = admin.get("/api/annotations", params={"categories": "config", "start": "2026-02-01T00:00:00Z"})
    assert resp.status_code == 200, resp.text
    found = {a["title"]: (a["host_id"], a["hostname"]) for a in resp.json()["annotations"]}
    assert found["annotation-host"] == (host, "annotated-rtr.example.com")
    assert found["annotation-gone"] == (999999, None)
    assert found["annotation-none"] == (None, None)


def test_annotations_of_one_host_name_no_host_outside_the_callers_groups(admin) -> None:
    """A user limited to some inventory groups reads the events of one host
    it may read: an event that also names a host outside its groups is about
    the host asked for, and ``host_id=1`` does not match ``host_id=15``."""

    async def seed() -> tuple[int, int]:
        mine = await db.create_group("annotation-mine")
        theirs = await db.create_group("annotation-theirs")
        readable = await db.add_host(mine, "readable-rtr.example.com", "192.0.2.61")
        hidden = await db.add_host(theirs, "hidden-rtr.example.com", "198.51.100.61")
        for action, detail in (
            ("annotation-both", f"host_id={hidden} peer of host={readable}"),
            ("annotation-prefix", f"host_id={readable}5"),
        ):
            await pg_raw.execute(
                "INSERT INTO audit_events (timestamp, category, action, detail) VALUES ($1, 'config', $2, $3)",
                "2026-02-02 10:00:00",
                action,
                detail,
            )
        return mine, readable

    mine, readable = asyncio.run(seed())
    scoped = user_client(admin, "annotation-reader", features=["dashboard"], read_groups=[mine])
    resp = scoped.get(
        "/api/annotations",
        params={"categories": "config", "host_id": readable, "start": "2026-02-02T00:00:00Z"},
    )
    assert resp.status_code == 200, resp.text
    found = {a["title"]: (a["host_id"], a["hostname"]) for a in resp.json()["annotations"]}
    assert found == {"annotation-both": (readable, "readable-rtr.example.com")}
    assert "hidden-rtr" not in resp.text


def test_a_text_panel_note_over_the_limit_is_refused_by_the_api(admin) -> None:
    import json

    dash = admin.post("/api/dashboards", json={"name": "Notes"}).json()
    base = f"/api/dashboards/{dash['id']}/panels"
    ok = json.dumps({"text": "x" * 2000})
    long = json.dumps({"text": "x" * 2001})
    made = admin.post(base, json={"chart_type": "text", "metric_query_json": ok})
    assert made.status_code == 201, made.text
    assert admin.post(base, json={"chart_type": "text", "metric_query_json": long}).status_code == 422
    url = f"{base}/{made.json()['id']}"
    assert admin.put(url, json={"metric_query_json": long}).status_code == 422
    assert admin.put(url, json={"title": "Renamed"}).status_code == 200
