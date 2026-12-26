# Jobs, playbooks, secrets, credentials and device drivers

For the job queue, job output/streaming, `{{secret.NAME}}` resolution or
redaction, credentials/encryption, a playbook in `templates/playbooks/`, the Ansible backend, or a
Netmiko driver in `netcontrol/drivers/`, or configuration management (backups, drift, intended config,
deployments, approvals, maintenance windows). User docs: `docs/jobs.md`, `docs/writing-playbooks.md`,
`docs/secrets-providers.md`, `docs/config-backups-and-drift.md`. Grep
[routes](../generated/api-routes/README.md) for `/api/jobs` (missing? `python tools/build_agent_index.py`).

## Key files

| File | What it owns |
|---|---|
| `netcontrol/routes/jobs.py` | Launch/cancel/retry/rerun/priority/approve routes, the queue (`_process_job_queue`), job start (`_start_queued_job`), runners (`_run_job`, `_run_ansible_job`), event writer, output scrubber, WebSocket `/ws/jobs/{job_id}` |
| `routes/db/jobs.py` | `create_job`, `start_job`, `finish_job`, `cancel_job`, `add_job_event(s)`, `get_queued_jobs`, `reap_orphaned_running_jobs`, `delete_expired_jobs`, scope conditions |
| `routes/runner.py` | `BasePlaybook`, `LogEvent`, `@register_playbook`, `execute_playbook`, `HostOutcomes`, `STATUS_*` |
| `templates/playbooks/` | Built-in Python playbooks; `__init__.py` imports every non-`_` module; `_common.py` device-session plumbing |
| `routes/ansible_runner_backend.py` | `execute_ansible_playbook`, inventory build, `_DEVICE_TYPE_MAP` (Netmiko type → Ansible network_os), temp run dirs |
| `routes/secret_resolver.py` | `{{secret.NAME}}` resolution, `usable_by` rules, `SecretScrubber` |
| `netcontrol/job_inputs.py` | Typed playbook inputs (`parameters_schema` types), secret inputs, launcher permissions |
| `routes/crypto.py` | AES-256-GCM `encrypt`/`decrypt` (legacy Fernet decrypt), `derive_key`, key file |
| `netcontrol/routes/credentials.py`, `netcontrol/routes/secret_variables.py` | Credential and secret-variable CRUD |
| `netcontrol/drivers/` | Per-vendor `Driver` classes + registry |
| `netcontrol/routes/command_runs.py`, `routes/db/command_runs.py` | Command runner (`/api/command-runs`, feature `jobs`): allow-listed show commands per host, two runs compared |
| `netcontrol/routes/alert_commands.py`, `netcontrol/alert_commands.py` | An alert's show commands (`/api/monitoring/alerts/{id}/commands`): run from its page or at raise time, stored as `command_runs` with `alert_id` |
| `netcontrol/routes/playbooks.py` | Playbook CRUD, `write_playbook_file`, `sync_playbooks_from_registry`, `effective_input_schema` |

## Job lifecycle

1. `POST /api/jobs/launch` (`launch_job`): checks feature/playbook permission, object scope (all targets writable), credential access, secret-use rights; `db.create_job(...)` stores status `queued` (or `pending_approval` when the playbook needs approval; `approve`/`deny` need `jobs.approve`, a different approver). A template's text digest is pinned in `template_sha256`.
2. `_process_job_queue()` (serialised by `_queue_dispatch_lock`) starts jobs while `db.get_running_job_count() < APP_MAX_CONCURRENT_JOBS` (default 4), in queue order, skipping jobs waiting on `depends_on`, failing jobs whose dependency did not succeed.
3. `_start_queued_job`: re-validates everything against the **stored launcher** (`launched_by`): playbook still allowed, credential via `shared.require_credential_access(submitter_username=...)` then `device_login(cred)` (decrypts), managed-target address confirmation, template unchanged, secrets resolved (`resolve_secret_bodies(..., user=launcher)`), secret inputs (`job_inputs.resolve_secret_inputs`). Any failure → `_fail_queued_job` with a message that names no secret.
4. Python playbook → `_run_job` → `execute_playbook(pb_class, hosts, credentials, template_commands, dry_run, on_event, parameters=..., template_by_device_type=...)`; Ansible (`playbook["type"] == "ansible"`) → `_run_ansible_job` → `execute_ansible_playbook` (runs on the `ansible` executor pool).
5. Each event: `_JobOutputScrubber.scrub` → `_JobEventWriter.enqueue` (batched `db.add_job_events`, `APP_JOB_EVENT_BATCH_SIZE`/`APP_JOB_EVENT_FLUSH_SECONDS`) → `_broadcast_to_job_sockets`.
6. End: `db.finish_job(status, hosts_ok, hosts_failed, ...)`, `job_complete` frame, SNMP re-probe of changed hosts; the task's done-callback kicks the queue again.
7. Boot: `reap_and_resume_jobs()` fails orphaned `running` jobs and drains `queued`. Shutdown: `drain_running_jobs()` waits `APP_SHUTDOWN_JOB_GRACE_SECONDS` (15), never cancels. Retention: `delete_expired_jobs` from `_job_retention_cleanup_loop`.

