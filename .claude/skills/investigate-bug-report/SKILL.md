---
name: investigate-bug-report
description: Use when the user reports a bug seen on their deployed Plexus - a wrong value, an error toast, a 500, a page that hangs, a device not polled - or pastes a log, screenshot text or an API response.
---

# Investigate a bug report from a deployment

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/operations.md`: "Compose", "Environment variables", "Versioning
  and release notes", "Gotchas" (`agent-index/generated/sections/operations.md`).
- `deploy/DEPLOYMENT.md`: "Status & Monitoring", "View Logs".
- Known: `agent-index/known-issues.md`, `agent-index/generated/decisions.md`.
- Code: `netcontrol/app.py`, `netcontrol/version.py`, `deploy/nginx.conf`,
  `docker-compose.yml`.

## Steps

1. Root cause before fix: reproduce the symptom, trace where the first wrong
   value or state appears, and check one hypothesis at a time. Turn that
   evidence into a regression test before changing code.
2. Check if it is known: grep `agent-index/known-issues.md` and
   `agent-index/generated/decisions.md`; it may be tracked or deliberate.
3. Check if it is fixed: ask for the running version (Settings > System, or
   `/api/version`), then `git log` past it. Run `git status`: another session
   may hold an uncommitted fix in the shared tree.
4. Know the deployment. nginx sits in front: body size, timeouts and 429
   limits live in `deploy/nginx.conf`. Compose builds with `INSTALL_CLOUD_SDKS`
   true, so SDK branches run there and often not on a dev box. Settings come
   from `.env`; Postgres is the image pinned in `docker-compose.yml`; data
   volume is real.
5. Ask for specific evidence, read-only: `docker compose logs --tail 200
   plexus` (or `nginx`, `postgres`), the failing request's status and body
   from the browser network tab, or the API called directly.
6. A 500 logs only "Unhandled error on <path>: <message>". The traceback is
   DEBUG on logger `plexus.app`, which runs at INFO with no env switch, so
   reproduce it to see the stack.
7. Live data stays in the conversation and the scratchpad. Repro, tests,
   fixtures, CHANGELOG and commit text use invented names, example.com and
   192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 2001:db8::/32. Rebuild the
   shape of the data, not its values.
8. Write a failing test first, fix at the root, then run the covering tests
   (`run-tests-locally` skill). Security bug: `fix-security-finding` skill.
   Not fixed: add a row to `agent-index/known-issues.md`.
9. Grep the changed files for the live values before reporting.
10. Report: cause, fix, what the user does on the deployment (upgrade,
    restart, a setting), the CHANGELOG `Fixed:` line (`write-changelog-entry`
    skill) and the commit message.

Finish: `python tools/verify.py` (it rebuilds the agent index).
