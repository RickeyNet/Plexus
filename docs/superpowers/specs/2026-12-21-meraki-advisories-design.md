# Meraki CVEs and firmware issues in the software tracker

Status: design, not yet implemented. Choices were made by the assistant under
the "fewer questions, just build" rule; not reviewed by the owner.

## Why

The software tracker lists Meraki devices by family (`meraki-mx`, `-ms`,
`-mr`, `-mg`, `-mv`, `-mt`) with their firmware (`wired-18-107-2`), but every
Meraki platform has `psirt: None` in `PLATFORMS`
(`netcontrol/integrations/software/versions.py`). The Cisco PSIRT sync
(`run_psirt_sync`, `netcontrol/routes/software.py`) only asks about the eight
`OS_TYPES` (`ios`, `iosxe`, `iosxr`, `nxos`, `asa`, `ftd`, `fmc`, `fxos`), so a
Meraki device never matches an advisory. Meraki firmware is also a cloud
product: the Dashboard says which firmware is stable, beta or scheduled, and
that is not shown. This design adds both. The parity standard
(`netcontrol/integrations/CLAUDE.md`) requires "an advisory source or a
documented gap" for every platform with a version.

## Sources

Anything marked **unconfirmed** could not be read while writing this and must
be checked against a real answer (or a recorded sample) before code relies on it.

### 1. Cisco PSIRT openVuln, product search

- Endpoint: `GET https://apix.cisco.com/security/advisories/v2/product?product=<text>`,
  same bearer token and `PsirtClient` pacing as today.
- Confirmed from Cisco's page: the product string is "wildcard searched" (a
  partial name such as `Meraki MX` is expected to match), the request is
  `Accept: application/json` with a bearer token, and spaces are URL-encoded.
- **Unconfirmed**: where the wildcard applies (prefix or substring), the paging
  parameters (`pageIndex` / `pageSize` are assumed from the other openVuln
  list calls, not read), the allowed characters, and the response shape for
  this call. The client must page until a short or empty page and cap the pages
  per query, and must treat a not-found answer as `[]` as it does now.
- Product names in advisories are free text. The names Cisco files Meraki
  advisories under (for example "Cisco Meraki MX Series") are **unconfirmed**; the
  live list comes from the `productBoxData` listing Cisco names on the same
  page, so the first implementation step is to record real answers as
  fixtures (invented IDs only in the repo).
- Limit: one search returns advisories, not per-device answers; version
  matching is ours (see Matching).

### 2. Cisco CSAF documents

- Meraki advisories are published as `cisco-sa-meraki-*`; Cisco also publishes
  each as a CSAF 2.0 JSON document. The advisory pages and JSON could not be
  fetched here (a guessed advisory URL answered "page not available"), so
  **how affected and first-fixed firmware is given per product family is
  unconfirmed**. Expected from CSAF 2.0 in general: `product_tree` branches per
  product, `vulnerabilities[].product_status.known_affected` and `fixed`, and
  version ranges as `vers`/`version_range` strings or product names that
  carry the version.
- Design consequence: the parser must accept a missing or unknown range and
  never fail the sync on one document (see Matching).
- Fetch only for advisories the product search returned and whose stored
  record lacks version data; cache by `advisory_id` and `updated`.

### 3. Meraki Dashboard API, firmware

- `GET /organizations/{organizationId}/firmware/upgrades` (confirmed): rows
  with `upgradeId`, `network{id,name}`, `status`, `time` (scheduled start),
  `completedAt`, `productTypes`, `fromVersion` and `toVersion` (each `id`,
  `shortName`, `firmware`, `releaseType`, `releaseDate`); query `perPage`
  (3-1000), `startingAfter`/`endingBefore` (via the Link header), `status`,
  `productTypes`. Limits: it lists upgrades, **not** the versions available
  and not per-device versions; the full `status` values are not documented.
- `GET /networks/{networkId}/firmwareUpgrades` (the docs page names this path,
  not `.../firmware/upgrades`; the task text used the latter, so the client
  must be tested against the real path): `products.<type>` with
  `currentVersion`, `availableVersions[]`, `nextUpgrade{time,toVersion}`,
  `lastUpgrade`, `isUpgradeAvailable`, `participateInNextBetaRelease`; version
  objects carry `id`, `firmware`, `shortName`, `releaseType`, `releaseDate`.
  Product keys: wireless, appliance, switch, camera, cellularGateway, sensor,
  wirelessController, campusGateway, secureConnect. `releaseType` has no
  documented enum; examples show only `stable` and `beta` (a candidate value
  is **unconfirmed**). One call per network.
