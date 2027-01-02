# Meraki in the Topology Map - Usage Guide

The Topology page (**Network → Topology**) can include Cisco Meraki
organizations alongside the devices Plexus discovers itself. Meraki sites,
devices, WAN uplinks and VPN tunnels appear on the same map, are covered by
the same search box, and are included in the HTML export.

- Permission: the `topology` feature to view, `topology.write` to collect or
  delete snapshots, admin to manage organizations and API keys
- API: `/api/sources/*`, `/api/topology/search/deep`, `/api/topology/export.html`

A Cato Networks account is added from the same dialog and shares the map,
search, Path Mode and export; see [cato-topology.md](cato-topology.md), as is
a Cisco FMC and the FTDs it manages (interfaces, routing, NAT, access
control, site-to-site and remote access VPN); see
[fmc-topology.md](fmc-topology.md), and a Palo Alto Panorama and the
firewalls it manages (interfaces, zones, routing, IPsec and GlobalProtect,
security and NAT rules); see [panorama-topology.md](panorama-topology.md),
and an Appgate SDP collective (its sites, Gateways, Controllers, the users
connected with the Appgate Client and the entitlements each Gateway grants
them); see [appgate-topology.md](appgate-topology.md), and an OPNsense
firewall (its interfaces, gateways, IPsec, WireGuard and OpenVPN tunnels,
firmware and security audit, and its config.xml as a configuration backup);
see [opnsense-topology.md](opnsense-topology.md).
[F5 BIG-IP](f5-big-ip.md) adds appliances, their failover peers and paths
through virtual servers to pool members.
[Cisco ACI](cisco-aci.md) adds controllers, leaves, spines, fabric links,
endpoint groups and external connections.
[Cisco Catalyst SD-WAN](cisco-sdwan.md) adds controllers, WAN edges, sites,
transport colors and directed tunnels.
AWS accounts, Azure subscriptions and
GCP projects discovered by Cloud Visibility join the map as well; see
[aws-topology.md](aws-topology.md), [azure-topology.md](azure-topology.md) and
[gcp-topology.md](gcp-topology.md).

A registered organization can also be audited by the Compliance page against
the Meraki equivalents of DHCP snooping, port security, BPDU guard and the
other hardening controls; see [meraki-compliance.md](meraki-compliance.md).

## Quick start

