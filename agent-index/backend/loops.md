# Background loops

For adding or changing a poller, collector, sync or prune job. The monitoring
loops' data flow and retention: [monitoring.md](monitoring.md).

Recipe: skill `add-background-loop`. Every poller, collector, sync and
prune job is an `async def *_loop()`; its contract is in
[app-and-auth.md](app-and-auth.md) "Startup". All:
`agent-index/generated/background-loops.md`.

- **Started** from the `lifespan` tuple, or a start/stop pair with the
  task in a module global (`notification_channels.start_dispatcher`).
- **Settings**: read `state.<NAME>_CONFIG` each pass (a PUT replaces the
  dict). Pattern: `update_ipam_sync_config_api`, `wake_ipam_sync`.
- **Waiting:** `schedule_wake.run_on_schedule` (a PUT wakes its
  `ScheduleWake`; interval and enabled read each pass); `pass_on_wake` runs
  the pass on a wake (IPAM snapshot loop).
- **Active and standby** (`deploy/DEPLOYMENT.md`, `tests/test_standby_server.py`):
  no leader; every process runs every loop, so run-once work claims:
  `claim_scheduled_run` (`run:<name>` in `auth_settings`, gap `schedule_wake.claim_gap`), hosts (`claim_poll_hosts`; fake-host sweep tests
  patch it), `SKIP LOCKED` rows (`claim_due_synthetic_probes`, `claim_due_path_tests`,
  `claim_due_cert_scans`), leases (`claim_vendor_alert_feed`, `claim_notification_outbox`).
  Trap/syslog state is restored only where `receiver_running`. `ha_health.py`
  is for device redundancy.
- **Testing:** call the pass (`_run_monitoring_poll_once`, `run_sla_cycle`).
  Loop: interval 0, the pass raises once, then `CancelledError`
  (`tests/test_ldap_recheck.py`); patching `asyncio.sleep` is process-wide.
  An entered `TestClient` starts the loops: patch `_start_jittered`.
