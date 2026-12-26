---
name: change-dcim-or-circuits
description: Use when changing DCIM or circuit records, rack placement, ports, cabling and traces, power, circuit providers or A/Z terminations, or the forms and device views for them.
---

# Change DCIM or circuits

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/generated/feature-lookup.md`: rack placement, cable traces and A/Z termination edits.
- `agent-index/backend/other-subsystems.md`: DCIM and Circuits rows in "Key files" and "Gotchas, one per subsystem".
- `agent-index/frontend/shared-ui.md`: catalogue, modal and save helpers.
- Rules: `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`, `netcontrol/static/frontend/CLAUDE.md`.

## Steps

1. Put reusable domain rules in `netcontrol/dcim.py` or `netcontrol/circuits.py`. Look through `routes/db/dcim.py`, `routes/db/dcim_cables.py` and `routes/db/circuits.py` before writing a new query. Keep rack collision checks in the placement transaction with the rack row locked; devices occupy both faces. Circuit terminations use a site or a provider network, never both.
2. Follow the patterns in `netcontrol/routes/dcim.py` and `netcontrol/routes/circuits.py`: enforce feature and object scope on the server. When moving a record or swapping endpoints, check scope of the existing record and the proposed references, not only one side. Preserve the change log on mutations.
3. If a model changes, check lists, detail, create/update and deletion blockers, not just one form. When endpoints change, check trace and device views on both sides. Schema work uses the `add-db-table-or-query` skill.
4. Reuse `src/api/dcim.ts`, `src/api/circuits.ts`, `CatalogueParts`, `ModalForm` and the existing page hooks. Keep device details and the catalogue in sync after a write; use existing validation and in-use error states.
5. Run `tests/test_dcim.py` or `tests/test_circuits.py` as appropriate (both for cable-to-circuit changes), `tests/test_object_scope_features.py` for scope changes, and covering UI tests. Cover success, invalid references or collisions, in-use refusal, and read-only or out-of-scope callers. Update `docs/dcim.md` or `docs/circuits.md` for operator-facing changes.

Finish: `python tools/verify.py --strict` on the files in scope.
