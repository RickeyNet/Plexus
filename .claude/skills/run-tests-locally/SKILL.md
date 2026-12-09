---
name: run-tests-locally
description: Use when running the Plexus tests that cover a change on a dev box - picking the pytest or frontend test files, getting a test Postgres up, a venv that fails at import, or several agents or a reviewer testing at the same time.
---

# Run the tests for a change locally

## Inputs

- `agent-index/testing-and-ci.md`: "How `tests/conftest.py` builds the database",
  "Finding the tests that cover a module", "Running tests", "A scratch Postgres",
  "Reproducing CI from a dev box", "Gotchas"
  (`agent-index/generated/sections/testing-and-ci.md`).
- Code: `tests/conftest.py`, `pytest.ini`, `.github/workflows/ci.yml`, `DEVSETUP.md`.
- A red CI run: use the `fix-ci-failure` skill instead.

## Steps

1. Run the fewest tests: the files covering the change, once. Full suite,
   coverage gate, bandit and `npm run build` are CI's job; report them as
   left to CI.
2. Check the venv: `python -c "import fastapi"`. A half-upgraded venv fails
   every test at import; make a fresh one with uv: `uv venv <scratch>/venv`,
   then `uv pip install -r requirements-dev.txt`.
3. Use the venv's `pytest`, `ruff` and `mypy` console scripts, as CI does.
   Useful flags: -p no:cacheprovider -rfE. No extra `-q` (hides the
   result line); never poll a run's log in a sleep loop.
4. Give each run its own database: `PLEXUS_TEST_PG_URL` ends in `_test`
   (plexus_<topic>_test). conftest drops and re-clones it, so two runs on one
   name break each other with mass asyncpg errors.
5. Postgres needs max_locks_per_transaction=1024 and max_connections=300, as
   CI. Use `-n 4` at most, never `-n auto`. Several agents on `-n` at once can
   exhaust memory: run single-process when others test.
6. Reuse a running server with a new database name; never stop a server
   another agent started. Else start a throwaway one: Docker
   `postgres:16-alpine` with `--tmpfs /var/lib/postgresql/data` and the two
   options as `-c` flags, on 127.0.0.1:<port> (Git Bash: MSYS_NO_PATHCONV=1).
   No Docker: extract all of a PostgreSQL 16 binary zip (it needs
   share/timezonesets), run initdb, then `pg_ctl` with the options. Keep the
   data dir out of the OS temp folder; temp cleanup corrupts it. In an agent
   shell `pg_ctl -w` may hang; poll `pg_isready`.
7. Before trusting a new server, read its log for "could not bind" and run
   `show data_directory`: `pg_isready` may answer from another server on the
   port. Stop and remove yours afterwards.
8. Other sessions edit the same tree. To test only your change, export
   `git -c core.autocrlf=false archive HEAD` into <scratch>, apply your patch
   and run there.
9. Git Bash: a /c/... path inside a Python option (`--cov-report=json:<file>`,
   COVERAGE_FILE) lands under C:\c\; convert with `cygpath -w`.
10. A 500 logs only "Unhandled error on <path>"; the traceback is DEBUG on
    logger `plexus.app`.
11. Frontend, in `netcontrol/static/frontend`: `npx vitest related --run
    <files>`, `npm run lint`, `npm run typecheck`.

Finish: `python tools/verify.py` (it rebuilds the agent index).
