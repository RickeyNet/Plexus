# Compliance

Compliance checks device configurations against rules you define. A
**profile** is a named set of rules, such as "an NTP server is configured"
or "Telnet is not enabled". A **scan** reads a device's running
configuration, tests every rule of a profile against it and stores a
result. Use it to find devices that break your standards and, where a rule
carries fix commands, to correct them.

Meraki organizations are checked through the Dashboard API instead of a
running configuration: see [Meraki compliance](meraki-compliance.md).

## Where it is and what you need

Open **Compliance** in the sidebar. The page has these tabs:

| Tab | What it shows | Feature needed |
|---|---|---|
| **Profiles** | Profiles and their rules | `compliance` |
| **Assignments** | Profiles bound to inventory groups on a schedule | `compliance` |
| **Scan Results** | One row per host scan | `compliance` |
| **Host Status** | The newest result for each host and profile | `compliance` |
| **Meraki** | [Meraki compliance](meraki-compliance.md) | `compliance` |
| **CIS Audit** | The built-in CIS security audit | `reports` |

The buttons **Run Scan**, **New Profile** and **Load Built-in** are at the
top of the page. The **Search…** box filters the list in the current tab.

Before you start you need devices in an inventory group and a credential
that can log in to them over SSH and read the running configuration.

## Create a profile

1. Click **New Profile**.
2. Fill in **Create Compliance Profile**:

   | Field | Meaning |
   |---|---|
   | **Profile Name** | Required and unique. |
   | **Description** | Optional text. |
   | **Severity** | **Low**, **Medium**, **High** or **Critical**. Default Medium. It labels the profile; it does not change how rules are scored. |
   | **Rules (JSON array)** | The rules, written as JSON. See below. |

3. Click **Create**.

To start from ready-made profiles, click **Load Built-in**. It adds 13
profiles: CIS-style IOS hardening for the management, control and data
planes, port security, AAA, routing protocol authentication, encryption,
SNMP, general hygiene, and four Meraki baselines.

**Edit** opens the same form. **Assign** binds the profile to groups (see
below). The delete button removes the profile.

## How a rule is written and matched

Each rule is one JSON object:

```json
[
  { "name": "NTP configured", "type": "must_contain", "pattern": "ntp server" },
  { "name": "No Telnet", "type": "must_not_contain", "pattern": "transport input telnet" },
  { "name": "SSH version 2", "type": "regex_match", "pattern": "^ip ssh version 2$" },
  {
    "name": "Password encryption",
    "type": "must_contain",
    "pattern": "service password-encryption",
    "remediation": ["service password-encryption"]
  }
]
```

| Key | Meaning |
|---|---|
| `name` | Shown in the findings. Fixes are looked up by this name, so keep names unique within a profile. |
| `type` | `must_contain`, `must_not_contain`, `regex_match` or `meraki`. Default `must_contain`. |
| `pattern` | The text or regular expression to look for. |
| `remediation` | Optional. A list of configuration commands that fix a failure. |
| `remediation_description` | Optional. What the commands change, in plain words. Shown before a fix is applied. |
| `remediation_impact` | Optional. What the change does to the device and its traffic: sessions dropped, access that can be lost, ports or processes affected, values to edit. |
| `remediation_risk` | Optional. `low` (no effect on traffic or access), `medium` (changes behaviour other systems may rely on) or `high` (can cut management access or traffic). A high-risk fix asks you to type a confirmation. |
| `remediation_needs_edit` | Optional, `true` or `false`. The commands hold example values or need an interface name, so they must be checked or edited for each device. Commands that hold a documentation address (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `2001:db8::/32`), an `example.com` name or a `<placeholder>` are flagged on their own and cannot be pushed until edited. |

The built-in rules carry all four. A profile loaded before they existed
gets them from the built-in catalogue when it is read (matched by profile
and rule name), so nothing has to be reloaded; **Load Built-in** stores
them.

How each type matches:

| Type | Passes when |
|---|---|
| `must_contain` | At least one configuration line contains the pattern, ignoring case. A line that starts with `no ` does not count, so `no service password-encryption` does not satisfy `service password-encryption`. A pattern that itself starts with `no ` does match such a line. |
| `must_not_contain` | No line matches in the way `must_contain` would. |
| `regex_match` | The regular expression matches the configuration. `^` and `$` match at the start and end of each line. Only the first 2,000,000 characters are searched. |
| `meraki` | Skipped by host scans. Used by [Meraki compliance](meraki-compliance.md). |

