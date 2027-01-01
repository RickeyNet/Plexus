# ChatOps

Run Plexus commands from a chat: look up a device, its interfaces and its
health, list and acknowledge alerts, look up an address or prefix in IPAM,
trace the path between two addresses, check jobs, and launch a job an admin
approved for chat. Alerts can also be posted to Slack or Webex with an
**Acknowledge** button. Matrix and Session support read-only ChatOps through
operator-managed relays, and both can also receive alert notifications.

```
/plexus device edge-rtr-01
/plexus alerts critical
/plexus ack 42
/plexus ip 198.51.100.0/24
/plexus trace 192.0.2.10 198.51.100.20 tcp 443
/plexus run nightly backup
```

Every command runs as a Plexus user: an admin maps each chat user to a
Plexus account, and the command gets exactly that account's permissions. A
chat user with no mapping gets the help text (which shows them the id to
give an admin) and nothing else. Every command is written to the command
log and the audit log.

## Contents

- [Commands](#commands)
- [Permissions](#permissions)
- [Set up Slack](#set-up-slack)
- [Set up Webex](#set-up-webex)
- [Set up Microsoft Teams](#set-up-microsoft-teams)
- [Set up Matrix and Session relays](#set-up-matrix-and-session-relays)
- [Map chat users](#map-chat-users)
- [Job presets](#job-presets)
- [Alert notifications with an Acknowledge button](#alert-notifications-with-an-acknowledge-button)
- [Command log and audit](#command-log-and-audit)
- [Security](#security)
- [Troubleshooting](#troubleshooting)

## Commands

Type `/plexus` (Slack), mention the bot (Webex group spaces), message it
directly (Webex), or mention the outgoing webhook (Teams), then the command.
`/plexus help` lists the commands available to you on that bot.

| Command | What it answers | Feature needed |
|---|---|---|
| `help [command]` | The commands you can use, or one command's usage | none |
| `device <name, address or id>` | Platform, model, software, serial, status, group, secondary addresses | `inventory` |
| `interfaces <device> [name filter]` | Each interface with admin / operational state, speed and description | `topology` |
| `status <device>` | The latest poll: status, CPU, memory, response time, packet loss, failed polls in 24 h | `monitoring` |
| `alerts [device] [critical\|warning\|info]` | The newest active alerts (inventory and Meraki), with Acknowledge buttons when you may acknowledge | `monitoring` |
| `ack <alert id>` | Acknowledges a monitoring alert as you | `monitoring` and `monitoring.write` |
| `ip <address or prefix>` | IPAM: the subnet an address is in (utilisation, conflicts, interfaces carrying it), or a prefix's usage, records and next free addresses | `ipam` |
| `trace <source> <destination> [tcp\|udp\|icmp] [port] [as <user>]` | The path trace from stored routes, NAT and firewall rules: verdict, hops, return path. Everything after `as` is the user the flow is from (`as Dana Reyes`, `as alice@example.com`): rules that name users or user groups are decided for that user, and the reply names it. Without it, a flow from the address of a user connected to Cato is traced as that user. The reply ends with the notes of the trace, for example that a Cato account has no user of that name. Nothing is sent on the network | `topology` |
| `jobs [count]` | The most recent jobs (up to 25) | `jobs` |
| `job <id>` | One job's status, mode, host counts and last log lines (device secrets masked for everyone); only jobs you launched unless you are an admin | `jobs` |
| `run [preset] [confirm:<code>]` | Launches an approved [job preset](#job-presets); without a name, lists them | `jobs` and `jobs.write` |

A device can be named by host name (or part of it), primary or secondary
address, or the numeric id a previous answer showed; when several match,
the answer lists them with their ids. The query commands are the same
queries the read-only [AI access](ai-access.md) tools use, including their
secret masking.

Slack answers within its three-second limit; a slower command (a large
trace) answers "Working on it..." and posts the result a moment later.
Teams outgoing webhooks wait at most five seconds and cannot be answered
later, so a slower command says so. Answers to a slash command are visible
only to you; acknowledgements and job launches are posted to the channel.

## Permissions

A command runs only when all of these hold:

1. The command is ticked under **Allowed commands** for that platform's bot.
   New bots allow every read command; `ack` and `run` (the two that change
   anything) are off until an admin ticks them.
2. The chat user is mapped to a Plexus user that still exists.
3. That user holds the `chatops` feature (admins hold every feature), and the
   features the command needs (table above). Grant them in **Settings >
   Access Groups**.
4. That user is not limited to selected inventory groups: such accounts are
   refused, as they are for AI access, because the query commands do not
   apply object scope.
5. For `run`: the playbook's run rule (and for a commit preset, its commit
   rule) allows the user. Ansible playbooks need an admin. The user needs
   access to the credential and, for a linked preset, the saved job itself
   (see [Job presets](#job-presets)). `job <id>` shows other people's jobs
   only to admins.

Each chat user may send 30 commands a minute; more are refused until the
minute passes.

## Set up Slack

1. At <https://api.slack.com/apps> create an app **From scratch** in your
   workspace.
2. **Slash Commands** > **Create New Command**: command `/plexus`, request
   URL `https://plexus.example.com/api/chatops/slack/commands` (Settings >
   ChatOps shows the exact address with a copy button), a short description,
   usage hint `help`.
3. **Interactivity & Shortcuts**: turn it on and set the request URL to
   `https://plexus.example.com/api/chatops/slack/interactivity`. The
   Acknowledge and Run buttons need it.
4. **OAuth & Permissions**: add the bot scopes `commands` and `chat:write`,
   then **Install to Workspace** and copy the **Bot User OAuth Token**
   (`xoxb-...`).
5. **Basic Information** > **App Credentials**: copy the **Signing Secret**.
6. In Plexus, **Settings > ChatOps > Slack**: paste the signing secret and
   the bot token, tick the commands to allow, and **Set Up Slack Bot**.
7. Invite the app to channels where alerts are posted (`/invite @Plexus`).

Plexus must be reachable from Slack over HTTPS at those addresses. The bot
token is needed only for alert notifications; slash commands and buttons
answer through the URL Slack sends with each request.

## Set up Webex

1. At <https://developer.webex.com/my-apps> create a **Bot** and copy its
   access token.
2. Choose a webhook secret (8 to 512 characters, for example the output of
   `openssl rand -hex 24`).
3. In Plexus, **Settings > ChatOps > Webex**: paste the webhook secret and
   the bot access token, tick the commands, and **Set Up Webex Bot**.
4. Create two webhooks for the bot with the Webex API (with the bot's token),
   both with `targetUrl` `https://plexus.example.com/api/chatops/webex` and
   the same `secret`:

   ```
   curl -X POST https://webexapis.com/v1/webhooks \
     -H "Authorization: Bearer <bot access token>" -H "Content-Type: application/json" \
     -d '{"name":"plexus messages","targetUrl":"https://plexus.example.com/api/chatops/webex",
          "resource":"messages","event":"created","secret":"<webhook secret>"}'
   ```

   and the same with `"resource":"attachmentActions"` (card buttons).
5. Add the bot to a space, or message it directly. In a group space mention
   it first: `@Plexus alerts`.

Plexus fetches each message and card action by id with the bot token (the
webhook carries only ids) and answers in the same space.

## Set up Microsoft Teams

Plexus uses a Teams **outgoing webhook**: no Azure bot registration and no
app package, and every request is signed with a shared HMAC key. It was
chosen over a Bot Framework bot (which needs an Entra app registration and
JWT validation against Microsoft's signing keys) as the simpler option that
is still verified on every request. Its limits: it works in channels of one
team (not in personal chats), answers only the person who mentioned it,
must answer within five seconds, and cannot post alerts or receive button
presses, so the Teams card shows the command to type instead of a button.
Send `run` and `ack` on a single line, including any confirmation code.
Plexus rejects line breaks in these commands so it cannot join parts of
a preset name or alert number.

1. In Teams, open the team > **Manage team** > **Apps** > **Create an
   outgoing webhook**.
2. Name it `Plexus` and set the callback URL to
   `https://plexus.example.com/api/chatops/teams`.
3. Copy the **security token** Teams shows (it is shown once).
4. In Plexus, **Settings > ChatOps > Microsoft Teams**: paste the token, tick
   the commands and **Set Up Microsoft Teams Bot**.
5. In a channel of that team: `@Plexus device edge-rtr-01`.

For alerts in Teams keep using the **Microsoft Teams** notification channel
type (incoming webhook) in [alert-notification-channels.md](alert-notification-channels.md).

## Set up Matrix and Session relays

Plexus implements the relay HTTP interface; it does not ship Matrix or Session
client software. You need a compatible relay that you deploy and trust. For
Matrix, use an E2EE-capable bot client with a persistent crypto store and
verified devices. For Session, use a dedicated bot account with a client that
can receive and reply to authenticated one-to-one messages. Session groups
and communities are not supported by this integration.

1. In **Settings → ChatOps**, select **Matrix (relay)** or **Session (relay)**.
   Generate a separate random key per platform with
   `python -c "import secrets; print(secrets.token_hex(32))"`. Set it as the
   **Relay signing key** in Plexus and in the relay. Do not reuse it as the
   notification bearer token or as a messaging account credential.
2. Give the relay the **Relay command URL**, using HTTPS with certificate
   verification on. If possible, restrict that path at the reverse proxy to
   the relay alone. Enable only the read commands you intend to expose;
   neither `ack` nor `run` is available for these platforms.
3. Add a user mapping for the exact Matrix ID (such as `@alice:example.org`,
   case-sensitive) or the lowercase Session account ID (`05` followed by 64
   hex characters). Do not use a display name. Prefer a dedicated, least-
   privilege Plexus user with `chatops` and only the features it needs.
4. In an encrypted direct conversation with the bot, send `plexus help` or
   `plexus device edge-rtr-01`. Use `plexus` without the slash in clients
   that interpret slash-prefixed text locally.

### Relay command protocol

Send `POST /api/chatops/matrix` or `POST /api/chatops/session` with the UTF-8
JSON body below and an `X-Plexus-Signature` header. Sign the exact bytes sent,
not parsed or reserialized JSON. The key is decoded from hex into 32 bytes.
In Python, the signature header value is:

```python
signature = "v1=" + hmac.new(
    bytes.fromhex(signing_key),
    f"v1:{platform}:".encode("ascii") + body,
    hashlib.sha256,
).hexdigest()
```

`platform` is `matrix` or `session`. Example body (use the actual event time
in UTC Unix seconds):

```json
{
  "event_id": "$stable-event-id",
  "timestamp": 1783557600,
  "sender": "@alice:example.org",
  "text": "plexus alerts critical",
  "private": true,
  "encrypted": true
}
```

- The relay derives `sender`, `event_id`, `timestamp`, `private` and
  `encrypted` from the authenticated message and conversation, never from
  user-supplied text. Forward only new encrypted direct messages: ignore
  history, edits, bot messages and rooms with other participants. Use a
  stable event ID (1–512 printable ASCII characters, no spaces). In Matrix,
  verify the sending device and ensure that no untrusted devices get reply
  keys. Do not send a reply if the conversation has changed or encryption
  cannot be guaranteed.
- The endpoint refuses unsigned or malformed requests and event timestamps
  over five minutes old or over one minute ahead. It limits requests to
  64 KiB and command text to 500 characters. Plexus's replay cache is
  process-local; the relay should also de-duplicate native events.
- A normal response is `{"ok": true, "text": "..."}` or `{"ok": false,
  "text": "..."}` for a command error or refusal. Send `text` as plain text
  without HTML, Markdown or mentions, only back to the original encrypted
  direct conversation. A `duplicate` or `ignored` response has no reply.
- The relay decrypts commands and sees replies before encrypting them again.
  A compromised relay can impersonate any mapped sender on its platform.
  Keep its signing key, messaging credentials and crypto store isolated,
  and do not retain plaintext bodies or authorization headers in proxy logs.

The [alert relay](alert-notification-channels.md#matrix-and-session-alert-relays)
uses a separate endpoint and secret and can run without ChatOps enabled.

## Map chat users

**Settings > ChatOps > User mappings**: choose the platform, enter the chat
user's id and pick the Plexus user. The id is:

| Platform | Id to enter |
|---|---|
| Slack | The member ID: the person's profile, **⋮** > **Copy member ID** (for example `U0123ABCD`) |
| Webex | The person's e-mail address (or their person ID) |
| Teams | The user's Microsoft Entra object ID, or their Teams user id |

Ids are compared ignoring case. One chat identity maps to one Plexus user;
several chat identities may map to the same user. An unmapped person who
types `/plexus` is shown their id, so they can send it to an admin.
Deleting a Plexus user deletes its mappings. A mapping to a disabled
account, or to one that must change its password first, gives no access
(the person is answered as unmapped) until the account may sign in again.

## Job presets

An admin approves a job for chat in **Settings > ChatOps > Job presets**.
Enter the name people will type after `/plexus run`, choose a **Source**,
then select **Add preset**. Saving or sharing a job alone does not approve
it for chat.

| Source | What runs |
|---|---|
| **Job number** | Enter the number of a previous job. Plexus copies its playbook, targets, credential, template, priority and inputs. The chat user must be allowed to use that credential. Existing presets keep their copies after an upgrade, even if the original job leaves the history. |
| **Saved job** | Pick a [saved job](jobs.md#saved-jobs) by name and owner. Chat uses its stored targets, instructions, priority and inputs, even for fields normally asked at launch. Each person runs it with their own remembered credential. |
| **Workflow** | Pick a [workflow](workflows.md). Chat starts one run of it as the person who typed the command, with every check of a start by hand. Its inputs take their defaults. |

Every preset defaults to **dry run**, even if the saved job normally commits.
With **Run with commit** selected, `/plexus run <name>` asks for confirmation.
Press **Run with commit** or copy the full command from the reply, including
the quotes and the `confirm:` code. Spaces inside a preset name count.
The button and code confirm only that preset and, for a saved job, the
approved version. If an admin replaces the preset, even under the same
name, use `/plexus run <name>` again. A name and `confirm` alone cannot
launch a job.
Plexus checks the preset and the person confirming again. Confirmation does
not replace any separate approval the playbook requires. You can disable a
preset without deleting it.

For a saved job:

- Only people who can use the job see the preset in `/plexus run`. Others
  get the same answer as for an unknown preset.
- Before your first chat launch, choose your own credential for the job in
  **Change > Delegator > Saved Jobs**. A dry run there with **Your credential**
  selected remembers it. Chat never borrows the owner's credential or
  falls back to the default.
- Editing the saved job invalidates its chat approval. **Job presets** marks
  changed or deleted jobs. Review a changed job and delete and recreate the
  preset to approve the new version. A deleted job cannot run from its old preset.

For a workflow:

- Only people the workflow is shared with see the preset in `/plexus run`.
  Others get the same answer as for an unknown preset.
- Each step runs its saved job as the chat user, with the credential that
  saved job remembers for them. A step without one uses the default
  credential only when it is the chat user's own; otherwise the start is
  refused.
- A workflow with a step that commits starts only from a preset with
  **Run with commit**, after the confirmation in chat. From a dry-run
  preset it is refused.
- A workflow with a required input that has no default cannot be started
  from chat.
- Editing the workflow invalidates its chat approval. **Job presets** marks
  it **Workflow changed**; delete and recreate the preset to approve the
  new version.
- The answer gives the run's number. The run is the chat user's: follow,
  cancel or continue it under **Change > Delegator > Workflows**. The start
  is audited as `jobs` / `workflow_run.start` with `via=chatops:<platform>`.

See [Start a run from chat](workflows.md#start-a-run-from-chat).

Plexus records the mapped user as the launcher. Saved jobs go through the
same checks as a launch from **Saved Jobs**, including access to the targets,
task, credential and secret variables. Launches are audited as `jobs` /
`job.launch` with `via=chatops:<platform>`.

## Alert notifications with an Acknowledge button

Alerts can be posted by the Slack or Webex bot through the normal
[notification channels](alert-notification-channels.md): **Settings >
Notifications > Add Channel**, type **Slack (ChatOps bot)** with the channel
ID, or **Webex (ChatOps bot)** with the room ID. The channel uses the same
queue, retries, severity floor and rule assignment as every other channel.
The bot needs its token stored.

When `ack` is an allowed command of the bot, the message has an
**Acknowledge** button. Pressing it runs `ack <id>` as the person who
pressed it, so they must be mapped to a Plexus user with `monitoring.write`.
The result is posted to the channel.

## Command log and audit

**Settings > ChatOps > Command log** shows the newest 200 commands with the
platform, chat user, Plexus user, command, outcome and duration, filterable
by platform and outcome. Outcomes: `ok`, `denied` (not allowed, with the
reason), `unmapped`, `error`, `unknown` (no such command) and
`rate_limited`. Rows older than 90 days are deleted. The same command is
written to the audit log as category `chatops`, action `command`;
configuration changes are `chatops` / `bot.update`, `bot.delete`,
`mapping.create`, `mapping.delete`, `preset.create`, `preset.update` and
`preset.delete`. An acknowledgement is also audited as `monitoring` /
`alert.acknowledged`, as from the web page.

## Security

- **Signatures.** Each platform's request is checked before its body is
  used: Slack's `X-Slack-Signature` (HMAC-SHA256 of `v0:<timestamp>:<body>`,
  refused when the timestamp is more than five minutes from now, and a
  signature seen before is refused); Webex's `X-Spark-Signature`
  (HMAC-SHA1 of the body); the Teams `Authorization: HMAC` header
  (HMAC-SHA256 with the base64 security token); and the Matrix or Session
  `X-Plexus-Signature` (platform-bound HMAC-SHA256). A failed check answers
  `401`; a platform with no enabled bot answers `404`.
- **Replays.** Webex and Teams sign no timestamp header, so Plexus reads the
  time inside the signed body: Webex `data.created` and the Teams activity
  `timestamp`. A delivery whose time is missing, unreadable, more than five
  minutes old or more than one minute ahead of the Plexus clock is refused
  with `400`, and so is one with no message or activity id. Within that
  window, a delivery whose id was seen before is answered as a duplicate and
  not run again.
- **No session.** The inbound paths take no cookie and no CSRF token;
  they are rate limited per source IP on the webhook budget and read at most
  64 KiB of body.
- **Secrets.** The signing secrets and bot tokens are encrypted at rest
  (`routes/crypto.py`) and never returned by the API; Settings shows only
  whether each is set.
- **Outbound.** Native Slack and Webex replies and alerts go to `slack.com`
  (a Slack `response_url` that is not an HTTPS `slack.com` address is refused)
  and `webexapis.com`. Matrix and Session command replies go back in the
  signed request's HTTPS response, and their alerts go to the configured
  relay. The same outbound address guard applies to outbound requests; no
  redirects are followed.
- **What reaches the chat.** Answers are what the mapped user could see in
  Plexus. Secrets in configurations are masked; host names, addresses and
  alert text are not. Mentions and links in names are escaped.

## Troubleshooting

| Symptom | Cause |
|---|---|
| Slack says `dispatch_failed` or the platform shows `404` | No enabled bot for that platform, or it has no signing secret |
| `401` in the platform's delivery log | The signing secret or security token in Plexus is not the one the platform uses, the server clock is more than five minutes off (Slack), or a request was replayed |
| `400` in the Webex or Teams delivery log | The delivery's time is more than five minutes old or over a minute ahead of the Plexus clock (check the server's time sync), or the delivery had no id. A replayed delivery also gets this answer |
| "Your chat account is not linked" | No mapping for the id shown; add it under User mappings |
| "not enabled on this bot" | Tick the command under Allowed commands |
| "needs the ... feature" | Grant the feature to the user's access group |
| Webex never answers | No bot access token stored, or no `messages` webhook; in a group space the bot must be mentioned |
| No Acknowledge button on an alert | `ack` is not allowed on the bot |
| "The preset's credential is not one your Plexus account may use" | The copied job used another person's credential. Use a saved job preset so each person can select their own credential. |