Status values: `queued`, `pending_approval`, `running`, `success`, `partial`, `failed`, `cancelled`. `HostOutcomes` decides success/partial/failed from events: a host failed if any `error` event names it; finished if a `success` event contains `Finished processing`.

## Output streaming and redaction (two layers)

| Layer | Where | What |
|---|---|---|
| Secret values | `_JobOutputScrubber` (one `SecretScrubber` per job) | Masks every resolved `{{secret.*}}` value, secret input, and the credential password/enable secret, plus their encodings (`redaction_forms`: base64, URL, hex, JSON-escaped, per line), case-insensitive, also across event boundaries (`feed`/`flush`). Applied **before storing**, so stored output never holds them. Values shorter than `MIN_REDACT_LENGTH` (4) are not masked |
| Device-config secrets | `StreamRedactor` / `redact_log_events` (`netcontrol/mcp/redact.py`) | Applied **on read** for viewers without raw-config rights (`_reads_raw_output`, rule of `config_visibility`) |

- WebSocket `websocket_job`: session check (`verify_ws_session`), `jobs` feature, scope (`job_visible`), owner-or-admin, all before `accept()`; replays the last `_WS_HISTORY_REPLAY_LIMIT` (2000) lines, then live frames, then `{"type": "job_complete"}`. Full log: `GET /api/jobs/{id}/events`. Limited by `shared.LIVE_STREAMS`.
- `redact_secrets_in_text` only hides `{{secret.*}}` tokens (for logging templates), not values.

## Secrets and credentials

- `{{secret.NAME}}` (`_SECRET_RE`) resolves from `secret_variables` (encrypted value or an external secrets-provider reference). `usable_by` rule (`secret_rule`, `may_use_secret`): a secret the user may not use reads as missing. Saving text that references secrets: `require_usable_secret_references(request, texts)`.
- Entry points: `resolve_secrets(lines, redact=..., user=...)`, `resolve_secret_bodies(bodies, user=...)` (values to scrub = values substituted), `build_redaction_set`, `has_secret_references`, `extract_secret_names`, `redact_values`.
- Credentials: `password`/`secret` stored as `routes.crypto.encrypt(...)` output; read only via `shared.require_credential_access` (personal credentials strictly per owner, admin does not override; service credentials with `allow_service=True`) and `shared.device_login(cred)`. Never return decrypted values; `decrypt` raises `RuntimeError` with a user-safe message on key mismatch.
- Key: `netcontrol.key` at repo root (`APP_ENCRYPTION_KEY_FILE`). `derive_key(purpose)` for keyed hashes; never use the raw key elsewhere.

## Playbooks

- A Python playbook = `@register_playbook class X(BasePlaybook)` with `filename` (must equal the module file name), `display_name`, `description`, `tags`, `requires_template`, `parameters_schema` (types in `netcontrol/job_inputs.py`), `supports_dry_run`, optional `host_concurrency`; `async def run(self, hosts, credentials, template_commands=None, dry_run=True)` is an async generator of `LogEvent`s.
- Inside `run`: `self.run_hosts_concurrently(hosts, worker)` (bounded by `APP_PLAYBOOK_HOST_CONCURRENCY`, default 5; a raising worker fails only its host); per device `run_device_session(self, ip, hostname, device_type, credentials, work)` from `_common.py` (connect, enable, heartbeat, opt-in session log via `SESSION_INPUTS`); `session.configure(lines)`, `session.save()`; `self.commands_for_host(host, template_commands)` picks the per-device-type template variant; `get_driver(device_type)` for vendor commands. Log with `self.log_info/success/warn/error(msg, host=hostname)`; end each host with `log_success("Finished processing ...", host=...)`.
- Registration: `netcontrol/app.py` and `routes/seed.py` import `templates.playbooks`; `GET /api/playbooks` runs `sync_playbooks_from_registry()` to add DB rows for new registry entries. `BUILTIN_PLAYBOOK_FILES` can never be overwritten via the API; API-written playbooks (admin only) go through `write_playbook_file`.

