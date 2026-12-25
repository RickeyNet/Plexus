"""Diagnosis runbooks: ``diagnosis_runbooks`` and ``diagnosis_runbook_steps``
(``netcontrol/routes/diagnosis.py``).

A runbook and its steps are written in one transaction and read in one query,
so a reader never sees half of a save. ``version`` goes up with every save. A
built-in runbook is never changed or deleted here. Definitions are checked by
``netcontrol/diagnosis_runbooks.py`` before they are stored.
"""

from __future__ import annotations

import json

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "create_diagnosis_runbook",
    "delete_diagnosis_runbook",
    "get_diagnosis_runbook",
    "list_diagnosis_runbooks",
    "update_diagnosis_runbook",
]

_SELECT = (
    "SELECT r.id, r.name, r.description, r.device_types_json, r.findings_json, r.default_finding, "
    "r.built_in, r.version, r.created_by, r.created_at, r.updated_at, "
    "s.position, s.kind, s.label, s.params_json, s.on_pass, s.on_fail, s.on_not_read "
    "FROM diagnosis_runbooks r LEFT JOIN diagnosis_runbook_steps s ON s.runbook_id = r.id"
)
_RUNBOOK_FIELDS = ("id", "name", "description", "version", "created_by", "created_at", "updated_at", "default_finding")
_STEP_FIELDS = ("position", "kind", "label", "on_pass", "on_fail", "on_not_read")


def _assemble(rows: list[dict]) -> list[dict]:
    runbooks: dict[int, dict] = {}
    for row in rows:
        runbook = runbooks.get(row["id"])
        if runbook is None:
            runbook = runbooks[row["id"]] = {
                **{key: row[key] for key in _RUNBOOK_FIELDS},
                "device_types": json.loads(row["device_types_json"]),
                "findings": json.loads(row["findings_json"]),
                "built_in": bool(row["built_in"]),
                "steps": [],
            }
        if row["position"] is not None:
            runbook["steps"].append(
                {**{key: row[key] for key in _STEP_FIELDS}, "params": json.loads(row["params_json"])}
            )
    return list(runbooks.values())


async def _insert_steps(db, runbook_id: int, steps: list[dict]) -> None:
    for position, step in enumerate(steps, start=1):
        await db.execute(
            "INSERT INTO diagnosis_runbook_steps "
            "(runbook_id, position, kind, label, params_json, on_pass, on_fail, on_not_read) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                runbook_id,
                position,
                step["kind"],
                step["label"],
                json.dumps(step["params"]),
                step["on_pass"],
                step["on_fail"],
                step["on_not_read"],
            ),
        )


def _values(runbook: dict) -> tuple:
    return (
        runbook["name"],
        runbook["description"],
        json.dumps(runbook["device_types"]),
        json.dumps(runbook["findings"]),
        runbook["default_finding"],
    )


async def list_diagnosis_runbooks() -> list[dict]:
    """Every runbook with its steps, by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " ORDER BY LOWER(r.name), r.id, s.position")
        return _assemble(rows_to_list(await cursor.fetchall()))
    finally:
        await db.close()


async def get_diagnosis_runbook(runbook_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " WHERE r.id = ? ORDER BY s.position", (runbook_id,))
        found = _assemble(rows_to_list(await cursor.fetchall()))
        return found[0] if found else None
    finally:
        await db.close()


async def create_diagnosis_runbook(runbook: dict, *, created_by: str, built_in: bool = False) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO diagnosis_runbooks "
            "(name, description, device_types_json, findings_json, default_finding, built_in, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (*_values(runbook), int(built_in), created_by),
        )
        runbook_id = int((await cursor.fetchone())[0])
        await _insert_steps(db, runbook_id, runbook["steps"])
        await db.commit()
        return runbook_id
    finally:
        await db.close()


async def update_diagnosis_runbook(runbook_id: int, runbook: dict, *, version: int | None = None) -> bool:
    """Save a new version of a custom runbook. ``False`` when there is none,
    or ``version`` is given and is no longer the stored one."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE diagnosis_runbooks SET name = ?, description = ?, device_types_json = ?, findings_json = ?, "
            "default_finding = ?, version = version + 1, updated_at = datetime('now') "
            "WHERE id = ? AND built_in = 0 AND version = COALESCE(CAST(? AS INTEGER), version) RETURNING id",
            (*_values(runbook), runbook_id, version),
        )
        if await cursor.fetchone() is None:
            return False
        await db.execute("DELETE FROM diagnosis_runbook_steps WHERE runbook_id = ?", (runbook_id,))
        await _insert_steps(db, runbook_id, runbook["steps"])
        await db.commit()
        return True
    finally:
        await db.close()


async def delete_diagnosis_runbook(runbook_id: int) -> bool:
    """Delete a custom runbook and its steps."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM diagnosis_runbooks WHERE id = ? AND built_in = 0 RETURNING id", (runbook_id,)
        )
        deleted = await cursor.fetchone() is not None
        await db.commit()
        return deleted
    finally:
        await db.close()
