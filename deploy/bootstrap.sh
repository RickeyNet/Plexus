#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Bootstrap - fresh Ubuntu → running stack in one command
#
# Usage (run on a clean Ubuntu 24.04 / 26.04 box):
#   curl -fsSL https://raw.githubusercontent.com/RickeyNet/Plexus/main/deploy/bootstrap.sh | sudo bash
#
# Or after `git clone`:
#   sudo bash deploy/bootstrap.sh
#
# A new install leaves the static APP_API_TOKEN empty. To generate one
# (automation, federation peers), set PLEXUS_ENABLE_API_TOKEN=true:
#   curl -fsSL .../deploy/bootstrap.sh | sudo PLEXUS_ENABLE_API_TOKEN=true bash
#
# Idempotent - safe to re-run. Skips steps already done.
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

REPO_URL="${PLEXUS_REPO_URL:-https://github.com/RickeyNet/Plexus.git}"
INSTALL_DIR="${PLEXUS_INSTALL_DIR:-/opt/plexus}"
TARGET_USER="${SUDO_USER:-${USER}}"

if [[ "${EUID}" -ne 0 ]]; then
    echo "ERROR: must run as root (use sudo)" >&2
    exit 1
fi

if [[ "${TARGET_USER}" == "root" ]]; then
    echo "WARN: running as root user - docker group membership won't be added to a regular account."
fi

log() { printf '\n\033[1;36m[bootstrap]\033[0m %s\n' "$*"; }

# Non-interactive apt wrapper.
#   - DPkg::Lock::Timeout: on a fresh Ubuntu, unattended-upgrades starts a
#     minute or two after boot and holds the dpkg lock. Plain apt-get fails
#     instantly on a held lock; this makes it wait up to 15 minutes instead.
#   - NEEDRESTART_MODE=a: stop needrestart from popping its "which services
#     should be restarted?" dialog and blocking the script.
#   - force-confdef/confold: keep existing config files, never prompt.
apt_ni() {
    DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \
    apt-get -o DPkg::Lock::Timeout=900 \
            -o Dpkg::Options::=--force-confdef \
            -o Dpkg::Options::=--force-confold \
            -y "$@"
}

# ── 1. Refresh apt and apply pending security updates ─────────────────
if pgrep -f unattended-upgr >/dev/null; then
    log "unattended-upgrades is running - waiting for it to release the dpkg lock"
fi
log "Updating apt index and upgrading existing packages"
apt_ni update
apt_ni upgrade

# ── 2. Install prereqs (curl, git, ca-certs, ufw) ─────────────────────
log "Installing base prerequisites (git, curl, ca-certificates, ufw)"
apt_ni install ca-certificates curl git ufw

# ── 2b. Swap for small hosts ──────────────────────────────────────────
# The Vite frontend build inside `docker compose build` peaks near 2 GB.
# Cloud images ship with no swap, so a 3-4 GB box can OOM-kill the build.
# Add a 2 GB swapfile when RAM < 4 GB and no swap is configured yet.
# Plexus itself needs 8 GiB at the smallest size; see deploy/DEPLOYMENT.md, "Sizing the server".
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
SWAP_MB=$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo)
if (( MEM_MB < 4096 )) && (( SWAP_MB == 0 )) && [[ ! -f /swapfile ]]; then
    log "Host has ${MEM_MB} MB RAM and no swap - creating 2 GB /swapfile"
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# ── 3. Install Docker from Docker's official apt repo ─────────────────
if ! command -v docker >/dev/null 2>&1; then
    log "Installing Docker engine + compose v2 plugin"
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    CODENAME=$(. /etc/os-release && echo "${VERSION_CODENAME}")
    ARCH=$(dpkg --print-architecture)
    echo "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${CODENAME} stable" \
        > /etc/apt/sources.list.d/docker.list
    apt_ni update
    apt_ni install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    systemctl enable --now docker
else
    log "Docker already installed - skipping"
fi

