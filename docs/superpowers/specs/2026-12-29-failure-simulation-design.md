# Failure simulation: what breaks when something is lost

Status: partly built. `GET /api/topology/path/failure` simulates one flow
(`netcontrol/integrations/pathtrace/failure.py`): static, equal-cost, OSPF
and BGP routes, and the takeovers inside a site (port channels, spanning
tree, HSRP and VRRP, stacks, firewall pairs; see "As built: takeovers inside
a site"). A site or a circuit can be failed as a whole, and
`GET /api/topology/failure/impact` lists what a failure affects (see "As
built: what a failure affects"), and `/api/topology/failure/single-points`
lists the single points of failure from a background run (see "As built:
single points of failure"). Tunnels, the other batches (saved paths and
sweeps against chosen failure sets, resume, pinned data, the download), the
scope rules for one flow and the rest of the screen are not built (see "As
built: the screen"). Collected: the live
routing state of "What more is collected" (`netcontrol/routing_state.py`,
table `routing_state_captures`, user guide: `docs/path-trace.md` "Routing
state for backup paths", which lists what each platform is read for). The
decisions below were made by
the assistant from the path trace as it stands
(`netcontrol/integrations/pathtrace/`, `docs/path-trace.md`). They have not
been reviewed by the owner. "Today" marks what the code does now; everything
else is proposed.

## Why

An operator wants to know, before a maintenance window or a resilience
review: if this device, link, interface, site or circuit goes away, which
traffic still gets through, over what, and which does not?

Path trace answers "how does this flow travel now". It reads the routes each
device **uses** now. A backup route is usually not in that table: a floating
static route is not installed, a second OSPF path is in the link-state
database and not in the route table, a second BGP path is in the BGP table
only. So taking a link out of the map and tracing again is not enough: the
trace would find no route and say *no path* where the network would fail
over, or, worse, follow a stale route across a hole.

This design says how the next path is worked out per mechanism, and when the
answer is *unknown*.

## The one rule

**A flow is reported as surviving only when Plexus can show the path: every
hop, and for every hop the collected fact and the stated rule that put the
flow there.** Everything else is *lost* or *unknown*. There is no "probably
fails over".

Three consequences hold everywhere below:

1. **Reproduce the present first.** Before a model (the OSPF graph, the BGP
   table, a gateway pair) is used to work out the next path on a device, it
   must give, with nothing failed, the same next hop the device's captured
   route table shows for that destination. When it does not, the model is
   wrong or older than the capture, and the result at that hop is *unknown*:
   "The collected OSPF data does not explain the route Core 01 uses now."
2. **Follow every outcome that cannot be decided.** When a failure leaves a
   choice Plexus cannot decide (a tracked route that may or may not be
   withdrawn, a gateway pair that may or may not switch), each outcome is
   traced. The flow survives only when every outcome survives, is lost only
   when every outcome is lost, and is *unknown* otherwise. Outcomes share the
   trace's limit of 8 paths a direction (`MAX_PATHS`); more than that is
   *unknown*.
3. **What is not collected is never assumed.** A protocol with no collected
   data, a device with no route capture, a neighbor that is not on the map:
   the simulation stops there with *unknown* and names what to collect.

The answer is the steady state after the network has settled. How long
failover takes, what is dropped meanwhile, and whether connections that
already exist survive are not predicted; every result says so once.
Whether the remaining path has the capacity is not judged either (see
"Not in this design").

## What can be failed

A failure set is one or more of these, failed together:

| Pick | What is removed |
|---|---|
| Device | The node: its interfaces, the links on them, its routes, its routing sessions, the virtual addresses it holds. A stack member is the set of that member's ports, not the whole stack. |
| Link | One link of the map: the port at each end goes down. |
| Interface | One interface of one device. A physical port takes its link with it; a VLAN interface, subinterface, tunnel or loopback takes only itself. |
| Site | Every device placed at the site, and every circuit termination at it. |
| Circuit | The interface each termination of the circuit names (`circuit_terminations`: `host_id` and `interface_name`, or the interface its cable leads to). |

Rules for the pick itself:

- **A pick that maps to nothing is refused, not simulated.** A circuit whose
  terminations name no device interface, or a site with no devices placed,
  answers "Nothing on the map is tied to circuit CKT-1001: give a termination
  a device and an interface" (400). It never answers "nothing is affected".
- **The far end of a link.** A link the map knows from both neighbors (CDP or
  LLDP, or a point-to-point subnet shared by exactly two interfaces) goes
  down at both ends. When the two ends are joined by something Plexus does
  not see (a provider circuit, a media converter, a subnet with a third
  party on it), the far end may stay up: both outcomes are followed
  (rule 2).
- **Several at once.** Up to 4 elements in one failure set. A site or a
  circuit counts as one.

## The result

For each flow checked, in each direction, one of:

| Result | Means |
|---|---|
| **Not affected** | No path the trace follows now crosses a failed element, and nothing on those paths depends on one (see below). The present trace stands. |
| **Survives** | The present path is cut and another is shown, hop by hop, with the trace's verdict *allowed* for it. |
| **Survives in part** | Several equal-cost paths remain or were in use and not all of them work, or the new path allows only part of the traffic asked about. |
| **Blocked on the new path** | Another path is shown, and a rule on it blocks the flow. The network fails over; the traffic still does not pass. |
| **Lost** | The collected data shows the flow has nowhere to go: the step it took is gone and nothing collected replaces it. Shown with the hop where it ends. |
| **Unknown** | Plexus cannot show a path and cannot show there is none. Names the hop, the reason and what to collect. |

A flow's result is the worse of its two directions, as a trace's is.

**Not affected** is a claim too and has its own proof. A flow is not affected
only when all of these hold; otherwise it is simulated like any other:

- no followed path, request or replies, passes a failed device, link or
  interface (every equal-cost path counts, as the trace follows them all)
- no route used on the way was learned from a failed device. A BGP route
  can come from a route reflector the traffic never passes. Where the BGP
  table of a hop is not collected and a failed device runs BGP (or has no
  configuration collected), the flow is *unknown*
- no tunnel on the way is carried over a failed element (see "Tunnels")
- no device on the way is a member of a gateway group or a firewall pair
  that loses an interface or a link of its own: tracking or interface
  monitoring can move the flow though its own ports are whole

This is sound because, those cases apart, a failure only removes choices: a
route a device prefers now, whose own path is whole, is still preferred
after other paths are gone.

## How a failure is applied

Today the tracer walks `forwarding` blocks (interfaces, routes, rule sets,
NAT) over the map's links. The simulation changes no engine rule. It builds
changed inputs and traces again:

1. Remove the failed nodes and links from the graph; set `enabled` false on
   the failed interfaces and on the routes out of them (the route lookup
   already skips a route that is not enabled).
2. On each device that **can see** the failure (it has a failed interface,
   or the far end of a failed link), drop the connected route of that
   interface and every route whose next hop was reachable only through it.
3. For the two destinations of the flow (the request's and the replies'),
   work out per device which route replaces a dropped one, with the rules of
   the next sections, and write it into that device's routes with a `source`
   that names the rule ("OSPF, recomputed", "static, distance 250, from the
   configuration").
4. Trace. The hop shows the replaced route and its rule; the summary lists
   every rule the path rests on.

A device that **cannot see** the failure keeps its routes. That is how a
real network black-holes traffic, and the simulation shows it: the flow
arrives at the hop before the hole and ends there as *lost*.

When a more specific route is shown to be gone and a wider one (often the
default route) covers the destination, the lookup falls to it, as on the
device. The trace follows it like any route and may end in *lost*: "With
192.0.2.0/25 gone, Edge 01 sends 192.0.2.10 by its default route to the
Internet."

## Rules per mechanism

Each rule says what is needed, how the next path is worked out, when the
answer is *unknown*, and gives one example. Names and addresses are invented.

### Static routes

**Needs:** the configuration backup (today: `StaticRoute` holds prefix, next
hop, interface, VRF, distance, FortiOS priority). New: the `track` and BFD
options of a route, and the tracked objects.

**Rule:**

1. A static route is withdrawn only when its device can see the failure: its
   outgoing interface is down, or its next hop was on a connected network
   that is down.
2. When it is withdrawn, the candidates are the other static routes for the
   same prefix in the configuration, including those not in the route table
   now. The lowest distance (then lowest FortiOS priority) whose next hop is
   on a connected network that is still up wins. Equal ones are equal-cost
   paths.
3. A route whose next hop fails where the device cannot see it (the next hop
   is behind a switch, or the failure is further on) stays. The flow is
   *lost* at the hole, even if a floating route is configured.
4. A route with `track` or BFD may be withdrawn by a remote failure. Plexus
   does not decide a tracked object: both outcomes are followed (rule 2 of
   "The one rule").

**Unknown when:** no configuration backup (floating routes cannot be read);
a candidate's next hop resolves through another route that is itself
unknown; rule 4 with outcomes that disagree.

**Example.** Branch 01 has `ip route 0.0.0.0 0.0.0.0 198.51.100.1` and
`ip route 0.0.0.0 0.0.0.0 203.0.113.1 250`. The route table holds only the
first. Fail the interface to 198.51.100.1: the first route is withdrawn
(rule 1), the second is read from the configuration and its next hop is on
an interface that is up (rule 2). *Survives*: "Branch 01: static route
0.0.0.0/0 via 203.0.113.1, distance 250, read from the configuration; not in
use now." Fail instead the provider router 198.51.100.1 where it sits behind
a switch: Branch 01's interface stays up, the first route stays (rule 3),
*lost* at Branch 01: "Branch 01 keeps its route to 198.51.100.1, which no
longer answers. A route with distance 250 is configured but is not taken:
nothing tells Branch 01 the next hop is gone."

### OSPF

**Needs (new):** the link-state database of each area, from at least one
router in it, per process and VRF; each router's OSPF interfaces with their
cost and area; the neighbors. See "What more is collected".

**Rule:**

1. Build the area's graph from the router and network entries of the
   database. Check it against the present (rule 1 of "The one rule") on every
   hop the flow passes.
2. Remove the failed routers and adjacencies. Run shortest-path once,
   backwards from the routers that advertise the destination, which gives
   every router's next hop towards it. Equal costs are equal-cost paths.
3. Between areas, use the summary entries of the area border routers that
   are still reachable; for outside routes, the external entries, type 1
   before type 2, by the usual comparison.
4. The OSPF route found competes with the device's other routes as it would
   on the device: longest prefix, then distance.

**Unknown when:** no database for an area the flow passes; the present is
not reproduced; the destination is covered only by a summary or an
aggregate, and the failure removes some of what it summarizes (the summary
may stay and lead into a hole); a border router's summarization or filter
configuration is not collected; a virtual link or a sham link is in use;
the route is redistributed from another protocol whose own source fails;
the database was cut off at the storage limit.

**Example.** Dist 01 reaches 192.0.2.0/24 through Core 01 (cost 20). The
database also holds Dist 01 to Core 02 (cost 10) and Core 02 to the router
that advertises the prefix (cost 20). With nothing failed, shortest-path
gives Core 01 at cost 20, as the capture shows, so the model holds. Fail
the link Dist 01 to Core 01: shortest-path gives Core 02 at cost 30.
*Survives*: "Dist 01: OSPF route to 192.0.2.0/24 via Core 02 (cost 30),
recomputed from the area 0 database read from Core 02 on 2026-12-28 09:10."
Had the database not been collected: *unknown*, "Dist 01 learned this route
by OSPF and its other paths are not collected. Collect the routing state of
a router in area 0."

### BGP

**Needs (new):** each router's BGP table with every path, not only the best
(kept for the prefixes that matter, see "Staying fast"); its sessions (peer,
state, update source); from the configuration, the settings that change the
choice (multipath, how MED is compared, next-hop-self, reflector clients)
and whether a policy is applied to each neighbor in each direction.

**Rule:**

1. Reproduce the present: the best path chosen from the collected paths, by
   the standard order (weight, local preference, locally originated, AS path
   length, origin, MED, external over internal, IGP cost to the next hop),
   must be the one the device uses.
2. Remove every path learned from a session that is lost: the peer is a
   failed device, a directly connected session's interface is down, or the
   peer's address is no longer reachable by the rules for the routes
   underneath. Remove every path whose next hop is no longer reachable.
3. Choose again among the paths left, by the same order.
4. A router whose best path changed withdraws the old one from its peers
   and advertises the new one. One round at a time, take the old path out of
   its peers' tables and add the new one where the usual rules send
   it (a path from outside to every peer; a path from inside only to outside
   peers and reflector clients), and choose again there. Stop when nothing
   changes; more than 8 rounds is *unknown*.
5. Past the edge of the collected network (a provider), the trace ends where
   it ends today. A path that leaves to a provider is shown as far as the
   edge and says so.

**Unknown when:** no BGP table for a hop whose BGP route is cut; the present
is not reproduced; the choice comes down to a step Plexus does not hold
(router id, oldest path, cluster length); an outbound or inbound policy is
applied on a session that step 4 needs and Plexus has not read it;
conditional advertisement, aggregates, confederations or add-path are
configured; inbound traffic from a provider needs our prefix advertised to
the surviving provider and the advertised routes are not collected.

**Example.** Edge 01 and Edge 02 each have a provider. Edge 01 prefers its
own provider's path to 0.0.0.0/0 (local preference 200). Edge 02 holds its
own provider's path (local preference 100) and uses Edge 01's. Fail Edge
01's provider link: Edge 01 has no path left (step 2) and withdraws the one it sent to Edge 02 (step 4). Edge
02 chooses its own provider's path (step 3) and, as a path from outside,
advertises it to Edge 01 (step 4; no policy is applied on that session).
Edge 01 takes it. *Survives*: "Edge 01: BGP route 0.0.0.0/0 via Edge 02,
which now prefers its path from 203.0.113.1 (AS 64500). Shown as far as the
provider." With a policy on the session between them that Plexus has not
read: *unknown*, "Whether Edge 02 sends this path to Edge 01 depends on
route-map TO-EDGE, which is not read."

### Equal-cost paths

**Needs:** nothing new. Today the trace follows every equal-cost route, up
to 8 a direction.

**Rule:** when a failed element is on some of the equal paths and the device
can see it, those routes are withdrawn and the rest carry the flow. When
the device cannot see it, the dead route stays and takes its share of the
connections.

**Unknown when:** more than 8 paths (as today: *Check incomplete*).

**Example.** Core 01 has two OSPF routes to 192.0.2.0/24, via Dist 01 and
Dist 02. Fail Dist 02. Core 01 sees its neighbor go: one route remains.
*Survives*, with the note "1 of 2 equal-cost paths remains." Had the two
been static routes to next hops behind a switch: *survives in part*, "Core
01 still shares this traffic with 198.51.100.6, which no longer answers:
the connections it sends that way are lost."

### HSRP and VRRP

GLBP, VARP and an AOS-CX active gateway follow the same rule.

**Needs:** the configuration backup (today: each group's virtual address per
interface; both members of a pair hold it, and the trace takes the member
linked to the sender). New: each group's state now (active or standby),
priority, preempt and tracking.

**Rule:**

1. The members of a group are the devices that hold the same virtual address
   in the same group on the same VLAN.
2. When the active member, or its interface in that VLAN, is failed, the
   next hop moves to a surviving member whose interface is up and which the
   sender still reaches at layer 2 (see "Spanning tree"). With two members
   the survivor is certain, whatever the priorities. With more, the highest
   collected priority is taken; priorities not collected means every
   survivor is followed (rule 2 of "The one rule").
3. When something else on the active member fails (an uplink) and the group
   tracks it, the member may give up the address: both outcomes are
   followed, unless priority, decrement and the other member's preempt are
   collected and decide it.
4. The trace goes on from the new member with its own routes and rules.
   Having the address is not enough: the member must show a path onward.
5. Losing the standby member changes no path. The result is *not affected*
   with the note "No second gateway is left for VLAN 20."
6. A flow that starts in a subnet whose gateway is failed starts at the
   surviving member, by the same rule.

**Unknown when:** the surviving member has no route capture or
configuration; the layer 2 path to it cannot be shown; rule 3 with outcomes
that disagree.

**Example.** Dist 01 and Dist 02 hold 192.0.2.1 in HSRP group 20. Fail Dist
01. Dist 02 is the only member left, its VLAN 20 interface is up, and
Access 01 has a trunk to Dist 02 that carries VLAN 20. The flow from
192.0.2.50 now starts at Dist 02, whose route to the destination is traced.
*Survives*: "Gateway 192.0.2.1 moves to Dist 02 (HSRP group 20, the only
member left)." Fail instead only Dist 01's uplink, with no tracking
collected: both outcomes are traced. Dist 01 keeps the address and has
another route out, and Dist 02 would also carry it: *survives*, "Shown for
both cases: 192.0.2.1 stays on Dist 01, or moves to Dist 02." Had Dist 01
no other route out: *unknown*, "Lost if 192.0.2.1 stays on Dist 01; whether
it moves to Dist 02 depends on tracking, which is not collected."

### Port channels

**Needs (new):** which physical ports are members of which port channel, and
each member's state now; from the configuration, the minimum number of
links. Today the trace model holds no membership.

**Rule:**

1. A failed member port, with at least one other member up now and the
   minimum number of links still met, leaves the port channel up. No path
   changes. The result is *not affected* with the note "Po1 keeps 1 of 2
   links."
2. When no member is left, or fewer than the minimum, the port channel is
   down and is treated as a failed interface.
3. A port channel whose members are on two chassis (a stack, or a
   multi-chassis pair) is judged by the members that remain when one chassis
   is failed, by rule 1.

**Unknown when:** the failed port's membership is not collected (it may or
may not carry the port channel); the minimum is not readable; a
multi-chassis pair's peer link or keepalive is the failed element (what such
a pair then shuts is vendor-specific and not modelled).

**Example.** Core 01 Po1 has members Te1/1 and Te1/2 to Dist 01, both up,
no minimum configured. Fail the link on Te1/1: *not affected*, "Po1 keeps 1
of 2 links (Te1/2)." With `port-channel min-links 2` in the configuration:
Po1 goes down (rule 2) and the flow is simulated as for a failed Po1.

### Spanning tree

Layer 2 decides whether two routed interfaces in one VLAN can still reach
each other. The question the simulation asks is connectivity, not which
tree forms.

**Needs:** the links of the map; each port's VLANs (access VLAN, a trunk's
allowed VLANs, already read from the devices); the spanning tree state and
role of each port per VLAN (the `stp_port_states` table). New: the port
states spanning tree cannot recover from by itself (err-disabled, root,
loop or type inconsistent) and whether spanning tree runs on the VLAN.

**Rule:**

1. For a VLAN, take the switches and the links whose both ports carry it and
   are up. A port spanning tree blocks now counts: it is the backup.
2. Remove the failed elements. Two interfaces in the VLAN still reach each
   other when a chain of such links joins them, every switch on it is
   collected, runs spanning tree for the VLAN, and no port on it is in a
   state from the "Needs" list. Spanning tree opens a blocked port when the
   tree breaks; that is the rule the result rests on.
3. The chain found is shown, link by link, marked "one path that remains;
   the tree spanning tree settles on is not predicted". When bridge
   priorities and port costs are collected for every switch of the VLAN, the
   new tree is computed and shown instead.

**Unknown when:** a link on the only chain leads through a switch that is
not collected; spanning tree state for the VLAN is not collected on a
switch of the chain; spanning tree is off on one, or a port filters its
messages; the VLAN is carried by something other than trunks (a private
VLAN, a tunnel).

**Lost when:** no chain of links carrying the VLAN is left among switches
that are all collected.

**Example.** Access 01 has trunks to Dist 01 (forwarding) and Dist 02
(blocked, role alternate); both carry VLAN 20. Fail the link to Dist 01.
The trunk to Dist 02 carries VLAN 20, is up, and is blocked by spanning
tree only. *Survives*: "VLAN 20: Access 01 Gi1/0/48 to Dist 02 Gi1/0/1,
blocked now (alternate); spanning tree opens it." Had that trunk not
allowed VLAN 20: *lost*, "No link that carries VLAN 20 joins Access 01 to
its gateway."

### Firewall pairs

**Needs (new):** for each pair, the two units, which is active now, whether
the standby is ready, whether the configuration is in sync, which
interfaces the pair monitors, and the links of the standby unit's own
ports. Today the trace counts a flow as arrived on the other member of a
pair; it holds none of the rest.

**Rule:**

1. When the active unit is failed, the standby takes over the pair's
   addresses and rules, when all of these are collected and true now: the
   standby is ready, the configuration is in sync, and each of the standby's
   own ports the flow needs is up and still reaches the same neighbors after
   the failure (by the layer 2 rule).
2. The path is then traced through the pair with the active unit's rules and
   NAT, and says "rules taken from Fw 01A; Fw 01B reported in sync on
   2026-12-28 09:10".
3. When one monitored interface of the active unit is failed, the pair may
   or may not switch: both outcomes are followed, unless the monitoring
   settings are collected and decide it.
4. Losing the standby changes no path: *not affected*, with "No second
   firewall is left for Fw 01."
5. Units that are both active (a cluster, an active/active pair) are not
   modelled as one device.

**Unknown when:** the pair's state is not collected; the standby is not
ready or not in sync; the standby's own links are not on the map (common:
a pair managed through one address shows one node); rule 5; rule 3 with
outcomes that disagree.

