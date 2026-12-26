# Diagnosis runbooks: read-only, step by step

Status: runbooks and runs are built, and runbooks are listed, created and edited
under Delegator > Diagnosis. The built-in runbooks and the screen for runs are
not. "As built" at the end lists where the runs differ. The decisions below were made by the assistant
from the existing command runner, running checks and path tests. They have not
been reviewed by the owner.

## Why

An alert says what happened on a device. The next question is always the same:
what is the device doing right now, and where does the evidence point? Today an
operator opens the alert, reads the "what to check" list, runs the show
commands by hand from the command runner, and works out the answer alone.

A diagnosis runbook is an ordered list of steps. Each step collects one piece
of evidence about a device (or about a saved path test), judges it pass, fail
or not read, and then either moves to the next step, jumps to a named later
step, or ends the run with a finding. The run ends with one finding the
operator can act on, plus the evidence behind it.

The steps reuse what Plexus already has. Nothing new talks to devices.

- **Show commands**: the allow lists in `netcontrol/drivers/show_commands.py`,
  reached through `netcontrol/alert_commands.py` (`commands_for`) and sent by the
  command runner (`netcontrol/routes/command_runs.py`).
- **Running state checks**: `netcontrol/running_checks.py` (`measure`,
  `verdict`, `describe`), so a step's pass or fail is the same judgement a
  running check makes.
- **Polled values**: the newest stored poll (`POLL_METRICS` in
  `netcontrol/running_checks.py`); no device is contacted.
- **Ping**: `netcontrol/routes/icmp.py` (`ping_host`).
- **Path test**: a saved path test and its stored runs
  (`netcontrol/routes/path_tests.py`, `routes/db/path_tests.py`). A diagnosis
  reads a stored run; it never starts a trace (see Path steps).

## Read-only guarantee

No step may change a device. The guarantee is built from four parts, each
enforced in code rather than by convention:

1. **Closed set of step kinds.** The kinds are `show`, `check`, `poll`, `ping`
   and `path`. There is no step kind for configuration, and the runner has no
   configuration-mode session.
2. **Allow lists.** A `show` step's command must pass the driver's allow list
   (`ShowCommands.allows`) when the runbook is saved and again before each
   device is sent anything, as the command runner already does. A `check` step
   uses only the command, neighbor, gateway and route reads that
   `running_checks` already defines. Those read live over SSH and nothing else.
3. **Save-time rejection.** A runbook that names a command no platform in its
   scope allows is refused at save (400), with the command named. It is never
   stored and sent later.
4. **Test.** One test loads every built-in runbook and asserts every command
   passes `allows()` on each device type it applies to, and that a saved
   runbook with a non-allowed command is refused.

Decision: the runner never reuses the job or template executors, which can
push configuration. Reason: a diagnosis must not be able to reach a path that
changes a device even by mistake.

## Tables

All in `routes/database.py` `SCHEMA`, using `CREATE TABLE IF NOT EXISTS`. They
are new tables, so no column is added to an existing table and no migration is
needed for them. The one new index (`diagnosis_runs (host_id, status)`) also
goes in `SCHEMA`, as it uses no new column. If a later change adds a column to
an existing table, it goes in a migration: the next free number is `0243`
(the latest is `0242_topology_monitoring_rules_dormant.py`).

| Table | Columns (main ones) | Why |
|---|---|---|
| `diagnosis_runbooks` | `id`, `name`, `description`, `device_types_json`, `built_in` (0/1), `version` (int, +1 on each saved change), `created_by`, `created_at`, `updated_at` | A runbook is named and scoped to device types. `version` lets an old run say which definition it followed. |
| `diagnosis_runbook_steps` | `runbook_id` (cascade), `position` (1..15), `kind`, `label`, `params_json`, `on_pass`, `on_fail`, `on_not_read`; unique `(runbook_id, position)` | Each outcome is stored as a small target: `next`, `step:N` or `finish:CODE` (see below). |
| `diagnosis_runs` | `id`, `runbook_id` (set null), `runbook_version`, `host_id` (set null), `alert_id` (cascade, nullable), `path_test_id` (set null, nullable), `started_by`, `status` (`running`, `finished`, `cancelled`, `interrupted`), `finding_code`, `finding_text`, `created_at`, `updated_at`, `finished_at` | One row per run. `alert_id` ties a run to an alert the way `command_runs.alert_id` does. `path_test_id` is set when the runbook has a path step. |
| `diagnosis_run_steps` | `run_id` (cascade), `position`, `kind`, `label`, `result` (`pass`, `fail`, `not_read`, `skipped`), `summary` (plain sentence), `command_run_id` (set null), `path_run_id` (set null), `started_at`, `finished_at` | Snapshot of each step as it ran. Copying the steps at start means a later edit does not change a run in progress. |

