"""Diagnosis runbooks: the read-only step lists (``/api/diagnosis``;
docs/superpowers/specs/2026-12-24-diagnosis-runbooks-design.md).

- ``GET /api/diagnosis/runbooks?device_type=``: the runbooks, or those of one
  device type.
- ``GET /api/diagnosis/runbooks/{id}``: one with its steps.
- ``POST /api/diagnosis/runbooks``: a new custom runbook.
- ``PUT /api/diagnosis/runbooks/{id}``: save a new version of one.
- ``DELETE /api/diagnosis/runbooks/{id}``: delete one (its creator or an admin).

Feature ``jobs`` (changing: ``jobs.write``), gated where the router is
mounted. Built-in runbooks cannot be changed or deleted. Runbooks are shared
definitions that name no device, so object scope does not apply.

What a step may be is checked by ``netcontrol/diagnosis_runbooks.py``; a step
that is not read-only or not on an allow list is refused with the reason.
"""

from __future__ import annotations

from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol.diagnosis_runbooks import RunbookError, clean_runbook
from netcontrol.object_scope import scope_exempt
from netcontrol.routes.shared import _audit, _corr_id, request_session, require_owner_or_admin

router = APIRouter(prefix="/api/diagnosis")

RUNBOOK_NOT_FOUND = "Runbook not found"
BUILT_IN = "Built-in runbooks cannot be changed or deleted"
CHANGED = "This runbook was changed by someone else; open it again before saving"
_SHARED = "runbooks are shared definitions that name no device"


class RunbookBody(BaseModel):
    """A runbook as sent; ``clean_runbook`` checks what is in it."""

    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=1000)
    device_types: list[str] = Field(max_length=100)
    findings: dict[str, str] = Field(default_factory=dict, max_length=100)
    default_finding: str = Field(default="", max_length=100)
    steps: list[dict[str, Any]] = Field(max_length=100)


class RunbookUpdate(RunbookBody):
    """``version``: the one that was edited; refused (409) if saved since."""

    version: int | None = Field(default=None, ge=1, le=2**31 - 1)


def _checked(body: RunbookBody) -> dict:
    try:
        return clean_runbook(body.model_dump(exclude={"version"}))
    except RunbookError as exc:
        raise HTTPException(400, exc.reason) from exc


async def _runbook(runbook_id: int) -> dict:
    # An id past the column's range is an unknown id, not a database error.
    runbook = await db.get_diagnosis_runbook(runbook_id) if 0 < runbook_id < 2**31 else None
    if runbook is None:
        raise HTTPException(404, RUNBOOK_NOT_FOUND)
    return runbook


async def _custom_runbook(runbook_id: int) -> dict:
    runbook = await _runbook(runbook_id)
    if runbook["built_in"]:
        raise HTTPException(403, BUILT_IN)
    return runbook


async def _record(request: Request, action: str, runbook_id: int, version: int, name: str) -> None:
    await _audit(
        "jobs",
        f"diagnosis_runbook.{action}",
        user=(request_session(request) or {}).get("user", ""),
        detail=f"id={runbook_id} version={version} name={name}",
        correlation_id=_corr_id(request),
    )


@router.get("/runbooks")
@scope_exempt(_SHARED)
async def list_runbooks(device_type: str = Query(default="", max_length=64)) -> dict:
    runbooks = await db.list_diagnosis_runbooks()
    if device_type:
        runbooks = [r for r in runbooks if device_type in r["device_types"]]
    return {"runbooks": runbooks}


@router.get("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def get_runbook(runbook_id: int) -> dict:
    return await _runbook(runbook_id)


@router.post("/runbooks", status_code=201)
@scope_exempt(_SHARED)
async def create_runbook(body: RunbookBody, request: Request) -> dict:
    runbook = _checked(body)
    user = (request_session(request) or {}).get("user", "")
    runbook_id = await db.create_diagnosis_runbook(runbook, created_by=user)
    await _record(request, "create", runbook_id, 1, runbook["name"])
    return await _runbook(runbook_id)


@router.put("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def update_runbook(runbook_id: int, body: RunbookUpdate, request: Request) -> dict:
    await _custom_runbook(runbook_id)
    runbook = _checked(body)
    if not await db.update_diagnosis_runbook(runbook_id, runbook, version=body.version):
        await _runbook(runbook_id)  # deleted meanwhile: 404
        raise HTTPException(409, CHANGED)
    saved = await _runbook(runbook_id)
    await _record(request, "update", runbook_id, saved["version"], saved["name"])
    return saved


@router.delete("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def delete_runbook(runbook_id: int, request: Request) -> dict:
    runbook = await _custom_runbook(runbook_id)
    await require_owner_or_admin(request, runbook["created_by"])
    if not await db.delete_diagnosis_runbook(runbook_id):
        raise HTTPException(404, RUNBOOK_NOT_FOUND)
    await _record(request, "delete", runbook_id, runbook["version"], runbook["name"])
    return {"ok": True}