**Example.** Fw 01A (active) and Fw 01B (standby, ready, in sync) each have
an inside port to Core 01 and an outside port to Edge 01. Fail Fw 01A. Fw
01B's ports are up and its links are on the map. *Survives*: "Fw 01B takes
over 198.51.100.10 and the rules of Fw 01A." Had the map held only the
links of Fw 01A: *unknown*, "Fw 01B would take over, but its own
connections are not collected: add Fw 01B to the inventory and collect its
neighbors."

### Tunnels and vendor overlays

Not named in the task, but a failure reaches them through what carries them.

**Rule:** a tunnel (IPsec, GRE) is itself traced as a flow between its two
ends. When that flow is *lost*, the tunnel interface is failed; when it
*survives*, the tunnel stays; when it is *unknown*, so is everything over
it. One level only: a tunnel inside a tunnel is *unknown*. A route over a
vendor's own overlay (Meraki AutoVPN, Cato) is followed after an uplink is
lost only when the collected data shows the overlay connected over a
remaining uplink now; otherwise it is *unknown*. A Meraki appliance's
standby uplink takes over the default route when the active one is failed
and the standby is collected as ready.

**Unknown when:** tunnel ends are not read from the configuration (today
they are listed as not collected for inventory devices).

**Example.** Branch 01's routes to the hub go over an overlay on WAN 1; WAN
2 is collected as connected to the same overlay. Fail the circuit on WAN 1:
*survives*, "Overlay carried by WAN 2, connected at the last collection."
With nothing collected for WAN 2's overlay state: *unknown*.