# ── 4. Add invoking user to docker group ──────────────────────────────
if [[ "${TARGET_USER}" != "root" ]]; then
    if ! id -nG "${TARGET_USER}" | grep -qw docker; then
        log "Adding ${TARGET_USER} to docker group (effective on next login)"
        usermod -aG docker "${TARGET_USER}"
    fi
fi

# ── 5. Clone or update repo into INSTALL_DIR ──────────────────────────
mkdir -p "${INSTALL_DIR}"
# The broker only trusts root-owned imported approvals. Never give the
# checkout owner the runner policy directory, even briefly during a rerun.
(
    cd "${INSTALL_DIR}"
    find . -path ./state/runner-status -prune -o -exec chown -h "${TARGET_USER}:${TARGET_USER}" -- {} +
)
if [[ -d "${INSTALL_DIR}/.git" ]]; then
    log "Repo already cloned at ${INSTALL_DIR} - pulling latest"
    # Older upgrade.sh builds left the repo on a detached HEAD, where
    # `git pull` refuses to run. Re-attach to the remote default branch first.
    if ! sudo -u "${TARGET_USER}" git -C "${INSTALL_DIR}" symbolic-ref -q HEAD >/dev/null; then
        DEFAULT_BRANCH=$(sudo -u "${TARGET_USER}" git -C "${INSTALL_DIR}" symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null || echo "origin/main")
        DEFAULT_BRANCH="${DEFAULT_BRANCH#origin/}"
        log "HEAD is detached - checking out ${DEFAULT_BRANCH}"
        sudo -u "${TARGET_USER}" git -C "${INSTALL_DIR}" checkout "${DEFAULT_BRANCH}"
    fi
    sudo -u "${TARGET_USER}" git -C "${INSTALL_DIR}" pull --ff-only
else
    log "Cloning ${REPO_URL} into ${INSTALL_DIR}"
    sudo -u "${TARGET_USER}" git clone "${REPO_URL}" "${INSTALL_DIR}"
fi

cd "${INSTALL_DIR}"

# ── 6. Run setup.sh (generates .env + self-signed cert) ───────────────
log "Running setup.sh (generates .env and self-signed TLS cert)"
NEW_INSTALL=false
if [[ ! -f .env ]]; then NEW_INSTALL=true; fi
SETUP_ARGS=()
case "${PLEXUS_ENABLE_API_TOKEN:-}" in
    1|true|TRUE|True|yes|YES|on|ON) SETUP_ARGS+=(--with-api-token) ;;
esac
sudo -u "${TARGET_USER}" bash deploy/setup.sh ${SETUP_ARGS[@]+"${SETUP_ARGS[@]}"}

# ── 6b. Install the host updater (in-app "Install update") ────────────
# The app writes state/updates/request.json; a systemd path unit runs
# deploy/plexus-updater.sh (as root, which runs upgrade.sh as TARGET_USER).
# The container never gets the Docker socket.
log "Installing plexus-updater systemd units"
mkdir -p state/updates
chown "${TARGET_USER}:${TARGET_USER}" state
# Earlier `sudo bash deploy/upgrade.sh` runs may have left root-owned backups.
if [[ -d state/backups ]]; then chown -R "${TARGET_USER}:${TARGET_USER}" state/backups; fi
if [[ -f state/.upgrade-previous ]]; then chown "${TARGET_USER}:${TARGET_USER}" state/.upgrade-previous; fi
# uid 1000 is the in-container `plexus` user (Dockerfile); it writes
# request.json here. The entrypoint re-applies this on every start.
chown 1000:1000 state/updates
# The updater (root) writes result.json, upgrade.log and rollback.json
# only into this root-owned directory, which the container mounts
# read-only. Never into state/updates, which the container can write.
if [[ -L state/update-status ]]; then rm -f state/update-status; fi
install -d -m 0755 -o root -g root state/update-status
chown root:root state/update-status
chmod 0755 state/update-status
# Home of the install owner: the updater unit lets git and docker write
# there (~/.docker) under ProtectHome=read-only.
OWNER_HOME="$(getent passwd "${TARGET_USER}" | cut -d: -f6)"
OWNER_HOME="${OWNER_HOME:-/root}"