Rules worth knowing when you write them:

- Regular expressions use RE2 syntax: no lookarounds and no
  backreferences. A pattern that does not compile is refused when you save
  the profile.
- A rule with an empty `pattern` always passes.
- A rule with an unknown `type` always fails.
- The **Add a Meraki check** picker under the rules box adds a Meraki rule
  for you.

## Run a scan now

1. Click **Run Scan**.
2. Choose the **Scope**:

   | Scope | Scans | How it runs |
   |---|---|---|
   | **All Hosts** | Every host in the inventory | In the background |
   | **By Group** | Every host in the chosen **Group** | In the background |
   | **Single Host** | The chosen **Host** | Waits for the result |
   | **Meraki Organization** | See [Meraki compliance](meraki-compliance.md) | In the background |

3. Choose the **Compliance Profile** and the **Credential**.
4. Click **Scan All Hosts**, **Scan Group** or **Run Scan**.

A background scan shows a progress bar ("Scanning 4 of 20 hosts…") with
the number of non-compliant hosts and errors so far. Closing the dialog
does not stop the scan. When hosts ended in an error, the finished scan
names the reason: the one reason when every errored host gave the same, else
the most common one. **Scan Results** has the reason of each host.

A scan started by hand uses the host's stored configuration when the
device was read in the last 15 minutes; otherwise it logs in to the device.
Every configuration a scan reads is also stored as a backup (see
[Configuration backups and drift](config-backups-and-drift.md)).

## Scan on a schedule

An **assignment** binds a profile to an inventory group, a credential and
an interval. One dialog assigns several profiles to several groups at once.

1. On **Assignments**, click **Assign to Groups**, or on **Profiles**,
   click **Assign** on a profile (that profile is then ticked).
2. In **Assign Profiles to Inventory Groups**, tick the **Compliance
   Profiles** and the **Inventory Groups**. Only profiles with config rules
   are listed (Meraki rules are assigned on the **Meraki** tab; **Assign**
   on a profile with only Meraki rules opens the organization dialog
   instead). A group
   shows "(already assigned)" when it has every ticked profile, or
   "(1 of 3 already assigned)" when it has some. **Select all** ticks every
   item of a list.
3. Choose the **Credential** and the **Scan Interval (hours)** (1 to 168,
   default 24).
4. Read the line above the buttons: it says how many assignments are
   created and how many already exist. Click **Assign**.

Every ticked profile is assigned to every ticked group. A pair that is
already assigned is left as it is (its credential and interval do not
change). Nothing is created when a profile, a group or the credential is
refused.

On **Assignments**, each card shows the profile, the group and its host
count, **Enabled** or **Disabled**, the interval and the last scan time.

- **Scan Now** scans every host in the group in the background. The
  progress shows above the list, with **Show results** when it ends.
- **Disable** / **Enable** pauses or restarts the schedule.
- The delete button removes the assignment.

To scan several assignments at once, tick their boxes (or **Select all**)
and click **Scan Selected**. With nothing ticked the button is **Scan All
Enabled** (every enabled assignment), or **Scan Enabled Shown** while a
search narrows the list. It runs as one background job: each assignment
scans its own group with its own profile and stored credential, as its
**Scan Now** does, up to four assignments at a time. The progress above the
list counts assignments and hosts and names the assignments being scanned.
When it ends it lists every assignment with its outcome (hosts scanned,
non-compliant, errors and the most common error reason) and every assignment
it skipped, with the reason:

- the assignment is disabled (only when you ticked it);
- a scan of it is already running (its **Scan Now**, or another grouped
  scan);
- its profile no longer exists, or holds only Meraki rules;
- you may not use its credential (for example another user's personal
  credential);
- its group has no hosts.

While a grouped scan runs, **Scan Now** on one of its assignments gives an
error until that assignment is done.

Scheduled scans only run when an admin has turned on the compliance
scheduler (see "Rules worth knowing"). **Scan Now** works either way.

## Read the results

**Scan Results** lists the newest 200 scans. **Host Status** shows only the
newest result for each host and profile, so you can see whether a device is
clean now. Both tables sort by any column; **Status** sorts worst first.

