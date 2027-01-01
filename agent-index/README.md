# Plexus agent index

A map of the code for coding agents. Read this file first (it is short), then
only the guide for the area you are changing. Grep the generated maps; do not
read them whole.

## How to use it

Git does not track `generated/`: each checkout builds its own copy. When the
folder is missing (a new clone or worktree), run `python tools/build_agent_index.py`
first. After a pull, merge or branch change, if freshness is uncertain, run
`python tools/build_agent_index.py --check`; if it reports missing or old files,
rebuild. The check compares generated content and is not a cheap timestamp check.

1. Find your task in **Where to start** below. Open the skill the row names
   first: it lists the guide sections, folder rules and source files to read.
   Exception: for a clickable monitoring row, open the Monitoring UX guide
   in that row first, then the UI skill.
   With no skill in the row, open the guide; its map in `generated/sections/`
   gives each heading's line range. The [skill catalog](generated/skills.md)
   lists every recipe and folder rule.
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

| Task | Guide | Skill (recipe) |
|------|-------|----------------|
| Add or change an API endpoint, auth, sign-in (OIDC, SAML, LDAP), permissions, feature gates, audit; a security finding | [backend/app-and-auth.md](backend/app-and-auth.md) | [add-api-endpoint](../.claude/skills/add-api-endpoint/SKILL.md), [change-auth-or-permissions](../.claude/skills/change-auth-or-permissions/SKILL.md), [fix-security-finding](../.claude/skills/fix-security-finding/SKILL.md) |
| Add a table or column, write a query, write a migration; what a table change breaks | [backend/database.md](backend/database.md), [generated/impact/](generated/impact/README.md) | [add-db-table-or-query](../.claude/skills/add-db-table-or-query/SKILL.md) |
| Jobs, playbooks, secret variables, credentials, SSH drivers | [backend/jobs-and-playbooks.md](backend/jobs-and-playbooks.md) | [add-playbook-or-driver](../.claude/skills/add-playbook-or-driver/SKILL.md) |
| An Ansible task's isolated run: the runner service on the host, the run image, the stream | [backend/ansible-isolation.md](backend/ansible-isolation.md) | |
| Config backups, drift, intended config, deployments, approvals, maintenance windows, data validation rules | [backend/config-management.md](backend/config-management.md) | [change-config-management](../.claude/skills/change-config-management/SKILL.md) |
| Vendor integrations, provider keys, cloud accounts and Sources, topology, Path Mode (path trace, NAT, zones), software versions, CVE advisories | [backend/integrations.md](backend/integrations.md) | [add-vendor-integration](../.claude/skills/add-vendor-integration/SKILL.md), [add-cloud-or-source-feature](../.claude/skills/add-cloud-or-source-feature/SKILL.md), [extend-topology-or-pathtrace](../.claude/skills/extend-topology-or-pathtrace/SKILL.md), [change-software-tracking](../.claude/skills/change-software-tracking/SKILL.md) |
| Polling, SNMP metrics, traps, syslog, flows, alerts, notifications, background loops | [backend/monitoring.md](backend/monitoring.md), [backend/loops.md](backend/loops.md) | [add-monitoring-metric-or-alert](../.claude/skills/add-monitoring-metric-or-alert/SKILL.md), [add-syslog-rule-or-source](../.claude/skills/add-syslog-rule-or-source/SKILL.md), [add-background-loop](../.claude/skills/add-background-loop/SKILL.md) |
| Availability or SLA: host vs vendor uptime, pruning, evaluation and alert delivery | [Inventory and topology SLA workflows](backend/monitoring.md#inventory-and-topology-sla-workflows) | [add-monitoring-metric-or-alert](../.claude/skills/add-monitoring-metric-or-alert/SKILL.md) |
| MCP (AI access), ChatOps, GraphQL, sync, plugins, secrets providers, IPAM, DCIM, compliance, upgrade campaigns, other features | [backend/other-subsystems.md](backend/other-subsystems.md) | [add-mcp-or-chatops-tool](../.claude/skills/add-mcp-or-chatops-tool/SKILL.md), [change-ipam](../.claude/skills/change-ipam/SKILL.md), [change-dcim-or-circuits](../.claude/skills/change-dcim-or-circuits/SKILL.md), [add-compliance-rule-or-profile](../.claude/skills/add-compliance-rule-or-profile/SKILL.md), [extend-upgrade-campaign](../.claude/skills/extend-upgrade-campaign/SKILL.md) |
| Frontend pages, tabs, API hooks, styling, frontend tests, Dashboard panels | [frontend/overview.md](frontend/overview.md) | [add-frontend-page](../.claude/skills/add-frontend-page/SKILL.md), [change-existing-ui](../.claude/skills/change-existing-ui/SKILL.md), [add-dashboard-panel](../.claude/skills/add-dashboard-panel/SKILL.md) |
| Make a monitoring row, tile or count clickable, add a reason line, move a Monitoring or device page tab (Monitoring Clarity, closed; Monitoring Parity backlog MP-xx) | [frontend/monitoring-ux.md](frontend/monitoring-ux.md) | [change-existing-ui](../.claude/skills/change-existing-ui/SKILL.md), [work-todo-item](../.claude/skills/work-todo-item/SKILL.md) |
| Move a page or shared part to the new top-bar interface (the "Try the new interface" switch), or work a New UI mission | [frontend/new-ui.md](frontend/new-ui.md), [frontend/new-ui-checklist.md](frontend/new-ui-checklist.md), [frontend/new-ui-checklist-assets.md](frontend/new-ui-checklist-assets.md) | [change-existing-ui](../.claude/skills/change-existing-ui/SKILL.md) |
| Which shared component or hook to reuse | [frontend/shared-ui.md](frontend/shared-ui.md) | - |
| Which code a UI name means (Delegator, Path Mode, AI Access); words with several meanings | [UI names and code names](conventions.md#ui-names-and-code-names) | - |
| Running tests, the CI contract, a failing CI job (a pip-audit or npm audit failure too), what to run before reporting | [testing-and-ci.md](testing-and-ci.md) | [run-tests-locally](../.claude/skills/run-tests-locally/SKILL.md), [fix-ci-failure](../.claude/skills/fix-ci-failure/SKILL.md), [bump-dependencies](../.claude/skills/bump-dependencies/SKILL.md) (audit failures) |
| See a UI or API change working in the running app: launch on a scratch database, drive a journey in a headless browser, keep screenshots | [verify-plexus features](../.claude/skills/verify-plexus/features/README.md) | [verify-plexus](../.claude/skills/verify-plexus/SKILL.md) |
| Legacy or leftover files (SQLite-to-Postgres migration, compatibility shims); whether a file is still live | [generated/status.md](generated/status.md), [Scripts and tools](operations.md#scripts-and-tools) | - |
| Docker, deploy, env vars, tools and scripts, versioning, changelog, dependencies | [operations.md](operations.md) | [deploy-and-upgrade](../.claude/skills/deploy-and-upgrade/SKILL.md), [bump-dependencies](../.claude/skills/bump-dependencies/SKILL.md), [write-changelog-entry](../.claude/skills/write-changelog-entry/SKILL.md) |
| User guides in `docs/`, the wiki and in-app Help | [Help and wiki page names](operations.md#outside-consumers-rename-with-care) | [write-user-docs](../.claude/skills/write-user-docs/SKILL.md) |
| Rename or remove a URL, stored key, env var, port or page name that callers outside the repo use | [Outside consumers](operations.md#outside-consumers-rename-with-care) | - |
| Workflow rules: workers, CI, reuse, no live data; commits; TODO items | [agent-workflow.md](agent-workflow.md) | [delegate-to-workers](../.claude/skills/delegate-to-workers/SKILL.md), [commit-staging](../.claude/skills/commit-staging/SKILL.md), [work-todo-item](../.claude/skills/work-todo-item/SKILL.md) |
| Repo rules and gotchas that cost agents time | [conventions.md](conventions.md) | - |
| Known bugs, gaps and stale docs; a bug seen on a deployed install; a slow page or query | [known-issues.md](known-issues.md), [path trace](known-issues-path-trace.md) | [investigate-bug-report](../.claude/skills/investigate-bug-report/SKILL.md), [fix-performance-issue](../.claude/skills/fix-performance-issue/SKILL.md) |

## Generated maps (grep these)

Written by `python tools/build_agent_index.py`, never committed; run it first when
the folder is missing or old. Search the folder by its path; `.ignore` lets `rg`
find it although Git ignores it.

| Path | Answers | Example |
|------|---------|---------|
| [generated/api-routes/](generated/api-routes/README.md) | Which handler serves a built-in FastAPI URL, and its declared dependencies | `grep -r "/api/config-backups" agent-index/generated/api-routes/` |
| [generated/db-tables.md](generated/db-tables.md) | Where a table is created and which `routes/db` modules use it | `grep "config_backups" agent-index/generated/db-tables.md` |
| [generated/skills.md](generated/skills.md) | Which recipe and folder rules to read, with skill triggers and linked guides | `rg -i "firmware|cve" agent-index/generated/skills.md` |
| [generated/feature-lookup.md](generated/feature-lookup.md) | Selected IPAM, Software, Upgrades, DCIM, Circuits and Monitoring workflows: hook, handler, backend logic, tests and recipe | `rg -n -A6 'GET /api/dcim/trace' agent-index/generated/feature-lookup.md` |
| [generated/hook-endpoints/](generated/hook-endpoints/README.md) | Which `src/api/` hook calls which URL, the handler serving it and the files importing it; requests outside `src/api/` and those no registered route serves | `grep -rn "/api/dcim/cables" agent-index/generated/hook-endpoints/` |
| [generated/feature-keys/](generated/feature-keys/README.md) | What a feature key gates: registry flags and permissions, router modules requiring it, other backend checks, frontend nav and tab gates; mismatches in `generated/feature-keys/check.md` | `rg -A6 '^## .jobs. ' agent-index/generated/feature-keys/` |
| [generated/background-loops.md](generated/background-loops.md) | Every background loop: what it does, where it is started, its sleep as source text (not resolved) | `grep "_monitoring_poll_loop" agent-index/generated/background-loops.md` |
| [generated/frontend-routes.md](generated/frontend-routes.md) | Which page component and source module a SPA URL renders | `grep "/configuration" agent-index/generated/frontend-routes.md` |
| [generated/backend-files/](generated/backend-files/README.md) | What each Python file is for (a file per package area); migrations in order | `grep -ri "snmp" agent-index/generated/backend-files/` |
| [generated/frontend-files/](generated/frontend-files/README.md) | What each frontend file is for or exports (a file per `src/` area or page group) | `grep -ri "modal" agent-index/generated/frontend-files/` |
| [generated/test-files/](generated/test-files/README.md) | Candidate test files by area and source summary, not measured coverage | `grep -ri "config_backup" agent-index/generated/test-files/` |
| [generated/decisions.md](generated/decisions.md) | Comments that mark a choice as deliberate, by file | `grep -A3 "routes/db/topology" agent-index/generated/decisions.md` |
| [generated/impact/](generated/impact/README.md) | What a change to a table moves: the `routes/db` query functions naming it, their direct callers (`path:function`), a handler's route and the `src/` hooks requesting it, candidate tests; a large table's entry is counts (`--impact` below prints it in full) | `grep -rA25 '^## .webhooks.$' agent-index/generated/impact/` |
| [generated/status.md](generated/status.md) | Which files are off the main path (`leftover` or `unwired`) and why; untagged files are live | `grep -n "leftover" agent-index/generated/status.md` |
| [generated/sections/](generated/sections/README.md) | Each guide's headings with first line, length and size, for a ranged read | `grep -i "migrations" agent-index/generated/sections/backend-database.md` |

The API map lists declared dependencies, not checks inside middleware or
handlers. `none declared` does not mean the endpoint is public. The regression
suite compares the map to FastAPI's registered routes without starting the app.

The seven split maps are folders of files under ~16 KB; each folder's `README.md`
lists its files, their area and size. `grep -r <word> agent-index/generated/`
still searches everything.

Files marked **[large: ~Nk lines]** are too big to read whole: outline them
with `python tools/outline.py <file>` (line numbers churn, so no map holds them), then
read the range you need. Files marked **[leftover]** or **[unwired]** are off
the main path; [generated/status.md](generated/status.md) gives the reason.

## Tools

| Command | Does |
|---------|------|
| `python tools/verify.py` | Runs targeted checks, rebuilds `generated/` and lists docs naming changed files; `--list` previews the plan, `--strict` fails if any planned check is skipped |
| `python tools/outline.py <file>` | Classes, functions, components and hooks of a source file, or a Markdown file's headings, with line ranges |
| `python tools/check_rules.py` | Repo rules as code, `doc-name` and `doc-size` for these docs included (also run by CI and `verify.py`) |
| `python tools/build_agent_index.py` | Rewrites `generated/` (maps and section maps) and deletes files it no longer makes; `--check` writes nothing and says whether this copy is missing or old; `--impact <table>` writes nothing and prints one table's `impact/` entry in full |
| `python tools/stage.py` | Stages one commit batch (whole files, chosen hunks, chosen `CHANGELOG.md` bullets) and verifies the staged tree on its own; used by the commit-staging skill |

## Keeping the index true

- After adding, renaming or removing a source file, route, table or skill, or
  editing an indexed guide or skill trigger, rebuild `agent-index/generated/` (`python
  tools/verify.py` does it, or run `python tools/build_agent_index.py`). Never
  commit it: Git ignores the folder, and CI builds its own and fails when the
  build does.
- A one-line summary in the generated maps comes from the file's module
  docstring (Python) or its leading comment (TypeScript). Give a new file one.
- A file that stops being the main path, or is filed before it is wired in,
  gets a `Status:` line ([conventions.md](conventions.md)); drop the line when
  it is live again, and delete a file nothing needs rather than tag it.
- A new skill gets a link in its **Where to start** row. After moving,
  splitting or renaming a guide or skill, run the walk test
  (walk-test-agent-index skill).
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
