"""Admin catalogue of immutable Ansible pins, task references and the last check of each version."""

from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager

from netcontrol.ansible_environments import encode_pins

import routes.database as _dbcore
from routes.db.scalars import fetch_required_scalar

__all__ = [
    "AnsibleEnvironmentConflict",
    "sync_builtin_ansible_environment",
    "list_ansible_environments",
    "ansible_environment_exists",
    "save_ansible_environment",
    "delete_ansible_environment",
    "start_ansible_check",
    "finish_ansible_check",
]


class AnsibleEnvironmentConflict(Exception):
    """An edit conflict or deletion blocked by tasks."""

    def __init__(self, tasks: list[str] | None = None):
        self.tasks = tasks or []


@asynccontextmanager
async def _write():
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            yield db
        await db.commit()
    finally:
        await db.close()


async def _locked(db, env_id: int, revision: int | None = None) -> dict:
    cursor = await db.execute(
        "SELECT id, version, revision FROM ansible_environments WHERE id = ? FOR UPDATE", (env_id,)
    )
    row = await cursor.fetchone()
    if not row:
        raise LookupError
    if revision is not None and revision != row["revision"]:
        raise AnsibleEnvironmentConflict
    return dict(row)


async def _version(db, env_id: int, version: int, pins: str) -> int:
    if version:
        cursor = await db.execute(
            "SELECT pins FROM ansible_environment_versions WHERE environment_id = ? AND version = ?", (env_id, version)
        )
        if await fetch_required_scalar(cursor, "environment pins") == pins:
            return version
    await db.execute(
        "INSERT INTO ansible_environment_versions (environment_id, version, pins) VALUES (?, ?, ?)",
        (env_id, version + 1, pins),
    )
    return version + 1


async def sync_builtin_ansible_environment(pins: dict) -> None:
    """An upgrade with different release pins gets a new version, once across workers."""
    async with _write() as db:
        current = await _locked(db, 0)
        version = await _version(db, 0, current["version"], encode_pins(pins))
        if version != current["version"]:
            await db.execute("UPDATE ansible_environments SET version=?, revision=revision+1 WHERE id=0", (version,))


async def ansible_environment_exists(env_id: int) -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT 1 FROM ansible_environments WHERE id=?", (env_id,))
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def list_ansible_environments() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT e.*, v.pins, v.checked_at, v.check_result,
                      ARRAY(SELECT p.name FROM playbooks p
                            WHERE p.ansible_environment_id=e.id OR
                            (e.id=0 AND p.type='ansible' AND p.ansible_environment_id IS NULL)
                            ORDER BY p.name) AS used_by
               FROM ansible_environments e JOIN ansible_environment_versions v
               ON v.environment_id=e.id AND v.version=e.version
               ORDER BY e.id<>0, lower(e.name)"""
        )
        rows = _dbcore.rows_to_list(await cursor.fetchall())
        for row in rows:
            row["pins"] = json.loads(row["pins"])
            row["check_result"] = json.loads(row["check_result"]) if row["check_result"] else None
        return rows
    finally:
        await db.close()


async def save_ansible_environment(
    name: str, description: str, pins: dict, env_id: int | None = None, revision: int | None = None
) -> tuple[int, int]:
    async with _write() as db:
        if env_id is None:
            cursor = await db.execute(
                "INSERT INTO ansible_environments (name, description, version) VALUES (?, ?, 1) RETURNING id",
                (name, description),
            )
            new_id = await fetch_required_scalar(cursor, "new Ansible environment")
            return new_id, await _version(db, new_id, 0, encode_pins(pins))
        current = await _locked(db, env_id, revision)
        version = await _version(db, env_id, current["version"], encode_pins(pins))
        await db.execute(
            "UPDATE ansible_environments SET name=?, description=?, version=?, revision=revision+1 WHERE id=?",
            (name, description, version, env_id),
        )
        return env_id, version


async def delete_ansible_environment(env_id: int, revision: int) -> None:
    async with _write() as db:
        # FOR UPDATE conflicts with an assignment's FK check, closing the
        # gap between looking up the names and deleting the parent.
        await _locked(db, env_id, revision)
        cursor = await db.execute(
            "SELECT name FROM playbooks WHERE ansible_environment_id=? OR "
            "(?=0 AND type='ansible' AND ansible_environment_id IS NULL) ORDER BY name",
            (env_id, env_id),
        )
        tasks = [row["name"] for row in await cursor.fetchall()]
        if tasks or env_id == 0:
            raise AnsibleEnvironmentConflict(tasks)
        await db.execute("DELETE FROM ansible_environments WHERE id=?", (env_id,))


async def start_ansible_check(env_id: int, revision: int) -> tuple[int, dict, str]:
    """Reserve publication, not a running state: a restart leaves the last completed check visible."""
    token = secrets.token_hex(16)
    async with _write() as db:
        current = await _locked(db, env_id, revision)
        cursor = await db.execute(
            "UPDATE ansible_environment_versions SET check_token=? WHERE environment_id=? AND version=? RETURNING pins",
            (token, env_id, current["version"]),
        )
        return current["version"], json.loads(await fetch_required_scalar(cursor, "environment pins")), token


async def finish_ansible_check(env_id: int, version: int, token: str, result: dict) -> None:
    async with _write() as db:
        current = await _locked(db, env_id)
        if current["version"] != version:
            raise AnsibleEnvironmentConflict
        cursor = await db.execute(
            "UPDATE ansible_environment_versions SET check_result=?, checked_at=datetime('now'), check_token=NULL "
            "WHERE environment_id=? AND version=? AND check_token=?",
            (json.dumps(result), env_id, version, token),
        )
        if not cursor.rowcount:
            raise AnsibleEnvironmentConflict
