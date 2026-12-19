"""Config change and deployment marks of one device (the device charts).

Each kind appears at its own time and only for the device it concerns; a
caller limited to other inventory groups gets the unknown-host answer, and
a caller without the feature gets none of it.
"""

from __future__ import annotations

import asyncio

import routes.database as db

import pg_raw
from mcp_helpers import admin_client, user_client

WINDOW = {"start": "2026-01-02T00:00:00Z", "end": "2026-01-02T12:00:00Z"}


def _world() -> dict[str, int]:
    """Two hosts in one group. Config changes: host one inside, on the end
    edge, before and after the window (host two inside, plus 600 newer ones).
    Deployments: one on host one inside the window, one on both hosts inside,
    one on host two only, one on host one before, one never started."""

    async def _seed() -> dict[str, int]:
        conn = await pg_raw.connect()
        try:
            group = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('chg-marks') RETURNING id")
            cred = await conn.fetchval(
                "INSERT INTO credentials (name, username, password) VALUES ('c', 'u', 'p') RETURNING id"
            )
            w = {"group": group}
            for key, name, ip in (("one", "chg-one", "192.0.2.41"), ("two", "chg-two", "192.0.2.42")):
                w[key] = await conn.fetchval(
                    "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, $2, $3) RETURNING id",
                    group,
                    name,
                    ip,
                )
            snap = {
                k: await conn.fetchval("INSERT INTO config_snapshots (host_id) VALUES ($1) RETURNING id", w[k])
                for k in ("one", "two")
            }

            async def change(key: str, detected: str, added: int = 3) -> None:
                await conn.execute(
                    """INSERT INTO config_drift_events (host_id, snapshot_id, diff_text, diff_lines_added,
                                                        diff_lines_removed, detected_at)
                       VALUES ($1, $2, 'secret diff', $3, 1, $4)""",
                    w[key],
                    snap[key],
                    added,
                    detected,
                )

            await change("one", "2026-01-02 10:00:00", 7)
            await change("one", "2026-01-02T12:00:00Z")
            await change("one", "2026-01-01 23:59:59")
            await change("one", "2026-01-02 12:00:01")
            await change("two", "2026-01-02 10:30:00")
            for _ in range(600):
                await change("two", "2026-01-02 11:30:00")

            async def deploy(name: str, hosts: list[int], started: str | None) -> None:
                await conn.execute(
                    """INSERT INTO deployments (name, group_id, credential_id, host_ids, status, started_at)
                       VALUES ($1, $2, $3, $4, 'completed', $5)""",
                    name,
                    group,
                    cred,
                    "[" + ",".join(str(h) for h in hosts) + "]",
                    started,
                )

            await deploy("only-one", [w["one"]], "2026-01-02 09:00:00")
            await deploy("both", [w["one"], w["two"]], "2026-01-02T11:00:00Z")
            await deploy("only-two", [w["two"]], "2026-01-02 09:30:00")
            await deploy("too-early", [w["one"]], "2026-01-01 09:00:00")
            await deploy("never-ran", [w["one"]], None)
            await deploy("whole-group", [], "2026-01-02 10:00:00")
            await conn.execute(
                """INSERT INTO deployments (name, group_id, credential_id, host_ids, status, started_at)
                   VALUES ('other-group', $1, $2, '[]', 'completed', '2026-01-02 10:30:00')""",
                await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('chg-other') RETURNING id"),
                cred,
            )
            return w
        finally:
            await conn.close()

    return asyncio.run(_seed())


def test_config_change_marks_return_only_that_hosts_changes_in_the_window(monkeypatch, request):
    client = admin_client(monkeypatch, request)
    w = _world()

    resp = client.get(f"/api/config-drift/hosts/{w['one']}/change-marks", params=WINDOW)
    assert resp.status_code == 200, resp.text
    changes = resp.json()["changes"]
    # Inside and on the end edge; never the second before or after, or host two's.
    assert [c["detected_at"][:19].replace("T", " ") for c in changes] == [
        "2026-01-02 12:00:00",
        "2026-01-02 10:00:00",
    ]
    assert changes[1]["diff_lines_added"] == 7
    assert "diff_text" not in changes[0]

    other = client.get(f"/api/config-drift/hosts/{w['two']}/change-marks", params=WINDOW).json()["changes"]
    assert len(other) == 500

    bad = client.get(f"/api/config-drift/hosts/{w['one']}/change-marks", params={**WINDOW, "start": "soon"})
    assert bad.status_code == 400


