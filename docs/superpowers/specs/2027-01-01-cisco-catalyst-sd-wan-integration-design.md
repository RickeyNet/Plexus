# Cisco Catalyst SD-WAN integration

Design, 1 January 2027. **Proposed, not implemented or verified on a fabric.**
Add one Cisco Catalyst SD-WAN Manager (vManage) as a read-only source.
An operator can start at a site with partial WAN connectivity, find the
affected edge, transport and direction of a tunnel, inspect loss and alarms,
then check a route and the active centralized policy. Keep three questions
separate: can Manager reach the router, can the site reach its peers, and
does a particular path meet its SLA?

## Contract and support boundary

Target **Manager 20.18.1 in single-tenant mode**, using the
[20.18 API reference][api] and its [authentication guide][auth]. This is
the first qualification target, not a claim that any build has passed.
Qualify additional 20.18 maintenance builds individually; block other trains,
unrecognized builds and multi-tenant/provider views until their contracts
are reviewed. Read `data.platformVersion` and `data.tenancyMode` at sign-in
([M1][server]). Check the full build against the qualified list, not a string prefix.
The [change log][changes] is the starting point for each new train.

Target Manager-reported vManage, vSmart and vBond roles, IOS XE WAN edges
(cEdge) and vEdge routers. The [management examples][examples] show **both**
edge families as `vedge`. Their example image numbers are not a compatibility
matrix. **Lab:** record Manager build × role × model × running image ×
successful reads, including clustered Manager, mixed edges, an unreachable
router and restricted VPN visibility. Publish support only for those
combinations. An unknown edge image can still be inventoried; show unavailable
capabilities explicitly.

Below, linked operations are Cisco's published requests, role annotations,
schemas and examples. A field shown only in an example is a candidate, not
a required field on every device. **Lab** means a release gate that needs a
real system. Keys, schedules, budgets, joins, state precedence and alert
rules are Plexus decisions. No direct access to routers, configuration
changes, policy activation, alarm acknowledgement or certificate management.

## Sign-in and access

Use a dedicated local account with a custom group. In [User and Group][groups],
tasks have separate read and write settings and a user can belong to multiple
groups. Review effective memberships, enable only the needed reads below and
restrict the visible fabric. Never require an administrator, the write
variants of a task, or an interactive browser session. SSO-only deployments
are outside this design. [Authentication][auth] also documents JWT from
20.18.1; use the supported session flow throughout, with no automatic switch.

Accept one HTTPS origin. Reuse `http_common.validate_https_host`,
`guard_api_host` and the custom CA support; verify host and chain, reject
redirects, never fetch a URL from a response. Encrypt the password with the
existing source secret mechanism. Mask saved secrets and keep credentials,
cookies, tokens, query strings, scroll IDs and raw responses out of snapshots,
errors and logs. Keep a separate in-memory cookie jar per source and run.

| Step and Cisco source | Request, input and result | Right |
|---|---|---|
| S1 [Session-based authentication][auth] | `POST /j_security_check`, `application/x-www-form-urlencoded`, `j_username`, `j_password`. Require success, empty body and a new `JSESSIONID` cookie. HTML is failure even on HTTP 200. | Account allowed to sign in. |
| S2 [Authentication][auth], [Get CSRF Token][token] | `GET /dataservice/client/token` with that cookie. Use the nonempty token text described in the guide. The operation also describes a JSON `token` and optional `json` switch; **lab** verify the default, reject unexpected bodies. Send `Cookie: JSESSIONID=…` and `X-XSRF-TOKEN` together thereafter. | Own authenticated session; no feature role listed. |
| S3 [Logout][auth] | In `finally`, `POST /logout` with the session, even on cancellation (best effort if S2 failed). Discard local session material regardless of response. **Lab:** verify successful invalidation and response through the cluster proxy. | Own session only. |

Share the session across sequential requests. Cisco gives 30 minutes idle
and 24 hours total by default. [Authentication][auth] says 100 concurrent
sessions with least-recently-used eviction; [limits][limits] says 250.
Budget one active session per source, never size a pool to either figure.
On [401][errors] or a login page during a read, replace the session once,
recheck M1 and restart the interrupted dataset from its first page. A second
failure or failed login stops the run and backs off. A 403 identifies a
refused capability, not an expired password. Never retry with higher rights.

## Manager read allow-list

