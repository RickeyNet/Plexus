# New interface feature checklist: Change

The Change pages' rows of [new-ui-checklist.md](new-ui-checklist.md), split out to keep each guide under its size limit. Same row format and ticking rule.

## Change

### Delegator (`/assignments`)

Its other addresses (`/jobs`, `/approvals`, `/show-commands`, `/tasks`, `/instructions`, `/playbooks`, `/templates`) open the same page on one tab.

- [ ] gate: sidebar entry needs any of `playbooks`, `jobs`, `templates`; a user without `jobs` is sent to the first tab they can open
- [ ] link: page help "Delegate Work to the Fleet", and a help line for each tab (Show Commands links its guide)
- [ ] tab: Assignments (needs `jobs`)
- [ ] tab: Approvals (needs the job approval right; admins always have it)
- [ ] tab: Show Commands (needs `jobs`)
- [ ] tab: Tasks (needs `playbooks`)
- [ ] tab: Instructions (needs `templates`)
- [ ] filter: Assignments search "Search jobs", Status (All Statuses, Awaiting approval, Queued, Running, Success, Partial, Failed, Cancelled, Denied), run mode (Dry+Live, Dry Run only, Live only) and date (All time, Today, Last 7 days, Last 30 days)
- [ ] link: queue panel above the job list, one row per job with its status, targets and dry-run or commit mark
- [ ] action: + Launch Job
- [ ] dialog: Launch Job (Task, Select Targets with search, Clear and group checkboxes, Dynamic group, Ad-Hoc IP Addresses, Credential, Instructions, Task Inputs, Priority, Depends On; footer Cancel, Run dry-run, Run and commit)
- [ ] action: Cancel and Retry on a job row, shown by job state
- [ ] action: View Output
- [ ] dialog: Job output (live log, Copy Output, Cancel Job, Retry, Run Live after a dry run, approval section)
- [ ] action: Load older jobs
- [ ] action: Approve and Deny on each waiting job, each with a confirmation and an optional comment
- [ ] link: Approvals empty state "No jobs are waiting for your approval"
- [ ] action: Compare Runs, enabled with exactly two runs ticked
- [ ] action: + Run Commands, shown with modify access to `jobs`
- [ ] dialog: Run Show Commands (Devices, Command sets, Other commands, Allowed commands, Name)
- [ ] action: View Run, then Back to runs
- [ ] dialog: Output of one device in a run
- [ ] link: run comparison with "Changed devices only" and a differences dialog per device
- [ ] action: Load older runs
- [ ] filter: Tasks search "Search tasks"
- [ ] action: + New Task, admin only
- [ ] action: task Edit (modify access to `playbooks`) and Delete (admin)
- [ ] dialog: New and Edit Task (Type, Name, Filename, Description, Tags, code editor, task inputs editor, "approval required" checkbox, job permissions editor; code, filename and approval are admin only)
- [ ] link: "Approval required" badge on a task
- [ ] filter: Instructions search "Search instructions"
- [ ] action: + New Instruction Set
- [ ] action: instruction Copy, Expand or Collapse, Edit and Delete; Edit and Delete are absent on records owned by a Git source
- [ ] dialog: New and Edit Instruction Set (Name, Description, Vendor, Config Content)

### Configuration (`/configuration/:tab?/:sub?`)

