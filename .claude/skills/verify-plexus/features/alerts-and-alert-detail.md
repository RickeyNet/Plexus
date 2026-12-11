# Alerts, alert detail and acknowledging

**Monitoring > Alerts > Alerts** (`/monitoring/alerts`) lists the alerts
raised on inventory devices (polls, rules, integrations), newest first, one
page of 200 at a time, under a **Right now** summary of what is down at the
moment; each alert has a detail page. Source:
`src/pages/Monitoring/AlertViewsTab.tsx`, `AlertsRightNow.tsx`,
`AlertsTab.tsx`, `AlertDetail.tsx`,
`helpers.ts` (`alertState`, `offersAckAllMatching`, `ackAllMatchingMessage`),
`src/api/monitoring.ts` (under `netcontrol/static/frontend/`).

## Sub-features

- **Right now** (`section[aria-label="Right now"]`): the Dashboard's Needs
  attention rows for devices unreachable or critical, interfaces down and
  down or degraded on integrations; absent when nothing is wrong or without
  the `dashboard` feature.
- Filters, all in the query string: search `[aria-label="Search alerts"]`,
  `[aria-label="Filter by source"]`, `[aria-label="Filter by severity"]`,
  `[aria-label="Filter by acknowledgement"]` (Unacknowledged, Acknowledged,
  All), the **Route churn** toggle, `?host=<id>` (a "Device: ... ×" badge).
- Empty with the default filter: "No unacknowledged alerts." and **Show
  acknowledged alerts** (sets `?ack=ack`).
- Per row: severity badge, device and metric (a link), **Details**,
  **Acknowledge** (or "Acknowledged by <user>", "Still active").
- Bulk: "Select all (N)", **Acknowledge Selected (N)**, **Acknowledge page
  (N)** with a confirm dialog "Acknowledge this page".
- **Acknowledge all matching (N)**: only when more alerts match than the page
  shows (over 200); confirm dialog "Acknowledge all matching alerts", then an
  "Alerts acknowledged" dialog with the count.
- Detail page `/monitoring/alerts/<id>`: title "<host> · <metric>", header
  buttons **Acknowledge**, **All alerts of this device**, **Open device**; card
  `[aria-label="Alert summary"]` with severity and state (Open, Acknowledged,
  Cleared; "Still active" after an acknowledge); "What raised it", Alert and
  Device facts, Related. A bad or unknown id shows "Alert not found" with
  **Back to Alerts**.

## How to get to it (user POV)

**Observe > Monitoring > Alerts**, then **Details** (or the device name) on a
row. Alerts appear once the monitoring poll finds a host down twice in a row
(Settings > Monitoring, "Host down after (polls)", default 2).

## Driving it with drive.py

Seed: the 16 demo hosts a fresh database gets, polled twice with **Poll Now**
on Monitoring > Devices (about 10 s each). The hosts that do not answer ping
get a critical `host_down` alert.

```
T='[aria-label="Monitoring sections"]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name alerts --timeout 120 \
  --goto /monitoring --wait-text "h2.page-title >> Monitoring" \
  --click-text "Poll Now" --wait-for '[aria-label="Dismiss poll progress"]' --click '[aria-label="Dismiss poll progress"]' \
  --click-text "Poll Now" --wait-for '[aria-label="Dismiss poll progress"]' --shot 01-polled \
  --click-text "$T >> Alerts" --wait-url /monitoring/alerts --wait-text "Acknowledge page (" --shot 02-alerts \
  --click-text "Details" --wait-url /monitoring/alerts/ --wait-text "What raised it" \
  --wait-text '[aria-label="Alert summary"] >> Open' --shot 03-detail \
  --click-text ".page-header-actions >> Acknowledge" --wait-text '[aria-label="Alert summary"] >> Acknowledged' --shot 04-detail-acknowledged \
  --click-text "All alerts of this device" --wait-url "/monitoring/alerts?" --shot 05-host-alerts \
  --goto /monitoring/alerts --click-text "Acknowledge page (" --wait-text "[role=dialog] >> Acknowledge all" --shot 06-confirm \
  --click-text "[role=dialog] >> Acknowledge page" --wait-text "No unacknowledged alerts." --shot 07-none-open \
  --fetch "/api/monitoring/alerts?acknowledged=false&with_total=true"
```

Proof: the list after the polls, the detail page going from Open to
Acknowledged (its Acknowledge button gone), the host filter, the confirm
dialog, "No unacknowledged alerts." (with **Show acknowledged alerts**) after **Acknowledge page**, and the API agreeing:
`{"alerts": [], "total": 0}` unacknowledged.

"Acknowledge all matching" (not proved yet): after the polls,
`--wait-text "Acknowledge all matching ("` fails because the precondition is
missing (see Gotchas); do not replace it with Acknowledge page.

## Gotchas

- **Acknowledge all matching** needs more than 200 open alerts matching the
  filters (`MONITORING_PAGE_SIZE`). The seeded hosts give at most 16, so it is
  unreachable on a fresh database. A user path that would create it: import
  over 200 hosts on unused documentation addresses (Inventory > Import, a CSV)
  and Poll Now twice; `drive.py` has no file-upload step yet, so that import
  is a harness gap.
- The number of alerts depends on your network: a seeded address that answers
  ping there raises none. Assert on "Acknowledge page (" and the end state, not
  on a count.
- The first `--click-text "Details"` opens the newest alert; the state badge
  text is upper case on screen (OPEN), and text matches ignore case.
- After an acknowledge the alert stays listed under Acknowledged with "Still
  active" until the host answers again.
