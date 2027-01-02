"""
database.py - Async database layer for Plexus (PostgreSQL only).

Queries, the schema below and the numbered migrations are written in a
portable SQLite-style SQL dialect (``?`` placeholders, ``datetime('now')``,
``INSERT OR IGNORE`` ...) and translated to PostgreSQL at execution time by
``_PostgresConnectionCompat``.

Tables:
    inventory_groups  - device groups (name, description)
    hosts             - individual devices linked to a group
    device_definitions - administrator SNMP definitions, separate from shipped files
    playbooks         - registered automation scripts
    templates         - reusable config snippets
    credentials       - encrypted SSH credentials per inventory group
    jobs              - execution history
    job_events        - per-host log lines for each job
    saved_jobs        - a job launch kept under a name, with saved_job_access_groups (who it is shared
                        with) and saved_job_credentials (each user's own credential for it; migration 0261)
    fix_rules         - versioned suggestions for a saved job, disabled by default (migration 0290)
    fix_failure_streaks - consecutive failures for one rule revision (migration 0293)
    fix_events, fix_proposals - durable sources and single-device review inbox (migration 0291)
    fix_transitions  - decisions, starts and stops of approved fixes (migration 0292)
    job_schedules     - a saved job run once or on a calendar as its creator (migration 0265)
    job_schedule_runs - what a schedule decided for each start that came due: a job, or why none
                        (migration 0266), and whether its notice was settled (migration 0267)
    workflows         - saved jobs run as steps with links between them, with workflow_access_groups
                        (who it is shared with), workflow_runs (a run and its own copy of the
                        steps; migration 0270) and workflow_run_steps (how each step of a run
                        stands; migration 0271; notified_at: migration 0272)
    command_runs      - read-only show commands run on hosts, with command_run_hosts and command_run_outputs
                        (what each host answered per command; migration 0216; alert_id, the alert
                        a run was made for: migration 0217)
    diagnosis_runbooks - read-only diagnosis step lists, with diagnosis_runbook_steps
    diagnosis_runs    - a runbook run on one device and its finding, with diagnosis_run_steps
    audit_events      - immutable audit trail for auth, CRUD, and operational actions
    topology_links    - discovered L2/L3 neighbor relationships between devices
    interface_stats   - SNMP interface counter snapshots for utilization calculation
    topology_changes  - detected topology differences between discovery runs
    discovery_crawl_finds - devices the CDP / LLDP discovery crawl found outside the inventory,
                        for review before they are added (migration 0213)
    stp_port_states   - latest spanning-tree port states per host/VLAN
    stp_topology_events - spanning-tree root/state change events
    stp_root_policies - expected STP root-bridge policy by group/VLAN
    config_baselines  - intended/golden configuration per host
    config_snapshots  - timestamped running-config captures per host
    config_drift_events - detected configuration drift instances
    config_backup_policies - scheduled configuration backup policies per group
    config_backups     - stored configuration backup records
    aci_config_versions - masked APIC policy history per fabric source
    compliance_profiles - golden template compliance rule sets
    compliance_profile_assignments - profile-to-group bindings with scan schedule
    compliance_scan_results - per-host compliance scan findings
    risk_analyses          - pre-change risk analysis records
    deployments            - deployment orchestration records with rollback support
    deployment_checkpoints - pre/post deployment validation checks
    deployment_snapshots   - per-host config snapshots captured before/after deployment
    state_captures    - running state of devices before and after a deployment or on demand, with
                        state_capture_hosts (what each device held; migration 0218;
                        linked to upgrade devices and config backups by migration 0229)
    host_health_transitions - each change of a host's health state with its top reason then (migration 0222)
    running_checks    - checks of running state against an expected value, with running_check_results
                        (the newest result per device; migration 0219)
    monitoring_polls       - periodic device health poll snapshots (CPU/mem/interfaces/VPN/routes)
    monitoring_alerts      - threshold violations and anomaly alerts (with dedup/escalation)
                             ; host_id NULL with a subject (probe, path test, vendor feed entry) (migration 0191)
    monitoring_alert_notifications - each notice an alert's channels were sent (migration 0192)
    monitoring_alert_notes - operators' notes on an alert, oldest first (migration 0205)
    monitoring_alert_reopens - each time an alert cleared and came back inside the cooldown (migration 0228)
    session_lock_cooldowns - remote request pauses shared by successive lock holders (migration 0287)
    monitoring_incidents   - alerts of one event (a down root cause, one site in a time window) grouped
                             into one incident; monitoring_alerts.incident_id (migration 0206)
    incident_correlation_rules - which two alerts a user wants in one incident (migration 0246)
    notification_outbox    - notices waiting for their notification channel, claimed by row (migration 0197)
    alert_external_tickets - the ticket or incident a ticketing channel opened for an alert (migration 0208)
    event_saved_searches   - a user's named searches of Monitoring > Events (migration 0209)
    topology_saved_views   - a user's named views of the topology map (migration 0226)
    topology_monitoring_rules - rules that mark what an integration collects as not monitored (migrations 0240, 0241)
    monitoring_kind_rules    - kinds of inventory device that are not monitored (migration 0247)
    escalation_policies    - steps of channels and on-call rotations notified while an alert stays open (migration 0204)
    oncall_rotations       - members taking turns on call, named by an escalation policy step (migration 0204)
    alert_escalation_steps - each escalation policy step an alert reached: its timeline (migration 0204)
    site_wan_links         - each site's WAN links with their ISP and position, of every integration, compared to
                             find a regional ISP outage (migration 0257)
    host_vendor_status     - newest vendor-specific poll state per host, e.g. an APC UPS (migration 0114)
    route_snapshots        - route table captures for churn detection
    routing_state_captures - what a device's route table does not show (OSPF database, BGP paths, gateway
                             groups, port channels, spanning tree, firewall pair), parsed, per host and kind
                             (migration 0261)
    route_changes          - per-prefix route table changes between two reads, with route_watches (migration 0169)
    alert_rules            - user-defined threshold/anomaly alert rules
    alert_rule_holds       - since when a rule's condition has held on a host (migration 0202)
    topology_rule_holds    - progress of alert rules on collected entity values (migration 0288)
    alert_suppressions     - time-windowed alert suppression entries
    rest_pollers           - user-defined polls of a JSON endpoint whose values are custom metrics,
                             secret header encrypted (netcontrol/rest_pollers.py; migration 0214)
    critical_interfaces    - interfaces an operator flagged as critical, by host and name (migration 0152)
    port_last_links        - the last neighbors and port-channel of each port (migration 0244)
    path_tests             - scheduled traceroutes from the Plexus server, with path_test_runs (migration 0154)
    saved_paths            - path traces kept under a name and run on a schedule, with saved_path_runs (migration 0220)
    single_point_runs      - runs of the single point of failure check, with their list (migration 0268)
    single_point_states    - what that check last decided for each device, link and circuit, its open
                             alert and who accepted it as known (migration 0269)
    design_check_history   - each stretch of time a design check's subject held one result
    design_check_suggestions - the suggested design checks someone accepted or rejected (migration 0285)
    change_design_checks   - what the design checks covering a deployment's or an upgrade device's hosts
                             said before and after the change (migration 0286)
    design_checks          - checks that compare several devices, with design_check_results (the newest
                             result per subject) and design_check_exceptions (a failure accepted
                             until a date; migration 0273)
    mac_watches            - the watched MAC addresses and where each was last seen, with mac_new_rules (where
                             an address never seen before raises an alert), mac_known_addresses (every address
                             ever seen, per switch or Meraki network and VLAN) and switch_port_use (when each
                             switch port was last in use; migration 0221)
    qos_snapshots          - the newest QoS class statistics read of each host (migration 0161)
    wireless_aps           - access points of wireless controller hosts and Meraki organizations, with
                             wireless_controllers, wireless_ap_samples, wireless_ap_transitions (migration 0162)
    dhcp_pools             - DHCP pool size, use and alert level per pool, with dhcp_pool_samples (migration 0163)
    ipam_subnet_alerts     - the fill alert level of each IPAM subnet and VRF in alert (migration 0178)
    ipam_reach_rules       - whether a range is routed or local, for every site or one site (migration 0182)
    geo_ap_placements      - Wi-Fi access points on floor plans (AP planner): position, planned and observed
                             radios; floors gain a size, georeferenced corners and a vendor_ref (migration 0183);
                             needs_review (migration 0184); vendor_name, vendor_name_kept: the name in
                             Meraki and the one a person kept theirs over (migration 0186)
    geo_floor_plans        - the plans (drawings) of a floor, each with its own image and device pins
                             (geo_placements.plan_id); the first is the main plan, mirrored by
                             geo_floors.image_filename (migration 0190)
    geo_ap_sources         - the Meraki networks imported into a site by the AP planner, their Sync and
                             auto-sync settings and last outcome (migration 0184)
    geo_ap_alerts          - the open "access points need a location" alert of a site (AP planner;
                             migration 0184)
    synthetic_probes       - scheduled HTTP/TCP/DNS/ICMP checks, with synthetic_probe_results and
                             synthetic_probe_daily (migration 0155)
    tls_certificates       - certificate inventory: the certificate on each checked port of an inventory host
                             and manual entries, with tls_certificate_changes, tls_cert_scan_overrides and
                             tls_cert_scan_state (migration 0164)
    services               - named sets of hosts, interfaces and probes, with service_members and
                             service_status_history (migration 0155)
    host_dependencies      - manual "depends on" parents of a host, and group_dependencies of every host
                             of a group, for the host down root cause (migration 0159)
    remote_pollers         - remote polling agents (token hash, last check-in), with group_poller_assignments
                             and host_poller_assignments (migration 0166)
    monitoring_mode_changes - bulk monitoring mode changes that can be undone, with
                             monitoring_mode_change_hosts (migration 0249)
    alert_bulk_changes     - bulk acknowledges and resolves of alerts that can be undone, with
                             alert_bulk_change_items (migration 0250)
    report_artifacts       - persisted report outputs (CSV/SVG/etc) by run
    meraki_alerts          - Meraki alerts from the assurance poll and the webhook receiver
    vendor_alerts          - alerts of vendor alert feeds (the Cato events feed), with vendor_alert_feeds (migration 0132)
    mcp_tokens             - bearer tokens for the read-only AI access endpoint (/mcp)
    tags                   - admin-managed tags (name unique ignoring case, palette color)
    tag_assignments        - tags on hosts, groups and IPAM prefixes by (object_type, object_key)
    custom_fields          - admin-defined extra fields (key, type, choices, applicable object types)
    custom_field_values    - canonical text value per field and object
    git_sources            - Git repositories templates, playbooks and config contexts sync from (migration 0093)
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import hashlib
import ipaddress
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

try:
    import asyncpg
except Exception:  # pragma: no cover - asyncpg is a hard runtime dependency
    asyncpg = None

from netcontrol.telemetry import configure_logging

_LOGGER = configure_logging("plexus.db")

# PostgreSQL is the only backend. APP_DB_ENGINE is still honoured as a guard:
# a stale ``APP_DB_ENGINE=sqlite`` from an old install fails loudly at startup
# instead of silently pointing at an empty database.
APP_DATABASE_URL = os.getenv("APP_DATABASE_URL", "").strip()


def ensure_supported_db_engine() -> None:
    """Refuse to start when ``APP_DB_ENGINE`` names anything but PostgreSQL.

    Read at call time so tests can toggle the variable.
    """
    engine = os.getenv("APP_DB_ENGINE", "").strip().lower()
    if not engine or engine == "postgres":
        return
    raise RuntimeError(
        f"APP_DB_ENGINE={engine!r} is not supported: Plexus runs on PostgreSQL only "
        "(set APP_DB_ENGINE=postgres and APP_DATABASE_URL). See docs/database-backends.md; "
        "legacy SQLite installs can move their data with tools/migrate_sqlite_to_postgres.py."
    )


_INSERT_ID_TABLES = {
    "users",
    "access_groups",
    "inventory_groups",
    "hosts",
    "host_ip_aliases",
    "playbooks",
    "templates",
    "credentials",
    "jobs",
    "audit_events",
    "topology_links",
    "interface_stats",
    "topology_changes",
    "stp_port_states",
    "stp_topology_events",
    "stp_root_policies",
    "config_baselines",
    "config_snapshots",
    "config_drift_events",
    "config_drift_event_history",
    "config_backup_policies",
    "config_backups",
    "compliance_profiles",
    "compliance_profile_assignments",
    "compliance_scan_results",
    "risk_analyses",
    "deployments",
    "deployment_checkpoints",
    "deployment_snapshots",
    "monitoring_polls",
    "monitoring_alerts",
    "monitoring_incidents",
    "route_snapshots",
    "alert_rules",
    "alert_suppressions",
    "sla_targets",
    "sla_metrics",
    "availability_transitions",
    "custom_oid_profiles",
    "snmp_mibs",
    "report_definitions",
    "report_runs",
    "report_artifacts",
    "graph_templates",
    "graph_template_items",
    "host_templates",
    "host_template_graph_links",
    "host_graphs",
    "graph_trees",
    "graph_tree_nodes",
    "data_source_profiles",
    "snmp_data_sources",
    "cdef_definitions",
    "mac_address_table",
    "arp_table",
    "mac_tracking_history",
    "flow_records",
    "flow_summaries",
    "flow_exporters",
    "metric_baselines",
    "baseline_alert_rules",
    "upgrade_images",
    "upgrade_campaigns",
    "upgrade_devices",
    "upgrade_events",
    "billing_circuits",
    "billing_periods",
    "cloud_accounts",
    "cloud_resources",
    "cloud_connections",
    "cloud_hybrid_links",
    "cloud_policy_rules",
    "federation_peers",
    "federation_snapshots",
    "lab_environments",
    "lab_devices",
    "lab_runs",
    "lab_runtime_events",
    "lab_topologies",
    "lab_topology_links",
    "lab_drift_runs",
    "mac_move_events",
    "mac_move_event_history",
    "interface_error_events",
    "maintenance_windows",
    "audit_runs",
    "audit_findings",
    "audit_rule_overrides",
    "audit_schedules",
    # Backfill: single-row INSERTs whose callers read lastrowid. Without these
    # the Postgres path returned lastrowid=None (create_dashboard/panel crashed
    # on dict(None); IPAM/DHCP/geo/metrics writes silently lost their ids).
    "dashboards",
    "dashboard_panels",
    "secret_variables",
    "metric_samples",
    "metric_rollups",
    "vendor_oid_registry",
    "upgrade_operations",
    "ipam_sources",
    "ipam_prefixes",
    "ipam_allocations",
    "ipam_reservations",
    "ipam_pending_allocations",
    "ipam_ip_history",
    "ipam_reconciliation_runs",
    "dhcp_servers",
    "geo_sites",
    "geo_floors",
    "meraki_orgs",
    "meraki_topology_snapshots",
    "meraki_compliance_assignments",
    "meraki_compliance_results",
    "software_alerts",
    "ipam_subnet_utilization",
    "ipam_reconciliation_diffs",
    "interface_ts",
    "trap_syslog_events",
    "interface_inventory",
    "vlan_definitions",
    "flow_app_definitions",
    "flow_alert_rules",
    "monitoring_kind_rules",
}

# ── SQL safety helpers ────────────────────────────────────────────────────────

# Only allow simple column identifiers in dynamic SQL (letters, digits, underscore).
_SAFE_COLUMN_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _minute_bucket_expr(column: str, bucket_minutes: int) -> str:
    """SQL expression truncating a timestamp column to N-minute buckets and
    emitting a ``YYYY-MM-DDTHH:MM:00`` string.

    Postgres has no strftime/printf (which the dialect translator does not
    rewrite), so this emits native to_char / extract SQL directly.
    ``bucket_minutes`` must be a validated int (callers clamp 1..60) — it is
    interpolated, not parameterized, so it must never be user-controlled text.
    """
    if not _SAFE_COLUMN_RE.match(column):
        raise ValueError(f"unsafe column identifier: {column!r}")
    b = int(bucket_minutes)
    return (
        f"to_char({column}::timestamp, 'YYYY-MM-DD\"T\"HH24:') || "
        f"lpad((floor(extract(minute from {column}::timestamp)::int / {b})::int * {b})::text, 2, '0') || "
        f"':00'"
    )


def _minutes_between_expr(later: str, earlier: str) -> str:
    """SQL expression for minutes elapsed (``later`` - ``earlier``).

    Postgres has no ``julianday()`` (and the dialect translator does not
    rewrite it), so this emits ``EXTRACT(EPOCH ...)/60`` directly. Both
    operands may be arbitrary timestamp subexpressions (they are
    parenthesized), never user text.
    """
    return f"(EXTRACT(EPOCH FROM (({later})::timestamp - ({earlier})::timestamp)) / 60.0)"


_NOW_MINUS_UNITS = frozenset({"secs", "mins", "hours", "days"})


def _now_minus_expr(unit: str) -> str:
    """SQL for the instant ``NOW()`` minus a count of ``unit`` (``secs``,
    ``mins``, ``hours`` or ``days``), as a ``timestamptz``; takes one
    parameter, the count (an int, bound, never interpolated).

    For ``TIMESTAMPTZ`` columns: ``datetime('now', '-' || ? || ' hours')``
    translates to TEXT, and PostgreSQL has no ``timestamptz >= text``.
    The expression is stable, so a range or retention filter on an indexed
    column still uses the index."""
    if unit not in _NOW_MINUS_UNITS:
        raise ValueError(f"unsupported interval unit: {unit!r}")
    return f"(NOW() - make_interval({unit} => CAST(? AS INTEGER)))"


_TIME_COMPARE_OPS = frozenset({"<", "<=", ">", ">="})


def _time_compare(column: str, op: str, moment: datetime) -> tuple[str, tuple[str, str]]:
    """SQL for ``column <op> moment`` compared as times, not as text, and
    its two parameters.

    ``column`` (a trusted name) is TEXT holding any time PostgreSQL reads
    (the ``NOW()`` default's ``2026-01-02 03:04:05.6+00``, ISO 8601 with a
    ``T``; no offset means UTC, the session zone) or TIMESTAMPTZ. Compared
    as text, two forms of one day sort wrong (``2026-01-02 ...`` before
    ``2026-01-02T...``). ``moment`` without a zone is UTC. A whole-day text
    bound a day or two wide of ``moment`` comes first, so an index on the
    column still narrows the rows before the exact check (dates sort alike
    on their digits in every form and collation)."""
    if op not in _TIME_COMPARE_OPS:
        raise ValueError(f"unsupported time comparison: {op!r}")
    utc = moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)
    if op.startswith(">"):
        bound_op, bound = ">=", utc.date() - timedelta(days=1)
    else:
        bound_op, bound = "<", utc.date() + timedelta(days=2)
    return (
        f"({column} {bound_op} ? AND {column}::timestamptz {op} ?::timestamptz)",
        (bound.isoformat(), utc.isoformat()),
    )


def _safe_dynamic_update(
    table: str, field_exprs: list[str], values: list, where_clause: str, where_val
) -> tuple[str, tuple]:
    """Build a parameterized UPDATE statement from validated field expressions.

    Each field_expr must be of the form 'column_name = ?' and column_name
    must match a safe identifier pattern.  Raises ValueError if any field
    name contains suspicious characters (defence against SQL injection if
    a future caller passes user-controlled field names).
    """
    for expr in field_exprs:
        col = expr.split("=", 1)[0].strip()
        if not _SAFE_COLUMN_RE.match(col):
            raise ValueError(f"Unsafe column name in dynamic UPDATE: {col!r}")
    all_values = list(values) + [where_val]
    return f"UPDATE {table} SET {', '.join(field_exprs)} WHERE {where_clause}", tuple(all_values)


# ── Schema ───────────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT    NOT NULL UNIQUE,
    password_hash TEXT  NOT NULL,
    salt        TEXT    NOT NULL,
    display_name TEXT   DEFAULT '',
    role        TEXT    NOT NULL DEFAULT 'user',
    must_change_password INTEGER NOT NULL DEFAULT 0,
    session_never_expires INTEGER NOT NULL DEFAULT 0,
    session_epoch INTEGER NOT NULL DEFAULT 0,
    -- 1 = switched off by an admin: no sign-in, sessions and MCP tokens refused; migration 0137.
    disabled    INTEGER NOT NULL DEFAULT 0,
    -- Which external provider manages this account ('ldap'/'radius', '' = local).
    -- Provider-managed accounts get role/display_name re-synced on every login.
    auth_provider TEXT NOT NULL DEFAULT '',
    -- OIDC subject (sub) bound on the first SSO login ('' = none); migration 0088.
    external_id TEXT NOT NULL DEFAULT '',
    -- Last sign-in, or an admin re-enabling the account (UTC text, '' =
    -- none yet); the idle rule for external accounts counts from it; migration 0149.
    last_active_at TEXT NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS access_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    description TEXT    DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS access_group_features (
    group_id    INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
    feature_key TEXT    NOT NULL,
    PRIMARY KEY (group_id, feature_key)
);

CREATE TABLE IF NOT EXISTS user_group_memberships (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, group_id)
);

CREATE TABLE IF NOT EXISTS auth_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- parent_id: NULL for a top-level group. Its foreign key, its index and the
-- unique index on (COALESCE(parent_id, 0), name) (names unique among
-- siblings) come from migration 0072, which runs on fresh databases too:
-- SCHEMA runs before migrations, when an older database lacks the column.
CREATE TABLE IF NOT EXISTS inventory_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    description TEXT    DEFAULT '',
    environment TEXT    DEFAULT NULL,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    discovery_credential_id INTEGER DEFAULT NULL,
    parent_id   INTEGER DEFAULT NULL,
    -- 0156: the poll interval of the group's hosts; NULL uses the global one.
    poll_interval_seconds INTEGER DEFAULT NULL,
    -- 0167: how the group's hosts are monitored (netcontrol.monitoring_mode).
    monitoring_mode TEXT NOT NULL DEFAULT 'full'
);

CREATE TABLE IF NOT EXISTS hosts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    hostname    TEXT    NOT NULL,
    ip_address  TEXT    NOT NULL,
    device_type TEXT    NOT NULL DEFAULT 'cisco_ios',
    status      TEXT    NOT NULL DEFAULT 'unknown',
    last_seen   TEXT,
    model       TEXT    DEFAULT '',
    software_version TEXT DEFAULT '',
    device_category TEXT NOT NULL DEFAULT '',
    serial_number TEXT NOT NULL DEFAULT '',
    vrf_name    TEXT    NOT NULL DEFAULT '',
    vlan_id     TEXT    NOT NULL DEFAULT '',
    fdm_api_enabled   INTEGER NOT NULL DEFAULT 0,
    fdm_credential_id INTEGER,
    fdm_port          INTEGER NOT NULL DEFAULT 443,
    fdm_verify_tls    INTEGER NOT NULL DEFAULT 1,
    aws_instance_id   TEXT    NOT NULL DEFAULT '',
    snmp_profile_id   TEXT    NOT NULL DEFAULT '',
    -- 0156: the host's own poll interval; NULL uses its group's (else the global one).
    poll_interval_seconds INTEGER DEFAULT NULL,
    -- 0167: the host's own monitoring mode (NULL: its group's) and the
    -- topology source device it was imported from ('' / NULL: none).
    monitoring_mode TEXT DEFAULT NULL,
    source_provider TEXT NOT NULL DEFAULT '',
    source_org_ref INTEGER DEFAULT NULL,
    source_device_id TEXT NOT NULL DEFAULT '',
    -- 0262: the make and kind read from the device over SNMP, why, and the
    -- device type suggestion that waits for a person (JSON; '' none).
    type_recognition TEXT NOT NULL DEFAULT '',
    UNIQUE(group_id, ip_address)
);

-- Secondary interface IPs a device owns (learned from its SNMP ipAddrTable).
-- Lets discovery recognise that a probed IP belongs to a device already in
-- inventory instead of creating a duplicate host per interface IP, and lets
-- topology resolve secondary IPs to the owning host. See migration 0053.
CREATE TABLE IF NOT EXISTS host_ip_aliases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id     INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    ip_address  TEXT    NOT NULL,
    UNIQUE(host_id, ip_address)
);
CREATE INDEX IF NOT EXISTS idx_host_ip_aliases_ip ON host_ip_aliases(ip_address);

CREATE TABLE IF NOT EXISTS playbooks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    filename    TEXT    NOT NULL,
    type        TEXT    NOT NULL DEFAULT 'python',
    description TEXT    DEFAULT '',
    tags        TEXT    DEFAULT '[]',
    content     TEXT    DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS templates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    device_type TEXT    NOT NULL DEFAULT '',
    content     TEXT    NOT NULL DEFAULT '',
    description TEXT    DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(name, device_type)
);

CREATE TABLE IF NOT EXISTS credentials (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    username    TEXT    NOT NULL,
    password    TEXT    NOT NULL,
    secret      TEXT    NOT NULL DEFAULT '',
    owner_id    INTEGER REFERENCES users(id),
    is_service  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS secret_variables (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    enc_value   TEXT    NOT NULL,
    description TEXT    DEFAULT '',
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    playbook_id     INTEGER NOT NULL REFERENCES playbooks(id),
    inventory_group_id INTEGER REFERENCES inventory_groups(id),
    credential_id   INTEGER REFERENCES credentials(id),
    template_id     INTEGER REFERENCES templates(id),
    dry_run         INTEGER NOT NULL DEFAULT 1,
    status          TEXT    NOT NULL DEFAULT 'pending',
    priority        INTEGER NOT NULL DEFAULT 2,
    depends_on      TEXT    NOT NULL DEFAULT '[]',
    queued_at       TEXT,
    started_at      TEXT,
    finished_at     TEXT,
    cancelled_at    TEXT,
    cancelled_by    TEXT    DEFAULT '',
    host_ids        TEXT    DEFAULT NULL,
    ad_hoc_ips      TEXT    DEFAULT NULL,
    hosts_ok        INTEGER DEFAULT 0,
    hosts_failed    INTEGER DEFAULT 0,
    hosts_skipped   INTEGER DEFAULT 0,
    launched_by     TEXT    DEFAULT 'admin',
    -- The saved job it was launched from (NULL: none, or deleted); migration 0261.
    saved_job_id    INTEGER REFERENCES saved_jobs(id) ON DELETE SET NULL,
    fix_proposal_id BIGINT,
    -- The workflow run and the step of it this job was made for (NULL: none);
    -- migration 0271.
    workflow_run_id INTEGER REFERENCES workflow_runs(id) ON DELETE SET NULL,
    workflow_step   TEXT,
    -- Why a failed job ended: '' (it ran and failed), not_started (refused
    -- before it started) or interrupted (a server restart); migration 0271.
    end_reason      TEXT    NOT NULL DEFAULT '',
    outputs_json    TEXT
);

CREATE TABLE IF NOT EXISTS job_events (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    timestamp   TEXT    NOT NULL DEFAULT (datetime('now')),
    level       TEXT    NOT NULL DEFAULT 'info',
    host        TEXT    DEFAULT '',
    message     TEXT    NOT NULL DEFAULT ''
);

-- Saved jobs: a job launch kept under a name (netcontrol/routes/saved_jobs.py,
-- routes/db/saved_jobs.py; migration 0261). The name columns keep what a
-- deleted task, instruction set or group was called. No credential: each
-- user's own choice is in saved_job_credentials.
CREATE TABLE IF NOT EXISTS saved_jobs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL,
    description         TEXT    NOT NULL DEFAULT '',
    owner_id            INTEGER REFERENCES users(id) ON DELETE SET NULL,
    owner_name          TEXT    NOT NULL DEFAULT '',
    -- private, groups (saved_job_access_groups) or everyone
    visibility          TEXT    NOT NULL DEFAULT 'private',
    playbook_id         INTEGER REFERENCES playbooks(id) ON DELETE SET NULL,
    playbook_name       TEXT    NOT NULL DEFAULT '',
    playbook_filename   TEXT    NOT NULL DEFAULT '',
    inventory_group_id  INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
    -- Its foreign key (ON DELETE SET NULL) comes from migration 0261:
    -- dynamic_groups is created by migration 0097, after this schema.
    dynamic_group_id    INTEGER,
    -- The name of the inventory or dynamic group ('' for hosts or addresses).
    target_name         TEXT    NOT NULL DEFAULT '',
    host_ids            TEXT    DEFAULT NULL,
    ad_hoc_ips          TEXT    DEFAULT NULL,
    template_id         INTEGER REFERENCES templates(id) ON DELETE SET NULL,
    template_name       TEXT    NOT NULL DEFAULT '',
    parameters          TEXT    NOT NULL DEFAULT '{}',
    priority            INTEGER NOT NULL DEFAULT 2,
    commit_mode         INTEGER NOT NULL DEFAULT 0,
    prompt_json         TEXT    NOT NULL DEFAULT '{}',
    version             INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_by          TEXT    NOT NULL DEFAULT '',
    last_launched_at    TEXT
);
-- One name per owner. A saved job without an owner (its owner was deleted,
-- or the API token made it) is left out, so deleting a user never fails here.
CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_jobs_owner_name
    ON saved_jobs (owner_id, LOWER(name)) WHERE owner_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS saved_job_access_groups (
    saved_job_id INTEGER NOT NULL REFERENCES saved_jobs(id) ON DELETE CASCADE,
    group_id     INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
    PRIMARY KEY (saved_job_id, group_id)
);

CREATE TABLE IF NOT EXISTS saved_job_credentials (
    saved_job_id  INTEGER NOT NULL REFERENCES saved_jobs(id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (saved_job_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_saved_job_credentials_credential ON saved_job_credentials (credential_id);

CREATE TABLE IF NOT EXISTS fix_rules (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id            INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    inventory_group_id  INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    saved_job_id        INTEGER REFERENCES saved_jobs(id) ON DELETE SET NULL,
    saved_job_version   INTEGER NOT NULL,
    playbook_id         INTEGER REFERENCES playbooks(id) ON DELETE SET NULL,
    credential_id       INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
    definition_json     TEXT NOT NULL,
    revision            INTEGER NOT NULL DEFAULT 1,
    enabled             INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_fix_rules_job ON fix_rules (saved_job_id);

CREATE TABLE IF NOT EXISTS fix_failure_streaks (
    rule_id INTEGER PRIMARY KEY REFERENCES fix_rules(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    failures INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fix_events (
    id BIGINT PRIMARY KEY AUTOINCREMENT,
    source_key TEXT NOT NULL UNIQUE,
    host_id INTEGER NOT NULL,
    alert_id BIGINT,
    generation BIGINT,
    run_id INTEGER,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    evidence_json TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT '',
    proposal_id BIGINT
);

CREATE TABLE IF NOT EXISTS fix_proposals (
    id BIGINT PRIMARY KEY AUTOINCREMENT,
    event_id BIGINT NOT NULL UNIQUE,
    host_id INTEGER NOT NULL,
    alert_id BIGINT,
    generation BIGINT,
    rule_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    job_id INTEGER,
    decided_by_id INTEGER,
    decided_by TEXT,
    decided_at TIMESTAMPTZ,
    warning_ack TEXT,
    started_at TIMESTAMPTZ,
    runner_token TEXT,
    heartbeat_at TIMESTAMPTZ,
    stop_requested INTEGER NOT NULL DEFAULT 0,
    check_attempts INTEGER NOT NULL DEFAULT 0,
    check_due TIMESTAMPTZ,
    check_poll_id BIGINT,
    check_read_at TIMESTAMPTZ,
    check_fault INTEGER,
    check_result TEXT,
    check_counter TEXT,
    rule_disabled INTEGER NOT NULL DEFAULT 0,
    actor TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS fix_limits (
    id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    generation BIGINT NOT NULL DEFAULT 1,
    overflow BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fix_transitions (
    id BIGINT PRIMARY KEY AUTOINCREMENT,
    proposal_id BIGINT NOT NULL,
    revision INTEGER NOT NULL,
    job_id INTEGER,
    actor TEXT NOT NULL,
    previous_state TEXT,
    state TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- Job schedules: a saved job run once or on a calendar, as the person who
-- made the schedule (netcontrol/routes/job_schedules.py,
-- routes/db/job_schedules.py; migration 0265). rule_json names local
-- wall-clock minutes in time_zone (netcontrol/job_schedule_calendar.py).
CREATE TABLE IF NOT EXISTS job_schedules (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL,
    -- The permanent run-as user. The name is kept for display only.
    creator_id        INTEGER REFERENCES users(id) ON DELETE SET NULL,
    creator_name      TEXT    NOT NULL DEFAULT '',
    saved_job_id      INTEGER REFERENCES saved_jobs(id) ON DELETE SET NULL,
    saved_job_name    TEXT    NOT NULL DEFAULT '',
    -- What the creator reviewed: the saved job's version, its task and the
    -- digest of its instruction text (NULL: no instruction set).
    saved_job_version INTEGER NOT NULL DEFAULT 0,
    playbook_id       INTEGER,
    template_sha256   TEXT,
    -- The creator's own credential, by id. Never a password.
    credential_id     INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
    time_zone         TEXT    NOT NULL,
    rule_json         TEXT    NOT NULL DEFAULT '{}',
    -- enabled, paused or archived; reason is a fixed code, '' for none
    state             TEXT    NOT NULL DEFAULT 'enabled',
    reason            TEXT    NOT NULL DEFAULT '',
    revision          INTEGER NOT NULL DEFAULT 1,
    -- UTC, ISO 8601. next_due_utc is NULL unless enabled.
    next_due_utc      TEXT,
    last_consumed_utc TEXT,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_by        TEXT    NOT NULL DEFAULT '',
    -- The run (job_schedule_runs.id) whose job has not ended yet: no other
    -- start is made while it is set. last_release_utc: when the last such
    -- job ended (migration 0266).
    active_run_id     INTEGER,
    last_release_utc  TEXT,
    -- The notification channels (a JSON list of ids) that hear when a run
    -- fails, ends partly done or cannot start; notify_on_success: also
    -- when it succeeds (netcontrol/job_schedule_notices.py; migration 0267).
    notify_channel_ids TEXT   NOT NULL DEFAULT '[]',
    notify_on_success INTEGER NOT NULL DEFAULT 0,
    -- What it starts: 'saved_job' or 'workflow' (migration 0281). For a
    -- workflow: its id (workflows.id, kept without a reference: a deleted
    -- workflow is one the id no longer finds), its name, the version the
    -- creator reviewed and whether a step of it committed then.
    target_kind       TEXT    NOT NULL DEFAULT 'saved_job',
    workflow_id       INTEGER,
    workflow_name     TEXT    NOT NULL DEFAULT '',
    workflow_version  INTEGER NOT NULL DEFAULT 0,
    workflow_commits  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_job_schedules_due
    ON job_schedules (next_due_utc, id) WHERE state = 'enabled';
CREATE INDEX IF NOT EXISTS idx_job_schedules_creator ON job_schedules (creator_id);
CREATE INDEX IF NOT EXISTS idx_job_schedules_saved_job ON job_schedules (saved_job_id);

-- What a schedule decided for each start that came due, one row per
-- (schedule, start) for good: a job (outcome started), or why there is
-- none (missed, skipped, refused; reason is a fixed code). Written by
-- routes/db/job_schedules.py in the transaction that moves the schedule on
-- (netcontrol/job_schedule_dispatch.py; migration 0266).
CREATE TABLE IF NOT EXISTS job_schedule_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id     INTEGER NOT NULL REFERENCES job_schedules(id) ON DELETE CASCADE,
    -- The start, UTC ISO 8601, and the wall-clock minute it is in the schedule's zone.
    due_utc         TEXT    NOT NULL,
    local_time      TEXT    NOT NULL DEFAULT '',
    utc_offset      TEXT    NOT NULL DEFAULT '',
    -- The schedule's revision when it was decided.
    revision        INTEGER NOT NULL DEFAULT 0,
    decided_at      TEXT    NOT NULL,
    -- Earlier starts that passed unseen and were given up with this one.
    missed_from_utc TEXT,
    missed_to_utc   TEXT,
    -- A job must start before this instant.
    deadline_utc    TEXT,
    outcome         TEXT    NOT NULL,
    reason          TEXT    NOT NULL DEFAULT '',
    -- NULL: no job was made, or retention removed it (job_status is kept).
    job_id          INTEGER UNIQUE REFERENCES jobs(id) ON DELETE SET NULL,
    job_status      TEXT    NOT NULL DEFAULT '',
    -- When the job ended and the schedule was free again.
    closed_at       TEXT,
    -- When the run's notice was settled: stored in notification_outbox for
    -- the chosen channels, or owed to none (migration 0267, which also
    -- makes the index on the runs not settled yet: SCHEMA runs before
    -- migrations, when an older database lacks the column).
    notified_at     TEXT,
    -- The workflow run a workflow's schedule started (workflow_runs.id, kept
    -- without a reference; job_status then holds how the run ended).
    -- Migration 0281.
    workflow_run_id INTEGER,
    UNIQUE (schedule_id, due_utc)
);
CREATE INDEX IF NOT EXISTS idx_job_schedule_runs_open
    ON job_schedule_runs (deadline_utc) WHERE closed_at IS NULL;

-- Workflows: saved jobs run as steps, with links that say what follows a
-- success, a failure or either (netcontrol/routes/workflows.py,
-- routes/db/workflows.py, netcontrol/workflow_graph.py; migration 0270).
CREATE TABLE IF NOT EXISTS workflows (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    name               TEXT    NOT NULL,
    description        TEXT    NOT NULL DEFAULT '',
    owner_id           INTEGER REFERENCES users(id) ON DELETE SET NULL,
    owner_name         TEXT    NOT NULL DEFAULT '',
    -- private, groups (workflow_access_groups) or everyone
    visibility         TEXT    NOT NULL DEFAULT 'private',
    -- {"format": 1, "steps": [...], "links": [...]}
    graph_json         TEXT    NOT NULL DEFAULT '{}',
    -- The inputs asked for at a start: a task input schema without secrets.
    inputs_schema_json TEXT    NOT NULL DEFAULT '[]',
    exclusive          INTEGER NOT NULL DEFAULT 1,
    max_run_minutes    INTEGER NOT NULL DEFAULT 1440,
    notify_channel_ids TEXT    NOT NULL DEFAULT '[]',
    -- Goes up by one with every saved change.
    version            INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_by         TEXT    NOT NULL DEFAULT '',
    last_started_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflows_owner_name
    ON workflows (owner_id, LOWER(name)) WHERE owner_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS workflow_access_groups (
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
    PRIMARY KEY (workflow_id, group_id)
);

-- A run of a workflow. It keeps its own copy of the steps and links and the
-- version it started from, so a later edit or delete of the workflow changes
-- no run that exists (workflow_id becomes NULL, workflow_name stays).
CREATE TABLE IF NOT EXISTS workflow_runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id      INTEGER REFERENCES workflows(id) ON DELETE SET NULL,
    workflow_name    TEXT    NOT NULL DEFAULT '',
    workflow_version INTEGER NOT NULL DEFAULT 0,
    exclusive        INTEGER NOT NULL DEFAULT 1,
    graph_json       TEXT    NOT NULL DEFAULT '{}',
    inputs_json      TEXT    NOT NULL DEFAULT '{}',
    started_by_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    started_by       TEXT    NOT NULL DEFAULT '',
    -- running, held, cancelling (not ended); success, failed, cancelled
    state            TEXT    NOT NULL DEFAULT 'running',
    reason           TEXT    NOT NULL DEFAULT '',
    state_rev        INTEGER NOT NULL DEFAULT 0,
    host_ids         TEXT    DEFAULT NULL,
    started_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    deadline_utc     TEXT,
    advanced_at      TEXT,
    finished_at      TEXT,
    cancelled_by     TEXT    NOT NULL DEFAULT '',
    notified_at      TEXT,
    -- How it was started: '' by hand, 'schedule' or 'chat' (migration 0281).
    started_via      TEXT    NOT NULL DEFAULT ''
);
-- One run at a time of a workflow that asks for it.
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_runs_exclusive
    ON workflow_runs (workflow_id)
    WHERE exclusive = 1 AND state IN ('running', 'held', 'cancelling');
CREATE INDEX IF NOT EXISTS idx_workflow_runs_open
    ON workflow_runs (advanced_at) WHERE state IN ('running', 'held', 'cancelling');
CREATE INDEX IF NOT EXISTS idx_workflow_runs_workflow ON workflow_runs (workflow_id);

-- One row per step of a run, made with the run (routes/db/workflows.py,
-- netcontrol/workflow_engine.py; migration 0271). spec_json is the run's own
-- copy of what the step launches; host_ids the hosts it resolved to at the
-- start. job_id is unique: a step's job is stored in the transaction that
-- creates the job, so a step never has two.
CREATE TABLE IF NOT EXISTS workflow_run_steps (
    run_id        INTEGER NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    step_key      TEXT    NOT NULL,
    kind          TEXT    NOT NULL DEFAULT 'job',
    -- waiting, awaiting_approval, queued (its job exists and has not ended),
    -- blocked, interrupted; success, failed, skipped, cancelled
    state         TEXT    NOT NULL DEFAULT 'waiting',
    reason        TEXT    NOT NULL DEFAULT '',
    attempt       INTEGER NOT NULL DEFAULT 1,
    spec_json     TEXT    NOT NULL DEFAULT '{}',
    host_ids      TEXT    DEFAULT NULL,
    credential_id INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
    job_id        INTEGER UNIQUE REFERENCES jobs(id) ON DELETE SET NULL,
    job_status    TEXT    NOT NULL DEFAULT '',
    hosts_ok      INTEGER NOT NULL DEFAULT 0,
    hosts_failed  INTEGER NOT NULL DEFAULT 0,
    hosts_skipped INTEGER NOT NULL DEFAULT 0,
    outputs_json  TEXT    NOT NULL DEFAULT '{}',
    deadline_utc  TEXT,
    decided_by_id INTEGER,
    decided_by    TEXT    NOT NULL DEFAULT '',
    decided_at    TEXT,
    comment       TEXT    NOT NULL DEFAULT '',
    started_at    TEXT,
    finished_at   TEXT,
    -- When the notice that an approval step waits was settled (migration 0272).
    notified_at   TEXT,
    PRIMARY KEY (run_id, step_key)
);

CREATE TABLE IF NOT EXISTS command_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
    sets_json       TEXT    NOT NULL DEFAULT '[]',
    commands_json   TEXT    NOT NULL DEFAULT '[]',
    status          TEXT    NOT NULL DEFAULT 'running',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    finished_at     TEXT,
    -- The alert the run collected evidence for (NULL: a run of the command
    -- runner); the run goes with it. Migration 0217 adds its index.
    alert_id        BIGINT  REFERENCES monitoring_alerts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS command_run_hosts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES command_runs(id) ON DELETE CASCADE,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    hostname        TEXT    NOT NULL DEFAULT '',
    ip_address      TEXT    NOT NULL DEFAULT '',
    device_type     TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'queued',
    error           TEXT    NOT NULL DEFAULT '',
    started_at      TEXT,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_command_run_hosts_run ON command_run_hosts (run_id);
CREATE INDEX IF NOT EXISTS idx_command_run_hosts_host ON command_run_hosts (host_id);

CREATE TABLE IF NOT EXISTS command_run_outputs (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    run_host_id     INTEGER NOT NULL REFERENCES command_run_hosts(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL DEFAULT 0,
    command         TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'ok',
    output          TEXT    NOT NULL DEFAULT '',
    error           TEXT    NOT NULL DEFAULT '',
    truncated       INTEGER NOT NULL DEFAULT 0,
    digest          TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_command_run_outputs_host ON command_run_outputs (run_host_id, position);

-- Diagnosis runbooks: ordered read-only steps (routes/db/diagnosis.py).
CREATE TABLE IF NOT EXISTS diagnosis_runbooks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL,
    description       TEXT    NOT NULL DEFAULT '',
    device_types_json TEXT    NOT NULL DEFAULT '[]',
    findings_json     TEXT    NOT NULL DEFAULT '{}',
    default_finding   TEXT    NOT NULL DEFAULT 'inconclusive',
    on_alerts_json    TEXT    NOT NULL DEFAULT '[]',
    built_in          INTEGER NOT NULL DEFAULT 0,
    version           INTEGER NOT NULL DEFAULT 1,
    created_by        TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS diagnosis_runbook_steps (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    runbook_id      INTEGER NOT NULL REFERENCES diagnosis_runbooks(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL,
    kind            TEXT    NOT NULL,
    label           TEXT    NOT NULL,
    params_json     TEXT    NOT NULL DEFAULT '{}',
    on_pass         TEXT    NOT NULL DEFAULT 'next',
    on_fail         TEXT    NOT NULL DEFAULT 'next',
    on_not_read     TEXT    NOT NULL DEFAULT 'next',
    UNIQUE (runbook_id, position)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    timestamp       TEXT    NOT NULL DEFAULT (datetime('now')),
    category        TEXT    NOT NULL,
    action          TEXT    NOT NULL,
    "user"          TEXT    NOT NULL DEFAULT '',
    detail          TEXT    DEFAULT '',
    correlation_id  TEXT    DEFAULT ''
);

CREATE TABLE IF NOT EXISTS topology_links (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source_host_id      INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    source_ip           TEXT    NOT NULL,
    source_interface    TEXT    NOT NULL DEFAULT '',
    target_host_id      INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    target_ip           TEXT    DEFAULT '',
    target_device_name  TEXT    NOT NULL DEFAULT '',
    target_interface    TEXT    NOT NULL DEFAULT '',
    protocol            TEXT    NOT NULL DEFAULT 'cdp',
    target_platform     TEXT    DEFAULT '',
    -- The neighbor's CDP / LLDP capabilities as printed ("Host Phone", "B,R"):
    -- an end device (a phone, a station) is kept off the map by default.
    target_capabilities TEXT    NOT NULL DEFAULT '',
    discovered_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source_host_id, source_interface, target_device_name, target_interface)
);

CREATE TABLE IF NOT EXISTS interface_stats (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index            INTEGER NOT NULL,
    if_name             TEXT    NOT NULL DEFAULT '',
    if_speed_mbps       INTEGER DEFAULT 0,
    -- Counter64 columns: real switches push tens of billions of bytes, which
    -- overflow signed int32 (~2.1B). BIGINT in postgres / INTEGER affinity
    -- in sqlite (which is variable-width) keeps both engines happy.
    in_octets           BIGINT  DEFAULT 0,
    out_octets          BIGINT  DEFAULT 0,
    prev_in_octets      BIGINT  DEFAULT 0,
    prev_out_octets     BIGINT  DEFAULT 0,
    polled_at           TEXT    NOT NULL DEFAULT (datetime('now')),
    prev_polled_at      TEXT    DEFAULT NULL,
    -- Who read the counters (metrics_engine.POLL_COUNTER_SOURCE or a
    -- topology source): a rate is only taken between two reads of one.
    counter_source      TEXT    NOT NULL DEFAULT '',
    UNIQUE(host_id, if_index)
);

-- Per-interface polling choices (migration 0210, netcontrol/interface_choices.py):
-- monitored 1 / 0 overrides the skip rules of the monitoring settings
-- (NULL: the rules decide); a bandwidth in or out replaces the interface's
-- speed for utilization. Keyed by name: an ifIndex can be renumbered.
CREATE TABLE IF NOT EXISTS interface_settings (
    host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_name             TEXT    NOT NULL,
    monitored           INTEGER DEFAULT NULL,
    in_bandwidth_mbps   REAL    DEFAULT NULL,
    out_bandwidth_mbps  REAL    DEFAULT NULL,
    updated_by          TEXT    NOT NULL DEFAULT '',
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (host_id, if_name)
);

-- The interfaces a host's last poll left out (not monitored), one row per
-- host, written when the list changes (migration 0210): the device page
-- lists them so they can be turned back on.
CREATE TABLE IF NOT EXISTS host_skipped_interfaces (
    host_id             INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    interfaces          TEXT    NOT NULL DEFAULT '[]',
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- What the discovery crawl (netcontrol/discovery_crawl.py) found: devices
-- outside the inventory seen as CDP / LLDP neighbors, listed for review
-- (status new, added, dismissed) before they are added (migration 0213).
CREATE TABLE IF NOT EXISTS discovery_crawl_finds (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_address          TEXT    NOT NULL UNIQUE,
    hostname            TEXT    NOT NULL DEFAULT '',
    platform            TEXT    NOT NULL DEFAULT '',
    protocol            TEXT    NOT NULL DEFAULT '',
    seen_from_host_id   INTEGER DEFAULT NULL,
    seen_from_name      TEXT    NOT NULL DEFAULT '',
    seen_from_ip        TEXT    NOT NULL DEFAULT '',
    local_interface     TEXT    NOT NULL DEFAULT '',
    remote_interface    TEXT    NOT NULL DEFAULT '',
    hops                INTEGER NOT NULL DEFAULT 1,
    snmp_answered       INTEGER NOT NULL DEFAULT 0,
    status              TEXT    NOT NULL DEFAULT 'new',
    added_host_id       INTEGER DEFAULT NULL,
    first_seen          TEXT    NOT NULL DEFAULT (datetime('now')),
    last_seen           TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS topology_changes (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    change_type         TEXT    NOT NULL,
    source_host_id      INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    source_hostname     TEXT    DEFAULT '',
    source_interface    TEXT    DEFAULT '',
    target_device_name  TEXT    DEFAULT '',
    target_interface    TEXT    DEFAULT '',
    target_ip           TEXT    DEFAULT '',
    protocol            TEXT    DEFAULT '',
    detected_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    acknowledged        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS stp_port_states (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id                    INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    vlan_id                    INTEGER NOT NULL DEFAULT 1,
    bridge_port                INTEGER NOT NULL DEFAULT 0,
    if_index                   INTEGER NOT NULL DEFAULT 0,
    interface_name             TEXT    NOT NULL DEFAULT '',
    port_state                 TEXT    NOT NULL DEFAULT '',
    port_role                  TEXT    NOT NULL DEFAULT '',
    designated_bridge_id       TEXT    NOT NULL DEFAULT '',
    root_bridge_id             TEXT    NOT NULL DEFAULT '',
    root_port                  INTEGER NOT NULL DEFAULT 0,
    topology_change_count      INTEGER NOT NULL DEFAULT 0,
    time_since_topology_change INTEGER NOT NULL DEFAULT 0,
    is_root_bridge             INTEGER NOT NULL DEFAULT 0,
    collected_at               TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, vlan_id, bridge_port)
);

CREATE INDEX IF NOT EXISTS idx_stp_port_states_host_vlan
ON stp_port_states(host_id, vlan_id, collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_stp_port_states_state
ON stp_port_states(vlan_id, port_state);

CREATE TABLE IF NOT EXISTS stp_topology_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    vlan_id         INTEGER NOT NULL DEFAULT 1,
    event_type      TEXT    NOT NULL DEFAULT '',
    severity        TEXT    NOT NULL DEFAULT 'warning',
    interface_name  TEXT    NOT NULL DEFAULT '',
    details         TEXT    NOT NULL DEFAULT '',
    old_value       TEXT    NOT NULL DEFAULT '',
    new_value       TEXT    NOT NULL DEFAULT '',
    acknowledged    INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_stp_events_ack_created
ON stp_topology_events(acknowledged, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_stp_events_host_created
ON stp_topology_events(host_id, created_at DESC);

CREATE TABLE IF NOT EXISTS stp_root_policies (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id                 INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    vlan_id                  INTEGER NOT NULL DEFAULT 1,
    expected_root_bridge_id  TEXT    NOT NULL DEFAULT '',
    expected_root_hostname   TEXT    NOT NULL DEFAULT '',
    enabled                  INTEGER NOT NULL DEFAULT 1,
    created_at               TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at               TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(group_id, vlan_id)
);

CREATE INDEX IF NOT EXISTS idx_stp_root_policies_group_vlan
ON stp_root_policies(group_id, vlan_id);
CREATE INDEX IF NOT EXISTS idx_stp_root_policies_enabled
ON stp_root_policies(enabled, group_id, vlan_id);

CREATE TABLE IF NOT EXISTS topology_node_positions (
    node_id             TEXT    PRIMARY KEY,
    x                   REAL    NOT NULL DEFAULT 0,
    y                   REAL    NOT NULL DEFAULT 0,
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- A user's named map views (migration 0226): state is the JSON of the map's
-- group, layout and overlays. The node layout stays shared (above).
CREATE TABLE IF NOT EXISTS topology_saved_views (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    state           TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, name)
);

CREATE TABLE IF NOT EXISTS topology_monitoring_rules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    provider      TEXT    NOT NULL DEFAULT '',
    org_ref       INTEGER,
    entity_type   TEXT    NOT NULL DEFAULT '',
    raw_status    TEXT    NOT NULL DEFAULT '',
    site          TEXT    NOT NULL DEFAULT '',
    name_contains TEXT    NOT NULL DEFAULT '',
    down_days     INTEGER,
    enabled       INTEGER NOT NULL DEFAULT 1,
    reason        TEXT    NOT NULL DEFAULT '',
    created_by    TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL DEFAULT '',
    updated_at    TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS monitoring_kind_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device_type     TEXT    NOT NULL DEFAULT '',
    device_category TEXT    NOT NULL DEFAULT '',
    model           TEXT    NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS config_baselines (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id     INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL DEFAULT '',
    config_text TEXT    NOT NULL DEFAULT '',
    source      TEXT    NOT NULL DEFAULT 'manual',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    created_by  TEXT    NOT NULL DEFAULT '',
    UNIQUE(host_id)
);

CREATE TABLE IF NOT EXISTS config_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    config_text     TEXT    NOT NULL DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    capture_method  TEXT    NOT NULL DEFAULT 'manual'
);

CREATE TABLE IF NOT EXISTS config_drift_events (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id            INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    snapshot_id        INTEGER NOT NULL REFERENCES config_snapshots(id) ON DELETE CASCADE,
    baseline_id        INTEGER REFERENCES config_baselines(id) ON DELETE SET NULL,
    status             TEXT    NOT NULL DEFAULT 'open',
    diff_text          TEXT    NOT NULL DEFAULT '',
    diff_lines_added   INTEGER NOT NULL DEFAULT 0,
    diff_lines_removed INTEGER NOT NULL DEFAULT 0,
    detected_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    resolved_at        TEXT,
    resolved_by        TEXT    DEFAULT ''
);

CREATE TABLE IF NOT EXISTS config_drift_event_history (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    event_id         INTEGER NOT NULL REFERENCES config_drift_events(id) ON DELETE CASCADE,
    host_id          INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    action           TEXT    NOT NULL DEFAULT '',
    from_status      TEXT    NOT NULL DEFAULT '',
    to_status        TEXT    NOT NULL DEFAULT '',
    actor            TEXT    NOT NULL DEFAULT '',
    details          TEXT    NOT NULL DEFAULT '',
    created_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- config_snapshots is queried by host_id ordered by capture time (drift
-- capture, snapshot history) and grows unbounded - without this index each
-- bulk-scan host lookup full-scans an ever-larger table.
CREATE INDEX IF NOT EXISTS idx_config_snapshots_host_captured
ON config_snapshots(host_id, captured_at DESC);

-- config_drift_events is filtered by host_id and by status (open drift
-- dashboards, per-host drift). No index previously existed at all.
CREATE INDEX IF NOT EXISTS idx_config_drift_events_host_status
ON config_drift_events(host_id, status, detected_at DESC);

CREATE INDEX IF NOT EXISTS idx_config_drift_events_status
ON config_drift_events(status, detected_at DESC);

CREATE INDEX IF NOT EXISTS idx_config_drift_event_history_event_created
ON config_drift_event_history(event_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_config_drift_event_history_host_created
ON config_drift_event_history(host_id, created_at DESC);

-- 0291 adds the source foreign key after the meraki_orgs migration.
CREATE TABLE IF NOT EXISTS aci_config_versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    org_ref         INTEGER NOT NULL,
    captured_at     TEXT NOT NULL,
    checked_at      TEXT NOT NULL,
    object_count    INTEGER NOT NULL,
    config_json     TEXT NOT NULL,
    observed_json   TEXT NOT NULL,
    audit_json      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_backup_policies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    group_id        INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    -- NULL: the policy backs up API-read devices only (OPNsense)
    credential_id   INTEGER REFERENCES credentials(id) ON DELETE CASCADE,
    enabled         INTEGER NOT NULL DEFAULT 1,
    interval_seconds INTEGER NOT NULL DEFAULT 86400,
    retention_days  INTEGER NOT NULL DEFAULT 30,
    last_run_at     TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    created_by      TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS config_backups (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_id       INTEGER REFERENCES config_backup_policies(id) ON DELETE SET NULL,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    config_text     TEXT    NOT NULL DEFAULT '',
    config_text_full TEXT   NOT NULL DEFAULT '',
    capture_method  TEXT    NOT NULL DEFAULT 'scheduled',
    status          TEXT    NOT NULL DEFAULT 'success',
    error_message   TEXT    DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    checked_at      TEXT,
    -- OPNsense config.xml (migration 0133): config_text holds it masked,
    -- these the raw file encrypted and a keyed digest of it ('' otherwise).
    config_text_enc TEXT    NOT NULL DEFAULT '',
    config_text_digest TEXT NOT NULL DEFAULT ''
);
-- Newest backup per host (ORDER BY id DESC LIMIT 1) and the retention
-- delete's "a newer success exists" probe.
CREATE INDEX IF NOT EXISTS idx_config_backups_host_id ON config_backups(host_id, id);

CREATE TABLE IF NOT EXISTS compliance_profiles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    description TEXT    DEFAULT '',
    rules       TEXT    NOT NULL DEFAULT '[]',
    severity    TEXT    NOT NULL DEFAULT 'medium',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    created_by  TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS compliance_profile_assignments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id  INTEGER NOT NULL REFERENCES compliance_profiles(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
    enabled     INTEGER NOT NULL DEFAULT 1,
    interval_seconds INTEGER NOT NULL DEFAULT 86400,
    last_scan_at TEXT,
    assigned_at TEXT    NOT NULL DEFAULT (datetime('now')),
    assigned_by TEXT    NOT NULL DEFAULT '',
    UNIQUE(profile_id, group_id)
);

CREATE TABLE IF NOT EXISTS compliance_scan_results (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    assignment_id   INTEGER REFERENCES compliance_profile_assignments(id) ON DELETE SET NULL,
    profile_id      INTEGER NOT NULL REFERENCES compliance_profiles(id) ON DELETE CASCADE,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    status          TEXT    NOT NULL DEFAULT 'compliant',
    total_rules     INTEGER NOT NULL DEFAULT 0,
    passed_rules    INTEGER NOT NULL DEFAULT 0,
    failed_rules    INTEGER NOT NULL DEFAULT 0,
    findings        TEXT    NOT NULL DEFAULT '[]',
    config_snippet  TEXT    NOT NULL DEFAULT '',
    scanned_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS risk_analyses (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    change_type         TEXT    NOT NULL DEFAULT 'template',
    host_id             INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    group_id            INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
    risk_level          TEXT    NOT NULL DEFAULT 'low',
    risk_score          REAL    NOT NULL DEFAULT 0.0,
    proposed_commands   TEXT    NOT NULL DEFAULT '',
    proposed_diff       TEXT    NOT NULL DEFAULT '',
    current_config      TEXT    NOT NULL DEFAULT '',
    simulated_config    TEXT    NOT NULL DEFAULT '',
    analysis            TEXT    NOT NULL DEFAULT '{}',
    compliance_impact   TEXT    NOT NULL DEFAULT '[]',
    affected_areas      TEXT    NOT NULL DEFAULT '[]',
    approved            INTEGER NOT NULL DEFAULT 0,
    approved_by         TEXT    DEFAULT '',
    approved_at         TEXT,
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS deployments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    DEFAULT '',
    group_id        INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    credential_id   INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
    change_type     TEXT    NOT NULL DEFAULT 'template',
    proposed_commands TEXT  NOT NULL DEFAULT '',
    template_id     INTEGER REFERENCES templates(id) ON DELETE SET NULL,
    risk_analysis_id INTEGER REFERENCES risk_analyses(id) ON DELETE SET NULL,
    status          TEXT    NOT NULL DEFAULT 'planning',
    rollback_status TEXT    DEFAULT '',
    host_ids        TEXT    NOT NULL DEFAULT '[]',
    requires_approval     INTEGER NOT NULL DEFAULT 0,
    approval_status       TEXT    NOT NULL DEFAULT 'not_required',
    approval_requested_at TEXT,
    approved_by           TEXT    DEFAULT '',
    approved_at           TEXT,
    approval_comment      TEXT    DEFAULT '',
    state_checks    TEXT    NOT NULL DEFAULT '',
    design_checks   TEXT    NOT NULL DEFAULT '',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    started_at      TEXT,
    finished_at     TEXT
);

CREATE TABLE IF NOT EXISTS state_captures (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
    deployment_id   INTEGER REFERENCES deployments(id) ON DELETE CASCADE,
    upgrade_device_id INTEGER REFERENCES upgrade_devices(id) ON DELETE CASCADE,
    phase           TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'running',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_state_captures_deployment ON state_captures (deployment_id);

CREATE TABLE IF NOT EXISTS state_capture_hosts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    capture_id      INTEGER NOT NULL REFERENCES state_captures(id) ON DELETE CASCADE,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    hostname        TEXT    NOT NULL DEFAULT '',
    ip_address      TEXT    NOT NULL DEFAULT '',
    device_type     TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'queued',
    error           TEXT    NOT NULL DEFAULT '',
    summary_json    TEXT    NOT NULL DEFAULT '{}',
    state_json      TEXT    NOT NULL DEFAULT '{}',
    config_backup_id INTEGER REFERENCES config_backups(id) ON DELETE SET NULL,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_state_capture_hosts_capture ON state_capture_hosts (capture_id);
CREATE INDEX IF NOT EXISTS idx_state_capture_hosts_host ON state_capture_hosts (host_id);

CREATE TABLE IF NOT EXISTS running_checks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    read            TEXT    NOT NULL,
    params_json     TEXT    NOT NULL DEFAULT '{}',
    operator        TEXT    NOT NULL DEFAULT '>=',
    expected        DOUBLE PRECISION NOT NULL DEFAULT 1,
    severity        TEXT    NOT NULL DEFAULT 'warning',
    -- 0: not on a schedule, only on the alerts named.
    interval_seconds INTEGER NOT NULL DEFAULT 900,
    on_alerts_json  TEXT    NOT NULL DEFAULT '[]',
    -- Counts the changes of what is checked: a run that started before one
    -- stores nothing.
    revision        INTEGER NOT NULL DEFAULT 1,
    last_run_at     TIMESTAMPTZ,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);

-- The newest result of each check on each device.
CREATE TABLE IF NOT EXISTS running_check_results (
    check_id        INTEGER NOT NULL REFERENCES running_checks(id) ON DELETE CASCADE,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    status          TEXT    NOT NULL,
    value           DOUBLE PRECISION,
    detail          TEXT    NOT NULL DEFAULT '',
    run_on          TEXT    NOT NULL DEFAULT 'schedule',
    checked_at      TIMESTAMPTZ NOT NULL,
    status_since    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (check_id, host_id)
);
CREATE INDEX IF NOT EXISTS idx_running_check_results_host ON running_check_results (host_id);

CREATE TABLE IF NOT EXISTS maintenance_windows (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    start_at        TEXT    NOT NULL,
    end_at          TEXT    NOT NULL,
    recurrence      TEXT    NOT NULL DEFAULT 'none',
    weekday_mask    INTEGER NOT NULL DEFAULT 0,
    policy          TEXT    NOT NULL DEFAULT 'block_outside_window',
    enabled         INTEGER NOT NULL DEFAULT 1,
    silence_alerts  INTEGER NOT NULL DEFAULT 0,
    exclude_from_sla INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS maintenance_window_scopes (
    window_id   INTEGER NOT NULL REFERENCES maintenance_windows(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    PRIMARY KEY (window_id, group_id)
);

CREATE TABLE IF NOT EXISTS deployment_checkpoints (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id   INTEGER NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
    phase           TEXT    NOT NULL DEFAULT 'pre',
    check_name      TEXT    NOT NULL,
    check_type      TEXT    NOT NULL DEFAULT 'config_capture',
    status          TEXT    NOT NULL DEFAULT 'pending',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    result          TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    executed_at     TEXT
);

CREATE TABLE IF NOT EXISTS deployment_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id   INTEGER NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    phase           TEXT    NOT NULL DEFAULT 'pre',
    config_text     TEXT    NOT NULL DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS monitoring_polls (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    cpu_percent     REAL    DEFAULT NULL,
    memory_percent  REAL    DEFAULT NULL,
    memory_used_mb  REAL    DEFAULT NULL,
    memory_total_mb REAL    DEFAULT NULL,
    uptime_seconds  INTEGER DEFAULT NULL,
    if_up_count     INTEGER DEFAULT 0,
    if_down_count   INTEGER DEFAULT 0,
    if_admin_down   INTEGER DEFAULT 0,
    -- The three detail blobs are NULL on a poll in the middle of a run of
    -- polls with the same details_digest (migration 0143); the first and
    -- the last poll of each run, so the newest poll, keep them.
    if_details      TEXT    DEFAULT '[]',
    vpn_tunnels_up  INTEGER DEFAULT 0,
    vpn_tunnels_down INTEGER DEFAULT 0,
    vpn_details     TEXT    DEFAULT '[]',
    route_count     INTEGER DEFAULT 0,
    route_snapshot  TEXT    DEFAULT '',
    poll_status     TEXT    NOT NULL DEFAULT 'ok',
    poll_error      TEXT    DEFAULT '',
    response_time_ms REAL   DEFAULT NULL,
    packet_loss_pct  REAL   DEFAULT NULL,
    icmp_alive       INTEGER DEFAULT NULL,
    icmp_rtt_ms      REAL    DEFAULT NULL,
    details_digest   TEXT    DEFAULT NULL,
    polled_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- One incident for one event (migration 0206, netcontrol/incidents.py): the
-- alerts of a down root cause and of the hosts behind it, or of one site in
-- a time window. ``group_key``: ``site:<id>`` or ``root:<host id>``.
CREATE TABLE IF NOT EXISTS monitoring_incidents (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    group_key       TEXT    NOT NULL,
    -- site: grouped by site and time window; root_cause: a down host and
    -- the alerts behind it (with no site); rule: a correlation rule.
    cause           TEXT    NOT NULL DEFAULT 'site',
    -- geo_sites(id); no foreign key: that table is made further down.
    site_id         INTEGER DEFAULT NULL,
    root_host_id    INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    title           TEXT    NOT NULL DEFAULT '',
    -- The worst severity of its alerts.
    severity        TEXT    NOT NULL DEFAULT 'warning',
    -- How many alerts it has had (resolved ones included).
    alert_count     INTEGER NOT NULL DEFAULT 0,
    -- open while any of its alerts is not resolved, then resolved.
    state           TEXT    NOT NULL DEFAULT 'open',
    opened_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    last_alert_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    resolved_at     TEXT,
    -- The incident_correlation_rules row that named it (NULL: none; migration
    -- 0246). No foreign key: the title outlives a deleted rule.
    correlation_rule_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_monitoring_incidents_open_key
    ON monitoring_incidents (group_key) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS idx_monitoring_incidents_state
    ON monitoring_incidents (state, id);

-- Which two alerts a user wants in one incident (migration 0246,
-- netcontrol/correlation_rules.py).
CREATE TABLE IF NOT EXISTS incident_correlation_rules (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    -- The title of the incident.
    title          TEXT    NOT NULL,
    -- An alert's metric, its type or the name of its alert rule.
    alert_a        TEXT    NOT NULL,
    alert_b        TEXT    NOT NULL,
    -- same_device, linked_devices or same_site.
    relation       TEXT    NOT NULL,
    window_minutes INTEGER NOT NULL DEFAULT 5,
    enabled        INTEGER NOT NULL DEFAULT 1,
    created_by     TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS monitoring_alerts (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    -- NULL: an alert whose subject is not an inventory host (migration 0191).
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    poll_id         BIGINT REFERENCES monitoring_polls(id) ON DELETE SET NULL,
    rule_id         INTEGER REFERENCES alert_rules(id) ON DELETE SET NULL,
    alert_type      TEXT    NOT NULL DEFAULT 'threshold',
    metric          TEXT    NOT NULL DEFAULT '',
    message         TEXT    NOT NULL DEFAULT '',
    severity        TEXT    NOT NULL DEFAULT 'warning',
    original_severity TEXT  NOT NULL DEFAULT '',
    value           REAL    DEFAULT NULL,
    threshold       REAL    DEFAULT NULL,
    dedup_key       TEXT    NOT NULL DEFAULT '',
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    fix_generation  BIGINT NOT NULL DEFAULT 1,
    fix_occurrence_start BIGINT NOT NULL DEFAULT 1,
    fix_condition_json TEXT,
    last_seen_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    acknowledged    INTEGER NOT NULL DEFAULT 0,
    acknowledged_by TEXT    DEFAULT '',
    acknowledged_at TEXT,
    escalated       INTEGER NOT NULL DEFAULT 0,
    escalation_count INTEGER NOT NULL DEFAULT 0,
    escalated_at    TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    -- When the source saw the condition gone (NULL: not yet); migration 0150.
    cleared_at      TEXT,
    -- 1: the source resolves the alert when the condition clears, and an
    -- acknowledgement holds it until then (the poll's alerts).
    auto_clear      INTEGER NOT NULL DEFAULT 0,
    -- What the alert is about when that is not (only) an inventory host:
    -- probe, path_test, vendor_alert; its id there and its name (migration
    -- 0191, which also adds the host-or-subject check and the subject index).
    subject_kind    TEXT    NOT NULL DEFAULT '',
    subject_ref     TEXT    NOT NULL DEFAULT '',
    subject_name    TEXT    NOT NULL DEFAULT '',
    -- The alert's lifecycle state (migration 0205): open, acknowledged or
    -- resolved. ``acknowledged`` stays the "not open" flag every open-alert
    -- query and index reads: 0 exactly when the state is open.
    state           TEXT    NOT NULL DEFAULT 'open',
    -- The user who owns the alert ('' for none).
    owner           TEXT    NOT NULL DEFAULT '',
    -- When an acknowledgement runs out and the alert opens again (NULL: never).
    ack_expires_at  TEXT,
    -- When and by whom (an operator or ``auto-resolved...``) it was resolved.
    resolved_at     TEXT,
    resolved_by     TEXT    NOT NULL DEFAULT '',
    -- The incident it is grouped into (NULL: none; migration 0206, which
    -- also makes its index).
    incident_id     BIGINT  REFERENCES monitoring_incidents(id) ON DELETE SET NULL,
    -- Set when an undo opens the alert again: escalation notices due before
    -- it are not sent (migration 0250).
    notices_quiet_before TEXT,
    -- On a flapping alert a person resolved: the ``resolved_at`` the next
    -- flapping or reachability check has followed up (migration 0253).
    resolve_followed_up TEXT,
    -- The likely cause of the outage as JSON (cause, confidence, evidence);
    -- NULL: none (migration 0256).
    outage_cause    TEXT
);
-- Open alerts only: dedup and resolve look up unacknowledged rows, which
-- stay few while acknowledged ones accumulate until retention. Unique: one
-- open alert per key (an installed database gets it from migration 0195).
CREATE UNIQUE INDEX IF NOT EXISTS idx_monitoring_alerts_open_dedup
    ON monitoring_alerts (dedup_key) WHERE acknowledged = 0;
CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_open_host_metric
    ON monitoring_alerts (host_id, metric) WHERE acknowledged = 0;
-- The newest closed alert of a key (hold and cooldown). The index of a
-- host's acknowledged alerts whose condition has not cleared
-- (idx_monitoring_alerts_held_host) is made by migration 0150 only: it uses
-- columns that migration adds, and this schema runs before the migrations,
-- so an existing table does not have them yet.
CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_closed_dedup
    ON monitoring_alerts (dedup_key, id) WHERE acknowledged = 1;

-- 0250: what each bulk acknowledge or resolve of alerts replaced, so it can
-- be undone (routes/db/alert_changes.py). An item goes when it is undone.
CREATE TABLE IF NOT EXISTS alert_bulk_changes (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    action          TEXT    NOT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    newest_alert_id BIGINT  NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS alert_bulk_change_items (
    change_id            BIGINT  NOT NULL REFERENCES alert_bulk_changes(id) ON DELETE CASCADE,
    alert_id             BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    rule_id              INTEGER,
    prev_state           TEXT    NOT NULL DEFAULT 'open',
    prev_acknowledged    INTEGER NOT NULL DEFAULT 0,
    prev_acknowledged_by TEXT,
    prev_acknowledged_at TEXT,
    prev_ack_expires_at  TEXT,
    prev_resolved_at     TEXT,
    prev_resolved_by     TEXT,
    prev_cleared_at      TEXT,
    new_state            TEXT,
    new_acknowledged_by  TEXT,
    new_acknowledged_at  TEXT,
    new_ack_expires_at   TEXT,
    new_resolved_at      TEXT,
    new_resolved_by      TEXT,
    closed_since         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (change_id, alert_id)
);

CREATE INDEX IF NOT EXISTS idx_alert_bulk_change_items_alert ON alert_bulk_change_items (alert_id);

-- Operators' notes on an alert (migration 0205). Removed with its alert.
CREATE TABLE IF NOT EXISTS monitoring_alert_notes (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    author          TEXT    NOT NULL DEFAULT '',
    body            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_monitoring_alert_notes_alert
    ON monitoring_alert_notes (alert_id, id);

-- Each time an alert cleared and came back inside the cooldown, so it was
-- reopened as the same row: when it cleared and when it came back. The chart
-- marks read the spells from here (migration 0228). Removed with its alert.
CREATE TABLE IF NOT EXISTS monitoring_alert_reopens (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    cleared_at      TEXT    NOT NULL,
    reopened_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_monitoring_alert_reopens_alert
    ON monitoring_alert_reopens (alert_id, id);

-- Each notice an alert's notification channels were sent (raised or
-- resolved), delivered or given up on: the alert page's timeline
-- (migration 0192). Removed with its alert.
CREATE TABLE IF NOT EXISTS monitoring_alert_notifications (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    channel_id      TEXT    NOT NULL DEFAULT '',
    channel_name    TEXT    NOT NULL DEFAULT '',
    channel_type    TEXT    NOT NULL DEFAULT '',
    event           TEXT    NOT NULL DEFAULT 'raised',
    ok              INTEGER NOT NULL DEFAULT 1,
    attempts        INTEGER NOT NULL DEFAULT 1,
    error           TEXT    NOT NULL DEFAULT '',
    sent_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_monitoring_alert_notifications_alert
    ON monitoring_alert_notifications (alert_id, id);

-- Notices waiting for their notification channel (migration 0197,
-- netcontrol/routes/notification_channels.py): stored so a restart or a
-- channel edit loses none. A sender claims rows (claimed_by/claimed_until,
-- a lease), highest severity_rank first; a sent or given-up row is deleted.
CREATE TABLE IF NOT EXISTS notification_outbox (
    id               BIGINT PRIMARY KEY AUTOINCREMENT,
    channel_id       TEXT        NOT NULL,
    severity_rank    INTEGER     NOT NULL DEFAULT 1,
    payload          TEXT        NOT NULL DEFAULT '{}',
    attempts         INTEGER     NOT NULL DEFAULT 0,
    last_error       TEXT        NOT NULL DEFAULT '',
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    claimed_by       TEXT        NOT NULL DEFAULT '',
    claimed_until    TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_notification_outbox_channel
    ON notification_outbox (channel_id, severity_rank DESC, id);

-- The ticket or incident a ticketing notification channel (ServiceNow, Jira)
-- opened for an alert (migration 0208, netcontrol/alert_tickets.py): its
-- notices update and close it, and the inbound route finds the alert by it.
-- status: open, or closed once Plexus or the ticketing system closed it.
CREATE TABLE IF NOT EXISTS alert_external_tickets (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    channel_id      TEXT    NOT NULL,
    provider        TEXT    NOT NULL,
    external_id     TEXT    NOT NULL DEFAULT '',
    external_key    TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'open',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_external_tickets_alert_channel
    ON alert_external_tickets (alert_id, channel_id);
CREATE INDEX IF NOT EXISTS idx_alert_external_tickets_external
    ON alert_external_tickets (provider, external_id);

-- On-call rotations (migration 0204, netcontrol/escalation_policies.py):
-- members (JSON [{name, channel_id}]) take turns of shift_hours from
-- starts_at; an escalation policy step can name one.
CREATE TABLE IF NOT EXISTS oncall_rotations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    members         TEXT    NOT NULL DEFAULT '[]',
    shift_hours     INTEGER NOT NULL DEFAULT 168,
    starts_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Escalation policies (migration 0204): steps (JSON [{after_minutes,
-- channel_ids, rotation_id}]) notified while an alert stays open and
-- unacknowledged, the whole chain repeated repeat_count times
-- repeat_after_minutes after its last step. A rule names one
-- (alert_rules.escalation_policy_id); is_default covers every other alert.
CREATE TABLE IF NOT EXISTS escalation_policies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    steps           TEXT    NOT NULL DEFAULT '[]',
    repeat_after_minutes INTEGER NOT NULL DEFAULT 0,
    repeat_count    INTEGER NOT NULL DEFAULT 0,
    is_default      INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Each escalation policy step an alert reached (migration 0204): the
-- alert's timeline and where its policy goes on from. One row per alert,
-- repeat (cycle) and step. Removed with its alert.
CREATE TABLE IF NOT EXISTS alert_escalation_steps (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    alert_id        BIGINT  NOT NULL REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    policy_id       INTEGER,
    policy_name     TEXT    NOT NULL DEFAULT '',
    cycle           INTEGER NOT NULL DEFAULT 0,
    step            INTEGER NOT NULL DEFAULT 0,
    cycle_started_at TEXT   NOT NULL DEFAULT '',
    channel_ids     TEXT    NOT NULL DEFAULT '[]',
    rotation_name   TEXT    NOT NULL DEFAULT '',
    oncall_name     TEXT    NOT NULL DEFAULT '',
    note            TEXT    NOT NULL DEFAULT '',
    fired_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_escalation_steps_alert
    ON alert_escalation_steps (alert_id, cycle, step);

CREATE TABLE IF NOT EXISTS route_snapshots (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    route_count     INTEGER NOT NULL DEFAULT 0,
    routes_text     TEXT    NOT NULL DEFAULT '',
    routes_hash     TEXT    NOT NULL DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    -- 0280: the last read that found the table unchanged; NULL: none since
    -- it was stored.
    checked_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_route_snapshots_host_id ON route_snapshots(host_id, id);

-- Routing state captures (netcontrol/routing_state.py,
-- routes/db/routing_state.py): per host and kind, the parsed state a backup
-- path is worked out from. A row is written only when the state changed;
-- checked_at is the last read that found it unchanged.
CREATE TABLE IF NOT EXISTS routing_state_captures (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    kind            TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'ok',
    reason          TEXT    NOT NULL DEFAULT '',
    truncated       INTEGER NOT NULL DEFAULT 0,
    state_json      TEXT    NOT NULL DEFAULT '{}',
    state_hash      TEXT    NOT NULL DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    checked_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_routing_state_captures_host_kind
    ON routing_state_captures(host_id, kind, id);

-- 0169: route table monitoring (netcontrol/route_monitor.py,
-- routes/db/route_history.py): the per-prefix changes between two reads of
-- a host's table, and the prefixes an operator watches per host or group.
CREATE TABLE IF NOT EXISTS route_changes (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    changed_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    vrf                 TEXT    NOT NULL DEFAULT '',
    prefix              TEXT    NOT NULL,
    change              TEXT    NOT NULL,
    protocol_before     TEXT    NOT NULL DEFAULT '',
    protocol_after      TEXT    NOT NULL DEFAULT '',
    next_hops_before    TEXT    NOT NULL DEFAULT '',
    next_hops_after     TEXT    NOT NULL DEFAULT '',
    distance_before     INTEGER,
    distance_after      INTEGER,
    metric_before       BIGINT,
    metric_after        BIGINT
);
CREATE INDEX IF NOT EXISTS idx_route_changes_host_time ON route_changes (host_id, changed_at);
CREATE INDEX IF NOT EXISTS idx_route_changes_host_prefix ON route_changes (host_id, prefix);
CREATE INDEX IF NOT EXISTS idx_route_changes_changed_at ON route_changes (changed_at);

CREATE TABLE IF NOT EXISTS route_watches (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id            INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    host_id             INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    vrf                 TEXT    NOT NULL DEFAULT '',
    prefix              TEXT    NOT NULL,
    expected_next_hop   TEXT    NOT NULL DEFAULT '',
    note                TEXT    NOT NULL DEFAULT '',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    CHECK ((group_id IS NULL) <> (host_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_route_watches_host ON route_watches (host_id);
CREATE INDEX IF NOT EXISTS idx_route_watches_group ON route_watches (group_id);

CREATE TABLE IF NOT EXISTS alert_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    metric          TEXT    NOT NULL DEFAULT '',
    rule_type       TEXT    NOT NULL DEFAULT 'threshold',
    operator        TEXT    NOT NULL DEFAULT '>=',
    value           REAL    NOT NULL DEFAULT 0,
    severity        TEXT    NOT NULL DEFAULT 'warning',
    enabled         INTEGER NOT NULL DEFAULT 1,
    consecutive     INTEGER NOT NULL DEFAULT 1,
    cooldown_minutes INTEGER NOT NULL DEFAULT 15,
    escalate_after_minutes INTEGER NOT NULL DEFAULT 0,
    escalate_to     TEXT    NOT NULL DEFAULT 'critical',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    channel_ids     TEXT    NOT NULL DEFAULT '',
    -- 0152: which interfaces a rule on a per-interface metric evaluates
    -- (netcontrol/interface_rules.py); '' for a whole-host metric.
    interface_scope TEXT    NOT NULL DEFAULT '',
    interface_match TEXT    NOT NULL DEFAULT '',
    -- 0202: a second, critical level; the level an open alert resolves at
    -- (NULL: when the trigger is false); minutes the condition must hold
    -- (netcontrol/alert_rule_conditions.py).
    critical_value  REAL    DEFAULT NULL,
    reset_value     REAL    DEFAULT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    -- 0203: AND / OR groups of conditions on other metrics (JSON, '' for none);
    -- a scope by site, tag and device type on top of host and group (NULL /
    -- '': any); the weekdays (bit 0 = Monday, 0: every day), hours (HH:MM, ''
    -- all day) and time zone ('' UTC) the rule is watched
    -- (netcontrol/alert_rule_conditions.py).
    conditions      TEXT    NOT NULL DEFAULT '',
    site_id         INTEGER DEFAULT NULL,
    tag_id          INTEGER DEFAULT NULL,
    device_type     TEXT    NOT NULL DEFAULT '',
    schedule_days   INTEGER NOT NULL DEFAULT 0,
    schedule_start  TEXT    NOT NULL DEFAULT '',
    schedule_end    TEXT    NOT NULL DEFAULT '',
    schedule_time_zone TEXT NOT NULL DEFAULT '',
    -- 0204: the escalation policy its alerts follow (NULL: the default
    -- policy, if any; netcontrol/escalation_policies.py).
    escalation_policy_id INTEGER DEFAULT NULL,
    -- 0252: the utilization percent an if_days_to_threshold rule counts the
    -- days to (NULL for every other metric).
    capacity_threshold_pct REAL DEFAULT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0202: since when a rule's condition has held on a host, for its
-- duration_minutes (a row only while it holds).
CREATE TABLE IF NOT EXISTS alert_rule_holds (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    rule_id         INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    since           TEXT    NOT NULL,
    PRIMARY KEY (host_id, rule_id)
);

CREATE TABLE IF NOT EXISTS topology_rule_holds (
    provider        TEXT    NOT NULL,
    org_ref         INTEGER NOT NULL,
    entity_key      TEXT    NOT NULL,
    rule_id         INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    sampled_at      TEXT    NOT NULL,
    streak          INTEGER NOT NULL,
    since           TEXT,
    previous_value  DOUBLE PRECISION,
    previous_at     TEXT,
    PRIMARY KEY (provider, org_ref, entity_key, rule_id)
);

CREATE TABLE IF NOT EXISTS alert_suppressions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    metric          TEXT    NOT NULL DEFAULT '',
    reason          TEXT    NOT NULL DEFAULT '',
    starts_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    ends_at         TEXT    NOT NULL,
    recurrence      TEXT    NOT NULL DEFAULT 'none',
    weekday_mask    INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sla_targets (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id        INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    metric          TEXT    NOT NULL DEFAULT 'uptime',
    target_value    REAL    NOT NULL DEFAULT 99.9,
    warning_value   REAL    NOT NULL DEFAULT 99.0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sla_metrics (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    metric          TEXT    NOT NULL DEFAULT 'uptime',
    time_window     TEXT    NOT NULL DEFAULT 'hourly',
    value           REAL    NOT NULL DEFAULT 0,
    sample_count    INTEGER NOT NULL DEFAULT 0,
    period_start    TEXT    NOT NULL,
    period_end      TEXT    NOT NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS metric_samples (
    -- BIGINT key and native time (migration 0144): millions of rows a day
    -- on a large fleet; asyncpg reads and binds the time as PostgreSQL's
    -- text form (see _pool_connection_options).
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    metric_name     TEXT    NOT NULL,
    labels_json     TEXT    NOT NULL DEFAULT '{}',
    value           REAL    NOT NULL,
    sampled_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS metric_rollups (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    metric_name     TEXT    NOT NULL,
    labels_json     TEXT    NOT NULL DEFAULT '{}',
    time_window     TEXT    NOT NULL DEFAULT 'hourly',
    period_start    TEXT    NOT NULL,
    period_end      TEXT    NOT NULL,
    val_min         REAL    NOT NULL DEFAULT 0,
    val_avg         REAL    NOT NULL DEFAULT 0,
    val_max         REAL    NOT NULL DEFAULT 0,
    val_p95         REAL    NOT NULL DEFAULT 0,
    sample_count    INTEGER NOT NULL DEFAULT 0,
    -- Population standard deviation of the samples (migration 0194);
    -- NULL on rows rolled up before it. Baselines pool it per hour.
    val_stddev      REAL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS interface_ts (
    -- BIGINT key and native time, like metric_samples (migration 0144).
    -- Migration 0200 makes it partitioned by sampled_at, one partition per
    -- UTC day (routes/db/interface_history.py), keyed on (id, sampled_at).
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index        INTEGER NOT NULL,
    if_name         TEXT    NOT NULL DEFAULT '',
    if_speed_mbps   INTEGER DEFAULT 0,
    in_octets       BIGINT  DEFAULT 0,
    out_octets      BIGINT  DEFAULT 0,
    in_rate_bps     REAL    DEFAULT NULL,
    out_rate_bps    REAL    DEFAULT NULL,
    utilization_pct REAL    DEFAULT NULL,
    sampled_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);

-- 30-minute aggregates of interface_ts, read by the 7 d and 30 d interface
-- charts (routes/db/metrics.py, rollup_interface_ts). Each rate column has
-- the count of samples that had a value, so wider buckets can be averaged
-- from these rows exactly as from the raw samples.
CREATE TABLE IF NOT EXISTS interface_ts_rollups (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index        INTEGER NOT NULL,
    bucket_start    TIMESTAMPTZ NOT NULL,
    if_name         TEXT    NOT NULL DEFAULT '',
    if_speed_mbps   INTEGER DEFAULT 0,
    in_octets_max   BIGINT  DEFAULT 0,
    out_octets_max  BIGINT  DEFAULT 0,
    sample_count    INTEGER NOT NULL DEFAULT 0,
    in_rate_count   INTEGER NOT NULL DEFAULT 0,
    in_rate_avg     REAL    DEFAULT NULL,
    in_rate_max     REAL    DEFAULT NULL,
    out_rate_count  INTEGER NOT NULL DEFAULT 0,
    out_rate_avg    REAL    DEFAULT NULL,
    out_rate_max    REAL    DEFAULT NULL,
    utilization_count INTEGER NOT NULL DEFAULT 0,
    utilization_avg REAL    DEFAULT NULL,
    utilization_max REAL    DEFAULT NULL,
    PRIMARY KEY (host_id, if_index, bucket_start)
);

-- The span of bucket starts [covered_from, covered_to) whose rollups are
-- written for every host: one row, id 1.
CREATE TABLE IF NOT EXISTS interface_ts_rollup_coverage (
    id              INTEGER PRIMARY KEY,
    covered_from    TIMESTAMPTZ NOT NULL,
    covered_to      TIMESTAMPTZ NOT NULL
);

-- The hourly and daily tiers of interface history (migration 0200), rolled
-- up from interface_ts once a bucket closed: per rate the count of samples
-- that had it, the average, the maximum and the 95th percentile. Kept for
-- the interface_hourly_retention_days / interface_daily_retention_days
-- monitoring settings (routes/db/interface_history.py).
CREATE TABLE IF NOT EXISTS interface_ts_tiers (
    tier            TEXT    NOT NULL,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index        INTEGER NOT NULL,
    bucket_start    TIMESTAMPTZ NOT NULL,
    if_name         TEXT    NOT NULL DEFAULT '',
    if_speed_mbps   INTEGER DEFAULT 0,
    sample_count    INTEGER NOT NULL DEFAULT 0,
    in_rate_count   INTEGER NOT NULL DEFAULT 0,
    in_rate_avg     REAL    DEFAULT NULL,
    in_rate_max     REAL    DEFAULT NULL,
    in_rate_p95     REAL    DEFAULT NULL,
    out_rate_count  INTEGER NOT NULL DEFAULT 0,
    out_rate_avg    REAL    DEFAULT NULL,
    out_rate_max    REAL    DEFAULT NULL,
    out_rate_p95    REAL    DEFAULT NULL,
    utilization_count INTEGER NOT NULL DEFAULT 0,
    utilization_avg REAL    DEFAULT NULL,
    utilization_max REAL    DEFAULT NULL,
    utilization_p95 REAL    DEFAULT NULL,
    PRIMARY KEY (tier, host_id, if_index, bucket_start)
);

-- Per tier, the end of the buckets written to interface_ts_tiers (only
-- moves forward).
CREATE TABLE IF NOT EXISTS interface_ts_tier_coverage (
    tier            TEXT    PRIMARY KEY,
    covered_to      TIMESTAMPTZ NOT NULL
);

-- 0151: the polled health checks' per-host memory (BGP peers seen up,
-- neighbors and HA units seen healthy, rows pending the two-poll rule, HA
-- roles), so it survives a restart (netcontrol/health_memory.py).
CREATE TABLE IF NOT EXISTS health_memory (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    scope           TEXT    NOT NULL,
    item_key        TEXT    NOT NULL,
    value           TEXT    NOT NULL DEFAULT 'null',
    seen_at         TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (host_id, scope, item_key)
);

-- 0154: path tests, a scheduled traceroute from the Plexus server, and their
-- runs (netcontrol/path_tests.py, routes/db/path_tests.py, docs/path-tests.md).
CREATE TABLE IF NOT EXISTS path_tests (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    name                  TEXT    NOT NULL,
    target                TEXT    NOT NULL,
    host_id               INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    protocol              TEXT    NOT NULL DEFAULT 'icmp',
    port                  INTEGER,
    max_hops              INTEGER NOT NULL DEFAULT 30,
    interval_seconds      INTEGER NOT NULL DEFAULT 900,
    enabled               INTEGER NOT NULL DEFAULT 1,
    alert_on_change       INTEGER NOT NULL DEFAULT 1,
    latency_warn_ms       DOUBLE PRECISION,
    failures_to_alert     INTEGER NOT NULL DEFAULT 2,
    status                TEXT    NOT NULL DEFAULT 'unknown',
    status_since          TIMESTAMPTZ,
    last_run_at           TIMESTAMPTZ,
    last_rtt_ms           DOUBLE PRECISION,
    last_hop_count        INTEGER,
    last_error            TEXT    NOT NULL DEFAULT '',
    last_changed_at       TIMESTAMPTZ,
    last_hops             TEXT    NOT NULL DEFAULT '[]',
    path_signature        TEXT    NOT NULL DEFAULT '',
    path_hash             TEXT    NOT NULL DEFAULT '',
    pending_signature     TEXT    NOT NULL DEFAULT '',
    baseline_signature    TEXT    NOT NULL DEFAULT '',
    consecutive_unreached INTEGER NOT NULL DEFAULT 0,
    consecutive_slow      INTEGER NOT NULL DEFAULT 0,
    alert_state           TEXT    NOT NULL DEFAULT '{}',
    claimed_at            TIMESTAMPTZ,
    created_by            TEXT    NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    -- 0215: the remote poller that runs the test (NULL: central; no foreign
    -- key, remote_pollers comes later in this schema: db.delete_remote_poller clears it).
    poller_id             INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_path_tests_name ON path_tests (LOWER(name));
CREATE INDEX IF NOT EXISTS idx_path_tests_host ON path_tests (host_id);

CREATE TABLE IF NOT EXISTS path_test_runs (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    path_test_id    INTEGER NOT NULL REFERENCES path_tests(id) ON DELETE CASCADE,
    started_at      TIMESTAMPTZ NOT NULL,
    status          TEXT    NOT NULL,
    hop_count       INTEGER NOT NULL DEFAULT 0,
    rtt_ms          DOUBLE PRECISION,
    changed         INTEGER NOT NULL DEFAULT 0,
    path_hash       TEXT    NOT NULL DEFAULT '',
    hops            TEXT    NOT NULL DEFAULT '[]',
    error           TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_path_test_runs_test ON path_test_runs (path_test_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_path_test_runs_started ON path_test_runs (started_at);

-- Runs of a diagnosis runbook on one device, each with its own copy of the
-- steps (routes/db/diagnosis.py). ``finding_text`` and ``summary`` never hold
-- text a device printed: that is in the command run a step points at.
CREATE TABLE IF NOT EXISTS diagnosis_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    runbook_id      INTEGER REFERENCES diagnosis_runbooks(id) ON DELETE SET NULL,
    runbook_name    TEXT    NOT NULL DEFAULT '',
    runbook_version INTEGER NOT NULL DEFAULT 1,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    hostname        TEXT    NOT NULL DEFAULT '',
    alert_id        BIGINT  REFERENCES monitoring_alerts(id) ON DELETE CASCADE,
    alert_generation BIGINT,
    started_by_id   INTEGER,
    path_test_id    INTEGER REFERENCES path_tests(id) ON DELETE SET NULL,
    started_by      TEXT    NOT NULL DEFAULT '',
    server          TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'running',
    finding_code    TEXT    NOT NULL DEFAULT '',
    finding_text    TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_diagnosis_runs_host ON diagnosis_runs (host_id, status);
CREATE INDEX IF NOT EXISTS idx_diagnosis_runs_alert ON diagnosis_runs (alert_id);
-- One run of a runbook on a device at a time, whichever server started it.
CREATE UNIQUE INDEX IF NOT EXISTS idx_diagnosis_runs_running ON diagnosis_runs (runbook_id, host_id)
    WHERE status = 'running';

CREATE TABLE IF NOT EXISTS diagnosis_run_steps (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES diagnosis_runs(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL,
    kind            TEXT    NOT NULL,
    label           TEXT    NOT NULL,
    params_json     TEXT    NOT NULL DEFAULT '{}',
    result          TEXT    NOT NULL DEFAULT '',
    summary         TEXT    NOT NULL DEFAULT '',
    command_run_id  INTEGER REFERENCES command_runs(id) ON DELETE SET NULL,
    path_run_id     BIGINT  REFERENCES path_test_runs(id) ON DELETE SET NULL,
    started_at      TEXT,
    finished_at     TEXT,
    UNIQUE (run_id, position)
);
CREATE INDEX IF NOT EXISTS idx_diagnosis_run_steps_command_run ON diagnosis_run_steps (command_run_id);
CREATE INDEX IF NOT EXISTS idx_diagnosis_run_steps_path_run ON diagnosis_run_steps (path_run_id);

-- 0220: saved paths, path traces kept under a name and run on a schedule, and
-- their runs (netcontrol/routes/saved_paths.py, routes/db/saved_paths.py,
-- docs/path-trace.md).
CREATE TABLE IF NOT EXISTS saved_paths (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT    NOT NULL,
    source           TEXT    NOT NULL,
    source_node      TEXT    NOT NULL DEFAULT '',
    destination      TEXT    NOT NULL DEFAULT '',
    destination_node TEXT    NOT NULL DEFAULT '',
    destination_app  TEXT    NOT NULL DEFAULT '',
    protocol         TEXT    NOT NULL DEFAULT '',
    port             INTEGER,
    source_user      TEXT    NOT NULL DEFAULT '',
    scheduled        INTEGER NOT NULL DEFAULT 1,
    interval_seconds INTEGER NOT NULL DEFAULT 3600,
    alert_on_change  INTEGER NOT NULL DEFAULT 1,
    status           TEXT    NOT NULL DEFAULT 'unknown',
    verdict          TEXT    NOT NULL DEFAULT '',
    summary          TEXT    NOT NULL DEFAULT '',
    last_run_at      TIMESTAMPTZ,
    last_changed_at  TIMESTAMPTZ,
    last_error       TEXT    NOT NULL DEFAULT '',
    last_run_id      BIGINT,
    expected_run_id  BIGINT,
    alerted          INTEGER NOT NULL DEFAULT 0,
    claimed_at       TIMESTAMPTZ,
    created_by       TEXT    NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_paths_name ON saved_paths (LOWER(name));

CREATE TABLE IF NOT EXISTS saved_path_runs (
    id               BIGINT PRIMARY KEY AUTOINCREMENT,
    saved_path_id    INTEGER NOT NULL REFERENCES saved_paths(id) ON DELETE CASCADE,
    started_at       TIMESTAMPTZ NOT NULL,
    last_seen_at     TIMESTAMPTZ NOT NULL,
    run_count        INTEGER NOT NULL DEFAULT 1,
    as_of            TIMESTAMPTZ,
    verdict          TEXT    NOT NULL DEFAULT '',
    summary          TEXT    NOT NULL DEFAULT '',
    changed          INTEGER NOT NULL DEFAULT 0,
    fingerprint      TEXT    NOT NULL DEFAULT '',
    result           TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_saved_path_runs_path ON saved_path_runs (saved_path_id, id);
CREATE INDEX IF NOT EXISTS idx_saved_path_runs_seen ON saved_path_runs (last_seen_at);

-- 0268: runs of the single point of failure check
-- (netcontrol/routes/single_points.py, routes/db/single_points.py). One row
-- is running at a time; result is the list as JSON once the run ends.
CREATE TABLE IF NOT EXISTS single_point_runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    status           TEXT    NOT NULL DEFAULT 'running',
    started_by       TEXT    NOT NULL DEFAULT '',
    started_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    finished_at      TIMESTAMPTZ,
    claimed_at       TIMESTAMPTZ,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    done             INTEGER NOT NULL DEFAULT 0,
    total            INTEGER NOT NULL DEFAULT 0,
    phase            TEXT    NOT NULL DEFAULT '',
    error            TEXT    NOT NULL DEFAULT '',
    result           TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_single_point_runs_running
    ON single_point_runs (status) WHERE status = 'running';

-- 0269: what the check last decided for each device, link and circuit
-- (netcontrol/routes/single_point_watch.py, routes/db/single_points.py):
-- redundant or a single point, whether it lost a backup it had, whether its
-- alert is open, and who accepted it as known, when and why.
CREATE TABLE IF NOT EXISTS single_point_states (
    kind            TEXT    NOT NULL,
    ref             TEXT    NOT NULL,
    label           TEXT    NOT NULL DEFAULT '',
    state           TEXT    NOT NULL DEFAULT 'redundant',
    lost            INTEGER NOT NULL DEFAULT 0,
    suspect         INTEGER NOT NULL DEFAULT 0,
    alerted         INTEGER NOT NULL DEFAULT 0,
    host_id         INTEGER,
    summary         TEXT    NOT NULL DEFAULT '',
    changed_at      TIMESTAMPTZ,
    absent_since    TIMESTAMPTZ,
    accepted_reason TEXT    NOT NULL DEFAULT '',
    accepted_by     TEXT    NOT NULL DEFAULT '',
    accepted_at     TIMESTAMPTZ,
    PRIMARY KEY (kind, ref)
);

-- 0273: design checks compare several devices with each other
-- (netcontrol/routes/design_checks.py, routes/db/design_checks.py).
-- selection_json holds the selection and, for a kind with two, the second.
CREATE TABLE IF NOT EXISTS design_checks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    kind            TEXT    NOT NULL,
    params_json     TEXT    NOT NULL DEFAULT '{}',
    selection_json  TEXT    NOT NULL DEFAULT '{}',
    -- The oldest reading accepted, in hours.
    max_age_hours   INTEGER NOT NULL DEFAULT 48,
    severity        TEXT    NOT NULL DEFAULT 'warning',
    -- 0: only by hand.
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    -- Counts the changes of the check: a change is made from the revision
    -- it was read at, and a run that started before one stores nothing.
    revision        INTEGER NOT NULL DEFAULT 1,
    last_run_at     TIMESTAMPTZ,
    -- 0283: the evaluation under way: who holds it and since when (renewed
    -- while it goes on). '' and NULL: none. One that stopped being renewed
    -- is another server's to take.
    run_claim       TEXT    NOT NULL DEFAULT '',
    run_claimed_at  TIMESTAMPTZ,
    -- 0284: 1: devices that could not be read raise the check's alert too.
    alert_not_read  INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    updated_by      TEXT    NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);

-- The newest result of each check per subject (a link, a pair, a set of
-- devices); host_ids_json lists the devices the subject involves.
CREATE TABLE IF NOT EXISTS design_check_results (
    check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
    subject_key     TEXT    NOT NULL,
    subject_kind    TEXT    NOT NULL DEFAULT '',
    host_ids_json   TEXT    NOT NULL DEFAULT '[]',
    result          TEXT    NOT NULL,
    values_json     TEXT    NOT NULL DEFAULT '{}',
    summary         TEXT    NOT NULL DEFAULT '',
    to_confirm      INTEGER NOT NULL DEFAULT 0,
    checked_at      TIMESTAMPTZ NOT NULL,
    status_since    TIMESTAMPTZ NOT NULL,
    absent_since    TIMESTAMPTZ,
    -- 0283: since when the subject differs (fail or excepted). Kept while
    -- it is not read, so an outage does not move it; NULL once it passes.
    differing_since TIMESTAMPTZ,
    -- 0284: the result when the subject was last read (pass, fail or
    -- excepted), kept while it is not read; '' when it never was read.
    last_read       TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (check_id, subject_key)
);

-- 0283: the history of a check's results: one row per stretch of time a
-- subject held one result with one difference. ended_at is NULL for the
-- stretch that still holds (one per check and subject). Ended stretches are
-- pruned by the monitoring retention pass.
CREATE TABLE IF NOT EXISTS design_check_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
    subject_key     TEXT    NOT NULL,
    subject_kind    TEXT    NOT NULL DEFAULT '',
    host_ids_json   TEXT    NOT NULL DEFAULT '[]',
    result          TEXT    NOT NULL,
    difference_key  TEXT    NOT NULL DEFAULT '',
    summary         TEXT    NOT NULL DEFAULT '',
    began_at        TIMESTAMPTZ NOT NULL,
    differing_since TIMESTAMPTZ,
    ended_at        TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_design_check_history_open
    ON design_check_history (check_id, subject_key) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_design_check_history_check ON design_check_history (check_id, began_at);
CREATE INDEX IF NOT EXISTS idx_design_check_history_ended ON design_check_history (ended_at);

-- A failure accepted until ends_at. ended_at is set when it is ended early
-- or found to have run out; one open exception per subject and difference.
CREATE TABLE IF NOT EXISTS design_check_exceptions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id        INTEGER NOT NULL REFERENCES design_checks(id) ON DELETE CASCADE,
    subject_key     TEXT    NOT NULL,
    difference_key  TEXT    NOT NULL,
    reason          TEXT    NOT NULL,
    ends_at         TIMESTAMPTZ NOT NULL,
    granted_by      TEXT    NOT NULL DEFAULT '',
    granted_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    ended_at        TIMESTAMPTZ,
    ended_by        TEXT    NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_design_check_exceptions_open
    ON design_check_exceptions (check_id, subject_key, difference_key) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_design_check_exceptions_check ON design_check_exceptions (check_id, ends_at);

-- 0285: the suggested design checks someone decided on, by the key of what
-- each asks of which devices (netcontrol/design_suggestions.py): 'rejected',
-- so that it is not offered again, or 'accepted', with the check it became.
CREATE TABLE IF NOT EXISTS design_check_suggestions (
    suggestion_key  TEXT    PRIMARY KEY,
    decision        TEXT    NOT NULL,
    check_id        INTEGER REFERENCES design_checks(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL DEFAULT '',
    kind            TEXT    NOT NULL DEFAULT '',
    question_json   TEXT    NOT NULL DEFAULT '{}',
    decided_by      TEXT    NOT NULL DEFAULT '',
    decided_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_design_check_suggestions_check ON design_check_suggestions (check_id);

-- 0286: what the design checks that cover a change's devices said before it
-- and after it (netcontrol/design_change.py): one row per deployment or
-- upgrade campaign device, which goes with it.
CREATE TABLE IF NOT EXISTS change_design_checks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id     INTEGER REFERENCES deployments(id) ON DELETE CASCADE,
    upgrade_device_id INTEGER REFERENCES upgrade_devices(id) ON DELETE CASCADE,
    before_json       TEXT    NOT NULL DEFAULT '',
    result_json       TEXT    NOT NULL DEFAULT '',
    before_at         TIMESTAMPTZ,
    judged_at         TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_change_design_checks_deployment
    ON change_design_checks (deployment_id) WHERE deployment_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_change_design_checks_upgrade_device
    ON change_design_checks (upgrade_device_id) WHERE upgrade_device_id IS NOT NULL;

-- 0221: endpoint tracking: every MAC address ever seen per place, the watch
-- list, the new-address rules and the last use of each switch port
-- (netcontrol/routes/endpoint_tracking.py, routes/db/endpoint_tracking.py,
-- docs/network-tools.md).
CREATE TABLE IF NOT EXISTS mac_known_addresses (
    id               BIGINT PRIMARY KEY AUTOINCREMENT,
    mac_address      TEXT    NOT NULL,
    place            TEXT    NOT NULL,
    vlan             INTEGER NOT NULL DEFAULT 0,
    host_id          INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    pending          INTEGER NOT NULL DEFAULT 0,
    UNIQUE (mac_address, place, vlan)
);
CREATE INDEX IF NOT EXISTS idx_mac_known_place ON mac_known_addresses (place);
CREATE INDEX IF NOT EXISTS idx_mac_known_host ON mac_known_addresses (host_id);
CREATE INDEX IF NOT EXISTS idx_mac_known_pending ON mac_known_addresses (id) WHERE pending = 1;
CREATE TABLE IF NOT EXISTS mac_watches (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    mac_address      TEXT    NOT NULL UNIQUE,
    name             TEXT    NOT NULL,
    alert_appears    INTEGER NOT NULL DEFAULT 1,
    alert_moves      INTEGER NOT NULL DEFAULT 1,
    absent_hours     INTEGER NOT NULL DEFAULT 24,
    severity         TEXT    NOT NULL DEFAULT 'warning',
    location_key     TEXT    NOT NULL DEFAULT '',
    location_text    TEXT    NOT NULL DEFAULT '',
    location_uplink  INTEGER NOT NULL DEFAULT 0,
    host_id          INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    vlan             INTEGER NOT NULL DEFAULT 0,
    ip_address       TEXT    NOT NULL DEFAULT '',
    last_seen_at     TIMESTAMPTZ,
    missing_since    TIMESTAMPTZ,
    created_by       TEXT    NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mac_watches_host ON mac_watches (host_id);
CREATE TABLE IF NOT EXISTS mac_new_rules (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT    NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1,
    scope            TEXT    NOT NULL DEFAULT 'all',
    scope_ids        TEXT    NOT NULL DEFAULT '[]',
    vlans            TEXT    NOT NULL DEFAULT '[]',
    skip_randomized  INTEGER NOT NULL DEFAULT 0,
    severity         TEXT    NOT NULL DEFAULT 'warning',
    learn_until      TIMESTAMPTZ,
    created_by       TEXT    NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mac_new_rules_name ON mac_new_rules (LOWER(name));
CREATE TABLE IF NOT EXISTS switch_port_use (
    host_id          INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    port_key         TEXT    NOT NULL,
    first_read_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    last_used_at     TIMESTAMPTZ,
    PRIMARY KEY (host_id, port_key)
);

-- 0161: the newest QoS read of a host, its classes with their rates
-- (netcontrol/qos_health.py, routes/db/qos.py); the history is metric samples.
CREATE TABLE IF NOT EXISTS qos_snapshots (
    host_id         INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    read_at         TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    detail          TEXT    NOT NULL DEFAULT '{}'
);

-- 0162: wireless controllers and their access points, the APs of Meraki
-- organizations, their samples and state changes (netcontrol/wireless_health.py,
-- routes/db/wireless.py).
CREATE TABLE IF NOT EXISTS wireless_controllers (
    host_id       INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    vendor        TEXT    NOT NULL DEFAULT '',
    result        TEXT    NOT NULL DEFAULT '',
    message       TEXT    NOT NULL DEFAULT '',
    attempted_at  TIMESTAMPTZ,
    read_at       TIMESTAMPTZ,
    inventory_at  TIMESTAMPTZ,
    aps_total     INTEGER NOT NULL DEFAULT 0,
    aps_joined    INTEGER NOT NULL DEFAULT 0,
    clients       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS wireless_aps (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_ref       TEXT    NOT NULL,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    org_ref         INTEGER,
    source          TEXT    NOT NULL DEFAULT 'snmp',
    vendor          TEXT    NOT NULL DEFAULT '',
    ap_key          TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    mac             TEXT    NOT NULL DEFAULT '',
    model           TEXT    NOT NULL DEFAULT '',
    serial          TEXT    NOT NULL DEFAULT '',
    location        TEXT    NOT NULL DEFAULT '',
    network         TEXT    NOT NULL DEFAULT '',
    controller_name TEXT    NOT NULL DEFAULT '',
    state           TEXT    NOT NULL DEFAULT 'unknown',
    raw_status      TEXT    NOT NULL DEFAULT '',
    ever_up         INTEGER NOT NULL DEFAULT 0,
    missing         INTEGER NOT NULL DEFAULT 0,
    clients         INTEGER,
    radios          TEXT    NOT NULL DEFAULT '[]',
    max_utilization DOUBLE PRECISION,
    util_streak     INTEGER NOT NULL DEFAULT 0,
    alert_state     TEXT    NOT NULL DEFAULT '{}',
    joined_seconds  BIGINT,
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    last_seen       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    state_since     TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_wireless_aps_key ON wireless_aps (scope_ref, ap_key);
CREATE INDEX IF NOT EXISTS idx_wireless_aps_host ON wireless_aps (host_id);

CREATE TABLE IF NOT EXISTS wireless_ap_samples (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    ap_id       INTEGER NOT NULL REFERENCES wireless_aps(id) ON DELETE CASCADE,
    sampled_at  TIMESTAMPTZ NOT NULL,
    clients     INTEGER,
    radios      TEXT    NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_wireless_ap_samples_ap ON wireless_ap_samples (ap_id, sampled_at);
CREATE INDEX IF NOT EXISTS idx_wireless_ap_samples_at ON wireless_ap_samples (sampled_at);

CREATE TABLE IF NOT EXISTS wireless_ap_transitions (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    ap_id       INTEGER NOT NULL REFERENCES wireless_aps(id) ON DELETE CASCADE,
    old_state   TEXT    NOT NULL,
    new_state   TEXT    NOT NULL,
    changed_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wireless_ap_transitions_ap ON wireless_ap_transitions (ap_id, changed_at);
CREATE INDEX IF NOT EXISTS idx_wireless_ap_transitions_at ON wireless_ap_transitions (changed_at);

-- 0287: pauses that must outlive the process holding a Manager request lease.
CREATE TABLE IF NOT EXISTS session_lock_cooldowns (
    lock_space   INTEGER NOT NULL,
    lock_name    TEXT NOT NULL,
    until_epoch  DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (lock_space, lock_name)
);

-- 0152: interfaces an operator flagged as critical (netcontrol/interface_rules.py),
-- by name: an ifIndex can renumber after a reboot.
CREATE TABLE IF NOT EXISTS critical_interfaces (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_name         TEXT    NOT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (host_id, if_name)
);

-- 0244: what each port was last connected to (netcontrol/port_links.py). The
-- migration adds the foreign key of org_ref (meraki_orgs is a migration table).
CREATE TABLE IF NOT EXISTS port_last_links (
    owner       TEXT    NOT NULL,
    host_id     INTEGER DEFAULT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    org_ref     INTEGER DEFAULT NULL,
    device_id   TEXT    NOT NULL DEFAULT '',
    port_key    TEXT    NOT NULL,
    neighbors   TEXT    NOT NULL DEFAULT '[]',
    channel     TEXT    NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (owner, port_key)
);
CREATE INDEX IF NOT EXISTS idx_port_last_links_host ON port_last_links (host_id);
CREATE INDEX IF NOT EXISTS idx_port_last_links_org ON port_last_links (org_ref);

-- 0155: synthetic probes and services (netcontrol/synthetic_probes.py,
-- netcontrol/routes/services.py, docs/service-monitoring.md).
CREATE TABLE IF NOT EXISTS synthetic_probes (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    name                  TEXT    NOT NULL,
    probe_type            TEXT    NOT NULL,
    target                TEXT    NOT NULL,
    port                  INTEGER,
    host_id               INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    enabled               INTEGER NOT NULL DEFAULT 1,
    interval_seconds      INTEGER NOT NULL DEFAULT 60,
    timeout_seconds       INTEGER NOT NULL DEFAULT 5,
    failures_to_alert     INTEGER NOT NULL DEFAULT 2,
    severity              TEXT    NOT NULL DEFAULT 'critical',
    latency_warn_ms       REAL,
    options_json          TEXT    NOT NULL DEFAULT '{}',
    status                TEXT    NOT NULL DEFAULT 'unknown',
    status_since          TIMESTAMPTZ,
    last_checked_at       TIMESTAMPTZ,
    last_latency_ms       REAL,
    last_packet_loss_pct  REAL,
    last_detail           TEXT    NOT NULL DEFAULT '',
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    latency_streak        INTEGER NOT NULL DEFAULT 0,
    cert_expires_at       TIMESTAMPTZ,
    alert_down            INTEGER NOT NULL DEFAULT 0,
    alert_latency         INTEGER NOT NULL DEFAULT 0,
    alert_cert            INTEGER NOT NULL DEFAULT 0,
    claimed_at            TIMESTAMPTZ,
    created_by            TEXT    NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    -- 0173: an application probe's encrypted credential and its last facts
    -- (netcontrol/integrations/apps, docs/app-monitoring.md).
    credential_enc        TEXT    NOT NULL DEFAULT '',
    app_json              TEXT    NOT NULL DEFAULT '',
    -- 0215: the remote poller that runs the probe (NULL: central).
    poller_id             INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_synthetic_probes_name ON synthetic_probes (LOWER(name));
CREATE INDEX IF NOT EXISTS idx_synthetic_probes_host ON synthetic_probes (host_id);

CREATE TABLE IF NOT EXISTS synthetic_probe_results (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    probe_id        INTEGER NOT NULL REFERENCES synthetic_probes(id) ON DELETE CASCADE,
    checked_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    status          TEXT    NOT NULL,
    latency_ms      REAL,
    packet_loss_pct REAL,
    detail          TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_synthetic_probe_results_probe ON synthetic_probe_results (probe_id, checked_at);
CREATE INDEX IF NOT EXISTS idx_synthetic_probe_results_time ON synthetic_probe_results (checked_at);

CREATE TABLE IF NOT EXISTS synthetic_probe_daily (
    probe_id        INTEGER NOT NULL REFERENCES synthetic_probes(id) ON DELETE CASCADE,
    day             TEXT    NOT NULL,
    checks          INTEGER NOT NULL DEFAULT 0,
    up_checks       INTEGER NOT NULL DEFAULT 0,
    latency_count   INTEGER NOT NULL DEFAULT 0,
    latency_sum     REAL    NOT NULL DEFAULT 0,
    latency_sum_sq  REAL    NOT NULL DEFAULT 0,
    latency_max     REAL,
    loss_count      INTEGER NOT NULL DEFAULT 0,
    loss_sum        REAL    NOT NULL DEFAULT 0,
    PRIMARY KEY (probe_id, day)
);
CREATE INDEX IF NOT EXISTS idx_synthetic_probe_daily_day ON synthetic_probe_daily (day);

-- 0163: DHCP pool utilization (netcontrol/dhcp_pools.py, routes/db/dhcp_pools.py,
-- docs/monitoring.md#dhcp-pool-utilization) and its samples.
CREATE TABLE IF NOT EXISTS dhcp_pools (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_key         TEXT    NOT NULL,
    source           TEXT    NOT NULL,
    source_ref       TEXT    NOT NULL,
    host_id          INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    dhcp_server_id   INTEGER REFERENCES dhcp_servers(id) ON DELETE CASCADE,
    device_name      TEXT    NOT NULL DEFAULT '',
    site             TEXT    NOT NULL DEFAULT '',
    pool_name        TEXT    NOT NULL DEFAULT '',
    subnet           TEXT    NOT NULL DEFAULT '',
    address_range    TEXT    NOT NULL DEFAULT '',
    vlan             TEXT    NOT NULL DEFAULT '',
    size             INTEGER NOT NULL DEFAULT 0,
    used             INTEGER NOT NULL DEFAULT 0,
    free             INTEGER NOT NULL DEFAULT 0,
    utilization_pct  DOUBLE PRECISION NOT NULL DEFAULT 0,
    level            TEXT    NOT NULL DEFAULT 'ok',
    level_since      TIMESTAMPTZ,
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    last_seen_at     TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_dhcp_pools_key ON dhcp_pools (pool_key);
CREATE INDEX IF NOT EXISTS idx_dhcp_pools_source ON dhcp_pools (source_ref);
CREATE INDEX IF NOT EXISTS idx_dhcp_pools_host ON dhcp_pools (host_id);

CREATE TABLE IF NOT EXISTS dhcp_pool_samples (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    pool_id     INTEGER NOT NULL REFERENCES dhcp_pools(id) ON DELETE CASCADE,
    sampled_at  TIMESTAMPTZ NOT NULL,
    size        INTEGER NOT NULL DEFAULT 0,
    used        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_dhcp_pool_samples_pool ON dhcp_pool_samples (pool_id, sampled_at);
CREATE INDEX IF NOT EXISTS idx_dhcp_pool_samples_at ON dhcp_pool_samples (sampled_at);

-- 0164: the certificate inventory (netcontrol/cert_inventory.py,
-- routes/db/tls_certificates.py, docs/certificate-monitoring.md).
CREATE TABLE IF NOT EXISTS tls_certificates (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT    NOT NULL DEFAULT 'scan',
    scan_key            TEXT,
    host_id             INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    port                INTEGER,
    name                TEXT    NOT NULL DEFAULT '',
    location            TEXT    NOT NULL DEFAULT '',
    notes               TEXT    NOT NULL DEFAULT '',
    status              TEXT    NOT NULL DEFAULT 'ok',
    detail              TEXT    NOT NULL DEFAULT '',
    subject             TEXT    NOT NULL DEFAULT '',
    common_name         TEXT    NOT NULL DEFAULT '',
    issuer              TEXT    NOT NULL DEFAULT '',
    issuer_common_name  TEXT    NOT NULL DEFAULT '',
    sans                TEXT    NOT NULL DEFAULT '[]',
    serial              TEXT    NOT NULL DEFAULT '',
    signature_algorithm TEXT    NOT NULL DEFAULT '',
    signature_hash      TEXT    NOT NULL DEFAULT '',
    key_type            TEXT    NOT NULL DEFAULT '',
    key_bits            INTEGER,
    not_before          TIMESTAMPTZ,
    not_after           TIMESTAMPTZ,
    fingerprint_sha256  TEXT    NOT NULL DEFAULT '',
    chain               TEXT    NOT NULL DEFAULT '[]',
    trusted             INTEGER,
    self_signed         INTEGER NOT NULL DEFAULT 0,
    name_matches        INTEGER,
    first_seen_at       TIMESTAMPTZ,
    last_seen_at        TIMESTAMPTZ,
    last_checked_at     TIMESTAMPTZ,
    changed_at          TIMESTAMPTZ,
    alert_state         TEXT    NOT NULL DEFAULT '{}',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_certificates_scan_key ON tls_certificates (scan_key);
CREATE INDEX IF NOT EXISTS idx_tls_certificates_host ON tls_certificates (host_id);
CREATE INDEX IF NOT EXISTS idx_tls_certificates_not_after ON tls_certificates (not_after);

CREATE TABLE IF NOT EXISTS tls_certificate_changes (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    certificate_id  INTEGER NOT NULL REFERENCES tls_certificates(id) ON DELETE CASCADE,
    changed_at      TIMESTAMPTZ NOT NULL,
    old_fingerprint TEXT    NOT NULL DEFAULT '',
    new_fingerprint TEXT    NOT NULL DEFAULT '',
    old_not_after   TIMESTAMPTZ,
    new_not_after   TIMESTAMPTZ,
    old_issuer      TEXT    NOT NULL DEFAULT '',
    new_issuer      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tls_certificate_changes_cert ON tls_certificate_changes (certificate_id, changed_at DESC);
CREATE INDEX IF NOT EXISTS idx_tls_certificate_changes_time ON tls_certificate_changes (changed_at);

CREATE TABLE IF NOT EXISTS tls_cert_scan_overrides (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id     INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id    INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    enabled     INTEGER,
    ports       TEXT    NOT NULL DEFAULT '[]',
    updated_by  TEXT    NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_cert_scan_overrides_host ON tls_cert_scan_overrides (host_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_cert_scan_overrides_group ON tls_cert_scan_overrides (group_id);

CREATE TABLE IF NOT EXISTS tls_cert_scan_state (
    host_id         INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    next_scan_at    TIMESTAMPTZ NOT NULL,
    last_scan_at    TIMESTAMPTZ,
    last_result     TEXT    NOT NULL DEFAULT '',
    claimed_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_tls_cert_scan_state_due ON tls_cert_scan_state (next_scan_at);

CREATE TABLE IF NOT EXISTS services (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL,
    description         TEXT    NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    uptime_target_pct   REAL,
    uptime_warning_pct  REAL,
    latency_target_ms   REAL,
    latency_warning_ms  REAL,
    window_days         INTEGER NOT NULL DEFAULT 30,
    status              TEXT    NOT NULL DEFAULT 'unknown',
    status_since        TIMESTAMPTZ,
    alert_level         INTEGER NOT NULL DEFAULT 0,
    sla_status_json     TEXT    NOT NULL DEFAULT '{}',
    sla_evaluated_at    TIMESTAMPTZ,
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_services_name ON services (LOWER(name));

CREATE TABLE IF NOT EXISTS service_members (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id  INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    member_type TEXT    NOT NULL,
    host_id     INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    if_name     TEXT    NOT NULL DEFAULT '',
    probe_id    INTEGER REFERENCES synthetic_probes(id) ON DELETE CASCADE,
    group_name  TEXT    NOT NULL DEFAULT '',
    state       TEXT    NOT NULL DEFAULT 'unknown',
    detail      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_service_members_service ON service_members (service_id);
CREATE INDEX IF NOT EXISTS idx_service_members_host ON service_members (host_id);
CREATE INDEX IF NOT EXISTS idx_service_members_probe ON service_members (probe_id);

CREATE TABLE IF NOT EXISTS service_status_history (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    service_id  INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    status      TEXT    NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    ended_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_service_status_history_service ON service_status_history (service_id, started_at);

-- 0159: manual "depends on" parents of a host and of every host of a group,
-- used by the host down root cause (netcontrol/host_reachability.py,
-- routes/db/host_dependencies.py).
CREATE TABLE IF NOT EXISTS host_dependencies (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    parent_host_id  INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (host_id, parent_host_id),
    CHECK (host_id <> parent_host_id)
);
CREATE INDEX IF NOT EXISTS idx_host_dependencies_parent ON host_dependencies (parent_host_id);

CREATE TABLE IF NOT EXISTS group_dependencies (
    group_id        INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    parent_host_id  INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (group_id, parent_host_id)
);
CREATE INDEX IF NOT EXISTS idx_group_dependencies_parent ON group_dependencies (parent_host_id);

-- 0171: Linux server agent credential and latest health and posture reports.
CREATE TABLE IF NOT EXISTS server_agents (
    host_id       INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    token_hash    TEXT NOT NULL UNIQUE,
    enrolled_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at  TIMESTAMPTZ,
    posture_at    TIMESTAMPTZ,
    health_json   TEXT,
    posture_json  TEXT,
    -- 0175: the package inventory of the latest posture report, apart from it.
    packages_json TEXT,
    -- 0276: where each Windows log was read to, so a repeated report stores nothing twice.
    events_json   TEXT
);

-- 0174: vendor security feeds of the server-side Linux package CVE check
-- (netcontrol/integrations/os_cves, routes/db/os_cves.py, docs/os-cve-feeds.md).
CREATE TABLE IF NOT EXISTS os_cve_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS os_cve_feeds (
    feed          TEXT PRIMARY KEY,
    wanted_at     TIMESTAMPTZ,
    fetched_at    TIMESTAMPTZ,
    attempted_at  TIMESTAMPTZ,
    state         TEXT    NOT NULL DEFAULT 'pending',
    error         TEXT    NOT NULL DEFAULT '',
    version       INTEGER NOT NULL DEFAULT 0,
    definitions   INTEGER NOT NULL DEFAULT 0,
    tests         INTEGER NOT NULL DEFAULT 0,
    rejected      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS os_cve_tests (
    feed     TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
    test_no  INTEGER NOT NULL,
    kind     TEXT    NOT NULL,
    name     TEXT    NOT NULL DEFAULT '',
    version  TEXT    NOT NULL DEFAULT '',
    extra    TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_os_cve_tests_name ON os_cve_tests (feed, name);
CREATE INDEX IF NOT EXISTS idx_os_cve_tests_kind ON os_cve_tests (feed, kind);
CREATE TABLE IF NOT EXISTS os_cve_clauses (
    feed       TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
    clause_no  INTEGER NOT NULL,
    test_no    INTEGER NOT NULL,
    PRIMARY KEY (feed, clause_no, test_no)
);
CREATE INDEX IF NOT EXISTS idx_os_cve_clauses_test ON os_cve_clauses (feed, test_no);
CREATE TABLE IF NOT EXISTS os_cve_sets (
    feed       TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
    set_no     INTEGER NOT NULL,
    clause_no  INTEGER NOT NULL,
    PRIMARY KEY (feed, set_no, clause_no)
);
CREATE INDEX IF NOT EXISTS idx_os_cve_sets_clause ON os_cve_sets (feed, clause_no);
CREATE TABLE IF NOT EXISTS os_cve_definitions (
    feed      TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
    def_no    INTEGER NOT NULL,
    cve       TEXT    NOT NULL,
    severity  TEXT    NOT NULL,
    set_no    INTEGER NOT NULL,
    package   TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (feed, def_no)
);
CREATE INDEX IF NOT EXISTS idx_os_cve_definitions_set ON os_cve_definitions (feed, set_no);

-- 0166: remote polling agents and the groups / hosts they poll
-- (netcontrol/remote_pollers.py, routes/db/remote_pollers.py, docs/remote-pollers.md).
-- host_poller_assignments.poller_id NULL: the host is polled centrally over
-- its group's poller.
CREATE TABLE IF NOT EXISTS remote_pollers (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL,
    description       TEXT    NOT NULL DEFAULT '',
    token_hash        TEXT    NOT NULL,
    token_prefix      TEXT    NOT NULL DEFAULT '',
    enabled           INTEGER NOT NULL DEFAULT 1,
    created_by        TEXT    NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    token_rotated_at  TIMESTAMPTZ,
    last_seen_at      TIMESTAMPTZ,
    agent_version     TEXT    NOT NULL DEFAULT '',
    last_address      TEXT    NOT NULL DEFAULT '',
    last_counts       TEXT    NOT NULL DEFAULT '{}',
    last_error        TEXT    NOT NULL DEFAULT '',
    poll_now_host_ids TEXT    NOT NULL DEFAULT '[]'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_remote_pollers_name ON remote_pollers (LOWER(name));
CREATE UNIQUE INDEX IF NOT EXISTS idx_remote_pollers_token ON remote_pollers (token_hash);

CREATE TABLE IF NOT EXISTS group_poller_assignments (
    group_id   INTEGER PRIMARY KEY REFERENCES inventory_groups(id) ON DELETE CASCADE,
    poller_id  INTEGER NOT NULL REFERENCES remote_pollers(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_group_poller_assignments_poller ON group_poller_assignments (poller_id);

CREATE TABLE IF NOT EXISTS host_poller_assignments (
    host_id    INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    poller_id  INTEGER REFERENCES remote_pollers(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_host_poller_assignments_poller ON host_poller_assignments (poller_id);

-- 0249: what each bulk monitoring mode change replaced, so it can be undone.
-- mode is what the change set (NULL means inherit) and previous_mode what the
-- host had before. A host row goes when it is undone.
CREATE TABLE IF NOT EXISTS monitoring_mode_changes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mode        TEXT DEFAULT NULL,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS monitoring_mode_change_hosts (
    change_id     INTEGER NOT NULL REFERENCES monitoring_mode_changes(id) ON DELETE CASCADE,
    host_id       INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    previous_mode TEXT DEFAULT NULL,
    PRIMARY KEY (change_id, host_id)
);
CREATE INDEX IF NOT EXISTS idx_monitoring_mode_change_hosts_host ON monitoring_mode_change_hosts (host_id);

-- Which app server polls a host (migration 0199, db.claim_poll_hosts): servers
-- that share the database claim each due host here before polling it, so a
-- host is polled by one of them per interval; epoch seconds.
CREATE TABLE IF NOT EXISTS monitoring_poll_claims (
    host_id        INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
    claimed_at     DOUBLE PRECISION NOT NULL DEFAULT 0,
    next_claim_at  DOUBLE PRECISION NOT NULL DEFAULT 0
);

-- Plexus's own poller (migration 0196, netcontrol/poller_health.py): one row
-- per monitoring sweep with its figures, kept for retention_days, and the
-- last pass of each background loop that reports one.
CREATE TABLE IF NOT EXISTS poll_sweeps (
    id                BIGINT PRIMARY KEY AUTOINCREMENT,
    finished_at       TIMESTAMPTZ NOT NULL DEFAULT (datetime('now')),
    duration_seconds  REAL    NOT NULL DEFAULT 0,
    manual            INTEGER NOT NULL DEFAULT 0,
    targets           INTEGER NOT NULL DEFAULT 0,
    due               INTEGER NOT NULL DEFAULT 0,
    polled            INTEGER NOT NULL DEFAULT 0,
    failed            INTEGER NOT NULL DEFAULT 0,
    backed_off        INTEGER NOT NULL DEFAULT 0,
    late              INTEGER NOT NULL DEFAULT 0,
    not_due           INTEGER NOT NULL DEFAULT 0,
    remote            INTEGER NOT NULL DEFAULT 0,
    alerts_created    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_poll_sweeps_finished ON poll_sweeps (finished_at);

CREATE TABLE IF NOT EXISTS loop_heartbeats (
    name                   TEXT    PRIMARY KEY,
    last_finished_at       TIMESTAMPTZ,
    last_duration_seconds  REAL,
    last_failed_at         TIMESTAMPTZ,
    last_error             TEXT    NOT NULL DEFAULT '',
    passes                 BIGINT  NOT NULL DEFAULT 0,
    failures               BIGINT  NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS vendor_oid_registry (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor          TEXT    NOT NULL,
    device_type     TEXT    NOT NULL DEFAULT '',
    cpu_oid         TEXT    NOT NULL DEFAULT '',
    cpu_walk        INTEGER NOT NULL DEFAULT 1,
    mem_used_oid    TEXT    NOT NULL DEFAULT '',
    mem_free_oid    TEXT    NOT NULL DEFAULT '',
    mem_total_oid   TEXT    NOT NULL DEFAULT '',
    uptime_oid      TEXT    NOT NULL DEFAULT '1.3.6.1.2.1.1.3',
    notes           TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(vendor, device_type)
);

CREATE TABLE IF NOT EXISTS trap_syslog_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    source_ip       TEXT    NOT NULL DEFAULT '',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    event_type      TEXT    NOT NULL DEFAULT 'trap',
    facility        TEXT    NOT NULL DEFAULT '',
    severity        TEXT    NOT NULL DEFAULT 'info',
    oid             TEXT    NOT NULL DEFAULT '',
    message         TEXT    NOT NULL DEFAULT '',
    raw_data        TEXT    NOT NULL DEFAULT '',
    received_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_metric_samples_lookup
    ON metric_samples (metric_name, sampled_at);
CREATE INDEX IF NOT EXISTS idx_metric_samples_host
    ON metric_samples (host_id, metric_name, sampled_at);
CREATE INDEX IF NOT EXISTS idx_metric_samples_sampled_at
    ON metric_samples (sampled_at);
CREATE INDEX IF NOT EXISTS idx_metric_rollups_lookup
    ON metric_rollups (metric_name, time_window, period_start);
CREATE INDEX IF NOT EXISTS idx_metric_rollups_host
    ON metric_rollups (host_id, metric_name, time_window, period_start);
CREATE INDEX IF NOT EXISTS idx_metric_rollups_window_start
    ON metric_rollups (time_window, period_start);
CREATE INDEX IF NOT EXISTS idx_interface_ts_lookup
    ON interface_ts (host_id, if_index, sampled_at);
CREATE INDEX IF NOT EXISTS idx_interface_ts_sampled_at
    ON interface_ts (sampled_at);
CREATE INDEX IF NOT EXISTS idx_interface_ts_rollups_bucket_start
    ON interface_ts_rollups (bucket_start);
CREATE INDEX IF NOT EXISTS idx_interface_ts_tiers_bucket_start
    ON interface_ts_tiers (tier, bucket_start);
CREATE INDEX IF NOT EXISTS idx_trap_syslog_received
    ON trap_syslog_events (received_at);
CREATE INDEX IF NOT EXISTS idx_trap_syslog_host
    ON trap_syslog_events (host_id, received_at);

-- A user's named searches of Monitoring > Events (migration 0209): filters
-- is the JSON of the event viewer's filters (type, severity, text, range).
CREATE TABLE IF NOT EXISTS event_saved_searches (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    filters         TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, name)
);

-- Core table indexes for common query patterns
CREATE INDEX IF NOT EXISTS idx_jobs_queued_status
    ON jobs (queued_at, status);
CREATE INDEX IF NOT EXISTS idx_hosts_group_id
    ON hosts (group_id);
CREATE INDEX IF NOT EXISTS idx_users_username
    ON users (username);
CREATE INDEX IF NOT EXISTS idx_audit_events_timestamp
    ON audit_events (timestamp);
CREATE INDEX IF NOT EXISTS idx_job_events_job_id
    ON job_events (job_id);
CREATE INDEX IF NOT EXISTS idx_credentials_owner_id
    ON credentials (owner_id);
CREATE INDEX IF NOT EXISTS idx_topology_links_source
    ON topology_links (source_host_id);
CREATE INDEX IF NOT EXISTS idx_secret_variables_name
    ON secret_variables (name);

CREATE TABLE IF NOT EXISTS dashboards (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    owner           TEXT    NOT NULL DEFAULT '',
    is_default      INTEGER NOT NULL DEFAULT 0,
    layout_json     TEXT    NOT NULL DEFAULT '{}',
    variables_json  TEXT    NOT NULL DEFAULT '[]',
    -- Who else may view it (migration 0227): a JSON {"roles", "groups"} rule; '' is nobody.
    shared_with     TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dashboard_panels (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    dashboard_id      INTEGER NOT NULL REFERENCES dashboards(id) ON DELETE CASCADE,
    title             TEXT    NOT NULL DEFAULT '',
    chart_type        TEXT    NOT NULL DEFAULT 'line',
    metric_query_json TEXT    NOT NULL DEFAULT '{}',
    grid_x            INTEGER NOT NULL DEFAULT 0,
    grid_y            INTEGER NOT NULL DEFAULT 0,
    grid_w            INTEGER NOT NULL DEFAULT 6,
    grid_h            INTEGER NOT NULL DEFAULT 4,
    options_json      TEXT    NOT NULL DEFAULT '{}',
    created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_dashboard_panels_dashboard
    ON dashboard_panels (dashboard_id);

CREATE TABLE IF NOT EXISTS availability_transitions (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    entity_type     TEXT    NOT NULL DEFAULT 'host',
    entity_id       TEXT    NOT NULL DEFAULT '',
    old_state       TEXT    NOT NULL DEFAULT 'unknown',
    new_state       TEXT    NOT NULL DEFAULT 'unknown',
    transition_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    poll_id         BIGINT REFERENCES monitoring_polls(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_avail_transitions_host
    ON availability_transitions (host_id, entity_type, transition_at);
-- The newest state per entity (get_down_host_states, get_last_availability_states).
CREATE INDEX IF NOT EXISTS idx_avail_transitions_entity
    ON availability_transitions (host_id, entity_type, entity_id, id);
-- poll_id is ON DELETE SET NULL: poll retention deletes look rows up by it.
CREATE INDEX IF NOT EXISTS idx_avail_transitions_poll
    ON availability_transitions (poll_id);

-- 0222: each change of a host's health state, with its top reason then as JSON
-- (netcontrol/health_history.py, routes/db/host_health.py).
CREATE TABLE IF NOT EXISTS host_health_transitions (
    id               BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id          INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    old_state        TEXT    NOT NULL DEFAULT 'unknown',
    new_state        TEXT    NOT NULL,
    top_reason       TEXT,
    transition_at    TIMESTAMPTZ NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_host_health_host ON host_health_transitions (host_id, id);
CREATE INDEX IF NOT EXISTS idx_host_health_at ON host_health_transitions (transition_at);

CREATE TABLE IF NOT EXISTS device_definitions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    def_key           TEXT NOT NULL UNIQUE,
    title             TEXT NOT NULL,
    device_type       TEXT NOT NULL,
    schema            INTEGER NOT NULL,
    revision          INTEGER NOT NULL,
    body              TEXT NOT NULL,
    enabled           INTEGER NOT NULL DEFAULT 0,
    based_on_revision INTEGER,
    created_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_by        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_oid_profiles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    vendor          TEXT    NOT NULL DEFAULT '',
    device_type     TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    oids_json       TEXT    NOT NULL DEFAULT '[]',
    is_default      INTEGER NOT NULL DEFAULT 0,
    -- Assignment by host or inventory group (JSON lists of ids; [] = none).
    host_ids_json   TEXT    NOT NULL DEFAULT '[]',
    group_ids_json  TEXT    NOT NULL DEFAULT '[]',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Uploaded MIB modules and the objects resolved from them (netcontrol/snmp_mibs.py).
CREATE TABLE IF NOT EXISTS snmp_mibs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    module          TEXT    NOT NULL UNIQUE,
    filename        TEXT    NOT NULL DEFAULT '',
    object_count    INTEGER NOT NULL DEFAULT 0,
    unresolved      TEXT    NOT NULL DEFAULT '',
    uploaded_by     TEXT    NOT NULL DEFAULT '',
    uploaded_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS snmp_mib_objects (
    mib_id          INTEGER NOT NULL REFERENCES snmp_mibs(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    oid             TEXT    NOT NULL,
    kind            TEXT    NOT NULL DEFAULT '',
    syntax          TEXT    NOT NULL DEFAULT '',
    enum_json       TEXT    NOT NULL DEFAULT '{}',
    PRIMARY KEY (mib_id, name)
);
CREATE INDEX IF NOT EXISTS idx_snmp_mib_objects_name ON snmp_mib_objects(name);
CREATE INDEX IF NOT EXISTS idx_snmp_mib_objects_oid ON snmp_mib_objects(oid);

-- User-defined polls of a JSON endpoint (netcontrol/rest_pollers.py); the
-- secret header value is encrypted (secret_enc).
CREATE TABLE IF NOT EXISTS rest_pollers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    url             TEXT    NOT NULL,
    auth_header     TEXT    NOT NULL DEFAULT 'Authorization',
    secret_enc      TEXT    NOT NULL DEFAULT '',
    verify_tls      INTEGER NOT NULL DEFAULT 1,
    timeout_seconds INTEGER NOT NULL DEFAULT 10,
    entries_json    TEXT    NOT NULL DEFAULT '[]',
    host_ids_json   TEXT    NOT NULL DEFAULT '[]',
    group_ids_json  TEXT    NOT NULL DEFAULT '[]',
    description     TEXT    NOT NULL DEFAULT '',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- The latest value of each custom OID (and table row) per host, text ones too.
CREATE TABLE IF NOT EXISTS custom_oid_values (
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    metric          TEXT    NOT NULL,
    row_label       TEXT    NOT NULL DEFAULT '',
    label           TEXT    NOT NULL DEFAULT '',
    num_value       DOUBLE PRECISION DEFAULT NULL,
    text_value      TEXT    DEFAULT NULL,
    read_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (host_id, metric, row_label)
);

CREATE TABLE IF NOT EXISTS report_definitions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    report_type     TEXT    NOT NULL DEFAULT 'availability',
    parameters_json TEXT    NOT NULL DEFAULT '{}',
    schedule        TEXT    NOT NULL DEFAULT '',
    last_run_at     TEXT    DEFAULT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS report_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id       INTEGER REFERENCES report_definitions(id) ON DELETE CASCADE,
    report_type     TEXT    NOT NULL DEFAULT 'availability',
    parameters_json TEXT    NOT NULL DEFAULT '{}',
    status          TEXT    NOT NULL DEFAULT 'running',
    result_json     TEXT    NOT NULL DEFAULT '{}',
    row_count       INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    completed_at    TEXT    DEFAULT NULL,
    delivery_status TEXT    NOT NULL DEFAULT '',
    delivery_channel TEXT   NOT NULL DEFAULT '',
    delivery_error  TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS report_artifacts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES report_runs(id) ON DELETE CASCADE,
    report_id       INTEGER REFERENCES report_definitions(id) ON DELETE SET NULL,
    artifact_type   TEXT    NOT NULL DEFAULT 'csv',
    file_name       TEXT    NOT NULL DEFAULT '',
    media_type      TEXT    NOT NULL DEFAULT 'text/plain',
    content_text    TEXT    NOT NULL DEFAULT '',
    content_blob    BLOB,
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_report_artifacts_run
    ON report_artifacts (run_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_report_artifacts_report
    ON report_artifacts (report_id, created_at DESC);

-- ── Cacti-parity: Graph Templates ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS graph_templates (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    graph_type      TEXT    NOT NULL DEFAULT 'line',
    category        TEXT    NOT NULL DEFAULT 'system',
    scope           TEXT    NOT NULL DEFAULT 'device',
    title_format    TEXT    NOT NULL DEFAULT '',
    y_axis_label    TEXT    NOT NULL DEFAULT '',
    y_min           REAL    DEFAULT NULL,
    y_max           REAL    DEFAULT NULL,
    stacked         INTEGER NOT NULL DEFAULT 0,
    area_fill       INTEGER NOT NULL DEFAULT 1,
    grid_w          INTEGER NOT NULL DEFAULT 6,
    grid_h          INTEGER NOT NULL DEFAULT 4,
    options_json    TEXT    NOT NULL DEFAULT '{}',
    built_in        INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS graph_template_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id     INTEGER NOT NULL REFERENCES graph_templates(id) ON DELETE CASCADE,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    metric_name     TEXT    NOT NULL DEFAULT '',
    label           TEXT    NOT NULL DEFAULT '',
    color           TEXT    NOT NULL DEFAULT '',
    line_type       TEXT    NOT NULL DEFAULT 'area',
    cdef_expression TEXT    NOT NULL DEFAULT '',
    consolidation   TEXT    NOT NULL DEFAULT 'avg',
    transform       TEXT    NOT NULL DEFAULT '',
    legend_format   TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_gti_template ON graph_template_items(template_id);

-- ── Cacti-parity: Host Templates ───────────────────────────────────────────

CREATE TABLE IF NOT EXISTS host_templates (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    device_types    TEXT    NOT NULL DEFAULT '[]',
    auto_apply      INTEGER NOT NULL DEFAULT 1,
    poll_interval   INTEGER DEFAULT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(name)
);

CREATE TABLE IF NOT EXISTS host_template_graph_links (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    host_template_id    INTEGER NOT NULL REFERENCES host_templates(id) ON DELETE CASCADE,
    graph_template_id   INTEGER NOT NULL REFERENCES graph_templates(id) ON DELETE CASCADE,
    UNIQUE(host_template_id, graph_template_id)
);

-- ── Cacti-parity: Host Graphs (instances of graph templates applied to devices)

CREATE TABLE IF NOT EXISTS host_graphs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    graph_template_id INTEGER NOT NULL REFERENCES graph_templates(id) ON DELETE CASCADE,
    title           TEXT    NOT NULL DEFAULT '',
    instance_key    TEXT    NOT NULL DEFAULT '',
    instance_label  TEXT    NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    pinned          INTEGER NOT NULL DEFAULT 0,
    options_json    TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, graph_template_id, instance_key)
);
CREATE INDEX IF NOT EXISTS idx_hg_host ON host_graphs(host_id);
CREATE INDEX IF NOT EXISTS idx_hg_template ON host_graphs(graph_template_id);

-- ── Cacti-parity: Graph Trees (hierarchical navigation) ────────────────────

CREATE TABLE IF NOT EXISTS graph_trees (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    sort_order      INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(name)
);

CREATE TABLE IF NOT EXISTS graph_tree_nodes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tree_id         INTEGER NOT NULL REFERENCES graph_trees(id) ON DELETE CASCADE,
    parent_node_id  INTEGER DEFAULT NULL REFERENCES graph_tree_nodes(id) ON DELETE CASCADE,
    node_type       TEXT    NOT NULL DEFAULT 'header',
    title           TEXT    NOT NULL DEFAULT '',
    sort_order      INTEGER NOT NULL DEFAULT 0,
    host_id         INTEGER DEFAULT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    group_id        INTEGER DEFAULT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    graph_id        INTEGER DEFAULT NULL REFERENCES host_graphs(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_gtn_tree ON graph_tree_nodes(tree_id);
CREATE INDEX IF NOT EXISTS idx_gtn_parent ON graph_tree_nodes(parent_node_id);

-- ── Cacti-parity: Data Source Profiles (per-device poll config) ────────────

CREATE TABLE IF NOT EXISTS data_source_profiles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    profile_name    TEXT    NOT NULL DEFAULT 'default',
    poll_interval   INTEGER NOT NULL DEFAULT 300,
    oids_json       TEXT    NOT NULL DEFAULT '[]',
    enabled         INTEGER NOT NULL DEFAULT 1,
    last_polled_at  TEXT    DEFAULT NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, profile_name)
);
CREATE INDEX IF NOT EXISTS idx_dsp_host ON data_source_profiles(host_id);

-- ── SNMP Data Sources (auto-discovered independent data sources) ──────────

CREATE TABLE IF NOT EXISTS snmp_data_sources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL DEFAULT '',
    ds_type         TEXT    NOT NULL DEFAULT 'interface',
    table_oid       TEXT    NOT NULL DEFAULT '',
    index_oid       TEXT    NOT NULL DEFAULT '',
    instance_key    TEXT    NOT NULL DEFAULT '',
    instance_label  TEXT    NOT NULL DEFAULT '',
    oids_json       TEXT    NOT NULL DEFAULT '[]',
    poll_interval   INTEGER NOT NULL DEFAULT 300,
    enabled         INTEGER NOT NULL DEFAULT 1,
    last_polled_at  TEXT    DEFAULT NULL,
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, ds_type, instance_key)
);
CREATE INDEX IF NOT EXISTS idx_snmp_ds_host ON snmp_data_sources(host_id);
CREATE INDEX IF NOT EXISTS idx_snmp_ds_type ON snmp_data_sources(host_id, ds_type);

-- ── CDEF Definitions (calculated data sources) ───────────────────────────

CREATE TABLE IF NOT EXISTS cdef_definitions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL UNIQUE,
    description     TEXT    NOT NULL DEFAULT '',
    expression      TEXT    NOT NULL DEFAULT '',
    built_in        INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ── MAC/ARP Tracking ─────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS mac_address_table (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    mac_address     TEXT    NOT NULL,
    vlan            INTEGER DEFAULT 0,
    port_name       TEXT    NOT NULL DEFAULT '',
    port_index      INTEGER DEFAULT 0,
    ip_address      TEXT    DEFAULT '',
    entry_type      TEXT    NOT NULL DEFAULT 'dynamic',
    first_seen      TEXT    NOT NULL DEFAULT (datetime('now')),
    last_seen       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, mac_address, vlan)
);
CREATE INDEX IF NOT EXISTS idx_mac_table_mac ON mac_address_table(mac_address);
CREATE INDEX IF NOT EXISTS idx_mac_table_port ON mac_address_table(host_id, port_name);
CREATE INDEX IF NOT EXISTS idx_mac_table_ip ON mac_address_table(ip_address);

CREATE TABLE IF NOT EXISTS arp_table (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    ip_address      TEXT    NOT NULL,
    mac_address     TEXT    NOT NULL,
    interface_name  TEXT    NOT NULL DEFAULT '',
    vrf             TEXT    NOT NULL DEFAULT '',
    first_seen      TEXT    NOT NULL DEFAULT (datetime('now')),
    last_seen       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, ip_address, vrf)
);
CREATE INDEX IF NOT EXISTS idx_arp_table_ip ON arp_table(ip_address);
CREATE INDEX IF NOT EXISTS idx_arp_table_mac ON arp_table(mac_address);

CREATE TABLE IF NOT EXISTS mac_tracking_history (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    mac_address     TEXT    NOT NULL,
    ip_address      TEXT    DEFAULT '',
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    port_name       TEXT    NOT NULL DEFAULT '',
    vlan            INTEGER DEFAULT 0,
    seen_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mac_history_mac ON mac_tracking_history(mac_address, seen_at);
CREATE INDEX IF NOT EXISTS idx_mac_history_host_mac ON mac_tracking_history(host_id, mac_address, id);
CREATE INDEX IF NOT EXISTS idx_mac_history_seen_at ON mac_tracking_history(seen_at);

-- ── MAC move events (drift-style change tracking) ────────────────────────
-- One row per detected MAC relocation -- the switch, port, VLAN or IP
-- binding changed from the MAC's last-known location. Only written on
-- change, not every poll. Operators acknowledge events and the lifecycle
-- timeline lives in mac_move_event_history.

CREATE TABLE IF NOT EXISTS mac_move_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    mac_address     TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'open',
    change_kind     TEXT    NOT NULL DEFAULT '',
    from_host_id    INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    from_port       TEXT    NOT NULL DEFAULT '',
    from_vlan       INTEGER DEFAULT 0,
    from_ip         TEXT    NOT NULL DEFAULT '',
    to_host_id      INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    to_port         TEXT    NOT NULL DEFAULT '',
    to_vlan         INTEGER DEFAULT 0,
    to_ip           TEXT    NOT NULL DEFAULT '',
    detected_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    acknowledged_at TEXT,
    acknowledged_by TEXT    DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mac_move_events_mac ON mac_move_events(mac_address, detected_at);
CREATE INDEX IF NOT EXISTS idx_mac_move_events_status ON mac_move_events(status, detected_at);

CREATE TABLE IF NOT EXISTS mac_move_event_history (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    event_id        BIGINT NOT NULL REFERENCES mac_move_events(id) ON DELETE CASCADE,
    mac_address     TEXT    NOT NULL,
    action          TEXT    NOT NULL DEFAULT '',
    from_status     TEXT    NOT NULL DEFAULT '',
    to_status       TEXT    NOT NULL DEFAULT '',
    actor           TEXT    NOT NULL DEFAULT '',
    details         TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mac_move_event_history_event_created
ON mac_move_event_history(event_id, created_at DESC);

-- ── NetFlow / sFlow / IPFIX ──────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS flow_records (
    -- BIGINT (migration 0144): the key takes a value per record ever stored;
    -- byte and packet counts, 4-byte AS numbers and interface indexes are
    -- unsigned 32-bit or wider on the wire, past int4.
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    exporter_ip     TEXT    NOT NULL,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    flow_type       TEXT    NOT NULL DEFAULT 'netflow',
    src_ip          TEXT    NOT NULL DEFAULT '',
    dst_ip          TEXT    NOT NULL DEFAULT '',
    src_port        INTEGER DEFAULT 0,
    dst_port        INTEGER DEFAULT 0,
    protocol        INTEGER DEFAULT 0,
    bytes           BIGINT  DEFAULT 0,
    packets         BIGINT  DEFAULT 0,
    src_as          BIGINT  DEFAULT 0,
    dst_as          BIGINT  DEFAULT 0,
    input_if        BIGINT  DEFAULT 0,
    output_if       BIGINT  DEFAULT 0,
    tos             INTEGER DEFAULT 0,
    tcp_flags       INTEGER DEFAULT 0,
    start_time      TEXT    NOT NULL DEFAULT (datetime('now')),
    end_time        TEXT    NOT NULL DEFAULT (datetime('now')),
    received_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    -- The exporter's application ID (IPFIX / NetFlow v9 element 95) as
    -- '<engine>:<selector>', '' when the record carries none (migration 0211).
    application_id  TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_flow_received ON flow_records(received_at);
CREATE INDEX IF NOT EXISTS idx_flow_exporter ON flow_records(exporter_ip, received_at);
CREATE INDEX IF NOT EXISTS idx_flow_records_flow_type_received ON flow_records(flow_type, received_at);
CREATE INDEX IF NOT EXISTS idx_flow_host_received ON flow_records(host_id, received_at);

CREATE TABLE IF NOT EXISTS flow_summaries (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    summary_type    TEXT    NOT NULL DEFAULT 'top_talkers',
    time_window     TEXT    NOT NULL DEFAULT 'hourly',
    period_start    TEXT    NOT NULL,
    period_end      TEXT    NOT NULL,
    data_json       TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_flow_summary_lookup ON flow_summaries(host_id, summary_type, period_start);

CREATE TABLE IF NOT EXISTS flow_exporters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    exporter_ip     TEXT    NOT NULL,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    flow_type       TEXT    NOT NULL DEFAULT 'netflow',
    -- BIGINT (migration 0145): a lifetime count, and an unsigned 32-bit wire value.
    packets_received BIGINT NOT NULL DEFAULT 0,
    sampling_rate   BIGINT  NOT NULL DEFAULT 0,
    first_seen      TEXT    NOT NULL DEFAULT (datetime('now')),
    last_seen       TEXT    NOT NULL DEFAULT (datetime('now')),
    last_record_at  TEXT,
    UNIQUE(exporter_ip, flow_type)
);
CREATE INDEX IF NOT EXISTS idx_flow_exporters_host ON flow_exporters(host_id);

-- Application names an exporter sent in its options data (element 95 with
-- 96 name and 94 description), and the names users define for a protocol
-- and port range (migration 0211).
CREATE TABLE IF NOT EXISTS flow_applications (
    exporter_ip     TEXT    NOT NULL,
    application_id  TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (exporter_ip, application_id)
);
CREATE INDEX IF NOT EXISTS idx_flow_applications_id ON flow_applications(application_id);

CREATE TABLE IF NOT EXISTS flow_app_definitions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    protocol        INTEGER NOT NULL DEFAULT 0,
    port_low        INTEGER NOT NULL DEFAULT 0,
    port_high       INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Hourly flow summaries (migration 0211): per exporter and hour, the top
-- groups of each view (dim), so the views reach past the raw records.
-- key1/key2 hold addresses or the application ID, num1/num2 the port,
-- protocol, interface index, DSCP or AS number of the view.
CREATE TABLE IF NOT EXISTS flow_hourly (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    hour            TEXT    NOT NULL,
    exporter_ip     TEXT    NOT NULL,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    dim             TEXT    NOT NULL,
    key1            TEXT    NOT NULL DEFAULT '',
    key2            TEXT    NOT NULL DEFAULT '',
    num1            BIGINT  NOT NULL DEFAULT 0,
    num2            BIGINT  NOT NULL DEFAULT 0,
    bytes           BIGINT  NOT NULL DEFAULT 0,
    packets         BIGINT  NOT NULL DEFAULT 0,
    flows           BIGINT  NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_flow_hourly_dim_hour ON flow_hourly(dim, hour);
CREATE INDEX IF NOT EXISTS idx_flow_hourly_hour ON flow_hourly(hour);

-- Threshold alerts on flow traffic (migration 0211): a talker (address),
-- an application (its key) or an exporter's interface over a window.
CREATE TABLE IF NOT EXISTS flow_alert_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    kind            TEXT    NOT NULL,
    match_value     TEXT    NOT NULL DEFAULT '',
    match_label     TEXT    NOT NULL DEFAULT '',
    direction       TEXT    NOT NULL DEFAULT 'any',
    host_id         INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    if_index        BIGINT,
    threshold_mbps  REAL    NOT NULL,
    window_minutes  INTEGER NOT NULL DEFAULT 5,
    severity        TEXT    NOT NULL DEFAULT 'warning',
    enabled         INTEGER NOT NULL DEFAULT 1,
    channel_ids     TEXT    NOT NULL DEFAULT '',
    last_mbps       REAL,
    last_evaluated_at TEXT,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ── Metric Baselines (statistical learning) ──────────────────────────────

CREATE TABLE IF NOT EXISTS metric_baselines (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    metric_name     TEXT    NOT NULL,
    labels_json     TEXT    NOT NULL DEFAULT '{}',
    day_of_week     INTEGER NOT NULL DEFAULT -1,
    hour_of_day     INTEGER NOT NULL DEFAULT -1,
    baseline_avg    REAL    NOT NULL DEFAULT 0,
    baseline_stddev REAL    NOT NULL DEFAULT 0,
    baseline_min    REAL    NOT NULL DEFAULT 0,
    baseline_max    REAL    NOT NULL DEFAULT 0,
    baseline_p95    REAL    NOT NULL DEFAULT 0,
    sample_count    INTEGER NOT NULL DEFAULT 0,
    learning_window_days INTEGER NOT NULL DEFAULT 14,
    last_computed   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(host_id, metric_name, labels_json, day_of_week, hour_of_day)
);
CREATE INDEX IF NOT EXISTS idx_baselines_lookup ON metric_baselines(host_id, metric_name, day_of_week, hour_of_day);

CREATE TABLE IF NOT EXISTS baseline_alert_rules (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL DEFAULT '',
    description         TEXT    NOT NULL DEFAULT '',
    metric_name         TEXT    NOT NULL DEFAULT '',
    host_id             INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
    group_id            INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
    sensitivity         REAL    NOT NULL DEFAULT 2.0,
    min_samples         INTEGER NOT NULL DEFAULT 100,
    learning_days       INTEGER NOT NULL DEFAULT 14,
    enabled             INTEGER NOT NULL DEFAULT 1,
    severity            TEXT    NOT NULL DEFAULT 'warning',
    cooldown_minutes    INTEGER NOT NULL DEFAULT 30,
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ── IOS-XE Upgrade System ──────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS upgrade_images (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT    NOT NULL UNIQUE,
    original_name   TEXT    NOT NULL DEFAULT '',
    file_size       INTEGER NOT NULL DEFAULT 0,
    md5_hash        TEXT    NOT NULL DEFAULT '',
    sha512_hash     TEXT    NOT NULL DEFAULT '',
    sha256_hash     TEXT    NOT NULL DEFAULT '',
    model_pattern   TEXT    NOT NULL DEFAULT '',
    version         TEXT    NOT NULL DEFAULT '',
    platform        TEXT    NOT NULL DEFAULT 'iosxe',
    notes           TEXT    NOT NULL DEFAULT '',
    uploaded_by     TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS upgrade_campaigns (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'created',
    image_map       TEXT    NOT NULL DEFAULT '{}',
    options         TEXT    NOT NULL DEFAULT '{}',
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    scheduled_at    TEXT
);

CREATE TABLE IF NOT EXISTS upgrade_devices (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id     INTEGER NOT NULL REFERENCES upgrade_campaigns(id) ON DELETE CASCADE,
    host_id         INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    ip_address      TEXT    NOT NULL,
    hostname        TEXT    NOT NULL DEFAULT '',
    model           TEXT    NOT NULL DEFAULT '',
    current_version TEXT    NOT NULL DEFAULT '',
    target_image    TEXT    NOT NULL DEFAULT '',
    phase           TEXT    NOT NULL DEFAULT 'pending',
    phase_detail    TEXT    NOT NULL DEFAULT '',
    health_status   TEXT    NOT NULL DEFAULT '',
    boot_mode       TEXT    NOT NULL DEFAULT '',
    prestage_status TEXT    NOT NULL DEFAULT 'pending',
    transfer_status TEXT    NOT NULL DEFAULT 'pending',
    activate_status TEXT    NOT NULL DEFAULT 'pending',
    verify_status   TEXT    NOT NULL DEFAULT 'pending',
    cpld_status     TEXT    NOT NULL DEFAULT 'pending',
    epld_status     TEXT    NOT NULL DEFAULT 'pending',
    epld_state      TEXT    NOT NULL DEFAULT '{}',
    error_message   TEXT    NOT NULL DEFAULT '',
    state_verdict   TEXT    NOT NULL DEFAULT '',
    state_reasons   TEXT    NOT NULL DEFAULT '[]',
    commit_deadline TEXT,
    held_at         TEXT,
    commit_override_by     TEXT NOT NULL DEFAULT '',
    commit_override_reason TEXT NOT NULL DEFAULT '',
    pair_key        TEXT    NOT NULL DEFAULT '',
    pair_state      TEXT    NOT NULL DEFAULT '',
    previous_image  TEXT    NOT NULL DEFAULT '',
    previous_boot   TEXT    NOT NULL DEFAULT '',
    previous_boot_sha512 TEXT NOT NULL DEFAULT '',
    restart_note    TEXT    NOT NULL DEFAULT '',
    stack_members   INTEGER NOT NULL DEFAULT 0,
    scp_server_enabled INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT,
    completed_at    TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(campaign_id, ip_address)
);

CREATE TABLE IF NOT EXISTS upgrade_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    campaign_id     INTEGER NOT NULL REFERENCES upgrade_campaigns(id) ON DELETE CASCADE,
    device_id       INTEGER REFERENCES upgrade_devices(id) ON DELETE CASCADE,
    level           TEXT    NOT NULL DEFAULT 'info',
    message         TEXT    NOT NULL DEFAULT '',
    host            TEXT    NOT NULL DEFAULT '',
    timestamp       TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS upgrade_operations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id     INTEGER NOT NULL REFERENCES upgrade_campaigns(id) ON DELETE CASCADE,
    phase           TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT 'pending',
    requested_by    TEXT    NOT NULL DEFAULT '',
    device_count    INTEGER NOT NULL DEFAULT 0,
    succeeded       INTEGER NOT NULL DEFAULT 0,
    failed          INTEGER NOT NULL DEFAULT 0,
    cancelled       INTEGER NOT NULL DEFAULT 0,
    scheduled_at    TEXT,
    started_at      TEXT,
    completed_at    TEXT,
    error_message   TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_upgrade_operations_campaign_created
    ON upgrade_operations(campaign_id, created_at DESC);

-- ── Missing FK indexes for join performance ──────────────────────────────
CREATE INDEX IF NOT EXISTS idx_compliance_assign_profile
    ON compliance_profile_assignments (profile_id);
CREATE INDEX IF NOT EXISTS idx_compliance_assign_group
    ON compliance_profile_assignments (group_id);
CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_rule
    ON monitoring_alerts (rule_id);
CREATE INDEX IF NOT EXISTS idx_monitoring_alerts_poll
    ON monitoring_alerts (poll_id);
CREATE INDEX IF NOT EXISTS idx_deployment_checks_deploy
    ON deployment_checkpoints (deployment_id);
CREATE INDEX IF NOT EXISTS idx_user_group_member_user
    ON user_group_memberships (user_id);
CREATE INDEX IF NOT EXISTS idx_user_group_member_group
    ON user_group_memberships (group_id);
CREATE INDEX IF NOT EXISTS idx_topology_links_target
    ON topology_links (target_host_id);
CREATE INDEX IF NOT EXISTS idx_access_group_features_group
    ON access_group_features (group_id);

-- ════════════════════════════════════════════════════════════════════════════
-- v1.0.0 baseline tables originally added by migrations 0008-0032.
-- Folded into SCHEMA so a fresh deploy creates them all in one shot. The
-- migration runner records 1-32 as applied on first boot, and new schema
-- work starts at migration 0033+.
-- ════════════════════════════════════════════════════════════════════════════

-- 0008: interface error tracking
CREATE TABLE IF NOT EXISTS interface_error_stats (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index            INTEGER NOT NULL,
    if_name             TEXT    NOT NULL DEFAULT '',
    in_errors           INTEGER DEFAULT 0,
    out_errors          INTEGER DEFAULT 0,
    in_discards         INTEGER DEFAULT 0,
    out_discards        INTEGER DEFAULT 0,
    prev_in_errors      INTEGER DEFAULT 0,
    prev_out_errors     INTEGER DEFAULT 0,
    prev_in_discards    INTEGER DEFAULT 0,
    prev_out_discards   INTEGER DEFAULT 0,
    polled_at           TEXT    NOT NULL DEFAULT (datetime('now')),
    prev_polled_at      TEXT    DEFAULT NULL,
    -- The CRC / FCS errors (EtherLike-MIB) and the broadcast and multicast
    -- packets (64-bit IF-MIB counters), migration 0210: NULL when the
    -- device did not return the counter (no rate is taken then).
    in_crc_errors       BIGINT  DEFAULT NULL,
    in_broadcast_pkts   BIGINT  DEFAULT NULL,
    out_broadcast_pkts  BIGINT  DEFAULT NULL,
    in_multicast_pkts   BIGINT  DEFAULT NULL,
    out_multicast_pkts  BIGINT  DEFAULT NULL,
    prev_in_crc_errors      BIGINT DEFAULT NULL,
    prev_in_broadcast_pkts  BIGINT DEFAULT NULL,
    prev_out_broadcast_pkts BIGINT DEFAULT NULL,
    prev_in_multicast_pkts  BIGINT DEFAULT NULL,
    prev_out_multicast_pkts BIGINT DEFAULT NULL,
    UNIQUE(host_id, if_index)
);
CREATE INDEX IF NOT EXISTS idx_interface_error_stats_host
    ON interface_error_stats (host_id, if_index);

CREATE TABLE IF NOT EXISTS interface_error_events (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index            INTEGER NOT NULL,
    if_name             TEXT    NOT NULL DEFAULT '',
    event_type          TEXT    NOT NULL DEFAULT 'spike',
    metric_name         TEXT    NOT NULL DEFAULT '',
    severity            TEXT    NOT NULL DEFAULT 'warning',
    current_rate        REAL    DEFAULT 0,
    baseline_rate       REAL    DEFAULT 0,
    spike_factor        REAL    DEFAULT 0,
    root_cause_hint     TEXT    NOT NULL DEFAULT '',
    root_cause_category TEXT    NOT NULL DEFAULT 'unknown',
    correlation_details TEXT    NOT NULL DEFAULT '{}',
    acknowledged        INTEGER NOT NULL DEFAULT 0,
    acknowledged_by     TEXT    DEFAULT NULL,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    resolved_at         TEXT    DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS idx_interface_error_events_host
    ON interface_error_events (host_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_interface_error_events_unresolved
    ON interface_error_events (resolved_at, severity);
CREATE INDEX IF NOT EXISTS idx_interface_error_events_created
    ON interface_error_events (created_at);

-- 0009: bandwidth billing
CREATE TABLE IF NOT EXISTS billing_circuits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    customer        TEXT    NOT NULL DEFAULT '',
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    if_index        INTEGER NOT NULL,
    if_name         TEXT    NOT NULL DEFAULT '',
    commit_rate_bps REAL    NOT NULL DEFAULT 0,
    burst_limit_bps REAL    NOT NULL DEFAULT 0,
    billing_day     INTEGER NOT NULL DEFAULT 1,
    billing_cycle   TEXT    NOT NULL DEFAULT 'monthly',
    cost_per_mbps   REAL    NOT NULL DEFAULT 0,
    currency        TEXT    NOT NULL DEFAULT 'USD',
    overage_enabled INTEGER NOT NULL DEFAULT 1,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_billing_circuits_host
    ON billing_circuits (host_id, if_index);
CREATE INDEX IF NOT EXISTS idx_billing_circuits_customer
    ON billing_circuits (customer);

CREATE TABLE IF NOT EXISTS billing_periods (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    circuit_id      INTEGER NOT NULL REFERENCES billing_circuits(id) ON DELETE CASCADE,
    period_start    TEXT    NOT NULL,
    period_end      TEXT    NOT NULL,
    total_samples   INTEGER NOT NULL DEFAULT 0,
    p95_in_bps      REAL    NOT NULL DEFAULT 0,
    p95_out_bps     REAL    NOT NULL DEFAULT 0,
    p95_billing_bps REAL    NOT NULL DEFAULT 0,
    max_in_bps      REAL    NOT NULL DEFAULT 0,
    max_out_bps     REAL    NOT NULL DEFAULT 0,
    avg_in_bps      REAL    NOT NULL DEFAULT 0,
    avg_out_bps     REAL    NOT NULL DEFAULT 0,
    commit_rate_bps REAL    NOT NULL DEFAULT 0,
    overage_bps     REAL    NOT NULL DEFAULT 0,
    overage_cost    REAL    NOT NULL DEFAULT 0,
    total_cost      REAL    NOT NULL DEFAULT 0,
    status          TEXT    NOT NULL DEFAULT 'generated',
    generated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    -- 0147: when the interface's stored samples began after period_start,
    -- the time they began (the figures cover the period from there); else ''.
    partial_from    TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_billing_periods_circuit
    ON billing_periods (circuit_id, period_start);

-- 0011: cloud visibility
CREATE TABLE IF NOT EXISTS cloud_accounts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT    NOT NULL,
    name                TEXT    NOT NULL,
    account_identifier  TEXT    NOT NULL DEFAULT '',
    region_scope        TEXT    NOT NULL DEFAULT '',
    auth_type           TEXT    NOT NULL DEFAULT 'manual',
    auth_config_json    TEXT    NOT NULL DEFAULT '{}',
    notes               TEXT    NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    last_sync_at        TEXT,
    last_sync_status    TEXT    NOT NULL DEFAULT 'never',
    last_sync_message   TEXT    NOT NULL DEFAULT '',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_cloud_accounts_provider_enabled
    ON cloud_accounts (provider, enabled);

CREATE TABLE IF NOT EXISTS cloud_resources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    provider        TEXT    NOT NULL,
    resource_uid    TEXT    NOT NULL,
    resource_type   TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    region          TEXT    NOT NULL DEFAULT '',
    cidr            TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT '',
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(account_id, resource_uid)
);
CREATE INDEX IF NOT EXISTS idx_cloud_resources_account_type
    ON cloud_resources (account_id, resource_type);

CREATE TABLE IF NOT EXISTS cloud_connections (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    provider            TEXT    NOT NULL,
    source_resource_uid TEXT    NOT NULL,
    target_resource_uid TEXT    NOT NULL,
    connection_type     TEXT    NOT NULL DEFAULT 'peering',
    state               TEXT    NOT NULL DEFAULT '',
    metadata_json       TEXT    NOT NULL DEFAULT '{}',
    discovered_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(account_id, source_resource_uid, target_resource_uid, connection_type)
);
CREATE INDEX IF NOT EXISTS idx_cloud_connections_account
    ON cloud_connections (account_id, source_resource_uid, target_resource_uid);

CREATE TABLE IF NOT EXISTS cloud_hybrid_links (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    provider            TEXT    NOT NULL,
    host_id             INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    host_label          TEXT    NOT NULL DEFAULT '',
    cloud_resource_uid  TEXT    NOT NULL,
    connection_type     TEXT    NOT NULL DEFAULT 'vpn',
    state               TEXT    NOT NULL DEFAULT '',
    metadata_json       TEXT    NOT NULL DEFAULT '{}',
    discovered_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_hybrid_links_unique
    ON cloud_hybrid_links (account_id, host_id, cloud_resource_uid, connection_type);
CREATE INDEX IF NOT EXISTS idx_cloud_hybrid_links_account
    ON cloud_hybrid_links (account_id, host_id, cloud_resource_uid);

-- 0012: cloud flow sync cursors
CREATE TABLE IF NOT EXISTS cloud_flow_sync_cursors (
    account_id      INTEGER PRIMARY KEY REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    last_pull_end   TEXT    NOT NULL DEFAULT '',
    extra_json      TEXT    NOT NULL DEFAULT '{}',
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0014: federation
CREATE TABLE IF NOT EXISTS federation_peers (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL,
    url                 TEXT    NOT NULL,
    api_token_enc       TEXT    NOT NULL DEFAULT '',
    description         TEXT    NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    last_sync_at        TEXT,
    last_sync_status    TEXT    NOT NULL DEFAULT 'never',
    last_sync_message   TEXT    NOT NULL DEFAULT '',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT
);

CREATE TABLE IF NOT EXISTS federation_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    peer_id     INTEGER NOT NULL REFERENCES federation_peers(id) ON DELETE CASCADE,
    category    TEXT    NOT NULL,
    data_json   TEXT    NOT NULL DEFAULT '{}',
    captured_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0015: cloud traffic metrics
CREATE TABLE IF NOT EXISTS cloud_traffic_metrics (
    id                  BIGINT PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    provider            TEXT    NOT NULL,
    metric_name         TEXT    NOT NULL,
    metric_namespace    TEXT    NOT NULL DEFAULT '',
    resource_uid        TEXT    NOT NULL DEFAULT '',
    direction           TEXT    NOT NULL DEFAULT '',
    statistic           TEXT    NOT NULL DEFAULT '',
    unit                TEXT    NOT NULL DEFAULT '',
    metric_value        REAL    NOT NULL DEFAULT 0,
    interval_start      TEXT    NOT NULL,
    interval_end        TEXT    NOT NULL,
    metadata_json       TEXT    NOT NULL DEFAULT '{}',
    source              TEXT    NOT NULL DEFAULT 'api',
    ingested_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_cloud_traffic_metrics_lookup
    ON cloud_traffic_metrics (account_id, provider, metric_name, interval_end);
CREATE INDEX IF NOT EXISTS idx_cloud_traffic_metrics_resource
    ON cloud_traffic_metrics (resource_uid, interval_end);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_traffic_metrics_sample_identity
    ON cloud_traffic_metrics (account_id, metric_name, resource_uid, statistic, interval_start);

-- 0016: cloud traffic metric sync cursors
CREATE TABLE IF NOT EXISTS cloud_traffic_metric_sync_cursors (
    account_id      INTEGER PRIMARY KEY REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    last_pull_end   TEXT    NOT NULL DEFAULT '',
    extra_json      TEXT    NOT NULL DEFAULT '{}',
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0017: cloud policy rules
CREATE TABLE IF NOT EXISTS cloud_policy_rules (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              INTEGER NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    provider                TEXT    NOT NULL,
    resource_uid            TEXT    NOT NULL,
    rule_uid                TEXT    NOT NULL,
    rule_name               TEXT    NOT NULL DEFAULT '',
    direction               TEXT    NOT NULL DEFAULT '',
    action                  TEXT    NOT NULL DEFAULT '',
    protocol                TEXT    NOT NULL DEFAULT '',
    source_selector         TEXT    NOT NULL DEFAULT '',
    destination_selector    TEXT    NOT NULL DEFAULT '',
    port_expression         TEXT    NOT NULL DEFAULT '',
    priority                INTEGER,
    metadata_json           TEXT    NOT NULL DEFAULT '{}',
    discovered_at           TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(account_id, rule_uid)
);
CREATE INDEX IF NOT EXISTS idx_cloud_policy_rules_account_resource
    ON cloud_policy_rules (account_id, resource_uid);
CREATE INDEX IF NOT EXISTS idx_cloud_policy_rules_provider_action
    ON cloud_policy_rules (provider, action, direction);

-- 0018 + 0019: ipam sources/prefixes/allocations/reservations (with push_enabled from 0019)
CREATE TABLE IF NOT EXISTS ipam_sources (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT    NOT NULL,
    name                TEXT    NOT NULL,
    base_url            TEXT    NOT NULL DEFAULT '',
    auth_type           TEXT    NOT NULL DEFAULT 'token',
    auth_config_enc     TEXT    NOT NULL DEFAULT '',
    sync_scope          TEXT    NOT NULL DEFAULT '',
    notes               TEXT    NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    verify_tls          INTEGER NOT NULL DEFAULT 1,
    push_enabled        INTEGER NOT NULL DEFAULT 0,
    auto_reconcile      INTEGER NOT NULL DEFAULT 0,
    last_sync_at        TEXT,
    last_sync_status    TEXT    NOT NULL DEFAULT 'never',
    last_sync_message   TEXT    NOT NULL DEFAULT '',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_ipam_sources_provider_enabled
    ON ipam_sources (provider, enabled);

CREATE TABLE IF NOT EXISTS ipam_prefixes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       INTEGER NOT NULL REFERENCES ipam_sources(id) ON DELETE CASCADE,
    external_id     TEXT    NOT NULL,
    subnet          TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT '',
    vrf             TEXT    NOT NULL DEFAULT '',
    tenant          TEXT    NOT NULL DEFAULT '',
    site            TEXT    NOT NULL DEFAULT '',
    vlan            TEXT    NOT NULL DEFAULT '',
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source_id, external_id, subnet)
);
CREATE INDEX IF NOT EXISTS idx_ipam_prefixes_source_subnet
    ON ipam_prefixes (source_id, subnet);

-- 0018 + 0025: ipam_allocations (with vrf_name/vlan_id columns inlined from 0025;
-- 0181: an address once per source and VRF)
CREATE TABLE IF NOT EXISTS ipam_allocations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       INTEGER NOT NULL REFERENCES ipam_sources(id) ON DELETE CASCADE,
    prefix_subnet   TEXT    NOT NULL DEFAULT '',
    address         TEXT    NOT NULL,
    dns_name        TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    vrf_name        TEXT    NOT NULL DEFAULT '',
    vlan_id         TEXT    NOT NULL DEFAULT '',
    UNIQUE(source_id, vrf_name, address)
);
CREATE INDEX IF NOT EXISTS idx_ipam_allocations_source_prefix
    ON ipam_allocations (source_id, prefix_subnet, address);

CREATE TABLE IF NOT EXISTS ipam_reservations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subnet      TEXT    NOT NULL,
    start_ip    TEXT    NOT NULL,
    end_ip      TEXT    NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ipam_reservations_subnet
    ON ipam_reservations (subnet, start_ip, end_ip);

-- 0020: geolocation
CREATE TABLE IF NOT EXISTS geo_sites (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    description TEXT    NOT NULL DEFAULT '',
    address     TEXT    NOT NULL DEFAULT '',
    lat         REAL    DEFAULT NULL,
    lng         REAL    DEFAULT NULL,
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS geo_floors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id         INTEGER NOT NULL REFERENCES geo_sites(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    floor_number    INTEGER NOT NULL DEFAULT 0,
    image_filename  TEXT    DEFAULT NULL,
    image_width     INTEGER NOT NULL DEFAULT 1200,
    image_height    INTEGER NOT NULL DEFAULT 800,
    width_m         REAL    DEFAULT NULL,
    height_m        REAL    DEFAULT NULL,
    corners         TEXT    DEFAULT NULL,
    vendor_ref      TEXT    DEFAULT NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(site_id, name)
);
CREATE INDEX IF NOT EXISTS idx_geo_floors_site
    ON geo_floors (site_id);

-- plan_id (0190): the geo_floor_plans row the pin is on, 0 on a floor
-- without plans. One pin per floor, host and plan: a unique index that
-- migration 0190 makes (it needs plan_id on an installed database).
CREATE TABLE IF NOT EXISTS geo_placements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id    INTEGER NOT NULL REFERENCES geo_floors(id) ON DELETE CASCADE,
    host_id     INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    plan_id     INTEGER NOT NULL DEFAULT 0,
    x_pct       REAL    NOT NULL DEFAULT 0.5,
    y_pct       REAL    NOT NULL DEFAULT 0.5,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_geo_placements_floor
    ON geo_placements (floor_id);
CREATE INDEX IF NOT EXISTS idx_geo_placements_host
    ON geo_placements (host_id);

-- 0190: the plans (drawings) of a floor, each with its own image file; the
-- first by (sort_order, id) is the main plan, whose file geo_floors.image_filename
-- mirrors (routes/db/geolocation.py).
CREATE TABLE IF NOT EXISTS geo_floor_plans (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id        INTEGER NOT NULL REFERENCES geo_floors(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    image_filename  TEXT    NOT NULL,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(floor_id, name)
);
CREATE INDEX IF NOT EXISTS idx_geo_floor_plans_floor
    ON geo_floor_plans (floor_id);

-- 0183: AP planner. org_ref names a meraki_orgs row (that table and the
-- foreign key are made by migrations 0064 and 0183).
CREATE TABLE IF NOT EXISTS geo_ap_placements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id        INTEGER NOT NULL REFERENCES geo_floors(id) ON DELETE CASCADE,
    org_ref         INTEGER DEFAULT NULL,
    serial          TEXT    DEFAULT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    model           TEXT    NOT NULL DEFAULT '',
    mac             TEXT    NOT NULL DEFAULT '',
    x_pct           REAL    DEFAULT NULL,
    y_pct           REAL    DEFAULT NULL,
    position_source TEXT    DEFAULT NULL,
    locked          INTEGER NOT NULL DEFAULT 0,
    lat             REAL    DEFAULT NULL,
    lng             REAL    DEFAULT NULL,
    radios          TEXT    NOT NULL DEFAULT '[]',
    observed        TEXT    NOT NULL DEFAULT '[]',
    observed_at     TEXT    DEFAULT NULL,
    rf_profile      TEXT    NOT NULL DEFAULT '',
    notes           TEXT    NOT NULL DEFAULT '',
    needs_review    INTEGER NOT NULL DEFAULT 0,
    vendor_name     TEXT    NOT NULL DEFAULT '',
    vendor_name_kept TEXT   NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(floor_id, serial)
);
CREATE INDEX IF NOT EXISTS idx_geo_ap_placements_floor
    ON geo_ap_placements (floor_id);
CREATE INDEX IF NOT EXISTS idx_geo_ap_placements_serial
    ON geo_ap_placements (serial);

-- 0184: the Meraki networks imported into a site (AP planner Sync and
-- auto-sync). org_ref names a meraki_orgs row (the foreign key is made by
-- migration 0184).
CREATE TABLE IF NOT EXISTS geo_ap_sources (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id           INTEGER NOT NULL REFERENCES geo_sites(id) ON DELETE CASCADE,
    org_ref           INTEGER NOT NULL,
    network_id        TEXT    NOT NULL,
    network_name      TEXT    NOT NULL DEFAULT '',
    fallback_floor_id INTEGER DEFAULT NULL REFERENCES geo_floors(id) ON DELETE SET NULL,
    read_radios       INTEGER NOT NULL DEFAULT 1,
    auto_sync         INTEGER NOT NULL DEFAULT 1,
    last_synced_at    TEXT    DEFAULT NULL,
    last_status       TEXT    NOT NULL DEFAULT '',
    last_message      TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(org_ref, network_id)
);
CREATE INDEX IF NOT EXISTS idx_geo_ap_sources_site
    ON geo_ap_sources (site_id);
-- 0184: the open "access points need a location" alert of a site (a row
-- while it is open; the alert went to the notification channels).
CREATE TABLE IF NOT EXISTS geo_ap_alerts (
    site_id     INTEGER PRIMARY KEY REFERENCES geo_sites(id) ON DELETE CASCADE,
    ap_count    INTEGER NOT NULL DEFAULT 0,
    message     TEXT    NOT NULL DEFAULT '',
    raised_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0023: ipam reconciliation
CREATE TABLE IF NOT EXISTS ipam_reconciliation_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       INTEGER NOT NULL REFERENCES ipam_sources(id) ON DELETE CASCADE,
    started_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    finished_at     TEXT,
    status          TEXT    NOT NULL DEFAULT 'running',
    triggered_by    TEXT    NOT NULL DEFAULT '',
    diff_count      INTEGER NOT NULL DEFAULT 0,
    resolved_count  INTEGER NOT NULL DEFAULT 0,
    message         TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ipam_reconciliation_runs_source
    ON ipam_reconciliation_runs (source_id, started_at DESC);

CREATE TABLE IF NOT EXISTS ipam_reconciliation_diffs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              INTEGER NOT NULL REFERENCES ipam_reconciliation_runs(id) ON DELETE CASCADE,
    source_id           INTEGER NOT NULL REFERENCES ipam_sources(id) ON DELETE CASCADE,
    address             TEXT    NOT NULL,
    drift_type          TEXT    NOT NULL,
    plexus_state_json   TEXT    NOT NULL DEFAULT '{}',
    ipam_state_json     TEXT    NOT NULL DEFAULT '{}',
    resolution          TEXT    NOT NULL DEFAULT '',
    resolved_by         TEXT    NOT NULL DEFAULT '',
    resolved_at         TEXT,
    resolution_message  TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ipam_reconciliation_diffs_open
    ON ipam_reconciliation_diffs (source_id, resolution, address);
CREATE INDEX IF NOT EXISTS idx_ipam_reconciliation_diffs_run
    ON ipam_reconciliation_diffs (run_id);

-- 0024: dhcp
CREATE TABLE IF NOT EXISTS dhcp_servers (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT    NOT NULL,
    name                TEXT    NOT NULL,
    base_url            TEXT    NOT NULL DEFAULT '',
    auth_type           TEXT    NOT NULL DEFAULT 'token',
    auth_config_enc     TEXT    NOT NULL DEFAULT '',
    notes               TEXT    NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    verify_tls          INTEGER NOT NULL DEFAULT 1,
    last_sync_at        TEXT,
    last_sync_status    TEXT    NOT NULL DEFAULT 'never',
    last_sync_message   TEXT    NOT NULL DEFAULT '',
    created_by          TEXT    NOT NULL DEFAULT '',
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT
);

CREATE TABLE IF NOT EXISTS dhcp_scopes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id       INTEGER NOT NULL REFERENCES dhcp_servers(id) ON DELETE CASCADE,
    external_id     TEXT    NOT NULL DEFAULT '',
    subnet          TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    range_start     TEXT    NOT NULL DEFAULT '',
    range_end       TEXT    NOT NULL DEFAULT '',
    total_addresses INTEGER NOT NULL DEFAULT 0,
    used_addresses  INTEGER NOT NULL DEFAULT 0,
    free_addresses  INTEGER NOT NULL DEFAULT 0,
    state           TEXT    NOT NULL DEFAULT '',
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(server_id, subnet, external_id)
);
CREATE INDEX IF NOT EXISTS idx_dhcp_scopes_server_subnet
    ON dhcp_scopes (server_id, subnet);

CREATE TABLE IF NOT EXISTS dhcp_leases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id       INTEGER NOT NULL REFERENCES dhcp_servers(id) ON DELETE CASCADE,
    scope_subnet    TEXT    NOT NULL DEFAULT '',
    address         TEXT    NOT NULL,
    mac_address     TEXT    NOT NULL DEFAULT '',
    hostname        TEXT    NOT NULL DEFAULT '',
    client_id       TEXT    NOT NULL DEFAULT '',
    state           TEXT    NOT NULL DEFAULT '',
    starts_at       TEXT,
    ends_at         TEXT,
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    discovered_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(server_id, address)
);
CREATE INDEX IF NOT EXISTS idx_dhcp_leases_server_address
    ON dhcp_leases (server_id, address);
CREATE INDEX IF NOT EXISTS idx_dhcp_leases_mac
    ON dhcp_leases (mac_address);

-- 0025: vlan/vrf scoping. Column adds inlined into hosts/ipam_allocations above, just indexes here.
CREATE INDEX IF NOT EXISTS idx_hosts_vrf_ip
    ON hosts (vrf_name, ip_address);
CREATE INDEX IF NOT EXISTS idx_ipam_allocations_vrf_addr
    ON ipam_allocations (vrf_name, address);

-- 0026: ipam pending allocations
CREATE TABLE IF NOT EXISTS ipam_pending_allocations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subnet          TEXT    NOT NULL,
    address         TEXT    NOT NULL,
    vrf_name        TEXT    NOT NULL DEFAULT '',
    hostname        TEXT    NOT NULL DEFAULT '',
    description     TEXT    NOT NULL DEFAULT '',
    source_id       INTEGER,
    external_ref    TEXT    NOT NULL DEFAULT '',
    state           TEXT    NOT NULL DEFAULT 'pending',
    expires_at      TEXT    NOT NULL,
    created_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    committed_at    TEXT,
    released_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_ipam_pending_subnet_state
    ON ipam_pending_allocations (subnet, state);
CREATE INDEX IF NOT EXISTS idx_ipam_pending_vrf_address
    ON ipam_pending_allocations (vrf_name, address, state);

-- 0027: ipam history + utilization
CREATE TABLE IF NOT EXISTS ipam_ip_history (
    id          BIGINT PRIMARY KEY AUTOINCREMENT,
    address     TEXT    NOT NULL,
    vrf_name    TEXT    NOT NULL DEFAULT '',
    hostname    TEXT    NOT NULL DEFAULT '',
    source_type TEXT    NOT NULL DEFAULT '',
    source_ref  TEXT    NOT NULL DEFAULT '',
    started_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    ended_at    TEXT,
    recorded_by TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ipam_history_address
    ON ipam_ip_history (address, vrf_name, started_at);
-- Note: the partial-index `WHERE ended_at IS NULL` from migration 0027 is
-- supported in both SQLite (3.8+) and Postgres, so it's safe in shared SCHEMA.
CREATE INDEX IF NOT EXISTS idx_ipam_history_open
    ON ipam_ip_history (address, vrf_name) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS ipam_subnet_utilization (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    subnet          TEXT    NOT NULL,
    vrf_name        TEXT    NOT NULL DEFAULT '',
    -- BIGINT: a /64's counts are clamped to int64, which overflows int4 on Postgres.
    total           BIGINT  NOT NULL DEFAULT 0,
    used            BIGINT  NOT NULL DEFAULT 0,
    reserved        BIGINT  NOT NULL DEFAULT 0,
    pending         BIGINT  NOT NULL DEFAULT 0,
    free            BIGINT  NOT NULL DEFAULT 0,
    utilization_pct REAL    NOT NULL DEFAULT 0,
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ipam_util_subnet_time
    ON ipam_subnet_utilization (subnet, vrf_name, captured_at);
-- 0178: the retention pass and the forecast window select by time alone.
CREATE INDEX IF NOT EXISTS idx_ipam_util_captured
    ON ipam_subnet_utilization (captured_at);

-- 0178: subnet fill alerts (netcontrol/ipam_snapshots.py): the level of each
-- subnet and VRF in alert, kept between snapshot passes; a row goes when
-- the alert resolves.
CREATE TABLE IF NOT EXISTS ipam_subnet_alerts (
    subnet          TEXT    NOT NULL,
    vrf_name        TEXT    NOT NULL DEFAULT '',
    level           TEXT    NOT NULL DEFAULT 'warning',
    reason          TEXT    NOT NULL DEFAULT '',
    in_use_pct      REAL    NOT NULL DEFAULT 0,
    days_to_target  REAL,
    raised_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (subnet, vrf_name)
);

-- 0182: IPAM reach rules (netcontrol/ipam_reach.py, routes/db/ipam_reach.py):
-- whether a range is routed across the network or stays local at a site,
-- for the sources that do not report it. site_key '' is every site.
CREATE TABLE IF NOT EXISTS ipam_reach_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subnet          TEXT    NOT NULL,
    site_key        TEXT    NOT NULL DEFAULT '',
    site_label      TEXT    NOT NULL DEFAULT '',
    reach           TEXT    NOT NULL,
    note            TEXT    NOT NULL DEFAULT '',
    created_by      TEXT    NOT NULL DEFAULT '',
    updated_by      TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT '',
    updated_at      TEXT    NOT NULL DEFAULT '',
    UNIQUE (subnet, site_key)
);

-- 0028: per-user inventory group ordering
CREATE TABLE IF NOT EXISTS user_inventory_group_order (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    PRIMARY KEY (user_id, group_id)
);
CREATE INDEX IF NOT EXISTS idx_user_inv_group_order_user
    ON user_inventory_group_order (user_id, position);

-- 0029 + 0030 + 0031: lab environments, devices (with runtime_* and topology_id columns inlined), runs
CREATE TABLE IF NOT EXISTS lab_environments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    description TEXT    NOT NULL DEFAULT '',
    owner_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    shared      INTEGER NOT NULL DEFAULT 0,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 0031: lab_topologies first so lab_devices.topology_id FK target exists
CREATE TABLE IF NOT EXISTS lab_topologies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    environment_id  INTEGER NOT NULL REFERENCES lab_environments(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    description     TEXT    NOT NULL DEFAULT '',
    lab_name        TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL DEFAULT '',
    workdir         TEXT    NOT NULL DEFAULT '',
    mgmt_subnet     TEXT    NOT NULL DEFAULT '',
    error           TEXT    NOT NULL DEFAULT '',
    started_at      TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(environment_id, name)
);

CREATE TABLE IF NOT EXISTS lab_devices (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    environment_id          INTEGER NOT NULL REFERENCES lab_environments(id) ON DELETE CASCADE,
    hostname                TEXT    NOT NULL,
    ip_address              TEXT    NOT NULL DEFAULT '',
    device_type             TEXT    NOT NULL DEFAULT 'cisco_ios',
    model                   TEXT    NOT NULL DEFAULT '',
    source_host_id          INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    running_config          TEXT    NOT NULL DEFAULT '',
    notes                   TEXT    NOT NULL DEFAULT '',
    runtime_kind            TEXT    NOT NULL DEFAULT 'config_only',
    runtime_node_kind       TEXT    NOT NULL DEFAULT '',
    runtime_image           TEXT    NOT NULL DEFAULT '',
    runtime_status          TEXT    NOT NULL DEFAULT '',
    runtime_lab_name        TEXT    NOT NULL DEFAULT '',
    runtime_node_name       TEXT    NOT NULL DEFAULT '',
    runtime_mgmt_address    TEXT    NOT NULL DEFAULT '',
    runtime_credential_id   INTEGER,
    runtime_error           TEXT    NOT NULL DEFAULT '',
    runtime_workdir         TEXT    NOT NULL DEFAULT '',
    runtime_started_at      TEXT,
    topology_id             INTEGER REFERENCES lab_topologies(id) ON DELETE SET NULL,
    created_at              TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lab_devices_env
    ON lab_devices (environment_id);
CREATE INDEX IF NOT EXISTS idx_lab_devices_topology
    ON lab_devices (topology_id);

CREATE TABLE IF NOT EXISTS lab_runs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_device_id           INTEGER NOT NULL REFERENCES lab_devices(id) ON DELETE CASCADE,
    submitted_by            TEXT    NOT NULL DEFAULT '',
    commands                TEXT    NOT NULL DEFAULT '',
    pre_config              TEXT    NOT NULL DEFAULT '',
    post_config             TEXT    NOT NULL DEFAULT '',
    diff_text               TEXT    NOT NULL DEFAULT '',
    diff_added              INTEGER NOT NULL DEFAULT 0,
    diff_removed            INTEGER NOT NULL DEFAULT 0,
    risk_score              REAL    NOT NULL DEFAULT 0,
    risk_level              TEXT    NOT NULL DEFAULT '',
    risk_detail             TEXT    NOT NULL DEFAULT '',
    status                  TEXT    NOT NULL DEFAULT 'simulated',
    promoted_deployment_id  INTEGER,
    created_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lab_runs_device
    ON lab_runs (lab_device_id, created_at);

-- 0030: lab runtime events
CREATE TABLE IF NOT EXISTS lab_runtime_events (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    lab_device_id   INTEGER NOT NULL REFERENCES lab_devices(id) ON DELETE CASCADE,
    action          TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'ok',
    actor           TEXT    NOT NULL DEFAULT '',
    detail          TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lab_runtime_events_device
    ON lab_runtime_events (lab_device_id, created_at);

-- 0031: lab topology links
CREATE TABLE IF NOT EXISTS lab_topology_links (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    topology_id     INTEGER NOT NULL REFERENCES lab_topologies(id) ON DELETE CASCADE,
    a_device_id     INTEGER NOT NULL REFERENCES lab_devices(id) ON DELETE CASCADE,
    a_endpoint      TEXT    NOT NULL,
    b_device_id     INTEGER NOT NULL REFERENCES lab_devices(id) ON DELETE CASCADE,
    b_endpoint      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lab_topology_links_topo
    ON lab_topology_links (topology_id);

-- 0032: lab drift runs
CREATE TABLE IF NOT EXISTS lab_drift_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_device_id   INTEGER NOT NULL REFERENCES lab_devices(id) ON DELETE CASCADE,
    source_host_id  INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    status          TEXT    NOT NULL DEFAULT 'in_sync',
    diff_text       TEXT    NOT NULL DEFAULT '',
    diff_added      INTEGER NOT NULL DEFAULT 0,
    diff_removed    INTEGER NOT NULL DEFAULT 0,
    twin_bytes      INTEGER NOT NULL DEFAULT 0,
    prod_bytes      INTEGER NOT NULL DEFAULT 0,
    actor           TEXT    NOT NULL DEFAULT '',
    error           TEXT    NOT NULL DEFAULT '',
    checked_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lab_drift_runs_device
    ON lab_drift_runs (lab_device_id, checked_at);

-- 0257: the WAN links of every site an integration reports, with the ISP and
-- position each had when last read (netcontrol/site_wan_links.py). Kept
-- while the site is offline, when the vendor stops reporting them. gap_at:
-- the last read of the source that came after a long time without one.
CREATE TABLE IF NOT EXISTS site_wan_links (
    provider    TEXT    NOT NULL,
    org_ref     INTEGER NOT NULL,
    entity_id   TEXT    NOT NULL,
    device_id   TEXT    NOT NULL,
    site_id     TEXT    NOT NULL,
    name        TEXT    NOT NULL DEFAULT '',
    isp         TEXT    NOT NULL DEFAULT '',
    isp_source  TEXT    NOT NULL DEFAULT '',
    asn         BIGINT,
    lat         REAL,
    lng         REAL,
    place       TEXT    NOT NULL DEFAULT '',
    gap_at      TEXT    NOT NULL DEFAULT '',
    country     TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (provider, org_ref, entity_id)
);
"""