# Image repo the updater accepts for --image upgrades (same env_set idiom
# as upgrade.sh: only add the key when it is missing).
if ! grep -qE '^PLEXUS_UPDATE_IMAGE_REPO=' .env 2>/dev/null; then
    printf '%s=%s\n' PLEXUS_UPDATE_IMAGE_REPO ghcr.io/rickeynet/plexus >> .env
fi

if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    for unit in plexus-updater.service plexus-updater.path; do
        sed -e "s|@INSTALL_DIR@|${INSTALL_DIR}|g" -e "s|@OWNER_HOME@|${OWNER_HOME}|g" \
            "deploy/systemd/${unit}" > "/etc/systemd/system/${unit}.tmp"
        chmod 0644 "/etc/systemd/system/${unit}.tmp"
        mv -f "/etc/systemd/system/${unit}.tmp" "/etc/systemd/system/${unit}"
    done
    systemctl daemon-reload
    systemctl enable --now plexus-updater.path
    bash deploy/plexus-updater.sh --sync-rollback
    touch state/update-status/.agent-installed
else
    log "systemd not available - skipping plexus-updater (in-app Install stays disabled)"
fi

# ── 6c. Install the runner service (isolated Ansible runs) ────────────
# An Ansible task runs in a container of its own, started by this host
# service; the app only holds its socket (state/runner, mounted read-only).
# Without it Ansible tasks keep running inside the app (APP_ANSIBLE_ISOLATION).
log "Installing plexus-runner-broker systemd unit"
if $NEW_INSTALL; then
    # Existing installs keep their setting, or auto when it was absent.
    printf '\nAPP_ANSIBLE_ISOLATION=required\n' >> .env
fi
install -d -m 0755 -o root -g root state/runner
install -d -m 0755 -o root -g root state/runner-status
if [[ -f state/runner-status/broker.conf ]]; then
    chown root:root state/runner-status/broker.conf
fi
if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] && command -v python3 >/dev/null 2>&1; then
    log "Building the Ansible run image (docker compose --profile environment build)"
    if ! sudo -u "${TARGET_USER}" docker compose --profile environment build runner-environment; then
        log "The Ansible run image did not build - isolated runs need a built image (run this script again)"
    fi
    sed -e "s|@INSTALL_DIR@|${INSTALL_DIR}|g" \
        deploy/systemd/plexus-runner-broker.service > /etc/systemd/system/plexus-runner-broker.service.tmp
    chmod 0644 /etc/systemd/system/plexus-runner-broker.service.tmp
    mv -f /etc/systemd/system/plexus-runner-broker.service.tmp /etc/systemd/system/plexus-runner-broker.service
    systemctl daemon-reload
    systemctl enable plexus-runner-broker.service
    systemctl restart plexus-runner-broker.service
else
    log "systemd or python3 not available - skipping plexus-runner-broker (isolated runs unavailable)"
fi

