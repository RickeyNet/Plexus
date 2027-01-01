# SLA Monitoring - Usage Guide

Plexus reports uptime, latency, jitter and packet loss for every inventory device
it polls (**Monitoring > Availability & SLA > SLA**, path
`/monitoring/availability/sla`; the old `/monitoring/sla` still opens it)
and checks them against SLA targets you
define. This page explains where the numbers come from, how long they are kept,
and how targets are evaluated and alerted on.

## Where the numbers come from

Every monitoring poll (SNMP/SSH plus ICMP) stores one row in
`monitoring_polls` with the poll status, the response time and the packet
loss, and each change of the device's state (up after a good poll, down
after a failed one) is stored as an availability transition. For a host
over a period:

| Metric | Computed as |
|---|---|
| Uptime % | time up / (time up + time down) x 100, from the state changes |
| Unknown | time with no known state, left out of the uptime |
| Maintenance | time inside a maintenance window set to leave SLA, left out of the uptime (`maintenance_seconds`) |
| Latency | mean response time of the polls that measured one |
| Jitter | population standard deviation of those response times (their spread across the polls of the period, not packet-to-packet jitter) |
| Packet loss % | mean packet loss of the polls that measured it |

**Uptime is time.** A device is up from a good poll until the poll that
fails, and down from that poll until the next good one, so the uptime is
the share of the period it was up, however often it was polled: a manual
poll adds no weight, and a changed poll interval does not re-weight the
window. This is the figure **Availability & SLA > Devices** shows for the
same device and period, and the one SLA targets are evaluated against. A
period that opens in an outage counts as down from its start.