# SQLite ``REAL`` is an 8-byte double; Postgres ``REAL`` is float4, which
# rounds values like an 8.6 CVSS score to 8.600000381469727. Map the column
# type to ``DOUBLE PRECISION`` (only the uppercase type keyword after
# whitespace, so identifiers such as ``real_ip`` are untouched).
_REAL_TYPE_RE = re.compile(r"(?<=\s)REAL(?=[\s,)]|$)")


def _convert_sqlite_schema_to_postgres(sqlite_schema: str) -> str:
    """Translate schema DDL written in the portable SQLite-style dialect
    (``AUTOINCREMENT``, ``datetime('now')`` defaults, ``BLOB``/``REAL``) to
    PostgreSQL types."""
    converted = sqlite_schema
    converted = converted.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    # A SERIAL sequence stops at 2^31-1 and is never reused: a table that
    # takes millions of rows a day spells its key BIGINT.
    converted = converted.replace("BIGINT PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    converted = converted.replace("DEFAULT (datetime('now'))", "DEFAULT NOW()")
    converted = converted.replace(" BLOB", " BYTEA")
    converted = _REAL_TYPE_RE.sub("DOUBLE PRECISION", converted)
    return converted


POSTGRES_SCHEMA = _convert_sqlite_schema_to_postgres(SCHEMA)


# The GIN index behind config backup search is created by migration 0079
# (it covers a column existing databases gain in that migration).


_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\"\w]+)\s*\(",
    re.IGNORECASE,
)
# Matches an inline column-level REFERENCES clause:
#   REFERENCES <table>(<col>) [ON DELETE <action>] [ON UPDATE <action>]
# Postgres validates the referenced table exists at CREATE TABLE time, so
# forward references break schema init. We strip these from CREATE TABLE
# statements and re-add them via ALTER TABLE after all tables exist.
_INLINE_FK_RE = re.compile(
    r"\s+REFERENCES\s+([\"\w]+)\s*\(\s*([\"\w]+)\s*\)"
    r"(?:\s+ON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION))?"
    r"(?:\s+ON\s+UPDATE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION))?",
    re.IGNORECASE,
)


