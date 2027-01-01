# Cisco ACI: read-only fabric discovery and monitoring

**Design, 1 January 2027.** One Plexus Source represents one on-premises
Cisco Application Centric Infrastructure (ACI) fabric, including its pods.
Read its Application Policy Infrastructure Controllers (APICs) over HTTPS.
An operator should be able to follow a leaf port to a learned endpoint,
its endpoint group (EPG), bridge domain (BD), routing context (VRF),
contracts and external attachments, and distinguish a failed port from a
policy fault or a collector that lost access.

This is a proposal. **No ACI release has been qualified in Plexus.**
The first qualification pair is [APIC 6.1(2) and Nexus 9000 ACI-mode
16.1(2)][release], using the [6.1(x) APIC Management Information Model
(MIM)][mim]. Pin the actual maintenance builds in the compatibility table
after qualification. Other trains, mixed versions during upgrades, Cloud
APIC, multi-site orchestration and standalone NX-OS are outside that claim.
Allow a read-only capability check on an unfamiliar build; show unsupported
or mixed results, retain raw versions, and withhold unqualified state and
automatic version verdicts. Do not infer a switch build from its APIC.

**Evidence convention.** Linked classes below are Cisco's published MIM
object definitions. `properties`, `validValues`, `dnFormats`, `containedBy`
and `readAccess` specify the fields, vocabulary, hierarchy and rights.
The [REST guide][rest] specifies the operations and encoding. Collection
budgets, classifications, thresholds and identifiers below are Plexus
decisions. **Lab** means a release or installation must demonstrate the
behavior; a schema entry alone does not show that APIC populates it.

## Account, access check and session

Use a dedicated local, non-interactive account. For full coverage assign the
`admin` **role with privilege type read-only** in security domain `all`,
with no write roles or inherited write grants. This is broad read visibility:
use a separate account, never the built-in administrator. Cisco defines role,
privilege type and security domain independently in [APIC Security, User
Access and AAA RBAC][rbac] and the [roles matrix][matrix]. In particular,
the 6.1 model lists only `admin` for reading `faultInst`. A narrower custom
reader may omit that feed. Do not promise that a role named `read-all`
can see every object, request write privileges or probe by writing.

The only APIC session calls are the following [authentication methods][rest].
Use JSON over the configured HTTPS origin; `.json` selects the representation.

| Method and path | Right | Request and response used |
|---|---|---|
| `POST /api/aaaLogin.json` | Authenticate as the configured account; no existing token | `{"aaaUser":{"attributes":{"name":"<user>","pwd":"<secret>"}}}`. Read `imdata[].aaaLogin.attributes.token`, `refreshTimeoutSeconds` and the session `Set-Cookie` ([cookie protocol][management], [user fields][user]). |
| `GET /api/aaaRefresh.json` | Refresh own authenticated session | No body. Replace the token and cookie with the renewed values; use the returned timeout when present. |
| `POST /api/aaaLogout.json` | End own session | `aaaUser.attributes.name` only. Discard local state even on failure. Cisco's “Logging In” note warns that the session may persist until timeout. |

Send the returned APIC session cookie only to that controller. Use an
isolated in-memory cookie jar; never put tokens in URLs. Refresh once under
a lock before 80% of the reported lifetime, with headroom for the next
request. Reject missing or invalid session material. On confirmed expiry
allow one fresh login and replay only the interrupted read; no login loop
on bad credentials, policy denial or ambiguous errors. Stop refreshing and
attempt logout in cleanup. **Lab:** cookie spelling and scope, rotation,
refresh response, absolute expiry, challenge-token requirements and actual
logout behavior. Interactive MFA, challenge-only deployments and external
login domains are outside the initial account profile.

Reuse Sources' encrypted secret storage, owner/Modify checks and private
binding pattern. Validate the origin with `validate_https_host` and
`guard_api_host`, verify hostname and certificate with system or supplied
CA, disable redirects, and send no credentials to an address learned from
inventory. Redact credentials, cookies, bodies, query DNs and fault text in
diagnostics. Return a safe category, class and page, not remote error text.

Check access using the same reads as collection. Require a nonempty node
inventory, identified controllers, consistent fabric domain and at least
one matching controller serial from the saved binding on subsequent reads.
The domain name alone is not unique. Pin the origin, domain and controller
set server-side after validation. A replacement controller set with no
overlap or a change of origin needs a new identity check before binding;
a different fabric gets a new Source. A failed edit keeps the previous
credential and binding. Fence pending collections on source revision.
**Lab:** controller serial availability, failover and visibility from each
member; don't silently follow a cluster redirect or mix pages from members.

