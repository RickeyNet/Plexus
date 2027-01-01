"""Playbooks persistence helpers.

Split out of routes/database.py; star re-exported there so the
``routes.database`` facade keeps its full public surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    row_to_dict,
    rows_to_list,
)
from routes.db.git_sources import git_source_name_sql

__all__ = [
    "get_all_playbooks",
    "get_playbook",
    "create_playbook",
    "sync_playbook_filename",
    "update_playbook",
    "delete_playbook",
    "get_all_templates",
    "get_template",
    "create_template",
    "update_template",
    "get_template_variants",
    "get_template_digest",
    "template_text_digest",
    "resolve_template_for_device_type",
    "resolve_variant_in_memory",
    "delete_template",
    "seed_builtin_templates",
]

# ═════════════════════════════════════════════════════════════════════════════
# Playbooks
# ═════════════════════════════════════════════════════════════════════════════


async def get_all_playbooks() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"""
            SELECT p.*,
                   (SELECT j.status FROM jobs j WHERE j.playbook_id = p.id
                    ORDER BY j.id DESC LIMIT 1) AS last_status,
                   (SELECT j.started_at FROM jobs j WHERE j.playbook_id = p.id
                    ORDER BY j.id DESC LIMIT 1) AS last_run,
                   {git_source_name_sql("p")}
            FROM playbooks p ORDER BY p.name
        """)  # nosec B608 - fixed alias
        rows = rows_to_list(await cursor.fetchall())
        for r in rows:
            _decode_playbook_json(r)
        return rows
    finally:
        await db.close()


def _json_or(raw: object, fallback: list | dict) -> list | dict:
    if not raw:
        return fallback
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _decode_playbook_json(row: dict) -> None:
    """Decode the JSON text columns of a playbook row in place."""
    row["tags"] = json.loads(row.get("tags") or "[]")
    row["input_schema"] = _json_or(row.get("input_schema"), [])
    row["permissions"] = _json_or(row.get("permissions"), {})
    row["approval_required"] = bool(row.get("approval_required"))
    if row.get("type") == "ansible" and row.get("ansible_environment_id") is None:
        row["ansible_environment_id"] = 0


async def get_playbook(playbook_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT playbooks.*, {git_source_name_sql('playbooks')} FROM playbooks WHERE id = ?",  # nosec B608 - fixed table
            (playbook_id,),
        )
        row = row_to_dict(await cursor.fetchone())
        if row:
            _decode_playbook_json(row)
        return row
    finally:
        await db.close()


async def create_playbook(
    name: str,
    filename: str,
    description: str = "",
    tags: list[str] | None = None,
    content: str = "",
    type: str = "python",
    input_schema: list[dict] | None = None,
    permissions: dict | None = None,
    approval_required: bool = False,
    updated_by: str | None = None,
    ansible_environment_id: int | None = None,
) -> int:
    """Store a new playbook. ``updated_by``: the username that saved it (the
    API token's reserved name for a token caller); ``None`` for a playbook
    the server adds itself."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO playbooks (name, filename, description, tags, content, type, input_schema, permissions,"
            " approval_required, updated_by, ansible_environment_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                filename,
                description,
                json.dumps(tags or []),
                content,
                type,
                json.dumps(input_schema or []),
                json.dumps(permissions or {}),
                1 if approval_required else 0,
                updated_by,
                (ansible_environment_id or 0) if type == "ansible" else None,
            ),
        )
        await db.commit()
        return cursor.lastrowid
    except Exception as e:
        await db.rollback()
        # If it's a unique constraint error, re-raise it
        if _is_unique_violation(e):
            raise
        raise
    finally:
        await db.close()


