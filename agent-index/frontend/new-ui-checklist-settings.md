# New interface feature checklist: Settings, Help and sign-in

The rows of [new-ui-checklist.md](new-ui-checklist.md) for Settings, Help, plugin pages and the sign-in page, split out to keep each guide under its size limit. Same row format and ticking rule.

## Settings, Help and sign-in

### Settings (`/settings/:tab?/:sub?`)

- [ ] gate: every signed-in user sees the page; a user who is not an admin gets only Appearance, and Authentication when they hold `credentials`
- [ ] link: admins get a side navigation in five groups (General, Access, Monitoring, Alerts & logs, Data model); the new interface must keep every one of the 26 tabs reachable
- [ ] link: each tab opens with a page help block naming its guide
- [ ] gate: switching tabs with unsaved edits asks "Discard unsaved changes" with Discard changes or Keep editing
- [ ] link: Admin required message when the admin settings cannot be loaded
- [ ] tab: Appearance (Theme, Space Depth Intensity, and the "Try the new interface" switch)
- [ ] tab: Features (Visible features, Save Visibility)
- [ ] tab: Plugins (installed plugins, version, status and load errors)
- [ ] tab: System (Current version, Update channel with Save channel settings, Check now, release notes, update progress panel)
- [ ] action: Install the offered update, and Roll back, each behind a confirmation
- [ ] link: System also holds System health (recent monitoring sweeps, background jobs, an alert link when the poll loop is behind), Job Retention and Change log retention (days, each with its own save), and the update progress panel
- [ ] tab: Users (+ New User, Edit, Reset Password, Delete; marks for Disabled and limited inventory groups)
- [ ] dialog: Create User, Edit User and Reset Password
- [ ] tab: Access Groups (+ New Group, Edit, Delete)
- [ ] dialog: New and Edit access group (members, features with view or modify, device scope)
- [ ] tab: Authentication (Login rules with Save Login Rules, Sign-in provider Local, RADIUS, TACACS+ or LDAP, Default Credential, Service Credential, Single sign-on with OIDC and SAML, Import from URL, Add Mapping, Save Authentication)
- [ ] link: Authentication also holds Device credentials (+ New Credential) and Secret variables (+ New Secret, Usable by), the only part non-admins with `credentials` see
- [ ] dialog: Create Secret Variable, and the delete confirmations for credentials and secret variables
- [ ] tab: Security Check (read only list of warnings, Check again)
- [ ] tab: Secrets Providers (Add secrets provider, Test, Edit, Delete; admin only actions)
- [ ] dialog: secrets provider form and Test reference
- [ ] tab: AI Access (Enable the MCP endpoint, limits, Save AI Access Settings, Create token, Change expiry, Revoke token)
- [ ] dialog: Create token (Name, Owner, Data categories), Copy your token (shown once, Connect a client) and Change expiry
- [ ] tab: Lab Images (Allowed images, Save Allowlist)
- [ ] tab: Discovery (Topology discovery, STP polling, STP root policies, MAC tracking, Discovery crawl)
- [ ] action: Discovery Save Schedule per block, Run Now, and Save Policy
- [ ] dialog: STP root policy (VLAN, Expected Root Bridge ID, Expected Hostname, Enabled) with Delete
- [ ] tab: Monitoring, with the views Polling and alerts, Certificates, Remote pollers and Linux server agents
- [ ] action: Polling and alerts: Poll Now, thresholds, feature monitoring switches, interface history, DHCP pools, alerting and escalation, Save Monitoring Settings
- [ ] action: Certificates: Check certificates on a schedule, Ports, Every, Hosts at once, Timeout, Warning and Critical days, weak key and replaced alerts, Save Certificate Settings
- [ ] action: Certificate overrides for a group or device (For, Group or Device, Checks, Extra ports), Save override and Remove
- [ ] action: Add poller
- [ ] dialog: Add remote poller (Name, Description, When it is offline)
- [ ] dialog: Copy the poller token (shown once, Copy token, token file and start commands)
- [ ] action: poller Rotate token and Delete, each behind a confirmation
- [ ] link: Poller setup guide, and "When a poller goes offline" help
- [ ] action: Enroll a server (Inventory host, Cancel)
- [ ] action: server agent Readings, Rotate token, Revoke, and First page and Next page
- [ ] dialog: Copy the server agent token (shown once, Copy token)
- [ ] dialog: server readings (CPU and memory history range, Filesystems, Required systemd services, Security posture, Package CVEs, Docker image CVEs, Docker containers, Storage health, Posture history)
- [ ] tab: NetFlow (Enabled, ports, retention, Save NetFlow Settings)
- [ ] tab: Syslog & Traps (Receivers, Actions on received messages, TLS settings, client certificate options, Save Receiver Settings)
- [ ] tab: Listener Sources (Allowed sources, Extra networks, Rate limits, Dropped since Plexus started, Save Listener Sources)
- [ ] tab: Notifications (channels table, Routing rules, Escalation policies, public URL)
- [ ] action: Add Channel, and per channel Default switch, test with result badge, Edit and Delete
- [ ] dialog: Add and Edit channel (Channel type, Name, Enabled, type specific fields such as SMTP host, port, From address, Recipients, API key, relay URL; Notice template and rate limit with Title template, Text template, rate limit and period)
- [ ] action: Add Routing Rule, rule Edit, Delete and Stop marker
- [ ] dialog: New and Edit Routing Rule (Name, Sources, Inventory groups, Sites, Send to channels, Enabled, Stop)
- [ ] action: Add Policy, policy Edit and Delete, Default marker
- [ ] dialog: Add and Edit escalation policy (Name, Description, steps with delay and channels or on-call rotation, Repeat the steps, Minutes after the last step)
- [ ] action: Add Rotation, rotation Edit and Delete
- [ ] dialog: Add and Edit on-call rotation (Name, Shift length, First handover, members with the channel each is reached on)
- [ ] action: Public base URL save
- [ ] tab: Webhooks (Add Webhook, Add Header, test result, Edit, Delete, Deliveries)
- [ ] dialog: Add and Edit webhook (Name, Target URL, Enabled, Content type, objects and actions, Only these inventory groups, Signing secret, headers, Timeout, Max retries, Concurrency, Verify TLS certificate)
- [ ] dialog: Deliveries of a webhook (Time, Event, Object, Attempt, Status, HTTP, Latency, Error or response, Redeliver)
- [ ] tab: ChatOps (Bots, User mappings, Job presets, Command log)
- [ ] action: bot setup with Display name, Enabled, stored token and Remove bot
- [ ] action: Add mapping (Platform, Chat user id, Label, Plexus user) and Remove
- [ ] action: Add preset (Preset name, Copy job number, Description, Run with commit), with an Allow commit confirmation, and Delete
- [ ] filter: Command log Platform and Outcome
- [ ] tab: Logging (Enable Syslog Forwarding, Send Test Message, Save Syslog Settings)
- [ ] tab: SIEM (Add Sink, test result, Delete; sink Name, Host, Port, protocol, Enabled, event kinds, Bearer token, Verify TLS certificate, CA and client certificate PEM)
- [ ] tab: Custom Fields & Tags (Custom fields, Tags, Computed fields, Relationships)
- [ ] action: New field, field Edit and Delete
- [ ] dialog: New and Edit field (Label, Key, Type, Applies to, Choices, Order, Required, Help text), with a confirmation before removing values
- [ ] action: New tag, tag Edit and Delete
- [ ] dialog: New and Edit tag (Name, Description, colour Preview)
- [ ] action: New computed field, Edit and Delete
- [ ] dialog: New and Edit computed field (Label, Key, Object type, Template, Description, Display order)
- [ ] action: New relationship, Edit and Delete
- [ ] dialog: New and Edit relationship (Label, Key, Source type, Destination type, Cardinality, Description)
- [ ] tab: Device Model (Manufacturers, Device types, Roles, Lifecycle statuses)
- [ ] action: New manufacturer, New device type (needs a manufacturer first), New role, New status, each with Edit and Delete
- [ ] dialog: New and Edit manufacturer (Name), device type (Manufacturer, Model, Part number, U height), role and lifecycle status (Name, colour Preview, Default for a status)
- [ ] action: Components on a device type
- [ ] dialog: Components of a device type (component templates list with add, edit and delete)
- [ ] tab: Validation Rules (Rules, Check existing data)
- [ ] action: Add rule, rule Edit and Delete
- [ ] dialog: Add and Edit validation rule (Name, Applies to, Field, Rule, Pattern or bounds, Error message, Description, Enabled, Try a value with Test value)
- [ ] action: Check existing data, with an object type filter and a table of objects that break a rule (Object, Type, Problems)
- [ ] tab: Export Templates (Add export template, Export, Edit, Delete)
- [ ] dialog: Add and Edit export template (Name, Object type, MIME type, File extension, Download as a file, template text, Preview with rendered output)
- [ ] tab: Git Sources (Add Git source, Sync now, Edit, Delete)
- [ ] dialog: Add and Edit Git source (Name, Repository URL, Branch, Credential, Provides, Sync every, Enabled)

### Help (`/help/:page?`)

- [ ] gate: no feature, every signed-in user sees it
- [ ] filter: "Search the guides", filters the list by title and searches the text from two characters
- [ ] link: guide list by section, with the current guide marked
- [ ] link: guide article; links between guides and to headings stay in the app, other links open outside
- [ ] link: search results list, each opening its guide

### Plugin page (`/plugins/:name/:pageId`)

- [ ] gate: needs the plugin's own feature; an unavailable page shows "This plugin page is not available."
- [ ] link: page title and description from the plugin
- [ ] link: text, table and form blocks, each in its own card
- [ ] action: form block save, with a saved or error message

### Sign-in page (no route, shown instead of the app)

- [ ] link: sign-in is shown without the top bar or sidebar
- [ ] action: Sign In with Username and Password
- [ ] link: single sign-on buttons, first when single sign-on is the default, with "Use a local account"
- [ ] action: single sign-on error message from a failed sign-in
- [ ] action: Register with Username, Display Name, Password and Confirm Password, only when self registration is on, and a switch back to Sign In
