"""
state.py -- Shared configuration state, defaults, constants, and sanitizers.

All mutable config dicts that are read/written by multiple route modules live
here so that every module can ``import netcontrol.routes.state as state`` and
reference ``state.CONFIG_X`` without circular-import issues.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re

from netcontrol import poll_schedule
from netcontrol.bounded_map import BoundedDict
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.state")

# ── Helpers ──────────────────────────────────────────────────────────────────


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_cors_origins() -> list[str]:
    """Return sanitized CORS origin allowlist from APP_CORS_ORIGINS."""
    raw = os.getenv("APP_CORS_ORIGINS", "")
    if not raw.strip():
        return ["http://localhost:8080", "http://127.0.0.1:8080"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


# ── Environment-derived constants ────────────────────────────────────────────

APP_HTTPS_ENABLED = _env_flag("APP_HTTPS", False)
# Whether session/CSRF cookies carry the Secure attribute. Defaults to
# APP_HTTPS but is settable independently: when the app runs plain HTTP behind
# a TLS-terminating reverse proxy (the shipped nginx deploy), the external
# scheme is HTTPS even though APP_HTTPS is false, so operators should set
# APP_COOKIE_SECURE=true to keep the cookie from ever traversing plaintext.
APP_COOKIE_SECURE = _env_flag("APP_COOKIE_SECURE", APP_HTTPS_ENABLED)
APP_HSTS_ENABLED = _env_flag("APP_HSTS", APP_HTTPS_ENABLED)
APP_HSTS_MAX_AGE = int(os.getenv("APP_HSTS_MAX_AGE", "31536000"))
# When true, the app-level middleware redirects plaintext HTTP requests to HTTPS.
# Detects scheme via X-Forwarded-Proto (reverse proxy) or request.url.scheme (direct TLS).
# Defaults to APP_HTTPS so production deployments get redirect automatically.
APP_HTTPS_REDIRECT = _env_flag("APP_HTTPS_REDIRECT", APP_HTTPS_ENABLED)
APP_CORS_ALLOW_ORIGINS = _parse_cors_origins()

DISCOVERY_DEFAULT_TIMEOUT_SECONDS = float(os.getenv("APP_DISCOVERY_TIMEOUT_SECONDS", "0.35"))
DISCOVERY_DEFAULT_MAX_HOSTS = int(os.getenv("APP_DISCOVERY_MAX_HOSTS", "256"))
DISCOVERY_MAX_CONCURRENT_PROBES = int(os.getenv("APP_DISCOVERY_MAX_CONCURRENT_PROBES", "64"))
DISCOVERY_PROBE_PORTS = (22, 443)

# Long-lived work one caller may hold open at once (netcontrol/routes/shared.py
# ActiveLimit). Every caller (an admin, the server API token: one identity)
# gets the same numbers; past them a new one is refused with 429.
# Heavy: inventory discovery scan/sync (streamed, inline or as a background
# job) and topology neighbor discovery. Each runs up to
# DISCOVERY_MAX_CONCURRENT_PROBES probes of its own.
DISCOVERY_RUNS_PER_USER = max(1, int(os.getenv("APP_DISCOVERY_RUNS_PER_USER", "3")))
DISCOVERY_RUNS_TOTAL = max(1, int(os.getenv("APP_DISCOVERY_RUNS_TOTAL", "12")))
# Cheap: the topology utilization stream and the /ws/* job output sockets.
LIVE_STREAMS_PER_USER = max(1, int(os.getenv("APP_LIVE_STREAMS_PER_USER", "24")))
LIVE_STREAMS_TOTAL = max(1, int(os.getenv("APP_LIVE_STREAMS_TOTAL", "512")))


# ── SNMP defaults ────────────────────────────────────────────────────────────

SNMP_DISCOVERY_DEFAULTS = {
    "enabled": False,
    "version": "2c",
    "community": "public",
    "port": 161,
    "timeout_seconds": 1.2,
    "retries": 0,
    "enable_inferred_topology": False,
    "v3": {
        "username": "",
        "auth_protocol": "sha",
        "auth_password": "",
        "priv_protocol": "aes128",
        "priv_password": "",
    },
}
SNMP_DISCOVERY_PROFILE_DEFAULTS = {
    "enabled": False,
    "version": "2c",
    "community": "",
    "port": 161,
    "timeout_seconds": 1.2,
    "retries": 0,
    "v3": {
        "username": "",
        "auth_protocol": "sha",
        "auth_password": "",
        "priv_protocol": "aes128",
        "priv_password": "",
    },
}


# ── Discovery sync defaults ─────────────────────────────────────────────────

DISCOVERY_SYNC_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 900,
    "profiles": [],
}
DISCOVERY_SYNC_MIN_INTERVAL_SECONDS = 60
DISCOVERY_SYNC_MAX_INTERVAL_SECONDS = 86400


# ── Topology discovery defaults ──────────────────────────────────────────────

TOPOLOGY_DISCOVERY_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 3600,
}
TOPOLOGY_DISCOVERY_MIN_INTERVAL = 300
TOPOLOGY_DISCOVERY_MAX_INTERVAL = 86400


# ── MAC tracking collection defaults ─────────────────────────────────────────

MAC_TRACKING_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 1800,
}
MAC_TRACKING_MIN_INTERVAL = 300
MAC_TRACKING_MAX_INTERVAL = 86400


# ── STP discovery defaults ───────────────────────────────────────────────────

STP_DISCOVERY_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 3600,
    "all_vlans": True,
    "vlan_id": 1,
    "max_vlans": int(os.getenv("APP_STP_SCAN_MAX_VLANS", "64")),
}
STP_DISCOVERY_MIN_INTERVAL = 300
STP_DISCOVERY_MAX_INTERVAL = 86400
STP_DISCOVERY_MIN_MAX_VLANS = 1
STP_DISCOVERY_MAX_MAX_VLANS = 256


# ── Config drift check defaults ─────────────────────────────────────────────

CONFIG_DRIFT_CHECK_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 3600,
    "snapshot_retention_days": 90,
}
CONFIG_DRIFT_CHECK_MIN_INTERVAL = 300
CONFIG_DRIFT_CHECK_MAX_INTERVAL = 86400


# ── MAC move event retention defaults ───────────────────────────────────────

MAC_MOVE_RETENTION_DEFAULTS = {
    "interval_seconds": 3600,
    "event_retention_days": 90,
}


# ── Config backup policy bounds ─────────────────────────────────────────────

CONFIG_BACKUP_POLICY_MIN_INTERVAL = 3600
CONFIG_BACKUP_POLICY_MAX_INTERVAL = 604800
CONFIG_BACKUP_POLICY_MIN_RETENTION = 1
CONFIG_BACKUP_POLICY_MAX_RETENTION = 365


# ── Compliance check defaults ───────────────────────────────────────────────

COMPLIANCE_CHECK_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 300,
    "retention_days": 90,
}
COMPLIANCE_CHECK_MIN_INTERVAL = 60
COMPLIANCE_CHECK_MAX_INTERVAL = 86400
COMPLIANCE_ASSIGNMENT_MIN_INTERVAL = 3600
COMPLIANCE_ASSIGNMENT_MAX_INTERVAL = 604800


# ── Device-operation fan-out ─────────────────────────────────────────────────
# Concurrency cap for bulk device CLI/SSH operations: config backups, drift
# checks, compliance scans, deployments, MAC collection, discovery serial
# fetch, risk analysis. One knob because they all contend for the same
# blocking-SSH thread pool; raise with care on low-core hosts.

DEVICE_OP_CONCURRENCY = max(1, int(os.getenv("APP_DEVICE_OP_CONCURRENCY", "4") or "4"))

_DEVICE_OP_SEM: asyncio.Semaphore | None = None
_DEVICE_OP_SEM_LOOP = None


def device_op_semaphore() -> asyncio.Semaphore:
    """Process-wide semaphore capping concurrent bulk device CLI/SSH work.

    Shared by every fleet fan-out (backups, drift, compliance, deployments,
    MAC collection, discovery, risk analysis) so N simultaneous operations
    contend for ONE cap of DEVICE_OP_CONCURRENCY. Handing each operation its
    own semaphore (the old behavior) let 4×N blocking SSH threads pile onto
    the shared executor and starve the monitoring poll into false timeouts.

    Never acquire this from code that can run inside a section already
    holding it (nested acquisition deadlocks once the permits are exhausted)
    — inner per-device bounds like MAC collection's per-VLAN cap must use
    their own local semaphore. Rebuilt when the event loop changes (tests
    create a loop per case)."""
    global _DEVICE_OP_SEM, _DEVICE_OP_SEM_LOOP
    loop = asyncio.get_running_loop()
    if _DEVICE_OP_SEM is None or _DEVICE_OP_SEM_LOOP is not loop:
        _DEVICE_OP_SEM = asyncio.Semaphore(DEVICE_OP_CONCURRENCY)
        _DEVICE_OP_SEM_LOOP = loop
    return _DEVICE_OP_SEM


# ── Monitoring defaults ─────────────────────────────────────────────────────

# The values of the interface_down_alert_scope setting (see below).
INTERFACE_DOWN_ALERT_SCOPES: tuple[str, ...] = ("all", "critical", "network_links")

# Interface history tiers (netcontrol/interface_history.py): the per-poll
# samples (detail; outlast the longest billing period, 31 days, by a few
# days), their hourly and their daily rollups, each with a 95th percentile.
# Raising one costs disk: see docs/monitoring.md.
INTERFACE_RETENTION_DEFAULTS: dict[str, int] = {
    "interface_detail_retention_days": 35,
    "interface_hourly_retention_days": 60,
    "interface_daily_retention_days": 400,
}
MONITORING_DEFAULTS = {
    # On from a new install: with nothing else set up a poll is one ping of
    # each inventory host (SNMP needs a profile, SSH a service credential).
    # An install that had hosts and never saved these settings keeps polling
    # off (migration 0153).
    "enabled": True,
    "interval_seconds": 300,
    # The shortest poll interval allowed anywhere: the global interval and
    # every group or host override (netcontrol.poll_schedule). Never below
    # poll_schedule.HARD_MIN_INTERVAL_SECONDS.
    "min_interval_seconds": poll_schedule.DEFAULT_MIN_INTERVAL_SECONDS,
    "retention_days": 30,
    "cpu_threshold": 90,
    "memory_threshold": 90,
    "collect_routes": True,
    # Pull the full `show ip route` (route snapshot + churn hash) at most this
    # often; between pulls only the cheap `show ip route summary` runs, with an
    # immediate full pull whenever the summary route count changes. 0 restores
    # the legacy full-table-every-tick behavior.
    "route_full_interval_seconds": 900,
    # Route table monitoring (netcontrol/route_monitor.py): the per-prefix
    # history of each read table; alert on a default route lost, a mass
    # withdrawal (at least route_mass_withdraw_count prefixes, or
    # route_mass_withdraw_pct % of a table of at least
    # route_mass_withdraw_min_routes; 0 turns a bound off) and churn (at
    # least route_churn_threshold prefixes changed in one read; 0: off).
    "route_monitoring_enabled": True,
    "route_alert_default_lost": True,
    "route_mass_withdraw_pct": 20,
    "route_mass_withdraw_count": 100,
    "route_mass_withdraw_min_routes": 10,
    "route_churn_threshold": 50,
    "collect_vpn": True,
    # Read the CLI part of the poll (VPN and routes, one SSH session) at most
    # this often, never more often than interval_seconds; the polls between
    # carry its last result. A manual poll reads it, and so does every poll
    # of a host whose SNMP did not answer (the SSH session is then its only
    # liveness signal).
    "cli_poll_interval_seconds": 900,
    # Seconds between status polls (netcontrol/status_poll.py): a ping and
    # the interface oper status of every host the central server polls; a
    # change re-polls the host at once, so a host down is seen within
    # host_down_after_polls status polls. 0 turns it off; 10 to 3600.
    "status_poll_interval_seconds": 60,
    # Interfaces left out of the poll (netcontrol/interface_choices.py):
    # their ifType numbers, and a regular expression matched against the
    # name or alias. A per-interface choice overrides both.
    "interface_skip_types": [],
    "interface_skip_name_pattern": "",
    # Seconds between status-only reads of each topology source (Meraki,
    # Cato, AWS, Azure; netcontrol.routes.source_status): the state of its
    # devices, links and tunnels between two full collections. 0 turns
    # them off; never below min_interval_seconds. A source may set its own.
    "source_status_interval_seconds": 300,
    "escalation_enabled": True,
    "escalation_after_minutes": 30,
    "escalation_check_interval": 60,
    "default_cooldown_minutes": 15,
    # One incident for one event (netcontrol/incidents.py): the alerts of a
    # down root cause and of the hosts behind it, and the alerts of one site
    # raised within incident_window_minutes (1 to 240) of each other, are
    # grouped into one incident with one notice.
    "incidents_enabled": True,
    "incident_window_minutes": 10,
    # Run an alert's show commands when it is raised and keep the output with
    # it (netcontrol/routes/alert_commands.py), for alerts of at least this
    # severity. Off: they run only when a user asks on the alert page.
    "alert_commands_on_raise": False,
    "alert_commands_min_severity": "critical",
    # Run the diagnosis runbooks that name a new alert (netcontrol/routes/diagnosis.py).
    "diagnosis_on_alert_raise": False,
    # A host is reported down (the host_down / host_unreachable alerts) once
    # this many of its last polls in a row failed.
    "host_down_after_polls": 2,
    # An inventory host, or a collected device, link or tunnel, that changes
    # between up and down this many times within flap_window_minutes raises
    # one flapping alert that holds back its down and recovery notices
    # (netcontrol/flapping.py). 0 turns it off; 2 to 100.
    "flap_change_count": 4,
    # Also how long it must not change before the alert resolves; 5 to 1440.
    "flap_window_minutes": 30,
    # A host the central server polls whose newest stored poll is older
    # than this many of its own poll intervals raises one not_polled alert
    # (netcontrol/poll_staleness.py); 2 to 50.
    "not_polled_after_intervals": 3,
    # A remote poller (netcontrol/remote_pollers.py) with hosts that has not
    # checked in for this many global poll intervals (at least 5 minutes)
    # raises a poller_offline alert.
    "poller_offline_after_intervals": 3,
    # The poll loop of this server (netcontrol/poller_health.py) that has not
    # finished a scheduled sweep in this many poll intervals raises one
    # poller_behind alert (a monitoring alert about Plexus itself); 2 to 20.
    "poll_behind_after_intervals": 3,
    # The built-in per-host interface_down alert (a count of the down
    # interfaces): "all" raises it for any down interface, "critical" does
    # not raise it (each critical interface raises its own alert),
    # "network_links" counts only the ports that link network devices
    # (netcontrol/port_links.py). The Dashboard's interfaces down count
    # follows it (monitoring.annotate_interface_down_scope). "all" is what a
    # missing setting means, so an updated install keeps it; a new install
    # starts on "network_links" (migration 0245).
    "interface_down_alert_scope": "all",
    # Every interface with a CDP / LLDP neighbor that is an inventory host
    # counts as critical, besides the ones an operator flagged.
    "critical_links_auto": False,
    "icmp_enabled": True,
    "icmp_count": 3,
    "icmp_timeout_seconds": 2.0,
    "icmp_privileged": False,
    # A host that gave no SNMP, SSH or API answer is down when the ping ran
    # and got no reply. Off: only a failed SSH session, or a ping-only host
    # that does not answer, fails a poll.
    "icmp_down_detection": True,
    # Layer 2 health reads of the poll (netcontrol/layer2_health.py): the
    # spanning tree root and topology changes, LACP port-channel members;
    # and how many VLANs a Cisco PVST+ switch is read in besides VLAN 1.
    "stp_health_enabled": True,
    "lacp_health_enabled": True,
    "stp_max_vlans": 16,
    # Wireless controllers and access points (netcontrol/wireless_health.py):
    # read a controller host at most this often; alert on a radio at or over
    # the channel utilization threshold at that many reads in a row, on an AP
    # with that many clients (0: off), and with one summary alert when that
    # many APs of a controller go down in one read.
    "wireless_health_enabled": True,
    "wireless_interval_seconds": 900,
    "wireless_util_threshold": 80,
    "wireless_util_consecutive": 3,
    "wireless_clients_threshold": 0,
    "wireless_down_summary_min": 5,
    # DHCP pool utilization (netcontrol/dhcp_pools.py): read `show ip dhcp
    # pool` in the CLI part of the poll of Cisco IOS / IOS XE hosts and keep
    # the pools of Meraki appliances and IPAM DHCP servers; alert at these
    # levels, or under min_free free addresses (0: off). A pool smaller than
    # min_size alerts only when it is full; a level is left only
    # hysteresis_pct points below its threshold.
    "collect_dhcp_pools": True,
    "dhcp_pool_warning_pct": 80,
    "dhcp_pool_critical_pct": 95,
    "dhcp_pool_min_free": 5,
    "dhcp_pool_min_size": 8,
    "dhcp_pool_hysteresis_pct": 5,
    # QoS class statistics of Cisco IOS / IOS XE (netcontrol/qos_health.py):
    # read at most every qos_poll_interval_seconds per host, at most
    # qos_max_classes classes; a class alerts when its drops held for
    # qos_drop_consecutive reads: a priority class (priority queue, or a name
    # matching one of the qos_priority_classes globs) at any drop, another at
    # qos_drop_pct_threshold % of the offered bytes and qos_drop_min_bps;
    # class-default only with qos_alert_class_default.
    "qos_monitoring_enabled": True,
    "qos_poll_interval_seconds": 300,
    "qos_max_classes": 200,
    "qos_drop_pct_threshold": 1.0,
    "qos_drop_min_bps": 8000,
    "qos_drop_consecutive": 2,
    "qos_priority_classes": "*voice*,*video*,*voip*,*rtp*,*realtime*,*real-time*,ef,ef-*,*-ef,ef_*,*_ef,*priority*,*llq*",
    "qos_alert_class_default": False,
    # Max devices polled concurrently per cycle. Each in-flight poll borrows one
    # thread-pool worker for its blocking SSH session, so the IO executor is
    # sized to match this at startup (see netcontrol/app.py).
    "poll_concurrency": 16,
    # The ceiling of one device's poll (ping, SNMP and the SSH part): past it
    # the poll is stored as failed and its concurrency slot is freed.
    "per_host_timeout_seconds": 90,
    # Retention cleanup (DELETE of aged polls/alerts/snapshots) is a full-table
    # scan; run it at most this often rather than every poll cycle.
    "retention_interval_seconds": 3600,
    # SLA rollups: how often completed hours/days of polls are rolled up into
    # sla_metrics and every enabled SLA target is evaluated, and how long the
    # rollups are kept (longer than the 365-day SLA window the API accepts).
    "sla_rollup_interval_seconds": 3600,
    "sla_retention_days": 400,
    # Received syslog messages and SNMP traps (Monitoring > Events,
    # trap_syslog_events): kept this many days (EVENT_RETENTION_BOUNDS).
    "event_retention_days": 30,
    **INTERFACE_RETENTION_DEFAULTS,
}
# Bounds of event_retention_days: (lowest, highest) days.
EVENT_RETENTION_BOUNDS = (1, 3650)
# Bounds of the interface history settings: name -> (lowest, highest) days.
INTERFACE_RETENTION_BOUNDS = {
    "interface_detail_retention_days": (7, 365),
    "interface_hourly_retention_days": (7, 1095),
    "interface_daily_retention_days": (30, 3650),
}
# The severities of a monitoring alert, mildest first.
ALERT_SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
MONITORING_MIN_INTERVAL = 60
MONITORING_MAX_INTERVAL = 86400
# Bounds of the poll fan-out and of one device's poll (also a remote
# poller's: netcontrol.remote_poller_protocol).
POLL_CONCURRENCY_MIN = 1
POLL_CONCURRENCY_MAX = 256
PER_HOST_TIMEOUT_MIN = 5
PER_HOST_TIMEOUT_MAX = 3600


# ── Cisco FDM (Firepower Device Manager) REST-API polling ───────────────────
# Polls FDM-managed FTDs over their on-box REST API and feeds the same
# monitoring pipeline as SNMP. Disabled by default; opt hosts in via
# hosts.fdm_api_enabled. poll_concurrency is deliberately lower than SNMP's
# (each FTD caps at 5 shared HTTPS sessions, so we keep one session per host
# and a modest fan-out across the fleet).
FDM_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 300,
    "poll_concurrency": 8,
    "per_host_timeout_seconds": 60,
    "api_version": "latest",
}


# ── Outbound syslog defaults ────────────────────────────────────────────────

SYSLOG_DEFAULTS = {
    "enabled": False,
    "host": "",
    "port": 514,
    "protocol": "udp",
    "facility": "local0",
    "level": "INFO",
    "app_name": "plexus",
}
SYSLOG_FACILITIES = {
    "kern",
    "user",
    "mail",
    "daemon",
    "auth",
    "syslog",
    "lpr",
    "news",
    "uucp",
    "cron",
    "local0",
    "local1",
    "local2",
    "local3",
    "local4",
    "local5",
    "local6",
    "local7",
}
SYSLOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


# ── Auth & login defaults ───────────────────────────────────────────────────

DEFAULT_LOGIN_RULES = {
    "max_attempts": 5,
    "lockout_time": 900,
    "rate_limit_window": 60,
    "rate_limit_max": 10,
    # Idle session timeout in seconds. Sessions are bumped to "active" on each
    # authenticated request; if no requests arrive within this window the next
    # request is rejected with 401. Users with `session_never_expires` bypass
    # this entirely. Set to 0 to disable idle-timeout enforcement globally.
    "session_idle_timeout": 1800,
    # Days without a sign-in or AI access token use after which an enabled
    # external account (LDAP, RADIUS, TACACS+, OIDC, SAML) is disabled
    # (netcontrol.idle_accounts). 0 turns the rule off.
    "external_idle_days": 90,
}

# Global API rate-limit defaults - applied to all authenticated API endpoints
# beyond login.  Limits state-changing methods (POST/PUT/DELETE) more tightly
# than read-only (GET).
DEFAULT_API_RATE_LIMIT = {
    "enabled": True,
    "window": 60,  # sliding window in seconds
    "max_read": 120,  # GET requests per window per IP
    "max_write": 40,  # POST/PUT/DELETE requests per window per IP
}
API_RATE_LIMIT = {
    "enabled": _env_flag("APP_API_RATE_LIMIT_ENABLED", DEFAULT_API_RATE_LIMIT["enabled"]),
    "window": int(os.getenv("APP_API_RATE_LIMIT_WINDOW", str(DEFAULT_API_RATE_LIMIT["window"]))),
    "max_read": int(os.getenv("APP_API_RATE_LIMIT_MAX_READ", str(DEFAULT_API_RATE_LIMIT["max_read"]))),
    "max_write": int(os.getenv("APP_API_RATE_LIMIT_MAX_WRITE", str(DEFAULT_API_RATE_LIMIT["max_write"]))),
}

AUTH_CONFIG_DEFAULTS = {
    "provider": "local",
    "default_credential_id": None,
    # service_credential_id is the Plexus service-account credential used by
    # background work (monitoring polls, scheduled SNMP discovery). Distinct
    # from default_credential_id, which is the per-user job-launch default.
    "service_credential_id": None,
    "job_retention_days": 30,
    # Per-object change log (object_changes) retention; see docs/change-log.md.
    "change_log_retention_days": 90,
    "radius": {
        "enabled": False,
        "server": "",
        "port": 1812,
        "secret": "",
        "timeout": 5,
        # Blast-RADIUS (CVE-2024-3596) mitigation: send Message-Authenticator
        # in Access-Requests and require it on replies. On by default; a
        # server predating the CVE response may not echo the attribute, which
        # fails every login until the admin turns this off. A server set up
        # before the setting existed keeps it off (_stored_auth_config).
        "enforce_message_authenticator": True,
        "fallback_to_local": True,
        "fallback_on_reject": False,
        "default_group_ids": [],
    },
    "tacacs": {
        "enabled": False,
        "server": "",
        "port": 49,
        "secret": "",
        "timeout": 5,
        # Authentication method inside the TACACS+ exchange. ``ascii`` is the
        # interactive login flow IOS uses (server prompts, client answers);
        # ``pap`` sends the password in the START packet. Both travel inside
        # the obfuscated body; ISE accepts either.
        "authen_type": "ascii",
        # After a PASS, send an exec authorization request (service=shell
        # cmd=) and require it to PASS too. The reply's AV pairs drive the
        # role mapping below. Off = authenticate only, RADIUS-style (no role
        # assertion, roles managed locally).
        "authorize": True,
        "service": "shell",
        # AV pair name whose value (admin|user) sets the Plexus role. Add it
        # as a custom attribute on the ISE TACACS profile.
        "role_attribute": "plexus-role",
        # Fallback rule: priv-lvl >= this maps to admin (0 disables).
        "admin_priv_lvl": 15,
        "default_role": "user",
        "fallback_to_local": True,
        "fallback_on_reject": False,
        "default_group_ids": [],
    },
    "ldap": {
        "enabled": False,
        "server": "",
        "port": 636,
        "use_ssl": True,
        # STARTTLS on the plaintext port (mutually exclusive with use_ssl,
        # which takes precedence). Without either, credentials transit clear.
        "use_starttls": False,
        # The opt-in a connection without SSL or STARTTLS needs: without it
        # the save is refused and no connection is opened. Only kept while
        # both are off, so turning TLS off later asks for it again.
        "allow_cleartext": False,
        # OpenLDAP certificate policy for ldaps/STARTTLS connections.
        "tls_verify": "demand",
        # Optional CA bundle path for internal PKI; empty = system trust store.
        "ca_cert_file": "",
        "bind_dn": "",
        "bind_password": "",
        "base_dn": "",
        "user_search_filter": "(sAMAccountName={username})",
        # The entry attribute that names the Plexus account (sAMAccountName,
        # uid); empty = the name as it was typed at sign-in.
        "username_attribute": "",
        "user_dn_template": "",
        "group_search_base": "",
        "group_search_filter": "(&(objectClass=group)(member={user_dn}))",
        "admin_group_dn": "",
        "default_role": "user",
        "timeout": 10,
        "fallback_to_local": True,
        "fallback_on_reject": False,
        "default_group_ids": [],
        # How often (minutes) signed-in LDAP accounts are checked against the
        # directory with the service account (netcontrol/ldap_recheck.py);
        # 0 = off, other values LDAP_RECHECK_MIN_MINUTES..LDAP_RECHECK_MAX_MINUTES.
        "recheck_interval_minutes": 60,
    },
    # OpenID Connect single sign-on: an additional sign-in method next to the
    # password form, not a value of "provider" (netcontrol/oidc.py, the
    # /api/auth/oidc/* routes in routes/auth.py, docs/sso-oidc.md).
    "oidc": {
        "enabled": False,
        "issuer": "",
        "client_id": "",
        # The client secret encrypted with routes.crypto (as the Meraki
        # webhook secret is). The API shows it masked as "client_secret";
        # empty = a public client.
        "client_secret_enc": "",
        "token_auth_method": "client_secret_basic",
        "scopes": "openid profile email",
        "username_claim": "preferred_username",
        # Only read when the username claim is "email": accept a token
        # without the email_verified claim (an explicit false never passes).
        "allow_unverified_email": False,
        "display_name_claim": "name",
        "groups_claim": "groups",
        "admin_groups": [],
        "default_role": "user",
        "default_group_ids": [],
        "sync_groups": False,
        # [{"group": <claim value>, "access_group_id": <int>}], at most 200.
        "group_mappings": [],
        "button_label": "Sign in with SSO",
        # Display only: the login page leads with the SSO button.
        "primary": False,
        # Empty = derived from the request (scheme as the HTTPS redirect
        # middleware reads it, Host, plus /api/auth/oidc/callback).
        "redirect_uri": "",
        "ca_cert_file": "",
    },
    # SAML 2.0 single sign-on, next to OIDC (netcontrol/saml.py, the
    # /api/auth/saml/* routes in routes/auth.py, docs/sso-saml.md). The
    # role and access group keys mean what they mean for OIDC.
    "saml": {
        "enabled": False,
        "idp_entity_id": "",
        # HTTP-Redirect SingleSignOnService location.
        "idp_sso_url": "",
        # PEM signing certificates (several during a rollover), at most 5.
        "idp_certs": [],
        # Where the metadata was imported from (the admin can re-import).
        "idp_metadata_url": "",
        # Empty = derived from the request (/api/auth/saml/metadata and
        # /api/auth/saml/acs on the host the browser used).
        "sp_entity_id": "",
        "acs_url": "",
        "ca_cert_file": "",
        # Empty username attribute = the email attribute, else the NameID.
        "username_attribute": "",
        "email_attribute": "",
        "display_name_attribute": "",
        "groups_attribute": "groups",
        # The attribute the account is bound to; empty = the NameID (the
        # username when the NameID is transient).
        "subject_attribute": "",
        # AuthnContextClassRef values, one of which the IdP must assert (and
        # is asked for); empty = any.
        "required_authn_context": [],
        "admin_groups": [],
        "default_role": "user",
        "default_group_ids": [],
        "sync_groups": False,
        "group_mappings": [],
        "button_label": "Sign in with SAML",
        "primary": False,
    },
}

OIDC_MAX_GROUP_MAPPINGS = 200
OIDC_BUTTON_LABEL_MAX = 60
SAML_MAX_CERTS = 5
# An LDAP attribute description without options (RFC 4512), or nothing.
_LDAP_ATTRIBUTE_NAME = re.compile(r"(?:[A-Za-z][A-Za-z0-9-]{0,63})?")
SAML_MAX_AUTHN_CONTEXTS = 10
_OIDC_TOKEN_AUTH_METHODS = {"client_secret_basic", "client_secret_post"}

_LDAP_TLS_VERIFY_LEVELS = {"never", "allow", "try", "demand", "hard"}
# The range of ldap.recheck_interval_minutes other than 0 (off).
LDAP_RECHECK_MIN_MINUTES = 5
LDAP_RECHECK_MAX_MINUTES = 1440
_EXTERNAL_AUTH_ROLES = {"user", "admin"}
_TACACS_AUTHEN_TYPES = {"ascii", "pap"}
_AUTH_PROVIDERS = {"local", "radius", "ldap", "tacacs"}

# ── Feature Catalog ──────────────────────────────────────────────────────────
# Single source of truth for feature keys. `gateable` entries are eligible for
# per-user access-group permissions (FEATURE_FLAGS); `visible_in_nav` entries
# may be hidden globally by admins (FEATURE_VISIBILITY_CATALOG). Keys match the
# frontend nav `data-page` attribute. Dashboard is gateable but cannot be
# hidden globally; pure frontend nav aliases (configuration, change-management,
# floor-plan) are hideable but have no dedicated backend route to gate.
_FEATURE_CATALOG = [
    {"key": "dashboard", "label": "Dashboard", "gateable": True, "writable": False, "visible_in_nav": False},
    {"key": "inventory", "label": "Inventory", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "ipam", "label": "IPAM", "gateable": True, "writable": True, "visible_in_nav": True},
    # Racks, cables, patch panels and power: read with dcim, change with
    # dcim.write (docs/dcim.md).
    {"key": "dcim", "label": "DCIM", "gateable": True, "writable": True, "visible_in_nav": True},
    # Sync with NetBox, Nautobot and ServiceNow: read with sync, jobs changed
    # and run with sync.write (docs/sync-framework.md).
    {"key": "sync", "label": "Sync", "gateable": True, "writable": True, "visible_in_nav": True},
    # Circuits, providers, provider networks and circuit types (docs/circuits.md).
    {"key": "circuits", "label": "Circuits", "gateable": True, "writable": True, "visible_in_nav": True},
    # Routing objects (intended BGP state): read with routing, change with
    # routing.write (docs/routing.md).
    {"key": "routing", "label": "Routing", "gateable": True, "writable": True, "visible_in_nav": True},
    # Clusters and virtual machines: read with virtualization, change with
    # virtualization.write (docs/virtualization.md).
    {"key": "virtualization", "label": "Virtualization", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "playbooks", "label": "Playbooks", "gateable": True, "writable": True, "visible_in_nav": True},
    # jobs.approve: approve or deny jobs whose playbook needs approval
    # (docs/jobs.md#approvals). Granted on its own, not with jobs.write.
    {
        "key": "jobs",
        "label": "Jobs",
        "gateable": True,
        "writable": True,
        "visible_in_nav": True,
        "extra_keys": ["approve"],
    },
    {"key": "templates", "label": "Templates", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "credentials", "label": "Credentials", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "topology", "label": "Topology", "gateable": True, "writable": True, "visible_in_nav": True},
    {
        "key": "cloud-visibility",
        "label": "Cloud Visibility",
        "gateable": True,
        "writable": True,
        "visible_in_nav": True,
    },
    {"key": "monitoring", "label": "Monitoring", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "configuration", "label": "Configuration", "gateable": False, "writable": False, "visible_in_nav": True},
    {"key": "config-drift", "label": "Config Drift", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "config-backups", "label": "Config Backups", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "compliance", "label": "Compliance", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "change-management", "label": "Changes", "gateable": False, "writable": False, "visible_in_nav": True},
    {"key": "risk-analysis", "label": "Risk Analysis", "gateable": True, "writable": True, "visible_in_nav": True},
    # Reports, the audit and bandwidth billing: read with reports (which also
    # generates and saves reports); audit runs, schedules and overrides and
    # billing circuits and periods are changed with reports.write
    # (docs/reports.md, docs/compliance.md).
    {"key": "reports", "label": "Reports", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "graph-templates", "label": "Graph Templates", "gateable": True, "writable": True, "visible_in_nav": True},
    # MAC and ARP tables: read with mac-tracking. A collection also needs
    # inventory.write and the cleanup an admin, so there is no .write key.
    {"key": "mac-tracking", "label": "MAC Tracking", "gateable": True, "writable": False, "visible_in_nav": True},
    {"key": "software", "label": "Software Versions", "gateable": True, "writable": True, "visible_in_nav": True},
    # End-of-life notices and support contracts (Software > Lifecycle): read
    # with lifecycle, change with lifecycle.write (docs/hardware-lifecycle.md).
    {"key": "lifecycle", "label": "Hardware Lifecycle", "gateable": True, "writable": True, "visible_in_nav": True},
    {
        "key": "traffic-analysis",
        "label": "Traffic Analysis",
        "gateable": True,
        "writable": False,
        "visible_in_nav": True,
    },
    {"key": "upgrades", "label": "Software Upgrades", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "deployments", "label": "Deployments", "gateable": True, "writable": True, "visible_in_nav": True},
    # Every federation route is admin only (docs/federation.md), so there is no
    # federation.write to grant.
    {"key": "federation", "label": "Federation", "gateable": True, "writable": False, "visible_in_nav": True},
    {"key": "floor-plan", "label": "Floor Plans", "gateable": True, "writable": True, "visible_in_nav": True},
    {"key": "lab", "label": "Lab / Digital Twin", "gateable": True, "writable": True, "visible_in_nav": True},
    # Regions, sites and tenants (docs/locations-and-tenancy.md): read with
    # the key, changed by admins like the other admin catalogues.
    {"key": "organization", "label": "Organization", "gateable": True, "writable": False, "visible_in_nav": True},
    # Read-only GraphQL API (/api/graphql); each field also needs the feature
    # its REST counterpart needs (docs/graphql-api.md). No nav page.
    {"key": "graphql", "label": "GraphQL API", "gateable": True, "writable": False, "visible_in_nav": False},
    # Run Plexus commands from Slack, Webex and Teams as the mapped user; each
    # command also needs its own feature (docs/chatops.md). No nav page.
    {"key": "chatops", "label": "ChatOps", "gateable": True, "writable": False, "visible_in_nav": False},
    # External secrets providers (docs/secrets-providers.md): read with the
    # key; only admins add, change, delete and test them, so there is no
    # .write key. Settings tab.
    {
        "key": "secrets-providers",
        "label": "Secrets Providers",
        "gateable": True,
        "writable": False,
        "visible_in_nav": False,
    },
]

FEATURE_FLAGS = (
    [e["key"] for e in _FEATURE_CATALOG if e["gateable"]]
    + [f"{e['key']}.write" for e in _FEATURE_CATALOG if e["gateable"] and e["writable"]]
    # Further per-feature permissions (``<key>.<name>``, e.g. jobs.approve).
    + [f"{e['key']}.{extra}" for e in _FEATURE_CATALOG if e["gateable"] for extra in e.get("extra_keys", ())]
)

FEATURE_VISIBILITY_CATALOG = [{"key": e["key"], "label": e["label"]} for e in _FEATURE_CATALOG if e["visible_in_nav"]]

FEATURE_VISIBILITY_KEYS = {entry["key"] for entry in FEATURE_VISIBILITY_CATALOG}

# Experimental features hidden from the nav on a fresh install (no stored
# feature_visibility setting yet). They remain fully routable and gateable;
# the pages carry a "not yet tested" disclaimer. Admins can re-enable them
# under Settings -> Features, after which the stored setting takes over.
DEFAULT_HIDDEN_FEATURES = ["cloud-visibility", "federation"]


def _sanitize_feature_visibility(hidden: list) -> list[str]:
    """Filter input to only known visibility keys, preserving catalog order."""
    if not isinstance(hidden, (list, tuple, set)):
        return []
    requested = {str(k) for k in hidden if isinstance(k, str)}
    valid = requested & FEATURE_VISIBILITY_KEYS
    return [entry["key"] for entry in FEATURE_VISIBILITY_CATALOG if entry["key"] in valid]


RADIUS_DICTIONARY_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "routes", "radius.dictionary")
# Normalize so the path resolves correctly from netcontrol/routes/state.py -> project_root/routes/
RADIUS_DICTIONARY_FILE = os.path.normpath(RADIUS_DICTIONARY_FILE)

JOB_RETENTION_MIN_DAYS = 30
CHANGE_LOG_RETENTION_MIN_DAYS = 1
CHANGE_LOG_RETENTION_MAX_DAYS = 3650
JOB_RETENTION_CLEANUP_INTERVAL_SECONDS = 60 * 60 * 6


# ── Mutable config state (populated at startup, mutated by admin routes) ────

# Per-client tracker maps are keyed by client address, so each is capped at
# this many keys (expired entries go first, then the least recently written).
TRACKER_MAX_ENTRIES = 100_000


def lockout_expired(_ip: str, unlock_at: float, now: float) -> bool:
    """A ``LOCKED_OUT`` entry whose lockout has ended."""
    return now >= unlock_at


def login_attempts_expired(ip: str, attempts: list[float], now: float) -> bool:
    """A ``LOGIN_ATTEMPTS`` entry no window still looks at (kept while the
    address is locked out)."""
    if ip in LOCKED_OUT:
        return False
    ttl = max(int(LOGIN_RULES.get("lockout_time", 900)), int(LOGIN_RULES.get("rate_limit_window", 60)))
    return not attempts or (now - max(attempts)) > ttl


def rate_limit_entry_expired(_key: str, stamps: list[float], now: float) -> bool:
    """An ``API_RATE_LIMIT_TRACKER`` entry whose newest hit left the window."""
    window = max(1, int(API_RATE_LIMIT.get("window", 60)))
    return not stamps or (now - stamps[-1]) > window


# Login lockout state - keyed by client IP. ``LOGIN_ATTEMPTS`` holds failure
# timestamps, ``LOCKED_OUT`` the time each lockout ends.
LOGIN_ATTEMPTS: dict = BoundedDict(TRACKER_MAX_ENTRIES, login_attempts_expired)
LOCKED_OUT: dict = BoundedDict(TRACKER_MAX_ENTRIES, lockout_expired)


def sso_failure_audits_expired(_ip: str, stamps: list[float], now: float) -> bool:
    """An ``SSO_FAILURE_AUDITS`` entry whose newest row left the window."""
    return not stamps or (now - stamps[-1]) > max(1, int(LOGIN_RULES.get("lockout_time", 900)))


# Audit rows written for single sign-on callback failures that do not count
# toward the lockout (a request any website can make a browser send must not
# lock its address out). Keyed by client IP, value the times of those rows:
# an address gets at most ``max_attempts`` of them per ``lockout_time``, what
# the password form can write before it locks.
SSO_FAILURE_AUDITS: dict = BoundedDict(TRACKER_MAX_ENTRIES, sso_failure_audits_expired)

# "Username already taken" answers of self-registration. Keyed by client IP,
# value the times of those answers: an address gets at most ``max_attempts``
# of them per ``lockout_time``, so the form cannot be used to list the
# account names. Entries expire like the single sign-on audit times above.
REGISTER_NAME_TAKEN: dict = BoundedDict(TRACKER_MAX_ENTRIES, sso_failure_audits_expired)

# Global API rate-limit state - keyed by client IP (and by MCP auth-failure
# keys). Each value is a list of ``time.time()`` timestamps of recent requests.
API_RATE_LIMIT_TRACKER: dict[str, list[float]] = BoundedDict(TRACKER_MAX_ENTRIES, rate_limit_entry_expired)
API_RATE_LIMIT_LOCK: asyncio.Lock | None = None  # initialised at startup

# Per-username password sign-in failures (on top of the per-IP limit above).
# Not a lock: after USERNAME_FAILURE_FREE_ATTEMPTS failures each further
# attempt for that username waits 1 s, 2 s, 4 s ... up to
# USERNAME_FAILURE_MAX_DELAY, then runs as usual, so an attacker cannot lock
# the real user out. A success, or USERNAME_FAILURE_RESET_SECONDS without a
# failure, clears it. Keyed by the lower-cased username (unknown usernames
# too); value ``[failures, last_failure_at, next_slot_at]``.
USERNAME_FAILURE_FREE_ATTEMPTS = 3
USERNAME_FAILURE_BASE_DELAY = 1.0
USERNAME_FAILURE_MAX_DELAY = 30.0
USERNAME_FAILURE_RESET_SECONDS = 900


def username_failures_expired(_key: str, entry: list[float], now: float) -> bool:
    """A ``LOGIN_USERNAME_FAILURES`` entry past its reset window."""
    return now - entry[1] > USERNAME_FAILURE_RESET_SECONDS and now >= entry[2]


LOGIN_USERNAME_FAILURES: dict = BoundedDict(TRACKER_MAX_ENTRIES, username_failures_expired)

# The last result of the database probe behind the public ``/api/health``
# (``app._db_probe_error``): ``error`` is the exception class name of a failed
# probe, ``None`` when the database answered; the result is served until
# ``expires`` (``time.monotonic()``). Not ready until the first probe ran.
HEALTH_PROBE: dict = {"error": "NotProbed", "expires": 0.0}

LOGIN_RULES = dict(DEFAULT_LOGIN_RULES)
AUTH_CONFIG = dict(AUTH_CONFIG_DEFAULTS)

# The providers a password sign-in asks; one of them at a time, named by
# the ``provider`` setting.
_PASSWORD_PROVIDERS = ("radius", "tacacs", "ldap")
_SSO_PROVIDERS = ("oidc", "saml")


def sign_in_in_use(provider: str, auth_config: dict) -> bool:
    """Whether an account of ``provider`` (a ``users.auth_provider`` value)
    can sign in with these settings. A local account ("" or "local") always
    can. RADIUS, TACACS+ and LDAP are asked only while they are the
    password provider and enabled; OIDC and SAML while they are enabled.
    A name that is none of these has no sign-in."""
    provider = provider or "local"
    if provider == "local":
        return True
    enabled = bool((auth_config.get(provider) or {}).get("enabled"))
    if provider in _PASSWORD_PROVIDERS:
        return enabled and auth_config.get("provider", "local") == provider
    return enabled and provider in _SSO_PROVIDERS


DISCOVERY_SYNC_CONFIG = dict(DISCOVERY_SYNC_DEFAULTS)
SNMP_DISCOVERY_CONFIG = dict(SNMP_DISCOVERY_DEFAULTS)
SNMP_DISCOVERY_PROFILES: dict[int, dict] = {}
SNMP_PROFILES: dict[str, dict] = {}
GROUP_SNMP_ASSIGNMENTS: dict[int, str] = {}
TOPOLOGY_DISCOVERY_CONFIG = dict(TOPOLOGY_DISCOVERY_DEFAULTS)
MAC_TRACKING_CONFIG = dict(MAC_TRACKING_DEFAULTS)
STP_DISCOVERY_CONFIG = dict(STP_DISCOVERY_DEFAULTS)
CONFIG_DRIFT_CHECK_CONFIG = dict(CONFIG_DRIFT_CHECK_DEFAULTS)
MAC_MOVE_RETENTION_CONFIG = dict(MAC_MOVE_RETENTION_DEFAULTS)
COMPLIANCE_CHECK_CONFIG = dict(COMPLIANCE_CHECK_DEFAULTS)
MONITORING_CONFIG = dict(MONITORING_DEFAULTS)
FDM_CONFIG = dict(FDM_DEFAULTS)
SYSLOG_CONFIG = dict(SYSLOG_DEFAULTS)
# SIEM audit-event forwarding sinks. List of siem_forwarder.SinkConfig
# (loaded at startup; mutated by /api/admin/siem-sinks endpoints).
SIEM_SINKS: list = []
# Outbound alert notification channels. List of
# notification_channels.ChannelConfig (loaded at startup; mutated by
# /api/admin/notification-channels endpoints). NOTIFICATION_DEFAULT_CHANNEL_IDS
# are the channels used for alerts not tied to a user rule.
NOTIFICATION_CHANNELS: list = []
NOTIFICATION_DEFAULT_CHANNEL_IDS: list[str] = []
# Notification routing rules (notification_channels.RouteRule, in order):
# an alert that matches one also goes to its channels.
NOTIFICATION_ROUTES: list = []
# ``notification_channels.queue_down_summary``; 0: one notice per alert.
NOTIFICATION_DOWN_SUMMARY_LIMIT: int = 10
FEATURE_VISIBILITY_HIDDEN: list[str] = list(DEFAULT_HIDDEN_FEATURES)

CLOUD_FLOW_SYNC_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 300,  # 5 minutes
    "lookback_minutes": 15,
}

CLOUD_FLOW_SYNC_MIN_INTERVAL = 60
CLOUD_FLOW_SYNC_MAX_INTERVAL = 3600

CLOUD_FLOW_SYNC_CONFIG: dict = dict(CLOUD_FLOW_SYNC_DEFAULTS)

CLOUD_SYNC_STATUS_DEFAULTS = {
    "last_run_at": "",
    "source": "",
    "scope": "",
    "account_id": None,
    "account_name": "",
    "ok": None,
    "ingested": 0,
    "accounts_processed": 0,
    "error_count": 0,
    "errors": [],
}

CLOUD_FLOW_SYNC_STATUS: dict = dict(CLOUD_SYNC_STATUS_DEFAULTS)

CLOUD_TRAFFIC_METRIC_SYNC_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 300,  # 5 minutes
    "lookback_minutes": 15,
    "retention_hours": 168,  # 7 days of metric samples
}

CLOUD_TRAFFIC_METRIC_SYNC_MIN_INTERVAL = 60
CLOUD_TRAFFIC_METRIC_SYNC_MAX_INTERVAL = 3600

CLOUD_TRAFFIC_METRIC_SYNC_CONFIG: dict = dict(CLOUD_TRAFFIC_METRIC_SYNC_DEFAULTS)
CLOUD_TRAFFIC_METRIC_SYNC_STATUS: dict = dict(CLOUD_SYNC_STATUS_DEFAULTS)

# Scheduled topology discovery refresh: without it, topology and policy-rule
# snapshots go stale the moment infrastructure changes (discovery is otherwise
# manual-only). Inventory describe/list calls are free on all three providers.
CLOUD_DISCOVERY_SYNC_DEFAULTS = {
    "enabled": False,
    "interval_seconds": 3600,  # hourly
}

CLOUD_DISCOVERY_SYNC_MIN_INTERVAL = 300
CLOUD_DISCOVERY_SYNC_MAX_INTERVAL = 86400

CLOUD_DISCOVERY_SYNC_CONFIG: dict = dict(CLOUD_DISCOVERY_SYNC_DEFAULTS)

# Scheduled collection of the integration sources (Meraki organizations, Cato
# accounts, Cisco FMCs, Palo Alto Panoramas, Appgate SDP collectives, OPNsense
# firewalls): without
# it a source is only collected when someone clicks Collect, and its map and
# availability go stale. ``interval_seconds`` is the default interval; a source
# can override it (``meraki_orgs.collect_interval_seconds``).
SOURCE_COLLECTION_SYNC_DEFAULTS = {
    "enabled": True,
    "interval_seconds": 3600,  # hourly
}

SOURCE_COLLECTION_SYNC_MIN_INTERVAL = 300
SOURCE_COLLECTION_SYNC_MAX_INTERVAL = 86400

SOURCE_COLLECTION_SYNC_CONFIG: dict = dict(SOURCE_COLLECTION_SYNC_DEFAULTS)

# Near-real-time Meraki alerts (``netcontrol.routes.meraki_alerts``): a short
# poll of every Meraki organization's assurance alerts, and an optional
# webhook receiver. ``webhook_secret_enc`` is the shared secret encrypted
# with ``routes.crypto``; the receiver answers 404 until one is set and
# ``webhook_enabled`` is on. ``excluded_sources`` are ``meraki_orgs`` ids
# that are not polled (their webhooks are still accepted).
MERAKI_ALERTS_DEFAULTS: dict = {
    "poll_enabled": True,
    "interval_seconds": 60,
    "webhook_enabled": False,
    "webhook_secret_enc": "",
    "excluded_sources": [],
    # A webhook-only alert with no recovery event is closed after this long.
    "webhook_open_ttl_hours": 24,
}

MERAKI_ALERTS_MIN_INTERVAL = 30
MERAKI_ALERTS_MAX_INTERVAL = 3600

MERAKI_ALERTS_CONFIG: dict = dict(MERAKI_ALERTS_DEFAULTS)

IPAM_SYNC_DEFAULTS = {
    "enabled": True,
    "interval_seconds": 1800,  # 30 minutes
}

IPAM_SYNC_MIN_INTERVAL = 300  # 5 minutes
IPAM_SYNC_MAX_INTERVAL = 86400  # 24 hours

IPAM_SYNC_CONFIG: dict = dict(IPAM_SYNC_DEFAULTS)

# Utilization snapshots of every subnet and the subnet fill alerts
# (netcontrol/ipam_snapshots.py; auth setting "ipam_snapshot").
IPAM_SNAPSHOT_DEFAULTS = {
    "enabled": True,
    "interval_hours": 24,
    "alerts_enabled": True,
    "warning_pct": 80,
    "critical_pct": 90,
    # Also a warning when the forecast reaches critical_pct within this many
    # days; 0: no forecast alert.
    "forecast_days": 30,
}

IPAM_SNAPSHOT_MIN_HOURS = 1
IPAM_SNAPSHOT_MAX_HOURS = 168  # a week
IPAM_SNAPSHOT_MAX_FORECAST_DAYS = 365

IPAM_SNAPSHOT_CONFIG: dict = dict(IPAM_SNAPSHOT_DEFAULTS)

# The scheduled run of the single point of failure check
# (netcontrol/routes/single_points.py; auth setting "single_point_schedule").
SINGLE_POINT_SCHEDULE_DEFAULTS = {"enabled": False, "interval_hours": 24}
SINGLE_POINT_SCHEDULE_MIN_HOURS = 1
SINGLE_POINT_SCHEDULE_MAX_HOURS = 168  # a week

SINGLE_POINT_SCHEDULE_CONFIG: dict = dict(SINGLE_POINT_SCHEDULE_DEFAULTS)

# The CDP / LLDP discovery crawl (netcontrol/discovery_crawl.py; auth setting
# "discovery_crawl"): from the seed devices out to max_hops neighbors, inside
# address_ranges only, its finds listed for review before they are added.
DISCOVERY_CRAWL_DEFAULTS: dict = {
    "enabled": False,
    "interval_hours": 24,
    "seed_host_ids": [],
    "seed_group_ids": [],
    "max_hops": 2,
    "address_ranges": [],
    "max_devices": 200,
}

DISCOVERY_CRAWL_MIN_HOURS = 1
DISCOVERY_CRAWL_MAX_HOURS = 168  # a week
DISCOVERY_CRAWL_MAX_HOPS = 6
DISCOVERY_CRAWL_MAX_DEVICES = 2000
DISCOVERY_CRAWL_MAX_RANGES = 64
DISCOVERY_CRAWL_MAX_SEEDS = 500

DISCOVERY_CRAWL_CONFIG: dict = dict(DISCOVERY_CRAWL_DEFAULTS)

DHCP_SYNC_DEFAULTS = {
    "enabled": True,
    "interval_seconds": 1800,  # 30 minutes
}

DHCP_SYNC_MIN_INTERVAL = 300
DHCP_SYNC_MAX_INTERVAL = 86400

DHCP_SYNC_CONFIG: dict = dict(DHCP_SYNC_DEFAULTS)


# ── NetFlow / sFlow collector defaults ───────────────────────────────────────
# Persisted via auth_settings key "flow_collector" so port/retention can be
# changed from the Settings UI without an APP_* env-var restart. The on-disk
# value (if any) overrides these defaults; env vars only seed the very first
# boot, after which the DB row is the source of truth.

FLOW_COLLECTOR_DEFAULTS = {
    "enabled": False,
    "netflow_port": 2055,
    "sflow_port": 6343,  # set to 0 to disable the sFlow listener
    "retention_hours": 48,
    "summary_retention_days": 90,
    "aggregation_interval_seconds": 3600,
}

FLOW_COLLECTOR_MIN_AGG_INTERVAL = 60
FLOW_COLLECTOR_MAX_AGG_INTERVAL = 86400
FLOW_COLLECTOR_MIN_RETENTION_HOURS = 1
FLOW_COLLECTOR_MAX_RETENTION_HOURS = 24 * 365  # 1 year ceiling


def _sanitize_flow_collector_config(data: dict | None) -> dict:
    cfg = dict(FLOW_COLLECTOR_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        try:
            netflow_port = int(data.get("netflow_port", cfg["netflow_port"]))
            if 1 <= netflow_port <= 65535:
                cfg["netflow_port"] = netflow_port
        except (TypeError, ValueError) as exc:
            LOGGER.warning("flow collector config: invalid netflow_port, keeping default: %s", exc)
        try:
            sflow_port = int(data.get("sflow_port", cfg["sflow_port"]))
            # 0 is a sentinel meaning "do not bind sFlow"
            if sflow_port == 0 or 1 <= sflow_port <= 65535:
                cfg["sflow_port"] = sflow_port
        except (TypeError, ValueError) as exc:
            LOGGER.warning("flow collector config: invalid sflow_port, keeping default: %s", exc)
        try:
            ret_hours = int(data.get("retention_hours", cfg["retention_hours"]))
            cfg["retention_hours"] = max(
                FLOW_COLLECTOR_MIN_RETENTION_HOURS,
                min(FLOW_COLLECTOR_MAX_RETENTION_HOURS, ret_hours),
            )
        except (TypeError, ValueError) as exc:
            LOGGER.warning("flow collector config: invalid retention_hours, keeping default: %s", exc)
        try:
            summary_days = int(data.get("summary_retention_days", cfg["summary_retention_days"]))
            cfg["summary_retention_days"] = max(1, min(3650, summary_days))
        except (TypeError, ValueError) as exc:
            LOGGER.warning("flow collector config: invalid summary_retention_days, keeping default: %s", exc)
        try:
            agg = int(data.get("aggregation_interval_seconds", cfg["aggregation_interval_seconds"]))
            cfg["aggregation_interval_seconds"] = max(
                FLOW_COLLECTOR_MIN_AGG_INTERVAL,
                min(FLOW_COLLECTOR_MAX_AGG_INTERVAL, agg),
            )
        except (TypeError, ValueError) as exc:
            LOGGER.warning("flow collector config: invalid aggregation_interval_seconds, keeping default: %s", exc)
    return cfg


FLOW_COLLECTOR_CONFIG: dict = dict(FLOW_COLLECTOR_DEFAULTS)


# ── Syslog / SNMP trap event receivers ───────────────────────────────────────
# The inbound UDP listeners in metrics_engine (not SYSLOG_CONFIG, which is the
# outbound application-log forwarder). Persisted via auth_settings key
# "event_receivers"; the listeners start with Plexus when enabled. The
# defaults are unprivileged ports because the container runs as a non-root
# user: docker-compose publishes host 162 -> 10162 and 1514 -> 1514.

EVENT_RECEIVER_DEFAULTS = {
    "syslog_enabled": False,
    "syslog_port": 1514,
    "trap_enabled": False,
    "trap_port": 10162,
    # Raise alerts from the syslog rules.
    "syslog_alerts": True,
    # A configuration-change message triggers a config backup and drift check.
    "config_change_trigger": True,
    # A link-down / reload message triggers an immediate re-poll of the host.
    "repoll_trigger": True,
    # An OPNsense gateway / CARP / VPN / config message triggers an immediate
    # collection of the firewall's topology source.
    "recollect_trigger": True,
    # OPNsense firewall log (filterlog) lines are summed per rule as live
    # pass / block evidence; off: they are dropped (never stored raw).
    "filterlog_evidence": True,
    # Syslog over TCP (RFC 6587) and TLS (RFC 5425): netcontrol.syslog_stream.
    # A TCP or TLS source address cannot be forged; the TLS listener needs a
    # stored server certificate (netcontrol.syslog_tls).
    "syslog_tcp_enabled": False,
    "syslog_tcp_port": 1514,
    "syslog_tls_enabled": False,
    "syslog_tls_port": 6514,
    # Mutual TLS: only devices with a certificate the stored client CA signed.
    "syslog_tls_require_client_cert": False,
    # With client certificates required: the certificate must also name the
    # inventory host at the source address (SAN IP, or SAN DNS / CN equal to
    # its hostname), so one device's key cannot send as another device.
    "syslog_tls_match_client_cert": False,
    # Act on syslog that arrived over UDP; off: UDP syslog is stored only.
    "syslog_udp_actions": True,
    # Raise alerts from the SNMP trap rules (netcontrol.trap_rules). Their
    # re-poll and config-change triggers follow repoll_trigger and
    # config_change_trigger.
    "trap_alerts": True,
    # Streaming telemetry dialed out by devices over gRPC
    # (netcontrol.telemetry_receiver); its samples go to the poll's tables.
    "telemetry_enabled": False,
    "telemetry_port": 57500,
}

_EVENT_RECEIVER_BOOL_KEYS = (
    "syslog_enabled",
    "trap_enabled",
    "syslog_alerts",
    "config_change_trigger",
    "repoll_trigger",
    "recollect_trigger",
    "filterlog_evidence",
    "syslog_tcp_enabled",
    "syslog_tls_enabled",
    "syslog_tls_require_client_cert",
    "syslog_tls_match_client_cert",
    "syslog_udp_actions",
    "trap_alerts",
    "telemetry_enabled",
)
_EVENT_RECEIVER_PORT_KEYS = ("syslog_port", "trap_port", "syslog_tcp_port", "syslog_tls_port", "telemetry_port")


def _sanitize_event_receiver_config(data: dict | None) -> dict:
    cfg = dict(EVENT_RECEIVER_DEFAULTS)
    if isinstance(data, dict):
        for key in _EVENT_RECEIVER_BOOL_KEYS:
            cfg[key] = bool(data.get(key, cfg[key]))
        for key in _EVENT_RECEIVER_PORT_KEYS:
            try:
                cfg[key] = max(1, min(65535, int(data.get(key, cfg[key]))))
            except (TypeError, ValueError) as exc:
                LOGGER.warning("event receiver config: invalid %s, keeping default: %s", key, exc)
    return cfg


EVENT_RECEIVER_CONFIG: dict = dict(EVENT_RECEIVER_DEFAULTS)


def _sanitize_dhcp_sync_config(data: dict | None) -> dict:
    """The DHCP sync schedule (auth setting ``dhcp_sync``): on/off and an
    interval clamped to its bounds; a value that is no number keeps the
    default."""
    cfg = dict(DHCP_SYNC_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        try:
            interval = int(data.get("interval_seconds", cfg["interval_seconds"]))
        except TypeError, ValueError:
            interval = int(cfg["interval_seconds"])
        cfg["interval_seconds"] = max(DHCP_SYNC_MIN_INTERVAL, min(DHCP_SYNC_MAX_INTERVAL, interval))
    return cfg


def _sanitize_ipam_sync_config(data: dict | None) -> dict:
    """The IPAM sync schedule (auth setting ``ipam_sync``): on/off and an
    interval clamped to its bounds; a value that is no number keeps the
    default."""
    cfg = dict(IPAM_SYNC_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        try:
            interval = int(data.get("interval_seconds", cfg["interval_seconds"]))
        except TypeError, ValueError:
            interval = int(cfg["interval_seconds"])
        cfg["interval_seconds"] = max(IPAM_SYNC_MIN_INTERVAL, min(IPAM_SYNC_MAX_INTERVAL, interval))
    return cfg


def _sanitize_ipam_snapshot_config(data: dict | None) -> dict:
    """The IPAM snapshot schedule and subnet fill alerts (auth setting
    ``ipam_snapshot``): each number clamped to its bounds (the warning
    threshold below the critical one); a value that is no number keeps the
    default."""
    cfg = dict(IPAM_SNAPSHOT_DEFAULTS)
    if not isinstance(data, dict):
        return cfg

    def number(key: str, low: int, high: int) -> int:
        try:
            value = int(data.get(key, cfg[key]))
        except TypeError, ValueError:
            value = int(cfg[key])
        return max(low, min(high, value))

    cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
    cfg["alerts_enabled"] = bool(data.get("alerts_enabled", cfg["alerts_enabled"]))
    cfg["interval_hours"] = number("interval_hours", IPAM_SNAPSHOT_MIN_HOURS, IPAM_SNAPSHOT_MAX_HOURS)
    cfg["critical_pct"] = number("critical_pct", 2, 100)
    cfg["warning_pct"] = number("warning_pct", 1, cfg["critical_pct"] - 1)
    cfg["forecast_days"] = number("forecast_days", 0, IPAM_SNAPSHOT_MAX_FORECAST_DAYS)
    return cfg


def _sanitize_single_point_schedule_config(data: dict | None) -> dict:
    """The schedule of the single point of failure check (auth setting
    ``single_point_schedule``): the interval clamped to its bounds; a value
    that is no number keeps the default."""
    cfg = dict(SINGLE_POINT_SCHEDULE_DEFAULTS)
    if not isinstance(data, dict):
        return cfg
    cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
    try:
        hours = int(data.get("interval_hours", cfg["interval_hours"]))
    except TypeError, ValueError:
        hours = int(cfg["interval_hours"])
    cfg["interval_hours"] = max(SINGLE_POINT_SCHEDULE_MIN_HOURS, min(SINGLE_POINT_SCHEDULE_MAX_HOURS, hours))
    return cfg


def _crawl_ranges(value: object) -> list[str]:
    """The address ranges of a discovery crawl setting, each a network in
    its own form (``192.0.2.7/24`` is ``192.0.2.0/24``), in order, once;
    ``ValueError`` names an entry that is no address or network."""
    items = value.replace(",", "\n").split() if isinstance(value, str) else list(value or [])
    ranges: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            network = str(ipaddress.ip_network(text, strict=False))
        except ValueError:
            raise ValueError(f"{text} is not an address or network") from None
        if network not in ranges:
            ranges.append(network)
    if len(ranges) > DISCOVERY_CRAWL_MAX_RANGES:
        raise ValueError(f"At most {DISCOVERY_CRAWL_MAX_RANGES} address ranges")
    return ranges


def _crawl_ids(value: object) -> list[int]:
    ids: list[int] = []
    for item in value if isinstance(value, list) else []:
        try:
            n = int(item)
        except TypeError, ValueError:
            continue
        if n > 0 and n not in ids:
            ids.append(n)
    return ids[:DISCOVERY_CRAWL_MAX_SEEDS]


def _sanitize_discovery_crawl_config(data: dict | None, *, strict: bool = False) -> dict:
    """The discovery crawl setting (auth setting ``discovery_crawl``): each
    number clamped to its bounds, seeds as lists of ids. A range that is no
    network is dropped, or with ``strict`` (an admin's save) refused with
    ``ValueError``."""
    cfg = dict(DISCOVERY_CRAWL_DEFAULTS)
    if not isinstance(data, dict):
        return {**cfg, "seed_host_ids": [], "seed_group_ids": [], "address_ranges": []}

    def number(key: str, low: int, high: int) -> int:
        try:
            value = int(data.get(key, cfg[key]))
        except TypeError, ValueError:
            value = int(cfg[key])
        return max(low, min(high, value))

    cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
    cfg["interval_hours"] = number("interval_hours", DISCOVERY_CRAWL_MIN_HOURS, DISCOVERY_CRAWL_MAX_HOURS)
    cfg["max_hops"] = number("max_hops", 1, DISCOVERY_CRAWL_MAX_HOPS)
    cfg["max_devices"] = number("max_devices", 1, DISCOVERY_CRAWL_MAX_DEVICES)
    cfg["seed_host_ids"] = _crawl_ids(data.get("seed_host_ids"))
    cfg["seed_group_ids"] = _crawl_ids(data.get("seed_group_ids"))
    raw_ranges = data.get("address_ranges")
    if strict:
        cfg["address_ranges"] = _crawl_ranges(raw_ranges)
    else:
        kept = []
        for item in raw_ranges if isinstance(raw_ranges, list) else []:
            try:
                kept.extend(_crawl_ranges([item]))
            except ValueError:
                continue
        cfg["address_ranges"] = list(dict.fromkeys(kept))[:DISCOVERY_CRAWL_MAX_RANGES]
    return cfg


# ── Sanitizer functions ─────────────────────────────────────────────────────


def _sanitize_login_rules(data: dict | None) -> dict:
    merged = dict(DEFAULT_LOGIN_RULES)
    if isinstance(data, dict):
        merged.update(data)
    return {
        "max_attempts": max(1, int(merged.get("max_attempts", DEFAULT_LOGIN_RULES["max_attempts"]))),
        "lockout_time": max(1, int(merged.get("lockout_time", DEFAULT_LOGIN_RULES["lockout_time"]))),
        "rate_limit_window": max(1, int(merged.get("rate_limit_window", DEFAULT_LOGIN_RULES["rate_limit_window"]))),
        "rate_limit_max": max(1, int(merged.get("rate_limit_max", DEFAULT_LOGIN_RULES["rate_limit_max"]))),
        # 0 = disabled. Cap at 24h so the absolute session lifetime always wins.
        "session_idle_timeout": max(
            0, min(86400, int(merged.get("session_idle_timeout", DEFAULT_LOGIN_RULES["session_idle_timeout"])))
        ),
        # 0 = off; at most ten years.
        "external_idle_days": max(
            0, min(3650, int(merged.get("external_idle_days", DEFAULT_LOGIN_RULES["external_idle_days"])))
        ),
    }


def _sanitize_positive_int_list(value) -> list[int]:
    if not isinstance(value, list):
        return []
    result: set[int] = set()
    for item in value:
        try:
            parsed = int(item)
        except TypeError, ValueError:
            continue
        if parsed > 0:
            result.add(parsed)
    return sorted(result)


def ldap_uses_tls(ldap_cfg: dict) -> bool:
    """True when the LDAP connection is encrypted (LDAPS or STARTTLS)."""
    return bool(ldap_cfg.get("use_ssl") or ldap_cfg.get("use_starttls"))


def _stored_auth_config(data: dict | None) -> dict | None:
    """The auth config read from the database at startup, with the RADIUS
    and LDAP transport settings an earlier release left out or defaulted
    differently filled in before it is sanitized. An upgrade changes no
    directory server that is set up (the block names a server):

    - RADIUS saved before Message-Authenticator enforcement existed keeps it
      off;
    - LDAP saved without SSL or STARTTLS before the clear-text opt-in existed
      keeps its clear-text connection.

    A block that names no server holds nothing an admin chose for one: it
    takes today's defaults (enforcement on, LDAPS on port 636). The security
    check keeps warning about the first two cases."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    radius = data.get("radius")
    if isinstance(radius, dict):
        if not str(radius.get("server") or "").strip():
            out["radius"] = {**radius, "enforce_message_authenticator": True}
        else:
            out["radius"] = {"enforce_message_authenticator": False, **radius}
    ldap = data.get("ldap")
    if isinstance(ldap, dict):
        if not str(ldap.get("server") or "").strip():
            if not ldap_uses_tls(ldap) and not ldap.get("allow_cleartext"):
                defaults = AUTH_CONFIG_DEFAULTS["ldap"]
                out["ldap"] = {**ldap, "use_ssl": defaults["use_ssl"], "port": defaults["port"]}
        else:
            # The values an earlier release applied when the key was absent.
            kept = {"port": 389, "use_ssl": False, **ldap}
            kept.setdefault("allow_cleartext", not ldap_uses_tls(kept))
            out["ldap"] = kept
    return out


def _sanitize_auth_config(data: dict | None) -> dict:
    cfg = dict(AUTH_CONFIG_DEFAULTS)
    cfg["radius"] = dict(AUTH_CONFIG_DEFAULTS["radius"])
    cfg["tacacs"] = dict(AUTH_CONFIG_DEFAULTS["tacacs"])
    cfg["ldap"] = dict(AUTH_CONFIG_DEFAULTS["ldap"])
    if isinstance(data, dict):
        if data.get("provider") in _AUTH_PROVIDERS:
            cfg["provider"] = data["provider"]
        if "job_retention_days" in data:
            cfg["job_retention_days"] = int(data.get("job_retention_days", cfg["job_retention_days"]))
        if data.get("change_log_retention_days") is not None:
            cfg["change_log_retention_days"] = int(data["change_log_retention_days"])
        if "default_credential_id" in data:
            val = data.get("default_credential_id")
            cfg["default_credential_id"] = int(val) if val is not None else None
        if "service_credential_id" in data:
            val = data.get("service_credential_id")
            cfg["service_credential_id"] = int(val) if val is not None else None
        radius = data.get("radius")
        if isinstance(radius, dict):
            cfg["radius"].update(
                {
                    "enabled": bool(radius.get("enabled", cfg["radius"]["enabled"])),
                    "server": str(radius.get("server", cfg["radius"]["server"])).strip(),
                    "port": int(radius.get("port", cfg["radius"]["port"])),
                    "secret": str(radius.get("secret", cfg["radius"]["secret"])),
                    "timeout": int(radius.get("timeout", cfg["radius"]["timeout"])),
                    "enforce_message_authenticator": bool(
                        radius.get("enforce_message_authenticator", cfg["radius"]["enforce_message_authenticator"])
                    ),
                    "fallback_to_local": bool(radius.get("fallback_to_local", cfg["radius"]["fallback_to_local"])),
                    "fallback_on_reject": bool(radius.get("fallback_on_reject", cfg["radius"]["fallback_on_reject"])),
                    "default_group_ids": _sanitize_positive_int_list(
                        radius.get("default_group_ids", cfg["radius"]["default_group_ids"])
                    ),
                }
            )
    cfg["job_retention_days"] = max(JOB_RETENTION_MIN_DAYS, int(cfg.get("job_retention_days", JOB_RETENTION_MIN_DAYS)))
    cfg["change_log_retention_days"] = max(
        CHANGE_LOG_RETENTION_MIN_DAYS,
        min(CHANGE_LOG_RETENTION_MAX_DAYS, int(cfg["change_log_retention_days"])),
    )
    cfg["radius"]["port"] = max(1, min(65535, cfg["radius"]["port"]))
    cfg["radius"]["timeout"] = max(1, min(30, cfg["radius"]["timeout"]))
    cfg["radius"]["default_group_ids"] = _sanitize_positive_int_list(cfg["radius"].get("default_group_ids", []))
    # TACACS+ config sanitization
    tacacs = data.get("tacacs") if isinstance(data, dict) else None
    if isinstance(tacacs, dict):
        cfg["tacacs"].update(
            {
                "enabled": bool(tacacs.get("enabled", cfg["tacacs"]["enabled"])),
                "server": str(tacacs.get("server", cfg["tacacs"]["server"])).strip(),
                "port": int(tacacs.get("port", cfg["tacacs"]["port"])),
                "secret": str(tacacs.get("secret", cfg["tacacs"]["secret"])),
                "timeout": int(tacacs.get("timeout", cfg["tacacs"]["timeout"])),
                "authen_type": str(tacacs.get("authen_type", cfg["tacacs"]["authen_type"])).strip().lower(),
                "authorize": bool(tacacs.get("authorize", cfg["tacacs"]["authorize"])),
                "service": str(tacacs.get("service", cfg["tacacs"]["service"])).strip(),
                "role_attribute": str(tacacs.get("role_attribute", cfg["tacacs"]["role_attribute"])).strip().lower(),
                "admin_priv_lvl": int(tacacs.get("admin_priv_lvl", cfg["tacacs"]["admin_priv_lvl"])),
                "default_role": str(tacacs.get("default_role", cfg["tacacs"]["default_role"])).strip().lower(),
                "fallback_to_local": bool(tacacs.get("fallback_to_local", cfg["tacacs"]["fallback_to_local"])),
                "fallback_on_reject": bool(tacacs.get("fallback_on_reject", cfg["tacacs"]["fallback_on_reject"])),
                "default_group_ids": _sanitize_positive_int_list(
                    tacacs.get("default_group_ids", cfg["tacacs"]["default_group_ids"])
                ),
            }
        )
    cfg["tacacs"]["port"] = max(1, min(65535, cfg["tacacs"]["port"]))
    cfg["tacacs"]["timeout"] = max(1, min(30, cfg["tacacs"]["timeout"]))
    cfg["tacacs"]["admin_priv_lvl"] = max(0, min(15, cfg["tacacs"]["admin_priv_lvl"]))
    if cfg["tacacs"]["authen_type"] not in _TACACS_AUTHEN_TYPES:
        cfg["tacacs"]["authen_type"] = "ascii"
    if not cfg["tacacs"]["service"]:
        cfg["tacacs"]["service"] = "shell"
    if not cfg["tacacs"]["role_attribute"]:
        cfg["tacacs"]["role_attribute"] = "plexus-role"
    if cfg["tacacs"]["default_role"] not in _EXTERNAL_AUTH_ROLES:
        cfg["tacacs"]["default_role"] = "user"
    cfg["tacacs"]["default_group_ids"] = _sanitize_positive_int_list(cfg["tacacs"].get("default_group_ids", []))
    # LDAP config sanitization
    ldap = data.get("ldap") if isinstance(data, dict) else None
    if isinstance(ldap, dict):
        cfg["ldap"].update(
            {
                "enabled": bool(ldap.get("enabled", cfg["ldap"]["enabled"])),
                "server": str(ldap.get("server", cfg["ldap"]["server"])).strip(),
                "port": int(ldap.get("port", cfg["ldap"]["port"])),
                "use_ssl": bool(ldap.get("use_ssl", cfg["ldap"]["use_ssl"])),
                "use_starttls": bool(ldap.get("use_starttls", cfg["ldap"]["use_starttls"])),
                "allow_cleartext": bool(ldap.get("allow_cleartext", cfg["ldap"]["allow_cleartext"])),
                "tls_verify": str(ldap.get("tls_verify", cfg["ldap"]["tls_verify"])).lower().strip(),
                "ca_cert_file": str(ldap.get("ca_cert_file", cfg["ldap"]["ca_cert_file"])).strip(),
                "bind_dn": str(ldap.get("bind_dn", cfg["ldap"]["bind_dn"])).strip(),
                "bind_password": str(ldap.get("bind_password", cfg["ldap"]["bind_password"])),
                "base_dn": str(ldap.get("base_dn", cfg["ldap"]["base_dn"])).strip(),
                "user_search_filter": str(ldap.get("user_search_filter", cfg["ldap"]["user_search_filter"])).strip(),
                "username_attribute": str(ldap.get("username_attribute", cfg["ldap"]["username_attribute"])).strip(),
                "user_dn_template": str(ldap.get("user_dn_template", cfg["ldap"]["user_dn_template"])).strip(),
                "group_search_base": str(ldap.get("group_search_base", cfg["ldap"]["group_search_base"])).strip(),
                "group_search_filter": str(ldap.get("group_search_filter", cfg["ldap"]["group_search_filter"])).strip(),
                "admin_group_dn": str(ldap.get("admin_group_dn", cfg["ldap"]["admin_group_dn"])).strip(),
                "default_role": str(ldap.get("default_role", cfg["ldap"]["default_role"])).strip().lower(),
                "timeout": int(ldap.get("timeout", cfg["ldap"]["timeout"])),
                "fallback_to_local": bool(ldap.get("fallback_to_local", cfg["ldap"]["fallback_to_local"])),
                "fallback_on_reject": bool(ldap.get("fallback_on_reject", cfg["ldap"]["fallback_on_reject"])),
                "default_group_ids": _sanitize_positive_int_list(
                    ldap.get("default_group_ids", cfg["ldap"]["default_group_ids"])
                ),
                "recheck_interval_minutes": int(
                    ldap.get("recheck_interval_minutes", cfg["ldap"]["recheck_interval_minutes"])
                ),
            }
        )
    cfg["ldap"]["port"] = max(1, cfg["ldap"]["port"])
    cfg["ldap"]["timeout"] = max(1, cfg["ldap"]["timeout"])
    if cfg["ldap"]["recheck_interval_minutes"] != 0:
        cfg["ldap"]["recheck_interval_minutes"] = max(
            LDAP_RECHECK_MIN_MINUTES, min(LDAP_RECHECK_MAX_MINUTES, cfg["ldap"]["recheck_interval_minutes"])
        )
    cfg["ldap"]["allow_cleartext"] = cfg["ldap"]["allow_cleartext"] and not ldap_uses_tls(cfg["ldap"])
    if not _LDAP_ATTRIBUTE_NAME.fullmatch(cfg["ldap"]["username_attribute"]):
        cfg["ldap"]["username_attribute"] = ""
    if cfg["ldap"]["tls_verify"] not in _LDAP_TLS_VERIFY_LEVELS:
        cfg["ldap"]["tls_verify"] = "demand"
    # A typo'd role would fail closed everywhere role == "admin" is checked,
    # silently stranding every LDAP user as feature-less; normalize instead.
    if cfg["ldap"]["default_role"] not in _EXTERNAL_AUTH_ROLES:
        cfg["ldap"]["default_role"] = "user"
    cfg["oidc"] = _sanitize_oidc_config(data.get("oidc") if isinstance(data, dict) else None)
    cfg["saml"] = _sanitize_saml_config(data.get("saml") if isinstance(data, dict) else None)
    return cfg


def _sanitize_string_list(value, limit: int = 200) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item).strip() if isinstance(item, (str, int)) else ""
        if text and text not in out:
            out.append(text)
    return out[:limit]


