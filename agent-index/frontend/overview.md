# Frontend overview

Read this when you touch anything under `netcontrol/static/frontend/` or `netcontrol/static/css/style.css`:
where code goes, how data is fetched and cached, how routes/tabs/permissions work, how it is styled,
linted and tested, and the recipes for the common changes. The reusable components and hooks are in
[shared-ui.md](shared-ui.md); backend topics are in [../backend/app-and-auth.md](../backend/app-and-auth.md) (endpoints, feature keys) and the other `../backend/` guides, test/CI detail in
[../testing-and-ci.md](../testing-and-ci.md).

Generated lists (do not repeat them here): every source file with its one-line purpose
[../generated/frontend-files/](../generated/frontend-files/README.md), every route in `App.tsx`
[../generated/frontend-routes.md](../generated/frontend-routes.md), every test file
[../generated/test-files/](../generated/test-files/README.md). They say *what exists*; this file says *how it fits*.
No `generated/` folder? Run `python tools/build_agent_index.py` first.

## Stack

React 19, TypeScript (strict), Vite 8 (rolldown), `react-router` 8 (imported as `react-router`, not
`react-router-dom`), TanStack Query 5, ECharts 6, vis-network, CodeMirror (`@uiw/react-codemirror`),
`@tanstack/react-virtual`, vitest 5. No form library, no global store, no CSS framework.
Long-form conventions: `FRONTEND_STYLE.md` (repo root; partly stale, see Gotchas).

## Layout (`netcontrol/static/frontend/`)

| Path | What belongs there |
|---|---|
| `src/main.tsx` | Root render: imports `../../css/style.css`, `initAppearance()`, `watchUserInput()`, `createAppQueryClient()`, `startEarlyLoads()`; providers `QueryClientProvider > TimeRangeProvider > BrowserRouter > DialogProvider > AddSourceProvider > App` |
| `src/App.tsx` | Auth gate (`useAuthStatus` -> `<Login>` or shell), session-expiry wiring, shell (`Sidebar`, or `TopBar` when `useNewUi()` is true; breadcrumb, `TimeRangeBar`, `UpdateBanner`), the one `<Routes>` block inside `ErrorBoundary` + `Suspense` |
| `src/api/` | One module per backend domain: response `interface`s, query-key factory, `use<X>` query hooks, `useCreate<X>`/`useUpdate<X>`/`useDelete<X>` mutations. `client.ts` is the only fetch wrapper |
| `src/components/` | Cross-page UI building blocks (catalogue: [shared-ui.md](shared-ui.md)). Pure logic split out of a component lives beside it as `*.ts` (`navVisibility.ts`, `menuNav.ts`, `modalFocus.ts`) because component files may only export components |
| `src/lib/` | Cross-page non-UI helpers and hooks (formatters, tab/path logic, gating, `use*` hooks, ECharts wrapper) |
| `src/pages/<Module>/` | One folder per page: `<Module>.tsx` (named export), one file per non-trivial tab/modal, pure helpers in `helpers.ts` or a named `*.ts`, page-local hooks (`hooks.ts`). `Lab.tsx`, `TopologyCanvas.tsx` are grandfathered top-level files |
| `vite.config.ts` | `@` -> `src` alias, vendor chunk groups (react, echarts, vis-network, codemirror), echarts embed asset, dev proxy `/api` `/static` `/ws` -> `PLEXUS_BACKEND_URL` (default `http://127.0.0.1:8080`), port 5173 |
| `vite.viewer.config.ts` | Second build: `src/pages/Topology/viewerLayout.ts` as IIFE `dist/viewer-layout.js` for the standalone topology HTML export |
| `eslint.config.js`, `tsconfig.json`, `scripts/audit-gate.mjs` + `audit-allowlist.json` | Lint, types, npm-audit gate |
| `dist/` | Build output served by FastAPI from `/`. Never edit |

Imports: `@/…` for anything outside the current folder, `./x` for siblings; no barrel ~~`index.ts`~~;
named exports only (no `export default`).

## API layer

Which hook calls a URL, and which handler serves it: grep `agent-index/generated/hook-endpoints/`.

