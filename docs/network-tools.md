# Network tools

The Network Tools page has four tools:

- **MAC Tracking** finds where a device is connected. It searches the MAC
  address tables and ARP tables that Plexus collects from switches and
  routers, and records when a MAC address moves to another port or VLAN. It
  can alert when a chosen address appears or moves, or when an address is
  seen for the first time, and it lists the free ports of each switch.
- **Traffic Analysis** shows who sends the most traffic, which services carry
  it, and how it changes over time. It reads the NetFlow, sFlow and IPFIX
  records that devices export to Plexus.
- **Reachability** traces one destination and traffic from many source
  networks at once, for example which user VLANs cannot reach a file server
  on `tcp/445`. See [Reachability sweep](path-trace.md#reachability-sweep).
- **Summarize** finds the fewest routes that cover a list of addresses and
  checks each route against the collected networks. See
  [Summarize addresses](path-trace.md#summarize-addresses).

## Where it is and what you need

- Open **Observe > Network Tools** in the sidebar. Each tool is a tab.
- The **MAC Tracking** tab needs the `mac-tracking` feature. The **Traffic
  Analysis** tab needs the `traffic-analysis` feature. The **Reachability**
  and **Summarize** tabs need the `topology` feature, since they work on the
  networks collected from the topology sources. You see only the tabs you
  have access to.
- MAC Tracking collects from hosts whose inventory group has SNMP turned on.
  It first tries SSH with the service credential (or the default credential)
  set in Settings, on platforms whose driver can read the MAC table. It falls
  back to SNMP for the MAC table. ARP is always read over SNMP.
- Traffic Analysis needs the flow collector to be on and devices exporting to
  it. See [NetFlow / sFlow / IPFIX](flow-collector.md) for setup, ports and
  retention.

## MAC Tracking

The tab has six views: **Search**, **Moves**, **Watch List**, **New
Addresses**, **Free Ports** and **By Host**.

### Collect the tables

Select **Collect Now** at the top of the tab. Plexus walks every host in
every group with SNMP turned on. This runs in the background. While it runs,
a banner shows how many hosts are done and how many MACs and ARP entries it
has found so far. When it ends, a banner shows the totals. If some hosts
returned partial data or none, open the diagnostics line to see why.

Only one full collection runs at a time. Starting a second one while the
first runs gives the error "A full MAC/ARP collection is already running".

From a host that returned any entry, a collection also reads the ports (name,
link, VLAN, speed) over SNMP, for [Free Ports](#free-ports).

#### Collect on a schedule

An admin turns the schedule on under **Settings > Discovery > MAC tracking**:
**Collect MAC and ARP tables on a schedule** and **Interval (seconds)** (300
to 86400, default 1800), then **Save Schedule**. It is off by default. With
several Plexus servers on one database, one of them runs each collection, and
a restart does not start an extra one.

While the schedule is off, scheduled topology discovery collects the MAC and
ARP tables of each host it walks, as before. While it is on, discovery leaves
them alone, except for groups whose SNMP profile infers links from the MAC
tables: those links need a fresh table.

An OPNsense firewall added as a Map source adds its ARP and NDP tables with
every collection of that source, as the ARP table of its inventory host
(the firewall must be imported into the inventory first). They fill in the
**IP Address** of MAC rows that switches saw without one and show under
**By Host** for the firewall. See
[OPNsense in the Topology Map](opnsense-topology.md#arp-ndp-and-dhcp-leases).

IPAM reads these tables too: an address in an ARP or NDP table in the last
7 days counts as in use in its subnet, and the subnet drill-down shows the
switch port its MAC address was last learned on. So do the IPv4 and IPv6
addresses a Meraki client listed here had in the last 7 days (in the global
table). See
[Addresses seen on the network](ipam.md#addresses-seen-on-the-network).

### Search for a device

1. Open **Search**.
2. Type a MAC address, an IP address, a port name, or a Meraki client name
   in the search box. MAC addresses match in any format: with `:`, `-`, `.`
   or no separator. Part of a value also matches, for example the first 6
   hex digits of a MAC address. A Meraki client's IPv6 address finds it
   too, a whole one in any spelling; its row shows the client's IPv4
   address.
3. Select **Search**. Select **Clear** to go back to the full list.

With no search, the list shows the most recently seen entries.

| Column | Meaning |
|---|---|
| **MAC Address** | The MAC. A description and manufacturer show under it when known. |
| **IP Address** | The IP learned from an ARP table for this MAC. |
| **Seen On** | The switch (inventory host) that reported the MAC. A **Meraki** badge marks a client reported by a Meraki device, with its network name. |
| **Port** | The port the MAC was learned on. For a wireless Meraki client, the SSID. |
| **VLAN** | The VLAN the MAC was learned on. |
| **Type** | The entry type, for example `dynamic`. |
| **First Seen** / **Last Seen** | When Plexus first and last saw this entry. |

Select **History** on a row to see each place this MAC was seen: time,
switch, port, VLAN and IP. History is not available for Meraki clients.

The tiles above the search box show **Total Entries**, **Unique MACs**,
**Switches Reporting**, **Meraki Clients** (when there are any) and **Last
Collected**. Meraki clients come from a Meraki collection on the Topology
page, not from **Collect Now**.

### Review moves

A move is recorded when a MAC changes port or VLAN on the same switch. The
same MAC seen on another switch is not a move: a MAC is normally visible on
its access switch and on every uplink switch at once. Sightings on uplink
ports are not used for moves. The first time a MAC is seen on a switch only
sets its starting point.

1. Open **Moves**.
2. Choose a status (**Open**, **Acknowledged** or **All statuses**) and,
   if you want, one switch (**All switches** shows every switch).
3. Read the list:

   | Column | Meaning |
   |---|---|
   | **MAC Address** | The MAC that moved. |
   | **Changed** | What changed: `port`, `vlan`, `ip`, or several of them. |
   | **From** / **To** | Switch and port, VLAN, and IP before and after. |
   | **Detected** | When the move was found. |
   | **Status** | `open` (yellow) or `acknowledged` (green). |

4. Select **Acknowledge** on a row when you have checked the move, or
   **Acknowledge all open** to acknowledge every open move on every switch.
5. Select **Log** to see the event's history: when it was detected and who
   acknowledged it.

The tiles show the number of **Open**, **Acknowledged** and **Total** moves.

### Watch an address

**Watch List** raises an alert when a chosen MAC address appears or moves, for
example a device that was stolen, or a printer that must stay where it is.

1. Open **Watch List** and select **Watch address**.
2. Enter the **MAC address** in any format and a **Name**.
3. Choose **Alert when it appears**, **Alert when it moves to another port or
   switch**, or both, and the **Alert severity**.
4. Set **Counts as away after (hours)** (1 to 8760, default 24).
5. Select **Save watch**.

- An address **appears** when it is seen for the first time since you added
  it, or again after it was away for at least that many hours. A switch
  forgets an idle device within minutes, so a shorter silence is not an
  alert. An address that is on the network when you add it starts from there,
  with no alert.
- It **moves** when it is learned on another port or another switch. A change
  of VLAN on the same port is not a move.

The list shows where each address was last seen and when. **Away** means the
newest collection did not see it.

Plexus compares the tables of all switches after a collection has finished,
because a switch on the way also lists the address, on its uplink. A port
counts as an uplink when it holds more than 20 addresses or when topology
discovery found another switch on it. When an address is seen on uplinks only,
the list says it is on **a link between switches**, and a known port is kept.
A switch that was not read for two intervals (at least 2 hours; 24 hours when
nothing runs on a schedule) no longer counts.

Meraki clients are watched too, after each Meraki collection. A wireless
client that roams between access points of one network has not moved.

### New addresses

**New Addresses** raises an alert when a MAC address is seen that Plexus has
never seen before in the place you choose.

1. Open **New Addresses** and select **Add rule**.
2. Enter a **Name** and choose what to **Look at**: every switch and Meraki
   network, some inventory groups, some devices, or every Meraki network.
   **VLANs** narrows it, such as `10, 20-22`.
3. **Learn without alerting for (hours)** (0 to 720, default 24) gives a new
   rule time to see the devices that are not always on.
4. **Skip private (random) addresses of phones and laptops** leaves out
   addresses a device made up for itself. Phones change them, so on a guest
   network each would be new again and again.
5. Select **Save rule**.

- Every address Plexus has ever seen there is known, also after its MAC
  history was pruned. The first read of a new switch or Meraki network is its
  starting point and raises nothing.
- Each rule knows its own place: an address known in one group is new to a
  rule that looks at another.
- One collection raises at most 20 alerts per rule, and one more alert that
  counts and names the rest.

The alerts of both views are in **Monitoring > Alerts** (source **Watched and
new addresses**) and go to your notification channels; a notification rule can
pick them by the sources `watched_address` and `new_address`. They are about
the address, not the switch, so the switch's health does not change. They do
not clear by themselves: acknowledge or resolve them. A suppression or
maintenance window that covers the switch holds them back, and they are not
raised later. Deleting a watch or rule closes its open alerts.

### Free ports

**Free Ports** counts, for each switch, the ports you can use, and **Show
ports** lists them. Choose how long a port must be unused under **Free when
not used for** (7, 30, 90 or 180 days). **Export CSV** downloads the free
ports of every switch.

| Status | Meaning |
|---|---|
| **Free** | No link, and no link or MAC address seen for the chosen time. |
| **In use** | The port has a link. |
| **Used recently** | No link now, but used within the chosen time. |
| **Not sure yet** | No use seen, but Plexus has read this port for less than the chosen time. |
| **Unknown** | The switch did not say whether the port has a link. |

A switch is listed once a collection has read its MAC table and its ports.
Plexus starts to count when it first reads a port, so after an upgrade every
unused port is **Not sure yet** until the chosen time has passed. It sees a
port when it collects: a device that was connected only between two
collections is missed, so a shorter interval gives a better answer. Only
physical ports are listed, not VLAN interfaces, port channels or management
ports. **Shut down** marks a port that is switched off in the configuration.

### Find hosts that return nothing

Open **By Host** to see what each inventory host returned.

| Filter | Shows |
|---|---|
| **Silent** (default) | Hosts with SNMP on that returned no MAC entries. |
| **Reporting** | Hosts that returned at least one MAC entry. |
| **All hosts** | Every host. |

The table shows **Host**, **IP**, **Group**, **SNMP** (`enabled` or `off`),
**MAC rows**, **Unique MACs**, **ARP rows** and **Last MAC seen**. A
`silent` badge marks a silent host. Common causes are a device that does not
bridge, wrong SNMP credentials, an ACL that blocks the poller, or a device
that needs per-VLAN SNMPv3 contexts.

Select **Collect** on a row to walk that one host now. The result shows
under the row: the numbers collected and any error messages. **Collect** is
turned off for a host whose group has SNMP off.

## Traffic Analysis

### Choose what to see

- Use the time bar at the top of the page to choose the window. The flow
  views support up to 7 days. A longer range is cut to 7 days, and the page
  says so.
- Use **All hosts** to choose one exporting device, or keep all of them.
- The badges on the right show whether the **NetFlow** and **sFlow**
  listeners are `running` or `stopped`.

### Views

| Tab | What it shows |
|---|---|
| **Top Talkers** | Two charts and tables, **Top Sources** and **Top Destinations**: the 10 IP addresses with the most bytes, with **Traffic** and **Flows**. |
| **Top Applications** | The 15 largest destination port and protocol pairs by bytes. Well known ports show a service name. |
| **Conversations** | The 15 source and destination IP pairs with the most bytes, with **Traffic** and **Flows**. |
| **Timeline** | Traffic in bits per second over the window. |
| **Exporters** | Every device that has sent flows to Plexus. |

With the [optional GeoLite2 ASN database](../deploy/DEPLOYMENT.md#netflow-network-labels-optional),
Top Talkers labels matched public IPs with their network operator and ASN. The
address stays visible. The label identifies a network, not a website or app;
private or unmatched addresses show only the IP.

The timeline groups records into buckets: 1 minute for a window of 1 hour,
5 minutes up to 6 hours, and 15 minutes for longer windows. The last bucket
may show too little if it has not closed yet.

The **Exporters** table has these columns:

| Column | Meaning |
|---|---|
| **Exporter IP** | The source address of the flow packets. |
| **Host** | The inventory host with that address, or `(unresolved)`. |
| **Type** | The flow protocol and version, for example `netflow_v9`, `ipfix` or `sflow_v5`. |
| **Packets** | Flow packets received from this exporter. |
| **Sampling** | The sampling rate, shown as `1:N`, when the exporter reports one. |
| **First Seen** / **Last Seen** | When packets from this exporter first and last arrived. |

If no device has exported yet, the tab says to send NetFlow v5, v9 or IPFIX
to UDP 2055, or sFlow v5 to UDP 6343 (the default ports).

## Rules worth knowing

- **MAC table entries are not removed on a schedule.** An entry stays until
  a newer collection updates it or an admin calls the cleanup endpoint, which
  removes entries not seen for a number of days (default 30) on every host.
- **Move events and MAC history are pruned** after 90 days by default. The
  pruning runs every hour. What **New Addresses** knows is not pruned: it is
  deleted with the switch or the Meraki organization.
- **Search returns up to 5,000 rows** by default. The API allows up to
  50,000.
- **The moves list shows up to 500 events** in the page. The API allows up
  to 1,000 per request.
- **The flow views read raw flow records.** Raw records are kept for 48
  hours by default (see [NetFlow / sFlow / IPFIX](flow-collector.md)), so a
  7 day window shows only what is still kept.

## Who can do what

| Action | Needs |
|---|---|
| Search, view moves and the by-host table | The `mac-tracking` feature |
| Acknowledge moves | The `mac-tracking` feature |
| Collect now | `mac-tracking` and `inventory.write` (a collection signs in to the switches) |
| See the watch list, the new-address rules and the free ports | The `mac-tracking` feature. A user limited to some inventory groups sees the free ports of their switches, and no watch list or rules, since those cover every switch |
| Change the watch list and the new-address rules | `mac-tracking` and `inventory.write`, and the whole inventory |
| Set the collection schedule | Admin |
| Call the cleanup endpoint | Admin, or the server API token |
| See traffic views and exporters | The `traffic-analysis` feature |
| Turn the flow collector on or off, change its ports and retention | Admin |

Admins pass every feature check. Acknowledging moves and changes to the
schedule, the watch list and the rules are written to the audit log under the
`mac-tracking` category.

## API

All routes are under the same session and CSRF rules as the rest of the
Plexus API. Examples use invented data. See
[API reference](api-reference.md) for the full list.

```
GET  /api/mac-tracking/search?query=&limit=
GET  /api/mac-tracking/stats
GET  /api/mac-tracking/by-host
GET  /api/mac-tracking/host/{host_id}
GET  /api/mac-tracking/history/{mac_address}
POST /api/mac-tracking/collect[?host_id=]
GET  /api/mac-tracking/collect/jobs/{job_id}
POST /api/mac-tracking/cleanup?days=30
GET  /api/mac-tracking/moves?status=open|acknowledged&host_id=&limit=
GET  /api/mac-tracking/moves/summary
POST /api/mac-tracking/moves/{event_id}/acknowledge
POST /api/mac-tracking/moves/acknowledge-all
GET  /api/mac-tracking/watches
POST /api/mac-tracking/watches
PUT|DELETE /api/mac-tracking/watches/{id}
GET  /api/mac-tracking/new-address-rules
POST /api/mac-tracking/new-address-rules
PUT|DELETE /api/mac-tracking/new-address-rules/{id}
GET  /api/mac-tracking/free-ports?days=30&group_id=
GET  /api/mac-tracking/free-ports/{host_id}?days=30
GET  /api/mac-tracking/free-ports/export?days=30&group_id=&host_id=
GET|PUT /api/admin/mac-tracking

GET  /api/flows/top-talkers?hours=&direction=src|dst&host_id=&limit=
GET  /api/flows/top-applications?hours=&host_id=&limit=
GET  /api/flows/top-conversations?hours=&host_id=&limit=
GET  /api/flows/timeline?hours=&bucket_minutes=&host_id=
GET  /api/flows/overview?parts=&hours=&limit=&bucket_minutes=&host_id=&if_name=&if_index=
GET  /api/flows/status
GET  /api/flows/exporters
```

`POST /api/mac-tracking/collect` with `host_id` walks one host and returns
the result at once. A host whose group has SNMP off gives `400`. Without
`host_id` it starts a background job:

```json
{ "job_id": "3f2a9c", "status": "running", "hosts_total": 48 }
```

Poll `GET /api/mac-tracking/collect/jobs/{job_id}` until `status` is no
longer `running`. The `result` has `macs_found`, `arps_found`,
`hosts_collected`, `errors` and `host_errors`.

A search result row (some fields left out):

```json
{
  "mac_address": "00:00:5e:00:53:01",
  "ip_address": "192.0.2.25",
  "hostname": "access-sw-01",
  "host_id": 42,
  "port_name": "Gi1/0/12",
  "vlan": 20,
  "entry_type": "dynamic",
  "first_seen": "2026-11-01 08:00:00",
  "last_seen": "2026-11-14 09:30:00"
}
```

`POST /api/mac-tracking/moves/acknowledge-all` takes
`{"event_ids": []}`. An empty list acknowledges every open move; a list of
ids acknowledges only those. The answer is
`{"ok": true, "acknowledged": <count>}`.

A watch takes `{"mac_address", "name", "alert_appears", "alert_moves",
"absent_hours", "severity"}` (`409` when the address is watched already). A
rule takes `{"name", "enabled", "scope": "all|groups|hosts|meraki",
"scope_ids", "vlans", "skip_randomized", "severity", "learn_hours"}`;
`learn_hours` counts when it is created. At most 500 addresses can be watched
and 50 rules kept. The schedule is `{"enabled", "interval_seconds"}`.

The flow endpoints accept `hours` from 1 to 168 and `limit` from 1 to 100.
`bucket_minutes` on the timeline is 1 to 60.
