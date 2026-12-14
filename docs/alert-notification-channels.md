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
| GET    | `/api/admin/public-url`                           | The [public base URL](#public-base-url) (`base_url`, `""` when unset) |
| PUT    | `/api/admin/public-url`                           | Set it (`{"base_url": ...}`), or clear it with `""` |

Secrets (SMTP password, PagerDuty routing key, webhook auth value, relay token) are masked
as `••••••••` in API responses; submit the mask to keep the stored value.
The mask keeps a secret only while it goes to the same place: a save that
changes the SMTP server or port, turns SMTP encryption off, changes the
webhook URL's scheme, host or port, or turns certificate checks off is
refused with `400` until the secret is typed again. The secrets are stored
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

### Routing

- Each alert rule (**Monitoring → Rules**) can be assigned one or more channels.
- Alerts not tied to a rule — built-in thresholds, baseline deviations, route
  churn — use the **default** channel set.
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
  stopped is sent at the next check.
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
