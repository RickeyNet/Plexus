"""The header search: one box that finds things by name.

``GET /api/search?q=<text>&limit=<n>`` (``router``, behind ``require_auth``)
answers ``{"query", "results": [{"kind", "id", "title", "detail", "path"}]}``.
This slice finds devices (inventory hosts by name, address or model); each
later kind joins ``_KINDS`` with the feature that reads it.

Access follows the REST routes of each kind, not one feature: a caller gets a
kind only when they hold its feature, and a caller limited to selected
inventory groups (``netcontrol.object_scope``) gets only the devices they may
read, so a result never names an object the caller could not open. A query
shorter than two characters answers no results.
"""

from __future__ import annotations

import routes.database as db
from fastapi import APIRouter, Query, Request

from netcontrol.object_scope import readable_host_ids, scoped
from netcontrol.routes.shared import caller_features

router = APIRouter()

MIN_QUERY_LENGTH = 2
MAX_LIMIT = 20


def _device_result(row: dict) -> dict:
    name = str(row.get("hostname") or "").strip()
    address = str(row.get("ip_address") or "").strip()
    detail = " · ".join(part for part in (address if name else "", str(row.get("model") or "").strip()) if part)
    return {
        "kind": "device",
        "id": int(row["id"]),
        "title": name or address or f"Device {row['id']}",
        "detail": detail,
        "path": f"/devices/{int(row['id'])}",
    }


@router.get("/api/search")
@scoped("list")
async def search(
    request: Request, q: str = Query(default="", max_length=100), limit: int = Query(default=8, ge=1)
) -> dict:
    """Matches of ``q`` across the kinds the caller may read."""
    text = q.strip()
    results: list[dict] = []
    if len(text) >= MIN_QUERY_LENGTH:
        features = await caller_features(request)
        if features is None or "inventory" in features:
            hosts = await db.search_hosts(text, host_ids=await readable_host_ids(request), limit=min(limit, MAX_LIMIT))
            results.extend(_device_result(h) for h in hosts)
    return {"query": text, "results": results}
