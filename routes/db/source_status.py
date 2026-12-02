"""Status reads of the topology sources (migration 0168).

One row per source (``provider``, ``org_ref``) with the outcome of its last
status-only read (``netcontrol.routes.source_status``): when it ran, the
last time it worked, the last error, the warnings of the last read and how
many tracked entities it read and changed. The states themselves go to the
topology availability tracker (``topology_entity_state``).

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.meraki import _iso_stamps

__all__ = [
    "record_source_status_read",
    "list_source_status_reads",
    "delete_source_status_read",
]


def _row(row: dict) -> dict:
    _iso_stamps(row, "last_read_at", "last_ok_at")
    try:
        warnings = json.loads(row.pop("warnings_json", None) or "[]")
    except TypeError, ValueError:
        warnings = []
    row["warnings"] = [str(w) for w in warnings] if isinstance(warnings, list) else []
    row["org_ref"] = int(row["org_ref"])
    return row


async def record_source_status_read(
    provider: str,
    org_ref: int,
    *,
    ok: bool,
    error: str = "",
    warnings: list[str] | None = None,
    entity_count: int = 0,
    change_count: int = 0,
    at: datetime | None = None,
) -> None:
    """Store the outcome of one status read of a source. A failed read
    keeps the time of the last one that worked."""
    moment = at or datetime.now(UTC)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO source_status_reads
                   (provider, org_ref, last_read_at, last_ok_at, last_error, warnings_json,
                    entity_count, change_count)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(provider, org_ref) DO UPDATE SET
                   last_read_at = excluded.last_read_at,
                   last_ok_at = COALESCE(excluded.last_ok_at, source_status_reads.last_ok_at),
                   last_error = excluded.last_error,
                   warnings_json = excluded.warnings_json,
                   entity_count = excluded.entity_count,
                   change_count = excluded.change_count""",
            (
                str(provider),
                int(org_ref),
                moment,
                moment if ok else None,
                str(error or "")[:500],
                json.dumps([str(w)[:500] for w in (warnings or [])][:20]),
                int(entity_count),
                int(change_count),
            ),
        )
        await db.commit()
    finally:
        await db.close()


async def list_source_status_reads() -> list[dict]:
    """Every source's last status read, ``warnings`` decoded."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM source_status_reads ORDER BY provider, org_ref")
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return [_row(r) for r in rows]


async def delete_source_status_read(provider: str, org_ref: int) -> None:
    """Forget a source's status reads (the source was deleted)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "DELETE FROM source_status_reads WHERE provider = ? AND org_ref = ?", (str(provider), int(org_ref))
        )
        await db.commit()
    finally:
        await db.close()
