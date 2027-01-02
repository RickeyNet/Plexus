# Path trace - Usage Guide

**Path Mode** on the Topology page (**Network → Topology**) draws how the
devices, sites and subnets you pick are joined on the map. Between two
subnets or IP addresses it now also traces the flow hop by hop. At every
device on the way it lists, in the order the device applies them, the
policies, ACLs, security groups, NAT rules and route lookups the flow hits.
It does this for the request and for the replies, says whether routing is
asymmetric, and lets you reverse the source and the destination.

The trace reads what the sources on the map collected: Meraki
organizations, Cisco FMCs, [Cisco ACI](cisco-aci.md#topology-map-and-path-trace),
[Cisco Catalyst SD-WAN](cisco-sdwan.md#topology-map-and-path-trace),
Palo Alto Panoramas, Cato accounts, Appgate SDP
collectives, OPNsense firewalls, [F5 BIG-IP appliances](f5-big-ip.md#topology-map-and-path-trace),
AWS accounts, Azure subscriptions, GCP projects, the routes Plexus captured from inventory devices
over SSH and, for inventory devices whose platform Plexus reads (Cisco IOS, IOS-XE, NX-OS, IOS-XR,
ASA and FTD, Arista EOS, Juniper Junos, Fortinet FortiOS, Aruba AOS-CX and AOS-Switch), the access
lists, policies, NAT rules, addresses and static routes of their latest configuration backup. It never
reports as allowed what it could not look at: what a source does not
collect is listed at that hop, and is *unknown* when the flow depends on
it.

- Permission: the `topology` feature
- API: `GET /api/topology/path`, see [API reference](#api-reference)
- To be told when a path changes, see [Saved paths](#saved-paths); for the path of
  last week, see [A trace as of a past date](#a-trace-as-of-a-past-date)
- To check many source networks against one destination, or many, at once, see the
  [Reachability sweep](#reachability-sweep)

## Picking the ends

Turn on **Path Mode** in the toolbar, then pick up to six ends. Every pair of
picks is a leg of the path.

- **Subnets and addresses are traced.** Choose a subnet in **Add a subnet or
  IP address**, or type an IP address or a network and press Enter. The most
  specific collected subnet that holds it is used; when several sites have
  it, an **is at** list appears next to the box with those sites: pick the
  one you mean (the suggestion list only matches the text typed, so it
  cannot offer them). The same list appears when you choose a subnet that
  two sources list with the same range, site name and subnet name: each
  entry is traced at its own device. Every entry ends with the source that
  holds it in brackets (the name of the Meraki organization or Cato account,
  for example, or **AWS**, **Azure**, **GCP** or **Inventory**), so two
  entries that otherwise read the same can be told apart. The exported
  topology file asks the same way, in the list below its subnet box: it
  carries no source names, so each entry there ends with the name of the
  device that holds it. A typed address is kept as the
  end, so rules and security groups are matched against that address
  rather than the whole subnet. The private address of a virtual machine in
  an AWS VPC, an Azure VNet or a GCP network counts as a network of its own,
  so typing it picks that network even when a Meraki vMX site or a Cato
  site declares the same range. Cloud networks are not ranked against each
  other: when two VPCs, VNets or GCP networks hold the address, **is at**
  lists both with their account and network name, even when only one has a
  collected machine with that address.
- **A virtual machine can be an end.** Type the name of a virtual machine
  of a vSphere source or a Hyper-V server and press Enter: the trace runs
  from or to the first IPv4 address its guest reports (else its first
  address), in the subnet that holds it. The name must be whole; capitals
  do not matter. If Plexus also collected that DNS name and its address
  from a cloud service, the trace uses the service. Type the machine's IP
  address instead in that case, or when two machines share a name or the
  guest reports no address (it is off, or its tools do not run).
  The machine must be on a host shown on the
  [map](virtualization.md#hosts-on-the-topology-map).
- **Inventory devices are in the list.** The VLAN interfaces (SVIs, named
  `VLAN <id> <description>`), connected networks and static routes of every
  inventory device on the map are listed with the device's inventory group
  as the site, from its latest route capture and configuration backup. A
  network both an inventory device and another source hold (a transit
  network between a switch and a firewall) is in the list twice; pick the
  device you mean.
- **Devices and sites draw the path only.** A device clicked on the map or a
  site typed into **Add a site** has no address to trace. A leg between a
  subnet and a device says which end to add with the subnet box instead.
  The exception is a remote user (a person icon): it has one address, so a
  click picks it with that address and its legs are traced.
- A subnet stands for the device that owns it: the site's appliance (the
  primary of a Meraki warm-spare pair, which holds the site's AutoVPN
  tunnels), the L3 switch holding its SVI, the FTD it is connected to, the
  VPC or VNet router, the Cato Socket or the VPN peer it sits behind. A
  device that two
  sources know, such as an FTDv that is also an AWS instance, is one node on
  the map, and the subnets of both can be picked.
- **Remote users are picked by name.** A user connected with the Cato Client
  or the Appgate Client is in the list as `Dana Reyes (10.88.0.11) - PoP New
  York - dana.reyes@example.com`. Type part of the user's name, e-mail or
  device name and pick the user below the box, or type one of them in full and
  press Enter. (The domain of an e-mail finds nobody until an `@` is typed.)
  Typing the user's address and clicking the user on the map make
  the same pick, `Dana Reyes (10.88.0.11) · PoP New York`: the user, then the
  PoP they are connected to. The trace starts at the user rather than at a
  wider range another source keeps for the whole client pool (a non-Meraki
  VPN peer of a Meraki site that covers it, behind which nothing is
  collected), and from a Cato user it is decided [as that
  user](#user-and-users-group-criteria). A user on two devices, or two users
  of one name, are listed in **is at** with their addresses.
- A known user who is not connected is listed below the box as *not
  connected* and cannot be picked: they have no address to trace from. Pick
  another address as the source and type the user in the [User name
  box](#the-user-name-box). The users of a VPN gateway (GlobalProtect, an
  FTD's, OpenVPN) are not drawn on the map: type the name of a connected one
  and press Enter, and a note gives the address to pick.
- What is found for a typed name is listed below the box: up to 12 hosts and
  users, then up to 50 subnets, and how many more match. Pick one with the
  mouse, or with the arrow keys and Enter; Escape closes the list. Rows that
  otherwise read the same end with their source, as in **is at** (subnets in
  the exported file, with the name of the device).
- The first of two picks is the source of the request.

## The Traffic box

The **Traffic** box appears next to the subnet box as soon as a leg has two
subnet or address ends. It takes `tcp/443`, `udp/53`, `443` (TCP), `icmp`,
or nothing for any traffic. It applies to every traced leg. With nothing
typed, a rule that opens only some ports gives *allowed in part*, and the
trace says which ports those are (see [Which ports are
allowed](#which-ports-are-allowed)).

When the box is empty and the destination is a collected cloud service whose
port is known (5439 for a Redshift cluster, for example), a button such as
**Trace tcp/5439 only** appears under the verdict, one for each known port (up
to six). Select it to put that port in the box; the traffic never changes on
its own. Port ranges are not offered. In the API, a trace of any traffic lists
these ports as `service_ports` of its `destination`.

A text the box cannot read is outlined
in red and the legs are not traced until it is fixed.

## The User name box

The **User name (optional)** box sits next to the **Traffic** box. Type the
user the flow is from, a user name or an e-mail (`alice@example.com`,
`example\alice`), and every traced leg is traced as that user from its first
pick to its second: firewalls that allow traffic by user, such as Cato, then
decide the rules that name users or users groups for that user rather than
leaving them *unknown* (see [User and users group
criteria](#user-and-users-group-criteria)). The request of each trace then
reads `Request, 192.0.2.10 → 198.51.100.20 as user alice@example.com`.
**Reverse** traces a new connection from the other end, which is not the
user's, so the name does not apply to it.

A Cato user picked as the source needs nothing in the box: the trace is from
that user already, and its request reads `... as user Dana Reyes`. A name
typed in the box takes the connected user's place, to see what another user
would get from there. From any other source, an empty box decides those rules
by address only.

As you type, the box offers the remote access users the sources know (Cato,
Appgate, Panorama, FMC, OPNsense), connected or not. A name longer than 128 characters or one with a control
character is outlined in red with a message under the box, and the legs are
not traced until it is fixed. The legs are traced again half a second after
you stop typing.

## The URL of a trace

A trace has its own address, so you can bookmark it, send it, or open it from
the place the problem shows:

`/topology?trace_src=192.0.2.10&trace_dst=198.51.100.20&trace_traffic=tcp/443`

| Parameter | Value |
|---|---|
| `trace_src` | The source: an IP address, a network, the DNS name of a collected host, or the name, e-mail or device name of a connected remote user |
| `trace_dst` | The destination: the same, or the name of an internet application |
| `trace_traffic` | What you would type in **Traffic**; left out: any traffic |

- The map opens with Path Mode on and the view on the path. While Path Mode
  is open, the address in the browser follows the trace as you change it. It
  holds a trace of one or two ends that are subnets, addresses or
  applications; with more ends, or a device or site as an end, it names no
  trace. The **User name** and the **As of** date are never in it.
- With one end left out, the Path card asks for it. A source you add to a
  trace that has only its destination goes before it.
- An address several sites have is asked for in **is at**, as when you type
  it. An address in no collected subnet is still traced, as far as the
  collected data reaches.

These places link to a trace (the link shows to users with the `topology`
feature):

| Place | Link | Source and destination |
|---|---|---|
| A path test's detail ([Path Tests](path-tests.md)) | **Trace path** | Where the test runs from, to its target, with the test's protocol and port |
| A probe's detail ([Service Monitoring](service-monitoring.md)) | **Trace path** | Where the probe runs from, to the host and port it checks (a DNS probe: its DNS server) |
| The device page | **Trace from here**, **Trace to here** | The device's address is one end; the map asks for the other |
| A [saved path](#saved-paths) | **Open on map** | Its ends and traffic, traced as its user. The URL does not hold that name, so a copy of the link traces without it |

Where a check runs from is the address of the remote poller that runs it, as
last reported, or for the Plexus server the address saved under
[Check connectivity](software-versions.md#check-connectivity). Until that one
is saved, a path test's trace starts at its first hop that is an inventory
device, and a probe's trace asks for the source.

## From an alert

The page of one alert (**Monitoring > Alerts**) has a **Path Mode** section,
for users with the `topology` feature:

- For an alert on a device, type a destination and select **Trace from this
  device**. Path Mode opens with the device's address as the source. Left
  empty, the map asks for the destination.
- For a path test or probe alert, **Trace the path of this path test** (or
  **probe**) opens with both ends of that test. When the address a path test
  runs from is not known, it starts at the first hop of its newest run that is
  in the inventory. When no start is known, the map asks for the source; a DNS probe
  that asks the system resolver has nothing to trace to.
- **Saved paths through this device** lists each saved path whose newest run
  over today's data crosses the device, with its status, verdict, summary and
  the time it last ran. Users limited to selected inventory groups have none.

## From an incident

The page of one incident has a **Path Mode** section too, for users with the
`topology` feature:

- When the incident has a root cause device, type a destination and select
  **Trace from this device**. Path Mode opens with that device's address as the
  source. Users who may not read the device have no such control.
- For each path test or probe its alerts are about, **Trace the path of this
  path test** (or **probe**) opens with both ends, as on the alert page.

An incident with neither has no section.

## A path test run on the map

**Show on map** in a path test's detail opens the map with the hops of the
run shown there: the newest, or the one selected in **Run history**
(`/topology?path_test=<id>`, with `&path_run=<run id>` for a chosen run). A card above the map lists every hop: its address, its device on the
map and its round trip time. The devices are highlighted, and between two
hops in a row the shortest way over the links that are up. That stretch is
drawn from the map, not measured: switches between two routers answer no
traceroute. Nothing is drawn across a hop that did not answer or is on no
device of the map.

**Trace path** on the card compares the run with what the collected routes
and rules say. **Close** takes the run off the map. The card needs the
`monitoring` feature as well as `topology`, and shows only the runs of tests
you can read.

## Simulating a failure on the map

**Simulate failure** in the map's toolbar answers: if this went away, what
would break? It is a simulation worked out from the data Plexus has
collected. Nothing is failed, sent or changed on the network, and the card
says so with every result.

1. Choose **Simulate failure**. A card opens above the map.
2. Pick what fails: click a device or a link on the map, or choose a site or
   a circuit in the card (circuits need the `circuits` feature). A second
   click on a device or a link takes it out again, as does the **x** beside
   its name. Up to four fail together; a site or a circuit counts as one. A
   fifth pick is refused with a note, and the four stay.
3. Choose **Simulate failure** in the card. A large map with many saved
   paths can take up to a minute.

The result lists what was failed together, then every saved path the failure
affects, worst first:

| Shown as | Means | On the map |
|---|---|---|
| **Lost** | The traffic no longer passes: it has nowhere to go, or a rule blocks it on the path it would take. | Red, along the path it takes now |
| **Undecided** | Plexus cannot show another path and cannot show there is none, or the path was not checked. The row says why and what to collect. | Amber, along the path it takes now |
| **Changed** | The traffic takes another path, in full or in part. | Blue, along the path it would take |
| **Ends at what was failed** | An end of the path is itself failed, so it is not counted as broken. | Not drawn |

What is failed is drawn in red with a thick border, and a device no link
joins to the rest any longer with a red border. Where paths share a device
or a link, the worst result is drawn. **Show on map** on a row draws that
path alone, a changed one with the path it takes now in grey beside the new
one; **Show all paths** draws them all again. Below the paths the card lists
the services, sites and devices the failure affects. A path that is not
affected is counted, not listed. Undecided is never counted as unaffected.

**How old the data is.** Every result says when the oldest route table,
configuration or routing state it rests on was collected. A change on the
network since then is not in the result: collect the devices again first
when the date is old.

**Changing the picks.** A result stays on screen until the next one is asked
for. When the picks are changed after a run, the card says the result is
still for the earlier picks, and the map shows only the new picks until
**Simulate failure** is chosen again.

**Sharing and downloading.** The page address holds the picks of the result
(`/topology?fail=device:12,link:<link id>,site:3`). **Copy link** copies it;
whoever opens it gets the simulation run again on the data collected by
then, over the part of the map their account can read. **Download** saves
the result as a CSV file: that it is a simulation, the age of the data, the
link, what was failed, and one row per path, service, site and device.

On a phone the paths are listed as cards under each other instead of a
table. An account limited to some inventory groups gets no saved paths (they
cover the whole map); it sees the devices, sites and services it can read,
and the card says what was left out. A site or a circuit tied to nothing on
the map is refused with the reason. **Close** ends the simulation and takes
it off the map; Path Mode, the search highlight and a path test run each
replace it, as it replaces them.

The same answer is served by `GET /api/topology/failure/impact`. The single
points of failure, their schedule and alerts, and the limits of the
simulation are in [Failure Simulation](failure-simulation.md).

## A trace as of a past date

Set **As of** in the Path card to a past date and time (your local time) and
the legs are traced with what Plexus kept from then; empty it for today.

| Read from | As of the date |
|---|---|
| Inventory devices | The route table and the configuration backup in force then: the newest of each stored by that time |
| Meraki, Cato, Panorama, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Appgate, OPNsense, F5 BIG-IP | The newest collection by that time, when it is still kept (the last 10 of each source) |
| The devices, and which are linked | Today's map: past maps are not kept |
| Cloud accounts | Not traced: cloud discovery keeps no history |

What was not kept is never filled in with today's data. The trace names the
devices with no route table or backup from that time and reads *Check
incomplete* where the flow depends on one. The state of a link is shown only
when the source's collection of then has it, and the switch ports, interface
figures and firewall log lines, which are today's, are left out.

How far back you can go follows the retention: route tables are kept for the
monitoring **Retention (days)** (default 30) and configuration backups for
their own (default 90), and the one in force when that period starts is kept
too. See [Data retention](../DATA_RETENTION.md).

The date is not part of the trace's URL, the trace history or the HTML export.

## Saved paths

A saved path is a trace kept under a name. Plexus runs it on a schedule and
alerts when the verdict or the hops change.

1. Trace the path in **Path Mode**, between two subnets or addresses or to an
   internet application.
2. Select **Save path** under the leg (needs **Modify** on topology), give it
   a name, choose **How often** (every 5 minutes to every week; default every
   hour) and whether to **Alert when the verdict or the hops change**.
   Without **Run on a schedule** it runs only by hand, and never alerts.

Saving runs it once: that result is what the path is *expected* to be.
**Saved paths** in the Path card lists them all. Select one for its state, its
runs and its alerts (`/topology?saved_path=<id>`).

| Status | Meaning |
|---|---|
| As expected | The newest run has the verdict and hops of the expected one |
| Changed | Its verdict or hops differ |
| Error | The last run gave no result; the reason is shown, and the next run tries again |

- A change is another verdict (of the trace, the request or the replies),
  another device on the way, or another interface in or out of one. Equal-cost
  paths count together, so which is listed first is no change. A rule or route
  with other words on the same hops is none either, though it is stored as a
  run of its own.
- A changed path raises one alert, *A saved path changed*, under **Monitoring >
  Alerts** (Source **Saved paths**): critical when the flow is now *Blocked*
  or *No path*, else a warning. It names the old and new verdict and hops. It
  resolves when a run is as expected again.
- When the new path is right, select **Accept as expected**: the newest run
  becomes the expected one and the alert resolves.
- The trace reads what Plexus last collected, so a change on a device shows at
  the first run after its route table or configuration was read again.
- A run that says the same as the one before is counted on it. Runs are kept
  for the monitoring **Retention (days)**; the expected and the newest run of
  a path stay.
- The schedule rests while monitoring is off. At most 200 paths can be saved.
- A saved path is traced over the whole map, so users limited to selected
  inventory groups have none. Everyone else with the `topology` feature reads
  them.
- What a saved path traces cannot be changed, since its runs answer that;
  save another one instead. **Edit** changes its name, schedule and alert.
- **Open on map** traces it in Path Mode over today's data, as the user it was
  saved with.

The page of an alert on a device lists the saved paths whose newest run over
today's data crosses that device (see [From an alert](#from-an-alert)).

### Comparing two runs

**Compare two runs** in a saved path shows any two of its runs side by side:
both verdicts, then the hops of the request and of the replies, each marked
**Same**, **Changed**, **Added** or **Removed**. Under a hop of both runs stand
the rules, NAT and routes that only that run has. The expected and the newest
run are compared first.

To compare today with a past date, enter the date at **As of** under **Runs**
and select **Run as of this date**. Such a run is listed with the others and
changes neither the status nor the alert.

## Trace history

Plexus keeps your last 30 traces, so you can open one again without picking
its ends and typing its traffic again.

- A trace is kept once it has two or more ends and you have stopped changing
  its ends, **Traffic** and **User name** for two seconds. The steps you take
  while you build a trace are not kept on their own.
- Select **History** in the Path card to see your traces, newest first, each
  with its ends in order, its traffic, its user (`as user alice@example.com`)
  and when you last ran it. Select one to open it: its ends, traffic and user
  replace what is in the Path card, and the legs are traced again with the
  data collected now.
- Running a trace that is already in the list moves it to the top instead
  of adding it twice. The same ends with other traffic or another user count
  as another trace (the user's case does not count). Past 30, the oldest
  trace is dropped.
- A device that is no longer on the map is left out of a reopened trace, and
  the Path card names it. Subnets, addresses and internet applications are
  kept as they were picked.
- **Clear history** at the bottom of the list forgets all your traces.
- The history is yours alone: other users do not see it, and it follows you
  to any browser you sign in from. It needs only the `topology` feature. It
  is deleted with your user.

The [Reachability sweep](#reachability-sweep) and [Summarize](#summarize-addresses)
keep a history of their own; see [Sweep and summary history](#sweep-and-summary-history).

## Reading a trace

Under each traced leg, the hops of the request on one line, for example
`Branch 01 MX → Hub 01 MX → Hub 02 MX ✕ (3 hops)`, with the mark of
any hop that is not ok, in place of the path drawn over the links; then:

1. **The verdict** of the direction shown: **Allowed**, **Blocked**,
   **No path**, **Allowed in part** or **Check incomplete**, the traffic,
   and a sentence that names the first item that decided it (for an allowed
   flow, *Every hop allows it* and the hops), ending with what was not
   checked. *Blocked* means a rule denies the flow (a firewall rule, ACL,
   security group or NAT rule). *No path* means nothing denies it but the
   flow cannot get there: a device has no route to the destination, the
   route is a blackhole or loops, or every link or tunnel the route points
   at is down, as its source reports (*The IPsec tunnel between Branch 01
   MX and Partner is down: Meraki reports it unreachable*). A device that
   sends a private destination down its default route to the internet says
   so (*No other route covers 10.9.0.0/24, a private address*) and the
   check stays incomplete, since the internet path is not on the map.
2. **Reverse: trace B → A as a new connection** swaps the ends and shows the
   same traffic opened from the other side. Click it again to go back. The
   verdict of the other direction is always shown on the muted line below,
   so both are visible without clicking.
3. **Source switch port** and **Destination switch port**: where each end is
   plugged in, when it is one address. See [Switch ports and interface
   state](#switch-ports-and-interface-state). Then **Ports end to end**: the
   ports of the traffic asked about that every
   rule set on the way lets through, for example *allowed tcp 443 · udp 53;
   in part tcp 80*. See [Which ports are allowed](#which-ports-are-allowed).
4. **Request** and **Replies**: the hops in order, each as
   `3. Hub 01 MX · Hub 01 · in AutoVPN from Branch 01 → out VLAN 20`, with
   the items the device applied under it. Each item has a mark (✓ ok,
   ✕ blocked, ◐ partly, ? unknown, i for information), the kind of step
   (Policy, ACL, Security group, NAT, Route, Link, Note), the rule set or
   table, and what was found, naming the matching rule. An AWS, Azure or GCP
   filter item names one rule: the one that decides, the first that lets
   through or stops part of the traffic, or, when no rule of an AWS security
   group allows it, the closest one. It counts the other rules that match all
   or part of the source and destination, and **Other matching rules** opens
   them, each with how much of the traced traffic it applies to. Rules for
   other addresses are not shown, and the catch-all default rules (the final
   deny of a network ACL, Azure's default rules, GCP's implied rules) only
   when they decide. An item that states
   the decision of a rule set ends with **Ports:** and the ports that rule
   set lets through. A long ports line is closed away instead, under
   **Other matching rules**, or under **All ports** when the item has no other
   rules. Every hop and item is listed.
   The replies are numbered from the destination back. A direction whose
   ports differ from the end-to-end line shows its own after its verdict.
   Under the items of an inventory device, **Interface** lines show the
   [state of the interfaces](#switch-ports-and-interface-state) the flow
   crosses. A direction with several [equal-cost paths](#equal-cost-paths)
   lists each other path below its hops; click one to open its hops.
5. **Asymmetric routing**, which compares the two lists above it: *no* when
   the replies take the same hops back; *yes* in amber, spelling out the way
   the request passed and the way the replies pass, then where they part
   and which stateful firewall sees only one of them; *unknown* when a walk
   could not be completed. See [Replies and asymmetry](#replies-and-asymmetry).
6. Notes about the data, such as a snapshot collected before this feature,
   are listed last.

A leg that cannot be placed says **No trace** and why, for example when an
address is in no collected subnet.

On the map, a traced leg is highlighted over the hops of the request of the
direction shown, which may differ from the shortest path over the links.
Legs that are not traced keep the drawn path.

## How a hop is evaluated

At each device the trace takes these steps in this order:

1. **Destination NAT.** A 1:1 NAT, port forward or static NAT whose public
   address matches rewrites the destination for the rest of the walk. A rule
   that does not allow the source blocks the flow there.
2. **Ingress policies.** The rule sets the device applies to traffic coming
   in on that kind of interface: from the LAN, from the WAN or from a tunnel.
3. **Route lookup.** First the [route-map](#route-maps-policy-based-routing)
   on the ingress interface of an inventory device, when it has one. Where
   that leaves the flow to the route table, the longest matching prefix wins. On a tie a connected
   route beats a static route, then policy-based, then VPN and dynamic
   routes, then a default route (a blackhole one included); then the lower metric; then, for the static
   routes of a FortiGate, the lower
   [priority](#inventory-devices-and-configuration-backups). A blackhole
   route or no route at all blocks the flow.
4. **Egress policies.** The rule sets the device applies to traffic leaving
   towards the LAN, over a tunnel or on the WAN. They see the real
   addresses. FTD access control matches the security zones of the ingress
   interface and of the egress interface the route chose.
5. **Source NAT.** The first matching rule rewrites the source, for example
   to the address of the WAN uplink.
6. **Policy-based VPN.** A site-to-site VPN whose protected networks cover
   the source, as NAT left it, and the destination sends the flow to its
   peer. A tunnel that is down blocks it. A flow the selectors do not match
   follows the route, out to the internet for a default route.
7. **Link.** The link on the map to the next device. A link that is down
   blocks the flow; a next hop with no link on the map is unknown.

In a rule set the first matching rule decides. When no rule matches, the
set's default applies.

### Rules that cannot be decided

A rule can also match on something Plexus cannot evaluate, such as an
application, an FQDN or a users group whose members were not read. Where
this guide calls such a rule *unknown*, it may or may not apply, and the
trace reads on past it:

- When the rules after it, or the default, treat the flow the same way, it
  makes no difference. The item is *allowed* or *blocked* by what decides
  the flow in any case and names the rule at its end: "Rule 2 Block
  contractors ...: denies it. It matches user Dana Reyes on users group
  Contractors. Rule 1 may also apply, with the same result."
- When they treat it another way, the item is *unknown*. It says why the
  rule may apply, then what holds where it does not: "Rule 1 Block malware
  category ... also matches on app category Malware, which Plexus cannot
  evaluate. Where rule 1 does not apply, rule 2 Allow contractors ... allows
  it." Where several rules leave it open, the text says why for the first,
  names up to four others and says how many more there are. What such a rule
  decides in any case, such as the ports its doubtful exception does not
  touch, is said too: "In any case, rule 1 denies part of it."
- When it makes a difference to some of the ports asked about only, and
  others are sure to pass, the item is *allowed in part*.

So a rule for a user or a users group still decides a flow when rules nobody
can decide, such as those for application categories, come before it.

A trace to an [application or domain](#internet-applications-and-domains)
decides the application, category and domain criteria too, and a trace
from a user the [user and users group criteria](#user-and-users-group-criteria).

A rule whose *effect* is not known does end the rule set: what covers the
flow there is *unknown*, whatever the rules after it say. That is:

- a rule that stands for an access list the configuration does not define;
- an IOS-XR access list entry that sets a next hop, and an NX-OS one that
  redirects;
- a Junos filter term that sends the traffic elsewhere (a routing instance, a
  logical system, a next hop, an interface, a tunnel), hands it to another
  filter, or takes statements from a configuration group;
- an access rule an FTD leaves to Snort;
- a FortiGate policy that sends the traffic into a policy-based VPN, or leaves
  it to the security policies of NGFW policy-based mode.

### Which rule sets apply

The interface the flow arrives on decides the ingress rule sets: a VLAN, LAN,
SVI or routed interface is the LAN, an uplink is the WAN, a tunnel or a VPN
is a tunnel. On a Meraki appliance the Layer 3 firewall rules apply to
traffic from the LAN, the inbound firewall rules to traffic from the WAN,
and the site-to-site VPN firewall rules to traffic leaving over AutoVPN or a
non-Meraki tunnel. Rule sets a device applies to all traffic are matched
after the route lookup, when both interfaces are known: FTD prefilter and
access control rules, which match the security zones of both, and Meraki
switch ACLs.

An FTD decides each port in its prefilter policy first. What a prefilter rule
fastpaths skips the access control policy, what one blocks is dropped, and the
access control policy decides the ports that are left. With tcp 443
fastpathed, an access control rule 1 that blocks everything and a trace of any
traffic, the access control item reads "the prefilter's fastpath allows part
of it; the rest is denied by rule 1." When the prefilter's rules were not read
in full, one of them may fastpath the flow, so what the access control policy
denies is *unknown*.

A rule matches on protocol, source and destination, ports and zones. A rule
that covers only part of the traffic asked about, such as a port range when
any traffic is asked, does not decide on its own: when such rules allow part
of what the deciding rule denies, or the other way round, the item is
*allowed in part*. Each port belongs to the first rule that covers it, so a
later rule for the same port counts for nothing: with tcp 443 denied for a
user, then allowed for everyone and all else denied, any traffic from that
user is *blocked*. A monitor rule is listed and the next rule decides. When
the rules were cut at collection (the first 1000 FTD rules) and none
matches, the item is *unknown*.

### Which ports are allowed

Besides the verdict, every rule set the flow meets says exactly which ports
of the traffic asked about it lets through, and the trace combines them
into the ports allowed end to end. The set covers the protocols asked about
(tcp, udp and icmp when nothing was typed in the Traffic box, else the one
typed) and the port typed, or every port. For each protocol it lists:

- **allowed**: the ports the rule set lets through for every address asked
  about, as `80, 443, 8000-8080`, or `any` for every port; icmp has no
  ports and is listed by name when it is allowed
- **in part**: ports a rule opens or closes for only some of the addresses
  asked about, as when a subnet is traced and a rule names part of it
- **not decided**: ports the rule set cannot decide: whether a rule
  [that cannot be decided](#rules-that-cannot-be-decided) applies makes a
  difference to them, the rules were cut at collection, or the default
  action is not known

Ports listed nowhere are denied. The set is worked out the way the device
evaluates the rules: the first rule that matches a port decides it, so a
deny of tcp 22 ahead of an allow of tcp any leaves every tcp port but 22
allowed, and a rule whose ports cannot be read (a service name) leaves the
ports it may cover *in part*. AWS security groups, which only allow, give
the union of their rules; a group named but not collected makes the rest
*not decided*. In the replies, stateless rule sets (a switch ACL) are
matched on the reply's source port, which is the service port, so their
ports compare with the request's; an AWS network ACL matches the reply's
destination port, the ephemeral range, so its reply step lists no ports.

**Ports end to end** is the worst of every item of both directions, port by
port: an item with no port set counts by its status (a rule set that was
not collected makes every port *not decided*, a missing route denies every
port). A trace that is *Allowed* lists everything asked about; one that is
*Allowed in part* says exactly what passes.

### Where the flow goes next

The route lookup uses the routes of the ingress interface's VRF or virtual
router. The route then names the next device:

- an AutoVPN route goes to the appliance of that site, over a tunnel that is
  up; when there is no direct one, through hubs, each listed as a hop that
  forwards it
- a route to a non-Meraki peer, a Cato PoP or the Cato Cloud goes to that
  node, over the link between them
- a next-hop address goes to the device on the map that has that address on
  an interface: a Meraki VLAN or uplink, an FTD interface, an inventory
  host's address, alias, SVI or HSRP / VRRP / GLBP address (both members of
  a pair hold the virtual address; the one linked to the sender is taken)
- a next-hop address inside a collected VPC or VNet subnet, or a connected
  subnet that is one, goes to that VPC or VNet, where the cloud's own route
  tables take over. A device that is also an instance there (a Meraki vMX,
  whose one interface is its uplink, an FTDv) looks in its own VPC or VNet
  first, so a range that several VPCs use, as every default VPC does, still
  leads to the right one. A device the map links to a VPC or VNet, itself or
  through a cloud gateway (the AWS VPN gateway a Cato IPsec site's tunnel
  ends on), looks in that one next. The networks a Meraki site exports into AutoVPN
  that are not its VLANs or static routes (a vMX's VPC ranges) are routed by
  its uplink, ahead of the same range advertised by another site, so two vMXs
  in one VPC do not hand the flow back and forth
- a default route out of a WAN uplink goes to the Internet

When several VPCs or VNets use the destination's range, the routes decide
which one the flow reaches, not the server's name. A Cato user's trace to a
server in one AWS account, when Cato routes the range to the site of another
account, ends as *unreachable*: "traffic to 10.99.1.10 reaches Prod /
prod-vpc (us-east-1), not the server asked about in Dev / dev-vpc
(us-east-1)". When it does reach the right one, a note names the account and
network. A VPC counts as using the address when its range has it, even with
no collected subnet there. The result is *unknown*, never *allowed*, when:

- several Cato sites that lead to different networks have the same range:
  which one Cato prefers is not collected
- nothing ties the site to a VPC or VNet: its public address is not that of a
  collected instance or VPN gateway
- the VPC behind the site has no range or subnet with the address

The end you picked is the one the trace must reach. Routes are followed by
address, so when another network uses the picked subnet's range, the flow
can end there instead. The trace then says so and is never *allowed*:

- it ends in a VPC or VNet, and the pick is a site's or a device's subnet:
  *unreachable*, "Several networks use this address range: traffic to
  10.99.1.10 reaches Prod / prod-vpc (us-east-1), not Branch 01 MX
  (Branch 01), the destination asked about". The trace ends where the flow
  comes into that VPC or VNet: its route tables, network ACLs and security
  groups are not listed, since they are not on the way to the end you picked.
  This holds when that VPC or VNet has the address in its range but in no
  collected subnet: the flow stays there either way, so the result is
  *unreachable*, not the *unknown* a trace with that VPC or VNet picked gets.
  The flow does not stay when a route of the subnet it comes into sends the
  address on: to an appliance the trace follows (the walk goes on through
  it and can reach the end you picked), or to one it cannot follow, such as
  an Azure route to a virtual appliance or an Azure Firewall (*unknown*,
  with the route shown)
- it is delivered on another device, and the picked device is not on the
  path: *unknown*, "delivered at Hub 01 MX, but the destination asked about
  is on Other 01 MX (Other 01), which this path does not pass. Both use this
  address range: whether they are the same network is not known"

A flow counts as arrived on the picked device, on a device of the same site
(a warm spare, the switch behind the appliance), on the other member of a
stack or HA pair, or in the VPC or VNet the picked device is an instance in.
It also counts on a device linked to the picked one when the two share that
LAN. A link alone does not say so: a transit or WAN link joins routers that
can each have their own copy of the range. The trace decides by, in order:

- the ports of the link, when either is an interface with an address: the
  LAN is shared when the link is on the interface the flow is delivered on
  (or a subinterface of the link's port is), not when it is on another
- the sites, when the ports do not say (switch ports, or none collected):
  linked devices of two different sites are not one place. A device with no
  site that delivers the flow shares the LAN with the picked one; a picked
  device with no site shares it unless it has the range on an interface of
  its own
- the inventory groups, for inventory hosts without a site: linked hosts of
  two different groups are not one place when the picked one has a copy of
  the range of its own. Hosts of one group share the LAN

A picked device that the flow passes on the way also counts, since it routed
the flow on itself. When that leads to a device of another site,
or to an inventory host of another group, a note says so: "The traffic to
10.0.10.20 passes Branch 01 MX (Branch 01), the destination asked about,
which routes it on: it is delivered at Hub 01 MX (Hub 01)." There is no such note when a rule of that last device blocks the
flow, since it is not delivered. The replies are held to the same rules
against the source you picked. A pick that is no longer on the map is
placed where its address is collected, and a note says so.

A pick is kept even when nothing collected agrees with it. When the picked
device has no subnet, interface address, connected route or NAT with the
address, the trace still starts or ends there, and a note says the address
was placed there only because it was picked, and names where it is collected
if anywhere: "Nothing collected says 10.0.10.20 is on Branch 01 MX: it was
placed there only because that was picked for the destination. It is
collected on Hub 01 MX." Read the result with that in mind, or pick the
place the note names. A VPC or VNet whose range has the address gets no
note, with or without a subnet for it. A device picked by its
own address gets no note either.

A device that is an instance in a VPC or VNet (a Meraki vMX, an FTDv, a Cato
vSocket) and is picked for an address of that network which is not on one of
its own interfaces gets a different note, because the device's own network
does hold the address: "10.50.2.20 is not an address of vMX itself: it is in
cloud-vpc, the network that device is an instance in. It was placed on the
device because that was picked for the source. Pick cloud-vpc to place it in
the network instead." A trace from such a source starts at the device, so the
network's own route tables and security groups on the way to the device are
not walked: pick the network to have them checked.

A connected route that holds the destination delivers the flow there. A
next hop whose address several devices have is followed to the one the map
links to this device, or one of its site; when unrelated devices share the
address and none is linked, the hop is *unknown* and names them. A next
hop that only one device has, which the map does not link to this device
and which is not of its site, is matched by its address alone. The trace
follows it, and a **Next hop** note on the hop names the device: "Next hop
198.51.100.2 was matched to Core 01 by its address only: no link on the map
joins them." Check that the two devices really are neighbors: another
network may use the same address. When the route names the interface the
flow leaves by and that interface's subnet does not hold the next hop, the
match is too weak to follow: the route is *unknown*, names the device, and
the trace stops at that hop. A
next hop that is none of the above is *unknown*, and the trace stops at that
hop after its egress rules and NAT. A device reached twice with the same
destination is a routing loop and blocks the flow; a trace stops after 32
hops.

### NAT

Meraki 1:1 NAT, port forwarding and 1:Many NAT apply to traffic arriving on
the uplink they name. A source the rule does not allow is blocked there. The
uplink address hides LAN sources only on an MX in routed mode and only when
the flow leaves on the WAN; an MX in passthrough or VPN concentrator mode (a
vMX that bridges its VPC) does not translate. Only the collected deployment
mode (the network's appliance settings) says which: when it was not
collected, nothing is assumed, and a flow leaving on the WAN gets an unknown
NAT item there (**Uplink NAT (deployment mode)**), since the source the next
hop sees is not known. VPN subnet translation applies only when the flow
leaves over AutoVPN. FTD NAT rules match
their source and destination interfaces by name or by security zone; a
static auto NAT rule translates the source on the way out and the mapped
address back on the way in. A rule that translates to the same networks is
listed as identity NAT. A Palo Alto firewall's NAT rules match their source
zones and destination zone (or interface), pre-rules before post-rules; an
interface-address source NAT takes the egress interface's address, a
bi-directional static NAT also translates the mapped address back on the
way in, and a rule without translation is an exemption. PAN-OS matches a
security rule on the destination address before NAT but the zone after it:
since the trace applies the rules after destination NAT, a rule whose
destination is the original address of a destination NAT rule also matches
the translated address.

A flow that leaves the Cato Cloud for the internet takes the source address
the account's **Network Rules** give it (see
[Cato network rules and the egress address](#cato-network-rules-and-the-egress-address)):
an allocated IP, several candidate allocated IPs, or an unknown public
address. The private address the flow came in with never continues past
the Cato Cloud.

NAT is applied before the policy-based VPN selectors are matched, as on an
ASA or FTD: the selectors see the translated source. A flow that the
interface address hides no longer matches the protected networks and leaves
unencrypted, which is why a flow to a network behind the VPN needs an
identity NAT rule, a NAT exemption, ahead of the interface PAT. When NAT
moves the source out of the protected networks, the hop says so.

### Equal-cost paths

When a device holds several routes to the same prefix of the same kind,
metric, distance and (FortiGate) priority, with different next hops, it picks one per connection,
and Plexus cannot know which. The trace follows every one of them, for the
request and for the replies, up to 8 paths a direction. When several devices
on the way have such a choice, each combination is a path of its own: a
firewall can allow a flow from one interface to another and block it between
two others. The replies traced are those to the request path shown. A Meraki
appliance whose uplinks are all active counts as one such device; a standby uplink does
not.

The direction shows the path with the best verdict (for the replies, among
equals, the one the request took). At the hop where the paths part, an
**Equal-cost paths** item names each next hop and what the path over it came
to. The other paths are listed under the hops, each with its own verdict and
hops, and the summary counts them: *Equal-cost paths followed: 2 (1 allowed,
1 blocked).*

The verdict covers all of them. When one path works and another is blocked,
has no path or is allowed in part, the direction is **Allowed in part**; when
another could not be decided, or was not followed because there are more than
8, it is **Check incomplete**. When every path followed is blocked it is
**Blocked**. The summary says when paths were not followed, and at least how
many. A port is *allowed* only when every path allows it. Routes over a vendor's own overlay (Meraki AutoVPN, Cato, Appgate) are not equal-cost
paths: the vendor picks one by its own priorities. For
[Cisco Catalyst SD-WAN](cisco-sdwan.md#topology-map-and-path-trace), competing
installed routes for the same prefix leave the decision unknown.

### Route-maps (policy-based routing)

A route-map bound to an interface of an inventory device (`ip policy
route-map` on Cisco IOS, IOS-XE and NX-OS, `policy-route route-map` on ASA
and FTD) is read from its configuration backup and decides the next hop of
what comes in on that interface, ahead of the route table. Entries are tried
in order:

- a `permit` entry that matches sends the flow to its `set ip next-hop` (the
  first on a connected network that is up; every one with `load-share`, as
  equal-cost paths), `set interface` (`Null0` drops it) or `set vrf`
- `set ip default next-hop` and `set default interface` are used only when
  nothing but a default route covers the destination
- a `deny` entry, an entry that sets only markings (DSCP, precedence...), or
  no match leaves the flow to the route table

The hop names the entry, for example *Route-map TO-PROXY 10*. An entry that
holds only part of the traffic asked about makes the verdict *Allowed in
part*. An entry that may match but is not decided makes it *Check
incomplete*, and the route table is followed: one that also matches on packet
length or a prefix list, one whose access list is not defined, or one whose
next hop is on no connected network. A next hop that depends on a tracking
object is taken as up, and the hop says so. Only IPv4 route-maps are read.

### Switch ports and interface state

Three things Plexus has collected are shown with a trace. They come from its
stored data, never change the verdict, and are not part of a
[reachability sweep](#reachability-sweep) or the HTML export.

**Switch ports.** For an end that is one address, the switch and port it was
last seen on, with its VLAN, MAC address and the time. The MAC address comes
from the ARP table of the device the end is on, or for a Meraki network from
its client list; the port from the MAC tables, where a port that carries many
addresses is an uplink and is never named. When that device has no entry, the
address is looked up everywhere, and the line says it was *found by the
address alone*. When no port is known the line says what is: no entry for the
address, a MAC address not learned on an access port, or a cloud resource
that holds it. This needs the MAC tracking feature; a user limited to some
inventory groups sees the switches of those groups only.

**Virtual machines.** An end whose address a virtual machine reports is
named: *Virtual machine web-01 on host esx-01.example.com (VMware vSphere)*.
It is found by the address, so it shows whether the machine was typed by
name or by address. An address two machines report names neither. The host
is the one the machine was on at the last collection or report. A user
limited to some inventory groups and a trace as of a past date get no such
line. The API takes the name as `source` or `destination` too, and answers
HTTP 400 for a name several machines carry or a machine with no address.

**Interface state.** Each hop through an inventory device lists the
interfaces the flow comes in and goes out on: the one the route names, and
the port of the link to the next device when that is another one, as with a
VLAN interface. Each shows its utilization, the traffic in and out, errors
and drops per second (both directions together) between the last two polls,
and when it was read. A line with errors, drops or at least 80% used is
amber. *Not measured* means the poll has no two readings of it, as for a VLAN
interface the device keeps no counters for. Devices Plexus knows only through
an API source (Meraki, Cato, AWS, Azure, GCP...) and that are not inventory
devices have no such counters; a note names them.

### What is not collected

What a device applies and Plexus does not collect is listed at that hop.
It changes the verdict only when the flow depends on it:

- a rule set the device would consult for this flow is *unknown*: the Layer
  3 rules for traffic from the LAN, the inbound rules or the NAT rules for
  traffic from the WAN, FTD prefilter or access control rules, Palo Alto
  security rules, a switch ACL, the access lists of an inventory device
  without a configuration backup,
  Cato WAN firewall rules for a destination a site range or a user address
  covers and internet firewall rules for any other
- routes that are not collected, such as the routes an API source (a
  Cisco FMC, a Cato account, a Panorama without the firewall's routing
  table) learns over BGP or OSPF, make the route lookup *unknown* when it
  finds no route or only a default route, unless a site-to-site VPN then
  takes the flow: a default route and a tunnel whose protected networks
  match is how a policy-based VPN is built. An inventory device's route
  capture holds its learned routes, so they are traced
- anything else, such as Layer 7 rules, group policies or the rules
  configured locally on a Panorama-managed firewall, is a note. The
  summary of each direction ends with **Not checked:** and those names, so
  you can see what an *allowed* verdict rests on

### Ends, clouds and the internet

An end is placed by the node the page passes. Without one, the most specific
collected subnet that holds the address is used (the private address of a
cloud virtual machine is one, as is the address of a remote user), then a
device that has the address on an interface, then a device whose 1:1 or
static NAT publishes it. An address in several places at the same length is
not traced, except that a device holding the subnet (a VPN pool, a connected
subnet) wins over one that only has a static route to it. When a cloud
network wins, every other cloud network that holds the address counts as a
place too, whatever the size of its subnet; the result names them with their
accounts and asks which one you mean. An address
that is in no collected subnet but is public starts or ends at the Internet:
a flow from the internet reaches the destination's device on its uplink,
where its NAT and inbound rules decide. Documentation ranges such as
198.51.100.0/24 count as public here, since the samples use them that way.

The public address of a cloud instance (an EC2 instance's public or Elastic
IP, an Azure virtual machine's public IP, a GCP instance's external IP, as
discovery collected them on the instance's network interfaces) ends at the
instance's VPC or VNet. A flow to it crosses the internet to that network
(**Crosses the internet to sql-public-1 (203.0.113.60) in edge-security-vpc**),
enters through the internet gateway the VPC's routes lead to, is delivered
to the private address behind the public one (a NAT item at the gateway
says which), and meets the subnet's network ACL and the instance's security
groups or network security groups there. Those are matched against the
source the flow arrived with: the address it left its own network with,
never a private address from before a NAT. The replies leave from the
public address again. The address of an instance that is a device the
trace follows itself (a vMX, an FTDv) is left to that device's own data.

A trace to an Azure virtual machine's public IP also says:

- **Source address Azure sees**: the address the network security groups
  are checked against. For a Cato user or site it is the Cato egress
  address, not the private one; with several possible addresses each is
  checked, and one Cato does not report is *not known*
- the result of the subnet's network security group and of the network
  interface's, one item each with the rule that decides. Both are shown
  even when the first one blocks
- **Access list on virtual machine ... itself**: not collected, so not
  checked. A firewall or a list of allowed addresses on the machine can
  still refuse traffic that Azure lets in; the summary repeats this under
  **Not checked**

#### Managed cloud services

The managed services discovery lists in a VPC's, VNet's or network's
details (load balancers, application gateways, private and VPC endpoints,
Private Service Connect endpoints, databases and caches with an address;
`netcontrol/integrations/pathtrace/services.py`) are ends like an instance:

- a service's private address places in its subnet. The hop is labelled
  with the service (**Application load balancer core-api (10.200.10.80)**),
  its own security groups are checked on AWS (none attached: an info item
  says so), its subnet's network security group on Azure, and the VPC
  firewall rules for all instances on GCP (rules for given tags or service
  accounts aim at the backends and are listed as not checked)
- a **policy** item at the destination names the service, what it connects
  to (a private endpoint's resource, a VPC endpoint's service, a Private
  Service Connect endpoint's attachment) and the listener or rule that
  takes the protocol and port asked about: an Azure load-balancing or
  inbound NAT rule, an application gateway listener on that frontend, a
  GCP forwarding rule's protocol and ports, a Classic Load Balancer's
  ports, an endpoint's port. None that does blocks the flow; a service
  whose listeners are not collected (AWS Application and Network Load
  Balancers, private endpoints) is named without a verdict on the port
- a DNS name discovery reported with addresses (an endpoint's own, or for
  a service whose endpoints carry none, its network interfaces': an AWS
  load balancer, a VPC endpoint) can be typed as the source or destination
  instead of an address. The trace uses the first address, in the VPC or
  VNet of the service that has the name (another network may use the same
  private address), and a note says which name it stood for and its other
  addresses. A name that services in several networks have (an interface
  endpoint's regional name) is not traced: the result names those networks
  and asks which, unless `source_node` or `destination_node` already says.
  Nothing is looked up in DNS for it
- a public frontend delivered to a private address of the service (a
  public address on an AWS load balancer's network interface, a service
  with exactly one public and one private frontend such as an NLB with one
  Elastic IP or an application gateway) goes on to that private address
  like an instance's public address. One with no private address behind it
  (an Azure public load balancer, a GCP external forwarding rule) ends at
  the service in its network: the hop says the service answers on it,
  which rule takes the port, and that its backends are not collected by
  address; the replies leave from the frontend to the internet
- a flow to an Azure Firewall's public address meets its DNAT rules
  (classic or firewall policy, as collected): the first rule whose
  destination, protocol, port and source addresses take it translates the
  address (and a single port), and the flow goes on from the firewall's
  private address to the translated address, whose network security group
  sees the firewall's address as the source. No rule that takes it blocks
  the flow; a firewall whose policy's DNAT rules were not collected is
  unknown

### Internet applications and domains

The destination can be an internet application or a domain instead of an
address (`destination_app`): `YouTube`, `youtube.com`, a Cato custom
application's name. Rules that name applications, application categories,
domains, FQDNs or URL categories are then decided against it instead of
being *unknown* whenever they match:

- **What it is.** A name is that application; the catalogs a snapshot
  carries give its categories and domains: a Cato custom application (its
  categories and the domains and FQDNs it is defined by) and Cato's
  application catalog when it was collected (its categories and its
  website). A domain is the host the flow goes to; it is an application
  only when a custom application is defined by it. The result's
  `destination_app` says what it was taken for: `name`, `domain`,
  `address` and `categories`.
- **Where it is.** A destination given with it is used as it is. Else the
  server looks up the domain (the one typed, or the custom application's
  or catalog's) with a short timeout. When no address is found (no domain
  is known, the lookup fails, or the trace runs in an HTML export, which
  looks nothing up) the flow goes to an internet address that is not
  known: it is internet traffic (a Cato flow meets the Internet firewall),
  only the default route and routes to internet ranges can carry it (a
  route to an internet range ahead of the default makes the lookup
  *partial*), a rule or NAT rule that names internet addresses may match
  it (*partial*), one that names private ranges only does not, and the
  replies are not traced.
- **A server's name.** A domain is not called an internet application when
  a collected cloud service has it as a DNS name, or when its address is
  private: the result then carries `destination_name` (`name`, `address`) in
  place of `destination_app`, and a note says which address the name gave.
  Rules that name domains are still decided against the name. A service's
  private address is placed in that service's VPC or VNet, also when the
  collector reported no address for the name (an RDS endpoint); services in
  several networks that share the name ask which one you mean. A private
  address no such service explains, held by several networks, is answered
  "is in several places".
  A name no collected service has, at a private address that is in the
  range of several networks while only one has a subnet for it, also asks
  which network you mean: the subnet does not make the server that
  network's. A cloud service is only known by name when its account's
  role may list it (`redshift:DescribeClusters` and
  `redshift:DescribeEndpointAccess` for Redshift).
  Without those, the network interfaces still say where it is: AWS
  discovery collects the private addresses of every network interface of
  each VPC with `ec2:DescribeNetworkInterfaces` alone (in the read-only
  set), and every address in use in a VPC is an interface's. A name no
  collected service has, at a private address that a network interface of
  exactly one VPC has, is traced to that VPC, with a note: "dw.example.com gives
  the private address 10.0.1.140, which network interface eni-0abc
  (RedshiftNetworkInterface, requested by amazon-redshift) has in Dev /
  dev-vpc (us-east-1): traced there." A way that leads into another VPC
  with the same range is then *unreachable*: "reaches Prod / prod-vpc
  (us-east-1), not the server asked about in Dev / dev-vpc (us-east-1)".
  When interfaces of several VPCs have the address, the trace asks which
  of those you mean; when none has it, the rules above apply. A
  destination node given with the name is used as it is. Azure and GCP
  collect no network interfaces of their own for this.
  A name no collected service has, of the kind collected services have
  (it ends in the same three labels or more as one of theirs, as two
  Redshift endpoints of a region do), is not taken for whatever holds its
  address: the server may be in an account that is not collected and uses
  the same range. Where the trace reaches a VPC or VNet with that address,
  the result is *unreachable* when another service holds the address there
  and *unknown* when nothing does. Add the account that has the server as a
  source to trace to it.
- **How a criterion is decided.** An application name matches when it is
  the same name (case, spaces and punctuation do not count) and does not
  when it is another; a name that holds the other (PAN-OS `youtube-base`
  for YouTube) is *unknown*. A category matches when the application is
  in it, in the same vendor's taxonomy: a Cato category is decided by
  Cato's catalog, an FMC, PAN-OS or Junos URL category stays *unknown*,
  since their catalogs are not collected. A domain covers itself and every
  name under it, an FQDN one name, a wildcard (`*.example.com`) every name
  under it. A custom application matches by its name, or by the domains it
  is defined by when those are all it is defined by. What cannot be
  decided (the categories of an application no catalog lists, which
  application a typed domain is, the contents of a custom category, an
  FMC application filter or URL) makes the rule *unknown*, with the reason:
  "Rule 1 Block social may match files.example.org: it names app category
  Social, and the categories of files.example.org are not collected". A
  rule that matches says on what: "It matches YouTube on app category
  Video Streaming". Schedules, device posture and the other criteria
  Plexus does not evaluate still make a rule *unknown*, and so do users
  unless the trace is from a user ([below](#user-and-users-group-criteria)).

Where each vendor's rules carry these criteria:

| Source | Decided against the application |
|---|---|
| Cato | Internet firewall destinations (applications, app categories, custom applications, domains, FQDNs, any of which matches, with the addresses listed beside them); the WAN firewall's application field, which narrows a rule; the Network Rules' application field (domains, FQDNs, applications, app categories, custom applications), so the rule that routes the flow out is decided too. Custom categories, sanctioned app categories and containers stay *unknown* |
| Cisco FMC | Access and prefilter rule applications (filters stay *unknown*) and URL categories, each condition of its own; URLs stay *unknown* |
| Palo Alto Panorama | Security rule applications and URL categories, and FQDN address objects in the destination |
| Juniper Junos | Security policy `dynamic-application` and `url-category` |
| Meraki | FQDN and wildcard destinations of Layer 3, inbound, site-to-site VPN rules and switch ACLs |

FortiOS FQDN and wildcard-FQDN addresses and ASA FQDN objects are not
decided yet: a rule that names one stays *unknown* when it matches.

**Suggestions** (`GET /api/topology/path/apps`) list the applications and
categories of the catalogs and every application, category and domain the
rules of the latest snapshots name.

#### What a typed name leads to

A trace of a typed name or URL that Plexus looks up in DNS also shows:

- every address the name resolved to, and the one traced (the source's IP
  version first)
- its canonical name, when DNS reports one that differs
- the collected cloud resource that owns the traced address: a virtual
  machine, load balancer, firewall or other resource, with its network and
  subscription (AWS account, GCP project). A load balancer collected with a
  DNS name and no address is found by that name. When several resources hold
  the address (the forwarding rules of one GCP load balancer), each is shown
- where the name is set, when an Azure account is collected: the zone,
  subscription and record of each collected Azure DNS zone (public or private)
  that holds it, a wildcard record included. A CNAME is followed into the other
  collected zones. A record that points at a different address than the lookup
  gave is warned about (an alias record holds no address and is not compared).
  A name, or a CNAME target, that no collected zone holds is said to be managed
  outside the collected Azure zones

When no collected resource owns a public address, the result says so and lists
the likely reasons: the account is not collected, the DNS record is old, or
the public IP was released. The record a cloud keeps of the far end of a VPN
(an office's own gateway) does not count as an owner. A name that cannot be
looked up says that. Traces
as of a past date, and those of a user limited to some inventory groups, read
no cloud collection: they show the addresses and name no owner and no DNS
record.

### Why a server in Azure cannot be reached by its URL

Use this when a user says that a web server in Azure does not open by its
URL, and the server itself is up. The trace follows the same steps a
request does, so each step below is one place to look. The names are
examples: `app.example.com` is the URL's host, `web-vm-01` a virtual
machine in the VNet `vnet-app-example` of the subscription
`sub-example-prod`, with the public IP `198.51.100.20`.

1. **Pick the source, then type the URL.** Turn on **Path Mode** (the
   button on the Topology page). In the Path card's box, labelled *Add a
   subnet, IP address, DNS name or internet application…*, pick the source
   first: an address or subnet that a collected subnet holds, or the DNS name
   of a collected host. The box takes no other address: one in no collected
   subnet (a home or VPN public address, usually) is refused with *No
   collected subnet contains ...*. For such a source, open the trace by its
   URL instead (step 5). Then type the full URL,
   `https://app.example.com/login`, as the second pick. Plexus takes its
   host, `app.example.com`, as the internet application or domain; the
   scheme, path and port are not looked up. Once the two ends are set, the
   **Traffic** box appears: type `tcp/443`. Only the host is looked up, and
   only for a URL in that box; the trace starts from the source you picked.

2. **Read which address the name leads to.** The trace's result lists every
   address DNS gave the name, and the one it traced (the source's IP
   version first). A name with two addresses is traced to the first one
   only; the other is listed, so check it too if the user reaches the server
   some other way. The lookup is a DNS query from the Plexus server, not from
   the user's network, so a name whose answer differs by location can differ
   from what the user gets.

3. **Read which Azure resource the address leads to.** The owner list names
   the collected resource that holds the traced public address: here
   `web-vm-01` in `vnet-app-example` and `sub-example-prod`. If nothing owns
   it, the result says why it may be so: the subscription is not collected,
   the DNS record is old, or the public IP was released. Fix that first,
   because the rest of the trace is about the wrong machine until it is
   right.

4. **Read where the DNS record is set.** Under the same lookup, the DNS
   records list each collected Azure DNS zone (public or private) that
   holds the name, with the zone, subscription and record, and follows a
   CNAME into the other zones. A warning says a record points at a
   different address from the one DNS gave, which is what a stale record
   looks like. A note that the name is managed outside the collected zones
   means the record is set at another DNS provider; look there.

5. **Read the source address Azure sees.** When a flow crosses the
   internet to a virtual machine's public IP, the trace adds **Source
   address Azure sees**: the address the network security groups are checked
   against. It is not the private address of the user's machine. A user on a
   VPN or the Cato Client may not leave with the public address of their
   home connection: the VPN or Cato's cloud can give the traffic another
   one. An allow rule written for the old address then stops matching, and
   Azure blocks the user even though the rule looks right. Where the address
   in the item comes from depends on the source:

   - **A Cato user or site** whose traffic leaves to the internet from
     Cato's cloud: the Cato network rules decide it. The item shows the
     address the rule leaves from, or each of them when there are several.
     When Cato does not report it, the item says the address is not known.
     To trace as a connected Cato user, pick the user as the source: type
     the name and choose the user, or click the user on the map. The rules
     that name users or users groups are then decided for that user. **User
     name (optional)** is only for tracing as somebody else; in Path Mode it
     does not place the source (a trace with no source device is [placed at
     the user](#user-and-users-group-criteria)).
   - **A public address in a collected subnet, picked as the source**, is
     used as it is, unless a NAT on the way changes it.
   - **A private source behind a collected firewall or appliance with source
     NAT**: the item shows the address the NAT gives the traffic, when that
     is a public address the trace knows.
   - **A private source that no NAT on the way gives a known public
     address**: the item says the address is not known.
   - **An Appgate user**: with split tunnel, and no entitlement covering the
     server's public address, the trace stops at the user with *No route*
     and never reaches Azure, so there is no such item. The Client sends
     that traffic from the device's own connection. When an entitlement or a
     default gateway takes the traffic to a Gateway and the trace gets from
     there to Azure, the item is shown, by the two NAT cases above.

   When Plexus cannot work out the address a VPN leaves from, or the trace
   stops before Azure, trace again with the user's current public address as
   the source. Ask the user which public address their connection shows
   while the VPN is connected (or while it is not, when this traffic does
   not use it). The Path card's box refuses that address when no collected
   subnet holds it, so open the trace by its URL, with `trace_src` set to
   that address, for example
   `/topology?trace_src=203.0.113.25&trace_dst=app.example.com&trace_traffic=tcp/443`.
   The map then traces the address as typed, at the map device that has it
   when one does (see [The URL of a trace](#the-url-of-a-trace)).

6. **Read the two network security groups.** Azure checks inbound traffic
   against the subnet's network security group first, then against the
   network interface's of `web-vm-01`. Each has its own item, with the
   rule that decides, and both are shown even when the first one blocks.
   The flow is blocked when either group has no rule that allows it.
   A subnet or interface with no group reads "None applied: Azure allows
   it". Note that Azure refuses traffic to a Standard public IP that no
   group allows, so a machine with a Standard IP and no group at all may be
   reported as allowed when it is not. Plexus does not collect the public
   IP's SKU yet, so it cannot tell that case apart.

7. **Check the access list on the machine itself.** Plexus does not collect
   a firewall or an allowed-address list on the virtual machine, so the
   trace lists **Access list on virtual machine web-vm-01 itself** as not
   checked, and the summary repeats it under **Not checked**. A host
   firewall or an application's own address list can still refuse traffic
   that the two groups let in. Check it on the machine, then compare the
   source address from step 5 with that list.

If the trace says *allowed* through all of these and the user still cannot
connect, the cause is outside the trace: the name resolves to another
address for the user, the server is not listening on the port, or the
machine's own firewall refuses the flow. When the trace started from an
address other than the one the user's traffic leaves with, trace again from
the address step 5 gives, opened by its URL.

### User and users group criteria

A trace can be from a user as well as from an address: the identity the
network knows the source's traffic by. Plexus takes it from one of two
places:

- **The connection.** From the address of a user connected to Cato, the
  trace is from that user, with nothing to type: it starts at the user's
  device, whose Client is what the flow comes in by. The result carries the
  user's name in `source_user` and `source_user_from` `connection`. It
  decides the rules of that Cato account only: any other firewall on the way
  knows its users in its own way, so its user rules need a name. A whole
  network as the source is from no user, and so is that address with another
  device picked for it (the Cato Cloud, as one address of the user pool).
  Traffic the user's [Split Tunnel](cato-topology.md) sends out of the device
  directly does not come in by the Client: rules on its way are not decided
  for the user.
- **A name.** A user name or an e-mail given with the trace (`Tracer.trace`
  `source_user`) decides the user rules of every firewall below. Where the
  source is the device of another connected user, the name takes that user's
  place; with no source device, the trace starts at the user named when that
  is one connected user (see below). Path Mode asks for one in its [User name
  box](#the-user-name-box) (`source_user` on `GET /api/topology/path`), the
  Reachability tab in its [User name box](#user-name) for every flow of a
  sweep (`source_user` on `GET /api/topology/reachability`), the Software
  page's [Check connectivity](software-versions.md#check-connectivity) asks
  for one, and so do the `trace_path` [AI access
  tool](ai-access.md#tool-reference) and the ChatOps [`trace`
  command](chatops.md#commands) (`as <user>`). Each takes a name of at most
  128 characters without control characters, trimmed.

With neither, a rule whose source names users or users groups matches on
their addresses (a Cato remote user's VPN address, a users group's connected
members') and is *unknown* where they cannot be resolved. With a user, the
rule's user and group criteria are decided for that user, beside the
addresses the rule lists (any of them matches):

- A **user** matches when the user's id, name or e-mail is the rule's (case
  and surrounding spaces do not count, and `example\alice` is `alice` when
  only one of the two names a domain). A name or an e-mail you type stands
  for the user of the collected user list it names, so a rule that knows the
  user by any of the three is decided. A user the list does not hold is known
  by the text alone, which a note of the trace says ("No user collected from
  Cato Example Account has the name, e-mail or id typed"): check the spelling
  then, since part of a name finds nobody. A rule's user the list does not
  hold is known by the id and name the rule gives it, so asked about by an
  e-mail it is *unknown* ("it names user Plexus Service, whose e-mail address
  is not collected").
- A **users group** matches when the user is one of its members (each by
  id, name and e-mail). A group whose members were not read is *unknown*
  ("may match user svc-plexus@example.com: it names users group All
  Staff, whose members are not collected").
- A Cato **system group** stands for what Cato has it hold: **All Users**
  every user of the account's user list; **All SDP Users** and **All VPN
  Users** a listed user who is connected remotely (whether they count one in
  the office, in Office Mode, is not known: *unknown* there); **All Remote
  Users** the same, and never a user in the office; **All Sites** every
  host behind a site, and never a remote user. Any other one (**All ZTNA
  Users**) is *unknown*.
- A name several users of the account share is not taken for one of them: a
  rule that holds one and not another is *unknown* ("2 users of the account
  are named lee park"), except in a trace that starts at the device of one
  of them, which is from that one. Ask by e-mail, or pick the user. The users
  a rule names as its destination, and the members of a users group there,
  are told apart by id and e-mail too.
- Other source criteria that are not addresses (a host, a floating subnet,
  a network interface) still make the rule *unknown*.

A rule that matches says on what: "It matches user Dana Reyes on users group
Contractors". A rule that names users matches from any address then, and a
rule whose users have no address now (none connected) can still match. The
replies are not decided by user.

A Cato rule can also match on **how the user is connected**, all of which
must fit: the **connection origin** (a remote Client, or a site: a user in
Office Mode is at a site), the **device OS** and the **country**. The trace
takes them from the connection its source is, whoever is named in the box,
and says them with the user ("on user Dana Reyes, connection origin remote
client, connection country United States and device OS WINDOWS"). The devices
behind a site are not known, so there a rule that matches on an OS or a country is
*unknown*. Device posture profiles and other device attributes are not
collected: a rule that matches on one is *unknown* when the rest of it fits.

An **exception** of a Cato firewall rule is decided like a rule of its own.
One that fits the flow takes it out of the rule, which is listed with the
reason ("Rule 1 Block remote users ... does not apply: its exception
Contractors excludes this flow"), and the trace goes on with the next rule.
An exception for some ports leaves the rule's other ports to it, so a trace
of any traffic is taken out of a rule for tcp 443 by an exception for tcp
443. One that cannot be decided leaves open whether the rule applies: the
rule is *unknown* when it matches.

A trace that names a user and no source device (no `source_node`: the
Software page's Check connectivity, the `trace_path` tool, the ChatOps
command, a Reachability sweep from a typed source that holds the user's VPN
address, or the API or a saved path with addresses only) also starts at the user,
when the name, e-mail or id is that of exactly one remote user connected
with the Cato Client now. The first hop is then the user's own device, so
its [Split Tunnel](cato-topology.md) routes decide whether the flow goes to
Cato at all.

- A source address that is the user's VPN address is traced as typed.
- Another source address is replaced by the user's VPN address, and a note
  names both: "192.0.2.10 is not an address of the connected remote user
  Lee Park: the trace starts at that user's VPN address, 198.51.100.14."
- Several connected users with that name (one user on two devices, or two
  users of one name): the trace starts where the address is collected, as
  it does with no user, and a note lists them with their VPN addresses.
  Name the user by e-mail, or pick the user's device as the source.
- No connected user with that name: the trace starts where the address is
  collected, and a note says "No connected remote user is named ...". A
  user who is registered but not connected has no device on the map.
- A Cato snapshot collected before this was added does not say who its
  connected users are: the trace starts where the address is collected,
  with no note, until the account is collected again. The same holds for a
  [trace as of a past date](#a-trace-as-of-a-past-date) that reads such a
  snapshot.

A source device that was picked is kept, with one exception. In Path Mode
(and in the exported topology file) the source is always a pick with its
device, and for a Cato remote user address pool that device is the **Cato
Cloud**, which holds no user's Split Tunnel routes. So a trace from a pool
address or a whole pool with the pool's Cato Cloud as its source device
also starts at the user, when the name is that of exactly one connected
remote user of that same Cato source. Any other picked device (a site's
Socket, a firewall, a switch) is never replaced by the user's name. When
no connected user, or several, have the name, the trace stays on the Cato
Cloud and says so in a note; see [A pool address with no user
named](#a-pool-address-with-no-user-named) for what it then shows.

Where a name applies: Cato's WAN and internet firewall rules and its Network
Rules and their exceptions, so the rule that routes a user's traffic out,
and with it the egress address, is the user's, and the user fields of every
other firewall Plexus reads: Palo Alto Panorama security
rules' `source-user`, FortiGate firewall policies' users and groups, ASA
and FTD access list entries' user arguments, SRX security policies'
`source-identity` and FMC access control rules' users (below). On these
firewalls the users are a condition of their own: a rule matches a flow
only when its source addresses do *and* one of its user entries does (a
Cato rule's users are alternatives to its addresses instead). Asked about
no user, a rule that names users stays *unknown* when it matches, as
before. Asked about one, a rule that names only users it is not, and no
group that may hold it, does not match.

**Panorama `source-user`**, asked about a user:

- `any` is no condition; `known-user` matches any user asked about.
- `unknown` and `pre-logon` are traffic the firewall knows no user for:
  they never match a user asked about, so a rule that names only those
  does not match.
- Any other entry matches the user of that name (case and surrounding
  spaces do not count, and `example\alice` is `alice` when only one of the
  two names a domain): "It matches user alice on user example\alice".
  Panorama's configuration does not say which users a group holds
  (User-ID group lists are not read), so an entry with another name may be
  a group that holds the user: the rule is *unknown* ("may match user bob:
  it names user example\alice, which may be a group whose members are not
  collected"), never passed over. An entry in distinguished name form
  (`cn=SSH Admins,ou=Groups,dc=example,dc=com`) is such a group.

**FortiGate policy `users`, `groups` and `fsso-groups`** (from the
configuration backup), any of which matches:

- A user (`config user local`) matches by its name, or by its
  `email-to` address; asked about by an e-mail it has none for, it is
  *unknown*.
- A firewall user group (`config user group`) matches its members that
  are local or PKI users, by their names and e-mails. A member that is a
  remote server (LDAP, RADIUS, TACACS+, SAML, with or without `match`
  entries) or an FSSO group holds users Plexus does not collect, so any
  other user may be in the group: *unknown* ("it names user group Staff,
  whose members on LDAP server corp-ldap are not collected"). So is a
  group of another type (FSSO, RADIUS single sign-on, guest), a group the
  configuration does not define, and an `fsso-groups` entry.

**ASA and FTD user arguments** (`access-list ... extended permit tcp user
EXAMPLE\alice any ...`), from the configuration backup:

- `user any` matches any user asked about (any address mapped to a user
  name); `user none` (an address mapped to no user name) never does.
- `user DOMAIN\name` matches that user (`LOCAL\admin` is a local user);
  the ASA knows no e-mail address, so asked about by an e-mail it is
  *unknown*.
- `user-group DOMAIN\\name` is a directory group whose members are not
  collected: *unknown*.
- `object-group-user` matches the `user` members of the `object-group
  user` and of the groups it nests (`group-object`); a `user-group` member
  may hold any other user: *unknown*.
- Security groups (`security-group`, `object-group-security`, TrustSec
  tags) are not users: an entry that names one stays *unknown*.

**SRX `source-identity`** (from the configuration backup):

- `any` is no condition; `authenticated-user` matches any user asked
  about.
- `unauthenticated-user` and `unknown-user` (a user the authentication
  source could not identify) are traffic with no user: they never match.
- Any other entry matches the user of that name; otherwise it may be a
  role or a group (Junos reads a user's groups as roles) whose members are
  not collected: *unknown*, never passed over.

**FMC access control rule users** (the rule's user condition):

- A realm user matches that user; the FMC's user objects carry no e-mail
  address, so asked about by an e-mail it is *unknown*.
- A realm user group's members are not collected: *unknown*.
- The special identities Failed Authentication, No Authentication Required
  and Unknown are traffic with no named user: they never match. Guest
  (captive portal guests) may be anyone: *unknown*.

#### A pool address with no user named

A trace from a Cato remote user address pool (the Cato Cloud's **VPN
address pools**), or from an address in one that no connected user holds,
starts at the **Cato Cloud**: there is no device whose Split Tunnel routes
it could follow, so the trace goes on as if the flow were sent to Cato.
The same holds when a user is named but the trace still starts at the Cato
Cloud: no connected remote user has the name, several have it, the one
user's VPN address is not one the trace can use, or the source is a pool
row of a [Reachability sweep](#user-name) that does not hold that user's
VPN address.
When an enabled Split Tunnel rule could send the
destination out of the user's device directly instead, the Cato Cloud hop
of the request has a *not decided* route item, **Split Tunnel policy**,
that names each such rule with who it applies to and why:

- *an exception*: a *route all to Cato except* rule whose ranges overlap
  the destination;
- *not selected*: a *route only selected* rule whose ranges do not hold
  all of the destination;
- *exceptions* or *selected destinations that are not addresses*: the rule
  names domains, FQDNs, applications or a global IP range that was not
  read (a *route only selected* rule whose ranges hold the destination
  sends it to Cato whatever else it names, and is not listed);
- *a file the user uploads* (a user-defined rule) and *an action Plexus
  does not know*.

The item lists five rules and counts the rest. It makes the request *not
decided*: which rule applies depends on the user, so name the user (or
pick the user's device in Path Mode) to decide it. With a user named the
item says the trace is not from the device of one connected remote user
with that name, and it is decided once exactly one such user is
connected. There is no item when
no rule could apply, when the policy is disabled or has no enabled rule,
when the policy was not collected (the hop lists **Split Tunnel policy**
among what was not collected), when the trace starts at a user's own
device, when the source is not in a pool of the account, or in the
replies. Nor is there one on a
Cato Cloud hop the trace reaches later: when a user's rule sends the flow
out of the device directly and the
[local address](#a-remote-users-direct-traffic) the client table gives the
device is in a pool of the account, the trace goes on from the Cato Cloud,
and that rule has already decided the flow. A Cato account collected
before the Cato Cloud kept the policy gets the item after its next
collection.

### Cato network rules and the egress address

The Cato Cloud's internet egress follows the account's Network Rules
(`policy.wanNetwork`, read with the other policies). At the Cato Cloud hop
the trace walks the enabled **INTERNET** rules in order and shows:

- the first rule that matches the flow on addresses (source: a site, range,
  user, users group or group, resolved as the firewall rules are, and the
  users and users groups decided for the user a trace is from: see [User
  and users group criteria](#user-and-users-group-criteria);
  destination: addresses; application field: global IP ranges, groups of
  addresses, custom services, custom applications defined by destination IP
  or port), with an exception of the rule that matches excluding it. Its
  route decides the source the flow leaves Cato with: **NAT** gives the
  allocated IP (several when the rule names several; each is then checked
  where the address matters, and a security group that admits only some of
  them is *partial*, naming which); **VIA**, **OPTIMIZED** and **NONE** leave
  behind the shared address of a PoP, which Cato does not report, so the
  source is an unknown public address; **BACKHAUL** leaves through a site's
  own internet connection, which is not traced (*unknown*). With no rule
  matching, Cato's default is the PoP the flow is connected to
- every enabled rule ahead of it that matches **only by name**: a domain, an
  FQDN, an application, an app category, a custom category (Cato's API does
  not list a custom category's contents) or a custom application defined by
  domain. Cato tells those from the hostname it sees (its DNS, the TLS SNI)
  or from application identification, and a connection made to the bare IP
  gives it no name. The item says so (**Rule 2 Geoblocked apps egress matches only
  if Cato identifies the traffic by name ... A connection made to the bare
  IP 203.0.113.60 falls to Rule 4 Internet Traffic - Predefined**) and the
  route that rule would take. The trace follows the bare-IP path
- a rule ahead of it that may apply because it names something Plexus
  cannot resolve (a users group whose members were not read, a custom
  application whose definition was not collected) is *unknown*. When
  several rules ahead are left undecided only by what the traced
  destination is (a domain Cato's catalog does not tie to an application,
  so no rule naming an application can be decided), they are one item:
  how many rules may apply, the names they use, the reason once, and the
  route each would take, rules of one route together

An allocated IP's address is read from the account's allocated IP list
(`popLocations.allocatedIpList`), else from the allocated IP's name
("NAT IP Ashburn - 192.0.2.101", and the item says so). When the Network
Rules were not collected, were read with the reduced query, or the policy
is off, the rule item is *unknown* and the source is an unknown public
address.

Where an unknown public address meets a security group, network security
group, VPC firewall rule or network ACL, only a rule for every address
decides: one that admits part of the public address space (a partner's
allow list) is *unknown*, and the item lists the rules, so the mismatch is
visible (**The flow leaves Cato from the shared address of its PoP, which
Cato does not report, so whether this lets it in is not known. Only part of
it is allowed: sql-public: tcp 1433 from 192.0.2.101/32; ...**). A rule for
private ranges never matches it. The replies of such a flow are not traced:
the address they go back to is not known. With a known allocated IP, the
replies go back to the Cato Cloud, which translates them to the original
source.

Several candidate addresses are carried to a cloud's security groups and
network ACLs; any other device on the way (a Meraki or FTD inbound rule
behind a public address) sees the first of them.

#### The egress check (Monitoring > Alerts, Source Cato egress check)

The same evaluation also runs on its own, without a trace, as the **Cato
egress vs cloud allow-lists** check
(`netcontrol/integrations/cato/egress_check.py`,
`netcontrol/routes/cato_egress_check.py`). It runs on the server after every
stored Cato collection and every AWS, Azure or GCP discovery (scheduled or
manual, so hourly by default), and on demand (**Run Check** on Monitoring >
Configure > Rules, Kind Vendor alert feeds, or `POST /api/monitoring/cato-egress/run`). Its
findings are listed under Monitoring > Alerts with the **Source** filter on
**Cato egress check**. For the latest
snapshot of every Cato account it:

1. finds every collected instance with a public address (an EC2 public or
   Elastic IP, an Azure VM's public IP, a GCP external IP) and the inbound
   allow rules of its filters (security groups, NSGs of its subnet and NIC,
   VPC firewall rules) whose source names one of the account's allocated IPs,
   exactly or by a covering range no broader than /16 (a rule for every
   address, or a /8, says nothing about Cato and is left out);
2. evaluates, with the network rules above, a flow to that public address on
   the rule's protocol and ports from every source the Cato Cloud routes
   (each site range and each connected remote user);
3. checks every allocated IP a matching NAT rule leaves with against the
   instance's filters (network ACL and security groups, NSGs, or firewall
   rules), the same way a trace does.

Managed services are checked the same way: a public frontend delivered to a
private address of the service (see "Managed cloud services") with the
service's security groups (AWS) or its subnet's network security group
(Azure), and an Azure Firewall DNAT rule whose source addresses name an
allocated IP, which is an allow-list of its own: its public address on the
rule's protocol and ports is evaluated, and an allocated IP gets in when
the rule's sources take it. A public frontend with no private address
behind it (an Azure public load balancer, a GCP external forwarding rule)
has no filter of its own and is not checked.

One finding is kept per (Cato account, instance, public address, ports, cloud
rule), with the worst result over the sources and the sources of each result
listed:

| Finding | Severity | When |
|---|---|---|
| Reachable only by hostname | warning | The bare-IP flow falls to a NONE / VIA / OPTIMIZED / BACKHAUL rule (or none) while a rule ahead of it NATs to the allowed IPs but matches only by name. The message names both rules, the instance, address and port, and the cloud rule. |
| Allocated IP mismatch | warning | The rule that matches NATs to allocated IPs the instance's filters do not let in. |
| No Cato rule egresses via the allowed IPs | warning | No rule that applies NATs to the allowed IPs. |
| Undetermined | info | A rule that NATs to the allowed IPs may apply but names something that cannot be resolved, or a NAT rule's address could not be read. |
| Account notes | info | Network rules not collected (a snapshot taken before they were read), read with the reduced query or turned off; allocated IP list not collected (the addresses the NAT rules name are used instead); no Cato source; no cloud account collected. |

A source whose flow leaves from an allowed IP raises nothing. Findings are
stored in `cato_egress_findings` (migration 0078): a run updates the ones it
reports again, resolves the ones it no longer reports (unless that cloud
could not be read this run) and reopens a resolved one that comes back.
A warning alerts once while it stays open: as a `cato_egress` monitoring
alert when the instance's public or private address is an inventory host
(deduplicated per finding; acknowledged as `auto-resolved` when the
finding resolves or turns informational), otherwise straight to the
notification channels. `GET /api/monitoring/cato-egress/findings`
(`include_resolved`, `limit`) lists them, each with `entity_key`: the
tracked entity of its cloud resource (the one cloud device entity of that
provider whose id is the resource's; '' for none or more than one), whose
view the finding's **Resource** opens; both endpoints need the
`monitoring` feature (`monitoring.write` to run).

## What each source contributes

| Source | Traced | Not collected |
|---|---|---|
| Meraki | Layer 3 firewall rules, inbound firewall rules, site-to-site VPN firewall rules, 1:1 NAT, port forwarding, 1:Many NAT, VPN subnet translation, static and AutoVPN routes, routes to non-Meraki VPN peers, switch ACLs and SVI routes | Layer 7 firewall rules, group policies |
| Cisco FMC | Prefilter rules, access control rules (their users decided for a trace from a user), NAT rules, connected and static routes, site-to-site VPN protected networks | Routes learned by BGP, OSPF or EIGRP, access control rules beyond the first 1000 |
| Palo Alto Panorama | Security rules in the order each firewall applies them (shared, device group and ancestors, pre then post, the intrazone and interzone default rules) with their zones, addresses and services, NAT rules, connected routes, GlobalProtect address pools on their gateway's tunnel interface (a flow from a pool address enters in that interface's zone), the firewall's routing table (static, BGP, OSPF) or else its configured static routes, IPsec tunnels and their state | Rules configured on the firewall itself, App-ID (a rule with applications or `application-default` is unknown when it matches), users, URL categories, FQDNs and dynamic address groups, routes learned by BGP or OSPF when the routing table was not read; see [panorama-topology.md](panorama-topology.md#search-and-path-mode) |
| Cato | The hops: Socket or remote user, PoP, Cato Cloud, PoP, Socket; the WAN firewall rules for a destination a site's range or a user's address covers (WAN traffic) and the internet firewall rules for any other destination, a private one included (internet traffic), applied once at the PoP the flow enters by and decided for the connected user the source is: users, users groups, system groups, connection origin, device OS, country and exceptions ([details](#user-and-users-group-criteria)); a remote user's Split Tunnel rule (the first enabled one that matches the user, by name or users group membership, else all traffic to Cato): the global IP ranges of a *route all to Cato except* rule leave the device directly and the rest goes to the PoP, the global IP ranges of a *route only selected* rule go to the PoP and the rest leaves the device directly; a rule whose source network (any managed or unmanaged network) the configuration cannot decide is settled by the Split Tunnel configuration the user's Cato Client reported for the device connected now (its latest Client Connectivity Policy event): *Disabled* is all traffic to Cato, *Admin Defined* or *User Defined* decides the rule when only one rule that may apply has that mode; a user in Office Mode is behind the site, where the policy does not apply; at the Cato Cloud, the INTERNET Network Rules: the first rule that matches on addresses, its route and the allocated IP the flow leaves from, with the rules ahead of it that match only by name listed ([details](#cato-network-rules-and-the-egress-address)) | The shared public address of a PoP (a flow leaving behind one has an unknown public source), the contents of custom categories, the internet path of a backhauled flow; routes learned by BGP; rule objects Plexus cannot turn into addresses (groups and users groups whose members were not read in full or include a host or VLAN, containers, applications, categories, device posture profiles and other device attributes, and the device OS and country of a flow from no connected user) make a rule that matches *unknown*; a group or users group read in full is resolved to its members' addresses (a users group to its connected members' VPN addresses); a user's default route is *unknown* when its Split Tunnel rule names domains, FQDNs, applications or a global IP range that was not read, covers web traffic only, is user-defined, when a rule ahead of it may apply (users groups whose members were not read in full, managed networks with no Client report for the current device or a report that fits several rules, an OS or country Cato did not report), or when the policy was not collected; the network of the user's device (its local subnet, and its local address unless the Meraki client table places it; see [A remote user's direct traffic](#a-remote-users-direct-traffic)); see [cato-topology.md](cato-topology.md#search-and-path-mode) |
| Appgate SDP | The hops: user, Gateway. Each Gateway applies the **Entitlements** of its site (sources the tunnel addresses of the connected users that hold each one, default deny) and its **Allowed destinations**, routes each user's tunnel address back over the tunnel, and translates the client pool when the site uses SNAT; a user routes what its entitlements cover to the Gateway that grants them and has no other route (split tunnel) unless a site is its default gateway | Entitlement hosts that are names (`dns://`, `aws://`...), HTTP method rules and, without the per-user access details, which users hold an entitlement; see [appgate-topology.md](appgate-topology.md#search-and-path-mode) |
| [Cisco ACI](cisco-aci.md#topology-map-and-path-trace) | Learned addresses and leaf ports, connected subnets, fabric links and contracts in one enforced VRF. An external security prefix can select an L3Out group. | Missing or ambiguous attachments, competing paths and unsupported policy can prevent a decision. An external permit does not prove an installed route or a return path. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#topology-map-and-path-trace) | Connected service subnets, installed IPv4 OMP routes, directed BFD tunnels and active centralized data policies, including direct internet access through VPN 0. | Missing evidence, unsupported matches and steering, or competing paths give an unknown result. The translated internet address and local firewall rules are not collected. |
| F5 BIG-IP | **Virtual servers** rules, translation to one available pool member, automap or a SNAT pool, reverse translations for replies, self addresses by VLAN and static routes. See [the F5 BIG-IP guide](f5-big-ip.md#topology-map-and-path-trace). | An attached iRule can leave the decision unknown. Local traffic policies, packet filters, standalone SNAT and NAT objects, self IP port lockdown, nonzero route domains and dynamic routing are outside the model. An allowed trace cannot verify them. |
| Inventory devices | Read from the latest route capture and configuration backup, which **Sources → All other devices (SSH) → Collect**, the monitoring poll (routes) or a Config Backups policy (configuration) write; see [below](#inventory-devices-and-configuration-backups). The routes of the latest SSH route table capture, with every VRF's table where the platform lists them (Cisco IOS, IOS-XE, NX-OS, IOS-XR, ASA and FTD, Arista EOS, Juniper Junos, Fortinet FortiOS, Aruba AOS-CX and AOS-Switch); for an OPNsense firewall, the routing table and interface addresses its collection stores instead of an SSH capture. From the latest successful [configuration backup](#inventory-devices-and-configuration-backups) of those platforms: the access lists applied to each interface, in and out (switches and routers, Junos filters), the stateful rule sets of a firewall (ASA / FTD access groups and security levels, SRX security policies, FortiGate firewall policies), their NAT rules, the interface addresses, secondaries, zones, VRFs and HSRP / VRRP / GLBP / VARP / active-gateway addresses, and the connected and static routes of the VRFs the capture lacks | Access lists of a device without a successful configuration backup, or of a platform Plexus does not read (PAN-OS: trace it through a Panorama); objects, object groups, address books, applications, services and port names the configuration does not define, FQDN, geography and wildcard objects, wildcard masks that are not a prefix, time ranges and schedules, DSCP, TCP flag and ICMP type matches, users, identities and security groups, negated matches (a rule that uses one is *unknown* when it matches; users and identities are decided for a trace from a user); IPv6 access lists and policies, port and MAC access lists, VLAN access maps, classifier and traffic policies, policy-based routes other than Cisco route-maps, zone-based firewall policies, inspection and application services, VPN tunnels, other VDOMs and contexts; without a route capture, the routes learned by the routing protocols the configuration runs |
| AWS | Route tables, transit gateways, VPC peerings, network ACLs, security groups, as in [the AWS check of a path](aws-topology.md#the-aws-check-of-a-path) | See that section |
| Azure | Effective routes and network security groups, as in [the Azure check of a path](azure-topology.md#the-azure-check-of-a-path) | See that section |
| GCP | Subnet, peering, static and dynamic routes, VPN tunnels, Cloud NAT and VPC firewall rules, as in [the GCP check of a path](gcp-topology.md#the-gcp-check-of-a-path) | See that section |

Whether what is not collected makes a hop *unknown* or is a note is
explained under [What is not collected](#what-is-not-collected). A Cato
trace between sites is decided by the WAN firewall at the PoP the flow
enters by, and is *unknown* only where it matters whether a rule that names something Plexus
cannot evaluate (a users group whose members were not read, an application) matches. A flow to the internet leaves the Cato Cloud as its Network Rules decide (see [Cato network rules and the egress address](#cato-network-rules-and-the-egress-address)). The other Cato policies (the WAN rules of the Network Rules, Socket LAN, TLS inspection, client connectivity and the rest) are listed in the node details, not applied in the trace. A trace from a
Cato remote user first follows the user's Split Tunnel rule, which decides
whether the flow enters Cato at all.

### A remote user's direct traffic

Traffic a Split Tunnel rule sends out of the device directly leaves by
*Local network (direct)*, the device's own network, which Plexus does not
collect. That interface carries the public address the Cato Client connects
from (Cato's `remoteIP`), when it is a public one. The trace uses it this way:

- A destination that is not on the internet (a private address, or any
  destination of a route other than the default) is followed to the device
  on the map that answers on that public address (an appliance's WAN
  uplink; of a warm-spare pair, the primary). The route item names the
  device and its interface; a link item, *not decided*, says the hops
  between the device's network and that appliance are not on the map. The
  flow arrives there as LAN traffic, with no link on the map. When no
  device on the map answers on the address, the trace ends at the user and
  the item names the address it looked for.
- A public destination of the default route goes to the internet, as
  before. It leaves with the device's local address, and the network behind
  that public address gives it a public one on hops the trace does not
  walk. A *Local address* item on the user's hop says so. The replies go
  to that public address, never to the user's VPN address, so they are not
  traced and whether routing is asymmetric is *unknown*; the result is
  the request's. When a cloud or a device on the map holds the public
  destination, the request reaches it with an unknown public source (an
  *Internet* item says so), so a rule set there that names a source
  decides only part of the traffic.
- The traffic leaves with the device's local address, which no Cato field
  holds. When the Meraki client table of the network of the appliance that
  answers on the public address lists the device, that address is used: the
  first DNS label of the device name Cato reports must equal the first
  label of the client's description (its reported name), ignoring case,
  and of several such rows the most recently seen is taken. The item names
  the address, VLAN, network, the Meraki device that saw it and when; the
  walk goes on from the device whose collected subnet holds the address (a
  first hop, so its interface is picked by that address), and the replies
  are traced back to it. When no collected subnet holds the address, the
  walk goes on from the appliance that answers on the public address, and
  the replies are not traced: nothing on the map says where they go. If the
  traffic then crosses the internet to a cloud with that local address not
  translated, the cloud's filters are checked against an unknown public
  address, never the local one.
- Without such a row, the source from there on is any address: a rule set
  that names a source decides only part of the traffic. Where the replies
  go is not known, so they are not traced and whether routing is
  asymmetric is *unknown*.

The client table is what the latest Meraki collection stored. A trace
exported to an HTML file carries the placements found when it was made.

### Inventory devices and configuration backups

A trace reads two things per inventory device: its newest route table
capture and its newest successful backup of the running configuration,
which hold its routes and its access lists, policies and NAT rules. Either
comes from any of:

- **Sources → All other devices (SSH) → Collect** on the Topology page: one
  read-only SSH session per device (every inventory device but the
  ICMP-only ones, or one group's devices) reads both. The credential
  defaults to the service credential named under Settings; an
  administrator can pick any service credential, and anyone one of their
  own. No monitoring or backup policy is needed. An unchanged route table or configuration writes
  no new row; a device that fails is listed with its reason.

  The same session also reads the tables the map shows on a node, which
  otherwise only the SNMP collectors write, so a switch without SNMP still
  shows its VLANs, ports and neighbors:

  | Table | Commands | Stored as |
  |---|---|---|
  | VLANs | `show vlan brief` (IOS, IOS-XE, NX-OS, EOS), `show vlans` (Junos, AOS-Switch), `show vlan` (AOS-CX) | the node's VLANs; when the command is rejected or not parsed, the `vlan N` / `name X` blocks of the configuration just read |
  | Ports | `show interfaces status` and `show interfaces switchport` (IOS, IOS-XE), `show interface status` and `show interface switchport` (NX-OS), `show interfaces status` (EOS), `show interface` (AOS-CX), `show interfaces brief` and `show interfaces status` (AOS-Switch); for the MTU also `show interfaces` (IOS, IOS-XE, EOS) and `show interface` (NX-OS) | the node's interfaces: state, speed, duplex, description, access VLAN, the MTU (IOS, IOS-XE, NX-OS, EOS, AOS-CX) and a trunk's native VLAN (IOS, IOS-XE, NX-OS, AOS-CX), each left unread on another platform, a trunk's allowed VLANs (`1-4094` when it allows all) |
  | Neighbors | `show cdp neighbors detail` and `show lldp neighbors detail` (IOS, IOS-XE, NX-OS, IOS-XR), `show lldp neighbors detail` (EOS), `show lldp neighbors` (Junos), `show lldp neighbor-info detail` (AOS-CX), `show cdp neighbors detail` and `show lldp info remote-device` (AOS-Switch) | the map's links, with the neighbor's capabilities; an LLDP entry for a neighbor CDP also reports on that port is one link. A neighbor that is a Meraki (or other integration's) device on the map becomes a link to that device. A neighbor whose capabilities make it an end device (a phone, or a station such as a server or a camera), or an LLDP neighbor that advertises nothing but its name (a workstation's host agent), stays off the map until **View → End Devices** is ticked; a name several neighbors print (a phone model) is one node per address, not one shared node |
  | MAC addresses | `show mac address-table` (IOS, IOS-XE, NX-OS, EOS), `show mac-address-table` (AOS-CX), `show mac-address` (AOS-Switch) | the MAC address table |

  The output is parsed with ntc-templates. A device type without a driver
  (HP Comware, for one) gets the Cisco IOS commands; one with no command
  line (an Aruba Instant On switch, see [HPE Aruba and HP
  switches](aruba-switches.md)) is not read. A table that is read
  replaces what SNMP stored for that device (a VLAN the device no longer
  lists is removed); a table the platform has no command for, or one the
  device rejects, is skipped and the stored one stays; one the device
  printed but no template parsed is listed as *not parsed*. Firewalls (ASA,
  FTD, FortiOS, PAN-OS) are read for routes and configuration only.
- The **monitoring poll** (routes), with SSH polling and route collection on.
- A **Config Backups** policy (configuration) that has run at least once.
  Drift checks, compliance scans, risk analysis, deployments and the
  upgrade Prestage store their captures there too. The trace reads the
  plain `show running-config`; the copy with default settings included
  (`show running-config all` on IOS, IOS-XE, NX-OS and EOS) is kept beside
  it for backup search.

A new capture or backup is read at the next trace. The device's type
(Inventory, *Device type*) picks the reader: Cisco IOS and IOS-XE, NX-OS,
IOS-XR, ASA and FTD, Arista EOS, Juniper Junos (a `display set` backup),
Fortinet FortiOS, Aruba AOS-CX and AOS-Switch (HP ProCurve). A device of
another type (Palo Alto PAN-OS, which Plexus traces through a
[Panorama](panorama-topology.md) instead) or without a backup reports
*Access lists are not collected* as *unknown* where a flow crosses it.

Every reader gives the interfaces with their addresses, secondaries, VRFs,
state and virtual addresses (HSRP, VRRP, GLBP, VARP, an AOS-CX active
gateway), which are addresses of the device. The routes are those of the
route capture; the connected and static routes of a VRF the capture holds no
table for come from the configuration, and so do all of them when there is
no capture, the routes the routing protocols learn then being *not
collected*. What the configuration uses and Plexus does not read (IPv6, MAC
and port access lists, VLAN access maps, classifier and traffic policies,
policy-based routes other than [Cisco route-maps](#route-maps-policy-based-routing),
zone-based firewall policies, inspection, VPN tunnels, other VDOMs and contexts...) is listed as not collected. An entry Plexus
cannot turn into addresses, protocols and ports (an object, group, address
book, application or port name the configuration does not define, an FQDN,
geography or wildcard object, a wildcard mask that is not a prefix, a time
range or schedule, a DSCP or TCP flag match, an [ICMP type](#limits), a user,
identity or security group, a negated match) is one that [cannot be
decided](#rules-that-cannot-be-decided): it makes a flow it matches *unknown*
where it matters whether it applies. A trace from a user decides the users, user groups and source
identities of FortiGate, ASA / FTD and SRX rules (see [User and users group
criteria](#user-and-users-group-criteria)); security groups stay *unknown*.

**Switches and routers** (IOS, IOS-XE, NX-OS, IOS-XR, EOS, AOS-CX,
AOS-Switch, and the firewall filters of a Junos device). Each access list
binding (`ip access-group`, IOS-XR `ipv4 access-group ... ingress|egress`,
AOS-CX `apply access-list ip`, Junos `filter input|output`, a filter list
read as the one filter its filters make) is a rule set of its own, named
after the list, direction and interface (*ACL USERS-IN in on Vlan10*). It
applies only to traffic entering (`in`) or leaving (`out`) that interface,
by any of its addresses (secondary and virtual ones included),
and is matched after the route lookup with the other rule sets a device
applies to all traffic. Entries are matched in order and the first that
matches decides; when none does, the implicit deny at the end of every
access list denies the flow. A remark or comment is shown with its entry.
These rule sets are stateless, so the replies are matched again on the
interfaces they arrive on and leave by: an entry with `established` (Junos
`tcp-established`) matches TCP replies only and never lets in a request,
which opens the connection. A binding to an access list the configuration
does not define is *unknown* when a flow meets it, and so is what an IOS-XR
entry with a next hop of its own, an NX-OS entry that redirects or a Junos
term with filter-based forwarding matches. A Junos term with an `except`
address cannot be decided.

**Cisco ASA and FTD.** Interfaces are known by their `nameif`, in the rules,
the NAT rules and the route table alike. An access list bound with
`access-group ... in|out interface` decides for its interface, a global
access group is checked after the interface's own inbound list and before
the implicit deny, and an interface without an inbound list follows the
security levels: traffic may leave by an interface of a lower level, needs
`same-security-traffic permit` to reach the same level or go back out of the
interface it arrived on, and never passes through a management-only
interface. All these rule sets are stateful, so the replies of an allowed
request pass. Objects and object groups are resolved to addresses and ports;
a network group that holds an FQDN object matches any address, so an entry
that names it cannot be decided, rather than being missed. NAT is read in ASA order (twice
NAT, object NAT, twice NAT after auto) and traced like FMC NAT; a rule whose
networks or services are not all addresses or single ports is listed as not
collected. On an FTD, the LINA access list is read with its `ifc` interfaces
as zones; what a permit entry of a rule LINA labels other than *L4 RULE*
matches is *unknown*, since Snort may still decide it by application, URL or user. Not
collected: site-to-site and remote access VPN, inspection policies, multiple
context and transparent mode, IPv6, EtherType and
WebVPN access lists, and the pre-8.3 `nat` / `global` / `static` syntax.

**Juniper SRX.** The security policies are one stateful rule set: the
zone-pair policies in their order, then the global policies, then the
default policy (deny unless `permit-all`), each entry matching the zones its
interfaces are in. Addresses resolve through the global and zone address
books (addresses, ranges, address sets), applications through the custom
applications, application sets and the common `junos-*` defaults. Source,
destination and static NAT are read in the order the SRX applies them.
Interfaces are the logical units (`ge-0/0/0.0`, `irb.100`), named as SNMP
and `show route` name them; a routing instance is a VRF. Not collected:
application services (IDP, UTM, AppFW) and policy-based IPsec tunnels,
security screens, IKE and IPsec VPNs, configuration groups, interface
ranges, logical systems, IPv6 and other-family filters, NAT rules whose
addresses or pools do not resolve. A backup in the hierarchical format gives
only a note: back the device up with `show configuration | display set`.

**Fortinet FortiGate.** The firewall policies, in order, are one stateful
rule set that ends in the implicit deny, each entry matching its source and
destination interfaces or zones (system zones and SD-WAN zones; `any` matches
all); a zone with `intrazone allow` adds an allow entry after them. Address
objects (subnets, ranges, interface subnets, groups) and services (custom
port ranges, including `dst:src` forms, service groups, and the predefined
services) are resolved; a VIP named as a destination matches its mapped
address, as the FortiGate matches after destination NAT. NAT: the virtual
IPs (with port forwarding), the policies with `nat enable` (to the egress
interface or an IP pool) and the central SNAT map when central NAT is on.
Only the root VDOM (or the first one) is read; the others are listed as not
collected, as are IPv6, proxy, multicast, local-in and DoS policies, IPsec
tunnels, policy routes, SD-WAN rules, load-balance and FQDN virtual IPs. In
NGFW policy-based mode the security policies are not read, so whatever a
policy matches is *unknown*. An interface address learned by DHCP or PPPoE is not in
the configuration; the route capture supplies its network.
Without a route capture the trace uses the static routes of the saved
configuration: the lowest distance wins, then the lowest priority, so a
backup route of the same distance and a higher priority carries nothing while
the primary is installed. Routes equal in both are
[equal-cost paths](#equal-cost-paths). A route that sets no priority has the
FortiOS default (0 before 7.0.3, 1 since), and a static route over SD-WAN has
the priority of each SD-WAN member. A static route out of an interface the
configuration shuts down is not used, on any platform. With a route capture
the routes are those of the capture, and the same rule applies to the
priority it prints: in `[10/0] via 203.0.113.1, wan1, [5/0]` the distance is
10 and the priority 5 (none printed counts as 0). The FortiGate lists a
standby route of the same distance beside the primary; the trace follows only
the primary, until a later capture no longer lists it.

**OPNsense.** Read from the `config.xml` the OPNsense collection stores as
the host's config backup. Each interface's filter rules are a stateful
access list bound in, in pf order (the quick rules in order, then the rules
without quick, the last one first, then the default block); floating rules
with direction `out` make an out list that ends in the default pass.
Aliases (host, network, network group, port, nested) and interface
networks and addresses (`lan`, `lanip`, `(self)`) are resolved, an
interface whose address DHCP, PPPoE, DHCPv6 or track6 assigned with the
live address the collection stored (else unresolved); URL table,
GeoIP and other dynamic aliases and host names are resolved from the pf
table the collection read for them (an address a complete table does not
hold does not match; one a truncated table does not hold stays
unresolved; the rule names the alias "from its pf table as read at the
last collection"), else unresolved; negations, schedules and OS
fingerprints are unresolved. NAT: 1:1 NAT, port forwards (a `pass`
association adds an allow entry before the rules), and outbound NAT by its
mode (manual rules, then the automatic rules of each upstream interface).
Routes: the routing table the OPNsense collection stores as the host's
route capture (connected, static, default, learned by DHCP, PPPoE or a
router advertisement, installed by FRR, blackhole and reject routes);
without one, the static routes and the default gateway of `config.xml`,
so a destination only the default route covers is *unknown*. Not
collected: tunnels and their interface rules, policy-based routing, the
bogon table, alias tables past the collection's limits, NPTv6. See
[opnsense-topology.md](opnsense-topology.md#firewall-rules-and-path-trace).

**OPNsense firewall log evidence.** When the firewall sends its firewall
log (`filterlog`) to the Plexus syslog receiver, its request hop also
shows, under **Firewall log**, what the log showed in the last 24 hours:
the passes and blocks of each rule the trace names on that hop (or that
the rule does not log packets), and whether a logged flow matches the
traced one (source and destination inside the traced ends, the same
protocol and destination port) and with which action and rule. When the
log disagrees with the trace's decision at that hop, the line says so in
red, for example *The trace allows this flow here, but the firewall log
shows it blocked 5 times*. The evidence is added by the server only: it
is not part of a trace inside the HTML export, and a hop through a
firewall without log lines in the window looks exactly as before. Setup
and limits:
[opnsense-topology.md](opnsense-topology.md#firewall-log-evidence).

A device with no routing data, such as an external neighbor, is passed over
the shortest way on the map, each such hop with one unknown item, and the
asymmetry line then says *unknown*.

### Routing state for backup paths

A route table holds the routes a device uses now. What it would use if a
link or a neighbor were lost is elsewhere on the device: the second OSPF
path is in the link-state database, the second BGP path in the BGP table,
the other gateway of a pair in the group's state. Plexus reads and keeps
that too, so that the next path can be worked out from collected facts and
never guessed. A trace does not use it yet: it is collected now so that the
history is there when it does.

It is read on the SSH session that already reads the route table, with no
sign-in of its own: by **Sources > All other devices (SSH) > Collect**, and
by the monitoring poll each time it takes the full route table (**Full
route table interval**, when **Collect routes** is on). Every command is a
read-only show command on the platform's
[allow list](command-runner.md#what-may-be-sent); nothing is read over SNMP.
In a poll the reads come last and stop after 20 seconds or 1,000,000
characters, in a collection after 60 seconds: a part that was not read
keeps what was stored before.

| Kept | What it holds |
|------|---------------|
| OSPF | The link-state database (router, network, summary, ASBR summary, external and NSSA external entries, per process and area), the OSPF interfaces with area and cost, and the neighbors. Read only from a device that runs OSPF. |
| BGP | The sessions (peer, AS, state, the address or interface the session is sourced from) and every path, not only the best, of the prefixes that are kept; the prefixes advertised to up to 8 established outside peers. |
| Gateway groups | HSRP, VRRP and Arista virtual-router groups: state and virtual address and, where the platform prints them, priority, preempt and what is tracked. |
| Port channels | Each port channel, its members and whether each member is bundled now. |
| Spanning tree | Per instance the mode, bridge priority and root; per port the role, state, cost and whether it filters BPDUs; the ports that are inconsistent or err-disabled. |
| Firewall pair | The two units, which is primary, whether the secondary is ready, whether the configuration is in sync, and the interfaces the pair monitors with their state. |

**Which BGP prefixes are kept.** The default route, every prefix that is
not public address space, every prefix the router originates itself (its
own ranges), and nothing else: a full internet table is never stored. A
table of more than 20,000 prefixes is not read at all; the sessions are
still kept, and the capture is marked as cut short. Only the IPv4 unicast
table of the global routing table is read, not the tables of VRFs.

**What is read on which platform.** A platform with no reader for a row is
recorded as *unknown* for it, with the reason **Not read on this
platform**. It is never recorded as "none": an unknown part stays unknown
to whatever uses it.

| Platform | OSPF | BGP | Gateway groups | Port channels | Spanning tree | Firewall pair |
|----------|------|-----|----------------|---------------|---------------|---------------|
| Cisco IOS, IOS-XE | Yes | Yes | State, address, priority, preempt, tracking | Yes | Yes | Unknown |
| Fortinet FortiOS | Yes | Yes (no advertised prefixes) | Unknown | Unknown | Unknown | Yes (`get system ha status`) |
| Arista EOS | Unknown | Unknown | VRRP and virtual-router state and address | Yes | Unknown | Unknown |
| Aruba AOS-CX | Unknown | Unknown | VRRP state, address, priority, preempt | Yes | Unknown | Unknown |
| Cisco NX-OS, IOS-XR, Juniper Junos, Aruba AOS-Switch | Unknown | Unknown | State and address | Members; bundled state on NX-OS and Junos | Unknown | Unknown |
| Cisco ASA and FTD, Palo Alto PAN-OS, OPNsense, any other type | Unknown | Unknown | Unknown | Unknown | Unknown | Unknown |

An AOS-CX active gateway and the minimum number of links of a port channel
are settings, not state: they are in the
[configuration backup](#inventory-devices-and-configuration-backups), not
here. The port state and role spanning tree gives each port per VLAN is
collected as before, for every platform the map reads it from.

A part is also *unknown*, with its reason, when the device refuses the
command or prints an answer Plexus does not recognise, and when the parsed
capture is larger than the storage limit (20,000 database entries, BGP
paths or spanning tree ports, or 2,000,000 characters). A device that does
not answer in time changes nothing: its last capture stays, with the time
it was last confirmed. OSPF or BGP is recorded as not running only when the
device prints nothing or says so itself (*BGP not active*); any other
answer with nothing to read in it is *unknown*.

On Cisco IOS and IOS-XE, if the device rejects `show standby` or `show vrrp`,
the gateway groups are *unknown* even if the other command succeeds. The
same applies to spanning tree if the device rejects
`show spanning-tree detail` or `show spanning-tree inconsistentports`.
*Invalid input* alone cannot tell Plexus whether the feature is missing
or the account lacks access. An empty reply still means there are no
groups or instances to report. Plexus skips unsupported tables when
reading port channels on any platform or gateway groups on other platforms.

A capture is stored only when it differs from the device's last one of the
same kind; ages, timers and counters are left out so that an unchanged
network writes nothing. Captures are pruned with the route tables
([DATA_RETENTION.md](../DATA_RETENTION.md)), the newest of each kind kept. A device collected
before this was added has no capture until it is read again.

## Replies and asymmetry

The replies are traced from the destination back to the source, with the
addresses as the request left them. A device that translated the request
translates the reply back. A stateful firewall accepts the reply of a
request it allowed, so its rule sets show one information item in the
replies. Stateless rules, such as switch ACLs and AWS network ACLs, are
matched again with the reply's addresses and ports.

Routing is asymmetric when the replies do not pass the same devices as the
request. The line spells out both ways, then says where they part: the
replies go to one device instead of the one the request came by, they end
before a device the request passed, or they also pass a device the request
did not. A stateful firewall on one way only adds a warning, and the two
cases differ: one the replies pass but that never saw the request drops
them; one the request passed but the replies skip sees only half the
connection, so its connection state never completes and it can drop the
rest of the connection.

With [equal-cost paths](#equal-cost-paths) through different devices the
request and the replies of one connection may part even when the paths shown
match, so the line says *unknown* and why.

The replies to a source an MX hid behind its uplink address are addressed
to the MX itself: a vMX in NAT mode in a VPC gets them from the VPC,
translates them back and sends them over AutoVPN, which the trace follows
rather than ending at the VPC. A vMX in passthrough or VPN concentrator
mode (its collected deployment mode) does not translate, so the replies are
addressed to the branch host and the VPC routes them to the vMX by the route
table entry for the branch range (its target is the vMX's network
interface).

**Reverse** is a different question: it traces a new connection opened
from the destination to the source, with its own request and replies.

## Tracing inside the HTML export

The HTML export (`GET /api/topology/export.html`) carries the traces of the
path open in Path Mode when the export is made: both directions of every leg
between two subnets or addresses, for the traffic asked about, the direction
from the first pick to the second as the user in the **User name** box when
one is given (the other direction is a new connection, which that name does
not apply to). A connected Cato user is traced as that user in the file too.
The file's subnet box finds a remote user by name, e-mail or device name, as
Path Mode does, and says when a known user was not connected at the export.
The file keeps a typed IP address even when no collected subnet contains
it. To trace to another such address with the offline tracer, type it in
the subnet box and press Enter. A trace can stop at a known boundary, such
as a [Cisco ACI external connection](cisco-aci.md#topology-map-and-path-trace).

It also carries the path tracer itself, so the file traces any other two
subnets or addresses, offline, with no server and no network access: the
Pyodide runtime (CPython 3.14 compiled to WebAssembly), the source of the
engine's Python modules (`MODULES` in
`netcontrol/integrations/pathtrace/offline.py`) and the trace inputs Plexus
gathered over the whole map (every group) at export time: the merged graph,
the latest snapshot of every source, the discovered AWS, Azure and GCP
resources and connections, the subnets and the forwarding block of every
inventory host. Each is gzip-compressed and base64-encoded in a
non-executing block of the file. In Path Mode the file shows a traffic box
(protocol and port) and an optional user box next to the subnet box; a leg
between two subnets or addresses is traced both ways the first time it is
shown, by the same engine and with the same result as the server would give
for that data, the first pick to the second as that user. The embedded
traces are used as they are while the traffic and the user match the
exported ones. The runtime starts on the first trace, not when the file
opens: a few seconds, then each trace takes milliseconds. It runs in a web
worker made from the file's own blocks (a classic worker, else a module
worker, else on the page itself), and every file Pyodide asks for is
answered from the file, so nothing is fetched. The Report panel says
whether the file carries the tracer, its Pyodide version and when the data
was collected.

The file traces the data collected at export time; what changed later is
not in it. The runtime adds about 8.5 MB to the file, the engine's source
0.2 MB and the compressed inputs a few MB on a large map (inputs of about
30 MB compress to about 4 MB). `engine=0` exports without it, and an
export made when the runtime is not available (see
[Pyodide runtime](../deploy/DEPLOYMENT.md#pyodide-runtime-for-the-topology-html-export))
behaves as one without it: legs other than the exported ones show the path
over the links only.

The trace inputs are the complete collected configuration of every source
on the map (rule sets, NAT, routes, cloud security rules), most of which the
export's detail panels already show. Handle an export like the collected
data itself.

When Plexus serves the export, its Content-Security-Policy keeps `sandbox`
(no `allow-same-origin`) and a closed `connect-src`; with the tracer it adds
`blob:` and `'wasm-unsafe-eval'` to `script-src` and `worker-src blob:`
(`child-src blob:` for older engines). The saved file carries the same
additions in its own meta policy.

## Reachability sweep

Path Mode answers one question at a time. The **Reachability** tab of the
Network Tools page (**Network Tools → Reachability**, `/network-tools/reachability`)
asks the same question of many networks at once: *which networks cannot
reach this destination with this traffic?* For example, which user VLANs
of every branch cannot reach a file server on `tcp/445`.

Enter a **Destination** (an IP address or network; the suggestions are the
collected subnets, and a picked suggestion stands for its whole subnet at its
owner; when two sources list a subnet with the same range, site name and
subnet name, **Destination is at** or **Source is at** asks which one you
mean) and the **Traffic** (the [Traffic box](#the-traffic-box) syntax:
`tcp/445`, `udp 53`, `icmp`, or empty for any traffic), narrow the source
networks with the filters below, and press **Run**. Plexus traces the flow
from every network the filters keep to the destination, exactly as a Path
Mode trace from that network would, and lists each one's verdict. The sweep
adds nothing of its own: every verdict, summary and deciding item is the
trace's.

### Source networks and filters

The source networks are the collected subnets of the whole map (every group),
the same list Path Mode picks subnets from, the VLANs and connected networks of
inventory devices included (their site is the device's inventory group). The filters combine: a network is
swept only when it passes all of them. In the list filters, terms are
comma-separated and any one matching is enough; a term wrapped in slashes,
such as `/^VLAN 1\d\d /`, is a regular expression (RE2 syntax: no
lookarounds or backreferences); names and sites match without regard to
case.

| Filter | Query parameter | Keeps |
|---|---|---|
| Sources | `sources` | Networks of these sources (organizations, accounts, FMCs...), by id; the inventory devices are `-4` (AWS, Azure and GCP are `-1` to `-3`). Empty: every source. |
| Providers | `providers` | Networks by provider, for example `meraki`, `cato`, `fmc`, `cisco_sdwan`, `panorama`, `appgate`, `opnsense`, `bigip`, `aws`, `azure`, `gcp`, `inventory` (inventory devices). Empty: every provider. |
| Kinds of network | `kinds` | Networks of these kinds. Default: `vlan,lan,svi,range,subnet,connected` (Meraki VLANs, single LANs, switch SVIs, Cato site ranges, cloud subnets, firewall interfaces and Cisco Catalyst SD-WAN connected service subnets). Also selectable: `static` (static routes), `vpn` (VPN local networks), `peer` (behind a non-Meraki VPN peer), `pool` (remote access VPN pools), `host` (cloud VM addresses), `user` (remote users). `all` selects every kind. |
| VLANs | `vlans` | Networks whose VLAN id is listed: ids and ranges, `100, 110-120` (0 to 4095). The id is read from the network name: `VLAN <id> ...` for a Meraki VLAN or an SVI, `... (VLAN <id>)` for a Cato range. A network with no VLAN id is left out when this filter is set. |
| Name contains | `name` | Networks whose name matches a term: `user, data, corp` or `/^VLAN 1\d\d /`. |
| Exclude | `exclude` | Drops networks whose name matches a term: `voice, guest, printer`. |
| Sites | `sites` | Networks whose site name matches a term. |
| Within | `within` | Networks inside one of these CIDRs: `10.0.0.0/8, 172.16.0.0/12`. |
| Overlapping | `overlaps` | Networks that share any address with one of these CIDRs: inside one, equal to it, or wider than it. `10.64.0.0/16` keeps `10.64.10.0/24` and also a static route `10.0.0.0/8`, which Within leaves out. Use it to see what a new route would also catch. |
| In VPN | `in_vpn` | `1`: networks the site advertises into the VPN; `0`: networks it does not. A network whose source does not say is kept only when this filter is not set. |

Always left out: the destination's own network (any network that overlaps the
destination), networks of the other IP version, and a repeat of the same
network on the same device.

At most **20,000** traces run at once: 20,000 source networks for one
destination, or 20,000 source→destination pairs for
[many destinations](#many-destinations). When the filters keep more, the
sweep is refused with how many matched; narrow the filters and run again. The
traces run one after another, a few tens of milliseconds each on a large map:
a few hundred answer within seconds, a few thousand within about a minute,
20,000 within several minutes.

### Many destinations

Leave **Destination** empty and the sweep is a matrix: a second set of
filters, the same as the source filters in the table above with their query
parameters prefixed `to_` (`to_sources`, `to_providers`, `to_kinds`,
`to_vlans`, `to_name`, `to_exclude`, `to_sites`, `to_within`, `to_overlaps`, `to_in_vpn`),
picks the destination networks from the same collected subnets, and every
kept source network is traced to every kept destination network. For
example, every AWS, Azure and GCP subnet and every Cato site range
(`providers=aws,azure,gcp,cato`) to every Meraki VLAN (`to_providers=meraki`,
`to_kinds=vlan`) in one run. `to_kinds` has the same default kinds as
`kinds`.

Each destination network is traced as its whole CIDR at the device that owns
it, as a picked destination suggestion is. A pair is left out when the two
networks are of different IP versions or overlap (a network is never traced
to itself). Each row then names its destination too: the destination's site,
network and CIDR follow the source's. The `to_*` filters apply only with an
empty Destination: given with a destination, the sweep is refused.

### One source

Type a **Source** (an IP address or network, `source`; the suggestions are
the collected subnets and the connected remote users, who are also found by
e-mail or device name) and it replaces the source filters: only that source
is traced. With a **Destination** the sweep is one trace, exactly the Path
Mode trace from the source to the destination; with Destination empty, the
source is traced to every destination network the `to_*` filters keep,
leaving out the networks of the other IP version and any that overlap the
source. A picked suggestion names the source's owner (`source_org_ref` +
`source_node_id`, or the map node id `source_node`), as a picked destination
does. The source filters must be empty with a typed source, and the owner
must be empty without one; either mix is refused. The row of a typed source
shows the source as typed, with its site and device from the trace's start
(no source, provider, kind or VLAN). Its downloads are named
`reachability-from-<source>-to-<destination or matrix>-<traffic>`.

### User name

Type a **User name** (a user name or an e-mail, `alice@example.com` or
`example\alice`; `source_user`) and every flow of the sweep is traced as
that user, as Path Mode's [User name box](#the-user-name-box) traces a leg:
rules that name users or users groups, such as Cato's, are decided for
that user (see [User and users group
criteria](#user-and-users-group-criteria)), so a sweep answers *which
networks can this user not reach the server from?* The replies are traced
with no user. The results then read *... with tcp/445 as user
alice@example.com*, **Trace** on a row traces it as the same user (its
**Reverse** without the name), and the downloads add `-as-<user>` to their
name.

When the name is that of exactly one remote user connected with the Cato
Client, that user's Split Tunnel applies only to the rows whose source
network holds the user's VPN address: the user pool the address is from, in
the same Cato source as the user, or a typed **Source** that holds it and
has no device picked. Such a row is traced from the user's own device and
VPN address, so traffic the user's Split Tunnel rule sends out of the device
directly is shown leaving there (see [User and users group
criteria](#user-and-users-group-criteria)). Every other row (a site VLAN, a
cloud subnet, another pool, a network of another source that happens to
hold the address) is traced from its own network and device, as with no
user named, and the user decides only the rules that name users or users
groups. A sweep does not move a row to the user, so the Source column always
names the network that was traced or the pool the user is in.

A name longer than 128 characters or one with a control character is
outlined in red with a message under the box, and the sweep does not run
until it is fixed. **List networks** traces nothing and ignores the box.

When a Cato account on the way has no user of the name typed, a note under
the heading of the results says so ("No user collected from Cato Example
Account has the name, e-mail or id typed"), as do the summary of a download
and `notes` in the API's answer. Check the spelling then: the rules of that
account that name users were decided for the text alone.

With the box empty, a flow from a connected Cato user's address is traced as
that user, and any other by address only. So a sweep of the kind **Remote
users** traces every connected Cato user to the destination as themselves:
*which users cannot reach this server?*

### List only

**List only** (`list=1`) lists the networks the source filters keep without
tracing anything: each network's source, provider, site, device, kind, VLAN,
CIDR, name and whether it is in the VPN, sorted by site, VLAN and network.
For example, every Meraki VLAN whose name contains *data*
(`list=1&providers=meraki&kinds=vlan&name=data`). A Destination still leaves
out its own network; the typed Source, the `to_*` filters, the Traffic and
the 20,000 limit do not apply. Its downloads have the columns Source,
Provider, Site, Network, Kind, VLAN, CIDR and In VPN only: the spreadsheet
has one **Networks** tab and the CSV no summary, and both are named
`networks-<count>`.

### Reading the results

The verdicts are counted at the top, as chips: **Allowed**, **Blocked**,
**No path**, **Allowed in part** and **Check incomplete** (see [Reading a
trace](#reading-a-trace)). Click a chip to show only those networks; click it
again to show every network. **Group by site** replaces the table with one
line per site: the networks checked and how many got each verdict.

Each row of the table shows the network (site, name, VLAN, CIDR), its
verdict, **Decided at** (the device whose item decided the verdict) and
**Decided by** (that item: the rule set or table and what it found, for
example *Layer 3 firewall rules: Rule 2 (deny ...) denies it*), and the
trace's summary. An allowed network has no deciding item. **Trace** opens the
full hop-by-hop trace of that network in place, with its replies and the
Reverse button, as in Path Mode.

**Ports** is the trace's [ports end to end](#which-ports-are-allowed): the
ports of the traffic asked about that every rule set on the way lets
through, for example *allowed tcp 443 · udp 53; in part tcp 80*. With the
Traffic box empty (any traffic), it says which tcp and udp ports and whether
icmp are allowed between each pair, which makes a sweep the way to test
which ports are allowed from many networks at once; with `tcp/445` typed, it
covers that port only.

**Notes** says when the trace placed an end or a next hop by something other
than collected data, as the notes under a Path Mode trace do: an address
placed on a device only because that device was picked (*Nothing collected
says 203.0.113.77 is on Edge 01: it was placed there only because that was
picked for the source.*), a picked device that is not on the map, a user
pool traced from the VPN address of the connected user in **User name** (see
[User name](#user-name)), and each next hop of the request or the replies
that was matched to a device by its address only (*Next hop 198.51.100.2 was
matched to Core 01 by its address only: no link on the map joins them.*).
Read such a verdict as resting on that placement, and check it in the row's
**Trace**. The other notes of the trace are here too, for example that a
source's snapshot is too old to hold forwarding data; that an account has no
[user](#user-name) of the name typed is said once, above the results. A row
whose trace has no other notes has an empty cell.

A **Check incomplete** row means the trace could not decide: something the
flow depends on was not collected (the deciding item names it, for example a
rule set that a source does not collect, or everything behind a non-Meraki
VPN peer), a device on the way has no forwarding data, or the destination is
in several places (pick the subnet you mean in **Destination is at**).
Collecting the named source again, or the missing data, turns it into a
verdict; the row does not say whether the flow would pass.

### Downloads

**Download Excel** saves every network of the sweep, whatever chip is
selected, with the same filters, as a spreadsheet (`format=xlsx`). Its
first tab, **Summary**, counts the networks of each verdict (Verdict,
Networks, Share of the total) with a Total row; then come **All** and a
tab for every verdict: **Allowed**, **Blocked**, **No path**, **Allowed in
part** and **Check incomplete**, each present even when it has no rows so
the tabs are always in the same place. Every tab's columns are sized to fit
their text, with a bold header row that stays put when scrolling and a
filter on every column. **Download shown rows** saves the Summary and one
tab with only the rows on screen (the selected chip's verdict,
`verdict=blocked` and so on); the Summary still counts the whole sweep.
**CSV** saves every network as plain CSV (`format=csv`), which has no
column widths, with the same counts by verdict after the rows, under an
empty line. All have the columns: Source, Provider, Site, Network, Kind,
VLAN, CIDR, In VPN, Destination site, Destination network, Destination
CIDR, Verdict, Decided at, Decided by, Ports, Summary, Notes. With one
destination, Destination CIDR is the destination as typed and Destination
network is empty; Ports is the ports end to end, empty when the trace has
none; Notes is the row's notes one after the other, empty when it has none. A
download of [many destinations](#many-destinations) is named
`reachability-matrix-<traffic>`; one of a [typed source](#one-source)
`reachability-from-<source>-to-<destination or matrix>-<traffic>`, and a
[list](#list-only) `networks-<count>`. A sweep traced as a [user](#user-name)
adds `-as-<user>` after the traffic, with every character other than a
letter, a digit, `.`, `_` or `-` made `_` (`-as-alice_example.com`).

## Summarize addresses

The **Summarize** tab of the Network Tools page (`/network-tools/summarize`) finds the
fewest routes that cover a list of addresses, and checks each route against
the networks collected from every source. For example, the hosts of Meraki
networks that an Azure route table must reach: a handful of aggregate routes
is easier to keep than one per host, as long as no aggregate also catches a
network that lives somewhere else.

Paste the **Addresses** (IP addresses or networks, one per line or separated
by commas, semicolons or spaces; at most 5,000; an address is a /32 or /128;
repeats are counted once), and press **Summarize**:

- With nothing else set, the addresses are collapsed exactly: neighbours that
  fill a larger network are joined (`10.1.2.0/24` and `10.1.3.0/24` make
  `10.1.2.0/23`) and nothing more is added.
- **Roll up to /** widens every address to that prefix length first (`24`:
  each address becomes its /24), then collapses them. A network already
  shorter than that stays as it is. IPv4 takes 0 to 32, IPv6 0 to 128.
- **At most N routes** then merges routes until no more than N of each IP
  version are left (a route never mixes IPv4 and IPv6). Each step merges the
  two neighbouring routes, in address order, whose smallest common network
  has the longest prefix, which adds the fewest addresses; a tie goes to the
  lower pair. The merged network replaces both and swallows any other route
  inside it. The result is the same every time for the same input.

**Check overlaps against** is the [source network filters](#source-networks-and-filters)
of the Reachability sweep, which pick the collected networks each route is
checked against (default kinds as in the sweep). **Not Meraki** ticks every
provider but Meraki and every kind of network, the usual check before adding
routes to reach Meraki hosts: any overlap it finds is a network of another
source (Cato, FMC, Panorama, Appgate, AWS, Azure, GCP or an inventory device)
the route would also send traffic for.

The results start with *N routes cover M addresses (U unique)* and a box with
the routes, one per line, and a **Copy** button. The table lists each
**Route**, what it **Covers** (the inputs it covers; hover for the list),
its **Addresses** (the route's size, and the addresses the inputs hold) and
its **Overlaps**: each collected network the route shares an address with,
as *provider · site · name (CIDR)* and how it lies against the route:
**inside the route**, **equal** to it, or **contains the route** (a wider
network, such as a `10.0.0.0/8` static route). *none* means no collected
network the filters keep overlaps it.

## Sweep and summary history

The **Reachability** and **Summarize** tabs each keep your last 30 runs, like
the [trace history](#trace-history) of Path Mode.

- A sweep is kept when you select **Run** (or press Enter) and the form is
  valid; a summary when you select **Summarize**. **List networks** is not
  kept.
- Select **History** next to **Run** or **Summarize** to see your runs,
  newest first. A sweep shows its source and destination (*source networks*
  or *destination networks* when the filters pick them), its traffic and
  its user ("as user alice@example.com") when it has one; a
  summary its first three addresses, how many more, the roll-up and the
  route cap. Select one to fill the form as you left it, filters and
  **User name** included, and run it again with the data collected now.
- Running the same form again moves it to the top. Past 30, the oldest run is
  dropped. **Clear history** at the bottom of the list forgets all of that
  tab's runs.
- A summary whose form is over 64,000 characters (a very long address list)
  runs as usual but is not kept.
- As with traces, the history is yours alone, follows you to any browser, needs
  only the `topology` feature and is deleted with your user.

## Limits

- Only IPv4 addresses and networks can be typed in Path Mode.
- A trace of ICMP does not say which ICMP type. It matches a rule for a ping
  (echo request; echo reply too on Cisco switches and routers, Arista, Aruba
  and Juniper). Whether a rule for another type applies [cannot be
  decided](#rules-that-cannot-be-decided), and on ASA, FTD and FMC that holds
  for a ping's types too. AWS rules are read without their ICMP type.
- An HTML export without the path tracer (`engine=0`, or no runtime when it
  was made) cannot trace anything other than the legs it carries: a leg
  picked inside the file shows the path over the links only. A leg with a
  device at either end is never traced, in Plexus or in a file.
- A snapshot collected before this release has no routing or policy data
  for the trace: its devices are passed over with an unknown item and the
  trace says to collect the source again.
- Routes a device learns over BGP, OSPF or EIGRP are not collected, and
  policy-based routes on an FTD only in part. Inventory devices are traced
  from their latest SSH route capture (an OPNsense firewall: the capture
  its collection stores) and configuration backup only, or those of the
  date asked about. The
  monitoring poll reads the table with the device type's commands (`show
  ip route` and `show ip route vrf *` on IOS and IOS-XE, `vrf all` on
  NX-OS and EOS, `show route` on ASA, FTD, IOS-XR and Junos, `get router
  info routing-table all` on FortiOS, `show routing route` on PAN-OS,
  `show ip route` and `show ip route all-vrfs` on AOS-CX, `show ip route`
  on AOS-Switch; a type without a driver, such as HP Comware, gets the IOS
  commands) and stores
  the first 250,000 characters of a capture (the global table, then the
  VRF tables); routes past that are *not collected*.
- A reply to an address a firewall translated the source to, when that
  address is on a transit network the next device is connected to, is
  delivered at that device and never walked back through the firewall.
- Equal-cost paths are followed up to 8 a direction. The path a device picks
  for one given connection is not predicted.
- The ingress interface of a flow that arrives over a link with no address
  on the map is not known; rule sets that match on zones then match only
  in part.

## API reference

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/topology/path` | Traces a flow hop by hop. `source`, `destination`: an IP address or network (or the DNS name a cloud collector reported for a managed service), 1 to 253 characters. Optional `source_node`, `destination_node`: the map node ids of the devices that own the ends. Optional `protocol`: `tcp`, `udp`, `icmp`, `any` or empty for any traffic. Optional `port`: 0 to 65535. Optional `destination_app` (1 to 128 characters): an [application or domain](#internet-applications-and-domains) the flow is for; `destination` is then optional, and the result carries `destination_app` (`name`, `domain`, `address`, the address traced or `null` when none was found, and `categories`). One of `destination` and `destination_app` is required. Optional `as_of`: a [past date](#a-trace-as-of-a-past-date) (ISO 8601; no zone: UTC; HTTP 400 unless it is in the past), which the result carries. Optional `source_user`: the [user the flow is from](#user-and-users-group-criteria), a name or an e-mail, trimmed, at most 128 characters and no control characters (else HTTP 400; over 256 HTTP 422); rules that name users or users groups are decided for it in the request, and the result carries `source_user`; empty, a flow from the address of a user connected to Cato is traced as that user, whose name the result carries in `source_user` with `source_user_from` `connection`. Returns `applies`, `traffic`, `source`, `destination`, `verdict` (`allowed`, `blocked`, `unreachable`, `partial`, `unknown`), `summary`, `ports`, `asymmetric` (`status` `no`, `yes` or `unknown`, and `text`), `request` and `reply` (each `verdict`, `summary`, `ports` and `hops`, and, with several [equal-cost paths](#equal-cost-paths), `paths`: the others, each `label`, `verdict`, `summary` and `hops`) and `notes`. `source` and `destination` carry `access` (`mac_address`, `host_id`, `hostname`, `port_name`, `vlan`, `last_seen`, `text`) when the end is one address and the caller has the MAC tracking feature. A hop through an inventory device has `interfaces`, each with `direction` (`in` or `out`), `name`, `measured`, `utilization_pct`, `in_bps`, `out_bps`, `speed_mbps`, `in_errors_per_sec`, `out_errors_per_sec`, `in_drops_per_sec`, `out_drops_per_sec` and `polled_at`; a value that was not measured is `null`. Each hop has `node`, `edge`, `label`, `site`, `provider`, `in`, `out`, `status` and `items`, and, on a request hop through an OPNsense firewall with firewall log evidence in the window, `log_evidence` (`window_hours`, `trace_says` `allowed`, `blocked` or empty, `rules` [`number`, `description`, `rule_key`, `logs_packets`, `passes`, `blocks`, `last_seen`], `flow` {`matched`, `passes`, `blocks`, `last_seen`, `rules`} or `null` when an end is no address or network, `contradiction`: a sentence when the log disagrees with the trace, else empty); each item `stage`, `status`, `where`, `text`, `rule` and, on the item that states a rule set's decision, `ports`. A `ports` value is `{"allowed": {"tcp": "80, 443", "icmp": "any"}, "partial": {"tcp": "8000-8080"}, "unknown": {}, "text": "allowed tcp 80, 443 · icmp; in part tcp 8000-8080"}`, with only the protocols asked about and only those that have ports in each list, or `null` for a direction that was not traced and for a trace that does not apply. A bad parameter returns HTTP 400 |
| `GET` | `/api/topology/path/apps` | Suggestions for `destination_app`. Optional `q` (up to 128 characters; case-insensitive substring, names that start with it first) and `limit` (1 to 50, default 20). Returns `items`, each `name`, `kind` (`application`, `category` or `domain`) and `source` (`Cato application catalog`, `Cato custom application` or `Named by <rule set>`) |
| `GET` | `/api/topology/path/users` | Suggestions for `source_user`: the remote access users the sources know (Cato, Appgate, Panorama, FMC, OPNsense). Optional `q` (up to 128 characters; part of the name, e-mail address or device name in any case, the domain of an address only when `q` has an `@`; names and e-mail addresses that start with it come first, connected users before the others) and `limit` (1 to 50, default 20). Returns `items`, each `name`, `email`, `device`, `connected`, `address` (the VPN address of a connected user, else empty), `last_seen`, `org_ref`, `org_name` and `provider`. A caller limited to selected inventory groups gets none |
| `GET`, `POST` | `/api/topology/saved-paths` | [Saved paths](#saved-paths). `GET` returns `saved_paths` (each with its trace, `scheduled`, `interval_seconds`, `alert_on_change`, `status` (`unknown`, `expected`, `changed`, `error`), `verdict`, `summary`, `last_run_at`, `last_changed_at`, `last_error`, `last_run_id`, `expected_run_id`) and `available` (`false` for a caller limited to selected inventory groups, who has none). `GET` takes `host_id` to keep the paths whose newest run over today's data crosses that inventory host. `POST` saves and runs one: JSON body `name` (unique), `source`, one of `destination` and `destination_app`, optional `source_node`, `destination_node`, `protocol`, `port`, `source_user` as for `/api/topology/path`, `scheduled`, `interval_seconds` (300 to 604800, default 3600), `alert_on_change`. HTTP 400 when it cannot be traced, 409 for a name in use. Writes need `topology.write` |
| `PUT`, `DELETE` | `/api/topology/saved-paths/{id}` | Change `name`, `scheduled`, `interval_seconds` and `alert_on_change`, or delete it with its runs |
| `POST` | `/api/topology/saved-paths/{id}/run` | Run it now. Optional JSON body `as_of`: a past time (ISO 8601), stored as a run that changes no state. Returns `run_id` and `saved_path` |
| `POST` | `/api/topology/saved-paths/{id}/accept` | Make the newest run the expected one and resolve the alert |
| `GET` | `/api/topology/saved-paths/{id}/runs`, `.../runs/{run_id}` | The newest 200 runs (`started_at`, `last_seen_at`, `run_count`, `as_of`, `verdict`, `summary`, `changed`), and one run with its `result` as `/api/topology/path` gave it |
| `GET` | `/api/topology/saved-paths/{id}/compare?before=&after=` | Two runs (their ids) compared: `comparison` with `changed`, the verdicts and summaries, and per direction the hops side by side (`rows`: `change`, `before`, `after`, `items`) |
| `GET` | `/api/topology/history/{kind}` | The caller's last runs of a tool, newest first: `kind` is `path` ([trace history](#trace-history)), `reachability` ([sweep history](#sweep-and-summary-history)) or `summarize`. Returns `entries` (each `id`, `data`: the inputs as the page sent them, and `used_at` UTC `YYYY-MM-DD HH:MM:SS`) and `limit` (30). An unknown `kind` returns HTTP 422. Needs `topology` |
| `POST` | `/api/topology/history/{kind}` | Records a run at the top of the caller's history of `kind`. JSON body: `data` (a non-empty object of at most 64,000 characters as JSON) and optional `key` (up to 2,000 characters) naming what makes two runs the same; without it `data` itself is the key. A run with the same key replaces the older entry; past 30 the oldest is dropped. Returns the entry. A bad body returns HTTP 422. Needs `topology` (not `topology.write`) |
| `DELETE` | `/api/topology/history/{kind}/{entry_id}` | Forgets one of the caller's runs; HTTP 404 when the caller has no such entry of that `kind` |
| `DELETE` | `/api/topology/history/{kind}` | Forgets all of the caller's runs of `kind`. Returns `removed` |
| `POST` | `/api/topology/summarize` | [Summarize addresses](#summarize-addresses). JSON body: `addresses` (required, up to 200,000 characters: IP addresses and networks split on newlines, commas, semicolons and spaces; at most 5,000 entries), `prefix` (optional roll-up prefix length; IPv4 0 to 32, IPv6 0 to 128), `max_routes` (optional, at least 1, per IP version) and the source filters of the reachability sweep as strings (`sources`, `providers`, `kinds`, `vlans`, `name`, `exclude`, `sites`, `within`, `overlaps`, `in_vpn`), which pick the collected networks each route is checked against. Returns `generated_at`, `input_count`, `unique_count`, `prefix`, `max_routes`, `filters` (the effective filters), `route_count`, `routes` (each with `cidr`, `version`, `prefixlen`, `addresses`, `inputs` (the distinct inputs it covers, sorted), `input_count`, `input_addresses` (the addresses the inputs hold) and `overlaps`: the collected networks it overlaps, with the network fields of a [listed](#list-only) row and `relation` `equal`, `inside`, `contains` or `overlaps`), `text` (the routes, one per line) and `uncovered` (always empty: every input is covered). A bad address, prefix, `max_routes` or filter, or more than 5,000 entries, returns HTTP 400 |
| `GET` | `/api/topology/reachability` | The [reachability sweep](#reachability-sweep): traces one flow to `destination` (an IP address or network, optional) from every source network the filters keep. Optional `destination_node` (map node id of the device that owns the destination) or `destination_org_ref` + `destination_node_id` (the source and snapshot node of a picked subnet; `-4` and the host id for an inventory device); `protocol` and `port` as for `/api/topology/path`; filters `sources`, `providers`, `kinds`, `vlans`, `name`, `exclude`, `sites`, `within`, `overlaps`, `in_vpn`; `format` `json` (default), `csv` or `xlsx`, with optional `verdict` for a download of one verdict's rows. Optional `source_user`: the [user](#user-name) every request of the sweep is traced as, as for `/api/topology/path`: a name or an e-mail, trimmed, at most 128 characters and no control characters (else HTTP 400; over 256 HTTP 422); rules that name users or users groups are decided for it in the requests, the JSON carries `source_user` and a download's name has `-as-<user>` after the traffic; empty, each request from a connected Cato user's address is traced as that user. With `destination` empty the sweep is a [matrix](#many-destinations): the destination filters `to_sources`, `to_providers`, `to_kinds`, `to_vlans`, `to_name`, `to_exclude`, `to_sites`, `to_within`, `to_overlaps`, `to_in_vpn` pick the destination networks and every source network is traced to every destination network; `to_*` with a `destination`, or `destination_node` / `destination_org_ref` / `destination_node_id` without one, returns HTTP 400. Optional `source` (an IP address or network, up to 64 characters) traces [one source](#one-source) in place of the filtered source networks, to `destination` or to every `to_*` destination network it does not overlap, with optional `source_node` or `source_org_ref` + `source_node_id` for its owner; `source` with any source filter, `source_node` / `source_org_ref` / `source_node_id` without `source`, or a `source` that is not an IP address or network returns HTTP 400. Optional `list=1` [lists](#list-only) the networks the source filters keep without tracing them: `source`, its owner, the `to_*` filters, `protocol`, `port`, `source_user`, `verdict` and the limit are ignored; JSON returns `mode` `list`, `destination` and `source` `null`, `traffic` `""`, `to_filters` `null`, `source_count` and `candidates` the networks listed, `destination_count` 0, `counts` all 0 and `rows` with the network fields only (`org_ref` to `in_vpn` below); CSV and xlsx have the columns Source to In VPN, the xlsx one **Networks** tab, the CSV no summary, named `networks-<count>`. JSON returns `mode` (`one`, `matrix` or `list`), `source` (`address`, `node`, `label`, `site` of a typed source; `null` otherwise), `destination` (`address`, `node`, `label`, `site`; `null` in a matrix), `traffic`, `source_user` (only when one was asked about), `generated_at`, `filters` (the effective filters, with the default kinds), `to_filters` (the effective destination filters, `null` with one destination), `source_count`, `destination_count` (1 with one destination), `candidates` (the traces run), `limit`, `counts` (per verdict), `notes` (what the traces say of the [user](#user-name) asked about; not in a list) and `rows`, each with `org_ref`, `org_name`, `provider`, `site_id`, `site_name`, `node_id`, `source_node`, `node_label`, `kind`, `vlan`, `cidr`, `name`, `in_vpn`, `dst_cidr`, `dst_name`, `dst_site_name`, `dst_org_ref`, `dst_org_name`, `dst_provider`, `dst_node_id`, `dst_node_label`, `dst_kind`, `dst_vlan`, `dst_in_vpn`, `destination_node`, `verdict`, `summary`, `traffic`, `decided_at`, `decided_by` and `ports`, sorted by site, then VLAN, then network, then the same for the destination. With one destination, `dst_cidr` is `destination` and `dst_node_label` / `dst_site_name` come from the trace's destination end; the other `dst_*` are empty. The row of a typed source has `cidr` the source as typed, `site_name`, `source_node` and `node_label` from the trace's source end, `org_ref`, `vlan` and `in_vpn` `null` and the other source fields empty; `source_count` is 1. CSV and xlsx are attachments with the columns listed in [Downloads](#downloads). A bad parameter returns HTTP 400; more than 20,000 traces (matching networks, or source→destination pairs in a matrix) returns HTTP 400 with `count` and `limit` |
| `POST` | `/api/topology/inventory/collect` | [Collects](#inventory-devices-and-configuration-backups) the route table, the running configuration and the VLAN, port, CDP/LLDP neighbor and MAC address tables of inventory devices over SSH; needs `topology.write`. Optional JSON body: `group_id` (one inventory group's direct hosts; default every host), `host_ids` (explicit hosts, over `group_id`), `credential_id` (a credential the caller may use; default the Plexus service credential). ICMP-only hosts are left out. Returns HTTP 202 `{"job_id", "status": "running"}`; poll `GET /api/sources/builds/{job_id}`, whose `progress` is `phase` (`starting`, `collecting`, `saving`), `hosts_done`, `hosts_total`, `host`, and whose `result` is `hosts`, `collected` (hosts anything was read from), `routes`, `configs`, `vlans`, `interfaces`, `neighbors`, `macs` (each the number of hosts that part was read from), `skipped`, `errors` (each `host_id`, `hostname`, `ip_address`, `message`), `warning_count` and `duration_seconds`, with `status` `completed`, `partial` (some hosts failed) or `failed` (every host). An unknown host id, no collectable host in scope or no credential returns HTTP 400, an unknown group 404, a collection already running 409. The last run is the `inventory` entry of `GET /api/topology/sources` (with `service_credential`, whether Settings names a service credential, and `service_credential_id`, which one) |
| `GET` | `/api/topology/export.html` | The self-contained HTML map. Optional `group_id`, `download=1`, `path` (the Path Mode state: JSON with `traffic`, `picks` and optional `source_user`, whose legs are traced and embedded, the first pick to the second as that user; the embedded block carries `source_user`, `""` for none) and `engine` (default on; `engine=0` leaves out the path tracer) |