def _sso_text(src: dict, defaults: dict, name: str) -> str:
    value = src.get(name, defaults[name])
    return str(value).strip() if value is not None else ""


def _sanitize_sso_common(src: dict, defaults: dict) -> dict:
    """The keys every single sign-on protocol shares (OIDC and SAML): on/off,
    role and access group mapping, the login button."""
    mappings: list[dict] = []
    raw_mappings = src.get("group_mappings")
    for item in raw_mappings if isinstance(raw_mappings, list) else []:
        if not isinstance(item, dict):
            continue
        group = str(item.get("group") or "").strip()
        try:
            group_id = int(item.get("access_group_id"))
        except TypeError, ValueError:
            continue
        if group and group_id > 0:
            mappings.append({"group": group, "access_group_id": group_id})
    role = _sso_text(src, defaults, "default_role").lower()
    return {
        "enabled": bool(src.get("enabled", defaults["enabled"])),
        "admin_groups": _sanitize_string_list(src.get("admin_groups", [])),
        "default_role": role if role in _EXTERNAL_AUTH_ROLES else "user",
        "default_group_ids": _sanitize_positive_int_list(src.get("default_group_ids", [])),
        "sync_groups": bool(src.get("sync_groups", defaults["sync_groups"])),
        "group_mappings": mappings[:OIDC_MAX_GROUP_MAPPINGS],
        "button_label": _sso_text(src, defaults, "button_label")[:OIDC_BUTTON_LABEL_MAX] or defaults["button_label"],
        "primary": bool(src.get("primary", defaults["primary"])),
    }