- [ ] gate: sidebar entry needs any of `config-drift`, `config-backups`; each tab needs its own feature, and one visible tab hides the tab bar
- [ ] link: page help "Configuration Management", and a help line for each tab
- [ ] tab: Config Drift (needs `config-drift`)
- [ ] tab: Intended (needs `config-drift`)
- [ ] tab: Backups (needs `config-backups`)
- [ ] link: drift summary strip above the events
- [ ] filter: Drift status (Open, Accepted, Resolved), "Search hosts", and view toggle (Grouped, Flat)
- [ ] action: Capture Snapshot
- [ ] dialog: Capture Running Config (Single Host, Or Entire Group, Credentials), then a live job stream dialog
- [ ] action: Set Baseline
- [ ] dialog: Set Configuration Baseline (Host, Baseline Name, Intended Configuration)
- [ ] action: Accept All Open and Resolve All Open, shown with more than one open event
- [ ] action: per event Accept and Resolve (need modify access to the device), and a menu with Event Log, Revert
- [ ] dialog: Drift event log
- [ ] dialog: Revert Device to Baseline (SSH Credential), then a live job stream dialog
- [ ] link: Intended view switch (Devices, Templates, Contexts, and Ignore rules for admins)
- [ ] filter: Intended Devices group ("All groups"), compliance (Compliant, Non-compliant, Unknown) and status (Rendered, Error); Clear filters
- [ ] action: Generate all
- [ ] dialog: Intended configuration of one device (rendered config, compliance, remediation plan)
- [ ] action: Open Templates, in the empty state, admin only
- [ ] action: Add template and Add context, admin only; non-admins open the record read only
- [ ] dialog: Template and Context editors (Name, Kind or Weight, Description, scope, body or JSON data), read only for non-admins and Git-owned records
- [ ] action: Delete on a template or context, admin only
- [ ] action: Add rule and Delete on Ignore rules (Match, Pattern, Driver, Description), admin only
- [ ] tab: Backups sub-tabs Devices, History and Policies
- [ ] filter: Backups search, labelled for the sub-tab
- [ ] filter: Devices "Search configs", Match mode, Search and Clear search
- [ ] action: View config on a device, disabled until a backup succeeded
- [ ] dialog: Backup viewer (Config and Diff vs previous; Running config or With defaults; in-config find)
- [ ] action: Download All, replaced by a disabled button with a reason when raw backups may not be downloaded
- [ ] action: History View, and a menu with Diff, Download, Restore and Delete (modify access to the device)
- [ ] dialog: Restore from Backup (Credential for SSH)
- [ ] action: New Policy
- [ ] dialog: Create and Edit Backup Policy (Policy Name, Enabled, Group, Credential, interval, retention)
- [ ] action: policy Run Now, and a menu with Edit and Delete (modify access to the group)

### Compliance (`/compliance/:tab?`)

- [ ] gate: sidebar entry needs any of `compliance`, `reports`; the CIS Audit tab needs `reports`, the others `compliance`
- [ ] link: page help "Policy Compliance Auditing", and a help line for each tab
- [ ] tab: Profiles
- [ ] tab: Assignments
- [ ] tab: Scan Results
- [ ] tab: Host Status
- [ ] tab: Meraki
- [ ] tab: CIS Audit
- [ ] filter: "Search compliance" beside the tabs, not shown on CIS Audit
- [ ] action: Run Scan
- [ ] dialog: Run Compliance Scan (Scope, Meraki Organization, Group or Host, Compliance Profile, Credential)
- [ ] action: New Profile
- [ ] dialog: Create and Edit Compliance Profile (Profile Name, Description, Severity, Rules JSON, Meraki check picker with Add check)
- [ ] action: Load Built-in, with a result message
- [ ] action: profile Edit, Assign and Delete
- [ ] dialog: Assign Profiles to Inventory Groups (Credential, Scan Interval) and, for Meraki, Assign Profiles to Meraki Organizations (Scan Interval, Scan now after assigning)
- [ ] action: Assign to Groups
- [ ] action: Select all, and Scan Selected, Scan Enabled Shown or Scan All Enabled
- [ ] action: assignment Scan Now (with confirmation), Enable or Disable, and Delete
- [ ] link: scan progress banner with Dismiss and a link to the results
- [ ] link: Scan Results rows open a findings dialog; Host Status rows list each host's state
- [ ] dialog: Findings (rules, Fix this host, Fix all on this host, Fix across devices, remediation plan with commands, confirmation, Save to startup-config)
- [ ] action: Fix a finding across devices (Profile, Rule, hosts with Read only marks)
- [ ] action: Export Report, on Scan Results and Host Status
- [ ] dialog: Export Host Compliance (Profile, Inventory group, Format, Also list the rules that pass)
- [ ] link: Meraki view switch (Assignments, Target Status, Scan Results)
- [ ] action: Meraki Export Report, Assign to Organizations, Scan Now, View findings and Show all
- [ ] dialog: Export Meraki Compliance (Organization, Profile, Topic, Format, Also list the checks that pass), and Meraki findings
- [ ] action: CIS Audit Run audit now, shown with modify access to `reports`
- [ ] link: CIS Audit recent runs, and findings of the chosen run with severity and category filters
- [ ] action: Schedules Add schedule, Run now, Edit and Delete, with modify access to `reports`
- [ ] dialog: New and Edit schedule (name, cadence)
- [ ] action: Mute on a finding, and Remove on a muted one, with modify access to `reports`
- [ ] dialog: Mute finding (scope this host or All hosts)

