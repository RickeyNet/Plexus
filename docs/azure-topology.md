# Azure in the Topology Map - Usage Guide

The Topology page (**Network → Topology**) includes the Azure subscriptions
that Cloud Visibility discovers. Virtual networks, their subnets, VNet
peerings, VPN and ExpressRoute gateways, local network gateways,
site-to-site VPN connections, ExpressRoute circuits, NAT gateways, Azure
Firewalls and the virtual machines that forward traffic appear on the same
map as the devices Plexus discovers itself and any Meraki organizations,
Cato accounts, Cisco FMCs, [Cisco ACI fabrics](cisco-aci.md),
[Cisco Catalyst SD-WAN fabrics](cisco-sdwan.md),
[F5 BIG-IP appliances](f5-big-ip.md) and AWS accounts. Load balancers, application
gateways and private endpoints are listed in their VNet's details. They are
covered by the same search box and Path Mode, and are included in the HTML
export.

Azure works the way AWS does on the map; [aws-topology.md](aws-topology.md)
describes the shared behavior. This guide covers what is different. GCP
projects join the map the same way; see [gcp-topology.md](gcp-topology.md).

- Permission: the `topology` feature to view the map; admin to manage cloud
  accounts and run discovery
- API: `/api/cloud/*` for accounts and discovery, `/api/topology` and
  `/api/sources/*` for the map

## Quick start

1. **Preview without credentials.** On the Topology page click
   **Sources**, then **Load Sample** and **Azure**. A demo subscription is
   added to Cloud Visibility and to the map. Delete it under **Cloud
   Visibility → Accounts** when you are done.
2. **Install the Azure SDK** on the Plexus server, once:
   `pip install -r requirements-cloud.txt`.
3. **Add the subscription.** Open **Cloud Visibility → Accounts → Add Azure
   subscription** (or **Sources → Add Source → Azure Subscription** on the
   Topology page, which opens the same dialog), enter the **Subscription
   ID** and pick how Plexus
   signs in: a service principal (tenant ID, client ID, client secret) or
   the managed identity / environment credentials of the Plexus server.
4. **Discover** (it checks the sign-in first). When discovery finishes the
   subscription is on the map.
   A new entry is discovered as soon as it is created (when it is enabled),
   and the page says whether scheduled discovery is on, with a button to turn
   it on (it is off by default).

One account entry reads one subscription. Add one entry per subscription;
they are joined on the map automatically, because every resource is named
by its subscription, resource group and name.

