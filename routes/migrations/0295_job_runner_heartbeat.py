"""Give running local jobs a full heartbeat window on upgrade."""

VERSION = 295
DESCRIPTION = "Track the last heartbeat of a running scheduled job"


async def up(db) -> None:
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS runner_heartbeat_at TIMESTAMPTZ")
    await db.execute(
        "UPDATE jobs SET runner_heartbeat_at = clock_timestamp() "
        "WHERE status = 'running' AND remote_plan IS NULL AND runner_heartbeat_at IS NULL"
    )
    await db.commit()