def _extract_postgres_fks(stmt: str) -> tuple[str, list[str]]:
    """For a CREATE TABLE statement, strip inline FK references and return
    (rewritten_statement, list_of_alter_table_statements).

    Only column-level inline `REFERENCES tbl(col) [ON DELETE ...]` clauses are
    handled - table-level FOREIGN KEY (...) constraints are passed through.
    Returns (stmt, []) for non-CREATE-TABLE statements.
    """
    m = _CREATE_TABLE_RE.search(stmt)
    if not m:
        return stmt, []
    table = m.group(1)
    alters: list[str] = []

    def _replace(fk_match: re.Match) -> str:
        ref_table = fk_match.group(1)
        ref_col = fk_match.group(2)
        on_delete = fk_match.group(3)
        on_update = fk_match.group(4)
        # Find the column name this REFERENCES clause is attached to: walk
        # backwards from the match start to the previous comma or `(`, then
        # take the first identifier on that line.
        prefix = stmt[: fk_match.start()]
        line_start = max(prefix.rfind(","), prefix.rfind("("))
        col_line = stmt[line_start + 1 : fk_match.start()].strip()
        col_name = col_line.split()[0] if col_line else ""
        if not col_name:
            return ""  # malformed; just drop the FK clause
        on_delete_clause = f" ON DELETE {on_delete}" if on_delete else ""
        on_update_clause = f" ON UPDATE {on_update}" if on_update else ""
        # Wrapped in a DO block so re-running init_db on an already-initialized
        # database doesn't fail with "constraint already exists" - Postgres
        # doesn't support `ADD CONSTRAINT IF NOT EXISTS` for FKs. A column
        # an existing database gains in a migration is not there yet (init
        # runs before the migrations): that migration adds the constraint,
        # under this same name.
        alters.append(
            "DO $$ BEGIN "
            f"ALTER TABLE {table} ADD CONSTRAINT "
            f"fk_{table}_{col_name}_{ref_table} "
            f"FOREIGN KEY ({col_name}) REFERENCES {ref_table}({ref_col})"
            f"{on_delete_clause}{on_update_clause}; "
            "EXCEPTION WHEN duplicate_object OR undefined_column THEN NULL; END $$"
        )
        return ""

    rewritten = _INLINE_FK_RE.sub(_replace, stmt)
    return rewritten, alters