Between discoveries a status read (every 5 minutes by default; Settings >
Monitoring, **Source status interval**) lists the ExpressRoute circuits,
the gateway connections of the resource groups that have one and the
peerings of the VNets that have one, and refreshes their state in
availability tracking without changing the map. See
[Source status reads](monitoring.md#source-status-reads).

### Permissions

Discovery is read-only. The built-in **Reader** role on the subscription is
enough; so is **Network Reader**-style access to `Microsoft.Network/*/read`.

| Needed | Azure resources read |
|---|---|
| Always (discovery fails without them) | Virtual networks with their subnets and peerings, ExpressRoute circuits, virtual network gateways, local network gateways, route tables, network security groups, gateway connections |
| DNS names (skipped when denied) | Public and private DNS zones, their A, AAAA and CNAME records, private zone virtual network links |
| For the map (skipped when denied) | Public IP addresses, NAT gateways, network interfaces, Azure Firewalls, firewall policy DNAT rules, resource groups, load balancers, application gateways, private endpoints |
| For traffic history (skipped when denied) | Azure Monitor metrics of the gateway connections and ExpressRoute circuits |

Every public IP address is also listed as a resource of its own under
**Cloud Visibility**, with its DNS label and full name and the resource that
holds it (the virtual machine, for one on a network interface). Unattached
addresses and ones with no address assigned now are listed too.

### DNS zones and records

Discovery reads the subscription's public and private DNS zones and their A,
AAAA and CNAME records. They are listed under **Cloud Visibility** as `DNS
zone` and `DNS record` resources. Each record stores its zone, name, values,
subscription and, for a private zone, the linked virtual networks. An alias
record has no address of its own: its value is the ID of the Azure resource it
points at. Other record types are not collected. The records do not change the
map or a trace's verdict; Path Mode names the one that sets a typed name (see
[Path trace](path-trace.md#what-a-typed-name-leads-to)). The Plexus server needs the `azure-mgmt-dns` and
`azure-mgmt-privatedns` packages (in `requirements-cloud.txt`); without them
the other sections are read and the report says which package is missing.

With a custom role instead of **Reader**, each section of the map needs one
action; a section whose action is missing is skipped and the report names
the action to add:

| Section | Azure RBAC action |
|---|---|
| Public IP addresses | `Microsoft.Network/publicIPAddresses/read` |
| NAT gateways | `Microsoft.Network/natGateways/read` |
| Virtual machines (network interfaces) | `Microsoft.Network/networkInterfaces/read` |
| Azure Firewalls and their DNAT rules | `Microsoft.Network/azureFirewalls/read` |
| DNAT rules of firewall policies | `Microsoft.Network/firewallPolicies/read`, `Microsoft.Network/firewallPolicies/ruleCollectionGroups/read` |
| Load balancers | `Microsoft.Network/loadBalancers/read` |
| Application gateways | `Microsoft.Network/applicationGateways/read` |
| Private endpoints | `Microsoft.Network/privateEndpoints/read` |
| Gateway connection and ExpressRoute traffic (Azure Monitor) | `Microsoft.Insights/Metrics/Read` |
| Public DNS zones and their records | `Microsoft.Network/dnsZones/read`, `Microsoft.Network/dnsZones/recordsets/read` |
| Private DNS zones and their records | `Microsoft.Network/privateDnsZones/read`, `Microsoft.Network/privateDnsZones/recordsets/read` |
| Networks linked to private DNS zones | `Microsoft.Network/privateDnsZones/virtualNetworkLinks/read` |

A section that is denied is skipped, not fatal. It is listed with the Azure
error code and the action it needs under **Report** in the HTML map and as
a `collection_warning` row among the account's resources.

Azure lists virtual network gateways, local network gateways and gateway
connections per resource group only. Plexus reads them in every resource
group of the subscription when `azure-mgmt-resource` is installed (it is in
`requirements-cloud.txt`); otherwise, or when the resource groups cannot be
listed, in every group that holds a virtual network, route table, security
group, NAT gateway or public IP address it has read. A gateway in a group
of its own, with nothing else in it, is then not seen.

Gateway connections carry a shared key. Plexus does not read or store it.

## On the map

| On the map | What it is |
|---|---|
| Site box | One VNet, named `name (region)`; the account name is added when several accounts are on the map |
| VNet (diamond) | The VNet's own router. It owns the VNet's subnets: a path to or from a subnet starts here |
| VGW / ERGW (hexagon) | The VPN gateway or ExpressRoute gateway of the VNet |
| NAT (hexagon) | A NAT gateway of the VNet |
| Azure Firewall (firewall icon) | The managed firewall of the VNet |
| Virtual machine (firewall icon) | A virtual machine with IP forwarding on: firewalls, routers, SD-WAN and VPN appliances |
| **Azure VPN and ExpressRoute** box | ExpressRoute circuits, local network gateways, and VNets of subscriptions Plexus does not collect |
| Orange link | VNet peering, gateway, NAT gateway, ExpressRoute connection |
| Dashed tunnel | A site-to-site or VNet-to-VNet connection; red when Azure reports it not connected |

Virtual machines are read from their network interfaces. A machine is drawn
when one of its interfaces forwards traffic or when it is a Plexus inventory
host. Every other machine is listed in its VNet's details and found by the
search box, and its private address is in the subnet picker of Path Mode:
typing the address picks the VNet, even when a Meraki vMX site or a Cato
site declares the same range. The Network API does not report the power
state, so virtual machines carry no status.

Azure joins the rest of the map the way AWS does: a local network gateway
becomes the device that answers on its public address, a virtual machine on
the WAN address of a Meraki or Cato appliance is that appliance (a vMX in
Azure), and a Meraki or Cato IPsec peer configured with the public address
of an Azure VPN gateway is joined to that gateway.

### Device details

Click a VNet for its tabs:

- **Device**: the VNet overview, the list of virtual machines, and the
  load balancers, application gateways and private endpoints with their
  Service endpoints table
- **VLANs**: the subnets (prefix, route table, where the default route
  goes, network security group, NAT gateway, delegation, addresses in use)
- **Routing**: every route of the route tables applied to the VNet's
  subnets, and the VNet's peerings
- **Firewall**: the rules of every network security group, default rules
  included

**Address prefixes.** A VNet's address space can hold more than one
prefix. Discovery keeps every prefix as `address_prefixes` in the VNet's
`metadata` (`GET /api/cloud/resources`); its `cidr` is the first one. The
VNet's overview lists them all under **Address space**, and the path check
treats each as the VNet's own address space (see
[The Azure check of a path](#the-azure-check-of-a-path)). IPAM checks each
of them, not only the first: a site's range in any prefix of a VNet is
compared with the subnets of that VNet (see
[Overlapping ranges](ipam.md#overlapping-ranges)). IPAM lists the VNet
under each of its prefixes, IPv6 ones included. A subnet with more than
one prefix (a dual-stack subnet has an IPv4 and an IPv6 one) keeps them
the same way: the path check and IPAM read every prefix, the **VLANs** tab
has a row per prefix (the subnet's **Addresses in use** on the first), and
wherever the details name the subnet they give every prefix: "batch
(198.51.100.0/24, 2001:db8:10::/64)". Path Mode finds the VNet from an
address in any of them.

**Addresses in use in IPAM.** IPAM counts the private addresses of the
VMs' network interfaces (IPv6 ones included), Azure Firewalls, load
balancer and application gateway frontends and private endpoints as
addresses in use in their subnets ("Seen 2h ago (Azure VM app-01)"), for
7 days after the discovery that last found them; public addresses are not
counted (see
[Addresses seen on the network](ipam.md#addresses-seen-on-the-network)).

A VPN gateway and a local network gateway list their connections (status,
BGP or static, bytes in and out, remote address space). An ExpressRoute
circuit lists its provider, bandwidth and peerings. An Azure Firewall lists
its DNAT rules (where they come from, collection, priority, protocols,
source, destination address and ports, translated address and port): those
of its classic NAT rule collections, or, for a firewall run by a firewall
policy, those of the NAT rule collections in the policy's rule collection
groups, after those of its parent (base) policies, which Azure applies
first, each marked with its policy and rule collection group. The network
and application rules of a policy are not collected.

### Load balancers, application gateways and private endpoints

These services are not drawn. As for the AWS services (see
[aws-topology.md](aws-topology.md)), their VNet's details list them, a table
per service with the same columns (name, resource ID, kind, state,
endpoints, IP addresses, subnets, network security groups, details), and
one **Service endpoints** table with a row per private address. Those
addresses are hosts of the VNet: the search box finds the VNet by a
service's name, DNS name or address, and typing the address in Path Mode
picks the VNet. Public addresses are listed, not made hosts of the VNet.

| Service | What is collected |
|---|---|
| Load balancers | SKU, internal or public, every frontend (private address and subnet, or public IP), the number of backend pools, and the load-balancing and inbound NAT rules (protocol, frontend port or range, backend port). A public load balancer sits in no subnet; it is listed in the VNet of its backends (their network interfaces, or the VNet an IP-based pool names) |
| Application gateways | SKU and tier, operational state (Running, Stopped), the private and public frontends, the subnet its instances run in, every listener (protocol, port, host names; the host names are its DNS names) and whether a web application firewall (configuration or policy) inspects its traffic. Certificates are not read |
| Private endpoints | Its subnet and address (the DNS configurations Azure reports, else its IP configurations), its network interface, the resource it reaches (ID, name and type: a storage account, a database, a Private Link service), the sub-resources (group IDs) and the state of the connection |

Their state is shown, and tracked by the availability tracker as services
(see the end of this page).

They are path trace ends (`docs/path-trace.md`, "Managed cloud services"):
a service's private address places in its subnet, the subnet's network
security group is checked, and the hop names the service and the
load-balancing or inbound NAT rule, or the application gateway listener,
that takes the protocol and port asked about (none: blocked). A private
endpoint's DNS name, as collected, can be typed instead of its address. A
public frontend with exactly one private frontend (an application gateway)
is delivered to it; a public load balancer's public address ends the trace
at the load balancer, as its backends are not collected by address. A flow
to an Azure Firewall's public address meets its DNAT rules: the first that
takes it translates the address (and the port) and the flow goes on from
the firewall to the translated address; none blocks it. The Cato egress
check covers the public frontends delivered to a private address, with the
subnet's network security group, and the DNAT rules whose source addresses
name a Cato allocated IP.

## The Azure check of a path

When both ends of a path are subnets or IP addresses and at least one is in
a VNet, Plexus checks the flow against what discovery collected. Between two
subnets or addresses the path is traced hop by hop across every device on
the map, and the hops in Azure list these checks as their items; see
[path-trace.md](path-trace.md). The **Traffic** box works as for AWS.
`GET /api/sources/azure/reachability` still answers the Azure part on its
own.

- **Effective routes.** Plexus rebuilds what Azure applies to the source
  subnet: the VNet's address space, the address space of every connected
  peering, the ranges behind the gateway (the VNet's own, or the hub's when
  the peering uses remote gateways), the internet, and the routes of the
  subnet's route table, which override the rest. The longest prefix wins;
  on a tie a user route beats a gateway route beats a system route. The
  reply is routed the same way from the other end.
- **VNet peerings.** A peering only carries traffic between its two VNets.
- **Gateways.** A site-to-site connection carries the address space of its
  local network gateway. A connection Azure reports as not connected is a
  block.
- **Network security groups.** They are stateful. The request must pass the
  group of the source subnet and interface outbound, then the group of the
  destination subnet and interface inbound, rule by rule in priority order,
  default rules included. `VirtualNetwork` covers the VNet, its peered VNets,
  the ranges behind its gateways and, as in Azure, the prefixes of the user
  routes of the subnet's route table, so a branch that reaches the subnet
  through a route to a virtual appliance is let in by `AllowVnetInBound`
  (and a default route to an appliance makes the tag cover every address);
  `Internet` covers public addresses. When a `VirtualNetwork` rule decides
  for an end that is not in the VNet, the item says what put it in the tag:
  *10.9.0.0/22 is in VirtualNetwork: Azure counts the prefixes of user
  routes in VirtualNetwork, and route to-branch (10.9.0.0/22) of route
  table rt-hub on subnet files (10.1.2.0/24) sends it to Virtual appliance
  10.1.0.6 (virtual machine vmx-hub-1)*, or the peering or gateway
  connection it is behind.
  The interface's group is checked when an end is typed as the **IP address
  of a virtual machine**. In a path trace across the map, a flow to a
  virtual machine's public IP is delivered to its private address, and both
  groups are matched against the address the flow left its own network with
  (a Cato allocated IP, or an unknown public address when Cato leaves from a
  PoP's shared one: only a rule for every address decides it); see
  [path-trace.md](path-trace.md#ends-clouds-and-the-internet).

*Check incomplete* means one of:

- the route hands the traffic to an Azure Firewall, whose network and
  application rules are not collected, or to a virtual appliance that is not a Meraki appliance on
  the map
- the address is reached over BGP or ExpressRoute, whose learned routes are
  not collected
- a rule names a service tag other than `VirtualNetwork`, `Internet` and
  `AzureLoadBalancer`, or an application security group

Limits: only IPv4 can be typed in Path Mode. Azure Virtual WAN hubs are not
collected. Load balancers, application gateways, private endpoints and the
DNAT rules of an Azure Firewall are collected and listed but do not take
part in the check: a flow to one of their addresses is not traced through
them.

## Virtual machines

Every VM of a discovered subscription (resource type `vm`) is also mirrored
as a virtual machine under **Assets > Virtualization**, in a cluster of type
*Azure* per subscription and region, with one interface per NIC and its
private and public addresses. The network API reports no power state, so a
VM found by the discovery is active. vCPUs and memory are not collected.
See [Virtualization](virtualization.md#cloud-instances-as-virtual-machines).

## Availability tracking

Each collection also records the state of what it reports, shown under **Monitoring > Availability & SLA > Integrations** with uptime, outages and alerts: the virtual machines drawn on the map, virtual network gateways, firewalls, NAT gateways and ExpressRoute circuits (devices), gateway connections (VPN connections: Connected is up, NotConnected is down), ExpressRoute connections (circuits), VNet peerings and gateway attachments (links), and the load balancers, application gateways and private endpoints listed in the VNet details as services: an application gateway by its operational state (Running up, Stopped down), a private endpoint by the worst of its provisioning state and its connection (Approved up, Pending unknown, Rejected or Disconnected down), a load balancer by its provisioning state (Succeeded up, Failed down; see [Cloud managed services](meraki-topology.md#cloud-managed-services)). VNets and local network gateways are left out. The state mapping, alerting and retention are described in [Meraki in the Topology Map](meraki-topology.md#availability-tracking).

### Gateway connection and ExpressRoute traffic

Each discovery reads the traffic of every gateway connection (site-to-site
IPsec, VNet-to-VNet and ExpressRoute) and every ExpressRoute circuit from
Azure Monitor, with the metrics batch API (`azure-monitor-query`
`MetricsClient`, `POST https://<region>.metrics.monitor.azure.com/subscriptions/<id>/metrics:getBatch`;
RBAC action `Microsoft.Insights/Metrics/Read`, part of Reader and
Monitoring Reader): one call per resource type, region and 50 resources
(Microsoft's limit for one batch), over the last three hours at one-minute
grain, ending ten minutes before the discovery:

| Resource | Azure Monitor metrics (aggregation) | Sample |
|---|---|---|
| Gateway connection (`Microsoft.Network/connections`) | `BitsInPerSecond` "Bits ingressing Azure per second", `BitsOutPerSecond` (Average; no dimensions) | in / out: the mean of the five minutes' values |
| ExpressRoute circuit (`Microsoft.Network/expressRouteCircuits`) | `BitsInPerSecond`, `BitsOutPerSecond` (Total: each minute is the sum over the circuit's peerings and its primary and secondary links) | in / out: the mean of the five minutes' sums |

Each five-minute bucket becomes one sample of the connection's entity (a
VPN connection, or the ExpressRoute connection's circuit entity) or the
circuit's device entity, received / sent by Azure; a bucket missing either
direction gives no sample. Availability tracking stores each bucket once,
at its end time (the three hours span three hourly discoveries), with daily
rollups; the newest shows in the connection's or circuit's details
(*Traffic*), the history and the average traffic in **Monitoring >
Availability & SLA > Integrations**. A refused or failed read is one
warning in the discovery report (section `link_metrics`, with the action to
add) and does not stop the removal of what is gone. Without
`azure-monitor-query` (it is in `requirements-cloud.txt`) nothing is read.
The connection's own `ingressBytesTransferred` / `egressBytesTransferred`
are shown as before but not used for rates: a list call may not fill them.

Not read: Azure Monitor has no latency, jitter or loss metric for a gateway
connection, a VPN gateway or an ExpressRoute circuit (their metrics are
traffic, packets, drops, BGP and ARP availability), so none is stored and
the latency, jitter and packet loss SLA targets are *no data* for them.
Network Watcher Connection Monitor measures round-trip time and failed
checks, but between the agents and endpoints a user configures, not for a
connection Plexus tracks; a synthetic probe across the tunnel
([Service monitoring](service-monitoring.md)) is the way to measure one.
Azure Government and Azure China (other metrics endpoints) are not read.
Not checked against a live subscription.

### Alerts between discoveries

Fired Azure Monitor alerts and Resource Health availability (a resource
`Unavailable` or `Degraded`) are read every five minutes with the same
credentials (the Reader or Monitoring Reader role covers both) and raised as
alerts on the entity they name. See [AWS and Azure Alerts](cloud-alerts.md).

## API reference

| Method | Path | Notes for Azure |
|---|---|---|
| `POST` | `/api/cloud/accounts` | `{"provider": "azure", "name", "account_identifier": "<subscription id>", "auth_config"}` (admin) |
| `POST` | `/api/cloud/accounts/{id}/discover` | Run discovery; the map updates when it succeeds (admin) |
| `POST` | `/api/sources/sample?provider=azure` | Add / refresh the demo subscription |
| `GET` | `/api/topology` | Azure nodes carry `source: "meraki"` and a `meraki` reference whose `provider` is `azure` and whose `org_ref` is `-2` |
| `GET` | `/api/sources/nodes?org_ref=-2&node_id=…` | Detail sections of one Azure node |
| `GET` | `/api/sources/subnets` | Includes the subnets of every VNet (`provider: "azure"`, `site_id` is `subscription:resource group:vnet`) |
| `GET` | `/api/sources/azure/reachability?source=&destination=` | The Azure check of a flow. Optional `protocol`, `port`, and `source_vnet` / `destination_vnet` for a range that exists in several VNets. Same answer shape as the AWS check |
