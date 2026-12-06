"""Stored vendor security feeds of the server-side Linux package CVE check
(migration 0174, ``netcontrol.integrations.os_cves``, docs/os-cve-feeds.md).

A feed's rows (tests, clauses, sets, definitions) are replaced in one
transaction, so a reader sees the old feed or the new one, never a mix. A
failed sync only changes the feed's status row.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import routes.database  # noqa: F401 - loaded before routes.db.path_tests, which it imports back
from routes.db.path_tests import utc_text
from routes.db.scalars import fetch_required_scalar
from routes.db.server_agents import connection

_FEED_COLUMNS = """feed, wanted_at, fetched_at, attempted_at, state, error, version,
                   definitions, tests, rejected"""
# Rows of one stored feed, in the order they are deleted.
_ROW_TABLES = ("os_cve_definitions", "os_cve_sets", "os_cve_clauses", "os_cve_tests")
_INSERT = {
    "T": "INSERT INTO os_cve_tests (feed, test_no, kind, name, version, extra) VALUES (?, ?, ?, ?, ?, ?)",
    "C": "INSERT INTO os_cve_clauses (feed, clause_no, test_no) VALUES (?, ?, ?)",
    "S": "INSERT INTO os_cve_sets (feed, set_no, clause_no) VALUES (?, ?, ?)",
    "D": "INSERT INTO os_cve_definitions (feed, def_no, cve, severity, set_no, package) VALUES (?, ?, ?, ?, ?, ?)",
}


def _feed_row(row) -> dict[str, Any]:
    result = dict(row)
    for column in ("wanted_at", "fetched_at", "attempted_at"):
        result[column] = utc_text(result.get(column))
    return result


async def get_settings() -> dict[str, str]:
    async with connection(read_only=True) as db:
        cursor = await db.execute("SELECT key, value FROM os_cve_settings")
        return {row["key"]: row["value"] for row in await cursor.fetchall()}


async def set_setting(key: str, value: str) -> None:
    async with connection() as db:
        await db.execute(
            "INSERT INTO os_cve_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await db.commit()


async def note_wanted(feed: str) -> None:
    async with connection() as db:
        await db.execute(
            """INSERT INTO os_cve_feeds (feed, wanted_at) VALUES (?, NOW())
               ON CONFLICT (feed) DO UPDATE SET wanted_at = NOW()""",
            (feed,),
        )
        await db.commit()


async def list_feeds() -> list[dict[str, Any]]:
    async with connection(read_only=True) as db:
        cursor = await db.execute(f"SELECT {_FEED_COLUMNS} FROM os_cve_feeds ORDER BY feed")  # nosec B608 - fixed column list
        return [_feed_row(row) for row in await cursor.fetchall()]


async def get_feed(feed: str) -> dict[str, Any] | None:
    async with connection(read_only=True) as db:
        cursor = await db.execute(f"SELECT {_FEED_COLUMNS} FROM os_cve_feeds WHERE feed = ?", (feed,))  # nosec B608 - fixed column list
        row = await cursor.fetchone()
        return _feed_row(row) if row else None


async def record_failure(feed: str, error: str) -> None:
    """Note a failed sync; the stored rows and ``fetched_at`` stay."""
    async with connection() as db:
        await db.execute(
            """INSERT INTO os_cve_feeds (feed, attempted_at, state, error) VALUES (?, NOW(), 'error', ?)
               ON CONFLICT (feed) DO UPDATE SET attempted_at = NOW(), state = 'error', error = excluded.error""",
            (feed, error),
        )
        await db.commit()


async def replace_feed(
    feed: str,
    fetched_at: str,
    batches: AsyncIterator[tuple[str, list[tuple]]],
    *,
    definitions: int,
    tests: int,
    rejected: int,
) -> int:
    """Replace every stored row of ``feed`` with ``batches`` (``(record
    kind, rows)``) and mark it fetched at ``fetched_at`` (ISO time), in one
    transaction. Returns the new feed version. Raises, with nothing
    changed, when a batch or a statement fails."""
    async with connection() as db:
        try:
            async with db.atomic():
                await db.execute("INSERT INTO os_cve_feeds (feed) VALUES (?) ON CONFLICT (feed) DO NOTHING", (feed,))
                for table in _ROW_TABLES:
                    await db.execute(f"DELETE FROM {table} WHERE feed = ?", (feed,))  # nosec B608 - fixed table names
                async for kind, rows in batches:
                    await db.executemany(_INSERT[kind], [(feed, *row) for row in rows])
                cursor = await db.execute(
                    """UPDATE os_cve_feeds SET fetched_at = CAST(CAST(? AS TEXT) AS TIMESTAMPTZ), attempted_at = NOW(),
                              state = 'ok', error = '', version = version + 1,
                              definitions = ?, tests = ?, rejected = ?
                       WHERE feed = ? RETURNING version""",
                    (fetched_at, definitions, tests, rejected, feed),
                )
                version = int(await fetch_required_scalar(cursor, "OS CVE feed version update"))
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        # Fresh planner statistics: right after a bulk load the planner
        # would otherwise guess, and the first checks of every host pay for it.
        for table in _ROW_TABLES:
            await db.execute(f"ANALYZE {table}")  # nosec B608 - fixed table names
        await db.commit()
        return version


async def tests_for(feed: str, names: list[str]) -> list[dict[str, Any]]:
    """The tests of ``feed`` about any of the package ``names``, and every
    test that names no installed package (kernel, ``true``, ``unknown``)."""
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT test_no, kind, name, version, extra FROM os_cve_tests
               WHERE feed = ? AND (name = ANY(CAST(? AS TEXT[]))
                                   OR kind IN ('uname', 'kernel_lt', 'true', 'unknown'))""",
            (feed, names),
        )
        return [dict(row) for row in await cursor.fetchall()]


async def clauses_with(feed: str, tests: list[int]) -> list[tuple[int, int]]:
    """``(clause, test)`` for every test of every clause that holds one of ``tests``."""
    if not tests:
        return []
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT clause_no, test_no FROM os_cve_clauses
               WHERE feed = ? AND clause_no IN (
                   SELECT clause_no FROM os_cve_clauses WHERE feed = ? AND test_no = ANY(CAST(? AS INTEGER[])))""",
            (feed, feed, tests),
        )
        return [(row["clause_no"], row["test_no"]) for row in await cursor.fetchall()]


async def definitions_with(feed: str, clauses: list[int]) -> list[dict[str, Any]]:
    """The definitions whose set holds one of ``clauses``, one row per such clause."""
    if not clauses:
        return []
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT d.def_no, d.cve, d.severity, d.package, s.clause_no
               FROM os_cve_sets s JOIN os_cve_definitions d ON d.feed = s.feed AND d.set_no = s.set_no
               WHERE s.feed = ? AND s.clause_no = ANY(CAST(? AS INTEGER[]))""",
            (feed, clauses),
        )
        return [dict(row) for row in await cursor.fetchall()]
