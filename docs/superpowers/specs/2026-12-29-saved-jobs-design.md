# Saved jobs: a job kept under a name and launched again in one step

Status: steps 1 to 5 are built (tables, the one launch function, the API, the
Saved Jobs tab and ChatOps presets), with the "Saved jobs" section of
`docs/jobs.md` and the ChatOps guide. The decisions below
were made by the assistant from the existing job launch, retry, credential
and ChatOps preset code. They have not been reviewed by the owner.

Built differently from the text below:

- A ChatOps preset approves one saved-job version. After an edit, an admin
  must review it and recreate the preset. Copied presets keep their original
  launch checks and queue path so old stored specs still work.
- The unique index is on `(owner_id, lower(name))` for saved jobs that have an
  owner only. With `COALESCE(owner_id, 0)`, deleting two users who each own a
  saved job of the same name would fail on the index when their rows lose
  their owner. Names of saved jobs without an owner are checked when one is
  created or edited.
- Stored inputs are the values as a launch request sends them (a host or
  group as its id, a secret as its name), so every launch checks them again.
- A missing or unfit input at launch is the launch's own `422` per field, not
  a `409`.
- A saved job whose target group was deleted has no readable target, so a
  user limited to some inventory groups no longer sees it; its owner needs an
  admin, or an unrestricted account, to repair it.
- **Save Job** in the job window opens a short dialog (name, description,
  ask at launch, sharing) and sends `from_job_id`; the server copies the rest
  from the job. It does not open the whole form filled from the job.
- **Launch** on a row opens the dialog for a saved job in commit mode too;
  the dialog's **Run and commit** asks for the confirmation.
- The access group list is admin only (`/api/admin/access-groups`), so only
  an admin picks the groups a saved job is shared with. Another owner keeps
  the groups already on it, or changes to private or everyone.
- The page has no control for an admin to give a saved job a new owner
  (`owner_id` in `PUT`); that stays API only.
- **Copy** on a row: the form filled from a saved job, saved as a new,
  private one of the person copying.

## Why

Launching a job means filling in the same form every time: the task, the
targets, the credential, the instruction set, the task inputs and the priority.
The only way to repeat a job today is **Retry** or **Run Live** on an old job,
which works only for the person who launched it and only until job retention
deletes the job (30 days by default). The ChatOps job presets keep a job under
a name, but only an admin can make one, only chat can launch it, and it copies
the credential of whoever ran the original job, so it works for that one person.

A saved job keeps the whole launch form under a name. Its owner, or the people
it is shared with, launch it again with one click.

## The name

The feature is called **saved job** everywhere: **Saved Jobs** in the UI,
`saved_jobs` in tables and Python, `/api/saved-jobs` in routes, `savedJobs` in
the frontend.

- Not "job template" or any name with "template": in the code a `template` is an
  instruction set (table `templates`, feature `templates`, `template_id` on a
  job, the Delegator > Instructions tab). A second kind of template next to it
  would be misread in code, in the API and in the docs.
