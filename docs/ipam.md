# IP address management

The IPAM page shows your address space in one list. It merges subnets from
the inventory, cloud accounts, topology collections, subnets you define in
Plexus, and external IPAM systems. For each subnet you see how many
addresses are used, reserved and free. The page also lists duplicate IP
addresses, ranges that two sites claim, drift against an external IPAM
system, and DHCP scope use.

This guide covers the **Subnets** tab. The **VRFs** and **VLANs** tabs are
described in [VRFs and VLANs](vrfs-and-vlans.md). Tags and custom fields on
a subnet are described in [Custom fields and tags](custom-fields-and-tags.md).

## Where it is and what you need

- Open **Assets > IPAM** in the sidebar. The page title is **IP Address
  Management**.
- You need the `ipam` feature to see the page. Cloud and topology subnets
  require unrestricted inventory access.
- Every change on this page (defining subnets, reservations, allocations,
  utilization snapshots, sources, DHCP servers, reconciliation, reach
  rules) needs an admin.
- To add an external IPAM source you need its base URL and an API token or
  a user name and password. Supported systems are NetBox, phpIPAM and
  Infoblox.
- To add a DHCP server you need its base URL and, if it asks for it, a token
  or a user name and password. Supported servers are ISC Kea, Windows DHCP
  and Infoblox.

## Where subnets come from

Each subnet row names who holds the subnet in the **Used by** column, one
badge per holder:

