"""Durable fix matches. Existing alerts and runs do not create events."""

VERSION = 288
DESCRIPTION = "Single-device fix proposals and alert occurrence tracking"


async def up(db) -> None:
    await db.execute("ALTER TABLE monitoring_alerts ADD COLUMN IF NOT EXISTS fix_generation BIGINT NOT NULL DEFAULT 1")
    await db.execute("ALTER TABLE diagnosis_runs ADD COLUMN IF NOT EXISTS alert_generation BIGINT")
    await db.execute("ALTER TABLE diagnosis_runs ADD COLUMN IF NOT EXISTS started_by_id INTEGER")
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_events (
            id BIGINT PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            host_id INTEGER NOT NULL,
            alert_id BIGINT,
            generation BIGINT,
            run_id INTEGER,
            observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            evidence_json TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT '',
            proposal_id BIGINT
        )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_proposals (
            id BIGINT PRIMARY KEY AUTOINCREMENT,
            event_id BIGINT NOT NULL UNIQUE,
            host_id INTEGER NOT NULL,
            alert_id BIGINT,
            generation BIGINT,
            rule_id INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            plan_json TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at TIMESTAMPTZ NOT NULL,
            ended_at TIMESTAMPTZ
        )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_limits (
            id INTEGER PRIMARY KEY,
            overflow BIGINT NOT NULL DEFAULT 0
        )"""
    )
    await db.execute("INSERT INTO fix_limits (id) VALUES (1), (2) ON CONFLICT DO NOTHING")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_events_due ON fix_events (id) WHERE outcome = ''")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_events_link ON fix_events (proposal_id)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_events_age ON fix_events (observed_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_ended ON fix_proposals (ended_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_created ON fix_proposals (created_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_occurrence ON fix_proposals (alert_id, generation)")
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_fix_host_busy ON fix_proposals (host_id)
           WHERE state IN ('pending', 'approved', 'running', 'verifying')"""
    )
    # Bulk edits, suppression, automatic resolution and undo all use different
    # UPDATE paths. Invalidate before any of them can make an old link live again.
    await db.execute(
        """CREATE OR REPLACE FUNCTION end_alert_fix_occurrence() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR
               (OLD.state = 'open' AND OLD.acknowledged = 0 AND OLD.cleared_at IS NULL AND OLD.resolved_at IS NULL
                AND (NEW.state <> 'open' OR NEW.acknowledged <> 0 OR NEW.cleared_at IS NOT NULL
                     OR NEW.resolved_at IS NOT NULL)) THEN
                UPDATE fix_proposals SET state = 'stale', ended_at = NOW()
                    WHERE alert_id = OLD.id AND state = 'pending';
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                NEW.fix_generation := OLD.fix_generation + 1;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql"""
    )
    await db.execute("DROP TRIGGER IF EXISTS end_fix_occurrence ON monitoring_alerts")
    await db.execute(
        """CREATE TRIGGER end_fix_occurrence
           BEFORE DELETE OR UPDATE OF state, acknowledged, cleared_at, resolved_at ON monitoring_alerts
           FOR EACH ROW EXECUTE FUNCTION end_alert_fix_occurrence()"""
    )
    await db.commit()
