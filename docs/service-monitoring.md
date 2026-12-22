# Service Monitoring - Synthetic Probes and Services

Plexus can check a service from the outside, the way a user reaches it, and
roll hosts, interfaces and those checks up into a **service** with a status,
an availability history and an SLA of its own. This page explains what a
probe and a service are, how their status, uptime, latency and loss are
computed, what alerts they raise, how long their data is kept and who may do
what.

Probes and services are vendor neutral: the checks run from the Plexus
server and cover any target it can reach, whatever the vendor behind it.

## Synthetic probes

A probe is a check the Plexus server runs on a schedule: an HTTP request, a
TCP connection, a DNS lookup or a ping. Each check is stored with its result
(`up` or `down`), its latency, its packet loss (ICMP only) and a short
detail (`HTTP 200`, `timeout`, `connection refused`, `certificate verify
failed`...). Response bodies, headers and credentials are never stored or
shown.

| Field | Meaning |
|---|---|
| `name` | Unique (ignoring case), up to 120 characters |
| `probe_type` | `http`, `tcp`, `dns`, `icmp` or `app` (an application read over its own API: see [App-Monitoring](app-monitoring.md)) |
| `target` | `http`: an `http://` or `https://` URL (up to 2000 characters, no `user:pass@`). `tcp`, `icmp`: a host name or an IP address. `dns`: the name to look up. `app`: the application's base URL (`https://ha.example.com:8123`), no query |
| `port` | `tcp` only, 1 to 65535 |
| `host_id` | Optional inventory host the probe belongs to: its alerts are raised on that host, and it follows the host's object permissions |
| `interval_seconds` | 30 to 86400, default 60 |
| `timeout_seconds` | 1 to 30, default 5. A check never takes longer (ICMP: plus a second per echo) |
| `failures_to_alert` | 1 to 10, default 2 |
| `severity` | `critical` (default) or `warning`: the severity of the probe's down alert |
| `latency_warn_ms` | Optional latency threshold in milliseconds |
| `options` | Per type, below. A key left out takes its default; an unknown key is refused |
| `poller_id` | Optional remote poller that runs the probe from its site (**Run from** in the form, shown once a poller exists); `null` (default): this Plexus server. See [Probes and path tests from a poller](remote-pollers.md#probes-and-path-tests-from-a-poller) |

### Options by type

| Type | Option | Default | Meaning |
|---|---|---|---|
| `http` | `method` | `GET` | `GET` or `HEAD` |
| | `expected_status` | `200-399` | Status codes and ranges that count as up, e.g. `200,301-302`. Redirects are never followed, so a `301` is the answer |
| | `body_contains` | `""` | Text some part of the body must contain (`GET` only). Up to 1 MiB of the body is read for it and then thrown away |
| | `verify_tls` | `true` | Check the server certificate |
| | `cert_warn_days` | `21` | Alert when the certificate expires within this many days (0: no certificate alert; https only) |
| `tcp` | `tls` | `false` | Make a TLS handshake after connecting, and read the certificate |
| | `verify_tls` | `true` | Check the certificate |
| | `cert_warn_days` | `21` | As for `http` |
| `dns` | `server` | `""` | The IP address of the DNS server to ask. Empty: the Plexus server's own resolver, which can only look up `A` and `AAAA` |
| | `record_type` | `A` | `A`, `AAAA`, `CNAME`, `MX`, `TXT`, `NS`, `PTR` or `SOA`. For `PTR` the target may be an IP address |
| | `expected` | `""` | When set, some answer must contain this text |
| `icmp` | `count` | `3` | Echo requests per check, 1 to 10 |
| `app` | `app` | (required) | `home_assistant` or `jellyfin` |
| | `verify_tls` | `true` | Check the server certificate |
| | `cert_warn_days` | `21` | As for `http` |

A check is up when:

- `http`: the status code is one of `expected_status` and, with
  `body_contains`, the body contains the text;
- `tcp`: the connection (and, with `tls`, the handshake) succeeds;
- `dns`: the server answers without an error and with at least one record of
  the type (and, with `expected`, one containing the text). With a `server`
  the query goes over UDP and again over TCP when the answer is truncated;
- `icmp`: at least one echo is answered. The latency is the mean round trip
  time, the loss the share of echoes lost. The monitoring setting
  `icmp_privileged` applies as it does to the poll;
- `app`: the application answers its API as it should (see
  [App-Monitoring](app-monitoring.md)). The latency is the time of its first
  request.

### Outbound address check

A probe makes the Plexus server send traffic to an address an operator
chose, so every target goes through the outbound address check of the
webhooks and integrations ([Event Webhooks](webhooks.md)): when the probe is
saved or tested and again at every check. The cloud metadata addresses
(`169.254.169.254` and the like) are always refused; link-local, multicast
and reserved addresses are refused; private and loopback ranges are allowed
unless `APP_SSRF_BLOCK_PRIVATE=true`; a name that does not resolve is
refused unless it is in `APP_SSRF_ALLOW`. The traffic goes to the address the
check approved, so a second DNS answer cannot move it elsewhere. For a DNS
probe the check covers the DNS server; the name looked up is only sent to
it. A probe a remote poller runs is checked at the poller's site, by the
poller's own check (its `APP_SSRF_*` settings) at every check, and not when
it is saved here: its target may be a name only the site's DNS knows.

### Status and schedule

| Status | Meaning |
|---|---|
| `unknown` | Never checked, disabled, or what it checks changed |
| `down` | `failures_to_alert` checks in a row failed |
| `up` | The last check passed |

A single failed check does not turn an `up` probe `down`: it shows in
`last_detail` and `consecutive_failures` until `failures_to_alert` is
reached. Changing the type, target, port, options or host of a probe, or
disabling it, starts its state over and resolves its open alerts.

The scheduler wakes every 5 seconds while monitoring is enabled and runs the
probes that are due (enabled, last run at least `interval_seconds` ago), at
most 20 at once, each in a task of its own: a slow or failing probe does not
hold up the others. With several Plexus processes on one database each check
is claimed by one of them. A probe that names a remote poller is left to
that poller (or, while the poller is offline, to its failover: this server,
its backup poller, or nobody). Changing the poller starts the probe's state
over.

### The probe list and its detail

Each row of **Monitoring > Services > Probes** says why the probe is flagged
under its status: down since when, the last check's error and the failed
checks in a row against `failures_to_alert`; a latency above its warning; a
certificate expired or expiring. The probe's host links to its device page.
A click on the row opens the probe's detail, which has its own URL
(`/monitoring/services/probes?probe=<id>`, Back closes it): the same reason,
the device, a link to its alerts in the Alerts list (those about this
probe by its id, `?subject_kind=probe&subject_ref=<id>`, every state; a
rename or a look-alike name changes nothing), and the checks of a period.
**Trace path** (users with the `topology` feature) opens the topology map with
the way from where the probe runs to what it checks, hop by hop
([The URL of a trace](path-trace.md#the-url-of-a-trace)); a DNS probe that
names no DNS server has none.

## Services

A service is a named set of members. A member is an inventory host, one
interface of a host, or a probe. Members with an empty `group_name` are
**required**; members that share a `group_name` form a **redundancy group**
(two core switches, two internet links).

### Member state

| Member | `up` | `down` | `unknown` |
|---|---|---|---|
| Host | The host's stored availability state is up | It is down (or unreachable behind a host that is down), also once it is no longer polled | Never polled (`not polled yet`), or an up host no longer polled (`not polled`, see [A poll that did not happen](monitoring.md#a-poll-that-did-not-happen)) |
| Interface | The newest interface table the poll stored for the host lists it up | Down or admin down, or the host is down | Not in the table, or no table stored |
| Probe | The probe is up | The probe is down | Never checked, or disabled |

Interface names are compared the way the critical interfaces are
(`Te1/0/1` matches `TenGigabitEthernet1/0/1`).

### Service status

| Status | When |
|---|---|
| `down` | A required member is down, or every member of a redundancy group is down |
| `degraded` | Not down, and some member of a redundancy group is down |
| `unknown` | No member has a known state, the service has no members, or it is disabled |
| `up` | Otherwise |

The status of every service is evaluated about once a minute while
monitoring is enabled (and right after a service is created or changed). A
new row is written to the status history only when the status changes.

Each row of **Monitoring > Services** says what brought the service down or
degraded it: each required member that is down, and each redundancy group
with all or some of its members down (`Redundancy group wan: 2 of 2 members
down (edge-rtr-1, edge-rtr-2)`). The list keeps its period in the URL
(`?days=`). A click on the row opens the service's detail, which has its own
URL (`/monitoring/services?service=<id>`, Back closes it): the same causes,
a link to the service's alerts in the Alerts list (those about it by its id,
`?subject_kind=service&subject_ref=<id>`),
and its members by redundancy group, each linked to what it is: a host to
its device page, an interface to its row on the device page, a probe to the
probe's detail.

### Uptime, latency and loss

| Metric | Computed as |
|---|---|
| Uptime % | Time weighted from the status history: (up + degraded) / (up + degraded + down) x 100. Degraded counts as available; unknown time is left out, the rule of the availability page |
| Latency | The mean latency of the checks of the service's probe members in the window (none without probe members) |
| Packet loss % | The mean loss of the ICMP checks of its probe members |

The detail of a service adds its status periods (newest first) and the
uptime of each UTC day of the window.

### SLA

A service can carry its own SLA: an uptime target with a warning level
(higher is better, the warning at or below the target, both 0 to 100) and a
latency target with a warning level (lower is better, the warning at or
above the target, the target above 0), over `window_days` (1 to 365, default
30). Each target and its warning are set together; leaving both empty means
no target for that metric. The status uses the same rule as the
[SLA targets](sla-monitoring.md): `met`, `warn`, `breach`, or `no_data`
without a value. The SLA of every enabled service is evaluated at most every
15 minutes, and at once with `POST /api/monitoring/services/evaluate`.

## Alerts

| Source | Metric | Severity | Dedup key |
|---|---|---|---|
| Probe failed `failures_to_alert` checks in a row | `probe_down` | the probe's `severity` | `probe:{id}:down` |
| Probe latency above `latency_warn_ms` for `failures_to_alert` checks in a row | `probe_latency` | warning | `probe:{id}:latency` |
| Certificate expires within `cert_warn_days` | `probe_cert_expiry` | warning | `probe:{id}:cert` |
| Service down / degraded | `service_down` / `service_degraded` | critical / warning | `service:{id}:status` |
| Service SLA at warning / breached | `sla_uptime`, `sla_latency` (type `sla_breach`) | warning / critical | `service:{id}:sla:{metric}` |

- A probe with a `host_id` raises its alerts on that host: they are listed
  on the Alerts tab, go to the notification channels, honour the host's
  alert suppressions and the monitoring cooldown, and resolve on their own
  when the condition clears (a check passes, the latency falls back, a
  renewed certificate is read).
- A probe without a host raises a monitoring alert with no host, about the
  probe: it is listed on the Alerts tab under the probe's name (for users
  not limited to inventory groups, who are the ones that see the probe) and
  resolves on its own like one on a host. A probe alert's resolve, with or
  without a host, sends a recovery notice to the channels.
- A service alert is a monitoring alert with no host, about the service:
  it is listed on the Alerts tab as "Service <name>" (a link to the
  service), can be acknowledged, and is counted like any other. A user
  limited to inventory groups sees it when they see the service (every
  member on a device of their groups) and acknowledges it when they can
  change the service; others get "Alert not found".
- Each alert is raised once per episode: a probe that stays down does not
  notify again until it has been up. A service alert is raised when the
  status gets worse than what was sent: degraded raises a warning; down
  closes that warning (without a notice) and raises a critical alert. A
  service back `up` resolves its status alert (`auto-resolved (service
  up)`) and the channels get a recovery notice; it can alert again after
  that. A service whose status turns `unknown` (disabled, no member data)
  or that is deleted closes its alerts without a notice.
- An active global alert suppression (no host or group) of the alert's
  metric (`service_down`, `service_degraded`, `sla_uptime`, `sla_latency`)
  or of every metric silences a service alert. A status alert silenced so
  is sent at the first evaluation after the suppression ends if the status
  lasts; an SLA alert is sent at the next status that gets worse.
- An SLA alert is raised when a metric's status gets worse than at the
  last evaluation (to `warn`, or to `breach`); a warning that turns into a
  breach is escalated to critical (one escalation notice). It resolves
  (`auto-resolved (target met)`) with a recovery notice at the first
  evaluation that finds the target met again; a target removed closes it
  without a notice; no data resolves nothing.

## Retention

| Data | Kept for |
|---|---|
| Probe checks (`synthetic_probe_results`) | The monitoring `retention_days` (default 30) |
| Probe daily rollups (`synthetic_probe_daily`: checks, up checks, latency count / sum / sum of squares / max, loss count / sum per UTC day) | `sla_retention_days` (default 400) |
| Service status periods (`service_status_history`) | `sla_retention_days`; the open period is kept |

The cleanup runs with the monitoring retention cleanup. A service latency
over a window longer than the raw retention is read from the daily rollups.

## Who can do what

| Action | Needs |
|---|---|
| See probes, their checks and services | `monitoring` |
| Create, change, delete, test and run probes | Admin (the server sends traffic to the target) |
| Create, change and delete services | `monitoring.write` |
| Evaluate every service now | Admin |

Object permissions: a probe with a `host_id` is visible to an account
limited to selected inventory groups when it can read that host; a probe
without one is visible to unrestricted accounts only. A service is visible
to such an account only when it can read every member (a probe member
through the probe's host; a service with no members: unrestricted accounts
only), and it may change or delete the service only when it can write every
member, the old ones and the new ones. Outside its read scope a service or
probe answers `404`.

Creating, changing, deleting, testing and running probes and creating,
changing, deleting and evaluating services are written to the audit log
under `monitoring` (`probe.created`, `service.updated`...).

## API

Times are ISO 8601 UTC (`2026-11-30T10:00:00Z`). Unknown ids answer `404`,
invalid bodies `400` with a `detail` saying what to fix, duplicate names
`409`.

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/monitoring/probes` | `monitoring` | `{"probes": [...]}` by name |
| `POST /api/monitoring/probes` | Admin | Create (`201`); at most 500 probes |
| `PUT /api/monitoring/probes/{id}` | Admin | Change any writable field |
| `DELETE /api/monitoring/probes/{id}` | Admin | Delete; resolves its open alerts |
| `POST /api/monitoring/probes/{id}/run` | Admin | Check now; the result is stored and alerts are evaluated. `409` for a disabled probe, and for one a remote poller runs (it checks at its interval; use the test to check from here) |
| `POST /api/monitoring/probes/test` | Admin | Check the probe in the body once: `{"status", "latency_ms", "packet_loss_pct", "detail", "cert_expires_at"}`; nothing is stored |
| `GET /api/monitoring/probes/{id}/results?hours=24` | `monitoring` | The checks of the last `hours` (1 to 720), oldest first, at most the newest 2000, and a `summary` of the whole period (`checks`, `up_checks`, `uptime_pct`, `latency_avg_ms`, `latency_max_ms`, `packet_loss_avg_pct`) |
| `GET /api/monitoring/services?days=30` | `monitoring` | `{"services": [...]}` by name, each with its members and their state, `sla`, `sla_status` and the `availability` of the last `days` (1 to 365) |
| `GET /api/monitoring/services/{id}?days=30` | `monitoring` | One service plus `history` (status periods, newest first, at most 200) and `daily` (uptime per UTC day) |
| `POST /api/monitoring/services` | `monitoring.write` | Create (`201`); at most 200 services |
| `PUT /api/monitoring/services/{id}` | `monitoring.write` | Change any writable field; `members` replaces every member |
| `DELETE /api/monitoring/services/{id}` | `monitoring.write` | Delete |
| `POST /api/monitoring/services/evaluate` | Admin | Evaluate the status and SLA of every service now: `{"services": n, "evaluated_at": "..."}` |

Create a probe:

```json
POST /api/monitoring/probes
{
  "name": "Portal health page",
  "probe_type": "http",
  "target": "https://portal.example.com/health",
  "failures_to_alert": 2,
  "latency_warn_ms": 500,
  "options": {"expected_status": "200", "body_contains": "ok"}
}
```

Create a service with a redundant pair of core switches, one required
uplink interface and the probe:

```json
POST /api/monitoring/services
{
  "name": "Imaging backbone",
  "members": [
    {"member_type": "host", "host_id": 12, "group_name": "core"},
    {"member_type": "host", "host_id": 13, "group_name": "core"},
    {"member_type": "interface", "host_id": 12, "if_name": "Te1/0/1"},
    {"member_type": "probe", "probe_id": 1}
  ],
  "sla": {"uptime_target_pct": 99.9, "uptime_warning_pct": 99.5, "window_days": 30}
}
```

A member is `{"member_type", "host_id", "if_name", "probe_id", "group_name"}`
(at most 200): `host` needs `host_id`, `interface` needs `host_id` and
`if_name`, `probe` needs `probe_id`; `group_name` is up to 60 characters.

## Limits

- **Test** always checks from this Plexus server, also for a probe a remote
  poller runs.
- HTTP probes send no authentication headers.
- A service's latency and loss come from its probe members only; host
  members contribute their availability, not the poll's response times.