# ── 7. Start the stack ────────────────────────────────────────────────
# If the app container dies, compose only says "dependency failed to start".
# Dump the evidence (exit code, OOM flag, app log) so the operator does not
# have to go digging - and does not need docker-group access to do it.
diagnose_failure() {
    echo "" >&2
    echo "════════════════════════════════════════════════════════════════" >&2
    echo "  Plexus stack failed to start. Diagnostics:" >&2
    echo "════════════════════════════════════════════════════════════════" >&2
    docker compose ps -a 2>&1 >&2 || true
    local exit_code oom
    exit_code=$(docker inspect --format '{{.State.ExitCode}}' plexus-app 2>/dev/null || echo "?")
    oom=$(docker inspect --format '{{.State.OOMKilled}}' plexus-app 2>/dev/null || echo "?")
    echo "" >&2
    echo "  plexus-app exit code: ${exit_code}   OOM-killed: ${oom}" >&2
    echo "  host memory: $(awk '/MemTotal/ {printf "%d MB", $2/1024}' /proc/meminfo), swap: $(awk '/SwapTotal/ {printf "%d MB", $2/1024}' /proc/meminfo)" >&2
    if [[ "${oom}" == "true" ]]; then
        echo "  -> The kernel killed the app for running out of memory. This host is too" >&2
        echo "     small or swap is missing. Plexus needs 8 GiB for up to 100 polled devices" >&2
        echo "     and more for larger networks: see deploy/DEPLOYMENT.md, \"Sizing the server\"." >&2
    fi
    echo "" >&2
    echo "  Last 60 lines of the app log:" >&2
    echo "  ──────────────────────────────────────────────────────────────" >&2
    docker compose logs --no-color --tail 60 plexus 2>&1 | sed 's/^/  /' >&2 || true
    echo "  ──────────────────────────────────────────────────────────────" >&2
    echo "  Full log:  sudo docker compose -f ${INSTALL_DIR}/docker-compose.yml logs plexus" >&2
    echo "  Retry:     sudo bash ${INSTALL_DIR}/deploy/bootstrap.sh" >&2
    exit 1
}

log "Starting Plexus stack (docker compose up -d)"
if ! sudo -u "${TARGET_USER}" docker compose up -d --build; then
    diagnose_failure
fi

# `up -d` returns as soon as containers are created; make sure the app
# actually reaches healthy before declaring success (start_period is 60s).
log "Waiting for plexus-app to report healthy"
for _ in $(seq 1 40); do
    status=$(docker inspect --format '{{.State.Health.Status}}' plexus-app 2>/dev/null || echo "missing")
    running=$(docker inspect --format '{{.State.Running}}' plexus-app 2>/dev/null || echo "false")
    if [[ "${status}" == "healthy" ]]; then break; fi
    if [[ "${running}" != "true" ]]; then diagnose_failure; fi
    sleep 3
done
[[ "${status}" == "healthy" ]] || diagnose_failure

# ── 8. Open firewall (only if ufw is enabled) ─────────────────────────
if ufw status | grep -q "Status: active"; then
    log "Opening firewall ports (443, 80, 2055/udp, 6343/udp, 162/udp, 1514/udp, 1514/tcp, 6514/tcp)"
    ufw allow 443/tcp >/dev/null
    ufw allow 80/tcp >/dev/null
    ufw allow 2055/udp >/dev/null
    ufw allow 6343/udp >/dev/null
    ufw allow 162/udp >/dev/null
    ufw allow 1514/udp >/dev/null
    ufw allow 1514/tcp >/dev/null
    ufw allow 6514/tcp >/dev/null
else
    log "ufw is inactive - skipping firewall rules. Enable with: sudo ufw enable"
fi

# ── 9. Final status ───────────────────────────────────────────────────
log "Stack status:"
sudo -u "${TARGET_USER}" docker compose ps

IP=$(hostname -I | awk '{print $1}')
# First-login password: PLEXUS_INITIAL_ADMIN_PASSWORD in .env, else netcontrol.
ADMIN_PW="$(grep -m1 '^PLEXUS_INITIAL_ADMIN_PASSWORD=' .env 2>/dev/null | cut -d= -f2- || true)"
ADMIN_PW="${ADMIN_PW:-netcontrol}"
cat <<EOF

═══════════════════════════════════════════════════
  Plexus is up.

  Browse to:  https://${IP}
  Login:      admin / ${ADMIN_PW}
              You will be forced to change it at first login.

  Useful commands (run as ${TARGET_USER}). Your current shell does not yet
  have the docker group - log out and back in first, or prefix with sudo:
    cd ${INSTALL_DIR}
    docker compose ps             # status
    docker compose logs -f plexus # tail app logs
    docker compose restart        # restart all
    bash deploy/upgrade.sh        # update to latest (snapshots DB, supports --rollback)
═══════════════════════════════════════════════════
EOF
