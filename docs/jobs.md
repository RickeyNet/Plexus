# Running jobs

A job runs one automation task against a set of devices and records what
happened. You use jobs for audits, configuration pushes and fixes. Every job
can run first as a dry run, which shows what the task would do without
changing the devices, and then live.

The terms used here (playbook, template, credential, job) are defined in
[Core concepts](core-concepts.md). How to write a playbook is in
[Writing playbooks](writing-playbooks.md). This guide shows how to manage
them and run them from the UI.

## Where it is

Open **Change > Delegator**. The page has eight tabs. The UI uses its own
names for the core objects:

| Tab | What it holds | Core concept | Feature you need |
|---|---|---|---|
| **Assignments** | Jobs: launch, watch and history | Job | `jobs` |
| **Saved Jobs** | Jobs kept under a name, to launch again ([Saved jobs](#saved-jobs)) | Job | `jobs` |
| **Schedules** | Saved jobs that run once or on a calendar ([Schedules](#schedules)) | Job | `jobs` |
| **Approvals** | Jobs and workflow steps waiting for your approval | Job or workflow step | `jobs.approve` |
| **Show Commands** | Read-only show commands run on devices ([Show commands](command-runner.md)) | - | `jobs` |
| **Diagnosis** | Runbooks of read-only checks that look for the cause of a problem ([Diagnosis runbooks](diagnosis-runbooks.md)) | - | `jobs` |
| **Tasks** | Python and Ansible automation scripts | Playbook | `playbooks` |
| **Instructions** | Blocks of CLI commands a task pushes | Template | `templates` |

Device credentials and secret variables (core concept: Credential, feature
`credentials`) are under **Settings > Authentication**. A user who is not an
admin but holds `credentials` sees only those two sections there.

You only see the tabs whose feature you have. Before you launch a job you
need:

- at least one task on the **Tasks** tab,
- a credential of your own under **Settings > Authentication > Device
  Credentials**, or a **Default Credential** set under
  **Settings > Authentication**,
- the target devices in the inventory, or their IP addresses,
- an instruction set, if the task pushes one.

## Managing tasks

On the **Tasks** tab, an admin chooses **+ New Task**. Creating and deleting
tasks, and changing a task's code or filename, are admin only: a Python task
runs inside the Plexus server and an Ansible task on the Plexus host. A user
with the `playbooks` Modify permission can edit a task's name, description,
tags and run inputs. Plexus never saves a task over the file of a built-in
task or of another task; save a changed copy under a new filename.

| Field | Meaning |
|---|---|
| Type | **Python (Netmiko)** or **Ansible (YAML)**. It cannot be changed after the task is created. |
| Environment | Ansible only. An admin sets the [default environment](#choosing-an-ansible-environment) for the task. |
| Name | The name shown in lists and in the launch dialog. |
| Filename | Letters, digits, `_` and `-`. Plexus adds `.py` (Python) or `.yml` (Ansible). |
| Description | Free text. |
| Tags (comma-separated) | Labels you can search on. |
| Python Code / Ansible YAML | The script, in a code editor. A new task starts from an example. |
| Run inputs | The typed fields the launch dialog asks for. See [Run inputs](#run-inputs). |
| Who may run / Who may commit changes | Admins only. See [Run and commit permissions](#run-and-commit-permissions). |
| Require approval before jobs run | Admins only to change. See [Approvals](#approvals). |

Choose **Create**. Use **Edit** to change a task and the delete button to
remove it. The search box filters by name, description, filename and tag.

An Ansible task can use the modules built into Ansible and the collections
the Plexus image holds. Nothing is downloaded when a job runs. See
[Ansible collections in the image](#ansible-collections-in-the-image).

### Run inputs

A task can declare inputs: typed fields the launch dialog shows, checks and
passes to the run. Choose **Add field** under **Run inputs** and fill in:

| Setting | Meaning |
|---|---|
| Name | The variable name the task reads: letters, digits and `_`, starting with a letter or `_`. |
| Label | The text shown next to the field. Defaults to the name. |
| Type | One of the types below. |
| Help text | A line shown under the field. |
| Default | The value used when the field is left empty. Not available for host and group fields. |
| Choices | Choice and multiple choice fields: the allowed values, comma-separated. |
| Min / Max | Whole numbers: the value. One-line and multi-line text: the length. Multiple choice and lists: the number of items. |
| Pattern | One-line and multi-line text: a regular expression the whole value must match, checked by the server only. Patterns run on RE2, so they match in linear time; lookarounds and backreferences are refused. |
| Required | The field must have a value (or a default). |

| Type | Control | The task receives |
|---|---|---|
| Text (one line) | Text box, at most 1000 characters | The text, trimmed |
| Text (multi-line) | Text area, at most 20000 characters | The text |
| Whole number | Number box | A number |
| Yes / no | Checkbox | `true` or `false` |
| Choice | List | The chosen value |
| Multiple choice | Checkboxes | A list of the ticked values |
| List (comma-separated) | Text box | A list of the items |
| IP address | Text box, for example `192.0.2.10` | The address |
| Prefix (CIDR) | Text box, for example `192.0.2.0/24` | The prefix |
| Inventory host | List of inventory hosts | `{id, hostname, ip_address, device_type}` |
| Inventory group | List of inventory groups | `{id, name}` |
| Secret variable | List of secret variables (admins), or the name typed | The secret's value, at run time only |

Only **Text (multi-line)** takes a line break. Every other value, and every
item of a list, is refused when it holds a line break, a tab or another
control character: tasks put these values into single command lines, and
a device would read the rest of the value as a command of its own.

Use **Move up**, **Move down** and **Remove field** to arrange the fields.
A field is checked when you leave it, and again by the server when you
launch; a bad value gives a message under the field and the job is not
queued.

A Python task can also declare its inputs in code (`parameters_schema`, see
[Writing playbooks](writing-playbooks.md#run-inputs-and-dry-run)). The built-in
tasks that change devices do: all four declare the two
[device session inputs](#device-sessions-of-the-built-in-tasks), and
**Enable NetFlow Export** its collector settings. These fields show under **Run inputs**
with a note; a change you save there overrides the code, and removing every
field goes back to the code version. A schema saved before a code input
was added does not have it: add the field by hand (same name and type) or
remove every field.

A secret input stores only the reference (`{{secret.NAME}}`) on the job. The
value is decrypted when the job starts and removed from the job log. A
secret reference typed into any other field is refused.

### Device secrets in job output

A job's output holds what the devices answered. A task that shows or pushes
configuration writes SNMP communities, TACACS+ and RADIUS keys, password
hashes and certificates into it. The output is stored as written and read
under the rule for device configuration
([Config Backups](config-backups-and-drift.md#view-compare-and-download)):

- An admin, or a user with `config-backups.write` and write access to every
  target of the job, reads it as written.
- Everyone else, the user who launched the job included, reads it with each
  secret shown as `********`, in the job output window (live and afterwards)
  and from `GET /api/jobs/{id}/events`.
- The ChatOps `job` command shows the last lines masked to everyone, because
  the answer goes to a chat service.

The mask works on configuration syntax, so a line of ordinary text that
reads like a configuration line (the word `password` or `secret` followed by
another word) can show a masked word too. Masking is pattern based and cannot
promise to catch a secret in every syntax.

### Run and commit permissions

By default everyone with the `jobs` feature can run a task and commit its
changes. An admin can limit this on the task form:

- **Who may run**: tick **Every user (role: user)** or one or more access
  groups. Only those users can launch the task at all.
- **Who may commit changes**: the same choices. Users who may run but not
  commit can only launch a dry run. Nothing ticked means the same people who
  may run.

Admins and API token callers are always allowed. The launch dialog greys out
**Run and commit** for a user who may not commit. **Retry** of a live job
and **Run Live** count as a commit. The check is made by the server when the
job is launched; a refused launch answers `403`.

### Approvals

Open **Delegator > Approvals** to see the jobs and workflow steps you can
decide. You need `jobs.approve`, granted through an access group. Admins
always have it.

**Workflow steps** appear in order of deadline, soonest first. Read the
note, check what follows each decision and open the run link for details.
Add an optional comment, choose **Approve** or **Deny** and confirm.
Approval counts as success. Denial or a timeout counts as failure, so it
can start another step, such as a rollback. You cannot decide a step in a
run you started. You also need write access to every device in the run and
membership in one of the step's access groups if it names any.

**Jobs** wait when an admin ticks **Require approval before jobs run**
on a task. Every job
from that task (launched, retried, run live, or started from a ChatOps
preset) then starts in status `pending_approval` instead of `queued`. The
queue never starts it. The task list shows an **Approval required** badge.

The tab lists waiting jobs oldest first, with the task, targets, mode
(dry run or commit), inputs and requester. Type an optional comment and choose:

- **Approve**: the job moves to `queued` and runs like any other job. If its
  instruction set changes after launch, the job is not run (see
  [Launching a job](#launching-a-job)).
- **Deny**: after you confirm, the job ends as `denied` and never runs. The
  requester can **Retry** it, which asks for approval again.

Nobody can approve or deny a job they launched, admins included (the same
four-eyes rule as [deployments](deployments.md)). The server API token is
one requester too: it cannot approve or deny a job that was started with the
token, and such a job needs a signed-in approver. Your own jobs, and jobs
with a target outside your object scope, are not listed. The decision, who
made it, when and the comment are kept on the job, shown in the job window
and written to the job log and the audit log (`job.approved`,
`job.approval_denied`). A job waiting for approval can be cancelled by its
requester or an admin. No notification is sent; check the **Approvals** tab.

## Managing instruction sets

On the **Instructions** tab, choose **+ New Instruction Set** and fill in
**Name**, **Description**, **Vendor** and **Config Content**. **Vendor** is
**Generic (all vendors)** or one platform. Two instruction sets with the same
name and different vendors are variants of one set: a job sends each host the
variant for its platform and falls back to the generic one. See
[Core concepts](core-concepts.md#templates).

Use **Expand** to see a long body and the copy button to copy it. Blank lines
and lines that start with `#` are not sent to devices.

## Managing credentials and secrets

Open **Settings > Authentication**. Device credentials and secret variables
are its **Device Credentials** and **Secret Variables** sections.

**Device Credentials:** choose **+ New Credential** and enter **Name**,
**Username**, **Password** and **Secret (Enable Password)**. If **Secret**
is empty, the password is also used as the enable secret. When you edit a
credential, leave **Password** or **Secret** blank to keep the stored value.
Each field has a **Show** button to check what you typed.

**External reference:** when a secrets provider is set up (HashiCorp Vault,
AWS Secrets Manager or Azure Key Vault), a credential or secret variable can
choose **External reference** instead of **Stored in Plexus** and name the
provider, the path and the key; Plexus reads the value from the store each
time it is used and keeps only the reference. Non-admin users see only the
providers an admin opened to personal credentials. See
[Secrets providers](secrets-providers.md).

**A credential the server cannot read:** stored passwords are encrypted with
the install's key file, `netcontrol.key`. A database moved to another
install without that file (for example from a run from source to Docker
Compose, which keeps its own key in the `plexus-db` volume) holds passwords
the new install cannot decrypt. A launch with such a credential is refused,
and a job already queued with one fails, both with `Credential check failed:
Failed to decrypt credential - the encryption key may have changed`. Edit
the credential and enter the password again, or put the original key file in
place (see [Deployment](../deploy/DEPLOYMENT.md#backups)).

### Deleting a credential

**Delete** first shows where the credential is used, each kind with a
link to the page that owns it:

- **Queued or running jobs** block the delete. The dialog names them and
  offers only **Close**: cancel them on the Jobs page or wait for them to
  finish, then delete the credential.
- **Deleted with it:** configuration backup policies, compliance profile
  assignments and deployments that use it.
- **Kept, without this credential:** finished jobs keep their history and
  lose the credential (a retry then uses the default credential), and git
  sources, sync connections and inventory groups that remember it for
  discovery keep their settings without it. A job schedule that runs with
  it is kept too and is marked as having no credential: edit it and choose
  another.
- **Stops working until you choose another credential:** hosts read through
  the FDM API, lab devices, upgrade campaigns that are not finished, and the
  default or service credential setting.

A credential nothing uses gets the plain question. Records outside the
inventory groups you may see are counted, not named.

**Secret Variables:** choose **+ New Secret** and enter **Name**, **Value**
and **Description (optional)**. An instruction set uses the value with
`{{secret.NAME}}`. The name may use letters, digits, `_` and `-`, starts with
a letter or `_`, and is at most 64 characters. If you paste the full
`{{secret.NAME}}` reference, Plexus keeps only the name. The value is stored
encrypted and never shown again; **Edit** lets you replace it.

### Who may use a secret variable

**Usable by** on the create and edit form limits whose jobs may have the
secret resolved. Tick **Admins only** to keep it to admins, or tick one or
more access groups to add their members; nothing ticked (the default) lets
every user who can run the job use it, and so does **Every user (role:
user)**. The list shows each secret's rule under **Usable by**. The
security check (`GET /api/admin/security-check`) names the secrets with
nothing ticked, so a secret nobody set a rule on is not overlooked; tick
**Every user (role: user)** to keep a secret open on purpose.

- Admins and the server API token may always use every secret.
- A user the rule does not allow gets the same answer as for a secret that
  does not exist: launch, retry and **Run Live** are refused with "a
  secret variable that does not exist or that it may not use", and a
  secret input reads "the secret variable does not exist or this job may
  not use it". Neither names the secret.
- The rule is checked against the person who launched the job again when
  the job leaves the queue (jobs from ChatOps presets and approved jobs
  too). If an admin tightened the rule, or the launcher lost the role or
  access group, since launch, the job fails before it signs in, with the
  same message and no secret name in the job log. The server log names
  the secret for admins.
- A job started with the server API token (launch, retry or **Run Live**
  through the API) is stored as launched by `api-token`, a name no account can
  take. At the queue it counts as the token: an admin for this rule and the
  other queue checks, and it may use the credential stored on the job,
  whoever owns it. Only an admin or the token can read or control it.
- Text that names a secret is checked against the user who saves it too:
  a template or device-type variant, a secret input's default, or a
  group's SNMP discovery profile that references a secret its saver may not
  use is refused (403). A job resolves these for whoever runs it, and an
  admin passes every rule, so the author must be allowed as well. As at
  launch, a name that does not exist reads the same as one the saver may
  not use; admins may name a secret that is yet to be created. Saving a
  playbook's input fields again unchanged, or keeping a group SNMP key as
  stored, is not checked again.
- Admin SNMPv3 profiles that reference a secret variable are admin settings
  and polling is not a user's job: the rule does not apply when they are
  used.

### Secret variables and ad-hoc targets

A job sends the value of every secret variable its instruction set (any
device-type variant) or its secret inputs use to each target. An ad-hoc
address can be any device, including one the person launching the job
controls, so:

- An admin (or the server API token) may send secrets to any target.
- Anyone else may send secrets only to inventory hosts they may change
  whose address an admin set or confirmed. An ad-hoc address counts when
  it is the address of such a host. Any other ad-hoc address is refused
  with `403` and the message names the address. Add the device to the
  inventory (and have an admin confirm its address), drop the secret from
  the instruction set, or ask an admin to run the job.
- An inventory host whose address a non-admin added or changed shows
  **Awaiting admin confirmation** on the Inventory page. A job of a
  non-admin that would send secrets to it fails when it leaves the queue,
  naming the address.
- The check runs at launch, retry and **Run Live**, and again when the job
  leaves the queue: a job whose launcher is no longer an admin, or whose
  address is no longer an inventory host, fails before it signs in.
- The refusal comes before any secret is looked up, so it is the same
  whether the secret exists. A secret that does not exist is reported as
  "a secret variable that does not exist or that it may not use", without
  its name. Admins see the names in the server log.

## Launching a job

1. On the **Assignments** tab, choose **+ Launch Job**.
2. **Task:** pick the task. Ansible tasks show `[Ansible]` after the name.
3. **Select Targets:** tick a group to select all its hosts, or tick single
   hosts. The search box filters groups and hosts by name, address and
   platform. The counter shows how many hosts are selected; **Clear**
   empties the selection.
4. **Ad-Hoc IP Addresses:** add devices that are not in the inventory, one
   per line or separated by commas (for example `192.0.2.50, 198.51.100.7`).
   They run as `cisco_ios`.
5. **Credential (optional):** pick one of your credentials. **None** uses
   the **Default Credential** from **Settings > Authentication**.
6. **Instructions (optional):** pick an instruction set if the task needs
   one. This field is hidden for Ansible tasks.
7. **Task Inputs:** if the task declares [run inputs](#run-inputs), fill
   them in. A `*` marks a required one. A field is checked when you leave it.
8. **Priority:** **Low**, **Below Normal**, **Normal** (default), **High**
   or **Critical**.
9. **Depends On (Job IDs):** optional job numbers, for example `12, 15`.
10. Choose **Run dry-run** to preview the changes, or **Run and commit** to
    make them.

**Run dry-run** is the default (Enter in the form does the same). It runs
Python tasks with `dry_run` set and Ansible tasks with `--check --diff`.
**Run and commit** asks you to confirm first, because the job changes the
devices. A task whose code cannot preview (`supports_dry_run = False`) shows
only **Run and commit**, with a warning. After launch the job output opens.

A job runs only the instruction text it was launched with. When the job is
created (launched, retried, run live, or started from a ChatOps preset) it
stores a fingerprint of its instruction set: the selected body and every
device-type variant of the same name. If anyone changes that text before
the job starts (while it waits in the queue, for a dependency or for
approval), the queue does not run it. The job ends as `failed` with the line
`Not started: template "<name>" was changed after this job was launched.
Launch the job again to run the new text.`, and the next queued job starts.
**Retry** creates a new job that stores the current text. Jobs created
before this check existed run with the text the instruction set holds when
they start.

### Where each device runs

For **Template Configurator** and supported [Ansible plays](remote-pollers.md#ansible-at-a-site),
choose **Run from**. Other tasks run on Central.

| Choice | Where the job runs |
|---|---|
| **Automatic** | The device's assigned poller if it is online, paired for jobs and allows you to use it. Otherwise Central. This is the initial choice in the new job form. |
| **Central** | The central server for every device, regardless of monitoring assignments. |
| **Use assigned pollers** | Require every assigned poller to be ready and allowed. Unassigned devices and devices explicitly set to Central still run centrally. |

Check the list of devices and sites when you choose **Run dry-run** or
**Run and commit**. A site receives your login even for a dry run. A
device setting wins over its group's setting. For example, two devices
can use the group's North poller and one can use Central. They share one
job number, approval, output and result. Open **Assigned devices and sites**
in the job to see the destinations, then **Device outcomes** when it ends.
Central-only jobs show Central for all targets.

An administrator sets up [job access and device keys](remote-pollers.md#running-a-job-at-a-site).
For a split job, select your own credential and verify that every device,
including the central ones, has a key. Automatic keeps using verified keys
and the isolated worker when a pinned device runs centrally. Missing keys,
an unsupported task or a missing secret grant can stop the launch. A
review fixes the device list, including a dynamic group's members. Central
checks your write access again when the queued job starts. If a reviewed
device is missing or no longer writable, the job stops before running.
If a site goes offline after confirmation, work never moves to another site.
Check any **Outcome unknown** on the device before retrying.

## Saved jobs

A saved job keeps a whole launch under a name: the task, the targets, the
instruction set, the task inputs, the priority and the mode. You launch it
again from **Change > Delegator > Saved Jobs** without filling in the launch
form, and you can share it with other users. Seeing the tab needs the `jobs`
feature; everything but reading needs **Modify** (`jobs.write`).

For an Ansible task, leave **Environment** at **Task default** or choose
another [Ansible environment](#choosing-an-ansible-environment) for this saved job.

A saved job holds no credential. Everyone who launches it signs in to the
devices with a credential of their own, and every launch passes the same
checks as [Launching a job](#launching-a-job) for the person who launches it:
the task's run and commit permission, write access to every target, the
secret rules and approval. Sharing a saved job lends nobody a right they do
not have.

### The list

Each row shows the name, a **Dry run** or **Commit** badge for the saved
mode, who it is shared with (**Private**, **Access groups** or **Everyone**),
the task, the targets, the instruction set, the owner and the last launch. A
badge says how many fields it asks for at launch. The search box filters by
name, description, task, owner and target group.

**Needs attention** marks a saved job that cannot be launched as it is, with
the reason under it: its task, its Ansible environment, its instruction set or its target group was
deleted, some of its hosts no longer exist, or a stored input no longer fits
the task's inputs. Its owner or an admin repairs it with **Edit**.
If a deleted task returns, Plexus reconnects it automatically only when
both the task name and the file name match what the job saved.

A user limited to some inventory groups sees a saved job only when they may
read every target stored on it. A saved job on a dynamic group is the
exception: the group is worked out within the launcher's own groups when the
job starts.

### Create, edit, copy and delete

**+ New Saved Job** opens the launch form's fields with these added:

| Field | What it does |
|---|---|
| **Name** | 1 to 80 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit. You cannot have two saved jobs of the same name; two users can each have one. |
| **Description** | Optional, up to 500 characters. |
| **Run on** | **Chosen hosts**, **An inventory group** or **A dynamic group**. A group is saved as the group, so each launch runs on the hosts it has at that moment. **Ad-Hoc IP Addresses** can be added to any of them. |
| **Mode** | **Dry run** (default) or **Commit**: the mode it is saved with. A task with no dry-run mode is always **Commit**. |
| **Run from** | Save a [destination choice](#where-each-device-runs). Existing saved jobs keep **Central**. Choose Central for schedules and chat, which cannot confirm a list of sites. |
| **Ask at launch** | The fields that are asked for at every launch: **Targets**, **Instructions**, **Priority**, and each task input by itself. Nothing is ticked at first. |
| **Shared with** | **Nobody: only you and admins**, **Members of access groups** or **Everyone who can see jobs**. For group sharing, tick one or more access groups by name. You can choose groups you don't belong to. |
| **Credential** | Only when you create or copy: one of your credentials, remembered for your own launches. **Default credential** remembers none. |

Saving runs the launch checks that need no credential for you, so you cannot
save a job you could not launch yourself. **Depends On** is not saved.

To change who can use your saved job, select **Edit** and change the ticks
under **Shared with**. Choose **Nobody: only you and admins** to stop sharing.
Select **Save Changes**. Anyone who loses access can no longer launch the
saved job from Jobs or chat. If the job has a [chat preset](chatops.md#job-presets),
an admin must approve the new version for chat.

If a host you chose disappears from inventory, Plexus stops the save or
launch. Use **Clear** in **Hosts** and select the hosts you want, even if
you also entered ad-hoc addresses. To save a past job with a missing host,
use **+ New Saved Job** to choose fresh targets.

- **Edit** and **Delete** are on a saved job you own, and on every saved job
  for an admin. If someone else saved a change while your form was open, the
  save is refused and names who changed it and when; **Load the new version**
  starts the form again from the saved job as it is now, without your changes.
- **Copy** opens the form filled from a saved job you can see, named
  `Copy of <name>`. The copy is yours and starts private.
- **Delete** asks first. Jobs already launched from the saved job keep
  running and stay in the job list.

### Save a job you ran

The job window has **Save Job** for the user who launched the job, and for
an admin, whatever the job's status: running, waiting or finished. The dialog
asks for a **Name**, an optional **Description**, **Ask at launch** and
**Shared with**. The task, targets, instruction set, inputs, priority and
mode are taken from the job. The job's credential is remembered for you when
it is your own. Open the new saved job with **Edit** on the **Saved Jobs**
tab to change the rest.

### Launch

**Launch** on a row starts the job at once and opens its output when all of
this is true: the saved job asks for no field, its mode is **Dry run**, you
have a credential remembered for it, it does not need attention, and the
task has no **Run from** choice.
Otherwise a dialog opens:

- The fields the saved job keeps fixed are shown as text and cannot be
  changed: the task, and the targets, instruction set, priority and inputs
  that are not asked for.
- Under **Asked at launch** are the fields it leaves open, filled in with
  the saved values. An open input you empty is sent as empty, so the task's
  default applies, not the saved value.
- **Your credential** lists your credentials. The first choice is the one
  you last used for this saved job, or **Default credential** when there is
  none. One you choose is remembered for your next launch of this saved job,
  for you only. Nobody, admins included, sees which credential another user
  chose.
- **Run dry-run** and **Run and commit** work as in the launch form, whatever
  mode the saved job has. **Run and commit** always asks you to confirm.
- **Run from** starts with the saved choice. Changing it here applies to
  this launch only. Each launch reviews the current devices and sites.

If the saved job was changed after the dialog opened, the launch is refused
with who changed it and when, and the dialog shows the saved job as it is
now so that you can review it and launch again. If it was deleted, or is no
longer shared with you, the dialog says so. A saved job that needs attention
cannot be launched until it is repaired, unless the broken field is one it
asks for at launch: then you choose a new value in the dialog.

The new job is an ordinary job, launched by you. Its row in the job list has
a **Saved job** badge and its window a **From saved job** line, both only
when you may see that saved job. Changing or deleting the saved job later
does not change a job that is waiting or running.

## Schedules

A schedule runs a [saved job](#saved-jobs) or a
[workflow](workflows.md#start-a-run-on-a-schedule) once or on a calendar, with
nobody at the keyboard. It runs as the person who made it, with a
credential of theirs. Open **Change > Delegator > Schedules**.

### The schedule list

You see your own schedules. An admin sees everyone's. Each row shows:

- the name, which opens the schedule's page,
- **On** or **Paused**, and **Dry run** or **Commit** as its saved job is,
- the saved job, when it repeats and in which time zone, and the
  **Owner**: the person it runs as,
- **Next run**: the next start, as the clock of the schedule's time zone
  shows it, with the offset from UTC. A paused schedule has none,
- **Last result**: how the latest start ended. It is the status of its job,
  or **Missed**, **Skipped** or **Could not start** when there was no job to
  run,
- **Needs attention** when Plexus paused the schedule, or when something it
  points to is gone. The row says why.

A schedule of a workflow shows **Workflow** and its name in place of the
saved job, and its **Last result** is how the whole run ended.

The search covers the name, the saved job or workflow and the owner. The list refreshes
every 30 seconds.

### Create and edit

**+ New Schedule** needs **Modify** on `jobs`. The dialog asks for:

- **Name.**
- **Saved job or workflow.** One you can see. A saved job that asks for a
  field at launch, or runs on ad-hoc addresses, cannot be scheduled and is
  greyed out: copy it to a saved job that fixes those fields, then schedule
  the copy. Workflows are listed under the saved jobs; see
  [Start a run on a schedule](workflows.md#start-a-run-on-a-schedule) for
  what is different for them.
- **Credential.** One of your own. The one you last used for that saved job
  is filled in.
- **Time zone.** An IANA name such as `America/New_York` or `UTC`. It starts
  as your browser's zone. Every time in the dialog is a clock time in this
  zone.
- **Repeats.** **Once** (a date and a time), **Every hour** (the minute),
  **Every day** (a time), **Every week** (one or more weekdays and a time),
  **Every month** (the day and a time; a month without that day is skipped)
  or **Cron expression** (five fields).
- **This schedule may commit changes to devices.** Shown, and required, when
  the saved job is not a dry run.
- **Notification channels**, optional: who hears how a run ended. See
  [Notices of a scheduled run](#notices-of-a-scheduled-run).

**Show Next Starts** lists the next five starts with the offset from UTC,
and says which times the clock skips or shows twice on a day the clocks
change. Nothing is saved until you select **Create Schedule**.

On save, Plexus makes every check of a launch for you, with that
credential. What it refuses is shown under the field it names.

Only the person who made a schedule can **Edit** it. Saving an edit reviews
the saved job as it is now, so it also clears **Its saved job was changed
after the schedule was reviewed**. A schedule that commits asks for the
commit tick again on every edit. If the schedule was changed while the
dialog was open, the save is refused with who changed it and when.

### Pause, resume, run now and delete

All four need **Modify** on `jobs`.

Pausing, editing or deleting a saved job's schedule cancels any job it
created that is still in the queue or waiting for approval. Resuming the
schedule does not bring that job back. A job already running continues.

- **Pause.** Its owner or an admin. The schedule has no next start until it
  is resumed.
- **Resume.** Its owner only. Plexus makes the launch checks again. The
  next start is the first one after now: starts that passed while it was
  paused do not run.
- **Run Now.** Its owner only. It launches the saved job at once, as you,
  with the schedule's credential, and opens the job's window. A schedule
  that commits asks first. This is an ordinary launch of the saved job: it
  is not listed under the schedule's past runs, and the next start stays as
  it is. If the saved job was changed after the schedule was reviewed, the
  launch is refused: edit the schedule to review it first. It is not
  offered for a schedule of a workflow: start the workflow by hand.
- **Delete.** Its owner or an admin. The schedule never runs again and
  leaves the list.

### A schedule's page and its past runs

Select a schedule's name. Its page (`/job-schedules/<number>`) shows what it
runs, when it repeats, its next five starts, the credential (for its owner
only) and how many notification channels it tells. The same actions are
there.

**Past runs** lists every start that came due, latest first, up to 100:

| Column | What it shows |
|---|---|
| **Scheduled for** | The start, as the clock of the schedule's time zone showed it |
| **Result** | The job's status, or **Missed**, **Skipped** or **Could not start** |
| **What happened** | The reason in words, such as **Its credential was deleted** or **Skipped: the run before it had not ended**. For a missed start after an outage, also the range of earlier starts that were given up with it |
| **Job** | A link that opens the job in **Assignments**, or for a schedule of a workflow the page of the run. **No job** (**No run**) when the start made none. A job or run you may not see, or one that retention removed, has no link |

A start that could not run is listed like any other, so a schedule that
stopped working shows when and why. [What happens when a start comes
due](#api) explains each result.

## Workflows

A workflow runs saved jobs as steps. A link between two steps says what
follows a success, a failure or either, so a failed change can lead to a
rollback, and an approval step waits for a person. Open **Delegator >
Workflows** (`/job-workflows`). You need **View** on `jobs` to read the
workflows shared with you and **Modify** to create or copy one; only its
owner or an admin changes or deletes it.

A run is started by hand with **Start** on the workflow's row, by a
schedule or from chat. The [Workflows guide](workflows.md) covers the three
starts, what each one checks, the notices and who can do what. The list,
the editor, the runs and the page of each run are described here.

### The workflow list

Each row shows the name, who it is shared with, the number of steps, the
owner and when it was last started. **Needs attention** means it cannot be
started as it is; the reason is under the name. **Start** opens the
[start dialog](workflows.md#start-a-run-by-hand). **Edit** opens the editor,
**View** opens it for reading when you may not change the workflow, **Copy**
starts a new workflow of your own from it, and **Delete** removes it. Runs
already started go on.

### The workflow editor

The editor shows the steps as a drawing. A step with nothing before it is at
the top, and every link points down to the step that follows. The kind of a
link is written on it: **on success**, **on failure** or **always**. A job
step has a solid border, an approval step a dashed one.

| To | Do this |
|---|---|
| Add a step | **+ Add Job Step** or **+ Add Approval Step**. The new step is selected and its fields open beside the drawing |
| Change a step | Select it in the drawing. Give it a name; its key (the name used in the API and in runs) follows the name until you type one |
| Say what a job step runs | Choose its **Saved job**. The step runs the saved job as it is stored: its task, devices and mode |
| Choose where a step runs | By default it uses the saved job's **Run from**. Tick **Override saved destination for this step** to choose another. Starting by hand lists the devices for every job step, including **Central** steps. An earlier step can narrow the list but cannot add a destination. Central-only schedules need no interactive review. |
| Join two steps | Select the first step. Under **What follows this step** choose **When** and **Next step**, then **Add Link**. Or choose **Pick in Drawing** and then select the next step in the drawing |
| Change or remove a link | Under **What follows this step**, change the kind in the list or select **Remove** |
| Join after several steps | A step with more than one step before it waits until all of them have ended. **It runs when** says whether one followed link is enough or every link must be followed |
| Wait for a person | In an approval step set the **Time limit**, a note for the approver and, as an admin, the access groups whose members may approve |
| Ask for a value at the start | Add a field under **Inputs asked at the start**. A secret cannot be asked for |
| Pass a value to a step | Under **Inputs** of a job step, choose a workflow input or an output of an earlier step for an input the saved job leaves open |
| Run on some devices only | Under **Devices**, choose the devices an earlier step finished on or failed on |
| Choose who gets [workflow notices](workflows.md#notices) | Open **Notification channels** and tick the channels to tell when a run fails, is cancelled or waits for approval. Untick all of them to stop these notices |

A link that would lead back to a step the run has already passed is not
added. The editor says which two steps would form the circle.

A task's own outputs are offered for a step after the workflow has been
saved with that step. Until then a later step can take the values every job
gives: its status, its job number and its device counts.

**Problems before you save.** A step that cannot be saved is marked in the
drawing with the number of its problems, and the reasons are listed when you
select it: a missing name or saved job at once, and after **Check Workflow**
or **Save** also what the server finds, such as a saved job you may not
launch. Nothing is saved while a step has a problem. A warning, such as two
steps that can change the same devices at the same time, is shown at its step
and asks you to confirm the save.

If Plexus says a step's link conditions are too complex to check, simplify
the success and failure branches that lead to it. If only the check for
simultaneous changes is too complex, Plexus warns you instead. Review which
steps can change the same devices before saving.

**Keyboard.** Every step in the drawing is a button. Tab or the arrow keys
move between the steps in order, Enter or Space selects one, and Escape ends
**Pick in Drawing**. Every other part of the editor is an ordinary field.

**Narrow screens.** The drawing scrolls sideways when it is wider than the
screen. Under it, **Steps in order** lists every step with what follows it in
words.

If someone else saved the workflow while you edited it, your save is refused.
**Load the new version** shows theirs and discards your changes.

### Runs

Under the workflows, **Runs** lists the runs you may see, newest first: the
workflow, how the run ended or that it has not ended, who started it and
when. You see a run you started, and a run of a workflow that is shared with
you when every device of the run is in your scope; an admin sees all.
**Run *n*** opens the page of that run.

A run that ended stays in the list as long as jobs are kept (the job
retention period, 30 days unless an admin changed it), then it is deleted
with its steps. A run that has not ended is never deleted.

### The page of a run

The page (`/job-workflows/runs/<id>`) shows the steps in the order of the
workflow as it was when the run started. It reads the run again every few
seconds until the run has ended, so you do not reload it. A line at the top
says how many steps have ended and which run, wait for approval or are held.

| A step shows | Meaning |
|---|---|
| **Waiting** | Its turn has not come |
| **Running** | Its job waits in the queue or runs |
| **Waiting for approval** | An approval step waits for a person, until the time shown |
| **Passed** | Its job succeeded, or the step was approved |
| **Failed** | Its job failed, or the step was denied or nobody answered in time |
| **Skipped** | The link that leads to it did not fire, or none of its devices was left |
| **Held** | The step could not start or a server restart ended its job; the reason is under its name |
| **Cancelled** | The run was cancelled or its time limit passed before the step started |

**Job #*n* output** on a step opens that job's window with its log. A step
also shows its saved job, how many devices finished, failed and were skipped,
the values it passed on, and for an approval step who decided and their
comment.

The buttons are the ones you may use:

| To do this | Who | Do this |
|---|---|---|
| Stop the run | The person who started it, or an admin, with **Modify** on `jobs` | **Cancel Run**. Its jobs that wait or run are cancelled and no later step starts, a rollback included |
| Go on from a held step | The same | **Try Again**, **Continue as Failed** or **Continue as Succeeded** on the step |
| Answer an approval step | Someone with `jobs.approve` who did not start the run, is in one of the step's access groups when it names any, and may change every device of the run | Type a comment if you want one, then **Approve Step** or **Deny Step** |
| Run a failed run again | The person who started it, or an admin, with **Modify** on `jobs` | **Run Again from This Step** on a failed step |

**Run Again from This Step** is offered on each failed step of a run that
ended as failed. That step and every step after it run again, as the person
who started the run, with the same inputs, devices and credential. The steps
before it keep their results and are not run again. The jobs that already
ran stay in the job list, and the step shows **Attempt 2**. It is the same
run: its page and its number stay. It is not offered for a run that was
cancelled or that its time limit ended. It is refused while another run of
the workflow has not ended and the workflow allows one run at a time.

If someone else acted on the run first, your action is refused with the
reason and the page shows the run as it is now. Someone who only has
**View** sees the steps and the links to the jobs, and no button.

## Watching a job

**View Output** on a job row opens the job window. It shows a **Dry run** or
**Commit** badge, the status, the job's inputs (secret inputs by name only)
and the log. The status follows the job while the window is open: a queued
job shows **Waiting to start**, and the log says whether every job slot is
in use; once the job runs the window shows **Streaming** and the log
streams in. An Ansible task streams too: each play, task and host result
appears as Ansible reports it, not when the playbook has ended, and a job
that fails partway or is cancelled keeps the lines it had. An early log line
states the mode (`DRY-RUN` or `LIVE MODE`). When the job ends a `[Job Complete]` line appears,
with the status the job ended in. For the
stream protocol see [WebSocket usage](websocket-usage.md).

A device that takes long over one step is not silent: every 30 seconds
without a new line, the built-in tasks add
`Still waiting for <device> to answer`, with the time so far. With **Log the
device session** on, that line ends with the device's last output, which
shows what the device is waiting for (see
[Device sessions of the built-in tasks](#device-sessions-of-the-built-in-tasks)).

### The summary at the end of the log

A Python task's log ends with a summary of its devices:

```
============================================================
Summary: 3 of 4 devices finished, 1 failed. Failed devices:
sw-access-2: Error configuring sw-access-2 (192.0.2.12): Pattern not detected: 'sw-access-2#' in output
```

- The first line counts the devices that finished, the ones that failed and,
  when there are any, the ones the task reported nothing for. It is green
  when every device finished, amber when some did not, and red when none
  did.
- Each failed device follows on a red line of its own with its error, as
  the task logged it further up. A long error is cut to its first line and
  300 characters; several errors of one device are joined with `|` (at most
  three). The full text, with any traceback, is in the log above.
- A device counts as failed when the task logged an error for it, even if
  it went on to finish.
- A task that reports no result for any device (it logs no error for a
  device and no `Finished processing` line) gets no summary. Ansible tasks
  end with Ansible's own play recap instead.

The buttons at the bottom of the window:

| Button | Shown when | What it does |
|---|---|---|
| **Copy Output** | There is output | Copies the log as text. |
| **Cancel Job** | Awaiting approval, queued or running | Stops the job after you confirm. The log ends with `Job cancelled by user`. |
| **Retry** | Failed, partial, cancelled or denied | Starts a new job with the same task, targets, credential, instructions, inputs, priority and mode. A partial job runs again on all its devices, the ones that finished included. Dependencies are not copied. A task that requires approval asks for it again. |
| **Run Live** | A finished dry run | Starts the same new job as **Retry**, but live, after you confirm. |

The job row has **Cancel** and **Retry** buttons too. A job that needed
approval shows an **Approval** block: waiting, or who approved or denied it,
when, and the comment.

## Device sessions of the built-in tasks

**SNMPv3 Configurator**, **Template Configurator**, **VLAN 1 Remediation**
and **Enable NetFlow Export** open one SSH session per device, in the same
way.

**Time.** A device has up to 120 seconds to answer one command or one
configuration push, and up to 300 seconds to save its configuration. These
are limits, not delays: a step ends when the device answers. The connection
itself keeps its limits (10 seconds to connect, 30 for the login).

**A device that answers in a form Plexus does not expect.** Plexus waits for
the device to repeat each command and then to show its prompt. When that
wait ends without a match although the device's last output is a prompt:

- A show command is read once more, up to any prompt (a line that ends in
  `#` or `>`). The log has an amber line that says so.
- A save is done once more without the wait for the repeated command, with
  an amber line.
- A configuration push is never sent a second time, because lines sent
  twice are not safe for every configuration. The device fails, and its
  error line names the input below.

Both inputs below are off by default. Tick them under **Task Inputs** when
you launch the job; **Retry** keeps them as they were.

| Input | What it does |
|---|---|
| **Log the device session** | Adds one line per device to the end of that device's part of the log, **Device session:**, with everything the device sent during the session: banners, prompts, each command as the device repeated it, and the output. A failed login is logged too. A long session keeps its last 256 KB. |
| **Relaxed prompt matching** | Plexus does not wait for the device to repeat each command, in any step of the session. Use it for a device that fails with `Pattern not detected` although it answers, for example because console messages land in the middle of a command. Without that wait, a line the device answers with a question (`[confirm]`) is followed by the next lines at once, so read the template first. |

The session log follows the rules of the job log: it is read under
[Device secrets in job output](#device-secrets-in-job-output), it holds the
configuration lines the task sent, with their keys, and it is deleted with
the job. The login password and the enable secret are replaced by
`********` before the log is stored.

With **Log the device session** on, an error line of these tasks ends with
the device's last output, up to five lines, which shows what the device was
waiting for. Without it the output is held back (it can hold secrets) and
the line says so; the reason for the failure is still on it:

```
Error configuring sw-access-2 (192.0.2.12): Pattern not detected: 'sw-access-2#' in output.
Last output from the device:
copy running-config startup-config
Destination filename [startup-config]?
```

A task of your own gets the two inputs and the same session by using
`run_device_session` (see
[Writing playbooks](writing-playbooks.md#device-sessions)).

## Choosing an Ansible environment

An environment supplies Ansible, its collections and Python packages. Only
admins can select environments or run Ansible tasks. Sharing a saved job
does not grant those rights.

1. In **Delegator > Tasks**, create or edit an Ansible task and choose
   **Environment**. **Built-in** ships with Plexus. New tasks start there,
   and tasks from before the upgrade keep using it. For a task synced from
   Git, choose **Environment** on its row to change only this setting.
2. In **Saved Jobs**, choose **Task default** to follow the task at each
   launch, or select a specific environment, including **Built-in**, to
   override it for just this saved job. To undo the override, edit the saved
   job and select **Task default**.
3. For different pins, have the runner host [approve the image](../deploy/DEPLOYMENT.md#checking-ansible-environments)
   and use **Check** in [Settings > Ansible Environments](ansible-environments.md).
   Each new version needs a successful check. An exact copy of Built-in
   uses the shipped image. All custom choices require an isolated runner,
   even when the server allows Built-in to run in the app.

For isolated runs, Plexus verifies the Built-in image against the selected
version, including for exact copies. An older image left after an upgrade
or a change of image between verification and launch stops the job. Rebuild
the runner image and run **Check** again if its contents do not match.

The job keeps the environment chosen at launch. When it starts, Plexus
records the current version and name in **Assignments** and the job window.
Later edits and deletions leave that record intact. A retry keeps the
environment and takes its current version at the new start.

If a saved override is deleted, **Needs attention** tells you to edit the
saved job. A job still queued for that environment stops before running.
Plexus never substitutes another environment for a missing choice or image.

## Isolated Ansible runs

An Ansible task can run in a container of its own, apart from the Plexus
server. The container holds Ansible, the
[collections](#ansible-collections-in-the-image) and the playbook's own job,
and nothing of Plexus.

**What a playbook can no longer reach.** An isolated run cannot read
Plexus's encryption key or session key, its database address and password,
any other setting of the server, the server's files, or the files of another
run. It is not on the Plexus network, so the database does not answer it, and
two runs cannot talk to each other. It runs as an unprivileged user on a
read-only file system with two folders in memory (`/runner` and `/tmp`).

**What stays the same.** The log fills while the playbook runs, secrets are
masked before a line is stored or shown, a dry run changes nothing, and the
job ends with the same counts and summary. The log's first lines say that the
run is isolated and name the environment.

**What is new.**

| | |
|---|---|
| Cancel | **Cancel** stops the playbook and removes its container. A device session is cut where it is, so a device may be left half changed. |
| Time limit | A run is stopped after 60 minutes. The job fails and says so. |
| Memory | A run may use 1 GiB. A run that needs more is stopped and the job says so. |
| A run that dies | When the container or runner service stops and Plexus receives the failure, the job fails with a line naming the cause. A workflow holds at that step. Nothing is retried. If the server itself stops, a [scheduled run](#schedules) can stay **Running**. Check the devices before starting another run. |
| Clean-up | The run's files live in memory inside its container and go with it. If Docker stops responding, the playbook may keep running until the service can remove its container. The service retries automatically and checks for leftovers on restart. |
| `localhost` tasks | A task that runs on `localhost` runs inside the run's container, not on the Plexus server. |

**Turning it on.** The runs are started by a small service on the Docker
host, `plexus-runner-broker`, which `deploy/bootstrap.sh` or the offline installer installs together
with the image the runs start from. Plexus itself never gets control of
Docker: it can only ask this service to run a playbook. On a server installed
before this existed, run `sudo bash deploy/bootstrap.sh` once and then
`docker compose up -d`, or update from the current offline bundle.

For **Built-in**, `APP_ANSIBLE_ISOLATION` decides what happens when the service
does not answer:

| Value | Service answers | Service does not answer |
|---|---|---|
| `auto` (when unset) | Isolated | The playbook runs inside the Plexus server, as before, with a warning on Compose installs |
| `required` (new bootstrap and offline installs) | Isolated | The job fails and says the playbook was not started |

The limits are the host's, in `state/runner-status/broker.conf` (owned by
root; one `name = value` per line, then
`sudo systemctl restart plexus-runner-broker`): `default_time_seconds`,
`max_time_seconds`, `default_memory_mb`, `max_memory_mb`, `tmpfs_mb`, `pids`,
`cpus`, `max_output_mb` and `max_runs` (8 runs at once).

Not yet part of this: an isolated run can still open connections to any
address the Docker host can reach except other runs and the Plexus network.
Updating from a registry image alone does not install the run image and service.

## Ansible collections in the image

The Built-in environment and the Plexus image use the same collection
versions. Ansible itself carries only its built-in modules
(`ansible.builtin`); the modules and connection plugins for network devices
come in collections. The image holds the collections below at fixed versions,
readable by the user Plexus runs as, so a job starts with no download, also
on a server with no Internet access. A collection that is not in the list is
not fetched when a job runs: a play that names one fails.

| Collection | Version | Used for |
|---|---|---|
| `ansible.netcommon` | 8.8.0 | The SSH command-line connection (`network_cli`) of every network device type, and `cli_command` / `cli_config` |
| `ansible.utils` | 6.1.1 | Needed by `ansible.netcommon` |
| `cisco.ios` | 11.7.1 | Cisco IOS and IOS XE |
| `cisco.nxos` | 13.0.0 | Cisco NX-OS |
| `cisco.iosxr` | 13.0.1 | Cisco IOS XR |
| `cisco.asa` | 6.1.0 | Cisco ASA, and FTD through its ASA-style command line |
| `arista.eos` | 12.3.0 | Arista EOS |
| `junipernetworks.junos` | 11.0.0 | Juniper Junos |
| `vyos.vyos` | 6.2.0 | VyOS |
| `fortinet.fortios` | 2.6.0 | Fortinet FortiOS |
| `arubanetworks.aoscx` | 4.4.0 | Aruba AOS-CX over SSH |
| `dellemc.os10` | 1.1.1 | Dell OS10 |

A build of the image downloads these collections from Ansible Galaxy. When
Galaxy does not answer, the build takes the same releases from the Git
repositories of the collections on `github.com`, at fixed commits
(`requirements-ansible-git.yml`), so an outage of Galaxy does not stop a
build. Either way the build fails when what it installed is not the versions
above.

Plexus builds the inventory of a run from the hosts of the job. The device
type of a host decides the collection and the connection:

| Device type | Collection | Notes |
|---|---|---|
| `cisco_ios` | `cisco.ios` | |
| `cisco_xe` | `cisco.ios` | |
| `cisco_nxos` | `cisco.nxos` | |
| `cisco_nxos_ssh` | `cisco.nxos` | |
| `cisco_xr` | `cisco.iosxr` | |
| `cisco_asa` | `cisco.asa` | The collection has left the Ansible community package; 6.1.0 is its last release there. |
| `cisco_ftd` | `cisco.asa` | As `cisco_asa`. |
| `arista_eos` | `arista.eos` | |
| `juniper_junos` | `junipernetworks.junos` | Over the command line only: see the limits below. The collection has left the Ansible community package; 11.0.0 is its last release there. |
| `vyos` | `vyos.vyos` | |
| `fortinet` | `fortinet.fortios` | Over the HTTPS API only: the play must set the connection, see below. |
| `aruba_aoscx` | `arubanetworks.aoscx` | Over the command line only: see the limits below. |
| `dell_os10` | `dellemc.os10` | The collection left the Ansible community package long ago; 1.1.1 is its last release there. |
| `linux` | built in | Plain SSH and the modules built into Ansible. |
| `linux_ssh` | built in | As `linux`. |
| `hp_comware` | Not supported | The plugin Plexus names (`community.network.comware`) does not exist, and `community.network` is no longer part of the Ansible community package. |
| `hp_procurve` | Not supported | As `hp_comware`: `community.network.procurve` does not exist. |
| `aruba_procurve` | Not supported | As `hp_procurve`. |
| `aruba_osswitch` | Not supported | As `hp_procurve`. |
| `paloalto_panos` | Not supported | The `paloaltonetworks.panos` collection has no SSH plugin for the connection Plexus sets, and its modules need a Python library the image does not include. |

A job with hosts of a device type marked **Not supported** still starts.
Its log first says, once per such device type, that Ansible cannot manage
it from this install and why; those hosts then fail. Use a Python task for
these devices.

Limits:

- A device type that is not in the table gets its own name as the
  `ansible_network_os`, which no collection matches: its hosts fail.
- Every network device type connects over SSH to the command line
  (`ansible.netcommon.network_cli`), with the job credential and, when the
  credential has an enable secret, privilege escalation by `enable`.
- **Junos:** modules that need NETCONF do not work: the image does not
  include its Python library (`ncclient`). Use the command-line modules, for
  example `ansible.netcommon.cli_command` and `ansible.netcommon.cli_config`.
- **Aruba AOS-CX:** set up SSH access on the switch first. The image disables
  the collection's automatic password setup. `arubanetworks.aoscx.aoscx_command`
  and `arubanetworks.aoscx.aoscx_config` use only the configured `network_cli`
  connection. The image does not include `pyaoscx` for REST API modules.
- **FortiOS:** the collection has no SSH plugin, so with the connection
  Plexus sets a task fails with `network os fortinet.fortios.fortios is not
  supported`. Set the HTTPS API connection in the play, which then signs in
  with the job credential (set `ansible_httpapi_validate_certs` to `false`
  for a firewall with a self-signed certificate):

  ```yaml
  - hosts: all
    gather_facts: false
    vars:
      ansible_connection: ansible.netcommon.httpapi
      ansible_httpapi_use_ssl: true
      ansible_httpapi_validate_certs: true
    tasks:
      - name: Read the system status
        fortinet.fortios.fortios_monitor_fact:
          selector: system_status
  ```

- The collections were loaded with the Ansible of the image; nothing has
  been run against a real device of each platform.
- The versions change only with a Plexus update. An install that does not use
  the Plexus image (Plexus run from source) has only the collections its own
  Ansible has.

## Reading the job list

Each row shows the task name, the inventory group, the start (or queue)
time, the status, `DRY RUN` or `COMMIT` for the mode, and who launched it. A priority
badge appears when the priority is not Normal, a `deps:` badge lists
the jobs it waits for, and a **Saved job** badge names the
[saved job](#saved-jobs) it was launched from.

| Status | Colour | Meaning |
|---|---|---|
| `pending_approval` | Amber | Waiting for approval (see [Approvals](#approvals)). It does not run until approved. |
| `queued` | Grey | Waiting for a free slot or for its dependencies. |
| `running` | Blue, with a live dot | Running now. |
| `success` | Green | Finished, and no device failed. |
| `partial` | Amber | A Python task finished on some devices and failed on others. The [summary](#the-summary-at-the-end-of-the-log) at the end of the log names the failed ones. |
| `failed` | Red | A Python task raised an error outside its devices, or devices failed and none finished. An Ansible task failed on any host. Or setup failed: no credential, a missing secret, no hosts. Or a job it depends on did not succeed. |
| `cancelled` | Grey | Stopped by a user. |
| `denied` | Red | Its approval was denied. It never ran. |

When jobs are queued or running, a **Queue** panel above the list shows
running jobs against the limit (for example `2/4 running`) and the queued
jobs with their priority.

When a device failed, the row shows the counts after the status, for example `(3 finished, 1 failed)`. Filters: the search box (task, group, status), the status list, **Dry+Live**
/ **Dry Run only** / **Live only**, and **All time**, **Today**, **Last 7
days** or **Last 30 days**.

## Rules worth knowing

- **Concurrency.** At most 4 jobs run at once. The server setting
  `APP_MAX_CONCURRENT_JOBS` changes this. Waiting jobs start by priority,
  then by queue time.
- **One device failing.** Devices are worked on several at a time (5 by
  default; the server setting `APP_PLAYBOOK_HOST_CONCURRENCY` changes
  this). A device that cannot be reached, refuses the login, stops
  answering or raises an error in the task fails alone: its error is one
  red line in the log with the device's name, and the other devices are
  finished as usual. The job then ends as `partial`, or as `failed` when
  no device finished, and the summary at the end of the log lists the
  failed devices with their errors. A device that failed
  after it began to send commands may hold part of the configuration, not
  saved; the error line says so. Run the job again for that device. For
  the time a device gets to answer, see
  [Device sessions of the built-in tasks](#device-sessions-of-the-built-in-tasks).
- **Dependencies.** A job with **Depends On** waits until every listed job
  has status `success`. While it waits, the jobs behind it in the queue
  start as usual. If one of the listed jobs fails, ends as `partial`, is
  cancelled or is denied, the job can never start: it ends as `failed`, with
  a log line that names that job and its status
  (`Not started, because a job it depends on did not succeed: #118 (failed)`).
  A job that depends on it fails the same way. **Retry** starts it again
  without its dependencies.
- **Credentials are personal.** Each user sees and uses only the
  credentials they created; admins too. The default credential works only
  for the user who owns it.
- **Checks at launch.** Launch fails if no credential is available, if an
  instruction set uses a `{{secret.NAME}}` that does not exist, if an
  ad-hoc address is invalid or reserved (loopback, link-local, multicast,
  broadcast, `0.0.0.0/8`), if a non-admin sends secrets to an ad-hoc
  address (see [Secret variables and ad-hoc
  targets](#secret-variables-and-ad-hoc-targets)), if a run input is not
  valid (or names a host, group or secret that does not exist), if a
  secret's **Usable by** rule does not include you (see [Who may use a
  secret variable](#who-may-use-a-secret-variable)), or if the task's
  permissions refuse you.
- **Secrets in logs.** Secret values (from instruction sets and secret
  inputs) and the job credential's password and enable secret are removed
  from Python and Ansible task output before it is stored, in any letter
  case, together with their base64 (standard and URL-safe, with or
  without `=` padding), URL-encoded, hex and JSON- or backslash-escaped
  forms; each line of a multi-line value is removed on its own. A value
  split across two output events is removed too: an event that ends in the
  first characters of a value has them held back until the next event (or
  the end of the job). Values shorter than 4 characters are not removed
  (masking them would blank common text all over the log). This is best
  effort: a value the device changes in another way (wrapped, hashed, part
  of a longer encoded blob) is not recognized, so do not echo secrets back
  in commands.
- **After a live job.** When a live job ends as `success` or `partial`, Plexus waits 15 seconds and
  re-polls the inventory hosts by SNMP if SNMP discovery is on for their
  group.
- **Server restart.** Starting a server leaves a [scheduled job](#schedules)
  or scheduled workflow step running while its server still reports in.
  Plexus marks other running local jobs **Failed** at startup. It never
  retries an interrupted job automatically.
- **List size.** The list shows the 100 newest jobs. **Load older jobs**
  adds 100 more, up to 200. Search and filters cover only the loaded jobs.
- **Other users' jobs.** Everyone with the `jobs` feature sees all jobs in
  the list, but only the user who launched a job, or an admin, can open its
  output, cancel, retry or run it live.
- **Deleting a task.** A Python task whose file is still installed comes
  back the next time the task list loads.
- **Scheduling.** A job starts when you launch it, or when a
  [schedule](#schedules) of a saved job comes due. Only a saved job can be
  scheduled.
- **Retention.** Finished jobs (`success`, `partial`, `failed`, `cancelled`, `denied`) older
  than the retention period are deleted. The default and minimum is 30
  days. An admin sets it under **Settings > System > Job history**. The
  cleanup runs at startup and every 6 hours.

## Who can do what

| Action | Needs |
|---|---|
| See the job list and job output | `jobs` feature (View), plus `playbooks` to load the task list; the output of a job only for the user who launched it, or an admin |
| Read job output as written, device secrets included | Admin, or `config-backups.write` and write access to every target of the job; everyone else reads it with the secrets masked ([below](#device-secrets-in-job-output)) |
| Launch a Python task, cancel, retry, run live, change a queued job's priority | `jobs` Modify (`jobs.write`) and the task's run permission; for a job, also being the user who launched it, or an admin |
| Commit changes (run live, Run Live, retry a live job) | The task's commit permission |
| See the saved jobs that are yours, shared with one of your access groups or with everyone | `jobs` feature (View); with a limit to some inventory groups, also read access to every stored target |
| Launch a saved job you can see, create one, copy one | `jobs` Modify (`jobs.write`), and everything a normal launch of that job needs |
| Save a job as a saved job | `jobs` Modify (`jobs.write`), and being the user who launched the job, or an admin |
| See your own schedules and their past runs (an admin: everyone's) | `jobs` feature (View) |
| Start a workflow by hand, on a schedule or from chat | See [Workflows: who can do what](workflows.md#who-can-do-what) |
| Create a schedule | `jobs` Modify (`jobs.write`), a credential of your own, and everything a launch of that saved job needs |
| Edit, resume or run a schedule now | `jobs` Modify (`jobs.write`), and being the person who made it |
| Pause or delete a schedule | `jobs` Modify (`jobs.write`), and being the person who made it, or an admin |
| Edit, share (including choosing access groups) or delete a saved job | `jobs` Modify (`jobs.write`), and being its owner, or an admin |
| Launch, retry or run live an Ansible task | Admin (a queued Ansible job whose launcher is not an admin fails when it starts) |
| Set a task's run and commit permissions, and whether it requires approval | Admin |
| Approve or deny jobs (not your own) | `jobs.approve` (admins always); `jobs.write` is not needed |
| Create and delete tasks, change a task's code or filename | Admin |
| Edit a task's name, description, tags and run inputs | `playbooks` Modify (`playbooks.write`) |
| Create, edit and delete instruction sets | `templates` Modify (`templates.write`) |
| Manage your own credentials | `credentials` Modify (`credentials.write`) |
| Manage secret variables | Admin |
| Send secret variables to an ad-hoc address that is not an inventory host you may change, or to a host whose address awaits admin confirmation | Admin |
| Set job retention and the default credential | Admin |

Job actions are written to the audit log under `jobs`. Task, instruction set
and credential changes are written under `config`. See
[Audit log](audit-log.md).

## API

All routes follow the usual session and CSRF rules. The full list is in
[API reference](api-reference.md#jobs).

```
GET    /api/jobs?limit=100            (limit 1 to 200)
GET    /api/jobs/queue
GET    /api/jobs/{id}
GET    /api/jobs/{id}/events          (limit up to 100000)
POST   /api/jobs/launch               (inputs, commit)
POST   /api/jobs/remote/preview       (launch fields and run_from)
POST   /api/jobs/remote/launch        (launch, confirmation, inspected)
POST   /api/jobs/{id}/cancel
POST   /api/jobs/{id}/retry
POST   /api/jobs/{id}/rerun           (same job, live)
GET    /api/jobs/approvals            (jobs.approve)
POST   /api/jobs/{id}/approve         (jobs.approve; {comment?})
POST   /api/jobs/{id}/deny            (jobs.approve; {comment?})
PATCH  /api/jobs/{id}/priority        (queued jobs only)
WS     /ws/jobs/{id}
```

[Saved jobs](#saved-jobs), a job launch kept under a name (reading needs
`jobs`, the rest `jobs.write`):

```
GET    /api/saved-jobs
GET    /api/saved-jobs/sharing-groups     (jobs.write; access group ids and names)
GET    /api/saved-jobs/{id}
POST   /api/saved-jobs                    (fields of a launch, or from_job_id)
PUT    /api/saved-jobs/{id}               (owner or admin; sends version)
DELETE /api/saved-jobs/{id}               (owner or admin)
POST   /api/saved-jobs/{id}/preview       (same fields as launch)
POST   /api/saved-jobs/{id}/launch        (version; commit, credential_id, and the fields it opens)
PUT    /api/saved-jobs/{id}/credential    (your own credential for it)
```

A saved job never holds a credential: everyone who launches it uses a
credential of their own, and passes the same checks as with
`POST /api/jobs/launch`.

Use `run_from: "auto"`, `"central"` or `"assigned"` on a saved job, a
launch or a workflow job step. For routed launches, review first. Send the
returned `confirmation` with the same saved job launch or workflow start
fields (`POST /api/workflows/{id}/preview` then `POST /api/workflows/{id}/start`).
For a direct job, put the reviewed fields in `launch` beside `confirmation`.
The confirmation is valid once for two minutes. The ordinary
`POST /api/jobs/launch` stays central.

Schedules for a saved job (reading needs `jobs`, the rest `jobs.write`):

```
POST   /api/job-schedules/preview         (time_zone, rule; stores nothing)
GET    /api/job-schedules/notification-channels   (the channels a schedule may name)
GET    /api/job-schedules                 (each with last_run)
GET    /api/job-schedules/{id}            (with last_run)
GET    /api/job-schedules/{id}/runs       (its history: each due start and what became of it)
POST   /api/job-schedules                 (saved_job_id and its version, credential_id, time_zone, rule)
PUT    /api/job-schedules/{id}            (creator only; sends revision)
POST   /api/job-schedules/{id}/pause      (creator or admin)
POST   /api/job-schedules/{id}/resume     (creator only; sends revision)
DELETE /api/job-schedules/{id}            (creator or admin)
```

A schedule names a saved job, one of your own credentials, an IANA time
zone and a rule: once, hourly, daily, weekly, monthly or a five-field cron
expression. The times are local clock times in that zone. Each schedule
lists its next five starts with the local time, the offset and UTC. Where
the clock moves forward, a time that does not exist that day does not run;
where it moves back, a time that comes twice runs the first time only.
Choose `UTC` to run every elapsed hour through both changes. A monthly
schedule on day 31 skips the months without one. A rule that could never
run, such as `0 9 31 2 *`, is refused with the reason, and so is a saved
job that asks for a field at launch or runs on ad-hoc addresses.

A schedule belongs to the person who made it and is not shared with the
saved job: only they edit or resume it, and an admin may read, pause or
delete it. See the [API reference](api-reference.md#jobs) for the fields.

A schedule can name a workflow in place of a saved job (`workflow_id` and
`workflow_version`). A due start then makes one workflow run, and the
schedule waits for and reports the result of the whole run. The rules
below hold with the differences listed under
[Start a run on a schedule](workflows.md#start-a-run-on-a-schedule).

When a start comes due, Plexus launches the saved job as the schedule's
creator, with the credential they chose. It is an ordinary job in the
queue, with the same output, approval and cancel controls. Every launch
check is made again for that start, as the creator is then.

- **Once per start.** Plexus looks for due schedules every 15 seconds, by
  the database clock. Two servers that share the database make one job for
  a start between them. A server that is restarted starts nothing twice.
- **Late.** A start that Plexus sees more than five minutes late is
  **Missed** and makes no job. After an outage only the latest start is
  considered. The older ones are listed with it as one missed range.
- **Busy.** While the job of the last run awaits approval, is queued or
  runs, the next start is **Skipped**. So is a start that fell before that
  job ended. Nothing is caught up later.
- **Interrupted runs.** The server running a local scheduled job reports
  every 15 seconds. After 90 seconds without a report, Plexus marks the job
  **Failed** at startup or on the next schedule check. The run closes, the
  chosen channels get a failure notice and the next scheduled start can run.
  An interrupted workflow step puts the workflow on hold for review.
  Check the devices before repeating a change: it may have partly finished.
- **Approval.** A task that needs approval gets a job that waits in
  **Approvals**, one for each start. An approval covers that job only.
- **While waiting.** Before the job leaves the queue, Plexus checks that
  the schedule's creator still has **Modify** on `jobs`, can run the saved
  job and can write to every target. If a check fails or the device list
  has changed, the job fails before it starts. Its log explains why.
- **Start deadline.** A scheduled job must start within one hour of its
  scheduled time. A job still waiting for approval or in the queue then is
  cancelled with **Start deadline passed**, and cannot be approved after.
- **Maintenance windows.** A start of a job that commits changes is
  **Skipped** when a [maintenance window](maintenance-windows.md) blocks
  changes to any of its inventory groups at that moment. It is checked
  again when the job leaves the queue. A dry run is not held back.
- **Account changes.** Disabling the creator's account immediately pauses
  their enabled schedules. After the account is enabled again, the creator
  must review and resume them. Deleting the account permanently archives
  its schedules, including paused ones. Both changes clear the next start
  and keep the run history.
- **Needs your attention.** Plexus pauses the schedule and creates no job
  if the creator loses the right to launch it, the saved job, its task or
  its instruction text changes after review, or the credential is deleted.
  The creator reviews and resumes the schedule.

`GET /api/job-schedules/{id}/runs` lists each start that came due, also the
ones without a job, with the scheduled time, the outcome (`started`,
`missed`, `skipped` or `refused`), the reason, and the job and its status
where there is one. A one-time schedule is paused with the reason
`once_done` after its start. The list and one schedule carry the latest of
these as `last_run`, without the job's number.

#### Notices of a scheduled run

A schedule can tell [notification channels](alert-notification-channels.md)
how each run ended. Its creator names them in `notify_channel_ids` when
creating or editing the schedule; `GET /api/job-schedules/notification-channels`
lists the channels an admin has set up, by id, name and type. A schedule
with no channel sends nothing.

| The run | Notice |
|---------|--------|
| Failed | Always, as critical |
| Partly done (some devices failed) | Always, as a warning |
| Cancelled | Always, as a warning |
| Did not start (missed, skipped, refused, the start deadline passed, the approval was denied, or the queue could not start the job) | Always, as a warning, with the reason |
| Succeeded | Only with `notify_on_success`, as information |

The notice names the schedule and its saved job, the scheduled time, the
result, the devices that failed (the first 20 by name, the rest as a
number) and a link that opens the job's output in **Delegator > Assignments**. Set the
[public base URL](alert-notification-channels.md#public-base-url) to get a
full link. For a start that made no job, the link goes to the saved jobs.

- **No secret.** A notice holds names, fixed wording and numbers. It never
  holds device output, the job's log, its inputs, the credential or an
  error text, and each name is masked like a log line.
- **Once, and retried.** The notice is stored for each channel when the run
  is over, in one step with the mark that it was stored. Two servers, or a
  restart in the middle, store it once. Plexus checks up to 50 runs every
  15 seconds. If it cannot store some notices, it works through the other
  waiting runs before retrying them. The channel then sends each stored
  notice with its own retries, as it does an alert.
- **The channels as they are when the run ends.** A changed choice applies
  to the runs that end after it. A run that was over before a channel was
  chosen is not told later. An edit that leaves `notify_channel_ids` or
  `notify_on_success` out keeps what the schedule had.
- **A channel that was removed or turned off gets nothing**, and the
  schedule lists it under `problems`. The channel's severity floor,
  routing rules and notice templates are for alerts and do not apply. Its
  queue size and rate limit do.
- A webhook body has `event` `jobs.schedule.run` with `schedule_id`,
  `schedule_name`, `saved_job_name`, `run_id`, `job_id`, `result` (`failed`,
  `partial`, `cancelled`, `not_started`, `success`), `reason`,
  `scheduled_for`, `failed_devices`, `failed_device_count` and `job_url`.
  For a schedule of a workflow it also has `workflow_name` and
  `workflow_run_id`, the result is that of the whole run (never `partial`),
  no device is listed and `job_url` leads to the run's page. See
  [Workflows: notices](workflows.md#notices).
  A PagerDuty, ServiceNow, Jira or Opsgenie channel opens an event or
  ticket for each notice and does not close it.

Task inputs and permissions (under the `playbooks` feature):

```
GET    /api/playbooks/{id}/input-schema   (form: schema, supports_dry_run, can_run, can_commit)
PUT    /api/playbooks/{id}/input-schema   {"schema": [...]}; [] goes back to the code schema
PUT    /api/playbooks/{id}/permissions    {"run": {...}, "commit": {...}} (admin only)
```

`POST` and `PUT /api/playbooks[/{id}]` also take `input_schema` and
(admins) `permissions`, and every playbook in `GET /api/playbooks` carries
`input_schema`, `input_schema_source`, `supports_dry_run`, `permissions`,
`can_run` and `can_commit`.

Launch a dry run on two inventory hosts and one ad-hoc address:

```json
POST /api/jobs/launch
{
  "playbook_id": 3,
  "host_ids": [42, 43],
  "ad_hoc_ips": ["192.0.2.50"],
  "credential_id": 5,
  "template_id": 2,
  "commit": false,
  "priority": 3,
  "depends_on": [118],
  "inputs": { "vlan_id": 120, "uplink": "198.51.100.0/24", "snmp_key": "snmp_v3_auth" }
}
```

```json
{ "job_id": 121, "status": "queued" }
```

Give `host_ids`, `ad_hoc_ips` or `inventory_group_id` (a whole group).
`commit` defaults to `false` (a dry run); the older `dry_run` flag still
works and `commit` wins when both are sent. `parameters` is the older name
for `inputs`. `priority` defaults to `2` and is clamped to 0 to 4. Unknown
fields give `422`. Invalid inputs give `422` with one message per field:

```json
{
  "ok": false,
  "error": { "code": "http_error", "message": "Some inputs are not valid." },
  "detail": {
    "message": "Some inputs are not valid.",
    "fields": { "vlan_id": "VLAN must be at most 4094.", "uplink": "Uplink must be a prefix in CIDR form, for example 192.0.2.0/24." }
  }
}
```

A dry run of a task without a dry-run mode gives `422` with a `commit`
field. A caller the task's permissions refuse gets `403`.
