# Cisco ACI

Connect one APIC address per fabric to collect controllers, leaf and spine
switches, fabric links and external connections. To explore an invented
fabric without a login, choose **Topology > Sources > Load Sample > Cisco
ACI**. **Reload Sample** refreshes the same source. Samples are never
collected on a schedule.

## Account and permissions

Use a dedicated local APIC account. For broad visibility, assign the
`admin` role with **read-only** privileges in security domain `all`.
Plexus needs no write privileges. A narrower account must at least see
the fabric nodes (`fabricNode`) and the controller's fabric identity
(`infraCont`). A successful check only confirms the objects APIC shows
that account. Compare the devices with the fabric you expect.

In Plexus, use an administrator account with Topology access to manage
the login and Inventory access to import devices. **Collect Now** and
**Load Sample** require Modify on Topology and unrestricted inventory scope.

## Add and schedule a source

1. Open **Topology > Sources > Add Source > Cisco ACI**. Enter a name,
   the APIC HTTPS address (for example `https://apic.example.com`), the
   username and password. Use only the host and optional port.
2. If APIC uses a private certificate authority, paste its CA certificate
   in PEM format. Plexus always checks the server certificate and stores
   the password encrypted.
3. Choose scheduled collection and an interval in minutes, or use the
   default interval. Turn on the global collection schedule in **Sources**
   for automatic collection.
4. Choose **Add Cisco ACI**. Plexus saves the source, checks access and
   starts the first collection after a successful check. On a saved
   source, **Test Login** checks access without saving a snapshot.
   **Collect Now** refreshes the inventory and map. If a scheduled
   collection is already running, setup follows that collection. Choose
   **Retry** if the first collection fails.

| Message | What to check |
|---|---|
| User name or password refused | Check the local APIC username and re-enter the password. |
| Server certificate not trusted | Check the address against the certificate name, the expiry date and the issuing CA. |
| Account cannot read inventory | Check read permission for the named class and security domain. A denied optional read is a collection warning. |
| Saved fabric could not be confirmed | Check the fabric domain and controller serials. Use a new source for a different fabric. |

## Import, edit and delete

Choose devices and an inventory group at the end of setup or return to
**Import Devices**. Nothing is added until you confirm the import. Only
controllers, leaves and spines with a unique usable fabric IP address are
offered. That address may not be reachable from Plexus. New hosts use
source monitoring. A name or address match alone cannot link an existing
host to a fabric. Repeating an import skips already linked devices.

In **Edit**, leave the password blank to keep it. Changing the address
or CA requires entering the password again. Plexus checks login changes
against the same fabric before saving. A failed check leaves the old
settings in place. Changing access clears the previous account's devices
from Monitoring and Software Versions. Use **Collect Now** to refresh both
before importing again. **Delete** removes the login and collection history;
imported inventory hosts remain. Both actions close the source's software
alerts and end its current version records, keeping their history.

## Configuration history

In **Topology > Sources**, choose **Config history** on the Cisco ACI
source. You need Topology and Config Backups read access with unrestricted
inventory scope. A fabric can span many inventory groups. You do not need to
import a switch.

Choose a **Version** and an earlier version under **Compare with**. Each
addition, removal or edit shows the tenant, object class and full APIC
distinguished name, with the values before and after. Choose **Show all
objects** to inspect a single version. Search the displayed version or
comparison by tenant, name, setting, value or APIC user.

Each scheduled collection or **Collect Now** reads selected settings through
the APIC class API. These include tenants, application profiles, endpoint
groups, bridge domains, routing contexts, subnets, contracts, filters,
static bindings, external connections and physical interface settings.
History also records settings the map does not display, such as ARP
flooding on a bridge domain and the service graph attached to a contract
subject.
This is a read-only view of the objects visible to the login, not a full
fabric export or a restore image. Secret fields, descriptions and raw audit
messages are omitted before storage. Learned endpoints, health and runtime
state do not create versions.

