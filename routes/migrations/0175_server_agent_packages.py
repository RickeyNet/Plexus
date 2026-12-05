"""
Migration 0175: the package inventory of a Linux server agent.

Adds to ``server_agents``:
  - packages_json - the installed packages of the latest posture report
    (``netcontrol.routes.host_monitor.PackagesCheck``), kept apart from
    ``posture_json`` so that the readers of the posture (the agent list,
    the alert evaluation every minute) never load it. Plexus assesses it
    against the distribution's CVE feed (``netcontrol.integrations.os_cves``).
    NULL: no inventory (an agent of an earlier release, or a DNF host).

Existing agents get NULL until their next posture report. Idempotent.
"""

from __future__ import annotations

VERSION = 175
DESCRIPTION = "Keep the package inventory of Linux server agents apart from their posture"


async def up(db) -> None:
    await db.execute("ALTER TABLE server_agents ADD COLUMN IF NOT EXISTS packages_json TEXT")
    await db.commit()
