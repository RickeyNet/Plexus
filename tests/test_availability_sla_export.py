"""The Availability and SLA lists as CSV files: the same period, group and
search as the lists, the caller's object scope, an empty result as a header
only, and cells that a spreadsheet cannot read as formulas.

Every name and address here is invented (documentation ranges only)."""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol.csv_cells import csv_text_cell
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    app_module._dashboard_cache.clear()
    request.addfinalizer(app_module._dashboard_cache.clear)
    return admin_client(monkeypatch, request)


async def _sql(query: str, params: tuple = ()) -> int:
    conn = await db.get_db()
    try:
        cursor = await conn.execute(query, params)
        await conn.commit()
        return int(cursor.lastrowid or 0)
    finally:
        await conn.close()


async def _world() -> dict:
    """East: ``east-sw1`` (a 1 hour outage 3 days ago), ``east-sw2`` (no
    outage) and a device whose name is a spreadsheet formula. West:
    ``west-sw1`` (an outage that is still going on, since 12 hours ago).
    Every device has polls and an empty group ``spare`` has none."""
    east = await db.create_group("east")
    west = await db.create_group("west")
    spare = await db.create_group("spare")
    ids = {}
    for group, name, address, latency in (
        (east, "east-sw1", "192.0.2.1", 10),
        (east, "east-sw2", "192.0.2.2", 20),
        (east, "=cmd|'x'!A1,fw", "192.0.2.3", 30),
        (west, "west-sw1", "198.51.100.1", 40),
    ):
        ids[name] = await _sql(
            "INSERT INTO hosts (group_id, hostname, ip_address) VALUES (?, ?, ?)", (group, name, address)
        )
        for _ in range(3):
            await _sql(
                "INSERT INTO monitoring_polls (host_id, poll_status, response_time_ms, packet_loss_pct, polled_at) "
                "VALUES (?, 'ok', ?, 0, datetime('now', '-1 hours'))",
                (ids[name], latency),
            )
    now = datetime.now(UTC).replace(tzinfo=None)
    for host, state_, old, when in (
        ("east-sw1", "down", "up", now - timedelta(days=3)),
        ("east-sw1", "up", "down", now - timedelta(days=3) + timedelta(hours=1)),
        ("west-sw1", "down", "up", now - timedelta(hours=12)),
    ):
        await _sql(
            "INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state, transition_at) "
            "VALUES (?, 'host', '', ?, ?, ?)",
            (ids[host], old, state_, when.strftime("%Y-%m-%d %H:%M:%S")),
        )
    return {"east": east, "west": west, "spare": spare, "ids": ids}


def _world_sync(admin: CsrfClient) -> dict:
    assert admin is not None
    return asyncio.run(_world())


