"""Keep alert rule counts and durations across collections and server restarts."""

VERSION = 288
DESCRIPTION = "Remember alert rule progress on collected entity values"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS topology_rule_holds (
            provider        TEXT    NOT NULL,
            org_ref         INTEGER NOT NULL,
            entity_key      TEXT    NOT NULL,
            rule_id         INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
            sampled_at      TEXT    NOT NULL,
            streak          INTEGER NOT NULL,
            since           TEXT,
            previous_value  DOUBLE PRECISION,
            previous_at     TEXT,
            PRIMARY KEY (provider, org_ref, entity_key, rule_id)
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_topology_rule_holds_rule ON topology_rule_holds (rule_id)")
    await db.commit()
