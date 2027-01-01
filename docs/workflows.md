# Workflows

A workflow runs [saved jobs](jobs.md#saved-jobs) as steps. A link between
two steps says what follows a success, a failure or either, so a failed
change can lead to a rollback, and an approval step waits for a person. A
workflow is started by hand, by a schedule or from chat. Each start makes
one run, and the run has one result.

This page covers building a workflow, the three ways to start one, what a
start checks, the notices and who can do what. The editor and the page of a
run are described field by field in [Running jobs](jobs.md#workflows).

## Where it is and what you need

Open **Change > Delegator > Workflows** (`/job-workflows`). You need
**View** on `jobs` to read the workflows shared with you and their runs,
and **Modify** to create, copy or start one. Before you build a workflow,
make the saved jobs its steps run: a step runs its saved job as it is
stored, with that task, those devices and that mode (dry run or commit).

## Build a workflow

1. Select **+ New Workflow** and give it a name.
2. Add a step with **+ Add Job Step** and choose its **Saved job**. Add an
   approval step with **+ Add Approval Step** where a person must agree
   before the run goes on.
3. Join the steps. Select a step, and under **What follows this step**
   choose **When** (**on success**, **on failure** or **always**) and the
   **Next step**, then **Add Link**.
4. Under **Inputs asked at the start**, add a field for each value the
   person who starts it must give. Hand a value to a step under the step's
   **Inputs**. A secret cannot be asked for.
5. Set the **Time limit of a run** and whether **Only one run at a time**
   is allowed. Under **Notification channels**, choose who gets [notices](#notices).
   Choose who the workflow is shared with.
6. Select **Check Workflow** to see what the server finds, then **Save**.

[The workflow editor](jobs.md#the-workflow-editor) lists every part of the
editor, and [Writing playbooks](writing-playbooks.md#outputs-for-a-workflow)
says how a task passes values to later steps.

A saved change gives the workflow a new version. A schedule and a chat
preset each remember the version that was reviewed for them, and stop
starting the workflow until it is reviewed again (see below).

## Start a run by hand

On the workflow's row, select **Start**. The button is shown when you have
**Modify** on `jobs` and the workflow can be started as it is; otherwise
the row says what is in the way. The dialog asks for:

- **The inputs** the workflow asks for at the start, with their defaults
  filled in.
- **Your credential.** Leave it as it is and each step uses the credential
  its saved job remembers for you. Choose one and every step uses it.
- **This run may commit changes to devices.** Shown, and required, when a
  step's saved job commits.

**Start Run** (or **Start and Commit**) opens the page of the new run.
Plexus stores the run only when every step passes the checks under
[What every start checks](#what-every-start-checks). A refusal says why and
stores nothing.

## Start a run on a schedule

A [schedule](jobs.md#schedules) can start a workflow in place of a saved
job. In **Change > Delegator > Schedules**, select **+ New Schedule** and
choose the workflow under **Workflows** in the **Saved job or workflow**
list. The rest of the dialog is the same: a credential of your own, the
time zone, when it repeats, the commit tick and the notification channels.

What is different for a workflow:

- **It runs as you.** Each due start makes one run, started by the person
  who made the schedule. The schedule's credential is used for every job
  step.
- **No input at the start.** A workflow that asks for an input at its start
  cannot be scheduled, even when the input has a default. Give the steps
  fixed values and schedule that workflow.
- **The whole run counts.** The schedule waits for the run, not for a step.
  While the run has not ended, the next start is **Skipped**. That includes
  a run that waits for approval or is held. A run that someone runs again
  from a failed step later does not hold the schedule again.
- **The result is the run's.** The schedule's **Last result** and its past
  runs show how the whole run ended: **Success**, **Failed** or
  **Cancelled**. A step that failed in a run that went on to succeed, such
  as a change that was rolled back by a step the workflow has for that, is
  not a failed start. Past runs link to the run's page.
- **No start deadline.** The run has the workflow's own time limit instead.
- **Run Now is not offered.** Start the workflow by hand instead.

A start is **Skipped**, and the schedule stays on, when:

| What happened | Shown as |
|---|---|
| The run of the start before it had not ended | **Skipped: the run before it had not ended** |
| Another run of the workflow had not ended (one started by hand or from chat) and the workflow allows one run at a time | **Skipped: a run of its workflow had not ended, and it allows one run at a time** |
| Five runs of the workflow, or 50 runs of all workflows, had not ended | **Skipped: too many workflow runs had not ended** |
| A [maintenance window](maintenance-windows.md) blocks changes to an inventory group of a step that commits | **Skipped: a maintenance window blocks changes to its targets** |

A start **Could not start**, and Plexus pauses the schedule, when:

| What happened | Shown as |
|---|---|
| The workflow was deleted | **Its workflow was deleted** |
| The workflow is no longer shared with you | **Its workflow is no longer shared with the account it runs as** |
| The workflow was changed after you reviewed the schedule | **Its workflow was changed after the schedule was reviewed** |
| You lost the right to start it, or your account is disabled or deleted | The reason, as for a saved job's schedule |
| The credential was deleted or is no longer yours to use | The reason, as for a saved job's schedule |
| Any other check of a start fails, such as a step's saved job that was deleted or a step whose inventory group has no device | **The workflow no longer passes the checks of a start** |

To put a paused schedule right, open the workflow, fix what is in the way,
then **Edit** or **Resume** the schedule: both review the workflow as it is
now.

An admin sees everyone's schedules. An admin who is limited to some
inventory groups sees, of the schedules of workflows, only the ones they
made.

## Start a run from chat

An admin approves a workflow for chat in **Settings > ChatOps > Job
presets**: enter the name people type, choose **Workflow** as the
**Source**, pick the workflow and select **Add preset**. See
[ChatOps](chatops.md#job-presets).

`/plexus run <name>` then starts a run as the Plexus user the chat account
is linked to:

- **The same checks as by hand.** Someone who could not start the workflow
  in Plexus cannot start it in chat. A person the workflow is not shared
  with gets the same answer as for an unknown preset, and does not see it
  in the list.
- **Their own credential.** Each step uses the credential its saved job
  remembers for that person. A step without one uses the default
  credential only when it is that person's own. Otherwise the start is
  refused and the answer says to launch each saved job once in Plexus
  first.
- **Nothing is asked in chat.** Inputs take their defaults. A workflow with
  a required input that has no default cannot be started from chat.
- **Commit needs the admin's tick.** A workflow with a step that commits
  starts only from a preset with **Run with commit**, and then chat asks
  for confirmation. Press **Run with commit** or copy the full command
  from the reply, including its `confirm:` code. A dry-run preset cannot
  start a workflow that commits.
- **A changed workflow needs a new approval.** After an edit of the
  workflow the preset is marked **Workflow changed** and starts nothing.
  Delete the preset and add it again to approve the new version.

The answer in chat gives the run's number. Follow the run on its page.

## What every start checks

By hand, by a schedule or from chat, a start is checked for the person it
runs as, as they are at that moment:

| Check | Refused when |
|---|---|
| The right | They do not have **Modify** on `jobs`, or the workflow is not shared with them |
| The version | The workflow was changed since the version they, the schedule or the preset saw |
| The steps | The workflow no longer passes the checks of a save, for example a saved job that was deleted |
| Each job step | They could not launch its saved job themselves: the task's run and commit permissions, access to the devices and to the secret variables |
| The credential | A step has no credential of their own to run with |
| The inputs | A value is missing or does not fit its field |
| Commit | A step commits and the start did not say it may |
| Other runs | Another run has not ended and the workflow allows one at a time, or too many runs have not ended |

Nothing is stored for a refused start. Once a run is stored, each step runs
its saved job as an ordinary job in the queue, launched by the person who
started the run. A job step whose task needs approval waits in
**Approvals** like any other job.

For an **approval step**, a second person can answer on the run's page or
in [Delegator > Approvals](jobs.md#approvals). The tab shows the note,
deadline and steps that can follow each answer.

## The run and its page

Under the workflows, **Runs** lists the runs you may see. A run's page
(`/job-workflows/runs/<id>`) shows each step, the buttons you may use and,
beside **Started by**, whether a schedule or a chat command started it.
See [The page of a run](jobs.md#the-page-of-a-run).

A run ends as **Success**, **Failed** or **Cancelled**. A run that is
**held** has not ended: a step could not start, or a server restart ended
its job, and the person who started the run (or an admin) chooses how to go
on.

## Notices

Open **Notification channels** in the workflow editor and tick up to 20
channels. Save the workflow to apply the selection. To stop workflow
notices, untick all the channels and save. A schedule has its own choices.
Disabled or removed channels get no notices.

A notice is about the run as a whole. No notice is sent for a single step
that failed, and no notice names a device, a job's output, an input or a
credential.

| Who hears | When | What it says |
|---|---|---|
| The workflow's notification channels | A run **failed** or was **cancelled**, however it was started | The workflow, the run's number, the result, who started it and how, how many steps failed, and a link to the run's page |
| The workflow's notification channels | An approval step waits for a person | The step, a note for the approver, the time to answer by and a link |
| The schedule's notification channels | A scheduled start ended as **failed** or **cancelled**, or made no run (missed, skipped or could not start). With **Also tell them when a run succeeds**, also a success | The schedule, the workflow, the scheduled time, the result, the reason and a link to the run's page (to the workflows when no run was made) |

- If the workflow and its schedule name the same channel, it gets one
  notice when a scheduled run fails or is cancelled. It gets whichever
  notice Plexus queues first. Approval requests are separate.
- A notice is stored once for each channel when the run is over, also when
  two servers share the database or one restarts in the middle. The channel
  then sends it with its own retries. It can take up to 15 seconds.
- A run that ended more than 24 hours before Plexus could settle its
  notice, for example a run that ended before an upgrade to this version,
  is not told.
- Set the [public base URL](alert-notification-channels.md#public-base-url)
  to get a full link.

A webhook body of a run's notice has `event` `jobs.workflow.run` with
`workflow_id`, `workflow_name`, `run_id`, `result` (`failed` or
`cancelled`), `reason`, `started_by`, `started_via` (empty by hand,
`schedule` or `chat`), `failed_step_count` and `run_url`. For the
schedule's notice see
[Notices of a scheduled run](jobs.md#notices-of-a-scheduled-run).

## Who can do what

Sharing a workflow does not share its saved jobs. If you cannot use a saved
job, you can still see the step and its status in a run, but the job's name
and ID are hidden. This also applies if sharing changes after the run starts.

| Action | Needs |
|---|---|
| Read a workflow and its runs | **View** on `jobs`, and being its owner, in an access group it is shared with (or it is shared with everyone), or an admin. A run of a shared workflow also needs every device of the run in your scope |
| Create or copy a workflow | **Modify** on `jobs`, and everything a launch of each step's saved job needs |
| Edit, share or delete a workflow | **Modify** on `jobs`, and being its owner or an admin |
| Start a run by hand | **Modify** on `jobs`, a signed-in user who may see the workflow, and every check under [What every start checks](#what-every-start-checks). The server API token cannot start a run |
| Schedule a workflow | **Modify** on `jobs`, a credential of your own, and everything a start by hand needs |
| Edit or resume a workflow's schedule | **Modify** on `jobs`, and being the person who made it |
| Pause or delete a workflow's schedule | **Modify** on `jobs`, and being the person who made it, or an admin |
| Approve a workflow for chat | Admin |
| Start a run from chat | A chat account linked to a Plexus user with `jobs` and **Modify** on `jobs`, and every check of a start by hand |
| Cancel a run, choose on a held step, run a failed run again | **Modify** on `jobs`, and being the person who started the run, or an admin |
| Answer an approval step | `jobs.approve`, not being the person who started the run, being in one of the step's access groups when it names any, and write access to every device of the run |

A run started by a schedule belongs to the person who made the schedule,
and a run started from chat to the linked Plexus user: they cancel it and
choose on its held steps. Starts are written to the audit log under `jobs`
as `workflow_run.start`, with the schedule or the chat platform they came
through.

## Limits

- A run that succeeds sends no notice to the workflow's channels, and a
  held run sends none. A schedule can tell its own channels of a success.
- A scheduled workflow cannot take inputs, and a chat start cannot give
  any.
- One credential is used for every step of a scheduled run. A different
  credential for each step is possible only through the API
  (`step_credentials`).
- At most five runs of one workflow and 50 runs of all workflows may be
  unfinished at one time.
- A run that ended is deleted with its steps after the job retention
  period (30 days unless an admin changed it).

## API

```
GET    /api/workflows
GET    /api/workflows/{id}
POST   /api/workflows/validate
POST   /api/workflows
PUT    /api/workflows/{id}
DELETE /api/workflows/{id}
POST   /api/workflows/{id}/start
GET    /api/workflow-runs
GET    /api/workflow-runs/approvals
GET    /api/workflow-runs/{id}
POST   /api/workflow-runs/{id}/cancel
POST   /api/workflow-runs/{id}/steps/{key}/resolve
POST   /api/workflow-runs/{id}/steps/{key}/rerun
POST   /api/workflow-runs/{id}/steps/{key}/approve
POST   /api/workflow-runs/{id}/steps/{key}/deny
POST   /api/job-schedules            (with workflow_id and workflow_version)
POST   /api/admin/chatops/presets    (with workflow_id and workflow_version)
```

See the [API reference](api-reference.md#jobs) for the fields.
