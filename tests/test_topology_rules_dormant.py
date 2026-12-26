"""The built-in "not monitored" rule for dormant Meraki devices (migration
0242): on for a new install, off after an update, and never covering an
offline device."""

from __future__ import annotations

import sqlite3

import netcontrol.routes.topology_availability as tracking
import routes.database as db
from tools import migrate_sqlite_to_postgres as sqlite_tool

from test_topology_rules import _apply, _entity

_VERSION = 242


def _dormant(name: str = "LAB-old") -> dict:
    return _entity(name, "down", raw_status="dormant")


async def _sql(*statements: str) -> None:
    conn = await db.get_db()
    try:
        for statement in statements:
            await conn.execute(statement)
        await conn.commit()
    finally:
        await conn.close()


async def _update_from_before_the_rule() -> None:
    """An installed database (it has a user) starting the new build."""
    await db.create_user("example-admin", "hash", "salt", role="admin")
    await _sql(
        "DELETE FROM topology_monitoring_rules",
        f"DELETE FROM schema_migrations WHERE version = {_VERSION}",
    )
    await db.init_db()


async def _counts() -> dict:
    return (await tracking.dashboard_topology_summary())["entity_counts"]


async def test_a_new_install_has_the_rule_on_and_an_offline_device_still_counts():
    (rule,) = await db.list_topology_monitoring_rules()
    assert (rule["provider"], rule["entity_type"], rule["raw_status"]) == ("meraki", "device", "dormant")
    assert rule["enabled"] == 1 and rule["created_by"] == "Plexus"

    await _apply([_entity("LAB-old"), _entity("LAB-off")], 2)
    result = await _apply([_dormant(), _entity("LAB-off", "down")], 1)

    index = await db.load_topology_mute_index()
    assert {r["name"] for r in index.not_monitored()} == {"LAB-old"}
    assert {a["name"] for a in result["alerts"] if not index.match_rule(a)} == {"LAB-off"}
    counts = await _counts()
    assert (counts["down"], counts["not_monitored"]) == (1, 1)


async def test_an_update_offers_the_rule_turned_off_and_hides_nothing():
    await _update_from_before_the_rule()

    (rule,) = await db.list_topology_monitoring_rules()
    assert rule["enabled"] == 0
    await _apply([_dormant(), _entity("LAB-off", "down")])
    counts = await _counts()
    assert (counts["down"], counts["not_monitored"]) == (2, 0)
    # What the Not monitored tab offers: the count of what it would match.
    rows = await db.list_topology_entity_states()
    now = tracking.datetime.now(tracking.UTC).replace(tzinfo=None)
    assert [r["name"] for r in rows if db.topology_rule_matches(rule, r, now)] == ["LAB-old"]


async def test_a_restart_keeps_the_choice_and_does_not_add_the_rule_again():
    await _update_from_before_the_rule()
    (rule,) = await db.list_topology_monitoring_rules()
    await db.set_topology_monitoring_rule_enabled(rule["id"], True)
    # Stopped after the rule was stored, before the migration was recorded.
    await _sql(f"DELETE FROM schema_migrations WHERE version = {_VERSION}")
    await db.init_db()
    assert [(r["id"], r["enabled"]) for r in await db.list_topology_monitoring_rules()] == [(rule["id"], 1)]

    await db.delete_topology_monitoring_rule(rule["id"])
    await db.init_db()
    assert await db.list_topology_monitoring_rules() == []


async def test_an_alert_says_dormant_where_the_vendor_does():
    await _apply([_entity("LAB-old"), _entity("LAB-off")], 2)
    result = await _apply([_dormant(), _entity("LAB-off", "down")], 1)

    messages = {a["name"]: tracking._message(a) for a in result["alerts"]}
    assert "is dormant (was up)" in messages["LAB-old"]
    assert "is down (was up)" in messages["LAB-off"]


async def test_loading_old_sqlite_data_turns_the_rule_off(tmp_path, monkeypatch):
    source = tmp_path / "old.db"
    with sqlite3.connect(source) as old:
        for table in sqlite_tool.TABLE_ORDER:
            old.execute(f"CREATE TABLE {table} (id INTEGER)")

    async def _no_sequences(_conn) -> None:
        """The tool cannot reset the sequence of a table with no rows."""

    monkeypatch.setattr(sqlite_tool, "_set_sequences", _no_sequences)
    assert await sqlite_tool.migrate(str(source), db.APP_DATABASE_URL, False, False) == 0

    (rule,) = await db.list_topology_monitoring_rules()
    assert rule["enabled"] == 0
