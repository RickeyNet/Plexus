# Plexus agent index

A map of the code for coding agents. Read this file first (it is short), then
only the guide for the area you are changing. Grep the generated maps; do not
read them whole.

## How to use it

1. Find your task in **Where to start** below and open that one guide. Its
   map in `generated/sections/` gives each heading's line range.
2. To find *where* something is, grep `generated/` (routes, tables, files)
   before opening source files.
3. Check [known-issues.md](known-issues.md) and grep
   [generated/decisions.md](generated/decisions.md) for your area: the bug may
   be tracked already, and the odd-looking code may be deliberate.
4. Read the source files the guide names; for a file flagged **[large]**, run
   `python tools/outline.py <file>` and read only the range you need. Trust the
   code over the index when they disagree, and fix the guide in the same change.
5. Before you report, run `python tools/verify.py` and follow
   [conventions.md](conventions.md).

Two more layers load on their own in Claude Code: a `CLAUDE.md` in each
high-risk folder (`routes/migrations/`, `routes/db/`, `netcontrol/routes/`,
`netcontrol/integrations/`, `netcontrol/drivers/`, `templates/playbooks/`,
`netcontrol/static/frontend/`) holds that folder's rules, and the project
skills in `.claude/skills/` hold the step-by-step recipes for common changes
(add an API endpoint, a table or query, a vendor integration, a playbook or
driver, a metric or alert, a frontend page, a compliance rule, a syslog or trap
rule, a dashboard panel, an MCP tool or ChatOps command, a cloud or source
feature, IPAM, sign-in and permissions; extend topology or path trace; change
an existing page) and for fixes and upkeep (a security finding, a CI failure, a
dependency bump, deploy and release, a changelog entry and commit message, user
docs, a performance fix, an upgrade campaign change, a local test run, the next
TODO item, a bug report from a deployment, briefing and reviewing workers,
splitting unstaged work into commits with "commit staging"). Other agents can
read those files directly.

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
| Jobs, playbooks, secret variables, credentials, SSH drivers, config backups | [backend/jobs-and-playbooks.md](backend/jobs-and-playbooks.md) |
| Vendor integrations, topology, software versions, CVE advisories | [backend/integrations.md](backend/integrations.md) |
| Polling, SNMP, traps, syslog, flows, alerts, SLA, notifications | [backend/monitoring.md](backend/monitoring.md) |
| MCP, ChatOps, GraphQL, sync, plugins, secrets providers, IPAM, DCIM, compliance, upgrade campaigns, other features | [backend/other-subsystems.md](backend/other-subsystems.md) |
| Frontend pages, tabs, API hooks, styling, frontend tests | [frontend/overview.md](frontend/overview.md) |
| Which shared component or hook to reuse | [frontend/shared-ui.md](frontend/shared-ui.md) |
| Running tests, the CI contract, what to run before reporting | [testing-and-ci.md](testing-and-ci.md) |
| Docker, deploy, env vars, tools and scripts, versioning, changelog | [operations.md](operations.md) |
| Full text of the root CLAUDE.md rules: workers, CI, reuse, no live data | [agent-workflow.md](agent-workflow.md) |
| Repo rules and gotchas that cost agents time | [conventions.md](conventions.md) |
| Known bugs, gaps and stale docs not yet fixed | [known-issues.md](known-issues.md) |

## Generated maps (grep these)

Written by `python tools/build_agent_index.py`; CI fails when they are stale.

| Path | Answers | Example |
|------|---------|---------|
| [generated/api-routes/](generated/api-routes/README.md) | Which handler serves a URL, and with what auth gate (a file per area) | `grep -r "/api/config-backups" agent-index/generated/api-routes/` |
| [generated/db-tables.md](generated/db-tables.md) | Where a table is created and which `routes/db` modules use it | `grep "config_backups" agent-index/generated/db-tables.md` |
| [generated/frontend-routes.md](generated/frontend-routes.md) | Which page component a SPA URL renders | `grep "/configuration" agent-index/generated/frontend-routes.md` |
| [generated/backend-files/](generated/backend-files/README.md) | What each Python file is for (a file per package area); migrations in order | `grep -ri "snmp" agent-index/generated/backend-files/` |
| [generated/frontend-files/](generated/frontend-files/README.md) | What each frontend file is for or exports (a file per `src/` area or page group) | `grep -ri "modal" agent-index/generated/frontend-files/` |
| [generated/test-files/](generated/test-files/README.md) | Which tests cover a module (a file per area) | `grep -ri "config_backup" agent-index/generated/test-files/` |
| [generated/decisions.md](generated/decisions.md) | Comments that mark a choice as deliberate, by file | `grep -A3 "routes/db/topology" agent-index/generated/decisions.md` |
| [generated/sections/](generated/sections/README.md) | Each guide's headings with first line, length and size, for a ranged read | `grep -i "migrations" agent-index/generated/sections/backend-database.md` |

The four big maps are folders of files under ~16 KB; each folder's `README.md`
lists its files, their area and size. `grep -r <word> agent-index/generated/`
still searches everything.

Files marked **[large: ~Nk lines]** are too big to read whole: outline them
with `python tools/outline.py <file>` (not committed: line numbers churn), then
read the range you need.

## Tools

| Command | Does |
|---------|------|
| `python tools/verify.py` | Runs the CI checks that cover the changed files, rebuilds `generated/` and lists the doc lines that name them; `--list` prints the plan only |
| `python tools/outline.py <file>` | Classes, functions, components and hooks of a source file, or a Markdown file's headings, with line ranges |
| `python tools/check_rules.py` | Repo rules as code, `doc-name` and `doc-size` for these docs included (also run by CI and `verify.py`) |
| `python tools/build_agent_index.py` | Rewrites `generated/` (maps and section maps) and deletes files it no longer makes; `--check` is what CI runs |
| `python tools/stage.py` | Stages one commit batch (whole files, chosen hunks, chosen `CHANGELOG.md` bullets), rebuilds `generated/` from the staged tree and verifies it standalone; used by the commit-staging skill |

## Keeping the index true

- After adding, renaming or removing a source file, route or table, or editing
  a guide (its section map), rebuild `agent-index/generated/` (`python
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
- Backticked paths and code names in these docs must exist (`doc-name`), and
  each doc has a byte limit (`doc-size`); see [conventions.md](conventions.md).
- No live environment data anywhere in the index (see
  [conventions.md](conventions.md)).
