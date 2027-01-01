# Administration

The **Settings** page is where an admin manages Plexus itself: user
accounts, roles and access groups, sign-in, log and event forwarding,
background discovery and polling, which features show in the menu, and
software updates. This guide walks through each Settings tab. Where a tab
has its own guide, this page gives a short summary and the link.

## Before you start

- **Admin role.** An admin sees all 15 tabs. Any other user sees only
  **Appearance**.
- **The first admin account** is created when the server first starts. See
  [deploy/DEPLOYMENT.md](../deploy/DEPLOYMENT.md) (first login) for how its
  password is set and how to recover it.
- Each tab has its own **Save** button. When you switch tabs with unsaved
  changes, Plexus asks **Discard changes** or **Keep editing**.

## The tabs at a glance

| Tab | What it controls |
|---|---|
| **Appearance** | Theme and background, for this browser only |
| **Users** | Local user accounts, their role, access groups and passwords |
| **Access Groups** | Which features (and devices) a group of users may use |
| **Authentication** | Login rules, sign-in provider, service credentials |
| **Security Check** | Warnings about settings that weaken the install; read-only |
| **Logging** | Forwarding of the application log to syslog |
| **SIEM** | Forwarding of audit events to a SIEM |
| **Discovery** | Topology discovery, the discovery crawl and its finds, STP polling schedules, STP root policies |
| **Monitoring** | Polling switch, interval, retention, CPU and memory thresholds, alert escalation |
| **NetFlow** | The NetFlow, IPFIX and sFlow collector |
| **Syslog & Traps** | The receivers for device syslog messages (UDP, TCP and TLS) and SNMP traps, the syslog TLS certificate, and what a received syslog message triggers |
| **Listener Sources** | Which source addresses the syslog, trap and flow listeners accept, their per-source rate limits and drop counters |
| **Outage Sources** | Outside services asked about a known outage of an ISP or country, user reports about an ISP, or a power outage around a site: on or off, API key and test ([Outside outage sources](meraki-alerts.md#outside-outage-sources)) |
| **Notifications** | Alert notification channels |
| **Features** | Which features appear in the navigation |
| **Custom Fields & Tags** | Extra fields and tags for hosts, groups and IPAM prefixes |
| **Device Model** | Manufacturers, device types, roles and lifecycle statuses |
| **AI Access** | The read-only MCP endpoint and its tokens |
| **Lab Images** | The container images users who are not admins may deploy in the Lab |
| **Ansible Environments** | [Pin and check Ansible versions, collections and Python packages](ansible-environments.md) |
| **ChatOps** | Slack, Webex and Teams bots, Matrix and Session relays, user mappings, job presets and the command log ([chatops.md](chatops.md)) |
| **System** | Version, updates and job history retention |

## Users, roles and access groups

### Roles

There are two roles:

| Role | Can do |
|---|---|
| **Admin** | Everything: every feature, every Settings tab and every admin-only action. |
| **User** | Only the features granted by the user's access groups. No Settings tab except **Appearance**. |

A user who is in no access group has no features. (The **Users** tab shows
such a user as "No groups assigned (full default access)", but the server
grants nothing.)

### Creating a user

1. Open **Settings > Users** and choose **+ New User**.
2. In **Create User Account**, fill in **Username** (at least 3
   characters), **Display Name** (optional; when empty, the server uses the
   username with a capital first letter), **Password** and **Confirm Password** (at least 8 characters).
   **Show passwords** shows what you typed.
3. Choose a **Role** (**User** or **Admin**) and tick the **Access Groups**.
4. Choose **Create**.

Each user card shows the role, the creation date, the access groups and
**Effective Features** (choose **Show** to list them). "Limited to selected
inventory groups" marks a user whose access groups limit the devices they
see.

To change a user, choose **Edit**. **Edit User Account** has **Username**,
**Display Name**, **Role**, **Access Groups** and **Session never
expires**. That last box skips the idle timeout and the 24 hour session
limit; use it only for read-only kiosk accounts such as a NOC wall screen.
It cannot be combined with the **Admin** role: the save is refused (`400`)
when it would turn the box on for an admin or make such an account an
admin (an account that already had both keeps them until one is changed).
A display name is at most 200 characters on one line, whoever sets it; a
user changing their own is audited as `auth` / `profile.update`, and the
`auth` / `user.update` entry of an admin's edit lists what changed (old and
new username, display name, role, never-expiring session, disabled). **Reset
Password** sets a new password (at least 8 characters) on a local account.
**Delete** removes the account after you confirm.

**Account disabled** (in **Edit User Account**) switches an account off
without deleting it; the user card shows **Disabled**. A disabled account
cannot sign in by any method (password, break-glass, RADIUS, TACACS+,
LDAP, OIDC, SAML): the sign-in gets the answer a wrong password gets and
is audited as `auth` / `login.failure` with "account disabled". Its open
sessions end at once, the AI-access (MCP) tokens it owns are refused, and
a directory or IdP sign-in never re-enables or changes it. A chat identity
mapped to it gets no ChatOps access, and work it queued or scheduled
earlier (jobs, backup policies, compliance assignments, upgrade campaigns)
is refused its credential when it starts and fails with "Submitter account
is disabled"; hand such work to another account before disabling. Clearing the
box lets it sign in again; sessions from before it was disabled stay
ended. You cannot disable your own account, and the last enabled admin
cannot be disabled, demoted or deleted (`400`); a disabled admin does not
count as one. Disable an account to cut off a person removed at the
directory or identity provider: until then their Plexus session and AI
access tokens keep working.

### Password rules

- 8 to 256 characters, and not the account's own username. Plexus checks
  no other complexity rule and no list of common passwords.
- A user changes their own password from the user menu, **Change
  Password**. The new password must differ from the current one. After 5
  wrong current passwords in 5 minutes, Plexus refuses further tries for a
  while (requests sent together count one by one; the right password
  clears the count).
- An account flagged for a password change (for example the first admin)
  sees **Password Change Required** and cannot close it. An admin who sets
  a password knows it: `"must_change_password": true` in the body of
  `POST /api/admin/users` or `PUT /api/admin/users/{id}/password` (API
  only) makes the user replace it at the next sign-in.

### Username rules

- 3 to 150 characters, no control characters or line breaks; leading and
  trailing spaces are removed.
- No invisible formatting characters (Unicode format characters such as
  text-direction controls, zero-width spaces, the byte order mark or the
  soft hyphen): they would let one name read as another in the audit log
  and in owner fields. The rule applies when an account is created or
  renamed. An external sign-in (LDAP, RADIUS, TACACS+, OIDC, SAML) that
  would create an account with such a name is refused and audited
  (`auth` / `login.adopt_refused`); an account that already carries such a
  name keeps signing in.
- A name that differs from an existing account's only in case is refused
  (`Admin` next to `admin`), when an admin creates or renames an account
  and at self-registration. Accounts that already differ only in case
  keep working.
- `api-token` is reserved in any case: it is the name the server API token
  acts under, so no account may take it. An external sign-in under that
  name is refused and audited (`auth` / `login.adopt_refused`). `unknown`
  is reserved in the same way: it is what an upgrade campaign records as
  its creator when the server API token created it. An account that
  already carries one of these names keeps working.
- A name that starts with `(deleted` is reserved in the same way: it is how
  Plexus stores the owner of what a deleted user left behind (see
  "What a user owns" under [Rules worth knowing](#rules-worth-knowing)).

### Access groups

An access group grants features. Open **Settings > Access Groups**, choose
**+ New Group**, and fill in **Group Name** (at least 2 characters),
**Description** and **Feature Access**. Feature Access is a grid with one
row per feature and two columns: **View** and **Modify**. Some features are
read only and have no **Modify** box ("Read-only feature: nothing to
modify"). **View** alone is read-only: creating, changing, deleting and
running anything in the feature (launching a job, restoring a backup,
executing a deployment) needs **Modify** as well. A user gets every feature
of every group they are in.

**Device access** chooses **All devices** or **Selected inventory groups**.
The second limits members to some inventory groups and closes many pages to
them. See [object-permissions.md](object-permissions.md).

For the full list of which endpoint needs which feature or role, see
[AUTHORIZATION_MATRIX.md](../AUTHORIZATION_MATRIX.md).

## API tokens

Plexus has two kinds of token. There are no per-user API tokens.

| Token | Where it is set | What it can do |
|---|---|---|
| Server API token | `APP_API_TOKEN` in the server's `.env` ([deploy/DEPLOYMENT.md](../deploy/DEPLOYMENT.md)) | Sent as `X-API-Token: <token>` or `Authorization: Bearer <token>`. Acts as an admin on every `/api/*` route and needs no CSRF token. Federation peers use it. |
| AI access (MCP) token | **Settings > AI Access** | Read-only access to the MCP endpoint only, limited to chosen categories and to what its owner may see. See [ai-access.md](ai-access.md). |

Treat the server API token like a root password. A request that carries it
skips the CSRF check, the per-IP API rate limit and the session limits (idle
timeout, sign-out on change). It is off unless set: `deploy/setup.sh` leaves
`APP_API_TOKEN` empty on a new install. To enable it, run setup with
`--with-api-token` (or `PLEXUS_ENABLE_API_TOKEN=true`, which
`deploy/bootstrap.sh` and the air-gap installer pass on), or put a long
random value in `.env` yourself (`python3 -c "import secrets;
print(secrets.token_urlsafe(48))"`) and run `docker compose up -d`. Clear the
line and restart to turn it off. Installs set up before this change keep the
token they have. `APP_REQUIRE_API_TOKEN=true` forces non-session API calls
to present it.

## Tab by tab

### Appearance

**Theme** and **Space Depth Intensity** (**Off**, **Low**, **Medium**,
**High**). Changes apply at once and are saved in this browser only.

**Try the new interface** (a checkbox at the bottom of the tab) switches the
app to the new layout in this browser: a top bar with the sections
**Dashboard**, **Assets**, **Observe**, **Change** and **Settings**, and a row
of that section's pages under it, in place of the sidebar. The pages, tabs,
buttons and permissions are the same; only the layout changes. The sidebar
stays the default. To go back, clear **Try the new interface** on
**Settings > Appearance**; the sidebar returns at once. The
choice is kept in this browser only, so other browsers and other users keep
the layout they chose.

### Authentication

- **Login Rules.** **Max attempts** (default 5) failed logins from one
  client IP within **Rate window (s)** (default 60) lock that IP out for
  **Lockout time (s)** (default 900). **Rate limit max** (default 10)
  refuses new attempts from an IP after that many failures in the window,
  without a lockout. **Idle timeout (s, 0 = off)** (default 1800, at most
  86400) signs out a session with no user activity for that long. In the
  web interface activity is the user's input (pointer, keyboard, wheel,
  touch): every request reports when that last was, so a page that
  refreshes itself with nobody at it is signed out like one that sends
  nothing. Give a wall display an account with **Session never expires**.
  A request of another client (a script that signed in) is activity
  itself; "API", below, has the header. The session cookie records the
  last activity at most every 60 seconds (every tenth of the idle timeout
  when that is shorter), so a session can end up to that much before the
  full timeout; **Stay signed in** always renews it.
  **External account idle limit (days, 0 = off)** (`external_idle_days`,
  default 90, at most 3650) disables external accounts not used for that
  many days ("Accounts not used for a long time", below). Choose
  **Save Login Rules**. Every save is audited as `auth` /
  `login_rules.update` with the old and new value of each rule that
  changed.
- **What a failed sign-in is told.** A wrong name or password answers
  "Invalid username or password". When the RADIUS, TACACS+ or LDAP server
  does not answer, the caller sees only "Sign-in is temporarily
  unavailable"; which server and what failed is in the `auth` /
  `login.failure` audit entry and the server log. The lockout is on the
  client address, not on an account: everyone behind one address (an
  office NAT, a proxy not listed in `FORWARDED_ALLOW_IPS`) shares it, and
  the message says so. The sign-in name is at most 256 characters; a name
  with a control character or a line break fails like a wrong name and is
  recorded on one line. Audit entries of failed sign-ins hold what was
  typed in the name field, a password typed there by mistake included:
  limit who can read the audit log and the forwarded copies.
- **Sign-ins at once** (fixed, not on the tab). One client address can
  have at most **Max attempts** password sign-ins in progress, and the
  server checks at most 16 passwords at the same time; a request past
  either gets `429` "Too many sign-in attempts at once" and counts as
  neither a failure nor an audit entry. Self-registration, when it is on,
  counts against the anonymous API write limit
  (`APP_API_RATE_LIMIT_MAX_WRITE`). Its "Username already taken" answer
  tells the caller that a name exists, so one client address gets it at
  most **Max attempts** times within the **Lockout time**; after that
  every registration from the address is refused (`429`) until the oldest
  of those answers is that old. Each such answer is audited (`auth` /
  `register.name_taken`). Sign-in from the address is not affected. The
  shipped nginx config adds a
  request rate per address in front of both (see `deploy/DEPLOYMENT.md`).
- **Per-username delay** (fixed, not on the tab). Failed password sign-ins
  also count against the username, from any address and whether or not
  the account exists. The first 3 failures cost nothing; each attempt
  after that waits 1 s, then 2, 4, 8, 16 and at most 30 s before the
  password is checked. It is a delay, never a lock: the right password
  still signs in, after at most 30 s. Parallel attempts for one username
  are spaced by the delay. A successful sign-in, or 15 minutes without a
  failure, clears it. An unknown username costs the same password hash
  and gets the same "Invalid username or password" as a wrong password.
- **Authentication.** **Auth Provider** is **Local**, **RADIUS**,
  **TACACS+** or **LDAP**, each with **Default Access Groups** for new
  users. **Default Credential** is the per-user fallback for jobs launched
  without a credential; **Service Credential** is the one Plexus uses for
  monitoring polls and scheduled discovery. Choose **Save Authentication**.
  Password sign-in uses the saved provider from the next attempt on. Every
  save (the RADIUS, TACACS+, LDAP, OIDC and SAML settings included) is
  audited as `auth` / `auth_config.update` with the old and new value of
  each setting that changed; a secret is only named as changed and a SAML
  certificate is shown as its fingerprint. Provider
  guides: [RADIUS](../RADIUS_CONFIGURATION_GUIDE.md),
  [TACACS+](../TACACS_CONFIGURATION_GUIDE.md), LDAP in
  [deploy/DEPLOYMENT.md](../deploy/DEPLOYMENT.md), and OIDC single sign-on,
  set up on this tab as well, in [sso-oidc.md](sso-oidc.md).
- **Directory connections.** A RADIUS server that has not been set up
  starts with **Require Message-Authenticator** on (CVE-2024-3596): Plexus
  sends the attribute and refuses a reply without it. A server that does
  not send it fails every sign-in as unreachable (local fallback then
  applies); update the server, or turn the setting off for it. LDAP starts
  with **Use SSL** on and port `636`. LDAP without **Use SSL** or **Use
  STARTTLS** sends the bind password and every user's password
  unencrypted: saving it enabled is refused (`400`) unless **Allow clear
  text** is ticked, and no connection is opened without it. Turning SSL or
  STARTTLS on clears the tick, so turning both off later asks again. A
  server that was set up before these defaults keeps its settings across
  an upgrade, clear-text LDAP included, and the security check warns about
  it. In `PUT /api/admin/auth-config`, `radius.enforce_message_authenticator`
  and `ldap.port`, `ldap.use_ssl`, `ldap.allow_cleartext` and
  `ldap.username_attribute` keep their saved value when left out.
- **Security check.** The sign-in settings that weaken the install are
  listed under **Settings > Security Check**
  ([Security Check](#security-check), below).
- **Server address check.** An enabled RADIUS, TACACS+ or LDAP server
  passes the outbound address guard
  ([webhooks.md](webhooks.md#outbound-address-check)) when a save turns it
  on or changes it (`400` naming the guard) and before each login (the
  login then fails as for an unreachable server). A cloud metadata address
  is always refused, a name that does not resolve too, and a private
  address when `APP_SSRF_BLOCK_PRIVATE=true`; list a trusted server in
  `APP_SSRF_ALLOW`.
- **Stored secrets.** The RADIUS and TACACS+ secrets, the LDAP bind
  password and the OIDC client secret are shown masked. Saving the mask
  keeps a secret only while its server stays the same: a new server or
  port, changed LDAP TLS settings, or a new OIDC issuer host needs the
  secret typed again (the save is refused with `400` otherwise). These
  secrets, the SNMP communities and v3 keys of SNMP profiles, the SIEM sink
  tokens and the notification channel secrets are stored encrypted in the
  database (`auth_settings`, with the key in `netcontrol.key`). Rows saved
  by an older release are encrypted the first time the server starts.
  OPNsense config backups are stored encrypted with the same key (the
  masked text stays readable): without the original `netcontrol.key` their
  raw `config.xml` cannot be downloaded. Back the key up with the database.
- **External accounts.** An LDAP, RADIUS, TACACS+, OIDC or SAML sign-in
  creates its Plexus account on first use and records the provider on it.
  It signs in to an existing account only when that account was created by
  (or already belongs to) the same provider, and for OIDC and SAML only
  with the subject bound to it. A local account, or one another provider
  manages, with the same username is never taken over: the sign-in is
  refused with "Invalid username or password" (SSO: the generic sign-in
  error) and audited as `auth` / `login.adopt_refused`. Local admins keep
  signing in with their local password (break-glass, below). For LDAP,
  RADIUS and TACACS+ the username is matched to the provider's existing
  account without regard to case, as those directories do: `ALICE` signs
  in to the account `alice` and is shown under that stored name, instead
  of becoming a second account. Where accounts that differ only in case
  exist from before, each keeps signing in with its exact spelling and
  any other spelling is refused (`login.adopt_refused`, "several accounts
  differ only in case"): delete the duplicates. OIDC and SAML names stay
  exact; those accounts are bound to the IdP subject, and the subject
  finds the account when the IdP changes the person's username. An LDAP
  account is bound to its directory entry: the first sign-in that reads
  the entry stores its `objectGUID` (Active Directory) or `entryUUID`
  (OpenLDAP and others) on the account, and a later sign-in under the same
  name from another entry is refused with "Invalid username or password"
  and audited (`login.adopt_refused`, "directory entry does not match the
  bound entry"). So a login name the directory gives to a new person does
  not open the previous person's account. Delete the old account to let
  the new person in (the next sign-in creates a fresh one), or, when the
  same person's entry was created again, tick **Forget sign-in binding**
  in Edit User Account (`PUT /api/admin/users/{id}` with
  `{"forget_sign_in_binding": true}`): the account keeps its role, groups
  and objects, its open sessions end, the next sign-in under its name
  binds it again, and the audit log gets `auth` / `user.binding_forgotten`.
  The box is shown for an account that is bound (`sign_in_bound` in
  `GET /api/admin/users`), SSO accounts included. The entry also finds
  the account: a sign-in from an entry an account is bound to goes to that
  account under its stored name, whatever name was typed. A person the
  directory renamed keeps their account, and another form of a name the
  User Search Filter accepts makes no second account, so it is no way
  around an account that was disabled. Each such sign-in is audited as
  `auth` / `login.ldap_username_changed`; rename the account under Edit
  User Account to end the entries. Where several accounts are bound to one
  entry (one per form of the name, from earlier versions), each keeps
  signing in under its own name and any other name is refused
  (`login.adopt_refused`, "several accounts are bound to this directory
  entry"): delete the duplicates. An
  account from before this binding is bound at its next sign-in. Nothing
  is checked when the sign-in reads no identifier: a direct bind without
  a Base DN, or a directory that sends neither attribute. RADIUS and
  TACACS+ carry no such identifier, so those accounts rest on the
  username alone. An LDAP
  account is named as the person typed their name unless **Username
  Attribute** (for example `sAMAccountName` or `uid`) is set: then the
  entry's value names the account, so a filter that accepts both a logon
  name and a mail address gives one person one account, and an entry
  without the attribute is refused. Setting it later gives people who
  used to type another form of their name a new account (their old one
  stays until an admin deletes it); a sign-in that reads no entry (a
  direct bind without a Base DN) keeps the typed name. An account created
  by an external sign-in before Plexus recorded providers, and not signed
  in through it since, looks like a local account and is refused too:
  delete it (the next sign-in recreates it with the default access groups)
  or set its provider with `PUT /api/admin/users/{id}` and
  `{"auth_provider": "ldap"}` (`local`, `ldap`, `radius`, `tacacs`, `oidc`
  or `saml`; API only). Changing the provider is how an admin hands an
  existing account to an external sign-in on purpose: it forgets the SSO
  subject or LDAP entry bound to the account (the next OIDC, SAML or LDAP
  sign-in binds its own), clears the account's local password, ends the account's open
  sessions and is audited as `auth` / `user.provider_change`. The password
  is cleared in both directions: an account set back to `local` has none
  until an admin sets one (**Reset password**). `GET /api/admin/users`
  shows each account's `auth_provider`.
- **LDAP sign-in without a service account.** With a **User DN
  Template**, or with no Bind DN (Plexus then binds as `name@domain`,
  the domain taken from the Base DN, or as the plain name), the person's
  password is tried first and their entry is read afterwards. Plexus
  ties that entry, and the name typed, to the account the directory
  bound. A template that gives a DN binds as exactly one entry, and
  that entry is read (with a Base DN set); the User Search Filter
  chooses nothing. Where the directory names the bound account (Active
  Directory does), the entry the User Search Filter finds must be that
  account's, and a sign-in that finds no entry is accepted only when
  the name typed is the account name (`sAMAccountName`): Active
  Directory also binds other forms of a person's name, and each would
  otherwise become an account of its own. Where the directory does not
  say who is bound, the entry found must accept the same password (one
  more bind; when it is refused, the directory counts a failed attempt
  on that entry). A sign-in refused by these rules gets "Invalid
  username or password", and the server log has a warning that starts
  `ldap: refusing the sign-in`. A person whose logon name (the part
  before `@`) differs from their account name signs in with the account
  name, or the User Search Filter is set to find them by what they type
  (for example `(userPrincipalName={username}@example.com)`). A bind
  with the plain name to a directory that neither names the bound
  account nor has an entry to read is taken as typed: use a service
  account or a User DN Template there.
- **LDAP accounts are re-checked.** When LDAP is the sign-in provider and
  it finds users with a service account (Bind DN, Bind Password and Base
  DN set, no User DN Template), Plexus checks every enabled LDAP account
  that is bound to a directory entry against the directory every **Directory
  re-check** minutes (LDAP settings, default 60, 5 to 1440; 0 turns it
  off). The check binds once as the service account and looks for the
  bound entry (by `objectGUID` or `entryUUID`) that still matches the User
  Search Filter. An entry that is gone, or that the directory marks
  disabled (`userAccountControl` with the disabled bit, `nsAccountLock`
  true, or `pwdAccountLockedTime` set to `000001010000Z`, the password
  policy's "locked until an admin unlocks it"), or whose end date has
  passed (`accountExpires`, `shadowExpire` or `krbPrincipalExpiration`),
  counts as a miss. A lockout that ends by itself (too many wrong
  passwords) is not a miss: nothing here re-enables an account, so
  anyone able to type wrong passwords at the directory could otherwise
  get a Plexus account disabled. The service account needs read access
  to these attributes; one it cannot read counts as in order. After a miss
  in two checks in a row the account
  is disabled: its sessions end, its AI access tokens are refused, and the
  audit log gets `auth` / `user.directory_disabled` with the reason. An
  admin who is no longer in the Admin Group DN loses the admin role
  (`user.directory_demoted`); a new admin waits for their next sign-in.
  The last enabled admin is never disabled or demoted
  (`user.directory_disable_refused`, `user.directory_demote_refused`). When
  the directory cannot be asked (server down, wrong service password, bad
  filter) the check changes nothing and logs a warning. When one check
  would disable more than 5 accounts, or more than a quarter of the
  accounts it checked, it disables nobody, writes `ldap.recheck_refused`
  and the security check warns until a later check passes. The same holds
  for a check that finds none of the accounts it checked: nothing tells a
  directory without these people from a search that finds nobody any more
  (a changed Base DN or filter, an access rule on the service account).
  So where every bound LDAP account is gone at once (one LDAP user, for
  example), an admin disables the accounts by hand. An admin is demoted
  only in a check that found at least one account in the Admin Group DN,
  so a service account that cannot read group membership demotes nobody.
  A first miss and a stopped check are kept in the database: a restart
  does not start the count again, and where several Plexus processes
  share one database, one of them does the check of an interval and all
  of them show the warning. Nothing is
  re-enabled on its own: an admin clears **Account disabled** in Edit User
  Account. Accounts not yet bound to an entry are checked after their next
  sign-in. In the direct-bind modes there is no service account, so no
  check runs, and the security check says so. RADIUS, TACACS+, OIDC and
  SAML accounts are not re-checked.
- **A sign-in that is no longer used.** RADIUS, TACACS+ and LDAP are in
  use while they are the chosen provider and enabled; OIDC and SAML while
  they are enabled. When a save of the authentication settings stops
  using one (another provider chosen, or the provider switched off), its
  accounts can no longer sign in, and Plexus ends their open sessions
  (audited as `auth` / `sign_in.sessions_ended` with the number of
  accounts). The admin who saves keeps their own session, so the change
  can be undone. Apart from that save, a session of an account that is
  not an admin is refused for as long as its sign-in is not in use,
  however the settings came to change (a restored database, for example);
  an admin's session runs out at the usual limit. AI access tokens owned
  by such an account are refused
  for as long as its sign-in is not in use and work again when it is.
  The same holds for work that runs in its name without a session, an
  admin's included: a queued job, a backup policy or another schedule it
  created is refused its credential when it starts (audited as
  `credential` / `use_denied`, "Submitter account belongs to a sign-in
  that is not in use"), and a chat identity mapped to it counts as not
  linked. Hand such schedules to an account that can sign in before a
  provider is taken out of use.
  The security check names the enabled accounts of a sign-in that is not
  in use: disable or delete those of people who left, and give the others
  another sign-in (`auth_provider`, above).
- **Accounts not used for a long time.** An enabled LDAP, RADIUS,
  TACACS+, OIDC or SAML account with no activity for **External account
  idle limit** days (Login Rules, `external_idle_days`, default 90) is
  disabled, its open sessions end, and the change is audited as `auth` /
  `user.idle_disabled` by `scheduler` with the last activity and the
  limit. Activity is the latest of the last sign-in, the last use of an AI
  access token the account owns that is not revoked, and the time the
  account was created. Local accounts and accounts whose session never
  expires are exempt, and the last enabled admin is never disabled
  (audited once as `auth` / `user.idle_kept`). The check runs every hour;
  0 turns the rule off. A stricter limit (a lower number, or the rule
  switched on) applies 24 hours after the change, and the limit from
  before keeps applying until then: the change is audited as `auth` /
  `idle_rule.limit_stricter` with the time it applies and the number of
  accounts past it, and the security check names those accounts, so a
  mistyped number can be taken back. A higher limit applies at once.
  One hourly check disables at most 5 accounts, or a quarter of the
  external accounts if that is more. With more than that past the limit
  it disables nobody for 24 hours, counted from the check that first saw
  them (audited as `auth` / `idle_rule.run_held`) or from the change of
  the limit that announced the number, and the security check names the
  accounts and the time. That many at once follow a lowered limit, a
  database restored from an old backup or a server clock that jumped:
  raise the limit or set it to 0 before then to keep the accounts.
  After an upgrade the
  clock of existing accounts starts at the upgrade. The security check
  warns when the rule is off while external accounts exist, names the
  accounts disabled within 14 days (with a limit under 28 days, in the
  second half of it), and names accounts past the limit that are still
  enabled. An admin re-enables an account by clearing
  **Account disabled** under Edit User Account, which restarts its clock;
  so does handing it to another sign-in provider.
- **People removed at the directory or IdP.** Apart from the LDAP check
  and the idle rule above, Plexus does not ask the provider again after a
  sign-in, so a person removed or locked there keeps their open Plexus
  session and the AI-access tokens they own until an admin acts or the
  idle limit has passed. Tick **Account
  disabled** on their account (Users, above,
  or `PUT /api/admin/users/{id}` with `{"disabled": true}`): the session
  ends at once, the tokens are refused, and any later sign-in is refused
  even when the provider accepts it.
- **Local passwords belong to local accounts.** Plexus accepts a password
  it holds only for an account whose provider is Local. An account an
  external provider manages is signed in by that provider alone: not by
  the local provider, not through local fallback and not as break-glass,
  whatever its role. An admin cannot set a password on it (`400`; set its
  provider to `local` first), and its own **Change password** is refused
  (`400`): the password is changed at the provider.
  `scripts/reset_admin_password.py` run for such an account makes it a
  local account and says so.
- **Break-glass local admin.** A local account with the admin role signs
  in with its local password whatever the provider is, and even with
  local fallback off, so a broken RADIUS, TACACS+, LDAP or SSO setup
  cannot lock everyone out. Only an account whose provider is Local
  counts: an admin account that a directory or SSO sign-in created is not
  a break-glass account, so keep at least one admin that was created in
  Plexus. The consequence: that password is checked by
  Plexus alone. It is not subject to the directory's lockout or password
  policy, nor to the multi-factor step of an IdP, and disabling a person
  in the directory does not disable their local admin account. Keep one
  or two such accounts with long random passwords, stored where the
  on-call can reach them, and review the `auth` / `login.success` audit
  entries with `source=local-admin-breakglass`. `PLEXUS_BREAKGLASS_LOCAL_ADMIN=false`
  in the server's `.env` turns the path off: local admins then sign in
  only when the provider is **Local** or through the provider's local
  fallback, and a provider outage with fallback off needs
  `scripts/reset_admin_password.py` or a database change to recover.
- **Service Credentials.** **+ Add Service Credential** stores a **Name**,
  **Username**, **Password** and optional **Enable Secret** that only
  admins can create or change.
- **Deleting a credential.** **Delete** on a service or device credential
  first shows where it is used. Queued or running jobs that use it block
  the delete: the dialog names them and offers only **Close** until they
  are cancelled or finish. Otherwise it lists what is deleted with it
  (backup policies, compliance assignments, deployments), what keeps going
  without it (finished jobs, git sources, sync connections, the discovery
  credential of inventory groups) and what stops working until another
  credential is chosen (FDM hosts, lab devices, upgrade campaigns that are
  not finished, the **Default Credential** and **Service Credential**
  settings). See [Running jobs](jobs.md#deleting-a-credential).

### Security Check

**Settings > Security Check** (admin) shows the security-related settings
Plexus is running with, grouped as transport, session cookie, CORS and API
authentication, and lists warnings for the running configuration above
them; **Check again** runs it again. The same check is
`GET /api/admin/security-check` (admin). Nothing is changed on this tab:
fix what a warning names, then check again.

For sign-in it warns while RADIUS is enabled without **Require
Message-Authenticator** (CVE-2024-3596), while LDAP is enabled without
**Use SSL** or **Use STARTTLS** or with certificate verification below
`demand`, while the LDAP user search filter matches the sign-in name
against more than one attribute with no **Username Attribute** set, while
OIDC names accounts by `email` with **Allow unverified email** on, while a
provider's default role is `admin`, and while the session cookie is issued
without `Secure`. It also names the secret variables that have nothing
ticked under **Usable by**, which every user who can run a job may use
([jobs.md](jobs.md#who-may-use-a-secret-variable)); the first ten names
are listed and the rest counted. It names the instruction sets (templates)
and playbooks that reference a secret variable with a **Usable by** rule
but have no recorded saver: they were saved before a save checked that the
person saving may use every secret the text names, so nobody knows whether
that was allowed. Open and save each one (an instruction set's body, or a
playbook's inputs): the save runs that check and records you as the saver,
and the row is no longer named. Rows a Git source owns are not named. In
the same way it names the active AI
access tokens that have no expiry date
([ai-access.md](ai-access.md#creating-and-revoking-tokens)).
`cookies.session_cookie_secure` is the flag the cookie really carries
(`APP_COOKIE_SECURE` or `APP_HTTPS`), at sign-in and on every refresh.

### Logging

Sends the Plexus application log to a syslog server. Tick **Enable Syslog
Forwarding**, then set **Host**, **Port** (1 to 65535), **Protocol** (UDP or
TCP), **Facility**, **Level** (the lowest level sent: DEBUG, INFO, WARNING,
ERROR or CRITICAL) and **App Name**. Choose **Save Syslog Settings**, then
**Send Test Message**. A host is required when forwarding is on, and it
passes the outbound address guard
([webhooks.md](webhooks.md#outbound-address-check)) when saved and when
the forwarder starts: a refused host is a `400` naming the guard.

Every line Plexus logs, to the console and to this forwarder, is redacted
first, and so are the before and after values in the change log. The value
under a secret key name is masked (`password`, `secret`, `token`,
`api_key`, `authorization`, `community`, `psk`, `private_key`,
`passphrase`, `routing_key`, `credential`, ...), in `key=value`,
`key: value` and JSON `"key": "value"` form, as are `password x` and
`secret 5 x` in device configuration, `Bearer` and `Basic` credentials and
`snmp-server community x`. A name that only references a secret stays
readable (`credential_id`, `token_count`, `community_list`,
`secret_variables`), and so do `true`, `false` and empty values.

### SIEM

Sends every audit event to one or more SIEM sinks over UDP, TCP, TLS or
HTTPS, in CEF or ECS JSON, with a severity floor per sink. See
[audit-log.md](audit-log.md#forwarding-to-a-siem).

### Discovery

- **Topology Discovery:** **Enable scheduled topology discovery** and
  **Interval (seconds)**, then **Save Schedule**. **Run Now** runs one
  discovery.
- **MAC Tracking:** **Collect MAC and ARP tables on a schedule** and
  **Interval (seconds)** (default 1800), then **Save Schedule**. See
  [Collect on a schedule](network-tools.md#collect-on-a-schedule).
- **Discovery Crawl:** the seed groups and devices, **Hop limit**,
  **Address ranges**, **Device limit** and **Crawl on a schedule**, then
  **Save Crawl**; **Crawl Now** crawls once. **Crawl finds** lists the
  devices it found outside the inventory to add to a group or dismiss. See
  [Discovery](discovery.md#crawl-from-seed-devices).
- **STP Polling:** **Enable scheduled STP polling**, **Poll all VLANs** (or
  one **VLAN ID**), **Interval (seconds)** and **Max VLANs** (1 to 256,
  default 64), then **Save Schedule**. **Run Now** polls once.
- **STP Root Policies:** per **Group** and **VLAN**, the **Expected Root
  Bridge ID** (for example `32768.aabb.ccdd.eeff`) and **Expected
  Hostname**, then **Save Policy**.

The topology and STP schedules are off by default with a 3600-second interval. The server
keeps both intervals between 300 and 86400 seconds, even though the form
accepts 60.

### Monitoring

Use **Server agents** to enroll inventory servers, download the Windows
installer, view readings, rotate tokens or revoke access. See
[Windows Server monitoring](windows-server-monitoring.md) and
[Linux server monitoring](linux-server-monitoring.md).

**Enabled** (off by default), **Collect routes**, **Collect VPN**,
**Escalation enabled**, **Interval (s)** (default 300; 60 to 86400),
**Retention (days)** of raw poll results (default 30; 1 to 365), **Syslog
and trap retention (days)** of the received syslog messages and SNMP traps
(`event_retention_days`, default 30; 1 to 3650; see
[Events](monitoring.md#events)), **CPU
threshold (%)** and **Memory threshold (%)** (default 90; 1 to 100),
**Cooldown (min)** (default 15; 1 to 1440), **Escalate after (min)**
(default 30; 5 to 1440) and **Escalation check (s)** (default 60; 30 to 3600).
**Group alerts into incidents** (on by default) and **Incident window (min)**
(default 10; 1 to 240) group the alerts of one event into one
[incident](monitoring.md#incidents) with one notice.
**Run show commands when an alert is raised** (off by default) and **Run them
for** (default **Critical alerts**) collect the
[show command output of a new alert](monitoring.md#run-the-show-commands-of-an-alert)
with the service credential.
**SSH read interval (s)** (`cli_poll_interval_seconds`, default 900; saved no
lower than **Interval (s)**, up to 86400) is how often the SSH part of the
poll runs, and **Full route table interval (s)**
(`route_full_interval_seconds`, default 900; 0 to 86400) is how often that
read takes the whole route table instead of its summary (a changed route
count takes it at once); 0 takes it at every SSH read. See [Monitoring](monitoring.md#how-a-host-is-polled). Choose
**Save Monitoring Settings**. **Poll Now** runs one poll with the saved
settings. Retention of
other monitoring data is in [DATA_RETENTION.md](../DATA_RETENTION.md).

### NetFlow

Turns the flow collector on (**Enabled**), sets **NetFlow / IPFIX port**
(default 2055) and **sFlow port** (default 6343, 0 turns sFlow off), raw and
summary retention and the aggregation interval. Saving rebinds the
listeners without a restart. See [flow-collector.md](flow-collector.md).

### Syslog & Traps

The receivers for syslog messages and SNMP traps that devices send to
Plexus (not the **Logging** tab, which forwards Plexus's own log). Each
receiver has **Enabled** (off by default) and a **UDP port**: syslog 1514,
traps 10162. Both are unprivileged ports, because Plexus runs as a non-root
user. Choose **Save Receiver Settings**: each receiver is started, stopped or
moved to its new port right away, and an enabled receiver starts again with
Plexus. A port that cannot be bound (another program holds it) is logged and
the receiver shows **Stopped**.

Each receiver shows **Running on UDP** with its port, or **Stopped**, and since it
last started: **Received** messages, **Last message** and **Unreadable**
messages (ones that could not be parsed). Below them are the traps and the
syslog messages dropped since Plexus started because their write buffer was
full. Traps and syslog have a buffer each (10,000 events), so a syslog flood
never drops a trap; `GET /api/admin/metrics/receivers/config` gives
`trap_events_dropped`, `syslog_events_dropped`, `trap_events_pending` and
`syslog_events_pending` (`events_dropped` and `events_pending` are their
sums).

Four switches set what a received syslog message or trap does:

- **Raise alerts from syslog rules**: a message that matches a syslog alert
  rule raises a monitoring alert.
- **Raise alerts from SNMP trap rules**: a trap from an inventory host,
  with that host's SNMP community (SNMPv3: authenticated with the host's
  SNMPv3 poll user), that matches a built-in or custom trap rule raises
  or resolves a monitoring alert (metric `trap_<rule>`, see
  [SNMP Traps](snmp-traps.md)). A Cisco `clogMessageGenerated` trap's
  syslog line follows the syslog switch above instead.
- **Back up the config on a change message**: a configuration-change
  message or trap starts a config backup and drift check of the sending
  host.
- **Re-poll on link down, module down or reload**: a link-down, module down / back
  online or reload message, or a trap that names a state change, polls the
  sending host at once.

All four are on by default. Received events are listed in
[Monitoring > Events](monitoring.md#events), traps with their name and
decoded varbinds. The trap receiver answers an SNMPv2c inform with the
Response its sender waits for. An SNMPv3 trap from an inventory host is
decoded with that host's SNMPv3 poll user, and dropped when it fails the
SNMPv3 checks ([snmp-traps.md](snmp-traps.md#snmpv3)). An SNMPv3 inform from
an inventory host is checked the same way against the trap receiver's own
SNMPv3 engine and answered with its Response
([snmp-traps.md](snmp-traps.md#snmpv3-informs)). The trap receiver's
counters show **Wrong community** and **SNMPv3 refused** drops since Plexus
started.

The trap receiver listens on IPv6 as well as IPv4, on the same port (a
second socket); a host without IPv6 logs that and keeps listening on IPv4.
The syslog receivers listen on IPv4 only.

`GET /api/admin/metrics/receivers/config` also returns the trap receiver's
SNMPv3 engine, for configuring devices that send SNMPv3 informs:

| Field | Meaning |
|---|---|
| `trap_engine_id` | The receiver's snmpEngineID (hex), generated once and kept. Empty while the trap receiver is stopped or its engine could not start. |
| `trap_engine_boots` | snmpEngineBoots, incremented each time the trap receiver starts listening. |
| `trap_v3_informs_answered` | SNMPv3 informs answered with a Response since the receiver started. |
| `trap_v3_reports_sent` | Reports sent (engine ID discovery and time synchronization). |
| `trap_usm_unknown_engine_ids` | usmStatsUnknownEngineIDs: discovery probes and messages for another engine ID. |
| `trap_usm_not_in_time_windows` | usmStatsNotInTimeWindows: informs outside the time window, answered with the Report the sender resynchronizes with. These are not counted as **SNMPv3 refused**. |
| `trap_ipv6_listening` | Whether the trap receiver's IPv6 socket is bound. |

Syslog can also arrive over TCP and TLS, whose source address cannot be
forged ([syslog-rules.md](syslog-rules.md#transports)):

- **Syslog over TCP**: **Enabled** (off by default) and a **TCP port**
  (1514; the same number as the UDP port is fine).
- **Syslog over TLS**: **Enabled** (off by default), a **TCP port** (6514)
  and **Require client certificates** (mutual TLS, off by default). It
  needs a server certificate, generated (self-signed) or uploaded with its
  key in the same section, and **Require client certificates** needs a
  stored client CA. The private key is encrypted at rest and never shown
  again. A new certificate or client CA restarts the TLS listener (open
  TLS connections drop).
- **Act on UDP messages** (on by default): off, syslog that arrived over
  UDP is stored but raises, resolves and triggers nothing. It can be
  turned off only while the TCP or TLS listener is on.

Each stream listener shows whether it runs and on which port, and since it
last started: received messages, errors, the last message, connections
open now and connections refused (over the limit of 1024, or 8 per source
address), and why an enabled TLS listener could not start. Saving is
refused (400) when the TCP and TLS listeners share a port, TLS is enabled
without a certificate, client certificates are required without a client
CA, or UDP actions are turned off without a TCP or TLS listener.

**Streaming telemetry**: **Enabled** (off by default) and a **TCP port**
(57500). Devices dial out their model-driven telemetry to it over gRPC;
its samples join the poll's charts
([monitoring.md](monitoring.md#streaming-telemetry)). It shows whether it
runs and, since it last started, the messages received, unreadable
messages, samples stored, messages on a path Plexus does not read, messages
from an allowed source that is no inventory host, streams refused by the
source allowlist and open streams. Saving is refused (400) when it shares a
TCP port with an enabled syslog TCP or TLS listener.

In Docker, `docker-compose.yml` publishes host port 162 to the trap
receiver's 10162 and 1514 to the syslog receiver's 1514, so devices send
traps to 162 and syslog to 1514. It also publishes 1514/tcp and 6514/tcp
for syslog over TCP and TLS, and 57500/tcp for streaming telemetry. For devices that can only send syslog to
UDP 514, add `"514:1514/udp"` to the `plexus` service's `ports`. A port
changed here needs the matching container port in `docker-compose.yml`, and
the firewall must let the devices reach the host port
([deploy/FIREWALL.md](../deploy/FIREWALL.md)).

### Listener sources

UDP source addresses can be forged, so the trap receiver, the syslog
receiver, the flow collector and the streaming telemetry receiver share one
source allowlist and a per-source rate limit
(`netcontrol/listener_sources.py`). A telemetry stream from a source the
allowlist refuses is closed as it opens. Set them on the
**Listener Sources** tab (under **Monitoring**, below **Syslog & Traps**)
and choose **Save Listener Sources**; they apply to the next datagram,
without a restart.

| Field (API key) | Default | Meaning |
|---|---|---|
| **Accept datagrams from** (`policy`) | **Inventory hosts and extra networks** (`inventory`) | `inventory`: a datagram is processed only when its source is an inventory host address (a host's primary IP or a recorded interface IP) or is in **Extra networks**. **Any source** (`any`): every source, as before. |
| **Extra networks** (`extra_cidrs`) | none | One IP address or network per line, accepted in addition to the inventory hosts, up to 256. For a flow exporter, firewall or log relay that is not an inventory host. |
| **SNMP traps** (`trap_rate_limit`) | 100 | SNMP trap datagrams per second per source address. |
| **Syslog** (`syslog_rate_limit`) | 1000 | Syslog datagrams per second per source address. |
| **NetFlow / IPFIX / sFlow** (`flow_rate_limit`) | 5000 | NetFlow / IPFIX / sFlow datagrams per second per source address. |
| **Streaming telemetry** (`telemetry_rate_limit`) | 1000 | Telemetry messages per second per source address, over all its streams. |

A rate limit of 0 turns it off; the largest is 1,000,000. A source may
send a burst of two seconds' worth of its limit. The tab checks each
network and rate limit before it saves, warns when **Any source** is
chosen or when no inventory address and no extra network is known (every
datagram would be dropped), and shows the number of inventory host
addresses known now. A network with host bits set (`192.0.2.5/24`) is
saved as its network (`192.0.2.0/24`).

The same settings are read and changed with `GET` /
`PUT /api/admin/listener-sources` (admin only; a field left out keeps its
saved value, an invalid network or policy is refused with 422, and every
change, from the tab or the API, is audited as
`listener_sources.updated`):

```bash
curl http://localhost:8080/api/admin/listener-sources
curl -X PUT http://localhost:8080/api/admin/listener-sources \
  -H "Content-Type: application/json" \
  -d '{"extra_cidrs": ["198.51.100.0/24"]}'
```

The inventory addresses are cached in memory: loaded when a listener
starts, after every host add, edit or delete, and in the background at
most once a minute while datagrams arrive. A datagram never causes a
database query.

A dropped datagram is not parsed and not counted as **Received**. Each
listener counts its drops since Plexus started: `dropped_source` (not an
allowed source), `dropped_rate` (over the rate limit) and, for traps,
`dropped_community` (wrong SNMP community, see
[snmp-traps.md](snmp-traps.md#intake)) and `dropped_v3` (an SNMPv3 trap
or inform from an inventory host that fails the SNMPv3 checks: user, security level,
authentication, time window, replay or decryption, see
[snmp-traps.md](snmp-traps.md#snmpv3); the reason is logged at debug
level). They are in the GET response above, in
`GET /api/admin/metrics/receivers/config` (`syslog_dropped_source`,
`trap_dropped_rate`, `trap_dropped_community`, `trap_dropped_v3`, ...) and
in the flow
collector's `GET /api/flows/status` and `/api/admin/flows/config`. The
**Dropped since Plexus started** table of the **Listener Sources** tab shows
them per listener (refreshed every 15 seconds), with a count above zero
marked, and the number of source addresses the rate limit tracks. Each
listener tracks one per inventory address plus 4,096 others
(`max_tracked_sources`), so a large fleet never loses a host's rate limit
to a flood of other sources; the least recently seen others go first. Drops are
logged at warning level at most once a minute per listener, with the count
since the last line.

**Upgrading:** sources that are not inventory hosts are dropped by default.
A device that sends syslog, traps or flows from an address Plexus does not
know (not its primary IP and not a recorded interface IP) is silent after
the upgrade until its address is added to the host (or recorded by
discovery), its network is added to **Extra networks**, or **Accept
datagrams from** is set to **Any source**. The drop counters and the log
line name the case.

### Notifications

Email, PagerDuty, webhook and Microsoft Teams channels for monitoring
alerts, and which channels are the default. See
[alert-notification-channels.md](alert-notification-channels.md).

### Features

One checkbox per feature. Untick a feature and choose **Save Visibility**
to remove it from the navigation for every user, admins included. Hiding
does not disable the feature: its pages and API still work for users who
have it. Cloud Visibility and Federation are hidden on a fresh install.

### Custom Fields & Tags

Extra fields and tags for hosts, inventory groups and IPAM prefixes. See
[custom-fields-and-tags.md](custom-fields-and-tags.md).

### Device Model

The lists of manufacturers, device types, roles and lifecycle statuses
that hosts link to. See [device-model.md](device-model.md).

### AI Access

**Enable the MCP endpoint**, set its limits, and create or revoke tokens.
**Change expiry** on an active token's row sets a new expiry date, from
today to at most 365 days from today; an expired token cannot be changed,
create a new one instead. On upgrade, every active token that had no expiry
date gets one 90 days from the day of the upgrade. See
[ai-access.md](ai-access.md).

### Lab Images

The lab image allowlist: the container images users who are not admins
may deploy as live Lab devices and topologies, one entry per line. An entry
for a privileged node kind (`ceos`, `arista_ceos`, `vr-*`) must name it:
`ceos=registry.example.com/arista/ceos`. Choose **Save Allowlist** to store
it. See [lab-mode.md](lab-mode.md#lab-image-allowlist) for what an entry
matches.

### System

- **Current version** shows the **Version** and the **Git SHA**.
- **Update channel:** **Source** is **GitHub Releases (stable)**, **Edge
  (latest build of main)**, **Git (build a branch on the host)** or
  **Disabled (air-gapped)**. Release and Edge also take the **GitHub
  repository (owner/name)** and **Image repository**; Git takes **Remote**
  and **Branch**. Choose **Save channel settings**.
- **Check for updates:** **Check now** shows "Update available" or "Up to
  date", with release notes when there are any. **Install <version>** hands
  the upgrade to the host updater, which snapshots the database, runs
  `deploy/upgrade.sh`, waits for the health check and keeps a rollback
  target. Plexus restarts and the UI is away for a minute or two.
- **What restarts:** the app, with every update. The database and the
  nginx proxy keep running unless the new version changes their own
  settings; the same holds for the Release, Edge and Git sources and for a
  rollback. A version that does not start is taken out again and the
  previous one is put back.
- **Update progress** shows the queued, running or last result, the steps
  of the run with the one it is at, the log tail and **Roll back to
  previous**. During the restart the page says so, reconnects by itself and
  reloads when the host's checks have passed.
- **Other signed-in users** get a banner on the page they have open: an
  update is being installed, Plexus is restarting, and then that a new
  version runs, with **Reload**. Their page is not reloaded for them.
- **Job history:** **Job Retention (days)**, at least 30.

Install needs the host updater. Without it the tab says "Host updater not
installed". Only the version the last check reported can be installed, and
the check must be less than an hour old: after that the tab shows no result
and **Install** answers "The last update check is too old; check again"
(`409`), so choose **Check now** first. The host updater also refuses
a version that is not ahead of the one the host runs, and a **Roll back
to previous** to a version whose updater is too old to be put back from
the web UI; the result says so and names the command to run on the host. How
the updater works and how to roll back by hand: [deploy/DEPLOYMENT.md](../deploy/DEPLOYMENT.md),
section "Update from the web UI". Which containers an update restarts, and
how the update methods (web UI, `upgrade.sh`, by hand, air-gapped) differ:
the same guide, "What an update restarts" and "Update methods compared".

## Rules worth knowing

- **What a user owns.** Jobs, deployments,
  upgrade campaigns, config backup policies, compliance assignments,
  dashboards and report definitions belong to the user who created them,
  stored by username. Renaming a user takes these along. Deleting a user
  leaves them in place with the owner shown as `(deleted #7) alice` (the
  number is the id of the deleted account): admins can still open, change
  and delete them, and work that would have run with the deleted user's
  rights or credentials (a queued job, a scheduled upgrade, a backup
  policy, a compliance assignment) is refused. A later account with the
  same username gets none of it, whether an admin creates it, a user
  registers it or an external sign-in creates it. Such an object cannot be
  handed to another user: an admin runs it, or it is created again.
- **Sign-out on change.** Changing a user's role, renaming them, changing
  their access groups, or resetting their password signs that user out of
  all sessions. Renaming your own account signs you out too. Changing your
  own password signs out your other sessions only. The
  **Edit User Account** dialog always saves the access groups too, so
  saving it signs the user out even when only the display name changed.
  Deleting a user ends their open sessions at once.
- **Sign out ends every session of the account.** Signing out revokes the
  session on the server, so a copied cookie stops working. Plexus cannot
  revoke a single browser, so the account is signed out in every browser
  and device. Kiosk displays that share one account are signed out
  together when one of them signs out. It is audited as `auth` / `logout`.
- **You cannot** delete your own account, remove your own admin role, or
  delete the last admin.
- **Feature visibility is global.** It applies to all users. Use access
  groups to control who may use a feature.
- **Audit.** User, access group and feature visibility changes are written
  to the audit log under `auth`, syslog forwarding, syslog and trap
  receiver, and SIEM changes under `system`, and
  update actions under `admin_updates`. Login rule changes are not audited.
  See [audit-log.md](audit-log.md).

## Who can do what

| Action | Needs |
|---|---|
| Change **Appearance** | Any signed-in user |
| Change your own password | Any signed-in user |
| Every other Settings tab | Admin |
| Use the server API token | Whoever holds it (acts as admin) |

## API

All routes below need an admin (or the server API token). Writes from a
browser session need the CSRF token in the `X-CSRF-Token` header. The token
belongs to one session: use the `csrf_token` the sign-in returned, or the one
`GET /api/auth/status` returns for the same session cookie. A token from
another session of the same account, or from before a new sign-in, is refused
with `403`. See [api-reference.md](api-reference.md) for the general rules.

Every request with a session cookie counts as user activity for the idle
timeout (Login Rules), unless it says otherwise: the header
`X-Plexus-User-Idle: <seconds>` reports that the user's last input was that
many whole seconds before the request, and the session's last activity moves
to that time, never back. The web interface sends it with every request. A
value that is not a whole number of at most 9 digits is ignored, and
`POST /api/auth/heartbeat` renews the session whatever the header says.

Sign-in (`POST /api/auth/login`) and registration (`POST /api/auth/register`)
take no token, because there is no session yet. A browser request to them is
accepted only from Plexus's own pages, or from an origin listed in
`APP_CORS_ORIGINS`; any other answers `403` with the code
`cross_site_request`. Plexus reads the browser's `Sec-Fetch-Site` header:
`same-origin` and `none` are accepted, any other value is refused. A browser
sends that header only over HTTPS or to `localhost`. Without it, the request
is refused when its `Origin` header names another host than its `Host`
header, so a reverse proxy that serves Plexus over plain HTTP must pass
`Host` on unchanged
([deploy/DEPLOYMENT.md](../deploy/DEPLOYMENT.md#behind-another-load-balancer)).
A client that sends neither header (a script, `curl`) is not affected. Both
routes read the body only as `application/json`.

```
GET    /api/admin/users
POST   /api/admin/users
PUT    /api/admin/users/{id}                 (username, display_name, role, session_never_expires, auth_provider)
PUT    /api/admin/users/{id}/password        {"new_password": "..."}  (local accounts only; 400 for a managed account)
PUT    /api/admin/users/{id}/groups          {"group_ids": [2, 5]}
DELETE /api/admin/users/{id}
GET|PUT /api/admin/login-rules
GET|PUT /api/admin/feature-visibility        {"hidden": ["federation"]}
GET    /api/admin/updates/status
POST   /api/admin/updates/check | apply | rollback
GET|PUT /api/admin/metrics/receivers/config  {"syslog_enabled": true, "syslog_port": 1514}
POST   /api/admin/metrics/receivers/start    {"trap_port": 10162, "syslog_port": 1514}  (optional body)
POST   /api/admin/metrics/receivers/stop
GET|PUT|DELETE /api/admin/metrics/receivers/tls  {"cert_pem": "...", "key_pem": "...", "client_ca_pem": "..."}
POST   /api/admin/metrics/receivers/tls/generate {"common_name": "syslog.example.com", "sans": ["192.0.2.10"], "days": 825}
```

The receiver `PUT` also takes `syslog_tcp_enabled`, `syslog_tcp_port`,
`syslog_tls_enabled`, `syslog_tls_port`, `syslog_tls_require_client_cert`,
`syslog_tls_match_client_cert` (only with `syslog_tls_require_client_cert`
on: the client certificate must name the inventory host at the source
address), `syslog_udp_actions` and `trap_alerts` (alerts from the SNMP trap
rules); the `GET` answer adds, for `syslog_tcp`
and `syslog_tls`, `<listener>_running`, `_listening_port`, `_received`,
`_errors`, `_last_message_at`, `_started_at`, `_connections`,
`_connections_refused` and `_error`, and for `syslog_tls`
`syslog_tls_connections_cert_refused` (connections closed because the
certificate did not name the host). It also takes `telemetry_enabled` and
`telemetry_port` (the streaming telemetry receiver); the `GET` answer adds
`telemetry_running`, `_listening_port`, `_received`, `_errors`,
`_samples_stored`, `_unknown_path`, `_unknown_host`, `_queue_dropped`,
`_streams`, `_streams_refused`, `_dropped_source`, `_dropped_rate`,
`_last_message_at`, `_started_at` and `_error`. The `tls` routes answer
`has_certificate`, `certificate` (`subject`, `issuer`, `not_before`,
`not_after`, `sha256_fingerprint`, `sans`, `self_signed`, or null),
`cert_pem`, `has_client_ca`, `client_ca` (`subject`, `not_after` of each
CA certificate) and `client_ca_pem`, never the private key. In the `PUT`,
`cert_pem` and `key_pem` go together (both left out: the certificate is
kept) and `client_ca_pem` on its own (`""` removes it). Changes are
audited as `syslog_tls.updated`, `syslog_tls.generated` and
`syslog_tls.deleted`.

A field left out of the receiver `PUT` keeps its saved value. `filterlog_evidence` (default on)
sums OPNsense firewall log lines per rule
([opnsense-topology.md](opnsense-topology.md#firewall-log-evidence)); the `GET` answer adds
`filterlog_received`, `filterlog_dropped` and `filterlog_unknown_source` since Plexus started. `start` and
`stop` turn both UDP receivers on or off and save that, the same as the
**Enabled** boxes; the ports in a `start` body are saved too. They leave
the syslog TCP and TLS listeners as they are.

```json
POST /api/admin/users
{ "username": "jdoe", "password": "<at least 8 characters>", "display_name": "J. Doe", "role": "user", "group_ids": [2] }
```

A short username or password, or a role other than `admin` or `user`,
gives `400`. An unknown group id gives `400` and the user is not created.
