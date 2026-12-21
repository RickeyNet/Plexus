"""Saved map views (``/api/topology/views``): each user's own, the shared
node layout untouched. All names are invented."""

from __future__ import annotations

import routes.database as db

from mcp_helpers import user_client
from test_snmp_traps import admin  # noqa: F401 - fixture

PATH = "/api/topology/views"


def test_views_are_each_users_own(admin):  # noqa: F811
    alice = user_client(admin, "tv-alice", features=["topology"])
    bob = user_client(admin, "tv-bob", features=["topology"])
    saved = alice.post(
        PATH,
        json={
            "name": "Core",
            "state": {"group": "3", "layout": "circular", "overlay": ["stp", "bogus", "util"], "junk": 1},
        },
    )
    assert saved.status_code == 200, saved.text
    view_id = saved.json()["id"]
    [row] = alice.get(PATH).json()
    assert row["name"] == "Core"
    assert row["state"] == {"group": "3", "layout": "circular", "overlay": ["util", "stp"]}
    assert bob.get(PATH).json() == []

    # Bob saving the same name does not touch Alice's view.
    other = bob.post(PATH, json={"name": "Core", "state": {"layout": "tidy"}})
    assert other.json()["id"] != view_id
    assert alice.get(PATH).json()[0]["state"]["layout"] == "circular"

    # The same name replaces the owner's view.
    again = alice.post(PATH, json={"name": "Core", "state": {"layout": "physics"}})
    assert again.json()["id"] == view_id
    assert [r["state"] for r in alice.get(PATH).json()] == [{"layout": "physics"}]

    # Bob cannot delete Alice's view; the owner can.
    assert bob.delete(f"{PATH}/{view_id}").status_code == 404
    assert len(alice.get(PATH).json()) == 1
    assert alice.delete(f"{PATH}/{view_id}").status_code == 200
    assert alice.get(PATH).json() == []
    assert len(bob.get(PATH).json()) == 1

    assert alice.post(PATH, json={"name": "  ", "state": {}}).status_code == 400
    assert alice.post(PATH, json={"name": "bad", "state": {"group": "x; drop"}}).status_code == 400
    nobody = user_client(admin, "tv-nofeature", features=["inventory"])
    assert nobody.get(PATH).status_code == 403


def test_views_leave_the_shared_layout_alone(admin):  # noqa: F811
    admin.put("/api/topology/positions", json={"positions": {"901": {"x": 1, "y": 2}}})
    admin.post(PATH, json={"name": "Mine", "state": {"layout": "circular"}})
    assert admin.get("/api/topology/positions").json()["901"] == {"x": 1, "y": 2}
    admin.delete("/api/topology/positions")


async def test_views_are_capped():
    await db.init_db()
    user_id = await db.create_user("tv-cap", "x", "y")
    for n in range(db.TOPOLOGY_SAVED_VIEWS_MAX):
        assert await db.save_topology_saved_view(user_id, f"v{n}", {}) is not None
    assert await db.save_topology_saved_view(user_id, "one more", {}) is None
    # Replacing one by name is still allowed at the cap.
    assert await db.save_topology_saved_view(user_id, "v0", {"layout": "tidy"}) is not None


async def test_simultaneous_first_saves_of_one_name_make_one_view():
    import asyncio

    await db.init_db()
    user_id = await db.create_user("tv-race", "x", "y")
    ids = await asyncio.gather(*(db.save_topology_saved_view(user_id, "same", {"n": n}) for n in range(8)))
    assert len(set(ids)) == 1 and ids[0] is not None