| Column | Meaning |
|---|---|
| **Status** | `compliant` (green): every rule passed. `non-compliant` (red): at least one rule failed. `error` (amber): the scan could not read the configuration, for example a login failure or a timeout. |
| **Host**, **IP** | The device. |
| **Profile** | The profile that was tested. |
| **Score** | Rules passed out of rules tested, for example `18/20 passed`. Meraki rules are not counted. An `error` row shows the reason here instead, for example `Timed out after 300s connecting to 192.0.2.10`. |
| **Scanned** | When the scan ran. |

A result with failures has a **View N violation(s)** button. It opens
**Compliance Findings** with one row per rule: the result, the rule name and
type, and a detail such as `Missing: ntp server` or `Prohibited pattern
found: transport input telnet`.

## Fix a failed rule

A failed rule that has `remediation` commands shows its risk, **Fix…** and
**Fix across devices…** in the findings. Other failed rules show "Manual
fix required".

Before anything is sent, the fix view shows:

- **What it changes** and **Impact on the device** (from the rule).
- The **risk**: low, medium or high. High means the fix can cut management
  access or traffic, for example `transport input ssh` on the VTY lines
  (Telnet stops; you are locked out if SSH does not work), `aaa new-model`
  (logins on every line change at once), BPDU guard, Dynamic ARP
  Inspection, `no cdp run` (IP phones lose their voice VLAN) or making OSPF
  interfaces passive.
- The exact commands, sent in configuration mode. With `deployments.write`
  (the permission that pushes any configuration through Deployments) you
  can edit them first; others see them read only.
- The related lines of the host's latest config backup, secrets masked.
- **Save to startup-config**, on by default. Turn it off to change the
  running config only, so a reload of the device reverts the fix.

Commands that still hold example values (a documentation address,
`example.com`, `<placeholder>`) cannot be applied until edited. A rule
marked as needing edits asks you to tick that you checked the commands. A
high-risk fix asks you to type the hostname (or `APPLY <count>` for several
hosts).

**One host.** Pick the credential and click **Apply fix**. **Fix all on
this host…** lists every fixable rule with its risk and applies them one by
one; rules whose commands hold example values are left out.

**Several hosts.** **Fix across devices…** in the findings, or **Fix a
finding across devices…** on the **Results** and **Status** tabs (pick the
profile and rule), lists every host whose latest scan for the profile fails
the rule. Tick the hosts to fix (hosts you may only read cannot be ticked),
click **Preview fix**, check the commands and each host's config lines,
then apply. The fix runs in the background on a few hosts at a time and
ends with one outcome per host: **Fixed**, **Still failing**, **Push
failed** or **Skipped** (the latest scan no longer fails the rule).

After each push Plexus scans the host again against the same profile and
reports whether the rule now passes and the new score. Every push, failure
and skip is written to the audit log.

## Export

