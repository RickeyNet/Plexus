"""Named Ansible environments. Existing Ansible tasks use Built-in (broker id 0)."""

VERSION = 290
DESCRIPTION = "Versioned Ansible environments, checks and task references"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS ansible_environments (
               id          INTEGER PRIMARY KEY AUTOINCREMENT,
               name        TEXT NOT NULL UNIQUE,
               description TEXT NOT NULL DEFAULT '',
               version     INTEGER NOT NULL DEFAULT 0,
               revision    INTEGER NOT NULL DEFAULT 1
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS ansible_environment_versions (
               environment_id INTEGER NOT NULL REFERENCES ansible_environments(id) ON DELETE CASCADE,
               version        INTEGER NOT NULL,
               pins           TEXT NOT NULL,
               check_token    TEXT,
               checked_at     TEXT,
               check_result   TEXT,
               PRIMARY KEY (environment_id, version)
           )"""
    )
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ansible_environment_name ON ansible_environments (lower(name))")
    await db.execute(
        "INSERT INTO ansible_environments (id, name, description) VALUES (0, 'Built-in', 'Shipped with Plexus')"
        " ON CONFLICT (id) DO NOTHING"
    )
    await db.execute("ALTER TABLE playbooks ADD COLUMN IF NOT EXISTS ansible_environment_id INTEGER")
    await db.execute(
        """DO $$ BEGIN
           ALTER TABLE playbooks ADD CONSTRAINT fk_playbooks_ansible_environment_id_ansible_environments
               FOREIGN KEY (ansible_environment_id) REFERENCES ansible_environments(id);
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )
    await db.execute(
        "UPDATE playbooks SET ansible_environment_id = 0 WHERE type = 'ansible' AND ansible_environment_id IS NULL"
    )
    await db.commit()