**Unknown time** is time Plexus had no state for the device: before its
first poll, and time it was not polled (once it is flagged **Not polled**,
from one poll interval after its last poll until its next poll; see
[A poll that did not happen](monitoring.md#a-poll-that-did-not-happen)). It
is shown in the **Unknown** column of the SLA and Devices tables and left
out of the uptime: a device known for half the window and up all that
time reads 100%. A device with no known state in the window has no uptime
(`-`), and an uptime target on it is `no_data`.

**Maintenance time** is the open time of a
[maintenance window](maintenance-windows.md#silencing-alerts-and-leaving-sla)
with **Leave this time out of SLA and availability** set, for the devices
of its groups. It is left out of the uptime as unknown time is, whatever
state the device was in, so planned work does not count against a target;
the outage itself is still listed. The API answers carry it as
`maintenance_seconds` (SLA host values, the per-day uptime, the
Availability summary rows and the availability report).

A poll that timed out, failed with an error or was skipped by the failure
backoff is stored as a failed poll, so a device that hangs or stops
answering is down from that poll on.

MTTR (alert to the time its condition cleared; for an alert nothing clears,
to the acknowledgement that closed it), MTTA (alert to an operator's
acknowledgement; an automatic resolve is not one) and MTTD (first failed poll
to alert) come from the monitoring alerts of the period. An acknowledged alert
whose condition is still going on counts for MTTA but not yet for MTTR. The
host detail shows the same MTTR and MTTA for one device.

## Rollups and long windows

Raw polls are deleted after the monitoring **retention** (`retention_days`,
default 30 days). So that the SLA view can still report 90 or 365 days, a
background job rolls the polls up into `sla_metrics`:

- **Hourly**: one row per host, metric (`uptime`, `latency`, `jitter`,
  `packet_loss`) and completed hour.
- **Daily**: one row per host, metric and completed UTC day, built from the
  hourly rows.

Each row stores the value plus the sample count, the sum and (for latency and
jitter) the sum of squares, so any window is recombined exactly: a 365-day
jitter is the standard deviation of every sample in the year, not an average
of daily jitters. A window is read from the daily rows for the whole days, the
hourly rows for the hours since the last daily rollup, and the raw polls for
the part not rolled up yet. The job never writes a period twice, and its first
run after an upgrade rolls up every poll still retained.

The job runs every `sla_rollup_interval_seconds` (default 3600, minimum 300)
while monitoring is enabled, first about two minutes after startup. Rollups and
the SLA status history are kept `sla_retention_days` (default 400, from 30 to
3650); the cleanup runs with the monitoring retention cleanup. Both settings
are keys of the monitoring configuration (`PUT /api/admin/monitoring`).

## SLA targets

Define targets under **Monitoring, Configure, SLA Targets**:

| Field | Meaning |
|---|---|
| Metric | `uptime`, `latency`, `jitter` or `packet_loss` |
| Target | the value the SLA promises |
| Warning | the threshold between *warning* and *breach* |
| Window (days) | the period the target is measured over, 1 to 365 (default 30) |
| Scope | **Device** (one device), **Group** (its devices and the devices of all of its sub-groups), **Global (all devices)** or **Integration** (see [Targets on integrations](#targets-on-integrations)) |

Uptime is higher-is-better; latency, jitter and packet loss are
lower-is-better:

| Status | Uptime | Latency, jitter, packet loss |
|---|---|---|
| Met | value >= Target | value <= Target |
| Warning | Warning <= value < Target | Target < value <= Warning |
| Breach | value < Warning | value > Warning |
| No data | no poll in the window | no measured sample in the window |

## Evaluation and alerts

After every rollup pass the server evaluates every enabled target for every
host it applies to, over the target's own window ending now, and stores:

- the latest status per target and host (`sla_target_status`), with the
  value, sample count, window and the time the status started, and
- one history row each time a status changes (`sla_target_status_history`).

A **warning** opens a monitoring alert of severity `warning`, a **breach** one
of severity `critical`, with alert type `sla_breach`, metric `sla_<metric>`
(`sla_uptime`, ...) and a message naming the target, the value, the target and
warning thresholds and the window. The alerts appear on the **Alerts** tab and
go to the notification channels like any other monitoring alert. While the
alert is unacknowledged, later passes only bump its occurrence count (no new
notification); a warning that turns into a breach escalates the open alert to
critical and sends its
[escalation notice](alert-notification-channels.md#routing). A host's alert resolves (`auto-resolved (target met)`) at the
first pass that finds its target met again; no data resolves nothing.
An alert an operator acknowledged is held while the target stays missed:
later passes count on that alert (it stays acknowledged, no new alert, no
notification) until the target is met, and the next warn or breach after that
opens a new alert. An active alert suppression for the host, its group or globally, with
metric empty or `sla_<metric>`, silences the alert; the status is still
recorded.

An administrator can run a pass at once with **Evaluate Now** on the SLA
Targets tab (`POST /api/sla/evaluate`), for example after adding a target.

**Availability & SLA > SLA** shows a compliance strip (devices per worst target status) and a
status badge per device. A missed target says by how much under the badge, against which target
and window: "Uptime 99.120% is 0.780% below the target 99.900% of Core uptime over 30 days
(warning; breach below 99.000%)". A device's name opens its device page; its row opens its SLA
detail (`/monitoring/availability/sla?host=<id>`, a link of its own, also from the device page's
**SLA target** reason): each target's value, status and the same line when missed, a link to the
outages over the window of a missed uptime target (**Availability & SLA > Devices**, that device
open), the recent status changes and the daily uptime, latency, jitter and loss charts (the former
**Trends** view). The period is kept in the address (`?days=`).

**Export CSV** in the toolbar downloads `sla.csv` with the devices the list shows for the
period chosen, narrowed by the device search when one is typed: name, address, the period in days,
uptime, time with no known state and down time in seconds, average latency, jitter, average packet
loss and the worst target status (`Met`, `At risk`, `Missed`, `No data`, or `No targets`)
(`GET /api/sla/summary/export`). Only devices you may read; with none matching it holds only the
column names. Text a spreadsheet could read as a formula is prefixed with an apostrophe.

An integration entity's targets show the same way in its entity view under
**Availability & SLA > Integrations** (see [Availability](monitoring.md#availability)).

## Targets on integrations

A target can also apply to what integrations collect (the devices, uplinks
and tunnels of **Monitoring > Availability & SLA > Integrations**) instead
of inventory devices: give it a `provider` (`opnsense`, `meraki`, `cato`,
...) and optionally `org_ref` (one source), `entity_type` (`uplink`,
`tunnel`, `device`...) and `entity_id` (one of them). In the target form,
choose the scope **Integration**, then the integration and what it applies
to (everything it tracks, or one type); the list of targets shows it as,
for example, `Integration: Cato, everything it tracks`. Narrowing to one
source or one item is done through the API. It is evaluated in the same
pass, with the same metrics and the same met / warn / breach rule:

- `uptime`: its time-weighted uptime over the window, as the
  availability page computes it (degraded counts as available, unknown time
  is left out). [Cisco ACI](cisco-aci.md#availability-and-sla) supports
  uptime only, for controllers, leaves, spines, fabric links, external
  ports, tunnels and routing neighbors. Health scores use metric rules;
- `latency`, `jitter`, `packet_loss`: the mean of what the vendor reported
  for it in the window. Only some report them:
  - **OPNsense gateways**: dpinger RTT, RTT deviation as jitter, and loss
    (a gateway with 100 % loss reports loss only), one sample per
    collection;
  - **Meraki uplinks**: loss and latency, one sample per uplink and
    five-minute window (the mean of the window's points over every
    destination the MX probes), read at each collection for the windows
    since the newest stored sample. Meraki reports no jitter, so a jitter
    target is *no data* for them (Plexus does not derive one);
  - **Cato WAN links**: RTT as latency, jitter and loss, one sample per
    Socket link and five-minute bucket of `accountMetrics`, read the same
    way; jitter and loss are the worse of Cato's upstream and downstream
    values. An IPsec site's tunnel gets them only if Cato reports an RTT
    for it (not known; its traffic is stored either way);
  - **[Cisco Catalyst SD-WAN tunnels](cisco-sdwan.md#availability-and-sla)**:
    latency, jitter and packet loss for each direction, from the last hour
    of application-aware routing statistics;
  - **Meraki AutoVPN tunnels**: loss, latency and jitter, one sample per
    tunnel and 20-minute window of `appliance/vpn/stats` (the worst of its
    uplink pairs), read the same way.

  Everything else is *no data* for these metrics: AWS VPN and Direct
  Connect connections and Azure gateway connections and ExpressRoute
  circuits report traffic only (their vendors publish no latency, jitter or
  loss for them; a synthetic probe across the tunnel, see
  [Service monitoring](service-monitoring.md), measures one), and FMC,
  Panorama, Appgate and GCP report none. For [F5 BIG-IP](f5-big-ip.md#availability-and-sla)
  choose **Uptime %**. Its service traffic and connection counts do not
  measure latency, jitter or loss. See
  [Meraki](meraki-topology.md#uplink-loss-and-latency),
  [Meraki AutoVPN](meraki-topology.md#autovpn-loss-latency-jitter-and-traffic) and
  [Cato](cato-topology.md#wan-link-rtt-jitter-and-loss) for what is read.

Each collection stores one raw sample per item that reported a value
(`topology_entity_metrics`, kept for `retention_days`; for a Meraki uplink
or AutoVPN tunnel, a Cisco Catalyst SD-WAN tunnel, a Cato link, an AWS VPN or Direct Connect connection or
an Azure gateway connection or circuit one per bucket of the vendor's
history, at the bucket's end time, each bucket once) and adds it to that
item's row of the day (`topology_entity_metric_daily`: count, sum, sum of
squares, min, max; kept for `sla_retention_days`, default 400), so a window
longer than the raw retention is read from the daily rows (whole UTC days;
the partial first day comes from the raw samples while they are kept).

What a source measures of an entity besides a network path (the CPU,
memory, storage, disk latency and traffic of a
[vSphere source](virtualization.md#usage-history-and-alerts-of-a-vsphere-source),
the CPU and memory of
[Hyper-V servers and their machines](virtualization.md#usage-history-and-alerts-of-hyper-v-servers))
is kept the same way in tables of its own (`topology_entity_values`,
`topology_entity_value_daily`). No SLA target is evaluated on these values;
alert rules can use them.

Results go to `topology_sla_target_status` and its history. A status that
gets worse (to warning, or to breach) raises an `sla_breach` alert once, on
its inventory device when it has one, else as an alert with no device about
the entity (listed on the Alerts tab as "Integration <entity>", a link to its
detail on **Availability & SLA > Integrations**; users limited to inventory
groups do not see it); it is not raised again while the status stays the
same, and a warning that turns into a breach is escalated to critical (one
escalation notice). Its alert resolves (`auto-resolved (target met)`) at the
first pass that finds the target met again, as a host's, and the channels
get a recovery notice; no data resolves nothing.
What is muted (see [Muting](meraki-topology.md#muting)) is evaluated
and recorded but raises nothing. What a
[not monitored rule](meraki-topology.md#not-monitored-rules) matches is left
out of the compliance list and the status history and raises nothing; removing the rule raises no
alert for a target that was already missed. Host alert suppressions do not
apply to these targets.

The SLA Targets form does not offer this scope yet; create such targets
through the API (`POST /api/sla/targets` with `provider`).

## Service SLAs

A service (a named set of hosts, interfaces and synthetic probes) carries an
SLA of its own: an uptime target from its time-weighted status history and
a latency target from the checks of its probes, each with a warning level,
over its own window. It is evaluated with the same met / warn / breach rule
at most every 15 minutes and raises `sla_uptime` / `sla_latency` alerts
(type `sla_breach`, about the service, listed on the Alerts tab) that
resolve with a recovery notice when the target is met again. See
[Service Monitoring](service-monitoring.md#sla).

## API

| Method and path | Purpose |
|---|---|
| `GET /api/sla/summary?days=&group_id=` | Per-host and average uptime (per host also `down_seconds` and `unknown_seconds`; the average is over the hosts with a known uptime), latency, jitter, packet loss over `days` (1-365), MTTR/MTTA/MTTD (`mttr_minutes`, `mtta_minutes`, `mttd_minutes`), plus `compliance` (`met`, `warn`, `breach`, `no_data`, `hosts`, `evaluated_at`) and each host's `sla_status` |
| `GET /api/sla/host/{id}?days=` | One point per day for a host (each day's time-weighted uptime and `unknown_seconds`) |
| `GET /api/sla/targets`, `POST`, `PUT /{id}`, `DELETE /{id}` | Target CRUD; `window_days` 1-365, `metric` one of the four above (HTTP 400 otherwise) |
| `GET /api/sla/compliance?group_id=&host_id=&target_id=` | Latest status of every (target, host); `group_id` includes sub-groups |
| `GET /api/sla/compliance/history?target_id=&host_id=&limit=` | Status changes, newest first (`limit` 1-1000, default 100) |
| `POST /api/sla/evaluate` | Admin: roll up and evaluate now; returns the rollup and evaluation counts (`topology_evaluation` for the targets of integration entities) |
| `GET /api/sla/compliance?scope=topology&provider=&org_ref=&entity_type=&entity_id=&target_id=` | Latest status of every (target, integration entity) |
| `GET /api/sla/compliance/history?scope=topology&target_id=&provider=&org_ref=&entity_id=&limit=` | Their status changes |
| `GET /api/availability/topology/metrics?provider=&org_ref=&entity_type=&entity_id=&days=` | Latency / jitter / loss and traffic (`in_bps` / `out_bps`) history of one integration entity: raw samples, daily rollups, window means |
