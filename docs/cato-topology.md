# Cato Networks in the Topology Map - Usage Guide

The Topology page (**Network → Topology**) can include a Cato Networks
account alongside the devices Plexus discovers itself and any Meraki
organizations, Cisco FMCs, [Cisco ACI fabrics](cisco-aci.md),
[Cisco Catalyst SD-WAN fabrics](cisco-sdwan.md),
Palo Alto Panoramas, Appgate SDP collectives
([appgate-topology.md](appgate-topology.md)), [F5 BIG-IP appliances](f5-big-ip.md)
and cloud accounts. Cato sites, Sockets, WAN links, the PoPs they connect to and
the connected remote users appear on the same map, are covered by the same
search box and Path Mode, and are included in the HTML export.

A Cato account is handled like a Meraki organization: it is added, collected
and deleted from the same dialog, and everything in
[meraki-topology.md](meraki-topology.md) about the map, search, collection
history and the HTML export applies to it as well. This guide covers what is
different.

- Permission: the `topology` feature to view, `topology.write` to collect or
  delete snapshots, admin to manage accounts and API keys
- API: `/api/sources/*` with `provider: "cato"`

## Quick start

1. Open **Network → Topology** and click **Sources** in the toolbar.
2. **Preview without a key.** Click **Load Sample**, then **Cato**. A demo
   account is added to the map. Delete it from the same dialog when you are done.
