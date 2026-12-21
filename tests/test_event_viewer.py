"""Monitoring > Events, the event viewer: text and time-range search and
paging of ``GET /api/metrics/events``, the volume chart
(``GET /api/metrics/event-volume``), saved searches
(``/api/metrics/event-searches``, ``netcontrol.routes.event_viewer``) and the
retention setting ``event_retention_days``."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import routes.database as db
from netcontrol.csv_cells import csv_text_cell
from netcontrol.routes import metrics_engine

from mcp_helpers import user_client
from test_snmp_traps import admin  # noqa: F401 - fixture


async def _insert(rows: list[tuple]) -> None:
    """Store events: (source_ip, host_id, type, severity, message, seconds ago)."""
    conn = await db.get_db()
    try:
        for source_ip, host_id, event_type, severity, message, ago in rows:
            await conn.execute(
                "INSERT INTO trap_syslog_events (source_ip, host_id, event_type, facility, severity, message, "
                "raw_data, received_at) VALUES (?, ?, ?, '23', ?, ?, '', datetime('now', ?))",
                (source_ip, host_id, event_type, severity, message, f"-{int(ago)} seconds"),
            )
        await conn.commit()
    finally:
        await conn.close()


def _ago(seconds: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def test_text_and_time_search_paging_and_scope(admin):  # noqa: F811
    portal = admin.raw.portal
    group_id = portal.call(db.create_group, "grp-ev-view")
    host_id = portal.call(db.add_host, group_id, "ev-view-core1", "192.0.2.201", "cisco_ios")
    portal.call(
        _insert,
        [
            ("192.0.2.201", host_id, "syslog", "error", "%LINK-3-UPDOWN: evview Gi0/1 down", 60),
            ("192.0.2.201", host_id, "syslog", "notice", "%SYS-5-CONFIG_I: evview configured", 120),
            ("192.0.2.201", host_id, "syslog", "warning", "%OSPF-4-ERRRCV: evview bad packet", 7200),
            ("198.51.100.202", None, "syslog", "error", "evview from an unknown sender 50%_done", 180),
        ],
    )

    def page(**params) -> dict:
        resp = admin.get("/api/metrics/events", params={"event_type": "syslog", "with_total": True, **params})
        assert resp.status_code == 200, resp.text
        return resp.json()

    # Text search: message, case ignored; hostname; the sender address; wildcards literal.
    assert page(q="EVVIEW")["total"] == 4
    assert page(q="ev-view-core1")["total"] == 3
    assert page(q="198.51.100.202")["total"] == 1
    assert page(q="50%_d")["total"] == 1
    assert page(q="evview%")["total"] == 0

    # Time range: the last hour, and a window that ends before the newest two.
    assert page(q="evview", since=_ago(3600))["total"] == 3
    window = page(q="evview", since=_ago(3 * 3600), until=_ago(90))
    assert window["total"] == 3
    assert {e["severity"] for e in window["events"]} == {"warning", "notice", "error"}
    assert admin.get("/api/metrics/events", params={"since": "yesterday"}).status_code == 400
    assert admin.get("/api/metrics/events", params={"since": _ago(60), "until": _ago(120)}).status_code == 400

    # Paging: newest first, a page of two then the rest; the total stays.
    first = page(q="evview", limit=2)
    second = page(q="evview", limit=2, offset=2)
    assert first["total"] == second["total"] == 4
    assert [e["message"][:9] for e in first["events"]] == ["%LINK-3-U", "%SYS-5-CO"]
    assert len(second["events"]) == 2
    assert not {e["id"] for e in first["events"]} & {e["id"] for e in second["events"]}
    # Without with_total the list is returned as before.
    assert isinstance(admin.get("/api/metrics/events", params={"q": "evview"}).json(), list)

    # A user limited to the host's group sees its events, not the unknown sender's.
    reader = user_client(admin, "ev-view-reader", features=["monitoring"], read_groups=[group_id])
    body = reader.get("/api/metrics/events", params={"q": "evview", "with_total": True}).json()
    assert body["total"] == 3 and all(e["host_id"] == host_id for e in body["events"])


def _event_csv(response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "events.csv" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0][:3] == ["Received", "Type", "Severity"]
    return rows


def test_events_export_matches_the_list_filters_scope_and_pages(admin, monkeypatch):  # noqa: F811
    portal = admin.raw.portal
    group_id = portal.call(db.create_group, "grp-ev-export")
    host_id = portal.call(db.add_host, group_id, "ev-export-core1", "192.0.2.211", "cisco_ios")
    portal.call(
        _insert,
        [
            ("192.0.2.211", host_id, "syslog", "error", "evexp link down", 60),
            ("192.0.2.211", host_id, "syslog", "notice", "evexp =cmd|'x' configured", 120),
            ("192.0.2.211", host_id, "syslog", "warning", "evexp old packet", 7200),
            ("198.51.100.212", None, "syslog", "error", "evexp unknown sender", 180),
            ("192.0.2.211", host_id, "trap", "warning", "evexp trap", 90),
            ("192.0.2.211", host_id, "syslog", "info", "=evxf formula", 30),
        ],
    )

    def exported(client, **params) -> list[str]:
        return [r[9] for r in _event_csv(client.get("/api/metrics/events/export", params=params))[1:]]

    def listed(client, **params) -> list[str]:
        body = client.get("/api/metrics/events", params={**params, "limit": 5000, "with_total": True}).json()
        assert body["total"] == len(body["events"])
        return [csv_text_cell(e["message"]) for e in body["events"]]

    for params in (
        {"q": "evexp"},
        {"q": "evexp", "event_type": "syslog"},
        {"q": "evexp", "event_type": "trap"},
        {"q": "evexp", "severity": "error"},
        {"q": "evexp", "host_id": host_id},
        {"q": "evexp", "since": _ago(3600)},
        {"q": "evexp", "since": _ago(3 * 3600), "until": _ago(100)},
        {"q": "ev-export-core1"},
        {"q": "evexp%"},
    ):
        assert exported(admin, **params) == listed(admin, **params), params
    assert len(exported(admin, q="evexp")) == 5
    # A formula in a message is defused; the sender outside the inventory is marked.
    rows = _event_csv(admin.get("/api/metrics/events/export", params={"q": "evexp"}))
    assert any(r[9] == "evexp =cmd|'x' configured" for r in rows[1:])  # starts mid-text: unchanged
    assert exported(admin, q="evxf") == ["'=evxf formula"]
    unknown = next(r for r in rows[1:] if "unknown sender" in r[9])
    assert unknown[4] == "198.51.100.212" and unknown[5] == "no"
    # Same validation as the list.
    assert admin.get("/api/metrics/events/export", params={"since": "yesterday"}).status_code == 400
    assert admin.get("/api/metrics/events/export", params={"since": _ago(60), "until": _ago(120)}).status_code == 400

    # Past the export's page size, each event once, in the list's order.
    monkeypatch.setattr(metrics_engine, "_EVENT_EXPORT_PAGE", 2)
    assert exported(admin, q="evexp") == listed(admin, q="evexp")
    monkeypatch.setattr(metrics_engine, "_EVENT_EXPORT_PAGE", 5)  # divides exactly: the last fetch is empty
    assert exported(admin, q="evexp") == listed(admin, q="evexp")

    # A user limited to the host's group gets its events only.
    reader = user_client(admin, "ev-export-reader", features=["monitoring"], read_groups=[group_id])
    assert exported(reader, q="evexp") == listed(reader, q="evexp")
    assert "evexp unknown sender" not in exported(reader, q="evexp") and len(exported(reader, q="evexp")) == 4
    nomon = user_client(admin, "ev-export-nomon", features=["inventory"], read_groups=[group_id])
    assert nomon.get("/api/metrics/events/export").status_code == 403


def test_events_export_pages_through_events_with_the_same_receive_time(admin, monkeypatch):  # noqa: F811
    portal = admin.raw.portal

    async def store() -> None:
        conn = await db.get_db()
        try:
            for i, stamp in enumerate(["2030-01-01 10:00:00"] * 5 + ["2030-01-01 09:00:00"] * 3 + ["2030-01-01 10:00:01"]):
                await conn.execute(
                    "INSERT INTO trap_syslog_events (source_ip, host_id, event_type, facility, severity, message, "
                    "raw_data, received_at) VALUES ('192.0.2.231', NULL, 'syslog', '23', 'info', ?, '', ?)",
                    (f"evtie {i}", stamp),
                )
            await conn.commit()
        finally:
            await conn.close()

    portal.call(store)
    listed = admin.get("/api/metrics/events", params={"q": "evtie", "limit": 5000, "with_total": True}).json()["events"]
    expected = [e["message"] for e in listed]
    assert len(expected) == 9
    for page in (1, 2, 3, 4):  # boundaries fall inside each group of equal times
        monkeypatch.setattr(metrics_engine, "_EVENT_EXPORT_PAGE", page)
        got = [r[9] for r in _event_csv(admin.get("/api/metrics/events/export", params={"q": "evtie"}))[1:]]
        assert got == expected, page


def test_events_export_is_capped_and_ignores_events_that_arrive_meanwhile(admin, monkeypatch):  # noqa: F811
    portal = admin.raw.portal
    portal.call(_insert, [("192.0.2.221", None, "syslog", "info", f"evcap {i:02d}", 100 - i) for i in range(10)])
    monkeypatch.setattr(metrics_engine, "EVENT_EXPORT_MAX_ROWS", 7)
    monkeypatch.setattr(metrics_engine, "_EVENT_EXPORT_PAGE", 3)
    rows = _event_csv(admin.get("/api/metrics/events/export", params={"q": "evcap"}))[1:]
    # The newest 7 only, each once, newest first.
    assert [r[9] for r in rows] == [f"evcap {i:02d}" for i in range(9, 2, -1)]

    # An event stored between two page reads must not push a row onto the next page.
    real = db.get_trap_syslog_events
    state_ = {"calls": 0}

    async def racing(*args, **kwargs):
        state_["calls"] += 1
        if state_["calls"] == 2:
            await _insert([("192.0.2.221", None, "syslog", "info", "evcap arrived late", 0)])
        return await real(*args, **kwargs)

    monkeypatch.setattr(metrics_engine.db, "get_trap_syslog_events", racing)
    monkeypatch.setattr(metrics_engine, "EVENT_EXPORT_MAX_ROWS", 100)
    again = [r[9] for r in _event_csv(admin.get("/api/metrics/events/export", params={"q": "evcap"}))[1:]]
    assert len(again) == len(set(again)) == 10 and "evcap arrived late" not in again


def test_volume_by_severity_and_sender(admin):  # noqa: F811
    portal = admin.raw.portal
    group_id = portal.call(db.create_group, "grp-ev-vol")
    host_id = portal.call(db.add_host, group_id, "ev-vol-edge1", "192.0.2.211", "cisco_ios")
    portal.call(
        _insert,
        [
            ("192.0.2.211", host_id, "syslog", "error", "evvol a", 60),
            ("192.0.2.211", host_id, "syslog", "error", "evvol b", 90),
            ("192.0.2.211", host_id, "syslog", "warning", "evvol c", 120),
            ("198.51.100.212", None, "syslog", "error", "evvol d", 150),
            ("192.0.2.211", host_id, "trap", "warning", "evvol trap", 150),
        ],
    )
    resp = admin.get("/api/metrics/event-volume", params={"event_type": "syslog", "q": "evvol", "since": _ago(3600)})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["bucket"] == "hour" and body["retention_days"] == metrics_engine.event_retention_days()
    by_severity: dict[str, int] = {}
    for b in body["buckets"]:
        assert b["start"].endswith(":00:00")
        by_severity[b["severity"]] = by_severity.get(b["severity"], 0) + b["count"]
    assert by_severity == {"error": 3, "warning": 1}
    assert body["senders"][0] == {
        "host_id": host_id,
        "hostname": "ev-vol-edge1",
        "source_ip": "192.0.2.211",
        "count": 3,
    }
    assert body["senders"][1]["source_ip"] == "198.51.100.212" and body["senders"][1]["count"] == 1

    # A window over three days is counted per day.
    week = admin.get("/api/metrics/event-volume", params={"q": "evvol", "since": _ago(7 * 86400)}).json()
    assert week["bucket"] == "day" and all(b["start"].endswith(" 00:00:00") for b in week["buckets"])
    assert sum(b["count"] for b in week["buckets"]) == 5

    # Object scope: a user of another group counts nothing.
    other = portal.call(db.create_group, "grp-ev-vol-other")
    outsider = user_client(admin, "ev-vol-outsider", features=["monitoring"], read_groups=[other])
    blind = outsider.get("/api/metrics/event-volume", params={"q": "evvol"}).json()
    assert blind["buckets"] == [] and blind["senders"] == []


def test_saved_searches_are_each_users_own(admin):  # noqa: F811
    path = "/api/metrics/event-searches"
    # A user with read-only monitoring access may keep them.
    alice = user_client(admin, "ev-saved-alice", features=["monitoring"])
    bob = user_client(admin, "ev-saved-bob", features=["monitoring"])
    saved = alice.post(
        path,
        json={"name": "Core errors", "filters": {"severity": "error", "q": "core", "range": "24h", "junk": "x"}},
    )
    assert saved.status_code == 200, saved.text
    search_id = saved.json()["id"]
    [row] = alice.get(path).json()
    assert row["name"] == "Core errors"
    assert row["filters"] == {"severity": "error", "q": "core", "range": "24h"}
    assert bob.get(path).json() == []

    # The same name replaces it.
    again = alice.post(path, json={"name": "Core errors", "filters": {"type": "trap"}})
    assert again.json()["id"] == search_id
    assert [r["filters"] for r in alice.get(path).json()] == [{"type": "trap"}]

    # Another user cannot delete it; its owner can.
    assert bob.delete(f"{path}/{search_id}").status_code == 404
    assert alice.delete(f"{path}/{search_id}").status_code == 200
    assert alice.get(path).json() == []

    assert alice.post(path, json={"name": "  ", "filters": {}}).status_code == 400
    assert alice.post(path, json={"name": "long", "filters": {"q": "x" * 201}}).status_code == 400
    nobody = user_client(admin, "ev-saved-nomon", features=["inventory"])
    assert nobody.get(path).status_code == 403


async def test_saved_searches_are_capped():
    await db.init_db()
    user_id = await db.create_user("ev-saved-cap", "x", "y")
    for n in range(db.EVENT_SAVED_SEARCHES_MAX):
        assert await db.save_event_saved_search(user_id, f"s{n}", {}) is not None
    assert await db.save_event_saved_search(user_id, "one more", {}) is None
    # Replacing one by name is still allowed at the cap.
    assert await db.save_event_saved_search(user_id, "s0", {"q": "x"}) is not None


def test_retention_setting_is_bounded_and_used(monkeypatch):
    sanitize = state._sanitize_monitoring_config
    assert sanitize({})["event_retention_days"] == 30
    assert sanitize({"event_retention_days": 90})["event_retention_days"] == 90
    assert sanitize({"event_retention_days": 0})["event_retention_days"] == 1
    assert sanitize({"event_retention_days": 99999})["event_retention_days"] == 3650
    monkeypatch.setattr(state, "MONITORING_CONFIG", {**state.MONITORING_DEFAULTS, "event_retention_days": 7})
    assert metrics_engine.event_retention_days() == 7


async def test_retention_cleanup_keeps_events_for_the_setting(monkeypatch):
    await db.init_db()
    await _insert(
        [
            ("192.0.2.221", None, "syslog", "info", "evret old", 10 * 86400),
            ("192.0.2.221", None, "syslog", "info", "evret new", 60),
        ]
    )
    monkeypatch.setattr(state, "MONITORING_CONFIG", {**state.MONITORING_DEFAULTS, "event_retention_days": 5})
    await metrics_engine.run_retention_cleanup()
    left = [e["message"] for e in await db.get_trap_syslog_events("syslog", search="evret", limit=10)]
    assert left == ["evret new"]