Steps to add a playbook: the `add-playbook-or-driver` skill (`.claude/skills/add-playbook-or-driver/SKILL.md`).

## Device drivers (`netcontrol/drivers/`)

- `Driver` (`base.py`) is stateless: methods return commands/parse output; I/O stays in callers. Unimplemented capabilities raise `DriverCapabilityError`; unknown types get `GenericDriver` (everything raises).
- Class attrs: `device_types` (Plexus/Netmiko `hosts.device_type` strings), `vendor`, `display_name`, `cli`, `session_type` (Netmiko platform when different), `template_platform` (ntc-templates platform).
- Capabilities: NetFlow (`build_netflow_config`), config capture (`capture_running_config_command`, `capture_full_config_command`, `save_config_commands`), routes, MAC/VLAN/interfaces/neighbors parsing, SNMPv3, `show_version_command`, serial/inventory, upgrade steps. Mixins: `CiscoStyleTables`, `CiscoShowInventory`.
- `show_commands` (`netcontrol/drivers/show_commands.py`): what the command runner may send, an allow list of whole words plus named sets and `topics` (an alert's commands, `tests/test_alert_commands.py`) and `state` (a state capture's, parsed in `netcontrol/device_state.py`, `tests/test_device_state.py`; a platform with its own table layouts has its readers in `_PLATFORM_READERS` there, or its driver returns them from `state_parsers`, as `drivers/aos_switch_state.py` does, `tests/test_device_state_aos_switch.py`); `*` in an entry is one word; a new CLI driver needs one (`tests/test_command_runs.py`).
- NX-OS show tables: `netcontrol/drivers/nxos_tables.py`, shared by state captures and the NX-OS upgrade methods (`tests/test_upgrade_driver_cisco_nxos.py`). The campaign steps branch on `Driver.implements(<method>)`, not on the device type (`tests/test_upgrades_cisco_nxos.py`). vPC peers run in one unit (`_plan_pairs`, `_pair_gate`) under `_pair_held`, a database lock all processes share (`db.SessionLock`; `_pair_lock_lost` is asked right before the install), ordered by `upgrade_devices.pair_key` and `pair_state` (Upgrade EPLD, `_device_epld`: `_epld_pair_gate`, `epld_state`).
- Classic IOS upgrades (`cisco_ios.py`, `tests/test_upgrade_driver_cisco_ios.py`): a driver that implements `read_upgrade_state` boots an image file (`tests/test_upgrades_cisco_ios.py`). `_activate_image_file` stores the way back; `_verify_image_file` judges after the reload, then `_finish_on_target`.
- Registry helpers: `get_driver`, `register_driver` (duplicate device_type raises), `supports_config_capture`, `supports_cli`, `session_platform`, `registered_device_types`.
- Registered types: `cisco_ios`, `cisco_xe`, `cisco_xr`, `cisco_nxos(_ssh)`, `cisco_ftd`+`cisco_asa`, `arista_eos`, `juniper_junos`, `fortinet`, `paloalto_panos`, `aruba_aoscx`, `aruba_osswitch`/`aruba_procurve`/`hp_procurve`, `aruba_instant_on`, `netgear_prosafe`/`netgear_smart`/`netgear_ap`, `apc_ups`, `synology_dsm`.

Steps to add a driver: the `add-playbook-or-driver` skill (`.claude/skills/add-playbook-or-driver/SKILL.md`).

## Configuration management

Config backups, drift, intended config, deployments, approvals, maintenance windows. Steps: the `change-config-management` skill. User docs: `docs/config-backups-and-drift.md`, `docs/intended-config.md`, `docs/change-management.md`, `docs/deployments.md`, `docs/maintenance-windows.md`, `docs/risk-analysis.md`, `docs/validation-rules.md`.