### `src/api/client.ts`
- `apiRequest<T>(endpoint, { method, body, headers, signal, … })`: prefixes `/api`, `credentials: 'include'`,
  `Accept: application/json`; JSON-encodes object bodies (`FormData`/string pass through); adds
  `X-CSRF-Token` on POST/PUT/PATCH/DELETE; adds `X-Plexus-User-Idle` (`USER_IDLE_HEADER`, seconds since
  last input from `lib/userActivity`) so background polls do not keep a session alive.
- Non-2xx throws `ApiError(status, body, message)`; message from `errorMessage(body)` which reads the
  app envelope `{ok:false, error:{code,message}}` or FastAPI `{detail}` (422 arrays flattened by `formatErrorDetail`).
- A 403 `csrf_error` on a mutation refreshes the token from `/auth/status` and resends once.
- A 401 (except on `/auth/login`, `/auth/status`) probes `/auth/status` once (shared promise); only a
  really dead session trips the latch, clears the token and calls the handler `App` registered with
  `setSessionExpiredHandler` (invalidates `['auth','status']` -> login screen). `App` calls
  `resetSessionExpiryFlag()` on the unauthenticated->authenticated transition only.
- CSRF token is cached by `authStatusQueryOptions` (`api/auth.ts`) via `setCsrfToken`; you never touch it.
- `queryString(params)` builds `?a=1&b=x`, dropping undefined/null/''. `ReadOptions` = `{ signal }`.
- Structured errors: `detailRequest` / `toCustomDataError` / `CustomDataError` in `api/customData.ts`
  carry `fields`, `affected`, `line` from `detail`; `serverFieldErrors(err)` (`lib/serverFieldErrors.ts`) reads per-field messages from either.

### Module conventions (model: `api/certificates.ts`)
- Types: exported `interface` per response, `field?:` / `| null` honest about absence, string unions for statuses.
- Query keys: an array starting with the resource name. Newer modules export a key factory:
  `certificateKeys = { all: ['certificates'], list: (hostId) => ['certificates','list',hostId], detail: (id) => […], settings: ['admin','certificates','settings'] }`.
  Older modules inline literal keys (`['deployments']`, `['deployment', id]`). Auth is `['auth','status']`.
- Queries: `useQuery({ queryKey, queryFn: ({ signal }) => apiRequest(url, { signal }), enabled: id != null })`.
  Always pass `signal` (leaving the page aborts; `api/querySignal.test.ts` covers it). Gate feature-only
  APIs with `enabled: canUseFeature(f, auth)` so users without the feature never call them.
- Mutations: `useMutation({ mutationFn, onSuccess: () => qc.invalidateQueries({ queryKey: keys.all }) })`;
  invalidate the prefix that covers every affected list/detail. Errors are surfaced to the caller, never swallowed.
- Reuse another module's hook for shared lookups (identical key = shared cache), e.g. `useInventoryGroups`,
  `useCredentials` from `api/compliance.ts`. Grep `src/api` before writing a new hook.
- Query client defaults (`lib/queryClient.ts`): `retry: 1`, `refetchOnWindowFocus: false` (auth status overrides to true),
  `staleTime: 30s`, mutation `gcTime` 1s (`MUTATION_GC_MS`, request bodies can hold secrets). `clearSessionCaches`
  runs on sign-out / user switch. `refetchInterval` only for real polling, with a one-line reason.
- WebSockets: `useJobSocket(path, handlers)` (`lib/useJobSocket.ts`) or `<JobStreamModal wsPath>`; never a hand-rolled `new WebSocket`.

## Routing

- All routes live in `App.tsx` `<Routes>`. Pages are lazy: `pageLoaders` (`lib/pageLoaders.ts`) holds each
  `import()`; `App.tsx` wraps it `lazy(() => pageLoaders.x().then(m => ({ default: m.X })))`; the sidebar calls
  `prefetchRoute(path)` on hover via `ROUTE_TO_PAGE` in the same file.
- Lazy sub-components inside a page: `lazyNamed(() => import('./FlowTab'), 'FlowTab')` (`lib/lazyNamed.ts`).
- Tabbed pages use one route with optional segments: `/compliance/:tab?`, `/monitoring/:tab?/:sub?`.
- A detail page inside a tabbed section (`/monitoring/alerts/:alertId`, `AlertDetail`) is its own route; its static
  prefix outranks the tab route. Add its path pattern to `DETAIL_ROUTES` in `lib/pageLoaders.ts` (early load) and
  a pattern branch in `breadcrumbTrail` (`lib/breadcrumbs.ts`), as `/devices/*` has. A static path under the same
  prefix (the old `/monitoring/alerts/vendor`, now a `MOVED_MONITORING_PATHS` redirect) outranks the `:alertId`
  route, and the detail patterns match numeric ids only.
