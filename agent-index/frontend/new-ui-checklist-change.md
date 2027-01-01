# New interface feature checklist: Change

The Change pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Same row format and ticking rule.

## Change

### Delegator (`/assignments`)

Its other addresses (`/jobs`, `/saved-jobs`, `/job-schedules`, `/job-workflows`, `/approvals`, `/show-commands`, `/diagnosis`, `/fixes`, `/tasks`, `/instructions`, `/playbooks`, `/templates`) open the same page on one tab.

- [x] gate: sidebar entry needs any of `playbooks`, `jobs`, `templates`; a user without `jobs` is sent to the first tab they can open
- [x] link: page help "Delegate Work to the Fleet", and a help line for each tab (Show Commands links its guide)
- [x] tab: Assignments (needs `jobs`)
- [ ] tab: Saved Jobs (needs `jobs`)
- [ ] tab: Schedules (needs `jobs`): list with next run, last result and owner; New, Edit, Pause, Resume, Run Now and Delete with modify access; a schedule's page (`/job-schedules/<id>`) with its past runs
- [ ] tab: Workflows (needs `jobs`): list with steps, owner and last start; New, Edit, Copy and Delete with modify access, View without; the editor with its drawing, a step's fields, links, inputs and problems at 1280px and 375px; the list of runs and the page of a run (`/job-workflows/runs/<id>`) with its live step states, job links and the cancel, hold, approve, deny and run-again buttons
- [x] tab: Approvals (needs the job approval right; admins always have it)
- [ ] tab: Fixes, including rule preview, enable, disable, edit, delete and decision history
- [ ] action: Review the dry run and approve or deny a proposed fix in Approvals
- [x] tab: Show Commands (needs `jobs`)
- [x] tab: Tasks (needs `playbooks`)
- [x] tab: Instructions (needs `templates`)
- [x] filter: Assignments search "Search jobs", Status (All Statuses, Awaiting approval, Queued, Running, Success, Partial, Failed, Cancelled, Denied), run mode (Dry+Live, Dry Run only, Live only) and date (All time, Today, Last 7 days, Last 30 days)
- [x] link: queue panel above the job list, one row per job with its status, targets and dry-run or commit mark
- [x] action: + Launch Job
- [x] dialog: Launch Job (Task, Select Targets with search, Clear and group checkboxes, Dynamic group, Ad-Hoc IP Addresses, Credential, Instructions, Task Inputs, Priority, Depends On; footer Cancel, Run dry-run, Run and commit)
- [x] action: Cancel and Retry on a job row, shown by job state
- [x] action: View Output
- [x] dialog: Job output (live log, Copy Output, Cancel Job, Retry, Run Live after a dry run, approval section)
- [x] action: Load older jobs
- [ ] link: "Saved job" badge on a job row, and "From saved job" in the job output dialog, for a job launched from a saved job the user may see
- [ ] action: Save Job in the job output dialog, for the job's launcher or an admin with modify access to `jobs`
- [ ] dialog: Save job as a saved job (Name, Description, Ask at launch, Shared with)
- [ ] filter: Saved Jobs search "Search saved jobs"
- [ ] link: saved job row badges (Dry run or Commit, sharing, "Asks N fields at launch", Needs attention with the reason)
- [ ] action: + New Saved Job, and Launch, Edit, Copy and Delete on a row; all need modify access to `jobs`, Edit and Delete also the owner or an admin
- [ ] dialog: New, Edit and Copy Saved Job (Name, Description, Task, Run on, Ad-Hoc IP Addresses, Instructions, Task Inputs, Priority, Mode, Ask at launch, Shared with, Credential)
- [ ] dialog: Launch saved job (fixed fields as text, Asked at launch, Your credential; footer Cancel, Run dry-run, Run and commit)
- [x] action: Approve and Deny on each waiting job, each with a confirmation and an optional comment
- [x] link: Approvals empty state "No jobs are waiting for your approval"
- [x] action: Compare Runs, enabled with exactly two runs ticked
- [x] action: + Run Commands, shown with modify access to `jobs`
- [x] dialog: Run Show Commands (Devices, Command sets, Other commands, Allowed commands, Name)
- [x] action: View Run, then Back to runs
- [x] dialog: Output of one device in a run
- [x] link: run comparison with "Changed devices only" and a differences dialog per device
- [x] action: Load older runs
- [x] filter: Tasks search "Search tasks"
- [x] action: + New Task, admin only
- [x] action: task Edit (modify access to `playbooks`) and Delete (admin)
- [x] dialog: New and Edit Task (Type, Name, Filename, Description, Tags, code editor, task inputs editor, "approval required" checkbox, job permissions editor; code, filename and approval are admin only)
- [x] link: "Approval required" badge on a task
- [x] filter: Instructions search "Search instructions"
- [x] action: + New Instruction Set
- [x] action: instruction Copy, Expand or Collapse, Edit and Delete; Edit and Delete are absent on records owned by a Git source
- [x] dialog: New and Edit Instruction Set (Name, Description, Vendor, Config Content)

