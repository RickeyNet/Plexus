"""Curated workflows joining the route, hook, backend logic and test maps."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePosixPath
from typing import NamedTuple

from agent_index_routes import Route

FRONTEND = "netcontrol/static/frontend/src/"


class BackendRef(NamedTuple):
    path: str
    symbol: str = ""


class Workflow(NamedTuple):
    name: str
    method: str
    endpoint: str
    backend: str  # Checked against the registered route; also used by verify.py.
    ui_path: str  # Concrete tab URL; tab routing lives in the page.
    consumer: str  # paths under FRONTEND for the consumer, hook and frontend tests
    hook_file: str
    hook: str
    backend_tests: tuple[str, ...]
    frontend_tests: tuple[str, ...] = ()
    related_backend: tuple[BackendRef, ...] = ()
    invariant: str = ""


class Feature(NamedTuple):
    page: str
    skill: str
    workflows: tuple[Workflow, ...]


FEATURES = (
    Feature(
        "/ipam/:tab?",
        "change-ipam",
        (
            Workflow(
                "Subnet overview",
                "GET",
                "/api/ipam/overview",
                "netcontrol/routes/ipam.py",
                "/ipam/subnets",
                "pages/Ipam/Ipam.tsx",
                "api/ipam.ts",
                "useIpamOverview",
                ("tests/test_ipam.py",),
                related_backend=(BackendRef("routes/db/ipam.py"),),
            ),
            Workflow(
                "Filtered XLSX export",
                "GET",
                "/api/ipam/export",
                "netcontrol/routes/ipam.py",
                "/ipam/subnets",
                "pages/Ipam/Ipam.tsx",
                "api/ipam.ts",
                "ipamExportUrl",
                ("tests/test_ipam_export.py",),
                ("api/ipam.test.ts",),
                related_backend=(BackendRef("netcontrol/ipam_export.py"),),
            ),
            Workflow(
                "VLAN catalogue",
                "GET",
                "/api/ipam/vlans",
                "netcontrol/routes/network_objects.py",
                "/ipam/vlans",
                "pages/Ipam/VlansTab.tsx",
                "api/networkObjects.ts",
                "useVlans",
                ("tests/test_network_objects_api.py",),
                ("pages/Ipam/VlansTab.test.tsx",),
                related_backend=(BackendRef("routes/db/network_objects.py"),),
            ),
        ),
    ),
    Feature(
        "/software/:tab?",
        "change-software-tracking",
        (
            Workflow(
                "Versions and advisory overview",
                "GET",
                "/api/software/overview",
                "netcontrol/routes/software.py",
                "/software/versions",
                "pages/Software/Software.tsx",
                "api/software.ts",
                "useSoftwareOverview",
                ("tests/test_software.py", "tests/test_software_lifecycle.py"),
                related_backend=(
                    BackendRef("netcontrol/integrations/software/versions.py"),
                    BackendRef("routes/db/software.py"),
                ),
            ),
            Workflow(
                "Save tracker settings",
                "PUT",
                "/api/software/settings",
                "netcontrol/routes/software.py",
                "/software/versions",
                "pages/Software/SettingsModal.tsx",
                "api/software.ts",
                "useSaveSoftwareSettings",
                ("tests/test_software.py", "tests/test_software_lifecycle.py"),
            ),
            Workflow(
                "End-of-life entry catalogue",
                "GET",
                "/api/software/eol-entries",
                "netcontrol/routes/software_eol.py",
                "/software/versions",
                "pages/Software/SoftwareEol.tsx",
                "api/softwareEol.ts",
                "useSoftwareEolEntries",
                ("tests/test_software_lifecycle.py",),
                related_backend=(BackendRef("netcontrol/integrations/software/lifecycle.py"),),
            ),
        ),
    ),
    Feature(
        "/software/:tab?",
        "extend-upgrade-campaign",
        (
            Workflow(
                "Run an upgrade campaign phase",
                "POST",
                "/api/upgrades/campaigns/{campaign_id}/execute",
                "netcontrol/routes/upgrades.py",
                "/software/upgrades",
                "pages/Upgrades/PhaseConfirmModal.tsx",
                "api/upgrades.ts",
                "useExecuteUpgradePhase",
                ("tests/test_upgrades_owner_access.py", "tests/test_upgrades_chassis_health.py"),
                related_backend=(
                    BackendRef("netcontrol/routes/upgrades.py", "_require_campaign"),
                    BackendRef("netcontrol/routes/upgrades.py", "_start_scheduled_phase"),
                    BackendRef("netcontrol/routes/upgrades.py", "_run_phase"),
                    BackendRef("netcontrol/routes/upgrades.py", "_device_activate"),
                    BackendRef("netcontrol/routes/upgrades.py", "_boot_vars_gate"),
                ),
                invariant="Running a phase requires campaign write access; scheduled activation resolves credentials again at run time.",
            ),
        ),
    ),
    Feature(
        "/dcim/:tab?",
        "change-dcim-or-circuits",
        (
            Workflow(
                "Rack placement",
                "PUT",
                "/api/dcim/hosts/{host_id}/placement",
                "netcontrol/routes/dcim.py",
                "/dcim/racks",
                "pages/Dcim/RacksTab.tsx",
                "api/dcim.ts",
                "usePlaceHost",
                ("tests/test_dcim.py", "tests/test_object_scope_features.py"),
                related_backend=(
                    BackendRef("routes/db/dcim.py", "set_host_placement"),
                    BackendRef("netcontrol/dcim.py", "placement_error"),
                ),
                invariant="Recheck fit, site and overlap while holding the rack lock; devices occupy both faces.",
            ),
            Workflow(
                "Cable trace",
                "GET",
                "/api/dcim/trace",
                "netcontrol/routes/dcim.py",
                "/dcim/cables",
                "pages/Dcim/CablesTab.tsx",
                "api/dcim.ts",
                "useTrace",
                ("tests/test_dcim.py", "tests/test_object_scope_features.py"),
                ("lib/dcim.test.ts",),
                related_backend=(
                    BackendRef("routes/db/dcim_cables.py", "trace_cable_endpoint"),
                    BackendRef("netcontrol/dcim.py", "trace"),
                    BackendRef("netcontrol/routes/dcim.py", "_scoped_trace"),
                ),
                invariant="Build the cable graph, then trim the returned trace at the caller's scope boundary.",
            ),
        ),
    ),
    Feature(
        "/circuits/:tab?",
        "change-dcim-or-circuits",
        (
            Workflow(
                "Edit circuit A/Z terminations",
                "PUT",
                "/api/circuits/circuits/{circuit_id}",
                "netcontrol/routes/circuits.py",
                "/circuits/circuits",
                "pages/Circuits/CircuitModal.tsx",
                "api/circuits.ts",
                "useSaveCircuit",
                ("tests/test_circuits.py", "tests/test_object_scope_features.py"),
                ("lib/circuits.test.ts",),
                related_backend=(
                    BackendRef("netcontrol/routes/circuits.py", "_termination_values"),
                    BackendRef("netcontrol/routes/circuits.py", "_apply_terminations"),
                    BackendRef("routes/db/circuits.py", "update_circuit_termination"),
                ),
                invariant="Each end is at a site or a provider network, never both. A supplied list replaces the sides.",
            ),
        ),
    ),
    Feature(
        "/monitoring/:tab?/:sub?",
        "add-monitoring-metric-or-alert",
        (
            Workflow(
                "Evaluate SLA targets and alerts",
                "POST",
                "/api/sla/evaluate",
                "netcontrol/routes/monitoring.py",
                "/monitoring/configure/sla-targets",
                "pages/Monitoring/SlaTargetsTab.tsx",
                "api/monitoring.ts",
                "useEvaluateSla",
                ("tests/test_sla_evaluation.py",),
                related_backend=(
                    BackendRef("netcontrol/routes/monitoring.py", "run_sla_cycle"),
                    BackendRef("netcontrol/routes/monitoring.py", "evaluate_sla_targets"),
                    BackendRef("netcontrol/routes/topology_sla.py", "evaluate_topology_sla_targets"),
                ),
                invariant="Roll up completed periods before evaluating host and topology targets; no data resolves no host alert.",
            ),
        ),
    ),
)


def explicit_backend_tests(path: str) -> set[str]:
    """Extra pytest candidates for named backend files, not estimated coverage."""
    return {
        test
        for feature in FEATURES
        for flow in feature.workflows
        if path == flow.backend or any(path == ref.path for ref in flow.related_backend)
        for test in flow.backend_tests
    }


def route_handlers(routes: Iterable[tuple[str, Route]]) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """(method, registered path) -> [(module file, handler)]; also the base of ``agent_index_hooks`` matching."""
    handlers: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for module, route in routes:
        handlers.setdefault((route.method, route.path), []).append((module, route.handler))
    return handlers


def feature_lookup(
    routes: Iterable[tuple[str, Route]],
    pages: Mapping[str, str],
    files: set[str],
    exports: Callable[[str], Iterable[str]],
    definitions: Callable[[str], Iterable[str]],
) -> str:
    handlers = route_handlers(routes)
    lines = [
        "# Feature workflow lookup",
        "",
        "Selected IPAM, Software, Upgrades, DCIM, Circuits and Monitoring workflows. Search by SPA path, endpoint, or task.",
        "Handlers come from the API route map. UI, logic and test links are curated pointers, not measured coverage.",
    ]
    for feature in FEATURES:
        page = pages.get(feature.page)
        if not page:
            raise ValueError(f"feature lookup: no SPA page for {feature.page}")
        skill = f".claude/skills/{feature.skill}/SKILL.md"
        if skill not in files:
            raise ValueError(f"feature lookup: missing skill {skill}")
        lines += ["", f"## `{feature.page}`", "", f"Page: `{page}` · Recipe: [{feature.skill}](../../{skill})"]
        for flow in feature.workflows:
            endpoint = f"{flow.method} {flow.endpoint}"
            matches = handlers.get((flow.method, flow.endpoint), [])
            if len(matches) != 1 or matches[0][0] != flow.backend:
                raise ValueError(f"feature lookup: {endpoint} must resolve to one handler in {flow.backend}")
            consumer, hook_file = FRONTEND + flow.consumer, FRONTEND + flow.hook_file
            frontend_tests = tuple(FRONTEND + test for test in flow.frontend_tests)
            backend_paths = tuple(ref.path for ref in flow.related_backend)
            for path in (consumer, hook_file, *backend_paths, *flow.backend_tests, *frontend_tests):
                if path not in files:
                    raise ValueError(f"feature lookup: missing file {path} for {endpoint}")
            if flow.hook not in exports(hook_file):
                raise ValueError(f"feature lookup: {PurePosixPath(hook_file).name} no longer exports {flow.hook}")
            lines += [
                "",
                f"### {flow.name} · `{endpoint}`",
                "",
                f"- UI: `{flow.ui_path}` → `{consumer}` → `{hook_file}` (`{flow.hook}`)",
                f"- Handler: `{flow.backend}` (`{matches[0][1]}`)",
            ]
            if flow.related_backend:
                refs = []
                for path, symbol in flow.related_backend:
                    if symbol and symbol not in definitions(path):
                        raise ValueError(f"feature lookup: {path} no longer defines {symbol} for {endpoint}")
                    refs.append(f"`{path}` (`{symbol}`)" if symbol else f"`{path}`")
                lines.append("- Backend logic: " + "; ".join(refs))
            if flow.invariant:
                lines.append(f"- Rule: {flow.invariant}")
            lines.append(
                "- Candidate tests (explicit): "
                + ", ".join(f"`{test}`" for test in (*flow.backend_tests, *frontend_tests))
            )
    return "\n".join(lines) + "\n"
