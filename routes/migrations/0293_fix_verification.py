"""Persist recovery reads and retry deadlines across queue server restarts."""

VERSION = 293
DESCRIPTION = "Check the condition after an approved fix"


async def up(db):
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS fix_occurrence_start BIGINT NOT NULL DEFAULT 1")
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS fix_condition_json TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_attempts INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_due TIMESTAMPTZ")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_poll_id BIGINT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_read_at TIMESTAMPTZ")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_fault INTEGER")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_result TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS check_counter TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS rule_disabled INTEGER NOT NULL DEFAULT 0")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_checks ON fix_proposals (check_due) WHERE state = 'verifying'")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_failure_streaks (
               rule_id INTEGER PRIMARY KEY REFERENCES fix_rules(id) ON DELETE CASCADE,
               revision INTEGER NOT NULL,
               failures INTEGER NOT NULL
           )"""
    )
    # A timeout or interrupted job can also end as unknown outside the
    # verifier. Reset only that revision, without updating the rule itself
    # (which would invalidate other approved fixes).
    await db.execute(
        """CREATE OR REPLACE FUNCTION reset_fix_failure_streak() RETURNS trigger AS $$
           BEGIN
               DELETE FROM fix_failure_streaks WHERE rule_id = NEW.rule_id AND revision = NEW.revision;
               RETURN NULL;
           END;
           $$ LANGUAGE plpgsql"""
    )
    await db.execute("DROP TRIGGER IF EXISTS reset_fix_failure_streak ON fix_proposals")
    await db.execute(
        """CREATE TRIGGER reset_fix_failure_streak AFTER UPDATE OF state ON fix_proposals
           FOR EACH ROW WHEN (OLD.state <> NEW.state AND NEW.state IN ('verified', 'unknown'))
           EXECUTE FUNCTION reset_fix_failure_streak()"""
    )
    await db.commit()
