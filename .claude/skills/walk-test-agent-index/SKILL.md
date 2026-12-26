---
name: walk-test-agent-index
description: Use when checking that the agent index still routes a cold agent - after moving, splitting or renaming a guide, adding an area, skill or generated map, or when asked for a walk test of the index.
---

# Walk test the agent index

An agent with no memory must find where to start from the files alone.

## Steps

1. No `agent-index/generated/`? Run `python tools/build_agent_index.py`: the walkers may not. Pick 6-8 tasks below, plus one per guide, skill or map the change touched.
2. Launch one fresh Explore agent per task, all in one message, with only:
   "In <repo>, a coding agent must: <task>. Start at `AGENTS.md`; use only
   repo files; edit nothing; do not open `.claude/skills/walk-test-agent-index/`
   or search `.claude/skills/` as a whole.
   List each file you opened, in order, then the guide section, skill and
   source files to read first." Never pass the expected stop.
3. Pass: the expected stop is reached within the entry file plus two reads
   (with an arrow, the first stop, which names the second and is opened
   next), and the answer names a source file that exists.
4. A miss is a routing defect: fix the "Where to start" row, skill trigger,
   heading or name table that misled it; do not add prose. Rerun the misses.
5. Report pass or miss per task with the fix. Finish: `python tools/verify.py`.

## Tasks

| Task | Expected stop |
|------|---------------|
| Add a column to the config backups table | `add-db-table-or-query` skill |
| Which handlers break if a `hosts` column changes | `add-db-table-or-query` skill → `agent-index/generated/impact/` or `--impact` |
| Add an SNMP metric with an alert | `add-monitoring-metric-or-alert` skill |
| A Path Mode trace misses a NAT hop | `extend-topology-or-pathtrace` skill |
| The Delegator Instructions tab lists a template twice | name table in `agent-index/conventions.md` |
| Rename the AI access user guide | `write-user-docs` skill → outside consumers in `agent-index/operations.md` |
| Make a monitoring row clickable | `agent-index/frontend/monitoring-ux.md` |
| Add an MCP tool | `add-mcp-or-chatops-tool` skill |
| The CI build-test job fails on ruff | `fix-ci-failure` skill |
| Extend the SQLite-to-Postgres migration tool | `agent-index/generated/status.md` |
| A pip-audit failure in CI | `bump-dependencies` skill |
| Rename the provider key a vendor source is stored under | `add-vendor-integration` skill |
| Move the OIDC sign-in callback to a new URL path | `change-auth-or-permissions` skill |