Probe each enabled family, compare known sentinel nodes and tenants with
the operator's expected scope, and display complete, restricted, empty,
unsupported or failed reads separately. Cisco can return “DN/Class Not
Found” on a forbidden read [instead of an authorization error][rbac].
A successful empty page is not proof of global visibility. If the fabric
identity cannot be established, stop; if a family is inaccessible, report
partial coverage. A tenant-only account cannot certify fabric monitoring.
Never expose cached out-of-scope objects after a scope reduction.

## Read allow-list and topology

Each linked class `C` below denotes exactly **`GET /api/class/C.json`**.
The only other data operation is **`GET /api/mo/{D}.json?query-target=subtree&target-subtree-class=C`**
for a bounded subtree of the *same* class, as described under scale.
Both use [class queries, query scoping, response structure and paging][rest].
Strip the MIM package colon, keeping case. Read `totalCount` and
`imdata[].<C>.attributes`; `dn` (distinguished name) is required on
**every** row in addition to the listed projection. Reject unexpected
classes, error envelopes, invalid counts and malformed identities, even on
HTTP success. No write to a managed object, subscriptions, CLI or direct
switch sign-in.

Every GET needs a session, read visibility of its domain and a listed
class read privilege. **All** rows allow `admin` read-only. The right column
gives one narrower MIM alternative per class where available; for subtree
queries the root must also be visible with its row's right. `F` =
`fabric-equipment`, `A` = `access-connectivity`, `P` = `fabric-protocol`,
`T` = `tenant-connectivity`, `E` = `tenant-epg`, `X` =
`tenant-ext-connectivity`, `S` = `tenant-security`, `O` = `ops`.
These are privilege names, not a claim that similarly named roles cover
every domain. **Lab:** reconcile effective privileges with the installed
role matrix, including parent and target visibility.

### Fabric, runtime and versions

| Class (Cisco definition) | Attributes besides `dn` and use | Read |
|---|---|---|
| [fabricPod][pod] | `id` → pod/site boundary | F |
| [fabricNode][node] | `id, role, name, serial, model, address, fabricSt, version` → registered controllers, leaves and spines within that pod | F |
| [topSystem][system] | `id, podId, role, serial, state, version` → system under the same node, cross-check identity | F |
| [infraCont][cluster] | `fbDmNm, healthy` → observing controller's fabric domain and view of cluster fitness | F |
| [infraWiNode][member] | `podId, id, name, addr, apicMode, adminSt, operSt, health` → observer's view of a **member**, not necessarily itself | F |
| [firmwareCtrlrRunning][controller-fw] | `version` → controller running image under its system | F |
| [firmwareRunning][switch-fw] | `version` → switch running image under its system | F |
| [fabricLink][link] | `n1, s1, p1, sp1, n2, s2, p2, sp2, linkState, wiringIssues` → both node, slot, port and subport tuples within the pod | F |
| [fabricPathEp][path] | `name` → path target, including protected pairs and extender paths | F |
| [l1PhysIf][physical] | `id, adminSt` → physical port on a node | A |
| [ethpmPhysIf][ethernet] | `operSt, operStQual` → runtime child of the physical port | A |
| [tunnelIf][tunnel] | `id, src, dest, tType, adminSt, operSt` → directed tunnel interface on the reporting node | F |
| [bgpPeerEntry][bgp] | `addr, localIp, operSt` → BGP session under the reporting node and routing domain | P |
| [ospfAdjEp][ospf] | `id, peerIp, operSt` → OSPF neighbor under instance, domain and interface | P |
| [fabricHealthTotal][total] | `cur, updTs` → fabric or pod score, distinguished by parent | F |
| [healthInst][health] | `cur, updTs` → object's own score, only for a matching parent | O |
| [faultInst][fault] | `code, cause, severity, lc, descr, created, lastTransition, occur, ack` → current fault and lifecycle on its parent | `admin` only |

Use the full DN of the reporting node, including pod. In an `infraWiNode`
DN the node **before** `av` is the observer; the member is identified by
the row's `podId, id`. Keep observations separate until reconciled. Never
count a view as another controller. Reject ambiguous joins and bare `sys`
roots without node identity. Keep non-target roles (`vip`, `vleaf`,
`protection-chain`, `unsupported` and unfamiliar values) as unclassified
inventory, with no assumed switch image or availability.