def _split_sql_statements(schema: str) -> list[str]:
    """Split a SQL script into individual statements for asyncpg.

    Quote- and comment-aware: a ``;`` inside a string literal or a ``--``
    comment does not end a statement, and comments are dropped so a
    comment-only chunk is never sent. Postgres answers an empty query with
    EmptyQueryResponse, which asyncpg's simple-query path turns into
    ``AttributeError: 'NoneType' object has no attribute 'decode'`` and
    takes the whole app down at startup. SQLite's executescript tolerates
    all of this, so the bug only surfaced on Postgres deploys.
    """
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(schema)
    in_quote = False
    while i < n:
        ch = schema[i]
        if in_quote:
            buf.append(ch)
            if ch == "'":
                # '' is an escaped quote inside a literal, not the end of it.
                if i + 1 < n and schema[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    in_quote = False
            i += 1
            continue
        if ch == "'":
            in_quote = True
            buf.append(ch)
        elif ch == "-" and i + 1 < n and schema[i + 1] == "-":
            # Line comment: skip to end of line (keep the newline as whitespace).
            nl = schema.find("\n", i)
            i = n if nl == -1 else nl
            continue
        elif ch == "/" and i + 1 < n and schema[i + 1] == "*":
            end = schema.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def _convert_qmark_to_dollar_params(query: str) -> str:
    out: list[str] = []
    in_single_quote = False
    param_index = 1
    for ch in query:
        if ch == "'":
            in_single_quote = not in_single_quote
            out.append(ch)
            continue
        if ch == "?" and not in_single_quote:
            out.append(f"${param_index}")
            param_index += 1
            continue
        out.append(ch)
    converted = "".join(out)
    # Cast NOW() to text so it pairs with the text-cast LHS the modifier
    # translator emits (see _convert_sqlite_datetime_modifiers_to_postgres).
    # All schema columns that previously stored datetime('now') are TEXT, so
    # text-vs-text on inserts/updates and comparisons is the right contract.
    converted = converted.replace("datetime('now')", "NOW()::text")
    converted = _convert_sqlite_datetime_modifiers_to_postgres(converted)
    converted = _convert_sqlite_insert_or_ignore_to_postgres(converted)
    return converted


# Match `datetime(<expr>, <modifier>)` - the SQLite two-argument form. We rewrite
# these into postgres `(<expr>::timestamptz <op> <interval>)` because postgres
# has no equivalent function. Patterns we handle (post-`?`→`$N` substitution):
#
#   datetime('now', '-7 days')                     -- literal interval
#   datetime('now', $1)                            -- whole modifier as param
#   datetime('now', '-' || $1 || ' days')          -- "N days ago", parameterized
#   datetime('now', $1 || ' hours')                -- modifier prefix as param
#   datetime(col, '+' || other_col || ' seconds')  -- column-relative offset
#
# Anything outside these shapes will fall through unchanged and surface as a
# postgres syntax error - flagging unhandled patterns is preferable to silently
# producing wrong SQL.
_SQLITE_DT_BASE = r"(?:'now'|[\w.]+)"  # 'now' or an unquoted column reference
_SQLITE_DT_LITERAL_MOD = r"'([+-]?\d+\s+\w+)'"  # '-7 days'
_SQLITE_DT_PARAM_ONLY = r"\$(\d+)"  # $1 (whole modifier)
_SQLITE_DT_SIGN_PARAM_UNIT = r"'([+-])'\s*\|\|\s*\$(\d+)\s*\|\|\s*'\s+(\w+)'"  # '-' || $1 || ' days'
_SQLITE_DT_PARAM_UNIT = r"\$(\d+)\s*\|\|\s*'\s+(\w+)'"  # $1 || ' hours'  (sign embedded in value)
_SQLITE_DT_COL_UNIT = r"'([+-])'\s*\|\|\s*([\w.]+)\s*\|\|\s*'\s+(\w+)'"  # '+' || col || ' seconds'

_DT_RE_LITERAL = re.compile(
    rf"datetime\(\s*({_SQLITE_DT_BASE})\s*,\s*{_SQLITE_DT_LITERAL_MOD}\s*\)",
    re.IGNORECASE,
)
_DT_RE_PARAM_ONLY = re.compile(
    rf"datetime\(\s*({_SQLITE_DT_BASE})\s*,\s*{_SQLITE_DT_PARAM_ONLY}\s*\)",
    re.IGNORECASE,
)
_DT_RE_SIGN_PARAM_UNIT = re.compile(
    rf"datetime\(\s*({_SQLITE_DT_BASE})\s*,\s*{_SQLITE_DT_SIGN_PARAM_UNIT}\s*\)",
    re.IGNORECASE,
)
_DT_RE_PARAM_UNIT = re.compile(
    rf"datetime\(\s*({_SQLITE_DT_BASE})\s*,\s*{_SQLITE_DT_PARAM_UNIT}\s*\)",
    re.IGNORECASE,
)
_DT_RE_COL_UNIT = re.compile(
    rf"datetime\(\s*({_SQLITE_DT_BASE})\s*,\s*{_SQLITE_DT_COL_UNIT}\s*\)",
    re.IGNORECASE,
)


def _pg_base(expr: str) -> str:
    """Translate the first arg of datetime() into a postgres timestamp expr."""
    if expr == "'now'":
        return "NOW()"
    # A column reference. Schema stores datetimes as TEXT (ISO-8601), so cast
    # to timestamptz to allow interval math.
    return f"{expr}::timestamptz"


def _convert_sqlite_datetime_modifiers_to_postgres(query: str) -> str:
    # Schema stores all datetime columns as TEXT (ISO-8601). When the
    # comparison side is text, we have to cast our timestamptz result back
    # to text - otherwise postgres rejects `text </>= timestamptz`. Using
    # `::text` on a postgres timestamptz produces a sortable ISO-8601 string
    # that lexically orders correctly against other postgres-written rows.
    def _col_unit(m: re.Match) -> str:
        base = _pg_base(m.group(1))
        sign, col, unit = m.group(2), m.group(3), m.group(4)
        op = "+" if sign == "+" else "-"
        return f"({base} {op} ({col} || ' {unit}')::interval)::text"

    query = _DT_RE_COL_UNIT.sub(_col_unit, query)

    def _sign_param_unit(m: re.Match) -> str:
        base = _pg_base(m.group(1))
        sign, n, unit = m.group(2), m.group(3), m.group(4)
        op = "+" if sign == "+" else "-"
        # Cast $N to text - caller may pass an int, but `||` requires text.
        return f"({base} {op} (${n}::text || ' {unit}')::interval)::text"

    query = _DT_RE_SIGN_PARAM_UNIT.sub(_sign_param_unit, query)

    def _param_unit(m: re.Match) -> str:
        base = _pg_base(m.group(1))
        n, unit = m.group(2), m.group(3)
        return f"({base} + (${n}::text || ' {unit}')::interval)::text"

    query = _DT_RE_PARAM_UNIT.sub(_param_unit, query)

    def _literal(m: re.Match) -> str:
        base = _pg_base(m.group(1))
        modifier = m.group(2).strip()
        return f"({base} + INTERVAL '{modifier}')::text"

    query = _DT_RE_LITERAL.sub(_literal, query)

    def _param_only(m: re.Match) -> str:
        base = _pg_base(m.group(1))
        n = m.group(2)
        return f"({base} + (${n}::text)::interval)::text"

    query = _DT_RE_PARAM_ONLY.sub(_param_only, query)

    return query


# Match top-level `INSERT OR IGNORE INTO <table> (...) VALUES (...)` and rewrite
# to postgres `INSERT INTO ... ON CONFLICT DO NOTHING`. We don't need to know
# the conflict columns - `DO NOTHING` without a target tells postgres to skip
# any conflict on any unique constraint, which matches SQLite's IGNORE
# semantics for the way the codebase uses it.
_INSERT_OR_IGNORE_RE = re.compile(r"\bINSERT\s+OR\s+IGNORE\b", re.IGNORECASE)


def _convert_sqlite_insert_or_ignore_to_postgres(query: str) -> str:
    if not _INSERT_OR_IGNORE_RE.search(query):
        return query
    rewritten = _INSERT_OR_IGNORE_RE.sub("INSERT", query)
    # Append ON CONFLICT DO NOTHING just before the trailing semicolon (if any)
    # or before any RETURNING clause we appended elsewhere.
    if " RETURNING " in rewritten.upper():
        idx = rewritten.upper().rindex(" RETURNING ")
        rewritten = rewritten[:idx] + " ON CONFLICT DO NOTHING" + rewritten[idx:]
    else:
        stripped = rewritten.rstrip().rstrip(";")
        rewritten = stripped + " ON CONFLICT DO NOTHING"
    return rewritten


def _convert_sqlite_ddl_to_postgres(query: str) -> str:
    """Translate DDL written in the portable SQLite-style dialect to Postgres
    so migrations run unchanged. Mirrors the conversions in
    ``_convert_sqlite_schema_to_postgres`` but is applied per-query inside
    ``_PostgresConnectionCompat.execute`` for DDL statements.
    """
    return _convert_sqlite_schema_to_postgres(query)


# Table name of a single-row INSERT, including SQLite's conflict-clause forms
# (``INSERT OR IGNORE INTO t`` is rewritten to ``... ON CONFLICT DO NOTHING``
# after this match runs on the original query text).
_INSERT_TABLE_RE = re.compile(
    r"^\s*INSERT\s+(?:OR\s+(?:IGNORE|REPLACE)\s+)?INTO\s+([a-zA-Z_][a-zA-Z0-9_]*)",
    re.IGNORECASE,
)


def _parse_rowcount(status: str) -> int:
    try:
        return int(status.rsplit(" ", 1)[-1])
    except Exception:
        return 0


def _is_unique_violation(exc: Exception) -> bool:
    message = str(exc).lower()
    return "unique constraint" in message or "duplicate key value violates unique constraint" in message


def _is_foreign_key_violation(exc: Exception) -> bool:
    message = str(exc).lower()
    return "foreign key constraint failed" in message or "violates foreign key constraint" in message


class _PostgresCursorCompat:
    def __init__(self, rows=None, *, lastrowid: int | None = None, rowcount: int = 0):
        self._rows = rows or []
        self._idx = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    @property
    def description(self):
        # DB-API shape: list of 7-tuples; callers only read [0] (column name).
        # asyncpg.Record exposes column names via .keys(); fall back to an
        # empty list when no rows were returned so callers don't AttributeError.
        if not self._rows:
            return []
        return [(name, None, None, None, None, None, None) for name in self._rows[0].keys()]

    async def fetchone(self):
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    async def fetchmany(self, size: int = 1) -> list:
        # DB-API Cursor.fetchmany semantics: next ``size`` rows,
        # advancing the cursor; ``size <= 0`` yields an empty list.
        if size <= 0:
            return []
        rows = self._rows[self._idx : self._idx + size]
        self._idx += len(rows)
        return list(rows)

    async def fetchall(self):
        return list(self._rows)


# ``$N::text`` makes asyncpg infer the parameter as text and reject anything
# that is not a str ("expected str, got int"). The datetime-modifier rewrite
# emits exactly this shape for ``datetime('now', '-' || ? || ' days')`` and
# callers naturally pass the day count as an int (SQLite coerces it), so
# every parameter the SQL casts to text is bound as its string form.
_TEXT_CAST_PARAM_RE = re.compile(r"\$(\d+)::text\b")


def _text_cast_param_indexes(converted: str) -> frozenset[int]:
    """0-based positions of the parameters ``converted`` casts to text."""
    return frozenset(int(m.group(1)) - 1 for m in _TEXT_CAST_PARAM_RE.finditer(converted))


def _apply_text_casts(indexes: frozenset[int], params: tuple) -> tuple:
    if not indexes:
        return params
    return tuple(
        str(v) if i in indexes and v is not None and not isinstance(v, str) else v for i, v in enumerate(params)
    )


def _coerce_text_cast_params(converted: str, params: tuple) -> tuple:
    return _apply_text_casts(_text_cast_param_indexes(converted), params)


class _StatementPlan(NamedTuple):
    """A statement's Postgres translation, a function of its SQL text only.

    ``kind`` picks the asyncpg call: ``"read"`` (SELECT/WITH, fetched
    outside the implicit transaction), ``"returning"`` (fetched inside it)
    or ``"write"`` (executed inside it). ``text_casts`` are the parameter
    positions bound as their string form on every call."""

    sql: str
    kind: str
    text_casts: frozenset[int]


# Translation is a few dozen regex passes per statement, and the app runs a
# small set of distinct statements over and over. Bounded because callers
# that build SQL with an IN (?, ?, ...) list of varying length produce a new
# text per length.
_STATEMENT_CACHE_SIZE = 4096


@functools.lru_cache(maxsize=_STATEMENT_CACHE_SIZE)
def _plan_statement(query: str) -> _StatementPlan:
    query_stripped = query.strip()
    query_upper = query_stripped.upper()

    # Migrations are written in the SQLite-style DDL dialect. Transparently convert
    # CREATE/ALTER statements so each migration runs on postgres without
    # needing a hand-written postgres branch.
    if query_upper.startswith("CREATE") or query_upper.startswith("ALTER"):
        query = _convert_sqlite_ddl_to_postgres(query)

    converted = _convert_qmark_to_dollar_params(query)
    text_casts = _text_cast_param_indexes(converted)

    if query_upper.startswith("SELECT") or query_upper.startswith("WITH"):
        return _StatementPlan(converted, "read", text_casts)

    has_returning = "RETURNING" in query_upper
    if query_upper.startswith("INSERT") and not has_returning:
        m = _INSERT_TABLE_RE.match(query_stripped)
        table = m.group(1).lower() if m else ""
        if table in _INSERT_ID_TABLES:
            converted = f"{converted.rstrip()} RETURNING id"
            has_returning = True
    return _StatementPlan(converted, "returning" if has_returning else "write", text_casts)


@functools.lru_cache(maxsize=_STATEMENT_CACHE_SIZE)
def _plan_executemany(query: str) -> tuple[str, frozenset[int]]:
    converted = _convert_qmark_to_dollar_params(query)
    return converted, _text_cast_param_indexes(converted)


def _strip_nuls_from_params(params: tuple) -> tuple:
    # Postgres rejects 0x00 in TEXT values ("invalid byte sequence for
    # encoding UTF8: 0x00") while SQLite accepts them. SNMP-returned device
    # strings, syslog bodies, and some config payloads occasionally carry a
    # trailing NUL. Strip them here so callers never have to.
    return tuple(v.replace("\x00", "") if isinstance(v, str) else v for v in params)


# Statements that leave state on the backend session beyond the transaction:
# session advisory locks, settings, LISTEN, cursors, prepared statements and
# temp tables. A pooled connection that ran one gets asyncpg's full reset
# query before its next borrower (see ``_PooledConnection``); every other
# release skips that round trip. A false positive only costs the reset.
_SESSION_STATE_RE = re.compile(
    r"^\s*(?:SET|RESET|DISCARD|LISTEN|DECLARE|PREPARE|LOAD)\b"
    r"|\bpg_(?:try_)?advisory_lock(?:_shared)?\s*\("
    r"|\bset_config\s*\("
    r"|\bCREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?TEMP(?:ORARY)?\b",
    re.IGNORECASE,
)


@functools.lru_cache(maxsize=_STATEMENT_CACHE_SIZE)
def _touches_session_state(query: str) -> bool:
    return _SESSION_STATE_RE.search(query) is not None


# The savepoint that guards one statement inside an open transaction. One
# name is reused and its release is deferred: the next guarded statement
# releases the previous savepoint and sets a new one in a single round trip,
# and COMMIT or ROLLBACK ends whatever is left, so at most one is open.
_SQL_SAVEPOINT_SET = "SAVEPOINT plexus_stmt"
_SQL_SAVEPOINT_RENEW = "RELEASE SAVEPOINT plexus_stmt; SAVEPOINT plexus_stmt"
_SQL_SAVEPOINT_UNDO = "ROLLBACK TO SAVEPOINT plexus_stmt"


class _PostgresConnectionCompat:
    """sqlite3/DB-API-shaped facade over an asyncpg connection.

    Callers write queries in the portable SQLite-style dialect (``?``
    placeholders, ``datetime('now', ...)``, ``INSERT OR IGNORE``); each
    statement is translated to Postgres here before it runs.

    Transactions mirror sqlite3's implicit model, which the callers were
    written against, so multi-statement writes stay atomic: the first
    data/schema-modifying statement opens a real transaction (BEGIN), and
    ``commit()``/``rollback()`` end it. A statement that fails inside the
    transaction undoes only itself, so an expected failure (e.g. the
    unique-violation branch of a try/except upsert) doesn't poison the
    transaction — in SQLite a failed statement never aborts the implicit
    transaction, and callers rely on that. A section released with the
    transaction still open is rolled back (see ``_release_db``).

    How a failed statement is undone, cheapest first:

    * the first statement of a fresh transaction runs bare; if it fails,
      the transaction holds nothing else, so it is rolled back whole and
      the next write opens a new one;
    * statements inside an ``atomic()`` block run bare; a failure undoes
      the whole block;
    * every other statement runs under a savepoint, set (and the previous
      one released) in one round trip before it and rolled back to if it
      fails.
    """

    def __init__(self, conn):
        self._conn = conn
        self._tx = None  # open implicit transaction, if any
        self._tx_fresh = False  # no statement has succeeded in self._tx yet
        self._savepoint_open = False  # plexus_stmt is set and not released
        self._atomic_depth = 0
        self.row_factory = None

    @property
    def in_transaction(self) -> bool:
        """True while a transaction is open on the connection: this section's
        implicit one, or one a caller opened around it."""
        if self._tx is not None:
            return True
        check = getattr(self._conn, "is_in_transaction", None)
        return bool(check()) if callable(check) else False

    async def _ensure_tx(self):
        if self._tx is None:
            self._tx = self._conn.transaction()
            await self._tx.start()
            self._tx_fresh = True
            self._savepoint_open = False

    def _end_tx(self):
        tx, self._tx = self._tx, None
        self._tx_fresh = False
        self._savepoint_open = False
        return tx

    async def _discard_tx(self):
        """Roll back a transaction no statement has succeeded in, so the
        caller sees the same state as if it had never been opened."""
        tx = self._end_tx()
        if tx is None:
            return
        try:
            await tx.rollback()
        except Exception as exc:
            _LOGGER.debug("pg compat: rollback of a failed fresh transaction failed: %s", exc)

    def _note_session_state(self, query: str) -> None:
        if _touches_session_state(query):
            mark = getattr(self._conn, "plexus_mark_session_state", None)
            if callable(mark):
                mark()

    async def _run_statement(self, fn):
        """Run one statement so that, if it fails, it alone is undone."""
        if self._tx is None or self._atomic_depth:
            return await fn()
        if self._tx_fresh:
            try:
                result = await fn()
            except BaseException:
                await self._discard_tx()
                raise
            self._tx_fresh = False
            return result
        await self._conn.execute(_SQL_SAVEPOINT_RENEW if self._savepoint_open else _SQL_SAVEPOINT_SET)
        self._savepoint_open = True
        try:
            return await fn()
        except BaseException:
            try:
                await self._conn.execute(_SQL_SAVEPOINT_UNDO)
            except Exception as exc:
                _LOGGER.debug("pg compat: savepoint rollback failed: %s", exc)
            raise

    @contextlib.asynccontextmanager
    async def atomic(self):
        """Run the block's statements as one unit inside the implicit
        transaction, without a savepoint per statement.

        If the block raises, everything it did is undone, work done before
        it stays pending, and the error propagates. A statement that fails
        inside the block aborts the block, so its error must leave the
        block (catching it inside and carrying on fails on the next
        statement). Do not commit or roll back inside the block. A nested
        block gets a savepoint of its own."""
        await self._ensure_tx()
        guard = None
        if self._atomic_depth or not self._tx_fresh:
            guard = self._conn.transaction()
            await guard.start()
        self._atomic_depth += 1
        try:
            yield self
        except BaseException:
            self._atomic_depth -= 1
            if guard is None:
                await self._discard_tx()
            else:
                try:
                    await guard.rollback()
                except Exception as exc:
                    _LOGGER.debug("pg compat: atomic block rollback failed: %s", exc)
            raise
        self._atomic_depth -= 1
        self._tx_fresh = False
        if guard is not None:
            await guard.commit()

    async def execute(self, query: str, params=()):
        self._note_session_state(query)
        plan = _plan_statement(query)
        converted = plan.sql
        params = _apply_text_casts(plan.text_casts, _strip_nuls_from_params(tuple(params or ())))

        if plan.kind == "read":
            rows = await self._run_statement(lambda: self._conn.fetch(converted, *params))
            return _PostgresCursorCompat(rows=rows, rowcount=len(rows))

        await self._ensure_tx()

        if plan.kind == "returning":
            # Any statement with a RETURNING clause — explicit (hand-written
            # INSERT/UPDATE ... RETURNING) or the ``id`` we just appended for
            # lastrowid emulation — must run through fetch(), otherwise asyncpg's
            # execute() discards the rows and callers doing fetchone()/lastrowid
            # get None and crash.
            rows = await self._run_statement(lambda: self._conn.fetch(converted, *params))
            lastrowid = None
            if rows and "id" in rows[0].keys():
                lastrowid = rows[0]["id"]
            return _PostgresCursorCompat(rows=rows, lastrowid=lastrowid, rowcount=len(rows))

        status = await self._run_statement(lambda: self._conn.execute(converted, *params))
        return _PostgresCursorCompat(rowcount=_parse_rowcount(status))

    async def executescript(self, script: str):
        await self._ensure_tx()
        for stmt in _split_sql_statements(script):
            self._note_session_state(stmt)
            await self._run_statement(lambda s=stmt: self._conn.execute(s))

    async def executemany(self, query: str, params):
        self._note_session_state(query)
        converted, text_casts = _plan_executemany(query)
        cleaned = [_apply_text_casts(text_casts, _strip_nuls_from_params(tuple(row))) for row in params]
        await self._ensure_tx()
        await self._run_statement(lambda: self._conn.executemany(converted, cleaned))
        return _PostgresCursorCompat(rowcount=len(cleaned))

    async def commit(self):
        tx = self._end_tx()
        if tx is not None:
            await tx.commit()

    async def rollback(self):
        # No-op when no write opened a transaction, so error-path
        # ``await db.rollback()`` calls stay safe on read-only sections.
        tx = self._end_tx()
        if tx is not None:
            await tx.rollback()

    async def close(self):
        await self._conn.close()


# ── Connection reuse (asyncpg pool) ──────────────────────────────────────────
#
# Every callsite follows the same shape:  ``db = await get_db()`` then a
# ``try/finally: await db.close()``.  Historically get_db() opened a *brand
# new* backend connection each call - a full TCP+auth handshake - and close()
# tore it down.  A single job launch makes ~8-12 of these serially before the
# job flips queued->running, which is the "sitting in the queue too long"
# latency.
#
# We keep all ~500 callsites untouched by changing only what get_db()
# returns and what .close() does: get_db() acquires a connection from a
# process-wide asyncpg pool and close() releases it back.
#
# Re-entrancy: ~21 callsites hold a connection and, still holding it,
# await another get_db()-using function (all read-only ``get_*`` helpers
# - verified none commit or write).  Acquiring a second pooled connection
# there would not see the outer section's uncommitted rows and could
# exhaust the pool.  A contextvar tracks the connection + acquisition depth
# for the current asyncio task: a nested get_db() in the same task reuses
# the held connection and just bumps the depth; the matching close()
# decrements, and only the depth-0 close() returns the connection to the
# pool.

_pg_pool = None
_pg_pool_lock = asyncio.Lock()
_pg_acquire_timeout = 30.0  # replaced from APP_DB_POOL_ACQUIRE_TIMEOUT when the pool is built


# Per-task held connection + depth, so nested get_db() is re-entrant.
_held: contextvars.ContextVar = contextvars.ContextVar("_db_held", default=None)


class _ConnProxy:
    """Delegates everything to the real connection except ``close()``.

    ``close()`` decrements this task's acquisition depth; the real
    connection is only returned to the pool when depth hits zero.
    """

    __slots__ = ("_real", "_closed")

    def __init__(self, real):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_closed", False)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real"), name)

    def __setattr__(self, name, value):
        # e.g. ``db.row_factory = ...`` - forward to the real connection.
        setattr(object.__getattribute__(self, "_real"), name, value)

    async def close(self):
        # Idempotent per proxy: a callsite's finally: close() must not
        # double-decrement if it somehow runs twice.
        if object.__getattribute__(self, "_closed"):
            return
        object.__setattr__(self, "_closed", True)
        await _release_db()


