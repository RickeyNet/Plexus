# Other subsystems: lookup table

Read this when a task lands in a feature that is not inventory, jobs, monitoring or
vendor integrations: AI access (MCP), ChatOps, GraphQL, sync, plugins, external
secrets, federation, lab mode, path trace/tests, IPAM/DCIM/circuits, compliance and
intended config, reports, change management, upgrade campaigns. One row per subsystem; the per-file
list is [../generated/backend-files/](../generated/backend-files/README.md); built-in FastAPI routes
and declared dependencies are in [../generated/api-routes/](../generated/api-routes/README.md).

## Key files

DCIM or Circuits changes: [change-dcim-or-circuits](../../.claude/skills/change-dcim-or-circuits/SKILL.md).
Use the [feature lookup](../generated/feature-lookup.md) for IPAM or for DCIM rack placement, cable traces,
and circuit A/Z terminations. It links the UI, handler, backend rules and candidate tests.

| Subsystem | Purpose | Entry files | DB module | Doc |
|---|---|---|---|---|
| MCP (AI access) | Read-only AI access at `/mcp` over Model Context Protocol, bearer tokens | `netcontrol/mcp/server.py` (`build_mcp_app`), `dispatch.py` (`call_tool`), `registry.py` (`register`, `load_tools`), `auth.py`, `redact.py`, `tools/*.py`; admin API `netcontrol/routes/mcp_tokens.py` | `routes/db/mcp_tokens.py` | `docs/ai-access.md` |
| ChatOps | `/plexus` commands from Slack, Webex, Teams, Matrix/Session relays; alert Acknowledge buttons | `netcontrol/chatops/` (`signatures`, `commands`, `dispatcher`, `adapters`, `bots`, `notify`), `netcontrol/routes/chatops.py` | `routes/db/chatops.py` | `docs/chatops.md` |
| GraphQL | Read-only query API `/api/graphql` (strawberry) | `netcontrol/graphql_api/` (`schema`, `models`, `context`, `limits`, `settings`), `netcontrol/routes/graphql.py` | none: reads through the `routes.database` facade | `docs/graphql-api.md` |
| Sync framework | Diff/plan/apply against NetBox, Nautobot, ServiceNow CMDB | `netcontrol/sync/` (`models`, `engine`, `adapters/`, `transport`, `runner.sync_jobs_loop`), `netcontrol/routes/sync.py` | `routes/db/sync.py` | `docs/sync-framework.md` |
| Plugins | Third-party packages add routes, tables, nav, declarative pages, background work | `netcontrol/plugins/` (`base.PlexusPlugin`, `registry`), `netcontrol/routes/plugins.py`; example `examples/plexus_plugin_example/` (entry point group `plexus.plugins`) | plugin's own migrations, tracked in `plugin_schema_migrations` (`routes/migrations/runner.py`) | `docs/plugin-development.md` |
| Secrets providers | Credentials / secret variables that reference Vault, AWS Secrets Manager, Azure Key Vault | `netcontrol/secrets_providers/` (`service`, `base`, `vault`, `aws`, `azure`), `netcontrol/routes/secrets_providers.py` | `routes/db/secrets_providers.py` | `docs/secrets-providers.md` |
| Federation | Register peer Plexus instances, pull aggregate data, federated overview | `netcontrol/routes/federation.py` (`federation_sync_loop`) | inline SQL in the route module (`federation_peers`, `federation_snapshots`) | `docs/federation.md` |
| Lab mode | Digital twin: config-plane simulation, containerlab runtime, multi-node topologies, drift from twin | `netcontrol/routes/lab.py`, `lab_runtime.py`, `lab_topology.py`, `lab_drift.py` (`lab_drift_scheduler_loop`); `netcontrol/lab_images.py`, `lab_mgmt_subnet.py` | `routes/db/lab.py` | `docs/lab-mode.md` |
| Path trace | Hop-by-hop policy/NAT/route walk of a flow over the merged map; reachability sweep | `netcontrol/integrations/pathtrace/` (`engine.Tracer`, `inventory`, `platforms`, `*_config.py` readers, `cloud`, `sweep`); routes `/api/topology/path`, `/api/topology/reachability` in `netcontrol/routes/meraki_topology.py` | none: stored snapshots + inventory | `docs/path-trace.md` |
| Path tests | Scheduled unprivileged traceroutes from the server, path-change/latency alerts | `netcontrol/path_tests.py` (stdlib only), `netcontrol/routes/path_tests.py` (`path_test_loop`) | `routes/db/path_tests.py` | `docs/path-tests.md` |
| IPAM | Subnets/prefixes/IPs, namespaces, VRFs/VLANs, external IPAM sync and push | `netcontrol/routes/ipam.py`, `ipam_model.py`, `ipam_adapters.py`, `ipam_push.py`, `ipam_reconciliation.py`; `netcontrol/ipam_model.py`, `ipam_export.py`, `prefix_index.py` | `routes/db/ipam.py`, `routes/db/ipam_model.py` | `docs/ipam.md`, `docs/vrfs-and-vlans.md` |
| DCIM | Racks, placement, ports, modules, power, cables and traces | `netcontrol/dcim.py` (pure rules), `netcontrol/routes/dcim.py` | `routes/db/dcim.py`, `routes/db/dcim_cables.py` | `docs/dcim.md` |
| Circuits | Providers, circuit types, circuits with A/Z terminations | `netcontrol/circuits.py` (rules), `netcontrol/routes/circuits.py` | `routes/db/circuits.py` | `docs/circuits.md` |
| Compliance | Profiles, assignments, scheduled scans, fixing findings | `netcontrol/routes/compliance.py` (`_compliance_check_loop`), `routes/builtin_compliance_profiles.py`; fixes: `netcontrol/routes/compliance_remediation.py` (`apply_rule_fix`), `netcontrol/compliance_guidance.py`, `routes/builtin_compliance_guidance.py`; export (host, and the parts the Meraki export shares): `netcontrol/compliance_report.py`; Meraki: `netcontrol/routes/meraki_compliance.py`, `integrations/meraki/compliance.py` | `routes/db/topology.py` (compliance_*), `routes/db/meraki_compliance.py` | `docs/compliance.md`, `docs/meraki-compliance.md` |
| Intended config | Jinja2 templates + config contexts -> intended config, diff vs newest backup, remediation | `netcontrol/intended_config.py`, `intended_remediation.py`, `netcontrol/routes/intended_config.py` (`intended_config_loop`) | `routes/db/intended_config.py` | `docs/intended-config.md` |
| Reports | Availability/compliance/utilization reports, CSV export, schedules | `netcontrol/routes/reporting.py` (`_report_scheduler_loop`), `netcontrol/routes/export_templates.py` | `routes/db/reporting.py` | `docs/reports.md`, `docs/export-templates.md` |
| Change management | Risk analysis -> approval -> deployment (checkpoints, rollback) inside maintenance windows | `netcontrol/routes/risk_analysis.py`, `deployments.py`, `maintenance_windows.py`; `netcontrol/approvals.py` (shared four-eyes rules) | `routes/db/topology.py` (risk_*, deployment_*), `routes/db/maintenance.py` | `docs/change-management.md`, `docs/risk-analysis.md`, `docs/deployments.md`, `docs/maintenance-windows.md` |
| Upgrade campaigns | Image catalogue, IOS-XE (and APC UPS) firmware campaigns: prestage, transfer, activate, verify, scheduled reloads; recipe: the `extend-upgrade-campaign` skill | `netcontrol/routes/upgrades.py` **[large: ~6k lines]** (`_run_phase`, gates, `_start_scheduled_phase`); `upgrade_*`/`parse_*` methods in `netcontrol/drivers/cisco_xe.py`; page `src/pages/Upgrades/`; tests `tests/test_upgrades_*.py` | `routes/db/baselines.py` (upgrade_*) | `docs/upgrade-tool-guide.md` |

