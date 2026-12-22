# Sign-in and Dashboard (smoke journey)

The first thing every user does: the login form, then the Dashboard landing
page. Run it first on every new instance; if it fails, nothing else is worth
driving. Source: `src/pages/Login/Login.tsx`, `src/pages/Dashboard/Dashboard.tsx`
(under `netcontrol/static/frontend/`).

## Sub-features

- Login form: Username `#login-username`, Password `#login-password`, the
  **Sign In** button (`button[type=submit]`); a refused sign-in shows
  `.login-error` with "Invalid username or password".
- Signed-in layout: the sidebar `nav[aria-label="Main navigation"]` (Add
  source, Dashboard, Assets, Observe, Change, Help, Settings).
- Dashboard header: title `h2.page-title` "Dashboard", "Updated ..." with
  **Refresh**, **Add source**, the dashboard switcher (Overview, Manage).
- Panels: Active Alerts (always), the "Get started with Plexus" setup card
  until setup is done, Recent Events, the stat tiles (TOTAL DEVICES, PLAYBOOKS,
  TOTAL JOBS), and "Not set up yet" for panels without data.

## How to get to it (user POV)

Open the app's address (the Vite port). A signed-out browser gets the login
form at any path; sign in with the dev admin (`APP_ENV=dev`: `admin` /
`netcontrol`) and the Dashboard opens at `/`.

## Driving it with drive.py

No seed data: a fresh database is enough. `--no-login` because the journey
drives the form itself.

```
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name smoke --no-login \
  --goto / --wait-for "#login-username" --shot 01-login \
  --fill "#login-username=admin" --fill "#login-password=netcontrol" --click "button[type=submit]" \
  --wait-for 'nav[aria-label="Main navigation"]' --wait-text "h2.page-title >> Dashboard" \
  --wait-text "Active Alerts" --absent-text "Failed to load dashboard" --shot 02-dashboard \
  --fetch /api/auth/status
```

Proof: `01-login.png` shows the form, `02-dashboard.png` the signed-in
Dashboard with Active Alerts; `result.json` has the `/api/auth/status` body of
the session (`authenticated: true`, `username: admin`,
`must_change_password: false`; tokens are redacted).

Refused sign-in (same start, a wrong password): `--fill
"#login-password=not-the-password" --click "button[type=submit]" --wait-for
".login-error" --absent-text "Active Alerts" --shot 01-refused`. One 401 on
`/api/auth/login` in `result.json` is expected there.

## Gotchas

- `APP_ENV=dev` creates the admin without a forced password change. Without
  it the first sign-in lands on a change-password screen and the journey
  times out waiting for the sidebar.
- A fresh database is not empty: startup seeds 16 demo inventory hosts in
  groups (`routes/seed.py`) with polling on, so the setup card shows "2 of 8
  done" and TOTAL DEVICES 16. The poll loop pings those hosts from your machine
  within the first poll interval.
- The smoke run records no console or HTTP errors; one in `result.json` is
  worth a look. The refused sign-in records exactly one (the 401).
- The refused sign-in shows "401 Invalid username or password": the status
  code leaks into the message (seen 2026-12-09; a product issue, not drift).