### Cloud networks

A cloud route table is traced as collected. A route a cloud learned from a
failed connection (a propagated route) cannot be recomputed: the flow is
*unknown* at that route table. A route written by hand stays and may lead
into the hole: *lost*.

**Example.** A VPC route table sends 192.0.2.0/24 to a VPN gateway, as a
propagated route. Fail the on-premises router the tunnel ends on:
*unknown*, "This route was learned from the failed connection; what the
cloud would use instead is not collected."

### Site

**Rule:** a site is the sum of its devices and circuit terminations; each is
failed by its own rule. Flows that start or end at the site are listed as
"ends at the failed site" and not counted as broken paths.

**Example.** Fail Site East. Its two routers and its circuit CKT-1001 go.
A flow from Site West to Site North that passed Site East is simulated; a
flow to a server at Site East is listed under "ends at the failed site".

### Circuit

**Rule:** a circuit fails the interfaces its terminations name. The far end
follows "The far end of a link": a circuit is a link through something
Plexus does not see, so a router whose own port stays up is followed both
ways unless its port is a termination too. Failing a provider fails all its
circuits together, which shows shared fate.

**Example.** CKT-1001 terminates on Edge 01 Gi0/0/0 (A) and on a provider
network (Z). Fail it: Edge 01 Gi0/0/0 goes down, Edge 01 sees it, and its
routes are replaced by the rules above. A circuit with no device on either
termination is refused (see "What can be failed").

