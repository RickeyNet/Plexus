# Running a job from a remote poller

Status: proposed. Today a [remote poller](../../remote-pollers.md) can
receive SNMP and probe credentials, **never an SSH login**. Enabling
monitoring, assigning a host, upgrading either end or saving a job must
not change that. [Jobs](../../jobs.md) still run centrally by default.

Central decides **who may do what to which device**, keeps the queue,
approvals and history, and sends one host's instructions just in time.
The poller opens the SSH connection from the site. If central cannot tell
whether a command ran, the operator sees **Outcome unknown — check the
device before retrying**. A second copy of a configuration change is more
dangerous than a missed run.

## Two choices before anything can leave central

1. In **Settings > Monitoring > Remote pollers**, a signed-in administrator
   verifies the running poller's identity, turns on **Allow jobs** for that
   poller and selects the access groups that may use it. Empty means
   admins only. Show which devices it serves and warn that the machine's
   operator can read device passwords and commands during a run. Confirm
   and audit the change. Turning it off stops job delivery without stopping
   monitoring. New, upgraded and replacement pollers start with jobs off.
2. In **Delegator**, a launcher chooses **Central** (the default) or
   **Use assigned pollers** for this run. Show the actual host list by
   destination, including central, the task, credential label, mode and
   which sites will receive the login. A dry run can still sign in.
   Require explicit confirmation of this plan, separately from any
   approval. Editing a choice invalidates the preview; dismissing it
   creates no job. Never infer consent from **Polled by**.

Start with interactive launches of audited, host-independent built-in
Python tasks, first **Template Configurator**. Allow only installed task
and driver revisions on a server-maintained list, with typed inputs and
an adapter that can run one device in isolation. Reject session recording,
ad-hoc addresses, group-wide logic, uploads, arbitrary code, Ansible and
tasks requiring files or central services in this mode. No fallback to
simulation if the SSH library is missing. Saved definitions, schedules,
workflows, presets and unmodified API clients retain central execution;
they cannot set or inherit this mode in the first release.

### Who can send a job

Use the same server-side planner for preview, confirmation, approval
checks, queue start and each release of work. Check the stored launcher,
not the approver, queue service or poller, against current policy:

- An active named session user at launch, with `jobs` and `jobs.write`,
  allowed to run this task and, for live mode, to commit. Require admin or
  membership in an allowed access group **on every destination poller**.
  No server API token, poller token or unattended identity can opt in.
- Apply `plan_launch`, object scope and typed-input checks to all referenced
  objects. Require write access to every selected host, confirmed device
  addresses and admin-verified SSH host keys for the exact address and
  port. Reject a missing or inaccessible target, never trim the selection.
  Hide unreadable objects as unknown (404); refuse disallowed writes (403).
- Require the launcher's explicitly selected personal credential, checked
  by `require_credential_access` as that user, even for an admin. No shared
  default, service credential or borrowed login. Keep **Usable by** checks
  for every referenced secret and require a separate admin grant for that
  secret to leave central for this poller (empty by default). Apply to
  template variants and secret inputs too. Give a generic refusal.
- Preserve dependencies, priority, run limits and `pending_approval`.
  If required, a different user with `jobs.approve` and scope over all
  targets approves the exact displayed plan. No offers before approval
  and queue admission. Approval grants no credential or output access.

## One job, one decision per host

Resolve inventory selections on central, including group membership, and
deduplicate by host ID. For a dynamic group, preview the launcher's scoped
selection and freeze those IDs rather than expanding it again at start.
Use the **stored** host override (including explicit central), otherwise
the host's own group's assignment, otherwise central. No parent group
inheritance. Read assignments before filtering disabled pollers:
`effective_pollers` can drop one and `plan_pollers` can substitute a
backup. Neither substitution is permission to send a job elsewhere.

For example, a group assigned to **East** has four devices. Two inherit
East, one overrides to **West**, one to **Central**. Show `East 2`,
`West 1`, `Central 1`. East sees only its own two, in separate requests;
West gets one. If West is ineligible, refuse the plan before starting
even the central device. If West disappears after East has begun,
preserve East's results and report West's actual state. This is not an
atomic change across devices.

Bind the server-generated preview to the user and a short expiry. On
confirmation recompute and compare it, then store the following in one
transaction (proposed schema, with base definitions and upgrade migration):

