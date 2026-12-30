# Testing and CI

Read this before you verify a change: which tests cover it, how the
Postgres-only suite gets its database, which CI step judges it, and how to run
that step locally. The per-file test list is in `agent-index/generated/test-files/`
(missing? Run `python tools/build_agent_index.py`).

## Backend test suite (`tests/`)

| Thing | Where / value |
|---|---|
| Runner config | `pytest.ini`: `pythonpath = .` (the `pytest` console script imports from the checkout), `addopts = -q`, `asyncio_mode = auto`, `asyncio_default_fixture_loop_scope = function`, `timeout = 120` + `timeout_method = thread` (dumps all stacks on a hang) |
| Plugins (`requirements-dev.txt`) | pytest-asyncio, pytest-cov, pytest-timeout, pytest-xdist |
| Database | PostgreSQL only. `PLEXUS_TEST_PG_URL` is required; no SQLite, no fallback to `APP_DATABASE_URL` |
| Layout | Flat `tests/test_*.py` (~420 files), helper modules (below), `tests/conftest.py` |

### How `tests/conftest.py` builds the database

1. At import it validates `PLEXUS_TEST_PG_URL`: scheme `postgresql://`/`postgres://`, a database name ending
   in `_test`, not `plexus`; else `pytest.UsageError` before anything imports `routes.*`.
2. It forces `APP_DB_ENGINE=postgres`, `APP_DATABASE_URL=<per-test DB>` and patches `routes.database`.
3. `pytest_runtestloop` hook: rebuilds `<name>_template` once with `init_db()` (schema, migrations, seed rows),
   before the first test so its `timeout` excludes the build (capped at 600 s).
4. Autouse `_pg_fresh_database`: if the previous test touched the DB, re-clone `<name>` from the
   template (`CREATE DATABASE ... TEMPLATE`, ~0.2 s). It clears process-global caches keyed by row ids
   (`netcontrol.routes.state` rate-limit / login-failure trackers and `HEALTH_PROBE`, `netcontrol.payload_cache`,
   `netcontrol.authz_cache`, `health_checks` / `hardware_components` memories, the meraki topology snapshot cache).
5. `routes.database._get_pg_pool` becomes a per-event-loop pool registry (pytest-asyncio, `asyncio.run` and the
   TestClient portal thread use different loops); after each test `_reset_db_singleton` closes every pool, every
   leaked `TestClient` (enter/exit are tracked), the audit chain lock and listener address maps.
6. Autouse `_fake_outbound_dns` patches `netcontrol.routes.net_guard._getaddrinfo`: every name resolves to
   `FAKE_RESOLVED_ADDRESS` (`198.51.100.80`), `localhost` to `127.0.0.1`. Patch it for failure cases.
7. Autouse `_trap_decode_stays_inline` sets the trap decode budget to infinity.

Under xdist each worker uses `<name>_<worker>` and `<name>_<worker>_template` (e.g. `plexus_test_gw0`).
**Concurrent pytest runs (parallel agents/worktrees) need distinct database names**: two runs on one name drop
each other's databases mid-test (masses of asyncpg errors).
`tools/upgrade_check.py` uses `<name>_upgrade_test` and `<name>_upgrade_fresh_test` on the same server.

### Test style and reusable helpers

- Async tests are plain `async def test_...` (auto mode) calling `routes.database` / `routes.db.*` directly.
  A leftover `@pytest.mark.asyncio` is harmless.
- HTTP tests: `import netcontrol.app as app_module`, env via `monkeypatch` (`APP_API_TOKEN=""`,
  `APP_REQUIRE_API_TOKEN=false`, `PLEXUS_DEV_BOOTSTRAP=1`), `TestClient(app_module.app, raise_server_exceptions=False)`,
  log in as `admin` / `netcontrol` (`POST /api/auth/login`), send `X-CSRF-Token` from the login JSON on writes.
  Many files define their own `_client` / `_login`; new tests use the shared helpers below.
- Optional SDKs (`boto3`, `botocore`, `netmiko`, `pysnmp`, `uvloop`) take `pytest.importorskip`: CI installs
  `requirements-dev.txt` only (no cloud SDKs).
- Invented data only: see `tests/CLAUDE.md`.

