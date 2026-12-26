---
name: add-background-loop
description: Use when adding or changing a Plexus background loop or scheduled task - a collector, poller, sync, feed or retention job started at app start, its interval setting, its shutdown, or a test of one pass.
---

# Add or change a background loop

## Inputs

- `agent-index/backend/monitoring.md` "Background loops"; `agent-index/backend/app-and-auth.md` "Startup".
- Loops: `agent-index/generated/background-loops.md`; missing? `python tools/build_agent_index.py`.
- Code: `netcontrol/app.py` (`lifespan`), `netcontrol/task_supervision.py`,
  `netcontrol/executors.py`, `netcontrol/routes/state.py`.
- Owners: `add-monitoring-metric-or-alert` (polls, alerts), `add-db-table-or-query`
  (pruning), `add-vendor-integration`, `add-cloud-or-source-feature` (collectors),
  `fix-performance-issue`, `run-tests-locally`.

## Steps

1. Shape: `while True:` sleep, then `try:` one pass; re-raise `asyncio.CancelledError`; log
   any other error as `type(exc).__name__` or `redact_value(...)`. The pass is its own
   function (tests and run-now routes call it) and guards each source or row
   (`_ipam_sync_pass`) and each independent step (`_downsampling_loop`). Heartbeat:
   `poller_health.timed_pass`.
2. Start: add it to the tuple in `lifespan` (`_start_jittered` waits 0-30 s;
   `start_at_once` for boot passes such as `key_widening_loop`, which returns when done).
   Shutdown cancels the tuple. A loop a setting turns on or off keeps a module task with a
   start/stop pair (`start_recorder`, `stop_recorder`).
3. Any other task: `supervise_task` (a bare `asyncio.create_task(...)` fails
   `tests/test_task_supervision.py`). Event re-poll: `schedule_repoll`; a route's long job:
   `netcontrol/routes/background_jobs.py`.
4. Off the loop: `asyncio.to_thread`, `run_long_blocking`, `run_in_process`. Exception: a
   pysnmp engine is built on the loop thread; share one per device job (`device_snmp_engine`).
5. Interval: defaults, bounds, config dict and `_sanitize_*` in `state.py`, loaded in
   `_load_persisted_security_settings`, saved by an admin PUT with `db.set_auth_setting`
   (`admin_update_topology_discovery_config`). Read `state.<NAME>_CONFIG` each pass.
   Monitoring keys: `_sanitize_monitoring_config`, `src/pages/Settings/MonitoringTab.tsx`.
6. Standby servers: once per interval: `db.claim_scheduled_run`
   (`schedule_wake.claim_gap`); rows: `claim_poll_hosts` (`tests/test_standby_server.py`).
7. Host polls: due hosts from `netcontrol/poll_schedule.py`; skip hosts not
   `monitoring_mode.is_polled` and the remote half of `remote_pollers.split_remote_targets`; a
   new result key goes in `extra_result_keys()` or remote results drop it.
8. Retention: a `routes/db/` purge through `chunked_delete`, an index on the time column,
   a row in `DATA_RETENTION.md`.
9. Tests drive one pass (`run_sla_cycle`: `tests/test_sla_evaluation.py`; `prune_once`:
   `tests/test_object_changes.py`); survival: `tests/test_ldap_recheck.py`.
10. Docs: the guide in `docs/`, `CHANGELOG.md`.

Finish: `python tools/verify.py`.