- Retired paths stay alive as `<Route path="/old" element={<Navigate to="/new/tab" replace />} />`, or
  `<PathRedirect to="/new/tab" />` (`components/PathRedirect.tsx`) to keep the old link's query string and hash
  (the Monitoring views that became sub-tabs: `MOVED_MONITORING_PATHS` in `pages/Monitoring/monitoringTabs.ts`);
  catch-all `*` -> `/`. Delegator (`Jobs.tsx`) maps several top-level paths to its tabs itself.
- Breadcrumb labels: `LABELS` in `lib/breadcrumbs.ts` (`breadcrumbTrail`), not `App.tsx`. `/page/<tab>` falls back to `/page`.
- Sidebar and top bar (`navSections.ts` folds Help and plugin pages into Settings): `NAV` in `components/navItems.tsx`, read through `useVisibleNav()`: Dashboard, groups Assets / Observe / Change, then Help, Settings;
  plugin pages are inserted before Settings. Each entry `{ label, icon, to, feature?, altFeature?, visKey? }`.
- Metric time range bar shows only on `/`, `/dashboards*`, `/devices/*`, `/network-tools/traffic*` (`hasTimeRange` in `lib/timeRangeMap.ts`); read it with `useTimeRange()` (`lib/timeRange-context.ts`). On those pages only, the range is `?range=` in the URL (a preset or `YYYY-MM-DD..YYYY-MM-DD`): `rangeQuery` for chart endpoints (`range` or `start`/`end`), `clampPreset` for views that end now. `?compare=previous` (same context, `compare`; toggle only where `comparesOn`): a query hook takes `compare` and returns `previous` (`usePreviousPeriod`), and the chart merges it with `compareSeries` (`lib/compare.ts`).

### Tabs in the URL
- `const [tab, selectTab] = usePathTab(base, TAB_KEYS, defaultTab, allowed?, nested?)` (`lib/usePathTab.ts`):
  `/page` = default tab, `/page/<tab>` others; rewrites (replace) unknown tabs, disallowed tabs, legacy `?tab=`.
  Pure logic: `resolvePathTab` / `pathForTab` / `tabFromPath` in `lib/tabPath.ts` (unit-tested).
- Gated tabs: `TABS: { key, label, feature }[]`; `shownTabs = visibleTabs(TABS, auth)`; pass `shownTabs` to
  `<TabBar>` and `auth ? shownTabs.map(t => t.key) : undefined` as `allowed` (see `pages/Compliance/Compliance.tsx`).
- Sub-tabs: parent passes `nested: ['configure']`; the child calls `usePathTab('/monitoring/configure', …)`
  and renders `<TabBar size="sm">`. Examples: Monitoring Configure, Network Tools Traffic, Configuration Backups, Settings.
  The default tab may be nested (Monitoring Devices: `/monitoring` shows its first sub-tab, `/monitoring/devices/<sub>`
  the others; a sub-tab resolver on a path outside its base leaves the URL to the page). Monitoring's Devices, Alerts,
  Events and Availability & SLA share `MonitoringSubTabs` (sub-tab row, one-line description, lazy panels; lists in
  `monitoringTabs.ts`). An old URL a query or hash must reroute (the integrations once at
  `/monitoring/availability?source=...`) is sent on by the parent view (`legacyIntegrationsLink` in
  `pages/Dashboard/sourceHealth.ts`, rendered as `<Navigate replace>` in `AvailabilityViewsTab`).
- Non-navigation toggles (list/canvas, open/resolved) are `<SegmentedControl>` + local state, not tabs.

## Permissions and feature gating (UI side only; the server enforces)

- `useAuthStatus()` -> `AuthStatus`: `role` (`'admin'`…), `feature_access` (feature keys plus `<feature>.write`),
  `feature_visibility_hidden` (admin-hidden), `object_scope` (`restricted`, `write_group_ids`, `read_only`),
  `must_change_password`, `idle_timeout_seconds`. `useIsAdmin()` for admin-only UI.
