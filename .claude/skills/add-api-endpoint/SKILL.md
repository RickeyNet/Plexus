---
name: add-api-endpoint
description: Use when adding or changing a Plexus backend HTTP endpoint or router in netcontrol/routes/ - a new route, a new router module, a new feature gate, or a change to who may call a route.
---

# Add an API endpoint or router

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/app-and-auth.md`: "Auth dependencies", "Features and access groups",
  "Object scope", "Secrets in responses", "Errors", "Audit and change events"
  (line ranges: `agent-index/generated/sections/backend-app-and-auth.md`).
- Maps: `agent-index/generated/api-routes/`, `agent-index/generated/backend-files/` (the `routes-http` pages),
  `agent-index/generated/feature-keys/` (what a key gates), `agent-index/generated/hook-endpoints/` (callers).
- Code: `netcontrol/app.py` (router mounts), `netcontrol/routes/tool_history.py`
  (model module), `tests/mcp_helpers.py`.

## Steps

1. Search first: grep both maps for an existing module of the domain; add to
   it rather than starting a new one.
2. New module `netcontrol/routes/<area>.py`: module docstring (endpoints,
   feature, scope rule), `router = APIRouter(prefix="/api/<area>")`, Pydantic
   bodies with `Field` limits, `import routes.database as db`.
3. DB access only through `db.<fn>` (add functions with the `add-db-table-or-query`
   skill); no SQL in routes.
4. Mount in `netcontrol/app.py` next to related routers with the right gate
   (`require_feature_method("<key>")` for a read/write split; a separate admin
   router with `require_admin`). A new feature key goes in `state._FEATURE_CATALOG`.
5. Scope: if the feature is in `_ENFORCED_READ`, mark every route
   `@scoped`/`@scope_exempt` and add the router to `SCOPE_ENFORCED_ROUTERS`.
   Every id the handler takes (path, query, body, parent, bulk list) gets an
   object check: an `object_scope` helper or the owner check (`AGENTS.md`,
   "Security Rules", object-level authorization).
6. Errors: `HTTPException(404, "X not found")`, generic messages, never the text
   of an unexpected exception (`tools/check_rules.py` enforces this). Mask
   secrets for read-only users.
7. Audit every state change with `_audit(...)` and `_corr_id(request)`.
8. Tests: `tests/test_<area>.py` using `tests/mcp_helpers.py` (`admin_client`,
   `user_client(admin, features=[...], read_groups=[...])`, `CsrfClient`); cover
   401/403, read-only vs write, and a second user without access to the
   object: 404 as for an unknown id, nothing changed. Also run
   `tests/test_object_scope_api.py` if the router is scoped.
9. Frontend hook or page: the `add-frontend-page` skill.
10. Finish: `python tools/verify.py` (it rebuilds the agent index).
