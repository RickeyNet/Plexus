"""Synthetic probes: storage only (what a check does is
``netcontrol.synthetic_probes``; the scheduler, alerts and API are
``netcontrol.routes.synthetic_probes``).

Tables (migration 0155): ``synthetic_probes`` (settings and state),
``synthetic_probe_results`` (every check, kept for the monitoring
``retention_days``) and ``synthetic_probe_daily`` (per probe and UTC day:
checks, up checks, latency count / sum / sum of squares / max, loss count /
sum; kept for ``sla_retention_days``). Times are ``TIMESTAMPTZ``; the day
of a rollup row is ``YYYY-MM-DD`` text (UTC).

Migration 0173 adds two columns for application checks (type ``app``):
``credential_enc`` (the application's token or API key, encrypted with
``routes.crypto``; ``""`` for none; never returned by the API) and
``app_json`` (what the application reported at the last check that read
it; ``""`` for nothing). A probe dict has ``app`` (the parsed facts or
``None``) and ``credential_enc``.

Migration 0215 adds ``poller_id``: the remote poller that runs the probe
(``NULL``: central; read with the poller's name as ``poller_name``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db.scalars import fetch_required_scalar

__all__ = [
    "PROBE_STATE_COLUMNS",
    "claim_due_synthetic_probes",
    "count_synthetic_probes",
    "create_synthetic_probe",
    "delete_synthetic_probe",
    "get_synthetic_probe",
    "get_synthetic_probe_results",
    "get_synthetic_probe_metric_sums",
    "list_synthetic_probes",
    "purge_synthetic_probe_data",
    "record_synthetic_probe_check",
    "reset_synthetic_probe_state",
    "synthetic_probe_name_taken",
    "update_synthetic_probe",
]

_SETTING_COLUMNS = (
    "name",
    "probe_type",
    "target",
    "port",
    "host_id",
    "enabled",
    "interval_seconds",
    "timeout_seconds",
    "failures_to_alert",
    "severity",
    "latency_warn_ms",
    "poller_id",
)
# The state columns a check writes (``netcontrol.synthetic_probes.evaluate_check``).
PROBE_STATE_COLUMNS = (
    "status",
    "status_since",
    "consecutive_failures",
    "latency_streak",
    "last_checked_at",
    "last_latency_ms",
    "last_packet_loss_pct",
    "last_detail",
    "cert_expires_at",
    "alert_down",
    "alert_latency",
    "alert_cert",
    "app_json",
)
_BOOL_COLUMNS = ("enabled", "alert_down", "alert_latency", "alert_cert")

_SELECT = """SELECT p.*, h.hostname AS hostname, h.group_id AS host_group_id, rp.name AS poller_name
             FROM synthetic_probes p LEFT JOIN hosts h ON h.id = p.host_id
             LEFT JOIN remote_pollers rp ON rp.id = p.poller_id"""


def _probe(row: dict | None) -> dict | None:
    if row is None:
        return None
    item = dict(row)
    try:
        item["options"] = json.loads(item.pop("options_json", None) or "{}")
    except TypeError, ValueError:
        item["options"] = {}
    try:
        facts = json.loads(item.pop("app_json", None) or "null")
    except TypeError, ValueError:
        facts = None
    item["app"] = facts if isinstance(facts, dict) else None
    item["credential_enc"] = str(item.get("credential_enc") or "")
    for column in _BOOL_COLUMNS:
        item[column] = bool(item.get(column))
    return item


def _db_value(column: str, value: Any) -> Any:
    if column in _BOOL_COLUMNS:
        return 1 if value else 0
    return value


async def list_synthetic_probes(*, enabled_only: bool = False) -> list[dict]:
    """Every probe with its host's name (``hostname``) and inventory group
    (``host_group_id``), by name."""
    where = " WHERE p.enabled = 1" if enabled_only else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT}{where} ORDER BY LOWER(p.name), p.id")
        return [p for p in (_probe(r) for r in rows_to_list(await cursor.fetchall())) if p is not None]
    finally:
        await db.close()


async def get_synthetic_probe(probe_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT} WHERE p.id = ?", (int(probe_id),))
        return _probe(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


async def count_synthetic_probes() -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) AS n FROM synthetic_probes")
        row = await cursor.fetchone()
        return int(row["n"] or 0) if row else 0
    finally:
        await db.close()


async def synthetic_probe_name_taken(name: str, exclude_id: int | None = None) -> bool:
    """Whether another probe has ``name`` (ignoring case)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id FROM synthetic_probes WHERE LOWER(name) = LOWER(?) AND id <> ?",
            (name, int(exclude_id or 0)),
        )
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def create_synthetic_probe(fields: dict, created_by: str = "", credential_enc: str = "") -> int:
    """Store a new probe (``fields``: the checked writable fields;
    ``credential_enc``: an ``app`` probe's encrypted credential); its state
    starts ``unknown``. Returns its id."""
    columns = [*_SETTING_COLUMNS, "options_json", "created_by", "credential_enc"]
    values = [_db_value(c, fields.get(c)) for c in _SETTING_COLUMNS]
    values += [json.dumps(fields.get("options") or {}, sort_keys=True), created_by, credential_enc or ""]
    marks = ", ".join("?" for _ in columns)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""INSERT INTO synthetic_probes ({", ".join(columns)}, status_since)
                VALUES ({marks}, NOW()) RETURNING id""",  # nosec B608 - fixed column names
            tuple(values),
        )
        probe_id = int(await fetch_required_scalar(cursor, "synthetic probe insert"))
        await db.commit()
        return probe_id
    finally:
        await db.close()


def _reset_sql() -> str:
    return (
        "status = 'unknown', status_since = NOW(), consecutive_failures = 0, latency_streak = 0, "
        "last_checked_at = NULL, last_latency_ms = NULL, last_packet_loss_pct = NULL, last_detail = '', "
        "cert_expires_at = NULL, alert_down = 0, alert_latency = 0, alert_cert = 0, claimed_at = NULL, app_json = ''"
    )


async def update_synthetic_probe(
    probe_id: int, fields: dict, *, reset_state: bool = False, credential_enc: str | None = None
) -> None:
    """Write the checked writable fields of a probe. ``reset_state``: start
    its state over (``unknown``, counters and alert flags cleared, the
    application facts dropped, due for a check now): what it checks or
    where it alerts changed, or it was disabled. ``credential_enc``: the
    new encrypted credential (``""`` clears it; ``None`` keeps it)."""
    sets = [f"{c} = ?" for c in _SETTING_COLUMNS] + ["options_json = ?", "updated_at = NOW()"]
    values = [_db_value(c, fields.get(c)) for c in _SETTING_COLUMNS]
    values.append(json.dumps(fields.get("options") or {}, sort_keys=True))
    if credential_enc is not None:
        sets.insert(len(_SETTING_COLUMNS) + 1, "credential_enc = ?")
        values.append(credential_enc)
    if reset_state:
        sets.append(_reset_sql())
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE synthetic_probes SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*values, int(probe_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def reset_synthetic_probe_state(probe_id: int) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(f"UPDATE synthetic_probes SET {_reset_sql()} WHERE id = ?", (int(probe_id),))  # nosec B608
        await db.commit()
    finally:
        await db.close()


async def delete_synthetic_probe(probe_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM synthetic_probes WHERE id = ?", (int(probe_id),))
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def claim_due_synthetic_probes(limit: int = 500, exclude_poller_ids: Iterable[int] = ()) -> list[dict]:
    """The enabled probes due for a check (never claimed, or claimed at
    least ``interval_seconds`` ago), each claimed now in one statement: two
    app processes that ask together never get the same probe.
    ``exclude_poller_ids``: the remote pollers whose probes central does
    not run now (``remote_pollers.check_runner``)."""
    skip = sorted({int(p) for p in exclude_poller_ids})
    skip_sql = f" AND (poller_id IS NULL OR poller_id NOT IN ({', '.join('?' for _ in skip)}))" if skip else ""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE synthetic_probes SET claimed_at = NOW()
               WHERE id IN (
                   SELECT id FROM synthetic_probes
                   WHERE enabled = 1
                     AND (claimed_at IS NULL
                          OR claimed_at <= NOW() - make_interval(secs => interval_seconds)){skip_sql}
                   ORDER BY claimed_at NULLS FIRST, id
                   LIMIT ?
                   FOR UPDATE SKIP LOCKED
               )
               RETURNING id""",  # nosec B608 - placeholders only
            (*skip, max(1, int(limit))),
        )
        ids = [int(r["id"]) for r in rows_to_list(await cursor.fetchall())]
        await db.commit()
    finally:
        await db.close()
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT} WHERE p.id IN ({marks}) ORDER BY p.id", tuple(ids))  # nosec B608
        return [p for p in (_probe(r) for r in rows_to_list(await cursor.fetchall())) if p is not None]
    finally:
        await db.close()


