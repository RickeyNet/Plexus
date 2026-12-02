"""Manual "depends on" parents of inventory hosts and groups: the API.

A parent is one more way in to a host for the host down root cause
(``netcontrol.host_reachability``): a host whose links and parents are all
down is unreachable behind them, with no alert of its own that pages. A
group's parents apply to every host of the group that has none of its own
(a remote site behind one WAN router). Storage: ``routes.db.host_dependencies``.

One router (``router``), registered in ``app.py`` behind the ``inventory``
feature (read on GET, write on PUT), with object scope: a caller limited
to some inventory groups reads and sets the dependencies of the hosts and
groups it may read / change, may only name parents it can read, and sees
only the parents and dependants in its scope (the others are counted).
"""

from __future__ import annotations

from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from netcontrol.host_reachability import dependency_cycle
from netcontrol.object_scope import (
    readable_host_ids,
    request_scope,
    require_group,
    require_host,
    require_host_ids,
    scoped,
)
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()

# Parents one host or group may name.
MAX_PARENTS = 20


class DependencyUpdate(BaseModel):
    parent_ids: list[int] = Field(default_factory=list, max_length=MAX_PARENTS)


def _visible(rows: list[dict], readable: frozenset[int] | None) -> tuple[list[dict], int]:
    shown = [r for r in rows if readable is None or r["id"] in readable]
    return shown, len(rows) - len(shown)


async def _check_parents(request: Request, owner_label: str, parent_ids: list[int], self_id: int | None) -> list[int]:
    """The parent ids, checked: no duplicates kept, not the host itself,
    every one an existing host the caller can read."""
    wanted = sorted(set(parent_ids))
    if self_id is not None and self_id in wanted:
        raise HTTPException(400, f"{owner_label} cannot depend on itself")
    for parent_id in wanted:
        if not await db.get_host(parent_id):
            raise HTTPException(400, f"Parent host {parent_id} does not exist")
    await require_host_ids(request, wanted, not_found="A parent host does not exist")
    return wanted


async def _refuse_cycle(parents: dict[int, set[int]]) -> None:
    cycle = dependency_cycle(parents)
    if not cycle:
        return
    names = []
    for host_id in cycle:
        host = await db.get_host(host_id)
        names.append(str((host or {}).get("hostname") or f"host {host_id}"))
    raise HTTPException(400, "This would make a dependency cycle: " + " -> ".join(names))


async def _host_payload(request: Request, host: dict) -> dict[str, Any]:
    readable = await readable_host_ids(request)
    host_id = int(host["id"])
    own, own_hidden = _visible(await db.get_host_dependency_parents(host_id), readable)
    group_parents: list[dict] = []
    group_hidden = 0
    if host.get("group_id") is not None:
        rows = [r for r in await db.get_group_dependency_parents(int(host["group_id"])) if r["id"] != host_id]
        group_parents, group_hidden = _visible(rows, readable)
    children = await db.get_host_dependency_children(host_id)
    dependants, dependants_hidden = _visible(children["hosts"], readable)
    scope = await request_scope(request)
    groups = [g for g in children["groups"] if scope.unrestricted or g["id"] in scope.read_groups]
    has_own = bool(own) or bool(own_hidden)
    return {
        "host_id": host_id,
        "parents": own,
        "hidden_parents": own_hidden,
        "group_parents": group_parents,
        "hidden_group_parents": group_hidden,
        # Which parents the root cause uses: the host's own, else its group's.
        "effective": "host" if has_own else ("group" if group_parents or group_hidden else ""),
        "dependants": dependants,
        "hidden_dependants": dependants_hidden,
        "dependant_groups": groups,
        "hidden_dependant_groups": len(children["groups"]) - len(groups),
    }


@router.get("/api/hosts/{host_id}/dependencies")
@scoped("host")
async def get_host_dependencies(host_id: int, request: Request) -> dict:
    """What the host depends on (its own parents and its group's) and what
    depends on it."""
    host = await require_host(request, host_id)
    return await _host_payload(request, host)


@router.put("/api/hosts/{host_id}/dependencies")
@scoped("host")
async def set_host_dependencies(host_id: int, body: DependencyUpdate, request: Request) -> dict:
    """Replace the hosts this host depends on (``[]``: none; it then uses
    its group's). 400 for itself, an unknown host or a cycle."""
    host = await require_host(request, host_id, write=True)
    wanted = await _check_parents(request, "A host", body.parent_ids, host_id)
    # Parents the caller cannot see stay: it can only change what it sees.
    readable = await readable_host_ids(request)
    if readable is not None:
        kept = [r["id"] for r in await db.get_host_dependency_parents(host_id) if r["id"] not in readable]
        wanted = sorted({*wanted, *kept})
    await _refuse_cycle(await db.get_effective_host_parents(host_overrides={host_id: wanted}))
    await db.set_host_dependencies(host_id, wanted)
    await _audit(
        "inventory",
        "host.dependencies",
        user=_session_user(request),
        detail=f"host_id={host_id} parents={','.join(map(str, wanted)) or '-'}",
        correlation_id=_corr_id(request),
    )
    return await _host_payload(request, host)


@router.get("/api/inventory/{group_id}/dependencies")
@scoped("group")
async def get_group_dependencies(group_id: int, request: Request) -> dict:
    """The hosts every host of the group depends on (unless it names its own)."""
    await require_group(request, group_id)
    parents, hidden = _visible(await db.get_group_dependency_parents(group_id), await readable_host_ids(request))
    return {"group_id": group_id, "parents": parents, "hidden_parents": hidden}


@router.put("/api/inventory/{group_id}/dependencies")
@scoped("group")
async def set_group_dependencies(group_id: int, body: DependencyUpdate, request: Request) -> dict:
    """Replace the hosts every host of the group depends on. A parent in
    the group itself does not depend on itself. 400 for an unknown host or
    a cycle."""
    await require_group(request, group_id, write=True)
    wanted = await _check_parents(request, "A group", body.parent_ids, None)
    readable = await readable_host_ids(request)
    if readable is not None:
        kept = [r["id"] for r in await db.get_group_dependency_parents(group_id) if r["id"] not in readable]
        wanted = sorted({*wanted, *kept})
    await _refuse_cycle(await db.get_effective_host_parents(group_overrides={group_id: wanted}))
    await db.set_group_dependencies(group_id, wanted)
    await _audit(
        "inventory",
        "group.dependencies",
        user=_session_user(request),
        detail=f"group_id={group_id} parents={','.join(map(str, wanted)) or '-'}",
        correlation_id=_corr_id(request),
    )
    parents, hidden = _visible(await db.get_group_dependency_parents(group_id), readable)
    return {"group_id": group_id, "parents": parents, "hidden_parents": hidden}
