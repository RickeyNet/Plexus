"""
Migration 0270: the steps of a workflow run, and what a job says about the
run it belongs to (``netcontrol/workflow_engine.py``, ``routes/db/workflows.py``).

``workflow_run_steps``: one row per step of a run, made with the run. It
keeps how the step stands, the run's own copy of what it launches
(``spec_json``, ``host_ids``, ``credential_id``) and its job. ``job_id`` is
unique, so a step never has two jobs.

``jobs`` gains ``workflow_run_id`` and ``workflow_step`` (the run and step a
job was made for) and ``end_reason``: ``''`` for a job that ran, ``not_started``
for one refused before it started, ``interrupted`` for one a server restart
ended. Jobs from before this migration have ``''``, which reads as "ran and
failed", their meaning until now.

Also in the base schema (``routes.database.SCHEMA``), which runs first.
Running it again changes nothing.
"""

from __future__ import annotations

VERSION = 270
DESCRIPTION = "Workflow runs: one row per step, and the run, step and end reason of a job"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS workflow_run_steps (
               run_id        INTEGER NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
               step_key      TEXT    NOT NULL,
               kind          TEXT    NOT NULL DEFAULT 'job',
               state         TEXT    NOT NULL DEFAULT 'waiting',
               reason        TEXT    NOT NULL DEFAULT '',
               attempt       INTEGER NOT NULL DEFAULT 1,
               spec_json     TEXT    NOT NULL DEFAULT '{}',
               host_ids      TEXT    DEFAULT NULL,
               credential_id INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
               job_id        INTEGER UNIQUE REFERENCES jobs(id) ON DELETE SET NULL,
               job_status    TEXT    NOT NULL DEFAULT '',
               hosts_ok      INTEGER NOT NULL DEFAULT 0,
               hosts_failed  INTEGER NOT NULL DEFAULT 0,
               hosts_skipped INTEGER NOT NULL DEFAULT 0,
               outputs_json  TEXT    NOT NULL DEFAULT '{}',
               deadline_utc  TEXT,
               decided_by_id INTEGER,
               decided_by    TEXT    NOT NULL DEFAULT '',
               decided_at    TEXT,
               comment       TEXT    NOT NULL DEFAULT '',
               started_at    TEXT,
               finished_at   TEXT,
               PRIMARY KEY (run_id, step_key)
           )"""
    )
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS workflow_run_id INTEGER")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS workflow_step TEXT")
    await db.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS end_reason TEXT NOT NULL DEFAULT ''")
    # The constraint under the name schema init gives it, which init skips
    # while the column does not exist yet.
    await db.execute(
        """DO $$ BEGIN
           ALTER TABLE jobs ADD CONSTRAINT fk_jobs_workflow_run_id_workflow_runs
               FOREIGN KEY (workflow_run_id) REFERENCES workflow_runs(id) ON DELETE SET NULL;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_workflow_run ON jobs (workflow_run_id) WHERE workflow_run_id IS NOT NULL"
    )
    await db.commit()
