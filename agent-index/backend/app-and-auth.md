# App startup, routing and auth

Read this when you add or change an API endpoint, a router mount, a background loop, a
permission/feature key, object-scope enforcement, or anything that returns secrets or errors.
Grep [../generated/api-routes/](../generated/api-routes/README.md) for built-in FastAPI URLs and their
explicit dependencies. For checks inside middleware or handlers, read the source; this guide explains what to reuse.
No `generated/` folder? Run `python tools/build_agent_index.py` first.

## Key files

| File | What it owns |
|---|---|
| `netcontrol/app.py` | `app`, `lifespan`, auth deps (`require_auth`, `require_feature`, `require_feature_method`, `require_admin`), CSRF guard, exception handlers, every `app.include_router` |
| `netcontrol/http_middleware.py` | `PlexusHTTPMiddleware`: correlation id, security headers, metrics, body limit, then guards `https_redirect_guard` → `api_rate_limit_guard` → `csrf_guard` |
| `netcontrol/routes/shared.py` | Session helpers, `_audit`, owner/admin checks, credential access, WebSocket session checks, SSH/config capture helpers |
| `netcontrol/routes/state.py` | Runtime config dicts, `_FEATURE_CATALOG` → `FEATURE_FLAGS` |
| `netcontrol/routes/auth.py` | Login/SSO routes, `_get_user_features` |
| `netcontrol/object_scope.py` | Inventory object scope (per access group) and its enforcement helpers |
| `netcontrol/routes/config_visibility.py` | Who reads device config raw vs masked |
| `netcontrol/secret_fields.py` | Write-only secret fields in settings payloads |
| `netcontrol/db_errors.py` | `client_error_for`: DB errors that are the caller's fault (409/422) |

## Startup (`lifespan` in `netcontrol/app.py`)

1. `_validate_startup_config()`, `db.ensure_supported_db_engine()`, `db.init_db()` (base schema + migrations, see [database.md](database.md)).
2. `_ensure_default_admin()`, legacy `auth.json` user import, re-encrypt legacy settings/cloud creds, `_load_persisted_security_settings()`.
3. Seed a fresh DB (`routes.seed`), built-in graph templates/CDEFs/config templates, built-in IPAM source.
4. Jobs: `_cleanup_expired_jobs()`, `reap_and_resume_jobs()` (see [jobs-and-playbooks.md](jobs-and-playbooks.md)), upgrade rehydrate, lab reconcile.
5. Size the default thread pool and the long-work pools (`netcontrol.executors.configure_pool("ssh"|"ansible", ...)`).
6. Start every background loop as `asyncio.create_task(...)` from one tuple; all except the `start_at_once` set go through `_start_jittered` (random 0-30 s delay). `_on_background_loop_done` logs a loop that dies.
7. Dispatchers/hooks: SIEM forwarder (`db.set_audit_event_hook`), notification channels (`db.set_alert_created_hook`), webhooks and change log (object-change hooks), flow collector, syslog/trap receivers, plugins (`plugin_registry.start`).
8. Shutdown (`finally`): `drain_running_jobs()`, stop plugins, cancel loops, stop receivers/dispatchers, `close_all_caches()`, `executors.shutdown_pools()`, `db.close_db_pool()` last.

**Background loop contract:** a loop is an `async def` with `while True: try: ...; await asyncio.sleep(...) except asyncio.CancelledError: raise except Exception: LOGGER.warning(... redact_value(str(exc)))`. Add it to the tuple in `lifespan`. Fire-and-forget tasks elsewhere go through `shared.supervise_task(task, label)` (`netcontrol/task_supervision.py`) so they are not garbage-collected and their errors are logged.

## Late-binding `init_*()`

Older route modules cannot import `netcontrol.app` (circular). They hold module globals and `app.py` injects
callables at import time: `shared.init_shared(verify_session_token)`, `init_auth(...)`, `init_admin(...)`,
`init_meraki_topology(_has_feature)`. A feature lookup outside an HTTP request (a WebSocket) imports
`_get_user_features` from `netcontrol.routes.auth`; `init_upgrades()` only makes the images folder.
**New modules should not add an `init_*`:** gate the router at mount time and use
`netcontrol.routes.shared` helpers (`request_session`, `_session_user`, `_session_user_id`,
`admin_session`, `caller_features`, `caller_is_admin`, `require_any_feature`) inside handlers.

## Auth dependencies (mount-time gates)

