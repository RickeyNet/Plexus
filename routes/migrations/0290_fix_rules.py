"""Versioned fix definitions. Losing a job or credential leaves a repairable rule."""

VERSION = 290
DESCRIPTION = "Disabled-by-default fix rules for saved jobs"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS fix_rules (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id            INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            inventory_group_id  INTEGER NOT NULL REFERENCES inventory_groups(id) ON DELETE CASCADE,
            saved_job_id        INTEGER REFERENCES saved_jobs(id) ON DELETE SET NULL,
            saved_job_version   INTEGER NOT NULL,
            playbook_id         INTEGER REFERENCES playbooks(id) ON DELETE SET NULL,
            credential_id       INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
            definition_json     TEXT NOT NULL,
            revision            INTEGER NOT NULL DEFAULT 1,
            enabled             INTEGER NOT NULL DEFAULT 0,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_fix_rules_job ON fix_rules (saved_job_id)")
    await db.commit()
