# Cisco Catalyst SD-WAN Manager

Plexus reads **Cisco Catalyst SD-WAN Manager 20.18.1 in single-tenant mode**.
It rejects other Manager versions and tenancy modes. This check applies to
Manager itself, not the software releases on the WAN edges. The integration
is read-only and [has not been verified on a live fabric](#what-has-not-been-verified).

To explore an invented fabric, open **Topology > Sources > Load Sample >
Cisco Catalyst SD-WAN**. Reloading updates the same sample without contacting
Manager. To connect a real fabric, [add a separate source](#add-and-manage-a-source).

| What you want to know | Where to look | When it changes |
|---|---|---|
| Which devices, sites, transports and tunnels are up? | [Availability & SLA](#availability-and-sla) | Each manual or scheduled collection |
| What alarms has Manager raised or cleared? | [Monitoring > Alerts](#manager-alarms) | Separate feed, every five minutes by default |
| Can a particular flow get there and back? | [Topology > Path Mode](#topology-map-and-path-trace) | Uses stored routes, policy and tunnel state |
| Which releases need attention? | [Software > Versions](#software-versions-and-support) | Versions come from collections. Advisory coverage depends on the platform and build. |

## Where it connects and what you need

Use the HTTPS host and optional port, for example `https://manager.example.com`.
Leave out credentials, paths and query strings. The Plexus server must be
able to resolve and reach the address and its outbound access rules must
allow it. Plexus checks the host name and certificate chain. A private certificate
authority can be supplied as a PEM certificate bundle. A redirect is never
followed. The collector does not connect to individual routers.

Use a dedicated local account. The only POST requests sign in and end the
collector's own session. Manager reads use the session cookie and token.
Browser sign-in and single sign-on are outside this collector.

| Read | Starting permissions to verify on Manager |
|---|---|
| Controller and edge lists | Device Inventory: Controller read and Edge read |
| Device status, transport locations (TLOCs), BFD sessions and application-aware routing statistics | Device Monitoring read |
| Site connectivity | RBAC VPN read for the intended VPNs |
| Alarm pages and individual alarm details | Alarms read |
| Installed IPv4 routes on WAN edges | Routing read |
| Active centralized policy, data definitions and site, VPN and data prefix lists | Policy Configuration read |

These are proposed read permissions, not a verified minimum. Check access
in three places:

1. **Test Login** needs the server identity, controller and edge inventory,
   device list and at least one visible Manager with an undisputed role.
   It also checks the site and transport reads and the first page each of
   BFD sessions and path statistics. Optional reads can return warnings.
2. **Collect Now** reads the remaining pages, installed routes and centralized
   policy. Compare the device and site lists with Manager and check a known
   edge's connected networks. An empty result can mean limited visibility.
3. Check the [alarm feed](#manager-alarms) separately. Neither **Test Login**
   nor **Collect Now** reads alarms.

## Manager alarms

In **Monitoring > Alerts**, select **Cisco Catalyst SD-WAN** under **Source**.
The feed entries below the alerts include informational, muted and suppressed
alarms. Select **Show resolved** for cleared entries. Administrators can choose
**Monitoring > Configure > Rules > Vendor alert feeds** to see the last read
and any error per Manager, change the interval, exclude a source or **Poll Now**.
The feed uses the saved login and checks Manager identity and inventory every
five minutes by default, independently of the collection schedule. It skips
the sample. Turning off scheduled collection does not turn off the alarm
feed. To stop polling one Manager, exclude it in the feed settings.

Plexus tracks each alarm by Manager source and alarm ID. For active alarms
eligible to notify, Critical raises a critical alert; Major, Medium and Minor
raise warnings. Other severities and
alarms suppressed by Manager are listed without a notification. Acknowledging
an alarm in Manager does not clear it. Only a newer, explicit clear from
Manager ends the alert. A missing alarm, a device coming back up in a
collection or an unreachable Manager leaves it open. Failed reads retry
automatically with a longer wait between attempts. If an alarm starts and
clears between reads, **Show resolved** lists both times without sending a
late notification.

For recognized device and site connectivity alarms, an existing availability
or device-down alert covers the same outage. Other alarms on that device,
such as certificate problems, remain separate. When a site alarm lists several
devices, they must all belong to the named site. A device match requires a
unique system IP in this fabric and a collection showing that device held
the IP before the alarm began. Alarms from before the first collection or
an IP transfer stay unassigned. Only the corresponding imported host can
carry that alarm; its readers see the rule rather than free text that might
name other devices. Site, ambiguous and unmatched alarms require unrestricted
access. The alarm feed does not change availability or SLA measurements.

The first read covers the previous 24 hours. Later reads overlap the last
completed window by five minutes and catch up after interruptions. An alarm
already active before the first window can be missed. Plexus rechecks up to
25 previously open alarms missing from the window per poll, in rotation.
If a detail is unavailable, the entry stays open. Very busy windows are
split; if even one second reaches the 10,000-record limit the feed reports
the gap rather than skipping it.

## Add and manage a source

1. As an administrator, open **Sources > Add Source > Cisco Catalyst SD-WAN**.
   Enter a name, Manager address, user name and password. If needed, paste the
   issuing CA certificates, without private keys.
2. Choose scheduled collection and an interval in minutes. Zero uses the
   default in **Sources**; otherwise choose 5 to 1,440 minutes. The global
   schedule must also be on. You can
   change the interval later. **Collect Now** runs a collection on demand.
3. Choose **Add Cisco Catalyst SD-WAN**. Plexus saves the source, checks
   access and starts the first collection if the check succeeds. **Test
   Login** on a saved source checks access without publishing a collection.
4. Review the controllers and WAN edges, select the devices and choose an
   inventory group. Nothing is added until you choose **Import**. You can
   close the dialog and return through **Import Devices**. Only devices with
   a unique system IP can be imported. A system IP identifies a device
   within the fabric; it may not be a reachable management address. New
   hosts have the **ICMP-only** device type but use **From topology source**
   for status by default. Import does not set up SNMP polling or configuration
   backups. Plexus matches an imported host by source and
   device UUID. If another host uses the same address or name, the import
   list shows the conflict and leaves that host alone.
5. Wait for collection to finish before using **Edit**. Leave the password blank to keep it.
   A change of address or CA requires the password again. Plexus checks new
   login settings before replacing working ones. After changing the user name,
   password, address or CA, choose **Collect Now** or wait for the next scheduled
   collection before importing. A rejected edit or a schedule change keeps
   the previous device list.
6. **Delete** removes the source, stored password and collections. Imported
   inventory hosts remain.

Plexus encrypts the password and remembers the Manager identity after a
successful check, collection or alarm read. Later reads must match the
saved server details, including tenant, and at least one saved Manager
identifier. If this fails, check the address and which controllers the
account can see. Add a separate source for a new fabric.

| Message | What to check |
|---|---|
| User name or password refused | Use a local Manager account and re-enter the password. |
| Server certificate not trusted | Check the address, certificate name and expiry, then supply the issuing CA if needed. |
| Account cannot read the inventory | Check the account's read permissions and device scope in the table above. A denied optional read is a warning; other data can still be collected. |

## Who can do what

| Action in Plexus | Access |
|---|---|
| View the fabric on the map or trace a flow | Topology and unrestricted inventory scope |
| **Collect Now** or **Load Sample** | Topology **Modify** and unrestricted inventory scope |
| Add, edit or delete a source or **Test Login** | Administrator with Topology access |
| List or import devices | Administrator with Topology and Inventory access |
| View availability and alerts | Monitoring, subject to [object permissions](object-permissions.md). A restricted user can see only entries linked to a host they can read. |
| Create an integration SLA target | Monitoring **Modify** and unrestricted inventory scope |
| Change the alarm feed or use **Poll Now** | Administrator |
| View Manager-collected versions and history | Software access and unrestricted inventory scope. See [Software Versions](software-versions.md) for advisory and settings permissions. |

## How to interpret a collection

- **Device** reachability is Manager's view of the device. Unreachable is
  down. Reachable with normal status is up; warning or error is degraded.
  Failed device authentication, conflicting identities or a device reading
  older than 20 minutes give unknown, not proof of a site outage.
- **Site** connectivity comes from three separate lists: full (up), partial
  (degraded) and down. If any list fails, site state is unknown. Every member of a site
  must agree for the site to have a known state. If an edge appears at two
  sites, both sites have unknown connectivity.
- **Transport** means one edge and transport color, not a physical port.
  A mix of working and failed active BFD sessions is degraded. All BFD
  sessions down outweigh healthy control connections. Without BFD
  counts, control connections alone can supply a reading, labeled control only.
- **Tunnel** means one direction of a BFD session, including both colors and
  the protocol. The state is up or down as reported. A missing, conflicting
  or stale reading cannot establish the state of that direction. A missing
  return path does not prove a failure.

The collector keeps successful sections when another read fails. A refused
read, broken sequence of pages or missing list is distinct from an empty
list. An incomplete inventory cannot replace a complete one. On session
expiry the collector signs in once more, verifies Manager again and starts
the interrupted read from the beginning. A second expiry stops collection.

## Topology map and path trace

On **Topology**, select **Cisco Catalyst SD-WAN**. WAN links show the
edge's transport colors. Each tunnel runs from the
first edge and color to the second. Opposite directions can have different
states. Select an edge to see its connected service networks and installed
overlay routes. With **Include Topology Subnets** and unrestricted inventory
access, [IPAM](ipam.md) lists the connected service subnets. An overlay route
to another site's network does not make the local edge a holder.

In [Path Mode](path-trace.md), pick a connected subnet or enter an address
in it, then choose a destination and traffic. With the sample:

- From `198.51.100.9` at Site 20 to `198.51.100.140` at Site 30, TCP port
  443 follows the installed OMP route in VPN 10. The request passes, but the
  return tunnel is down. For TCP port 23 the first policy sequence blocks
  the request before it reaches the tunnel.
- To `203.0.113.12` on TCP port 443, the policy sends traffic directly to
  the internet through VPN 0. The trace ends at the internet boundary.
  Manager's route table does not give the translated public address, so
  the request is allowed but the reply and overall result are **unknown**.

The HTML export keeps these links and the selected trace. An export with
the tracer can also evaluate new flows from the same collection offline.

Plexus uses the installed IPv4 table on each edge, so the effect of control
policy on route selection is already included. Each hop checks the active
centralized data policy for that site, service VPN and direction (from the
service network or from the tunnel). It checks sequences in order, then
the default action. It understands IPv4 addresses and prefix lists, TCP,
UDP, ICMP, port ranges, accept, drop and direct internet NAT through VPN 0
with a static transport route. An overlay hop needs a unique edge in the
same fabric and a BFD session in that direction with the reported remote
color and encapsulation. The service VPN stays the same across the tunnel.

**Could not be decided** means evidence is missing or ambiguous. Examples
include an unreadable policy, an application match, unsupported steering,
overlapping VPNs on a router, competing routes and a missing tunnel reading.
Plexus does not infer internet access from a transport color, evaluate
local firewall configuration or replay controller route advertisements.
In **Simulate failure**, losing the edge or the service interface the flow
uses can also leave the result unknown: the collection does not establish
which other gateway would take over. Collect again to add forwarding data
to a map made before this feature.

## Availability and SLA

Open **Monitoring > Availability & SLA > Integrations** for the uptime and
outage history of controllers, WAN edges, sites, transports (**Uplinks**)
and directed **Tunnels**. The first reading sets a baseline. A change to
degraded or down can raise an alert; up clears it. A transport alert can
include a likely cause, for example when one color fails while another
still works at the same site. This is an inference from the available
evidence, not a test of a physical circuit.

Degraded time counts as available. Unknown time is excluded.
A failed Manager connection or required inventory read during collection
keeps the last good map but marks the source's tracked states unknown.
Unknown readings neither raise an outage alert nor clear an existing one.

### Planned shutdowns and recovery

An explicit administrative shutdown makes the affected reading unknown.
Shutting down a
BFD session covers its exact reverse direction too. If the stopped session
disappears from the report, a continuing down reading from its peer does
not start an outage. Only a working session or an explicit restart at the
end that stopped it, dated after the stop, ends the pause. A cached **up**
reading from before the stop does not count.

If a router or transport shuts down and both session reports disappear,
Plexus uses the last known pairing to exclude that session from the peer's
failure count. A newer live reading or explicit enable resumes monitoring
the router and its transports unless they were disabled separately. A cached
reachable reading cannot end the pause. A router restart does not cancel
a separate shutdown of a transport or tunnel, even if Manager first
reports that shutdown after the restart. Plexus checks dated device and
transport readings against the restart time. An inventory enable alone
does not establish reachability. The router's state stays unknown until
Manager supplies a device reading from the restart or later. If Manager
then omits the router, Plexus still checks its peer's tunnel counts against
the restart time. Repeating counts from the shutdown cannot start an outage.
The peer's control connections are independent. A disabled transport that
disappears can still explain a site's loss of connectivity. A separate
failed active path can still confirm a site outage.

Manager may count a stopped session as down or leave it out. When the
counts fit either a stopped path or a continuing failure, the transport
stays unknown and the existing failure alert stays open. If a tunnel reports
a failure despite healthy totals, repeating those totals cannot prove
recovery when the tunnel disappears. This includes readings with the same
timestamp. A new healthy total or the failed tunnel's own return can
resolve the conflict.
If more sessions are up than were stopped, at least one path still works.
A control failure then means degraded, even without session details.
The same applies when Manager shows a separate working tunnel but omits
one or both BFD counts.

Restoring the control connections clears a control-only failure even while
the session remains stopped. If another tunnel fails, restoring controls
alone cannot clear the alert. When BFD totals are missing, Plexus waits for
that tunnel to report up or for reliable totals to confirm recovery. If
control readings are missing when the tunnel returns, Plexus remembers
its recovery and can clear the alert when healthy controls return. A control
failure alone cannot confirm a site outage during a planned tunnel stop.

### Tunnel quality and SLA targets

Under **Monitoring > Configure > SLA Targets**, choose **Integration** and
**Cisco Catalyst SD-WAN**. Use **Uptime %** for any tracked type. For
**Tunnels** you can also target mean latency, jitter or packet loss. The
server [evaluates the targets](sla-monitoring.md) and raises alerts for
missed targets. High loss by itself does not change the BFD state.

Each collection requests the last hour of application-aware routing
statistics. Plexus matches both system IPs, both colors and the protocol in
the reported direction. Each direction keeps the probe class of its first
accepted reading. A different or ambiguous class, conflicting readings in
the same second and incomplete sets of pages are skipped. It expects epoch
milliseconds, latency and jitter in milliseconds, and loss from 0 to 100%.
A missing measurement is not zero. After a shutdown or a gap in BFD reports,
history resumes with measurements after the path is seen again. A disabled
transport excludes readings from its shutdown in both directions, even for
tunnels first seen after the transport returns. When a
router takes over a system IP, its tunnels only use measurements after
Plexus sees the new binding. These checks prevent an overlapping hour from
counting planned downtime or a previous router's loss against an SLA.
The history keeps each new timestamp once. Late readings at or before the newest stored time, more than 74
readings per tunnel in one collection, or gaps between collections longer
than an hour can leave gaps in history.

## Software versions and support

Open **Software > Versions** and select **Cisco Catalyst SD-WAN**. Each
device that reports a version has one history per source and UUID, even
after a rename. Plexus uses the device list first, then the same UUID's
inventory record if the version is missing. If neither has a version, the
device stays off the list. The **Version** row in the source keeps the
original build. For example, `v17.09.04a` appears as `17.9.4a` in the
tracker, and `20.12.6.1-42` keeps the build suffix.

| Manager evidence | Platform in Software Versions |
|---|---|
| `vmanage`, `vsmart`, `vbond` | Manager, Controller, Validator respectively |
| `vedge` with model `vedge-C8000V`, `vedge-C8200-1N-4T`, `vedge-C8200L-1N-4T` or `vedge-C8300-` followed by `1N1S` or `2N2S` and `-4T2X` or `-6T` | Cisco IOS XE |
| `vedge` with model `vedge-cloud`, `vedge-100`, `vedge-1000`, `vedge-2000` or `vedge-5000` | Cisco SD-WAN vEdge |
| Unknown or conflicting role, unknown or conflicting edge model, or an unrecognized build format | Cisco Catalyst SD-WAN (unclassified). History is retained. The version number alone cannot identify the OS. |

**Security advisories.** With [Cisco PSIRT](software-versions.md) configured,
Plexus queries plain IOS XE edge releases (16, 17 or 26, three numbers
and an optional patch letter). It skips extra build components rather
than checking a shorter version. If Cisco returns the same advisory for
several operating systems, the edge stays matched only if Cisco confirmed
that release for IOS XE. Older shared records without that evidence need
a new confirmation. Coverage is shown per platform,
so a successful IOS XE sync does not mean every build was checked.

For Manager, Controller, Validator and vEdge, the
[openVuln software lookup](https://developer.cisco.com/docs/psirt/obtain-advisory-by-software/)
has no verified version query. A product search alone cannot establish
which releases are affected. Enter or import the affected ranges from
Cisco's notices for each platform separately, for example `>=20.18.1,<20.18.2`
for Controller. Use the same process for IOS XE builds the sync skips.
Unclassified devices require an explicit unclassified platform and a
parseable release to match a notice. Opaque builds are for history only.

**Software End of Life** uses Cisco's end of vulnerability/security support
for warnings and alerts. The badge details also give the later last date of
contract support. These dates come from the release bulletins for
[SD-WAN](https://www.cisco.com/c/en/us/products/routers/sd-wan/eos-eol-notice-listing.html)
and [IOS XE](https://www.cisco.com/c/en/us/products/ios-nx-os-software/ios-xe-17/eos-eol-notice-listing.html).

| Manager, Controller, Validator | IOS XE edge | Security fixes end | Last support, SD-WAN / IOS XE |
|---|---|---|---|
| 20.6 | 17.6 | 2024-09-30 | 2026-03-30 / 2026-03-31 |
| 20.9 | 17.9 | 2026-09-30 | 2027-03-30 / 2027-03-31 |
| 20.12 | 17.12 | 2027-09-30 | 2028-03-31 / 2028-03-31 |
| 20.15 | 17.15 | 2028-09-30 | 2029-03-30 / 2029-03-31 |
| 20.18 | 17.18 | 2029-09-30 | 2030-03-30 / 2030-03-30 |

vEdge uses the SD-WAN dates for 20.6 and 20.9 only:
[20.9 was the last vEdge release](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/release/notes/vedge-20-9/sd-wan-rel-notes-20-9.html).
These are software dates, not a check of hardware eligibility or a service
contract. The table is built in. Plexus has no verified date mapping for
other series or unidentified software. They show **Unknown** unless a
[series entry](software-versions.md#entries) applies. Entries take precedence;
an IOS XE entry also covers inventory hosts on that release.

## Limits

Plexus expects Manager to send changes in time order. It can handle missing
rows and repeated readings, but it cannot reliably reconstruct events that
arrive out of order. For example, an older shutdown received after a newer
enable can pause monitoring again. If a transport row was missing when a
tunnel failed, older healthy counts delivered later can suggest a false
recovery.

Each dataset has a four-minute budget, with up to 100 pages each of BFD
sessions and path statistics, with 1,000
rows by default and 16 MiB decoded per response. A Manager rate limit can
delay or stop a pass. Plexus stores the retry deadline for that HTTPS origin,
so a new collection on another process also waits before signing in.
The route read covers up to 500 edge tables and 100,000 rows in total.
An incomplete table or one with readings older than 20 minutes is excluded.
If the active policy references more than 100 distinct data definitions,
the policy read fails. Check the collection time before relying on the map.
There is no separate fast status
check or expiry timer when collection stops.

### What has not been verified

The examples use invented Manager responses. No end-to-end check against
a real Manager or WAN edge established any of the following:

- The minimum account rights, login and session renewal behavior, private
  CA setup, rate limits or page sizes on a deployed Manager.
- The field names, status values, timestamps, probe classes and units,
  including how shutdowns and missing sessions affect BFD counts.
- Alarm names, severity, suppression, timing and clear events during a real outage.
- Whether the installed routes, policy and tunnel readings predict actual
  forwarding, failover or internet translation on a particular fabric.
- How deployed models and build strings map to [software coverage](vendor-monitoring-coverage.md#software-versions-and-cve-advisories).

Compare the first collection, a known alarm and a known flow with Manager
before relying on alerts or SLA reports. The sample cannot check those assumptions.

## API

Create a source with `name`, `provider: "cisco_sdwan"`, `base_url`, the
write-only password in `api_key`, `options.username` and optional
`options.ca_pem`. The source schedule fields are `auto_collect` and
`collect_interval_seconds`. The alarm
feed has [separate settings](api-reference.md#vendor-alert-feeds).

```text
GET, POST   /api/sources
PUT, DELETE /api/sources/{id}
POST        /api/sources/{id}/validate
POST        /api/sources/{id}/build
GET         /api/sources/builds/{job_id}
GET         /api/sources/{id}/importable-devices
POST        /api/sources/{id}/import-devices
POST        /api/sources/sample?provider=cisco_sdwan
GET         /api/monitoring/vendor-alerts?provider=cisco_sdwan
GET, PUT    /api/monitoring/vendor-alerts/cisco_sdwan/settings
POST        /api/monitoring/vendor-alerts/cisco_sdwan/poll
```