## What is checked

A simulation needs flows to judge. Three sources, all existing:

- **One flow**: the ends, traffic and user typed in Path Mode. The answer is
  the present path beside the path after the failure.
- **Saved paths**: every saved path (at most 200 today) against a failure
  set. These are the "services": the answer is a list of which break.
- **A sweep**: the reachability sweep's source and destination selection,
  under its filters and limits.

**Single points of failure.** For the saved paths, or a sweep selection,
each element that some present path crosses is failed alone, and the report
lists the elements whose loss gives *lost* or *unknown*, with the flows
behind each. Elements no path crosses are skipped: by the *not affected*
rule they cannot matter, apart from control-plane sources, which are added
to the list of elements to try.

## What more is collected

Everything is read over the read-only SSH session that already reads routes
and configuration (**Sources > All other devices (SSH) > Collect**, and the
monitoring poll), or from the configuration backup already stored. Each
command must be in the driver's allow list
(`netcontrol/drivers/show_commands.py`); that file already lists the
`show standby`, `show vrrp`, `show etherchannel`, `show spanning-tree`,
`show ip bgp` and `show bgp` families. The commands below are the IOS form;
each driver names its own, as `route_table_commands()` does for routes.

| Data | From | For |
|---|---|---|
| Static route `track` and BFD options, tracked objects | configuration backup (parser change, no new command) | Static routes, rule 4 |
| OSPF database: router, network, summary and external entries, per process and VRF | `show ip ospf database router` and the same for `network`, `summary`, `external`, `nssa-external` | OSPF |
| OSPF interfaces (area, cost, state) and neighbors | `show ip ospf interface brief`, `show ip ospf neighbor` | OSPF: checking the present |
| OSPF area ranges, filters, redistribution | configuration backup | OSPF: when a summary hides a loss |
| BGP table with every path, for the kept prefixes | `show bgp ipv4 unicast` (and per VRF) | BGP |
| BGP sessions: peer, state, update source | `show bgp ipv4 unicast summary`, `show bgp neighbors` | BGP, step 2 |
| BGP settings and which neighbors have a policy | configuration backup | BGP, steps 1 and 4 |
| Routes advertised to an outside peer | `show bgp ipv4 unicast neighbors <peer> advertised-routes` | BGP: inbound traffic |
| Gateway group state, priority, preempt, tracking | `show standby brief`, `show vrrp brief`; configuration backup | HSRP and VRRP |
| Port channel members and their state; minimum links | `show etherchannel summary`; configuration backup | Port channels |
| Spanning tree port states that do not recover, mode, bridge priority, port cost | `show spanning-tree detail`, `show spanning-tree inconsistentports` | Spanning tree |
| Firewall pair: units, role, ready, in sync, monitored interfaces | the vendor's HA status command or API field | Firewall pairs |
| The standby unit's own links | the standby as a device of its own, where the vendor allows a session to it | Firewall pairs |
| Tunnel ends | configuration backup | Tunnels |
| Overlay state per uplink | the vendor API already polled | Vendor overlays |