- Not "preset": ChatOps already has job presets, which stay a separate thing
  (see [ChatOps job presets](#chatops-job-presets)).

Add the name to "UI names and code names" in `agent-index/conventions.md` when
the first step lands.

## What a saved job holds

| Field | Stored as | Notes |
|---|---|---|
| Name | `name` | 1 to 80 characters, the rule of the preset names (`_PRESET_NAME_RE` in `netcontrol/routes/chatops.py`, moved to a shared place). Unique per owner, case-insensitive. Not unique across owners: a global rule would tell a user that someone's private saved job exists. Lists show the owner next to the name. |
| Description | `description` | Free text, at most 500 characters. |
| Task | `playbook_id`, with `playbook_name` and `playbook_filename` kept as text | The text copies say what was lost when the task is deleted. |
| Targets | exactly one of `inventory_group_id`, `host_ids` (JSON list), `dynamic_group_id`; plus optional `ad_hoc_ips` (JSON list) | The same four forms a job has. A group or dynamic group is stored as the group, so each launch runs on its hosts as they are then. |
| Instruction set | `template_id`, with `template_name` kept as text | Optional, as on a job. No text is pinned: a launch runs the instruction set as it is at that moment, and the new job pins it as every job does (`template_sha256`). |
| Inputs | `parameters` (JSON) | Coerced against the task's input schema at save. A secret input stores the reference only, as a job does. |
| Priority | `priority` | 0 to 4, default 2. |
| Mode | `commit_mode` (0 or 1) | The mode a one-click launch uses. Default 0, a dry run. |
| Fields the launcher may change | `prompt_json` | See the next section. |
| Sharing | `visibility` and the table `saved_job_access_groups` | See [Who may see, use and edit](#who-may-see-use-and-edit). |
| Credential | not on the saved job | See [Credentials](#credentials). |

Not saved: **Depends On**. It names job numbers, which mean nothing a week
later; Retry does not copy it either.

## Fields the launcher may change

`prompt_json` is `{"targets": bool, "template": bool, "priority": bool,
"inputs": ["name", ...]}`. Everything is off by default, which is what makes a
launch one step. A field that is on is shown in the launch dialog, filled in
with the saved value. `inputs` names single task inputs, so a saved job can
ask for one value (a VLAN number) and keep the rest.

| Field | Launcher may change it |
|---|---|
| Name, description, task, sharing, the list of changeable fields | Never. That is an edit. |
| Targets | When `targets` is on. |
| Instruction set | When `template` is on. |
| Priority | When `priority` is on. |
| A task input | When its name is in `inputs`. |
| Mode (dry run or commit) | Always. `commit_mode` on the saved job is only the default. |
| Credential | Always their own choice, never anyone else's (see Credentials). |

A launch that sends a value for a field that is off is refused with `422` and
the field named. It is never silently ignored.

Decision: the locks keep a saved job what its name says. They are not a
permission. Anyone who may launch a saved job could build the same job, or a
different one, in **+ Launch Job**, so the protection is the launch checks,
which all run for the launcher (see [Launching](#launching)). Reason for
"mode is always the launcher's choice": a dry run is always the safer of the
two, and **Run Live** on the finished dry run would get around a lock anyway.
The task's commit permission decides who may commit, as today.

## Credentials

Personal credentials belong to one user (`require_credential_access` in
`netcontrol/routes/shared.py`: strictly per owner, admins included). A job
stores the launcher's `credential_id`, and the queue checks it against the
stored launcher again before it signs in. A saved job must not weaken this.

Decision: **a saved job never holds a credential.** Each user's choice is kept
apart from the saved job, per user:

| Table | Columns |
|---|---|
| `saved_job_credentials` | `saved_job_id` (cascade), `user_id` (cascade), `credential_id` (cascade), `updated_at`; primary key `(saved_job_id, user_id)` |

When creating a saved job from `from_job_id`, Plexus remembers the original
job's credential for the creator only if they own it and omit `credential_id`.
An admin who saves another user's job without choosing a credential of their
own has no remembered credential for the new saved job.

At a launch the credential is the first of these that exists:

1. `credential_id` in the launch request. It must pass
   `require_credential_access` for the caller, so it is the caller's own.
2. The caller's row in `saved_job_credentials`.
3. The **Default Credential**, when the caller owns it (the existing rule).

With none of them the launch answers `422` with the field `credential_id`
("Choose one of your credentials for this saved job"), and the page opens the
launch dialog with the credential list. The choice is remembered
(`remember_credential`, default true), so the same user's next launch is one
step. The person who creates a saved job gets their row written at save.

What this gives:

- A shared saved job signs in as whoever launches it, with a credential that
  person owns. Nobody's password is used on another user's behalf, and the
  audit trail of credential use (`credential` / `use`) names the real launcher.
- The new job stores the launcher's own `credential_id` and `launched_by`, so
  the queue's second check passes unchanged, and so does the rule on which
  address a personal credential may be sent to (`may_send_credential`).
- The API answers a user only their own remembered credential (`my_credential`:
  id and name). No one, admins included, can read which credential another
  user remembered.
- The server API token has no user row and no remembered credential. It sends
  `credential_id` or uses the default credential, under the token's existing
  rule.

Not in this design: a saved job that signs in with a Plexus service credential
for everyone. Job launch refuses service credentials on purpose
(`allow_service=False`), and a non-admin cannot use one anywhere. Opening that
through saved jobs would change the credential rule, not add a feature, so it
needs the owner's decision and a design of its own.

## Who may see, use and edit

Feature keys: no new one. Reading needs `jobs`; creating, editing, deleting and
launching need `jobs.write`. The router is mounted with `require_auth` and
`require_feature_method('jobs')`, like the job routes.

`visibility` is one of:

| Value | Who may see and use it |
|---|---|
| `private` (default) | The owner, and admins. |
| `groups` | The owner, admins, and members of the access groups in `saved_job_access_groups`. |
| `everyone` | Every user with the `jobs` feature. |

| Table | Columns |
|---|---|
| `saved_job_access_groups` | `saved_job_id` (cascade), `group_id` references `access_groups(id)` (cascade); primary key of both |

Decision: access groups are rows with a foreign key, not a JSON rule like a
task's run rule. Reason: a rule with no role and no group left reads as "open"
(`is_open_rule`). If the last access group of a saved job is deleted, the saved
job must fall back to its owner and admins, not open to everyone. With rows,
`groups` and no rows means nobody else.

Rules:

- **See and use are one right.** A user who sees a saved job may launch it, if
  they hold `jobs.write` and pass the launch checks. There is no "view only"
  share.
- **Object scope.** A user with a restricted object scope sees a saved job only
  when every stored target is readable: the inventory group, or every stored
  host (an unknown host fails), and no ad-hoc address. This is the rule of
  `job_visible` in `netcontrol/routes/jobs.py`; make it take a target spec so
  both use one function. One difference: a saved job on a dynamic group is
  visible to everyone it is shared with, because the group is resolved inside
  the launcher's own scope at launch. Out of scope answers the unknown-id `404`.
- **Edit and delete:** the owner or an admin. Sharing is part of the edit, so an
  owner may share their own saved job without an admin. Reason: sharing lends
  nothing. No credential travels with it, and each launcher passes the task's
  run and commit rules, the object scope and the secret rules themselves.
- **Saving checks the saver.** Create and edit run the launch checks that do
  not depend on a credential, for the person saving: the task's run rule, write
  access to every target, input validation, host and group inputs in scope, and
  `require_usable_secret_references` for secret inputs. A saved job its own
  author could not launch is refused.
- **Owner gone.** `owner_id` references `users(id)` with `ON DELETE SET NULL`;
  `owner_name` keeps the user name as text. A saved job without an owner, or
  whose owner is disabled, stays as shared as it was and only admins can edit
  it. An admin can give it a new owner (`owner_id` in `PUT`, admins only).
- **API token.** Admin-equivalent: sees and edits everything. A saved job it
  creates has no owner and `owner_name` is the token's reserved name.

## Launching

`POST /api/saved-jobs/{id}/launch` builds a `JobLaunch` from the stored fields
plus the allowed changes, and hands it to the function that
`POST /api/jobs/launch` runs. Step 2 moves the body of `launch_job` into that
function. Nothing is checked in a second place, and nothing is skipped:

- the task exists, and an Ansible task needs an admin;
- the task's run rule and, for commit, its commit rule;
- a dry run only when the task supports one;
- write access to every target; ad-hoc addresses only for an unrestricted
  caller; secrets to ad-hoc addresses only for an admin;
- the credential, as in [Credentials](#credentials);
- inputs against the task's schema as it is now;
- every secret reference, against the launcher's **Usable by** rule;
- approval: a task that requires approval gives a job in `pending_approval`.

The new job is an ordinary job, launched by the launcher. It gets one new
column, `jobs.saved_job_id` (`ON DELETE SET NULL`), so the job list and the job
window can say "from saved job *name*". After that the job has no tie to the
saved job: editing or deleting the saved job never changes a job that is
waiting or running. Retry and Run Live work on it as on any job.

On the page:

- **Launch** on a row with no changeable field, a known credential and dry-run
  mode queues the job at once and opens its output.
- With commit mode the existing confirmation comes first.
- With changeable fields, or no credential yet, a short dialog shows only those
  fields, the credential when needed, and the two launch buttons.

**Changed since you looked.** `saved_jobs.version` is a number that goes up by
one on every saved change. The launch request and the edit request both send
the version the page showed. When it differs the answer is `409` ("This saved
job was changed by *user* at *time*. Review it and launch again."), and the
page reloads the saved job. So nobody commits a saved job that someone edited
while their confirmation was open, and two editors cannot overwrite each other.

## When something it points to is gone

The foreign keys are `ON DELETE SET NULL`, with the name kept as text, so a
saved job outlives what it pointed to and can say what is missing. `GET`
answers a `problems` list for each saved job; the list on the page shows
**Needs attention** with the reason. A launch with a problem answers `409` and
names the field. An edit clears it.

| Gone or changed | What the saved job does |
|---|---|
| Task deleted | `playbook_id` becomes null. When a task with the stored `playbook_filename` exists (a built-in Python task comes back the next time the task list loads), the saved job is linked to it again on the next read. Otherwise: "Its task *name* was deleted", no launch until an editor picks a task. |
| Task inputs changed | Checked at launch against the schema as it is now. Stored inputs the schema no longer has are dropped; a missing required input or a value that no longer fits is a problem, with the usual message per field. When that input is one the launcher may change, the launcher can fill it in and launch. |
| Instruction set deleted | `template_id` becomes null. The saved job is never run without the instruction set it had: "Its instruction set *name* was deleted". A variant of the same name for another vendor does not count. |
| Instruction set edited | No problem. The launch uses the new text. The launch dialog shows when the instruction set last changed. |
| Inventory group or dynamic group deleted | The id becomes null: "Its target group *name* was deleted". |
| A stored host deleted | Found at read and at launch (`get_hosts_by_ids` returns fewer): "*n* of its hosts no longer exist". No launch on the hosts that are left: a job that quietly runs on fewer devices than its name says is worse than one that asks. |
| Target group now empty, or the dynamic group matches nothing | The launch answers the existing `400`. Not stored as a problem; it can be true again tomorrow. |
| A target is out of the launcher's scope, or not writable | Not visible, or `403` at launch, as for a job. |
| The launcher's credential deleted | Their `saved_job_credentials` row goes with it (cascade). The next launch asks them to choose. Other users are not affected. |
| Credential cannot be decrypted | The existing `400` "Credential check failed". |
| An access group it is shared with deleted | Its row goes (cascade). With no rows left the saved job is back to its owner and admins. |
| A secret variable deleted or its rule tightened | The launch is refused with the existing message, which names no secret. |

When the broken field is one the launcher may change (`targets`, `template`),
the launcher can supply a new value in the dialog and launch; the saved job
itself stays broken until an editor fixes it.

The credential delete dialog (`netcontrol/routes/credentials.py`, "Where a
credential is used") gains a kind `saved_jobs` under **Kept, without this
credential**: the number of saved jobs that remember it for its owner.

## ChatOps job presets

A preset stays what it is: the admin's allowlist of what chat may launch, with
its own commit switch and its own confirmation. Saving a job and approving it
for chat are two decisions, so the two are not merged and presets are not
renamed.

What changes, in the last backend step:

- A preset can point at a saved job instead of copying a job:
  `chatops_job_presets.saved_job_id` (`ON DELETE SET NULL`). The preset form
  offers **Saved job** next to **Job number**.
- `/plexus run <name>` on such a preset goes through the saved-job launch
  function as the chat user, with no changed fields and the preset's commit
  switch. The chat user needs the right to use the saved job; without it the
  answer is the same as for a preset that does not exist.
- The credential is the chat user's own remembered one. This removes today's
  limit that a preset works only for the person whose job was copied. A chat
  user with no credential for it yet is told to launch the saved job once from
  the Plexus page.
- A preset whose saved job was deleted answers "The preset's saved job no
  longer exists", and the preset list marks it.
- Presets made by copying a job keep their stored `spec` and work as before.
  No data is converted.
- `_launch` in `netcontrol/chatops/commands.py` repeats part of the launch
  checks today. It moves onto the shared launch function too.

## Tables

All three tables are new. Following `routes/migrations/CLAUDE.md` they go in
`routes/database.py` `SCHEMA` and in one migration; the two new columns on
existing tables go in `SCHEMA` and in the migration as
`ADD COLUMN IF NOT EXISTS`, with the constraint added by name. The next free
migration number is `0261` (the latest is `0260_software_alert_confidence.py`);
take the next free one when the step is built.

| Table | Columns | Why |
|---|---|---|
| `saved_jobs` | `id`, `name`, `description`, `owner_id` (users, set null), `owner_name`, `visibility`, `playbook_id` (set null), `playbook_name`, `playbook_filename`, `inventory_group_id` (set null), `target_name`, `dynamic_group_id` (set null), `host_ids`, `ad_hoc_ips`, `template_id` (set null), `template_name`, `parameters`, `priority`, `commit_mode`, `prompt_json`, `version`, `created_at`, `updated_at`, `updated_by`, `last_launched_at`; unique index on `(COALESCE(owner_id, 0), lower(name))` | One row per saved job. |
| `saved_job_access_groups` | `saved_job_id`, `group_id` | Sharing with access groups. |
| `saved_job_credentials` | `saved_job_id`, `user_id`, `credential_id`, `updated_at` | Each user's own credential choice. |

| Existing table | New column |
|---|---|
| `jobs` | `saved_job_id` references `saved_jobs(id)` `ON DELETE SET NULL` |
| `chatops_job_presets` | `saved_job_id` references `saved_jobs(id)` `ON DELETE SET NULL` (migration only, under the `migration-column-in-schema` allowance: that table is created by migration `0105`) |

Queries live in a new `routes/db/saved_jobs.py`, reached through
`routes/database.py` as `db.<fn>`. The list query filters visibility and scope
in SQL, as `job_scope_condition` does for jobs.

## Routes

New router `netcontrol/routes/saved_jobs.py`. `GET` needs `jobs`, the rest
`jobs.write`.

| Route | Who | What |
|---|---|---|
| `GET /api/saved-jobs` | may see | The visible saved jobs: fields, `owner_name`, `can_edit`, `problems`, `my_credential`, `last_launched_at`. |
| `GET /api/saved-jobs/{id}` | may see | One saved job, with the task's input schema for the launch dialog. |
| `POST /api/saved-jobs` | `jobs.write` | Create from fields, or from `from_job_id`: a copy of a job through `job_clone_spec`, for the job's launcher or an admin (the rule of Retry). |
| `PUT /api/saved-jobs/{id}` | owner or admin | Edit; sends `version`. `owner_id` only from an admin. |
| `DELETE /api/saved-jobs/{id}` | owner or admin | Delete. Jobs and presets that came from it keep running and lose the link. |
| `POST /api/saved-jobs/{id}/launch` | may use | `{version, commit?, credential_id?, remember_credential?, targets?, template_id?, priority?, inputs?}`; answers `{job_id, status, saved_job_id}` like a launch. |
| `PUT /api/saved-jobs/{id}/credential` | may use | Set or clear the caller's own remembered credential. |

Every handler checks the caller's right to that saved job, lists are filtered
on the server, and tests with a second user prove both (`AGENTS.md`). Audit:
category `jobs`, actions `saved_job.create`, `saved_job.update`,
`saved_job.delete`; a launch is the existing `job.launch` with
`saved_job='<name>'` in its detail.

## Pages

- **Change > Delegator > Saved Jobs**: a new tab after **Assignments**, path
  `/saved-jobs`, feature `jobs` (`pages/Jobs/Jobs.tsx` `TABS`). A list with
  name, owner, task, targets, mode, sharing, last launch and **Needs
  attention**; row actions **Launch**, **Edit**, **Delete**; **+ New Saved Job**.
  In both interfaces (`agent-index/frontend/new-ui.md` and its checklist).
- **Saved job form** (`SavedJobFormModal.tsx`): the launch form's fields, built
  from the same parts (`HostTargetPicker`, `JobInputsForm`,
  `RunCredentialField`), plus name, description, sharing and a "may be changed
  at launch" tick per field.
- **Launch dialog** (`SavedJobLaunchModal.tsx`): only the changeable fields and
  the credential when needed.
- **Job window** (`JobOutputModal.tsx`): **Save Job** on any job the viewer may
  retry, which opens the form filled from that job; and a "from saved job" line.
- **Assignments list**: a badge with the saved job's name on jobs that came
  from one.
- **Settings > ChatOps > Job presets** (`ChatOpsPresets.tsx`): the saved job
  picker.
- API hooks in `src/api/savedJobs.ts`.

## Cases the design must hold in

| Case | What happens |
|---|---|
| The server restarts during a launch | A launch is one insert of a job row; the remembered credential and `last_launched_at` are written after it. A restart between them leaves a queued job that runs at the next start (`reap_and_resume_jobs`) and at worst a credential that is asked for once more. A saved job has no half-made state. |
| A user changes a saved job and confirms | `version` goes up. Kept through every edit: the id, the owner, every user's remembered credential, the access group rows, and the link from earlier jobs. Changing the task re-checks the inputs against the new schema before the save is accepted. |
| One user edits while another has the launch confirmation open | The launcher gets `409` and the new content, then confirms again. |
| The owner deletes or un-shares it while another user launches | `404` for the launcher. A job they already queued from it runs to its end. |
| Two people edit at once (owner and an admin) | The second save gets `409`. |
| A user never finishes the launch dialog | Nothing is stored until **Launch**; the saved job is unchanged. |
| A shared user's access group, role or scope changes | Checked on every read and launch. A queued job is checked again against its launcher when it starts, as today. |
| Ansible is not installed on the server | The launch answers the existing `400`. The saved job is still listed. |
| Data from before this feature | Jobs have `saved_job_id` null. ChatOps presets with a copied `spec` run as before. The migration only adds, and can run twice. |

## Steps

Each step is one change that passes CI on its own.

1. **Tables and queries.** `SCHEMA`, the migration, `routes/db/saved_jobs.py`
   (create, read, list with visibility and scope, update with the version
   check, delete, access group rows, remembered credential). Tests for the
   queries and `tests/test_schema_index_order.py`.
2. **One launch function.** Move the body of `launch_job` into a function that
   takes the caller and a launch spec; `POST /api/jobs/launch` calls it. Make
   the target rule of `job_visible` usable for a spec. Add `jobs.saved_job_id`
   to `create_job`. No behaviour change; the existing launch tests must pass
   untouched.
3. **Saved job API.** The router, the visibility and edit rules, the
   credential order, `problems`, the `409` on a stale version, audit, the
   `saved_jobs` kind in the credential delete dialog. Tests with a second user,
   a scoped user and a deleted task, instruction set, group, host, credential
   and access group. Test that an admin can save another user's job via
   `from_job_id` without supplying `credential_id` and that the admin then
   sees `my_credential: null` on the new saved job.
4. **Saved Jobs tab.** The list, form and launch dialog; **Save Job** in the
   job window; the badge in the job list. Frontend tests next to the files.
5. **ChatOps presets.** The `saved_job_id` column, the picker, `run` through
   the shared launch function, the new chat answers.
6. **Docs.** A "Saved jobs" section in `docs/jobs.md` (with the "Who can do
   what" rows and the API list), `docs/api-reference.md`, `docs/chatops.md`,
   `docs/core-concepts.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`,
   `agent-index/backend/jobs-and-playbooks.md` and the conventions entry. Each
   earlier step updates the docs it makes wrong; this step is the user guide.

## Not in this design

- Schedules. Jobs still start only when someone launches them.
- A shared service credential for saved jobs (see Credentials).
- Chains of saved jobs. **Depends On** stays a per-launch choice.
- A "view only" share, and letting anyone but the owner or an admin edit.