### Tenancy, contracts and endpoints

| Class | Attributes besides `dn` and use | Read |
|---|---|---|
| [fvTenant][tenant], [fvAp][app] | `name` → tenant and application profile hierarchy | T |
| [fvCtx][ctx], [fvBD][bd] | `name, seg` → VRF and BD respectively; preserve separate identities | T |
| [fvRsCtx][bd-ctx] | `tDn, tnFvCtxName, state` → BD to VRF | T |
| [fvSubnet][subnet] | `ip, scope` → prefix with its actual BD or EPG parent | T |
| [fvAEPg][epg] | `name, pcTag` → application EPG in profile | E |
| [fvRsBd][epg-bd] | `tDn, tnFvBDName, state` → EPG to BD | E |
| [fvRsPathAtt][binding] | `tDn, encap, state` → configured static path attachment | E |
| [vzBrCP][contract] | `name, scope` → contract, scoped to owning tenant | S |
| [fvRsProv][provider], [fvRsCons][consumer] | `tDn, tnVzBrCPName, state` → provider and consumer edges from application or external EPG | S |
| [vzSubj][subject] | `name, revFltPorts` → subject under contract | S |
| [vzRsSubjFiltAtt][attachment] | `tDn, tnVzFilterName, action, state` → subject's common filter relation | S |
| [vzFilter][filter], [vzEntry][entry] | Filter `name`; entry `name, etherT, prot, sFromPort, sToPort, dFromPort, dToPort` → filter terms | S |
| [fvCEp][endpoint] | `mac, encap, bdDn, vrfDn` → learned client in its EPG; do not rely on the hidden `ip` property | E |
| [fvIp][ip] | `addr` → all addresses whose direct parent is that client | E |
| [fvRsCEpToPathEp][learned] | `tDn, state` → learned path(s); keep distinct from configured bindings | E |

Use source, class and full DN for object keys. Parse parent segments with
bracket depth: a path DN or a prefix inside brackets may contain `/`.
Join a relation to its owning parent and the exact typed `tDn`, even for
shared contracts in another tenant. A target name is only a label if the
target is absent, inaccessible or ambiguous. Keep unresolved edges with
reason; never synthesize a shared target by matching names. Show contract
direction and terms as configured intent. Direction-specific term trees,
inherited or imported policy, service graphs, enforcement and packet-path
verdicts are gaps. A contract is not evidence that traffic passed.

Store multiple addresses and paths as sets per endpoint. A move changes
attachments; an EPG change creates a different scoped observation. Never
merge by MAC or IP alone, infer an outage from aging, or import clients as
managed hosts. Keep unsupported parents (for example endpoint security
groups) outside the application EPG projection and report their counts.

### External connectivity

| Class | Attributes besides `dn` and use | Read |
|---|---|---|
| [l3extOut][l3], [l3extInstP][l3epg] | `name` → L3Out and its external EPGs | X |
| [l3extRsEctx][l3ctx] | `tDn, tnFvCtxName, state` → L3Out VRF | X |
| [l3extSubnet][l3sub] | `ip, scope` → external EPG prefix and policy scope | X |
| [l3extLNodeP][l3node], [l3extLIfP][l3if] | `name` → logical node and interface profiles | X |
| [l3extRsNodeL3OutAtt][l3router] | `tDn, rtrId, state` → border leaf and configured router ID | X |
| [l3extRsPathL3OutAtt][l3path] | `tDn, ifInstT, addr, encap, state` → routed attachment and addressing | X |
| [l2extOut][l2], [l2extInstP][l2epg] | `name` → L2Out and external EPGs | X |
| [l2extRsEBd][l2bd] | `tDn, tnFvBDName, encap, state` → bridged BD binding | X |
| [l2extLNodeP][l2node], [l2extLIfP][l2if] | `name` → logical node and interface profiles | X |
| [l2extRsPathL2OutAtt][l2path] | `tDn, state` → bridged path | X |

Resolve attachments via `fabricPathEp`. Only a verified single-node,
single-port match can inherit physical link evidence. Preserve protected
pairs, aggregates and extender paths as logical targets; aggregate member
state is a gap. Track BGP and OSPF sessions at their own runtime DNs, including
sessions for which the external connection is uncertain. Associate with an
L3Out only on a verified unique node, routing domain and interface/address
match. **Lab:** routing-domain encoding, numbered/unnumbered interfaces,
subinterfaces, peer addresses, breakouts and protected paths. No guessing
from a neighbor IP, port name or VRF suffix. Static routes, other protocols,
remote device health, prefix reachability and whole-L3Out failover remain
unknown. An external subnet is policy, not an installed route.

