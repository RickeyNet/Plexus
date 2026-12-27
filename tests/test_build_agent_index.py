"""Check agent-index content against registered routes and source, not just freshness.

No database: run with ``pytest --noconftest tests/test_build_agent_index.py``.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import build_agent_index

    return build_agent_index


def _runtime_routes():
    """Read FastAPI's effective registrations in a child process, without starting lifespan."""
    from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts
    from netcontrol.app import app

    routes = []
    for ctx in iter_route_contexts(app.routes):
        if not isinstance(ctx.original_route, APIRoute | APIWebSocketRoute):
            continue
        endpoint = ctx.endpoint
        deps = []
        for dep in ctx.dependant.dependencies:
            call = dep.call
            if call.__qualname__ in {
                "require_feature.<locals>._dependency",
                "require_feature_method.<locals>._dependency",
            }:
                key = inspect.getclosurevars(call).nonlocals["feature_key"]
                deps.append(f"{call.__qualname__.split('.')[0]}({key!r})")
            else:
                deps.append(call.__name__)
        for method in ctx.methods or ["WS"]:
            module = endpoint.__module__.replace(".", "/") + ".py"
            routes.append([module, method, ctx.path, endpoint.__name__, sorted(deps)])
    return routes


def test_api_index_matches_fastapi_registrations(builder, tmp_path):
    """Check all methods, full paths, handlers and declared dependencies, including WS."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "PLEXUS_"))}
    env.update(
        PYTHONPATH=str(ROOT),
        PLEXUS_PLUGINS="",
        APP_DB_ENGINE="postgres",
        APP_DATABASE_URL="postgresql://unused@127.0.0.1:1/unused_test",
        APP_SESSION_KEY_FILE=str(tmp_path / "session.key"),
        APP_ENCRYPTION_KEY_FILE=str(tmp_path / "encryption.key"),
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    expected = Counter(
        (mod, method, path, handler, tuple(deps)) for mod, method, path, handler, deps in json.loads(result.stdout)
    )
    indexed = Counter()
    for module, rows in builder.route_table(builder.tracked("netcontrol/*.py")):
        for row in rows:
            match = re.fullmatch(r"- `([A-Z]+) ([^`]+)` → `([^`]+)`(?: \(\w+\))? · deps: (.+)", row)
            assert match, row
            method, path, handler, deps = match.groups()
            indexed[module, method, path, handler, tuple(sorted(re.findall(r"`([^`]+)`", deps)))] += 1
    assert indexed == expected, f"missing: {expected - indexed}\nunexpected: {indexed - expected}"


def test_route_index_composes_prefixes_and_dependencies_at_each_mount(builder):
    sources = {
        "netcontrol/app.py": """
            from netcontrol.routes import parent
            app = FastAPI(dependencies=[Depends(global_gate)])
            app.include_router(parent.router, prefix='/one', dependencies=[Depends(one)])
            app.include_router(parent.router, prefix='/two', dependencies=[Depends(two)])
        """,
        "netcontrol/routes/parent.py": """
            from .child import router as child
            router = APIRouter(prefix='/parent', dependencies=[Depends(parent)])
            router.include_router(child, prefix='/nest', dependencies=[Depends(nest)])
        """,
        "netcontrol/routes/child.py": """
            from netcontrol.constants import RESOURCE
            router = APIRouter(prefix='/child', dependencies=[Depends(child)])
            @router.api_route(path=f'/{RESOURCE}/{{id}}', methods=['PUT', 'PATCH'], dependencies=[Depends(write)])
            async def update(id, user=Depends(session)): ...
        """,
        "netcontrol/constants.py": "RESOURCE = 'things'",
    }
    indexed = list(builder.registered_routes(list(sources), lambda path: dedent(sources[path])))
    assert len(indexed) == 4
    assert {(route.method, route.path, route.dependencies) for _, route in indexed} == {
        (
            method,
            f"/{mount}/parent/nest/child/things/{{id}}",
            ("global_gate", mount, "parent", "nest", "child", "write", "session"),
        )
        for method in ("PUT", "PATCH")
        for mount in ("one", "two")
    }


def test_db_table_map_reads_ddl_not_prose_and_resolves_registry(builder, monkeypatch):
    migration = "routes/migrations/0001_example.py"
    files = {
        builder.DATABASE_PY: '''
            """CREATE TABLE fake_doc (name TEXT)."""
            # Run CREATE TABLE statements (if needed).
            SCHEMA = """
            -- CREATE TABLE fake_sql_comment (name TEXT);
            CREATE TABLE IF NOT EXISTS real_table (name TEXT);
            """
        ''',
        migration: '''
            # CREATE TABLE fake_comment (name TEXT)
            STAMPS = "created_at TEXT"
            TABLES = (("a", f"{STAMPS}, id INTEGER"), ("b", f"{STAMPS}, id BIGINT"))

            async def up(db):
                """CREATE TABLE fake_migration_doc (name TEXT)."""
                for table, columns in TABLES:
                    await db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
        ''',
        "routes/db/example.py": "SQL = 'SELECT name FROM real_table'",
    }
    monkeypatch.setattr(builder, "read", lambda path: dedent(files[path]))
    monkeypatch.setattr(
        builder, "tracked", lambda pattern: [migration] if "migrations" in pattern else ["routes/db/example.py"]
    )
    assert builder.table_map().splitlines()[2:] == [
        "- `a`: created in 0001_example",
        "- `b`: created in 0001_example",
        "- `real_table`: created in base schema; used by db/example",
    ]


def test_a_file_in_a_merge_conflict_is_listed_once(builder, monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("", encoding="utf-8")
    listed = subprocess.CompletedProcess([], 0, stdout="a.py\na.py\na.py\n")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder.subprocess, "run", lambda *args, **kwargs: listed)
    assert builder.tracked("*.py") == ["a.py"]


def test_frontend_paths_and_modules_are_indexed(builder):
    result = builder.frontend_routes()
    paths = re.findall(r"<Route\b[^>]*\bpath\s*=\s*['\"]([^'\"]+)['\"]", builder.read(builder.APP_TSX))
    assert paths
    assert re.findall(r"^- `([^`]+)`", result, re.MULTILINE) == paths
    assert "- `/` → `Dashboard` (`@/pages/Dashboard/Dashboard`)" in result
    assert "- `/upgrades` → redirect to `/software/upgrades`" in result
    for line in result.splitlines():
        if not line.startswith("- ") or "redirect to" in line:
            continue
        match = re.search(r" \(`([^`]+)`\)$", line)
        assert match, line
        specifier = match[1]
        source = ROOT / builder.FRONTEND / specifier.removeprefix("@/")
        assert any(
            path.is_file()
            for path in (
                source,
                source.with_suffix(".ts"),
                source.with_suffix(".tsx"),
                source / "index.ts",
                source / "index.tsx",
            )
        ), line


def test_skill_catalog_with_direct_links(builder):
    index = builder.skills_catalog(builder.tracked(), set(builder.guides()))
    assert "[change-software-tracking](../../.claude/skills/change-software-tracking/SKILL.md)" in index
    assert "[change-dcim-or-circuits](../../.claude/skills/change-dcim-or-circuits/SKILL.md)" in index
    ipam = index.split("- [change-ipam]", 1)[1].split("\n- [", 1)[0]
    assert "Use when changing Plexus IPAM" in ipam
    assert "../../agent-index/backend/other-subsystems.md" in ipam
    assert "../../netcontrol/routes/CLAUDE.md" in ipam


def test_feature_lookup_connects_routes_hooks_and_explicit_tests(builder):
    index = builder.build()["feature-lookup.md"]
    vlan = index.split("`GET /api/ipam/vlans`", 1)[1].split("\n##", 1)[0]
    assert "`/ipam/vlans`" in vlan
    assert "`useVlans`" in vlan
    assert "`netcontrol/routes/network_objects.py` (`list_vlans`)" in vlan
    assert "Candidate tests (explicit): `tests/test_network_objects_api.py`" in vlan
    settings = index.split("`PUT /api/software/settings`", 1)[1].split("\n###", 1)[0]
    assert "`useSaveSoftwareSettings`" in settings
    assert "`update_settings_api`" in settings
    assert "`tests/test_software_lifecycle.py`" in settings

    upgrade = index.split("`POST /api/upgrades/campaigns/{campaign_id}/execute`", 1)[1].split("\n##", 1)[0]
    assert "`useExecuteUpgradePhase`" in upgrade
    assert "`execute_phase`" in upgrade
    assert "`_require_campaign`" in upgrade
    assert "`_start_scheduled_phase`" in upgrade
    assert "`_device_activate`" in upgrade
    assert "`tests/test_upgrades_owner_access.py`" in upgrade
    assert "`tests/test_upgrades_chassis_health.py`" in upgrade

    rack = index.split("`PUT /api/dcim/hosts/{host_id}/placement`", 1)[1].split("\n###", 1)[0]
    assert "`/dcim/racks`" in rack
    assert "`usePlaceHost`" in rack
    assert "`place_host`" in rack
    assert "`routes/db/dcim.py` (`set_host_placement`)" in rack
    assert "rack lock" in rack
    assert "`tests/test_dcim.py`" in rack

    trace = index.split("`GET /api/dcim/trace`", 1)[1].split("\n##", 1)[0]
    assert "`/dcim/cables`" in trace
    assert "`useTrace`" in trace
    assert "`trace_endpoint`" in trace
    assert "`routes/db/dcim_cables.py` (`trace_cable_endpoint`)" in trace
    assert "`tests/test_object_scope_features.py`" in trace

    circuit = index.split("`PUT /api/circuits/circuits/{circuit_id}`", 1)[1].split("\n##", 1)[0]
    assert "`/circuits/circuits`" in circuit
    assert "`useSaveCircuit`" in circuit
    assert "`update_circuit`" in circuit
    assert "`routes/db/circuits.py` (`update_circuit_termination`)" in circuit
    assert "`tests/test_circuits.py`" in circuit

    sla = index.split("`POST /api/sla/evaluate`", 1)[1].split("\n##", 1)[0]
    assert "`useEvaluateSla`" in sla
    assert "`admin_evaluate_sla`" in sla
    assert "`run_sla_cycle`" in sla
    assert "`evaluate_topology_sla_targets`" in sla
    assert "`tests/test_sla_evaluation.py`" in sla


def test_feature_lookup_requires_registered_endpoint(builder):
    with pytest.raises(ValueError, match="GET /api/ipam/overview must resolve to one handler"):
        builder.feature_lookup(
            [], {"/ipam/:tab?": "@/pages/Ipam/Ipam"}, {".claude/skills/change-ipam/SKILL.md"}, list, list
        )


def test_feature_lookup_rejects_missing_backend_symbol(builder, monkeypatch):
    import agent_index_features as features

    dcim = next(feature for feature in features.FEATURES if feature.page == "/dcim/:tab?")
    rack = dcim.workflows[0]
    monkeypatch.setattr(features, "FEATURES", (dcim._replace(workflows=(rack,)),))
    route = features.Route(rack.method, rack.endpoint, "place_host", "router", ())
    with pytest.raises(ValueError, match="no longer defines set_host_placement"):
        builder.feature_lookup(
            [(rack.backend, route)],
            {dcim.page: "@/pages/Dcim/Dcim"},
            set(builder.tracked()),
            lambda _: [rack.hook],
            lambda _: [],
        )


def test_build_creates_and_repairs_the_untracked_folder(builder, monkeypatch, tmp_path, capsys):
    """Missing, then cut off partway: ``--check`` says so and a plain run puts it right."""
    out = tmp_path / "agent-index" / "generated"
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "OUT", out)
    monkeypatch.setattr(builder, "build", lambda: {"a.md": "a\n", "maps/b.md": "b\n"})
    assert builder.main(["--check"]) == 1
    assert "is missing" in capsys.readouterr().out
    assert not out.exists()
    assert builder.main([]) == 0
    assert builder.main(["--check"]) == 0

    (out / "maps" / "b.md").unlink()
    (out / "a.md").write_text("half", encoding="utf-8")
    (out / "old.md").write_text("no longer made", encoding="utf-8")
    capsys.readouterr()
    assert builder.main(["--check"]) == 1
    assert "out of date: a.md, maps/b.md, old.md (no longer made)" in capsys.readouterr().out
    assert builder.main([]) == 0
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == ["a.md", "maps/b.md"]
    assert (out / "a.md").read_text(encoding="utf-8") == builder.HEADER + "a\n"


def test_git_does_not_track_the_generated_folder():
    listed = subprocess.run(
        ["git", "ls-files", "agent-index/generated"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert listed == "", "run: git rm -r --cached agent-index/generated"
    subprocess.run(["git", "check-ignore", "-q", "--no-index", "agent-index/generated/skills.md"], cwd=ROOT, check=True)


def test_status_line_is_read_and_kept_out_of_the_summary(builder):
    """A ``Status:`` line anywhere in a module docstring or leading comment; none means live."""
    first = '"""Status: unwired - nothing imports it.\n\nThe example widget package.\n"""\n'
    assert builder.py_summary("pkg/a.py", first) == ("The example widget package.", ("unwired", "nothing imports it."))
    middle = '"""Import the example widgets\nStatus: leftover - kept for the old import path.\n\nMore.\n"""\n'
    assert builder.py_summary("pkg/b.py", middle) == (
        "Import the example widgets",
        ("leftover", "kept for the old import path."),
    )
    only = '"""Status: unwired - a stub."""\n\n\ndef make_widget():\n    pass\n'
    assert builder.py_summary("pkg/c.py", only) == ("defines make_widget", ("unwired", "a stub."))
    assert builder.py_summary("pkg/d.py", '"""The live example module."""\n') == ("The live example module.", None)

    lines = "// Status: leftover - kept so old example links work.\n// Redirects the old example page.\n\nexport const a = 1;\n"
    assert builder.ts_summary("src/a.tsx", lines) == (
        "Redirects the old example page.",
        ("leftover", "kept so old example links work."),
    )
    # The leading JSDoc is also the export's: its status line is not the summary.
    jsdoc = "/**\n * Status: unwired - no route renders it.\n */\nexport function DraftPanel() {}\n"
    assert builder.ts_summary("src/b.tsx", jsdoc) == ("exports DraftPanel", ("unwired", "no route renders it."))
    live = "// The live example helpers for widgets.\n\nexport const b = 1;\n"
    assert builder.ts_summary("src/c.ts", live) == ("The live example helpers for widgets.", None)


def test_file_maps_mark_the_status_after_the_size_flag(builder, monkeypatch):
    sources = {
        "pkg/live.py": '"""The live example module."""\n',
        "pkg/old.py": '"""Status: leftover - serves only the legacy example import.\n\nImport widgets the old way.\n"""\n'
        + "x = 1\n" * 1600,
    }
    monkeypatch.setattr(builder, "read", sources.__getitem__)
    assert builder.file_catalogue(sorted(sources), builder.py_summary) == [
        (
            "pkg/",
            [
                "- `live.py`: The live example module.",
                "- `old.py` **[large: ~1k lines]** **[leftover]**: Import widgets the old way.",
            ],
        )
    ]


@pytest.mark.parametrize(
    "line", ["Status: stale - a typo", "Status: unwired", "Status: Leftover - capitalised", "Status: unwired-no gap"]
)
def test_an_unknown_status_fails_naming_the_file(builder, line):
    with pytest.raises(ValueError, match=rf"^pkg/bad\.py: bad status line '{line}'; write 'Status: leftover - <why>'"):
        builder.py_summary("pkg/bad.py", f'"""The example module.\n\n{line}\n"""\n')
    with pytest.raises(ValueError, match=r"^src/bad\.ts: bad status line"):
        builder.ts_summary("src/bad.ts", f"// The example helpers for widgets.\n// {line}\n\nexport const c = 1;\n")
    twice = '"""Status: unwired - a stub.\nStatus: leftover - an old path.\n"""\n'
    with pytest.raises(ValueError, match=r"^pkg/twice\.py: more than one status line"):
        builder.py_summary("pkg/twice.py", twice)


def test_status_map_lists_tagged_files_by_status_with_the_reason(builder, monkeypatch):
    sources = {
        "pkg/shim.py": '"""Re-export the example helpers.\n\nStatus: leftover - kept for the old import path.\n"""\n',
        "pkg/live.py": '"""The live example module; a Status: word mid-line is not a status line."""\n',
        "src/Old.tsx": "// Status: leftover - redirects old example links.\n// The old example page.\n\nexport const d = 1;\n",
        "src/Stub.ts": "// Status: unwired - nothing imports it yet.\n\nexport const stub = 1;\n",
    }
    monkeypatch.setattr(builder, "read", sources.__getitem__)
    text = builder.status_map(sources)
    head, body = text.split("\n## ", 1)
    assert head.startswith("# File status\n")
    assert "A file without one is live." in head
    assert "- **leftover**: still present and working, no longer the main path" in head
    assert "- **unwired**: named or filed but not wired in" in head
    assert body == (
        "leftover\n\n"
        "- `pkg/shim.py`: kept for the old import path.\n"
        "- `src/Old.tsx`: redirects old example links.\n\n"
        "## unwired\n\n"
        "- `src/Stub.ts`: nothing imports it yet.\n"
    )
    assert builder.status_map(["pkg/live.py"]).endswith("## leftover\n\nNone.\n\n## unwired\n\nNone.\n")


if __name__ == "__main__":
    print(json.dumps(_runtime_routes(), ensure_ascii=True))
