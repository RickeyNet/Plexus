"""The newest availability state per entity is read from an index
(``idx_avail_transitions_entity``, migration 0198), not by reading every
transition of the SLA retention.

Covers, with invented data:
  * the migration creates the index the base schema has, and runs twice
  * on a seeded table, ``get_down_host_states`` and
    ``get_last_availability_states`` plan on that index (no bitmap heap or
    sequential scan of ``availability_transitions``) and still answer right
"""

from __future__ import annotations

import importlib

import pytest
import routes.database as db_module

import pg_raw
from query_counter import statements_counted

INDEX = "idx_avail_transitions_entity"
HOSTS = 30
HOST_FLAPS = 301
INTERFACES = 10
INTERFACE_FLAPS = 31


async def _index_def() -> str | None:
    return await pg_raw.fetchval("SELECT indexdef FROM pg_indexes WHERE indexname = $1", INDEX)


async def test_migration_0198_creates_the_entity_index():
    fresh = await _index_def()
    assert fresh is not None and "(host_id, entity_type, entity_id, id)" in fresh
    await pg_raw.execute(f"DROP INDEX {INDEX}")
    migration = importlib.import_module("routes.migrations.0198_availability_entity_index")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    assert await _index_def() == fresh


async def _seed() -> tuple[list[int], set[int]]:
    """``HOSTS`` hosts with years of flaps, in time order; every third host
    ends down."""
    group = await db_module.create_group("avail-index")
    hosts = [
        await db_module.add_host(group, f"avail-{n}", f"2001:db8::a:{n:x}", address_confirmed=True)
        for n in range(1, HOSTS + 1)
    ]
    await pg_raw.execute(
        """INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state)
           SELECT h, e.entity_type, e.entity_id,
                  CASE WHEN n % 2 = 0 THEN 'up' ELSE 'down' END,
                  CASE WHEN n % 2 = 0 THEN 'down' ELSE 'up' END
           FROM unnest($1::int[]) h,
                (SELECT 'host' AS entity_type, '' AS entity_id, $2::int AS flaps
                 UNION ALL SELECT 'interface', i::text, $3::int FROM generate_series(1, $4::int) i) e,
                generate_series(1, $2::int) n
           WHERE n <= e.flaps
           ORDER BY n, h""",
        hosts,
        HOST_FLAPS,
        INTERFACE_FLAPS,
        INTERFACES,
    )
    down = set(hosts[::3])
    await pg_raw.execute(
        """INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state)
           SELECT h, 'host', '', 'up', 'down' FROM unnest($1::int[]) h""",
        sorted(down),
    )
    # A not-polled host's unknown state is skipped by the down read.
    await pg_raw.execute(
        """INSERT INTO availability_transitions (host_id, entity_type, entity_id, old_state, new_state)
           VALUES ($1, 'host', '', 'down', 'unknown')""",
        hosts[0],
    )
    # As autovacuum leaves a settled table: statistics and the visibility
    # map (an index-only scan needs it).
    await pg_raw.execute("VACUUM ANALYZE availability_transitions")
    return hosts, down


async def _plans(monkeypatch, read, params: tuple):
    """Run ``read``; its result and the EXPLAIN of each statement it ran
    (with ``params``, the values ``read`` passed)."""
    with statements_counted(monkeypatch) as statements:
        result = await read()
    plans = []
    for sql in statements:
        rows = await pg_raw.fetch("EXPLAIN " + db_module._convert_qmark_to_dollar_params(sql), *params)
        plans.append("\n".join(r[0] for r in rows))
    return result, plans


def _assert_index_plan(plan: str) -> None:
    assert INDEX in plan, plan
    for scan in ("Seq Scan on availability_transitions", "Bitmap Heap Scan on availability_transitions"):
        assert scan not in plan, plan


@pytest.mark.parametrize("entity_type", ["host", "interface"])
async def test_last_states_read_the_index(monkeypatch, entity_type):
    hosts, down = await _seed()
    host = sorted(down)[1]
    states, plans = await _plans(
        monkeypatch,
        lambda: db_module.get_last_availability_states(host, entity_type),
        (host, entity_type, host, entity_type),
    )
    if entity_type == "host":
        assert states == {"": "down"}
    else:
        assert states == {str(i): "up" for i in range(1, INTERFACES + 1)}
    assert len(plans) == 1
    _assert_index_plan(plans[0])


async def test_down_hosts_read_the_index(monkeypatch):
    hosts, down = await _seed()
    rows, plans = await _plans(monkeypatch, lambda: db_module.get_down_host_states(2), (2,))
    # hosts[0] ends unknown: its last known state (down) still counts.
    assert {int(r["host_id"]) for r in rows} == down
    assert len(plans) == 1
    _assert_index_plan(plans[0])