def _sanitize_oidc_config(data) -> dict:
    """The OIDC block of the auth config. ``client_secret_enc`` is kept as
    given (ciphertext); the admin route turns a submitted secret into it."""
    defaults = AUTH_CONFIG_DEFAULTS["oidc"]
    src = data if isinstance(data, dict) else {}

    def text(name: str) -> str:
        return _sso_text(src, defaults, name)

    cfg = {
        **_sanitize_sso_common(src, defaults),
        "issuer": text("issuer"),
        "client_id": text("client_id"),
        "client_secret_enc": str(src.get("client_secret_enc") or ""),
        "token_auth_method": text("token_auth_method"),
        "scopes": " ".join(text("scopes").split()) or defaults["scopes"],
        "username_claim": text("username_claim") or defaults["username_claim"],
        "allow_unverified_email": bool(src.get("allow_unverified_email", defaults["allow_unverified_email"])),
        "display_name_claim": text("display_name_claim"),
        "groups_claim": text("groups_claim"),
        "redirect_uri": text("redirect_uri"),
        "ca_cert_file": text("ca_cert_file"),
    }
    if cfg["token_auth_method"] not in _OIDC_TOKEN_AUTH_METHODS:
        cfg["token_auth_method"] = "client_secret_basic"
    return cfg


