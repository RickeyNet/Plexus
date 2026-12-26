# Plexus - Agent Context

## Start here (all agents)
- Open [agent-index/README.md](agent-index/README.md) for the area guide and the skill and folder-rule catalog (`agent-index/generated/skills.md`) for the recipe. Read the matching folder rules before editing, even if your harness does not load `CLAUDE.md`. Skills are plain Markdown and do not require a plugin.
- **Never commit or push.** The user reviews and commits. End a report of repo changes with a ready-to-use commit message.
- **Close every task with next steps** (A is always `commit staging`, then up to 3 ranked suggestions tied to the work, each accepted by its letter) per [the proactive-next-steps skill](.claude/skills/proactive-next-steps/SKILL.md).
- **Keep live environment data out of the repo**, including logs, fixtures, docs and commit messages; use invented identifiers, `example.com` and documentation address ranges. See [agent workflow](agent-index/agent-workflow.md) for the full rule.
- If your harness supports delegation, workers inherit the same rules, receive a file scope and covering tests, and their changes need review. Claude-specific model and tool choices are in `CLAUDE.md`.

## Project Overview
Plexus is a network automation platform built with FastAPI (Python) + a React/TypeScript SPA.
It manages network device inventory, topology discovery, config management, monitoring,
and IOS-XE upgrades via SNMP, Netmiko, and Ansible.

## Architecture
- **Backend**: FastAPI app in `netcontrol/app.py`, routes split across `netcontrol/routes/`
- **Database**: PostgreSQL (`APP_DB_ENGINE=postgres`, the only backend; the SQLite engine was removed). Queries and migrations use a portable SQLite-style dialect (`?`, `datetime('now', ...)`, `INSERT OR IGNORE`) that `routes/database.py` translates for Postgres. Tests run on Postgres and require `PLEXUS_TEST_PG_URL` (see `DEVSETUP.md`); legacy SQLite installs migrate with `tools/migrate_sqlite_to_postgres.py`
- **Frontend**: React 19 + TypeScript + Vite SPA in `netcontrol/static/frontend/`, built to `frontend/dist/` and served at `/frontend` (the legacy vanilla-JS SPA was removed after the migration - history in `docs/FRONTEND_MIGRATION.md`, conventions in `FRONTEND_STYLE.md`)
- **Encryption**: AES-256-GCM (legacy Fernet values still decrypt) via `routes/crypto.py`, key in `netcontrol.key` at the repo root (override via `APP_ENCRYPTION_KEY_FILE`)
- **Auth**: Session cookies (itsdangerous signed tokens), CSRF protection, PBKDF2-SHA256 passwords
- **Playbooks**: Python classes in `templates/playbooks/` registered via `@register_playbook` decorator
- **Migrations**: Versioned files in `routes/migrations/`, run by `routes/migrations/runner.py`. The base schema (`routes.database.SCHEMA`) runs before the migrations on every start, and an installed database already has its tables: a new column goes into the base schema and into a migration, and an index, constraint or view that needs that column goes into the migration only. CI starts every change on the database of the last published build (`tools/upgrade_check.py`, see `docs/database-backends.md`)

## Key Patterns
- All SQL uses parameterized queries (`?` placeholders, auto-converted to `$N` for Postgres)
- A few older route modules take helpers from `app.py` through late-binding init functions (`init_auth()`, `init_admin()`, `init_meraki_topology()`) to avoid circular imports; new modules gate at mount time instead
- Frontend renders user data through React (JSX auto-escapes); avoid `dangerouslySetInnerHTML`
- `{{secret.NAME}}` syntax in config templates resolves encrypted variables at job execution time
- Secret values are redacted from job logs via one `SecretScrubber` per job (`routes/secret_resolver.py`, used by `_JobOutputScrubber` in `netcontrol/routes/jobs.py`)

## Code Reuse
- Search for an existing helper before writing a new one; reuse or extend it instead of adding a duplicate
- Logic needed in more than one module goes in one shared place (utility module, base class, shared hook/component) and is imported from both
- Consolidate duplicated code you touch when it is small and safe; otherwise flag it in the summary
- Delegated worker prompts carry this rule and name the shared modules in scope

## CI Compliance
- `.github/workflows/ci.yml` is the contract: read the jobs covering the files in scope before changing them, and run those steps locally with the same commands and flags CI uses (the `pytest` console script, `ruff check`, `mypy netcontrol templates`, `bandit`, `pip-audit`, the frontend lint/typecheck/test/build)
- A change is not done until the CI steps that cover it pass locally; if a step cannot be reproduced, say so explicitly
- A new feature that adds a dependency, test requirement (service, env var, system package, SDK), tool, or new code area updates `ci.yml` and the requirements/lock/coverage-gate files in the same change
- Tests must not depend on anything CI does not install: `importorskip` the optional package or add it to the CI install
- On a CI failure, find the exact failing step (jobs API or annotations), reproduce it, and fix the root cause; never loosen a gate or skip a check to go green without being asked
- Delegated worker prompts name the CI steps covering their scope and the commands to run before reporting

