# Remote Pollers - Usage Guide

A remote poller is a small agent that runs at a remote site (another
campus, a building across the city) and polls the inventory hosts assigned
to it from there: SNMP and ping, the same reads the central monitoring poll
makes. It sends the results to the central Plexus server over HTTPS, and
central stores and evaluates them exactly as its own polls: the same poll
rows, alerts, availability, SLA figures and Devices tab. It can also run
synthetic probes and path tests from the site (so "slow from the clinic" is
measured at the clinic), and receive the site's syslog messages, SNMP traps
and flow exports and relay them to central. Use one when a
site's devices are behind a WAN link that the central server reaches badly,
or when SNMP across the WAN costs too much bandwidth.

Managing pollers is for admins (**Settings > Monitoring > Remote pollers**).
Which poller polls a group or a host is set in the group and host forms of
the Inventory page (**Polled by**), also by admins only (see
[Permissions](#permissions)).

## How it works

- **Central owns everything.** The agent has no database and keeps nothing
  about the inventory. It runs from the same code and image as Plexus
  (`python -m netcontrol.remote_poller`) and connects to central; nothing
  connects to the agent, so it needs no inbound port (except the UDP ports
  it listens on for the site's syslog, traps or flows, when you give them).
- **Each cycle** the agent asks central for its work (`GET
  /api/poller/v1/work`): its hosts with their address, device type,
  effective poll interval and SNMP settings, the monitoring settings the
  poll needs, and the hosts a manual **Poll Now** asked for. It polls the
  hosts that are due on their interval (the same per-group and per-host
  intervals and minimum as the central scheduler, see
  [Poll intervals per group and host](monitoring.md#poll-intervals-per-group-and-host))
  and the hosts a Poll Now asked for, then posts the results
  (`POST /api/poller/v1/results`). Every request is a check-in.
- **Central** checks that every result is for a host assigned to that
  poller (any other is refused, counted and logged), checks every value of
  the result (types, ranges, string and list lengths), and runs the same
  processing as a central poll: the poll row, availability transitions,
  interface rates, alert rules, baseline alerts, metrics and then the host
  down evaluation. Every result is stored under the time the poller read
  it, not the time it reached central.
- **The central scheduler** never polls a host a poller polls. A manual
  **Poll Now** (the Devices tab, the admin run-now, a re-poll after a trap)
  does not poll it either: it asks its poller to poll it at its next
  check-in, and says so ("2 hosts are polled by a remote poller (North
  campus): a poll was requested for its next check-in").

## Set up a poller

1. **Settings > Monitoring > Remote pollers > Add poller**: a name (the
   site) and an optional description.
2. Copy the token shown. **It is shown once**: Plexus keeps only its
   SHA-256 hash. The dialog also shows the command that writes the token
   file and the commands that start the agent; the token is never part of
   a command.
3. Start the agent at the site (below).
4. Assign hosts: in **Inventory**, edit a group and set **Polled by** to the
   poller, or edit a host and choose it for that host alone.

The poller list shows each poller's state (**Online**, **Offline**,
**Disabled**, **Not connected yet**), its last check-in and address, the
agent version, its last error and how many hosts it is assigned.

### Run the agent with Docker

The agent runs from the Plexus image (the compose file builds it as
`plexus-app:local`, or `PLEXUS_IMAGE`). It needs no database, no volume
but the token file, and no published port (unless it listens for syslog,
traps or flows: see [Syslog, traps and flows at the site](#syslog-traps-and-flows-at-the-site)). The token is read from a file,
so it does not show in `docker inspect` or a process list; the container
user is uid 1000.

First write the token file. The command reads the token from standard
input, so it never lands in the shell history or a process list, and the
`umask` in the subshell creates the file readable by its owner only. Run it,
paste the token, press Enter, then Ctrl-D:

```sh
( umask 077; rm -f poller_token; cat > poller_token )
```

Then start the agent:

```sh
sudo chown 1000 poller_token
docker run -d --name plexus-poller --restart unless-stopped \
  -v "$PWD/poller_token:/run/secrets/poller_token:ro" \
  -e PLEXUS_CENTRAL_URL=https://plexus.example.com \
  -e PLEXUS_POLLER_TOKEN_FILE=/run/secrets/poller_token \
  plexus-app:local python -m netcontrol.remote_poller
```

Or as a compose service at the site (a separate compose file there; the
central compose file is not changed):

```yaml
services:
  plexus-poller:
    image: plexus-app:local
    command: ["python", "-m", "netcontrol.remote_poller"]
    restart: unless-stopped
    environment:
      PLEXUS_CENTRAL_URL: https://plexus.example.com
      PLEXUS_POLLER_TOKEN_FILE: /run/secrets/poller_token
      # PLEXUS_POLLER_CA_BUNDLE: /run/secrets/plexus_ca.pem
    secrets:
      - poller_token
secrets:
  poller_token:
    file: ./poller_token
```

The ping works as it does on the central server (same image, same ICMP
settings, sent from central with the work). The agent must reach the
devices on SNMP (UDP 161) and ICMP (and the targets of the probes and path
tests it runs), and central on HTTPS.

### Options

| Option | Environment variable | Meaning |
|---|---|---|
| `--central-url` | `PLEXUS_CENTRAL_URL` | central's address, `https://...` |
| `--token-file` | `PLEXUS_POLLER_TOKEN_FILE` | file holding the token (else `PLEXUS_POLLER_TOKEN`) |
| `--ca-bundle` | `PLEXUS_POLLER_CA_BUNDLE` | PEM file of the CA(s) to trust for central, instead of the system CAs (only these are trusted then) |
| `--buffer-per-host` | `PLEXUS_POLLER_BUFFER_PER_HOST` | results kept per host while central is unreachable (1 to 20, default 1) |
| `--syslog-port` | `PLEXUS_POLLER_SYSLOG_PORT` | UDP port to receive syslog on and relay it (0, the default: off). See [Syslog, traps and flows at the site](#syslog-traps-and-flows-at-the-site) |
| `--trap-port` | `PLEXUS_POLLER_TRAP_PORT` | UDP port to receive SNMP traps on (0: off) |
| `--netflow-port` | `PLEXUS_POLLER_NETFLOW_PORT` | UDP port to receive NetFlow v5 / v9 and IPFIX on (0: off) |
| `--sflow-port` | `PLEXUS_POLLER_SFLOW_PORT` | UDP port to receive sFlow v5 on (0: off) |
| `--once` | | run one cycle and exit (exit code 1 when central could not be reached) |

## Token handling and what leaves central

- A token is `plx_poller_` and 32 random bytes; central stores its SHA-256
  only and compares in constant time. **Rotate token** gives a new one and
  the old one stops working at once; **Disable** and **Delete** refuse the
  poller at its next request (401). Creating, rotating, disabling,
  enabling, deleting a poller and every assignment change are written to
  the audit log (category `monitoring`, actions `remote_poller.*`).
- The token works on the poller API only, and the poller API takes nothing
  else: a user session or the server API token is refused there, and a
  poller token is refused everywhere else.
- **What a poller receives**: for its own hosts only, the host id, name,
  address, device type, effective poll interval and the SNMP settings
  **with their credentials** (community, SNMPv3 user and passwords, with
  `{{secret.NAME}}` references resolved on central); the monitoring
  settings the poll reads (ICMP, VPN and layer 2 switches, concurrency,
  timeout, intervals); and the OID map of each device type. For the probes
  and path tests it runs: their type, target, port, interval, timeout and
  options, and for an application probe **its token or API key**. Monitoring
  never receives an SSH or CLI credential. [Jobs](#running-a-job-at-a-site)
  need separate pairing and permission.
- **HTTPS only.** Central answers the poller API only over HTTPS: the
  connection's own scheme, or `X-Forwarded-Proto: https` from a reverse
  proxy that `FORWARDED_ALLOW_IPS` trusts (the bundled nginx sets the
  header and `docker-compose.yml` trusts it). The same header sent by any
  other client is ignored. For a lab without TLS, set
  `PLEXUS_POLLER_ALLOW_HTTP=1` on central **and** on the agent; the poller
  list then shows a warning. Never in production: the SNMP credentials
  would cross the network in clear text.
- The agent verifies central's certificate against the system CAs, or
  only against `--ca-bundle`. There is no switch that turns verification
  off. Its requests go through Plexus' outbound HTTP sender (no redirect
  followed, the address checked). It never logs the token or a credential.
- The poller API is rate limited per address with the webhook receivers'
  budget, and a results POST is limited to 200 results and 8 MB.

## Running a job at a site

Monitoring and jobs use separate connections. Jobs start **off**, including
after an upgrade. Assigning a host never authorizes sending an SSH login.
An administrator must first set up the [job channel](../deploy/DEPLOYMENT.md#optional-job-channel).

1. Under **Settings > Monitoring > Remote pollers**, open **Jobs: Off**.
   Under **Assigned and central devices**, verify each device's SSH fingerprint and port against
   a trusted record and save the device key. Check the poller's job key
   against the site console. Select **Allow jobs**, choose access groups
   (none means admins only) and explicitly grant any secret variables the
   site may receive. The variable's **Usable by** rule still applies.
   Save and confirm. The machine's operator can read credentials and
   commands during a run. Use a limited, site-specific account.
2. In **Delegator > Jobs**, launch **Template Configurator** with a template
   or [Ansible](#ansible-at-a-site) with an environment. Choose
   **Automatic** or **Use assigned pollers**, your own credential and up to 256
   confirmed inventory devices. Check the devices, sites and mode. Even a
   dry run signs in. A device override wins over its group's assignment;
   unassigned devices run centrally. Monitoring backups never take jobs.
   The confirmed device list is fixed, even for a dynamic group.
3. You need **Jobs** with **Modify**, permission to run the task (and
   commit for a live change), and write access to every target. Normal
   approval and queue rules apply. Only IOS and IOS XE devices are
   supported. Session recording, arbitrary addresses, schedules, chat
   launches and other tasks cannot use this channel.
4. Open the job to watch each device's task messages and outcome. The
   poller masks the login and resolved secrets before sending output.
   Command echoes, session transcripts and exception details stay off the
   stream. If the link drops, the poller keeps up to 256 updates in memory
   and sends missing lines in order when it reconnects within its lease.
   **Output incomplete** marks lost or oversized output. **Not started**
   means the device task did not start. A **Released once** entry tells
   you if the site received access to the login. **Outcome unknown**
   means a change may have happened, including when SSH disconnected during
   a push or save.
   Choose **Cancel Job** to withdraw waiting devices and stop running work.
   **Cancelling** lasts until the workers acknowledge the stop or their
   leases expire. An offline worker gets the stop when it reconnects.
   Without acknowledgement within the lease (at most 30 seconds), the
   device's outcome is unknown. Cancellation does not undo changes.
5. To **Retry** or **Run Live**, review the outcomes and choose devices.
   Only devices that never started are selected by default. Inspect any
   uncertain devices before confirming. Each run needs a fresh destination
   review and any required approval. Plexus never retries automatically.
   Two records with the same SSH key count as one device: select just one
   record and wait for an earlier worker's lease to end.

**Automatic** uses the assigned poller only if **Allow jobs** is on,
your account is allowed and the compatible job worker has checked in
within 15 seconds. A monitoring check-in alone is not enough. Otherwise
the preview shows **Central** for that device. Automatic still checks the
verified port and key for pinned devices and needs an isolated worker on
Central for those devices. **Use assigned pollers** instead refuses the
whole launch if an assigned site is unavailable. Choose **Central** to
use the ordinary central runner for all devices.

The [job form, saved jobs and workflow steps](jobs.md#where-each-device-runs)
use the same choices. Saving a choice sends no login. The person starting
the run confirms the sites; a step may override the saved choice. A changed
plan needs a new review. The job keeps one result across sites: a success
and a failure give **Partial**. Losing a site after work starts never sends
its devices to a backup or retries them centrally. Completed devices keep
their results, and an unacknowledged change can leave the job **Failed**
with an unknown device outcome.

Clear **Allow jobs** to stop delivery while monitoring continues. Disabling
the poller or rotating its token also removes its pairing. If compromised,
rotate the token and exposed device credentials, end device sessions,
verify changes and pair a rebuilt poller with a new key.

The interactive API uses `POST /api/jobs/remote/preview` and
`POST /api/jobs/remote/launch` with the same launch settings and a
single-use confirmation valid for two minutes. The site uses only
`POST /api/poller/jobs/v1` for jobs, with both its token and client
certificate.

### Ansible at a site

Only a signed-in administrator can launch Ansible. Under **Run from**, choose
**Use assigned pollers**, then keep the task's environment or choose another.
Check its name and version in the confirmation. Changing the playbook or the
selected version invalidates the plan. Each device gets its own isolated run
at the confirmed destination. A dry run uses Ansible check mode.

Use one play for `all` or `plexus_targets`, without fact gathering. For example:

```yaml
- hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Read the software version
      cisco.ios.ios_command:
        commands: ["show version"]
```

Supported tasks are `cisco.ios.ios_command` with a list of `show` commands,
`cisco.ios.ios_config` with `lines`, `ansible.builtin.debug` with a literal
`msg` and `ansible.builtin.pause` with 1–600 `seconds`. Use literal values,
no extra inputs, variables, delegation or includes. The limit is 256 tasks
and 64 KiB. The site sends task progress and outcomes, not command output.

Every destination must verify the selected environment before any site
receives a login. Each site checks again before claiming a device. An
isolated run can use only the confirmed device connection. Debug and pause
plays need no network. **Not started** can mean the image is missing, its
dependencies differ, the runner is unavailable or it cannot restrict SSH
to that device. Check the job log and
[site installation](../deploy/DEPLOYMENT.md#optional-job-channel). Plexus
never downloads another image or moves the run to a different site.

If a configuration step may have started before a failure, or the site
cannot confirm that a cancelled run stopped, the device outcome is
**Unknown**. Inspect the device before retrying.

## What a remote poll covers

| Part of the poll | Remote poller |
|---|---|
| Ping (ICMP) reachability, latency, loss; ping decides down | yes |
| SNMP CPU, memory, uptime, interfaces and their counters | yes |
| SNMP health reads: modules, power, fans, temperature, PoE, BGP / OSPF / EIGRP / IS-IS / IP SLA, HA and FHRP, Cisco IPsec tunnels, spanning tree, LACP | yes |
| APC UPS state | yes |
| SSH / CLI reads (VPN sessions, route tables, DHCP pools of IOS) | **no** |
| Custom OID profiles (single values and tables; central sends the entries of each host with the work) | yes |
| Hardware component inventory, wireless controllers, QoS statistics | **no** (they keep their state in central's database) |
| OPNsense API health | **no** (central holds the API key) |
| Flow (NetFlow / sFlow / IPFIX), syslog and SNMP traps | **yes**, when the agent listens for them (relayed to central, see below); else they go to central |
| Synthetic probes and path tests | **yes**, those that name the poller (**Run from**); the others run on central |
| Topology / API vendor collectors | **no**: they run on central |

So remote polling covers the SNMP and ping poll of every SNMP vendor the
same way (Cisco, Juniper, Arista, Fortinet, PAN-OS, APC and the rest);
API-collected vendors (Meraki, Cato, AWS, Azure ...) are collected by
central as before.

### Health memory

The state-change checks remember things between polls: BGP peers seen
established, OSPF / EIGRP / IS-IS neighbors and IP SLA probes seen
healthy, HA units seen OK and HA roles, IPsec peers seen up, LACP members
seen bundled, the spanning tree root and its topology change count. For a
remotely polled host this memory lives in the agent's process only, and
only the agent evaluates these checks: central stores the states the agent
read and raises alerts from them, never a second evaluation of its own.

**What an agent restart loses**: that memory, exactly as a central restart
would without its `health_memory` table. After a restart a peer, neighbor
or bundle member that went down during the restart is not alerted (it was
never seen up by the new process), and an HA role change or a spanning tree
root change across the restart is not reported. Items seen up again are remembered from then on. The IPsec
peers list and **Forget peer** of the device page show nothing for a
remotely polled host (that list is the memory central holds). An IPsec peer
known only from the configuration backup is not tracked by a poller.

## Probes and path tests from a poller

A synthetic probe ([Services and probes](service-monitoring.md#synthetic-probes))
or a path test ([Path tests](path-tests.md)) can run from a poller's site:
choose the poller under **Run from** in its form (`poller_id` in the API;
the field shows once a poller exists). The list shows "From *poller*" under
the target.

- The poller runs each check on its interval with central's own check code
  (HTTP, TCP, DNS, ICMP and application probes; ICMP and UDP traceroutes),
  in tasks of their own so a slow traceroute never delays a poll, and sends
  the results with its next results request. Central stores them and raises
  and resolves alerts exactly as for its own checks: the same results,
  daily rollups, statuses, path change detection, service members, SLA and
  notices. A traceroute's hops are named after central's inventory.
- **The target is checked at the site**: the poller's outbound address
  check (its own `APP_SSRF_ALLOW` / `APP_SSRF_BLOCK_PRIVATE`) at every
  check, not central's when the check is saved, so a target may be a name
  only the site's DNS resolves.
- **Failover.** While the poller is failed, its checks follow its
  **Failover** setting as its hosts do: central runs them, or the backup
  poller does, or (failover **None**) nobody: their status then stays as it
  was last seen. They go back to the poller with its hosts. A disabled or
  deleted poller's checks run on central.
- **Run now** is not offered for a check a poller runs (the API answers
  409): it runs at its interval. A probe's **Test** checks from central.
- An application probe's token or API key goes to the poller with the work.
  Moving such a probe to another poller, or back to central, asks for the
  credential again.
- Central refuses a result for a check the poller does not run (nor is
  assigned), one older than 21 of the check's intervals and one not newer
  than the check's last stored result (`checks_rejected`, `checks_stale`,
  `checks_invalid` in the poller's counts). A poller keeps at most 2,000
  results of each kind while central is unreachable (`checks_dropped`).

## Syslog, traps and flows at the site

Start the agent with a listener port for what the site's devices should
send it (none by default):

| Option | Receives | Relayed as |
|---|---|---|
| `--syslog-port 5514` | syslog over UDP | the message as received |
| `--trap-port 10162` | SNMP v1 / v2c / v3 traps | the trap as received |
| `--netflow-port 2055` | NetFlow v5 / v9, IPFIX | the decoded flow records |
| `--sflow-port 6343` | sFlow v5 | the decoded flow records |

Point the devices the poller polls at the poller's address. The container
user cannot bind ports below 1024: publish the standard port onto the one
the agent listens on (`-p 514:5514/udp -p 162:10162/udp -p 2055:2055/udp`).

- **Only the poller's hosts.** A datagram is taken only from the address of
  a host the poller polls (the same rule as central's listeners by
  default); anything else is dropped and counted (`relay_refused_source`).
  Central checks it again: an event or flow export whose source is not one
  of the poller's hosts is refused (`relay_rejected`).
- **Syslog and traps** are sent to central as they were received and handled
  there exactly as by central's own UDP receivers: parsed, stored under
  **Monitoring > Events**, run through the syslog and trap rules, an SNMPv3
  trap decoded with the source host's keys. They are stored at the time
  central receives them (about 10 seconds later, longer while central is
  unreachable). **Informs are not answered**: send traps, not informs, to a
  poller.
- **Flows** are decoded at the site with the flow collector's parsers (the
  NetFlow v9 / IPFIX templates are kept in the agent), so only the records
  cross the WAN; central stores them as its collector's, linked to the
  exporter's inventory host, and counts the exporter.
- While central is unreachable the agent keeps at most 20,000 messages and
  traps (32 MB) and 200,000 flow records; past that the newest are dropped
  and counted (`relay_dropped`). What is kept is sent when central answers.
- With a listener open the agent checks in at least every 10 seconds.

## When a poller is offline

An enabled poller with assigned hosts that has not checked in for **Poller
offline after (intervals)** global poll intervals (**Settings >
Monitoring**, `poller_offline_after_intervals`, default 3, 2 to 20; at
least 5 minutes) raises one `poller_offline` alert (critical, notified,
dedup key `poller:<id>:poller_offline`). It is shown on the first host the
poller polls (an alert belongs to a host), names the poller, counts its
hosts and says where they failed over to, and honours suppressions of that
host or its group. The check runs after every scheduled monitoring cycle on
central. The alert resolves at the poller's next check-in, when the poller
is disabled or deleted, or when it polls no host any more.

### Failover

Each poller has a **Failover** setting (**Settings > Monitoring > Remote
pollers**, the poller's row or its add form; `failover_policy` and
`backup_poller_id` in the admin API, migration 0170):

| Setting | While the poller is failed |
|---|---|
| **Central polls its hosts** (`central`, the default) | the central scheduler polls its hosts, from the next scheduler pass |
| **Backup: *name*** (`poller` + `backup_poller_id`) | the backup poller polls them (they are in its work list), if it is enabled, online and not failed itself; else central |
| **None: its hosts wait** (`none`) | nobody: the behaviour before failover existed (see below) |

A poller is **failed** while it is offline, and after it checks in again
until it has checked in over one full global poll interval since its return
(`returned_at`, the first check-in after the gap): a poller that comes back
for a moment does not take its hosts back and lose them again. Failover is
an overlay worked out at every scheduler pass: the group and host
assignments are never rewritten, so the hosts go back to the poller by
themselves, and deleting the backup returns the poller to **Central**.

- **No double polling.** Every host has one effective poller at any time:
  central polls a failed-over host, and the failed poller's work list leaves
  it out until the hand-back, so the two never poll it in the same cycle.
- **Late results are accepted.** A poller that comes back with results it
  buffered while central was unreachable may still send them for its own
  hosts during failover (the staleness rules of
  [When central is unreachable](#when-central-is-unreachable) apply: a
  result older than the newest poll central stored for the host is dropped).
- **No chains.** A backup's own failover setting is never followed: if the
  backup is offline, disabled or failed too, the hosts are polled centrally.
  Two pollers may back each other up.
- The Devices tab says "Polled centrally (failover from North campus)" or
  "Polled by South campus (failover from North campus)"; `GET
  /api/monitoring/polls` rows carry `poller.failover` (`{to: central |
  poller, poller_id, poller_name}`, else `null`), the admin list carries
  `failover` for each poller, and `GET /api/hosts/{host_id}/poller` gives
  `failover_from_poller_id`.

**No data is not down.** With failover **None**, an offline poller's hosts
get no poll rows, so they are never reported down, and their availability
stays in the last state seen. The Devices tab says why their data is old
("Polled by North campus, which is offline: no new data since it last
checked in"). A host that went down during the outage is reported when the
poller is back.

A disabled poller polls nothing: its hosts are polled centrally again, as
before they were assigned (that is not a failover).

## When central is unreachable

The agent keeps polling with the last work it received and keeps the
newest `--buffer-per-host` results of each host (default 1); an older
result pushed out is dropped and counted (`dropped` in the poller's
counts). It tries central again after an exponential backoff (5 to 10
seconds after the first failure, doubling up to 5 minutes, with jitter) and
sends what it kept when central answers, oldest first. Central **backfills
the gap**: it stores every result of a host, in the order the poller read
them, each under its read time, so the poll history, availability
transitions (an outage during the gap starts and ends when the poller saw
it), interface rates (measured over the poller's own interval) and metric
samples line up with the poller's clock. To backfill a gap longer than one
poll, raise `--buffer-per-host` (up to 20 results per host).

- Only the **newest** result of a host in a request is evaluated for alerts
  (thresholds, alert rules, baselines, DHCP and QoS state): a CPU spike of
  half an hour ago is in the history and the charts, but raises nothing
  now. The host down evaluation then counts the stored polls as usual.
- A result older than 21 of the host's poll intervals (the most an agent
  buffers, plus one; at least 10 minutes) is dropped, and so is one not
  newer than the host's newest stored poll (sent again after a lost
  answer, or the host was polled centrally since during a failover): both
  count as `stale`. The same poll sent twice in one request is stored once
  (`superseded` counts the copies).
- The host down evaluation over the whole fleet runs at most once per
  global poll interval for the pollers' requests (the scheduled sweep runs
  it every interval too), not once per request.

## Assignment rules

- A group is polled by at most one poller; its hosts follow it.
- A host may choose for itself: a poller, **Central (this server)** over its
  group's poller, or **Its group's** (the default).
- A sub-group does **not** inherit its parent's poller (the same rule as
  the group poll interval): assign each group.
- A host with no assignment is polled centrally, as before.
- Deleting a poller deletes its assignments: its groups and hosts are
  polled centrally.
- `GET /api/monitoring/polls` rows carry `poller` (`{id, name, state,
  last_seen_at, failover}` of the assigned poller, or `null` when polled
  centrally).

## Permissions

| Action | Who |
|---|---|
| List, add, rename, enable / disable, rotate the token of, delete a poller | admins |
| See which poller polls a group or host, list the pollers' names | `inventory` (read), within the caller's groups |
| Change which poller polls a group or host | admins (the poller receives that group's SNMP credentials) |
| The poller API (`/api/poller/v1/*`) | a poller token only |

## Limits

- No SSH / CLI reads from a poller: the VPN session counts and route tables
  of a remotely polled host come from SNMP only (Cisco IPsec tunnels are
  read over SNMP), and route churn is not tracked for it.
- No syslog over TCP or TLS at the poller (UDP only), no streaming
  telemetry, and no inform answered by a poller.
- The `poller_offline` alert is raised only for a poller with hosts: a
  poller that runs probes or path tests and polls no host goes offline
  without an alert (its checks still fail over).
- The **Monitored by** filter and the poller list count hosts only, not
  the probes and path tests a poller runs.
- One poller per group or host; a failover goes to one backup poller or to
  central, never down a chain of backups.
- The **Monitored by** filter of the Devices tab follows the assignment
  (`remote`), not a failover in progress.
- A backfilled gap is only as long as the agent's buffer: `--buffer-per-host`
  results per host (default 1, at most 20); older results were dropped at
  the poller (`dropped` in its counts). Backfilled results raise no alert:
  only the newest result of each host is evaluated.
- A host's down alert after a poller's request can wait up to one global
  poll interval: the host down evaluation runs once per interval, not after
  every request.
- The agent is not checked against a live remote site in this repository's
  tests: they use a faked HTTP client and a faked collection.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| The agent logs `central refused the request (403): The poller API answers over HTTPS only` | central saw plain HTTP: put it behind TLS (or a proxy that sets `X-Forwarded-Proto: https` and is listed in `FORWARDED_ALLOW_IPS`) |
| `central refused the request (401)` | wrong or rotated token, or the poller is disabled or deleted: copy the current token into the token file |
| `ConnectError` / `certificate verify failed` | central is not reachable, or its certificate is not trusted: give `--ca-bundle` with the CA that signed it |
| The poller is **Online** but its hosts show no new polls | no host is assigned (the list's **Hosts** column), monitoring is off, or the hosts' address awaits an admin's confirmation |
| Results are refused (`central_rejected` in the counts) | the host was moved to another poller or to central since the agent's last work; it corrects itself at the next cycle |
| `poller_offline` alert | the agent stopped, or cannot reach central: check its logs at the site. Its hosts are polled as its **Failover** says meanwhile |
| The poller is **Online** again but its hosts are still polled centrally | the failover hand-back waits until it has checked in over one full poll interval since it returned |