3. **Add your account.** Click **Add Source**, then **Cato Account**, and enter a name, the
   account ID and an API key.
   Adding goes on by itself to checking the credentials, the first collection
   and an offer to import the devices into the inventory; see
   [After adding a source](meraki-topology.md#after-adding-a-source).
4. **Check the key.** Click **Test Key**. It runs one small query against the
   account and reports what Cato answered.
5. **Collect.** Click **Collect Now**. When it finishes the map updates.

Collection runs when you click **Collect Now**, and on a schedule (hourly by
default) as described in [Scheduled collection](meraki-topology.md#scheduled-collection). Between
collections a status read (the sites query alone, every 5 minutes by
default) refreshes the state of the sites, Sockets, WAN links and tunnels
in availability tracking; see
[Source status reads](monitoring.md#source-status-reads).
The map shows the most recent collection until you run another.

### Account ID and API key

- **Account ID**: the numeric ID of your account. It is the number in the
  address bar of the Cato Management Application once you are logged in.
- **API key**: create one in the API key settings of the Cato Management
  Application. A key with **View** permission is sufficient: Plexus only
  sends read queries and never changes Cato configuration. If the key is
  restricted to source IP addresses, allow the Plexus server. Each policy
  may need a permission of its own on the key (the Split Tunnel policy, for
  example, needs the **SDP Split Tunnel** permission). A policy Cato refuses
  is reported as not collected (in the collection report and in the
  **Policies not collected** row of the **Cato Cloud** node) and everything
  else still loads.
- **Default remote user range** (optional): the account's **Default IP
  Range** under **Access > IP Allocation Policy**, which the API does not
  report. IPAM lists it as a VPN pool and counts the remote users in it;
  left empty, Cato's default `10.41.0.0/16` is assumed. See [IPAM](#ipam).

The key is stored encrypted and is never returned by the API or shown in the
UI again.

Accounts hosted on a regional Cato API host are supported through the *API
URL* field (for example `https://api.us1.catonetworks.com/api/v1/graphql2`).
Only `https` hosts under `catonetworks.com` are accepted and redirects are
not followed, so the key cannot be sent elsewhere. The URL also passes the
[outbound address check](webhooks.md#outbound-address-check) when it is
saved and when a collection connects: a name that does not resolve from
the Plexus server is refused (list it in `APP_SSRF_ALLOW` when only a
proxy resolves it).

## On the map

Cato data appears when the group filter is **All groups**.

| On the map | What it is |
|---|---|
| Site box | One Cato site, named as in Cato |
| Socket (firewall icon) | Each Socket of the site. An HA pair shows both, labelled primary / secondary. A site with no Socket (IPsec, cloud interconnect) shows one node standing for its connection |
| WAN triangle | Each connected WAN link of a Socket, with its public IP |
| **Cato Cloud** box | The **Cato Cloud** backbone node every PoP is joined to |
| **PoP** box | A PoP that at least one site or remote user is connected to, with the remote users connected to it when the collection ran, one person icon per user, drawn as a grid under the PoP |
| Remote user (person icon) | One user connected with the Cato Client, labelled with their name, linked to their PoP |
| Dashed tunnel | A Socket's tunnel to its PoP, the remote users' links to their PoPs, and each PoP's link to the backbone |

A site that is disconnected keeps a red (down) tunnel to the **Cato Cloud**
node so it stays attached to the map.

Every connected remote user is a node of its own, in the box of its PoP. Users
Cato reports without a PoP are in a **Remote users** box tied to the backbone.
Their links to the PoP are tunnels, so like the other tunnels they show when
you select the user or the PoP (or turn on all tunnels).

Click a remote user for:

- **Remote user**: name, email, phone, user ID, connectivity and account
  status, directory and authentication method
- **Connecting from**: whether they are remote or in an office (and which
  office, when their public IP is a site's WAN address), public IP, ISP, city,
  state, country and coordinates
- **Connected to (Cato)**: PoP, VPN IP (the address Cato gave the client),
  the path into the backbone, uptime and last connection
- **Device**: device name, OS and Cato Client version
- **Recent connections**: when, how long, device, interface, PoP, public IP,
  location and ISP of their last connections
- **Split Tunnel**: the Split Tunnel rule that applies to the user (its
  number and name), or *No rule matches: all traffic to Cato*, *Office Mode*,
  *Not collected*, or *Undetermined* with the rule that may apply and why;
  for a rule, its mode (route all traffic to Cato except the exceptions,
  route only the selected destinations to Cato, off, user-defined),
  coverage, routing priority, the exceptions or selected destinations
  (global IP ranges with their subnets, domains, FQDNs, applications) and
  the DNS exclusions
- **Client policies**: the rules of the client connectivity, dynamic IP
  allocation, SDP static IP allocation, ZTNA always-on and private access
  policies that apply to the user: by name (*This user*), through a users
  group the user is a member of (*Group Engineering*), to every user (*All
  users*), or *may apply* when the rule names a users group whose members
  were not read; with each rule's settings (platforms, countries, device
  posture, allocation ranges, action...)

Click a **PoP** box for a table of all of its users, and the **Cato Cloud**
node for the account summary, the **All users** table (below) and every
policy collected, one table each:

- **WAN firewall policy**, **Internet firewall policy**: every rule with its
  direction, source, destination, service, action and the conditions
  (applications, countries, device posture, schedule, exceptions)
- **Split Tunnel policy**: users and groups, platforms, countries, source
  network, mode, destinations, coverage and routing priority
- **Anti-malware file hash**, **Application control**, **App tenant
  restriction**, **Client connectivity**, **Dynamic IP allocation**,
  **Private access**, **Remote port forwarding**, **SDP static IP
  allocation**, **Site web proxy**, **Socket bypass**, **Socket LAN**,
  **Terminal server**, **TLS inspection**, **WAN network** and **ZTNA
  always-on**: every rule with the columns that policy has (bandwidth
  priority, route and transport for WAN network; external and internal
  addresses and ports for remote port forwarding; allocation ranges with
  their subnets for the IP allocation policies; inspection and untrusted
  certificate actions for TLS inspection; the injected headers for app
  tenant restriction; file name and SHA-256 for file hashes; and so on)

A title ends in *(disabled)* when the policy is turned off and in
*(reduced)* when Cato refused the detailed query and only each rule's
number, name and state were read. Application control and TLS inspection
add a **settings** table (their policy-wide defaults), and the WAN firewall,
Internet firewall and Socket LAN policies a **sub-policies** table. A cell
lists 20 names at most and counts the rest (`… +5`). The account summary
says which policies were **not collected** (refused by Cato), **not asked
for** (their option is off) or **read with the reduced query**.

The policies other than the two firewalls, the Split Tunnel policy and the
INTERNET rules of the WAN network policy (Network Rules) are listed, not
applied: path tracing does not evaluate them, and no route, rule or note
comes of them. The Terminal server (Shared Hosts) rules are also read by
the server-side [Shared Hosts check](#shared-hosts-check-azure). The **Allocated IPs** table lists the account's allocated
IPs (`popLocations.allocatedIpList`: address, PoP, type, description), the
addresses a network rule with route NAT leaves from.

### Network rules and the egress address

A flow that leaves the Cato Cloud for the internet is routed by the first
enabled INTERNET network rule that matches it on addresses: its source
(sites, ranges, users, users groups, groups, resolved as the firewall rules
are; for a trace from a user, its users and users groups decided for that
user), its destination and the address part of its application field
(global IP ranges, groups of addresses, custom services, custom applications
defined by destination IP or port). An exception of the rule that matches
excludes it. The path trace shows the rule at the Cato Cloud hop with the
source it gives the flow: the allocated IP of a **NAT** rule (read from the
allocated IP list, else from the allocated IP's name), several candidates
when the rule names several (each is checked against the destination's
security groups), or an unknown public address for **VIA**, **OPTIMIZED**,
**NONE** (the PoP's shared address, which Cato does not report) and
**BACKHAUL** (the site's own internet connection, not traced).

Rules ahead of it that match only by name (domain, FQDN, application, app
category, custom category, a custom application defined by domain) are
listed with the route they would take: Cato matches them only when it
identifies the traffic by its hostname (Cato DNS, TLS SNI) or application,
which a connection made to a bare IP does not give it. This is the usual
reason a partner's allow list sees the PoP's shared address instead of the
allocated IP: the rule that NATs to the allocated IP names the service by
domain or custom category, and the application connects by IP. A custom
category's contents are not in Cato's API and are reported as *not
collected*. When the WAN network policy is not collected (the **All
policies** option is off, or Cato refused it) the network rule item is
*unknown* and the flow leaves with an unknown public address. See
[path-trace.md](path-trace.md#cato-network-rules-and-the-egress-address).

With the **Site and network configuration** option the **Cato Cloud** node
also lists the **Account** (name, plan, status, tenancy, time zone), the
account's **DHCP settings**, **DHCP options** and **DHCP relay groups**, and
its **DNS settings**, **DNS forwarding rules**, **DNS server sets** and
**DNS suffix sets**.

### Device details

Click a Socket for its tabs:

- **Device**: name, status, model, serial, HA role, Socket version, PoP
- **Interfaces**: WAN links (port, PoP, public IP, provider, uptime) and the
  site's interface list with bandwidth
- **VLANs**: the site's network ranges (subnet, name, interface, VLAN)
- **VPN**: IPsec tunnel settings, for an IPsec site
- The rules of the **Socket LAN**, **Socket bypass** and **Site web proxy**
  policies that apply to the Socket's site (*... policy: rules for this
  site*): rules naming the site, a group the site is a member of, or every
  site, and *may apply* for a group whose members were not read
- The site's configuration as Cato keeps it, with the **Site and network
  configuration** option: **Site settings** (description, site type,
  location, time zone, preferred PoPs, working hours, SIP ACL, backhauling,
  the site's DNS override or *Account default*), **Socket configuration**
  (model, platform, version, serial, management IP, registration, Wi-Fi
  support; each Socket of an HA pair shows its own), **Network range
  settings** (subnet, name, type, VLAN, local IP, gateway, DHCP range, relay
  group or lease, Internet only, mDNS, translated subnet), **Static hosts**
  (name, IP, MAC), **Known hosts** (the DHCP leases and discovered hosts:
  IP, MAC, host name, identity, OS, allocation, range, lease, last
  activity; up to 1000 a site) and **Wi-Fi SSIDs** (band, subnet, DHCP,
  security mode; never a passphrase). A site without a Socket (IPsec, cloud
  interconnect) shows the same on the node that stands for it, less the
  Socket configuration, which is not asked for (Cato answers it with an
  error for such a site).

Click a PoP for the sites and the remote users connected to it (a PoP only
remote users are on has no site tunnel, just its users), and the **Cato
Cloud** node for the account summary.

### Search and Path Mode

The toolbar search covers everything collected: site names, serials, public
IPs, subnets, PoP names, and remote users by name, email, device, VPN IP or
public IP.

### All users

The **Cato Cloud** node holds an **All users** table: every SDP user Cato
knows, connected now or not, with their email, status (*connected* or
*disconnected*), when they were last seen, their last VPN address, public IP
and device, and where Plexus learned of them (*Connected now*, *The
source's user list*, or *Seen by an earlier collection*). It lists:

- the users connected at collection time;
- the users the account's registry lists (`entityLookup` of type `vpnUser`,
  and the users `accountSnapshot` reports as disconnected). Cato's
  snapshot lists only the connected users unless it is asked by ID, so
  the registered users it left out are read by ID, 100 a call (10,000 at
  most), for their email, device and the time they last connected;
- users an earlier collection saw who appear in neither, carried forward as
  *disconnected* for 180 days after they were last seen.

So the toolbar search finds a user by name or email even when they are not
connected: the hit is the Cato Cloud. A disconnected user has no tunnel, so
it is not a node, not a subnet and not a path endpoint, and a firewall or
Split Tunnel rule naming only such users matches no address; the address in
the table is the last one seen, for reference. The summary counts the
**Registered users** next to the users connected.

In **Path Mode** a Cato site or one of its subnets can be picked like a
Meraki one. A path between two Cato sites runs Socket → PoP → Cato Cloud →
PoP → Socket, and a site whose tunnel is down is not routed through.

Between two subnets or addresses the path is also traced hop by hop through
the Socket, the PoPs and the Cato Cloud, with the firewall Cato would apply:
the WAN firewall rules when a site's network range or a connected user's
address covers the destination (WAN traffic), the internet firewall rules
otherwise (internet traffic), a private destination no site claims included,
since Cato routes such a destination to its internet egress; see
[path-trace.md](path-trace.md). When the site ranges were not collected and
only the default route matches, neither firewall is picked and both are
*not decided*. A rule is matched on the addresses behind
the objects it names: sites, their network ranges and interfaces, connected
users, the account's global IP ranges (**Networking > IP Ranges**), groups
whose members are all such objects, and users groups (the VPN addresses of
their connected members), all read with the rules. Users who share a display
name are told apart by id and e-mail, here and in the Split Tunnel policy
below: a rule or a users group that holds one of them does not take in the
other. A users group none of whose members is connected stands for no
address, and a rule whose source or destination names only such objects
matches no flow. An object Plexus
cannot turn into addresses (a group with a host or VLAN member, a group or
users group whose members were not read in full, an FQDN or IP range
container, a host, an application, a category, a device posture profile)
leaves open whether the rule that names it applies. The trace reads on: the
firewall is *not decided* only where the rules after that one treat the flow
another way, so category rules at the top of the Internet firewall do not
hide the rules for users below them (see [Rules that cannot be
decided](path-trace.md#rules-that-cannot-be-decided)).

A trace from a connected remote user is decided **as that user**, the way
Cato's user-level rules are: pick the user and trace, with no name to type.
The source of each WAN and Internet firewall rule is checked against

- the **users** it names, by id, name and e-mail;
- its **users groups**, by their members. Whether a users group whose members
  were not read holds the user stays open;
- its **system groups**: **All Users**, **All SDP Users** and **All VPN
  Users** (whether these two count a user in the office stays open), **All
  Remote Users** (not a user in the office) and **All Sites** (the hosts
  behind the sites, not a remote user);
- the **connection origin**, **device OS** and **country** it matches on, as
  Cato reports them for the user's connection.

A rule's **exceptions** take the user out of it when they match. The trace
names the user and says on what the rule matched ("It matches user Dana Reyes
on users group Contractors"). The Network Rules are decided the same way, so
the egress address is the one the user's rule gives.

A name or e-mail typed in the **User name** box takes the connected user's
place, and says who the flow is from when the source is not a remote user.
The Software page's **Check connectivity**, the AI access tool and the ChatOps
command take a name too. They pick no source device, so the name of one
connected user starts their trace at that user's own device. A trace from a
site with no name is from no user: a rule's users and users groups then stand
for the VPN addresses they have now. See
[path-trace.md](path-trace.md#user-and-users-group-criteria).

Users groups and their members are read with **All other policies**, which is
on by default. With that option off, or without permission for
`user.usersGroupList` in the API key, whether a rule that names a users group
applies to a user stays open.

A trace to an internet application or a domain (for example a remote user
to `YouTube`) decides the Internet firewall rules that name applications,
app categories, custom applications, domains and FQDNs, the WAN firewall's
application field and the Network Rules' application field against it:
the application's categories come from Cato's application catalog
(`catalogs.catalogApplicationList`) and its domains from the custom
applications and the catalog's website. Custom categories, sanctioned app
categories and containers, whose contents the API does not list, stay
*not decided*. See
[path-trace.md](path-trace.md#internet-applications-and-domains).

A connected remote user is in the subnet list by name (`Dana Reyes
(10.88.0.11) - PoP New York - dana.reyes@example.com`), with the VPN address
as a network of its own. Typing the user's name, e-mail, device name or
address, or picking the entry, starts the trace at that user: user → PoP
(where the WAN firewall is applied) → Cato Cloud → PoP → Socket. When the
Socket is a vSocket in AWS or Azure the trace goes on into the VPC or VNet,
where its route tables and security groups are checked. The user's own
address wins over a wider range another source keeps for the whole client
pool, such as a Meraki site's non-Meraki VPN peer that covers it; picking
that range instead starts at the peer, which knows nothing of what is behind
it. Clicking the person icon in Path Mode makes the same pick, which reads
`Dana Reyes (10.88.0.11) · PoP New York`: the user, then the PoP they are
connected to.

Where a user's traffic goes first follows the account's **Split Tunnel
policy**. The rules are checked top to bottom and the first enabled one that
matches the user (by user or users group, OS, country and source network)
applies; when none does, all traffic goes to Cato. A rule naming a users
group is decided by the group's members when they were read in full. With **route all traffic to Cato
except**, a destination in one of the rule's global IP ranges leaves the
device directly (out of *Local network (direct)*, the device's own network,
which Plexus does not see) and the rest goes to the PoP. The direct
interface carries the public address the Client connects from, when it is a
public one: a private destination sent there is followed to the device on
the map that answers on that address, and the Meraki client table of its
network may give the device's local address (see
[A remote user's direct traffic](path-trace.md#a-remote-users-direct-traffic)). With **route only
selected to Cato**, only the rule's global IP ranges go to the PoP and
everything else leaves the device directly, to the internet. **Off** is all
traffic to Cato. A user connected from an office (Office Mode) is behind the
site, and the policy does not apply; the trace says so. What the trace
cannot tell from the collected data makes a lookup that only the default
route answers *not decided*, with the reason: a domain, FQDN or application
destination (not addresses), web-only coverage (non-web traffic leaves the
device directly), a user-defined routing file, a global IP range that was
not read, a rule ahead of the one that matches that may apply (it names a
users group whose members were not read in full, managed or unmanaged
networks, or an OS or country Cato did not report), and the policy itself
when it was not collected. A rule that keeps traffic for the device's local
subnet on the LAN is a note: that subnet is not collected.

Which kinds of destination a rule's routes decide:

| Destination kind | Decided | How |
|---|---|---|
| Global IP range | Yes | The range's subnet or first-last addresses, as CIDRs. A range that was not read, or whose name several ranges share, is *not decided*. |
| Application | No | Not addresses: a lookup that only the default route answers is *not decided*. |
| Domain | No | As for an application. |
| FQDN | No | As for an application. |

A rule names addresses only as global IP ranges: Cato's API gives a Split
Tunnel destination no single address, subnet or IP range of its own. The DNS
exclusions of a rule are shown and do not change the routes.

The snapshot also keeps the policy as a whole on the **Cato Cloud** node
(the `split_tunnel` list of its forwarding block): each enabled rule in
order with its mode, who it applies to, its destination CIDRs and the
destinations that are not addresses or did not resolve. The list is empty
when the policy is disabled. When the policy was not collected there is no
list, and the Cato Cloud hop of a request from a remote user (a user is
named, the trace starts at a user, or the source is in a remote user
address pool) lists **Split Tunnel policy** among what was not collected;
other traces through the Cato Cloud, and the replies, do not. Path trace follows each connected user's own
routes. It reads the list only for a trace that starts at the Cato Cloud
from a remote user address pool, or from a pool address no connected user
holds, with no user named: the Cato Cloud hop then names the rules that
could send the destination out of the device directly (see [the path trace
guide](path-trace.md#a-pool-address-with-no-user-named)).

Whether a device is on a managed network cannot be told from the
configuration: Cato's API has no query for the managed network definitions,
and the user snapshot has no flag for it. A rule whose source network is
*Any managed network* or *Any unmanaged network* is therefore settled by the
user's **Client report** (see *Client connection reports* below), when one
exists for the device connected now:

- *Disabled*: all traffic to Cato. The **Split Tunnel** section says the
  Client reported it, on which device and when, and which rule would
  otherwise be undetermined; the trace follows the default route to the PoP.
- *Admin Defined*: a rule with *route all traffic to Cato except* or *route
  only selected to Cato* applied. When exactly one rule that may apply (up to
  and including the first that matches) has one of those modes, that rule
  applies, its routes are followed, and the **Rule** row says it was decided
  by the Client's report. With several, the choice stays *not decided* and
  the reason names them.
- *User Defined*: the same, with a user-defined rule.

A report never overrides a rule decided from the configuration; one that
does not agree with it is a plain note on the user. Without a report for the
current device, the reason says whether the reports were not collected or
none was found for the device.

### Client connection reports

With the **Client connection reports** option (on by default, read with the
remote users), Plexus reads the latest **Client Connectivity Policy** event
of every user device in the last 7 days from Cato's `events` query. The Cato
Client emits that event each time it connects and its Client Connectivity
Policy is evaluated, and it carries what the Client applied to the
connection. A remote user's details gain a **Client report** section, after
**Device**:

- **Reported**: the time of the newest event (UTC)
- **Device**, **OS**
- **Split Tunnel**: the Split Tunnel configuration the Client applied:
  *Disabled* (no exception: no rule matched, or the rule is *Off*), *Admin
  Defined* (an *except* or *only selected* rule) or *User Defined*. The
  event does not say which rule
- **Office Mode**, **Managed Networks (Trusted Networks)** (whether that
  feature, named Trusted Networks before February 2026, is on for the
  connection)
- **Public IP** (the address the Client connects from), **PoP**
- **Note**, when the only report is from another device than the one
  connected now: it is shown, and not used for the Split Tunnel decision

*Not collected* means the option was off or Cato refused the query (listed
in the collection report); *No Client Connectivity Policy event in the last
7 days* means the reports were read and none is for this user. The events
are grouped by user, device, OS, Split Tunnel configuration, Office Mode,
Trusted Networks, public IP and PoP, newest first, 1000 groups a page and 10
pages at most (the collection report says when more were left out); Plexus
keeps the newest per user and device. The query is generally available in
Cato's API; the API key needs the **View** permission for events.

A path is only drawn over links on the map. Plexus does not know that a Cato
Socket and a Meraki switch at the same location are cabled together unless
one of them reports the other as a neighbor, so a path between a Meraki
subnet and a Cato subnet may show as "no path".

A Cato site that connects to AWS is joined to the AWS side of the map by
public address: a vSocket to its instance, an IPsec site to the AWS VPN
gateway it terminates on. See [aws-topology.md](aws-topology.md).

### IPAM

The network ranges each site has configured also appear on the **IPAM** page
as subnets used by **Cato**, with their VLAN tag and site, and a range two
sites both hold, or that sits inside a VPC, is listed under **Overlapping
Ranges** (see the [Meraki guide](meraki-topology.md#ipam)). A configured
range is one of the site's **Network range settings** or a Wi-Fi SSID
subnet (**Site and network configuration** option); a range Cato's range
lookup lists for the site that its configuration does not have stays on the
map, in the search and in Path Mode, but is not an IPAM subnet. A site whose
configuration was not read keeps every range in IPAM. The ranges of the
**Dynamic IP allocation** policy (its enabled rules, when the policy is
enabled) and the account's default remote user range are the remote users'
address pools: the Cato Cloud lists them in a **VPN address pools** table and
IPAM as VPN pools (**VPN pool** and the range's name). The default range is
the **Default IP Range** under **Access > IP Allocation Policy**: the range
of the users no rule matches. No Cato API query returns it, so enter it as
**Default remote user range** in the source's settings (one or more IPv4
networks separated by commas); its pool is **VPN pool Default range**. Left
empty, Plexus assumes Cato's documented default, `10.41.0.0/16`, as long as
the remote users are collected, and names the pool **VPN pool Default range
(assumed)**: this is not checked against your account. The default range is
listed whether or not the Dynamic IP allocation policy was read or is
enabled; a network a rule also allocates from keeps the rule's row. When a
connected user's VPN IP lies in no pool Plexus knows and is no SDP static
IP, the collection report warns how many users that is (no address is
named) and asks you to set the default range. Like any collection warning
it makes the collection finish as **partial**; the map, IPAM and
availability tracking are not affected.

### Addresses in use in IPAM

Each collection also tells IPAM which addresses are in use. They are stored
as the leases of a DHCP server named after the source, *<source name>
(Cato)*, on the IPAM page's **DHCP Servers** list (provider **Cato**). The
first collection creates the server and every collection replaces its
leases; it cannot be synced or added by hand. The leases are:

- each connected remote user whose VPN IP lies in a VPN pool (*active*,
  named after the user's device, with the user and the PoP);
- each enabled rule of an enabled **SDP static IP allocation** policy
  (*static*), unless a connected user holds the address;
- each site's known hosts: a DHCP lease (*DYNAMIC*) is *active* until it
  expires, a reservation (*RESERVED*) *static*, and a host Cato gives no
  allocation type (*NA*, *UNKNOWN*) is *active* when Cato saw it in the
  last 7 days (IPAM's seen window) and left out otherwise;
- each site's static hosts (*static*).

IPAM counts them as addresses seen in use, in the subnet list and the
subnet drill-down (see
[Addresses seen on the network](ipam.md#addresses-seen-on-the-network)).
The drill-down names the holder of each: "Cato remote user" and "Cato
static IP allocation" with the user, "Cato known host" or "Cato static
host".
The ranges they fill are the server's scopes, which
[DHCP pool utilization](monitoring.md#dhcp-pool-utilization) tracks and
alerts on: each site network range whose DHCP type is **DHCP range** (its
first to last address; a range on the account default, on a relay or with
DHCP disabled has no scope, and neither has a site whose known hosts were
not read), and each IPv4 VPN pool of up to 16,777,216 addresses when the
remote users were collected. The **Cato Cloud** node's **IPAM addresses in
use** section says what the collection stored. Nothing changes when
neither the remote users nor the site configuration were collected.
Disable the server in IPAM to stop storing them. Deleting the source keeps
the server and its leases; delete it from IPAM. The sample account stores
nothing.

Not checked against a live account:

- A user's VPN IP is the `internalIP` field of `accountSnapshot`, which
  Cato's schema describes as the address of the PoP the Client is connected
  to; Plexus takes it as the address the user was given (the other address
  field, `remoteIP`, is the Client's public address). An address in no
  known pool is not stored.
- A VPN pool's addresses are taken to be the network less its network and
  broadcast addresses, as IPAM counts a subnet: Cato does not document which
  addresses of a range it hands out.
- A range's use counts the known hosts Plexus read, at most 1000 a site.

## What is collected

| Data | Cato API query | Option |
|---|---|---|
| Sites, Sockets, WAN links, PoP, HA state | `accountSnapshot` (sites) | always |
| Connected remote users | `accountSnapshot` (users) | Remote users |
| Every registered SDP user, connected or not (the All users table) | `entityLookup` (`vpnUser`) | Remote users |
| Email, device and last connection of the registered users not connected | `accountSnapshot` (users, by ID) | Remote users |
| Network ranges and LAN interface subnets | `entityLookup` (`siteRange`, `networkInterface`) | Network ranges |
| WAN and Internet firewall rules | `policy.wanFirewall`, `policy.internetFirewall` | Firewall rules |
| Split Tunnel policy (Access > Split Tunnel Policy), which needs the SDP Split Tunnel permission | `policy.splitTunnel` | Remote users |
| RTT, jitter and loss of every Socket WAN link, five-minute buckets (see [below](#wan-link-rtt-jitter-and-loss)) | `accountMetrics` | WAN link RTT, jitter and loss |
| Latest Client Connectivity Policy event of each user device, last 7 days (Split Tunnel configuration applied, Office Mode, Trusted Networks, public IP, PoP), which needs the View permission for events | `events` (`event_sub_type` *Client Connectivity Policy*) | Client connection reports (with Remote users) |
| Global IP range objects the rules name (Networking > IP Ranges) | `object.globalIpRangeList` | Firewall rules, Remote users or All other policies |
| WAN network rules (bandwidth priority, routing, transport; the INTERNET rules' source, destination, application, exceptions, route and allocated IPs are evaluated by path tracing) | `policy.wanNetwork` | All other policies |
| Allocated IPs (address, PoP, type) that NAT network rules leave from | `popLocations.allocatedIpList` | All other policies |
| Socket LAN, Socket bypass and site web proxy rules | `policy.socketLan`, `policy.socketBypass`, `policy.siteWebProxy` | All other policies |
| TLS inspection, application control, app tenant restriction, anti-malware file hash rules | `policy.tlsInspect`, `policy.applicationControl`, `policy.appTenantRestriction`, `policy.antiMalwareFileHash` | All other policies |
| Remote access: client connectivity, dynamic and SDP static IP allocation, private access, ZTNA always-on, terminal server (Shared Hosts) rules, whose hosts and excluded traffic also feed the [Shared Hosts check](#shared-hosts-check-azure) | `policy.clientConnectivity`, `policy.dynamicIpAllocation`, `policy.sdpStaticIpAllocation`, `policy.privateAccess`, `policy.ztnaAlwaysOn`, `policy.terminalServer` | All other policies |
| Remote port forwarding rules | `policy.remotePortFwd` | All other policies |
| Sub-policies of the WAN firewall, Internet firewall and Socket LAN policies | `policy.<policy>.policyList` | All other policies (and that policy's own option) |
| Groups and their members (sites, ranges, hosts...) | `groups.groupList`, `groups.group.members` | All other policies |
| Users groups and their members | `user.usersGroupList`, `user.usersGroup.members` | All other policies |
| IP range and FQDN containers (name, type, size; their contents are only a file download and are not read) | `container.list` | All other policies |
| Custom applications | `customAppData.customApplicationList` | All other policies |
| Application catalog (each application's categories and website), for path traces to an application; a beta field that needs the Apps Catalog permission, read in pages of 1,000 (100 when a page that size is refused) | `catalogs.catalogApplicationList` | All other policies |
| Network range settings (type, VLAN, local IP, gateway, DHCP, Internet only, mDNS, NAT) | `site.networkRangeList`, per site | Site and network configuration |
| Static and known hosts (known hosts are DHCP leases and discovered hosts, up to 1000 a site) | `site.staticHostList`, `site.knownHostList`, per site | Site and network configuration |
| Socket configuration (model, version, serial, management IP, registration, Wi-Fi support) | `site.siteSocketConfiguration`, per site | Site and network configuration |
| Site settings (type, location, time zone, preferred PoPs, working hours, SIP ACL, backhauling, DNS override) | `site.siteGeneralDetails`, `site.siteBackhauling`, `networkConfig.dns.siteSettings`, per site | Site and network configuration |
| Wi-Fi SSIDs (security mode only, never a passphrase) | `site.wifiSsidList`, per site | Site and network configuration |
| Account (name, plan, status, tenancy, time zone) | `accountManagement.account` | Site and network configuration |
| DHCP settings, options and relay groups | `networkConfig.dhcp.settings`, `optionList`, `relayGroupList` | Site and network configuration |
| DNS settings, forwarding rules, server sets and suffix sets | `networkConfig.dns.settings`, `forwardingRuleList`, `serverSetList`, `suffixSetList` | Site and network configuration |

Every policy is read once, published (not a draft revision), with every rule
field Cato's schema has except secrets; all of them are `@beta` in Cato's
schema. The groups and users groups are read page by page, and then the
members of each group: Plexus reads the members of 500 groups at most, those
a collected rule names first, and of a group with at most 10000 members; a
group past either cap has its members marked as not read (whether a rule
naming it applies then [stays
open](path-trace.md#rules-that-cannot-be-decided)) and the collection report
says how many were read.

A collection is a few dozen queries with every option on (one per policy,
one per page of a list, one per site for the BGP peers and one or more per
group for the members), sent one at a time and spaced out to stay inside
Cato's API rate limits, so a large account takes minutes. A rate-limit
answer is retried after a pause. Turning **All other policies** off leaves
out every policy but the two firewalls and the Split Tunnel policy, and the
objects.

**Site and network configuration** costs 8 queries per site plus 8 per
account (and one more for every 100 known hosts beyond the first 100 of a
site), so it adds about 8 seconds per site; only the first 250 sites are
read, and the collection report says how many were skipped. All of these
queries are beta in Cato's API: one the key may not use, or the tenant does
not have, is recorded in the collection report, and one that fails for the
first three sites is not sent for the rest. Turn the option off for a quick
collection of a large account.

The site list is required. Everything else is best-effort: if a query fails,
the collection finishes as **partial**, the map is still built, and the
failure with Cato's own error message is listed under **Report** in the HTML
map. If Cato refuses the detailed site query, Plexus falls back to a reduced
one, so the sites still appear, without WAN links and HA state. The same goes
for the user query: the users still appear, without recent connections, state,
coordinates and phone number. And for the Split Tunnel policy: the reduced
query has no countries, domains, FQDNs, applications, coverage or routing
priority, so its rules are *not decided* for the users they may apply to.
Every other policy has a reduced query too, which reads each rule's number,
name and state only. The WAN and Internet firewall rules have the connection
origin in two forms: when Cato refuses the older one (`connectionOrigin`,
which it is removing from its API), the policy is asked for again without
it, and still read in full.

Only users connected at collection time are drawn and routed; the rest are
rows of the All users table. If Cato refuses the `vpnUser` lookup, the
failure is reported and the table lists the users `accountSnapshot` returned
plus those earlier collections saw. If Cato refuses the users by ID, that
is reported too and they are listed by the registry's name alone. Users'
traffic (which
applications and sites they reach), the contents of containers, the
account's managed networks, the network each user's device is on (only the
Split Tunnel configuration its Client reports applying), and hosts
behind a site are not collected. Cato's API has no route table: the routes
are built from the site ranges, the BGP peers, the connected users and the
Split Tunnel policy.

## Shared Hosts check (Azure)

Cato's **User Awareness for Shared Hosts** (the Shared Hosts policy, shown
as **Terminal server** on the Cato Cloud node; `policy.terminalServer`) is
for multi-session hosts such as Azure Virtual Desktop: the Cato Client on
the host tunnels each user session's traffic in GRE to the **Cato system
range** (`10.254.254.0/24` by default), which must be routed to a Cato
Socket inside the network. Azure drops GRE inside a VNet, so a host there
must send the tunnel as GRE over UDP (registry value `GREOverUDP = 1`), on
UDP port 4754. The **Cato shared hosts vs Azure** check
(`netcontrol/integrations/cato/shared_host_check.py`,
`netcontrol/routes/cato_shared_host_check.py`) tells whether the Azure
virtual machines the rules name can reach a Socket that way.

**What it reads.** The enabled Shared Hosts rules of the latest snapshot of
every Cato account: each rule's hosts (`allowedHostIP`) and excluded traffic
(`excludeTraffic`), global IP ranges resolved to their CIDRs at collection
time (the Cato Cloud node's `shared_hosts` block), and the site ranges the
Cato Cloud routes. On the Azure side, the collected virtual machines, route
tables, network security groups and the IP forwarding flag of each network
interface (see [azure-topology.md](azure-topology.md)). A snapshot taken
before the block existed, a policy that was not read (the **All other
policies** option is off, or Cato refused it), a disabled policy or no
enabled rule gives no finding at all.

**What it checks.** Every collected Azure VM address inside a rule's host
ranges is a host (the appliance the hosts route the system range to, the
vSocket, is left out even when a range covers it). For each host:

1. the effective route from its subnet to the system range: only a user
   route to a virtual appliance gets the tunnel anywhere (a `0.0.0.0/0`
   user route to the vSocket covers the system range too);
2. the appliance at that route's next hop: a collected VM whose network
   interface has IP forwarding on, with an address in a network range of a
   site of the account (the vSocket's LAN);
3. the network security groups for udp/4754: the host's interface and
   subnet groups outbound towards the system range, then the next hop's
   subnet and interface groups inbound from the host, judged with the system
   range as the destination (the address the packet carries), not the
   vSocket's own address. Groups apply inside one subnet too;
4. the route back from the next hop's subnet to the host.

Findings are grouped by root cause, so fifty hosts behind one missing route
are one finding and one alert: by host subnet (route findings), by next-hop
VM and address (forwarding, not a Cato site), by group, direction and rule
(network security groups). The message names the subnet, route table,
route, group, rule and VM, and the first three hosts ("and N more"); every
host is listed in the finding's detail.

| Finding | Severity | When |
|---|---|---|
| No route to the Cato system range | warning | The host subnet's best route to the system range is the internet, VNet local, a peering, next hop None, or none: the message says what Azure does with the traffic and names the route table (or that the subnet has none). |
| IP forwarding off on the next hop | warning | The network interface holding the next-hop address has IP forwarding off, so Azure drops traffic addressed to the system range there. Not reported when the flag was not collected. |
| Network security group blocks the tunnel | warning | A group on the host side (outbound) or the next-hop side (inbound) denies udp/4754 to the system range; the group, direction and rule are named. |
| No return route from the next hop | warning | The next hop's subnet has no route back to the hosts, or sends them to the internet or next hop None. |
| Next hop is not in a Cato site | info | The next-hop address is in no network range of a site of the account (another appliance, or a vSocket of another account). |
| Undetermined | info | A virtual network gateway route, routes learned over BGP or ExpressRoute with no closer collected route, narrower routes that split the system range, a next hop that is no collected VM (or an Azure Firewall), a group that decides only part of udp/4754 or nothing, or a return route Plexus does not follow. |
| No host at a Shared Hosts range | info | A host range inside a collected Azure subnet holds no collected VM address: a stale rule entry. A range outside every collected subnet says nothing (the host may be on-premises). |
| Shared Hosts range not resolved | info | A rule names a global IP range that did not resolve to addresses (not collected, or a name several ranges share). |
| GRE over UDP required | info | One note per account with an Azure host: those hosts need GRE over UDP, which Plexus cannot see; the rules' excluded ranges are in its detail (that traffic bypasses the tunnel and is not attributed to a user). |

**When it runs.** On the server after every stored Cato collection and
every Azure discovery (scheduled or manual), next to the egress check, and
on demand. Findings are stored with the egress check's in
`cato_egress_findings` under `check_name` `shared_host` (migration 0118):
a run updates the ones it reports again, resolves the ones it no longer
reports (unless Azure could not be read this run) and reopens a resolved one
that comes back. A warning alerts once while it stays open: as a
`cato_shared_host` monitoring alert when the finding's address (one
affected host, or the next hop) is an inventory host (acknowledged as
`auto-resolved` when the finding resolves or turns informational), otherwise
as the same alert with no device, about the finding (listed on the Alerts tab
as "Integration <name>" for users not limited to inventory groups). Either
way its notices are on the alert's timeline and its resolve sends a recovery
notice. Informational findings are listed, never alerted.

**System range.** The default is Cato's `10.254.254.0/24`. An account that
changed it in the Cato Management Application sets the environment variable
`PLEXUS_CATO_SYSTEM_RANGE` to the new IPv4 network (for example
`PLEXUS_CATO_SYSTEM_RANGE=10.255.0.0/24`) and restarts Plexus; a value that
is not an IPv4 network is logged and the default is used.

**Limits.** The `GREOverUDP` registry value of a host is not visible to
Plexus: the check assumes it is set and evaluates udp/4754. Only Azure is
checked; AWS and GCP hosts are not (a gap). Which user a session belongs to
is not known: the check is about the hosts, not the users. Hosts outside
Azure (on-premises) are not judged. The next hop is followed one appliance
deep: what a vSocket does with the tunnel past its LAN interface is Cato's.

## Polling Sockets over SNMP

A Socket in the inventory is also polled over SNMP once an SNMP profile is
assigned to its host. Plexus then reads its CPU, memory, uptime and interface
counters, like any other SNMP-polled device, next to the status the Cato
account reports. Until a profile is assigned, the host is only pinged at its
LAN address. Plexus does not create the SNMP user or its passwords: set
them up in the Cato Management Application and in Plexus first.

Import the Sockets with **Import devices** after the account is added (see
[After adding a source](meraki-topology.md#after-adding-a-source)). Nothing is
imported automatically. The **SNMP profile** choice of that step (for the
group the Sockets go into) is what makes the poller read them over SNMP.

For Sockets imported before Plexus could poll them, open **Map Sources** and
choose **Import devices** on the Cato account. Choose **Select none** to leave
out new devices, tick the Sockets you want to switch and click **Import**.
Only Sockets monitored **From topology source** (set on the host or inherited
from its group) can be selected again. **Select all new** leaves them out.

The result names the Sockets switched to **Full**. Each keeps its address
and group and gets the Cato Socket device type. Check that its group has an
SNMP profile. When you import only existing Sockets, Plexus does not create
a group or assign a profile. When you also add new devices, the profile
choice applies to the group you select for those devices.

**Requirements (set by Cato):**

- SNMP is switched on for the Socket's site in the Cato Management Application
  (**Network > SNMP > SNMP Enabled Sites**). Only Sockets on version
  v28.0.25303 or later can be selected there.
- The profile is SNMPv3 with security level `authPriv`, SHA-256 authentication
  and AES-128 privacy. Cato does not let these be changed. Set the same on the
  SNMPv3 profile chosen in Plexus.
- Plexus only reads (GET and walks). Cato sends no traps, so nothing arrives
  from a Socket unprompted. UDP port 161 must be allowed from the Plexus server
  to the Socket along the whole path.

**Which address.**

- Plexus polls each Socket on its own LAN IP, the address the Socket has on its
  LAN. Never use its WAN IP or another Socket's LAN IP: a Socket at another
  site is reached through the Cato Cloud, and that is not the Socket's answer.
- In an HA site both Sockets answer as separate appliances. Each is polled on
  its own management IP (**Primary Management IP** and **Secondary Management
  IP**, on the Socket's page under High Availability Configurations), and each
  is its own host.

**What is read.** CPU, memory and uptime from the standard HOST-RESOURCES and
system MIBs, and interfaces from the IF-MIB poll, so the critical-interface
rules apply to them. A counter that goes backwards after a reboot, an upgrade
or an HA failover is treated as a reset and that interval is skipped, so no
traffic spike is charted.

**Socket status on the device page.** The poll reads the serial number and
firmware version into the inventory. The card shows the Socket's WAN ports,
their state and cumulative bytes in and out, and the Cloud tunnel status
codes by interface. Several tunnels can use one port. The traffic charts
use the same interface counters. A port number here is the SNMP interface
index, not the WAN outlet ID.

**WAN warnings.** An enabled WAN interface reported down by IF-MIB raises a
warning. Only an up reading on that same host and port reports recovery. A
missing reading or an incomplete Cato interface table clears nothing. Choosing
**Never** or excluding the port with a skip rule removes it from the card
and metrics at the next poll and closes its warning without a recovery notice.
While the port is flapping, the flapping alert replaces its WAN warning.
If the port settles down, Plexus sends a new WAN warning. For a rule
on the number down, choose **Cato Socket WAN links down**. The count is
unavailable when a reported WAN link has no definite operational state.

**Code limits.** In [Cato's MIB](https://knowledge.catonetworks.com/docs/pt-br/snmp-mib-files-and-supported-oids)
(16 November 2026), the agent reports role `3` and health `1` for every
Socket. These codes cannot identify the active HA member. Cato does not
define the tunnel codes as connected or disconnected; `0` can mean no data.
Check the Cato source for live HA and tunnel status. The codes raise no
alerts. Routing, module, sensor and component tables are not read for this
type.

**One outage, one alert.** A polled Socket is also the Socket that the Cato
account reports. When its host is down, Plexus raises one alert, the host's
`host_down`. The matched Cato Socket, its site and its tunnels are behind that
host: the alert counts them, and they raise no entity-down alert or
notification of their own (see
[Down root cause of collected entities](monitoring.md#down-root-cause-of-collected-entities)).
An HA site's entity is behind its hosts only when all its matched Sockets are
down. Two cases raise a second alert:

- a collection or status read sees the Socket down before Plexus has reported
  the host down (**Host down after (polls)**);
- the [Cato events feed](cato-alerts.md) delivers the disconnect before any
  collection has seen it.

**Uptime and SLA** of a Socket are kept in two places. The host's come from
Plexus's own poll: **Monitoring > Availability & SLA > Devices**, with SLA
targets on the device or its group. The Cato Socket's come from what the
account reports: **Availability & SLA > Integrations**, with
[targets on integrations](sla-monitoring.md#targets-on-integrations). Both
count the outage as down.

## Availability tracking

Each collection also records the state of what it reports, shown under **Monitoring > Availability & SLA > Integrations** with uptime, outages and alerts: Sockets and IPsec sites (devices), sites (from their connectivity status: connected is up, degraded is degraded, disconnected is down), Socket WAN uplinks and the Socket and IPsec site tunnels. Remote users, PoPs and the Cato Cloud are left out. The state mapping, alerting and retention are described in [Meraki in the Topology Map](meraki-topology.md#availability-tracking).

Between collections, the account's events feed raises site and link disconnects (and HA, Socket fail-over and last-mile quality events) within about a minute, and stores its IPS events as security events: see [Cato alerts](cato-alerts.md). A site or link down is not notified twice by the two.

### WAN link RTT, jitter and loss

With the **Link RTT, jitter, loss and traffic** option (`include_link_metrics`,
on by default) each collection reads the history of every site's links
(Socket WAN links and IPsec site tunnels) from Cato's `accountMetrics`
query (`groupDevices: true`, which Cato requires for a query over several
sites, `groupInterfaces: false`, one entry per link) with the labels `rtt`
(round trip time from the site to the Cato Cloud, ms), `jitterUpstream` /
`jitterDownstream` (ms), `lostUpstreamPcnt` / `lostDownstreamPcnt`
(percent of packets lost) and `bytesUpstream` / `bytesDownstream` (traffic
from the site to the Cato Cloud / from the Cato Cloud to the site, read
with `data(perSecond: true)`, the schema's default: bytes per second over
the bucket):

- the time frame is the time since the newest sample stored for the
  account's links (`last.PT<minutes>M`; the last hour at first, at most 6
  hours) plus 5 minutes, in five-minute buckets (granularity = time frame /
  buckets); the newest 5 minutes are dropped, since Cato has its data
  "typically within 5 minutes";
- one query per 50 sites (Cato allows at most 100,000 items per query,
  counted as sites x labels x buckets, and 15 `accountMetrics` queries a
  minute per account);
- each link gets one sample per bucket: latency the RTT, jitter the worse
  of the upstream and downstream jitter, loss the worse of the upstream and
  downstream loss (Cato's values, nothing derived), and the traffic in /
  out in bits per second (`bytesDownstream` / `bytesUpstream` x 8: received
  / sent by the site). A bucket with no RTT (nothing measured) has no
  latency, jitter or loss; one with neither a measurement nor traffic gives
  no sample;
- the samples are stored by availability tracking at the bucket's end
  time, each bucket once (a bucket that overlaps one already stored is left
  out), kept in the daily rollups, and evaluated by the SLA targets of the
  uplinks and tunnels (`latency`, `jitter`, `packet_loss`) on the server.

A Socket link is matched by site and by the interface id `accountMetrics`
gives (`interfaceInfo.id`), else by the link's name. Cato groups the two
Sockets of an HA site into one, so their measurements are filed under the
primary Socket's links (the secondary's links have none). An IPsec site's
tunnel is matched by its Cato and site addresses (`ipsecInfo { catoIP
remoteIP isPrimary }` of the `accountMetrics` interface against the
tunnel's `catoIP` / `remoteIP` in `accountSnapshot`), else by its primary /
secondary role, else when the site has one tunnel and one link; its
traffic (and its RTT, jitter and loss, if Cato reports any for an IPsec
tunnel: no Socket measures it) is stored for the tunnel. The newest bucket
shows in the WAN link's details (*Loss / RTT / jitter*) and the IPsec
tunnel's (*Loss / RTT / jitter / traffic*), the history and the average
traffic in **Monitoring > Availability & SLA > Integrations**. A
refused query is one collection warning: Plexus retries once without
`interfaceInfo` and `ipsecInfo` (Socket links matched by name, IPsec
tunnels only when the site has one) and stops at a second refusal. That
warning does not stop the removal of sites and links the account no
longer has (it says nothing about what exists). Adding the two traffic
labels costs no extra query (50 sites x 7 labels x 75 buckets is 26,250
items, under the 100,000 limit). Not checked against a live account: the
interface ids are taken to be those `accountSnapshot` returns, and whether
Cato fills `rtt`, jitter and loss for an IPsec site's link is not known
(whatever it returns is stored; a bucket without RTT stores traffic only).

## API reference

A Cato account uses the organization endpoints listed in
[meraki-topology.md](meraki-topology.md#api-reference):

| Method | Path | Notes for Cato |
|---|---|---|
| `GET` | `/api/sources` | Cato entries have `provider` set to `cato`; `cato_default_options` lists the Cato collection options |
| `POST` | `/api/sources` | `{"name", "provider": "cato", "org_id": "<account ID>", "api_key", "base_url"?, "options"?}` (admin). `options.default_user_range` is the default remote user range: IPv4 networks separated by commas or spaces, stored canonical (`10.41.0.0/16, 198.51.100.0/24`); text that names none is refused with `400` (also on `PUT /api/sources/{id}`) |
| `POST` | `/api/sources/{id}/validate` | Runs one query against the account (admin) |
| `POST` | `/api/sources/{id}/build` | Start a collection; returns `job_id` |
| `POST` | `/api/sources/sample?provider=cato` | Add / refresh the demo Cato account |
| `GET` | `/api/topology` | Cato nodes carry `source: "meraki"` and a `meraki` reference whose `provider` is `cato` |

The Shared Hosts check has endpoints of its own (both need the `monitoring`
feature, `monitoring.write` to run; a caller limited to selected inventory
groups sees no finding and cannot run it):

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/monitoring/cato-shared-hosts/findings?include_resolved=<bool>&limit=<int>` | `{"findings": [...]}`: each stored finding (`finding_key`, `cato_org_ref`, `cato_org_name`, `provider`, `resource_id`, `resource_name`, `private_ip`, `protocol`, `ports`, `filter_name`, `rule_name`, `rule_id`, `kind`, `severity`, `message`, `detail`, `status`, `first_seen`, `last_seen`, `resolved_at`, `alert_state`, `alert_via`, `check_name`) with its `kind_label` and `entity_key` (the tracked entity of its cloud resource, whose view the finding's **Resource** opens; '' for none); open ones only unless `include_resolved`; `limit` 1 to 10000 (default 1000) |
| `POST` | `/api/monitoring/cato-shared-hosts/run` | Runs the check now: `{"ok", "trigger", "cato_accounts", "clouds", "clouds_not_read", "findings", "warnings", "new", "resolved", "alerted", "alerts_cleared"}` (`error` instead when it failed); audited as `cato_shared_host.checked` |
