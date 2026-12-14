"""
Migration 0199: app servers that share one database claim the hosts they poll.

``monitoring_poll_claims`` keeps one row per host: when a server last claimed
it (``claimed_at``) and when another may (``next_claim_at``), epoch seconds.
Each scheduled sweep claims its due hosts here (``db.claim_poll_hosts``)
before polling them, so an active and a standby server never poll a host
twice in one interval. New table only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 199
DESCRIPTION = "Claim each polled host for one app server per interval"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS monitoring_poll_claims (
               host_id        INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
               claimed_at     DOUBLE PRECISION NOT NULL DEFAULT 0,
               next_claim_at  DOUBLE PRECISION NOT NULL DEFAULT 0
           )"""
    )
    await db.commit()