| Dependency | Passes when |
|---|---|
| `require_auth` | `PUBLIC_PATHS`/`WEBHOOK_PATHS`/`/static/` → no check; `APP_API_TOKEN` via `X-API-Token` or `Authorization: Bearer` → session `{"auth_mode": "token"}`; else a valid `session` cookie that `shared.session_rejection` accepts (user exists, not disabled, epoch, 24 h cap, idle timeout). Cached on `request.state.auth_session`; sets `current_actor`/`current_correlation_id`. `must_change_password` → 403 outside `PASSWORD_CHANGE_ALLOWED_PATHS` |
| `require_feature(key)` | admin, API token, or `key` in the user's features |
| `require_feature_method(key)` | read methods need `key`; POST/PUT/PATCH/DELETE also need `key.write` |
| `require_admin` | role `admin` or API token |

- Mount pattern: `app.include_router(x_router, dependencies=[Depends(require_auth), Depends(require_feature_method("<key>"))])`. Admin-only routes live on a separate `x_admin_router` mounted with `Depends(require_admin)`. POST routes that only read go on a router mounted with plain `require_feature`.
- WebSocket routers (`jobs_ws_router` etc.) are mounted **without** deps; the handler must call `shared.verify_ws_session(cookie, websocket)` and check features/scope **before** `websocket.accept()`, closing with 1008 otherwise (see `websocket_job` in `netcontrol/routes/jobs.py`).
- The API token is admin-equivalent everywhere (bypasses features and owner checks). `API_TOKEN_USER` (`netcontrol/account_rules.py`) is the username recorded for it.

## Sessions and CSRF

- Session cookie: itsdangerous-signed token (`create_session_token`, `verify_session_token`), `SESSION_MAX_AGE` 24 h, httponly, `samesite=strict`; key file `session.key` (override `APP_SESSION_KEY_FILE`). Re-issued when `_session_cookie_due`. Passwords: `netcontrol/password_hashing.py`.
- CSRF (`csrf_guard`): every POST/PUT/PATCH/DELETE under `/api/` with a session cookie needs `X-CSRF-Token` (also `X-CSRFToken`/`X-XSRF-Token`) bound to that session (`_validate_csrf_token`, `shared.session_binding`). Exempt: API-token callers, `WEBHOOK_PATHS`, `SAML_ACS_PATH`. Sign-in/registration are checked by `shared.origin_allowed` instead.
- `authz_cache` (`netcontrol/authz_cache.py`) caches user rows and features; DB writes decorated with `@invalidates` drop it.

## Features and access groups

- Feature keys: `_FEATURE_CATALOG` in `netcontrol/routes/state.py` (`gateable`, `writable` → `<key>.write`). `FEATURE_FLAGS` is derived from it. Extra permissions like `jobs.approve` are checked in handlers.
- A user's features = union of their access groups (`db.get_user_effective_features`), via `_get_user_features`; admins get all. No group membership → no features.
- Adding a feature: catalog entry; mount routers with it; if scoped users should keep it, enroll it in object scope (below), otherwise it is hidden from them (fail closed). Frontend nav keys match catalog keys (see `agent-index/frontend/`).

## Object scope (inventory scoping)

Full rules in the module docstring of `netcontrol/object_scope.py` and `docs/object-permissions.md`.

- Access group `object_scope` is `all` or `groups` (grants per inventory group, read or read+write, sub-groups included) plus per-model tenant/site scope rules (`routes/db/object_scope.py`).
- In a handler: `require_group(request, gid, write=...)`, `require_host`, `require_hosts`, `require_object_host`, `require_row`/`require_new_row`/`filter_rows`/`can_access` (by model in `MODELS`), `group_filter(request)` or `sql_condition(model, scope)` for list queries, `refuse_scoped(request)`. Scope object: `request_scope(request)`, `ws_scope(session)`, `scope_for_user(user)`.
- Out of read scope → **404 with the same body as an unknown id**; readable but not writable → 403 `READ_ONLY_DETAIL`; create outside write scope → 403 `WRITE_SCOPE_DETAIL`.
- Enrolment: mark every route of an enrolled router `@scoped("<kind>")` or `@scope_exempt("<reason>")`, list the router in `SCOPE_ENFORCED_ROUTERS`, the feature in `_ENFORCED_READ`. `tests/test_object_scope_api.py::test_every_route_of_an_enforced_feature_is_marked` fails on an unmarked route.

## Secrets in responses (read-only masking)

