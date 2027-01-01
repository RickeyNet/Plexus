# F5 BIG-IP

Add a BIG-IP management address to see the appliance and its peers on the
map. Plexus reads iControl REST without changing the device configuration.
To try it without a device, open **Topology > Sources > Load Sample > F5
BIG-IP**. **Reload Sample** refreshes the same invented pair. Sample data
needs no password and is never collected on a schedule.

## Where it is and what you need

1. As an administrator, open **Topology > Sources > Add Source > F5 BIG-IP**.
2. Give the source a name and an HTTPS management address, for example
   `https://bigip-a.example.com`. Include the port if it differs from 443.
3. Enter a read-only account and password. The account needs API access
   and read rights in the partitions you want to collect. Leave **Login
   provider** at `tmos` unless the account uses another provider.
4. If the management server uses a private certificate authority, paste
   its CA certificate in PEM form. Never paste a private key. Plexus always
   verifies the server certificate.
5. Choose **Add F5 BIG-IP**. Plexus saves the source, checks access and
   starts the first collection. Review the management addresses, choose
   an inventory group and select **Import** to add the selected devices.
   Closing the dialog skips import. Use **Import Devices** on the source
   later. Existing hosts keep their settings.

## Collection and changes

**Collect Now** refreshes the source once. To collect periodically, turn on
**Auto-collect sources** and save the schedule. In **Edit**, leave
**Auto-collect** on and choose an interval of 5 to 1440 minutes, or 0 for
the shared interval. Wait for a running collection to finish before editing
or deleting the source.

The password is stored encrypted. Leave it empty on an edit to keep it.
Changing the address or trusted CA requires entering it again. The first
collection records the **Chassis ID** when available. A different ID stops
collection. After confirming a replacement, clear the ID and save. Editing
the schedule keeps the recorded ID. If another save conflicts with yours,
reopen **Edit** to review the current settings before trying again.
**Delete** removes the source, stored password and collections. Imported
inventory hosts remain.

## Configuration backups

Import the appliance into inventory. The next collection backs up the
settings of the appliance that answered. For a pair, add a management
source for each appliance. If you already imported both through the first
source, add and collect the second source. You do not need to import the
peer again. Its inventory record, monitoring link and backup history stay
in place.

Plexus matches the peer's chassis ID and management address to its
inventory record. Collections and policies use the peer's own login for
its backups. If more than one other source reports that chassis ID,
Plexus skips the peer rather than choosing between them.

In **Configuration > Backups**, search **Devices** or use **History > Diff**
to compare captures. To take a fresh backup between collections, create a
group policy and choose **Run Now**. Choose **None (OPNsense and BIG-IP
only)** for a group without SSH devices. BIG-IP uses the source login.
An unchanged read checks the previous backup again. A missing collection
of settings or an incomplete list of members leaves the last good backup
in place. A failed policy run shows the reason in **History**.

The text covers device and failover settings, virtual servers, attached
profile and rule names, pools and configured members, self IPs, routes,
SNAT pools and SSL profile certificate references. It omits traffic
counters, live health, rule bodies, private keys and passphrases. The
[usual backup access and masking rules](config-backups-and-drift.md) apply.

**Config Drift > Capture Snapshot** uses the newest successful backup.
Choose **None** for the credential. Once a baseline is set, the scheduled
drift check picks up changed backups. Review changes on the appliance or
accept the new baseline. **Restore and revert are unavailable**: the
read-only API supplies selected settings, not a recovery archive.

## Test Login

If the appliance does not report its version in the device list, **Test
Login** also checks access to software volumes and reads the active version.
It checks read access to the network, system health, interfaces, client and
server SSL profiles and certificate files. Grant access across the partitions
you want to monitor. A missing permission produces a collection warning.

| Message | What to check |
|---|---|
| User name or password refused | Check both fields and the login provider. |
| Certificate not trusted | Check the host name, expiry and issuing CA. |
| Missing permission | Check API access, the account's role and its partition access. A successful sign-in alone does not prove it can read the devices. |

If the device list cannot be read, the previous snapshot stays on the map.
If only part of a collection fails, open the warning count to see which
read failed.

