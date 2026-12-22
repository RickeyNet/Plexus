# Server sizing: memory, CPU and disk

Read this to size a Plexus server, or to see which tables a change in polling or retention moves.
[Memory and CPU](#memory-and-cpu-by-number-of-devices) were measured on the compose stack, disk per device on a
simulated clock. Concurrency, database pool and remote pollers per size:
[Poll settings](#poll-settings-by-number-of-devices). Disk figures: measured 2026-12-18 on PostgreSQL 16.11 with the
code of commit 6ccb3347, all settings at their defaults (5-minute poll). MiB and KiB are binary units.

## Memory and CPU by number of devices

Measured 2026-12-18 with the real compose stack, code of commit 6ccb3347, default settings. In short:

- **Memory is not the limit.** The app never held more than 727 MiB and Postgres 679 MiB, at any size. The compose
  limits (3 GiB and 2 GiB) were never needed in full. From 500 devices up, though, the app fell behind, so
  that is not proof for an app that keeps up.
- **One CPU core is the limit.** The app is one process and does its SNMP work on one core. More cores or memory
  on the server do not make polling faster.
- **With default settings a poll round ends inside 5 minutes at 100 devices and not at 500 or more.** By
  calculation the edge is between 300 and 400 devices of this mix, on this CPU.
- The status poll (every 60 seconds, on by default) takes more than half of that core. With it off
  (`status_poll_interval_seconds` 0), 500 devices fit and 1,000 do not.

The mix of every size: 30% 48-port switches, 3% routers, 2% firewalls, 35% access points polled by Plexus, 20%
ping-only devices, 10% devices read from a vendor API (not polled). Fewer switches move the limit up.

### Does a poll round end inside 5 minutes?

| Devices (polled) | Status poll | Round, polling only | Inside 5 minutes | Measured or worked out |
|---|---|---|---|---|
| 100 (90) | on, default | 47 and 50 s; 73 s at most with users and topology | yes | measured, 4 rounds |
| 500 (450) | on, default | 580 s, the only round to end in 30 minutes | **no** | measured |
| 500 (450) | off | 201 and 266 s; 275 s at most with users and topology | yes, little to spare | measured, 4 rounds |
| 1,000 (900) | on, default | about 40 minutes | **no** | "no" measured (not ended after 30 minutes), time worked out |
| 1,000 (900) | off | 447 s; 562 and 567 s with users and topology | **no** | measured, 3 rounds |
| 2,500 (2,250) | on, default | about 2 hours | **no** | "no" measured, time worked out |
| 5,000 (4,500) | on, default | about 4 hours | **no** | "no" measured, time worked out |
| 10,000 (9,000) | on, default | about 10 hours | **no** | "no" measured, time worked out |

Worked out times: polled devices divided by the polls stored in the first 10 minutes of the round (106, 95, 85 and
78 per 5 minutes). They are rough.

### Memory and CPU measured

Memory in MiB: steady (median) / peak of the samples, taken every 2 seconds, without the file cache the kernel can
drop. CPU in cores: mean / highest 10 seconds. Each column adds to the one before: five users last 5 minutes,
then a topology collection (**Discover** on every group) runs beside them, for 5 to 15 minutes.

| Devices | App: polling | + five users | + topology | Postgres: polling | + five users | + topology |
|---|---|---|---|---|---|---|
| 100 | 298 / 309 | 317 / 325 | 375 / 390 | 204 / 208 | 308 / 370 | 399 / 417 |
| 500 | 314 / 331 | 344 / 365 | 488 / 499 | 237 / 245 | 257 / 283 | 367 / 455 |
| 1,000 | 320 / 331 | 355 / 367 | 488 / 502 | 259 / 275 | 270 / 285 | 327 / 409 |
| 2,500 | 334 / 345 | 357 / 383 | 522 / 536 | 289 / 303 | 299 / 329 | 388 / 423 |
| 5,000 | 338 / 392 | 422 / 438 | 560 / 591 | 332 / 358 | 381 / 396 | 438 / 513 |
| 10,000 | 376 / 387 | 399 / 422 | 597 / 727 | 444 / 464 | 460 / 473 | 552 / 679 |
| 500, status poll off | 290 / 303 | 321 / 344 | 423 / 450 | 229 / 248 | 336 / 401 | 423 / 457 |
| 1,000, status poll off | 295 / 316 | 334 / 348 | 494 / 506 | 242 / 281 | 325 / 348 | 465 / 550 |

| Devices | App CPU: polling | + five users | + topology | Postgres CPU: polling | + five users | + topology |
|---|---|---|---|---|---|---|
| 100 | 0.30 / 1.01 | 0.43 / 1.02 | 0.97 / 1.02 | 0.02 / 0.19 | 0.05 / 0.36 | 0.05 / 0.27 |
| 500 | 1.00 / 1.01 | 1.01 / 1.10 | 1.01 / 1.02 | 0.02 / 0.14 | 0.03 / 0.33 | 0.05 / 0.47 |
| 1,000 | 1.00 / 1.02 | 1.01 / 1.08 | 1.01 / 1.03 | 0.02 / 0.16 | 0.02 / 0.05 | 0.03 / 0.15 |
| 2,500 | 1.00 / 1.01 | 1.01 / 1.08 | 1.01 / 1.03 | 0.03 / 0.33 | 0.03 / 0.07 | 0.04 / 0.17 |
| 5,000 | 1.00 / 1.02 | 1.01 / 1.08 | 1.01 / 1.03 | 0.03 / 0.06 | 0.05 / 0.12 | 0.06 / 0.67 |
| 10,000 | 1.00 / 1.02 | 1.01 / 1.07 | 1.01 / 1.04 | 0.02 / 0.05 | 0.02 / 0.09 | 0.06 / 1.08 |
| 500, status poll off | 0.74 / 1.02 | 0.85 / 1.02 | 0.99 / 1.02 | 0.05 / 0.83 | 0.08 / 0.89 | 0.07 / 1.16 |
| 1,000, status poll off | 0.91 / 1.02 | 0.96 / 1.08 | 1.00 / 1.02 | 0.04 / 0.43 | 0.05 / 0.49 | 0.08 / 1.78 |

**From 500 devices up (default settings) these are the figures of an app that cannot keep up**, not of one that does
the work of that many devices: on average it stored only 70 to 150 polls in 5 minutes. Do not read the 10,000 row as
"10,000 devices run in 1 core".

A topology collection takes 32 to 63 seconds at 100 devices. With the status poll off it took 320 seconds at 500,
and had not ended after 15 minutes at 1,000. With it on it had not ended after 15 minutes at any size from 500 up.
While the core is full the pages suffer too: of the pages opened during the topology collection, those still blank
after 10 seconds were 3% at 100 devices, 11% at 500, 16% at 1,000, and about 60 to 70% from 2,500 up.

### CPU the work would need (worked out)

Seconds of app CPU per device, measured with the app's own code on a warm process: a status poll 0.13 (switch) or
0.11 (access point), of which 0.09 is building the SNMP engine; a full poll 0.58 or 0.31. For this mix that is 0.24
cores per 100 devices (0.14 for the status poll, 0.10 for full polls); the 100-device run used 0.30 with the app's
other loops, and the 500-device run without the status poll 0.15 per 100. Polling only, before users and topology:

| Devices | App cores, default | App cores, status poll off | Plexus processes needed, default |
|---|---|---|---|
| 100 | 0.30 (measured) | 0.15 | 1 |
| 500 | 1.5 | 0.74 (measured) | 2 |
| 1,000 | 3 | 1.5 | 4 |
| 2,500 | 7.5 | 4 | 10 |
| 5,000 | 15 | 7.5 | 20 |
| 10,000 | 30 | 15 | 40 |

The last column fills each process to 0.75 core, so that users still get pages. Extra processes are
[remote pollers](../docs/remote-pollers.md): they poll their hosts in place of the server. No run on the real compose
stack used one, so the memory and CPU of real pollers are **not measured**. Two modelled runs (the app's own sweep and
storing code, with waits and a CPU busy loop in place of SNMP; no containers) did cover the central server: it stored
the results of 1,000 devices from 2 pollers in 31 s, 5,000 from 10 in 49 s and 10,000 from 20 in 90 s, using 0.82 of
its core ([Poll settings](server-sizing-polling.md#database-pool-measured)). Storing alone therefore fits in 5
minutes; the server's memory while storing was not recorded.

### What to plan

- Up to about 300 devices: 2 cores, 8 GiB of memory, the compose limits as they are (worked out).
- 300 to 500 devices: the same server with the status poll off or at a longer interval (a down device is then seen
  later), or with fewer devices polled over SNMP.
- More: a bigger server does not help. Split the polling over remote pollers, at most 500 devices each with
  `poll_concurrency` 32 ([Poll settings](#poll-settings-by-number-of-devices)); fewer where most devices are switches.
- Postgres: the 2 GiB limit was enough at every size. On a server with months of history plan for all of its
  512 MiB shared buffers plus about 310 MiB of process memory (the most measured), about 0.8 GiB (worked out).

### Method (memory and CPU)

1. One compose project per size, with its own network and volumes, and an image built from an export of the commit.
   The memory limits were raised to 24 GiB (app) and 16 GiB (Postgres); no container was killed or restarted.
2. The load tool (`tools/load_scratch.py`) filled the empty database with the devices and one first poll. Its invented
   readings skip the network, and SNMP turned out to be nearly all of the cost, so the app then polled for real: a
   simulator container answered ping and SNMP v2c for every address, with the load tool's interfaces and counters
   and CDP neighbors in a tree. SNMP was on for the groups whose devices speak it.
3. After a start the first round begins at 5 minutes. Polling alone was recorded for 10 minutes, then with five
   users for 5, then with users and topology together.
4. Users: five signed-in sessions in headless Edge, each opening Dashboard, Monitoring, Inventory, Topology, Alerts
   or a device page every 10 seconds, through nginx. nginx served plain HTTP; TLS is work of nginx, not of the app.
   The API rate limit was raised fivefold, because all five came from one address.
5. Memory and CPU come from each container's cgroup: `memory.current` less `inactive_file`, and `usage_usec`.
   Round times come from `poll_sweeps`.

Machine: AMD Ryzen 9 3950X, Docker Desktop on Windows with 32 threads and 31 GiB. Up to six stacks
ran side by side; with other work the machine was 43 to 64% busy on average (95% at most), so rounds should be
somewhat faster on an idle server. Each size ran once.

### Not covered (memory and CPU)

- Devices that do not answer (each waits out timeouts), SNMPv3, SSH reads (VPN, routes, config backups), MAC and
  ARP tables, hardware and wireless readings, syslog, traps and flows. All add to the app's one core.
- Months of history: each database was under 400 MB, so queries over long ranges cost more than shown.
- Vendor API and cloud collections run by the app: their devices were stored by the load tool before the start.
- A higher `poll_concurrency` (16 by default): see [Poll settings](#poll-settings-by-number-of-devices).

## Poll settings by number of devices

Which `poll_concurrency` (devices polled at once, 16 by default) and `APP_DB_POOL_MAX` (database connections, 30 by
default) end a round inside the 300-second interval. Measured 2026-12-18, code of commit 6ccb3347, the mix of devices
above. The answer time is how long the whole poll of one device waits for the device, not one SNMP request. In short:

- **From 1,000 devices up, use remote pollers, at most 500 devices each, at every answer time, with concurrency 32.**
  A [real poller](server-sizing-polling.md#real-remote-poller-measured) held 500 only so, with little room at 2 and
  10 seconds. The CPU work of
  SNMP fills the one core of a process, and no concurrency or pool size changes that.
- **Concurrency**: 32 for 500 devices per poller. With 16 the real poller's round did not end in time at 2 and
  10 seconds, nor in its first round at 0.5 seconds.
- **Database pool**: 40, above the concurrency of 32. Raising it made no round faster with simulated reads, but real
  SNMP reads on the server hold connections too, so keep it above the concurrency
  ([measured](server-sizing-polling.md#real-snmp-reads-and-the-pool)).

### Settings to use

Here the remote pollers poll every device and the server only stores the results. Pollers run no status poll, so it
can stay on: the server runs it only for devices it polls itself.

| Devices (polled) | Answer time | Enough for the waiting alone, one server | Remote pollers needed | `poll_concurrency` with them | `APP_DB_POOL_MAX` |
|---|---|---|---|---|---|
| 1,000 (900) | 0.5 s | 16 (30 s) | yes, 2 | 32 | 40 |
| 1,000 (900) | 2 s | 16 (115 s) | yes, 2 | 32 | 40 |
| 1,000 (900) | 10 s | 48 (191 s) | yes, 2 | 32 | 40 |
| 5,000 (4,500) | 0.5 s | 16 (146 s) | yes, 10 | 32 | 40 |
| 5,000 (4,500) | 2 s | 48 (191 s) | yes, 10 | 32 | 40 |
| 5,000 (4,500) | 10 s | 192 (243 s) | yes, 10 | 32 | 40 |
| 10,000 (9,000) | 0.5 s | 32 (155 s) | yes, 20 | 32 | 40 |
| 10,000 (9,000) | 2 s | 96 (213 s) | yes, 20 | 32 | 40 |
| 10,000 (9,000) | 10 s | none: 365 s at 256, the highest value | yes, 20 | 32 | 40 |

**The third column is not a setting to copy**: it leaves out the CPU work of SNMP. It shows where waiting alone
already rules out one server (10,000 devices at 10 seconds), and would matter if that CPU work became much smaller.
The setting is one value for the server and all its pollers. Each poller needs a CPU core of its own.

For another size or answer time: waiting seconds = polled devices × answer time ÷ concurrency. Keep it under about
half the interval per process, with at most 500 devices each. A device whose poll runs into the 90-second
`per_host_timeout_seconds` counts as 90 seconds.

Measured rounds, pool runs and method: [server-sizing-polling.md](server-sizing-polling.md).

## Disk per device and per message

**Kept** is the size once every table has filled to its default retention (the SLA and daily tables take 400 days).
Tables and indexes, two runs:

| Device | Devices in run | Run 1, KiB/day (table / index) | Run 2, KiB/day (table / index) | Difference | Run 1 kept, MiB | Run 2 kept, MiB | Difference |
|---|---|---|---|---|---|---|---|
| 48-port switch (52 interfaces, 38 in use) | 8 | 23,926 / 10,860 | 23,887 / 10,812 | 0.3% | 372.5 | 370.4 | 0.6% |
| Router (8 interfaces, 200 routes) | 20 | 4,082 / 2,653 | 4,074 / 2,650 | 0.2% | 78.8 | 78.7 | 0.2% |
| Firewall (12 interfaces, 10 VPN tunnels) | 15 | 5,476 / 3,334 | 5,475 / 3,348 | 0.1% | 100.7 | 100.9 | 0.3% |
| Access point polled by Plexus (3 interfaces) | 40 | 1,762 / 1,862 | 1,755 / 1,861 | 0.2% | 46.2 | 46.1 | 0.3% |
| Ping-only device | 100 | 262 / 473 | 264 / 472 | 0.2% | 18.1 | 18.2 | 0.3% |
| Device read from a vendor API (Meraki) | 200 | 0.8 / 1.1 | 0.8 / 1.1 | 0.0% | 0.05 | 0.05 | 0.0% |
| Cloud resource (AWS) | 200 | 0.0 / 0.1 | 0.0 / 0.1 | 0.0% | 0.01 | 0.01 | 0.0% |

| Feed | Run 1, MiB per million (table / index) | Run 2, MiB per million (table / index) | Difference | Kept by default | Kept at a steady 1 per second |
|---|---|---|---|---|---|
| Syslog messages, `trap_syslog_events` | 385.9 / 40.7 | 386.0 / 41.5 | 0.2% | 30 days | 1,107 MiB (2.59 million) |
| Flow records, `flow_records` | 249.6 / 64.8 | 249.6 / 65.9 | 0.3% | 48 hours | 54 MiB (172,800) |

Hourly flow summaries (`flow_hourly`) do not grow with the record count but with the exporters: 28.6 KiB and 160
rows per exporter and hour in both runs, so 60 MiB per exporter over the default 90 days. Each view keeps at most
its 50 biggest groups.

## Estimate the disk

Add up:

- devices of each type × kept MiB in the first table;
- syslog messages per second × 1,107 MiB;
- flow records per second × 54 MiB, and 60 MiB per flow exporter;
- 30 MiB for an empty database, and 1.4 MiB for the poll sweep log (`poll_sweeps`, one per server);
- current-state rows that do not grow with time: up to 1 MiB per switch, 0.25 MiB for other devices.

Example: 100 switches, 10 routers, 4 firewalls, 200 polled access points, 50 messages and 100 flow records a second
from 14 exporters come to 36.3 + 0.8 + 0.4 + 9.0 GiB of polls, 54.1 GiB of syslog and 6.1 GiB of flows: about
107 GiB.

These are the live rows. Leave room on top, which was **not** measured, for deleted rows waiting for vacuum, the
write-ahead log (`POSTGRES_MAX_WAL_SIZE`, 2 GB by default), database backups, the image and logs.

What moves the total:

- The number of interfaces decides it. A switch costs about 7 MiB per interface; interfaces left out of the poll cost nothing.
- For a switch the biggest shares are the per-poll interface samples (`interface_ts`, 35 days) and the hourly
  metric rollups (`metric_rollups`, 30 days), about 27% each.
- `metric_samples` grows fastest (26 MiB a day per switch) but is kept 48 hours only.
- Syslog outweighs devices quickly: one message a second costs as much as three switches.

## Method (disk)

The load tool (`tools/load_scratch.py`) supplied the invented devices, the
poll readings, the Meraki and AWS collections, and the syslog and NetFlow v5 datagrams. All are stored by the app's
own code. It polls in real time, so the disk figures come from its simulated-clock mode, `--simulate SECONDS`,
which steps a clock without waiting. To repeat the tables (4 days and 1 hour, 5-minute polls) on an empty scratch
database, one device type at a time, e.g. 1,000 switches:

```
PLEXUS_LOAD_PG_URL=postgresql://plexus@127.0.0.1:5432/plexus_scratch python tools/load_scratch.py \
  --switches 1000 --simulate 349200 --duration 0
```

The JSON report's `growth` has the KiB of every table (table with TOAST, indexes) at the start, at the end of each
simulated day and at the end, and `kib_growth_per_day` (last reading minus first, over the simulated days). The steps:

1. An export of the commit, not the shared working tree, ran against a new, empty scratch database per device type
   and run, on a server of its own.
2. The clock of Python and the database's `now()` were both moved 5 minutes per step. Each step ran the scheduled
   poll sweep and the rollup pass; every hour also the SLA pass and, for API and cloud, a collection; every 6 hours
   the baselines. Retention was off, so nothing was deleted while growth was measured.
3. 1,164 sweeps (`--simulate 349200`) cover 4 days and 1 hour. Every device was polled in every sweep, in both runs.
4. At the start and after each simulated day: `VACUUM (ANALYZE)`, then `pg_table_size` (with TOAST) and `pg_indexes_size` of every
   table, partitions added to their parent. Growth is the last reading minus the first, over 4 days and the device count.
5. Kept = growth per day × the default retention of the table. Two tables hold an hourly and a daily level with
   their own retention; their size is split by row count.
6. Syslog and flows: one million sent by 20 devices, in four parts an hour apart, sizes divided by the rows stored.
   Syslog lost 32,455 and 14,117 messages to a full receive buffer, at 1,500 a second on a busy machine.
   The size is divided by the rows stored, so the losses do not move it: run 1 (3.2% lost) and run 2 (1.4% lost)
   differ by 0.2%. A lower send rate would not change the figure; only the message length does.

The simulated period ends when the run does (rows are stamped back from then), so a repeat has other dates.
Run 1 simulated 2026-12-10 to 2026-12-14, run 2 2026-12-03 to 2026-12-07, each from empty databases. Outages,
port flaps and counters depend on the date, so they differ between the runs.

### Not covered (disk)

- Kept sizes are calculated from 4 days of growth, not from a database run for 400 days.
- Readings the load tool does not make: hardware, QoS, wireless controller, DHCP pool and custom OID
  metrics, MAC and ARP history, SNMP traps. A real device that reports them uses more.
- API devices: no uplink latency or loss samples, and no state changes, so a real source uses more. Their 10 stored
  snapshots per organization are replaced, not added to. Cloud traffic metrics and flow logs are off by default.
- The invented syslog messages average 136 characters (94 to 159), and each is stored twice, parsed and raw. Longer
  messages use more, roughly in proportion to the text; the guide has no sample of real messages, so a rerun with
  realistic lengths needs a few (with names and addresses invented) from the sites it is meant for.
- Config backups, job logs, reports, software images and the change log depend on use, not on device type.

## Raw numbers

Growth per table for each device type: [server-sizing-raw.md](server-sizing-raw.md).
