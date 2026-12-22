# Frontend Style Guide

Conventions for the React + TypeScript port of Plexus. **Read this before
writing or porting any frontend code.** It is referenced from every AI
migration prompt and is the single source of truth for "how do we do
things in this app."

This is a *living* document - conventions that prove themselves get
codified here. Conventions that prove wrong get replaced. Always update
this file when you change a pattern, and mention the change in the
decision log in `docs/FRONTEND_MIGRATION.md` (archived migration plan).

> Project layout: `netcontrol/static/frontend/` is the React app
> (Vite + TS). Builds to `dist/`, served by FastAPI from the site root.
> Source root is `src/`. The legacy vanilla SPA (`netcontrol/static/js/`)
> has been fully migrated and deleted; React is the only frontend.

---

## Stack (what's actually in use)

| Layer | Choice |
|---|---|
| Framework | React 19 |
| Language | TypeScript (strict) |
| Build | Vite 8 |
| Routing | react-router 8 (imports from `react-router`), mounted at the site root (no basename) |
| Server state | TanStack Query v5 |
| Charts | ECharts (wrapped in `src/lib/echart.tsx`) |
| Styling | Legacy stylesheet `netcontrol/static/css/style.css` - no PatternFly, no Tailwind, no CSS-in-JS framework |
| Modals | `<Modal>` in `src/components/Modal.tsx` (portal, pinned header/footer, focus trap) |
| Forms | Plain `useState` + native HTML `<input>/<select>/<textarea>` |
| Confirm dialogs | `confirm()` / `alert()` from `useDialogs()` (`src/components/DialogProvider-context.ts`) |

### Not installed on purpose

There is no client state store, form library or schema validator
(`zustand`, `react-hook-form`, `zod` were removed). Don't add one on a
whim - if you need one, discuss it first and add a decision-log entry.
The app has so far not needed cross-page client state or schema
validation; if you find yourself needing them, that's a real signal.

---

## Directory layout

```
netcontrol/static/frontend/src/
├── App.tsx              # Top-level routes + sidebar/header chrome
├── main.tsx             # Root render, QueryClient, Router
├── api/                 # One file per backend domain - TanStack Query hooks live here
│   ├── client.ts        # Fetch wrapper + CSRF + ApiError
│   ├── auth.ts
│   ├── deployments.ts
│   └── ...
├── components/          # Cross-page UI (Modal, Sidebar, UserMenu, AnimatedBackground)
├── lib/                 # Cross-page non-UI helpers (echart wrapper, hooks)
└── pages/
    └── <Module>/
        ├── <Module>.tsx       # Page component (named export)
        ├── <Sub>Modal.tsx     # One file per sub-component if non-trivial
        └── helpers.ts         # Pure functions, formatters, status maps
```

### Rules

- **One module = one folder under `pages/`.** `Lab.tsx` and
  `TopologyCanvas.tsx` are grandfathered exceptions; new modules use a
  folder.
- **One component per file.** Sub-components used in only one place can
  live in the same file as their parent (see `Deployments.tsx` →
  `DeploymentRow`, `SummaryStrip`). Once a sub-component is reused, hoist
  it to its own file.
- **Pure helpers go in `helpers.ts`** at the page level. Don't co-locate
  them in component files - it makes them invisible to neighboring
  components.
- **No `index.ts` barrel files.** Import from the concrete file. Barrel
  files break tree-shaking and add noise.

---

## Imports

- **Always use the `@/` alias** for anything outside the current folder.
  `@/api/deployments`, `@/components/Modal`, `@/lib/echart`. Never
  `../../../api/...`.
- Relative imports (`./helpers`, `./DeploymentDetailModal`) are fine for
  same-folder siblings.
- Import order (enforced by convention, not lint yet):
  1. Built-ins / node modules (`react`, `@tanstack/react-query`)
  2. Blank line
  3. `@/` imports
  4. Blank line
  5. Relative imports

Example from `App.tsx`:

```tsx
import { useState } from 'react';
import { Route, Routes, useLocation } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { Sidebar } from '@/components/Sidebar';
import { Deployments } from '@/pages/Deployments/Deployments';
```

---

## Server state - TanStack Query

**All server data goes through hooks in `src/api/`. Never call `fetch()`
or `apiRequest()` directly from a component.**

### Query hook conventions

- Name: `useThing()` for a list/get, `useThings()` is fine for a list,
  `useThingDetail(id)` or `useThing(id)` for single resource.
