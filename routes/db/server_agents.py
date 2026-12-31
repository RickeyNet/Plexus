"""Server agent enrollment, single-snapshot storage, and atomic metric ingestion.

The package inventory of a posture report is kept in ``packages_json``; the
posture keeps only its status, manager and total, so that nothing but the
CVE assessment (``packages``) loads the rows.

The Windows log events of a health report go to ``trap_syslog_events`` in the
transaction that accepts the report, with where each log was read to
(``events_json``), so a report is taken whole or not at all."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

import routes.database as core
from routes.db.path_tests import utc_text

# Project only the platform fields, not a page of full snapshots. The first
# posture report can arrive before the first heartbeat.
_SUMMARY = """SELECT a.host_id, h.hostname, h.group_id, a.enrolled_at, a.last_seen_at, a.posture_at,
                     COALESCE(a.health_json, a.posture_json)::json ->> 'distro' AS distro,
                     COALESCE(a.health_json, a.posture_json)::json ->> 'release' AS release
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
    for column in ("health_json", "posture_json"):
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
                      a.posture_at, a.posture_json
               FROM server_agents a JOIN hosts h ON h.id = a.host_id
               WHERE a.host_id > ? ORDER BY a.host_id LIMIT 100""",
            (after,),
        )
        return [_row(row, wire=False) for row in await cursor.fetchall()]


EventTaker = Callable[[int, dict[str, Any]], tuple[dict[str, Any], list[tuple[str, str]]]]


async def ingest(
    digest: str,
    report: dict[str, Any],
    samples: list[tuple[str, str, float]],
    events: EventTaker | None = None,
    transport: str = "agent",
) -> bool:
    """Accept at most one health report per 20s and posture report per 15 mins.

    The UPDATE rechecks the digest under the write lock, so an in-flight
    report cannot survive revocation or rotation. The same transaction stores
    the metrics; reports cannot replace another host's row or inject timestamps.

    ``events`` (a health report with Windows log events) is called with the
    host and the stored ``events_json`` while the agent's row is locked, and
    returns the value to store and the new events as ``(severity, message)``:
    they are stored as syslog events of the host, arrived over ``transport``,
    in this transaction. Two reports of one agent cannot both take an event.
    """
    health = report["kind"] == "health"
    column, stamp, interval = ("health_json", "last_seen_at", 20) if health else ("posture_json", "posture_at", 900)
    extra, values = "", []
    if not health:
        report = dict(report)
        inventory = report.pop("packages", None)
        if inventory is not None:
            report["packages"] = {key: value for key, value in inventory.items() if key != "rows"}
        extra = ", packages_json = ?"
        values = [_text(inventory) if inventory is not None else None]
    async with connection() as db:
        cursor = await db.execute(
            f"""UPDATE server_agents SET {column} = ?, {stamp} = NOW(){extra}
               WHERE token_hash = ? AND ({stamp} IS NULL OR
                 {stamp} <= NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION)))
               RETURNING host_id, events_json""",
            (_text(report), *values, digest, interval),
        )
        row = await cursor.fetchone()
        if row is None:
            return False
        if samples:
            await db.executemany(
                "INSERT INTO metric_samples (host_id, metric_name, labels_json, value) VALUES (?, ?, ?, ?)",
                [(row["host_id"], name, labels, value) for name, labels, value in samples],
            )
        if events is not None:
            cursor, found = events(row["host_id"], json.loads(row["events_json"]) if row["events_json"] else {})
            await db.execute(
                "UPDATE server_agents SET events_json = ? WHERE host_id = ?", (_text(cursor), row["host_id"])
            )
            if found:
                await db.executemany(
                    """INSERT INTO trap_syslog_events
                       (source_ip, host_id, event_type, severity, message, raw_data, transport)
                       SELECT ip_address, id, 'syslog', ?, ?, ?, ? FROM hosts WHERE id = ?""",
                    [(severity, text, text, transport, row["host_id"]) for severity, text in found],
                )
        await db.commit()
        return True


def _text(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


async def packages(host_id: int) -> dict | None:
    """The package inventory of the host's latest posture report, rows included."""
    async with connection(read_only=True) as db:
        cursor = await db.execute("SELECT packages_json FROM server_agents WHERE host_id = ?", (host_id,))
        row = await cursor.fetchone()
        return json.loads(row["packages_json"]) if row and row["packages_json"] else None


async def record_posture_history(host_id: int, reported_at: str, samples: list[tuple[str, str, float]]) -> bool:
    """Store one posture report's samples, timed at the report, once: a
    report already recorded (by an earlier evaluation or another process)
    is not recorded again. Returns whether it stored them."""
    if not samples:
        return False
    async with connection() as db:
        names = sorted({name for name, _, _ in samples})
        cursor = await db.execute(
            f"""SELECT 1 FROM metric_samples
               WHERE host_id = ? AND metric_name IN ({", ".join("?" * len(names))}) AND labels_json = ?
                 AND sampled_at = CAST(CAST(? AS TEXT) AS TIMESTAMPTZ) LIMIT 1""",  # nosec B608 - placeholders only
            (host_id, *names, samples[0][1], reported_at),
        )
        if await cursor.fetchone() is not None:
            return False
        await db.executemany(
            """INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at)
               VALUES (?, ?, ?, ?, CAST(CAST(? AS TEXT) AS TIMESTAMPTZ))""",
            [(host_id, name, labels, value, reported_at) for name, labels, value in samples],
        )
        await db.commit()
        return True
