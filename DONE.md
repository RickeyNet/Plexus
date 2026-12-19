# Done

Completed items moved out of `TODO.md`, under their original headings.
Open work stays in `TODO.md`.

# Company-Readiness Plan (3 Weeks)

## Week 1: Baseline Quality & Installability
- [x] Dependencies: add pinned requirements (`requirements.txt`, `requirements-lock.txt`); choose pip; add `.env.example` with config keys.
- [x] Tooling: add `ruff` (lint/format), `mypy`, and `pre-commit` hooks (ruff, mypy, trailing whitespace).
- [x] CI: GitHub Actions pipeline running lint + type check + tests on push/PR.
- [x] Docs: expand README with quickstart and how to run dev server/CLI + Docker.

## Week 2: Reliability, Security, and UX
- [x] Error handling/logging: standardize logging with redaction; normalize API/CLI error responses and exit codes.
- [x] Config validation: startup checks for required env vars/credentials; fail fast with clear messages.
- [x] UX: add dry-run and diff view for conversions; ensure downloadable artifacts and timestamped backups.
- Maintenance follow-up is tracked in the private security workspace.
- [x] Observability: emit counters for conversion success/failure and timings; add health endpoint for web app.

## Week 3: Deployability, Docs, and Governance
- [x] Packaging: add Dockerfile and docker-compose (app + backing services) with healthcheck; env-based config.
- [x] Versioning/release: adopt semantic versioning; add `--version` flag; start CHANGELOG; tag first internal release.
- [x] Operator docs: runbook (upload config, review diff, apply), rollback steps, FAQ for mismatch causes.
- [x] Performance/scale: test large configs; document limits; add timeouts/retries on device/API calls.
- [x] Compliance: pick a license; document data handling/retention for configs (storage location and duration).

## Week 4: Security Hardening
- [x] Enforce first-login password reset for default admin account; block privileged operations until password is rotated.
- [x] Add `APP_ALLOW_SELF_REGISTER` (default `false` in production) and gate `/api/auth/register` behind explicit opt-in.
- [x] Harden playbook file writes with filename allowlist, path normalization, and extension enforcement.
- [x] Add CSRF protection for cookie-authenticated API calls; keep token-auth workflows compatible.

## Week 5: Reliability and Observability
- [x] Add bounded concurrency controls for jobs.
- [x] Replace remaining `print()` statements with structured logger events and consistent redaction.
- [x] Add request/job correlation IDs in logs and API responses for traceability.
- [x] Add audit events for auth changes, playbook CRUD actions, and import/deploy operations.

## Week 6: Test Depth, CI/CD, and Ops Readiness
- [x] Add integration tests for protected API behavior when `APP_REQUIRE_API_TOKEN=true`.
- [x] Add tests for playbook filename/path sanitization edge cases and malicious input attempts.
- [x] Add end-to-end smoke tests for convert -> diff -> import workflow with artifact validation.
- [x] Enforce minimum test coverage threshold in CI and fail on critical-module regression.
- [x] Add CI security gates (`pip-audit`, `bandit`, optional CodeQL) and publish SBOM artifacts for releases.
- [x] Add release automation to validate changelog/version consistency and publish container images.
- [x] Refine README setup steps (`.venv` consistency, run commands) and add incident-response runbook scenarios.

## UI/UX Modernization
- [x] Sidebar navigation: collapsible icon+label sidebar replacing top navbar.
- [x] Glassmorphism cards: translucent backdrop-blur on cards, modals, and panels.
- [x] Animated gradient background: floating orbs using theme colors on app and login screens.
- [x] Neon glow accents & gradient borders: glowing hover states, active indicators, and button halos.
- [x] Modern typography: Inter for body text, JetBrains Mono for code blocks.
- [x] Micro-interactions & motion: skeleton loaders, animated stat counters, staggered card entrances.
- [x] 3D perspective card tilt: CSS perspective hover effect on cards.
- [x] Dashboard visual upgrades: ring charts, pulse dots on running status, activity timeline.
- [x] Spacing & visual hierarchy: gradient text headings, better rhythm, section dividers.
- [x] Animated login screen: particle background, card slide-in, logo pulse.
- [x] Toast notifications: slide-in toasts replacing inline error/success banners.
- [x] Keyboard shortcuts: Ctrl+K page switcher, Esc modal close, / to focus search.
- [x] Breadcrumb / page title bar: top bar with current page name and breadcrumb trail.
- [x] Custom scrollbar styling: thin themed scrollbars matching color palette.
- [x] Empty state illustrations: SVG illustrations with call-to-action on empty pages.
- [x] Responsive sidebar overlay: mobile hamburger toggle with slide-in overlay + backdrop.

## UI/UX Improvement Backlog (Post-Modernization)
- [x] Optimize Inventory load path: remove N+1 group->hosts requests by using a single inventory payload with embedded hosts.
- [x] Add page-level data cache + stale-while-revalidate behavior so nav switches feel instant and avoid full refetch every time.
- [x] Add page-level search/filter/sort controls for Inventory, Playbooks, Jobs, Templates, and Credentials.
- [x] Reduce visual weight on Templates list (snippet/preview by default, full content on expand/edit).
- [x] Improve Jobs scanability with sticky filters (status/date/dry-run) and denser list/table view.
- [x] Add reduced-motion/performance mode for blur-heavy and infinite animations.
- [x] Improve modal accessibility (dialog semantics, focus trap, focus return, keyboard-only flow).
- [x] Add URL/deep-link support for internal pages (hash or pushState) so refresh/back keeps context.
- [x] Improve first paint by reducing remote font dependency (self-host or robust fallback stack).

## Week 7: PostgreSQL Optional Deployment (VM/Prod Focus)
- [x] Add dual-backend database abstraction (`sqlite` + `postgres`) while preserving existing `routes.database` API surface.
- [x] Add PostgreSQL schema bootstrap + migration-safe startup path (remove SQLite-specific assumptions for Postgres mode).
- [x] Add Docker Compose PostgreSQL service and env-based backend selection.
- [x] Add SQLite -> PostgreSQL migration utility with dry-run and parity verification.
- [x] Add CI matrix coverage for SQLite and PostgreSQL backends on critical API/database tests.
- [x] Update README and operator runbook for PostgreSQL deployment and backup/restore procedures.

## Week 8-10: Network Management Platform Maturity

### Now (Core Platform)
- [x] Add device discovery + continuous inventory sync (TCP reachability + SSH banner enrichment, inventory reconcile API, scheduled profile-based sync loop, and Inventory UI scan/sync controls; deeper SNMP/API enrichment pending).
- [x] Build topology visualization (L2/L3 neighbors, routing relationships, path view).
- [x] Add config drift detection against intended state with historical diffs.
- [x] Add scheduled configuration backup policies with restore validation checks.
- [x] Add golden templates/compliance profiles with continuous compliance scans.
- [x] Add pre-change risk analysis and impact simulation for policy/route/NAT changes.
- [x] Add maintenance windows and approval gates for production changes.
- [x] Add rollback orchestration with pre/post deployment checkpoints.

### Next (Operations and Observability)
- [x] Add real-time monitoring (interfaces, CPU/memory, VPN health, route churn).
- [x] Add alerting engine with threshold/anomaly rules, dedup, suppression, escalation.
- [x] Add SLA dashboards (uptime, latency, jitter, packet loss, MTTR, MTTD).
- [x] Improve job orchestration UX (queue visibility, priority, dependencies, resume/cancel).

### Metrics Engine (Prometheus Parity) -- Phase 1 Complete
- [x] Add multi-vendor OID registry with HOST-RESOURCES-MIB fallback (Cisco, Juniper, Arista, Fortinet, Palo Alto, generic).
- [x] Add per-interface time-series storage with rate calculation and counter-wrap handling.
- [x] Add flexible metric_samples table (Prometheus-style gauge model with labels).
- [x] Add 3-tier data downsampling engine (raw 48h → hourly 30d → daily 365d with min/avg/max/p95).
- [x] Add structured metrics query API with auto-resolution (`/api/metrics/query`).
- [x] Add SNMP trap and syslog UDP receivers with host correlation.

### Dashboarding & Visualization (Grafana Parity)
- [x] Adopt a charting library (ECharts or Chart.js) for line, bar, gauge, heatmap, and table panels.
- [x] Add per-device detail page with CPU/memory graphs, interface utilization, alert history, compliance status.
- [x] Add global time range selector (1h / 6h / 24h / 7d / 30d / custom) for all metric views.
- [x] Add user-defined dashboards with configurable panels (metric query + chart type + grid position).
- [x] Add dashboard template variables ($group, $host) with dropdown selectors for filtering all panels.
- [x] Add annotation support to overlay deployment/config change events on metric charts.

### Network Monitoring Breadth (LibreNMS Parity)
- [x] Add per-port utilization graphs with historical in/out bps time-series.
- [x] Add availability tracking with up/down state transitions and uptime % calculation.
- [x] Add topology weathermap (color edges green → yellow → red by utilization %).
- [x] Add custom SNMP OID profiles (user-defined OID → metric mappings with vendor defaults).
- [x] Add syslog integration (correlate syslog source IP → device, display in device detail page).
- [x] Add reporting and export (availability, compliance reports with CSV export).

### Closed-Loop Differentiation (Unique to Plexus)
- [x] Add correlation views linking config changes → metric anomalies → alerts → rollbacks.
- [x] Add deployment annotations on metric charts (auto-annotate when deployments execute).
- [x] Add post-change automated verification with success criteria and health checks.
- [x] Add capacity planning trends (bandwidth, policy scale, route table growth).

### Cacti Parity (Graphing & Data Collection Engine)
- [x] Add graph template system (reusable chart definitions that auto-apply to devices by type/metric).
- [x] Add auto-graph creation on device add/discovery (auto-create graphs for all interfaces and standard metrics).
- [x] Add host templates mapping device types to sets of graph templates for automatic provisioning.
- [x] Add per-device and per-data-source configurable poll intervals (30s, 1m, 5m per OID group).
- [x] Add SNMP table walking with auto-discovery of interfaces as independent data sources.
- [x] Add calculated data sources / CDEFs (95th percentile billing, in+out totals, averages, custom expressions).
- [x] Add graph tree hierarchical navigation (Site → Device → Interface with user-scoped permissions).
- [x] Add live bandwidth utilization overlay on topology weathermap links.
- [x] Add graph image export (PNG/SVG direct URLs for embedding in wikis, emails, NOC screens).
- [x] Add MacTrack-style MAC/ARP/port tracking for endpoint location.
- [x] Add NetFlow/sFlow/IPFIX collection and traffic analysis.
  - [x] Initial foundation: `netcontrol/routes/flow_collector.py` with NetFlow v5 + v9/IPFIX template-based parsers, UDP listener, batched buffer flush, hourly aggregation, REST endpoints (`/api/flows/top-talkers|top-applications|top-conversations|timeline|status`, `/api/admin/flows/{start,stop}`), `flow_records` + `flow_summaries` tables (`routes/database.py:1164`), DB helpers, and router mounted in `app.py`.
  - [x] Phase A - wire collector lifecycle: gated by `APP_NETFLOW_ENABLED` (default `false`), `start_flow_collector()` called from `lifespan()` on `APP_NETFLOW_PORT` (default 2055) with retention/aggregation interval from `APP_FLOW_RETENTION_HOURS` + `APP_FLOW_AGGREGATION_INTERVAL_SECONDS`; new `flow_aggregation_loop()` helper in `flow_collector.py` runs `flow_aggregation_cycle()` on the configured cadence (floor 60s) and is created/cancelled alongside the other scheduler tasks; `stop_flow_collector()` runs in shutdown finally. `.env.example` updated with NetFlow keys. Docker UDP/2055 + UDP/6343 ports and UFW/DOCKER-USER rules were already in place in `docker-compose.yml` and `deploy/DEPLOYMENT.md`.
  - [x] Phase B - exporter→host resolution: in-memory `_exporter_cache: dict[str, int]` in `flow_collector.py` populated from `hosts.ip_address` via `db.get_exporter_host_map()` at `start_flow_collector()` and refreshed from `inventory.py` add/update/remove/bulk-delete and discovery sync via `_notify_flow_collector_host_changed()` → `flow_collector.on_host_changed()`; `datagram_received` now resolves `host_id` from the cache so per-device flow queries actually return rows. New `flow_exporters` table (migration 0036 + canonical SCHEMA) with `(exporter_ip, flow_type)` unique key, upserted on every packet by `_record_exporter_packet()` → `db.upsert_flow_exporter()` (atomic `ON CONFLICT … DO UPDATE` increments `packets_received`, refreshes `last_seen`/`last_record_at`, and resyncs `host_id` so freshly-added inventory hosts get linked without a restart). New `GET /api/flows/exporters` returns the joined exporter list with hostname, packet counters, sampling rate, first/last seen, plus the live cache size.
  - [x] Phase C - sFlow v5 parser: `parse_sflow(data, addr)` in `flow_collector.py` decodes the v5 datagram header (IPv4/IPv6 agent address, sub-agent, sequence, num_samples), iterates samples, and for `flow_sample`/`expanded_flow_sample` walks each `flow_record`; `flow_data_format=raw_packet_header` (the common case) routes into `_decode_raw_packet_header()` which strips 802.1Q/QinQ tags, validates IPv4, and pulls src/dst IP+port+protocol off TCP/UDP into the same dict shape used by NetFlow. Counter samples are accepted (not parsed into flow_records) so devices that send mixed sample types don't error out. `_FlowCollectorProtocol` now takes a `mode="netflow"|"sflow"` flag and `start_flow_collector(port, sflow_port=...)` opens a second `create_datagram_endpoint` on the sFlow port; sFlow bind failure is logged but doesn't abort NetFlow startup. `bytes`/`packets` are scaled by the observed sampling_rate (frame_length × rate) so top-talker math is consistent with NetFlow. Sampling rate is captured per `(exporter_ip, source_id)` and surfaced into `flow_exporters.sampling_rate` via `_record_exporter_packet()` so the UI can show "this device is sampling 1:1024". `/api/flows/status` now returns `sflow_port`/`sflow_running`; `/api/admin/flows/start` accepts an optional `sflow_port` query param. `app.py` reads `APP_SFLOW_PORT` (set to `0` to disable) and passes it into `start_flow_collector()`.
  - [x] Phase D - config surface: NetFlow toggle/ports/retention now persist in the `auth_settings` table under the key `flow_collector` (sanitized by `state._sanitize_flow_collector_config`). `_load_persisted_security_settings()` reads the row at boot and, on first boot only, seeds it from the legacy `APP_NETFLOW_*` env vars via `_flow_collector_seed_from_env()` so existing deployments keep working without UI clicks. Lifespan no longer reads env vars directly - it consults the persisted `FLOW_COLLECTOR_CONFIG`. New `GET/PUT /api/admin/flows/config` round-trips `{enabled, netflow_port, sflow_port, retention_hours, summary_retention_days, aggregation_interval_seconds}` plus read-only `netflow_running`/`sflow_running` status. `apply_flow_collector_config()` diffs old vs new and only rebinds UDP listeners when `enabled`/`netflow_port`/`sflow_port` actually changed (start→stop sequence avoids EADDRINUSE on rebind), and `_ensure_aggregation_task()`/`_cancel_aggregation_task()` manage the aggregation loop so disabling the collector stops both the listener and the periodic rollup. React Settings page gains a NetFlow tab (`NetFlowTab.tsx`) with enable toggle, port inputs, retention/aggregation inputs, live running-status badges, and inline page help; wired through `useFlowCollectorConfig`/`useUpdateFlowCollectorConfig` hooks in `api/settings.ts`. Changes apply immediately - no restart required.
  - [x] Phase E - frontend Traffic Analysis page: `TrafficAnalysis.tsx` now renders five tabs (Top Talkers / Top Applications / Conversations / Timeline / Exporters) inside the standard card+pill-tab layout, with a global host filter (dropdown built from `useInventoryGroupsFull` flattened to a single host list) and time-range selector (1h/6h/24h/7d) in the page header. All `useFlowTop*`/`useFlowTimeline` hooks now accept an optional `hostId` and append `&host_id=N` to the underlying `/api/flows/*` calls. Charts use the existing echarts wrapper (`BarChart` for talkers/apps, `TimeSeriesChart` with `bps` axis for the timeline - normalised from per-bucket totals using the same bucket-minutes logic the hook computes). Exporters tab shows `flow_exporters` rows from `/api/flows/exporters` with hostname (linked to device detail when resolved), flow type, packet counter, sampling rate (`1:N`), and first/last seen. `useFlowStatus` was widened to surface `enabled`/`netflow_port`/`sflow_port`/`sflow_running` so the page header can show separate NetFlow and sFlow status badges. Routing (`/traffic-analysis`) and sidebar nav entry were already in place from the earlier stub.
  - [x] Phase F - device-detail integration: new `FlowTab.tsx` under `DeviceDetail/` adds a "Flow" tab to the device detail page. Top of the tab is an exporter-status card (one tile per `flow_exporters` row matching `host_id` - flow type, exporter IP, total packets received, sampling rate as `1:N`, last record time) so an operator can see at a glance whether the device is actually exporting and how it's sampling. Below that is a pill-button sub-tab row (Top Talkers / Applications / Conversations / Timeline) - each view reuses the existing `useFlowTop*` / `useFlowTimeline` hooks with `hostId` set to the detail page's host so all flow queries are pre-scoped to this device. The DeviceDetail range selector (`1h`/`6h`/`24h`/`7d`/`30d`) is mapped to the hours param the flow APIs expect, so changing the range at the top of the page filters this tab too. The Flow tab is hidden when the `traffic-analysis` feature is in `feature_visibility_hidden` (matches how the sidebar entry is suppressed), and an effect bounces back to Overview if the feature is hidden while the user is on the Flow tab.
  - [x] Phase G - playbook to configure exporters: new `templates/playbooks/netflow_enable.py` registers as `NetflowEnabler` and pushes platform-specific NetFlow v9 config to selected hosts. `_platform_builder()` dispatches on `device_type` to one of three command builders: `_build_ios_commands` (classic `ip flow-export destination` + per-interface `ip flow ingress/egress`), `_build_xe_commands` (Flexible NetFlow with `flow record` / `flow exporter` / `flow monitor` and optional `sampler` for IOS-XE), and `_build_nxos_commands` (same Flex shape with NX-OS syntax differences and a leading `feature netflow`). Collector destination resolves in priority order from job parameters (`collector_ip` / `collector_port`), then `PLEXUS_COLLECTOR_IP` + `APP_NETFLOW_PORT` env vars; without an IP the playbook fails fast with a clear error before touching any device. Per-host `netflow_interfaces` override beats the global default. Dry-run prints the exact config lines that would be applied (banner + per-host preview) so an operator can paste them into change control; live mode runs `show running-config | include flow|ip flow-export` first to capture state, applies via `send_config_set`, verifies with `show ip flow export` (IOS) or `show flow exporter PLEXUS-EXPORT` (XE/NX-OS), and `save_config`s on success. Sampling rate is plumbed end-to-end (1:1 default, configurable per job) and wired into the `sampler` block so the collector's `sampling_rate` field gets populated correctly. Simulation mode mirrors the real path when Netmiko isn't installed.
  - [x] Phase H - tests: new `tests/test_flow_collector.py` (12 tests, all passing). Hand-builds a NetFlow v5 datagram from `struct.pack` and asserts the parser round-trips every flow record field (src/dst IP+port, protocol, bytes, packets, exporter_ip) and rejects wrong-version / truncated packets. NetFlow v9 coverage builds a real `Template flowset (id=0)` followed by a matching `Data flowset (id=256)` with seven fields (src_ip/dst_ip/src_port/dst_port/protocol/in_bytes/in_pkts), verifies template caching + decoding, and confirms a data flowset without its template is dropped silently (the common case right after a collector restart). sFlow v5 coverage builds a full datagram from scratch - `v5 header → flow_sample → raw_packet_header → Ethernet/IPv4/UDP frame` - asserts the inner 5-tuple is extracted, that `bytes` is computed as `frame_length × sampling_rate` (de-sampling math) and that `_latest_sflow_sampling_rate()` captures the rate for the API surface. DB coverage seeds a sqlite DB via `init_db()`, inserts a batch with `create_flow_records_batch`, and validates `get_flow_top_talkers` ordering for both `src` and `dst` directions plus the empty-batch no-op path. Lifecycle test grabs two free UDP ports (via `bind(("127.0.0.1", 0))`), confirms `start_flow_collector` toggles `_flow_transport`/`_sflow_transport`/`FLOW_COLLECTOR_CONFIG['enabled']`, that a second `start_*` while already running returns `False` instead of crashing on EADDRINUSE, and that `stop_flow_collector` is similarly idempotent. Exporter cache tests verify `refresh_exporter_cache()` loads `ip → host_id` from inventory, and that `on_host_changed()` propagates both directions: when a new host is added for an existing exporter IP, the cache and any matching `flow_exporters` rows pick up the `host_id` without a collector restart; when the host is removed, both are cleared.
  - [x] Phase I - docs: new `NetFlow / sFlow / IPFIX` section in `README.md` (ports table for UDP 2055 / 6343, enable-via-`.env`-or-Settings flow, `GET`/`PUT /api/admin/flows/config` examples, exporter playbook usage across IOS / IOS-XE / NX-OS, Docker host-vs-container IP note, retention summary). New `DEPLOYMENT.md` with the firewall stanza Phase I called for - UFW rules for UDP 2055 / 6343 scoped to a management subnet (not the open internet), `DOCKER-USER` iptables rules (insert ACCEPT for the mgmt subnet before the DROP-everything-else rules so order is correct), the `2055:2055/udp` + `6343:6343/udp` compose `ports:` block (the `/udp` suffix is mandatory or only TCP gets published and the collector silently sees nothing), and verification steps (`ss -lunp`, device-side `show flow exporter PLEXUS-EXPORT statistics`, `GET /api/flows/exporters`). Also covers persistent state volumes and a `systemd` unit for non-Docker installs. New `DATA_RETENTION.md` lists every retention surface in one table (job history 30d, raw flow records 48h, flow summaries 30d, config backups 90d, monitoring polls/alerts/interface counters/SLA metrics/route snapshots/trap+syslog events, IPAM IP history 365d) and dedicates a section to the NetFlow split - why raw flows are short-retention (high write volume, low long-term value) and summaries are long-retention (cheap rollups, week-over-week trending in the Traffic Analysis page), how to tune `retention_hours` / `summary_retention_days` at runtime, and why the persisted `auth_settings("flow_collector")` row is authoritative over env vars after first boot.
- [x] Add baseline deviation alerting (statistical learning, not just static thresholds).

### Later (Enterprise and Ecosystem)

- [x] Add enterprise auth (LDAP/AD with auto-provisioning, group-to-role mapping, and local fallback).

## Hospital / Healthcare Network Readiness

### P0 - HIPAA Compliance & Security (Must-Have Before Deployment)

- [x] **Enforce TLS everywhere** - disable HTTP listener in production mode; redirect all plaintext to HTTPS; add HSTS header with long max-age. *Why: HIPAA §164.312(e)(1) requires encryption of ePHI in transit. The NMS carries device credentials and may display config snippets containing sensitive data.*
- [x] **Configurable session idle timeout** - add server-side idle timeout (default 15 min, configurable per policy); auto-terminate sessions and force re-auth on expiry; show countdown warning toast. *Why: HIPAA §164.312(a)(2)(iii) requires automatic logoff. Shared workstations in nurse stations and NOCs make this critical.* - Implementation: server-side enforcement lives in `require_auth` (`netcontrol/app.py`) and is mirrored in `auth_status` (`netcontrol/routes/auth.py`) so a stale cookie cannot make the SPA think it is still logged in. Timeout is configured via the existing `state.LOGIN_RULES.session_idle_timeout` admin policy (Settings → Authentication → Login Rules); `0` disables enforcement and per-user `session_never_expires=1` accounts (kiosks) bypass the check. Every expiry path emits a `category=auth action=session.idle_timeout` audit event with `idle=<elapsed>s threshold=<limit>s path=<endpoint>` and the request's correlation id. `/api/auth/status` now returns `idle_timeout_seconds`, `session_last_activity`, `session_never_expires`, and `server_time` so the SPA can drive a clock-skew-tolerant countdown. New `POST /api/auth/heartbeat` (calls `require_auth` directly so the cookie's `last_activity` is refreshed) lets a "Stay signed in" button reset the timer without waiting for the next status poll. React `IdleTimeoutWatcher` (mounted in `App.tsx`) renders a fixed-position warning toast when fewer than 60s remain, auto-calls `/api/auth/logout` on expiry, and re-anchors its countdown whenever `session_last_activity` advances. Tests in `tests/test_session_idle_timeout.py` cover the require_auth expiry path, kiosk bypass, `session_idle_timeout=0` disable, cookie refresh on active sessions, the `auth_status` mirror path with audit emission, and the new SPA-facing idle fields.
- [x] **Immutable audit log with tamper protection** - make audit_events append-only at the database level (no UPDATE/DELETE on audit tables); add cryptographic chaining (hash of previous entry) or write-once export; ensure admins cannot delete their own audit trail. *Why: auditors will ask "can a privileged user cover their tracks?" The answer must be no.* - Implementation: migration 0037 adds `prev_hash` + `row_hash` columns (sha256 chain over timestamp, category, action, user, detail, correlation_id, prev_hash) and `BEFORE UPDATE`/`BEFORE DELETE` triggers (`audit_events_no_update`, `audit_events_no_delete`) that abort with `audit immutable` on SQLite (`RAISE(ABORT)`) and Postgres (`RAISE EXCEPTION` via `audit_events_block_mutation()`). Existing rows are backfilled in a single transaction. `add_audit_event` computes the hash inside an `asyncio.Lock` so concurrent inserts can't fork the chain. New `routes.database.verify_audit_chain()` walks the log and reports the first break (`row_hash_mismatch` or `prev_hash_mismatch`); exposed at `GET /api/admin/audit-events/verify`. Tests in `tests/test_audit_chain.py` cover clean chains, tamper detection (mutation + deletion), trigger blocking, backfill correctness, and the canonical-hash formula.
- [x] **SIEM log forwarding** - add configurable syslog/webhook forwarding of audit events, auth events, and alert triggers to external SIEM (Splunk, Sentinel, QRadar); support CEF or JSON format. *Why: hospital security teams centralize all logs for correlation and incident response. Plexus events must feed the same pipeline.* - Implementation: `netcontrol/routes/siem_forwarder.py` runs a per-sink async dispatcher fed by an `add_audit_event` hook (`db.set_audit_event_hook`). Sinks support syslog UDP, TCP (RFC 6587 octet-counting), TLS (RFC 5425, optional mTLS + CA pin), and HTTPS POST (bearer token, optional CA pin). Formatters: CEF 1.0 with proper pipe/equals escaping, and ECS-shaped JSON (`@timestamp`, `event.action`, `user.name`, `plexus.row_hash`). Each sink has an `asyncio.Queue` bounded by `queue_size`; on overflow the oldest event is dropped and counted. Failures retry with exponential backoff capped at `backoff_cap`, giving up after `max_retries`. Per-sink config is persisted under the `siem_sinks` `auth_settings` key, reconciled at startup and on every CRUD via `apply_sinks`. Admin API: `GET/POST/PUT/DELETE /api/admin/siem-sinks` plus `/api/admin/siem-sinks/{id}/test` for live probe; runtime stats (`delivered`, `dropped_*`, `last_error`) returned alongside config. Bearer tokens and TLS private keys are masked as `••••••••` in API responses and only overwritten when the client sends a non-mask value. React `SiemTab` in Settings provides full CRUD with live stats refresh every 10s, severity-floor selector, and inline test button. Tests in `tests/test_siem_forwarder.py` cover validation, formatter shape, UDP/TCP delivery against real local listeners, dispatcher fan-out, bounded-queue drop-oldest policy, retry exhaustion, severity-floor filtering, and the audit-event hook (including hook-failure isolation from the insert path).

### P1 - Operational Readiness (Required for Production Use)

- [x] **Alert notification channels (email, PagerDuty, webhook)** - add outbound integrations for alert rules; support email (SMTP), PagerDuty Events API v2, generic webhook (POST JSON), and Microsoft Teams incoming webhook; allow per-rule channel assignment. *Why: critical alerts at 3 AM must reach the on-call engineer's phone, not just a toast notification in a browser tab nobody is watching.* - Implementation: new `netcontrol/routes/notification_channels.py` engine (mirrors `siem_forwarder`) with per-channel async dispatcher tasks, bounded drop-oldest queues, exponential-backoff retry, per-type formatters/drivers (email via stdlib `smtplib` in a thread executor; PagerDuty/webhook/Teams via `httpx`), secret redaction, and `send_test_event`. Channels persist under the `notification_channels` `auth_settings` key (`{channels, default_channel_ids}`), loaded/started in `app.py` lifespan. New alerts fan out via a `db.set_alert_created_hook` registered hook fired by `create_monitoring_alert` ONLY on genuinely new inserts (dedup bumps do not re-notify); the hook resolves the owning rule's `channel_ids` (new `alert_rules` column, migration 0050) or falls back to the default set, then applies each channel's severity floor. Admin CRUD + test + defaults endpoints in `admin.py`; rule create/update endpoints accept `channel_ids`. React `NotificationsTab` (Settings) provides full CRUD, live stats, per-channel test, and default-channel toggles; `RulesTab` gains a per-rule channel multi-select and shows assigned channels. Tests in `tests/test_notification_channels.py` (29 passing) cover validation, redaction/merge-secrets, formatters, severity floor, fan-out/defaults/per-rule override, bounded-queue drop-oldest, retry exhaustion, email + webhook/teams delivery against local listeners, reconcile, and test-event. README "Alert Notification Channels" section added.

## Network Operations & Visibility Enhancements

### Now - Core Operations Gaps

- [x] **Configuration full-text search** - add full-text search across all backed-up device configurations; support regex and substring matching; return results with device name, match context, and link to full config diff view; index on backup ingest for fast queries. *Why: "which devices still have SNMP community string `public`?" or "which routers have this ACL entry?" are daily questions during audits, incident response, and security hardening. Without cross-device config search, operators resort to SSH-ing into devices one by one.*
- [x] **STP topology visualization** - display spanning-tree topology per VLAN showing root bridge, designated/blocked/forwarding port states, and topology change events; alert on unexpected root bridge elections or topology change storms; overlay STP state on physical topology map. *Why: spanning-tree misconfigurations cause broadcast storms and outages that are notoriously difficult to diagnose. Visualizing STP state per-VLAN makes root bridge placement and blocked port logic immediately obvious.*
- [x] **Interface error/discard trending with root-cause correlation** - track CRC errors, input errors, giants, runts, output drops, and discards per interface over time as dedicated metrics; correlate error spikes with config changes, topology events, and cable/optic replacements; surface "likely cause" hints (e.g., CRC spike + no config change → suspect physical layer). *Why: raw error counters exist in SNMP but operators need trends and correlation, not point-in-time numbers. Reduces MTTR by surfacing physical-layer problems before they cascade.*

### Later - Advanced Analytics

- [x] **Bandwidth billing and 95th percentile reports** - calculate burstable 95th-percentile bandwidth per interface, per customer, or per circuit over configurable billing periods; generate exportable invoices with usage graphs; support commit-rate tracking and overage alerting. *Why: ISPs and shared-services IT departments bill by 95th percentile. This is a direct revenue/chargeback feature that currently requires a separate tool (MRTG, Cacti, or manual calculation).*
- [x] **Automated network documentation generation** - auto-generate network diagrams, IP address plans, VLAN maps, and device inventories as exportable PDF, SVG, or draw.io from discovered topology, inventory, and SNMP data; refresh on schedule or on-demand; include cable/circuit info when available. *Why: network documentation is always out of date. Auto-generating it from live discovery data means the documentation is as current as the last poll cycle. Saves hours of manual Visio work per quarter.*
  - [x] Initial on-demand foundation: added `network_documentation` report generation plus CSV export and SVG topology diagram export from live inventory/topology/VLAN data.
  - [x] Next slice (phase A): scheduled generation loop + persisted run artifacts (CSV/SVG) with downloadable artifact history.
  - [x] Next slice (phase B): PDF packaging and cable/circuit enrichment from billing circuit metadata (`circuit_map` + topology link enrichment).
  - [x] Next slice (phase C): draw.io topology export endpoint plus persisted `.drawio` artifacts and report UI export actions.

## Automation & Workflow Enhancements

### Now - High-Impact Automation

- [x] Add feature visibility toggle for hiding un used UI features

## Integration & Extensibility

### Now - Ecosystem Connectors

- [x] **Ansible dynamic inventory provider** - expose Plexus device inventory as an Ansible dynamic inventory source via CLI script or HTTP endpoint; support group mapping (Plexus inventory groups → Ansible groups), host variables (IP, credentials, device type, model), and filtering by group, tag, or device type. *Why: teams already using Ansible for network automation need their inventory source to be authoritative and current. Plexus as the single source of truth for device inventory eliminates stale static inventory files and manual synchronization.*

## Code Review Backlog (June 2026 Audit)

### Batch 1 - Quick Wins (low risk, do first)

- [x] **Fix the 13 pre-existing failing tests** - `test_week4_security` (3), `test_audit_overrides` (3), `test_geolocation` (4), `test_upgrades_images` (2), `test_cloud_visibility` (1). *Why: they fail on clean main and mask real regressions - every review session has needed stash-and-diff baselining just to tell new failures from the noise.* Root causes: 12 of 13 were stale tests asserting pre-change contracts (admin bootstrap promote-existing path + random-password first boot, `auth_status` new `Response` param, new HTTPS-redirect warning, FK enforcement on `audit_rule_overrides.host_id`, 201-on-create + Pydantic-422 convention, standardized `{ok, error:{code,message}}` error envelope, hardcoded April-2026 fixture timestamps aging out of the 24h window). 1 real production bug fixed: cloud-metric window cutoff compared Python-isoformat `interval_end` (T separator) lexically against SQLite `datetime('now')` (space separator), over-including the boundary day by up to ~24h — replaced with a Python-computed cutoff in `routes/database.py` (`_cloud_metric_window_cutoff`), engine-agnostic.
- [x] **Repo hygiene** - gitignore and untrack `coverage.json`, `_pytest_one.txt`, `.pytest_after.txt`, `netcontrol.db.migrate.lock`; CI should regenerate coverage artifacts, not version them.
- [x] **Add `pytest-xdist` to `requirements-dev.txt`** and document `-n auto` (already proven locally: full suite drops from ~18 min serial to ~4 min with 6 workers). Consider markers/timeout config in `pytest.ini` while in there.
- [x] **Fix blocking `time.sleep(1)` in `netcontrol/routes/cloud_flow_pullers.py:216`** - stale finding: the sleep is inside `_run()`, which executes via `await asyncio.to_thread(_run)` (line 256) — it sleeps a worker thread, not the event loop. No change needed.
- [x] **Fix `_audit(request, ...)` misuse in `geolocation.py` (9 calls) and `billing.py` (5 calls)** - already fixed: both files now route through `_geo_audit`/`_billing_audit` wrappers that call `_audit` with the correct `(category, action, user=, detail=, correlation_id=)` signature; repo-wide grep finds no remaining `_audit(request, ...)` calls.
- [x] **Migrate remaining `resp.json()["detail"]` asserts** - verified stale 2026-06-12: no test asserts the legacy FastAPI error shape anymore (`test_session_idle_timeout.py:88` reads `HTTPException.detail` in-process, which is correct; `test_siem_forwarder.py` has no response-shape asserts).

### Batch 2 - Background Long-Running Endpoints

