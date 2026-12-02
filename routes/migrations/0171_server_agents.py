"""Bind one independently revocable Linux agent to an inventory host."""

VERSION = 171
DESCRIPTION = "Add Linux server agent enrollment and latest reports"


async def up(db) -> None:
    await db.execute("""
        CREATE TABLE IF NOT EXISTS server_agents (
            host_id       INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
            token_hash    TEXT NOT NULL UNIQUE,
            enrolled_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen_at  TIMESTAMPTZ,
            posture_at    TIMESTAMPTZ,
            health_json   TEXT,
            posture_json  TEXT
        )
    """)
