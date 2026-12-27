# Frontend: rules for this folder

Guides: `agent-index/frontend/overview.md` (routing, API layer, styling, ESLint)
and `agent-index/frontend/shared-ui.md` (components and hooks to reuse). Steps:
the `add-frontend-page` skill. Find a page with
`agent-index/generated/frontend-routes.md`, a file with
`agent-index/generated/frontend-files/` (missing? Run `python tools/build_agent_index.py`).

- **Reuse first.** Grep `shared-ui.md` and `src/components`, `src/lib` before
  writing a component, hook or formatter.
- **ESLint enforces the hard rules:** no `dangerouslySetInnerHTML` (JSX escapes
  user and API data), no `console.*`, and the React Compiler rules. The one that
  bites: no `setState` inside `useEffect` to reset or derive state; remount with
  a `key` or use the prev-value guard during render.
- **Component files export only components;** helpers, constants and hooks go
  in a `.ts` sibling.
- **Styling:** classes from `netcontrol/static/css/style.css` (outside this
  folder) and CSS variables; no new colour literals where a variable exists.
- **The server enforces permissions;** UI gating only hides what the user cannot use.
- **Packages:** if `npm ls --depth=0` reports invalid versions, run `npm ci`
  before trusting lint, typecheck or test results.
- **Verify:** `python tools/verify.py` from the repo root runs `npm run lint`,
  `npm run typecheck` and the vitest tests related to the changed files.
  `npm run build` is CI's job unless you changed the build config.
