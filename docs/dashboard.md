# Dashboard

The Dashboard is the home page of Plexus. It shows the health of the polled
devices, what needs attention now, the state of the connected integration
sources, backups, recent events and open alerts on one page. You can also
build your own dashboards with metric charts.

## Where it is and what you need

- Open **Dashboard** at the top of the sidebar (the address `/`).
- You need the `dashboard` feature. Some panels read other features and are
  left out without them: integration sources need `topology`, the
  integration counts and problems need `monitoring`, **Top Talkers** needs
  `traffic-analysis`, **Backup Status** needs `config-backups`, and the
  access points that need a location (a **Needs attention** row) need
  `floor-plan`.
- Most panels show data only after devices are polled. Polling is on by
  default on a new install. Devices in **From topology source** mode, including
  new BIG-IP, [Cisco ACI](cisco-aci.md) and Cisco Catalyst SD-WAN imports,
  get their status from collection. Polling modes use
  ping without a credential. SNMP adds CPU, memory and interfaces.
  SSH, with a service credential, adds VPN tunnels and routes. See
  [Monitoring](monitoring.md) for how polling is set up.

The time range bar at the top right of the page has the presets **1h**,
**6h**, **24h**, **7d**, **30d**, **90d** and **365d**, and **Custom** for a
first and last date (whole days in your browser's time, up to today). The
same range is used by custom dashboards, the device detail page and Network
Tools, Traffic Analysis.

The range is part of the page address (`?range=90d`, or
`?range=2026-10-01..2026-10-31`), so a reload, a copied link and the
browser's Back button show the same range. An address with no range, or one
that is not valid, keeps the range you were looking at. The default is 6h and
your last preset is remembered in your browser; custom dates are not. The
time filters on **Monitoring > Events** and **Capacity** are separate and do
not change this range.

With custom dates, the metric and interface charts, QoS class history, custom
dashboard panels and **Events** show those dates. How much detail there is
depends on how old the first date is: samples for 48 hours, hourly values for
30 days, daily values before that (interface charts: the detail samples for
30 days, hourly to 90 days, daily before that). Panels and views that always
end now (health, busiest and error interfaces, flows, error counts) show the
shortest range that reaches back to the first date, or their longest, and say
which. On a device's **Interfaces** tab, **In**, **Out**, **Util** and **Top
Interfaces by Utilization** are the newest samples, except with 90d, 365d or
dates in the past: there they are each interface's last average in the range,
and a line above them says so.

On a device's **Overview** and **Interfaces** tabs the bar also has **Compare
with previous**. It draws the period just before the range, of the same
length, as dashed lines on the same time axis (the line under a chart gives
that period's dates): CPU, memory, response time, packet loss, UPS, IP SLA
and sensor charts, interface traffic (on the tab and in an interface's
detail) and QoS class history. A chart with nothing stored for that period,
or for one line of it, draws no dashed line and, when there is none at all,
says so. Older periods have less detail, as above. Not compared: **Health
over the last ...**, the normal range band, the utilization bars and tables,
error and discard counts, and flows. It is part of the page address
(`?compare=previous`) and is not remembered in your browser; turning it on or
off does not add a step to **Back**.

**Download as PNG.** A line chart that has data shows a **PNG** button in its
top right corner. It saves the chart as it is drawn now, on the page's
background colour and at twice the screen size, as `<name>.png`. If the image
cannot be made, hovering the button says so and a click tries again.

**Download as CSV.** Next to **PNG**, a **CSV** button saves the series the
chart shows as `<name>.csv`: a `Time (UTC)` column in ISO 8601 form (earliest
first), then one column per series. A time one series has and another lacks
leaves that cell blank, not 0. Two series with the same name get `(2)`, `(3)`
after it. With **Compare with previous** on, the previous period's columns are headed "<name> (previous) - time moved forward": their times are the original ones moved forward by the length of the range so they line up with the current period, not when the samples were taken. The file opens in a spreadsheet as UTF-8, and a series name that
starts with `=`, `+`, `-` or `@` is saved with a leading apostrophe.

**Statistics.** A **Stats** button next to **CSV** opens a table over the bottom of the chart with the minimum, average, maximum and 95th percentile (nearest rank) of each series, in the chart's own units. Samples that are not numbers are skipped; a series with no samples shows "No data". Click **Stats** again to hide it.

**Drag zoom.** Drag across a line chart to zoom the time axis to that stretch. **Reset zoom** (top right, shown while zoomed) goes back to the time range the page selected; the page's range, its URL and the other charts are not changed, and a refresh of the data keeps the zoom. A drag shorter than a second is ignored.

**Alert marks.** The line charts on a device's Overview and Interfaces tabs and on an interface's page draw a dashed line at the time each alert of that device was raised and, once it has cleared, at the time it cleared, inside the plotted time range (the page's range, custom dates included), labelled "Raised" or "Cleared" with the alert's metric and severity. The marks refresh each minute. Alerts of other devices are not marked, and a mark before the first or after the last plotted sample is left out. **Config change marks and deployment marks.** The same charts also mark, inside the plotted range, each config change detected on that device (a line at the time Config Drift found it, labelled with the lines added and removed) and each deployment that targeted that device, including one aimed at the device's whole group (a line at the time it started, labelled with its name and status). Other devices' changes and deployments are not marked, and a user without Config Drift or Deployments access sees no marks of that kind.

## The panels, top to bottom

In the new interface, on a screen wider than 900 pixels, some panels sit side by side in pairs: **Site Health** beside **Device Type Health**, **Availability** beside **Average Response Time**, **Busiest Interfaces** beside **Top Talkers**, and **Backup Status** beside **Recent Events**. When one panel of a pair is not shown, the other takes the whole width. On a phone every panel takes the full width, one under another.

| Panel | What it shows | Data source |
|---|---|---|
| **Needs attention** / **All clear** | Every current problem, critical first. Each row counts what is wrong (the count opens the panel or page with the list), names the first few affected things, each a link to its own detail (a device to its device page, an interface to its detail on the device page, an alert to its alert page, a site, uplink or tunnel to its view under **Availability & SLA > Integrations**), and says on one line why the first is listed: the device's worst reason (what was measured, against what, since when, what raised it), "Last poll failed", "CPU 97% (critical from 90%)", the backup error, what the integration reports and since when. For devices that are down it names the cause first, with the number of devices behind it. Its device, interface and integration rows are repeated as **Right now** on **Monitoring > Alerts** | Device polls, open alerts, latest backups, topology sources, integration availability, AP Planner access points |
| **Active Alerts** | The newest 20 open monitoring alerts: the device opens its device page and the message its alert detail page, with **Acknowledge** for users who may change monitoring, and **View all N in Monitoring → Alerts** when there are more (N counts every unacknowledged alert), then up to 20 sites, devices, uplinks or tunnels down or degraded on integrations, each opening its view under **Monitoring > Availability & SLA > Integrations** (state, why, history, alerts) | Unacknowledged alerts, integration availability |
| **Get started with Plexus** | A setup checklist, until every step it shows is done | Sources, hosts, the polling setting, devices with SNMP data, SNMP profiles, the service credential, backup policies, notification channels |
| **Integrations** | One card per connected source, including [F5 BIG-IP](f5-big-ip.md). Disabled and demo sources are excluded. | Topology sources and their availability counts |
| **Checks** | One tile per kind of check you have: services down or degraded, probes down, path tests failing (unreached or error), devices breaching their SLA, and devices with open software advisories (with how many are critical or high). Each count opens its page | Service, probe and path test states, SLA evaluations, software advisory alerts |
| **Network Health** | **Healthy now**: the percentage of polled devices whose stored health is healthy (not warning, critical, unreachable or down), with how many of how many. The line shows, over the selected time range in 30 equal stretches, the share of device time that was healthy. Devices with no stored health history yet are counted apart, and time before the first stored change is left off the line rather than drawn as 0%. Only the devices you may read are counted. Needs Monitoring access | [Stored health history](monitoring.md#health-reasons) |
| **Site Health** | One row per site, worst first, with devices that have no site together as **No site**: **Healthy now** (percentage of the devices with stored health), the share of device time that was healthy over the selected time range as a small trend line, and **Flagged devices**, the number that are warning, critical, unreachable or down now. The number opens those devices, worst first, each with its state and why it took that state (the reason stored when it changed; the device page has the current reasons). Only the devices you may read are counted and listed. Needs Monitoring access | [Stored health history](monitoring.md#health-reasons) |
| **Device Type Health** | As **Site Health**, one row per device type (the device's **Device type** in Inventory, such as Cisco IOS or Fortinet FortiOS), worst first. A type with nothing flagged shows 0 and has no list to open. Only the devices you may read are counted and listed. Needs Monitoring access | [Stored health history](monitoring.md#health-reasons) |
| **Overall Health** | A donut of polled devices per health bucket. Under it, a line counts the devices that answer ping only | Latest poll of each device |
| **Group Health** | One tile per inventory group with polled devices | Latest poll of each device |
| **Availability** | The average uptime of the inventory devices over the last 24 hours and the last 7 days, the number of outages in those 7 days, and the devices that are down now. When none is down: the 5 devices with the least uptime in the last 7 days | Availability history (from the poll results), latest poll of each device |
| **Top CPU**, **Top Memory** | The 5 devices with the highest CPU and the highest memory use at their last poll. Each row has a bar, the percentage, and a **Warning** or **Critical** badge that names the [device health](#device-health) level crossed (**Critical from 90%**); the device opens its device page | Latest SNMP poll of each device |
| **Top Interface Errors** | The 5 interfaces with the highest average error rate (in plus out errors per second; discards are not counted) in the selected time range, up to 24 hours. Each row shows in and out; hover the total for the peak | Interface error counters from SNMP polls |
| **Average Response Time** | The mean response time of all polled devices, with **Avg** and **Peak** | Metric `response_time_ms` |
| **Busiest Interfaces** | The 5 interfaces with the highest peak bandwidth, one line each (in + out); under the chart each device links to its device page and each port to its interface detail. Shown once a polled device has SNMP data | Interface counters from SNMP polls |
| **Top Talkers** | The 10 IP addresses with the most bytes, by **Source** or **Destination**. With the [optional ASN database](../deploy/DEPLOYMENT.md#netflow-network-labels-optional), public IPs can show their network operator; hover for the full label and ASN. | NetFlow / sFlow collector |
| **Devices** | Every polled device, filtered by health bucket and group, as **Tiles** (worst first, coloured by health; the first 500 show) or as a **Table** (status, name, address, group, model, CPU, memory, interfaces, response, uptime, last poll; the first 200 rows show). Click a column header to sort, again to reverse. A tile or a device name opens the device detail page; a device that is not healthy says why under its name in the table (and in a tile's tooltip). **Show more** adds the rest. The view you pick is remembered in your browser | Latest poll of each device |
| **Backup Status** | Hosts per backup state and a list of problem hosts, each a link to its device page | Configuration backups |
| **Recent Events** | Up to 50 deployments, configuration changes and alerts, filtered by **Deploy**, **Config** or **Alert**; an event about an inventory device links it to its device page | Event annotations |
| Stat rings | **Total Devices**, **Playbooks**, **Total Jobs**, and **Sources Healthy** (or **Up on Integrations** when there are no sources) | Inventory, jobs, topology sources |
| **Not set up yet** | The panels left out because what they need is not set up, with a link to set it up | Setup state |

A panel whose prerequisite is missing is not drawn. It is listed on the
**Not set up yet** card instead:

| Panels | Need |
|---|---|
| Network Health, Site Health, Device Type Health, Overall Health, Group Health, Availability, Average Response Time, Busiest Interfaces, Devices | Inventory devices, with polling switched on. The first poll runs within one poll interval (5 minutes by default) |
| Busiest Interfaces, when devices are polled but none has SNMP data | An SNMP profile assigned to an inventory group |
| Top Talkers | The NetFlow / sFlow collector switched on |
| Backup Status | A configuration backup policy |

Three panels are not listed on that card. They appear when their data
exists:

- **Top CPU** and **Top Memory**: a device whose poll read CPU or memory
  over SNMP.
- **Top Interface Errors**: a device with SNMP data.
- A tile of **Checks**: a service, a synthetic probe or a path test
  created; an SLA target evaluated for a host; a device with a software
  version on record.

The button on each row goes where it is set up. For polling, that is the
polling settings when polling is off, else **Discover devices** when the
inventory is empty. With polling on and devices in the inventory there is no
button: the first poll is on its way. For SNMP, it is **Create an SNMP
profile** when there is none, else **Assign a profile to a group**. A user
who cannot set it up is told to ask an administrator.

A panel that is set up but has no data in the selected range says so and
offers a button for the next longer range.

## Using the page

1. **Work through the setup guide.** The **Get started with Plexus** card
   lists up to eight steps: **Connect a source**, **Collect from it**, **Add
   or discover devices**, **Turn on polling**, **Poll devices with SNMP**,
   **Set a service credential**, **Create a backup policy** and **Add a
   notification channel**. Each step has a button that opens the page where
   it is done. **Turn on polling** switches polling on in place, without
   leaving the page. **Poll devices with SNMP** is done once a polled device
   has SNMP data. **Set a service credential** opens **Settings >
   Authentication**. Steps you cannot do (most are admin-only) are not
   shown. **Hide guide** hides the card; **Setup guide** in the page header
   brings it back.
2. **Triage from Needs attention.** Click a device, alert or integration
   item a row names to open its detail, or the count to open the list. The
   tooltip of a row lists every affected item with why it is listed.
3. **Open or acknowledge an alert.** In **Active Alerts**, click an
   alert's message to open its detail page, or its device for the device
   page. **Acknowledge** takes
   the alert off the list at once. It stays in **Monitoring > Alerts**
   under **Acknowledged**. See [Monitoring](monitoring.md).
4. **Follow the counts.** Every count is a link to exactly what it counted:
   a donut slice or a group tile opens **Devices** with that filter
   selected, a backup count lists those devices,
   and an integration count opens **Monitoring > Availability & SLA >
   Integrations** filtered to its source, type and state.
5. **Mute what an integration reports.** In **Active Alerts**, **Mute** on a
   down or degraded site, device, uplink or tunnel opens the mute dialog. See
   [Muting](meraki-topology.md#muting).
6. **Connect a source.** Administrators can use **Add source** in the
   header to connect a source such as Meraki, Cato, F5 BIG-IP or a cloud account.

## What the results mean

### Device health

Every panel uses the same health rules, applied to the latest poll of each
device:

| Health | Rule | Colour |
|---|---|---|
| Down | The last poll failed | Red |
| Critical | CPU 90% or more, memory 95% or more, or packet loss 50% or more | Red |
| Warning | CPU 75% or more, memory 80% or more, packet loss 10% or more, or any interface down (with the interface alert scope **Critical interfaces only**: any critical interface down; with **Links between network devices**: any such link down) | Amber |
| Healthy | CPU or memory reported, and none of the above | Green |
| Reachable | The last poll is ok and the device answered the ping, but there is no CPU or memory value, and none of the above | Blue |
| Unknown | No CPU or memory value, and no answer to the ping | Grey |

The donut, the group tiles and the filters merge Critical and Down into one
bucket, **Critical / Down**. Reachable is not a problem: it is not listed in
**Needs attention**.

### Ping only

When devices answer the ping and have no SNMP data (Reachable, with no
interface counts), a line under **Overall Health** says so: "3 devices
answer ping only. Assign an SNMP profile to their group for CPU, memory and
interfaces." For an administrator with the `inventory` feature, the second
sentence links to the SNMP profiles in **Inventory**. A device that does not
answer the ping is not counted.

### Down now (Availability panel)

The list holds every device whose last poll failed, the devices the
**Overall Health** donut counts as down. It shows 8; a link under it opens
the **Devices** panel with the rest. A device name opens its detail page.

| Badge | Meaning |
|---|---|
| **Down** | Plexus reports the host down, and it is the cause of its outage. The row says for how long, and how many listed devices are unreachable behind it |
| **No answer** | The last poll failed, and the host is not reported down yet. A host is reported down after the number of failed polls in a row set by **Host down after (polls)** in **Settings > Monitoring** (2 by default) |
| **Unreachable** | Plexus reports the host down behind another down host, which the row names. A user limited to selected inventory groups sees the name only when that host is in one of their groups |

Root causes come first, then failed polls, then the devices behind a root
cause; within each, the newest outage first. Which host is the cause comes
from the layer 2 links Plexus discovered; see
[Monitoring](monitoring.md#host-down-and-unreachable-hosts).

The uptime figures are the ones **Monitoring > Availability & SLA >
Devices** shows as **Avg Uptime** for 1 day and 7 days. They need no SNMP:
a device that answers only the ping has an uptime. A device with no outage
on record counts as 100%.

### Needs attention rows

| Row | Severity |
|---|---|
| Devices unreachable, devices critical | Critical |
| Interfaces down | Warning |
| Critical interfaces down (replaces the row above with the interface alert scope **Critical interfaces only**) | Critical |
| Network links down (replaces it with the interface alert scope **Links between network devices**) | Warning |
| Backups failed | Critical |
| Critical alerts (severity `critical` or `error`) | Critical |
| Down on integrations | Critical |
| Degraded on integrations | Warning |
| Source collection failed | Critical |
| Source collected partially, not collected recently, with collection warnings | Warning |
| Access points that need a location, one row per site | Warning |

The **devices unreachable** row counts every device whose last poll failed.
It names a device that is the cause of an outage first, as
`dist-01 (12 devices behind it)`, and does not name the devices behind
it. A device whose cause is not on your list (it is in an inventory group
you cannot see) is named itself. See
[Down now](#down-now-availability-panel).

The **access points that need a location** rows come from the
[AP planner](ap-planner.md#aps-that-need-a-location): an AP a later import
or Sync of a Meraki network added (marked **New**), or an imported AP that
is not placed and not locked. One row per
site, as in **3** new access points at Branch North need a location
(every AP is new), **1** access point at Branch North is not placed (none
is new), or **4** access points at Branch North need a location (a mix).
The row names up to five APs with their floor, new first, and
**Open AP Planner** opens the site on the floor that holds most of them;
for a single AP it opens that AP's floor and editor. The row needs the
`floor-plan` feature and covers the floors you may read; planned APs (no
Meraki source) never show.

**All clear** shows only when something is watched (devices, sources or
what the integrations report) and nothing is wrong.

The device, interface and integration rows count what is wrong right now,
whether or not it raised an alert: many interfaces down on a device raise
one alert for the device, and an acknowledged alert leaves the alert list.
**Monitoring > Alerts** shows the same rows, from the same data, as
**Right now** above its alert list.

The interfaces down row opens
[Interfaces down](monitoring.md#interfaces-down), filtered to what it counts.
It follows **Interface down alerts** in **Settings >
Monitoring**. With **All interfaces** it counts every interface that is down
and not admin down, the unused ports of a switch included. With **Critical
interfaces only** it counts the critical interfaces that are down, and a
device whose only down interfaces are not critical is not a warning. See
[Critical interfaces](monitoring.md#critical-interfaces-and-per-interface-rules).
With **Links between network devices**, which a new install starts on, it
counts a down port only when it is critical, a port-channel or a member of
one, or its last known neighbor is a switch, router, firewall or access point.
An unplugged computer, printer or phone is not counted and does not make its
switch a warning; an uplink that is lost is, also after its CDP / LLDP entry
aged out. See
[Links between network devices](monitoring.md#interface-down-alerts-links-between-network-devices).

### Backup states

| State | Meaning |
|---|---|
| success | The last backup succeeded within 7 days |
| stale | The last successful backup is older than 7 days |
| failed | The last backup attempt failed |
| never | A polled device has no backup |

### Source health (Integrations cards and Sources Healthy)

| Badge | Meaning |
|---|---|
| OK | The last collection succeeded, is recent and has no warnings |
| Collection failed | The last collection failed |
| Partial collection | The last collection got only part of the data |
| Overdue | No collection for twice the source's interval, or 24 hours when the interval is unknown. A source with scheduled collection off is never overdue |
| Warnings | The last collection reported warnings |
| Never collected | Nothing collected yet |

Disabled sources and demo sources are not judged.

### Checks tiles

| Tile | The number | Red when | Amber when |
|---|---|---|---|
| **Services down or degraded** | Enabled services whose status is down or degraded | A service is down | A service is degraded |
| **Probes down** | Enabled synthetic probes that are down | A probe is down | |
| **Path tests failing** | Enabled path tests that did not reach the target, or ended in an error | A target was not reached | A test ended in an error |
| **Devices breaching SLA** | Devices whose worst SLA target status is breach, as on **Monitoring > Availability & SLA > SLA** | A device breaches | A device is at warning |
| **Devices with open advisories** | Tracked devices with an unresolved software advisory alert | An advisory is critical or high | Any other open advisory |

The line under each number gives the other counts, for example
`10 up, 1 degraded, 1 down, 1 disabled`. A disabled check is counted apart
and is never a problem. The SLA tile counts inventory devices only: SLA
targets on integrations are on **Monitoring > Availability & SLA >
Integrations**.

### Top 5 panels

**Top CPU** and **Top Memory** rank the devices by the value of their last
poll. A device that answers the ping only has no value and is not listed.
**Top Interface Errors** ranks by the average error rate over the range,
not by a total, so a missed poll does not change the order. An interface
with no error in the range is not listed. A name opens the device page;
the interface errors are on its **Errors** tab.

## Header search

The box at the top of every page finds devices by name, IP address or model, interfaces by name, IP addresses
(the addresses of a device's interfaces and the ARP entries its switches and routers learned) and MAC addresses
(at least two characters; a MAC address needs four hex digits, written with or without `:`, `-` or `.`),
alerts (by message, metric, type, device name or the name of what the alert is about, such as a probe or service), sites (by name, description or address) and integration entities (the devices, sites, uplinks and other entities
Meraki, Cato, OPNsense and the other integrations track, by name, site, model or id; cloud accounts by name or
account identifier; and the resources discovered in them by name, resource id or CIDR).
An alert opens its alert page. An interface opens its device's Interfaces tab, a device address opens the device, and an ARP or MAC address opens
the MAC Tracking search for it. A tracked entity opens its detail under Monitoring > Availability > Integrations. A site opens Organization > Sites, a cloud account opens Cloud Visibility >
Accounts and a cloud resource opens its Topology tab. A site shows only its region and address, never a device
count or tenant.
Press **Ctrl+K** (**Cmd+K** on a Mac), or **/** when no text field has focus, to jump into it. Type, move through
the matches with the **Up** and **Down** arrow keys, press **Enter** to open the device, or **Esc** to close the list.
Matches that start with what you typed come first; the list shows at most eight of each kind.

You see only what you may read: a user limited to some inventory groups never gets a device, interface, address
or MAC address of a device in another group. Each kind also needs its feature: Inventory for devices and device
addresses, Monitoring for interfaces and alerts, MAC Tracking for ARP and MAC addresses, Organization for sites, Monitoring for tracked
entities and Cloud Visibility for cloud accounts. A tracked entity is listed only when it is matched to a device you
may read. Sites are limited to those your access groups let you read; cloud accounts
are hidden from a user limited to some inventory groups, as on the Cloud Visibility page. An alert is listed only when you may read it: the alert of a device you may read, and an alert with no device (such as one about a service) only for a user with no inventory group limit; unresolved alerts come before resolved ones.

## Top lists

**Observe > Top Lists** (feature `dashboard`) ranks the interfaces of the devices you may read by their **average utilization percent** (the busier direction's share of the link speed, as each poll stores it) over the last 1, 6 or 24 hours. **Show** picks how many to list: 5, 10, 20, 50 or 100. The table gives the rank, device, interface, link speed and the average and peak percent; equal averages sort by device and interface. The count and period are the `count=` and `period=` values of the address, so a copied link shows the same list; a value that is not offered falls back to 10 and 6 hours. An interface with no stored utilization (no link speed, or no rate yet) is not listed. A user limited to selected inventory groups sees only interfaces of devices in those groups.

Two more tables rank **devices** with the same count and period. **Devices by packet loss** orders them by the average packet loss percent of their polls (peak beside it); a device whose average is 0%, or whose polls measured no loss at all, is not listed. **Devices by response time** orders them by the average poll response time (peak beside it), shown in milliseconds, or in seconds from 1000 ms. A poll that did not measure the value is skipped, not counted as 0, so a device never polled, or polled only without a measurement, is left out. Equal averages sort by device. Devices of other inventory groups are left out for a limited user. **Flapping interfaces** ranks interfaces by how many times they changed between up and down in the period (from the up/down changes each poll records; an interface's first sighting is not a change), with the time of the last change, and the interface name when a sample of the period carries it. **Devices with the most alerts** ranks devices by the alerts raised in the period, whatever their state now, with how many are open and how many are critical; alerts of no device (a probe or a path test) are not counted. Equal counts sort by the latest change, or by open alerts, then by device. CSV export is not on the page yet.

## Compare Metrics

**Observe > Compare Metrics** puts the metrics of several devices and interfaces
on one timeline. Choose a device and a metric (CPU, Memory, Response time,
Packet loss, or an interface's in, out or utilization) and select **Add to
chart**; select a series' name to remove it. Up to 12 series. Devices sampled
at different times share the time axis, each drawn at its own sample times.
Values in different units (percent, milliseconds, bits per second) are drawn
in separate charts, one per unit. Pointing at one chart marks the same time
(cursor and tooltip) on the others, and all charts share one time window. When
exactly two units are chosen, **Draw both units on one chart with a second
axis** puts the second unit on a right-hand axis (`axes=2` in the address;
ignored for one unit or three). The series and the time range are in the
address, so a copied link shows the same lines; a series in the link that is
not known is left out. A series that is known but cannot be read stays in the
list, with an error box naming it and a way to retry, and draws no line.

Each chart also marks, as dashed lines, the alerts raised or cleared, the
configuration changes and the deployments of the devices it draws (the same
marks as on a device's charts), each labelled with its device. Only events
inside the time the chart plots are marked, and a deployment or config change
shows only to a user who may see those features.

**Compare metrics** opens the page already filled from a device (its CPU,
memory and response time), from an interface's detail (its in, out and
utilization) and from an alert (the metric the alert is on, or the device's CPU
and memory when the page does not offer that metric). A link to a device that
was removed still opens: the other lines are drawn, and the series that cannot
be read is named with an error.

## Custom dashboards

The dashboard switcher in the header (**Overview**, your dashboards, and
**Manage dashboards…**) and the **Manage** button open your own dashboards
and those shared with you.

1. On **Dashboards**, click **+ New Dashboard**.
2. In **Create Dashboard**, enter a **Name**, an optional **Description**,
   and tick the **Template Variables** you want: `$group` and `$host`.
   **Create** opens the new dashboard.
3. Click **Edit**, then **+ Add Panel**. Fill in **Panel Title**, **Chart
   Type** (Line, Bar, Gauge, Heatmap, Table, Top list, Alert list, Status, Text), **Metric** (picked from a list of readable names such as
   CPU usage (%), plus your custom OID and REST metrics; a panel saved with another metric keeps it in the list; a Line panel can also chart up to three more metrics with **Also chart metric 2** to **4**, each series named by host and metric, and panels saved earlier keep their one metric), **Host (ID, "\*", or "$host")**, **Host group** (an
   ID, `$group`, or blank for all), for a Top list **Hosts shown (1-25)** and
   **Rank** (Highest first or Lowest first), for an Alert list **Severity**,
   **Alerts** (state) and **Alerts shown (1-25)** (it has no metric or host
   group), for a Status panel **Devices shown (1-25)** (it has no metric), for a Text panel the **Text** (up to 2000 characters; it has no metric, host or group), **Width (1-12)** and
   **Height (rows, 2-12)**, then **Add Panel**.
4. Click **Done** to leave edit mode. In edit mode each panel has **Edit**
   and **Remove**, and the header has **Delete Dashboard**.
5. To let others view it, click **Share**, tick **Every user** or the access
   groups, and click **Save sharing**. See
   [Share a dashboard](#share-a-dashboard).

| Chart type | Shows |
|---|---|
| Line | One line per host, with deployment, configuration and alert markers |
| Bar | The average per host |
| Gauge | The average of all samples |
| Heatmap | Hosts against time |
| Table | Every sample: host, time, value |
| Top list | The hosts ranked by their average over the range, highest or lowest first, cut to **Hosts shown**; each opens its device page |
| Status | The current health of the devices of the chosen host and group, as the Devices panel rates them: a count per status (Healthy, Reachable, Warning, Critical, Down, Unknown) and the worst devices first, cut to **Devices shown**; a polled device with no ping reply and no SNMP health is **Unknown**; a device not polled yet is not listed |
| Text | A note you type, shown exactly as typed with its line breaks. It is plain text: HTML or markup in it is shown as written and does nothing, and a `$host` or `$group` in it is not replaced. Text past 2000 characters is cut |
| Alert list | The newest alerts of the chosen severity and state (open and acknowledged, open only, acknowledged only, or resolved), for one host or every host; each shows its severity, device, message and age, and opens its alert page. Only alerts the account may see are listed, as on Monitoring > Alerts |

The metric names are the ones the monitoring poller records; see
[Metrics collected](monitoring.md#metrics-collected). With a `$host`
variable, the header shows a host list (**All Hosts** or one host) and a
panel whose host is `$host` follows it. Until you pick one, a variable
takes its default (**All Hosts**, **All Groups**); a panel naming a
variable its dashboard does not have charts every host. The `$group` list
(**All Groups**) only filters panels whose saved query has a group, which
the panel dialog does not set; set it through the API. Editing such a panel
in the dialog keeps its group, and keeps the panel in its place on the grid.

A custom dashboard's panels refresh every 60 seconds, the line charts'
markers with them, like the Dashboard itself.

There is no drag-and-drop layout: each panel has a width and height on a
12-column grid and the panels fill the grid one after another.

### Share a dashboard

A new dashboard is yours alone. **Share** in its header (shown to its owner
and to admins) sets who else may view it:

- **Every user (role: user)**: everyone with the `dashboard` feature.
- **Access group**: the members of that group who have the `dashboard`
  feature. You can pick the groups you belong to; an admin can pick any.
- Nothing ticked: nobody but you and admins. Untick everything to stop sharing.

People it is shared with find it in their dashboard list as **Shared by** its
owner, and can only view it: the owner and admins keep **Share**, **Edit** and
**Delete**. They see its name, description, panel titles and text notes as
you wrote them. Panel data is read as the person viewing: each panel shows
only the devices that person may see, and needs the `monitoring` feature.

### Export and import a dashboard

**Export** in a dashboard's header (shown to everyone who may open it) saves
the dashboard as a `.json` file: its name, description, variables, layout and
panels with their queries, options and positions. The file holds no ids,
owner or sharing.

**Import** on the Dashboards list reads such a file and makes a new dashboard
that is yours alone (not shared), then opens it. Importing the same file twice
makes two dashboards. The file is checked whole before anything is stored:
if any part is refused (wrong format or version, a blank name, a panel type
that does not exist, a position out of range, more than 100 panels or about
1 MB) you get a message naming each field and no dashboard is created. A panel
that points at a device or host group by its number is accepted only when that
device or group exists here and you may see it; a number that does not exist
and one you may not see get the same answer. A file exported from another
Plexus therefore usually needs those panels set to **All hosts** first, since
device numbers differ between installations.

### Wall mode

**Wall** in a dashboard's header shows that dashboard full screen with only its
title and panels, for a screen on a wall. Where the browser refuses full
screen the dashboard fills the window instead. Pick **Rotate dashboards** to
move on to the next dashboard every 15 s to 5 min; it steps through the custom
dashboards you may open (your own and those shared with you), wraps round, and
goes to the first when the one shown is deleted or no longer shared. With one
dashboard, or **No rotation**, it stays put. Panels keep refreshing as usual.
**Exit wall** or Esc leaves it; a reload also leaves it, and rotation is not
saved.

Leaving an access group, or deleting the group, ends the access. Changes of
sharing are recorded in the audit log. If the owner's account is deleted, the
dashboard stays shared until an admin changes it.

## Rules worth knowing

- **Refresh.** The page refreshes itself every 60 seconds while its browser
  tab is visible: the summary, the topology sources and the panels. A
  refresh keeps your filters, open rows and scroll position. In a hidden tab
  it waits. The header shows when the data was last updated; **Refresh**
  reloads every panel now. When the last refresh failed, or the data is
  older than two refreshes and a few seconds, the text becomes a warning,
  **Refresh failed** or **Out of date**, with the age of the data: the page
  keeps what it had, so a warning there means its counts may be old. The server caches the summary for 10 seconds for all users.
- **Polled devices only.** The device panels and the backup **never** state
  count only devices that have a poll. They cover every polled device (or,
  for an account limited to inventory groups, every one in those groups).
- **Critical alerts** in Needs attention counts every open critical alert;
  the row names the newest of them.
- **Scope.** For an account limited to inventory groups, each Checks tile
  counts what its own page lists for that account, and Top Interface
  Errors lists only interfaces of hosts in those groups.
- **Top Interface Errors** supports 1h to 24h. With a longer range
  selected it shows 24 hours and says so.
- **Response time** comes from ICMP when it is available, else from the
  time the poll took. See [Monitoring](monitoring.md).
- **Busiest Interfaces** supports 1h to 7d and **Top Talkers**, **Network
  Health**, **Site Health** and **Device Type Health** 1h to 30d. With a
  longer range selected they show their longest and say so.
- **Metric resolution.** Custom dashboard panels read raw samples for ranges
  up to 2 hours, hourly rollups up to 2 days, and daily rollups beyond.
- **Custom dashboards are personal until shared.** A non-admin user sees the
  dashboards they created and those [shared](#share-a-dashboard) with them,
  and changes only their own. An admin sees and changes all of them. Deleting a
  dashboard deletes its panels. A dashboard created with the API token, or
  created before Plexus recorded the creator, has no owner and only admins
  can open it, unless an admin shares it.
- **Panel data needs `monitoring`.** Custom dashboard panels read
  `/api/metrics/query`, which needs the `monitoring` feature.

## Who can do what

| Action | Needs |
|---|---|
| Open the Dashboard | The `dashboard` feature |
| See integration sources | The `topology` feature |
| See the integrations' up, degraded and down counts and problems, mute from Active Alerts | The `monitoring` feature (muting needs `monitoring.write`) |
| See device health, open alerts and the device panels' data | The `monitoring` feature |
| Acknowledge an alert in Active Alerts | `monitoring.write`, and write access to the alert's host for an account limited to inventory groups |
| See the Checks tiles | `monitoring` for services, probes, path tests and SLA; `software` for advisories |
| See the inventory group tiles | The `inventory` feature |
| See recent jobs | The `jobs` feature; a non-admin sees only the jobs they launched |
| See the job counts (**Total Jobs**, running jobs, success rate) | The `dashboard` feature; a non-admin's counts cover only the jobs they launched |
| See Top Talkers | The `traffic-analysis` feature |
| See Backup Status | The `config-backups` feature |
| See the access points that need a location (Needs attention) | The `floor-plan` feature; the floors of your object scope |
| Add source, most setup steps | Admin |
| Create a custom dashboard | The `dashboard` feature |
| View a custom dashboard | Its owner, an admin, or the `dashboard` feature and a role or access group it is shared with |
| Export a custom dashboard | Anyone who may view it |
| Import a dashboard file | The `dashboard` feature; each device or host group the file names must be one you may see |
| Change, share or delete a custom dashboard | Its owner, or an admin |
| See data in custom dashboard panels | The `monitoring` feature |

## API

All routes use the same session and CSRF rules as the rest of the Plexus
API. The full list is in [API reference](api-reference.md).

| Method and path | Purpose |
|---|---|
| `GET /api/dashboard` | The summary: `stats`, `recent_jobs` (with `jobs`), `groups` (with `inventory`), `monitoring` (with `interface_down_alert_scope`, the setting), `device_health` (the latest poll of every polled host, with `reachability`, `down_since` and `unreachable_behind` as in `GET /api/monitoring/polls`, and `if_down_alert_count`: the down interfaces that setting counts, `if_down_count`, only the critical ones or only the links between network devices), `open_alerts` (the newest 50 unacknowledged, each with its `id`), `critical_open_alerts` (how many open alerts are critical) and `topology` (with `monitoring`). A section whose feature the caller lacks is left out |
| `GET /api/dashboard/top-interfaces?range=6h&limit=5` | Busiest interfaces with their samples; `range` 1h, 6h, 24h or 7d; `limit` 1-20 |
| `GET /api/dashboard/top-interface-errors?range=6h&limit=5` | The interfaces with the highest average error rate (in plus out, per second); `range` 1h, 6h or 24h; `limit` 1-20 |
| `GET /api/dashboard/top-interface-utilization?range=6h&limit=10` | The interfaces with the highest average utilization percent (the Top lists page); `range` 1h, 6h or 24h; `limit` 1-100 |
| `GET /api/dashboard/top-device-loss?range=6h&limit=10` and `GET /api/dashboard/top-device-response-time?range=6h&limit=10` | The devices with the highest average packet loss percent (0% left out) and poll response time in milliseconds (the Top lists page); `range` 1h, 6h or 24h; `limit` 1-100 |
| `GET /api/dashboard/top-interface-flaps?range=6h&limit=10` and `GET /api/dashboard/top-device-alerts?range=6h&limit=10` | The interfaces with the most up/down changes and the devices with the most alerts raised in the range (the Top lists page); `range` 1h, 6h or 24h; `limit` 1-100 |
| `GET /api/geo/aps/pending` | The imported access points that need a location, per site (the Needs attention rows); needs `floor-plan`. See [AP planner](ap-planner.md#api) |
| `GET /api/dashboard/checks` | Counts per state of services, synthetic probes and path tests, SLA compliance by host, and devices with open advisories. A section whose feature the caller lacks (`monitoring`; `software`) is left out |
| `POST /api/monitoring/alerts/{alert_id}/acknowledge` | Acknowledge one alert (**Acknowledge** in Active Alerts) |
| `GET /api/annotations?start=&end=&categories=deployment,config,alert` | Events for the feed and chart markers. `start` and `end` (both kept) are ISO 8601 times with a `T` or a space and `Z` or an offset (none: UTC), such as `2026-07-09T10:00:00Z`; anything else is a `400` |
| `GET /api/dashboards`, `POST`, `GET/PUT/DELETE /api/dashboards/{id}` | Custom dashboards. Each has `can_edit`, and for those who may change it `shared_with`: `{"roles": ["user"], "groups": [3]}` (access group ids; both empty: shared with nobody). Set `shared_with` with `PUT`; leaving it out keeps the sharing. A role that does not exist, or a group you may not share with, is a `422` |
| `GET /api/dashboards/{id}/export` | The dashboard as a file: `format` `plexus-dashboard`, `version` 1, `name`, `description`, `variables`, `layout` and `panels` (`title`, `chart_type`, `metric_query`, `options`, `grid` x, y, w, h); anyone who may open it |
| `POST /api/dashboards/import` | Body: an exported file. Makes a private dashboard owned by the caller and answers `201` with it; `422` with `detail.fields` (one entry per failing field) and nothing stored when the file is malformed or names a host or group the caller may not read |
| `GET /api/dashboards/{id}/share-options` | The access groups you may share it with (`id`, `name`); its owner or an admin |
| `POST /api/dashboards/{id}/panels`, `PUT/DELETE /api/dashboards/{id}/panels/{panel_id}` | Panels |
| `GET /api/metrics/query?metric=&host=&range=&step=&group=` | The data of a panel. `start` and `end` (ISO 8601, both) replace `range` |

Create a dashboard with a host variable and add a panel:

```json
POST /api/dashboards
{
  "name": "Core switches",
  "description": "CPU of the core layer",
  "variables_json": "[{\"name\": \"host\", \"type\": \"host\", \"default\": \"*\"}]"
}
```

```json
POST /api/dashboards/4/panels
{
  "title": "CPU",
  "chart_type": "line",
  "metric_query_json": "{\"metric\": \"cpu_percent\", \"host\": \"$host\", \"group\": \"3\"}",
  "grid_w": 6,
  "grid_h": 4
}
```

Query a metric directly:

```
GET /api/metrics/query?metric=cpu_percent&host=12,13&range=24h
```

```json
{
  "metric": "cpu_percent",
  "step": "raw",
  "range": "24h",
  "bucket_seconds": 300,
  "count": 576,
  "limit": 20000,
  "truncated": false,
  "data": [
    {
      "host_id": 12, "hostname": "core-sw-01", "sampled_at": "2026-11-13 10:05:00",
      "period_start": "2026-11-13 10:05:00", "value": 23.5, "val_avg": 23.5,
      "val_min": 19.0, "val_max": 31.0, "sample_count": 5
    }
  ]
}
```

Rows come newest first. With `step=auto` (the default) the server sizes the
resolution to the range: up to 48 hours (the raw sample retention) the raw
samples are averaged into buckets of `bucket_seconds` (one minute to six
hours, about 360 points per series, fewer when many hosts share the 20,000
row cap); longer ranges read the hourly rollups (up to 30 days, when they give
at most 1,000 points per series) or the daily rollups. Each bucketed row has
the mean as `value` and `val_avg`, plus `val_min`, `val_max` and
`sample_count`. `step=raw`, `step=hourly` and `step=daily` return the stored
rows unchanged (`bucket_seconds` 0), capped at 10,000. `limit` is the cap that
applied and `truncated` is true when it cut the oldest rows.
