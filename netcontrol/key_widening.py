"""64-bit keys for the tables that grow with every poll or event.

A ``SERIAL`` key (and its sequence) stops at 2,147,483,647, and the values
of deleted rows are never given back: a table that retention keeps small
still runs out of keys after that many inserts in its life, and from then
on every insert fails. The tables in ``TABLES`` take a row per poll, per
received event or per change, some of them from what a network source
sends (``trap_syslog_events``), so a busy install, or a flood of accepted
syslog or traps, gets there.

New databases create these tables with ``BIGINT`` keys (``SCHEMA``). On an
existing database each table still on a 32-bit key is widened: its ``id``,
every column that references it, and its sequence. Changing a column's type
rewrites the table and holds it locked while it does, so

* migration 0177 widens, smallest first, the tables up to
  ``MIGRATION_TABLE_BYTES`` each and ``MIGRATION_TOTAL_BYTES`` in all, so
  the upgrade still starts within the container health check;
* ``key_widening_loop`` widens the rest after startup, one table at a time,
  smallest first. While a table is rewritten, its readers and writers wait
  (the trap and syslog writer keeps receiving into its bounded buffer). A
  table the rewrite cannot lock within ``LOCK_TIMEOUT`` is tried again
  later.

``PLEXUS_WIDEN_KEYS_IN_BACKGROUND=false`` turns the background step off:
startup then logs the tables left, and ``python -m netcontrol.key_widening``
widens them in a maintenance window.
"""

from __future__ import annotations

import asyncio
import os
import time

import routes.database as db

from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.key_widening")

TABLES: tuple[str, ...] = (
    "trap_syslog_events",
    "monitoring_polls",
    "monitoring_alerts",
    "route_snapshots",
    "availability_transitions",
    "interface_stats",
    "interface_error_stats",
    "interface_error_events",
    "sla_metrics",
    "metric_rollups",
    "mac_address_table",
    "arp_table",
    "mac_tracking_history",
    "mac_move_events",
    "mac_move_event_history",
    "cloud_traffic_metrics",
    "flow_summaries",
    "service_status_history",
    "topology_changes",
    "stp_topology_events",
    "config_drift_event_history",
    "compliance_scan_results",
    "audit_events",
    "job_events",
    "upgrade_events",
    "ipam_ip_history",
    "ipam_subnet_utilization",
    "lab_runtime_events",
)

MIGRATION_TABLE_BYTES = 64 * 1024 * 1024
MIGRATION_TOTAL_BYTES = 256 * 1024 * 1024
LOCK_TIMEOUT = "5s"
RETRY_SECONDS = 300.0
BACKGROUND_ENV = "PLEXUS_WIDEN_KEYS_IN_BACKGROUND"
MANUAL_COMMAND = "python -m netcontrol.key_widening"

# Postgres "lock_not_available": the lock_timeout passed.
_LOCK_NOT_AVAILABLE = "55P03"


async def _rows(conn, sql: str, params: tuple = ()) -> list:
    cursor = await conn.execute(sql, params)
    return list(await cursor.fetchall())


async def narrow_columns(conn, table: str) -> dict[str, list[str]]:
    """The 32-bit columns that hold ``table``'s key: its ``id`` and every
    column of a foreign key to it, by table. Empty when the table does not
    exist or all of them are 64-bit already."""
    found: dict[str, list[str]] = {}
    rows = await _rows(
        conn,
        """SELECT data_type FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = ? AND column_name = 'id'""",
        (table,),
    )
    if not rows:
        return found
    if rows[0][0] == "integer":
        found[table] = ["id"]
    for referencing, column in await _rows(
        conn,
        """SELECT cl.relname, a.attname
             FROM pg_constraint c
             JOIN pg_class cl ON cl.oid = c.conrelid
             JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
            WHERE c.contype = 'f' AND c.confrelid = to_regclass(?)
              AND a.atttypid = 'integer'::regtype
            ORDER BY cl.relname, a.attname""",
        (table,),
    ):
        found.setdefault(referencing, []).append(column)
    return found


async def _narrow_sequence(conn, table: str) -> str | None:
    """``table``'s key sequence when it is still 32-bit."""
    rows = await _rows(
        conn,
        """SELECT s.seqrelid::regclass::text
             FROM pg_sequence s
            WHERE s.seqrelid = to_regclass(pg_get_serial_sequence(?, 'id'))
              AND s.seqtypid = 'integer'::regtype""",
        (table,),
    )
    return rows[0][0] if rows else None