Every row is **GET under `/dataservice`**. Braces indicate substitutions,
never arbitrary paths. The right column transcribes `x-roles-required` where
present. **Unlisted** means Cisco did not annotate that operation; the read
after it is a proposed starting point from [the task list][groups], not a
documented minimum. Comma lists do not establish AND versus OR. **Lab:**
check each row with only the proposed reads, remove one at a time, compare
returned scope with a known inventory, and record denials, silently filtered
200s and the minimum working group. If write or a special role proves
necessary, leave that capability unsupported.

| ID and Cisco operation | Request and fields consumed | Rights |
|---|---|---|
| M1 [Server information][server] | `/client/server` → `data.platformVersion`, `data.tenancyMode`, `data.tenantId`. Discard everything else, including session material. | Unlisted; signed-in session. |
| M2 [Device details][details], [Inventory][inventory] | `/system/device/controllers` and `/system/device/vedges`, one request each. Rows: `uuid`, `deviceType`, `deviceModel`, `platformFamily`, `host-name`, `system-ip`, `site-id`, `version`, `lastupdated`, `reachability`. | `default,dca,Device Inventory > Edge-read,Device Inventory > Controller-read`; try Controller-read for controllers and Edge-read for edges, neither special role. |
| M3 [List all devices][devices], [Inventory][inventory], [List Devices][examples] | `/device` → `uuid`, `device-type`, `personality`, `device-model`, `host-name`, `system-ip`, `site-id`, `version`, `lastupdated`, `reachability`, `status`. | Unlisted; Device Monitoring read. |
| M4 [BFD site detail][sites], [site summary example][site-summary] | `/device/bfd/sites/detail?state={bucket}` once each for `siteup`, `sitepartial`, `sitedown`. `data[]`: `site-id`, `uuid`, `system-ip`, `lastupdated`. The request bucket supplies the state. | `RBAC VPN-read,RBAC VPN-write`; try RBAC VPN read for the intended VPNs only. |
| M5 [TLOC status][tloc] | `/device/tloc` without filters. Array example: `system-ip`, `color`, `bfdSessionsUp`, `bfdSessionsDown`, `controlConnectionsUp`, `controlConnectionsDown`. | Unlisted; Device Monitoring read. |
| M6 [Bulk state][bulk], [operation][state] | `/data/device/state/BFDSessions?count={n}` then `startId` and `count`. `data[]`: `vdevice-dataKey`, `vdevice-name`, `system-ip`, `local-color`, `color`, `proto`, `state`, `lastupdated`. Use the BFD example, not the generic operation's interface schema. | Unlisted; Device Monitoring read. **Lab:** confirm bulk scope and cEdge coverage; Cisco's guide describes vEdge. |
| M7 [Application-aware routing, raw pages][quality] | `/statistics/approute/page` with `query`, `count`, then `scrollId`, `count`. Search result `data[]`: `id`, `entry_time`, `local_system_ip`, `remote_system_ip`, `local_color`, `remote_color`, `proto`, `app_probe_class`, `latency`, `jitter`, `loss_percentage`. | Unlisted; Device Monitoring read. |
| M8 [Centralized policy list][policies] | `/template/policy/vsmart` → `data[]`: `policyId`, `policyName`, `policyType`, `policyVersion`, `isPolicyActivated`, `lastUpdatedOn`, `policyDefinition.assembly[]` with `definitionId`, `type`, optional `entries[]` containing `direction`, `siteLists[]`, `vpnLists[]`. | Unlisted; Policy Configuration read. No deploy task. |
| M9 [Alarm pages][alarms] | `/alarms/page` with `query`, `count`, then `scrollId`, `count`. Alarm fields below. | `Alarms-read`. |
| M10 [Alarm details][alarm] | `/alarms/uuid/{alarm_uuid}` with one validated UUID from an open M9 record in this source. Same alarm projection; require the requested identity. | `Alarms-read`. |
| M11 [Routing table][routes], [device ID][examples] | `/device/ip/routetable?deviceId={system-ip}` on demand. `data[]`: `vdevice-name`, `vpn-id`, `address-family`, `prefix`, `protocol`, `rstatus`, `nexthop-type`, `nexthop-addr`, `nexthop-ifname`, `ip`, `color`, `encap`, `lastupdated`. | `Routing-read,Routing-write,System-read,System-write`; try Routing and System read. |
| M12 [Synced WAN interfaces][wan] | `/device/control/synced/waninterface?deviceId={system-ip}` on demand. `data[]`: `vdevice-name`, `interface`, `color`, `admin-state`, `operation-state`, `lastupdated`. | `System-read,System-write,Security-read,Security-write`; try System and Security read. |
| M13 [Control links][control], [state filters][control-status] | `/device/control/links?state={up or down}` on demand, both reads. `data[]`: `linkKey`, `asystem-ip`, `bsystem-ip`, `color1`, `color2`, `state`, `lastupdated`. | `Device Monitoring-read`. |

