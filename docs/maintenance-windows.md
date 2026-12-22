# Maintenance windows

A maintenance window is a time period in which changes to production devices
are allowed. Plexus checks the windows when someone executes a deployment.
Depending on the window's policy, a deployment outside the window is blocked
or only logged with a warning. You use windows to keep staged changes inside
agreed change times. A window can also silence the monitoring alerts of the
devices it covers and leave its time out of their SLA and availability
figures, so planned work neither pages anyone nor counts as an outage (see
[Silencing alerts and leaving SLA](#silencing-alerts-and-leaving-sla)).

## Where it is

Open **Change > Changes** and choose the **Maintenance** tab. The page is
called Change Management; its other tabs are described in
[Change management](change-management.md) and [Deployments](deployments.md).

You need the `deployments` feature to see the windows and
`deployments.write` to create, edit or delete them. Admins can do both. Scope
uses inventory groups, so create the groups first.

## Creating a window

1. Choose **+ New Window**.
2. Fill in the form:

| Field | Meaning |
|---|---|
| Name | Required. For example "Weekly core patching". |
| Description | Optional text shown under the name. |
| Start / End | Date and time in your browser's local time. Plexus stores them in UTC. |
| Recurrence | **One-shot**, **Daily**, **Weekly** or **Monthly (same day of the month)**. |
| Weekdays | Shown for **Weekly**. Pick at least one of **Mon** to **Sun**. |
| Policy | What happens to a change outside the window. See below. |
| Scope | Click inventory groups to select them. No group selected means the window is global. |
| Silence alerts while in force | While the window is open, no monitoring alert is raised for the devices of its groups (every device for a global window). |
| Leave this time out of SLA and availability | The window's open time is left out of those devices' uptime. |
| Enabled | A disabled window is ignored. |

3. Choose **Create**.

**Edit** opens the same form with the saved values; choose **Save**. The
delete button removes the window after you confirm.

### Recurrence

| Recurrence | When the window is open |
|---|---|
| **One-shot** | Once, from **Start** to **End**. End must be after start. |
| **Daily** | Every day from the date of **Start**, at the time of day of **Start**, for the length **End** minus **Start**. |
| **Weekly** | Like Daily, but only on the selected weekdays. |
| **Monthly** | Every month on the day of the month of **Start**, at its time of day, for the same length. A month without that day (the 31st in a 30-day month) has no window. |

For Daily, Weekly and Monthly, set **End** on the same day as **Start**, or on the
next day for a window that crosses midnight. If **End** is not after
**Start**, Plexus adds one day to the length. A recurring window has no last
date: disable or delete it to stop it. A repeating window is at most a day
long (Daily), a week (Weekly) or 28 days (Monthly).

### Policy

| Form option | List label | Effect |
|---|---|---|
| **Block changes outside window** | Block outside (red) | While the window is closed, deployments to its scope are blocked. This is the default. |
| **Warn outside window** | Warn outside (amber) | While the window is closed, deployments go ahead and a warning is written to the audit log. |
| **Allow inside window only (advisory)** | Allow inside (green) | While the window is open, deployments to its scope are allowed even if a block window is closed. When it is closed it has no effect. |

## How a deployment is checked

When a deployment is executed, Plexus takes every enabled window that is
global or includes the deployment's inventory group. It decides in this
order:

1. An open **Allow** window applies: the deployment runs.
2. An open **Block** window applies: the deployment runs (it is inside its
   window).
3. A closed **Block** window applies: the deployment is refused with
   `Blocked by maintenance window '<name>' (next opens <start>)`. The time
   shown is the window's stored **Start**.
4. A closed **Warn** window applies: the deployment runs and the audit log
   records `deployment.execute_outside_window`.
5. Otherwise the deployment runs.

A refused deployment is recorded as `deployment.execute_blocked` in the audit
log. The approval gate of a deployment is checked before the windows; see
[Deployments](deployments.md).

## Silencing alerts and leaving SLA

Two check boxes make a window part of monitoring as well as of the change
gate. They work the same for every policy, and only while the window is
open (an **Allow** window used only for monitoring is a good choice: it
never blocks a deployment).

- **Silence alerts while in force.** The window counts as an
  [alert suppression](monitoring.md#suppressions-configure--suppressions)
  of every metric for each of its groups (global: every device). No alert
  is raised for those devices while it is open, the poll data is still
  stored, and an alert already open is not closed by the window (it still
  resolves when its condition clears). When the window closes, alerting
  resumes at the next poll.
- **Leave this time out of SLA and availability.** The window's open time
  is left out of the uptime of the devices of its groups, as unknown time
  is: a device down only during the window reads 100%. The outage is still
  listed with its times. It applies to every window Plexus computes the
  uptime for, the past included, so a window created after the work also
  excuses it. The SLA tables, SLA targets, **Availability & SLA > Devices**
  and the availability report all read the same figure; see
  [SLA monitoring](sla-monitoring.md).

While a window that silences is open, the device's health header on its
**Devices** page shows it as suppressed and names the window under
maintenance. Windows cover inventory hosts (by their group); devices read
only from a vendor API, without an inventory host, are muted on the
topology instead.

## Reading the list

| Column | Shows |
|---|---|
| Name | The name and description. |
| Window | Start and end in your local time. |
| Recurrence | One-shot, Daily, Weekly (with the weekdays) or Monthly. |
| Scope | The group names, or "All groups (global)". |
| Policy | The policy badge, with "Silences alerts" and "Out of SLA" under it when they are set. |
| State | **Active** (green): the window is open now. **Idle**: enabled but closed now. **Disabled**: switched off. |

Open windows are listed first, then the rest by start time.

## Rules worth knowing

- **Only deployment execution is gated.** Windows do not affect jobs on the
  Delegator page ([Running jobs](jobs.md)) or Lab simulations. Monitoring
  alerts and SLA figures change only for a window with the check boxes
  above set; a single device or metric is silenced with an alert
  suppression in [Monitoring](monitoring.md).
- **UTC.** Daily and weekly windows repeat at the same UTC time of day, and
  weekdays are UTC weekdays. Near midnight, or across a daylight saving
  change, the local time and day can differ from what you entered.
- **No windows, no limit.** With no windows, deployments run at any time.
  The deployment approval gate still applies.
- **Validation.** The API checks times, policy, recurrence and weekdays when
  a window is created, and the schedule as it will be stored when an update
  changes any part of it.
- **Deleting a window** also removes its scope. Deployments are not
  changed.

## Who can do what

| Action | Needs |
|---|---|
| See windows | `deployments` feature |
| Create, edit, delete windows (the silence and SLA check boxes included) | `deployments.write` feature, or admin |
| Preview the verdict with `/check` | `deployments.write` feature, or admin (it is a POST) |

Window changes are written to the audit log under `maintenance-windows`
(`window.created`, `window.updated`, `window.deleted`). See
[Audit log](audit-log.md).

## API

All routes follow the usual session and CSRF rules. See also
[API reference](api-reference.md).

```
GET    /api/maintenance-windows
GET    /api/maintenance-windows/{id}
POST   /api/maintenance-windows
PUT    /api/maintenance-windows/{id}
DELETE /api/maintenance-windows/{id}
POST   /api/maintenance-windows/check
```

Create a weekly window, Tuesday and Thursday 22:00 to 02:00 UTC, for two
groups:

```json
POST /api/maintenance-windows
{
  "name": "Branch patching",
  "description": "Branch routers only",
  "start_at": "2026-12-01T22:00:00Z",
  "end_at": "2026-12-02T02:00:00Z",
  "recurrence": "weekly",
  "weekday_mask": 10,
  "policy": "block_outside_window",
  "enabled": true,
  "silence_alerts": true,
  "exclude_from_sla": true,
  "group_ids": [4, 7]
}
```

The answer is `{"id": <new id>}`. `weekday_mask` has one bit per day: 1 =
Monday, 2 = Tuesday, 4 = Wednesday, 8 = Thursday, 16 = Friday, 32 =
Saturday, 64 = Sunday. `policy` is `block_outside_window`,
`warn_outside_window` or `allow_changes`; `recurrence` is `none`, `daily`,
`weekly` or `monthly`. `silence_alerts` and `exclude_from_sla` default to
false (rows read them back as 1 or 0). A timestamp without a zone is read
as UTC.

List rows carry `scopes` (`group_id`, `group_name`), `group_ids` and
`is_active`. On `PUT`, a key that is left out is not changed, and
`group_ids` replaces the whole scope.

Ask what would happen to a change for some groups now:

```json
POST /api/maintenance-windows/check
{ "group_ids": [4] }
```

```json
{
  "allowed": false,
  "reason": "Blocked by maintenance window 'Branch patching' (next opens 2026-12-01T22:00:00Z)",
  "policy": "block_outside_window",
  "window": { "id": 3, "name": "Branch patching" },
  "warning": ""
}
```

The `window` object in a real answer holds the full window row.
