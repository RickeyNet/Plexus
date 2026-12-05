"""
Migration 0174: vendor security feeds for the server-side Linux package CVE
check (``netcontrol.integrations.os_cves``, docs/os-cve-feeds.md).

Adds:
  - os_cve_settings - the feature's settings (``enabled``: whether Plexus
    downloads the feeds; on when absent).
  - os_cve_feeds - one row per feed (``ubuntu:noble``, ``debian:bookworm``,
    ``arch``): when a host last asked for it, when its stored data was
    downloaded, the last attempt, its state and a short error, a version
    that changes with every stored download, and row counts.
  - os_cve_tests, os_cve_clauses, os_cve_sets, os_cve_definitions - a
    feed's parsed data: package and kernel tests, AND clauses of tests, OR
    sets of clauses, and the CVE definitions that hold when their set does.

Nothing exists before, so nothing changes on upgrade. Every step is
idempotent.
"""

from __future__ import annotations

VERSION = 174
DESCRIPTION = "Add the vendor security feeds of the server-side Linux package CVE check"

STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS os_cve_settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS os_cve_feeds (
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
    )""",
    """CREATE TABLE IF NOT EXISTS os_cve_tests (
        feed     TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
        test_no  INTEGER NOT NULL,
        kind     TEXT    NOT NULL,
        name     TEXT    NOT NULL DEFAULT '',
        version  TEXT    NOT NULL DEFAULT '',
        extra    TEXT    NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_os_cve_tests_name ON os_cve_tests (feed, name)",
    "CREATE INDEX IF NOT EXISTS idx_os_cve_tests_kind ON os_cve_tests (feed, kind)",
    """CREATE TABLE IF NOT EXISTS os_cve_clauses (
        feed       TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
        clause_no  INTEGER NOT NULL,
        test_no    INTEGER NOT NULL,
        PRIMARY KEY (feed, clause_no, test_no)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_os_cve_clauses_test ON os_cve_clauses (feed, test_no)",
    """CREATE TABLE IF NOT EXISTS os_cve_sets (
        feed       TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
        set_no     INTEGER NOT NULL,
        clause_no  INTEGER NOT NULL,
        PRIMARY KEY (feed, set_no, clause_no)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_os_cve_sets_clause ON os_cve_sets (feed, clause_no)",
    """CREATE TABLE IF NOT EXISTS os_cve_definitions (
        feed      TEXT    NOT NULL REFERENCES os_cve_feeds(feed) ON DELETE CASCADE,
        def_no    INTEGER NOT NULL,
        cve       TEXT    NOT NULL,
        severity  TEXT    NOT NULL,
        set_no    INTEGER NOT NULL,
        package   TEXT    NOT NULL DEFAULT '',
        PRIMARY KEY (feed, def_no)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_os_cve_definitions_set ON os_cve_definitions (feed, set_no)",
)


async def up(db) -> None:
    for statement in STATEMENTS:
        await db.execute(statement)
    await db.commit()