**Envelope rules.** M2 and M3 show arrays in [Inventory][inventory] and
`data[]` in [Device details][details] or [management examples][examples].
Accept these two documented forms. M5's schema shows a row while its example
shows an array. For M8, M12 and M13 use the `data[]` example or documented
array. Require the documented container for other reads. An error object,
missing array, invalid identity, conflicting duplicate or unexpected shape
is incomplete, never a successful empty list. **Lab:** freeze actual envelopes,
timestamp units and any server truncation by release.

**Access check.** Run S1–S3 around M1–M3 and a bounded first read of each
enabled scheduled capability. M1–M3 are required; refuse to replace working
settings on failure. Report optional reads as verified, refused, empty
(scope unproven), partial or not tried. Test M10 only with a known alarm;
diagnostics only on explicit request. No access check publishes a snapshot.
Pin the source to the approved origin, tenancy and a confirmed set of Manager
UUIDs from M2/M3. `tenantId` alone can be `default`. A disjoint Manager set,
changed tenant or unverified replacement needs a new binding, not automatic
reuse of history. Recheck on every run. **Lab:** verify stable cluster identity
and membership on failover before enabling this guard in production.

## Paging, limits and large fabrics

* **M6:** [Bulk API][bulk] allows `count` 1–10,000. Start with 1,000.
  While `pageInfo.moreEntries` is true pass the opaque `pageInfo.endId`
  as the next `startId`, URL-encoded, with the same count. Stop only on
  explicit false. Use `pageInfo.count` as a consistency check, not a cursor.
  The prose says reuse `endId`; a later example increments the suffix and
  one diagram says `endID`. Do not do cursor arithmetic. **Lab:** verify
  boundaries against known session keys over at least three pages, including
  a device that straddles pages and a full final page.
* **M7 and M9:** JSON-encode the `query` parameter once, then URL-encode.
  For M7 use `{"query":{"condition":"AND","rules":[{"field":"entry_time","type":"date","operator":"last_n_hours","value":["1"]}]}}`
  ([query format][query], [M7 example][quality], [hour option][hours]).
  For M9 use its [between-dates example][alarms]: same structure, operator
  `between`, two `YYYY-MM-DDTHH:mm:ss UTC` strings in `value` and top-level
  `size` 10000. Start both at `count=1000` (Plexus choice). On
  `pageInfo.hasMoreData` true send the returned `pageInfo.scrollId` plus
  count, without a new query. Stop on false; reconcile `pageInfo.count`
  and `pageInfo.totalCount` when supplied. Both **examples** include cursor
  metadata missing from their abbreviated schemas. [Pagination][limits]
  describes this protocol. The [ten-minute expiry][bulk] is for the distinct
  statistics bulk API; do not assume that TTL or its count limits here.
  **Lab:** establish TTL, allowed counts, `size` versus total cap, alarm
  date boundaries, ordering and cursor reuse. Split capped alarm windows
  and replay with overlap; report an irreducibly dense window as a gap.
* **Other calls:** single response. No offset, limit or continuation is
  specified for these operations. Do not transfer pagination from another
  endpoint. [Cisco][limits] says separate calls need not be consistent and
  the device controls device paging. Compare inventories, site membership
  and totals; an unexplained drop needs confirmation, never deletion.
* Repeated state cursor, missing required cursor, empty continuation with
  more promised, or a scroll page with no new rows stops that dataset as
  partial. A scroll ID may stay constant if rows advance. Deduplicate
  identical records. On ambiguous timeout after a scroll read, restart
  the window rather than potentially skipping a page. One restart within
  budget; no cursor survives session change, cancellation or process death.