- [x] **Inventory discovery scan** (`netcontrol/routes/inventory.py:1002`) - full CIDR probe (up to 4096 hosts) runs inline in the HTTP handler; move to a job record + WebSocket/polling pattern like config-drift capture jobs. Done via new shared in-memory registry `netcontrol/routes/background_jobs.py` (create/progress/finish + TTL cleanup, polling instead of WebSockets): POST `.../discovery/scan` now returns 202 `{job_id}`, poll `GET /api/inventory/discovery/jobs/{job_id}` for progress (`scanned/total/found`) and the same result payload the inline response had. The SSE `/scan/stream` endpoint (what the React DiscoveryModal actually uses) is unchanged. Tests: `tests/test_discovery_scan_job.py`.
- [x] **MAC fleet collection** (`/api/mac-tracking/collect` all-hosts mode) - now has a 409 overlap guard and per-host diagnostics, but still runs inline; reuse the same job pattern once it exists. Frontend needs a job-polling hook to keep the results display. Done: all-hosts mode returns `{job_id}`, runner aggregates per-host results with live `hosts_done/macs_found/arps_found` progress, poll `GET /api/mac-tracking/collect/jobs/{job_id}` (result carries the old inline payload). 409 guard kept. Frontend: `useStartFleetMacCollection` + `useMacCollectionJob` (2s `refetchInterval`) in `networkTools.ts`; MacTracking page shows live progress and the same results card; single-host collect unchanged.
- [x] **Batch MAC upserts** - each MAC costs two awaited DB round-trips (upsert + history), each opening/closing a connection; tens of thousands of connection cycles per collection. Done: `record_mac_sightings_batch` + `upsert_arp_entries_batch` in `routes/database.py` — one connection/transaction per host (executemany upserts, one latest-location query per batch, per-event inserts only for actual moves). Move semantics match `record_mac_history` exactly, including sequential in-batch comparison for repeated MACs; ARP enrichment keeps `enrich_mac_ip`'s only-fill-empty, cross-host behavior. Note: write-failure granularity is now per host-batch, not per MAC (a batch failure surfaces in the host's `errors` diagnostics instead of silently dropping one row).

### Batch 4 - Test & Tooling Structure

- [x] **Run Postgres smoke tests on all PRs** - verified 2026-06-12: ci.yml already has a `postgres-smoke` job (postgres:16 service container) on every PR; what was thin is the coverage. Expanded `tests/test_postgres_backend.py` from 2 to 4 tests: concurrent audit-chain writers (exercises the pg_advisory_lock path that SQLite runs never touch) and category-filtered audit listing (0055 index). Full API-test matrix on Postgres remains future work - most app tests are DB_PATH/SQLite-bound by design. Superseded 2026-10-09: the SQLite engine was removed and the whole suite now runs on Postgres (`PLEXUS_TEST_PG_URL`).

### Batch 5 - Security Follow-Ups

- Maintenance follow-up is tracked in the private security workspace.
- [x] **FDM collector credential model** (`netcontrol/integrations/cisco_fdm/collector.py:87`) - done 2026-06-12: `collect_host` rejects non-service credentials (same policy as monitoring/MAC pollers) with a regression test. Bind-time gate still needed when the endpoint that sets `hosts.fdm_credential_id` ships.
- [x] **Air-gap README** (`deploy/airgap/README.md`) - done 2026-07-07: "Step 4 - First login" already documents retrieving the random one-time bootstrap password from the container logs and the `PLEXUS_INITIAL_ADMIN_PASSWORD` override; the stale `admin/netcontrol` copy is gone.
- [x] **Pre-existing backend cleanups** - done 2026-06-12: audit-hook drops now logged (routes/db/audit.py); migration 0055 adds `monitoring_polls(host_id, polled_at)` + `audit_events(category)` (column is `polled_at`, not `sampled_at`); 14 hardcoded semaphores route through `state.device_op_semaphore()` / `APP_DEVICE_OP_CONCURRENCY`. `SELECT *` audit found most uses are narrow tables or fetch-one-by-id where the blob is the payload; the one real waste (deployments annotation query pulling proposed_commands blobs) is trimmed.
- [x] **Late-binding `init_*()` boilerplate** - resolved 2026-06-12 by deletion, not a helper: 11 modules bound auth callables that were never used (route auth comes from app.py's include_router dependencies) - dead init functions/globals removed; config_drift/deployments/upgrades trimmed to the WebSocket session-check callables they actually use; app.py wiring updated. Remaining init_* functions all bind callables that are genuinely consumed.

### Frontend Post-Migration Follow-Ups

- [x] **Remove `script-src 'unsafe-inline'` from the CSP** in
  `netcontrol/app.py` - done 2026-07-07: global `script-src` is now `'self'`
  only (no `'unsafe-inline'`, no CDN); the React bundle ships as external hashed
  modules. The security-headers middleware uses `setdefault` so the one page
  that needs a looser policy - the graph-export embed page (inline bootstrap
  `<script>` + CDN ECharts, data-only) - sets its own scoped CSP without being
  clobbered. `style-src 'unsafe-inline'` is retained for dynamic `style=` attrs.
  Regression test: `tests/test_csp_headers.py`.

### Deferred hardening (from the 2026-07-06 multi-dimension sweep)

- [x] **Consistent-snapshot backup for SQLite installs** - `deploy/backup.sh`
  tars the live `/app/state` volume; with WAL mode a sqlite install can capture
  a torn DB. Use `sqlite3 netcontrol.db ".backup"` or `VACUUM INTO` for the
  sqlite path (Postgres already uses `pg_dump`). Low priority: the documented
  compose deployment is Postgres. Dropped: SQLite is no longer a supported
  runtime (Postgres only); legacy installs migrate with
  `tools/migrate_sqlite_to_postgres.py`.

### Deferred hardening (from the 2026-07-07 five-agent audit)

- Maintenance follow-up is tracked in the private security workspace.

### Performance audit (2026-07-08 four-agent sweep)

Most findings were implemented the same day (see `RELEASE_NOTES.md` Performance:
SNMP GETBULK; topology graph + utilization-map caches; dashboard bandwidth N+1;
suppression + vendor-OID caches; discovery-fan-out semaphore; chart `setOption`
reuse; device-scoped query-key decouple; federation concurrent fetch; geolocation
off-loop write; compliance regex cache; `get_baselined_host_ids`; monitoring
`include_details` cap; `compliance_scan_results` index (migration 0058)). Tests:
`tests/test_interface_ts_multi.py`, `tests/test_perf_batch.py`, plus the topology
suite's new cache-clearing fixture. The six deferred behavioral / architectural
items were implemented 2026-07-08 in a follow-up pass:

- [x] **SQLite global-access-lock read pool** — `get_db(read_only=True)` borrows
  a `PRAGMA query_only=ON` connection from a bounded pool (`APP_SQLITE_READ_POOL`,
  default 4; 0 disables) so read helpers overlap each other and the writer under
  WAL. Writes keep the single connection + exclusive lock. Nested acquisition
  reuses the held connection (a read helper inside a write transaction sees its
  uncommitted rows); requesting write access while holding a read-only
  connection raises immediately. Hot read helpers converted (monitoring polls/
  alerts/summary/rules/suppressions, inventory groups/hosts, topology links/
  interface stats, `query_interface_ts_multi`); the rest can migrate
  incrementally. Tests: `tests/test_sqlite_read_pool.py`. Removed 2026-10-09
  with the SQLite engine (`APP_SQLITE_READ_POOL` and its test are gone).
- [x] **Route-table poll cadence** — `_ssh_poll` now parses `show ip route
  summary` (IOS + NX-OS formats) every tick and only pulls the full
  `show ip route` when the summary count changes or
  `route_full_interval_seconds` (default 900; 0 = legacy every-tick) elapses.
  `route_count` prefers the summary total; churn hashing/snapshots happen on
  full ticks only. Equal-count table changes are caught at most one full
  interval late — accepted tradeoff.
- [x] **Adaptive backoff/jitter for dead hosts** — polls that raise/time out
  (which never produced a poll row or availability transition anyway) back off
  exponentially: retry next cycle after the 1st failure, then skip 1/2/4/8
  (capped) cycles; any success or a manual `force` poll resets. The poll-loop
  sleep gained 0–5% positive jitter to de-phase the background loops.
- [x] **Batch the bulk drift-accept reads** — `bulk_accept_drift_events` now
  loads all events (`get_config_drift_events_by_ids`) and snapshots
  (`get_config_snapshots_by_ids`) in two `IN (...)` queries and drops the
  per-event `get_host` (the event join already carries hostname); per-event
  baseline/status/history writes unchanged.
- [x] **Regex config-backup search pre-filter** — `_regex_required_literal()`
  derives a literal every match must contain; the SQLite regex branch
  pre-filters with `instr()` (Postgres additionally with `POSITION`) instead of
  loading every blob. Patterns with no ≥3-char required literal are rejected
  with a 400 (`regex_needs_literal`) pointing at substring/fulltext mode.
- [x] **`get_monitoring_poll_history` blob gate** — lean column list by default
  with an opt-in `include_details` flag (capped at 500 rows), plumbed through
  `/api/monitoring/polls/{host_id}/history`; the device-detail page opts in for
  the latest poll's `if_details`, history tables stay lean.

### Batch 6 - The Big One

- [x] **Split `routes/database.py` (16,795 lines) into domain modules** (hosts, credentials, monitoring, audit, mac-tracking, lab, etc.) while preserving the `routes.database` API surface. *Prerequisite: batches 1 and 4 - the suite must be green and fast before a refactor this wide.* Done 2026-06: core (connection singleton, pragmas, schema, init_db) stays in `routes/database.py` (~2,800 lines); 20 domain modules live in `routes/db/*` and are star re-exported through the facade, so all `import routes.database as db` callsites and test monkeypatches (`DB_PATH`, `DB_ENGINE`, `get_db`) work unchanged — moved code reads those names late-bound via the facade. Public API surface verified byte-identical (606 names) against a pre-split snapshot.

## UI Spacing & UX Audit (2026-11-09)

### Batch 1 - Missing or broken CSS (fix once, affects every page)

- [x] **H: Define the classes the TSX uses but `style.css` never declares** — `text-muted` (~580 uses), `input`, `table` / `table-sm`, `glass-card` (44), `card-body` (17), `skeleton-loader` (8), `badge-sm`, `btn-xs`, `badge-muted`, `text-danger`, `spinner`, `form-help`, `btn-link`, `drift-summary-card*`, `status-completed`, `.btn.active`, and a global `form-select-sm`. Today muted text renders at full colour, some inputs and tables are raw browser controls, loading skeletons are blank gaps, and the "Completed" job badge has no colour. Either define each class or switch the callers to the existing one (`form-input`, `data-table`, `btn-sm`, `badge-secondary`, `skeleton`).
- [x] **H: Add a disabled style for controls** — no `:disabled` rule exists for `.btn`, `.form-input`, `.form-select` or `.page-tab-btn`; 249 `disabled=` props look enabled and disabled primary buttons still lift and glow on hover. Remove the 17 inline opacity patches afterwards.
- [x] **H: Stop freezing progress indicators** — `lib/appearance.ts:93` always adds `reduced-motion` to `body`, and `style.css:3854` then freezes every spinner, skeleton shimmer and running-status pulse, so loading looks hung. Exempt progress indicators or apply the class only on user/OS request.
- [x] **M: Opaque cards under `reduced-motion`** — the same class strips card blur (`style.css:3884`) while cards keep 25-55% alpha, so the Astral image and Matrix rain show sharply through cards and tables.
- [x] **M: Add `button, input, select, textarea { font: inherit }`** — `.btn` renders in the system font while the rest of the UI uses JetBrains Mono (visible in TimeRangeBar, ExportMenu, Login "Register").
- [x] **H: Template cards render browser-default button text** — `pages/GraphTemplates/GraphTemplatesTab.tsx:62` uses `<button className="card">` with no colour/font reset and `border: none`; dark text on dark cards.
- [x] **M: Declare `color-scheme` per theme** — native date/time pickers and select popups stay light on dark themes.
- [x] **M: Fix themed rules that never apply** — sidebar active-link glows (`style.css:345,432,592,751,1009` lose to `:1572`), Voyager nav pills (`:741`), Voyager/Sandstone sidebar and login backgrounds (wiped by `:3870`), Voyager/Matrix title colours (`:793`, `:1016`).
- [x] **L: Remove dead and duplicate CSS** — about 150 of 425 classes are unreferenced by React (command palette, toast, stepper, `sla-*`, `credential-card`, `confirm-modal`, `#job-output-modal`); `@keyframes pulse-dot` is defined twice (`style.css:2653`, `:3416`); 68 `!important`. *Done 2026-11: 255 dead rules (177 class and id names, ~1,450 lines) and the duplicate keyframes removed; `!important` only dropped 68 to 64, the rest sit in the performance-mode and print blocks. `glass-card` and `card-body` stay as unstyled hooks.*

### Batch 2 - Spacing system

- [x] **M: Introduce spacing, radius and font-size tokens** — only colour tokens exist. `style.css` has 55 distinct paddings, 27 radii and 34 font sizes; the TSX has 2,925 inline styles with 69 distinct paddings. Card padding varies 0.75 / 1 / 1.25 / 1.5 / 2rem for the same surface. Move the primitives onto the tokens first. *Done 2026-11: `--space-*`, `--radius-*`, `--text-*`, `--control-h*` and `--card-pad*` on `:root`; every on-scale literal in `style.css` and the primitives (card, button, form, tabs, page header, time range) use them, and near-scale font sizes were snapped. Card padding is 1rem (`card-sm` 0.75rem). Off-scale literals in `style.css` and the inline styles on lines this batch did not touch remain.*
- [x] **M: One page-title and page-header pattern** — `.page h2` (`style.css:1872`, 2rem gradient) only applies on Monitoring, Jobs, NetworkTools, Software and CloudVisibility, where the title margin plus `.page-header` margin leave about 4rem. Other pages use a plain h2 with an inline 0.75rem gap; DeviceDetail and DashboardViewer use 1.25rem. *Done 2026-11: shared `<PageHeader>` renders `.page-header` + `h2.page-title` (1.5rem gradient, 1rem gap below) on every page; headings inside tabs are `h3`. Change Management gained a title.*
- [x] **M: Remove `margin-bottom` from `.card`** — `style.css:1960` stacks on grid/flex `gap`, so rows sit 1.5-2rem apart while columns sit 0.5-1rem. Drop the 29 inline `marginBottom: 0` patches afterwards. *Done 2026-11: parents set the rhythm with `.stack` / `.stack-sm` or a grid gap; the inline patches are gone.*
- [x] **M: Remove cards nested in cards** — double border, padding and hover glow on Settings, Configuration, Compliance, Upgrades, Reports, DeviceDetail, Traffic Analysis and Monitoring Configure. *Done 2026-11: outer wrappers became plain stacks or inner blocks became `.card-inset`.*
- [x] **M: Hover glow only on clickable cards** — `.card:hover` / `.stat-card:hover` (`style.css:1967`, `:1915`) make static panels look clickable; `.card-clickable` exists and is unused. *Done 2026-11: the glow lives on `.card-clickable`, set on cards that are links, buttons or have a click handler.*
- [x] **M: Standard control heights with small variants** — inputs/selects ~36px, tabs ~34px, `btn-sm` ~31px, time-range ~28px. Add `.form-input-sm` / `.form-select-sm` and use them in the Topology, Configuration, Inventory, Compliance and Software toolbars. *Done 2026-11: 36px for buttons, inputs, selects and page tabs; 30px for `btn-sm`, `form-input-sm`, `form-select-sm`, small tabs and time-range buttons.*
- [x] **H: Selects take a full row in wrapping toolbars** *(verify in browser)* — `.form-select { width: 100% }` (`style.css:2233`) inside flex-wrap toolbars: `pages/Jobs/JobsTab.tsx:76`, `pages/Monitoring/AlertsTab.tsx:73`, `AvailabilityTab.tsx:44`, `CapacityTab.tsx:28`, `SlaTab.tsx:32`, `TopologyAvailabilityPanel.tsx:80`. Add a toolbar select variant or use `.list-controls`. *Done 2026-11: `.toolbar` rows size inputs and selects to their content (also in `.page-header` and the TabBar trailing slot). Not yet checked in a browser.*

### Batch 3 - Shared primitives built several ways

- [x] **M: One stat tile component** — five or more designs across Monitoring (four of them), Dashboard, Software, Billing, the summary strip copied in Compliance / Deployments / RiskAnalysis, and the unstyled CloudVisibility cards. *Partly done 2026-11: `StatTile` / `StatGrid` (`components/StatTile.tsx`) now render the Monitoring, CloudVisibility, Billing, IPAM drilldown and MAC tracking tiles and the summary strip. Still on their own markup: Dashboard (`HealthSection`, `ResponseTimePanel`, `StatRings`) and the Software, Federation and IPAM overview tiles.*
- [x] **M: One table style** — `.data-table`, `.chart-table`, `.device-health-table`, about 20 unclassed tables with inline `4px 8px` cells, and a div-grid table in `pages/Monitoring/SlaTab.tsx:176`. Row height ranges 29-37px. Standardise on `.data-table` plus a compact modifier. *Done 2026-11: every table is `.data-table` (`.table-sm` dense, `.table-sticky`), inline cell padding and row borders removed, the SLA grid is a real table, `.chart-table` / `.device-health-table` deleted.*
- [x] **M: One badge style** — `.badge`, `.status-badge`, `.alert-severity-badge`, `.tab-bar-badge`, `.topology-change-badge`, plus solid inline badges in Deployments, Monitoring Alerts/Rules and the NetFlow tab. *Partly done 2026-11: `Badge` / `SeverityBadge` / `StatusBadge` (`components/Badge.tsx`) replace `.status-badge`, `.alert-severity-badge`, `.badge-error` and the solid inline badges. `.tab-bar-badge` and `.topology-change-badge` (count bubbles) are untouched.*
- [x] **H: One severity colour map** — Compliance profiles show medium and low as green (`pages/Compliance/Compliance.tsx:349`); RiskAnalysis maps medium and high both to amber (`pages/RiskAnalysis/helpers.ts:3`); Monitoring maps info to primary while Dashboard uses info (`pages/Monitoring/helpers.ts:26`). *Done 2026-11: `lib/severity.ts` is the only map (critical solid red, high red, medium amber, low info, info neutral); page-local maps removed.*
- [x] **M: Compliance status colours reversed between scanners** — host scans show non-compliant amber and error red (`pages/Compliance/Compliance.tsx:651`); Meraki scans show the opposite (`merakiHelpers.ts:12`). *Done 2026-11: both use `complianceStatusTone` (compliant green, non-compliant red, error amber).*
- [x] **M: One delete button style and label** — plain button with red text, ghost, `btn-danger` and `btn-xs` are all in use; label is "Del" in Inventory, Federation and Topology Sources. *Done 2026-11: `DeleteButton` everywhere a button deletes; label is always "Delete".*
- [x] **M: One callout, loading and empty-state component** — five banner styles; loading is a spinner, `.loading`, skeletons or one of 86 bare "Loading…" strings; empty is `.empty-state` (42) or one of 21 bare lines. *Partly done 2026-11: `Callout`, `LoadingState` and `EmptyState` replace the `.error` banners, red paragraphs, bare "Loading…" lines and bare "No …" lines. Still to do: skeleton placeholders, and field-level red `div`/`span` messages.*
- [x] **M: One date/time formatter** — at least five formats and several local helpers. Some parse zone-less timestamps as local and others as UTC, so the same event can show different times (Jobs, Federation, Maintenance, Monitoring Events; Reports History needs the backend format checked). Use `lib/datetime.ts` everywhere; also consolidate the uptime formatters. *Partly done 2026-11: all page-local date formatters removed in favour of `lib/datetime.ts`; backend format checked (UTC everywhere). Still to do: the uptime/duration formatters.*
- [x] **L: One progress bar component** — four hand-written styles (`pages/Upgrades/CampaignsTab.tsx:260`, `NewImageModal.tsx:72`, `CampaignViewerModal.tsx:96`, `pages/RiskAnalysis/RiskAnalysis.tsx:317`).

### Batch 4 - Modals and dialogs

- [x] **M: Sticky modal header and footer** — `.modal` is the scroll container (`style.css:2425`), so the title and × scroll away; footers are 98 hand-built inline rows at the end of the body. Make `.modal-body` scroll and add a `footer` slot to `components/Modal.tsx`. *Done 2026-11: `.modal` is a flex column, `.modal-body` scrolls, and `Modal` has a `footer` prop (`.modal-footer`); every modal's closing action row moved into it (submit buttons use `form={id}`). Audit's two hand-rolled overlays now use `Modal`.*
- [x] **M: One button order** — Cancel then primary, right-aligned; today the order and the Cancel style (`btn-secondary`, `btn-ghost`, plain) vary per modal. *Done 2026-11: every modal footer is Cancel/Close (`btn-secondary`), secondary actions, primary last; the three local `ModalActions` copies became `components/ModalActions.tsx`. Rule recorded in `FRONTEND_STYLE.md`.*
- [x] **M: Add medium and small modal sizes** — `size="large"` is 1600px and used for simple forms; the 700px default is used for wide tables and one-line confirms. *Done 2026-11: `small` 480px and `medium` 1000px added; every `size` re-evaluated (`large` uses 39 → 14, all wide tables, diffs or log viewers).*
- [x] **M: Backdrop close and focus handling** — `components/Modal.tsx:67` closes when a text-selection drag ends on the backdrop; no focus trap, initial focus or focus restore. *Done 2026-11: backdrop closes only when press and release both land on it; focus moves in on open, Tab is trapped in the topmost modal, focus returns on close (`components/modalFocus.ts`, unit tested).*
- [x] **M: Specific confirmations** — callers rely on the "Please confirm" / "Confirm" defaults (`components/DialogProvider.tsx:71`) and never name the object; cancel dialogs pair "Cancel" with "Cancel reload" (`pages/Upgrades/CampaignViewerModal.tsx:1185`). *Done 2026-11: `confirm()` no longer takes a bare string and `title` / `confirmLabel` are required, so the "Please confirm" / "Confirm" defaults are gone; all 63 calls name the action and object. Cancel confirmations use "Keep running" / "Keep reload" style labels.*
- [x] **M: Inline validation instead of `alert()`** — Inventory, Jobs, Deployments, RiskAnalysis, GraphTemplates, Backup policy. Multi-line messages lose their line breaks in `AlertDialog` / `ConfirmDialog`. *Done 2026-11: `FieldError` + `aria-invalid` for field problems and `Callout` for failed saves across the form modals (all the listed pages plus Ipam, Monitoring, Reports, Software, Upgrades, Topology, Audit); `alert()` remains for row and background action results. Alert/confirm messages keep line breaks (`.dialog-message`).*
- [x] **M: Hide the × on the forced password-change modal** — `components/ChangePasswordModal.tsx:59` makes close a no-op but the × still renders. *Done 2026-11: `Modal` has `dismissible`; the forced modal passes `dismissible={false}` (no ×, Escape or backdrop close).*

### Batch 5 - States

- [x] **H: Failed requests shown as empty or endless loading** — Settings forms check `isLoading || !draft` before `isError` (seven places, e.g. `pages/Settings/AuthTab.tsx:73`); also Monitoring Availability/SLA, Compliance tabs, Configuration Backups, IPAM overview and drilldown, FloorPlan sites, Software overview, Billing summary. *Done 2026-11: `QueryError` (`components/QueryError.tsx`, with Retry) is checked before loading and empty states on every listed page and the rest of Settings, Monitoring, Network Tools, Jobs, Topology, Compliance, Configuration, Audit, Risk Analysis, Deployments, IPAM, Inventory, Floor Plans, Software, Reports and Cloud Visibility; it replaces content only when nothing is cached. Edit forms and sync-settings forms whose load failed are no longer rendered with blanks or defaults. Not swept: Dashboard, DeviceDetail, Upgrades, GraphTemplates, Federation, MaintenanceWindows, Lab; the Topology side panels (`NodeDetails` and siblings) keep their compact red line.*
- [x] **M: Busy state on async buttons** — double-click fires twice on Jobs Retry/Cancel, IPAM Push/Accept, Compliance Assign, Alerts Acknowledge, Notification/SIEM Test. A shared pending flag disables every row at once on Compliance Scan, IPAM Sync, Cloud Discover and Audit Run now. *Done 2026-11: `BusyButton` (`components/BusyButton.tsx`) and per-row state from `usePendingKeys` (`lib/usePendingKeys.ts`) on all of the above and the other row actions on the swept pages; `ModalActions` takes `primaryBusy`.*
- [x] **M: Confirm destructive and bulk actions** — Drift Accept All / Resolve All, Monitoring Acknowledge All, MAC Acknowledge all, Discovery "remove hosts not found", IPAM Push to IPAM, Jobs live Launch, Topology Reset Positions, RiskAnalysis and Deployment Approve. *Done 2026-11: all listed, each with a count where one exists; also Drift Accept Group, Topology changes / STP Acknowledge All, Topology Collect All and advisory import.*

### Batch 6 - Accessibility

- [x] **M: Link labels to inputs** — about 300 `form-label` elements have no `htmlFor`; toolbar search and filter inputs have no label. *Done 2026-11: every `form-label` is linked with `useId` ids or titles a `role="group"`; toolbar searches, filters and row checkboxes carry an `aria-label`.*
- [x] **M: Keyboard access for clickable rows** — Inventory group headers, Audit rows and categories, SLA host rows, FloorPlan site/floor rows, Campaign viewer rows. *Done 2026-11: all listed plus Lab rows, through `clickableProps` in `lib/clickable.ts`.*
- [x] **M: `aria-label` on icon-only buttons and 28px minimum targets** — help toggle 18×22, kebab 23, `segmented-xs` 24, DeviceDetail Ack/Resolve ~20, IPAM ✕ ~20. *Done 2026-11: `--target-min` on `btn-xs`, `segmented-xs`, kebab and help toggle. Still under 28px: clickable `.badge` chips (Audit filters, Topology warnings) and FloorPlan floor rows (~25px).*
- [x] **M: Visible focus** — menu keyboard focus contrast is about 1.1 (`style.css:5573`); add a shared `:focus-visible` ring.
- [x] **M: Remove `aria-live` from `<main>`** — `App.tsx:192` re-announces every poll.
- [x] **M: User-menu role chip contrast** — 1.2-3.4 in every theme (`components/UserMenu.tsx:62`).

### Shell

- [x] **H: Collapsed sidebar hides all grouped pages** — only Dashboard and Settings stay reachable (`style.css:1648`); icons have no tooltip and the state is not persisted (`components/Sidebar.tsx:279`, `:347`).
- [x] **H: Add `min-width: 0` to `.main-content`** — any wide table makes the whole page scroll sideways (`style.css:1722`). 99 tables, about 26 overflow wrappers; add a shared `.table-scroll`.
- [x] **H: Login form width** *(verify in browser)* — `.login-card` uses `align-items: center` (`style.css:1295`), so the form in `pages/Login/Login.tsx:83` shrinks to its content.
- [x] **H: Mobile drawer closes when a nav group is tapped** — `components/Sidebar.tsx:379`.
- [x] **M: Breadcrumb bar repeats the page title** — single unlinked label (`App.tsx:85`); with the time-range bar the Dashboard opens with three header bands.
- [x] **L: Breakpoints at 1024/1280** — auto-collapse the sidebar and reduce page padding at ≤1100px.
- [x] **L: Sidebar labels clip without ellipsis or tooltip** (`style.css:1590`).
- [x] **L: Theme flash on load and missing favicon** — theme is set after first paint (`main.tsx:12`).
- [x] **L: Login shows "Register" regardless of the server setting** (`pages/Login/Login.tsx:22`).

### Dashboard

- [x] **L: Device Health hostnames do not link to the device; Active Alerts stops at 20 with no "view all"**. *Done 2026-12: the device name in the table of the **Devices** panel and each tile open the device page; **Active Alerts** ends with **View all N in Monitoring → Alerts** when there are more open alerts than its 20 rows, N from `monitoring.open_alerts` of `GET /api/dashboard` (`pages/Dashboard/openAlerts.ts`).*
- [x] **H: "Overall Health" sits alone in a two-column grid** — `pages/Dashboard/OverviewPanels.tsx:19`, `style.css:5043`.
- [x] **H: Custom panel "Height (rows)" has almost no effect** — charts are fixed at 240px (`pages/Dashboard/Panel.tsx:70`, `lib/echart.tsx:35`).
- [x] **M: Panels jump height** between skeleton (80px), empty and loaded states (`Dashboard.tsx:40`, `BandwidthTrendPanel.tsx:47`, `TopTalkersPanel.tsx:50`, `BackupStatusPanel.tsx:63`).
- [x] **M: One health label map** — Good/Bad, Healthy/Critical, warn/down and "?" are all in use (`OverviewPanels.tsx:9`, `DevicesGridPanel.tsx:9`, `HealthSection.tsx:91`, `GroupHealthPanel.tsx:169`).
- [x] **M: Same device-health counts shown four times**; rings sit far down the page (`Dashboard.tsx:110`).
- [x] **M: Two section-heading styles on one page** (`HealthSection.tsx:32`, `AlertsSection.tsx:23`).
- [x] **M: Busiest Interfaces tooltip shows raw bps; legend wraps over the plot** (`lib/echart.tsx:111`).
- [x] **M: Empty custom panels draw blank axes; error is muted text** (`Panel.tsx:126`).
- [x] **M: Viewer toolbar mixes button sizes and duplicates Refresh** (`DashboardViewer.tsx:135`).
- [x] **L: Charts resize only on window resize** — use a `ResizeObserver` (`lib/echart.tsx:73`).
- [x] **L: Hosts/Playbooks/Jobs rings are scaled against each other** (`StatRings.tsx:100`).

### Monitoring

- [x] **M: Availability tab is two stacked dashboards** with different table styles; host Transitions ignore the filters; "Currently Down" is red at 0 (`pages/Monitoring/AvailabilityTab.tsx:31`).
- [x] **M: Capacity chart** — threshold always "80%" even for count metrics; no tooltip or units (`CapacityTab.tsx:21`).
- [x] **M: Move the Capacity and SLA SVG charts onto the shared chart component** (`CapacityTab.tsx:113`, `SlaTab.tsx:254`).
- [x] **M: Alert Rules cannot be edited**; disabled rules fade the Enable button too (`RulesTab.tsx:66`).
- [x] **M: OID Profiles vendor dropdown collapses to the selected vendor** (`OidProfilesTab.tsx:22`).
- [x] **M: Events tab** — empty state says "syslog" when SNMP Trap is selected; truncated messages have no tooltip; no overflow wrapper (`EventsTab.tsx:83`).
- [x] **M: SLA tab** — Trends shows only the first host; MTTR/MTTD shown twice (`SlaTab.tsx:233`). *Done 2026-12: Trends has had a device picker since 2026-11; MTTR and MTTD are shown once, in the cards above the sub-tabs, and the alert counts card only says what they mean.*
- [x] **M: Suppressions accept an end before the start; Scheduled and Expired look the same** (`SuppressionsTab.tsx:105`). *Done 2026-12: the form and the API have refused an end at or before the start since 2026-11; the status is a badge (tones success, info, neutral) and only an expired suppression is dimmed (`suppressionStatus` in `pages/Monitoring/helpers.ts`).*

### DeviceDetail

- [x] **H: Interfaces tab fixed two-column tables overflow at 1280 and 1024** (`pages/DeviceDetail/InterfaceTab.tsx:162`).
- [x] **M: Overview charts have no loading or empty state** (`DeviceDetail.tsx:403`).
- [x] **M: Flow charts show raw bytes; rotated labels squash the Top Interfaces chart** (`FlowTab.tsx:195`, `InterfaceTab.tsx:151`).
- [x] **M: Help text promises an interface drill-down that does not exist; two help banners stacked** (`DeviceDetail.tsx:46`).

### GraphTemplates

- [x] **M: Templates, tree nodes and host-template assignments can be created but not edited or completed** (`pages/GraphTemplates/GraphTemplateDetailModal.tsx:69`, `GraphTreeDetailModal.tsx:62`, `HostTemplateModal.tsx:81`). *Done 2026-11: graph templates have an edit form and add/edit/delete for data series (built-ins stay read-only); host templates assign graph templates from a checklist; tree nodes can be edited, deleted, nested and pointed at a host or host graph. The item and node routes now check the parent template/tree, refuse built-in templates and reject parent cycles.*

### Topology

- [x] **H: MAC/IP/VLAN result tables are unstyled** — five columns in a 380px panel (`pages/Topology/TopologySearchPanel.tsx:245`, `:281`).
- [x] **H: Floating panels overlap and cover the map at 1024** *(verify in browser)* — search 380px, node details 380-460px, edge details fixed 480px (`TopologySearchPanel.tsx:131`, `NodeDetails.tsx:204`, `EdgeDetails.tsx:36`).
- [x] **M: Map height ignores what is stacked above it** — `calc(100vh - 280px)` (`Topology.tsx:2332`); the Path card is unbounded and pushes the map off screen; flash messages shift the toolbar.
- [x] **M: Toolbar overloaded** — 12 controls in one wrapping row, primary button mid-row, two search entry points, toggle labels change width (`Topology.tsx:1924`).
- [x] **M: Search dropdown likely painted under the map panels** *(verify in browser)* (`Topology.tsx:1973`).
- [x] **M: Add on-canvas zoom/fit controls** (`Topology.tsx:929`).
- [x] **M: Legend reuses colours for different meanings and draws link types as dots** (`Topology.tsx:2391`).
- [x] **M: NodeDetails uses its own ~22px tab bar instead of the shared `TabBar`** (`NodeDetails.tsx:358`).
- [x] **M: STP chip is always green, even when blocking** (`NodeDetails.tsx:593`).
- [x] **M: Reachability verdict filter shows no active state** (`Reachability.tsx:466`).
- [x] **M: Reachability renders up to 20,000 rows unpaginated** (`Reachability.tsx:659`).
- [x] **M: Reachability form has ~25 always-visible controls and 170-word help**; Sources multi-select needs Ctrl+click (`Reachability.tsx:176`, `SweepFilterFields.tsx:43`).

### CloudVisibility

- [x] **H: Summary stat cards are unstyled on the Topology, Flow and Traffic tabs** (`pages/CloudVisibility/TopologyTab.tsx:484`, `FlowTab.tsx:222`, `TrafficTab.tsx:214`). *Done 2026-11: all three use `StatGrid` / `StatTile`.*
- [x] **M: Half a screen of header before content**; the account filter shows on tabs that ignore it (`CloudVisibility.tsx:89`). *Done 2026-11: header is title, banner, tab bar and one help line; the provider/account filters sit in the TabBar trailing slot and the account filter is hidden on Accounts; provider capability cards became a badge row on the Accounts tab.*
- [x] **M: Form labels touch their inputs; Title Case labels with units in the name** (`SyncControls.tsx:56`, `FlowTab.tsx:72`, `AccountsTab.tsx:488`). *Done 2026-11: `form-group` / `form-label` with `useId` ids and sentence case on the Flow, Traffic, Policy and Topology filters, the sync settings and the account form; units are a suffix ("Interval (seconds)").*
- [x] **M: Flow/Traffic sync panel sits between the filters and the data; timelines render up to 10,080 table rows** (`FlowTab.tsx:102`, `:198`). *Done 2026-11: order is filters, summary, timeline, top list, sync section; timelines are a `TimeSeriesChart` (flow bytes, traffic total); the two tabs share `analytics.ts` / `AnalyticsParts.tsx` and `lib/useFlashMessage.ts`.*
- [x] **M: Policy tab shows Loading and empty together** (`PolicyTab.tsx:111`). *Done 2026-11: error, loading and empty are separate states with accurate messages; filters and drilldown no longer reload the views table.*
- [x] **M: Policy tables squeezed side by side; rules silently capped at 200; route-path tables overflow 320px cards** (`PolicyTab.tsx:38`, `:108`, `TopologyTab.tsx:344`). *Done 2026-11: tables stacked full width; rules load up to the API maximum of 2,000, render 200 at a time and show a callout when truncated (the API returns no total); route-path cards are full width with a scroll wrapper.*
- [x] **L: Accounts tab** — three primary "Add" buttons; nine-column table scrolls at 1280 (`AccountsTab.tsx:154`, `:199`). *Done 2026-11: one "Add cloud account" button; six columns. Not yet checked in a browser.*

### Settings

- [x] **M: Unsaved changes are lost silently on tab switch; the save model is mixed without signalling** (`pages/Settings/Settings.tsx:212`).
- [x] **M: 12-tab bar wraps to two rows at 1280** (`Settings.tsx:86`).
- [x] **M: Tab help describes features that do not exist** — density, SAML, password policy, log level (`Settings.tsx:35`).
- [x] **M: Same introduction shown up to four times per tab** (`Settings.tsx:201`, `NotificationsTab.tsx:295`, `SiemTab.tsx:150`).
- [x] **M: Auth and Discovery field alignment** — checkbox rows touch the next label or sit ~1rem above inputs; Notifications/SIEM patch with `marginTop: 1.4rem` (`AuthTab.tsx:731`, `DiscoveryTab.tsx:79`, `NotificationsTab.tsx:490`).
- [x] **M: Notifications, SIEM and Service Credentials tables** — unstyled tables, full-size row buttons, editors open below the table out of view, Test gives no feedback (`AuthTab.tsx:909`, `NotificationsTab.tsx:309`, `:409`, `SiemTab.tsx:160`, `:236`).

### Federation, Maintenance Windows, Network Tools

- [x] **H: Maintenance modal fields are unstyled** (`pages/MaintenanceWindows/MaintenanceWindowModal.tsx:164`). *Done 2026-11: fields use `.form-group` / `.form-label` / `.form-row` / `.form-check` / `.form-help` with linked labels, in a real `<form>` submitted from the footer.*
- [x] **M: Maintenance edit modal shows stale or blank data while loading, with Save enabled** (`MaintenanceWindowModal.tsx:70`). *Done 2026-11: the form mounts only after its window has loaded (spinner or `QueryError` until then, Save disabled), is seeded once per open, and the single-window query is not cached between opens.*
- [x] **M: Maintenance table is hand-built; state shown as lowercase text; own h2 under the tab bar** (`MaintenanceWindows.tsx:75`, `:117`). *Done 2026-11: heading removed (`.toolbar` with the New Window button), state and policy are `Badge`s, list load failure uses `QueryError`.*
- [x] **L: Nested scrollbars in the MAC history modals** (`MacTracking.tsx:906`, `:1046`). *Done 2026-11: the move-event log and MAC history bodies dropped their own height caps; the modal body is the only vertical scroller.*
- [x] **L: Traffic Analysis** — own range select instead of the shared time bar; sub-tab not in the URL (`TrafficAnalysis.tsx:68`, `:103`). *Done 2026-11: the view is in the path (`/network-tools/traffic/<view>`) through a nested `usePathTab`; the range select is gone, the shell's time bar shows on the tab and the window is clamped to 7d with `ClampedRangeHint` (`FLOW_RANGES` now shared from `api/networkTools.ts`).*

### Configuration

- [x] **M: Drift bulk actions fire n separate mutations with no error handling; two primary buttons in the toolbar** (`DriftTab.tsx:118`). *Done 2026-11: Resolve All is one `POST /api/config-drift/events/bulk-resolve` (shares `_bulk_close_drift_events` with bulk-accept); failures show an error dialog; Set Baseline is the only primary button in the toolbar.*
- [x] **M: "View Diff" expands inline in one view and opens a modal in the other**; ghost buttons with zero padding (`DriftTab.tsx:330`, `:502`). *Done 2026-11: every drift card expands its diff in place through one `DiffToggle` (`btn-secondary`); `DriftDiffModal` removed, its actions were already in the card menu.*
- [x] **M: Config viewers sized 480 / 400 / 220px**; a 400px diff inside a 1600px modal; search snippet margin bug (`BackupModal.tsx:70`, `UnifiedDiff.tsx:14`, `SearchTab.tsx:265`). *Done 2026-11: the config view, diffs and search snippets all take their size from `.drift-diff-viewer` (60vh on a page, the space left in the dialog in a modal); the snippet top margin applies.*
- [x] **M: Silent no-op submits** (`BackupPolicyModal.tsx:113`, `SetBaselineModal.tsx:62`, `CaptureSnapshotModal.tsx:39`). *Done 2026-11: each early return now sets a `FieldError` (group, credential, host, configuration); an empty latest snapshot is reported too.*
- [x] **L: Backups and drift events render as unbounded card lists** (`BackupsTab.tsx:350`, `DriftTab.tsx:159`). *Done 2026-11: both lists render 50 cards and grow through `useShowMore`; the five copies of the "Show more" button became `components/ShowMoreButton.tsx`.*

### IPAM

- [x] **M: Drilldown stat values overflow on large subnets; no thousands separators** (`SubnetDrilldown.tsx:53`). *Done 2026-11: every address count on the page goes through `lib/formatCount.ts` (thousands separators; scientific notation from 1e15, so an IPv6 /64 fits a tile). CloudVisibility uses the same helper.*
- [x] **M: Selected subnet is nearly invisible; the drilldown panel is not scrolled into view** (`Ipam.tsx:299`, `:416`). *Done 2026-11: the selected row uses the new `.data-table tr.row-selected` (primary tint and a left bar) with `aria-current`; its button reads "Selected"; the drilldown card scrolls into view when its top is off screen.*
- [x] **M: Inline button sizes instead of `btn-sm`; four primary buttons on the page** (`Ipam.tsx:917`, `:1101`). *Done 2026-11: every card and row button is `btn-sm` (drift row buttons sit in `.table-actions`); "+ Define Subnet" is the only primary button outside a form.*
- [x] **L: Inline drilldown forms reverse the button order** (`SubnetDrilldown.tsx:306`). *Done 2026-11: Cancel, then the primary action, right-aligned like a modal footer.*

### Upgrades and Software

- [x] **H: Software two-column grid has no breakpoint** *(verify in browser)* — the devices table gets ~350px at 1024 (`pages/Software/Software.tsx:330`).
- [x] **M: Software toolbar is crowded**; labels sit on the select bottom edge; full-size buttons (`Software.tsx:204`).
- [x] **M: Campaign viewer ordering** — history before actions, selection controls after the buttons they affect (`pages/Upgrades/CampaignViewerModal.tsx:833`, `:963`).

### Compliance, Deployments, RiskAnalysis, Reports

- [x] **M: Compliance scans run synchronously with only "Scanning…"; Fix All shows no progress** (`pages/Compliance/RunScanModal.tsx:187`, `FindingsModal.tsx:128`). *Done 2026-11: `POST /api/compliance/scan-bulk` and an assignment's `scan-now` return `202 {job_id}` and run on the shared `background_jobs` registry (one runner for both); `GET /api/compliance/scans/{job_id}` reports hosts done of total, violations and errors. `HostScanProgress` shows that with a `ProgressBar` in the Run Scan dialog and above the Assignments list (the job poll hook is shared with Meraki scans). Fix All shows "Fixing i of N: rule" with a bar and a running tally; Fix buttons are busy per rule. The single-host scan stays synchronous.*
- [x] **M: Up to 500 rows rendered as stacked cards with no sorting** (`Compliance.tsx:650`, `MerakiTab.tsx:339`). *Done 2026-11: host Scan Results / Host Status and Meraki Target Status / Scan Results are compact sticky-header `DataTable`s with click-to-sort headers (new shared `lib/useTableSort.ts` and `components/SortableTh.tsx`, `aria-sort` on the cell) and `useShowMore`. Results default to newest first, status lists to worst status first.*
- [x] **L: Two findings tables styled differently; second tab bar inside the Meraki tab; rules line not clamped; kind labels duplicated** (`FindingsModal.tsx:214`, `MerakiFindingsModal.tsx:43`, `MerakiTab.tsx:22`, `:62`). *Done 2026-11: both findings modals use `DataTable`, the shared `FindingResultCell`, the same sizes and a Close footer; the Meraki views are a `SegmentedControl` in a `.toolbar`; the profile rules line clamps to two lines (`.line-clamp-2`, full list in `title`); kind labels live in `merakiHelpers.ts`; `formatInterval` has one copy in `lib/datetime.ts`.*

## Monitoring Clarity & Drill-down (2026-12-11)

Goal: every place the monitoring feature lists a device, or another monitored
thing, says why it is listed and opens its detail in one click, with fewer
tabs, at the level of SolarWinds node details, Catalyst Center Device 360 and
NetBrain. The director works it as one mission per item, in list order. A
mission reads the rules and target layout below, its own item and the guide
`agent-index/frontend/monitoring-ux.md` (MC-01 writes it); it greps
`agent-index/generated/` for anything else and does not read the other items.

How every item ends: the covering tests pass as CI runs them
(run-tests-locally skill), `python tools/verify.py --strict <changed paths>`
passes, the guide's surface map rows it touched are true, and the item is
ticked with `*Done <date>: what changed; files: ...*`. A fact the next item
needs (a component name, an endpoint shape, a decision) goes in the guide, not
only in the Done note. Work left over goes into **MC-22**, never dropped.

### Survey (2026-12-11, static; MC-01 confirms it in the running app)

Paths are relative to `netcontrol/static/frontend/src/`.

- No shared device link: `/devices/${id}` is written by hand in
  `pages/Monitoring/AlertDetail.tsx`, `DevicesTab.tsx`, `PathHopsTable.tsx`,
  `QosTopDropsPanel.tsx`, `pages/Dashboard/AvailabilityPanel.tsx`,
  `DevicesPanel.tsx`, `TopDevicesPanel.tsx` and
  `components/AlertCorrelationLists.tsx`.
- A device is named with no link to its page in `pages/Monitoring/`
  `AvailabilityTab.tsx`, `CapacityTab.tsx`, `EventsTab.tsx`,
  `PathTestsTab.tsx`, `ProbesTab.tsx`, `RouteSnapshotsModal.tsx`,
  `RulesTab.tsx`, `SlaTab.tsx`, `SlaTargetsTab.tsx`, `SuppressionsTab.tsx`
  and in `pages/Dashboard/` `BackupStatusPanel.tsx`,
  `BandwidthTrendPanel.tsx`, `DashboardViewer.tsx`, `Panel.tsx`. The alert
  rows of `pages/Monitoring/AlertsTab.tsx` and
  `pages/Dashboard/AlertsSection.tsx` open the alert, not the device.
- Details open as six unlike modals held in component state, so none can be
  linked to: `AccessPointHistoryModal`, `CertificateDetailModal`,
  `ProbeResultsModal`, `PathTestDetailModal`, `ServiceDetailModal`,
  `TopologyEntityMetricsModal`.
- The device page (`pages/DeviceDetail/DeviceDetail.tsx`) has twelve tabs, the
  tab is not in the URL, open alerts load only on its Alerts tab, and nothing
  above the tabs says why the device is flagged.
- Monitoring has 7 tabs and 21 sub-tabs (`Monitoring.tsx` `TABS`,
  `monitoringTabs.ts`, `configureTabs.ts`, `serviceMonitoring.ts`), and
  Availability adds a third row (`AVAILABILITY_TABLE_VIEWS` in `helpers.ts`).
- An alert with no inventory host (a probe, a path test, a vendor feed) is not
  in the Alerts list: `monitoring_alerts.host_id` is NOT NULL (see **Network
  path testing** and **Synthetic monitoring probes** above).
- The numbers of the Devices summary strip (IF Down, VPN Down, Open Alerts)
  open nothing.

### Rules

1. **One click to the device.** Wherever an inventory device is named (a row,
   a tile, a list item, a legend, a modal) its name links to its device page,
   through the one shared component.
2. **Say why.** A row that is listed because something is wrong carries one
   plain line: what was measured, against what, since when, and what raised
   it. A status badge alone is not a reason. The server supplies the facts and
   one frontend module writes the line.
3. **The device page answers first.** It opens with the device's state and
   every open reason it is flagged, each a link to the alert, interface,
   certificate, SLA target, probe or service behind it; "Nothing open" when
   clean.
4. **Everything has a detail.** A monitored thing that is not an inventory
   device (an access point, an integration entity, a probe, a path test, a
   service, a certificate) opens one kind of detail view with the same parts:
   state, why, history, related alerts and the inventory device it belongs
   to. The view has a URL.
5. **Counts open what they count.** A number in a summary strip or a tile
   links to the list filtered to those rows.
6. **Fewer tabs.** A tab that only shows more about a row of another tab
   becomes that row's detail. Views of one kind of thing differ by a filter,
   not a tab. No third tab row. An old URL redirects to where its content
   went, query and hash kept (`MOVED_MONITORING_PATHS`).
7. **Back works.** Filter, sort and page live in the URL, so Back from a
   detail returns to the same list.
8. **Keyboard and names.** A clickable row works from the keyboard
   (`lib/clickable.ts`) and a link's text names its target.
9. **Nothing lost, nothing opened up.** No function is removed without a new
   home. A new or changed route has the authorization of the routes it reads
   beside (the per-group host scope too). The vendor parity standard
   (`AGENTS.md`) holds for integration entities.

### Target layout

Decided 2026-12-11. A mission that finds a reason against a step writes it in
the guide and takes the nearest step that keeps the rules.

| Where | Today | Target |
|-------|-------|--------|
| Monitoring > Devices | Devices, Wireless, Certificates | unchanged |
| Monitoring > Alerts | Alerts, Vendor alerts | one list, no sub-tab row: device, probe, path test and vendor alerts and the check findings by the Source filter; feed settings under Configure |
| Monitoring > Events | Syslog & traps, Security (IDS) | unchanged |
| Monitoring > Availability & SLA | Devices, Integrations, SLA, each with Current state / Outages / State changes | Devices, Integrations, SLA; no third row: the state table with the period's outages under it, and a row opens that device's or entity's outages and state changes |
| Monitoring > Services | Services, Probes, Path tests | unchanged |
| Monitoring > Capacity | one view | unchanged |
| Monitoring > Configure | 8 sub-tabs | 5: Rules (metric, syslog and trap rules by a Kind filter), Suppressions, SLA Targets, OID Profiles, Graphs (templates, host templates, trees) |
| Device page | 12 tabs | 7: Overview, Interfaces (errors and QoS per interface), Routes, Flow, Timeline (alerts, syslog, changes, up / down in one list by kind), Compliance, Hardware (certificates with it) |

### Items

- [x] **MC-01 [hard]: Guide and surface map** - write
  `agent-index/frontend/monitoring-ux.md` (under the guide byte limit of
  `tools/check_rules.py`): the rules and target layout above, and a surface
  map with one row per place a device or monitored thing is listed in
  `pages/Monitoring/`, `pages/Dashboard/`, `pages/DeviceDetail/`, the topology
  details pane and Inventory: URL, component file, what a row is, what a click
  opens today, the reason shown today, the gap, the MC item that closes it.
  Confirm the survey in the running app (verify-plexus skill). Add the guide
  to **Where to start** in `agent-index/README.md` and this backlog's name to
  the work-todo-item skill triggers. A gap no item covers is added to the
  item it belongs with. *Finish: every component file in those folders that
  renders a host name, entity name or status badge has a row; the walk test
  (walk-test-agent-index skill) routes "make a monitoring row clickable" to
  the guide.* *Done 2026-12-11: guide with the rules, the target layout,
  the survey confirmed on a seeded dev database (corrections under "Survey"
  in the guide; the topology details pane from the code only, it opens from
  a canvas click) and a surface map of 41 rows over 79 component files;
  gaps added to MC-02, MC-03, MC-05, MC-06, MC-08, MC-11 and MC-15; Where to
  start row, work-todo-item trigger, walk test task; files:
  agent-index/frontend/monitoring-ux.md, agent-index/README.md,
  .claude/skills/work-todo-item/SKILL.md,
  .claude/skills/walk-test-agent-index/SKILL.md, TODO.md,
  agent-index/generated/ (rebuilt).*
- [x] **MC-02: One device link** - a shared `DeviceLink` component and a
  `devicePath(hostId, tab?)` helper; the device page tab moves into the URL
  (`/devices/:hostId/:tab?`, old links still open Overview); every hand-built
  `/devices/${...}` in `src/` uses them; a `tools/check_rules.py` rule fails
  on a new hand-built one; a device link's text is the device's name (not
  "Host #<id>", as in `components/AlertCorrelationLists.tsx`). *Finish: the rule passes, vitest covers the helper,
  the link and the tab URL, and Back from a device page returns to the list
  it came from.* *Done 2026-12-11: `DeviceLink` and
  `lib/devicePath.ts` (`devicePath`, `DEVICE_ROUTE`, `DEVICE_TABS`,
  `deviceLabel`); the device page tab is the URL's (`/devices/<id>/<tab>`,
  bare path = Overview, a tab change replaces the history entry, the Back
  button goes back when opened from the app); all 27 hand-built links in
  `src/` replaced, device names also linked in Alerts, Availability and the
  SLA detail modal; correlated alerts carry `hostname` (no more "Host #");
  `check_rules.py` rule `device-link` (with `//` pragmas); files:
  netcontrol/static/frontend/src/lib/devicePath.ts (+test),
  src/components/DeviceLink.tsx (+test), src/pages/DeviceDetail/DeviceDetail.tsx
  (+test), src/App.tsx, src/api/deployments.ts,
  src/components/AlertCorrelationLists.tsx, ChangeManagement/ChangeLogTab.tsx,
  Circuits/CircuitsTab.tsx, Dashboard/{AvailabilityPanel,DevicesPanel,TopDevicesPanel}.tsx,
  Dcim/{CablesTab,RacksTab}.tsx, DeviceDetail/HostDependencies.tsx,
  Hardware/{ChangesTab,ComponentsTab,parts}.tsx, Inventory/HostPanel.tsx,
  Monitoring/{AlertDetail,AlertsTab,AvailabilityTab,DevicesTab,PathHopsTable,QosTopDropsPanel,SlaTab}.tsx,
  NetworkTools/TrafficAnalysis.tsx, Software/LifecycleTab.tsx,
  Virtualization/ClustersTab.tsx; netcontrol/neighbor_alerts.py,
  routes/db/monitoring.py, tests/test_down_root_cause.py,
  tools/check_rules.py, tests/test_check_rules.py,
  agent-index/frontend/monitoring-ux.md, agent-index/frontend/shared-ui.md,
  TODO.md, agent-index/generated/ (rebuilt).*