- Visibility rules (`components/navVisibility.ts` `isNavItemVisible`): hidden globally -> never; no feature -> always;
  admin -> yes; else any listed feature in `feature_access` (or `altFeature`). Same rules for tabs via `lib/tabGating.ts`.
- `canUseFeature(feature, auth)` to enable queries; `canWriteFeature(feature, auth)` (admin, or `<feature>.write`
  and not `object_scope.read_only`) to show/disable write controls.
- Object scope: `lib/objectScope.ts` (`useObjectScope`, `useCanWriteGroup`, `canWriteHost`, `READ_ONLY_GROUP_REASON`);
  page example `pages/Configuration/scopeGating.ts` (`writeControl(canWrite)` -> `{disabled, title}`).
- Feature keys are defined server-side (`FEATURE_FLAGS` / `FEATURE_VISIBILITY_CATALOG` in `netcontrol/routes/state.py`).
  What each key gates, server and UI: `agent-index/generated/feature-keys/`.

## Styling

- One stylesheet, `netcontrol/static/css/style.css` (~6k lines), imported by `main.tsx`. No CSS modules, Tailwind,
  styled-components; no new CSS file. Inline `style={{}}` only for layout one-offs (flex/grid gap, widths, max-height).
- Themes via `[data-theme=…]` on `:root` tokens (`lib/appearance.ts`, default `sandstone`; light themes include
  `light`, `sandstone`, `1998`). Use tokens, not hex: `var(--success|--danger|--warning|--info|--text-muted|--border|--bg-secondary|--on-primary)`,
  spacing `--space-1..6`, `--radius-*`, `--text-xs..3xl`, `--control-h(-sm)`, `--card-pad(-sm)`, `--target-min` (28px).
  Canvas code (ECharts, vis) reads tokens through `themeColor` / `themeColorReader` (`lib/themeColors.ts`).
- Class vocabulary: `card` (`card-sm`, `card-inset` for grouping, `card-clickable` only if clickable; cards carry no
  margin and never nest), `stack` / `stack-sm`, `toolbar`, `page-header`, `data-table`, `table-scroll`, `empty-state`,
  `btn btn-primary|btn-secondary|btn-danger|btn-ghost` + `btn-sm|btn-xs`, `form-group form-label form-input form-select
  form-textarea` (+ `form-input-sm`), `form-error`, `badge badge-<tone>`, `callout callout-<tone>`, `text-muted`,
  `stats-grid`, `settings-panel`. Prefer the component that renders the class (`<Badge>`, `<Callout>`, `<DataTable>`…).
- One control height per row; no inline `padding/height/fontSize` on controls; every page renders `<PageHeader>`,
  headings inside a tab are `<h3>`. Settings tabs have their own kit: `SectionCard`, `SettingList`, `FormRow`,
  `TextField` (`pages/Settings/FormFields.tsx`), `SaveBar`/`AutoSaveNote`, `PageHelp variant="heading"`.
- Accessibility: `useId()` per component, label `htmlFor`; icon buttons get `aria-label`; clickable rows/cards spread
  `clickableProps(onActivate)` (`lib/clickable.ts`, `{ role: null }` on `<tr>`); no `aria-live` on polling containers.
- New interface: a change that adds or changes a page, tab, dialog, column or button also checks it with the "Try the new
  interface" switch on, in the Astral and Light themes at 1280px and 375px. Fix new-interface problems only in the
  `[data-ui="next"]` section at the end of `style.css`, never in a rule that changes the switch-off view. Rules and the
  checklists: [new-ui.md](new-ui.md), and add or tick the rows in the matching `new-ui-checklist*.md` in the same change.

## State, effects and ESLint rules that bite

`eslint.config.js`: `js` + `typescript-eslint` recommended, `eslint-plugin-react-hooks` 7 **recommended** (includes the
React Compiler rules as errors), `react-refresh/only-export-components` (warn), `no-unused-vars` with `^_` ignore.
- `react-hooks/set-state-in-effect` (error): no `setX(...)` in a `useEffect` body to reset/derive state. Instead
  (a) remount with a key: `{editing && <ManualCertificateModal key={editing.key} … />}` (`pages/Monitoring/CertificateTable.tsx`), or
  (b) the prev-value guard during render: `const [prevIsOpen, setPrevIsOpen] = useState(isOpen); if (isOpen !== prevIsOpen) { setPrevIsOpen(isOpen); if (isOpen) reset(); }`
  (`components/ChangePasswordModal.tsx`, `PageHelp.tsx`, `lib/useFilterOffset.ts`), or (c) derive while rendering (`chosenOrFirst` in `lib/selection.ts`).