| Helper module | Use it for |
|---|---|
| `tests/mcp_helpers.py` | `CsrfClient` (logged in, sends CSRF), `admin_client(monkeypatch, request)`, `create_user`, `user_client`, `admin_id`, `create_token`, `enable_mcp`, `db_ctx`, `call`; for any admin/non-admin API test |
| `tests/pg_raw.py` | Raw asyncpg on the per-test DB, past the facade: `connect`, `execute`, `fetch`, `fetchval`, `table_exists`, `table_columns` |
| `tests/query_counter.py` | Statement counter for perf and query-shape tests: `count_statements(monkeypatch, executemany=, record=, only=)`, `statements_counted` (a `with` block); the `count_queries` fixture in `conftest.py` wraps it |
| `tests/snmp_health_fakes.py` | Fake SNMP `Agent`, `poll`, `add_host`, `res`, `evaluate`, `open_alerts` (poll health/alerts) |
| `tests/ldap_fakes.py`, `tests/oidc_fake.py`, `tests/saml_fake.py` | Fake python-ldap module, OIDC provider, SAML IdP (no network) |
| `tests/shell_harness.py` | `bash_path()`, `write_script()`: run `deploy/*.sh` on Linux and Windows |
| `tests/xlsx_reader.py` | `sheets()`: exported XLSX rows; `banding()`: row shading |

### Finding the tests that cover a module

1. Grep `agent-index/generated/test-files/` for the module or feature word (each line has the file's docstring
   summary).
2. Names follow features, not modules: `netcontrol/routes/config_backups.py` → `tests/test_config_backups_api.py`,
   `tests/test_config_backup_search.py`, `tests/test_config_backup_secrets.py`. Grep for the import too:
   `grep -l "routes.config_backups\|config_backups import" tests/*.py`.
3. For IPAM, Software, Upgrades, DCIM, Circuits or Monitoring, [feature lookup](generated/feature-lookup.md) joins selected UI actions,
   endpoints and explicit test candidates. `verify.py` adds those backend candidates and labels them
   separately from reference and filename matches.
4. `tools/coverage_gate.py` comments often name the test file for a module.
5. Cross-cutting: `tests/test_schema_index_order.py` (base schema vs migrations), and
   `tests/test_build_wiki.py`, `tests/test_help_docs.py`, `tests/test_aws_services.py` (read docs / frontend).

### Running tests

```bash
export PLEXUS_TEST_PG_URL=postgresql://plexus:<password>@127.0.0.1:5432/plexus_test   # name must end in _test
pytest tests/test_config_backups_api.py            # console script, as CI runs it (not python -m pytest)
pytest tests/test_a.py tests/test_b.py -k name -rA
pytest -n auto tests/test_a.py                      # xdist; only worth it for big files
```

- On Windows use `.venv\Scripts\pytest.exe`. `scripts/check.ps1 -Tests tests\test_foo.py` derives
  `PLEXUS_TEST_PG_URL` from `.env`, creates `plexus_test`, runs ruff + mypy + frontend checks + those files
  (via `python -m pytest`, same result given `pythonpath = .`).
- `-q` is in addopts: a run prints dots and a short result line (`2 passed in 0.5s`). Do not add `-q`:
  `-qq` drops that line, so read the exit code (`; echo "exit=$?"`) rather than grepping for "passed".
- Wait for a long run with the shell's background mode and its completion notice. Never a `sleep` loop
  grepping its log: a pattern misses `FAILED` or the dropped result line, a background loop has no
  timeout, and Git Bash has no `pgrep`.
- `-n auto` locally needs more lock memory (CI sets `max_locks_per_transaction = 1024`, `max_connections = 300`),
  or workers cloning the template fail with "out of shared memory".
- Run only the files covering the change; the full suite (~14 min with `-n 6`) and the coverage gate are CI's job.

### A scratch Postgres