1. Open **Network → Topology** and click **Sources** in the toolbar. The
   dialog lists everything that feeds the map (Meraki organizations, Cato
   accounts, Cisco FMCs, Cisco ACI and Cisco Catalyst SD-WAN fabrics, Palo Alto Panoramas, Appgate SDP collectives, OPNsense
   firewalls, VMware vSphere, F5 BIG-IP appliances, AWS, Azure and GCP,
   neighbor discovery of the inventory, and **All other devices
   (SSH)**, which reads every inventory device the integrations do not
   cover: its route table and running configuration for the
   [path trace](path-trace.md#inventory-devices-and-configuration-backups)
   and its VLAN, port, CDP/LLDP neighbor and MAC tables) with its last
   collection; **Collect All** refreshes every source in one click. The
   phones, servers and cameras a switch's CDP/LLDP finds on its access ports
   stay off the map until **View → End Devices** is ticked.
2. **Preview without a key.** Click **Load Sample**, then **Meraki**. A demo
   organization is added to the map so you can see the result before
   connecting anything. Delete it from the same dialog when you are done.
3. **Add your organization.** Click **Add Source**, then **Meraki Organization**, and enter a name and
   a Meraki Dashboard API key. Leave *Organization ID* blank if the key can see
   only one organization; otherwise click **Test Key** afterwards to list the
   organization IDs the key can see, and enter the one you want.
   Adding goes on by itself to checking the credentials, the first collection
   and an offer to import the devices into the inventory; see
   [After adding a source](#after-adding-a-source).
4. **Collect.** Click **Collect Now**. Progress is shown while Plexus
   collects; when it finishes the map updates.
5. **Share.** Click **Export** in the toolbar, then **HTML map (download)** to
   download the whole map as one file, or **Open HTML map** to view it in a
   new tab.

Collection runs when you click **Collect Now**, and on a schedule (hourly by
default, see [Scheduled collection](#scheduled-collection)). The map shows the
most recent collection for each organization until you run another.

### API key

A **read-only** organization administrator key is sufficient. Plexus issues
only `GET` requests and never changes Meraki configuration. The key is stored
encrypted and is never returned by the API or shown in the UI again.

**A key the server cannot read:** the key or password of each source (Meraki, Cato,
FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense, vSphere, F5 BIG-IP) is encrypted with the install's key file,
`netcontrol.key`. A database that moved to an install with another key file
(for example from a run from source to Docker Compose, which keeps its own
key in the `plexus-db` volume) holds keys this server cannot decrypt. The
key is still stored, so the source shows it as saved, but **Collect Now**,
**Test Key** and the scheduled reads fail with `The stored API key cannot be
decrypted: it was saved with a different encryption key (netcontrol.key)
than this server has`. Enter the key again, or put the original key file
back: see [Backups](../deploy/DEPLOYMENT.md#backups).

Regional clouds are supported through the *API base URL* field
(`api.meraki.com`, `api.meraki.cn`, `api.meraki.in`, `api.meraki.ca`,
`api.gov-meraki.com`). Other hosts are rejected, and redirects are followed
only within the same Meraki domain, so the key cannot be sent elsewhere.
The base URL also passes the
[outbound address check](webhooks.md#outbound-address-check) when it is
saved and when a collection connects: a name that does not resolve from
the Plexus server is refused (list it in `APP_SSRF_ALLOW` when only a
proxy resolves it).

## On the map

Meraki data appears when the group filter is **All groups** (Meraki devices
belong to no inventory group).

- The **Tidy tree** looks like the HTML export. Each site is a box with a
  status dot (its worst device) and its name, and links are straight lines:
  CDP and LLDP alike, a thicker blue one for a stack, dashed for WAN uplinks
  and VPN tunnels. What it shows depends on the zoom: at 22% and less each
  device is a status dot and only VPN tunnels are drawn (a search or path
  highlight brings the links back); names appear above 42%, the model and
  address under them above 80%, and, with **View > Labels** on, port names
  above 105%.
- The map opens in the **Tidy tree** layout, top to bottom. Each source is
  a region of its own, framed and titled, side by side from left to right: the
  inventory, then the integrations present on the map, including F5 BIG-IP. Links between
  sources are still drawn, but they do not pull a device into another
  source's region, and they go around the sources rather than through them:
  up from each end, around the other sites' boxes and devices, to a lane
  over the tops of the regions, then across and down (a vSocket to its VPC,
  for example). Links whose stretches overlap get lanes of their own, the
  shorter one lower; click one for its details as usual. One exception: an
  inventory device whose linked neighbours in integration sites are all in
  the same site (a switch cabled only to a Meraki site's switch, and the
  unmatched neighbours hanging off it) is drawn inside that site's box; it
  stays an inventory device for the source filter, legend and details. One
  linked to two sites stays in the inventory region. Within a source each connected network is a tree growing
  down from its busiest gateway (for a hub-and-spoke VPN, the hub; for Cato,
  the backbone, then the PoPs), following cables first and VPN tunnels only
  to reach other sites. Every device gets its own spot, so nothing overlaps
  and nothing needs arranging. A device with no links (dormant, offline, or
  a sensor the API reports no neighbour for) is drawn in a small grid under
  its site's gateway, inside the site's box, after the gateway's other
  devices; only devices whose whole site has no links (and inventory
  devices in no group) are listed in a grid under the trees. An appliance's WAN uplinks (and a VPC's internet gateway) are
  drawn in a row just above it. Eight or more devices of one site with
  nothing below them (access points on a switch, remote users on a PoP) are
  drawn as a grid under their parent. A device's links to the sites hanging
  off it (a VPN hub's spokes, a VPC's peers, the Cato backbone's PoPs) are
  drawn as a comb: down from the device to a bar above the row of sites and
  a straight drop into each (beside a site's WAN uplinks, not through them).
  When the sites wrap onto several rows, a trunk down the left of the block
  carries the bar to each lower row, so no link runs through another site's
  box. The device sits in the middle of its spokes, over its own devices.
  The other layouts (physics, circular,
  hierarchical) remain in the layout menu. A node you dragged stays where
  you put it; **Reset Positions** puts every node back in the tree.
- **Large maps.** When a device's children would make one very wide row
  (hundreds of sites behind a VPN hub), they wrap onto several rows under
  it, in site name order, so the hub stays on top. The Cato PoPs are the
  exception: they stay in one row under the Cato Cloud, on one comb. With more than
  300 VPN tunnels, tunnels are not all drawn at once: click a device to see
  its tunnels, or turn on **VPN Tunnels** in the toolbar to draw them all.
  The links from the Cato Cloud to its PoPs are always drawn and are not
  counted, so the Cato backbone stays visible.
  Above roughly 600 devices the map also drops the glow behind nodes and
  links and the hover highlight, which keeps it responsive; links stay
  drawn while you pan or zoom.
  The HTML export follows the same rule: tunnels run over the site boxes
  and LAN links but under the devices, and past 300 of them only the selected site's tunnels are drawn,
  highlighted (selecting any device selects its site's tunnels;
  **Layers > All tunnels at once** draws every one).
- Each Meraki network is framed as a labelled site box. A device with
  links into other sites (a VPN hub, a VPC peered with others) sits over
  the devices of its own site, which are drawn in the middle of the sites
  hanging off it, so its box stays clear of them. A site whose devices the tree
  places in more than one spot (two networks of the site not linked to each
  other) gets a box in each spot, with the same title. Devices with no links
  do not split a site: they are drawn under its gateway, in its box (the
  unlinked customer gateways of the **AWS transit and VPN** box sit under
  its transit gateway). A box that would still enclose another site's
  devices is left out. A site title that would run into the next site's box
  (a long name over a narrow box, such as a VPC that was not collected) is
  shortened with an ellipsis; the full name is in the tooltip and the
  details panel. The HTML export follows, combs and titles included.
- You can still drag a node to pin it; right-click returns it to its place
  in the tree, and **Reset Positions** returns the whole map to the tidy
  arrangement.
- Meraki devices are green. A red border means offline, amber means alerting.
- **Path Mode** (toolbar) shows how devices or sites reach one another:
  click two or more devices on the map, or type a site name into **Add a
  site** (the site's appliance stands for it). Every pair is traced, up to
  six picks; the path is highlighted and listed hop by hop. It is the
  shortest way over the cables, uplinks and VPN tunnels that are up, with
  AutoVPN preferred over non-Meraki IPsec. The path drawn shows how the
  ends are joined, not the route each device picks. Between two subnets or
  addresses the route each device picks is traced as well; see the next
  point.
  The HTML export has the same tool under **Path**: click sites in the
  list or on the map. Between two subnets or addresses it traces the flow
  itself, offline, when it carries the path tracer (see *HTML export*).
- Path picks can also be **subnets**: choose one in **Add a subnet or IP
  address**, or type an address or network and press Enter (the most
  specific collected subnet containing it is used; if several sites have
  it, pick from the list). A subnet stands for the device that owns it -
  the site's appliance, the primary of a warm-spare pair (VLANs, single
  LAN, static routes, client VPN pools, and the local
  networks it advertises into AutoVPN that are none of these, such as
  those an MX in VPN concentrator mode is given on its Site-to-site VPN
  page), the L3 switch holding its SVI, or the non-Meraki VPN peer it
  sits behind. Two subnets
  of one device are reported as routed locally. A warning is shown when
  the tunnels on the path will not carry a subnet: it is not enabled for
  VPN at its site, or it is behind a non-Meraki peer the other site has
  no tunnel of its own to. The subnet list comes from the latest
  collection (`GET /api/sources/subnets`); IPv4 only when typing.
- **Path trace.** Between two subnets or addresses the server traces the
  flow hop by hop across every device on the map, for the request and for
  the replies. Under the leg it lists each hop in order with the policies,
  ACLs, security groups, NAT rules and routes the device applies: on a
  Meraki appliance the Layer 3, inbound and site-to-site VPN firewall
  rules, 1:1, port forwarding and 1:Many NAT, and the static and AutoVPN
  routes; on a switch its ACL and SVI routes. Layer 7 rules and group
  policies are not collected: each hop notes them, and the summary lists
  them as not checked. The **Traffic** box takes
  `tcp/443`, `udp/53`, `icmp` or nothing for any traffic. **Reverse**
  traces the same traffic opened from the other end, and an **Asymmetric
  routing** line says whether the replies take the same hops back. The map
  highlights the hops of the trace instead of the drawn path. A leg
  between a subnet and a device says which end to add as a subnet. See
  [path-trace.md](path-trace.md).
- **Reachability** (a tab of **Network Tools**, `/network-tools/reachability`)
  traces one destination and traffic from many source networks at once,
  for example which user VLANs cannot reach a file server on `tcp/445`.
  Filter the sources by kind, VLAN id, name, exclusions (voice, guest...),
  site, address range and VPN participation; the results count each
  verdict, group by site, open any row's full trace and download as CSV.
  See [path-trace.md](path-trace.md#reachability-sweep).
- VPN tunnels are purple dashed lines (dotted for non-Meraki IPsec peers),
  WAN uplinks are blue. A tunnel or uplink Meraki reports as down is red.
- **Device tabs.** Clicking a Meraki device opens its details, one tab per
  category of collected data: **Device** (summary), **Interfaces**
  (switch/appliance ports, WAN uplinks, SVIs, neighbors), **VLANs** (the
  site's VLANs plus a per-VLAN summary of the switch's ports), **MAC/ARP**
  (clients - MAC, IP, VLAN, port, SSID - seen on that device in the day
  before the collection; an appliance also lists every client of its site),
  **Routing**, **VPN**, **Firewall**, **Switching** and **Wireless**. A tab
  appears only when something was collected for it, so an access point shows
  fewer tabs than a security appliance. **Config**, **Errors** and **Audit**
  are not shown for Meraki-only devices - Plexus has no CLI configuration or
  SNMP data for them, and adding a Meraki device to the inventory does not
  change that. Client MACs and IPs are searchable from the toolbar search
  box.
- **One device, one node.** A Meraki device or LLDP/CDP neighbor that is also
  a Plexus inventory host is drawn once, as the inventory host, and gains
  the Meraki tabs (a tab both sources fill, such as **Interfaces**, shows the
  inventory data first and the Meraki data under it). This is what joins a
  Meraki site to the rest of the map.
  A Meraki device that is added to the inventory keeps its look: its icon,
  the integration colour, the red or amber border when the Dashboard reports
  it offline or alerting, its place in its site and the position it was
  pinned at. A host of a vendor with a colour of its own (a Cisco or Fortinet
  driver, for example) keeps that colour, and a role set on the host decides
  the icon. The tooltip shows what the source says of it (kind, status, site)
  with the host's type and group.
  Matching is by serial number, then IP address (including interface
  aliases), then hostname for neighbors. A neighbor that matches nothing
  stays with its own site, even when another site reports a neighbor of the
  same name ("Unknown neighbor", a phone model).
- Where Plexus and Meraki both report the same link, the Plexus-discovered
  link is shown, since it carries utilization and spanning-tree state.
- The source selector narrows the map: **All sources**, **Inventory only**,
  **All integrations**, or one integration alone (for example, **F5 BIG-IP
  only**; only the integrations on the map are offered). A single
  integration keeps its own devices and the links between them; a link to
  another integration (a Cato or Meraki VPN to an AWS gateway, an FTD's
  **Managed by FMC** link to an FMC in another box) is hidden with the other
  side. An inventory host matched to an integration's device counts as that
  integration.

### Status overlay

**View > Status Overlay** marks problems on the map. It reads one request,
`GET /api/topology/overlay/status`, again every 60 seconds while it is on
(and on **Refresh**); there is no faster loop.

Findings (the coloured ring and glow of a node, and of the links to it):
open configuration drift, the worst finding of the latest audit run and
open interface error events: red for critical, orange for high, amber for
medium or drift, cyan for low or info. The tooltip lists the counts.

Monitoring state, drawn as marks beside the node, each with its own shape so
it reads without colour:

| Mark | Meaning |
|---|---|
| Red disc with a cross (bottom right), red ring | The host is down and is the root cause (see [Host down and unreachable hosts](monitoring.md#host-down-and-unreachable-hosts)); an integration device its source reports down |
| Grey disc with `?` (bottom right), the node dimmed | Unreachable behind a down host; the tooltip and the details pane name the host it is behind |
| Amber disc with `!` (bottom right), amber ring | An integration device its source reports degraded |
| Pill with a count (top right) | Open monitoring alerts. The colour is the worst severity, and `!!` (critical) or `!` (warning) after the count says it without colour; an outlined pill counts acknowledged alerts whose condition is still there, when there is no unacknowledged one |
| Grey disc with pause bars (bottom left) | Alerts suppressed for every metric (**Configure > Suppressions**), or the device muted (integrations). A [maintenance window](maintenance-windows.md) open for the host's group is named in the tooltip and the details pane; it gates changes and does not mute alerts, so it has no mark |
| Red dotted link, `[DOWN]` in its label | An end of the link read down (oper down, not admin down) at its last poll |
| Wider link, `[CRITICAL]` in its label | An end of the link is a critical interface |

Clicking the down / unreachable mark opens the host's device page, whose
health header lists every reason it is flagged; for an integration device it
opens the device's view on **Monitoring > Availability & SLA >
Integrations** (state, why, history, alerts). Clicking the alert pill opens
**Monitoring > Alerts** filtered to that host (`/monitoring/alerts?host=<id>`,
acknowledged alerts included). The details pane of a node starts with the
same state, one line per fact, an **Open the device page: why it is flagged**
link (for an integration device, a link to its view) and an **Open the
alerts of this device** link; for an integration device the second link
opens its source's problems on **Monitoring > Availability & SLA >
Integrations**. The pane's title and **Status** of an inventory device open
its device page; a device only an integration knows has a link to its view
under the title. In **Link details**, each inventory end opens its device
page and each port its interface detail; so does a port on the pane's
**Interfaces** and **Errors** tabs. A link's tooltip lists its down and critical interfaces and
its open per-interface alerts (critical interface down, per-interface rules).
The legend shows each mark while the overlay is on.

Limits:

- Only inventory hosts have alerts on the map; an integration device has its
  state alert (1 while it is open) and its mute.
- A link's state is read for its ends that are inventory hosts with an SNMP
  interface table; a neighbor that is not an inventory host has none.
- A user limited to some inventory groups sees the state of their hosts and
  of the links between them only, and no integration devices (as on the map).
- A partial suppression (some metrics) does not mute the node; the details
  pane lists the metrics.

### Device details

Click a Meraki device and pick a tab. A security appliance also shows its
site's configuration on the matching tabs: VLANs and DHCP, static and derived
routes, VPN mode and peers, firewall and NAT rules, SSIDs. Switches show
ports, SVIs, routing and stack membership; all devices show LLDP/CDP
neighbors. Use the filter box to narrow long tables. Tables wider than the
panel scroll sideways (the scrollbar stays visible), the panel's left edge can
be dragged to widen it (double-click the edge to reset; the width is
remembered), and **Expand** opens the tab in a large modal. Press Escape to
return to **Expand**; the details keep the filter you entered in the modal.
For a device that is only in Meraki, the link above the tabs opens its state,
reason and history under **Monitoring > Availability & SLA > Integrations**.

### Search

The toolbar search box matches device name, IP, model, serial and site as you
type. For Meraki devices it also searches everything collected: VLAN IDs and
names, subnets, routes, VPN peers, firewall rule comments, SSIDs, port names
and neighbors. A match inside a site's configuration resolves to that site's
appliance, and the result shows where the match was found. An IP address or
a network typed here also finds the devices whose collected subnets contain
it (a VLAN, a static route, a local network advertised into AutoVPN, an SVI,
a subnet behind a non-Meraki VPN peer), the most specific first, so an
address inside a network an appliance advertises leads to that appliance
even though the address appears nowhere in the collected text.

- Click a result to jump to the device; matching rows are highlighted, and
  the tabs that contain them are marked with a yellow dot.
- Press `Enter` with several matches to highlight all of them on the map and
  dim everything else.

Search of collected detail covers Meraki data. Inventory devices are matched
by name, IP, model and group here; use **Find MAC/IP/VLAN** for their
forwarding and ARP tables.

### MAC addresses

Every collection also records the clients Meraki saw in the previous day
(MAC, IPv4 address, global IPv6 address, VLAN, port or SSID, client name,
manufacturer, and the Meraki device each was last seen on) in Plexus's MAC
tracking, next to the forwarding tables Plexus polls from inventory
switches. A client's link-local IPv6 address is not kept. One search covers
both:

- **Find MAC/IP/VLAN** on the Topology page lists matches from inventory
  switches and Meraki devices and highlights the devices on the map.
- **Network Tools > MAC / ARP Tracking** lists the same results in a table;
  Meraki clients are marked **Meraki** and show their network. A MAC can be
  typed in any format (`aa:bb:cc:dd:ee:ff`, `aabb.ccdd.eeff`, or a fragment
  of six or more hex digits); Meraki clients are also found by client name,
  device name or IPv6 address (a whole one in any spelling, or a part of
  one). The table's **IP Address** column shows a client's IPv4 address;
  the search API's Meraki rows carry the IPv6 address as `ip6_address`.

A client keeps its first-seen and last-seen times across collections and
stays searchable after it drops out of Meraki's one-day window or its
snapshot is deleted. It is removed with its organization, or by the MAC
tracking cleanup once it has not been seen for the chosen number of days.
Meraki clients are refreshed only by a Meraki collection (**Collect Now** on
the MAC tracking page polls inventory switches), need the **Clients (MAC /
IP)** collection option (on by default), and have no move history. IPAM
counts their addresses as in use (see
[Addresses in use in IPAM](#addresses-in-use-in-ipam)).

The demo organization's clients are last seen at the time it is loaded or
refreshed (**Load Sample**); nothing collects it afterwards, so load it
again to make them fresh.

### IPAM

The subnets of the latest collection of every organization also appear on
the **IPAM** page, next to the interface subnets of inventory devices, the
cloud CIDRs of Cloud Visibility and external IPAM prefixes: each VLAN,
single LAN, switch SVI and client VPN pool is a row with source **topology**,
its VLAN ID, and the sites that hold it in the **Preview** column (the same
goes for Cato and Appgate network ranges and the connected subnets and
VPN address pools of a Cisco FMC's FTDs and of a Palo Alto Panorama's
firewalls, and the connected subnets and VPN address pools of an OPNsense
firewall). For [F5 BIG-IP](f5-big-ip.md#topology-map-and-path-trace), IPAM
lists the connected subnets of the active appliance's self IPs. For
[Cisco Catalyst SD-WAN](cisco-sdwan.md#topology-map-and-path-trace), it
lists connected service subnets, not remote prefixes learned over the overlay. Viewing
topology subnets in IPAM requires unrestricted inventory access.

Static routes, the subnets behind non-Meraki VPN peers and local
networks that are only advertised into the VPN are not rows here: they
refer to address space and do not configure it. Neither are the addresses
of connected Cato and Appgate remote users, which
Path Mode lists as `/32` subnets. Untick **Include
Topology Subnets** to leave them out (`GET /api/ipam/overview?include_topology=false`).

The Dashboard API has no Client VPN or AnyConnect settings, so the client
VPN pools of an MX are read from its Site-to-site VPN local networks: that
list holds the appliance's VLANs (or single LAN), its static routes and the
subnet of each client VPN (Client VPN and AnyConnect) that is configured.
An IPv4 local network that is none of the others is listed as a pool in the
site's **VPN address pools** table, named as the VPN status names it, else
**Client VPN**. This needs an appliance in routed mode and its VLANs (or
single LAN) and static routes collected; an appliance in passthrough mode (a
VPN concentrator) lists the local networks it is given, so it has no pools.

A VLAN with a **VPN NAT subnet** (VPN subnet translation) keeps its own
range local and advertises the translated range into AutoVPN. IPAM lists the
translated range as a subnet of the site too ("VPN NAT of VLAN 10 Data
(192.0.2.0/26)"), so it counts as address space in use; the VLAN's own range
counts as local. Path Mode applies the translation on traffic that leaves
over AutoVPN (see [path-trace.md](path-trace.md#nat)).

Whether a site advertises a range into AutoVPN (its reach: routed, local,
VPN NAT or unknown) is read from the site's **VPN local subnets**: the local
networks of its Site-to-site VPN settings, each with its **In VPN** setting,
and the subnets its VPN status reports exported. Each VLAN, single LAN,
static route and switch SVI of the site is checked against that list:

- A site whose site-to-site VPN is off (mode none) advertises nothing, so
  every range it holds is local.
- Otherwise the most specific local network that holds the range decides:
  the range itself, or a larger network around it. When the MX advertises
  a static route for 198.51.100.0/24 to an L3 switch, the switch's SVIs
  198.51.100.0/26 and 198.51.100.64/26 are routed. A VLAN left out of the
  VPN by its own row stays local, even inside a larger advertised network.
- A range no local network holds is not advertised, so it is local (a
  switch SVI the MX has no route for). A static route no local network
  holds keeps its own **In VPN** setting.

A site with no local networks to read (its VPN settings were not collected
and its VPN status lists none) keeps its ranges unknown until a reach rule
says (see [ipam.md](ipam.md#reach-rules)). A site whose VPN is off shows
**Site-to-site VPN** with **Mode** none in its details; a collection made
before Plexus recorded that leaves such a site unknown until the next
collection.

**Overlapping Ranges** lists every range two sites both hold, or a site holds
inside a VPC or VNet of Cloud Visibility, by whether each site advertises its
range into the VPN (its reach, read as above; see
[ipam.md](ipam.md#overlapping-ranges)). Branches built from one template
reuse the same VLAN ranges at every site: a range each of them keeps local
is one **Shared local** entry, template reuse and not a finding. Two sites
advertising the same range is a **VPN conflict**, the usual AutoVPN problem
where traffic for it reaches the wrong site; the summary card turns red when
there is one. One site advertising a range that others keep local is
**Shadowed**: the sites that keep it local can't reach it there. A range
whose VPN participation is not known is an **Overlap** until a reach rule
says. Static routes and the subnets behind non-Meraki VPN peers are not
checked, since a hub's summary route legitimately covers its spokes, and the
same range listed twice by one site (its VLAN and the L3 switch's SVI) is
one holder. Subnets with a finding carry an **N overlaps** badge in the
subnet table, and a range several sites hold a reach badge (**local at 38 ·
routed at 2**). Each shared range is one entry of `range_groups`; the first
500 nested pairs are in `overlaps`, VPN conflicts first;
`summary.overlap_count` counts the findings.

### Addresses in use in IPAM

The addresses of every client a collection stores (see
[MAC addresses](#mac-addresses); the **Clients (MAC / IP)** option, on by
default), its IPv4 address and its global IPv6 address, are addresses seen
in IPAM for 7 days after the time Meraki last saw it, whatever its status,
in the global table (a client has no VRF). So a VLAN's subnet
counts the addresses its clients use even when no inventory device's ARP
table holds them (see
[Addresses seen on the network](ipam.md#addresses-seen-on-the-network)).
In the subnet drill-down an address nothing else saw reads
"(Meraki client)", a row nothing records is named after the client's name,
and users who also have the `mac-tracking` feature see the Meraki device
and port (or SSID) Meraki last saw the client on, unless an inventory
switch learned its MAC. A dual-stack client is two seen addresses, one in
its IPv4 subnet and one in its IPv6 subnet, with the same name, MAC and
device. The same address in several networks or organizations is one seen
address, named by the client Meraki saw last. Users limited to some
inventory groups do not get them. A client's link-local IPv6 address is not
stored, so it is never counted.

The Dashboard API does not list who is connected to an MX's Client VPN or
AnyConnect VPN, but the network's client list holds those clients, with
the address the MX gave them (Meraki's *Verifying a Successful Client VPN
Connection*). So each collection that read the clients of a network with a
client VPN pool (see [IPAM](#ipam)) also tells IPAM which pool addresses
are in use: every client the list marks *Online* whose address lies in one
of the network's client VPN pools is an *active* lease of a DHCP server
named after the source, *<source name> (Meraki)*, on the IPAM page's
**DHCP Servers** list (provider **Meraki**), named after the client's
description, with its user (else its description, else its MAC) and MAC.
The first such collection creates the server and every one replaces its
leases; it cannot be synced or added by hand.

IPAM counts them as addresses seen in use (see [Addresses seen on the
network](ipam.md#addresses-seen-on-the-network)); the subnet drill-down
names the holder: "Meraki remote user" with the user, such as "Meraki
remote user alex@example.com". Each IPv4 client VPN pool of a network whose
clients were read is a scope of the server (the pool's network less its
network and broadcast addresses, used = the online clients in it), which
[DHCP pool utilization](monitoring.md#dhcp-pool-utilization) tracks and
alerts on. The site's **IPAM addresses in use** section says what the
collection stored.

Nothing changes when no network with a client VPN pool had its clients read
(the **Clients (MAC / IP)** option off, or the calls refused), or the
organization has no client VPN pool. Disable the server in IPAM to stop
storing them. Deleting the source keeps the server and its leases; delete
it from IPAM. The sample organization stores nothing.

Not checked against a live organization: nothing in a client's record
marks it as a client VPN client (its `recentDeviceConnection` is *Wired* or
*Wireless*), so a client is taken as one by its address, and an *Online*
status is taken to mean it still holds that address. A client VPN subnet
two networks both use counts for the first only.

### Software versions

The firmware of every device of the latest collection is also tracked on
the **Software** page (**Network → Software**), classified by product
(Meraki MX, MS, MR, ...), compared across the fleet and checked against
security advisories. See [software-versions.md](software-versions.md).

## What is collected

| Detail | Source |
|---|---|
| Sites, devices, model, serial, firmware, tags, address | Organization networks and devices |
| Firmware status (running release, release type, latest stable, scheduled upgrade), shown in the **Firmware status** section of the device detail (setting *Read Meraki firmware status from the Dashboard*, on by default) | `GET /networks/{networkId}/firmwareUpgrades` for each network with products, and `GET /organizations/{organizationId}/firmware/upgrades` once per organization. A key refused for them gives an informational warning and the collection is not marked incomplete (see [Meraki firmware status](software-versions.md#meraki-firmware-status)) |
| Hardware end of sale and end of support (status and dates), shown in the **Hardware end of life** section of the device detail and as a badge on Software Versions | `GET /organizations/{organizationId}/inventory/devices` with the `eoxStatuses` filter, once per organization (paginated). Only serial, status and dates are kept. A key refused for it gives an informational warning and the collection is not marked incomplete (see [Meraki hardware end of life](software-versions.md#meraki-hardware-end-of-life)) |
| Online / alerting / offline status, LAN and public IP | Organization device statuses |
| LAN links and ports | Network link-layer topology, per-device LLDP/CDP |
| Non-Meraki neighbors (core switches, ISP routers) | LLDP/CDP |
| WAN uplinks (IP, gateway, DNS, status) | Organization uplink statuses |
| Uplink loss and latency, five-minute windows (option *Uplink loss and latency*) | Organization uplinks loss and latency (see [below](#uplink-loss-and-latency)) |
| AutoVPN mode, hubs, peers, reachability, exported subnets | Appliance VPN statuses and site-to-site VPN settings |
| Non-Meraki VPN peers and their subnets | Third-party VPN peers (shared secrets are never collected) |
| VLANs, appliance ports, static routes, BGP | Appliance network settings |
| Effective route table per site | Derived: connected VLANs + static routes + VPN peer subnets + WAN default |
| Firewall, port forwarding, 1:1 NAT rules | Appliance firewall settings |
| Switch ports (VLAN, trunk, PoE, STP guard), optional live status | Organization switch ports, per-switch port statuses |
| Switch SVIs, static routes, OSPF, stacks, link aggregations, STP priorities | Switch routing and network switch settings |
| SSIDs (auth mode, VLAN) | Wireless SSIDs (pre-shared keys are never collected) |
| MR access points: clients online now, channel utilization per band over the last hour, radios set to Off or turned off by the RF profile (option *Wireless*, `include_wireless`) | Organization wireless clients overview, channel utilization, radio overrides and RF profile assignments by device, four calls, and the RF profiles of each network that uses one; failed client connections of each wireless network (with *Clients* on too) (see [below](#wireless-access-points)) |
| DHCP subnets of the appliances, used and free counts (option *DHCP subnets*, `include_dhcp_subnets`, on by default) | `GET /devices/{serial}/appliance/dhcp/subnets`, one call per appliance network (the warm spare primary, at most 500 per collection); kept as [DHCP pools](monitoring.md#dhcp-pool-utilization) with history and exhaustion alerts. Not checked against a live organization |

Meraki has no API for an appliance's live routing table, so the *Effective
routes (derived)* table is assembled from the sources above and labelled as
derived.

The [AP planner](ap-planner.md) import reads one network's floor plans, AP
map positions and radios when you start it, not during collection; its
Dashboard API reads and scopes are listed under
[Dashboard API reads](ap-planner.md#dashboard-api-reads).

### SSH and SNMP data

Meraki hardware is cloud-managed and has no CLI, so SSH and SNMP cannot be
used against Meraki devices themselves. They add detail where a node is
**also a Plexus inventory host**: a non-Meraki LLDP/CDP neighbor such as a
Catalyst core, or a cloud-monitored Catalyst that Plexus manages directly.

- **Correlate with Plexus inventory** (on by default) attaches what Plexus
  has already collected for the host: interfaces and VLANs (SNMP), CDP/LLDP
  neighbors, and the latest route-table snapshot (SSH, from monitoring).
- **Live SSH show commands** (off by default) additionally connects to each
  matched host during collection and records read-only show commands (routes,
  VLANs, interfaces, neighbors). It uses the Plexus service credential - the
  same one background monitoring uses - and is skipped, with a collection
  warning, if none is configured.

**Add to inventory.** A neighbor that is not yet a Plexus host can be made
one from the map: the Topology toolbar's **Add to inventory…** lists every
device on the current map that is not in inventory and has an IP address
(CDP/LLDP neighbors reported by Meraki devices, external neighbors from SNMP
discovery, cloud instances), one row per address. What is no device is left
out: a WAN uplink, a VPN peer or server, a cloud or VPC, a remote user. The
map never shows one of those as an inventory host. Each row suggests a device
type from the model or platform the map reported (`cisco C9410R` is IOS-XE,
NX-OS is NX-OS, an unknown device is ICMP-only) that can be changed before
adding. Tick the devices (the search box filters them; **Select all N
matching** ticks every row the filter matches, including rows not drawn yet:
the table draws 250 rows at a time, with **Show more** for the next ones)
and choose where they go:

- **Automatic by source and site** (the default) puts each device in a
  sub-group per site under a group per source (see *Group hierarchy* in
  `docs/core-concepts.md`): a device or neighbor of a snapshot site goes to
  `<Provider> / <site>` (`Meraki / HQ` for a Meraki network and the CDP/LLDP
  neighbors its devices report, `Cato / <site>`, `FMC / <site>`,
  `Panorama / <site>`, `Appgate / <site>`, `AWS / <VPC>`, `Azure / <VNet>`,
  `GCP / <network>`); an external SNMP neighbor goes to
  `Discovered neighbors / <group>`, after the inventory group of the host
  that reported it; anything else goes to the top-level `Topology devices`.
  The table's **Group** column shows each device's group path, and the list
  above it names every path the ticked devices will use, with a count, with
  the sub-group's name in an editable box: rename one there and every device
  suggested for it follows (the parent group stays). Each level that does
  not exist yet is created (description "Added from the Topology map"), so
  `Meraki` is created once with a sub-group per site; one that does is
  reused. Hosts go into the sub-group only; the parent group has no hosts of
  its own.
- **One group** puts every ticked device in one group you pick or create.

There is no limit on how many devices one add takes. The dialog sends them
500 at a time, one request after another, with a progress bar; **Stop after
this batch** ends the run once the request in flight is answered. Devices
not sent (stopped, or a request failed) stay ticked, so **Review the other
N** picks up where the run ended.

Nothing is added twice. A device is skipped, and reported with the host and
group it already is, when an inventory host in any group has its AWS
instance ID, its serial number, its address (as the host's own address or
one of its interface addresses) or its hostname (without the domain,
ignoring case). That is the same match the map uses to put a snapshot
device and its inventory host on one node, and it includes the hosts added
earlier in the same run. A device's serial (Meraki and other snapshot
devices) and EC2 instance ID go with it and are stored on the new host, so
later collections link the node to it by those too. The summary lists the
groups created (by path) and how many devices went into each group, with
the first 100 entries of each list. The added devices turn into inventory
nodes on the map, so route captures, config backups, path tracing and the
SSH data above can use them. The dialog calls `POST /api/inventory/hosts/bulk`
with `{"hosts": [...]}` (up to 500 per request), where each entry names its group by
`group_id`, by `group_path` (the names from the top, `["Meraki", "HQ"]`; each
missing level is created) or by `group_name` (a top-level group, created when
missing) - at most one; a body-level `group_id` is the default for entries
that name none. An entry may also carry `serial_number` and
`aws_instance_id`, matched before adding and stored on the new host. The answer lists `added` (with each host's `group_id`,
`group_name` and `group_path`), `skipped`, `errors` and `groups_created`
(every level created, parents first, with `id`, `name`, `parent_id` and
`path`). `POST /api/inventory/{group_id}/hosts/bulk` still adds every entry
to one group.

### Scope and speed

Meraki limits the Dashboard API to 10 requests per second per organization.
A collection needs roughly 10-15 calls per network plus 1-3 per device, so
an organization with hundreds of sites takes several minutes. To shorten it,
limit collection to networks with certain tags or names, or turn off data you
do not need (per-device LLDP/CDP and live port status are the most expensive)
in the organization's settings. Lower *API requests per second* if other
tools share the organization's API budget.

Plexus itself counts as one consumer: a collection, a compliance scan and
the alert poll of one organization take their requests from one schedule,
so running at the same time they stay inside *API requests per second*
together. When Meraki answers HTTP 429, all of them wait for its
`Retry-After`, not only the request that was refused.

Endpoints that do not apply to a network (for example VLANs on a network with
VLANs disabled) are skipped silently. Anything else that fails - such as an
endpoint the key lacks access to - is counted as a collection warning and the
collection is marked *partial*; the rest of the data is still used.

## After adding a source

Adding a Meraki organization, Cato account, Cisco FMC,
[Cisco ACI fabric](cisco-aci.md#add-and-schedule-a-source),
[Cisco Catalyst SD-WAN Manager](cisco-sdwan.md#add-and-manage-a-source), Palo Alto Panorama,
Appgate SDP collective, OPNsense firewall or [F5 BIG-IP appliance](f5-big-ip.md)
(admins: **Add source** at the top of the sidebar or
in the Dashboard header, from any page, or **Sources → Add Source** on the
Topology page) does not just close
the form: the dialog goes on through three steps. **Close** leaves at any
step; the source stays saved and a running collection carries on.

1. **Check credentials.** The same check as **Test Key** / **Test Login**.
   When it fails, its message is shown with **Edit source**, which goes back
   to the form of the source just added (the API key or password can be left
   empty to keep the stored one), and **Check again**.
2. **First collection.** The same collection as **Collect Now**, with its
   progress. A failure is shown with **Retry**. When it is done the dialog
   says whether the source is collected on the schedule, and offers to turn
   the schedule on when it is off.
3. **Import devices** (optional). The devices of the collection that have a
   management address (a unique fabric IP for Cisco ACI or system IP for Cisco Catalyst SD-WAN) are
   listed with the device type each would get and
   what Plexus does with it once it is an inventory host. Only new devices
   are selected by default. Devices already in the inventory (same address,
   or matched by the collection) cannot be selected except for
   [Cato Sockets monitored from the source](cato-topology.md#polling-sockets-over-snmp),
   which you can select to switch to **Full** in place. For new devices choose:
   - **Inventory group**: a new top-level group, named after the source by
     default, or an existing one.
   - For **F5 BIG-IP**, **Cisco ACI** and **Cisco Catalyst SD-WAN**, the import step ends with the device and group
     selections. New devices use source status. The SNMP, backup policy
     and polling options below are not shown.
   - **SNMP profile**: an existing profile, assigned to the group for
     devices using full polling. It is preselected when there is only one; a
     group that already has another profile keeps it. With no profile yet,
     the step links to where profiles are created. No community or SNMPv3
     user is ever created here.
   - **Configuration backups**: offered only when a selected device is of a
     platform Config Backups can read: a daily policy for the group, backups
     kept 30 days, signing in with a credential you choose (the service
     credential named in Settings by default). A group that already has a
     policy keeps it, and the policy covers the new hosts.
   - **Monitoring**: for devices set to a polling mode, when
     monitoring is turned off in Settings the step says so and offers to
     turn it on.

What each source's devices become:

| Source | Devices listed | Device type | Plexus can |
|---|---|---|---|
| Meraki | MX, MS, MR, MG... with a LAN address, and the CDP/LLDP neighbors they report | ICMP-only (cloud-managed); a neighbor gets the driver its platform names (NX-OS, Junos...) when the reported platform says which | ping; a neighbor of a known platform is also polled over SNMP and, where its driver reads the configuration, backed up |
| Cato | Sockets with an internal (LAN) address, each HA member on its own; IPsec sites are not devices | `cato_socket` | ping, SNMP polling once an SNMP profile is assigned; no backup |
| Cisco FMC | managed FTDs (ASAs) with a management address | `cisco_ftd` (`cisco_asa`) | ping, SNMP polling; no backup (the configuration lives in the FMC) |
| [Cisco ACI](cisco-aci.md#import-edit-and-delete) | controllers, leaves and spines with a unique fabric address, which may not be reachable | ICMP-only | use APIC status by default. The source and node distinguished name identify the import. Configuration history belongs to the source. |
| Cisco Catalyst SD-WAN | controllers and WAN edges with a unique system IP, which may not be reachable | ICMP-only | use Manager status by default. A matching address or name alone cannot link an existing host. |
| Palo Alto Panorama | managed firewalls with a management address | `paloalto_panos` | ping, SNMP polling; no backup (the configuration lives in Panorama) |
| Appgate SDP | Controllers, Gateways and other appliances with an address | ICMP-only | ping |
| F5 BIG-IP | the appliance and peers with management addresses | ICMP-only | source status by default, optional ping; [read-only backups](f5-big-ip.md#configuration-backups) through each appliance's own source |
| OPNsense | the firewall (the API address when that is an IP address, else its LAN address) | `opnsense` (no SSH driver) | ping, SNMP polling; config backup from the OPNsense collection (config.xml over the API), not from a backup policy |

A source whose collection has no device addresses (a Cato account whose
Sockets report no LAN address, for example) lists nothing and says why.
Status, versions and alerts of the source's own devices keep coming from the
source's collection either way. Inventory polling depends on the device's
[monitoring mode](monitoring.md#monitoring-mode-per-group-and-host).

AWS accounts, Azure subscriptions and GCP projects are added under Cloud
Visibility: a new account is discovered at once, and the page says whether
scheduled discovery is on (it is off by default) with a button to turn it on.

## Scheduled collection

Meraki organizations, Cato accounts, Cisco FMCs, Cisco ACI and Cisco Catalyst SD-WAN fabrics, Palo Alto Panoramas,
Appgate SDP collectives, OPNsense firewalls, vSphere and F5 BIG-IP sources
are collected on a schedule as well as by **Collect
Now**, so their map, MAC tracking clients and availability stay current
without anyone clicking. It is on by default: after an upgrade every source
that has an API key or password is collected hourly.

- **The schedule** (admins): the bar at the top of the Sources dialog turns
  **Auto-collect sources** on or off and sets the default interval, 5 to 1440
  minutes (auth setting `source_collection_sync`).
- **Per source**: the **Scheduled collection** part of a source's Edit form
  turns **Auto-collect** off for that source (it is then collected only by
  **Collect Now**) or sets its own **Interval (minutes)**; 0 uses the
  default.
- **When**: a source is due once its interval has passed since its last
  collection, whatever started that collection and whether it worked, so
  **Collect Now** restarts the clock and a failing source is retried after
  one interval, not on every pass. A source never collected is due at once.
  Each row shows **Next collection**.
- **Left alone**: sources with no API key or password, demo entries, sources
  with Auto-collect off, and a source whose collection is already running.
- **How**: a background job wakes every five minutes and collects the due
  sources one after the other, never several at once, with the same job as
  **Collect Now**; the build is recorded as by `scheduler` in the collection
  history and the audit log. A source that fails is marked *failed* with its
  message and the others are still collected.

AWS, Azure and GCP accounts follow the cloud discovery schedule under Cloud
Visibility instead.

Between collections, Meraki and Cato sources (and AWS and Azure accounts)
also get a status read every 5 minutes by default: only the calls that
carry the state of their devices, uplinks and tunnels, fed to
[availability tracking](#availability-tracking) without touching the map.
The **Status read interval (s)** field of a Meraki or Cato source's Edit
form sets its own (blank: the global **Source status interval** of
Settings > Monitoring; 0: none). See
[Source status reads](monitoring.md#source-status-reads).

## Availability tracking

Every stored collection of a Meraki organization, Cato account, Cisco FMC, Cisco ACI fabric, Cisco Catalyst SD-WAN fabric,
Palo Alto Panorama, Appgate SDP collective, OPNsense firewall, vSphere or
F5 BIG-IP source, and every AWS, Azure or GCP
discovery (scheduled or **Discover**), also records the state of what it
reports, so devices Plexus knows only through an API get uptime and outage
history like polled devices. The results are under **Monitoring > Availability & SLA >
Integrations**, filtered by source, organization and type, over its own
**Period**. The table also filters by state and has a **Search** box that
matches the name, site or organization, in any case; the period's
**Outages** are under it. A row opens the entity view: why it is in its
state, its outages and state changes, measurements, mute, alerts and the
inventory device it matches (see [Availability](monitoring.md#availability)).
On screen each row is named by its type (device, site, uplink, tunnel...).

Each one is `up`, `degraded`, `down` or `unknown`:

| Snapshot status | State |
|---|---|
| Node `online` | up |
| Node `alerting` (Meraki alerting, Cato degraded site, Appgate warning/busy) | degraded |
| Node `offline` | down |
| Node `dormant` (Meraki: not checked in for a week or more; an FMC disabled interface is also reported this way) | down. A Meraki device is shown as **Dormant**, and the built-in [not monitored rule](#not-monitored-rules) covers it when on |
| Node `unknown` (not collected, pending) | unknown |
| Uplink `active`, `ready` | up |
| Uplink `connecting`, `degraded` (OPNsense gateway latency or loss alarm) | degraded |
| Uplink `failed` | down |
| Tunnel `reachable`, `ready` (a standby tunnel) | up |
| Tunnel `degraded` (Cato site degraded) | degraded |
| Tunnel `unreachable` | down |
| Cloud connection `active` | up |
| Cloud connection `failed` | down |
| Cloud managed service: see [Cloud managed services](#cloud-managed-services) | up, degraded, down or unknown |
| OPNsense CARP group: see [OPNsense availability tracking](opnsense-topology.md#availability-tracking) | up, degraded, down or unknown |
| No status, or anything else | unknown |

What is tracked, per source:

| Source | Devices | Other entities |
|---|---|---|
| Meraki | appliances, switches, access points, cameras, sensors, cellular gateways | WAN uplinks, AutoVPN and third-party IPsec tunnels |
| Cato | Sockets and IPsec sites | sites (connectivity status), Socket WAN uplinks, Socket and IPsec tunnels |
| Cisco FMC | FTDs | outside uplinks, site-to-site tunnels, HA and cluster links |
| [Cisco ACI](cisco-aci.md#availability-and-sla) | controllers, leaves and spines | fabric links, single-port external attachments (uplinks), tunnels and BGP or OSPF neighbors (peerings). Health scores have history but no uptime. |
| Palo Alto Panorama | firewalls | uplinks, site-to-site tunnels, HA links |
| Appgate SDP | Controllers, Gateways and other appliances | sites, appliance peer links |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#availability-and-sla) | controllers and WAN edges | sites, transport colors per edge (uplinks), directional BFD sessions (tunnels) with latency, jitter and loss when reported |
| [F5 BIG-IP](f5-big-ip.md#availability-and-sla) | appliance and peers | floating traffic groups per device and configuration sync (links), virtual servers, pools and members (services), certificates in use |
| OPNsense | the firewall, OpenVPN server instances | gateways (as uplinks), IPsec connections, WireGuard peers and OpenVPN client instances (as tunnels), CARP groups (as links, one per interface and VHID) |
| AWS | instances drawn on the map, transit, VPN, NAT and Direct Connect gateways, Direct Connect connections | site-to-site VPN connections, Direct Connect (circuits), VPC peerings, transit gateway and VPN gateway attachments (links), managed services (RDS / Aurora, load balancers, VPC endpoints, EFS, ElastiCache, OpenSearch, MSK, Redshift) |
| Azure | virtual machines drawn on the map, virtual network gateways, firewalls, NAT gateways, ExpressRoute circuits | gateway connections (VPN), ExpressRoute connections (circuits), VNet peerings, gateway attachments (links), managed services (load balancers, application gateways, private endpoints) |
| GCP | instances drawn on the map, Cloud Routers, HA VPN gateways, Cloud NAT, Interconnects and Interconnect attachments | HA VPN tunnels, Interconnect attachments and Interconnects (circuits), VPC peerings, managed services (load balancers, Private Service Connect endpoints and service attachments) |

Left out, because their state means nothing on its own: WAN address nodes
(the uplink is tracked), CDP/LLDP neighbors, third-party VPN peers (their
tunnel is tracked), remote users and user groups (and their tunnels), VPCs and
VNets, the FMC, Panorama, Appgate collective and Cato PoP and backbone nodes
(drawn online whenever the collection worked), structural links (LAN, stack,
managed by) and Meraki networks (their status is only the worst of their
devices').

An entity that goes down behind another down entity of its source (a
Meraki network's switches and access points behind its appliance or the
upstream switch the stored link layer shows, a Cato site's Sockets and
tunnels behind the site, a tunnel behind its device, a cloud VPN
connection behind its gateway) or behind the inventory host it is matched
to raises no alert of its own: the root cause's alert names it, and it
alerts on its own if it stays down after the root cause recovers. See
[Down root cause of collected entities](monitoring.md#down-root-cause-of-collected-entities)
for every vendor's relations.

### Uplink loss and latency

With the **Uplink loss and latency** option (`include_uplink_metrics`, on by
default) each collection reads the packet loss and latency of every MX uplink
from `GET /organizations/{organizationId}/devices/uplinksLossAndLatency`
(Dashboard API v1; OAuth scope `dashboard:general:telemetry:read`, any API
key that can read the organization). Meraki returns, per MX uplink (`wan1`,
`wan2`, `wan3`, `cellular`) and monitored destination (a public address by default, unless
changed on the dashboard), a time series of `lossPercent` (percent) and
`latencyMs` (milliseconds). One call covers at most 5 minutes (`t1` at most
5 minutes after `t0`, at the latest 2 minutes ago, up to 60 days back), so:

- the collection reads the five-minute windows (on whole five minutes,
  ending at least 2 minutes before it starts) since the newest sample
  stored for the source's uplinks: one organization call per window, 12 for
  an hourly collection, at most 72 (6 hours); the first collection, or one
  after the raw samples were purged, reads the last hour;
- each uplink gets one sample per window: the mean loss and the mean
  latency of the window's points, over every destination it probes (a
  point with every probe lost has no latency and only counts for loss);
- the samples are stored by availability tracking at the window's end
  time, each window once, and kept in the daily rollups like an OPNsense
  gateway's measurements; SLA targets of the uplinks evaluate `latency` and
  `packet_loss` on the server. Meraki reports no jitter and Plexus does not
  derive one: a jitter target is *no data* for a Meraki uplink.

The newest window also shows in the WAN address's details (*Loss /
latency*), and the history in **Monitoring > Availability & SLA > Integrations** (the chart button of the uplink). A refused or failed call is
one collection warning (scope *uplink metrics*) and the rest of the
collection is kept; a refused first window costs one call, not one per
window. A source collected less often than every 6 hours keeps a gap
before each read. The spacing of Meraki's points is not documented; the
windows are averaged whatever their number. Not checked against a live
organization.

### AutoVPN loss, latency, jitter and traffic

With the **AutoVPN loss, latency, jitter and traffic** option
(`include_vpn_stats`, on by default) each collection reads
`GET /organizations/{organizationId}/appliance/vpn/stats` (Dashboard API
v1, `getOrganizationApplianceVpnStats`; `t0` / `t1`, `perPage` 300). Meraki
returns, per network and AutoVPN peer network, the usage
(`usageSummary.receivedInKilobytes` / `sentInKilobytes`) and, per uplink
pair (`senderUplink`, `receiverUplink`), the average, minimum and maximum
latency (`avgLatencyMs`...), loss (`avgLossPercentage`...), jitter
(`avgJitter`...) and MOS. Its usage comes from 20-minute aggregates and
"very recent windows may return 0", so:

- the collection reads 20-minute windows (on whole 20 minutes, the newest
  ending at least 30 minutes before the collection) over the same span as
  the uplink loss and latency (the time since the newest uplink sample, up
  to 6 hours): one organization call per window and per 300 networks, 3 to
  4 for an hourly collection, at most 18;
- each AutoVPN tunnel gets one sample per window, as its first network
  reports it (the peer's report, in and out swapped, when that one has
  none): latency, loss and jitter the worst `avg...` of its uplink pairs
  (a tunnel is as good as its worst path), jitter taken as milliseconds
  (the reference gives no unit), and the traffic in / out in bits per
  second (`receivedInKilobytes` / `sentInKilobytes` x 8,000 over the
  window's seconds; kilobytes taken as 1,000 bytes). MOS is not stored;
- the samples are stored by availability tracking at the window's end
  time, each window once, kept in the daily rollups and evaluated by the
  SLA targets of the tunnels (`latency`, `jitter`, `packet_loss`) on the
  server; the newest window shows in the tunnel's details (*Loss / latency
  / jitter / traffic*).

Only AutoVPN (Meraki to Meraki) tunnels have statistics; a non-Meraki IPsec
peer has none in this API (gap: its tunnel is tracked up / down only). A
refused or failed call is one collection warning (scope *vpn stats*); a
refused first window costs one call. Not checked against a live
organization.

### Wireless access points

With the **Wireless** option (`include_wireless`, on by default) and at
least one MR (or CW) access point in the organization, each collection
makes six more organization calls and one per network with an RF profile
in use, never one per AP:

- `GET /organizations/{organizationId}/wireless/clients/overview/byDevice`
  (`getOrganizationWirelessClientsOverviewByDevice`, `perPage` 1000):
  per AP `serial` and `counts.byStatus.online`, the clients connected now;
- `GET /organizations/{organizationId}/wireless/devices/channelUtilization/byDevice`
  (`getOrganizationWirelessDevicesChannelUtilizationByDevice`, `perPage`
  1000, `timespan` 3600, `interval` 3600): per AP and band (`2.4`, `5`,
  `6`) the Wi-Fi, non-Wi-Fi and total utilization in percent, averaged
  over the last hour;
- `GET /organizations/{organizationId}/wireless/radio/overrides/byDevice`
  (`getOrganizationWirelessRadioOverridesByDevice`, `perPage` 100, so one
  call per 100 APs): per AP the radios a person set to **Off** on the
  dashboard (**Wireless > Radio settings**). The utilization call lists
  such a band like any other; with this one it shows as off;
- `GET /organizations/{organizationId}/wireless/radio/statuses/byDevice`
  (`getOrganizationWirelessRadioStatusesByDevice`, **beta**, `perPage`
  1000): per AP the `status` of each radio. A band whose radios all read
  `DOWN_ADMIN`, `DOWN_AUTO`, `DOWN_FAILURE` or `NO_SSID` shows as off. An
  organization without early API access refuses this call, which is no
  collection warning: its radios that are down then show as before;
- `GET /organizations/{organizationId}/wireless/devices/signalQuality/byClient`
  (`getOrganizationWirelessDevicesSignalQualityByClient`, **beta**, `perPage`
  1000, `timespan` 3600): per wireless client its `rssi` (dBm, averaged over
  the last hour), joined to the client by network and MAC. The client list
  has no signal, so this feeds the wireless client search
  (`GET /api/monitoring/wireless/clients`); a client missing from it, or an
  organization without early API access (refused, no collection warning),
  has an unknown signal;
- `GET /networks/{networkId}/wireless/failedConnections`
  (`getNetworkWirelessFailedConnections`, `timespan` 86400), one call per
  wireless network when the source also collects clients: per failed
  connection the client MAC, the step (association, authentication, DHCP) and
  its type, counted per client for the wireless client search. A network
  whose read fails has unknown failures, never zero;
- `GET /organizations/{organizationId}/wireless/rfProfiles/assignments/byDevice`
  (`getOrganizationWirelessRfProfilesAssignmentsByDevice`, `perPage`
  1000): the RF profile of each AP, and then for each network where an AP
  is on one, `GET /networks/{networkId}/wireless/rfProfiles`
  (`getNetworkWirelessRfProfiles`, `includeTemplateProfiles` true).

A band the utilization call lists shows as off when the AP's RF profile
turns it off:

| RF profile | Bands that are off |
|---|---|
| `transmission.enabled` false | all |
| Band selection for all SSIDs (`bandSelectionType` `ap`) | the ones not in `apBandSettings.bands.enabled`; without that list, the ones `bandOperationMode` (`2.4ghz`, `5ghz`, `6ghz`) leaves out |
| Band selection per SSID (`bandSelectionType` `ssid`) | the ones no enabled SSID of the network is on, by its `perSsidSettings` |

A built-in (basic) profile is not in the list and turns no band off; an
SSID limited to some APs by tag counts for all of them.

The clients, the failed connections, the utilization and the radio statuses need the
`wireless:telemetry:read` scope and the RF profiles `wireless:config:read`
(any API key with read access); the reference names none for the
overrides. A refused call, but for the beta one, is one collection
warning (scope *org*, or the network). Each AP
is kept with its device status (online / alerting: joined, offline: down,
dormant: unknown), clients and the total utilization of each band under
Monitoring > [Wireless](monitoring.md#wireless-access-points), with a
sample per collection; an MR removed from the organization is forgotten
at the next collection. A band at or over the **Channel utilization alert
%** for the **Busy reads in a row** collections, or an AP over the
**Clients per AP alert**, alerts once when it starts (a monitoring alert
on the matched inventory host, else the notification channels); an MR
going down alerts through availability tracking and the Meraki alerts, as
before. Connection failure statistics are not read (another call per
network). Not checked against a live organization.

### Tunnel and circuit traffic of the clouds

AWS site-to-site VPN connections and Direct Connect connections get their
traffic from CloudWatch at each discovery
([AWS](aws-topology.md#vpn-and-direct-connect-traffic)); Azure gateway
connections (site-to-site, VNet-to-VNet, ExpressRoute) and ExpressRoute
circuits from Azure Monitor
([Azure](azure-topology.md#gateway-connection-and-expressroute-traffic)).
Each is stored like the buckets above (five minutes, each once) and shows
under **Monitoring > Availability & SLA > Integrations** with the
average traffic and the chart. Neither cloud reports a latency, jitter or
loss for these connections.

### Cloud managed services

The managed services AWS, Azure and GCP discovery lists in a network's
details (not drawn on the map) are tracked as entities of type **Service**,
named by the resource, at the site of their VPC or VNet, with the service
kind as their model (`netcontrol/integrations/cloud_services.py`,
`service_states`). Every service resource type of a provider is covered,
including ones added later, as long as its record has a state. Its state is
the worst of up to three readings:

- the resource's own state (the `status` of its record), read through the
  table below, else through the provider's node state map (AWS `available`,
  `active`; Azure `Succeeded`; GCP `ACTIVE`, `RUNNING`, `READY` are up; a
  pending or provisioning state is unknown; anything else is down);
- the state of its private link connection (an Azure private endpoint's
  `connection_state`, a GCP Private Service Connect endpoint's
  `psc_connection_status`);
- the health of its backends when the record has a `backend_health`
  (`{"healthy": n, "unhealthy": m}`): down when none is healthy and some
  are not, degraded when some are not, up when all are.

| Service state (any provider, case-insensitive) | State |
|---|---|
| `running` (Azure application gateway), `RUNNABLE`, `ONLINE_MAINTENANCE` (GCP Cloud SQL), `IMPORTING` (Memorystore), `approved` (Azure private endpoint connection), `accepted` (GCP PSC) | up |
| A service at work that still serves: `backing-up`, `snapshotting`, `maintenance`, `modifying`, `updating`, `upgrading`, `UpgradingEngineVersion`, `UpdatingServiceSoftware`, `processing`, `resizing`, `renaming`, `rotating-keys`, `storage-optimization`, `configuring-*`, `resetting-master-credentials` | up |
| `active_impaired` (AWS load balancer), `impaired`, `degraded`, `healing` (MSK), `REPAIRING` (Memorystore), `partial` (VPC endpoint), `storage-full`, `failing-over`, `rebooting`, `REBOOTING_BROKER`, `rebooting cache cluster nodes`, `NEEDS_ATTENTION` (GCP PSC) | degraded |
| `creating`, `starting`, `stopping`, `deleting`, `pending` (Azure private endpoint connection, GCP PSC), `provisioning` (AWS load balancer), `pendingAcceptance` (VPC endpoint), `STATUS_UNSPECIFIED` | unknown |
| `failed`, `stopped` (Azure application gateway, RDS), `rejected`, `disconnected` (Azure private endpoint connection), `REJECTED`, `CLOSED` (GCP PSC), `create-failed`, `error`, `inaccessible-*`, `incompatible-*`, `paused`, `suspended`, `isolated` and any other state | down |

The **Status** column shows what was read, for example `succeeded;
connection rejected` or `active; 0/3 backends healthy`. A resource that
reports no state and no backend health (an AWS Classic Load Balancer) is not
tracked. GCP load balancers and service attachments carry no state of their
own (`active` while they exist): they are up unless their backend health says
otherwise. A service deleted at the provider is removed with the next clean
discovery, like any other entity.

How it behaves:

- An entity seen for the first time sets a baseline for state changes.
  Certificate expiry and appliance health are checked even on the first reading.
- An entity in an earlier collection and missing from the latest one is
  removed when the collection read everything that defines what exists, and
  otherwise normally turns `unknown` (*not in last collection*). BIG-IP
  preserves unseen records on incomplete reads; see [Removed entities](#removed-entities).
- A muted entity raises no alert and is left off the Dashboard; see
  [Muting](#muting).
- Uptime is time-weighted between collections: (time up + time degraded) /
  time in a known state. Time in `unknown` is left out, and so is the time
  before Plexus first saw the entity. Outages are the periods spent `down`.
- A change to `down` raises a critical alert, a change to `degraded` a warning
  (alert type `topology_availability`, dedup key
  `topo:<provider>:<org_ref>:<entity_type>:<entity_id>`), once: it is not
  raised again while the entity stays down, and is raised again after the
  entity has been back `up`. A device matched to an inventory host gets a
  monitoring alert on that host (listed under **Alerts**, deduplicated while
  unacknowledged). With no inventory host, the down alert of a site, WAN
  uplink or WAN appliance that has a
  [likely outage cause](meraki-alerts.md#likely-outage-cause) is also stored
  and listed under **Alerts**, and it closes when the site or link is back,
  with no recovery notice; so is an alert listed in a
  [down summary](alert-notification-channels.md#down-summary). BIG-IP
  state, failover and expiry alerts are stored even before import. Any other is
  handed straight to the notification channels.
- A member of a redundancy group whose role changes between `MASTER` and
  `BACKUP` (an OPNsense CARP group, or active and standby for a BIG-IP
  floating traffic group) raises a
  failover warning the same way (metric `topology failover`, dedup key
  `topo:<provider>:<org_ref>:link:<entity_id>:failover:<new role>`), even
  though both roles are up. A repeat of the same failover is counted on the
  open alert until it is acknowledged. A first reading or a return from
  `INIT` or `DISABLED` raises no failover warning. If an incomplete BIG-IP
  read misses a traffic group,
  its previous state still counts toward uptime and its role is retained.
  A change from active to standby across that gap can therefore raise a
  warning. Mutes apply to it like to any other alert.
- A certificate (an OPNsense firewall's certificates in use and the CAs
  they depend on, or a [BIG-IP virtual server's certificate or chain](f5-big-ip.md#virtual-server-certificates);
  entity type `certificate`) is `up` while valid and
  `degraded` from 30 days before its end and once expired, never `down`,
  so it adds no downtime. It alerts on its expiry tier instead of its state
  (metric `topology certificate`, dedup key
  `topo:<provider>:<org_ref>:certificate:<entity_id>:expiry:<tier>`): a
  warning at `expiring` (30 days or less left), critical at `critical` (7
  days or less) and `expired`, each tier once, also when the certificate
  is first seen. A worse tier replaces the open alert of the tier before
  it, and a renewal (a better tier) resolves its open expiry alerts;
  see [OPNsense certificates](opnsense-topology.md#certificates).
- Transitions are kept for the SLA retention (`sla_retention_days`,
  default 400), as a device's, so a 365-day SLA covers the whole year;
  entities no collection has reported for the monitoring retention
  (`retention_days`) are deleted.
- Collections are what drive it: AWS, Azure and GCP follow the cloud
  discovery schedule (hourly by default, when enabled under Cloud
  Visibility); Meraki, Cato, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense, vSphere and F5 BIG-IP follow the source
  collection schedule (see [Scheduled collection](#scheduled-collection))
  and **Collect Now** in the Sources dialog.

API (needs `monitoring`): `GET /api/availability/topology/summary`,
`GET /api/availability/topology/outages` and
`GET /api/availability/topology/transitions`, each filtered by `provider`,
`org_ref`, `entity_type` and `days` (1-365); outages and transitions also take
`entity_id` and `limit`. Each outage says whether its entity is `muted`;
`include_muted=false` leaves the outages of muted entities out before `limit`
is applied (the default, `true`, lists them). AWS, Azure and GCP are
`org_ref` -1, -2 and -3.
Mutes: `GET` and `POST /api/availability/topology/mutes` and
`DELETE /api/availability/topology/mutes/{id}` for one at a time.
`POST /api/availability/topology/mutes/bulk` mutes 1 to 500 entities with one
`reason` (`entities`, each with `provider`, `org_ref`, `entity_type` and
`entity_id`): all of them or, on an error, none. An entity that is already muted is
skipped, keeping its reason and author; each returned mute has `created`, false for
a skipped one.
`POST /api/availability/topology/mutes/bulk-delete` deletes 1 to 500 mutes by
`ids`; an id already gone is skipped.

### Muting

Some entities are down on purpose for a while: a site that is not installed
yet, an appliance being decommissioned. Mute them so they stop showing as
problems. For what should not be monitored at all, make a
[not monitored rule](#not-monitored-rules) instead.
**Mute** is on each row of the Dashboard's **Integrations and cloud** list and
of **Monitoring > Availability & SLA > Integrations**. It asks what to
mute and for a reason:

- **This device only** (or this uplink, tunnel and so on) mutes that entity.
  Muting a device also covers its uplinks and tunnels.
- **Everything at site ...** mutes every entity at that site (for Meraki, the
  network), including ones added later and tunnels from another site to it.

A mute has no expiry: it lasts until someone clicks **Unmute**, or until what
it covers is removed at the source. It works the same for every source type.
Anyone with the `monitoring` feature sees the mutes; muting and unmuting need
`monitoring.write`, like acknowledging an alert. Without it, the **Mute** and
**Unmute** buttons and the checkboxes are not shown. An account limited to
selected inventory groups gets them only on the entities matched to a device
it may change, and cannot remove a site mute. Both are audited
(`monitoring` / `topology.muted`, `topology.unmuted`).

While an entity is muted:

- it is left out of the Dashboard's problem list, its **Needs attention**
  counts and the down and degraded counts of the Integrations cards, which
  show it as *muted* instead;
- its state changes are still recorded, so its history stays true, but no
  alert is raised and nothing is sent to the notification channels, by the
  availability tracker or by the [Meraki alerts](meraki-alerts.md);
- open alerts on a matched inventory host are acknowledged as `muted` when
  the mute is created;
- it is still listed under **Monitoring > Availability & SLA > Integrations** with a **Muted**
  badge that shows the reason, who muted it and when; the **Muted** state
  filter lists everything muted. The stat tiles and the average uptime
  leave what is muted out;
- its outages are left off the **Outages** table of **Integrations**
  unless **Show muted** is ticked there; then they carry a **Muted**
  badge. The **Site** column tells the networks apart.

Unmuting sends nothing for what happened while muted: an entity that is
still down shows on the Dashboard again at once, and notifies again only
when it gets worse, or recovers and fails again.

An uplink or tunnel that is muted because its device is muted has no mute of
its own. **Unmute** on it removes the device's mute, which unmutes the device
and its other uplinks and tunnels too; the confirmation names the device. To
keep the device muted, leave it as it is.

A site is matched by name, so a renamed site is no longer muted and shows
again.

#### Mute or unmute many rows

On **Monitoring > Availability & SLA > Integrations**, the **Current
state** table has a checkbox on each row. For example, a VPN peer *Partner VPN* is
configured on one side only, so each of a few hundred branch networks has a
tunnel to it that is down on purpose. To mute them all:

1. Pick **Type** *Tunnel* and type `Partner VPN` in **Search**.
2. Tick the checkbox in the table header. It selects every row listed, after
   the source, organization, type, state and search filters. Click it again
   to clear them. You can also tick rows one by one.
3. Click **Mute selected** in the bar above the table, give a reason, and
   click **Mute**.

Each selected entity gets its own mute, as with **This tunnel only**; the
rest of its site stays unmuted. Rows already muted are skipped, and the
button says how many it mutes. With more than 500 to mute, the one reason
and one click send them in requests of up to 500, one after the other. Each
request is all or nothing: if one of its entities cannot be muted (it is no
longer tracked, or you may not change it), that request mutes nothing and
the dialog says why and how many were muted before it. While it works the
button reads "Muting 500 of 1,200…". The ones already muted stay muted and
leave the selection, so only the rows not yet muted stay ticked. The dialog
says how many are done, and **Mute** again sends only the rest, so nothing
is muted twice.

**Unmute selected** removes the mutes of the selected rows that are muted,
after a confirmation that says how many. When a site mute covers some of
them, the confirmation names those sites: removing a site mute unmutes
everything at that site, not only the rows selected. It names the devices
too when some rows are muted through their device's mute.

**Unmute selected** takes at most 500 mutes at a time. With more selected,
the button is disabled and the bar says why: narrow the list with the
filters or the search and do the rest in another round. Only the
rows listed count: a row that a filter or the search hides is not muted or
unmuted. Moving to another sub-tab clears the selection.

The **Outages in the last N days** table under the list then no longer
lists those tunnels. Tick **Show
muted** to see their outages, marked **Muted**.

### Not monitored rules

A mute covers one entity or one site. A rule covers every entity that meets
its conditions, one collected later included: source, organization, type,
vendor status, site, name, and how many days it has been down. What a rule
matches raises no alert, has its open alerts closed with no recovery notice
and is left out of the problem and down counts, the uptime averages and the
SLA targets. Deleting, turning off or narrowing a rule makes its entities
monitored again, and nothing is raised for what was already down.

The days a thing has been down are counted from the first reading of it as down.
A collection that reads it as unknown, or misses it, does not start the count
again; reading it as up or degraded does.

**Mute or rule?** Mute what you still care about and expect back: a site not
installed yet, a repair under way. It is one entity or one site, needs a
reason, keeps the state in the history and is meant to be removed. Make a
rule for what you do not want monitored at all, as a standing decision: every
spare or lab device, tunnels to peers that were retired, whatever the vendor
reports as dormant, anything down for more than 30 days, including what is
collected later.

**The built-in rule.** Meraki calls a device dormant when it has not checked
in for a week or more, which is mostly old or shelved hardware. One rule comes
with Plexus for it: **Source** Meraki, **Type** Device, **Status reported**
`dormant`, added by `Plexus`. A new install has it **on**. An installation
that is updated has it **off**, so the update hides nothing: the list shows
how many devices it would match, and **Turn on** applies it. After that it is
an ordinary rule: change, turn off or delete it (a deleted one is not added
again). It does not cover offline devices, which count as down, and a dormant
device that checks in again is monitored as before. While the rule is off a
dormant device counts as down and is shown as **Dormant** where a status
badge would read **Down**; its alert says it is dormant.

The rules are listed under **Monitoring > Configure > Not monitored**, each
with its conditions, what it matches now (for one that is off, would match),
the reason, and who added it and when. **+ New rule** and **Edit** open the
form, which shows how many entities the conditions match as you set them and
saves only once that count is shown. **Turn off** keeps a rule without
applying it; **Delete** removes it.

On **Monitoring > Availability & SLA > Integrations**, **Stop monitoring
these** opens the same form filled in from the filters. A rule has fewer
conditions than the list has filters, so check the count: **State** becomes
**Status reported** only when every row listed reports the same status (else
it is left out), and the search becomes **Site** when it is exactly a site
name, else **Name contains** (which does not search organizations). The
**Period** is not carried over. What a rule covers carries a **Not
monitored** badge, and the **Not monitored** state filter lists it.

Writing a rule needs `monitoring.write`; an account limited to selected
inventory groups cannot, because a rule reaches beyond them (it sees the rules
that match what it may read). The [API](api-reference.md) does the same.

### Removed entities

An entity that no longer exists at the source (a device removed from a
Meraki network, a deleted site, a tunnel that was unconfigured) is deleted
from availability tracking, together with its mute, at the first collection
that no longer reports it. It disappears from the Dashboard and from
**Monitoring > Availability & SLA > Integrations**; an alert open on a matched inventory host is
acknowledged as `auto-resolved`; no notification is sent. Its past
transitions are kept until the retention cleanup. A site mute is deleted
when the site itself is gone, not when the site merely has no devices.

Plexus only deletes when the collection can be trusted to have seen
everything:

| Source | Removed when missing from a collection that... |
|---|---|
| Meraki devices | was stored at all (a collection that cannot list the networks and devices fails and stores nothing) |
| Meraki uplinks and tunnels | had no failed organization-wide call |
| Cato, FMC, Panorama, Appgate | finished with no collection warnings and no site marked not collected (a Cato link measurement that was refused does not count) |
| Cisco ACI, Cisco Catalyst SD-WAN | never on absence alone. A change in account visibility can hide devices or paths, so missing entities become unknown. |
| F5 BIG-IP | read the full availability data for devices, HA and services, including member status. Certificate removal depends separately on reading and matching certificate files and profile assignments |
| OPNsense | finished with no collection warnings other than informational ones (a pending firmware update, audit findings, config.xml not stored, a CARP VIP in `INIT` or a CARP demotion) |
| AWS, Azure, GCP | finished with no warnings and drew no *not collected* network (a peered VPC or VNet outside the collected accounts and regions). A cloud that always has such a peering never removes on its own: its gone entities stay `unknown` until the retention cleanup |

On an incomplete BIG-IP read, unseen entities of the affected types keep
their last observation. For other sources an unseen entity that cannot
be removed turns `unknown` (*not in last collection*). Retention cleanup
deletes old records if the entity never comes back.

A Meraki source limited to some networks (by tag or name) tracks only
the devices of those networks: narrowing the filter removes the devices of
the networks left out at the next collection, with their mutes.

A Meraki device that had an open Meraki alert is removed sooner, within
about a minute; see
[Devices removed from Meraki](meraki-alerts.md#devices-removed-from-meraki).
A device that comes back later is tracked as new.

### Near-real-time alerts

Availability tracking follows the collections, so a device that goes down is
seen at the next collection (hourly by default). For alerts within about a
minute, Plexus also polls each organization's assurance alerts every 60
seconds and can receive Meraki webhooks; see
[meraki-alerts.md](meraki-alerts.md), which also explains how a device-down
alert from both features is notified once.

## Collection history

Every collection is saved as a snapshot (the 10 most recent per organization
are kept), listed under **Collection history** in the Meraki dialog. The map always uses
the newest one; deleting it falls back to the one before. Viewing the map,
searching and exporting never contact Meraki.

## HTML export

**HTML** downloads the current view - inventory devices and their discovered
links plus, for *All groups*, every Meraki organization - as one
self-contained interactive file: pan and zoom, search, click-through details
for every device, site and link, layer toggles, and a build report. For
inventory devices it embeds the interfaces, VLANs, neighbors and route table
Plexus has collected, and the device's newest successful configuration
backup (**Configuration** in its details, searchable in the file) with
passwords, secrets, keys, SNMP communities and certificates masked as on
the AI access tools. The configuration is only included when the user who
exports may read configuration backups (feature `config-backups`), and only
for devices in the inventory groups that user can see.

With **Path Mode** open, the export also carries the path: its picks, the
traffic asked about, and the hop-by-hop trace in both directions of every
leg between two subnets or addresses, which the file's **Path** panel shows
as the page does and highlights on the map.

The export also carries the path tracer when the Pyodide runtime is
installed (`scripts/fetch_pyodide.py`; the Docker image has it): two subnets
or addresses picked inside the file are traced hop by hop by the file
itself, offline, from the data collected at export time, for the traffic set
next to the subnet box. Without it (`?engine=0`, or no runtime), picks made
inside the file are drawn over the links only. See `docs/path-trace.md`,
*Tracing inside the HTML export*.

No internet access, Plexus login, or web server is needed to open the file,
so it can be emailed or placed on a file share. It contains addressing and
firewall rules (with the path tracer, the complete collected configuration
of every source on the map), so treat it as sensitive network documentation. It never
contains the API key, pre-shared keys, or VPN/RADIUS shared secrets.

| Action in the exported file | How |
|---|---|
| Pan / zoom | Drag the background; mouse wheel, pinch, `+` / `-` |
| Fit everything | **Fit** or `F` |
| Zoom to a site or device | Double-click it, or pick it in the Sites list |
| Open details | Click a device, link, WAN uplink, VPN peer, or site |
| Search | Type in the search box (`/` focuses it), `Enter` zooms to matches |
| Show one source | The source selector next to the counts (**All sources**, **Inventory only**, **All integrations**, **AWS only**...) |
| Show or hide link types | **Layers** |
| Light / dark | **Theme** |
| Statistics and collection warnings | **Report** |

The export is laid out like the Topology page's **Tidy tree**, by the same
code: a region per source side by side, each network a tree in boxes of its
own that do not overlap, and the links between sources routed around the
other sites and over the regions. Positions you have pinned on the Topology
page are not carried over. The layout code comes from the frontend build
(`viewer-layout.js` in `frontend/dist`); a Plexus whose frontend was never
built exports the older layout, with the sites packed in a grid.

The file always holds every source; its source selector works like the one on
the Topology page. One source is laid out again on its own, recounts the
sites, devices and tunnels in the header, and limits search and Path to what
it shows. The selector appears only when the export includes an integration.

## API reference

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/topology` | Topology graph; Meraki nodes carry `source: "meraki"` and a `meraki` reference |
| `GET` | `/api/topology/search/deep?q=` | Search collected Meraki detail; returns node references and snippets |
| `GET` | `/api/topology/export.html` | Interactive HTML map (`?group_id=`, `?download=1` to save, `?path=` the Path Mode picks and traffic as JSON, to embed the path and its traces, `?engine=0` to leave out the offline path tracer) |
| `GET` | `/api/topology/path?source=&destination=` | Trace a flow hop by hop across every device on the map, request and replies. Optional `source_node`, `destination_node` (map node ids of the ends), `protocol` (`tcp`, `udp`, `icmp`, empty for any traffic), `port`, `destination_app`, `source_user` (the user the flow is from) and `as_of` (a past date); see [path-trace.md](path-trace.md#api-reference) |
| `GET` | `/api/topology/reachability?destination=` | Reachability sweep: the same trace from every source network the filters keep (`kinds`, `vlans`, `name`, `exclude`, `sites`, `within`, `in_vpn`, `sources`, `providers`), as JSON, a spreadsheet with fitted columns, a Summary tab of the counts by verdict and a tab per verdict (`format=xlsx`) or `format=csv` (the counts after the rows), a file download narrowed to one `verdict`; see [path-trace.md](path-trace.md#reachability-sweep) |
| `GET` | `/api/sources/nodes?org_ref=&node_id=` | Detail sections for one Meraki node |
| `GET` | `/api/sources` | List organizations and default collection options |
| `POST` | `/api/sources` | Add an organization (admin) |
| `PUT` / `DELETE` | `/api/sources/{id}` | Edit / delete an organization (admin); `auto_collect` and `collect_interval_seconds` (0: the default interval) set its scheduled collection |
| `GET` / `PUT` | `/api/sources/schedule` | The collection schedule of every source: `enabled`, `interval_seconds` (300-86400) (admin) |
| `POST` | `/api/sources/{id}/validate` | Test the stored key, list visible organizations (admin) |
| `POST` | `/api/sources/{id}/build` | Start a collection; returns `job_id` |
| `GET` | `/api/sources/builds/{job_id}` | Collection progress and result |
| `GET` | `/api/sources/{id}/importable-devices` | The devices of the latest collection that can be imported into the inventory (admin) |
| `POST` | `/api/sources/{id}/import-devices` | Import chosen devices into an inventory group, with an SNMP profile and a backup policy (admin); see [api-reference.md](api-reference.md#source-device-import) |
| `POST` | `/api/sources/sample` | Add / refresh the demo organization |
| `GET` | `/api/sources/snapshots` | List snapshots (`?org_ref=` to filter) |
| `GET` | `/api/sources/snapshots/{id}/data` | Snapshot as JSON |
| `GET` | `/api/sources/snapshots/{id}/warnings` | Collection warnings of a snapshot (scope, request, HTTP status, message) |
| `DELETE` | `/api/sources/snapshots/{id}` | Delete a snapshot |