Plexus keeps the latest 50 distinct consecutive versions per source, separately
from map snapshots. An unchanged read advances **Last checked**. A failed
configuration class read leaves the last complete version in place. **Test
Login** saves no version. Renaming a source or editing its schedule keeps
history. Changing login access clears the previous account's history.
Deleting the source removes its versions.

On a change, Plexus also requests the APIC audit log (`aaaModLR`). It shows
users and times only for records that name the exact object between its two
reads. For a multi-page result, the time of the object's own page counts.
An edit after that page appears with the next read that sees the new value.
Several users can appear for one object. Keep the APIC and Plexus
clocks synchronized. Missing records or denied audit access leave the user
unknown; Plexus still saves the configuration.

## Topology map and path trace

Open **Topology** after a collection. The map groups switches by pod and
application endpoint groups (EPGs) and external connections by tenant.
Select an EPG to see learned addresses, MACs, paths and which contracts it
consumes or provides. A single line to a leaf can represent several
endpoints. A static binding shows where the group is configured. It does
not tell you where a particular address was learned. Two leaves attached
to the same group or external connection still need a fabric path between
them.

In [Path Mode](path-trace.md), try the sample source with `192.0.2.101`
as the source and `192.0.2.102` as the destination. Set **Traffic** to
TCP port `443`. The Web group consumes the WebAccess contract that Backend
provides. The filter permits HTTPS and reverses the ports for replies.
Try TCP port `22` instead: no term permits it in the enforced VRF, so the
trace reports **Blocked**.

For `203.0.113.9` on TCP port `443`, the sample trace reaches the Transit
L3Out. The most specific external security prefix in the same VRF selects
an external group. The trace checks its contract and follows the matching
border leaf and port. **Could not be decided** means APIC's policy does
not establish an installed route or a return path beyond that connection.
Even when another source lists the destination, a deny stops at the fabric
and a permit still needs evidence of a handoff. A local subnet in another
VRF does not prevent the exit when its ownership is clear.
L2Out attachments appear on the map but do not supply routed exits.

The result models the configuration visible to the APIC login. It does
not show whether a packet actually crossed the fabric. Plexus needs a
unique learned endpoint, a physical leaf port, connected subnets, an
enforced VRF and readable contract and filter data. Between leaves it
needs a single confirmed path through a spine. Routed traffic also needs
a gateway on each local subnet it uses. A subnet marked **No default
gateway** can still locate a host on its own LAN. Overlapping addresses,
protected paths, incomplete reads, conflicting terms, contract or subject
labels and service graphs can prevent a decision. Check collection
warnings and the login's security domains: APIC can omit objects silently.
Collect again after an endpoint moves or if a saved collection predates
these reads.

The HTML map includes the group and port details and keeps a saved trace
to an outside address. With the offline tracer included, type an address
such as `203.0.113.9` and press Enter to trace it from the saved snapshot.

## Availability and SLA

Open **Monitoring > Availability & SLA > Integrations** and select **Cisco
ACI**. Each collection updates device and connection states, outage history
and uptime. An observed change to degraded or down can raise an alert even
before you import the device. A return to up clears it.

| Item | Evidence from APIC |
|---|---|
| Controller | In-service active or standby member. Impaired fitness degrades an available member. Down requires at least two distinct controllers reporting it unavailable and no conflicting report. |
| Leaf or spine | Fabric membership and system state. Discovery and firmware downloads are degraded. Conflicting up and down reports are unknown. |
| Fabric link | Both enabled physical ports, link state and wiring issues. A port down takes precedence over a wiring warning. Parallel links have separate histories. |
| External port | A routed or bridged attachment resolved to a single physical port. A protected pair or port channel alone cannot prove connectivity. |
| Tunnel or routing neighbor | Tunnel interface state, BGP session or OSPF adjacency. BGP **active** is still connecting. OSPF **two-way** can be normal and is treated as unknown. |

