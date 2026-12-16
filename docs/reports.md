# Reports

The Reports page turns data Plexus already collects into tables you can
read on screen and download. It has four tabs:

- **Generate** runs a report now: availability, SLA, alerts, capacity, compliance, interface
  utilization or network documentation.
- **History** lists past report runs and their downloads.
- **Schedules** runs a report on its own every hour, day, week or month.
- **Bandwidth Billing** computes 95th-percentile bandwidth figures per
  circuit for invoicing.

Network documentation reports have their own guide:
[network-documentation-usage.md](network-documentation-usage.md). This page
covers what is common to all reports and the other report types.

## Before you start

- You need the **Reports** feature. See [Who can do what](#who-can-do-what).
- Reports only read stored data. An availability report needs monitoring
  polls, an interface report needs interface counters, a compliance report
  needs compliance scans, and billing needs interface counters for the
  circuit's interface. If that data is missing, the report has no rows or
  shows zeros.

## Generating a report

1. Open **Reports** and stay on the **Generate** tab.
2. Choose a **Report Type**.
3. Choose a **Group**, or keep **All Groups**.
4. For **Availability**, **SLA**, **Alerts**, **Capacity** and **Interface Utilization**, set **Days** (the
   look-back window; default 30). Compliance and network documentation have
   no **Days** field.
5. Choose **Generate**.

The result shows "N rows · Run #ID" and a table with the first 200 rows.
To get all rows, choose **Export** and then **CSV**. For network
documentation the menu also offers **SVG**, **draw.io** and **PDF**.

A report with no data says "Report generated with 0 rows. No data found for
the selected criteria." and offers no download.

## Report types

| Report Type | One row per | Columns |
|---|---|---|
| **Availability** | Host in the scope | host id, hostname, IP address, platform (`device_type`), group, total polls, OK polls, `uptime_pct`, average and maximum latency (ms), average packet loss, average CPU, average memory, `outage_count` |
| **SLA** | Polled host in the scope with polls in the window | host id, hostname, IP address, group id, `window_start` and `window_end` (UTC), `uptime_pct`, `down_seconds`, `unknown_seconds`, average latency (ms), jitter (ms), average packet loss, total polls, `sla_target_status` |
| **Alerts** | Source of alerts (a host, or a probe, path test, service or other subject) with alerts created in the window; the 50 sources with the most alerts, most first | `source_type` (`host` or the subject kind), `host_id` (empty for a non-host source), `source_ref`, `source_name`, group id, `window_start` and `window_end` (UTC), `alert_count`, `resolved_count`, `unresolved_count`, `avg_mttr_minutes`, `oldest_unresolved_at` |
| **Capacity** | Interface with two days or more of daily utilization history in the window; at most 500, the ones nearest the threshold first | host id, hostname, `if_index`, `if_name`, `if_speed_mbps`, `days_of_history`, `latest_day`, `latest_utilization_pct`, `peak_utilization_pct`, `trend_utilization_pct`, `slope_pct_per_day`, `threshold_pct`, `status`, `days_until_threshold`, `threshold_date` |
| **Compliance** | Stored compliance scan result | host id, hostname, IP address, platform, group, profile id and name, status, total, passed and failed rules, scan time |
| **Interface Utilization** | Interface that has samples in the window | hostname, IP address, interface index, name and speed (Mbps), samples, average and peak in/out (bps), average and peak utilization (%) |
| **Network Documentation** | Section entry | See [network-documentation-usage.md](network-documentation-usage.md) |

What the numbers mean:

- **`uptime_pct`** is OK polls divided by all polls in the window, times 100.
  A host with no polls in the window shows `0`.
- **SLA** figures are the ones on the Monitoring SLA page over the last
  **Days**: `uptime_pct` is time-weighted (time with no known state and
  maintenance windows are left out). `sla_target_status` is the worst result
  (`met`, `warn`, `breach` or `no_data`) of the host's SLA targets from their
  latest evaluation, made over each target's own period, so it can cover a
  different period than the window columns. It is empty when no target has
  been evaluated. A scoped user gets only the hosts they may read and must
  pick a group or host in their scope.
- **Alerts** counts the alerts created in the last **Days**. An alert has
  *ended* when its source cleared it, an operator resolved it, or, for an alert
  no source clears, an operator acknowledged it; an alert that is open, or
  acknowledged but not yet cleared by its source, is *unresolved*.
  `avg_mttr_minutes` is the mean time from creation to the end of the ended
  alerts only (empty when none ended); `oldest_unresolved_at` is when the
  oldest unresolved alert was created (UTC; empty when none). Choosing a group
  or host narrows the report to alerts of that host or group's hosts; with
  neither, alerts of no host are included. A scoped user must pick a group or
  host in their scope and gets only the hosts they may read, never alerts of
  no host.
- **Capacity** fits a straight line through each interface's daily 95th
  percentile of utilization over the last **Days** (API default 90) and says
  when it reaches `threshold_pct` (API parameter; default 80). `status` is
  `at threshold` (the line is there already), `heading for threshold` (it is
  rising; `days_until_threshold` and `threshold_date` say when) or `not
  heading for threshold` (flat or falling; both are empty). An interface with
  fewer than two days of history is left out, so a window of 1 day, or a group
  with no history, gives no rows. Choosing a group or host narrows it; a
  scoped user must pick a group or host in their scope and gets only the hosts
  they may read. It is the same estimate as Monitoring's interface capacity.
- **`outage_count`** counts transitions of the host to `down` in the window.
- **Compliance** rows are every stored scan result for the hosts in scope,
  newest first, not only the latest scan per host.
- **Interface Utilization** uses the interface time-series counters.

## History

The **History** tab lists the 50 most recent report runs, from the
**Generate** tab, from schedules and from the API.

| Column | Meaning |
|---|---|
| **ID** | Run number. |
| **Type** | Report type. |
| **Status** | `running` while it runs, then `completed` or `error`. |
| **Rows** | Number of rows. |
| **Started** | Start time. |
| **Actions** | **CSV** and **Artifacts**, for completed runs only. |

**CSV** downloads the run's stored CSV file, or builds one from the stored
rows when the run kept no files. **Artifacts** lists the files the run kept,
each with a **Download** button. A run from the **Generate** tab keeps files
only for network documentation; other types show "No persisted artifacts
found for this run."

The History tab has no delete button.

## Scheduling a report

The **Schedules** tab lists the saved report definitions with their type,
how often they run, the last run and who saved them.

1. Choose **New Schedule**.
2. Enter a **Name**, a **Report Type**, a **Group** (or **All Groups**) and,
   for availability, SLA, alert, capacity and interface reports, **Days** (1 to 3650).
3. Pick **Runs**: **Every hour**, **Every day**, **Every week**, **Every
   month** or **Off (never runs by itself)**.
4. Choose **Create**.

**Edit** changes the name, group, days and schedule; the report type cannot
be changed (create a new schedule instead). **Disable** sets the schedule
to off, so the definition stays but never runs by itself; **Enable** turns
it back on at **Every day** (**Edit** picks another interval). **Delete**
removes the definition; runs it already made stay in **History**. Only the
user who saved a schedule, or an admin, sees these buttons for it.

Schedules made through the API (`POST /api/reports`, see [API](#api)) show
here too, with any interval the scheduler reads, for example `6h`: the
editor lists it as **Every 6h** and keeps it until you pick another. The
schedule text uses the same grammar as network documentation schedules,
described in
[network-documentation-usage.md](network-documentation-usage.md#api-scheduling);
the `@hourly`, `@daily`, `@weekly` and `@monthly` forms work as well.

A background task checks once a minute for definitions whose interval has
passed since their last run. A scheduled run always keeps files:

| Report type | Files kept |
|---|---|
| Any | CSV |
| `ipam_utilization`, `ipam_forecast` | CSV and PDF |
| `network_documentation` | CSV, SVG, draw.io and PDF |

### Delivering a scheduled run

A schedule made through the API can name a notification channel: put
`"channel_id": "<channel id>"` in its `parameters_json` (the id is in
**Settings > Notifications**; the Schedules editor has no channel field
yet). After each scheduled run Plexus sends one notice through that channel
(email, webhook, Teams, Slack, Webex, PagerDuty and the other channel
types): the report's name and type, its row count, the run number and the
names of the files it kept. The channel's severity floor and rate limit do
not apply to these notices.

An **email** channel also attaches the files the run kept (CSV, PDF, SVG,
draw.io) to the message, and sends it to the channel's recipients (the
channel's `mail_to`). When the files together are over 8 MB they are left
off and the message says so; download them from **History**. Other channel
types send the notice only; download the files from **History**.

A failed delivery does not fail the run. The run stays `completed`, and its
`delivery_status` (`sent` or `failed`), `delivery_channel` and
`delivery_error` (secrets removed) are on `GET /api/reports/runs/{run_id}`.
A report whose channel was deleted or disabled fails its delivery the same
way. Saving a report with a `channel_id` that is not a configured channel
gives `422`.

Scheduled runs appear on the **History** tab like any other run. A
definition with an empty schedule or `off`, `none`, `disabled` or `manual`
never runs by itself.

## Bandwidth billing

Billing works on circuits. A circuit is one interface on one device, with a
commit rate and a price.

### Creating a circuit

1. Open the **Bandwidth Billing** tab and choose **+ New Circuit**.
2. Fill in **Circuit Name**, **Customer**, **Device** and **Interface
   Index** (the SNMP ifIndex). **Interface Name** is a label only.
3. Set **Commit Rate (bps)**, **Cost per Mbps**, **Currency**, **Billing
   Day** (1 to 28) and **Billing Cycle** (**Monthly** or **Weekly**).
   **Burst Limit (bps)** is stored but not used in the calculation.
4. Choose **Create**. The device and interface index cannot be changed
   later; the **Edit Billing Circuit** dialog says so. **Edit** can turn a circuit off with **Enabled**.

### Generating billing periods

1. Choose **Generate Billing**.
2. Pick one **Circuit**, or leave **All enabled circuits**.
3. Set **Period Start** and **Period End**, or leave both blank to use the
   most recent completed cycle. A single date is ignored.
4. Choose **Generate**. A message says how many periods were made, how
   many have an overage and how many are partial (see below).

### How the figures are computed

- Plexus takes every in and out rate sample of the interface in the period.
  It sorts each list and drops the top 5%; the highest remaining value is the
  95th percentile (**P95 In**, **P95 Out**).
- **P95 Billing** is the higher of the two.
- **Overage** is P95 Billing minus the commit rate, when a commit rate is
  set. **Cost** is the overage in Mbps times **Cost per Mbps**. Plexus does
  not compute the base price of the commit.
- **Status** is `overage` (red) when P95 Billing is above the commit rate,
  otherwise `generated` (green).
- **View** opens **Billing Period Detail** with the sample count, the P95
  figures, the commit rate and a chart of inbound and outbound Mbps.
- **Partial periods.** Interface samples are kept 35 days. A period
  generated after its first samples were deleted, or for an interface
  first polled inside the period, is computed from the samples that are
  stored. Such a period has a **partial** badge beside its status, and
  **Billing Period Detail** says when its samples begin. Generate a
  monthly period within four days of its end to bill from the whole
  month.

The cards at the top show **Total Circuits**, **Enabled**, **Billing
Periods**, **Overages** and **Total Overage Cost**. The **Customer** filter
narrows the circuits, the periods and the cards.

## Rules worth knowing

- **Run retention.** Report runs older than 120 days are deleted with their
  files. The server setting `APP_REPORT_RUN_RETENTION_DAYS` changes this (at
  least 7). The cleanup only runs after a scheduler cycle that ran at least
  one scheduled report.
- **Scheduler limits.** At most 10 due definitions run per cycle
  (`APP_REPORT_SCHEDULER_MAX_RUNS_PER_CYCLE`, 1 to 50).
  `APP_REPORT_SCHEDULER_ENABLED=false` turns schedules off.
- **Billing data age.** Billing reads the interface time-series counters,
  which Monitoring keeps for 30 days by default
  ([DATA_RETENTION.md](../DATA_RETENTION.md)). A period older than that has
  few or no samples.
- **Weekly cycles** end at the most recent Monday 00:00 UTC and start seven
  days before. **Monthly cycles** run from billing day to billing day.
- **Deleting a circuit** deletes all of its billing periods.
- **Cost column currency.** The periods table and the cards show the cost
  with a `$` sign whatever **Currency** says.
- **Audit.** Circuit changes and billing generation are written to the
  audit log under category `billing`. Report generation is not audited.

## Who can do what

| Action | Needs |
|---|---|
| Generate reports, see History, download CSV and files | The `reports` feature |
| Create or list scheduled report definitions | The `reports` feature |
| Edit, disable or delete a scheduled report definition | The `reports` feature, and only the user who created it or an admin |
| See billing circuits, periods and cards | The `reports` feature |
| Create, edit or delete a circuit, generate billing | `reports.write` (**Modify** on Reports in the access group). Without it the buttons are not shown |

## API

All routes need the `reports` feature, a session with CSRF token on writes,
or the server API token. Billing writes also need `reports.write`. See [api-reference.md](api-reference.md) for the
general rules.

```
POST   /api/reports/generate
GET    /api/reports/runs[?report_id=&limit=]
GET    /api/reports/runs/{run_id}
GET    /api/reports/runs/{run_id}/csv
GET    /api/reports/runs/{run_id}/artifacts
GET    /api/reports/artifacts/{artifact_id}
GET    /api/reports
POST   /api/reports
PUT    /api/reports/{report_id}
DELETE /api/reports/{report_id}
GET    /api/reports/export/{availability|compliance|interface}[?group_id=&days=]
```

`GET`, `POST`, `PUT` and `DELETE /api/reports` manage scheduled report
definitions. Every user with the feature sees them. `PUT` and `DELETE` answer
`403` unless the caller created the definition or is an admin; a definition
created with the server API token is changed by an admin or the token.

`channel_id` in `parameters_json` delivers each scheduled run through that
notification channel ([Delivering a scheduled run](#delivering-a-scheduled-run)).

`PUT /api/reports/{report_id}` takes `name`, `parameters_json` and
`schedule`, and replaces all three; the report type and the owner stay. An
empty name or a `days` value outside 1 to 3650 gives `422`, an unknown id
`404`. A schedule of `off` (or empty) disables the definition.

```json
POST /api/reports/generate
{
  "report_type": "availability",
  "parameters": { "group_id": 4, "days": 7 },
  "persist_artifacts": true
}
```

The answer has `run_id`, `report_type`, `row_count`, `artifact_count`,
`artifacts` and `rows`. An unknown `report_type` gives `400`.

The API also knows three IPAM types that the UI does not list:
`ipam_utilization` (`vrf_name`, `threshold_pct`), `ipam_forecast`
(`vrf_name`, `lookback_days`, `target_pct`, `min_points`) and `ipam_history`
(`address`, `hostname`, `vrf_name`, `days`, `limit`). Each also has a direct
export under `/api/reports/export/`.

`days` and `lookback_days` take 1 to 3650, in the parameters of a generated
or scheduled report and on the direct exports. A value outside that range,
or one that is not a whole number, gives `422`; `POST /api/reports` refuses
a definition with such a value.

Billing routes are under `/api/billing/`: `circuits`, `customers`,
`summary`, `periods`, `periods/{id}`, `periods/{id}/usage` and
`POST /api/billing/generate`:

```json
POST /api/billing/generate
{ "circuit_id": 2, "period_start": "2026-10-01T00:00:00Z", "period_end": "2026-11-01T00:00:00Z" }
```

The answer is `{"periods": [...], "count": 1}`. A period's `partial_from`
is the time (UTC) its interface's samples begin when that is after
`period_start`, and empty otherwise; the CSV export has the same column.
A disabled circuit gives `400`, an unknown one `404`. The UI has no billing
download;
`GET /api/billing/export/periods[?customer=&circuit_id=&limit=]` returns
the periods as `billing_report.csv` (default 500 rows, at most 10,000).
