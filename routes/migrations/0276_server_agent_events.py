"""
Migration 0276: where each Windows log of a server agent was read to.

Adds to ``server_agents``:
  - events_json - per Windows log (System, Application, Security) the record
    number and the time of the newest event Plexus has taken from the agent's
    health reports (``netcontrol.server_agent_events``). A report the agent
    sends again after a restart holds nothing newer, so it stores no event a
    second time. NULL: no event report yet (the agent sends none until its
    own configuration names events).

Existing agents get NULL. Idempotent.
"""

from __future__ import annotations

VERSION = 276
DESCRIPTION = "Remember where each Windows log of a server agent was read to"


async def up(db) -> None:
    await db.execute("ALTER TABLE server_agents ADD COLUMN IF NOT EXISTS events_json TEXT")
    await db.commit()