def test_deployment_marks_return_only_deployments_of_that_host_in_the_window(monkeypatch, request):
    client = admin_client(monkeypatch, request)
    w = _world()

    one = client.get(f"/api/deployments/hosts/{w['one']}/marks", params=WINDOW)
    assert one.status_code == 200, one.text
    assert [(d["name"], d["started_at"][:19].replace("T", " ")) for d in one.json()["deployments"]] == [
        ("both", "2026-01-02 11:00:00"),
        ("whole-group", "2026-01-02 10:00:00"),
        ("only-one", "2026-01-02 09:00:00"),
    ]
    assert "host_ids" not in one.json()["deployments"][0]

    two = client.get(f"/api/deployments/hosts/{w['two']}/marks", params=WINDOW).json()["deployments"]
    assert [d["name"] for d in two] == ["both", "whole-group", "only-two"]

    bad = client.get(f"/api/deployments/hosts/{w['one']}/marks", params={**WINDOW, "end": "never"})
    assert bad.status_code == 400


def test_marks_follow_object_scope_and_feature(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    w = _world()
    elsewhere = asyncio.run(db.create_group("chg-marks-elsewhere"))
    outside = user_client(admin, "marks-outside", features=["config-drift", "deployments"], read_groups=[elsewhere])
    for path in (
        f"/api/config-drift/hosts/{w['one']}/change-marks",
        f"/api/deployments/hosts/{w['one']}/marks",
    ):
        assert outside.get(path, params=WINDOW).status_code == 404

    inside = user_client(admin, "marks-inside", features=["config-drift", "deployments"], read_groups=[w["group"]])
    assert len(inside.get(f"/api/config-drift/hosts/{w['one']}/change-marks", params=WINDOW).json()["changes"]) == 2
    assert len(inside.get(f"/api/deployments/hosts/{w['one']}/marks", params=WINDOW).json()["deployments"]) == 3

    bare = user_client(admin, "marks-bare", features=["monitoring"])
    assert bare.get(f"/api/config-drift/hosts/{w['one']}/change-marks", params=WINDOW).status_code == 403
    assert bare.get(f"/api/deployments/hosts/{w['one']}/marks", params=WINDOW).status_code == 403


def test_marks_default_to_the_last_day(monkeypatch, request):
    client = admin_client(monkeypatch, request)
    w = _world()  # every seeded time is long past
    assert client.get(f"/api/config-drift/hosts/{w['one']}/change-marks").json() == {"changes": []}
    assert client.get(f"/api/deployments/hosts/{w['one']}/marks").json() == {"deployments": []}


def test_whole_group_deployment_mark_follows_the_hosts_it_ran_on(monkeypatch, request):
    """Once a whole-group run recorded its hosts, a host that joined the group
    later gets no mark and one that moved out since keeps it."""
    client = admin_client(monkeypatch, request)
    w = _world()

    async def _seed() -> int:
        conn = await pg_raw.connect()
        try:
            other = await conn.fetchval("INSERT INTO inventory_groups (name) VALUES ('chg-moved-to') RETURNING id")
            moved = await conn.fetchval(
                "INSERT INTO hosts (group_id, hostname, ip_address) VALUES ($1, 'chg-moved', '192.0.2.43') RETURNING id",
                other,
            )
            cred = await conn.fetchval("SELECT id FROM credentials LIMIT 1")
            dep = await conn.fetchval(
                """INSERT INTO deployments (name, group_id, credential_id, host_ids, status, started_at)
                   VALUES ('recorded', $1, $2, '[]', 'completed', '2026-01-02 08:00:00') RETURNING id""",
                w["group"],
                cred,
            )
            for host in (w["one"], moved):
                await conn.execute(
                    "INSERT INTO deployment_checkpoints (deployment_id, check_name, host_id) VALUES ($1, 'c', $2)",
                    dep,
                    host,
                )
            return moved
        finally:
            await conn.close()

    moved = asyncio.run(_seed())

    def names(host: int) -> list[str]:
        return [d["name"] for d in client.get(f"/api/deployments/hosts/{host}/marks", params=WINDOW).json()["deployments"]]

    assert "recorded" in names(w["one"])
    assert "recorded" in names(moved)
    assert "recorded" not in names(w["two"])
    assert "whole-group" in names(w["two"])  # no hosts recorded: today's group


def test_deployment_with_unreadable_host_list_is_skipped_not_an_error(monkeypatch, request):
    """A stored host list that is not valid JSON but still holds the host's id
    passes the SQL narrowing; the exact check drops it and the rest still show."""
    client = admin_client(monkeypatch, request)
    w = _world()

    async def _seed() -> None:
        conn = await pg_raw.connect()
        try:
            cred = await conn.fetchval("SELECT id FROM credentials LIMIT 1")
            await conn.execute(
                """INSERT INTO deployments (name, group_id, credential_id, host_ids, status, started_at)
                   VALUES ('garbled', $1, $2, $3, 'completed', '2026-01-02 10:15:00')""",
                w["group"],
                cred,
                f"[{w['one']}, oops",
            )
        finally:
            await conn.close()

    asyncio.run(_seed())

    resp = client.get(f"/api/deployments/hosts/{w['one']}/marks", params=WINDOW)
    assert resp.status_code == 200, resp.text
    assert [d["name"] for d in resp.json()["deployments"]] == ["both", "whole-group", "only-one"]
