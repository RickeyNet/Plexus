---
name: verify-plexus
description: Use when a Plexus UI or API change must be seen working in the running app, not only in tests - launching backend and Vite on a scratch Postgres, driving a journey in a headless browser, keeping screenshots as proof, or updating the journeys in features/.
---

# Prove a change in the running app

Journeys per feature: [features/README.md](features/README.md).

Other sessions share this machine: use free ports (`netstat -ano | grep LISTENING`),
your own database name, note every PID you start, never touch another's.

## Launch

1. Start a Postgres (run-tests-locally skill, steps 6-7); create
   `plexus_verify_<topic>` (no `_test` suffix).
   Sweep data: `seeded_app.py start|stop`.
2. Backend, repo root, in the background:
   `PYTHONUTF8=1 PYTHONIOENCODING=utf-8 APP_DB_ENGINE=postgres APP_ENV=dev APP_DATABASE_URL=postgresql://plexus@127.0.0.1:<pg>/<db> APP_SECRET_KEY=<random 40+ chars> .venv/Scripts/python.exe templates/run.py --port <api> > <scratch>/backend.log 2>&1`.
   Ready at `Uvicorn running on` in the log (migrations run first). A fresh
   database gets the dev admin and 16 demo hosts.
3. Vite in `netcontrol/static/frontend` (not the built bundle):
   `PLEXUS_BACKEND_URL=http://127.0.0.1:<api> node node_modules/vite/bin/vite.js --port <ui> --strictPort --host 127.0.0.1 > <scratch>/vite.log 2>&1`.
   "Found another Vite dev process": see the map's "When Vite refuses".

## Doctor

`.venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py doctor --api <api> --ui <ui>`
must end `DOCTOR OK`: listening PIDs (yours?), database health,
version equal to `VERSION`, dev admin sign-in, Vite proxying to that backend.

## Drive

`MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name <journey> <steps>`
(`--help` lists steps): its own headless Edge or Chrome signs in and
runs the steps, stopping at the first failure. Copy the
journey from the feature file; a new journey goes into the map.

Phone width: `--viewport 375x812`. `drive.py` applies the browser's device-size
emulation (`Emulation.setDeviceMetricsOverride`) at that size, because a headless window
alone stops at about 486-496px wide, so a sweep at "375px" without it was really ~490px.
Prove it once per sweep: `--eval "window.innerWidth"` must record 375.

## Evidence

- The user path: clicks and typing. `--post` only seeds (`/api/sources/sample`).
- Shoot before and after the action, once the end state shows (selected tab,
  dialog text, row); check side effects with `--fetch` or `psql` too.
- A missing precondition fails the journey; record it under the feature's
  Gotchas. Never weaken a journey to pass.
- Each run writes a folder under the system temp `plexus-verify` folder
  (`--out`/`PLEXUS_VERIFY_EVIDENCE` moves it, never into the repo): PNG and TXT per shot, `result.json` with console and HTTP errors.
  Report that path.

## Cleanup

Stop only what you started, by PID: `taskkill //PID <pid> //T //F` for
backend and Vite, `pg_ctl -D <data> stop`, then delete the data folder. Check
that your ports are free and the evidence folder is still there. Never kill by process name.

## Helpers

drive.py here, run with the repo `.venv` Python: `doctor`, `run`;
`--keep-browser`, then `--attach <port>`, reuses one browser. Finish with `python tools/verify.py`.
