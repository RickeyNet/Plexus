# System health (Plexus's own poller)

**Settings > System > System health** (administrators) says whether Plexus
itself keeps up: the poll loop's last sweep and the "poll loop is behind"
notice, the newest sweeps, every background job (task state and, for the
jobs that report passes, their last pass and failure), the receivers' drop
counters and the delivery queues. Source:
`src/pages/Settings/SystemHealthSection.tsx`, `systemHealth.ts`,
`src/api/systemHealth.ts` (under `netcontrol/static/frontend/`);
`netcontrol/poller_health.py`, `GET /api/admin/system-health`. User guide:
`docs/monitoring.md` "System health: is Plexus itself keeping up".

## Sub-features

- `[aria-label="System health"]` group: the poll loop line ("Last sweep
  finished ..."), a red "The poll loop is behind" notice with **Open the
  alert** when no sweep finished in the set intervals.
- Tables by `aria-label`: "Recent monitoring sweeps" (Scheduled and Manual
  rows), "Background jobs", "Receivers", "Delivery queues" (an empty state
  instead of the table when no channel, SIEM sink or webhook runs).
- Background jobs: one row per job this server started, named after its
  loop function; a job that reports passes shows them on that row ("N ok,
  M failed"). **Other process** only for a job another server on the same
  database reported.

## How to get to it (user POV)

Sidebar **Settings**, group General, **System**; the section sits under the
system information. Not shown to a user who is not an administrator; the
API answers them 403.

## Driving it with drive.py

Seed: a fresh database polled once (Poll Now on Monitoring, or the
monitoring-drilldown seed), so a sweep is stored.

```
G='[aria-label="System health"]'; J='table[aria-label="Background jobs"]'
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name system-health --viewport 1500x1400 --timeout 60 \
  --goto /settings/system --wait-for "$G" --wait-text "$G >> Recent sweeps" --wait-for 'table[aria-label="Recent monitoring sweeps"] tbody tr' \
  --wait-text "$J >> Running" --absent-text "$J >> Other process" \
  --assert "[...document.querySelectorAll('$J tbody tr')].some(r => r.textContent.startsWith('_monitoring_poll_loop') && /\d+ ok, \d+ failed/.test(r.textContent))" \
  --wait-for 'table[aria-label="Receivers"]' --wait-text "$G >> Delivery queues" --absent-text "The poll loop is behind" --shot 01-system-health \
  --fetch /api/admin/system-health
PYTHONUTF8=1 MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --user reader --password journey-pass-123 --name system-health-reader --timeout 60 \
  --goto /settings/system --wait-text "h2.page-title >> Settings" --absent-text "Recent sweeps" \
  --assert "(async () => (await fetch('/api/admin/system-health', {credentials: 'include'})).status === 403)()" --shot 01-not-admin
```

Proof: `01-system-health` the sweeps of this server, every job Running (or
Finished for a one-off) on one row, the poll loop's own row with its passes,
no "Other process" on a single server, no behind notice; the API answers.
The second run (`reader` from the monitoring-drilldown seed, or any
non-admin user) sees no System health and gets 403 from the API.

## Gotchas

- With one server, any "Other process" row is a defect: on 2026-12-13 every
  job that reports passes showed twice, its task row "Not reported" and its
  heartbeat as "Other process" (task and heartbeat names differed); fixed by
  `register_tasks(..., reports_as=...)` in `lifespan` and the match at the
  first `timed_pass`.
- A scheduled sweep can show Due 0 and Polled 0 when Poll Now polled every
  device less than an interval before it: not a defect.
- The reader's run records the 403 of `/api/admin/system-health` and of
  `/api/admin/capabilities`.
