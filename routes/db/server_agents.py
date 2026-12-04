"""Linux agent enrollment, single-snapshot storage, and atomic metric ingestion."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import routes.database as core
from routes.db.path_tests import utc_text

_SUMMARY = """SELECT a.host_id, h.hostname, h.group_id, a.enrolled_at, a.last_seen_at, a.posture_at
              FROM server_agents a JOIN hosts h ON h.id = a.host_id"""


@asynccontextmanager
async def connection(*, read_only: bool = False):
    db = await core.get_db(read_only=read_only)
    try:
        yield db
    finally:
        await db.close()


async def enroll(host_id: int, digest: str) -> bool:
    async with connection() as db:
        cursor = await db.execute(
            """INSERT INTO server_agents (host_id, token_hash) VALUES (?, ?)
               ON CONFLICT (host_id) DO NOTHING RETURNING host_id""",
            (host_id, digest),
        )
        created = await cursor.fetchone() is not None
        await db.commit()
        return created


async def rotate(host_id: int, digest: str) -> bool:
    async with connection() as db:
        cursor = await db.execute("UPDATE server_agents SET token_hash = ? WHERE host_id = ?", (digest, host_id))
        await db.commit()
        return bool(cursor.rowcount)


async def revoke(host_id: int) -> bool:
    async with connection() as db:
        cursor = await db.execute("DELETE FROM server_agents WHERE host_id = ?", (host_id,))
        await db.commit()
        return bool(cursor.rowcount)


async def is_enrolled(host_id: int, enrolled_at) -> bool:
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            "SELECT 1 FROM server_agents WHERE host_id = ? AND enrolled_at = CAST(CAST(? AS TEXT) AS TIMESTAMPTZ)",
            (host_id, enrolled_at),
        )
        return await cursor.fetchone() is not None


async def authenticated(digest: str) -> bool:
    async with connection(read_only=True) as db:
        cursor = await db.execute("SELECT 1 FROM server_agents WHERE token_hash = ?", (digest,))
        return await cursor.fetchone() is not None


def _row(row, *, wire: bool) -> dict:
    result = dict(row)
    for column in ("health_json", "posture_json", "smart_json"):
        if column in result:
            value = result.pop(column)
            result[column.removesuffix("_json")] = json.loads(value) if value else None
    if wire:
        for column in ("enrolled_at", "last_seen_at", "posture_at"):
            result[column] = utc_text(result.get(column))
    return result


async def summary(limit: int, after: int) -> list[dict]:
    async with connection(read_only=True) as db:
        cursor = await db.execute(_SUMMARY + " WHERE a.host_id > ? ORDER BY a.host_id LIMIT ?", (after, limit))
        return [_row(row, wire=True) for row in await cursor.fetchall()]


async def detail(host_id: int) -> dict | None:
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT a.host_id, h.hostname, h.group_id, a.enrolled_at, a.last_seen_at, a.posture_at,
                      a.health_json, a.posture_json
               FROM server_agents a JOIN hosts h ON h.id = a.host_id WHERE a.host_id = ?""",
            (host_id,),
        )
        row = await cursor.fetchone()
        return _row(row, wire=True) if row else None


async def evaluation_rows(after: int) -> list[dict]:
    async with connection(read_only=True) as db:
        cursor = await db.execute(
            """SELECT a.host_id, h.hostname, h.group_id, a.enrolled_at, a.last_seen_at, a.health_json,
                      a.posture_at, CAST(CAST(a.posture_json AS JSONB) -> 'smart' AS TEXT) AS smart_json
               FROM server_agents a JOIN hosts h ON h.id = a.host_id
               WHERE a.host_id > ? ORDER BY a.host_id LIMIT 100""",
            (after,),
        )
        return [_row(row, wire=False) for row in await cursor.fetchall()]


async def ingest(digest: str, report: dict[str, Any], samples: list[tuple[str, str, float]]) -> bool:
    """Accept at most one health report per 20s and posture report per 15 mins.

    The UPDATE rechecks the digest under the write lock, so an in-flight
    report cannot survive revocation or rotation. The same transaction stores
    the metrics; reports cannot replace another host's row or inject timestamps.
    """
    health = report["kind"] == "health"
    column, stamp, interval = ("health_json", "last_seen_at", 20) if health else ("posture_json", "posture_at", 900)
    async with connection() as db:
        cursor = await db.execute(
            f"""UPDATE server_agents SET {column} = ?, {stamp} = NOW()
               WHERE token_hash = ? AND ({stamp} IS NULL OR
                 {stamp} <= NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))) RETURNING host_id""",
            (json.dumps(report, separators=(",", ":"), allow_nan=False), digest, interval),
        )
        row = await cursor.fetchone()
        if row is None:
            return False
        if samples:
            await db.executemany(
                "INSERT INTO metric_samples (host_id, metric_name, labels_json, value) VALUES (?, ?, ?, ?)",
                [(row["host_id"], name, labels, value) for name, labels, value in samples],
            )
        await db.commit()
        return True
