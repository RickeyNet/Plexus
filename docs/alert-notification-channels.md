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
- Delivery is best-effort with a bounded per-channel queue (drop-oldest on
  overflow) and exponential-backoff retry, so a wedged endpoint never blocks
  alert creation. Repeated occurrences of the same alert are de-duplicated and
  do **not** re-notify.
- **Recovery notices.** When the source resolves an alert of a synthetic
  probe, a path test or a vendor alert feed entry (Meraki, Cato, AWS,
  Azure), whether it has an inventory host or not, the channels that got it
  are sent a recovery notice: the same alert with `event: resolved`. Its
  title reads `[Plexus][RESOLVED] <name>: <metric>`; the webhook body's
  `event` is `monitoring.alert.resolved` (it also carries `subject_kind` and
  `subject_ref`); PagerDuty gets `event_action: resolve` with the alert's
  dedup key, which closes its incident. Other alerts (the poll's thresholds,
  syslog, traps) send no recovery notice.