Already collected and reused as is: route captures, configuration backups,
neighbors and links, port VLANs, port state, spanning tree state and role
per VLAN, sites, circuits, terminations and cables.

Storage: one new table for routing state captures, keyed by host and kind
(`ospf`, `bgp`, `gateway`, `port_channel`, `pair`), holding the parsed
result, a hash and the capture time; an unchanged capture writes no row, as
for routes. It is parsed when collected, not when traced. Route captures
are cut at 250,000 characters today; the parsed form has its own limit and
a `truncated` flag, and a truncated capture makes what depends on it
*unknown*.

Each vendor Plexus traces today needs its own commands and parser for each
row. A platform without one for a row reports that row as not collected,
and the results that need it are *unknown* on that platform. The per-vendor
state is recorded in the user guide as each lands.

## Staying fast on a large network

Targets, to be measured in step 1 and kept as tests of size, not promises:
one flow against one failure set in under 2 seconds, and 200 saved paths
against every element on their paths in under 2 minutes, on a map of 2,000
devices.

- **Trace the present once.** The baseline of every flow is traced once per
  run and indexed by the elements its paths cross. A failure re-traces only
  the flows that cross it or depend on it; the rest are *not affected*
  without a trace.
- **Change, do not copy.** A failure is a thin layer over the tracer's
  inputs: sets of removed nodes, links and interfaces, and replaced routes
  for the devices that need them. The untouched `forwarding` blocks are
  shared, not copied.
- **Work out routes per destination, not per table.** A flow has two
  destinations. OSPF runs shortest-path once per area, backwards from the
  destination, which gives every router's next hop in one pass. BGP chooses
  again for the one covering prefix. No device's whole table is rebuilt.
  Results are cached per failure set and prefix for the run.
- **Parse when collected.** Databases and BGP tables are stored parsed. The
  per-host cache keyed by capture id that `_HOST_FORWARDING` uses today
  (5,000 entries) is the pattern.
