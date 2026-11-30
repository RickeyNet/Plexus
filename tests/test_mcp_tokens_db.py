"""MCP access tokens: the ``mcp_tokens`` table functions (``routes.db.mcp_tokens``)."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db


async def _owner(username: str = "ai-reader") -> int:
    return await db.create_user(username, "hash", "salt", role="user")


async def _token(owner: int, name: str = "report-bot", token_hash: str = "a" * 64) -> int:
    return await db.create_mcp_token(
        name=name,
        token_hash=token_hash,
        token_prefix="plx_mcp_abcd",
        owner_user_id=owner,
        categories=["inventory", "configs"],
        expires_at="",
        created_by="admin",
    )


async def test_create_and_lookup_by_hash():
    owner = await _owner()
    token_id = await _token(owner)
    row = await db.get_mcp_token_by_hash("a" * 64)
    assert row and row["id"] == token_id
    assert row["categories"] == ["inventory", "configs"]
    assert row["owner_user_id"] == owner
    assert row["revoked_at"] == "" and row["call_count"] == 0
    assert (await db.get_mcp_token(token_id))["name"] == "report-bot"
    assert await db.get_mcp_token_by_hash("b" * 64) is None


async def test_list_omits_hash():
    owner = await _owner()
    await _token(owner)
    rows = await db.list_mcp_tokens()
    assert len(rows) == 1
    assert "token_hash" not in rows[0]
    assert rows[0]["owner_username"] == "ai-reader"
    assert rows[0]["categories"] == ["inventory", "configs"]


async def test_duplicate_name_rejected():
    owner = await _owner()
    await _token(owner)
    with pytest.raises(ValueError):
        await _token(owner, token_hash="c" * 64)


async def test_revoke_sets_revoked_at_once():
    owner = await _owner()
    token_id = await _token(owner)
    assert await db.revoke_mcp_token(token_id) is True
    assert await db.revoke_mcp_token(token_id) is False
    assert await db.revoke_mcp_token(token_id + 100) is False
    rows = await db.list_mcp_tokens()
    assert len(rows) == 1 and rows[0]["revoked_at"] != ""


async def test_set_expiry_changes_an_active_token_only():
    owner = await _owner()
    token_id = await _token(owner)
    assert await db.set_mcp_token_expiry(token_id, "2026-12-31") is True
    assert (await db.get_mcp_token(token_id))["expires_at"] == "2026-12-31"

    revoked = await _token(owner, name="old-bot", token_hash="d" * 64)
    await db.revoke_mcp_token(revoked)
    assert await db.set_mcp_token_expiry(revoked, "2026-12-31") is False
    assert (await db.get_mcp_token(revoked))["expires_at"] == ""
    assert await db.set_mcp_token_expiry(token_id + 100, "2026-12-31") is False


async def test_touch_increments():
    owner = await _owner()
    token_id = await _token(owner)
    await db.touch_mcp_token(token_id)
    await db.touch_mcp_token(token_id)
    row = await db.get_mcp_token(token_id)
    assert row["call_count"] == 2
    assert row["last_used_at"] != ""


async def test_migration_0148_dates_the_active_tokens_without_an_expiry():
    migration = importlib.import_module("routes.migrations.0148_expire_old_mcp_tokens")
    owner = await _owner()
    old = await _token(owner, name="old-bot", token_hash="e" * 64)
    revoked = await _token(owner, name="revoked-bot", token_hash="f" * 64)
    await db.revoke_mcp_token(revoked)
    dated = await _token(owner, name="dated-bot", token_hash="0" * 64)
    await db.set_mcp_token_expiry(dated, "2026-12-31")

    before = (datetime.now(UTC).date() + timedelta(days=90)).isoformat()
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # re-running is a no-op
    finally:
        await conn.close()
    after = (datetime.now(UTC).date() + timedelta(days=90)).isoformat()
    assert migration.VERSION == 148

    # Two dates only when the test runs across midnight UTC.
    assert (await db.get_mcp_token(old))["expires_at"] in {before, after}
    assert (await db.get_mcp_token(revoked))["expires_at"] == ""
    assert (await db.get_mcp_token(dated))["expires_at"] == "2026-12-31"
