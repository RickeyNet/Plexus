"""The shared first-row readers (``routes.db.scalars``)."""

from __future__ import annotations

import pytest
import routes.database as db_module
from routes.db.scalars import MissingRowError, fetch_required_scalar, fetch_scalar


async def test_fetch_scalar_reads_the_first_column():
    db = await db_module.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) AS n, 7 AS other FROM inventory_groups WHERE name = ?", ("none",))
        assert await fetch_scalar(cursor, -1) == 0
    finally:
        await db.close()


async def test_fetch_scalar_returns_the_default_without_a_row():
    db = await db_module.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT id FROM inventory_groups WHERE name = ?", ("no-such-group",))
        assert await fetch_scalar(cursor, 0) == 0
        cursor = await db.execute("SELECT id FROM inventory_groups WHERE name = ?", ("no-such-group",))
        assert await fetch_scalar(cursor) is None
    finally:
        await db.close()


async def test_fetch_required_scalar_returns_the_inserted_id():
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO inventory_groups (name, description) VALUES (?, ?) RETURNING id",
            ("scalars-group", ""),
        )
        new_id = int(await fetch_required_scalar(cursor, "group insert"))
        await db.commit()
        cursor = await db.execute("SELECT name FROM inventory_groups WHERE id = ?", (new_id,))
        assert await fetch_scalar(cursor) == "scalars-group"
    finally:
        await db.close()


async def test_fetch_required_scalar_raises_without_a_row():
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "UPDATE inventory_groups SET description = ? WHERE name = ? RETURNING id",
            ("unused", "no-such-group"),
        )
        with pytest.raises(MissingRowError, match="group update: the statement returned no row"):
            await fetch_required_scalar(cursor, "group update")
        await db.rollback()
    finally:
        await db.close()
