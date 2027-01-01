# Plexus Air-Gapped Deployment

End-to-end recipe for deploying Plexus on an offline Ubuntu 26.04 amd64 VM.
You build a self-contained bundle on a machine **with** internet access, copy
it to the VM, and run one installer script.

## Prerequisites

**On the online machine** (Linux/macOS/WSL2 with Docker Desktop or Engine):
- Docker 24+ with `buildx` enabled (default on modern Docker)
- Space for the app, runner and supporting images plus the unpacked and compressed bundle
- Network access to Docker Hub, `download.docker.com`, and `packages.mozilla.org`

**On the offline VM:**
- Ubuntu 26.04 amd64
- 2 vCPU / 8 GiB RAM / 40 GiB disk for up to 100 polled devices (worked out, not measured). Larger networks need more; see [Sizing the server](../DEPLOYMENT.md#sizing-the-server)
- `sudo` access
- A way to receive the archive (USB, SCP from a jump host, hypervisor shared folder, etc.)

> **First time installing on a fresh VM?** Do the network/RDP/AD prep in
> [VM_SETUP.md](VM_SETUP.md) first - static IP, hostname, SSH, time sync,
> XFCE+xrdp for RDP, and AD domain join. The `desktop-debs/` directory in
> this bundle has all the `.deb`s those steps need.

## Step 1 - Build the bundle (online machine)

From the repo root:

```bash
bash deploy/airgap/bundle.sh
```

This produces `plexus-airgap.tar.gz` in the repo root,
and `plexus-airgap.tar.gz.sha256` next to it. Each release also has a
bundle ready to download: `plexus-airgap-vX.Y.Z-amd64.tar.gz` and its
`.sha256` among the release's files. That one is built without the desktop
packages (`desktop-debs/` is empty, see `INCLUDE_DESKTOP_DEBS` below). The
archive contains:

```
plexus-airgap-bundle/
├── images/
│   ├── plexus.tar          # Plexus app image (built from this repo)
│   ├── runner.tar          # Built-in Ansible environment and its base
│   ├── postgres.tar        # the postgres image docker-compose.yml pins
│   └── nginx.tar           # the nginx image docker-compose.yml pins
├── debs/
│   ├── *.deb               # Docker Engine, compose, Python, nftables,
│   │                       # OpenSSL and dependencies (resolute/amd64)
│   └── Packages, Release   # index: install.sh uses debs/ as a local apt
│                           # repository
├── desktop-debs/
│   └── *.deb               # XFCE + xrdp + AD-join (realmd/sssd/adcli) +
│                           # chrony + openssh-server + ufw + firefox
│                           # (real deb from Mozilla apt repo, not the
│                           # snap transitional stub in the Ubuntu archive).
│                           # Used by VM_SETUP.md, NOT installed automatically.
│                           # Empty when built with INCLUDE_DESKTOP_DEBS=false.
├── repo/
│   ├── docker-compose.yml
│   ├── .env.example
│   ├── docker-compose.airgap.yml   # the loaded postgres/nginx tags
│   └── deploy/             # nginx.conf, setup.sh, backup.sh, plexus.cron,
│                           # upgrade.sh, runner, unit and environment tools
├── BUNDLE_INFO             # version, commit, platform, Ubuntu release
├── SHA256SUMS              # checksum of every file; install.sh checks them
├── install.sh              # installs Plexus, or updates it (Docker + stack)
├── VM_SETUP.md             # network, RDP, AD-join walkthrough - do this first
└── README.md               # this file (Plexus install)
```

### Overrides

You can override any of these via env vars before running `bundle.sh`:

| Variable             | Default              | Notes                                              |
|----------------------|----------------------|----------------------------------------------------|
| `OUT_DIR`            | `./plexus-airgap-bundle` | Where to assemble the bundle              |
| `PLATFORM`           | `linux/amd64`        | Target platform for built/pulled images            |
| `UBUNTU_CODENAME`    | `resolute`           | Apt suite for Docker repo. Set to `noble` for 24.04, `jammy` for 22.04, `questing` for 25.10. |
| `APT_BASE_IMAGE`     | `ubuntu:$UBUNTU_CODENAME` | Base image used to download `.deb`s. Override only if `ubuntu:resolute` isn't on Docker Hub yet - fall back to `ubuntu:noble` and accept the libc-version mismatch risk. |
| `PLEXUS_IMAGE_TAG`   | `plexus:airgap`      | Image tag for the built app                        |
| `PLEXUS_VERSION`     | from the commit      | Version the app reports (Settings > System, `/api/version`). Default: the release tag on `HEAD` without its `v`, otherwise the version in `netcontrol/version.py` with the commit as build metadata (`1.1.0+airgap.<12 characters>`) |
| `PLEXUS_GIT_SHA`     | `git rev-parse HEAD` | Commit the app reports |
| `INCLUDE_DESKTOP_DEBS` | `true`             | Download the XFCE/xrdp/AD-join packages of VM_SETUP.md. `false` for a VM that is already set up |
| `ARCHIVE`            | `./plexus-airgap.tar.gz` | Where to write the archive                     |
| `INSTALL_CLOUD_SDKS` | `true`               | Bake boto3/azure/google SDKs into the image (needed for cloud accounts and the AWS topology layer; the target can't pip install later). `false` for a smaller bundle. |
| `INCLUDE_PYODIDE`    | `true`               | Vendor the Pyodide runtime (`scripts/fetch_pyodide.py`, MPL-2.0) so Topology HTML exports trace paths offline; the target can't download it later. `false` leaves it out. |

## Step 2 - Transfer to the VM

Copy `plexus-airgap.tar.gz` and `plexus-airgap.tar.gz.sha256` to the VM by
whatever offline channel you have (USB stick, SCP from a jump host,
VMware/Hyper-V shared folder, etc.). Drop them in the user's home directory
or `/tmp`, and check the copy:

```bash
sha256sum -c plexus-airgap.tar.gz.sha256
```

## Step 3 - Install on the VM

```bash
tar -xzf plexus-airgap.tar.gz
cd plexus-airgap-bundle
sudo bash install.sh
```

The installer:

1. Checks the bundle before it changes anything: every file against
   `SHA256SUMS` (a copy damaged on the way stops here, not halfway through),
   and that the bundle's platform is this VM's CPU architecture.
2. Installs Docker Engine + compose plugin from the bundled `.deb`s (skips if
   Docker is already present). apt reads `debs/` as a local repository and
   nothing else, so it installs only what the VM lacks, in dependency order.
   `sudo bash install.sh --docker-only` stops after this step, to prepare a
   VM that gets Plexus later.
3. Runs the bundle's `deploy/upgrade.sh --bundle` (the same script as every
   later update, see Updates). On a first install it:
   - loads the app, Ansible runner and base, postgres and nginx images (`docker load`);
   - copies the compose project into `/opt/plexus`;
   - runs `deploy/setup.sh` to generate `.env` (random DB password;
     `APP_API_TOKEN` stays empty unless you run the installer as
     `sudo PLEXUS_ENABLE_API_TOKEN=true bash install.sh`, see
     [deploy/DEPLOYMENT.md](../DEPLOYMENT.md#server-api-token)) and a
     self-signed TLS cert from the VM's hostname;
   - sets `PLEXUS_IMAGE=plexus:airgap` in `.env`, so compose uses the
     loaded image instead of trying to build (no internet, can't reach
     Docker Hub), `COMPOSE_FILE=docker-compose.yml:docker-compose.airgap.yml`
     (see below), and `PLEXUS_UPDATE_CHANNEL=disabled` unless `.env` names a
     channel: the VM cannot reach GitHub, so Settings > System starts with
     update checks off;
   - starts `plexus`, `postgres` and `nginx` (`docker compose up -d`) and
     waits until the app answers, directly and through nginx
     (`PLEXUS_HEALTHCHECK_TIMEOUT`, default 300 seconds). When it does not,
     it prints the end of the app's log and exits with an error.
4. Enables `plexus-runner-broker.service` for isolated Ansible runs. A new
   `.env` requires isolation. Python, nftables and OpenSSL come from `debs/`
   if missing, even on a VM with Docker already installed.
5. Schedules the nightly backup (`/etc/cron.d/plexus`, see Backups) unless
   that file exists already or `PLEXUS_INSTALL_BACKUP_CRON=false` is set.
6. Opens firewall ports if `ufw` is active, and prints the version it
   installed.

**Pinned images offline.** `docker-compose.yml` names `postgres` and `nginx`
by tag and digest (`name:tag@sha256:...`). An image loaded from a tar has no
registry digest, so on the offline VM that reference would make compose try
to pull and fail. `bundle.sh` therefore pulls each image by its pinned digest
on the online machine, saves it under its plain tag, and writes
`repo/docker-compose.airgap.yml`, an override that names the same images by
that tag. The installer adds the override through `COMPOSE_FILE` in `.env`,
so every `docker compose` command run in `/opt/plexus` uses it. A command
that passes `-f docker-compose.yml` on its own skips the override; that is
fine for `logs`, `ps` and `down`, but run `up` without `-f`.

## Step 4 - First login

Browse to `https://<vm-ip-or-hostname>`, click through the self-signed
certificate warning, and log in as **`admin`** / **`netcontrol`**. You'll be
forced to change the password immediately.

To use a different first password, set `PLEXUS_INITIAL_ADMIN_PASSWORD` in
`/opt/plexus/.env` before the first start. It is consumed once on the very
first boot; `PLEXUS_INITIAL_ADMIN_USERNAME` overrides the `admin` username.

If the admin password is ever lost, set `PLEXUS_FORCE_ADMIN_PASSWORD_RESET=true`
in `.env`, restart once, log in with the bootstrap password, change it, then
remove the flag. The reset fires only once per arming: if the flag is left in
`.env`, later restarts log a warning and leave the account alone. To reset
again, remove the flag, restart, then set it to `true` again.

## Common follow-ups

### Ansible environments

Check **Built-in** in **Settings > Ansible Environments**. For other
environments, a host administrator signs an export on the source and runs
`sudo bash deploy/plexus-environment.sh import /media/transfer/branch.plexus`
from the installed project. Install the trusted public key separately first.
See [Offline Ansible environments](../DEPLOYMENT.md#offline-ansible-environments)
or `repo/deploy/DEPLOYMENT.md` in the extracted bundle. Import rejects
unsigned or changed files. Run **Check** after import.

### Use your own TLS cert
The self-signed cert lives at `/opt/plexus/certs/{cert,key}.pem` (bind-mounted
into the nginx container). To swap in a CA-signed cert, see the "Using Your
Own TLS Certificate" section in `deploy/DEPLOYMENT.md`.

### Edit configuration
```bash
sudo nano /opt/plexus/.env
cd /opt/plexus && sudo docker compose up -d
```

`up -d` recreates the containers whose settings changed; `restart` would
not read `.env` again. Run it in `/opt/plexus` and without `-f`, so the
override with the loaded images applies.

The most common edit: set `APP_CORS_ORIGINS=https://your.vm.hostname` so
browser requests with credentials work correctly.

### Updates
Rebuild the bundle on the online machine (or download the one of the
release), transfer it with its `.sha256`, extract it next to the old one,
and run its installer:

```bash
sha256sum -c plexus-airgap.tar.gz.sha256
tar -xzf plexus-airgap.tar.gz
cd plexus-airgap-bundle
sudo bash install.sh
```

When Plexus runs in `/opt/plexus` already, the installer updates it with
`deploy/upgrade.sh --bundle`:

1. Snapshots the database (`/opt/plexus/state/backups/upgrades/db-*.sql.gz`,
   the last 10 kept).
2. Records what runs now: the ids of the app, Ansible, postgres and nginx images
   (loading the bundle moves their tags) and a copy of each host file the
   bundle replaces (`state/.upgrade-previous`,
   `state/.upgrade-previous-files.tar`).
3. Loads the bundle's images, copies its host files (`docker-compose.yml`,
   the override, `deploy/`) and starts the stack. Compose replaces the app
   container; postgres and nginx keep running unless the bundle brings
   another image or other settings for them, and nginx is recreated when
   `deploy/nginx.conf` changed. `.env` keeps your settings. Update between
   jobs because a changed runner service restarts after the app is healthy.
4. Waits until the app answers, directly and through nginx. When the new
   version does not come up, it puts the previous one back (images, host
   files) and exits with code 3.
5. Once the new version is up, removes older app images left without a
   tag by earlier updates (about 1 GB each). The running image and the one
   `--rollback` goes back to stay.

`sudo bash install.sh --skip-backup` updates without the snapshot, and
`--no-auto-rollback` leaves a failed update as it is. To go back to the
previous version later:

```bash
cd /opt/plexus && sudo bash deploy/upgrade.sh --rollback
```

That restores the images and the host files, not the database. If the new
version already changed the schema, add `--restore-db`: the snapshot of
that update goes back before the previous version starts (the database it
replaces is kept as `plexus_before_restore`). Details in
[DEPLOYMENT.md](../DEPLOYMENT.md), "Update to Latest Code".

The other update methods and what each of them checks:
[DEPLOYMENT.md](../DEPLOYMENT.md), "Update methods compared".

### Backups
`/opt/plexus/deploy/backup.sh` dumps Postgres and tars the state volume
(which holds `netcontrol.key` - losing it permanently breaks decryption of
stored device credentials). `install.sh` schedules it nightly at 02:15
(`/etc/cron.d/plexus`, from `deploy/plexus.cron`; log in
`/var/log/plexus-backup.log`). Point `BACKUP_DEST` at a share off the VM.

## Troubleshooting

### apt reports unmet dependencies while installing Docker
The bundle was built for another Ubuntu release than the VM runs. Re-run
`bundle.sh` with `UBUNTU_CODENAME` set to the VM's release
(`. /etc/os-release; echo $VERSION_CODENAME`), or add the missing `.deb`s
to `debs/`, index them again (`apt-ftparchive packages . > Packages` in
`debs/`, on a machine with `apt-utils`) and re-run `install.sh`.

### The installer says the files of the bundle are damaged
A file differs from `SHA256SUMS`: the copy broke on the way, or a file was
edited after the build. Copy the archive again and check it with its
`.sha256` file before extracting. A file you meant to change (a `.deb` you
added) needs the bundle built again.

### `docker compose up -d` tries to pull images
That means `PLEXUS_IMAGE=plexus:airgap` is missing from `/opt/plexus/.env`
(the installer sets it). Add the line, confirm
`docker images` lists `plexus:airgap`, then re-run `docker compose up -d`.

### Bundle build fails on `buildx --load`
Older Docker installs don't have buildx by default. Either upgrade Docker on
the online machine, or replace the `docker buildx build` line in `bundle.sh`
with `docker build`.