async def sync_playbook_filename(name: str, filename: str):
    """Update the filename for an existing playbook by name."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE playbooks SET filename = ?, updated_at = NOW()::text WHERE name = ?",
            (filename, name),
        )
        await db.commit()
    finally:
        await db.close()


async def update_playbook(
    playbook_id: int,
    name: str = None,
    filename: str = None,
    description: str = None,
    tags: list[str] | None = None,
    content: str = None,
    type: str = None,
    input_schema: list[dict] | None = None,
    permissions: dict | None = None,
    approval_required: bool | None = None,
    updated_by: str | None = None,
    ansible_environment_id: int | None = None,
):
    """Update playbook fields. None values are not updated. ``updated_by``:
    the username that saved the change (see ``create_playbook``)."""
    db = await _dbcore.get_db()
    try:
        updates = []
        params = []

        if name is not None:
            updates.append("name = ?")
            params.append(name)
        if filename is not None:
            updates.append("filename = ?")
            params.append(filename)
        if description is not None:
            updates.append("description = ?")
            params.append(description)
        if tags is not None:
            updates.append("tags = ?")
            params.append(json.dumps(tags))
        if content is not None:
            updates.append("content = ?")
            params.append(content)
        if type is not None:
            updates.append("type = ?")
            params.append(type)
        if type == "python":
            updates.append("ansible_environment_id = NULL")
        elif ansible_environment_id is not None:
            updates.append("ansible_environment_id = ?")
            params.append(ansible_environment_id)
        if input_schema is not None:
            updates.append("input_schema = ?")
            params.append(json.dumps(input_schema))
        if permissions is not None:
            updates.append("permissions = ?")
            params.append(json.dumps(permissions))
        if approval_required is not None:
            updates.append("approval_required = ?")
            params.append(1 if approval_required else 0)
        if updated_by is not None:
            updates.append("updated_by = ?")
            params.append(updated_by)

        if updates:
            updates.append("updated_at = NOW()::text")
            sql, sql_params = _safe_dynamic_update("playbooks", updates, params, "id = ?", playbook_id)
            await db.execute(sql, sql_params)
            await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_playbook(playbook_id: int):
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM playbooks WHERE id = ?", (playbook_id,))
        await db.commit()
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Templates
# ═════════════════════════════════════════════════════════════════════════════


async def get_all_templates() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT templates.*, {git_source_name_sql('templates')} FROM templates ORDER BY name"  # nosec B608 - fixed table
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_template(template_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT templates.*, {git_source_name_sql('templates')} FROM templates WHERE id = ?",  # nosec B608 - fixed table
            (template_id,),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def create_template(
    name: str, content: str, description: str = "", device_type: str = "", *, updated_by: str | None = None
) -> int:
    """Store a template row. ``updated_by``: the username that saved it (the
    API token's reserved name for a token caller); ``None`` for a template
    the server adds itself."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO templates (name, device_type, content, description, updated_by) VALUES (?,?,?,?,?)",
            (name, device_type, content, description, updated_by),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


async def update_template(
    template_id: int,
    name: str,
    content: str,
    description: str = "",
    device_type: str = "",
    *,
    updated_by: str | None = None,
):
    """Replace a template row. ``updated_by``: as for ``create_template``;
    ``None`` keeps the recorded saver."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """UPDATE templates SET name=?, device_type=?, content=?,
               description=?, updated_by=COALESCE(?, updated_by),
               updated_at=datetime('now') WHERE id=?""",
            (name, device_type, content, description, updated_by, template_id),
        )
        await db.commit()
    finally:
        await db.close()


async def get_template_variants(name: str) -> list[dict]:
    """Return every template row sharing ``name`` (all device_type variants).

    Used by the job pre-launch validation path so a secret referenced
    only by a vendor-specific variant is still caught before the job is
    queued, not mid-run.
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM templates WHERE name = ? ORDER BY device_type", (name,))
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


def template_text_digest(base: dict, variants: list[dict]) -> str:
    """SHA-256 (hex) of the text a job of the template ``base`` pushes: its
    own body and the body of every row sharing its name (``variants`` from
    :func:`get_template_variants`), from which the queue picks one per
    device type (``resolve_variant_in_memory``). A job stores it when it is
    created; the queue refuses the job when it no longer matches."""
    bodies = sorted([str(v.get("device_type") or ""), str(v.get("content") or "")] for v in variants)
    payload = {
        "selected": [str(base.get("device_type") or ""), str(base.get("content") or "")],
        "variants": bodies,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


async def get_template_digest(template_id: int | None) -> str | None:
    """``template_text_digest`` of a stored template; ``None`` when there is
    no template id or no such template."""
    if not template_id:
        return None
    base = await get_template(template_id)
    if base is None:
        return None
    return template_text_digest(base, await get_template_variants(base["name"]))


async def resolve_template_for_device_type(template_id: int, device_type: str) -> dict | None:
    """Resolve the right template body for a host's device_type.

    Phase 12 lets one logical template (keyed by ``name``) carry
    vendor-specific command bodies (keyed by ``device_type``).  A job
    binds a single ``template_id``; at run time each host needs the
    variant matching *its* platform.

    Resolution order, given the job's selected template:

      1. the ``(name, device_type)`` row whose device_type exactly
         matches this host - the vendor-specific body, or
      2. the ``(name, '')`` generic row - the default body, or
      3. the originally-selected row itself (covers the case where the
         operator picked a vendor-specific template directly and there
         is no generic sibling).

    Returns ``None`` only if ``template_id`` doesn't exist at all, so
    the caller can surface a clean "template not found" error.
    """
    base = await get_template(template_id)
    if base is None:
        return None
    name = base["name"]
    db = await _dbcore.get_db()
    try:
        # Exact vendor match wins.
        cursor = await db.execute(
            "SELECT * FROM templates WHERE name = ? AND device_type = ?",
            (name, device_type or ""),
        )
        row = row_to_dict(await cursor.fetchone())
        if row is not None:
            return row
        # Fall back to the generic ('' device_type) sibling.
        cursor = await db.execute(
            "SELECT * FROM templates WHERE name = ? AND device_type = ''",
            (name,),
        )
        row = row_to_dict(await cursor.fetchone())
        if row is not None:
            return row
    finally:
        await db.close()
    # No generic sibling and no vendor match - the operator picked a
    # vendor-specific template directly; use it as-is.
    return base


def resolve_variant_in_memory(base: dict, variants: list[dict], device_type: str) -> dict:
    """Pure, no-I/O twin of ``resolve_template_for_device_type``'s rule.

    Given the already-fetched selected row (``base``) and every row
    sharing its ``name`` (``variants`` from :func:`get_template_variants`),
    pick the body for ``device_type`` using the identical order:

      1. exact ``(name, device_type)`` vendor row, else
      2. the ``(name, '')`` generic sibling, else
      3. the originally-selected row itself.

    The job-launch path resolves many device_types against one template;
    doing it in memory off two queries (``get_template`` +
    ``get_template_variants``) avoids the ~3 database round-trips
    per device_type that calling ``resolve_template_for_device_type`` in
    a loop would otherwise open on the queued→running critical path.
    """
    want = device_type or ""
    exact = next((r for r in variants if (r["device_type"] or "") == want), None)
    if exact is not None:
        return exact
    generic = next((r for r in variants if (r["device_type"] or "") == ""), None)
    if generic is not None:
        return generic
    return base


async def delete_template(template_id: int):
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM templates WHERE id = ?", (template_id,))
        await db.commit()
    finally:
        await db.close()


# auth_settings key holding {"keys": [builtin_template_key, ...]} - every
# built-in template this install has already seeded.
BUILTIN_TEMPLATES_SETTING = "templates.builtin_seeded"


async def seed_builtin_templates() -> int:
    """Insert the config templates that ship with Plexus, once each.

    Called at startup.  Each built-in (see ``routes.builtin_templates``)
    is created the first time it is seen and its key is then recorded in
    ``auth_settings``, so the rows become ordinary user-owned templates:
    an edit, rename or delete by the user is never undone on restart.
    Built-ins added by a later release are still seeded, because only
    keys absent from the recorded list are considered.  A user-created
    row that already occupies a built-in's ``(name, device_type)`` is
    left untouched and recorded as seeded.  Returns the number created.
    """
    from routes.builtin_templates import BUILTIN_TEMPLATES, builtin_template_key

    recorded = await _dbcore.get_auth_setting(BUILTIN_TEMPLATES_SETTING) or {}
    seeded: set[str] = set(recorded.get("keys", []))
    created = 0
    changed = False
    for tpl in BUILTIN_TEMPLATES:
        key = builtin_template_key(tpl["name"], tpl["device_type"])
        if key in seeded:
            continue
        try:
            await create_template(tpl["name"], tpl["content"], tpl["description"], tpl["device_type"])
            created += 1
        except Exception as exc:
            if not _is_unique_violation(exc):
                raise
        seeded.add(key)
        changed = True
    if changed:
        await _dbcore.set_auth_setting(BUILTIN_TEMPLATES_SETTING, {"keys": sorted(seeded)})
    return created
