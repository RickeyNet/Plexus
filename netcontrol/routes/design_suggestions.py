"""Design check suggestions: the checks the network as it is read now would
mostly pass, offered for a person to accept or reject
(``/api/monitoring/design-suggestions``;
docs/superpowers/specs/2026-12-30-design-checks-design.md, "Suggestions").

What is proposed is ``netcontrol.design_suggestions`` (pure); storage is
``routes.db.design_checks``. ``GET`` works the suggestions out anew from the
stored data at every call, with no session to any device: the sets the
devices are sorted into (device roles, inventory groups), who is linked to
whom, who holds a routing neighbor with whom, which devices report a partner
and which device is the root of each VLAN. Each proposal is evaluated as the
check it would be, by the evaluation a saved check runs through, and is
offered only when at least one of its subjects agrees now. The subjects that
already differ are listed with it: where today's network disagrees with
itself.

Nothing is stored or active until someone accepts: a suggestion is not a
check, is not run on the schedule and raises no alert. ``POST /accept``
creates the checks of the keys sent, every one or none, as ordinary design
checks (switched on, with the usual defaults) that are changed and deleted
like any other. ``POST /reject`` records the keys sent; a rejected
suggestion is not offered again, whatever the network shows, until
``DELETE /rejected/{key}``. A suggestion is named by what it asks of which
devices (``suggestion_key``), so one that a saved check already asks is not
offered either.

Restarts and several users: nothing is kept between calls, so a restart
loses nothing. An acceptance is one transaction. The key is the primary key
of the decisions, so two users accepting one suggestion create one check,
and the second is told it was decided already. A key that is no longer
suggested when it is accepted or rejected (the network changed, or someone
else decided) is answered as skipped with the reason, never created blind.

Gated where the router is mounted: ``monitoring``, changes
``monitoring.write``. Object scope: a suggestion is worked out over every
device and covers devices by a filter, so a caller limited to some inventory
groups is refused on every route here (``refuse_scoped``).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from netcontrol import (
    design_links as dl,
    design_redundancy as dn,
    design_routing as dr,
    design_suggestions as ds,
)
from netcontrol.object_scope import UNRESTRICTED, refuse_scoped, scoped
from netcontrol.routes import design_checks as dcr
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.service_status import iso_z
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.design_suggestions")

router = APIRouter(prefix="/api/monitoring/design-suggestions")

# The oldest reading a suggestion is worked out from, and the one its check accepts.
MAX_AGE_HOURS = 48
# The sets of devices looked at, the largest first.
SETS_MAX = 40
# The proposals evaluated in one call; the rest are said to be left out.
EVALUATED_MAX = 60
# The differing subjects listed with one suggestion.
DIFFERS_MAX = 20
KEYS_MAX = 50

GONE = "No longer suggested: the network changed, or someone decided on it meanwhile"
DECIDED = "Someone accepted or rejected this suggestion meanwhile"
NOT_REJECTED = "This suggestion is not rejected"

# What one result of each kind is about, for the sentence that says how a suggestion stands.
_SUBJECT = {"root_in_set": "VLAN", "pair_alike": "pair"}


class KeysBody(BaseModel):
    """The suggestions accepted or rejected together, by their keys."""

    model_config = ConfigDict(extra="forbid")

    keys: list[str] = Field(min_length=1, max_length=KEYS_MAX)


# ── What the network shows now ───────────────────────────────────────────────


async def _sets(hosts: list[dict]) -> list[dict[str, Any]]:
    """The sets the devices are sorted into now: each device role and each
    inventory group that holds a device, with the selection that covers it.
    Two sets of the same devices are one (the role is kept)."""
    by_role: dict[int, int] = {}
    by_group: dict[int, int] = {}
    for host in hosts:
        for counted, value in ((by_role, host.get("role_id")), (by_group, host.get("group_id"))):
            if value is not None:
                counted[int(value)] = counted.get(int(value), 0) + 1
    roles = {int(row["id"]): str(row["name"]) for row in await db.list_device_roles()} if by_role else {}
    groups = {int(row["id"]): str(row["name"]) for row in await db.get_all_groups()} if by_group else {}
    wanted: list[tuple[int, str, str, dict[str, Any]]] = [
        (count, "role", roles[ident], {"role_id": [ident]}) for ident, count in by_role.items() if ident in roles
    ]
    wanted += [
        (count, "inventory group", groups[ident], {"groups": [ident], "include_subgroups": False})
        for ident, count in by_group.items()
        if ident in groups
    ]
    # Roles before groups, then the largest: the first of two equal sets is kept.
    wanted.sort(key=lambda item: (item[1] != "role", -item[0], item[2]))
    found: list[dict[str, Any]] = []
    seen: set[frozenset[int]] = set()
    for _count, what, label, raw in wanted:
        try:
            selection = await dcr._clean_selection(raw, "selection")
        except HTTPException:
            continue  # deleted since the devices were read
        members = frozenset(
            int(host["id"]) for host in await dcr.resolve_selection(selection, UNRESTRICTED, hosts=hosts) or []
        )
        if members and members not in seen:
            seen.add(members)
            found.append({"what": what, "label": label, "selection": selection, "hosts": sorted(members)})
    found.sort(key=lambda item: -len(item["hosts"]))
    return found[:SETS_MAX]


def _read_facts(data: dict[str, Any], stp_rows: list[dict], links: list[dict], now: datetime) -> dict[str, Any]:
    """Blocking: what the stored captures, spanning tree rows and neighbor
    tables say now, as ``design_suggestions.candidates`` reads it."""
    linked: dict[int, set[int]] = {}
    for row in links:
        source, target = row.get("source_host_id"), row.get("target_host_id")
        if source is None or target is None or int(source) == int(target):
            continue
        linked.setdefault(int(source), set()).add(int(target))
        linked.setdefault(int(target), set()).add(int(source))
    return {
        "root_owners": ds.root_owners(dn.stp_roots(stp_rows)),
        "paired": ds.paired_devices(data, now=now, max_age_hours=MAX_AGE_HOURS),
        "ties": {
            "links": linked,
            "ospf": dr.neighbors_of("ospf", data, now=now, max_age_hours=MAX_AGE_HOURS),
            "bgp": dr.neighbors_of("bgp", data, now=now, max_age_hours=MAX_AGE_HOURS),
        },
    }


async def _facts(hosts: list[dict], now: datetime) -> dict[str, Any]:
    by_id = {int(host["id"]): host for host in hosts}
    ids = sorted(by_id)
    addresses = await db.get_interface_addresses_for_hosts(ids)
    data: dict[str, Any] = {
        "hosts": by_id,
        "states": await db.get_latest_routing_state_for_hosts(ids, ["ospf", "bgp", "pair"]),
        "addresses": {
            host_id: {str(row["address"]) for row in rows if row.get("address")} for host_id, rows in addresses.items()
        },
    }
    stp_rows = await db.get_stp_roots_for_hosts(ids)
    links = await db.get_topology_links()
    return await asyncio.to_thread(_read_facts, data, stp_rows, links, now)


def _text(selection: dict[str, Any]) -> str:
    return json.dumps(selection, sort_keys=True)


def _set_names(sets: list[dict[str, Any]]) -> dict[str, str]:
    return {_text(item["selection"]): f"{item['what']} {item['label']}" for item in sets}


async def _proposed(hosts: list[dict], now: datetime) -> list[dict[str, Any]]:
    """The proposals the network shows now that nobody decided on and no
    saved check asks, each with its key and its question checked as a
    check's is. Not yet evaluated."""
    if not hosts:
        return []
    sets = await _sets(hosts)
    named = _set_names(sets)
    decided = {str(row["suggestion_key"]) for row in await db.list_design_check_suggestions()}
    asked = {
        ds.suggestion_key(check["kind"], check["params"], check["selection"], check["second_selection"])
        for check in await db.list_design_checks()
    }
    found: list[dict[str, Any]] = []
    for candidate in ds.candidates(sets, await _facts(hosts, now)):
        try:
            question = await dcr._checked_question(candidate)
        except HTTPException:
            continue  # a set deleted since it was read: nothing to suggest
        key = ds.suggestion_key(**question)
        if key in decided or key in asked:
            continue
        decided.add(key)  # the same question proposed twice is offered once
        second = question["second_selection"]
        found.append(
            {
                "key": key,
                "family": candidate["family"],
                "name": candidate["name"],
                **question,
                "devices": named.get(_text(question["selection"]), "every device"),
                "second_devices": None if second is None else named.get(_text(second), "every device"),
            }
        )
    return found


