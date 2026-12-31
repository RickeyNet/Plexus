# Workflows: saved jobs run as steps, with branches, joins and approvals

Status: partly built. The checks of a graph and `evaluate`, the tables, the
workflow API (create, read, edit, copy, delete, validate), the engine
(`netcontrol/workflow_engine.py`: start, `advance_run`, the loop, the queue
check, cancel, the hold choices, the time limit, `jobs.end_reason`), the
run routes, the approval steps (approve, deny, the list of waiting steps
`GET /api/workflow-runs/approvals`) and the notice that an approval step
waits (`netcontrol/workflow_notices.py`) exist. Not built: the rest of step 1
(the runner token and heartbeat, a cancel that reaches the other server, the
running-job count in the database), the Approvals tab entries of step 6,
and the notice of a held run and of a run that succeeds. A run's end as
`failed` or `cancelled` is told (`run_notice_pass`). Added after this design:
a schedule and a chat preset can start a workflow, and the start dialog
exists (user guide: `docs/workflows.md`; migration `0281`). The tables are in migrations `0270` and `0271`; `0272` adds
`workflow_run_steps.notified_at`. This extends
[saved jobs](2026-12-29-saved-jobs-design.md) and
[job schedules](2026-12-29-job-schedules-design.md). The decisions below were
made by the assistant from the saved job, schedule and job queue code as it is
now. They have not been reviewed by the owner.

## Why

A change is rarely one job. It is a check, the change, a check again, and a
way back when the second check fails. Today the operator launches each saved
job by hand and decides what comes next. **Depends On** orders jobs at launch
but only knows "start after that job succeeded": it has no failure branch, no
approval and no memory after the launch.

A workflow keeps that sequence under a name. Each step runs one saved job, or
asks a person to approve. Lines between steps say what follows a success, a
failure or either.

## Names

| On screen | In the code |
|---|---|
| Workflow | `workflows`, `/api/workflows`, `netcontrol/routes/workflows.py`, frontend `api/workflows.ts` |
| Run (of a workflow) | `workflow_runs`, `/api/workflow-runs` |
| Step | a row of `workflow_run_steps`; `key` in the graph |
| Link | an entry of `links` in the graph |

"Workflow" is free as a feature name: the code uses the word only in comments
about approvals. Add the names to "UI names and code names" in
`agent-index/conventions.md` with the first step.

## What a workflow holds

