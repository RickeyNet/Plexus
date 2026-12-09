"""Check the change-impact map: query functions, callers, routes and tests on small samples, and the real map.

No database: run with ``pytest --noconftest tests/test_agent_index_impact.py``.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOLS = str(ROOT / "tools")
SRC = "netcontrol/static/frontend/src/"


@pytest.fixture(scope="module")
def tools():
    sys.path.insert(0, TOOLS)
    try:
        import agent_index_hooks
        import agent_index_impact
        import build_agent_index

        yield SimpleNamespace(impact=agent_index_impact, hooks=agent_index_hooks, builder=build_agent_index)
    finally:
        sys.path.remove(TOOLS)


SOURCES = {
    "routes/database.py": '''
        """The facade."""

        SCHEMA = """
        CREATE TABLE IF NOT EXISTS widgets (id INTEGER);
        CREATE TABLE IF NOT EXISTS gears (id INTEGER);
        """


        async def init_db():
            await run(SCHEMA)


        async def purge_widgets():
            await run("DELETE FROM widgets WHERE stale = 1")


        from routes.db.widgets import *  # noqa: E402,F403
        from routes.db.gears import *  # noqa: E402,F403
    ''',
    "routes/db/widgets.py": """
        import routes.database as _dbcore

        __all__ = ["get_widget", "list_widgets", "create_widget", "registry"]

        _SELECT = "SELECT w.* FROM widgets w JOIN sites s ON s.id = w.site_id"
        # Bare names in a constant are a registry, not a query: not followed.
        _TABLES = ("widgets", "sites")


        async def get_widget(widget_id):
            return await fetch(_SELECT + " WHERE w.id = ?", (widget_id,))


        async def list_widgets():
            return await fetch(_SELECT)


        async def create_widget(values):
            return await _insert("widgets", values)


        async def _count_widgets():
            return await fetch("SELECT COUNT(*) FROM widgets")


        def registry():
            return _TABLES
    """,
    "routes/db/gears.py": """
        __all__ = ["list_gears"]


        async def list_gears():
            return await fetch("SELECT * FROM gears")
    """,
    "netcontrol/routes/widgets.py": '''
        """Widget routes."""

        from fastapi import APIRouter

        import routes.database as db
        from routes.db.widgets import list_widgets as all_widgets

        router = APIRouter(prefix="/api/widgets")


        @router.get("")
        async def list_widgets_api():
            """Prose naming db.create_widget is not a reference."""
            # Nor is a comment: db.purge_widgets()
            return await all_widgets()


        @router.get("/{widget_id}")
        async def get_widget_api(widget_id: int):
            return await db.get_widget(widget_id)


        @router.post("")
        async def create_widget_api(body: dict):
            return await db.create_widget(body)
    ''',
    "netcontrol/widget_sync.py": """
        import routes.db.widgets as widget_db


        class Syncer:
            async def run(self):
                from routes.db import gears as store

                await store.list_gears()
                return await widget_db.get_widget(1)


        async def purge():
            import routes.database

            await routes.database.purge_widgets()


        async def unrelated(db):
            return db.get_widget  # a parameter, not the module
    """,
}

TESTS = {
    "tests/test_widgets.py": 'def test_get(client):\n    client.get(f"/api/widgets/{widget_id}")\n',
    "tests/test_gear_sql.py": 'SQL = "SELECT id FROM gears"\n',
    "tests/test_registry.py": "def test_lists():\n    assert widget_db.list_widgets\n",
    "tests/test_unrelated.py": "def test_nothing():\n    assert True\n",
}

ROUTES_PY = "netcontrol/routes/widgets.py"
CREATED = {
    "widgets": ["base schema"],
    "gears": ["base schema"],
    "sites": ["0001_add_sites"],
    "orphans": ["base schema"],
}


@pytest.fixture(scope="module")
def sample(tools):
    files = {path: dedent(text) for path, text in {**SOURCES, **TESTS}.items()}
    route = tools.hooks.Route
    routes = [
        (ROUTES_PY, route("GET", "/api/widgets", "list_widgets_api", "router", ())),
        (ROUTES_PY, route("GET", "/api/widgets/{widget_id}", "get_widget_api", "router", ())),
        (ROUTES_PY, route("POST", "/api/widgets", "create_widget_api", "router", ())),
    ]
    request = tools.hooks.Request
    hooks = tools.hooks.Scan(
        rows=[
            tools.hooks.Row(
                SRC + "api/widgets.ts",
                "useWidgets",
                (request("GET", "/api/widgets", True, (f"{ROUTES_PY}:list_widgets_api",)),),
            ),
            tools.hooks.Row(
                SRC + "api/widgets.ts",
                "useCreateWidget",
                (request("POST", "/api/widgets", True, (f"{ROUTES_PY}:create_widget_api",)),),
            ),
        ],
        helpers={},
        outside=[],
        consumers={(SRC + "api/widgets.ts", "useWidgets"): [SRC + f"pages/Widgets/Page{n}.tsx" for n in range(5)]},
    )
    python = sorted(SOURCES)
    impact = tools.impact
    db = impact.layer(python, files.__getitem__, tools.builder.TABLE_REF, set(CREATED))
    return SimpleNamespace(
        files=files,
        routes=routes,
        hooks=hooks,
        db=db,
        callers=impact.callers(python, files.__getitem__, db),
        maps=impact.impact_maps(
            CREATED,
            routes,
            hooks,
            python,
            sorted(TESTS),
            files.__getitem__,
            tools.builder.TABLE_REF,
            tools.builder.split_map,
        ),
    )


def entry(maps: dict[str, str], table: str) -> list[str]:
    """The lines of ``table``'s entry, from its heading to the next."""
    text = "\n".join(body for name, body in maps.items() if not name.endswith("README.md"))
    match = re.search(rf"^## `{table}`\n\n(.*?)(?=\n#{{1,2}} |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, table
    return match[1].strip().splitlines()


def test_tables_are_found_per_function_body(sample):
    tables = sample.db.tables
    widgets = "routes/db/widgets.py"
    # A module constant's SQL counts for the function using it.
    assert tables[widgets, "get_widget"] == {"widgets", "sites"}
    assert tables[widgets, "list_widgets"] == {"widgets", "sites"}
    # A table name passed as a string argument.
    assert tables[widgets, "create_widget"] == {"widgets"}
    assert tables[widgets, "_count_widgets"] == {"widgets"}
    assert tables["routes/db/gears.py", "list_gears"] == {"gears"}
    assert tables["routes/database.py", "purge_widgets"] == {"widgets"}
    # A constant of bare names, and the CREATE TABLE schema, are not queries.
    assert (widgets, "registry") not in tables
    assert ("routes/database.py", "init_db") not in tables


def test_facade_names_follow_star_imports_and_all(sample):
    facade = sample.db.names["routes.database"]
    assert facade["get_widget"] == ("routes/db/widgets.py", "get_widget")
    assert facade["list_gears"] == ("routes/db/gears.py", "list_gears")
    assert facade["purge_widgets"] == ("routes/database.py", "purge_widgets")
    assert "_count_widgets" not in facade  # not in the module's __all__


def test_callers_resolve_each_import_form(sample):
    callers = sample.callers
    widgets, sync = "routes/db/widgets.py", "netcontrol/widget_sync.py"
    # ``import routes.database as db``, and ``import routes.db.widgets as widget_db`` in a method.
    assert callers[widgets, "get_widget"] == {(ROUTES_PY, "get_widget_api"), (sync, "Syncer.run")}
    # ``from routes.db.widgets import list_widgets as all_widgets``.
    assert callers[widgets, "list_widgets"] == {(ROUTES_PY, "list_widgets_api")}
    # A docstring naming ``db.create_widget`` is not a caller; the handler is.
    assert callers[widgets, "create_widget"] == {(ROUTES_PY, "create_widget_api")}
    # ``from routes.db import gears as store`` inside a method.
    assert callers["routes/db/gears.py", "list_gears"] == {(sync, "Syncer.run")}
    # ``import routes.database`` in a function; the comment in ``list_widgets_api`` does not count.
    assert callers["routes/database.py", "purge_widgets"] == {(sync, "purge")}
    assert all(caller[1] != "unrelated" for found in callers.values() for caller in found)


def test_entry_lists_callers_routes_hooks_and_tests(sample):
    lines = entry(sample.maps, "widgets")
    assert lines[0] == "- Created in: base schema"
    assert lines[1:3] == ["- Queries (5):", "  - `routes/database.py`: `purge_widgets`"]
    assert lines[3].startswith("  - `routes/db/widgets.py`: ")
    assert (
        "  - `netcontrol/routes/widgets.py:get_widget_api` uses `get_widget` · `GET /api/widgets/{widget_id}`" in lines
    )
    assert (
        "  - `netcontrol/routes/widgets.py:list_widgets_api` uses `list_widgets` · `GET /api/widgets`"
        " ← `api/widgets.ts:useWidgets` (used by `pages/Widgets/Page0.tsx`, `pages/Widgets/Page1.tsx`,"
        " `pages/Widgets/Page2.tsx` (+2))" in lines
    )
    assert "  - `netcontrol/widget_sync.py:Syncer.run` uses `get_widget`" in lines
    # The file named after the table first, then the test naming a query function.
    assert lines[-1] == "- Candidate tests: `tests/test_widgets.py`, `tests/test_registry.py`"
    assert entry(sample.maps, "gears")[-1] == "- Candidate tests: `tests/test_gear_sql.py`"
    assert entry(sample.maps, "orphans") == [
        "- Created in: base schema",
        "- Queries: none found (its SQL may be composed at run time)",
        "- Callers: none",
    ]


def test_long_entry_collapses_to_counts_per_file(tools):
    impact = tools.impact
    route = tools.hooks.Route
    callers = {(f"netcontrol/routes/area{n // 10}.py", f"handler_{n:02}"): ["get_widget"] for n in range(80)}
    routes = {caller: [route("GET", f"/api/widgets/{caller[1]}", caller[1], "router", ())] for caller in callers}
    queries = [("routes/db/widgets.py", f"query_{n:02}") for n in range(30)]
    long = impact.Entry("widgets", ["base schema"], queries, callers, routes, [f"tests/test_{n}.py" for n in range(9)])
    hooks = tools.hooks.Scan([], {}, [], {})
    lines = impact.entry_lines(long, {}, hooks)
    assert len("\n".join(lines).encode()) <= impact.ENTRY_LIMIT
    assert lines[1:3] == [
        "- Queries (30):",
        "  - `routes/db/widgets.py` (30): `query_00`, `query_01`, `query_02` (+27)",
    ]
    assert lines[3] == "- Callers (80 in 8 files):"
    assert lines[4].startswith("  - `netcontrol/routes/area0.py` (10): `handler_00`, ")
    assert lines[12].startswith("- Routes (80): `GET /api/widgets/handler_00`, ") and lines[12].endswith("(+74)")
    assert lines[-1].endswith("`tests/test_5.py` (+3)")
    # Past the limit even as counts: only the files with the most names.
    many = long._replace(callers={(f"netcontrol/area{n}.py", "f"): ["get_widget"] for n in range(200)}, routes={})
    lines = impact.entry_lines(many, {}, hooks)
    assert len("\n".join(lines).encode()) <= impact.ENTRY_LIMIT
    assert lines[3] == "- Callers (200 in 200 files):" and lines[10] == "  - (+194 files)"


def test_split_stays_under_limit_and_is_deterministic(tools, sample):
    builder, impact = tools.builder, tools.impact
    created = {f"{letter}table_{n:03}": ["base schema"] for letter in "aegnrt" for n in range(150)}
    python, tests = sorted(SOURCES), sorted(TESTS)
    read = sample.files.__getitem__
    first = impact.impact_maps(
        created, sample.routes, sample.hooks, python, tests, read, builder.TABLE_REF, builder.split_map
    )
    second = impact.impact_maps(
        dict(reversed(created.items())),
        reversed(sample.routes),
        sample.hooks,
        reversed(python),
        reversed(tests),
        read,
        builder.TABLE_REF,
        builder.split_map,
    )
    assert first == second
    assert len(first) > 3 and "impact/README.md" in first
    assert all(len(body.encode()) < builder.SPLIT_LIMIT for body in first.values())
    assert "| [a-c-1.md](a-c-1.md) | Tables from a to c (part 1 of " in first["impact/README.md"]


@pytest.fixture(scope="module")
def real(tools):
    builder = tools.builder
    routes = list(builder.registered_routes(builder.tracked("netcontrol/*.py"), builder.read))
    frontend = builder.tracked(builder.FRONTEND + "*.ts", builder.FRONTEND + "*.tsx")
    backend = [
        p
        for p in builder.tracked("*.py")
        if not p.startswith(("tests/", "routes/migrations/0")) and "/static/" not in p
    ]
    tables = builder.table_origins()
    maps = tools.impact.impact_maps(
        tables,
        routes,
        tools.hooks.scan(routes, frontend, builder.read),
        backend,
        builder.tracked("tests/*.py"),
        builder.read,
        builder.TABLE_REF,
        builder.split_map,
    )
    return SimpleNamespace(tables=tables, maps=maps)


def test_real_map_covers_every_table_with_bounded_entries(real, tools):
    text = "\n".join(body for name, body in real.maps.items() if not name.endswith("README.md"))
    assert sorted(re.findall(r"^## `([^`]+)`$", text, re.MULTILINE)) == sorted(real.tables)
    assert all(len(body.encode()) < tools.builder.SPLIT_LIMIT for body in real.maps.values())
    assert "\r" not in text and not re.search(r"\.(?:py|tsx?):\d", text)  # LF only, no line numbers
    # The broadest table is collapsed to about the entry limit.
    hosts = entry(real.maps, "hosts")
    assert any(line.startswith("- Callers (") and " files)" in line for line in hosts)
    assert len("\n".join(hosts).encode()) <= tools.impact.ENTRY_LIMIT + 512


def test_real_webhook_table_reaches_its_handler_route_and_hook(real):
    lines = "\n".join(entry(real.maps, "webhooks"))
    assert "`routes/db/webhooks.py`" in lines
    assert (
        "`netcontrol/routes/webhooks.py:create_webhook_api` uses `create_webhook` · `POST /api/admin/webhooks`"
        " ← `api/webhooks.ts:useCreateWebhook`" in lines
    )
    assert "`tests/test_webhooks.py`" in lines
