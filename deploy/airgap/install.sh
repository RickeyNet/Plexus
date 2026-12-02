#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Air-Gapped VM Installer
# Run on the offline Ubuntu VM after extracting plexus-airgap.tar.gz.
# Must be run with sudo (apt + systemctl + docker daemon).
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

# --docker-only: install Docker Engine from the bundle and stop (a VM that
# is prepared now and gets Plexus later; CI checks the packages this way).
DOCKER_ONLY=false
case "${1:-}" in
    "") ;;
    --docker-only) DOCKER_ONLY=true ;;
    *) echo "Usage: sudo bash install.sh [--docker-only]" >&2; exit 2 ;;
esac

if [ "$EUID" -ne 0 ]; then
    echo "Run as root: sudo bash install.sh"
    exit 1
fi

BUNDLE_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="${INSTALL_DIR:-/opt/plexus}"
DOCKER_PACKAGES=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)

echo "═══════════════════════════════════════════════════"
echo "  Plexus Air-Gap Installer"
echo "  Bundle:    $BUNDLE_DIR"
echo "  Install:   $INSTALL_DIR"
echo "═══════════════════════════════════════════════════"

# Install Docker Engine from debs/, which bundle.sh indexed as a local apt
# repository. apt sees only that repository (no Ubuntu mirror, no network)
# and the packages already installed: it takes from debs/ only what this
# host lacks, in dependency order.
install_docker() {
    # A fresh Ubuntu runs unattended-upgrades shortly after boot (even
    # offline it starts, then times out), and apt errors out at once while
    # that holds the lock. Wait for it rather than fail.
    local waited=0
    while command -v fuser >/dev/null 2>&1 && fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do
        if (( waited == 0 )); then echo "  dpkg lock held (unattended-upgrades?) - waiting..."; fi
        sleep 5; waited=$((waited + 5))
        if (( waited >= 900 )); then echo "ERROR: dpkg lock still held after 15 min" >&2; exit 1; fi
    done
    if [ ! -f "$BUNDLE_DIR/debs/Packages" ]; then
        echo "ERROR: $BUNDLE_DIR/debs has no package index; build the bundle again with this bundle.sh" >&2
        exit 1
    fi
    # A copy under a path without spaces (apt's file: URI), read as root
    # (apt's sandbox user cannot enter a root-only temporary directory).
    local apt_dir
    apt_dir="$(mktemp -d)"
    mkdir -p "$apt_dir/lists/partial" "$apt_dir/parts"
    cp -r "$BUNDLE_DIR/debs" "$apt_dir/repo"
    echo "deb [trusted=yes] file:$apt_dir/repo ./" > "$apt_dir/sources.list"
    local apt_opts=(
        -o "Dir::Etc::SourceList=$apt_dir/sources.list"
        -o "Dir::Etc::SourceParts=$apt_dir/parts"
        -o "Dir::State::Lists=$apt_dir/lists"
        -o "APT::Sandbox::User=root"
    )
    apt-get "${apt_opts[@]}" update
    if ! DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \
        apt-get "${apt_opts[@]}" install -y "${DOCKER_PACKAGES[@]}"; then
        rm -rf "$apt_dir"
        echo "" >&2
        echo "ERROR: the packages in debs/ do not cover what this host needs (above)." >&2
        echo "  Build the bundle with UBUNTU_CODENAME set to this host's release" >&2
        echo "  ($(. /etc/os-release && echo "${VERSION_CODENAME:-unknown}")), or add the missing .debs to debs/" >&2
        echo "  and index them again (apt-ftparchive packages . > Packages)." >&2
        exit 1
    fi
    rm -rf "$apt_dir"
    # A container (the CI check) has no systemd to start services with.
    if [ -d /run/systemd/system ]; then
        systemctl enable --now docker
    fi
}

# ── 1. Install Docker from local .debs ───────────────────────────────
if ! command -v docker >/dev/null 2>&1; then
    echo ""
    echo "[1/5] Installing Docker from the bundle's packages..."
    install_docker
else
    echo "[1/5] Docker already installed: $(docker --version)"
fi
if $DOCKER_ONLY; then
    docker --version
    docker compose version
    exit 0
fi