| Field | Stored as | Notes |
|---|---|---|
| Name, description | `name`, `description` | The saved job rules: 1 to 80 characters (`JOB_NAME_RE`), unique per owner without regard to case; at most 500 characters. |
| Owner and sharing | `owner_id`, `owner_name`, `visibility`, `workflow_access_groups` | As for a saved job: `private`, `groups` or `everyone`. |
| Steps and links | `graph_json` | See below. |
| Inputs asked at start | `inputs_schema_json` | A task input schema (`job_inputs.normalize_schema`), without secret fields. |
| One run at a time | `exclusive` (default 1) | See [Limits](#limits). |
| Time limit of a run | `max_run_minutes` | 5 to 10080, default 1440. |
| Who hears of a run | `notify_channel_ids` | As on a schedule. |
| Edit counter | `version` | Goes up by one on every saved change. |

### Steps

`graph_json` is `{"format": 1, "steps": [...], "links": [...]}`.

A step has a `key` (the rule of a task input name, `FIELD_NAME_RE`, unique in
the workflow), a `name` for people, a `kind` and `needs` (`any` or `all`,
see [Which step runs next](#which-step-runs-next)).

| Kind | Extra fields | What it does |
|---|---|---|
| `job` | `saved_job_id`, `inputs` (see [Values](#values-passed-between-steps)), `partial_ok` (default false) | Launches the saved job as the person who started the run and waits for the job to end. |
| `approval` | `timeout_minutes` (1 to 10080, default 1440), `access_group_ids` (may be empty), `note` (at most 500 characters) | Waits for a person to approve or deny. |

There is no separate kind for "run in parallel" or "wait for several". Both
come from the links: a step with two outgoing links that both fire starts two
steps, and a step with several incoming links waits for all of their sources.

A job step runs its saved job in the mode stored on the saved job (dry run or
commit), on the saved job's targets, with its instruction set and priority.
A workflow changes none of those; it can only supply task inputs.

### Links

A link is `{"from": key, "to": key, "on": "success" | "failure" | "always"}`.
At most one link joins the same two steps.

### What is checked when a workflow is saved

- The graph has no cycle and at least one step without an incoming link.
  There are no loops and no retries in a graph.
- Every link names two existing steps; the sizes in [Limits](#limits) hold.
- For the person saving: every saved job exists, they may use it, it has no
  problem (`problems` is empty), it has no ad-hoc address, and every required
  task input has a stored value or a binding. A workflow its own author could
  not start is refused, as a saved job is.
- Every binding names a workflow input, or an output of a step that lies
  before this one, and fills an input its saved job lets a launcher change
  (see [Values](#values-passed-between-steps)).
- A warning, not a refusal: two job steps that can run at the same time and
  commit to the same inventory group or to a shared host. The editor shows
  it. Dynamic groups are not compared, because their hosts are not known
  until a run starts.

## Which step runs next

This section is one pure function, `evaluate(graph, step results)`. The
engine, the editor's preview and the tests all call it. Its answer depends
only on how the steps ended, never on which ended first, so two servers and a
restarted server reach the same answer.

A step ends in one of three results that links read:

| Result | When |
|---|---|
| `success` | Its job ended `success`, or `partial` with `partial_ok`; an approval was approved. |
| `failed` | Its job ran and ended `failed`, or `partial` without `partial_ok`; an approval was denied or timed out; a person chose **Continue as failed** on a held step. |
| `skipped` | The rules below decided it does not run. |

A link is **open** while its source step has not ended. When the source ends
it **fires** or **dies**:

| Source ended | `success` link | `failure` link | `always` link |
|---|---|---|---|
| `success` | fires | dies | fires |
| `failed` | dies | fires | fires |
| `skipped` | dies | dies | dies |

`always` means "whatever the result, once it ran". A step that never ran has
no result to follow, so its `always` links die too.

A step is judged at one moment only: **when none of its incoming links is
open**. Then:

| `needs` | It runs when | Otherwise |
|---|---|---|
| `any` (default) | at least one incoming link fired | `skipped` |
| `all` | every incoming link fired | `skipped` |

A step without incoming links runs when the run starts. Several such steps
start together.

Decision: a step never starts on the first link that fires while other
sources still run. Reason: the common join is a rollback fed by the failure of
two parallel changes. Starting it when the first change fails would roll back
devices that the second change is still writing to. Waiting for every source
costs time only. "Start on the first" is not offered.

Every step is judged exactly once and runs at most once in a run. Because the
graph has no cycle, every step ends and so does the run.

## Running

### Starting a run

**Start** on a workflow needs `jobs.write` and the right to use the workflow.
The request sends the `version` the page showed, the inputs, and the
credentials. The server API token cannot start a run (see
[Whose rights each step uses](#whose-rights-each-step-uses)).

Before anything is stored, for the caller as they are now:

1. `version` matches, else `409` with the new content (the saved job rule).
2. The inputs are valid against the workflow's schema.
3. Every job step's saved job passes the launch checks that a schedule runs
   before it accepts a saved job (`job_schedules.review`: the right to use
   it, no problem, the task's run rule and, for commit, its commit rule,
   every target writable, inputs valid with the bindings that can be filled
   from workflow inputs, every secret usable, a runner that exists).
4. A credential for every job step, the first of: the step's own choice in
   the request, the run's choice in the request, the caller's remembered
   credential for that saved job, the **Default Credential** when the caller
   owns it. Each passes `require_credential_access` for the caller. A step
   without one answers `422` and names the step.
5. A workflow with any committing step needs the explicit **Start and
   commit** confirmation. The dialog lists the steps that commit.

Then, in one transaction: the run row and one row per step, all `waiting`.
The run keeps its own copy of everything it will use:

| Kept on the run | Why |
|---|---|
| `graph_json` and the workflow's `version` | An edit of the workflow changes no run that exists. |
| Per job step, the launch spec read from the saved job: task id, mode, instruction set id and its text digest, stored inputs, priority, target columns | An edit or a delete of a saved job changes no run that exists. |
| Per job step, the host ids its targets resolve to now, inside the starter's scope | The rollback runs on the hosts the change ran on, also when a group gains or loses a host in between. |
| Per job step, the credential id | Never a password, and never looked up again by name or default. |

An empty group refuses the start with the existing `400`. Nothing is launched
in the start transaction: the first pass of the engine, called right after the
commit, launches the first steps. A server that stops in between leaves a
run that the next pass on any server picks up.

### The engine

Every server runs `workflow_loop` from the app lifespan: a pass at start and
every 15 seconds, sooner when a job of a run ends or a person decides
something on this server. A pass takes a bounded batch (50) of runs that have
not ended, longest untouched first. Nothing in memory says what a run should
do next; the database does. The pass stops taking work while the server
drains for shutdown (`queue_is_draining`).

For one run, `advance_run`:

1. **Read and prepare, outside any transaction.** Read the run, its
   `state_rev` and its steps. Work out what the transaction below will do.
   For each job step that is about to launch, run `plan_launch` on the step's
   stored spec as the run's starter (an in-process identity,
   `MappedUserRequest`, loaded by user id) with the stored host ids and
   credential, and check the maintenance windows for a committing step. This
   stores nothing and sends nothing to a device, so two servers may both do
   it.
2. **Decide, in one transaction.** Lock the run row with
   `FOR UPDATE SKIP LOCKED`. A locked row means another server or a person's
   action has the run: do nothing. If `state_rev` is not the one read in
   step 1, throw the preparation away and leave the run to the next pass.
   Otherwise:
   - close every step whose job has ended (copy the job's status, counts and
     outputs to the step);
   - end every approval step past its deadline as `failed`;
   - call `evaluate` and mark the steps it skips;
   - for each step it starts: an approval step becomes `awaiting_approval`
     with its deadline; a job step whose preparation passed gets its job row
     through `insert_job_row` on this connection, and the step stores the
     job id; a job step whose preparation was refused becomes `blocked` with
     a fixed reason code and gets no job;
   - when every step has ended, close the run with its outcome;
   - add one to `state_rev`.
3. **After the commit:** announce the new jobs (`announce_job_created`), kick
   the job queue, and queue the notices.

A new job is an ordinary job, launched by the starter, visible in the queue,
in Approvals when its task requires approval, and in the job list. It gets
two new columns, `jobs.workflow_run_id` and `jobs.workflow_step`, so the job
window can say "step *name* of run *n*". `depends_on` stays empty: the engine
creates a job only when it may run. Retry and Run Live on such a job make an
ordinary job outside the run, as they do today.

Each pass also kicks the queue while a job of a run is queued. That covers a
kick lost with a server and a job approved on the other server, as the
schedule pass does (`has_queued_scheduled_job`; make it one query for both).

### From a job's end to a step's result

| The job ended | The step | Links |
|---|---|---|
| no job: the launch check refused the step | `blocked` | none; the run is **held** |
| `success` | `success` | fire as above |
| `partial` | `failed`, or `success` with `partial_ok`; the step shows the host counts either way | fire as above |
| `failed`, and it ran | `failed` | fire as above |
| `failed` before it started (a check at the queue refused it) | `blocked` | none; the run is **held** |
| `failed` by a server restart or a lost runner | `interrupted` | none; the run is **held** |
| `cancelled` or `denied` | `cancelled` | none; the whole run is cancelled, with that person named |
| the job row is gone while the step still waits for it | `interrupted` | none; the run is **held** |

The job row cannot tell these apart today: the queue's refusal before a start
(`_fail_queued_job`) and the restart reaper (`reap_orphaned_running_jobs`)
both store plain `failed`. A new column `jobs.end_reason` holds `''`,
`not_started` or `interrupted`. `_fail_queued_job` writes `not_started` when
the job was still `queued`. The reaper, and the path that fails a job the
queue had already marked running (`_prepare_and_start`), write `interrupted`.

Decision: a `failure` link means "this step ran and reported a failure". A
step that could not start, or whose end nobody saw, fires nothing. Reason: the
step behind a failure link is usually a live change (the rollback). Plexus
does not re-run an interrupted change on its own
(`reap_orphaned_running_jobs`), and a rollback started because a credential
was deleted or a server restarted would be a live change nobody asked for,
perhaps while the first one still writes. A denied or cancelled job is a
person saying stop, so the run stops.

### A held run

A run with a `blocked` or `interrupted` step is `held`. Jobs that already
run go on to their end and their steps are closed; no new step starts. The
starter or an admin chooses, per held step:

| Choice | For | What happens |
|---|---|---|
| **Try again** | `blocked` | The step goes back to `waiting` with its attempt number raised; the next pass checks and launches it again from the run's stored spec. The earlier job stays in the job list. Useful when the cause has gone (a window ended, a credential was restored); changed instruction text blocks it again. |
| **Continue as failed** | both | The step ends `failed`; its `failure` and `always` links fire. |
| **Continue as succeeded** | `interrupted` | The step ends `success`. For a job that finished its work before the server stopped; the person is asked to confirm that they checked the devices. Not offered for `blocked`: that job did nothing. |
| **Cancel run** | both | See [Cancelling](#cancelling). |

Each choice is a conditional update under the run's lock, is audited with the
person's name, and adds one to `state_rev`. A hold nobody answers ends with
the run's time limit.

### How a run ends

| Outcome | When |
|---|---|
| `success` | Every step ended `success` or `skipped`. |
| `failed` | At least one step ended `failed`, or the time limit passed. A run whose post-check failed and whose rollback succeeded is `failed`: the change is not in place. The run list shows the failed steps and what ran after them. |
| `cancelled` | A person cancelled the run, or cancelled or denied one of its jobs. |

### Partial results

Two things are partial, and both are shown, never hidden:

- **A job that reached only some hosts** (`partial`). It counts as a failure
  unless the step says `partial_ok`. Either way the step shows `hosts_ok`,
  `hosts_failed` and `hosts_skipped`, and later steps can read them.
- **A run that stopped part way** (cancelled, timed out, held and then
  cancelled). Every step that ended keeps its result, its job and its
  output. Steps that never started say so. Nothing is undone for the
  operator: the run page lists what ran and offers the saved jobs of the
  steps that did not, so a rollback is one launch away.

Not in the first release: running a later step only on the hosts where an
earlier step failed. Jobs store host counts and log lines, not a result per
host (`HostOutcomes` reads them from events), so there is nothing reliable to
select by.

### Cancelling

The starter or an admin may cancel a run that has not ended. In one
transaction under the run's lock: the run becomes `cancelling`, every
`waiting` step and every approval step that awaits a decision becomes
`cancelled`, and `state_rev` goes up. After the commit each job of the run
that awaits approval, is queued or runs is cancelled through the existing
`_cancel_job`. The run becomes `cancelled` when all of its jobs have ended.

- No link fires after a cancel. `always` is not "on cancel": a rollback does
  not start because someone pressed Cancel during the change.
- A job that is cancelled while it runs may have changed some devices. The
  run page says which step was running and shows its host counts.
- The queue asks before it starts a job of a run (see below) and refuses one
  whose run is `cancelling` or has ended. So a job that was created just
  before the cancel cannot start after it.
- A cancel and an approval that arrive together are both conditional updates
  under the run's lock. One wins; the other answers `409` and the page shows
  the run as it is.

### The time limit

Each run has a deadline: its start plus `max_run_minutes`, by the database
clock. When it passes, the pass stops starting steps, cancels the steps and
jobs that have not started and lets a job that already runs finish. The run
is `cancelling` with the reason `time_limit` until that job has ended, then
`failed`. No link fires after the deadline. This bounds an approval
nobody answers, a job nobody approves, a queue that never frees up and a
hold nobody resolves.

## A server restart in the middle

| The server stopped | What is in the database | What happens at the next pass, on any server |
|---|---|---|
| During the start request, before its commit | Nothing | The caller got an error and no run exists. |
| After the run was stored, before its first steps were launched | A run with every step `waiting` | The pass launches the first steps. |
| While a pass prepared a launch, or before its commit | The run as it was | The pass prepares again. No job was created, so none is created twice. |
| After the commit, before the queue was kicked | A queued job linked to its step | The pass kicks the queue. |
| While a step's job waited for approval or in the queue | The same | The job waits on; its approval and its place in the queue are kept. |
| While a step's job ran | A job still `running` | Start-up fails it with `end_reason` `interrupted`. The step becomes `interrupted` and the run is held. Neither the next step nor a rollback starts until a person chooses. |
| While an approval step waited | `awaiting_approval` and its deadline | It waits on. A deadline that passed while the server was down ends it as `failed` at the first pass. |
| During a cancel | The run `cancelling` | The pass cancels the jobs that are left and closes the run. |
| After a job ended, before its step was closed | A finished job, a step that still waits for it | The pass closes the step and goes on. |

The run's deadline and every approval deadline are stored instants, so a
restart moves none of them. Time the server was down counts.

## Two servers

- **One decision.** Every server runs the pass. The run's row lock, the
  `state_rev` check and the step's own state make each change of a run
  happen once. A step's job id is stored in the transaction that creates the
  job, so a step cannot have two.
- **One runner.** Whichever server's queue wins `start_job`'s conditional
  update from `queued` to `running` runs the job; the other sees it running.
- **One run at a time**, for an `exclusive` workflow, is a partial unique
  index in the database, not a check in a process.
- **Clocks.** Deadlines are compared with the database clock
  (`database_utc_now`).
- **A person on each server.** Approve, deny, cancel and the hold choices are
  conditional updates under the run's lock. The loser gets `409`.
- **Servers on different versions** during an upgrade. `graph_json` carries
  `format`. A server leaves a run whose format it does not know untouched
  and shows "started by a newer Plexus"; it does not fail it.

Three gaps of the queue matter here. They are listed in
`agent-index/known-issues.md` under job schedules, and step 1 below closes
them before the engine is built:

1. Start-up fails **every** running job, also one that runs on the other
   server. A run would be held although its job is alive, and that job's
   real end would arrive later. With a runner token and a heartbeat on the
   job (the schedule design, "One decision across two servers", point 4), a
   server fails only jobs whose runner is itself or has not renewed for 90
   seconds.
2. A cancel stops the runner only on the server that received it
   (`_running_job_tasks` is per process). On the other server the job row
   says `cancelled` while the runner goes on. The heartbeat renewal reads
   the job's status and stops its own runner when the job was cancelled. A
   run stays `cancelling`, and holds its `exclusive` place, until the runner
   has given up its token.
3. The count of running jobs is checked per process, so two servers can
   together run more than `APP_MAX_CONCURRENT_JOBS`. Workflows add no new
   harm here, but parallel steps make it more likely; the count and the
   start move into one database transaction.

Until step 1 is built, a held run is still safe on two servers: a hold starts
nothing. The risk is a person choosing **Continue as failed** while the job
still runs elsewhere, which is why the hold text asks them to check.

## Values passed between steps

Values come from two places and go to one.

**From the run's inputs.** The workflow declares fields with the task input
schema; the start request fills them; `validate_inputs` checks them. No
secret type: a secret stays a reference on the saved job that uses it.

**From an earlier step's outputs.**

| Output | Of | Type |
|---|---|---|
| `status` | every step | the job's status, or `approved`, `denied`, `timed_out` |
| `job_id` | a job step | integer |
| `hosts_ok`, `hosts_failed`, `hosts_skipped` | a job step | integer |
| a name the task declares | a job step on a Python task | string, integer or boolean |
| `devices_ok`, `devices_failed` | a job step whose job named its devices | list of host ids; not a value (see below) |

A Python task declares its outputs next to its inputs (name, type, label) and
emits one with a new `BasePlaybook` helper, as it emits a log line. The job
collects them in a new column `jobs.outputs_json` when it ends. An output is a
value for the whole job, not per host; a name emitted twice keeps the last
value and writes a warning line. A value passes the output scrubber
(`_JobOutputScrubber`) like every line, and a name that is not declared is
dropped. Ansible tasks have only the built-in outputs in the first release.

Built: `outputs_schema` and `BasePlaybook.output` (`routes/runner.py`),
`jobs.outputs_json` written with the job's final status (`db.finish_job`),
copied to the step when it closes. The log names an output that was set and
never holds its value. A value that the job's scrubber would mask (it holds
a secret variable's value or the credential's password, in any form the
scrubber knows) is **left out whole** and a warning line says so: a masked
value would still travel to the next job. A binding cannot fill a `secret`
input (`binding_secret` at save), and a value that is a secret reference is
refused by `validate_inputs` like any typed input, which blocks the step.

**Device lists.** A job stores the ids of the hosts it finished on and
failed on (`devices_ok`, `devices_failed`), read from the same events as the
counts; a host that reported nothing is in neither, and a job that did not
name its devices stores no list. A job step may carry
`"devices": {"step": key, "list": "ok" | "failed"}` naming a job step before
it. It then runs on those of **its own stored hosts** that are in the list:
the list narrows, it never adds a host, and every launch check still runs on
the narrowed set. With no host left the step is `skipped` (reason
`no_devices`); a source step that was skipped counts as an empty list. When
the source's job stored no list the step is `blocked` (`devices_unknown`)
and never runs on all hosts instead. A list is not a value: it cannot be
bound to a task input.

**To a task input of a job step.** A step's `inputs` maps a task input name
to `{"from": "input", "name": ...}` or `{"from": "step", "step": key,
"output": name}`. There is no expression, no text with placeholders and no
arithmetic: one value goes into one input, unchanged.

Rules:

- A step may bind only an input that its saved job marks as changeable at
  launch (`prompt_json.inputs`). The saved job's locks hold inside a
  workflow as they do in the launch dialog; a binding to a locked input is
  refused when the workflow is saved and again when the run starts.
- A binding to a step names a step that lies before this one on some path.
  When that step was skipped in this run, the value is missing: the saved
  job's stored value is used, and a required input without one blocks the
  step (`blocked`, reason `input_missing`).
- The value is coerced against the task's input schema as it is at launch
  (`plan_launch`), so a type, pattern or range that does not fit blocks the
  step with the field named. A host or group input must be in the starter's
  scope, as in any launch.
- Values are data. They never choose the task, the targets, the credential,
  the mode or the next step. Branching reads a step's result, not a value.
  A device list is the one thing that reaches the targets, and only to
  leave some of the step's own out.
- The approver's comment is not an output. Text typed by one person does not
  become a device input of another person's job.

Stored: the run's inputs in `workflow_runs.inputs_json`, each step's outputs
in `workflow_run_steps.outputs_json`, so they outlive the job's retention.

## Limits

| What | Limit | When it is exceeded |
|---|---|---|
| Steps in a workflow | 50 | The save is refused. |
| Links in a workflow | 200 | The save is refused. |
| `graph_json` | 64 KB | The save is refused. |
| Workflow inputs | 50 fields (`MAX_FIELDS`), each value within its field's bounds | The save or the start is refused. |
| Declared outputs of a task | 20 | The task's schema is refused. |
| One output value | 1000 characters (`STRING_MAX`) | The value is dropped with a warning line; a binding to it finds it missing. |
| Outputs kept per step | 16 KB | As above, for the values over the size. |
| Runs of one workflow that have not ended | 1 while `exclusive`; 5 otherwise | The start answers `409` and names the run. |
| Runs that have not ended, all workflows | 50 | The start answers `409`. |
| Length of a run | `max_run_minutes`, at most 7 days | See [The time limit](#the-time-limit). |
| Wait for an approval | `timeout_minutes`, at most 7 days | The step ends `failed`. |
| Jobs running at once | `APP_MAX_CONCURRENT_JOBS` (default 4), shared with all other jobs | The rest wait in the queue. |

"Parallel" therefore means "in no order", not "at the same moment": parallel
steps are queued jobs and start as the queue has room, by priority.

Runs that ended are deleted with their steps after the job retention period
(30 days by default), by the loop that deletes old jobs. A run that has not
ended is never deleted. Retention leaves a job alone while a step of an
unfinished run points at it.

## Whose rights each step uses

**Every job step runs as the person who started the run**, with that
person's credential, whoever owns the workflow or the saved jobs and whoever
approved a step. A shared workflow lends nothing, as a shared saved job lends
nothing.

- The starter is stored by user id; the name is kept for display and as the
  job's `launched_by`. An account deleted and made again under the same name
  inherits no run (the schedule rule; the queue check below compares both).
- **Checked three times**: when the run starts, when each step is launched,
  and when the queue starts the job. Each time as the starter is then:
  `unattended_refusal`, a pending password change, the `jobs.write` feature,
  the task's run and commit rules, write access to every stored host, the
  right to use every secret, and ownership of the credential.
- A starter who is disabled, deleted or loses a right mid-run blocks the
  next step (`blocked`, a fixed reason code). The run is held; an admin can
  cancel it. Commands already sent are not undone.
- **Not checked again mid-run:** the sharing of the workflow and of its
  saved jobs. They were checked at the start, and the run works from its own
  copy. Un-sharing stops the next start, not a run in progress.
- **Maintenance windows.** A committing step is checked against the change
  gate when it is launched and again when its job starts, as a scheduled job
  is (`job_schedule_guard.window_block`), also in a run a person started by
  hand: the later steps run with nobody watching. A block gives `blocked`,
  so a person can try again when the window allows it. Nothing waits for a
  window on its own. Dry-run steps skip the gate.
- **A task that requires approval** still gives a `pending_approval` job for
  that step, decided in Approvals under today's rules. An approval step
  before it does not replace it.
- **The queue check.** `job_schedule_guard.scheduled_start_refusal` gains a
  branch for a job with `workflow_run_id`: the run has not ended and is not
  `cancelling`, the step still points at this job, the starter passes
  `owner_refusal` and is the account the job is stored under, and no window
  blocks a commit.
- **The server API token** starts no run and approves nothing. It has no
  user row to run later steps as, and an approval needs a second person.

### Approval steps

- Approve and deny need `jobs.approve`, and membership of one of the step's
  access groups when it names any. As built, an admin is held to the groups
  too, and the audit detail carries the run and the step key, not the
  comment, which is stored on the step.
- The approver is not the starter of the run, compared by user id.
- The approver has write access to every stored host of every job step of
  the run, the rule an approver of a job is held to.
- A denial or a timeout ends the step `failed` and its `failure` links fire,
  unlike a denied job, which cancels the run. Reason: the approval step is
  part of the graph, so its author can draw what follows a "no". A task's
  own approval is outside the graph.
- The decision stores who, when and a comment. It approves this step of this
  run only; nothing stands for a later run.
- The Approvals tab lists waiting approval steps next to waiting jobs, with
  the run, the step's note, the deadline and the steps that follow.

### Seeing workflows and runs

Reading needs `jobs`; creating, editing, starting and cancelling need
`jobs.write`. No new feature key.

- A workflow is seen under the saved job rule: owner, admins, its access
  groups or everyone. A step whose saved job the viewer may not use shows as
  "a saved job you cannot use", without its name, task or targets. They
  cannot start the workflow.
- Edit and delete: the owner or an admin.
- A run is seen by its starter, by admins and by those who see the workflow,
  and only when every stored host of the run is in the viewer's scope. The
  run row keeps the union of its steps' host ids so the list filters in SQL
  (`host_ids_json_condition`). Out of scope is the unknown-id `404`.
- Cancel and the hold choices: the starter or an admin.
- Links from a run to its jobs follow each job's own visibility.

## Editing a workflow while one runs

| Change | Runs that have not ended | Later starts |
|---|---|---|
| The workflow is edited | Unchanged: each works from its own copy of the graph. The run page says "started from version *n*; the workflow is now version *m*". | Use the new version. |
| The workflow is deleted | Go on to their end. The run keeps the workflow's name as text. | None. |
| A saved job of a step is edited or deleted | Unchanged: the step launches from the spec copied at the start. | The new saved job; a deleted one refuses the start and shows as a problem on the workflow. |
| The instruction set of a step is edited | The step's job carries the digest from the start, so the queue refuses it ("changed after this job was launched"): `blocked`, the run is held. | The new text. |
| A task's input schema changes | Checked when the step is launched; a value that no longer fits blocks the step. | Checked at the start. |
| A host of a step is deleted | The step is `blocked` (`hosts_missing`): never a run on fewer hosts than were reviewed. | Resolved again. |
| A group gains a host | Not in this run: the hosts were stored at the start. | Included. |
| The starter's credential is deleted | The step is `blocked`. | The starter chooses again. |
| An access group of an approval step is deleted | The run's copy still names it; nobody is in it. With no group left that anyone is in, the step waits until its timeout. | The workflow shows a problem. |
| The owner un-shares the workflow | Unchanged. | `404` for those who lost it. |

Two editors: the second save gets `409` on `version`. A person who starts
while another edits gets `409` and the new content, then confirms again.
Kept through every edit: the workflow's id and owner, its sharing rows, its
run history and every run's copy.

## The example: pre-check, change, post-check, rollback

Invented names. Four saved jobs on the inventory group **Branch switches**,
each with the input `vlan_id` marked as changeable at launch:

| Step `key` | Kind | Saved job | Mode | `needs` |
|---|---|---|---|---|
| `pre_check` | job | Check VLAN is free | dry run | - |
| `change` | job | Add VLAN | commit | any |
| `post_check` | job | Check VLAN is up | dry run | any |
| `rollback` | job | Remove VLAN | commit | any |

| From | To | On |
|---|---|---|
| `pre_check` | `change` | success |
| `change` | `post_check` | success |
| `post_check` | `rollback` | failure |
| `change` | `rollback` | failure |

The workflow has one input, `vlan_id` (integer, 2 to 4094), bound to the
`vlan_id` input of all four steps. The pre-check task declares the output
`uplink_count`; `post_check` binds its input `expected_uplinks`, also
changeable at launch, to
`{"from": "step", "step": "pre_check", "output": "uplink_count"}`.

The fourth link goes beyond "roll back when the post-check fails", and it
belongs in the graph: without it a change that fails half way skips the
post-check, the rollback's only link dies with it, and some switches keep
half a change.

Dana starts the run with `vlan_id` 120, her own credential and **Start and
commit**. The group has 12 hosts; their ids are stored on all four steps.

| What happens | `pre_check` | `change` | `post_check` | `rollback` | Run |
|---|---|---|---|---|---|
| Everything succeeds | success | success | success | skipped: both links died | `success` |
| The pre-check fails | failed | skipped | skipped | skipped | `failed`; nothing was changed |
| The change fails or is partial (9 of 12) | success | failed | skipped | runs: the link from `change` fired, the one from `post_check` died | `failed`; shows 9 ok, 3 failed, then the rollback's result |
| The post-check fails | success | success | failed | runs: the link from `post_check` fired | `failed`; "post-check failed, rollback succeeded" |
| The post-check fails and the rollback fails | success | success | failed | failed | `failed`; both named. A person must look. |
| The post-check is refused at the queue (its instruction set was edited mid-run) | success | success | `blocked` | waiting | held. Dana chooses **Continue as failed** (the rollback runs) or cancels and checks by hand. |
| The server restarts during the change | success | `interrupted` | waiting | waiting | held. Nothing starts. Dana checks the switches, then **Continue as succeeded** (the post-check runs and judges) or **Continue as failed** (the rollback runs). |
| The server restarts between the change and the post-check | success | success | launched by the next pass | - | goes on |
| Dana cancels during the change | success | cancelled, with its host counts | cancelled, never started | cancelled, never started | `cancelled`. No rollback on its own; the page offers **Remove VLAN** as a saved job to launch. |
| Lee edits the workflow during the run | as stored at the start | | | | unchanged; Lee's version is used from the next start |
| Lee starts the same workflow while Dana's runs | | | | | `409`: the workflow is `exclusive` |
| Dana's account is disabled after the change | success | success | `blocked` (`owner_disabled`) | waiting | held; an admin cancels. The post-check and the rollback would run as Dana and may not. |

To have a person look before the change, add an approval step
`approve_change` between `pre_check` and `change` (`pre_check` to
`approve_change` on success, `approve_change` to `change` on success). A
denial or a timeout ends it `failed`; `change` is skipped, and so are the
steps behind it. The approver sees the pre-check's result and the 12 hosts.

## Tables

All new tables go in `routes/database.py` `SCHEMA` and in one migration, the
new columns on `jobs` in both (`routes/migrations/CLAUDE.md`). The latest
migration is `0267_job_schedule_notices.py`; take the next free number.

| Table | Columns |
|---|---|
| `workflows` | `id`, `name`, `description`, `owner_id` (users, set null), `owner_name`, `visibility`, `graph_json`, `inputs_schema_json`, `exclusive`, `max_run_minutes`, `notify_channel_ids`, `version`, `created_at`, `updated_at`, `updated_by`, `last_started_at`; unique index on `(owner_id, lower(name))` for rows with an owner, as built for saved jobs |
| `workflow_access_groups` | `workflow_id` (cascade), `group_id` (access groups, cascade); primary key of both |
| `workflow_runs` | `id`, `workflow_id` (set null), `workflow_name`, `workflow_version`, `exclusive`, `graph_json`, `inputs_json`, `started_by_id` (users, set null), `started_by`, `state` (`running`, `held`, `cancelling`, `success`, `failed`, `cancelled`), `reason`, `state_rev`, `host_ids`, `started_at`, `deadline_utc`, `advanced_at`, `finished_at`, `cancelled_by`, `notified_at`; unique index on `(workflow_id)` where `exclusive = 1` and the state is one of the first three; index on `advanced_at` for the same states |
| `workflow_run_steps` | `run_id` (cascade), `step_key`, `kind`, `state` (`waiting`, `awaiting_approval`, `queued`, `blocked`, `interrupted`, `success`, `failed`, `skipped`, `cancelled`), `reason`, `attempt`, `spec_json`, `host_ids`, `credential_id` (credentials, set null), `job_id` (jobs, set null, unique), `job_status`, `hosts_ok`, `hosts_failed`, `hosts_skipped`, `outputs_json`, `deadline_utc`, `decided_by_id`, `decided_by`, `decided_at`, `comment`, `started_at`, `finished_at`; primary key `(run_id, step_key)` |

`queued` on a step covers its job from created to ended; the job row says
whether it awaits approval, is queued or runs. `held` on a run is stored, set
by the pass that finds a `blocked` or `interrupted` step and cleared by the
choice that resolves the last one.

| Existing table | New column |
|---|---|
| `jobs` | `workflow_run_id` references `workflow_runs(id)` `ON DELETE SET NULL`; `workflow_step` text; `end_reason` text default `''`; `outputs_json` text |

Queries live in `routes/db/workflows.py`, reached as `db.<fn>`. The credential
delete dialog ("Where a credential is used") gains the kind `workflow_runs`:
unfinished runs that would be blocked.

## Routes

New router `netcontrol/routes/workflows.py`, mounted with `require_auth` and
`require_feature_method('jobs')`. `GET` needs `jobs`, the rest `jobs.write`.

| Route | Who | What |
|---|---|---|
| `GET /api/workflows`, `GET /api/workflows/{id}` | may see | The workflow, `can_edit`, `problems`, per step what the caller may see of its saved job and which credential would be used. |
| `POST /api/workflows/validate` | `jobs.write` | Checks a graph without saving; answers errors per step and the warnings. Stores nothing. |
| `POST /api/workflows`, `PUT /api/workflows/{id}` | `jobs.write`; owner or admin | Create; edit with `version`. |
| `DELETE /api/workflows/{id}` | owner or admin | Delete. Runs go on. |
| `POST /api/workflows/{id}/start` | may use | `{version, inputs, commit_confirmed, credential_id?, step_credentials?}`; answers the run. |
| `GET /api/workflow-runs`, `GET /api/workflow-runs/{id}` | may see the run | State, steps, job links, outputs, deadlines, what the caller may do. |
| `POST /api/workflow-runs/{id}/cancel` | starter or admin | Cancel. |
| `POST /api/workflow-runs/{id}/steps/{key}/approve`, `.../deny` | approver | `{comment}`. |
| `POST /api/workflow-runs/{id}/steps/{key}/resolve` | starter or admin | `{choice}` on a held step: one of `retry`, `failed`, `succeeded`. |
| `POST /api/workflow-runs/{id}/steps/{key}/rerun` | starter or admin | On a `failed` step of a run that ended `failed` on its own: that step and every step behind it wait again, the others keep their results, and the same run goes on as its starter from its stored copy, with a new deadline and under the limits of a start. As built; not for a run a cancel or the time limit ended. |

Every action on a run sends the `state_rev` the page showed and gets `409`
when the run has moved on. Audit, category `jobs`: `workflow.create`,
`workflow.update`, `workflow.delete`, `workflow_run.start`,
`workflow_run.cancel`, `workflow_run.approve`, `workflow_run.deny`,
`workflow_run.resolve`, `workflow_run.rerun`, `workflow_run.end`. Details carry ids, step keys and
fixed reason codes; never input values, credential names or exception text.

## Pages

- **Change > Delegator > Workflows**, a tab after **Schedules**, feature
  `jobs`, in both interfaces. A list (name, owner, steps, last run and its
  outcome, **Needs attention**), row actions **Start**, **Edit**, **Copy**,
  **Delete**.
- **Editor.** A drawing of the graph, laid out by the page, with the chosen
  step's fields beside it: its saved job, its bindings and its links ("on
  success, then *step*"). A step is a button in the drawing; a link is made
  from the step's fields or by picking the next step in the drawing. A link
  that would close a circle is refused in the editor. Errors and warnings
  from `validate` show on the step they name, before the save. Under the
  drawing the steps are listed in words, for a narrow screen.
- **Start dialog.** The inputs, the steps in order with mode and targets, the
  credential per step where one is missing, and **Start** or **Start and
  commit**.
- **Run page.** The steps with their state, the job of each (a link), the
  values passed, deadlines, and the buttons the viewer may use. It reloads
  on a short interval while the run has not ended. As built at
  `/job-workflows/runs/<id>`, with the runs listed under the workflows and
  **Run Again from This Step** on a failed step of a failed run.
- **Approvals tab** and the **job window** as described above.

## Notices

A workflow names notification channels as a schedule does. They hear when a
run is held, when an approval step starts waiting, and when a run ends
`failed` or `cancelled` (on request also `success`). Reuse the outbox path of
`netcontrol/job_schedule_notices.py`: the pass settles `notified_at` in the
same transaction that stores the notice, so two servers or a restart send
each one once.

## Cases the design must hold in

| Case | What happens |
|---|---|
| A restart part way | [A server restart in the middle](#a-server-restart-in-the-middle). |
| A user changes a workflow and confirms | `version` goes up. Kept: id, owner, sharing rows, run history, every run's copy. A graph that fails a check is refused whole; the stored one stays. |
| A user resolves a held step | Earlier steps keep their results, jobs and outputs. **Try again** keeps the earlier job in the job list and raises `attempt`. |
| One user acts while another approves, cancels or edits | Conditional updates under the run's lock; the loser gets `409` and the current state. |
| An approver never answers | The step times out as `failed`; its `failure` links fire. |
| A starter never resolves a hold | The run's time limit ends it `failed`. |
| A user abandons the editor or the start dialog | Nothing is stored. `validate` writes nothing. |
| Another user's unfinished run when a workflow or saved job is edited or deleted | It goes on from its own copy. |
| Two servers, or two checkouts of Plexus on one database | [Two servers](#two-servers). A test server must have its own database; nothing in a process or a file says who owns a run. |
| A missing program (Ansible not installed) | A workflow with an Ansible step is refused at the start with the launch's existing `400`. If the runner goes missing mid-run the step is `blocked`. |
| Data from before this feature | Jobs have the new columns null or empty and behave as before. `end_reason` `''` reads as "ran and failed", today's meaning. The migration only adds and can run twice. |
| A run stored by a newer version | Left untouched by a server that does not know its `format`. |

## Steps

Each step is one change that passes CI on its own. Nothing a user can reach
is enabled before step 5.

1. **Queue safety.** The parts of the schedule design that are not built:
   a runner token and heartbeat on a running job, a start-up reaper that
   leaves another server's live jobs alone, a cancel that reaches the server
   that runs the job, the running-job count checked in the database, and
   `jobs.end_reason`. Remove the matching lines from
   `agent-index/known-issues.md`. Tests: two dispatchers, a joining server,
   a cancel from the other server, each `end_reason`.
2. **The graph.** A pure module: the checks of a graph and `evaluate`. Pinned
   examples for every row of the three tables in
   [Which step runs next](#which-step-runs-next), for joins with `any` and
   `all`, for skips that spread, and for the example above.
3. **Tables and queries.** `SCHEMA`, the migration, `routes/db/workflows.py`
   with the list filters in SQL, the `exclusive` index, retention.
4. **Workflow API.** Create, read, edit, delete, validate, sharing and
   `problems`. Tests with a second user, a scoped user, and a deleted saved
   job, group and access group.
5. **The engine.** Start with its copies, `advance_run`, the loop
   (`agent-index/generated/skills.md`, add-background-loop), the queue check,
   cancel, holds, the time limit. Launch from a stored spec by splitting the
   saved job launch the way the schedule did (`plan_launch`,
   `insert_job_row`). Tests: a stop before and after each commit, two passes
   on one run, a cancel against an approval, every row of
   [From a job's end to a step's result](#from-a-jobs-end-to-a-steps-result).
6. **Approval steps.** The decisions, the timeout, the Approvals tab entries
   and their scope rule.
7. **Values.** Workflow inputs, bindings, the built-in outputs, declared
   outputs for Python tasks and `jobs.outputs_json`, the size limits.
8. **Pages.** The Workflows tab, the editor, the start dialog, the run page,
   the job window line. Frontend tests next to the files.
9. **Notices and docs.** The notices; a "Workflows" section in
   `docs/jobs.md`, `docs/api-reference.md`, `docs/core-concepts.md`,
   `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`,
   `agent-index/backend/jobs-and-playbooks.md` and the conventions entry.
   Each earlier step updates the docs it makes wrong.

## Not in this design

- An alert that starts a workflow. (A schedule and a chat command that start
  one were added later: `docs/workflows.md`.)
- Loops, retries inside a graph, and a step that starts on the first of
  several sources.
- A workflow as a step of another workflow.
- A dry run of a whole workflow. Each step runs in its saved job's mode.
- A step that changes a saved job's targets, instruction set, mode or
  priority.
- Expressions over values, and branching on a value.
- Starting a run with the server API token.
- A graph editor that is drawn by hand.