## Secret masking

**Where output is stored.** A `show` step's output goes through the command
runner, which stores it as read in `command_run_outputs`. `_tidy_output`
(`netcontrol/routes/command_runs.py:168`) only normalises line ends and cuts the
length; it does not mask. Secrets are masked on read: the command-run read
routes call `mask_config_rows` (`netcontrol/routes/config_visibility.py:230`) for
each reader, at `command_runs.py:399` and `:462`. A reader who may see the
device's secrets gets them; anyone else gets masked rows. The diagnosis runner
adds no new store of raw output.

**What the diagnosis keeps.** Its own rows (`diagnosis_run_steps.summary`,
`diagnosis_runs.finding_text`) never hold a captured line. They are built only
from:
- numbers the parser produced (a count of neighbors, of matching lines, a
  poll value);
- state words from a fixed vocabulary per check (up, down, active, standby);
- the operator's own pattern, which is the text the step counted (typed by the
  operator, not taken from output).

A `check` step's pattern is matched against the output in memory, and only the
count goes into the summary. A parsed value that is free text (for example a
description) is never copied into a summary. Reason: the summary is shown to
anyone who can read the run, and the run has no per-reader masking of its own.

**The `{{secret.*}}` rule.** `redact_secrets_in_text`
(`routes/secret_resolver.py:308`) only replaces `{{secret.*}}` template tokens
with `********`. It does not mask a password, key or community string in
output, so it is not the mask for output and the runner does not call it for
that. The save-time refusal of `{{secret.*}}` text in a runbook stays, because
a runbook is a stored definition and must not carry a secret reference.

**Test.** `tests/test_diagnosis_runner.py` plants a password line and a
community string in a fake device's output, runs a `check` and a `show` step,
and asserts: the run's steps, summaries and finding contain neither string; and
a reader without the device-secrets right gets the masked rows from the command
run read route. No test exists yet; the build adds it.

## Path steps

**Input.** A run takes an optional `path_test_id` in its body. A runbook with a
`path` step refuses a run without one (400, "Choose the path test to check").
The id is stored on the run (`diagnosis_runs.path_test_id`). A saved path test
already carries its source (the trace source), target, protocol and port, so
the run needs no addresses of its own. Reason: the path test is the object the
operator already watches; a second address form would duplicate it.

**Run or read.** A path step reads the newest stored run of the test
(`path_test_runs`). It never starts a trace. Reason: `run_path_test` stores the
run and evaluates the test's alerts, so a diagnosis that starts a trace would
raise or clear alerts as a side effect, which a read-only diagnosis must not do.

**Freshness.** The newest stored run must be at most 15 minutes old. An older
run, or none, is `not_read` with the sentence "Run the path test first, then
start this diagnosis again". Reason: a trace from an hour ago can describe a
path that has since changed; 15 minutes is long enough for a test that runs on
its own schedule and short enough that a fail is about now. The limit is a
fixed value, not a setting, until a real case needs a change.

**Result.** `pass` when the stored run reached the target; `fail` when it did
not; `not_read` for an errored run or a stale one.

**Hop scoping.** A path step's evidence is the stored run's hops, scoped the way
`_scope_hops` (`netcontrol/routes/path_tests.py:133`) scopes them: a hop's
inventory name is removed where the caller cannot read that host, and its
address stays, since that is what the trace saw. The step's summary names no
hop device the caller cannot read. Reason: the alert-page bug (evidence named a
device the caller could not see) must not repeat here. The build makes
`_scope_hops` a shared function (public name, same behaviour) and imports it
from the diagnosis runner, rather than copying it.

