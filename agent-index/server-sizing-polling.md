# Server sizing: how the poll settings were measured

Read this to check or repeat the figures behind [Poll settings by number of
devices](server-sizing.md#poll-settings-by-number-of-devices). Measured 2026-12-18, code of commit 6ccb3347, with the
mix of devices given in that guide. The answer time is how long the whole poll of one device waits for the device.

## Rounds measured

Waiting only, one server: each device waits the answer time, the load tool invents the reading, the app stores it.
Seconds per round with a pool of 30; **bold** does not end in time, *italic* is worked out from polled devices × answer time ÷ concurrency.

| Devices (polled) | Answer time | Smallest that ends in time | With room to spare | Too low |
|---|---|---|---|---|
| 1,000 (900) | 0.5 s | 16: 30 | 16: 30 | |
| 1,000 (900) | 2 s | 16: 115 | 16: 115 | |
| 1,000 (900) | 10 s | 32: 291 | 48: 191 | *16: **563*** |
| 5,000 (4,500) | 0.5 s | 16: 146 | 16: 146 | |
| 5,000 (4,500) | 2 s | 32: 285 | 48: 191 | *16: **563*** |
| 5,000 (4,500) | 10 s | 160: 293 | 192: 243 | *128: **352*** |
| 10,000 (9,000) | 0.5 s | 16: 291 | 32: 155 | |
| 10,000 (9,000) | 2 s | 64: 295 | 96: 213 | *32: **563*** |
| 10,000 (9,000) | 10 s | none | none | 256: **365** |

"Smallest" is the smallest value tried (16, 32, 48, 64, 96, 160, 192, 256); below 16 nothing was tried. A round
within 10 seconds of the interval has no room for one slow device.

With the CPU work of SNMP added (0.58 s per switch, router or firewall and 0.31 s per access point, the figures
[measured there](server-sizing.md#cpu-the-work-would-need-worked-out), status poll off):

| Process | Devices (polled) | Answer time | Concurrency | Round | Inside 5 minutes |
|---|---|---|---|---|---|
| Server, storing too | 1,000 (900) | 2 s | 16 | 360 s | **no** |
| Server, storing too | 1,000 (900) | 2 s | 64 | 347 s | **no** |
| Remote poller | 750 (674) | 0.5 s | 16 | 265 s | yes, little to spare |
| Remote poller | 750 (674) | 2 s | 16 | 280 s | yes, little to spare |
| Remote poller | 750 (674) | 10 s | 32 | 314 s | **no** |
| Remote poller | 750 (674) | 10 s | 48 | 299 s | at the limit |
| Remote poller | 500 (450) | 0.5 s | 16 | 186 s | yes |
| Remote poller | 500 (450) | 2 s | 16 | 190 s | yes |
| Remote poller | 500 (450) | 10 s | 16 | 309 s | **no** |
| Remote poller | 500 (450) | 10 s | 32 | 215 s | yes |

On a full core a higher concurrency makes the pages worse: a one-row query, timed every half second, took 1.9 seconds
(95th percentile) at 16 and 10.9 at 64.

## Real remote poller measured

Measured 2026-12-21, code of commit 7a6ef9ac: the remote poller's own cycle (`Agent.run_cycle`: work, poll, results
POST) against the server over plain HTTP, with real SNMP v2c and ping, for 500 devices of the mix (450 polled: 150
switches, 15 routers, 10 firewalls, 175 access points, 100 ping-only). Two rounds per setting, the second 300 s later on
the poller's clock. Round = work + poll + sending the results; the earlier model's round is beside it.

| Answer time | Concurrency | Rounds | CPU of the polls | Model | Inside 5 minutes |
|---|---|---|---|---|---|
| 0.5 s | 16 | 307 / 260 s | 235 / 215 s | 186 s | **no** (first round) |
| 0.5 s | 32 | 220 / 225 s | 191 / 191 s | | yes |
| 2 s | 16 | 360 / 352 s | 243 / 238 s | 190 s | **no** |
| 2 s | 32 | 272 / 253 s | 216 / 206 s | | yes, little to spare |
| 10 s | 16 | 399 / 375 s | 199 / 238 s | 309 s | **no** |
| 10 s | 32 | 288 / 242 s | 190 / 183 s | 215 s | yes, little to spare |

- So 500 devices per poller hold only with `poll_concurrency` 32, at every answer time, and with little room at 2 and
  10 seconds. 16 is not enough: every round was longer than the model's, by 13 to 89%.
- The polls took 183 to 243 s of CPU a round, about 0.4 to 0.54 s per polled device (the model: 156 s). With no answer
  delay, 500 48-port switches alone took 0.65 s of CPU each (327 s), so a poller of mostly switches holds fewer.
- Sending 450 results (3 POSTs) took 22 to 31 s of the round. In 3 of the 12 rounds a POST took more than the
  poller's 30-second request timeout (`REQUEST_TIMEOUT_SECONDS`): the server stored it, the poller counted it as
  failed and sent it again next cycle. Not looked into further.
- Each poll waited for about 8 SNMP answers in turn, so the responder answered every request after an eighth of the
  answer time. Each kind of device answered from its own responder (52, 3, 8 or 12 interfaces); every ping went to
  this machine.
- Server, PostgreSQL 16 (in a container), responders and poller ran on the machine of
  [the sizing guide](server-sizing.md#method-memory-and-cpu), one setting at a time, while other work kept about 7 of
  its 32 threads busy; the CPU per round varied by about 30% between runs for that reason.

## Database pool measured

| Work | Pool | Round | Most connections in use | Samples with the pool full |
|---|---|---|---|---|
| 10,000 devices, 0.5 s, concurrency 32 | 5 / 10 / 30 / 80 | 148 / 180 / 155 / 174 s | 5 / 9 / 9 / 9 | 67 / 0 / 0 / 0% |
| 5,000 devices, 10 s, concurrency 192 | 5 / 10 / 30 | 244 / 245 / 243 s | 5 / 9 / 9 | 35 / 0 / 0% |
| 10,000 devices, 2 s, concurrency 96 | 10 / 30 / 80 | 196 / 213 / 201 s | 9 / 9 / 9 | 0 / 0 / 0% |
| Storing 10,000 devices from 20 pollers at once | 10 / 30 | 98 / 90 s | 10 / 20 | 47 / 0% |

- The server stores with at most 8 workers (`RESULT_WORKERS_MAX`), one connection each, whatever the concurrency; the
  ninth is the timed query. A simulated read holds none. The spread between pools is run to run noise.
- A real read holds connections too, so these runs undercount: see [Real SNMP reads](#real-snmp-reads-and-the-pool).
- Each poller that sends results uses one connection. 30 therefore leaves about 10 for pages with 20 pollers; with
  more pollers, add one per poller. The app allows at most 80.
- The server keeps up with storing: 31 s for 1,000 devices from 2 pollers, 49 s for 5,000 from 10, 90 s for 10,000 from 20
  (0.82 of its core meanwhile, all pollers sending at the same moment).

## Real SNMP reads and the pool

Measured 2026-12-20, code of commit c81ed506: the app's own sweep with the real SNMP read (`_poll_host_monitoring`,
SNMP v2c, ping and SSH off) of 400 switches with 52 interfaces each, against a local responder that answered every
request after 0.2 seconds. One run each.

| Concurrency | Pool | Round | Polled / failed | Most connections in use | Most held by reads | Samples with the pool full |
|---|---|---|---|---|---|---|
| 16 | 30 | 305 s | 400 / 0 | 17 | 12 | 0% |
| 64 | 30 | 273 s | 400 / 0 | 30 | 25 | 0.9% |
| 64 | 10 | 320 s | 400 / 0 | 10 | 8 | 3.9% |
| 128 | 30 | 294 s | 104 / 296 | 27 | 19 | 0% |
| 128 | 10 | 288 s | 120 / 280 | 10 | 10 | 7.3% |

- Each read takes a connection for a moment three times: the host's last config backup (`ipsec_health.configured_peers`),
  its stored hardware state (`hardware_components.collect_in_poll`) and its wireless controller
  (`wireless_health.collect_in_poll`). With many reads in flight these overlap, so the connections held by reads grow
  with the concurrency, on top of the 8 storing workers.
- So keep `APP_DB_POOL_MAX` above `poll_concurrency`, as the [user guide](../docs/monitoring.md#rules-worth-knowing)
  says. A pool below it made no poll fail here, but the round was slower.
- At 128 every failure was "poll exceeded 90s": the one core was full with the SNMP work, not short of connections.
- Connections were counted every 10 ms by wrapping the pool's acquire and release; the event loop was busy, so the
  samples came every 0.1 to 0.3 seconds and short peaks can be missed.

## Method and limits (poll settings)

1. An export of the commit with the load tool (load_scratch.py, commit 5edcca9a, not in main at this date) filled a
   database per size; every run had its own copy. The tool has no answer time of its own, so a driver
   script put the wait in front of its invented reading and ran the app's own sweep (`_run_monitoring_poll_once`).
2. Remote pollers: the same read, through the agent's polling code (`_poll_target` under one semaphore), without HTTPS.
   Their results were stored through the server's own `_store_results`, 200 a request, not over HTTP.
3. SNMP work was a busy loop of that much CPU time in ten parts between the waits, so it is a model, not real SNMP. The
   [real stack](server-sizing.md#does-a-poll-round-end-inside-5-minutes) took longer (447 s for 1,000 devices, 360 here),
   and so did a [real remote poller](#real-remote-poller-measured): use those figures, not the model's, for pollers.
4. Each setting ran once, up to 10 runs side by side, on the machine of that guide (Windows, PostgreSQL 16.11, no containers).

Not covered: users, topology, syslog and flows beside the polling; pollers on real hardware or over HTTPS; many silent
devices; SSH reads. The thread pool for SSH reads is sized from `poll_concurrency` at start, so restart after a change.