async def _standing(proposal: dict[str, Any], hosts: list[dict], now: datetime) -> dict[str, Any] | None:
    """How the proposal stands on the stored data, as the check it would be;
    None when nothing agrees now (nothing shows that the network is meant to
    be so) or it cannot be evaluated."""
    check = {**proposal, "max_age_hours": MAX_AGE_HOURS}
    try:
        outcome = await dcr._evaluate(check, hosts, now)
    except Exception:
        LOGGER.warning("design suggestions: a %s proposal could not be evaluated", proposal["kind"], exc_info=True)
        return None
    if outcome is None:
        return None
    results, _cut = outcome
    counts = {name: sum(1 for row in results if row["result"] == name) for name in (dl.PASS, dl.FAIL, dl.NOT_READ)}
    if not counts[dl.PASS]:
        return None
    differing = [row for row in results if row["result"] == dl.FAIL]
    return {
        "counts": counts,
        "consistent": not differing,
        "standing": ds.standing(
            counts, _SUBJECT.get(proposal["kind"], "link" if proposal["family"] == "links" else "device")
        ),
        # Where today's network already disagrees with what is suggested.
        "differs": [
            {"subject_key": row["subject_key"], "host_ids": row["host_ids"], "summary": row["summary"]}
            for row in differing[:DIFFERS_MAX]
        ],
        "differs_truncated": len(differing) > DIFFERS_MAX,
    }