| Data | Rule / helper |
|---|---|
| Settings objects with secrets (SNMP, SIEM, channels, auth providers) | Mask on read `mask_secret_fields(obj, PATHS)` → `SECRET_MASK` (`••••••••`); on write `merge_secret_fields` keeps the stored value when the mask/blank comes back; `refuse_secret_reuse` / `refuse_endpoint_secret_reuse` when the destination (host/URL/port/TLS) changes; `seal_secret_paths`/`open_secret_paths` at rest. All in `netcontrol/secret_fields.py` |
| Device configuration (backups, drift, baselines, intended config, job output, lab, risk) | `netcontrol/routes/config_visibility.py`: raw only for admin/API token/`config-backups.write` with write scope on the host (`sees_raw_config`); else `mask_config_record` / `mask_config_rows` → `redact_config_text`, `secrets_masked: true`. OPNsense config.xml masked for everyone (`opnsense_masking`) |
| Credentials, secret variables | Values never returned |
| Logs | `netcontrol.telemetry.redact_value` / `redact_text` (key names from `netcontrol/secret_keys.py`) |

## Errors

- HTTP errors for `/api/` are rewritten by `http_exception_handler` to `{"ok": false, "error": {"code", "message"}, "detail"?}`; `detail` must be a string (or a dict with a `message`), it is passed through `redact_value`.
- **Never** put `str(exc)` in an `HTTPException` detail; log it (`redact_value(str(exc))`) and return a generic message. Unhandled exceptions → generic 500 (`_internal_error_response`).
- `asyncpg` unique/FK/range errors become 409/422 via `client_error_for` automatically (`database_exception_handler`); catch them yourself only for a better message (`netcontrol.db_errors.DUPLICATE`, `REFERENCE`).
- Validation errors → 422 `validation_error` with no input echoed.

## Audit and change events

- `await shared._audit(category, action, user=..., detail=..., correlation_id=shared._corr_id(request))` - fire-and-forget, never raises, trims `user`/`detail`. Stored by `db.add_audit_event` (hash-chained; `verify_audit_chain`), fanned to SIEM via the audit hook. Never put secret values in `detail`.
- Structured object-change events come from the DB facade (`@tracks_changes` in `routes/db/change_events.py`), not from routes; webhooks and the change log subscribe to them.

## Security rules from AGENTS.md, in code

- Generic error messages: above. Path confinement: `os.path.basename()` + `os.path.realpath()` check (example of a confinement check: `write_playbook_file` in `netcontrol/routes/playbooks.py`, which uses `normpath` + prefix).
- Credential mutations: `_can_modify(cred, session)` in `netcontrol/routes/credentials.py` (owner or API token; admins do **not** get other users' personal credentials; service credentials have admin routes). Using a credential: `shared.require_credential_access`.
- Secret variable mutations (and reads of their metadata): `shared.admin_session(request)` in `netcontrol/routes/secret_variables.py`.
- Object ownership (jobs etc.): `shared.require_owner_or_admin` / `is_owner_or_admin`.
- Object-level authorization: every handler that takes an object id checks the caller's right to that object, with the helpers of "Object scope" above or the owner check, and has a second-user test. The full rule is in `AGENTS.md`.

## Recipe: add an API endpoint / router

Steps: the `add-api-endpoint` skill (`.claude/skills/add-api-endpoint/SKILL.md`).

## Reuse, don't rewrite

`shared._audit`, `shared._corr_id`, `shared.request_session`, `shared.admin_session`, `shared._session_user(_id)`, `shared.caller_features`, `shared.require_any_feature`, `shared.require_owner_or_admin`, `shared.require_credential_access`, `shared.read_bounded_body`, `shared.uploaded_file`, `shared.time_param` (a time query parameter as aware UTC, 400 otherwise), `shared.ActiveLimit` (`DISCOVERY_RUNS`, `LIVE_STREAMS`) + `limit_websocket`, `shared.fan_out`, `supervise_task`, `object_scope.*` helpers, `config_visibility.mask_config_record/rows`, `secret_fields.*`, `telemetry.redact_value`, `db_errors.client_error_for`, `netcontrol.executors.run_long_blocking`, `netcontrol/payload_cache.py` (`PayloadCache`, `json_response`), `netcontrol/routes/background_jobs.py` (poll-style long tasks).

## Gotchas

- Router-level `require_auth` runs alongside feature gates that call it again; it is cached per request, do not bypass the cache.
- A WebSocket route has no HTTP deps: forgetting the session check before `accept()` is an auth bypass.
- Feature keys not listed in `object_scope._ENFORCED_READ` silently disappear for scoped users (fail closed) - a "403 for some users" bug is usually this.
- Out-of-scope reads must 404, not 403 (no existence leak).
- `request: Request = None` defaults exist so handlers can be called in-process; scope/masking helpers treat a missing request as a trusted server-side caller.
- Settings saved with a masked value must go through `merge_secret_fields`, or the mask overwrites the stored secret.