async def narrow_tables(conn) -> list[tuple[str, int]]:
    """The tables of ``TABLES`` with a 32-bit key column or sequence left,
    with the bytes a widening rewrites (the table and the tables that
    reference it, with their indexes), smallest first."""
    out: list[tuple[str, int]] = []
    for table in TABLES:
        columns = await narrow_columns(conn, table)
        if not columns and await _narrow_sequence(conn, table) is None:
            continue
        size = 0
        for name in columns or {table: []}:
            rows = await _rows(conn, "SELECT COALESCE(pg_total_relation_size(to_regclass(?)), 0)", (name,))
            size += int(rows[0][0] or 0)
        out.append((table, size))
    out.sort(key=lambda item: item[1])
    return out


async def widen(conn, table: str, *, lock_timeout: str | None = None) -> None:
    """Make ``table``'s key, the columns referencing it and its sequence
    64-bit, in one transaction (committed here). ``lock_timeout``: give up
    (Postgres error 55P03) when a lock is not granted within it."""
    columns = await narrow_columns(conn, table)
    sequence = await _narrow_sequence(conn, table)
    if lock_timeout:
        await conn.execute(f"SET LOCAL lock_timeout = '{lock_timeout}'")
    # Identifiers are fixed names from TABLES or read from the catalog for
    # them, quoted; no value from outside reaches the SQL.
    for name in sorted(columns, key=lambda n: n != table):
        changes = ", ".join(f'ALTER COLUMN "{c}" TYPE BIGINT' for c in columns[name])
        await conn.execute(f'ALTER TABLE "{name}" {changes}')
    if sequence:
        await conn.execute(f"ALTER SEQUENCE {sequence} AS BIGINT")
    await conn.commit()


def _is_lock_timeout(exc: BaseException) -> bool:
    return getattr(exc, "sqlstate", None) == _LOCK_NOT_AVAILABLE


async def widen_in_migration(conn) -> list[str]:
    """Migration 0177: widen what fits the startup budget; returns the
    tables left for later."""
    left: list[str] = []
    spent = 0
    for table, size in await narrow_tables(conn):
        if size > MIGRATION_TABLE_BYTES or spent + size > MIGRATION_TOTAL_BYTES:
            left.append(table)
            continue
        await widen(conn, table)
        spent += size
    if left:
        LOGGER.info(
            "key widening: %s left for after startup (larger than the upgrade's budget)",
            ", ".join(left),
        )
    return left


def background_enabled() -> bool:
    return os.getenv(BACKGROUND_ENV, "true").strip().lower() not in ("0", "false", "no", "off")


async def _widen_one(table: str, size: int, *, lock_timeout: str | None) -> bool:
    """Widen ``table`` on a connection of its own; False when the lock was
    not granted in time."""
    LOGGER.info(
        "key widening: rewriting %s (about %d MB) to 64-bit keys; its readers and writers wait until it ends",
        table,
        size // (1024 * 1024),
    )
    started = time.monotonic()
    conn = await db.get_db()
    try:
        await widen(conn, table, lock_timeout=lock_timeout)
    except Exception as exc:
        await conn.rollback()
        if _is_lock_timeout(exc):
            LOGGER.info("key widening: %s is busy; trying again later", table)
            return False
        raise
    finally:
        await conn.close()
    LOGGER.info("key widening: %s done in %.1f s", table, time.monotonic() - started)
    return True


async def _pending() -> list[tuple[str, int]]:
    conn = await db.get_db()
    try:
        return await narrow_tables(conn)
    finally:
        await conn.close()


async def key_widening_loop() -> None:
    """Background task started at every boot: widens the tables migration
    0177 left, one at a time, then returns."""
    while True:
        try:
            pending = await _pending()
            if not pending:
                return
            if not background_enabled():
                LOGGER.warning(
                    "key widening: %s still have 32-bit keys and %s=false; run `%s` in a maintenance window",
                    ", ".join(t for t, _ in pending),
                    BACKGROUND_ENV,
                    MANUAL_COMMAND,
                )
                return
            busy = False
            for table, size in pending:
                if not await _widen_one(table, size, lock_timeout=LOCK_TIMEOUT):
                    busy = True
            if busy:
                await asyncio.sleep(RETRY_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("key widening failed (%s); retrying", type(exc).__name__)
            await asyncio.sleep(RETRY_SECONDS)


async def _main() -> None:
    await db.init_db()
    for table, size in await _pending():
        await _widen_one(table, size, lock_timeout=None)
    left = await _pending()
    print("All key columns are 64-bit." if not left else f"Left: {', '.join(t for t, _ in left)}")


if __name__ == "__main__":
    asyncio.run(_main())