def _fields(proposal: dict[str, Any], standing: str) -> dict[str, Any]:
    """The check an accepted suggestion becomes."""
    body = dcr.DesignCheckBody(
        name=proposal["name"],
        description=f"Suggested from the network as it was read. {standing}"[:500],
        kind=proposal["kind"],
        params=proposal["params"],
        selection=proposal["selection"],
        second_selection=proposal["second_selection"],
        max_age_hours=MAX_AGE_HOURS,
    )
    return body.model_dump()


def _question(proposal: dict[str, Any]) -> dict[str, Any]:
    return {name: proposal[name] for name in ("kind", "params", "selection", "second_selection")}


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("")
@scoped("refused")
async def list_suggestions(request: Request) -> dict:
    """The design checks the network as it is read now would mostly pass,
    each with how many of its subjects agree and which already differ.
    Stores nothing and makes nothing active."""
    await refuse_scoped(request)
    now = datetime.now(UTC)
    hosts = await db.get_all_hosts()
    proposed = await _proposed(hosts, now)
    offered: list[dict[str, Any]] = []
    for proposal in proposed[:EVALUATED_MAX]:
        standing = await _standing(proposal, hosts, now)
        if standing is not None:
            offered.append({**proposal, **standing})
    return {
        "suggestions": offered,
        "inconsistent": sum(1 for row in offered if not row["consistent"]),
        "truncated": len(proposed) > EVALUATED_MAX,
        "rejected": len(await db.list_design_check_suggestions(db.REJECTED)),
        "read_at": iso_z(now),
    }


@router.get("/rejected")
@scoped("refused")
async def list_rejected(request: Request) -> list[dict]:
    """The suggestions rejected, newest first: none of them is offered."""
    await refuse_scoped(request)
    return [
        {
            "key": row["suggestion_key"],
            "name": row["name"],
            "kind": row["kind"],
            **{name: row["question"].get(name) for name in ("params", "selection", "second_selection")},
            "rejected_by": row["decided_by"],
            "rejected_at": iso_z(row["decided_at"]),
        }
        for row in await db.list_design_check_suggestions(db.REJECTED)
    ]


