# Alert Notification Channels

Monitoring alerts (CPU/memory thresholds, interface/VPN down, route churn,
baseline deviations, and user-defined rules) can be delivered to external
on-call tooling so a 3 AM critical reaches a phone, not just an in-app toast.

Supported channel types:

- **Email (SMTP)** — STARTTLS or implicit TLS (SMTPS), optional auth, multiple
  recipients.
- **PagerDuty** — Events API v2 `trigger`. The alert's dedup key is reused as
  PagerDuty's dedup key so repeated alerts collapse onto one incident.
- **Webhook** — generic `POST` of a stable JSON body (`source:"plexus"`,
  severity, host, metric, value/threshold, message, dedup key), with an
  optional auth header.
- **Microsoft Teams** — posts a MessageCard to an incoming-webhook connector.
- **Slack** and **Webex** — posted by the [ChatOps](chatops.md) bot of that
  platform (its bot token) to a channel ID (Slack) or room ID (Webex), with
  the alert's facts and, when `ack` is an allowed command of the bot, an
  **Acknowledge** button that acknowledges the alert as the mapped Plexus
  user who presses it. Set up the bot first under **Settings → ChatOps**.
- **Matrix** and **Session** — deliver to a private encrypted Matrix room or
  a Session account through a [relay you operate](#matrix-and-session-alert-relays).
- **ServiceNow incident** and **Jira issue** — an alert opens a ticket that
  its later notices update and its recovery closes; see
  [Tickets and paging](#tickets-and-paging).
- **Opsgenie** — an alert opens an Opsgenie alert, escalations add a note and
  raise its priority, the recovery closes it.

PagerDuty, ServiceNow and Jira can also send back: an acknowledgement or a
resolve there acknowledges or resolves the Plexus alert
([Acknowledge and resolve from PagerDuty, ServiceNow and Jira](#acknowledge-and-resolve-from-pagerduty-servicenow-and-jira)).
Every alert notice can also go to a SIEM sink as a syslog or HTTPS event
([audit-log.md](audit-log.md#alerts-to-the-siem)).

A channel can also hear how the runs of a job schedule ended, when the
schedule's creator names it: see
[Notices of a scheduled run](jobs.md#notices-of-a-scheduled-run). Those
notices are not alerts: the severity floor, the routing rules and the
notice templates below do not apply to them.

### Configuration

Channels are managed in the UI under **Settings → Notifications** (admin only),
or via the admin API:

| Method | Endpoint                                          | Description                          |
|--------|---------------------------------------------------|--------------------------------------|
| GET    | `/api/admin/notification-channels`                | List channels + defaults + live stats |
| POST   | `/api/admin/notification-channels`                | Create a channel                     |
| PUT    | `/api/admin/notification-channels/{id}`           | Update a channel                     |
| DELETE | `/api/admin/notification-channels/{id}`           | Delete a channel                     |
| POST   | `/api/admin/notification-channels/{id}/test`      | Deliver a synthetic probe alert      |
| PUT    | `/api/admin/notification-channels-defaults`       | Set the default channel set          |
| PUT    | `/api/admin/notification-down-summary`            | Set the [down summary](#down-summary) limit (`{"limit": 10}`, 0: off) |
| PUT    | `/api/admin/notification-routes`                  | Replace the ordered [routing rules](#routing-rules) (`{"routes": [...]}`) |
| GET    | `/api/admin/public-url`                           | The [public base URL](#public-base-url) (`base_url`, `""` when unset) |
| PUT    | `/api/admin/public-url`                           | Set it (`{"base_url": ...}`), or clear it with `""` |

Secrets (SMTP password, PagerDuty routing key or Opsgenie API key, webhook
auth value, relay token, ServiceNow or Jira token, inbound secret) are masked
as `••••••••` in API responses; submit the mask to keep the stored value.
The mask keeps a secret only while it goes to the same place: a save that
changes the channel type, the SMTP server or port, turns SMTP encryption off,
changes the webhook or ticketing address's scheme, host or port or the
Opsgenie region, or turns certificate checks off is refused with `400` until
the secret is typed again. The inbound secret is never sent anywhere, so it
may stay. The secrets are stored
encrypted in the database.
A failed delivery is kept as the channel's last error (`last_error` in the
live stats), and a failed test returns its error and writes it to the audit
log. That text is the error type and message, which can quote the first 200
characters of the receiver's reply. Before it is kept, the channel's stored
secrets are removed from it wherever they appear, passwords, tokens and
`Authorization` values are masked as in the application log, and it is cut
to 500 characters.
The webhook and Teams URLs and an email channel's SMTP server pass the
outbound address guard ([webhooks.md](webhooks.md#outbound-address-check)):
the SMTP server when a new or changed one is saved (`400` naming the guard)
and before each message. A cloud metadata address is always refused, a
name that does not resolve too, and a private address when
`APP_SSRF_BLOCK_PRIVATE=true`; list a trusted SMTP relay in
`APP_SSRF_ALLOW` if needed.
Slack and Webex channels take `chat_channel` (the channel or room id); their
token is the ChatOps bot's, stored with the bot.

Meraki alerts (alert type `meraki_alert`, from the assurance-alert poll and
the Meraki webhook receiver) go through the same channels: on the matching
inventory host as a monitoring alert, otherwise straight to the default
channel set. See [meraki-alerts.md](meraki-alerts.md). Cato alerts from the
events feed (alert type `vendor_alert`) are delivered the same way; see
[cato-alerts.md](cato-alerts.md). The AP planner's alert of new access
points at a site (alert type `ap_needs_location`) has no device and goes
to the default channel set; see
[ap-planner.md](ap-planner.md#alert-to-the-notification-channels).

### Public base URL

Some alerts carry a link to the Plexus page that shows them; today the AP
planner's alert of new access points does ("AP Planner:
/network-tools/ap-planner?site=3&floor=4"). Plexus does not know the
address people open it at, so by default that link is an in-app path,
which a mail or chat client cannot open. Set **Public base URL** under
**Settings → Notifications** (section **Links in alerts**, admin only) to
that address, such as `https://plexus.example.com`, and the links become
absolute: "AP Planner:
https://plexus.example.com/network-tools/ap-planner?site=3&floor=4".

- The value is an `http` or `https` address: a host name (letters,
  digits, dots and hyphens; an international name in its `xn--` form) or
  an IP address, and an optional port. It cannot hold a user name or
  password, a path (Plexus is served from `/` only), a query or a
  fragment, spaces or control characters, and is at most 255 characters.
  A trailing `/` is dropped and the scheme and host are stored in lower
  case. A refused value shows its reason under the field (`400` from the
  API).
- Empty (the default) sends in-app paths, as before.
- Plexus never takes this address from a request's `Host` or forwarded
  headers, so a caller cannot choose the links in outbound mail. It only
  writes the address into message text; it never connects to it.
- An alert keeps the text it was raised with; a change applies to alerts
  raised or updated afterwards.
- A save is audited (`system` / `public_url.update`).

### Matrix and Session alert relays

Add **Matrix (relay)** or **Session (relay)** under **Settings → Notifications**.
Enter the relay's HTTPS endpoint, a separate random 64-character lowercase hex
bearer token, and the delivery destination: a Matrix room ID (`!…`, not a room
alias) or a lowercase Session account ID (`05` followed by 64 hex characters).
Certificate verification is mandatory, redirects are not followed, and the
[outbound address guard](webhooks.md#outbound-address-check) applies. If private
addresses are blocked, allowlist only the trusted relay host. Changing the
URL or destination requires re-entering the token.

Plexus posts the standard monitoring webhook JSON with three additional
fields: `"version": 1`, `"platform": "matrix"` (or `"session"`), and
`"destination"` (the configured room or recipient ID). It sends the token as
`Authorization: Bearer <token>`. The relay must authenticate that token,
allowlist the expected destination, and send via a Matrix E2EE client or
Session one-to-one messaging. Return a `2xx` only after accepting the alert
for delivery; non-`2xx` triggers Plexus retries. Suppress duplicate alerts
on retries when possible, using `alert_id` where present.

**A successful Test only confirms relay acceptance.** Confirm the message
arrives encrypted on an actual client before routing live alerts. The relay
sees alert details in plaintext after TLS terminates; run it inside your
trust boundary and don't log payloads or secrets. If it can't encrypt, it
should fail rather than fall back to plaintext. Keep an independent paging
route for critical alerts. Plexus does not include Matrix or Session client
software. See [relay ChatOps](chatops.md#set-up-matrix-and-session-relays) for
the optional, separate command path.

### Tickets and paging

Add the channel under **Settings → Notifications** like any other. Its
severity floor, routing, templates (the ticket title and text) and rate
limit work as for every channel; each request goes through the outbound
address guard, follows no redirect and checks the certificate unless
**Verify TLS certificate** is cleared.

**ServiceNow incident** (API `type: "servicenow"`):

| Field | API | Notes |
|---|---|---|
| Instance address | `ticket_url` | `https://example.service-now.com` |
| User name, password or token | `ticket_username`, `ticket_token` | A user that may create and update incidents (role `itil`). No user name: the token is sent as `Authorization: Bearer`. |
| Assignment group (optional) | `ticket_project` | Set on each new incident. |
| Close code | `ticket_resolve_as` | Default `Solved (Permanently)`. |

- A raised alert (or a new incident's notice) creates an incident
  (`POST /api/now/table/incident`): short description the notice title,
  description the notice text with the alert's key and id, urgency and
  impact 1 (critical), 2 (warning) or 3 (info), correlation id the alert's
  dedup key.
- An escalation adds a work note and raises urgency and impact; an
  escalation policy step adds a work note.
- The recovery (the alert's source resolved it) sets the incident to
  Resolved (state 6) with the close code and the notice as close notes.

**Jira issue** (API `type: "jira"`):

| Field | API | Notes |
|---|---|---|
| Site address | `ticket_url` | `https://example.atlassian.net` or a Jira Data Center address |
| Account email, API token | `ticket_username`, `ticket_token` | No email: the token is a personal access token sent as `Authorization: Bearer` (Data Center). |
| Project key | `ticket_project` | Required, such as `NET`. |
| Issue type | `ticket_issue_type` | Default `Task`. |
| Resolve transition | `ticket_resolve_as` | The transition, or its target status, the recovery moves the issue through; default `Done`. |

- A raised alert creates an issue (`POST /rest/api/2/issue`) with the
  labels `plexus` and `plexus-<severity>`.
- Escalations and policy steps add a comment.
- The recovery adds a comment and moves the issue through the resolve
  transition. When the issue has no transition of that name the send fails
  (and is retried, then listed on the alert's timeline); the issue stays open.

Plexus keeps the incident or issue it opened for each alert and channel
(`alert_external_tickets`), so a second notice of the alert never opens a
second ticket; an alert raised again after it was resolved is a new alert
and opens a new one. A ticket already closed (by its recovery, or from the
ticketing system through the inbound route) is not touched again. An
operator's resolve in Plexus sends no notice, so it leaves the ticket open,
as it leaves a PagerDuty incident open.

**Opsgenie** (API `type: "opsgenie"`): the **API key** of an API
integration (`routing_key`) and the **Region** of the account
(`opsgenie_region`, `us` or `eu`). A raised alert creates an Opsgenie alert
(`POST /v2/alerts`) whose alias is the Plexus dedup key, so repeats collapse
onto it, with priority P1 (critical), P3 (warning) or P5 (info). An
escalation adds a note and sets the new priority, a policy step adds a note,
and the recovery closes it, each by the alias.

### Acknowledge and resolve from PagerDuty, ServiceNow and Jira

Set an **Inbound secret** on a PagerDuty, ServiceNow or Jira channel and
point the service at Plexus. No sign-in is needed: each message must be
signed with the secret, an HMAC-SHA256 of the raw body.

| Service | Address | Signature header | Acknowledges | Resolves |
|---|---|---|---|---|
| PagerDuty (webhook V3, subscribe to `incident.acknowledged` and `incident.resolved`) | `POST /api/notifications/inbound/pagerduty` | `X-PagerDuty-Signature: v1=<hex>` (the webhook's secret) | `incident.acknowledged` | `incident.resolved` |
| ServiceNow (a business rule on the incident table) | `POST /api/notifications/inbound/servicenow` | `X-Plexus-Signature: sha256=<hex>` | state 2 In Progress or 3 On Hold | state 6 Resolved or 7 Closed |
| Jira (a webhook on issue updated, with a secret) | `POST /api/notifications/inbound/jira` | `X-Hub-Signature: sha256=<hex>` | a status in the In Progress category | a status in the Done category |

Every service may send `X-Plexus-Signature: sha256=<hex>` instead.

- **PagerDuty** finds the alert by the incident key, which is the Plexus
  dedup key the channel sent: the open or acknowledged alert of that key.
  Use the PagerDuty webhook's signing secret as the channel's inbound
  secret.
- **ServiceNow** posts `{"sys_id": "...", "number": "INC...", "state":
  "6", "user": "..."}` (state as its number or label). A business rule
  (after update, when State changes) can build it with
  `GlideDigest`/`CertificateEncryption.generateMac` or a scripted REST
  message; the body Plexus checks is exactly the bytes sent.
- **Jira** sends its standard issue webhook; set the same secret on the
  webhook.
- ServiceNow and Jira messages act only on a ticket the signing channel
  opened. The alert is acknowledged or resolved as `PagerDuty (<person>)`,
  `ServiceNow (<person>)` or `Jira (<person>)`, a note such as
  "Resolved in Jira NET-42 by Kim Poe" is kept on it, and the action is
  audited (`monitoring` / `alert.acknowledged` or `alert.resolved`, the
  service and channel in the detail). Like an operator's action in Plexus it
  sends no notice.

Answers: `404` while no channel of that type has an inbound secret, `401`
for a missing or wrong signature, `413` past 256 KiB, `400` for a body that
is not JSON, `403` for a sender address the outbound address guard refuses
([webhooks.md](webhooks.md#outbound-address-check): a metadata, link-local,
multicast or reserved address always, a private one when
`APP_SSRF_BLOCK_PRIVATE=true` unless `APP_SSRF_ALLOW` names it; behind a
reverse proxy that is the proxy's address unless it forwards the client's).
An event Plexus does not act on, or one naming no open alert or kept
ticket, is answered `200` with `"action": "ignored"` so the service does
not retry it; the same signed message again within ten minutes is answered
`"action": "duplicate"` without acting twice. The paths share the webhook
rate limit per source address.

### Routing

- Each alert rule (**Monitoring → Rules**) can be assigned one or more channels.
- Each syslog and SNMP trap rule, built-in or custom, can be assigned
  channels too (its **Notification Channels** in the rule's editor, or
  **Scope** on a built-in rule's row): its alerts, their recovery and
  escalation notices go there. See [syslog-rules.md](syslog-rules.md#scope-and-channels).
- [Routing rules](#routing-rules) send alerts by inventory group, site,
  severity and source to more channels.
- Alerts that no rule assigns a channel and no routing rule matches —
  built-in thresholds, baseline deviations, route churn — use the
  **default** channel set.
- Each channel has a **severity floor**; alerts below it are dropped for that
  channel.
- Repeated occurrences of the same alert are de-duplicated and do **not**
  re-notify.

- **Escalation notices.** When an alert is escalated (the escalation
  timeout in **Settings > Monitoring** or a rule's **Escalate After**, an SLA
  warning that turns into a breach, an IPAM subnet fill warning that reaches
  critical), its channels (the rule's, else the defaults) are sent one
  escalation notice: the same alert with `event: escalated`, the new
  `severity` and the one before as `previous_severity`. Each channel's
  severity floor is checked against the new severity, so a channel with a
  floor of critical that skipped the warning hears the escalation. Its title
  reads `[Plexus][ESCALATED CRITICAL] <name>: <metric>`; the webhook body's
  `event` is `monitoring.alert.escalated`; cards and email say "Escalated
  from warning"; PagerDuty gets a `trigger` with the alert's dedup key. The
  notice is listed on the alert's timeline (**Escalation notice sent on**
  the channel). An alert is escalated, and notified, once.
- **Incident notices.** When alerts of one event are grouped into an
  [incident](monitoring.md#incidents), the alert that opens the incident
  sends the incident's notice instead of its own: the alert with
  `event: incident`, `incident_id`, `incident_title`, `incident_alerts` (how
  many so far) and `incident_path` (`/monitoring/incidents/<id>`), its
  `severity` the incident's. Its title reads
  `[Plexus][CRITICAL INCIDENT] <title>: <n> alerts`; the webhook body's
  `event` is `monitoring.incident` with those fields; cards and email say
  "Incident <id>, <n> alert(s)"; PagerDuty gets a `trigger` with the alert's
  dedup key. Alerts that join the incident later send no notice unless one
  is worse than the incident was. The notice is listed on the alert's
  timeline (**Incident notice sent on** the channel).
- **Recovery notices.** When the source of an alert resolves it (the
  condition cleared: a device answers again, a threshold is back under, a
  syslog or trap clear message came, an event was not seen again, a probe,
  path test, service or SLA target recovered, a vendor feed entry or Cato
  check finding cleared), the channels that got it are sent a recovery
  notice: the same alert with `event: resolved`, named as the alert was
  (its device, else what it is about) and sent to the alert rule's channels
  when a rule raised it, else to the defaults. Its title reads
  `[Plexus][RESOLVED] <name>: <metric>`; the webhook body's `event` is
  `monitoring.alert.resolved` (it also carries `subject_kind` and
  `subject_ref`); PagerDuty gets `event_action: resolve` with the alert's
  dedup key, which closes its incident. A close that is not a recovery
  sends none: an operator's acknowledgement, a mute, an alert rule deleted
  or disabled, a device that is no longer polled, an integration entity
  gone at its vendor, a service disabled or deleted, a host still down
  behind a new root cause, or a certificate alert replaced by a worse tier.

### Escalation policies

An escalation policy says who else hears about an alert, and when, while
nobody acknowledges it. Set policies and on-call rotations up under
**Settings > Notifications > Escalation policies** (admins); anyone who can
edit alert rules can pick a rule's policy.

- **Steps.** A policy has 1 to 10 steps. Each step is sent a number of
  minutes after the alert was raised (0 to 10,080, each step later than the
  one before) and names notification channels, an on-call rotation, or
  both. Example: after 5 minutes the NOC mailbox, after 20 minutes whoever
  is on call in *Network on call*, after 45 minutes the team lead's pager.
- **Repeats.** **Repeat the steps** (0 to 10 times) goes through the whole
  chain again, starting **Minutes after the last step** (1 to 10,080) after
  the last step was sent. It stops once the repeats are used up.
- **While open and unacknowledged only.** The steps stop as soon as the
  alert is acknowledged or resolved. A step that came due while Plexus was
  stopped is sent at the next check. When an [undo of a bulk acknowledge or
  resolve](monitoring.md#alerts) opens an alert again, the steps that came due
  meanwhile are listed on it as not sent.
- **Which alerts.** A rule's **Escalation policy** (**Monitoring → Rules**)
  applies to its alerts; leave it on **Default** and the alert follows the
  default policy (tick **Default policy** on one policy). Alerts not raised
  by a rule follow the default policy too. With no default and no rule
  policy, an alert is announced once, as before. A policy covers alerts
  raised after it was created, so creating or making a default does not
  page for every alert already open. Deleting a policy sends its rules back
  to the default. Host-unreachable alerts (behind a host that is down)
  follow no policy.
- **On-call rotations.** A rotation is a list of members in turn order,
  each with the notification channel that reaches them (an email channel
  per person, a personal pager, a chat direct message), a **Shift length**
  in hours and the **First handover** (UTC). Members take turns of one
  shift each, round and round; before the first handover the first member
  is on call. The table shows who is on call now and the next handover. A
  step that names a rotation notifies the member on call when the step is
  sent. A rotation a step names cannot be deleted.
- **The notice.** A step's notice goes to the step's channels (and the
  on-call member's), not to the rule's or the default channels; the raise
  notice still goes to those. It is the alert with `event: policy_step`,
  `policy_name`, `step_number` (from 1), `repeat` (0 the first time through)
  and `oncall_name`. Its title reads
  `[Plexus][CRITICAL, UNACKNOWLEDGED STEP 2, ON CALL: ALEX] <name>: <metric>`;
  the webhook body's `event` is `monitoring.alert.policy_step`; cards and
  email say "Unacknowledged" with the policy and step; PagerDuty gets a
  `trigger` with the alert's dedup key. Each channel's severity floor
  applies, as for any notice.
- **On the alert's timeline.** Each step reached is listed on the alert page
  (**Escalation policy Network, step 2 (repeat 1): on call Alex**), and each
  of its notices as **Escalation step notice sent on** the channel. A step
  whose rotation was removed or has no members is listed with the reason.
- **Checked** with the severity escalation, every **Escalation check
  interval** (Settings > Monitoring, default 60 seconds), by one Plexus
  server when several share the database. Severity escalation (**Escalate
  After**) is separate and still raises the severity once.
- **API.** `GET /api/escalation-policies` (monitoring access) lists the
  policies and the rotations with who is on call; `POST`/`PUT`/`DELETE
  /api/escalation-policies[/{id}]` and `/api/oncall-rotations[/{id}]` are
  admin only. A rule takes `escalation_policy_id` (null: the default).

### Routing rules

**Settings → Notifications → Routing rules** (admin only) is an ordered list
(**Add Routing Rule** waits until there is a channel to send to).
An alert that matches every condition a rule sets also goes to the rule's
channels; a condition left empty matches anything:

| Condition | Matches |
|---|---|
| Inventory groups | An alert of a device in one of the groups |
| Sites | An alert of a device at one of the sites (the device's site) |
| Severities | The alert's severity (an escalation notice: the new one) |
| Sources | The alert type: `threshold`, `status`, `syslog`, `trap`, `sla_breach`, `vendor_alert`, `synthetic_probe` and so on |

An alert of no inventory device (a vendor site, a probe with no device)
never matches a group or site condition. The rules are looked at in order
(**↑** and **↓** move one) and their channels added up; a rule marked
**Stop** ends the list for the alerts it matches. The channels of a rule
are added to the channels the alert's own rule names; the default channels
are used only when neither names one. Each channel's severity floor still
applies. Recovery, escalation and incident notices are routed the same
way; an escalation policy step's notice goes only to the step's channels.

`PUT /api/admin/notification-routes` takes the whole list:

```json
{"routes": [
  {"name": "Data centre criticals", "channel_ids": ["a1b2c3d4"],
   "site_ids": [3], "severities": ["critical"], "stop": true},
  {"name": "Syslog to the NOC", "channel_ids": ["e5f6a7b8"],
   "sources": ["syslog", "trap"], "group_ids": [], "enabled": true}
]}
```

A rule needs at least one existing channel (`400` naming the rule
otherwise); `id` is made when left out. Deleting a channel removes it from
the routing rules, and a rule left with no channel goes.

### Notice templates

A channel's **Notice template and rate limit** section (API fields
`title_template`, `body_template`) sets the title and the text of every
notice it sends. Empty keeps the built-in wording. A template names
variables in braces:

| Variable | Value |
|---|---|
| `{hostname}` | The device, else what the alert is about |
| `{severity}`, `{previous_severity}` | `info`, `warning` or `critical`; the one before an escalation |
| `{state}` | `Raised`, `Resolved`, `Escalated`, `Unacknowledged` or `Incident` |
| `{metric}`, `{alert_type}`, `{message}` | The alert's metric, type and message |
| `{value}`, `{threshold}` | The value read and the limit it passed (empty when none) |
| `{alert_id}`, `{host_id}`, `{dedup_key}`, `{subject_name}`, `{event}`, `{timestamp}` | As in the webhook body |
| `{summary}` | The built-in title, such as `[Plexus][CRITICAL] core-sw1: cpu` |

For example `[{severity}] {hostname}: {metric}` and
`{state}: {message} (value {value}, threshold {threshold})`. A save that
names any other variable is refused with `400`, listing the known ones;
other brace text is kept as typed. The title is one line (line breaks
become spaces) and is the email subject, the Teams and chat card title and
the PagerDuty summary; the text is the email body's message, the card's
text and the webhook body's `message` (the webhook keeps its other
fields). A digest (below) keeps its own wording.

### Down summary

When one availability collection (or status read) of a source, such as one
Meraki organization or one cloud account, finds many things newly down, the
channels get one summary instead of one notice each. **Settings →
Notifications → Down summary** (API `PUT
/api/admin/notification-down-summary`, `{"limit": 10}`) is the number of new
down alerts from which this happens: 10 by default, 0 turns it off. Below it,
nothing changes.

- **What it says.** The title names the source and the count
  (`[Plexus][CRITICAL] Meraki (Example Org): 14 newly down`); the text splits
  the count by type and by site (the first 20 sites) and links to the Alerts
  list kept to the source's unresolved availability alerts (under the
  [public base URL](#public-base-url) when set).
- **Critical alerts on inventory devices keep their own notice.** They are
  counted in the summary, which says how many were also sent on their own.
  When every new down alert is one of these, no summary is sent.
- **Every alert is stored.** A thing with no inventory device, which normally
  sends a notice only, is stored as an alert when a summary stands for it, so
  the list has it. It can be acknowledged and is subject to escalation
  policies like any alert; it closes on recovery without a recovery notice.
  Its timeline shows the channel **(in a summary of 14 alerts)**, or why the
  notice was not delivered.
- **Channels.** Routing rules and each channel's severity floor apply to
  every alert, and a channel's summary counts the ones it takes; a channel
  that takes only one gets that alert's own notice. The summary is retried,
  dropped and rate limited like any notice and keeps its own wording (no
  notice templates). The webhook `event` is `monitoring.down_summary`, with
  `summary_count`, `summary_by_type`, `summary_by_site` and `summary_url`.
  PagerDuty, Opsgenie, ServiceNow and Jira open one incident or ticket for
  it, which no recovery closes.
- **SIEM sinks** still get every alert on its own.
- Things already alerted by a vendor alert feed are not counted, and the
  feeds' own alerts are sent one each.

### Rate limit and digest

A channel's **Rate limit** (API `rate_limit_count`, 0 to 10,000, 0: off)
and **Per (seconds)** (`rate_limit_window_seconds`, 10 to 86,400, default
300) fold an alert storm into one message. Once the channel has sent
`rate_limit_count` notices within the window, the next ones wait in its
outbox (the channel's **State** shows **Rate limited**, `rate_limited` in
the stats). When the window lets one more through, every notice waiting
then (up to 500) goes as one digest, which counts as one notice:

- Title `[Plexus][CRITICAL DIGEST] 37 notices held by the rate limit` (the
  highest severity among them); the text lists the first 50 (severity,
  state, device, metric, message) and how many more.
- The webhook body's `event` is `monitoring.digest` with `digest_count` and
  `digest_items`; PagerDuty gets one `trigger` with the dedup key
  `plexus:digest:<channel id>` and the items in its custom details. A
  recovery notice in a digest does not resolve its PagerDuty incident on its
  own.
- Each alert in it lists **Notified on** the channel **(in a digest of 37
  notices)** on its timeline; the stats count `digests_sent` and `folded`.
- A digest that fails is retried as a digest after the backoff, and given
  up on (each alert's timeline says so) after `max_retries`.

The count is kept per Plexus process: with several processes on one
database, each may send up to the limit.

### Delivery

- **Stored outbox.** Each notice waits for its channel in the database, so a
  restart of Plexus or an edit of the channel loses none: the notices go out
  when the channel runs again. A restart in the middle of a send sends that
  notice again, once; a notice already sent is not repeated. When several
  Plexus processes share the database, each notice is sent by one of them.
  Alert creation only stores the notice, so a wedged endpoint never blocks it.
- **Highest severity first.** A channel sends its waiting critical notices
  before warnings, and warnings before info; equal ones go oldest first.
- **Several sends at once.** A channel sends up to `concurrency` notices at a
  time (API field, 1 to 16, default 4), so one endpoint that answers slowly
  does not hold the others. The live stats show `sending` (in flight now)
  and `queue_depth` (waiting, out of `queue_size`).
- **Retries.** A failed send is tried again after an exponential backoff
  (`backoff_base` doubled each time, at most `backoff_cap` seconds), up to
  `max_retries` times. While it waits, the channel sends its other notices.
  A notice given up on is listed on the alert's timeline (**Notice not
  delivered on** the channel, with the attempts and the error).
- **Drops.** A channel holds at most `queue_size` waiting notices (default
  1,000). When a new one would pass it, the lowest-severity oldest notice is
  dropped, so a burst of warnings never pushes out a critical one; a deleted
  channel drops the notices it still held. Each drop is listed on the
  alert's timeline (**Notice dropped on** the channel, with the reason) and
  counted in the channel's **Dropped** stat.
