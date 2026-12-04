"""Jellyfin over its HTTP API (docs/app-monitoring.md).

What is read, per Jellyfin's published OpenAPI description
(https://api.jellyfin.org/openapi/jellyfin-openapi-stable.json) and its
monitoring documentation
(https://jellyfin.org/docs/general/post-install/networking/advanced/monitoring):

- ``GET /health``: ``200 OK`` when HTTP and the database answer (the
  monitoring documentation; the endpoint is not in the OpenAPI
  description). The reachability request: its status and time are the
  check's. The body is not read.
- ``GET /System/Info/Public`` (no authentication): ``Version``,
  ``ProductName``, ``StartupWizardCompleted`` (``PublicSystemInfo``).
- With an API key only: ``GET /System/Info`` (``SystemInfo``):
  ``HasPendingRestart`` and ``IsShuttingDown`` (a server shutting down is a
  down check); and ``GET /Sessions?activeWithinSeconds=600``: the number of
  sessions active in the last ten minutes (the list is counted, nothing of
  it is kept).

The API key goes in ``Authorization: MediaBrowser Token="<key>"`` (the
OpenAPI ``CustomAuthentication`` scheme is an ``Authorization`` header;
the ``MediaBrowser Token=`` form is the Jellyfin team's API authorization
guide). ``SystemInfo.HasUpdateAvailable`` is deprecated in the OpenAPI
description and is not used: Jellyfin reports no latest version, so no
"update available" is shown for it.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import quote

from netcontrol.integrations.apps.base import (
    LIST_MAX_BYTES,
    AppCheck,
    AppContext,
    clean_version,
    component,
    facts,
    parse_json,
    read_error,
    read_object,
)

KEY = "jellyfin"
PLATFORM = "jellyfin"
SESSION_WINDOW_SECONDS = 600
REFUSED = "the API key was refused"


class Jellyfin:
    key = KEY
    label = "Jellyfin"
    credential_label = "API key"
    credential_required = False
    advisory_repo = "jellyfin/jellyfin"
    components = {"server": (PLATFORM, "Jellyfin Server")}
    main_component = "server"

    def auth_headers(self, credential: str) -> dict[str, str]:
        return {"Authorization": f'MediaBrowser Token="{quote(credential, safe="")}"'}

    async def check(self, ctx: AppContext) -> AppCheck:
        started = time.monotonic()
        response = await ctx.get("/health", auth=False, first=True)
        latency = (time.monotonic() - started) * 1000.0
        code = int(response.status_code)
        if code != 200:
            return AppCheck("down", f"HTTP {code}" + (" (starting or unavailable)" if code == 503 else ""), latency)

        public = await read_object(ctx, "/System/Info/Public", "public system information", auth=False)
        info = await read_object(ctx, "/System/Info", "system information", refused=REFUSED) if ctx.credential else None
        sessions = await _count_sessions(ctx) if ctx.credential and info is not None else None
        version = clean_version((info or public or {}).get("Version"))
        product = ctx.clean((public or {}).get("ProductName")) or "Jellyfin Server"
        details: list[tuple[str, str]] = [("Product", product)]
        wizard = (public or {}).get("StartupWizardCompleted")
        if isinstance(wizard, bool):
            details.append(("Startup wizard completed", "yes" if wizard else "no"))
        shutting_down = False
        if info is not None:
            restart = info.get("HasPendingRestart")
            if isinstance(restart, bool):
                details.append(("Restart pending", "yes" if restart else "no"))
            shutting_down = info.get("IsShuttingDown") is True
            details.append(("Shutting down", "yes" if shutting_down else "no"))
        elif not ctx.credential:
            ctx.warn("No API key: the pending restart and the active sessions are not read")
        if sessions is not None:
            details.append((f"Active sessions ({SESSION_WINDOW_SECONDS // 60} min)", str(sessions)))
        components = [component("server", "Jellyfin Server", version)] if version else []
        result_facts = facts(KEY, version, components, details, ctx.warnings)
        if shutting_down:
            return AppCheck("down", "Jellyfin is shutting down", latency, result_facts)
        return AppCheck("up", f"Jellyfin {version}" if version else "HTTP 200", latency, result_facts)


async def _count_sessions(ctx: AppContext) -> int | None:
    if not ctx.has_time():
        return None
    try:
        response = await ctx.get(f"/Sessions?activeWithinSeconds={SESSION_WINDOW_SECONDS}", max_bytes=LIST_MAX_BYTES)
    except Exception as exc:  # noqa: BLE001 - an optional read never fails the check
        ctx.warn(f"sessions not read: {read_error(exc)}")
        return None
    if response.status_code != 200:
        ctx.warn(f"sessions not read (HTTP {response.status_code})")
        return None
    body = parse_json(response)
    return len(body) if isinstance(body, list) else None


MONITOR = Jellyfin()
