# Operations: build, deploy, configure, release

Operator guides: `deploy/DEPLOYMENT.md`, `deploy/airgap/README.md`, `DEVSETUP.md`.
CI: `agent-index/testing-and-ci.md`. Architecture: `agent-index/backend/` and `agent-index/frontend/`.

## Image (`Dockerfile`)

| Stage | What it does |
|---|---|
| 1 `frontend-build` (`node:26-alpine`, digest-pinned) | `npm ci --no-audit --no-fund`, copies `netcontrol/static/{css,fonts,img}` and the SPA, `npm run build` |
| 2 runtime (`python:3.14-slim`, digest-pinned) | apt upgrade + `libldap2-dev libsasl2-dev libssl-dev gcc gosu git openssh-client`; `pip install --require-hashes -r requirements-pip.txt`, then `-r requirements-lock.txt` (or `requirements-cloud-lock.txt` when `INSTALL_CLOUD_SDKS=true`), then **uninstalls pip**; installs collections from Ansible Galaxy (`requirements-ansible.yml`), falling back to the same releases at pinned Git commits (`requirements-ansible-git.yml`); `COPY . .`; `python scripts/fetch_pyodide.py` when `INCLUDE_PYODIDE=true`; deletes everything in `netcontrol/static/frontend` except `dist/` and copies the built `dist/`; user `plexus` (uid 1000) |

- Build args: `INSTALL_CLOUD_SDKS` (default `false` in the Dockerfile, `true` in compose and published images),
  `INCLUDE_PYODIDE` (default `true`), `PLEXUS_VERSION`, `PLEXUS_GIT_SHA` (baked into env for `/api/version`).
- `deploy/build-ca/*.crt`: extra PEM CAs trusted by apt/pip/npm during the build (TLS-inspecting proxies); empty by default.
- Entrypoint `deploy/docker-entrypoint.sh` runs as root, creates/chowns `/app/state/software_images` and
  `/app/state/updates`, then drops to `plexus`. CMD `python templates/run.py --host 0.0.0.0 --port 8080`.
