# F5 BIG-IP integration

Design, 31 December 2026. A person adds a BIG-IP as a source and sees the
device, its high availability group, every virtual server with its pools and
members, how each virtual server translates addresses, and the certificates
it presents, each with a state Plexus tracks over time.

This is a proposal. The decisions below were made by the assistant from the
vendor's published pages and the code as it stands, and have not been
reviewed by the owner.

**Built so far** (`netcontrol/integrations/bigip/`, tests
`tests/test_bigip_collection.py`, `tests/test_bigip_source.py`): the client of step 2 and the reading
half of step 3, for rows 1 to 10, 12, 13 and 19 (sign-in, devices, high
availability, virtual servers, pools and members). Step 1 was not done: no
lab device was available, so `sample.py` is invented from the pages below,
not recorded, and every [lab] item is still open. The code therefore keeps
the status answers as the device names them. The source maps device
failover states and versions, supports scheduled collection, sample data
and inventory import, and checks access and chassis identity.
Differences from the text below, all Plexus decisions:

- A `401` on a read takes one new token and repeats the request; a second
  `401` is treated as a missing right for that call. A client signs in at
  most 3 times in 10 minutes, then ends the pass, so a device that refuses
  every token cannot fill the token budget. The limit of one sign-in a
  minute across restarts is not built: it needs the source's stored state.
- A `429` that does not lift after three tries ends the pass; what was read
  is kept.
- Row 13 is asked at `/mgmt/tm/ltm/pool/members/stats` and, on a `404`, at
  `/mgmt/tm/ltm/pool/stats`.
- `totalItems` is checked for collections only; a status answer is read
  until no `nextLink` is left.

Not built: virtual addresses, translation and certificates (rows 11, 14 to
18), non-device states, the status pass, service pages and the scale check.
Each check and collection closes its own token. The shared Sources workflow
blocks deletion during collection. See [F5 BIG-IP](../../f5-big-ip.md).

## How to read this document

Every call and field below was taken from a page F5 publishes, fetched on
31 December 2026, and is linked. No BIG-IP was available, so nothing was
run against a real system. Three marks say how far a statement can be
trusted:

- **[doc]** the linked vendor page states it.
- **[lab]** only a real system can confirm it. The vendor page names the
  call or the idea but not the exact JSON name, value or behaviour. Code
  must not depend on a [lab] item until step 1 of the plan has recorded it.
- **Plexus decision** a choice of this design (an interval, a limit, a
  state translation), not a vendor guarantee.

Limits of the sources, which apply to the whole document:

- The REST reference pages ([index][ref]) carry F5's own notice that they
  hold "community-contributed content" with "no guarantees", are dated 2016
  and list API versions 11.5.4 to 12.1.0 ([listing][ref-versions]). Their
  property tables give a name, a type and a sentence, rarely the allowed
  values.
- The REST user guide ([PDF][ug], linked from the [index][ref-home] as
  "Version 16.1+", which "is also applicable to later versions") documents
  sign-in, paging, query parameters, partitions and statistics. Its samples
  are from versions 11.5 and 13.0.
- The calls that only display state (`failover-status`, `sys version`,
  `sys hardware`) have no REST reference page. The guide says a `/stats`
  read is "equivalent to the tmsh show command"; the command reference
  ([failover-status][tmsh-failover], [sync-status][tmsh-sync]) says what
  each shows but gives no field names.
- F5's knowledge articles (the `K` numbers on my.f5.com) could not be read:
  the site returned a loading page or a sign-in redirect to an automated
  fetch. Every point that depends on one is listed as a gap, with the
  article to read.

## Scope

In: BIG-IP running TMOS with the Local Traffic Manager module, as hardware,
Virtual Edition, a vCMP guest or a tenant on an F5OS chassis: the device,
device groups and traffic groups, virtual servers, virtual addresses, pools,
pool members, source and destination address translation, SSL certificates
and the profiles that use them.

Out: BIG-IQ, BIG-IP Next, the F5OS platform layer itself, F5 Distributed
Cloud, and the DNS, access, web application firewall and network firewall
modules. No configuration writes, no command execution, no archive or key
download, no traffic capture. Path trace through a BIG-IP is a later design;
this one only stores the translation facts it will need. (Built since:
`netcontrol/integrations/bigip/forwarding.py`, from rows 9, 12 to 14 and 16
and the static routes, `/mgmt/tm/net/route`; see
`docs/f5-big-ip.md`, "Topology map and path trace".)

## Sign-in with a read-only account

1. **Role.** Create a dedicated local account with the **Auditor** role.
   [doc] Auditor "grants read-only access to all configuration data on the
   system, except for ARP data, archives, and support tools", always covers
   all partitions, and cannot hold another role ([User Roles, 21.1][roles]).
   Where the owner wants Plexus to see only some partitions, **Guest** is
   the alternative: [doc] read-only access to "all objects in the user's
   assigned partitions plus Common", without logs or other users' accounts.
   Terminal access stays **Disabled**; Plexus never opens a shell.
