# New interface feature checklist: Settings, Help and sign-in

The rows of [new-ui-checklist.md](new-ui-checklist.md) for Settings, Help, plugin pages and the sign-in page, split out to keep each guide under its size limit. Same row format and ticking rule.

## Settings, Help and sign-in

### Settings (`/settings/:tab?/:sub?`)

- [x] gate: every signed-in user sees the page; a user who is not an admin gets only Appearance, and Authentication when they hold `credentials`
- [x] link: admins get a side navigation in five groups (General, Access, Monitoring, Alerts & logs, Data model); the new interface must keep every one of the 26 tabs reachable
- [x] link: each tab opens with a page help block naming its guide
- [x] gate: switching tabs with unsaved edits asks "Discard unsaved changes" with Discard changes or Keep editing
- [x] link: Admin required message when the admin settings cannot be loaded
- [x] tab: Appearance (Theme, Space Depth Intensity, and the "Try the new interface" switch)
- [x] tab: Features (Visible features, Save Visibility)
- [x] tab: Plugins (installed plugins, version, status and load errors)
- [x] link: Plugins shows the no-plugins message naming PLEXUS_PLUGINS when none is installed
- [x] tab: System (Current version, Update channel with Save channel settings, Check now, release notes, update progress panel)
- [x] action: Install the offered update, and Roll back, each behind a confirmation
- [x] link: System also holds System health (recent monitoring sweeps, background jobs, an alert link when the poll loop is behind) and the update progress panel
- [x] action: Job Retention and Change log retention (days), each with its own save and saved message, values kept after reload
- [x] tab: Users (+ New User, Edit, Reset Password, Delete; marks for Disabled and limited inventory groups)
- [x] dialog: Create User, Edit User and Reset Password
- [x] tab: Access Groups (+ New Group, Edit, Delete)
- [x] dialog: New and Edit access group (features with view or modify, device scope; members show in the table)
- [x] tab: Authentication (Login rules with Save Login Rules, Sign-in provider Local, RADIUS, TACACS+ or LDAP, Default Credential, Service Credential, Single sign-on with OIDC and SAML, Import from URL, Add Mapping, Save Authentication)
- [x] link: Authentication also holds Device credentials (+ New Credential) and Secret variables (+ New Secret, Usable by), the only part non-admins with `credentials` see
- [x] dialog: Create Secret Variable, and the delete confirmations for credentials and secret variables
- [x] tab: Security Check (read only list of warnings, Check again)
- [x] link: Security Check shows the Last checked time and the warning count above the list
- [x] tab: Secrets Providers (Add secrets provider, Test, Edit, Delete; admin only actions)
- [x] dialog: secrets provider form and Test reference
- [x] tab: AI Access (Enable the MCP endpoint, limits, Save AI Access Settings, Create token, Change expiry, Revoke token)
- [x] dialog: Create token (Name, Owner, Data categories), Copy your token (shown once, Connect a client) and Change expiry
- [x] tab: Lab Images (Allowed images, Save Allowlist)
- [x] tab: Discovery (Topology discovery, STP polling, STP root policies, MAC tracking, Discovery crawl)
- [x] action: Discovery Save Schedule per block, Run Now, and Save Policy
- [x] dialog: STP root policy (VLAN, Expected Root Bridge ID, Expected Hostname, Enabled; an inline form, not a dialog) with a Delete confirmation
- [x] tab: Monitoring, with the views Polling and alerts, Certificates, Remote pollers and Server agents
- [x] action: Polling and alerts: Poll Now, thresholds, feature monitoring switches, interface history, DHCP pools, alerting and escalation
- [x] action: Polling and alerts Save Monitoring Settings, with a saved message and the value kept after reload
- [x] action: Certificates: Check certificates on a schedule, Ports, Every, Hosts at once, Timeout, Warning and Critical days, weak key and replaced alerts, Save Certificate Settings
- [x] action: Certificate overrides for a group or device (For, Group or Device, Checks, Extra ports), Save override and Remove
- [x] action: Add poller
- [x] dialog: Add remote poller (Name, Description, When it is offline)
- [x] dialog: Copy the poller token (shown once, Copy token, token file and start commands)
- [x] action: poller Rotate token and Delete, each behind a confirmation
- [x] link: Poller setup guide, and "When a poller goes offline" help
- [x] action: Enroll a server (Inventory host, Cancel)
- [ ] action: choose Windows Server, download the installer, copy install commands and rotate a Windows token
- [x] action: server agent Readings, Rotate token and Revoke, the last two behind a confirmation
- [x] action: server agents First page and Next page
- [x] dialog: Copy the server agent token (shown once, Copy token)
- [x] dialog: server readings (CPU and memory history range, Filesystems, Required systemd services, Security posture, Package CVEs, Docker image CVEs, Docker containers, Storage health, Posture history)
- [x] tab: NetFlow (Enabled, ports, retention, Save NetFlow Settings)
- [x] link: NetFlow and sFlow collector status chips beside the Enabled switch, and the Aggregation interval field
- [x] tab: Syslog & Traps (Receivers, Actions on received messages, TLS settings, client certificate options, Save Receiver Settings)
- [x] link: Syslog & Traps lists five receivers (Syslog over UDP, TCP and TLS, SNMP traps, Streaming telemetry), each with a Running or Stopped chip and a received count
- [x] tab: Listener Sources (Allowed sources, Extra networks, Rate limits, Dropped since Plexus started, Save Listener Sources)
- [x] tab: Notifications (channels table, Routing rules, Escalation policies, public URL)
- [x] action: Add Channel, and per channel Default switch, test with result badge, Edit and Delete
- [x] dialog: Add and Edit channel (Channel type, Name, Enabled, type specific fields such as SMTP host, port, From address, Recipients, API key, relay URL; Notice template and rate limit with Title template, Text template, rate limit and period)
- [x] action: Add Routing Rule, rule Edit, Delete and Stop marker
- [x] dialog: New and Edit Routing Rule (Name, Sources, Inventory groups, Sites, Send to channels, Enabled, Stop)
- [x] action: Add Policy, policy Edit and Delete, Default marker
- [x] dialog: Add and Edit escalation policy (Name, Description, steps with delay and channels or on-call rotation, Repeat the steps, Minutes after the last step)
- [x] action: Add Rotation, rotation Edit and Delete
- [x] dialog: Add and Edit on-call rotation (Name, Shift length, First handover, members with the channel each is reached on)
- [x] action: Public base URL save
- [x] tab: Webhooks (Add Webhook, Add Header, test result, Edit, Delete, Deliveries)
- [x] dialog: Add and Edit webhook (Name, Target URL, Enabled, Content type, objects and actions, Only these inventory groups, Signing secret, headers, Timeout, Max retries, Concurrency, Verify TLS certificate)
- [x] dialog: Deliveries of a webhook (Time, Event, Object, Attempt, Status, HTTP, Latency, Error or response, Redeliver)
- [x] tab: ChatOps (Bots, User mappings, Job presets, Command log)
- [x] action: bot setup with Display name, Enabled, stored token and Remove bot
- [x] action: Add mapping (Platform, Chat user id, Label, Plexus user) and Remove
- [x] action: Add preset (Preset name, Copy job number, Description, Run with commit), with an Allow commit confirmation, and Delete
- [x] filter: Command log Platform and Outcome
- [x] tab: Logging (Enable Syslog Forwarding, Send Test Message, Save Syslog Settings)
- [x] tab: SIEM (Add Sink, test result, Delete; sink Name, Host, Port, protocol, Enabled, event kinds, Bearer token, Verify TLS certificate, CA and client certificate PEM)
- [x] tab: Custom Fields & Tags (Custom fields, Tags, Computed fields, Relationships)
- [x] action: New field, field Edit and Delete
- [x] dialog: New and Edit field (Label, Key, Type, Applies to, Choices, Order, Required, Help text), with a confirmation before removing values
- [x] action: New tag, tag Edit and Delete
- [x] dialog: New and Edit tag (Name, Description, colour Preview)
- [x] action: New computed field, Edit and Delete
- [x] dialog: New and Edit computed field (Label, Key, Object type, Template, Description, Display order)
- [x] action: New relationship, Edit and Delete
- [x] dialog: New and Edit relationship (Label, Key, Source type, Destination type, Cardinality, Description)
- [x] tab: Device Model (Manufacturers, Device types, Roles, Lifecycle statuses)
- [x] action: New manufacturer, New device type (needs a manufacturer first), New role, New status, each with Edit and Delete
- [x] dialog: New and Edit manufacturer (Name), device type (Manufacturer, Model, Part number, U height), role and lifecycle status (Name, colour Preview, Default for a status)
- [x] action: Components on a device type
- [x] dialog: Components of a device type (component templates list with add, edit and delete)
- [x] tab: Validation Rules (Rules, Check existing data)
- [x] action: Add rule, rule Edit and Delete
- [x] dialog: Add and Edit validation rule (Name, Applies to, Field, Rule, Pattern or bounds, Error message, Description, Enabled, Try a value with Test value)
- [x] action: Check existing data, with an object type filter and a table of objects that break a rule (Object, Type, Problems)
- [x] tab: Export Templates (Add export template, Export, Edit, Delete)
- [x] dialog: Add and Edit export template (Name, Object type, MIME type, File extension, Download as a file, template text, Preview with rendered output)
- [x] tab: Git Sources (Add Git source, Sync now, Edit, Delete)
- [x] dialog: Add and Edit Git source (Name, Repository URL, Branch, Credential, Provides, Sync every, Enabled)

### Help (`/help/:page?`)

- [x] gate: no feature, every signed-in user sees it
- [x] filter: "Search the guides", filters the list by title and searches the text from two characters
- [x] link: guide list by section, with the current guide marked
- [x] link: guide article; links between guides and to headings stay in the app, other links open outside
- [x] link: search results list, each opening its guide

### Plugin page (`/plugins/:name/:pageId`)

- [x] gate: needs the plugin's own feature; an unavailable page shows "This plugin page is not available."
- [x] link: page title and description from the plugin
- [x] link: text, table and form blocks, each in its own card
- [x] action: form block save, with a saved or error message

### Sign-in page (no route, shown instead of the app)

- [x] link: sign-in is shown without the top bar or sidebar
- [x] action: Sign In with Username and Password
- [x] link: single sign-on buttons, first when single sign-on is the default, with "Use a local account"
- [x] action: single sign-on error message from a failed sign-in
- [x] action: Register with Username, Display Name, Password and Confirm Password, only when self registration is on, and a switch back to Sign In