def _sanitize_saml_config(data) -> dict:
    """The SAML block of the auth config. Certificates are kept as given
    (the admin route normalizes and validates them)."""
    defaults = AUTH_CONFIG_DEFAULTS["saml"]
    src = data if isinstance(data, dict) else {}

    def text(name: str) -> str:
        return _sso_text(src, defaults, name)

    certs = src.get("idp_certs")
    return {
        **_sanitize_sso_common(src, defaults),
        "idp_entity_id": text("idp_entity_id"),
        "idp_sso_url": text("idp_sso_url"),
        "idp_certs": [str(c).strip() for c in (certs if isinstance(certs, list) else []) if str(c).strip()][
            :SAML_MAX_CERTS
        ],
        "idp_metadata_url": text("idp_metadata_url"),
        "sp_entity_id": text("sp_entity_id"),
        "acs_url": text("acs_url"),
        "ca_cert_file": text("ca_cert_file"),
        "username_attribute": text("username_attribute"),
        "email_attribute": text("email_attribute"),
        "display_name_attribute": text("display_name_attribute"),
        "groups_attribute": text("groups_attribute"),
        "subject_attribute": text("subject_attribute"),
        "required_authn_context": _sanitize_string_list(src.get("required_authn_context", []))[
            :SAML_MAX_AUTHN_CONTEXTS
        ],
    }