- **Keep only the BGP prefixes that matter.** Of a BGP table, the paths kept
  are those for the default route and for prefixes that overlap a subnet in
  the subnet index or an own public range. A full internet table is never
  stored. A prefix that was not kept is *unknown* if a flow needs it.
- **Off the event loop.** Like a trace and a sweep, the work runs in a
  worker thread (`asyncio.to_thread`).
- **Batches are jobs.** A batch (saved paths or a sweep against many
  elements) is a stored job with progress, run one at a time per
  installation, with these limits: 4 elements a failure set, 2,000 failure
  sets a job, the sweep's 20,000 rows, and a time limit after which the job
  ends as *incomplete* with what it finished. Limits answer 400 when the
  request exceeds them; nothing is cut silently.

## What a user limited to some groups may see

Today such a user's map, traces and sweeps cover the hosts of its inventory
groups and the neighbors they report (`LinkScope`); it sees no vendor or
cloud collection and has no saved paths. The simulation keeps to that.

- **What it may fail:** a host of its groups, an interface of one, a link
  whose both ends it can see. A site or a circuit only when every device
  and termination of it is a host it can read; otherwise the pick answers
  404, the same as one that does not exist.
- **What the model is built from:** only data read from hosts it can read.
  An OSPF database read from a visible router also describes routers the
  user cannot see: entries for a router that is a host outside its groups
  are dropped before anything is computed, by the test `LinkScope` applies
  to neighbors.
- **Results change meaning, and say so.** A *survives* is real: the whole
  path is among devices it can read. A flow that would be *lost* on the
  full map may only be lost in its part of it, so for a limited user *lost*
  is never reported when a visible device has a neighbor, adjacency or
  session that was left out: the result is *unknown*, "The next step is not
  among the devices you can read." No hidden device is named or counted.
- **Batches and stored results:** a batch runs over the whole map, like a
  saved path, so a limited user has none: it cannot start, list or read
  one. Its single-flow simulations are not stored.
- **Features:** a single-flow simulation needs `topology`; starting or
  deleting a batch needs `topology.write`.

## Runs, restarts and several users

- **A restart partway.** A batch job stores each finished failure set as it
  completes. A job found *running* at start-up with no live claim is marked
  *interrupted*; **Run again** continues with the failure sets not yet
  stored. A single-flow simulation holds no state and is simply asked again.
- **The data a job reads is pinned.** A job records the ids of the
  snapshots, route captures, routing state captures and backups it started
  with and reads those throughout, so a collection that finishes midway
  does not mix two states. If a pinned row has been pruned on resume, the
  job ends with "The collected data changed: run it again."
- **Changing a choice.** A stored job's failure sets and flows cannot be
  edited, as a saved path's cannot: its results answer exactly that
  question. A changed choice is a new job; the old one and its results stay
  until deleted.
- **Several users.** One batch runs at a time. A second one queues and says
  who is ahead. Anyone with `topology` (and unrestricted scope) sees the
  running job and its progress and reads its results; the user who started
  it, or an administrator, cancels it; a cancelled job keeps what it
  finished and is marked so. A job whose worker dies is released when its
  claim goes stale (a `claimed_at` column, as saved paths have).
- **Several processes or checkouts.** The claim is a database row, so two
  processes on one database never run the same job. Caches are per process
  and keyed by capture ids, so they cannot serve another database's data.
- **A missing program.** Nothing new is installed: the simulation is pure
  Python over stored data and talks to no device. The HTML export does not
  include it in this design; the export's tracer is unchanged.
- **Old data.** A device collected before this lands has no routing state
  captures: its dynamic routes are *unknown* with "Collect this device
  again". A snapshot with no `forwarding` block is passed over as today.
  Results show the oldest capture they rest on.

## As built: takeovers inside a site

What the code does where this design left a choice. Each was decided by the
assistant and has not been reviewed by the owner.

- **Where a sender is attached is not collected.** The trace starts a flow
  at its gateway, not at a switch. So when a failure is inside the VLAN the
  flow starts in, every switch that carried the VLAN to the gateway has to
  reach it still. All of them do: *survives*, with the chain. None does:
  *lost*. Some do: *unknown*, since the sender may be behind one that does
  not.
- **A failure inside the starting VLAN is never *not affected*.** The tree
  spanning tree forms may change, so the result is *survives* with the
  chain shown.
- **A stack member is a pick of its own** (`member`, `<node id>|<number>`):
  the ports whose name carries that member's number. The stack stands while
  a port of another member is up now. When none is, the whole stack is
  failed. When no port of another member is collected, the result is
  *unknown*.
- **An unhealthy standby is no backup.** A gateway group member in a state
  other than Active, Standby, Listen, Master or Backup does not take the
  address over, and a firewall standby the pair reports as not ready does
  not take over: with no other member the flow is *lost*. A firewall
  standby that is ready and not in sync is *unknown*, as above.
- **A port channel that goes down takes the far ends of its members with
  it**, so the device at the other end sees its port channel go too.
- **A VLAN interface goes down with the last port that carries its VLAN**
  and is then a failed interface; while another such port is up it stays,
  and layer 2 decides whether its next hop is still reached.
- **Read from an IOS-style configuration only** (IOS, IOS-XE, NX-OS, EOS):
  a port's VLANs, its port channel and the minimum number of links. On
  another platform those are not read and the result is *unknown*.
- **A multiple spanning tree instance is not matched to its VLANs**: a
  switch that runs it is *unknown* on the chain.

## As built: what a failure affects

`GET /api/topology/failure/impact` (`netcontrol/failure_impact.py`,
`netcontrol/routes/failure_simulation.py`). Each choice was made by the
assistant and has not been reviewed by the owner.

- **A site or a circuit is one pick.** A site is every device placed at it
  that is on the map, and the interface of each circuit termination there
  that lands on a device placed elsewhere. A circuit is the interface each
  termination names on a device of the map; the interface a cable leads to
  is not followed. Either counts as one of the four picks and is listed
  once, with its parts. One tied to nothing on the map answers 400.