**Ping in a path runbook.** A hop that did not reply is stored with no address,
so the run that found it silent gives nothing to ping. The "Path broken"
runbook's second step takes the number of the first silent hop from the newest
stored run, and pings the address the newest run of the last 7 days that has one
at that hop number saw there, not one typed by the operator. The step is
`not_read`, and nothing is pinged, when no stored run of those 7 days has an
address at that hop number, or when every hop of the newest run replied (a
target can be unreached without a silent hop). The step's summary gives the
hop's number, not its address. A ping step may name only an address the device
or a stored run already has. Reason: otherwise a runbook is a ping relay for any
address.

## Step results: pass, fail and not read

Every step ends in exactly one of three results, and only these:

- **pass**: the evidence was read and met the step's expectation.
- **fail**: the evidence was read and did not meet it.
- **not read**: the evidence could not be read. Examples: the SSH sign-in was
  refused, the device did not answer, the command is not allowed on this
  platform, the parser found nothing, the newest poll is older than twice the
  device's poll interval, the stored path run is stale or errored, the ping or
  path tool is missing on the server, or the command-run slot is full.

Decision: "not read" is a third result, and it never counts as pass or fail.
Reason: `running_checks` already makes the same choice (`UNREAD`); treating an
unreadable device as "fine" or "broken" sends the operator to the wrong place.

A `skipped` step (never reached because the run jumped past it) is recorded,
so the run's history shows which steps were not part of the path.

Decision on a step with several commands: the step's result is the worst of
its commands (any `fail` makes it `fail`; otherwise any `not_read` makes it
`not_read`; otherwise `pass`). Reason: a step that could not read half its
evidence must not show as a clean pass.

## Go to step

Each step has three targets, one per result: `on_pass`, `on_fail`,
`on_not_read`. A target is one of:

- `next`: the following position (the default).
- `step:N`: a later position `N` in the same runbook.
- `finish:CODE`: end the run now with finding `CODE`.

Decisions:

- **Forward only.** `step:N` must be greater than the current position, checked
  at save. Reason: a loop could keep a run going, and a diagnosis has no need
  to repeat a step (repeating a read gives the same answer, and the operator can
  start a new run).
- **A finding is required at the end.** If the last step's target is `next`,
  the run ends with the runbook's default finding `inconclusive`. Each runbook
  may define its own default finding code and text.
- **Finding codes** are short lowercase words (for example `interface_down`,
  `neighbor_lost`, `device_unreachable`, `inconclusive`). Each runbook lists its
  codes with a user-facing sentence each. Built-in runbooks ship their own list.
- **A finding is a sentence, not the evidence.** `finding_text` is written from
  the code and the step's summary (see Secret masking). It never contains raw
  output.

## Limits

| Limit | Value | Reason |
|---|---|---|
| Steps per runbook | 15 | Long enough for a real diagnosis; short enough for an operator to read the whole path. |
| Commands per `show` step | 5 | Keeps one step a short read, and four steps of five commands stay inside the run's cap of 20. The output cap (`MAX_OUTPUT_CHARS`) applies to each host's output as a whole, not per command, so this limit is about how long a step takes, not about truncation. |
| Commands per run | 20 (`MAX_COMMANDS` in `command_runs.py`) | Reuses the command runner's cap. |
| Devices per run | 1 | A diagnosis is about one device or one path. Fleet work stays in the command runner. |
| Active command runs (all users) | `MAX_ACTIVE_RUNS` (5), `require_run_slot` | The same slot the command runner uses, so the two cannot starve each other. See "Run slot" below. |
| Runs per device at once | 1 per runbook; a second start joins the first (see Concurrency) | Two people looking at one alert should see one diagnosis, not two sets of commands sent to the same device. |
| Ping | 3 packets, 2 s timeout (the `ping_host` defaults) | The same probe the ICMP check uses, so a reply means the same thing here as there. |
| Per-command time | the command runner's SSH timeout | No new timeout to tune. |
| Poll freshness | the newest poll must be younger than 2 × the device's poll interval, else `not_read` | Stops a stale value from passing or failing a step. Twice the interval allows one missed poll. |
| Path run freshness | 15 minutes | See Path steps. |
| Run length | a run is cut off at 10 minutes; the cut-off run is `interrupted` | Bounds a device that answers slowly. Ten minutes is a chosen ceiling, not measured; the build should confirm it against real SSH timings and change it if needed. |

