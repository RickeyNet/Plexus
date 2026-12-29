"""Settings of the outside outage sources (``netcontrol.outage_sources``).
Administrators only, like the other integration settings. An API token is
written and never returned. A test asks the source once and saves nothing."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from netcontrol import outage_sources
from netcontrol.routes.shared import _audit, _corr_id, _session_user

admin_router = APIRouter()


class OutageSourceUpdate(BaseModel):
    enabled: bool | None = None
    api_token: str | None = None
    country: str | None = None


class OutageSourceTest(BaseModel):
    api_token: str | None = None
    country: str | None = None


def _known(source: str) -> None:
    if source not in outage_sources.SOURCES:
        raise HTTPException(status_code=404, detail="Unknown outage source")


async def _payload() -> dict:
    return {"sources": outage_sources.public_settings(await outage_sources.load_settings())}


@admin_router.get("/api/admin/outage-sources")
async def get_outage_sources():
    return await _payload()


@admin_router.put("/api/admin/outage-sources/{source}")
async def update_outage_source(source: str, body: OutageSourceUpdate, request: Request):
    _known(source)
    try:
        saved = await outage_sources.save_source(
            source, enabled=body.enabled, api_token=body.api_token, country=body.country
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = "unchanged" if body.api_token is None else "set" if saved["api_token"] else "removed"
    await _audit(
        "monitoring",
        "outage_source.settings_updated",
        user=_session_user(request),
        detail=f"source={source} enabled={saved['enabled']} token={token}",
        correlation_id=_corr_id(request),
    )
    return await _payload()


@admin_router.post("/api/admin/outage-sources/{source}/test")
async def check_outage_source(source: str, body: OutageSourceTest, request: Request):
    _known(source)
    try:
        ok, message = await outage_sources.check_source(source, api_token=body.api_token, country=body.country)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _audit(
        "monitoring",
        "outage_source.tested",
        user=_session_user(request),
        detail=f"source={source} ok={ok}",
        correlation_id=_corr_id(request),
    )
    return {"ok": ok, "message": message}
