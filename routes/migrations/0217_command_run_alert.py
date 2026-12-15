"""
Migration 0217: command runs kept with an alert.

``command_runs`` gains ``alert_id``, the alert a run collected evidence for
(NULL: a run of the command runner), and its partial index. Such a run goes
with its alert, not with the job history
(``netcontrol/routes/alert_commands.py``).

Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 217
DESCRIPTION = "Command runs: the alert a run was made for"


async def up(db) -> None:
    await db.execute("ALTER TABLE command_runs ADD COLUMN IF NOT EXISTS alert_id BIGINT")
    # The name schema init gives this constraint (``_extract_postgres_fks``),
    # which skipped it on a database that had no such column yet.
    await db.execute(
        """DO $$ BEGIN
           ALTER TABLE command_runs ADD CONSTRAINT
               fk_command_runs_alert_id_monitoring_alerts
               FOREIGN KEY (alert_id) REFERENCES monitoring_alerts(id) ON DELETE CASCADE;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_command_runs_alert ON command_runs (alert_id) WHERE alert_id IS NOT NULL"
    )
    await db.commit()
