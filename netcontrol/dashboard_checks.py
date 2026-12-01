"""The checks row of the Dashboard (``GET /api/dashboard/checks``): how many
services, synthetic probes and path tests are in each state, how many hosts
meet or breach their SLA targets, and how many tracked devices have open
software advisories. One small count object per section, so the Dashboard
makes one request for all five.

Each section follows the page it summarises:

* features: a section is left out unless the caller holds the feature that
  gates that page (``CHECK_SECTION_FEATURES``, through ``holds_key_feature``,
  the rule ``GET /api/dashboard`` applies to its own keys);
* object scope: a scoped caller's counts cover what that page's list shows
  them (services whose every member host they can read, probes and path
  tests of their hosts, SLA evaluations and software devices of hosts in
  their inventory groups).

Read only: the counts come from the states and evaluations the schedulers
store (service status, probe and path test state, ``sla_target_status``,
``software_alerts``). Not cached: the answer depends on the caller's
features and scope, and every section is one aggregate query (a scoped
caller's services: the service list, at most ``MAX_SERVICES`` rows).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import routes.database as db
from fastapi import Request

from netcontrol import path_tests as path_engine, service_status
from netcontrol.object_scope import group_filter, request_scope, sql_condition
from netcontrol.routes import path_tests as path_test_routes, services as service_routes
from netcontrol.routes.shared import caller_features
from netcontrol.routes.synthetic_probes import PROBE_MODEL
from netcontrol.scoped_dashboard import holds_key_feature

# The feature that gates the page each section summarises (the routers of
# services, probes, path tests and /api/sla/* need monitoring; /api/software/*
# needs software).
CHECK_SECTION_FEATURES: dict[str, str] = {
    "services": "monitoring",
    "probes": "monitoring",
    "path_tests": "monitoring",
    "sla": "monitoring",
    "software": "software",
}

# The states each kind of check reports (a state it does not know counts as unknown).
PROBE_STATUSES: tuple[str, ...] = ("up", "down", "unknown")


def _by_state(counts: dict[str, Any], statuses: Iterable[str]) -> dict[str, int]:
    """``total`` and ``disabled`` from ``count_monitored_states``, and the
    enabled ones per state of ``statuses`` (each present, 0 when none)."""
    known = tuple(statuses)
    out = {"total": int(counts["total"]), "disabled": int(counts["disabled"])}
    out.update(dict.fromkeys(known, 0))
    for status, n in counts["by_status"].items():
        key = status if status in known else "unknown"
        out[key] = out.get(key, 0) + int(n)
    return out


async def _services(request: Request) -> dict[str, int]:
    """Services by status. A scoped caller counts only the services the
    service list shows them (every member host readable)."""
    if (await request_scope(request)).unrestricted:
        counts = await db.count_monitored_states("services")
    else:
        visible = await service_routes._visible(request, await db.list_services())
        counts = await db.count_monitored_states("services", ids=[int(s["id"]) for s in visible])
    return _by_state(counts, service_status.STATUSES)


async def _probes(request: Request) -> dict[str, int]:
    """Synthetic probes by status (the probe list's scope: their host)."""
    condition, params = await sql_condition(PROBE_MODEL.name, request)
    counts = await db.count_monitored_states("synthetic_probes", condition=condition, params=params)
    return _by_state(counts, PROBE_STATUSES)


async def _path_tests(request: Request) -> dict[str, int]:
    """Path tests by status (the path test list's scope: their host)."""
    condition, params = await sql_condition(path_test_routes.SCOPE_MODEL, request)
    counts = await db.count_monitored_states("path_tests", condition=condition, params=params)
    return _by_state(counts, path_engine.STATUSES)


async def _sla(request: Request) -> dict[str, Any]:
    """Hosts per worst SLA status: the compliance strip of the SLA tab
    (``GET /api/sla/summary``), within the caller's inventory groups."""
    return await db.count_sla_compliance(**await group_filter(request))


async def _software(request: Request) -> dict[str, int]:
    """Tracked devices, and those with open (critical or high) advisory
    alerts, within the caller's inventory groups."""
    return await db.software_device_alert_counts(**await group_filter(request))


_SECTIONS: dict[str, Callable[[Request], Awaitable[dict[str, Any]]]] = {
    "services": _services,
    "probes": _probes,
    "path_tests": _path_tests,
    "sla": _sla,
    "software": _software,
}


async def dashboard_checks(request: Request) -> dict[str, dict[str, Any]]:
    """The sections the caller of ``request`` may see, each with its counts."""
    features = await caller_features(request)
    keys = [key for key in _SECTIONS if holds_key_feature(features, key, CHECK_SECTION_FEATURES)]
    results = await asyncio.gather(*(_SECTIONS[key](request) for key in keys))
    return dict(zip(keys, results, strict=True))
