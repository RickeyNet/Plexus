---
name: add-cloud-or-source-feature
description: Use when adding or fixing a Plexus AWS, Azure or GCP account feature (discovery, sign-in, managed services, path trace or egress, availability, cloud traffic metrics) or the Sources setup flow (Add source, guided setup and device import, secret fields, stored API key errors).
---

# Add a cloud account or Sources setup feature

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/integrations.md`: "Key files", "Gotchas"
  (`agent-index/generated/sections/backend-integrations.md`).
- Rules: `netcontrol/integrations/CLAUDE.md`. Doc: `docs/cloud-visibility.md`.
- Code: `netcontrol/routes/cloud_collectors.py`, `cloud_visibility.py`,
  `netcontrol/cloud_sdk.py`, `netcontrol/integrations/aws/` (`azure/`, `gcp/`).

New vendor package or generic collection: the `add-vendor-integration` skill.

## A cloud feature

1. SDK calls go in `cloud_collectors.py`; `collect.py` reshapes them,
   `normalize.py` builds the map, `sample.py` gets invented rows.
2. Import the SDK inside the function; on `ImportError` raise
   `CloudCollectorUnavailable`. List its module in `_PROVIDER_DEPENDENCIES`
   (`liveUnavailableReason` disables live actions). See `INSTALL_CLOUD_SDKS`.
3. Errors: a `CloudCollectorError` with `user_message` from fixed text,
   section and region names and `provider_error_detail`. Never a credential.
4. An optional section that fails is skipped, its note naming the
   permission (`skipped_note`); failed sections: `_partial_discovery_error`.
5. Accounts tab outcomes: `discoverOutcome`, `AccountsTab.tsx`.
6. Path trace: `pathtrace/services.py`, `pathtrace/cloud.py` (the
   `extend-topology-or-pathtrace` skill). Availability: `cloud_services.py`.
   Egress: `cato/egress_check.py`. Metrics: `cloud_metric_pullers.py`.
7. Demo accounts carry `SAMPLE_AWS_AUTH_TYPE`; scheduled discovery skips
   them. Samples use private ranges on purpose; tests assert them.

## The Sources setup flow

1. `addSourceOptions.ts` feeds `AddSourceDialog.tsx` and Topology's menu;
   `AddSourceProvider.tsx` opens it app-wide; clouds go to `CLOUD_ACCOUNTS_PATH`.
2. Guided setup: `SourceSetupModal.tsx`, `sourceSetup.ts`,
   `ImportDevicesStep.tsx`; backend `source_import.py` over pure
   `inventory_import.py`. Nothing is imported before Import.
3. Show/Hide in `SourceFormModal.tsx` shows only typed text.
4. A key that cannot be decrypted reads as ""; name it with
   `missing_source_api_key_reason`. Cloud `_cloud_auth_decrypt` lacks this.

## Tests and docs

1. `tests/test_cloud_collectors.py` fakes SDKs (`_FakeClient`,
   `_ClientError`); real `botocore` only behind `pytest.importorskip`.
2. `tests/test_<provider>_topology.py` from `sample.py`;
   `tests/test_source_import.py`; `sourceSetup.test.ts`.
3. Update `docs/<provider>-topology.md`, the cloud rows of
   `docs/vendor-monitoring-coverage.md`, CHANGELOG.

Finish: `python tools/verify.py` (it rebuilds the agent index).
