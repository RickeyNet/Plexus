# Plexus Air-Gapped Deployment

End-to-end recipe for deploying Plexus on an offline Ubuntu 26.04 amd64 VM.
You build a self-contained bundle on a machine **with** internet access, copy
it to the VM, and run one installer script.

## Prerequisites

**On the online machine** (Linux/macOS/WSL2 with Docker Desktop or Engine):
- Docker 24+ with `buildx` enabled (default on modern Docker)
- ~3 GB free disk for the bundle
- Network access to Docker Hub, `download.docker.com`, and `packages.mozilla.org`

**On the offline VM:**
- Ubuntu 26.04 amd64
- 2 vCPU / 4 GB RAM / 40 GB disk minimum
- `sudo` access
- A way to receive ~1 GB of files (USB, SCP from a jump host, hypervisor shared folder, etc.)

> **First time installing on a fresh VM?** Do the network/RDP/AD prep in
> [VM_SETUP.md](VM_SETUP.md) first - static IP, hostname, SSH, time sync,
> XFCE+xrdp for RDP, and AD domain join. The `desktop-debs/` directory in
> this bundle has all the `.deb`s those steps need.

## Step 1 - Build the bundle (online machine)

From the repo root:

```bash
bash deploy/airgap/bundle.sh
```

This produces `plexus-airgap.tar.gz` (~800 MB – 1.2 GB) in the repo root. It
contains:

```
plexus-airgap-bundle/
├── images/
│   ├── plexus.tar          # Plexus app image (built from this repo)
│   ├── postgres.tar        # the postgres image docker-compose.yml pins
│   └── nginx.tar           # the nginx image docker-compose.yml pins
├── debs/
│   ├── *.deb               # Docker Engine + compose plugin and what they
│   │                       # need (resolute/amd64)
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
│   └── deploy/             # nginx.conf, setup.sh, backup.sh, plexus.cron
├── install.sh              # one-shot Plexus installer (Docker + compose stack)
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

Copy `plexus-airgap.tar.gz` to the VM by whatever offline channel you have
(USB stick, SCP from a jump host, VMware/Hyper-V shared folder, etc.). Drop it
in the user's home directory or `/tmp`.

## Step 3 - Install on the VM

```bash
tar -xzf plexus-airgap.tar.gz
cd plexus-airgap-bundle
sudo bash install.sh
```

The installer:

1. Installs Docker Engine + compose plugin from the bundled `.deb`s (skips if
   Docker is already present). apt reads `debs/` as a local repository and
   nothing else, so it installs only what the VM lacks, in dependency order.
   `sudo bash install.sh --docker-only` stops after this step, to prepare a
   VM that gets Plexus later.
2. Loads the `plexus`, `postgres` and `nginx` images via `docker load`.
3. Stages the compose project into `/opt/plexus`.
4. Runs `deploy/setup.sh` to generate `.env` (random DB password;
   `APP_API_TOKEN` stays empty unless you run the installer as
   `sudo PLEXUS_ENABLE_API_TOKEN=true bash install.sh`, see
   [deploy/DEPLOYMENT.md](../DEPLOYMENT.md#server-api-token))
   and a self-signed TLS cert from the VM's hostname, then pins
   `PLEXUS_IMAGE=plexus:airgap` in `.env` so compose uses the loaded image
   instead of trying to build (no internet, can't reach Docker Hub).
   It also sets `COMPOSE_FILE=docker-compose.yml:docker-compose.airgap.yml`
   in `.env` (see below), and `PLEXUS_UPDATE_CHANNEL=disabled` unless `.env`
   names a channel: the VM cannot reach GitHub, so Settings > System starts
   with update checks off.
5. `docker compose up -d --wait` to start `plexus`, `postgres`, and `nginx`
   and wait until they are healthy (`PLEXUS_HEALTHCHECK_TIMEOUT`, default 300
   seconds), then checks that nginx reaches the app. When either fails it
   prints the end of the log and exits with an error.
6. Schedules the nightly backup (`/etc/cron.d/plexus`, see Backups) unless
   that file exists already or `PLEXUS_INSTALL_BACKUP_CRON=false` is set.
7. Opens firewall ports if `ufw` is active, and prints the version it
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
You're offline, so updates mean: rebuild the bundle on the online machine,
transfer the new `plexus-airgap.tar.gz`, extract, and re-run
`sudo bash install.sh`. The installer is idempotent - it will re-load the
images and `docker compose up -d` (compose recreates containers whose image
changed and leaves state volumes intact).

The app container is replaced by every new bundle. Postgres and nginx keep
running unless the bundle brings another image or other settings for them.
`install.sh` waits for the new version to be healthy and reachable through
nginx and fails loudly when it is not, but it takes no database snapshot and
puts nothing back, so run `/opt/plexus/deploy/backup.sh` before it. When the bundle changed `deploy/nginx.conf`, or the UI answers
`502` although the app is healthy:

```bash
cd /opt/plexus
docker compose up -d --force-recreate nginx
```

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

### `docker compose up -d` tries to pull images
That means `PLEXUS_IMAGE=plexus:airgap` is missing from `/opt/plexus/.env`
(the pin step in `install.sh` didn't fire). Add the line, confirm
`docker images` lists `plexus:airgap`, then re-run `docker compose up -d`.

### Bundle build fails on `buildx --load`
Older Docker installs don't have buildx by default. Either upgrade Docker on
the online machine, or replace the `docker buildx build` line in `bundle.sh`
with `docker build`.