def _bounded_int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        _LOGGER.warning("%s is not an integer; using %d", name, default)
        value = default
    return max(low, min(high, value))


# The pool is shared by up to poll_concurrency (16) host polls, every
# collector and every HTTP request, so 10 connections starved it under load.
# The ceiling stays well under Postgres' default max_connections (100), which
# also has to cover other app processes and admin sessions.
_DB_POOL_MAX_LIMIT = 80


def _db_pool_settings() -> dict:
    """Pool size and acquire timeout (``APP_DB_POOL_*``) and the per-connection
    prepared statement cache (``APP_DB_STATEMENT_CACHE_SIZE``).

    Read at call time so tests can set the variables."""
    max_size = _bounded_int_env("APP_DB_POOL_MAX", 30, 1, _DB_POOL_MAX_LIMIT)
    return {
        "min_size": _bounded_int_env("APP_DB_POOL_MIN", 2, 0, max_size),
        "max_size": max_size,
        # Bounds only the wait for a free connection, not how long it is
        # held: a starved pool raises instead of hanging the caller forever.
        "acquire_timeout": float(_bounded_int_env("APP_DB_POOL_ACQUIRE_TIMEOUT", 30, 1, 600)),
        "statement_cache_size": _bounded_int_env("APP_DB_STATEMENT_CACHE_SIZE", 500, 0, 10000),
    }