### Changes (`/change-management/:tab?`)

Its other addresses (`/risk-analysis`, `/deployments`, `/maintenance-windows`) redirect to a tab.

- [ ] gate: sidebar entry needs any of `risk-analysis`, `deployments` and the change log features; each tab needs its own, State Captures and Maintenance use `deployments`
- [ ] tab: Risk Analysis
- [ ] tab: Deployments
- [ ] tab: State Captures
- [ ] tab: Maintenance
- [ ] tab: Change Log
- [ ] link: a page help banner per tab
- [ ] action: Risk Analysis New Analysis, Offline Analysis and Refresh
- [ ] filter: Risk level, and "Search analyses"
- [ ] dialog: Pre-Change Risk Analysis (Change Type, Target Group, Credential, Source, Proposed Commands)
- [ ] dialog: Offline Risk Analysis (Change Type, Current Running Config, Proposed Commands)
- [ ] action: Details, then Approve Change
- [ ] dialog: Risk Analysis Details (score, affected devices, Predicted Config Diff)
- [ ] link: empty state with Run an Analysis
- [ ] action: Deployments New Deployment and Refresh
- [ ] filter: Deployment status, and "Search deployments"
- [ ] dialog: New Deployment (Name, Description, Inventory Group, Credential, Change Type, Template, Linked Risk Analysis, Commands, State checks)
- [ ] action: deployment Details, Execute (disabled while approval is pending), and a menu with Rollback and Delete
- [ ] dialog: Deployment Details (Approve and Reject, checkpoints, Correlation, Rollback, Execute, state comparison)
- [ ] dialog: Deployment Correlation, and the live job stream of a deployment
- [ ] action: State Captures Compare Captures, enabled with exactly two ticked
- [ ] action: + Capture State, shown with modify access to `deployments`
- [ ] dialog: Capture State (Devices, Name)
- [ ] action: View Capture, Back to captures, and Load older captures
- [ ] dialog: Capture differences of one device
- [ ] action: Maintenance + New Window, window Edit and Delete
- [ ] dialog: New and Edit Maintenance Window (Name, Description, Start, End, Recurrence, Policy, Weekdays, Scope)
- [ ] link: Maintenance page help and Active badge
- [ ] filter: Change Log Object type, Action, User, From and To
- [ ] link: change log rows with field by field before and after values

### Lab / Digital Twin (`/lab`)

- [ ] gate: needs `lab`
- [ ] link: page help "Pre-Production Change Sandbox"
- [ ] action: New environment
- [ ] dialog: Create lab environment (Name, Description, Shared)
- [ ] link: environment list, with a hint to select an environment
- [ ] action: Add lab device, and Delete environment
- [ ] dialog: Add lab device (initial running config, Create blank, Clone from inventory host ID)
- [ ] link: device table (Hostname, IP, Type, Runtime, Config, Runs, Source) with Delete per device
- [ ] action: select a device to open its simulation panel (Proposed commands, Live mode, Persist resulting config, Simulate)
- [ ] dialog: Lab run detail (Diff, Commands)
- [ ] action: Runtime card Deploy live, Refresh status and Destroy runtime, with the image kind and SSH credential
- [ ] link: Runtime event log
- [ ] action: Drift card Run drift check
- [ ] action: Topologies card Create (name, subnet) and Delete
- [ ] action: topology Deploy, Refresh and Destroy topology
- [ ] action: topology Add member, Remove, Add link, Create link and Remove link