### Configuration (`/configuration/:tab?/:sub?`)

- [x] gate: sidebar entry needs any of `config-drift`, `config-backups`; each tab needs its own feature, and one visible tab hides the tab bar
- [x] link: page help "Configuration Management", and a help line for each tab
- [x] tab: Config Drift (needs `config-drift`)
- [x] tab: Intended (needs `config-drift`)
- [x] tab: Backups (needs `config-backups`)
- [x] link: drift summary strip above the events
- [x] filter: Drift status (Open, Accepted, Resolved), "Search hosts", and view toggle (Grouped, Flat)
- [x] action: Capture Snapshot
- [x] dialog: Capture Running Config (Single Host, Or Entire Group, Credentials), then a live job stream dialog
- [x] action: Set Baseline
- [x] dialog: Set Configuration Baseline (Host, Baseline Name, Intended Configuration)
- [x] action: Accept All Open and Resolve All Open, shown with more than one open event
- [x] action: per event Accept and Resolve (need modify access to the device), and a menu with Event Log, Revert
- [x] dialog: Drift event log
- [x] dialog: Revert Device to Baseline (SSH Credential), then a live job stream dialog
- [x] link: Intended view switch (Devices, Templates, Contexts, and Ignore rules for admins)
- [x] filter: Intended Devices group ("All groups"), compliance (Compliant, Non-compliant, Unknown) and status (Rendered, Error); Clear filters
- [x] action: Generate all
- [x] dialog: Intended configuration of one device (rendered config, compliance, remediation plan)
- [x] action: Open Templates, in the empty state, admin only
- [x] action: Add template and Add context, admin only; non-admins open the record read only
- [x] dialog: Template and Context editors (Name, Kind or Weight, Description, scope, body or JSON data), read only for non-admins and Git-owned records
- [x] action: Delete on a template or context, admin only
- [x] action: Add rule and Delete on Ignore rules (Match, Pattern, Driver, Description), admin only
- [x] tab: Backups sub-tabs Devices, History and Policies
- [x] filter: Backups search, labelled for the sub-tab
- [x] filter: Devices "Search configs", Match mode, Search and Clear search
- [x] action: View config on a device, disabled until a backup succeeded
- [x] dialog: Backup viewer (Config and Diff vs previous; Running config or With defaults; in-config find)
- [x] action: Download All, replaced by a disabled button with a reason when raw backups may not be downloaded
- [x] action: History View, and a menu with Diff, Download, Restore and Delete (modify access to the device)
- [x] dialog: Restore from Backup (Credential for SSH)
- [x] action: New Policy
- [x] dialog: Create and Edit Backup Policy (Policy Name, Enabled, Group, Credential, interval, retention)
- [x] action: policy Run Now, and a menu with Edit and Delete (modify access to the group)

### Compliance (`/compliance/:tab?`)

- [x] gate: sidebar entry needs any of `compliance`, `reports`; the CIS Audit tab needs `reports`, the others `compliance`
- [x] link: page help "Policy Compliance Auditing", and a help line for each tab
- [x] tab: Profiles
- [x] tab: Assignments
- [x] tab: Scan Results
- [x] tab: Host Status
- [x] tab: Meraki
- [x] tab: CIS Audit
- [x] link: summary tiles above the tabs (Profiles, Assignments, Hosts scanned, Non-compliant, Meraki targets, Meraki non-compliant, Last scan)
- [x] filter: "Search compliance" beside the tabs, not shown on CIS Audit
- [x] action: Run Scan
- [x] dialog: Run Compliance Scan (Scope, Meraki Organization, Group or Host, Compliance Profile, Credential)
- [x] action: New Profile
- [x] dialog: Create and Edit Compliance Profile (Profile Name, Description, Severity, Rules JSON, Meraki check picker with Add check)
- [x] action: Load Built-in, with a result message
- [x] action: profile Edit, Assign and Delete
- [x] dialog: Assign Profiles to Inventory Groups (Credential, Scan Interval) and, for Meraki, Assign Profiles to Meraki Organizations (Scan Interval, Scan now after assigning)
- [x] action: Assign to Groups
- [x] action: Select all, and Scan Selected, Scan Enabled Shown or Scan All Enabled
- [x] action: assignment Scan Now (with confirmation), Enable or Disable, and Delete
- [x] link: scan progress banner with Dismiss and a link to the results
- [x] link: Scan Results rows open a findings dialog; Host Status rows list each host's state
- [x] dialog: Findings (rules, Fix this host, Fix all on this host, Fix across devices, remediation plan with commands, confirmation, Save to startup-config)
- [x] action: Fix a finding across devices (Profile, Rule, hosts with Read only marks)
- [x] action: Export Report, on Scan Results and Host Status
- [x] dialog: Export Host Compliance (Profile, Inventory group, Format, Also list the rules that pass)
- [x] link: Meraki view switch (Assignments, Target Status, Scan Results)
- [x] action: Meraki Export Report, Assign to Organizations, Scan Now, View findings and Show all
- [x] dialog: Export Meraki Compliance (Organization, Profile, Topic, Format, Also list the checks that pass), and Meraki findings
- [x] action: CIS Audit Run audit now, shown with modify access to `reports`
- [x] link: CIS Audit recent runs, and findings of the chosen run with severity and category filters
- [x] action: Schedules Add schedule, Run now, Edit and Delete, with modify access to `reports`
- [x] dialog: New and Edit schedule (name, cadence)
- [x] action: Mute on a finding, and Remove on a muted one, with modify access to `reports`
- [x] dialog: Mute finding (scope this host or All hosts)

