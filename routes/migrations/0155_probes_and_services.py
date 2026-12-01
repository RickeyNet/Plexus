"""
Migration 0155: synthetic probes and services (docs/service-monitoring.md).

Adds:

  - synthetic_probes - one row per scheduled HTTP / TCP / DNS / ICMP check
    run from the Plexus server (``netcontrol.synthetic_probes``): its
    settings (``options_json`` per type), its state (``status``,
    ``consecutive_failures``, ``latency_streak``, the last result, the
    certificate expiry read), which of its alerts are raised
    (``alert_down`` / ``alert_latency`` / ``alert_cert``) and when a
    scheduler last claimed it (``claimed_at``: one app process runs a check).
    ``host_id`` is the inventory host its alerts go to; deleting the host
    keeps the probe without one.
  - synthetic_probe_results - every check (kept for the monitoring
    ``retention_days``).
  - synthetic_probe_daily - per probe and UTC day: checks, up checks, and
    count / sum / sum of squares / max of the latency and count / sum of
    the loss (kept for ``sla_retention_days``).
  - services, service_members - a named set of hosts, interfaces and probes
    with its status, its stored SLA result (``sla_status_json``) and the
    state of each member as the last evaluation found it. A member goes
    with its host or probe.
  - service_status_history - the status periods of each service (kept for
    ``sla_retention_days``).

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 155
DESCRIPTION = "Add synthetic probes and services"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS synthetic_probes (
            id                    SERIAL PRIMARY KEY,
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
            latency_warn_ms       DOUBLE PRECISION,
            options_json          TEXT    NOT NULL DEFAULT '{}',
            status                TEXT    NOT NULL DEFAULT 'unknown',
            status_since          TIMESTAMPTZ,
            last_checked_at       TIMESTAMPTZ,
            last_latency_ms       DOUBLE PRECISION,
            last_packet_loss_pct  DOUBLE PRECISION,
            last_detail           TEXT    NOT NULL DEFAULT '',
            consecutive_failures  INTEGER NOT NULL DEFAULT 0,
            latency_streak        INTEGER NOT NULL DEFAULT 0,
            cert_expires_at       TIMESTAMPTZ,
            alert_down            INTEGER NOT NULL DEFAULT 0,
            alert_latency         INTEGER NOT NULL DEFAULT 0,
            alert_cert            INTEGER NOT NULL DEFAULT 0,
            claimed_at            TIMESTAMPTZ,
            created_by            TEXT    NOT NULL DEFAULT '',
            created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_synthetic_probes_name ON synthetic_probes (LOWER(name))")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_synthetic_probes_host ON synthetic_probes (host_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS synthetic_probe_results (
            id              BIGSERIAL PRIMARY KEY,
            probe_id        INTEGER NOT NULL REFERENCES synthetic_probes(id) ON DELETE CASCADE,
            checked_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status          TEXT    NOT NULL,
            latency_ms      DOUBLE PRECISION,
            packet_loss_pct DOUBLE PRECISION,
            detail          TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_synthetic_probe_results_probe ON synthetic_probe_results (probe_id, checked_at)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_synthetic_probe_results_time ON synthetic_probe_results (checked_at)"
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS synthetic_probe_daily (
            probe_id        INTEGER NOT NULL REFERENCES synthetic_probes(id) ON DELETE CASCADE,
            day             TEXT    NOT NULL,
            checks          INTEGER NOT NULL DEFAULT 0,
            up_checks       INTEGER NOT NULL DEFAULT 0,
            latency_count   INTEGER NOT NULL DEFAULT 0,
            latency_sum     DOUBLE PRECISION NOT NULL DEFAULT 0,
            latency_sum_sq  DOUBLE PRECISION NOT NULL DEFAULT 0,
            latency_max     DOUBLE PRECISION,
            loss_count      INTEGER NOT NULL DEFAULT 0,
            loss_sum        DOUBLE PRECISION NOT NULL DEFAULT 0,
            PRIMARY KEY (probe_id, day)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_synthetic_probe_daily_day ON synthetic_probe_daily (day)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS services (
            id                  SERIAL PRIMARY KEY,
            name                TEXT    NOT NULL,
            description         TEXT    NOT NULL DEFAULT '',
            enabled             INTEGER NOT NULL DEFAULT 1,
            uptime_target_pct   DOUBLE PRECISION,
            uptime_warning_pct  DOUBLE PRECISION,
            latency_target_ms   DOUBLE PRECISION,
            latency_warning_ms  DOUBLE PRECISION,
            window_days         INTEGER NOT NULL DEFAULT 30,
            status              TEXT    NOT NULL DEFAULT 'unknown',
            status_since        TIMESTAMPTZ,
            alert_level         INTEGER NOT NULL DEFAULT 0,
            sla_status_json     TEXT    NOT NULL DEFAULT '{}',
            sla_evaluated_at    TIMESTAMPTZ,
            created_by          TEXT    NOT NULL DEFAULT '',
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_services_name ON services (LOWER(name))")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS service_members (
            id          SERIAL PRIMARY KEY,
            service_id  INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
            member_type TEXT    NOT NULL,
            host_id     INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
            if_name     TEXT    NOT NULL DEFAULT '',
            probe_id    INTEGER REFERENCES synthetic_probes(id) ON DELETE CASCADE,
            group_name  TEXT    NOT NULL DEFAULT '',
            state       TEXT    NOT NULL DEFAULT 'unknown',
            detail      TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_service_members_service ON service_members (service_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_service_members_host ON service_members (host_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_service_members_probe ON service_members (probe_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS service_status_history (
            id          SERIAL PRIMARY KEY,
            service_id  INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
            status      TEXT    NOT NULL,
            started_at  TIMESTAMPTZ NOT NULL,
            ended_at    TIMESTAMPTZ
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_service_status_history_service "
        "ON service_status_history (service_id, started_at)"
    )
    await db.commit()