[Cisco limits][limits]: from 20.6, 48 bulk requests/minute, 100 other
requests/second, at most two concurrent statistics bulk requests under
`/dataservice/data/device/statistics/`. Use a shared per-Manager budget
across sources, diagnostics, retries and feeds: serialize bulk and all
scroll pages at one every two seconds, other requests at most five/second
with two in flight. Use `RequestPacer` under a lock plus a shared lease
across processes. Count requests before dispatch. On [429][errors] pause
the shared budget, respect any longer server delay, use `retry_delay` with
jitter for transient 500/503 or connection errors, two retries at most
within the deadline. No tight login retry. A 400 is a contract error;
404 means unavailable or missing, never recovered.

**Proposed defaults:** schedule M1–M6 every ten minutes, M7 every 30 minutes
with one hour of overlap coverage, M8 hourly, M9 every five minutes, M10
round-robin for still-open alarms outside the window. Reserve at least
half the bulk budget for current state. Stagger starts, prioritize state,
and fold due work into the same session. Bound each dataset to 100 pages,
16 MiB decompressed per response and four minutes, whichever comes first.
Stream pages to bounded staging by run and entity; store only normalized
rows, show counts and last complete times per section, and group the map by
site before expanding tunnels. M11–M13 are explicit troubleshooting reads,
never scheduled fan-out ([Cisco CPU guidance][limits]); cache for one
minute within the same source, scope and revision.

For example, 5,000 edges with 12 directed BFD sessions each would take
60 pages at 1,000 **rows** per page, about 120 seconds of exclusive pacing
before network time. Full mesh could exceed the budget by orders of
magnitude. **Lab:** determine rows versus devices per page, actual payload
sizes, p95 duration, cache lag and completeness at target scale. If a pass
cannot fit, surface lag and explicit uncovered sections; increase page size
within verified limits or adjust cadence and budgets before claiming support.
Do not sample away failed paths or report partial uptime as complete.

## Identity, state and evidence

Scope every key by provider `cisco_sdwan` and immutable Plexus source ID.
Join M2 and M3 by opaque `uuid`, never host name, display label or serial.
Use a unique current `system-ip` → UUID index within the source for joins.
Quarantine collisions and unresolved peers; never join across sources or
inherit history when an IP is reused. M2 supplies membership even when M3
omits a disconnected device. M3 is the preferred live observation. Where
only M2 reports reachability, require verified freshness and semantics.
Keep both readings and their times on disagreement.

Normalize case and surrounding whitespace only for recognized vocabulary.
All unrecognized, absent, stale, conflicting or malformed observations give
**unknown** with a reason, never an inferred outage. Keep the raw evidence
alongside the normalized state. Apply the following rules in order within
each row.

| Entity and identity | Plexus translation |
|---|---|
| Controller or edge **device** (M2–M3, UUID) | [Role keys][roles]: `vmanage` Manager, `vsmart` Controller, `vbond` Validator, `vedge` WAN edge. [Reachability keys][reach]: `unreachable` → down, `auth-failed` → unknown with access warning. For `reachable`, [status][status] `warning` or `error` → degraded, `normal` → up, `new` → unknown. A reachability-only M2 observation can show up once qualified. This measures Manager reachability, not packet delivery. |
| **Site** (M4, `site-id` from edge membership) | [Full, partial, no WAN connectivity][site-summary] → `siteup` up, `sitepartial` degraded, `sitedown` down. Group multiple routers once. Require all three reads and unambiguous membership in exactly one bucket. No bucket, mixed buckets, scope mismatch or controller-only site → unknown. Never average device health into a missing site result. |
| Transport **uplink** (M5, local UUID + `color`) | A logical transport location (TLOC), not a physical circuit. Apply the count rules below. **Lab:** confirm count semantics (the schema even shows text for `controlConnectionsDown`), expected idle transports, same-color collisions and disabled links; ambiguous/standby-only evidence → unknown. |
| Directed **tunnel** (M6, local UUID + `local-color` + peer UUID + `color` + `proto`) | BFD `state` `up` → up, `down` → down, otherwise unknown. No invented intermediate BFD state; quality breaches are separate SLA alerts. [Bulk example][bulk] shows up, [BFD history][history] and [BFD status][bfd-status] document down; [session filters][bfd] distinguish source and remote colors. **Lab:** verify down rows are retained in bulk, `vdevice-name` is local, `system-ip` remote, and colors with asymmetric paths. Keep `vdevice-dataKey` for page deduplication, never parse it. Absence, even of the reverse direction, is not down. |
| **Control link** (M13, source + `linkKey`) | Require matching [filter][control-status] and row `state`: `up` → up, `down` → down. Conflicting results → unknown. Show both endpoints and colors; **lab** verify ordering and key stability. Point-in-time diagnostic only; continuous control adjacency history is a gap. |
| **WAN interface** (M12, edge UUID + `interface` + `color`) | `admin-state=up` and `operation-state=up` → up per [example][wan]. Other combinations → unknown until Cisco documents the remaining values and the lab distinguishes shutdown from failure. Diagnostic only; no overwrite of M5. Physical interface SLA is a gap. |
| **Routes, policy, alarms** (M8–M11) | Context, not availability entities. No up/down conversion: route flags are not reachability, inactive policy is not a fault, and an alarm is not a second probe. Unread state is unknown. |

