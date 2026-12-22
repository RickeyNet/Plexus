# Path Tests - Usage Guide

A path test is a traceroute from the Plexus server to a target, run on a
schedule. Every run is stored with its hops, so you can see the route the
traffic takes, when it changed, and whether the destination still answers.
Plexus raises an alert when the destination stops answering, when the path
changes, or when the round trip time to the destination stays too high.

Path tests are on the Monitoring page. Reading them needs the `monitoring`
feature; creating, changing, deleting and running one is for admins only
(see [Permissions](#permissions)).

Each row of **Monitoring > Services > Path tests** says why the test is
flagged under its status: the error of the last run, or, when the target
did not answer, the farthest hop that did (`hop 4 (192.0.2.9, core-sw-1) of
6 tried`), or a round trip above its warning. The test's inventory device
links to its device page. A click on the row opens the test's detail, which
has its own URL (`/monitoring/services/path-tests?path_test=<id>`, Back
closes it): the same reason, the last hop that answered with a link to its
device, the test's device, a link to its alerts in the Alerts list (those
about this test by its id, `?subject_kind=path_test&subject_ref=<id>`), the
hops and the run history. Two links there open the topology map (they need
the `topology` feature): **Show on map** draws the hops of the run shown
([A path test run on the map](path-trace.md#a-path-test-run-on-the-map)), and
**Trace path** traces the same way over the collected routes and firewall
rules ([The URL of a trace](path-trace.md#the-url-of-a-trace)).

## What a run does

A run sends probes with a growing TTL (1, 2, 3 ...) towards the target. Each
router on the way that drops a probe because its TTL ran out answers with an
ICMP "time exceeded", which tells Plexus the router's address. The run
sends **three probes per TTL**:

| Hop field | Meaning |
|---|---|
| `ttl` | the hop number |
| `address` | the address that answered; `null` when no probe was answered |
| `rtt_ms` | the mean round trip time of the answers; `null` when none |
| `loss_pct` | the share of the three probes not answered (0, 33.3, 66.7 or 100) |
| `host_id`, `hostname` | the inventory host that owns the address (its management address, a recorded interface IP or a stored interface address); `null` otherwise. No reverse DNS lookup is made |

A run stops when:

- the destination answers (an echo reply, or an ICMP destination
  unreachable sent by the destination itself: the destination was reached);
- another router answers with a destination unreachable (network, host or
  administratively prohibited): the destination was not reached;
- `max_hops` is reached;
- five hops in a row did not answer at all (a firewall that drops the
  probes would otherwise cost a wait at every remaining hop);
- the run's time limit (90 seconds) passes.

The run's status is `reached` when the destination answered, `unreached`
when it did not, and `error` when the run could not be made at all (the
target was refused or did not resolve, the server cannot run a traceroute,
the probe could not be sent); `last_error` says why. A test that never ran,
or is disabled, shows `unknown`.

Each probe waits up to 2 seconds for its answer. At most four runs go at
once on a server; a test whose interval is due waits for a free slot.

## Protocols, and what a firewall does to each

| Protocol | Probe | The destination answers with | Port |
|---|---|---|---|
| `icmp` (default) | ICMP echo request | an echo reply | none |
| `udp` | UDP datagram | an ICMP port unreachable (nothing should listen on the port) | `port`, default 33434 |

- A firewall that drops ICMP echo requests towards the destination makes an
  `icmp` test end as `unreached`, although the destination is up. Use `udp`,
  or a port the firewall lets through.
- A firewall that drops UDP to high ports, or does not send port
  unreachable messages, does the same to a `udp` test. A destination that
  has a service on the port answers with data instead; Plexus counts that as
  reached too.
- A firewall or router that does not send "time exceeded" messages shows as
  a hop that did not answer (`address` null). The hops after it still show.
- Routers limit how many ICMP errors they send per second. Two tests through
  the same router at the same moment can each lose an answer; that is why a
  single lost answer is never counted as a path change (below).
- A path with several equal routes (load balancing) can answer one TTL from
  different routers. The hop shows the address that answered most often.

## Where it runs from, and what the server needs

The probes leave **from the Plexus server**, or from a **remote poller**
when the test names one (`poller_id`, **Run from** in the form): the poller
traces from its site and sends the hops, and this server stores, compares
and alerts on them as on its own runs ([Probes and path tests from a
poller](remote-pollers.md#probes-and-path-tests-from-a-poller)). A test shows
the path from there to the target, not the path between two of your devices.
There is no device-sourced traceroute. A poller needs Linux too (the agent's
image is the Plexus image).

The traceroute needs **Linux**. Plexus runs as a normal user with no extra
capabilities, so it uses the kernel's unprivileged ways:

- `icmp`: an ICMP datagram ("ping") socket. Linux allows it only to the
  groups in `net.ipv4.ping_group_range`. Docker sets that range to every
  group inside a container by default; on a server where it does not cover
  the Plexus user's group, an `icmp` run ends as `error` with "the Plexus
  user's group is outside net.ipv4.ping_group_range". Widen the range
  (`sysctl -w net.ipv4.ping_group_range="0 2147483647"`) or use `udp`.
- `udp`: a normal UDP socket; needs nothing.
- The router answers are read from the socket error queue (`IP_RECVERR`,
  `IPV6_RECVERR`), which Linux has. IPv6 targets work the same way.

The monitoring setting `icmp_privileged` does not apply: path tests never use
raw sockets.

On another platform (a development machine on Windows or macOS) the list
answers `"supported": false` with the reason. Tests can still be defined;
each run ends as `error`.

## The target and the outbound address check

The target is a host name or an IP address. When a test is saved and before
every run, the target goes through the outbound address check (the same one
webhooks and integrations use, see [Webhooks](webhooks.md)): cloud metadata
addresses are always refused, link-local, multicast and reserved addresses
are refused, and with `APP_SSRF_BLOCK_PRIVATE=true` private addresses too.
The probes go to the first address the check returned, so a second DNS
answer cannot move a run to another address. A run whose target is refused
ends as `error`. A test a remote poller runs is checked by the poller's
check at every run, not when it is saved here (its target may be a name only
the site's DNS knows).

## How a path change is detected

The **path** of a run is the list of hop addresses in TTL order. A hop that
did not answer is a wildcard: it matches any address. Hops that did not
answer at the end of the list are left out.

Two paths **differ** when they have a different number of hops, or when they
have different addresses at a hop where both answered. So a run where one
router did not answer (rate limiting, a lost packet) is **not** a change.

Only runs that reached the destination are compared (an unreached run has
no complete path):

1. The first reached run becomes the stored path.
2. A reached run whose path differs from the stored one is noted as a
   possible new path. Nothing is reported yet.
3. If the next reached run has the same new path, the change is confirmed:
   that run is marked `changed`, its path becomes the stored path, and the
   test's `last_changed_at` is set. If the next reached run is back on the
   stored path, the possible new path is dropped.

A hop that did not answer in the stored path is filled in from a later run
on the same path, so a lost answer in the first run does not hide that hop
forever.

Changing a test's target, protocol, port or inventory host starts the stored
path again (and resolves the test's open alerts).

## Alerts

| Alert (metric) | Raised when | Resolved when | Dedup key |
|---|---|---|---|
| `path_unreachable` | `failures_to_alert` runs in a row did not reach the destination | the first run that reaches it | `pathtest:{id}:unreachable` |
| `path_changed` | a path change was confirmed (two runs), with `alert_on_change` on | a confirmed path is again the one from before the change; otherwise an operator clears it. Turning `alert_on_change` off resolves it at the next run | `pathtest:{id}:changed` |
| `path_latency` | `failures_to_alert` reached runs in a row had a destination round trip time above `latency_warn_ms` | the first reached run at or below it, or when `latency_warn_ms` is removed | `pathtest:{id}:latency` |

All three are warnings, of alert type `path_test`. An alert is raised once
and not again while its condition lasts. A run with status `error` raises
and resolves nothing and does not count towards a streak; an unreached run
does not count towards the latency streak.

Where the alert goes depends on the test's inventory host (`host_id`):

- **With a host** (the destination's host, usually): a monitoring alert on
  that host. It is listed on the Alerts tab, goes to the notification
  channels when it is opened, resolves by itself when the condition clears,
  and honours the alert suppressions of that host, its group or the metric.
  An operator acknowledgement holds the alert until it resolves.
- **With no host**: a monitoring alert with no host, about the test. It is
  listed on the Alerts tab under the test's name (to administrators and
  other users not limited to inventory groups, who are the ones that see
  the test), goes to the notification channels and resolves by itself like
  one on a host; only a global suppression of the metric holds it back.

Either way, when the alert resolves the channels get a recovery notice
([Alert notification channels](alert-notification-channels.md#routing)).

Disabling or deleting a test resolves its open alerts.

## Retention

Every run is one row in `path_test_runs` with its hops. Runs are kept for the
monitoring retention (`retention_days`, default 30 days) and deleted by the
monitoring retention cleanup. A test's settings, status, newest hops and
stored path stay until the test is deleted; deleting it deletes its runs.
Deleting the test's inventory host keeps the test, without a host. See
[Data Retention](../DATA_RETENTION.md).

## Permissions

| Action | Who |
|---|---|
| List the tests, read a test's runs | users with the `monitoring` feature |
| Create, change, delete, run now | admins |

Creating and running a test makes the server send traffic to an address an
admin chose, so the changes are admin only, even for holders of
`monitoring.write`.

Object permissions: a test with an inventory host is visible to a user
limited to selected inventory groups when they can read that host; a test
with no host is visible only to users with no such limit. A test outside
your scope answers 404. A hop keeps its address for every reader, but its
inventory host (`host_id`, `hostname`) is shown only to a user who can read
that host. Every change is written to the audit log (category
`monitoring`, actions `path_test.created`, `path_test.updated`,
`path_test.deleted`, `path_test.run`).

## Fields

| Field | Values |
|---|---|
| `name` | 1 to 120 characters, unique (ignoring case) |
| `target` | a host name or an IP address, 1 to 255 characters |
| `host_id` | an inventory host, or `null` |
| `protocol` | `icmp` (default) or `udp` |
| `port` | `udp` only: 1 to 65535, default 33434; `null` for `icmp` |
| `max_hops` | 1 to 64, default 30 |
| `interval_seconds` | 300 to 86400, default 900 |
| `enabled` | default `true`; a disabled test is not run by the schedule |
| `alert_on_change` | default `true` |
| `latency_warn_ms` | a number above 0, or `null` (no latency alert) |
| `failures_to_alert` | 1 to 10, default 2 |
| `poller_id` | a remote poller that runs the test from its site, or `null` (default): this Plexus server. Changing it starts the stored path over |

At most 200 path tests. The schedule checks every 15 seconds for tests whose
interval has passed and runs them while monitoring is enabled (the global
monitoring switch). When several Plexus processes share the database, each
test is claimed by one of them per run. A test that names a remote poller
is left to that poller, or while it is offline to its failover (this server,
its backup poller, or nobody).

## API

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/monitoring/path-tests` | monitoring | `{"path_tests": [...], "supported": true, "unsupported_reason": ""}`, sorted by name |
| `POST /api/monitoring/path-tests` | admin | Create (the fields above); 201 with the test |
| `PUT /api/monitoring/path-tests/{id}` | admin | Change any of the fields |
| `DELETE /api/monitoring/path-tests/{id}` | admin | Delete the test and its runs; resolves its alerts |
| `POST /api/monitoring/path-tests/{id}/run` | admin | Run now (stored, alerts evaluated); returns the test after the run; `409` for a disabled test, and for one a remote poller runs (it runs at its interval) |
| `GET /api/monitoring/path-tests/{id}/runs?hours=24&changes_only=false` | monitoring | The runs of the last `hours` (1 to 720), newest first, at most 500; `changes_only=true`: only the runs that confirmed a new path |
| `GET /api/monitoring/path-tests/{id}/runs/{run_id}` | monitoring | One run of the test; `404` for an unknown run or one of another test |

A test in the responses carries its settings, `hostname`, `status`,
`status_since`, `last_run_at`, `last_rtt_ms` (the destination's round trip
time), `last_hop_count`, `last_error`, `last_changed_at`, `hops` (of the
newest run), `poller_id` and `poller_name`, `trace_source` (in the list only:
the address the test runs from, `""` when not known), `created_by`, `created_at` and
`updated_at`. A run carries `id`,
`started_at`, `status`, `hop_count`, `rtt_ms`, `changed`, `path_hash` (an id
of the run's path, `*` standing for a hop that did not answer) and `hops`.

Errors: an invalid field answers 400 with a message saying which, a refused
target 400, an unknown inventory host 400, a name in use 409, an unknown test
404.

## Limits

- Runs from the Plexus server or a remote poller; no traceroute from a device.
- No detection of asymmetric routing (the return path is not seen).
- No alert on the latency or loss of a single hop, only on the destination's
  round trip time.
- On the topology map, the way between two hops is the map's shortest way, not
  a measured one.
- No continuous (MTR-style) runs and no reverse DNS names for the hops.