- Query key: an array starting with the resource name. Use
  `['deployments']`, `['deployment', id]`, `['deployment-summary']`. Keep
  the names short and stable - query keys are how cache invalidation
  finds entries.
- Pass `null`/`undefined` IDs explicitly and gate with `enabled: id != null`.
- Don't add `refetchInterval` unless the legacy module had a polling
  loop; if you do, document why in a one-line comment.

```ts
export function useDeployment(id: number | null) {
  return useQuery({
    queryKey: ['deployment', id],
    queryFn: () => apiRequest<DeploymentDetail>(`/deployments/${id}`),
    enabled: id != null,
  });
}
```

### Mutation hook conventions

- Name: `useCreateThing`, `useUpdateThing`, `useDeleteThing`,
  `useExecuteThing`, etc. Verb first.
- Always invalidate the affected query keys in `onSuccess`.
- Surface errors to the component - don't swallow. The component decides
  whether to show `alert()`, a toast, or inline error UI.

```ts
export function useCreateDeployment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: DeploymentCreatePayload) =>
      apiRequest<Deployment>('/deployments', { method: 'POST', body: payload }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['deployments'] });
      qc.invalidateQueries({ queryKey: ['deployment-summary'] });
    },
  });
}
```

### Cache sharing across modules

If two modules need the same lookup data (e.g. inventory groups,
credentials), **export the existing hook from its origin module** rather
than creating a duplicate. `Deployments` reuses `useRiskInventoryGroups`,
`useRiskCredentials`, `useRiskTemplates` from `riskAnalysis.ts` for
exactly this reason. Identical query keys → shared cache → fewer requests.

---

## Types

- TypeScript strict mode is on. **Don't disable it per-file.**
- No `any` except at well-documented seams (`unknown` is almost always
  better - force the consumer to narrow).
- Define API response shapes as `interface` next to their hook in
  `src/api/<module>.ts`. Export them so pages can re-use them.
- Backend fields can be missing - model that with `field?:` and `| null`
  where the API returns null. Be honest about absence; don't pretend.
- Status / enum-like fields: prefer string union types
  (`type DeploymentStatus = 'planning' | 'completed' | ...`) over enums.
  Allow `| string` at the boundary if the backend ever returns values
  outside the union.

---

## API client

`src/api/client.ts` exposes:

- `apiRequest<T>(endpoint, options)` - relative path under `/api`. Adds
  `Accept: application/json`, JSON-encodes object bodies, attaches CSRF
  on mutations, throws `ApiError` on non-2xx.
- `setCsrfToken` / `getCsrfToken` - managed by `useAuthStatus`. You
  shouldn't need to touch these.

**Don't bypass `apiRequest`.** It handles 401-redirect, CSRF, JSON
parsing, error wrapping. The one acceptable exception is WebSockets -
see below.

---

## WebSockets

First example: `pages/Deployments/DeploymentJobStreamModal.tsx`. The
pattern:

- Open the WS in a `useEffect` keyed on `(isOpen, jobId, ...)`. Bail
  early if not open / no id.
- Build the URL as `${protocol}//${window.location.host}/ws/<path>`,
  picking `wss:` vs `ws:` from `window.location.protocol`.
- Hold the socket in a `useRef` so cleanup can call `ws.close()` without
  re-running the effect.
- Always return a cleanup function that closes the socket.
- Parse `event.data` defensively (try/catch around `JSON.parse`).
- On terminal messages, invalidate the relevant TanStack Query keys so
  the rest of the UI refreshes - don't manually re-fetch.

---

## Styling

**Legacy CSS only.** The React app imports
`netcontrol/static/css/style.css` from `src/main.tsx` (Vite minifies and
content-hashes it into `/assets`) and reuses its class names. This is a
hard rule from the 2026-05-02 decision (see `docs/FRONTEND_MIGRATION.md`).

Common classes:

| Use for | Class |
|---|---|
| Page card / section | `card` (or `glass-card card`); `card-sm` for dense rows |
| Card that does something on click | add `card-clickable` (the only card that reacts to hover) |
| Grouping inside a card | `card-inset` (never a `card` in a `card`) |
| Page title row | `<PageHeader title>` from `@/components/PageHeader` (`page-header` + `page-title`) |
| Vertical run of sections | `stack` (`stack-sm` for dense lists) |
| Filter / action row | `toolbar` (controls keep their natural width) |
| Tables | `data-table` |
| Empty states | `empty-state` |
| Buttons | `btn`, `btn-primary`, `btn-secondary`, `btn-sm`, `btn-danger`, `btn-ghost` |
| Form fields | `form-input`, `form-select`, `form-textarea`, `form-label`, `form-group` |
| Small controls beside `btn-sm` | `form-input form-input-sm`, `form-select form-select-sm` |
| Status badges | `badge`, `badge-success`, `badge-danger`, `badge-warning`, `badge-info` |
| Modal overlay (handled by `<Modal>`) | `modal-overlay`, `modal`, `modal-large` |
| Muted text | `text-muted` |

When you need a value (color, spacing) reach for the CSS custom
properties first: `var(--success)`, `var(--danger)`, `var(--warning)`,
`var(--info)`, `var(--violet)`, `var(--text-muted)`, `var(--border)`,
`var(--bg-secondary)`. Text on a filled `--primary` or status background
uses `var(--on-primary)`; a tint is `rgba(from var(--danger) r g b / 0.15)`.
Hard-coded hex values should be rare and justified: every token is tuned
per theme for contrast (text 4.5:1 on each surface), and a literal that
reads well on a dark theme is usually unreadable on Light or Sandstone.
A canvas (vis-network, ECharts) cannot resolve `var()`; read the token
through the helper in `src/lib/themeColors.ts`.

### Spacing, radius and type tokens

Sizes come from the scale on `:root` in `style.css`, in CSS and in inline
styles alike. A literal `rem` value needs the same justification as a
literal hex colour.

| Token | Values |
|---|---|
| `--space-1` .. `--space-6` | 0.25, 0.5, 0.75, 1, 1.5, 2rem (padding, margin, gap) |
| `--radius-sm` `md` `lg` `xl` `2xl` `pill` | badges, controls, banners and inset panels, cards, modals, chips |
| `--text-xs` `sm` `base` `md` `lg` `xl` `2xl` `3xl` | 0.75, 0.8, 0.875, 1, 1.125, 1.25, 1.5, 2rem |
| `--control-h`, `--control-h-sm` | 36px and 30px control heights |
| `--card-pad`, `--card-pad-sm` | card padding (1rem, 0.75rem) |

Layout rules that follow from the tokens:

- **Cards carry no margin.** The parent sets the rhythm: `stack` for a
  vertical run, or a grid/flex `gap`. Never patch a card with
  `marginBottom`.
- **Cards do not nest.** Use `card-inset` or a plain heading inside a card.
- **Static cards do not react to hover.** Add `card-clickable` only when
  the card has a click handler or is a link or button.
- **One control height per row.** A toolbar of `btn-sm` buttons uses the
  `-sm` inputs and selects; a row of normal buttons uses the normal ones.
  Do not set `padding`, `height` or `fontSize` inline on a control.
- **Selects and inputs are full width only in forms.** Inside `toolbar`,
  `page-header` and a `TabBar` `trailing` slot they size to their content.
- **One page title.** Every page renders `<PageHeader>`; headings inside a
  tab are `<h3>`.

### Settings tabs

A Settings tab is one surface (`card settings-panel`, set in `Settings.tsx`)
with a fixed type scale: tab title, section title, `<h4>` sub-heading, field
label, help text. Build a tab from these and nothing else:

| Use for | Component |
|---|---|
| Tab title, description and guide link | `<PageHelp variant="heading">`, rendered by `Settings.tsx` from `TAB_HELP`; a tab never repeats it. Every tab names its Help guide in `guide` |
| A link to a guide inside a section | `<GuideLink guide="Page-Name#heading">` from `@/components/GuideLink`, at the end of the section's description; never a hand-written `/help/` link |
| A titled block | `<SectionCard title description? actions?>`: flat, a hairline above; the section's buttons go in `actions`, on the title line |
| Numbers, selects and checkboxes with help | `<SettingList>`: name and help left, control right, one row each |
| Text the user types (URLs, names, secrets, PEM) | `<FormRow>`: a column grid shared by every row; `form-wide` or `<TextField wide>` takes the whole row |
| A provider, integration or optional block | `<Disclosure title badge summary? defaultOpen>` from `@/components/Disclosure`, closed unless it is enabled or set up |
| Footer of a form | `<SaveBar>`; `<AutoSaveNote>` where changes apply at once |