For M5 treat each BFD or control up/down pair as follows:

1. Require two nonnegative integers when either count is present. A missing
   half or placeholder makes the result unknown. A wholly absent pair or
   0/0 supplies no evidence.
2. BFD sessions all down → down even with control up. Any live BFD with
   any failed BFD or control session → degraded; otherwise live BFD → up.
3. Without BFD evidence, label the result **control only**. All control
   sessions up → up, mixed → degraded, all down → down, no evidence →
   unknown. **Lab:** check whether control-only failures can be intentional
   before enabling those alerts.

### Tunnel measurements

Join M7 to exactly one M6 direction on the two system IPs, respective
colors and protocol, never by site or symmetric endpoint pair. Require
one qualified probe class; don't average different classes together.
Deduplicate by source and `id`, order by `entry_time`, and reject ambiguous
same-bucket samples. **Lab:** verify epoch units, bucket boundaries,
collection lag, latency and jitter units, loss scale and no-probe sentinels
against Manager. The [raw example][quality] alone does not establish them.
Until confirmed, report measurements unavailable. After qualification use
finite nonnegative milliseconds for `latency_ms` and `jitter_ms`, and
`loss_percentage` as `loss_pct` only for confirmed 0–100 percent. Keep a
real zero; omit invalid values. Never convert missing telemetry to zero
or copy a tunnel's measurements onto a whole site or transport.

Use `link_metrics.make_sample` and `metric_samples` on the tunnel.
Commit only complete windows with their watermark. Detect late rows that
fall behind the stored watermark; reconcile affected buckets idempotently
or disclose the gap. No verified per-controller, edge, site or TLOC
latency/jitter/loss source in these calls. No traffic-rate claim.

### Routes and policy

For M11 take the system IP from an authorized edge, not a user-supplied
target. Keep each VPN and family separate, with all equal-prefix next hops.
Display `rstatus` verbatim. Direct hops may have an address or interface;
an indirect OMP row may instead carry `ip`, `color`, `encap`. Show those
as reported, not proof that a tunnel forwards a packet. No path prediction
from a truncated table. M8 keys by `policyId`, preserves assembly order
and reference IDs and shows `isPolicyActivated` true/false as active/inactive.
Unresolved list IDs stay references, not literal site or VPN IDs. Classic
centralized policy only; localized policy, policy groups, resolved match
sets and proof of enforcement are gaps.

### Alarms

[M9][alarms] and [M10][alarm] `data[]`: `uuid`, `entry_time`, `update_time`
(examples), `active`, `acknowledged`, `suppressed`, `cleared_time`,
`severity`, `rulename`, `message`, `devices[].system-ip`, `site_id`.
Accept only explicit booleans or the examples' exact boolean strings.
The M9 example encodes `devices` as a JSON string where the schema and M10
show an array. Decode at most once and require the same array shape; an
invalid association stays unscoped. Treat an empty site as absent.
Map `Critical` to critical, `Major`,
`Medium` and `Minor` to warning, other values to informational with raw
severity. Suppression inhibits notification; acknowledgement is metadata,
not recovery. Do not export unfiltered alarm text to narrower scopes.

Use an event feed via `vendor_alerts.FeedProvider`, keyed by source and
alarm UUID. `active=true` opens/updates; explicit newer `active=false`
resolves, with a valid clear time when present. Indeterminate flags,
contradictory timestamps, a missing page or a 404 leave existing alerts
alone. Do not declare a time window a complete current-state scope. Start
with 24 hours, then read from the last fully stored window minus five
minutes. Advance the durable cursor only after all pages are stored.
Recheck up to 25 older open alarms per cycle using M10; expose backlog
age. **Gap:** active alarms older than initial lookback can be missed;
allow bounded historical catch-up within verified retention. **Lab:**
confirm clear events update the same UUID and compare the active list.
Associate only an unambiguous device or site, otherwise keep at source
scope. Never let one site's mute or recovery close another's incident.

