"""Opt-in poller identities and single-release device attempts."""

VERSION = 294
DESCRIPTION = "Run selected jobs on paired pollers, with durable per-device outcomes"


async def up(db) -> None:
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS remote_plan TEXT")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS remote_nonce TEXT")
    await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_remote_nonce ON jobs(remote_nonce)")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_peer TEXT NOT NULL DEFAULT ''")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_generation INTEGER NOT NULL DEFAULT 0")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_groups TEXT NOT NULL DEFAULT '[]'")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_secrets TEXT NOT NULL DEFAULT '[]'")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_seen TIMESTAMPTZ")
    await db.execute("ALTER TABLE remote_pollers ADD COLUMN IF NOT EXISTS job_contract TEXT NOT NULL DEFAULT ''")
    await db.execute("""CREATE TABLE IF NOT EXISTS job_ssh_pins (
        host_id INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
        address TEXT NOT NULL, port INTEGER NOT NULL, fingerprint TEXT NOT NULL)""")
    await db.execute("""CREATE TABLE IF NOT EXISTS job_dispatcher (
        id INTEGER PRIMARY KEY, epoch BIGINT NOT NULL)""")
    await db.execute("""CREATE TABLE IF NOT EXISTS job_attempts (
        attempt TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        host_id INTEGER NOT NULL, poller_id INTEGER NOT NULL, generation INTEGER NOT NULL,
        epoch BIGINT, state TEXT NOT NULL DEFAULT 'waiting', deadline BIGINT,
        device_key TEXT NOT NULL, last_sequence INTEGER NOT NULL DEFAULT 0,
        issued_at BIGINT, receipt TEXT, UNIQUE(job_id, host_id), UNIQUE(job_id, device_key))""")
    await db.execute("""CREATE TABLE IF NOT EXISTS job_release_audit (
        job_id INTEGER NOT NULL, host_id INTEGER NOT NULL, poller_id INTEGER NOT NULL,
        generation INTEGER NOT NULL, launcher TEXT NOT NULL, approver TEXT,
        credential_id INTEGER NOT NULL, secret_ids TEXT NOT NULL,
        released_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY(job_id, host_id))""")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_job_device ON job_attempts(device_key, issued_at)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_job_offers ON job_attempts(poller_id, state, epoch)")
    await db.commit()