| Badge | The subnet is held by |
|---|---|
| **On-prem** | An inventory device with an interface address in the subnet: a VLAN interface (SVI) or a routed port of a router or switch, read from its backed-up configuration. |
| **On-prem (inferred)** | Nothing. The /24 (IPv6: /64) is only guessed from inventory hosts that no subnet holds. Listed with **Include Inferred Subnets** only. |
| **AWS**, **Azure**, **GCP** | A network of that cloud (a VPC, a VNet) or a subnet of one, with a row for each range it holds: every address prefix of an Azure VNet or subnet, every CIDR block of an AWS VPC, the primary and secondary ranges of a GCP subnet, and the IPv6 ranges of each. |
| **Meraki** | A VLAN, a single LAN or a switch SVI of the latest Topology collection, the range a VLAN is advertised into the VPN as under VPN subnet translation (its **VPN NAT subnet**), or the subnet of an appliance's Client VPN or AnyConnect VPN (a VPN pool), read from its Site-to-site VPN local networks (routed mode only; see [Meraki topology](meraki-topology.md#ipam)). |
| **Cisco FMC**, **Panorama**, **OPNsense** | The subnet of a firewall interface (the firewall is the gateway of the subnet), or a remote access VPN address pool. An OPNsense firewall's pools are read from its `config.xml` (collected with **Config backup** on): the tunnel networks of its OpenVPN servers, the tunnel addresses of its WireGuard instances and its IPsec mobile pools. |
| **Cato** | A network range in a site's configuration (its range settings and Wi-Fi SSID subnets), or a range Cato hands remote users (a VPN pool): a range of the dynamic IP allocation policy, or the account's default remote user range (entered in the source's settings; Cato's default `10.41.0.0/16` is assumed when it is empty, see [Cato topology](cato-topology.md#ipam)). A range a site only presents, listed by Cato's range lookup but not in the site's configuration, is not a subnet. For a site whose configuration was not read (**Site and network configuration** off, a site past the 250-site cap, or a refused query), every range of the lookup is listed. |
| **Appgate SDP** | A network range configured for a site (its network subnets and the networks of its Gateways' interfaces), or a network of an IP pool the clients get their tunnel address from (a VPN pool). |
| **F5 BIG-IP** | A connected subnet of a self IP on the [active appliance](f5-big-ip.md#topology-map-and-path-trace). Static routes do not make the appliance a holder. |
| **Cisco Catalyst SD-WAN** (`cisco_sdwan`) | [Connected service subnets](cisco-sdwan.md#topology-map-and-path-trace) on a WAN edge. A remote route learned across the fabric does not make this edge a holder. |
| **Plexus** | A subnet an admin defined in Plexus with **+ Define Subnet**. |
| **NetBox**, **phpIPAM**, **Infoblox** | A prefix synced from that external IPAM system. |

A subnet with one badge is found in that source and in no other. A subnet
with several is held by each of them, for example **On-prem** and
**NetBox** for a range a core switch is the gateway of and NetBox lists.

Only configured address space is a subnet. A range that something only
refers to is never one:

- [Cisco ACI](cisco-aci.md#topology-map-and-path-trace) uses learned
  addresses and external security prefixes for path tracing. Neither
  establishes subnet ownership in IPAM.
- Of a cloud account only networks (a VPC, a VNet) and their subnets are
  listed, each with every range it holds (IPv4 and IPv6), not the
  destination of a route or a rule of a security group or of a network ACL.
- Of a topology collection, static routes, the subnets behind a VPN peer
  and local networks that are only advertised into a VPN are not listed.
  They stay available to the Topology search and Path Mode.
- A /32 or /128 (a loopback, a tunnel interface, a single-address range)
  is an address, not a subnet, on an inventory device and in a topology
  collection alike.

An inventory host does not hold a subnet. Its address is counted as an
address in use in the most specific subnet that contains it, in its VRF. A
host address stored with its prefix (`192.0.2.10/26`) names its subnet. A
host that no subnet holds is counted in the line above the subnet list
("3 inventory hosts are in no known subnet"); tick **Include Inferred
Subnets** to list a guessed /24 (IPv6: /64) for such hosts.

On-prem subnets need a configuration backup of the gateway device: the
interface addresses are read when a backup is stored. See
[Configuration backups](config-backups-and-drift.md).

A subnet is identified by its CIDR and its VRF. The same range in two VRFs
is two rows.

## Filter the list

The controls at the top of the page:

- **Source** picks what the list and the export cover:
  - **All sources** lists every subnet.
  - Under **Sources**, a holder such as **On-prem**, **AWS**, **Meraki**,
    **Cato** or **NetBox** lists the subnets that holder has (each with its
    number of subnets). Tick **Only there** for the subnets that source
    holds alone, for example the ranges Meraki has that no other source
    knows.
  - Under **Inventory groups**, a group lists only the subnets that hold
    hosts or device interfaces of that group, and counts only its hosts in
    them. Each subnet still names its other holders, so you see whether a
    cloud or a site has the range too.
- **Include Cloud CIDRs** and **Include Topology Subnets** add or remove
  those sources.
- **Include Inferred Subnets** (off by default) adds a guessed /24 or /64
  for inventory hosts that no subnet holds.
- **Filter** narrows the list by tag and custom field value. See
  [Custom fields and tags](custom-fields-and-tags.md).
- **Refresh** reloads every panel on the page.

**Reach**, beside the search box, lists only the subnets a site or a cloud
network holds with one reach: **Routed** (advertised into the site-to-site
VPN, so the rest of the network routes to it), **Local** (kept at the
site), **VPN NAT** or **Unknown**, each with its number of subnets. A range
that is local at some sites and routed at another is in both lists. The
choice is offered once a site or a cloud network holds a subnet of the
source. See [Reach rules](#reach-rules).

The search box above the subnet list narrows it as you type:

- An address, such as `192.0.2.10` or `2001:db8::10`, finds every subnet
  that contains it.
- A range finds the subnets inside it and the ones around it. Write it as
  a CIDR (`192.0.2.0/23`), as a first and last address (`192.0.2.10-192.0.2.50`,
  or `192.0.2.10-50` within one /24), or as the leading octets of an IPv4
  address (`192.0.2` for that /24, `198.51.` for that /16). So a part of a
  large range, such as one /24 of a /16 VPN pool, finds the pool.
- Other text is split into words, and each word must appear in the subnet,
  its VRF, VLANs (`vlan 10`), inventory groups, holders (`aws`, `meraki`,
  `on-prem`), previewed host, cloud resource and site names, or tags.
  Leading octets also match as text.

When the search names a part of the subnet you then select, the drilldown
opens with its address filter set to that part: see
[Inspect a subnet](#inspect-a-subnet).

Host names are searched only within each subnet's preview, so a host beyond
the preview is not found. The device page links its subnet here, already
searched (`/ipam?q=<subnet>`).

Select a **Subnet**, **Capacity** or **Groups** header to sort the list.
Subnets sort by address (IPv4 first); **Capacity** sorts by percent used,
fullest first. The list shows 200 rows at a time; **Show more** adds the
next 200.

## Export the subnets to Excel

Select **Export to Excel** at the top of the page. The download is an Excel
workbook (`ipam-subnets-<date>-<time>.xlsx`) in the layout of the other
Plexus workbooks: a grey sheet, a header row that stays in view, a filter on
every column and columns as wide as their text. On every tab every other row
is shaded a lighter grey, so a long sheet is easier to read across. The
shading follows the rows in view: it still alternates after you sort or
filter a column. On a sheet of more than 1,000 rows the count of rows in
view starts again every 1,000 rows, which keeps a long sheet quick to scroll
and filter; under a filter, two rows next to each other can share a shade
at such a point.

- **Subnets** has one row per subnet and VRF, by address: the VLANs, **Used
  by**, the description, IP version, prefix length, the total and usable
  addresses, **Allocated**, **Seen**, **Unrecorded** and **In use** (see
  [Addresses seen on the network](#addresses-seen-on-the-network)), the
  reserved and available addresses, the percent used, the
  inventory groups and host count, every cloud resource and every topology
  site that holds the range (the page previews three), the IPAM sources with
  their status and site, the external allocations, the overlaps, the
  **Reach** of the sites and VPCs that hold the range ("local at 38, routed
  at 2"; see [Overlapping ranges](#overlapping-ranges)), the tags,
  and one column per custom field. A cell lists 50 names at most and then
  says how many more there are.
- **Summary** says when the export was made, what it covers, the counts
  of the tiles (overlapping ranges, VPN conflicts, shadowed ranges, and the
  shared local ranges and ranges inside cloud networks that are not
  findings), the addresses seen in the
  last 7 days and how many of them nothing records. It has one line per
  source, **Subnets held by Meraki** and so on, with the number of exported
  subnets that source holds.
- **One sheet per source** follows: **On-prem**, **Meraki**, **Cato**,
  **AWS**, **Plexus**, **NetBox** and so on, by name, as the **Used by**
  column names them. Each has the columns of **Subnets** and the rows of the
  subnets that source holds, by address. A subnet several sources hold is on
  the sheet of each of them, a subnet nobody holds is on **Subnets** only,
  and a source that holds none of the exported subnets has no sheet. Excel
  allows 31 characters in a sheet name and no two alike, so a longer name is
  cut and a repeated one ends in `(2)`. Excel keeps the name **History** for
  itself, so a source of that name has the sheet **History_**.

The source sheets hold the subnets of the **Subnets** sheet and no other.
With a **Source** picked, a subnet that source shares with another is also
on the other's sheet, which then lists only the shared subnets, not all that
the other source holds.

The export covers the **Source** (with **Only there**), **Include Cloud
CIDRs**, **Include Topology Subnets** and **Include Inferred Subnets**
choices, and the **Summary** sheet names them. The search box, **Reach**,
**Filter** and the summary tiles do not narrow it.

## Define a subnet

1. Select **+ Define Subnet**.
2. Enter the **CIDR**, for example `198.51.100.0/24`. Optionally add a
   **Description** (255 characters at most) and a **VRF** (120 characters at
   most).
3. Select **Add Subnet**.

The subnet is stored in the built-in source named "Plexus (Built-in)" and
shows with the **Plexus** badge. A VRF name that has no VRF record yet gets one.

**Namespace** (optional) picks the namespace the subnet goes to. Left empty,
it is the VRF's namespace, or **Global** for no VRF. The same subnet may be
defined once per namespace and VRF: defining it again in the same namespace
and VRF is refused, in another VRF or namespace it is a second subnet.

### Take the next free block of a range

To let Plexus pick the subnet, choose **Next free block in a range** at the
top of the dialog:

1. Enter the **Parent range**, for example `198.51.100.0/22`, and the
   **Prefix length** of the block you need (empty: the suggested length shown
   in the box, a `/24` or IPv6 `/64` in a larger range).
2. Pick the **VRF** and **Namespace**: the subnets IPAM knows in that VRF
   and namespace take space in the range; those of another VRF or namespace
   do not. The dialog shows the next free block and the few after it.
3. Select **Add Next Free Subnet**. Plexus takes the first block still free
   at that moment and defines it like a typed CIDR (same badge, source,
   rules and checks). The dialog stays open and names the subnet it defined,
   so you can take the next one.

A subnet IPAM knows is any row the list can show: device interface subnets,
host addresses with a stated prefix, Plexus and external IPAM prefixes,
vendor topology subnets, and cloud VPCs, VNets and subnets. The parent
range itself, and a larger subnet that holds it, is the space the blocks are
carved from, not a block in the way. Blocks are aligned to their length: a
free `/26` starts at `.0`, `.64`, `.128` or `.192`. Reservations and
allocations do not matter: they lie inside subnets, and a block is free when
no subnet overlaps it. Everyone with IPAM access sees the free blocks; only
admins define them. A user who is not an admin has **Next Free Block** in
place of **+ Define Subnet**: it opens the same lookup (parent range, prefix
length, VRF and namespace) with the free blocks and nothing to define them
with.

## Namespaces

A namespace groups VRFs and prefixes so the same address space can exist
more than once, for example a lab that reuses production ranges. Every VRF
and prefix that existed before namespaces is in **Global**, the default
namespace, which cannot be deleted; nothing about them changed.

- A VRF record is in one namespace, and its prefixes follow it: a subnet
  of a VRF must be in the VRF's namespace. Move the VRF (edit it on the
  **VRFs** tab) to move them together.
- A prefix is unique per namespace and VRF.
- A namespace that holds a VRF or a prefix cannot be deleted.

The **Namespaces** tab lists them with their VRF and prefix counts.

## Aggregates and RIRs

An aggregate is a top-level block of address space, such as the
`198.51.100.0/24` an organisation was given, with the RIR that allocated
it (a regional internet registry, or a private allocator such as
RFC 1918) and the date it was added. Aggregates do not overlap. A RIR with
aggregates cannot be deleted.

The **Aggregates** tab lists each aggregate with how many subnets are
inside it and its **utilization**: the share of its addresses the subnets
IPAM knows cover (every source the subnet list has: interfaces, host
prefixes, Plexus and external IPAM prefixes, topology and cloud subnets, of
every VRF and namespace), overlapping subnets counted once. A subnet's
drill-down names the aggregate that holds it.

Select an aggregate to see its usage, the Plexus and external IPAM prefixes
inside it, and **Next free subnet**: choose a **Prefix length** to see the
first free blocks of that length. In an aggregate every subnet inside it
takes space, of any VRF or namespace, so the free blocks are exactly the
addresses its utilization does not count. An admin can enter a **VRF** and
**Description** and select **Define next free /N** to define the first one
as a Plexus subnet in one step. Reservations and allocations do not matter
(see [Take the next free block of a range](#take-the-next-free-block-of-a-range)).

## Reach rules

The **reach** of a range a site holds says whether other sites get to it:

| Reach | Meaning |
|---|---|
| **Routed** | The site advertises the range into the site-to-site VPN; other sites route to it. |
| **Local** | The range stays at the site; no other site reaches it. |
| **VPN NAT** | The site advertises the range into the VPN under a translated range (VPN subnet translation). Only the platform reports it. |
| **Unknown** | Nothing says. |

Branches built from one template reuse the same VLANs and subnets at every
site. Those ranges overlap by design while each stays local; IPAM reads the
reach of each side to tell them from a range that is really advertised from
two places.

The platform's own report wins: where it says whether a site advertises a
range into the VPN (a Meraki network's site-to-site VPN settings), that is
the range's reach, whatever a rule says. A **reach rule** fills in where the
platform says nothing: firewall ranges, VPN address pools, sites whose VPN
settings were not collected, and cloud networks (VPCs and VNets), whose
reach no cloud account reports. A site range that overlaps a VPC or VNet is
**Overlap** until a rule sets the network's reach (and the site's, when the
platform does not report it).

For a Meraki network the reach comes from its site-to-site VPN, hub or
spoke alike: the local networks of its VPN settings, each in or out of the
VPN, and the subnets its VPN status reports exported (see
[Meraki topology](meraki-topology.md#ipam)):

- A VLAN, a single LAN, a static route or a switch SVI takes the VPN
  setting of the most specific of those local networks that holds it. The
  SVI `192.0.2.64/26` of an L3 switch is routed when the appliance
  advertises a static route for `192.0.2.0/24`; a VLAN left out of the VPN
  stays local inside a larger network that is advertised.
- A range none of them holds is local: the site does not advertise it. A
  static route none of them holds keeps its own **In VPN** setting.
- A network with site-to-site VPN off advertises nothing: every range it
  holds is local. This is read at the next Topology collection.
- A network with no local networks to read (its VPN settings were not
  collected and its VPN status lists none) has no reach from the platform
  (**Unknown** until a rule sets it).

The subnet list shows the reach as a badge under the subnet: **Routed**,
**Local** or **VPN NAT** for a range one site or cloud network holds (none
while it is unknown), and the count of each reach for a range several
hold. **Reach** above the list keeps the subnets of one reach (see
[Filter the list](#filter-the-list)).

A rule names a subnet, **Every site**, one site or one cloud network, and
the reach (**Local** or **Routed**):

- A rule covers its subnet and every range inside it, so one rule on the
  template's larger range (`192.0.2.0/24`) covers every VLAN in it
  (`192.0.2.0/26`, `192.0.2.64/26` ...).
- A rule for every site is the template default; a rule naming a site is
  that site's exception. Of the rules that cover a range, one naming the
  site wins over one for every site, then the one with the most specific
  subnet. A cloud network counts as a site here, so a rule for every site
  covers its ranges too.
- A rule for a cloud network covers the network's own ranges inside its
  subnet: to set the reach of the VNet `198.51.100.0/24`, name that range
  or a larger one, not one of its subnets. (A GCP network's ranges are
  those of its subnets.)
- One rule per subnet and site.

For example, `192.0.2.0/24` **Local** for every site and `192.0.2.64/26`
**Routed** at Branch 7 make `192.0.2.64/26` routed at Branch 7 and every
other range of the `/24` local at every site.

The **Reach rules** tab lists the rules with their subnet, site, reach and
note. An admin selects **Add reach rule** and enters:

- **Subnet**: a network in CIDR form. Host bits are dropped
  (`192.0.2.5/24` is saved as `192.0.2.0/24`); one address (a `/32` or
  `/128`) is refused.
- **Site**: **Every site**, a site of the latest Topology collections
  (Meraki networks, Cato sites, firewalls ...), or, under **Cloud
  networks**, a VPC or VNet of the latest cloud discoveries, with its
  account's name. The rule keeps the name from when it was saved, and a site
  or network that is no longer listed keeps its rules.
- **Reach**: **Local** or **Routed**.
- **Note** (optional).

**Edit** changes a rule; **Delete** asks first, naming the rule. Seeing the
rules needs the `ipam` feature; adding, changing and deleting them needs an
admin. An account limited to selected inventory groups sees only the rules
for every site: topology sites and cloud networks belong to no inventory
group, and the subnet list leaves their subnets out for such an account too.

### Edit a subnet

Admins can change the **Description**, **Site** and **VLAN** of a subnet
defined in Plexus. In the drill-down, under **Prefix records**, select
**Edit subnet** on its Plexus record, change the text and select **Save
changes**. An empty box clears the value. Site and VLAN are free text: they
do not link to a site or a VLAN record. The CIDR and VRF cannot be changed
(delete the subnet and define it again). A subnet of an external source has
no **Edit subnet** button, because its next sync would undo the change:
change it in that system.

### Delete a subnet

Admins can delete a subnet defined in Plexus. In the drill-down, under
**Prefix records**, select **Delete subnet** on its Plexus record and
confirm; the dialog names the subnet. Its IP allocations and reserved ranges
stay, and the subnet stays in the list while a device, a cloud account or
another source still holds it. A subnet of an external source has no
**Delete subnet** button, because its next sync would bring it back: delete
it in that system.

## Inspect a subnet

Select **Drilldown** on a row. The **Subnet Drilldown** panel on the right
shows that subnet in the row's VRF. The list has the same range once per
VRF, and each drill-down lists only the inventory hosts, local and external
allocations, device interface addresses and ARP sightings of its VRF; a
DHCP lease, a Meraki client and a cloud resource have no VRF and show only
in the drill-down without a VRF (the global table). Reserved ranges have no VRF: a range reserved in the
subnet holds its addresses in every VRF's drill-down.

- The VRF under the subnet ("VRF blue", or "No VRF"), the usable address
  count, and tiles for **Available**, **In use** (with
  the allocated count under it), **Seen** (with how many of them nothing
  records), **Reserved** and **Utilized**: the in-use share of the usable
  addresses.
- **Tags and Custom Fields** for the subnet. Admins see an **Edit** button.
- **Available Address Preview**: the first 20 free addresses. An address
  seen on the network is not free, nor one that next-IP allocation handed
  out in this VRF and nobody has confirmed yet (until its hold expires), nor
  one a device interface has (the **Interface addresses** list below). In
  the global table, nor is an address in the dynamic range of an enabled
  [DHCP server](#dhcp-servers), leased or not; the **Available** tile still
  counts the unleased ones.
- **Reserved Ranges**: each range, its size and its reason.
- **Allocations**: every address in use, from inventory hosts, local
  allocations, external IPAM allocations and addresses seen on the network
  that nothing records. Each one shows a badge for its source (`inventory`,
  `local`, `external` or `seen`) and a **Reserved** badge when it is inside
  a reserved range. A line "On ..." names the device interfaces that carry
  the address. An address seen in the last 7 days has a line such as
  "Seen 2h ago · MAC 00:00:5e:00:53:04 · On access-sw-01 Gi1/0/4 (VLAN 10)":
  when it was last seen, "(DHCP lease)" when only a lease reported it,
  "(Meraki client)" when only a Meraki collection's client list had it,
  the cloud resource that holds it when a cloud discovery found one
  ("Seen 2h ago (AWS instance web-01)", "(Azure VM app-01)", "(GCP
  instance db-01)", "(AWS network interface eni-0abc)"), and, for users
  who also have the `mac-tracking` feature, its MAC address and the switch
  port that MAC was last learned on. When no inventory
  switch learned the MAC, an address a Meraki client list had names the
  Meraki device and port Meraki last saw the client on instead: "On
  branch-ms-01 port 5 (VLAN 10)", or "On office-ap SSID Example-Guest" for
  a wireless client. A cloud resource gives no port; its MAC is the cloud
  interface's when nothing else saw the address. A row only seen on the
  network is named by its DHCP lease, else by the name the Meraki client
  reports, else by the cloud resource that holds it. An address a topology
  collection reported names its holder instead, such as
  "Seen 2h ago (Cato remote user alex@example.com)", "(Appgate SDP remote
  user dana.reyes)", "(Cato known host)", "(Cato static host)" or
  "(Cato static IP allocation alex@example.com)":
  the row's name is the user's device, the line names the user. Each row has a **History**
  button: see [Address history](#address-history). The filter box above
  the list narrows it: an address, a CIDR, a first-last range
  (`192.0.2.10-50`) or leading octets (`192.0.2`) keep the addresses inside
  it, and other words match the address, names, group, description, source
  and the "Seen" line, so a user's name finds the address they hold. The
  heading counts the rows shown ("Allocations (12 of 340)").
- **Interface addresses**: device interface addresses in the subnet that no
  allocation lists.
- **Utilization trend**: the subnet's use over time, from its utilization
  snapshots. See [Utilization trend](#utilization-trend).
- **Prefix records**: the prefix records of the subnet in this VRF, of
  Plexus and of each external IPAM source, with their description, site,
  VLAN and tenant. Admins can [edit](#edit-a-subnet) a Plexus one.
- **Cloud Resources**: the cloud networks and subnets that hold exactly
  this range, such as "AWS VPC prod-core-vpc (Prod)": the provider, VPC,
  VNet or subnet, its name and its account. Any range of one counts (a
  secondary CIDR block, another address prefix, an IPv6 range), as in the
  list. Not shown in a named VRF, nor to a user limited to inventory
  groups.
- The aggregate that holds the subnet and how much of it is used, under
  the address counts.

### Reserve a range

1. In the drill-down, select **+ Add Reservation**.
2. Enter the **Start IP**. The **End IP** is optional; without it the range
   is one address. Enter a **Reason** (default "Reserved range").
3. Select **Reserve**.

To delete a reservation, select its delete button and confirm.

### Record an allocation

1. In the drill-down, select **+ Add IP Allocation**.
2. Enter the **IP Address**. It must be inside the subnet. Optionally add a
   **Hostname / Label** and a **Description**.
3. Select **Add Allocation**.

The allocation is stored in the built-in source with the status `active`,
in the drill-down's VRF, and the address is added to the address history
of that VRF. An address can be allocated once per VRF: the same address in
another VRF's drill-down is a second allocation, and adding it again in the
same VRF is refused ("... is already allocated"). The address is stored in
its canonical form, so `2001:DB8::0A` and `2001:db8::a` are one address.
Allocations added before
Plexus kept their VRF have none and are listed in the drill-down without a
VRF.

To remove a local allocation, select the **✕** button (**Remove local
allocation**) on its row and confirm **Remove**. Only rows with the `local`
badge have it: inventory hosts, external IPAM allocations and seen
addresses are removed at their source. The address history records when
the allocation ended.

### Change an allocation

Admins can change the host name and description of a local allocation on the
drill-down: select **Edit** on its row (only rows with the `local` badge have
it), change the **Hostname / Label** or **Description**, and select **Save
changes**. **Cancel** keeps the row as it was. A save that a validation rule
refuses keeps the form open with the reason, and nothing is saved. The address
does not change, so its history stays.

The API does the same with `PATCH /api/ipam/allocations/{allocation_id}`, admins
only. Send `hostname`, `description`, `tenant_id` or several of
them: a field left out stays as it is, `""` clears a host name or
description, and `"tenant_id": null` clears the tenant. A new host name is
added to the [address history](#address-history). A `hostname` is 255
characters at most, as in a CSV import, here and when the API adds an
allocation or takes the next free address; a longer one gets `422` and
saves nothing.

An allocation of an external IPAM source takes only `tenant_id`: a request
with `hostname` or `description` gets `400` and saves nothing, since the
source's next sync would undo the change. Change them in that source.

### Find allocations to reclaim

The **Possibly unused** card on the **Subnets** tab lists them: address, host
name, subnet, VRF, when it was allocated and when it was last seen (**No
record**: no sighting is stored). Choose how long an address must have gone
unseen under **Not seen for**; the choices stop at the limit below. A note says
how many subnets were left out because nothing was seen in them. Admins can
**Remove** one allocation at a time, after confirming the address. There is no
bulk removal.

`GET /api/ipam/reclaimable?days=30` lists the local allocations that may be free
to reclaim: recorded more than `days` days ago, while no source has
[seen the address](#addresses-seen-on-the-network) in that time and no
inventory host, device interface or recorded virtual machine has it. Interface
addresses come from a device's stored configuration and from what discovery
read over SNMP. A virtual machine counts by its primary IPv4 and IPv6 address
and by the addresses of its interfaces.

**This is a hint, not proof that an address is free.** A device that is
switched off, answers only now and then, or is somewhere Plexus does not look
is listed too. Check with the owner before you remove an allocation.

Each of `allocations` has its `id`, `address`, `subnet`, `vrf_name`, `hostname`,
`description`, `tenant_id`, `allocated_at` and `last_seen` (UTC). `total` counts
them. `last_seen` is the newest older sighting still stored, or `null`; for users
limited to some inventory groups or tenants, only one by their own devices.
Allocations from external IPAM sources are never listed.

- **Silent subnets are left out.** When nothing at all was seen in the subnet
  and VRF an allocation is recorded in, Plexus may have no view of it, so its
  allocations are not listed. `silent_subnets` is how many subnets were left
  out for this reason.
- **`days` has a limit.** It can be 1 to 30 (`max_days` in the answer), since
  the MAC tracking cleanup (`POST /api/mac-tracking/cleanup`) removes Meraki
  clients not seen for 30 days by default. After a cleanup that kept fewer
  days, the limit drops to what is left and grows back day by day. More days than that
  gets `400` with the limit. Left out, `days` is 30, or the limit when that is
  less.
- **Leases and cloud resources are known only as of the last sync**
  (`current_only` in the answer): a DHCP lease that ended, or a cloud resource
  that was deleted, before that leaves no trace, even within `days`. What a
  device saw is also forgotten when the device is removed from the inventory,
  and a Meraki client that changes its address loses the old one.
- **VRFs.** An address in use in another VRF does not count, unless the VRF of
  either record is blank: then the allocation is not listed. An interface
  address read over SNMP has no VRF.

Users limited to some inventory groups or tenants get the allocations of their
tenants. Whether an address is in use is judged by every device and source,
also those they cannot see, so an address in use elsewhere is not listed as
free. The answer does not say what uses it.

### Take the next free address

1. In the drill-down, under **Allocations**, select **Take next free IP**.
2. Optionally enter a **Host name** and a **Description**, then select
   **Take address**.
3. Plexus shows the first free address of the subnet in the drill-down's
   VRF and holds it for 15 minutes, so nobody else is handed it. An address
   a device interface has in that VRF is passed over, also when no host or
   allocation records it.
4. Select **Allocate** to record it as a local allocation, or **Give back**
   to free it again.

**Held Addresses**, under **Allocations**, lists the addresses being held in
the drill-down's subnet and VRF: the address, host name, who took it and when
the hold runs out. Admins can **Allocate** or **Give back** each one, so a hold
is not lost when you close the drill-down. The list is hidden when nothing is
held.

When the subnet has no free address, or the allocation is refused (the hold
ran out, or the address is already allocated), the server's message says so.
An address you neither allocate nor give back stays under **Held Addresses**
until the hold runs out, which frees it. **Take next free IP** is shown to
admins only, and not for a /32 or /128. It uses the next-IP routes of the
[API](#api).

### Address history

Select **History** on an address row. The dialog lists who held the
address, newest first:

- **Host name**: the inventory host or the allocation's hostname.
- **Source**: **Inventory host** or **Local allocation** (with the admin
  who added it).
- **Status**: **Current** while the address is held, **Ended** after.
- **From** and **Until**, and a **Note** such as "host removed".

The history is read in the row's VRF: the VRF of the host or allocation,
or the subnet's VRF for a seen address. Select a host name to list every
address that host name has had, with its VRF; select an address there to
open its history, and **← Back to ...** to return.

To find who held the address at a moment, enter a date and time (your
local time) in **Who held it at** and select **Look up**. The answer names
the holder then, or says nobody held it.

Plexus records history when an inventory host gets, changes or loses its
address and when a local allocation is added, removed or given a new host
name. Addresses from
external IPAM sources, cloud and topology collections, and seen addresses
have no history of their own.

### Utilization trend

The **Utilization trend** section draws the in-use percent of the subnet's
utilization snapshots (in the subnet's VRF) as a line over time, from the
second snapshot on: the used addresses (inventory hosts, allocations and
addresses seen on the network, each once) of the usable ones, the figure
the subnet list shows. Under it is the latest snapshot as text: when it was
taken, the percent in use, and the used, reserved, pending and free counts
of the usable addresses. It reads the latest 500 snapshots.

The next line is the [forecast](#forecast): when the subnet reaches the
critical threshold (for example "Reaches 90% in about 13 days"), "Not
filling" when its use is flat, falling or no higher than a week ago, or
that it needs two weeks of snapshots in the last 30 days. An open
[fill alert](#fill-alerts) shows as a badge next
to the heading, with its level, since when and why.

Plexus takes snapshots on the schedule set under
[Utilization snapshots and fill alerts](#utilization-snapshots-and-fill-alerts)
(every 24 hours by default); the section says how often. Admins can also
select **Take snapshot** to record the subnet's use now; the trend
refreshes. Without a snapshot the section says "No snapshots yet."

## Read the subnet list

| Column | Meaning |
|---|---|
| **Subnet** | The CIDR, IP version, prefix length and address count. Badges show tags, the VRF, VLAN ids, the number of overlap findings (**2 overlaps**), the reach of a range one site or VPC holds (**Routed**, **Local** or **VPN NAT**; none while it is unknown) and, for a range several sites or VPCs hold, their reach (**local at 38 · routed at 2**); click the overlaps badge or the reach counts to see them in [Overlapping ranges](#overlapping-ranges), or a VLAN badge to open that VLAN on the **VLANs** tab. |
| **Capacity** | Addresses in use and available; then allocated, seen, unrecorded and reserved; and the percent used with a bar: amber from 75%, red from 90%. |
| **Groups** | Inventory groups with hosts in the subnet. |
| **Used by** | Who holds the subnet (see above). |
| **Preview** | The gateways (device and interface, such as `core-sw-01 (Vlan10)`), a few host names, cloud resources, sites, external sources and free addresses. |

In the list, **allocated** counts the distinct inventory host addresses in
the subnet, **seen** the addresses seen on the network and **unrecorded**
those of them that nothing records (see below). **In use** is the
inventory host addresses, the IPAM allocations, the device interface
addresses and the seen addresses together, each address once; the percent used is its share of the usable
addresses. Usable addresses leave out the network and broadcast addresses
for prefixes shorter than /31. Available is usable minus reserved minus the
in-use addresses outside the reserved ranges. The drill-down of a row
counts in use, seen, unrecorded, reserved and available the same way, in
the row's VRF, so its tiles match the row (a host or seen address of a
more specific subnet aside: the list counts it in that subnet only). The
allocated count under its **In use** tile is the inventory host and
allocation addresses outside the reserved ranges.

AI clients read the same list, fullest first, from the read-only MCP tool
`ipam_subnets` (a token with the `ipam` category): each subnet with its
VRF, who holds it, the addresses in use and free and the percent used,
filtered by text, holder or a minimum percent. See
[AI access](ai-access.md#tool-reference).

### Addresses seen on the network

An address is **seen** when, in the last 7 days, an inventory device's ARP
table had it (or, for IPv6, its NDP table: OPNsense collections read both),
a DHCP server reported a lease that holds it, Meraki last saw a client
with it, or a cloud discovery found a cloud resource that holds it. A lease
that is free,
expired, released or a failover peer's backup holds nothing. The ARP tables
come from MAC tracking collections (IPv4) and OPNsense collections (ARP and
NDP), the leases from the [DHCP servers](#dhcp-servers) sync and from the
OPNsense, Cato, Appgate SDP, Cisco FMC, Palo Alto Panorama and Meraki
collections. A Cato collection's leases are the addresses it found in use:
the connected remote users' VPN IPs inside a VPN pool, the SDP static IP
allocations and each site's known and static hosts (see
[Cato topology](cato-topology.md#addresses-in-use-in-ipam)). An Appgate
SDP, Cisco FMC or Palo Alto Panorama collection's leases are the tunnel
addresses of the connected remote access users, in a VPN pool or not
(Appgate's tunnel IPs, the assigned addresses of FMC's remote access VPN
sessions, GlobalProtect's virtual IPs); a Meraki collection's are the
online clients whose address lies in a client VPN pool of their network.
See the [Appgate](appgate-topology.md#addresses-in-use-in-ipam),
[FMC](fmc-topology.md#addresses-in-use-in-ipam),
[Panorama](panorama-topology.md#addresses-in-use-in-ipam) and
[Meraki](meraki-topology.md#addresses-in-use-in-ipam) guides. The VPN
clients of an OPNsense firewall are not seen yet: its collection stores no
lease for them, and a tunnel client is in no ARP table. Plexus does not
read the NDP tables of other devices yet, so their IPv6 neighbours are not
seen.

Meraki clients: every Meraki collection with the **Clients (MAC / IP)**
option (on by default) stores the clients Meraki saw in each network (MAC,
IPv4 address, global IPv6 address, VLAN, switchport or SSID, the client's
name and the Meraki device it was last seen on; see
[MAC addresses](meraki-topology.md#mac-addresses)). A client's addresses
count as seen for 7 days after the time Meraki last saw it, whatever its
status, so a Meraki VLAN's subnet counts the addresses its clients use even
when no inventory device's ARP table holds them. A dual-stack client's IPv4
and IPv6 addresses are two seen addresses, each in its own subnet, with the
same name, MAC and device; a client with only an IPv6 address counts too.
Its link-local address is not stored, and Meraki reports one IPv6 address
per client, so its other ones (temporary privacy addresses, for example)
are not seen. The same address in several Meraki
networks or organizations (reused private ranges) is one seen address; the
client Meraki saw last names it. An address an ARP or NDP table and a
Meraki client both had, in any spelling (`2001:db8::10` and
`2001:DB8:0:0:0:0:0:10`), is one seen address too.

Cloud resources: every AWS, Azure and GCP account discovery stores the
resources it found (see [Cloud Visibility](cloud-visibility.md)). The
private addresses of the ones that hold an address count as seen for 7 days
after the discovery that last found them, whatever their state (a stopped
instance keeps its private address): an instance's or VM's addresses and
those of each of its network interfaces, a network interface of its own,
a NAT gateway, an Azure Firewall, a load balancer, a VPC or private
endpoint, and the private endpoints of a managed service that reports
an address (an EFS or FSx file system, an MSK or Redshift cluster, a
Cloud SQL or Memorystore instance, an Azure application gateway, a GCP
Private Service Connect endpoint...); a service that reports only a DNS
name (RDS, ElastiCache, OpenSearch) adds none. So a
cloud subnet's in-use count and its [fill alerts](#fill-alerts)
follow the addresses its resources use. Never counted: a public address, a
range (a GCP alias IP range), a subnet's gateway or the addresses the
provider keeps for itself, an on-premises peer's address, and an IPv6
link-local address. The same address in several accounts (reused private
ranges) is one seen address; the resource discovered last names it. An
address an ARP table and a cloud resource both had is one seen address,
named by the resource, with the ARP table's MAC.

A seen address counts in the most specific subnet that holds it, in the VRF
of the ARP table that had it, as an inventory host does. A lease, a
Meraki client and a cloud resource have no VRF and count in the global
table, whether or not the list shows the cloud subnets. An address no
subnet holds (an IPv6 link-local address, for example) is not counted.

A seen address is **unrecorded** when no inventory host, device interface
or IPAM allocation has it and no reserved range holds it: a device that is
on the network but not in any record.

Users limited to some inventory groups see the addresses their groups'
devices saw, and no DHCP lease, Meraki client or cloud resource.

The tiles at the top of the page. Click one to go to what it counts:

| Tile | Meaning | Click |
|---|---|---|
| **Tracked Hosts** | Inventory hosts with an address. | Opens the Inventory page. |
| **Total Subnets** | All subnet rows. | Lists every subnet. |
| **Cloud CIDRs**, **Topology Subnets**, **External Subnets**, **On-prem Subnets**, **Local Subnets** | Subnets from each source. | Lists only that source's subnets. |
| **Duplicate IPs** (red) | Addresses used by hosts in more than one inventory group in the same VRF. | Scrolls to **Duplicate IP Conflicts**. |
| **External Allocations** | Allocations synced from external sources. | Lists the subnets that hold them. |
| **Inventory / Cloud Overlaps** (yellow) | Cloud CIDRs that inventory hosts or a device interface are in too. | Lists those subnets. |
| **Overlapping Ranges** | Overlap findings: VPN conflicts, shadowed ranges and overlaps. Ranges every site keeps local, and site ranges in a VPC or VNet that are no finding, are not counted. Red when one is a VPN conflict. | Scrolls to **Overlapping Ranges** with every finding. |

A tile that narrows the list names the kind above it; **Show all** lists
every subnet again. The search box and filters still apply.

### Overlapping ranges

The **Overlapping Ranges** panel lists the ranges that two or more sites, or
a site and a VPC or VNet, both hold, by the reach of each holder (see
[Reach rules](#reach-rules)): **routed** when the site advertises the range
into the site-to-site VPN, **local** when it keeps it at the site, **VPN
NAT** when it keeps it local and advertises a translated range in its
place, **unknown** when nothing says. A reach rule sets the reach where the
platform reports none.

Branches built from one template hold the same ranges by design: the same
VLAN 10 range at 40 sites is one entry, not a pair for every two sites.
Each range several holders share is one row with its kind, the reach of
its holders (**local at 38 · routed at 2**), a sentence saying what it
means, and **Holders** to list each holder with its reach (a VPN NAT
holder names its translated range). The kinds, the first that applies:

| Kind | When | Means |
|---|---|---|
| **VPN conflict** (red) | Two or more holders advertise the range into the VPN. | Traffic for the range reaches only one of them. |
| **Shadowed** (yellow) | One holder advertises it and others keep it local. | The sites that keep it local route it to themselves and can't reach the advertised range. |
| **Overlap** (yellow) | The reach of a holder is unknown. | Plexus can't tell whether the reuse is safe; a reach rule settles it. |
| **Shared local** (grey) | Every holder keeps it local (or translates it with VPN NAT). | Template reuse, not a finding. |

After those rows come the ranges inside another holder's range (a
site's `/26` inside another site's `/24`, or a VPC's `/16`: see below),
each pair with the same kinds: both advertised is a **VPN conflict**, one
advertised and one local is **Shadowed**, an unknown reach is an
**Overlap**, and two local ranges are not listed. The panel lists at most
500 such pairs, VPN conflicts first, then shadowed, then overlaps, so the
cap never hides a conflict.

**Cloud networks and their subnets.** The range of a VPC or VNet is
address space; its subnets are what uses it. A site's range inside a VPC
or VNet (each of its ranges: every address prefix of an Azure VNet, every
CIDR block of an AWS VPC, IPv4 and IPv6) is compared with the subnets of
that network (an AWS subnet's VPC, an Azure subnet's VNet). A GCP VPC
network has no range of its own: its ranges are those of its subnets, each
subnet's primary range, its secondary ranges and its IPv6 range, so a
site's range is compared with a GCP network only where one of its subnets
uses the addresses:

| The site's range | Listed as |
|---|---|
| The site **sits in** the network: every LAN range it holds lies inside the network (its VPN pools and VPN NAT ranges aside), as for a Cato vSocket or Appgate site there, whose ranges are the network's subnets. | Not a finding: "198.51.100.0/26 at Site A sits in VNet hub · cloud subnet app". |
| The site does not sit in it and the range overlaps a subnet of the network. | A finding of the kinds above, naming the subnet: "Uses the addresses of cloud subnet app (198.51.100.0/26) of VNet hub." |
| No subnet of the network uses the range. | Not a finding: "... lies in the address space of VPC core; no subnet of it uses these addresses". |

A site that sits in a network stands for it: the network is no holder of a
range that site holds too (the network's whole range, say), and another
site's range that overlaps one of that site's ranges is compared with the
site's range only, not again with the network. Two sites are always
compared with each other, even when both sit in one large network, and so
are two networks, and a site's range that holds a whole network (for a GCP
network: one that holds a whole subnet range). A GCP legacy network has a
range and no subnets; a site's range inside it is a finding.

Every range checked here is also a row of the subnet list, held by its
network or subnet: the other address prefixes of a VNet or of an Azure
subnet, the secondary CIDR blocks of a VPC, the secondary ranges of a GCP
subnet (the pod and service ranges of a GKE cluster) and the IPv6 ranges.
Each counts as used in aggregates, utilization snapshots and the next free
subnet, so a suggested block never lies in one. A finding on a secondary
range of a GCP subnet names the subnet with that range: "cloud subnet app
(203.0.113.0/24)". The IPv6 blocks of an AWS VPC are read from the next
discovery of the account on.

The shared local ranges are listed last, under **Shared local ranges (N)**,
closed: the expected reuse of a site template. After them, under **Ranges
inside cloud networks (N)**, closed, come the site ranges in a VPC or VNet
that are not findings. Only the other kinds count in the **Overlapping
Ranges** tile and the overlaps badges.

**VPN NAT.** A Meraki VLAN with a **VPN NAT subnet** keeps its own range
local and advertises the translated range into the VPN. Two sites that
translate the same VLAN range into different ranges do not conflict. The
translated range is listed as a subnet of its own (held by **Meraki**,
named "VPN NAT of VLAN 10 Data (192.0.2.0/26)"), counts as address space in
use (aggregates, the next free subnet), and is a finding only where another
holder's range overlaps it.

Only owned ranges are checked: VLANs, single LANs, switch SVIs, network
ranges, VPN address pools, translated VLAN ranges and cloud networks. The
subnets of firewall interfaces are listed but not checked, and the same
range listed twice by one site (its VLAN and the switch SVI) is one holder.

Click a subnet's overlaps badge (**2 overlaps**) or reach badge in the
subnet list to jump to the panel with only that subnet's findings, shared
range and ranges inside cloud networks listed. **Show all** lists
everything again.

### Duplicate IP conflicts

The **Duplicate IP Conflicts** panel lists each address that hosts in two or
more inventory groups use in the same VRF, with its VRF and the number of
inventory entries. The same address in two different VRFs is not a
conflict. This list compares records only. The same panel lists addresses two
devices use on the network under **Seen on the network with two MACs**: see
[Two devices on one address](#two-devices-on-one-address).

### Two devices on one address

**Seen on the network with two MACs**, in the **Duplicate IP Conflicts** panel
of the **Subnets** tab, lists the addresses two devices answer on now, each
with its VRF and, for each MAC address, the devices that see it, the interface
and when it was last seen. It needs the `mac-tracking` feature; without it the
section is not shown. The **Source** picker does not narrow it, and the
**Duplicate IPs** tile does not count it. `GET /api/ipam/live-conflicts` gives
the same list. It compares the ARP tables of the inventory devices (and the IPv6
neighbour tables OPNsense collections read): an address is a conflict when
two devices on the same subnet and VRF hold it with different MAC addresses.

It needs the ARP tables (**MAC Tracking** or topology discovery collections)
and a stored configuration of each device, which gives its interface
addresses. In the API, each of `conflicts` has the `address`, `vrf_name` and `subnet`,
and one entry in `holders` per MAC: its `mac_address` and `seen_by`, the
devices that see it, each with `hostname`, `interface` and `last_seen`.
`total` counts the conflicts and `window_minutes` is how old an ARP entry
may be. Plexus also alerts on these addresses: see
[Conflict alerts](#conflict-alerts).

What counts, and what is left out so that the list has few false alarms:

- **Both entries are recent.** An entry counts for two collection intervals
  (at least 2 hours), or for a day when no collection is scheduled, and only
  while the newest reading of its device still has it. So a **replaced
  network card** is not listed once the old entry is gone. Until a device
  drops the old MAC from its own ARP table, which can take hours, the
  address can be listed.
- **Both devices are on the subnet.** Each has an interface address in the
  same subnet and VRF. The VRF is that of the interface the address was seen
  on. Devices with different masks on one network are not compared.
- **The same private range at separate sites is not a conflict.** Devices
  are on one network when they see the same MAC for at least one address,
  directly or through other devices. Devices that agree on no address are
  compared only when they differ on a single address of the subnet, have no
  interface address in common and are not at different inventory sites, and
  that address is not an interface address of either. So a point-to-point
  range reused on two links is not listed when only one end of each link is
  in the inventory.
- **HSRP, VRRP and GLBP** virtual MACs are left out, as are the multicast
  MACs of clusters. So a device that takes a virtual router's address is not
  listed.
- **Proxy ARP** is left out: a router's MAC on an address the router does not
  have, and a MAC that answers for more than 3 addresses of one subnet.

Two routers must see the address. A conflict only one device sees is not
listed, since its ARP table keeps one MAC per address.

Without the `mac-tracking` feature `mac_address` is empty and `mac_visible`
is `false`; the devices, interfaces and times are still listed. Users limited
to some inventory groups get the conflicts their groups' devices see both
sides of.

## External IPAM sources

The **External IPAM Sources** panel lists each source with its last sync
status, time and message, and its number of subnets and allocations.

1. Select **+ Add Source**.
2. Fill in the **Add IPAM Source** dialog: **Provider**, **Name** (120
   characters at most), **Base URL**, **Auth Type** (**API Token** or
   **Basic Auth**), **API Token / Password**, **Username (Basic Auth)**,
   **Sync Scope**, **Notes**, and the boxes **Enabled**, **Push host
   updates** and **Verify TLS**.
3. Select **Add Source**.
4. Select **Sync Now** to pull the source's prefixes and allocations.

When you edit a source, leave **API Token / Password** blank to keep the
stored one. With **Basic Auth**, a new username is saved only with its
password: enter both. A stored token or password stays with the address
it was entered for: an update (also through the API) that changes the
**Base URL** to another host, port or scheme, or turns **Verify TLS** off,
without sending the credentials again is refused (`400`, "... cannot be
reused: enter API credentials again"). The same holds for DHCP servers.
The kebab menu on a source has **Reconcile**, **Edit** and **Delete**.

**Scheduled auto-sync** syncs every enabled source on a schedule. Set the
interval in minutes (5 to 1,440) and select **Save**. The default is on,
every 30 minutes. The schedule is saved and survives a restart. A new
interval applies at once, counted from the last scheduled sync: when that
much time has already passed, the sync runs right away.

**Push host updates** sends inventory changes to the source. When a host is
added or edited, or a discovery sync adds or renames one, Plexus writes the
address and host name to every enabled source with push on. A failed push
does not stop the inventory change. A source with a **Sync Scope** gets only
the addresses inside its range (see below).

An OPNsense firewall collected as a Map source with **Config backup** on
adds a source of provider `opnsense` named `<source name> (OPNsense)`: its
allocations are the firewall's DNS names and DHCP reservations (Unbound host
overrides, Dnsmasq hosts, ISC static mappings, Kea reservations), a DHCP
reservation with status `reserved`, each under the firewall subnet that
holds it, replaced with every collection of that source. It shows "Updated
by its Map source" instead of **Sync Now**; it is never synced, validated,
reconciled or pushed to, the scheduled sync skips it, and next-IP allocation
cannot commit into it. Its menu has **Disable** / **Enable** (a disabled
source keeps what it holds) and **Delete**. See the OPNsense guide's
"DNS names and DHCP reservations" section.

### Sync Scope

**Sync Scope** narrows what a sync pulls from a source; empty pulls
everything. Write `key=value` pairs separated by commas, such as
`site=site-a, within=192.0.2.0/24`. The dialog shows the keys of the chosen
provider under the field (`sync_scope_keys` and `sync_scope_hint` of
`GET /api/ipam/providers`). A value with no key is a site (NetBox), a
section (phpIPAM) or a network view (Infoblox).

| Provider | Key | Keeps |
|---|---|---|
| NetBox | `site=<slug>` | Prefixes of that site (NetBox filter `site`). |
| NetBox | `tenant=<slug>` | Prefixes of that tenant (`tenant`). |
| NetBox | `vrf=<name>` | Prefixes and IP addresses of the VRFs with exactly that name (looked up, then `vrf_id`). |
| NetBox | `within=<cidr>` | Prefixes inside the range (`within_include`) and IP addresses inside it (`parent`). |
| phpIPAM | `section=<name or id>` | Subnets of that section (`/sections/{id}/subnets/`); a name is matched ignoring case. |
| phpIPAM | `within=<cidr>` | Subnets inside the range. phpIPAM cannot filter on it: Plexus checks it after the read. |
| Infoblox | `network_view=<name>` | Networks and IPv4 addresses of that network view (WAPI `network_view`). |
| Infoblox | `within=<cidr>` | Networks inside the range. WAPI cannot filter on it: Plexus checks it after the read. |

- `within` may repeat (`within=192.0.2.0/24, within=2001:db8::/32`); every
  other key is given once. A subnet equal to a range counts as inside it.
  Plexus checks `within` after every read, whatever the provider returned.
- With a scope, only allocations inside a kept subnet are stored. Without
  one, every allocation is stored.
- Saving a source checks its scope. An unknown or repeated key, an empty
  value, a CIDR that does not parse, or a NetBox site or tenant that is no
  slug is refused (`400`) with a message naming it, shown under the field.
  Changing the provider checks the scope against the new provider's keys.
- A name the provider does not know fails the sync with a message: "NetBox
  has no VRF named ...", "phpIPAM has no section ...", or "... refused the
  filter (HTTP 400)" for a site, tenant or network view it rejects.
- Reconciliation and push keep to the source's range: an address outside
  it is never reported **Missing in IPAM** and never pushed. The range is
  the `within` ranges when the scope has only `within`; with a site,
  tenant, VRF, section or network view, it is the subnets of the source's
  last sync (an address cannot say which site it belongs to).

## Reconciliation

Reconciliation compares inventory host addresses with the allocations of
one source, as of its last sync. Choose **Reconcile** in a source's menu.

A source can also be reconciled on its own, after each successful scheduled
sync. This is off by default. An administrator turns it on with **Reconcile
after each sync** when adding or editing the source, or with `auto_reconcile`
on `POST /api/ipam/sources` or `PUT /api/ipam/sources/{source_id}`, for
example `{"auto_reconcile": true}`. **Sync Now** does not start it, and it
needs **Scheduled auto-sync** on. It only records drift: it never resolves a
drift or pushes to the source. A failed run shows in **Recent Runs** and
leaves the sync marked successful. The built-in source and a source filled by
a topology collection, such as OPNsense, do not have the setting.

| Drift | Meaning |
|---|---|
| **Missing in IPAM** | An inventory host has the address; the source does not. Only addresses inside a scoped source's range (see [Sync Scope](#sync-scope)). |
| **Missing in Plexus** | The source has an active allocation; no inventory host has the address. |
| **Hostname mismatch** | Both have the address with different names. Case is ignored. |
| **Status mismatch** | An inventory host uses the address; the source marks it `deprecated`, `reserved`, `inactive` or `disabled`. |

**Recent Runs** shows the last 5 runs; one started by a scheduled sync is
marked **Scheduled**. **Open Drifts** lists each drift with
the Plexus and IPAM host names. Everyone with the page can read and filter
the list; the tick boxes and the buttons below are shown to admins only. For
each drift:

- **Push to IPAM** writes the Plexus host name for the address to the
  source. It shows only when the source has push on, and not for **Missing
  in Plexus**. It asks first. If someone else closes the drift while the
  push is under way, the push has still gone out: a message says so, the
  audit log records it, and the drift stays closed the way they closed it.
- **Accept IPAM** closes the drift. It does not change inventory hosts.
- **Ignore** closes the drift with no action.

To close many at once, tick the drifts, or the box in the header for all that
are listed, then choose **Accept IPAM for selected** or **Ignore selected**.
The dialog states how many will be closed. **All drift types** filters the
list to one kind; a drift the filter hides is not acted on. The list holds
the 200 newest open drifts, so the filter looks through those. A drift that
cannot be closed, for example one somebody else closed first, is named in a
message and the others are still closed. **Push to IPAM** stays one drift at
a time.

Each run, manual or scheduled, lists an open drift once: one found again stays
the same entry and counts for the latest run. An open drift that a run no
longer finds, for example after the host name was corrected, is closed by
that run and leaves **Open Drifts**; it is not counted as resolved. A run that
fails closes nothing. An ignored drift is not opened
again while the address, the kind of drift, the host names and the IPAM
status stay the same; when one of them changes, it is listed as new.

## DHCP servers

The **DHCP Servers** panel pulls scope use and active leases.

1. Select **+ Add DHCP Server**.
2. Fill in **Provider**, **Name**, **Base URL**, **Auth Type** (**None**,
   **API Token** or **Basic Auth**), **Token / Password**, **Username**,
   **Notes**, **Enabled** and **Verify TLS**.
3. Select **Add Server**, then **Sync** on its row.

When you edit a server, leave **Token / Password** blank to keep the stored
one; a new **Username** is saved only with its password.

The table shows each server's **Provider**, **Name**, **Status**,
**Scopes**, **Leases** and **Last Sync**. Enabled servers also sync on a
schedule, every 30 minutes unless an administrator changes it. The bar above
the table shows the schedule: **Scheduled auto-sync** turns it off or on,
**Every** sets the interval, 5 to 1440 minutes (a day), and **Save** applies
both. Only administrators can change them. The same setting is
`PUT /api/dhcp/sync-config` ([API](#api)): `enabled` and `interval_seconds`,
300 (5 minutes) to 86400 (a day); a number outside that is moved to the
nearest end. The schedule is saved and survives a restart. A new interval applies at once, counted from the last
scheduled sync (or from the start of the app before the first one): when that
much time has already passed, the sync runs right away.

A Kea subnet with several pools is listed as one scope for each pool: the first
has the subnet's used and free counts, each further one its range alone (its
counts show 0, so no address is counted twice). A pool written as a CIDR is the
range of that whole prefix. Every pool's range is kept out of
[next-IP](#take-the-next-free-address) and checked for
[fixed addresses](#fixed-addresses-in-a-dynamic-range).

An Infoblox network is listed the same way, with the DHCP ranges defined in
it (WAPI `range` objects), in address order. A disabled range is left out,
since Infoblox leases nothing from it, and a network with no range has a
blank range: none of its addresses is kept out of next-IP or checked. When
one network is in two network views, its ranges are listed once, on the
first. The account Plexus signs in with must be able to read ranges: a sync
that cannot read them fails and keeps the scopes of the last good sync.

A Windows DHCP scope is listed without its exclusion ranges: what is left of
its range is one scope for each part, in address order, the first with the
scope's used and free counts and each further one its range alone. A scope
whose whole range is excluded has a blank range. Plexus reads the exclusions
from `GET <base URL>/exclusions` (the rows of
`Get-DhcpServerv4ExclusionRange`: `ScopeId`, `StartRange`, `EndRange`) and
from an `ExclusionRanges` list on a scope of `/scopes` (`StartRange`,
`EndRange`). A gateway with no `/exclusions` endpoint (it answers 404) is
synced as before, with no exclusions; any other failure of that read fails
the sync.

An OPNsense firewall added as a Map source appears here on its own, as a
server of provider **OPNsense** named `<source name> (OPNsense)`: every
collection of the source replaces its leases (ISC, Kea and Dnsmasq) and its
scopes (its DHCP ranges). See
[OPNsense in the Topology Map](opnsense-topology.md#arp-ndp-and-dhcp-leases).
A firewall that runs an OpenVPN server gets a second server, named
`<source name> (OPNsense OpenVPN)`: every collection that read the OpenVPN
status replaces its leases (the connected clients' tunnel addresses, which
IPAM counts as in use) and its scopes (each IPv4 OpenVPN tunnel network).
The two are replaced separately, so a failed read of one leaves the other's
rows as they are. WireGuard and IPsec mobile clients are not counted. See
[OpenVPN clients in IPAM](opnsense-topology.md#openvpn-clients-in-ipam).
A Cato account added as a Map source appears the same way, as a server of
provider **Cato** named `<source name> (Cato)`: every collection replaces
its leases (the addresses in use: remote users in a VPN pool, SDP static IP
allocations, site known and static hosts) and its scopes (each site range
with a DHCP range of its own, each VPN pool). See
[Cato topology](cato-topology.md#addresses-in-use-in-ipam). So do an
Appgate SDP collective, a Cisco FMC, a Palo Alto Panorama and a Meraki
organization added as a Map source, as a server of provider **Appgate
SDP**, **Cisco FMC**, **Palo Alto Panorama** or **Meraki** named
`<source name> (<provider>)`: every collection that read who is connected
replaces its leases (the connected remote access users' tunnel addresses;
for Meraki, the online clients in a client VPN pool) and its scopes (each
IPv4 VPN pool). See the
[Appgate](appgate-topology.md#addresses-in-use-in-ipam),
[FMC](fmc-topology.md#addresses-in-use-in-ipam),
[Panorama](panorama-topology.md#addresses-in-use-in-ipam) and
[Meraki](meraki-topology.md#addresses-in-use-in-ipam) guides. None of
these servers has a **Sync** button or can be added by hand; disable one to stop storing its leases, and delete it here
once its source is deleted (deleting the source keeps it).

Select a server's name to look inside it. **Scopes** shows each scope's
subnet, name, range, used and free addresses and percent used. **Leases**
shows address, MAC, host name, state and expiry, 50 to a page; **Previous**
and **Next** move between pages. The search box takes part of an address,
MAC or host name, as [the API](#searching-dhcp-leases) does. The dialog says
when the server has never synced, when the last sync failed, and when the
provider reported no scopes or leases.

**Scope Utilization Alerts** lists scopes that are 80% used or more. A scope
at 90% or more is marked **EXHAUSTED** (red); 80% to 90% is marked **near**
(yellow).

**Lease Correlation** counts every lease as known or unknown. A lease is
known when Plexus records its address as an inventory host's address, a device
interface address or an [IPAM allocation](#inspect-a-subnet) (local or synced
from an external source, whatever its status). Leases have no VRF, so a
record in any VRF counts. The card lists the first 25 unknown leases with
address, MAC, host name and scope. Unknown leases can be devices that
discovery has not found.

`GET /api/dhcp/correlation` answers `totals` (`known`, `unknown`, over all
leases) and the `known` and `unknown` leases, at most `limit` of each (1000,
at most 5000). `matched_by` lists what matched a lease: `inventory`,
`interface`, `ipam`, or nothing for an unknown one. `inventory_hostname` is
the device whose host or interface address it is. `server_id` narrows to one
server. Users limited to some inventory groups, tenants or sites get no
leases.

### Fixed addresses in a dynamic range

A server can lease an address of its dynamic range to any device, so a device
with that address set by hand can end up in a conflict. The **DHCP Servers**
panel lists such addresses under **Fixed addresses in a DHCP range**: the
**Address**, what it is **Held by** (a device, a device interface or an IPAM
allocation), the **Scope** and the **Server**. Move the address, or exclude it
from the range on the DHCP server, then **Sync** the server. The panel lists
the first 25 and counts the rest. The list is not shown when there are none.

`GET /api/dhcp/range-conflicts` answers the same list: `conflicts`, ordered by
address, and `total`. Each entry has the `address`, the `record` that has it
(`kind` `inventory`, `interface` or `ipam`, the latter local or synced from an
external source, whatever its status), the `scope` whose range holds it, that
scope's `server`, and `lease`, the lease the server has on the address now
(`null` when none). An address with several records, or in the range of
several scopes, has one entry for each pair.

Only enabled servers count, and not those a Map source feeds (OPNsense, Cato
and the others above): their scopes are VPN pools and site ranges. Addresses
in a [reserved range](#reserve-a-range) and records in a VRF are left out.
Users limited to some inventory groups, tenants or sites get no entries, as
for the DHCP servers themselves.

### Searching DHCP leases

`GET /api/dhcp/leases` answers one page of `leases`, ordered by address, and
`total`, the number that match over all pages. `q` keeps the leases with that
text in the address or host name, or in the MAC address: write it as
`00:00:5e:00:53:0a`, `00-00-5E-00-53-0A`, `0000.5e00.530a` or `00005e00530a`,
whole or in part (four or more digits when there is no separator). A part
written with separators matches only where they fall in a MAC written that
way: `53:0c` finds the bytes `53` and `0c`, not `05:30:c0`. A part with no
separator matches anywhere.
`server_id` and `scope_subnet` narrow the list, `limit` sets the page size
(500, at most 5000) and `offset` skips that many leases. Users limited to
some inventory groups, tenants or sites get no leases, as for the DHCP
servers themselves.

## Utilization snapshots and fill alerts

Plexus records the use of every subnet on a schedule, forecasts when each
one fills, and raises an alert when one is nearly full.

The bar under **Scheduled auto-sync** in the **External IPAM Sources** panel
holds the setting. Admins change it and select **Save**; everyone else sees
it greyed out.

- **Scheduled utilization snapshots**, **Every _n_ h**: a snapshot of every
  subnet every 1 to 168 hours. The default is on, every 24 hours.
- **Subnet fill alerts**, **Warning at** and **Critical at**: the in-use
  percent that raises a warning (default 80%) and a critical alert (default
  90%). The warning threshold must be below the critical one.
- **Forecast warning within _n_ days**: also warn about a subnet the
  forecast says reaches the critical threshold within that many days
  (default 30, at most 365; 0 turns it off).

The setting is saved and survives a restart. Plexus checks every 15 minutes
whether a snapshot is due, counted from the last scheduled snapshot of any
app process, so a restart does not start the interval again. A new interval
applies at once: when that much time has already passed, the snapshot runs
right away.

A snapshot pass records each subnet IPAM lists (device interfaces, host
addresses stated with a prefix, cloud networks, topology subnets and IPAM
prefixes), once per VRF, and the /24 (IPv6: /64) guessed for each inventory
host that none of them holds. Each row counts the subnet's usable
addresses: **used** (inventory hosts, allocations and
[seen addresses](#addresses-seen-on-the-network), each once), **reserved**,
**pending** and **free**. The **in-use percent** is used of usable, as the
subnet list shows it; `utilization_pct` also counts reserved and pending.
Snapshots are kept for 365 days: with the default interval, one row per
subnet and VRF a day.

### Forecast

The forecast projects when the in-use percent of a subnet reaches the
critical threshold, from its snapshots of the last 30 days:

- It takes the highest in-use percent of each day (UTC) with a snapshot.
- It needs two weeks of history: snapshots on at least 3 days, the first
  and the last 14 days or more apart. Before that the subnet has no
  forecast. The count of a subnet can rise through its first week while
  Plexus finds the addresses in use on it, which says nothing about its
  growth.
- The rate is the median of the rates between every two of those days.
  One jump (a new source of seen addresses, a batch of new devices) or a
  weekly rhythm (an office emptier at the weekend) does not change it.
- A subnet no higher than a week before is not filling, whatever its rate
  over the 30 days: it rose and stopped.

A subnet that is not filling, or already at the threshold, has no date. The
IPAM forecast report applies the same rule to `utilization_pct` and its own
target, and lists a subnet with too little history as `insufficient_data`.

### Fill alerts

After each scheduled pass Plexus judges every subnet:

- **Warning** at or above the warning threshold, or when the forecast
  reaches the critical threshold within the forecast window.
- **Critical** at or above the critical threshold.
- A subnet has one alert per VRF (type and metric `ipam_subnet_full`). A
  warning that reaches critical is the same alert, raised to critical, and
  the notification channels hear of it again with an
  [escalation notice](alert-notification-channels.md#routing). It never drops back to
  warning; it resolves when the in-use percent is 5 points below the
  warning threshold (75% by default) and no forecast warning holds.
- The alert is raised on the subnet's gateway: the inventory device with an
  interface address in the subnet (the one added first when several are).
  A subnet with no such device alerts the notification channels only; it
  has no row under **Monitoring > Alerts**.
- Not judged: subnets with no usable address, /31 and /32 (IPv6 /127 and
  /128), and subnets only guessed from host addresses.
- An acknowledged alert stays acknowledged while the subnet stays full, and
  is not raised again until it has resolved. An alert suppression of the
  metric **IPAM Subnet Filling** (on the gateway, its group, or global)
  keeps new alerts from being raised.
- Turning the alerts or the snapshots off resolves the open alerts. A
  subnet IPAM no longer lists resolves its alert at the next pass.
- **Take snapshot** and `POST /api/ipam/utilization/snapshot` record
  snapshots but raise or resolve no alert.

### Conflict alerts

After each scheduled pass Plexus also reads the addresses
[two devices answer on](#two-devices-on-one-address):

- An address found by two passes in a row raises one warning (type and metric
  `ipam_ip_conflict`), so with the default interval about a day after the
  first pass saw it. A range used at separate sites can be in conflict at
  both, each with its own alert.
- The first pass that no longer finds it resolves the alert. That is also so
  when the ARP tables are no longer collected and their entries grow too old
  to count.
- The alert is raised on a device that sees the conflict: the subnet's
  gateway when it is one of them. It names the address, subnet and VRF; the
  MAC addresses are in IPAM, for users with `mac-tracking`.
- Deleting that device from the inventory deletes the alert with it. If other
  devices still see the conflict, the next pass raises the alert again on one
  of them.
- An acknowledged alert is not raised again while the conflict lasts. An
  alert suppression of the metric **IPAM Address Conflict** (on the alert's
  device, its group, or global) holds the alert back; it is raised by the
  first pass after the suppression ends if the conflict is still there.
- The **Subnet fill alerts** setting does not turn these off. Turning the
  snapshots off resolves the open ones.
- A restart raises no alert a second time.

## Rules worth knowing

- **A sync replaces the source's data.** Each sync deletes that source's
  prefixes and allocations and stores the new set.
- **Deleting a source** asks first and removes its prefixes, allocations and
  reconciliation runs. The built-in source cannot be deleted.
- **Deleting a DHCP server** removes its cached scopes and leases.
- **A changed Sync Scope applies at the next sync.** Until then the source
  keeps the subnets and allocations of its last sync, and push and
  reconciliation use those subnets for a site, tenant, VRF, section or
  network view scope.
- **Tags and custom fields survive syncs.** They belong to the subnet and
  VRF, not to the source.
- **Utilization snapshots are taken on a schedule.** Every 24 hours by
  default (see [Utilization snapshots and fill alerts](#utilization-snapshots-and-fill-alerts)).
  An admin can also select **Take snapshot** in the drill-down or call
  `POST /api/ipam/utilization/snapshot` (every subnet when `subnet` is left
  out), and an `ipam_utilization` report takes one for a subnet that has
  none. With the schedule off, a trend has a point only where someone took
  one.
- **Address history starts when Plexus sees the change.** An inventory host
  added, changed or removed, or a local allocation added, removed or given
  a new host name, adds a line; nothing is recorded for earlier holders.

## Who can do what

The page shows the buttons and menus of an admin-only action to admins only;
everyone else sees the lists without them, and **Next Free Block** where
admins have **+ Define Subnet**.

| Action | Needs |
|---|---|
| See the page, subnets, drill-down, sources, drifts and DHCP data; export the subnets | The `ipam` feature |
| See the MAC address and switch port (or Meraki device) of a seen address | The `ipam` and `mac-tracking` features |
| List addresses two devices answer on | The `ipam` feature; their MAC addresses need `mac-tracking` too |
| List allocations that may be free to reclaim | The `ipam` feature |
| See the next free blocks of a range (**+ Define Subnet**, or **Next Free Block** when not an admin) or an aggregate | The `ipam` feature |
| See an address's history and a subnet's utilization trend | The `ipam` feature |
| Define, edit and delete subnets (the next free one too), add reservations and allocations, remove local allocations | Admin |
| Change a local allocation's host name and description; set or clear an allocation's tenant | Admin |
| Take a utilization snapshot | Admin |
| See the snapshot schedule and fill alert thresholds | The `ipam` feature |
| Change the snapshot schedule and fill alert thresholds | Admin |
| Add, edit, sync, reconcile or delete sources; change the schedule | Admin |
| Resolve drifts, push to IPAM | Admin |
| Add, edit, sync or delete DHCP servers | Admin |
| Change a subnet's tags and custom fields | Admin |
| See namespaces, RIRs and aggregates | The `ipam` feature |
| Add, change or delete namespaces, RIRs and aggregates; move a prefix to another namespace | Admin |
| See reach rules | The `ipam` feature |
| Add, change or delete reach rules | Admin |

Changes are written to the audit log under the `ipam` and `dhcp`
categories (a change of the snapshot setting as `update_snapshot_config`
under `ipam`); namespaces, RIRs and aggregates under `ipam_model`, a next
free subnet defined as `next_prefix_define` under `ipam_model` (with the
parent it came from), and reach rules as `reach_rule_create`,
`reach_rule_update` and `reach_rule_delete` under `ipam_model`. Each reach
rule's history is in the change log too (object type `ipam_reach_rule`,
[change-log.md](change-log.md)).

## API

All routes are under the same session and CSRF rules as the rest of the
Plexus API. Examples use invented data. See
[API reference](api-reference.md) for the full list.

```
GET    /api/ipam/overview[?group_id=&include_cloud=&include_external=&include_topology=&include_inferred=]
GET    /api/ipam/export[?group_id=&include_cloud=&include_external=&include_topology=&include_inferred=&used_by=&used_by_only=]
GET    /api/ipam/subnets/{subnet}[?vrf=]
GET    /api/ipam/address/{ip}[?vrf=]
GET    /api/ipam/live-conflicts
GET    /api/ipam/reclaimable[?days=]        days 1 to 30, default 30 or the current limit
POST   /api/ipam/prefixes
PATCH  /api/ipam/prefixes/{id}              {description?, site?, vlan?, tenant_id?}
DELETE /api/ipam/prefixes/{id}              admin; {"ok": true}, 404 for an unknown prefix
POST   /api/ipam/subnets/{subnet}/reservations
DELETE /api/ipam/reservations/{reservation_id}
POST   /api/ipam/subnets/{subnet}/allocations  {address, hostname?, description?, tenant_id?, vrf_name?}
PATCH  /api/ipam/allocations/{allocation_id}    {hostname?, description?, tenant_id?}
DELETE /api/ipam/allocations/{allocation_id}
GET    /api/ipam/providers
GET    /api/ipam/sources
POST   /api/ipam/sources
PUT    /api/ipam/sources/{source_id}
POST   /api/ipam/sources/{source_id}/sync
GET    /api/ipam/sync-config
PUT    /api/ipam/sync-config               {enabled?, interval_seconds?}
POST   /api/ipam/sources/{source_id}/reconcile
GET    /api/ipam/reconciliation/diffs
POST   /api/ipam/reconciliation/diffs/{diff_id}/resolve
POST   /api/ipam/reconciliation/diffs/resolve
POST   /api/ipam/allocate
GET    /api/ipam/allocate/pending[?state=&include_expired=&limit=&subnet=&vrf=]
GET    /api/ipam/history/{address}[?vrf=&limit=]
GET    /api/ipam/history/{address}/at?when=<ISO-8601 time>[&vrf=]
GET    /api/ipam/history/host/{hostname}[?limit=]
GET    /api/ipam/utilization[?subnet=&vrf=&since=&until=&limit=]
POST   /api/ipam/utilization/snapshot[?subnet=&vrf=]
GET    /api/ipam/snapshot-config
PUT    /api/ipam/snapshot-config           {enabled?, interval_hours?, alerts_enabled?, warning_pct?, critical_pct?, forecast_days?}
GET    /api/dhcp/servers
GET    /api/dhcp/sync-config
PUT    /api/dhcp/sync-config               {enabled?, interval_seconds?}
GET    /api/dhcp/leases                    ?q=&server_id=&scope_subnet=&limit=&offset=
GET    /api/dhcp/exhaustion
GET    /api/dhcp/range-conflicts
GET    /api/dhcp/correlation               ?server_id=&limit=
GET    /api/ipam/namespaces[?q=]
POST   /api/ipam/namespaces                 {name, description?}
GET    /api/ipam/namespaces/{id}
PUT    /api/ipam/namespaces/{id}            {name?, description?}
DELETE /api/ipam/namespaces/{id}
PUT    /api/ipam/prefixes/{id}/namespace    {namespace_id}
GET    /api/ipam/rirs[?is_private=&q=]
POST   /api/ipam/rirs                       {name, is_private?, description?}
GET    /api/ipam/rirs/{id}
PUT    /api/ipam/rirs/{id}                  {name?, is_private?, description?}
DELETE /api/ipam/rirs/{id}
GET    /api/ipam/aggregates[?rir_id=&tenant_id=&q=]
POST   /api/ipam/aggregates                 {prefix, rir_id, date_added?, tenant_id?, description?}
GET    /api/ipam/aggregates/{id}
GET    /api/ipam/aggregates/containing?subnet=<cidr>
PUT    /api/ipam/aggregates/{id}            {prefix?, rir_id?, date_added?, tenant_id?, description?}
DELETE /api/ipam/aggregates/{id}
GET    /api/ipam/next-prefix?length=&(parent=<cidr>|aggregate_id=)[&vrf=&namespace_id=&count=]
POST   /api/ipam/next-prefix                {length, parent | aggregate_id, vrf?, namespace_id?, description?, tenant_id?}
GET    /api/ipam/reach-rules
GET    /api/ipam/reach-rules/sites
POST   /api/ipam/reach-rules                {subnet, reach, site_key?, site_label?, note?}
PUT    /api/ipam/reach-rules/{rule_id}      {subnet, reach, site_key?, site_label?, note?}
DELETE /api/ipam/reach-rules/{rule_id}
```

Each subnet of the overview carries `used_by` (the names of the **Used by**
column), `cloud_providers`, `topology_providers` and `external_providers`,
the devices with an interface in it (`gateway_count`, `gateways_preview`)
and `inferred` (true for a subnet only guessed from host addresses, listed
with `include_inferred=true`). `summary.unplaced_host_count` counts the
inventory hosts that no subnet holds. A subnet's `allocated_address_count`
counts its inventory host addresses, `seen_address_count`,
`unrecorded_address_count` and `in_use_address_count` the
[seen addresses](#addresses-seen-on-the-network) (`in_use_address_count`
the device interface addresses too); `utilization_pct` and
`available_address_count` follow the in-use count. A subnet with no VRF
carries `reach_counts` (`routed`, `local`, `nat`, `unknown`: the holders of
exactly that range) and `overlap_count` (the findings it is part of).
`range_groups` lists each range several holders share, once (`subnet`,
`kind`: `vpn_conflict`, `shadowed`, `overlap` or `shared_local`,
`owner_count`, `reach_counts`, the first 200 `owners` and
`owners_truncated`); `overlaps` lists the first 500 ranges inside another
holder's range that are findings (`kind`, `vpn_conflict`, `a` holding `b`).
Each holder has `owner`, `owner_key`, `in_vpn`, `reach`, `reach_source`
(`discovered`, `rule` or empty), `nat_subnet` and `rule_disagrees` (a reach
rule says otherwise than the platform). `summary.overlap_count` counts the
findings, `vpn_overlap_count` and `shadowed_overlap_count` those kinds, and
`shared_local_count` the shared local ranges. The drill-down
(`/api/ipam/subnets/{subnet}`) reads one VRF, `vrf` (left out or empty: the
global table), and answers it as `vrf_name`: the inventory hosts,
allocations, device `interfaces`, ARP sightings and `prefixes` of that VRF,
DHCP leases, Meraki clients and cloud resources only in the global table, and the subnet's reserved ranges
(they have no VRF); its summary counts what the overview row of the same
subnet and VRF counts. A scoped user reads the VRF's subnet only when their
overview lists it. `cloud_resources` names the cloud networks and subnets
that hold exactly the range (`provider`, `resource_type` `vpc`, `vnet` or
`subnet`, `name`, `account_name`); it is empty in a named VRF, with
`include_cloud=false` and for a scoped user. The drill-down's address rows carry `last_seen`,
`seen_via` (`arp`, `dhcp`, `meraki`, `cloud`), `mac_address` (else the
cloud interface's) and `location` (`host_id`,
`hostname`, `port_name`, `vlan`; for a Meraki client's device `host_id` is
null, `hostname` the device and `port_name` its switchport or "SSID <name>";
MAC and location only when `mac_visible` is true), and
`lease`, the holder the newest lease of the address names (null without a
lease): `provider` and `server_name` of its DHCP server, `client_id` (the
user of a remote access lease) and `source` (`remote_user`,
`static_ip_allocation`, `known_host` or `static_host` for an address a
topology collection reported; empty for a lease a DHCP server handed out),
and `cloud`, the cloud resource that holds the address, the one discovered
last (null without one): `provider` (`aws`, `azure`, `gcp`),
`resource_type` (`instance`, `vm`, `network_interface`, `nat_gateway`,
`load_balancer`...), `name` and `account_name`; a seen row without a lease
or a Meraki client takes its `hostname` from it.
`/api/ipam/address/{ip}` answers `seen` for the address (`cloud` too), with
`dhcp_hostname` (its lease's) and `client_name` (its Meraki client's, for
its IPv4 or its IPv6 address). AI clients get the same answer from the
read-only MCP tool `ipam_address_lookup` (a token with the `ipam` category;
see [AI access](ai-access.md#tool-reference)). Host and
allocation rows also carry `vrf_name`, the VRF their address history is
kept under (the drill-down's). A local allocation is added in `vrf_name`
(empty or left out: the global table; 200 characters at most), its address
history kept there; an address is allocated once per VRF. Utilization
snapshots count seen addresses as used. The history routes read one VRF: `vrf` left out or empty is the
history kept without a VRF, and `/api/ipam/utilization` with `vrf=` (empty)
lists only the snapshots without one, while leaving `vrf` out lists every
VRF's.
The history routes take an address in any spelling (`2001:0DB8:0:0::1` and
`2001:db8::1` are one history) and answer it in its canonical form. `when`,
`since` and `until` are ISO 8601 times, with a `T` or a space, `Z` or an
offset such as `+02:00` (none: UTC), compared as times; `since` and `until`
keep a snapshot taken exactly then. A value that is no time answers `400`
("Invalid when: give an ISO 8601 time such as 2026-07-09T10:00:00Z").
Each snapshot also carries `in_use_pct` (used of usable). With `subnet`,
`/api/ipam/utilization` adds the subnet's `forecast` and open fill `alert`
in `vrf` (left out: the global table); each is `null` when there is none:

```json
{
  "snapshots": [...], "count": 12,
  "forecast": {
    "basis": "in_use_pct", "target_pct": 90.0, "lookback_days": 30, "points": 12,
    "current_pct": 71.43, "slope_pct_per_day": 1.25, "days_to_target": 14.9,
    "projected_at": "2026-02-14T06:00:00+00:00", "reached": false
  },
  "alert": {"level": "warning", "reason": "forecast", "in_use_pct": 71.43, "days_to_target": 14.9, "since": "..."}
}
```

`forecast` is `null` until the subnet has two weeks of snapshots.
`days_to_target` and `projected_at` count from the newest snapshot and are
`null` for a subnet that is not filling or already at the target
(`reached`); `slope_pct_per_day` is the rate over the 30 days and can be
above 0 for a subnet no higher than a week before. `reason` is `threshold`
or `forecast`.
`PUT /api/ipam/snapshot-config` answers `{"ok": true, "config": {...}}`
with every field; a value out of its bounds gives `422`, a warning
threshold not below the critical one `400`.
With `group_id` the subnet list holds only the subnets with hosts or device
interfaces of that group; the summary counts stay those of the whole address space. The export
answers the same subnets as an `.xlsx` file and takes the same parameters,
the `tag=` and `cf.<key>=` filters included; an account limited to selected
inventory groups gets the subnets of its scope. Its sheets per source hold
those same subnets and no other.

Change a subnet: send at least one field; one left out stays as it is.
`""` clears `description`, `site` or `vlan`, and `tenant_id` `null` clears
the tenant. The data validation rules apply to a new description (`422`).
For a subnet of an external source, `description`, `site` or `vlan` gives
`400` and nothing is saved.

```json
PATCH /api/ipam/prefixes/5
{ "description": "Lab servers", "site": "Example Lab", "vlan": "120" }
```

Define a subnet (`namespace_id` optional: the VRF's namespace, else Global):

```json
POST /api/ipam/prefixes
{ "subnet": "198.51.100.0/24", "description": "Lab servers", "vrf": "", "namespace_id": 2 }
```

The same subnet, namespace and VRF again gives `409`; a `namespace_id`
other than the VRF record's `422`; an unknown one `400`. Moving a prefix to
a namespace that has it in the same VRF gives `409`, and moving a prefix of
a VRF record away from the VRF's namespace `422`.

Namespaces answer `{"namespaces": [...]}` with `vrf_count` and
`prefix_count`; a detail adds `vrfs` and `prefixes` (at most 2,000, with
`truncated`). Deleting Global, or a namespace in use, gives `409`.

An aggregate:

```json
{
  "id": 5, "prefix": "198.51.100.0/24", "rir_id": 1, "rir_name": "RFC 5737", "rir_is_private": true,
  "date_added": "2026-01-15", "tenant_id": null, "tenant_name": null, "description": "",
  "prefix_count": 2, "total_addresses": 256, "used_addresses": 192, "utilization_pct": 75.0
}
```

`prefix_count`, `used_addresses` and `utilization_pct` count the distinct
subnets IPAM knows inside the aggregate (see
[Aggregates and RIRs](#aggregates-and-rirs)), not only IPAM prefixes.
A detail adds `prefixes` (`id`, `subnet`, `vrf`, `namespace_id`, `source`):
the Plexus and external IPAM prefixes inside it, so `prefix_count` may be
larger than that list.
`containing` answers `{"subnet": ..., "aggregate": {...} | null}` (the most
specific aggregate that holds the subnet), and the subnet drill-down
carries the same `aggregate`. A prefix with host bits set, a `date_added`
that is not `YYYY-MM-DD` or an aggregate that overlaps another gives `422`;
an unknown `rir_id` `400`; the prefix of another aggregate `409`.

For an account limited to selected inventory groups (object scope):

- Namespaces and RIRs are reference data: every IPAM reader sees all of
  them. A namespace's detail lists only the VRFs and prefixes the account
  may read.
- An aggregate is read when it is of one of the account's tenants (an
  access group scope rule on `aggregate`, or a tenant its groups' hosts
  have) or of no tenant; another gives `404`, and `containing` answers
  `null` for it. Its detail lists only the prefixes the account may read.
- Counts and an aggregate's usage (`prefix_count`, `used_addresses`,
  `utilization_pct`) are totals over every subnet, like the address space
  they describe. So are the free blocks of `next-prefix`: a subnet of a
  tenant the account cannot read still takes space. `next-prefix` with the
  `aggregate_id` of an aggregate the account cannot read gives `404`.
- The `aggregate` of a subnet's drill-down is reference data: it is shown
  whoever owns the aggregate, like the RIR.

Reserve a range:

```json
POST /api/ipam/subnets/198.51.100.0/24/reservations
{ "start_ip": "198.51.100.1", "end_ip": "198.51.100.9", "reason": "Gateways" }
```

Take the next free address:

```json
POST /api/ipam/allocate
{ "subnet": "198.51.100.0/24", "hostname": "app-01", "ttl_seconds": 900 }
```

This holds the first free address as a pending allocation for
`ttl_seconds` (60 to 86,400, default 900). An address is not free when an
inventory host, an allocation, a reserved range or another pending
allocation holds it, or when it was seen on the network in the last 7 days
(see [Addresses seen on the network](#addresses-seen-on-the-network)).
Without a `vrf_name`, nor is an address in the dynamic range of an enabled
[DHCP server](#dhcp-servers), leased or not (a scope with a blank or invalid
range is ignored). A reserved
range is passed over whole, however many addresses it holds. With
a `vrf_name`, the hosts, pending allocations and ARP rows of other VRFs do
not count, nor does a DHCP lease, a Meraki client or a cloud resource (they have no VRF); an allocation with no VRF
counts in every VRF. Confirm it with `POST /api/ipam/allocate/{id}/commit`
(the allocation it makes is in the same VRF, and so is its address history)
or give it back with `POST /api/ipam/allocate/{id}/release`. A hold that
is not confirmed within `ttl_seconds` runs out: a commit then gives `409`,
since the address may be somebody else's by now (request a new one), and the
hourly retention pass marks the hold `released`. A full subnet
gives `409` (its message says when the only free addresses are in a DHCP
range), and so does a commit when the address was allocated in that VRF
meanwhile (the pending allocation stays pending). `POST
/api/ipam/subnets/{subnet}/allocations` gives `409` for an address already
allocated in its VRF. Requests for the same subnet and `vrf_name` are handled
one at a time, so two made at the same moment get different addresses.

List the holds (the `ipam` feature):

```json
GET /api/ipam/allocate/pending?state=pending&subnet=198.51.100.0/24&vrf=
```

`state=pending` leaves out holds that ran out (unless `include_expired=true`).
`subnet` and `vrf` keep one subnet's or VRF's holds (an empty `vrf` is the
global table; without it, every VRF), and apply before `limit` (default 200,
at most 1,000).

Find the next free subnet (the `ipam` feature):

```json
GET /api/ipam/next-prefix?parent=198.51.100.0/24&length=26&count=2
{
  "parent": "198.51.100.0/24", "aggregate_id": null, "length": 26, "vrf": "", "namespace_id": 1,
  "prefixes": ["198.51.100.64/26", "198.51.100.192/26"]
}
```

`prefixes` holds the first `count` free blocks (1 to 32, default 1),
lowest first, each aligned to its length; it is empty when none is left.
With `parent`, the subnets IPAM knows strictly inside it in the same VRF
and namespace take space (`namespace_id` empty: the VRF's namespace, else
Global; the answer names the one used). With `aggregate_id` instead, every
subnet inside the aggregate does, of any VRF or namespace, as its usage
counts them. Give one of `parent` and `aggregate_id`. A parent that is no
CIDR, both or neither, or a `length` not longer than the parent's or past
the address (32 for IPv4, 128 for IPv6) gives `400` with the field in
`fields`; an unknown aggregate `404`; the namespace rules of
`POST /api/ipam/prefixes` apply (`400`, `422`).

Define it (admin):

```json
POST /api/ipam/next-prefix
{ "aggregate_id": 5, "length": 26, "vrf": "", "description": "Lab servers" }
```

The answer (`201`) carries the lookup and the new `prefix`, defined through
the same path as `POST /api/ipam/prefixes` (its validation rules, tenant and
namespace checks and errors). Finding and defining hold one lock, so two
calls at once get two different blocks. No free block gives `409`.

AI clients get the same lookup from the read-only MCP tool
`ipam_next_prefix` (a token with the `ipam` category; see
[AI access](ai-access.md#tool-reference)); defining the block stays with
this route.

A reach rule (see [Reach rules](#reach-rules)); writes are admin only:

```json
POST /api/ipam/reach-rules
{ "subnet": "192.0.2.0/24", "site_key": "", "reach": "local", "note": "Branch template LANs" }

{
  "id": 3, "subnet": "192.0.2.0/24", "site_key": "", "site_label": "", "reach": "local",
  "note": "Branch template LANs", "created_by": "admin", "updated_by": "admin",
  "created_at": "2026-12-01 09:00:00", "updated_at": "2026-12-01 09:00:00"
}
```

`site_key` is a key from `/api/ipam/reach-rules/sites` (a site's, or a cloud
network's, which starts `cloud:`), or empty (left out) for every site; `site_label` is the name shown for it (left out:
the site's current name). `reach` is `routed` or `local`. The subnet is
saved in canonical form (host bits dropped). Create answers `201` with the
rule, update (every field again) the rule, delete `{"ok": true}`. A subnet
that is no CIDR or is one address (`/32`, `/128`), another `reach`, or a
`site_key` or `site_label` over 200 characters or a `note` over 500 gives
`422`; a subnet and site that have a rule already `409`; an unknown
`rule_id` `404`. The list answers `{"rules": [...]}` by subnet then site;
the sites `{"sites": [{"site_key", "label", "provider", "org_name"}]}`, each
site of the latest Topology collections once, by name. An account limited
to selected inventory groups gets only the rules for every site and no
sites.

Resolve a drift:

```json
POST /api/ipam/reconciliation/diffs/12/resolve
{ "resolution": "ignored" }
```

`resolution` is `accept_plexus`, `accept_ipam`, `manual_override` or
`ignored`. `accept_plexus` needs push on for the source.

Resolve up to 200 drifts at once:

```json
POST /api/ipam/reconciliation/diffs/resolve
{ "diff_ids": [12, 13], "resolution": "ignored" }
```

`resolution` is `accept_ipam` or `ignored`; anything else is `400`, and no
ids or more than 200 is `422`. Each drift is closed on its own, and the
answer is `200` also when some fail:

```json
{ "ok": true, "resolved": 1, "failed": 1,
  "results": [{ "diff_id": 12, "ok": true },
              { "diff_id": 13, "ok": false, "error": "Diff is already resolved" }] }
```

The request writes one audit entry with the counts and the ids it closed.
