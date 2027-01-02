# Software Versions and Vulnerability Alerts - Usage Guide

The Software page (**Network → Software**) lists the software version of
every device Plexus knows, shows how versions are spread across each
platform, keeps a history of upgrades and downgrades, and raises an alert
when a device runs a version a security advisory names. Advisories can be
entered by hand, imported, or synced from Cisco PSIRT. Cisco field notices
are tracked the same way, entered by hand or imported.

The page has three tabs. **Versions** is described here; **Upgrades** is the
firmware upgrade tool (campaigns, images, backups; the `upgrades` feature),
described in [upgrade-tool-guide.md](upgrade-tool-guide.md); **Lifecycle**
is the hardware lifecycle (end-of-life notices and support contracts; the
`lifecycle` feature), described in [hardware-lifecycle.md](hardware-lifecycle.md).
Each tab is shown only to users with its feature.

- Permission: the `software` feature to view and export, `software.write`
  to acknowledge alerts within your write scope. Refreshing all devices or
  managing advisories and end-of-life entries requires both `software.write`
  and unrestricted inventory access. Only admins manage the settings and
  Cisco PSIRT credentials.
- API: `/api/software/*`

Ubuntu package and Docker image CVEs on the Plexus server are separate from
network firmware advisories. See [Ubuntu host monitoring](ubuntu-host-monitoring.md).

## Quick start

