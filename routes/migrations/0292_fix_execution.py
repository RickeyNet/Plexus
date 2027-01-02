"""Guarded one-shot jobs. No existing proposal or job grants permission."""

VERSION = 292
DESCRIPTION = "Approved fix decisions, stop generation and runner reservations"


async def up(db) -> None:
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS fix_proposal_id BIGINT")
    await db.execute("ALTER TABLE fix_limits ADD COLUMN IF NOT EXISTS enabled INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE fix_limits ADD COLUMN IF NOT EXISTS generation BIGINT NOT NULL DEFAULT 1")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS job_id INTEGER")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS decided_by_id INTEGER")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS decided_by TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS warning_ack TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS runner_token TEXT")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMPTZ")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS stop_requested INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS actor TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE fix_proposals ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT ''")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_transitions (
            id BIGINT PRIMARY KEY AUTOINCREMENT,
            proposal_id BIGINT NOT NULL,
            revision INTEGER NOT NULL,
            job_id INTEGER,
            actor TEXT NOT NULL,
            previous_state TEXT,
            state TEXT NOT NULL,
            reason TEXT NOT NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )"""
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_job_fix ON jobs (fix_proposal_id) WHERE fix_proposal_id IS NOT NULL")
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_fix_job ON fix_proposals (job_id) WHERE job_id IS NOT NULL")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_starts ON fix_proposals (started_at) WHERE started_at IS NOT NULL")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_history ON fix_transitions (proposal_id)")
    # All invalidation paths, including an alert update in a different process,
    # end the queued job and record the transition in the same transaction.
    await db.execute(
        """CREATE OR REPLACE FUNCTION record_fix_change() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND OLD.state = NEW.state AND OLD.stop_requested = NEW.stop_requested THEN
                RETURN NEW;
            END IF;
            INSERT INTO fix_transitions (proposal_id, revision, job_id, actor, previous_state, state, reason)
                VALUES (NEW.id, NEW.revision, NEW.job_id, COALESCE(NULLIF(NEW.actor, ''), 'system'),
                        OLD.state, NEW.state, COALESCE(NULLIF(NEW.reason, ''), NEW.state));
            IF OLD.state = 'approved' AND NEW.state <> 'running' THEN
                UPDATE jobs SET status = 'cancelled', end_reason = 'not_started',
                    cancelled_by = NEW.actor, cancelled_at = NOW()::text, finished_at = NOW()::text
                    WHERE id = OLD.job_id AND fix_proposal_id = NEW.id AND status = 'queued';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql"""
    )
    await db.execute("DROP TRIGGER IF EXISTS fix_history ON fix_proposals")
    await db.execute(
        """CREATE TRIGGER fix_history AFTER INSERT OR UPDATE OF state, stop_requested ON fix_proposals
           FOR EACH ROW EXECUTE FUNCTION record_fix_change()"""
    )
    await db.execute(
        """CREATE OR REPLACE FUNCTION stop_rule_fixes() RETURNS trigger AS $$
        BEGIN
            UPDATE fix_proposals SET actor = 'system', reason = 'rule_changed', stop_requested = 1,
                state = CASE WHEN state = 'running' THEN state ELSE 'stale' END,
                ended_at = CASE WHEN state = 'running' THEN NULL ELSE NOW() END
                WHERE rule_id = OLD.id AND state IN ('pending','approved','running');
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql"""
    )
    await db.execute("DROP TRIGGER IF EXISTS stop_rule_fixes ON fix_rules")
    await db.execute(
        """CREATE TRIGGER stop_rule_fixes AFTER UPDATE OR DELETE ON fix_rules
           FOR EACH ROW EXECUTE FUNCTION stop_rule_fixes()"""
    )
    await db.execute(
        """CREATE OR REPLACE FUNCTION end_alert_fix_occurrence() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR
               (OLD.state = 'open' AND OLD.acknowledged = 0 AND OLD.cleared_at IS NULL AND OLD.resolved_at IS NULL
                AND (NEW.state <> 'open' OR NEW.acknowledged <> 0 OR NEW.cleared_at IS NOT NULL
                     OR NEW.resolved_at IS NOT NULL)) THEN
                UPDATE fix_proposals SET actor = 'system', reason = 'alert_ended', stop_requested = 1,
                    state = CASE WHEN state = 'running' THEN state ELSE 'stale' END,
                    ended_at = CASE WHEN state = 'running' THEN NULL ELSE NOW() END
                    WHERE alert_id = OLD.id AND state IN ('pending','approved','running');
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                NEW.fix_generation := OLD.fix_generation + 1;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql"""
    )
    await db.execute(
        """UPDATE fix_proposals SET state = 'stale', ended_at = NOW(), reason = 'missing_control'
           WHERE state = 'pending' AND plan_json::jsonb->>'switch_generation' IS NULL"""
    )
    await db.commit()
