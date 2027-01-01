#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Air-Gapped VM Installer
# Run on the offline Ubuntu VM after extracting plexus-airgap.tar.gz.
# Must be run with sudo (apt + systemctl + docker daemon).
#
# The first run installs Plexus. A run with a newer bundle on a host where
# Plexus runs updates it: database snapshot first, and the previous version
# back when the new one does not come up (exit code 3). Both are
# deploy/upgrade.sh --bundle, from this bundle.
#
#   sudo bash install.sh                     # install, or update
#   sudo bash install.sh --docker-only       # Docker Engine only
#   sudo bash install.sh --skip-backup       # update without the snapshot
#   sudo bash install.sh --no-auto-rollback  # leave a failed update as it is
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

# --docker-only: install Docker Engine from the bundle and stop (a VM that
# is prepared now and gets Plexus later; CI checks the packages this way).
DOCKER_ONLY=false
UPGRADE_ARGS=()
for arg in "$@"; do
    case "$arg" in
        --docker-only) DOCKER_ONLY=true ;;
        --skip-backup|--no-auto-rollback) UPGRADE_ARGS+=("$arg") ;;
        *) echo "Usage: sudo bash install.sh [--docker-only | --skip-backup | --no-auto-rollback]" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo bash install.sh"
    exit 1
fi

BUNDLE_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="${INSTALL_DIR:-/opt/plexus}"
DOCKER_PACKAGES=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)

# What bundle.sh wrote about this bundle.
bundle_info() {
    { sed -n "s/^$1=//p" "$BUNDLE_DIR/BUNDLE_INFO" 2>/dev/null || true; } | head -n1
}
BUNDLE_VERSION="$(bundle_info PLEXUS_VERSION)"
BUNDLE_PLATFORM="$(bundle_info PLATFORM)"
BUNDLE_CODENAME="$(bundle_info UBUNTU_CODENAME)"
RUNNER_IMAGE="$(bundle_info RUNNER_IMAGE)"

echo "═══════════════════════════════════════════════════"
echo "  Plexus Air-Gap Installer"
echo "  Version:   ${BUNDLE_VERSION:-unknown}"
echo "  Bundle:    $BUNDLE_DIR"
echo "  Install:   $INSTALL_DIR"
echo "═══════════════════════════════════════════════════"

# ── Pre-flight ───────────────────────────────────────────────────────
# Everything that would stop the install halfway is checked before
# anything changes on this host.
if [ ! -f "$BUNDLE_DIR/BUNDLE_INFO" ] || [ ! -f "$BUNDLE_DIR/SHA256SUMS" ]; then
    echo "ERROR: $BUNDLE_DIR has no BUNDLE_INFO or SHA256SUMS: not a complete bundle of this bundle.sh" >&2
    exit 1
fi
# The images and the packages are for one CPU architecture.
host_arch="$(dpkg --print-architecture 2>/dev/null || uname -m)"
case "$host_arch" in
    x86_64) host_arch=amd64 ;;
    aarch64) host_arch=arm64 ;;
esac
if [ -n "$BUNDLE_PLATFORM" ] && [ "${BUNDLE_PLATFORM#linux/}" != "$host_arch" ]; then
    echo "ERROR: the bundle is for $BUNDLE_PLATFORM, this host is $host_arch. Build it with PLATFORM=linux/$host_arch" >&2
    exit 1
fi
# A copy that broke on the way (USB stick, partial transfer) fails here,
# not in the middle of docker load.
echo ""
echo "Checking the bundle's files (SHA256SUMS)..."
if ! (cd "$BUNDLE_DIR" && sha256sum --quiet -c SHA256SUMS); then
    echo "ERROR: files of the bundle are damaged or were changed (above). Copy the archive again" >&2
    echo "  and compare it with its .sha256 file (sha256sum -c plexus-airgap*.tar.gz.sha256)." >&2
    exit 1
fi
host_codename="$(. /etc/os-release 2>/dev/null && echo "${VERSION_CODENAME:-}" || true)"
if ! command -v docker >/dev/null 2>&1 && [ -n "$BUNDLE_CODENAME" ] && [ -n "$host_codename" ] \
    && [ "$BUNDLE_CODENAME" != "$host_codename" ]; then
    echo "WARN: the Docker packages are for Ubuntu $BUNDLE_CODENAME, this host is $host_codename;" \
        "apt may find them incomplete (build with UBUNTU_CODENAME=$host_codename)."
fi

# Install Docker Engine from debs/, which bundle.sh indexed as a local apt
# repository. apt sees only that repository (no Ubuntu mirror, no network)
# and the packages already installed: it takes from debs/ only what this
# host lacks, in dependency order.
install_packages() {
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
        apt-get "${apt_opts[@]}" install -y "$@"; then
        rm -rf "$apt_dir"
        echo "" >&2
        echo "ERROR: the packages in debs/ do not cover what this host needs (above)." >&2
        echo "  Build the bundle with UBUNTU_CODENAME set to this host's release" >&2
        echo "  ($(. /etc/os-release && echo "${VERSION_CODENAME:-unknown}")), or add the missing .debs to debs/" >&2
        echo "  and index them again (apt-ftparchive packages . > Packages)." >&2
        exit 1
    fi
    rm -rf "$apt_dir"
}