## Gotchas, one per subsystem

| Subsystem | Gotcha |
|---|---|
| MCP | Off by default: `/mcp` answers 404 until enabled; only `plx_mcp_` bearer tokens work (no session cookie, no `APP_API_TOKEN`); requests with a foreign `Origin` get 403. A new tool registers at import in `netcontrol/mcp/tools/` with a `category` from `CATEGORIES`; handlers return plain data and let `dispatch.call_tool` mask, cap and audit. No write tools. |
| ChatOps | Command handlers reuse the MCP query tools: add data access there, not in `chatops/commands.py`. Inbound paths are webhook paths (no session, no CSRF): the platform signature is checked before the body is used. |
| GraphQL | Queries only (mutations/subscriptions refused); per-field access follows the REST feature and object scope (`object_scope.graphql_features`); depth/alias/cost limits in `limits.py`. GET serves GraphiQL only when the setting is on and never runs a query. |
| Sync | One run per job at a time; credentials are decrypted only in `runner.run_job`. `sync/transport.py` is the guarded HTTP client the IPAM/DHCP adapters also use: reuse it. Import-direction jobs need the write rights of the records they write. |
| Plugins | Only names in `PLEXUS_PLUGINS` are imported; others show `disabled`. Pages are declarative JSON (no plugin JS in the origin). Plugin routes sit under `/api/plugins/<name>` with feature `plugin:<name>` and answer 503 until `active`. |
| Secrets providers | Resolution happens only at the choke points `service.materialize_credential` (via `routes.db.credentials.get_credential_raw`) and `secret_variable_plaintext` (via `routes/secret_resolver.py`); a failed lookup yields a `crypto.unavailable` stand-in that raises at `decrypt`, not at load. |
| Federation | No `routes/db/` module: SQL lives in `netcontrol/routes/federation.py`. Peer tokens are admin-equivalent remotely: changing a peer's destination requires resending the token (`secret_fields.refuse_secret_reuse`); all calls via `outbound_http.send_request`. |
| Lab mode | containerlab/Docker are optional: runtime endpoints report `unavailable`. Non-admins may deploy only images in the admin allowlist (empty by default) and only a management subnet that passes `lab_mgmt_subnet`. |
| Path trace | Data comes from the `forwarding` block each normaliser writes (schema: `integrations/meraki/forwarding.py`) and from per-platform config readers for inventory hosts (`pathtrace/platforms.py`); a new vendor without `forwarding` is a black box to the tracer. |
| Path tests | Create/change/run is admin only; targets pass `net_guard.validate_outbound_host` at save and before each run. Alerts go through `topology_availability.deliver_alert`. |
| IPAM | `ipam_model` routers must be registered before the IPAM router, whose greedy `/api/ipam/subnets/{subnet:path}` would shadow them (`netcontrol/app.py`). IPAM writes are admin only. |
| DCIM | Every device is full depth (occupies both faces); placements lock the rack row in the write transaction. Rules live once in `netcontrol/dcim.py`. |
| Circuits | A termination ends at a site or a provider network, never both; writes are change-tracked (`tracks_changes`) so webhooks and the change log see them. |
| Compliance | Storage lives in `routes/db/topology.py`, not a `compliance` module; every fix push (single or bulk) goes through `apply_rule_fix`, and edited fix commands need `deployments.write`; Meraki compliance is a separate pipeline that can reuse payloads cached by a collection (`payload_cache`). |
| Intended config | Rendering is a sandboxed, bounded Jinja2 (`intended_config.Renderer`); compare/remediation use indentation trees (`compare_configs`), not line diffs. |
| Reports | Scope follows `group_id`/`host_id` in the report parameters; a report with neither is unrestricted-only, and IPAM reports are refused to scoped callers. |
| Change management | There is no "change" record: a change is a risk analysis plus a deployment. Maintenance windows gate deployment execution only, not jobs or alerts. The requester cannot approve their own request (`approvals.py`). |
| Upgrade campaigns | Gates read through `_read_upgrade_show` before any install or reload command; an existing gate warns and continues on an unrecognised reply, a new one must refuse. Writes (edit, run, cancel, delete) are creator or admin (`_require_campaign`), the team reads. Scheduled phases resolve the credential at run time. |

## Reuse, don't rewrite

- Outbound HTTP with SSRF guard: `netcontrol/routes/outbound_http.py`; host checks: `netcontrol/routes/net_guard.py`.
- Secret masking in any outbound payload: `netcontrol/mcp/redact.redact_value`.
- Secret fields that must be re-sent when the destination changes: `netcontrol/secret_fields.py`.
- Object scope checks for every new route: `netcontrol/object_scope.py` (see [app-and-auth.md](app-and-auth.md)).
- Background loops: register in the loop tuple of `netcontrol/app.py` (see [app-and-auth.md](app-and-auth.md) and [jobs-and-playbooks.md](jobs-and-playbooks.md)).

Related: [integrations.md](integrations.md), [monitoring.md](monitoring.md),
[database.md](database.md), [../testing-and-ci.md](../testing-and-ci.md).
