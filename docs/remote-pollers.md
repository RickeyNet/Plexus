# Remote Pollers - Usage Guide

A remote poller is a small agent that runs at a remote site (another
campus, a building across the city) and polls the inventory hosts assigned
to it from there: SNMP and ping, the same reads the central monitoring poll
makes. It sends the results to the central Plexus server over HTTPS, and
central stores and evaluates them exactly as its own polls: the same poll
rows, alerts, availability, SLA figures and Devices tab. Use one when a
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
  connects to the agent, so it needs no inbound port.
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
  down evaluation.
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
but the token file, and no published port. The token is read from a file,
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
devices on SNMP (UDP 161) and ICMP, and central on HTTPS.

### Options

| Option | Environment variable | Meaning |
|---|---|---|
| `--central-url` | `PLEXUS_CENTRAL_URL` | central's address, `https://...` |
| `--token-file` | `PLEXUS_POLLER_TOKEN_FILE` | file holding the token (else `PLEXUS_POLLER_TOKEN`) |
| `--ca-bundle` | `PLEXUS_POLLER_CA_BUNDLE` | PEM file of the CA(s) to trust for central, instead of the system CAs (only these are trusted then) |
| `--buffer-per-host` | `PLEXUS_POLLER_BUFFER_PER_HOST` | results kept per host while central is unreachable (1 to 20, default 1) |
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
  timeout, intervals); and the OID map of each device type. **Never an SSH
  or CLI credential**, and nothing about any other host.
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

## What a remote poll covers

| Part of the poll | Remote poller |
|---|---|
| Ping (ICMP) reachability, latency, loss; ping decides down | yes |
| SNMP CPU, memory, uptime, interfaces and their counters | yes |
| SNMP health reads: modules, power, fans, temperature, PoE, BGP / OSPF / EIGRP / IS-IS / IP SLA, HA and FHRP, Cisco IPsec tunnels, spanning tree, LACP | yes |
| APC UPS state | yes |
| SSH / CLI reads (VPN sessions, route tables, DHCP pools of IOS) | **no** |
| Hardware component inventory, custom OID profiles, wireless controllers, QoS statistics | **no** (they keep their state in central's database) |
| OPNsense API health | **no** (central holds the API key) |
| Flow (NetFlow / sFlow / IPFIX), syslog and SNMP traps | **no**: they still go to central |
| Synthetic probes, path tests, topology / API vendor collectors | **no**: they run on central |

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
  hosts during failover (the usual newest-only and staleness rules apply).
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
sends what it kept when central answers. Central stores only the **newest** result of each host of a
request (`superseded` counts the others), and drops a result older than two
of the host's poll intervals (at least 10 minutes; `stale`): the stored
series (interface rates, availability transitions) are timed by central's
clock when a result is stored, so an old reading cannot be put back in time.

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
- No flow, syslog or trap collection at the poller, and no synthetic probes
  or path tests from it.
- One poller per group or host; a failover goes to one backup poller or to
  central, never down a chain of backups.
- The **Monitored by** filter of the Devices tab follows the assignment
  (`remote`), not a failover in progress.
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
