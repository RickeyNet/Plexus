# Alerts, alert detail and acknowledging

**Monitoring > Alerts** (`/monitoring/alerts`, no sub-tabs) is one list of
every alert (devices, probes, path tests, the vendor feeds and the Cato
checks), newest first, one page of 200 at a time, under a **Right now**
summary of what is down at the moment; each alert has a detail page. The old
Vendor alerts sub-tab (`/monitoring/alerts/vendor`) redirects here; its feed
settings, Poll Now and Run Check are under **Configure > Rules** (Kind Vendor alert feeds). Source:
`src/pages/Monitoring/AlertViewsTab.tsx`, `AlertsRightNow.tsx`,
`AlertsTab.tsx`, `AlertSourceEntriesPanel.tsx`, `AlertDetail.tsx`,
`alertDetailParts.ts`, `AlertFeedsTab.tsx`,
`helpers.ts` (`alertState`, `ALERT_SOURCE_FILTERS`, `alertSourceEntries`,
`alertSubjectLink`, `offersAckAllMatching`, `ackAllMatchingMessage`),
`src/api/monitoring.ts` (under `netcontrol/static/frontend/`).

## Sub-features

- **Right now** (`section[aria-label="Right now"]`): the Dashboard's Needs
  attention rows for devices unreachable or critical, interfaces down and
  down or degraded on integrations; absent when nothing is wrong or without
  the `dashboard` feature. Each row opens the list it counts: devices not OK
  (`/monitoring?problems=1`), devices with an interface down
  (`/monitoring?down=if_down`), the integration items down or degraded.
- Filters, all in the query string: search `[aria-label="Search alerts"]`,
  `[aria-label="Filter by source"]` (Devices, Probes, Path tests, Meraki,
  Cato, AWS, Azure, Integration availability, the two Cato checks; a vendor
  feed or check adds its own entries under the list, the old Vendor alerts
  panel), `[aria-label="Filter by severity"]`,
  `[aria-label="Filter by state"]` (Open, Acknowledged, Open and
  acknowledged, Resolved, All states), `[aria-label="Filter by owner"]`,
  the **Route churn** toggle, `?host=<id>` (a "Device: ... ×" badge).
- Empty with the default filter: "No open alerts." and **Show
  acknowledged alerts** (sets `?ack=ack`).
- Per row: severity and state badges, the subject as a link (device page;
  a probe, path test or vendor feed entry: its list), the metric (a link to
  the alert), the reason line (what, against what, since when, raised by),
  "Since <time>", the rule as a link to its editor, **Details**,
  **Acknowledge** (or "Acknowledged by <user>", "Still active").
- Bulk: "Select all (N)", **Acknowledge Selected (N)**, **Acknowledge page
  (N)** with a confirm dialog "Acknowledge this page".
- **Acknowledge all matching (N)**: only when more alerts match than the page
  shows (over 200); confirm dialog "Acknowledge all matching alerts", then an
  "Alerts acknowledged" dialog with the count, **Undo…** and **Close**; the
  tab then has an **Undo alert change** menu.
- Detail page `/monitoring/alerts/<id>`: title "<host> · <metric>", header
  buttons **Acknowledge**, **Suppress** (a suppression form on the device and
  metric), **Route history** (route churn), **All alerts of this device**,
  **Open device** (no device: **Open <subject>**); card
  `[aria-label="Alert summary"]` with severity and state (Open, Acknowledged,
  Cleared; "Still active" after an acknowledge); "What raised it" (the rule a
  link to `/monitoring/configure?rule=<id>`, which opens its editor),
  **Value over time** (the stored samples with the threshold line), **Timeline**
  (raised, notified on which channel, escalated, acknowledged, cleared,
  recovery notices), Alert and Device facts, Related. A bad or unknown id shows "Alert not found" with
  **Back to Alerts**.