The repo documents Docker only (`DEVSETUP.md`, `docs/database-backends.md`): start the compose Postgres on
loopback and create the test DB once:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
docker exec plexus-postgres psql -U plexus -d postgres -c "CREATE DATABASE plexus_test"
source scripts/dev-env.sh            # PowerShell: . .\scripts\dev-env.ps1
export PLEXUS_TEST_PG_URL="${APP_DATABASE_URL%/*}/plexus_test"
```

Without Docker, the `run-tests-locally` skill has a binary-zip recipe. Any reachable PostgreSQL 16 server works if the role may
`CREATE DATABASE` and `DROP DATABASE ... WITH (FORCE)` (conftest connects to the `postgres` maintenance DB); the
schema needs no `CREATE EXTENSION`.

## CI (`.github/workflows/`)

### Workflows and triggers

| Workflow | Trigger | Jobs |
|---|---|---|
| `ci.yml` (CI) | push to `main`/`master`, every pull request; PR runs cancel older ones | `changes`, `secret-scan`, `test-shard` (x4), `build-test`, `frontend`, `windows-agent`, `publish-edge` |
| `airgap.yml` | PR/push to main touching `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.env.example`, `requirements*.txt`, `netcontrol/version.py`, `scripts/fetch_pyodide.py`, `deploy/**`, the workflow; tags `v*.*.*`; weekly cron (Mon 05:23); manual | `bundle-and-install`: `deploy/airgap/bundle.sh`, offline `install.sh`, re-install, update to a newer bundle, roll back a broken one, restore a DB snapshot |
| `release.yml` | tag `v*.*.*`, manual (`release_tag`) | `ci-gate` (waits ≤60 min for a green `ci.yml` run of the commit), `validate-and-publish` (`python tools/check_release_consistency.py <tag>`, amd64 build, trivy CRITICAL/HIGH `ignore-unfixed` gate, multi-arch push `:<tag>` + `:latest` to GHCR), `airgap-bundle` (attaches bundle + `.sha256`, < 2 GiB) |
| `release-sbom.yml` | release published, manual | pip-audit CycloneDX SBOMs of `requirements-lock.txt` and `requirements-cloud-lock.txt` on the release |
| `wiki.yml` | push to main touching `docs/**`, `wiki/**`, `deploy/**/*.md`, `*.md`, `tools/build_wiki.py`, the workflow; manual | `python tools/build_wiki.py --out "$RUNNER_TEMP/wiki"` and push to `<repo>.wiki.git` |

### Change classification (`ci.yml` job `changes`)

`git diff --name-only BASE HEAD` (PR base sha, or `github.event.before` on push):

- `frontend=true` if any file is under `netcontrol/static/frontend/`.
- `backend=true` if any file is **outside** the frontend **and not `*.md`**.
- Both true if `.github/workflows/ci.yml` itself changed, or there is no usable base commit.
- A Markdown-only change runs setup, the wiki check, agent index build and the index/docs/frontend source tests in
  `build-test`, plus the repo rule check for agent docs. Frontend-only also runs the `frontend` job.

### `ci.yml` jobs and steps

| Job / step | Condition | Exact command |
|---|---|---|
| **secret-scan** (always) | | `./gitleaks git --no-banner --redact .` (gitleaks 8.30.1, SHA-256 verified, full history) |
| **test-shard** (backend only; matrix `shard` 1-4; Python 3.14, Postgres 16 service, `PLEXUS_TEST_SHARD=<k>/4`, `COVERAGE_FILE=.coverage.shard-<k>`) | | |
| Setup, Size Postgres | always | deps as in build-test; `ALTER SYSTEM SET max_locks_per_transaction = 1024`, `max_connections = 300`, restart |
| Tests, upload | always | `pytest -n auto --cov=netcontrol --cov=routes --cov-report=` (`tests/ci_shards.py` keeps this shard's files); artifact `coverage-shard-<k>` |
| **build-test** (needs `test-shard`, runs when a shard failed too; Python 3.14, Postgres 16 service, `PLEXUS_TEST_PG_URL=postgresql://plexus:plexus@localhost:5432/plexus_test`) | | |
| System deps | always | `sudo apt-get install -y --no-install-recommends libldap2-dev libsasl2-dev libssl-dev` |
| Install | always | `python -m pip install --upgrade pip && python -m pip install -r requirements-dev.txt` |
| Requirements locks | backend | `python tools/check_requirements_lock.py` |
| Compose validation | backend | `docker compose config --no-env-resolution --quiet`; same with `--profile geoip`; and `-f docker-compose.yml -f deploy/ubuntu-host-monitor.compose.yml` (env `POSTGRES_PASSWORD` set) |
| shellcheck | backend | `shellcheck --severity=warning deploy/*.sh deploy/airgap/*.sh` |
| systemd units | backend | `systemd-analyze verify deploy/systemd/plexus-server-agent@.service deploy/systemd/plexus-server-health.timer deploy/systemd/plexus-server-posture.timer deploy/systemd/plexus-host-monitor.service deploy/systemd/plexus-host-monitor.timer` |
| Lint | backend | `ruff check .` (`ruff.toml`: py314, line 120, rules E,F,I,UP,ASYNC) |
| Types | backend | `mypy netcontrol templates` (`mypy.ini`; many modules `ignore_errors = True`) |
| Update check | backend | `python tools/upgrade_check.py --from-ref <base>`; base = the newest green push run of `ci.yml` on the default branch (the edge build), else PR base / `before` |
| Wiki check | **always** | `python tools/build_wiki.py --check` |
| Agent index build | **always** | fails if `agent-index/generated` is tracked, then `python tools/build_agent_index.py` |
| Repo rule check | backend or agent doc | `python tools/check_rules.py` |
| pip-audit | backend | `bash tools/retry_on_network_error.sh pip-audit --progress-spinner off --timeout 60` |
| pip-audit cloud lock | backend | `... pip-audit -r requirements-cloud-lock.txt --progress-spinner off --no-deps --timeout 60` |
| pip-audit pip pin | backend | `... pip-audit -r requirements-pip.txt --progress-spinner off --no-deps --timeout 60` |
| SBOM + upload | backend | `pip-audit -r requirements-lock.txt -f cyclonedx-json -o sbom.cdx.json ...` and the cloud lock → `sbom-cloud.cdx.json` |
| bandit | backend | `bandit -q -c bandit.yaml -r netcontrol routes templates -ll -ii` (`bandit.yaml` skips B608 repo-wide) |
| Test shards passed | backend, a shard not green | fails the job |
| Coverage of the whole suite | backend | `coverage combine coverage-shards`, `coverage json -o coverage.json`, `coverage report --show-missing --fail-under=30` |
| Critical module gate | backend | `python tools/coverage_gate.py coverage.json` |
| Index, docs and frontend source tests | **not** backend | `pytest tests/test_build_agent_index.py tests/test_agent_index_runtime.py tests/test_agent_index_hooks.py tests/test_agent_index_impact.py tests/test_check_rules.py tests/test_build_wiki.py tests/test_help_docs.py tests/test_aws_services.py` |
| **frontend** (if frontend; Node 26; cwd `netcontrol/static/frontend`) | | `npm ci`; `npm run audit:gate` (`node scripts/audit-gate.mjs --audit-level=high`, minus `audit-allowlist.json`); `npm run lint`; `npm run typecheck`; `npm test`; `npm run build` (`tsc --noEmit && vite build && vite build -c vite.viewer.config.ts`) |
| **windows-agent** (backend; PowerShell 5.1) | | PSScriptAnalyzer errors in `deploy/windows/server-agent`; Pester on `tests/windows_agent`; `tests/windows_agent/ServiceLifecycle.ps1` installs a signed service and checks loopback HTTPS, restart, update and cleanup on a disposable Windows runner only |
| **publish-edge** | push to main, nothing failed/cancelled | amd64 image, `INSTALL_CLOUD_SDKS=true`, `PLEXUS_VERSION=<_FALLBACK_VERSION>+edge.<sha12>`, tags `:edge`, `:sha-<sha12>` on GHCR |

