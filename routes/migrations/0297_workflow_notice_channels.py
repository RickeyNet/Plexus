"""Remember which channels already heard how a scheduled workflow run ended."""

VERSION = 297
DESCRIPTION = "Share notice recipients between a workflow run and its schedule"


async def up(db) -> None:
    await db.execute("ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS notified_channel_ids TEXT")
    await db.commit()
