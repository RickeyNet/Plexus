# Approved fixes: propose one saved job for one device

Status: design only. Off by default. Extends [saved jobs](2026-12-29-saved-jobs-design.md)
and [read-only diagnosis](2026-12-24-diagnosis-runbooks-design.md).

An alert or a finished diagnosis can put a suggestion in **Approvals**.
Only a person can turn that suggestion into a job. They approve the exact
change shown, once, for one device. A runbook stays read-only. No match,
timeout, acknowledgement, notification or successful check grants permission
to write. There is no automatic retry or rollback.

For example, a lab switch reports `interface_critical_down`. A rule proposes
the saved job **Restore lab port profile** for switch 42, port 1/0/7. The
reviewer sees the port, intended profile, possible link interruption and how
Plexus will check recovery. If the link comes back while they are reading,
**Approve** reports that the alert ended. If it goes down again, even under
the same alert number, the old button still cannot change the switch.

## What can propose a fix

A named operator with `jobs.write` creates a versioned rule in **Delegator**.
The operator is the requester and the person the job would run as. Require
access to the source, write scope over the selected inventory group, and a
valid live launch for the selected saved job. Validate on save and enable.
Only the owner can revise it; an admin can disable it. Changing ownership
requires a new rule and a new credential choice.

Each rule has exactly one trigger, one inventory group, allowed device types,
one saved job and version, an optional set of approver access groups and a
required read-only check with a success condition. Show a preview of the
match and resulting inputs without contacting a device. New rules start
disabled. There is no free-form expression or command field.

| Trigger | Match against committed data |
| --- | --- |
| Alert | Exact `alert_type` and `metric`, optionally an exact alert rule ID and minimum severity. Require an inventory `host_id`, `state = open`, no clear or resolution and no applicable suppression. Exclude recovery and summary events. |
| Diagnosis | Exact runbook ID, version and `finding_code` on a `finished` run. Reject inconclusive, skipped, interrupted, cancelled and unread results. Require the same inventory host and, if linked, the same still-eligible alert occurrence as at run start. A standalone run may propose a host fix without an alert. |

Match the host's current group and type in both cases. Ignore names, evidence,
messages and `finding_text`. If several enabled rules match one event, show
the conflict to the rule owners and propose none. Never select by arrival
order. An alert and its diagnosis suggesting the same action share one
proposal only if the requester, approval policy, check and exact job plan
agree. The first trigger remains authoritative; the second is supporting
evidence, never a substitute if the first expires. Record competing actions
as skipped, with the reason.

### One occurrence, even across a restart

`routes/db/monitoring.py` can reopen a cleared row. Add a monotonically
increasing occurrence generation to the alert. Advance it on every transition
out of eligibility (including acknowledgement, resolution and clear); never
reset it on undo or reopen. A repeated reading that just increments
`occurrence_count` does not advance it. Capture the generation when linking a
diagnosis to an alert, not when the run finishes. Missing generation means
no match. An acknowledgement conservatively withdraws a suggestion even if
the condition persists; acknowledgement expiry alone creates none.

Record a small durable event in the same transaction as a raise, recurrence
after clear or completed finding. Include source ID, generation, host, event
time and current stop-switch generation. Use a unique event key. Wake the
matcher after commit; a bounded database pass also picks up missed wakeups.
Keep the existing `on_alert_raised` diagnosis hook. Neither the poll nor
diagnosis waits for matching, credential lookup or execution. Match only
rule revisions enabled continuously since event time. Never backfill from
historical alerts.

## What the job can receive

Use the saved job's prompt locks in `netcontrol/routes/saved_jobs.py` and
`plan_launch` in `netcontrol/routes/jobs.py`. Factor out the shared preparation
that stores nothing. Do not call a launch endpoint as a privileged user.

1. Take the positive integer host ID from the source row. Resolve it in
   inventory. Set `host_ids` to exactly that ID if the saved job allows
   target selection; otherwise require that exact single fixed host. Reject
   ad hoc addresses, group expansion, missing targets and additional targets.
   Pin device identity, management address, configured port, driver and host
   key identity. Never take a connection destination from alert text.
2. For a port fix, use `interface_rules.interface_of_alert` on a supported
   per-interface poll key. Check the embedded host against the alert and
   run. Treat the name only as a lookup key. Require exactly one matching
   row in that host's `interface_stats`, read no earlier than the triggering
   poll and at most two poll intervals old. Capture the observed name/index
   pair with the source event so a later sample cannot retarget it. Reject
   aggregates, ambiguous aliases, absent data and standalone findings
   without a structured port reference. Never guess from the last down port.
3. Bind only declared, prompt-enabled typed inputs, for example integer
   `device_id` and `interface_index`. Pin both name and positive index and
   recheck their pairing against fresh inventory and a read-only identity
   check before writing: indexes can be reused. Reject a rename, renumber,
   stale reading or device replacement. No fallback to a saved default.