2. **Token.** [doc] "As of version 12.0, a user automatically has access to
   REST resources, but all user must acquire a token" and basic
   authentication is for administrators only and can be switched off with
   `httpd.basic_auth` ([guide, "About iControl and authentication for user
   accounts"][ug]). Plexus therefore never uses basic authentication.
   `POST /mgmt/shared/authn/login` with `username`, `password` and
   `loginProviderName` = `tmos`; the answer's `token.token` is sent as the
   `X-F5-Auth-Token` header on every later request [doc] ([guide,
   "Requesting a token"][ug]). An account checked by an outside directory
   needs a different provider; the guide describes `loginReference` for
   that. The source form offers the provider name as an advanced option,
   default `tmos`. [lab] which value an LDAP, RADIUS or TACACS+ account
   needs on each release.
3. **Lifetime.** The sources disagree: the guide's text says "The lifetime
   of the token is eight hours", its own sample answer shows
   `"timeout":1200`, and F5's technical article says a token "expires after
   1,200s (20 min)", can be extended to at most 36,000 seconds, and shows
   `expirationMicros` on `GET /mgmt/shared/authz/tokens/{token}`
   ([token management][tokens]). Plexus decision: trust neither figure.
   Read `token.timeout` and `token.expirationMicros` from the login answer,
   treat the token as expired 60 seconds early, and on any `401` sign in
   once more and repeat the request once. [lab] the values per release.
4. **Token budget.** [doc] "Each user can request up to 100 tokens at any
   point in time", the 101st is refused with `400 ... has reached maximum
   active login tokens`, for every user but `admin` ([token
   management][tokens]). Plexus decision: one token per source, kept in
   memory only, reused across the passes of that source until it nears
   expiry, and deleted with `DELETE /mgmt/shared/authz/tokens/{token}`
   [doc] when the source is removed, disabled, or Plexus shuts down
   cleanly. After a crash the old token is lost and expires by itself; a
   restart loop must not sign in more than once a minute per source, so it
   cannot fill the budget. A `400` that names the token maximum is shown as
   its own failure reason with that advice, not as a wrong password.
5. **Transport.** The source holds an HTTPS management address and an
   encrypted password. Reuse `validate_https_host`, `guard_api_host`,
   `connect_failure`, `RequestPacer` and `retry_delay` in
   `netcontrol/integrations/http_common.py`; verify the certificate against
   a trusted CA or a CA the owner uploads for this source, refuse
   redirects, and never log the password, the token or a request body.
6. **What must stay unread.** The reference lists secret or sensitive
   properties on objects this design reads: `passphrase` and `key` on a
   [client SSL profile][ref-clientssl], `key` on a [server SSL
   profile][ref-serverssl], `key` and `cert` on a [device][ref-device], and
   `encryptedPassword` on [`/mgmt/tm/auth/user`][ref-user]. Plexus decision:
   every read of those collections names its fields with `$select`, the
   user collection is never read, and the normaliser drops any property not
   in its allow-list before anything is stored or logged. [lab] whether the
   Auditor role is sent those properties at all.

## The calls

All are `GET` unless marked. "Rights" is the role the vendor's role page
says is enough; the vendor publishes no table of role against REST path, so
**every row's role is [lab]**: step 1 runs each call as Auditor and as
Guest and records the answer or the refusal.

| # | Call | Fields kept | Source | Rights |
|---|---|---|---|---|
| 1 | `POST /mgmt/shared/authn/login` | `token.token`, `token.timeout`, `token.expirationMicros` | [guide][ug], [tokens][tokens] | any account |
| 2 | `DELETE /mgmt/shared/authz/tokens/{token}` | none | [tokens][tokens] | the token's owner |
| 3 | `/mgmt/tm/cm/device` | `name`, `hostname`, `selfDevice`, `managementIp`, `version`, `build`, `edition`, `product`, `platformId`, `marketingName`, `chassisId`, `chassisType`, `baseMac`, `failoverState`, `configsyncIp`, `unicastAddress`, `mirrorIp`, `activeModules`, `timeZone` | [device][ref-device] | Auditor; Guest [lab] |
| 4 | `/mgmt/tm/cm/device-group` with `expandSubcollections=true` | `name`, `type`, `autoSync`, `networkFailover`, `hidden`, and the `devices` members | [device-group][ref-devgroup], [guide, "About sub-collection expansion"][ug] | Auditor; Guest [lab] |
| 5 | `/mgmt/tm/cm/traffic-group` | `name`, `isFloating`, `haOrder`, `failoverMethod`, `mac`, `unitId`, `autoFailbackEnabled` | [traffic-group][ref-trafficgroup] | Auditor; Guest [lab] |
| 6 | `/mgmt/tm/cm/traffic-group/stats` | per device and traffic group: the failover state and the next active device. [lab] every field name; the command reference only says it "Displays the active or next-active devices" | [tmsh traffic-group][tmsh-tg] | [lab] |
| 7 | `/mgmt/tm/cm/sync-status` | the status word, its colour and the summary per device group. [lab] field names; the page gives the path and `GET` only | [sync-status][ref-sync], [tmsh][tmsh-sync] | [lab] |
| 8 | `/mgmt/tm/cm/failover-status` | the local device's status word and colour. [lab] field names and the path itself: it has no reference page | [tmsh][tmsh-failover] | [lab] |
| 9 | `/mgmt/tm/ltm/virtual` with `expandSubcollections=true` | `name`, `partition`, `fullPath`, `description`, `destination`, `mask`, `source`, `ipProtocol`, `enabled` / `disabled`, `pool`, `translateAddress`, `translatePort`, `sourcePort`, the source address translation `type` and `pool`, `vlans`, `vlansEnabled` / `vlansDisabled`, `rules`, and each attached profile's `name` and `context` | [virtual][ref-virtual], [profiles][ref-vprofiles] | Auditor or Guest |
| 10 | `/mgmt/tm/ltm/virtual/stats` | `status.availabilityState`, `status.enabledState`, `status.statusReason`, traffic counters. [lab] that a virtual server uses the same three names the guide shows for a pool, and the counter names | [guide, "obtain statistical output"][ug] | Auditor or Guest |
| 11 | `/mgmt/tm/ltm/virtual-address` | `name`, `address`, `mask`, `enabled`, `arp`, `icmpEcho`, `trafficGroup`, `routeAdvertisement`, `floating` | [virtual-address][ref-vaddr] | Auditor or Guest |
| 12 | `/mgmt/tm/ltm/pool` with `expandSubcollections=true` | `name`, `partition`, `fullPath`, `description`, `monitor`, `loadBalancingMode`, `minActiveMembers`, `minUpMembers`, `allowNat`, `allowSnat`; per member `name`, `address`, `fqdn.name`, `session`, `state`, `priorityGroup`, `ratio`, `connectionLimit`, `monitor`, `ephemeral` | [pool][ref-pool], [members][ref-members] | Auditor or Guest |
| 13 | `/mgmt/tm/ltm/pool/members/stats` | per pool `status.*`, `activeMemberCnt`, `availableMemberCnt`, `memberCnt`, `serverside.bitsIn`, `serverside.bitsOut`, `serverside.curConns`; per member `addr`, `port`, `nodeName`, `poolName`, `monitorStatus`, `sessionStatus`, `status.*` [doc]. [lab] the path: the guide prints the request as `/mgmt/tm/ltm/pool/stats` but the answer's own link is `/mgmt/tm/ltm/pool/members/stats` | [guide][ug] | Auditor or Guest |
| 14 | `/mgmt/tm/ltm/snatpool`, `/mgmt/tm/ltm/snat-translation` | pool `name`, `members`; translation `address`, `enabled` / `disabled`, `trafficGroup`, `connectionLimit` | [snatpool][ref-snatpool], [snat-translation][ref-snattrans] | Auditor or Guest |
| 15 | `/mgmt/tm/ltm/snat`, `/mgmt/tm/ltm/nat` | SNAT `name`, `automap`, `snatpool`, `translation`, `origins`, `vlans`, `vlansEnabled` / `vlansDisabled`, `sourcePort`; NAT `originatingAddress`, `translationAddress`, `enabled` / `disabled`, `arp`, `trafficGroup`, `vlans` | [snat][ref-snat], [nat][ref-nat] | Auditor or Guest |
| 16 | `/mgmt/tm/net/self` | `name`, `address`, `vlan`, `floating`, `trafficGroup` (the addresses automap draws from) | [self][ref-self] | Auditor or Guest |
| 17 | `/mgmt/tm/ltm/profile/client-ssl`, `/mgmt/tm/ltm/profile/server-ssl` with `$select` | `name`, `partition`, `fullPath`, `defaultsFrom`, `sniDefault`, `serverName`, and the certificate names: the chain list on a client profile, `cert` and `chain` on a server profile. [lab] the JSON shape of the chain list: the reference only says the single `cert` is "DEPRECATED - use certKeyChain" | [client-ssl][ref-clientssl], [server-ssl][ref-serverssl] | Auditor or Guest |
| 18 | `/mgmt/tm/sys/file/ssl-cert` with `$select` | `name`, `partition`, `fullPath`, `subject`, `issuer`, `subjectAlternativeName`, `serialNumber`, `fingerprint`, `expirationDate`, `expirationString`, `isBundle`, `keyType`, `certificateKeySize`, `lastUpdateTime` | [ssl-cert][ref-sslcert] | Auditor or Guest |
| 19 | `/mgmt/tm/sys/software/volume` (only when row 3 gives no version) | `active`, `product`, `version`, `build`, `basebuild`, `status` | [volume][ref-volume] | Auditor; Guest [lab] |

Notes on the table:

- **JSON names.** [doc] REST uses camel case where the command line uses
  hyphens ([guide, "About property name format differences"][ug]). The
  reference writes the translation block as `/source-address-translation`
  with `type` and `pool`; its JSON name is expected to be
  `sourceAddressTranslation` [lab]. Its values are `automap`, `lsn`, `snat`
  and `none` [doc] ([tmsh virtual][tmsh-virtual]).
- **Names and partitions.** An object is addressed as
  `~partition~name` and reports `partition` and `fullPath` [doc] ([guide,
  "Returning resources from an administrative partition"][ug]). Plexus
  keys every object by `fullPath`, never by `name` alone: two partitions
  may hold the same name.
- **Not used.** `/mgmt/tm/sys/version` and `/mgmt/tm/sys/hardware` (no
  reference page; row 3 gives the same facts), the node collection (a
  member names its node), `/mgmt/tm/sys/crypto/cert` (its reference page
  lists only creation inputs), anything under `/mgmt/tm/util`, and every
  method but `GET` outside rows 1 and 2.
- **Expansion.** [doc] `expandSubcollections=true` "displays all child
  components but omits any associated non-child components": members come
  with a pool and profiles with a virtual server, while the pool a virtual
  server names stays a name to join locally. [lab] whether `$select` can be
  combined with expansion and whether it reaches into the children.

## Paging and rate limits

- **Paging.** [doc] `$top` sets the page size and `$skip` the offset; a
  paged answer carries `nextLink`, `previousLink`, `currentItemCount`,
  `itemsPerPage`, `pageIndex`, `startIndex`, `totalItems` and `totalPages`,
  and `nextLink` already holds the next `$skip` ([guide, "About paging
  properties" and "Paging through large collections"][ug]). Plexus
  decision: every collection read in rows 3 to 19 sends `$top` and follows
  `nextLink` until it is absent, also after a short page; the host in
  `nextLink` (the samples show `localhost`) is replaced by the source's
  own address and the path must stay under `/mgmt/tm/`, otherwise the read
  fails. A read is complete only when the items received equal
  `totalItems`; a count that changes between pages restarts that
  collection once, then fails it.
- **Statistics.** [lab] whether a `/stats` answer honours `$top` and
  `$skip`. The guide documents paging for collections and shows a stats
  answer as one nested object. If it does not page, rows 10 and 13 are read
  per partition with `$filter=partition eq <name>` ([doc], and "supports
  only the eq operator"), and row 13 per pool when a partition is still
  too large (`/mgmt/tm/ltm/pool/~partition~name/members/stats`).
- **Rate limits.** Gap: F5 publishes no request rate limit for this API in
  the pages reviewed, and the guide's response code table has no `429`
  ([guide, "About HTTP response codes"][ug]). What is published is a set of
  ceilings: 100 tokens per user; a default timeout of 60 seconds each in
  the three services that answer a request, adjustable only by an
  administrator through `icrd.timeout`, `restjavad.timeout` and
  `restnoded.timeout` from 16.0.0, 15.1.1 and 14.1.2.7 ([Bug
  858189][bug-timeout]); and a service that runs out of memory building a
  very large answer, "approx 200 MB" ([Bug 538722][bug-memory]).
- **Plexus decisions that follow.** One request at a time per device,
  never in parallel. At most 2 requests a second through `RequestPacer`.
  A client timeout of 55 seconds, under the server's 60. `retry_delay` on
  `500`, `502`, `503` and a timeout, three tries, and `Retry-After` obeyed
  if a device ever sends `429`. A `401` signs in once more; a `403` or a
  `404` on one call marks that section unavailable with its reason and
  the pass goes on. Two devices of one high availability group are read
  one after the other, not at once. All figures are settings to revise
  from step 1's measurements.

## Supported versions

| Release line | Position | Basis |
|---|---|---|
| 21.1, 21.0, 17.5, 17.1 | First targets; each must pass step 1 before the source form accepts it without a warning | [doc] F5 lists these as current lines and "recommends running BIG-IP v17.1 at a minimum" ([upgrade page][upgrade]); the command reference covers 13.0 to 21.1 |
| 16.1, 15.1 | Accepted with a "not supported by the vendor" note; same calls | [doc] "v16.1 reached End of Software Development (EoSD) and End of Technical Support on July 31, 2025" and for v11 to v16 "software versions are no longer supported" ([upgrade page][upgrade]) |
| 13.1 to 14.1 | Not tested; the form warns and collection is best effort | Token sign-in exists from 12.0 [doc]; nothing else is confirmed |
| Below 13.1 | Refused | [doc] the guide notes statistics had a different shape "Prior to version 11.5"; no source covers the token budget there |

Gap: the exact end dates per line are in the vendor's software support
policy article ([K5903][k5903]), which could not be read. The version is
read from row 3 before any other collection; `?ver=` is not sent, so each
device answers in its own current API version [doc] ([guide, "About API
versions"][ug]).

## Large installs

Design target (a Plexus decision to measure, not a vendor figure): one
device with 5,000 virtual servers, 5,000 pools and 25,000 pool members
across 50 partitions, collected in under 5 minutes without raising the
device's management CPU noticeably.

- **Page size 200** for configuration collections, 100 where
  `expandSubcollections` is on. Step 1 measures answer bytes and seconds
  per page and sets the real figures; no page may approach the 60 second
  server timeout or tens of megabytes.
- **Never one unbounded read.** No call without `$top` or a partition
  filter, so no answer can approach the size that exhausts the device's
  REST service.
- **Two passes.** A full pass (all rows) on enable, on demand and every 15
  minutes. A status pass (rows 6, 7, 8, 10, 13 only) every 2 minutes
  between them, registered as a status reader in
  `netcontrol/routes/source_status.py`. A manual refresh joins a running
  pass. A status pass that finds an object the last full pass did not
  know ignores it until the next full pass.
- **A partial read proves nothing about the rest.** Each section (devices,
  high availability, virtual servers, pools, translation, certificates)
  records its own attempt time, completion, item count and error. A
  failed or incomplete section publishes no states for its objects: they
  keep their last state and age, and are never turned `down` or removed.
  An object disappears only after it was absent from two complete full
  passes in a row.
- **Member cap.** Virtual servers, pools, devices, high availability
  entities and tracked certificates are always tracked entities. Pool
  members are tracked one by one up to 5,000 per source. Above that,
  members stay as rows under their pool with their raw state, the pool's
  own state still reflects them, and the source page says members are not
  tracked individually and why. The cap is a setting.
- **Stored size.** The snapshot keeps only the allow-listed fields. Plexus
  keeps 10 snapshots per source; step 1 measures the stored size at the
  design target, and if it is too large the member rows are kept in the
  latest snapshot only.
- **Counters.** Traffic rates come from the difference of two reads of a
  counter. A counter that went down (a statistics reset or a restart)
  yields no sample for that interval.

## States

Vendor vocabulary first, then the Plexus translation. Anything stale,
unrecognised or inconsistent is `unknown`; the raw words and the reason
text are always kept and shown.

What the vendor documents for local traffic objects ([LTM object status
indicators][status]):

| Vendor status | Vendor meaning [doc] | REST word |
|---|---|---|
| Green | "available in some capacity. The BIG-IP system services traffic destined for this object" | `available` (seen in F5's [sample output][ts]) |
| Blue | "availability of the object is unknown", for example "not configured for service checking" | `unknown` (seen in the [guide][ug]) |
| Yellow | "not currently available but might become available later with no user intervention", for example a connection limit reached | [lab], expected `unavailable` |
| Red | "not available ... requires user intervention" | `offline` (seen in the [sample output][ts]) |
| Black | "A user has actively disabled" the object, available or not | enabled state [lab], expected `disabled` |
| Gray | "A parent object disabled the object, or the object is enabled but unavailable because of another disabled object" | enabled state [lab], expected `disabled-by-parent` |

The sample output is F5's own telemetry extension, which reshapes what it
reads; the raw REST words are [lab] until step 1.

### Translation (Plexus decisions)

| Entity | Rule |
|---|---|
| Source | A completed signed-in read proves the management API answered, nothing more. Collection health is shown apart from every state. A failed read is never a device outage. |
| Device (this source) | From its own row 3 entry with `selfDevice` true and row 8. Vendor device statuses [doc] ([Working with DSC Devices][dsc-devices]): Active ("available and is processing traffic") and Standby ("available but is not processing traffic") → `up`; Forced Offline ("intentionally taken ... offline, usually for maintenance") → `degraded`; Offline ("offline for a reason other than being forced offline") → `down`; anything else → `unknown`. [lab] the REST spellings of `failoverState`. |
| Peer device | A peer that is also a source uses its own reading. Otherwise it is a node with the state the reporting device gives it, labelled "as seen by" that device. Two devices disagreeing about each other → `unknown` for the one neither reads directly. Devices are matched by `chassisId` and `hostname`, never by name alone. [lab] that `chassisId` is stable and unique per device, on Virtual Edition too. |
| High availability group | One entity per device and floating traffic group, in the snapshot's `ha` block, role `master` when the device is active for it and `backup` when standby, so the tracker's existing failover alert fires on a change of role while both stay healthy. Active or standby → `up`; forced offline → `degraded`; offline → `down`. A `sync-failover` device group with only one member that answers → `degraded`. A device in no `sync-failover` group has no such entity. [doc] "a particular floating traffic group is in either an active state or a standby state" ([Managing Failover][dsc-failover]). |
| Configuration sync | One entity per device group that is not `hidden`. Vendor words [doc] ([Managing Configuration Synchronization][dsc-sync]): In Sync, Standalone and Syncing → `up`; Awaiting Initial Sync, Changes Pending, Not All Devices Synced, Sync Failure and Disconnected → `degraded`, never `down`, because traffic is not affected; other → `unknown`. Disconnected is the vendor's word for one device ("The iQuery communication channel between the devices was terminated or disrupted"), the others for the group. [lab] the REST status strings and that one row exists per group. |
| Virtual server | Enabled and `available` → `up`. Enabled and red → `down`. Enabled and yellow → `degraded` (at capacity, recovers alone). Blue → `unknown`. Disabled by a user or by a parent → `unknown` with the raw word `disabled`; see below. |
| Pool | From its own status with the virtual server rules, then lowered to `degraded` when it is `up` but at least one enabled member is `down`. [doc] "The status of a pool is based on the status of its members" ([About Pools][pools]). A pool with no monitor is blue → `unknown`. |
| Pool member | Enabled and `available` → `up`; enabled and red → `down` (`monitorStatus` `down`, with the vendor's reason text); yellow → `degraded`; blue or `monitorStatus` `unchecked` → `unknown`. Disabled ([doc] "only processes persistent and active connections") → its health state kept, raw word `disabled`, and it no longer lowers its pool. Forced offline ([doc] "The system updates the pool member's state to down and reflects this ... in ... the REST API") → `unknown`, raw word `forced offline`. [lab] how `session`, `state`, `monitorStatus` and `sessionStatus` spell each case, and the words for an FQDN member (`fqdn-up` is seen in the [sample output][ts]). |
| Virtual address | Shown with the virtual servers that use it; no entity. Its state follows its virtual servers and adds nothing new. |
| Address translation | No state: the vendor reports no health for a SNAT, a SNAT pool or a NAT, only `enabled` / `disabled`. Stated gap. The facts are shown on the virtual server: destination translation (`translateAddress`, `translatePort`), source translation (`none`, `automap` with the self addresses of the egress VLANs, a named SNAT pool with its addresses, or `lsn`), and the pool's `allowSnat` / `allowNat`. A SNAT pool whose translation addresses are all disabled is a warning row, not a state. [doc] the three kinds of SNAT ([NATs and SNATs][nats]). |
| Certificate | A record in the snapshot's `certificates`, through the existing `certificate_entity_states`: `up` while valid, `degraded` from 30 days before `expirationDate`, with the existing 7 day and expired tiers; `unknown` without a date. `tracked` only when a client or server SSL profile attached to a virtual server names it, joined by `fullPath` through inherited profiles (`defaultsFrom`); other certificates are listed, not tracked. [lab] the unit of `expirationDate` (the reference says `uint64`; the [sample output][ts] shows a number beside an ISO `expirationString`) and which date a bundle (`isBundle`) reports. A bundle is tracked on the date given and marked as a bundle. |

**Disabled by intent.** A disabled virtual server, pool or forced-offline
member is `unknown`, not `down`: the vendor then reports a person's choice,
not health, and a planned change should not count against uptime or raise
an outage. The cost is that an accidental disable raises no outage. So the
raw status change is always recorded as a transition with the reason, and
the source has an option **Treat disabled as down**, off by default, per
source. Muting stays the normal way to silence a planned change.

**Dependencies.** Register in
`netcontrol/integrations/entity_dependencies.py`: a member down behind a
down pool, and a pool down behind a down virtual server, raise one alert at
the top. A device that is `down` or unread suppresses nothing by itself: its
objects simply receive no new observation.

## The Vendor Monitoring Parity Standard, point by point

| Point of the standard | For BIG-IP | Source or stated gap |
|---|---|---|
| Every entity the vendor reports a state for feeds one pipeline | Devices as nodes; virtual servers, pools and members as `services[]`; failover and sync entities through the `ha` block; certificates through `certificates`. All reach `record_snapshot_states` from a stored snapshot. Virtual addresses and translation objects carry no entity | Rows 3 to 13, 17, 18; the "States" table. Gap: translation objects have no vendor health |
| Persisted up / down / degraded with transitions and outage history | Automatic once the snapshot reaches the tracker; raw status and reason kept per transition | "States" table. The REST words are [lab] |
| Time-weighted uptime % over any window; rollups outlive raw retention | Automatic for tracked entities (`topology_uptime`). Members above the cap have no uptime of their own | "Large installs". Stated gap above the cap |
| Latency, jitter, packet loss where the vendor exposes them | Gap: none of the calls reviewed returns latency, jitter or loss for a virtual server, pool or member. Monitor response time is not in the documented statistics | No source; [lab] whether member statistics hold a monitor latency |
| Traffic | `in_bps` and `out_bps` on pools and virtual servers from counter differences through `traffic.traffic_block` | Row 13 `serverside.bitsIn` / `bitsOut` [doc]; virtual server counter names [lab] |
| SLA targets evaluated on the server into `monitoring_alerts` and the channels | Automatic once the provider key is in `_TOPOLOGY_PROVIDER_RE` (`netcontrol/routes/monitoring.py`) and `PROVIDER_LABELS` (`topology_availability.py`) | Existing `topology_sla` |
| State faster than a full collection | Status pass every 2 minutes (rows 6, 7, 8, 10, 13) | "Large installs" |
| Software version in the tracker, one platform key per OS | New key `big-ip` ("F5 BIG-IP") in `PLATFORMS`; version `version` + `build` of the self device, with `edition` kept as text, so a hotfix or engineering build is not lost; device key from `chassisId` | Row 3 [doc]; row 19 as fallback. [lab] how a hotfix shows in `build` and `edition` |
| Advisory source | Gap, documented as **manual entry or import**: F5 publishes its security advisories as knowledge articles on my.f5.com, which an automated fetch could not read on 31 December 2026; its [security.txt][sectxt] names only the policy article ([K4602][k4602]), and no CSAF provider file was found at the well-known path on f5.com. Advisories entered by hand or imported get the existing NVD and KEV enrichment by CVE ID. A later design may add a sync if the owner supplies the vendor's feed format | [security.txt][sectxt]; K4602 unread |
| End of life | Gap: only the 16.1 date is on a readable page ([upgrade page][upgrade]); the other lines wait for [K5903][k5903]. Enter no date from memory | K5903 unread |
| Vendor alert feed (optional) | Not planned: the calls reviewed expose no alert list | Stated gap |
| Status extractor, version classifier, advisory source or gap, `sample.py` tests, per-vendor doc, matrix row in one change | Steps 3 to 7 below; the matrix row lists every gap in this table and claims nothing unbuilt | This document |
| Review question: does the data reach availability, SLA, versions and advisories as Cisco's does? | Availability and SLA: yes, through the same tracker, for everything but translation objects and members above the cap. Versions: yes. Advisories: no, manual only, where Cisco has a vendor API | Rows above |

## Risky cases this design must handle

- **A restart partway through a pass.** Nothing is published from an
  unfinished section; the token is lost and replaced by one new sign-in,
  limited to one a minute.
- **A changed choice.** Editing a source's address, account, CA or
  "treat disabled as down" keeps its history; the device identity
  (`chassisId`) read after the edit must match the stored one, or the
  source stops and asks for confirmation before anything is written.
- **Two people at once.** A second refresh joins the running pass; deleting
  a source during a pass stops it, deletes the token and stores nothing.
- **A failover during a pass.** Roles read at different moments may
  disagree: the high availability entities are built from one status pass,
  and two devices both claiming active for one traffic group is reported
  `degraded` with that reason, not averaged away.
- **Old data.** A source created before a later field is added collects it
  on its next full pass; no migration rewrites stored snapshots.
- **A role too small.** A Guest account sees only its partitions: the
  source page names the partitions read, and objects in others are absent,
  not `down`.

## Implementation steps

Each step is one change that leaves the project building and is useful by
itself. Steps 3 to 7 follow the `add-vendor-integration` skill and
`netcontrol/integrations/CLAUDE.md`.

1. **Record the real answers.** On a lab BIG-IP of each first-target line
   (a Virtual Edition pair is enough), run every row of "The calls" as
   Auditor and as Guest and settle every [lab] item: role coverage,
   secret properties, token lifetime, the three display calls' shapes,
   status spellings for every state (force each: monitor down, connection
   limit, disable, force offline, parent disabled, failover, sync
   pending), statistics paging, `$select` with expansion,
   `expirationDate`, bundle dates, hotfix versions. Write the results into
   this document and build `sample.py` from them with invented names and
   documentation address ranges only. Done when no [lab] mark the code
   depends on is left. Needs the owner: a lab device or access to one.
2. **Client and sign-in.** `netcontrol/integrations/bigip/client.py`:
   token sign-in, reuse, renewal, deletion, pacing, retries, paging with
   the `nextLink` rules, the field allow-list. Source options, CA check,
   failure reasons and the access test. Tests from recorded answers: the
   token budget refusal, an expired token, a short page, a changing count,
   a foreign `nextLink`, a secret property in an answer.
3. **Collector and snapshot.** `collector.py` reads the sections in order;
   `normalize.py` builds the standard snapshot (nodes, `services`, `ha`,
   `certificates`, sections for translation). Register the provider key
   `bigip` in the source routes, `_SNAPSHOT_BUILDERS`, provider labels and
   `_TOPOLOGY_PROVIDER_RE`. Tests: partial sections, duplicate names in two
   partitions, the member cap, an object missing once and twice.
4. **States.** Extend `extract_entity_states`, `ha_entity_states` and
   `certificate_entity_states` in `netcontrol/integrations/availability.py`
   rather than copying them; add the dependencies. Tests cover every row of
   the "States" table, "treat disabled as down", a failover with both
   devices healthy, and a full alert, recovery and 365 day uptime window.
5. **Status pass.** A `status_snapshot` and a reader in
   `netcontrol/routes/source_status.py`. Tests: a status pass never stores
   a snapshot, ignores unknown objects, and skips a tick while a full pass
   runs.
6. **Software.** Platform key, `snapshot_platform`, `snapshot_devices`
   allow-list, version text. The advisory and end-of-life gaps go into the
   coverage matrix with their reasons.
7. **Pages and docs.** Virtual servers, pools, members, translation and
   certificates on the device's page and in the topology; the source form
   and guided setup. `docs/f5-big-ip.md`, its Help registration, the
   coverage matrix row, `agent-index/backend/integrations.md` and the
   changelog in the same change.
8. **Scale check.** On a device or a recorded data set at the design
   target, measure pass time, answer sizes, stored snapshot size and
   tracker load; set the page sizes, intervals and the member cap from the
   result and write them into the guide.

The provider is offered to users only after step 7; steps 2 to 6 stay
behind the absence of the provider in the source form.

[ref]: https://clouddocs.f5.com/api/icontrol-rest/APIRef.html
[ref-home]: https://clouddocs.f5.com/api/icontrol-rest/
[ref-versions]: https://clouddocs.f5.com/api/icontrol-rest/API-Listing-By-Version.html
[ug]: https://community.f5.com/uploads/short-url/qA72bCiMHfCgvtdcoj110LAYEHq.pdf
[tokens]: https://community.f5.com/kb/technicalarticles/icontrol-rest-authentication-token-management/287462
[roles]: https://techdocs.f5.com/en-us/bigip-21-1-0/big-ip-systems-user-account-administration/user-roles.html
[ref-device]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_cm_device.html
[ref-devgroup]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_cm_device-group.html
[ref-trafficgroup]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_cm_traffic-group.html
[ref-sync]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_cm_sync-status.html
[ref-virtual]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_virtual.html
[ref-vprofiles]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_virtual_profiles.html
[ref-vaddr]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_virtual-address.html
[ref-pool]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_pool.html
[ref-members]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_pool_members.html
[ref-snatpool]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_snatpool.html
[ref-snattrans]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_snat-translation.html
[ref-snat]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_snat.html
[ref-nat]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_nat.html
[ref-self]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_net_self.html
[ref-clientssl]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_profile_client-ssl.html
[ref-serverssl]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_ltm_profile_server-ssl.html
[ref-sslcert]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_sys_file_ssl-cert.html
[ref-volume]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_sys_software_volume.html
[ref-user]: https://clouddocs.f5.com/api/icontrol-rest/APIRef_tm_auth_user.html
[tmsh-failover]: https://clouddocs.f5.com/cli/tmsh-reference/latest/modules/cm/cm_failover-status.html
[tmsh-sync]: https://clouddocs.f5.com/cli/tmsh-reference/latest/modules/cm/cm_sync-status.html
[tmsh-tg]: https://clouddocs.f5.com/cli/tmsh-reference/latest/modules/cm/cm_traffic-group.html
[tmsh-virtual]: https://clouddocs.f5.com/cli/tmsh-reference/latest/modules/ltm/ltm_virtual.html
[status]: https://techdocs.f5.com/en-us/bigip-14-1-0/big-ip-tmos-routing-administration-14-1-0/dynamic-routing/about-route-health-injection/about-route-advertisement-of-virtual-addresses/ltm-object-status-indicators.html
[pools]: https://techdocs.f5.com/en-us/bigip-21-1-0/big-ip-local-traffic-management-basics/about-pools.html
[dsc-devices]: https://techdocs.f5.com/kb/en-us/products/big-ip_ltm/manuals/product/big-ip-device-service-clustering-administration-14-1-0/02.html
[dsc-sync]: https://techdocs.f5.com/kb/en-us/products/big-ip_ltm/manuals/product/big-ip-device-service-clustering-administration-14-1-0/05.html
[dsc-failover]: https://techdocs.f5.com/kb/en-us/products/big-ip_ltm/manuals/product/big-ip-device-service-clustering-administration-14-1-0/06.html
[nats]: https://techdocs.f5.com/en-us/bigip-14-1-0/big-ip-tmos-routing-administration-14-1-0/nats-and-snats.html
[ts]: https://clouddocs.f5.com/products/extensions/f5-telemetry-streaming/latest/output-example.html
[bug-timeout]: https://cdn.f5.com/product/bugtracker/ID858189.html
[bug-memory]: https://cdn.f5.com/product/bugtracker/ID538722.html
[upgrade]: https://www.f5.com/products/big-ip-upgrade
[sectxt]: https://www.f5.com/.well-known/security.txt
[k4602]: https://my.f5.com/manage/s/article/K4602
[k5903]: https://my.f5.com/manage/s/article/K5903