- **One level of framing.** No `card-inset`, boxed `<fieldset>` or second
  card inside a tab; a `Disclosure` is the only inner frame.
- **No checkbox beside an input** on one line ("Enabled" next to a port):
  both are `SettingList` rows.
- **Group, then title.** More than about eight settings in one form are split
  into titled sections; the form keeps one `SaveBar` at its end.
- **Empty lists** inside a section use `<EmptyState compact>`.

### When the legacy class doesn't fit

Inline `style={{ ... }}` is acceptable for layout primitives (flex/grid
gaps, fixed widths, max-heights for scrollable regions). Existing pages
do this freely. **Do not** introduce a new global class for a one-off.

If you find yourself writing the same inline-style block twice, hoist it
to a small component (e.g. a `<TimelineRow>`-style sub-component), not to
a new CSS rule.

### What not to use

- **No PatternFly.** It was removed in the 2026-05-02 decision.
- **No Tailwind.** Conflicts with the legacy theme.
- **No CSS Modules / styled-components / emotion.** One styling system.
- **No `pf-v6-u-*` utility classes.** They're not loaded.
- **No emojis in UI strings** unless the legacy module had them. Use the
  inline SVG icons in `components/navItems.tsx` or status glyphs the legacy uses.

---

## Components

- Named exports only: `export function MyComponent(...)`. Don't use
  `export default`.
- Props: define an `interface Props { ... }` (or named, e.g.
  `interface NewDeploymentModalProps`) right above the component. Inline
  type literals are fine for small components but the named interface
  scales better.
- One concern per component. If a function is more than ~150 lines and
  has nested local components, split them into siblings in the same file
  or break out to `helpers.ts`.
- Keep state colocated with the component that owns it. Lift to App
  level only when two siblings genuinely need to coordinate.
- No `React.FC`. No class components. No HOCs.

### Modals

Use `<Modal isOpen onClose title size? footer?>` from `@/components/Modal`.
Do not build a new modal primitive or a hand-rolled overlay.

- **Footer.** Action buttons go in the `footer` prop, never in a flex row
  at the end of the body: the header and footer stay put and only the body
  scrolls. Order is Cancel/Close first (`btn btn-secondary`), secondary
  actions next, the primary action (`btn btn-primary` or `btn btn-danger`)
  last. An item that belongs on the left (Delete, a status line) takes
  `modal-footer-start`. For a plain Cancel + primary pair use
  `<ModalActions>` from `@/components/ModalActions`.
- **Forms.** A submit button in the footer sits outside the `<form>`, so
  give the form `id={useId()}` and the button `form={formId}`.
- **Sizes.** `small` (480px) confirms and one- or two-field prompts;
  default (700px) single-column forms; `medium` (1000px) two-column forms,
  embedded editors and modest tables; `large` (1600px) only wide tables,
  diffs and log viewers.
- **Must-complete modals.** `dismissible={false}` removes the × and turns
  off Escape and backdrop close.

### Validation and errors in forms

Do not report something the user can fix in the open form through
`alert()`. Put `<FieldError>` (`@/components/FieldError`) under the field
with `aria-invalid` on the input, and clear it when the field changes. A
failed save, or a message not tied to one field, is a
`<Callout tone="danger">` at the top of the form. `alert()` is for the
result of an action with no form open (a row action, a background task).

### Confirm dialogs

`const { confirm } = useDialogs()` then
`await confirm({ title, message, confirmLabel })`; all three are required.
The title names the action and object type ("Delete template"), the
message names the specific object and its consequences, the label is the
verb ("Delete"). Pass `confirmVariant: 'primary'` when the action is not
destructive. When the action is itself a cancellation, set `cancelLabel`
("Keep running") so the dialog never shows "Cancel" beside "Cancel job".
Line breaks (`\n`) in a string message are kept. Never use
`window.confirm()` or `window.alert()`.