# ── 1. Install Docker from local .debs ───────────────────────────────
if [ -n "$RUNNER_IMAGE" ] && ! $DOCKER_ONLY; then
    if ! command -v systemctl >/dev/null || [ ! -d /run/systemd/system ]; then
        echo "ERROR: the Ansible runner needs a host running systemd" >&2
        exit 1
    fi
    missing=()
    command -v python3 >/dev/null || missing+=(python3)
    command -v nft >/dev/null || missing+=(nftables)
    command -v openssl >/dev/null || missing+=(openssl)
    if (( ${#missing[@]} )); then install_packages "${missing[@]}"; fi
    if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
        || ! nft --version || ! openssl version; then
        echo "ERROR: the Ansible runner requires Python 3.10+, nft and OpenSSL" >&2
        exit 1
    fi
fi
if ! command -v docker >/dev/null 2>&1; then
    echo ""
    echo "[1/3] Installing Docker from the bundle's packages..."
    install_packages "${DOCKER_PACKAGES[@]}"
    # A container (the CI check) has no systemd to start services with.
    if [ -d /run/systemd/system ]; then
        systemctl enable --now docker
    fi
else
    echo "[1/3] Docker already installed: $(docker --version)"
fi
if $DOCKER_ONLY; then
    docker --version
    docker compose version
    exit 0
fi

# ── 2. Install or update Plexus ──────────────────────────────────────
# deploy/upgrade.sh of this bundle: it loads the images, copies the host
# files (docker-compose.yml, the airgap override, deploy/), sets
# PLEXUS_IMAGE, COMPOSE_FILE and PLEXUS_UPDATE_CHANNEL=disabled in .env,
# starts the stack and waits until the app answers, directly and through
# nginx. An update snapshots the database first and puts the previous
# version back when the new one does not come up.
# A first install runs deploy/setup.sh, which makes .env: APP_API_TOKEN
# stays empty unless PLEXUS_ENABLE_API_TOKEN=true is set
# (sudo PLEXUS_ENABLE_API_TOKEN=true bash install.sh); setup.sh reads it.
mkdir -p "$INSTALL_DIR"
FIRST_INSTALL=false
if [ -f "$INSTALL_DIR/.env" ] && docker inspect plexus-app >/dev/null 2>&1; then
    echo ""
    echo "[2/3] Plexus runs in $INSTALL_DIR: updating it to ${BUNDLE_VERSION:-this bundle}..."
else
    echo ""
    echo "[2/3] Installing Plexus in $INSTALL_DIR..."
    UPGRADE_ARGS+=(--install)
    FIRST_INSTALL=true
fi
# The checksums were checked above; the first start (migrations) on a small
# VM can take a few minutes.
rc=0
PLEXUS_BUNDLE_VERIFIED=1 PLEXUS_HEALTHCHECK_TIMEOUT="${PLEXUS_HEALTHCHECK_TIMEOUT:-300}" \
    bash "$BUNDLE_DIR/repo/deploy/upgrade.sh" --bundle "$BUNDLE_DIR" --project-dir "$INSTALL_DIR" \
    "${UPGRADE_ARGS[@]}" || rc=$?
if [ "$rc" -ne 0 ]; then
    echo "" >&2
    if [ "$rc" -eq 3 ]; then
        echo "ERROR: ${BUNDLE_VERSION:-the new version} did not come up; the previous version runs again (above)." >&2
    else
        echo "ERROR: the install did not finish (above)." >&2
    fi
    echo "  Look at: cd $INSTALL_DIR && sudo docker compose logs plexus postgres nginx" >&2
    exit "$rc"
fi
cd "$INSTALL_DIR"

# ── 3. Backups and firewall ──────────────────────────────────────────
echo ""
echo "[3/3] Backups and firewall..."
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
# Run compose from $INSTALL_DIR and without -f, so COMPOSE_FILE in .env
# (the override with the loaded images) applies.
echo ""
echo "═══════════════════════════════════════════════════"
echo "  Done. Plexus ${BUNDLE_VERSION:-(version unknown)} is running."
echo "  Browse to: https://$VM_HOST"
echo ""
if $FIRST_INSTALL; then
    echo "  - First login: admin / $ADMIN_PW"
    echo "    You will be forced to change it at first login."
fi
echo "  - Settings: edit $INSTALL_DIR/.env, then apply them with"
echo "      cd $INSTALL_DIR && sudo docker compose up -d"
echo "  - Logs:    cd $INSTALL_DIR && sudo docker compose logs -f plexus"
echo "  - Stop:    cd $INSTALL_DIR && sudo docker compose down"
echo "  - Update:  unpack a newer bundle and run its install.sh again"
echo "═══════════════════════════════════════════════════"
