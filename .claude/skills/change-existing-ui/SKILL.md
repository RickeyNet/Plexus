---
name: change-existing-ui
description: Use when fixing or refactoring an existing Plexus frontend page, tab, modal, table or form - a fix(ui) or refactor(ui) change, a UI audit item, a layout, wording, loading or error-state bug, or moving a section to another page.
---

# Change an existing page, tab, modal or form

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/frontend/overview.md`: "Permissions and feature gating",
  "Styling", "State, effects and ESLint rules that bite", "Tests (vitest)",
  "Gotchas" (`agent-index/generated/sections/frontend-overview.md`).
- `agent-index/frontend/shared-ui.md`: "Before you write something new"
  (`agent-index/generated/sections/frontend-shared-ui.md`).
- Rules: `netcontrol/static/frontend/CLAUDE.md`, `FRONTEND_STYLE.md` "Styling".
- Code (under `src/`): `lib/tabGating.ts`, `lib/objectScope.ts`,
  `pages/Configuration/scopeGating.ts`.

## Steps

1. Find the files: grep `agent-index/generated/frontend-routes.md` for the
   path, `agent-index/generated/frontend-files/` for the component. A new
   page, tab, hook or modal: the add-frontend-page skill.
2. Reuse first: grep `src/components` and `src/lib`. A helper a second page
   needs moves to `lib/` or `components/`; merge duplicates you touch.
3. Styling: classes and tokens from `netcontrol/static/css/style.css` only; no
   new CSS file, no hex where a token exists, no inline padding, height or
   font size on a control. A CSS-only change skips the CI frontend job.
4. States: `QueryError` before `isPending`; mount a form only after its record
   loaded; per-row busy via `usePendingKeys`; reset state with a `key`, never
   `setState` in a `useEffect`.
5. Gating: write controls follow `canWriteFeature`, tabs `canUseFeature`,
   object scope `writeControl`. Test it by mocking `useAuthStatus`
   (`pages/Configuration/scopeGating.test.tsx`). The server still enforces.
6. API: a new field or call changes the hook in `src/api/<domain>.ts` and the
   backend route (the add-api-endpoint skill).
7. A moved page or tab keeps old links working: `<Navigate replace>` in
   `App.tsx`.
8. Docs: visible changes update the user guide in `docs/` that Help shows
   (`PAGES` in `netcontrol/docs_catalog.py`), the `PageHelp` text and its
   `guide` anchor (`tests/test_help_docs.py`). Move a finished UI audit item
   from `TODO.md` to `DONE.md`.
9. UX: use the optional VectorLab audit if available; otherwise use
   `FRONTEND_STYLE.md` and check narrow and wide viewports, form focus,
   validation, and loading/error/empty states.
10. New interface: switch on, check Astral and Light at 1280px and 375px; fix only `[data-ui="next"]` CSS;
    tick checklist rows ([new-ui.md](../../../agent-index/frontend/new-ui.md)).
11. Tests: a co-located `*.test.tsx` (node, `renderToStaticMarkup`). In
    `netcontrol/static/frontend` run `npx vitest related --run <files>`,
    `npm run lint`, `npm run typecheck`; `npm run build` is CI's job unless
    the build config changed.

Finish: `python tools/verify.py`.