A confirm is required before a bulk action ("Acknowledge all", "Accept
all"), anything that deletes or overwrites, anything that writes to a
device or an external system (a live job launch, a push to IPAM), and an
approval. A bulk confirm states how many items it affects.

### Conditional rendering

Use early returns for error / loading / empty states, **error first**.
Don't nest the happy path inside ternaries:

```tsx
if (query.isError && !query.data)
  return <QueryError what="deployments" query={query} />;
if (query.isPending) return <LoadingState />;
if (!query.data.length) return <EmptyState message="No deployments" />;
return <Table data={query.data} />;
```

- A loading or "no draft yet" check placed before the error check turns a
  failed request into an endless spinner; `data ?? []` with no error
  branch turns it into a false "No …" line. Every query a page renders
  has an error branch.
- `<QueryError>` (`@/components/QueryError`) is the one failed-request
  state: it names what failed and offers Retry. Pass the query itself
  (`query={q}`); `error` / `onRetry` are for a request that is not a query.
- A form whose data failed to load is not rendered at all: a form seeded
  with defaults or blanks can be saved over the real record.
- Replace the content with the error only when there is nothing to show
  (`isError && !data`). A failed background refetch or poll keeps the
  data on screen.

### Async buttons

A button that starts a request is disabled until that request settles, so
a double-click cannot fire it twice. Use `<BusyButton busy>` from
`@/components/BusyButton` (disabled, spinner, `aria-busy`).

- One button, one mutation: `busy={mut.isPending}`. In a modal footer,
  `<ModalActions primaryBusy primaryBusyLabel>`.
- The same action on every row of a list: a shared mutation's `isPending`
  would disable every row, so key the busy state by row with
  `usePendingKeys()` from `@/lib/usePendingKeys` and call `mutateAsync`
  inside `pending.run(row.id, …)`. Only the clicked row is busy.

---

## Accessibility

- **Every control has a name.** A visible `<label className="form-label">`
  is tied to its control with `htmlFor` / `id`. Take one `const fid = useId()`
  per component and suffix it per field (`${fid}-hostname`); never a
  hard-coded global id. A label that titles a group of controls gets an
  `id`, and the wrapper gets `role="group"` and `aria-labelledby`. A
  toolbar search box or filter with no visible label takes an `aria-label`;
  a placeholder is not a label.
- **Icon-only buttons take an `aria-label`** that names the action and its
  object ("Remove condition"). `title` alone is not enough.
- **Anything clickable works from the keyboard.** Use a `<button>` where
  you can. A clickable card, header strip or table row spreads
  `clickableProps(onActivate)` from `@/lib/clickable` (focusable, Enter and
  Space); pass `{ role: null }` on a `<tr>`. Add `aria-expanded` when it
  opens and closes something. Do not hand-write the `onKeyDown`.
- **Focus is visible.** The stylesheet draws one `:focus-visible` ring on
  every focusable element; do not set `outline: none` without drawing a
  replacement.
- **Targets are at least 28px** (`--target-min`). `btn-xs`, `segmented-xs`,
  the kebab and the help toggle already are; do not shrink a control with
  inline `padding`, `height` or `fontSize`.
- **No `aria-live` on a container that polls.** Announce a specific result
  with a `role="status"` or `role="alert"` element instead.

---

## Forms

- Plain `useState` + native HTML elements. No form library.
- Submit handler: `(e: FormEvent) => { e.preventDefault(); ... }`.
- Use `useMutation` for submission; surface errors via `alert()` (matches
  legacy) or inline error text. Disable the submit button while pending.
- Required fields: rely on the native `required` attribute and the
  browser's validation. Add explicit checks before mutation only if the
  rule isn't expressible in HTML.

If you build a complex multi-step form, that's the moment to discuss
adding `react-hook-form` - but not before.

---

## Routing

- Routes live in `App.tsx`'s `<Routes>` block. Add the page loader to
  `src/lib/pageLoaders.ts`, its `lazy()` import at the top of `App.tsx`,
  the route in the block, and a label entry to `LABELS` in
  `src/lib/breadcrumbs.ts`.
- Sidebar entries live in `components/navItems.tsx`. Each nav item has:
  - `to` - the route path
  - `feature` - backend feature key for per-user gating
  - `visKey` - admin-side visibility key (groups multiple entries
    together when both halves of a legacy module are split)
  An array `feature` shows the entry when the user has any of the
  features and hides it globally only when all of them are hidden - use it
  for a page whose tabs gate on different features (Delegator, Software,
  Network Tools, Monitoring).
- `NAV` order: Dashboard, then three groups, then Settings. Every child keeps
  its own gate; a group with no visible child is dropped, and groups start
  expanded.
  - **Assets** - Inventory, IPAM, Software, Federation
  - **Observe** - Monitoring, Topology, Floor Plans, Network Tools, Cloud
    Visibility, Reports
  - **Change** - Delegator, Configuration, Compliance, Changes, Lab / Digital
    Twin
  New pages go into the group that matches what the user does there; prefer
  a tab on an existing page over a new entry.
- Use `useNavigate()` for programmatic navigation. Don't `window.location.assign`
  unless you specifically need a full page reload (e.g. session expiry).

---

## Tabs

**A page's tab lives in the URL path.** `/page` is the default tab,
`/page/<tab>` the others, so tabs are bookmarkable and Back works. Don't
keep page tabs in `useState` or in a `?tab=` query.

- Route: one optional-segment route per page in `App.tsx`,
  `<Route path="/compliance/:tab?" element={<Compliance />} />`. Breadcrumbs
  for `/page/<tab>` fall back to the `/page` label; add an explicit
  `LABELS` entry in `src/lib/breadcrumbs.ts` only when the tab deserves its own.
- State: `const [tab, selectTab] = usePathTab(base, TAB_KEYS, defaultTab, allowed)`
  from `@/lib/usePathTab`. It derives the tab from the path (pure helpers in
  `@/lib/tabPath`), navigates on select, and rewrites the URL with `replace`
  when it names an unknown tab, a tab the user may not open, or uses a legacy
  `?tab=` query - the URL always names the rendered tab. A tab that owns a
  second level of tabs (`/page/<tab>/<sub>`) goes in the fifth argument,
  `nested`, so its trailing segments survive for the inner `usePathTab`.
- Per-tab feature gates: give each tab `feature` (and optional `altFeature` /
  `visKey`) and pass `visibleTabs(TABS, auth)` from `@/lib/tabGating`, both to
  `<TabBar>` and (as keys, once `auth` has loaded) as `allowed`. Same rules as
  the sidebar: admin bypass, `feature_access`, `feature_visibility_hidden`.
- Tab row: `<TabBar tabs active onChange trailing? />` from
  `@/components/TabBar`. Use `size="sm"` for nested sub-tabs inside a tab
  (Compliance → Meraki views). Put a search box or action buttons in
  `trailing`, not beside the bar.
- Small view toggles that aren't navigation (Policies / History, list /
  canvas, time range) use `<SegmentedControl>` from
  `@/components/SegmentedControl` and stay local state.