if asyncpg is not None:

    class _PooledConnection(asyncpg.Connection):
        """Pool connection whose release skips asyncpg's reset query
        (``pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL``, one
        round trip on every release) unless the compat layer saw it run a
        statement that leaves session state behind (``_touches_session_state``).
        The pool still rolls back an open transaction on every release.
        Code that drives the raw asyncpg connection directly and changes
        session state must call ``plexus_mark_session_state()`` itself."""

        _plexus_session_state = False

        def plexus_mark_session_state(self) -> None:
            self._plexus_session_state = True

        def get_reset_query(self) -> str:
            if not self._plexus_session_state:
                return ""
            self._plexus_session_state = False
            return super().get_reset_query()


def _encode_timestamptz(value) -> str:
    """A ``timestamptz`` parameter, sent in PostgreSQL's text form: a string
    as it is (PostgreSQL parses ``YYYY-MM-DD HH:MM:SS``, the ISO ``T`` form
    and offsets; a value without one is UTC, the session zone), a
    ``datetime`` or ``date`` as ISO text (a naive one is UTC)."""
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"a timestamptz parameter takes a str or datetime, not {type(value).__name__}")


def _decode_timestamptz(value: str) -> str:
    """A ``timestamptz`` value as PostgreSQL prints it in the UTC session
    (``2026-01-02 03:04:05.123456+00``): the text a TEXT column filled by
    ``NOW()`` holds, so callers read native and TEXT time columns alike."""
    return value


