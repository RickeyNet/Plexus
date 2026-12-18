"""Saved map views of the topology page.

``GET|POST /api/topology/views``, ``DELETE /api/topology/views/{id}``: the
signed-in user's named views of the map (group, layout, overlays). Each user
sees and changes only their own, so a user with read-only topology access may
keep them too: the router is mounted with ``require_feature("topology")``, not
the write check. The shared node layout (``/api/topology/positions``) stays the
default under every view and is never touched here. A view holds no device
data, so there is no object scope; the map drops a group the account cannot see
when a view is opened.
"""

from __future__ import annotations

import re
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from netcontrol.object_scope import scope_exempt
from netcontrol.routes.shared import _session_user_id

router = APIRouter()

SAVED_VIEW_OVERLAYS = ("util", "stp", "status")


class SavedViewRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    state: dict = Field(default_factory=dict)


def _clean_view_state(state: dict) -> dict:
    """The known fields of a saved view: ``group`` (whole number text),
    ``layout`` (a short name; the map ignores an unknown one) and ``overlay``
    (a list of known names)."""
    cleaned: dict[str, Any] = {}
    group = str(state.get("group") or "").strip()
    if group:
        if not re.fullmatch(r"[1-9]\d{0,9}", group):
            raise HTTPException(status_code=400, detail="The group is not valid")
        cleaned["group"] = group
    layout = str(state.get("layout") or "").strip()
    if layout:
        cleaned["layout"] = layout[:30]
    overlay = state.get("overlay")
    if isinstance(overlay, list):
        cleaned["overlay"] = [o for o in SAVED_VIEW_OVERLAYS if o in overlay]
    return cleaned


@router.get("/api/topology/views")
@scope_exempt("a user's own saved map views; no device data")
async def list_topology_views(request: Request):
    return await db.list_topology_saved_views(_session_user_id(request))


@router.post("/api/topology/views")
@scope_exempt("a user's own saved map views; no device data")
async def save_topology_view(payload: SavedViewRequest, request: Request):
    """Save the map's view under a name; a view of the same name is replaced."""
    user_id = _session_user_id(request)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name the view")
    view_id = await db.save_topology_saved_view(user_id, name, _clean_view_state(payload.state))
    if view_id is None:
        raise HTTPException(
            status_code=400,
            detail=f"You can keep {db.TOPOLOGY_SAVED_VIEWS_MAX} saved views; delete one first",
        )
    return {"id": view_id, "name": name}


@router.delete("/api/topology/views/{view_id}")
@scope_exempt("a user's own saved map views; no device data")
async def delete_topology_view(view_id: int, request: Request):
    if not await db.delete_topology_saved_view(_session_user_id(request), view_id):
        raise HTTPException(status_code=404, detail="Saved view not found")
    return {"ok": True}