def _csv(response, filename: str) -> list[list[str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert filename in response.headers["content-disposition"]
    return list(csv.reader(io.StringIO(response.text)))


def _by_name(rows: list[list[str]]) -> dict[str, dict[str, str]]:
    header = rows[0]
    return {r[0]: dict(zip(header, r, strict=True)) for r in rows[1:]}


def test_availability_export_matches_the_list_for_period_and_group(admin):
    w = _world_sync(admin)
    path = "/api/availability/summary/export"
    listed = {h["hostname"]: h for h in admin.get("/api/availability/summary", params={"days": 30}).json()["hosts"]}

    rows = _csv(admin.get(path, params={"days": 30}), "availability.csv")
    assert rows[0] == [
        "Hostname",
        "IP address",
        "Period (days)",
        "State",
        "Uptime (%)",
        "Unknown time (seconds)",
        "Down time (seconds)",
        "Outages",
        "Last outage started",
        "Last outage ended",
    ]
    exported = _by_name(rows)
    # The list's own order and rows, with its figures.
    assert [r[0] for r in rows[1:]] == [csv_text_cell(n) for n in listed]
    # The app's own sample devices are listed too; the export holds exactly the list.
    assert set(exported) == {csv_text_cell(n) for n in listed} and set(w["ids"]) - {"=cmd|'x'!A1,fw"} <= set(exported)
    assert exported["east-sw1"]["Outages"] == "1" and exported["east-sw1"]["Period (days)"] == "30"
    assert exported["east-sw1"]["Last outage ended"] != ""
    assert float(exported["east-sw1"]["Uptime (%)"]) == pytest.approx(listed["east-sw1"]["uptime_pct"])
    assert exported["west-sw1"]["State"] == "down" and exported["west-sw1"]["Last outage ended"] == ""

    # A shorter period leaves the 3 day old outage out of the count.
    short = _by_name(_csv(admin.get(path, params={"days": 1}), "availability.csv"))
    assert short["east-sw1"]["Outages"] == "0" and short["east-sw1"]["Period (days)"] == "1"
    assert short["west-sw1"]["Outages"] == "1"

    # A chosen group keeps only its devices.
    west = _by_name(_csv(admin.get(path, params={"group_id": w["west"]}), "availability.csv"))
    assert list(west) == ["west-sw1"]

    assert admin.get(path, params={"days": 0}).status_code == 422
    assert admin.get(path, params={"days": 366}).status_code == 422


def test_availability_export_of_an_empty_result_is_the_header_only(admin):
    w = _world_sync(admin)
    rows = _csv(admin.get("/api/availability/summary/export", params={"group_id": w["spare"]}), "availability.csv")
    assert len(rows) == 1 and rows[0][0] == "Hostname"
    # A group that does not exist is the same: nothing listed, no error.
    rows = _csv(admin.get("/api/availability/summary/export", params={"group_id": 999999}), "availability.csv")
    assert len(rows) == 1


def test_availability_export_is_scoped_to_what_the_caller_may_read(admin):
    w = _world_sync(admin)
    path = "/api/availability/summary/export"
    user = user_client(admin, "east-exporter", features=["dashboard", "monitoring"], read_groups=[w["east"]])
    names = set(_by_name(_csv(user.get(path), "availability.csv")))
    assert "west-sw1" not in names and "east-sw1" in names
    # Asking for the other group's devices gives nothing, not an error.
    assert len(_csv(user.get(path, params={"group_id": w["west"]}), "availability.csv")) == 1
    other = user_client(admin, "no-monitoring", features=["dashboard"], read_groups=[w["east"]])
    assert other.get(path).status_code == 403


def test_sla_export_matches_the_list_for_period_group_and_search(admin):
    w = _world_sync(admin)
    path = "/api/sla/summary/export"
    listed_all = admin.get("/api/sla/summary", params={"days": 30}).json()["hosts"]
    listed = {h["hostname"]: h for h in listed_all}

    rows = _csv(admin.get(path, params={"days": 30}), "sla.csv")
    assert rows[0] == [
        "Hostname",
        "IP address",
        "Period (days)",
        "Uptime (%)",
        "Unknown time (seconds)",
        "Down time (seconds)",
        "Average latency (ms)",
        "Jitter (ms)",
        "Average packet loss (%)",
        "SLA status",
    ]
    exported = _by_name(rows)
    assert [r[0] for r in rows[1:]] == [csv_text_cell(h["hostname"]) for h in listed_all]
    assert len(exported) == 4
    assert float(exported["east-sw2"]["Average latency (ms)"]) == pytest.approx(20)
    assert float(exported["east-sw1"]["Uptime (%)"]) == pytest.approx(listed["east-sw1"]["uptime_pct"])
    assert exported["east-sw1"]["SLA status"] == "No targets"
    assert exported["east-sw1"]["Period (days)"] == "30"

    # The period reaches the figures and the column.
    short = _by_name(_csv(admin.get(path, params={"days": 7}), "sla.csv"))
    assert short["east-sw1"]["Period (days)"] == "7"

    # The list's search: by name or by address, any case, blanks trimmed.
    assert list(_by_name(_csv(admin.get(path, params={"q": "  EAST-SW"}), "sla.csv"))) == ["east-sw1", "east-sw2"]
    assert list(_by_name(_csv(admin.get(path, params={"q": "198.51.100"}), "sla.csv"))) == ["west-sw1"]
    # Search and group together.
    both = _csv(admin.get(path, params={"q": "sw1", "group_id": w["east"]}), "sla.csv")
    assert [r[0] for r in both[1:]] == ["east-sw1"]
    assert admin.get(path, params={"q": "x" * 201}).status_code == 422
    assert admin.get(path, params={"days": 0}).status_code == 422


def test_sla_export_of_an_empty_result_is_the_header_only(admin):
    w = _world_sync(admin)
    assert len(_csv(admin.get("/api/sla/summary/export", params={"q": "no-such-device"}), "sla.csv")) == 1
    assert len(_csv(admin.get("/api/sla/summary/export", params={"group_id": w["spare"]}), "sla.csv")) == 1


def test_sla_export_is_scoped_and_defuses_formulas(admin):
    w = _world_sync(admin)
    path = "/api/sla/summary/export"
    # The formula-looking name is written as text, and survives commas and quotes.
    rows = _csv(admin.get(path, params={"q": "cmd"}), "sla.csv")
    assert len(rows) == 2 and rows[1][0] == "'=cmd|'x'!A1,fw"
    user = user_client(admin, "west-exporter", features=["dashboard", "monitoring"], read_groups=[w["west"]])
    assert list(_by_name(_csv(user.get(path), "sla.csv"))) == ["west-sw1"]
    assert len(_csv(user.get(path, params={"q": "east"}), "sla.csv")) == 1
    other = user_client(admin, "no-monitoring", features=["dashboard"], read_groups=[w["west"]])
    assert other.get(path).status_code == 403