- Permission: the Dashboard key already used by the Meraki source; read only.

### 4. NVD

See "NVD second source".

## Product family mapping

Platforms stay as they are; only the Cisco search side is added. A platform
entry gains `psirt_product` (a list of search strings) next to `psirt`.

| Dashboard `productType` | Platform | Product search text (unconfirmed names) |
|---|---|---|
| appliance | `meraki-mx` | `Meraki MX` |
| switch | `meraki-ms` | `Meraki MS` |
| wireless | `meraki-mr` | `Meraki MR` (also covers CW access points if Cisco files them there) |
| cellularGateway | `meraki-mg` | `Meraki MG` |
| camera | `meraki-mv` | `Meraki MV` |
| sensor | `meraki-mt` | `Meraki MT` |
| campusGateway, wirelessController, secureConnect (CW family) | `meraki` (family unknown) | `Meraki` |

- CW and the other new product types have no platform of their own in
  `_MERAKI_KIND_PLATFORMS` today (an unknown kind falls to `meraki`); a
  `meraki-cw` platform is added only if a snapshot kind for it exists.
  **Unconfirmed**: the snapshot `kind` names for them.
- One advisory often names several families. It is stored with `platform=""`
  (version-only matching, as `run_psirt_sync` does for an advisory answered
  for more than one platform) and with the families it names in
  `product_names`, so matching also checks the family.
- A family search is broad (wildcard): results are filtered to advisories
  whose `productNames` mention the family, so an MX query never attaches an
  MR-only advisory to an MX.

## Version parsing

- Device firmware: `canonical_version` already turns `wired-18-107-2` into
  `18.107.2` and `version_tokens` ignores the prefix. Other prefixes are
  `wireless-`, `camera-`, `sensor-`, `cellular-gateway-`, `MX 18.2` style
  short names; the Dashboard `shortName` ("MX 18.107.2") and `firmware`
  ("wired-18-107-2") both reduce to the same canonical form. Only the numeric
  tail matters; two spellings of one release must compare equal.
- Advisory ranges (CSAF or the advisory text) become `affected_versions` specs
  already understood by `version_matches`: `<18.107.2`, `18.1..18.106.9`,
  `18.*`. First fixed releases become `fixed_versions`. A fix is per release
  train (for example "fixed in 18.107.2, 19.1.5"): a device below the fix **of
  its own major train** is affected; a device on a train with no listed fix is
  affected only if the range says so.
- Date- and series-styled names (`MX 13.32`, CPE `13.32`) parse as numbers the
  same way. Anything that yields no digits is "no version data".
- Betas and candidates: `wired-19-1-1-beta` style suffix letters are kept by
  `version_tokens` (letters sort below numbers), so a beta orders before its
  release; whether Meraki spells a beta that way is **unconfirmed**.

## Matching

1. The device's family selects advisories whose `platform` equals it, or `""`
   with the family in `product_names`.
2. Version data present: affected when `version_affected(device, affected)`
   and not already at or above its train's fixed version.
3. **No version data** (an advisory that names Meraki products but gives no
   range, as happens for cloud-side fixes): matched to every device of the
   family and marked **unconfirmed** (`match_confidence = "unconfirmed"`
   stored on the alert and shown as "Affected version not stated by Cisco").
   It does not page: severity is capped at `info` for notification, and it
   clears when the advisory later gains data or is dismissed.
4. Meraki cloud-only fixes (no firmware change) are stored as advisories with
   `fixed_versions=[]` and a summary line; they never raise a firmware status
   finding.
5. Existing dedupe (`software:<device_key>:<advisory_id>`) is unchanged.

## Firmware status findings

Per network and product the Dashboard gives `currentVersion`, available
versions and the next upgrade. Findings are attached to the device (not
advisories) and shown beside the version:

| Finding | Condition | Severity |
|---|---|---|
| Behind latest stable | newest `stable` in `availableVersions` is newer than the current version | info; low when two or more trains behind |
| On beta or candidate | `currentVersion.releaseType` is not `stable` | info |
| Upgrade scheduled | `nextUpgrade` set (time and target shown) | info; clears when done |
| Fix available | a matched advisory's fix is at or below the newest stable | raised on the advisory alert as "fix available in <version>" |

- Read from the network endpoint on the existing Meraki collection pass and
  stored with the snapshot, like the OPNsense firmware status (a "Pending
  updates" section and an informational collection warning that does not mean
  the collection was incomplete); Meraki gets a "Firmware" section and an
  `info` warning the same way. If the call fails or a key lacks access, the
  device simply has no finding; the collection is not marked incomplete.