| Record | Durable data on central |
| --- | --- |
| Poller job policy | Off by default, allowed groups, approved client identity, monotonically increasing generation, last job check-in and capabilities. Keep secret export grants by poller and secret ID. |
| Existing job | Execution mode (old rows central), launcher, approved task and template revisions, input references, explicit credential ID, frozen host IDs, plan revision and cancellation request. |
| Host attempt | Unique `(job, host)`, random attempt ID, pinned destination ID and generation or central, approved address, port, key, driver and variant revision, dispatcher epoch, state, deadlines, last event sequence, final outcome and safe reason. Keep historical identity on poller deletion. |

Store references, never expanded commands or decrypted values in the
plan. Compare pinned routing, host identity, mode, task, input and
credential references at dispatch. A reassignment, changed key, changed
template or policy invalidates the affected plan; never silently adopt a
new destination. Additions to a group do not join an existing job. If the
plan fails revalidation before any release, fail the whole job as **Not
started**. After a release, stop issuing pending work on invalidation and
stop affected active attempts. Require a new preview for a new run.

## A separate outbound job channel

Keep `GET /api/poller/v1/work`, monitoring results, the offline buffer
and relay unchanged. The agent must never find a job in cached work.
Run a separate bounded job loop, with its own capacity and heartbeat so
a slow SSH session neither delays monitoring nor proves monitoring alive.

Use outbound HTTPS only, verified central certificate, pinned destination,
no redirects, no lab HTTP exception. Require **both** the enabled poller's
current bearer token and a mutually authenticated TLS client identity on
the job channel. Generate the job key in memory on agent start. Pair by
having the admin compare its public fingerprint with the site console
out of band and authorize a short-lived client certificate for that key.
Token possession alone cannot approve a key. Bind the verified peer key
to the poller ID and generation on every request; never trust a client
header naming a peer. If TLS terminates at a proxy, only accept verified
identity from that trusted terminator over a protected backend connection,
strip incoming identity headers and block direct access. No inbound agent
port. A new process needs pairing again; renew only for the same live key.

Proposed job API under `/api/poller/jobs/v1`, with strict schemas, body
and rate limits and no cookie or general API-token authentication:

1. **Check in / pull.** Report supported protocol versions, task and driver
   revisions, SSH and memory-only execution support, and free slots.
   Central chooses a common supported protocol and exact compatible task
   and driver contract. Missing, stale or unknown capability means **Jobs
   unavailable** with a reason and upgrade advice. A version label alone
   is insufficient. An old agent never requests jobs; an old central
   returning 404 disables the job loop with backoff. Monitoring continues.
2. **Offer.** The active central dispatcher takes one parent queue slot.
   Check all destinations are ready before starting any host. Offer only
   an opaque attempt ID, required capabilities and a short deadline to
   the pinned peer with capacity. Limit outstanding work by poller, job
   and overall host concurrency. No credentials, commands or inventory in
   an offer. A lost offer may be repeated to that same peer until expiry.
   Give waiting hosts a bounded admission deadline too; a poller reporting
   zero slots forever must not hold a running job open indefinitely.
3. **Claim.** A free worker claims the offer. Recheck authorization,
   assignment, generation, versions and deadlines; prepare just this host's
   payload in memory. Under the parent and attempt locks, recheck the
   policy/plan revisions, active dispatcher, cancellation and offer state.
   Register the masking values in the dispatcher before release. Commit
   `offered → issued`, the release audit record and the lease **before**
   returning the payload once with `Cache-Control: no-store`. Competing claims, HTTP
   retries and a lost response never get another copy. Local attempts
   use the same start guard before opening SSH. No device transaction can
   be made atomic with this database write.
4. **Renew / events / finish.** Bind each call to the authenticated peer,
   generation, attempt and parent, never a host supplied by the agent.
   Check current state and expiry under the same locks. Renew replies
   carry **continue** or **stop**. Require a successful first continue
   before SSH. A stopped, expired or superseded worker cannot resume.
   Reject another poller's ID like an unknown ID; audit rejected traffic
   without echoing its contents.

### What crosses the wire and what stays in memory

Central resolves the credential with `device_login` and selects the
device-specific instructions **before** resolving their secret references
and the required typed inputs as the launcher. Send one address, configured
SSH port, trusted host key, device type, task revision, mode, deadline,
selected commands and required inputs, username and password, and enable
secret only if needed. No other variants, secret catalogue, vault access,
database key, reusable central session, source code or group inventory.
Verify the pinned host key in the actual SSH handshake before sending a
password. No trust on first use, alternate port retry or unverified driver.

