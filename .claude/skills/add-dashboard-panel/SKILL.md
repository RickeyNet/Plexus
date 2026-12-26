---
name: add-dashboard-panel
description: Use when adding or changing a Plexus Dashboard panel, tile, count, Needs attention row, setup guide step, Integrations card, or the freshness and Refresh header.
---

# Add or change a Dashboard panel

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- The change-existing-ui and add-frontend-page skills: styling, states,
  gating, hooks and tests. This skill adds only what is Dashboard-specific.
- `agent-index/frontend/overview.md`: "Permissions and feature gating",
  "Tests (vitest)" (`agent-index/generated/sections/frontend-overview.md`).
- Rules: `netcontrol/static/frontend/CLAUDE.md`.
- Code: `src/pages/Dashboard/` (`Dashboard.tsx` places every panel),
  `src/api/dashboard.ts`, `netcontrol/scoped_dashboard.py`,
  `netcontrol/dashboard_checks.py`, `netcontrol/routes/dashboards.py`.

## Steps

1. Place it: render the panel in `Dashboard.tsx`; a chart panel is a
   `lazy` import in `Suspense` with `PanelSkeleton`. Needs attention rows
   live in `criticalIssues.ts`, setup steps and `PanelKey` in
   `setupGuide.ts` (`SETUP_LINKS`), Integrations cards in
   `integrationCards.ts`. Pure logic goes in a `.ts` file with a test.
2. Data: devices, groups, alerts and topology come from `useDashboard`
   (`GET /api/dashboard`); pass them down. Other data is one hook in
   `src/api/dashboard.ts` with `refetchInterval: DASHBOARD_REFRESH_MS`.
3. Refresh: `DataFreshness` refetches every active query, so the panel's
   query must be mounted. Keep a failed refetch showing the old data.
4. Counts: every count is a `CountLink` to exactly what it counted. Build
   the target in `dashboardLinks.ts`; a filter is a query param (`?devices=`,
   `?group=`, `?backups=`) read back with `useParamFilter` and the same
   parser, plus an `ISSUE_ANCHORS` anchor. Respect `dashboardLinkAccess`.
5. States: not set up is `hidden` in `panelVisibility` (the Not set up yet
   card, nothing mounted); empty uses `PanelEmpty` or `PanelRangeEmpty`;
   errors use `QueryError`.
6. Gating: no feature means `absent`; skip the request. Server side, a new
   key of the payload goes in `DASHBOARD_KEY_FEATURES` and in
   `scoped_dashboard_data` so a group-scoped user sees only their groups;
   a separate route uses `@scoped` and `group_filter`.
7. A remembered view uses `safeGet` and `safeSet` (`plexus.dashboard.<name>`).
8. Performance: the page loads at open and every minute. `_build_dashboard`
   is cached and gathered in parallel; add a bounded aggregate query, no
   per-row query. See the fix-performance-issue skill.
9. Tests: the co-located `*.test.ts` in `src/pages/Dashboard/`;
   `tests/test_dashboard_topology.py`, `tests/test_dashboard_checks.py`,
   `tests/test_object_scope_features.py` for the API and its gating.
10. Docs: `docs/dashboard.md` and the `PageHelp` text in `Dashboard.tsx`
    (the write-user-docs skill); a CHANGELOG line starting `Dashboard:`.

Finish: `python tools/verify.py` (it rebuilds the agent index).
