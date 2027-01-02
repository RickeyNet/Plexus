# Monitoring

Monitoring polls every inventory host on a schedule, stores CPU, memory,
interface, VPN, route, response time and packet loss values, tracks when
hosts and interfaces go up and down, and raises alerts. The Monitoring page
shows the results and holds the alert configuration; the device detail page
shows one host. This guide explains how polling works and how to use both
pages.

Related guides: [SLA monitoring](sla-monitoring.md),
[Alert notification channels](alert-notification-channels.md),
[Vendor monitoring coverage](vendor-monitoring-coverage.md),
[Meraki alerts](meraki-alerts.md), [Cato alerts](cato-alerts.md),
[Cisco ACI faults](cisco-aci.md#apic-faults),
[Cisco Catalyst SD-WAN alarms](cisco-sdwan.md#manager-alarms), [Software versions](software-versions.md),
[NetFlow / sFlow / IPFIX](flow-collector.md) and
[Graph templates](graph-templates.md).

## Where it is and what you need

- **Observe > Monitoring** in the sidebar. The tabs are **Devices**,
  **Alerts**, **Events**, **Availability & SLA**, **Services**, **Capacity**
  and **Configure**; what each holds is in
  [The tabs at a glance](#the-tabs-at-a-glance). **Configure** has the
  sub-tabs **Rules** (metric, syslog and trap rules, the vendor alert
  feeds and the [grouping rules](#correlation-rules), by a **Kind** filter), **Suppressions**, **Not monitored**, **SLA Targets**, **OID
  Profiles** and **Graphs** (graph templates, host templates, graph trees;
  see [Configure](#configure)).
- Every device a list names opens its device page in one click, every row
  flagged says why, and an old address opens where its content went: see
  [From a list to the device and why it is flagged](#from-a-list-to-the-device-and-why-it-is-flagged)
  and [Moved pages](#moved-pages).
- You need the `monitoring` feature to see the page and `monitoring.write`
  to change anything on it; OID profiles and REST pollers are changed by admins only (see
  [Who can do what](#who-can-do-what)).
- Polling is on from a new install. Each poll pings devices in a
  [polling mode](#monitoring-mode-per-group-and-host): that gives reachability, response time and
  packet loss, and a host that stops answering is reported down. An admin
  adds the rest:
  1. **Inventory > SNMP Profiles**: create an SNMP profile and assign it to
     the inventory groups to poll over SNMP (CPU, memory, interfaces and
     the health checks). A host can have its own profile, which overrides
     its group's (see [Discovery](discovery.md#set-up-snmp)).
  2. **Settings > Authentication > Service Credentials**: the service
     credential is used for the SSH part of the poll (VPN and routes).
  3. **Settings > Monitoring**: **Enabled** switches polling off and on
     (**Save Monitoring Settings**).
- An install upgraded from a release where polling was off by default
  keeps it off when it has inventory hosts and its monitoring settings were
  never saved (migration 0153). Tick **Enabled** to start polling there.

[Windows Server agents](windows-server-monitoring.md) also report physical disks, storage pools and virtual
disks each minute. In **Settings > Monitoring > Server agents**, open the server's **Readings**
and look under **Storage health**. A degraded or failing item opens one storage
alert for the server. An unreadable disk shows **Unknown**. Missing, incomplete
or unknown readings cannot clear an alert; a complete healthy report clears it.

## How a host is polled

Each cycle polls each device in full or ping-only mode that is due on its
poll interval (see [Poll intervals per group and host](#poll-intervals-per-group-and-host);
with no group or host interval set, that is every such device at every cycle), up
to 16 at a time, with a limit of 90 seconds per host, except a host whose
address awaits an admin's confirmation (see
[Rules worth knowing](#rules-worth-knowing)). A poll has three independent
parts:

| Part | When it runs | What it reads |
|---|---|---|
| SNMP | The host's effective SNMP settings are enabled: its own SNMP profile, else its group's profile, else the group's legacy profile, else the global SNMP settings | CPU, memory, uptime, interface status, speed, traffic and error counters, and the state of the hardware modules, power supplies, fans, temperature sensors, BGP peers, OSPF neighbors, HA / redundancy units and links and VRRP / HSRP groups (see [Hardware module health](#hardware-module-health), [Power supplies, fans and temperature](#power-supplies-fans-and-temperature), [BGP peers and OSPF neighbors](#bgp-peers-and-ospf-neighbors) and [HA and redundancy state](#ha-and-redundancy-state)); a restart told from the uptime (see [Device restarts](#device-restarts)) |
| SSH | A service credential is set; every 15 minutes by default (see below) | VPN tunnels (`show crypto isakmp sa`, or `show vpn-sessiondb summary` on an ASA; on Cisco IOS, IOS XE, ASA and FTD the SNMP read of the [IPsec tunnels](#cisco-ipsec-tunnels) takes precedence) and the route table |
| ICMP | When the server can ping and ICMP is not switched off | Response time and packet loss (3 pings, 2 second timeout) |

The SSH part opens a session to the device, so it runs every
`cli_poll_interval_seconds` (default 900, kept between the poll interval and
86400; **SSH read interval (s)** under **Settings > Monitoring**), not
at every poll. A poll in between shows the VPN tunnels and route count of the
last SSH read, so a tunnel or route does not disappear and an alert on it
neither fires nor clears because the read was skipped; the route table text
is stored only when it is read. The SSH part still runs at every poll of a
host whose SNMP returned no CPU and no up interface (the SSH session is then
what tells whether the host is up), after an SSH read that failed, on
**Poll Now**, and at the first poll after Plexus starts. A VPN tunnel or route
count change can therefore take up to the SSH interval to show; lower
`cli_poll_interval_seconds` to the poll interval to read it at every poll.

### The status poll

Between a host's full polls, a short **status poll** runs on its own
interval: **Status poll interval (s)** under **Settings > Monitoring**
(`status_poll_interval_seconds`, default 60, 10 to 3600, 0 turns it off).
It reads only a ping of each host and, for a host with SNMP, its interfaces'
up/down state (one walk of `ifOperStatus`). It stores nothing itself. When
what it reads changes against its previous read (the host stops or starts
answering, an interface goes up or down) the host is polled in full at
once, which stores the state, the availability change and the alerts as a
scheduled poll does. While a host stays silent it is polled again at each
status poll until it has failed **Host down after (polls)** polls in a row,
so a host down is reported within that many status intervals (two minutes
with the defaults) instead of that many full poll intervals. A host
already silent when Plexus starts is left to its scheduled polls.

The status poll covers the hosts this server polls: not a host on a
remote poller, in mode `source` or `off`, or awaiting address
confirmation. Of the app servers that share the database, one runs each
pass. A host is polled in full by the status poll at most once per half a
status interval; such a poll reads the SSH part too, as **Poll Now** does.

A host that is the firewall of an OPNsense topology source also has its
health read over the source's API at every poll (CPU, memory, uptime,
file systems, temperature, state table), with no SNMP profile needed; the
API fills only what SNMP left empty (see
[OPNsense firewall metrics](#opnsense-firewall-metrics)).

Hosts with the platform `icmp_only` get the ping only. The CPU and memory
OIDs depend on the host's platform; the built-in list is on **Configure >
OID Profiles** under **Built-in Vendor OIDs**. The SNMP part also reads
the OIDs of the [custom OID profiles](#custom-oid-profiles) that apply to
the host.

How CPU and memory are read from those OIDs, the same for a built-in entry
and an override:

- **CPU** is the mean of the processor rows (one row per CPU or core:
  `cpmCPUTotal` on Cisco, `hrProcessorLoad` on HOST-RESOURCES-MIB). On
  Juniper only the `jnxOperatingCPU` rows whose `jnxOperatingDescr` names a
  Routing Engine count: the other rows (midplane, power supplies, FPCs) read
  0. On a device with more than one processor row, each row is also kept as
  the metric `cpu_core_percent` (label `cpu`: the row's index).
- **Memory** is the RAM row: on HOST-RESOURCES-MIB (Arista, Palo Alto,
  Linux and other generic agents) the `hrStorage` row of type
  `hrStorageRam`, its used and size times its allocation unit; on Juniper
  the first Routing Engine's `jnxOperatingBuffer` percent, sized by its
  `jnxOperatingMemory`; on Fortinet `fgSysMemUsage` sized by
  `fgSysMemCapacity`; on Cisco and HP / Aruba switches the first pool or
  module (the processor pool), used plus free its size; on ExtremeXOS
  the total less the free of `extremeMemoryMonitorSystemTable`; on HPE
  Comware the percent `hh3cLswSysMemoryRatio` alone, with no size; on Ruckus
  ICX the percent `snAgSystemDRAMUtil` alone; on a Huawei S series switch
  `hwEntityMemUsage` of the first entity that reads above 0, sized by its
  `hwEntityMemSizeMega` (CPU is the mean of the `hwEntityCpuUsage` rows
  above 0: the table has a row for every physical entity); on a Ubiquiti
  EdgeSwitch `agentSwitchCpuProcessMemAvailable` less
  `agentSwitchCpuProcessMemFree` (KBytes). A device that
  answers no RAM or Routing Engine row shows no memory rather than another
  row's value.
- An OID given with its `.0` instance (a scalar, as Fortinet's are) is
  walked from its object OID, so it is read.
- Each interface column is read up to 10,000 rows. A table cut there still
  counts as an answered poll, and the poll says so: its status in the
  device's **Poll history** reads **partial**, with the reason on hover.
  Limit: central refuses a remote poller's result for a host with more
  than 4,096 interfaces.

A poll is marked failed, and the host recorded as down, when:

- the SSH session fails and SNMP returned no CPU and no up interface;
- an ICMP-only host does not answer the ping;
- the ping got no reply and the host gave no other answer in this poll: no
  SNMP value (CPU, memory, uptime, interfaces, UPS state), no SSH session
  read and no health from an OPNsense source's API. This is the **Ping
  decides down** setting (`icmp_down_detection`, on by default; see
  [Rules worth knowing](#rules-worth-knowing)).

A host that answers SNMP or SSH and not the ping stays up, with 100% packet
loss. When ICMP is not available, the response time is the time the poll
took.

A host whose poll times out or raises an error is skipped for 1, 2, 4 and
then at most 8 of its own polls (a host on a one hour interval waits hours,
not minutes). **Poll Now** always polls every host.

### A poll that did not happen

A poll that times out (the per-device limit, 90 seconds by default) or
fails with an error is still stored, as a failed poll: its error reads
"Poll timed out (poll exceeded 90s)" or "Poll failed (<error type>); see
the server log" (the error's own text stays in the server log). So is each
poll the backoff above skips: "Not polled: its last 3 polls failed; it is
tried again in 2 intervals". A failed poll counts like a poll that got no
answer: towards **Host down after (polls)**, so a hung host is reported
down, and in the SLA and availability uptime: the device is down from that
poll until a good one. It reads no value, so it raises and clears no
CPU, memory, interface or rule alert. A remote poller sends its failed and
skipped polls the same way.

A host this server polls whose newest stored poll is older than **Not
polled after (intervals)** of its own poll intervals
(`not_polled_after_intervals` in **Settings > Monitoring**, default 3, 2
to 50) raises one `not_polled` warning: "Not polled since 2026-01-05 08:30
UTC (expected every 300 s; flagged after 3 intervals)", also listed as a
reason in the host's health. It catches a host the poll never reaches (an
overloaded or stuck poll). Each sweep looks again; the alert clears at the
end of the first sweep after a good poll of the host (a failed poll keeps
it: the host is then down), when the host stops being polled by this
server, and when polling is turned off. A suppression of the host or of
the metric `not_polled` keeps it from being raised. It is never raised for
a host in monitoring mode **Source only** or **Off**, a host whose address
awaits confirmation, or a host a remote poller polls (its poller's own
`poller_offline` alert covers that). After a restart, and when a host
comes back to this server, it is counted from then.

A host flagged this way also gets an **unknown** state from one poll
interval after its last poll (recorded even when the alert is
suppressed), until its next poll records up or down again. The uptime of
the SLA and **Availability & SLA > Devices** shows that time as unknown
and leaves it out (see [SLA monitoring](sla-monitoring.md#where-the-numbers-come-from)).
A host that was down when it stopped being polled is still reported down
(its alert, its state on **Devices**, the business services it is a member
of).

### System health: is Plexus itself keeping up

**Settings > System > System health** (administrators) shows whether
Plexus's own poller keeps up. It refreshes every 30 seconds.

- **The poll loop.** When the last scheduled sweep finished and how often
  one is due. When no sweep finished in **Poll loop behind after
  (intervals)** poll intervals (`poll_behind_after_intervals` in
  **Settings > Monitoring**, default 3, 2 to 20), a red notice says so and
  links its alert.
- **Recent sweeps.** The last 20 sweeps, scheduled and manual (Poll Now):
  when each finished, how long it took, and how many devices this server
  polls (**Devices**), were **Due**, were **Polled**, **Failed** (timed out
  or raised), were skipped by the failure **Backed off** rule, were **Late**
  (last polled more than two of their intervals before the sweep) and were
  left to **Remote** pollers. Sweeps are kept for `retention_days`. The
  progress stream behind the Monitoring page's Poll Now button is not
  stored as a sweep.
- **Background jobs.** Every background job the server started, and whether
  its task is **Running**, **Finished** (a one-off job that ended) or
  **Died** (with the error type; it does not run again until a restart).
  The poll loop, the alert escalation, the SLA rollup, the baseline
  computation, the poll loop check, the monitoring retention and the
  scheduled IPAM sync, the DHCP sync and IPAM
  snapshots also show their last pass, how long it took, the last failure
  and its error type, and how many passes finished and failed, on the
  job's own row. Only a job that another Plexus process on the same
  database reported, and this server does not run, shows as **Other
  process**.
- **Receivers.** For syslog, SNMP traps and flows: whether the listener
  runs, the messages received, the datagrams dropped (refused source, over
  the rate limit, wrong community or SNMPv3 check, full decode queue) and
  what waits to be decoded or stored, counted since Plexus started; and the
  syslog and trap events waiting for the database or dropped at its full
  buffer.
- **Delivery queues.** Each notification channel, SIEM sink and event
  webhook: messages waiting, the queue size and messages dropped because
  it was full.

**The poll loop behind alert.** Every minute Plexus checks its own poll
loop (from a separate job, so a stuck sweep cannot hide itself). While
polling is on and no scheduled sweep finished in **Poll loop behind
after (intervals)** poll intervals, it raises one critical `poller_behind`
alert about Plexus itself (no device; the Alerts list names it "Plexus
poll loop" and opens this view): "Plexus's poll loop has not finished a
sweep since 2026-01-05 08:30 UTC (3 intervals of 300 s): devices are not
polled on time." The interval is the global poll interval, or the loop's
own planned wait when interval overrides make it longer. After a restart
the loop is counted from the start. The alert clears at the next check
after a sweep finishes, and when polling is turned off. An acknowledged
alert stays until the loop catches up. Only a suppression with no device
and no group, for every metric or for `poller_behind`, keeps it from being
raised. With several Plexus processes on one database, a sweep finished by
any of them counts.

### Poll intervals per group and host

Medical and other fragile devices can fail under aggressive polling and
want a long interval; core devices want a short one. Each inventory group
and each host can have its own poll interval, in seconds:

- **Poll interval (s)** on the group form (**Inventory > New Group / Edit
  Group**) and the host form (**Add Host / Edit Host**), or
  `poll_interval_seconds` in the group and host APIs. Empty (`null`)
  inherits.
- A host is polled at its own interval, else its group's, else the global
  **Interval (s)** under **Settings > Monitoring** (`interval_seconds`). A
  sub-group does not inherit its parent group's interval.
- **Minimum interval (s)** under **Settings > Monitoring**
  (`min_interval_seconds`, default 60, never below 30) is the floor of every
  interval: the global one, a group's and a host's. The API refuses a value
  under it (and over 86400, one day) with a message naming the minimum. An
  interval stored before the minimum was raised is kept, and polled at the
  minimum; an edit that sends it back unchanged is accepted.
- The **Devices** tab of the Monitoring page shows each host's interval and
  where it comes from (own, group's or global) next to its last poll; the
  `GET /api/monitoring/polls` rows carry it as `poll_interval_seconds` and
  `poll_interval_source`.

With a group or host interval in use, the scheduler sleeps until the first
host is due (never longer than the shortest interval in use, never less than
10 seconds, plus the usual few seconds of jitter) and polls the hosts whose
interval has passed since their last poll. A host is never polled before its
interval has passed, and it is polled when it is due: a host on 120 seconds
beside another on 90 is polled every 120 seconds, a few seconds late at most
when another cycle is still running. An interval counts from the start of
the cycle that polled the host. With no group or host interval set, every
host is polled at every cycle, exactly as before.

- **Restart**: the time of each host's last stored poll is read at the first
  cycle after Plexus starts, so a host on a long interval is not delayed by
  a whole interval, and a fragile device polled just before the restart is
  not polled again until its interval has passed.
- **Manual polls**: **Poll Now**, the admin run-now and the immediate
  re-poll after a device event (an APC UPS trap, a syslog link-down or
  reload message) ignore the schedule, and count as the host's poll: its
  next scheduled poll is one interval later.
- **What counts polls, not time**: the host down confirmation (**Host down
  after (polls)**), an alert rule's `consecutive` and the poll backoff count
  the host's own polls, so on a one hour interval two failed polls take
  about two hours. The SSH read interval is never shorter than the host's
  own poll interval: a host polled hourly reads SSH at every poll.
- Interface rates divide by the time between the two reads of the
  counters, so they are right on any interval (see
  [How interface rates are counted](#how-interface-rates-are-counted));
  availability and the SLA figures come from the host's own polls and
  up / down changes. A long interval only makes them coarser: an outage
  shorter than the interval can go unseen, and a 32-bit error counter can
  wrap more than once between two polls, which reads as a lower rate than
  the real one.

### Interfaces: which are polled, alias, type and bandwidth

Every row of a device's interface table is read; which rows are kept is
decided as each poll is stored (central and remote pollers alike):

- **Rules** under **Settings > Monitoring > Interfaces left out**: the
  interface types to leave out (`interface_skip_types`, `ifType` numbers
  such as 24 loopback, 131 tunnel, 135 VLAN subinterface, 53 virtual), and
  a regular expression matched anywhere in the name or alias
  (`interface_skip_name_pattern`, up to 256 characters). None by default.
- **An interface's own choice**, on the device page (**Interfaces** tab, the
  **Polling** column of its row): **By rules**, **Always** or **Never**, which
  overrides the rules, and a **bandwidth in and out** in Mbit/s.

An interface left out is not stored at all: no counters, traffic or error
rates, history, availability changes or alerts, and it is not counted in
the up / down totals. A choice applies from the device's next poll.
A bandwidth replaces the interface's speed for
utilization, each direction against its own: an asymmetric WAN circuit on
a 1 Gbit/s port reads its real fill. The utilization alert rules and
charts use it.

The tab's tables list every interface once, with its figures, its **Critical**
control and its **Polling** choice in the same row (in a window 640px wide or
narrower, the **Polling** column also shows the interface's name above the
choice, since the name column scrolls out of view):

- **To change a choice**, pick **By rules**, **Always** or **Never** and press
  **Save**. Until the next poll the row says what will happen, for example
  **Monitored from the next poll**.
- **To set a bandwidth**, press **Bandwidth** in the row, type **In** and
  **Out** in Mbit/s and press **Save** (empty: the interface's speed). The
  button reads **Bandwidth (set)** when one is stored.
- **An interface left out** stays in its table, without figures. In place of
  its status it says why: **Left out by its own choice**, **by type rule** or
  **by name rule**. Set it to **Always** (or **By rules**, when its own
  **Never** left it out) to turn it back on.
- **A saved choice for an interface the device no longer reports** is listed
  too, as **Not reported now**. **By rules** with both bandwidths empty removes
  the saved choice.

#### Muting an interface

To mute an interface is to set its **Polling** choice to **Never**: it is not
polled, so it has no traffic, history or alerts. Unmuting puts it back to
**By rules**. Both apply from the device's next poll.

- **One interface**: press **Mute** (or **Unmute**) in its row. It saves at
  once, with no **Save** button.
- **Several**: tick their rows, or **Select all shown** (every row the search
  leaves), and press **Mute** or **Unmute** above the tables. The number on
  each button is how many of the ticked interfaces it changes.
- **Undo**, in the message that follows, puts back what each interface had,
  except where someone changed it again since. It is offered until you
  dismiss the message, make another change this way or leave the page.
- **Still left out**: when a type or name rule also matches an unmuted
  interface, the message names it and the rule. **Set to Always** monitors it
  anyway.

Muting never changes an interface's saved bandwidth. As on
[Interfaces down](#interfaces-down), muting and unmuting remove a critical
mark you set (**Undo** restores it); one that comes from a neighbor link stays.

The up / down counts include monitored interfaces only. Muting, changing a choice or a
bandwidth needs Modify on **Monitoring** and the device in your groups; without
them the row shows the state and no controls.

The poll also reads each interface's **alias** (`ifAlias`, its description)
and **type** (`ifType`), shown on the **Interfaces** tab: the description in
the physical interfaces table's **Description** column (under the name in the
other tables: port-channels, tunnels, VLANs and loopback / management / other),
the type under the name. In either place the description reads one of three
ways:

- **The text**: the description set on the device.
- **No description**: the device answered with an empty description, so none
  is set.
- **Not read**: Plexus does not know. The device did not return `ifAlias` for
  the interface, the walk failed or was cut short before reaching it, or the
  stored poll does not say (it, or the remote poller that made it, is from
  before this was recorded, or its source reads no descriptions). The next
  poll of a polled device replaces an old stored one; a remote poller has to
  be upgraded first.

### How interface rates are counted

The poll reads each interface's 64-bit traffic counters (`ifHCInOctets`,
`ifHCOutOctets`), its 32-bit error and discard counters, the CRC / FCS
errors (`dot3StatsFCSErrors`, EtherLike-MIB, 32-bit) and the 64-bit
broadcast and multicast packet counters in and out (`ifHCInBroadcastPkts`,
`ifHCOutBroadcastPkts`, `ifHCInMulticastPkts`, `ifHCOutMulticastPkts`). A
device that does not return one of the added counters simply has no rate
for it; its errors and discards are counted as before. A device without
the 64-bit octet counters (or `ifHighSpeed`) on an interface has its 32-bit
`ifInOctets` / `ifOutOctets` (and `ifSpeed`) read instead, walked only
then; a 32-bit counter wraps at 2^32 and is counted through the wrap, and a
rate is never taken between a 32-bit and a 64-bit read. A rate is the
change since the previous read divided by the time between the two reads,
taken when the walks returned, not when the result was stored (a result a
remote poller sent late, or one processed after a slow host, still measures
read to read). A rate is left empty, never made up:

- **A counter the device did not return** (a missing column, a value that
  is not a number) gives no rate at that poll and keeps the stored counter;
  the next read is measured against it. It is never read as 0, which made
  the next poll's change the whole counter.
- **A traffic counter that went down** is a reset (a reload or
  `clear counters`): no rate at that poll. A 64-bit counter takes years to
  wrap. An error or discard counter that went down wrapped at 2^32 and is
  counted through the wrap.
- **The device restarted** (see [Device restarts](#device-restarts)): every
  counter began again, so no traffic, error, discard or packet rate is
  taken at that poll, whether the counter went down or up. The stored
  counters of all its interfaces are forgotten, also those that poll did
  not read, and the next rates start from the readings after the restart.
- **The first read after topology discovery wrote the counters.** Topology
  discovery reads the same counters (the 32-bit ones on a device without
  64-bit counters) for the link utilization on the map. Its reads and the
  poll's are never subtracted from each other: a read by one after the
  other starts a new baseline. Discovery does not overwrite counters the
  poll stored in the last hour.

### Interface history: per-poll, hourly and daily

Interface traffic is kept at three levels of detail, each for its own
number of days (**Settings > Monitoring > Interface history**, admin only):

| Level | What is kept | Setting | Default |
|---|---|---|---|
| Per-poll samples | Every poll's counters and in/out rates and utilization. The device charts up to 30 days and bandwidth billing read them. | **Per-poll samples (days)**, `interface_detail_retention_days` (7 to 365) | 35 |
| Hourly | Per interface and hour: the sample count, and the average, peak and 95th percentile of the in rate, the out rate and the utilization. | **Hourly history (days)**, `interface_hourly_retention_days` (7 to 1095) | 60 |
| Daily | The same per interface and UTC day. | **Daily history (days)**, `interface_daily_retention_days` (30 to 3650) | 400 |

The hourly and daily figures are computed from the per-poll samples about
five minutes after the hour or day ends, so their 95th percentile is the
exact one of the samples in that hour or day. They are written once and
kept after the samples are gone. After an upgrade the hours and days of
the samples already stored are computed in the background, oldest first,
for up to ten seconds a minute, once the upgrade's history move (below)
has finished.

The defaults keep disk use close to what it was: the samples and their
30-minute chart rollups are kept 35 days as before, and the hourly and
daily rows add about a sixth (at a 5-minute poll an interface has 288
samples a day, against 24 hourly rows and one daily row). Raising
**Per-poll samples** costs the most: each day kept holds every poll. Keep
it at 35 days or more when you bill circuits by the month, since a billing
period is computed from the samples (`docs/reports.md`).

The interface API (`GET /api/metrics/interfaces/{host_id}`) reads the
samples for the ranges `1h` to `30d`, the hourly level for `90d` (6-hour
points) and the daily level for `365d` (one point a day), and returns each
interface's 95th percentile over the range (`p95`): of the samples, or of
the hourly or daily averages for the two long ranges (`p95_basis`).
`start` and `end` (ISO 8601, both) replace `range` for a custom window.
`latest` (each interface's newest sample) is empty for `90d`, `365d` and a
window in the past; the device page then shows the last average of the range
as the interface rates, and says so.

**How the samples are stored.** The per-poll samples are stored in one
table part per UTC day, created three days ahead. Retention removes a
whole day at once when it has passed, which takes moments however many
interfaces you poll; only the rows of the day that holds the cutoff, and
rows with a time outside every day part (a device clock far off), are
deleted one by one. Upgrading to this release swaps the table without
copying a row; the stored samples are moved into the new one in the
background, newest first (see `DATA_RETENTION.md`, "Sample tables"):
charts show what has arrived, and billing a period that started before the
upgrade answers 503 until the move ends.

### Monitoring mode per group and host

The inventory holds every device; the monitoring mode says which of them the
poller works on. Each inventory group has a mode and each host may have its
own (`netcontrol/monitoring_mode.py`, migration 0167):

| Mode | What happens |
|------|--------------|
| **Full** (`full`) | Pinged, read over SNMP when an SNMP profile applies and over SSH when a credential does. The default of every group, and what every host did before modes existed. |
| **Ping only** (`ping`) | Pinged only, whatever SNMP profile or credential applies: polled as an `icmp_only` device, so a ping with no reply fails the poll. |
| **From topology source** (`source`) | Not polled. Up / down comes from the linked device in the topology availability tracker. This is the default for new [F5 BIG-IP](f5-big-ip.md), [Cisco ACI](cisco-aci.md#availability-and-sla) and [Cisco Catalyst SD-WAN](cisco-sdwan.md#availability-and-sla) imports. |
| **Off** (`off`) | An inventory record only: never polled, never reported down, no alert, not counted on the dashboard or in availability and SLA. |

- **Monitoring** on the group form and the host form, next to **Poll
  interval (s)**, or `monitoring_mode` in the group and host APIs. A host's
  **Inherit from group** (`null`) uses its group's mode. A sub-group does not
  inherit its parent group's mode (the interval rule). **Set monitoring…**
  in a group's host selection sets the mode of the selected hosts at once
  (`POST /api/hosts/monitoring-mode`). On the Devices tab,
  [many devices can be set at once](#devices).
- **Off closes poll alerts.** When a host is set to **Off**, on the host
  itself (the host form or **Set monitoring**) or by setting its group to
  **Off** while it inherits the group's mode, its unresolved alerts raised
  by polling are resolved by Plexus, acknowledged ones too, with no recovery
  notice. Alerts from syslog, traps, security events and vendor feeds stay,
  as do those of hosts in the group with their own mode other than **Off**.
  A poll still running at that moment is stored when it ends and leaves no
  alert open.
  The alerts of the topology STP scan (Settings > Discovery) stay open too:
  **root bridge changed**, **unexpected root bridge** and **root election
  instability** (`stp_root_bridge`, `stp_unexpected_root_election`,
  `stp_root_election_instability`). Nothing resolves them on its own, in any
  mode, so use **Resolve** on them. The scan is not the poll: it still reads
  devices that are **Off** and can raise its alerts for them again, its
  topology change storm alert (`stp_topology_change_storm`, which setting
  **Off** does close) included.
- **Source state.** A `source` host's state is its entity's: `up` and
  `degraded` show up (degraded counts as available, as in the availability
  tracker), `down` shows the host down since the entity went down, `unknown`
  (not collected, or missing from the last collection) shows neither. Its
  availability history, SLA targets and down alert are those of what the
  integration reports (Monitoring > Availability & SLA > Integrations): the host itself
  raises no `host_down` alert, so one outage alerts once. A `source` host
  with no source link is treated as `off`, and the Devices tab and the host
  form say "no source link".
- **Source links.** A host knows the source device it is from
  `hosts.source_provider`, `source_org_ref` and `source_device_id`. **Import
  devices** of a topology source links every host it adds, and every
  selected device already in the inventory that has no link yet. The hosts
  it adds are monitored from the source: the new group gets mode `source`
  when the import creates it (one switch then changes every imported host),
  and each added host gets its own `source` mode when it goes into an
  existing group (the group's other hosts keep theirs). A Cato Socket is the
  exception: it is polled (mode `full`). A Socket already in the inventory
  that the import request includes gets the `cato_socket` device type, and is
  set to `full` when its effective mode is `source`, its own or its group's;
  `off` and `ping` are kept. The result's `updated` entries carry the
  `monitoring_mode` it has now and, when switched, `previous_monitoring_mode`.
  Under **Map Sources**, choose **Import devices** on the Cato account and
  select the Sockets to switch to **Full**. They stay in their current groups
  and are left unchecked by **Select all new**. With an SNMP profile,
  the device page shows [Socket status and WAN warnings](cato-topology.md#polling-sockets-over-snmp).
  Hosts imported
  before links existed are linked best effort to a device of the stored
  collections: the device the collection matched to the host, else the only
  one with its address, else the only one with its name; this runs at every
  import for that source and from `POST /api/sources/link-inventory-hosts`
  across sources. Automatic linking skips Cisco ACI and Cisco Catalyst
  SD-WAN, which need an explicit source link. It never changes a mode or
  replaces a link.
- **Polling.** `source` and `off` hosts are never poll targets, centrally or
  on a remote poller (the poller's work list is built from the same
  targets); a remote poller polls a `ping` host ICMP only. **Poll Now** says
  how many hosts it left out for their mode.
- **Not counted.** The monitoring summary, host down evaluation,
  availability report and SLA targets of inventory hosts cover only polled
  hosts (`full` and `ping`): the old polls of a host since set to `source`
  or `off` are not its state.
- **Off devices are counted.** While any device is **Off** (its own mode, its
  group's or a [kind choice](#stop-monitoring-a-kind-of-device)), a **Not
  monitored** tile on the **Devices** tab and on **Availability & SLA >
  Devices** (with **All Groups**), and a line under **Total Devices** on the
  Dashboard, give their number (`off_hosts` of `GET /api/monitoring/summary`,
  only the devices you may read). It opens the Devices list filtered to them
  (`?by=off`), where **Set monitoring…** turns them back on. A device that is
  Off because of a kind choice links to **Configure > Not monitored** instead,
  where that choice is turned off.
- The **Devices** tab lists every inventory host once (`GET
  /api/monitoring/polls?all_hosts=true`), with **Monitored by**: Poll
  (central), Remote poller *name*, Ping only, Source: *provider source
  name*, or Off, and a filter on it (`monitored_by`). A `source` host shows
  its entity's state and the last collection that saw it instead of poll
  metrics.
- Each device card shows its state (OK, Warning, Critical, Down,
  Unreachable), the line saying why it is flagged (its worst reason: what
  was measured, against what, since when and what raised it, with how many
  more reasons there are) and its open alert count, which opens the Alerts
  list filtered to the device. The whole card, or its name, opens the
  device page; the poll history is on the device page's Overview.
  **Problems only** (`problems=true`) lists devices whose current state is
  not OK. The total counts all matches you can see, even across pages.
  Plexus loads poll values only for the page you open.
- **Export CSV** on the Devices tab downloads `devices.csv` with every device
  the search and filters match (all pages, not only the one shown) that you
  may read, with the columns the list shows: state, top reason, open alerts,
  CPU, memory, interface and tunnel counts, uptime and last poll
  (`GET /api/monitoring/polls/export`). Text a spreadsheet could read as a
  formula is prefixed with an apostrophe.
  The summary counts open what they count: **Devices** the whole list, **IF
  Down** the [Interfaces down](#interfaces-down) list, **VPN Down** the
  devices with a down VPN tunnel (`down=vpn_down`; `down=if_down` keeps the
  devices with a down interface), **Open Alerts** the Alerts list. The
  search, the filters and the page live in the URL (`?q=`, `?by=`,
  `?problems=1`, `?down=`, `?offset=`), so Back from a device page returns
  to the same list.

### Remote pollers

A group or host can be polled by a **remote poller** instead of the central
server: an agent at a remote site that runs the SNMP and ping part of this
poll there and sends the results back over HTTPS, where they are stored and
alerted on exactly as central polls (see [Remote pollers](remote-pollers.md)).
Set it with **Polled by** in the group and host forms (admins), after adding
the poller under **Settings > Monitoring > Remote pollers**. The central
scheduler never polls such a host; **Poll Now** asks its poller to poll it
at its next check-in and says so. The SSH part of the poll (VPN sessions,
route tables, IOS DHCP pools) is not read for it. A poller that stops
checking in for **Poller offline after (intervals)** poll intervals raises
a `poller_offline` alert, and its hosts **fail over** at the next scheduler
pass as its **Failover** setting says: **Central** (the default: this server
polls them), **Backup** (another poller, if that one is online; else
central, never a chain), or **None** (they wait, and are not reported down
meanwhile). The assignments are not rewritten: the poller gets its hosts
back by itself once it has checked in again over a full poll interval, and
a host is never polled by central and a poller in the same pass. The alert
says where the hosts went, and the Devices tab says which poller polls a
host ("Polled centrally (failover from *name*)" while failed over) and why
its data is old. See [Remote pollers](remote-pollers.md#failover).

### Streaming telemetry

A device can push its readings to Plexus instead of waiting to be polled:
model-driven telemetry, dialed out by the device over gRPC (the Cisco
dial-out service, transport `grpc-tcp`, encoding self-describing key-value
GPB, `encode-kvgpb`). Its samples go to the same tables as the poll's, so
they appear on the same device charts, interface history, rules on stored
samples, capacity and reports, between the polls. The SNMP poll still runs:
telemetry adds readings, it does not replace the poll's state checks
(interfaces down, health tables, alerts).

**Turn it on** under **Settings > Syslog & Traps > Streaming telemetry**:
**Enabled** (off by default) and a **TCP port** (57500). In Docker,
`docker-compose.yml` publishes 57500/tcp; open it in the firewall to the
devices only ([deploy/FIREWALL.md](../deploy/FIREWALL.md)).

**Who may send.** The [listener source allowlist](administration.md#listener-sources)
applies: with the default policy a stream is accepted only from an
inventory host address (or an extra network), and is closed as it opens
otherwise. Each message takes a token of the per-source rate limit
(**Streaming telemetry**, 1000 messages per second). Samples are stored
only for a sender that is an inventory host: a message from an allowed
network that is no inventory host is counted and dropped. The stream is
clear text (no TLS yet), like SNMP traps; keep it on a management network.

**What is read** (Cisco IOS XE 16.10 and later):

| Subscription path | Stored as |
|---|---|
| `/interfaces-ios-xe-oper:interfaces/interface` | Each interface's traffic and its rates, utilization, errors, discards, CRC errors and broadcast / multicast packets, as the poll's (interface history, `if_*_rate` samples). Only the interfaces the host monitors ([skip rules and choices](#interfaces-which-are-polled-alias-type-and-bandwidth)) |
| `/interfaces-ios-xe-oper:interfaces/interface/statistics` | The same counters; an interface the poll has not seen yet is left out (this path carries no interface index or speed) |
| `/process-cpu-ios-xe-oper:cpu-usage/cpu-utilization` | `cpu_percent`: the five-minute average, as the poll's Cisco CPU reading |
| `/memory-ios-xe-oper:memory-statistics/memory-statistic` | `memory_percent`, `memory_used_mb`, `memory_total_mb` of the `Processor` pool |

Any other path is counted and ignored. Cisco IOS XR and NX-OS use the same
dial-out transport but other models: their messages are received and
counted, and not stored yet ([vendor coverage](vendor-monitoring-coverage.md)).

A device subscription, with Plexus at `192.0.2.10`:

```
telemetry ietf subscription 101
 encoding encode-kvgpb
 filter xpath /interfaces-ios-xe-oper:interfaces/interface
 source-address 192.0.2.21
 stream yang-push
 update-policy periodic 3000
 receiver ip address 192.0.2.10 57500 protocol grpc-tcp
telemetry ietf subscription 102
 encoding encode-kvgpb
 filter xpath /process-cpu-ios-xe-oper:cpu-usage/cpu-utilization
 stream yang-push
 update-policy periodic 3000
 receiver ip address 192.0.2.10 57500 protocol grpc-tcp
```

`update-policy periodic` is in hundredths of a second (3000: every 30
seconds). Set `source-address` to the address the host has in the
inventory, or the stream is refused.

**How the samples fit with the poll's.** The interface counters are the
device's 64-bit counters, the ones the poll reads, so a telemetry reading
and a poll reading are measured against each other: each rate runs from
the previous reading, whichever sent it. A sample is timed by the
message's timestamp, or by its arrival when the device clock is more than
five minutes off. On an interface the poll reads through the 32-bit
counters (no 64-bit counters on it), the two do not share a baseline and
rates are left empty when they alternate.

**Counters** (Settings > Syslog & Traps, since the receiver started):
messages received, unreadable messages, samples stored, messages on a path
Plexus does not read, messages from a source that is no inventory host,
messages dropped at a full write queue, open and refused streams.

### Metrics collected

Each poll writes these metric samples, which feed the charts, custom
dashboard panels and graph templates:

| Metric | Meaning |
|---|---|
| `cpu_percent`, `memory_percent` | CPU and memory use in % |
| `cpu_core_percent` | Each processor row's CPU use in % (label `cpu`), on a device with more than one |
| `memory_used_mb`, `memory_total_mb` | Memory in MB |
| `uptime_seconds` | Device uptime |
| `response_time_ms`, `packet_loss_pct` | Ping round trip and loss |
| `if_up_count`, `if_down_count` | Interfaces up, and down but not admin down |
| `vpn_tunnels_up`, `vpn_tunnels_down` | VPN tunnels |
| `route_count` | Routes in the global table |
| `if_in_errors_rate`, `if_out_errors_rate`, `if_in_discards_rate`, `if_out_discards_rate` | Interface errors and discards per second, one sample per interface from the second poll on. The raw counters are not sampled; their newest values are on the device page's Interfaces tab (Errors and QoS by interface, and each interface's detail) |
| `if_in_crc_errors_rate`, `if_in_broadcast_pkts_rate`, `if_out_broadcast_pkts_rate`, `if_in_multicast_pkts_rate`, `if_out_multicast_pkts_rate` | CRC / FCS errors, broadcast and multicast packets per second, per interface, when the device returns the counter. Charted in each interface's detail (errors, and a second chart of packets) |
| `module_down` | Hardware modules down (only when the poll read the module table) |
| `power_supply_down`, `fan_down`, `temperature_alarm`, `optic_level_alarm` | Power supplies down, fans down, temperature sensors and optics in alarm (each only when the poll read a table for it) |
| `poe_port_fault`, `poe_supply_down`, `poe_budget_high` | PoE ports faulty, PoE power sources faulty, PoE budgets at their threshold (each only when the poll read the table) |
| `bgp_peer_down`, `ospf_neighbor_down`, `eigrp_neighbor_down`, `isis_adjacency_down`, `ip_sla_down` | BGP peers, OSPF and EIGRP neighbors, IS-IS adjacencies down, IP SLA probes failing (each only when the poll read the table) |
| `ha_peer_down`, `ha_link_down`, `fhrp_group_down` | HA units or members down, HA links down, VRRP / HSRP groups down (each only when the poll read its tables) |
| `stp_topology_changes`, `stp_topology_storm` | Spanning tree topology changes counted at the poll over every instance read; instances in a topology change storm (only when the poll read the spanning tree) |
| `lacp_member_down`, `lacp_bundle_degraded` | Port-channel members out of their bundle; port-channels at their last member or none (only when the poll read the LACP table) |
| `ip_sla_rtt_ms`, `ip_sla_jitter_ms`, `ip_sla_loss_pct`, `ip_sla_mos`; `sensor_temperature_c`, `sensor_voltage_v`, `sensor_current_a` | Per IP SLA operation and per temperature, voltage or current sensor (labels `index`, `name`), with whole-host rule metrics such as `ip_sla_loss_max_pct` and `sensor_temperature_max_c` (see [IP SLA statistics and sensor readings](#ip-sla-statistics-and-sensor-readings)) |
| `qos_class_offered_bps`, `qos_class_post_bps`, `qos_class_drop_bps`, `qos_class_drop_pct`, `qos_class_queue_depth_bytes` | Per QoS class (labels `if_name`, `direction`, `policy`, `class`, `parent`): offered, transmitted and dropped bits per second, drop %, queue depth; `qos_drop_pct_max`, `qos_priority_drop_bps` per host. Cisco IOS / IOS XE, at the QoS reads only (see [QoS policy monitoring](#qos-policy-monitoring)) |
| `custom_<metric_name>` | A value of a [custom OID profile](#custom-oid-profiles) or a [REST poller](#rest-pollers) that applies to the host: the value read (`gauge`, `enum`) or its change per second (`counter`, from the second poll on), after its transform; a table's rows each with the label `row`. Only when the poll read it |

Interface traffic is stored separately per interface and shown on the
device detail page.

### Custom OID profiles

**Configure > OID Profiles** adds SNMP objects of your choice to the poll:
single values, whole table columns row by row, numbers, enumerated states
and text. A profile has a **Name**, **Vendor**, **Device Type**,
**Description**, **Assigned groups** and **Assigned devices**, and its
**OID Mappings**, a JSON list of at most 50 entries:

```json
[
  {"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "tcp_estab", "label": "TCP connections", "type": "gauge"},
  {"oid": "1.3.6.1.2.1.7.1.0", "metric_name": "udp_in", "label": "UDP datagrams in", "type": "counter"},
  {"oid": "IF-MIB::ifHCInOctets", "metric_name": "if_in_mbps", "label": "Inbound Mbit/s", "type": "counter",
   "table": true, "label_oid": "IF-MIB::ifName", "aggregate": "max", "transform": "x * 8 / 1000000"},
  {"oid": "1.3.6.1.2.1.2.2.1.8", "metric_name": "if_oper", "label": "Interface state", "type": "enum",
   "table": true, "enum": {"1": "up", "2": "down"}},
  {"oid": "sysContact.0", "metric_name": "contact", "label": "Contact", "type": "text"}
]
```

- `oid`: a dotted numeric OID (a leading dot is dropped), or the name of an
  object of an [uploaded MIB](#mibs-and-the-snmp-walk) (`ifHCInOctets`,
  `IF-MIB::ifHCInOctets`, `sysUpTime.0`), stored as its number. A single
  value is read with a GET, so name the instance (`.0` for a scalar). With
  `"table": true` the OID is a table column, walked: each row is a value
  of its own, at most 200 rows.
- `label_oid` (a table only): another column of the same table (such as
  `ifDescr` or `ifName`) whose value names each row. Without it a row is
  named by its index; two rows with the same name get their index after it.
- `metric_name`: 1 to 48 lower-case letters, digits and underscores,
  starting with a letter, once per profile. The value is stored as the
  metric `custom_<metric_name>`, so it never takes the name of a built-in
  metric.
- `label`: optional text, up to 100 characters, shown in the metric
  pickers and on the device page.
- `type`:
  - `gauge` (the default) stores the number read;
  - `counter` stores the change per second between two polls, from the
    second poll on (again after Plexus restarts or the counter resets; a
    32-bit counter that wraps is counted through the wrap);
  - `enum` stores the number and shows its name: `"enum": {"1": "up", "2":
    "down"}` (taken from the MIB when the OID is picked by name and the MIB
    names the numbers); a number the list does not name is shown as the
    number;
  - `text` keeps the text read (at most 255 characters) and shows it on the
    device page; it is no metric, so it is not in charts or alert rules.
- `transform` (a `gauge` or `counter` only): arithmetic on `x`, the value
  read (after the per-second rate of a counter), such as `x / 100`
  (hundredths to units) or `x * 8 / 1000000` (bytes per second to Mbit/s).
  Allowed: numbers, `x`, `+ - * / // %`, `**` with a number of at most 64
  as the exponent, brackets, and `abs`, `min`, `max`, `round`. Nothing else
  is accepted; it is never run as code. A value it cannot compute (a
  division by zero) is not stored.
- `aggregate` (a table only): what an alert rule compares, since a rule
  watches one number per device: `max` (the default, the highest row),
  `min`, `sum` or `avg` of the rows read.

A profile that breaks one of these rules, names an object no uploaded MIB
has, or is assigned to a device or group that does not exist is refused
with the reason (`400`); it is stored as validated. A user limited to some
inventory groups sees the profiles with no assignment and those assigned to
their devices or groups, naming only these.

**Which devices read a profile.** A profile with **Assigned groups** or
**Assigned devices** applies to those devices (the devices of an assigned
group, and each assigned device) only; a **Device Type** or **Vendor**
still narrows it. Otherwise a profile with a **Device Type** applies to
every device whose device type contains it, ignoring case (`cisco_ios` also
matches `cisco_ios_telnet`), as the built-in vendor OIDs match. Without a
device type, a profile with a **Vendor** applies to every device whose
built-in vendor OIDs (or the admin's vendor OID override) are that vendor,
ignoring case: `Cisco`, `Juniper`, `Arista`, `Fortinet`, `Palo Alto`,
`Aruba`, `APC`, or `Generic` for a platform with no entry. A profile with
none of them applies to every device polled over SNMP. The **Default** flag
of older profiles is no longer offered and changes nothing.

**What the poll does.** A device reads the entries of the profiles that
apply, in profile order (oldest first), at most 100, of them at most 10
tables; when two profiles name the same `metric_name`, the older one is
read. They are read after the health tables, in the poll's SNMP session and
timeouts: the single values 20 OIDs per GET, then each table column (and
its label column) walked, and only from a device that answered the poll's
first walks. An OID the device does not have, or a value of the wrong kind,
is skipped; a GET the device does not answer ends the custom read of that
poll, and a table walk that times out gives no rows that poll. None of it
marks the poll failed. A device polled by a [remote poller](remote-pollers.md)
gets its entries with the poller's work and is read there the same way.
Profiles are read from the database at most every 5 minutes, and at once
after one is created, changed or deleted.

**Where the values go.** Every number is a metric sample like the built-in
ones, with hourly and daily rollups; a table row's sample carries the label
`row` (its name). `custom_<metric_name>` is offered in the metric pickers
of alert rules (**Configure > Rules**), [baseline rules](#baseline-rules-configure--rules-kind-baseline-rules),
graph template items and dashboard panels (a table's rule option says
which row it compares, such as *highest row*). The device page's
**Overview** shows **Custom OID values**: the latest reading of each entry
and table row, text and enum names included, kept until the next poll that
reads the device.

### Device definitions

A **device definition** is a YAML file that says how one
kind of SNMP device is read: its CPU, memory and uptime objects, its power
supply, fan and temperature tables, and readings special to it. The poll
finds the definition by the host's device type. The
[Device definitions](device-definitions.md) guide lists every kind Plexus
recognises with what is read from it, and says how to add, test and share a
definition. The first one covers the
Fortinet FortiGate, and reads exactly what Plexus read from a FortiGate
before. Three more cover kinds of switch Plexus did not know: Dell
SmartFabric OS10 (`dell_os10`), Extreme Networks ExtremeXOS
(`extreme_exos`) and HPE Comware (`hp_comware`). Discovery recognises each
by the number its maker gave it, and the poll reads its CPU, memory,
power supplies and fans (and, on ExtremeXOS, the over-temperature
alarm). Three more cover Ruckus ICX switches on FastIron
(`ruckus_fastiron`), Huawei S series switches (`huawei_vrp`) and the
Ubiquiti EdgeSwitch (`ubiquiti_edgeswitch`). An EdgeSwitch is recognised
by its description and an object it answers, because Ubiquiti documents no
number for it, and its CPU is read only where it answers the standard
`hrProcessorLoad`. Three more cover routers: MikroTik RouterOS
(`mikrotik_routeros`), VyOS (`vyos`) and the Ubiquiti EdgeRouter on EdgeOS
(`ubiquiti_edgerouter`). Their CPU and memory are the standard
`hrProcessorLoad` and `hrStorage` objects, because none of the three
makers has objects of its own for them. A RouterOS router is recognised
by MikroTik's number and an answer to its version object, a VyOS router
by the number VyOS documents, an EdgeRouter by "EdgeOS" in its
description and an answer to Ubiquiti's model object. Each file's notes name the vendor MIB object behind every
number and what the vendor does not document; the
[coverage page](vendor-monitoring-coverage.md) lists the gaps.

Three firewall definitions read the device name, CPU, memory, interfaces,
uptime and current connections. On a certain match, discovery also reads
the model and software version, and the serial when available. The built-in
definitions use the following objects and show extra values under **Readings**:

- **Check Point Gaia** (`checkpoint_gaia`): allow the Check Point product
  ID and the firewall connection count (`fwNumConn`) in the SNMP view.
  Look for cluster role and health, VPN state by peer, temperature, voltage
  status and RAID states. Power, fan and temperature faults can raise alerts.
- **SonicWall SonicOS** (`sonicwall_sonicos`): allow the SonicWall ID and
  `sonicCurrentRAMUtil`. The IPsec count is for phase 2 associations, so
  one policy can appear more than once. Read each hardware sensor value
  with its unit. The cited MIBs give no pollable HA role.
- **WatchGuard Firebox** (`watchguard_firebox`): discovery recognises the
  Firebox X and XTM product families. Fireware reports current IPsec tunnel
  count and age, and FireCluster roles and health scores. Memory needs both
  `memTotalReal` and `memSysAvail`. The enterprise MIBs do not identify a
  standalone serial number.

These firewalls use the usual host availability and SLA checks. VPN and
cluster readings have no separate SLA. Table readings show up to 200 rows;
an absent peer is not evidence of a failed tunnel. The definitions include
invented walks for review and have not been verified on live appliances.

Four definitions cover UPSs and rack power strips of other makers than APC.
Their power state lands where an APC UPS's does: the status card on the
device page, the `ups_*` charts and rule metrics, and the UPS alerts (on
battery, battery, output, overload, battery temperature). The alarms a unit
reports itself raise one more alert, **UPS fault** (`ups_fault`), which
names them and clears when the unit stops reporting them.

- **Eaton UPS** (`eaton_ups`) and **Vertiv Liebert UPS** (`vertiv_ups`):
  read through the standard UPS-MIB (RFC 1628). On a Liebert card, enable
  **RFC-1628 MIB** in its SNMP settings. A depleted battery reads as low,
  bypass as an unprotected output, and the UPS's battery-bad alarm as
  "needs replacing". The serial number is not read.
- **Raritan PX power strip** (`raritan_pdu`): inlet voltage, frequency and
  power, and each outlet's power and on / off state. The strip has no load
  percentage: the overload alert follows the inlet current's upper critical
  threshold set on the strip.
- **Server Technology PRO power strip** (`servertech_pdu`): input cords,
  load (the most used cord), voltage, frequency, and each outlet's power and
  state. The output alert fires when every input cord is off. Cord,
  temperature sensor and fan status raise the power supply, temperature and
  fan alerts. Strips that answer only the older Sentry3 MIB are not read.

A power strip also stores `ups_input_power_w`, `ups_outlet_power_max_w`
(both usable in alert rules) and `ups_outlet_power_w` per outlet (label
`outlet`). None of the four reports CPU or memory. They are shown in the
UPS category, and have been checked against invented walks, not live units.

One definition covers a server's management controller, the **Supermicro
server BMC** (`supermicro_bmc`), from the MIB Supermicro publishes for it.
Discovery sets the type of a device that answers the BMC's firmware version
object, and reads the product name, the serial number and the firmware
version. The poll reads the interfaces and each power supply's state: a
failed supply raises the power supply alert. Under **Readings** it shows
whether the server is powered on, every sensor of the board (temperatures,
fans, voltages) as the text the BMC gives, the state of each RAID disk and
volume, the highest predicted failure count of the disks and the slowest
power supply fan. The MIB gives the sensors no unit and no state, so fans
and temperatures raise no alert of their own; it has no CPU or memory use
and no overall health. The definition is checked against an invented walk,
not a live server. Dell iDRAC, HPE iLO and Lenovo XClarity Controller have
no definition yet (see the [coverage page](vendor-monitoring-coverage.md)).

Three definitions cover wireless: **Ruckus SmartZone controllers**
(`ruckus_smartzone`), **Extreme wireless controllers** (`extreme_wireless`)
and **Ubiquiti UniFi access points** (`ubiquiti_unifi_ap`). Each reads the
name, the interfaces and the uptime, and feeds the
[wireless views](#wireless-access-points):

- Ruckus publishes an SNMP reference guide for SmartZone. The poll reads
  the serial number, the memory, and the counts of access points and
  clients as readings. The model and version are in a table a definition
  cannot address, the CPU is given as load averages only, and fan and
  temperature state exist as traps only: none is read. ZoneDirector has no
  definition, because its guide gives no instances, units or status values.
- Extreme Networks publishes a MIB package with the controller's modules.
  The poll reads the serial number, the version, and the counts of
  configured and active access points and of clients as readings. No model,
  CPU, memory or hardware object exists in the modules.
- Ubiquiti publishes the UniFi MIB module. The poll reads the model, the
  version and the clients of the access point. The module has no serial
  number, CPU, memory or temperature object, and its channel use objects
  have no unit: the total is kept as a reading of unknown unit.

The three are checked against invented walks, not live devices.

Three definitions cover printers and room sensor units: **printers**
(`printer`), the **APC NetBotz Rack Monitor** (`apc_netbotz`) and the
**Vertiv Geist environmental monitor** (`geist_watchdog`, also sold under
the Geist name). Each reads the name, the interfaces and the uptime:

- A printer of any maker that serves the standard Printer MIB is
  recognised. Discovery reads its model and serial number. Under
  **Readings** the device page shows its status, the level and capacity
  of each toner or ink supply and each paper tray, the lifetime count and
  what the printer itself reports as wrong. A low supply is information:
  it raises no alert. Add an alert rule on `custom_printer_supply_level`
  (the lowest level) if you want one. Levels are in the unit the printer
  uses (sheets, grams, percent): compare a level with its capacity. The
  standard MIB has no firmware version.
- An APC NetBotz Rack Monitor gives its model, serial number and
  firmware, each sensor's temperature and humidity and each contact
  input's state (a door switch, a leak rope). A sensor the unit itself
  holds in warning or critical raises the temperature alert, by the
  thresholds set on the unit. An open door or water is shown under
  **Readings** and raises no alert of its own: add an alert rule on
  `custom_netbotz_input_alarm` (3 is critical) for one. Temperatures are
  in the scale set on the unit.
- A Vertiv Geist monitor is recognised and monitored for reachability
  only. Vertiv gives its MIB as a download from the unit, which was not
  available, so its sensors are not read yet.

The three are checked against invented walks, not live units. Neither kind
has a map category of its own (see the
[coverage page](vendor-monitoring-coverage.md)).

Three definitions cover storage systems: **TrueNAS** (`truenas`), **NetApp
ONTAP** (`netapp_ontap`) and **QNAP NAS** (`qnap_nas`). Each reads the name
and the interfaces. What else is read depends on what the maker publishes:

- TrueNAS publishes its MIB file. The poll reads each pool's health and
  space and each drive's temperature into the NAS state a Synology unit has,
  shown on the device page, with the same alerts: a degraded or faulted
  pool, a pool nearly full and a hot drive. CPU and memory come from the
  standard objects its SNMP agent serves. The MIB has no model, serial
  number, version, fan or power supply object.
- NetApp keeps its MIB file behind a support sign-in. Its knowledge base
  names the objects for the size and use of each volume and aggregate: those
  are read into the same NAS state, and a volume nearly full raises the
  alert. Nothing else of ONTAP is read: no model, serial number, version,
  CPU, memory, disk or hardware state.
- QNAP offers its MIB file only as a download from the NAS. A QNAP NAS is
  recognised, and its CPU and memory are read where it serves the standard
  objects; its volumes, disks and hardware state are not read yet.

The definitions are checked against invented walks, not live systems. To
close the NetApp and QNAP gaps, the maker's MIB file is needed (see the
[coverage page](vendor-monitoring-coverage.md)).

Open **Monitoring > Configure > Device definitions**. Anyone with Monitoring
access can export a definition and expand **Used by** to see the devices
they can access. Only administrators can test or change definitions.

1. Choose **Add definition** to edit the example, **Import YAML** to open
   a UTF-8 file (64 KB maximum), or **Customise** to copy a built-in.
   Keep its `key` to replace it, or choose a new key for a separate definition.
   Use numeric OIDs. The definition is visible to other Monitoring users;
   credentials belong in the device's SNMP profile.
2. Select a **Test device** and click **Test**. The server reads the device
   directly with its SNMP profile, even for a device normally on a remote
   poller. Check the match, identity, CPU, memory, uptime, tables and special
   readings. Counters show raw counts. Readers that need poll history are
   listed separately. This saves no samples and changes no device or alert.
3. **Save disabled** checks the same format and limits as a shipped file.
   Correct any errors in the editor. **Enable** asks you to confirm the
   number of devices with the exact type or one of its aliases. Two enabled
   custom definitions cannot claim the same type. Custom matches take
   precedence over built-in definitions during discovery.
4. **Edit** keeps the key. Increase `revision` when you change the file.
   Saving an enabled definition applies your changes to subsequent polls.
   If another administrator saved first, copy your draft before reopening.
   Other server processes can take up to five minutes to see changes.

Upgrades keep custom definitions in the database. **Compare with built-in**
shows your copy against the installed version. **Disable** or **Delete**
the custom copy to restore the built-in. A file that needs a newer version
stays available for export but is skipped. Plexus allows 200 custom
definitions and 500 definitions in total.

What a definition reads lands where the same values of other devices do:

- CPU, memory and uptime are the host's ordinary metrics.
- Power supplies, fans and temperature sensors raise the alerts of
  [Power supplies, fans and temperature](#power-supplies-fans-and-temperature),
  one per item down. A state the definition does not list shows as
  `state <n>` and raises nothing.
- A special reading is a custom metric, charted and alerted on like an entry
  of a [custom OID profile](#custom-oid-profiles).

Your own settings come first. A **Built-in Vendor OIDs** entry you add for a
device type still decides its CPU, memory and uptime objects. The entries
of your OID profiles are read before a definition's readings, and an entry
with the same metric name replaces the reading. A host already at the
profile limits reads what its profiles say.

A definition that is not valid is not used at all. Plexus logs its name
with the line at fault, and the device type reads what it read without the
definition; every other definition and every other host are unaffected.

A host polled by a [remote poller](#remote-pollers) is read the same way:
the poller receives the definition's objects, tables and readings with its
work and checks them before it uses them. A poller too old to read a
definition's tables keeps the tables its own version has for the device
type; CPU, memory and the special readings are still read.

#### A support file for a device no definition fits

A device whose type stays `unknown` needs a definition nobody has written
yet. To help write one, an administrator opens the device's page and chooses
**Make support file**. The button is shown for a device of unknown type only.

Plexus reads a limited part of what the device reports over SNMP, with the
device's own SNMP profile: the system group, the entity, storage, processor
and sensor tables, and the subtree of the device's maker (the one its
`sysObjectID` names). It reads at most 4,000 rows. The file is at most
256 KB and a text value at most 255 characters. If the device stops
answering or a limit is reached, the window says that part of the walk is
missing.

Before anything is shown, private values are replaced by invented ones:

| What | Replaced by |
|---|---|
| IPv4, IPv6 and MAC addresses, in text, as binary values, and as a table index when the address is in the inventory or also appears as a value | `192.0.2.1`, `2001:db8::1`, `00:00:5e:00:53:01` |
| The device's name, the names of inventory devices, and anything shaped like a domain name | `device-1.example.com` |
| Serial numbers and asset IDs of the entity table, the inventory's serial number for the device, and any long token of capital letters and digits | `EXAMPLE0001` |
| The contact and the location, and any email address | `contact-1@example.com`, `Example location 1` |
| The SNMP community strings and SNMPv3 user names and passwords saved in Plexus | `example-community-1` |

One original always becomes the same invented value, so rows that refer to
each other still do. Numbers, states, model names and the maker's
`sysObjectID` stay as the device sent them, because a definition is written
from them. A value that is not text, an address or a MAC address is replaced
by zeros.

The window shows the whole file. **Read it before you save it**: Plexus
cannot recognise every private value. A name in a maker's own column that is
neither in the inventory nor shaped like a domain name, or an address used
only as a table index and unknown to the inventory, is left as it is.
A version made of four numbers looks like an address and is replaced.

**Save file** saves `plexus-support-walk.json` on your computer. **Discard**
drops it. Plexus does not store the file and sends it nowhere. The audit log
records that a file was made for the device, not what it holds.

The file has the layout of the walks Plexus tests its own definitions with
(`walk`, and an empty `identity` and `expected`), so whoever writes the
definition can test it against the file.

#### How a device is recognised

Discovery, the SNMP test and adding a device ask the device what it is: its
description (`sysDescr`) and the number its maker gave that kind of device
(`sysObjectID`). Plexus holds both against its built-in rules and the device
definitions, and says what it found, how sure it is and why.

| What Plexus found | What it says | What happens to the device type |
|---|---|---|
| The maker's number, or an object only that kind answers, fits one definition | **Looks like** *kind* | A device new to the inventory gets the type. A device already in it gets a suggestion |
| Only words of the description fit | **May be** *kind* **(not certain)** | Stays as it is; a suggestion |
| Two definitions fit equally well, or the description names one type and the maker's number another | **Could be** *kind* **or** *kind* | Stays as it is; you choose |
| Nothing fits | **Not recognised** | Stays `unknown` |

A description can be changed on the device, so a match on its words alone is
never applied for you. A type the built-in rules read from the description
stands as before.

**Your choice is kept.** A device already in the inventory, and a device
you add with a type you chose, keeps its type. When what it reports names
another type, the host panel in **Inventory** shows the suggestion with the
reason and two answers:

- **Set device type to** *kind* changes the type. Later discoveries leave it.
- **Keep** *type* dismisses the suggestion. It is not shown again unless the
  device later reports a different kind.

Changing the type needs the right to edit the host. If two people answer at
once, the second is told the suggestion is no longer open. Nothing is
suggested for an ICMP-only host or for a host a vendor source imported.

When you add a device by hand, Plexus asks it only if SNMP is enabled for
the host or its group and an administrator set or confirmed its address; a
device that does not answer in 5 seconds is added without a suggestion, and
the next discovery asks again. The discovery list marks an uncertain or
conflicting device under its type, and the SNMP test result has a
**Recognised** row.

### REST pollers

A **REST poller** (on **Configure > OID Profiles**, under **REST pollers**)
reads values from a JSON endpoint at each poll of the devices it is
assigned to, and keeps each as a metric `custom_<metric_name>`, exactly as
a [custom OID profile](#custom-oid-profiles)'s: for alert rules, baseline
rules, charts, graph templates, dashboard panels and the device page's
**Custom OID values**. Use it for a device or controller whose figures are
in an HTTP API and not over SNMP. Everyone with monitoring sees the
pollers (a user limited to some inventory groups: those of their devices and
groups, naming only these, and the last fetch only when all its targets are
theirs); creating, editing, deleting and testing one is for admins only,
because the poll sends the stored secret to the URL.

**The request.** At each poll Plexus sends `GET <URL>` with `Accept:
application/json`. `{address}` and `{hostname}` in the URL are replaced by
the device's address and name, so one poller reads the same API on many
devices (`https://{address}/api/v1/status`); a URL without them gives every
device the same answer, and is fetched once in 20 seconds and shared. Every
request passes the outbound address check (cloud metadata addresses are
always refused, and a private address only when `APP_SSRF_BLOCK_PRIVATE` is
set; see [webhooks.md](webhooks.md#outbound-address-check)), goes to the
address that check approved, follows no redirect, reads at most 1 MiB and
waits at most **Timeout (seconds)** (1 to 30, default 10). The TLS
certificate is verified unless **Verify the TLS certificate** is off.

**The secret.** **Secret** is sent in **Secret header** (`Authorization`
unless you name another, such as `X-API-Key`) exactly as typed, for example
`Bearer <token>`. It is stored encrypted and never shown again: the form
shows dots, which keep it; an empty field removes it. Changing the URL's
scheme, host or port, the header, the TLS check, or (for a URL with
`{address}` or `{hostname}`) the devices and groups asks for the secret
again, so it cannot be sent somewhere new without being typed. It is
removed from every error kept or logged.

**Value mappings** are a JSON list of at most 50 entries, each
`{"path": "$.system.cpu", "metric_name": "api_cpu", "label": "CPU", "type": "gauge"}`:

| Key | Meaning |
|---|---|
| `path` | Where the value is: `$` (optional), then `.name` or `["any name"]` for an object member and `[0]` for a list item (`[-1]` the last). One `[*]` reads every item of a list (or member of an object) as a row, at most 200 |
| `metric_name` | Lower-case letters, digits and underscores, starting with a letter, at most 48, once per poller; stored as `custom_<metric_name>` |
| `label` | Shown in the metric pickers and on the device page |
| `type` | `gauge`: the number (a JSON true / false is 1 / 0, a numeric text its number); `counter`: its change per second between two polls (from the second poll on; a drop is a reset); `text`: the text, shown on the device page, no metric |
| `label_path` | For a `[*]` path: where each row's name is inside the item (`name`); else the row is its index or member name |
| `aggregate` | For a `[*]` path: what an alert rule compares, `max` (default), `min`, `sum` or `avg` of the rows; a chart shows each row |
| `transform` | Arithmetic on `x` for a gauge or counter (`x / 1024`), as for custom OIDs |

**Which devices.** A poller applies only to the devices and inventory groups
it is assigned to (at least one). A device reads at most 10 pollers and 100
of their values, pollers in the order they were made, all at once. A metric
name a custom OID of the device already read, or an earlier poller, took is
skipped. Devices polled by a [remote poller](remote-pollers.md) are not
read: the secret stays on the central server.

**When it fails.** A refused address, a timeout, an answer that is not
2xx or not JSON adds no value and never fails the device's poll; a path that
finds nothing gives no value, so a rule on it neither fires nor resolves.
The list shows **last fetch ok** or **last fetch failed** with the reason
(kept in memory, since the server started). **Test** fetches a saved
poller's URL once for a device you pick and shows what each path found (a
counter's count, not its rate) without storing anything.

API: `GET /api/rest-pollers`, `GET /api/rest-pollers/{id}` (monitoring; the
secret is never returned, only `has_secret`); `POST /api/rest-pollers`,
`PUT|DELETE /api/rest-pollers/{id}` and `POST /api/rest-pollers/{id}/test`
(`{"host_id": 1}`) for admins.

### MIBs and the SNMP walk

**MIBs** (on **Configure > OID Profiles**) lists the uploaded MIB modules.
An admin uploads one with **Upload a MIB file** (one module per file, at
most 2 MB, SMIv1 or SMIv2 text as vendors publish it); its objects are then
found by name in the profile form's **Find an OID by name** (**Add** puts
the object in the mappings: a column as a table entry, an object with
named numbers as an enum), accepted by name in an entry's `oid` and
`label_oid`, and named in the walk. Uploading a module again replaces it.
The standard roots (`iso`, `internet`, `mib-2`, `enterprises` and the MIB-2
groups) are known; a module that hangs objects from another module's
object needs that module uploaded first: the upload says which parents it
could not find and leaves their objects out. Deleting a MIB leaves the
profiles as they are (they keep the numeric OIDs).

**SNMP walk** (admins) walks a subtree of one device from the Plexus
server with the device's SNMP settings (its own profile, else its group's)
and lists each OID, its value, the name of the uploaded MIB object it is
an instance of and, for an enum, the value's name: a way to find the OID of
a value to poll. Enter a numeric OID or a MIB object name and **Max rows**
(1 to 1,000, default 200). A device behind a remote poller may not answer
the server; walk it from where it is reachable with another SNMP tool.

### Hardware module health

The SNMP part of the poll also reads the operational state of a chassis's
modules (line cards, supervisors, sub-modules), so a module that failed,
or never came back after a reload, raises an alert even when its syslog
message was lost:

| Platform | Read |
|---|---|
| Cisco IOS, IOS XE, NX-OS, IOS XR | `cefcModuleOperStatus` (CISCO-ENTITY-FRU-CONTROL-MIB), names and models from ENTITY-MIB |
| Juniper Junos | `jnxFruState` (JUNIPER-MIB `jnxFruTable`), the FRUs that are modules (FPC, PIC, routing engine, control and fabric boards); not fans or power supplies |

Any other platform is not asked. A healthy chassis costs one SNMP walk per
poll; the names are read only for the modules that are down.

A module that is not working (Cisco: failed, missing, mismatched,
diagnostics failed, powered down, power denied, out of service for
temperature, firmware mismatch or download failure; Juniper: offline)
raises one `module_down` alert of its own, critical, with a message such
as `Slot 3 (LC-48X-EXAMPLE) is failed`, so a second module failing is a
new alert and a new notification. A module that is booting, in self test,
syncing, upgrading or in another passing state neither raises an alert nor
resolves an open one. A module an operator disabled or took offline is not
an alert. The alert is resolved (`auto-resolved`) at the first poll that
reads the module OK, disabled by an operator, or no longer in the table. A
poll that read no module table (SNMP off or timed out, a device without
the MIB) raises and resolves nothing; an empty module table resolves the
open module alerts at the third empty poll in a row (see
[Cost of the health reads](#cost-of-the-health-reads)).

Not covered: a module that leaves the table without ever reading not OK.
Stack members (CISCO-STACKWISE-MIB) and supervisor redundancy
(CISCO-RF-MIB) are the [HA and redundancy state](#ha-and-redundancy-state)
check. Per platform, see
[Hardware module health](vendor-monitoring-coverage.md#hardware-module-health).

### Power supplies, fans and temperature

The SNMP part of the poll reads the state of the power supplies, fans and
temperature sensors, so a failed supply or fan, or a hot sensor, raises an
alert without a syslog message or a trap:

| Platform | Power supplies | Fans | Temperature |
|---|---|---|---|
| Cisco IOS, IOS XE, NX-OS, IOS XR, ASA, FTD | `ciscoEnvMonSupplyState` (CISCO-ENVMON-MIB), else `cefcFRUPowerOperStatus` (CISCO-ENTITY-FRU-CONTROL-MIB) of the entities of class power supply | `ciscoEnvMonFanState`, else `cefcFanTrayOperStatus` | `ciscoEnvMonTemperatureState`, else the thresholds of the celsius sensors (CISCO-ENTITY-SENSOR-MIB `entSensorThresholdEvaluation`) |
| Juniper Junos | `jnxFruState` of the power FRUs (JUNIPER-MIB `jnxFruTable`, the same walk as the modules) | `jnxFruState` of the fan FRUs | Not read |
| Arista EOS | `entStateOper` (ENTITY-STATE-MIB) of the power supply entities | `aristaFanStateOper` (ARISTA-ENTITY-SENSOR-MIB) | `entStateAlarm` (ENTITY-STATE-MIB) of the celsius sensors |
| PAN-OS | `entStateOper` of the power supply entities | `entStateOper` of the fan entities | `entStateAlarm` of the celsius sensors |
| Fortinet FortiOS | `fgHwSensorEntAlarmStatus` (FORTINET-FORTIGATE-MIB) of the sensors named as a supply | the same, sensors named as a fan | the same, sensors named as a temperature |
| HPE Aruba AOS-Switch | `hpicfSensorStatus` (HP-ICF-CHASSIS) of the power supply sensors | the same, fan sensors | the same, temperature sensors |
| HPE Aruba AOS-CX | `arubaWiredPSUStateEnum` (ARUBAWIRED-POWERSUPPLY-MIB) | `arubaWiredFanStateEnum` (ARUBAWIRED-FAN-MIB) | Not read |
| Netgear managed switches (`netgear_prosafe`) | `boxServicesPowSupplyItemState` (NETGEAR-BOXSERVICES-PRIVATE-MIB) | `boxServicesFanItemState` | `boxServicesTempSensorState` |
| Dell SmartFabric OS10 (`dell_os10`) | `os10PowerSupplyOperStatus` (DELLEMC-OS10-CHASSIS-MIB) | `os10FanOperStatus` | Not read (the chassis temperature is a reading) |
| ExtremeXOS (`extreme_exos`) | `extremePowerSupplyStatus` (EXTREME-SYSTEM-MIB) | `extremeFanOperational` | `extremeOverTemperatureAlarm` |
| HPE Comware (`hp_comware`) | `hh3cDevMPowerStatus` (HH3C-LswDEVM-MIB) | `hh3cDevMFanStatus` | Not read |
| Ruckus ICX (`ruckus_fastiron`) | `snChasPwrSupplyOperStatus` (FOUNDRY-SN-AGENT-MIB) | `snChasFanOperStatus` | Not read (the chassis temperature is a reading) |
| Huawei S series (`huawei_vrp`) | `hwEntityPwrState` (HUAWEI-ENTITY-EXTENT-MIB) | `hwEntityFanState` | Not read |
| Ubiquiti EdgeSwitch (`ubiquiti_edgeswitch`) | `ubntPsuOperStatus` (UBNT-EdgeMAX-MIB) | Not read (the slowest fan's speed is a reading) | Not read (the hottest thermometer is a reading) |
| MikroTik RouterOS (`mikrotik_routeros`) | `mtxrHlPowerSupplyState` (MIKROTIK-MIB), one item; the backup supply's state is a reading | Not read (the two fan speeds are readings) | Not read (the two temperatures are readings) |
| VyOS (`vyos`) | Not read (VyOS documents no object) | Not read | Not read |
| Check Point Gaia (`checkpoint_gaia`) | `powerSupplyStatus` | `fanSpeedSensorStatus` | `tempertureSensorStatus` (CHECKPOINT-MIB spelling) |
| SonicWall SonicOS (`sonicwall_sonicos`) | No separate state | Sensor readings where reported | Sensor readings where reported |
| WatchGuard Firebox (`watchguard_firebox`) | FireCluster member hardware score only | No separate state | No separate state |
| Server Technology PRO power strip (`servertech_pdu`) | `st4InputCordStatus` per input cord (Sentry4-MIB) | `st4FanSensorStatus` | `st4TempSensorStatus` |
| Eaton UPS, Vertiv Liebert UPS, Raritan PX power strip | Not read (the unit's own alarms are the UPS fault alert) | Not read | Not read |
| Ubiquiti EdgeRouter (`ubiquiti_edgerouter`) | `ubntPsuOperStatus` (UBNT-EdgeMAX-MIB) | Not read (the slowest fan's speed is a reading) | Not read (the hottest thermometer is a reading) |

Any other platform is not asked. One alert per supply, fan or fan tray, or
sensor: `power_supply_down` (critical, as the power supply syslog rule),
`fan_down` (warning, as the fan syslog rule) and `temperature_alarm`
(warning or critical, as the device's sensor state or crossed threshold
says; warning where the device gives no severity, as on FortiOS). The
alert is resolved at the first poll that reads the item OK, turned off or
locked by an operator, or no longer in the table. An empty bay (not
present, empty) is not an item. A state on its way somewhere (unknown,
testing, initializing, a sensor that does not work) neither raises nor
resolves. A poll that read no table raises and resolves nothing; a table
read empty counts as "no items" only after three polls in a row (see
[Cost of the health reads](#cost-of-the-health-reads)).

Limits: a supply pulled from its bay leaves the table (its alert resolves);
FortiOS sensors are told apart by their names, as the MIB gives no type;
Juniper and AOS-CX temperatures are not read (no per-sensor state in the
MIB); Aruba Instant On and Netgear smart switches are not read. OPNsense
temperature is read over its API (see
[OPNsense firewall metrics](#opnsense-firewall-metrics)). Per platform, see
[Power supplies, fans and temperature](vendor-monitoring-coverage.md#power-supplies-fans-and-temperature).

### Optics

The SNMP part of the poll reads the alarm state of the transceivers' light
levels, so a fiber that is degrading raises an alert before the link drops.
The levels are judged by the thresholds the device holds for each optic
(the transceiver's own, or the ones configured on the device); Plexus sets
none:

| Platform | Read |
|---|---|
| Cisco IOS, IOS XE, NX-OS, IOS XR, ASA, FTD | `entSensorThresholdEvaluation` (CISCO-ENTITY-SENSOR-MIB) of the dBm sensors, with the severity and direction of the threshold crossed and the reading (`entSensorValue`) |
| Juniper Junos | `jnxDomCurrentAlarms` and `jnxDomCurrentWarnings` (JUNIPER-DOM-MIB), the receive and transmit power bits |
| Arista EOS, PAN-OS | `entStateAlarm` (ENTITY-STATE-MIB) of the sensors named as an Rx or Tx power sensor; the Arista sensor thresholds set this alarm state |
| HPE Aruba AOS-Switch | `hpicfXcvrAlarms` (HP-ICF-TRANSCEIVER-MIB), the receive and transmit power bits, for the transceivers with DOM |

One `optic_level_alarm` alert per optic sensor (Cisco, Arista, PAN-OS) or
per interface (Juniper, AOS-Switch): critical for an alarm (Cisco major or
critical threshold), warning for a warning (Cisco minor), with a message
such as `Te1/1/1 Receive Power Sensor (-31.2 dBm) is below its major threshold`
or `Optic on xe-0/0/1 is in a critical alarm (receive power low)`. It
resolves at the first poll that reads the optic back within its
thresholds, or no longer in the table (the optic removed). An optic on a
port an operator shut down is not an alert (an unlit port reads below its
receive thresholds): the port's `ifAdminStatus` and `ifOperStatus` are read
for the optics in alarm, from the table index on Juniper and AOS-Switch, and on the other
platforms from the sensor's entity up to its port (ENTITY-MIB
`entPhysicalContainedIn`, `entAliasMappingIdentifier`). An optic in a port
whose link is down (no cable, the far end off) raises no alert: the
interface check reports the link, and an optic alert already open stays
open until the light level is read back within its thresholds. Where a
device does not fill `entAliasMappingIdentifier`, the port is not found
and the optic alerts whatever the port's state.

On Cisco the threshold table is the one the temperature check falls back
to: on a device that has both, it is walked once per poll for both checks.
Polled backstop for the sensor traps that name no sensor type
(CISCO-ENTITY-SENSOR-MIB `entSensorThreshold*`, ARISTA-ENTITY-SENSOR-MIB
`aristaEntSensorAlarm`, HP-ICF-CHASSIS `hpicfSensorTrap`): the poll covers
the temperature sensors (Cisco celsius, Arista and PAN-OS celsius, the
AOS-Switch temperature sensors) and the optical power sensors (Cisco dBm,
Arista and PAN-OS Rx / Tx power, Juniper and AOS-Switch receive and
transmit power). Voltage, current, bias and other sensor types are not
polled.

Limits: ENTITY-SENSOR-MIB has no dBm type, so on Arista and PAN-OS an
optic is told by its sensor name; FortiOS, AOS-CX and Netgear optics are
not read. Per platform, see
[Optics and PoE](vendor-monitoring-coverage.md#optics-and-poe).

### Power over Ethernet

The SNMP part of the poll reads the standard POWER-ETHERNET-MIB (RFC 3621)
of the switches that implement it: Cisco IOS and IOS XE, Juniper, Arista,
FortiOS, AOS-Switch, AOS-CX, Netgear and any other SNMP platform without a
plan of its own (not NX-OS, IOS XR, the Cisco firewalls or PAN-OS). A
switch without PoE answers the tables empty and costs one walk of each an
hour.

- **Ports** (`pethPsePortDetectionStatus`): a port whose detection reads
  `fault` or `otherFault` raises one `poe_port_fault` alert (warning),
  such as `PoE port 7 (unit 1) is faulty`. A port with PoE disabled
  (`pethPsePortAdminEnable` false, or detection `disabled`) is not an
  alert; searching (nothing to power) and delivering power are OK. The
  MIB does not map a PoE port to its interface: it is named by its group
  (the stack member or module) and port number.
- **Power sources** (`pethMainPseOperStatus`, one per stack member or
  module): a source that reads `faulty` raises one `poe_supply_down`
  alert (critical): every powered device on it may lose power. A source
  that is off is not an alert.
- **Budget** (`pethMainPseConsumptionPower` against `pethMainPsePower`): a
  source that is on and uses as much of its nominal power as its usage
  threshold raises one `poe_budget_high` alert (warning, type
  `threshold`, the value is the percent used), such as
  `PoE power source 1 is using 372 W of 400 W (93%, threshold 90%)`. The
  threshold is the device's own `pethMainPseUsageThreshold` where it
  answers one, else 90%. It resolves once the use is below the threshold.

Each alert resolves at the first poll that reads the item OK, disabled, or
no longer in the table.

### BGP peers and OSPF neighbors

The SNMP part of the poll reads the state of the BGP peers and OSPF
neighbors of every SNMP-polled host except a UPS: the standard BGP4-MIB
and OSPF-MIB, and where the vendor has a peer table that also lists IPv6
peers, that table first:

| Platform | BGP | OSPF |
|---|---|---|
| Cisco | `cbgpPeer3State` (CISCO-BGP4-MIB, the peers of every VRF), else `cbgpPeer2State`, else `bgpPeerState` (BGP4-MIB) | `ospfNbrState` (OSPF-MIB) |
| Juniper Junos | `jnxBgpM2PeerState` (BGP4-V2-MIB-JUNIPER), else `bgpPeerState` | `ospfNbrState` |
| Arista EOS | `aristaBgp4V2PeerState` (ARISTA-BGP4V2-MIB), else `bgpPeerState` | `ospfNbrState` |
| Any other SNMP platform | `bgpPeerState` | `ospfNbrState` |

One critical alert per peer (`bgp_peer_down`) or neighbor
(`ospf_neighbor_down`), as the BGP and OSPF syslog rules, with a message
such as `BGP peer 192.0.2.1 (AS 64500) is active`.

- **BGP.** A peer not established is down. A peer an operator stopped
  (`neighbor ... shutdown`) is not an alert and resolves one. A peer that
  has never been established is not alerted: neither the device's
  established-transitions counter nor Plexus has seen it up, as for a peer
  configured ahead of its turn-up or a decommissioned one left in the
  configuration. Once a peer has been up it alerts until it is established
  again, shut down, or removed from the configuration. A suppression on
  `bgp_peer_down` silences a whole host. On Cisco software with
  `cbgpPeer3Table`, the peers inside a VRF are read without an SNMP
  context, and the message names the VRF
  (`BGP peer 192.0.2.1 (AS 64501, VRF blue) is active`).
- **OSPF.** Full and 2-way are healthy: two routers on a broadcast segment
  that are neither designated router nor backup stay in 2-way by design,
  and the neighbor table does not say the network type, so 2-way counts as
  healthy on every link. Any other state (down, attempt, init, exchange
  start, exchange, loading) raises an alert when a neighbor is in it at two
  polls in a row. A neighbor whose adjacency drops leaves the table, so a
  neighbor Plexus has seen healthy that is gone from the table is down too
  (`gone from the neighbor table`, also after two polls). It is remembered
  for 24 hours after it was last seen healthy; then its alert resolves.

Limits: OSPFv3 neighbors are not read, nor BGP peers in Cisco VRFs on
software without `cbgpPeer3Table` (only an SNMP context shows them
there).

Plexus keeps its memory of the peers and neighbors it has seen up in the
database: it is saved after a host's poll when it changed (and at most
once an hour for "last seen healthy" alone) and loaded at the first poll
after a start. A restart or an upgrade of Plexus changes nothing: a peer
that is down across it still alerts, and a neighbor that is gone keeps
its alert.

### EIGRP, IS-IS and IP SLA

The SNMP part of the poll reads the EIGRP neighbors, IS-IS adjacencies and
IP SLA probes the same way as the OSPF neighbors:

| Platform | EIGRP (`eigrp_neighbor_down`) | IS-IS (`isis_adjacency_down`) | IP SLA (`ip_sla_down`) |
|---|---|---|---|
| Cisco | `cEigrpPeerAddr` (CISCO-EIGRP-MIB `cEigrpPeerTable`) | `isisISAdjState` (ISIS-MIB), else `ciiISAdjState` (CISCO-IETF-ISIS-MIB) | `rttMonLatestRttOperSense` (CISCO-RTTMON-MIB) |
| Any other SNMP platform | Not read | `isisISAdjState` | Not read |

- **EIGRP.** The peer table lists the established peers only; a peer
  declared down leaves it. A peer Plexus has seen that is gone from the
  table is down (`gone from the neighbor table`) at the second poll in a
  row, remembered for 24 hours as for OSPF, such as
  `EIGRP neighbor 192.0.2.1 (AS 100) is gone from the neighbor table`.
  A peer is known by its VRF, AS and address, as its table handle changes
  when the adjacency forms again.
- **IS-IS.** Up is healthy; down, initializing and failed raise an alert
  at the second poll in a row; an adjacency seen up that is gone from the
  table is down as above. An adjacency is known by its circuit and the
  neighbor's system ID (named as `IS-IS neighbor 0000.0c00.0001`).
- **IP SLA.** The sense code of each probe's latest operation: `ok` is
  healthy; a timeout, no connection, a drop, an error or a result over
  the probe's own threshold raises an alert at the second poll in a row,
  critical for a probe that gets no answer, warning for one over its
  threshold, such as `IP SLA 10 (wan-primary, target 198.51.100.1) is timing out`.
  A probe that is not running (`rttMonCtrlOperState` not active) is not
  an alert; a probe removed from the configuration resolves its alert.

Limits: the memory of the neighbors seen is kept in the database and
survives a restart, as for OSPF. IPsec tunnels are read on their own, see
[Cisco IPsec tunnels](#cisco-ipsec-tunnels).

### IP SLA statistics and sensor readings

Besides the state checks above (`ip_sla_down`, `temperature_alarm`), the
SNMP part of every poll reads the numbers behind them and stores them as
series, charted on the device page's **Overview** (**IP SLA operations**
and **Sensors**, one line per operation or sensor, shown only when the
device has them) and open to [alert rules](#alert-rules-configure--rules-kind-metric-rules):

- **IP SLA** (Cisco IOS, IOS XE, NX-OS, IOS XR, ASA, FTD; CISCO-RTTMON-MIB):
  for each running operation the result of its latest operation. A UDP
  jitter operation gives the round-trip time (the average of its packets),
  the jitter (`rttMonLatestJitterOperAvgJitter`), the loss (packets lost
  either way or missing, over the packets sent) and the MOS of a codec
  operation; microsecond precision is converted to ms. Any other operation
  (ICMP echo, UDP echo, TCP connect, HTTP, DNS ...) gives its completion
  time as the round-trip time, and loss 0 when it completed (also over its
  threshold) or 100 when it timed out or failed. An operation stopped or
  not yet run is left out. At most 100 operations per device.
- **Sensors**: every temperature (°C), voltage (V, AC or DC) and current
  (A) sensor with status ok, its value scaled by the sensor's own scale and
  precision. Cisco: CISCO-ENTITY-SENSOR-MIB, else ENTITY-SENSOR-MIB
  (RFC 3433); any other SNMP platform (Arista, PAN-OS, HPE Aruba ...):
  ENTITY-SENSOR-MIB. At most 200 sensors per device.

| Series (labels `index`, `name`) | Rule metric (one per device) |
|---|---|
| `ip_sla_rtt_ms` | `ip_sla_rtt_max_ms`: the slowest operation |
| `ip_sla_jitter_ms` | `ip_sla_jitter_max_ms`: the highest jitter |
| `ip_sla_loss_pct` | `ip_sla_loss_max_pct`: the highest loss |
| `ip_sla_mos` | `ip_sla_mos_min`: the lowest MOS (use `<`) |
| `sensor_temperature_c` | `sensor_temperature_max_c`: the hottest sensor |
| `sensor_voltage_v` | `sensor_voltage_min_v`, `sensor_voltage_max_v` |
| `sensor_current_a` | `sensor_current_max_a` |

The rule metrics are also stored as series, so the rule **Test** replays
them. A rule fires on the device's worst item; the alert names the rule,
not the operation or sensor (the chart shows which). A poll that did not
read the table neither raises nor resolves a rule's alert. Remote pollers
read and send them too.

Limits: an operation or sensor is one series per name, so renaming an IP
SLA tag starts a new line. A device that answers the table empty is not
asked again for an hour (kept per server process). Not read: the ICMP
jitter table (an ICMP jitter operation gives its completion time and loss
only), Juniper and Fortinet sensor readings (no ENTITY-SENSOR-MIB), and
optical power (see [Optics](#optics)).

### Cisco IPsec tunnels

The SNMP part of the poll reads the active IKE and IPsec tunnels of Cisco
IOS, IOS XE, ASA and FTD hosts from CISCO-IPSEC-FLOW-MONITOR-MIB: the
peer address of each phase-2 tunnel (`cipSecTunRemoteAddr`), the peer of
each IKE SA (`cikeTunRemoteAddr`) and, when there are tunnels, their
octet and dropped packet counters (`cipSecTunHcInOctets` /
`cipSecTunHcOutOctets`, else the 32-bit `cipSecTunInOctets` /
`cipSecTunOutOctets`; `cipSecTunInDropPkts` / `cipSecTunOutDropPkts`).
The rows of one peer (one per phase-2 tunnel) make one peer.

The MIB lists the active tunnels only: a tunnel that failed and an idle one
whose security associations expired are both absent. So a peer missing
from the table is judged by why Plexus expects it:

| The peer | Missing from the table means |
|---|---|
| Destination of a tunnel interface with `tunnel protection ipsec` or `tunnel mode ipsec` (a VTI, always on) in the host's newest configuration backup | Down: `gone from the tunnel table` when it was seen up, `not established` when it never was |
| Seen up at an earlier poll, and its octet counters were moving at the last poll that saw it | Down: `gone from the tunnel table` (it vanished in use) |
| Seen up, its traffic had stopped before it went | Idle: `idle (its SAs expired with no traffic)`, no alert |
| A crypto map `set peer`, an IKEv2 profile's `match identity remote address`, an ASA `tunnel-group <peer> type ipsec-l2l`, never seen up | Idle: `idle (on demand, not seen up)`, no alert |

An on-demand crypto map tunnel with no interesting traffic is legitimately
down: it never alerts until it has been seen up, and once seen it alerts
only when it vanishes while carrying traffic. The configuration is read
from the stored backups (no SSH session of its own; a tunnel interface
that is `shutdown` is not expected); without a backup only the peers seen
up are known. A peer down is down at the second poll in a row (one poll
may catch a rekey), its status saying `IKE SA up without an IPsec SA` when
phase 1 is up and phase 2 is not. A peer seen up is remembered for 7 days
after it was last seen, in the database with the routing neighbors, so a
restart of Plexus changes nothing.

Alerts: one `vpn_down` alert per peer down (warning, dedup key
`<host id>:vpn_down:<peer address octets>`), such as
`IPsec peer 203.0.113.9 (interface Tunnel10) is gone from the tunnel table`,
resolved when the peer is up again, idle, no longer expected or no longer
tracked. Suppressions apply as to every poll alert.

The same read fills the poll's `vpn_tunnels_up` (peers up),
`vpn_tunnels_down` (peers down) and VPN details, so the `vpn_down` rules,
charts and dashboards keep working. When a host has both reads, the SNMP
read wins whenever it has a state for the host: it reads every poll, knows
the peers that vanished, and the SSH read (`show crypto isakmp sa`, `show
vpn-sessiondb summary`) lists IKE SAs only. The SSH read's per-host
`vpn_down` alert (`<host id>:vpn_down:status`) is then resolved. A host
whose agent has no such MIB, or none expected, keeps the SSH read.
**Collect VPN** off (`collect_vpn`) drops the SNMP state as well.

Traffic: each peer's rates since the previous poll are stored as metric
samples labelled with the peer (`{"peer": "198.51.100.1"}`):
`vpn_tunnel_in_bps`, `vpn_tunnel_out_bps`, `vpn_tunnel_in_drops_ps`,
`vpn_tunnel_out_drops_ps`, kept and rolled up as the other metric samples
and read with `GET /api/metrics/query?metric=vpn_tunnel_in_bps&host=<id>`.
No rate on a peer's first poll or across a counter reset.

On the device page, the **Interfaces** tab of an IOS, IOS XE, ASA or FTD
host lists its **IPsec peers** (when it has any): the peer, where the
backup configures it, its state at the last poll (up, down, checking for a
peer down at one poll, idle, with the detail), its tunnel count and its
traffic in and out.

Stopping tracking: a peer removed on purpose (a decommissioned site whose
VTI is still in the last backup, a peer seen up and gone for good) is
dropped with **Stop tracking** on its row in that list (shown to users
with `monitoring.write` and write access to the host, after a
confirmation naming the peer), or with
`DELETE /api/monitoring/hosts/{host_id}/ipsec-peers/{peer}`: it is
forgotten, its open alert resolves, and it is ignored (**Not tracked**),
even while still configured, until it is seen up again. `GET` on
`/api/monitoring/hosts/{host_id}/ipsec-peers` lists the peers tracked.

Limits: Cisco's ASA support list names the MIB for every ASA release;
users report it missing in multiple context mode. FTD runs the ASA engine
but Cisco documents no support for the MIB there; NX-OS and IOS XR have
no crypto MIB and are not read. A peer named by a host name in the
configuration, DMVPN spokes (no fixed destination) and a backup peer that
was never used are not expected. A failed on-demand tunnel whose traffic
had stopped before it failed is idle, not down. The read was built from
the MIB text and invented samples, not checked against a live device.

### HA and redundancy state

The SNMP part of the poll reads the state of failover pairs, redundant
supervisors and routing engines, stacks and HA clusters, so a pair or a
stack that has run degraded since a trap or a syslog message was lost
still raises an alert:

| Platform | Units and members (`ha_peer_down`) | Links (`ha_link_down`) | Gateway groups (`fhrp_group_down`) |
|---|---|---|---|
| Cisco ASA, FTD | `cfwHardwareStatusValue` (CISCO-FIREWALL-MIB) of the primary and secondary unit rows | the same, failover LAN interface row | Not read (no VRRP or HSRP) |
| Cisco IOS, IOS XE, NX-OS, IOS XR | `cRFStatusPeerUnitState` (CISCO-RF-MIB: the standby supervisor or stack standby); `cswSwitchState` (CISCO-STACKWISE-MIB) per stack member | `cswRingRedundant` (the stack is a redundant ring), `cswStackPortOperStatus` | `cHsrpGrpStandbyState` (CISCO-HSRP-MIB); VRRP |
| Juniper Junos | `jnxRedundancyState` (JUNIPER-MIB `jnxRedundancyTable`: routing engines, control boards) | `jnxVirtualChassisPortOperStatus` (JUNIPER-VIRTUALCHASSIS-MIB) | VRRP |
| Fortinet FortiOS | `fgHaStatsSyncStatus` per cluster member, the member count, with `fgHaSystemMode` (FORTINET-FORTIGATE-MIB) | Not read | VRRP |
| PAN-OS | `panSysHAState`, `panSysHAPeerState` with `panSysHAMode` (PAN-COMMON-MIB) | Not read | Not read (no VRRP) |
| HPE Aruba AOS-CX | `arubaWiredVsfMemberStatus` (ARUBAWIRED-VSF-MIB) per VSF member | `arubaWiredVsxIslOperState`, `arubaWiredVsxKeepAliveOperState` with `arubaWiredVsxDeviceRole` (ARUBAWIRED-VSX-MIB) | VRRP |
| Arista EOS, AOS-Switch, Netgear and any other SNMP platform | Not read | Not read | VRRP: `vrrpv3OperationsStatus` (VRRPV3-MIB), else `vrrpOperState` (VRRP-MIB) |

One alert per unit, link or group: `ha_peer_down` (critical), `ha_link_down`
and `fhrp_group_down` (warning), with a message such as
`Secondary unit (Failed) is in error`, resolved at the first poll that
reads it OK (or turned off by an operator, or no longer in the table).

- **Roles are not faults.** Active and standby, master and backup, primary
  and secondary, an HSRP router in listen are all healthy. A role that
  changed between two polls (a failover, a VRRP master that moved, a
  routing engine switchover) raises one `ha_role_change` alert per device
  (warning, type `event`) naming the changes, such as
  `HA role changed: Primary unit active -> standby; Secondary unit standby -> active`.
  A second change within the hour counts on the open alert; it resolves an
  hour after the last change.
- **No HA, no alert.** A standalone FortiGate, a PAN-OS firewall with HA
  disabled and an AOS-CX switch without VSX have no items. An ASA without
  failover reads its unit rows down with the detail `Failover Off` (the LAN
  interface: `not Configured`, ASA's wording): not an alert. A chassis that
  never had a standby supervisor reads its peer as disabled, a single
  switch reads its stack as not a redundant ring and its Virtual Chassis
  ports as down: these alert only once Plexus has seen the peer up, the
  ring redundant or the port up, and are forgotten (their alert resolves)
  7 days after they were last seen working. A modular chassis built for
  two supervisors is the exception: see the supervisor count below.
- **Gone.** A stack or VSF member, or a routing engine, that Plexus has
  seen working and that is gone from a table read completely is down
  (`gone from the table`), for the same 7 days.
- **Passing states.** A standby syncing, a member booting or electing, an
  HSRP router learning or speaking neither raises nor resolves. A VRRP or
  HSRP group in its initial state, a FortiGate member out of sync, a
  cluster with fewer members than it had, a PAN-OS peer whose state is
  unknown, a VSX ISL or keepalive out of sync or failed alert when seen at
  two polls in a row (a group just after its interface came up, a member
  resyncing after a change).
- **Gateway groups.** A group in its initial state alerts only while its
  interface is admin up (IF-MIB `ifAdminStatus`; the interface's name is
  read for the message) and the group is enabled (VRRP-MIB
  `vrrpOperAdminState`, VRRPV3-MIB row in service).
- **Stack ports.** A port down is "not connected or shut down": a cable
  pulled from a ring is told once per stack by the ring redundancy, not
  once per port end. A port the stack manager shut for a mismatch or
  errors is down.

Overlap with the module check: it reads the module entities of
`cefcModuleTable`, the stack members are chassis entities of
`cswSwitchInfoTable`, so a member down raises one alert. On Juniper, an
offline routing engine raises `module_down` (its FRU) and, when Plexus saw
it as master or backup, `ha_peer_down` (redundancy lost) too; a routing
engine pulled out (its FRU reads empty, not a module) raises only
`ha_peer_down`.

**Supervisor count.** A modular chassis with two supervisor slots is
expected to run with two supervisors. After each complete
[hardware inventory](hardware-inventory.md) read (every 6 hours, after a
module or restart event, at every poll while a component is missing, and
on **Refresh**), a host whose one chassis is a dual-supervisor model
(Catalyst 9400 `C9404R` / `C9407R` / `C9410R`, Catalyst 9600 `C9606R`,
Catalyst 4500-E `R` chassis, Catalyst 6500-E 6/9/13-slot and 6807-XL,
Nexus 7000 / 7700 and 9500) and exactly one supervisor module (its
description says "Supervisor" or its model has `-SUP`) raises one
`supervisor_redundancy` alert (critical), such as
`Only one supervisor in dual-supervisor chassis C9407R: C9400-SUP-1 JAE00000003 in Slot 3. ...`.
It resolves at the first read that lists two. It is state, not memory: it
does not need the standby to have been seen up (unlike the RF peer above),
does not lapse after 7 days, and a chassis that has run on one supervisor
since before Plexus monitored it alerts at its first read. A supervisor
pulled out counts until the inventory marks it removed (30 minutes
missing), so a standby still booting after a reload is no alert. Not
raised for a fixed or stackable switch, a StackWise Virtual or VSS pair
(two chassis, one supervisor each: a normal design), or a read that lists
no supervisor serial. To keep a chassis on one supervisor on purpose,
acknowledge the alert (it stays held until two supervisors are seen) or add
a suppression for metric `supervisor_redundancy`. A supervisor pulled from
a chassis whose standby Plexus saw up also raises `ha_peer_down` from the
RF peer, until that is forgotten. Gap: a quad-supervisor StackWise Virtual
pair down to three is not counted.

Limits: Arista MLAG (no public MIB), Juniper SRX chassis clusters, AOS-CX
VSFv2, AOS-Switch and Netgear stacking are not read (OPNsense CARP is read
over the source's API, see
[CARP pairs](opnsense-topology.md#carp-pairs)); a Cisco standby stuck in a cold
sub-state is passing, not down. The memory of what Plexus has seen
working (units and members seen OK, groups pending the two-poll rule,
roles, FortiGate cluster sizes) is kept in the database as for the
routing neighbors, so a restart of Plexus changes nothing: a peer that is
down across it still alerts, a member that is gone keeps its alert, and a
role that changed across it is reported. Per platform, see
[HA and redundancy state](vendor-monitoring-coverage.md#ha-and-redundancy-state).

### Spanning tree and LACP port-channels

The poll reads the layer 2 state of a switch from the standard MIBs, on
the shared rules of the other health reads (one walk of each column, a
device without the MIB walked once an hour, the memory kept in the
database across a restart).

**Spanning tree** (BRIDGE-MIB): per instance, the designated root
(`dot1dStpDesignatedRoot`), the root port, the topology change counter
(`dot1dStpTopChanges`) and the time since the last change, and the
switch's own bridge address. Read on Cisco IOS, IOS XE and NX-OS,
Juniper, Arista, HPE Aruba AOS-CX and AOS-Switch and Netgear. The default
context is the switch's spanning tree: the RSTP tree, the CIST of MSTP,
VLAN 1 of a Cisco switch running PVST+. On Cisco IOS and IOS XE each other
operational VLAN (CISCO-VTP-MIB `vtpVlanState`, the reserved 1002-1005 left
out) is read in its own context, `community@vlan` over SNMPv2c or the
context `vlan-<id>` over SNMPv3, one GET of the four scalars per VLAN, at
most **PVST+ VLANs read** of them (Settings > Monitoring, 16 by default,
lowest first).

| Alert | When | Severity | Resolves |
|---|---|---|---|
| `stp_root_change` (event, one per host) | the root bridge of an instance is another bridge than the one remembered, or the switch reaches the same root through another root port | warning | an hour after the last change |
| `stp_topology_storm` (one per instance) | the topology change counter rose by 5 or more at two polls in a row | warning | at the first poll it rose by less |

The root change message names the old and the new root, as MAC and
priority, with the inventory name of a switch whose own bridge address
Plexus has read, and says when this switch became, or stopped being, the
root. The first reading of an instance only remembers its root. A counter
that went back (a reload) starts the storm count over. The counter and the
storm count are kept in the database with the roots, so a storm open
across a restart stays open without a second storm event; a saved counter
older than three global poll intervals is not compared with (the first
poll after a long downtime only remembers it). Root changes and
storms are also written to the topology STP event list (Topology > STP
events), next to those of the topology STP scan.

Port roles and states are not alerted on: a port going to blocking or
discarding is what spanning tree does at any change, and whether it was
meant to is not in the MIB. The topology STP scan (Settings > Discovery)
records port state changes as events, and its root policies (an expected
root per group and VLAN) raise `stp_unexpected_root_election` when the
scan runs; the poll does not read those policies.

**LACP** (IEEE8023-LAG-MIB `dot3adAggPortTable`, three columns:
the aggregator the port is attached to, the actor and the partner LACP
state): read on every SNMP platform but the firewalls (Cisco ASA and FTD,
PAN-OS) and the APC UPS. A port is bundled when it is attached to an
aggregator and its actor state is in sync, collecting and distributing.

| Alert | When | Severity |
|---|---|---|
| `lacp_member_down` (one per member) | a port seen bundled is no longer: not attached, out of sync, not collecting and distributing, or its link down | warning |
| `lacp_bundle_degraded` (one per port-channel) | a port-channel that lost a member is down to its last member of two or more, or has none left | critical |

The message names the port-channel and the member from the interface
table, and the count: `Po1 member Gi1/0/2 is out of the bundle (link
down): 1 of 2 members active`. Both resolve when the member is bundled
again. A port never seen bundled raises nothing (a standby port, a member
of a static channel without LACP). A member shut by an operator
(`ifAdminStatus` down) is listed in the state as shut down and is not an
alert, and does not count as lost for `lacp_bundle_degraded`. A port taken
out of the channel (gone from the table) is forgotten; a member not seen
bundled for 7 days is forgotten too.

Each port-channel's active and known member counts are added to its row
of the poll's interface table, which the device's Interfaces tab shows
("1 of 2 members") and which the per-interface rule metric
`lacp_active_members` tests (for example below 2 on `Po*`).

Rule metrics: `stp_topology_changes` (topology changes counted at the
poll over every instance it read), `stp_topology_storm`,
`lacp_member_down` and `lacp_bundle_degraded` (counts of the items in that
state), and the per-interface `lacp_active_members`.

Settings (Settings > Monitoring): **Spanning tree health** and **LACP
member health** turn each read off; a read turned off walks nothing and
its open alerts resolve at the next poll. **PVST+ VLANs read** (0 to 256).

Limits: the OIDs and the LacpState bits were checked against the MIB
texts, not against a live device. MSTP instances other than the CIST
(IEEE8021-MSTP-MIB), the per-VLAN trees of NX-OS and of other PVST
platforms (Arista and Aruba run MSTP or RSTP by default), and the VLANs
beyond the cap are not read. Fortinet FortiSwitch has no device type of its
own (a FortiGate is not read for spanning tree). A static port-channel
(mode on) has no LACP state and is not watched. Meraki switches are read
over the Dashboard API, whose stored data holds the STP settings (RSTP on,
bridge priorities) but no root or port-channel state. Per platform, see
[Layer 2: spanning tree and LACP](vendor-monitoring-coverage.md#layer-2-spanning-tree-and-lacp).

### DHCP pool utilization

Plexus keeps the size and use of every DHCP pool it can read, raises an
alert when a pool is close to running out, and keeps a history of each
pool's utilization. DNS resolution latency and failures are covered by
the DNS [synthetic probes](service-monitoring.md#synthetic-probes), not
here.

| Source | How | Size and use |
|---|---|---|
| Cisco IOS / IOS XE host (`cisco_ios`, `cisco_xe`) | `show ip dhcp pool` in the SSH part of the poll: the same session as the VPN and route reads, every **CLI read interval** (`cli_poll_interval_seconds`), never a second session | Size = `Total addresses` less `Excluded addresses`, used = `Leased addresses` (Cisco's free count is total - (leased + excluded)) |
| Meraki appliance | `GET /devices/{serial}/appliance/dhcp/subnets` in each collection, one call per appliance network (the warm spare primary) | `usedCount` + `freeCount`, per subnet and VLAN |
| OPNsense firewall | The DHCPv4 ranges of the `config.xml` it downloads (ISC, Kea, Dnsmasq) with the leases it collects | The range's addresses; used = its leases that are not free, expired or released |
| Cato account | Each collection (with **Site and network configuration** or **Remote users** on): every site network range whose DHCP type is **DHCP range**, and every IPv4 VPN pool (the dynamic IP allocation ranges and the default remote user range) when the users were collected; stored as the scopes of the account's IPAM DHCP server, provider **Cato** (see [Cato topology](cato-topology.md#addresses-in-use-in-ipam)) | A site range's first to last address, used = that site's known hosts (DHCP leases, reservations, hosts seen in the last 7 days) and static hosts inside it; a VPN pool's network less its network and broadcast addresses, used = the connected remote users and SDP static IP allocations inside it |
| Appgate SDP collective, Cisco FMC, Palo Alto Panorama, Meraki client VPN | Each collection that read who is connected: every IPv4 VPN address pool (Appgate IP pools, FTD address pools, GlobalProtect pools of a box whose firewalls were all read, MX client VPN pools of a network whose clients were read); stored as the scopes of the source's IPAM DHCP server, provider **Appgate SDP**, **Cisco FMC**, **Palo Alto Panorama** or **Meraki** (see the [Appgate](appgate-topology.md#addresses-in-use-in-ipam), [FMC](fmc-topology.md#addresses-in-use-in-ipam), [Panorama](panorama-topology.md#addresses-in-use-in-ipam) and [Meraki](meraki-topology.md#addresses-in-use-in-ipam) guides) | The pool's range inside its network, else its network less its network and broadcast addresses; used = the connected users' tunnel addresses inside it (Meraki: the online clients inside it) |
| IPAM DHCP server (Kea, Windows, Infoblox) | The scopes each sync stores | The scope's total and used counts |

SNMP is not used for Cisco: CISCO-IETF-DHCP-SERVER-MIB is a draft-based
MIB most IOS XE releases do not implement, while the command answers on
every IOS / IOS XE DHCP server. A device that refuses the command (`%
Invalid input`) keeps its stored pools; one with no DHCP server has none.
Pools of more than 16,777,216 addresses (IPv6) are not tracked. Cato
reports no lease counts: a Cato range's use is counted from the hosts the
collection read (at most 1000 known hosts a site), and which addresses of
a VPN pool Cato hands out is not documented, so a pool's size is taken to
be its usable addresses (not checked against a live account; see the
[coverage matrix](vendor-monitoring-coverage.md)). Appgate, FMC, Panorama
and Meraki report no pool use either: it is counted from the connected
users the collection read, so a user it did not read (an Appgate user past
the 500 access details, the users of an FMC headend that did not answer)
counts as free.

**Levels** (Settings > Monitoring):

| Setting | Default | Meaning |
|---|---|---|
| DHCP pool monitoring (`collect_dhcp_pools`) | on | Off: the command is not sent, no pool is stored, and the open pool alerts of polled Cisco hosts resolve at their next poll (an open alert of a Meraki or IPAM pool stays until it is resolved by hand) |
| DHCP pool warning % (`dhcp_pool_warning_pct`) | 80 | Warning at or above |
| DHCP pool critical % (`dhcp_pool_critical_pct`) | 95 | Critical at or above |
| Critical under free addresses (`dhcp_pool_min_free`) | 5 | Critical with fewer free addresses, whatever the percentage; 0 turns it off |
| Smallest pool judged by % (`dhcp_pool_min_size`) | 8 | A smaller pool (a /29 or /30) is never judged on its percentage or free count: it is a warning only when it has no free address |
| DHCP pool hysteresis (`dhcp_pool_hysteresis_pct`) | 5 | A pool leaves a level only this many points below its threshold (and that share of the pool above the free floor), so a pool at the edge does not flap |

| Alert | When | Severity | Resolves |
|---|---|---|---|
| `dhcp_pool` (one per pool and level, key `dhcp_pool:<pool>:<level>`) | the pool enters warning or critical | warning / critical | when the pool leaves the level, or is no longer reported |

A Cisco pool's alert is a built-in check of the poll: raised (and counted
again) at each CLI read while the pool stays at its level, cleared by the
first CLI read that finds it lower or gone; a poll that did not read the
CLI changes nothing. Alert suppressions of the metric `dhcp_pool` apply. A
Meraki, OPNsense, Cato or IPAM pool alerts once per level it enters, through the
path of the collected entities: a monitoring alert on its inventory host
when it has one (a Meraki appliance or OPNsense firewall matched to a
host), otherwise straight to the notification channels; host or global
suppressions of `dhcp_pool` apply, and so does a topology mute of the
Meraki appliance. A pool seen for the first time at warning or critical
alerts at once.

The alert rule metric **DHCP Pool Utilization %**
(`dhcp_pool_max_utilization`) is the highest utilization of the host's
pools at a CLI read, for a rule of your own on Cisco hosts (for example a
lower threshold for one group). Per-pool rules do not fit the rule model;
use the settings above.

The pools are listed on **Capacity** (most used first, with a
history chart of the selected pool) and on the device detail page of a
host that has any. The history keeps a sample per read for the
monitoring **Retention** days. Known limits: lease churn (leases handed
out per hour) is not tracked; a pool of a Meraki appliance or IPAM server
that is gone from Plexus entirely (the organization removed) stays listed
with its last read time; ISC or Windows servers that are neither inventory
hosts nor IPAM DHCP servers are not read. The Cisco parser and the Meraki
and OPNsense shapes were checked against vendor documentation, not a live
device.

### Wireless access points

Plexus reads the access points (APs) of the wireless controllers it can
reach, keeps each AP's state, clients and channel use, and alerts when an
AP drops, a channel is busy or an AP is crowded. Controller-managed APs are
not inventory hosts: each is listed under its controller.

| Source | How | Per AP |
|---|---|---|
| Cisco AireOS WLC, Catalyst 9800 (IOS XE) | SNMP, in the poll of the controller host, every **Wireless read interval** (15 minutes by default) | AIRESPACE-WIRELESS-MIB `bsnAPTable`: `bsnAPName`, `bsnAPOperationStatus` (associated / disassociating / downloading), `bsnAPAdminStatus`, and on an inventory read `bsnAPModel`, `bsnAPSerialNumber`, `bsnAPLocation`; `bsnAPIfTable`: `bsnAPIfType` (band), `bsnAPIfPhyChannelNumber`, `bsnAPIfOperStatus` (radio on or off); `bsnAPIfLoadParametersTable`: `bsnAPIfLoadChannelUtilization`, `bsnAPIfLoadNumOfClients` per radio; CISCO-LWAPP-AP-MIB `cLLwappUpTime` (time since the AP joined) |
| ArubaOS mobility controller | SNMP, the same way | WLSX-WLAN-MIB `wlsxWlanAPTable`: `wlanAPName`, `wlanAPStatus` (up / down), `wlanAPUpTime`, and on an inventory read `wlanAPModelName`, `wlanAPSerialNumber`, `wlanAPLocation`; `wlsxWlanRadioTable`: `wlanAPRadioType` (band), `wlanAPRadioChannel`, `wlanAPRadioUtilization`, `wlanAPRadioNumAssociatedClients` |
| Ruckus SmartZone controller | SNMP, the same way, for a host whose device type is `ruckus_smartzone` | RUCKUS-CTRL-MIB `ruckusCtrlApTable`: `ruckusCtrlApName`, `ruckusCtrlApStatus` (1: online; the guide gives an offline AP no status), `ruckusCtrlApNumAssocClients`, and on an inventory read `ruckusCtrlApModel`, `ruckusCtrlApSerialNumber`, `ruckusCtrlApLocation`; `ruckusCtrlApRadioTable`: the band from the radio index, `ruckusCtrlApRadioChannel`, `ruckusCtrlApRadioStatsNumAssocClients`. No channel utilization: the guide gives the airtime objects no unit |
| Extreme wireless controller | SNMP, the same way, for a host whose device type is `extreme_wireless` | HIPATH-WIRELESS-HWC-MIB `apTable`: `apName`, `apSerialNumber` (the AP's key), `apState` (active / inactive), `apLocation`; `apStatsTable`: the stations of each connection mode, summed; `apRadioTable`, `apRadioStatusTable` and `apPerformanceReportByRadioTable`: the band, the channel and the channel utilization (in %) of each radio |
| Ubiquiti UniFi access point | SNMP, from the access point itself (device type `ubiquiti_unifi_ap`); no UniFi controller is read | UBNT-UniFi-MIB: the access point is listed as the one AP of its own host, up while it answers, with the stations and channel of its BSSs per radio (`unifiVapNumStations`, `unifiVapChannel`, `unifiVapRadio`, `unifiVapUp`). No channel utilization: the module gives its channel use objects no unit |
| Meraki MR | The Meraki collection, five organization calls and one per network with an RF profile in use (see [Meraki access points](meraki-topology.md#wireless-access-points)) | The device status, the clients online now, the channel utilization of each band over the last hour, the bands set to **Off** on the AP, turned off by its RF profile or down by their radio status |

**Which hosts are asked.** A host whose category is `wlc`, whose device
type is `cisco_wlc`, `cisco_wlc_ssh`, `cisco_xe`, `aruba_os`,
`ruckus_smartzone`, `extreme_wireless` or `ubiquiti_unifi_ap`, or that
answered the tables before. A Ruckus, Extreme or UniFi host is asked for
its own table only. For any other host the poll walks `bsnAPName` first, then
`wlanAPName`; a host that answers both empty is not a controller and is
asked again after 24 hours (an hour for category `wlc`). Model, serial
and location are walked every 6 hours and when a read lists an AP not
stored yet; the other columns at each read. Each walk may return up to
20,000 rows; one cut short (a timeout, the row limit) makes the read "not
read": nothing changes, and it is tried again after 5 minutes. On a
Catalyst 9800, an AP the controller lists is joined (the 9800 lists joined
APs only, and may not answer `bsnAPOperationStatus`).

**States.** `up` (joined), `down` (not operational, or listed down on
Aruba, or absent from a complete read after being joined), `disabled` (an
operator disabled it: `bsnAPAdminStatus` disable), `joining` (downloading
its image), `unknown`. The memory behind the rules (an AP seen joined, how
many reads in a row a radio was busy, which alert an AP is down under) is
the AP's row in the database, so a restart forgets nothing. An AP absent
from every read for 7 days is forgotten, and an AP that was disabled or
never joined is forgotten when it leaves the controller.

**Radios that are off.** A radio that is off shows as "2.4 GHz: off" and
has no utilization: the value its source may still report is left out of
**Busiest radio**, the history and the utilization alert.

| Source | A radio reads off when |
|---|---|
| Cisco | `bsnAPIfOperStatus` is down: an operator disabled the radio or its band, or it is not running |
| ArubaOS | its channel is 0. `wlsxWlanRadioTable` has no status column, so a radio turned off that keeps a channel shows as before |
| Meraki | a person set it to **Off** for that AP (**Wireless > Radio settings**), or the AP's RF profile turns its band off: the profile's band selection leaves the band out, for all SSIDs or for every enabled SSID, or the profile's radios do not transmit (the built-in profiles turn none off); or Meraki reports the radio down: disabled, switched off by its radio management, failed, or with no SSID to broadcast. That status is a beta read: without early API access, such a radio shows as before |

When the source does not say (a controller that does not answer
`bsnAPIfOperStatus`, a refused Meraki call), the radio shows as before.

| Alert | When | Severity | Resolves |
|---|---|---|---|
| `wireless_ap_down` (one per AP, key `<host>:wireless_ap_down:<MAC>`) | an AP that was joined is down or absent | warning | at the first read that lists it joined or disabled, or when it is forgotten |
| `wireless_ap_down` summary (key `<host>:wireless_ap_down:summary`) | **APs down for one summary alert** (5) or more APs of a controller go down in the same read: one alert naming the count and the first five, instead of one alert each (a controller uplink or a switch failure is one alert, not hundreds) | critical | when none of those APs is down any more |
| `wireless_channel_util` (one per AP) | a radio at or above **Channel utilization alert %** (80) at **Busy reads in a row** (3) reads in a row | warning | at the first read below |
| `wireless_ap_clients` (one per AP) | an AP with **Clients per AP alert** clients or more (0, the default: off) | warning | at the first read below |

The controller alerts are built-in checks of the controller host's poll:
suppressions, cooldown and acknowledgement work as for every poll alert.
A read without the radio load table keeps the utilization streak and its
alert. Meraki APs take the utilization and client rules once per
collection (their down state alerts through the [availability
tracker](#down-root-cause-of-collected-entities) and the Meraki alerts
already): delivered when the condition starts, as a monitoring alert on
the matched inventory host if any, else to the notification channels.

**Client search.** **Monitoring > Devices > Wireless clients**
(`/monitoring/devices/clients`, monitoring read) searches the Meraki wireless
clients; the search text is in the URL (`?q=`), and a blank search shows the
newest 200. Each row has the client, the AP it last used (its name opens the
AP's detail), SSID, network and VLAN, signal, failed joins over 24 hours with
the latest one, the switch and port it was found on, and when it was last
seen. **Not read** (failures), **Not reported** (signal) and **Not found**
(wired port) mean unknown, never zero; **None** means the failures were read and
there were none. An account limited to some inventory groups is told it
sees no Meraki clients.

The API behind it, `GET /api/monitoring/wireless/clients?query=&limit=`, lists the wireless clients (on an SSID) of the Meraki collection, found by MAC (any format), IP address, client name, AP name or port, newest first. Each carries the AP it last used (with that AP's state) and, when MAC tracking learned the MAC on a switch access port, that wired port. `signal_dbm` is the client's signal strength in dBm (rssi, the last hour's average) from Meraki's organization signal quality by client read (`wireless/devices/signalQuality/byClient`, beta, needs `wireless:telemetry:read`; collected with the wireless reads, so with **include wireless** on). A client missing from it, or an organization without early API access, shows empty (unknown, never 0), and a collection without a reading clears the old one. `failures` counts the client's failed `association`, `authentication` (802.1X or key) and `dhcp` steps over the `window_hours` (24) before `read_at`, with the latest failure in `last` (`step`, Meraki's `type` text, which says whether it was 802.1X, and `at`, UTC); it comes from each wireless network's failed connections read (`wireless/failedConnections`, needs `wireless:telemetry:read`; with **include wireless** and **include clients** on). Zeros mean the network was read and the client had no failure; `failures` empty means it was not read (option off, refused, or no wireless product on the network), so it is unknown. DNS failures are not counted, and a device that only ever failed and so is not in Meraki's client list is not listed. A Meraki client belongs to an organization, not a host: a caller limited to some inventory groups sees none. Controller APs (Cisco, Aruba) report client counts only, so they list no clients.

**Settings** (Settings > Monitoring): **Wireless access points**
(`wireless_health_enabled`, on; off: no read, and the controllers' open
wireless alerts resolve), **Wireless read interval** (`wireless_interval_seconds`,
900), **Channel utilization alert %** (`wireless_util_threshold`, 80),
**Busy reads in a row** (`wireless_util_consecutive`, 3), **Clients per AP
alert** (`wireless_clients_threshold`, 0), **APs down for one summary
alert** (`wireless_down_summary_min`, 5).

**Rule metrics** for alert rules on a controller host: `wireless_aps_down`
(APs down), `wireless_clients` (clients of all APs), and
`wireless_max_channel_util` (the busiest radio), at each wireless read.

**Where to see it.** **Monitoring > Devices > Wireless**: the controllers with their
AP and client totals, the AP table with state, clients, channel and
utilization per radio, filtered by controller and state (`?controller=`,
`?state=`, `?q=` in the URL), and under each AP's state why it is down or
busy: what the controller reports and since when, or the channel
utilization or client count against its threshold, and whether an alert is
open. A controller's name opens its device page. A row opens the AP's
detail, at its own URL (`?ap=<id>` on the Wireless tab or the controller's
device page): its state and why, its controller's device page, its alerts
(its own down, channel utilization and clients alerts by their keys,
`?subject_kind=ap&subject_ref=<id>`, not a search for its name),
its client and utilization history and its uptime and outages over 30
days. A controller's device page lists its APs. An AP that left its
controller can be forgotten (monitoring write access). A sample per AP and
read is kept for the monitoring **Retention** days, the state changes (the
uptime and outages) for the SLA retention.

**Cost.** A read of a Cisco controller is three walks (name, operation
and admin status) and six of the radio and join columns, plus three
every 6 hours; Aruba one plus six, plus three. A non-controller costs one
walk of each name column a day. Per AP and radio each walk returns one
row, so a controller with 1,000 APs is about 10,000 rows per read.

Not covered: rogue AP detection, interference (non-Wi-Fi utilization is
read from Meraki but not alerted), an AP map overlay on the topology,
Aruba Instant (virtual controller) and Aruba Central, AP software
versions. The band of an Aruba radio comes from `wlanAPRadioType` (6 GHz
is `dot11ax6ghz`); a controller that does not answer it, or answers
`dot11ag`, has it told from the channel number, and a 6 GHz channel then
reads as 2.4 or 5 GHz. The OIDs were
checked against the MIB texts (AIRESPACE-WIRELESS-MIB,
CISCO-LWAPP-AP-MIB, WLSX-WLAN-MIB, the radio types of ARUBA-TC,
HIPATH-WIRELESS-HWC-MIB, UBNT-UniFi-MIB, and for Ruckus the SmartZone
SNMP reference guide;
`wlanAPStatus` up(1) / down(2) from the values seen in vendor community
answers, not the TC text),
and the Meraki fields against the Dashboard API reference; nothing was
checked against a live controller or organization. Which AIRESPACE tables
a given 9800 release answers is not confirmed (Cisco documents
`bsnAPModel` and `bsnAPSoftwareVersion`; the load table is assumed); a
table it does not answer leaves its values empty.

### QoS policy monitoring

On Cisco IOS and IOS XE hosts the SNMP part of the poll reads the
statistics of every class of every QoS service policy
(CISCO-CLASS-BASED-QOS-MIB), so a voice or video class that drops packets
raises an alert before call quality complaints do. Each class is one row:
interface, direction (input / output), policy map, class map, and for a
nested (hierarchical) policy its parent policy and class, with, since the
read before:

- the offered rate (pre-policy bytes) and the transmitted rate
  (post-policy bytes), in bits per second;
- the drop rate (bits and packets per second), the drop % of the offered
  bytes, and drops for lack of buffers;
- the current queue depth (bytes) and queue discards of a class that
  queues, and the conformed / exceeded / violated rates of a class that
  polices;
- whether the class is a priority class (below).

**Where to see it.** On the device page's **Interfaces** tab, **Errors and
QoS by interface** names each interface's policies and its dropping classes;
an interface's detail lists its classes per direction, nested classes under
their parent class, with their state at the last read; selecting a class shows its history over the
page's time range (offered, transmitted and dropped rates, and the drop
%). **Monitoring > Capacity** lists the 20 classes dropping the most across
the devices you may read (**Top Dropping QoS Classes**).

**Alerts** (`qos_class_drops`, one per host, interface, direction and
class). A class alerts when its drops held at **QoS reads with drops**
reads in a row (`qos_drop_consecutive`, default 2):

- a **priority class** alerts at any drop, critical: a class with a
  `priority` (low latency) queue, or whose name matches one of the
  **Priority QoS classes** patterns (`qos_priority_classes`,
  comma-separated, `*` matches anything, case ignored; default
  `*voice*,*video*,*voip*,*rtp*,*realtime*,*real-time*,ef,ef-*,*-ef,ef_*,*_ef,*priority*,*llq*`).
  A real-time class that drops anything is a failure;
- another class alerts, warning, when its drops reach **QoS drop threshold
  (%)** of its offered bytes (`qos_drop_pct_threshold`, default 1) and at
  least **QoS drop minimum (bps)** (`qos_drop_min_bps`, default 8000, so
  a nearly idle class does not alert on a few packets);
- `class-default` drops under congestion are what a policy is for: they
  never alert unless **Alert on class-default drops**
  (`qos_alert_class_default`) is on, and the name patterns never make
  `class-default` a priority class.

The alert message names the class, its policy (and parent), the interface
and direction, the drop rate and its share of the offered rate. It
resolves at the first read where the class drops below its threshold, or
is no longer in the policies; a read with no rate for the class (its first
read, a counter that went back after a reload or `clear counters`), or one
where it still drops past its threshold while its consecutive-read count
builds again, keeps it as it is. Alert suppressions apply to the
`qos_class_drops` metric as to any other; a maintenance window does not
silence it (maintenance windows gate changes, not alerts). The consecutive-read counts
and the counters of the last read are kept in the database with the other
health memory (table `health_memory`): after a restart the first read has
its rates and an open alert carries on, neither resolved nor raised again.
A saved read older than three poll intervals (the longer of the QoS and the
global poll interval) is not used: the first read after a long downtime has
no rate rather than one averaged over the downtime.

**Alert rules.** Two whole-host metrics are available to alert rules
(**Configure > Rules**): `qos_drop_pct_max`, the highest drop % of
any class but `class-default` at the read, and `qos_priority_drop_bps`,
the drops of the priority classes in bits per second. They have a value
only at the polls that read QoS, so a rule's **consecutive** counts QoS
reads. Per-class thresholds are the built-in alert's settings: the
per-interface rule model (one value per interface) does not fit one value
per class.

**Cost.** The QoS read runs at most every **QoS read interval (s)**
(`qos_poll_interval_seconds`, default 300, 60 to 86400) per host, not at
every poll. The configuration tables (directions, the object tree, the
policy and class names, which queueing actions are priority: eight walks)
are read once and kept in the server process for an hour; they are read
again sooner when the set of service policies changes (the one column
walked at every read, `cbQosIfIndex`) or when the counters show a class
the cached configuration does not know. Each read then walks only the
counter columns used: five of `cbQosCMStatsTable`, two of
`cbQosQueueingStatsTable` when a class queues, three of
`cbQosPoliceStatsTable` when a class polices. A host with more classes
than **QoS classes per device** (`qos_max_classes`, default 200, 10 to
2000) reads the first ones (by interface, direction, policy and class
index) with GETs of just their counters, and the device page says how many
were left out. A configuration walk may return up to 20,000 rows; one cut
short reads nothing. A host with no service policy costs one walk of
`cbQosIfIndex` per read until its third empty read, then one an hour (see
[Cost of the health reads](#cost-of-the-health-reads)). With **QoS
monitoring** off (`qos_monitoring_enabled`, on by default) nothing is read
and the open `qos_class_drops` alerts resolve at each host's next turn;
the setting is global (there is no per-group switch: a group of fragile
devices can be given a longer poll interval instead, which also spaces its
QoS reads).

**History.** The per-class values are metric samples
(`qos_class_offered_bps`, `qos_class_post_bps`, `qos_class_drop_bps`,
`qos_class_drop_pct`, `qos_class_queue_depth_bytes`) labelled
`if_name`, `direction`, `policy`, `class` and `parent`, rolled up hourly
and daily like every sample, so the history outlives the raw samples. The
newest read of each host is kept in `qos_snapshots` for the device page.

Not covered: control plane policies (CoPP; their drops are policing by
design), NX-OS, IOS XR and ASA (not asked: their support of these tables
is not confirmed), other vendors (see
[QoS class statistics](vendor-monitoring-coverage.md#qos-class-statistics-queue-drops)),
DSCP marking validation, and Meraki or Cato traffic shaping (configuration
in their APIs, with no queue statistics). The OIDs and the index joins
were checked against the MIB text; nothing was checked against a live
device.

### Route table monitoring

A prefix withdrawn in silence black-holes its traffic long before an
interface counter shows anything. Plexus keeps the history of every
host's route table and alerts on the prefixes that matter
(`netcontrol/route_monitor.py`).

**Where the tables come from.** The table is the route capture the path
trace already reads: the full `show ip route` (or the platform's
equivalent, every VRF where the platform lists them) of the SSH part of the
poll, read every **Full route table interval** and at once when the summary
route count moves; the topology inventory collection; and the OPNsense
collection's routing table. A capture is stored only when it changed. Each
stored capture is read with the platform's route parser into one entry per
VRF and prefix (protocol, next hops with every ECMP path, administrative
distance and metric) and compared with the capture before it. Nothing is
copied per poll: the current table is the newest capture.

**History.** Every prefix added, withdrawn or changed (next hops,
protocol, distance or metric) between two captures is a row of
`route_changes` with its time and the route before and after, kept for
**Retention (days)** like the route captures. At most 5000 changes of one
read are stored, watched and default prefixes first. The device page's
**Routes** tab shows the current table (filter it, select a prefix for its
history), the recent changes and the net diff of the table over the last
hour, 24 hours, 7 or 30 days (a prefix back where it started is left out).

**Watched prefixes.** On the **Routes** tab, list the prefixes a device
must carry, for the device or for every device of its inventory group: a
prefix (`192.0.2.0/24`, `default` for `0.0.0.0/0`, `default6` for `::/0`),
its VRF (empty: the global table) and, optionally, the next hop it must
point to. Saving runs the rules on the device's newest table at once.

**Alerts** (raised on the server into the alert list and the notification
channels, held by an acknowledgement until they clear; a suppression on
the metric silences them):

| Alert | Metric | Raised | Resolved |
|---|---|---|---|
| A watched prefix missing (one per prefix) | `route_withdrawn` | Critical, at the first read without it | When it is back, or no longer watched |
| A default route lost (one per VRF) | `route_withdrawn` | Critical, when a default route in the previous read is gone (**Alert on default route lost**, on by default) | When it is back, or the setting is off |
| A watched prefix on another next hop (one per prefix) | `route_next_hop_changed` | Warning: not via its expected next hop, or (with none set) its next hops changed | When the next hop is back; with no expected next hop, also once the new one has held 24 hours |
| A mass withdrawal (one per device) | `route_mass_withdrawal` | Critical: **Mass withdrawal (prefixes)** (default 100) or **Mass withdrawal (%)** (default 20) of a table of at least **Smallest table judged by %** (default 10) routes withdrawn between two reads | When the table is back within those bounds of its size before, or after 24 hours |
| Route churn (one per device, an event) | `route_churn` | Warning, critical at five times the threshold: **Route churn alert (prefixes)** (default 50) prefixes changed in one read; not with a mass withdrawal | An hour after the last one |

Single changes of a full BGP table are history only: they never alert on
their own. A platform whose captures are not parsed (PAN-OS) gets the churn
alert from its route count. A capture cut at the path trace's size limit
(250,000 characters) is partial: only the prefixes in both reads are
compared, and a missing prefix raises nothing. The next-hop baselines and
the size of a table before a mass withdrawal are kept through a restart
(`health_memory`). **Route table monitoring** in **Settings > Monitoring**
turns history and alerts off.

Not covered: AS paths (the captures do not carry them, so no hijack or
AS-path anomaly detection), SNMP route tables (`inetCidrRouteTable` is not
walked; a host without an SSH read has no table), the route tables of
cloud and API sources (AWS, Azure and GCP route tables, Meraki and Cato
routes are read into the path trace's topology snapshots, not this
history), and PAN-OS tables (stored, not parsed). Per vendor:
[Route tables](vendor-monitoring-coverage.md#route-tables).

### Device restarts

Each poll compares the uptime it read (sysUpTime) with the host's last
stored poll that has one, so a device that reboots faster than the ping
down threshold, and sends neither a trap nor a syslog message, still
raises an alert:

- A restart is an uptime lower than the previous one by more than a
  minute (by any amount when the new uptime is under 5 minutes, so a
  second restart soon after the first is seen), or an uptime shorter than the time since the previous reading by
  more than 5 minutes (the device came up while polls were failing).
- sysUpTime wraps after about 497 days (2^32 hundredths of a second). A
  lower reading where the wrapped counter would be (the previous uptime
  plus the time since, less 497 days, within 10 minutes) is a wrap, not a
  restart.
- The time since the previous reading runs to when the uptime was read, so
  results a [remote poller](remote-pollers.md) sends late are compared as of
  their own times. A restart among them raises the alert with the newest one.
- Nothing is raised on a host's first poll, or when the poll read no
  uptime. The previous reading is searched among the host's last 20
  polls.

One `device_restarted` alert per device (warning, type `event`), such as
`Device or SNMP agent restarted about 2026-01-02 11:57 UTC (uptime 3 min, was 14400 min at the previous poll)`.
A second restart within the hour counts on the open alert; it resolves
an hour after the last restart seen (an acknowledgement holds it until
then, see [Alerts](#alerts)). Suppressions
apply as to every poll alert (a
[maintenance window](maintenance-windows.md) gates changes; it does not
mute alerts). The next poll also
reads the host's hardware components (a restart may follow a module swap).

sysUpTime is the SNMP agent's uptime: on some platforms an agent restart
on a device that kept running reads the same, hence "device or SNMP
agent". HOST-RESOURCES-MIB `hrSystemUptime` is not read.

A restart may also raise the trap rule `trap_device_restart` (coldStart,
warmStart) and the syslog reload rules: those are separate alert families
and stay independent, so one reboot can show as one alert in each.

### Flapping

A device that goes down and up again and again raises one **flapping**
alert instead of a new down alert and notice each time. It covers inventory
hosts (polled), the interfaces of polled devices, and the devices, links
(uplinks, circuits, peerings) and tunnels (VPN connections) that integrations
collect; not sites, services or certificates.

- **Start:** **Flapping after (changes)** changes between up and down
  (`flap_change_count`, default 4, 2 to 100, 0 turns it off) within
  **Flapping window (minutes)** (`flap_window_minutes`, default 30, 5 to
  1440), both in **Settings > Monitoring**. Going down is one change and
  coming back another. The down alerts before that are raised as usual.
- **Missed polls:** for a host, only an outage long enough to be reported
  down counts (**Host down after (polls)**, see
  [below](#host-down-and-unreachable-hosts)). Shorter misses raise no
  flapping alert and do not keep one going. An open one is not closed while
  the host is missing polls that are not yet reported.
- **While flapping:** the alert (critical; `host_flapping` or `topology
  flapping`) gives the number of changes. The open down alert is closed
  without a notice, and no down or recovery notice is sent for the item,
  also not by the Meraki or vendor alert feeds that report it down.
- **End:** once the item has not changed for the same number of minutes. If
  it is up, the flapping alert resolves and sends its recovery notice. If it
  is down, the flapping alert closes without one and the normal down alert
  is raised with its notice, also when it joins an [incident](#incidents).
- **Suppressed, muted or behind another:** a suppression of `host_down` or
  `host_flapping` on a host, or a mute of a collected entity (or a rule that
  leaves it unmonitored), raises no flapping alert; neither does an item
  that is down behind another that is down.
- **Acknowledge** keeps the alert and the hold. **Resolve** ends it: it
  takes the same number of new changes to start again. A collected device,
  link or tunnel that is still down or degraded when you resolve it gets its
  normal alert with one notice at the next check (within a minute), unless it
  is muted, not monitored or down behind another. No alert follows for one
  that was muted or not monitored then, also when it is still down or
  degraded after the mute ends or the rule is turned off: it alerts again only
  when it next gets worse (goes down or degraded after being up, or from
  degraded to down). One down behind another gets its alert at the collection
  that finds the other recovered and it still down. A polled device that is
  still down when you resolve it gets its down alert at the next check, with
  its notice also when it joins an [incident](#incidents); while it is
  suppressed or down behind another, that waits until it no longer is.

The changes are counted from the stored state history, so a restart of
Plexus changes nothing. A change between two polls or collections is not
seen: with polls 5 minutes apart, 4 changes need at least 15 minutes.

**Interfaces of polled devices** follow the same settings. The alert
(`interface_flapping`, warning; critical for a critical interface) names the
interface and the number of changes. While it is open, no down or recovery
notice is sent for the interface and it is left out of the down interface
alerts. When the interface has been quiet for the window, it resolves with a
recovery notice if the interface is up; if it is down, it closes without one
and the interface down alert is raised with its notice.

- Flapping alerts cover the ports that **Interface down alerts** counts (all,
  critical, or links between network devices), critical interfaces and
  monitored Cato Socket WAN ports. Suppressing `interface_flapping` or all
  of the port's down alerts prevents a new flapping alert.
- The alert ends without a notice if the port stops counting, is shut down by
  an operator or leaves the interface table.
- An operator shutting a port down or enabling it again is not a change, so
  doing it repeatedly raises no flapping alert.
- A device that is flapping itself keeps its own alert only. While a device is
  down or its interface table is not read, nothing about its ports changes.
- Alerts from SNMP traps, syslog rules and your own alert rules are separate
  and are not held back.

### Host down and unreachable hosts

A host whose poll fails (no SNMP, SSH or ping answer) is recorded as down
in the availability history. It is **reported down** once its last
**Host down after (polls)** polls in a row failed (`host_down_after_polls`
in **Settings > Monitoring**, default 2, 1 to 10). After each poll sweep
(the scheduled cycle, **Poll Now**, a re-poll after a trap) the server
looks at every host reported down, over the whole inventory, and decides
which of them is the cause:

- The graph is the inventory hosts joined by the neighbor links that
  neighbor discovery stored (CDP, LLDP and the links inferred from MAC
  address tables, in both directions). BGP and OSPF neighbors are not
  links here: a routing peer can be several hops away.
- A host's manual **Depends on** hosts (see below) are one more way in to
  it, like a link, but one way only: the parent does not get the host as
  a way in.
- A down host with at least one neighbor or parent that is up is a **root
  cause**.
- A down host whose neighbors and parents are all down is **unreachable
  behind** the root causes found by walking back through those down hosts
  (a walk stops at a root cause).
- A set of down hosts with no way in that is up at all (a whole site
  down) gets one root cause: a host with no manual parent in the set
  first, then the host with the most neighbors (the lowest host id on a
  tie); the rest are behind it. A host with no links and no parent is
  always its own root cause, so without neighbor discovery or manual
  dependencies every down host gets its own alert.
- A neighbor that is not down (up, never polled, awaiting confirmation)
  counts as up. A host down for fewer polls than the setting raises
  nothing yet but counts as down for its neighbors.

Example: `core-01` links to `dist-01`, which links to `acc-01` and
`acc-02`. When `dist-01` and both access switches stop answering,
`dist-01` still has an up neighbor (`core-01`): it is the root cause and
pages once, `Host is down since 2026-01-02 11:57 UTC; 2 hosts behind it are unreachable: acc-01, acc-02`.
The access switches get `Unreachable behind dist-01 (down)`. When
`dist-01` answers again but the access switches do not, they now have an
up neighbor: their unreachable alerts are resolved and each raises its own
`host_down` alert, with a notification.

| Alert | Raised for | Severity | Notified |
|---|---|---|---|
| `host_down` (type `status`) | a root cause; the message names up to 10 hosts behind it in its own group, then "and N more" | Critical | Yes |
| `host_unreachable` (type `status`) | a host unreachable behind a root cause | Info | No, and never escalated |

One alert per host and metric (dedup key `<host id>:<metric>:status`). An
open alert is written again only when its message changes (a host more or
less behind it). A host that answers again has both alerts resolved as
`auto-resolved (host answers again)`; a host whose class changed has the
other one resolved as `auto-resolved (root cause changed)`. Suppressions
apply as to every poll alert: a host suppressed for `host_down`, for its
own metric or for all metrics raises nothing and keeps its open alerts,
and it still counts as down in the graph (the hosts behind it stay behind
it). The **Devices** tab shows **Down** or **Unreachable behind**
`<host>` on the host's row, and the topology map's
[Status overlay](meraki-topology.md#status-overlay) marks both, with the
host's open alerts. This works the same for every vendor: it uses
only the poll result, the stored neighbor links and the manual
dependencies. A host unreachable behind another is still recorded down in
the availability history: uptime and SLA figures count it down.

**Depends on (manual dependencies).** A host with no discovered neighbor
(a firewall, a server, a device across a provider link) has no path in the
graph. In **Inventory > Edit Host > Depends on**, name the hosts it is
reached through (up to 20; several are redundant paths: all must be down).
In **Edit Inventory Group > Depends on**, name the hosts every host of the
group is reached through (a remote site behind one WAN router); a host
that names its own parents uses those instead, and a parent in the group
does not depend on itself. Sub-groups do not inherit a group's parents.
The API refuses a host depending on itself, an unknown host and any edit
that would make a cycle (a depends on b depends on a). For a user limited
to some inventory groups, an unknown host and one outside those groups get
the same answer, and a refused cycle names a host outside them only as "a
host outside your groups". The device page
shows what a host depends on (its own or its group's) and what depends on
it. API: `GET` / `PUT /api/hosts/{id}/dependencies`, `GET` / `PUT
/api/inventory/{group_id}/dependencies` (`{"parent_ids": [...]}`).

**Neighbors' alerts.** The alert correlation (**View Correlation** on an
alert) ties a dead device's host down alert to the alerts its neighbors
raise about it, both ways: a routing neighbor alert (BGP, OSPF, EIGRP,
IS-IS, HA peer; polled, syslog or trap) whose message or dedup key names
an address the dead host owns (management address, recorded interface IP
or stored interface address), and an interface alert (`interface_down`,
`interface_critical_down`, a per-interface `if_down` rule) on an interface
whose stored neighbor link leads to it. Only open alerts of hosts the
caller may read are listed.

**API-collected entities.** See [Down root cause of collected
entities](#down-root-cause-of-collected-entities) below: an entity matched
to an inventory host that is reported down is behind that host, and the
host's `host_down` message counts them (`; 3 collected entities are down
behind it`).

Limits:

- A host whose poll raises an error or times out stores no poll row (and
  is polled less often while it keeps failing), so it keeps its last
  availability state: the hosts behind it may then be reported as root
  causes themselves.
- A neighbor alert is tied only when its address or interface resolves to
  the dead host: a peer address no inventory host owns, or an interface
  with no stored neighbor link, is not tied. The link is shown in the
  correlation; the neighbor alerts are still raised and notified.
- An inventory host cannot depend on an API-collected entity (a cloud VPN
  connection, a Cato site): only on other inventory hosts.
- A host behind several root causes names those its walk back reaches.

### Likely cause of a site outage

A `host_down` alert also carries a likely cause when the host's **whole
site** stops answering, for every vendor. Plexus reads what it already has
and polls nothing extra: no ping goes to the site or to an ISP gateway, and
no paid outside service is needed. Meraki, Cato, Cisco Catalyst SD-WAN and OPNsense sites get the
same kind of cause on their own alerts; see
[Likely outage cause](meraki-alerts.md#likely-outage-cause) and
[Vendor monitoring coverage](vendor-monitoring-coverage.md). An OPNsense
firewall that is not a monitored inventory host and can no longer be connected
to alerts from its failed collections; see
[Likely outage cause](meraki-alerts.md#likely-outage-cause).

**Dark.** The site is dark when no polled host at it answers and no integration has read
one of its devices as up since. A device that has been dead for longer than polls are kept
does not change when the site is taken to have gone dark.

**The causes.** The alert's notice, its page and the API use these names:

| Cause | What it means | What it is based on |
|---|---|---|
| **Regional ISP outage** | Several sites in one area lost the same ISP at about the same time. | The count of comparable sites that lost that ISP; see [Regional ISP outage](meraki-alerts.md#regional-isp-outage). |
| **ISP link down** | One WAN link of the site is down and another still works, so the ISP's link is the likely fault. Integration sites only. | Which link is down and its ISP, the working link, tunnels that are down too, and whether the site's device still reports. |
| **Circuit degradation** | Loss or latency rose on a link just before it dropped. Integration sites only. | The loss and latency Plexus has stored for the link over the 24 hours before the drop, for Meraki uplinks, Cato WAN links and OPNsense gateways, whether a collection or a status read finds the drop. It needs an earlier reading to compare with and two raised readings in the 30 minutes before the drop: with fewer, or with collections further apart, it is not found. |
| **VPN or hub problem** | A tunnel is down while the site's links work. | The tunnel's peer and the links that work. Whether the far end is up is not read from any source yet, so the evidence does not say it. |
| **Power problem** | A UPS at the site ran on battery when the site went dark. | UPS on-battery alerts of the site's inventory devices. |
| **Unknown** | Nothing above fits, or the evidence is not enough to name one. | What was seen and what was missing. An unknown cause shows no confidence. |

Plexus takes the first cause that fits, in this order: power (unless the
site's own reading, taken after the drop, shows it online), regional ISP
outage, circuit degradation, ISP link down, VPN or hub problem, and circuit
degradation on a link that still reads as up. Otherwise the cause is
**Unknown**.

An inventory host's cause comes from its site alone: no link state, loss
history or tunnel state is read for it. So for an inventory host the cause
is only **Regional ISP outage**, **Power problem** or **Unknown**. An ISP
link, degradation or a VPN is never named for a host.

**UPS alerts when the alert is raised.** A Meraki, Cato, Cisco Catalyst SD-WAN or OPNsense site,
appliance or uplink alert takes the **UPS on battery** alerts of the inventory
devices at its site into account: the same devices as the re-check after the
site is back (see below). A UPS alert that was over before the connection was
lost does not count, nor does one last read more than two hours before it.
When the time of the drop is not known, only a UPS alert that is still open
and was read in the last two hours counts. A site that its own reading shows
online is not called a power problem.

**Confidence.** Confidence says how well the evidence holds up the cause:
**high**, **medium** or **low**. For every cause but a regional ISP outage, it starts from a level that depends on the cause, and each thing that is missing or speaks against the cause takes it down one level. A regional ISP outage takes its confidence from the count alone:

- Regional ISP outage: **low** with few sites, **medium** when the count is
  5 or more sites or half of the comparable sites, and **high** when both
  hold.
- ISP link down and VPN or hub problem start at **high**.
- Circuit degradation starts at **high** when the site's device still reports
  the link down, otherwise **medium**.
- Power problem starts at **medium**.

What lowers it:

- A WAN reading from before the drop, or more than an hour old, takes it to
  **low**; for a power problem an old reading takes it one level only. A
  reading with no time lowers it one level.
- The time the connection was lost is not known: one level.
- A working link that is degraded or losing packets now: one level.
- A tunnel down as well, when the cause is an ISP link: one level.
- No recent loss reading for the working link: one level.
- The site's device does not say whether it still reports: one level.
- A power signal that points the other way, or a steady link that went down
  with no rise in loss or latency: one level each.

An inventory host's cause is read when its alert is raised, so its reading
is never old.

**The evidence.** Each cause lists its evidence in plain words, with what
was found and what was not. Examples of what can appear: which link is down
and its ISP; that a link works; that a tunnel is down; that the site's device does not report; how many comparable sites lost
the same ISP and how close in time; that a UPS was on battery; and that loss
or latency rose before the drop. Whether other sites are down too is not
read yet, so the evidence says that it is not known. For a host the first
line is always that no polled device at its site answers.

**Why a cause can be unknown:**

- A site with one WAN link that goes dark on its own. A failed link, a failed
  device and a power cut look the same from outside, so the ISP is not blamed
  and the cause is **Unknown**.
- A site whose ISP is not known (no circuit record, no vendor name and no ASN
  match), or whose area is not known: it is not compared with other sites, so
  only its own evidence counts.
- No UPS alert and no regional count.
- For a Meraki or OPNsense site, a rise in loss or latency before the drop
  is not known. A Cato site
  has that history only when a full collection is the one that finds the
  drop.
- A cause that could not be decided within a few seconds: the alert goes out
  without a cause at all. For an inventory host the limit is 5 seconds.
- Nothing is decided for a host that is only unreachable behind another host:
  it gets no cause of its own.

**What can change after the site is back.** Some evidence arrives only once
the site is reachable again. For two hours after a site or device comes back,
Plexus reads the **UPS on battery** and **Device restarted** alerts of the
inventory devices at that site: the source's own devices there, and any
device placed at the same Geolocation site. A UPS that is only in the same
inventory group is not found. A collected site with no placed device of its
source is taken to be the Geolocation site of the same name.

- A UPS on battery during the outage, in the two hours before it, or first
  found within 15 minutes after the site came back (a UPS there often cannot
  be read while the site is dark): the cause becomes **Power problem**,
  whatever it was.
- A device that restarted during the outage, and nothing else: an
  **Unknown** or missing cause becomes **Power problem** with **low**
  confidence. A cause already known stays, since a restart can be planned.
- What was thought at the time stays in the evidence, and in the alert's API
  answer as `thought_at_the_time`.
- No second notification is sent.
- The alert's cause is only decided again from stored alerts, so a Plexus
  restart changes nothing.
- A WAN uplink's alert is decided again the same way once the link is back.
- Later sites joining raise the count of an open regional alert, and its
  cause is replaced by **Regional ISP outage** with the new count and
  evidence. The count does not go down as sites recover. An open alert with
  another cause is replaced the same way when a regional outage is found for
  its site, except a power problem, which stays. An open host down alert with
  no cause gets one once its whole site is dark. No second notification is
  sent.
- When an open alert changes to **Regional ISP outage** from another cause, or
  from none, it keeps the earlier one as `thought_at_the_time` (empty for
  none), and the alert's page shows it. Later rises in the count keep that
  first one.

**Limits.**

- The cause is on the alert's own page, not in the lists of alerts. Down
  summaries and incident notices do not list it.
- An alert raised when flapping ends reads the last full collection, which can
  be older than the drop. The time of the drop is not passed, so the cause may
  describe the site as it was before.
- A firewall that cannot be reached is not read, so losing the whole site
  raises no alert from it and no cause.

**What to fill in for better answers.**

- **Site.** Set the **Site** on each inventory host, or put it in a rack of a
  site, or pin it on a floor plan of a site. Those are used in that order;
    only when none is set does a circuit whose ends all name one site place the
  host. A host with none gets no cause. For an integration alert, the Site,
  rack or pin of the device's inventory host counts the same way; a circuit
  does not place it. See [Device model](device-model.md) and
  [Floor plans](floor-plan.md).
- **Circuit.** An active circuit record with its termination on the
  appliance's inventory host and on an interface such as WAN 1 names that
    link's ISP. For OPNsense, the gateway or its interface is matched. A circuit
  tied only to a location does not name an uplink's ISP. For an inventory
  host's site, a termination at the Geolocation site is enough, device and
  interface not needed: its circuit's provider is one of the site's ISPs for
  the regional comparison. See [Terminations](circuits.md#terminations).
- **Address.** A link's public address gives its owner when no circuit and no
  vendor name gives the ISP, through the ASN database set by
  `APP_FLOW_ASN_DB`. Without it a network number stays unknown and so does an
  ISP nobody else named.
- **Position.** The regional comparison places a site by its latitude and
  longitude, not by its street address, so fill in **Latitude** and
  **Longitude** on the Geolocation site. An inventory host's site without
  them is not compared. For an integration site, a device counts at the
  Geolocation site of its Site, rack or pin, when that site has coordinates;
  else the coordinates the vendor gives are used. A Cato site with only a city
  is compared only with sites in that city, and an OPNsense firewall with no
  site record has no location until it has a Site, rack or pin.
- **UPS and restart alerts.** For an inventory host's alert, they count for
  devices at the same site: its Site, rack or pin, or a circuit at it. For an
  integration alert, they count for the source's own devices at that site, and
  for devices at the same Geolocation site by Site, rack or pin. A UPS in the
  same inventory group alone is not found.

An alert names no host outside its own host's group: another one is "a UPS
(or a device) at the site". An alert with no inventory host of its own names
none.

### Health reasons

Each inventory host has one answer to "what state is it in, and why",
worked out on the server (`netcontrol/host_health.py`) from what the other
checks on this page already found. Its **reasons** are its open problems,
worst first:

| Kind | What it is |
|---|---|
| `host_down` | The host is down and is the root cause ([Host down and unreachable hosts](#host-down-and-unreachable-hosts)) |
| `host_unreachable` | The host is unreachable behind the named down hosts (only the names of hosts in your groups) |
| `vendor` | An APC UPS or Synology NAS state in fault (on battery, battery or disk problem, ...), judged from its newest state |
| `interface_down` | A [critical interface](#critical-interfaces-and-per-interface-rules) the newest poll reads down |
| `alert` | Any other open alert: what was measured (`value`), against what (`threshold`), since when, and the rule that raised it |
| `sla_missed` | An SLA target at warning level or breached |
| `certificate` | A certificate on the host expiring, critical or expired |
| `probe` | A synthetic probe of the host that is down, slow or whose certificate expires |
| `service` | A service down or degraded that the host, one of its interfaces or one of its probes is a member of (only a service you may read) |

A reason with an open alert carries that alert's facts (`alert_id`,
`metric`, `value`, `threshold`, `rule_id`, `rule_name`, `acknowledged`);
the alert of a thing with its own reason (a probe's alert, the critical
interface alert, the SLA alert) is merged into that reason, so each problem
is listed once. `subject` names what is behind the reason
(`{"type", "id", "name"}`: an interface, an SLA target, a certificate, a
probe, a service or a vendor condition).

The host's **state** is `down` or `unreachable` first, else `critical` or
`warning` by its worst reason, else `ok` (an `info` reason is listed and
leaves the host `ok`). With it come the open alert counts (`alerts_open`
unacknowledged, `alerts_acked` acknowledged but not cleared), whether a
suppression covers the host (`suppressed`, or the `suppressed_metrics`;
a maintenance window that silences alerts counts) and
the names of the maintenance windows in effect for its group.

`GET /api/monitoring/hosts/{host_id}/health` returns all of it. The latest
poll rows of `GET /api/monitoring/polls` and the Dashboard's
`device_health` carry a `health` summary per host: `state`, `top_reason`
(the first reason, or null), `reason_count`, `alerts_open`,
`alerts_acked`, `suppressed` and `maintenance`. The list reads a fixed
handful of statements whatever the number of hosts. Each alert of
`GET /api/monitoring/alerts` carries `reason`, the facts of its own reason
line, and `rule_name`.

Plexus also keeps when a device's health changed. At the end of each poll
sweep it compares the state of every polled device with the last one it
stored and, when they differ, stores the change with the top reason at that
moment (`host_health_transitions`). Polls that find the same state add
nothing, and neither does a restart; a new top reason at the same state is
not a change. A change is seen at the next sweep, so its time is that of the
sweep. Devices Plexus does not poll (monitoring mode **Source** or **Off**,
an address awaiting confirmation) have no changes stored. They are kept as
long as the SLA history (400 days by default; `sla_retention_days`).

The device page's **Overview** shows them as **Health over the last ...**,
one bar over the time range chosen at the top of the page (1 hour to 30
days, ending now): each stretch is coloured by the state the device was in (**OK**,
**Warning**, **Critical**, **Unreachable**, **Down**) and holds the top
reason it began with on hover. The bar opens with the state the device was
in just before its left edge, so a day that starts in the middle of an
outage starts red. **No history** is time before the first stored change
(or the whole bar, when none is stored yet); **Not tracked** is time after
the device left polling (monitoring mode **Source** or **Off**, an address
awaiting confirmation, or polling turned off for Plexus), as no
change is stored then and its last state is not drawn as still holding.
`GET /api/monitoring/hosts/{host_id}/health-history?hours=24` returns it
(`monitoring` feature, follows the host's object scope; `404` for an
unknown host or one outside it; `hours` 1 to 720): `start`, `end`,
`polled`, `tracked_until`, `state_at_start`, `reason_at_start` and
`changes` (`at`, `old_state`, `new_state`, `reason`). A reason that names a
service you may not read (every member on a host in your groups) keeps its
kind and severity and loses the service's name.

The [Dashboard](dashboard.md)'s **Network Health** panel draws the same
history for all the devices you may read: the percentage healthy now and over
time. `GET /api/monitoring/health-trend?hours=24` returns it. Its **Site
Health** and **Device Type Health** panels draw the roll-up below by site and
by device type, with each one's trend and flagged devices.

The same history rolls up by inventory group, by site and by device type.
`GET /api/monitoring/health-rollup?by=group&hours=24` (`by` is `group`,
`site` or `device_type`, `hours` 1 to 720; `monitoring` feature) returns one
bucket per group, site or device type, worst first: `hosts`, `current` (devices per state now: `ok`,
`warning`, `critical`, `unreachable`, `down`; `unknown` is a device with no
change stored yet), `worst` (the worst state now),
`seconds` (device time in each state over the window) and `share` (those as
a percentage of the device time whose state is known; null when none is),
`points` (the bucket's trend, as the network health trend's) and `flagged`
(the devices not `ok` now, worst first: `host_id`, `hostname`, `ip_address`,
`state`, `since`, and the `reason` stored when the state began, a service you
may not read unnamed).
A device with no site is one bucket named **No site**. A device type's bucket
has the stored type, such as `cisco_ios`, as its `id` and `name`. A device counts from
its state at the start of the window, or from its first stored change, and
only while Plexus polls it: a device in monitoring mode **Source** or
**Off**, or with an address awaiting confirmation, is left out. You see only
the devices of the groups and sites you may read, so a bucket's counts and
its worst state are those of your devices, not the whole group's.

#### What to check

Every alert type, built-in syslog and trap rule and built-in poll check
has an entry in one server catalog (`netcontrol/alert_guidance.py`): what
it means, its likely causes, what to check next and the device page tab
that shows it. The alert page shows it as **What to check**, and each
reason in the device page's health header opens it. The alert detail and
each reason of the host health answer carry it as `guidance` (`{key,
title, description, causes, checks, tab}`); each alert of the list carries
`guidance_key`, an entry of `GET /api/monitoring/alert-guidance`. The MCP
`list_alerts` tool gives each row a `guidance_key` and each page a
`what_to_check` map of those entries.

#### Run the show commands of an alert

The alert page of a device has a **Show commands** section for users with
the `jobs` feature. It lists the read-only commands that collect the
evidence of this alert on this device type: CPU processes for a CPU alert,
the interface and its optics for a link alert, the BGP summary and routes
for a lost peer, and in most cases the device's log last. An alert about one
interface puts its name in the command.

**Run Show Commands** (needs `jobs.write` and write access to the device)
signs in with the **Credential** chosen, or the **Default Credential**, and
runs them. One run of an alert goes at a time. Each run stays in the list
with its time, who ran it and its status; **View Output** shows what the
device answered. The output is kept as long as the alert and deleted with
it. Secrets in it are masked as in
[Show commands](command-runner.md#reading-the-output).

Only commands on the device type's
[allow list](command-runner.md#what-may-be-sent) are sent, never in
configuration mode. The section says so when there is none: the alert is
about something no show command answers (a device down, a certificate), or
the device has no command line.

**When the alert is raised.** The state that raised an alert is often gone by
the time someone looks. Turn on **Settings > Monitoring > Alerting and
escalation > Run show commands when an alert is raised**
(`alert_commands_on_raise`, off by default) and Plexus runs them itself for
each new alert, at least as severe as **Run them for**
(`alert_commands_min_severity`: `critical`, the default, `warning` or
`info`). Such a run is listed as **Plexus, when raised**.

- Plexus signs in with its service credential (**Settings > Authentication**), and
  only to an address an admin set or confirmed. When it could not, the run is
  listed as skipped with the reason.
- A new alert runs them once. The same alert seen again, or reopened within
  its cooldown, does not.
- A burst of alerts is limited: 4 devices at a time, at most 50 runs at work
  or waiting, and 3 runs a device in 10 minutes. An alert over the limit gets
  no run (the server log says so); run it from its page.
- Devices only a [remote poller](remote-pollers.md) can reach answer "No
  answer over SSH".

### Down root cause of collected entities

The entities the integrations collect (Meraki, Cato, Cisco ACI, Cisco Catalyst SD-WAN, AWS, Azure, GCP, FMC,
Panorama, Appgate, OPNsense, F5 BIG-IP: see [Availability](#availability)) alert one
by one when they go down. After each stored collection the server
classifies the down entities with the same classifier as inventory hosts,
over each vendor's own hierarchy as the stored snapshot holds it, plus the
inventory hosts reported down:

| Relation | Vendors |
|---|---|
| An uplink (WAN link, external port, gateway or transport color) behind its device | Every vendor with uplinks (Meraki, Cato, Cisco ACI, Cisco Catalyst SD-WAN, OPNsense, FMC, Panorama, clouds) |
| A tunnel, VPN connection, circuit, peering or HA / peer link behind either tracked device at its ends (a cloud VPN connection or Direct Connect / ExpressRoute / Interconnect circuit behind its gateway when the gateway is a tracked node) | Every vendor |
| A service, certificate or CARP group behind the device it runs on | OPNsense, cloud services that name a device |
| A member behind its down pool; a pool behind its enabled virtual servers when all are down | F5 BIG-IP |
| A device behind its site; a site behind the inventory hosts of its devices (all down) | Cato, Appgate, Cisco Catalyst SD-WAN |
| The second Socket of an HA pair behind the primary | Cato |
| A device with links in the stored link layer (LLDP / CDP, stack) behind those neighbors (all down); one without, behind its network's primary appliance; an appliance behind nothing of its network | Meraki |
| A tunnel behind the firewall's gateways when every gateway is down; an OpenVPN server behind the firewall | OPNsense |
| An entity matched to an inventory host (the same device) behind that host when it is reported down | Every vendor |

- An entity down behind another down entity (or behind a down inventory
  host) raises no alert of its own. What it is behind is stored with its
  state.
- A root cause's alert names what is behind it: `Device branch-mx at
  Branch-01 (Meraki Example) is down (was up); 3 behind it are unreachable:
  branch-ap-01, branch-sw-01, branch-sw-02` (up to 10 names, then "and N
  more"). An alert stored on an inventory host (the entity is matched to
  one) names only the hosts of that host's inventory group and the
  entities matched to one of them; the rest are counted (`2 others outside
  this group`), as in the host down messages. The same holds for the
  "was unreachable behind" alert below.
- An entity that was behind something, is still down and is no longer
  behind anything (its root cause recovered, it did not) raises its own
  alert at that collection: `... is down; it was unreachable behind
  branch-mx, which is no longer down`. One that recovers while its root
  cause stays down raises nothing.
- Availability is recorded truthfully: an entity behind another is down
  in its transitions, uptime and SLA figures, like an inventory host
  unreachable behind another.
- Mutes apply as before; a muted root cause still counts as down for the
  entities behind it.

Limits:

- Collected entities are classified only at their collection (an hourly
  cloud discovery, a Meraki or Cato collection), and the inventory hosts
  as the last host down sweep left them: an entity collected before its
  inventory host is reported down alerts on its own.
- A root cause's alert names the entities that are behind it at the
  collection where it goes down; entities going down later behind an
  open root cause raise nothing and are not added to its message.
- Not derived, because the snapshots do not hold the relation: a cloud
  resource reachable only through a VPN or Direct Connect connection
  (instances are reached by the collector over the cloud API, not through
  the connection); which OPNsense gateway a tunnel leaves through; a
  Meraki switch whose uplink is not in the stored link layer behind its
  upstream device (it is behind the network appliance); the hosts a Cato
  site serves (not collected as entities); FMC and Panorama managed
  devices behind their manager (the manager node is not tracked).
- A message names only the hosts in the inventory group of the alert's
  own host; hosts in other groups are counted (`acc-01, 2 hosts in other
  groups`, `Unreachable behind 1 host in another group (down)`), so a
  user limited to some groups never reads the name of a host outside
  them. The **Devices** tab names every host the caller may see.

### Source status reads

The integrations' entities change state with each full collection of
their source, hourly by default (see
[Scheduled collection](meraki-topology.md#scheduled-collection)). Between
two collections the server reads only their state, so a device, site,
uplink, tunnel or cloud connection that goes down shows as down within
minutes:

| Source | What a status read asks |
|---|---|
| Meraki | `devices/statuses`, `uplinks/statuses`, `appliance/vpn/statuses` (three organization calls) |
| Cato | The `accountSnapshot` sites query (one call) |
| AWS | Per region: instance status, VPN connections, transit gateway attachments, VPC peerings, Direct Connect connections and virtual interfaces |
| Azure | ExpressRoute circuits, and the gateway connections and VNet peerings the discovery found |

GCP, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense and F5 BIG-IP have none yet (their states
change with their collection; see
[the coverage matrix](vendor-monitoring-coverage.md#source-status-reads)).

**Source status interval (s)** in Settings > Monitoring sets how often
(300 by default, never below **Minimum interval**, 0 turns status reads
off). A Meraki or Cato source can set its own in its edit form (**Status
read interval (s)**: blank uses the global one, 0 none for this source);
AWS and Azure use the global one. The fresh states are built with the
vendor's own normaliser onto the source's last collection and go through
the same tracking as a collection: transitions, uptime, down root cause,
mutes, and alerts into the Alerts tab and the notification channels. A
status read stores no snapshot (the map, links and everything else stay as
the last collection left them), never adds or removes an entity and
leaves an entity it does not report as it is.

Sources are read a few at a time. A source whose collection (or whose
cloud accounts' discovery) is running is skipped. A read that fails (rate
limit, refused key, API unreachable) is logged once and backs off,
doubling up to 15 minutes (an hour for a refused key). A single call
refused for lack of permission is one warning and the rest of the read
applies. **Availability & SLA > Integrations** (see [Availability](#availability))
shows, per source, its last full collection and last status read.

### Cost of the health reads

Each table is one walk of its state column per poll; names and details are
read with GETs only for the items that are not OK (and, where a table mixes
kinds, the class or type of those items). Per poll and host, in walks:
Cisco IOS and IOS XE 18 (modules, supplies, fans, temperature, optics,
BGP, OSPF, EIGRP, IS-IS, IP SLA, redundancy peer, stack members, ring and
ports, HSRP, VRRP, PoE ports and power sources), ASA and FTD 10, Juniper
11, Arista 9, PAN-OS 6, FortiOS 8, AOS-Switch 8, AOS-CX 10, Netgear 9, any
other SNMP platform 6. IS-IS adds a walk of the neighbor system IDs and
Juniper's optics one of the warnings, when the device has rows. A table the device has never answered costs
one walk an hour after its third empty poll (below), so most of these are
not walked at every poll. The reads run at the same time. A health
walk may return up to 5,000 rows; one that reaches that is treated as cut
short. The layer 2 reads come on top
([Spanning tree and LACP port-channels](#spanning-tree-and-lacp-port-channels)):
LACP one walk, three when the device has port-channel members, on every
platform above but ASA, FTD and PAN-OS; spanning tree one walk and one GET
on the switch platforms, and on Cisco IOS and IOS XE a walk of the VLAN
list and one GET per VLAN read (at most **PVST+ VLANs read**, 16 by
default). The [Cisco IPsec tunnel](#cisco-ipsec-tunnels) read adds two
walks on IOS, IOS XE, ASA and FTD (the phase-2 and IKE peer columns), four
more when the host has tunnels (octets and drops; six when the device
lacks the 64-bit octet columns), and one GET of the active tunnel count
when both tables are empty but a peer is expected (once an hour on an
agent without the MIB). Its configured peers come from the stored backup:
one query for the newest backup id every 10 minutes, the text only when
it changed. The [wireless controller](#wireless-access-points) read has its
own cadence (every 15 minutes by default), not every poll. So has the
[QoS](#qos-policy-monitoring) read on Cisco IOS and IOS XE (every 5
minutes by default): one walk of the service policies, five to ten counter
walks when it has policies (or GETs of the first classes past the class
cap), and eight configuration walks an hour.

Empty tables are handled the same way for every check:

- A walk cut short (a timeout, the row limit) is "not read": it raises
  and resolves nothing, and does not count as empty.
- A table read to its end with no row is "not read" too until it has been
  empty at three polls in a row (a device polled just after a reload may
  answer a hardware table empty before it fills it, so the next poll
  reads it again). From the third, it is "no items": the open alerts of
  its check on the host resolve, nothing is raised, and no metric sample
  is written.
- A table that has never had rows on the host, once empty at three polls
  in a row, is not walked again for an hour: a missing MIB (NX-OS: the
  CISCO-ENVMON-MIB tables, then read from the FRU and sensor tables)
  costs one walk an hour, and a table that starts answering (a first BGP
  peer) is read within the hour. A table that has had rows is walked at
  every poll.
- The OSPF, EIGRP and IS-IS neighbor tables and the IP SLA table are read
  as they are: when the host's last neighbor (or failing probe) leaves
  one, the empty table goes through the two-poll and gone rules at once.

This empty-table memory is kept in the server process and is not saved:
after a restart, a table the device answers empty is "not read" again
until its third empty poll, and a check that merges it with another table
(a Catalyst's redundancy peer with its stack members) raises and resolves
nothing until then. That delays an alert by a few polls; it never raises
or resolves one wrongly. The memory of the peers, neighbors and HA units
seen working is saved (see
[BGP peers and OSPF neighbors](#bgp-peers-and-ospf-neighbors)).

### OPNsense firewall metrics

An inventory host that is the firewall of an OPNsense topology source (see
[OPNsense in the Topology Map](opnsense-topology.md#health-and-services))
gets these samples too, read over the source's API:

| Metric | Meaning |
|---|---|
| `fw_disk_used_pct` | Use of the fullest file system in % |
| `fw_temperature_c` | The hottest temperature sensor in °C |
| `fw_pf_states`, `fw_pf_states_pct` | State table entries, and their share of the limit in % |
| `fw_load_avg_1m` | Load average over 1 minute |

Two built-in alerts come with them: `fw_disk_full` when a file system is
at 90 % or more (critical from 95 %) and `fw_state_table` when the state
table is at 80 % or more of its limit (critical from 95 %). Each resolves
at the first poll below its threshold.

The same poll also reads the firewall's VPN byte counters (when the
source's **VPN tunnels** option is on) and stores the traffic rate of each
tunnel since its previous reading, under the tunnel's row on Integrations
(see [Tunnel traffic](opnsense-topology.md#tunnel-traffic)). So a tunnel
of a firewall in the inventory gets a traffic sample every poll, not
only every collection.

With the source's **IDS alerts** option on, the poll also reads the
firewall's intrusion detection (Suricata) alerts newer than the newest one
stored and keeps them as security events (see [Security](#security)), so
an IDS alert reaches Plexus within one poll interval.

## Using the Monitoring page

### The tabs at a glance

A tab that groups several views has a row of sub-tabs; each view opens with
a line that says what it shows.

| Tab | Sub-tabs (path) | What it shows |
|---|---|---|
| **Devices** | **Devices** (`/monitoring`), **Interfaces down** (`/monitoring/devices/interfaces`), **Wireless** (`/monitoring/devices/wireless`), **Wireless clients** (`/monitoring/devices/clients`), **Certificates** (`/monitoring/devices/certificates`) | Each inventory device with its latest poll ([Devices](#devices)); the down interfaces of every device ([Interfaces down](#interfaces-down)); the access points of the wireless controllers ([Wireless access points](#wireless-access-points)) and a search over the Meraki wireless clients; the TLS certificates of the inventory ([Certificates](#certificates)) |
| **Alerts** | none: one list (`/monitoring/alerts`; one alert at `/monitoring/alerts/<id>`) | What is down right now, then every alert: raised on inventory devices by the polls, the alert, syslog and trap rules, on probes and path tests, and by the integrations, the alerts Meraki, Cato, Cisco ACI, Cisco Catalyst SD-WAN, AWS and Azure report and the Cato checks included; the **Source** filter keeps one kind ([Alerts](#alerts), [Vendor alerts](#vendor-alerts)) |
| **Events** | **Syslog & traps** (`/monitoring/events`), **Security (IDS)** (`/monitoring/events/security`) | The syslog messages and SNMP traps received, as they arrived ([Events](#events)); the intrusion detection events of OPNsense firewalls and Cato ([Security](#security)) |
| **Availability & SLA** | **Devices** (`/monitoring/availability`), **Integrations** (`/monitoring/availability/integrations`), **SLA** (`/monitoring/availability/sla`) | When each inventory device and each site, uplink, tunnel or cloud connection the integrations report was up or down, with its outages ([Availability](#availability)); uptime, latency, jitter and loss against the SLA targets ([SLA Monitoring](sla-monitoring.md)) |
| **Services** | **Services**, **Probes**, **Path tests** (`/monitoring/services`, `/monitoring/services/probes`, `/monitoring/services/path-tests`) | Services built from hosts, interfaces and probes, the synthetic probes and the scheduled traceroutes ([Synthetic probes and services](#synthetic-probes-and-services), [Path tests](#path-tests)) |
| **Capacity** | none (`/monitoring/capacity`) | Each host's trend of a metric projected to a threshold, each interface's utilization trend and days to its threshold, and the DHCP pools ([Capacity](#capacity)) |
| **Configure** | **Rules** (`/monitoring/configure`), **Suppressions**, **Not monitored**, **SLA Targets**, **OID Profiles**, **Device definitions**, **Graphs** (`/monitoring/configure/<sub>`) | The setup behind the other tabs ([Configure](#configure)): **Rules** lists the metric, syslog and trap rules and the vendor alert feeds (settings, **Poll Now**, the Cato checks' **Run Check**; [Vendor alerts](#vendor-alerts)) and the [grouping rules](#correlation-rules) by a **Kind** filter, each rule that raises alerts with its open alerts; **Graphs** holds the graph templates, host templates and graph trees |

**Events, Security and Alerts.** **Syslog & traps** lists every message and
trap as it arrived, most of which raise nothing; **Security (IDS)** lists
what intrusion detection reported; **Alerts** lists only what a check or a
rule turned into an alert, whatever its source. **Alerts and the Dashboard.**
The Dashboard's **Needs attention** counts what is wrong right now (devices
unreachable, interfaces down, sites or tunnels down on an integration),
whether or not it raised an alert; **Alerts** repeats those counts above its
list as **Right now**, so a long list of interfaces down on the Dashboard is
not missing from Monitoring. **Availability and SLA.** **Devices** and
**Integrations** are the history of up and down; **SLA** compares the
measured figures with the targets set under **Configure > SLA Targets**.
For [Cisco ACI](cisco-aci.md#availability-and-sla), **Integrations** shows
device and connection uptime and separate [health scores](cisco-aci.md#health-scores) for the fabric,
tenants and endpoint groups. Set metric rules for scores. **Alerts > Source >
Cisco ACI** shows APIC faults, which do not change availability.
For [Cisco Catalyst SD-WAN](cisco-sdwan.md#availability-and-sla), open
**Integrations** for controllers, WAN edges, sites, transport colors
and directional tunnels. **Alerts > Source > Cisco Catalyst SD-WAN**
shows Manager alarms. These do not refresh the availability readings.
For [F5 BIG-IP](f5-big-ip.md#availability-and-sla), **Integrations** includes
devices, traffic groups, configuration sync, virtual servers, pools and
members and certificates. Open a service for its traffic and connection
history or the reporting device for its [health readings](f5-big-ip.md#appliance-health).

### From a list to the device and why it is flagged

Every list on these tabs, on the Dashboard and in the topology map's
details pane works the same way:

- **One click to the device.** Wherever an inventory device is named (a
  row, a tile, a legend, a detail) its name is a link to its
  [device page](#the-device-detail-page). The link's text is the device's
  name, else its address.
- **Each row says why.** A row listed because something is wrong carries
  one line under its state: what was measured, against what, since when and
  what raised it (`CPU high · cpu_percent 93 against 85 · raised by alert
  rule "Branch CPU high"`). A device's line is its worst
  [health reason](#health-reasons), with how many more it has; an access
  point, certificate, integration entity, probe, path test, service, SLA
  target, capacity estimate, DHCP pool or QoS class writes its own.
- **Everything has a detail with its own address.** A monitored thing that
  is not an inventory device opens a detail with the same parts: its state,
  why, its history, the alerts raised about it and the inventory device it
  belongs to (a link). The detail is a parameter of the list's address, so
  it can be bookmarked or sent, and **Close** returns to the list.
- **Counts open what they count.** A number in a summary strip or a tile
  (**IF Down**, **Open Alerts**, a Dashboard **Needs attention** row, a
  rule's **N open**) opens the list filtered to those rows.
- **Back works.** Filters, sort, period and page are kept in the address,
  so **Back** from a device page or a detail returns to the same list.
- **Keyboard.** A clickable row opens with Enter or Space; a link inside it
  opens its own target.

| From | A click opens | Its detail's address |
|---|---|---|
| **Devices** card | The device page; the alert count opens **Alerts** filtered to the device | `/devices/<id>` |
| **Devices > Wireless** access point | Its detail (history, why, alerts, controller) | `?ap=<id>` |
| **Devices > Wireless clients** row | No detail of its own: the AP name opens the AP's detail, the switch name its device page | `/monitoring/devices/wireless?ap=<id>`, `/devices/<id>` |
| **Devices > Certificates** certificate | Its detail (chain, why, alerts, device) | `?cert=<key>` |
| **Alerts** row | The alert page: its device, what raised it, **What to check** | `/monitoring/alerts/<id>` |
| **Events** message or trap, **Security (IDS)** event | Its detail; the sender opens its device page, the alert it raised its alert page | `?event=<id>` |
| **Availability & SLA > Devices** or **SLA** row | The device's outages and state changes, or its SLA figures | `?host=<id>` |
| **Availability & SLA > Integrations** row | The entity view | `?entity=<key>` |
| **Services**, **Probes**, **Path tests** row | The service's, probe's or test's detail | `?service=`, `?probe=`, `?path_test=` |
| **Capacity** estimate, interface estimate, DHCP pool, QoS class | The metric's chart on the device page, the interface's detail, the pool's history, the interface's detail | `/devices/<id>?metric=`, `/devices/<id>/interfaces?if=<name>`, `?pool=<id>`, `/devices/<id>/interfaces?if=<name>` |
| **Configure > Rules** rule's **N open** | **Alerts** filtered to that rule | `/monitoring/alerts?rule=<id>` or `?metric=` |

The device page then says, above its tabs, every open reason the device is
flagged, each a link to what is behind it (see
[The device detail page](#the-device-detail-page)). **Trace from here** and
**Trace to here** in its header open the topology map's path trace with the
device as one end ([The URL of a trace](path-trace.md#the-url-of-a-trace)).

### Moved pages

The Monitoring tabs and the device page were folded into fewer tabs. Every
old address still works: it opens the new place, with its query string and
hash kept, so a bookmark or a link in a ticket or a notification lands
where its content went.

| Old address or tab | Now |
|---|---|
| `/monitoring/wireless`, `/monitoring/certificates` | **Devices > Wireless**, **Devices > Certificates** (`/monitoring/devices/...`) |
| `/monitoring/security` | **Events > Security (IDS)** (`/monitoring/events/security`) |
| `/monitoring/sla` | **Availability & SLA > SLA** (`/monitoring/availability/sla`) |
| `/monitoring/availability` with `?source=`, `?type=`, `?state=` or `#topology-availability` (the integrations under the devices) | **Availability & SLA > Integrations**, same filters |
| **Availability & SLA** tables **Current state**, **Outages**, **State changes** (`?view=`) | One page per sub-tab: the state with **Outages in the last N days** under it; a row's detail holds its outages and state changes |
| **Alerts > Vendor alerts** (`/monitoring/alerts/vendor`) | **Alerts**, **Source** filter; feed settings under **Configure > Rules**, Kind **Vendor alert feeds** |
| **Configure > Syslog Rules**, **Alert Feeds** (`/monitoring/configure/syslog-rules`, `/alert-feeds`) | **Configure > Rules**, `?kind=syslog`, `?kind=feed`; trap rules `?kind=trap` |
| **Configure > Graph Templates**, **Host Templates**, **Graph Trees** | **Configure > Graphs**, one section each (`#graph-templates`, `#host-templates`, `#graph-trees`) |
| Device page **Interface Errors**, **QoS** (`/devices/<id>/errors`, `/qos`) | **Interfaces > Errors and QoS by interface**; an interface's name opens its detail (`?if=<name>`) |
| Device page **Alerts**, **Syslog**, **Changelog** (`/alerts`, `/syslog`, `/changelog`) | **Timeline**, Kind **Alerts**, **Syslog**, **Changes** (`?kind=alert`, `syslog`, `change`) |
| Device page **Certificates** (`/certificates`) | **Hardware > Certificates** |
| **Devices** card buttons **Detail** and **History** | The card itself; the poll history ends the device page's **Overview** |

### Configure

**Configure** has seven sub-tabs. **Rules** (`/monitoring/configure`) lists
everything that raises an alert, one section per kind: **Metric rules**
(the alert rules on polled values, below), **Baseline rules** (a polled
value against what is normal for its hour, see
[Baseline rules](#baseline-rules-configure--rules-kind-baseline-rules)),
**Running state checks** (what a device reports now against an expected
value, see [Running state checks](#running-state-checks)), **Design checks**
(how several devices compare with each other, see
[Design checks](design-checks.md)), **Syslog rules** with the
messages received ([Syslog rules](syslog-rules.md)), **Trap rules**
([SNMP traps](snmp-traps.md)) and **Vendor alert feeds**. The **Kind**
filter keeps one (`?kind=metric`, `baseline`, `state`, `design`, `syslog`, `trap` or `feed`). Each rule
shows how many unacknowledged alerts it raised (**N open**), a link to
**Alerts** filtered to them: an alert rule by `?rule=<id>`, a baseline,
syslog or trap rule, a running state check or a design check by its alert metric (`?metric=baseline_<metric>`,
`running_check_<id>`, `design_check_<id>`,
`syslog_<key>`, `trap_<key>`); the
list's **Rule** or **Metric** chip clears it. A rule, suppression or SLA
target scoped to one device names it as a link to its device page.
**Suppressions**, **Not monitored** (the
[rules](meraki-topology.md#not-monitored-rules) that leave what the
integrations collect out of monitoring), **SLA Targets**, **OID Profiles** and **Device definitions**
follow; **Graphs**
(`/monitoring/configure/graphs`) holds the graph templates, host templates
and graph trees, one section each. The sub-tabs of the **monitoring**
feature show to a user who has it, **Graphs** to one with
**graph-templates**. The old paths redirect, query and hash kept:
`/monitoring/configure/syslog-rules` and `/alert-feeds` to their Kind of
**Rules**, `/graph-templates`, `/host-templates` and `/graph-trees` to their
section of **Graphs** (`#graph-trees`).

### Devices

**Devices > Devices** (the page's first view). The tiles show **Devices**, **Avg CPU**, **Avg Mem**, **IF Up**, **IF Down**,
**VPN Up**, **VPN Down**, **Routes** and **Open Alerts**; **Devices**,
**IF Down**, **VPN Down** and **Open Alerts** open the list they count.
Each device card shows its state, the line saying why it is flagged and
its open alert count (a link to **Alerts** filtered to it), its last poll
and its poll interval with where it comes from (own, group's or global;
see
[Poll intervals per group and host](#poll-intervals-per-group-and-host)).
The card, or the device's name, opens the device page, whose **Overview**
ends with the last 50 polls; **Problems only** keeps the devices whose
state is not OK (see
[Monitoring mode per group and host](#monitoring-mode-per-group-and-host)).
With the right to change inventory, each card has a tick box. **Select
page** ticks the page, ticks are kept from page to page, and **Select all
matching** takes every device the search and filters match, on every page. A
new search or filter clears the selection. **Set monitoring** asks for the
mode (**Full**, **Ping only**, **From topology source**, **Off** or
**Inherit from group**), then confirms with the number of devices that will
change, what **Off** does and how many selected devices you may not change;
those are left as they are.
A host reported down shows **Down**, or
**Unreachable behind** and the down host it is behind (see
[Host down and unreachable hosts](#host-down-and-unreachable-hosts)).
**Search devices…** finds hosts by hostname or IP
address across every polled host (the server searches, not the page). The
list shows 200 hosts a page, by hostname; **Previous** and **Next** move
between pages when there are more. **Poll Now** polls every host now and
shows the progress per host. The tab refreshes every 60 seconds.

**Undoing a monitoring change.** A change of many devices at once (**Set
monitoring** here or in an inventory group's host selection, and **Stop
monitoring** on alerts) can be taken back. Choose **Undo…** on the message
that reports the change, or later **Undo monitoring change** on the Devices
tab and pick the change. A confirmation names the number of devices that will
change. Each then has the mode of its own that it had before, **Inherit from
group** included. Devices you may not change stay as they are and are
counted, and so are devices whose mode was changed again since (when that was
another bulk change, undo it first). A device that returns to **Off** has its
open poll alerts closed. Alerts the original change closed are not reopened:
the next poll raises what is still wrong. Plexus keeps the last 50 changes
that altered a device. A change of one device on its host form, or of a
group's mode, has no undo, nor do changes made before this was added. The API
is `GET /api/hosts/monitoring-mode/changes` and `POST
/api/hosts/monitoring-mode/changes/{id}/undo`.

### Interfaces down

**Devices > Interfaces down** (`/monitoring/devices/interfaces`) is one list
of the down interfaces (not admin down) of every polled device, from each
device's latest poll. The interfaces down row of the Dashboard's **Needs
attention** and of **Alerts > Right now** opens it filtered to what the row
counts; the **IF Down** tile opens all of it.

Each row shows the device, the interface, its alias, since when it has been
down ("-" when that is no longer kept) and its kind:

| Kind | Meaning |
|---|---|
| **Critical** | A [critical interface](#critical-interfaces-and-per-interface-rules) |
| **Network link** | A port-channel or a member of one, or its last known neighbor is a network device |
| **End device** | Its last known neighbor is a computer, phone, printer or the like |
| **Unclassified** | Nothing is known about what was connected |

Filter by kind (**Counted as down** keeps what **Interface down alerts** in
**Settings > Monitoring** counts), by inventory group, and by device name,
interface name or alias. The server pages the list, 50 rows a page, and the
filters and page are in the address.

With `monitoring.write`, tick rows (kept from page to page), or **Select page**
and then **Select all matching**, and choose:

- **Never monitor**: the interfaces are left out of the polls (see
  [Interfaces: which are polled](#interfaces-which-are-polled-alias-type-and-bandwidth))
  and their critical flag is removed.
- **Back to rules**: removes the never or always monitored choice and the
  critical flag. An interface that is critical through its neighbor link
  stays so.
- **Mark critical**: flags them, and monitors any that was never monitored.

A confirmation names the number of interfaces first. If more interfaces match
than the number confirmed, nothing is changed. Bandwidth overrides are kept.
A change applies from each device's next poll, when the counts follow.
**Undo** puts back the choice and flag each interface had, except where
someone changed it again since; it is offered until you dismiss the message or
leave the page. Later, pick **Never monitored** in the last filter to find
those interfaces and return them to the rules. That view shows no **Down
since** time: the polls leave these interfaces out, so when one last went down
is not known.

A user limited to some inventory groups sees only their devices, and can
change only those in groups they may write; **Select all matching** leaves the
others and says how many. Without `monitoring.write` the list is read only.

### Alerts

**Alerts** (`/monitoring/alerts`): one list, with no sub-tabs.

**Export CSV** in the toolbar downloads `alerts.csv` with every alert the
current filters match (state, severity, search, source, route churn, owner, and
the device, rule or subject the page is opened for; all pages, not only the one
shown) that you may read, newest first: id, created and last seen times,
severity, state, device, what it is about, type, metric, message, value and
threshold, times seen, owner, rule, and who acknowledged and resolved it and
when (`GET /api/monitoring/alerts/export`). Text a spreadsheet could read as a
formula is prefixed with an apostrophe.

**Grouping.** **Not grouped** in the toolbar can be changed to **Group by
alert type**, **source**, **site**, **device type** or **device**. The list is
then replaced by one card per group, the largest first, with the number of
alerts, how many are critical, warning and info, and when the oldest was
raised. Every alert the filters match is counted (all pages), and only those
you may read. A group's name opens the normal list kept to it; its chip (for
example **Site:**) goes back to the groups. **Acknowledge all matching**,
**Resolve all matching** and **Export CSV** then keep to that group. The
grouping and the opened group are part of the page address
(`?group_by=site`, with `group_key` for an opened group).

**Silencing a group.** Each group card has what silences it, over the alerts
of the group that the filters match:

- **Acknowledge all** and **Resolve all** (Modify on Monitoring) do what
  **Acknowledge all matching** and **Resolve all matching** do, for that
  group, after a confirmation.
- **Stop monitoring** opens the monitoring mode dialog for the inventory
  devices the alerts are on (Modify on Inventory; see
  [monitoring modes](#monitoring-mode-per-group-and-host)), or the **not monitored** rule form
  (**Configure > Not monitored**) filled in for what an integration collects
  (Modify on Monitoring, and not an account limited to inventory groups).
  A group with both asks which to do first. For several collected items the
  form holds only what they all share, so check its count before adding the
  rule. Alerts about neither, such as a probe with no device, have nothing to
  stop here.

An alert's own page has the same **Stop monitoring** button.

A device's site is the one it is assigned to (**No site** without one).
By **site** and by **device type**, an alert about something an integration
collects that has no inventory device is grouped by the site or type the
integration reports, on its own card marked **(integration)**, apart from the
inventory sites and device types. It is in **No site** only when the
integration reports no site. To count what is down or alerting among all
collected items, use the [Integrations list](#availability).
**Source** uses the choices of the source filter and puts each alert under
one: a Cato check before Cato. Alerts that filter has no choice for, such as
a service's, have groups of their own. Alerts with no device are under **No
device**, **No site** and **No device type**.

**Right now.** Above the list, while something is wrong, a summary shows the
monitoring rows of the Dashboard's **Needs attention**, counted from the same
data by the same code: devices unreachable, devices critical, interfaces down
and what is down or degraded on integrations. They count what is wrong at
this moment, whether or not it raised an alert: the interfaces down on a
device raise one alert for the device (none when a suppression covers it),
and an acknowledged alert leaves the default list. The interfaces down row
follows the interface alert scope: with **Critical interfaces only** it
counts the critical interfaces that are down and reads "critical interfaces
down", with **Links between network devices** it counts those links and reads
"network links down", so the unused ports of the switches are not counted
([the count alert](#critical-interfaces-and-per-interface-rules)). Each row
opens the list of what it counts: the devices rows **Devices** filtered to
the devices not OK (`/monitoring?problems=1`), the interfaces row
[Interfaces down](#interfaces-down) filtered to what it counts, an
integrations row **Availability & SLA > Integrations** filtered to that
state. The summary is
the Dashboard's, so it shows only with the `dashboard` feature; it is left
out when nothing is wrong or it cannot load.

**Incidents.** Below **Right now**, while there is any incident, the
**Incidents** card lists them: the alerts of one event on one line, with
how many are open. See [Incidents](#incidents).

**Acknowledged alerts are counted.** On the **Open** filter, while the other
filters match any acknowledged alert, a line above the list says how many,
over all pages and only those you may read, with **Show acknowledged
alerts**, which switches the filter to **Acknowledged** and keeps the other
filters. With none, there is no line.

**An empty list.** With the default **Open** filter and no other
filter, an empty list says **No open alerts.** (an acknowledged alert leaves
the default list even while its condition lasts). It has a **Show
acknowledged alerts** button when the line above is not shown.

**Open, acknowledged and resolved.** Every alert is in one of three states:

- **Open**: raised, and nobody has acknowledged it yet. Escalation and
  [escalation policies](alert-notification-channels.md) act on open alerts
  only.
- **Acknowledged**: someone is on it. An acknowledgement lasts until the
  alert is resolved, or for a while you choose (1 hour, 4 hours, 24 hours or
  7 days, at most 30 days through the API): when it runs out the alert is
  **Open** again, so escalation and its policy take it up again. If another
  alert of the same condition opened meanwhile, the old one is resolved
  instead (`auto-resolved (acknowledgement expired)`). The check runs with
  the escalation pass (every minute by default).
- **Resolved**: its source saw the condition gone (**Resolved by its
  source**), or a user clicked **Resolve**. A resolved alert cannot be
  acknowledged again. When a user resolves an alert whose condition is still
  there, the next check that sees it opens a new alert and sends its
  notifications; a user's resolve sends no recovery notice.

An alert can have an **owner**, the user who looks after it (**Take
ownership**, **Clear owner**, or **Assign** to a username on its page), and
**notes**: anyone who may change monitoring adds a note on the alert's page,
or with an acknowledgement or a resolve; notes are kept oldest first, with
their author and time, until the alert is removed by retention.

**The alerts about one thing.** A detail's alerts link (a probe's, path
test's, service's, access point's, certificate's or integration entity's)
opens this list kept to the alerts about that one thing, every state, by
its id or key, never by searching its name, so a renamed thing keeps its
alerts and a look-alike name brings none
(`?subject_kind=<kind>&subject_ref=<id or key>`; the chip **About: <name>**
clears it). **Acknowledge all matching** keeps the same filter.

The upgrade to this version gives every alert its state: an unacknowledged
alert is open; an acknowledged one whose condition has not cleared and that
no source closed is acknowledged; every other acknowledged alert is
resolved, at the time it cleared.

**Alerts with no device.** A synthetic probe or path test with no inventory
host, a vendor alert feed entry (Meraki, Cato, Cisco ACI, Cisco Catalyst SD-WAN, AWS, Azure) that no
inventory host matched, a service, the SLA target of an integration entity
with no inventory device, and a Cato check finding (egress, shared hosts)
that matches no device raise an alert with no device: the row names the
probe, path test, feed entry, service or entity ("Probe portal-https",
"Service Payroll", "Integration Uplink wan1 (Meraki Example)") as a link to
where it is listed (**Services > Probes**, **Services > Path tests**, this
list on the feed's or check's **Source**, the service, or the entity's detail
on **Availability & SLA > Integrations**), and its page has **Open
<subject>** in place of the device buttons and no **Suppress**. Such an
alert is acknowledged and resolved like any other; when its source resolves
it, the notification channels get a recovery notice, as they do for an
alert on a device ([Routing](alert-notification-channels.md#routing)). Only
users not limited to inventory groups see these alerts, as they are the ones
who see the probe, the path test, the feed entry, the entity or the finding;
a service's alert is seen by whoever sees the service (every member on a
device of their groups). A user limited to groups gets "Alert not found"
for one they cannot see. An alert of a probe or path test that
has a host is on that host and follows it.

1. Filter by **Search device, message or alert type…** (hostname, the name
   of a probe, path test or feed entry, message or metric), source, severity (**Critical**, **Warning**, **Info**),
   state (**Open**, **Acknowledged**, **Open and acknowledged**,
   **Resolved**, **All states**) and owner (**Any owner**, **Owned by me**,
   **No owner**). The source list keeps
   one kind: **Devices** (raised on a device by its polls, alert rules,
   traps and syslog), **Probes**, **Path tests**, **Saved paths**, **Watched and
   new addresses** (see [Network tools](network-tools.md#watch-an-address)), the alerts one integration
   raised (**Meraki**, **Cato**, **AWS**, **Azure**, **Cisco Catalyst SD-WAN**, **Cisco ACI**, or **Integration
   availability**: a device, site or link that an integration collects went
   down; see [Availability](#availability)), or the alerts of the **Cato
   egress check** or **Cato shared hosts check**. A vendor feed or Cato check
   adds its own entries under the alerts (see [Vendor alerts](#vendor-alerts)). **Route churn** shows only route table change
   alerts; the **Route history** button of their alert page lists the
   stored route snapshots. Select the device name in the dialog to open
   that device's **Overview**.
   Every filter runs on the server over all alerts. The list shows 200
   alerts a page, newest first; **Newer** and **Older** move between pages.
   Every filter is kept in the page address, so a filtered list can be
   bookmarked or shared: `q` (the search), `source` (`device`, `probe`,
   `path_test`, `saved_path`, `endpoint`, `meraki`, `cato`, `aws`, `azure`, `cisco_sdwan`, `cisco_aci`, `topology`, `cato-egress`,
   `cato-shared-hosts`), `severity` (`critical`, `warning`, `info`),
   `ack` (`open`, `ack`, `unresolved`, `resolved`, `all`), `owner` (`me`,
   `none`), `churn=1` (route churn) and `host`; a value
   the page does not know is ignored. A link with `?host=<id>`
   (`/monitoring/alerts?host=12`, from the topology map's
   [Status overlay](meraki-topology.md#status-overlay)) lists that device's
   alerts only, acknowledged ones included unless `ack` says otherwise;
   click the **Device:** chip to list every device again.
2. Click **Acknowledge** or **Resolve** on an alert, or tick alerts and use
   **Acknowledge Selected**, **Resolve Selected** (after a confirmation) or
   **Acknowledge page** (the unacknowledged alerts on the page shown; with
   more pages, the confirmation says the alerts on the other pages are not
   changed). To acknowledge for a while, or with a note, use the alert's
   page.
3. When more alerts match than one page shows, **Acknowledge all matching**
   acknowledges every unacknowledged alert the filters match, on every page:
   the search, source, severity, **Route churn** and the `host` of the
   address. With **Unacknowledged** the button and its confirmation give
   the count; with **All** the confirmation says every unacknowledged alert
   matching the filters; with no search and no filter it says this is every
   open alert. The owner filter applies too. It is not offered with
   **Acknowledged** or **Resolved**. Alerts of hosts you
   may not change are left as they are; the message after it gives the
   number acknowledged.
4. When more alerts match than one page shows, **Resolve all matching**
   resolves every open or acknowledged alert the filters match, on every
   page. It follows the same filters as **Acknowledge all matching** and the
   state too: with **Open** only the open alerts, with **Acknowledged** only
   the acknowledged ones, with **Open and acknowledged** or **All states**
   both. It is not offered with **Resolved**. The confirmation gives the
   number of alerts that will be resolved and warns that an alert whose
   condition is still there opens again at the next check, as a new alert
   with new notifications. Alerts raised after the confirmation appeared are
   left alone, as are alerts of hosts you may not change. No recovery notice
   is sent.

**Undoing a bulk acknowledge or resolve.** **Acknowledge all matching** and
**Resolve all matching**, and a group's **Acknowledge all** and **Resolve
all**, can be taken back. Choose **Undo…** on the message that reports the
change, or later **Undo alert change** on the Alerts tab and pick the change.
A confirmation gives the number of alerts that will change. Each goes back to
what it was: open, or acknowledged by whoever had acknowledged it, with the
same expiry. An alert that has changed since is left as it is and counted:
its source cleared or raised it again, or another user acknowledged or
resolved it. So are alerts of hosts you may not change. No notice is sent for
an alert that opens again, and escalation steps and severity escalations that
came due while it was closed or acknowledged send none either; later ones are
sent as usual. An alert whose condition cleared while it was resolved may
open again until its source next checks it. Undo needs Modify on Monitoring.
Plexus keeps the last 20 such changes. **Acknowledge page**, **Acknowledge
Selected**, **Resolve Selected** and the buttons on one alert have no undo,
nor do changes made before this was added. The API is
`GET /api/monitoring/alert-changes` and
`POST /api/monitoring/alert-changes/{id}/undo`.

A row shows the severity and the state (**Open**, **Acknowledged**,
**Resolved**), **Escalated** when it was escalated, **Nx** when the same
condition was seen N times, the subject (the device, a link to its page; a
probe, path test or feed entry, a link to where it is listed), the metric,
the reason line (what was measured, against what, since when and what
raised it, as on the device page; the message when the server sends none),
**Since**, **Last seen** and **Cleared** (when the condition went away), the
rule that raised it (a link that opens it under **Configure > Alert
Rules**), **Still active** on an acknowledged alert whose condition is
still there, **Owner:** with its owner, who acknowledged it and until when,
or who resolved it. Click the metric, or **Details**, to open the alert's page.

**The alert page** (`/monitoring/alerts/<id>`) shows one alert in full:

- **The header**: the severity, the state (**Open**, **Acknowledged** with
  **Still active** while the condition is there, or **Resolved**),
  **Escalated**, the device, the metric and the whole message. **Acknowledge**
  (on an open alert), **Suppress** (the suppression form filled in with the
  device and metric; see [Suppressions](#suppressions-configure--suppressions)),
  **Route history** (a route churn alert), **All alerts of this device** (the
  Alerts tab with `?host=<id>`), **Open device** and, on a utilization or
  traffic alert of one interface, **Top talkers on** *interface name* (who is
  using it: the device's **Flow** tab cut to that interface, over the
  alert's chart window; see
  [Who is using an interface](flow-collector.md#who-is-using-an-interface)).
  `GET /api/monitoring/alerts/{id}` returns `interface`, the interface a
  per-interface alert is about (null for any other).
- **Handling**: the state in words (who acknowledged it and until when, or
  who resolved it and when) and the owner; **Take ownership**, **Clear
  owner** and **Assign to** a username; a **Note** box; **Acknowledge**
  with how long (**Until resolved**, **For 1 hour**, **For 4 hours**, **For
  24 hours**, **For 7 days**; **Acknowledge again** restarts it) and
  **Resolve**, each keeping the note, or **Add note** alone; then the notes,
  oldest first. Only users who may change monitoring get the buttons.
- **What raised it**: the poller's host down or unreachable check, the alert
  rule and its condition (only the rule number when the rule is on a group
  you cannot see), a trap or syslog rule, the SLA evaluation, the
  availability of a device an integration collects, or a Meraki, Cato,
  Cisco ACI, Cisco Catalyst SD-WAN, AWS or Azure alert feed. Any other alert shows its alert type. A rule is a
  link that opens it in its editor (`/monitoring/configure?rule=<id>`).
- **Value over time**: the value read and the threshold when it was raised,
  and the stored samples of the metric on the device from an hour before it
  was raised until now (the shortest of 6 hours, 24 hours, 7 or 30 days that
  covers it), with the threshold as a line and the moments raised,
  acknowledged and cleared marked. A host down alert shows the ping loss. A
  baseline deviation alert charts its metric (`baseline_cpu_percent`: CPU
  %) with the range learned as normal for each hour shaded behind it. An
  alert with no device, or a metric with no stored samples, says so.
- **Timeline**: raised; each notice the
  [notification channels](alert-notification-channels.md) sent, on which
  channel, or the error when a channel gave up after its retries; escalated
  and the escalation notices; last seen while it repeats; acknowledged by whom; cleared (by its source)
  or resolved by a user, and the recovery notices. The timeline holds the notices sent since the
  upgrade that added it (an older alert shows none); alerts with no device
  (probes, path tests, feed entries, services, integration entities, Cato
  check findings) have theirs too.
- **Alert**: type, metric, value and threshold, severity (and the severity
  before an escalation), occurrences, created, last seen, cleared,
  acknowledged by and at, acknowledged until, resolved by and at, the owner,
  escalated at and how many times, the rule, the id and the dedup key.
- **Device**: the inventory name (a link to the device page), IP address,
  device type, inventory group, [monitoring mode](#monitoring-mode-per-group-and-host)
  (**from the group** when the group sets it), who monitors it, and, when
  the host is linked to a device an integration collects, that device: its
  provider, source, name, state, state since and last collection.
- **Related**: the alerts linked to this one, the deployments within 30
  minutes of it and the related config drift, as the device page's alert
  correlation shows them.

An alert that does not exist, was removed by retention or belongs to a host
outside your inventory groups shows **Alert not found** with a link back to
the Alerts tab.

Alerts come from these sources:

| Source | Metric | Severity |
|---|---|---|
| CPU or memory at or above the threshold in **Settings > Monitoring** (default 90%) | `cpu`, `memory` | Warning, critical at 95% or more |
| A host that stopped answering polls, as the root cause or behind one (one alert per host) | `host_down`, `host_unreachable` | Critical; info, not notified; see [Host down and unreachable hosts](#host-down-and-unreachable-hosts) |
| Interfaces down but not admin down (one alert per host; not raised when `interface_down_alert_scope` is `critical`, only for links between network devices when it is `network_links`) | `interface_down` | Warning |
| A critical interface down, or flagged and missing from the interface table (one alert per interface) | `interface_critical_down` | Critical; see [Critical interfaces and per-interface rules](#critical-interfaces-and-per-interface-rules) |
| VPN tunnels down (one alert per host from the SSH read; one per peer from the [Cisco IPsec tunnel](#cisco-ipsec-tunnels) read) | `vpn_down` | Warning |
| A hardware module not working (one alert per module) | `module_down` | Critical; see [Hardware module health](#hardware-module-health) |
| A power supply or fan down, a temperature sensor in alarm (one alert per item) | `power_supply_down`, `fan_down`, `temperature_alarm` | Critical; warning; the device's; see [Power supplies, fans and temperature](#power-supplies-fans-and-temperature) |
| An optic's light level outside its thresholds (one alert per optic) | `optic_level_alarm` | The device's (warning or critical); see [Optics](#optics) |
| A PoE port faulty, a PoE power source faulty, a PoE budget at its threshold (one alert per port or source) | `poe_port_fault`, `poe_supply_down`, `poe_budget_high` | Warning; critical; warning; see [Power over Ethernet](#power-over-ethernet) |
| A BGP peer or OSPF neighbor down (one alert per peer or neighbor) | `bgp_peer_down`, `ospf_neighbor_down` | Critical; see [BGP peers and OSPF neighbors](#bgp-peers-and-ospf-neighbors) |
| An EIGRP neighbor or IS-IS adjacency down, an IP SLA probe failing (one alert per neighbor or probe) | `eigrp_neighbor_down`, `isis_adjacency_down`, `ip_sla_down` | Critical; critical; critical or warning; see [EIGRP, IS-IS and IP SLA](#eigrp-is-is-and-ip-sla) |
| An HA unit or member down, an HA link down, a VRRP / HSRP group down (one alert per item) | `ha_peer_down`, `ha_link_down`, `fhrp_group_down` | Critical; warning; warning; see [HA and redundancy state](#ha-and-redundancy-state) |
| An HA role change (one alert per device, resolved an hour after the last) | `ha_role_change` | Warning; see [HA and redundancy state](#ha-and-redundancy-state) |
| A dual-supervisor modular chassis (Catalyst 9400 / 9600 ...) running on one supervisor (one alert per device, from the hardware inventory read) | `supervisor_redundancy` | Critical; see [HA and redundancy state](#ha-and-redundancy-state) |
| A spanning tree root or root port change (one alert per device, resolved an hour after the last); a topology change storm (one per instance) | `stp_root_change`, `stp_topology_storm` | Warning; see [Spanning tree and LACP port-channels](#spanning-tree-and-lacp-port-channels) |
| A port-channel member out of its bundle; a port-channel at its last member or none | `lacp_member_down`, `lacp_bundle_degraded` | Warning; critical |
| A restart told from the uptime (one alert per device, resolved an hour after the last) | `device_restarted` | Warning; see [Device restarts](#device-restarts) |
| Route churn over the threshold between two full reads (one alert per device, resolved an hour after the last) | `route_churn` | Warning, critical at five times the threshold; see [Route table monitoring](#route-table-monitoring) |
| A watched prefix or default route withdrawn, a watched prefix on another next hop, a mass withdrawal | `route_withdrawn`, `route_next_hop_changed`, `route_mass_withdrawal` | Critical; warning; critical; see [Route table monitoring](#route-table-monitoring) |
| Alert rules (a rule on a per-interface metric: one alert per interface) | the rule's metric | the rule's severity |
| SLA targets (of devices, and of what integrations report, such as OPNsense gateways) | `sla_<metric>` | see [SLA monitoring](sla-monitoring.md) |
| A configuration change of an OPNsense firewall that made a filter rule any-to-any or shadowed | `opnsense_rule_any_any`, `opnsense_rule_shadowed` | Warning, info for a redundant shadow; see [Rule change alerts](opnsense-topology.md#rule-change-alerts) |
| An IPAM subnet's in-use percent at or above its fill thresholds, or forecast to reach the critical one soon (one alert per subnet and VRF, on the subnet's gateway device; with none, to the notification channels only) | `ipam_subnet_full` | Warning, critical at the critical threshold (defaults 80% and 90%); see [Utilization snapshots and fill alerts](ipam.md#utilization-snapshots-and-fill-alerts) |
| An IP address two devices answer on, found by two scheduled IPAM passes in a row (one alert per conflict, on a device that sees it) | `ipam_ip_conflict` | Warning; see [Conflict alerts](ipam.md#conflict-alerts) |
| A re-import, Sync or auto-sync of a Meraki network in the AP planner added access points to a site (one alert per site, to the notification channels only: a site has no device; updated while open, resolved when the site has no new AP left) | `ap_needs_location` | Warning; see [AP planner](ap-planner.md#alert-to-the-notification-channels) |
| A [running state check](#running-state-checks) that found another value than expected (one alert per check and device) | `running_check_<id>` | the check's severity |
| Baseline deviations, Meraki alerts, Cato egress and shared host findings, what integrations report | various | see the linked guides |

While an alert is unacknowledged, the same condition on the same host only
raises its count and **Last seen**; a notification is sent only for a new
alert. The alerts of a poll follow the state the device reports: they
resolve on their own, and a user's **Resolve** of one whose condition is
still there is followed by a new alert at the next poll.

- **They resolve on their own.** CPU, memory, interfaces down, VPN tunnels
  down, alert rules, hardware modules and the other polled health checks,
  UPS and OPNsense firewall alerts are acknowledged as `auto-resolved` at
  the first poll that read the value and found the condition gone. A poll
  that did not read the value resolves nothing: a failed poll, a device
  that gave no CPU or memory, no interface table, or no SSH read of the VPN
  tunnels (between SSH reads the last one counts). Restarts, HA role
  changes and route churn are events: they resolve an hour after the last
  one. An SLA alert (of a host or of an integration entity) resolves when
  its target is met again. A baseline deviation alert resolves
  (`auto-resolved (back in band)`) at the first poll whose value is back
  within its band; with no baseline for the hour (too few samples) it
  stays open. It uses its rule's **Cooldown** and is held when
  acknowledged, as the poll alerts are. A baseline learns from the hourly
  metric rollups over its rule's learning window (rollups are kept 30
  days, so a longer window learns from those 30 days), and from the raw
  samples of the recent hours not rolled up yet. A baseline with fewer
  samples behind it than the rule's minimum samples raises and resolves
  nothing. A suppression of the host, of its group or of every host for
  the metric `baseline_<metric>` (or for all metrics) holds the alert
  back, and the alert and its notification name the host.
- **Acknowledging holds the alert until it clears.** A poll that still sees
  the condition counts on the acknowledged alert (**Nx**, **Last seen**),
  which shows **Still active**; no new alert and no notification. Once the
  condition clears the alert is **Resolved** (it keeps **Cleared** with the
  time), and the next occurrence is a new alert. An acknowledgement that
  runs out first opens the alert again.
- **Cooldown.** An alert that resolved less than the cooldown ago and comes
  back is opened again (its count goes up) without a new notification. A
  rule uses its own **Cooldown (min)**, every other poll alert the one in
  **Settings > Monitoring** (default 15). 0: a new alert every time.
- **One open alert per condition.** A condition (its dedup key, shown on
  the alert page) has at most one open alert, even when two pollers, or a
  poll and a trap, report it at the same moment: the second counts on the
  first (**Nx**) and sends no notification. The upgrade to this version
  merges open alerts that share a key into the newest one, which keeps
  their summed count and the earliest start; the others are closed as
  `auto-resolved (duplicate of alert <id>)`.

Meraki alerts, Cato egress and shared host findings and integration
entities acknowledge their own alerts as `auto-resolved` when the condition
clears; IPAM subnet fill alerts at the snapshot pass that finds the subnet
5 points below its warning threshold. Syslog, trap and the other alerts keep the old behaviour: after you
acknowledge one, the next occurrence opens a new alert.

**Escalation.** When **Escalation enabled** is on, an unacknowledged alert
that is not critical becomes critical after **Escalate after (min)**,
default 30. An alert of a rule with its own **Escalate After** (more than
0) becomes the rule's escalation severity after the rule's wait instead.
It is escalated once, and the escalation sends an
[escalation notice](alert-notification-channels.md#routing) to the alert's
channels. Host unreachable alerts are never escalated.

**Muting** applies only to what integrations report (sites, uplinks, tunnels,
cloud links): see [Muting](meraki-topology.md#muting). For inventory hosts
use acknowledge and suppressions.

### Incidents

When a site's WAN link fails, a core switch dies or the power goes, many
devices raise alerts at once. Plexus groups the alerts of one event into one
**incident**, so a 50-alert outage is one line and one notice.

**What is grouped.** Each new alert on an inventory device is grouped when
it is raised:

- **By root cause.** A device that is down (its **Host down** alert, see
  [Host down and unreachable hosts](#host-down-and-unreachable-hosts)), the
  **Host unreachable** alerts of the devices behind it, and the interface
  and routing neighbor alerts its neighbors raise about it (an interface down
  on the link to it, a BGP or OSPF peer at its address) share one incident,
  however far apart in time they come.
- **By site and time window.** The alerts of the devices at one site (the
  device's **Site** in the inventory) raised within **Incident window (min)**
  of each other (default 10) share one incident. Each new alert keeps the
  window open.

A root cause groups under its own site, so the devices behind a hub's core
switch at other sites join the hub's incident. A root cause with no site
groups on its own. An alert of a device with no site and no down root cause,
and an alert with no device (a probe, path test or vendor feed entry with no
inventory device), is in no incident.

**By your own rules.** A [correlation rule](#correlation-rules) goes before
both: the two alerts it names share one incident under the title you chose.

**When one opens.** An incident opens with the second alert of a site within
the window, taking in the open alerts of the site raised in the window, or
with the first alert behind a down device. A lone alert stays a lone alert.

**One notice.** The incident's notice replaces the notice of the alert that
opened it: it goes to that alert's channels (its rule's, else the default
channels), titled `[Plexus][CRITICAL INCIDENT] <title>: <n> alerts`, with a
link to the incident page ([Notification channels](alert-notification-channels.md#routing)).
An alert that joins an open incident sends no notice of its own, unless it
is worse than the incident was (a critical device down joining an incident
of warnings is notified). The down alert raised when [flapping](#flapping)
ends is notified too, so a device that stays down is not left unannounced.
Recovery and escalation notices of each alert are sent as before.

**Open and resolved.** An incident is open while any of its alerts is open
or acknowledged, and is resolved, at the time its last alert was resolved,
by the next escalation pass (every **Escalation check (s)**, default 60).
Resolved incidents are removed after **Retention (days)**, as closed alerts
are; an alert stays in its incident for its whole life.

**Where to see them.** **Monitoring > Alerts** lists them in its
**Incidents** card (**Open** or **Resolved**, with the open count), each with
its severity (the worst of its alerts), title (`core-sw-1 down at Branch
North`, or `Alerts at Branch North`), how many alerts on how many devices and
since when. Each alert of the list that is in an incident has an
**Incident <n>** link, and the alert page says **Part of incident**. The
incident page (`/monitoring/incidents/<id>`) shows what grouped the alerts,
the root cause device, the site, when it opened, its newest alert, when it
was resolved, and every alert in it, newest first, each linked to its page.
With the `topology` feature it also starts a path trace from the root cause
device, or of a path test or probe its alerts are about
([From an incident](path-trace.md#from-an-incident)).
A user limited to some inventory groups sees an incident when one of its
alerts is on a device they may read, and only those alerts and their counts.

**Settings.** **Settings > Monitoring > Alerting and escalation**: **Group
alerts into incidents** (on by default; off: every alert stands alone and is
notified) and **Incident window (min)** (1 to 240).

#### Correlation rules

A correlation rule says that two alerts belong together: when alert A and
alert B are raised within so many minutes of each other, in either order,
they share one incident with the title you choose. Example: `interface_down`
and `bgp_down` on the same device within 5 minutes are "Uplink lost". Rules
are under **Monitoring > Configure > Rules**, Kind **Grouping rules**
(`?kind=grouping`). Without rules, alerts are grouped as described above.

**The list** shows each rule's incident title, its two alerts, where they must
be raised and within how long, oldest first. **+ New Grouping Rule** adds one
(turned on) and **Edit** changes one. **Turn off** keeps a rule that then
groups nothing, **Turn on** brings it back, and **Delete** removes it after a
confirmation. Changing rules takes Modify on `monitoring`. Because a rule
applies to every device, a user limited to some inventory groups sees the list
only, as does a user with read access.

A rule is:

- `title`: what the incident is called (up to 200 characters);
- `alert_a` and `alert_b`: each an alert's metric (`host_down`), its type
  (`threshold`) or the name of its alert rule, any case. Both may be the same;
- `relation`: `same_device`; `linked_devices` (two devices joined by a CDP,
  LLDP or MAC-table neighbor link); or `same_site` (the devices' **Site** in
  the inventory, the same device included);
- `window_minutes`: how far apart the two may be raised (1 to 1440, default 5).
  An alert that was resolved in the meantime still counts.

Rules are tried oldest first, and the first that finds the other alert
decides. The new alert joins the other one's open incident, whichever way that
was made; else the incident of its down root cause; else a new incident opens
with the two. The incident takes the rule's title unless an earlier rule gave
it one. An incident a rule opened takes in only what a rule or its root cause
brings: other alerts of the site are grouped by site as before. An incident
whose alerts are all resolved is over and is not joined.

A rule applies to alerts raised after it was made or changed. Changing it,
turning it off or deleting it leaves the incidents it made, and their titles,
as they are. Rules do nothing while **Group alerts into incidents** is off.
An alert with no inventory device is never matched.

**Test a rule** before you save it: the **Test** button of the form (`POST
/api/monitoring/correlation-rules/test`) plays the rule over the alerts of the last 7 days and lists the
incidents it would have made with their alerts, and how many alerts go by each
name (0 for a misspelt one). It saves nothing. It plays that rule on its own,
with today's sites and links, so alerts the built-in grouping would have added
are not in it, and reads at most the newest 5000 alerts with those names
(the page says so when there were more). The page shows the newest 100
incidents and up to 100 alerts of each; the counts are of all. A result is
cleared from view when you change the form.

### Topology around an alert or incident

The alert page and the incident page show this as a **Problem map**: the
alert's device (for an incident, its root cause) in the middle, the devices
around it, what is down (also listed in words above the map), and **Open the
full topology map** on the same device. With no known link to the affected
device it says so in one line. The map needs the topology feature; without it
the pages show none.

Beside the map is what changed on those devices in the 24 hours before the
first alert, newest first, each linked to its page: configuration changes,
deployments, upgrades and topology link changes. You see only the kinds you may
read (Config Drift, Deployments and Upgrades access; link changes need the
topology feature), and only for your devices. At most 100 are listed. The API
answer carries them as `changes`, `changes_total` and `changes_hours`.

The map is drawn from what the API returns: the part of the network around
one problem.

- `GET /api/monitoring/alerts/{alert_id}/topology`
- `GET /api/monitoring/incidents/{incident_id}/topology`

It needs both the **monitoring** and **topology** features, and is read from
what Plexus has stored: no device or vendor API is contacted.

**Which devices.** The affected ones (the device of the alert, or of each of
the incident's alerts, and what is down behind it now; for an unreachable
device, also the root cause it is behind), then their neighbors up to two
hops over the links of the Topology map and the manual "depends on" parents.
Phones and other end devices are left out unless affected.

**What each carries.** `distance` in hops (0: affected), `affected` and
`subject` (what the alert itself is about), the present `state` (`up`,
`down`, `unreachable`, `degraded`, `unknown`, or what a collected source
reports), and its open and acknowledged alert counts, as on the map's status
overlay. `links` lists the links among the returned devices.

**Cap.** At most 150 devices, nearest first. `truncated` is true when more
were found, with `total` and `omitted`.

A user limited to some inventory groups gets only the devices they may read,
and an alert or incident they cannot read is not found.

### Alert rules (Configure > Rules, Kind Metric rules)

1. Click **+ New Rule**.
2. Fill in **Name**, **Metric**, **Operator** (`>=`, `>`, `<=`, `<`, `==`,
   `!=`), **Value** and **Severity** (Warning or Critical).
3. Optionally set **Scope: Group** or **Scope: Device (overrides group)**.
   Without scope the rule applies to all hosts.
4. Tick **Notification Channels**, or leave all unticked to use the default
   channel set.
5. Click **Create**. **Edit**, **Disable** / **Enable** and delete are on
   each rule.

| Metric in the form | Value compared |
|---|---|
| [Cisco ACI health scores](cisco-aci.md#health-scores) | Fabric, tenant or endpoint group score (0 to 100) at collection. Leave the device and group scope empty. |
| CPU % | CPU use |
| Memory % | Memory use |
| Interfaces Down | Interfaces down but not admin down |
| VPN Tunnels Down | VPN tunnels down |
| Hardware Modules Down | Hardware modules down (Cisco and Juniper) |
| Route Count | Routes in the global table |
| Uptime (seconds) | Device uptime |
| IP SLA round-trip time, jitter, loss % (slowest or highest operation), MOS (lowest operation); sensor temperature (hottest), voltage (lowest or highest), current (highest) | The device's worst IP SLA operation or sensor; see [IP SLA statistics and sensor readings](#ip-sla-statistics-and-sensor-readings) |
| Firewall disk used %, temperature, state table entries, state table %, load average | The [OPNsense firewall metrics](#opnsense-firewall-metrics) |
| Interface down, utilization %, bits in / out per second, errors and discards in / out per second (per interface) | One value per interface the rule selects; see [Critical interfaces and per-interface rules](#critical-interfaces-and-per-interface-rules) |
| *label* (custom OID), one per `metric_name` of the [custom OID profiles](#custom-oid-profiles) (not a `text` entry) | The value the poll read (`custom_<metric_name>`); a counter's change per second; a table's `aggregate` of its rows (*highest row* and so on in the label). Through the API the metric is `custom_<metric_name>`, and any other name that starts with `custom_` is refused (`400`) |

A rule is checked against every poll of the hosts in its scope. It fires
and resolves only on a value the poll read: a rule on a metric the poll has
no value for (for example CPU without SNMP) never fires, and neither does a
failed poll, nor a poll without the SSH read for **Route Count** and **VPN
Tunnels Down** or without the interface table for **Interfaces Down** (so
`Route Count < 10` does not fire because a poll read no routes).

Through the API (`POST` / `PUT /api/monitoring/rules`) a `metric` that is
none of the metrics above, a `severity` or `escalate_to` other than
`info`, `warning` or `critical`, and a `rule_type` other than `threshold`,
`rate_of_change` or `no_data` are refused (`400`, the message names the
field).

**Fires on** (`rule_type`) says what a rule on a device metric judges:

| Fires on | The rule fires when |
|---|---|
| **Value** (`threshold`, the default) | The value the poll read meets **Operator** and **Value** |
| **Change per minute** (`rate_of_change`) | The change of the value since the previous read, per minute, meets **Operator** and **Value** (`Route Count <= -10`: the table lost more than 10 routes a minute). The first read after a restart of Plexus has nothing to compare with and judges nothing |
| **No value read** (`no_data`) | The poll read no value of the metric: a failed poll, no SNMP answer, no SSH read. It resolves at the first poll that reads a value. Scope it to the devices that report the metric: on a device that never reads it, it fires at every poll |

- **Critical level (optional)** (`critical_value`): a second level past
  **Value** in the direction of **Operator** (above it for `>` and `>=`,
  below it for `<` and `<=`). A value past it raises the alert at
  **Critical**; an open alert at the rule's own severity is raised to
  critical, with its **escalated** notice, and stays critical until it
  resolves. Only for a rule of severity Warning or Info and one of those
  four operators.
- **Reset level (optional)** (`reset_value`): an open alert resolves only
  once the value is back past this level (at or below it for `>` and `>=`,
  at or above it for `<` and `<=`), not as soon as the trigger is false.
  Between the reset level and **Value** the open alert stays open and no
  new alert is raised. It must be on the clear side of **Value**
  (`cpu >= 90`, reset 70).
- **Held for (min)** (`duration_minutes`, 0 to 10080): the condition must
  hold this long, from the read time of the first poll that met it, before
  the rule fires (together with **Polls in a row**). The time it started is
  stored, so a restart of Plexus does not start the wait again; a change to
  the rule's condition or scope does.

A rule on a per-interface metric is a plain threshold: it takes none of
these (`400`).

**More conditions (optional)** (`conditions`) combine other device metrics
with the rule's own condition: **+ Add condition group** adds a group of
comparisons (a metric, an operator, a value; up to 10 a group, 5 groups).
Each group's comparisons are joined by its own **All (AND)** or **Any
(OR)**, and the rule's own condition and its groups by the match above the
groups. `cpu >= 80` with **All**, and a group `memory >= 90` **Any**
`route_count < 5`, fires when CPU is high and either memory is high or the
routes are few. Every comparison reads the same poll. A metric the poll did
not read is unknown and decides nothing: an **All** with one part false is
false, an **Any** with one part true is true, and otherwise the rule
neither fires nor resolves on that poll. The alert's value is the rule's
own metric, its text names the other values read (`Rule 'busy': cpu = 85.0
>= 80.0; with memory = 95.0`), and past the critical level it is raised to
critical as above. A rule with more conditions has no reset level: it
resolves at the first poll that finds the whole condition false. A no-data
rule and a per-interface rule take no more conditions (`400`).

**Scope.** **Scope: Group** and **Scope: Device** choose the devices as
before. **Scope: Site**, **Scope: Tag** and **Scope: Device type**
(`site_id`, `tag_id`, `device_type`) narrow them: the rule covers the
devices that match every one set (a device's site from its location, a
[tag](custom-fields-and-tags.md) on the device, its device type in
Inventory). Who matches is read once per poll cycle, so a device tagged now
is covered from the next cycle; a device that no longer matches has its
alert of the rule resolved at its next poll (`auto-resolved (rule
removed)`). A rule whose site or tag was deleted covers no device; the rule
card shows **removed site** or **removed tag**.

**Schedule.** **Active on** (`schedule_days`: a weekday mask, bit 0 =
Monday; none checked or all checked: every day), **Active from** and
**Until** (`schedule_start`, `schedule_end`, `HH:MM`; both empty: all day;
an end before the start runs past midnight and belongs to the day it
starts) and **Time zone** (`schedule_time_zone`, an IANA name such as
`Europe/Amsterdam`; empty: UTC) say when the rule is watched. Outside them
the rule is paused: its **Polls in a row** and **Held for** start again,
nothing new is raised, and an alert already open stays open until a poll
inside the schedule finds the condition gone. The rule card shows the
schedule (`Active Mon–Fri 08:00–18:00 Europe/Amsterdam`).

**Test rule** (at the bottom of the form, for a device metric) replays the
rule as it stands in the form over the stored samples of the devices in
its scope, for the last **Test over the last (hours)** (1 to 48; samples
are kept 48 hours), and lists when it would have fired: device, from, to
(**still open** at the end of the window), the highest severity and the
furthest value. It uses the levels, the reset level, **Polls in a row**,
**Held for**, the more conditions (each read from the stored sample of
that metric up to one and a half poll intervals before the rule metric's),
the site, tag and device type scope and the schedule; cooldown,
suppressions and acknowledgements are not replayed. Nothing is saved or
raised. A rule with no scope checks at most 200 devices: narrow it to a
group or a device for the rest.

- **Polls in a row** (default 1, 1 to 100): the rule fires only when its
  condition held at that many polls in a row. For vSphere and Hyper-V values,
  the count survives a restart. For host polls the count is kept in memory:
  after a restart of Plexus the rule waits for that many polls again (use
  **Held for** for a wait that outlasts a restart).
- **Cooldown (min, 0=off)** (default 15, 0 to 1440): an alert of the rule
  that resolved less than this long ago and comes back is opened again
  without a new notification.
- **Escalate After (min, 0=global)** (0 to 1440): see **Escalation** above.
- The rule's alert resolves at the first poll that read the value and found
  the condition gone (with a reset level: back past it). Disabling or deleting a rule resolves its alerts at
  once (`auto-resolved (rule removed)`); a rule whose scope no longer covers
  a host resolves that host's alert at the host's next poll.

### Baseline rules (Configure > Rules, Kind Baseline rules)

A metric rule alerts past a fixed number. A **baseline rule** alerts when a
polled value is unusual for its time: CPU at 70% may be normal at 02:00
during backups and unusual at 14:00. Plexus learns, for each device the
rule covers, the usual value and its spread for each hour of the week
(UTC), and alerts when a poll reads outside that range.

**+ New Baseline Rule** (users who may change monitoring) asks:

- **Name**, and an optional **Description**.
- **Metric**: a value each poll stores, picked from the list (CPU %,
  Memory %, Response time, Packet loss, Route count, Interfaces up or down,
  VPN tunnels up or down) or typed (`cpu_percent`).
- **Severity** of its alerts (Info, Warning, Critical).
- **Standard deviations** (default 2, above 0 up to 10): how wide the normal
  range is, either side of the usual value. A wider range raises fewer
  alerts.
- **Learn from (days)** (default 14, 1 to 90): the window the range is
  learned from. Rollups are kept 30 days, so a longer window learns from
  those 30.
- **Samples an hour needs** (default 100): an hour whose baseline has fewer
  samples behind it is not read, so a new device does not alert while
  Plexus is still learning it.
- **Cooldown (min)** (default 30, 0 to 10080): an alert that resolved less
  than this long ago and comes back opens again without a new notice.
- **Scope**: an inventory group or one device (the device wins); blank
  covers every device.
- **Enabled**.

The table lists each rule with its metric, its range (**±2 standard
deviations**), its learning window and sample minimum, its open alerts
(a link to **Alerts** `?metric=baseline_<metric>`; two rules on one metric
share the count), severity and cooldown, with **Edit**, **Disable** /
**Enable** and **Delete**. Baselines are recomputed every 6 hours for the
metrics of the enabled rules. How the alert is raised and resolved:
[Alerts](#alerts) (baseline deviation).

**The range on charts.** The device page's **Overview** shades the range
learned as normal for each hour behind its CPU %, Memory %, Response Time
and Packet Loss charts, and the alert page shades it behind a baseline
deviation alert's chart. The range is the one the alert reads: the
weekday's own baseline for that hour when it has enough samples, else the
baseline of that hour on any day, widened by the **Standard deviations** of
the enabled rule that covers the device (its own rule first, then its
group's, then one for every device; 2 when no rule covers it). A line under
the chart says how wide the shading is and which rule it comes from. An
hour with no baseline is not shaded, and a chart over a metric with no
baseline has no shading.

Turning off or deleting a baseline rule, or changing its metric or scope,
resolves at once the open alerts of that metric on every device no enabled
baseline rule on it still covers, with no recovery notice
(`auto-resolved (rule removed)`). A device another such rule covers keeps
its alert. Plexus makes the same check each time it starts, so an alert left
open by a rule turned off or deleted on an earlier release closes too.

### Running state checks

**Configure > Rules**, Kind **Running state checks** (`?kind=state`). A
check compares what a device reports now with the value you expect: how many
routing neighbors are up, whether it is the active gateway, whether a route
is there, what a show command prints, or a polled value. It runs on a
schedule, when an alert you name is raised, or both. Where the value
differs, the device gets an alert, which its page header shows with the
other reasons of its state.

**+ New Check** asks:

- **What to read**:

  | Choice | The value | Read on |
  |---|---|---|
  | **Routing neighbors up** | How many BGP, OSPF, IS-IS and EIGRP neighbors are up, or those of one **Protocol** (a platform whose neighbors of that protocol are not read is left out) | Every platform whose neighbors a [state capture](deployments.md#state-before-and-after) reads |
  | **Active gateway (HSRP / VRRP)** | How many groups the device is the active gateway of; with a **Virtual address**, whether it is the active one for that address | Cisco IOS, IOS-XE, NX-OS and IOS-XR, Arista EOS, Juniper Junos, Aruba AOS-CX |
  | **Route in the route table** | Whether the **Prefix** (or `default`) is there, through the **Next hop** and in the **VRF** when you give them | Every platform whose routes a state capture reads, up to 10,000 routes |
  | **Lines of a show command** | How many lines of the output hold a text, or match a regular expression | Any device type that has the command on its allow list ([command runner](command-runner.md)) |
  | **Polled value** | The newest value the polls stored (`cpu_percent`, `route_count`, `custom_<metric_name>` and others) | Every polled device |

- **Expected**: **At least**, **At most**, **Exactly**, **Other than**,
  **More than** or **Less than** a number; for a route or a virtual address,
  there or not there.
- **Severity** of the alert.
- **Run every (min)** (default 15; at least 5, or 1 for a polled value; 0:
  only on alerts).
- **Run on alerts**: up to 10 names, separated by commas. Each is the name of
  an alert rule, an alert's metric (such as `host_unreachable`) or its type
  (such as `syslog`). When such an alert is raised on a device the check
  covers, the check runs on that device at once, though not twice within a
  minute. The alert of another check starts none.
- **Scope**: a device, an inventory group, or every device. A device whose
  type cannot be read this way is left out; a check that none of its
  devices can be read for is refused.

The list shows what each check reads and expects, when it runs, how many
devices **fail**, **pass** or were **not read**, and its open alerts. The
device counts open the results: for each device what was found, since when it
has this result, and what started the last run. **Run now** runs the check on all its
devices. Only the newest result of each device is kept; the alerts are its
history.

Scheduled and alert runs happen while monitoring is enabled.

**Not read is not a failure.** When a device does not answer, refuses the
command or prints something Plexus does not understand, the result is **Not
read** with the reason: it raises no alert and resolves none. The same goes
for a polled value when the device's last polls did not read it. One exception:
a device that refuses a routing protocol's neighbor command does not run that
protocol, so it counts as having no neighbors of it.

**Signing in.** Every choice but **Polled value** opens one SSH session per
device for all the checks due on it, with the service credential, and only to
a device whose address is confirmed and whose monitoring mode is **Full**.
Plexus does not sign in to a device a
[remote poller](remote-pollers.md) polls: it is **Not read** (a **Polled
value** check works there). Only read-only commands on the allow list are
sent, and the text a device prints is not stored.

**Alerts.** A failure raises one alert per check and device (metric
`running_check_<id>`), which resolves when the check passes there. It uses
the default **Cooldown**, is held when acknowledged, and a suppression of the
device for that metric or for all holds it back. Changing what a check reads,
expects or covers drops its results and resolves its alerts, and the check
runs again within a minute; disabling or deleting it resolves them too.

**Who may.** Reading needs the `monitoring` feature; adding, changing and
deleting a check needs **Modify** on it. A check that signs in to devices also needs
**Modify** on `jobs` to add, change or run. A user limited to inventory
groups changes checks of a device or group they may change, sees those of
every device without changing them, and sees results of their own devices
only.

### Critical interfaces and per-interface rules

The built-in `interface_down` alert counts the down interfaces of a host:
an uplink weighs the same as an unplugged access port. Two features look
at single interfaces instead.

**Critical interfaces.** An operator flags interfaces of a host as
critical: on the device page, **Interfaces** tab, click **Mark critical**
in the row of a physical, port-channel or tunnel interface (**Unmark**
removes the flag; API: `PUT /api/monitoring/hosts/{host_id}/critical-interfaces`).
It needs `monitoring.write` and write access to the host. A flagged name
that no table row has (a renamed or removed interface) is listed under
**Other critical interfaces** on that tab, where it can be unmarked.
A flag is kept by interface name, since an ifIndex can change after a
reboot. With `critical_links_auto` on (**Settings > Monitoring**,
default off), every interface of a host with a
CDP or LLDP neighbor that is an inventory host is critical too. The
neighbor table may spell an interface differently from the interface
table (`GigabitEthernet1/0/1` and `Gi1/0/1`): names are compared after the
usual abbreviations.

Each poll that read the interface table raises `interface_critical_down`
(type `status`, critical, one alert per interface, dedup key
`<host id>:interface_critical_down:<interface>`):

- `Critical interface Te1/1/1 is down`: a critical interface reads down
  (an admin down interface is not down);
- `Critical interface Po1 is missing from the interface table`: a flagged
  interface the table does not have. An interface that is critical only
  through its neighbor link and is missing raises nothing.

The alert resolves when the interface reads up or admin down, or is no
longer critical. A failed poll, or a poll without an interface table,
raises and resolves nothing. Cooldown, suppression (by the metric) and
acknowledgement work as for the other poll alerts. Flags and the setting
are cached for up to 5 minutes; a change through the API or the settings
clears the cache, while a new neighbor link is seen within 5 minutes.

**The count alert.** `interface_down_alert_scope` in **Settings >
Monitoring** (**Interface down alerts**): `all` raises the per-host
`interface_down` count for every interface that is down; `critical` does not
raise it, and an open one resolves at the next poll that read the interface
table; `network_links` raises it for the
[links between network devices](#interface-down-alerts-links-between-network-devices)
only. A new install starts on `network_links`. An update keeps what was
chosen, and stays on `all` where nothing was. A rule on the metric
`interface_down` (the count of every down interface) works in any case.

The Dashboard and **Alerts > Right now** follow the same setting. With
`all` the **interfaces down** row counts every interface that is down and
not admin down, and a device with one is a **Warning** on the Dashboard.
With `critical` the row counts only the critical interfaces that are down
(a critical row, "critical interfaces down"), and a device whose only down
interfaces are not critical is no longer a warning: the unused ports of an
access switch stop adding up. With `network_links` the row counts the links
between network devices that are down (a warning row, "network links down"),
and only they make a device a warning. The interface counts of a device (**IF
Down**, the **Interfaces** column) stay every down interface in any case.

#### Interface down alerts: links between network devices

With **Links between network devices** an unplugged or switched-off computer,
printer or phone is never a problem, not even right after it disconnects. A
port that is down counts only when one of these holds:

- it is a critical interface (flagged, or linked with **Linked interfaces are
  critical**);
- it is a port-channel, or a member of one (LACP; on a Meraki switch a link
  aggregation);
- its last known CDP / LLDP neighbor is a switch, router, firewall, access
  point or wireless controller.

**The last known neighbor.** Plexus remembers, port by port, the neighbors
each read of a device found, so an uplink still counts after its CDP / LLDP
entry aged out, and after a restart of Plexus. The memory changes only when
another neighbor is seen on the port. It is filled by topology discovery and
the inventory collection (Cisco Catalyst and the other SNMP and SSH devices)
and by the collection of a Meraki source. Topology discovery is off by
default: turn it on, or most uplinks stay unknown. An update starts with the
neighbors the topology map has at that moment.

**What a neighbor is** is decided by, in this order: the inventory device or
Meraki device it is; what its platform or system description says; the
capabilities it advertises. A phone or a server that also bridges is an end
device. An LLDP neighbor that sends nothing but its name is a computer.

**Not classified.** A port with no neighbor seen yet, or one that does not say
what it is, does not count. The device's **Interfaces** tab shows it in the
**Counts when down** column as **No: not classified**, next to **Yes:** or
**No:** and the reason for every other port. Mark such a port critical to
count it. For a Meraki switch watched through its source, which has no
interface table, the tab lists the ports of the last collection.

**What follows the choice:** the `interface_down` alert, the Dashboard,
**Alerts > Right now**, the device's **Warning** state, the built-in
[SNMP trap](snmp-traps.md) rule **Interface down**, and the Meraki alerts that
say only that a switch port lost its link
([meraki-alerts.md](meraki-alerts.md#ports-that-do-not-count)). An open alert
the new choice does not count closes with no recovery notice: the poll and
trap alerts at the next poll that read the interface table, the Meraki alerts
at once.

Limits of this choice:

- The last neighbor is taken literally. A port that led to a switch and now
  has a computer that sends no LLDP still counts as an uplink, until another
  neighbor is seen on it.
- A link to a network device that speaks neither CDP nor LLDP is not
  classified. Mark it critical.
- The syslog rule **Interface flapping**, alert rules of your own and custom
  trap rules are not affected.

**Per-interface rule metrics.** A rule on one of these metrics is checked
once per interface, with one alert per interface (dedup key
`<host id>:<metric>:rule:<rule id>:<interface>`):

| Metric | Value | Unit |
|---|---|---|
| `if_down` | 1 when the interface is down, 0 when it is up | none |
| `if_utilization_pct` | The higher of the in and out rate against the interface speed | % |
| `if_in_rate_bps`, `if_out_rate_bps` | Traffic in and out since the previous poll | bits per second |
| `if_in_errors_rate`, `if_out_errors_rate` | Errors in and out since the previous poll | per second |
| `if_in_discards_rate`, `if_out_discards_rate` | Discards in and out since the previous poll | per second |
| `if_in_crc_errors_rate` | CRC / FCS errors in since the previous poll | per second |
| `if_in_broadcast_pkts_rate`, `if_out_broadcast_pkts_rate`, `if_in_multicast_pkts_rate`, `if_out_multicast_pkts_rate` | Broadcast and multicast packets in and out (a broadcast storm) | per second |
| `lacp_active_members` | The members of a port-channel bundled now (port-channels only; see [Spanning tree and LACP port-channels](#spanning-tree-and-lacp-port-channels)) | members |
| `if_utilization_p95` | The 95th percentile of the interface's utilization yesterday (checked once a day, see [Capacity rules](#capacity-rules-warn-before-an-interface-fills-up)) | % |
| `if_days_to_threshold` | Days until the utilization trend reaches the rule's threshold (checked once a day) | days |

Which interfaces a rule checks: `interface_scope` `all` (default) or
`critical` (the critical interfaces only), and an optional
`interface_match`, a case-insensitive pattern over the interface name (`Te*`,
`GigabitEthernet1/0/4?`; `*` any text, `?` one character), at most 128
characters. Both must hold. A rule on any other metric has neither (the
API refuses them, `400`).

A message reads `Rule 'Uplink busy': Te1/1/1 if_utilization_pct = 93.2 >= 90`.

- **Not read.** A rate is not read on the first poll of an interface,
  after a counter reset, and for utilization when the speed is 0; the
  error and discard rates also need a second interval. A value not read
  raises nothing and resolves nothing, and **Polls in a row** neither
  breaks nor grows.
- **Not up.** An interface that is not up has no traffic: its rate alerts
  resolve. For `if_down` an admin down interface resolves.
- **Polls in a row** counts per interface.
- **Resolve.** An alert resolves at the next poll that read the interface
  table when the value is back, the interface went down (rates), the rule
  no longer selects it (scope or match changed, flag removed) or it left
  the table. Disabling or deleting the rule resolves them all at once.
- **At most 25 alerts per host and rule**, the interfaces with the lowest
  ifIndex first. When more interfaces match, one more alert of the rule
  says how many (`Rule 'Uplink busy': 7 more interface(s) match beyond the
  25 with their own alert ...`); it resolves when the count is back within
  25. When a lower ifIndex starts to match, the alert of the 25th interface
  resolves to make room.

Limits:

- Only SNMP-polled inventory hosts have an interface table. Interfaces of
  the devices integrations report (Meraki, Cato, AWS, Azure) are not covered.
- An interface alert is not tied to a neighbor host that is down: a down
  switch raises `host_down` and its neighbors' critical interfaces to it
  raise their own alerts.
- A per-interface rule has no baseline; apart from the two capacity rules
  below, its value is the rate of the last poll interval only.

#### Capacity rules: warn before an interface fills up

Two per-interface metrics look at the stored history instead of the last
poll. They are checked **once a day** (UTC), after the day before was added
to the daily [interface history](#interface-history-per-poll-hourly-and-daily),
and no device is contacted.

- **Interface utilization, 95th percentile of yesterday**
  (`if_utilization_p95`), for example `>= 80`: the same daily 95th
  percentile [Capacity](#capacity) shows as the newest day.
- **Interface days until a utilization threshold** (`if_days_to_threshold`),
  for example `<= 30`: the **Days Until** of
  [Capacity](#capacity) with its defaults (a straight line through the daily
  95th percentile of the last 90 days). **Utilization threshold (%)**
  (API: `capacity_threshold_pct`, default 80, above 0 and at most 1000) is
  the percent the days are counted to. An interface already there has 0
  days. One whose trend is flat or falling, or more than about 100 years
  from the threshold, has no date and meets no condition.

Scope, interfaces, severity, cooldown, channels, escalation and suppressions
work as for the other per-interface rules, including at most 25 alerts per
device and rule. **Polls in a row** and the active schedule do not apply.

- **Too little history raises nothing.** The percentile needs two days of
  history, the estimate seven (Capacity itself lists an estimate from two),
  and both need a value for yesterday. Until then an open alert also stays
  as it is.
- **Resolve.** An alert resolves at a daily check where the value no longer
  meets the condition, the rule no longer selects the interface, or the
  interface has had no history for 7 days while the device has some for
  yesterday. Disabling or deleting the rule resolves its alerts at the
  device's next poll.
- **Changes take effect at the next daily check**, so a new or edited rule
  can take up to a day to raise or resolve.
- Only devices whose monitoring mode is **Full** are checked. When a device
  leaves **Full**, the next daily check resolves its open capacity alerts,
  acknowledged ones too, with no recovery notice (setting it to **Off**
  [closes them at once](#monitoring-mode-per-group-and-host)). The check
  looks hourly whether the day's history is ready, so it runs some time
  after midnight UTC; after a restart it is made then if it was not yet.

#### vSphere rule metrics

A rule on one of these metrics is not checked at a
poll. It is checked at each collection of a
[VMware vSphere source](virtualization.md#usage-history-and-alerts-of-a-vsphere-source),
once for every host, virtual machine and datastore that has the value, with
one alert per rule and entity (dedup key
`topo:vsphere:<source id>:<entity type>:<entity id>:rule:<rule id>`):

| Metric | Value | Unit |
|---|---|---|
| `vsphere_cpu_pct` | CPU a host uses, of all its cores | % |
| `vsphere_cpu_mhz` | CPU a host or virtual machine uses | MHz |
| `vsphere_memory_pct` | Memory a host uses, of its memory | % |
| `vsphere_memory_mb` | Memory a host uses, or a virtual machine is given by its host | MB |
| `vsphere_guest_memory_mb` | Memory the guest of a virtual machine is using | MB |
| `vsphere_storage_used_pct` | Space used on a datastore, or on the datastores a host mounts | % |
| `vsphere_storage_used_bytes` | Space used on a datastore, on a host's datastores, or by a virtual machine's files | bytes |
| `vsphere_storage_free_bytes` | Free space of a datastore | bytes |
| `vsphere_storage_capacity_bytes` | Capacity of a datastore | bytes |
| `vsphere_disk_latency_ms` | Highest disk latency of a host or virtual machine | ms |
| `vsphere_net_in_bps`, `vsphere_net_out_bps` | Network traffic in and out of a host or virtual machine | bits per second |
| `vsphere_snapshot_age_days` | Age of a virtual machine's oldest snapshot (0 with none) | days |

- A value the collection did not read changes nothing: a **Value** or
  **Change per minute** rule neither fires nor resolves. A **No value
  read** rule fires on it, only for the kinds of entity that have the
  metric.
- A rule with no scope takes in every vSphere host, virtual machine and
  datastore. A rule with a host, group, site, tag or device type takes in
  only the vSphere hosts that are also inventory hosts in that scope; its
  alert is then raised on that host.
- A muted or not monitored entity raises nothing. When the rule is deleted,
  disabled or moved to another metric or scope, or the entity or its source
  is gone, the alert is closed without a recovery notice.

Plexus saves the count for **Polls in a row** and the start time for
**Held for** per rule and entity. Both carry over when Plexus restarts or
another server using the same database handles the next collection.

Limits: the values change only at a collection (hourly by default), so a
duration starts at the first collection that meets the condition and is
checked at later collections. **Test** replays host polls and reads none
of these values. A rule on these metrics has no baseline.

#### Hyper-V rule metrics

A rule on one of these metrics is not checked at a poll either. It is
checked each time a
[Microsoft Hyper-V server](virtualization.md#usage-history-and-alerts-of-hyper-v-servers)
reports (every 5 minutes), once per server, machine or datastore with the
value. There is one alert per rule and entity (dedup key
`topo:hyperv:1:<type>:<entity id>:rule:<rule id>`; type `device` for
servers and machines, `service` for datastores):

| Metric | Value | Unit |
|---|---|---|
| `hyperv_cpu_pct` | CPU a server uses (Windows itself), or the mean load of a virtual machine's virtual processors | % |
| `hyperv_memory_pct` | Memory a server uses, of its memory | % |
| `hyperv_memory_assigned_mb` | Memory assigned to a running virtual machine, or to all running machines of a server | MB |
| `hyperv_running_machines` | How many virtual machines of a server run | count |
| `hyperv_storage_used_pct` | Datastore space used as a share of capacity | % |
| `hyperv_storage_used_bytes` | Datastore space used | bytes |
| `hyperv_storage_free_bytes` | Datastore free space | bytes |
| `hyperv_storage_capacity_bytes` | Datastore capacity | bytes |

The rules of the vSphere metrics above hold: a value that was not read (a
machine that does not run, a server whose report is old) neither fires nor
resolves a **Value** rule; a rule with no scope takes in every Hyper-V
server, virtual machine and datastore, a rule with a host, group, site, tag or device
type only the servers in that scope (a server is always an inventory host;
a virtual machine or datastore is not); a muted or not monitored entity raises nothing;
and the alert closes without a recovery notice when the rule, the machine or
the server's agent is gone. The same limits apply, with a report every 5
minutes in place of a collection.

### Suppressions (Configure > Suppressions)

Click **+ New Suppression** and fill in **Name**, **Starts At**, **Ends At**
(default: now to 2 hours from now), **Repeat**, **Scope: Group**, **Scope: Device**,
**Metric (blank = all)** and **Reason**. While it is active, matching alerts
are not raised; the poll data is still stored. Each suppression has a badge:
**Active**, **Scheduled** (not started yet) or **Expired** (with its text
dimmed), each in its own colour. Expired suppressions are deleted by the
retention cleanup.

**Repeat** is **Does not repeat**, **Daily**, **Weekly** (pick the
**Weekdays**) or **Monthly** (on the day of the month of **Starts At**).
A repeating suppression is in force from **Starts At** to **Ends At** and
again at the same UTC time of day on every later day, chosen weekday or
month, until you delete it: its badge is **Active** during an occurrence
and **Repeats** between them, and the retention cleanup keeps it. The list
shows its repeat after the times. In the API: `recurrence` (`none`,
`daily`, `weekly`, `monthly`; a repeating one needs `starts_at`) and
`weekday_mask` (weekly: 1 = Monday ... 64 = Sunday); each row carries
`is_active`.

A [maintenance window](maintenance-windows.md#silencing-alerts-and-leaving-sla)
set to silence alerts works as a suppression of every metric for its
groups while it is open, and one set to leave SLA takes its time out of
the devices' uptime.

**Metric** names each kind of interface alert on its own:

| Metric | Silences |
|---|---|
| **Interfaces Down (count per device)** | The per-device `interface_down` count alert |
| **Critical Interface Down** | The `interface_critical_down` alerts of the [critical interfaces](#critical-interfaces-and-per-interface-rules) |
| An entry under **Per-interface alert rules** (**Interface down**, utilization, traffic, errors, discards, LACP members) | The alerts of every alert rule on that per-interface metric |

A suppression matches an alert rule's alerts by the rule's metric, so one on
**CPU** also silences your own rules on CPU.

### Events

**Events > Syslog & traps** lists the syslog messages and SNMP traps Plexus
received, newest first (the alerts that rules raise from them are on the
**Alerts** tab). Every filter runs on the server over all the kept events:

- **Severity** and **Type** (**Syslog** or **SNMP Trap**).
- **Time range**: **All kept** (the default), **Last hour**, **Last 24
  hours**, **Last 7 days**, **Last 30 days**, or **Custom** with a **From**
  and a **To** time (your local time; either may be left empty).
- **Search**: text the message, the sender's address, its hostname, a
  trap's OID or the facility contains, case ignored (`%` and `_` match
  themselves).

The list shows 100 events a page (**Newer** / **Older** under it). The
counts **Matching events**, **Critical+**, **Errors** and **Warnings**
cover every matching event, not only the page, and **Kept N days** under
the first says how long events are kept. Below them two charts count the
same events: **Events per hour** (or **per day** when the window is longer
than three days; UTC buckets), one line per severity group (critical and
above, error, warning, notice and below), and **Top senders**, the ten
senders with the most. With **All kept** the charts cover the whole
retention period.

**Export CSV** next to the search downloads `events.csv` with every event
the same filters, time range and search match (all pages, not only the one
shown, up to the newest 50,000; narrow the time range for more) that you may read: received time, type, severity, hostname, sender
address, whether the sender is in the inventory, facility, transport, OID,
message and the alert it raised (`GET /api/metrics/events/export`). Text a
spreadsheet could read as a formula is prefixed with an apostrophe.

The filters, the time range and the page are kept in the page address
(`/monitoring/events?type=trap&severity=error&q=192.0.2.7&range=24h`), so
Back from a device or alert page returns to the same list.

**Saved searches.** **Save current** keeps the current filters (type,
severity, search and time range) under a name; saving again under the
same name replaces it. Pick one in **Saved search** to apply it; the list
names the saved search the current filters match, and **Delete** removes
it. Saved searches belong to the user who saved them (at most 50 each;
nobody else sees them), and a user with read-only monitoring access may
keep them too. A preset range is saved as a range, so **Last 24 hours**
always means the 24 hours before you open it.

**How long events are kept.** **Settings > Monitoring > Syslog and trap
retention (days)** (`event_retention_days`, 1 to 3650, default 30): older
messages and traps are deleted by the hourly retention pass. A longer
period uses more disk: a busy sender can store thousands of messages an
hour.

Each row names its **Sender**: an inventory host links to its device page;
any other source shows its address with a **Not in inventory** badge (no
alert rule acts on it and it has no device page). An event that raised an
alert, or counted on one that was already open, links to it in the
**Alert** column, named with the rule (`Alert #512: BGP neighbor down`): the
rule whose alert was open on that host when the event arrived and whose
match on the event gives the alert's key. Click a row (or press Enter on
it) to open the event's detail, whose address is
`/monitoring/events?event=<id>`: the full message, the sender, severity,
facility and transport, the alert, the decoded fields (a syslog message's
tag, program and text as the rules read them and the message as received;
a trap's name, OID and varbinds) and every rule that raises or clears on
it. An SNMPv3 trap, or one larger than 1000 bytes, cannot be decoded again
and shows its stored message only. The detail comes from
`GET /api/metrics/events/{id}` (monitoring feature; a user limited to
selected inventory groups reads the events of those groups' hosts only,
never one from a source that is not an inventory host). A trap's raw
datagram, community included, is never sent.

The receivers listen on UDP 1514 (syslog) and 10162 (traps). They are off until
an admin turns them on in **Settings > Syslog & Traps** (see
[administration.md](administration.md#syslog--traps)); after that they start
with Plexus. The Docker stack publishes host port 162 to the trap receiver
and 1514 to the syslog receiver; for devices that can only send syslog to
UDP 514, publish `514:1514/udp` as well. Syslog can also arrive over TCP
(1514) and TLS (6514), whose source address cannot be forged; each
event records how it arrived (`transport`: `udp`, `tcp` or `tls`, see
[syslog-rules.md](syslog-rules.md#transports)).

By default only datagrams whose source is an inventory host address are
received (the listener source allowlist, with a per-source rate limit:
[administration.md](administration.md#listener-sources)), and an SNMPv1 /
v2c trap from an inventory host is stored only when it carries the SNMP
community stored for that host (its SNMP profile, else its group's
settings), for every vendor alike; an SNMPv3 trap from an inventory host
is decoded and stored only when it passes the SNMPv3 checks with the
host's SNMPv3 poll user ([SNMP Traps](snmp-traps.md#snmpv3)).
**Upgrading:** sources that are not inventory hosts, traps whose community
differs from the host's polling community, and SNMPv3 traps from an
inventory host that fail the SNMPv3 checks (stored undecoded before) are
dropped by default; they are counted in the receiver settings
(`syslog_dropped_source`, `trap_dropped_community`, `trap_dropped_v3`,
...).

A trap is stored with its name and decoded varbinds from the trap registry
(`linkDown: ifIndex 12, ifDescr GigabitEthernet1/0/12, ifAdminStatus up,
ifOperStatus down`); with **Type** set to **SNMP Trap** the table shows
the trap name (its OID on hover, or the OID itself for a trap the registry
does not know, whose varbinds read `oid = value`). An SNMPv2c inform is
stored the same way and acknowledged with a Response. During a burst
past the receiver's decode budget, traps are decoded by a separate
process and informs answered when decoded; what does not fit its backlog
is dropped and counted (`trap_deferred`, `trap_decode_dropped`:
[SNMP Traps](snmp-traps.md#bursts)). See
[SNMP Traps](snmp-traps.md) for the traps named per vendor.

Syslog from inventory hosts can also raise alerts, start a config backup
and drift check, and trigger an immediate re-poll: see
[Syslog Rules](syslog-rules.md). Traps from inventory hosts do the same
through the built-in trap rules and your own custom ones, as their own
alert family (metric `trap_<rule>`): see [SNMP Traps](snmp-traps.md).

### Security

**Events > Security (IDS)** lists the security events integrations read
from a device: the intrusion detection (Suricata) alerts of OPNsense
firewalls ([IDS alerts](opnsense-topology.md#ids-alerts)), read with every
collection of the firewall's topology source, every monitoring poll of a
firewall that is an inventory host, and right away when the firewall
forwards a Suricata alert over syslog, and the IPS events of the Cato
events feed ([IPS events](cato-alerts.md#ips-events)). Filter by **Window** (last hour,
24 hours, 7 or 30 days), **Severity** (critical: priority 1, warning:
priority 2, info: priority 3 and up, unknown), **Action** (**Blocked** or
**Detected only**) and **Search** (signature, signature id, category or
address); the tiles count the matching events by severity and how many
were blocked. The list shows 100 events a page, newest first, and
refreshes every minute. Window, filters, search and page are kept in the
page address, so Back returns to the same page. The **Device** links to
its device page when the firewall is an inventory host, else shows the
source's name with a **Not in inventory** badge; the **Alert** column links
an event to the alert of its firewall and signature it counted on
(`Alert #77: IDS alert per signature`). A row opens every field of the
event (`?event=<id>`).

Alerting happens on the server, not in this list: one alert per firewall
(for Cato, per account) and signature for critical and warning events (alert type
`security_event`, metric `ids_alert`), on the firewall's host in the
**Alerts** tab when it is an inventory host, else to the notification
channels. It is counted on every read that brings new events of the
signature, says whether the traffic was blocked or only detected, and
resolves after an hour without a new event of the signature. A mute of the
firewall or Cato site under **Availability & SLA > Integrations**, or a suppression of its host (all
metrics or `ids_alert`), covers these alerts. Events older than the
monitoring retention (**Retention days**) are deleted, and at most 50,000
are kept per source.

#### Stop monitoring a kind of device

To stop monitoring every inventory device of a kind, those there now and those
added later, save a choice for the kind (migration 0247). A kind is a
**Device type**, a **Category**, a **Model**, or several of them; a device
matches when it has all you chose (the model in any case). Three places open
the form:

- **Devices** tab: **Stop monitoring a kind…**
- **Stop monitoring** on an alert group or an alert's page: in the monitoring
  mode dialog (which opens with **Off** chosen), **Stop monitoring every device
  of this kind, including new ones…** fills in what the alerts' devices share.
  Check it: with devices of different models, only what they share is filled in.
- **Monitoring > Configure > Not monitored**: **+ Device kind**.

The form shows how many devices match before you save. While the choice is on,
a matching device is treated as **Off**: not polled, no alert, its open
polling alerts closed with no recovery notice, and not counted. This holds
whatever its own or its group's mode says; neither is changed. A device that
comes to match later, because its type or model changed, is included, and its
open polling alerts are closed at the next poll cycle.

The choices are listed under **Configure > Not monitored**, each with the
number of devices it matches, who added it and when. **Turn off** or delete
one and its devices are monitored again, each as its own or its group's mode
says. Saving the same kind again turns its choice on. Changing a choice needs
Modify on `inventory` and access to all inventory groups; users limited to
some groups see the choices with counts for their groups.

A device's model is often read by the first poll or discovery. A device added
without one does not match a choice by model until the model is known; choose
the device type or category to leave it out from the start.

The API: `GET` and `POST /api/monitoring-kind-rules`, `POST
/api/monitoring-kind-rules/preview`, `POST /api/monitoring-kind-rules/shared`
(from a list of `host_ids`, the device type, category and model they all share,
empty where they differ; it fills in the form from an alert's devices), `PUT
/api/monitoring-kind-rules/{rule_id}/enabled` and `DELETE
/api/monitoring-kind-rules/{rule_id}`.

#### Mute or not monitored rule

For what the integrations collect there are two ways to stop the noise.
**Mute** it (on its row) when you still care about it and expect it back: one
entity or one site, for a while, with its history kept true. Add a **Not
monitored** rule (**Configure > Not monitored**, or **Stop monitoring these**
on the Integrations list) when you do not want it monitored at all: everything
that meets the conditions, now and later, until the rule is turned off or
deleted. One such rule comes with Plexus, for the devices Meraki reports as
dormant: on for a new install, off after an update
([the built-in rule](meraki-topology.md#not-monitored-rules)).
[Suppressions](#suppressions-configure--suppressions) are for
inventory devices and a time window.

### Availability

**Availability & SLA** has three sub-tabs: **Devices**, **Integrations**
and **SLA** (described in [SLA Monitoring](sla-monitoring.md)). **Devices**
and **Integrations** each have their own **Period** (**Last 24h**, **Last 7
days**, **Last 30 days**; kept in the address as `?days=`, so a link can
ask for another, up to 365) and one page: the current state of each row,
with **Outages in the last N days** under it. A row opens what happened to
it over the period, its outages and state changes, in a detail with its own
address, so it can be linked to and **Back** returns to the same list. An
old link to a table (`?view=outages`) opens the same page.

**Devices** (`/monitoring/availability`, the tab's first view) shows
**Devices tracked**, **Currently Up**, **Currently Down**, **Avg Uptime**
and **Outages**, filtered by **Group** (`?group=`). Every poll records a
state change when a device (poll ok or failed) or an interface (up or down)
changes state. A device's name opens its device page; its row (or an outage
row) opens its outages and state changes (`?host=<id>`), whose
**Component** column says which: `device`, or the interface, with links to
the device page and its SLA detail. An outage with no end is **Ongoing**.

**Export CSV** in the toolbar downloads `availability.csv` with the devices the
table lists for the **Period** and **Group** chosen (you see only those you may
read): name, address, the period in days, state, uptime, time with no known
state and down time in seconds, outages, and when the last outage started and
ended (`GET /api/availability/summary/export`). With no device in the group
it holds only the column names. Text a spreadsheet could read as a formula is
prefixed with an apostrophe.

**Integrations** (`/monitoring/availability/integrations`) shows the same
for what Meraki, Cato, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense, vSphere, F5 BIG-IP,
AWS, Azure and GCP report (sites, devices, uplinks, tunnels, services, cloud connections, each named by
its type), with **Tracked**, **Up**, **Degraded**, **Down**, **Avg Uptime**
and **Outages**, filtered by **Source**, **Type**, **State** and a search
(**Stop monitoring these** opens a
[not monitored rule](#mute-or-not-monitored-rule) filled in from them);
see [Availability tracking](meraki-topology.md#availability-tracking).
**Down or alerting** above the list counts the items that are down, degraded
or have an unresolved alert, one row per group, the largest first. **Count
by** picks the group: **Site**, **Type**, **Source**, **Organization** or
**Status reported**. It counts every item the filters list, only those you
may read, and leaves out what is muted or not monitored. **Stop monitoring**
on a row opens the not monitored rule form filled in with the filters and
that group, with its match count; the rule also covers matching items that
are up. A row for items with no site or status reported has no button, as a
rule cannot name that. A
table lists each source's last full collection and last
[status read](#source-status-reads) (**Failed** with the reason when the
last one did not work). Certificates used by OPNsense firewalls and
[F5 BIG-IP virtual servers](f5-big-ip.md#virtual-server-certificates) are listed there too (type
**Certificate**), degraded from 30 days before they expire and alerted per
expiry tier (warning from 30 days, critical from 7 days and once expired;
see [Certificates](opnsense-topology.md#certificates)). Its
**Avg traffic** column gives the mean traffic in and out of the rows
whose vendor reports it ([BIG-IP services](f5-big-ip.md#availability-and-sla);
OPNsense tunnels and OpenVPN servers, see
[Tunnel traffic](opnsense-topology.md#tunnel-traffic); Cato Socket WAN
links and IPsec site tunnels, Meraki AutoVPN tunnels, AWS VPN and Direct
Connect connections, Azure gateway connections and ExpressRoute circuits,
from the vendor's own five- or 20-minute buckets, see
[Tunnel and circuit traffic](meraki-topology.md#tunnel-and-circuit-traffic-of-the-clouds)),
and the entity view shows the charts of what is measured: the latency,
jitter and loss of an OPNsense gateway, a Meraki AutoVPN tunnel, a
[Cisco Catalyst SD-WAN tunnel](cisco-sdwan.md#availability-and-sla) or a
Cato WAN link, latency and loss for Meraki uplinks, the traffic in and out of a tunnel (for OPNsense an
average between two readings: the monitoring polls of a firewall in the
inventory, else its collections).

A row that is not up says why under its state: what the vendor reports
("Cato reports the site "offline": down since ..."), that it is down behind
another entity or an inventory device that is down (the root cause, which
raises the alert), that it was not in the last collection, or that an SLA
target is missed. A row, or an outage's name, opens the **entity view**
(`?entity=<source>:<organization>:<type>:<id>`), the same for every source:
its state and every reason, the status the vendor reported, the inventory
device it is matched to (a link to its device page), the uptime of the
period, the mute (with **Mute** or **Unmute** for an account that may),
each SLA target that applies to it with, when missed, by how much and
against which target (an uptime target links the outages over its window),
its outages and state changes over the period, the measurements, and the
alerts raised about it (its state, failover, certificate expiry and SLA
alerts and the vendor feed alerts about it: a Cato, Cisco ACI, Cisco Catalyst SD-WAN, AWS or Azure feed entry
that names it, a Meraki alert of the Meraki device; each a link to the
alert), with **All alerts of** it: the Alerts list kept to those, every
state (`?subject_kind=entity&subject_ref=<key>`).

### Vendor alerts

What the vendors report themselves is in the one [Alerts](#alerts) list:
an active warning or critical alert of the **Meraki**, **Cato**, **AWS**,
**Azure**, [**Cisco Catalyst SD-WAN**](cisco-sdwan.md#manager-alarms)
and [**Cisco ACI**](cisco-aci.md#apic-faults) feeds
can raise an alert there (on the inventory device it matched,
else with no device). A muted, suppressed or already reported outage need
not raise another alert. The list also includes warnings of the **Cato egress vs cloud
allow-lists** and
[**Cato shared hosts vs Azure**](cato-topology.md#shared-hosts-check-azure)
checks on a device. Pick the feed or check in the **Source** filter
(`?source=meraki`, `cato`, `aws`, `azure`, `cisco_sdwan`, `cisco_aci`, `cato-egress`,
`cato-shared-hosts`): under its alerts the list then shows the feed's own
entries, which also hold what raised no alert (info alerts, muted ones, the
resolved ones with **Show resolved**), or the check's findings. These used
to be the **Vendor alerts** sub-tab (`/monitoring/alerts/vendor`, which now
opens **Alerts**).

Each feed's entries (**Meraki alerts**, **Cato alerts**, **AWS alerts**,
**Azure alerts**, **Cisco Catalyst SD-WAN alarms**, **Cisco ACI faults**) have a search box that matches the alert's name and
message, its device, site or resource, the network, the organization or
account and the event type, a severity filter, and, when the feed has
alerts from more than one organization, account or subscription, a filter
by one. The search and filters run on the server over every stored alert
of the feed, not only the alerts listed: up to 500 are listed, open ones
first (tick **Show resolved** to add the resolved ones). When more match,
it says **Showing the first 500 of N matching alerts - narrow the
search.**; otherwise, while a filter is on, **Showing N of M alerts**
counts what the filters keep of the feed's alerts. **Clear filters** drops
them. Click a column heading (**Severity**, **Alert**, the device or
resource, the organization or account, **Started**, **Last seen**) to sort
the alerts listed by it, and again to reverse it; the list starts with the
open alerts, most severe first. An entry matched to an inventory device
names it as a link to its device page; an entry about an entity the
availability tracker follows (a Cato site or link, a Meraki device, a cloud
resource) opens that entity's view (`?entity=`), and under a device link
**Availability of** it does; the last column says what Plexus did
(an alert raised, notified only, already notified by availability, muted,
listed only).

**Configure > Rules** (Kind **Vendor alert feeds**) (`/monitoring/configure?kind=feed`) holds each
feed's settings with **Poll Now** (administrators; Meraki and Cato settings are also
under Topology > Sources and cloud feeds under Cloud Visibility > Accounts), and **Run Check**
for the two Cato checks, which otherwise run after every Cato collection and
cloud discovery.

### Capacity

Choose a **Metric** (CPU %, Memory %, Route Count, Interfaces Up, VPN
Tunnels Up), a **History** of 30, 90, 180 or 365 days, a **Group** and a
**Threshold**. Plexus fits a straight line through the daily averages of
each host, projects it forward, and lists in **Est. Date** when each rising
host reaches the threshold. Each device's name opens its device page, and
the line under it says why it is listed: its value now, the threshold, the
date its trend reaches it and the history that trend was fitted over ("CPU %
at 72% now, under the 80% threshold; the linear trend of the last 90 days
reaches it on 2027-01-15, in 34 days."). Select the row, or its chart link,
for that metric's chart on the device page's **Overview**
(`/devices/<id>?metric=<metric>`): CPU and memory are outlined among its
charts, any other metric gets its own chart on top. Metric, history, group
and threshold stay in the URL, so Back returns to the same list.

**Interface Utilization Estimates** does the same for links. For each
interface Plexus fits a straight line through its daily utilization from the
daily tier of the [interface history](#interface-history-per-poll-hourly-and-daily)
(kept 400 days by default), over the **History** and **Group** chosen above,
and lists the interfaces that line takes to the **Threshold (%)** (80 when
left blank), soonest first: those already at or over it (**Reached**), then
by **Days Until**. **Daily value** picks the statistic of each day the line
is fitted over: the **95th percentile** of the day's polls (the default, the
usual measure of a busy link), the **Average** or the **Peak**. An interface
needs two days of history; one whose line is flat or falling and still under
the threshold is not listed, nor is one with no speed or bandwidth set (it
has no utilization; see [interface bandwidth](#interfaces-which-are-polled-alias-type-and-bandwidth)).
Each row shows the line's value today (**Now**), its **Trend** in percentage
points per 30 days and the line under the interface says why it is listed
("Utilization (95th percentile) at 60% now on the trend, rising 15% / 30
days; the linear trend of the last 90 days reaches the 80% threshold on
2027-01-23, in 40 days."). The 50 soonest are shown; the line above the
table says how many interfaces are heading for the threshold. Select a row
or the interface for its detail on the device page
(`/devices/<id>/interfaces?if=<name>`); the device name opens its page.
**Daily value** and threshold stay in the URL (`?if_stat=`,
`?if_threshold=`). API: `GET /api/metrics/interface-capacity?range=90d&group=<id>&threshold=80&stat=p95&limit=50`
(the monitoring feature; a user limited to some groups sees only their
devices).

Below it, **DHCP Pools** lists every [DHCP pool](#dhcp-pool-utilization)
you can see, most used first, with its level and, for a pool at
**Warning** or **Critical**, why: the threshold it crossed (utilization or
the minimum of free addresses) and since when, or that the hysteresis holds
it at its level. Its device opens its device page. Select a pool for its
utilization over 24 hours, 7 or 30 days; the history has its own URL
(`?pool=<id>`), and the search and level filter stay in the URL too.

**Top Dropping QoS Classes** names each class's device (a link to its
page) and says why it is listed: what it dropped against what it was
offered, at which read, and whether it raised an alert. Select the row, or
its interface, for that interface's detail on the device page, where the
class's drop history is charted; **Top talkers** under the interface opens
who is using it (the device's **Flow** tab cut to that interface).

### Path tests

A path test is a traceroute from the Plexus server to a target (a host name
or an IP address), run on a schedule with `icmp` or `udp` probes. Every run
is stored with its hops, each hop matched to the inventory host that owns its
address. A path change counts only when two runs in a row show the same new
path, and a single hop that did not answer is never a change. Alerts:
`path_unreachable` (the destination did not answer `failures_to_alert` runs
in a row), `path_changed` and `path_latency` (the destination round trip
time above `latency_warn_ms`). Reading needs `monitoring`; creating,
changing, deleting and running a test is for admins. It needs the Plexus
server on Linux. See [Path Tests](path-tests.md).

### Synthetic probes and services

A synthetic probe is an HTTP, TCP, DNS or ICMP check the Plexus server runs
on a schedule against any target it can reach (a web page, a database port,
a DNS name, an address). A probe is `down` after `failures_to_alert` failed
checks in a row and alerts `probe_down`, `probe_latency` (above
`latency_warn_ms`) and `probe_cert_expiry` (a certificate about to expire);
with a `host_id` the alerts are raised on that host and resolve on their
own. A service groups hosts, interfaces and probes, with required members
and redundancy groups, into one status (`up`, `degraded`, `down`,
`unknown`), a time-weighted uptime, an availability history and an SLA of
its own. Reading needs `monitoring`; probes are created, changed and run by
admins, services with `monitoring.write`. See
[Service Monitoring](service-monitoring.md).

### Certificates

**Devices > Certificates** lists the TLS certificates of the inventory: the one
each host presents on its management ports (443 by default, more per group
and per host), read by a scheduled TLS handshake (daily by default, nothing
sent after the handshake, self-signed certificates read without
verification), manual entries for certificates no check reaches, and the
certificates reported by OPNsense firewalls and
[BIG-IP virtual servers](f5-big-ip.md#virtual-server-certificates) (read only). It is sorted by days
left, with filters for expiring, expired, self-signed and weak
certificates. The read-only source entries use fixed 30- and 7-day expiry
thresholds. For certificates checked on inventory devices, the server
alerts `cert_expiry` (warning within 30
days, critical within 7 and once expired; the thresholds are settings),
`cert_weak` (an RSA key under 2048 bits, an SHA-1 or MD5 signature; info)
and, when turned on, `cert_changed`; an expiry alert resolves when the
renewed certificate is read. A certificate a synthetic probe or the
OPNsense tracker already alerts on gets no second expiry alert. Hosts whose
address awaits an admin's confirmation, and opted-out groups and hosts, are
not contacted. The settings are under Settings > Monitoring > Certificates.
A device page's Hardware tab lists its certificates under **Certificates**, with **Check now**. See
[Certificate Monitoring](certificate-monitoring.md).

## The device detail page

Open it from any list that names the device: its name is a link (see
[From a list to the device and why it is flagged](#from-a-list-to-the-device-and-why-it-is-flagged)).
The tab is in the address (`/devices/<id>/<tab>`; `/devices/<id>` is
**Overview**), and **Back** returns to the list it was opened from.
Its Overview ends with the **Poll history**: the newest 50 polls with
their CPU, memory, interfaces and VPN tunnels up / down, routes and status
(**ok**, **error**, or **partial** for an answered poll that read only
part of a table; hover the status for why).
It uses the time range bar at the top right.

Overview also has a **Graph templates** card with the graphs that graph templates created for the device (see [Graph templates](graph-templates.md)); it is hidden from accounts without the `graph-templates` feature.

**Poll now** in the header polls this one device at once, outside its schedule,
and refreshes the page's charts, health and poll history. It is shown only to
an account with Monitoring write access and write access to the device's
inventory group; the server checks both and answers `403` (read-only group,
or no Monitoring write access) or `404` (a device the account may not see). A
device another poll is already reading is not read twice. When the device is
not polled by this server (a remote poller reads it, its address awaits
confirmation, or it has no SNMP or ping monitoring) the header says why.

**Show on map** in the header opens the Topology map zoomed in on the device
(shown only to an account that may open the map). The Overview's **Neighbors**
table lists the devices this one hears over CDP and LLDP, one row per port:
its port, the neighbor, the neighbor's port, address and protocol. A neighbor
in the inventory opens its own device page and has its own **Show on map**; one
outside the inventory (a phone) shows the name it announced. A neighbor in an
inventory group the account may not read is left out. The Alerts list (**Map**)
and an alert's details (**Show on map**) open the map on the alert's device.

The **Interfaces** tab has a search box above its tables: it keeps the
interfaces whose name, description or status contain every word typed (any
case), in all the tables at once, and the count shows how many of the total
match. An interface with no description is never matched by a word that only a
description could hold (**No description** and **Not read** are not
searched). Each column header sorts every table the same way, and a second
click reverses it: name (numbers in order, so Gi1/0/2 comes before Gi1/0/10),
description, status, speed, in, out and utilization (the last three start
busiest first). The physical interfaces table has its own **Description**
column; interfaces shown as **No description** or **Not read** sort together
(first when ascending, last when descending) and keep name order among
themselves.

Every interface table (physical, port-channel, tunnel, and loopback / management / other) ends with a **Trend** column: a small
line of the interface's traffic (in plus out) over the range chosen above, drawn
from the samples the tab already loaded, so it costs no extra request per row. A
dash means the range holds fewer than two readings for that interface (it was
not polled, or the range is too new); hover the line for where it starts, ends
and peaks.

An interface's detail (click its name) opens with its load: **Speed** (**Unknown**
when the device reports none, and then no percent is shown, since the percent is
the larger of in and out over the speed), **Utilization** (the newest sample of
the range) and **Peak in range**, and the newest **In** and **Out** rates.
**Connected device** names the device heard on that port over CDP or LLDP (the
same list as the Overview's **Neighbors**, matched on the port name whether it is
written short or long), with its port, address and protocol; a neighbor in the
inventory opens its device page, one that is not shows the name it announced. A
neighbor in a group you may not read is not listed, so it reads like a port with
no neighbor. **Optic
levels** lists the open `optic_level_alarm` alerts of that interface, each with the
device's own reading. Plexus reads an optic's light level only when the device
puts it outside its thresholds, so with no alarm open the section says that a level
within its thresholds is not held, rather than showing a value; an interface with no
optic has none either.

**Health**, above the tabs and on every tab, answers why the device is
flagged: its state (**OK**, **Warning**, **Critical**, **Down**,
**Unreachable**), its open alert count (a link to **Alerts** filtered to
it) and one line per open [health reason](#health-reasons), worst first.
Each reason links to what is behind it: the alert, the interface's detail,
the certificate's detail (on the Hardware tab, `?cert=<key>`), the SLA
target, the probe or the service; **What to
check** opens what it means and what to check next. A suppression or
maintenance window in force is named under them; a clean device reads
**Nothing open**.

The info bar shows **Hostname**, **IP**, **Type**, **Liveness**, **CPU**,
**Memory**, **Interfaces** (up / down / admin down), **Uptime** and **Last
Poll**, and the matching IPAM subnet, in the host's VRF, when there is one. A host serving
DHCP pools shows them below, with their [utilization](#dhcp-pool-utilization).

| Liveness | Meaning |
|---|---|
| Healthy (with the ping time) | Ping answered and the SNMP/SSH poll returned CPU |
| ICMP up, SNMP/SSH not responding | Ping answered, but no CPU came back: check credentials, ACLs or the SNMPv3 engine ID |
| Unreachable (no ICMP reply) | No ping reply |
| ICMP disabled | ICMP did not run |

| Tab | Shows |
|---|---|
| **Overview** | CPU %, Memory %, Response Time (ms) and Packet Loss (%) charts, each with the range learned as normal for each hour shaded behind it once a [baseline](#baseline-rules-configure--rules-kind-baseline-rules) is learned; for an APC UPS, [its own charts](apc-ups.md) in place of CPU and memory. Below them, when the device has them, **IP SLA operations** (round-trip time, jitter, loss, MOS) and **Sensors** (temperature, voltage, current), one line per operation or sensor (see [IP SLA statistics and sensor readings](#ip-sla-statistics-and-sensor-readings)) |
| **Interfaces** | Every interface with status, speed, in, out and utilization (its alias and type under its name), each interface's **Polling** choice (monitored or not, and its bandwidth in and out; see [Interfaces: which are polled](#interfaces-which-are-polled-alias-type-and-bandwidth)), traffic charts for the 12 busiest, and the interface addresses. **Errors and QoS by interface** lists the open interface error events (**Ack**, **Resolve**) and each interface with errors or discards in the range or a QoS policy. An interface's name opens its detail (`?if=<name>` in the URL): its traffic, its error, discard and CRC counts with their trend chart (and a chart of broadcast and multicast packets) and error events, and the classes of its QoS service policies per direction with their rates, drops and queue depth at the last read, and a class's history (Cisco IOS / IOS XE; see [QoS policy monitoring](#qos-policy-monitoring)). **Top talkers on** *interface name* in the detail opens the **Flow** tab cut to that interface |
| **Routes** | The watched prefixes of the host and its group, the current route table, the recent per-prefix changes and the diff over a window (see [Route table monitoring](#route-table-monitoring)) |
| **Flow** | Flow records this device exported (hidden when Traffic Analysis is hidden): Top Talkers, Applications, Conversations, Interfaces and Timeline over a window of 1h to 30d. The view, the window and an interface the views are cut to are in the URL (`?view=`, `?window=`, `?if=<name>` or `?if_index=<n>`); an interface's detail, its traffic alert and Capacity link there (see [Who is using an interface](flow-collector.md#who-is-using-an-interface)) |
| **Timeline** | The last 50 alerts, the last 100 syslog messages, the newest 50 edits of the host record and the newest 100 up / down changes of the host and its interfaces in one list, newest first, with a **Kind** filter (All, Alerts, Syslog, Changes, Up / down). An alert opens its alert page; **Correlate** lists deployments and configuration drift in the 30 minutes before it. **Changes** shows every edit field by field, paged |
| **Compliance** | The latest compliance scan results of the host |
| **Hardware** | The hardware components and their changes, then **Certificates**: the host's certificates and **Check now** |

A link to a tab of the older page (`/devices/<id>/alerts`, `syslog`,
`changelog`, `errors`, `qos`, `certificates`) opens its new place (see
[Moved pages](#moved-pages)).

## Rules worth knowing

- **Defaults:** interval 300 seconds (60 to 86400; up to 5% random delay is
  added), CPU and memory thresholds 90%, poll history 30 days.
- **The interval is kept from the start of each sweep.** The next scheduled
  sweep starts one interval after the last one started, not one interval
  after it finished, so a sweep that takes a minute does not push every
  later one a minute back. A sweep that takes the whole interval or longer
  is followed by the next at once; **Recent sweeps** in
  [System health](#system-health-is-plexus-itself-keeping-up) shows how
  long each took.
- **Devices polled at once** (`poll_concurrency`, default 16, 1 to 256):
  how many devices a sweep polls at the same time. Each poll result is
  stored (poll row, alerts, metrics, baselines) as soon as it comes back,
  by up to 8 workers at once, while the other polls go on; a device's
  results are always stored in the order it was polled. Raise the number
  when sweeps take longer than the interval. The thread pool for SSH reads
  is sized from it when Plexus starts, so a raise applies to SSH reads
  after a restart. Keep `APP_DB_POOL_MAX` (30 by default, at most 80)
  above it. Storing takes at most 8 connections, but each device being
  read also looks up its hardware state, wireless controller and last
  configuration backup, one connection each for a moment. With real SNMP
  reads of 400 devices, up to 12 connections were held for reads at 16
  devices at once and up to 26 at 64, when the pool of 30 was full at times.
  With a pool of 10 at 64 the sweep took about a sixth longer.
- **Device poll timeout (s)** (`per_host_timeout_seconds`, default 90, 5 to
  3600): the longest one device's poll (ping, SNMP and the SSH part) may
  take. Past it the poll is stopped, stored as a failed poll ("poll exceeded
  90s") and its place goes to the next device.
- **Retention:** polls, alerts, route snapshots and route changes are deleted after
  **Retention (days)** (1 to 365). Retention runs in its own background job,
  apart from the poll, five minutes after start and then once an hour
  (one Plexus process per hour when several share the database), whether
  polling is on or off; it shows as `monitoring_retention` under
  **Background jobs** in System health. Each table is pruned on its own: a
  delete that fails is logged and the other tables are still pruned. An alert is deleted only once it is closed, that many days after it
  was resolved, cleared or acknowledged; an open alert, and an acknowledged
  one held until its condition clears, is kept however old it is. Metric samples are kept 48 hours, hourly rollups 30 days and daily
  rollups 365 days; interface traffic as its **Interface history** settings
  (per-poll samples 35 days, hourly 60, daily 400 by default; see
  [Interface history](#interface-history-per-poll-hourly-and-daily));
  syslog / trap events **Syslog and trap retention (days)** (30 by default;
  see [Events](#events));
  interface error events 90 days. Metric samples and interface traffic store
  their time as `TIMESTAMPTZ` (read as UTC text, as before) and have 64-bit
  ids; after the upgrade to migration 0144 their older history is moved in
  the background, newest first (see `DATA_RETENTION.md`, "Sample tables").
- **Poll details are stored where they change.** A poll's interface list,
  VPN details and route snapshot are kept on the host's newest poll and on
  the first and last poll of each run in which they did not change
  (interface counters do not count as a change: per-poll traffic is in the
  interface time series). The polls in between store none. Poll history
  read with `include_details=true` fills such a poll from a poll of its run
  and names it in `details_from_poll_id`; the interface counters in that
  `if_details` are the named poll's.
- **Hosts awaiting admin confirmation are not polled.** A host that a user
  who is not an admin added, or whose address such a user changed, shows
  **Awaiting admin confirmation** on the Inventory page. Monitoring, the
  FDM collector and MAC/ARP collection skip it, so the service credential
  and the shared SNMP profile never go to an address an admin has not
  approved. A skipped host is not recorded as down: it gets no poll row,
  availability change or alert, and its SLA shows no data. The cycle
  reports the count as `awaiting_confirmation` with the reason "address
  awaiting admin confirmation". An admin confirms the address on the
  Inventory page; hosts stored before this check existed count as
  confirmed. The legacy default credential is used for the SSH part only
  when it is itself a service credential.
- **Poll Now** runs even when polling is not enabled.
- **Flapping after (changes)** and **Flapping window (minutes)**
  (`flap_change_count`, default 4; `flap_window_minutes`, default 30): see
  [Flapping](#flapping).
- **Host down after (polls)** (`host_down_after_polls`, default 2, 1 to
  10): how many failed polls in a row report a host down and raise its
  `host_down` or `host_unreachable` alert (see
  [Host down and unreachable hosts](#host-down-and-unreachable-hosts)). With
  the default interval of 300 seconds and 2 polls and no status poll, a
  host is reported 5 to 10 minutes after it stops answering; with the
  [status poll](#the-status-poll) at its default 60 seconds, within about
  2 minutes. A poll that timed out, failed with
  an error or was skipped by the backoff counts as a failed poll.
- **Not polled after (intervals)** (`not_polled_after_intervals`, default
  3, 2 to 50): how many of its own poll intervals a host this server polls
  may go without a stored poll before it raises its `not_polled` alert (see
  [A poll that did not happen](#a-poll-that-did-not-happen)).
- **Poll loop behind after (intervals)** (`poll_behind_after_intervals`,
  default 3, 2 to 20): how many poll intervals Plexus's own poll loop may
  go without a finished scheduled sweep before it raises its
  `poller_behind` alert (see
  [System health](#system-health-is-plexus-itself-keeping-up)).
- **Ping decides down** (`icmp_down_detection`, on by default): a host that
  gave no SNMP, SSH or API answer in a poll is down when the ping got no
  reply. So a host with no SNMP profile and no service credential is still
  reported down when it stops answering. The rule never applies to a ping
  that could not be sent (the server may not open the ICMP socket, or the
  address is not valid), nor to a host the FDM poller reads. A host that
  blocks ICMP and has no SNMP profile and no SSH read is reported down
  while the setting is on: assign it an SNMP profile, add a suppression for
  `host_down` on it, or switch the setting off. Off: only a failed SSH
  session, or an ICMP-only host that does not answer, marks a host down.
- **Run diagnosis runbooks when an alert is raised**
  (`diagnosis_on_alert_raise`, off by default): a new alert starts the runbooks
  that name it. See
  [Diagnosis runbooks](diagnosis-runbooks.md#starting-a-runbook-when-an-alert-is-raised).
- **Run show commands when an alert is raised** (`alert_commands_on_raise`,
  default off) and **Run them for** (`alert_commands_min_severity`, default
  `critical`; an unknown value is ignored): see
  [Run the show commands of an alert](#run-the-show-commands-of-an-alert).
- **Interface alerts** (`interface_down_alert_scope`, `all`, `critical` or
  `network_links`, which a new install starts on; `critical_links_auto`, default off): see
  [Critical interfaces and per-interface rules](#critical-interfaces-and-per-interface-rules).
  An unknown scope value is stored as `all`.
- **Spanning tree health**, **LACP member health** (`stp_health_enabled`,
  `lacp_health_enabled`, on by default) and **PVST+ VLANs read**
  (`stp_max_vlans`, default 16, 0 to 256): see
  [Spanning tree and LACP port-channels](#spanning-tree-and-lacp-port-channels).
- **One manual poll at a time.** While a **Poll Now** from any user (or
  the admin run-now) runs, another one is refused with "A manual monitoring
  poll is already running. Try again when it finishes." (`409`). The
  scheduled cycle is not affected and does not block **Poll Now**.
  A device is still polled by one of the two at a time: the poll that
  reaches it second waits for the first and uses its reading.
- **Deleting a host** deletes its polls, alerts, metric samples and host
  graphs.

## Who can do what

| Action | Needs |
|---|---|
| See every Monitoring tab and the device detail page | `monitoring` |
| Poll Now, acknowledge alerts, manage rules and suppressions, mute entities | `monitoring.write` |
| Add, change, turn off and delete not monitored rules | `monitoring.write`, not limited to inventory groups |
| Flag the critical interfaces of a host | `monitoring.write` and write access to the host |
| Change the watched prefixes of a host or a group | `monitoring.write` and write access to the host or group |
| See OID profiles and REST pollers (never a REST poller's secret) | `monitoring` |
| Settings > Monitoring, Settings > Syslog & Traps (the syslog and trap receivers), vendor OID overrides, creating, changing and deleting OID profiles (the poller sends their OIDs to devices with the stored SNMP credentials), creating, changing, deleting and testing REST pollers (the poll sends their secret to their URL) | Admin |
| See path tests and their runs | `monitoring` |
| Create, change, delete and run path tests (the server sends traffic to the target) | Admin |
| See synthetic probes, their checks and services | `monitoring` |
| Create, change, delete, test and run synthetic probes (the server sends traffic to the target) | Admin |
| Create, change and delete services | `monitoring.write` |
| Graph templates, host templates and graph trees | `graph-templates` |
| Device detail **Compliance** and **Flow** tabs | `compliance`, `traffic-analysis` |

A user without `monitoring.write` (or whose access is read only) sees the
alerts, rules and suppressions but not the controls that change them:
**Poll Now**, **Acknowledge** (on a row, in bulk and on the alert page),
**Suppress**, the rules' **New**, **Edit**, **Enable** / **Disable** and
**Delete**, a syslog or trap rule's severity (shown, not changeable),
**Create rule** on unmatched syslog, and **New Suppression** and its
**Delete**.

Acknowledging (**Acknowledge all matching**: `alerts.matching_acknowledged`,
the count and the filters), resolving (**Resolve all matching**: one
`alerts.matching_resolved` entry with the count and the filters), undoing
either (`alerts.bulk_change_undone`, the change and the counts), rules, suppressions, critical interface flags (the host id
and the count), watched prefixes (`route_watches.updated`, the host or
group id and the count), OID profiles, Poll Now and settings changes are written to
the audit log under `monitoring`. The entry for a changed **not monitored** rule
lists its new conditions and, after `was`, the ones it had before.

## API

The full list is in [API reference](api-reference.md).

| Method and path | Purpose |
|---|---|
| `GET /api/monitoring/summary` | Tiles |
| `GET /api/monitoring/polls?group_id=&q=&limit=&offset=&with_total=` | The latest poll per host, by hostname, each with its `health` summary ([Health reasons](#health-reasons)). `q` (up to 200 characters) matches hostname or IP address; `limit` defaults to 200. The answer is a JSON array; with `with_total=true` it is `{"polls": [...], "total": n}`, `total` counting every matching host |
| `GET /api/monitoring/polls/{host_id}/history?limit=` | Poll history of one host |
| `GET /api/monitoring/hosts/{host_id}/health` | The host's state and every open reason, worst first ([Health reasons](#health-reasons)); `404` for an unknown host or one outside your scope |
| `GET /api/monitoring/alerts?acknowledged=&severity=&metric=&source=&host_id=&rule_id=&q=&limit=&offset=&with_total=` | Alerts, newest first. `q` matches hostname, message or metric; `source` keeps the alerts one integration raised, whose metric starts with it and a space (`meraki`, `cato`, `aws`, `azure`, `topology`); `rule_id` those one alert rule raised; `limit` defaults to 200. A JSON array; with `with_total=true`, `{"alerts": [...], "total": n}`. Each alert has `cleared_at` (when the condition went away, or null), `still_active` (1: acknowledged, but the condition is still there), `rule_name`, `reason` (the facts of its [reason line](#health-reasons)) and `guidance_key` ([what to check](#what-to-check)) |
| `GET /api/monitoring/alert-guidance` | The [what to check](#what-to-check) catalog: `{"entries": {<key>: {key, title, description, causes, checks, tab}}}` |
| `GET /api/monitoring/alerts/{id}` | One alert for [the alert page](#alerts): `{"alert", "host", "rule", "notifications", "guidance"}` (`guidance`: [what to check](#what-to-check)). `host` is the inventory host with its monitoring mode, `monitored_by` and `source` (the linked integration device's stored state, or null); `rule` is `{id, name, metric, operator, value, severity}`, or null when there is none or it is on a group you cannot see. `404` for an unknown alert or one of a host outside your scope |
| `GET /api/monitoring/alerts/{id}/commands`, `POST /api/monitoring/alerts/{id}/commands` | The [show commands of an alert](#run-the-show-commands-of-an-alert) and the runs kept with it; run them. See the [API reference](api-reference.md#command-runs) |
| `GET /api/monitoring/incidents?state=&limit=&offset=` | [Incidents](#incidents), newest first: `{"incidents": [...], "total", "open", "all"}`. `state` `open` or `resolved` (empty: both); `limit` 1 to 500 (default 50). Each has `id`, `title`, `cause` (`site` or `root_cause`), `site_id`, `site_name`, `root_host_id`, `root_hostname`, `severity`, `state`, `alert_count` (every alert it has had), `opened_at`, `last_alert_at`, `resolved_at`, and over the alerts you may read `alerts`, `unresolved_alerts` and `hosts`. Only incidents with an alert on a host you may read |
| `GET /api/monitoring/incidents/{id}` | One incident for its page: `{"incident", "alerts"}` (its alerts you may read, newest first, up to 1000, each as in the alert list). `404` for an unknown incident or one with no alert you may read. Each alert of the list and of `GET /api/monitoring/alerts/{id}` carries `incident_id` (null: none); the alert's own page also gets `incident` |
| `POST /api/monitoring/alerts/{id}/acknowledge`, `POST /api/monitoring/alerts/bulk-acknowledge` | Acknowledge one, or up to 1000 |
| `GET /api/monitoring/alert-counts/by-rule` | The unacknowledged alerts each rule raised, for [Configure > Rules](#configure): `{"by_rule": {"<alert rule id>": n}, "by_metric": {"<metric>": n}}`, the alerts no alert rule raised (syslog and trap rules) by metric. Only alerts of hosts you may read |
| `POST /api/monitoring/alerts/acknowledge-matching` | Acknowledge every unacknowledged alert matching `{"host_id", "rule_id", "severity", "q", "metric", "source"}` (all optional, as the alert list reads them; an empty body: every open alert), on hosts you may change. Returns `{"ok": true, "acknowledged": n}` |
| `POST /api/monitoring/alerts/resolve-matching` | Resolve every open or acknowledged alert matching the same filters and `state`, on hosts you may change. Returns `{"ok": true, "resolved": n}`; with `"preview": true` nothing changes and it returns `{"ok": true, "matching": n, "max_id": id}` |
| `GET /api/monitoring/alert-changes` | The bulk acknowledges and resolves you can still undo, with what each undo would restore and leave |
| `POST /api/monitoring/alert-changes/{id}/undo` | Undo one of them |
| `GET/POST /api/monitoring/rules`, `PUT/DELETE /api/monitoring/rules/{id}` | Alert rules. `consecutive` 1 to 100, `cooldown_minutes` and `escalate_after_minutes` 0 to 1440 (`400` outside). A `PUT` with `enabled` false resolves the rule's alerts; `DELETE` resolves them and returns `{ok, alerts_resolved}`. `interface_scope` (`all` or `critical`) and `interface_match` (a pattern, up to 128 characters) for a [per-interface metric](#critical-interfaces-and-per-interface-rules), `""` for any other metric. `rule_type` (`threshold`, `rate_of_change`, `no_data`), `critical_value` and `reset_value` (a number or null), `duration_minutes` (0 to 10080), `conditions` (`{match, groups: [{match, conditions: [{metric, operator, value}]}]}` or null), `site_id`, `tag_id`, `device_type` and `schedule_days`, `schedule_start`, `schedule_end`, `schedule_time_zone`: [Alert rules](#alert-rules-configure--rules-kind-metric-rules) |
| `GET/POST /api/baseline-rules`, `GET/PUT/DELETE /api/baseline-rules/{id}` | [Baseline rules](#baseline-rules-configure--rules-kind-baseline-rules). `name` and `metric_name` 1 to 100 characters, `sensitivity` above 0 up to 10, `min_samples` 1 to 100000, `learning_days` 1 to 90, `cooldown_minutes` 0 to 10080, `severity` `info`, `warning` or `critical` (`422` outside). A `PUT` changes the fields it names; `host_id` or `group_id` null widens the scope |
| `GET/POST /api/monitoring/running-checks`, `PUT/DELETE /api/monitoring/running-checks/{id}` | [Running state checks](#running-state-checks). `read` is `command` (`params`: `command`, `pattern`, `regex`), `neighbors` (`protocol`: `bgp`, `ospf`, `isis`, `eigrp` or empty), `gateway` (`virtual_ip`), `route` (`prefix`, `vrf`, `next_hop`) or `metric` (`metric`); `operator` one of `>=` `<=` `==` `!=` `>` `<`; `expected`; `interval_seconds` 0, or 300 to 604800 (from 60 for `metric`); `on_alerts` up to 10 names; `host_id` or `group_id`, or neither. Every `read` but `metric` also needs `jobs.write`. `400` says what is wrong. A `PUT` changes the fields it names |
| `GET /api/monitoring/running-checks/{id}/results` | `{check, results}`: the newest result of each readable device, `status` `pass`, `fail` or `unread`, `value`, `detail`, `run_on` (`schedule`, `manual`, `alert`), `checked_at`, `status_since` |
| `POST /api/monitoring/running-checks/{id}/run` | Run it now on every device it covers; `202`, or `409` when it is disabled or running |
| `GET /api/baselines?host_id=&metric=`, `POST /api/baselines/compute?host_id=&metric=&learning_days=` | The learned baselines of a host; recompute one host and metric now |
| `GET /api/baselines/{host_id}/{metric}/chart` | The normal range of a host's metric for its chart: `{host_id, metric, sensitivity, min_samples, rule, hours, bands}`. `rule` (`{id, name}` or null) is the enabled rule covering the host whose `sensitivity` and `min_samples` are used (2 and 10 with none); `bands` has 168 entries, index `day_of_week * 24 + hour` (UTC, Monday 0), each `{avg, stddev, lower, upper, sample_count, any_day}` or null; `hours` the 24 any-day baselines |
| `POST /api/monitoring/rules/test` | When a rule (the body of a create, plus `hours`, 1 to 48, default 24) would have fired over the stored samples of its hosts: `{metric, hours, start, end, hosts: [{host_id, hostname, samples, firings: [{started_at, ended_at, severity, peak, polls}]}], hosts_truncated, samples_truncated, firing_hosts, firings}`. Whole-host metrics only (`400` for a per-interface one); at most 200 hosts. Stores nothing |
| `GET/PUT /api/monitoring/hosts/{host_id}/critical-interfaces` | A host's critical interfaces; `PUT` takes `{"if_names": [...]}` and replaces the flagged set |
| `GET/PUT /api/monitoring/hosts/{host_id}/interfaces` | [Interface polling choices](#interfaces-which-are-polled-alias-type-and-bandwidth): `{host_id, interfaces, type_names}`, each interface `{if_index, name, alias, if_type, if_type_name, status, speed_mbps, monitored, skip_reason, setting_monitored, in_bandwidth_mbps, out_bandwidth_mbps}` from the last poll, the interfaces it left out and the stored choices. `PUT` takes `{"if_name", "monitored": true / false / null, "in_bandwidth_mbps", "out_bandwidth_mbps"}` (null: the rules, the speed; a bandwidth above 0 up to 10000000, else `400`) and returns the list |
| `GET /api/monitoring/hosts/{host_id}/ipsec-peers`, `DELETE /api/monitoring/hosts/{host_id}/ipsec-peers/{peer}` | The IPsec peers the [tunnel read](#cisco-ipsec-tunnels) tracks on a host; `DELETE` stops tracking a peer removed on purpose and resolves its alert |
| `GET /api/monitoring/hosts/{host_id}/qos`, `GET /api/monitoring/hosts/{host_id}/qos/history?if_name=&direction=&policy=&class=&parent=&range=`, `GET /api/monitoring/qos/top-drops?limit=&group_id=` | [QoS](#qos-policy-monitoring): a host's classes at its last read, one class's history, the classes dropping the most |
| `GET /api/monitoring/hosts/{host_id}/routes?q=&limit=`, `GET /api/monitoring/hosts/{host_id}/routes/history?prefix=&since=&until=&limit=`, `GET /api/monitoring/hosts/{host_id}/routes/diff?since=&until=` | [Route table monitoring](#route-table-monitoring): the current table, the changes newest first (`limit` up to 2000), the net change of each prefix between two ISO 8601 times (`until`: now, `since`: a day before; at most 366 days) |
| `GET/PUT /api/monitoring/hosts/{host_id}/route-watches`, `GET/PUT /api/monitoring/groups/{group_id}/route-watches` | Watched prefixes; `PUT` takes `{"watches": [{"prefix", "vrf", "expected_next_hop", "note"}]}` (at most 200) and replaces the host's or the group's |
| `GET/POST /api/monitoring/suppressions`, `DELETE /api/monitoring/suppressions/{id}` | Suppressions |
| `POST /api/monitoring/poll-now`, `POST /api/monitoring/poll-now/stream` (progress as server-sent events) | Poll every host now; `409` while another manual poll runs |
| `POST /api/monitoring/hosts/{host_id}/poll-now` | Poll one device now (needs write access to its group); the sweep's figures with `host_id` and a `message` saying why it was not polled; not refused while a fleet poll runs |
| `GET /api/monitoring/hosts/{host_id}/neighbors` | The device's CDP / LLDP neighbors, one row per port (`local_interface`, `neighbor_host_id`, `neighbor_name`, `neighbor_ip`, `neighbor_interface`, `protocol`); a neighbor in a group the caller may not read is left out, one outside the inventory has a null `neighbor_host_id`; `404` for an unreadable device |
| `GET /api/availability/summary?days=` (per host the time-weighted `uptime_pct`, the SLA summary's, `down_seconds` and `unknown_seconds`; `uptime_pct` is `null` with no known state), `/outages`, `/transitions?host_id=&group_id=&entity_type=&start=&end=&days=&limit=` | Host availability. The state changes of `/transitions` are newest first; `start` and `end` (both kept) are ISO 8601 times with a `T` or a space and `Z` or an offset (none: UTC), such as `2026-07-09T10:00:00Z`; anything else is a `400` |
| `GET /api/monitoring/security-events?hours=&severity=&action=&q=&host_id=&limit=&offset=` | Security events (IDS alerts), newest first, with counts; each with `in_inventory` and the `alert` it counted on |
| `GET /api/metrics/events?event_type=&severity=&host_id=&q=&since=&until=&limit=&offset=&with_total=` | Received syslog messages or traps, newest first; each with `in_inventory` and `alert` (`{id, rule_key, rule_name, rule_source, severity, acknowledged}` or null). `q` matches the message, sender address, hostname, OID or facility (case ignored); `since` (kept) and `until` (left out) are ISO 8601 times or `YYYY-MM-DD HH:MM:SS` UTC (anything else, or `until` not after `since`, is a `400`); `limit` up to 5000. `with_total=true` returns `{events, total}` with the number matching |
| `GET /api/metrics/event-volume?event_type=&severity=&host_id=&q=&since=&until=` | The [volume chart](#events): `bucket` (`hour`, or `day` for a window over three days), `since`, `until` (no `since`: the retention period), `retention_days`, `buckets` (`{start, severity, count}`, UTC, oldest first) and `senders` (the ten with the most: `{host_id, hostname, source_ip, count}`); same filters and group scope as the list |
| `GET/POST /api/metrics/event-searches`, `DELETE /api/metrics/event-searches/{id}` | The signed-in user's [saved searches](#events) (`{id, name, filters, created_at}`); `POST` takes `{"name", "filters"}` (`type`, `severity`, `q`, `range`, `since`, `until`, `host_id`; others are dropped) and replaces one of the same name; at most 50 (`400` past that). Monitoring read access is enough; an API token has no saved searches (`401`) |
| `GET /api/metrics/events/export?event_type=&severity=&host_id=&q=&since=&until=` | The event list as `events.csv`: the same filters (no `limit` or `offset`), the newest 50,000 matches the caller may read, newest first |
| `GET /api/metrics/events/{id}` | One received message or trap: `facility_name`, `raw` (syslog), `decoded` (tag, program, text, or trap name, OID and varbinds; `matches`: the rules it raises or clears) and `alert` |
| `GET /api/monitoring/dhcp-pools?host_id=&level=`, `GET /api/monitoring/dhcp-pools/{id}/history?hours=` | [DHCP pools](#dhcp-pool-utilization), most used first, with the thresholds; a pool's samples (`hours` 1 to 8760, default 168) |
| `GET/PUT /api/admin/monitoring` | Polling settings (admin), including `source_status_interval_seconds` ([Source status reads](#source-status-reads)) |
| `GET /api/admin/system-health` | [System health](#system-health-is-plexus-itself-keeping-up) (admin): `poll_loop` (`enabled`, `interval_seconds`, `behind_after_intervals`, `last_sweep_finished_at`, `seconds_since_sweep`, `behind`, `alert_id`), `sweeps` (newest 20: `finished_at`, `duration_seconds`, `manual`, `targets`, `due`, `polled`, `failed`, `backed_off`, `late`, `not_due`, `remote`, `alerts_created`), `loops` (`name`, `task`: `running`, `died`, `stopped` or `unknown`, `died_with`, `reports_passes`, `last_finished_at`, `last_duration_seconds`, `last_failed_at`, `last_error`, `passes`, `failures`), `receivers` (`syslog`, `trap`, `events`, `flow` counters) and `queues` (`kind`, `id`, `name`, `depth`, `size`, `dropped_queue_full`) |
| `GET /api/oid-profiles?vendor=`, `GET /api/oid-profiles/{id}`; `POST /api/oid-profiles`, `PUT/DELETE /api/oid-profiles/{id}` (admin; `host_ids`, `group_ids` assign it) | [Custom OID profiles](#custom-oid-profiles) |
| `GET /api/device-definitions`, `GET /api/device-definitions/{source}/{key}` (`builtin` or `custom`), `GET /api/device-definitions/compare/{key}` | [Device definitions](#device-definitions): list and device usage, YAML export and differences |
| `POST /api/device-definitions` (`body` is YAML), `POST /api/device-definitions/test` (also `host_id`), `POST /api/device-definitions/support-file` (`host_id`), `PUT/DELETE /api/device-definitions/{key}`, `POST /api/device-definitions/{key}/enabled` | Admin: create or import, preview, make a [support file](#a-support-file-for-a-device-no-definition-fits), edit, delete, enable or disable. Send the listed `updated_at` with changes (query parameter on delete). |
| `GET /api/rest-pollers`, `GET /api/rest-pollers/{id}`; `POST /api/rest-pollers`, `PUT/DELETE /api/rest-pollers/{id}`, `POST /api/rest-pollers/{id}/test` (`{host_id}`) (admin) | [REST pollers](#rest-pollers) |
| `GET /api/monitoring/hosts/{id}/custom-values` | The latest custom OID values of a host: `metric`, `row_label`, `label`, `num_value`, `text_value`, `read_at` |
| `GET /api/snmp-mibs`, `GET /api/snmp-mibs/objects?q=&limit=`; `POST /api/snmp-mibs` (`{filename, content}`), `DELETE /api/snmp-mibs/{id}` (admin) | [MIBs](#mibs-and-the-snmp-walk) |
| `POST /api/oid-profiles/walk` (`{host_id, oid, max_rows}`, admin) | [The SNMP walk](#mibs-and-the-snmp-walk): `rows` of `oid`, `value`, `name`, `enum`; `truncated`, `error` |
| `GET /api/monitoring/probes`, `GET /api/monitoring/probes/{id}/results?hours=`; `POST /api/monitoring/probes`, `POST /api/monitoring/probes/test`, `PUT/DELETE /api/monitoring/probes/{id}`, `POST /api/monitoring/probes/{id}/run` (admin) | [Synthetic probes](service-monitoring.md#synthetic-probes) |
| `GET/POST /api/monitoring/services`, `GET/PUT/DELETE /api/monitoring/services/{id}`, `POST /api/monitoring/services/evaluate` (admin) | [Services](service-monitoring.md#services) |
| `GET/POST /api/monitoring/certificates`, `GET/PUT/DELETE /api/monitoring/certificates/{id}`, `POST /api/monitoring/certificates/hosts/{host_id}/check`; `GET/PUT /api/admin/monitoring/certificates/settings`, `GET /api/admin/monitoring/certificates/overrides`, `PUT /api/admin/monitoring/certificates/overrides/{scope}/{id}` (admin) | [Certificate Monitoring](certificate-monitoring.md#api) |

Create a rule for one group:

```json
POST /api/monitoring/rules
{
  "name": "Branch CPU high",
  "metric": "cpu",
  "operator": ">=",
  "value": 85,
  "severity": "warning",
  "group_id": 3,
  "channel_ids": ["ops-email"]
}
```

The answer is `{"id": 7}`. A missing name or metric, or an unknown
operator, gives `400`. Acknowledging several alerts takes
`{"alert_ids": [101, 102, 103]}` and answers
`{"ok": true, "acknowledged": 3}`.
