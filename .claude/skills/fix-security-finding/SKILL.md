---
name: fix-security-finding
description: Use when fixing a Plexus security finding, authorization bug, auth bypass, secret leak or missing permission check, or writing its fix(security) changelog entry and commit message.
---

# Fix a security finding

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/app-and-auth.md`: "Auth dependencies", "Sessions and
  CSRF", "Object scope", "Secrets in responses", "Security rules from
  AGENTS.md, in code" (`agent-index/generated/sections/backend-app-and-auth.md`).
- Maps: `agent-index/generated/api-routes/` (each route's gate).
- Folder rules: `netcontrol/routes/CLAUDE.md`.
- Code: `netcontrol/app.py`, `netcontrol/routes/shared.py`,
  `netcontrol/object_scope.py`, `netcontrol/routes/config_visibility.py`,
  `netcontrol/secret_fields.py`, `netcontrol/account_rules.py`.

## Steps

1. The finding, its reproduction, verdict and open gaps stay in the private
   security notes, outside this repo. Never write them here, and never recreate
   the git-ignored SECURITY_AUDIT.md, SECURITY_ENHANCEMENTS.md or
   potentialbugs*.md files.
2. Find the gate: grep the route map, then the handler. Reuse the helpers
   (`require_feature_method`, `require_admin`, `admin_session`,
   `require_owner_or_admin`, `require_credential_access`, `_can_modify`,
   object scope helpers, `mask_config_record`, `merge_secret_fields`); add none.
   Out of scope answers 404 like an unknown id.
3. The server API token is admin-equivalent and has no cookie: give checks its
   session, and store its work under `API_TOKEN_USER`, never `admin`.
4. Fix the class: grep sibling routes, WebSocket handlers and in-process
   callers for the same pattern and fix them in the change.
5. Never remove a safeguard or a documented limitation to hide a finding.
6. Regression test that fails without the fix, invented data only:
   `tests/mcp_helpers.py` (`admin_client`, `user_client`, `CsrfClient`); token
   pattern `tests/test_api_token_credential_routes.py`; also
   `tests/test_feature_write_permissions.py`, `tests/test_object_scope_api.py`,
   `tests/test_csrf_session_binding.py`. Assert the refusal and that the
   allowed caller still passes.
7. Public text in general terms: no exploit detail, reproduction steps,
   finding numbers or pointer to the private notes. `CHANGELOG.md` under
   Unreleased: `- Security: ...` (what is refused now, what it was before, docs
   link), then `- Upgrade guidance: ...` (migration, what operators see or do).
   Update `AUTHORIZATION_MATRIX.md` and the `docs/` page of a changed rule.
8. Commit message for the user: `fix(security): <what>`, a before/now body,
   then the tests and docs updated.
9. `tools/check_rules.py` guards `exc-in-response` and `ws-accept-before-auth`.

Finish: `python tools/verify.py` (it rebuilds the agent index).
