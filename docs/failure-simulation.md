# Failure simulation - Usage Guide

Failure simulation answers one question before a maintenance window or a
resilience review: if this device, link, site or circuit went away, what
would break? It also finds the single points of failure of the map, can look
for them on a schedule, and alerts when something that had a backup has lost
it.

Everything is worked out from data Plexus has already collected. Nothing is
failed, sent or changed on the network.

## Where it is and what you need

| What | Where | Needs |
|---|---|---|
| Simulate a failure and see what it affects | **Topology**, **Simulate failure** in the map's toolbar | `topology` |
| One flow with a failure | The API (`GET /api/topology/path/failure`) | `topology` |
| The single points of failure, their schedule and acceptances | The API (see [API](#api)); there is no screen for the list yet | `topology` to read, `topology.write` to run a check or accept, an administrator for the schedule |
| The alerts | **Monitoring > Alerts** | `monitoring` |

The simulation is only as good as the data under it. Before you rely on a
result, collect the devices (**Sources > All other devices (SSH) >
Collect**) so that route tables, configuration backups and the
[routing state for backup paths](path-trace.md#routing-state-for-backup-paths)
are fresh, and save the paths that matter as
[saved paths](path-trace.md#saved-paths): they are the "traffic" a failure is
judged against. Services ([Service Monitoring](service-monitoring.md)) and
circuits ([Circuits](circuits.md)) are judged too when they exist.

## Simulating a failure

1. Open **Topology** and choose **Simulate failure**.
2. Pick what fails: click devices and links on the map, or choose a site or
   a circuit in the card. Up to four fail together; a site or a circuit
   counts as one.
3. Choose **Simulate failure** in the card.

The result lists the saved paths the failure affects, worst first, and below
them the services, sites and devices affected:

| Shown as | Means |
|---|---|
| **Lost** | The traffic no longer passes: it has nowhere to go, or a rule blocks it on the path it would take. |
| **Undecided** | Plexus cannot show another path and cannot show there is none. The row says why and what to collect. |
| **Changed** | The traffic takes another path, in full or in part. |
| **Ends at what was failed** | An end of the path is itself failed, so it is not counted as broken. |

A path is reported as surviving only when Plexus can show the new path hop
by hop from collected data. Anything else is lost or undecided: there is no
"probably fails over". Undecided is never counted as unaffected.

The map, the colors, sharing a result by its address and the CSV download
are described in
[Simulating a failure on the map](path-trace.md#simulating-a-failure-on-the-map).

## Single points of failure

The check fails every device of the map, every link that is up and every
circuit tied to a device of the map, one at a time, and sorts each into one
of four groups:

| Group | Means |
|---|---|
| **Single point** | Its loss alone cuts something off for certain: a saved path that works now is lost or blocked, a service goes down, or a device loses every link to the rest of the map. Listed worst first: by the services that would go down, then the saved paths cut, then the devices cut off. |
| **Undecided** | Nothing is cut off for certain, and a saved path or a service could not be decided. |
| **Not checked** | The run was cancelled or met its 10 minute limit before it was looked at in full. |
| **Redundant** | Checked in full, nothing cut off, nothing undecided. Counted, not listed. |

One check runs at a time, in the background. A second start is refused
while one runs and says who started it. A run that is cancelled, or meets
the time limit, keeps what it finished. A run whose server stopped is marked
interrupted and keeps nothing: start it again.

### Running it on a schedule

An administrator turns the schedule on and sets how often it runs, from
every hour to once a week (default: off, every 24 hours):

```
PUT /api/topology/failure/single-points/schedule
{"enabled": true, "interval_hours": 24}
```

A scheduled run is listed as started by `schedule`, checks services and
circuits, and can be cancelled by an administrator. With several Plexus
servers on one database, one of them starts it, once per interval. After a
restart the interval still counts from the last scheduled start. A scheduled
run that was interrupted by a restart is started again within five minutes,
once; if that one is interrupted too, the schedule waits for its next
interval.

A check on a large map can take minutes of processor time. Every 24 hours
suits most networks; choose a shorter interval only when you need to hear of
a lost backup sooner.

### Alerts when a backup is lost

After each run Plexus compares the list with the one before:

| What the run finds | What happens |
|---|---|
| A single point seen for the first time | Nothing. It is a known single point: Plexus never saw it with a backup. It is in the list. |
| Something that was redundant is a single point now | One alert, **A backup was lost**, a warning: "Link Core 01 Te1/1 to Dist 01 Te1/1 no longer has a backup. Its loss alone would take down or cut off: 2 saved paths." |
| It is still a single point at the next run | Nothing more. The alert stays open. |
| It is redundant again | The alert resolves, with a recovery notice to the channels. |

The alert is on the device when the single point is an inventory device,
and has no device otherwise (a link, a circuit). It follows alert
suppressions for the metric `single_point` and reaches the
[notification channels](alert-notification-channels.md) like any alert.
Its type and metric are both `single_point`.

The alert means "the safety net is gone", not "something is down". The thing
it names still works. Look for what went down beside it.

Manual runs alert too, with one exception: a run started by an account
without `monitoring` or without `circuits` checks less, so it is shown but
neither raises nor resolves an alert.

### Accepting a known single point

Some single points are meant to be: a branch with one uplink, a second
circuit that is on order. Accept one with a reason:

```
POST /api/topology/failure/single-points/accepted
{"kind": "link", "id": "<the id of its row>", "reason": "Second fibre due in March"}
```

- `kind` and `id` are those of its row in the list. Only something the
  newest check holds as a single point can be accepted; anything else
  answers 404.
- A reason is required, up to 500 characters.
- Its open alert is closed with no notice, and no alert is raised for it
  while it stays a single point.
- The list still shows it, with who accepted it, when and why (`watch.accepted`).
- **The acceptance ends by itself when the check finds it has a backup
  again.** If that backup is lost later, the alert comes again.
- `DELETE /api/topology/failure/single-points/accepted?kind=link&id=<id>`
  takes the acceptance back. If it had lost a backup, its alert is raised
  again at the next run.

Accepting and taking back are in the audit log (`topology`,
`single_points.accepted`, `single_points.acceptance_removed`).

### Runs with missing data

A check that could not read everything must not raise a false alert, and
must not close a real one. These rules hold:

| Case | What Plexus does |
|---|---|
| The run failed or was interrupted | Nothing is compared. Alerts stay as they are. |
| An element came out **undecided** or **not checked** | It keeps the state of the run before: no alert for it, and its open alert is not resolved. |
| The run was cancelled or met its time limit | A loss it did show for certain still alerts. Nothing is resolved: only a run that ended by itself can show a backup is back. |
| A service is already down, its current state is unknown, or it would be down if a member with no reading were down | The check cannot confirm a backup for a device, link or circuit that service depends on. Its alert and acceptance stay in place. Other services can still show a loss. |
| A saved path does not work now or could not be traced | The trace may stop before it reaches the devices and links the path normally uses. The alert check records no new backups and confirms no recoveries anywhere on the map in that run, even for elements counted as redundant in the list. |
| An element is no longer in the list (a device removed, a link that is down or no longer reported) | It keeps its state and its alert. After 7 days without it, it is forgotten and its alert is closed with no notice. |
| Something was a single point for the first time in the same run in which other links, devices or circuits dropped off the map | The loss is held for one run. A collection that failed once takes links off the map and makes what is left look alone. If the next run shows the same, the alert is raised then; if the links are back, nothing was lost. |
| The run was started by an account without `monitoring` or `circuits` | Not compared at all. |

When the service or path works again, Plexus compares against the last
state it could confirm. The outage alone does not end an acceptance or
trigger a new alert on recovery.

Holding a loss for confirmation delays a real alert by one run when the backup link
disappears from the map instead of being reported down. With a 24 hour
schedule that is a day. Start a check by hand to confirm sooner.

## Who can do what

| Action | Needs |
|---|---|
| Simulate a failure, read the single points list and the schedule | `topology` |
| Start or cancel a check, accept a single point, take an acceptance back | `topology.write` (cancel: the user who started the run, or an administrator) |
| Change the schedule | An administrator |
| See service names in the list | `monitoring` |
| See circuits in the list, accept a circuit | `circuits` |

An account limited to some inventory groups can simulate a failure over the
part of the map it can read. It has no single points list, cannot start a
check and cannot accept: the check reads the whole map.

## API

```
GET    /api/topology/path/failure                        one flow with up to four failures
GET    /api/topology/failure/impact                      what a failure affects
GET    /api/topology/failure/single-points               the run in progress, the newest list, the schedule
POST   /api/topology/failure/single-points               start a check (202; 409 while one runs)
POST   /api/topology/failure/single-points/cancel        ask the running check to stop
PUT    /api/topology/failure/single-points/schedule      {"enabled": bool, "interval_hours": 1-168}
POST   /api/topology/failure/single-points/accepted      {"kind", "id", "reason"}
DELETE /api/topology/failure/single-points/accepted      ?kind=&id=
```

In the answer of the `GET`, each row of `report.single_points` has `watch`:
`lost_backup` (it was redundant in an earlier run), `since`, `alerted` (its
alert is open) and `accepted` (`reason`, `by`, `at`; `null` when nobody
accepted it). `schedule` holds `enabled` and `interval_hours`. See the
[API reference](api-reference.md) for the conventions all routes share.

## Limits

- **A simulation, not a test.** The answer is the steady state after the
  network has settled. How long failover takes, what is dropped meanwhile
  and whether open connections survive are not predicted.
- **Capacity is not judged.** A path that survives may not carry the load.
- **Only what is collected.** A protocol with no collected data, a device
  with no route table or configuration backup, and a neighbor that is not
  on the map give *undecided*, with what to collect. EIGRP and IS-IS routes
  that are cut are always undecided. Tunnels are not followed through what
  carries them yet.
- **Data has an age.** Every result says when the oldest data it rests on
  was collected. A change on the network since then is not in it.
- **IPv4 flows only.** A saved path that asks about an application, a user
  or an IPv6 address is not simulated; the list says so once.
- **One failure at a time in the single points check.** Two things that are
  each redundant can still fail together. Use **Simulate failure** with up
  to four picks for that.
- **A link in a port channel that falls under its minimum number of links**
  can be missed as a single point for the devices behind it; the saved
  paths over it are still simulated in full.
- **"Cut off" is about the map.** A device counts as cut off when no link of
  the map joins it to the larger part any longer. Where Plexus itself
  stands is not on the map, so this is not "Plexus cannot reach it".
- **A single point is only as known as the saved paths and services.** With
  no saved paths and no services, the check only finds what would cut
  devices off the map.
- **Alerts need two runs.** The first run after an upgrade, or after a new
  device joins the map, only records what is there. A backup lost before
  Plexus ever saw it raises no alert; it is listed as a known single point.
- **The check takes up to 10 minutes** and is then incomplete: what it did
  not reach is not checked, and nothing is resolved from that run. The
  newest 20 runs are kept.
- **No screen for the single points list yet.** The list, the schedule and
  the acceptances are served by the API.
- **Not in the HTML export**, over MCP or over GraphQL.