## Security Rules
- Never put `str(exc)` in HTTP error responses - use generic messages, log details server-side
- Never use `dangerouslySetInnerHTML` with user/API data; let JSX escape it
- Path operations must use `os.path.basename()` + `os.path.realpath()` confinement checks
- Credential mutations require the owner check via `_can_modify()` (owner or API token; admins do not get other users' personal credentials; service credentials have their own admin-only routes)
- Secret variable mutations require admin role
- WebSocket endpoints must validate session cookie before `websocket.accept()`
- Object-level authorization: a login or feature check is not enough. Every route, WebSocket, MCP, ChatOps and GraphQL handler that takes an object id (path, query or body, a parent's id and ids in a bulk list included) checks that this caller may use that object before reading or changing it: the object scope helpers (`netcontrol/object_scope.py`: `require_host`, `require_group`, `require_row`, `filter_rows`, `sql_condition`) for inventory objects, the owner check (`shared.require_owner_or_admin`, `_can_modify`) for owned ones. A child object is checked through its parent, and the parent in the URL must be the child's own. Lists and searches are filtered on the server. Out of read scope answers 404 with the body of an unknown id. Each such route has a test where a second user without access gets that 404 (or 403 on write) and the object is unchanged

## Vendor Monitoring Parity Standard
Every vendor Plexus supports must meet the same monitoring bar. "Supported" means an
SSH/SNMP driver (`netcontrol/drivers/`: Cisco IOS/IOS XE/IOS XR/NX-OS, Cisco FTD (also
serves ASA), Juniper, Arista, Fortinet, PAN-OS, Aruba, Netgear, APC, Synology), an API
integration (`netcontrol/integrations/`: Meraki, Cato, Cisco FDM, Cisco FMC, Panorama,
Appgate, OPNsense, AWS, Azure, GCP; APC and Synology add SNMP collection, and `apps`
checks applications over their own HTTP APIs), or a cloud collector. Priority
vendors are Cisco, Cato, AWS and Azure; a gap there is a bug, not a backlog item.

- **Availability and SLA.** Every device, site, link, tunnel or cloud connection the
  vendor reports a state for feeds one availability pipeline: a persisted up/down/degraded
  state with transitions and outage history, a time-weighted uptime % over any window,
  latency/jitter/packet loss where the vendor exposes them, and SLA targets that are
  evaluated server-side on a schedule (never only in the browser) into `monitoring_alerts`
  and the notification channels. Inventory hosts use the poll pipeline
  (`netcontrol/routes/monitoring.py`); API-collected entities use the topology
  availability tracker fed from every stored snapshot. Rollups must outlive raw-poll
  retention so a 365-day SLA window is real.
- **Software and CVE.** Every device whose vendor exposes a software/firmware version is
  in the software tracker (`netcontrol/integrations/software/versions.py`, one platform
  key per OS). Every platform has an advisory source: a vendor vulnerability API where one
  exists (Cisco PSIRT openVuln today), otherwise an import/scrape of the vendor's security
  notices, and cloud providers use their native findings feeds (AWS Inspector/Security Hub,
  Azure Defender for Cloud). "Manual entry only" is an accepted gap only when documented in
  the coverage matrix with the reason.
- **Adding or changing a vendor** means updating, in the same change: the extractor that
  maps the vendor's status vocabulary to up/down/degraded/unknown, the version classifier,
  the advisory source (or the documented gap), tests built from the vendor's `sample.py`
  so they run without SDKs or network, the per-vendor doc, and the coverage matrix in
  `docs/vendor-monitoring-coverage.md`. A vendor row in that matrix must never claim
  coverage the code does not have.
- **Review check.** A worker or reviewer touching monitoring, SLA, software or an
  integration asks: does this vendor's data reach availability, SLA evaluation, version
  tracking and advisories the same way Cisco's does? If not, say so in the summary.

## Development
- Windows dev machine, Linux deployment target
- Shells: PowerShell 7 and Git Bash
- Tests: `pytest` with `pytest-asyncio` on Postgres; coverage gate of 30% overall plus per-file minimums in `tools/coverage_gate.py`
- Full suite is slow; run only the test files that cover a change locally (CI runs `pytest -n auto`)
- Linting: `ruff`, type checking: `mypy`, security: `bandit` + `pip-audit`, secret scan: gitleaks
- CI: GitHub Actions (`.github/workflows/ci.yml`)

## Agent Index
- Start with `agent-index/README.md`: a short map that routes each kind of task to one area guide, plus generated maps of built-in FastAPI routes (with declared dependencies), table definitions, source files and test files under `agent-index/generated/`, and each guide's headings with line ranges under `agent-index/generated/sections/`
- Git does not track `agent-index/generated/`: when it is missing (a new clone or worktree) or old (after a pull or merge), run `python tools/build_agent_index.py` first; never commit it
- Grep the generated maps instead of reading them whole
- Check `agent-index/known-issues.md` (tracked bugs and stale docs) and `agent-index/generated/decisions.md` (deliberate choices) before reporting or "fixing" something
- `python tools/outline.py <file>` outlines a large file with line ranges. `python tools/verify.py --list` previews targeted checks; `--strict` fails if a planned check was skipped. Check `.github/workflows/ci.yml` for gates outside that plan.
- After adding, renaming or removing a file, route, table or skill, or editing an indexed guide or skill trigger, rerun `python tools/build_agent_index.py` (CI builds its own copy and fails when the build does); fix a hand-written guide in the same change when the change makes it wrong

## File Size Warning
- `routes/database.py` is ~5,000 lines (most of it the base `SCHEMA`; queries live in `routes/db/*.py`) - use offset/limit when reading; `agent-index/generated/backend-files/` flags the other large files
