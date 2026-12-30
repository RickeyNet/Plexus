"""Let a ChatOps preset link to a saved job. Existing copied specs stay intact."""

VERSION = 263
DESCRIPTION = "ChatOps job presets can point to saved jobs"


async def up(db) -> None:
    # rules: allow migration-column-in-schema -- migration 0105 creates chatops_job_presets
    await db.execute("ALTER TABLE chatops_job_presets ADD COLUMN IF NOT EXISTS saved_job_id INTEGER")
    await db.execute(
        """DO $$ BEGIN
           ALTER TABLE chatops_job_presets ADD CONSTRAINT fk_chatops_job_presets_saved_job_id_saved_jobs
               FOREIGN KEY (saved_job_id) REFERENCES saved_jobs(id) ON DELETE SET NULL;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )
    await db.commit()