# ── 2. Load images ───────────────────────────────────────────────────
echo ""
echo "[2/5] Loading container images..."
for tar in "$BUNDLE_DIR"/images/*.tar; do
    echo "  - $tar"
    docker load -i "$tar"
done
docker images | head -20

# ── 3. Stage repo into INSTALL_DIR ───────────────────────────────────
echo ""
echo "[3/5] Staging compose project at $INSTALL_DIR..."
mkdir -p "$INSTALL_DIR"
cp -r "$BUNDLE_DIR"/repo/. "$INSTALL_DIR"/

# ── 4. Run setup.sh (generates .env + self-signed cert) ──────────────
# APP_API_TOKEN stays empty unless PLEXUS_ENABLE_API_TOKEN=true is set
# (sudo PLEXUS_ENABLE_API_TOKEN=true bash install.sh); setup.sh reads it.
echo ""
echo "[4/5] Running deploy/setup.sh..."
cd "$INSTALL_DIR"
bash deploy/setup.sh

# Pin compose to the locally-loaded image instead of trying to build.
# docker-compose.yml reads `image: ${PLEXUS_IMAGE:-plexus-app:local}`, so
# setting PLEXUS_IMAGE in .env is enough - compose only builds when the
# named image is absent. Must run after setup.sh, which only writes .env
# when the file does not exist yet.
set_env() {
    if grep -q "^$1=" .env; then
        sed -i "s|^$1=.*|$1=$2|" .env
    else
        printf '%s=%s\n' "$1" "$2" >> .env
    fi
}
set_env PLEXUS_IMAGE plexus:airgap
echo "  Pinned plexus service to image: plexus:airgap (PLEXUS_IMAGE in .env)"
# docker-compose.yml names postgres and nginx by digest, which a loaded tar
# does not carry; the bundle's override names the loaded tags instead.
# Compose reads COMPOSE_FILE from .env, so plain `docker compose` uses both.
if [ -f docker-compose.airgap.yml ]; then
    set_env COMPOSE_FILE docker-compose.yml:docker-compose.airgap.yml
    echo "  Using the loaded postgres/nginx images (COMPOSE_FILE in .env)"
fi
# Nothing to check for updates offline: start with the channel disabled
# (netcontrol/routes/admin_updates.py). A value the operator set stays; an
# empty one (copied from .env.example) counts as none.
if ! grep -q '^PLEXUS_UPDATE_CHANNEL=.' .env; then
    set_env PLEXUS_UPDATE_CHANNEL disabled
    echo "  Update checks disabled (PLEXUS_UPDATE_CHANNEL in .env)"
fi

# ── 5. Bring the stack up ────────────────────────────────────────────
echo ""
echo "[5/5] Starting compose stack..."
# --wait: return once every service runs and the app and the database
# answer their health checks (docker-compose.yml), or fail.
HEALTH_TIMEOUT="${PLEXUS_HEALTHCHECK_TIMEOUT:-300}"
if ! docker compose up -d --wait --wait-timeout "$HEALTH_TIMEOUT"; then
    docker compose ps -a || true
    echo ""
    echo "The end of the app's log:"
    docker compose logs --tail 60 plexus || true
    echo ""
    echo "ERROR: the stack did not become healthy within ${HEALTH_TIMEOUT}s." >&2
    echo "  Look at: cd $INSTALL_DIR && docker compose logs plexus postgres nginx" >&2
    exit 1
fi
docker compose ps

# One request to the app through nginx, from the app container (it has
# Python; this host may have no curl). Over the compose network, so the
# published ports do not matter; the certificate is for the host name, not
# for "nginx", so it is not checked. deploy/upgrade.sh runs the same probe.
PROXY_PROBE="import ssl, urllib.request; urllib.request.urlopen('https://nginx/api/health', timeout=4, context=ssl._create_unverified_context())"
proxied=false
for _ in $(seq 1 20); do
    if docker exec plexus-app python -c "$PROXY_PROBE" >/dev/null 2>&1; then
        proxied=true
        break
    fi
    sleep 3
done
if ! $proxied; then
    docker compose logs --tail 40 nginx || true
    echo "ERROR: the app is healthy but nginx does not reach it." >&2
    echo "  Look at: cd $INSTALL_DIR && docker compose logs nginx" >&2
    exit 1
fi
echo "  The app answers through nginx."

# Nightly database and state backup (deploy/backup.sh). An existing cron
# file stays as the operator left it. PLEXUS_INSTALL_BACKUP_CRON=false skips.
if [ "${PLEXUS_INSTALL_BACKUP_CRON:-true}" = "true" ] && [ -d /etc/cron.d ] && [ ! -e /etc/cron.d/plexus ]; then
    sed "s|cd /opt/plexus |cd $INSTALL_DIR |" deploy/plexus.cron > /etc/cron.d/plexus
    chmod 0644 /etc/cron.d/plexus
    echo "  Nightly backup scheduled (/etc/cron.d/plexus, deploy/backup.sh)"
fi

# Open firewall if ufw is active (silently skip otherwise)
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    echo ""
    echo "Opening firewall ports (ufw is active)..."
    ufw allow 443/tcp  || true
    ufw allow 80/tcp   || true
    ufw allow 2055/udp || true
    ufw allow 6343/udp || true
    ufw allow 162/udp  || true
    ufw allow 1514/udp || true
    ufw allow 1514/tcp || true
    ufw allow 6514/tcp || true
fi

VM_HOST="$(hostname -f 2>/dev/null || hostname -I | awk '{print $1}')"
# First-login password: PLEXUS_INITIAL_ADMIN_PASSWORD in .env, else netcontrol.
ADMIN_PW="$(grep -m1 '^PLEXUS_INITIAL_ADMIN_PASSWORD=' .env 2>/dev/null | cut -d= -f2- || true)"
ADMIN_PW="${ADMIN_PW:-netcontrol}"
VERSION="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' plexus:airgap 2>/dev/null \
    | sed -n 's/^PLEXUS_VERSION=//p' | head -n1 || true)"

# Run compose from $INSTALL_DIR and without -f, so COMPOSE_FILE in .env
# (the override with the loaded images) applies.
echo ""
echo "═══════════════════════════════════════════════════"
echo "  Done. Plexus ${VERSION:-(version not stamped)} is running."
echo "  Browse to: https://$VM_HOST"
echo ""
echo "  - First login: admin / $ADMIN_PW"
echo "    You will be forced to change it at first login."
echo "  - Settings: edit $INSTALL_DIR/.env, then apply them with"
echo "      cd $INSTALL_DIR && sudo docker compose up -d"
echo "  - Logs:    cd $INSTALL_DIR && sudo docker compose logs -f plexus"
echo "  - Stop:    cd $INSTALL_DIR && sudo docker compose down"
echo "═══════════════════════════════════════════════════"