- The organization-level list is used only for scheduled upgrades across
  networks in one call (fewer requests than one per network).

## NVD second source

- Use the existing NVD client (`cve_enrichment.NvdClient`) for scores of the
  CVEs Cisco lists, unchanged.
- Second source: the CPE dictionary/CVE search for Meraki when Cisco gives no
  data. A dictionary read showed two naming styles: per-series version names
  (`cpe:2.3:o:cisco:meraki_mx_13_firmware:13.32`) and per-model entries with no
  version (`meraki_mx64_firmware:-`, `meraki_mx250_firmware:-`). The
  date-versioned `meraki_mx_firmware` style and a `meraki_mx105_firmware`
  entry were **not seen** in the first ten of 150 results and stay
  **unconfirmed**; the matcher must handle all three shapes and never assume
  one.
- Matching rule: a per-model CPE with `-` gives no version, so it yields an
  **unconfirmed** match for devices of that model only; a versioned CPE
  (`meraki_mx_13_firmware:13.32`) is compared by `version_matches` against the
  device firmware. NVD advisories use `source="nvd"` and never overwrite a
  Cisco record of the same CVE.
- Limits: NVD allows 5 requests per rolling 30 seconds (50 with a key); the
  second source runs after Cisco, at most the existing `max_lookups_per_run`,
  and is optional (off by default).

## Settings

Added to `SETTING_DEFAULTS` in `routes/software.py`, public values returned by
`_public_settings`, written through the existing settings route:

- `meraki_advisories_enabled` (default `false`): Cisco product search for
  Meraki families (needs the PSIRT credentials already stored).
- `meraki_firmware_status_enabled` (default `true`): read firmware status
  during Meraki collection.
- `meraki_nvd_enabled` (default `false`): NVD second source.
- `meraki_max_pages` (default 5, clamped 1-20): page cap per product search.

No new secrets. A restart keeps them (stored in settings). Off means no
requests and the old behaviour.

## Alerts

- Advisory alerts reuse `software_vulnerability` with the existing dedup key.
  The message says "<advisory> affects <device> (<family>) running <version>"
  and, when no range is stated, "version affected not stated".
- Unconfirmed matches are `info` and are not notified through channels.
- Firmware findings are shown in the Software page and the collection report;
  "Behind latest stable" does not notify. A new alert type is not added.
- Alerts clear on the next evaluation when the device upgrades past the fix,
  or the advisory is withdrawn (same path as Cisco ones).

## Connectivity check hosts

The software connectivity check (`routes/software_connectivity.py`) lists the
feed hosts it tests by stage (address, DNS, guard, connection). Add, only when
the matching setting is on:

- `apix.cisco.com` and `id.cisco.com` (already listed for PSIRT; reused, the
  product search uses the same hosts).
- The Meraki Dashboard host the source already uses (`api.meraki.com`, or its
  regional/custom base) for the firmware read; **unconfirmed** whether the
  check should reuse the Meraki source's configured base.
- `services.nvd.nist.gov` for the second source (already listed for NVD
  enrichment; the CPE path is the same host).

No new host is added when its feature is off, so an air-gapped deployment
is unchanged.

## Test plan

No network, no live data, invented names and IDs (`cisco-sa-meraki-example-0001`,
`Example Network`, `192.0.2.0/24`). Fixtures in `sample.py` style.

- `psirt.py`: product search with `httpx.MockTransport`: paging until a short
  page, the page cap, 404 as empty, 429 retry, a refused login; family filter
  (MX query drops an MR-only advisory).
- Version parsing: `wired-18-107-2`, `MX 18.107.2`, `wireless-30-5`, beta
  suffix, no digits; range and per-train fixed matching.
- Matching: range present, fixed-train boundary, a device on a train with no
  fix, **no version data** gives an unconfirmed match for the family only,
  and it is `info`, not notified; multi-family advisory stored with
  `platform=""`.
- Firmware findings from a recorded network answer: behind stable, beta,
  scheduled, no `availableVersions`, a failed read leaves the collection
  complete.
- NVD: the three CPE shapes; a Cisco record is not overwritten.
- Settings: defaults, clamping, off means no request.
- Restart case: a sync interrupted partway leaves the stored advisories valid
  and the next run re-queries (upserts are idempotent with `merge_lists`).
- Old data: advisories and snapshots stored before this change lack the new
  fields and must read as before.
- Index and docs: `python tools/build_agent_index.py --check`, the vendor
  coverage matrix (`docs/vendor-monitoring-coverage.md`) and the Meraki doc
  updated in the same change as the code.
