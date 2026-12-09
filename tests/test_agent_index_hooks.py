"""Check the hook-endpoints map: URL evaluation on small samples, and the real map against registered routes.

No database: run with ``pytest --noconftest tests/test_agent_index_hooks.py``.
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

# Measured on the tree when the map was added: 1072 requests, none unresolved, 1068 matched.
RESOLVED_FLOOR = 0.98
MATCHED_FLOOR = 0.97


@pytest.fixture(scope="module")
def tools():
    sys.path.insert(0, TOOLS)
    try:
        import agent_index_hooks
        import build_agent_index

        yield SimpleNamespace(hooks=agent_index_hooks, builder=build_agent_index)
    finally:
        sys.path.remove(TOOLS)


@pytest.fixture(scope="module")
def real(tools):
    """The scan of the real tree, with the registered routes it was matched to."""
    builder = tools.builder
    routes = list(builder.registered_routes(builder.tracked("netcontrol/*.py"), builder.read))
    frontend = builder.tracked(builder.FRONTEND + "*.ts", builder.FRONTEND + "*.tsx")
    return SimpleNamespace(routes=routes, frontend=frontend, scan=tools.hooks.scan(routes, frontend, builder.read))


SAMPLES = {
    "api/client.ts": """
        const API_BASE = '/api';

        export async function apiRequest<T = unknown>(endpoint: string, options: ApiRequestOptions = {}): Promise<T> {
          const { method = 'GET', ...rest } = options;
          const res = await fetch(`${API_BASE}${endpoint}`, { ...rest, method });
          return (await res.json()) as T;
        }

        export function queryString(params: object): string {
          const search = new URLSearchParams(params as Record<string, string>).toString();
          return search ? `?${search}` : '';
        }
    """,
    "api/customData.ts": """
        import { apiRequest } from './client';

        /** Failures carry the structured detail. */
        export async function detailRequest<T>(endpoint: string, options?: Parameters<typeof apiRequest>[1]): Promise<T> {
          return await apiRequest<T>(endpoint, options);
        }
    """,
    "api/widgets.ts": """
        import { useMutation, useQuery } from '@tanstack/react-query';

        import { apiRequest, queryString } from './client';
        import { detailRequest } from './customData';

        const BASE = '/widgets';
        const KIND_PATHS: Record<string, string> = { gear: 'widgets/gears', bolt: 'widgets/bolts' };

        export function useWidgets(filter: { site?: string }) {
          return useQuery({
            queryKey: ['widgets', filter],
            queryFn: ({ signal }) => apiRequest(`${BASE}${queryString(filter)}`, { signal }),
          });
        }

        export function useWidget(id: number) {
          return useQuery({
            queryKey: ['widget', id],
            queryFn: ({ signal }) => apiRequest<{ ok: boolean; name: string }>(`/widgets/${id}?full=true`, { signal }),
          });
        }

        export function useSaveWidget() {
          return useMutation({
            mutationFn: ({ id, data }: { id: number | null; data: unknown }) =>
              detailRequest(id === null ? '/widgets' : `/widgets/${id}`, {
                method: id === null ? 'POST' : 'PUT',
                body: data,
              }),
          });
        }

        function useRemove(path: string) {
          return useMutation({ mutationFn: (id: number) => detailRequest(`${path}/${id}`, { method: 'DELETE' }) });
        }

        export const useDeleteWidget = () => useRemove(BASE);
        export const useDeleteGadget = () => useRemove('/gadgets');

        export function useKindList(kind: string) {
          return useQuery({
            queryKey: ['kind', kind],
            queryFn: ({ signal }) => detailRequest('/' + KIND_PATHS[kind], { signal }),
          });
        }

        export function widgetExportUrl(siteId: number | null): string {
          return `/api/widgets/export${siteId ? `?site_id=${siteId}` : ''}`;
        }

        export async function streamWidgets(siteId: number): Promise<void> {
          await fetch(`/api/widgets/sites/${encodeURIComponent(siteId)}/stream`, { method: 'POST' });
        }

        export function useAnyPath(path: string) {
          return useQuery({ queryKey: [path], queryFn: ({ signal }) => apiRequest(path, { signal }) });
        }

        export function useRetired() {
          return useQuery({ queryKey: ['retired'], queryFn: ({ signal }) => apiRequest('/retired-widgets', { signal }) });
        }

        function statsPath(id: number, refresh = false): string {
          if (refresh) {
            return `/widgets/${id}/stats/refresh`;
          }
          return `/widgets/${id}/stats`;
        }

        export function useWidgetStats(id: number) {
          return useQuery({ queryKey: ['stats', id], queryFn: ({ signal }) => apiRequest(statsPath(id), { signal }) });
        }

        export function useRefreshWidgetStats() {
          return useMutation({ mutationFn: (id: number) => apiRequest(statsPath(id, true), { method: 'POST' }) });
        }

        export function useStatsEither(id: number, refresh: boolean) {
          return useQuery({ queryKey: ['either', id], queryFn: () => apiRequest(statsPath(id, refresh)) });
        }

        function exportPath(all?: boolean): string {
          if (!all) return '/widgets/export';
          return '/widgets/export/all';
        }

        export const useExport = () => useQuery({ queryKey: ['export'], queryFn: () => apiRequest(exportPath()) });
    """,
    "pages/Widgets/WidgetsPage.tsx": """
        import { apiRequest } from '@/api/client';
        import { useWidgets } from '@/api/widgets';

        export function WidgetsPage() {
          const { data } = useWidgets({});
          const csv = `/api/widgets/${data?.id}/csv`;
          const signOut = () => apiRequest('/auth/logout', { method: 'POST' });
          return <a href={csv} onClick={signOut}>CSV</a>;
        }
    """,
}

SAMPLE_ROUTES = [
    ("GET", "/api/widgets", "list_widgets"),
    ("GET", "/api/widgets/export", "export_widgets"),
    ("GET", "/api/widgets/{widget_id}", "get_widget"),
    ("POST", "/api/widgets", "create_widget"),
    ("PUT", "/api/widgets/{widget_id}", "update_widget"),
    ("DELETE", "/api/widgets/{widget_id}", "delete_widget"),
    ("GET", "/api/widgets/gears", "list_gears"),
    ("GET", "/api/widgets/bolts", "list_bolts"),
    ("POST", "/api/widgets/sites/{site_id}/stream", "stream_site"),
    ("GET", "/api/widgets/{widget_id}/csv", "widget_csv"),
    ("GET", "/api/widgets/{widget_id}/stats", "widget_stats"),
    ("POST", "/api/widgets/{widget_id}/stats/refresh", "refresh_stats"),
    ("POST", "/api/auth/logout", "logout"),
    ("GET", "/{path:path}", "spa"),  # the SPA catch-all serves no API call
]


@pytest.fixture(scope="module")
def sample(tools):
    files = {SRC + name: dedent(text) for name, text in SAMPLES.items()}
    routes = [
        ("netcontrol/routes/example.py", tools.hooks.Route(method, path, handler, "router", ()))
        for method, path, handler in SAMPLE_ROUTES
    ]
    return tools.hooks.scan(routes, sorted(files), files.__getitem__)


def rows_of(scan, module: str) -> dict[str, list[tuple[str, str, bool, tuple[str, ...]]]]:
    return {
        row.name: [(r.method, r.path, r.resolved, r.handlers) for r in row.requests]
        for row in scan.rows
        if row.module == SRC + module
    }


def served(handler: str) -> tuple[str, ...]:
    return (f"netcontrol/routes/example.py:{handler}",)


def test_url_patterns_resolve_to_handlers(sample):
    rows = rows_of(sample, "api/widgets.ts")
    # A module constant and a query-string builder: the query is dropped.
    assert rows["useWidgets"] == [("GET", "/api/widgets", True, served("list_widgets"))]
    # A template parameter, a literal query string and a generic with `;` inside.
    assert rows["useWidget"] == [("GET", "/api/widgets/{id}", True, served("get_widget"))]
    # A ternary URL pairs with the ternary method on the same condition.
    assert rows["useSaveWidget"] == [
        ("POST", "/api/widgets", True, served("create_widget")),
        ("PUT", "/api/widgets/{id}", True, served("update_widget")),
    ]
    # A private helper building the URL from a literal its callers pass.
    assert rows["useDeleteWidget"] == [("DELETE", "/api/widgets/{id}", True, served("delete_widget"))]
    assert rows["useDeleteGadget"] == [("DELETE", "/api/gadgets/{id}", True, ())]
    # An object lookup expands to each value; a literal segment beats a route parameter.
    assert rows["useKindList"] == [
        ("GET", "/api/widgets/gears", True, served("list_gears")),
        ("GET", "/api/widgets/bolts", True, served("list_bolts")),
    ]
    # `fetch` takes the URL as written, `encodeURIComponent` keeps the parameter.
    assert rows["streamWidgets"] == [("POST", "/api/widgets/sites/{siteId}/stream", True, served("stream_site"))]
    # A link builder: no request, a GET route serves the URL.
    assert rows["widgetExportUrl"] == [("", "/api/widgets/export", True, served("export_widgets"))]
    # A URL from an exported function's own parameter cannot be read.
    assert rows["useAnyPath"] == [("GET", "path", False, ())]
    # No route serves it, and the SPA catch-all does not count.
    assert rows["useRetired"] == [("GET", "/api/retired-widgets", True, ())]
    assert "useRemove" not in rows and "BASE" not in rows
    assert sample.helpers == {SRC + "api/client.ts": ["apiRequest"], SRC + "api/customData.ts": ["detailRequest"]}


def test_if_on_a_parameter_picks_the_returns_a_call_reaches(sample):
    rows = rows_of(sample, "api/widgets.ts")
    # A missing argument takes its default; a literal argument picks its branch.
    assert rows["useWidgetStats"] == [("GET", "/api/widgets/{id}/stats", True, served("widget_stats"))]
    assert rows["useRefreshWidgetStats"] == [("POST", "/api/widgets/{id}/stats/refresh", True, served("refresh_stats"))]
    # `if (!x)` with no argument and no default: undefined, so the guard holds.
    assert rows["useExport"] == [("GET", "/api/widgets/export", True, served("export_widgets"))]
    # A value the scanner cannot read keeps every return.
    assert sorted(rows["useStatsEither"]) == [
        ("GET", "/api/widgets/{id}/stats", True, served("widget_stats")),
        ("GET", "/api/widgets/{id}/stats/refresh", True, ()),
    ]


def test_calls_and_literals_outside_api_and_consumers(sample):
    outside = {(row.module.removeprefix(SRC), row.name): row.requests for row in sample.outside}
    page = outside["pages/Widgets/WidgetsPage.tsx", "WidgetsPage"]
    assert [(r.method, r.path, r.handlers) for r in page] == [
        ("POST", "/api/auth/logout", served("logout")),
        ("", "/api/widgets/{id}/csv", served("widget_csv")),
    ]
    assert sample.consumers[SRC + "api/widgets.ts", "useWidgets"] == [SRC + "pages/Widgets/WidgetsPage.tsx"]


def test_rendered_map_lists_rows_missing_routes_and_totals(tools, sample):
    blocks, areas = tools.hooks.hook_blocks(sample, lambda directory: "pages-other")
    text = "\n".join(line for _, (_, lines) in blocks for line in lines)
    assert (
        "- `useSaveWidget`: `POST /api/widgets` → `netcontrol/routes/example.py:create_widget`;"
        " `PUT /api/widgets/{id}` → `netcontrol/routes/example.py:update_widget`" in text
    )
    assert "- `useWidgets`: `GET /api/widgets` → `netcontrol/routes/example.py:list_widgets`" in text
    assert "· used by `pages/Widgets/WidgetsPage.tsx`" in text
    assert "- `useAnyPath`: `GET` unresolved: `path`" in text
    missing = next(lines for _, (heading, lines) in blocks if heading == "No registered route")
    assert "- `api/widgets.ts` `useRetired`: `GET /api/retired-widgets`" in missing
    assert set(areas) >= {"outside-api", "no-route", "app"}


def test_render_drops_queries_and_keeps_path_parameters(tools):
    hooks = tools.hooks
    param = hooks.Param
    assert hooks.render(("/x/", param("id"), "/y?full=true")) == ("/x/{id}/y", True)
    assert hooks.render(("/x", param("qs"))) == ("/x", True)  # a value glued to a segment is a query
    assert hooks.render(("/x", param("query"), "&", param("more"))) == ("/x", True)
    assert hooks.render((param("path"),)) == ("{path}", False)
    assert hooks.render(("/", param("kind"), "/items")) == ("/{kind}/items", False)


def test_matched_handlers_are_registered_routes_of_that_method(real):
    registered = {(route.method, f"{module}:{route.handler}") for module, route in real.routes}
    handlers = {handler for _, handler in registered}
    checked = 0
    for row in [*real.scan.rows, *real.scan.outside]:
        for request in row.requests:
            for handler in request.handlers:
                if request.method:
                    assert (request.method, handler) in registered, (row.module, row.name, request)
                else:  # a link: "METHOD file:function" when no GET route serves it
                    method, _, name = handler.rpartition(" ")
                    assert (method or "GET", name) in registered, (row.module, row.name, request)
                assert handler.rpartition(" ")[2] in handlers
                checked += 1
    assert checked > 500


def test_every_api_module_that_sends_a_request_is_mapped(tools, real):
    mapped = {row.module for row in real.scan.rows} | set(real.scan.helpers)
    calling = re.compile(r"(?<![\w$.])(?:apiRequest|detailRequest|fetch)\s*[<(]")
    expected = [
        path
        for path in real.frontend
        if tools.hooks.is_api_module(path) and calling.search(tools.hooks.mask(tools.builder.read(path)))
    ]
    assert len(expected) > 60
    assert sorted(set(expected) - mapped) == []


def test_resolved_and_matched_shares_stay_above_floor(tools, real):
    counts = tools.hooks.stats(real.scan)
    assert counts["calls"] > 500
    resolved = (counts["calls"] - counts["unresolved"]) / counts["calls"]
    matched = counts["matched"] / counts["calls"]
    assert resolved >= RESOLVED_FLOOR, counts
    assert matched >= MATCHED_FLOOR, counts


def test_map_is_deterministic(tools, real):
    builder, hooks = tools.builder, tools.hooks
    first = hooks.hook_endpoints(real.routes, real.frontend, builder.read, builder.frontend_area, builder.split_map)
    second = hooks.hook_endpoints(
        list(reversed(real.routes)),
        list(reversed(real.frontend)),
        builder.read,
        builder.frontend_area,
        builder.split_map,
    )
    assert first == second
    assert "hook-endpoints/README.md" in first
    assert all(len(body.encode()) < builder.SPLIT_LIMIT for body in first.values())