Use a disposable unprivileged worker per host. Hand off in RAM over a
private pipe, never arguments, environment, a local queue or a temporary
file. Keep poller authentication in the supervisor. Require a read-only
filesystem, no swap/hibernation, core dumps, session logs, debugging traces,
body capture or disk-backed proxy buffering. Fail closed if the execution
profile cannot be enforced. Restrict worker network access to that device
and port. On completion, cancellation, timeout or parent death close SSH,
kill remaining worker processes, clear buffers and exit. Retain only bounded
masked output awaiting acknowledgement in supervisor memory. Process exit
limits exposure; Python cannot guarantee erasure of every memory copy.

## Loss, cancellation and recovery

Use database time for acceptance. On active-server takeover, advance a
durable dispatcher epoch under lock. Require that epoch on every job
transition, including final writes from a former active server. Route
agent traffic to the owning dispatcher; if it loses its in-memory state,
fence it rather than trying to reconstruct secrets from current values.
Proposed defaults: job heartbeat every
5 seconds, stale after 15 seconds, offer valid 30 seconds, renewable
30-second execution lease, hard 15-minute host limit. Renew independently
of output. Each continue grants at most the lesser of lease and remaining
hard limit. Measure locally from **request send** on a monotonic clock with
a safety margin; discard a late reply. Check before every command and use
a supervisor watchdog to terminate even a blocked SSH call. Only the
active central server may issue or renew. A sweeper settles deadlines even
when no agent calls back.

| What happened | What central records and the operator can do |
| --- | --- |
| Offline, never paired, stale or incompatible before start | Refuse preview or fail at queue admission, `failed / not_started`. Show which authorized destination needs attention. No automatic wait for a later maintenance period, central reroute or monitoring failover. |
| Offered but never issued | Expire as **Not started**. No login left central. Other already issued hosts can finish if still authorized. |
| Issued, response lost, agent crashed or link broken | The same live worker can reconnect within its lease. Without renewal it stops. Without a valid final report by expiry mark **Outcome unknown**, even if no start acknowledgement arrived. Never reissue. |
| Disabled, unpaired, replaced, token rotated, key revoked or poller deleted | Fence the old generation in the policy transaction, revoke job access and stop new claims. Cancel unissued attempts; mark unresolved issued ones unknown. Reject old traffic even after re-enable. Re-pair and explicitly enable the replacement for future jobs only. |
| Central restarts or standby takes over | Revalidate queued jobs and preserve pending approvals. Extend `reap_and_resume_jobs` to fence the previous dispatcher before handling running parents: preserve completed attempts, mark unissued ones not started and unresolved issued ones unknown. Do not resume without the in-memory masking state. During graceful drain stop new dispatch, allow bounded completion, then fence leftovers. |
| Report arrives twice, late or out of order | Acknowledge an identical accepted final receipt without side effects. Reject conflicting, expired, superseded or post-terminal updates. No changes to events, counts, notifications or a newer run. Retain receipts with job history; after retention reject unknown attempts. |

**Cancel** requires the owner or an admin, `jobs.write` and write scope
on all targets. Serialize with claim and finish. Before issue, withdraw
offers immediately. For running work, persist **Cancelling**, stop local
workers and return stop on the next job contact instead of immediately
closing the parent stream in `_cancel_job`. Stop before another command,
disconnect, and return a stop acknowledgement. An acknowledged stop is
**Cancelled**, not a rollback. No acknowledgement by lease expiry means
**Outcome unknown**. Keep previously accepted results. If the last finish
won the lock, cancel reports the completed state; if cancel won, reject
later success as a replacement for cancellation. Repeated cancel is harmless.

Central alone closes the parent once every host is terminal. Count by
frozen host ID, never by a log line. Show success, failure, not started,
cancelled and unknown separately. Keep existing parent statuses: explicit
cancel wins (`cancelled` with any uncertainty prominent), otherwise any
unknown means `failed` with `end_reason=interrupted`, none issued means
`failed` with `end_reason=not_started`, all succeeded means `success`, some succeeded means
`partial`, otherwise `failed`. Only success satisfies a dependency.
Finalize counts, completion notice and queue release once. Request normal
monitoring refresh for confirmed live changes through the monitoring
assignment, never a second SSH run.

Retry and **Run Live** create a fresh job with fresh checks, confirmation
and approval. Show the prior outcomes; select only unstarted hosts by
default. For uncertain hosts require inspection of device state and
explicit acknowledgement before another attempt; block overlap while
the previous lease could still be live. No automatic retry on restart.