- **Four lists, each row with its state before and after.** Saved paths
  (the result of the simulation; one whose own end is failed is "ends at
  what was failed", not a broken path), services, sites and devices.
- **The saved paths run in the request**, not as a stored job, for at most
  60 seconds. One not reached by then, and one that asks about an
  application, a user or an IPv6 address, is listed as not checked.
- **A service is judged by its own rule.** A member on a failed or cut-off
  device, or on an interface that goes down, is down. A member in a
  redundancy group with another member up has a backup: the service is
  degraded. A member without a group, or a group with no member left, is
  down, and the row says when time down counts against an uptime target.
  A probe tied to a device that goes away is not predicted: both readings
  are tried and the service is *unknown* when they disagree.
- **A device that could no longer be reached** is one no link of the map
  joins any longer to the larger part of the devices it reached before. Two
  parts of the same size are each cut off from the other. Where Plexus
  itself stands is not on the map, so this is not "Plexus cannot poll it".
  A site's device that is not on the map is counted for the site and its
  services and is not in the device list.
- **A limited user** is answered over the map it sees. It gets no saved
  paths, only the devices, sites and services it can read, and a site or a
  circuit only when it can read every device of it (else 404). A device
  that loses every link it can see is *unknown*, never unreachable, and so
  is what depends on it. `left_out` says each of these. The single-flow
  simulation is still refused to a limited user.

## As built: single points of failure

`/api/topology/failure/single-points` (`netcontrol/single_points.py`,
`netcontrol/routes/single_points.py`, table `single_point_runs`). Each choice
was made by the assistant and has not been reviewed by the owner. It is the
first batch of step 12 and does less than that step asks: see the last item.

- **What is failed.** Every device of the map, every link that is up now
  and every circuit that names an interface of a device on the map, one at
  a time. A circuit tied to nothing is named in `left_out`, not judged.
- **A single point** cuts something off for certain: a saved path that
  works now is *lost* or *blocked on the new path*, a service goes down by
  its own rule, or a device loses every link to the larger part of the map.
  A path that survives, a service that runs on a backup and a path whose
  own end is the failed device do not count.
- **Counted apart, never as redundant.** *Undecided*: nothing is cut off
  for certain and a saved path or a service is *unknown*. *Not checked*:
  the run was cancelled or met its time limit before the candidate was
  looked at in full. `counts.redundant` holds only candidates checked in
  full with nothing cut off and nothing unknown. Saved paths the simulation
  does not take (an application, a user, IPv6) are checked against no
  failure and listed once, in `saved_paths.not_checked`.
- **Worst first:** by the services that would go down, then the saved paths
  cut, then the devices cut off. Each row carries the pick that gives the
  full detail from `/api/topology/failure/impact`.
- **Staying fast.** The map is indexed once. What a candidate cuts off is
  one walk of the map from the neighbors of what went down, by the rule of
  the impact report, with no tracer built. Each saved path is traced once
  as the network stands, and a failure is simulated for it only when it
  takes away something the path rests on: a device or link on a followed
  path, a link or port of such a device, a device that shares an address
  with one (the other member of a gateway group or pair), or any device
  when a device on the path holds a BGP route that covers an end of the
  flow. The rest are *not affected* by the proof above. Everything heavy
  runs in worker threads in small steps. A test states the time for a map
  of 1,000 devices.
- **Away from the impact report in one place.** The report builds a tracer
  per failure, which also takes down the other members of a port channel
  that falls under its minimum. The list does not, so such a link can be
  missed as a single point for the devices behind it; the saved paths over
  it are still simulated in full.
- **One run at a time, in the background.** A database row is the claim,
  so two servers on one database never run two. A second start answers 409
  and names who is running. Progress and a request to cancel travel through
  that row, every 2 seconds, so cancel works from any server. A cancelled
  run and one that meets the 10 minute limit keep what they finished.
- **A restart partway.** A run whose progress is older than 2 minutes died
  with its server and is marked *interrupted* by the next look. Nothing of
  it is kept: the check is started again and takes seconds to minutes. The
  newest list that did end stays readable meanwhile. The newest 20 runs
  are kept.
- **Who.** Reading needs `topology`, starting and cancelling
  `topology.write`; cancel is for the user who started the run or an
  administrator. A limited user has none (`available` false, 403 to
  start). Services are checked when the starter has `monitoring` and
  circuits when it has `circuits`; a reader without them gets no service
  names and no circuit rows, and is told so.
- **Not built of step 12:** saved paths and sweeps against failure sets a
  user chooses, a queue for a second run, resume of an interrupted run,
  pinned data, the 2,000 failure set limit and the spreadsheet download.

## As built: the schedule, the alerts and acceptance

`netcontrol/routes/single_point_watch.py`, `single_points_loop` in
`netcontrol/routes/single_points.py`, table `single_point_states`; user
guide: `docs/failure-simulation.md`. Each choice was made by the assistant
and has not been reviewed by the owner.

- **The schedule** is the auth setting `single_point_schedule` (off by
  default, every 24 hours, 1 to 168). The loop looks every 5 minutes; one
  server of a database starts the run per interval
  (`db.claim_scheduled_run`), so a restart does not start one early. A
  scheduled run that died with its server is started again once at the next
  look, not a second time in a row.
- **An alert is a change, not a state.** A row per element holds what the
  last run decided. Redundant before and a single point now raises one
  alert (`single_point`, a warning, subject kind `single_point`); redundant
  again resolves it. A single point seen for the first time raises nothing:
  Plexus never saw it with a backup.
- **Acceptance** needs a reason, closes the open alert with no notice and
  holds further ones back. It ends when the element is redundant again, so
  a later loss alerts.
- **Missing data.** Undecided and not checked keep the last confirmed state.
  A service already down or unknown cannot show that its dependencies have
  backups. A broken or untraced saved path can hide dependencies beyond the
  break, so the watch records no new backups for that run. A backup counts
  as back only in a run that ended by itself with all supported saved paths
  working. An element no longer listed keeps its
  state and alert, and is forgotten after 7 days. A run that did not check
  services or circuits is not judged.
- **A link that drops off the map is not told apart from one that is
  unread.** The map keeps no "was here, now down" for a neighbor link, so a
  loss seen in the run where elements went missing is held for one run and
  raised when the next run shows it again. This delays a real alert by one
  interval in that case. Telling the two apart needs the collection status
  of each device beside the link, which the check does not read yet.
- **No screen:** the list, the schedule and the acceptances are API only.

## As built: the screen

**Simulate failure** on the Topology page
(`netcontrol/static/frontend/src/pages/Topology/FailureSimulation.tsx`,
`failureSim.ts`; user guide: `docs/path-trace.md` "Simulating a failure on
the map"). Each choice was made by the assistant and has not been reviewed
by the owner. It is a part of step 14.

- **It shows the impact report**, not the one-flow simulation: devices and
  links picked on the map, a site or a circuit from a list, up to four. An
  interface or a stack member cannot be picked on the screen yet.
- **Three groups.** *Lost* holds *lost* and *blocked on the new path*;
  *changed* holds *survives* and *survives in part*; *undecided* holds
  *unknown* and every path that was not checked. A path whose own end is
  failed is listed apart. The row keeps the result's own name and summary.
- **On the map** a lost or undecided path is drawn where it runs now and a
  changed one where it would run, from `map` on each affected row of the
  report (the devices and links of the trace now and with the failure).
  The worst result wins a shared device or link.
- **The address is the result** (`?fail=`): a reload or a shared link runs
  the simulation again, and nothing is stored. Changed picks do not replace
  the result on screen until it is run again; the card says whose it is.
- **A download** is a CSV file built in the browser.
- **Not built of step 14:** the present path beside the new one hop by hop
  for one flow, interface and stack member picks, the single points of
  failure list and the per-vendor table of what is collected.

## Not in this design

- Capacity: whether the remaining path can carry the traffic.
- Time: how long failover takes, and connections already open.
- A simulation as of a past date.
- EIGRP and IS-IS: a route learned by either, when cut, is *unknown*.
- IPv6, as in Path Mode today.
- Simulation inside the HTML export, over MCP or over GraphQL.
- Changing configuration ("what if I add this route"): only removal.

## Steps

Each step ships alone. The order keeps the one rule true from the first
step: step 1 answers *unknown* wherever a later step will answer more, and
no later step turns a decided answer into a different one.

| # | Step | Done when |
|---|---|---|
| 1 | **Failure sets and the result model.** Picks (device, link, interface), the layer over the tracer's inputs, the six results, the *not affected* proof, connected routes dropped on devices that see the failure, every cut dynamic route *unknown*. An API for one flow. Size tests for the targets. | A flow whose path avoids the failure is *not affected*; one cut on a connected or static route with nothing else collected is *lost* or *unknown* as the rules say; no test can produce *survives* through a dynamic route. |
| 2 | **Static routes.** Floating routes from the configuration; `track` and BFD parsed; both outcomes followed. | The static route example gives all three of its results. |
| 3 | **Equal-cost paths.** Withdrawn and stale members; *survives in part*. | The equal-cost example, both forms. |
| 4 | **Port channels.** Collect members, state and minimum links; the rule. | A member failure is *not affected* with the note; an uncollected membership is *unknown*. |
| 5 | **Spanning tree.** The VLAN link graph, ports that do not recover, the chain shown. | The spanning tree example, both forms; an uncollected switch on the only chain is *unknown*. |
| 6 | **HSRP and VRRP.** Collect state, priority, preempt, tracking; the rule, including a flow that starts behind a failed gateway. | The gateway example, all three forms. |
| 7 | **OSPF.** Collect the database, interfaces and neighbors; the routing state table; shortest-path per destination; the check against the present. | The OSPF example; a database that does not explain the present route is *unknown*. |
| 8 | **BGP.** Collect tables for the kept prefixes, sessions and settings; choose again; the advertising rounds. | The BGP example, both forms; a full table is not stored. |
| 9 | **Firewall pairs.** Collect pair state per vendor; the standby's links; the rule. | The firewall example, both forms. |
| 10 | **Tunnels, overlays and clouds.** Tunnel ends from the configuration; a tunnel traced as a flow; overlay state per uplink; propagated cloud routes *unknown*. | The three examples of those sections. |
| 11 | **Sites and circuits.** The picks, the refusal of a pick tied to nothing, the far end followed both ways, a provider as a set of circuits. | The site and circuit examples; an untied circuit answers 400. |
| 12 | **Batches.** Saved paths and sweeps against failure sets, single points of failure, the job table, progress, cancel, resume, pinned data, limits, a spreadsheet download. | A job stopped midway resumes without repeating finished sets; a second job queues. |
| 13 | **Scope.** The limited user rules above, on the single-flow API from step 1 and every pick added since. | A limited user never gets *lost* where a hidden neighbor exists, cannot pick a site with a hidden device, and has no batches. |
| 14 | **The screen and the guide.** Failure picks on the Topology page, the present path beside the new one, the list of what breaks, each *unknown* with what to collect; the user guide, with the per-vendor table of what is collected. | Every result in this document can be reached and read on the screen. |

Step 13's rules apply from step 1 on: until it lands, the API is refused
for a limited user rather than open to one.

## Decisions taken without the owner

- The simulation traces changed inputs and changes no engine rule, so a
  simulated path is judged exactly as a real one.
- *Lost* is reported from collected data alone; for a limited user it is
  withheld in favor of *unknown*.
- Undecided choices are followed both ways rather than guessed.
- BGP tables are stored for the prefixes that matter only.
- Stale data is shown with its age and does not by itself change a result;
  a model that disagrees with the present route does.
- Batches are closed to limited users, as saved paths are.
- EIGRP, IS-IS, capacity and timing are left out.