## Availability and SLA

Open **Monitoring > Availability & SLA > Integrations** and choose
**F5 BIG-IP**. Open a row for outage history and uptime. Under **Configure
> SLA Targets**, choose **Integration**, **F5 BIG-IP** and **Uptime %**.
You can cover everything or choose one of these groups:

| Applies to | How Plexus reads the state |
|---|---|
| Devices | Active and standby are up. Forced offline is degraded, offline is down. |
| Traffic groups and configuration sync | Each floating traffic group has a role per device. Switching between active and standby raises a failover alert even if both stay up. A lone working member is degraded. Pending changes, sync failure and disconnection degrade sync without counting a traffic outage. |
| Certificates | A certificate in use is degraded from 30 days before expiry. A missing date means unknown. |
| Virtual servers, pools and pool members | Available is up, temporarily unavailable is degraded, offline is down. A working pool with an enabled member down is degraded. Names include the partition and each member belongs to its own pool. |

Degraded time counts as available. Disabled services, forced-offline members
and unknown health are excluded from uptime. A disabled member does not
lower its pool's state. A failed read leaves the last observation in place;
an unreachable management address does not mark the services down.
Plexus records changes on collection and resolves state alerts on recovery.
An SLA alert resolves when the measured window meets its target again.

Where reported, the service history shows current connections and traffic
in and out, with daily summaries. Traffic is the average in bits per second
between collections. The first reading, a counter reset or a gap over
three hours gives no rate. The source does not measure latency, jitter or loss.

## Appliance health

Open the device on the topology map for its latest readings, including the
individual disks, sensors, interfaces and high availability groups. For
history, open the device under **Monitoring > Availability & SLA >
Integrations**. Each collection records the following readings and updates
their daily summaries. To measure both members of a pair, add each management
address as a source. A standby device reports its own health too.

| Reading | Built-in alert |
|---|---|
| Average CPU use, memory use and Traffic Management Microkernel (TMM) memory use | Warning at 90%, critical at 95% for each |
| Fullest logical disk (volume group allocation, not file system usage) | Warning at 90%, critical at 98% |
| Power supplies down | Critical if any fail |
| Fans down | Warning if any fail |
| Hottest temperature in °C | Critical if any sensor reaches its own reported high limit |
| Interfaces down | Warning if any are down. Disabled and uninitialized ports do not count. The map also shows cumulative traffic and errors. |

Use the **BIG-IP** readings in alert rules and suppressions for other
thresholds or planned work. A failed read leaves a gap and does not clear
an existing health alert. Virtual appliances may omit physical sensors.

## Virtual server certificates

**Monitoring > Devices > Certificates** lists each certificate or chain
file referenced by a virtual server's client or server SSL profile, including
inherited profiles. Search by virtual server path to find shared certificates.
The list is read only. The device on the map also lists unused certificates;
these do not raise alerts.

At collection time Plexus warns within 30 days of expiry and raises a critical
alert within 7 days and again at expiry. A renewal clears the old alert.
A bundle uses the date the device reports. If the certificate files or
profile assignments cannot be read, Plexus keeps the last tracked list.

## Topology map and path trace

The appliance that answers is drawn with its failover peer, joined by an HA
link, and with a link to the gateway of each static route. A gateway that
is an inventory device is that device on the map. The appliance's details
list its **Connected subnets** (one row per self address, with its VLAN)
and **Static routes**; the subnets can be picked as the ends of a path.

In [Path Mode](path-trace.md) a flow to a virtual server goes through the
appliance:

- The virtual server that listens for the address, port, protocol, source
  and VLAN translates the destination to a pool member that is up. Members
  that are down, disabled or forced offline are passed over. One member is
  followed; the hop names the pool and the member.
- Automap changes the source to a floating self address of the VLAN that
  reaches the member, or to the fixed one when there is none. A SNAT pool
  changes it to the pool's first address. The replies are translated back
  both ways.
- The appliance drops what no virtual server listens for, a flow sent
  straight to a pool member included. A forwarding virtual server routes
  its traffic on unchanged.
- **Blocked**: the virtual server is disabled or of the reject type, has no
  pool, or no member of its pool is up.
