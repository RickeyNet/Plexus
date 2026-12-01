"""
Migration 0154: path tests (scheduled traceroute from the Plexus server).

Adds ``path_tests`` (``netcontrol.path_tests``, ``routes.db.path_tests``):
one row per test, its settings, status and the state a run updates. The
optional inventory host is ``ON DELETE SET NULL``: deleting the host keeps
the test, without a host. Test names are unique ignoring case.

Adds ``path_test_runs``: one row per run with its hops as JSON text, kept
for the monitoring ``retention_days``; runs go with their test
(``ON DELETE CASCADE``).

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 154
DESCRIPTION = "Add path_tests and path_test_runs"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS path_tests (
            id                    SERIAL PRIMARY KEY,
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
            created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_path_tests_name ON path_tests (LOWER(name))")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_path_tests_host ON path_tests (host_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS path_test_runs (
            id              BIGSERIAL PRIMARY KEY,
            path_test_id    INTEGER NOT NULL REFERENCES path_tests(id) ON DELETE CASCADE,
            started_at      TIMESTAMPTZ NOT NULL,
            status          TEXT    NOT NULL,
            hop_count       INTEGER NOT NULL DEFAULT 0,
            rtt_ms          DOUBLE PRECISION,
            changed         INTEGER NOT NULL DEFAULT 0,
            path_hash       TEXT    NOT NULL DEFAULT '',
            hops            TEXT    NOT NULL DEFAULT '[]',
            error           TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_path_test_runs_test ON path_test_runs (path_test_id, started_at DESC)"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_path_test_runs_started ON path_test_runs (started_at)")
    await db.commit()