- [x] **MC-03 [hard]: Health reasons on the server** - one module that
  answers "what is the state of this host and why": the open reasons in order
  of severity (host down as root cause or unreachable behind which host, open
  alerts with their measured value, threshold, rule and start, critical
  interfaces down, SLA targets missed, certificates expiring, failing probes
  and services the host is a member of, a UPS or NAS vendor state in fault),
  with suppression and maintenance state. `GET /api/monitoring/hosts/{host_id}/health` returns it; the list
  routes (`GET /api/monitoring/polls`, `GET /api/dashboard`) carry per host
  the state, the top reason and the open alert count without a query per
  host. Reuse `netcontrol/host_reachability.py` and
  `netcontrol/routes/topology_monitoring.py` (the status overlay's aggregate)
  so there is one copy. Each alert in `GET /api/monitoring/alerts` carries the
  facts of its reason line. *Finish: pytest covers every reason kind, a clean
  host, the per-group host scope (a user sees no reason of a host outside
  their groups) and the query count of the list routes; add-api-endpoint and
  add-monitoring-metric-or-alert skills followed.*
  *Done 2026-12-11: `netcontrol/host_health.py` answers state and reasons
  (reachability from `annotate_host_reachability`, suppression, maintenance
  and alert counts from `topology_monitoring`; vendor faults from the
  vendors' own alert checks), every reason one shape, an alert of a thing
  merged into its reason; `GET /api/monitoring/hosts/{host_id}/health`;
  `health` summary on the polls and Dashboard rows (fixed statement count,
  tested); `reason` and `rule_name` on each alert. Shapes under Decisions in
  `agent-index/frontend/monitoring-ux.md`. Files: `netcontrol/host_health.py`,
  `routes/db/host_health.py`, `routes/database.py`, `routes/db/monitoring.py`,
  `routes/db/vendor_status.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/services.py`, `netcontrol/routes/topology_monitoring.py`,
  `netcontrol/app.py`, `tests/test_host_health.py`, `docs/monitoring.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
- [x] **MC-04: Device page health header** - above the tab bar of the device
  page, on every tab: the state, then each open reason from MC-03 as one line
  and a link (alert detail, the interface, the certificate, the SLA target,
  the probe or service), the suppression or maintenance window in force, and
  "Nothing open" when clean. One module (`lib/`) turns the server's reason
  facts into the line; `pages/Monitoring/alertOrigin.ts` joins it or is
  reused, not copied. *Finish: vitest covers each reason kind, the clean
  state and a device the user may not read; the header is on the verify-plexus
  device page journey with a screenshot.*
  *Done 2026-12-11: the device page opens, on every tab, with a health header (state badge, open alert count, one line and link per reason, suppression and maintenance in force, "Nothing open"); `lib/healthReason.ts` writes every reason line and link, and `alertOrigin.ts` now sorts alerts through its `alertOriginKind`; files: `netcontrol/static/frontend/src/lib/healthReason.ts`, `lib/healthReason.test.ts`, `pages/DeviceDetail/DeviceHealthHeader.tsx`, `DeviceHealthHeader.test.tsx`, `DeviceDetail.tsx`, `DeviceDetail.test.tsx`, `pages/Monitoring/alertOrigin.ts`, `pages/Monitoring/helpers.ts`, `api/monitoring.ts`, `api/deviceDetail.ts`, `.claude/skills/verify-plexus/features/device-page.md`, `device-page.sql`, `features/README.md`, `agent-index/frontend/monitoring-ux.md`, `TODO.md`.*
- [x] **MC-05 [hard]: Device page, 12 tabs to 7** - per the target layout:
  interface errors and QoS become parts of an interface's row detail under
  Interfaces; Alerts, Syslog and Changelog become one Timeline with a Kind
  filter that also lists up / down changes; Certificates joins Hardware. Each
  alert of the Timeline opens its alert page, and Correlate
  (`AlertCorrelationModal`) moves there or onto it. Old tab names in a URL
  land on the new home. *Finish: nothing the twelve tabs
  showed is missing (list each old tab's parts and their new place in the
  guide), vitest covers the Timeline merge and the redirects, the device page
  journey is updated.*
  *Done 2026-12-11: seven tabs (`DEVICE_TABS`); an interface name opens its
  row detail (`?if=`: traffic, errors and events, QoS classes) and Errors and
  QoS by interface sits under the tables; Timeline merges alerts (alert page
  link, Correlate), syslog, changes and up / down (`?kind=`); certificates
  under Hardware; old tab URLs land on their new home (`MOVED_DEVICE_TABS`),
  query and hash kept; each old tab's parts and their place are in the
  guide's Decisions; journey run (PASS). Files:
  `lib/devicePath.ts`, `lib/devicePath.test.ts`, `lib/healthReason.ts`,
  `lib/healthReason.test.ts`, `api/deviceDetail.ts`,
  `components/DeviceLink.test.tsx`, `pages/DeviceDetail/DeviceDetail.tsx`,
  `DeviceDetail.test.tsx`, `DeviceHealthHeader.test.tsx`, `TimelineTab.tsx`,
  `TimelineTab.test.tsx`, `timeline.ts`, `timeline.test.ts`,
  `InterfaceDetail.tsx`, `interfaceParts.ts`, `interfaceParts.test.ts`,
  `InterfaceTab.tsx`, `InterfaceTab.test.tsx`, `ErrorTrendingTab.tsx`,
  `QosTab.tsx`, `qos.ts`, `pages/Monitoring/CertificatesTab.tsx`,
  `DeviceCertificates.tsx`, `certificates.ts` (under
  `netcontrol/static/frontend/src/`); `docs/monitoring.md`,
  `docs/certificate-monitoring.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`,
  `.claude/skills/verify-plexus/features/device-page.md`.*
- [x] **MC-06: Monitoring > Devices** - Devices: each device shows its state
  with the top reason line and an open alert count that opens its alerts; the
  whole card or row opens the device page; the poll History modal
  (HostHistoryModal, also opened from the alert rows) becomes part of the
  device page; the summary strip numbers open the filtered list; a "Problems only" filter in the URL. Wireless: an access
  point's detail has a URL, says why it is down or busy and links its
  controller's device page. Certificates: the detail has a URL, says why the
  certificate is flagged and links its device. *Finish: vitest per view, rules
  1, 2, 4, 5 and 7 hold on the three views.* *Done 2026-12-12: a device card
  shows its health state, top reason line and open alert count (opens Alerts
  `?host=`), the card and name open the device page, the strip counts open
  the filtered list (`?down=if_down|vpn_down`) or Alerts, "Problems only"
  (`?problems=1`, server `problems=true`); search, filters and page in the
  URL (`useFilterOffsetParam`); the poll history moved to the device page's
  Overview (`PollHistory.tsx`). Wireless: reason lines per AP, controller
  linked, AP detail at `?ap=<id>` with why, controller device page and
  alerts link; filters in the URL. Certificates: device linked, reason
  lines, detail at `?cert=<key>` with why, device page and alerts link;
  filter and search in the URL. Files: `netcontrol/routes/monitoring.py`,
  `routes/db/monitoring.py`, `tests/test_host_health.py`,
  `src/api/monitoring.ts`, `src/lib/useFilterOffset.ts` (+ test),
  `src/pages/Monitoring/DevicesTab.tsx` (+ test), `devicesList.ts` (+ test),
  `WirelessTab.tsx` (+ test), `AccessPointTable.tsx`,
  `AccessPointHistoryModal.tsx`, `wireless.ts` (+ test),
  `CertificatesTab.tsx` (+ test), `CertificateTable.tsx`,
  `CertificateDetailModal.tsx`, `certificates.ts`,
  `src/pages/DeviceDetail/DeviceDetail.tsx`, `PollHistory.tsx`,
  `docs/monitoring.md`, `docs/certificate-monitoring.md`,
  `docs/api-reference.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`.*
- [x] **MC-07 [hard]: Alerts with no inventory host** - a migration lets
  `monitoring_alerts` hold an alert whose subject is not an inventory host (a
  subject kind, reference and name beside a nullable `host_id`); probes, path
  tests and the vendor feeds raise and resolve through it and send recovery
  notifications; every query, route, MCP tool and report that joins on
  `host_id` still answers right; who may read a hostless alert is who may read
  its subject today. Closes the two "not on the Alerts tab" notes under
  **Network path testing** and **Synthetic monitoring probes**. *Finish:
  add-db-table-or-query skill followed, the migration tested up from the
  previous schema, pytest covers raise, resolve, recovery notice and
  authorization for each subject kind, `agent-index/generated/impact/` callers
  of `monitoring_alerts` checked one by one.*
  *Done 2026-12-12: migration 0191 makes `monitoring_alerts.host_id` nullable and adds `subject_kind` (`probe`, `path_test`, `vendor_alert`), `subject_ref` and `subject_name`, a host-or-subject check (NOT VALID) and a subject index; `deliver_alert` takes the subject and always writes an alert row when given one (on the host, else hostless); probes, path tests, the vendor feeds and the Meraki feed pass it and resolve by dedup key whether or not there is a host; `resolve_monitoring_alerts` fires a new resolved hook for alerts with a subject, `notification_channels.on_alert_resolved` sends the recovery notice (RESOLVED title, PagerDuty `resolve`, webhook `monitoring.alert.resolved`). The 69 impact callers were checked one by one: the alert list, count, acknowledge-matching, summary open count and escalation now `LEFT JOIN hosts`; per-host readers (topology overlay, host health) skip NULL hosts; SLA, deployment correlation and the host-keyed readers stay host-only; detail, correlation, acknowledge and bulk acknowledge already 404 / skip a NULL host for scoped callers, so a hostless alert is for unrestricted callers only (the scope of probes, path tests and feed entries today); MCP `list_alerts` and ChatOps name the subject. Frontend: `host_id` nullable in `MonitoringAlert`/`DashboardAlert`, `alertSubjectName` (`lib/healthReason.ts`) names a hostless alert on Alerts, the alert page (no device buttons) and the Dashboard; a feed row's "Device alert" reads "Alert raised". Service alerts still go to the channels only (no subject kind yet), left to MC-22. Files: routes/database.py, routes/migrations/0191_hostless_alerts.py, routes/db/monitoring.py, routes/db/topology_overlay.py, routes/db/host_health.py, netcontrol/app.py, netcontrol/routes/topology_availability.py, netcontrol/routes/synthetic_probes.py, netcontrol/routes/path_tests.py, netcontrol/routes/vendor_alerts.py, netcontrol/routes/meraki_alerts.py, netcontrol/routes/notification_channels.py, netcontrol/mcp/tools/monitoring.py, netcontrol/chatops/commands.py, frontend src/api/monitoring.ts, src/api/dashboard.ts, src/lib/healthReason.ts (+ test), src/pages/Monitoring/AlertsTab.tsx, AlertDetail.tsx, alertFeed.ts, src/pages/Dashboard/AlertsSection.tsx, tests/test_hostless_alerts.py (new), tests/test_synthetic_probes.py, test_path_tests.py, test_cato_alerts.py, test_meraki_alerts.py, test_cloud_alerts.py, docs/monitoring.md, alert-notification-channels.md, path-tests.md, service-monitoring.md, cato-alerts.md, meraki-alerts.md, agent-index/frontend/monitoring-ux.md, CHANGELOG.md.*
- [x] **MC-08 [hard]: One Alerts list, a complete alert page** - the Vendor
  alerts sub-tab goes: its alerts and check findings are rows of the one list
  under the Source filter, its feed settings and Run / Poll buttons move under
  Configure, `/monitoring/alerts/vendor` redirects. Each row: severity, the
  subject as a link (device or entity detail), the reason line, since when,
  state. Each Right now row links to what it counts. The alert page adds what
  is missing of: the measured value against the threshold over time, the
  alert's own timeline (raised, notified on which channel, acknowledged,
  cleared), the rule that raised it as a link, related alerts, and the
  actions Suppress and Open device; Route history (`RouteSnapshotsModal`)
  opens from the alert page. *Finish: vitest covers the list, the
  redirect and each new part; the alerts journey is updated.*
  *Done 2026-12-12: Alerts is one list with no sub-tab row; `/monitoring/alerts/vendor` redirects to it (`MOVED_MONITORING_PATHS`). The Source filter (`ALERT_SOURCE_FILTERS`) adds Devices, Probes, Path tests and the two Cato checks to the integrations (server: `_alerts_where` `device`, `probe`, `path_test` by subject kind, `cato-egress`, `cato-shared-hosts` by alert type, so list, count and acknowledge-matching agree); a vendor feed or check Source adds its own entries under the list (`AlertSourceEntriesPanel`: the old feed panels, entry subject linked to its matched device, and the check findings). Feed settings with Poll Now and the checks' Run Check are under Configure > Alert Feeds (`AlertFeedsTab`; the settings stay under Topology > Sources and Cloud Visibility too). Each row: severity and state badges, subject link (`DeviceLink`, or `alertSubjectLink` to the probe / path test list or the feed's Source), the reason line (`reasonLine`), "Since", the rule as a link (`?rule=<id>` opens its editor in Alert Rules). Right now's device rows open the Devices list filtered (`?problems=1`, `?down=if_down`). The alert page adds Value over time (stored samples of the metric, threshold line, raised / acknowledged / cleared marks; `alertDetailParts.ts`), a Timeline (raised, each channel notice delivered or given up, escalated, last seen, acknowledged, cleared, recovery; new table `monitoring_alert_notifications`, migration 0192, written by the channel loop, returned as `notifications` by `GET /api/monitoring/alerts/{id}`), Suppress (the suppression form on the device and metric), Route history (route churn), Open <subject> for an alert with no device; Related was already there. Files: routes/database.py, routes/migrations/0192_alert_notifications.py (new), routes/db/monitoring.py, netcontrol/routes/notification_channels.py, netcontrol/routes/monitoring.py, tests/test_alert_one_list.py (new), frontend src/App.tsx, src/api/monitoring.ts, src/lib/breadcrumbs.ts (+ test), src/lib/pageLoaders.ts, src/components/navVisibility.test.ts, src/pages/Dashboard/criticalIssues.ts (+ test), src/pages/Monitoring/AlertViewsTab.tsx, AlertsTab.tsx (+ test), AlertDetail.tsx (+ test), alertDetailParts.ts (+ test, new), AlertSourceEntriesPanel.tsx (new), AlertFeedsTab.tsx (+ test, new), AlertFeedPanel.tsx (+ test), alertFeed.ts (+ test), MerakiAlertsPanel.tsx, VendorAlertsPanel.tsx, CatoCheckPanel.tsx, CatoEgressPanel.tsx, CatoSharedHostPanel.tsx, ConfigureTab.tsx, configureTabs.ts, RulesTab.tsx (+ test), closedModals.test.tsx, SuppressionsTab.tsx, helpers.ts, monitoringTabs.ts, monitoringRoutes.test.tsx, MonitoringSubTabs.test.tsx, Monitoring.tsx, vendorAlertFeeds.ts; removed VendorAlertsTab.tsx, CatoAlertsPanel.tsx; docs/monitoring.md, cato-alerts.md, cloud-alerts.md, meraki-alerts.md, path-trace.md, agent-index/frontend/monitoring-ux.md, overview.md, conventions.md, .claude/skills/verify-plexus/features/alerts-and-alert-detail.md, monitoring-tabs.md, integration-mutes.md, CHANGELOG.md.*
- [x] **MC-09 [hard]: Check, partway** - run every CI step that covers the
  files MC-01 to MC-08 changed (their Done notes list them), as
  `.github/workflows/ci.yml` runs them; fix failures at the root; rebuild the
  index; re-read the guide against the code. No new feature. *Finish: each
  step's result is in the Done note, with the steps that could not run here
  named.*
  *Done 2026-12-12: build-test: `ruff check .` pass; `ruff format --check` on the 32 backend files pass; `mypy netcontrol templates` pass; update check (`tools/upgrade_check.py --from-ref HEAD`, migrations 0191 and 0192) pass; wiki check pass; agent index rebuilt; pytest (CI's console script, -n 4, scratch Postgres 16) on the 53 files `verify.py` plans for the backend files: 1340 passed, 1 failed, `test_check_rules.py::test_repository_follows_the_rules`, from two doc sizes: the guide (fixed, it is under 20480 bytes again, with 25 to spare: the next item that adds to it trims first) and `.claude/skills/add-compliance-rule-or-profile/SKILL.md` (3311 of 3072 bytes, an uncommitted edit outside this backlog, left to its owner; `check_rules.py` fails on it alone); bandit: one Medium (B104) in `netcontrol/compliance_checks.py`, an untracked file outside this backlog, left to its owner. frontend: `npm run lint` pass (one old warning, `Inventory.tsx`); `npm run typecheck` pass; `vitest related` on the 77 frontend files: 72 files, 574 tests pass. secret-scan: gitleaks on copies of the changed files: no leaks. Guide re-read against the code: every file, constant and function it names exists, tab counts match; one line fixed (the device tabs come from `DEVICE_TABS` in `lib/devicePath.ts`). Not run here, left to CI: the full suite with the coverage gate and `coverage_gate.py`, `npm run build`, `npm run audit:gate`, pip-audit and SBOM, the lock, compose, shellcheck and systemd checks (no file of theirs changed), gitleaks over git history. Files: agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-10: Monitoring > Events** - Syslog & traps and Security (IDS): the
  device of an event links to its page; a sender that is not in the inventory
  says so; an event that raised an alert links to it and names the rule; an
  event row opens the full message with its decoded fields. *Finish: vitest
  per view, rules 1, 2 and 7 hold.*
  *Done 2026-12-12: the sender (Syslog & traps) and the device (Security)
  link to the device page through `DeviceLink`, else show a "Not in
  inventory" badge; an Alert column links the alert the event raised or
  counted on, named with its rule (`Alert #<id>: <rule>`), found again by
  `netcontrol/event_alerts.py` (rule match and dedup key, alert open when
  the event arrived); a row (keyboard too) opens `?event=<id>`: the full
  message, facility, transport, decoded tag / program / text or trap name,
  OID and varbinds, and the rules it raises or clears (new
  `GET /api/metrics/events/{id}`, host scope; a trap's raw datagram is never
  returned); a Security row opens every field. Filters, search and page live
  in the URL; Configure > Syslog Rules' unknown senders link to their
  messages. Files: netcontrol/event_alerts.py,
  netcontrol/routes/metrics_engine.py, netcontrol/routes/security_events.py,
  routes/db/syslog_rules.py, tests/test_event_alerts.py,
  tests/test_opnsense_ids_alerts.py, api/monitoring.ts,
  api/securityEvents.ts, pages/Monitoring/EventsTab.tsx, EventDetailModal.tsx,
  EventParts.tsx, SecurityTab.tsx, SecurityEventDetailModal.tsx,
  SyslogActivitySection.tsx, events.ts, securityEvents.ts, EventsTab.test.tsx,
  SecurityTab.test.tsx, events.test.ts, docs/monitoring.md,
  docs/api-reference.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MC-11 [hard]: Monitoring > Availability & SLA** - no third tab row
  (target layout). Devices: the device links to its page; a row opens its
  outages and state changes for the period. Integrations: an entity opens one
  detail view with a URL: state, why (the vendor's reported status and
  reason, the root cause entity), outages, state changes, measurements, mute
  state, related alerts and the matched inventory device; every provider the
  panel lists gets the same view (vendor parity). SLA: a missed target says
  by how much against which target and links the outages that caused it; the
  SLA host detail (SlaHostDetailModal) gets a URL or joins the device page.
  Old `?view=` or tab links land right. *Finish: vitest covers the merged
  page, the entity view for at least three providers and the SLA reason;
  the monitoring-tabs journey is updated.* *Done 2026-12-12: Devices and Integrations are one page each (state
  table, then "Outages in the last N days"; no table tabs, an old `?view=`
  lands there), period in `?days=`, Devices' group in `?group=`. A device
  row opens `?host=<id>` (its outages and state changes, links to its
  device page and SLA detail); an integration row or outage name opens the
  entity view `?entity=<provider>:<org>:<type>:<id>`, one for every
  provider: state, why (vendor status, root cause it is down behind, not
  collected, SLA), reported status, matched inventory device, uptime, mute
  with Mute / Unmute, SLA targets with the miss line, outages, state
  changes, measurements (was the Measurements modal) and related alerts.
  New `GET /api/availability/topology/entity`; summary entities carry
  `behind`; `get_monitoring_alerts(dedup_key=)`. SLA: no Trends tab row
  (its daily charts are in the device's SLA detail), a row opens
  `?host=<id>`, its name the device page, a missed target says by how much
  against which target and window (`slaMiss.ts`) and an uptime target
  links its outages; `reasonLink` opens the SLA detail. The cross-entity
  State changes table is per device / entity now. Files:
  routes/db/topology_availability.py, routes/db/monitoring.py,
  netcontrol/routes/monitoring.py, tests/test_topology_availability.py,
  frontend src/api/monitoring.ts, api/monitoringTopologyMutes.test.ts,
  lib/healthReason.ts (+ test), pages/Monitoring/AvailabilityTab.tsx
  (+ test, new), AvailabilityHostDetail.tsx (new),
  AvailabilityPeriodSelect.tsx, TopologyAvailabilityPanel.tsx (+ test),
  TopologyEntitiesView.tsx (+ test), TopologyEntitiesTable.tsx,
  TopologyOutagesTable.tsx (+ test), TopologyEntityDetail.tsx (+ test,
  new), TopologyEntityMeasurements.tsx (new), useEntityMute.ts (new),
  topologyEntities.ts (+ test), slaMiss.ts (+ test, new), SlaTab.tsx
  (+ test), helpers.ts; removed TopologyEntityMetricsModal.tsx;
  docs/monitoring.md, sla-monitoring.md, meraki-topology.md,
  opnsense-topology.md, api-reference.md, CHANGELOG.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md,
  integration-mutes.md, agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-12: Monitoring > Services** - Services, Probes, Path tests: each
  detail has a URL; a service says which member or redundancy group brought
  it down and links each member; a probe or path test says why it failed (the
  last error, the hop) and links its inventory device and its alerts in the
  one Alerts list. *Finish: vitest per view, rules 1, 2, 4 and 7 hold.*
  *Done 2026-12-12: each detail is a parameter of its list (`?service=`,
  `?probe=`, `?path_test=`, `lib/serviceMonitoringPaths.ts`, opened by
  `useDetailParam`; a gone id says "not found"); the services list keeps
  `?days=`. Rows and details carry the why (`serviceCauses` /
  `serviceReasonLine`, `probeReasonLine`, `pathTestReasonLine` with the
  farthest hop that answered); members, probe and path test hosts and the
  last answering hop link their device; details link their alerts in the
  Alerts list by Source and name (`subjectAlertsLink`). `reasonLink` and
  `alertSubjectLink` open the details. Frontend only. Files: frontend src
  lib/serviceMonitoringPaths.ts (+ test, new), lib/useLinkedParam.ts,
  lib/healthReason.ts (+ test), pages/Monitoring/ServiceListTab.tsx
  (+ test), ServiceDetailModal.tsx, ServiceMonitoringParts.tsx,
  ProbesTab.tsx (+ test), ProbeResultsModal.tsx, PathTestsTab.tsx
  (+ test), PathTestDetailModal.tsx, services.ts (+ test), probes.ts
  (+ test), pathTests.ts (+ test), serviceMonitoring.ts (+ test),
  helpers.ts, AlertsTab.test.tsx, AlertDetail.test.tsx;
  docs/service-monitoring.md, path-tests.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, shared-ui.md, TODO.md.*
- [x] **MC-13: Monitoring > Capacity** - the capacity table, DHCP pools and
  QoS top drops: each device links to its page; each row says why it is
  listed (the threshold, the projection date, the level) and opens the chart
  of that metric on the device page or the pool's history by URL. *Finish:
  vitest per panel, rules 1, 2 and 5 hold.*
  *Done 2026-12-12: threshold estimates link the device, say why
  (`capacityReasonLine`) and open the metric chart on Overview `?metric=`;
  DHCP pools link the device, say why (`dhcpPoolReason`), history
  `?pool=<id>`; QoS top drops say why (`qosDropReason`) and open the
  interface detail; Capacity and pool filters in the URL. Rule 5: no count
  tile on the page (the level counts sit in the filter's options). Files:
  netcontrol/static/frontend/src/pages/Monitoring/CapacityTab.tsx (+ test),
  capacity.ts (+ test), DhcpPoolsPanel.tsx (+ test), dhcpPools.ts
  (+ test), QosTopDropsPanel.tsx (+ test); pages/DeviceDetail/DeviceDetail.tsx
  (+ test), qos.ts (+ test); lib/devicePath.ts; docs/monitoring.md,
  CHANGELOG.md, agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-14 [hard]: Monitoring > Configure, 8 sub-tabs to 5** - per the
  target layout: Rules lists metric, syslog and trap rules with a Kind
  filter; Graphs holds templates, host templates and trees; the alert feed
  settings moved by MC-08 sit here. Each rule shows how many open alerts it
  raised, as a link to the Alerts list filtered to it; a rule, suppression or
  SLA target scoped to one host links that host. Old paths redirect
  (`MOVED_MONITORING_PATHS`, `configureTabs.ts`), gates unchanged
  (`agent-index/generated/feature-keys/`). *Finish: vitest covers the gating
  of every sub-tab for a user with and without each feature, the redirects
  and the Kind filter; the monitoring-tabs journey is updated.*
  *Done 2026-12-12: Configure has five sub-tabs: Rules (metric, syslog and
  trap rules and the vendor alert feeds as sections, `?kind=` filter; the
  feeds are a fourth Kind rather than a sixth sub-tab), Suppressions, SLA
  Targets, OID Profiles, Graphs (templates, host templates, trees as
  sections); each rule shows its unacknowledged alerts as "N open", a link
  to Alerts `?rule=<id>` or `?metric=` (new `rule_id` filter on the list,
  its total and acknowledge-matching; new `GET
  /api/monitoring/alert-counts/by-rule`, object scope); a one-device scope
  of a rule, suppression or SLA target links the device (`ScopeLabel`); the
  five old paths redirect through `MOVED_MONITORING_PATHS` (a `to` with a
  query or hash merges, `lib/redirectTarget.ts`); gates unchanged
  (`monitoring`, Graphs `graph-templates`). Files: routes/db/monitoring.py,
  netcontrol/routes/monitoring.py, tests/test_monitoring_list_paging.py;
  under netcontrol/static/frontend/src/: api/monitoring.ts, App.tsx,
  components/PathRedirect.tsx, components/navVisibility.test.ts,
  lib/redirectTarget.ts (+ test), pages/Monitoring/configureTabs.ts,
  monitoringTabs.ts, ConfigureTab.tsx (+ test), ConfigureRulesTab.tsx,
  GraphsTab.tsx, RuleAlertCount.tsx, ruleAlerts.ts (+ test),
  ScopeLabel.tsx, RulesTab.tsx (+ test), SyslogRulesTab.tsx,
  TrapRulesSection.tsx, SuppressionsTab.tsx, SlaTargetsTab.tsx,
  AlertsTab.tsx (+ test), helpers.ts, AlertFeedsTab.tsx (+ test),
  Monitoring.tsx, MonitoringSubTabs.test.tsx, monitoringRoutes.test.tsx,
  closedModals.test.tsx, AlertDetail.tsx (+ test), alertOrigin.ts, and
  comments in AlertFeedPanel, AlertViewsTab, CatoCheckPanel,
  MerakiAlertsPanel, VendorAlertsPanel, vendorAlertFeeds, syslogRules,
  SyslogActivitySection, Settings/EventReceiversTab.tsx; docs/monitoring.md,
  docs/api-reference.md, docs/syslog-rules.md, docs/snmp-traps.md,
  docs/cato-alerts.md, docs/cloud-alerts.md, docs/path-trace.md,
  CHANGELOG.md, agent-index/frontend/monitoring-ux.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md,
  alerts-and-alert-detail.md, TODO.md.*
- [x] **MC-15: Dashboard and the other pages** - every device named on the
  Dashboard (alerts, backups, bandwidth, events feed, custom dashboard
  panels, Needs attention) links to its page and every Needs attention row
  says why and opens the detail; the integration problem rows of the Alerts
  card open the entity view of MC-11; the topology details pane and status
  overlay, and the Inventory status badge, open the device page health
  header or the alert. add-dashboard-panel skill. *Finish: vitest per panel,
  rules 1, 2 and 5 hold outside Monitoring.*
  *Done 2026-12-12: Needs attention / Right now rows list items that each
  open their detail (device page, interface, alert, entity view) and say
  why (`IssueItem`, `issueReason`, `deviceWhy`); Active Alerts links the
  device and the entity view; Backup Status, Recent Events (`GET
  /api/annotations` adds `host_id`, `hostname`), Busiest Interfaces and
  custom panels link their hosts; the Devices table and Top CPU / Memory say
  why; topology pane title and Status, link ends and ports, and the
  overlay's down mark open the device page (or entity view; the pill still
  opens the alerts); the Inventory host panel shows the health badge and
  top reason; files: netcontrol/static/frontend/src/api/dashboard.ts,
  src/components/IssueList.tsx,
  src/pages/Dashboard/{criticalIssues,availability,deviceReason,helpers}.ts,
  Dashboard/{AlertsSection,BackupStatusPanel,BandwidthTrendPanel,Dashboard,DevicesPanel,EventsFeedPanel,Panel,TopDevicesPanel}.tsx,
  Dashboard/{criticalIssues,helpers}.test.ts,
  Dashboard/{AlertsSection,panelLinks}.test.tsx,
  Monitoring/AlertsRightNow.test.tsx,
  Topology/{NodeDetails,EdgeDetails,HostDataTabs,MonitoringSummary}.tsx,
  Topology/monitoringOverlay.ts (+test), Topology/{MonitoringSummary,NodeDetails}.test.tsx,
  Inventory/HostPanel.tsx (+test); netcontrol/static/css/style.css;
  routes/db/metrics.py, netcontrol/routes/dashboards.py,
  tests/test_dashboard_panels.py, Dashboard/deviceReason.test.ts; docs/dashboard.md,
  docs/meraki-topology.md, docs/core-concepts.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, agent-index/frontend/shared-ui.md,
  TODO.md, agent-index/generated/ (rebuilt).*
- [x] **MC-16 [hard]: Alerts that are true** - an alert still listed must
  still be wrong: work **Alert lifecycle follow-ups (2026-11-30)** above
  (baseline deviation alerts and the SLA alerts of API-collected entities
  resolve; one copy of the resolve statement and of `_counter_delta`), and the
  SLA retention row of `agent-index/known-issues.md` (topology availability
  pruned after 30 days against 400 for hosts). *Finish: pytest for each fix,
  the known-issues row deleted, the follow-ups item ticked or narrowed to what
  is left.*
  *Done 2026-12-12: baseline deviation alerts resolve back in band
  (`baseline_reading`: no baseline resolves nothing) and use the rule cooldown
  and hold; SLA alerts of integration entities resolve when met
  (`topology_sla._resolve_met`, `SLA_MET_RESOLVED_BY`); one resolve statement
  (`_resolve_alerts_where` in `routes/db/monitoring.py`, used by rule, stale
  and security event resolves); one `_counter_delta` (`metrics_engine`);
  topology transitions kept for `sla_retention_days`, known-issues row
  deleted; follow-ups item narrowed. Files:
  netcontrol/routes/baseline_alerting.py, netcontrol/routes/topology_sla.py,
  netcontrol/routes/topology.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/db/security_events.py,
  routes/db/topology_availability.py, tests/test_alert_lifecycle.py,
  tests/test_topology_availability.py, tests/test_retention_latest_rows.py,
  docs/monitoring.md, docs/sla-monitoring.md, docs/meraki-topology.md,
  CHANGELOG.md, agent-index/known-issues.md, TODO.md, agent-index/generated/
  (rebuilt).*
- [x] **MC-17: What to check** - a server-side catalog with, per alert type
  and built-in rule, a plain description, the likely causes and what to check
  next, with the device page tab that shows it; shown on the alert page and
  in the device page health header, returned by the alert routes and the MCP
  alert tools. Every alert type has an entry (a test fails on a new type
  without one); integration and vendor alert types included. *Finish: the
  coverage test passes, vitest covers the alert page part.*
  *Done 2026-12-12: catalog `netcontrol/alert_guidance.py` (28 alert types,
  32 built-in syslog / trap rule keys, 15 built-in poll metrics, the health
  reason kinds; each with description, causes, checks and device tab);
  `guidance` on the alert detail and each host health reason,
  `guidance_key` on the alert list, `GET /api/monitoring/alert-guidance`,
  MCP `list_alerts` `guidance_key` and `what_to_check`; What to check card
  on the alert page, a disclosure per reason in the health header;
  `tests/test_alert_guidance.py` scans the source and fails on an alert type
  without an entry. Meraki and vendor feed conditions (open vocabularies)
  share their type's entry. Files: netcontrol/alert_guidance.py,
  netcontrol/host_health.py, netcontrol/routes/monitoring.py,
  netcontrol/mcp/tools/monitoring.py, src/api/monitoring.ts,
  src/pages/Monitoring/WhatToCheck.tsx, src/pages/Monitoring/guidanceLink.ts,
  src/pages/Monitoring/AlertDetail.tsx (+ test),
  src/pages/DeviceDetail/DeviceHealthHeader.tsx (+ test),
  tests/test_alert_guidance.py, tests/test_host_health.py,
  tests/test_mcp_tools_monitoring_topology.py, docs/monitoring.md,
  docs/api-reference.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MC-18 [hard]: The rules as tests** - one table-driven vitest suite
  that renders every surface of the guide's map with invented data and
  asserts rules 1, 2, 5 and 8 (each device name is a link to its page, each
  problem row has a reason line, each count is a link, each clickable row
  takes Enter); a `tools/check_rules.py` or vitest check that a new component
  under `pages/Monitoring/` naming a device is in the suite. *Finish: the
  suite fails when a link or reason is removed from any surface (prove it on
  two), and passes.*
  *Done 2026-12-12: `monitoringRules.test.tsx` renders 18 surfaces (each
  Monitoring component naming a device, with its row detail; the Dashboard
  rings, group health and Needs attention; the device page header,
  dependencies and Timeline; not the feed settings, syslog activity and
  Cato check panels, which name no inventory device) from one `SURFACES` table and checks rules 1, 2, 5 (links and
  count tiles) and 8 (a `clickableProps` spy fires Enter on every row); a
  component under `pages/Monitoring/` naming a device in no row fails it.
  Proved: unlinking SlaTab's device and dropping CertificateTable's reason
  each fail it. Files: `netcontrol/static/frontend/src/pages/Monitoring/monitoringRules.test.tsx`,
  `agent-index/frontend/monitoring-ux.md`, `TODO.md`.*
- [x] **MC-19 [hard]: Seen working** - with the verify-plexus skill, on a
  scratch database with seeded hosts and alerts: from every surface of the
  map, click a device or thing, land on its detail, read why; every moved tab
  and old URL; keyboard only on two surfaces; a read-only user and a user
  scoped to one group. Keep the screenshots; add or update the journeys in
  `.claude/skills/verify-plexus/features/`. *Finish: one journey per
  Monitoring tab, the Dashboard and the device page passes; a defect found is
  fixed or filed in `agent-index/known-issues.md`.*
  *Done 2026-12-12: eleven journeys pass on a scratch database (one per
  Monitoring tab, the Dashboard, keyboard only on Devices, Events, Security
  and Availability, every old URL and moved tab, a read-only user and a
  one-group user), plus device-page.md and monitoring-tabs.md; screenshots
  kept under the system temp `plexus-verify` folder. Fixed: Escape in the
  Events and Security details with focus on a link (`stopActivationKey`),
  the Availability state read from the inventory status
  (`get_availability_summary`), a probe alert on a device not opening its
  probe (`alertCheckLink`), "Failed to load poll history: 404" for another
  group's device (`isNotAvailable`). Filed: write controls shown without
  `monitoring.write`. Files: `routes/db/metrics.py`,
  `tests/test_metrics_set_based_queries.py`, frontend `src/api/client.ts`,
  `src/api/client.test.ts`, `src/pages/Monitoring/helpers.ts`,
  `AlertsTab.tsx`, `AlertsTab.test.tsx`, `AlertDetail.tsx`, `EventParts.tsx`,
  `events.ts`, `events.test.ts`, `src/pages/DeviceDetail/PollHistory.tsx`,
  `DeviceHealthHeader.tsx`; `.claude/skills/verify-plexus/features/`
  `monitoring-drilldown.md`, `monitoring-drilldown.sql`,
  `monitoring-drilldown-seed.py`, `README.md`;
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`,
  `CHANGELOG.md`.*
- [x] **MC-20 [hard]: Review** - review the whole change of MC-01 to MC-19:
  the authorization of every new or changed route against
  `agent-index/generated/api-routes/` (fix-security-finding skill; finding
  details stay out of this repository), the query cost of the list routes
  (fix-performance-issue skill), reuse (one copy of each helper), loading,
  empty and error states of every new view (change-existing-ui skill).
  *Finish: each finding fixed with a test, or filed in
  `agent-index/known-issues.md` when it is not a security matter.*
  *Done 2026-12-12: three scope findings fixed with tests (details kept
  privately): an alert notice's delivery error goes to admins only; a
  security event's alert only when its host is readable; an integration
  entity's `behind` names only the caller's root causes
  (`entity_root_cause.scope_behind`). Query cost: an entity's detail reads
  only its own measurements; the Devices `problems=true` cost is filed in
  known-issues. Reuse: one `behind_json` parser (`parse_behind`). States: a
  security event detail says when the list failed, not "not on the page".
  Files: `netcontrol/routes/monitoring.py`, `netcontrol/routes/entity_root_cause.py`,
  `netcontrol/routes/security_events.py`, `netcontrol/event_alerts.py`,
  `routes/db/host_dependencies.py`, `routes/db/topology_availability.py`,
  `pages/Monitoring/SecurityEventDetailModal.tsx`, `SecurityTab.tsx`,
  `SecurityTab.test.tsx`, `tests/test_alert_one_list.py`,
  `tests/test_opnsense_ids_alerts.py`, `tests/test_topology_availability.py`,
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`.*
- [x] **MC-21: Guides and changelog** - `docs/monitoring.md` and the guides
  it links say how to get from any list to a device and read why it is
  flagged, the new tab layout and the moved pages; PageHelp anchors and the
  in-app Help still resolve; `CHANGELOG.md` entry (write-user-docs and
  write-changelog-entry skills). *Finish: `python tools/verify.py --strict`
  on the docs passes.* *Done 2026-12-12: Monitoring guide sections "From a
  list to the device and why it is flagged" (the list rules and where a
  click on each list leads) and "Moved pages" (every old Monitoring path,
  sub-tab and device tab to its new place, from `MOVED_MONITORING_PATHS`
  and `MOVED_DEVICE_TABS`), both linked from "Where it is and what you
  need"; the device page section describes the Health header; the Devices
  section drops the removed Detail and History buttons; the Meraki guide's
  stale "Outages sub-tab"; no heading renamed, so PageHelp anchors hold
  (wiki check, `tests/test_help_docs.py`); Docs changelog entry; files:
  docs/monitoring.md, docs/meraki-topology.md, CHANGELOG.md, TODO.md.*
- [x] **MC-22 [hard]: Parity review and next backlog** - compare the
  monitoring feature as built with SolarWinds NPM, Catalyst Center Assurance
  and NetBrain, capability by capability (device 360, issues and suggested
  actions, alert correlation, maps, path analysis, capacity, reports,
  wireless, baselines, remote pollers); write what is still missing as a
  ranked backlog in this file (a new section, each item with its Why and the
  open TODO item it extends), with the work left over by MC-01 to MC-21.
  Left over by MC-06: a certificate reason (`reasonLink`) still opens
  `hardware#certificates`, not the certificate's `?cert=` detail (the
  reason's subject has the id, not the key's source); an AP's and a
  certificate's alerts are found by a name search, not by a link the
  alert carries; `problems=true` works out the health of every matching
  host per request (fine for hundreds, measure for tens of thousands).
  Left over by MC-07: service alerts (`service_down`, `service_degraded`,
  service SLA) still go to the channels only, with no alert row and no
  recovery notice (a `service` subject kind would carry them; who reads a
  service decides its scope); host alerts without a subject send no
  recovery notice; a feed alert resolved by a mute also sends one.
  Left over by MC-08: a vendor feed entry's subject links to the feed's
  Source in the list, not to an entity detail (none exists yet; MC-11 adds
  the integration entity view); a Cato check finding names its cloud
  resource as text (a finding carries no host or entity id); the notice
  timeline starts with this version (older alerts show none) and records
  only stored monitoring alerts, not the hostless Cato check notices.
  Left over by MC-11: an entity's related alerts are its own state,
  failover and expiry alerts (by dedup key), not the Meraki or vendor feed
  alerts about it (other keys; a feed entry could carry the entity key); a
  vendor feed entry could now open the entity view (`topologyEntityPath`).
  Left over by MC-14: an old Graph Templates, Host Templates or Graph Trees
  link scrolls to its section of Configure > Graphs as the page opens,
  before the lazy lists above it load, so it can land short of it.
  Left over by MC-18: `RouteSnapshotsModal` (opened from a route churn
  alert's page) names its device only in the dialog title, unlinked; the
  Inventory host rows and the topology `MerakiDetails` pane are not in the
  rules suite (virtualized rows render none without a DOM; the pane names
  no inventory device); MC-19 sees them live.
  Builds nothing. *Finish: the backlog is in `TODO.md` and names no
  capability the code already has (grep before listing).*
  *Done 2026-12-12: the ranked backlog is the section **Monitoring Parity
  Backlog** below (MP-01 to MP-14): each gap grepped in the code, with its
  Why and the open item it extends; every leftover above is in MP-02, MP-03
  or MP-14; the capabilities already at parity are named in its intro so
  they are not re-listed. Found on the way: the metric baseline rules have
  an API and no UI (MP-01), sites store coordinates no map draws (MP-13).
  The guide's two "22" rows now name MP-02 (MC column); files: TODO.md,
  agent-index/frontend/monitoring-ux.md.*
- [x] **MC-23 [hard]: Final check and close** - as MC-09 for everything since;
  the guide and the generated index are true; every item above is ticked or
  its remainder is in the MC-22 backlog; finished items move to `DONE.md`
  under this heading. *Finish: each CI step's result is in the Done note and
  the commit message for the whole backlog is in the final report.*
  *Done 2026-12-12: covered the 219 files MC-10 to MC-22 list in their Done notes. build-test: `ruff check .` pass; `mypy netcontrol templates` pass (511 files); update check (`tools/upgrade_check.py --from-ref HEAD`, scratch Postgres 16) pass; wiki check pass (104 pages); agent index check pass; pytest (CI's console script, -n 4) on the 65 files `verify.py` plans: 2129 passed; `check_rules.py`: one failure, the doc size of `.claude/skills/add-compliance-rule-or-profile/SKILL.md` (3311 of 3072 bytes, an uncommitted edit outside this backlog, left to its owner); bandit: one Medium (B104) in `netcontrol/compliance_checks.py`, an untracked file outside this backlog, left to its owner; `ruff format --check` (not a CI step): `netcontrol/routes/metrics_engine.py` would be reformatted in two places that are in HEAD, not in this backlog's diff, left as they are. frontend: `npm run lint` pass (one old warning, `Inventory.tsx`); `npm run typecheck` pass; `vitest related` on the 162 frontend files: 196 files, 1775 tests pass. secret-scan: gitleaks 8.30.1 on copies of the changed files found the invented journey password in `monitoring-drilldown-seed.py` (MC-19); fixed with a `gitleaks:allow` comment that says why; then no leaks. Guide re-read against the code: every file and backticked name it gives exists; its intro and the verify-plexus journey now point at `DONE.md`, and the work-todo-item trigger and the README row at the Monitoring Parity backlog. Every MC item is ticked; the leftovers are MP-01 to MP-14. This section moved to `DONE.md`. Not run here, left to CI: the full suite with the coverage gate and `coverage_gate.py`, `npm run build`, `npm run audit:gate`, pip-audit and SBOM, the lock, compose, shellcheck and systemd checks (no file of theirs changed), gitleaks over git history. Files: TODO.md, DONE.md, agent-index/frontend/monitoring-ux.md, agent-index/README.md, .claude/skills/work-todo-item/SKILL.md, .claude/skills/verify-plexus/features/monitoring-drilldown.md, .claude/skills/verify-plexus/features/monitoring-drilldown-seed.py.*

## Monitoring Parity Backlog (2026-12-12 to 2026-12-18, from MC-22)

What the monitoring feature still lacked against SolarWinds NPM, Catalyst
Center Assurance and NetBrain, and the work MC-01 to MC-21 (`DONE.md`) left over, most
valuable first. Each gap was checked against the code on 2026-12-12; the
"Extends" item was the open TODO item it belongs to (finished there or here,
not both). Already at parity, not listed: device 360 (health header with every
open reason, Timeline, row details, `netcontrol/host_health.py`), what to
check per alert (`netcontrol/alert_guidance.py`), root cause of a down host
and its dependants, alert correlation with deployments, drift and neighbor
alerts (`GET /api/monitoring/alerts/{id}/correlation`), the topology
monitoring overlay, path trace, path tests and probes, CPU / memory / route
capacity estimates, availability, compliance, interface and IPAM reports,
wireless AP state and clients count, time-of-day metric baselines
(`netcontrol/routes/baseline_alerting.py`) and remote pollers for the SNMP
and ping poll (`docs/remote-pollers.md`). Open TODO items that already named a
parity gap stayed where they were: NOC wall dashboard mode, rogue APs and an AP
map, what-if failure simulation, device lifecycle (EoL), power and
environment.

**Second review (2026-12-12).** Five read-only audits of the code (collection,
alerting, user interface, troubleshooting, reliability and scale) added MP-15
to MP-67: bugs first, then scale, then the gaps MP-01 to MP-14 did not
name. A claim marked *unverified* was read from the code and not run; its
mission proved it with a failing test before changing anything, and ticked the
item "not a bug" with the test kept when the code was right.

**Closed 2026-12-18.** MP-01 to MP-65 are done and ticked below, each with its
`Done` note and `Left:`. MP-66 and MP-67 were never queued (each needs a
choice first) and stay open in `TODO.md` under "Not queued". The notes that
follow describe how the backlog was worked, for the record.

**How the director worked it.** One mission per item, in the run order below. A
mission read this block, its own item and one guide
(`agent-index/backend/monitoring.md`; a user interface item
`agent-index/frontend/monitoring-ux.md`; a path item
`agent-index/backend/integrations.md`); it grepped `agent-index/generated/` for
anything else and did not read the other items. An item's finish line was its
**Finish** sentence; MP-01 to MP-14 had none: theirs was everything the item
names, built, tested and in its user guide. Every item ended the same way: the
covering tests passed as CI runs them (run-tests-locally skill), `python
tools/verify.py --strict <changed paths>` passed, the guides and user docs it
touched were true, a schema change had its migration, and the item was ticked
with `*Done <date>: what changed; files: ...*`. Work left over was written
into the item as `Left:`, never dropped. A prerequisite item that was not
ticked stopped the mission. The vendor parity standard and the no-live-data
rule of `AGENTS.md` held throughout.

Run order used: bugs MP-15 to MP-25; scale MP-26 to MP-33; check MP-34; alerting
MP-03, MP-35 to MP-39, MP-05, MP-40 to MP-42, MP-02, MP-01; collection MP-43,
MP-44, MP-07, MP-08, MP-45 to MP-49, MP-12; check MP-50; troubleshooting
MP-51, MP-09, MP-52 to MP-54, MP-06, MP-55, MP-56, MP-11; user interface
MP-04, MP-57 to MP-64, MP-10, MP-13, MP-14; close MP-65.

- [x] **MP-01 [M]: Baseline rules in the UI and the band on charts** -
  `/api/baseline-rules` and `/api/baselines/{host_id}/{metric}/chart` exist
  and the poll raises baseline deviation alerts, but no frontend file calls
  them and no user guide names them: a rule can be made only through the API
  and no chart shows the learned normal band. Add the rules as a Kind of
  Configure > Rules and draw the band on the device Overview chart and the
  alert detail of a deviation. *Why: SolarWinds and Catalyst Center show
  "normal for this hour" next to the value; built but unreachable is lost.*
  Extends: **Interface alert follow-ups (2026-11-30)** (no per-interface
  baseline either).
  *Done 2026-12-14: Configure > Rules has Kind Baseline rules (list, create,
  edit, enable / disable, delete, open alerts by `baseline_<metric>`); the
  chart route returns the band of the covering rule per hour of the week
  (`bands`, as the alert reads it); the device Overview's CPU, memory,
  response time and packet loss charts and a baseline alert's chart shade
  it with a caption; rule fields are validated and a `PUT` can clear the
  scope; user guide "Baseline rules". Left: a disabled or deleted rule
  leaves its alerts open (`agent-index/known-issues.md`); no per-interface
  baseline. Files: netcontrol/routes/baseline_alerting.py,
  tests/test_baseline_chart.py, netcontrol/static/frontend/src/api/baselines.ts,
  src/lib/baselineBand.ts, src/lib/baselineBand.test.ts,
  src/lib/useBaselineBand.ts, src/lib/echart.tsx,
  src/pages/Monitoring/BaselineRulesTab.tsx, BaselineRulesTab.test.tsx,
  baselineRules.ts, baselineRules.test.ts, RuleSettingsFields.tsx,
  ConfigureRulesTab.tsx, configureTabs.ts, ConfigureTab.test.tsx,
  AlertDetail.tsx, AlertDetail.test.tsx, alertDetailParts.ts,
  alertDetailParts.test.ts, src/pages/DeviceDetail/DeviceDetail.tsx,
  DeviceDetail.test.tsx, docs/monitoring.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, agent-index/known-issues.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md.*
- [x] **MP-02 [M]: Alerts carry the exact link to what they are about** -
  left by MC-06, MC-08, MC-11, MC-12: a certificate reason (`reasonLink`,
  `lib/healthReason.ts`) opens `hardware#certificates`, not the
  certificate's `?cert=` detail (the reason's subject has the id, not the
  key's source); an AP's and a certificate's alerts are found by a name
  search (`apAlertsLink`, `certificateAlertsLink`), and a service's by name
  (`subjectAlertsLink`): no exact `subject_ref` filter on `GET
  /api/monitoring/alerts`; a vendor feed entry links to its Source, not the
  entity view (`topologyEntityPath` exists now; the entry would carry the
  entity key); an entity's related alerts are only its own state, failover
  and expiry alerts by dedup key, not the Meraki or vendor feed alerts about
  it; a Cato check finding names its cloud resource as text. *Why: Catalyst
  Center's issue opens the exact device, client or AP; a name search misses
  renames and finds look-alikes.* Extends: **Alert lifecycle follow-ups
  (2026-11-30)**.
  *Done 2026-12-14: `GET /api/monitoring/alerts` and acknowledge-matching
  take `subject_kind` + `subject_ref` (probe, path test, service, feed
  entry by id; an entity by key with its state, SLA and Meraki / vendor
  feed alerts; an AP by id to its alert keys; a certificate by key to
  `tlscert:<id>`); the probe, path test, service, AP and certificate
  details and the entity view link there (chip **About:**), never by name;
  the entity view's related alerts use the entity filter; a certificate
  reason carries its key and opens `?cert=` on the Hardware tab; feed
  entries and Cato check findings carry `entity_key` and open the entity
  view. Files: routes/db/monitoring.py, netcontrol/routes/monitoring.py,
  netcontrol/routes/vendor_alerts.py, netcontrol/routes/meraki_alerts.py,
  netcontrol/routes/cato_egress_check.py, netcontrol/wireless_health.py,
  netcontrol/host_health.py, netcontrol/cert_inventory.py,
  tests/test_alert_subject_filter.py; frontend api/monitoring.ts,
  api/vendorAlerts.ts, api/merakiAlerts.ts, lib/healthReason.ts,
  lib/devicePath.ts, pages/Monitoring/{helpers,serviceMonitoring,wireless,
  certificates,alertFeed}.ts, AlertsTab, AlertFeedPanel, CatoCheckPanel,
  TopologyEntityDetail, ProbeResultsModal, PathTestDetailModal,
  ServiceDetailModal (.tsx) and their tests, new CatoCheckPanel.test.tsx;
  docs monitoring.md, api-reference.md, certificate-monitoring.md,
  service-monitoring.md, path-tests.md, path-trace.md, cato-topology.md;
  agent-index/frontend/monitoring-ux.md.*
- [x] **MP-03 [M]: Every alert is a row with a recovery** - left by MC-07
  and in the alert lifecycle follow-ups: service alerts (`service_down`,
  `service_degraded`, service SLA) and an integration entity's SLA alert
  with no inventory device go to the channels only, with no alert row and no
  recovery notice (`ALERT_SUBJECT_KINDS` in `routes/db/monitoring.py` has
  `probe`, `path_test`, `vendor_alert`; a `service` and an `entity` kind
  would carry them, scope by who reads the service or entity); host alerts
  without a subject send no recovery notice; a feed alert resolved by a mute
  sends one; the notice timeline starts with migration 0191 and leaves out
  the hostless Cato check notices. *Why: an alert that is not listed cannot
  be acknowledged, counted or shown as recovered, unlike all three
  references.* Extends: **Alert lifecycle follow-ups (2026-11-30)**.
  *Done 2026-12-13: subject kinds `service` and `entity`; service status and
  SLA alerts, topology SLA alerts of an entity with no host and Cato check
  findings with no host are alert rows (listed, acknowledged, notices on
  the timeline); a service alert is read by whoever reads the service
  (`_alert_scope_condition`, `require_alert_service`). Every resolve by the
  source sends a recovery notice, host alerts included (named by the host,
  to the rule's channels); mutes, rule removal, entities gone, hosts no
  longer polled, a worse certificate tier, a service disabled or deleted
  close without one (`notify=False`). Degraded to down replaces the
  service's warning with a critical alert; SLA warn to breach escalates.
  The timeline cannot be backfilled before migration 0191 (documented).
  Files: routes/db/monitoring.py, netcontrol/routes/services.py,
  netcontrol/routes/topology_availability.py, netcontrol/routes/topology_sla.py,
  netcontrol/routes/cato_egress_check.py, netcontrol/routes/monitoring.py,
  netcontrol/routes/notification_channels.py, netcontrol/routes/vendor_alerts.py,
  netcontrol/routes/host_monitor.py, netcontrol/poll_staleness.py,
  netcontrol/syslog_rules.py, frontend src/lib/healthReason.ts,
  src/pages/Monitoring/helpers.ts, src/pages/Monitoring/topologyEntities.ts,
  tests (test_services, test_hostless_alerts, test_cato_egress_check,
  test_cato_shared_host_check, test_topology_availability, test_link_metrics,
  AlertsTab.test.tsx, healthReason.test.ts),
  docs (alert-notification-channels, service-monitoring, sla-monitoring,
  monitoring, cato-topology), agent-index guides, CHANGELOG.md.*
  Left: still channel-only with no device: the topology tracker's state,
  failover and expiry alerts of an entity with no inventory host (the
  tracker also resolves no state alert on recovery), and the AP planner,
  DHCP pool, IPAM fill and wireless alerts with no device; scoped callers
  do not see service alerts in the bulk acknowledge by id, GraphQL, ChatOps
  or MCP alert lists (fail closed).
- [x] **MP-04 [L]: Health over time** - host health (`ok`, `warning`,
  `critical`, `down`) is worked out per request and never stored; only up /
  down transitions are kept (`/api/availability/transitions`). Store the
  health state changes with their top reason, chart them on the device
  Overview and roll them up per group and site. *Why: Catalyst Center's
  Device 360 and site health show the health line over the last day or week;
  "was it bad last night" has no answer today.* Extends: **Network uptime
  reports by clinical segment**.
  *Part 1 of 3 done 2026-12-15: each poll sweep stores the health state
  changes of the polled hosts with their top reason
  (`host_health_transitions`, migration 0222; `netcontrol/health_history.py`),
  compared with the stored state, so repeated polls and restarts add
  nothing. Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, routes/database.py,
  routes/migrations/0222_host_health_transitions.py,
  tests/test_health_history.py, docs/monitoring.md, DATA_RETENTION.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 2 of 3 done 2026-12-15: the device Overview draws the line
  (`HealthLineCard`) over the chosen time range from
  `GET /api/monitoring/hosts/{id}/health-history`: the state carried in from
  before the left edge, "No history" before the first stored change, "Not
  tracked" after the host left polling (up to its newest poll), a `service`
  reason the caller may not read blanked. Files: netcontrol/health_history.py,
  netcontrol/routes/monitoring.py, routes/db/host_health.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/deviceDetail.ts,
  src/pages/DeviceDetail/healthLine.ts, healthLine.test.ts,
  HealthLineCard.tsx, HealthLineCard.test.tsx, DeviceDetail.tsx,
  DeviceDetail.test.tsx, docs/monitoring.md, docs/api-reference.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 3 of 3 done 2026-12-15: `GET /api/monitoring/health-rollup?by=group|site`
  rolls the stored health up per inventory group or site (devices per state
  now, worst state, share of device time per state over the window), counting
  only the hosts the caller reads; hosts with no site are one bucket. Tested
  with two groups and two sites, and a restricted user on the route. Files:
  netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, tests/test_health_history.py,
  tests/test_host_health.py, docs/monitoring.md, docs/api-reference.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  Left: no screen shows the roll-up yet (MP-57 draws it); time polling was off
  (or a host was unconfirmed or in mode Source / Off) before it came back is
  drawn as the state before it, as only the end of the window can be "Not
  tracked"; a host that left polling is left out of the roll-up, not shown as
  not tracked.
- [x] **MP-05 [L]: One incident for one event** - correlation groups a down
  host with the hosts behind it and shows deployments and drift near one
  alert, but alerts on many devices from one cause (a site's WAN, a power
  cut, a core switch's interfaces) stay separate rows; there is no incident
  record (no `incident` table or route). Group alerts by root cause, site
  and time window into one incident with its own page, count and notice.
  *Why: Catalyst Center Issues and SolarWinds alert grouping keep a
  50-alert outage to one line.* Extends: **User-defined alert correlation
  rules**.
  *Done 2026-12-13: `monitoring_incidents` (migration 0206) and
  `monitoring_alerts.incident_id`; each new alert is grouped when it is
  created (`db.set_alert_grouping_hook`, `netcontrol/incidents.py`): a down
  root cause's host down, the host unreachable alerts behind it
  (`root_host_id` from `_evaluate_host_reachability`) and neighbors'
  interface / routing alerts about it share one incident whenever they come,
  under the root cause's site (else the root cause); alerts of one site within
  `incident_window_minutes` (default 10) share one. It opens with the second
  alert (the first behind a down host); its `event: incident` notice replaces
  the opening alert's own, joining alerts send none unless worse; it resolves
  in the escalation pass once all its alerts are resolved; resolved ones are
  pruned at `retention_days`. `GET /api/monitoring/incidents[/{id}]` (object
  scope by the hosts of its alerts), the alert detail's `incident`; an
  Incidents card on Monitoring > Alerts (open count, Open / Resolved), an
  **Incident N** link on each alert, **Part of incident** on the alert page,
  the incident page `/monitoring/incidents/:id`; Settings > Monitoring
  **Group alerts into incidents** and **Incident window (min)**. Files:
  `routes/database.py`, `routes/migrations/0206_monitoring_incidents.py`,
  `routes/db/incidents.py`, `routes/db/monitoring.py`,
  `netcontrol/incidents.py`, `netcontrol/app.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/state.py`, `tests/test_incidents.py`, frontend
  `src/api/monitoring.ts`, `src/api/settings.ts`, `src/App.tsx`,
  `src/lib/pageLoaders.ts`, `pages/Monitoring/{incidents.ts,IncidentsPanel.tsx,IncidentDetail.tsx,IncidentDetail.test.tsx,AlertsTab.tsx,AlertViewsTab.tsx,AlertDetail.tsx,alertDetailParts.ts}`,
  `pages/Monitoring/{monitoringRules,MonitoringSubTabs}.test.tsx`,
  `pages/Settings/MonitoringTab.tsx`, `docs/monitoring.md#incidents`,
  `docs/alert-notification-channels.md`, `docs/administration.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`.
  Left: alerts with no inventory host (a probe, path test or integration
  entity no host matched) are in no incident; an incident sends no notice of
  its own when it resolves (each alert's recovery notice goes out as before);
  no user-defined grouping rules (the Extends item).*
- [x] **MP-06 [M]: Path analysis from where the problem is** - Path Mode on
  the topology page reads no URL parameter (`pages/Topology/Topology.tsx`
  keeps only `?sources`), so no alert, path test, probe or device page can
  open a trace between two addresses; a path test's hops are not drawn on
  the map. Give the trace a URL (`?trace_src=&trace_dst=`), link it from a
  path test detail, a probe and the device page, and overlay a run's hops.
  *Why: NetBrain's A-to-B path and SolarWinds NetPath start from the
  problem, not from an empty form.* Extends: **Network path testing
  (traceroute/MTR as a service)**.
  *Done 2026-12-15: `/topology?trace_src=&trace_dst=&trace_traffic=` opens
  Path Mode on the trace and follows the open one; `?path_test=&path_run=`
  draws a run's hops with a card listing them; Trace path on a path test and
  a probe detail, Trace from / to here on the device page, Show on map on a
  path test. The source is the poller's last address or the software setting
  `connectivity_source_address`. Files: netcontrol/trace_source.py,
  netcontrol/host_health.py, netcontrol/routes/{path_tests,
  synthetic_probes}.py, routes/db/path_tests.py, src/lib/tracePath.ts,
  src/components/TracePathLink.tsx, src/api/{serviceMonitoring, monitoring,
  meraki}.ts, src/pages/Topology/{Topology.tsx, traceUrl.ts, runHops.ts,
  RunOnMapCard.tsx, paths.ts, pathTrace.ts}, src/pages/Monitoring/
  {PathTestDetailModal, ProbeResultsModal}.tsx,
  src/pages/DeviceDetail/DeviceDetail.tsx and their tests; docs/path-trace.md,
  path-tests.md, service-monitoring.md, monitoring.md, software-versions.md,
  api-reference.md. Left: an alert's page does not link to a trace.*
- [x] **MP-07 [M]: From a busy interface to who is using it** - the device
  Flow tab (`pages/DeviceDetail/FlowTab.tsx`) keeps its sub-tab and interface
  in component state, so an interface utilization alert, the interface row
  detail (`?if=`) and Capacity cannot open the top talkers of that
  interface. Put the flow view's interface and window in the URL and link
  them from those three. *Why: SolarWinds NPM links an interface to NTA's
  top talkers in one click.* Extends: **Interface alert follow-ups
  (2026-11-30)**.
  *Done 2026-12-14: the Flow tab keeps its view, window and interface in
  the URL (`?view=`, `?window=`, `?if=` / `?if_index=`; each Interfaces row
  opens its talkers); `GET /api/flows/overview` takes `if_name` / `if_index`
  (raw records only: the window is cut to them and the page says so); the
  alert detail names its `interface`; Top talkers links on the interface
  detail, an interface utilization / traffic alert and Capacity's Top
  Dropping QoS Classes. Files: routes/db/flows.py,
  netcontrol/routes/flow_collector.py, netcontrol/routes/monitoring.py,
  netcontrol/interface_rules.py, netcontrol/routes/topology_monitoring.py,
  src/api/networkTools.ts, src/api/monitoring.ts, src/lib/devicePath.ts,
  src/pages/DeviceDetail/{FlowTab.tsx, flowView.ts, InterfaceDetail.tsx,
  DeviceDetail.tsx, FlowTab.test.tsx, flowView.test.ts},
  src/pages/Monitoring/{AlertDetail.tsx, alertDetailParts.ts,
  QosTopDropsPanel.tsx}, tests/test_flow_summary_reads.py,
  tests/test_host_health.py, docs/flow-collector.md, docs/monitoring.md,
  docs/network-tools.md, agent-index/frontend/monitoring-ux.md. Left: a
  flow alert rule of kind interface (Traffic Analysis rules) does not link
  its interface's talkers yet.*
- [x] **MP-08 [M]: Interface capacity estimates** - Monitoring > Capacity
  estimates CPU, memory, routes, interfaces up and tunnels per host
  (`CAPACITY_METRICS`, `pages/Monitoring/capacity.ts`); no interface's
  utilization trend or days to its threshold is estimated. *Why: link
  exhaustion is the capacity question SolarWinds' capacity forecasting
  answers first.* Extends: **Interface alert follow-ups (2026-11-30)** (no
  percentile metric per interface).
  *Done 2026-12-14: new `GET /api/metrics/interface-capacity` fits a line
  per interface through the daily tier's utilization (p95, avg or max) in
  SQL (`db.interface_utilization_trends`, `regr_slope`) over the Capacity
  history and group, and lists the interfaces it takes to a threshold
  (default 80%) soonest first, those already over it as reached; Capacity
  shows them in Interface Utilization Estimates with a reason line and a
  link to the interface's detail (`?if_stat=`, `?if_threshold=`); the
  capacity range and host parsing are shared helpers now. Files:
  routes/db/interface_history.py, netcontrol/routes/metrics_engine.py,
  tests/test_interface_history_tiers.py, netcontrol/static/frontend/src/
  {api/monitoring.ts, lib/invalidateMetricQueries.ts,
  pages/Monitoring/{capacity.ts, capacity.test.ts, CapacityTab.tsx,
  CapacityTab.test.tsx, InterfaceCapacityPanel.tsx,
  InterfaceCapacityPanel.test.tsx, monitoringRules.test.tsx}},
  docs/monitoring.md, CHANGELOG.md,
  agent-index/backend/monitoring.md, agent-index/frontend/monitoring-ux.md.
  Left: no alert on a per-interface percentile or on an interface's
  estimate (the extended item's percentile metric).*
- [x] **MP-09 [M]: Run what to check** - what to check
  (`pages/Monitoring/WhatToCheck.tsx`) is text and a tab link; nothing runs
  the read-only show commands on the device from the alert or keeps their
  output with it. Add per-entry show commands (per driver) that a user with
  the jobs feature runs from the alert page, the output stored on the alert,
  optionally run when the alert is raised. *Why: NetBrain's triggered
  diagnosis and Catalyst Center's suggested actions collect the evidence at
  alert time, before the state changes.* Extends: **Alert-triggered
  auto-remediation**.
  *Done 2026-12-15: the alert page has a **Show commands** section (`jobs`;
  `jobs.write` to run): each what-to-check entry names topics, each CLI
  driver the allow-listed commands of a topic, with the alert's interface put
  in. Runs are `command_runs` with `alert_id` (migration 0217), deleted with
  the alert. Settings > Monitoring runs them when an alert is raised (off by
  default, by severity, service credential, limited per device). Files: new
  `netcontrol/alert_commands.py`, `netcontrol/routes/alert_commands.py`,
  `routes/migrations/0217_command_run_alert.py`,
  `tests/test_alert_commands.py`, frontend
  `src/pages/Monitoring/AlertCommands.tsx`,
  `src/pages/Jobs/RunCredentialField.tsx`; changed
  `netcontrol/drivers/{show_commands.py,CLAUDE.md}`,
  `netcontrol/routes/{command_runs,state}.py`,
  `netcontrol/{app,incidents,object_scope}.py`, `routes/database.py`,
  `routes/db/{command_runs,monitoring}.py`, frontend
  `src/api/{commandRuns,settings}.ts`,
  `src/pages/Jobs/{CommandRunView,RunCommandsModal}.tsx`,
  `src/pages/Monitoring/{AlertDetail.tsx,AlertDetail.test.tsx,monitoringRules.test.tsx}`,
  `src/pages/Settings/MonitoringTab.tsx`,
  `docs/{monitoring,command-runner,api-reference,administration,object-permissions}.md`,
  `AUTHORIZATION_MATRIX.md`, `DATA_RETENTION.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`,
  `agent-index/backend/jobs-and-playbooks.md`, the skills
  `add-playbook-or-driver` and `verify-plexus`
  (`features/alerts-and-alert-detail.md`). Left: devices only a remote poller
  reaches are not read (as MP-51).*
- [x] **MP-10 [M]: Reports a NOC hands on** - report types are
  availability, compliance, interface, network documentation and IPAM
  (`netcontrol/routes/reporting.py`); schedules exist only through the API
  (`docs/reports.md`: "The web UI has no schedule editor") and nothing mails
  a run. Add the schedule editor, delivery by a notification channel or
  email, and SLA, alert (count, MTTR, top talkers of alerts) and capacity
  report types. *Why: scheduled availability, SLA and alert reports are
  core in SolarWinds NPM.* Extends: **Scheduled report delivery (email)**.
  *Slice 1 done 2026-12-15: the **Schedules** tab on Reports (create, edit,
  disable, delete; `PUT /api/reports/{id}`; `docs/reports.md`).
  Slice 2 done 2026-12-15: a scheduled run is delivered through the
  notification channel named by `channel_id` in the report's parameters
  (`_deliver_report_run`; result in `report_runs.delivery_*`, migration 0223;
  a failed delivery never fails the run; files:
  `netcontrol/routes/reporting.py`, `routes/db/reporting.py`,
  `routes/database.py`, `routes/migrations/0223_report_delivery.py`,
  `tests/test_report_delivery.py`, `docs/reports.md`, `CHANGELOG.md`).
  Slice 3 done 2026-12-15: an email channel attaches the run's files
  (`_report_mail_files`, 8 MB cap, `attachments` on
  `notification_channels.deliver`); checked against a local SMTP sink in
  `tests/test_report_delivery.py`.
  Slice 4 done 2026-12-15: the **SLA** report type (`generate_sla_report_data`,
  per-host uptime, latency, jitter, loss, `sla_target_status` and window; scoped
  callers see readable hosts; `tests/test_report_sla.py`).
  Slice 5 done 2026-12-15: the **Alerts** report type
  (`generate_alert_report_data`, per-source count, MTTR, unresolved, top 50;
  scoped callers see readable hosts only; `tests/test_report_alerts.py`).
  Slice 6 done 2026-12-15: the **Capacity** report type
  (`_capacity_report_rows`: per-interface daily p95 line and time to
  `threshold_pct`, reusing `interface_capacity_estimate`; scoped callers see
  readable hosts; `tests/test_report_capacity.py`).
  Left: a channel picker in the Schedules editor (the channel list is
  admin-only, so it needs a list a `reports` user may read), delivery
  shown in History.*
- [x] **MP-11 [L]: Wireless client view** - wireless shows APs and a client
  count; there is no client endpoint or page (`netcontrol/routes/wireless.py`
  serves controllers, APs and AP history), signal is read only in
  `netcontrol/integrations/meraki/radios.py`, and onboarding failures
  (association, 802.1X, DHCP) are not collected. Add a client search that
  joins the wired port (MAC tracking) and the AP, with signal and failures
  where the vendor gives them. *Why: Catalyst Center Client 360 is the
  wireless half of Assurance.* Extends: **Wireless: rogue APs, interference
  and AP map**.
  *Slices 1-3 done 2026-12-15: `GET /api/monitoring/wireless/clients` (Meraki
  clients with AP and wired port, port lookup limited to the caller's groups,
  `signal_dbm`).
  Slice 4 done 2026-12-15: `failures` per client (association, authentication,
  DHCP over 24 h, latest failure) from each wireless network's Meraki failed
  connections read; `null` when not read, zeros only when it was (migration
  0225; files: `netcontrol/integrations/meraki/{wireless,collector,clients,sample}.py`,
  `routes/db/meraki.py`, `netcontrol/routes/wireless.py`,
  `routes/migrations/0225_meraki_client_failures.py`,
  `tests/test_wireless_health.py`, `docs/monitoring.md`,
  `docs/meraki-topology.md`, `docs/vendor-monitoring-coverage.md`,
  `CHANGELOG.md`).
  Done 2026-12-16: **Monitoring > Devices > Wireless clients**
  (`/monitoring/devices/clients`) searches the clients and shows AP, wired
  port, signal and failed joins, unknowns named as such (files under
  `netcontrol/static/frontend/src/`: `api/wireless.ts`,
  `pages/Monitoring/{WirelessClientsTab,DeviceViewsTab,Monitoring}.tsx`,
  `pages/Monitoring/{wireless,monitoringTabs}.ts`,
  `pages/Monitoring/{WirelessClientsTab,MonitoringSubTabs,monitoringRules}.test.tsx`;
  `docs/monitoring.md`, `agent-index/frontend/monitoring-ux.md`,
  `.claude/skills/verify-plexus/features/{wireless,README}.md`,
  `CHANGELOG.md`).
  Left: a device that only ever failed (absent from Meraki's client list) is
  not listed; the signal and failure reads are not checked against a live
  organization; controller APs (Cisco, Aruba) list no clients; the demo
  organization has no signal to show.*
- [x] **MP-12 [L]: Remote pollers do the rest** - a remote poller runs the
  SNMP and ping poll only (`netcontrol/remote_poller.py` has no probe, path
  test, syslog, trap or flow part); probes and path tests run from the
  central server. *Why: SolarWinds additional polling engines run every
  check from the site, so "slow from the clinic" is measured at the
  clinic.* Extends: **Distributed polling agents**.
  *Done 2026-12-14: probes and path tests take a `poller_id` (migration
  0215, **Run from** in their forms); the poller runs them on their interval
  and central stores and alerts on the results as its own, with the
  poller's failover applied (`CheckPlan`); the agent listens for its site's
  syslog, traps and flows (`--syslog-port`, `--trap-port`, `--netflow-port`,
  `--sflow-port`) from its hosts only and relays them (flows decoded at the
  site). Left: syslog over TCP / TLS and streaming telemetry at a poller;
  informs are not answered by a poller; `poller_offline` is raised only for
  a poller with hosts. Files: `netcontrol/remote_poller.py`,
  `netcontrol/remote_poller_relay.py` (new), `netcontrol/remote_poller_protocol.py`,
  `netcontrol/remote_pollers.py`, `netcontrol/routes/remote_pollers.py`,
  `netcontrol/routes/synthetic_probes.py`, `netcontrol/routes/path_tests.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/routes/flow_collector.py`,
  `routes/database.py`, `routes/db/synthetic_probes.py`, `routes/db/path_tests.py`,
  `routes/db/remote_pollers.py`, `routes/migrations/0215_remote_checks.py` (new),
  frontend `src/api/serviceMonitoring.ts`, `src/pages/Monitoring/RunFromField.tsx`
  (new), `ProbeFormModal.tsx`, `PathTestFormModal.tsx`, `ProbesTab.tsx`,
  `PathTestsTab.tsx`, `probes.ts`, `pathTests.ts` and their tests,
  `tests/test_remote_poller_checks.py` (new), `tests/test_remote_pollers.py`,
  `docs/remote-pollers.md`, `docs/service-monitoring.md`, `docs/path-tests.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-13 [M]: Geographic site map** - sites store `lat` / `lng` and
  `GET /api/geo/overview` counts their devices up and down
  (`routes/db/geolocation.py`), but nothing draws them: the topology and
  floor plans place devices, no page places sites on a map with their
  health state (the up / down counts read `hosts.status`, not
  `host_health`), and a site opens no list of its flagged devices. *Why: SolarWinds'
  worldwide map is the NOC's first screen for multi-site networks.* Extends:
  **Geolocation and floor plan mapping**.
  Part 1 of 3 done 2026-12-16: `GET /api/geo/overview` states each site by the
  health of its readable hosts (`health_state`, `health_counts`; the pin counts
  follow it); files: `netcontrol/routes/geolocation.py`,
  `routes/db/geolocation.py`, `tests/test_geolocation.py`, `docs/floor-plan.md`,
  `CHANGELOG.md`.
  Part 2 of 3 done 2026-12-16: **Floor Plans > Site map** (`/floor-plan/map`)
  draws located sites in their health state over a rough built-in outline and
  lists the unlocated ones; files: `netcontrol/static/frontend/src/`
  `pages/FloorPlan/SiteMap.tsx`, `siteGeography.ts`, `worldOutline.ts`,
  `SiteMap.test.tsx`, `FloorPlan.tsx`, `api/floorPlan.ts`,
  `lib/breadcrumbs.ts`, `App.tsx`, `docs/floor-plan.md`, `CHANGELOG.md`.
  *Done 2026-12-16 (part 3 of 3): a site's marker or listed name opens its
  down, unreachable, critical and warning devices (`?site=<id>`), from
  `GET /api/geo/sites/{site_id}/flagged-hosts`, which evaluates health as the
  map counts do and includes reasons only with Monitoring access. The same
  permission gates links to the device and the reason; files: `netcontrol/routes/geolocation.py`,
  `routes/db/geolocation.py`, `tests/test_geolocation.py`,
  `netcontrol/static/frontend/src/` `pages/FloorPlan/SiteFlaggedModal.tsx`,
  `SiteMap.tsx`, `siteGeography.ts`, `SiteMap.test.tsx`, `api/floorPlan.ts`,
  `lib/clickable.ts`, `components/Modal.tsx` (focus returns to the marker),
  `docs/floor-plan.md`, `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  Left: the outline is hand-picked points; a detailed one needs a map data
  package (a dependency choice).
- [x] **MP-14 [S]: Drill-down remnants** - left by MC-06, MC-14, MC-18:
  `RouteSnapshotsModal` names its device only in the dialog title, unlinked
  (rule 1); an old Graph Templates, Host Templates or Graph Trees link
  scrolls to its section of Configure > Graphs before the lazy lists above
  it load, so it can land short; the Inventory host rows (virtualized) and
  the topology `MerakiDetails` pane are not in the rules suite
  (`monitoringRules.test.tsx`; no DOM there); `GET /api/monitoring/polls
  ?problems=true` works out the health of every matching host per request
  (measure at tens of thousands). *Why: the rules of
  `agent-index/frontend/monitoring-ux.md` hold everywhere or the next
  surface copies the exception.* Extends: **Playwright E2E suite** (the live
  check of the unsuited rows).
  *Part 1 of 4 done 2026-12-16: the Route Snapshots dialog links the device
  name to its Overview; files: `netcontrol/static/frontend/src/pages/Monitoring/`
  `RouteSnapshotsModal.tsx`, `monitoringRules.test.tsx`, `docs/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  *Part 2 of 4 done 2026-12-16: old Graph Templates, Host Templates and
  Graph Trees links scroll to their headings after the target and earlier
  lists settle; files: `netcontrol/static/frontend/src/App.tsx`,
  `pages/Monitoring/GraphsTab.tsx`, `configureTabs.ts`, `ConfigureTab.test.tsx`,
  `monitoringRoutes.test.tsx`, `pages/GraphTemplates/GraphTemplatesTab.tsx`,
  `HostTemplatesTab.tsx`, `GraphTreesTab.tsx`, `docs/graph-templates.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  *Part 3 of 4 done 2026-12-16: the rules checks cover virtualized Inventory
  rows and the Meraki-only topology pane. In a running app, scrolling mounts
  the target host row, Enter opens its inventory panel and its name opens the
  device Overview with Monitoring access. Meraki's expanded view keeps its
  filter and returns focus on Escape; its entity link opens state, why and
  history. Files: `pages/Inventory/Inventory.tsx`, `pages/Topology/MerakiDetails.tsx`,
  `pages/Monitoring/monitoringRules.test.tsx` (under `netcontrol/static/frontend/src/`),
  `.claude/skills/verify-plexus/features/monitoring-drilldown.md`,
  `agent-index/frontend/monitoring-ux.md`, `docs/core-concepts.md`,
  `docs/meraki-topology.md`, `CHANGELOG.md`.*
  *Done 2026-12-16: part 4 of 4. Problems only checks live reasons on
  scoped host and group ids and fetches poll values only for the page.
  On 30,000 invented hosts (one poll each, 600 with a warning), median of
  five warm requests alternating old and new: `problems=true` 911 to 274 ms,
  with `all_hosts` and `with_total` 910 to 214 ms; scoped to 15,000 hosts
  at offset 150, 660 to 346 ms. Responses matched, including totals and
  order. The page costs one extra query, not one per host. The covering
  guidance scan distinguishes channel-only notices (including reports)
  from stored alerts. Files: `routes/db/monitoring.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/host_health.py`,
  `tests/test_host_health.py`, `tests/test_alert_guidance.py`, `docs/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`,
  `CHANGELOG.md`.*

### Bugs (second review)

- [x] **MP-15 [M]: IPFIX is decoded** - `parse_netflow_v9`
  (`netcontrol/routes/flow_collector.py`) takes only set ID 0 as a template
  set; IPFIX sends templates in set 2 and options templates in set 3, so no
  IPFIX template is stored and every IPFIX data set is skipped.
  `_nf9_store_template` adds the variable-length marker (65535) into the
  record length, and enterprise-bit field specifiers are not parsed.
  `docs/flow-collector.md` shows a `summary_retention_days` setting that does
  nothing. **Finish:** hand-built IPFIX packets (template set 2, a
  variable-length field, an enterprise field, an options set skipped cleanly)
  give flow records in `tests/test_flow_collector.py`; NetFlow v9 unchanged;
  the docs say what is decoded and the dead setting is gone or works.
  *Done 2026-12-12: IPFIX template sets (2) are cached and options template sets (3)
  read and skipped (they drop a flow template of their ID); variable-length fields
  decode per record (the marker counts 1 byte toward the minimum record); enterprise
  specifiers are parsed (4-byte PEN) and their values not kept; v9 vendor types
  above 32767 stay 4-byte specifiers; IPFIX rows are `flow_type` `ipfix`.
  `summary_retention_days` works (it drains the `flow_summaries` an older release
  wrote): kept, said so, and dropped from the PUT example. New section "What is
  decoded" and a Retention heading in the flow guide. Files:
  `netcontrol/routes/flow_collector.py`, `tests/test_flow_collector.py`,
  `tests/test_flow_collector_limits.py`, `docs/flow-collector.md`,
  `docs/network-tools.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-16 [S]: A rule fires only on a value the poll read** -
  `_evaluate_alerts_for_poll` (`netcontrol/routes/monitoring.py`) triggers on
  `_metric_value_from_poll`, which gives 0 for `route_count`, `if_up`,
  `uptime`, `interface_down` and `vpn_down` the poll did not read; only the
  resolve path uses `_metric_read_from_poll`. The rule create and update
  endpoints accept an unknown `severity`, `escalate_to`, `rule_type` and
  `metric` (a misspelled metric never fires). **Finish:** a rule
  `route_count < 10` raises nothing on a failed poll or one without the CLI
  part, the per-interface rules hold the same, and a rule with an unknown
  metric, severity or type is refused with a 400 naming the field.
  *Done 2026-12-12: user rules fire and resolve on `_metric_read_from_poll`
  (per-interface rules already needed an interface table read; tested);
  `_validate_alert_rule_fields` refuses a metric `_is_rule_metric` does not
  know and a `severity` / `escalate_to` outside info, warning, critical or a
  `rule_type` other than threshold, 400 naming the field. Test poll fixtures
  that lacked `poll_status` / `routes_read` now carry them. Files:
  `netcontrol/routes/monitoring.py`, `tests/test_alert_lifecycle.py`,
  `tests/test_interface_rules.py`, `tests/test_monitoring_api.py`,
  `tests/test_monitoring.py`, `tests/test_apc_ups.py`,
  `tests/test_environment_health.py`, `tests/test_module_health.py`,
  `tests/test_synology_nas.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`,
  `.claude/skills/add-monitoring-metric-or-alert/SKILL.md`, `CHANGELOG.md`.*
- [x] **MP-17 [S]: An escalation is heard** - `db.escalate_alert`
  (`routes/db/monitoring.py`) only updates the row; `_run_alert_escalation`,
  the warn-to-breach step of `_raise_sla_alert` and
  `ipam_snapshots.evaluate_fill_alerts` send nothing, and a channel's
  severity floor is checked only when the alert is created. **Finish:** an
  escalation sends an `escalated` notice to the alert's channels with the
  floor checked against the new severity, written to the alert's notice
  timeline, once per escalation; tested for all three callers.
  *Done 2026-12-12: `db.escalate_alert` changes a row only when it is not
  already escalated to that severity (returns whether it did) and hands the
  alert-created hook one `event: escalated` notice (new severity, which the
  channel floor checks; `previous_severity`; the rule's `channel_ids`); the
  channels record it on the notice timeline as `escalated` and title it
  ESCALATED (webhook `monitoring.alert.escalated`); the escalation pass
  counts only what it escalated; IPAM fill escalation passes its new text
  and no longer also sends a channel-only notice; the alert page timeline
  says "Escalation notice sent on". Files: `routes/db/monitoring.py`,
  `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/ipam_snapshots.py`,
  `netcontrol/static/frontend/src/pages/Monitoring/alertDetailParts.ts`
  (+ `.test.ts`), `netcontrol/static/frontend/src/api/monitoring.ts`,
  `tests/test_alert_escalation_notice.py` (new),
  `tests/test_ipam_snapshot_schedule.py`, `docs/alert-notification-channels.md`,
  `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/ipam.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-18 [S]: Retention keeps open alerts** -
  `delete_old_monitoring_alerts` deletes on `created_at` alone, so an alert
  open or acknowledged-and-held for longer than `retention_days` is deleted
  and raised again (`tests/test_retention_latest_rows.py` asserts the
  delete). **Finish:** only resolved or cleared alerts are deleted, by the
  time they closed; the test asserts an open and a held alert survive.
  *Done 2026-12-12: retention deletes only closed alerts (acknowledged, and
  not held: an `auto_clear` alert needs `cleared_at`), aged by `cleared_at`
  for a source-cleared alert, else `acknowledged_at` (older rows fall back
  to `last_seen_at`, `created_at`); the test asserts open, held, recently
  closed and recently cleared alerts survive. Files: `routes/db/monitoring.py`,
  `tests/test_retention_latest_rows.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-19 [M]: Interface counters are never invented** - a counter column
  the walk did not return is stored as 0 (`_column_int`), so the next poll's
  delta is the whole counter; `_counter_delta` reads any drop below 2^32 as a
  32-bit wrap even for 64-bit counters; topology discovery writes 32-bit
  `ifInOctets` into the same `interface_stats` row; `compute_interface_rates`
  divides by the time the result was processed, not the time the counters
  were read. **Finish:** an unread column gives no rate and leaves the stored
  counter; a drop on a 64-bit counter is a reset (no rate that poll); the two
  writers cannot share a baseline; the poll result carries its read time and
  the rate uses it; each case tested in `tests/test_metrics_rate_calc.py`.
  *Done 2026-12-12: an unread counter is None (poll, remote poller protocol, topology
  walk), gives no rate and leaves the stored counter and its time; `_counter_delta`
  takes `bits` (64 for octets: a drop is a reset; 32 for errors); `interface_stats`
  gains `counter_source` (migration 0193): a writer change starts a new baseline, the
  poll rates only against its own rows, discovery leaves a poll row under an hour old;
  the poll result carries `read_at` (remote: its own or the entry's poll time), rates
  and stored `polled_at` use it. Files: `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/topology.py`,
  `netcontrol/routes/snmp.py`, `netcontrol/remote_poller_protocol.py`,
  `netcontrol/routes/remote_pollers.py`, `routes/db/topology.py`, `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0193_interface_counter_source.py`,
  `tests/test_metrics_rate_calc.py`, `tests/test_billing_interface_match.py`,
  `tests/test_snmp_interface_join.py`,
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-20 [M]: A poll that did not happen is seen** - a poll that times
  out or raises in `_poll_target` writes no row, `_POLL_BACKOFF` then skips
  the host for up to 8 cycles, `host_health` has no stale reason and SLA
  counts stored rows only, so a hung host reads up. **Finish:** such a poll
  stores a row with its status, counts towards `host_down_after_polls` and
  SLA, and a host not polled for a set number of its intervals carries a "not
  polled since" health reason and one alert that resolves on the next good
  poll; hosts in mode `source` / `off` and remote-poller hosts are not
  flagged by the central server's absence.
  *Done 2026-12-12: a timed-out, failed or backoff-skipped poll stores a
  failed row (central and remote poller), counted by down detection and SLA;
  new `not_polled` alert (setting `not_polled_after_intervals`, default 3)
  shown as a health reason, resolved after a good poll, never for
  source/off/remote hosts; files: netcontrol/poll_staleness.py,
  netcontrol/routes/monitoring.py, netcontrol/remote_poller.py,
  netcontrol/alert_guidance.py, netcontrol/routes/state.py,
  routes/db/poll_intervals.py, frontend src/api/settings.ts and
  src/pages/Settings/MonitoringTab.tsx, tests/test_poll_staleness.py,
  docs/monitoring.md, docs/sla-monitoring.md, docs/api-reference.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
- [x] **MP-21 [M]: CPU and memory are read right** - `_poll_host_monitoring`
  takes the first walked row (`next(iter(...))`): one CPU of many, the first
  `hrStorage` row whether or not it is RAM, used and size divided as bytes
  though they are allocation units. *Unverified:* Juniper `jnxOperating*`
  reads a chassis row (0%); Fortinet OIDs ending `.0` are walked and return
  nothing; an interface walk stops at `max_rows=500`. **Finish:** mocked
  walks per vendor family of `VENDOR_OID_DEFAULTS` prove each reading; CPU is
  the mean of the processor rows with the per-CPU values kept; memory is the
  RAM row times its allocation unit; a chassis with more than 500 interfaces
  is read whole or the cut is reported in the poll.
  *Done 2026-12-12: proved by invented walks, one test per family of
  `VENDOR_OID_DEFAULTS`: the first-row CPU and memory, the hrStorage first
  row and units, the Juniper chassis row (0%) and the Fortinet `.0` walks
  (nothing; also Cisco `avgBusy5`) were bugs. The 500-row cut held for
  SNMPv1 walks only (`_snmp_walk`'s `max_rows` counts GETBULK replies of up
  to 25 rows on v2c/v3). New `netcontrol/cpu_memory.py`: CPU is the mean of
  the processor rows (Juniper: Routing Engine rows), kept per row as
  `cpu_per_cpu` and metric `cpu_core_percent`; memory is the RAM row times
  its unit (Juniper Routing Engine buffer, Fortinet usage with capacity);
  `.0` scalars walked from their object OID. Interface columns read up to
  10,000 rows, a cut said in `poll_error` (Poll history: partial). Left:
  central refuses a remote poller's result above 4,096 interfaces
  (`MAX_INTERFACES`). Files: `netcontrol/cpu_memory.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/remote_poller_protocol.py`,
  `netcontrol/static/frontend/src/pages/DeviceDetail/PollHistory.tsx`,
  `tests/test_cpu_memory_reads.py`, `tests/snmp_health_fakes.py`,
  `tests/test_synology_nas.py`,
  `docs/monitoring.md`, `docs/vendor-monitoring-coverage.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-22 [M]: Baselines learn from data that exists** -
  `compute_baselines_for_host` (`netcontrol/routes/baseline_alerting.py`)
  reads `learning_days` (14) of raw `metric_samples`, which are kept 48 hours
  (`RAW_SAMPLE_RETENTION_HOURS`); `evaluate_baseline_alerts_for_poll` ignores
  group suppressions, passes no hostname and reads the host once per rule.
  **Finish:** baselines are learned from the hourly rollups over the whole
  window, a bucket with fewer than `min_samples` raises nothing, a group
  suppression holds, the notice names the host, one host read per poll.
  *Done 2026-12-13: baselines pool the hourly rollups of the window (new
  `metric_rollups.val_stddev`, migration 0194; a rollup without it reads its
  spread from p95) plus the raw hours not rolled up (`get_metric_hours`); a
  window longer than the 30-day hourly retention learns from those 30 days;
  `baseline_reading` takes the rule's `min_samples`; the poll passes its host
  row and suppressions (group and global suppressions hold, hostname on the
  alert, no host read). Files: `netcontrol/routes/baseline_alerting.py`,
  `netcontrol/routes/monitoring.py`, `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0194_metric_rollup_stddev.py`,
  `tests/test_baseline_learning.py`, `docs/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-23 [S]: Suppression, SLA alerts and MTTR agree** - *unverified:*
  `_raise_sla_alert` passes no `hold_acknowledged` or cooldown, so an
  acknowledged breach may open a new alert each SLA cycle;
  `netcontrol/routes/services.py` and `netcontrol/hardware_lifecycle.py`
  raise without a suppression check; `get_sla_summary` measures MTTR to
  `acknowledged_at`; `docs/monitoring.md` says maintenance windows apply to
  `qos_class_drops` (they silence nothing until MP-35). **Finish:** an
  acknowledged SLA breach stays one alert while the breach lasts; both
  producers honour suppressions; MTTR runs to the clear time and MTTA to the
  operator acknowledgement; the doc line is true.
  *Done 2026-12-13: confirmed by failing tests first. `_raise_sla_alert` passes
  `hold_acknowledged` (an acknowledged breach counts on its alert until met);
  service status and SLA alerts check `alert_suppressed` (global, by metric;
  a silenced status alert is sent after the suppression ends); the lifecycle
  check matches `suppression_active` by host, group and metric and reports
  `suppressed` (the producer is `netcontrol/routes/hardware_lifecycle.py`;
  `lifecycle_hosts` returns `group_id`); `get_sla_summary` and
  `get_sla_host_detail` share `_alert_response_columns`: MTTR to the clear
  time (or the closing acknowledgement of an alert nothing clears), new
  `mtta_minutes` to an operator acknowledgement, shown on the SLA tab;
  `docs/monitoring.md` no longer says maintenance windows silence
  `qos_class_drops`. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/services.py`, `netcontrol/routes/hardware_lifecycle.py`,
  `routes/db/monitoring.py`, `routes/db/hardware_lifecycle.py`,
  `netcontrol/static/frontend/src/api/monitoring.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/SlaTab.tsx`,
  `SlaTab.test.tsx`, `tests/test_sla_evaluation.py`, `tests/test_services.py`,
  `tests/test_hardware_lifecycle.py`, `tests/test_sla_summary.py`,
  `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/service-monitoring.md`,
  `docs/hardware-lifecycle.md`, `docs/api-reference.md`, `CHANGELOG.md`.*
- [x] **MP-24 [S]: One open alert per key** - `create_monitoring_alert` does
  a SELECT then an INSERT and `idx_monitoring_alerts_open_dedup` is not
  unique, so two processes (or two coroutines) can open the same alert and
  notify twice. **Finish:** a migration merges existing duplicates and makes
  the open-key index unique; a concurrent create of one key gives one row and
  one notice (tested).
  *Done 2026-12-13: migration 0195 keys open alerts that had no dedup key,
  merges the open duplicates of a key into the newest (summed count,
  earliest start; the others closed `auto-resolved (duplicate of alert
  <id>)`) and makes the index unique (unique in the base schema too).
  `create_monitoring_alert` always sets the key, counts occurrences in the
  UPDATE, and a create that loses the race (unique violation on its insert
  or cooldown reopen) rolls back and counts on the open alert without a
  notice (`_bump_or_continue_alert`). Coroutines in one process share a
  serialized connection, so the lost race is tested by a lookup made to miss
  the open row; files: `routes/db/monitoring.py`, `routes/database.py`,
  `routes/migrations/0195_alert_open_key_unique.py`,
  `tests/test_alert_open_key_unique.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-25 [S]: Dashboard panel bugs, write controls, stale docs** - a
  `$host` panel asks for `host=$host` until a host is picked (the variable's
  default is never applied), `PanelModal.tsx` drops a panel's `group` on
  save, custom panels never refresh (`Panel.tsx`); Poll Now, Acknowledge and
  the rule buttons show to a user without `monitoring.write` (known-issues
  row); `docs/graph-templates.md` names three removed sub-tabs;
  `docs/path-trace.md` says learned routes are not collected (true of API
  sources only); the audit Phase 6 and 10 items, **Chart-axis timestamp
  shift** and **Topology export** are partly done. **Finish:** each fixed
  with a vitest where it is code, the known-issues row deleted, the stale
  items reworded to what is left.
  *Done 2026-12-13: a dashboard variable takes its default until one is
  picked and an unknown `$name` gives every host; an edit keeps the panel's
  group and grid place (and a modal mounted open now seeds its form);
  custom panels and their markers refresh every 60 s; the monitoring write
  controls (Poll Now, Acknowledge, Suppress, metric / syslog / trap rule and
  suppression controls, Create rule) hide without `monitoring.write`; the
  known-issues row deleted; `docs/graph-templates.md` names the Graphs
  sections, `docs/path-trace.md` says learned routes are missing from API
  sources only; audit Phase 6 and Chart-axis timestamp shift ticked (built),
  audit Phase 10 and Topology export reworded to what is left; files:
  `pages/Dashboard/{helpers.ts,Panel.tsx,PanelModal.tsx,DashboardViewer.tsx,customPanels.test.tsx}`,
  `pages/Monitoring/{AlertsTab,AlertDetail,DevicesTab,RulesTab,SyslogRulesTab,TrapRulesSection,SyslogActivitySection,SuppressionsTab}.tsx`,
  `pages/Monitoring/{AlertsTab,AlertDetail,DevicesTab,RulesTab}.test.tsx`,
  `pages/Monitoring/ruleWriteControls.test.tsx` (under `netcontrol/static/frontend/src/`),
  `docs/dashboard.md`, `docs/monitoring.md`, `docs/graph-templates.md`,
  `docs/path-trace.md`, `agent-index/known-issues.md`, `CHANGELOG.md`,
  `TODO.md`.*

### Scale and operation (second review)

- [x] **MP-26 [M]: Plexus reports its own poller** - nothing stores how long
  a sweep took, how many hosts were due, late, failed or backed off, or when
  each background loop last finished; `/api/health` probes the database
  only. **Finish:** per-sweep figures and a heartbeat per loop are stored, a
  System health view (Settings or Monitoring > Configure) shows them with the
  receiver drop counts and queue depths, an admin-readable API returns them,
  and an alert is raised when the poll loop has not finished a sweep in a set
  number of intervals. *Why: SolarWinds' polling engine status and Catalyst
  Center's system health say when monitoring itself is behind.*
  *Done 2026-12-13: every sweep (scheduled or manual) stores its duration and
  host counts (targets, due, polled, failed, backed off, late, not due, remote)
  in `poll_sweeps`; the poll loop, escalation, SLA rollup, baseline, watchdog
  and every `run_on_schedule` loop store a heartbeat in `loop_heartbeats`
  (`poller_health.timed_pass`), and every lifespan task's state is listed;
  Settings > System > System health shows them with the receiver drop counts
  and the delivery queue depths; `GET /api/admin/system-health` (admin);
  `poller_watchdog_loop` raises one critical `poller_behind` alert (subject
  `system`) after `poll_behind_after_intervals` (default 3) intervals without a
  finished sweep. Files: `netcontrol/poller_health.py`, `routes/db/poller_health.py`,
  `routes/migrations/0196_poller_health.py`, `routes/database.py`,
  `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/state.py`, `netcontrol/routes/admin.py`,
  `netcontrol/routes/flow_collector.py`, `netcontrol/schedule_wake.py`,
  `netcontrol/app.py`, `netcontrol/alert_guidance.py`, `tests/test_poller_health.py`, frontend
  `src/api/systemHealth.ts`, `src/api/settings.ts`,
  `src/pages/Settings/{SystemHealthSection.tsx,SystemHealthSection.test.tsx,systemHealth.ts,Settings.tsx,Settings.test.tsx,MonitoringTab.tsx}`,
  `src/lib/healthReason.ts`, `src/pages/Monitoring/helpers.ts`, `docs/monitoring.md`,
  `docs/api-reference.md`, `DATA_RETENTION.md`, `CHANGELOG.md`,
  `agent-index/backend/monitoring.md`, `.claude/skills/add-background-loop/SKILL.md`.
  Left: the other background loops (discovery, collectors, syncs, drift,
  backups, compliance, metrics downsampling, FDM poll) report only their task
  state, in the process that started them; they store no pass heartbeat until
  each wraps its pass in `timed_pass`.*
- [x] **MP-27 [L]: The poller keeps its interval** - `poll_concurrency` (16)
  and the per-host timeout are not in `_sanitize_monitoring_config`
  (`netcontrol/routes/state.py`), so no admin can set them; results are
  processed one at a time (`_run_monitoring_poll_once`); the loop sleeps the
  interval after the sweep; retention deletes run inside the sweep and one
  failure skips the rest for an hour. Needs MP-26. **Finish:** both are
  settings with bounds; results are processed by several workers with the
  per-host order kept; the next sweep is timed from the start of the last;
  retention has its own loop and one failed table does not stop the others;
  a test with 2,000 simulated hosts shows the sweep inside its interval, the
  measured figures in the Done note.
  *Done 2026-12-13: `poll_concurrency` (default 16, 1 to 256) and
  `per_host_timeout_seconds` (default 90, 5 to 3600) are bounded settings
  (`_sanitize_monitoring_config`, Settings > Monitoring **Devices polled at
  once**, **Device poll timeout (s)**; the remote poller's bounds); results go
  to up to 8 workers (`_result_worker_count`), a host always to the same one,
  and `_HOST_STORE_ORDER` keeps a host's results in poll order across the
  scheduled sweep and Poll Now; `_poll_sleep_seconds(elapsed)` times the next
  sweep from the start of the last (0 after an overrun); retention is
  `_monitoring_retention_loop` (300 s after start, then hourly, claimed once
  per interval across processes, polling on or off), one `try` per table in
  `run_retention_cleanup`. Measured (`test_a_2000_host_sweep_stays_inside_its_interval`,
  this Windows box, 2,000 hosts, 50 ms poll, 10 ms store, 64 at once, 10 s
  interval): 4.06 s with 8 workers, 31.5 s with 1 (the old serial store);
  polls alone 1.56 s. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/state.py`, `netcontrol/app.py`, `tests/test_poll_intervals.py`,
  `tests/test_retention_latest_rows.py`, `tests/test_topology_availability.py`,
  `tests/test_monitoring_api.py`, `tests/test_poll_engine_and_cli_cadence.py`,
  `tests/test_host_address_collection_paths.py`, frontend `src/api/settings.ts`,
  `src/pages/Settings/{MonitoringTab.tsx,MonitoringTab.test.tsx}`,
  `docs/monitoring.md`, `docs/api-reference.md`, `DATA_RETENTION.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`.
  Left: the SSH thread pool and the default executor are sized from
  `poll_concurrency` at start only, so a raise applies to SSH reads after a
  restart.*
- [x] **MP-28 [M]: Notices survive a restart** - each channel's queue is in
  memory (`netcontrol/routes/notification_channels.py`): lost on restart and
  when a channel is edited (`apply_channels`), oldest dropped when full
  whatever its severity, drops not in `monitoring_alert_notifications`, and
  one dead endpoint holds its channel about a minute per alert. **Finish:** a
  stored outbox claimed by row, highest severity first, several sends per
  channel at once, every drop and give-up on the alert's timeline; a restart
  mid-delivery sends each notice once.
  *Done 2026-12-13: notices wait in a stored outbox (`notification_outbox`,
  migration 0197, queries in `routes/db/notification_outbox.py`), one row per
  notice and channel; each channel's sender claims rows with a lease
  (`claimed_by`, `claimed_until`, `FOR UPDATE SKIP LOCKED`), highest severity
  first, and sends up to `concurrency` (1-16, default 4) at once; a failed
  send frees its row until its backoff is due, so it no longer holds the
  channel; a full channel drops its lowest-severity oldest notice; a channel
  edit keeps its notices, a removed channel drops them; every drop is a
  timeline row (`attempts` 0, the alert page says "dropped on"); a stopped
  sender frees the rows it held, so a restart mid-delivery sends each notice
  once (test). `_config_changed` now also compares `name`, `relay_url` and
  `relay_token` (a relay edit was not applied until restart). Left: a
  process that dies between a send and the row's removal sends that notice
  again after the 5-minute lease; a floor-filtered notice stays a counter,
  not a timeline row; `concurrency` is an API field, not in the channel form.
  Files: `netcontrol/routes/notification_channels.py`,
  `routes/db/notification_outbox.py`, `routes/migrations/0197_notification_outbox.py`,
  `routes/database.py`, `tests/test_notification_channels.py`,
  `netcontrol/static/frontend/src/pages/Monitoring/alertDetailParts.ts` (+ test),
  `netcontrol/static/frontend/src/api/settings.ts`,
  `netcontrol/static/frontend/src/pages/Settings/DeliveryTargets.tsx` and
  `NotificationsTab.tsx` (queue size help), `CHANGELOG.md`,
  `docs/alert-notification-channels.md`, `agent-index/backend/monitoring.md`.*
- [x] **MP-29 [M]: A remote poller's outage is backfilled** - the results
  route (`netcontrol/routes/remote_pollers.py`) keeps the newest result per
  host and counts the rest `superseded`; `create_monitoring_poll` stamps the
  central server's time; every batch runs the whole fleet's
  `_evaluate_host_reachability`. **Finish:** every buffered result is stored
  under the poller's read time, in order, with rates and availability worked
  out from those times; reachability is evaluated once per interval;
  `docs/remote-pollers.md` Limits is true.
  *Done 2026-12-13: the results route stores every result of a host oldest
  first through `_process_poll_result(backfill=True)`: poll row
  (`create_monitoring_poll(polled_at=)`), availability transitions,
  metric samples and `interface_ts` under the read time; rates were already
  read-time based. Only the newest result per host is evaluated for alerts
  (`evaluate=`); a result not newer than the host's newest stored poll, or
  older than `MAX_BUFFER_PER_HOST` + 1 intervals, is `stale`;
  `superseded` now counts a duplicate poll in one request. The route runs
  `evaluate_host_reachability_if_due` (once per global interval).
  `MAX_BUFFER_PER_HOST` moved to the protocol module. Files:
  `netcontrol/routes/remote_pollers.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/remote_poller.py`,
  `netcontrol/remote_poller_protocol.py`, `routes/db/monitoring.py`,
  `routes/db/metrics.py`, `routes/db/poll_intervals.py`,
  `tests/test_remote_pollers.py`, `docs/remote-pollers.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`,
  `CHANGELOG.md`.*
- [x] **MP-30 [M]: SLA uptime is time** - host SLA is successful polls over
  total polls (`get_sla_host_metrics`), so unpolled time counts for nothing,
  a manual poll adds weight, a changed interval re-weights the window and the
  figure disagrees with the Availability summary; "jitter" is the spread of
  round-trip time across polls. Needs MP-20. **Finish:** host uptime is
  time-weighted from `availability_transitions` as a topology entity's is,
  time with no data is shown as unknown and left out, both views give one
  figure for one host and window, and the guide's SLA table and
  `docs/sla-monitoring.md` say so.
  *Done 2026-12-13: host uptime is time-weighted from the host's
  `availability_transitions` by one shared function (`time_weighted_uptime`,
  moved from the topology module, which keeps `topology_uptime` as its
  alias; `get_host_uptime` / `host_state_history` in `routes/db/metrics.py`),
  read by the SLA summary, the SLA targets, the per-day SLA detail, the
  Availability summary and the availability report, so they give one figure
  (tested side by side); poll counts stay. Unknown time (before the first
  state, and a host flagged `not_polled`: `poll_staleness.mark_unknown`
  records an `unknown` transition one interval after its last poll) is left
  out and returned as `unknown_seconds`, shown in a new Unknown column of the
  SLA and Devices tables; no known state gives `uptime_pct` null (target
  `no_data`, averages over the known hosts). `get_down_host_states`, the service
  member state and the Devices current state skip `unknown` rows, so a down
  host not polled stays down (an up one reads unknown, "not polled"). The Availability
  summary also stops treating the time before a window's first change as up
  when the window opened in an outage. Jitter stays the spread across polls
  (said in the doc). Left: a host of a remote poller that is offline gets
  no unknown time (its results are backfilled when it reconnects); an
  outage interrupted by unknown time counts as two outages. Files:
  `routes/db/metrics.py`, `routes/db/monitoring.py`, `routes/db/reporting.py`,
  `routes/db/topology_availability.py`, `routes/db/services.py`,
  `netcontrol/poll_staleness.py`, `netcontrol/service_status.py`,
  `tests/test_services.py`, `docs/service-monitoring.md`,
  `netcontrol/static/frontend/src/api/monitoring.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/helpers.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/AvailabilityTab.tsx`,
  `netcontrol/static/frontend/src/pages/Monitoring/AvailabilityTab.test.tsx`,
  `netcontrol/static/frontend/src/pages/Monitoring/SlaTab.tsx`,
  `tests/test_sla_evaluation.py`, `tests/test_poll_staleness.py`,
  `tests/test_metrics_set_based_queries.py`, `docs/sla-monitoring.md`,
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-31 [M]: Receivers under load, hot queries** - traps and syslog
  share one 10,000-event buffer that drops the newest
  (`_TRAP_EVENT_BUFFER_MAX`), so a syslog flood drops link-down traps;
  `MAX_TRACKED_SOURCES` (4,096) is below a large fleet. *Unverified (no
  EXPLAIN run):* `get_down_host_states` orders by `id` on an index that
  cannot serve it and `get_last_availability_states` groups over 400 days of
  transitions twice per host per poll. **Finish:** traps and syslog have
  their own buffers and drop counts, the source table scales with the
  inventory, and the two queries have an EXPLAIN on a seeded scratch database
  before and after in the Done note, with an index or a last-state table
  where the plan was a scan.
  *Done 2026-12-13: traps and syslog queue in `_trap_event_buffer` and
  `_syslog_event_buffer` (10,000 each) with their own drop counts
  (`trap_events_dropped`, `syslog_events_dropped`, `*_events_pending`; the
  Syslog & Traps settings show both); the rate-limit table holds one bucket per
  inventory address plus `MAX_TRACKED_SOURCES` (`tracked_sources_cap`,
  `max_tracked_sources`). EXPLAIN (ANALYZE, BUFFERS) on a seeded scratch
  database (2,000 hosts, 2.4 million transitions over 400 days, 100 polls
  each, warm cache), before -> after index `idx_avail_transitions_entity`
  (`host_id, entity_type, entity_id, id`, migration 0198):
  `get_down_host_states` 546 ms, 411,562 buffers, a bitmap heap scan of all
  200 host transitions per host plus a top-N sort -> 41 ms, 11,233 buffers,
  an index scan backward reading the newest entry per host;
  `get_last_availability_states` host 0.36 ms, 208 buffers (bitmap heap
  scan of all 200 rows) -> 0.11 ms, 8 buffers, and interface 0.57 ms, 233
  buffers (bitmap heap scan of 1,000 rows) -> 0.37 ms, 210 buffers (an
  index-only scan, no heap rows; the rest are the 50 newest rows). Query
  text unchanged; a last-state table was not needed. Files:
  `netcontrol/routes/metrics_engine.py`, `netcontrol/listener_sources.py`,
  `routes/database.py`, `routes/migrations/0198_availability_entity_index.py`,
  `netcontrol/static/frontend/src/pages/Settings/EventReceiversTab.tsx`,
  `netcontrol/static/frontend/src/api/settings.ts`,
  `tests/test_availability_state_index.py`, `tests/test_listener_sources.py`,
  `tests/test_event_receivers_config.py`, `tests/test_syslog_stream.py`,
  `tests/test_opnsense_filterlog.py`, `tests/test_trap_authentication.py`,
  `docs/administration.md`, `docs/snmp-traps.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-32 [L]: Two servers are safe** - the poll, escalation, retention,
  SLA, baseline and downsampling loops claim nothing, so a second process on
  one database doubles polls, transitions and notices; there is no standby.
  Needs MP-24. **Finish:** each loop claims its pass or its hosts in the
  database (`claim_scheduled_run`, row claims), a test runs two loop
  instances on one database and gets one set of rows, and
  `deploy/DEPLOYMENT.md` says how to run an active and a standby server.
  *Done 2026-12-13: the sweep claims each due host in `monitoring_poll_claims`
  (`db.claim_poll_hosts`, held its interval less 10 s; a manual poll claims
  outright) and runs the fleet checks only where it claimed hosts; escalation,
  SLA, baseline and retention passes and the hourly, daily, retention and
  minute passes of the downsampling loop take `claim_scheduled_run` with
  `schedule_wake.claim_gap`; `tests/test_standby_server.py` runs two servers'
  state on one database (one set of polls and transitions, takeover after the
  active stops, one escalation, one pass per loop); the deployment guide has
  "Active and standby servers". Retention's claim gap is unchanged for its
  intervals. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/schedule_wake.py`,
  `routes/db/poll_intervals.py`, `routes/database.py`,
  `routes/migrations/0199_monitoring_poll_claims.py`,
  `tests/test_standby_server.py`, `tests/test_poll_intervals.py`,
  `tests/test_monitoring_api.py`, `tests/test_poll_engine_and_cli_cadence.py`,
  `tests/test_remote_poller_failover.py`, `deploy/DEPLOYMENT.md`,
  `agent-index/backend/monitoring.md`,
  `.claude/skills/add-background-loop/SKILL.md`, `CHANGELOG.md`.*
  Left: the cloud sync loops (flow logs, traffic metrics, discovery) and the
  other collectors outside monitoring still claim nothing and run on both
  servers (the deployment guide says so).
- [x] **MP-33 [L]: Interface history tiers** - `interface_ts` and its rollups
  end at 35 days (`INTERFACE_TS_RETENTION_DAYS`), hold no 95th percentile,
  are not partitioned, and every retention period is a constant
  (`run_retention_cleanup`). **Finish:** detail, hourly and daily tiers with
  admin settings (defaults keep today's disk use near), a p95 per interface
  per tier, `interface_ts` partitioned by time with partitions dropped not
  deleted, the migration tested on a seeded table, the retention table of
  the guide true.
  *Done 2026-12-13: settings `interface_detail_retention_days` (35),
  `interface_hourly_retention_days` (60), `interface_daily_retention_days`
  (400) under Settings > Monitoring > Interface history; `interface_ts_tiers`
  hourly/daily rows rolled up from the samples with count, avg, max and p95
  per rate; `interface_ts` partitioned by UTC day (migration 0200 swaps it
  catalog-only and the 0144 history mover brings the rows back), past days
  dropped, only the cutoff day and the default partition deleted row by row;
  `/api/metrics/interfaces` ranges `90d`/`365d` read the tiers and every
  range returns a per-interface `p95`. Other 0144-era metric retentions
  (`metric_samples` 48 h/30 d/365 d, trap events 30 d) stay constants: not
  interface history. Left: the device page's charts offer ranges up to 30 d
  only (the shared time range presets), so the 90 d / 365 d ranges and the
  p95 line are API-only. Files: `netcontrol/interface_history.py`,
  `routes/db/interface_history.py`,
  `routes/migrations/0200_interface_history_tiers.py`, `routes/database.py`,
  `routes/db/metrics.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/state.py`, `netcontrol/sample_history.py`,
  `netcontrol/routes/billing.py`, `netcontrol/static/frontend/src/api/settings.ts`,
  `netcontrol/static/frontend/src/api/deviceDetail.ts`,
  `netcontrol/static/frontend/src/pages/Settings/MonitoringTab.tsx`,
  `tests/test_interface_history_tiers.py`, `tests/test_sample_timestamptz.py`,
  `tests/test_poll_write_volume.py` (unknown time compared within the poll gap),
  `docs/monitoring.md`, `DATA_RETENTION.md`, `deploy/DEPLOYMENT.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-34 [M]: Check of MP-15 to MP-33** - run every CI step covering
  the files those items changed, fix failures at the root, review the
  authorization of each new or changed route against
  `agent-index/generated/api-routes/` (finding details stay out of the
  repository), walk the monitoring journeys in the running app (verify-plexus
  skill), make guides and generated index true. **Finish:** all of it holds
  and every item is ticked or carries its `Left:`.
  *Done 2026-12-13: MP-15 to MP-33 all ticked (MP-21, MP-26 to MP-28, MP-30,
  MP-32 and MP-33 with their `Left:`). On the files they changed: `ruff
  check .`, `mypy netcontrol templates`, bandit, `build_agent_index.py
  --check`, `check_rules.py`, `build_wiki.py --check`, the 45 covering pytest
  files (1076 passed, 2 skipped), frontend lint, typecheck and `vitest
  related` (683 passed) all clean; full suite, coverage gate, pip-audit,
  upgrade check and `npm run build` left to CI. The one new route
  (`GET /api/admin/system-health`, admin only) and the four changed ones
  hold their gates. Journeys walked: monitoring-tabs, every
  monitoring-drilldown journey, system-health (admin and reader) and alerts;
  all pass. Found and fixed: a probe's **Recent failed checks** keyed rows by
  the second, so two checks in one second gave a duplicate React key; guide
  `agent-index/backend/monitoring.md` checked true. Files:
  `netcontrol/static/frontend/src/pages/Monitoring/ProbeResultsModal.tsx`,
  `CHANGELOG.md`, `TODO.md`.*

### Alerting (second review)

- [x] **MP-35 [M]: A maintenance window silences and is excused** -
  maintenance windows gate deployments only; a planned change needs a
  hand-made one-shot suppression and SLA still counts the outage;
  suppressions cannot recur. **Finish:** a window can be set to silence the
  alerts of its hosts or groups and to leave its time out of SLA and
  availability, a suppression can recur (daily, weekly, monthly), the device
  header already shows either in force, both guides say so. *Why:
  SolarWinds' scheduled unmanage and mute, Catalyst Center's maintenance
  mode.*
  *Done 2026-12-13: a window has `silence_alerts` (while open, a
  suppression of every metric for its groups, global with none, added by
  `get_active_alert_suppressions` so every reader and the device health
  header see it) and `exclude_from_sla` (its open time is left out of host
  uptime as `maintenance_seconds`: SLA values, targets, per-day uptime,
  Availability summary, availability report); windows and suppressions
  repeat daily, weekly or monthly (`netcontrol/maintenance_schedule.py`,
  one schedule rule and the suppression match); repeating suppressions are
  never expired; migration 0201; window form check boxes, suppression
  **Repeat**. Topology-only entities (no inventory host) are not covered by
  windows: they keep the topology mute. files:
  netcontrol/maintenance_schedule.py, netcontrol/routes/maintenance_windows.py,
  netcontrol/routes/monitoring.py, netcontrol/routes/topology_monitoring.py,
  routes/database.py, routes/db/maintenance.py, routes/db/monitoring.py,
  routes/db/metrics.py, routes/db/reporting.py,
  routes/migrations/0201_maintenance_silence_and_recurring_suppressions.py,
  netcontrol/static/frontend/src/api/maintenanceWindows.ts,
  netcontrol/static/frontend/src/api/monitoring.ts,
  netcontrol/static/frontend/src/pages/MaintenanceWindows/MaintenanceWindowModal.tsx,
  netcontrol/static/frontend/src/pages/MaintenanceWindows/MaintenanceWindows.tsx,
  netcontrol/static/frontend/src/pages/Monitoring/SuppressionsTab.tsx,
  netcontrol/static/frontend/src/pages/Monitoring/helpers.ts,
  netcontrol/static/frontend/src/pages/Monitoring/helpers.test.ts,
  tests/test_maintenance_windows.py, tests/test_monitoring_api.py,
  tests/test_metrics_set_based_queries.py, docs/maintenance-windows.md,
  docs/monitoring.md, docs/sla-monitoring.md, agent-index/backend/monitoring.md,
  CHANGELOG.md.*
- [x] **MP-36 [L]: Rules with levels, reset and duration** - a rule is one
  metric, operator, value and severity; it resolves when the trigger is
  false; `consecutive` counts polls in memory. **Finish:** a rule can carry a
  warning and a critical level, a reset level apart from the trigger, a
  "held for N minutes" condition kept in the database, a no-data condition
  and a rate-of-change condition; a **Test** action shows when it would have
  fired over the stored history; existing rules behave as before (migration
  tested). *Why: SolarWinds' trigger and reset conditions.*
  *Done 2026-12-13: a whole-host rule carries `critical_value` (raises or escalates
  to critical), `reset_value` (an open alert resolves only back past it),
  `duration_minutes` (start stored in the new `alert_rule_holds`) and `rule_type`
  `rate_of_change` / `no_data`; `POST /api/monitoring/rules/test` replays a rule over
  the last 1 to 48 hours of `metric_samples` and the rule form has the fields and
  **Test rule**; migration 0202, existing rules unchanged (tested). Files:
  netcontrol/alert_rule_conditions.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/database.py,
  routes/migrations/0202_alert_rule_levels_and_holds.py, tests/test_alert_lifecycle.py,
  tests/test_monitoring_api.py, frontend src/api/monitoring.ts,
  src/pages/Monitoring/RulesTab.tsx, RuleTestResults.tsx, ruleConditions.ts,
  ruleConditions.test.ts, RulesTab.test.tsx, monitoringRules.test.tsx, docs/monitoring.md, docs/api-reference.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
  Left: per-interface rules stay plain thresholds (levels, reset, duration and the
  Test are refused for them); the Test replays raw samples only (48 hours), not the
  hourly rollups.
- [x] **MP-37 [M]: Compound conditions and wider scope** - needs MP-36. A
  rule cannot combine metrics and is scoped to one host or group. **Finish:**
  AND / OR groups of conditions in one rule, scope by site, tag or device
  type as well, and an active schedule (hours and days) per rule, in the API
  and the rule editor.
  *Done 2026-12-13: a rule's `conditions` (JSON: groups of comparisons on other
  whole-host metrics, each group and the whole joined by all / any, an unread
  metric unknown so it neither fires nor resolves), `site_id`, `tag_id` and
  `device_type` narrowing host and group (resolved to host ids once per poll
  cycle), and an active schedule (weekday mask, HH:MM hours across midnight,
  IANA time zone; outside it the rule is paused, open alerts stay), in the poll,
  the API, the Test replay and the rule editor and card; migration 0203. Files:
  netcontrol/alert_rule_conditions.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/database.py,
  routes/migrations/0203_alert_rule_compound_scope_schedule.py,
  tests/test_alert_lifecycle.py, tests/test_monitoring_api.py, frontend
  src/api/monitoring.ts, src/pages/Monitoring/RulesTab.tsx, RuleExtraFields.tsx,
  ruleConditions.ts, ruleConditions.test.ts, RulesTab.test.tsx,
  docs/monitoring.md, docs/api-reference.md, agent-index/backend/monitoring.md,
  CHANGELOG.md.*
  Left: a compound rule has no reset level; conditions compare whole-host
  metrics only (no per-interface rule takes them); the alert detail page does
  not yet show a rule's extra conditions, scope or schedule.
- [x] **MP-38 [M]: Escalation chains and repeats** - needs MP-17 and MP-28.
  Escalation is one severity bump; the hook fires on a new row only.
  **Finish:** a policy of steps (notify these channels, after N minutes
  those), repeat while open and unacknowledged, an on-call rotation a step
  can name, applied per rule or by default, each step on the alert's
  timeline.
  *Done 2026-12-13: escalation policies (1-10 steps of channels and/or an
  on-call rotation, minutes after the raise, repeated up to 10 times after
  the last step) run in the claimed escalation pass on open, unacknowledged
  alerts; a rule's `escalation_policy_id` else the `is_default` policy;
  on-call rotations (members with a channel, shifts from a first handover);
  each step kept in `alert_escalation_steps` and on the alert timeline, its
  notices as `policy_step`; Settings > Notifications section, rule picker;
  migration 0204. Files: routes/database.py,
  routes/migrations/0204_escalation_policies.py,
  routes/db/escalation_policies.py, routes/db/monitoring.py,
  netcontrol/escalation_policies.py, netcontrol/routes/escalation_policies.py,
  netcontrol/routes/monitoring.py, netcontrol/routes/notification_channels.py,
  netcontrol/app.py, netcontrol/object_scope.py,
  tests/test_escalation_policies.py, frontend src/api/escalation.ts,
  src/api/monitoring.ts, src/pages/Settings/EscalationPoliciesSection.tsx,
  src/pages/Settings/escalationPolicies.ts (+ .test.ts),
  src/pages/Settings/NotificationsTab.tsx, src/pages/Monitoring/RulesTab.tsx
  (+ .test.tsx), src/pages/Monitoring/alertDetailParts.ts (+ .test.ts),
  src/pages/Monitoring/AlertDetail.tsx, docs/alert-notification-channels.md,
  agent-index/backend/monitoring.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MP-39 [M]: Alert lifecycle** - `acknowledged` serves as both
  acknowledged and resolved; no note, owner or acknowledgement expiry.
  **Finish:** open, acknowledged and resolved are distinct states (migration
  keeps today's rows right, every `acknowledged = 0` query checked), an
  alert has notes, an owner and an acknowledgement that can expire, and
  Alerts filters by state and owner.
  *Done 2026-12-13: `monitoring_alerts.state` (open, acknowledged, resolved),
  `owner`, `ack_expires_at`, `resolved_at`, `resolved_by` and the
  `monitoring_alert_notes` table (migration 0205 backfills today's rows);
  `acknowledged` stays the "not open" flag (0 exactly when open), so every
  `acknowledged = 0` query and the open-key indexes were checked and kept;
  every state write is in `routes/db/monitoring.py`. Acknowledge takes an
  expiry and a note, `expire_alert_acknowledgements` reopens expired ones in
  the escalation pass, resolve / bulk-resolve / owner / notes routes, Alerts
  filters by state and owner, the alert page's Handling section. MTTR still
  ends an alert no source clears at its acknowledgement (unchanged). Files:
  `routes/database.py`, `routes/migrations/0205_alert_lifecycle.py`,
  `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/mcp/tools/monitoring.py`, `netcontrol/chatops/commands.py`,
  frontend `src/api/monitoring.ts`, `pages/Monitoring/{AlertsTab,AlertDetail,
  AlertLifecyclePanel}.tsx`, `helpers.ts`, `alertDetailParts.ts` and their
  tests, `tests/test_alert_lifecycle.py`, `tests/test_monitoring_api.py`,
  `docs/monitoring.md`, `docs/api-reference.md`, `DATA_RETENTION.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-40 [M]: Routing and storm control** - needs MP-28. Channels are
  chosen by rule or default and a severity floor; syslog and trap rules
  apply to every host and name no channel; notice text is fixed. **Finish:**
  routing rules by group, site, severity and source; syslog and trap rules
  take a host or group scope and channels; a notice template with variables
  per channel; a per-channel rate limit that folds a storm into a digest.
  *Done 2026-12-14: Settings > Notifications > Routing rules (ordered; inventory
  groups, sites, severities, sources = alert types; Stop; added to the rule's
  channels, defaults stay the fallback; `PUT /api/admin/notification-routes`);
  syslog and trap rules, built-in (Scope on the row) and custom, take
  `host_id` / `group_id` / `channel_ids` (migration 0207; recoveries and
  escalations follow by metric); per-channel title and text templates with
  `{variable}`s (unknown ones refused); per-channel rate limit that holds the
  rest in the outbox and sends one digest when the window allows (timeline:
  "in a digest of N notices"). The rate count is per process (documented).
  Files: `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/admin.py`, `netcontrol/routes/state.py`,
  `netcontrol/app.py`, `netcontrol/syslog_rules.py`,
  `netcontrol/routes/syslog_rules.py`, `routes/db/syslog_rules.py`,
  `routes/migrations/0207_event_rule_scope_channels.py`, frontend
  `src/api/{settings,syslogRules}.ts`, `pages/Settings/{NotificationsTab,
  NotificationRoutesSection}.tsx`, `notificationRoutes.ts` (+ test),
  `pages/Monitoring/{RuleSettingsFields,SyslogRulesTab,TrapRulesSection}.tsx`,
  `syslogRules.ts`, `alertDetailParts.ts` and their tests,
  `monitoringRules.test.tsx`, `tests/test_notification_channels.py`,
  `tests/test_syslog_rules.py`, `tests/test_trap_custom_rules.py`,
  `tests/test_alert_guidance.py`, `docs/alert-notification-channels.md`, `docs/syslog-rules.md`,
  `docs/snmp-traps.md`, `docs/api-reference.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-41 [M]: Tickets and paging** - no ServiceNow incident or Jira
  issue, no Opsgenie, no inbound acknowledgement, and alerts are not
  forwarded as syslog or traps (the SIEM forwarder sends audit events only).
  **Finish:** ServiceNow incident and Jira issue channels that open, update
  and close with the alert, an inbound route (signed, behind the outbound
  address guard's rules) that acknowledges or resolves from PagerDuty,
  ServiceNow and Jira, an Opsgenie channel, alerts as a SIEM forwarder
  source; each tested against a local sink.
  *Done 2026-12-14: channel types `servicenow` (Table API incident: create,
  work note / urgency on escalation, state 6 + close code on recovery),
  `jira` (issue in a project, comments, resolve transition, default Done)
  and `opsgenie` (alert by dedup-key alias, note + priority on escalation,
  close on recovery; region us/eu); the ticket per alert and channel is kept
  in `alert_external_tickets` (migration 0208). Inbound
  `POST /api/notifications/inbound/{pagerduty,servicenow,jira}`: no session,
  HMAC-SHA256 of the body with the channel's `inbound_secret`
  (`X-PagerDuty-Signature` v1, Jira `X-Hub-Signature`, or
  `X-Plexus-Signature`), the sender address checked by the outbound address
  guard's rules (`validate_outbound_host`; read as: the guard's refusals
  apply to the inbound sender), replays answered once; acknowledges or
  resolves through the operator paths with a note and an audit event. SIEM
  sinks take `sources` `audit` and/or `alerts`; every notice through
  `on_alert_created` goes to alert sinks as CEF / ECS JSON (MSGID `alert`).
  Tests run each against a local HTTP sink. Left: an alert that joins an
  open incident quietly reaches the SIEM only as the incident's event; an
  operator's resolve in Plexus sends no notice, so it does not close a
  ticket (as for PagerDuty). Files: `netcontrol/alert_tickets.py`,
  `netcontrol/routes/alert_inbound.py`,
  `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/siem_forwarder.py`, `netcontrol/routes/admin.py`,
  `netcontrol/app.py`, `netcontrol/secret_fields.py`,
  `routes/db/alert_tickets.py`, `routes/database.py`,
  `routes/migrations/0208_alert_external_tickets.py`, frontend
  `src/api/settings.ts`, `src/pages/Settings/{NotificationsTab,SiemTab}.tsx`,
  `tests/test_alert_tickets.py`, `docs/alert-notification-channels.md`,
  `docs/audit-log.md`, `docs/api-reference.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-42 [M]: Event viewer** - `GET /api/metrics/events` filters by
  type, host and severity only; 30 days is hard-coded. **Finish:** text
  search, a time range, paging, saved searches, a volume chart by severity
  and sender, and a retention setting, with Monitoring > Events using them.
  *Done 2026-12-14: `GET /api/metrics/events` gains `q` (message, sender,
  hostname, OID, facility), `since` / `until`, `offset` and `with_total`;
  new `GET /api/metrics/event-volume` (per hour or day and severity, top ten
  senders) and per-user saved searches `GET|POST /api/metrics/event-searches`,
  `DELETE .../{id}` (migration 0209 `event_saved_searches`, monitoring read
  access enough); setting `event_retention_days` (default 30, 1 to 3650)
  used by the metrics retention pass; Monitoring > Events searches, ranges
  and pages on the server, charts the volume and keeps saved searches;
  Settings > Monitoring has the retention field. Files: `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0209_event_saved_searches.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/routes/event_viewer.py`,
  `netcontrol/routes/state.py`, `netcontrol/app.py`, `netcontrol/object_scope.py`,
  `tests/test_event_viewer.py`, frontend `src/api/monitoring.ts`,
  `src/api/settings.ts`, `src/pages/Monitoring/events.ts`, `events.test.ts`,
  `EventsTab.tsx`, `EventsTab.test.tsx`, `EventSavedSearches.tsx`,
  `EventVolumeChart.tsx`, `src/pages/Settings/MonitoringTab.tsx`; docs
  `docs/monitoring.md`, `docs/administration.md`, `DATA_RETENTION.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`.*

### Collection (second review)

- [x] **MP-43 [M]: Status poll and interface choices** - one sweep reads
  status and counters together, so a down host is seen after two full
  intervals; every `ifTable` row is polled with no choice; no bandwidth
  override, no `ifAlias`, `ifType`, CRC / FCS or broadcast and multicast
  counters, no 32-bit fallback. Needs MP-19. **Finish:** a status poll (ping
  and oper status) on its own shorter interval; per interface a monitored
  flag with a rule by type and name, a bandwidth override in and out, alias
  and type shown; the added counters stored and charted; a device without
  64-bit counters still gets rates.
  *Done 2026-12-14: a status poll (ping + one `ifOperStatus` walk, own
  interval `status_poll_interval_seconds`, default 60 s) re-polls a host
  in full on a change and while it stays silent until reported down; skip
  rules by `ifType` and name / alias pattern in Settings > Monitoring and a
  per-interface Always / Never / By rules choice with a bandwidth in and
  out (device page, Interfaces > Polling choices); a row not monitored
  leaves the result before storage; alias and type read and shown; CRC /
  FCS, broadcast and multicast counters stored as rates, rule metrics and
  charted; 32-bit `ifInOctets` / `ifSpeed` fallback (`counter_source`
  `poll_32`); migration 0210. Files: `netcontrol/status_poll.py`,
  `netcontrol/interface_choices.py`, `netcontrol/app.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/state.py`, `netcontrol/routes/topology.py`,
  `netcontrol/routes/interface_errors.py`, `routes/database.py`,
  `routes/db/metrics.py`, `routes/migrations/0210_interface_choices.py`,
  frontend `src/api/{monitoring,settings,deviceDetail}.ts`,
  `src/pages/DeviceDetail/{InterfaceTab,InterfaceChoicesCard,ErrorChart}.tsx`,
  `src/pages/DeviceDetail/{interfaceChoices,interfaceParts}.ts`,
  `src/pages/Settings/{MonitoringTab,SkipTypesField}.tsx`,
  `src/pages/Settings/skipTypes.ts`, `src/pages/Monitoring/interfaceRules.ts`,
  `src/pages/GraphTemplates/helpers.ts`, tests `test_interface_choices.py`,
  `test_status_poll.py`, `test_poll_write_volume.py`, `test_snmp_interface_join.py`,
  `test_interface_rules.py` and the frontend tests beside them;
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`.*
  Left: the status poll does not run on remote pollers (their hosts keep
  full-interval down detection), and an interface change on an interface
  left out still triggers its re-poll.
- [x] **MP-44 [L]: Flow depth** - needs MP-15. No IPv6 flow fields, no
  sampling rate for NetFlow v9, no NBAR application name (element 95),
  applications named by port only, DSCP and AS stored and never shown, raw
  records only (48 hours), no flow alert. **Finish:** IPv6 and sampled flows
  decoded, application names from the exporter's options data with custom
  definitions, hourly summaries that carry the views past 30 days, DSCP and
  AS views, and a threshold alert on a talker, application or interface.
  *Done 2026-12-14: NetFlow v9 / IPFIX decode IPv6 (27/28), DSCP (5/195)
  and the application ID (95); options templates (v9 set 1, IPFIX set 3)
  give application names (95/96/94) and sampler rates (34/305/50 with
  48/302); records are scaled by their rate (v5 header rate too); sFlow
  decodes IPv6 samples and the DSCP. Top Applications names by exporter,
  custom definition (admin, protocol and port range) or port; DSCP and AS
  tabs; hourly per-exporter top-50 summaries (`flow_hourly`, written by the
  hourly cycle, 90-day default) serve windows past the raw retention (time
  bar up to 30 days, API to 9600 h); flow alert rules (talker, application,
  interface; Mbps over a window, evaluated every minute, `flow` alerts,
  subject kind `flow` with no host). Writes to definitions and rules are
  admin only (traffic-analysis has no write key). Migration 0211. Files:
  netcontrol/routes/flow_collector.py, routes/db/flows.py, routes/database.py,
  routes/migrations/0211_flow_depth.py, routes/db/monitoring.py,
  netcontrol/alert_guidance.py, netcontrol/routes/state.py,
  netcontrol/static/frontend/src/api/networkTools.ts, api/monitoring.ts,
  pages/Monitoring/helpers.ts, pages/NetworkTools/TrafficAnalysis.tsx,
  FlowDepthViews.tsx, FlowApplicationsTable.tsx, formatting.ts,
  formatting.test.ts, pages/DeviceDetail/FlowTab.tsx, docs/flow-collector.md,
  DATA_RETENTION.md, CHANGELOG.md, agent-index/backend/monitoring.md,
  tests/test_flow_depth.py, tests/test_flow_summary_reads.py,
  tests/test_flow_collector.py.*
  Left: the MCP `get_top_talkers` tool's application rows carry the
  application key but not the resolved name.
- [x] **MP-45 [L]: Custom pollers** - `netcontrol/custom_oids.py` reads
  scalar numbers only. **Finish:** table OIDs with a row label, a transform
  expression (a safe evaluator, no `eval`), text and enumerated values,
  assignment by host or group, the values in the metric pickers, run by
  remote pollers too, an SNMP walk tool, and MIB upload so OIDs are picked
  by name.
  *Done 2026-12-14: a profile entry may be a walked table column (rows
  named by a `label_oid` column, at most 200; a rule compares the rows'
  `aggregate`, each row is a sample labelled `row`), carry a `transform`
  (`netcontrol/safe_expr.py`: an `ast` whitelist of arithmetic on `x`), be
  `enum` (number plus names) or `text` (shown on the device only); profiles
  are assigned to hosts or groups (`host_ids_json`, `group_ids_json`);
  remote pollers get each host's entries in their work and send
  `custom_metrics` / `custom_values`, rebuilt by `custom_oids.clean_remote`;
  an admin SNMP walk (`POST /api/oid-profiles/walk`) names rows from
  uploaded MIBs; MIB upload (`netcontrol/snmp_mibs.py`, `snmp_mibs`,
  `snmp_mib_objects`) resolves names in `oid` / `label_oid` and fills enum
  names; the latest values per host (`custom_oid_values`) show as Custom OID
  values on the device Overview; custom metrics are offered in the alert
  rule, baseline rule, graph template and dashboard panel pickers, and
  baseline rules read them; migration 0212; user guide "Custom OID
  profiles", "MIBs and the SNMP walk". Files: netcontrol/custom_oids.py,
  netcontrol/safe_expr.py, netcontrol/snmp_mibs.py,
  netcontrol/remote_poller.py, netcontrol/remote_poller_protocol.py,
  netcontrol/routes/{remote_pollers,metrics_engine,monitoring,baseline_alerting,reporting}.py,
  routes/database.py, routes/db/metrics.py,
  routes/migrations/0212_custom_pollers.py, frontend src/api/monitoring.ts,
  src/pages/Monitoring/{MibsPanel,OidWalkPanel,OidProfileModal,OidProfilesTab,BaselineRulesTab}.tsx,
  src/pages/Monitoring/{oidProfiles,useCustomMetricOptions}.ts,
  src/pages/DeviceDetail/{CustomValuesCard,DeviceDetail}.tsx,
  src/pages/Dashboard/PanelModal.tsx,
  src/pages/GraphTemplates/GraphTemplateItemModal.tsx, tests
  tests/test_oid_profile_poll.py, tests/test_safe_expr.py,
  tests/test_snmp_mibs.py, tests/test_remote_pollers.py and the vitest files
  oidProfiles, BaselineRulesTab, monitoringRules, DeviceDetail,
  customPanels; docs/monitoring.md, docs/api-reference.md,
  docs/remote-pollers.md, docs/graph-templates.md,
  agent-index/backend/monitoring.md. Left: the walk runs from central only
  (a host behind a remote poller may not answer it); a rule on a table
  metric compares one aggregate, not each row; text values raise no
  alerts; the MIB reader is a text parser (no SMI compiler), so a module
  whose objects hang from a parent no uploaded module defines leaves those
  objects out.*
- [x] **MP-46 [M]: Discovery crawl** - discovery scans address ranges; a
  CDP / LLDP neighbor outside the inventory is added by hand. **Finish:** a
  crawl from seed devices with a hop limit and address bounds, its finds
  listed for review before they are added, on a schedule or on demand.
  *Done 2026-12-14: Settings > Discovery > Discovery crawl walks the CDP /
  LLDP tables of seed groups or devices over SNMP out to a hop limit, inside
  address ranges only (the seed's SNMP settings go nowhere else), with a
  device limit, on demand or every 1 to 168 hours (claimed once across
  servers); Crawl finds lists devices outside the inventory to add to a group
  or dismiss (migration 0213). CDP / LLDP parsing now shared with topology
  discovery. Files: netcontrol/discovery_crawl.py,
  netcontrol/routes/discovery_crawl.py, routes/db/discovery_crawl.py,
  routes/migrations/0213_discovery_crawl.py, routes/database.py,
  netcontrol/routes/snmp.py, netcontrol/routes/state.py, netcontrol/app.py,
  frontend src/api/discoveryCrawl.ts, src/pages/Settings/DiscoveryCrawlSection.tsx
  (+ .test.tsx), src/pages/Settings/discoveryCrawl.ts, src/pages/Settings/DiscoveryTab.tsx,
  tests/test_discovery_crawl.py, docs/discovery.md, docs/administration.md,
  tools/coverage_gate.py, CHANGELOG.md, DATA_RETENTION.md.*
- [x] **MP-47 [M]: REST poller** - **Finish:** a user-defined poll of a JSON
  endpoint (the outbound address guard, a stored secret, a path expression
  to each value) whose values are metrics for rules and charts, as a custom
  OID's are. *Done 2026-12-14: REST pollers (Configure > OID Profiles > REST
  pollers; admin writes and Test, monitoring reads with the secret masked):
  a URL with `{address}` / `{hostname}`, a secret header stored encrypted
  (re-entry required when its destination changes), JSON paths (`$.a.b`,
  `[n]`, one `[*]` for rows with `label_path` and `aggregate`), gauge /
  counter / text with a transform; the central poll of each assigned device
  fetches through `outbound_http.send_request` (guard, pinning, no redirect,
  1 MiB, timeout) and merges the values into `custom_metrics` /
  `custom_values` after the custom OIDs, so rules, baselines, samples,
  charts, metric pickers and the device page's custom values take them;
  last fetch outcome in memory. Devices on remote pollers are not read
  (secret stays central). Files: netcontrol/rest_pollers.py,
  netcontrol/routes/rest_pollers.py, netcontrol/app.py,
  netcontrol/routes/monitoring.py, netcontrol/custom_oids.py,
  routes/database.py, routes/db/metrics.py,
  routes/migrations/0214_rest_pollers.py, frontend src/api/restPollers.ts,
  src/pages/Monitoring/RestPollersPanel.tsx (+ .test.tsx),
  RestPollerModal.tsx, restPollers.ts (+ .test.ts),
  useCustomMetricOptions.ts, RulesTab.tsx (+ .test.tsx), OidProfilesTab.tsx,
  monitoringRules.test.tsx,
  oidProfiles.ts, tests/test_rest_pollers.py, docs/monitoring.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
- [x] **MP-48 [L]: Streaming telemetry** - no gNMI or model-driven telemetry
  receiver. **Finish:** a receiver for dial-out telemetry from Cisco IOS XE
  first (interface counters, CPU, memory), its samples in the same tables as
  the poll's, off by default, behind the listener source guard, with the
  vendor parity table saying which vendors are covered; a new dependency
  updates `ci.yml` and requirements.
  *Done 2026-12-14: a gRPC dial-out receiver (Cisco `mdt_dialout`, `grpc-tcp`,
  key-value GPB decoded by hand, no protobuf package) reads IOS XE interface
  counters, CPU and the Processor memory pool into `metric_samples`,
  `interface_ts`, `interface_stats` and `interface_error_stats` through the
  poll's own store functions (counter source `poll`, monitored interfaces
  only); off by default (`telemetry_enabled`, port 57500), every stream
  through the `telemetry` source guard with its own rate limit; Settings
  receiver and Listener Sources rows; vendor table in
  `docs/vendor-monitoring-coverage.md`; `grpcio==1.85.4` added (both locks,
  `ci.yml` checks it installs, coverage minimum). Files:
  netcontrol/telemetry_receiver.py, netcontrol/interface_choices.py,
  netcontrol/listener_sources.py, netcontrol/routes/metrics_engine.py,
  netcontrol/routes/state.py, netcontrol/routes/admin.py, netcontrol/app.py,
  src/api/settings.ts, src/pages/Settings/eventReceivers.ts (+ .test.ts),
  EventReceiversTab.tsx, listenerSources.ts, ListenerSourcesTab.tsx
  (+ .test.tsx), tests/test_telemetry_receiver.py,
  tests/test_listener_sources.py, tests/test_event_receivers_config.py,
  requirements.txt, requirements-lock.txt, requirements-cloud-lock.txt,
  .github/workflows/ci.yml, tools/coverage_gate.py, docker-compose.yml,
  deploy/DEPLOYMENT.md, deploy/FIREWALL.md, docs/monitoring.md,
  docs/administration.md, docs/vendor-monitoring-coverage.md,
  agent-index/backend/monitoring.md, agent-index/operations.md,
  CHANGELOG.md.*
  Left: TLS on the telemetry stream (`grpc-tls`); compact GPB
  (`encode-gpb`); IOS XR and NX-OS model paths; gNMI dial-in for Juniper,
  Arista and others; tested against encoded messages built in the tests,
  not a live IOS XE device.
- [x] **MP-49 [M]: IP SLA and sensor values** - IP SLA is read as up or down
  (`rttMonLatestRttOperSense`); temperature, voltage and current are pass or
  fail. **Finish:** round-trip time, jitter, loss and MOS per operation and
  the sensor values as series with rules and charts on the device page.
  *Done 2026-12-14: every SNMP poll reads each running IP SLA operation's
  round-trip time, jitter, loss and MOS (CISCO-RTTMON-MIB latest and jitter
  tables) and temperature, voltage and current sensors (CISCO-ENTITY-SENSOR-MIB,
  else ENTITY-SENSOR-MIB) as labelled series, rolled up, sent by remote
  pollers; whole-host rule metrics (`ip_sla_rtt_max_ms`, `ip_sla_jitter_max_ms`,
  `ip_sla_loss_max_pct`, `ip_sla_mos_min`, `sensor_temperature_max_c`,
  `sensor_voltage_min_v` / `_max_v`, `sensor_current_max_a`) in the rule form and
  Test; Overview charts IP SLA operations and Sensors, one line per item.
  Left: rules pick the device's worst item, not one operation or sensor; ICMP
  jitter statistics table, Juniper and Fortinet sensor values not read.
  Files: `netcontrol/measured_values.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/remote_poller_protocol.py`,
  `tests/test_measured_values.py`, frontend `src/api/deviceDetail.ts`,
  `src/pages/DeviceDetail/{DeviceDetail.tsx,MeasuredValuesSection.tsx,measuredValues.ts,measuredValues.test.ts}`,
  `src/pages/Monitoring/RulesTab.tsx`, `docs/monitoring.md`,
  `docs/vendor-monitoring-coverage.md`, `agent-index/backend/monitoring.md`.*

- [x] **MP-50 [M]: Check of the alerting and collection items** - as MP-34,
  for MP-01 to MP-03, MP-05, MP-07, MP-08, MP-12 and MP-35 to MP-49.
  *Done 2026-12-14: every item ticked (MP-01, MP-03, MP-05, MP-07, MP-08,
  MP-12, MP-36, MP-37, MP-41, MP-43 to MP-45, MP-48 and MP-49 with their
  `Left:`). On the tree: `ruff check .`, `mypy netcontrol templates`,
  bandit, `build_agent_index.py --check`, `check_rules.py`, `build_wiki.py
  --check`, the covering pytest files (a first run of 70: 1864 passed, 2
  skipped; after the fix below the object scope files and the changed
  tests, 47: 1230 passed; the 96 others `verify.py` names for the changed
  backend files: 3269 passed, 4 skipped), frontend
  lint (no error), typecheck and `vitest related` over the 189 frontend
  files they changed (1050 passed) all clean; full suite, coverage gate,
  pip-audit, upgrade check and `npm run build` left to CI. The 55 new routes
  and the changed ones hold their gates after one fix (the REST poller
  routes were not enrolled in the object scope check, so
  `tests/test_object_scope_api.py` failed; they and the custom OID profile
  lists now follow the caller's inventory groups, with second-user tests):
  admin writes, monitoring reads
  with object scope (alerts, incidents, interface choices, custom values,
  interface estimates, event volume; second-user tests), saved searches per
  user, inbound ticket webhooks signed, REST poller secrets masked. Journeys
  walked: monitoring-tabs, alerts, every monitoring-drilldown journey,
  device-page, system-health (admin and reader) and a new
  alerting-collection journey (incident card and page, event volume and a
  saved search, baseline rules, rule Test, interface estimates, custom
  pollers, polling choices, routing rule form, discovery crawl, telemetry
  receiver, monitoring settings); all pass. Found and fixed: the alerts
  journey still expected the old empty text ("No open alerts." now);
  Add Routing Rule was greyed out with no reason when no channel exists
  (the empty list now says to add one); the discovery crawl was in no area
  guide (a row in `other-subsystems.md`); `agent-index/backend/monitoring.md`
  checked true. Files:
  `netcontrol/static/frontend/src/pages/Settings/NotificationRoutesSection.tsx`
  (+ new `.test.tsx`), `docs/alert-notification-channels.md`,
  `agent-index/backend/other-subsystems.md`,
  `.claude/skills/verify-plexus/features/{README.md,alerts-and-alert-detail.md}`,
  new `.claude/skills/verify-plexus/features/{alerting-collection.md,alerting-collection.sql,alerting-collection-seed.py}`,
  `netcontrol/object_scope.py`, `netcontrol/routes/{rest_pollers,reporting}.py`,
  `tests/test_rest_pollers.py`, `tests/test_oid_profile_poll.py`,
  `docs/monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`, `TODO.md`.*

### Troubleshooting (second review)

- [x] **MP-51 [M]: Command runner** - nothing runs read-only show commands
  on many devices and keeps the output. **Finish:** a user with the jobs
  feature runs an allow-listed show command set (per driver, no
  configuration mode) on hosts or a group, the output is stored per host and
  two runs can be compared; a command outside the allow list is refused
  server-side. MP-09 builds on it.
  *Done 2026-12-14: Change > Delegator > Show Commands and
  `/api/command-runs`. Each CLI driver has an allow list and named sets
  (`Driver.show_commands`); it is checked when a run starts and again before
  a device is sent anything. Output per host and command in three tables
  (migration 0216), masked on reading, deleted with the job history; two runs
  compared per device and command with a diff. Files: new
  `netcontrol/drivers/show_commands.py`, `netcontrol/routes/command_runs.py`,
  `routes/db/command_runs.py`, `routes/migrations/0216_command_runs.py`,
  `tests/test_command_runs.py`, `docs/command-runner.md`, frontend
  `src/api/commandRuns.ts` and in `src/pages/Jobs/` `CommandsTab.tsx`,
  `CommandsTab.test.tsx`, `CommandRunView.tsx`, `CommandRunCompare.tsx`,
  `RunCommandsModal.tsx`, `HostTargetPicker.tsx`, `commandRuns.ts`, the
  journey `show-commands.md` (verify-plexus); changed the drivers with a
  command line and `drivers/base.py`, `netcontrol/app.py`,
  `netcontrol/object_scope.py`, `netcontrol/docs_catalog.py`,
  `netcontrol/routes/shared.py`, `routes/database.py`, frontend `App.tsx`,
  `Jobs.tsx`, `LaunchJobModal.tsx`, `breadcrumbs.ts`, `pageLoaders.ts`,
  `severity.ts`, and the docs, guides and skills that name them. Left: a run
  cannot be cancelled, and devices behind a remote poller are not reached.*
- [x] **MP-52 [M]: Before and after a change** - a deployment is verified by
  config drift, CPU, memory, loss and round-trip time only
  (`netcontrol/routes/deployments.py`). Needs MP-51. **Finish:** a state
  capture (routes, routing neighbors, interface states, MAC and ARP counts)
  before and after a deployment and on demand, the difference shown on the
  deployment and failing its verification by a set rule.
  *Done 2026-12-15: a deployment reads its devices just before the push and
  again in its verification; **State Before and After** in its details shows
  the difference, and a loss past its limits (`deployments.state_checks`,
  **State checks** in New Deployment) ends it `verification_failed`. On
  demand and any two compared: Change Management > State Captures,
  `/api/state-captures`. Commands per driver: `ShowCommands.state`
  (migration 0218). Files: new `netcontrol/device_state.py`,
  `netcontrol/routes/state_captures.py`, `routes/db/state_captures.py`,
  `routes/migrations/0218_state_captures.py`, `tests/test_device_state.py`,
  `tests/test_state_captures.py`, frontend `src/api/stateCaptures.ts`,
  `src/pages/StateCaptures/` and
  `src/pages/Deployments/DeploymentStateSection.tsx`, the journey
  `state-captures.md` (verify-plexus); changed
  `netcontrol/routes/deployments.py`, `command_runs.py` and `shared.py`,
  `netcontrol/drivers/show_commands.py`, `netcontrol/app.py`,
  `netcontrol/object_scope.py`, `routes/database.py`,
  `routes/db/topology.py`, `tests/test_deployment_credentials_reach_device_login.py`,
  frontend `deployments.ts`, `DeploymentDetailModal.tsx`,
  `NewDeploymentModal.tsx`, `ChangeManagement.tsx`, `breadcrumbs.ts`, and the
  docs and guides that name them. Left: a deployment that ends `failed` has
  no capture after it (compare one taken by hand); no OSPFv3 neighbors, no
  IOS-XR MAC table, ARP and EIGRP of the global table only on IOS; devices
  behind a remote poller are not reached; the parsers were checked against
  written sample output, not against real devices.*
- [x] **MP-53 [L]: Checks of running state** - compliance rules read config
  text only. Needs MP-51. **Finish:** a check that runs a show command or
  reads polled state and compares it with an expected value (neighbor count,
  an active gateway, a route present), on a schedule and when a named alert
  is raised, its failures as alerts and on the device header.
  *Done 2026-12-15: Monitoring > Configure > Rules, Kind **Running state
  checks** (`?kind=state`), `/api/monitoring/running-checks`. A check reads
  the routing neighbors up, the active HSRP or VRRP gateway, a route, the
  matching lines of an allow-listed show command, or a polled value, and
  compares it with an expected number; newest result per device (migration
  0219), one alert per check and device (`running_check_<id>`). A device that
  could not be read is `unread`: no alert raised or resolved. Files: new
  `netcontrol/running_checks.py`, `netcontrol/routes/running_checks.py`,
  `routes/db/running_checks.py`, `routes/migrations/0219_running_checks.py`,
  `tests/test_running_checks.py`, frontend `src/api/runningChecks.ts` and in
  `src/pages/Monitoring/` `RunningChecksTab.tsx`,
  `RunningCheckResultsModal.tsx`, `runningChecks.ts` and their tests; changed
  `netcontrol/device_state.py`, `host_health.py`, `alert_commands.py`,
  `alert_guidance.py`, `object_scope.py`, `app.py`, `routes/database.py`,
  `routes/db/monitoring.py`, frontend `configureTabs.ts`,
  `ConfigureRulesTab.tsx`, `alertOrigin.ts`, `healthReason.ts`,
  `notificationRoutes.ts`, and the docs and guides that name them. Left:
  devices behind a remote poller are not read live; no gateway reading on
  FortiOS, PAN-OS, ASA and ArubaOS-Switch (use a show command); the gateway
  parsers were checked against written sample output, not real devices.*
- [x] **MP-54 [M]: The trace says all it knows** - `longest_route`
  (`netcontrol/integrations/pathtrace/model.py`) follows the first of
  several equal-cost routes and says nothing of the rest; policy routes on
  inventory devices are a note; the trace stops at the gateway and shows no
  interface state. **Finish:** equal-cost paths are each followed or named
  with the verdict saying so, inventory route-maps decide the next hop where
  parsed, each end shows its access switch and port from the MAC and ARP
  data, and each hop shows its interface's utilization, errors and drops.
  *Done 2026-12-15: every equal-cost path is walked (up to 8 a direction),
  the verdict covers them all and the others are listed; route-maps of IOS,
  IOS-XE, NX-OS, ASA and FTD backups decide the next hop; an end that is one
  address carries `access` (switch, port, VLAN, MAC) and a hop through an
  inventory device `interfaces` (utilization, errors, drops). Files: new
  `netcontrol/integrations/pathtrace/policy_routes.py`,
  `netcontrol/routes/path_details.py`, `tests/test_path_trace_paths.py`;
  changed `tests/test_path_trace.py` and in `netcontrol/integrations/pathtrace/` `engine.py`, `model.py`,
  `ports.py`, `inventory.py`, `device_config.py`, `ios_config.py`,
  `asa_config.py`, `offline.py`; `netcontrol/integrations/meraki/`
  `forwarding.py`, `viewer_template.html`; `netcontrol/routes/meraki_topology.py`,
  `routes/db/ipam.py`; frontend `src/api/meraki.ts`,
  `src/pages/Topology/PathTracePanel.tsx`, `pathTrace.ts` and its test;
  `docs/path-trace.md`, `agent-index/backend/other-subsystems.md`, the
  `extend-topology-or-pathtrace` skill, `CHANGELOG.md`. Left: policy-based
  routing of EOS, AOS-CX, Junos, FortiOS, IOS-XR and PAN-OS is still a note;
  a device known only through an API source (Meraki, Cato, clouds) has no
  per-interface counters in a trace.*
  *FortiOS route priority, part 1 of 2 done 2026-12-16: the static routes of
  a saved FortiOS configuration carry their priority (an SD-WAN route its
  member's; unset: 0 before 7.0.3, 1 since), the lowest wins after the
  distance, and only routes equal in both are equal-cost paths; a static
  route out of an interface the configuration shuts down is not used (any
  platform). Files: `netcontrol/integrations/pathtrace/` `fortios_config.py`,
  `device_config.py`, `inventory.py`, `model.py`,
  `tests/test_path_trace_fortios.py`, `docs/path-trace.md`, `CHANGELOG.md`.
  Part 2 of 2 done 2026-12-16: a route table capture's priorities (the first
  number of `[1/0]` after a route) are read too, so a standby route a capture
  lists is not followed and routes equal in distance and priority each are;
  routes out of an interface without a gateway keep their distance and
  their second and later lines; a discard default route ranks with the
  other default routes (any platform). Files: `route_tables.py`,
  `fortios_config.py`, `inventory.py`, `model.py` there, `tests/test_path_trace_fortios.py`,
  `docs/path-trace.md`, `CHANGELOG.md`.*
- [x] **MP-55 [L]: Saved and past paths** - needs MP-06. A trace is run by
  hand against today's data. **Finish:** a trace can be saved, run on a
  schedule and alert when its verdict or hops change; a trace can be run as
  of a past date from the stored route history and config backups; two runs
  can be compared.
  *Done 2026-12-15: **Save path** keeps a trace that runs on a schedule and
  raises one `saved_path` alert while its verdict or hops differ from the
  expected run (**Accept as expected** moves it); `as_of` traces with the
  route tables, backups and source collections kept from a past date and
  names what is not kept; two runs of a saved path compare hop by hop.
  Retention keeps the route table and backup in force when the kept period
  starts. Files: new `netcontrol/trace_compare.py`,
  `netcontrol/routes/past_paths.py`, `netcontrol/routes/saved_paths.py`,
  `routes/db/saved_paths.py`, `routes/migrations/0220_saved_paths.py`,
  `tests/test_saved_paths.py`, frontend `src/api/savedPaths.ts`,
  `src/pages/Topology/` `SavedPathsModal.tsx`, `SavedPathFormModal.tsx`,
  `TraceComparison.tsx`, `savedPaths.ts` and their tests, the verify-plexus
  journey `saved-paths`; changed `routes/database.py`, `routes/db/`
  `monitoring.py`, `topology.py`, `meraki.py`, `netcontrol/` `app.py`,
  `object_scope.py`, `alert_guidance.py`, `alert_commands.py`,
  `integrations/pathtrace/engine.py`, `netcontrol/routes/`
  `meraki_topology.py`, `path_details.py`, `monitoring.py`,
  `tests/test_retention_latest_rows.py`, `tools/coverage_gate.py`, frontend
  `src/api/` `meraki.ts`, `monitoring.ts`, `src/lib/` `tracePath.ts`,
  `healthReason.ts`, `Topology.tsx`, `PathTracePanel.tsx`, `pathTrace.ts`,
  `src/pages/Monitoring/helpers.ts`, `notificationRoutes.ts`, and the docs
  and guides that name them. Left: past maps and cloud discovery are not
  kept, so a past trace uses today's links and skips cloud accounts; a past
  trace is not in the HTML export; users limited to inventory groups have
  no saved paths.*
- [x] **MP-56 [M]: Endpoint tracking** - MAC tracking rides on topology
  discovery and has no watch list. **Finish:** its own collection schedule,
  a watch list that alerts when an address appears or moves, an alert on an
  address never seen before in a chosen scope, and a free-port report per
  switch.
  *Done 2026-12-15: MAC and ARP tables are collected on their own schedule
  (**Settings > Discovery > MAC tracking**, off by default; topology discovery
  then leaves them alone); **Watch List**, **New Addresses** and **Free Ports**
  are tabs of MAC Tracking. Alerts (`watched_address`, `new_address`, subject
  kind `endpoint`) are judged after a whole collection, so an uplink is never
  taken for a move. Files: new `netcontrol/endpoint_tracking.py`,
  `netcontrol/endpoint_watch.py`, `netcontrol/routes/endpoint_tracking.py`,
  `routes/db/endpoint_tracking.py`, `routes/migrations/0221_endpoint_tracking.py`,
  `tests/test_endpoint_tracking.py`, frontend `src/api/endpointTracking.ts`,
  `src/lib/endpointPaths.ts`, `src/pages/NetworkTools/` `MacWatchList.tsx`,
  `NewAddressRules.tsx`, `FreePorts.tsx`, `EndpointFields.tsx`,
  `endpointTracking.ts`, `endpointTracking.test.tsx`, the verify-plexus journey
  `endpoint-tracking`; changed `routes/database.py`, `routes/db/`
  `mac_tracking.py`, `meraki.py`, `monitoring.py`, `netcontrol/` `app.py`,
  `object_scope.py`, `alert_guidance.py`, `alert_commands.py`,
  `netcontrol/routes/` `mac_tracking.py`, `state.py`, `topology.py`,
  `inventory_collection.py`, `meraki_topology.py`, `tools/coverage_gate.py`,
  `tests/test_mac_tracking.py`, `tests/test_mac_tracking_collect_permission.py`,
  frontend `MacTracking.tsx`, `DiscoveryTab.tsx`, `notificationRoutes.ts`,
  `src/pages/Monitoring/helpers.ts`, `src/api/monitoring.ts`,
  `src/lib/healthReason.ts` and tests, and the docs and guides that name them.
  Left: free ports count from the first read after the upgrade; Meraki switch
  ports are not in the free-port report; users limited to inventory groups
  have no watch list or rules.*

### User interface (second review)

- [x] **MP-57 [M]: Health score by site and role** - needs MP-04. The home
  page rolls health up by inventory group only. **Finish:** a network health
  figure and its trend, rolled up by site and device type, each opening its
  flagged devices.
  *Part 1 of 3 done 2026-12-16: the Dashboard's Network Health panel shows the
  share of polled devices that are `ok` now and, over the page's time range,
  the share of device time that was `ok`
  (`GET /api/monitoring/health-trend`), counting only the hosts the caller
  reads. Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/dashboard.ts,
  src/pages/Dashboard/Dashboard.tsx, NetworkHealthPanel.tsx,
  NetworkHealthPanel.test.tsx, docs/dashboard.md, docs/monitoring.md,
  docs/api-reference.md, CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 2 of 3 done 2026-12-16: a **Site Health** panel on the Dashboard shows
  each site's share healthy now, its trend and its flagged devices, which open
  with their reasons; `health-rollup` buckets carry `points` and `flagged`, so
  count and list come from one response (tested for a restricted user).
  Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, tests/test_health_history.py,
  tests/test_host_health.py, netcontrol/static/frontend/src/api/dashboard.ts,
  src/components/FlaggedHostItem.tsx, src/pages/Dashboard/Dashboard.tsx,
  SiteHealthPanel.tsx, SiteHealthPanel.test.tsx,
  src/pages/FloorPlan/SiteFlaggedModal.tsx, docs/dashboard.md,
  docs/monitoring.md, docs/api-reference.md, CHANGELOG.md,
  agent-index/backend/monitoring.md.*
  *Part 3 of 3 done 2026-12-16: a **Device Type Health** panel on the
  Dashboard shows each device type's share healthy now, its trend and its
  flagged devices (`health-rollup?by=device_type`); a type with nothing
  flagged shows 0 and opens no list. Checked with mixed types in the tests
  and in the running app. Files: netcontrol/health_history.py,
  netcontrol/routes/monitoring.py, routes/db/host_health.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/dashboard.ts, src/lib/deviceTypes.ts,
  src/pages/Dashboard/Dashboard.tsx, SiteHealthPanel.tsx,
  SiteHealthPanel.test.tsx, docs/dashboard.md, docs/monitoring.md,
  docs/api-reference.md, CHANGELOG.md, TODO.md.*
- [x] **MP-58 [M]: Charts and time range** - charts have no zoom, export or
  statistics (`lib/echart-core.ts`), the device Overview and interface
  charts carry no alert or change marks, and the time range is in local
  storage with presets to 30 days. **Finish:** drag zoom, PNG and CSV
  export, minimum, average, maximum and 95th percentile per series, marks
  for alerts, config changes and deployments, the range in the URL with a
  custom range, 90 and 365 days and compare-with-previous.
  Slice 1 of 8 done 2026-12-16: the range is in the URL (`?range=`), with
  90d, 365d and custom dates; chart endpoints take `start`/`end`; files:
  `lib/timeRange.tsx`, `lib/timeRangeMap.ts`, `components/TimeRangeBar.tsx`,
  `routes/metrics_engine.py`, `routes/qos.py`,
  `DeviceDetail/InterfaceTab.tsx`. Left: drag zoom, PNG and CSV
  export, per-series statistics, chart marks; views
  that end now (health, top interfaces, flows, error counts) have no custom
  window.
  Slice 2 of 8 done 2026-12-16: **Compare with previous** (`?compare=previous`)
  on the device Overview and Interfaces line charts, the equal period before
  drawn dashed; files: `lib/compare.ts`, `lib/timeRange.tsx`,
  `lib/timeRangeMap.ts`, `components/TimeRangeBar.tsx`,
  `DeviceDetail/DeviceDetail.tsx`, `InterfaceTab.tsx`, `InterfaceDetail.tsx`,
  `QosTab.tsx`, `MeasuredValuesSection.tsx`, `routes/metrics_engine.py`,
  `routes/qos.py`. Compare left out: custom
  dashboard panels, the alert detail chart, flows and error trends do not compare.
  Slice 4 of 8 done 2026-12-17: **PNG download** on every shared line chart
  (`TimeSeriesChart`, button in its top right corner, twice the screen size on
  the page background); checked in a real browser: a 60-point chart gave a
  1200x600 PNG of 75,679 bytes with its axes, line and text drawn. Files:
  `lib/chartImage.ts`, `lib/chartImage.test.ts`, `lib/echart.tsx`,
  `docs/dashboard.md`. Left: drag zoom, CSV export, per-series statistics,
  chart marks on the device charts.
  Slice 5 of 8 done 2026-12-17: **CSV download** next to the PNG button on
  every shared line chart: one `Time (UTC)` column, one column per displayed
  series, blank cells for missing samples, unique headers, escaped text.
  Files: `lib/chartCsv.ts`, `lib/chartCsv.test.ts`, `lib/echart.tsx`,
  `lib/chartLayout.ts`, `docs/dashboard.md`.
  Slice 6 of 8 done 2026-12-17: **Stats** button on every shared line chart
  opens minimum, average, maximum and 95th percentile (nearest rank) per
  series; empty series show No data. Files: `lib/chartStats.ts`,
  `lib/chartStats.test.ts`, `lib/echart.tsx`, `docs/dashboard.md`. Left: drag
  zoom, chart marks on the device charts.
  Slice 7 of 8 done 2026-12-17: **alert marks** on the device Overview and
  interface line charts: a dashed line at each alert event of that device
  inside the plotted span (edges kept; other hosts' and out-of-range alerts
  left out), from the device's own alerts
  (`GET /api/monitoring/hosts/{id}/alert-marks`, raised or cleared in the
  range). Files: `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `tests/test_monitoring_api.py`, `lib/alertMarks.ts`, `lib/alertMarks.test.ts`,
  `DeviceDetail/HostChart.tsx`, `HostChart.test.tsx`, `DeviceDetail.tsx`,
  `InterfaceTab.tsx`, `InterfaceDetail.tsx`, `api/dashboard.ts`,
  `docs/dashboard.md`, `CHANGELOG.md`.
  Slice 8 of 8 done 2026-12-17: **config change and deployment marks** on the
  same device charts: a line at each config change detected on that device
  (`GET /api/config-drift/hosts/{id}/change-marks`) and at the start of each
  deployment that targeted it (`GET /api/deployments/hosts/{id}/marks`), each
  answering only for a host the caller may read and a feature the caller
  holds. Files: `routes/db/topology.py`, `netcontrol/routes/config_drift.py`,
  `netcontrol/routes/deployments.py`, `tests/test_host_change_marks.py`,
  `lib/alertMarks.ts`, `alertMarks.test.ts`, `DeviceDetail/HostChart.tsx`,
  `HostChart.test.tsx`, `api/dashboard.ts`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`.
  Slice 3 of 8 done 2026-12-18: **drag zoom** on every shared line chart
  (drag selects a time stretch, **Reset zoom** returns to the selected outer
  range, kept across data refreshes). Files: `lib/chartZoom.ts`,
  `lib/chartZoom.test.ts`, `lib/echart.tsx`, `lib/echart-core.ts`,
  `docs/dashboard.md`, `CHANGELOG.md`. Left: nothing named; the parent stays
  open for a final review.
  *Done 2026-12-18: all 8 slices; the range in the URL with custom dates, 90 and 365 days and compare-with-previous, drag zoom,
  PNG and CSV download, minimum / average / maximum / 95th percentile, and alert, config change and deployment marks on the
  device charts, each checked against the Finish line at the MP-65 close. Left: views that end now (health, top interfaces,
  flows, error counts) have no custom window; custom dashboard panels, the alert detail chart, flows and error trends do not
  compare; the marks are on the device Overview and interface charts only.*
- [x] **MP-59 [L]: Metrics side by side** - needs MP-58. **Finish:** a page
  where metrics of several devices and interfaces share one timeline with a
  common cursor, a second axis and the marks of MP-58, its selection in the
  URL, opened from a device, an interface and an alert. *Why: SolarWinds
  PerfStack.*
  Slice 1 of 4 done 2026-12-18: **Compare Metrics** page (`/metric-compare`, Observe):
  device metrics and interface in, out and utilization of several devices on one
  timeline, added and removed one by one, series in the URL (`s=`), one chart per
  unit; files: `lib/metricCompare.ts`, `api/metricCompare.ts`,
  `pages/MetricCompare/MetricCompare.tsx`, tests beside them, `App.tsx`,
  `lib/pageLoaders.ts`, `lib/breadcrumbs.ts`, `lib/timeRangeMap.ts`,
  `components/Sidebar.tsx`, `docs/dashboard.md`, `CHANGELOG.md`. Left:
  MP-58 marks, opened from a device, an interface and an alert.
  Slice 2 of 4 done 2026-12-18: **one cursor and a second axis**: charts share
  a cursor group and one time window (`lib/chartSync.ts`), and exactly two units
  can share one chart with a right axis (`axes=2`); files: `lib/echart.tsx`,
  `lib/chartSync.ts`, `lib/metricCompare.ts`, `MetricCompare.tsx`, tests beside
  them, `docs/dashboard.md`, `CHANGELOG.md`. Left: MP-58 marks, opened from a
  device, an interface and an alert.
  Slice 3 of 4 done 2026-12-18: **MP-58 marks on the page**: each chart marks
  the alerts, config changes and deployments of its devices inside the span it
  plots, titled with the device, from the device pages' own queries
  (`useCompareMarks`); files: `api/dashboard.ts`, `api/metricCompare.ts`,
  `lib/metricCompare.ts`, `MetricCompare.tsx`, tests beside them,
  `docs/dashboard.md`, `CHANGELOG.md`.
  Slice 4 of 4 done 2026-12-18: **opened from a device, an interface and an alert**:
  Compare metrics buttons fill the `s=` selection (`deviceCompareLink`,
  `interfaceCompareLink`, `alertCompareLink`); a link naming a removed device
  keeps the other lines; files: `lib/metricCompare.ts`, `DeviceDetail.tsx`,
  `InterfaceDetail.tsx`, `AlertDetail.tsx`, tests, `docs/dashboard.md`,
  `CHANGELOG.md`. Left: none.
- [x] **MP-60 [M]: Global search** - search is per feature. **Finish:** one
  box in the header finds devices, interfaces, addresses, MAC addresses,
  alerts, sites and integration entities, scoped to what the user may read,
  opened from the keyboard.
  Slice 1 of 4 done 2026-12-18: **header search for devices**: `GET /api/search?q=` (readable
  devices by name, address or model, scoped and feature gated) and a box in the header opened
  with Ctrl+K or /, arrow keys and Enter; files: `netcontrol/routes/global_search.py`,
  `routes/db/inventory.py`, `tests/test_global_search.py`, `components/HeaderSearch.tsx`,
  `api/search.ts`, `lib/headerSearch.ts`, `App.tsx`, `style.css`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts, sites and integration entities.
  Slice 2 of 4 done 2026-12-18: **interfaces, IP addresses and MAC addresses**: kinds `interface`
  (monitoring), `address` (interface addresses with inventory, ARP entries with mac-tracking) and `mac`
  (mac-tracking), each row tested against its host's object scope in SQL; files:
  `netcontrol/routes/global_search.py`, `routes/db/inventory.py`, `routes/db/mac_tracking.py`,
  `tests/test_global_search.py`, `components/HeaderSearch.tsx`, `api/search.ts`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts, sites and integration entities.
  Slice 3 of 4 done 2026-12-18: **sites and integration entities**: kinds `site` (feature
  `organization`, only readable sites, detail is region and address: no counts or tenant) and
  `integration` (tracked vendor entities from `topology_entity_state`, feature `monitoring`, only when
  matched to a readable host, opening their availability detail; and cloud accounts and discovered
  resources, `cloud-visibility`, hidden from callers limited to inventory groups); files:
  `netcontrol/routes/global_search.py`, `routes/db/geolocation.py`, `routes/db/cloud.py`,
  `routes/db/topology_availability.py`, `tests/test_global_search.py`, `components/HeaderSearch.tsx`, `api/search.ts`,
  `docs/dashboard.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts.
  Slice 4 of 4 done 2026-12-18: **alerts**: kind `alert` (feature `monitoring`; message, metric, type or device
  name; only alerts of readable hosts, hostless alerts only for unrestricted callers; opens `/monitoring/alerts/<id>`);
  files: `netcontrol/routes/global_search.py`, `routes/db/monitoring.py`, `tests/test_global_search.py`,
  `components/HeaderSearch.tsx`, `api/search.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: none.
- [x] **MP-61 [M]: Top lists and CSV** - the home page ranks five by CPU,
  memory, errors and peak rate. **Finish:** a top list page with a chosen
  count for utilization percent, loss, response time, flapping interfaces
  and most alerts, and CSV export of the Devices, Alerts, Events,
  Availability and SLA lists, filtered as shown.
  Slice 1 of 6 done 2026-12-18: **top list page with utilization percent**: page `/top-lists`
  (Observe, feature `dashboard`) with a count (5 to 100) and period (1h, 6h, 24h) in the address, and
  `GET /api/dashboard/top-interface-utilization` (average of the stored per-sample utilization, object
  scoped; order and limit tested with known values); files: `routes/db/metrics.py`,
  `netcontrol/routes/dashboards.py`, `tests/test_dashboard_top_interface_utilization.py`,
  `pages/TopLists/TopLists.tsx`, `lib/topList.ts`, `api/dashboard.ts`, `App.tsx`, `Sidebar.tsx`,
  `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left:
  loss, response time, flapping interfaces and most alerts lists; CSV export of the five lists.
  Slice 2 of 6 done 2026-12-18: **loss and response time lists**: the page gains "Devices by packet loss"
  and "Devices by response time" (average and peak of the stored polls, `value` in percent or
  milliseconds; a poll with no measurement is skipped, a device with none is left out, a loss average of
  0 is left out; object scoped; ties by host id) from `GET /api/dashboard/top-device-loss` and
  `/top-device-response-time`; files: `routes/db/monitoring.py`, `netcontrol/routes/dashboards.py`,
  `tests/test_dashboard_top_device_loss_response.py`, `pages/TopLists/TopLists.tsx`, `lib/topList.ts`,
  `api/dashboard.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`,
  `CHANGELOG.md`. Left: flapping interfaces and most alerts lists; CSV export of the five lists.
  Slice 3 of 6 done 2026-12-18: **flapping interfaces and most alerts lists**: the page gains "Flapping interfaces"
  (count of recorded up/down changes per interface in the period, first sighting from `unknown` not counted,
  last change shown, name from the period's samples) and "Devices with the most alerts" (alerts created in
  the period in any state, `open_count` and `critical_count` beside, hostless alerts not counted; ties by
  open count, then host id); object scoped; from `GET /api/dashboard/top-interface-flaps` and
  `/top-device-alerts`; files: `routes/db/monitoring.py`, `netcontrol/routes/dashboards.py`,
  `tests/test_dashboard_top_flaps_alerts.py`, `pages/TopLists/TopLists.tsx`, `lib/topList.ts`,
  `api/dashboard.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`,
  `CHANGELOG.md`. Left: CSV export of the Devices, Alerts, Events, Availability and SLA lists.
  Slice 4 of 6 done 2026-12-18: **CSV export of the Devices list**: `GET /api/monitoring/polls/export` (feature
  `monitoring`, object scoped) takes the list's filters and returns every matching readable host, all pages, in the
  list's order, text cells guarded against formulas; **Export CSV** button on the Devices tab with the same filters;
  files: `netcontrol/routes/monitoring.py`, `tests/test_monitoring_list_paging.py`, `api/monitoring.ts`,
  `pages/Monitoring/DevicesTab.tsx`, `DevicesTab.test.tsx`, `docs/monitoring.md`, `docs/api-reference.md`,
  `CHANGELOG.md`. Left: CSV export of the Alerts, Events, Availability and SLA lists.
  Slice 5 of 6 done 2026-12-18: **CSV export of the Alerts and Events lists**: `GET /api/monitoring/alerts/export`
  and `GET /api/metrics/events/export` (feature `monitoring`, object scoped) take the list's filters and return every
  matching readable row, all pages, newest first; shared `csv_document` / `csv_cell` in `netcontrol/csv_cells.py`
  (the Devices export uses it too); **Export CSV** on the Alerts tab (state, severity, search, source, churn, owner,
  host, rule, subject) and on Events (type, severity, search, range, custom times); files: `netcontrol/csv_cells.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`, `tests/test_monitoring_list_paging.py`,
  `tests/test_event_viewer.py`, `api/monitoring.ts`, `pages/Monitoring/AlertsTab.tsx`, `EventsTab.tsx` and their tests,
  `docs/monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: CSV export of the Availability and SLA lists.
  Slice 6 of 6 done 2026-12-18: **CSV export of the Availability and SLA lists**: `GET /api/availability/summary/export`
  and `GET /api/sla/summary/export` (feature `monitoring`, object scoped) take the list's period (`days`, 1 to 365) and
  group, the SLA one also the device search (`q`), and return the readable devices in the list's order (an empty result is
  the header only; text cells guarded against formulas; the Availability list's outages table is not exported);
  **Export CSV** on the Availability and SLA tabs with the period, group and search shown; files: `netcontrol/routes/monitoring.py`,
  `tests/test_availability_sla_export.py`, `api/monitoring.ts`, `pages/Monitoring/AvailabilityTab.tsx`, `SlaTab.tsx` and their
  tests, `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: none.
- [x] **MP-62 [M]: Device and interface pages** - no per-device poll, no
  neighbors list, no link to the map from a device or an alert; the
  interface table has no search, sort, alias or trend; the interface detail
  has no utilization percent, optic levels or connected device. **Finish:**
  each of those, the write actions shown only to who may use them.
  Slice 1 of 6 done 2026-12-18: **per-device poll**: `POST /api/monitoring/hosts/{host_id}/poll-now` (feature
  `monitoring` write, object write on the device's group, `404` outside the read scope, not refused by a fleet poll,
  audited as `poll.manual_host`); **Poll now** in the device page header, hidden for read-only accounts and read-only
  groups; files: `netcontrol/routes/monitoring.py`, `tests/test_monitoring_api.py`, `api/monitoring.ts`,
  `pages/DeviceDetail/PollNowButton.tsx`, `PollNowButton.test.tsx`, `DeviceDetail.tsx`, `DeviceDetail.test.tsx`,
  `docs/monitoring.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: neighbors list, map
  link, interface search / sort / alias / trend, interface utilization percent, optic levels, connected device.
  Slice 2 of 6 done 2026-12-18: **neighbors list and map links**: `GET /api/monitoring/hosts/{host_id}/neighbors`
  (feature `monitoring`, object scoped; both ends of the CDP / LLDP links, a neighbor in an unreadable group left out,
  one outside the inventory kept by its announced name); **Neighbors** table on the device Overview linking each
  neighbor to its device page and `/topology?host=`; **Show on map** on the device header, alert details and alert
  list (hidden without the `topology` feature); files: `netcontrol/device_neighbors.py`, `netcontrol/routes/monitoring.py`,
  `tests/test_monitoring_api.py`, `api/deviceNeighbors.ts`, `lib/mapPath.ts`, `pages/DeviceDetail/NeighborsSection.tsx`,
  `DeviceDetail.tsx`, `pages/Monitoring/AlertsTab.tsx`, `AlertDetail.tsx`, `pages/Inventory/HostPanel.tsx`, `docs/monitoring.md`,
  `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: interface search / sort / alias / trend,
  interface utilization percent, optic levels, connected device.
  Slice 3 of 6 done 2026-12-18: **interface search, sort and alias**: search box on the device Interfaces tab (name, alias,
  status; every word must match), sortable headers on every interface table, **Alias** column; files:
  `pages/DeviceDetail/InterfaceTab.tsx`, `InterfaceTab.test.tsx`, `interfaceTable.ts`, `interfaceTable.test.ts`,
  `docs/monitoring.md`, `CHANGELOG.md`. Left: interface trend, utilization percent, optic levels, connected device.
  Slice 4 of 6 done 2026-12-18: **interface trend**: **Trend** column (in plus out, from the samples the tab holds, no request
  per row; a dash under two readings) on every interface table (physical, port-channel, tunnel and other); files: `pages/DeviceDetail/InterfaceTab.tsx`,
  `InterfaceTab.test.tsx`, `interfaceTrend.ts`, `interfaceTrend.test.ts`, `TrendCell.tsx`, `docs/monitoring.md`, `CHANGELOG.md`.
  Left: interface utilization percent, optic levels, connected device.
  Slice 5 of 6 done 2026-12-18: **interface utilization percent and optic levels**: interface detail shows speed (Unknown
  and no percent when the device reports none), utilization now and at its peak in the range, the in and out rates, and
  the open `optic_level_alarm` alerts of that interface (levels within thresholds are not collected, said in the section);
  files: `pages/DeviceDetail/InterfaceDetail.tsx`, `InterfaceDetail.test.tsx`, `interfaceLevels.ts`, `interfaceLevels.test.ts`,
  `docs/monitoring.md`, `CHANGELOG.md`. Left: connected device; a stored optic level reading for every optic (needs a
  collector and a table).
  Slice 6 of 6 done 2026-12-18: **connected device on interface detail**: **Connected device** section from the device's
  neighbors (port name matched short or long; a readable inventory neighbor links to its page, an unknown peer shows its
  announced name, an unreadable peer is left out by the server); files: `pages/DeviceDetail/InterfaceDetail.tsx`,
  `InterfaceDetail.test.tsx`, `interfaceLevels.ts`, `docs/monitoring.md`, `CHANGELOG.md`. Left: a stored optic level
  reading for every optic (needs a collector and a table).
  *Done 2026-12-18: all 6 slices; each of the Finish line's pieces is on the device and interface pages, the write action
  (Poll now) shown only to who may use it and refused on the server otherwise; checked at the MP-65 close. Left: a stored optic
  level reading for every optic (needs a collector and a table); interface-scope graph templates on the interface page (MP-64).*
- [x] **MP-63 [M]: The map has a URL** - group, layout, overlay and focus
  are component state; one `topology_node_positions` layout serves every
  user. **Finish:** the map state in the URL, named views per user with the
  shared layout kept as the default, and a link that opens a device with
  its neighbors.
  Slice 1 of 3 done 2026-12-18: **map state in the URL**: `?group=`, `?layout=`, `?overlay=`
  and `?host=` round-trip and survive a reload; a group the account cannot see or a device
  not on the map is dropped; files: `pages/Topology/mapUrl.ts`, `mapUrl.test.ts`, `Topology.tsx`,
  `api/topology.ts`, `docs/core-concepts.md`, `CHANGELOG.md`. Left: named views per user, the link with neighbors.
  Slice 2 of 3 done 2026-12-18: **named map views per user**: `topology_saved_views` (migration 0226), `GET|POST /api/topology/views`,
  `DELETE /api/topology/views/{id}` (own views only, read access to the map is enough), **Saved views** and **Save view** on the
  toolbar, the shared `topology_node_positions` layout left as the default; files: `netcontrol/routes/topology_views.py`,
  `routes/db/topology.py`, `pages/Topology/SavedViews.tsx`, `mapUrl.ts`, `tests/test_topology_saved_views.py`,
  `docs/api-reference.md`. Left: the link that opens a device with its neighbors.
  Slice 3 of 3 done 2026-12-18: **link with neighbors**: `/topology?host=<id>&neighbors=1` zooms in on the device and lights it
  with the devices linked to it by the drawn edges (what the account can see), the rest dimmed; the device page's **Show on map**
  uses it; a missing or filtered-out device is reported and the parameters dropped; files: `pages/Topology/mapUrl.ts`,
  `mapUrl.test.ts`, `Topology.tsx`, `lib/mapPath.ts`, `mapPath.test.ts`, `pages/DeviceDetail/DeviceDetail.tsx`,
  `docs/core-concepts.md`, `CHANGELOG.md`. Left: none.
- [x] **MP-64 [L]: Dashboards and graph templates** - needs MP-25. Custom
  panels are line, bar, gauge, heatmap and table of one metric; a dashboard
  is its owner's only; graph templates are stored and drawn nowhere
  (`docs/graph-templates.md`). **Finish:** top list, alert list, status and
  text panels, several metrics per panel, a metric picker, sharing by role,
  import and export, a wall mode (full screen, rotation) and the device page
  drawing its graph templates. Closes **NOC wall dashboard mode**.
  Slice 1 of 10 done 2026-12-18: **top list panel** (chart type Top list: hosts ranked by mean of the metric,
  Hosts shown 1-25, Rank, Host group scope; stored in `metric_query_json`, no migration); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`.
  Left: alert list, status and text panels, several metrics per panel, metric picker, sharing by role, import and
  export, wall mode, device page graph templates.
  Slice 2 of 10 done 2026-12-18: **alert list panel** (chart type Alert list: Severity, Alerts state, Alerts shown 1-25, host;
  reads `GET /api/monitoring/alerts`, so group scope is the server's; stored in `metric_query_json`, no migration; no host
  group field, the alerts list has no group filter); files: `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,
  customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: status and text panels, several metrics per panel,
  metric picker, sharing by role, import and export, wall mode, device page graph templates.
  Slice 3 of 10 done 2026-12-18: **status panel** (chart type Status: current health of the devices of one host and group,
  count per status and worst devices first, Devices shown 1-25; reads the Dashboard summary's device health, rated as the
  Devices panel rates it, so a polled device with no health known shows as Unknown and a never polled one is not listed; stored in `metric_query_json`, no migration); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`.
  Left: never polled devices in the status panel (the summary omits them), text panels, several metrics per panel, metric picker, sharing by role, import and export, wall mode, device
  page graph templates.
  Slice 4 of 10 done 2026-12-18: **text panel** (chart type Text: a note up to 2000 characters in `metric_query_json.text`, no migration; shown as plain
  React text with line breaks kept, so markup is inert and `$host` is not replaced; no metric, host or group fields); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: several metrics per
  panel, metric picker, sharing by role, import and export, wall mode, device page graph templates.
  Slice 5 of 10 done 2026-12-18: **metric picker** (panel editor Metric is a select of readable built-in names plus custom OID/REST metrics; a stored metric not in the list is appended so older panels keep it; no migration); files: `pages/Dashboard/{PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: sharing by role, import and export, wall mode, device page graph templates.
  Slice 6 of 10 done 2026-12-18: **several metrics per panel** (Line panels only: `metrics` list of up to 3 further metrics in `metric_query_json`, no migration, same host/group/range; series named host · metric; older panels have none; other types drop them on save); files: `api/dashboard.ts` (`useExtraMetricsQueries`), `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx,panelLinks.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: sharing by role, import and export, wall mode, device page graph templates.
  Slice 7 of 10 done 2026-12-18: **sharing by role** (`dashboards.shared_with`, migration 0227: a `{roles, groups}` rule as secret variables use, empty = private; **Share** for the owner and admins, view only for the rest; a non-admin owner picks only their own access groups; `GET /api/dashboards/{id}/share-options`; panel data stays scoped to the viewer; changes audited); files: `netcontrol/routes/dashboards.py`, `routes/db/metrics.py`, `tests/test_dashboard_sharing.py`, `api/dashboard.ts`, `lib/accessGroups.ts`, `components/{AccessRuleChecks,AccessGroupChecks}.tsx`, `pages/Dashboard/{ShareDashboardModal,DashboardViewer,CustomDashboards,dashboardSharing.test}.tsx`, `helpers.ts`, `docs/dashboard.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: import and export, wall mode, device page graph templates.
  Slice 8 of 10 done 2026-12-18: **import and export** (`GET /api/dashboards/{id}/export` for anyone who may open it; `POST /api/dashboards/import` makes a private dashboard of the caller's, all or nothing in one transaction; the whole file is checked first with a `detail.fields` answer, host and group ids checked for existence and the caller's read scope with one answer for both; audited `dashboard.import`; no migration); files: `netcontrol/routes/dashboards.py`, `routes/db/metrics.py`, `tests/test_dashboard_import_export.py`, `api/dashboard.ts`, `pages/Dashboard/{CustomDashboards,DashboardViewer}.tsx`, `dashboardFile.ts`, `dashboardFile.test.ts`, `dashboardSharing.test.tsx`, `docs/dashboard.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: wall mode, device page graph templates.
  Slice 9 of 10 done 2026-12-18: **wall mode** (**Wall** button on the viewer: full screen where allowed, else the window; rotation off or 15 s to 5 min over `GET /api/dashboards` so only dashboards the account may open; a missing current one goes to the first; Esc or **Exit wall** leaves; client only, no migration, rotation not saved); files: `pages/Dashboard/{DashboardViewer.tsx,wall.ts,wall.test.tsx}`, `css/style.css`, `docs/dashboard.md`, `CHANGELOG.md`. Left: device page graph templates.
  Slice 10 of 10 done 2026-12-18: **device page graph templates** (Overview card **Graph templates**: one chart per enabled device-scope host graph from `GET /api/host-graphs?host_id=` and the template's series, over the page range; metric with no samples named under the chart; no graphs shows an empty message; hidden on 403; client only, no migration); files: `pages/DeviceDetail/{GraphTemplatesSection.tsx,graphTemplateCharts.ts,GraphTemplatesSection.test.tsx,DeviceDetail.tsx,DeviceDetail.test.tsx}`, `api/graphTemplates.ts`, `docs/graph-templates.md`, `CHANGELOG.md`. Left: interface-scope host graphs on the interface page.

- [x] **MP-65 [M]: Final check and close** - as MP-34 for everything since
  MP-50; then every MP item is ticked or carries its `Left:`, finished items
  move to `DONE.md`, and the final report holds one commit message per
  stage.
  Part 1 of 4 done 2026-12-18 (backend): `ruff check .` clean; `build_agent_index.py --check`,
  `check_rules.py` and `build_wiki.py --check` pass; the 77 pytest files covering
  the changed Python files ran against a scratch Postgres (2171 passed, 1 failed;
  the failing file passes after the fix, 16 passed); frontend `npm run lint`
  (0 errors), `typecheck` clean, `vitest related` 1233 passed (135 files).
  Fixed: day windows in `tests/test_interface_history_tiers.py` and
  `tests/test_report_capacity.py` that only held early in the UTC day; two
  prose comments in `netcontrol/environment_health.py` and
  `netcontrol/routes/export_templates.py` that older mypy read as type comments.
  Left: `bandit` (the local one crashes on Python 3.14), `mypy netcontrol
  templates` (48 local errors from missing stubs and an older mypy, none in files
  changed since MP-50), the full suite and coverage gate, pip-audit, secret scan
  and the Docker/systemd checks, all for CI; MP-58 and MP-62 are still unticked.
  Part 2 of 4 done 2026-12-18 (frontend): `npm run lint`, `typecheck`,
  `build` clean; `vitest related` on the 54 changed frontend files 1296
  passed (144 files). Walked in the running app on a scratch Postgres: sign-in
  and Dashboard, all seven Monitoring tabs and sub-tabs, a custom dashboard
  with Wall mode in and out, device page, Top Lists, Availability Export CSV
  (0 console and HTTP errors). Walked again 2026-12-19 on a scratch Postgres seeded
  with the demo hosts, links, metric and interface samples, graph templates
  applied to three hosts and a four-panel dashboard (0 console and HTTP errors in
  every run, except one 422 on a dashboard file that held an invalid panel type):
  Topology map with nodes, a saved view saved and listed, Path Mode traces from a
  path test and from a device, the dashboard Share dialog (group shared, "Shared
  with other users" shown), line, gauge, top list and text panels with data,
  dashboard export, import (audited, 4 panels), the device Graph templates card
  with charts, the Neighbors card with two CDP rows, and the interface page (traffic,
  errors, neighbor). Found: a panel stored through the API with an unknown chart
  type cannot be re-imported (in `agent-index/known-issues.md`). Not walked: the
  dashboard import by the file picker (the file was handed to the page's input),
  the real download of Export, and Graph templates charts for metrics the seed
  lacks (CPU, memory, response time show No data). `npm run audit:gate`
  and the full vitest suite left to CI.
  Part 3 of 4 done 2026-12-18 (route authorization): the 101 routes new to
  `agent-index/generated/api-routes/` since MP-50 and the changed handlers of
  older ones checked against their gate, the handler and the second-user
  tests; reads follow the feature and the caller's object scope, writes the
  Modify level, owner or admin rule, enforced on the server. No code change
  was needed. Added: second-user tests for the traffic alert rules and
  application definitions and for editing a report of another inventory
  group; the `AUTHORIZATION_MATRIX.md` rows it lacked (header search, saved
  map views, MIBs, OID walk, custom values, REST pollers, traffic rules,
  report edit). Files: `AUTHORIZATION_MATRIX.md`, `tests/test_flow_depth.py`,
  `tests/test_report_definition_update.py`. Left: part 4 (the close), and
  the full suite for CI.
  Part 4 of 4 done 2026-12-18 (the close): MP-58 (8 of 8 slices) and MP-62 (6 of 6) checked against their Finish lines, their
  guides and API reference rows true, and ticked with their `Left:`; every MP item from MP-01 to MP-64 is now ticked, the
  ones with work left carrying it in a `Left:` (MP-66 and MP-67 stay in TODO.md, not queued); the ticked items moved to
  `DONE.md` under their headings. Left: the full suite and coverage
  gate, `bandit`, `mypy netcontrol templates`, pip-audit, secret scan, the Docker/systemd checks and `npm run audit:gate`,
  all for CI.
  *Done 2026-12-19: all 4 parts; backend and frontend checks, the walk in the running app (the screens it did not reach are
  named in part 2), the route authorization check and the close of MP-01 to MP-64 are recorded above. Left: the full suite and coverage
  gate, `bandit`, `mypy netcontrol templates`, pip-audit, secret scan, the Docker/systemd checks and `npm run audit:gate`, all for CI;
  in part 2, the dashboard import by the file picker, the real Export download and Graph templates charts for CPU, memory and response time.*
