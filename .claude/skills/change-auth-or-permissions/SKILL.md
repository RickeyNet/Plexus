---
name: change-auth-or-permissions
description: Use when building Plexus sign-in or authorization features - a provider (local, LDAP, RADIUS, TACACS+, OIDC, SAML), session or password rules, a feature key or Modify level, access groups, object scope, the API token, or the secret variable Usable by rule.
---

# Change authentication or permissions

## Inputs

- `agent-index/backend/app-and-auth.md`: "Auth dependencies", "Sessions and
  CSRF", "Features and access groups", "Object scope", "Gotchas".
- `agent-index/operations.md`: "Outside consumers".
- Folder rules: `netcontrol/routes/CLAUDE.md`.
- Code: `netcontrol/routes/auth.py` (`_identify_login`), `netcontrol/oidc.py`,
  `netcontrol/saml.py`, `netcontrol/routes/state.py`, `netcontrol/object_scope.py`,
  `netcontrol/account_rules.py`, `routes/secret_resolver.py`, `netcontrol/job_inputs.py`.
- Docs: `AUTHORIZATION_MATRIX.md`, `docs/object-permissions.md`, `docs/sso-oidc.md`.

Bug in an existing gate: the `fix-security-finding` skill. Gating one route:
the `add-api-endpoint` skill.

## Steps

1. Providers fail closed: an ambiguous directory match, an empty user or bind
   password or a bad config rejects, never guesses. Keep the
   `fallback_to_local` / `fallback_on_reject` matrix in `_identify_login`.
2. Secure transport is the default (LDAPS, RADIUS Message-Authenticator). A
   weaker mode needs an opt-in; a save without the field keeps
   the stored value. Mask secrets with `merge_secret_fields`.
3. External accounts re-sync role and groups on every sign-in
   (`resync_external_account`); never let a provider adopt a local account.
4. New feature key or Modify level: `_FEATURE_CATALOG` (`writable` adds
   `<key>.write`), router gate `require_feature_method`, `object_scope._ENFORCED_READ`
   (and `_NO_WRITE`) or scoped users lose it, frontend `canWriteFeature` from
   `useAuthStatus` to hide write buttons. Existing groups gain nothing;
   say who to grant in the changelog.
5. Object scope filters rows on the server (`filter_rows`, `sql_condition`),
   404 outside read scope; the UI helpers in `lib/objectScope.ts` only hide
   buttons.
6. The API token is admin-equivalent; record its work as `API_TOKEN_USER`.
7. Secret Usable by: `may_use_secret` and `rule_allows`; check at launch and
   again when the queue starts the job.
8. A default that tightens keeps working settings on upgrade where safe, warns
   in the security check, and adds `Upgrade guidance:` to `CHANGELOG.md`.
9. Update `AUTHORIZATION_MATRIX.md` and the docs (`write-user-docs` skill).
   Never rename a shipped feature key or SSO callback path.
10. Tests, invented data: the fallback matrix (`tests/test_auth_ldap.py`,
    `tests/test_auth_radius.py`, `tests/test_sign_in_transport_defaults.py`),
    OIDC (`tests/test_oidc_login_api.py`),
    levels (`tests/test_feature_write_permissions.py`), a scoped user
    (`tests/test_object_scope_rules.py`, `tests/test_object_scope_api.py`), the token
    (`tests/test_api_token_work_owner.py`).

Finish: `python tools/verify.py` (it rebuilds the agent index).