## Persistence, failure and parity

* **Availability:** follow `netcontrol/routes/meraki_topology.py` from
  `_store_snapshot` through `_availability_changed` to
  `topology_availability.record_snapshot_states` for every stored snapshot.
  Extend `integrations/availability.py` and `entity_dependencies.py` for
  site providers, stable directed edge identities and raw evidence. Use
  node/site `online`, `offline`, `alerting`, `unknown` and edge `reachable`,
  `unreachable`, `degraded`, `unknown` for up, down, degraded, unknown.
  Map `uplink` and `vpn` to tracked uplinks and tunnels. No second host
  poll for source-only imports. No cloud connections in this scope.
* **Outages and SLA:** `routes/db/topology_availability.py` persists
  current state, transitions and outage history. Baseline without a new
  outage notification; unknown neither clears nor raises one. Clip state
  intervals to the requested window, retaining the preceding transition.
  Uptime is 100 × (up + degraded seconds) / (up + degraded + down seconds);
  show unknown duration and no percentage with zero known time. Keep
  transition coverage and daily metric rollups beyond raw retention for
  at least 365 days; flag shorter retention or insufficient history.
  Register the provider in `_TOPOLOGY_PROVIDER_RE`, `PROVIDER_LABELS`
  and target selectors. Use scheduled `evaluate_topology_sla_targets`
  for uptime and available latency, jitter and packet-loss means, through
  `monitoring_alerts`, mutes, recovery and notification channels. Prove the
  year window after pruning. No scheduled SLA for diagnostic-only reads.
* **Partial reads:** stage by source revision and run. Failed required
  inventory keeps the last complete snapshot and reports stale. With
  optional failure retain clearly dated detail, emit unknown for affected
  live state, omit failed measurements and preserve versions and history.
  Override `clean_entity_types` for this provider: absence in live results
  never proves deletion. Require explicit confirmed removal before retiring
  history or mutes. Add a freshness deadline (initially twice the expected
  interval, subject to measured lag) and server-side stale transition even
  on total collection failure; otherwise old up time would accrue forever.
  This requires work beyond the existing successful-snapshot callback.
* **Restart and concurrency:** one leased writer per source; coalesce
  scheduled/manual refresh, let viewers read the last completed generation.
  Recheck revision and lease before publish. Cancel or expire abandoned
  work; discard staging and restart incomplete pages. Persist pending
  post-store work and replay in order by snapshot reference without duplicate
  transitions, samples or notices. Do not assume storage and callbacks
  are atomic. Failed credential edits keep the old binding. Successful
  rotation invalidates sessions; narrower access immediately hides stale
  data. Old snapshots without a section have unknown coverage.
* **Authorization:** gate settings, refresh and diagnostics separately.
  Check source and parent device scope server-side before reading caches,
  joining peers, queuing work or returning results. Restrict fabric-wide
  policies and unscoped alarms to full-source readers. Hidden objects give
  the unknown-ID 404; writes require Modify and the appropriate credential
  owner check. Never expose hidden endpoints via labels, totals or exports.

## Software and Cisco advisories

Use M3 `version`, falling back to M2 `version` for the same UUID, with
provenance and freshness. Keep the raw build in a `Version` detail row.
Extend `integrations/software/versions.py` (`PLATFORMS`,
`_VERSIONED_PROVIDERS`, `snapshot_platform`, `snapshot_devices` and the
manager allow-list if needed). Use stable UUID node identity for
`snapshot_device_key`. Feed scheduled and post-collection software refresh,
version history and `software_alerts` with delivery through the existing
channels. Never substitute Manager's version for a controller or edge.