def _day(moment: datetime) -> str:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC).strftime("%Y-%m-%d")


async def record_synthetic_probe_check(probe_id: int, result: dict, state: dict, checked_at: datetime) -> bool:
    """Store one check in one transaction: the result row, the day's
    rollup and the probe's state columns (``state``: the columns of
    ``PROBE_STATE_COLUMNS`` to write). Also marks the probe claimed now, so
    a check run on demand pushes the next scheduled one back. Returns False
    (nothing stored) when the probe is gone."""
    latency = result.get("latency_ms")
    loss = result.get("packet_loss_pct")
    up = result.get("status") == "up"
    sets = [f"{c} = ?" for c in PROBE_STATE_COLUMNS if c in state]
    values = [_db_value(c, state[c]) for c in PROBE_STATE_COLUMNS if c in state]
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE synthetic_probes SET {', '.join([*sets, 'claimed_at = ?'])} WHERE id = ?",  # nosec B608
            (*values, checked_at, int(probe_id)),
        )
        if not cursor.rowcount:
            await db.rollback()
            return False
        await db.execute(
            """INSERT INTO synthetic_probe_results (probe_id, checked_at, status, latency_ms, packet_loss_pct, detail)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (int(probe_id), checked_at, str(result.get("status")), latency, loss, str(result.get("detail") or "")),
        )
        await db.execute(
            """INSERT INTO synthetic_probe_daily
               (probe_id, day, checks, up_checks, latency_count, latency_sum, latency_sum_sq, latency_max,
                loss_count, loss_sum)
               VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (probe_id, day) DO UPDATE SET
                   checks = synthetic_probe_daily.checks + 1,
                   up_checks = synthetic_probe_daily.up_checks + excluded.up_checks,
                   latency_count = synthetic_probe_daily.latency_count + excluded.latency_count,
                   latency_sum = synthetic_probe_daily.latency_sum + excluded.latency_sum,
                   latency_sum_sq = synthetic_probe_daily.latency_sum_sq + excluded.latency_sum_sq,
                   latency_max = GREATEST(synthetic_probe_daily.latency_max, excluded.latency_max),
                   loss_count = synthetic_probe_daily.loss_count + excluded.loss_count,
                   loss_sum = synthetic_probe_daily.loss_sum + excluded.loss_sum""",
            (
                int(probe_id),
                _day(checked_at),
                1 if up else 0,
                1 if latency is not None else 0,
                float(latency or 0.0),
                float(latency or 0.0) ** 2,
                latency,
                1 if loss is not None else 0,
                float(loss or 0.0),
            ),
        )
        await db.commit()
        return True
    finally:
        await db.close()


async def get_synthetic_probe_results(probe_id: int, since: datetime, limit: int = 2000) -> dict[str, Any]:
    """The checks of one probe since ``since``: the newest ``limit`` of
    them, oldest first (``results``), and the summary of every check of the
    period (``summary``: checks, up checks, uptime %, mean and max latency,
    mean loss)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT checked_at, status, latency_ms, packet_loss_pct, detail FROM synthetic_probe_results
               WHERE probe_id = ? AND checked_at >= ?
               ORDER BY checked_at DESC, id DESC LIMIT ?""",
            (int(probe_id), since, max(1, int(limit))),
        )
        rows = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            """SELECT COUNT(*) AS checks,
                      COALESCE(SUM(CASE WHEN status = 'up' THEN 1 ELSE 0 END), 0) AS up_checks,
                      AVG(latency_ms) AS latency_avg, MAX(latency_ms) AS latency_max,
                      AVG(packet_loss_pct) AS loss_avg
               FROM synthetic_probe_results WHERE probe_id = ? AND checked_at >= ?""",
            (int(probe_id), since),
        )
        agg = row_to_dict(await cursor.fetchone()) or {}
    finally:
        await db.close()
    rows.reverse()
    checks = int(agg.get("checks") or 0)
    up_checks = int(agg.get("up_checks") or 0)

    def _round(value: Any) -> float | None:
        return round(float(value), 2) if value is not None else None

    return {
        "results": rows,
        "summary": {
            "checks": checks,
            "up_checks": up_checks,
            "uptime_pct": round(up_checks / checks * 100, 2) if checks else None,
            "latency_avg_ms": _round(agg.get("latency_avg")),
            "latency_max_ms": _round(agg.get("latency_max")),
            "packet_loss_avg_pct": _round(agg.get("loss_avg")),
        },
    }


async def get_synthetic_probe_metric_sums(
    probe_ids: Iterable[int], window_start: datetime, window_end: datetime
) -> dict[int, dict[str, float]]:
    """Per probe: the count and sum of its check latencies and losses over
    ``[window_start, window_end]``, from the raw checks for the partial
    first day and the daily rollups for every whole day after it (so a
    window longer than the raw retention still has its days). Two queries
    whatever the number of probes."""
    ids = sorted({int(i) for i in probe_ids})
    if not ids:
        return {}
    start = window_start if window_start.tzinfo else window_start.replace(tzinfo=UTC)
    floor = start.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = floor if floor == start else floor + timedelta(days=1)
    marks = ", ".join("?" for _ in ids)
    sums: dict[int, dict[str, float]] = {
        i: {"latency_count": 0, "latency_sum": 0.0, "loss_count": 0, "loss_sum": 0.0} for i in ids
    }
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT probe_id, COUNT(latency_ms) AS latency_count, COALESCE(SUM(latency_ms), 0) AS latency_sum,
                       COUNT(packet_loss_pct) AS loss_count, COALESCE(SUM(packet_loss_pct), 0) AS loss_sum
                FROM synthetic_probe_results
                WHERE probe_id IN ({marks}) AND checked_at >= ? AND checked_at < ? AND checked_at <= ?
                GROUP BY probe_id""",  # nosec B608 - placeholders only
            (*ids, start, first_day, window_end),
        )
        raw = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            f"""SELECT probe_id, SUM(latency_count) AS latency_count, SUM(latency_sum) AS latency_sum,
                       SUM(loss_count) AS loss_count, SUM(loss_sum) AS loss_sum
                FROM synthetic_probe_daily
                WHERE probe_id IN ({marks}) AND day >= ? AND day <= ?
                GROUP BY probe_id""",  # nosec B608 - placeholders only
            (*ids, first_day.strftime("%Y-%m-%d"), _day(window_end)),
        )
        daily = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in [*raw, *daily]:
        entry = sums[int(row["probe_id"])]
        for key in ("latency_count", "latency_sum", "loss_count", "loss_sum"):
            entry[key] += float(row[key] or 0)
    return sums


async def purge_synthetic_probe_data(retention_days: int, rollup_retention_days: int) -> int:
    """Delete checks older than ``retention_days`` and daily rows older
    than ``rollup_retention_days``. Returns the number of rows deleted."""
    now = datetime.now(UTC)
    raw_cutoff = now - timedelta(days=max(1, int(retention_days)))
    rollup_cutoff = now - timedelta(days=max(1, int(rollup_retention_days)))
    deleted = await _dbcore.chunked_delete("synthetic_probe_results", "checked_at < ?", (raw_cutoff,))
    deleted += await _dbcore.chunked_delete("synthetic_probe_daily", "day < ?", (rollup_cutoff.strftime("%Y-%m-%d"),))
    return deleted
