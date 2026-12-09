"""
Migration 0178: subnet fill alerts; a time index on the utilization snapshots.

Adds ``ipam_subnet_alerts``: the fill alert level (``warning``,
``critical``) of each IPAM subnet and VRF in alert, with why (``threshold``,
``forecast``), its in-use percent and forecast days at the last snapshot
pass, kept between passes so an alert escalates and resolves with
hysteresis (``netcontrol/ipam_snapshots.py``). A row goes when its alert
resolves.

Adds ``idx_ipam_util_captured`` on ``ipam_subnet_utilization (captured_at)``:
snapshots are now taken on a schedule, and the retention pass
(``prune_subnet_utilization``) and the forecast window select by time
alone. Idempotent.
"""

from __future__ import annotations

VERSION = 178
DESCRIPTION = "Subnet fill alert levels; time index on subnet utilization snapshots"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS ipam_subnet_alerts (
            subnet          TEXT    NOT NULL,
            vrf_name        TEXT    NOT NULL DEFAULT '',
            level           TEXT    NOT NULL DEFAULT 'warning',
            reason          TEXT    NOT NULL DEFAULT '',
            in_use_pct      DOUBLE PRECISION NOT NULL DEFAULT 0,
            days_to_target  DOUBLE PRECISION,
            raised_at       TEXT    NOT NULL DEFAULT NOW(),
            updated_at      TEXT    NOT NULL DEFAULT NOW(),
            PRIMARY KEY (subnet, vrf_name)
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_ipam_util_captured ON ipam_subnet_utilization (captured_at)")
    await db.commit()