| OS classification (proposed keys except `ios-xe`) | Scheduled source and gap |
|---|---|
| `vmanage` → `sdwan-manager`; `vsmart` → `sdwan-controller`; `vbond` → `sdwan-validator` | Product notices for Cisco Catalyst SD-WAN Manager, Cisco Catalyst SD-WAN Controller and the broader Cisco Catalyst SD-WAN family, respectively. Validator has no distinct verified product mapping. Family hits require review. |
| Confirmed IOS XE cEdge → `ios-xe` | Existing Cisco PSIRT `iosxe` version check plus Cisco IOS XE Catalyst SD-WAN product notices. **Lab:** validate Manager build suffixes against accepted version strings; never truncate to manufacture a match. |
| Confirmed vEdge → `sdwan-vedge` | Cisco SD-WAN vEdge Cloud or Cisco SD-WAN vEdge Router product notices. No verified version query. |
| Unknown model or disputed OS | Retain raw version and history as unclassified; add an explicit tracker fallback rather than silently skipping the node. No automatic version match. |

Use a reviewed model/family mapping from [M2][details] and [Cisco's mixed
edge example][examples], e.g. `vedge-C8000V` versus `vedge-cloud`. Neither
the `vedge` role nor a version prefix identifies the OS. Confirm each
mapping in the lab. [Software Checker][os-guide] does not list dedicated
SD-WAN OS queries. Product names above come from Cisco's [product list][names]
linked by its [product guide][product-guide]; that list is design evidence,
not a runtime dependency.

Reuse the separate `integrations/software/psirt.py` client and scheduled
sync. **No Manager credentials or device identifiers go to PSIRT.**

| Cisco call | Right and projection |
|---|---|
| [POST `https://id.cisco.com/oauth2/default/v1/token`][oauth] | Separately registered Cisco PSIRT openVuln application. Form `client_id`, `client_secret`, `grant_type=client_credentials`; cache `access_token` in memory until before `expires_in`. |
| [GET `/OSType/iosxe`][os] | Application bearer token, version lookup read; `version` for each distinct qualified IOS XE release. |
| [GET `/product`][product] | Same bearer token, product lookup read; `product` from the reviewed list above. Wildcard search, not a version verdict. |

Both GETs use `https://apix.cisco.com/security/advisories/v2`.
Read the [advisories envelope][oauth] and the two operation schemas:
`advisoryId`, `advisoryTitle`, `sir`, `cvssBaseScore`, `cves`, `bugIDs`,
`firstPublished`, `lastUpdated`, `publicationUrl`, `summary`, `productNames`.
Do not depend on undocumented fixed-version data. Follow [PSIRT paging
and limits][ps-limits]: `pageIndex` from 1, `pageSize` 100, reconcile
`paging.count` and `paging.next` by rebuilding requests on the fixed host.
Stop on completion; flag repeated, capped or unprovable results as partial.
Extend the current bounded product and single-request version helpers to
surface completeness. Share at most 5 calls/second, 30/minute and 5,000/day
per application; back off on 429. **Lab:** verify entitlement, names,
page behavior, release recognition and no-result versus unsupported replies.

Deduplicate notices by advisory ID but retain evidence by queried platform
and build. Product-only hits are unconfirmed; no automatic affected-version
notification without a confirmed match. A shared advisory with no platform,
missing entitlement or partial sync must never mark a platform checked.
Manual/imported affected ranges can fill gaps. No verified automatic
fixed-build, field-notice or end-of-support mapping for these new platforms.

## Delivery order and evidence required

1. **Qualify the contract.** Complete the lab checks above, including
   denied reads, page boundaries, asymmetric colors, stale/down devices,
   intentional shutdown, differing tenant scope and clock skew. Record
   conclusions, not live responses. Leave unsupported sections visibly off.
2. **Source and client.** Build the guarded session, read allow-list,
   pacing, access check, source form and encrypted binding. Use invented
   `sample.py` data, mocked HTTP, documentation addresses and no SDK or
   network. Cover HTML success, expiry, refusal, scope changes and rotation.
3. **Topology and availability.** Wire collector, normalizer, sample,
   provider registry, inventory import and scheduled snapshots. Cover
   identity reuse, all state rows, multi-page loss, conflicting buckets,
   restart before/after storage, stale expiry, concurrent users and mutes.
4. **Measurements and SLA.** Qualify units, deduplicate overlapping windows,
   exercise retention and a 365-day target, breach, recovery and delivery
   without an open browser. Measure large-fabric memory and refresh budgets.
5. **Context and alarms.** Add scoped diagnostic reads, policy details
   and the alarm feed. Cover equal-cost routes, inactive policy, old open
   alarms, interrupted cursors, repeated clears and a second user's 404.
