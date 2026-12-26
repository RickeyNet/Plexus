# Claude Code Project Rules

Shared rules for all agents: `AGENTS.md`. Details: `agent-index/agent-workflow.md`.

## Agent index

- **Start at `agent-index/README.md`.** It routes each task to one guide and
  to generated maps (routes with declared dependencies, tables, files, tests). Grep
  `agent-index/generated/` instead of opening files; read guides and big files
  by section (`agent-index/generated/sections/`, `python tools/outline.py <file>`).
- **Build it first** when `agent-index/generated/` is missing or old (Git does not
  track it): `python tools/build_agent_index.py`. Never commit it.
- **Check what is known** before "fixing": `agent-index/known-issues.md` and
  `agent-index/generated/decisions.md`.
- Use `agent-index/generated/skills.md` for task triggers, recipes and folder
  rules; read matching files even when not auto-loaded.
- **Verify** with `python tools/verify.py --strict`: targeted checks, an index
  rebuild, and the docs that name changed files. Read CI for other gates.
  When other sessions share the tree, pass your own paths
  (`verify.py --strict <path>...`): the default tests everyone's work.
- **Keep it true.** After adding, renaming or removing a file, route or table,
  or editing a guide, rebuild the index (`verify.py` does it). A change that makes a guide, folder
  rule or skill wrong fixes it in the same change. A user's correction on a repo
  matter goes into the doc that caused it, not only memory. A bug left unfixed
  goes in `agent-index/known-issues.md`.

## Git

- Follow `AGENTS.md`: never `git commit` or `git push`; the user commits.
  End every report of a repo change with a commit message in a code block.
- Every final report ends with ranked next steps per the proactive-next-steps skill.

## Workers

- Work directly by default, multi-file changes included. Use an Opus worker
  (Agent tool, never a fork) for a large piece that is independent of the rest,
  such as an unrelated module or a wide investigation, when that clearly
  outweighs the worker's start-up reading and your review. Prefer one worker to
  several; launch independent ones together. Review every worker's diff and run
  its tests before reporting.
- A worker prompt is self-contained: goal, files, the area guide, the CI
  commands to run, the reuse rule with the shared modules, the no-live-data
  rule, and the vendor parity standard where it applies.

## CI

- `.github/workflows/ci.yml` is the contract. Run the CI steps covering the
  change as CI runs them (the `pytest` console script, `ruff check`,
  `mypy netcontrol templates`, the frontend lint, typecheck, test and build
  scripts), on the covering test files only. Say which jobs could not run here.
- A new dependency, service, env var, directory or tool updates `ci.yml` (and
  requirements, `tools/coverage_gate.py`, lock files) in the same change. Fix
  failures at the root; never loosen a gate unless the user asks.

## Code reuse

- Grep `netcontrol/`, `routes/`, `templates/` and the frontend `src/` for a
  helper before writing one; extend it rather than copy it. Logic needed twice
  lives in one shared module. Consolidate duplication you touch when small;
  otherwise name it in the report.

## No real environment data in the repo

- Code, tests, fixtures, docs, comments and commit messages never hold
  anything from the user's real environment: IPs, hostnames, FQDNs, site, user,
  rule or company names, emails, account, tenant or resource IDs. Use invented
  names and `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `2001:db8::/32`,
  `example.com`. Live data stays in the conversation and the scratchpad; grep
  the changed files for it before reporting.

## Vendor monitoring parity

- Monitoring, SLA, software and integration work meets the "Vendor Monitoring
  Parity Standard" in `AGENTS.md`: rules in `netcontrol/integrations/CLAUDE.md`,
  per-vendor state in `docs/vendor-monitoring-coverage.md`.
