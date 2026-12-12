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