- Retiring a tab or folding a page into another page's tab: keep the old
  path alive with `<Route path="/old" element={<Navigate to="/new/tab" replace />} />`.

Pages following this: Monitoring, Network Tools, Software, CloudVisibility,
Compliance, ChangeManagement, Reports, Configuration, Settings. (Delegator's
tabs are top-level paths - /assignments, /tasks, ... - so Jobs.tsx maps them
itself.) Monitoring nests a second level: `/monitoring/:tab?/:sub?`, where
the top level passes `nested` (Devices, Events, Availability & SLA, Services,
Configure) and ConfigureTab resolves its sub-tab with
`usePathTab('/monitoring/configure', ...)`. Network Tools does
the same for Traffic Analysis (`/network-tools/traffic/<view>`).

---

## Error handling

- Network / HTTP errors surface as `ApiError` from `apiRequest`. Pages
  read `(query.error as Error).message` for display.
- For mutations, the legacy convention is `alert((e as Error).message)`
  in the `onError` callback. Match it; don't invent a toast system
  per-page.
- Don't add try/catch around `apiRequest` calls in components - let the
  query/mutation surface the error so React Query can track loading
  state correctly.
- Don't show server-internal error messages verbatim. The backend
  already returns generic messages by design (see AGENTS.md); display
  them as-is.

---

## Comments

Default to no comments. Identifiers should explain *what*. Comments are
for the *why* when it isn't obvious - a backend quirk, a workaround for
a specific bug, a non-obvious invariant. See `client.ts` (CSRF, 401
handling) and `useAuthStatus` (CSRF caching) for the bar.

Don't write headers like `// ── Types ──`. They're legacy from a couple
of early files and we're not adding more.

Never reference task numbers, PRs, or "ported from" comments. The git
log is for that.

---

## Naming

| Thing | Convention | Example |
|---|---|---|
| Component file | PascalCase | `DeploymentDetailModal.tsx` |
| Hook file | camelCase | `riskAnalysis.ts`, `usePerformanceMode.ts` |
| Helper file | lowercase / camelCase | `helpers.ts`, `client.ts` |
| Component name | PascalCase | `DeploymentRow` |
| Hook name | starts with `use` | `useDeployments`, `useCreateDeployment` |
| Boolean prop / var | `isX`, `hasX`, `canX` | `isOpen`, `hasErrors`, `canExecute` |
| Event handler prop | `onX` | `onClose`, `onExecuted`, `onShowCorrelation` |
| Internal handler | `handleX` | `handleSubmit`, `handleExecute` |
| Constant | `SCREAMING_SNAKE_CASE` | `MUTATION_METHODS`, `PAGE_HOME` |

