---
name: add-frontend-page
description: Use when adding to the Plexus React frontend (netcontrol/static/frontend) - a new page, tab or sub-tab, an API hook in src/api/, or a modal or form.
---

# Add a page, tab, API hook or modal

## Inputs

- `agent-index/frontend/overview.md`: "API layer", "Routing", "Permissions and
  feature gating", "Styling", "State, effects and ESLint rules that bite"
  (`agent-index/generated/sections/frontend-overview.md`).
- `agent-index/frontend/shared-ui.md`: reuse its components and hooks first.
- Code (under `src/`): `App.tsx`, `lib/pageLoaders.ts`, `lib/breadcrumbs.ts`,
  `components/navItems.tsx`, `api/certificates.ts` (model API module).

## A page

1. `src/pages/<Foo>/<Foo>.tsx` exporting `function Foo()`; render
   `<PageHeader title>` first, then `stack` content.
2. `lib/pageLoaders.ts`: add `foo: () => import('@/pages/Foo/Foo')` and
   `'/foo': 'foo'` in `ROUTE_TO_PAGE`.
3. `App.tsx`: `const Foo = lazy(() => pageLoaders.foo().then(m => ({ default: m.Foo })))`
   and `<Route path="/foo/:tab?" element={<Foo />} />`.
4. `lib/breadcrumbs.ts` `LABELS`: `'/foo': 'Foo'`.
5. `components/navItems.tsx` `NAV`: an entry in the right group with `feature`
   (prefer a tab on an existing page over a new entry).
6. A new feature key needs the backend catalogue (`agent-index/backend/app-and-auth.md`).
7. Help: `<PageHelp pageKey title text guide="Page-Name#heading">`;
   `tests/test_help_docs.py` checks every `guide` value resolves.

## A tab or sub-tab

Add `{ key, label, feature? }` to the page's `TABS` and render its panel on
`tab === key`; add a `LABELS` entry only if it deserves its own crumb. Sub-tab:
add the parent tab to `nested`, the route needs `/:sub?`, the child calls
`usePathTab('<base>/<tab>', SUB_KEYS, default)` plus `<TabBar size="sm">`.
Moving a tab: add a `<Navigate replace>` for the old path.

## An API hook

In the domain's `src/api/<domain>.ts` (grep first): types, extend the key
factory, `use<Thing>` with `signal`, a mutation that invalidates the factory
prefix. Use `detailRequest` when the form needs per-field errors.

## A modal or form

`<Modal isOpen onClose title size footer={<ModalActions onClose primaryLabel formId={fid} primaryBusy={mut.isPending} />}>`
wrapping `<ModalForm id={fid} onSubmit={save}>`; `fid = useId()`; fields use
`form-group` + `form-label htmlFor` + `form-input`; field errors `<FieldError>` +
`aria-invalid`; a save failure `<Callout tone="danger">` (or `<SaveFailure>` /
`runSave` for catalogue dialogs); fresh state per open via `key` on the modal.
Confirms: `await useDialogs().confirm({ title, message, confirmLabel })`;
deletes: `useConfirmDelete()`. Never `window.confirm`/`alert`.

## New interface

Switch on, check Astral and Light at 1280px and 375px; fix only `[data-ui="next"]` CSS; tick checklist rows ([new-ui.md](../../../agent-index/frontend/new-ui.md)).

Finish: `python tools/verify.py` (rebuilds the agent index, runs lint,
typecheck and the vitest tests related to the changed files).
