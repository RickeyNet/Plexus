"""
escalation_policies.py -- The API of escalation policies and on-call
rotations (``netcontrol.escalation_policies``;
docs/alert-notification-channels.md, "Escalation policies").

Reads follow the ``monitoring`` feature, so a user who edits alert rules
can pick a rule's policy and see who is on call. Creating, changing and
deleting a policy or rotation is admin-only: both name notification
channels, which only admins manage. Neither holds host or inventory group
data (scope exempt).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import netcontrol.routes.state as state
from netcontrol import escalation_policies as engine
from netcontrol.object_scope import scope_exempt
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()
admin_router = APIRouter()

POLICY_NOT_FOUND = "Escalation policy not found"
ROTATION_NOT_FOUND = "On-call rotation not found"
_NO_HOST_DATA = "escalation policies and rotations hold no host or group data"


class PolicyBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    steps: list[dict[str, Any]] | None = Field(default=None, max_length=engine.MAX_STEPS + 1)
    repeat_count: int | None = None
    repeat_after_minutes: int | None = None
    is_default: bool | None = None
    enabled: bool | None = None


class RotationBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    members: list[dict[str, Any]] | None = Field(default=None, max_length=engine.MAX_MEMBERS + 1)
    shift_hours: int | None = None
    starts_at: str | None = Field(default=None, max_length=64)


def _channel_ids() -> set[str]:
    return {str(c.id) for c in state.NOTIFICATION_CHANNELS}


async def _rotation_ids() -> set[int]:
    return {int(r["id"]) for r in await db.list_oncall_rotations()}


def _rotation_payload(row: dict, now: datetime) -> dict:
    member, handover = engine.oncall_member(row, now)
    return {
        **row,
        "oncall": member,
        "next_handover_at": handover.strftime("%Y-%m-%d %H:%M:%S") if handover else None,
    }


def _bad(exc: ValueError) -> HTTPException:
    # The checks' own messages: they name the field, never server details.
    return HTTPException(status_code=400, detail=str(exc))


# ── Reads ───────────────────────────────────────────────────────────────────


@router.get("/api/escalation-policies")
@scope_exempt(_NO_HOST_DATA)
async def list_escalation_policies():
    """Every policy (the default first) with ``rule_count``, and every
    on-call rotation with who is on call now (``oncall``) and the next
    handover (``next_handover_at``)."""
    now = datetime.now(UTC)
    return {
        "policies": await db.list_escalation_policies(),
        "rotations": [_rotation_payload(r, now) for r in await db.list_oncall_rotations()],
    }


# ── Policies ────────────────────────────────────────────────────────────────


async def _policy_fields(body: PolicyBody, existing: dict | None) -> dict:
    fields: dict[str, Any] = {}
    sent = body.model_dump(exclude_unset=True)
    try:
        if "name" in sent or existing is None:
            name = (body.name or "").strip()
            if not name:
                raise ValueError("name is required")
            fields["name"] = name
        if "description" in sent:
            fields["description"] = (body.description or "").strip()
        if "steps" in sent or existing is None:
            fields["steps"] = engine.check_steps(body.steps, _channel_ids(), await _rotation_ids())
        if "repeat_count" in sent or "repeat_after_minutes" in sent:
            base = existing or {}
            count, wait = engine.check_repeat(
                sent.get("repeat_count", base.get("repeat_count", 0)),
                sent.get("repeat_after_minutes", base.get("repeat_after_minutes", 0)),
            )
            fields["repeat_count"], fields["repeat_after_minutes"] = count, wait
    except ValueError as exc:
        raise _bad(exc) from None
    for flag in ("is_default", "enabled"):
        if flag in sent and sent[flag] is not None:
            fields[flag] = bool(sent[flag])
    return fields


@admin_router.post("/api/escalation-policies", status_code=201)
async def create_escalation_policy(body: PolicyBody, request: Request):
    fields = await _policy_fields(body, None)
    user = _session_user(request)
    policy_id = await db.create_escalation_policy(
        name=fields["name"],
        description=fields.get("description", ""),
        steps=fields["steps"],
        repeat_after_minutes=fields.get("repeat_after_minutes", 0),
        repeat_count=fields.get("repeat_count", 0),
        is_default=fields.get("is_default", False),
        enabled=fields.get("enabled", True),
        created_by=user,
    )
    await _audit(
        "monitoring",
        "escalation_policy.created",
        user=user,
        detail=f"escalation_policy_id={policy_id} name='{fields['name']}' steps={len(fields['steps'])}",
        correlation_id=_corr_id(request),
    )
    return await db.get_escalation_policy(policy_id)


@admin_router.put("/api/escalation-policies/{policy_id}")
async def update_escalation_policy(policy_id: int, body: PolicyBody, request: Request):
    existing = await db.get_escalation_policy(policy_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=POLICY_NOT_FOUND)
    fields = await _policy_fields(body, existing)
    await db.update_escalation_policy(policy_id, fields)
    await _audit(
        "monitoring",
        "escalation_policy.updated",
        user=_session_user(request),
        detail=f"escalation_policy_id={policy_id} fields={','.join(sorted(fields)) or 'none'}",
        correlation_id=_corr_id(request),
    )
    return await db.get_escalation_policy(policy_id)


@admin_router.delete("/api/escalation-policies/{policy_id}")
async def delete_escalation_policy(policy_id: int, request: Request):
    """Remove a policy; the rules that named it follow the default policy."""
    existing = await db.get_escalation_policy(policy_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=POLICY_NOT_FOUND)
    rules = await db.delete_escalation_policy(policy_id)
    await _audit(
        "monitoring",
        "escalation_policy.deleted",
        user=_session_user(request),
        detail=f"escalation_policy_id={policy_id} name='{existing['name']}' rules_reset={rules}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "rules_reset": rules}


# ── Rotations ───────────────────────────────────────────────────────────────


def _rotation_fields(body: RotationBody, existing: dict | None) -> dict:
    fields: dict[str, Any] = {}
    sent = body.model_dump(exclude_unset=True)
    try:
        if "name" in sent or existing is None:
            name = (body.name or "").strip()
            if not name:
                raise ValueError("name is required")
            fields["name"] = name
        if "description" in sent:
            fields["description"] = (body.description or "").strip()
        if "members" in sent or existing is None:
            fields["members"] = engine.check_members(body.members, _channel_ids())
        if "shift_hours" in sent or existing is None:
            fields["shift_hours"] = engine.check_int(
                body.shift_hours if body.shift_hours is not None else 168,
                "shift_hours",
                1,
                engine.MAX_SHIFT_HOURS,
            )
        if "starts_at" in sent or existing is None:
            fields["starts_at"] = (
                engine.check_starts_at(body.starts_at)
                if body.starts_at
                else datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
            )
    except ValueError as exc:
        raise _bad(exc) from None
    return fields


async def _rotation_or_404(rotation_id: int) -> dict:
    row = await db.get_oncall_rotation(rotation_id)
    if row is None:
        raise HTTPException(status_code=404, detail=ROTATION_NOT_FOUND)
    return row


@admin_router.post("/api/oncall-rotations", status_code=201)
async def create_oncall_rotation(body: RotationBody, request: Request):
    fields = _rotation_fields(body, None)
    user = _session_user(request)
    rotation_id = await db.create_oncall_rotation(
        name=fields["name"],
        description=fields.get("description", ""),
        members=fields["members"],
        shift_hours=fields["shift_hours"],
        starts_at=fields["starts_at"],
        created_by=user,
    )
    await _audit(
        "monitoring",
        "oncall_rotation.created",
        user=user,
        detail=f"oncall_rotation_id={rotation_id} name='{fields['name']}' members={len(fields['members'])}",
        correlation_id=_corr_id(request),
    )
    return _rotation_payload(await _rotation_or_404(rotation_id), datetime.now(UTC))


@admin_router.put("/api/oncall-rotations/{rotation_id}")
async def update_oncall_rotation(rotation_id: int, body: RotationBody, request: Request):
    existing = await _rotation_or_404(rotation_id)
    fields = _rotation_fields(body, existing)
    await db.update_oncall_rotation(rotation_id, fields)
    await _audit(
        "monitoring",
        "oncall_rotation.updated",
        user=_session_user(request),
        detail=f"oncall_rotation_id={rotation_id} fields={','.join(sorted(fields)) or 'none'}",
        correlation_id=_corr_id(request),
    )
    return _rotation_payload(await _rotation_or_404(rotation_id), datetime.now(UTC))


@admin_router.delete("/api/oncall-rotations/{rotation_id}")
async def delete_oncall_rotation(rotation_id: int, request: Request):
    """Remove a rotation; refused (409) while a policy step names it."""
    existing = await _rotation_or_404(rotation_id)
    used = [
        p["name"]
        for p in await db.list_escalation_policies()
        if any(int(s.get("rotation_id") or 0) == rotation_id for s in p.get("steps") or [])
    ]
    if used:
        raise HTTPException(
            status_code=409, detail="The rotation is named by escalation policy steps; change those first"
        )
    await db.delete_oncall_rotation(rotation_id)
    await _audit(
        "monitoring",
        "oncall_rotation.deleted",
        user=_session_user(request),
        detail=f"oncall_rotation_id={rotation_id} name='{existing['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}