## Paging, throttling and large installations

1. Request `order-by=C.dn|asc&page=0&page-size=500` (encode query
   parameters) and advance `page` by one at a fixed size. `500` is a
   Plexus starting point. For example, the first switch and controller
   inventory page is `GET /api/class/fabricNode.json?order-by=fabricNode.dn%7Casc&page=0&page-size=500`.
   Parse `totalCount` as a nonnegative integer.
   Accept a zero first page only as an empty scoped result. Stop when the
   distinct DN count reaches the stable total. A short nonfinal page,
   repeated or out-of-order key, count drift, malformed row or cap is
   incomplete. Restart that partition from zero once, then report partial.
   [Cisco regenerates each page][rest]; even stable counts cannot exclude
   churn. Never delete on absence from one scan. **Lab:** `dn` ordering,
   count semantics and maximum effective page size on every class.
2. [Cisco's scale guidance][rest] warns of a 100,000-object result limit
   and 90-second query timeout. Paging alone cannot bound server work.
   Start high-volume reads at visible roots: `fvTenant` then `fvAp`/EPG
   for application clients, IPs and learned paths (also partition L2Out
   clients by `l2extOut`/`l2extInstP`); `fabricPod` then `fabricNode` for
   ports, tunnels and peers. Use the subtree GET above with the same page
   parameters. Construct `{D}` only from validated, encoded inventory
   DNs of allowed root classes. Reject traversal and URL delimiters.
   On “too big”, discard the partition and split into disjoint known
   children. Do not repeat an oversized query unchanged. If even one
   EPG is too large or roots cannot cover the class, mark the remainder
   incomplete. For health and faults a narrowed tenant/node read misses
   other ancestors: explicitly report that gap, never claim fabric-wide
   coverage. **Lab:** subtree membership, including direct children,
   and error representation on a large fabric.
3. Serialize work per source and share an origin budget across manual,
   scheduled and validation reads. Start at one request/second, one in
   flight, no bursts, with a lower configurable budget including per-minute
   limits. Use `RequestPacer` under a lock and a shared lease; account for
   other clients behind the same address. Cisco documents [global HTTPS
   throttling up to 40/s or 2,400/min from 6.1(2)][throttle] and [per-IP
   503 responses and a 2/s login/refresh throttle in its example][slow].
   These are not allocated capacity. No custom throttle tag. **Lab:**
   obtain actual global, authentication and proxy limits.
4. Use bounded connect/read deadlines (initially 5/95 seconds) and up to
   three read retries with `retry_delay`, jitter and a shared cooldown for
   transient timeouts, 503 or 429. Respect longer server delays by deferring
   the run. Categorize overload separately from too-large and denied reads.
   Do not retry invalid TLS, credentials, schema or access errors as load.
5. Prioritize identities and runtime over policy and endpoints. Start with
   15-minute runtime collections (including faults, health and versions),
   hourly policy and opt-in endpoint detail.
   Reserve time for the next runtime scan. At one request/s, 100,000 clients
   with one address and one path each cost **at least 600 requests / 10
   minutes** at 500 rows/page before partition overhead. Estimate cost per
   family from counts; cap each run by elapsed time, pages, decompressed
   bytes and rows (initially 12 minutes, 700 pages, 256 MiB and 350,000
   total rows, whichever comes first). Show actual usage, coverage and
   last successful time. Tune only from measured fabric headroom.
6. Stream projections into bounded staging keyed by revision, generation
   and partition. Keep endpoint lookup paginated on the server and show
   counts on the map rather than loading every client into every snapshot.
   Rotate whole partitions fairly across runs; publish per-partition
   freshness, never assemble a fictional single-time complete scan.
   Yield to runtime work at page boundaries. On cancel, restart, changed
   binding or loss of lease discard unfinished pages; resume from a complete
   partition boundary after revalidation. Commit each generation once;
   fence late writers. Keep the last good view with a stale label on
   failure. Cached rows cannot supply new state, samples or fault clears.

## Availability decisions

The raw words below come from the linked class properties above. The
mapping is a Plexus policy, not Cisco's definition of an SLA. Preserve
raw values, reason, source member and observation time. All absent, stale,
malformed, unsupported, contradictory or new values default to **unknown**;
never substitute a MIM default for an omitted value. `defaultValue` in
metadata is not a wire state. Planned removal and maintenance are excluded
from measured uptime. Configuration, labels and API success do not imply up.

| Signal | Up | Down | Degraded | Unknown / qualification |
|---|---|---|---|---|
| Leaf/spine `fabricNode.fabricSt` | `active` | `inactive` | `discovering` | `disabled`, `decommissioned`, `maintenance`, `undiscovered`, `unsupported`, `unknown` |
| `topSystem.state` | `in-service` | `out-of-service` | `requesting-tep`, `downloading-boot-script`, `downloading-firmware`, `invalid-ver` | No qualified system row |
| Controller `infraWiNode.operSt` | `available` | `unavailable` | Available with impaired fitness below | `unregistered`; `adminSt=out-of-service` or missing; only `in-service` participates |
| Controller `health` | `fully-fit` corroborates available | Never alone | `data-layer-synchronization-in-progress`, `data-layer-partially-diverged`, `data-layer-entirely-diverged`, `data-layer-partially-degraded-leadership`, `data-layer-entirely-degraded-leadership` | `never-known`, `not-created`, `unknown-now` give no fitness evidence |
| Cluster `infraCont.healthy` | Complete, consistent `yes` | Never by itself | Any confirmed `no`, including conflicting fresh yes/no views | Incomplete observer set without confirmed impairment |
| Port `ethpmPhysIf.operSt` | `up` | `down` | `link-up` (carrier only, **Lab**) | `channel-admin-down`, `unknown`; require `l1PhysIf.adminSt=up`, exclude `down` |
| `fabricLink.linkState` | `ok` with `wiringIssues=none` and both ports up | A positively matched enabled end is down | `invalid`, reported wiring issues other than `none`, or degraded end | No reliable end match or insufficient evidence for up |
| `tunnelIf.operSt` | `up` | `down` | None | `adminSt=down` or missing; require `adminSt=up` |
| `bgpPeerEntry.operSt` | `established` | `idle`, `error` | `active`, `connect`, `open-sent`, `open-confirm`, `closing` | `shut`, `illegal`, `unknown`, `unspecified`; `active` is **not** established |
| `ospfAdjEp.operSt` | `full` | `down` | `attempt`, `initializing`, `exstart`, `exchange`, `loading` | `self`, `unknown`, `two-way` (may be normal on a broadcast segment) |
| Every listed `Rs…` relation's `state` | Never | Never | None for reachability | `formed` means resolved only; `unformed`, `missing-target`, `invalid-target`, `cardinality-violation` are configuration findings. All are **unknown for forwarding**; no structural-edge SLA |

Apply exclusions first. For switches require known membership. Use the
membership result when the system row is unavailable; with both signals,
conflicting up/down is unknown, otherwise down precedes degraded then up.
A known maintenance or unsupported membership overrides runtime. For
APICs use member runtime, not switch membership or `topSystem.state`.
Reconcile fresh observers by member; conflicting availability is unknown
with a cluster discrepancy. Require two agreeing observers for down; a
single unavailable report is unknown. Fitness can only downgrade available
to degraded; missing fitness is a separate gap. A failed HTTP connection
does not establish the state of any member.
Keep `active`, `standby` and `apicX` modes distinct: monitor a registered
standby for appliance availability, not as failed active capacity; exclude
unqualified `apicX` and unknown modes. **Lab:** observer completeness,
default versus real `out-of-service`, admin shutdown, controller replacement,
discovery, standby and upgrade transitions. Until validated, ambiguous
down indications stay unknown. A physical failure takes precedence over a
wiring warning; do not infer failure of every redundant logical attachment.

**Health.** Keep `cur` as a score, not uptime or reachability. Accept
integers 0–100 as a Plexus validation rule; retain `updTs` separately from
read time. **Lab:** confirm range, sentinel values, whether timestamps
change only on score changes, scoring policy and covered object classes.
Record fabric, pod and selected object scores as entity values with daily
rollups. A proposed health indicator is up at 90–100, degraded at 0–89,
unknown without a valid current score, never down solely from score.
Label this as *health*; only an independently up device may be downgraded
to degraded by its own poor score or a confirmed direct major/critical
fault. No propagation from a parent or descendant. Tenants, VRFs, BDs,
EPGs, contracts, clients, pods and external policy objects have no proven
reachability in these reads: show health and findings separately, no
synthetic device/site uptime. Missing optional evidence cannot clear a
previous impairment.

**Faults.** Attach by exact parent DN. Use one vendor-feed incident per
source, fault DN and `created`; order updates by `lastTransition`, keep
`occur` as context and treat `ack` as metadata. A new occurrence must
not be closed by an older clear. With `lc=raised`, `critical`/`major`
mean degraded evidence, `minor`/`warning` are warnings and `info` is
informational. `soaking` is pending; `soaking-clearing` and `raised-clearing`
hold any existing incident. `retaining` means resolved per [Cisco's fault
lifecycle][monitoring]; `severity=cleared` also clears with coherent newer
evidence. Conflicting lifecycle/severity, `unknown` or unfamiliar words
hold state and mark uncertainty. No fault alone sets down or proves up.
Use explicit recovery (`tracker_recovery=False`); missing faults become
unconfirmed, not resolved, including on a restricted or failed scan.
Expose unresolved age for review. **Gap:** polling `faultInst` can miss
short-lived faults and clears between reads; no historical replay. **Lab:**
soak/retention timings, delegated duplicates, re-raise identity and clears.

## Plexus monitoring and software parity

* **Snapshots and state.** Proposed provider `cisco_aci` uses the shared
  Sources build and store path in `netcontrol/routes/meraki_topology.py`.
  Feed every stored snapshot through `record_snapshot_states`. Extend
  `netcontrol/integrations/availability.py` for the cluster, controllers,
  switches, runtime ports, links, tunnels and adjacencies above. Convert
  up/down/degraded/unknown to `online`/`offline`/`alerting`/`unknown` for
  nodes; explicitly map runtime edges and direction, never attach status
  to containment. Preserve parallel links and distinct neighbor sessions.
  Bound identity by provider, source, entity type and DN, with a new device
  generation on confirmed serial replacement. Imported hosts link by
  confirmed source identity; independent SNMP/SSH host polls stay in
  `netcontrol/routes/monitoring.py`. No duplicate availability alerts.
* **Gaps and recovery.** Do not mark ACI classes clean for automatic
  deletion on absence. Extend partial-family handling: retain identity
  and history; emit unknown for missed due reads, including whole-source
  failure. A server watchdog expires stale runtime observations after two
  scheduled intervals even if collection stops. Do not advance freshness
  on cached or skipped data. Unknown neither opens an outage nor closes
  one. Retire only on confirmed removal, retaining past SLA evidence.
  Persist the generation and processing watermark so a crash between
  storage and tracking can replay idempotently without duplicate alerts.
* **History and SLA.** Use `routes/db/topology_availability.py` for
  persisted states, transitions, outage intervals and time-weighted
  `topology_uptime` over any requested window. Include the state at the
  left boundary. Divide up plus degraded seconds by known seconds; show
  unknown duration and no result at zero coverage. Preserve transitions,
  boundary state, daily value rollups and SLA status for at least 365 days
  and longer than raw retention; verify pruning does not erase retired
  entities prematurely. Register provider labels, entity selectors,
  dependencies, mutes and `_TOPOLOGY_PROVIDER_RE`. Scheduled
  `netcontrol/routes/topology_sla.py` evaluation must persist breaches in
  `monitoring_alerts` and notify configured channels, including for entities
  without inventory hosts; verify recovery and suppression. Use the
  entity-value path for score thresholds and the vendor feed for faults.
* **Measurement gap.** No selected field establishes path latency, jitter,
  packet-loss percentage or a sampling interval for those metrics.
  No zero filling, conversion of score into loss, or use of APIC response
  time. Offer uptime only for runtime entities. Additional telemetry needs
  separately documented units, direction, time base and lab correlation.
* **Authorization.** Scope every view, search, export, alert, aggregate and
  detail to the source and any linked inventory objects on the server.
  A hidden parent hides its children, addresses, counts and incident text.
  Require feature Modify plus applicable owner checks for changes; unknown
  and inaccessible IDs have the same 404. Recheck before publishing a
  generation. Never send APIC credentials or topology to advisory services.

### Releases and advisories

Extend `netcontrol/integrations/software/versions.py` (`PLATFORMS`,
`_VERSIONED_PROVIDERS`, `snapshot_platform`, `snapshot_devices` and
`snapshot_device_key`). Keep a `Version` detail row, provenance and full
build including suffixes for each controller, leaf and spine. Prefer the
role-specific running class, then that node's `topSystem.version`, then
`fabricNode.version`. A mismatch is a visible conflict: keep observations,
withhold automatic matching. Track unfamiliar builds as opaque history;
missing version is a gap, not a downgrade. Use scheduled and post-collection
refresh, version history, `software_alerts` and existing delivery channels.

| Proposed OS key | Evidence and coverage |
|---|---|
| `aci-switch` | Leaf/spine in the bound ACI fabric. Cisco [Software Checker][checker] covers NX-OS in ACI mode for advisories first published from July 2019. Add **`aci`**, distinct from `nxos`, to the PSIRT client. Only check a confirmed exact release; earlier coverage and unrecognized builds are gaps. |
| `aci-apic` | Controller. No APIC OS type in the [version operation][os]. Import Cisco product advisories as candidates; confirmed affected versions require reviewed ranges or manual import. Never use a switch result for APIC. |

Reuse `netcontrol/integrations/software/psirt.py`, separately scheduled
with a registered Cisco PSIRT openVuln service application. The GETs below
use `https://apix.cisco.com/security/advisories/v2`, HTTPS bearer
`read:advisories`, and no APIC rights. These are all proposed non-APIC
runtime calls.

| Cisco operation | Input and projection |
|---|---|
| [POST `https://id.cisco.com/oauth2/default/v1/token`][oauth] | Registered client credentials, form `client_id, client_secret, grant_type=client_credentials`; hold `access_token` in memory until before `expires_in`. |
| [GET `/OS_version/OS_data`][versions] | `OSType=aci`; read `nos_type, nos_version` for the supported release list. No paging parameters in this operation. |
| [GET `/OSType/aci`][os] | `version` per distinct catalogued switch release, no platform alias. Handle `errorCode` separately from successful matches, including HTTP 200 errors. |
| [GET `/product`][product] | `product=Cisco Application Policy Infrastructure Controller` using [Cisco's wildcard search][search] and [published product names][names]. Require exact product `Cisco Application Policy Infrastructure Controller (APIC)` on review, exclude similarly named products. |

For the last two, request `productNames=true, summaryDetails=true`.
Read the [advisories envelope][oauth] and the linked operation fields
`advisoryId, advisoryTitle, bugIDs, cves, cvssBaseScore, sir, firstPublished,
lastUpdated, productNames, publicationUrl, summary`. Use [Cisco paging and
limits][limits]: `pageIndex` from 1, `pageSize=100`, reconcile `paging.count`
and `paging.next`; reconstruct pages on the fixed origin. Mark a repeated,
truncated, unprovable or capped result partial (product `pageIndex` maximum
100). Share 5 calls/s, 30/min and 5,000/day across the application. Back
off on 429 and resume within quota. Extend existing helpers to expose
completeness. Key evidence by advisory, OS and exact release. No clearing
on failed sync, unsupported version, ambiguous empty result or a hit for
another OS. Product-only hits are not confirmed CVEs on a device.
**Lab:** token entitlement, response envelopes, ACI build spelling, empty
versus unsupported replies and known affected/unaffected pairs. No verified
automatic fixed-release, field-notice or end-of-life mapping here.

## Delivery steps and exit evidence

1. **Qualify the contract.** On the named pair, compare every linked class,
   right, enum and parent with the installed MIM and operator inventory.
   Exercise full and restricted readers, session rotation and controller
   failover. Record sanitized capability results and resolve the Lab items
   above or leave explicit gaps. Use invented fixtures only.
2. **Build the source and collector behind a gate.** Add the provider
   package, client, source validation, collector, normalizer and `sample.py`.
   Cover throttling, count drift, oversize partitions, optional denial,
   cancellation, credential changes, stale writers and restart from samples
   without network or SDK. Measure requests, memory, duration and freshness
   on a large fabric before setting production defaults.
3. **Deliver the graph and lookup.** Wire Sources, topology, inventory
   links and scoped endpoint search. Demonstrate duplicate tenant names,
   shared contracts, overlapping addresses, moves, protected paths and
   incomplete external joins. A second user without scope must see no
   corresponding IDs, data or totals.
4. **Deliver monitoring.** Exercise every mapping and exclusion with
   sample snapshots, including observer disagreement, old fault clears,
   disabled ports and a failed collection during an outage. Demonstrate
   a 365-day window after pruning, SLA delivery and recovery with and
   without a host, no false recovery, and bounded fault deduplication.
5. **Deliver software parity and publish together.** Demonstrate separate
   APIC and ACI-switch histories, `aci` release checks, shared advisory IDs,
   an unrecognized build and a partial sync. Ship the extractor, classifier,
   advisory source or named gaps, offline sample-based coverage, per-vendor
   guide, Help registration, changelog and [coverage matrix][coverage] in
   the same vendor change. Advertise only qualified capabilities. This
   design alone adds no supported vendor or coverage row.

[release]: https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/release-notes/cisco-apic-release-notes-612.html
[mim]: https://developer.cisco.com/docs/apic-mim-ref/?version=6.1%28x%29
[rest]: https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/all/apic-rest-api-configuration-guide/cisco-apic-rest-api-configuration-guide-42x-and-later/m_using_the_rest_api.html
[management]: https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/aci-fundamentals/cisco-aci-fundamentals-61x/management-tools-61x.html
[monitoring]: https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/aci-fundamentals/cisco-aci-fundamentals-61x/monitoring-61x.html
[rbac]: https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/security-configuration/cisco-apic-security-configuration-guide-61x/access-authentication-and-accounting-61x.html
[matrix]: https://www.cisco.com/c/dam/en/us/td/docs/Website/datacenter/apicroles/roles.html
[throttle]: https://www.cisco.com/c/en/us/td/docs/switches/datacenter/aci/apic/sw/kb/cisco-aci-support-for-nginx-rate-limit.html
[slow]: https://www.cisco.com/c/en/us/support/docs/cloud-systems-management/application-policy-infrastructure-controller-apic/217879-troubleshoot-a-slow-apic-gui.html
[user]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/aaa/User.json
[pod]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fabric/Pod.json
[node]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fabric/Node.json
[system]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/top/System.json
[cluster]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/infra/Cont.json
[member]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/infra/WiNode.json
[controller-fw]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/firmware/CtrlrRunning.json
[switch-fw]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/firmware/Running.json
[link]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fabric/Link.json
[path]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fabric/PathEp.json
[physical]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l1/PhysIf.json
[ethernet]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/ethpm/PhysIf.json
[tunnel]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/tunnel/If.json
[bgp]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/bgp/PeerEntry.json
[ospf]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/ospf/AdjEp.json
[total]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fabric/HealthTotal.json
[health]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/health/Inst.json
[fault]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fault/Inst.json
[tenant]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/Tenant.json
[app]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/Ap.json
[ctx]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/Ctx.json
[bd]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/BD.json
[bd-ctx]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsCtx.json
[subnet]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/Subnet.json
[epg]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/AEPg.json
[epg-bd]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsBd.json
[binding]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsPathAtt.json
[contract]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/vz/BrCP.json
[provider]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsProv.json
[consumer]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsCons.json
[subject]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/vz/Subj.json
[attachment]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/vz/RsSubjFiltAtt.json
[filter]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/vz/Filter.json
[entry]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/vz/Entry.json
[endpoint]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/CEp.json
[ip]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/Ip.json
[learned]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/fv/RsCEpToPathEp.json
[l3]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/Out.json
[l3epg]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/InstP.json
[l3ctx]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/RsEctx.json
[l3sub]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/Subnet.json
[l3node]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/LNodeP.json
[l3if]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/LIfP.json
[l3router]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/RsNodeL3OutAtt.json
[l3path]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l3ext/RsPathL3OutAtt.json
[l2]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/Out.json
[l2epg]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/InstP.json
[l2bd]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/RsEBd.json
[l2node]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/LNodeP.json
[l2if]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/LIfP.json
[l2path]: https://pubhub.devnetcloud.com/media/model-doc-611/docs/doc/jsonmeta/l2ext/RsPathL2OutAtt.json
[oauth]: https://developer.cisco.com/docs/psirt/authentication/
[checker]: https://developer.cisco.com/docs/psirt/obtain-advisory-by-software/
[versions]: https://developer.cisco.com/docs/psirt/os_versionos_data/
[os]: https://developer.cisco.com/docs/psirt/ostypeostype/
[product]: https://developer.cisco.com/docs/psirt/product/
[search]: https://developer.cisco.com/docs/psirt/obtain-advisory-by-product/
[names]: https://sec.cloudapps.cisco.com/security/center/productBoxData.x?prodType=CISCO
[limits]: https://developer.cisco.com/docs/psirt/browsing-sorting-filterting-and-rate-limits/
[coverage]: ../../vendor-monitoring-coverage.md
