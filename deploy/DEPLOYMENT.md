# Plexus Deployment Guide (Docker)

Complete instructions for deploying Plexus on a VM with Docker, PostgreSQL, and HTTPS.

## Requirements

- VM with Ubuntu 26.04 LTS (or RHEL/Rocky 9)
- 2 CPU, 8 GiB RAM and 40 GiB disk for up to 100 polled devices. Larger networks need more CPU, memory and disk; see
  [Sizing the server](#sizing-the-server) *(the 2 CPU, 8 GiB and 40 GiB figures are worked out, not measured)*
- Static IP on your management network
- DNS record (optional but recommended): e.g. `plexus.corp.local`

## Sizing the server

Figures without a mark were measured on 2026-12-18 with the compose stack and the code of commit 6ccb3347. The full
runs are in [agent-index/server-sizing.md](../agent-index/server-sizing.md). Two marks are used for everything else:

- *(worked out)*: calculated from the measured figures, with the rule given where it is used. Not measured.
- *(assumed)*: an input chosen for an example. Not measured.

"Devices" means devices Plexus polls itself (SNMP or ping). Devices read from a vendor API or a cloud account add
almost no CPU or disk, and are counted in the examples only where stated.

What decides the size:

- **CPU is the limit, memory is not.** The app is one process and does its SNMP work on one core. It never held more
  than 727 MiB and Postgres 679 MiB at any size measured. A bigger server does not poll faster: past about 500
  devices, split the polling over remote pollers (see [Remote pollers](#remote-pollers)).
- **Disk grows with interfaces, syslog and flows**, and with the retention days of each table. See
  [Disk](#disk-by-device-type-syslog-and-flows).

### Sizes by company

Devices are the ones Plexus polls. Each size lists the central server and, where it needs them, remote pollers.

| Company size | Devices polled | Servers | Central CPU | Central memory | Disk (live data plus room) | Container limits | Poll settings |
|---|---|---|---|---|---|---|---|
| Small office | up to 100 | 1 | 2 cores *(worked out)* | 8 GiB *(worked out)* | 40 GiB *(worked out)* | Defaults: `plexus-app` 3g, `plexus-postgres` 2g, `plexus-nginx` 256m | Defaults |
| Growing office | 100 to 300 | 1 | 2 cores *(worked out)* | 8 GiB *(worked out)* | 100 GiB *(worked out)* | Defaults | Defaults. A 100-device round took 47 to 73 s; at 300 the round is worked out to stay inside 5 minutes |
| Medium | 300 to 500 | 1 | 2 cores *(worked out)* | 8 GiB *(worked out)* | 120 GiB *(worked out)* | Defaults | Status poll off (`status_poll_interval_seconds` 0), worked out for 300 and measured at 500: a round took 201 to 266 s. With the status poll on, a 500-device round took 580 s |
| Large | 500 to 1,500 | 1 + 1 to 3 remote pollers *(worked out)* | 4 cores *(worked out)* | 8 GiB *(worked out)* | 300 GiB at 1,500 devices, without syslog *(worked out)* | Defaults for the central server; pollers *(assumed)* | Pollers poll every device and the central server only stores. 1,000 devices did not finish a round inside 5 minutes on one server, with or without the status poll |
| Very large | 1,500 to 2,500 | 1 + 5 remote pollers at 2,500 *(worked out)* | 4 cores *(worked out)* | 8 GiB; 16 GiB with months of history *(worked out)* | 500 GiB at 2,500 devices, without syslog *(worked out)* | Defaults for the central server; pollers *(assumed)* | Pollers take at most 500 devices each. `poll_concurrency` 16 for answer times up to 2 s, 32 at 10 s |
| Enterprise | 2,500 to 5,000 | 1 + 10 remote pollers at 5,000 *(worked out)* | 4 cores *(worked out)* | 8 GiB; 16 GiB with months of history *(worked out)* | 1 TiB at 5,000 devices, without syslog *(worked out)* | Defaults for the central server; pollers *(assumed)* | As above. `APP_DB_POOL_MAX` stays at 30 |
| Large enterprise | 5,000 to 10,000 | 1 + 20 remote pollers at 10,000 *(worked out)* | 4 cores *(worked out)* | 8 GiB; 16 GiB with months of history *(worked out)* | 2 TiB at 10,000 devices, without syslog *(worked out)* | Defaults for the central server; pollers *(assumed)* | As above |

How the rows were worked out:

- **CPU**: 0.30 core per 100 devices with the status poll on, 0.15 with it off (measured at 100 and 500 devices).
  Processes are that CPU divided by 0.75 core each, rounded up, so users still get pages *(worked out)*. Each process
  is one core. A single server runs up to about 300 devices. Remote pollers run no status poll, so their count uses
  0.15 core per 100 devices: 0.75 core for 500 devices, which is the 500-device cap. The pollers in the table are
  therefore the devices divided by 500, rounded up *(worked out)*.
- **Memory**: the measured peaks are far below 8 GiB at every size. The 16 GiB row is for a long history, which was
  not measured (databases were under 400 MB).
- **Disk**: the live data at default retention (see [Disk](#disk-by-device-type-syslog-and-flows)) times 1.5, rounded
  up to a whole size. Sizes are in GiB and TiB (binary), the same unit as the live data, never GB or TB, which are about 7% smaller. The room in the 1.5 (vacuum, write-ahead log, backups, images, logs) was not measured.
- **Container limits**: the defaults are kept at every size, because no measured run reached them. Raise them with
  `.env` ([Container memory limits](#container-memory-limits)) if a long history needs it.

From 500 devices up the central server also has to store the results of the pollers and serve the pages, so it gets
4 cores where the small sizes get 2. In the 10,000-device run with a topology collection, Postgres peaked at 1.08
cores and the app at 1.04 cores in their highest 10 seconds (measured). The 4-core figure itself is *(worked out)*.

### Remote pollers

A remote poller is a second Plexus process that polls the devices in place of the central server. The central server
stores the results. Pollers run no status poll; the central server runs it only for the devices it polls itself.

- Each poller needs a CPU core of its own, and takes at most 500 devices.
- Pollers are not measured for memory or for the central server's load when it only stores results. Plan a poller
  like the app container (3g) and check with `docker stats`. This is *(assumed)*.
- The measured settings that keep a round inside 5 minutes are in
  [agent-index/server-sizing.md](../agent-index/server-sizing.md#poll-settings-by-number-of-devices). For 1,000 devices
  with answer times up to 2 s, that guide gives 2 pollers at the 500-device cap, and so does the count above (0.15 core per 100 devices fits the cap).

#### Optional job channel

Jobs are off by default. This requires direct HTTPS to **one active Plexus
process**. The normal proxy does not convey a job identity. To accept
client certificates on the existing server, start that server with the
`PairedHTTPS` HTTP protocol, a server certificate and a dedicated job
client CA. For example, from the installed project, using the existing
server environment and substituting your certificate paths:

```python
import ssl
import uvicorn
from netcontrol.job_channel import PairedHTTPS

uvicorn.run("netcontrol.app:app", host="0.0.0.0", port=8443,
            http=PairedHTTPS, proxy_headers=False,
            ssl_certfile="/run/tls/server.pem", ssl_keyfile="/run/tls/server.key",
            ssl_ca_certs="/run/tls/job-client-ca.pem", ssl_cert_reqs=ssl.CERT_OPTIONAL)
```

The certificate is optional for ordinary requests and mandatory for the
job channel. Do not start a second app against the same database for this:
starting the active server fences earlier workers. Restrict access to this
listener. Disable request and response body capture, debugging, hibernation,
swap and core dumps. Use a dedicated unprivileged account, a read-only
installation and a token file. Workers require Linux x86-64 or arm64 with
Landlock ABI 4 or newer, `/proc`, and the installed Python SSH dependencies.
The worker uses the configured address and port, then denies new TCP
connections and filesystem writes. Apply the same profile on central if a
confirmed plan contains central devices. Root workers are refused. Install
the same task, IOS drivers and SSH dependency versions on both ends.
Before advertising capacity the poller starts a disposable worker to check
the installed revisions and apply the restrictions. The job connection pins
the approved server addresses for the life of the poller; restart and pair
again after a server address change.

1. Start the normal poller with its HTTPS central URL and add
   `--job-certificate /run/tls/site-client.pem`. Omit this option for
   monitoring only. HTTP lab mode never enables jobs.
2. The console prints a public fingerprint and a certificate signing
   request. Check the site and fingerprint out of band. Have the dedicated
   CA sign the request for TLS client authentication for **at most 24 hours**.
   Put the signed PEM certificate (and intermediates) at that path. The
   private key stays in memory. Restarting the process requires a new
   certificate and pairing; repeat before expiry.
3. In **Settings > Monitoring > Remote pollers**, open **Jobs: Off**,
   verify each device's SSH fingerprint and port, then allow the verified
   job key. See [Running a job at a site](../docs/remote-pollers.md#running-a-job-at-a-site).
   To verify a central device in a mixed plan, a signed-in admin sends
   `PUT /api/admin/hosts/{host_id}/job-key` with its `address`, `port` and
   OpenSSH `fingerprint`. An empty fingerprint revokes trust.
4. Wait for **Jobs: Ready**. If unavailable, check the direct TLS listener,
   certificate lifetime, token, worker profile and matching Plexus versions.
   The job heartbeat is separate from monitoring. Start with one dry run.
   Before downgrade turn off access, cancel pending jobs and let all
   running attempts settle. An older queue does not understand remote plans.

For [Ansible at a site](../docs/remote-pollers.md#ansible-at-a-site), install
the current [runner service and image](#isolated-ansible-runs) on each
destination, including central for a mixed plan. Give the poller account
access to the runner's Unix socket, never to Docker. Set
`APP_ANSIBLE_BROKER_SOCKET` in the poller process to the socket path it can
see (default `/app/state/runner/broker.sock`). Assigned runs always require
isolation, even with `APP_ANSIBLE_ISOLATION=auto`. Assigned containers run
without an external network. For SSH, the poller opens connections to the
confirmed address and port for the key check and the session. The service
checks the session's peer and forwards only that connection through a
temporary Unix socket. The service needs write access to `/run` and Docker
on the same host. If the socket cannot be provided, the run is refused.

**Jobs: Ready** confirms the channel, not an individual image. Install
Built-in from the same release. For different pins, register the site's
immutable image under `run_image.<digest>` or use a
[signed import](#offline-ansible-environments) on a full installation.
`check_image` alone does not permit runs. All destinations must pass an
offline check before any device login is released. Each site repeats the
check before claiming a device and verifies the image ID at launch.
If the job reports a missing or incompatible environment,
install or correct it at that site and review a new launch.

`APP_PLAYBOOK_HOST_CONCURRENCY` limits the combined number of offered
and running devices in one job across all sites and central (default 5).
For incident response, the central database operator can inspect
`job_release_audit` by `job_id` or `poller_id`. Each row records the
release time, device, poller generation, launcher, approver, credential ID
and secret IDs. Restrict access to this history. It survives job deletion
and is never sent to the poller or to event subscribers.

### Device types: what each one adds

| Device type | Disk kept per device, MiB (measured) | Poll CPU per device, status poll / full poll, s (measured) |
|---|---|---|
| 48-port switch (52 interfaces, 38 in use) | 372.5 | 0.13 / 0.58 |
| Router (8 interfaces, 200 routes) | 78.8 | not measured alone; inside the 0.30 core per 100 devices |
| Firewall (12 interfaces, 10 VPN tunnels) | 100.7 | not measured alone; inside the 0.30 core per 100 devices |
| Access point polled by Plexus (3 interfaces) | 46.2 | 0.11 / 0.31 |
| Ping-only device | 18.1 | not measured (ping only) |
| Device read from a vendor API (Meraki) | 0.05 | not polled over SNMP; API collection not measured |
| Cloud resource (AWS) | 0.01 | not measured |

Memory per device, from the 100 and 10,000 device runs *(worked out)*: the app grows by about 0.008 MiB per device
and Postgres by about 0.024 MiB per device. A switch's disk is about 7 MiB per interface *(worked out)*.

### Cost of syslog, flows and longer retention

Kept figures are for the default retention of each table. They are *(worked out)* from the measured size per
million rows, at the rate given.

| Feed or setting | Disk added | Basis |
|---|---|---|
| Syslog at 1 message per second, 30 days (default) | 1,107 MiB (1.1 GiB) | worked out |
| Syslog, each extra day at 1 message per second | 37 MiB | worked out |
| Syslog at 1 message per second, 90 days | 3.2 GiB | worked out |
| Flow records at 1 record per second, 48 hours (default) | 54 MiB | worked out |
| Flow records, each extra day at 1 record per second | 27 MiB | worked out |
| Hourly flow summaries, 90 days (default), per flow exporter | 60 MiB | worked out |
| CPU of receiving and storing syslog and flows | not measured | not measured |

A syslog message averages 136 characters in the test (94 to 159); longer messages cost more. The receive buffer
lost messages at 1,500 a second on the busy test machine (measured), so a feed above that needs a check. Cost scales
in a straight line with the days kept for each table: the SLA and daily tables keep 400 days by default, and
`metric_samples` only 48 hours.

### Disk by device type, syslog and flows

To estimate the live data: add devices of each type times the kept size in the device table, syslog messages per
second times 1,107 MiB, flow records per second times 54 MiB, 60 MiB per flow exporter, and about 31 MiB for an empty
database and the poll log *(worked out)*. Current-state rows add up to 1 MiB per switch and 0.25 MiB for other
devices *(worked out)*. The total is the live data; the sizes in the table above add room on top.

### Worked examples

The examples use the figures above. Their inputs are *(assumed)*: they show the method, not a survey.

**1. Small office, 40 devices** *(assumed inputs)*: 12 switches, 1 router, 1 firewall, 15 access points polled, 8
ping-only devices, 3 devices from a vendor API; syslog 0.5 messages a second; no flows; 5 signed-in users.

- Server: 2 cores, 8 GiB, 40 GiB disk. Live data about 5.9 GiB *(worked out)*.
- CPU: 0.12 core of polling *(worked out)*, so one process with the defaults.
- Syslog adds about 0.5 GiB over 30 days *(worked out)*.

**2. Hospital campus, 1,500 devices** *(assumed inputs)*: 450 switches, 40 routers, 25 firewalls, 500 access points,
485 ping-only devices (for example, medical equipment); syslog 100 messages a second; flows 300 records a second from
30 exporters; 30 signed-in users (only 5 were measured, so the user load is *(assumed)*).

- Central server: 4 cores, 8 GiB. Live data about 327 GiB *(worked out)*, so a 500 GiB disk.
- Syslog is about 108 GiB of that and flows about 18 GiB *(worked out)*.
- CPU: 2.25 cores of polling at 0.15 core per 100 devices *(worked out)*, which is under the 3 pollers the 500-device cap needs, so the central server and 3 remote pollers *(worked out)*.
- Concurrency 16, since the answer times of the devices are not known; check with the poll settings in the server
  sizing guide.
- Syslog's and flows' CPU is not measured. The 4 cores leave room for it, but a real site should check its CPU
  after a week *(assumed)*.

**3. Large mixed network, 6,000 devices** *(assumed inputs)*: 1,500 switches, 150 routers, 60 firewalls, 1,800 access
points, 1,490 ping-only devices, 1,000 from a vendor API; syslog 500 messages a second; flows 1,000 records a second
from 60 exporters; 50 signed-in users *(assumed)*.

- Central server: 4 cores, 8 GiB, 16 GiB if the history is kept for months *(worked out)*. Live data about 1,270 GiB
  *(worked out)*, so a 2 TiB disk. Syslog is about 540 GiB and flows about 56 GiB of that *(worked out)*.
- CPU: 9 cores of polling for 6,000 devices at 0.15 core per 100 *(worked out)*. The 500-device cap decides: 12 remote
  pollers for 6,000 devices, 10 if only 5,000 are polled *(worked out)*.
- Syslog and flows at this rate, and 50 users, were not measured. Treat the central server's 4 cores and its
  storage as a plan to be checked on the real site *(assumed)*.

### Sizing checklist

1. Count the devices Plexus polls, by type, and the devices read from a vendor API.
2. Pick the row of [Sizes by company](#sizes-by-company) for the count, and add the syslog and flow rates.
3. Estimate the live data with the method above, and check the disk has at least 1.5 times it.
4. Run `docker stats` for a day after the start, and compare with the limits.

## Quick Start (Ubuntu, one command)

For a fresh Ubuntu box, the bootstrap script does everything in Steps 1–7
below in a single run - installs Docker, clones the repo, generates certs,
starts the stack, and opens firewall ports:

```bash
curl -fsSL https://raw.githubusercontent.com/RickeyNet/Plexus/main/deploy/bootstrap.sh | sudo bash  # one-shot install
```

Or after cloning manually:
```bash
sudo bash deploy/bootstrap.sh  # idempotent - safe to re-run
```

The script is idempotent: re-running it pulls the latest code and rebuilds.
Skip to **Step 4: Edit .env** afterward if you want to change CORS origins
or other settings. The detailed manual steps below remain authoritative for
RHEL/Rocky and for understanding what the bootstrap automates.

## Step 1: Install Docker

Plexus uses `docker compose` (v2, plugin form). Ubuntu's `docker.io` package
does **not** ship the compose plugin, and `docker-compose-plugin` is not in
Ubuntu's default repos - you must use Docker's official apt repository.

#### Ubuntu - Docker's official repo
```bash
sudo apt update  # refresh apt package index
sudo apt install -y ca-certificates curl  # prereqs for HTTPS apt repos
sudo install -m 0755 -d /etc/apt/keyrings  # create keyring dir for third-party signing keys
# Download Docker's GPG signing key
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc  # make key world-readable so apt can verify packages
# Register Docker's apt repo for your Ubuntu release codename and CPU arch
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt update  # refresh index with Docker repo added
# Install engine, CLI, containerd runtime, buildx, and compose v2 plugin
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable docker && sudo systemctl start docker  # enable on boot and start now
sudo usermod -aG docker $USER  # add user to docker group so docker runs without sudo
# Log out and back in for the group change to take effect
```


###### RHEL / Rocky - Docker's official repo
```bash
sudo dnf -y install dnf-plugins-core  # install repo management plugin
sudo dnf config-manager --add-repo https://download.docker.com/linux/rhel/docker-ce.repo  # register Docker's official RHEL repo
# Install engine, CLI, containerd runtime, buildx, and compose v2 plugin
sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable docker && sudo systemctl start docker  # enable on boot and start now
sudo usermod -aG docker $USER  # add user to docker group so docker runs without sudo
```

Verify both pieces are present:

```bash
docker --version  # confirm Docker engine is installed
docker compose version  # confirm compose v2 plugin is installed
```

### Activate the `docker` group membership
```bash
sudo usermod -aG docker $USER  # only takes effect in **new** login sessions, so your
# current shell can't talk to the Docker socket yet. Pick one:

# Option A (cleanest) - log out and SSH back in

exit  # close current shell so next login picks up group change

# Option B - start a new shell with the group applied, no logout needed
newgrp docker  # spawn a subshell with the docker group already active
```

Verify it worked - `docker` should appear in the output of `groups`, and a
plain `docker ps` should run without `sudo`:

```bash
groups  # list groups your shell currently has - should include 'docker'
docker ps  # list running containers - succeeds without sudo if group is active
```

If `docker ps` still fails with "permission denied while trying to connect to
the docker API," you're still in the old session - log out fully and back in.

## Step 2: Clone the Repository

Install git first if it isn't already on the box:

```bash
sudo apt install -y git  # Ubuntu / Debian
# sudo dnf install -y git  # RHEL / Rocky
git --version  # confirm install
```

Then clone the repo:

```bash
sudo mkdir -p /opt/plexus  # create install directory (root-owned by default)
sudo chown -R $USER:$USER /opt/plexus  # give your user ownership so git can write here
cd /opt/plexus  # enter install directory
git clone https://github.com/RickeyNet/Plexus .  # clone repo contents into current directory (note trailing dot)
```

## Step 3: Run the Setup Script

```bash
bash deploy/setup.sh  # run setup helper: generates .env, creates self-signed cert, verifies Docker
```

This automatically:
- Generates `.env` (owner-readable only) with a random database password, API
  token and first-login admin password, and prints the admin password once
- Creates a self-signed TLS certificate in `certs/`
- Verifies Docker is installed and ready

## Step 4: Edit .env

```bash
nano .env  # open the generated env file for editing
```

The only value you **must** change:

```
APP_CORS_ORIGINS=https://plexus.corp.local
```

Set this to the hostname or IP your team will use to access Plexus in their browser.

All other values (DB password, API token, first-login admin password) were
auto-generated by the setup script.

### Full .env Reference

| Variable                   | Default          | Description                        |
|----------------------------|------------------|------------------------------------|
| `APP_HOST`                 | `0.0.0.0`        | Bind address (leave as-is)         |
| `APP_PORT`                 | `8080`           | Internal app port (leave as-is)    |
| `APP_HTTPS`                | `false`          | App speaks plain HTTP to nginx, which terminates TLS |
| `APP_COOKIE_SECURE`        | `true`           | Mark cookies Secure (external scheme is HTTPS) |
| `APP_HSTS`                 | `true`           | Enable HSTS header                 |
| `APP_CORS_ORIGINS`         | (set by setup)   | Allowed browser origins            |
| `APP_ANSIBLE_ISOLATION`    | `required` on new bootstrap and offline installs, `auto` if unset | [Isolated Ansible runs](#isolated-ansible-runs): require a working runner or allow in-server fallback when it is unavailable |
| `APP_ANSIBLE_BROKER_SOCKET` | `/app/state/runner/broker.sock` | Path inside the app to the runner service’s Unix socket |
| `PLEXUS_RUNNER_IMAGE`      | `plexus-environment/builtin:local` | Compose build tag for the run image. If changed, set `image` in the host’s `broker.conf` to match |
| `PLEXUS_VERSION`           | `local` for the runner build | Version label shown in the isolated run’s log |
| `APP_REQUIRE_API_TOKEN`    | `false`          | Gate the API behind `X-API-Token` (browser sessions don't need it) |
| `APP_API_TOKEN`            | (empty = off)    | Static admin-equivalent token for automation and federation peers; skips CSRF, the API rate limit and the session limits. `setup.sh --with-api-token` (or `PLEXUS_ENABLE_API_TOKEN=true`) generates one; see *Server API token* below |
| `INSTALL_CLOUD_SDKS`       | `true`           | Build arg: bake boto3/azure/google SDKs in (cloud accounts, AWS topology) |
| `INCLUDE_PYODIDE`          | `true`           | Build arg: vendor the Pyodide runtime so Topology HTML exports trace paths offline (see below) |
| `PLEXUS_PYODIDE_DIR`       | (unset)          | Runtime: directory of the Pyodide runtime, instead of `netcontrol/static/vendor/pyodide` |
| `PLEXUS_IMAGE`             | (unset)          | Set by `upgrade.sh --image`; run a registry image instead of the local build |
| `PLEXUS_UPDATE_CHANNEL`    | (unset = `release`) | Update channel until an admin saves one in Settings > System (`release`, `edge`, `git`, `disabled`). The air-gapped installer sets `disabled` |
| `APP_ALLOW_SELF_REGISTER`  | `false`          | Block public registration          |
| `APP_DB_ENGINE`            | `postgres`       | Database backend                   |
| `APP_DATABASE_URL`         | (auto-generated) | PostgreSQL connection string       |
| `APP_DB_POOL_MAX`          | `30`             | Most pooled Postgres connections (1-80; keep below `max_connections`) |
| `APP_DB_POOL_MIN`          | `2`              | Connections the pool keeps open    |
| `APP_DB_POOL_ACQUIRE_TIMEOUT` | `30`          | Seconds to wait for a free connection before the request fails |
| `APP_DB_STATEMENT_CACHE_SIZE` | `500`         | Prepared statements cached per connection (`0` = off) |
| `APP_AUTHZ_CACHE_TTL`      | `20`             | Seconds a user's account row, features and inventory-group grants are reused between requests (0-300, `0` = off). Changes made in Plexus apply on the next request; a change written straight into the database applies within this time |
| `APP_SESSION_KEY_FILE`     | `/app/state/session.key` | Session signing key location       |
| `APP_ENCRYPTION_KEY_FILE`  | `/app/state/netcontrol.key` | Credential encryption key location |
| `POSTGRES_DB`              | `plexus`         | Database name                      |
| `POSTGRES_USER`            | `plexus`         | Database user                      |
| `POSTGRES_PASSWORD`        | (auto-generated) | Database password                  |
| `PLEXUS_APP_MEMORY_LIMIT`  | `3g`             | Memory limit of the `plexus-app` container (see "Container memory limits") |
| `POSTGRES_MEMORY_LIMIT`    | `2g`             | Memory limit of the `plexus-postgres` container |
| `NGINX_MEMORY_LIMIT`       | `256m`           | Memory limit of the `plexus-nginx` container |
| `POSTGRES_SHARED_BUFFERS`  | `512MB`          | Postgres `shared_buffers` (see "Postgres memory settings") |
| `POSTGRES_EFFECTIVE_CACHE_SIZE` | `1GB`       | Postgres `effective_cache_size`    |
| `POSTGRES_WORK_MEM`        | `8MB`            | Postgres `work_mem`                |
| `POSTGRES_MAINTENANCE_WORK_MEM` | `128MB`     | Postgres `maintenance_work_mem`    |
| `POSTGRES_MAX_WAL_SIZE`    | `2GB`            | Postgres `max_wal_size`            |
| `POSTGRES_RANDOM_PAGE_COST` | `1.1`           | Postgres `random_page_cost` (SSD storage) |
| `PLEXUS_INITIAL_ADMIN_PASSWORD` | (empty) | First-login password of `admin`, read once on first boot; empty = `netcontrol`. Either way it must be changed at first login |
| `APP_MAX_REQUEST_BODY_MB`  | `10`             | Largest request body the app accepts outside the upload routes (see "Request size limits") |
| `PLEXUS_MAX_IMAGE_UPLOAD_MB` | `2048`         | Largest software image upload; keep nginx's limit for `/api/upgrades/images` above it |
| `PLEXUS_NETWORK_SUBNET`    | `172.30.80.0/24` | Subnet of the internal compose network; change only if it clashes with a host network |
| `PLEXUS_NGINX_IP`          | `172.30.80.10`   | nginx's fixed address on that network, the only peer whose `X-Forwarded-For` the app trusts |

## Step 5: Start Everything

```bash
docker compose up -d  # build images if needed and start all containers detached
```

This starts 3 containers and mounts persistent state into Docker volumes (`/app/state` and `/app/certs`):

| Container         | Purpose                | Port                        |
|-------------------|------------------------|-----------------------------|
| `plexus-app`      | Plexus application     | 8080 (internal)             |
| `plexus-postgres` | PostgreSQL 16 database | 5432 (internal)             |
| `plexus-nginx`    | HTTPS reverse proxy    | 443 (public), 80 (redirect) |

### Container memory limits

Each container has a memory limit, set in `.env`. Memory added to the server
is not used until you raise them:

| Container | Default | `.env` variable |
|-----------|---------|-----------------|
| `plexus-app` | `3g` | `PLEXUS_APP_MEMORY_LIMIT` |
| `plexus-postgres` | `2g` | `POSTGRES_MEMORY_LIMIT` |
| `plexus-nginx` | `256m` | `NGINX_MEMORY_LIMIT` |

`deploy/setup.sh` reads the server's memory and writes these limits and the
Postgres memory settings below into a new `.env`, leaving the larger of 1 GiB
or an eighth of the memory to the operating system (an 8 GiB server gets the
defaults above). It warns below 8 GiB, the smallest supported size
(`agent-index/server-sizing.md`), and never changes an existing `.env`; it
prints the values it would suggest instead.

Use a number with `m` or `g`, for example `PLEXUS_APP_MEMORY_LIMIT=6g`. Apply
a change with `docker compose up -d`. When you raise the Postgres limit, raise
the Postgres memory settings below with it.

### Postgres memory settings

The `postgres` service in `docker-compose.yml` has a 2 GB memory limit by
default and
starts Postgres with settings sized for it, instead of the stock 128 MB
`shared_buffers`:

| Setting | Default | `.env` variable |
|---------|---------|-----------------|
| `shared_buffers` | `512MB` | `POSTGRES_SHARED_BUFFERS` |
| `effective_cache_size` | `1GB` | `POSTGRES_EFFECTIVE_CACHE_SIZE` |
| `work_mem` | `8MB` | `POSTGRES_WORK_MEM` |
| `maintenance_work_mem` | `128MB` | `POSTGRES_MAINTENANCE_WORK_MEM` |
| `max_wal_size` | `2GB` | `POSTGRES_MAX_WAL_SIZE` |
| `random_page_cost` | `1.1` | `POSTGRES_RANDOM_PAGE_COST` |

If you change the container's memory limit, keep `shared_buffers` near a
quarter of it and `effective_cache_size` near half. `work_mem` is per sort
or hash step of each query, so raise it with care. On spinning disks set
`POSTGRES_RANDOM_PAGE_COST=4` (the Postgres default). `max_connections`
stays at the Postgres default of 100; the app's connection pool must stay
below it. Apply a change with `docker compose up -d postgres` (Postgres
restarts, the app reconnects), and check it with
`docker compose exec postgres psql -U plexus -c 'SHOW shared_buffers;'`.

### Compression, HTTP/2 and caching

nginx serves HTTP/2 on port 443 and gzips JSON, JavaScript, CSS, SVG and text
responses the app did not already compress (`deploy/nginx.conf`). It buffers
proxied responses, except event streams: the app marks every
`text/event-stream` response with `X-Accel-Buffering: no`, so live updates
(monitoring, topology, discovery progress) reach the browser as they happen.
WebSockets (`/ws/`) are never buffered. The app sends the content-hashed
bundle files under `/assets` with a one-year `immutable` cache lifetime and
everything else it serves as files (`index.html`, `/static`) with `no-cache`,
so browsers revalidate them and pick up a new release at once.

The dashboard, topology map, cloud topology and software overview answers
carry a weak `ETag` (a hash of the exact body that caller gets) and
`Cache-Control: private, no-cache`. The browser keeps the last body, asks
again with `If-None-Match`, and gets a `304 Not Modified` without a body
while nothing changed; shared caches never store these answers. A proxy in
front of the app must pass `If-None-Match` through (nginx does by default)
and must not turn the `ETag` back into a strong one.

### Client addresses and the proxy

Login lockout and the API rate limits count per client address, so the app
must see the browser's address, not one the browser made up. nginx sets
`X-Forwarded-For` to the address it received the connection from
(`$remote_addr`), replacing any value the client sent, and the app trusts that
header only from nginx's fixed address on the internal network
(`FORWARDED_ALLOW_IPS`, set to `PLEXUS_NGINX_IP` in `docker-compose.yml`). The
app's own port is published on host loopback only (`127.0.0.1:8080`) for
debugging; requests there come from the Docker gateway, which is not trusted,
so they cannot set a client address either. Do not set `FORWARDED_ALLOW_IPS`
to `*`: the app would then take the left-most header entry, which the client
chooses.

If the pinned subnet `172.30.80.0/24` clashes with a network on the host
(`docker compose up` fails with "Pool overlaps"), set `PLEXUS_NETWORK_SUBNET`
and `PLEXUS_NGINX_IP` (an address inside it, not `.1`) in `.env`.

#### Behind another load balancer

When nginx itself sits behind a load balancer or another reverse proxy,
`$remote_addr` is the balancer, so every user shares one lockout and
rate-limit bucket and one user's failed logins can lock everyone out. Have
nginx restore the real client address from the balancer's header, trusting it
only from the balancer. Add to the `server` block in `deploy/nginx.conf`:

```nginx
set_real_ip_from 192.0.2.10;        # the balancer's address or subnet; repeat per balancer
real_ip_header   X-Forwarded-For;   # the header the balancer sets (or X-Real-IP, proxy_protocol)
real_ip_recursive on;
```

`$remote_addr` then becomes the client address the balancer reported, and the
`X-Forwarded-For $remote_addr` lines pass it on. Never list a range clients
can connect from in `set_real_ip_from`: anything sent from it is believed.
Restart nginx after the change (`docker compose restart nginx`).

The balancer should also pass the browser's `Host` header on unchanged, as
`deploy/nginx.conf` does. Plexus refuses a sign-in, a registration and a
WebSocket sent by a page of another site, so that such a page cannot sign a
browser in or open a live stream. It decides from the browser's
`Sec-Fetch-Site` header, which no proxy changes. A browser sends that header
only over HTTPS or to `localhost`; without it Plexus compares the host of
the `Origin` header with the `Host` header (ports are not compared). So a
proxy that rewrites `Host` works when users open Plexus over HTTPS in a
browser that sends `Sec-Fetch-Site` on the request. Where the header is
missing (plain HTTP, an old browser, a browser that leaves it off WebSocket
handshakes), sign-in answers `403` (`cross_site_request`) or live pages stop
updating: forward `Host`, or list the address users open in
`APP_CORS_ORIGINS`.

### Request size limits

nginx and the app both cap request bodies, so an unauthenticated client
cannot make either hold a large body before authentication runs. Bodies over
the limit get `413`.

| Path | Limit (nginx / app) |
|------|---------------------|
| everything else | `10m` / `APP_MAX_REQUEST_BODY_MB` (10 MB) |
| `POST /api/upgrades/images` (software images) | `2100m` / `PLEXUS_MAX_IMAGE_UPLOAD_MB` (2048) + 1 MB |
| `POST /api/geo/floors/<id>/image`, `/api/geo/floors/<id>/plans`, `/api/geo/floors/<id>/plans/<id>/image` (floor plans) | `25m` / 20 MB + 1 MB |

The upload paths are listed in `location` blocks in `deploy/nginx.conf` and in
`netcontrol/body_limit.py`; keep the two in agreement. If you raise
`PLEXUS_MAX_IMAGE_UPLOAD_MB` above about 2 GB, raise `client_max_body_size`
in the `/api/upgrades/images` block with it. If you raise
`APP_MAX_REQUEST_BODY_MB`, raise the server-level `client_max_body_size` too.

### Connection and stream limits

The app is one process, so long-lived streams and discovery runs are
capped, per user and in all:

| What | Per user | Server total | Settings |
|------|----------|--------------|----------|
| Discovery runs: inventory scan/sync (streamed, inline or background job), topology neighbor discovery | 3 | 12 | `APP_DISCOVERY_RUNS_PER_USER`, `APP_DISCOVERY_RUNS_TOTAL` |
| Live streams: the topology utilization stream and the `/ws/*` job output sockets | 24 | 512 | `APP_LIVE_STREAMS_PER_USER`, `APP_LIVE_STREAMS_TOTAL` |

Admins have the same limits, and the server API token counts as one user.
A request past a limit gets `429` with a message naming it; a WebSocket past
it is closed with code `1013` (try again later). A slot is freed when the
run or stream ends, fails, or the browser closes it.

nginx also limits each client address to 100 connections with a request in
progress at once (`limit_conn` in `deploy/nginx.conf`; idle keep-alive
connections do not count) and answers `429` past it. That leaves plenty of
room for one browser with several tabs, streams and sockets. If many users
reach Plexus through one shared NAT address, raise the number there.

Password sign-in and self-registration (`/api/auth/login`,
`/api/auth/register`) have a request rate per client address as well
(`limit_req` in `deploy/nginx.conf`: 30 a minute with a burst of 20, `429`
past it), because each request costs a slow password hash. The application
has its own limits behind it: at most as many password sign-ins in progress
per address as failures that lock it (Login Rules, default 5), 16 password
checks at once on the whole server, and self-registration counted against
the anonymous API write limit. A deployment without the shipped nginx
config has only the application limits. Behind a shared NAT address, raise
`rate` and `burst`.

The AI access endpoint (`/mcp`, off until enabled in Settings > AI Access) is served through the same nginx `location /` block as the rest of the application: it answers each request with one JSON response, so it needs no extra proxy configuration and no extra port. See [docs/ai-access.md](../docs/ai-access.md).

Additional ports exposed on the app container:

| Host port  | Container port | Purpose                       |
|------------|----------------|-------------------------------|
| `2055/udp` | `2055/udp`     | NetFlow v5/v9/IPFIX collector |
| `6343/udp` | `6343/udp`     | sFlow collector               |
| `162/udp`  | `10162/udp`    | SNMP trap receiver            |
| `1514/udp` | `1514/udp`     | Syslog receiver               |
| `1514/tcp` | `1514/tcp`     | Syslog receiver over TCP      |
| `6514/tcp` | `6514/tcp`     | Syslog receiver over TLS      |
| `57500/tcp`| `57500/tcp`    | Streaming telemetry (gRPC)    |

The app runs as a non-root user, so the syslog and trap receivers listen on
unprivileged ports (1514 and 10162). They are off until an admin turns them
on in **Settings > Syslog & Traps**; after that they start with Plexus. Point
devices at host port 162 for traps and 1514 for syslog. For devices that can
only send syslog to UDP 514, add `"514:1514/udp"` to the `plexus` service's
`ports` in `docker-compose.yml` (and open 514/udp in the firewall). A port
changed in Settings needs the matching container port in `docker-compose.yml`.
Syslog over TCP (1514/tcp) and TLS (6514/tcp) are separate listeners, also
off until turned on in the same tab; a TCP or TLS sender cannot forge its
source address (see [docs/syslog-rules.md](../docs/syslog-rules.md#transports)).
The streaming telemetry receiver (57500/tcp, gRPC dial-out from devices) is
off until turned on in the same tab (see
[docs/monitoring.md](../docs/monitoring.md#streaming-telemetry)).

## Step 6: Verify

```bash
docker compose ps  # check all 3 containers are running and healthy
curl -k https://localhost/api/health  # hit health endpoint (-k allows the self-signed cert)
docker compose logs -f plexus  # tail live app logs (Ctrl-C to detach; container keeps running)
```

## Step 7: Open Firewall

Minimal rules for a quick start. For source-restricted rules, the
`DOCKER-USER` hardening that actually filters traffic to published container
ports, and flow-verification steps, see [FIREWALL.md](FIREWALL.md).

```bash
sudo ufw allow 443/tcp  # HTTPS - user access
sudo ufw allow 80/tcp  # HTTP redirect to HTTPS
sudo ufw allow 2055/udp  # NetFlow from network devices
sudo ufw allow 162/udp  # SNMP traps (optional)
sudo ufw allow 1514/udp  # Syslog (optional)
sudo ufw allow 1514/tcp  # Syslog over TCP (optional)
sudo ufw allow 6514/tcp  # Syslog over TLS (optional)
sudo ufw allow 57500/tcp  # Streaming telemetry (optional)
```

## Step 8: First Login and Configuration

1. Browse to `https://<vm-ip-or-hostname>`
   - You will see a certificate warning (expected with self-signed cert)
   - Click through to proceed
2. Login as `admin` / `netcontrol`, or with `PLEXUS_INITIAL_ADMIN_PASSWORD`
   if you set one in `.env` before the first start
3. You will be forced to change the password on first login
4. Go to **Settings** to configure:

### Configure LDAP / Active Directory (optional)

1. Settings > Authentication Provider > select **LDAP / Active Directory**
2. Fill in:

| Field                    | Example                                               | Notes                      |
|--------------------------|-------------------------------------------------------|----------------------------|
| LDAP Server              | `dc01.corp.local`                                     | Your domain controller     |
| Port                     | `636` with "Use SSL" (the default)                    | `389` with "Use STARTTLS"  |
| Service Account DN       | `CN=svc_plexus,OU=Service Accounts,DC=corp,DC=local`  | Needs read access          |
| Service Account Password | *(password)*                                          |                            |
| Base DN                  | `DC=corp,DC=local`                                    | LDAP search root           |
| User Search Filter       | `(sAMAccountName={username})`                         | Default works for AD       |
| Admin Group DN           | `CN=Network Admins,OU=Groups,DC=corp,DC=local`        | Members get admin role     |

3. Check "Enable LDAP / Active Directory authentication"
4. Save
5. Test: log out, log back in with your AD credentials

LDAP without "Use SSL" or "Use STARTTLS" sends the service account password
and every user's password unencrypted. Plexus refuses to save it enabled
unless "Allow clear text" is ticked; use that only on a network you trust
end to end. A domain controller needs a server certificate for either TLS
mode; with an internal CA, set "CA Certificate File" to its bundle.

Without a service account (and without a user DN template) Plexus binds
directly as `<username>@<domain>`, the domain taken from the Base DN's `DC=`
parts, and reads the user's entry afterwards. Users then type the plain
account name: a name containing `@` or `\` is refused. The entry must be the
bound account's and the only match of the filter, or the sign-in is refused
and the server log says why; narrow the filter or the Base DN in that case.
A username is matched to its existing Plexus account without regard to case.

### Create User Access Groups

1. Settings > Access Groups > create groups like "Engineers", "NOC", "Read-Only"
2. Assign features to each group (inventory, monitoring, topology, etc.)
3. Assign users to groups (LDAP users are auto-provisioned on first login;
   an LDAP login never takes over a local account or another provider's
   account with the same username, see docs/administration.md, Authentication)

### Enable Monitoring

1. Settings > configure SNMP credentials for your device groups
2. Settings > enable Scheduled Topology Discovery
3. Settings > enable Monitoring

### Add Devices

1. Inventory > create groups (e.g., "Core", "Distribution", "Access")
2. Add hosts manually or use SNMP discovery scan

## Using Your Own TLS Certificate

If your workplace has an internal Certificate Authority, replace the
self-signed cert files generated by `setup.sh`:

```bash
# Drop your CA-signed cert and key into ./certs/ (cert.pem must be the full chain)
cp your-cert.pem ./certs/cert.pem  # full chain certificate
cp your-key.pem  ./certs/key.pem   # matching private key
chmod 600 ./certs/key.pem          # restrict key file permissions
docker compose restart nginx       # reload nginx with the new cert
```

The compose file bind-mounts `./certs` into both the app and nginx
containers, so updating the files on disk is all that's needed -
no volume copy step required. This eliminates the browser certificate
warning for your team.

## Day-to-Day Operations

### Status & Monitoring

For local Ubuntu LTS package CVEs, pending APT updates, UFW and Docker
health, see [Ubuntu host monitoring](../docs/ubuntu-host-monitoring.md).

The compose stack runs detached (`docker compose up -d`) with
`restart: unless-stopped` on every container, so the app auto-starts on
VM boot and auto-recovers from crashes. **Do not** sit on a foreground
`docker compose logs -f` session - check status on demand instead.

```bash
# Quick health snapshot - service status, ports, uptime
docker compose ps

# Live logs (Ctrl-C to detach; the container keeps running)
docker compose logs -f plexus

# Recent activity without tailing
docker compose logs --tail 50 plexus

# Just errors and warnings
docker compose logs plexus | grep -iE 'error|warning|exception'

# Container resource usage (CPU, memory, network, disk I/O)
docker stats --no-stream
```

For external monitoring (Nagios, Grafana, Prometheus blackbox, etc.),
hit the app's health endpoint:

```bash
curl -k https://<vm-ip>/api/health
# Returns 200 {"status": "ok"} when the app is up and the DB is reachable.
```

The primary status surface for operators is **the app's own dashboard**
at `https://<vm-ip>/`. The CLI commands above are for the VM operator
verifying the platform itself is healthy.

**Verify auto-restart works** after the initial deploy - reboot the VM
and confirm the stack comes back without intervention:

```bash
sudo reboot  # restart the VM to verify the stack auto-starts on boot
# Wait 60 seconds, SSH back in:
docker compose ps  # All three containers should show "Up", postgres + plexus "(healthy)"
```

### Log Rotation

Docker's default JSON log driver keeps logs forever, which over months
will fill `/var/lib/docker`. The bundled `docker-compose.yml` caps each
container's logs at 250 MB total (50 MB per file × 5 files). If you
want different limits, edit the `logging:` block under each service:

```yaml
    logging:
      driver: "json-file"
      options:
        max-size: "50m"   # Per file
        max-file: "5"     # How many rotated files to keep
```

Apply changes with `docker compose up -d` (no `--build` needed -
logging config is metadata, not part of the image).

### Update to Latest Code

```bash
cd /opt/plexus  # enter install directory
bash deploy/upgrade.sh  # snapshot DB, fast-forward current branch, rebuild, restart, wait for /api/health
```

`upgrade.sh` records the previous commit under `state/.upgrade-previous` and
keeps the last 10 pre-upgrade database dumps under `state/backups/upgrades/`.
The folder and its dumps are readable by the install owner only (`0700`,
`0600`): a dump holds the password hashes and the encrypted credentials.
Other forms:

```bash
bash deploy/upgrade.sh --ref v1.2.3                 # pin to a tag, branch, or commit
bash deploy/upgrade.sh --image ghcr.io/org/plexus:v1.2.3  # run a registry image (no local build)
bash deploy/upgrade.sh --image <image> --no-host-files  # the app image only, host files untouched
bash deploy/upgrade.sh --no-auto-rollback           # leave a failed upgrade as it is
bash deploy/upgrade.sh --ref <ref> --forward-only   # refuse a ref that is behind this checkout
bash deploy/upgrade.sh --dry-run                    # print the plan only
bash deploy/upgrade.sh --rollback                   # return to the previous commit / image
bash deploy/upgrade.sh --rollback --restore-db      # ...and to the database from before the upgrade
bash deploy/upgrade.sh --restore-db state/backups/upgrades/db-YYYYMMDD-HHMMSS.sql.gz  # the database only
```

`--image` writes `PLEXUS_IMAGE=<tag>` into `.env`, which compose reads for
the service's `image:`; later `docker compose up -d` / `restart` keep using
that image. Running the default git mode again clears it and goes back to
the local build. Plain `git pull && docker compose up -d --build` still
works, it just skips the snapshot and rollback bookkeeping.

An update covers the whole stack, not only the app container:

- **Host files.** An image is the app only; the stack around it is
  described by files of this checkout (`docker-compose.yml`,
  `deploy/nginx.conf`, the deploy scripts). `--image` moves the checkout to
  the commit the image was built from (the image's `PLEXUS_GIT_SHA`). It
  stays on its branch when that is a fast-forward and detaches `HEAD`
  otherwise; it never rewrites a branch. The files stay as they are, and a
  `WARN:` line says why, when a tracked file was edited (`git status
  --short`), the folder is not a git checkout, the image names no commit,
  `git fetch` fails, or the commit is neither on the remote's default
  branch nor tagged. The app image is updated either way. Keep local
  settings in `.env` or a `docker-compose.override.yml`, not in tracked
  files. `--no-host-files` updates the image only.
- **All services.** The script runs `docker compose up -d` for the whole
  stack. Compose recreates the services whose image or settings changed
  (nginx or postgres when their pinned image moved) and leaves the others
  running, so with an unchanged `docker-compose.yml` only the app container
  is replaced. nginx is recreated when `deploy/nginx.conf` changed. See
  *What an update restarts* below.
- **Checks.** The app has to answer `/api/health` (120 s), and then answer
  it through nginx (60 s). On a slow host, raise the waits for a manual
  run: `PLEXUS_HEALTHCHECK_TIMEOUT=300 bash deploy/upgrade.sh`
  (`PLEXUS_PROXY_TIMEOUT` for nginx).
- **Automatic rollback.** When a check fails, the script copies the end of
  the new container's log into its output, puts the previous version back
  (the image by its id, so a moving tag like `edge` really goes back, and
  the host files), starts the stack, checks it and exits with code 3.
  `--no-auto-rollback` leaves the failed version in place and prints the
  rollback command.

Not covered: the Docker engine, the host OS and its packages, and the two
systemd units of the web updater (see *Update from the web UI*).

The base images in `Dockerfile` and the `postgres` and `nginx` images in
`docker-compose.yml` are pinned by digest (`name:tag@sha256:...`, the
multi-arch index digest), and nginx names a version instead of the floating
`alpine` tag. An upgrade that moves a pin pulls the new image on the next
`docker compose up -d`; a re-pushed tag upstream changes nothing until the
pin in the repository changes. Dependabot proposes the digest bumps. To run a
different image, put the change in a `docker-compose.override.yml` rather
than editing the pinned line.

#### What an update restarts

Every update ends in one `docker compose up -d`. Compose compares each
running container with what `docker-compose.yml` and `.env` describe now
and replaces only the ones that differ. The app is replaced by every
update, since any change to it ships as a new image:

| The new version changes | App | nginx | Postgres |
|---|---|---|---|
| The app only (the usual case) | replaced | keeps running | keeps running |
| `deploy/nginx.conf` | replaced | recreated | keeps running |
| The nginx entry in `docker-compose.yml` (a new pinned image, ports, mounts) | replaced | recreated | keeps running |
| The postgres entry in `docker-compose.yml` | replaced | keeps running | recreated |

So a usual update is an outage of a minute or two for the app alone: nginx
stays up and answers `502` until the new app is healthy, and the database
is not interrupted. When Postgres is recreated, its data stays (it is in
the `plexus-postgres` volume) and the app waits for it.

The comparison is with the files, not with the version number:

- **`.env` edits are applied.** A value changed in `.env` and not applied
  yet (a Postgres memory setting, `PLEXUS_NGINX_IP`) takes effect at the
  next update and recreates the service that reads it, also when the new
  version changed nothing there.
- **Stopped services are started.** `up -d` starts every service of the
  stack that is not running.
- **The same image again restarts nothing.** `upgrade.sh --image` with the
  image that already runs leaves every container as it is.
- **nginx is not restarted because the app was.** It is recreated only for
  its own changes. `deploy/nginx.conf` is a mounted file, which Compose does
  not look at, so `upgrade.sh` compares the file nginx has with the one on
  disk and recreates nginx when they differ. After the app is healthy the
  script asks for `/api/health` through nginx; when that fails for about
  10 seconds it reloads nginx once (a reload, not a restart: nginx looked
  the app's address up when it started, and a new app container can have
  another one).
- **A failure before the restart changes nothing.** A download or build
  that fails ends the update while the old version is still running.

The host files decide what Compose sees: when the host-files step left
`docker-compose.yml` and `deploy/nginx.conf` as they were (a `WARN:` line
in the log, or `--no-host-files`), only the app is replaced.

#### Update methods compared

All of them end in the same `docker compose up -d`, so all of them restart
only what changed. They differ in what is around it:

| Method | How the new version arrives | Database snapshot, health checks, automatic rollback | nginx configuration check |
|---|---|---|---|
| Web UI, `release` channel | pulls the image of the release | yes | yes |
| Web UI, `edge` channel | pulls the image of the newest commit whose CI run passed | yes | yes |
| Web UI, `git` channel | `git pull` and `docker compose build` on the host | yes | yes |
| Web UI, **Roll back to previous** | the previous image or commit, and its host files | health checks only | yes |
| `bash deploy/upgrade.sh` on the host | the script the web UI runs, with any of its options | yes | yes |
| `git pull && docker compose up -d --build` | pull and build on the host | no | no |
| `sudo bash deploy/bootstrap.sh` again | pull and build on the host; also installs the updater's systemd units | no (it waits for the app to be healthy, nothing more) | no |
| Air-gapped: `sudo bash install.sh` from a new bundle | loads the images of the bundle and copies its files (`upgrade.sh --bundle`, no network) | yes | yes |

- **A build on the host** (`git` channel, `upgrade.sh` without `--image`,
  the two by-hand methods) takes minutes and peaks near 2 GB of memory. The
  running app stays up during the build; the outage is still only the swap
  of the container.
- **The methods without checks** take no snapshot: run `bash
  deploy/backup.sh` first. A changed `deploy/nginx.conf` is not picked up
  until nginx is recreated, and nothing asks whether nginx reaches the new
  app:

  ```bash
  docker compose up -d --force-recreate nginx   # after deploy/nginx.conf changed
  docker compose restart nginx                  # 502 that stays although the app is healthy
  ```

- **The updater's systemd units** are installed by `bootstrap.sh` only. The
  other methods leave them, and an update from the web UI says in its log
  when they differ from `deploy/systemd/`.
- **Air-gapped installs** have no channel to check: the installer sets
  `PLEXUS_UPDATE_CHANNEL=disabled`, so Settings > System starts at
  **Disabled**. A newer bundle's `install.sh` updates them the way
  `upgrade.sh` updates any install (`--bundle`: snapshot, rollback, and
  `--rollback` later), without git or a registry. See
  [airgap/README.md](airgap/README.md), "Updates".

`--rollback` (and the automatic rollback) restores the code or image and
the host files, not the database. It puts back the image that ran before
the update, even when a git-mode update replaced a pulled or loaded image
with a local build; the commit is built again only when that image is no
longer on the host. If the new version already applied
schema migrations the previous one does not expect, roll back the database
too:

```bash
bash deploy/upgrade.sh --rollback --restore-db
```

That takes the snapshot of the upgrade being rolled back (named in
`state/.upgrade-previous`) and restores it before the previous version
starts. `--restore-db <file>` alone restores a snapshot into the version
that runs now; after an automatic rollback the script prints the command
with the file. A restore:

- checks the file first (a damaged or cut-off `.gz` changes nothing),
- loads it into a new database (`<POSTGRES_DB>_restore`) while the app
  keeps running; a snapshot that does not load is dropped and the database
  stays as it is,
- stops the app, renames the current database to
  `<POSTGRES_DB>_before_restore` and the new one into its place, starts the
  app and runs the same health checks as an upgrade.

Everything written after the snapshot is lost, which for an upgrade's
snapshot is what the new version wrote. The replaced database stays until
the next restore; drop it once the app works:
`docker compose exec postgres dropdb -U plexus plexus_before_restore` (your
`POSTGRES_USER` and `POSTGRES_DB` in place of `plexus`).

`upgrade.sh` refuses to run while `.env` sets `APP_DB_ENGINE` to anything but
`postgres`: migrate a legacy SQLite install first (see
[docs/database-backends.md](../docs/database-backends.md)).

**Upgrading an install made before the proxy and first-login hardening:**

- `.env` is never rewritten by an upgrade. Older versions of `setup.sh` wrote
  a shared, well-known value into `PLEXUS_INITIAL_ADMIN_PASSWORD`. It is
  ignored once an admin exists, but `PLEXUS_FORCE_ADMIN_PASSWORD_RESET=true`
  or a wiped database would reset `admin` to it. Replace it with a random
  value (`python3 -c "import secrets; print(secrets.token_urlsafe(16))"`) or
  clear it.
- The containers move to a new internal network, `plexus`, with a pinned
  subnet (see "Client addresses and the proxy"). The old `<project>_default`
  network is left unused; `docker network prune` removes it.
- Request bodies are limited to 10 MB outside the upload routes (see
  "Request size limits"). If you changed `deploy/nginx.conf` locally, merge
  the new `location` blocks and `X-Forwarded-For $remote_addr` lines into
  your copy.

**Upgrading to the release with migration 0144 (sample tables):**

- The metric, interface and flow history tables get 64-bit keys, and the
  metric and interface sample times a native time type. The migration is
  instant: it renames each old table to `<table>_pre0144` and starts a new
  one, so the health check is not held up however large the tables are.
- The history fills in in the background, newest first (metric samples,
  interface traffic and flow records in turn, so each view gets its recent
  history back within seconds). Look for `sample history: moving the rows
  of ...` after startup and `sample history: <table> done: ...; old table
  removed` for each table; `sample history: still moving: ...` reports
  progress once a minute. Rollups, baselines, billing periods and scheduled
  interface reports that cover time before the upgrade wait for it (see
  [DATA_RETENTION.md](../DATA_RETENTION.md), "Sample tables").
- Disk use peaks near the old plus the new size of these tables until each
  old table is dropped. A restart during the move is safe; it carries on.

**Upgrading to the release with migration 0200 (interface history by day):**

- The interface traffic table becomes one table part per day, so retention
  drops a past day at once. The migration is instant, as 0144's: it renames
  the table to `interface_ts_pre0144` and starts the new one; the stored
  traffic moves in in the background, newest first, with the same
  `sample history:` log lines. Billing a period that started before the
  upgrade answers 503 until the move ends, and the new hourly and daily
  interface history starts once it has (see
  [docs/monitoring.md](../docs/monitoring.md#interface-history-per-poll-hourly-and-daily)).
- Disk use peaks near twice the interface table's size until the old table
  is dropped; the hourly and daily history then add about a sixth.

**Upgrading to the release with migration 0177 (64-bit event keys):**

- 28 more tables that take a row per poll or per event (trap and syslog
  events, monitoring polls and alerts, route snapshots, MAC and ARP tables and history,
  interface and error stats, rollups, the audit log, job events and
  others) move from 32-bit to 64-bit keys. A 32-bit key stops after about
  2.1 billion inserts in a table's life, however much retention deletes,
  and every insert fails from then on.
- Changing a key rewrites the table and holds it locked while it does. The
  migration does the tables up to 64 MB each and 256 MB in all, smallest
  first, so startup stays within the health check; the log says which
  tables it left (`key widening: ... left for after startup`).
- After startup the rest are done one at a time, smallest first. While a
  table is rewritten, pages that read it wait and its writers queue (the
  trap and syslog receiver keeps buffering, and counts what it has to drop
  if the buffer fills). Look for `key widening: rewriting <table> (about N
  MB)` and `key widening: <table> done in ... s`. A table that is in use
  for more than 5 seconds is tried again 5 minutes later.
- To choose the time yourself, set `PLEXUS_WIDEN_KEYS_IN_BACKGROUND=false`
  in `.env` before the upgrade. Startup then logs the tables left, and
  `docker compose exec plexus python -m netcontrol.key_widening` widens them
  in a maintenance window (it prints `All key columns are 64-bit.` when
  done).

### Server API token

New installs leave `APP_API_TOKEN` empty: the static token is off. It is an
admin-equivalent secret, and a request that carries it (`X-API-Token` or
`Authorization: Bearer`) skips the CSRF check, the per-IP API rate limit
and the session limits. Enable it only for automation or a federation peer:

```bash
# New install: let setup generate one
sudo PLEXUS_ENABLE_API_TOKEN=true bash deploy/bootstrap.sh   # or: bash deploy/setup.sh --with-api-token
# Existing install: set it by hand, then recreate the container
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as APP_API_TOKEN= in .env
docker compose up -d
```

Installs set up before this default changed keep the token in their `.env`.
To turn it off, clear the `APP_API_TOKEN=` line and run `docker compose up -d`
(federation peers that sign in with it then stop working).

### Update from the web UI

**Settings → System** checks the configured channel and, when a newer
version exists, offers **Install <version>**. The click runs the same
`upgrade.sh` as above on the host: database snapshot, the app image, the
host files of that version, every service whose image or settings changed,
the health checks, and the previous version back when a check fails. The
app container never gets the Docker socket.

While it runs, **Update progress** shows the steps of the run (back up the
database, download, update the host files, restart the services, check
that Plexus answers), the one it is at, and the log. `upgrade.sh` writes a
`STAGES:` line with the steps of the run and a `STAGE:` line when a step
starts; the app reads them from `upgrade.log`. During the restart the page
says that Plexus is restarting and counts the time; it reconnects by itself
and reloads once the host's checks of the new version have passed (not as
soon as the new version answers: a failed check puts the previous one
back).

Every other signed-in user gets a banner on whatever page they have open:
that an update is being installed and Plexus restarts shortly, then that it
is restarting, and after it that a new version runs, with a **Reload**
button (their page is not reloaded for them: a form may be half filled).
The pages learn this from `/api/version`, which does not refresh the
session, so an open page does not stay signed in because of it. A request
older than two hours (a host that rebooted in the middle of an update) is
no longer announced.

When the new version does not start, the page reports *the previous version
was put back* and the log below it ends with the new version's own error.
When the update worked but something was left as it was (edited host
files, changed systemd units), the result says how many warnings the log
has.

The updater cannot replace its own two systemd units: its service has
`/etc` read-only. When an update changes `deploy/systemd/`, the log says
so; run `sudo bash deploy/bootstrap.sh` on the host once. Updates keep
working with the old units until then.

The script that is on the host does the work of an update, so a host
installed before this behaviour needs the new `deploy/upgrade.sh` once
(`git pull --ff-only` in the install directory, or one manual
`bash deploy/upgrade.sh`). From then on every update brings the next
version's scripts with it.

How it works:

1. The app writes `state/updates/request.json` (bind-mounted into the
   container at `/app/state/updates`). It only accepts the exact version
   the last check reported, only while that check is less than an hour
   old, and refuses while another request is queued or running.
2. `plexus-updater.path` (systemd, `PathExists=`) starts
   `plexus-updater.service`, which runs `deploy/plexus-updater.sh` as root.
3. The updater claims the request: `state/updates` must resolve to
   `<install>/state/updates`, and `request.json` must be a regular file
   with one link, opened with `O_NOFOLLOW`, at most 64 KiB. A symlink,
   directory, FIFO or device there is removed unread and the request
   fails as rejected. The request is copied to
   `state/update-status/request.inprogress.json`, validated, and
   `deploy/upgrade.sh` runs as the owner of the install directory (the
   account `bootstrap.sh` set up, in the `docker` group).
   A request only moves the install forward. The deploy scripts of the
   checkout run as root at the next request, so the updater compares
   the target with the commit the checkout is on, after a `git fetch`:
   a branch, tag or commit that is not ahead of it is refused, and so
   is an image built from such a commit (the updater pulls the image
   to read the commit its build recorded). `upgrade.sh` is then run
   with the commit id and `--forward-only`. **Roll back to previous**
   is refused when the previous version's updater is one from before
   the root-owned status directory (step 4). To install an older
   version, or to go back to such a previous version, run
   `deploy/upgrade.sh` on the host.
4. Everything the updater writes goes to `state/update-status/`, a
   root-owned (0755) directory the container mounts read-only at
   `/app/state/update-status`: output to `upgrade.log`, the outcome to
   `result.json`, and the rollback target from `state/.upgrade-previous`
   in `rollback.json`, which enables **Roll back to previous** in the UI.
   The container can write only `state/updates`, which a root process
   never writes into, so it cannot point a root write at a file of its
   choosing.

| Channel | Check | Install runs |
|---|---|---|
| `release` | latest GitHub release | `upgrade.sh --image <image repo>:<tag>` |
| `edge` | newest commit of the tracked branch whose CI run passed vs. the running build's SHA | `upgrade.sh --image <image repo>:sha-<12-char sha>` (built by CI at the end of every green push to `main`; a commit whose run failed has no image and is not offered) |
| `git` | `git fetch` of the tracked branch | `upgrade.sh --ref <branch>` (local `docker compose build`) |
| `disabled` | nothing | nothing (manual `upgrade.sh` only) |

`bootstrap.sh` installs the units, creates `state/updates/` (owned by the
container user) and `state/update-status/` (root, 0755), touches
`state/update-status/.agent-installed` (the UI disables **Install** without
it) and adds `PLEXUS_UPDATE_IMAGE_REPO=ghcr.io/rickeynet/plexus` to `.env`.
The updater only pulls images under that repository: change it there (and
the **Image repository** field in the UI) to use a mirror.

The service unit is sandboxed with `NoNewPrivileges`, `PrivateTmp`,
`ProtectSystem=full` (read-only `/usr`, `/boot`, `/etc`),
`ProtectHome=read-only` with `ReadWritePaths=` the install directory and
the install owner's home (git and `~/.docker`), and the kernel, clock,
cgroup, namespace and SUID restrictions. It still runs as root: it needs
`runuser` to switch to the install owner, and the Docker daemon (outside
the sandbox) does the image work.

**Upgrading an existing install.** Installs set up before the split into
`state/updates` and `state/update-status` keep working without action: the
app reads a status file from the old place until the new updater has run,
and the first update it runs creates `state/update-status/`, writes there
and removes the old status files from `state/updates/`. To get the hardened
unit and the read-only mount, re-run `sudo bash deploy/bootstrap.sh` (it
re-installs the units with the new options and creates
`state/update-status/` as root), then `docker compose up -d` so the
container picks up the new mount. If the install directory or the owner's
home is not where bootstrap assumed, check `ReadWritePaths=` in
`/etc/systemd/system/plexus-updater.service`.

```bash
systemctl status plexus-updater.path          # watcher active?
journalctl -u plexus-updater.service -n 50    # last runs
cat state/update-status/result.json           # last outcome
```

To turn in-app installs off, set the channel to **Disabled**, or on the
host run `sudo systemctl disable --now plexus-updater.path` and
`sudo rm -f state/update-status/.agent-installed state/updates/.agent-installed`. If the host rebooted mid-upgrade and
the UI is stuck on *running*, run `sudo systemctl start
plexus-updater.service`: it marks the interrupted request failed and
unblocks the UI.

### Isolated Ansible runs

`deploy/bootstrap.sh` builds the image Ansible runs start from
(`docker compose --profile environment build runner-environment`) and
installs `plexus-runner-broker.service`. The service listens on
`state/runner/broker.sock`, which the app container mounts read-only, and
starts one container per Ansible run. The app never gets the Docker socket.

- Status and log: `systemctl status plexus-runner-broker`,
  `journalctl -u plexus-runner-broker` (run names and outcomes only, never
  output).
- The service needs Linux, systemd, Docker and Python 3.10 or newer.
  [Offline bundles](#offline-ansible-environments) install it too. A registry
  image alone does not set it up.
- Optional host settings: create `state/runner-status/broker.conf` as root,
  one `name = value` per line, then `sudo systemctl restart plexus-runner-broker`
  between jobs. A restart interrupts live runs. `image` selects the local
  image, `socket_gid` is the app user's group (1000), and `runs_subnet`
  selects a free bridge subnet instead of Docker's automatic choice when the
  network is first created. Ordinary central runs use an open network
  separate from Compose; there is no target allowlist for those runs.
  [Assigned-poller jobs](#optional-job-channel) never use this bridge.
- Limits: `default_time_seconds = 3600`, `max_time_seconds = 86400`,
  `default_memory_mb = 1024`, `max_memory_mb = 2048`, `tmpfs_mb = 256`
  (split equally between `/runner` and `/tmp`), `pids = 512`, `cpus = 2`,
  `max_output_mb = 256` and `max_runs = 8`.
- Memory: each run may use up to its limit (1 GiB by default) beside the
  app and Postgres. Count jobs at once times that limit when you size the
  host.
- `sudo bash deploy/bootstrap.sh` sets `APP_ANSIBLE_ISOLATION=required` when
  creating a new `.env`. Existing installations keep their choice. With
  `auto` or no setting, if the service or its image is unavailable at launch,
  the playbook runs inside the app with access to its files and variables.
  A run already handed to the service is never retried in the app.
- For an earlier source install, run `sudo bash deploy/bootstrap.sh` once,
  then `docker compose up -d` so the app sees the socket folder. Check the
  job log for **Isolated run**. To disallow fallback, set
  `APP_ANSIBLE_ISOLATION=required` in `.env` and run `docker compose up -d`.

### Checking Ansible environments

**Settings > Ansible Environments > Check** needs the runner service with
check support. After updating its script, restart `plexus-runner-broker`
between jobs. The service checks Built-in and exact copies against the
configured Built-in image. A check runs without network access for at most
30 seconds and takes one runner slot. There is no in-server fallback.

After upgrading, restart `plexus-runner-broker` between jobs so it can
enforce checked image IDs. For Built-in and exact copies, Plexus verifies
the installed pins automatically when it has no matching check. A successful
probe can be reused for the same image ID and pins. The service resolves
the tag again at launch, compares IDs and runs by immutable ID. A stale image
with a compatible runner can still fail this check. If an upgrade left an
  old tag, run `docker compose --profile environment build runner-environment`
  on a source install or rerun the matching bundle installer offline. Use
  **Check** again, including on any copy with a failed check.

For different pins, provision an approved local runner image on each host.
It needs Python, Ansible, ansible-runner 2.4, the pinned packages and
collections, and must work read-only as user 1000 with `HOME=/tmp`. If the
image names user 1000 in `/etc/passwd`, its home there must be `/tmp` too.
Get its immutable ID with `docker image inspect --format '{{.Id}}' IMAGE`.
As root, add one line to `state/runner-status/broker.conf` using the
**Content digest** under **Pinned content** and the full image ID:

```text
check_image.<64 lowercase hex digits> = sha256:<64 lowercase hex digits>
```

`check_image` permits only a fixed offline check. To approve a trusted
image for running playbooks with device credentials, install the current
runner service and use this entry instead, on every runner host:

```text
run_image.<64 lowercase hex digits> = sha256:<64 lowercase hex digits>
```

Only root should be able to change this file. Restart the service between
jobs, then choose **Check** in **Settings > Ansible Environments**. The
run entry also permits the check and takes precedence over a check-only
entry for the same digest. The latest check must have passed for the exact
image ID approved on the host; a failed check, changed ID or missing entry
stops the run. Check again after changing the pins or image. Exact copies of
Built-in use its configured image without a separate entry. Custom environments
never fall back to running inside the server. Remove obsolete entries on the
host when no environment uses those pins.

### Offline Ansible environments

**Built-in.** Use the [air-gap installer](airgap/README.md) on the offline
Ubuntu VM. The bundle's `SHA256SUMS` covers `images/runner.tar` (the release's
Built-in and base images), the runner service, its systemd unit and the
transfer command. Check the archive checksum against a trusted copy before
unpacking. `sudo bash install.sh` installs missing Python, nftables and OpenSSL
packages from the bundle, loads the images locally and enables the service.
`--docker-only` stops before setting up the runner. No registry, package
mirror or signing key is needed for Built-in.

New installs set `APP_ANSIBLE_ISOLATION=required`. Updates preserve your
setting, including an unset value (`auto`), and `state/runner-status/broker.conf`.
Schedule updates between jobs: a changed service restarts. Check
`sudo systemctl status plexus-runner-broker` and choose **Settings > Ansible
Environments > Built-in > Check**. An image override in `broker.conf` takes
precedence over the bundled `plexus-environment/builtin:local`.

**Transfer a custom environment.** Run these commands as a host administrator
from the Plexus installation directory. Both hosts need the current running
Compose app and runner. The source needs an approved `run_image` as described
above, or a previously imported image. Saving pins does not build an image.
Use matching CPU architectures. No Docker access or signing key goes to the app.

1. Once on the **source**, create a signing key (OpenSSL 3). Reuse it for
   later exports. Keep the private key here, outside the installation.

   ```bash
   sudo install -d -m 0700 /etc/plexus
   sudo openssl genpkey -algorithm Ed25519 -out /etc/plexus/environment-signing.pem
   sudo chmod 0600 /etc/plexus/environment-signing.pem
   sudo openssl pkey -in /etc/plexus/environment-signing.pem -pubout -out environment-public.pem
   sudo sha256sum environment-public.pem
   ```

2. Carry **only the public key** to each destination. Compare its SHA-256
   with the source over a separate trusted channel before installing it.
   This key authorizes images that can receive job credentials. Install it
   once, independently of incoming environment files.

   ```bash
   sha256sum environment-public.pem
   sudo install -d -m 0700 /etc/plexus
   sudo install -m 0644 environment-public.pem /etc/plexus/environment-trusted.pem
   ```

3. On the source, use the current **name and version** from Settings.
   Export checks the image without a network connection and signs one file
   containing the pins, installed package and collection versions, source
   image ID, configuration digest, image hash and image data. Choose a fresh
   output path.

   ```bash
   sudo bash deploy/plexus-environment.sh export "Branch routers" 2 -o branch.plexus
   ```

4. Copy `branch.plexus` to the offline host. Import it there and on each
   standby that needs it, using the path to the transferred file:

   ```bash
   cd /opt/plexus
   sudo bash deploy/plexus-environment.sh import /media/transfer/branch.plexus
   ```

   A missing key, unsigned file, wrong signer, changed manifest or damaged
   image stops import before Docker loads anything. The only permitted tag
   is `plexus-environment/imported:<configuration digest without sha256:>`.
   Docker can assign different image IDs on different hosts. Import verifies
   the local image's configuration and ordered layer digests against the
   signed content, then records its **local ID** in the root-owned file
   `state/runner-status/imports/<content digest>`. Rerunning bootstrap
   preserves these approvals. No service restart is needed for an import.
   Rerun the same command after an interruption.

5. Refresh **Settings > Ansible Environments** and choose **Check** before
   using the environment. Matching pins reuse the local record; new pins
   start at local version 1. Import never edits a task's existing pins.
   If the name is taken by different pins, rename one environment first.
   A different approved image or a check-only policy for the digest blocks
   import. Review the existing approval before removing it. To revoke an
   imported approval, remove its digest file as root; explicit `broker.conf`
   entries take precedence and require a restart after changes.

### View Logs

See **Status & Monitoring** above. Quick reference:

```bash
docker compose logs -f plexus  # follow app logs
docker compose logs --tail 100 plexus  # last 100 lines, then exit
docker compose logs -f  # all services together
```

### Restart Services

```bash
# Restart app only (no downtime for DB)
docker compose restart plexus

# Restart everything
docker compose restart
```

### Stop and Start

```bash
# Stop all containers (data preserved)
docker compose down

# Start again
docker compose up -d
```

### Backups

A backup script is provided at `deploy/backup.sh`. It dumps PostgreSQL **and**
archives the `plexus-db` state volume, which holds `netcontrol.key` (the AES-256-GCM
key for stored device credentials) and `session.key`. **Losing
`netcontrol.key` permanently breaks decryption of every stored credential**
and of the raw `config.xml` of OPNsense config backups (their masked text
stays readable), so do not back up the database alone.

The same holds when a database moves between installs: a run from source
keeps the key in `netcontrol.key` at the repository root (or where
`APP_ENCRYPTION_KEY_FILE` points), Docker Compose keeps it in the
`plexus-db` volume. Move the key with the database, before the first start:

```bash
docker compose cp ./netcontrol.key plexus:/app/state/netcontrol.key  # the key the database was written with
docker compose exec -u root plexus sh -c 'chown plexus:plexus /app/state/netcontrol.key && chmod 600 /app/state/netcontrol.key'
docker compose restart plexus
```

Without it, jobs that use a stored credential are refused with `Failed to
decrypt credential`; enter the passwords again under **Settings >
Authentication** instead.

Run on demand:

```bash
bash deploy/backup.sh  # dump postgres + archive state volume to default location
# Override destination or retention:
BACKUP_DEST=/mnt/nas/plexus RETENTION_DAYS=60 bash deploy/backup.sh  # write to NAS, keep 60 days instead of 30
```

The dump and the archive are written for the user that runs the script only
(mode `0600`; a destination folder the script creates is `0700`), and earlier
backups in the folder are narrowed the same way. A job that copies them off
the host must run as that user.

Schedule nightly via cron:

```bash
sudo install -m 0644 deploy/plexus.cron /etc/cron.d/plexus  # install nightly backup as a system cron job
```

By default this writes `/var/backups/plexus/db-YYYYMMDD-HHMMSS.sql.gz` and
`state-YYYYMMDD-HHMMSS.tar.gz`, prunes files older than 30 days, and logs to
`/var/log/plexus-backup.log`. Push these files off-box (rsync, S3, etc.) - a
local-only backup will not survive a VM loss.

Manual ad-hoc dump (no state volume):

```bash
docker exec plexus-postgres pg_dump -U plexus plexus > backup_$(date +%Y%m%d).sql  # quick SQL-only dump (no state volume - incomplete on its own)
```

### Restore

```bash
# 1. Stop the app (leave postgres running)
docker compose stop plexus

# 2. Restore the database
gunzip -c /var/backups/plexus/db-YYYYMMDD-HHMMSS.sql.gz \
    | docker exec -i plexus-postgres psql -U plexus plexus

# 3. Restore the state volume (encryption + session keys).
#    Replace 'plexus' in the volume name with your compose project name.
docker run --rm \
    -v plexus_plexus-db:/dest \
    -v /var/backups/plexus:/src:ro \
    alpine sh -c 'cd /dest && tar xzf /src/state-YYYYMMDD-HHMMSS.tar.gz'

# 4. Start the app
docker compose start plexus
```

### Full Reset (wipes all data)

```bash
docker compose down -v  # stop containers and DELETE all volumes (data loss!)
docker compose up -d  # rebuild fresh stack from scratch
```

### Complete Uninstall (Ubuntu - wipes Docker, Plexus, and all data)

Use this when you want to test `deploy/bootstrap.sh` against a clean
Ubuntu box, or fully remove Plexus and Docker from a host. **Destructive
- removes containers, volumes, Docker engine, and the cloned repo.**

```bash
# 1. Stop and remove all Plexus containers + volumes
cd /opt/plexus 2>/dev/null && sudo docker compose down -v --remove-orphans || true

# 2. Wipe any remaining Docker state (containers, images, volumes, networks)
sudo docker system prune -a --volumes -f || true

# 3. Stop Docker and uninstall packages
sudo systemctl stop docker.socket docker.service || true
sudo apt-get purge -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo apt-get autoremove -y --purge

# 4. Remove Docker's data dir, apt repo, and GPG key
sudo rm -rf /var/lib/docker /var/lib/containerd /etc/docker
sudo rm -f /etc/apt/sources.list.d/docker.list /etc/apt/keyrings/docker.asc

# 5. Remove the update agent units and the cloned repo
sudo systemctl disable --now plexus-updater.path 2>/dev/null || true
sudo rm -f /etc/systemd/system/plexus-updater.path /etc/systemd/system/plexus-updater.service
sudo systemctl daemon-reload
sudo rm -rf /opt/plexus

# 6. Drop user from docker group (group itself stays - harmless)
sudo gpasswd -d "$USER" docker 2>/dev/null || true

# 7. Verify clean
command -v docker && echo "DOCKER STILL PRESENT" || echo "Docker removed."
ls /opt/plexus 2>/dev/null && echo "REPO STILL PRESENT" || echo "Repo removed."
```

After this, the box is back to a stock Ubuntu state. Re-run
`deploy/bootstrap.sh` (or the manual Steps 1–7) to deploy fresh.

## Troubleshooting

### Image build fails with `SSL routines::certificate verify failed`

```
Err:1 https://deb.debian.org/debian trixie InRelease
  SSL connection failed: error:0A000086:SSL routines::certificate verify failed
E: Unable to locate package libldap2-dev
```

The build host is behind a TLS-inspecting proxy (Cato, Zscaler, Netskope,
...) that re-signs outbound HTTPS with its own CA. The host trusts that CA,
the build containers do not, so `apt-get`, the Pyodide download from GitHub
and, depending on the proxy's rules, `npm ci` and `pip install` fail. Confirm
with:

```bash
docker run --rm python:3.14-slim sh -c \
  "echo | openssl s_client -connect deb.debian.org:443 2>/dev/null | openssl x509 -noout -issuer"
# issuer=CN=Cato-Networks-Server-...   <- a proxy CA instead of a public one
```

Export the proxy's root CA from the host's trust store as PEM and put it in
`deploy/build-ca/` as a `*.crt` file (see `deploy/build-ca/README.txt` for
the export commands), then rebuild. Every build stage trusts the
certificates in that directory; git ignores them, so they stay on the host.
The app in the image trusts them as well.

### The app reports that it does not trust a host's certificate

A floor plan image "not downloaded", an advisory feed check with "the
server's TLS certificate is not trusted", or a vendor API collection that
fails its certificate check: the same proxy re-signs what the running app
requests. Put its root CA in `certs/trusted-ca/` and restart the app; no
rebuild is needed. See [FIREWALL.md](FIREWALL.md), section 7d.

### `apt` sits on "Waiting for cache lock ... held by process NNNN (unattended-upgr)"

Not hung. A fresh Ubuntu starts `unattended-upgrades` a minute or two after
first boot and it holds the dpkg lock while it applies security updates,
which can take 10+ minutes on a new install. `bootstrap.sh` waits for it
automatically (up to 15 minutes). If you are running `apt` by hand, either
wait it out or stop the background run cleanly - never `kill -9` apt/dpkg:

```bash
sudo systemctl stop unattended-upgrades  # finishes the current package, then stops
sudo dpkg --configure -a                 # complete anything left half-configured
sudo apt upgrade
```

A full-screen pink dialog ("Pending kernel upgrade" / "Which services should
be restarted?") is `needrestart`, not an error - Tab to `<Ok>`, Enter.

### App won't start

```bash
# Check logs for errors
docker compose logs plexus | tail -50

# Check if postgres is healthy
docker compose ps postgres

# Manually test DB connection
docker exec plexus-app python -c "
import asyncio, routes.database as db
async def check():
    d = await db.get_db()
    print('DB OK')
    await d.close()
asyncio.run(check())
"
```

### Can't reach the web UI

```bash
# Check nginx is running
docker compose ps nginx

# Check cert files inside nginx container
docker exec plexus-nginx ls -la /etc/nginx/certs/

# Test directly bypassing nginx
curl http://localhost:8080/api/health
```

### `502 Bad Gateway` after an update

nginx answers `502` while the app container is being replaced; that ends
when the new app is healthy, a minute or two. An update through
`deploy/upgrade.sh` or the web UI checks this itself and puts the previous
version back when the app does not come up; so does the air-gapped
`install.sh`, which runs it. After an update done by hand
(`git pull && docker compose up -d --build`, `bootstrap.sh`) nothing
checks it:

```bash
# Is the app healthy? (STATUS column)
docker compose ps

# Healthy, and still 502: nginx holds the address of the old app container
docker compose restart nginx

# Not healthy: the reason is at the end of its log
docker compose logs --tail 60 plexus
```

See *Update methods compared* under *Update to Latest Code*.

### LDAP login not working

```bash
# Check app logs for LDAP errors
docker compose logs plexus | grep -i ldap

# Common issues:
# - Wrong bind DN format (must be full DN, not just username)
# - Service account doesn't have search permissions
# - Base DN doesn't match your AD structure
# - Port 636 requires "Use SSL" checked
# - Firewall blocking VM -> domain controller on port 389/636
# - Audit log shows login.adopt_refused "directory entry does not match the
#   bound entry": the login name now belongs to another directory entry
#   (docs/administration.md, External accounts). Same person, entry
#   created again: tick "Forget sign-in binding" in Edit User Account
# - Account was disabled by the directory check: audit log shows
#   user.directory_disabled. Its LDAP entry was not found, or is disabled,
#   in two checks in a row. Fix the entry, then clear "Account disabled"
#   in Edit User Account (docs/administration.md, LDAP accounts are re-checked)
```

### NetFlow not receiving data

```bash
# Check collector is started (must be enabled via API or UI after startup)
curl -k https://localhost/api/flows/status

# Start the collector if not running
curl -k -X POST https://localhost/api/admin/flows/start?port=2055

# Check UDP port is listening
ss -ulnp | grep 2055

# Verify switch can reach this VM on UDP 2055
# On the switch: show flow exporter PLEXUS-EXPORT statistics
```

## NetFlow network labels (optional)

Top Talkers can label public IPv4 and IPv6 addresses with their network
operator and autonomous system number (ASN). Plexus uses MaxMind's free
GeoLite2 ASN database locally; traffic IPs are never sent to MaxMind. This
identifies the network, not the website or app. No exporter changes are needed.

1. Create a free [MaxMind GeoLite account](https://www.maxmind.com/en/geolite2/signup)
   and create a license key for GeoIP Update.
2. From the repository root, create the private config file (do not put the
   key in `.env`, which is shared with the app):

   ```bash
   mkdir -p state/geoip
   touch state/geoip/GeoIP.conf
   chmod 600 state/geoip/GeoIP.conf
   nano state/geoip/GeoIP.conf
   ```

   Add these two lines with your own values:

   ```text
   AccountID YOUR_ACCOUNT_ID
   LicenseKey YOUR_LICENSE_KEY
   ```

3. Add `COMPOSE_PROFILES=geoip` to `.env` and run `docker compose up -d`.
   Check the first download with `docker compose logs geoipupdate`. The updater
   needs outbound HTTPS access to MaxMind and its download endpoints.

The updater checks immediately and then every 24 hours. It replaces the database
only after a download passes its integrity check. Plexus has read-only access to
the shared `plexus-geoip` volume and picks up a new copy within a minute on the
next Top Talkers query, without an app restart. A failed update leaves the last
good copy in use. Until the first successful download, IPs still show without
network labels.

**Non-Docker:** schedule [GeoIP Update](https://dev.maxmind.com/geoip/updating-databases/)
to maintain `GeoLite2-ASN.mmdb` and set `APP_FLOW_ASN_DB` to its absolute path.
Make sure the Plexus process can read it.

This product includes GeoLite Data created by MaxMind, available from
[www.maxmind.com](https://www.maxmind.com/).

## Persistent state (Docker)

The compose file mounts:

- `plexus-db` volume at `/app/state` - the AES-256-GCM key (`netcontrol.key`),
  the session signing key (`session.key`) and uploaded floor plans
  (`floor_plans/`). **Back this up.** Losing the key file means every stored
  credential is unrecoverable.
- `./software_images` (bind mount) at `/app/state/software_images` - uploaded
  software images.
- `./state/updates` (bind mount) at `/app/state/updates` - where the app
  queues in-app update requests (see *Update from the web UI*).
- `./state/update-status` (bind mount, read-only, root-owned) at
  `/app/state/update-status` - the host updater's result, log and rollback
  target.
- `./certs` (bind mount, read-only) at `/app/certs` - TLS certificates.
- `plexus-postgres` volume - the PostgreSQL data directory (the database
  itself).
- `plexus-geoip` volume at `/app/geoip` (read-only for Plexus) - the
  optional GeoLite2 ASN database, which can be downloaded again.

## Active and standby servers

Two Plexus servers can share one PostgreSQL database: an active one that
users and devices reach, and a standby that takes over when the active
stops. Nothing elects a leader. Both servers run every background loop,
and the monitoring loops claim their work in the database, so the standby
adds no second poll, alert, escalation or rollup:

| Loop | What it claims |
|---|---|
| Monitoring poll | Each due host, for its poll interval (less 10 seconds) |
| Fleet checks after a sweep (host down, not polled, remote poller offline) | Run by the server that claimed hosts in that sweep |
| Alert escalation, SLA rollups and evaluation, metric baselines, retention | One pass per interval |
| Metric rollups (hourly, daily, interface) and their retention | One pass per period |
| Synthetic probes, path tests, certificate scans, notification sends, vendor alert feeds, IPAM snapshots | Their own row or lease claims |

When the active stops, the standby claims each host at its next sweep
after the host's claim runs out: within one poll interval. There is no
switch to set.

**Set it up:**

1. **One database both reach.** Put PostgreSQL on its own server, or
   publish the active's compose Postgres on a private address only the
   standby can reach. Set the same `APP_DATABASE_URL` on both. Plexus does
   not replicate the database: back it up, or use your database's own
   replication, as for a single server.
2. **The same keys.** Copy `netcontrol.key` and `session.key` from the
   active's `/app/state` (see *Persistent state*) to the standby before its
   first start. Without the same encryption key the standby cannot read a
   stored credential; without the same session key every user signs in
   again after a switch.
3. **The same release.** Upgrade the active first (it runs the migrations),
   then the standby. Never run two releases on one database.
4. **One address for users and devices.** Put a load balancer or a moving
   virtual address in front of both, sending to the standby only when the
   active's `/api/health` fails. Point SNMP traps, syslog and flow exports
   at that address too: a receiver handles only what reaches its server.
5. **Files on disk.** Uploaded floor plans and software images are kept on
   each server's disk, not in the database: copy them to the standby, or
   mount the same storage on both.

**What a switch loses:** state kept in memory only. Consecutive-poll rule
streaks start again, the SSH part of the poll runs at the new server's
first sweep, and a poll the active had in flight is not stored.

**Not claimed yet:** the cloud sync loops (flow logs, traffic metrics and
discovery, see *Cloud Visibility*) and some collectors still run on both
servers. With cloud sync enabled, the standby pulls from the provider too.

## Cloud Visibility (AWS / Azure / GCP)

The Cloud Visibility feature (topology discovery, flow-log pulls, traffic
metrics) and the AWS layer of the topology map need the provider SDKs,
which are **not** in `requirements.txt`. The compose stack
(`bootstrap.sh`, `upgrade.sh`, the air-gap bundle) builds with
`INSTALL_CLOUD_SDKS=true` by default, so they are present there; set
`INSTALL_CLOUD_SDKS=false` in `.env` for a smaller image. The published
edge and release images are built with them. With the SDKs the image
installs `requirements-cloud-lock.txt` (hashed, `--require-hashes`: the base
requirements plus the SDKs, at the same versions as `requirements-lock.txt`
except where an SDK needs another); CI audits it with pip-audit and
publishes its SBOM as `sbom-cloud.cdx.json`. For a bare-metal install:

```bash
pip install --require-hashes -r requirements-cloud-lock.txt
# or a manual Docker build:
docker build --build-arg INSTALL_CLOUD_SDKS=true .
```

Without the SDKs, account validation reports `unavailable` and the pullers
return `<sdk>_not_installed`; nothing silently pretends to work.

## Pyodide runtime for the Topology HTML export

The Topology page's HTML export carries the path tracer, so the file traces
any two subnets or addresses offline (see
[docs/path-trace.md](../docs/path-trace.md#tracing-inside-the-html-export)).
It runs on [Pyodide](https://pyodide.org) (CPython compiled to WebAssembly),
which is vendored, not committed: `scripts/fetch_pyodide.py` downloads the
pinned release over HTTPS, checks its SHA-256 and extracts the files the
export needs into `netcontrol/static/vendor/pyodide/`, with the Pyodide
`LICENSE` (MPL-2.0) next to them. It uses the standard library only and does
nothing when the pinned version is already there.

- **Docker:** the image build runs it (build arg `INCLUDE_PYODIDE`, default
  `true`; `INCLUDE_PYODIDE=false` in `.env`, or
  `docker build --build-arg INCLUDE_PYODIDE=false .`, leaves it out). A vendor
  directory already in the build context with the pinned version is used as
  is.
- **From source:** run `python scripts/fetch_pyodide.py` once.
- **Air-gapped:** the target cannot download it. The air-gap bundle is built
  on a connected machine, so its image already carries the runtime; for a
  source install, run the script on a connected machine and copy
  `netcontrol/static/vendor/pyodide/` to the same path on the target (or
  anywhere, with `PLEXUS_PYODIDE_DIR` pointing to it).

Without the runtime, exports are made without the tracer: they carry only
the traces Plexus runs for the path open when the export is made, as before.
The tracer adds about 9 MB plus the compressed trace inputs to each export;
`engine=0` on `/api/topology/export.html` leaves it out. The inputs are the
complete collected configuration of every source on the map, so handle an
export like the collected data itself.

### Credentials

- Prefer **keyless auth**: on AWS use an instance profile or `role_arn`
  (+ optional `external_id`) in the account's auth config; on Azure,
  DefaultAzureCredential / managed identity is used when no client secret
  is provided; on GCP, Application Default Credentials are used when no
  service-account JSON is given. No secret at rest at all.
- Stored auth configs are AES-256-GCM encrypted and **write-only** — the
  API never returns them. Editing an account with a blank auth-config field
  keeps the stored credentials; pass `clear_auth_config: true` to wipe.
- Keep the encryption key (`APP_ENCRYPTION_KEY_FILE`) on a separate secret
  mount from the DB volume; co-locating them defeats at-rest encryption.
- Grant read-only IAM: AWS `ec2:Describe*`, `directconnect:Describe*`,
  `logs:StartQuery/GetQueryResults/StopQuery`, `cloudwatch:GetMetricData`,
  `sts:GetCallerIdentity`, plus, optionally, the read calls of the services
  whose endpoints the map lists (FSx, RDS, load balancers, EFS, ElastiCache,
  OpenSearch, MSK, Redshift; see the permissions table and minimal policy in
  `docs/aws-topology.md`); Azure `Reader` on the subscription +
  `Storage Blob Data Reader` on the NSG flow-log storage account +
  `Monitoring Reader`; GCP `roles/compute.networkViewer`,
  `roles/logging.viewer`, `roles/monitoring.viewer`.

### Scheduling and scale

All three sync loops (flow, traffic metrics, topology discovery) run
inside the single app process with no leader election. **Do not run
multiple replicas/workers** with cloud sync enabled — every replica would
pull and ingest independently. Config changes made via the API propagate
to the running loops in the same process only.

### Cost expectations

- Flow pulls use CloudWatch Logs Insights, billed per GB scanned per
  query. At the default 300s interval that is 288 queries/day/region —
  scope `log_group_name` narrowly and prefer longer intervals on busy log
  groups. (An S3-based flow-log path is not yet implemented; S3 delivery
  is roughly half the CloudWatch ingestion price if cost becomes an issue.)
- Traffic metrics use batched `GetMetricData` (up to 500 series per call),
  so API-call cost stays low even with hundreds of `resource_ids`.
- Topology discovery uses free describe/list APIs; the scheduled refresh
  (`PUT /api/cloud/discovery-sync/config`, default hourly when enabled)
  costs nothing on the provider side.
- Local growth is bounded: cloud flow records share the NetFlow 48h
  retention (pruned by the cloud loop itself) and cloud traffic metrics
  default to 7-day retention. See DATA_RETENTION.md.

## Process supervision (non-Docker)

When running directly from a venv on a server, supervise the process with
`systemd` so it restarts on crash. A minimal unit:

```ini
[Unit]
Description=Plexus Network Automation Hub
After=network.target

[Service]
Type=simple
User=plexus
WorkingDirectory=/opt/plexus
EnvironmentFile=/opt/plexus/.env
ExecStart=/opt/plexus/.venv/bin/python templates/run.py --host 0.0.0.0 --port 8080
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

The flow collector runs inside the same process - there's no separate
daemon to supervise.
