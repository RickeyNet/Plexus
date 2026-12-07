"""64-bit keys for the tables that grow with every poll or event.

A fresh database creates them with BIGINT keys. An existing one still on
32-bit keys is widened: by migration 0177 when the table fits the startup
budget, else by ``key_widening_loop`` after startup. Widening covers the
table's ``id``, every column referencing it and its sequence, after which a
key past 2^31-1 is stored.
"""

from __future__ import annotations

import importlib
import logging

import pytest
import routes.database as db_module
from netcontrol import key_widening

import pg_raw

migration = importlib.import_module("routes.migrations.0177_bigint_event_keys")

PAST_INT4 = 3_000_000_000


async def _narrow(table: str, referencing: tuple[tuple[str, str], ...] = ()) -> None:
    """Put ``table`` back on a 32-bit key, as a database created before
    the change has it."""
    for name, column in referencing:
        await pg_raw.execute(f'ALTER TABLE "{name}" ALTER COLUMN "{column}" TYPE INTEGER')
    await pg_raw.execute(f'ALTER TABLE "{table}" ALTER COLUMN id TYPE INTEGER')
    seq = await pg_raw.fetchval("SELECT pg_get_serial_sequence($1, 'id')", table)
    await pg_raw.execute(f"ALTER SEQUENCE {seq} AS INTEGER")


async def _types(table: str) -> dict[str, str]:
    rows = await pg_raw.fetch(
        """SELECT column_name, data_type FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = $1""",
        table,
    )
    return {r["column_name"]: r["data_type"] for r in rows}


async def _sequence_type(table: str) -> str:
    return await pg_raw.fetchval(
        "SELECT seqtypid::regtype::text FROM pg_sequence WHERE seqrelid = to_regclass(pg_get_serial_sequence($1, 'id'))",
        table,
    )


async def _pending() -> list[str]:
    db = await db_module.get_db()
    try:
        return [t for t, _ in await key_widening.narrow_tables(db)]
    finally:
        await db.close()


async def _migrate() -> None:
    db = await db_module.get_db()
    try:
        await migration.up(db)
    finally:
        await db.close()


POLLS_REFERENCED = (("monitoring_alerts", "poll_id"), ("availability_transitions", "poll_id"))


async def test_a_fresh_database_has_64_bit_keys_everywhere_on_the_list():
    for table in key_widening.TABLES:
        assert (await _types(table))["id"] == "bigint", table
        assert await _sequence_type(table) == "bigint", table
    assert (await _types("monitoring_alerts"))["poll_id"] == "bigint"
    assert (await _types("availability_transitions"))["poll_id"] == "bigint"
    assert (await _types("mac_move_event_history"))["event_id"] == "bigint"
    assert await _pending() == []


async def test_an_old_table_is_widened_with_its_references_and_sequence():
    await _narrow("monitoring_polls", POLLS_REFERENCED)
    await _narrow("trap_syslog_events")
    assert set(await _pending()) == {"monitoring_polls", "trap_syslog_events"}

    db = await db_module.get_db()
    try:
        assert await key_widening.narrow_columns(db, "monitoring_polls") == {
            "availability_transitions": ["poll_id"],
            "monitoring_alerts": ["poll_id"],
            "monitoring_polls": ["id"],
        }
        await key_widening.widen(db, "monitoring_polls")
        await key_widening.widen(db, "trap_syslog_events")
    finally:
        await db.close()

    assert (await _types("monitoring_polls"))["id"] == "bigint"
    assert (await _types("monitoring_alerts"))["poll_id"] == "bigint"
    assert (await _types("availability_transitions"))["poll_id"] == "bigint"
    assert await _sequence_type("monitoring_polls") == "bigint"
    assert await _pending() == []

    # A key past the 32-bit range is now issued and stored.
    await pg_raw.execute(f"SELECT setval(pg_get_serial_sequence('trap_syslog_events', 'id'), {PAST_INT4})")
    new_id = await pg_raw.fetchval("INSERT INTO trap_syslog_events (message) VALUES ('after') RETURNING id")
    assert new_id == PAST_INT4 + 1


async def test_a_32_bit_sequence_alone_is_widened():
    seq = await pg_raw.fetchval("SELECT pg_get_serial_sequence('job_events', 'id')")
    await pg_raw.execute(f"ALTER SEQUENCE {seq} AS INTEGER")
    assert await _pending() == ["job_events"]
    await _migrate()
    assert await _sequence_type("job_events") == "bigint"


async def test_the_migration_leaves_tables_past_its_budget_to_the_background(monkeypatch, caplog):
    await _narrow("audit_events")
    await _narrow("interface_stats")
    monkeypatch.setattr(key_widening, "MIGRATION_TABLE_BYTES", 0)
    with caplog.at_level(logging.INFO, logger="plexus.key_widening"):
        await _migrate()
    assert set(await _pending()) == {"audit_events", "interface_stats"}
    assert "left for after startup" in caplog.text

    # The total budget: the smallest table goes first, the rest waits.
    monkeypatch.setattr(key_widening, "MIGRATION_TABLE_BYTES", 1 << 40)
    db = await db_module.get_db()
    try:
        sizes = dict(await key_widening.narrow_tables(db))
    finally:
        await db.close()
    monkeypatch.setattr(key_widening, "MIGRATION_TOTAL_BYTES", min(sizes.values()))
    await _migrate()
    assert len(await _pending()) == 1

    monkeypatch.setattr(key_widening, "MIGRATION_TOTAL_BYTES", 1 << 40)
    await _migrate()
    assert await _pending() == []


async def test_the_background_step_widens_what_is_left(monkeypatch):
    await _narrow("mac_move_events", (("mac_move_event_history", "event_id"),))
    monkeypatch.setenv(key_widening.BACKGROUND_ENV, "true")
    await key_widening.key_widening_loop()
    assert await _pending() == []
    assert (await _types("mac_move_event_history"))["event_id"] == "bigint"


async def test_the_background_step_can_be_turned_off(monkeypatch, caplog):
    await _narrow("ipam_ip_history")
    monkeypatch.setenv(key_widening.BACKGROUND_ENV, "false")
    with caplog.at_level(logging.WARNING, logger="plexus.key_widening"):
        await key_widening.key_widening_loop()
    assert await _pending() == ["ipam_ip_history"]
    assert key_widening.MANUAL_COMMAND in caplog.text
    monkeypatch.setenv(key_widening.BACKGROUND_ENV, "true")
    await key_widening.key_widening_loop()
    assert await _pending() == []


async def test_a_busy_table_is_left_for_a_later_try(monkeypatch):
    await _narrow("lab_runtime_events")
    holder = await pg_raw.connect()
    try:
        tx = holder.transaction()
        await tx.start()
        await holder.execute("LOCK TABLE lab_runtime_events IN ACCESS SHARE MODE")
        assert await key_widening._widen_one("lab_runtime_events", 0, lock_timeout="200ms") is False
        assert await _pending() == ["lab_runtime_events"]
        await tx.rollback()
    finally:
        await holder.close()
    assert await key_widening._widen_one("lab_runtime_events", 0, lock_timeout="5s") is True
    assert await _pending() == []


@pytest.mark.parametrize("value", ["false", "0", "no", "OFF", " Off "])
def test_background_switch_values(monkeypatch, value):
    monkeypatch.setenv(key_widening.BACKGROUND_ENV, value)
    assert key_widening.background_enabled() is False