- **Show commands** (`[aria-label="Show commands"]`, feature `jobs`): the
  commands of this alert, **Run Show Commands** with a credential, the runs
  kept with the alert, **View Output**. Runs at raise time (Settings >
  Monitoring) say "Plexus, when raised".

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
  --wait-text '[aria-label="Alert summary"] >> Open' --wait-for '[aria-label="Value over time"]' \
  --wait-text '[aria-label="Timeline"] >> Raised (' --shot 03-detail \
  --click-text ".page-header-actions >> Suppress" --wait-text "[role=dialog] >> Create Alert Suppression" --shot 03b-suppress \
  --click-text "[role=dialog] >> Cancel" \
  --click-text ".page-header-actions >> Acknowledge" --wait-text '[aria-label="Alert summary"] >> Acknowledged' --shot 04-detail-acknowledged \
  --click-text "All alerts of this device" --wait-url "/monitoring/alerts?" --shot 05-host-alerts \
  --goto /monitoring/alerts --click-text "Acknowledge page (" --wait-text "[role=dialog] >> Acknowledge all" --shot 06-confirm \
  --click-text "[role=dialog] >> Acknowledge page" --wait-text "No open alerts." --shot 07-none-open \
  --goto '/monitoring/alerts?source=meraki&ack=all' --wait-for '[aria-label="Meraki alerts"]' --shot 08-feed-source \
  --goto /monitoring/alerts/vendor --wait-url /monitoring/alerts --wait-for '[aria-label="Filter by source"]' \
  --goto '/monitoring/configure?kind=feed' --wait-for '[aria-label="Cato checks"]' --shot 09-alert-feeds \
  --fetch "/api/monitoring/alerts?acknowledged=false&with_total=true"
```

Proof: the list after the polls, the detail page with its value chart and
timeline and the Suppress form, going from Open to
Acknowledged (its Acknowledge button gone), the host filter, the confirm
dialog, "No open alerts." (with **Show acknowledged alerts**) after **Acknowledge page**, and the API agreeing:
`{"alerts": [], "total": 0}` unacknowledged; the Meraki Source with the
feed's own entries panel, the old Vendor alerts path redirected and
Configure > Rules (Kind Vendor alert feeds) with the Cato checks.

"Acknowledge all matching" (not proved yet): after the polls,
`--wait-text "Acknowledge all matching ("` fails because the precondition is
missing (see Gotchas); do not replace it with Acknowledge page.

Show commands, on a sweep database (`seeded_app.py start`, then the backend
through `seeded_app.py backend --port <api>`): the open CPU alert of
`inv-cli-1` (its id: Monitoring > Alerts, search `inv-cli-1`, **Details**).
The default credential is the admin's Invented login, so no credential is
chosen. Proved 2026-12-22 with the new interface on:

```
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name alert-commands \
  --goto /monitoring/alerts/<id> --wait-text "Not run for this alert yet." --wait-text "Invented login" \
  --click-text "Run Show Commands" --wait-text "View Output" --absent-text "No credential configured" --shot run \
  --click-text "View Output" --wait-text "Invented answer of inv-cli-1 to: show" --shot output
```

On a demo database (no sweep data) it needs the SSH stand-in and the credential owner of
[show-commands.md](show-commands.md), and an alert other than `host_down`
(which has no commands), such as a `cpu` one raised in the backend process
with `db.create_monitoring_alert`:

```
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name alert-commands \
  --goto /monitoring/alerts/<id> --wait-text "Not run for this alert yet." \
  --fill-label "Credential=Default SSH" --click-text "Run Show Commands" --wait-text "View Output" --shot run \
  --click-text "View Output" --wait-text "<a line of the answer>" --shot output
```

## Gotchas

- **Acknowledge all matching** needs more than 200 open alerts matching the
  filters (`MONITORING_PAGE_SIZE`). The seeded hosts give at most 16, so it is
  unreachable on a fresh database. A user path that would create it: import
  over 200 hosts on unused documentation addresses (Inventory > Import, a CSV)
  and Poll Now twice; `drive.py` has no file-upload step yet, so that import
  is a harness gap.
- The journey ends with every alert acknowledged: a second run on the same
  database waits for "Acknowledge page (" until new alerts open (a new
  database, or new polls raising new alerts).
- The number of alerts depends on your network: a seeded address that answers
  ping there raises none. Assert on "Acknowledge page (" and the end state, not
  on a count.
- A `host_down` alert charts the ping loss (`packet_loss_pct`); with fewer
  than two polls stored the card says no samples. The timeline lists
  notices only when a notification channel is set up (Settings).
- The first `--click-text "Details"` opens the newest alert; the state badge
  text is upper case on screen (OPEN), and text matches ignore case.
- After an acknowledge the alert stays listed under Acknowledged with "Still
  active" until the host answers again.
