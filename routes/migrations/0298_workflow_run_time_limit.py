"""Keep the original time limit when a failed workflow runs again."""

VERSION = 298
DESCRIPTION = "Store the workflow time limit with each run"


async def up(db) -> None:
    await db.execute("ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS max_run_minutes INTEGER")
    await db.commit()
