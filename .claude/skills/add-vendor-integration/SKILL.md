---
name: add-vendor-integration
description: Use when adding a Plexus vendor API integration (a new netcontrol/integrations/<vendor>/ package) or adding a field, status or version to an existing vendor's collection, topology, availability or software tracking, or renaming a provider key.
---

# Add a vendor integration, or a field to one

## Inputs

- `agent-index/backend/integrations.md`: "Package shape", "Data flow",
  "Software tracking", "Vendor Monitoring Parity Standard: checklist".
- Rules: `netcontrol/integrations/CLAUDE.md` (parity standard).
- Code: `http_common.py`, `netcontrol/routes/meraki_topology.py`.

## A new vendor

1. Create `netcontrol/integrations/<vendor>/`:
   - `client.py`: `http_common.validate_https_host`, `RequestPacer`,
     `retry_delay`, `guard_api_host`; raise `<Vendor>ApiError` with `detail`.
   - `collector.py`: raw payloads, a `progress` callback.
   - `normalize.py`: `build_snapshot(raw, inventory)`, shared format; reuse
     Meraki's `_STATUS_RANK` and uplink words.
   - `sample.py`: invented data, documentation IP ranges.
   - `forwarding.py` if Path Mode traces through it.
2. Wire it in `meraki_topology.py`: `PROVIDER_*`, `PROVIDERS`,
   `PROVIDERS_TEXT`, `_SNAPSHOT_BUILDERS`, `_collect_<vendor>`,
   `_validate_<vendor>`, `_<vendor>_error_message` + an `except` in
   `_run_build`, `_clean_base_url`/`_check_secret`/`_options_for`, and a sample
   builder (`/api/sources/sample`).
3. Availability: sites with own status in `_SITE_PROVIDERS`
   (`availability.py`, `entity_dependencies.py`); `_edge_type`; `PROVIDER_LABELS`; `_TOPOLOGY_PROVIDER_RE`.
4. Software: a `PLATFORMS` key, `snapshot_platform`, `snapshot_devices`
   allow-list; an advisory source or a documented gap.
5. Import: `inventory_import.py` prefixes and notes; `meraki/unified.py` source label.
6. Frontend: source form configs in `src/pages/Topology/`.
7. Tests from `sample.py` (no SDK, no network); a docs page,
   `docs_catalog.py`; a row in `docs/vendor-monitoring-coverage.md`; CHANGELOG.

## A field on an existing vendor

1. Read it in `collector.py` into `raw`. A failed optional read appends to
   `raw["errors"]` (Cato's `client.error_entry`), never fails the build.
2. Add an invented value to `sample.py`.
3. Show it in `normalize.py`: a kv row in node `sections`, a node or edge
   attribute, `metrics` or a `forwarding` entry.
4. A state maps to the shared up/down/degraded/unknown words; a version uses
   a `VERSION_ROW_KEYS` row name.
5. Extend `tests/test_<vendor>_topology.py`; the coverage matrix if a
   capability changed.

Deployed databases hold provider keys and alert type names. Rename one only
like `routes/migrations/0070_rename_anyconnect_provider_to_fmc.py`:
add the old key to `LEGACY_PROVIDERS` in `netcontrol/integrations/provider_keys.py`,
read stored keys with its `provider_key` (`agent-index/operations.md`,
"Outside consumers").

Finish: `python tools/verify.py` (it rebuilds the agent index). Report whether
the vendor reaches availability, SLA evaluation, version tracking and
advisories as Cisco does.