| Piece | Code | Tables (queries) | Gate |
|---|---|---|---|
| Capture | `netcontrol/routes/device_config.py` | `config_backups` (`routes/db/topology.py`) | - |
| Backups, restore | `netcontrol/routes/config_backups.py` | `config_backup_policies`, `config_backups` | `config-backups` |
| Drift | `netcontrol/routes/config_drift.py` | `config_snapshots`, `config_baselines`, `config_drift_events`, `config_drift_event_history` (`routes/db/topology.py`) | `config-drift` |
| Intended config, remediation | `netcontrol/intended_config.py`, `netcontrol/intended_remediation.py` (no I/O), `netcontrol/routes/intended_config.py` | `config_templates`, `config_contexts`, `intended_configs`, `intended_remediation_ignores` (`routes/db/intended_config.py`) | `config-drift`; template, context and ignore-rule writes admin |
| Deployments | `netcontrol/routes/deployments.py` | `deployments`, `deployment_checkpoints`, `deployment_snapshots` (`routes/db/topology.py`) | `deployments` |
| Approvals | `netcontrol/approvals.py` | `set_deployment_approval` (`routes/db/maintenance.py`) | deployment: admin or API token; job: `jobs.approve` |
| State captures | `netcontrol/routes/state_captures.py`, `netcontrol/device_state.py` (commands, parsing, comparing, the deployment's `StateRule`) | `state_captures`, `state_capture_hosts` (`routes/db/state_captures.py`), `deployments.state_checks` | `deployments` |
| Maintenance windows | `netcontrol/routes/maintenance_windows.py` | `maintenance_windows`, `maintenance_window_scopes` (`routes/db/maintenance.py`) | `deployments` |
| Job command templates | `netcontrol/routes/templates.py` | `templates` (`routes/db/playbooks.py`) | `templates` |
| Data validation rules (object fields, not configs) | `netcontrol/data_validation.py`, `netcontrol/routes/validation_rules.py` | `validation_rules` | admin |

- **Capture.** `get_device_config` is the one SSH capture path: one capture per host at a time (`host_lock`), `max_age_seconds` reuse (`ON_DEMAND_MAX_AGE_SECONDS` for on-demand reads, 0 after a change), `AddressNotConfirmedError` before any session when the credential may not go to the address (`deferred=True` for a run on someone else's behalf). A caller with its own session (topology collection, upgrade prestage, OPNsense `backup_firewall`) calls `store_device_config`. An unchanged config only marks `checked_at`; every capture runs `sync_host_bindings`, a new row `recompare_host`. OPNsense config.xml is stored masked, the raw file encrypted beside it (`opnsense_backup_encryption`).
- **Backups.** A policy targets one inventory group; no credential means OPNsense (API) hosts only. `_config_backup_loop` (wakes every 60 s; a policy is due by its `interval_seconds`) → `_run_config_backups_once` → `_policy_credential` (re-validated against `created_by`) → `backup_host` (`deferred=True`) → `backup_host_outcome`; a failure is an `error` row. A config-change syslog or trap calls `note_config_change` → `run_config_change` (debounced, per-host cooldown) → `host_backup_policy`, backup, then `snapshot_and_analyze` when the host has a baseline. Restore needs a writable host, refuses OPNsense and drivers without CLI, pushes with `_push_backup_config` (no save), re-captures and diffs.
- **Drift.** Snapshots come from captures (`_capture_for_drift`, capture jobs, the syslog trigger). `_config_drift_check_loop` (`CONFIG_DRIFT_CHECK_CONFIG`, admin `/api/admin/config-drift`) opens no session: `_analyze_drift_for_host` diffs each baselined host's newest snapshot with its baseline (cached in `_DRIFT_DIFF_CACHE`); an unchanged diff reuses the open event. Drift raises no monitoring alert: events show on the Drift tab and beside alerts and deployments (correlation). Accepting an event makes its snapshot the baseline. Revert pushes `_build_revert_commands` with `_push_config_to_device`, then re-captures and re-analyzes; never on OPNsense.
- **Intended config.** `generate_for_hosts`: `select_template` (most specific enabled template), `merge_contexts` by weight, `build_variables`, sandboxed `Renderer`, `compare_configs` with the newest backup, `verdict`. `intended_config_loop` runs hourly and after `wake_generation()`, which every template or context write calls (`git_sources.py` too). Remediation: `generate_remediation` for `PLATFORMS` drivers only, ignore rules through RE2; `remediation_for_hosts` masks commands that carry a backup secret and flags `secrets_masked`, which `_remediation_skip` refuses to deploy.
- **Deployments.** Every creator (the API, intended remediation, lab promote) calls `plan_deployment`: status `planning`, approval flagged for a production group (`inventory_groups.environment`) of the named group or any target host, or a high or critical risk analysis. `create_deployment` refuses `commands_with_masked_secret` and binds the credential. `execute_deployment`: creator or admin, production re-check, approval gate, `evaluate_change_gate` (409 block, audited warning), credential re-validated against the creator (`_resolve_deployment_credential`), `may_send_credential` on every host before any push, `claim_deployment_for_execute` (TOCTOU). `_run_deployment_job`: pre snapshots and metric baselines → push → post capture and diff → `_run_post_deployment_verification`. Rollback diffs each pre snapshot with the current config and pushes `_build_revert_commands`. Deployment, drift capture and revert jobs (`_deployment_jobs`, `_capture_jobs`, `_revert_jobs`) and their WebSockets live in memory, not in the job queue.
- **Approvals.** Jobs and deployments share `ApprovalDecision`, `require_different_approver` (four-eyes, case-insensitive, the API token by its reserved name; admins included) and `decision_audit_detail`.
- **Maintenance windows.** `evaluate_change_gate` gates deployment execute only: an active `allow_changes` or `block_outside_window` window allows, an inactive block window blocks, an inactive warn window warns; a window without scope rows is global. `window_is_active` also marks hosts in maintenance on topology monitoring.
- **Secrets in config text** (`netcontrol/routes/config_visibility.py`): raw only for admin, API token or `config-backups.write` with write scope on the host (`sees_raw_config`); a server-side caller (no request) works on raw text. Anything returning config text (route, WebSocket, export, MCP tool) uses `mask_config_record` / `mask_config_rows` (`also=` for commands or JSON), `mask_commands` for command lists, through `mask_off_loop` (a thread above `MASK_IN_THREAD_CHARS`). Saving text read masked: `restore_masked_lines`. The UI notes masking with `SecretsMaskedNote`.
- **Gotchas.** Drift revert and deployment rollback share one `_build_revert_commands` (in `config_drift.py`). Restore uses its own `_push_backup_config`, not `_push_config_to_device`. Job command templates (`templates`; `require_usable_secret_references`; git-owned rows refused by `reject_git_owned`; per-driver variants via `resolve_template_for_device_type`) are not intended-config templates (`config_templates`, admin, Jinja2). Validation rules run on REST writes (`enforce`), not on collectors or discovery; their writes call `invalidate_rules_cache`.

## Reuse, don't rewrite

`execute_playbook`, `BasePlaybook.run_hosts_concurrently`, `_common.run_device_session`/`DeviceSession`, `shared._open_netmiko_session`, `shared._run_show_command(s)`, `shared._read_show_commands` (errors apart from output), `command_runs.plan_host` + `execute_run` (allow-listed, stored), `shared._capture_running_config`, `shared._push_config_to_device`, `device_config.get_device_config`, `shared.require_credential_access` + `device_login`, `secret_resolver.*`, `SecretScrubber`, `routes.crypto.encrypt/decrypt`, `job_inputs`, `queue_job_from_spec` (queue a job from code), `netcontrol.executors.run_long_blocking("ssh", fn, ...)`, `netcontrol/routes/background_jobs.py` (in-memory poll-style tasks that are not queue jobs).

## Gotchas

- Job-start failures are user-visible: never include secret names/values or `str(exc)` of a resolver error; use `_secret_failure`.
- Everything is re-checked at start time against the launcher as they are now; a launch-time check alone is not enough.
- Secret values shorter than 4 characters are not scrubbed; output a device transforms (hashing, wrapping) is not recognised.
- `HostOutcomes` counts only events with `host=` set: un-named `error` events do not fail a host.
- A playbook `filename` that differs from its module name breaks the DB ↔ registry link.
- `_run_job` swallows exceptions into a `failed` status; a playbook should yield `error` events rather than raise.
- Ad-hoc IP targets run as `device_type = "cisco_ios"`.
- Driver methods must not do I/O; device-type strings must match `hosts.device_type` exactly.
