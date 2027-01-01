# Cisco ACI

Connect one Cisco Application Policy Infrastructure Controller (APIC)
address per ACI fabric. Plexus reads the fabric without changing it.
**No release has been verified on a live fabric.** See
[what has not been verified](#what-has-not-been-verified) before relying on a result.

| Question | Where to look | What updates it |
|---|---|---|
| Which devices and connections are up? | [Availability & SLA](#availability-and-sla) | Manual or scheduled collection |
| Which tenants or applications need attention? | [Health scores](#health-scores) | Scores at collection, with optional threshold rules |
| What did APIC report or clear? | [Alerts](#apic-faults) | Separate fault feed, every 15 minutes by default |
| What changed, and who changed it? | [Config history](#configuration-history) | Complete reads of selected settings, with audit records when available |
| Does a contract permit this flow? | [Path Mode](#topology-map-and-path-trace) | Learned endpoints and policy in the stored map |
| Which releases need review? | [Software Versions](#software-versions-and-support) | Collected builds, separate advisory sync and built-in support dates |

To explore an invented fabric without a login, choose **Topology > Sources >
Load Sample > Cisco ACI**. **Reload Sample** refreshes the same source.
Scheduled collection and the live fault feed skip samples. Add a separate
source to connect to APIC.

## Account and permissions

Use a dedicated local APIC account that can sign in with a username and
password without a browser or interactive challenge. For broad visibility,
start with the `admin` **role** and **read-only** privileges in security
domain `all`. See [Cisco's role and privilege guide](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/security-configuration/cisco-apic-security-configuration-guide-61x/access-authentication-and-accounting-61x.html).
This is a suggested starting point, not a verified minimum.
The only POST requests to APIC are for login and logout. Plexus uses the
session cookie to read data and refresh the session.

| What to check | APIC read access to verify |
|---|---|
| **Test Login** | Required: fabric nodes (`fabricNode`) with identifiable controllers and fabric identity (`infraCont`). The check also tries the normal collection reads below. |
| Device state and versions | Controller views (`infraWiNode`), systems (`topSystem`) and running images (`firmwareCtrlrRunning`, `firmwareRunning`) |
| Connections | Pods, links and paths (`fabricPod`, `fabricLink`, `fabricPathEp`), physical interfaces and their state (`l1PhysIf`, `ethpmPhysIf`), `tunnelIf`, `bgpPeerEntry` and `ospfAdjEp` |
| Map, paths and settings | The intended tenants, application profiles, endpoint groups, bridge domains, routing contexts (VRFs), subnets, learned endpoints and attachments (`fv` classes), contracts and filters (`vz`), external connections (`l2ext` and `l3ext`) |
| Health | `fabricHealthTotal` and `healthInst` |
| Change attribution | `aaaModLR` when a collection finds a configuration change. **Test Login** does not check this. |
| Faults | `faultInst` in the separate feed. Neither **Test Login** nor **Collect Now** checks this. |

An optional read can fail with a warning. APIC can also silently omit
objects outside the account's security domains. Compare the first collection
with known controllers, switches, tenants and endpoints. Check the fault
feed separately, even if **Test Login** succeeds.

## Who can do what

| Action in Plexus | Access |
|---|---|
| View the fabric on the map or trace a flow | Topology and unrestricted inventory scope |
| **Collect Now**, **Load Sample** or **Reload Sample** | Topology **Modify** and unrestricted inventory scope |
| Add, edit, schedule, test or delete a source | Administrator with Topology access |
| List or import devices | Administrator with Topology and Inventory access |
| Compare configuration versions | Topology and Config Backups read access, with unrestricted inventory scope |
| View availability, scores or faults | Monitoring. With [restricted access](object-permissions.md), only entries linked to readable inventory hosts are visible. |
| Create a fabric-wide health rule or integration SLA target | Monitoring **Modify** and unrestricted inventory scope |
| Configure fault polling or use **Poll Now** | Administrator |
| View versions and history | Software. Restricted users see only devices linked to readable hosts. See [Software Versions](software-versions.md) for advisory permissions. |

## Add and schedule a source

The Plexus server must resolve and reach APIC directly. Check the
[outbound address rules](webhooks.md#outbound-address-check) and put the host in `NO_PROXY` if
an HTTPS proxy would apply. Plexus uses the first approved address for
the session. It stops if that address is no longer approved; it does not
follow redirects or switch controllers mid-read.

1. Open **Topology > Sources > Add Source > Cisco ACI**. Enter a name,
   the APIC HTTPS address (for example `https://apic.example.com`), the
   username and password. Use only the host and optional port.
2. If APIC uses a private certificate authority, paste its CA certificate
   in PEM format. Plexus always checks the server certificate and stores
   the password encrypted.
3. Enable **Scheduled collection** and choose 5 to 1,440 minutes, or
   use zero for the global interval (initially one hour). The global
   **Auto-collect sources** switch in **Sources** must also be on.
4. Choose **Add Cisco ACI**. Plexus saves the source, checks access and
   starts the first collection after a successful check. On a saved
   source, **Test Login** checks access without saving a snapshot.
   **Collect Now** refreshes the source's device list and map. If a scheduled
   collection is already running, setup follows that collection. Choose
   **Retry** if the first collection fails. Closing setup leaves the
   source saved and a running collection continues.

The first successful check, collection or fault read identifies the
fabric. APIC must report distinct, nonempty controller serials and one
fabric domain. Later reads must match that domain and at least one
original controller serial. If all controllers were replaced, check
the new identity before adding a separate source.

| Message | What to check |
|---|---|
| User name or password refused | Check the local APIC username and re-enter the password. |
| Server certificate not trusted | Check the address against the certificate name, the expiry date and the issuing CA. |
| Account cannot read inventory | Check read permission for the named class and security domain. A denied optional read is a collection warning. |
| A different appliance answered | Plexus could not confirm the saved fabric. Check the domain and controller serials. Use a new source for a different fabric. |
| APIC address blocked | Check DNS and outbound access from the Plexus server. |
| APIC is busy | Wait for the other read or the request limit to clear, then try again. |

## Import, edit and delete

Choose devices and an inventory group at the end of setup or return to
**Import Devices**. Nothing is added until you confirm the import. Only
controllers, leaves and spines with a unique usable fabric IP address are
offered. That address may not be reachable from Plexus. New hosts have the
**ICMP-only** device type but use **From topology source** for monitoring
by default. The import form does not offer SNMP or a backup policy. Plexus links
by source and full node distinguished name, not by name or address alone.
An inventory conflict leaves the other host alone. Repeating an import
skips already linked devices.

Wait for collection to finish before editing. In **Edit**, leave the
password blank to keep it. Changing the address
or CA requires entering the password again. Plexus checks login changes
against the same fabric before saving. A failed check leaves the old
settings in place. Changing the username, password, address or CA clears
the previous account's configuration versions, availability and score
history, SLA results and fault entries. Earlier maps from that login
are no longer available. Use **Collect Now** to refresh the device list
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
them. Path Mode indexes learned addresses, not whole bridge domains.
Neither learned endpoints nor external security prefixes add subnets to
[IPAM](ipam.md#where-subnets-come-from).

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
learned source and two individual IP addresses. For a local destination
it needs a unique learned endpoint at each end, physical leaf ports,
connected subnets, a common enforced VRF and readable contracts and
filters. It checks the request and reply separately. It cannot decide
isolation within one group or routing between VRFs. Between leaves it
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
and uptime. The first observation sets a baseline. A later change to
degraded or down can raise an availability alert even before you import
the device. A return to up clears it.

| Item | Evidence from APIC |
|---|---|
| Controller | In-service active or standby member. Impaired fitness degrades an available member. Down requires at least two distinct controllers reporting it unavailable and no conflicting report. |
| Leaf or spine | Fabric membership, checked against system state when present. Discovery and firmware downloads can be degraded. Conflicting up and down reports are unknown. |
| Fabric link | Both enabled physical ports, link state and wiring issues. A port down takes precedence over a wiring warning. Parallel links have separate histories. |
| External port | A routed or bridged attachment resolved to a single physical port. A protected pair or port channel alone cannot prove connectivity. |
| Tunnel or routing neighbor | Tunnel interface state, BGP session or OSPF adjacency. BGP **active** is still connecting. OSPF **two-way** can be normal and is treated as unknown. |

Choose **Integration > Cisco ACI** in [SLA targets](sla-monitoring.md#targets-on-integrations)
for an uptime target. The server checks targets on a schedule and raises
SLA alerts. Degraded time counts as available. Unknown time, including
disabled ports and tunnels, is excluded. Missing items become unknown;
absence alone does not prove removal or recovery.

If APIC is unreachable during collection, Plexus keeps the last map,
records unknown time and neither opens nor clears outage alerts from
that failure. A busy collector can skip a read without recording a new
state. **Test Login** and fault polling do not update availability.
There is no separate status read or expiry timer if collection stops.

## Health scores

In **Integrations**, choose **Type > Health score** and open a row to see
measurements for the fabric, a tenant or an endpoint group. The account needs access to
`fabricHealthTotal` and `healthInst`. Scores range from 0 to 100. A zero is
a real score; a missing or invalid reading leaves a gap. Daily summaries
outlive raw samples according to SLA retention. These objects have no
reachability reading, so their availability is unknown and they have no SLA.

In **Monitoring > Configure > Rules**, create a metric rule and choose a
Cisco ACI health score. For example, set **Cisco ACI tenant health score**
to `< 80` without a device or group scope. This applies across collected
ACI fabrics, with a separate alert for each tenant.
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
collection, every 15 minutes by default. Turning off scheduled collection
does not stop it. Exclude the fabric in the feed settings to stop polling
it. The feed checks fabric identity and
reads `faultInst`. The [APIC 6.1 model](https://developer.cisco.com/docs/apic-mim-ref/?version=6.1%28x%29)
lists the `admin` role for this
read. Use read-only privileges. A successful inventory check alone does
not confirm fault access.

- For active faults eligible to alert, **Critical** and **Major** raise
  critical alerts. **Minor** and **Warning** raise warnings. **Info**
  appears in the feed only. Muted or suppressed faults can appear without
  raising an alert. A change
  updates the entry; an escalation can raise the existing alert to critical.
  Acknowledgement in APIC neither suppresses nor clears a fault.
- Plexus distinguishes occurrences by source, fault distinguished name and
  creation time. A fault still **soaking** does not raise an alert. During clearing,
  Plexus waits for a newer clear or a retained, resolved fault for that
  same occurrence. An open fault can become **Unconfirmed** if evidence
  is missing or conflicting. A failed poll cannot clear it. Compare its
  start and last sighting with APIC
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

- An external port or neighbor does not establish end-to-end reachability.
  This collection supplies no latency, jitter or loss measurements.
  An external security prefix is not an installed route.
- Plexus spaces requests to the same APIC address at up to 60 per minute,
  including session calls and retries. A scan has a 12-minute budget,
  up to 700 data page requests, 350,000 rows and 256 MiB of response
  data (16 MiB per response). These are ceilings, not a guaranteed capacity.
- A single query is limited to 100,000 objects in pages of up to 500.
  For physical interfaces, tunnels and routing neighbors, Plexus can split
  an oversized pod read by node. Complete parts can still appear with a
  warning. A changing page count or inconsistent ordering causes one retry
  of the affected query. The fault feed requires a complete fault list;
  it cannot split by node. Check the last successful read before treating
  an empty list as evidence that nothing is wrong.

## What has not been verified

The examples use invented APIC responses. No APIC or ACI switch release
has been qualified on a live fabric. The sample cannot verify the account
rights, certificate and session handling, controller failover, visibility
across pods, page limits or timing on a busy fabric. It also cannot verify
device states, scores, fault transitions, audit attribution, learned paths,
contract decisions or running images against a real installation.

Compare a known change, fault and flow with APIC before relying on the
history, notifications or SLA results. The Cisco openVuln catalogue,
product names and paging formats have not been verified against live
responses. See
[vendor monitoring coverage](vendor-monitoring-coverage.md) for the
availability, SLA and software tracking gaps.

## API

Use `name`, `provider: "cisco_aci"`, `base_url`, `api_key` (password), and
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
GET    /api/monitoring/vendor-alerts?provider=cisco_aci
GET    /api/monitoring/vendor-alerts/cisco_aci/settings
PUT    /api/monitoring/vendor-alerts/cisco_aci/settings
POST   /api/monitoring/vendor-alerts/cisco_aci/poll
```

See the [API reference](api-reference.md) for import fields and
[vendor alert feeds](api-reference.md#vendor-alert-feeds) for polling settings.
