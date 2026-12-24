---
name: delegate-to-workers
description: Use when a Plexus task is large - a feature, a multi-file refactor, an audit or research sweep, several independent pieces - and goes to Opus workers through the Agent tool, or when writing a worker brief or reviewing a worker's diff.
---

# Delegate large work to workers

## Inputs

- `agent-index/agent-workflow.md`: "Worker / reviewer model split", "CI
  compliance", "Code reuse", "No real environment data in the repo", "Vendor
  monitoring parity" (`agent-index/generated/sections/agent-workflow.md`).
- `CLAUDE.md` ("Workers", "CI"), `AGENTS.md`, `.github/workflows/ci.yml`.

## Brief

1. Delegate only large pieces that are independent of the rest; do the other
   work yourself, multi-file changes included. Use the Agent tool with
   `model: "opus"` and a non-fork type, never `fork`. Prefer one worker to
   several; launch independent ones in one message. Do not also do delegated work.
2. The worker sees only the brief. Give: the goal and why; the files; the
   area guide from `agent-index/README.md` and the matching skill name.
3. Name the CI commands for its scope: the `pytest` console script on the
   covering files, `ruff check`, `mypy netcontrol templates`, and in the
   frontend `npm run lint`, `npm run typecheck`, `npm test`.
4. Tests: its own database name (plexus_<topic>_test), as conftest drops and
   re-clones it; single-process runs only; the `run-tests-locally` skill. It
   waits for a run in the foreground or for the background notice, never a
   sleep loop polling the log (no timeout applies there).
5. Add the reuse rule with the shared modules to grep, the no-live-data rule
   with the documentation ranges, and the vendor parity standard where it
   applies. Share live data only as far as the task needs; none goes in the
   repo. A security fix gets the `fix-security-finding` skill; findings stay
   outside the repo.
6. Scope: the files it may edit; never `git commit` or `git push`; never
   format a directory; keep each file's line endings; no sed -i.
7. Ask for a report: diff stat, test command and exact result, doc facts found
   wrong, a commit message.

## Review

1. A worker report is model output, not proof. Read every diff yourself
   (`git diff`, new files). Other sessions edit this tree: attribute changes
   with care and leave others' work out.
2. Check it does what was asked and nothing more, with no duplicated code.
   Fix small issues yourself; send larger ones back with precise steps.
3. Rerun its tests, or at least the static checks. Grep changed files for
   live data. Check line endings did not change. Run
   `python tools/check_rules.py`.
4. Report what matters and name the gates left to CI. End with one commit
   message joining the workers' ones, or use the `commit-staging` skill when
   asked. The user commits.
5. The Workflow tool (multi-agent scripts) only when the user opts in.

Finish: `python tools/verify.py <paths>` in the main session, once, when all
workers are done (it rebuilds the agent index).