- Outbound HTTPS trust: before dropping to `plexus` the entrypoint runs `scripts/trusted_ca.py` (the image's
  root-owned copy, `/usr/local/lib/plexus/trusted_ca.py`, with `python -I`). With a CA certificate in
  `certs/trusted-ca/` (host directory, read at every start) or `deploy/build-ca/` (in the image), it writes
  `/etc/ssl/plexus-ca-bundle.pem` (certifi's bundle plus those) and the entrypoint exports `SSL_CERT_FILE`, which
  `httpx` reads (`outbound_http._system_trust_context`). None added, or `SSL_CERT_FILE` / `SSL_CERT_DIR` set in
  `.env`: nothing changes. The cloud SDKs do not read it (`known-issues.md`). User steps: `deploy/FIREWALL.md` 7d;
  the text of a warning that names the directory: `outbound_http.inspection_remedy`. Tests: `tests/test_trusted_ca.py`.
- Healthcheck: `GET http://127.0.0.1:8080/api/health`. `.dockerignore` excludes `.env`, `*.key`, `*.pem`, `certs/`, `*.db`, venvs, caches.

## Compose

| File | Services / purpose |
|---|---|
| `docker-compose.yml` | `plexus` (container `plexus-app`, image `${PLEXUS_IMAGE:-plexus-app:local}`, `env_file: .env`, 3g limit); `postgres` (`postgres:16-alpine`, container `plexus-postgres`, tuning via `POSTGRES_*` vars, 2g limit); `nginx` (container `plexus-nginx`, fixed IP on the `plexus` network, ports 80/443, `deploy/nginx.conf`, `./certs`); `geoipupdate` (profile `geoip`, GeoLite2-ASN into `plexus-geoip`) |
| `docker-compose.dev.yml` | Never auto-loaded. Publishes Postgres on `127.0.0.1:5432` and bind-mounts the repo `netcontrol.key` read-only over `/app/state/netcontrol.key` (`create_host_path: false`). Dev only |
| `deploy/ubuntu-host-monitor.compose.yml` | Opt-in override: mounts the host monitor report dir read-only, sets `APP_HOST_MONITOR_DIR` (`docs/ubuntu-host-monitoring.md`) |

App ports: `127.0.0.1:8080` (behind nginx), `2055/udp` NetFlow, `6343/udp` sFlow, host `162/udp` → container
`10162` SNMP traps, `1514/udp+tcp` syslog, `6514/tcp` syslog TLS, `57500/tcp` streaming telemetry. Volumes: `plexus-db` → `/app/state` (keys,
floor plans, software images), `plexus-postgres`, `plexus-geoip`; bind mounts `./certs`, `./software_images`,
`./state/updates` (rw), `./state/update-status` (ro). Compose sets `APP_DB_ENGINE`, `APP_DATABASE_URL` (host
`postgres`), `APP_SESSION_KEY_FILE`, `APP_ENCRYPTION_KEY_FILE`, `PLEXUS_SOFTWARE_IMAGES_DIR`, `PLEXUS_UPDATES_DIR`,
`PLEXUS_UPDATE_STATUS_DIR`, `APP_FLOW_ASN_DB`, `GEO_FLOOR_PLAN_DIR`, `FORWARDED_ALLOW_IPS` (= nginx's address).
`deploy/nginx.conf` overwrites `X-Forwarded-For` with `$remote_addr`; the app trusts it only from nginx.
Memory and CPU at 100 to 10,000 devices, and disk per device, syslog message and flow record:
[server-sizing.md](server-sizing.md).

## `deploy/`

| Path | Purpose |
|---|---|
| `DEPLOYMENT.md` | Operator guide: Docker install, `.env` reference, start, verify, TLS, firewall, day-to-day ops |
| `windows/server-agent/` | Windows Server health service: signed PowerShell installer, service host built locally with .NET Framework, versioned updates and removal. See its `README.md`. |
| `FIREWALL.md` | UFW reference ruleset and flow-packet verification |
| `setup.sh` | Run once: creates `.env` (random `POSTGRES_PASSWORD`) and `certs/`; `--with-api-token` / `PLEXUS_ENABLE_API_TOKEN=true` also generates `APP_API_TOKEN`. Idempotent |
| `bootstrap.sh` | Fresh Ubuntu 24.04/26.04 → running stack (install dir `PLEXUS_INSTALL_DIR`, default `/opt/plexus`), installs updater units |
| `upgrade.sh` | Upgrade a running install: git mode (`--ref`, build locally), `--image <ref>` (pull), `--bundle <dir>` (offline); `--rollback [--restore-db]`, `--forward-only`, `--no-host-files`. DB snapshot under `state/backups/upgrades/`, health gate, rollback record |
| `plexus-updater.sh` | Root host agent for in-app updates (see below) |
| `backup.sh` + `plexus.cron` | `pg_dump` + `/app/state` archive (keys!) to `BACKUP_DEST`; cron file for `/etc/cron.d/plexus` |
| `docker-entrypoint.sh` | Image entrypoint (above) |
| `nginx.conf` | TLS termination, WebSocket upgrade map, client-address and body-size/connection limits |
| `systemd/plexus-updater.{path,service}` | Path unit watches `@INSTALL_DIR@/state/updates/request.json`, runs `plexus-updater.sh` |
| `systemd/plexus-server-agent@.service`, `plexus-server-health.timer` (minutely), `plexus-server-posture.timer` (30 min) | Linux server agent on monitored hosts (`netcontrol/server_health_agent.py` installed to `/usr/local/lib/plexus/`) |
| `systemd/plexus-host-monitor.{service,timer}` | Local Ubuntu host posture report every 30 min (`netcontrol/ubuntu_host_monitor.py`) |
| `airgap/bundle.sh`, `airgap/install.sh` | Build offline bundle (app, supporting and runner images, host packages, repo) online; install/update/roll back on the offline VM (`--docker-only`, `--skip-backup`). `upgrade.sh` installs the runner service and saves its previous image ids. |
| `plexus-environment.sh`, `plexus-environment.py` | Signed Ansible environment export/import on the runner host. See [isolated Ansible runs](backend/ansible-isolation.md) and `deploy/DEPLOYMENT.md`. |
| `airgap/README.md`, `VM_SETUP.md`, `RELEASE_NOTES_v1.0.0.md` | Air-gap procedure, VM prep, bundle release notes |
| `build-ca/README.txt` | Extra build CAs (above) |

## In-app updates (`netcontrol/routes/admin_updates.py`)

Routes `GET/PUT /api/admin/updates/config`, `GET .../status`, `POST .../check`, `POST .../apply`,
`POST .../rollback`, `GET .../progress`. Channels: `release` (GitHub Releases, pulls `<image>:<tag>`), `edge`
(newest main commit whose CI passed, pulls `:sha-<12>` published by `ci.yml` `publish-edge`), `git` (fetch + local
build), `disabled` (air-gap installs). Default from `PLEXUS_UPDATE_CHANNEL` until an admin saves one.
The app has no Docker socket: apply writes `request.json` into `PLEXUS_UPDATES_DIR`; the host path unit runs
`deploy/plexus-updater.sh` as root, which validates (forward-only) and runs `deploy/upgrade.sh`, writing
`request.inprogress.json`, `result.json`, `upgrade.log`, `rollback.json` into the root-owned
`PLEXUS_UPDATE_STATUS_DIR` (mounted read-only in the app). Version comparison drops SemVer `+build` metadata.

## Environment variables (`.env.example`; names and purpose only)

| Group | Variables |
|---|---|
| Listener / TLS | `APP_HOST`, `APP_PORT`, `APP_RELOAD`, `APP_EXPOSE`, `APP_HTTPS`, `APP_HSTS`, `APP_HSTS_MAX_AGE`, `APP_HTTPS_REDIRECT`, `APP_CORS_ORIGINS` (also the allowed `/ws/*` origins) |
| API protection | `APP_API_RATE_LIMIT_ENABLED`, `APP_API_RATE_LIMIT_WINDOW`, `APP_API_RATE_LIMIT_MAX_READ`, `APP_API_RATE_LIMIT_MAX_WRITE`, `APP_REQUIRE_API_TOKEN`, `APP_API_TOKEN` (static admin-equivalent token, empty by default), `APP_ALLOW_SELF_REGISTER` |
| Database | `APP_DB_ENGINE` (only `postgres`), `APP_DATABASE_URL`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`; tuning `POSTGRES_SHARED_BUFFERS`, `POSTGRES_EFFECTIVE_CACHE_SIZE`, `POSTGRES_WORK_MEM`, `POSTGRES_MAINTENANCE_WORK_MEM`, `POSTGRES_MAX_WAL_SIZE`, `POSTGRES_RANDOM_PAGE_COST`; pool `APP_DB_POOL_MAX`, `APP_DB_POOL_MIN`, `APP_DB_POOL_ACQUIRE_TIMEOUT`, `APP_DB_STATEMENT_CACHE_SIZE`; `APP_AUTHZ_CACHE_TTL` |
| Jobs | `APP_MAX_CONCURRENT_JOBS`, `APP_SHUTDOWN_JOB_GRACE_SECONDS`, `APP_PLAYBOOK_HOST_CONCURRENCY`, `APP_DEVICE_OP_CONCURRENCY`, `APP_JOB_EVENT_BATCH_SIZE`, `APP_JOB_EVENT_FLUSH_SECONDS` |
| Flows | `APP_NETFLOW_ENABLED`, `APP_NETFLOW_PORT`, `APP_SFLOW_PORT`, `APP_FLOW_RETENTION_HOURS`, `APP_FLOW_AGGREGATION_INTERVAL_SECONDS`, `APP_FLOW_ASN_DB`, `COMPOSE_PROFILES` (`geoip`) |
| Security toggles | `APP_ENABLE_DOCS` (OpenAPI UI), `APP_SSRF_ALLOW` (outbound allowlist; empty = enforce guard), `PLEXUS_FEDERATION_ALLOW_HTTP`, `PLEXUS_MAX_IMAGE_UPLOAD_MB`, `APP_MAX_REQUEST_BODY_MB` |
| Compose network | `PLEXUS_NETWORK_SUBNET`, `PLEXUS_NGINX_IP` (change together) |
| Storage / updates | `GEO_FLOOR_PLAN_DIR`, `PLEXUS_UPDATE_CHANNEL` (`release`/`edge`/`git`/`disabled`) |
| First boot | `PLEXUS_INITIAL_ADMIN_USERNAME`, `PLEXUS_INITIAL_ADMIN_PASSWORD`, `PLEXUS_DEV_BOOTSTRAP` (skip forced password change; never in prod), `PLEXUS_FORCE_ADMIN_PASSWORD_RESET`, `PLEXUS_BREAKGLASS_LOCAL_ADMIN` |

Set outside `.env.example`: `APP_ENV` (`dev` from `scripts/dev-env.*`), `APP_SESSION_KEY_FILE`,
`APP_ENCRYPTION_KEY_FILE`, `PLEXUS_VERSION`, `PLEXUS_GIT_SHA`, `PLEXUS_UPDATES_DIR`, `PLEXUS_UPDATE_STATUS_DIR`,
`PLEXUS_SOFTWARE_IMAGES_DIR`, `FORWARDED_ALLOW_IPS`, `APP_HOST_MONITOR_DIR`, `PLEXUS_TEST_PG_URL` (tests), `PLEXUS_LOAD_PG_URL` (`tools/load_scratch.py`),
`PLEXUS_BACKEND_URL` (Vite proxy), `APP_ANSIBLE_ISOLATION`, `APP_ANSIBLE_BROKER_SOCKET`, `PLEXUS_RUNNER_IMAGE` (see `deploy/DEPLOYMENT.md`).

## Key files

| File | Read by | Default path | Env override | Notes |
|---|---|---|---|---|
| `netcontrol.key` | `routes/crypto.py` (`KEY_FILE`) | repo root | `APP_ENCRYPTION_KEY_FILE` (compose: `/app/state/netcontrol.key`) | Encrypts stored secrets (credentials, API keys, SNMP/notification secrets). Losing it = secrets unrecoverable; `backup.sh` saves it. Legacy `routes/netcontrol.key` auto-migrates |
| `session.key` | `netcontrol/app.py` (`SECRET_KEY_FILE`) | repo root | `APP_SESSION_KEY_FILE` (compose: `/app/state/session.key`) | Session signing; loss logs everyone out. Legacy `routes/session.key` auto-migrates |

Source runs and the container use different keys by default, so a secret saved in one cannot be decrypted in the
other (DEVSETUP.md, "One database, two key files"). Never read, print or commit these files or `.env`.

## `scripts/` and `tools/`

| Path | One line |
|---|---|
| `scripts/dev-up.ps1` | Windows one-command loop: dev Postgres, `dev-env.ps1`, backend `--reload` + Vite windows |
| `scripts/dev-env.ps1`, `scripts/dev-env.sh` | Export `APP_DB_ENGINE`, `APP_ENV=dev`, `APP_DATABASE_URL` (127.0.0.1) from `.env`; activate `.venv` (dot-source / `source`) |
| `scripts/check.ps1` | Local CI mirror: ruff, mypy, eslint, tsc, vitest; `-Tests`, `-Build`, `-SkipFrontend`, `-SkipPython` |
| `scripts/fetch_pyodide.py` | Download pinned Pyodide (SHA-256 checked) into `netcontrol/static/vendor/pyodide` for the Topology HTML export |
| `scripts/reset_admin_password.py` | Reset/create a local admin account |
| `scripts/plexus_ansible_inventory.py` | Ansible dynamic inventory from the Plexus API |
| `tools/build_agent_index.py` | Writes `agent-index/generated/` (maps split per area, guide section maps); not tracked, each checkout and CI builds it |
| `tools/stage.py` | Index-only batch staging for the commit-staging skill: `survey`, `add`, `hunks`/`add-hunks`, `changelog`, `verify` (on an export of the index), `batch` |
| `tools/build_wiki.py` | Builds the GitHub wiki from docs (`--out DIR`), `--check` in CI; page list in `netcontrol/docs_catalog.py` |
| `tools/coverage_gate.py` | Per-module coverage minimums over `coverage.json` |
| `tools/upgrade_check.py` | Start the working tree on a DB made by an older ref (`--from-ref`) |
| `tools/load_scratch.py` | Fill a scratch database with an invented company and keep load on it (below) |
| `tools/check_requirements_lock.py` | Locks cover `requirements.txt` / `requirements-cloud.txt` |
| `tools/check_release_consistency.py` | `_FALLBACK_VERSION` == newest `## X.Y.Z` in CHANGELOG.md (== tag if given) |
| `tools/migrate_sqlite_to_postgres.py` | Move a legacy SQLite `netcontrol.db` into Postgres (`--dry-run`, `--with-checksums`) |
| `tools/retry_on_network_error.sh` | Retry a command up to 3x only on network errors (wraps pip-audit in CI) |

Requirements: `requirements.txt` (runtime), `requirements-dev.txt` (test/lint tools; CI installs this),
`requirements-cloud.txt` (AWS/Azure/GCP SDKs), hashed `requirements-lock.txt` / `requirements-cloud-lock.txt`
(what the image installs), `requirements-pip.txt` (hashed pip pin). Dependabot (`.github/dependabot.yml`) covers
pip, github-actions, npm (frontend), docker and docker-compose.

### Load tool (`tools/load_scratch.py`)

For sizing a server. Polls, syslog, NetFlow, vendor API collections and cloud discoveries go through the code that
stores real ones; only the device read is invented (no packet leaves the machine). From the Plexus venv:

```
createdb plexus_scratch
PLEXUS_LOAD_PG_URL=postgresql://plexus@127.0.0.1:5432/plexus_scratch python tools/load_scratch.py \
  --switches 40 --routers 5 --firewalls 5 --access-points 20 --ping-only 10 --api-devices 10 \
  --cloud-resources 10 --syslog-rate 50 --flow-rate 200 --duration 60
```

- Rates are per second over all devices. `--duration 0` fills and polls once; also `--poll-interval` (300 s) and
  `--collect-interval` (3600 s). `--simulate N` runs N simulated seconds with no waiting: the app's and the database's clock
  move one poll interval per step, with the roll-ups every step, the SLA pass and collections hourly, baselines every
  6 hours, no retention, and the table sizes after each simulated day (`growth` in the report). The JSON report has the counts, sweep times, rows stored and lost, database size.
- Refused: a database name without the word `scratch`, one holding other hosts, notification channels, log sinks,
  webhooks, or vendor or cloud sources it did not make, a second run at the same time, fewer devices than it holds.
  Run again after a stop to continue, or with larger counts to grow. It deletes nothing.
- The flow roll-up and retention loops never run, and without `--simulate` neither do the metric and history
  roll-ups (the usage text says so too): `database_mb` over a long run is larger than a real server's. Use it for
  the rate of growth, not for the size after a retention period.
- From a checkout the app writes its session key file in the repository root (git ignores it); set
  `APP_SESSION_KEY_FILE` elsewhere or delete it.
- To open the database in Plexus meanwhile, first turn polling off in Settings > Monitoring: the app would ping the
  invented addresses (198.18.0.0/15) and store them as down.

## Versioning and release notes

- Runtime version (`netcontrol/version.py`): `PLEXUS_VERSION` env → `VERSION` file at repo root →
  `_FALLBACK_VERSION`. Git SHA from `PLEXUS_GIT_SHA`. Edge builds report `<fallback>+edge.<sha12>`.
- Release = push tag `vX.Y.Z` on a commit CI passed; `release.yml` requires `_FALLBACK_VERSION` to equal the tag and
  the first `## X.Y.Z` heading in `CHANGELOG.md`. Bump `VERSION` and `_FALLBACK_VERSION` together.
- `CHANGELOG.md` format: `# Changelog`, then `## Unreleased`, then `## X.Y.Z - YYYY-MM-DD` sections, newest first.
  Entries are single-line bullets: `- Area: ...` (e.g. `Configuration:`, `Dashboard:`, `IPAM:`), `- Fixed: ...`,
  `- Security: ...`, `- Docs: ...`. Written for operators: what changed, what it was before, the API/env names
  involved, and links to docs. New entries go under `## Unreleased`. No commit ids, no real environment data.
- `## 1.0.0` is the first published release; the lower sections (0.1.0 to 1.1.0) are unpublished dev builds that
  keep their old numbers, so headings are not in numeric order.
- `RELEASE_NOTES.md` is an older free-form summary ("Unreleased changes after 1.0.2", `###` topic sections);
  nothing checks it. `deploy/airgap/RELEASE_NOTES_v1.0.0.md` belongs to the air-gap bundle.

## Outside consumers (rename with care)

Callers outside the repo hold these names, so grep and the generated maps never show them as used. Renaming or
removing one breaks deployed installs silently: keep the old name working (a redirect, an alias, a legacy key) or
mark the change as breaking in `CHANGELOG.md`.

- **URLs registered with a third party:** OIDC callback `GET /api/auth/oidc/callback` and SAML ACS
  `POST /api/auth/saml/acs` (set at the identity provider). Each install also stores the full OIDC
  `redirect_uri`, which sign-in sends as stored, and the `oidc_tx` sign-in cookie only reaches paths under
  `/api/auth/oidc` (`netcontrol/routes/auth.py`), so a callback moved outside it never gets the cookie.
  ChatOps `POST /api/chatops/slack/commands`, `.../slack/interactivity`, `.../teams`, `.../webex`,
  `.../matrix` (set in the chat app).
- **Clients on other hosts:** server agents post to `POST /api/server-agent/v1/report`
  (`deploy/systemd/plexus-server-agent@.service` and `deploy/windows/server-agent/Send-PlexusReport.ps1`); AI clients call the `/mcp` mount and its tool names; GraphQL
  and API-token scripts call `/api/graphql` and `/api/...` routes, not only the SPA hooks.
- **Other Plexus versions:** a federation sync (`netcontrol/routes/federation.py`) reads a peer's
  `/api/inventory/groups`, `/api/inventory/hosts`, `/api/monitoring/alerts`, `/api/compliance/profiles` and
  `/api/admin/capabilities`; the peer may run another release.
- **Values stored in deployed databases:** feature keys, setting keys, provider keys, alert and notification type
  names. A rename needs a migration and a legacy alias, as
  `routes/migrations/0070_rename_anyconnect_provider_to_fmc.py` did: `LEGACY_PROVIDERS` in
  `netcontrol/integrations/provider_keys.py` reads `anyconnect` as `fmc` for the source routes, the
  device import and the software tracker. Copying 0070 alone loses data: most copies of a provider key came after
  it. Also rename each `provider` column that holds a source's key (grep `provider` in `routes/migrations/` from 0075
  on: availability, mutes, SLA, security events, vendor alerts), `hosts.source_provider`, and the keys that contain
  it (`vendor_alerts.alert_key`; the `topo:`, `sla:topo:`, `security:`, `vendor_alert:` and `meraki_alert:` alert
  `dedup_key` values, else open alerts never clear).
- **Deploy and update names:** env var names in operators' `.env` files (section above), the key file paths,
  image tags and the GitHub Releases lookup the updater uses (section "In-app updates"), listener ports devices
  send syslog, traps and flows to (`deploy/FIREWALL.md`).
- **Help and wiki page names:** `PAGES` in `netcontrol/docs_catalog.py` names the wiki page of each `docs/` file
  (`tools/build_wiki.py`); the in-app Help and outside links open guides by that name (a page's `guide:` value), so
  a published page name has no alias: renaming one is a breaking change. Renaming the
  `docs/` file only means updating its `PAGES` row and the relative links to it.

## Gotchas

- Docker Desktop creates a directory named `netcontrol.key` if the file is missing when the dev override mounts it;
  the app stops with "is a directory, not a key file".
- `templates/run.py` does not read `.env`; source runs need `scripts/dev-env.*`. `.env` uses host `postgres`,
  source runs use `127.0.0.1`.
- A dependency added to `requirements.txt` without regenerated locks passes tests but is not in the image
  (the updated container fails to start).
- The image has no pip and no SPA sources: nothing at runtime may run pip or read `netcontrol/static/frontend/src`.
- Changing `deploy/**`, `Dockerfile`, compose, `.env.example`, `requirements*.txt` or `netcontrol/version.py` runs
  the long `airgap.yml` test.
- The CI Postgres service and the compose `postgres` image have separate digest pins; keep them in step.