6. **Software and release gate.** Cover mixed OS classification, version
   changes, ambiguous builds, product-only hits, partial sync and confirmed
   alerts. In **every implementation slice** ship the relevant state
   extractor, classifier, advisory source or explicit gap, offline sample
   tests, per-vendor guide and Help entry, changelog and an accurate row in
   [vendor monitoring coverage](../../vendor-monitoring-coverage.md).
   Claim only delivered and qualified capabilities. This proposal adds none.

[api]: https://developer.cisco.com/docs/sdwan/20-18/
[changes]: https://developer.cisco.com/docs/sdwan/20-18/api-changelog/
[auth]: https://developer.cisco.com/docs/sdwan/20-18/authentication/
[groups]: https://developer.cisco.com/docs/sdwan/20-18/user-and-group/
[token]: https://developer.cisco.com/docs/sdwan/20-18/get-csrf-token/
[server]: https://developer.cisco.com/docs/sdwan/20-18/get-vmanage-server-information/
[limits]: https://developer.cisco.com/docs/sdwan/20-18/browsing-returned-results-sorting-results-filtering-results-and-rate-limits/
[errors]: https://developer.cisco.com/docs/sdwan/20-18/errors-and-troubleshooting/
[details]: https://developer.cisco.com/docs/sdwan/20-18/get-devices-details/
[devices]: https://developer.cisco.com/docs/sdwan/20-18/list-all-devices/
[inventory]: https://developer.cisco.com/docs/sdwan/20-18/device-inventory/
[examples]: https://developer.cisco.com/docs/sdwan/20-18/basic-management-examples/
[roles]: https://developer.cisco.com/docs/sdwan/20-18/list-all-monitor-details-devices/
[reach]: https://developer.cisco.com/docs/sdwan/20-18/list-unreachable-devices/
[status]: https://developer.cisco.com/docs/sdwan/20-18/get-all-device-status/
[sites]: https://developer.cisco.com/docs/sdwan/20-18/get-bfd-site-state-detail/
[site-summary]: https://developer.cisco.com/docs/sdwan/20-18/get-bfd-sites-summary/
[tloc]: https://developer.cisco.com/docs/sdwan/20-18/get-device-tloc-status/
[bulk]: https://developer.cisco.com/docs/sdwan/20-18/bulk-api/
[state]: https://developer.cisco.com/docs/sdwan/20-18/generate-device-state-data/
[history]: https://developer.cisco.com/docs/sdwan/20-18/create-bfd-history-list/
[bfd-status]: https://developer.cisco.com/docs/sdwan/20-18/get-device-bfd-status/
[bfd]: https://developer.cisco.com/docs/sdwan/20-18/create-bfd-sessions/
[quality]: https://developer.cisco.com/docs/sdwan/20-18/get-stat-bulk-raw-data-monitoring-application-aware-routing-2503/
[hours]: https://developer.cisco.com/docs/sdwan/20-18/get-stat-query-fields-monitoring-application-aware-routing-3303/
[query]: https://developer.cisco.com/docs/sdwan/20-18/query-format/
[policies]: https://developer.cisco.com/docs/sdwan/20-18/generate-v-smart-policy-template-list/
[alarms]: https://developer.cisco.com/docs/sdwan/20-18/get-page-monitoring-alarms-details-1203/
[alarm]: https://developer.cisco.com/docs/sdwan/20-18/get-alarm-details/
[routes]: https://developer.cisco.com/docs/sdwan/20-18/create-route-table-list/
[wan]: https://developer.cisco.com/docs/sdwan/20-18/create-wan-interface-synced-list/
[control]: https://developer.cisco.com/docs/sdwan/20-18/create-link-list/
[control-status]: https://developer.cisco.com/docs/sdwan/20-18/get-local-device-status/
[oauth]: https://developer.cisco.com/docs/psirt/authentication/
[os-guide]: https://developer.cisco.com/docs/psirt/obtain-advisory-by-software/
[os]: https://developer.cisco.com/docs/psirt/ostypeostype/
[names]: https://sec.cloudapps.cisco.com/security/center/productBoxData.x?prodType=CISCO
[product-guide]: https://developer.cisco.com/docs/psirt/obtain-advisory-by-product/
[product]: https://developer.cisco.com/docs/psirt/product/
[ps-limits]: https://developer.cisco.com/docs/psirt/browsing-sorting-filterting-and-rate-limits/
