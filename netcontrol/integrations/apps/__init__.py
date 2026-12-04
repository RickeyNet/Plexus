"""Application checks: agentless monitoring of an application over its own
HTTP API (docs/app-monitoring.md).

An application check is a synthetic probe of type ``app``
(``netcontrol.synthetic_probes``): it is scheduled, stored, rolled up,
alerted on and counted in services and SLA like every probe, and its result
also carries what the application reports about itself (version, update
available, a few health facts), kept on the probe (``app_json``).

One module per application, each with a ``MONITOR`` of the
``base.AppMonitor`` shape, registered in ``APPS``. A new application is one
module, its invented payloads in ``sample.py``, and one entry here.

``tracked_devices`` turns a probe's facts into software tracker devices
(``probe:<id>`` for the application, ``probe:<id>:<component>`` for the
other components it reports, such as Home Assistant OS);
``update_versions`` gives the newer version each reports as available.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.apps import home_assistant, jellyfin
from netcontrol.integrations.apps.base import AppMonitor
from netcontrol.integrations.software.versions import canonical_version

APPS: dict[str, AppMonitor] = {
    home_assistant.MONITOR.key: home_assistant.MONITOR,
    jellyfin.MONITOR.key: jellyfin.MONITOR,
}

# The software tracker's ``source`` of the devices of application checks.
TRACKER_SOURCE = "probe"


def get_app(key: Any) -> AppMonitor | None:
    return APPS.get(str(key or ""))


def device_key(probe_id: int, app: AppMonitor, component_key: str) -> str:
    base = f"probe:{int(probe_id)}"
    return base if component_key == app.main_component else f"{base}:{component_key}"


def tracked_devices(probe: dict) -> list[dict[str, Any]]:
    """The software tracker devices of one stored ``app`` probe (none when
    it is not one, or no version was read)."""
    if probe.get("probe_type") != "app":
        return []
    facts = probe.get("app") if isinstance(probe.get("app"), dict) else None
    app = get_app((facts or {}).get("app"))
    if facts is None or app is None:
        return []
    out: list[dict[str, Any]] = []
    for item in facts.get("components") or []:
        if not isinstance(item, dict):
            continue
        known = app.components.get(str(item.get("key") or ""))
        version = canonical_version(item.get("installed"))
        if known is None or not version:
            continue
        platform, label = known
        main = item.get("key") == app.main_component
        out.append(
            {
                "device_key": device_key(int(probe["id"]), app, str(item["key"])),
                "source": TRACKER_SOURCE,
                "org_ref": 0,
                "host_id": probe.get("host_id"),
                "name": str(probe.get("name") or "") + ("" if main else f" ({label})"),
                "model": label,
                "serial": "",
                "site": str(probe.get("hostname") or "") if probe.get("host_id") is not None else "",
                "org_name": "",
                "platform": platform,
                "version": version,
                "raw_version": str(item.get("installed") or ""),
            }
        )
    return out


def update_versions(probes: list[dict]) -> dict[str, str]:
    """``device_key -> latest version`` of every tracked component whose
    application reports an update available."""
    found: dict[str, str] = {}
    for probe in probes:
        facts = probe.get("app") if isinstance(probe.get("app"), dict) else None
        app = get_app((facts or {}).get("app")) if probe.get("probe_type") == "app" else None
        if facts is None or app is None:
            continue
        for item in facts.get("components") or []:
            if isinstance(item, dict) and item.get("update_available") is True and item.get("key") in app.components:
                found[device_key(int(probe["id"]), app, str(item["key"]))] = str(item.get("latest") or "")
    return found
