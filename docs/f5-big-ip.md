# F5 BIG-IP

Add a BIG-IP management address to see the appliance and its peers on the
map, follow a connection through a virtual server and get alerts when a
pool loses a member. Plexus reads iControl REST without changing the device
configuration. Monitoring starts with collection, before inventory import.
To try it without a device, open **Topology > Sources > Load Sample > F5
BIG-IP**. **Reload Sample** refreshes the same invented pair. Sample data
needs no password and is never collected on a schedule.

## Where it is and what you need

Use a dedicated read-only BIG-IP account. Leave terminal access disabled.
For all partitions, start with **Auditor**. For selected partitions, consider
**Guest** with access to those partitions and Common. These are starting
points from F5's role descriptions, not roles verified on a live appliance.
Check that the account sees the expected objects, including shared pools and
profiles. A successful call can return only the partitions the account sees.

The Plexus server needs HTTPS access to the management address. Allow token
sign-in (`POST /mgmt/shared/authn/login`) and sign-out (deleting the session's
own token under `/mgmt/shared/authz/tokens/`). The data reads are `GET`
requests. Use this list to check permissions; paths are relative to `/mgmt/tm/`.

| What to check | Read access |
|---|---|
| Identity and version | `cm/device` including the appliance itself. If its version is absent, `sys/software/volume` for the active volume. |
| High availability | `cm/device-group` with devices, `cm/traffic-group`, `cm/traffic-group/stats`, `cm/sync-status`, `cm/failover-status` |
| Local traffic | `ltm/virtual` with profiles, `ltm/virtual/stats`, `ltm/pool` with members, `ltm/pool/members/stats` (falls back to `ltm/pool/stats` on 404) |
| Map and path trace | `net/self`, `net/route`, `ltm/snatpool` |
| Appliance health | `sys/cpu`, `sys/memory`, `sys/hardware`, `sys/disk/logical-disk`, `net/interface/stats` |
| Certificates | `ltm/profile/client-ssl`, `ltm/profile/server-ssl`, `sys/file/ssl-cert` |

### Add the source

1. As an administrator, open **Topology > Sources > Add Source > F5 BIG-IP**.
2. Give the source a name and an HTTPS management address, for example
   `https://bigip-a.example.com`. Include the port if it differs from 443.
   Use the direct address without a path. Plexus refuses redirects.
3. Enter the username and password. Leave **Login provider** at `tmos` for
   a local account. Leave **Chassis ID** blank for the first collection.
4. If the management server uses a private certificate authority, paste
   its CA certificate in PEM form. Never paste a private key. Plexus always
   verifies the server certificate.
