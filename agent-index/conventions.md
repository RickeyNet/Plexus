# Conventions and gotchas

Read this before your first edit in a session. These are the repository's
rules and the mistakes that cost agents the most time. `AGENTS.md` is the
common entry point; Claude-specific tooling rules live in `CLAUDE.md`.

## Rules

| Rule | What it means in practice |
|------|---------------------------|
| Never commit | No `git commit` / `git push`. End your report with a ready commit message in a code block. |
| No live environment data | Code, tests, fixtures, docs, comments and commit messages hold no real hostnames, IPs, company, user, account or resource names. Use invented names, `example.com` and `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `2001:db8::/32`. Grep your changed files for live identifiers you saw before reporting. |
| Reuse before writing | Grep `netcontrol/`, `routes/`, `templates/` and frontend `src/` (or `generated/*-files/`) for an existing helper first. Shared logic lives in one module and is imported. |
| Verify the way CI does | `python tools/verify.py --strict` runs targeted checks and fails for skipped planned checks. Use the CI workflow for gates outside that plan (details: [testing-and-ci.md](testing-and-ci.md)). |
| New things update CI | A new dependency, service, tool or code area updates `.github/workflows/ci.yml`, the requirements/lock files and `tools/coverage_gate.py` in the same change. |
| Vendor parity | Monitoring, SLA, software and integration changes meet the bar in `AGENTS.md` and keep `docs/vendor-monitoring-coverage.md` true. See [backend/integrations.md](backend/integrations.md). |
| Changelog | A user-visible change adds an entry under Unreleased in `CHANGELOG.md`. Feature docs in `docs/` change with the feature. |

## Security rules

Marked (checked) where a tool fails on a break: `tools/check_rules.py`
(backend, run by CI and `verify.py`) or ESLint (frontend). A sanctioned
exception carries `# rules: allow <rule-id> -- reason` or an
`eslint-disable-next-line` comment with a reason.


- No exception text from a broad `except` in an HTTP response: return a generic message and log the details (checked).
- No `dangerouslySetInnerHTML` with user or API data (checked); no `console.*`, no raw `fetch` outside `src/api/` (checked).
- File paths: `os.path.basename()` plus a `os.path.realpath()` confinement check.
- Credential changes need the owner check (`_can_modify()`: owner or API token, not admin); service credentials and secret variables are admin only.
- WebSocket handlers call `verify_ws_session` before `websocket.accept()` (checked).
- All SQL is parameterized (`?` placeholders).
- Details: [backend/app-and-auth.md](backend/app-and-auth.md).

## Agent docs (checked)

The docs are `agent-index/` (not `generated/`), every `CLAUDE.md`, the skills
and `AGENTS.md`; `tools/check_rules.py` checks them.

- **`doc-name`:** a backticked path (a `/` or a file extension) must exist
  from the repo root, the doc's folder or the frontend folder; git-ignored
  paths pass. A camelCase or PascalCase name, a call written with `()`, a
  private `_` name or a dotted name must appear in the Python or TypeScript
  code (comments and docstrings do not count). Plain snake_case words (tables,
  settings), ALL_CAPS words, commands, flags, URLs and runtime file names such
  as `auth.json` are not checked. Write placeholders as `<name>`; strike a name
  gone on purpose (~~`old`~~); a real exception takes
  `<!-- rules: allow doc-name -- reason -->` on its line or the line above.
- **`doc-link`:** a relative inline Markdown link must resolve to a repo path
  (a name or link in `generated/` is checked once that folder is built);
  URL and fragment checks are out of scope.
- **Skills:** start each `SKILL.md` with `---`, one `name:` matching the lowercase
  kebab-case folder and one plain single-line `description:` used as the trigger,
  then `---`. A reference to a named repo skill must resolve (`skill-frontmatter`,
  `skill-ref`). Prefer a relative link to the recipe for navigation.
- **`doc-size`** (bytes, LF endings): root `CLAUDE.md` 4096, any other
  `CLAUDE.md` 2048, a `SKILL.md` 3072, an `agent-index` guide 20480. Over it:
  tighten or split the text without dropping a rule.
- **Section maps:** `generated/sections/<guide>.md` lists each heading of a
  guide with its first line, length and size; read one section with
  offset/limit. `python tools/outline.py <file>.md` prints the same live.
- **Split maps:** `generated/api-routes/`, `backend-files/`, `frontend-files/`,
  `test-files/`, `feature-keys/`, `hook-endpoints/` and `impact/` hold a file per area under ~16 KB (an area that outgrows
  it is written as numbered parts); grep the folder.
- **`Status:` line:** a source file off the main path says so on a line of its
  own in its module docstring (Python) or leading comment (TypeScript):
  `Status: leftover - <why>` (still works but serves only a legacy path: a
  migration tool, a shim, an old-link redirect; touch it only when that path
  is in scope) or `Status: unwired - <why>` (filed but nothing imports,
  registers or calls it; do not build on it). No line means live.
  `tools/build_agent_index.py` marks these files in the file maps, lists them
  in `generated/status.md` and fails on any other value. Tag only with
  evidence: importers, registries and dynamic loads grepped, or the code or a
  guide saying it serves only a legacy path.
- **Affected docs:** `python tools/verify.py` lists the doc lines that name a
  changed source file (changed `.md` files are left out: `doc-name` checks
  links); check each is still true.

## Working tree gotchas

- **The tree holds the user's uncommitted work.** Format and fix only the files
  you changed: `ruff format path/to/file.py`, never `ruff format .` or
  `ruff check --fix .`. Check `git status` before touching a file you did not
  create.
- **Line endings are mixed (CRLF and LF).** Keep each file's existing ending:
  edit with the Edit tool or a script that preserves newlines, not `sed -i`.
  `git diff` warnings about LF/CRLF are noise; send them to `/dev/null`.
- **Windows dev machine, Linux deployment.** The Bash tool is Git Bash; the
  PowerShell tool is pwsh 7. Python tools are in `.venv/Scripts/` (for example
  `.venv/Scripts/ruff.exe`) when not on `PATH`.
- **Shell heredocs mangle escapes.** A Python snippet in a heredoc that writes
  `\n`, `\r` or regex backslashes into a file often writes the wrong bytes.
  Write the script to the scratchpad first, or use the Edit tool.
- **Large files.** `routes/database.py` and the other files flagged
  **[large]** in `generated/*-files/`: run `python tools/outline.py <file>`,
  then read only the range you need.
- **Split big files gradually.** When a change already touches a large file,
  move the part you change into its own module (a page's tab or section into a
  sibling file, a route group into its own router, queries into
  `routes/db/<domain>.py`), re-exported where callers import it. Never as a
  standalone sweep over the user's uncommitted work.
- **Generated files.** `agent-index/generated/` and the frontend build output
  are generated and ignored by Git; rerun the tool instead of editing them, and
  never commit them. A new checkout has no `generated/`: run
  `python tools/build_agent_index.py`.

## Code gotchas

- A route handler whose return shape changes may be called in-process by
  other modules or tests: grep for the handler's name and run those tests too.
- Calling a FastAPI handler directly in a test passes `Query(...)` objects as
  defaults; pass every parameter explicitly.
- A new column goes into the base schema and into a migration; an index or
  constraint on it goes into the migration only (see
  [backend/database.md](backend/database.md); checked from migration 0177 on,
  0033-0176 predate the check and add many columns in the migration only).
- Postgres tests: the test database is dropped and recreated per run, so two
  concurrent pytest runs need different database names in
  `PLEXUS_TEST_PG_URL`.
- Frontend ESLint forbids `setState` inside `useEffect` for derived state
  (`react-hooks/set-state-in-effect`): reset state during render with a key
  instead (see [frontend/overview.md](frontend/overview.md)).
- Read-only users get masked secrets in responses; a new endpoint that returns
  config or credential text must apply the same masking.

## UI names and code names

The word on screen is often not the word in the code, and some words mean
several things. Map the UI word here before grepping for it.

| On screen | In the code |
|-----------|-------------|
| Delegator (sidebar) | `pages/Jobs/Jobs.tsx` under the assignments, approvals, tasks and instructions URLs; features `jobs`, `playbooks`, `templates` |
| Saved job (Delegator > Saved Jobs, `/saved-jobs`) | `saved_jobs` tables, `netcontrol/routes/saved_jobs.py`, `/api/saved-jobs`, frontend `api/savedJobs.ts` and `pages/Jobs/SavedJob*.tsx`; never "job template" (a `template` is an instruction set) or "preset" (ChatOps job presets are a separate thing) |
| Schedule (Delegator > Schedules, `/job-schedules`, one schedule at `/job-schedules/<id>`) | `job_schedules` and `job_schedule_runs` tables, `netcontrol/routes/job_schedules.py`, `/api/job-schedules`, frontend `api/jobSchedules.ts`, `pages/Jobs/Schedule*.tsx` and `pages/Jobs/schedules.ts`. **Run Now** is a launch of its saved job (`/api/saved-jobs/{id}/launch`), not a schedule run. Report and backup schedules are other things |
| Workflow (Delegator > Workflows, `/job-workflows`: `pages/Jobs/WorkflowsTab.tsx`, the editor `WorkflowEditor.tsx` with `WorkflowCanvas.tsx` and `WorkflowStepPanel.tsx`, the model `workflows.ts`, `api/workflows.ts`; the list of runs and the page of one run, `/job-workflows/runs/<id>`: `WorkflowRun.tsx`; the start dialog `WorkflowStartModal.tsx`), run, step, link | `workflows`, `workflow_access_groups`, `workflow_runs` and `workflow_run_steps` tables, `netcontrol/routes/workflows.py`, `/api/workflows`, `netcontrol/routes/workflow_runs.py`, `/api/workflow-runs`, `netcontrol/workflow_graph.py`, `netcontrol/workflow_engine.py`, `netcontrol/workflow_notices.py`; a step is an entry of `graph.steps` (its `key`), a link an entry of `graph.links`. Not the approval workflow of jobs and deployments, and not a GitHub workflow |
| Delegator > Tasks / Instructions | playbooks (`templates/playbooks/`) / config templates (`routes/builtin_templates.py`) |
| Changes (sidebar) | `pages/ChangeManagement/` (change-management URL); risk analysis, deployments, maintenance, change log |
| Configuration | `pages/Configuration/`; features `config-backups`, `config-drift` |
| Software > Upgrades | IOS-XE upgrade campaigns: `netcontrol/routes/upgrades.py`, feature `upgrades` |
| Path Mode (Topology) | path trace: `netcontrol/integrations/pathtrace/`, `pages/Topology/PathTracePanel.tsx` |
| Network Tools | `pages/NetworkTools/`: MAC tracking, traffic analysis, reachability, summarize, AP planner (their old URLs redirect) |
| Monitoring > Devices / Alerts / Events / Availability & SLA (sub-tabs) | `pages/Monitoring/DeviceViewsTab.tsx` (`DevicesTab`, `WirelessTab`, `CertificatesTab`), `AlertViewsTab.tsx` (one list, no sub-tabs: `AlertsRightNow` + `AlertsTab`; a vendor feed or Cato check Source adds `AlertSourceEntriesPanel`; feed settings in `ConfigureTab` > `AlertFeedsTab`), `EventViewsTab.tsx` (Syslog & traps: `EventsTab`; Security (IDS): `SecurityTab`), `AvailabilityViewsTab.tsx` (Devices: `AvailabilityTab`; Integrations: `TopologyAvailabilityPanel`; SLA: `SlaTab`); lists in `monitoringTabs.ts`, tab key `availability` |
| Right now (Monitoring > Alerts) / Needs attention (Dashboard) | `monitoringIssues` / `buildIssues` in `pages/Dashboard/criticalIssues.ts`, rows rendered by `components/IssueList.tsx` |
| Device (on screen) / host (code) | `hosts` table, `host_id`; every inventory device is a host in the code and the API. On screen and in user docs say **device** |
| A site, uplink, tunnel... an integration reports (on screen: its type, "integration items" at most) | "entity" in the code and API: `topology_entity_state`, `entity_type`, `entity_id`, `TopologyAvailabilityEntity`; on screen it is named by `entityTypeLabel`, never "entity" |
| Settings > AI Access | MCP: `netcontrol/mcp/`, `netcontrol/routes/mcp_tokens.py` |
| Devices, groups | tables `hosts`, `inventory_groups` |

Words with several meanings:

- **Audit:** Compliance > Audit is the network audit report engine
  (`netcontrol/routes/audit.py`; tables `audit_runs`, `audit_findings`,
  `audit_schedules`). The audit log is separate: table `audit_events`,
  `routes/db/audit.py`.
- **Sync:** the Sync page is the NetBox, Nautobot and ServiceNow framework
  (`netcontrol/routes/sync.py`, `routes/db/sync.py`). Not the IPAM overview
  sync from external providers (`netcontrol/routes/ipam_adapters.py`, table
  `ipam_sources`), federation sync with other Plexus instances
  (`netcontrol/routes/federation.py`), or the advisory feed download
  (`netcontrol/integrations/os_cves/sync.py`).
- **Source:** Add source (`components/AddSourceProvider.tsx`) connects a
  vendor organization or a cloud account. IPAM sources, Git sources
  (`netcontrol/git_sources.py`) and syslog listener sources are other things.
