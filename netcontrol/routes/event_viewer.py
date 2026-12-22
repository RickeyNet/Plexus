"""Event viewer extras of Monitoring > Events (received syslog messages and
SNMP traps, ``trap_syslog_events``).

* ``GET /api/metrics/event-volume``: how many events match the viewer's
  filters per hour or day and severity, and the senders with the most, for
  its volume chart. Same filters and object scope as ``GET
  /api/metrics/events`` (``metrics_engine.event_filters``).
* ``GET|POST /api/metrics/event-searches``, ``DELETE
  /api/metrics/event-searches/{id}``: the signed-in user's saved searches
  (named filter sets). Each user sees and changes only their own, so a user
  with read-only monitoring access may keep them too: the router is mounted
  with ``require_feature("monitoring")``, not the write check.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol.object_scope import group_filter, scope_exempt, scoped
from netcontrol.routes.metrics_engine import event_filters, event_retention_days
from netcontrol.routes.shared import _session_user_id

router = APIRouter()

# Above this window the volume is counted per day, else per hour.
HOURLY_VOLUME_MAX = timedelta(days=3)

# The filters a saved search keeps: name -> longest text.
SAVED_FILTER_KEYS: dict[str, int] = {
    "type": 20,
    "severity": 20,
    "q": 200,
    "range": 10,
    "since": 40,
    "until": 40,
    "host_id": 12,
}


@router.get("/api/metrics/event-volume")
@scoped("list")
async def event_volume(
    request: Request,
    event_type: str | None = Query(default=None),
    host_id: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    since: str = Query(default="", max_length=40),
    until: str = Query(default="", max_length=40),
):
    """Event counts per bucket and severity and the top senders. With no
    ``since`` the window starts where the retention setting ends."""
    filters = event_filters(event_type, host_id, severity, q, since, until)
    now = datetime.now(UTC)
    retention = event_retention_days()
    start = filters["since"] or now - timedelta(days=retention)
    end = filters["until"] or now
    bucket = "hour" if end - start <= HOURLY_VOLUME_MAX else "day"
    filters["since"] = start
    group_ids = (await group_filter(request)).get("group_ids")
    volume = await db.get_trap_syslog_event_volume(bucket=bucket, group_ids=group_ids, **filters)
    return {
        "bucket": bucket,
        "since": start.strftime("%Y-%m-%d %H:%M:%S"),
        "until": end.strftime("%Y-%m-%d %H:%M:%S"),
        "retention_days": retention,
        **volume,
    }


class SavedSearchRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    filters: dict = Field(default_factory=dict)


def _clean_filters(filters: dict) -> dict:
    """The known filters of a saved search as text, empty ones dropped."""
    cleaned: dict[str, str] = {}
    for key, longest in SAVED_FILTER_KEYS.items():
        value = filters.get(key)
        if value is None or isinstance(value, (dict, list)):
            continue
        text = str(value).strip()
        if not text:
            continue
        if len(text) > longest:
            raise HTTPException(status_code=400, detail=f"The '{key}' filter is too long")
        cleaned[key] = text
    return cleaned


@router.get("/api/metrics/event-searches")
@scope_exempt("a user's own saved filter sets; no event or host data")
async def list_event_searches(request: Request):
    return await db.list_event_saved_searches(_session_user_id(request))


@router.post("/api/metrics/event-searches")
@scope_exempt("a user's own saved filter sets; no event or host data")
async def save_event_search(payload: SavedSearchRequest, request: Request):
    """Save the viewer's filters under a name; a search of the same name is
    replaced."""
    user_id = _session_user_id(request)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name the search")
    search_id = await db.save_event_saved_search(user_id, name, _clean_filters(payload.filters))
    if search_id is None:
        raise HTTPException(
            status_code=400,
            detail=f"You can keep {db.EVENT_SAVED_SEARCHES_MAX} saved searches; delete one first",
        )
    return {"id": search_id, "name": name}


@router.delete("/api/metrics/event-searches/{search_id}")
@scope_exempt("a user's own saved filter sets; no event or host data")
async def delete_event_search(search_id: int, request: Request):
    if not await db.delete_event_saved_search(_session_user_id(request), search_id):
        raise HTTPException(status_code=404, detail="Saved search not found")
    return {"ok": True}
