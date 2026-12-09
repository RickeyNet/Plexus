"""Check the feature-key and background-loop maps of the agent index against source.

No database: run with ``pytest --noconftest tests/test_agent_index_runtime.py``.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOLS = str(ROOT / "tools")


def load_tools():
    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    import agent_index_runtime
    import build_agent_index

    return build_agent_index, agent_index_runtime


def build_maps():
    """The routes and the maps for the real tree, built the way ``build()`` builds them."""
    builder, runtime = load_tools()
    frontend = [
        p
        for p in builder.tracked(builder.FRONTEND + "*.ts", builder.FRONTEND + "*.tsx")
        if not re.search(r"\.test\.tsx?$", p)
    ]
    routes = list(builder.registered_routes(builder.tracked("netcontrol/*.py"), builder.read))
    backend = builder.tracked("netcontrol/*.py", "routes/*.py")
    return routes, runtime.runtime_maps(routes, backend, frontend, builder.read, builder.one_line, builder.split_map)


@pytest.fixture(scope="module")
def tools():
    return load_tools()


@pytest.fixture(scope="module")
def real():
    return build_maps()


def feature_blocks(maps: dict[str, str]) -> dict[str, str]:
    """Key -> its block, across the ``feature-keys/`` files."""
    text = "\n".join(body for name, body in maps.items() if name.startswith("feature-keys/"))
    return {m[1]: m[2] for m in re.finditer(r"^## `([^`]+)` \([^)]*\)\n\n((?:- .*\n?)+)", text, re.MULTILINE)}


def test_feature_map_lists_every_registry_key_and_its_permissions(real):
    from netcontrol.routes import state

    _, maps = real
    blocks = feature_blocks(maps)
    assert set(blocks) == {entry["key"] for entry in state._FEATURE_CATALOG}
    for key, block in blocks.items():
        listed = re.search(r"Permissions: (.*)\.$", block.splitlines()[0])
        assert listed, block
        expected = [flag for flag in state.FEATURE_FLAGS if flag.split(".")[0] == key]
        assert sorted(re.findall(r"`([^`]+)`", listed[1])) == sorted(expected), key
        assert ("hidden by default" in block.splitlines()[0]) == (key in state.DEFAULT_HIDDEN_FEATURES), key


def test_every_route_feature_dependency_shows_its_module(real):
    routes, maps = real
    blocks = feature_blocks(maps)
    found: dict[tuple[str, str], set[str]] = {}
    for module, route in routes:
        for dep in route.dependencies:
            match = re.fullmatch(r"_?require_feature(?:_method)?\('([^']+)'\)", dep)
            if match:
                found.setdefault((match[1], module), set()).add(f"{route.method} {route.path}")
    assert found
    for (perm, module), handled in found.items():
        row = next(line for line in blocks[perm.split(".")[0]].splitlines() if line.startswith("- Routes:"))
        assert f"`{module}` {len(handled)} route" in row, (perm, module)


def test_loop_map_finds_every_loop_function(tools, real):
    builder, _ = tools
    _, maps = real
    text = maps["background-loops.md"]
    rows: dict[str, list[str]] = {}
    path = ""
    for line in text.splitlines():
        if line.startswith("## "):
            path = line[3:]
        elif line.startswith("- `"):
            rows.setdefault(path, []).append(line[3:].split("`", 1)[0])
    expected = {
        (p, name)
        for p in builder.tracked("netcontrol/*.py", "routes/*.py")
        for name in re.findall(r"^[ \t]*async def (\w+_loop)\(", builder.read(p), re.MULTILINE)
    }
    assert len(expected) > 40
    indexed = {(p, qualname.rsplit(".", 1)[-1]) for p, names in rows.items() for qualname in names}
    assert expected <= indexed, expected - indexed
    for p, names in rows.items():
        assert (ROOT / p).is_file(), p
        assert set(names) <= builder.python_definitions(p), p
    assert "**Sleeps are source expressions, not resolved values**" in text
    monitoring = next(r for r in text.splitlines() if r.startswith("- `_monitoring_poll_loop`"))
    assert "`netcontrol/app.py:lifespan`" in monitoring


def test_maps_do_not_depend_on_hash_order(real):
    """A child with another hash seed writes the same maps (sets are sorted before output)."""
    _, maps = real
    env = dict(os.environ, PYTHONHASHSEED="12345")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == maps


# ── Synthetic sources ─────────────────────────────────────────────────────


def python(runtime, files: dict[str, str]):
    sources = {path: dedent(text) for path, text in files.items()}
    return runtime.python_files(list(sources), sources.__getitem__)


def test_waits_reads_sleep_and_timeout_source_text(tools):
    _, runtime = tools
    text = dedent(
        """
        async def poll_loop():
            while True:
                try:
                    await asyncio.sleep(state.CONFIG["poll_interval_seconds"])
                except Exception:
                    await asyncio.sleep(
                        60
                    )
                await asyncio.wait_for(event.wait(), timeout=interval * 2)
                await asyncio.wait_for(queue.get(), 5)

                def helper():
                    time.sleep(999)
        """
    )
    func = ast.parse(text).body[0]
    assert runtime.waits(text, func) == ['state.CONFIG["poll_interval_seconds"]', "60", "interval * 2", "5"]


def test_loop_start_sites_resolve_imports_methods_and_labels(tools):
    builder, runtime = tools
    py = python(
        runtime,
        {
            "netcontrol/app.py": """
                from netcontrol.worker import collect_loop
                from netcontrol import other

                async def lifespan(app):
                    tasks = [asyncio.create_task(loop()) for loop in (collect_loop,)]
                    supervise_task(asyncio.ensure_future(other.flush_loop()), "example flush")
            """,
            "netcontrol/worker.py": '''
                async def collect_loop():
                    """Collect the example records every minute."""
                    while True:
                        await asyncio.sleep(INTERVAL)

                class Listener:
                    async def _accept_loop(self):
                        await self._accept_loop_inner()

                    def start(self):
                        self.task = asyncio.create_task(self._accept_loop())
            ''',
            "netcontrol/other.py": """
                async def flush_loop():
                    await asyncio.sleep(FLUSH_SECONDS)

                async def _prune_loop():
                    await asyncio.sleep(60)

                def start():
                    asyncio.create_task(_prune_loop(), name="other-prune")
            """,
            "routes/third.py": """
                async def _prune_loop():
                    await asyncio.sleep(3600)

                async def fetch():
                    while True:
                        await asyncio.sleep(delay)

                async def pump():
                    while True:
                        await asyncio.sleep(5)

                def begin():
                    supervise_task(asyncio.create_task(_prune_loop()), "third prune")
                    asyncio.create_task(pump())
                    return fetch()
            """,
        },
    )
    rows = {
        (block.split("\n", 1)[0], line.split("`")[1]): line
        for block in runtime.background_loops(py, builder.one_line).split("\n## ")[1:]
        for line in block.splitlines()
        if line.startswith("- `")
    }
    assert set(rows) == {
        ("netcontrol/worker.py", "collect_loop"),
        ("netcontrol/worker.py", "Listener._accept_loop"),
        ("netcontrol/other.py", "flush_loop"),
        ("netcontrol/other.py", "_prune_loop"),
        ("routes/third.py", "_prune_loop"),
        ("routes/third.py", "pump"),  # a sleeping ``while True`` started as a task; ``fetch`` is not one
    }
    collect = rows["netcontrol/worker.py", "collect_loop"]
    assert ": Collect the example records every minute." in collect
    assert "started: `netcontrol/app.py:lifespan` · sleeps: `INTERVAL`" in collect
    assert "`netcontrol/worker.py:Listener.start`" in rows["netcontrol/worker.py", "Listener._accept_loop"]
    assert "(supervise_task `example flush`)" in rows["netcontrol/other.py", "flush_loop"]
    assert "`netcontrol/other.py:start` (task name `other-prune`)" in rows["netcontrol/other.py", "_prune_loop"]
    assert "`routes/third.py:begin` (supervise_task `third prune`)" in rows["routes/third.py", "_prune_loop"]
    assert "other-prune" not in rows["routes/third.py", "_prune_loop"]


def test_feature_map_reads_registry_gates_and_mismatches(tools):
    builder, runtime = tools
    py = python(
        runtime,
        {
            "netcontrol/routes/state.py": """
                _FEATURE_CATALOG = [
                    # Widgets: read with widgets, change with widgets.write (docs/widgets.md).
                    {"key": "widgets", "label": "Widgets", "gateable": True, "writable": True,
                     "visible_in_nav": True, "extra_keys": ["approve"]},
                    {"key": "gadgets", "label": "Gadgets", "gateable": True, "writable": True, "visible_in_nav": True},
                    {"key": "aliases", "label": "Aliases", "gateable": False, "writable": False, "visible_in_nav": True},
                ]
                DEFAULT_HIDDEN_FEATURES = ["gadgets"]
            """,
            "netcontrol/widgets.py": """
                WIDGET_APPROVE_FEATURE = "widgets.approve"

                def approve(features):
                    if WIDGET_APPROVE_FEATURE not in features:
                        raise PermissionError

                async def check(request):
                    return await _has_feature(request, "widgets")

                register(Tool(name="example", features=("gadgets",)))
                router = APIRouter(dependencies=[Depends(require_feature("ignored-here"))])
            """,
        },
    )
    routes = [
        (
            "netcontrol/routes/widgets.py",
            runtime.Route("GET", "/api/widgets/{id}", "get_widget", "router", ("require_feature_method('widgets')",)),
        )
    ]
    frontend = {
        runtime.FRONTEND + "components/Sidebar.tsx": """
            const NAV = [
              { label: 'Widgets', to: '/widgets', feature: 'widgets' },
              { label: 'Gizmos', to: '/gizmos', feature: ['gizmos'] },
              { label: 'Aliases', to: '/aliases', feature: [...WIDGET_KEYS], visKey: 'aliases' },
              // { label: 'Old', to: '/old', feature: 'commented-out' },
            ];
        """,
        runtime.FRONTEND + "lib/keys.ts": "export const WIDGET_KEYS = ['widgets', 'gadgets'];\n",
        runtime.FRONTEND + "pages/Widgets/Widgets.tsx": """
            const TABS = [{ key: 'approvals', label: 'Approvals', feature: 'widgets.approve' }];
            const canEdit = canWriteFeature('gadgets', auth);
        """,
    }
    maps = runtime.feature_keys(
        routes, py, list(frontend), lambda path: dedent(frontend[path]), builder.one_line, builder.split_map
    )
    blocks = feature_blocks(maps)
    assert set(blocks) == {"widgets", "gadgets", "aliases"}
    widgets = blocks["widgets"]
    assert "Permissions: `widgets`, `widgets.write`, `widgets.approve`." in widgets
    assert "- Note: Widgets: read with widgets, change with widgets.write (docs/widgets.md)." in widgets
    assert "- Routes: `netcontrol/routes/widgets.py` 1 route `/api/widgets` (`require_feature_method`)" in widgets
    assert "`WIDGET_APPROVE_FEATURE` (`widgets.approve`)" in widgets
    assert "`approve` (`widgets.approve`)" in widgets and "`check`" in widgets
    assert "nav `/widgets`" in widgets and "tab `approvals` (`widgets.approve`)" in widgets
    assert "nav `/aliases`" in widgets  # through the ``...WIDGET_KEYS`` spread
    assert "hidden by default" in blocks["gadgets"] and "`(module)`" in blocks["gadgets"]
    assert "nav `/aliases` visibility" in blocks["aliases"]
    assert "commented-out" not in "".join(maps.values()) and "ignored-here" not in "".join(maps.values())
    check = maps["feature-keys/check.md"]
    assert "- `gizmos` is checked in `components/Sidebar.tsx` (nav `/gizmos`) but is not in `FEATURE_FLAGS`." in check
    assert "- `gadgets.write` is in `FEATURE_FLAGS` but no route dependency or backend check uses it." in check
    assert "`widgets.write`" not in check and "`widgets.approve`" not in check and "aliases" not in check


if __name__ == "__main__":
    print(json.dumps(build_maps()[1], ensure_ascii=True))
