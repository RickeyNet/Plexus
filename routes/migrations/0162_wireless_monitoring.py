"""
Migration 0162: wireless controller and access point monitoring.

Adds (``netcontrol.wireless_health``, ``routes.db.wireless``):

- ``wireless_controllers``: one row per inventory host the poll asked for
  the wireless controller tables, with the result of the last read (a
  controller, not one, not read), its vendor, when it was read and its
  access point and client totals. Goes with the host.
- ``wireless_aps``: one row per access point of a controller host
  (``scope_ref`` ``host:<id>``) or of a Meraki organization
  (``meraki:<source id>``), with its identity, state, clients, radios and
  the alert state the next read compares with. Controller-managed APs are
  not inventory hosts.
- ``wireless_ap_samples``: the client count and the radios of each AP at
  each read, kept for the monitoring ``retention_days``.
- ``wireless_ap_transitions``: each state change of an AP, kept for the
  ``sla_retention_days`` (the uptime and outages are computed from them).

Every step is idempotent.
"""

from __future__ import annotations

VERSION = 162
DESCRIPTION = "Add wireless controller and access point monitoring tables"


async def up(db) -> None:
    await db.execute(
        """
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
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS wireless_aps (
            id              SERIAL PRIMARY KEY,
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
            first_seen      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            state_since     TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_wireless_aps_key ON wireless_aps (scope_ref, ap_key)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_wireless_aps_host ON wireless_aps (host_id)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS wireless_ap_samples (
            id          BIGSERIAL PRIMARY KEY,
            ap_id       INTEGER NOT NULL REFERENCES wireless_aps(id) ON DELETE CASCADE,
            sampled_at  TIMESTAMPTZ NOT NULL,
            clients     INTEGER,
            radios      TEXT    NOT NULL DEFAULT '[]'
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_wireless_ap_samples_ap ON wireless_ap_samples (ap_id, sampled_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_wireless_ap_samples_at ON wireless_ap_samples (sampled_at)")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS wireless_ap_transitions (
            id          BIGSERIAL PRIMARY KEY,
            ap_id       INTEGER NOT NULL REFERENCES wireless_aps(id) ON DELETE CASCADE,
            old_state   TEXT    NOT NULL,
            new_state   TEXT    NOT NULL,
            changed_at  TIMESTAMPTZ NOT NULL
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_wireless_ap_transitions_ap ON wireless_ap_transitions (ap_id, changed_at)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_wireless_ap_transitions_at ON wireless_ap_transitions (changed_at)"
    )
