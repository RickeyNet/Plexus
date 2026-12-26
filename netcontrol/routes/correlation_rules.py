"""
correlation_rules.py -- The API of the user's alert correlation rules
(``netcontrol.correlation_rules``; docs/monitoring.md, "Correlation rules").

Object scope: a rule holds alert names and a title, no host or inventory
group, and applies to every device. So every reader of ``monitoring`` sees
the rules, and only an unrestricted caller writes or tests one (a test names
the devices whose alerts it would group).
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from netcontrol import correlation_rules as engine, host_reachability
from netcontrol.object_scope import refuse_scoped, scope_exempt, scoped
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()

RULES = "/api/monitoring/correlation-rules"
_NOT_FOUND = "Correlation rule not found"
_DB_INT_MAX = 2**31 - 1
# A test reads this many days, the newest alerts first, and answers with at
# most so many incidents and alerts of each (the counts are of all).
TEST_DAYS = 7
TEST_ALERTS_MAX = 5000
_TEST_GROUPS_MAX = 100
_TEST_GROUP_ALERTS_MAX = 100


class CorrelationRuleBody(BaseModel):
    # An unknown field is refused: a misspelt one would be silently ignored.
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=1000)
    alert_a: str = Field(max_length=100)
    alert_b: str = Field(max_length=100)
    relation: Literal["same_device", "linked_devices", "same_site"]
    window_minutes: int = Field(default=5, ge=1, le=engine.MAX_WINDOW_MINUTES)


class CorrelationRuleEnabled(BaseModel):
    enabled: bool


def _fields(body: CorrelationRuleBody) -> dict[str, Any]:
    try:
        return engine.clean_rule(body.model_dump())
    except ValueError as exc:  # its messages name the field only
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _out(rule: dict) -> dict:
    return {**rule, "enabled": bool(rule["enabled"])}


def _known(rule_id: int) -> int:
    if not 0 < rule_id <= _DB_INT_MAX:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return rule_id


async def _written(request: Request, action: str, rule: dict | None) -> dict:
    """The audited answer of a write; 404 when the rule is gone."""
    if rule is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    await _audit(
        "monitoring",
        f"correlation_rule.{action}",
        user=_session_user(request),
        detail=(
            f"rule {rule['id']}: {rule['alert_a']} and {rule['alert_b']}, "
            f"{rule['relation']}, {rule['window_minutes']} min"
        ),
        correlation_id=_corr_id(request),
    )
    return _out(rule)


@router.get(RULES)
@scope_exempt("correlation rules hold alert names and a title, no host or inventory group data")
async def list_correlation_rules_api():
    """Every rule, oldest first: the order they are tried in."""
    return {"rules": [_out(rule) for rule in await db.list_correlation_rules()]}


@router.post(RULES, status_code=201)
@scoped("refused")
async def create_correlation_rule_api(body: CorrelationRuleBody, request: Request):
    """Add a rule, turned on. It groups alerts raised from now on."""
    await refuse_scoped(request)
    fields = _fields(body)
    if len(await db.list_correlation_rules()) >= engine.MAX_RULES:
        raise HTTPException(status_code=400, detail=f"There can be at most {engine.MAX_RULES} correlation rules")
    rule = await db.create_correlation_rule(created_by=_session_user(request), **fields)
    return {"rule": await _written(request, "created", rule)}


@router.post(f"{RULES}/test")
@scoped("refused")
async def test_correlation_rule_api(body: CorrelationRuleBody, request: Request):
    """Play a rule over the alerts of the last ``TEST_DAYS`` days and say
    which it would have grouped into which incidents. Saves and changes
    nothing. ``truncated``: only the newest ``TEST_ALERTS_MAX`` alerts were
    read."""
    await refuse_scoped(request)
    rule = _fields(body)
    names = sorted({rule["alert_a"].lower(), rule["alert_b"].lower()})
    alerts = await db.list_correlation_rule_alerts(names, days=TEST_DAYS, limit=TEST_ALERTS_MAX + 1)
    truncated = len(alerts) > TEST_ALERTS_MAX
    pairs = (
        await db.get_topology_host_pairs(host_reachability.LINK_PROTOCOLS)
        if rule["relation"] == "linked_devices"
        else []
    )
    found = await asyncio.to_thread(
        engine.replay, rule, alerts[:TEST_ALERTS_MAX], host_reachability.neighbor_map(pairs)
    )
    groups = [
        {
            "title": rule["title"],
            **group,
            "alert_count": len(group["alerts"]),
            "alerts": group["alerts"][:_TEST_GROUP_ALERTS_MAX],
        }
        for group in found["groups"][:_TEST_GROUPS_MAX]
    ]
    return {
        **found,
        "days": TEST_DAYS,
        "truncated": truncated,
        "group_count": len(found["groups"]),
        "groups": groups,
    }


@router.put(f"{RULES}/{{rule_id}}")
@scoped("refused")
async def update_correlation_rule_api(rule_id: int, body: CorrelationRuleBody, request: Request):
    """Replace what a rule says; it stays on or off. Incidents it already
    made keep their alerts and title."""
    await refuse_scoped(request)
    rule = await db.update_correlation_rule(_known(rule_id), **_fields(body))
    return {"rule": await _written(request, "updated", rule)}


@router.post(f"{RULES}/{{rule_id}}/enabled")
@scoped("refused")
async def enable_correlation_rule_api(rule_id: int, body: CorrelationRuleEnabled, request: Request):
    """Turn a rule on or off. Off, it groups nothing."""
    await refuse_scoped(request)
    rule = await db.set_correlation_rule_enabled(_known(rule_id), body.enabled)
    return {"rule": await _written(request, "enabled" if body.enabled else "disabled", rule)}


@router.delete(f"{RULES}/{{rule_id}}")
@scoped("refused")
async def delete_correlation_rule_api(rule_id: int, request: Request):
    """Delete a rule. Incidents it made keep their alerts and title."""
    await refuse_scoped(request)
    await _written(request, "deleted", await db.delete_correlation_rule(_known(rule_id)))
    return {"ok": True}