**Export Report** on the **Scan Results** and **Host Status** tabs (or `GET
/api/compliance/export`) downloads the latest result of each host per
profile, the same rows as **Host Status**, with their findings. Scan first
for current results; the Summary tab gives the oldest and newest scan the
file covers. The file has the same layout and styling as the
[Meraki compliance export](meraki-compliance.md#export).

The Excel workbook has these tabs:

| Tab | Content |
|---|---|
| Summary | the profiles and group covered; hosts compliant, non-compliant and whose scan failed; rules evaluated, passed and failed; the compliance % (passed of evaluated rules); the distinct rules failing, the hosts needing changes, the changes needed (rule x host) and how many of those have no fix commands |
| By profile | the same counts per profile, with its severity and its scan errors |
| By host | one row per host and profile with its group, status, counts and compliance %; an `error` row gives why the scan failed |
| Remediation plan | one row per failing rule, the most widespread first: its requirement (`Must contain: ntp server`), how many hosts fail it, the groups, the affected hosts, an example finding, the fix commands, what they change, their impact and risk, whether they hold example values to edit before pushing, and the profile severity |
| One tab per profile | each finding to fix: the host, IP address and group, the rule, the result, the finding, the requirement, the fix commands and their risk |

The CSV holds the finding rows of every profile in one file, with the
profile in the first column; text cells that a spreadsheet would read as a
formula are prefixed with an apostrophe. With **Also list the rules that
pass** (`include_passed=true`) the profile tabs and the CSV list passing
rules as well; the counts always include them. A profile (`profile_id`) or
an inventory group (`group_id`) narrows the file. An account limited to
selected inventory groups gets the hosts of its groups only. The file holds
no configuration text: only rule names, patterns, finding details and the
profiles' fix commands.

## Rules worth knowing

- **The scheduler is off by default.** Assignments are only scanned on
  their interval when an admin turns the compliance scheduler on with
  `PUT /api/admin/compliance`. There is no screen for this setting. The
  scheduler wakes every 300 seconds by default (60 to 86,400) and runs each
  assignment whose interval has passed.
- **Scheduled scans always read the device**; they do not reuse a stored
  configuration.
- **Retention.** Scan results older than 90 days by default (1 to 365) are
  deleted after each scheduler run. While the scheduler is off, nothing is
  deleted.
- **Assignment interval** is kept between 1 and 168 hours.
- **One profile per group once.** Assigning the same profile to the same
  group again gives an error.
- **One scan per assignment.** **Scan Now** on an assignment that is still
  scanning (by its own **Scan Now** or a grouped scan) gives an error; a
  grouped scan skips it.
- **Scheduled credentials.** A scheduled scan checks that the person who
  made the assignment may still use the credential. If not, that
  assignment is skipped.
- **Timeouts.** A host that does not return its configuration within 300
  seconds gets an `error` result.
- **Load Built-in overwrites.** Loading the built-in profiles again resets
  the description, severity and rules of any profile with a built-in name.
  Copy a built-in profile under a new name before you change it.
- **Deleting a profile** deletes its assignments and all its scan results.
  Deleting an assignment keeps its scan results.
- **Object scope.** A user limited to selected inventory groups sees the
  results, status and assignments of those groups only, and scans or fixes
  only the hosts of groups they may change. Meraki compliance is hidden from
  them. See [Object permissions](object-permissions.md).

## Who can do what

| Action | Needs |
|---|---|
| See profiles, assignments, results and status | `compliance` |
| Create, change or delete profiles and assignments; load built-in profiles | `compliance` |
| Run a scan or **Scan Now** | `compliance`, and a credential you may use |
| Push a fix | `compliance.write`, write access to the host, and a credential you may use |
| Edit a fix's commands before pushing | also `deployments.write` |
| Turn the scheduler on or off, change its interval and retention, run it now | Admin |
| **CIS Audit** tab | `reports` |
| **CIS Audit**: run the audit, add, change, run or delete a schedule, mute a finding, remove an override | `reports.write` (**Modify** on Reports in the access group). Without it the buttons are not shown. A schedule and an override record the user who created them |

Changes, scans and fixes are written to the [audit log](audit-log.md)
under the `compliance` category.

## API

All routes use the same session and CSRF rules as the rest of the Plexus
API; see the [API reference](api-reference.md). Examples use invented
data.

```
GET    /api/compliance/profiles
POST   /api/compliance/profiles
PUT    /api/compliance/profiles/{id}
DELETE /api/compliance/profiles/{id}
POST   /api/compliance/profiles/load-builtin
GET    /api/compliance/assignments[?profile_id=&group_id=]
POST   /api/compliance/assignments
POST   /api/compliance/assignments/bulk
PUT    /api/compliance/assignments/{id}
DELETE /api/compliance/assignments/{id}
POST   /api/compliance/assignments/{id}/scan-now
POST   /api/compliance/assignments/scan-bulk
POST   /api/compliance/scan
POST   /api/compliance/scan-bulk
GET    /api/compliance/scans/{job_id}
GET    /api/compliance/results?host_id=&profile_id=&assignment_id=&status=&limit=
GET    /api/compliance/results/{id}
GET    /api/compliance/status[?profile_id=]
GET    /api/compliance/summary
GET    /api/compliance/export?format=xlsx|csv&profile_id=&group_id=&include_passed=
POST   /api/compliance/remediate
GET    /api/compliance/remediation/rules?profile_id=
GET    /api/compliance/remediation/hosts?profile_id=&rule_name=
POST   /api/compliance/remediate-bulk
GET    /api/compliance/remediation-jobs/{job_id}
GET    /api/admin/compliance
PUT    /api/admin/compliance
POST   /api/admin/compliance/run-now
```

Scan some hosts in the background (an empty `host_ids` scans every host):

```json
POST /api/compliance/scan-bulk
{ "profile_id": 3, "credential_id": 2, "host_ids": [41, 42] }
```

```json
{ "job_id": "5f0c1d2e-0000-4000-8000-000000000001", "status": "running" }
```

Poll `GET /api/compliance/scans/{job_id}` until `status` is `completed`.

Scan several assignments as one job, each with its own profile, credential
and group (an empty `assignment_ids` scans every enabled assignment you may
change; a named assignment you may not change refuses the whole request):

```json
POST /api/compliance/assignments/scan-bulk
{ "assignment_ids": [15, 16, 17] }
```

```json
{ "job_id": "5f0c1d2e-0000-4000-8000-000000000002", "status": "running", "assignments_total": 2,
  "skipped": [{ "assignment_id": 17, "profile_id": 4, "profile_name": "Access baseline", "group_id": 8,
                "group_name": "branch-switches", "reason": "No hosts in the assigned group" }] }
```

Its job (same poll route) has `progress.bulk: true` with
`assignments_total` / `assignments_done`, `hosts_total` / `hosts_done`,
`non_compliant`, `errors`, `failed` and `running_assignments`. The settled
`result` holds the totals, a `results` row per assignment (`status`
`compliant`, `non-compliant`, `error` or `failed`, host counts and the
per-host rows) and the `skipped` list. `status` is `partial` when some
assignment scans failed, `failed` when all did. Nothing to scan answers
`400` with the first skip reason (`409` when every one is already being
scanned).

Assign several profiles to several groups (every pair; existing pairs are
skipped, the interval is clamped to 1 hour .. 7 days):

```json
POST /api/compliance/assignments/bulk
{ "profile_ids": [3, 4], "group_ids": [7, 8], "credential_id": 2, "interval_seconds": 86400 }
```

```json
{ "created": [{ "id": 15, "profile_id": 3, "group_id": 8 }, { "id": 16, "profile_id": 4, "group_id": 7 },
              { "id": 17, "profile_id": 4, "group_id": 8 }],
  "skipped": [{ "profile_id": 3, "group_id": 7 }], "created_count": 3, "skipped_count": 1 }
```

Preview a fix, then apply it with `"dry_run": false`:

```json
POST /api/compliance/remediate
{ "result_id": 812, "rule_name": "Password encryption", "credential_id": 2, "dry_run": true }
```

```json
{ "dry_run": true, "host": "access-sw-01", "ip_address": "192.0.2.10", "rule": "Password encryption",
  "commands": ["service password-encryption"], "edited": false, "save_config": true,
  "guidance": { "name": "Password encryption", "remediation_risk": "low", "remediation_description": "...",
                "remediation_impact": "...", "remediation_needs_edit": false, "remediation_placeholders": [] },
  "message": "Would push 1 command(s) to access-sw-01" }
```

`commands` (optional) replaces the rule's commands and needs
`deployments.write` (else `403`); `save_config: false` changes the running
config only. Commands holding example values answer `400`.

List the hosts whose latest scan fails a rule (`writable`: you may fix it;
`config_lines`: the related lines of its latest config backup, masked;
`null` with no backup):

```json
GET /api/compliance/remediation/hosts?profile_id=3&rule_name=HTTP%20server%20disabled
```

```json
{ "profile_id": 3, "profile_name": "CIS IOS Hardening - Management Plane", "can_edit_commands": false,
  "rule": { "name": "HTTP server disabled", "remediation": ["no ip http server"], "remediation_risk": "medium", "...": "..." },
  "hosts": [{ "host_id": 41, "hostname": "access-sw-01", "ip_address": "192.0.2.10", "group_id": 7,
              "result_id": 812, "scanned_at": "2026-12-01 08:00:00", "detail": "Missing: no ip http server",
              "writable": true, "config_lines": ["ip http server"], "config_captured_at": "2026-12-01 07:55:00" }] }
```

Fix it on chosen hosts in the background (every host must be writable;
a high-risk fix needs `"acknowledge_risk": true`):

```json
POST /api/compliance/remediate-bulk
{ "profile_id": 3, "rule_name": "HTTP server disabled", "host_ids": [41, 42], "credential_id": 2,
  "save_config": true, "acknowledge_risk": false }
```

```json
{ "job_id": "5f0c1d2e-0000-4000-8000-000000000003", "status": "running", "hosts_total": 2 }
```

Poll `GET /api/compliance/remediation-jobs/{job_id}`. `progress` counts
`hosts_done`, `applied`, `still_failing`, `failed` and `skipped`; the
settled `result` has those totals and a `results` row per host (`outcome`,
`error` for a failure or skip, and the re-scan's `rescan_id`,
`rescan_passed`, `rescan_total`). `status` is `partial` when a push failed.

Turn on the scheduler:

```json
PUT /api/admin/compliance
{ "enabled": true, "interval_seconds": 300, "retention_days": 90 }
```
