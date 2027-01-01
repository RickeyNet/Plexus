"""Keep pre-existing saved jobs central and consume a workflow review once."""

VERSION = 293
DESCRIPTION = "Saved job destinations and single-use workflow destination reviews"


async def up(db):
    await db.execute("ALTER TABLE saved_jobs ADD COLUMN IF NOT EXISTS run_from TEXT NOT NULL DEFAULT 'central'")
    await db.execute("ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS destination_nonce TEXT")
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_destination_nonce ON workflow_runs(destination_nonce)")
    await db.commit()