async def _init_pool_connection(conn) -> None:
    await conn.set_type_codec(
        "timestamptz",
        schema="pg_catalog",
        encoder=_encode_timestamptz,
        decoder=_decode_timestamptz,
        format="text",
    )


def _pool_connection_options() -> dict:
    """``create_pool`` keyword arguments for the connection behaviour the
    compat layer relies on: the trimmed reset above, and ``timestamptz``
    bound and read as text (``_init_pool_connection``), so the native time
    columns (``metric_samples``, ``interface_ts``) take and give the same
    strings as the TEXT ones."""
    return {"connection_class": _PooledConnection, "init": _init_pool_connection}


async def _get_pg_pool():
    global _pg_pool, _pg_acquire_timeout
    if _pg_pool is not None:
        return _pg_pool
    async with _pg_pool_lock:
        if _pg_pool is not None:
            return _pg_pool
        settings = _db_pool_settings()
        _pg_acquire_timeout = settings["acquire_timeout"]
        # Session time zone pinned to UTC: the app writes naive UTC text
        # stamps ("YYYY-MM-DD HH:MM:SS"), and the datetime() rewrite casts
        # them with ``::timestamptz`` and compares against ``NOW()::text``;
        # both read the session zone, so a server whose default zone is not
        # UTC would shift every such comparison by its offset.
        _pg_pool = await asyncpg.create_pool(
            APP_DATABASE_URL,
            min_size=settings["min_size"],
            max_size=settings["max_size"],
            statement_cache_size=settings["statement_cache_size"],
            server_settings={"timezone": "UTC"},
            **_pool_connection_options(),
        )
        return _pg_pool


