# Appgate SDP in the Topology Map - Usage Guide

The Topology page (**Network → Topology**) can include an Appgate SDP
collective alongside the devices Plexus discovers itself and the other
sources. The collective's sites, Gateways, Controllers, Portals, LogServers
and Connectors, and the users connected with the Appgate Client, appear on
the same map, are covered by the same search box and Path Mode, and are
included in the HTML export, IPAM and the Software page.

An Appgate collective is handled like a Palo Alto Panorama: it is added,
collected and deleted from the same dialog, and everything in
[meraki-topology.md](meraki-topology.md) about the map, search, collection
history and the HTML export applies to it as well. This guide covers what is
different.

- Permission: the `topology` feature to view, `topology.write` to collect or
  delete snapshots, admin to manage entries and passwords
- API: `/api/sources/*` with `provider: "appgate"`

## Quick start

1. Open **Network → Topology** and click **Sources** in the toolbar.
2. **Preview without credentials.** Click **Load Sample**, then **Appgate
   SDP**. A demo collective is added to the map. Delete it from the same
   dialog when you are done.
3. **Add your collective.** Click **Add Source**, then **Appgate SDP**, and
   enter a name, the Controller address, the identity provider, the admin
   user name and its password.
   Adding goes on by itself to checking the credentials, the first collection
   and an offer to import the devices into the inventory; see
   [After adding a source](meraki-topology.md#after-adding-a-source).
4. **Check the login.** Click **Test Login**. It signs in, reads the number
   of sites and appliances, signs out and reports what the Controller
   answered (`Login OK: Appgate SDP peer v22, 3 sites, 8 appliances`).
5. **Collect.** Click **Collect Now**. When it finishes the map updates.

Collection runs when you click **Collect Now**, and on a schedule (hourly by
default) as described in [Scheduled collection](meraki-topology.md#scheduled-collection).
The map shows the most recent collection until you run another.

### Credentials

- **Controller address**: the admin interface of any Controller of the
  collective, `https://host[:port]` (usually port 8443). Plexus adds
  `/admin`; a trailing `/admin` you type is dropped. Only `https` is
  accepted, no path or query, and redirects are never followed, so the
  password cannot be sent elsewhere. Turn off **Verify the Controller certificate** for a
  Controller with a self-signed certificate. The address passes the
  [outbound address check](webhooks.md#outbound-address-check) when saved
  and when a collection connects: a cloud metadata address and a name that
  does not resolve are refused, private addresses too when
  `APP_SSRF_BLOCK_PRIVATE=true` (list the Controller in `APP_SSRF_ALLOW`).
  A refusal fails the collection like a Controller that cannot be reached.
- **Identity provider**: the identity provider the admin user signs in
  with (`local` by default, the built-in local database).
- **Username** and **Password**: an admin user whose admin role can read
  the collective (a role with the **View** privilege on appliances, sites,
  policies, entitlements, conditions, ringfence rules, IP pools, identity
  providers, global settings, the licence and the session information is
  sufficient). Plexus only reads: it never changes the collective.
- **MFA must be disabled for this API user.** The admin login API has no
  second factor, so a user that is asked for one cannot be used: the test
  says *the API user must be exempt from admin MFA*.

The password is stored encrypted and is never returned by the API or shown
in the UI again. The token the login answers with is kept in memory for the
collection only, sent only in the `Authorization` header, and the session is
signed out when the collection ends. Plexus signs in with a device ID that
is the same for every collection of one Controller and user, so the
collective sees one admin device.

The peer API version is read from `/admin/version` and the newest one both
sides speak is used (peer v17 to v25; an older or newer Controller is refused with its version).

## On the map

Appgate data appears when the group filter is **All groups**.

| On the map | What it is |
|---|---|
| Site box | One Appgate site, named as in Appgate |
| Gateway (firewall icon) | Each Gateway of the site, by name. Gateways of a site are active/active: the first one shows the site's details and owns its network ranges in Path Mode and IPAM |
| Controller, Portal, LogServer, Connector | The other appliances of the site, in the same box (an appliance with several roles is named after all of them, `Appgate Controller / LogServer`) |
| **Appgate SDP** box | The **Appgate Collective** node, and the appliances that belong to no site |
| Management link | Each appliance's link to the collective: **Appgate Controller** for a Controller, **Appgate peer link** for the rest, red when the appliance is offline. It carries no traffic and Path Mode ignores it |
| **Appgate clients** box | One person icon per user connected with the Appgate Client when the collection ran, labelled with the user name (and the device when two sessions share a name) |
| Dashed tunnel | **Appgate tunnel**: one from each user to each Gateway it has a tunnel to |

A Gateway's colour follows its health: healthy is online, warning or busy is
alerting, error or offline is offline. A suspended Gateway (it takes no new
sessions) is alerting, and an appliance that is not activated is unknown.

Without the per-user access details (turned off, or past the
500-user cap) a user is drawn without its tunnel address and linked to the
collective node, since which Gateways it uses is not known.

### Device details

Click a Gateway for its tabs:

- **Device**: name, roles, site, health and its details, appliance and
  peer version, client and admin interface, sessions, CPU, memory and disk,
  whether it is activated or suspended
- **Interfaces**: each NIC address with its subnet, DHCP and SNAT; the
  **Allowed destinations** of a Gateway that limits where clients may go
- **Routing**: the configured static routes
- **VLANs**: the site's **Network ranges** (its network subnets, with the
  comment after `#` as the name, and the networks of its Gateways'
  interfaces), **Protected resources** (every host of the site's
  entitlements) and **Name resolution** (DNS, AWS, Azure, GCP and ESX
  resolvers)
- **Firewall**: the **Entitlements** of the site, one row per action, with
  the conditions and the policies that grant each one
- **VPN**: the **Connected users**, with their tunnel address, public
  address, client, OS, connection time and how many of their entitlements
  the Gateway grants

Click a user for who it is (identity provider, device, OS, client version),
where it connects from (public address, coordinates), which Gateways and
sites it is connected to with its tunnel address and policies, the
**Entitlement results** (which entitlements it holds, and how each condition
came out) and the **Firewall rules** each Gateway applies to it.

Click the **Appgate Collective** node for the collective summary (name,
peer version, counts, licence) and the tables of every appliance, site,
policy, entitlement, condition, ringfence rule, IP pool and identity
provider.

The collective node also lists **All users**: every user the collective
knows, connected now or not. The users connected when the collection ran
are listed as *connected* with their tunnel address, public address and
device; every other user with a device on-boarded to the collective (the
Controller's list of registered devices) is listed as *disconnected*, with
the device last seen and when (**Known from** *The source's user list*). A user with
several devices is listed once. A user seen by an earlier collection who is
in neither list stays listed as *disconnected* for 180 days after they were
last seen. A user who is not connected has no tunnel address now, so it is
not drawn on the map, has no subnet and cannot start a trace: the table is
there so the search box finds them. The collective summary counts the
**Registered users** (distinct users with an on-boarded device).

### Search and Path Mode

The toolbar search covers everything collected: appliance names and
addresses, site names and subnets, entitlement names, and users by name,
device, tunnel address or public address, and every user in **All users**,
connected or not.

In **Path Mode** a site's network ranges can be picked like any subnet. A
connected user is in the subnet list by name, with the tunnel address
(`dana.reyes (10.253.0.11) - Appgate clients`). Typing the user's name, device
name or address, picking the entry, or clicking the user on the map starts
the trace at that user. A trace from a user runs **user → Gateway**: the
user routes what its entitlements cover (the subnets of its Appgate firewall
rules) to the Gateway that grants them, and the Gateway applies the
**Entitlements** rule set of its site, first match wins:

- a rule's sources are the tunnel addresses of the connected users that hold
  the entitlement on that Gateway, its destinations the entitlement's hosts,
  its protocol and ports those of the action (`tcp_up 443`); a `*_down`
  action is the same rule from the resource to the users
- what no entitlement allows is blocked (**the default action denies it**)
- a host that is a name (`intranet.acme.example`, `dns://...`, `aws://...`)
  cannot be matched on addresses: a flow it may cover is *unknown* unless
  another entitlement allows it
- an entitlement no connected user holds has no rule; the Gateway lists it
  as a note
- without the per-user access details any user may hold an entitlement: the
  rule says so (*users granted by policy*, and each condition), and the
  trace is *unknown* where it matches

The Gateway routes the replies back over the tunnel by a `/32` route to each
user's tunnel address. Traffic a user sends that no entitlement covers has
no route on the user (the Appgate Client splits the tunnel and sends it out
directly), so a trace to the internet ends at the user with *No route*,
unless a site is the user's default gateway. When a site translates client
addresses (**SNAT to gateway**), the Gateway hides the IP pool behind its
own address; when it does not, the Gateway notes that the site must route
the pool back to it. See [path-trace.md](path-trace.md).

The network ranges of every site also appear on the **IPAM** page as
subnets of source **topology**. So do the IP pools the clients get their
tunnel address from: the collective's **VPN address pools** table lists
each pool range as the networks it covers (a range that is a whole network
less its first and last address, such as `10.253.0.1-10.253.3.254`, is
that network, `10.253.0.0/22`), and each is a VPN pool of the collective on
IPAM and in Path Mode. A connected user's own tunnel address is more
specific, so a trace from it still starts at the user. The users own no
subnet of their own on IPAM. The Software page lists every appliance under platform
**Appgate SDP appliance**.

### Addresses in use in IPAM

Each collection that read who is connected also tells IPAM which tunnel
addresses are in use. They are stored as the leases of a DHCP server named
after the source, *<source name> (Appgate SDP)*, on the IPAM page's **DHCP
Servers** list (provider **Appgate SDP**). The first such collection
creates the server and every one replaces its leases; it cannot be synced
or added by hand. Each tunnel address of each connected user, IPv4 and
IPv6, is an *active* lease named after the user's device, with the user:
the `tunIPv4` and `tunIPv6` claims of the user's access details, which
Appgate's claims reference describes as the IP address allocated to the
user from one of the collective's IP pools. An address in no IP pool of the
collective is stored too.

IPAM counts them as addresses seen in use (see [Addresses seen on the
network](ipam.md#addresses-seen-on-the-network)); the subnet drill-down
names the holder: "Appgate SDP remote user" with the user, such as "Appgate
SDP remote user dana.reyes". Each IPv4 IP pool of up to 16,777,216
addresses is a scope of the server (its range, used = the tunnel addresses
in it), which [DHCP pool utilization](monitoring.md#dhcp-pool-utilization)
tracks and alerts on. The **Appgate Collective** node's **IPAM addresses in
use** section says what the collection stored.

Nothing changes when who is connected was not read: the **Connected users**
option off or refused, a Controller with no active session list (its
on-boarded devices say nothing of connections), or, with anyone connected,
the **Per-user access details** option off or refused. A user whose access
details were not read (past the first 500, or refused) has no address
stored, and its pool counts that address as free. Disable the server in
IPAM to stop storing them. Deleting the source keeps the server and its
leases; delete it from IPAM. The sample collective stores nothing.
## What is collected

| Data | Admin API (`/admin/...`) | Option |
|---|---|---|
| Peer API version, sign-in | `GET /version`, `POST /login`, `POST /logout` | always |
| Appliances, their roles, NICs, routes, Connector clients | `GET /appliances` | always |
| Sites, network subnets, name resolution | `GET /sites` | always |
| Collective name, licence | `GET /global-settings`, `GET /license` | always |
| Appliance and site health, versions, sessions | `GET /appliances/status` (`/stats/appliances` before 6.3), `GET /sites/status` | Appliance health and sessions |
| Policies, entitlements, conditions, ringfence rules | `GET /policies`, `/entitlements`, `/conditions`, `/ringfence-rules` | Policies and entitlements |
| IP pools, identity providers | `GET /ip-pools`, `GET /identity-providers` | always |
| Connected users | `GET /stats/active-sessions/dn` (`/on-boarded-devices` on an older Controller) | Connected users |
| Registered users (every device on-boarded, connected or not) | `GET /on-boarded-devices` (not read again on an older Controller, where it is the user list) | Connected users |
| Per-user access: Gateways, tunnel address, entitlements, firewall rules | `GET /session-info/{dn}`, one call per user, 500 users at most | Per-user access details |

**Only sites named like** limits the build to the sites whose name holds
that text; the appliances of those sites, those of no site and every
Controller are kept.

Calls are sent one at a time and spaced out, so a collection does not load
the Controllers. A rate-limit or server error answer is retried after a
pause (honouring `Retry-After`); an expired token is replaced by signing in
again, once; a refusal for lack of privilege is not retried.

The version, the login, the appliances and the sites are required.
Everything else is best-effort: if a call fails, the collection finishes as
**partial**, the map is still built, and the failure with Appgate's own
error message is listed under **Report** in the HTML map. On a Controller
that has no active session list, the on-boarded devices are drawn instead,
as *registered, connection unknown*, and **All users** lists them as
*disconnected*. A failed read of the on-boarded devices leaves only the
connected users in **All users**.

Secrets are never stored: appliance certificates (`httpsP12`), SSH, SNMP
and metrics exporter settings, log forwarder destinations, the credentials
of a site's cloud resolvers and the bind passwords, shared secrets, client
secrets and keys of identity providers are dropped before the snapshot is
saved. The users' traffic, the claims of their devices beyond what
`session-info` reports, and hosts behind a site are not collected.

## Availability tracking

Each collection also records the state of what it reports, shown under **Monitoring > Availability & SLA > Integrations** with uptime, outages and alerts: Controllers, Gateways and the other appliances (healthy is up, warning or busy is degraded, error or offline is down), sites (unhealthy or no active Gateway is down) and appliance peer links. Connected users and the collective node are left out. The state mapping, alerting and retention are described in [Meraki in the Topology Map](meraki-topology.md#availability-tracking).

## API reference

An Appgate collective uses the organization endpoints listed in
[meraki-topology.md](meraki-topology.md#api-reference):

| Method | Path | Notes for Appgate |
|---|---|---|
| `GET` | `/api/sources` | Each entry has `provider`; `appgate_default_options` lists the Appgate collection options |
| `POST` | `/api/sources` | `{"name", "provider": "appgate", "org_id": "<identity provider>", "base_url": "https://controller:8443", "api_key": "<password>", "options": {"username", ...}}` (admin) |
| `POST` | `/api/sources/{id}/validate` | Signs in and counts sites and appliances (admin); needs `options.username` |
| `POST` | `/api/sources/{id}/build` | Start a collection; returns `job_id` |
| `POST` | `/api/sources/sample?provider=appgate` | Add / refresh the demo Appgate collective |
| `GET` | `/api/topology` | Appgate nodes carry `source: "meraki"` and a `meraki` reference whose `provider` is `appgate` |

The options are `username`, `verify_tls`, `site_name_contains`,
`include_appliance_state`, `include_entitlements`, `include_users`,
`include_session_details` and `inventory_enrich`.