4. Only allow reviewed playbooks with a registered fix operation, supported
   device types, typed input contract and matching verification check. The
   operation must use a structured driver call or construct a port identifier
   from a closed family enum and range-checked numeric components. Require
   an exact round trip to the known port. Reject controls, extra tokens,
   separators, escapes and template syntax, even in inventory data.

**No text from a device, alert or finding becomes executable.** No substitution
into CLI lines, shell arguments, templates, scripts, variable names or secret
references. Exclude arbitrary command jobs, generic template renderers and
unreviewed playbooks. Everything else (such as an allowed profile enum) is
fixed by the reviewed saved job. No prompt, request body or output can change
the operation, credentials, priority or live mode at approval. If no compatible
operation exists, there is no fix to offer.

## Review and decision

Store a proposal, not a runnable job. Show the source and age, reason for
matching, requester, target and port, saved job version, intended change,
risk, masked inputs, verification and deadline. Link to the same record from
the alert, diagnosis and **Approvals**. Notify eligible reviewers once through
the outbox, with a link requiring sign-in. Never include raw evidence or
credentials. No bulk approval.

- **Read:** require `jobs`, visibility of the saved job and host, and the
  normal read checks for every linked source (including `monitoring` for an
  alert). Apply these to lists, counts, detail, notices and history. Check
  parent/child relationships and access before reporting a conflict. Return
  the unknown-ID 404 for hidden records, even on a repeated decision. A
  proposal never grants access to job output or a private run.
- **Approve or deny:** require an authenticated human session, CSRF check,
  `jobs.approve`, host write scope and membership in a designated group if
  configured. Use `require_different_approver` and compare immutable account
  IDs too. Neither the requester nor a manual diagnosis starter may decide,
  admins included. No API token, scheduler, chat command or notification
  callback may decide. A visible but unauthorized write gets 403. The
  requester or a scoped admin may cancel; cancellation cannot approve.
- **Run:** use the requester's current account, saved-job access, `jobs.write`,
  playbook run and commit rights, host write scope, secret-use rules and
  own explicitly selected saved-job credential. Store references only.
  Never borrow the approver's, poller's or diagnosis credential. Recheck
  both people's eligibility at approval and immediately before execution.

Pin rule revision, source identity, saved job version, playbook content and
schema digest, target, canonical inputs, credential reference, check and
switch generation. Editing a rule, changing its job or losing a required
reference invalidates outstanding proposals. Do not silently substitute the
latest revision. A changed choice requires a fresh proposal and decision;
retain the earlier snapshot and decision in history.

### From proposal to job

| State | Allowed transition |
| --- | --- |
| `pending` | A person approves or denies; cancellation, expiry or stale evidence ends it without a job. |
| `approved` | Exactly one linked queued job. The queue may start it once, or cancel it before start. |
| `running` | Record the actual job outcome. Success starts `verifying`; failure, partial execution or uncertain interruption needs attention. |
| `verifying` | End as `verified`, `still_failing` or `unknown`, with evidence and time. |

Use the database clock. Expire unstarted work 15 minutes after the source
event, including queue time. Repeated events do not extend it. For a
standalone finding, also require it to be the latest completed run of that
runbook on that host and confirm the fault with the rule's read-only check
before start. A newer run in progress blocks start. If the fault has gone,
the proposal is stale; if unreadable, do not proceed.

Decision requests carry only the proposal ID, expected revision, decision,
warning acknowledgement if required and bounded comment. Lock the proposal
and relevant source rows, compare the revision and repeat the eligibility
checks. A clear, deletion, suppression,
new generation or changed match makes it `stale`. Invalidation events update
the page promptly; the locked reread is authoritative even if delivery lags.
One concurrent decision wins. Other authorized callers get 409 and refresh.
An unanswered request expires; denial and cancellation are terminal.

On approval use `insert_job_row` with mandatory approval and the existing job
decision logic factored to accept the same database connection. Store the
human decision, approved job, proposal link and audit event atomically. This
decision must meet the playbook's own approval requirements even when they
are stricter; otherwise refuse the launch. Never commit an intermediate
pending job. Require approval even for a normally ungated playbook. Enforce a
unique job per proposal. Wake the normal queue only after commit. Reject
generic approve, edit, retry and relaunch paths for linked jobs; route
cancellation through the proposal. A lost response cannot create a second job.

## Limits, windows and stopping

Initial limits apply across the installation, not per worker. Use database
transactions, a shared limits row and per-host reservations in a consistent
lock order. Count all rules and both trigger kinds together.

| Resource | Default | At the limit |
| --- | --- | --- |
| Unfinished proposals, through verification | 1 per host, 100 overall | Merge identical evidence links without changing the reviewed plan; record other matches as skipped. |
| New proposals | 3 per host and 60 overall per rolling hour | Count and summarize suppressed matches; no delayed flood. |
| Live fixes | 1 per host, 4 overall | Hold in the normal queue until a slot opens or the deadline passes. Respect tighter job queue limits. |
| Starts | 1 per host per 30 minutes, 20 overall per rolling hour | Refuse approval while cooling down; recheck and reserve atomically at start. Failed attempts count. |