**Words on screen.** An inventory device is a **device** in labels, help and
user docs, even where the code and API say host (`host_id`, `hosts`). What an
integration reports is named by its type (`entityTypeLabel`: device, site,
uplink, tunnel); never show "entity", and say "integration items" only when
no wording without a collective noun works ("12 down on integrations").

---

## Testing

Frontend tests are **Vitest** only (`npm run test`); there is no browser
end-to-end suite. Write them for tricky pure logic (status maps, filter
predicates, time formatters in `helpers.ts`) and for component behavior
worth pinning. Co-locate as `<thing>.test.ts` / `<Thing>.test.tsx` next
to the source.

---

## Building & verifying changes

Local checks before pushing:

```
cd netcontrol/static/frontend
npm run typecheck     # tsc --noEmit
npm run build         # tsc --noEmit && vite build
```

If your change touches a UI surface, also run the dev server and click
through the affected flow:

```
npm run dev            # vite, port 5173, proxies /api to PLEXUS_BACKEND_URL
```

The dev server expects a backend at `http://127.0.0.1:8080` by default.
Override with `PLEXUS_BACKEND_URL=...`.

---

## Anti-patterns

Things to actively avoid. If you see these in a PR, push back:

- Direct `fetch()` calls in components.
- `useEffect` to fetch data - that's what TanStack Query is for.
- New global state stores. We don't have one yet, and we shouldn't add
  one without a real cross-page need.
- New CSS files. Reuse legacy classes; inline-style for one-offs.
- "Just for now" `any` types.
- Class components / HOCs / `React.FC`.
- `export default`. Named exports only.
- Comments narrating what the next line of code does.
- New dependencies without a decision-log entry.
- Re-implementing a hook that already exists in another `api/` module -
  share the cache instead.
- `dangerouslySetInnerHTML`.
- Direct DOM manipulation (`document.getElementById`, `.innerHTML =`).
- `console.log` in committed code (`console.warn` / `console.error`
  for real signals only).
- `setTimeout` / `setInterval` outside hooks with proper cleanup.

---

## When in doubt

1. Look at a recent module port (Deployments, Risk Analysis, Compliance)
   for the canonical shape.
2. Match what's there.
3. If the situation genuinely doesn't fit the existing pattern, raise it
   in the PR description and add a decision-log entry once it's settled.

---

## Changelog

Append a one-liner each time you change a rule here.

- 2026-05-07 - Replaced the original aspirational draft with a
  retrofit grounded in 8 already-migrated modules (network-tools through
  deployments). Removed PatternFly / Zustand / react-hook-form / zod /
  date-fns prescriptions that didn't match the shipped code; added the
  legacy-CSS rule, modal/confirm/form patterns actually in use, and the
  `apiRequest` + WebSocket conventions from `client.ts` and the
  Deployments port.
- 2026-10-12 - Added the Tabs section: tab in the URL path via
  `usePathTab`, `<TabBar>` / `<SegmentedControl>`, `tabGating` for per-tab
  feature gates, `<Navigate replace>` for retired tabs.
- 2026-11-09 - Added spacing, radius, type and control-height tokens and
  the layout rules built on them: `<PageHeader>`, `stack`, `toolbar`,
  `card-sm` / `card-inset` / `card-clickable`, `form-input-sm`; cards no
  longer carry a margin or a hover glow.
- 2026-11-09 - Added the state rules: error before loading with
  `<QueryError>`, `<BusyButton>` and `usePendingKeys` for async buttons,
  and when a confirm is required.
- 2026-11-09 - Added the Accessibility section: `useId` label links,
  `aria-label` on icon buttons and toolbar filters, `clickableProps` for
  clickable rows and cards, the shared `:focus-visible` ring and the 28px
  `--target-min`.
- 2026-12-02 - Added the Settings tabs rules: `settings-panel`,
  `<PageHelp variant="heading">`, `SectionCard` with `description` and
  `actions`, `<SettingList>`, the `FormRow` column grid with `form-wide`,
  and `<Disclosure>`; one level of framing inside a tab.
