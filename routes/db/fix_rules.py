"""Scoped fix definitions. Only a validated save can turn a rule on."""

from __future__ import annotations

import json
from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.jobs import target_scope_condition
from routes.db.saved_jobs import saved_job_access_condition
from routes.db.scalars import fetch_scalar

__all__ = ["list_fix_rules", "save_fix_rule", "stop_fix_rule", "missing_fix_groups"]


async def list_fix_rules(
    *,
    viewer_id: int,
    admin: bool,
    access_group_ids: Iterable[int],
    group_ids: Iterable[int] | None,
    monitoring: bool,
    rule_scope: tuple[str, tuple],
    rule_id: int | None = None,
) -> list[dict]:
    """Use the same checks for list, detail and mutations. Only the owner or
    admin sees a broken link, so they can still disable, repair or remove it."""
    where = []
    params: list = []
    if rule_id is not None:
        where.append("f.id = ?")
        params.append(rule_id)
    if not monitoring:
        where.append("f.definition_json::jsonb->'trigger'->>'kind' = 'diagnosis'")
    if not admin:
        access, args = saved_job_access_condition(viewer_id, access_group_ids)
        where.append(f"((s.id IS NULL AND f.owner_id = ?) OR {access})")
        params.extend((viewer_id, *args))
        where.append("(a.id IS NOT NULL OR src.alert_id IS NULL OR f.owner_id = ?)")
        params.append(viewer_id)
    if group_ids is not None:
        ids = tuple(group_ids)
        if not ids:
            return []
        where.append(f"f.inventory_group_id IN ({','.join('?' * len(ids))})")
        params.extend(ids)
        targets, args = target_scope_condition(ids, "1 = 1", (), "s")
        where.append(f"(s.id IS NULL OR {targets})")
        params.extend(args)
    condition, args = rule_scope
    if condition:
        where.append(f"(a.id IS NULL OR {condition})")
        params.extend(args)
    clause = " WHERE " + " AND ".join(where) if where else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT f.*, u.username AS owner_name,
                      CASE WHEN s.id IS NULL THEN 'Saved job was deleted'
                           WHEN s.version <> f.saved_job_version THEN 'Saved job changed'
                           WHEN s.playbook_id IS NULL THEN 'Saved job task was deleted'
                           WHEN f.playbook_id IS DISTINCT FROM s.playbook_id THEN 'Saved job task changed; save the rule again'
                           WHEN c.credential_id IS NULL THEN 'Saved job credential changed or was removed'
                           WHEN src.alert_id IS NOT NULL AND a.id IS NULL THEN 'Alert rule was deleted'
                           WHEN a.enabled = 0 THEN 'Alert rule is disabled'
                           WHEN src.book_id IS NOT NULL AND b.id IS NULL THEN 'Runbook was deleted'
                           WHEN b.version <> src.book_version THEN 'Runbook changed'
                           WHEN EXISTS (
                               SELECT 1 FROM jsonb_array_elements_text(f.definition_json::jsonb->'approver_group_ids') g(id)
                               WHERE NOT EXISTS (SELECT 1 FROM access_groups ag WHERE ag.id = g.id::int)
                           ) THEN 'Approver access group was deleted'
                      END AS problem
               FROM fix_rules f
               JOIN users u ON u.id = f.owner_id
               CROSS JOIN LATERAL (
                   SELECT (f.definition_json::jsonb->'trigger'->>'alert_rule_id')::int AS alert_id,
                          (f.definition_json::jsonb->'trigger'->>'runbook_id')::int AS book_id,
                          (f.definition_json::jsonb->'trigger'->>'runbook_version')::int AS book_version
               ) src
               LEFT JOIN alert_rules a ON a.id = src.alert_id
               LEFT JOIN diagnosis_runbooks b ON b.id = src.book_id
               LEFT JOIN saved_jobs s ON s.id = f.saved_job_id
               LEFT JOIN saved_job_credentials c ON c.user_id = f.owner_id AND c.saved_job_id = s.id
                                                 AND c.credential_id = f.credential_id"""
            + clause
            + " ORDER BY f.id",  # nosec B608 - fixed predicates and bound values
            tuple(params),
        )
        rows = rows_to_list(await cursor.fetchall())
        for row in rows:
            row["definition"] = json.loads(row.pop("definition_json"))
            # A temporary dependency problem blocks matching without flipping
            # the switch. Operators must still be able to turn it off.
            row["stored_enabled"] = bool(row["enabled"])
            row["enabled"] = row["stored_enabled"] and not row["problem"]
        return rows
    finally:
        await db.close()


async def missing_fix_groups(group_ids: list[int]) -> bool:
    """A missing approver group must never turn into an unrestricted policy."""
    if not group_ids:
        return False
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) FROM access_groups WHERE id = ANY(?::int[])", (group_ids,))
        return await fetch_scalar(cursor) != len(group_ids)
    finally:
        await db.close()


async def save_fix_rule(
    definition: dict,
    *,
    owner_id: int,
    credential_id: int,
    playbook_id: int,
    rule_id: int | None = None,
    revision: int | None = None,
    enable: bool = False,
) -> int | None:
    """Pin the reviewed task too: a filename relink keeps the job version.
    None means the plan or the revision changed during validation."""
    job_id, version = definition["saved_job_id"], definition["saved_job_version"]
    fields = (definition["inventory_group_id"], job_id, version, playbook_id, credential_id, json.dumps(definition))
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            locked = await db.execute(
                """SELECT s.id FROM playbooks p JOIN saved_jobs s ON s.playbook_id = p.id
                   JOIN saved_job_credentials c ON c.saved_job_id = s.id
                   WHERE s.id = ? AND s.version = ? AND s.playbook_id = ? AND c.user_id = ? AND c.credential_id = ?
                   FOR SHARE OF p, s, c""",
                (job_id, version, playbook_id, owner_id, credential_id),
            )
            if not await locked.fetchone():
                result = None
            elif rule_id is None:
                cursor = await db.execute(
                    """INSERT INTO fix_rules (owner_id, inventory_group_id, saved_job_id, saved_job_version,
                                              playbook_id, credential_id, definition_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id""",
                    (owner_id, *fields),
                )
                result = await fetch_scalar(cursor)
            else:
                cursor = await db.execute(
                    """UPDATE fix_rules SET inventory_group_id = ?, saved_job_id = ?, saved_job_version = ?,
                           playbook_id = ?, credential_id = ?, definition_json = ?, enabled = ?,
                           revision = revision + 1, updated_at = NOW()
                       WHERE id = ? AND owner_id = ? AND revision = ? RETURNING id""",
                    (*fields, int(enable), rule_id, owner_id, revision),
                )
                result = await fetch_scalar(cursor)
        await db.commit()
        return result
    finally:
        await db.close()


async def stop_fix_rule(rule_id: int, revision: int, *, delete: bool = False) -> bool:
    """Stop even if a dependency has disappeared. Never overwrite a newer edit."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM fix_rules WHERE id = ? AND revision = ?"
            if delete
            else "UPDATE fix_rules SET enabled = 0, revision = revision + 1, updated_at = NOW() WHERE id = ? AND revision = ?",
            (rule_id, revision),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()
