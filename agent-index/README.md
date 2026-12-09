# Plexus agent index

A map of the code for coding agents. Read this file first (it is short), then
only the guide for the area you are changing. Grep the generated maps; do not
read them whole.

## How to use it

1. Find your task in **Where to start** below and open that one guide. Its
   map in `generated/sections/` gives each heading's line range. Search the
   [skill catalog](generated/skills.md) for the recipe and folder rules.
2. To find *where* something is, grep `generated/` (routes, tables, files)
   before opening source files.
3. Check [known-issues.md](known-issues.md) and grep
   [generated/decisions.md](generated/decisions.md) for your area: the bug may
   be tracked already, and the odd-looking code may be deliberate.
4. Read the source files the guide names; for a file flagged **[large]**, run
   `python tools/outline.py <file>` and read only the range you need. Trust the
   code over the index when they disagree, and fix the guide in the same change.
5. Before you report, run `python tools/verify.py --strict` and follow
   [conventions.md](conventions.md) and the covering CI gates.

The rules in [AGENTS.md](../AGENTS.md) apply to every agent. Folder rules
(`CLAUDE.md` in the folder you edit) and recipes (`.claude/skills/*/SKILL.md`)
are ordinary files: read them directly if your harness does not load them.

## Plexus in one paragraph

Network automation and monitoring platform. FastAPI backend
(`netcontrol/app.py`, HTTP routes in `netcontrol/routes/`), a database layer in
`routes/` (`routes/database.py` facade over `routes/db/*.py`, migrations in
`routes/migrations/`, Postgres only), device access through SSH drivers
(`netcontrol/drivers/`), SNMP, and vendor API integrations
(`netcontrol/integrations/`). Python playbooks live in `templates/playbooks/`.
A React 19 + TypeScript + Vite SPA in `netcontrol/static/frontend/` with one
stylesheet, `netcontrol/static/css/style.css`. User docs in `docs/` are
published to the wiki. Tests: pytest in `tests/` (needs Postgres) and vitest
next to the frontend sources.

## Where to start