### Gates in detail

- **Coverage**: global floor 30% over `netcontrol` + `routes`, then `tools/coverage_gate.py` checks
  `DEFAULT_RULES`: ~170 per-file minimums, 20% to 100% (`netcontrol/app.py` 49%, health/trap modules 95%). A file
  missing from the report fails. Do not lower a rule to land a change. A new security-critical module gets a rule
  in the same change. Ad hoc: `python tools/coverage_gate.py coverage.json path:min`.
- **Update check** (`tools/upgrade_check.py`): `init_db()` of the old commit, then the tree's twice; compares
  tables/columns with a fresh DB. Catches a base-schema column without a migration, or a base-schema index on a
  migration-added column. It also stores the old commit's built-in compliance profiles first: a rule whose fields
  (type, pattern, sections, fix commands) differ from the tree's afterwards fails, for want of a migration. Exit 0 pass / 1 update fails / 2 could not run. Locally:
  `python tools/upgrade_check.py --from-ref origin/main` (needs `PLEXUS_TEST_PG_URL` and git).
- **Wiki** (`tools/build_wiki.py --check`, also on a Markdown-only change): every `docs/` file is in `PAGES` or
  `NOT_PUBLISHED` in `netcontrol/docs_catalog.py`; no link to a missing file; no unclosed code fence.
- **Agent index**: Git ignores `agent-index/generated/`; CI builds it and fails when the build does. Locally
  `python tools/verify.py` rebuilds it. A merge conflict there (an older branch): `git rm -r --cached agent-index/generated`.
- **Locks** (`tools/check_requirements_lock.py`): every `requirements.txt` entry pinned in `requirements-lock.txt`;
  `requirements-cloud-lock.txt` covers `requirements-cloud.txt` with the same shared pins. The image installs only
  the locks, so an unlocked dependency breaks it even when tests pass.