**Run slot.** `require_run_slot` counts `command_runs` rows in progress
(`db.count_active_command_runs`). A diagnosis run does not take the slot when it
starts, because a run of poll, ping or path steps sends nothing to a device. The
slot is checked before each `show` step, when that step creates its command run.
If it is full, that step is `not_read` with the sentence "Too many command runs
are in progress; this step was not run", and the run goes on to its `on_not_read`
target. Reason: a 429 that stops a run midway would leave the operator with no
finding; `not_read` says what happened and lets the rest of the path finish.

## Permissions

- **Starting a run**: feature `jobs`, with `jobs.write`, the same as the command
  runner. Gated where the router is mounted. A run with a `path` step also needs
  the read right on the path test (the same rule as `GET /api/monitoring/path-tests`).
- **Reading a run**: the caller must be able to read the device (object scope,
  `require_object_host`). A run for a device the caller cannot read is an
  unknown run (404). Reason: the per-device evidence names the device; the
  alert-page bug (a limited user reading another device's name and serial
  through unscoped evidence) must not be repeated, so the run is scoped before
  any of its data, including the device name, is read.
- **Built-in runbooks** are readable by everyone who can read a device and
  cannot be edited or deleted.
- **Custom runbooks**: created and edited by `jobs.write`; deleted by the owner
  or an admin (`shared.require_owner_or_admin`). Reason: a runbook is shared
  across the team, so an edit by one person should not be undone silently by
  another without an admin's say.
- **Cancel**: the user who started the run, or an admin, may cancel it.

## Output retention

- **The diagnosis run is the unit of retention.** Each `diagnosis_runs` row is
  deleted when its own `created_at` is older than the job history retention
  days, by a new `delete_expired_diagnosis_runs(retention_days)` in
  `routes/db/diagnosis.py`. Its steps go with it (cascade).
- **Who calls it.** `_cleanup_expired_jobs` in `netcontrol/app.py` (line 1357
  area), beside `db.delete_expired_command_runs`. Reason: one retention pass, one
  log line, one setting.
- **Command runs and the link.** A `show` step's command run follows the existing
  rule in `delete_expired_command_runs` (job history retention, alert-tied runs
  kept with their alert). For a run with no alert both are cut at the same
  retention. `command_run_id` is set null only if the command run is removed
  first, which the same cut prevents in practice; the step then still shows its
  result and summary, and the output link is empty.
- **Poll, ping and path-only runs.** They have no command run, so the diagnosis
  row's own `created_at` is the only rule that applies to them, and it is the
  same as for the others.
- **Alert-tied runs.** `delete_expired_diagnosis_runs` deletes a run with an
  `alert_id` by age, like any other run, and removing the alert removes it
  sooner (cascade). The command runs of its `show` steps are kept with the
  alert, so that output outlasts the diagnosis run.
- **Stale steps.** A run whose steps have expired is removed whole, so the job
  history never shows an empty step.

## Concurrency and restarts

- **Restart partway.** A run's steps are saved as each one finishes. On start,
  a run still `running` whose server is gone (it no longer holds its lock), or
  whose `updated_at` is older than the command runner's stale window, is set to `interrupted`, with finding `interrupted` and the
  steps already finished kept. Reason: a run is never resumed silently; a
  person starts a new one, which reads the device again.
- **Changing a runbook while a run is in progress.** The run copies its steps
  at start and records `runbook_version`. An edit creates version `n+1`; the
  running run is unaffected. Reason: the operator must see the path they
  started, not one that changed under them.
