"""Keep saved overrides and job history even after an environment is removed."""

VERSION = 289
DESCRIPTION = "Ansible environment choices on saved jobs and version snapshots on runs"


async def up(db) -> None:
    await db.execute("ALTER TABLE saved_jobs ADD COLUMN IF NOT EXISTS ansible_environment_id INTEGER")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ansible_environment_id INTEGER")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ansible_environment_name TEXT")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ansible_environment_version INTEGER")
    await db.commit()