### Changes (`/change-management/:tab?`)

Its other addresses (`/risk-analysis`, `/deployments`, `/maintenance-windows`) redirect to a tab.

- [x] gate: sidebar entry needs any of `risk-analysis`, `deployments` and the change log features; each tab needs its own, State Captures and Maintenance use `deployments`
- [x] tab: Risk Analysis
- [x] tab: Deployments
- [x] tab: State Captures
- [x] tab: Maintenance
- [x] tab: Change Log
- [x] link: a page help banner per tab
- [x] action: Risk Analysis New Analysis, Offline Analysis and Refresh
- [x] filter: Risk level, and "Search analyses"
- [x] link: Risk Analysis summary tiles (Total, High risk, Approved, Pending, Last analysis) and Deployments tiles (Total, Completed, Active, Rolled back, Failed)
- [x] dialog: Pre-Change Risk Analysis (Change Type, Target Group, Credential, Source, Proposed Commands)
- [x] dialog: Offline Risk Analysis (Change Type, Current Running Config, Proposed Commands)
- [x] action: Details, then Approve Change
- [x] dialog: Risk Analysis Details (score, affected devices, Predicted Config Diff)
- [x] link: empty state with Run an Analysis
- [x] action: Deployments New Deployment and Refresh
- [x] filter: Deployment status, and "Search deployments"
- [x] dialog: New Deployment (Name, Description, Inventory Group, Credential, Change Type, Template, Linked Risk Analysis, Commands, State checks)
- [x] action: deployment Details, Execute (disabled while approval is pending), and a menu with Rollback and Delete
- [x] dialog: Deployment Details (Approve and Reject, checkpoints, Correlation, Rollback, Execute, state comparison)
- [x] dialog: Deployment Correlation, and the live job stream of a deployment
- [x] action: State Captures Compare Captures, enabled with exactly two ticked
- [x] action: + Capture State, shown with modify access to `deployments`
- [x] dialog: Capture State (Devices, Name)
- [x] action: View Capture, Back to captures, and Load older captures
- [x] dialog: Capture differences of one device
- [x] action: Maintenance + New Window, window Edit and Delete
- [x] dialog: New and Edit Maintenance Window (Name, Description, Start, End, Recurrence, Policy, Weekdays, Scope)
- [x] action: Maintenance window scope group buttons (pick the inventory groups, empty means global); unselected ones keep a visible border
- [x] link: Maintenance page help and Active badge
- [x] filter: Change Log Object type, Action, User, From and To
- [x] link: change log rows with field by field before and after values

### Lab / Digital Twin (`/lab`)

- [x] gate: needs `lab`
- [x] link: page help "Pre-Production Change Sandbox"
- [x] action: New environment
- [x] dialog: Create lab environment (Name, Description, Shared)
- [x] link: environment list, with a hint to select an environment
- [x] action: Add lab device, and Delete environment
- [x] dialog: Add lab device (initial running config, Create blank, Clone from inventory host ID)
- [x] link: device table (Hostname, IP, Type, Runtime, Config, Runs, Source) with Delete per device
- [x] action: select a device to open its simulation panel (Proposed commands, Live mode, Persist resulting config, Simulate)
- [x] dialog: Lab run detail (Diff, Commands)
- [x] action: Runtime card Deploy live, Refresh status and Destroy runtime, with the image kind and SSH credential (seen with a stand-in containerlab command: none is installed here)
- [x] link: Runtime event log
- [x] action: Drift card Run drift check
- [x] action: Topologies card Create (name, subnet) and Delete
- [x] action: topology Deploy, Refresh and Destroy topology (seen with the same stand-in)
- [x] action: topology Add member, Remove, Add link, Create link and Remove link