- **A second start on the same device and runbook.** It returns the existing
  running run (202 with that run's id), so two people looking at one alert see
  one diagnosis. Reason: the two would otherwise send the same commands twice.
- **A cancel while another user watches.** A cancel stops the run before its
  next step; a command already sent finishes. The run becomes `cancelled`
  with finding `cancelled`. The watcher sees the cancelled state on the next
  read. A user who cannot read the device gets 404 for both the cancel and the
  watch.
- **A run nobody finishes.** A run that is never polled to completion still
  finishes by the 10-minute cut-off, so no run sits in `running` forever.

## Several checkouts and shared state

Diagnosis runs use the same database as the rest of the app and no new port,
service, background thread or lock file. The one background piece is the
restart sweep, run once at start, which only touches its own rows. Before the
build, check how the command runner serialises sessions to one device
(`routes/db/session_locks.py`) and reuse that, so a diagnosis does not open a
second session to a device a command run already holds.

Tests use a per-run database name (see the project's test notes on parallel
pytest runs), so two checkouts never share one.

## Missing programs and old data

- **Ping tool or SSH library missing**: the step is `not_read` with the message
  "The check could not run on this server", and the run goes on. It does not
  fail the run or the server.
- **Old polls and old path runs**: handled by the freshness limits above.
- **Old runbook versions**: a run keeps its own copy of its steps, so an old
  run still reads correctly after the runbook changes or is deleted
  (`runbook_id` is set null).
- **Unknown device type**: no built-in runbook applies, and the alert page
  shows none.

## API

All routes under `/api/diagnosis`, in `netcontrol/routes/diagnosis.py`, mounted
in `netcontrol/app.py` with the feature gate.

| Method and path | Who | Does |
|---|---|---|
| `GET /api/diagnosis/runbooks?device_type=` | any reader | Lists runbooks that apply to a device type. |
| `GET /api/diagnosis/runbooks/{id}` | any reader | One runbook with its steps. |
| `POST /api/diagnosis/runbooks` | `jobs.write` | Creates a custom runbook; refuses a command not on an allow list and a `{{secret.*}}` reference. |
| `PUT /api/diagnosis/runbooks/{id}` | `jobs.write` | Saves a new version. Built-in runbooks answer 403. |
| `DELETE /api/diagnosis/runbooks/{id}` | owner or admin | Deletes a custom runbook. Its runs keep their copy. |
| `POST /api/diagnosis/runs` | `jobs.write` + write on the device | Body: `runbook_id`, `host_id`, optional `alert_id`, and `path_test_id` (required when the runbook has a path step, refused otherwise). Returns 202 with the run, or the existing running run. |
| `GET /api/diagnosis/runs?host_id=&alert_id=` | device reader | Lists runs, newest first, scoped to devices the caller can read. |
| `GET /api/diagnosis/runs/{id}` | device reader | The run with its steps, results and summaries. 404 when the caller cannot read the device. |
| `POST /api/diagnosis/runs/{id}/cancel` | starter or admin | Cancels a running run before its next step. |

Each route that takes an object id checks it through `netcontrol/object_scope.py`
(`require_object_host`, `filter_rows`) before any data is read. An out-of-scope
id answers 404 with the same body as an unknown id.

Errors never carry `str(exc)`; the message is a fixed sentence.

## Built-in runbooks (first set)

Four runbooks ship with the app, each with its own finding codes:

- **Interface down**: interface state and error counters, the logging buffer for
  that interface, optics when the interface is down.
- **Neighbor lost** (routing): the protocol's neighbor count `check`, its
  interface, the route for the neighbor's address.
- **Device unreachable**: ping, then the device's last poll age, then SSH
  sign-in (a `show` of the system version).
- **Path broken**: a path step on the chosen path test (reached or not), then,
  when it did not reach, a ping of the first silent hop, at the address an
  earlier stored run saw there (see "Ping in a path runbook"). With no such
  address, or no silent hop, nothing is pinged and the run's finding says the
  hop could not be read: check the hops of the stored run.

Each step's commands come from the existing topic catalog
(`ENTRY_TOPICS` in `netcontrol/alert_commands.py`), not from a new list.

## Files to change

Backend, new:

- `netcontrol/diagnosis_runbooks.py`: pure model. Step kinds, validation
  (allow list, forward-only targets, limits, path input), the result rule (worst
  of the commands) and target resolution. No I/O.
- `netcontrol/diagnosis_builtin.py`: the four built-in runbooks.
- `netcontrol/diagnosis_runner.py`: runs the steps, one at a time, through the
  command runner's sign-in and `skip_reason`, the running-check `measure`, the
  poll read, `ping_host`, the stored path-run read, and the run-slot check before
  each show step.
- `netcontrol/routes/diagnosis.py`: the API above.
- `routes/db/diagnosis.py`: queries for the four tables, the restart sweep, and
  `delete_expired_diagnosis_runs`.
- `routes/migrations/0243_...py`: only if a column is added to an existing table
  (none is planned here).

Backend, changed:

- `routes/database.py`: `SCHEMA` gets the four tables and one index.
- `routes/db/__init__.py`: exports the new query functions (the same list
  `command_runs` uses).
- `netcontrol/app.py`: mounts the router with the `jobs` feature gate, starts
  the restart sweep at start-up, and calls `delete_expired_diagnosis_runs` from
  `_cleanup_expired_jobs` (line 1357 area).
- `netcontrol/routes/command_runs.py`: the shared pieces (`skip_reason`,
  `require_run_slot`, output storage) are called from the new runner; no
  behaviour change.
- `netcontrol/routes/path_tests.py`: `_scope_hops` becomes a shared public
  function (`scope_hops`), same behaviour, imported by the diagnosis runner.
- `netcontrol/routes/alert_commands.py`: a link from an alert to its diagnosis
  runs (`alert_id`), no change to alert commands.

Frontend (named now, built later):

- `netcontrol/static/frontend/src/api/diagnosis.ts`: the API hooks.
- The alert detail page gets a "Run diagnosis" action that lists the runbooks
  for the alert's device type, asks for the path test where the runbook needs
  one, and shows the run's steps. It is a change to an existing page, so the
  change follows the existing-UI rules.

Tests, new:

- `tests/test_diagnosis_runbooks.py`: validation, the allow-list refusal, the
  forward-only rule, the result rule (worst of commands), target resolution,
  the path-test input rule, and the built-in runbooks' commands against `allows()`.
- `tests/test_diagnosis_runner.py`: pass, fail and not read on a fake device;
  the joined start; cancel before the next step; the restart sweep; a runbook
  edited during a run; the stale and errored path run; the full run slot; the
  planted secret (see Secret masking).
- `tests/test_diagnosis_routes.py`: a second user without device access gets 404
  on the run and on cancel, and the run is unchanged; a limited user does not see
  an out-of-scope hop's name; retention removes an expired run and its steps.

Docs, changed later with the build: `docs/diagnosis-runbooks.md` (user guide,
via the user-docs rules) and `agent-index/known-issues.md` if anything is left.

## Decisions taken without the owner

- The runner is a new module rather than an extension of the command runner,
  so the command runner's behaviour does not change.
- A second start joins the running run instead of refusing it.
- A cancelled or interrupted run is not resumed.
- Built-in runbooks are read-only.
- A path step reads a stored run of at most 15 minutes and never starts a trace.
- A diagnosis run does not take a command-run slot; each show step does, and is
  `not_read` when the slot is full.
- Step limits (15 steps, 5 commands per step, 10-minute cut-off) are chosen to
  match the command runner's caps rather than set from data.

## As built: runs

- **Evidence is linked, not copied.** A step names its command run
  (`command_run_id`, `command_run_host_id`) or path run (`path_run_id`). Their
  existing read routes mask the output and scope the hops for each reader, so
  `_scope_hops` stayed private to the path tests.
- **A `show` step passes or is not read**, never fails: it states no expectation.
- **Restarts.** A normal stop of Plexus ends its runs as `interrupted` at
  once. Each server holds a lock on a database connection of its own
  (`ServerSign`), and a run stores its name (`diagnosis_runs.server`). After a
  crash the next start-up closes the runs whose server holds no lock; without a
  start-up, a run is closed when runs are next read or started once it is stale
  (10 minutes without a heartbeat). A run another server still works on is left
  alone.
- **Joining** a run that checks another path test is refused (409).
- **Sessions to one device are not serialised**: the command runner does not
  do it either (`routes/db/session_locks.py` is a lock across servers for
  upgrades), so there was nothing to reuse.
- `credential_id` (optional) chooses the sign-in, as in the command runner.
- The runs' columns also hold the runbook's name, the device's name and each
  step's settings, so an old run reads the same after a deletion.

## As built: started by an alert

- A runbook's `on_alerts` names alerts as a running check does (metric, alert
  type or alert rule name). `diagnosis_on_alert_raise` (off) turns the starting
  on, so that naming an alert alone never makes Plexus sign in by itself.
- Sign-in, confirmed address and burst limits are those of an alert's show
  commands; the count is the runbooks' own. There is no least severity: the
  runbook names its alerts.
- A run that is not made is stored with status `skipped` and its reason as the
  finding.
