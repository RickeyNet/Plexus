"""Home Assistant over its REST API (docs/app-monitoring.md).

What is read, per the Home Assistant REST API documentation
(https://developers.home-assistant.io/docs/api/rest, now served at
https://contributors.home-assistant.io/core/internals/rest-api/), with a
long-lived access token as ``Authorization: Bearer <token>``:

- ``GET /api/``: ``{"message": "API running."}`` when the API is up. This
  is the reachability request: its status and time are the check's.
- ``GET /api/config``: ``version`` and ``state`` (``RUNNING`` when
  running). A state of a stopping or stopped core is a down check.
- ``GET /api/states/<entity_id>`` (404 when there is no such entity) for
  the update entities of the Supervisor integration (``hassio``), one at a
  time: Home Assistant Core, Operating System and Supervisor. An update
  entity's state is ``on`` (update available) or ``off`` (up to date, or
  the latest version was skipped), its attributes ``installed_version``,
  ``latest_version`` and ``skipped_version``
  (https://www.home-assistant.io/integrations/update/). The entities exist
  on Home Assistant OS and Supervised installs only; a 404 means "not
  applicable" (a Container or Core install, or an entity renamed by the
  user), never an error.

The entity ids are the ones Home Assistant derives for these entities (the
device "Home Assistant Core" / "... Operating System" / "... Supervisor"
of the ``hassio`` integration and its entity name "Update"); no
documentation page lists them, see the doc's "Not confirmed" list.

Not read: ``/api/states`` (every entity; megabytes), the Supervisor API
(not reachable with a user's token from outside), anything that changes
state.
"""

from __future__ import annotations

import time
from typing import Any

from netcontrol.integrations.apps.base import (
    AppCheck,
    AppContext,
    clean_version,
    component,
    facts,
    parse_json,
    read_object,
)

KEY = "home_assistant"

# Component -> (update entity id, software tracker platform, label).
UPDATE_ENTITIES: dict[str, tuple[str, str, str]] = {
    "core": ("update.home_assistant_core_update", "home-assistant", "Home Assistant Core"),
    "os": ("update.home_assistant_operating_system_update", "home-assistant-os", "Home Assistant OS"),
    "supervisor": (
        "update.home_assistant_supervisor_update",
        "home-assistant-supervisor",
        "Home Assistant Supervisor",
    ),
}
# Core states (``/api/config`` ``state``) of a core that is not serving.
DOWN_STATES = ("NOT_RUNNING", "STOPPING", "FINAL_WRITE", "STOPPED")


class HomeAssistant:
    key = KEY
    label = "Home Assistant"
    credential_label = "Long-lived access token"
    credential_required = True
    advisory_repo = "home-assistant/core"
    components = {name: (platform, label) for name, (_entity, platform, label) in UPDATE_ENTITIES.items()}
    main_component = "core"

    def auth_headers(self, credential: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {credential}"}

    async def check(self, ctx: AppContext) -> AppCheck:
        started = time.monotonic()
        response = await ctx.get("/api/", first=True)
        latency = (time.monotonic() - started) * 1000.0
        code = int(response.status_code)
        if code in (401, 403):
            return AppCheck("down", f"the access token was refused (HTTP {code})", latency)
        if code != 200:
            return AppCheck("down", f"HTTP {code}", latency)
        body = parse_json(response)
        if not isinstance(body, dict) or "message" not in body:
            return AppCheck("down", "HTTP 200, but not a Home Assistant API answer", latency)

        config = await read_object(ctx, "/api/config", "configuration", absent=(404,))
        version = clean_version(config.get("version")) if config else ""
        state = ctx.clean(config.get("state"), 20).upper() if config else ""
        components = [await _update_component(ctx, name, version) for name in UPDATE_ENTITIES]
        found = [c for c in components if c is not None]
        if not found and version:
            found.append(component("core", UPDATE_ENTITIES["core"][2], version))
        supervised = any(c["key"] in ("os", "supervisor") for c in found)
        details = [
            ("State", state),
            ("Install type", _install_type(found, supervised)),
        ]
        result_facts = facts(KEY, version, found, details, ctx.warnings)
        if state in DOWN_STATES:
            return AppCheck("down", f"Home Assistant state {state}", latency, result_facts)
        detail = f"Home Assistant {version}" if version else "API running"
        if state and state != "RUNNING":
            detail += f" ({state})"
        return AppCheck("up", detail, latency, result_facts)


def _install_type(found: list[dict[str, Any]], supervised: bool) -> str:
    if any(c["key"] == "os" for c in found):
        return "Home Assistant OS"
    if supervised:
        return "Supervised"
    return "No Supervisor (Container or Core install)"


async def _update_component(ctx: AppContext, name: str, core_version: str) -> dict[str, Any] | None:
    """The component of one update entity, or ``None`` when there is no such
    entity (404: not applicable to this install)."""
    entity_id, _platform, label = UPDATE_ENTITIES[name]
    state = await read_object(ctx, f"/api/states/{entity_id}", f"{label} update entity", absent=(404,))
    if state is None:
        return None
    raw = state.get("attributes")
    attributes: dict[str, Any] = raw if isinstance(raw, dict) else {}
    installed = clean_version(attributes.get("installed_version"))
    if name == "core" and not installed:
        installed = core_version
    latest = clean_version(attributes.get("latest_version"))
    value = ctx.clean(state.get("state"), 20).lower()
    update_available = True if value == "on" else False if value == "off" else None
    return component(
        name,
        label,
        installed,
        latest,
        update_available,
        clean_version(attributes.get("skipped_version")),
    )


MONITOR = HomeAssistant()