Choose **Integration > Cisco ACI** in [SLA targets](sla-monitoring.md#targets-on-integrations)
for an uptime target. Degraded time counts as available. Planned shutdowns,
maintenance and missed observations count as unknown and are excluded.
A failed APIC collection leaves the last map in place, records unknown time
and neither opens nor clears outage alerts. **Test Login** does not update
monitoring. If collection stops altogether, there is no independent expiry timer.

## Health scores

Select **Health scores** in the integration view to see measurements for the
fabric, tenants and application endpoint groups. The account needs access to
`fabricHealthTotal` and `healthInst`. Scores range from 0 to 100. A zero is
a real score; a missing or invalid reading leaves a gap. Daily summaries
outlive raw samples according to SLA retention. These objects have no
reachability reading, so their availability is unknown and they have no SLA.

In **Monitoring > Configure > Rules**, create a metric rule and choose a
Cisco ACI health score. For example, set **Cisco ACI tenant health score**
to `< 80` without a device or group scope. Each tenant alerts separately.
Missing scores cannot clear this threshold alert. The next qualifying
healthy score clears it.

## APIC faults

In **Monitoring > Alerts**, choose **Cisco ACI** under **Source**. The
entries below the alerts show the affected object, fault code, cause and
APIC severity. You can see how long a fault has been open, whether APIC
acknowledged it and the occurrence count APIC reported. **Show resolved**
includes faults that were already clear when Plexus first saw them.
With restricted inventory access you see only entries linked to devices
you can read.

Administrators can use **Monitoring > Configure > Rules > Vendor alert
feeds > Cisco ACI faults** to check errors, choose fabrics, change the
interval or **Poll Now**. This feed runs independently of topology
collection, every 15 minutes by default. It checks fabric identity and
reads `faultInst`. The APIC 6.1 model lists the `admin` role for this
read. Use read-only privileges. A successful inventory check alone does
not confirm fault access.

- **Critical** and **Major** raise critical alerts. **Minor** and
  **Warning** raise warnings. **Info** appears in the feed only. A change
  updates the entry; an escalation can raise the existing alert to critical.
  Acknowledgement in APIC neither suppresses nor clears a fault.
- A fault still **soaking** does not raise an alert. During clearing,
  Plexus waits for a newer clear or a retained, resolved fault for that
  same occurrence. Missing, conflicting or unread evidence leaves a fault
  **Unconfirmed** and open. Compare its start and last sighting with APIC
  before acting. Polling can miss short faults and clears between reads.
  There is no historical replay.
- Plexus matches the exact affected object. A recognized outage already
  reported by availability or the linked device appears in the feed
  without a second alert. An unconfirmed fault cannot silence a new
  outage. After a recovery, a later outage can alert even if APIC still
  lists the earlier fault. Other faults on the same device can still alert.
  Faults do not change uptime, and a device coming back up does not clear
  its APIC faults.
- Changing login access or deleting a source removes the old feed entries
  and closes their alerts without a recovery notice.

## Software versions and support

Open **Network > Software > Versions** after collection. Each controller
(`aci-apic`), leaf and spine (`aci-switch`) has its own history, keyed by
source, node distinguished name (including pod) and serial number when
reported. Importing the device is optional. A replacement with a different
serial starts a new history.

Plexus uses the node's running image (`firmwareCtrlrRunning` on APIC,
`firmwareRunning` on switches), then `topSystem.version`, then
`fabricNode.version`. The switch prefix `n9000-` is removed for matching:
`n9000-16.1(2a)` is release `16.1(2a)`, distinct from `16.1(2b)`. The
original string stays in the snapshot. A missing build leaves no current
version row. Conflicting readings and unfamiliar builds appear as
**Cisco ACI (conflicting or unfamiliar build)**, with history only. Check
the node's version source and conflicting readings in the topology.