def _effective_job_retention_days() -> int:
    return max(JOB_RETENTION_MIN_DAYS, int(AUTH_CONFIG.get("job_retention_days", JOB_RETENTION_MIN_DAYS)))


def _effective_change_log_retention_days() -> int:
    days = int(AUTH_CONFIG.get("change_log_retention_days", AUTH_CONFIG_DEFAULTS["change_log_retention_days"]))
    return max(CHANGE_LOG_RETENTION_MIN_DAYS, min(CHANGE_LOG_RETENTION_MAX_DAYS, days))


def _sanitize_discovery_sync_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(DISCOVERY_SYNC_DEFAULTS["enabled"]),
        "interval_seconds": int(DISCOVERY_SYNC_DEFAULTS["interval_seconds"]),
        "profiles": [],
    }
    if not isinstance(data, dict):
        return cfg

    cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
    cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
    cfg["interval_seconds"] = max(
        DISCOVERY_SYNC_MIN_INTERVAL_SECONDS,
        min(DISCOVERY_SYNC_MAX_INTERVAL_SECONDS, cfg["interval_seconds"]),
    )

    profiles = data.get("profiles", [])
    if not isinstance(profiles, list):
        return cfg

    sanitized_profiles: list[dict] = []
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        group_id = profile.get("group_id")
        cidrs = profile.get("cidrs")
        if not isinstance(group_id, int) or group_id <= 0:
            continue
        if not isinstance(cidrs, list) or not cidrs:
            continue
        profile_obj = {
            "group_id": group_id,
            "cidrs": [str(c).strip() for c in cidrs if str(c).strip()],
            "remove_absent": bool(profile.get("remove_absent", False)),
            "use_snmp": bool(profile.get("use_snmp", True)),
            "device_type": str(profile.get("device_type", "unknown")).strip() or "unknown",
            "hostname_prefix": str(profile.get("hostname_prefix", "discovered")).strip() or "discovered",
            "timeout_seconds": float(profile.get("timeout_seconds", DISCOVERY_DEFAULT_TIMEOUT_SECONDS)),
            "max_hosts": int(profile.get("max_hosts", DISCOVERY_DEFAULT_MAX_HOSTS)),
        }
        if not profile_obj["cidrs"]:
            continue
        profile_obj["timeout_seconds"] = max(0.05, min(5.0, profile_obj["timeout_seconds"]))
        profile_obj["max_hosts"] = max(1, min(4096, profile_obj["max_hosts"]))
        sanitized_profiles.append(profile_obj)

    cfg["profiles"] = sanitized_profiles
    return cfg


