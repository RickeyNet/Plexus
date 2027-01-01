"""Stop schedules whose creators were disabled or deleted before this upgrade."""

VERSION = 294
DESCRIPTION = "Pause job schedules of disabled accounts and archive those of deleted accounts"


async def up(db) -> None:
    await db.execute(
        "UPDATE job_schedules SET state = 'paused', reason = 'owner_disabled', next_due_utc = NULL, "
        "revision = revision + 1, updated_at = datetime('now'), updated_by = 'Plexus' "
        "WHERE state = 'enabled' AND creator_id IN (SELECT id FROM users WHERE disabled <> 0)"
    )
    await db.execute(
        "UPDATE job_schedules SET state = 'archived', reason = 'owner_deleted', next_due_utc = NULL, "
        "revision = revision + 1, updated_at = datetime('now'), updated_by = 'Plexus' "
        "WHERE state <> 'archived' AND creator_id IS NULL"
    )
    await db.commit()
