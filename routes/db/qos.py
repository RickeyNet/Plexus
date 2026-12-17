"""QoS policy monitoring storage (``netcontrol.qos_health``): the newest
read of each host and the history of one class.

Table (migration 0161): ``qos_snapshots``, one row per host (``detail``:
JSON text, ``qos_health.snapshot``); rows go with their host (ON DELETE
CASCADE). The per-class history is ``metric_samples`` and
``metric_rollups`` rows of the ``qos_class_*`` metrics, one series per
class (``labels_json``, ``qos_health.labels_json``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "upsert_qos_snapshot",
    "delete_qos_snapshot",
    "get_qos_snapshot",
    "list_qos_snapshots",
    "query_qos_class_series",
]


async def upsert_qos_snapshot(host_id: int, detail: dict) -> None:
    """Store ``detail`` as the host's newest QoS read."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO qos_snapshots (host_id, read_at, detail)
               VALUES (?, NOW(), ?)
               ON CONFLICT (host_id) DO UPDATE SET read_at = excluded.read_at, detail = excluded.detail""",
            (host_id, json.dumps(detail, sort_keys=True)),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_qos_snapshot(host_id: int) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM qos_snapshots WHERE host_id = ?", (host_id,))
        await db.commit()
        return int(cursor.rowcount or 0)
    finally:
        await db.close()


def _decode(row: dict) -> dict:
    try:
        row["detail"] = json.loads(row.get("detail") or "{}")
    except ValueError:
        row["detail"] = {}
    return row


async def get_qos_snapshot(host_id: int) -> dict | None:
    """The host's newest QoS read (``detail`` decoded), or None."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT host_id, to_char(read_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') AS read_at, detail
               FROM qos_snapshots WHERE host_id = ?""",
            (host_id,),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return _decode(rows[0]) if rows else None


async def list_qos_snapshots(host_ids: Iterable[int] | None = None) -> list[dict]:
    """Every host's newest QoS read with its host name, or only those of
    ``host_ids`` (an empty list: none)."""
    clause = ""
    params: tuple = ()
    if host_ids is not None:
        ids = sorted({int(h) for h in host_ids})
        if not ids:
            return []
        clause = f"WHERE q.host_id IN ({','.join('?' for _ in ids)})"
        params = tuple(ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT q.host_id, h.hostname,
                       to_char(q.read_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') AS read_at, q.detail
                FROM qos_snapshots q JOIN hosts h ON h.id = q.host_id
                {clause}
                ORDER BY q.host_id""",  # nosec B608 - placeholders only
            params,
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return [_decode(row) for row in rows]


async def query_qos_class_series(
    host_id: int,
    labels_json: str,
    metric_names: Iterable[str],
    seconds: int,
    source: str = "raw",
    limit: int = 5000,
    *,
    window: tuple[datetime, datetime] | None = None,
) -> list[dict]:
    """The points of one class's series over the last ``seconds`` (or inside
    ``window``, a start and end), oldest
    first: ``metric_name``, ``at`` (UTC text) and ``value``. ``source``
    ``raw`` reads the samples, ``hourly`` or ``daily`` the rollups
    (``value`` their mean)."""
    names = list(dict.fromkeys(metric_names))
    if not names:
        return []
    placeholders = ",".join("?" for _ in names)
    now = datetime.now(UTC)
    # Without a window the end stays open: a cut to whole seconds would drop the newest point.
    since, until = window or (now - timedelta(seconds=int(seconds)), now + timedelta(days=1))
    since_text, until_text = (t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S") for t in (since, until))
    if source == "raw":
        sql = f"""SELECT metric_name, to_char(sampled_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') AS at, value
                  FROM metric_samples
                  WHERE host_id = ? AND labels_json = ? AND metric_name IN ({placeholders})
                    AND sampled_at >= CAST(? AS TIMESTAMPTZ) AND sampled_at <= CAST(? AS TIMESTAMPTZ)
                  ORDER BY sampled_at LIMIT ?"""  # nosec B608 - placeholders only
        params: tuple = (host_id, labels_json, *names, since_text, until_text, limit)
    else:
        sql = f"""SELECT metric_name, period_start AS at, val_avg AS value
                  FROM metric_rollups
                  WHERE host_id = ? AND labels_json = ? AND metric_name IN ({placeholders})
                    AND time_window = ? AND period_start >= ? AND period_start <= ?
                  ORDER BY period_start LIMIT ?"""  # nosec B608 - placeholders only
        params = (host_id, labels_json, *names, source, since_text, until_text, limit)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