async def close_db_pool() -> None:
    """Cleanly release database connections at app shutdown.

    Closes the asyncpg pool so connections are returned/closed
    deterministically rather than being reclaimed only at process exit.
    Safe to call when nothing was opened.
    """
    global _pg_pool
    pool = _pg_pool
    _pg_pool = None
    if pool is not None:
        try:
            await pool.close()
        except Exception as exc:
            _LOGGER.warning("close_db_pool: failed to close pg pool: %s", exc)


async def get_db(*, read_only: bool = False):
    """Return a pooled PostgreSQL connection (reused, not opened per call).

    The returned object behaves exactly like the old per-call
    connection: ``execute``/``executemany``/``executescript``/``commit``/
    ``rollback``/``row_factory`` all work, and the mandatory
    ``await db.close()`` in each caller's ``finally`` releases it.

    ``read_only=True`` declares that the section only SELECTs. It does not
    change which connection is handed out (the asyncpg pool is already
    concurrent), but it is enforced for nesting: requesting write access
    from inside a task that holds a read-only section raises. A nested
    get_db() inside a held section reuses the held connection, so a read
    helper called from inside a write transaction still sees that
    transaction's uncommitted rows.
    """
    state = _held.get()
    if state is not None:
        # Nested acquisition in the same task: reuse, bump depth. Requesting a
        # write while the outermost section declared itself read-only is a
        # caller bug; fail loudly instead of silently writing.
        if not read_only and state.get("readonly"):
            raise RuntimeError(
                "get_db(): write access requested while this task holds a "
                "read-only connection; the outer helper must use get_db() "
                "without read_only=True"
            )
        state["depth"] += 1
        return _ConnProxy(state["conn"])

    if asyncpg is None:
        raise RuntimeError("Plexus requires the 'asyncpg' package")
    if not APP_DATABASE_URL:
        raise RuntimeError("Plexus requires APP_DATABASE_URL (a postgresql:// URL)")
    pool = await _get_pg_pool()
    raw = await pool.acquire(timeout=_pg_acquire_timeout)
    conn = _PostgresConnectionCompat(raw)
    _held.set({"conn": conn, "depth": 1, "readonly": read_only, "pool": pool, "raw": raw})
    return _ConnProxy(conn)


_DELETE_CHUNK_SIZE = 5000


def chunked_delete_sql(table: str, where_sql: str) -> str:
    """One chunk of ``chunked_delete``: the row addresses of up to ``?``
    matching rows, then a delete of exactly those addresses.

    ``ctid = ANY(ARRAY(...))`` runs the inner query once, as an InitPlan,
    and reaches each row through a TID scan; the planner cannot turn it
    into a join. The ``id IN (SELECT id ... LIMIT ?)`` form it replaces
    probed the primary key once per row (about four index pages each) and
    left the planner free to pick a hash semi join over a sequential scan
    of the whole table. A row that another deleter removed first,
    or that an update moved, is skipped by the recheck of the address and
    left to the next chunk or pass. ``table`` must not be partitioned (a
    ``ctid`` is unique within one heap only)."""
    return f"DELETE FROM {table} WHERE ctid = ANY(ARRAY(SELECT ctid FROM {table} WHERE {where_sql} LIMIT ?))"  # nosec B608 - trusted fragments from db helpers


async def chunked_delete(table: str, where_sql: str, params: tuple = ()) -> int:
    """Delete every row matching ``where_sql`` in bounded chunks.

    Retention passes can match millions of rows; a single DELETE holds its
    row locks and one pooled connection for the full scan. Each chunk here
    runs in its own get_db() section and commits, so locks are released
    between chunks and other writers interleave. ``table`` and
    ``where_sql`` are trusted SQL fragments from db helpers, never user
    input; ``where_sql`` names the table's columns unqualified or as
    ``{table}.column`` (see ``chunked_delete_sql``). Returns the total
    number of rows deleted.
    """
    total = 0
    while True:
        db = await get_db()
        try:
            cursor = await db.execute(
                chunked_delete_sql(table, where_sql),
                (*params, _DELETE_CHUNK_SIZE),
            )
            await db.commit()
            deleted = cursor.rowcount or 0
        finally:
            await db.close()
        total += deleted
        if deleted < _DELETE_CHUNK_SIZE:
            return total


async def _release_db():
    """Counterpart to get_db(): decrement depth, release at depth 0."""
    state = _held.get()
    if state is None:
        return
    state["depth"] -= 1
    if state["depth"] > 0:
        return
    _held.set(None)
    # A helper that raised between DML and commit() leaves the implicit
    # transaction open — roll it back before the connection returns to the
    # pool, otherwise the next borrower would inherit (and could commit) this
    # caller's partial writes.
    try:
        if state["conn"]._tx is not None:
            _LOGGER.warning("get_db(): pg section released with an uncommitted transaction; rolling back")
            await state["conn"].rollback()
    except Exception as exc:
        _LOGGER.warning("get_db(): pg rollback of abandoned transaction failed: %s", exc)
    finally:
        await state["pool"].release(state["raw"])


async def _init_postgres(db) -> None:
    # Two-pass: strip inline FK REFERENCES from CREATE TABLE statements,
    # run all DDL, then re-add the FKs via ALTER TABLE. This makes schema
    # init order-independent so forward references (e.g. monitoring_alerts
    # referencing alert_rules before alert_rules is created) don't fail.
    deferred_alters: list[str] = []
    for stmt in _split_sql_statements(POSTGRES_SCHEMA):
        rewritten, alters = _extract_postgres_fks(stmt)
        deferred_alters.extend(alters)
        await db.execute(rewritten)
    for alter in deferred_alters:
        await db.execute(alter)
    await db.commit()


async def init_db():
    """Create all tables and run pending schema migrations."""
    from routes.migrations import run_migrations

    db = await get_db()
    try:
        await _init_postgres(db)
        await run_migrations(db)
    finally:
        await db.close()


# ── Helper: row → dict ──────────────────────────────────────────────────────


def row_to_dict(row) -> dict:
    if row is None:
        return None
    return dict(row)


def rows_to_list(rows) -> list[dict]:
    return [dict(r) for r in rows]


# ═════════════════════════════════════════════════════════════════════════════
# Domain modules
# ═════════════════════════════════════════════════════════════════════════════
# Split 2026-06: implementations live in routes/db/*.  Star re-exports keep
# the ``routes.database`` facade surface unchanged for the ~500 callsites
# that do ``import routes.database as db``.  Each domain module defines
# __all__, so only its own public names land here.
from routes.db.alert_changes import *  # noqa: E402,F403
from routes.db.alert_tickets import *  # noqa: E402,F403
from routes.db.audit import *  # noqa: E402,F403
from routes.db.baselines import *  # noqa: E402,F403
from routes.db.billing import *  # noqa: E402,F403
from routes.db.cato_egress import *  # noqa: E402,F403
from routes.db.chatops import *  # noqa: E402,F403
from routes.db.circuits import *  # noqa: E402,F403
from routes.db.cloud import *  # noqa: E402,F403
from routes.db.command_runs import *  # noqa: E402,F403
from routes.db.component_templates import *  # noqa: E402,F403
from routes.db.correlation_rules import *  # noqa: E402,F403
from routes.db.credentials import *  # noqa: E402,F403
from routes.db.critical_interfaces import *  # noqa: E402,F403
from routes.db.custom_fields import *  # noqa: E402,F403
from routes.db.dcim import *  # noqa: E402,F403
from routes.db.dcim_cables import *  # noqa: E402,F403
from routes.db.design_checks import *  # noqa: E402,F403
from routes.db.device_definitions import *  # noqa: E402,F403
from routes.db.device_model import *  # noqa: E402,F403
from routes.db.dhcp_pools import *  # noqa: E402,F403
from routes.db.diagnosis import *  # noqa: E402,F403
from routes.db.discovery_crawl import *  # noqa: E402,F403
from routes.db.dynamic_groups import *  # noqa: E402,F403
from routes.db.endpoint_tracking import *  # noqa: E402,F403
from routes.db.escalation_policies import *  # noqa: E402,F403
from routes.db.export_templates import *  # noqa: E402,F403
from routes.db.fix_execution import *  # noqa: E402,F403
from routes.db.fix_proposals import *  # noqa: E402,F403
from routes.db.fix_rules import *  # noqa: E402,F403
from routes.db.fix_verification import *  # noqa: E402,F403
from routes.db.flows import *  # noqa: E402,F403
from routes.db.geo_aps import *  # noqa: E402,F403
from routes.db.geolocation import *  # noqa: E402,F403
from routes.db.git_sources import *  # noqa: E402,F403
from routes.db.graphs import *  # noqa: E402,F403
from routes.db.hardware_components import *  # noqa: E402,F403
from routes.db.hardware_lifecycle import *  # noqa: E402,F403
from routes.db.health_memory import *  # noqa: E402,F403
from routes.db.host_dependencies import *  # noqa: E402,F403
from routes.db.host_health import *  # noqa: E402,F403
from routes.db.incidents import *  # noqa: E402,F403
from routes.db.intended_config import *  # noqa: E402,F403
from routes.db.interface_history import *  # noqa: E402,F403
from routes.db.inventory import *  # noqa: E402,F403
from routes.db.inventory_sites import *  # noqa: E402,F403
from routes.db.ipam import *  # noqa: E402,F403
from routes.db.ipam_model import *  # noqa: E402,F403
from routes.db.ipam_reach import *  # noqa: E402,F403
from routes.db.job_schedules import *  # noqa: E402,F403
from routes.db.jobs import *  # noqa: E402,F403
from routes.db.lab import *  # noqa: E402,F403
from routes.db.mac_tracking import *  # noqa: E402,F403
from routes.db.maintenance import *  # noqa: E402,F403
from routes.db.mcp_tokens import *  # noqa: E402,F403
from routes.db.meraki import *  # noqa: E402,F403
from routes.db.meraki_alerts import *  # noqa: E402,F403
from routes.db.meraki_compliance import *  # noqa: E402,F403
from routes.db.metrics import *  # noqa: E402,F403
from routes.db.monitoring import *  # noqa: E402,F403
from routes.db.monitoring_modes import *  # noqa: E402,F403
from routes.db.network_objects import *  # noqa: E402,F403
from routes.db.notification_outbox import *  # noqa: E402,F403
from routes.db.object_changes import *  # noqa: E402,F403
from routes.db.opnsense_alias_tables import *  # noqa: E402,F403
from routes.db.opnsense_filterlog import *  # noqa: E402,F403
from routes.db.opnsense_rule_counters import *  # noqa: E402,F403
from routes.db.organization import *  # noqa: E402,F403
from routes.db.outage_review import *  # noqa: E402,F403
from routes.db.path_tests import *  # noqa: E402,F403
from routes.db.playbooks import *  # noqa: E402,F403
from routes.db.poll_intervals import *  # noqa: E402,F403
from routes.db.poller_health import *  # noqa: E402,F403
from routes.db.port_links import *  # noqa: E402,F403
from routes.db.qos import *  # noqa: E402,F403
from routes.db.remote_pollers import *  # noqa: E402,F403
from routes.db.reporting import *  # noqa: E402,F403
from routes.db.route_history import *  # noqa: E402,F403
from routes.db.routing import *  # noqa: E402,F403
from routes.db.routing_state import *  # noqa: E402,F403
from routes.db.running_checks import *  # noqa: E402,F403
from routes.db.saml import *  # noqa: E402,F403
from routes.db.saved_jobs import *  # noqa: E402,F403
from routes.db.saved_paths import *  # noqa: E402,F403
from routes.db.secrets_providers import *  # noqa: E402,F403
from routes.db.security_events import *  # noqa: E402,F403
from routes.db.services import *  # noqa: E402,F403
from routes.db.session_locks import *  # noqa: E402,F403
from routes.db.single_points import *  # noqa: E402,F403
from routes.db.site_wan_links import *  # noqa: E402,F403
from routes.db.software import *  # noqa: E402,F403
from routes.db.software_eol import *  # noqa: E402,F403
from routes.db.source_status import *  # noqa: E402,F403
from routes.db.state_captures import *  # noqa: E402,F403
from routes.db.synthetic_probes import *  # noqa: E402,F403
from routes.db.syslog_rules import *  # noqa: E402,F403
from routes.db.tls_certificates import *  # noqa: E402,F403
from routes.db.tool_history import *  # noqa: E402,F403
from routes.db.topology import *  # noqa: E402,F403
from routes.db.topology_availability import *  # noqa: E402,F403
from routes.db.topology_overlay import *  # noqa: E402,F403
from routes.db.topology_rules import *  # noqa: E402,F403
from routes.db.topology_traffic import *  # noqa: E402,F403
from routes.db.users import *  # noqa: E402,F403
from routes.db.validation_rules import *  # noqa: E402,F403
from routes.db.vendor_alerts import *  # noqa: E402,F403
from routes.db.vendor_status import *  # noqa: E402,F403
from routes.db.virtualization import *  # noqa: E402,F403
from routes.db.webhooks import *  # noqa: E402,F403
from routes.db.wireless import *  # noqa: E402,F403
from routes.db.workflows import *  # noqa: E402,F403
