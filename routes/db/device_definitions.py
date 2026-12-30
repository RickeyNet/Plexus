"""Administrator definitions: serialise the type/alias check with the write."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = ["get_device_definitions", "get_device_definition_body", "change_device_definition"]

_SELECT = "SELECT * FROM device_definitions ORDER BY id"


async def get_device_definitions() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        return rows_to_list(await (await db.execute(_SELECT)).fetchall())
    finally:
        await db.close()


async def get_device_definition_body(key: str) -> str | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT body FROM device_definitions WHERE def_key = ?", (key,))
        row = await cursor.fetchone()
        return row[0] if row else None
    finally:
        await db.close()


async def change_device_definition(
    key: str, user: str, prepare: Callable[[dict | None, list[dict]], dict | None]
) -> None:
    """Validate against the latest catalogue, then insert, update or delete
    (prepare returns None). The lock is transaction-local, never held while
    editing a draft or contacting a device."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            await db.execute("SELECT pg_advisory_xact_lock(?)", (0x44454653,))
            rows = rows_to_list(await (await db.execute(_SELECT)).fetchall())
            old = next((r for r in rows if r["def_key"] == key), None)
            row = await asyncio.to_thread(prepare, old, rows)
            now = datetime.now(UTC)
            if old:
                now = max(now, datetime.fromisoformat(old["updated_at"]) + timedelta(microseconds=1))
            stamp = now.isoformat(timespec="microseconds")
            if row is None:
                await db.execute("DELETE FROM device_definitions WHERE def_key = ?", (key,))
            else:
                values = (
                    row["title"],
                    row["device_type"],
                    row["schema"],
                    row["revision"],
                    row["body"],
                    int(row["enabled"]),
                    user,
                    stamp,
                    key,
                )
                if old:
                    await db.execute(
                        "UPDATE device_definitions SET title=?, device_type=?, schema=?, revision=?, body=?, "
                        "enabled=?, updated_by=?, updated_at=? WHERE def_key=?",
                        values,
                    )
                else:
                    await db.execute(
                        "INSERT INTO device_definitions (title, device_type, schema, revision, body, enabled, "
                        "updated_by, updated_at, def_key, based_on_revision, created_by, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                        (*values, row["based_on_revision"], user, stamp),
                    )
        await db.commit()
    finally:
        await db.close()