async def _chosen(keys: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict], datetime]:
    """The proposals of ``keys`` that are still suggested, in the order
    sent, and the keys that are not, each with the reason."""
    now = datetime.now(UTC)
    hosts = await db.get_all_hosts()
    by_key = {row["key"]: row for row in await _proposed(hosts, now)}
    wanted = list(dict.fromkeys(str(key) for key in keys))
    chosen = [by_key[key] for key in wanted if key in by_key]
    skipped = [{"key": key, "reason": GONE} for key in wanted if key not in by_key]
    return chosen, skipped, hosts, now


@router.post("/accept")
@scoped("refused")
async def accept_suggestions(body: KeysBody, request: Request) -> dict:
    """Make design checks of the suggestions sent: every one that is still
    suggested, or none. Each becomes an ordinary check, switched on."""
    await refuse_scoped(request)
    chosen, skipped, hosts, now = await _chosen(body.keys)
    items = []
    for proposal in chosen:
        standing = await _standing(proposal, hosts, now)
        if standing is None:
            skipped.append({"key": proposal["key"], "reason": GONE})
            continue
        items.append(
            {
                "key": proposal["key"],
                "name": proposal["name"],
                "kind": proposal["kind"],
                "question": _question(proposal),
                "fields": _fields(proposal, standing["standing"]),
            }
        )
    user = _session_user(request)
    created = await db.accept_design_check_suggestions(items, user, max_checks=dcr.MAX_CHECKS)
    if created is None:
        raise HTTPException(400, f"At most {dcr.MAX_CHECKS} design checks: accept fewer suggestions, or delete a check")
    accepted = []
    for item in items:
        check_id = created.get(item["key"])
        if check_id is None:
            skipped.append({"key": item["key"], "reason": DECIDED})
            continue
        accepted.append({"key": item["key"], "check_id": check_id, "name": item["name"], "kind": item["kind"]})
        await _audit(
            "monitoring",
            "design_check.created",
            user=user,
            detail=f"id={check_id} name='{item['name']}' kind={item['kind']} suggested={item['key']}",
            correlation_id=_corr_id(request),
        )
    return {"accepted": accepted, "skipped": skipped}


@router.post("/reject")
@scoped("refused")
async def reject_suggestions(body: KeysBody, request: Request) -> dict:
    """Reject the suggestions sent: none of them is offered again until it
    is taken off the rejected list."""
    await refuse_scoped(request)
    chosen, skipped, _hosts, _now = await _chosen(body.keys)
    items = [
        {"key": row["key"], "name": row["name"], "kind": row["kind"], "question": _question(row)} for row in chosen
    ]
    user = _session_user(request)
    done = set(await db.reject_design_check_suggestions(items, user))
    skipped += [{"key": item["key"], "reason": DECIDED} for item in items if item["key"] not in done]
    rejected = [item for item in items if item["key"] in done]
    if rejected:
        await _audit(
            "monitoring",
            "design_check.suggestion_rejected",
            user=user,
            detail="; ".join(f"{item['key']} name='{item['name']}'" for item in rejected)[:1000],
            correlation_id=_corr_id(request),
        )
    return {"rejected": [{"key": item["key"], "name": item["name"]} for item in rejected], "skipped": skipped}


@router.delete("/rejected/{key}")
@scoped("refused")
async def offer_again(key: str, request: Request) -> dict:
    """Take a suggestion off the rejected list: it is offered again while
    the network still shows it."""
    await refuse_scoped(request)
    if not await db.offer_design_check_suggestion(key):
        raise HTTPException(404, NOT_REJECTED)
    await _audit(
        "monitoring",
        "design_check.suggestion_offered_again",
        user=_session_user(request),
        detail=f"key={key[:64]}",
        correlation_id=_corr_id(request),
    )
    return {"key": key, "offered": True}