- **Could not be decided**: an iRule is attached, the pool or the state of
  its members was not read, no monitor checks the members, the SNAT pool
  was not read, address translation is off, or an address is in a route
  domain other than 0. The hop says which.

The most specific virtual server decides, as on the appliance: the longest
destination mask, then the longest source mask, then a port before any
port. A disabled virtual server keeps its address, so a wider one does not
take its traffic.

For this Plexus reads three more collections with the same account: the
self addresses (`/mgmt/tm/net/self`), the static routes
(`/mgmt/tm/net/route`) and the SNAT pools (`/mgmt/tm/ltm/snatpool`). A read
the account may not make is a warning on the source and changes nothing
about availability. Without the self addresses the appliance is on the map
with no networks and a trace passes it undecided; without the routes a flow
that needs one is undecided.

A standby appliance carries no traffic and gets no networks of its own: add
the active one as a source, or both, and the map shows the networks from
the one that is active.

## Software versions, advisories and end of support

Each collection puts the appliance and every peer it lists on the
**Software** page as platform **F5 BIG-IP**, with the version each one
reports (`17.1.1.3`). An appliance that reports no version is left out.
Virtual servers, pools and members have no version.

**Advisories.** Plexus has no automatic source for F5 security advisories.
F5 publishes them as knowledge articles on its support site, which an
automated client cannot read, so nothing is synced. Until you add one, the
platform shows as not covered by any advisory source. To track an advisory,
add or import it on the **Advisories** tab with platform **F5 BIG-IP** and
the affected versions from the article's table, one specification per
affected branch: for example `17.1.0..17.1.1.2` when the fix is in
`17.1.1.3`. An appliance on `17.1.1` matches and gets an alert; one on
`17.1.1.3` does not. See
[affected version specifications](software-versions.md#affected-version-specifications).

An engineering hotfix keeps the version and changes only the build. The
build and edition are shown on the appliance in the map but are not part of
the tracked version, so an advisory fixed only by a hotfix still matches
that appliance. Acknowledge the alert after checking the hotfix.

**End of support.** Plexus has no built-in end-of-support dates for BIG-IP.
They are in F5's software support policy article, which could not be read
for the same reason, and Plexus does not ship dates that were not checked
against the vendor's page. Until a date is entered the status is
**Unknown**, never supported. To set it, add a series under
**Software End of Life** on the **Versions** tab: platform **F5 BIG-IP**,
the release branch as the series (`17.1` covers `17.1.1` and `17.1.1.3`,
not `17.10.0`), and the end of technical support date from the policy.
Plexus then warns before the date and raises an advisory for the branch
once it has passed. See
[software end of life](software-versions.md#software-end-of-life).

## Limits

New inventory hosts get their status from this source. To ping them
independently, set their monitoring mode to **Ping**. The collection
reports software versions; advisories and end-of-support dates need manual
entry or import, as described above.
There is no separate status pass between collections.
Path trace follows one pool member per virtual server and reads the
appliance as of the last collection: a member that went down since is
still followed until the next one. Local traffic policies, packet filters,
SNAT and NAT objects outside virtual servers, dynamic routes and route
domains other than 0 are not read. The names of the three network
collections and of the forwarding and reject properties come from the
vendor's documentation and have not been checked on an appliance.
Releases before 13.1 are refused when identified.
The sample is based on documentation; live release and role coverage
has not been verified.

## Who can do what

Administrators add, edit, test, import and delete sources. Users with
**Modify** for Topology and unrestricted inventory access can collect
sources and load sample data.

## API

Use the shared [API](api-reference.md) with provider `bigip`. The password
goes in `api_key`; `username`, `login_provider` and `ca_pem` go in `options`.

```text
GET    /api/sources
POST   /api/sources
PUT    /api/sources/{org_ref}
POST   /api/sources/{org_ref}/validate
POST   /api/sources/{org_ref}/build
GET    /api/sources/{org_ref}/importable-devices
POST   /api/sources/{org_ref}/import-devices
POST   /api/sources/sample?provider=bigip
DELETE /api/sources/{org_ref}
```