| Task | Read |
|------|------|
| Add or change an API endpoint, auth, permissions, feature gates, audit | [backend/app-and-auth.md](backend/app-and-auth.md) |
| Add a table or column, write a query, write a migration | [backend/database.md](backend/database.md) |
| Jobs, playbooks, secret variables, credentials, SSH drivers; config backups, drift, intended config, deployments, approvals, maintenance windows | [backend/jobs-and-playbooks.md](backend/jobs-and-playbooks.md) |
| Vendor integrations, topology, software versions, CVE advisories | [backend/integrations.md](backend/integrations.md) |
| Polling, SNMP, traps, syslog, flows, alerts, notifications, background loops | [backend/monitoring.md](backend/monitoring.md) |
| Availability or SLA: host vs vendor uptime, pruning, evaluation and alert delivery | [Inventory and topology SLA workflows](backend/monitoring.md#inventory-and-topology-sla-workflows) |
| MCP, ChatOps, GraphQL, sync, plugins, secrets providers, IPAM, DCIM, compliance, upgrade campaigns, other features | [backend/other-subsystems.md](backend/other-subsystems.md) |
| Frontend pages, tabs, API hooks, styling, frontend tests | [frontend/overview.md](frontend/overview.md) |
| Which shared component or hook to reuse | [frontend/shared-ui.md](frontend/shared-ui.md) |
| Running tests, the CI contract, what to run before reporting | [testing-and-ci.md](testing-and-ci.md) |
| Docker, deploy, env vars, tools and scripts, versioning, changelog | [operations.md](operations.md) |
| Workflow rules: workers, CI, reuse, no live data | [agent-workflow.md](agent-workflow.md) |
| Repo rules and gotchas that cost agents time | [conventions.md](conventions.md) |
| Known bugs, gaps and stale docs not yet fixed | [known-issues.md](known-issues.md) |

## Generated maps (grep these)

Written by `python tools/build_agent_index.py`; CI fails when they are stale.

| Path | Answers | Example |
|------|---------|---------|
| [generated/api-routes/](generated/api-routes/README.md) | Which handler serves a built-in FastAPI URL, and its declared dependencies | `grep -r "/api/config-backups" agent-index/generated/api-routes/` |
| [generated/db-tables.md](generated/db-tables.md) | Where a table is created and which `routes/db` modules use it | `grep "config_backups" agent-index/generated/db-tables.md` |
| [generated/skills.md](generated/skills.md) | Which recipe and folder rules to read, with skill triggers and linked guides | `rg -i "firmware|cve" agent-index/generated/skills.md` |
| [generated/feature-lookup.md](generated/feature-lookup.md) | Selected IPAM, Software, DCIM and Circuits workflows: hook, handler, backend logic, tests and recipe | `rg -n -A6 'GET /api/dcim/trace' agent-index/generated/feature-lookup.md` |
| [generated/hook-endpoints/](generated/hook-endpoints/README.md) | Which `src/api/` hook calls which URL, the handler serving it and the files importing it; requests outside `src/api/` and those no registered route serves | `grep -rn "/api/dcim/cables" agent-index/generated/hook-endpoints/` |
| [generated/feature-keys/](generated/feature-keys/README.md) | What a feature key gates: registry flags and permissions, router modules requiring it, other backend checks, frontend nav and tab gates; mismatches in `check.md` | `rg -A6 '^## .jobs. ' agent-index/generated/feature-keys/` |
| [generated/background-loops.md](generated/background-loops.md) | Every background loop: what it does, where it is started, its sleep as source text (not resolved) | `grep "_monitoring_poll_loop" agent-index/generated/background-loops.md` |
| [generated/frontend-routes.md](generated/frontend-routes.md) | Which page component and source module a SPA URL renders | `grep "/configuration" agent-index/generated/frontend-routes.md` |
| [generated/backend-files/](generated/backend-files/README.md) | What each Python file is for (a file per package area); migrations in order | `grep -ri "snmp" agent-index/generated/backend-files/` |
| [generated/frontend-files/](generated/frontend-files/README.md) | What each frontend file is for or exports (a file per `src/` area or page group) | `grep -ri "modal" agent-index/generated/frontend-files/` |
| [generated/test-files/](generated/test-files/README.md) | Candidate test files by area and source summary, not measured coverage | `grep -ri "config_backup" agent-index/generated/test-files/` |
| [generated/decisions.md](generated/decisions.md) | Comments that mark a choice as deliberate, by file | `grep -A3 "routes/db/topology" agent-index/generated/decisions.md` |
| [generated/sections/](generated/sections/README.md) | Each guide's headings with first line, length and size, for a ranged read | `grep -i "migrations" agent-index/generated/sections/backend-database.md` |

The API map lists declared dependencies, not checks inside middleware or
handlers. `none declared` does not mean the endpoint is public. The regression
suite compares the map to FastAPI's registered routes without starting the app.

The six split maps are folders of files under ~16 KB; each folder's `README.md`
lists its files, their area and size. `grep -r <word> agent-index/generated/`
still searches everything.

Files marked **[large: ~Nk lines]** are too big to read whole: outline them
with `python tools/outline.py <file>` (not committed: line numbers churn), then
read the range you need.

## Tools

| Command | Does |
|---------|------|
| `python tools/verify.py` | Runs targeted checks, rebuilds `generated/` and lists docs naming changed files; `--list` previews the plan, `--strict` fails if any planned check is skipped |
| `python tools/outline.py <file>` | Classes, functions, components and hooks of a source file, or a Markdown file's headings, with line ranges |
| `python tools/check_rules.py` | Repo rules as code, `doc-name` and `doc-size` for these docs included (also run by CI and `verify.py`) |
| `python tools/build_agent_index.py` | Rewrites `generated/` (maps and section maps) and deletes files it no longer makes; `--check` is what CI runs |
| `python tools/stage.py` | Stages one commit batch (whole files, chosen hunks, chosen `CHANGELOG.md` bullets), rebuilds `generated/` from the staged tree and verifies it standalone; used by the commit-staging skill |

## Keeping the index true

- After adding, renaming or removing a source file, route, table or skill, or
  editing an indexed guide or skill trigger, rebuild `agent-index/generated/` (`python
  tools/verify.py` does it, or run `python tools/build_agent_index.py`) and
  include it in the change. `--check` is what CI runs.
- A one-line summary in the generated maps comes from the file's module
  docstring (Python) or its leading comment (TypeScript). Give a new file one.
- When a change makes a hand-written guide, a folder `CLAUDE.md` or a skill
  wrong (a moved helper, a new pattern, a new gate), fix it in the same change.
  Fixing a known issue deletes its entry; a bug found and left adds one. Guides name files
  and symbols, never line numbers, so they only go stale when code moves.
- `python tools/verify.py` lists each doc line that names a changed source
  file: check that line is still true.
- When the user corrects an agent on a repo matter, fix the guide, skill or
  folder rule that should have said so, not only private memory: other agents
  never see memory.
- Backticked paths, relative link targets and named skill references must
  exist. Keep skill frontmatter and doc sizes valid; see [conventions.md](conventions.md).
- The workflow links live in `tools/agent_index_features.py`. Update a row
  when its hook, route, backend logic or tests move; prefer useful paths through
  a feature over listing every endpoint.
- No live environment data anywhere in the index (see
  [conventions.md](conventions.md)).
