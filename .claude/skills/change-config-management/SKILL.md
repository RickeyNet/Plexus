---
name: change-config-management
description: Use when changing Plexus configuration management - config backups, restore or capture, drift baselines, snapshots, events or revert, intended config templates, contexts or remediation, deployments and rollback, change approvals, maintenance windows, job command templates or data validation rules.
---

# Change configuration management

## Inputs

- `agent-index/backend/jobs-and-playbooks.md` "Configuration management": flow, gates, gotchas, user docs (`agent-index/generated/sections/backend-jobs-and-playbooks.md`).
- Rules: `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`, `netcontrol/static/frontend/CLAUDE.md`.

## Steps

1. Read device config only via `get_device_config` (own session: `store_device_config`); `deferred=True` for a run on someone else's behalf.
2. Config text leaving the server (route, WebSocket, export, MCP) uses `config_visibility.py`: `mask_config_record`, `mask_config_rows`, `mask_commands`, `mask_off_loop`. Saving masked text: `restore_masked_lines`; refuse pushing `commands_with_masked_secret`. Never push to OPNsense.
3. Push with `_push_config_to_device` under `device_op_semaphore`; credential via `require_credential_access` (the creator's for scheduled or delegated runs), then `may_send_credential` on every host before any push.
4. A new way to create a change calls `plan_deployment` (production and risk approval). Keep execute's order: approval, `evaluate_change_gate`, `claim_deployment_for_execute`. Approvals use `require_different_approver`.
5. Drift compares stored text (`_analyze_drift_for_host`); a new snapshot source calls `snapshot_and_analyze`. Revert and rollback share `_build_revert_commands` (`config_drift.py`).
6. Intended rules stay I/O-free (`netcontrol/intended_config.py`, `netcontrol/intended_remediation.py`); a remediation platform goes in `PLATFORMS`; a template or context write calls `wake_generation()`.
7. Gates: `config-backups`, `config-drift` (intended too), `deployments` (windows too), `templates`; raw config `config-backups.write`; intended templates, contexts, ignore rules and validation rules admin; object scope `@scoped`. Endpoint: add-api-endpoint skill; query: add-db-table-or-query skill; capture commands: add-playbook-or-driver skill; loop: add-background-loop skill; UI: change-existing-ui skill; slow: fix-performance-issue skill.
8. Tests (invented hosts, 192.0.2.0/24): `tests/test_device_config.py`, `test_config_backups_api.py`, `test_config_drift.py`, `test_config_text_readers_masking.py`, `test_object_scope_config_api.py`, `test_intended_config_api.py`, `test_intended_remediation.py`, `test_deployment_approval.py`, `test_deployment_toctou.py`, `test_deployment_commands_masking.py`, `test_maintenance_windows.py`, `test_job_approvals.py`, `test_validation_rules.py`; vitest in `src/pages/Configuration/`, `src/pages/Deployments/`.
9. Docs: the guide's user docs, `CHANGELOG.md` (write-user-docs skill, write-changelog-entry skill).

Finish: `python tools/verify.py` (it rebuilds the agent index).