def _sanitize_topology_discovery_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(TOPOLOGY_DISCOVERY_DEFAULTS["enabled"]),
        "interval_seconds": int(TOPOLOGY_DISCOVERY_DEFAULTS["interval_seconds"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            TOPOLOGY_DISCOVERY_MIN_INTERVAL,
            min(TOPOLOGY_DISCOVERY_MAX_INTERVAL, cfg["interval_seconds"]),
        )
    return cfg


def _sanitize_mac_tracking_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(MAC_TRACKING_DEFAULTS["enabled"]),
        "interval_seconds": int(MAC_TRACKING_DEFAULTS["interval_seconds"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        interval = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(MAC_TRACKING_MIN_INTERVAL, min(MAC_TRACKING_MAX_INTERVAL, interval))
    return cfg


def _sanitize_stp_discovery_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(STP_DISCOVERY_DEFAULTS["enabled"]),
        "interval_seconds": int(STP_DISCOVERY_DEFAULTS["interval_seconds"]),
        "all_vlans": bool(STP_DISCOVERY_DEFAULTS["all_vlans"]),
        "vlan_id": int(STP_DISCOVERY_DEFAULTS["vlan_id"]),
        "max_vlans": int(STP_DISCOVERY_DEFAULTS["max_vlans"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            STP_DISCOVERY_MIN_INTERVAL,
            min(STP_DISCOVERY_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["all_vlans"] = bool(data.get("all_vlans", cfg["all_vlans"]))
        cfg["vlan_id"] = max(1, min(4094, int(data.get("vlan_id", cfg["vlan_id"]))))
        cfg["max_vlans"] = int(data.get("max_vlans", cfg["max_vlans"]))
        cfg["max_vlans"] = max(
            STP_DISCOVERY_MIN_MAX_VLANS,
            min(STP_DISCOVERY_MAX_MAX_VLANS, cfg["max_vlans"]),
        )
    return cfg


def _sanitize_config_drift_check_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(CONFIG_DRIFT_CHECK_DEFAULTS["enabled"]),
        "interval_seconds": int(CONFIG_DRIFT_CHECK_DEFAULTS["interval_seconds"]),
        "snapshot_retention_days": int(CONFIG_DRIFT_CHECK_DEFAULTS["snapshot_retention_days"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            CONFIG_DRIFT_CHECK_MIN_INTERVAL,
            min(CONFIG_DRIFT_CHECK_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["snapshot_retention_days"] = max(
            1, min(365, int(data.get("snapshot_retention_days", cfg["snapshot_retention_days"])))
        )
    return cfg


def _sanitize_compliance_check_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(COMPLIANCE_CHECK_DEFAULTS["enabled"]),
        "interval_seconds": int(COMPLIANCE_CHECK_DEFAULTS["interval_seconds"]),
        "retention_days": int(COMPLIANCE_CHECK_DEFAULTS["retention_days"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            COMPLIANCE_CHECK_MIN_INTERVAL,
            min(COMPLIANCE_CHECK_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["retention_days"] = max(1, min(365, int(data.get("retention_days", cfg["retention_days"]))))
    return cfg


def _whole_seconds(value: object, default: int) -> int:
    """``value`` as whole seconds; ``default`` when it is not a number."""
    try:
        return int(value) if isinstance(value, int | float | str) else default
    except ValueError:
        return default


def clean_source_status_interval(value: object, min_interval: object = None) -> int:
    """A source status interval (global or a source's own): 0 (off), or
    seconds between ``min_interval`` (the monitoring floor; by default the
    ``min_interval_seconds`` in force) and ``MONITORING_MAX_INTERVAL``.
    Anything not a number is the default."""
    default = _whole_seconds(MONITORING_DEFAULTS["source_status_interval_seconds"], 300)
    seconds = _whole_seconds(value, default)
    if seconds <= 0:
        return 0
    floor = _whole_seconds(
        MONITORING_CONFIG.get("min_interval_seconds") if min_interval is None else min_interval,
        poll_schedule.DEFAULT_MIN_INTERVAL_SECONDS,
    )
    return max(floor, min(MONITORING_MAX_INTERVAL, seconds))


def default_cooldown_minutes() -> int:
    """Settings > Monitoring's cooldown: how long after a poll alert
    auto-resolved its condition coming back opens the same alert again
    (no new notification). 0: a new alert every time."""
    value = MONITORING_CONFIG.get("default_cooldown_minutes", MONITORING_DEFAULTS["default_cooldown_minutes"])
    return max(0, int(value or 0))


def _clean_skip_types(value: object) -> list[int]:
    """Stored ``interface_skip_types``: the ifType numbers (1 to 1000) of a
    list, sorted; anything else dropped (the API refuses it first)."""
    if not isinstance(value, list):
        return []
    types: set[int] = set()
    for item in value:
        try:
            number = int(item)
        except TypeError, ValueError:
            continue
        if not isinstance(item, bool) and 1 <= number <= 1000:
            types.add(number)
    return sorted(types)


def _clean_skip_pattern(value: object) -> str:
    """Stored ``interface_skip_name_pattern``: a valid regular expression of
    at most 256 characters, else '' (the API refuses it first)."""
    text = str(value or "").strip()
    if len(text) > 256:
        return ""
    try:
        re.compile(text)
    except re.error:
        return ""
    return text


def _sanitize_monitoring_config(data: dict | None) -> dict:
    cfg = dict(MONITORING_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["min_interval_seconds"] = clamp_interval(
            data.get("min_interval_seconds", cfg["min_interval_seconds"]),
            poll_schedule.HARD_MIN_INTERVAL_SECONDS,
            MONITORING_MAX_INTERVAL,
            cfg["min_interval_seconds"],
        )
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            cfg["min_interval_seconds"],
            min(MONITORING_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["retention_days"] = max(1, min(365, int(data.get("retention_days", cfg["retention_days"]))))
        cfg["cpu_threshold"] = max(1, min(100, int(data.get("cpu_threshold", cfg["cpu_threshold"]))))
        cfg["memory_threshold"] = max(1, min(100, int(data.get("memory_threshold", cfg["memory_threshold"]))))
        cfg["collect_routes"] = bool(data.get("collect_routes", cfg["collect_routes"]))
        cfg["route_full_interval_seconds"] = max(
            0, min(86400, int(data.get("route_full_interval_seconds", cfg["route_full_interval_seconds"])))
        )
        cfg["route_monitoring_enabled"] = bool(data.get("route_monitoring_enabled", cfg["route_monitoring_enabled"]))
        cfg["route_alert_default_lost"] = bool(data.get("route_alert_default_lost", cfg["route_alert_default_lost"]))
        cfg["route_mass_withdraw_pct"] = max(
            0, min(100, int(data.get("route_mass_withdraw_pct", cfg["route_mass_withdraw_pct"])))
        )
        cfg["route_mass_withdraw_count"] = max(
            0, min(1_000_000, int(data.get("route_mass_withdraw_count", cfg["route_mass_withdraw_count"])))
        )
        cfg["route_mass_withdraw_min_routes"] = max(
            1, min(1_000_000, int(data.get("route_mass_withdraw_min_routes", cfg["route_mass_withdraw_min_routes"])))
        )
        cfg["route_churn_threshold"] = max(
            0, min(1_000_000, int(data.get("route_churn_threshold", cfg["route_churn_threshold"])))
        )
        cfg["collect_vpn"] = bool(data.get("collect_vpn", cfg["collect_vpn"]))
        cfg["cli_poll_interval_seconds"] = max(
            cfg["interval_seconds"],
            min(MONITORING_MAX_INTERVAL, int(data.get("cli_poll_interval_seconds", cfg["cli_poll_interval_seconds"]))),
        )
        status_interval = int(data.get("status_poll_interval_seconds", cfg["status_poll_interval_seconds"]) or 0)
        cfg["status_poll_interval_seconds"] = 0 if status_interval <= 0 else max(10, min(3600, status_interval))
        cfg["interface_skip_types"] = _clean_skip_types(data.get("interface_skip_types", cfg["interface_skip_types"]))
        cfg["interface_skip_name_pattern"] = _clean_skip_pattern(
            data.get("interface_skip_name_pattern", cfg["interface_skip_name_pattern"])
        )
        cfg["source_status_interval_seconds"] = clean_source_status_interval(
            data.get("source_status_interval_seconds", cfg["source_status_interval_seconds"]),
            cfg["min_interval_seconds"],
        )
        cfg["escalation_enabled"] = bool(data.get("escalation_enabled", cfg["escalation_enabled"]))
        cfg["escalation_after_minutes"] = max(
            5, min(1440, int(data.get("escalation_after_minutes", cfg["escalation_after_minutes"])))
        )
        cfg["escalation_check_interval"] = max(
            30, min(3600, int(data.get("escalation_check_interval", cfg["escalation_check_interval"])))
        )
        cfg["default_cooldown_minutes"] = max(
            0, min(1440, int(data.get("default_cooldown_minutes", cfg["default_cooldown_minutes"])))
        )
        cfg["incidents_enabled"] = bool(data.get("incidents_enabled", cfg["incidents_enabled"]))
        cfg["incident_window_minutes"] = max(
            1, min(240, int(data.get("incident_window_minutes", cfg["incident_window_minutes"])))
        )
        cfg["alert_commands_on_raise"] = bool(data.get("alert_commands_on_raise", cfg["alert_commands_on_raise"]))
        cfg["diagnosis_on_alert_raise"] = bool(data.get("diagnosis_on_alert_raise", cfg["diagnosis_on_alert_raise"]))
        severity = str(data.get("alert_commands_min_severity") or "").strip().lower()
        if severity in ALERT_SEVERITY_RANK:
            cfg["alert_commands_min_severity"] = severity
        cfg["host_down_after_polls"] = max(
            1, min(10, int(data.get("host_down_after_polls", cfg["host_down_after_polls"])))
        )
        flap_changes = int(data.get("flap_change_count", cfg["flap_change_count"]))
        cfg["flap_change_count"] = 0 if flap_changes <= 0 else max(2, min(100, flap_changes))
        cfg["flap_window_minutes"] = max(
            5, min(1440, int(data.get("flap_window_minutes", cfg["flap_window_minutes"])))
        )
        cfg["not_polled_after_intervals"] = max(
            2, min(50, int(data.get("not_polled_after_intervals", cfg["not_polled_after_intervals"])))
        )
        cfg["poller_offline_after_intervals"] = max(
            2, min(20, int(data.get("poller_offline_after_intervals", cfg["poller_offline_after_intervals"])))
        )
        cfg["poll_behind_after_intervals"] = max(
            2, min(20, int(data.get("poll_behind_after_intervals", cfg["poll_behind_after_intervals"])))
        )
        cfg["poll_concurrency"] = max(
            POLL_CONCURRENCY_MIN,
            min(POLL_CONCURRENCY_MAX, int(data.get("poll_concurrency", cfg["poll_concurrency"]))),
        )
        cfg["per_host_timeout_seconds"] = max(
            PER_HOST_TIMEOUT_MIN,
            min(PER_HOST_TIMEOUT_MAX, int(data.get("per_host_timeout_seconds", cfg["per_host_timeout_seconds"]))),
        )
        down_scope = (
            str(data.get("interface_down_alert_scope", cfg["interface_down_alert_scope"]) or "").strip().lower()
        )
        if down_scope in INTERFACE_DOWN_ALERT_SCOPES:
            cfg["interface_down_alert_scope"] = down_scope
        cfg["critical_links_auto"] = bool(data.get("critical_links_auto", cfg["critical_links_auto"]))
        cfg["icmp_down_detection"] = bool(data.get("icmp_down_detection", cfg["icmp_down_detection"]))
        cfg["stp_health_enabled"] = bool(data.get("stp_health_enabled", cfg["stp_health_enabled"]))
        cfg["lacp_health_enabled"] = bool(data.get("lacp_health_enabled", cfg["lacp_health_enabled"]))
        cfg["stp_max_vlans"] = max(0, min(256, int(data.get("stp_max_vlans", cfg["stp_max_vlans"]))))
        cfg["wireless_health_enabled"] = bool(data.get("wireless_health_enabled", cfg["wireless_health_enabled"]))
        cfg["wireless_interval_seconds"] = max(
            60, min(86400, int(data.get("wireless_interval_seconds", cfg["wireless_interval_seconds"])))
        )
        cfg["wireless_util_threshold"] = max(
            1, min(100, int(data.get("wireless_util_threshold", cfg["wireless_util_threshold"])))
        )
        cfg["wireless_util_consecutive"] = max(
            1, min(20, int(data.get("wireless_util_consecutive", cfg["wireless_util_consecutive"])))
        )
        cfg["wireless_clients_threshold"] = max(
            0, min(1000, int(data.get("wireless_clients_threshold", cfg["wireless_clients_threshold"])))
        )
        cfg["wireless_down_summary_min"] = max(
            2, min(1000, int(data.get("wireless_down_summary_min", cfg["wireless_down_summary_min"])))
        )
        cfg["collect_dhcp_pools"] = bool(data.get("collect_dhcp_pools", cfg["collect_dhcp_pools"]))
        cfg["dhcp_pool_critical_pct"] = max(
            2, min(100, int(data.get("dhcp_pool_critical_pct", cfg["dhcp_pool_critical_pct"])))
        )
        cfg["dhcp_pool_warning_pct"] = max(
            1, min(cfg["dhcp_pool_critical_pct"], int(data.get("dhcp_pool_warning_pct", cfg["dhcp_pool_warning_pct"])))
        )
        cfg["dhcp_pool_min_free"] = max(0, min(1000, int(data.get("dhcp_pool_min_free", cfg["dhcp_pool_min_free"]))))
        cfg["dhcp_pool_min_size"] = max(1, min(1024, int(data.get("dhcp_pool_min_size", cfg["dhcp_pool_min_size"]))))
        cfg["dhcp_pool_hysteresis_pct"] = max(
            0, min(20, int(data.get("dhcp_pool_hysteresis_pct", cfg["dhcp_pool_hysteresis_pct"])))
        )
        cfg["qos_monitoring_enabled"] = bool(data.get("qos_monitoring_enabled", cfg["qos_monitoring_enabled"]))
        cfg["qos_poll_interval_seconds"] = max(
            60, min(86400, int(data.get("qos_poll_interval_seconds", cfg["qos_poll_interval_seconds"])))
        )
        cfg["qos_max_classes"] = max(10, min(2000, int(data.get("qos_max_classes", cfg["qos_max_classes"]))))
        cfg["qos_drop_pct_threshold"] = max(
            0.01, min(100.0, float(data.get("qos_drop_pct_threshold", cfg["qos_drop_pct_threshold"])))
        )
        cfg["qos_drop_min_bps"] = max(0, min(10**12, int(data.get("qos_drop_min_bps", cfg["qos_drop_min_bps"]))))
        cfg["qos_drop_consecutive"] = max(
            1, min(20, int(data.get("qos_drop_consecutive", cfg["qos_drop_consecutive"])))
        )
        from netcontrol.qos_health import MAX_PATTERN_TEXT, parse_patterns

        patterns = parse_patterns(data.get("qos_priority_classes", cfg["qos_priority_classes"]))
        cfg["qos_priority_classes"] = ",".join(patterns)[:MAX_PATTERN_TEXT]
        cfg["qos_alert_class_default"] = bool(data.get("qos_alert_class_default", cfg["qos_alert_class_default"]))
        cfg["sla_rollup_interval_seconds"] = max(
            300, min(86400, int(data.get("sla_rollup_interval_seconds", cfg["sla_rollup_interval_seconds"])))
        )
        cfg["sla_retention_days"] = max(30, min(3650, int(data.get("sla_retention_days", cfg["sla_retention_days"]))))
        lowest, highest = EVENT_RETENTION_BOUNDS
        cfg["event_retention_days"] = max(
            lowest, min(highest, int(data.get("event_retention_days", cfg["event_retention_days"])))
        )
        for key, (lowest, highest) in INTERFACE_RETENTION_BOUNDS.items():
            cfg[key] = max(lowest, min(highest, int(data.get(key, cfg[key]))))
    return cfg


def _sanitize_syslog_config(data: dict | None) -> dict:
    cfg = dict(SYSLOG_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["host"] = str(data.get("host", cfg["host"]) or "").strip()
        cfg["port"] = int(data.get("port", cfg["port"]))

        protocol = str(data.get("protocol", cfg["protocol"]) or "").strip().lower()
        if protocol in {"udp", "tcp"}:
            cfg["protocol"] = protocol

        facility = str(data.get("facility", cfg["facility"]) or "").strip().lower()
        if facility in SYSLOG_FACILITIES:
            cfg["facility"] = facility

        level = str(data.get("level", cfg["level"]) or "").strip().upper()
        if level in SYSLOG_LEVELS:
            cfg["level"] = level

        app_name = str(data.get("app_name", cfg["app_name"]) or "").strip()
        if app_name:
            cfg["app_name"] = (
                "".join(ch for ch in app_name if ch.isalnum() or ch in "._-")[:64] or SYSLOG_DEFAULTS["app_name"]
            )

    cfg["port"] = max(1, min(65535, int(cfg["port"])))
    if cfg["enabled"] and not cfg["host"]:
        cfg["enabled"] = False
    return cfg


def _sanitize_cloud_flow_sync_config(data: dict | None) -> dict:
    cfg = dict(CLOUD_FLOW_SYNC_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            CLOUD_FLOW_SYNC_MIN_INTERVAL,
            min(CLOUD_FLOW_SYNC_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["lookback_minutes"] = max(5, min(1440, int(data.get("lookback_minutes", cfg["lookback_minutes"]))))
    return cfg


def _sanitize_cloud_traffic_metric_sync_config(data: dict | None) -> dict:
    cfg = dict(CLOUD_TRAFFIC_METRIC_SYNC_DEFAULTS)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = int(data.get("interval_seconds", cfg["interval_seconds"]))
        cfg["interval_seconds"] = max(
            CLOUD_TRAFFIC_METRIC_SYNC_MIN_INTERVAL,
            min(CLOUD_TRAFFIC_METRIC_SYNC_MAX_INTERVAL, cfg["interval_seconds"]),
        )
        cfg["lookback_minutes"] = max(5, min(1440, int(data.get("lookback_minutes", cfg["lookback_minutes"]))))
        cfg["retention_hours"] = max(1, min(8760, int(data.get("retention_hours", cfg["retention_hours"]))))
    return cfg


def _sanitize_interval_sync_config(data: dict | None, defaults: dict, minimum: int, maximum: int) -> dict:
    """An ``{enabled, interval_seconds}`` schedule with the interval clamped."""
    cfg = dict(defaults)
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        cfg["interval_seconds"] = clamp_interval(
            data.get("interval_seconds", cfg["interval_seconds"]), minimum, maximum, cfg["interval_seconds"]
        )
    return cfg


def clamp_interval(value: int | float | str | None, minimum: int, maximum: int, default: int) -> int:
    """``value`` as whole seconds within ``[minimum, maximum]``; ``default``
    when it is not a number."""
    try:
        seconds = int(value if value is not None else default)
    except TypeError, ValueError:
        seconds = default
    return max(minimum, min(maximum, seconds))


def _sanitize_cloud_discovery_sync_config(data: dict | None) -> dict:
    return _sanitize_interval_sync_config(
        data, CLOUD_DISCOVERY_SYNC_DEFAULTS, CLOUD_DISCOVERY_SYNC_MIN_INTERVAL, CLOUD_DISCOVERY_SYNC_MAX_INTERVAL
    )


def _sanitize_source_collection_sync_config(data: dict | None) -> dict:
    return _sanitize_interval_sync_config(
        data,
        SOURCE_COLLECTION_SYNC_DEFAULTS,
        SOURCE_COLLECTION_SYNC_MIN_INTERVAL,
        SOURCE_COLLECTION_SYNC_MAX_INTERVAL,
    )


def _sanitize_meraki_alerts_config(data: dict | None) -> dict:
    """The Meraki alert settings with the interval clamped and the source
    list reduced to positive integer ids."""
    cfg = dict(MERAKI_ALERTS_DEFAULTS)
    cfg["excluded_sources"] = []
    if isinstance(data, dict):
        cfg["poll_enabled"] = bool(data.get("poll_enabled", cfg["poll_enabled"]))
        cfg["interval_seconds"] = clamp_interval(
            data.get("interval_seconds", cfg["interval_seconds"]),
            MERAKI_ALERTS_MIN_INTERVAL,
            MERAKI_ALERTS_MAX_INTERVAL,
            MERAKI_ALERTS_DEFAULTS["interval_seconds"],
        )
        cfg["webhook_enabled"] = bool(data.get("webhook_enabled", cfg["webhook_enabled"]))
        secret = data.get("webhook_secret_enc")
        cfg["webhook_secret_enc"] = secret if isinstance(secret, str) else ""
        refs: list[int] = []
        for value in data.get("excluded_sources") or []:
            try:
                ref = int(value)
            except TypeError, ValueError:
                continue
            if ref > 0 and ref not in refs:
                refs.append(ref)
        cfg["excluded_sources"] = sorted(refs)
        cfg["webhook_open_ttl_hours"] = clamp_interval(
            data.get("webhook_open_ttl_hours"), 1, 24 * 30, MERAKI_ALERTS_DEFAULTS["webhook_open_ttl_hours"]
        )
    return cfg


def _sanitize_cloud_sync_status(data: dict | None) -> dict:
    cfg = dict(CLOUD_SYNC_STATUS_DEFAULTS)
    if isinstance(data, dict):
        cfg["last_run_at"] = str(data.get("last_run_at", cfg["last_run_at"]) or "").strip()
        source = str(data.get("source", cfg["source"]) or "").strip().lower()
        cfg["source"] = source if source in {"manual", "scheduled"} else ""
        scope = str(data.get("scope", cfg["scope"]) or "").strip().lower()
        cfg["scope"] = scope if scope in {"account", "all"} else ""
        account_id = data.get("account_id")
        cfg["account_id"] = int(account_id) if account_id is not None else None
        cfg["account_name"] = str(data.get("account_name", cfg["account_name"]) or "").strip()
        ok_value = data.get("ok")
        cfg["ok"] = bool(ok_value) if isinstance(ok_value, bool) else None
        cfg["ingested"] = max(0, int(data.get("ingested", cfg["ingested"])))
        cfg["accounts_processed"] = max(0, int(data.get("accounts_processed", cfg["accounts_processed"])))
        errors = data.get("errors", [])
        if isinstance(errors, list):
            cfg["errors"] = [str(item).strip() for item in errors if str(item).strip()][:50]
        cfg["error_count"] = max(0, int(data.get("error_count", len(cfg["errors"]))))
    return cfg


def _sanitize_snmp_discovery_config(data: dict | None) -> dict:
    cfg = {
        "enabled": bool(SNMP_DISCOVERY_DEFAULTS["enabled"]),
        "version": str(SNMP_DISCOVERY_DEFAULTS["version"]),
        "community": str(SNMP_DISCOVERY_DEFAULTS["community"]),
        "port": int(SNMP_DISCOVERY_DEFAULTS["port"]),
        "timeout_seconds": float(SNMP_DISCOVERY_DEFAULTS["timeout_seconds"]),
        "retries": int(SNMP_DISCOVERY_DEFAULTS["retries"]),
        "enable_inferred_topology": bool(SNMP_DISCOVERY_DEFAULTS["enable_inferred_topology"]),
        "v3": dict(SNMP_DISCOVERY_DEFAULTS["v3"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        version = str(data.get("version", cfg["version"])).strip().lower()
        if version in {"2c", "3"}:
            cfg["version"] = version
        cfg["community"] = str(data.get("community", cfg["community"]))
        cfg["port"] = int(data.get("port", cfg["port"]))
        cfg["timeout_seconds"] = float(data.get("timeout_seconds", cfg["timeout_seconds"]))
        cfg["retries"] = int(data.get("retries", cfg["retries"]))
        cfg["enable_inferred_topology"] = bool(data.get("enable_inferred_topology", cfg["enable_inferred_topology"]))
        if isinstance(data.get("v3"), dict):
            v3 = data["v3"]
            cfg["v3"]["username"] = str(v3.get("username", cfg["v3"]["username"]))
            cfg["v3"]["auth_protocol"] = str(v3.get("auth_protocol", cfg["v3"]["auth_protocol"])).lower()
            cfg["v3"]["auth_password"] = str(v3.get("auth_password", cfg["v3"]["auth_password"]))
            cfg["v3"]["priv_protocol"] = str(v3.get("priv_protocol", cfg["v3"]["priv_protocol"])).lower()
            cfg["v3"]["priv_password"] = str(v3.get("priv_password", cfg["v3"]["priv_password"]))

    cfg["port"] = max(1, min(65535, cfg["port"]))
    cfg["timeout_seconds"] = max(0.2, min(10.0, cfg["timeout_seconds"]))
    cfg["retries"] = max(0, min(5, cfg["retries"]))
    if cfg["v3"]["auth_protocol"] not in {"md5", "sha", "sha256", "sha512"}:
        cfg["v3"]["auth_protocol"] = "sha"
    if cfg["v3"]["priv_protocol"] not in {"des", "aes128", "aes192", "aes256"}:
        cfg["v3"]["priv_protocol"] = "aes128"
    return cfg


def _sanitize_snmp_discovery_profile(group_id: int, data: dict | None) -> dict:
    cfg = {
        "group_id": int(group_id),
        "enabled": bool(SNMP_DISCOVERY_PROFILE_DEFAULTS["enabled"]),
        "version": str(SNMP_DISCOVERY_PROFILE_DEFAULTS["version"]),
        "community": str(SNMP_DISCOVERY_PROFILE_DEFAULTS["community"]),
        "port": int(SNMP_DISCOVERY_PROFILE_DEFAULTS["port"]),
        "timeout_seconds": float(SNMP_DISCOVERY_PROFILE_DEFAULTS["timeout_seconds"]),
        "retries": int(SNMP_DISCOVERY_PROFILE_DEFAULTS["retries"]),
        "v3": dict(SNMP_DISCOVERY_PROFILE_DEFAULTS["v3"]),
    }
    if isinstance(data, dict):
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        version = str(data.get("version", cfg["version"])).strip().lower()
        if version in {"2c", "3"}:
            cfg["version"] = version
        cfg["community"] = str(data.get("community", cfg["community"]))
        cfg["port"] = int(data.get("port", cfg["port"]))
        cfg["timeout_seconds"] = float(data.get("timeout_seconds", cfg["timeout_seconds"]))
        cfg["retries"] = int(data.get("retries", cfg["retries"]))
        if isinstance(data.get("v3"), dict):
            v3 = data["v3"]
            cfg["v3"]["username"] = str(v3.get("username", cfg["v3"]["username"]))
            cfg["v3"]["auth_protocol"] = str(v3.get("auth_protocol", cfg["v3"]["auth_protocol"])).lower()
            cfg["v3"]["auth_password"] = str(v3.get("auth_password", cfg["v3"]["auth_password"]))
            cfg["v3"]["priv_protocol"] = str(v3.get("priv_protocol", cfg["v3"]["priv_protocol"])).lower()
            cfg["v3"]["priv_password"] = str(v3.get("priv_password", cfg["v3"]["priv_password"]))

    cfg["port"] = max(1, min(65535, cfg["port"]))
    cfg["timeout_seconds"] = max(0.2, min(10.0, cfg["timeout_seconds"]))
    cfg["retries"] = max(0, min(5, cfg["retries"]))
    if cfg["v3"]["auth_protocol"] not in {"md5", "sha", "sha256", "sha512"}:
        cfg["v3"]["auth_protocol"] = "sha"
    if cfg["v3"]["priv_protocol"] not in {"des", "aes128", "aes192", "aes256"}:
        cfg["v3"]["priv_protocol"] = "aes128"
    return cfg


def _sanitize_snmp_discovery_profiles(data: dict | None) -> dict[int, dict]:
    if not isinstance(data, dict):
        return {}
    profiles: dict[int, dict] = {}
    for key, value in data.items():
        try:
            group_id = int(key)
        except Exception:
            continue
        if group_id <= 0:
            continue
        profiles[group_id] = _sanitize_snmp_discovery_profile(group_id, value)
    return profiles


def _sanitize_snmp_profile(profile_id: str, data: dict | None) -> dict:
    cfg = {
        "id": str(profile_id),
        "name": "",
        "enabled": False,
        "version": "2c",
        "community": "",
        "port": 161,
        "timeout_seconds": 1.2,
        "retries": 0,
        "enable_inferred_topology": False,
        "v3": {
            "username": "",
            "auth_protocol": "sha",
            "auth_password": "",
            "priv_protocol": "aes128",
            "priv_password": "",
        },
    }
    if isinstance(data, dict):
        cfg["name"] = str(data.get("name", cfg["name"])).strip()
        cfg["enabled"] = bool(data.get("enabled", cfg["enabled"]))
        version = str(data.get("version", cfg["version"])).strip().lower()
        if version in {"2c", "3"}:
            cfg["version"] = version
        cfg["community"] = str(data.get("community", cfg["community"]))
        cfg["port"] = int(data.get("port", cfg["port"]))
        cfg["timeout_seconds"] = float(data.get("timeout_seconds", cfg["timeout_seconds"]))
        cfg["retries"] = int(data.get("retries", cfg["retries"]))
        cfg["enable_inferred_topology"] = bool(data.get("enable_inferred_topology", cfg["enable_inferred_topology"]))
        if isinstance(data.get("v3"), dict):
            v3 = data["v3"]
            cfg["v3"]["username"] = str(v3.get("username", cfg["v3"]["username"]))
            cfg["v3"]["auth_protocol"] = str(v3.get("auth_protocol", cfg["v3"]["auth_protocol"])).lower()
            cfg["v3"]["auth_password"] = str(v3.get("auth_password", cfg["v3"]["auth_password"]))
            cfg["v3"]["priv_protocol"] = str(v3.get("priv_protocol", cfg["v3"]["priv_protocol"])).lower()
            cfg["v3"]["priv_password"] = str(v3.get("priv_password", cfg["v3"]["priv_password"]))
    cfg["port"] = max(1, min(65535, cfg["port"]))
    cfg["timeout_seconds"] = max(0.2, min(10.0, cfg["timeout_seconds"]))
    cfg["retries"] = max(0, min(5, cfg["retries"]))
    if cfg["v3"]["auth_protocol"] not in {"md5", "sha", "sha256", "sha512"}:
        cfg["v3"]["auth_protocol"] = "sha"
    if cfg["v3"]["priv_protocol"] not in {"des", "aes128", "aes192", "aes256"}:
        cfg["v3"]["priv_protocol"] = "aes128"
    return cfg


def _sanitize_snmp_profiles(data: dict | None) -> dict[str, dict]:
    if not isinstance(data, dict):
        return {}
    profiles: dict[str, dict] = {}
    for key, value in data.items():
        pid = str(key).strip()
        if not pid:
            continue
        profiles[pid] = _sanitize_snmp_profile(pid, value)
    return profiles


def _sanitize_group_snmp_assignments(data: dict | None) -> dict[int, str]:
    if not isinstance(data, dict):
        return {}
    assignments: dict[int, str] = {}
    for key, value in data.items():
        try:
            group_id = int(key)
        except Exception:
            continue
        if group_id <= 0:
            continue
        pid = str(value).strip()
        if pid:
            assignments[group_id] = pid
    return assignments


def _resolve_snmp_discovery_config(group_id: int | None = None) -> dict:
    effective = _sanitize_snmp_discovery_config(SNMP_DISCOVERY_CONFIG)
    if group_id is None:
        return effective
    # New: check named profile assignment first
    profile_id = GROUP_SNMP_ASSIGNMENTS.get(int(group_id))
    if profile_id and profile_id in SNMP_PROFILES:
        return _sanitize_snmp_discovery_config(SNMP_PROFILES[profile_id])
    # Legacy: fall back to old per-group profiles
    profile = SNMP_DISCOVERY_PROFILES.get(int(group_id))
    if not profile:
        return effective
    merged = dict(effective)
    merged["v3"] = dict(effective.get("v3", {}))
    merged.update(
        {
            "enabled": bool(profile.get("enabled", merged.get("enabled", False))),
            "version": str(profile.get("version", merged.get("version", "2c"))),
            "community": str(profile.get("community", merged.get("community", ""))),
            "port": int(profile.get("port", merged.get("port", 161))),
            "timeout_seconds": float(profile.get("timeout_seconds", merged.get("timeout_seconds", 1.2))),
            "retries": int(profile.get("retries", merged.get("retries", 0))),
        }
    )
    if isinstance(profile.get("v3"), dict):
        merged["v3"].update(profile["v3"])
    return _sanitize_snmp_discovery_config(merged)


def _host_snmp_profile_config(host: dict | None) -> dict | None:
    """The config of the host's own SNMP profile, or None when it has none
    (or names a profile that no longer exists) and inherits its group's."""
    profile_id = str((host or {}).get("snmp_profile_id") or "").strip()
    if profile_id and profile_id in SNMP_PROFILES:
        return _sanitize_snmp_discovery_config(SNMP_PROFILES[profile_id])
    return None


def _resolve_host_snmp_config(host: dict | None, group_id: int | None = None) -> dict:
    """Effective SNMP config of an inventory host: its own profile, else its
    group's config. ``group_id`` stands in for a host dict without one."""
    own = _host_snmp_profile_config(host)
    if own is not None:
        return own
    gid = (host or {}).get("group_id")
    return _resolve_snmp_discovery_config(gid if gid is not None else group_id)


def _hosts_with_snmp_config(
    hosts: list[dict],
    group_id: int | None = None,
    enabled_only: bool = True,
) -> list[tuple[dict, dict]]:
    """``(host, effective SNMP config)`` for each host, dropping hosts whose
    config is disabled unless ``enabled_only`` is False. A host with its own
    enabled profile is kept even when its group has SNMP disabled. Each
    group's config is resolved once."""
    group_cfgs: dict[int | None, dict] = {}
    pairs: list[tuple[dict, dict]] = []
    for host in hosts:
        cfg = _host_snmp_profile_config(host)
        if cfg is None:
            gid = host.get("group_id")
            gid = gid if gid is not None else group_id
            if gid not in group_cfgs:
                group_cfgs[gid] = _resolve_snmp_discovery_config(gid)
            cfg = group_cfgs[gid]
        if enabled_only and not cfg.get("enabled"):
            continue
        pairs.append((host, cfg))
    return pairs
