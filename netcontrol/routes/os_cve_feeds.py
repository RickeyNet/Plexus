"""Admin view of the vendor security feeds behind the server-side Linux
package CVE check (``netcontrol.integrations.os_cves``, docs/os-cve-feeds.md):
their status, a sync now, and the switch that turns every download off.
Mounted admin-only in ``netcontrol.app``."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from netcontrol.integrations.os_cves import sync as feeds
from netcontrol.object_scope import scoped
from netcontrol.routes.shared import _audit, _corr_id, _session_user, supervise_task

router = APIRouter(prefix="/api/admin/os-cve-feeds")


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


@router.get("")
@scoped("admin")
async def feed_status(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await feeds.status()


@router.put("/settings")
@scoped("admin")
async def update_settings(body: SettingsBody, request: Request) -> dict:
    await feeds.set_enabled(body.enabled)
    await _audit(
        "monitoring",
        "os_cve_feeds.settings",
        user=_session_user(request),
        detail=f"enabled={body.enabled}",
        correlation_id=_corr_id(request),
    )
    return await feeds.status()


async def _sync_now() -> None:
    try:
        await feeds.sync(force=True)
    except RuntimeError:
        pass  # a scheduled sync started first


@router.post("/sync", status_code=202)
@scoped("admin")
async def sync_now(request: Request) -> dict:
    """Download every wanted feed now, in the background."""
    if not await feeds.enabled():
        raise HTTPException(409, "Feed downloads are turned off")
    if feeds.running():
        raise HTTPException(409, "A feed sync is already running")
    supervise_task(asyncio.create_task(_sync_now()), "os-cve-feed-sync")
    await _audit(
        "monitoring",
        "os_cve_feeds.sync",
        user=_session_user(request),
        correlation_id=_corr_id(request),
    )
    return {"started": True}