5. Choose **Add F5 BIG-IP**. Plexus saves the source and checks access.
   If the check succeeds, the first collection starts. If it fails, use
   **Edit source** and **Save and check again**. See [Test Login](#test-login).
6. Optionally select appliances by management address, choose a new or
   existing inventory group and confirm **Import**. Closing the dialog
   before import leaves the source saved. After collection, **Import Devices**
   on the source lets you return. Existing devices keep their monitoring
   settings. New ones use **From topology source**: the device type is
   ICMP-only, but this mode does not ping it. Choose **Ping only** for
   independent reachability checks.

## Collection and changes

**Collect Now** refreshes the source once. For periodic collection, check
**Auto-collect sources** in **Sources**. In **Edit**, leave
**Auto-collect** on and choose an interval of 5 to 1440 minutes, or 0 for
the shared interval (initially hourly). The saved schedule survives a restart.
Wait for a running collection to finish before editing or deleting the source.

The password is stored encrypted. Leave it empty on an edit to keep it.
Changing the address or trusted CA requires entering it again. The first
collection records the **Chassis ID** when available. A different or missing
ID then stops collection. After confirming a replacement, clear the ID, save
and collect again. Editing the schedule keeps the recorded ID.
If another save conflicts with yours,
reopen **Edit** to review the current settings before trying again.
**Delete** removes the source, stored password and collections. Imported
inventory hosts remain.

## Configuration backups

Import the appliance into inventory. The next complete configuration read
backs up the settings of the appliance that answered. For a pair, add a management
source for each appliance. If you already imported both through the first
source, add and collect the second source. You do not need to import the
peer again. Its inventory record, monitoring link and backup history stay
in place.

Plexus matches the peer's chassis ID and management address to its
inventory record. Collections and policies use the peer's own login for
its backups. If the peer was imported through the other appliance and
multiple sources are pinned to the peer's chassis ID, Plexus skips the
ambiguous backup.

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

**Test Login** on a saved source checks the reporting device and probes the
reads above. It checks software volumes only if the local version is missing.
A denied read can fail this check even for an optional section. A missing
optional endpoint (404) need not fail the check.

| Message | What to check |
|---|---|
| User name or password refused | Check both fields and the login provider. |
| Certificate not trusted | Check the host name, expiry and issuing CA. |
| Missing permission | Check API access, the account's role and its partition access. A successful sign-in alone does not prove it can read the devices. |
| No free tokens or too many sign-ins | Wait for a token to expire or for the sign-in limit to clear before retrying. |

**Collect Now** can still save a partial result. If the device list cannot
be read or does not identify the answering appliance, the previous snapshot
stays on the map. Otherwise check the collection warnings: a missing or
refused section can leave other readings usable. A connection failure or
persistent rate limit can also stop later reads.

## Availability and SLA

Open **Monitoring > Availability & SLA > Integrations** and choose
**F5 BIG-IP**. Open a row for outage history and uptime. Under **Monitoring >
Configure > SLA Targets**, choose **Integration**, **F5 BIG-IP** and
**Uptime %**. Cover everything or choose one of these three groups:

| Applies to | How Plexus reads the state |
|---|---|
| Devices | Active and standby are up. Forced offline is degraded, offline is down. |
| Traffic groups and configuration sync | Each floating traffic group has a role per device. With a complete report showing one healthy member and the rest offline, the remaining member is degraded. Pending changes, sync failure and disconnection degrade sync without counting a traffic outage. |
| Virtual servers, pools and pool members | For enabled services, `available` is up, `unavailable` is degraded and `offline` is down. A working pool with an enabled member down is degraded. Names include the partition and each member belongs to its own pool. |

[Certificates in use](#virtual-server-certificates) also have availability
rows, but no separate choice in the target form. Degraded time counts as
available. Unknown time is excluded. Disabled services and forced-offline or
unchecked members are unknown. A disabled member does not count as a failure;
when all members are administratively stopped the pool is unknown too.

### What raises an alert

- The first state sets a baseline. A change from up to degraded raises a
  warning; a change to down raises a critical alert. Returning to up clears
  the state alert.
  A reported unknown state does neither. An unreachable management address
  leaves the previous readings in place; it does not prove a service outage.
  If the reporting device is offline or forced offline, Plexus skips service
  observations from that collection.
- A floating traffic group's switch between active and standby raises a
  separate failover warning even if both roles are up. Check **Monitoring >
  Alerts** for the device and group. The first role is not a failover.
  If an incomplete read misses the group, its last state still counts toward
  uptime and Plexus keeps its role. If the last role was active and the
  next reading shows standby, Plexus can still warn about the switch.
- A down pool can explain a member outage. A shared pool can be behind
  its virtual servers when all enabled ones are down. Plexus holds the
  dependent alerts while the parent explains the outage.
- The server evaluates [SLA targets](sla-monitoring.md#targets-on-integrations)
  on a schedule. A worsening result raises a warning or a critical breach.
  The SLA alert clears when the measured window meets its target again,
  which can be later than service recovery. No data does not clear it.

State, failover, health and expiry alerts appear in **Monitoring > Alerts**
even before import. [Muting](meraki-topology.md#muting) an entity stops new
alerts for it. Use [notification channels](alert-notification-channels.md)
to send alerts outside Plexus.

### Service traffic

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

Use the **BIG-IP** readings in **Monitoring > Configure > Rules** and
**Suppressions** for other thresholds or planned work. Before an appliance
is linked to inventory, only rules without a device or group scope apply.
A partial sensor
list can prove a failure but cannot confirm recovery. For example, one
failed fan is enough to warn; a later empty fan list does not clear it.
A missing reading can trigger a no-data rule when the collection is
evaluated. Virtual appliances may omit physical sensors.

## Virtual server certificates

**Monitoring > Devices > Certificates** lists each certificate or chain
file referenced by a virtual server's client or server SSL profile, including
inherited profiles. Search by virtual server path to find shared certificates.
The list is read only. The device on the map also lists unused certificates;
these do not raise alerts.

Plexus checks expiry at collection, including the first sighting. It warns
within 30 days and raises a critical alert within 7 days and again at expiry.
These thresholds are fixed. The state is degraded throughout those tiers,
never down. A bundle uses the date the device reports. A missing date means
unknown, not renewal. A renewal clears the old alert. If the certificate
files or profile assignments cannot be read, Plexus keeps the tracked
records until it can confirm what changed.

## Topology map and path trace

Collect the active appliance. Its map links show the peers in its
sync-failover group and the gateways of static routes. A matching inventory
device represents the gateway. Open **Connected subnets** for self addresses
and VLANs, and **Static routes** for the next hops. A standby, offline or
forced-offline appliance supplies no forwarding view. A peer listed by
another appliance does not supply its own networks.

[IPAM](ipam.md#where-subnets-come-from) lists the connected subnets of
the appliance's self IPs under **F5 BIG-IP** in **Used by**. Static routes
help trace a path but do not count as subnets the appliance holds.

In [Path Mode](path-trace.md), trace from the client to the **virtual
address**, specifying protocol and port. For example, in the sample data
`203.0.113.10:443` over TCP translates to `198.51.100.11:80` in `/Common/web`.
Automap changes the source to `198.51.100.1`. Inspect the BIG-IP hop on the
request and reply: the reply reverses both translations.

- Plexus matches destination, source, port, protocol and VLAN. It prefers
  the longest destination mask, then the longest source mask, then a
  specific port over any port. A disabled listener still owns its address.
- The trace follows **one** member reported up, preferring higher priority
  groups. It skips down, disabled and forced-offline members. Automap prefers
  a floating self address on the outgoing VLAN, then a fixed one. For a
  SNAT pool Plexus uses the first usable address.
- **Blocked** includes disabled and reject listeners, a normal virtual
  server without a pool or with all members known to be out of service,
  and traffic with no matching listener when the listener list is known.
  A forwarding virtual server can route traffic unchanged without a pool.
- **Could not be decided** includes a decision that needs an iRule, an
  unread pool or SNAT pool, or a member whose health is unknown when none
  is known up. Plexus cannot follow a member with address translation
  disabled. Read the reason at the hop.

If self addresses could not be read, the map has no networks from that
appliance. A missing route read can leave a path undecided. Check the
source warnings before interpreting the result. The HTML export also
supports BIG-IP traces.

## Software versions, advisories and end of support

**Software > Versions** tracks the appliance and peers from the latest
collection as **F5 BIG-IP**, with the version each reports (`17.1.1.3`).
Only the answering appliance can fall back to its active software volume.
An appliance with no known version is left out.
Virtual servers, pools and members have no version.

**Advisories.** Plexus has no verified feed for F5 security advisories. To
track an advisory, use **Advisories & Field Notices > + Add > Security
advisory** or **Import** on the **Versions** tab. Use platform **F5 BIG-IP** and
the affected versions from the article's table, one specification per
affected branch: for example `17.1.0..17.1.1.2` when the fix is in
`17.1.1.3`. An appliance on `17.1.1` matches and gets an alert; one on
`17.1.1.3` does not. See
[affected version specifications](software-versions.md#affected-version-specifications).

The tracker compares the version, not the build or edition. A hotfix that
changes only the build still matches the advisory. Check **Build** and
**Edition** in the appliance's map details before acknowledging the alert.

**End of support.** Plexus has no built-in end-of-support dates for BIG-IP.
Until a date is entered the software lifecycle status is **Unknown**.
To set it, add a series under
**Software End of Life** on the **Versions** tab: platform **F5 BIG-IP**,
the release branch as the series (`17.1` covers `17.1.1` and `17.1.1.3`,
not `17.10.0`), and the date security fixes stop from the support policy.
Plexus then warns before the date and raises an advisory for the branch
once it has passed. See
[software end of life](software-versions.md#software-end-of-life).

## Limits

- **Freshness.** There is no separate status read between collections.
  Changes that reverse between reads can go unseen. A trace uses collected
  state, not a live connection or a prediction of load balancing, persistence
  or which appliance will take over.
- **Forwarding.** Plexus models route domain 0. It does not evaluate iRule
  bodies, local traffic policies, packet filters, self IP port lockdown,
  dynamic routing or standalone NAT and SNAT objects. Even an allowed path
  cannot establish what those controls would do.
- **What has not been tried on a real system.** The examples use invented
  API replies based on documentation. No live appliance or virtual edition
  was used to verify release compatibility, roles, partition visibility,
  directory login, paging or rate limits, field names, status words, sensor
  units, certificate associations, failover, configuration captures or
  forwarding decisions. Plexus refuses a detected local version below
  13.1. That check does not certify any later release.

## Who can do what

| Action in Plexus | Access |
|---|---|
| View the inventory map | **Topology**, within inventory scope |
| See BIG-IP source details or trace a path through its virtual servers | **Topology** and unrestricted inventory access. Even if you can see an imported appliance in your group, a group-limited map and trace omit source nodes and snapshots. |
| See BIG-IP subnets in IPAM | **IPAM** and unrestricted inventory access, with **Include Topology Subnets** selected |
| Collect now or load a sample | **Modify** for Topology and unrestricted inventory access |
| Add, edit, test, schedule or delete sources | Administrator |
| Import devices | Administrator with Topology and Inventory |
| View health history and certificates | **Monitoring**, within inventory scope. Unlinked readings require unrestricted access. |
| Edit alert rules and SLA targets | **Modify** for Monitoring, within write scope. Integration-wide targets require unrestricted scope. |
| Manage advisories and software end-of-life entries | **Modify** for Software and unrestricted inventory access |

## API

Use the shared [API](api-reference.md) with provider `bigip`. The password
goes in `api_key`; `username`, `login_provider` and `ca_pem` go in `options`.
`base_url` is the management address and `org_id` holds the chassis ID.
The build returns a `job_id` for progress.

```text
GET    /api/sources
POST   /api/sources
PUT    /api/sources/{org_ref}
POST   /api/sources/{org_ref}/validate
POST   /api/sources/{org_ref}/build
GET    /api/sources/builds/{job_id}
GET    /api/sources/snapshots/{snapshot_id}/warnings
GET    /api/sources/{org_ref}/importable-devices
POST   /api/sources/{org_ref}/import-devices
POST   /api/sources/sample?provider=bigip
DELETE /api/sources/{org_ref}
```