1. Make sure Plexus knows some versions. An inventory host gets its version
   from SNMP enrichment or an SSH poll (the **Software** column on the
   Inventory page); a Meraki organization, Cato account, Cisco FMC, Cisco ACI,
   [Cisco Catalyst SD-WAN fabric](cisco-sdwan.md#software-versions-and-support) or F5 BIG-IP
   gets it from its topology collection (**Network → Topology → Sources**).
   **Load Sample** on the Topology page is enough to try the page.
2. Open **Network → Software**. The first visit builds the tracked set from
   what is already stored; **Refresh** rebuilds it at any time.
3. **Add an advisory** (**Advisories & Field Notices → + Add → Security
   advisory**): an ID, a severity, the platform it concerns and the
   versions it affects. Devices on those versions appear under **Software
   Alerts** at once.
4. Optionally **sync Cisco PSIRT** (admin): enter the client ID and secret
   of a Cisco API Console application under **Settings**, then click **Sync
   Cisco PSIRT**. Plexus asks Cisco about [eligible releases](#cisco-psirt-openvuln).
   For Catalyst SD-WAN this covers identified IOS XE edges with plain
   releases only. Enter or import advisories for the other platforms and builds.

## Export to Excel

On **Software → Versions**, select **Export to Excel** beside the filters.
The workbook includes devices that match the current search, **Platform**,
**Source** and **End of life** choices, along with all their open alerts.
To export every tracked device you can view, clear the search and select
**All platforms**, **All sources** and **Any end-of-life status**.

The **Devices** tab lists all matches. **Summary** shows the filters and
counts. Each source with matching devices also has its own tab.

## Where the versions come from

| Source | Devices | Version read | Platform |
|---|---|---|---|
| [Cisco ACI](cisco-aci.md#software-versions-and-support) | Every controller, leaf and spine with a reported build, by source, node and serial | Running image, then system and fabric node versions | APIC (`aci-apic`), ACI switch (`aci-switch`) or history only for conflicting and unfamiliar builds (`aci-unverified`) |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#software-versions-and-support) | Every controller and edge with a reported version, by source and UUID | Manager's device list, falling back to device inventory. Keeps build suffixes. | Manager (`sdwan-manager`), Controller (`sdwan-controller`), Validator (`sdwan-validator`), vEdge (`sdwan-vedge`), IOS XE (`ios-xe`) or `sdwan-unclassified` |
| Inventory | every host with a stored software version | `software_version` of the host (SNMP sysDescr, or SSH `show version` read by inventory **Discover devices** / **Sync** with the Plexus service credential or a picked one; that read also sets the host's model, serial and device type, so IOS XE switches are `cisco_xe` without SNMP) | from the host's driver: `cisco_ios` is IOS XE when the version is 16.x or later, `cisco_nxos`, `cisco_xr`, `cisco_ftd` (ASA when the model says so), `juniper_junos`, `arista_eos`, `fortinet_fortios`, `paloalto_panos`, `aruba_aoscx` (AOS-CX), `aruba_osswitch` and `hp_procurve` (AOS-Switch), `aruba_instant_on` (Instant On), `netgear_prosafe`, `netgear_smart` and `netgear_ap` (Netgear managed switch, smart switch, access point), `apc_ups` (APC Network Management Card: the card's firmware), `synology_dsm` (Synology DSM: SYNOLOGY-SYSTEM-MIB `version`, `DSM 7.2.1-69057 Update 5` is tracked as `7.2.1-69057-5`, ordered by version, build, then update; see [synology.md](synology.md)); otherwise guessed from the text, else **Other** |
| Inventory (APC UPS) | every `apc_ups` host the monitoring poll has read | the UPS firmware (`upsAdvIdentFirmwareRevision`, `UPS 09.3 (ID18)` is shown as `9.3`), as a device of its own named `<host> (UPS)` | APC Smart-UPS firmware (`apc-ups`); see [apc-ups.md](apc-ups.md) |
| Inventory (SNMP firewalls) | `checkpoint_gaia`, `sonicwall_sonicos`, `watchguard_firebox` hosts with a stored version | Discovery reads `svnVersion`, `snwlSysFirmwareVersion` or `wgSoftwareVersion` respectively. For Fireware, sysA is the running version and sysB is recovery. | Check Point Gaia (`gaia`), SonicWall SonicOS (`sonicos`), WatchGuard Fireware (`fireware`). See [Device definitions](monitoring.md#device-definitions). |
| Inventory (UPSs and power strips) | `eaton_ups`, `vertiv_ups`, `raritan_pdu`, `servertech_pdu` hosts with a stored version | The card's version (`upsIdentAgentSoftwareVersion`) for a UPS, `boardFirmwareVersion` of the main controller or `st4SystemFirmwareVersion` for a power strip, at discovery and at every poll. A UPS's own firmware is shown on its page, not tracked. | Eaton UPS network card (`eaton-ups-card`), Vertiv Liebert UPS card (`liebert-ups-card`), Raritan PX (`raritan-px`), Server Technology PRO (`servertech-pro`). See [Device definitions](monitoring.md#device-definitions). |
| Inventory (server management controllers) | `supermicro_bmc` hosts with a stored version | Discovery joins the BMC's three firmware numbers (`bmcMajorVesion`, `bmcMinorVesion`, `bmcBuildVesion`) with dots: 1, 73 and 6 are `1.73.6`. No version is stored when one of the three is missing. | Supermicro BMC firmware (`supermicro-bmc`). See [Device definitions](monitoring.md#device-definitions). |
| Inventory (storage systems) | `truenas`, `netapp_ontap` and `qnap_nas` hosts with a stored version | No version is read over SNMP: none of the three makers documents a version object openly. A version stored on the host another way is used as it is. | TrueNAS (`truenas`), NetApp ONTAP (`ontap`), QNAP QTS / QuTS hero (`qts`). See [Device definitions](monitoring.md#device-definitions). |
| Inventory (wireless controllers and access points) | `ruckus_smartzone`, `extreme_wireless` and `ubiquiti_unifi_ap` hosts with a stored version | Discovery stores an Extreme controller's `sysSoftwareVersion` and a UniFi access point's `unifiApSystemVersion` as the device gives them. No SmartZone version is read: Ruckus documents it in a table a definition cannot address, so a version stored on the host another way is used as it is. | Ruckus SmartZone (`smartzone`), Extreme wireless controller (`extreme-wireless`), Ubiquiti UniFi access point firmware (`unifi-ap`). See [Device definitions](monitoring.md#device-definitions). |
| Inventory (printers and room sensor units) | `printer`, `apc_netbotz` and `geist_watchdog` hosts with a stored version | Discovery stores an APC NetBotz Rack Monitor's `emsIdentFirmwareRev`. No printer or Geist version is read: the standard Printer MIB has no version object and the Geist MIB was not reviewed, so a version stored on the host another way is used as it is. | Printer firmware (`printer-firmware`), APC NetBotz Rack Monitor (`netbotz`), Vertiv Geist environmental monitor (`geist-monitor`). See [Device definitions](monitoring.md#device-definitions). |
| Meraki | every device of the latest collection | the device's firmware (`wired-18-107-2` is shown as `18.107.2`) | by product: Meraki MX, MS, MR, MG, MV, MT |
| Cato | every Socket of the latest collection | the Socket version | Cato Socket |
| Cisco FMC | every managed device and the FMC of the latest collection | the FTD software version; the FMC version | Cisco Secure Firewall Threat Defense, Management Center |
| F5 BIG-IP | the appliance and every peer of the latest collection that reports a version | the version in the appliance's device list (`17.1.1.3`); the active software volume when the local appliance gives none. The build and an engineering hotfix are not part of it. Advisories and end-of-support dates are entered by hand: see [f5-big-ip.md](f5-big-ip.md#software-versions-advisories-and-end-of-support) | F5 BIG-IP (`bigip`) |
| VMware vSphere | every ESXi host of the latest collection whose version was read, and the vCenter itself (not the virtual machines) | the host's product version and build, the vCenter's own version and build: `8.0.3` build `24022510` is tracked as `8.0.3-24022510`, ordered by version, then build | VMware ESXi (`esxi`), VMware vCenter Server (`vcenter`); see [VMware ESXi and vCenter Server](#vmware-esxi-and-vcenter-server) |
| Microsoft Hyper-V | every Hyper-V server whose Windows agent names its version (not the virtual machines) | the version of Windows with its update revision from the agent's posture report (`10.0.20348.2227`), else the base version of its health report (`10.0.20348`) | Windows Server (`windows-server`); see [Windows Server on a Hyper-V server](#windows-server-on-a-hyper-v-server) |
| Application probe (Home Assistant) | every `app` probe of Home Assistant whose last check read a version | Core: `/api/config` `version` (tracked device `probe:<id>`); on Home Assistant OS / Supervised installs also the OS and the Supervisor from their update entities (`probe:<id>:os`, `probe:<id>:supervisor`, named `<probe> (Home Assistant OS)` ...). Calendar versions (`2026.11.3`) order as numbers, `2026.03.1` equals `2026.3.1` | Home Assistant Core (`home-assistant`), Home Assistant OS (`home-assistant-os`), Home Assistant Supervisor (`home-assistant-supervisor`); see [app-monitoring.md](app-monitoring.md) |
| Application probe (Jellyfin) | every `app` probe of Jellyfin whose last check read a version | `/System/Info/Public` `Version` (`probe:<id>`) | Jellyfin Server (`jellyfin`) |

A topology device that is also an inventory host is listed once, under the
collection: the controller knows the exact firmware. AWS resources carry no
software version. A device drops out of the list when its host is deleted
or its organization's snapshots are gone.

The tracked set is rebuilt every six hours (configurable), after every
topology collection, after every inventory discovery **Sync** or onboard
(manual or scheduled), when the **Upgrades** tool verifies a device on its
target version, and on **Refresh**.

The inventory host is the one record of a device's version: the Inventory
page, this page and its alerts, reports and the API all read it. A device
upgraded with the **Upgrades** tool needs nothing further: when a device
passes verification the tool writes the version it read to the device's
inventory host, the tracked set is rebuilt and the alerts that no longer
match are resolved, and the open pages refetch. An APC UPS is polled at
that moment instead, because its UPS firmware is read by the monitoring
poll (monitoring must be enabled). A campaign device added by IP address
has no inventory host and is not tracked. After an upgrade done outside
Plexus, a **Sync** of the device's inventory group reads the new version
with the same result.

Each rebuild compares every
device's version with the last one: a change is recorded with the previous
version and the time (**Recent Version Changes**, and the *was X* note under
the device), and every version a device has run is kept with the period it
was seen on it (**History** on a device row).

### Version spread

**Version Spread** groups the fleet by platform and shows how many devices
run each version, newest first, with the newest version seen and how many
devices are behind it. A device behind the newest version of its platform
carries a **behind** badge in the device table. "Newest" means newest in
your fleet, not newest released: Plexus does not know what Cisco or Meraki
have published, only what you run.

Versions are compared by their parts, not as text: `17.9.4a` is newer than
`17.9.4`, `17.10.1` is newer than `17.9.4a`, `15.2(7)E10` is newer than
`15.2(7)E8`, and `21.4R3-S4` is newer than `21.4R3`.

## Advisories

An advisory is what a device's version is checked against. Each one has:

- a **kind**: a security **advisory**, or a Cisco **field notice** (see
  [Cisco field notices](#cisco-field-notices))
- **ID** (`cisco-sa-…`, a CVE, or your own; a field notice's `FN` number),
  a **title**, a **severity** (critical, high, medium, low, info) and an
  optional **CVSS** score
- a **platform** (or any platform) and optionally a **model** substring
  (`C9300`), so an advisory only concerns the devices it names
- the **affected versions**, one specification per line; a device matches
  the advisory when its version satisfies any line
- optional fixed versions, CVEs, Cisco **bug IDs** (`CSCwf67316`), a URL, a
  publication date and a summary

### Affected version specifications

| Specification | Matches |
|---|---|
| `17.9.4a` | exactly that version (`17.09.4a` and `wired-17-9-4a` are the same version) |
| `17.9.*` | every version starting with `17.9` |
| `<17.6.5`, `<=`, `>`, `>=`, `!=` | versions ordered before, after or other than the one given |
| `17.3..17.6.4` | every version from `17.3` to `17.6.4` inclusive; either bound may be left out |
| `16.12..16.12.9, !=16.12.5` | several constraints that must all hold |
| `*` | every version, for a hardware problem whatever the device runs: it needs a platform or a model (a device whose version Plexus has not read matches nothing) |

### Import

**Advisories & Field Notices → Import** takes a JSON list (or an object with an
`advisories` list) in the shape the API uses; only `advisory_id` and
`affected_versions` are required. `kind` (`advisory`, the default, or
`field-notice`) and `bug_ids` (a list of Cisco bug IDs) are accepted too.
An advisory with the ID of a stored one replaces it. The same payload can
be posted to `POST /api/software/advisories/import`.

```json
[
  {
    "advisory_id": "FN74035",
    "kind": "field-notice",
    "title": "C9300 power supply may fail",
    "severity": "high",
    "product_match": "C9300",
    "affected_versions": ["*"],
    "bug_ids": ["CSCwf67316"],
    "url": "https://example.com/field-notices/fn74035"
  }
]
```

### Cisco field notices

A Cisco field notice announces a hardware or software problem that is not
a security vulnerability: a part that may fail, a release with a serious
defect, a certificate that expires. Plexus keeps field notices in the same
catalogue as the advisories, with kind **field notice**, and matches,
alerts and notifies them exactly like an advisory.

- **Add one** with **Advisories & Field Notices → + Add → Field notice**,
  or import it (`"kind": "field-notice"`). The ID is the notice's number:
  `FN74035`, `fn-74035`, `FN 74035`, `FN - 74035` and the bare `74035`
  (4 to 6 digits) are all stored as `FN74035`.
- **A hardware notice** concerns a model whatever it runs: give the model
  substring (`C9300-48P`) and `*` as the affected version. A software
  notice names its platform and versions like an advisory.
- **Severity** is the notice's impact rating (critical, high, medium or
  low, as Cisco's field notice list shows it); a field notice has no CVSS
  score. The notification floor in **Settings** applies to it as to any
  advisory.
- **Bug IDs:** the notice's Cisco bug IDs, so a search for one finds it.
- CVEs and a URL are optional, as on an advisory. Plexus does not build the
  cisco.com address from the number: paste the notice's link.

The summary counts the catalogue as **Security Advisories** and **Field
Notices** (enabled and disabled entries alike), and the list marks each
field notice as such.

**No automatic sync.** Cisco publishes no public field notice feed. Its
field notice API is part of the CX Cloud API (`product-alerts/field-notices`
on `apix.cisco.com`), which needs a CX Cloud API entitlement for your
organisation, and cisco.com refuses field notice pages to automated
clients. Field notices are therefore entered by hand or imported; see
[Limits](#limits).

### Bug IDs and search

Every advisory and field notice can name Cisco bug IDs, the `CSC` defect
numbers Cisco's notices and bug search use. They are stored in Cisco's
spelling (`cscWF67316` becomes `CSCwf67316`), each once; an entry or import
that names anything else is refused with a 400. A Cisco PSIRT sync stores the bug IDs Cisco lists for
each advisory and adds the ones a later answer brings. On the page each bug
ID links to its entry in Cisco's Bug Search Tool
(`https://bst.cloudapps.cisco.com/bugsearch/bug/<ID>`, which asks for a
Cisco account).

The search box on the Software page matches a device's name, model,
serial, site, organization and version, and also the ID, a CVE or a bug ID
of an advisory or field notice the device has an open alert for. While a
search is entered, the alert list shows the alerts of the devices found,
and the advisory list the advisories and field notices whose ID, title, CVE
or bug ID the search names, plus those with an alert on a device found. A
field notice is found by its number in any spelling (`FN 74035`,
`fn-74035`, `74035`). The rows of both lists show their CVEs (links to
cve.org) and bug IDs, the ones the search names first.

### Syncing the advisory sources

The **Sync ▾** menu on the Software page (admin) runs one source now, or
**Sync all sources**: the GitHub advisories, then Cisco PSIRT, then the NVD
/ CISA KEV enrichment once the PSIRT sync has finished, so the advisories it
added are scored in the same pass. The Cisco PSIRT step also runs the Meraki family searches and the Meraki NVD second source (see Cisco PSIRT openVuln) when their settings are on, and its result line counts them. A source that is not set up in Settings
is skipped (and its menu entry is disabled with the reason). Each run shows
its progress and result on the page; the line under the toolbar gives the
time of each source's last run.

### Check connectivity

**Sync ▾ → Check connectivity** (admin) tells whether each advisory feed can
be reached from the Plexus server, and if not, which part of the way stops
it: DNS, the outbound address guard, the network (firewall, routes, NAT) or
the proxy. It checks every feed, whether it is turned on in Settings or not
(each row says which): the NVD API and the CISA KEV catalogue (or the mirror
addresses set in Settings), the Cisco PSIRT sign-in (`id.cisco.com`) and API
(`apix.cisco.com`), the Cisco advisory documents Meraki advisories read
(`sec.cloudapps.cisco.com`, on only with **Check Meraki devices against Cisco
advisories**), and the GitHub advisories API (`api.github.com`). Turning on
that setting also turns on the Cisco sign-in and API rows. The NVD row follows
**CVE enrichment** alone: the Meraki NVD setting adds a second source only while
CVE enrichment is on, so with enrichment off Plexus does not call the NVD. The
Meraki Dashboard address that firmware status is read from is not in this list;
the Meraki source reads through its own address.

Enter the Plexus server's address on its network, as the map knows it (for
example `192.0.2.10`), and **Run Check**. The address is saved with the run
(software setting `connectivity_source_address`) and filled in next time;
empty skips the path traces. **Trace path** on a probe or path test this
server runs starts at it too
([The URL of a trace](path-trace.md#the-url-of-a-trace)). Each feed gets one
badge per stage, coloured by its result (**OK**, **Warning**, **Failed**, **Skipped**); a stage that warns
or fails shows its message and **What to do** under the badges.

**User name (optional)** is the identity the network knows the server's
traffic by: a Cato user's name or e-mail (for example
`svc-plexus@example.com`), when the server signs in to Cato (Identity
Agent, a VPN client) or its address maps to a user, or the User-ID name a
Palo Alto firewall maps its address to. It is saved with the
run like the address (software setting `connectivity_source_user`, at most
128 characters, no control characters; empty clears it). With one, the
traces are from that user: Cato firewall and network rules whose source
names users or users groups are decided for it, whatever the address
([path trace](path-trace.md#user-and-users-group-criteria)), so a rule for
the user's group can block the feed or give it its own egress address.
Left empty, a source address that a user connected to Cato has is traced as
that user for Cato's rules, and any other by address only. A users group
whose members were not read, or a user named only by an e-mail Plexus does
not hold, leaves its rule as **may apply** rather than guessing. Panorama
security rules' source user is decided for it too (the User-ID name, such
as `example\svc-plexus`; the domain may be left out), beside the rule's
addresses; a name that may be a group whose members were not read leaves
the rule as **may apply**. FortiGate, ASA / FTD, SRX and FMC rules' users
and groups are decided the same way; a group whose members were not read
leaves its rule as **may apply**. The path stage message and hint say "as
user ..."; a user without a source address still skips the traces.

| Stage | What it checks | A failure means |
|---|---|---|
| **Address** | The URL in use (default or mirror), its host and port | - |
| **DNS** | The host's A and AAAA answers on the Plexus server | The server's DNS does not resolve it (the reason: no such name, no answer). Behind an `HTTPS_PROXY` this is only a warning: the proxy resolves, but the address guard still needs the name (or an `APP_SSRF_ALLOW` entry) |
| **Outbound address guard** | The check every outbound request passes ([webhooks.md](webhooks.md#outbound-address-check)) | The guard refuses the host, with its reason; the hint names `APP_SSRF_ALLOW` or `APP_SSRF_BLOCK_PRIVATE` |
| **Path trace** | The [path trace](path-trace.md) of TCP/443 from the server's address to each address of the feed (up to 3, of the source's IP version), over the map Path Mode reads. Behind a proxy it traces to the proxy's address and port instead, and says so | **Blocked** names the device and the rule that drops it; **No path** the device without a route; it also shows the hops, NAT and where the flow leaves to the internet. Without a source address it is skipped; when the map has no data for the address it is a warning |
| **Live request** | One small `GET` without credentials or API key (NVD: one public CVE), through the guard, pinned to its addresses, through `HTTPS_PROXY` when set | No answer, classified: the name does not resolve, the connection was refused, no answer in time (a firewall probably drops it), the TLS certificate is not trusted (an inspecting firewall or proxy: exempt the host, or put its CA certificate in `certs/trusted-ca/` and restart Plexus, see [deploy/FIREWALL.md](../deploy/FIREWALL.md), section 7d), or the proxy failed. Any HTTP answer means the network works: a 401, 403, 404 or 405 from the Cisco sign-in endpoints is expected; an NVD 403 or 429 is a rate limit (with NVD's own message) |

A stage after a failed DNS or guard stage is skipped. The feeds are checked
at the same time, each within 30 seconds. Every run is recorded in the audit
log (`software` / `sources_check`, with the source address and user and the
counts).
The path trace is the map's view and the live request the network's: a
trace that is blocked while the request works usually means the map is
missing a rule or route the device has, or the other way round.

### Cisco PSIRT openVuln

Cisco publishes its security advisories through the openVuln API, which can
be asked which advisories affect one version of one operating system. To
use it:

1. Sign in to the [Cisco API Console](https://apiconsole.cisco.com/) with a
   Cisco account (create one at `id.cisco.com`), register a **Service**
   application with the **Client Credentials** grant type and the **Cisco
   PSIRT openVuln API**, and note its client ID and client secret. The
   Settings dialog repeats these steps under **How to get a client ID and
   secret**.
2. On the Software page, open **Settings** (admin), enter the client ID and
   secret, and click **Save & Test Login**. The secret is stored encrypted
   and never shown again.
3. Choose **Sync ▾ → Cisco PSIRT**, or tick **Sync Cisco PSIRT on a
   schedule**. A stored secret that can no longer be decrypted (the
   encryption key changed) is reported as such: enter it again.

A sync asks Cisco about eligible releases of IOS, IOS XE, IOS XR, NX-OS, ASA, FTD, FMC
and FXOS (see below for the separate ACI queries and Meraki families). One request is sent
per version, paced to stay inside Cisco's rate limits, so a fleet with
twenty distinct Cisco versions takes about a minute. Every advisory Cisco
answers with is stored with source **Cisco PSIRT**, the exact version it
was answered for as its affected version (later syncs add further versions
to the same advisory), Cisco's Security Impact Rating as the severity, the
CVSS base score, the CVEs, the Cisco bug IDs, the first fixed releases and
the publication URL. An advisory Cisco answers for versions of more than
one platform matches on version alone, except for devices from
[Catalyst SD-WAN Manager](cisco-sdwan.md#software-versions-and-support):
only plain IOS XE releases are queried, and Plexus remembers the platform
and version of each answer even when the advisory ID is shared. A shared
record saved without those pairs needs a new IOS XE confirmation to match
an edge. The advisories are then matched
like any other. A sync runs as a
background job whose progress is shown on the page; a version Cisco has no
advisory for is simply skipped, and a refused login stops the sync and is
reported.

**[Cisco ACI](cisco-aci.md#software-versions-and-support).** The same sync
checks ACI switches separately, only for exact releases listed by Cisco.
APIC has no version query: exact product matches appear as **Unconfirmed**
until you enter affected versions. Controller and switch records keep
separate IDs. Neither uses first-fixed versions from the feed. A partial
sync retains previous results.

The credentials only ever reach `id.cisco.com` (the OAuth2 token) and
`apix.cisco.com` (the API); redirects are not followed.

**Meraki families.** With **Check Meraki devices against Cisco advisories** on (**Settings → Meraki advisories**), the sync also searches the product list once for each Meraki family that a tracked device of that family has a firmware version for: `Meraki MX`, `Meraki MS`, `Meraki MR`, `Meraki MG`, `Meraki MV` and `Meraki MT`. Each search reads up to **Pages per Meraki search** pages of 100 advisories (default 5, 1 to 20) and stops at a short page. The search is a wildcard, so an advisory is kept only when one of its product names says Meraki and that family: an MX search does not keep an MR-only advisory. A failed search skips its family and is reported; an answer of 401 or 403 stops the Meraki searches. For each kept advisory Plexus reads Cisco's CSAF document (on `sec.cloudapps.cisco.com`, or the advisory's own Cisco link when it has one) for the affected and first fixed firmware of each family. A family the document gives no usable version for is stored as unconfirmed (see Alerts), and a document that cannot be read leaves every family it names unconfirmed. With **Take missing firmware ranges from the NVD** on (and CVE enrichment on), a family still without a range takes the versions NVD lists for the advisory's CVEs; a per-model NVD entry with no version only narrows the match to that model and leaves it unconfirmed. An advisory that names Meraki and another Cisco platform keeps its own record for each: the Meraki part is stored under the advisory ID with the family added (`<ID>:meraki-mx`, for example).

**Known issues in firmware release notes.** Meraki's known-issue lists in its firmware release notes are not available through the API, so Plexus does not read them and raises no alert for a known issue in a firmware version.

### GitHub advisories (Home Assistant, Jellyfin)

The applications monitored by an application probe publish their security
advisories as GitHub repository security advisories: `home-assistant/core`
and `jellyfin/jellyfin`. With **Sync the GitHub advisories on a schedule**
on (Settings, off by default; setting `ghsa_enabled`), the published
advisories of both repositories are listed once a day after the refresh,
and on **Save & Sync Now**, through `GET
/repos/{owner}/{repo}/security-advisories?state=published` on
`api.github.com`, without a token (GitHub allows 60 unauthenticated
requests an hour; a sync uses one per repository and page), through the
outbound address guard, no redirects followed.

An advisory is stored (source `github-ghsa`, upserted by its GHSA id;
`<ghsa>:os` and `<ghsa>:supervisor` for the Home Assistant OS and
Supervisor parts of one advisory) only where its versions map faithfully:

- the vulnerability's package names a tracked component (Home Assistant
  Core, Operating System, Supervisor; the Jellyfin server, which is also
  what an advisory of `jellyfin/jellyfin` without a package name means).
  Companion apps and libraries filed in the same repository are skipped;
- its `vulnerable_version_range` is one or more comma-separated
  `<`, `<=`, `>`, `>=`, `=` (or `≤` / `≥`) constraints on plain dotted
  versions, with an upper bound, and no plain patched version falls inside
  it. `< 10.11.10, > 10.9.0` becomes `<10.11.10,>10.9.0`.

Free text (`2025.02 to 2026.01`), pre-release bounds (`<= 12.0-RC5`) and
open-ended ranges (`>= 10.8.0`) are not approximated: they are counted in
the sync's message ("range(s) not mappable") and can be entered by hand.
GitHub's severity is kept as the vendor's (CVE enrichment does not change
it); the CVSS v3 (else v4) score, CVE ids, patched versions and link are
stored. An advisory the listing no longer gives (withdrawn, deleted or no
longer mappable) keeps its record but its affected versions are emptied,
so its alerts resolve; a repository that cannot be listed changes nothing.
An administrator's enabled switch is kept.

### CVE enrichment (NVD and CISA KEV)

Every advisory that lists CVE ids, whatever its source (Cisco PSIRT, the
OPNsense security audit, manual entry, import), can be enriched from two
public feeds:

- the **NVD CVE API 2.0** (`services.nvd.nist.gov`), asked once per CVE for
  the CVSS base score, severity and vector. Plexus uses the newest CVSS
  version NVD holds (4.0, then 3.1, 3.0, 2.0) and, within it, NVD's own
  `Primary` metric before a CNA's `Secondary` one;
- the **CISA Known Exploited Vulnerabilities catalogue** (one JSON file from
  `www.cisa.gov`), for the *known exploited* flag with the date CISA added
  the CVE, the remediation due date and whether it is known to be used in
  ransomware campaigns.

Only CVE ids leave Plexus (in the NVD query string); nothing about the
devices, versions or advisories is sent. Redirects are not followed.

**What changes on an advisory:**

| Field | Rule |
|---|---|
| CVSS | The highest NVD base score among its CVEs, when the advisory has no score of its own (a Cisco PSIRT score is kept). Shown as from NVD. |
| Known exploited | Set when any of its CVEs is in the KEV catalogue; the earliest date added and due date are kept with it. |
| Severity | From the score: critical from 9.0, high from 7.0, medium from 4.0, low below; raised to at least high when known exploited. Only for an advisory whose severity is a **default** one (its source gave none: the OPNsense audit, an import or a manual advisory without a severity) or was set by enrichment before. |

A severity is never changed when it is the **vendor's** (Cisco's Security
Impact Rating) or an **administrator's**: one set or changed in the advisory
dialog, sent with an advisory through the API or an import, or an OPNsense
audit advisory whose severity was edited. The dialog says where the current
severity comes from and offers **Let CVE enrichment set the severity** to
hand an administrator's severity back. A later PSIRT sync or OPNsense audit
does not reset what enrichment set. The API answers carry `severity_source`
(`default`, `enriched`, `vendor`, `admin`), `cvss_source` (`nvd` when the
score came from NVD), `known_exploited`, `kev_date_added`, `kev_due_date`
and `kev_ransomware`; the advisory and alert lists show a **Known exploited**
marker with the dates in its tooltip.

Open alerts follow the advisory: an alert's severity is its advisory's, so
the alert list, the device table and the summary show the enriched severity
at the next evaluation, which a run ends with. No notification is sent for
a severity that changes; when an advisory that was enriched before becomes
known exploited, its confirmed open alerts are sent to the notification channels once
more (subject to the severity floor; the message says *known exploited*).
The first run re-notifies nothing, and nor does the first run after a failed
KEV download.

**Settings** (admin, Software page → **Settings**):

- **Enrich advisories from NVD and CISA KEV**: off by default, since it
  needs outbound HTTPS to `services.nvd.nist.gov` and `www.cisa.gov`.
  Air-gapped deployments leave it off, or point it at internal mirrors.
- **NVD API key** (optional, from the NVD's API key request page): stored
  encrypted, never shown again, sent in the `apiKey` header. Changing the
  NVD URL to another host requires entering the key again.
- **NVD API URL** and **CISA KEV file URL**: blank for the public feeds, or
  the https address of a mirror (an NVD API 2.0 compatible endpoint, a copy
  of `known_exploited_vulnerabilities.json`). A mirror must pass the
  outbound address guard (`APP_SSRF_ALLOW`, `APP_SSRF_BLOCK_PRIVATE`), when
  saved and again on every run. An outbound proxy is honoured through the
  usual `HTTPS_PROXY` environment variable.
- **Save & Run Now** starts a run in the background; the dialog shows its
  progress and the result of the last run (time, counts, the first error).

**API key:** request one on the NVD's
[API key page](https://nvd.nist.gov/developers/request-an-api-key) (no
account: an organisation name and an email address); NVD emails a link
that activates and shows the key. The CISA KEV catalogue needs no sign-up.

**When it runs:** after the scheduled software refresh when it is turned on
and due (every 12 hours, or at once while the last run left CVEs for
later), and on **Save & Run Now** or **Sync ▾ → NVD / CISA KEV enrichment**. A run downloads the KEV catalogue once,
then asks NVD about the CVEs that are due, never-asked first. NVD allows 5
requests per rolling 30 seconds without an API key and 50 with one; Plexus
spaces its requests evenly inside that budget and retries a refused or
failed request after a pause (honouring `Retry-After`). A run asks about at
most 100 CVEs without a key (about ten minutes) or 1000 with one; the rest
are asked on the following runs, so the first run on a large advisory set
takes several. Each answer is cached per CVE (table `cve_enrichment`): a
scored CVE is asked again after 7 days, one NVD has not scored yet (or does
not know) after 1 day. New advisories whose CVEs are already cached are
enriched as soon as they are saved, without a request.

A failed download or lookup never fails the software refresh or an OPNsense
collection: it is logged, the run's status and message say what failed, and
what is stored is kept. A rate-limit refusal (HTTP 403 or 429) or three
failed lookups in a row end the run's NVD lookups; the rest wait for the
next run. Every run is recorded in the audit log (`software` /
`cve_enrichment`).

## Alerts

Every refresh, advisory change and PSIRT sync re-matches all devices
against all enabled advisories:

- a device that newly matches an advisory **opens** an alert;
- a device that no longer matches (it was upgraded, or the advisory was
  changed or disabled) has its alert **resolved**;
- a device that matches again after being resolved (a downgrade) has its
  alert **reopened**, unacknowledged.

Open alerts are listed under **Software Alerts**, most severe first,
with the device, its version, the advisory and the fixed versions.
In the device table, **Alerts** shows each device's open counts by severity,
most severe first (for example, **1 critical, 4 high, 5 medium**).
The **Open Alerts** summary card turns red when a critical or high alert is
open. **Acknowledge** marks an alert as seen (it stays open until the
device no longer matches). Deleting an advisory removes its alerts.

**One device's advisories.** Click a device's name, or its **Alerts**
cell, in the device table (both are buttons, so Tab and Enter work too)
to open a dialog with everything that device has an open alert for. It
shows the device's version and its end-of-life chip (and, for a Meraki
device the Dashboard reports as end of sale or end of support, its
[hardware status](#meraki-hardware-end-of-life) with the dates), then **Advisories and
field notices** and, for a Meraki device, its **Firmware status**
findings, each as the **Software Alerts** list shows it: severity and
CVSS score, the **Field notice**, **Unconfirmed**, **Firmware** and
**Known exploited** markers, the link to the advisory, the fixed versions,
CVEs and bug IDs, and who acknowledged it. **Acknowledge** is there for
users with Modify on Software. Resolved alerts are not listed. A device
with no open alert shows *No open alerts*: no enabled advisory or field
notice names its version. **History** on the row still opens the version
history.

**Is the device checked at all?** A dash in the **Alerts** column means no
open alert, which is only a clean result when something checks the device's
platform. Under the device's header the dialog has one line saying so, for
example *Meraki MX is checked against entered advisories, Cisco PSIRT
(Meraki family search) (last synced 3 Feb 2026 04:05). 4 advisories concern
this platform (2 unconfirmed).* A source whose sync is now off but whose
advisories are still stored reads *not syncing now*.

When nothing checks the platform, the line is a warning, *Meraki MX is not
checked for advisories*, with the reason, and the same warning stands once
above the device table for each such platform among the listed devices
(*Meraki MX: not checked for advisories (2 devices)*). The reasons:

| The warning says | What to do |
|------------------|------------|
| "Check Meraki devices against Cisco advisories" is off in **Settings → Meraki advisories** | Turn it on (see [Meraki advisories in Settings](#meraki-advisories-in-settings)) |
| "Sync Cisco PSIRT on a schedule" is off in **Settings → Cisco PSIRT openVuln** | Turn it on |
| The Cisco PSIRT Client ID and Client secret are not set in **Settings → Cisco PSIRT openVuln** | Enter them (see [Cisco PSIRT openVuln](#cisco-psirt-openvuln)); the Meraki check uses the same credentials |
| "Sync the GitHub advisories on a schedule" is off in **Settings → GitHub security advisories** | Turn it on |
| The sync is on but has not checked anything yet | Wait for its schedule, or start it from **Sync ▾** |
| No advisory sync covers this platform and no enabled advisory names it | Add or import advisories for the platform |

An administrator gets an **Open settings** button on the warning; other
users see the reason only. The page reads this from the overview's
[advisory coverage](#advisory-coverage); with a Plexus server from before
that list existed, the line and the warnings are not shown.

A new or reopened alert for a confirmed match at or above the severity floor in **Settings**
(default: high) is sent to the notification channels configured under
**Settings → Notifications**, like a monitoring alert: critical and high
advisories arrive as *critical*, medium as *warning*, low and info as
*info*, with alert type `software_vulnerability`, the device as the host,
the CVSS score as the value and a dedup key of
`software:<device key>:<advisory ID>`. The message names the device, its
version, the advisory, the first fixed versions and up to three bug IDs; a
field notice reads "affected by field notice FN74035: ...".

**Meraki and firmware alerts.** When an advisory names a Meraki family but
no affected firmware, the alert shows **Unconfirmed** ("Affected version
not stated by Cisco"). It matches devices in that family unless they already
run a fixed or later version in their release train. The device row, its
dialog, the alert list and the counts all use the advisory's severity. For
example, two unconfirmed high alerts show as **2 high**. The next refresh
corrects older **info** labels without sending notifications or clearing
acknowledgements.

An unconfirmed match never goes to a notification channel, even at the
lowest severity floor. If a later sync confirms that the device's version
is affected, Plexus sends one notification, subject to the usual settings.
If the version is outside the affected range, the alert closes.

Firmware status findings (see Meraki firmware status) are alerts of severity
info or low and follow the severity floor like any other alert, so at the
default (high) they are not sent.

## Software end of life

Besides the advisories, every tracked device has an end-of-life status for
the **release series** it runs: the day the series stops getting security
fixes. This is the software side; the hardware side (end of sale and
support of a device model) is the **Lifecycle** tab
([hardware-lifecycle.md](hardware-lifecycle.md)).

### Release series

- **OPNsense** names the series in the version: the year and month of the
  major release (`25.1.4_1` is series `25.1`, business edition `24.10.2` is
  `24.10`; the firewall reports it as `product_series`).
- **VMware ESXi and vCenter Server** take the release, the first two
  numbers of the version (`8.0.3-24022510` is series `8.0`), unless an
  entry matches the version.
- **[Cisco ACI](cisco-aci.md#software-versions-and-support)** uses the first
  two numbers, with built-in support dates for APIC 5.0–5.3 and switches
  15.0–15.3. The security support date drives alerts.
- **[Cisco Catalyst SD-WAN](cisco-sdwan.md#software-versions-and-support)**
  uses the first two numbers for identified platforms. The linked table
  lists the releases with built-in security support dates.
- **Every other platform** has the series an administrator's entry names.
  An entry covers the versions it is a prefix of on a version component
  boundary: `17.9` covers `17.9.4a` and `17.9.5`, not `17.90.1`. When two
  entries match, the longer one wins (`17.9` over `17`).

### Entries

The **Software End of Life** card on the Versions tab lists the entries:
platform, series, end-of-life date (the day security fixes stop), optional
release date, URL and notes, and an enabled switch. **+ Add Series**, **Edit**
and **Delete** need `software.write` and unrestricted inventory access.
Anyone with the `software` feature can see the list. Entries can also be
imported over the API (create or replace
by platform and series, source `import`). An entry is how every platform
gets a status; for OPNsense it overrides the built-in estimate, and for
VMware ESXi, vCenter Server, Windows Server, Cisco ACI and Cisco Catalyst SD-WAN
the built-in published date.

### The OPNsense estimate

OPNsense needs no entry. Its release engineering (the `CORE_NEXT` rule of
the opnsense/core `Makefile`) has two major series a year per edition, and a
series is maintained until its successor is released:

| Series | Successor | Estimated end of life |
|---|---|---|
| Community `YY.1` (January) | `YY.7` (July) | `20YY-07-31` |
| Community `YY.7` (July) | `YY+1.1` (January) | `20YY+1-01-31` |
| Business `YY.4` (April) | `YY.10` (October) | `20YY-10-31` |
| Business `YY.10` (October) | `YY+1.4` (April) | `20YY+1-04-30` |

The successor's release day is not known in advance, but every community
major so far shipped inside its month (between the 2nd and the 31st, most in
the last week), so the estimate is the **last day of the successor's release
month**: it is never early, so a firewall on the newest series is not called
end of life before its successor exists, and at most about a month late. The
`ending` status warns before it, and the firewall's own report (below) gives
the exact day in between. The API and the page mark such a date as an
estimate.

The firewall itself confirms it: once a newer major release is offered for
upgrade, its firmware status reports it (`upgrade_major_version` of
`core/firmware/status`, shown as **Major upgrade available** in the
firewall's details). A firewall that reports a newer major series makes its
series **end of life** at once, even before the estimated date (source
`reported`); one firewall's report counts for every firewall on that
series. Its date stays the estimate (it may still be ahead); the basis says
"the firewall reports major release ... is available". An administrator's
entry for platform `opnsense` and the series wins over both, with its
exact date.

### VMware ESXi and vCenter Server

A vSphere source ([virtualization.md](virtualization.md#vmware-vsphere-sources))
puts every ESXi host whose version it read on this page and, when the source
is a vCenter, the vCenter itself. Virtual machines are not listed: vSphere
holds the name of a guest system, not its patch level. A host that is also
an inventory host is listed once, under the source.

The version is the release and the build, `8.0.3-24022510`. The build is
what tells two patch levels of one update apart, and it is what the vendor's
security advisories name as fixed. Versions order by the release first and
the build next.

End of life needs no entry for the releases below: Plexus uses the end of
general support the vendor published, the day a release stops receiving new
security patches (source `published`; the same date for ESXi and vCenter).

| Release | End of general support |
|---|---|
| 6.5 | 2022-10-15 |
| 6.7 | 2022-10-15 |
| 7.0 | 2025-10-02 |
| 8.0 | 2027-10-11 |

Any other release, 9.0 included, is `unknown` until you add an entry for
platform `esxi` or `vcenter` and the series (`9.0`): no published date for
it was confirmed when the list was written, and Plexus does not guess one.
The list is part of Plexus and changes only with an update, so an entry is
also how you record a date the vendor moved; an entry wins over the list.

Security advisories for the two platforms are entered by hand or imported:
nothing is synced (see [Limits](#limits)). To cover every build of a release
below the fixed one, write the fixed build of each update the advisory
names, for example platform `esxi` with `8.0.3.*,<8.0.3-24585383` and
`8.0.2.*,<8.0.2-23825572` as two specifications. A plain `<8.0.3-24585383`
also matches 7.0 and every 8.0 Update 2 build.

An ESXi host that is only an inventory host, with no vSphere source, is
platform `esxi` when its stored software version or model holds
"VMware ESXi" (`VMware ESXi 8.0.3 build-24022510` is tracked as
`8.0.3-24022510`). Discovery does not store that text by itself: enter it
on the host, or add the host or its vCenter as a vSphere source.

### Windows Server on a Hyper-V server

A Windows server with the Hyper-V role that reports through its agent
([virtualization.md](virtualization.md#microsoft-hyper-v-servers)) is listed
on this page with the version of Windows it runs, source **Microsoft
Hyper-V**. Hyper-V is part of Windows and has no version of its own. The
server is an inventory host and is listed once, under this source. Virtual
machines are not listed: what runs in a guest is not read.

The version is the one Windows gives: `10.0.20348.2227`. The third number
is the build, which tells the release (20348 is Windows Server 2022); the
last is the update revision, which rises with each cumulative update. It
comes from the agent's security posture report (every 30 minutes). Until
that report has arrived, or when it names another build than the newer
health report (the server was upgraded since), the version is the base
version without the revision (`10.0.20348`), which says nothing about the
patch level. A server whose agent names no version is not listed.

End of life needs no entry for the releases below: Plexus uses the end of
extended support the vendor published, the day a release stops receiving
security updates (source `published`).

| Release | Build | End of extended support |
|---|---|---|
| Windows Server 2016 | `10.0.14393` | 2027-01-12 |
| Windows Server 2019 | `10.0.17763` | 2029-01-09 |
| Windows Server 2022 | `10.0.20348` | 2031-10-14 |
| Windows Server 2025 | `10.0.26100` | 2034-11-14 |

Any other build is `unknown` until you add an entry for platform
`windows-server` and the series (the build, `10.0.25398`). An entry wins
over the list, which is how you record a date the vendor moved or a paid
Extended Security Updates term.

Security advisories for this platform are entered by hand or imported:
nothing is synced (see [Limits](#limits)). What the server is missing is
shown where the agent reports it: its pending updates and the known
vulnerabilities of its build raise alerts on the host
([Windows Server monitoring](windows-server-monitoring.md)).

### Statuses

| Status | When |
|---|---|
| `supported` | The end-of-life date is further away than the warning window |
| `ending` | The date is within the warning window (default 60 days, **Warning window** on the card, admin; setting `eol_warn_days`) |
| `end_of_life` | The date has come (on the date itself, security fixes have stopped), or the firewall reports a newer major series |
| `unknown` | No entry covers the version and the platform has no built-in rule |

Each device's series status (series, status, date, days left or past, source
`entry` / `estimate` / `reported` / `published` and a one-line basis) is in the overview
(`devices[].lifecycle`). The device table shows it under the version
("End of life since 2026-01-31 (estimate)", "Ends in 23 days"), alongside
a separate [hardware badge](#meraki-hardware-end-of-life) when available.

The **End of life** filter on **Versions** counts each device once. The
first matching row below wins, so a device running a supported release on
hardware past end of support appears under **Ended**.

| Filter | When |
|---|---|
| **Ended** | The release series has reached end of life or hardware support has ended. |
| **Ending soon** | The series is in its warning window or hardware is near end of support. |
| **End of sale** | The vendor no longer sells the hardware. |
| **Supported** | The release series is supported. |
| **Unknown** | Neither the series nor the hardware has a known status. |

The overview returns this choice in `devices[].lifecycle_status` and the
counts in `summary.lifecycle`. They reflect the devices you can see after
applying the search, platform and source filters.

### Alerts

A series that is ending or end of life and runs on at least one tracked
device becomes a generated advisory of source `lifecycle`, ID
`lifecycle:<platform>:<series>` (for example `lifecycle:opnsense:24.7`),
titled "OPNsense 24.7 is end of life" or "... reaches end of life on
<date>", affecting every version of the series (`24.7.*`), with the
successor as the fixed version and no CVEs. It is synced on every refresh
(on the schedule, after each topology collection and on **Refresh**) and
after every entry or window change, so the alerts are raised, notified and
acknowledged like any other advisory's without anyone opening the page:

- severity **high** once the series is end of life (no more security
  fixes), **low** while it is ending, so with the default notification
  floor (high) the end of life is notified and the warning is not;
- a severity or enabled switch you change on the advisory is kept across
  syncs, also when an ending series reaches its end of life (the severity
  is then an administrator's, see [CVE enrichment](#cve-enrichment-nvd-and-cisa-kev));
  a severity nobody edited follows the status;
- when no device runs the series any more (it was upgraded) or the series is
  supported again (an entry moved the date), the advisory is withdrawn: it
  keeps its settings but affects no version, so its alerts resolve.

For built-in Catalyst SD-WAN dates the advisory lists only the tracked
versions using that date, so a more specific series entry can override it.
The built-in IOS XE advisory uses `lifecycle:sdwan-ios-xe:<series>` and
applies only to devices collected through Manager.

### Meraki advisories in Settings

**Settings → Meraki advisories** has five controls: **Check Meraki devices
against Cisco advisories** (a Cisco PSIRT product search per Meraki family in
use; the PSIRT client ID and secret above are needed; it runs on the scheduled
sync even with the Cisco PSIRT sync itself off, and then only the Meraki searches
run), **Take missing
firmware ranges from the NVD** (only with the first one on, and CVE enrichment on), **Read Meraki
firmware status from the Dashboard** (on by default), **Alert when a Meraki device reaches end of hardware support** (off by default, see [hardware end of life](#meraki-hardware-end-of-life)), and **Pages per
Meraki search** (a whole number from 1 to 20, default 5). Meraki advisory
rows show the source **Cisco PSIRT (Meraki)**. An advisory that states no
affected firmware carries an **Unconfirmed** marker ("Affected version not
stated by Cisco"): it is shown against every device of the family, and never
sent through a notification channel. Firmware status findings are listed
with the marker **Firmware** and the source **Meraki firmware status**; they
need no Cisco credentials and are controlled by **Read Meraki firmware status
from the Dashboard**.

### Meraki firmware status

With **Read Meraki firmware status from the Dashboard** on (the default), each
Meraki collection also reads the firmware status of every network
(`GET /networks/{networkId}/firmwareUpgrades`) and the upgrades scheduled
across the organization (`GET /organizations/{organizationId}/firmware/upgrades`,
one call). With it off, these reads are skipped, so there is no **Firmware status**
section and no firmware alerts. A device's detail page shows a **Firmware status** section, and
each software refresh raises an alert (source `firmware`, severity `info`) for
a device that is:

- **behind the latest stable release** (severity `low` when two or more
  release trains behind),
- **running a beta or candidate release**, or
- **waiting for a scheduled upgrade**.

The alert resolves when the device's firmware changes or the finding no
longer holds, as an end-of-life alert does. A key that may not read firmware
status gives one informational collection warning; the topology is still
collected and no firmware alerts are raised.

### Meraki hardware end of life

Each Meraki collection also reads the end-of-sale and end-of-support status
the Dashboard holds for the organization's devices
(`GET /organizations/{organizationId}/inventory/devices` with the
`eoxStatuses` filter, one paginated call that returns only devices with a
status). Only each device's serial, status and two dates are kept from the
answer. A device with a status shows a badge under its model in the device
table, and in its advisories dialog with the dates:

| Badge | The Dashboard's status | Meaning |
|---|---|---|
| **Hardware: end of sale** | `endOfSale` | The model is no longer sold; it is still supported. |
| **Hardware: near end of support** | `nearEndOfSupport` | Support for the model ends soon. |
| **Hardware: end of support** | `endOfSupport` | The model is no longer supported. |

The badge's tooltip gives the end-of-sale and end-of-support dates when the
Dashboard states them. The device's detail page in the topology has a
**Hardware end of life** section with the same values. A device the
Dashboard reports no status for shows no badge; so does every device until
the first collection and software refresh after the update, because stored
collections made before it do not hold the status. The status is the
Dashboard's own, as of the last collection: Plexus does not work it out from
the dates. These devices are also listed, with the dates, on
[Software > Lifecycle](hardware-lifecycle.md#meraki-devices). On **Versions**,
the [end-of-life filter](#software-end-of-life) uses both the hardware
status and the release series.

**Alerts.** A device that reaches end of support can raise a software alert.
This is off until an administrator turns on **Settings → Meraki advisories →
Alert when a Meraki device reaches end of hardware support**
(`meraki_eox_alerts_enabled`), so an update adds no alerts by itself. The alert
(source **Meraki hardware end of life**, severity `high`, notified like any
software alert) is raised once per device: later collections and firmware
changes do not raise it again. End of sale and near end of support raise
nothing. A device raises none when it is not monitored: a
[not monitored rule](monitoring.md#mute-or-not-monitored-rule) covers it, or
its inventory host or that host's group is set not to be monitored (mutes are
not considered). The alert resolves when the Dashboard no longer reports end of
support and when the device leaves the collection. It resolves at once when the
setting is turned off, and when a saved choice stops the device being
monitored: a group's or host's monitoring mode, a move to another group, a not
monitored rule, or **Stop monitoring** for a kind of device. A choice that
monitors the device again raises the alert again at once. A host moved to
another group by a file import takes effect at the next software refresh. A
collection that could not read the status leaves the alert as it
is. A status stored by a collection made before the update raises its alert
after the next collection.

A key that may not read the organization inventory gives one informational
collection warning; the topology and the firmware status are still collected
and no badge is shown. In `GET /api/software/overview` each device carries
`eox_status` (`end_of_sale`, `end_of_support`, `near_end_of_support` or
empty), `eox_end_of_sale` and `eox_end_of_support` (`YYYY-MM-DD` or empty).
The response layout was read from Meraki's published Dashboard API v1
OpenAPI specification (version 1.77.0, on 2026-12-22), not from a live
organization.

## API reference

`GET /api/software/export` downloads a workbook with one row per device and open alert, including acknowledged alerts. A device with none has one **No open alerts** row. **Devices** lists all matching rows; **Summary** records the UTC export time, filters, alert counts by severity and device counts by source. Each source in the export also has its own tab. The export includes only devices the caller can read and has no overview alert limit.

Use `search`, `platform` and `source` as for the overview. `eol_status` takes the combined software and hardware status (`supported`, `ending`, `end_of_life`, `end_of_sale` or `unknown`). Omit the filters to export all tracked devices in scope.

Refresh and all writes to advisories and end-of-life entries, including
imports, require `software.write` and unrestricted inventory access.

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/software/overview` | `summary` (`advisories` counts the whole catalogue, `field_notices` the field notices in it), `platforms` (the spread), `platform_catalog`, `devices`, open `alerts`, `advisories`, `advisories_total` (the catalogue's size before a search), recent `changes`, `settings` (no secrets), `advisory_coverage` (what checks each platform; see [Advisory coverage](#advisory-coverage)). Query `platform` and `source` (for example `inventory`, `meraki`, `cato`, `fmc`, `cisco_sdwan`, `probe`) narrow `devices` only. `search` narrows `devices` (name, model, serial, site, organization, version, or the ID, a CVE or a bug ID of an advisory the device has an open alert for), `alerts` (those of the devices found) and `advisories` (those whose ID, title, CVE or bug ID it names, and those with an alert on a device found); see [Bug IDs and search](#bug-ids-and-search). A device of an application probe whose application reports a newer release has `update_available` (that version) |
| `POST` | `/api/software/refresh` | Rebuild the tracked set and re-match; returns counts and the version changes (`software.write`) |
| `GET` | `/api/software/history?device_key=` | Every version one device was seen on, with `seen_from` / `seen_until` |
| `GET` | `/api/software/advisories?kind=&search=` | All advisories and field notices, each with `kind` and `bug_ids`. `kind` (`advisory` or `field-notice`, else 400) keeps one kind; `search` keeps the entries whose ID, title, CVE or bug ID contains it |
| `POST` | `/api/software/advisories` | `{"advisory_id", "kind"?, "title"?, "severity"?, "cvss"?, "platform"?, "product_match"?, "affected_versions": [...], "fixed_versions"?, "cves"?, "bug_ids"?, "url"?, "published"?, "summary"?, "enabled"?, "severity_source"?}`; 409 when the ID exists. `kind` is `advisory` (default) or `field-notice`, whose `advisory_id` must be a field notice number (`FN74035`, `FN 74035`, `74035`; stored as `FN74035`, 400 otherwise). `bug_ids` are Cisco bug IDs (`CSCwf67316`; 400 for anything else). `severity_source` `admin` keeps the severity from CVE enrichment, `default` lets enrichment set it; omitted, a body with a `severity` is the administrator's (on an edit: a severity that differs from the stored one) |
| `PUT` | `/api/software/advisories/{id}` | Replace an advisory (same body); a body without `kind` or `bug_ids` keeps the stored ones |
| `DELETE` | `/api/software/advisories/{id}` | Delete it and its alerts |
| `POST` | `/api/software/advisories/import` | `{"advisories": [...]}`, up to 1000; replaces by ID |
| `GET` | `/api/software/alerts?include_resolved=&device_key=` | Alerts with their advisory (including its `kind` and `bug_ids`) and device. `device_key` (a tracked device's key, as the overview lists it; URL-encode it) keeps that device's alerts only, each with the advisory's severity, `cvss`, `cves`, `fixed_versions`, `url`, `match_confidence` (`unconfirmed` when the advisory names no affected version) and `known_exploited`. A device with no alerts, an unknown key, or a device outside the caller's inventory groups gives an empty list |
| `POST` | `/api/software/alerts/{id}/acknowledge` | Mark an open alert as seen |
| `GET` | `/api/software/settings` | Refresh interval, notification floor, PSIRT settings and last sync, CVE enrichment settings and last run (`cve_*`, `nvd_base_url`, `kev_url`), the GitHub advisory sync (`ghsa_enabled`, `ghsa_repositories`, `ghsa_last_sync_*`), the connectivity check's `connectivity_source_address` and `connectivity_source_user`; `has_psirt_secret` and `has_nvd_api_key` instead of the secrets (admin) |
| `PUT` | `/api/software/settings` | Any of the fields; `psirt_client_secret` and `nvd_api_key` are write-only, `""` clears them; `connectivity_source_address` must be one IP address and `connectivity_source_user` at most 128 characters without control characters (400 otherwise) (admin) |
| `POST` | `/api/software/psirt/test` | Sign in to Cisco PSIRT with the stored credentials (admin) |
| `POST` | `/api/software/psirt/sync` | Start a sync; returns `job_id` (admin) |
| `POST` | `/api/software/sources/check` | [Check connectivity](#check-connectivity) of every feed and wait for it. Body `{"source_address"?, "source_user"?}`: an IP address, saved as `connectivity_source_address`, and a user name or e-mail, saved as `connectivity_source_user`; omitted uses the stored one, `""` clears it (400 for an invalid value, and nothing is saved). Returns `checked_at`, `source_address`, `source_user`, `counts` (`ok`, `warn`, `fail`) and `sources`, each with `key`, `label`, `used_by`, `enabled`, `url`, `mirror`, `status` (`ok`, `warn`, `fail`), `summary` and `stages` (`key` `address`, `dns`, `guard`, `path` or `request`, `label`, `status` `ok`, `warn`, `fail` or `skipped`, `message`, `detail`, `hint`; the path stage `trace` with `source`, `source_user`, `target`, `protocol`, `port`, `via_proxy` and `results` [`destination`, `verdict`, `summary`, `internet`, `stopped_at`, `decided_by`, `egress`, `nat`, `hops`]; the request stage `http_status` or `error`) (admin) |
| `GET` | `/api/software/psirt/jobs/{job_id}` | Progress and result of a sync |
| `POST` | `/api/software/cve-enrichment/run` | Start an NVD / CISA KEV enrichment run; returns `job_id`; 400 while it is turned off, 409 while one runs (admin) |
| `POST` | `/api/software/ghsa/sync` | List the GitHub advisories of the monitored applications now and wait for it; returns `status`, `upserted`, `withdrawn`, `unmapped`, `errors`, `message`; 400 while it is turned off, 409 while one runs (admin) |
| `GET` | `/api/software/cve-enrichment/jobs/{job_id}` | Progress and result of a run (`counts`: `cves`, `looked_up`, `failed`, `remaining`, `known_exploited`, `advisories_updated`, `became_known_exploited`) |
| `GET` | `/api/software/eol-entries` | The end-of-life entries and the warning window (`warn_days`) |
| `POST` | `/api/software/eol-entries` | `{"platform", "series", "eol_date", "release_date"?, "url"?, "notes"?, "enabled"?}`; 409 when the platform and series exist (`software.write`) |
| `PUT` | `/api/software/eol-entries/{id}` | Replace an entry (same body) |
| `DELETE` | `/api/software/eol-entries/{id}` | Delete an entry |
| `POST` | `/api/software/eol-entries/import` | `{"entries": [...]}`, up to 1000; replaces by platform and series |

Every write is recorded in the audit log under category `software`. Tables:
`software_versions`, `software_version_history`, `software_advisories`,
`software_alerts`, `software_settings` (migration 0067), `cve_enrichment` and
the advisories' severity source and KEV columns (migration 0129), `software_eol_entries`
and `software_versions.major_upgrade` (migration 0130), the advisories' `kind` and
`bug_ids_json` (migration 0185), and `software_alerts.match_confidence`
(migration 0260).

### Advisory coverage

The overview's `advisory_coverage` lists, for each platform with a tracked
device the caller may read, what checks it for advisories. A caller limited to
some inventory groups gets only the platforms of the hosts in those groups,
counted over those hosts. No credential is in it.

| Field | Meaning |
|-------|---------|
| `platform`, `label` | The platform key and its name |
| `devices` | Tracked devices of the platform |
| `advisories` | Enabled advisories and field notices that concern the platform: those naming it, entered or imported ones naming no platform, and synced ones naming no platform when their source covers the platform (a Cisco PSIRT advisory answered for several Cisco platforms is counted for the Cisco platforms only, never for a Meraki platform). One found on given devices is counted only for the platforms of those devices. Counted from the sources below only; firmware status, audit and end-of-life findings are not counted |
| `unconfirmed` | How many of those name no affected version (see [Meraki advisories in Settings](#meraki-advisories-in-settings)) |
| `sources` | One entry per source that feeds the platform or has an advisory counted for it: `source`, `advisories`, `status` and `last_sync_at` |
| `reason` | Empty when an advisory concerns the platform or one of its sources has run. Otherwise why nothing checks it |

The sources are `manual` (entered on the Advisories tab), `import`,
`cisco-psirt` (the Cisco version sync, for the platforms in
`settings.psirt_platforms`), `cisco-psirt-meraki` (the Meraki family search,
for the Meraki platforms) and `github-ghsa` (Home Assistant and Jellyfin).
`last_sync_at` is the UTC start time of the source's last sync that was
answered (a sync that failed, or whose every query failed, leaves it as it
was); it is empty for `manual` and `import`, and for a source that has not run.
A Cisco PSIRT or Meraki sync that had nothing to ask (no tracked Cisco device
with a version, or no tracked Meraki family with one) does not count, and is
not a failure: an earlier time stays. With no earlier one and no stored
advisories of the source, its status stays `no_sync_yet`, and the page says
the sync *has not checked anything yet*.

A source's `status` is `ok`, or one of the codes below. A platform's `reason`
is the code of its own feed, or `no_advisory_source`.

| Code | Meaning |
|------|---------|
| `meraki_advisories_off` | **Check Meraki devices against Cisco advisories** is off |
| `psirt_sync_off` | The Cisco PSIRT sync is off |
| `github_sync_off` | The GitHub advisory sync is off |
| `psirt_credentials_missing` | The sync is on but no Cisco PSIRT client ID and secret are stored |
| `no_sync_yet` | The sync is on and can run, but has not checked anything yet: no run has been answered, or none had anything to ask |
| `no_advisory_source` | No sync covers the platform and no enabled advisory concerns it |

After an update, a Meraki source that synced before reads `ok` with an empty
`last_sync_at` while its advisories are stored, until its next sync.

## Limits

- Plexus does not know which versions a vendor has released; "behind" is
  relative to your own fleet. End of life is known for OPNsense (estimated
  from the release cadence, confirmed by the firewall), for VMware ESXi and
  vCenter Server 6.5 to 8.0 and Windows Server 2016 to 2025 on a Hyper-V
  server, and selected [Cisco ACI](cisco-aci.md#software-versions-and-support)
  and [Catalyst SD-WAN releases](cisco-sdwan.md#software-versions-and-support)
  (lists of published dates built into Plexus, not feeds) and for
  the series an
  administrator enters; there is no end-of-life feed for the other vendors.
- VMware security advisories (VMSA) are not synced. Broadcom publishes them
  on its support portal with no documented feed of affected and fixed
  builds: the portal's list is reported to give the advisory, its severity
  and its CVE ids, while the builds are in a table on each advisory's page.
  Plexus was not able to check that list when this was written, and reads
  none of it. Enter or import the advisories you care about. Meraki firmware
  availability (the Dashboard's per-network upgrade information) is not
  read yet.
- Cisco PSIRT and GitHub (the monitored applications) are the only
  advisory feeds. Advisories for F5 BIG-IP, Meraki, Cato, Juniper, Arista, Fortinet,
  Palo Alto, Aruba, Netgear, Dell, Extreme, HPE Comware, Ruckus, Huawei, Ubiquiti,
  MikroTik, VyOS, Check Point, SonicWall, WatchGuard, Eaton, Vertiv, Raritan,
  Server Technology, Supermicro, TrueNAS, NetApp, QNAP, wireless controller,
  printer, room sensor unit,
  UniFi and APC devices and for
  Windows Server on a Hyper-V server have to be entered or
  imported; the version specification grammar is meant to make that quick.
- Cisco field notices are not synced: Cisco publishes no public field
  notice feed, its field notice API is part of the CX Cloud API (it needs a
  CX Cloud API entitlement), and cisco.com refuses automated clients. Enter
  or import them ([Cisco field notices](#cisco-field-notices)).
- CVE enrichment adds scores and the known-exploited flag to the CVEs an
  advisory already names. It does not find CVEs for a version: matching
  versions to CVEs through NVD's CPE data is not done.
- A version is matched as a string of parts; an advisory that depends on a
  feature being configured (most Cisco advisories list "vulnerable
  configurations") will alert on every device running an affected version,
  whether or not the feature is in use. Read the advisory before acting.
- An inventory host whose version Plexus has not read (no SNMP enrichment,
  no SSH poll) is not tracked.