- `react-hooks/refs` (no reading/writing `ref.current` during render, except lazy init), `purity` (no `Date.now()`/`Math.random()` in render),
  `immutability`, `set-state-in-render` (unconditional), `static-components` (no components defined inside components), `use-memo`, `globals`.
- `exhaustive-deps` is a warning; existing suppressions are `// eslint-disable-next-line react-hooks/exhaustive-deps` only.
- Component files export only components (react-refresh); move helpers/constants/hooks to a `.ts` sibling.

## Tests (vitest)

- Co-located `*.test.ts(x)`. No vitest config and no jsdom: tests run in **node**. Components are rendered with
  `renderToStaticMarkup` (`react-dom/server`) and asserted on the HTML string; no `@testing-library`.
- Mock API hooks: `vi.mock('@/api/x', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/api/x')>()), useThing: () => query(DATA) }))`;
  fake results are plain objects `{ isError, isPending, isFetching, data, error, refetch }`; mutable state via `vi.hoisted`.
  Mock `@/api/auth` `useAuthStatus` for gating. Wrap router-using components in `<MemoryRouter initialEntries={[…]}>`.
- `<Modal>` portals into `document.body`, which node lacks: mock `@/components/Modal` to render title/children/footer in place
  (see `components/MuteEntityModal.test.tsx`). `components/modalFormTesting.ts` `expectFormWiring(html, primaryLabel)` checks ModalForm wiring.
- Pure logic goes in `.ts` so it can be tested without rendering (`tabPath.ts`, `navVisibility.ts`, `helpers.ts`).
- Test data uses invented names and 192.0.2.0/24, 198.51.100.0/24, example.com.

## Commands (run in `netcontrol/static/frontend/`)

| Script | Runs | CI step (`.github/workflows/ci.yml` job `frontend`, Node 26) |
|---|---|---|
| `npm ci` | install | Install dependencies |
| `npm run audit:gate` | `scripts/audit-gate.mjs --audit-level=high` minus `audit-allowlist.json` | Dependency audit |
| `npm run lint` | `eslint .` | Lint |
| `npm run typecheck` | `tsc --noEmit` | Type check |
| `npm test` | `vitest run` (one file: `npx vitest run src/path/x.test.tsx`) | Tests |
| `npm run build` | `tsc --noEmit && vite build && vite build -c vite.viewer.config.ts` | Build |
| `npm run dev` | Vite on 5173 proxying to the backend | - |

The `frontend` job runs only when a file under `netcontrol/static/frontend/` (or `ci.yml`) changed. More: [../testing-and-ci.md](../testing-and-ci.md).

## Recipes

Add a page, tab, API hook or modal: the `add-frontend-page` skill (`.claude/skills/add-frontend-page/SKILL.md`).

## Gotchas

- `FRONTEND_STYLE.md` is partly stale: says `react-router-dom` v7 (code uses `react-router` 8), lists `zustand`/`react-hook-form`/`zod`
  as installed (they are not in `package.json`), says routes add labels to `BREADCRUMBS` in `App.tsx` (now `lib/breadcrumbs.ts` `LABELS`),
  says vitest tests are optional and points at Playwright ~~`tests/e2e/`~~ (that folder does not exist), lists an incomplete sidebar NAV.
- `style.css` lives outside the frontend folder: a CSS-only change does **not** trigger the CI `frontend` job (it triggers backend).
- Order error branches first: `if (q.isError && !q.data) return <QueryError what="…" query={q} />` before `isPending`, or failures look like endless loading/empty lists.
- A form whose data failed to load must not render (it could save blanks over the real record).
- A list-wide mutation's `isPending` disables every row: use `usePendingKeys` for per-row busy state.
- `usePathTab`'s `allowed` must be `undefined` until auth has loaded, or every tab redirects to the first.
- Sidebar `NAV` (`navItems.tsx`) comments still mention legacy `href` items; the legacy SPA is deleted.
- Do not `ruff`/format directories or touch `dist/`; the working tree may hold others' uncommitted work.