Deduplicate by source occurrence (alert ID and generation for alerts and
linked runs, run ID for standalone findings), host, port and saved job.
Keep the decision key beyond expiry so a replay cannot reopen a denied
proposal. Process oldest events in batches of 100,
skip expired events, cap outstanding events at 1,000 and count overflow by
reason without blocking alert storage. Coalesce notices per reviewer during
a storm. Never turn a batch into one multi-device job.

**Maintenance.** Use `evaluate_change_gate` with the host's current group
and global windows, including recurring windows, at review, approval and
start. Show a block and leave the proposal pending until a person approves
inside the window or it expires. Require explicit confirmation of a displayed
warning, bound to that verdict and revision. A new warning, block or unknown
verdict at start cancels the queued job. A rule can additionally require an
active change window; otherwise no applicable window means allowed. Alert
silencing is a separate veto, never permission to change.

**Stop all fixes.** Give admins a persistent installation-wide switch and
rule owners a per-rule disable. Stopping increments a generation, prevents
matching and starts, cancels pending and queued work and requests cooperative
cancellation of running fixes on every server. Audit who stopped or resumed
and when. Re-enabling never drains old events or revives approvals. Failure
to read the switch means no write. Ordinary monitoring and diagnosis continue.

**Last safe point.** Add a mandatory guard for linked jobs alongside the
schedule guard in the queue. Revalidate the full plan and fault after
waiting, then serialize the start with stop, cancellation and source changes.
Check the source and switch generations, deadline, permissions, window and
reservation again at the driver boundary before each write. Keep network I/O
outside database locks. A stop or clear before authorization prevents that write. A command
already dispatched cannot be recalled: stop at the next safe boundary,
record possible partial change and require inspection. Never report it as
an untouched device.

## Evidence, recovery and storage

Job success means the operation finished, not that the fault cleared.
After success, request a fresh read-only poll or the pinned diagnosis on
the same host and port. Tag verification runs so their findings cannot
propose fixes. Require a sample collected after job completion, matching
identity, the declared healthy result and, for a linked alert, source
confirmation of recovery. An operator resolving the alert is not proof.
For the example, verify the intended profile and an operationally up link.
Retry only the read, at most three times within five minutes. A fresh
negative result at the deadline is `still_failing`; missing, contradictory
or unreadable evidence is `unknown`. Record before/after values from a
bounded safe vocabulary, timestamps and evidence IDs. Notify the requester
and reviewer of failure or uncertainty. Leave alert resolution to monitoring.
Any further change, including reversal, needs a new review.

Add versioned fix rules, source events, proposals, append-only transitions
and shared control/reservation records in the base schema and a migration.
Each transition records database time, actor, prior and new state, reason,
proposal revision and linked job ID when present. Keep decision comments
masked and audit rule changes, refusals and skipped matches too.
Index due work and enforce uniqueness in Postgres. Keep a durable job origin
marker even if a reference disappears: a missing proposal must fail closed.
Keep scrubbed audit history under job retention; do not prune live work or
deduplication keys while the source can still replay. Existing jobs and
alerts have no implicit authorization. Enable only after every queue worker
understands the guard.

On startup reconcile by proposal and job ID. Resume pending deadlines,
queued checks and unfinished verification, never resubmit a write. Require
runner ownership tokens, heartbeats and cross-server cancellation before
enabling execution: the current startup orphan sweep alone cannot establish
that another server stopped. If a runner disappears after claiming a job,
hold its device reservation and count it against capacity until a scoped
operator confirms it stopped and inspects the outcome. A missing driver,
helper or check before start refuses the job; a missing check after a write
means `unknown`. No fallback to raw commands.

## Implementation order and acceptance

1. **Record sources and controls.** Migrate with the switch off. Capture alert
   generations and diagnosis links transactionally. Demonstrate clear/reopen
   with the same ID, delayed findings, old rows and replay after restart.
2. **Match in preview only.** Add rule validation, typed operation contracts,
   deduplication and limits. Exercise conflicting rules, a burst on two
   servers, spoofed host IDs, malicious port text and a reused index. No job
   or device write is possible in this step.
3. **Add review and audit.** Build the scoped list, detail, decision and
   cancel actions. Cover private sources, a second user outside scope,
   self-approval, stale revisions, simultaneous decisions and expiry.
4. **Connect the queue behind the disabled switch.** Implement runner
   ownership, atomic job creation, start reservations, window and final
   write checks. Exercise a lost response, permission revocation, window
   closure, stop on another server and crashes before and after dispatch.
5. **Verify and release.** Add the read-only recovery checks, result links
   and notices. Walk the lab example through success, continuing fault and
   absent evidence. Confirm stop and re-enable cannot replay a write.
   Allow explicit opt-in only after these checks and the runner safeguards
   are in place.