An administrator can enable [Cisco PSIRT](software-versions.md#cisco-psirt-openvuln)
or run **Sync > Cisco PSIRT** with separate Cisco API credentials.

- **Leaves and spines:** Plexus checks only exact releases in Cisco's `aci`
  catalogue. [Cisco Software Checker](https://developer.cisco.com/docs/psirt/obtain-advisory-by-software/)
  covers ACI-mode switch advisories first published from July 2019.
  Coverage and the last successful check are separate for each release.
  Standalone NX-OS results do not apply.
- **Controllers:** Cisco has no APIC version query. Plexus keeps product
  search results naming **Cisco Application Policy Infrastructure Controller
  (APIC)** as **Unconfirmed**. They do not send notifications. Review the
  Cisco bulletin and replace `*` with the affected versions in **Advisories
  & Field Notices**. Later searches preserve that reviewed range.
- The catalogue adds `:aci-switch` or `:aci-apic` to the Cisco ID so a
  shared bulletin cannot mix the two products. Unlisted switch releases,
  empty replies, incomplete pages and missing product names in an APIC
  search make the sync partial. Plexus flags the gap and keeps earlier
  findings and the last successful check. No automatic first-fixed versions or field
  notices. Add or import reviewed advisories for gaps.

**Software End of Life** uses the end of security fixes for alerts. The
explanation also gives Cisco's last date of contract support.

| APIC | ACI switch | Security fixes end | Last support | Cisco bulletin |
|---|---|---|---|---|
| 5.0, 5.1 | 15.0, 15.1 | 2023-03-15 | 2023-12-31 | [5.0 and 5.1](https://www.cisco.com/c/en/us/products/collateral/cloud-systems-management/application-policy-infrastructure-controller-apic/apic-5x-15x-sw-eol.pdf) |
| 5.2 | 15.2 | 2025-12-31 | 2026-12-31 | [5.2](https://www.cisco.com/c/en/us/products/collateral/cloud-systems-management/application-policy-infrastructure-controller-apic/aci-software-releases-5-2-and-15-2-eol.html) |
| 5.3 | 15.3 | 2025-12-31 | 2026-12-31 | [5.3](https://www.cisco.com/c/en/us/products/collateral/cloud-systems-management/application-policy-infrastructure-controller-apic/aci-software-releases-5-3-and-15-3-eol.html) |

These are built-in dates, not a live feed or a check of your contract.
For other series, including sample releases 6.1 and 16.1, Plexus has no
verified bulletin date and shows **Unknown**. An administrator's matching
entry supplies or overrides the date for a recognized release.

## Limits

No APIC release has been qualified on a live fabric. An external port or
neighbor does not establish end-to-end reachability. APIC supplies no
latency, jitter or loss readings in this collection. The openVuln catalogue
and paging formats have not been verified against a live response. See
[vendor monitoring coverage](vendor-monitoring-coverage.md) for the
availability, SLA and software tracking gaps.

## API

Use `provider: "cisco_aci"`, `base_url`, `api_key` (password), and
`options` with `username` and optional `ca_pem`. Scheduling uses
`auto_collect` and `collect_interval_seconds` (zero uses the default).
The login check returns `ok`, `message` and, on failure, a `reason`
such as `password`, `certificate` or `permission`.

```text
POST   /api/sources
POST   /api/sources/{org_ref}/validate
PUT    /api/sources/{org_ref}
POST   /api/sources/{org_ref}/build
GET    /api/sources/builds/{job_id}
GET    /api/sources/{org_ref}/config-versions
GET    /api/sources/{org_ref}/config-versions/{version_id}
GET    /api/sources/{org_ref}/importable-devices
POST   /api/sources/{org_ref}/import-devices
DELETE /api/sources/{org_ref}
POST   /api/sources/sample?provider=cisco_aci
```

See the [API reference](api-reference.md) for import fields.
