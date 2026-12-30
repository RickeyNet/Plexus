"""
Migration 0261: saved jobs, a job launch kept under a name.

``saved_jobs``: the task, targets, instruction set, inputs, priority and mode
of a job launch, the fields a launcher may change (``prompt_json``) and who
it is shared with (``visibility``, ``saved_job_access_groups``). It holds no
credential: ``saved_job_credentials`` keeps each user's own choice. ``jobs``
gains ``saved_job_id``, the saved job a job was launched from (NULL: none,
or since deleted).

Jobs from before keep NULL. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 261
DESCRIPTION = "Saved jobs: a job launch kept under a name, shared with access groups, with each user's credential"


async def _add_foreign_key(db, table: str, column: str, target: str) -> None:
    """The constraint under the name schema init gives it, which init skips
    while the column (or the table it points to) does not exist yet."""
    await db.execute(
        f"""DO $$ BEGIN
           ALTER TABLE {table} ADD CONSTRAINT fk_{table}_{column}_{target}
               FOREIGN KEY ({column}) REFERENCES {target}(id) ON DELETE SET NULL;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS saved_jobs (
               id                  INTEGER PRIMARY KEY AUTOINCREMENT,
               name                TEXT    NOT NULL,
               description         TEXT    NOT NULL DEFAULT '',
               owner_id            INTEGER REFERENCES users(id) ON DELETE SET NULL,
               owner_name          TEXT    NOT NULL DEFAULT '',
               visibility          TEXT    NOT NULL DEFAULT 'private',
               playbook_id         INTEGER REFERENCES playbooks(id) ON DELETE SET NULL,
               playbook_name       TEXT    NOT NULL DEFAULT '',
               playbook_filename   TEXT    NOT NULL DEFAULT '',
               inventory_group_id  INTEGER REFERENCES inventory_groups(id) ON DELETE SET NULL,
               dynamic_group_id    INTEGER,
               target_name         TEXT    NOT NULL DEFAULT '',
               host_ids            TEXT    DEFAULT NULL,
               ad_hoc_ips          TEXT    DEFAULT NULL,
               template_id         INTEGER REFERENCES templates(id) ON DELETE SET NULL,
               template_name       TEXT    NOT NULL DEFAULT '',
               parameters          TEXT    NOT NULL DEFAULT '{}',
               priority            INTEGER NOT NULL DEFAULT 2,
               commit_mode         INTEGER NOT NULL DEFAULT 0,
               prompt_json         TEXT    NOT NULL DEFAULT '{}',
               version             INTEGER NOT NULL DEFAULT 1,
               created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
               updated_by          TEXT    NOT NULL DEFAULT '',
               last_launched_at    TEXT
           )"""
    )
    await db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_jobs_owner_name
           ON saved_jobs (owner_id, LOWER(name)) WHERE owner_id IS NOT NULL"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS saved_job_access_groups (
               saved_job_id INTEGER NOT NULL REFERENCES saved_jobs(id) ON DELETE CASCADE,
               group_id     INTEGER NOT NULL REFERENCES access_groups(id) ON DELETE CASCADE,
               PRIMARY KEY (saved_job_id, group_id)
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS saved_job_credentials (
               saved_job_id  INTEGER NOT NULL REFERENCES saved_jobs(id) ON DELETE CASCADE,
               user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
               updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
               PRIMARY KEY (saved_job_id, user_id)
           )"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_saved_job_credentials_credential ON saved_job_credentials (credential_id)"
    )
    await _add_foreign_key(db, "saved_jobs", "dynamic_group_id", "dynamic_groups")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS saved_job_id INTEGER")
    await _add_foreign_key(db, "jobs", "saved_job_id", "saved_jobs")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_saved_job ON jobs (saved_job_id) WHERE saved_job_id IS NOT NULL"
    )
    await db.commit()
