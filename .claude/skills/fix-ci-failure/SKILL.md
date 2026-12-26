---
name: fix-ci-failure
description: Use when a Plexus GitHub Actions CI run fails, when the user pastes a CI failure or annotation, or when a step in .github/workflows/ci.yml (secret-scan, build-test, frontend) is red and needs a root-cause fix.
---

# Fix a CI failure

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/testing-and-ci.md`: "`ci.yml` jobs and steps", "Gates in detail",
  "Reproducing CI from a dev box", "Gotchas"
  (`agent-index/generated/sections/testing-and-ci.md`).
- The contract: `.github/workflows/ci.yml`. Known gaps: `agent-index/known-issues.md`.
- Code: `tests/conftest.py`, `pytest.ini`, `tools/coverage_gate.py`, `.gitleaksignore`.

## Steps

1. Find the run. gh may be unauthenticated; the repo is public, so the REST API
   works without a token: `/repos/<owner>/<repo>/actions/runs`, then
   `/actions/runs/<id>/jobs` (per-step conclusion) and
   `/check-runs/<job_id>/annotations` (the error text). Compare the run's head
   commit with HEAD: a pasted failure may be from an older run.
2. Read the failing step in `ci.yml` and run its command verbatim from the repo
   root. A job stops at its first red step, so run every later step of that job
   too. `build-test` order: locks, compose, shellcheck, systemd, `ruff check .`,
   `mypy netcontrol templates`, update check, wiki, agent index, rule check,
   pip-audit, SBOM, bandit, the shards' combined coverage, `tools/coverage_gate.py`.
   The suite itself runs in four `test-shard` jobs (`PLEXUS_TEST_SHARD=<k>/4`,
   `tests/ci_shards.py`): a failed test is in that shard's log, and `build-test`
   then fails at "Test shards passed".
3. pytest: use the `pytest` console script, not `python -m pytest`. Exit 1 is
   failures, 2 a collection error, 4 a usage or conftest import error, 5 nothing
   collected. `PLEXUS_TEST_PG_URL` must name a database ending in `_test`;
   parallel runs need distinct names. CI uses `-n auto` on a Postgres with
   `max_locks_per_transaction = 1024` and `max_connections = 300`.
4. pip-audit: CI audits the environment it installs from `requirements-dev.txt`,
   plus `requirements-cloud-lock.txt` and `requirements-pip.txt`. Audit those
   files with `-r`, not your local venv. Regenerate a lock with the command in
   its header, then run `python tools/check_requirements_lock.py`.
5. secret-scan runs gitleaks over full history. Remove a real secret; a reviewed
   false positive goes in `.gitleaksignore` as `<commit>:<path>:<rule>:<line>`.
   Scan a pending change with `git diff -U0 | gitleaks stdin`.
6. frontend: in `netcontrol/static/frontend` run `npm ci`, `npm run audit:gate`,
   `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`.
7. Other sessions edit the same tree: reproduce on a clean `git archive HEAD`
   export when the working tree differs from the commit CI ran.
8. Fix the root cause. Never skip or xfail a test, loosen a gate, or lower a
   coverage rule unless the user asks. Name the jobs you could not run here.

Finish: `python tools/verify.py`.
