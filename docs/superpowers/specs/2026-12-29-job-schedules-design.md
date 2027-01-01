# Job schedules: run a saved job once or on a calendar

Status: proposed. This extends [saved jobs](2026-12-29-saved-jobs-design.md).
Today [Saved Jobs](../../jobs.md#saved-jobs) needs a launcher. A schedule
supplies the time, the person who asked for the run and their credential.
Each accepted occurrence creates one ordinary job, visible in the queue,
Approvals and history with the same output and cancellation controls.

## What the operator chooses

In **Change > Delegator > Saved Jobs**, choose **Schedule** on a job you
can launch. Give the schedule a name, pick a time zone and rule, and choose
one of your own personal credentials. The server previews the next five
starts (one for **Once**) with local date, offset and UTC. Show **Runs as**,
the saved job and version, task, targets, instructions, inputs with secrets
masked, mode and approval requirement beside the preview. A live job needs
explicit **Schedule and commit** confirmation, including on edit or resume.
This confirms the mode, never an approval.

Use the saved values, including priority and mode. In the first release,
refuse **Ask at launch** fields, missing required values and ad-hoc addresses:
there is nobody to answer a prompt, and every device must have a checkable
inventory scope. Explain which field to fix and offer **Copy** to make a
fully specified private saved job. A remembered credential may preselect the
picker; store the confirmed id, never a password, session, default lookup or
another user's choice. Changing the remembered credential does not redirect
an existing schedule.

**Schedules** in Delegator lists state, next start, last outcome and reason,
with history linking to each accessible job. Show scheduled and actual times
separately. A skip is a history entry even when there is no job. Multiple
people may independently schedule the same shared job; overlap protection
is per schedule, not a lock on the saved job, device or manual launches.

## What time means

Require an IANA zone such as `America/New_York` or `UTC`, suggested by the
browser but explicitly saved. All rules specify **local wall-clock minutes**.
The server uses one calendar function for validation, preview, dispatch and
recovery. Use `zoneinfo` with the same time-zone data on both servers. Never
interpret an unzoned time in the server's zone.

| Rule | Local selection | Example |
|---|---|---|
| Once | Future date and time | 2027-04-05 09:15 |
| Hourly | Minute 0–59 of every hour | :15 |
| Daily | Time | 09:15 |
| Weekly | One or more weekdays and a time | Monday and Thursday 09:15 |
| Monthly | Day 1–31 and a time | 31 at 09:15; skip April, never move to the 30th |
| Cron | Minute, hour, day of month, month, weekday | `15 9 * * 1-5` means 09:15 on weekdays |

Cron accepts five space-separated numeric fields (0–59, 0–23, 1–31,
1–12, 0–6 Sunday first), `*`, comma lists, ascending inclusive ranges and
positive steps on a range or `*`. If both day fields are restricted, either
may match; with one `*`, the other must match. Reject seconds, aliases,
invalid ranges, zero steps and impossible dates like `0 9 31 2 *`. Bound
input length and search by calendar fields, not by scanning every minute
since creation. A full Gregorian cycle suffices to detect impossible dates.
Return field errors before saving.

- Construct each candidate locally. Round-trip both folds through UTC and
  keep distinct instants that return the requested local minute. No match
  means a clock gap: skip that recurring minute; reject a one-time choice
  there. Two matches mean a repeated minute: take the **earlier** instant
  only. Explain this in the preview, even if that instant has already passed.
- In New York, daily 02:30 skips 14 March 2027. On 7 November 2027, 01:30
  runs at 05:30 UTC, never again at 06:30 UTC. Hourly and cron use the same
  rule. To run every elapsed hour across both changes, select UTC.
- Store the rule and zone plus the next UTC instant. On create, edit or
  resume choose the first instant strictly after both database time and
  the last consumed instant. A backward clock correction cannot replay a
  slot. Advance from scheduled time, never completion time. A zone edit
  keeps the wall time and shows new instants before confirmation.
  A time-zone data upgrade
  recomputes future instants from the rule without replaying consumed times.
  An unavailable zone pauses the schedule rather than falling back to UTC.

## Whose rights apply

The **schedule creator** is the permanent run-as user, even for a shared
saved job. Require a signed-in user with `jobs.write`; no server API token,
arbitrary run-as field or transfer. Store the user id and record the current
username as `launched_by` on the job. Keep the id through dispatch: deleting
and recreating that name cannot inherit work. A name/id mismatch on a queued
job stops it before any username-based credential or scope lookup.

At save and resume, **each eligible run**, and again **before starting** a queued
job, load the user by id. Apply `unattended_refusal`, the password-change
requirement and current feature grants. Use the in-process identity pattern
of `MappedUserRequest`, never a missing session (which can mean API token).
Factor the saved-job checks and request construction out of
`launch_saved_job_from_request` so chat's remembered-credential rule stays
specific to chat. Reuse `plan_launch` with the explicit credential and check:

- current sharing and object scope, the reviewed saved-job version and
  task identity, run permission and, for live changes, commit permission;
- every selected host writable, group and input references in scope, a
  usable runner, valid inputs and the right to use every secret;
- ownership and availability of the exact credential, managed addresses
  and instruction text. Pin the reviewed instruction digest including
  variants; keep the queue's `template_sha256` check too. Resolve secret
  values only through the existing credential and secret paths.

Resolve inventory and dynamic groups afresh for each occurrence within the
creator's scope. Freeze the resulting host ids on that job for review. At
start compare the newly resolved set to the frozen set and recheck every
host. If membership changed while waiting, fail that occurrence; never add
unreviewed devices or silently run a subset. The next occurrence resolves
again. An empty group skips that occurrence with a reason.

If the owner is disabled, cannot sign in through the configured
provider, loses a required right or loses access to the saved job or
credential, **pause for attention**. Do the same for a stale version,
missing task or runner, changed instructions or invalid inputs. Record a
safe reason, cancel pending or queued work and require the owner to review
and resume explicitly after repair. Compare task ids even when the version
matches: a saved job can relink by filename without a version change.
Account disablement pauses schedules and cancels unstarted jobs as part of
the account change. Deletion does the same but archives them permanently.
Re-enabling the user alone does nothing. For other rights changes, check
pending jobs again at approval as well as the mandatory start check.
Access changes do not undo commands already sent. Let an already started
job finish under normal job controls.

## Due, late and busy

Use database UTC time, including after a restart. For an enabled schedule
whose cursor is due, find the **latest** matching instant at or before now
and the first one after now. Consume all due instants in one decision:

| Situation | Outcome |
|---|---|
| Several starts elapsed | Record the older ones as one missed range. Only the latest is a candidate. |
| Candidate more than five minutes late | Record **Missed**. No delayed launch. Exactly five minutes late is eligible. |
| Prior occurrence still awaiting approval, queued, running or stopping at the candidate time | Record **Skipped: previous run active**. No backlog, cancellation or automatic retry. |
| Eligible and idle | Apply launch and window checks below; create at most one job. |

For example, after an outage from 08:55 to 11:03 an hourly :00 schedule
misses 09:00 and 10:00 and considers 11:00 once. At 11:06 it would miss all
three. If the previous run finished at 11:02, the 11:00 slot still overlaps:
retain the previous release time as well as the active occurrence. Treat
the busy interval as ending at release, exclusive.

A one-time schedule has no next start after its decision. Show the linked
job until terminal, then **Finished** with its outcome, or **Missed** or
**Skipped** if no job. A refusal needing repair consumes that time too:
require a new future time on review. Never retry a failed or denied job
automatically. Paused time is intentionally omitted, not downtime.

## Approval and maintenance windows

1. For a live run, check the [maintenance policies](../../maintenance-windows.md)
   at actual dispatch, before requesting approval. This extends the gate
   currently used for deployment execution. Reuse `evaluate_change_gate`
   with an explicit common UTC instant, once per distinct target inventory
   group including global windows (global only for an ungrouped host).
   An active allowance in one group cannot waive a block in another.
   **Any block skips the whole occurrence**; warnings are audited and
   displayed but allow the run. No applicable restriction allows it.
   Dry runs bypass the change gate, not permissions or approval.
2. Use `playbook_requires_approval` for every occurrence. If required,
   create an ordinary `pending_approval` job. The Approvals tab shows the
   scheduled time, deadline, requester and frozen targets. The existing
   `jobs.approve`, all-target write and different-approver checks apply.
   Approval queues just that job as the original requester. Denial ends it
   as `denied`. No standing approval, including for the next repeat.
3. A job must **start before scheduled time plus one hour**. This separate
   deadline bounds approval and queue waits even for a one-off. Sweep
   expired pending and queued jobs on startup and each pass; cancel them
   with reason **Start deadline passed**. Enforce the deadline in approval
   and start transitions too. A late approval cannot revive a job; a lost
   decision race returns a conflict and refreshes the row.
4. Immediately before the queued-to-running transition, repeat the owner,
   target and live window checks at the current time. If approval has become
   required and is missing, fail closed. A block now cancels the queued job
   with a window reason, even if approved. Never defer to the next window.
   A job that started in time may finish after the window or deadline.

## One decision across two servers

Persist two new records in Postgres. Existing saved jobs get no schedules;
existing and manual jobs have no occurrence. Keep both the fresh schema and
an upgrade migration in sync.

- **Schedule:** id, name, creator id, saved-job id and reviewed version,
  task id, instruction digest, credential id, zone and rule, state and safe
  reason, edit revision, next due UTC, last consumed UTC, active occurrence
  and last release UTC. Index enabled rows by next due and id.
- **Occurrence:** unique `(schedule_id, due_utc)` across edits, schedule
  revision, local label and offset, decision time, optional missed range,
  deadline, outcome and reason, and a unique nullable job link. Keep a
  terminal summary when job retention removes the link. Never infer that
  a null link means work is due. Preserve history on archive; deleted
  references must stop new work, never select a default. Prune terminal
  history with job retention, keeping the schedule's high-water mark.

Every server runs a bounded pass on startup and every 15 seconds through
the app lifespan. Wake on changes; stop taking work on shutdown and use
normal job draining. An in-memory timer or process lock is not ownership.

1. Read a bounded batch of due ids in due order. Prepare checks outside the
   write transaction, with no job insertion or device commands. Two callers
   may prepare. Lock each schedule row with `FOR UPDATE SKIP LOCKED`,
   verify enabled state, revision, cursor, reviewed references, busy interval
   and latest candidate against fresh database time. Discard stale preparation
   and reconsider on a later pass. Serialize edits and decisions on this row.
2. In **one transaction**, record skips or insert the occurrence and its
   job. Set the active link and update last launch only if a job was made;
   a skip must not clear a prior hold. Advance the cursor past all consumed
   times. Extract an insert that accepts the caller's transaction from
   `db.create_job`: it commits independently today, so calling the existing
   launch endpoint and marking the schedule afterwards
   would duplicate a job on crash. A unique conflict rolls back the attempt.
   Never kick the queue or emit launch notifications before commit.
3. A crash before commit leaves the slot due, subject to the same lateness
   rule. After commit, recovery finds the existing job. Kick the normal
   queue after commit and rediscover queued rows on each pass to cover a
   lost wake-up. Approval waits persist. Only the winner of `start_job`'s
   conditional `queued` to `running` update may invoke the runner. Lock the
   schedule first and verify the active link, revision, account status,
   deadline and window verdict are still valid at this transition. Serialize
   the capacity check and start in the database across dispatchers; the
   current queue lock is process-local.
4. At start, persist a unique runner token and heartbeat in the same
   transaction. **Exclude scheduled work from the blanket startup reaper**
   (`reap_orphaned_running_jobs` currently fails every running row).
   A second server joining must leave a healthy runner alone. Renew every
   15 seconds; after 90 seconds without renewal mark the run **Uncertain**
   in schedule history, pause and keep the overlap hold. Never start a
   replacement on timeout: the isolated runner could still be changing
   devices. Require the matching runner's completion or an audited admin
   reconciliation after verifying it stopped; mark an interrupted job
   failed, then require explicit review before resuming. Neither a resume
   nor an edit can clear an uncertain hold.
5. **Cancel on either server.** The current task lookup is process-local.
   Serialize cancellation with start (lock schedule before job). If the job
   has not started, cancel it and release the hold in one transaction.
   Otherwise, the server receiving Cancel records a stop request in Postgres
   on the active occurrence for its runner token. Repeated requests leave
   the same request in place. The owning server checks it before invoking
   the runner and on every 15-second heartbeat, even if the job already
   says `cancelled`. It skips launch or signals its local runner to stop
   and keeps renewing while waiting for exit.
6. **Release only on confirmed stop.** A stop signal or a `cancelled` job
   status cannot prove that device changes have stopped. Keep the schedule
   busy until the owner confirms exit (or that it never launched), or an
   admin verifies the stop and records the reconciliation in step 4. A lost
   heartbeat leaves the request and hold intact. Check the active link and
   runner token so a late acknowledgement cannot release a newer run.
   Close the occurrence and release the hold atomically, using the release
   time, not the cancellation time. Denial, expiry and preparation failure
   before launch also close the occurrence and release the hold atomically.
   Retention must leave held work intact. The guarantee is one job per
   slot, not exactly-once effects on a device.

## Editing, visibility and audit

Expose preview, create, list, detail/history, edit, pause, resume and archive
under `/api/job-schedules`. Gate reads with `jobs`, mutations with
`jobs.write`. Only the creator edits or resumes. Admins can inspect, pause
or archive within scope. Sharing a saved job grants no access to another
person's schedule. Filter lists server-side, check the schedule and its
parent for every operation, return the unknown-id 404 out of scope, and
independently check job visibility for history links. Hide inaccessible
target and credential details even in errors and audit summaries.

Preview or abandoning a form writes nothing. Confirm with both schedule
revision and saved-job version; a stale save returns 409 and leaves the
winning change and history intact. Edits, pause, archive and saved-job
invalidation cancel unstarted occurrences under the same lock as start
(lock schedule before job). If start won, show that run continuing and
retain its hold across the edit. Saved-job edits require review of the new
version; deletion archives dependent schedules. No action rewrites history.
Audit the actor, schedule, revision, due time, decision, reason and job id
where present. Use safe reason codes, never credential material, secret
values, raw parameters or exception text.

## Implementation steps

1. **Calendar and preview.** Build the pure calendar and server validation
   first. Pin examples for all six forms, short months, leap years, cron
   day matching, gaps, folds and changing zones.
2. **Storage and launch.** Add schema, migration and query helpers. Split
   saved launch preparation from transactional job insertion. Verify old
   jobs, owner isolation, stale versions and credential deletion.
3. **Queue safety.** Add guarded start, runner ownership, cancellation,
   recovery and retention. Exercise two dispatchers, a joining server and
   crashes on either side of commit and start before enabling schedules.
4. **Dispatch and policy.** Wire the due pass, expiry, approval and window
   checks. Cover both lateness boundaries, overlapping runs, a forgotten
   approval, a window closing while queued, mixed groups and revoked rights.
5. **Controls and rollout.** Add the scoped API and Delegator controls,
   history, audit and repair paths. Walk through simultaneous edits and
   cancellation versus approval. Update the jobs, maintenance, permissions
   and API guides with the delivered behavior before enabling the loop.
