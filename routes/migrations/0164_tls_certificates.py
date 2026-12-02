"""
Migration 0164: the certificate inventory (TLS certificates of inventory
hosts, manual entries, scan overrides and schedule).

Adds ``tls_certificates`` (``netcontrol.cert_inventory``,
``routes.db.tls_certificates``): one row per certificate, the current one on
a port of an inventory host (``scan_key`` ``<host_id>:<port>``, unique) or a
manual entry. Rows go with their host (``ON DELETE CASCADE``).

Adds ``tls_certificate_changes``: the replacements of a checked certificate
(old and new fingerprint), bounded per certificate and by the retention;
they go with their certificate.

Adds ``tls_cert_scan_overrides``: the per inventory group and per host
opt-out and extra ports, one row per group or host, going with it.

Adds ``tls_cert_scan_state``: per host, when its next check is due, its
last check and the claim of the process checking it.

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 164
DESCRIPTION = "Add the certificate inventory tables"


async def up(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS tls_certificates (
            id                  SERIAL PRIMARY KEY,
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
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_certificates_scan_key ON tls_certificates (scan_key)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_tls_certificates_host ON tls_certificates (host_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_tls_certificates_not_after ON tls_certificates (not_after)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS tls_certificate_changes (
            id              BIGSERIAL PRIMARY KEY,
            certificate_id  INTEGER NOT NULL REFERENCES tls_certificates(id) ON DELETE CASCADE,
            changed_at      TIMESTAMPTZ NOT NULL,
            old_fingerprint TEXT    NOT NULL DEFAULT '',
            new_fingerprint TEXT    NOT NULL DEFAULT '',
            old_not_after   TIMESTAMPTZ,
            new_not_after   TIMESTAMPTZ,
            old_issuer      TEXT    NOT NULL DEFAULT '',
            new_issuer      TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_tls_certificate_changes_cert "
        "ON tls_certificate_changes (certificate_id, changed_at DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_tls_certificate_changes_time ON tls_certificate_changes (changed_at)"
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS tls_cert_scan_overrides (
            id          SERIAL PRIMARY KEY,
            host_id     INTEGER REFERENCES hosts(id) ON DELETE CASCADE,
            group_id    INTEGER REFERENCES inventory_groups(id) ON DELETE CASCADE,
            enabled     INTEGER,
            ports       TEXT    NOT NULL DEFAULT '[]',
            updated_by  TEXT    NOT NULL DEFAULT '',
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_cert_scan_overrides_host ON tls_cert_scan_overrides (host_id)"
    )
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_tls_cert_scan_overrides_group ON tls_cert_scan_overrides (group_id)"
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS tls_cert_scan_state (
            host_id         INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
            next_scan_at    TIMESTAMPTZ NOT NULL,
            last_scan_at    TIMESTAMPTZ,
            last_result     TEXT    NOT NULL DEFAULT '',
            claimed_at      TIMESTAMPTZ
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_tls_cert_scan_state_due ON tls_cert_scan_state (next_scan_at)")
    await db.commit()