## Live output without a second route to secrets

The poller sends ordered batches while the job runs. Number events per
attempt. Central accepts the next contiguous sequence, acknowledges
duplicates, requests a missing range and bounds bytes, event counts and
rate. Keep a bounded RAM resend window; on overflow send a numbered gap
marker and show **Output incomplete**. Never block lease renewal on logs.
Use a separate typed terminal result with a final sequence, not a message
such as "Finished processing". Drain through that sequence or mark missing
output before closing. Validate outcome enums and lengths; central supplies
the host label, destination, timestamps and parent event order.

Mask the login, password, enable secret, resolved variables and secret
inputs at the worker **before buffering or sending**. Reuse `SecretScrubber`
with the exact substituted values and encoded forms, independently per
attempt on both ends before merging interleaved hosts. Reject secrets below
the scrubber's four-character minimum for this mode. Hold split matches across
chunks; on gaps or abnormal close discard ambiguous tails and suppress
unsafe text. Use fixed progress codes instead of command echoes, tracebacks
or arbitrary result fields where output cannot be scrubbed reliably.
Pass merged events through the parent's `_JobOutputScrubber` before any
storage or broadcast. No raw payloads in errors, metrics, audits or notices.

Extend the job event writer so a masked batch and its accepted sequence
commit together before acknowledgement and broadcast. On a write failure
retry from the last committed sequence. Flush before one `job_complete`.
Use the existing job history and `/ws/jobs/{job_id}` replay and live
stream. Require a valid session, `jobs`, `job_visible` for the frozen
targets and owner or admin before accepting a socket or reading output.
Retain `_reads_raw_output` and device-config redaction on replay and live
frames; even a raw reader never bypasses secret masking. Recheck on access
changes. A viewer joining, disconnecting or falling behind cannot stall,
restart or cancel work. Reconnect from stored events.

## If a poller is stolen

A stolen monitoring token still exposes that poller's monitoring work
and can falsify its telemetry. It cannot by itself claim jobs. A compromised
**running** job poller can steal current and subsequently issued passwords
and commands until fenced, lie about results, omit output, encode secrets
to evade masking, ignore stop and use its site network access. A lease
expires permission at central, **not** a reusable password or an SSH
session. Treat results as reports, not proof of device state. Prefer
site-specific, short-lived, least-privilege device accounts and network
restrictions. A shared fleet login exposes every device that accepts it.

Disable the poller, revoke its pairing and rotate its token. Audit policy
and assignment changes, launcher, approver, generation, each release time,
host, credential and secret reference IDs, stops and outcomes in restricted
central records. Use the release history to rotate potentially exposed
device and monitoring credentials, end device sessions and independently
verify changes. Rebuild and pair a replacement; never transfer an attempt.

## Implementation steps and exit checks

1. **Policy and pairing.** Add migrations, admin controls, audit, verified
   channel and capabilities. Upgrade old data with jobs off. Demonstrate
   that monitoring-only, token-only, wrong-peer, HTTP and old-version
   clients receive no job data and existing monitoring still works.
2. **Planner and consent.** Add preview, frozen plan and approval display.
   Exercise the East/West split, a second user, changed scope, secret
   grants, changed targets and a disabled primary with an online backup.
   A rejected plan must open zero sessions.
3. **Dispatcher.** Add attempts, admission, transactional issue, lease
   sweeper, active-server fencing and recovery. Race two claims, lose the
   claim response, restart each side and rotate a token mid-run. At most
   one payload leaves central per attempt, never to a replacement.
4. **Runner.** Adapt the shared SSH session helpers and one built-in task
   for pinned keys, configured ports, bounded workers and watchdog stops.
   Check minimal payloads, dry and live behavior, missing dependencies,
   wrong keys, no disk writes and cleanup after forced termination.
5. **Output and control.** Integrate events, replay, cancel, history and
   parent completion. Exercise interleaved split secrets, duplicate and
   missing batches, a late result, slow viewers, cancellation racing finish
   and mixed outcomes. Verify one final status and no raw secret in any sink.
6. **Rollout.** Keep delivery gated through steps 1–5. Document pairing,
   supported tasks, version diagnostics, recovery and revocation. Start
   with one opted-in site and a dry run. Before downgrade stop admission,
   drain or fence attempts and settle parents; never let an older queue
   run a pending remote plan centrally.