- **Secrets**: gitleaks over full history; never commit `.env`, `netcontrol.key`, `session.key`, local DB files.

### Reproducing CI from a dev box

- Run CI commands verbatim from the repo root (Git Bash works; `pytest.exe`, `ruff`, `mypy` from `.venv`).
- Local mypy may show Azure SDK typing errors CI does not (CI lacks the cloud SDKs).
- No local gh auth: read run/job/step data and annotations from the unauthenticated REST API
  (`/repos/<owner>/<repo>/actions/runs/<id>/jobs`, `/check-runs/<id>/annotations`).
- `build-test` stops at the first failing step: after a fix, the next step may fail.
- A failed test is in its `test-shard` log, not `build-test`. One shard locally: `PLEXUS_TEST_SHARD=2/4 pytest`.
- Branch rules require `build-test (3.14)`: it must fail, never be skipped, when a shard fails. A new shard
  count changes the matrix, `PLEXUS_TEST_SHARD` and the file count in the coverage step.

## Before you report a change, run…

Start with `python tools/verify.py`: ruff on the changed Python files,
`mypy netcontrol templates`, the pytest files that import or name the changed
modules (skipped without `PLEXUS_TEST_PG_URL`), frontend lint, typecheck and
`vitest related`, the wiki and rule checks, and an agent index rebuild (as
CI does). `--list` shows the plan,
`--full` adds `npm run build`, and `--strict` exits nonzero if any planned step is skipped.
A strict pass is not a full CI pass. Test selection is a heuristic: a module imported
by many tests (`routes.database`, `conftest.py`) is left to CI, and a test that
reaches the module only through the API can be missed; add those by name. The
table covers what it does not (bandit, coverage gates).

| Change | Commands |
|---|---|
| Python route / module (`netcontrol/`, `routes/`, `templates/`) | `ruff check .`; `mypy netcontrol templates`; `pytest <covering test files>`; `bandit -q -c bandit.yaml -r netcontrol routes templates -ll -ii` if it touches SQL, subprocess, crypto or file paths; a module with a `coverage_gate.py` rule: `pytest <files> --cov=netcontrol --cov=routes --cov-report=json:coverage.json` then `python tools/coverage_gate.py coverage.json <path>:<min>`; `python tools/build_agent_index.py` |
| DB schema / migration (`routes/database.py` SCHEMA, `routes/db/*`, `routes/migrations/`) | Above, plus `pytest tests/test_schema_index_order.py` and `python tools/upgrade_check.py --from-ref origin/main`; regenerate the agent index for new tables. Base-schema vs migration rules: `docs/database-backends.md` |
| Dependency | `python tools/check_requirements_lock.py`; the `pip-audit` steps above; update `ci.yml` if tests need a new service/SDK |
| `deploy/`, compose, Dockerfile | `shellcheck --severity=warning deploy/*.sh deploy/airgap/*.sh`; the three `docker compose config` commands; `systemd-analyze verify ...` (Linux only); tests using `tests/shell_harness.py`; CI runs airgap.yml |
| Frontend (`netcontrol/static/frontend/`) | in that dir: `npm run lint`, `npm run typecheck`, `npx vitest run <files>` (or `npm test`), `npm run build`; `npm run audit:gate` when `package*.json` changes; `python tools/build_agent_index.py` after adding/removing files |
| Docs only (`*.md`, `docs/`) | `python tools/build_wiki.py --check`; `pytest tests/test_build_wiki.py tests/test_help_docs.py tests/test_aws_services.py`; new `docs/` file → add to `PAGES` or `NOT_PUBLISHED` in `netcontrol/docs_catalog.py` |
| Any | grep changed files for real environment data (IPs, hostnames, names, account/resource ids); a `CHANGELOG.md` "Unreleased" entry for user-visible changes (`agent-index/operations.md`) |

## Gotchas

- Never point `PLEXUS_TEST_PG_URL` at a database you care about; conftest drops it. Parallel runs need different
  database names (see above).
- Python 3.14 is required: the code uses PEP 758 `except A, B:` (`SyntaxError` on older interpreters).
- The CI Postgres service digest should match `docker-compose.yml`'s `postgres` image; check both when bumping
  (Dependabot does not update workflow service images).
- `templates/` is linted, type-checked and bandit-scanned but not in `--cov`.
- Frontend tests run in Vitest's node environment and render with `react-dom/server`; no jsdom or Testing Library.
- The tree mixes CRLF and LF; run `ruff format`/`--fix` only on files you changed, never directories.
