"""
Migration 0229: link state captures to upgrade devices and config backups.

``state_captures.upgrade_device_id`` ties the before and after captures of an
upgrade to the campaign device they were taken for; they go when the campaign
or the device is deleted. ``state_capture_hosts.config_backup_id`` names the
config backup taken on the same session; deleting the backup keeps the capture
and empties the link. ``upgrade_devices`` gains the columns that hold the
verdict of comparing the two captures and the hold before commit.

Existing captures are linked to nothing and every device starts with no
verdict. Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 229
DESCRIPTION = "Link state captures to upgrade devices and config backups; add upgrade device verdict columns"

_DEVICE_COLUMNS = (
    "state_verdict TEXT NOT NULL DEFAULT ''",
    "state_reasons TEXT NOT NULL DEFAULT '[]'",
    "commit_deadline TEXT",
    "held_at TEXT",
    "commit_override_by TEXT NOT NULL DEFAULT ''",
    "commit_override_reason TEXT NOT NULL DEFAULT ''",
)


async def _foreign_key(db, table: str, column: str, target: str, on_delete: str) -> None:
    # The name schema init gives this constraint (``_extract_postgres_fks``),
    # which skipped it on a database that had no such column yet.
    await db.execute(
        f"""DO $$ BEGIN
           ALTER TABLE {table} ADD CONSTRAINT fk_{table}_{column}_{target}
               FOREIGN KEY ({column}) REFERENCES {target}(id) ON DELETE {on_delete};
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""  # nosec B608 - fixed names
    )


async def up(db) -> None:
    for column in _DEVICE_COLUMNS:
        await db.execute(f"ALTER TABLE upgrade_devices ADD COLUMN IF NOT EXISTS {column}")  # nosec B608 - constants
    await db.execute("ALTER TABLE state_captures ADD COLUMN IF NOT EXISTS upgrade_device_id INTEGER")
    await db.execute("ALTER TABLE state_capture_hosts ADD COLUMN IF NOT EXISTS config_backup_id INTEGER")
    await _foreign_key(db, "state_captures", "upgrade_device_id", "upgrade_devices", "CASCADE")
    await _foreign_key(db, "state_capture_hosts", "config_backup_id", "config_backups", "SET NULL")
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_state_captures_upgrade_device
           ON state_captures (upgrade_device_id) WHERE upgrade_device_id IS NOT NULL"""
    )
    await db.execute(
        """CREATE INDEX IF NOT EXISTS idx_state_capture_hosts_backup
           ON state_capture_hosts (config_backup_id) WHERE config_backup_id IS NOT NULL"""
    )
    await db.commit()
