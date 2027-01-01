#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Air-Gapped Bundle Builder
# Run on a machine WITH internet access. Produces plexus-airgap.tar.gz
# that you transfer to the offline Ubuntu VM.
#
# Requirements on this online machine:
#   - Docker (running) with buildx enabled by default
#   - apt + dpkg (or run inside a temporary Ubuntu 26.04 amd64 container,
#     see DOCS section at the bottom of this file)
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

# Resolve repo root (this script lives in deploy/airgap/)
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT"

OUT_DIR="${OUT_DIR:-$REPO_ROOT/plexus-airgap-bundle}"
PLATFORM="${PLATFORM:-linux/amd64}"
UBUNTU_CODENAME="${UBUNTU_CODENAME:-resolute}"   # 26.04 LTS suite
PLEXUS_IMAGE_TAG="${PLEXUS_IMAGE_TAG:-plexus:airgap}"
RUNNER_IMAGE=plexus-environment/builtin:local
RUNNER_BASE=plexus-environment/base:local
# Bake the cloud SDKs in: the target has no PyPI access, so this is the only
# chance to install them. Set to false for a smaller bundle.
INSTALL_CLOUD_SDKS="${INSTALL_CLOUD_SDKS:-true}"
# Vendor the Pyodide runtime the Topology HTML export embeds: the target
# cannot download it. Set to false to leave it out.
INCLUDE_PYODIDE="${INCLUDE_PYODIDE:-true}"
# The XFCE/xrdp/AD-join packages VM_SETUP.md uses. false leaves desktop-debs/
# empty: a VM that is already set up, or a CI run, does not need them.
INCLUDE_DESKTOP_DEBS="${INCLUDE_DESKTOP_DEBS:-true}"
ARCHIVE="${ARCHIVE:-$REPO_ROOT/plexus-airgap.tar.gz}"
# The version the app reports (Settings > System, /api/version) and the
# commit it was built from. From a release tag: that version. Otherwise the
# version of netcontrol/version.py with the commit as build metadata, as the
# edge image of CI does it.
PLEXUS_GIT_SHA="${PLEXUS_GIT_SHA:-$(git rev-parse HEAD 2>/dev/null || true)}"
if [ -z "${PLEXUS_VERSION:-}" ]; then
    release_tag="$(git describe --tags --exact-match --match 'v[0-9]*' HEAD 2>/dev/null || true)"
    base_version="$(sed -n 's/^_FALLBACK_VERSION = "\(.*\)"$/\1/p' netcontrol/version.py)"
    if [ -n "$release_tag" ]; then
        PLEXUS_VERSION="${release_tag#v}"
    elif [ -n "$PLEXUS_GIT_SHA" ]; then
        PLEXUS_VERSION="${base_version}+airgap.${PLEXUS_GIT_SHA:0:12}"
    else
        PLEXUS_VERSION="$base_version"
    fi
fi
# The postgres and nginx images default to the digest-pinned references in
# docker-compose.yml (name:tag@sha256:...), so the bundle ships exactly what
# an online install would pull.
compose_image() {
    sed -n "/^  $1:/,/^  [a-z]/s/^    image: *//p" docker-compose.yml | head -n1
}
POSTGRES_IMAGE="${POSTGRES_IMAGE:-$(compose_image postgres)}"
NGINX_IMAGE="${NGINX_IMAGE:-$(compose_image nginx)}"
if [ -z "$POSTGRES_IMAGE" ] || [ -z "$NGINX_IMAGE" ]; then
    echo "ERROR: could not read the postgres/nginx image from docker-compose.yml" >&2
    exit 1
fi
# A loaded tar has no registry digest, so on the offline host a reference
# with @sha256 would make compose try to pull. The images are saved under
# their plain tag instead, and docker-compose.airgap.yml (written in step 6)
# points compose at that tag. The digest was checked here, at pull time.
POSTGRES_TAG="${POSTGRES_IMAGE%@*}"
NGINX_TAG="${NGINX_IMAGE%@*}"

echo "═══════════════════════════════════════════════════"
echo "  Plexus Air-Gap Bundle Builder"
echo "  Version:   $PLEXUS_VERSION${PLEXUS_GIT_SHA:+ (${PLEXUS_GIT_SHA:0:12})}"
echo "  Output:    $OUT_DIR"
echo "  Platform:  $PLATFORM"
echo "  Ubuntu:    $UBUNTU_CODENAME (apt suite name for Docker repo)"
echo "═══════════════════════════════════════════════════"

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"/{images,debs,desktop-debs,repo,repo/deploy}

# ── 1. Build the Plexus image for linux/amd64 ────────────────────────
echo ""
echo "[1/6] Building Plexus image ($PLEXUS_IMAGE_TAG) for $PLATFORM..."
# --load requires a single-platform build with the docker driver.
docker buildx build --platform "$PLATFORM" --load -t "$PLEXUS_IMAGE_TAG" \
    --build-arg "INSTALL_CLOUD_SDKS=$INSTALL_CLOUD_SDKS" \
    --build-arg "INCLUDE_PYODIDE=$INCLUDE_PYODIDE" \
    --build-arg "PLEXUS_VERSION=$PLEXUS_VERSION" \
    --build-arg "PLEXUS_GIT_SHA=$PLEXUS_GIT_SHA" .

echo "Building the Ansible base and Built-in environment for $PLATFORM..."
docker buildx build --platform "$PLATFORM" --load -f deploy/runner/Dockerfile \
    --target base -t "$RUNNER_BASE" .
docker buildx build --platform "$PLATFORM" --load -f deploy/runner/Dockerfile \
    --build-arg "PLEXUS_VERSION=$PLEXUS_VERSION" -t "$RUNNER_IMAGE" .

# ── 2. Pull supporting images for the target platform ────────────────
echo ""
echo "[2/6] Pulling $POSTGRES_IMAGE and $NGINX_IMAGE for $PLATFORM..."
docker pull --platform "$PLATFORM" "$POSTGRES_IMAGE"
docker pull --platform "$PLATFORM" "$NGINX_IMAGE"
docker tag "$POSTGRES_IMAGE" "$POSTGRES_TAG"
docker tag "$NGINX_IMAGE" "$NGINX_TAG"

# ── 3. Save all images as tar files ──────────────────────────────────
echo ""
echo "[3/6] Saving images to tar files..."
docker save -o "$OUT_DIR/images/plexus.tar"   "$PLEXUS_IMAGE_TAG"
# Save the shared layers only once.
docker save -o "$OUT_DIR/images/runner.tar"   "$RUNNER_IMAGE" "$RUNNER_BASE"
docker save -o "$OUT_DIR/images/postgres.tar" "$POSTGRES_TAG"
docker save -o "$OUT_DIR/images/nginx.tar"    "$NGINX_TAG"
ls -lh "$OUT_DIR/images/"

# ── 4. Download Docker Engine .deb packages ──────────────────────────
# We download to a scratch dir using a throwaway Ubuntu container so the
# host's apt state isn't mutated. Bind-mount the output dir for results.
echo ""
echo "[4/6] Downloading Docker Engine .deb packages (Ubuntu $UBUNTU_CODENAME, amd64)..."
# Run apt download inside an Ubuntu image whose codename matches the target VM,
# so transitive Ubuntu-archive deps (libc6, libseccomp2, etc.) are the right
# versions for resolute. Default base = ubuntu:$UBUNTU_CODENAME.
APT_BASE_IMAGE="${APT_BASE_IMAGE:-ubuntu:$UBUNTU_CODENAME}"
echo "         Using apt base image: $APT_BASE_IMAGE"
docker run --rm --platform "$PLATFORM" \
    -v "$OUT_DIR/debs":/out \
    "$APT_BASE_IMAGE" bash -c '
        set -euo pipefail
        export DEBIAN_FRONTEND=noninteractive
        apt-get update
        # Include dependencies before curl/gnupg install some of them here.
        apt-get install -y --download-only python3 nftables openssl
        cp /var/cache/apt/archives/*.deb /out/
        apt-get install -y --no-install-recommends ca-certificates curl gnupg
        install -m 0755 -d /etc/apt/keyrings
        curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
            | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
        chmod a+r /etc/apt/keyrings/docker.gpg
        echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.gpg] \
            https://download.docker.com/linux/ubuntu '"$UBUNTU_CODENAME"' stable" \
            > /etc/apt/sources.list.d/docker.list
        apt-get update
        cd /out
        # Use download-only so we get the .deb files without installing.
        apt-get install -y --download-only \
            docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
        cp /var/cache/apt/archives/*.deb /out/
        # Index them as a local apt repository. install.sh lets apt take
        # from it what the VM lacks, in dependency order; dpkg -i on the
        # whole set fails on pre-dependencies and would replace packages
        # the VM already has (systemd, for one, which this image lacks).
        apt-get install -y --no-install-recommends apt-utils
        apt-ftparchive packages . > Packages
        apt-ftparchive release . > Release
        echo "Downloaded debs:"
        ls -lh /out
    '

# ── 5. Download desktop (XFCE) + xrdp + AD-join .deb packages ────────
# Operator-driven: the air-gap installer does NOT auto-install these. They sit
# in desktop-debs/ for the operator to run `apt install` against per VM_SETUP.md.
echo ""
if [ "$INCLUDE_DESKTOP_DEBS" != "true" ]; then
    echo "[5/6] Skipping the desktop .deb packages (INCLUDE_DESKTOP_DEBS=$INCLUDE_DESKTOP_DEBS)"
else
    echo "[5/6] Downloading desktop (XFCE) + xrdp + AD-join .deb packages..."
    docker run --rm --platform "$PLATFORM" \
        -v "$OUT_DIR/desktop-debs":/out \
        "$APT_BASE_IMAGE" bash -c '
            set -euo pipefail
            export DEBIAN_FRONTEND=noninteractive
            apt-get update
            apt-get install -y --no-install-recommends ca-certificates curl
            # Ubuntu archive "firefox" is a transitional stub that runs
            # "snap install firefox" at install time - useless offline. Pull the
            # real deb from Mozilla apt repo instead, pinned above the stub
            # (the stub carries epoch 1, so it outranks Mozilla without a pin).
            install -d -m 0755 /etc/apt/keyrings
            curl -fsSL https://packages.mozilla.org/apt/repo-signing-key.gpg \
                -o /etc/apt/keyrings/packages.mozilla.org.asc
            echo "deb [signed-by=/etc/apt/keyrings/packages.mozilla.org.asc] \
                https://packages.mozilla.org/apt mozilla main" \
                > /etc/apt/sources.list.d/mozilla.list
            printf "Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n" \
                > /etc/apt/preferences.d/mozilla
            apt-get update
            cd /out
            apt-get install -y --download-only \
                xfce4 xfce4-goodies \
                xrdp xorgxrdp \
                firefox \
                dbus-x11 \
                openssh-server \
                chrony \
                realmd sssd sssd-tools adcli \
                oddjob oddjob-mkhomedir \
                packagekit samba-common-bin krb5-user \
                ufw
            cp /var/cache/apt/archives/*.deb /out/
            echo "Downloaded $(ls /out | wc -l) desktop/AD .debs"
        '
fi

# ── 6. Stage repo files needed at runtime ────────────────────────────
echo ""
echo "[6/6] Staging repo files..."
cp docker-compose.yml      "$OUT_DIR/repo/"
# install.sh adds this override through COMPOSE_FILE in .env.
cat > "$OUT_DIR/repo/docker-compose.airgap.yml" <<EOF
# Generated by deploy/airgap/bundle.sh. The images below were loaded from
# images/*.tar, which carry no registry digest, so they are named by tag.
# bundle.sh pulled them as:
#   $POSTGRES_IMAGE
#   $NGINX_IMAGE
services:
  postgres:
    image: $POSTGRES_TAG
  nginx:
    image: $NGINX_TAG
EOF
cp .env.example            "$OUT_DIR/repo/"
cp deploy/nginx.conf       "$OUT_DIR/repo/deploy/"
cp deploy/setup.sh         "$OUT_DIR/repo/deploy/"
cp deploy/backup.sh        "$OUT_DIR/repo/deploy/"
cp deploy/plexus.cron      "$OUT_DIR/repo/deploy/"
# install.sh runs it: the install and every later update (--bundle).
cp deploy/upgrade.sh       "$OUT_DIR/repo/deploy/"
mkdir -p "$OUT_DIR/repo/deploy/systemd"
cp deploy/plexus-runner-broker.py deploy/plexus-environment.{sh,py} "$OUT_DIR/repo/deploy/"
cp deploy/systemd/plexus-runner-broker.service "$OUT_DIR/repo/deploy/systemd/"
cp deploy/DEPLOYMENT.md "$OUT_DIR/repo/deploy/"
cp deploy/airgap/install.sh   "$OUT_DIR/install.sh"
cp deploy/airgap/README.md    "$OUT_DIR/README.md"
cp deploy/airgap/VM_SETUP.md  "$OUT_DIR/VM_SETUP.md"
chmod +x "$OUT_DIR/install.sh" "$OUT_DIR/repo/deploy/setup.sh" "$OUT_DIR/repo/deploy/backup.sh" \
    "$OUT_DIR/repo/deploy/upgrade.sh" "$OUT_DIR/repo/deploy/plexus-environment.sh"

# What this bundle is: install.sh checks the platform and prints the
# version, upgrade.sh reads the app image's tag. KEY=value lines, read with
# sed (never sourced).
cat > "$OUT_DIR/BUNDLE_INFO" <<EOF
PLEXUS_VERSION=$PLEXUS_VERSION
PLEXUS_GIT_SHA=$PLEXUS_GIT_SHA
PLEXUS_IMAGE=$PLEXUS_IMAGE_TAG
RUNNER_IMAGE=$RUNNER_IMAGE
RUNNER_BASE=$RUNNER_BASE
PLATFORM=$PLATFORM
UBUNTU_CODENAME=$UBUNTU_CODENAME
POSTGRES_IMAGE=$POSTGRES_IMAGE
NGINX_IMAGE=$NGINX_IMAGE
BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF
# Every file of the bundle, checked by install.sh before it changes
# anything: a copy damaged on the way stops there, not halfway.
(cd "$OUT_DIR" && find . -type f ! -name 'SHA256SUMS*' -print0 | sort -z | xargs -0 sha256sum \
    | sed 's|  \./|  |') > "$OUT_DIR/SHA256SUMS.tmp"
mv "$OUT_DIR/SHA256SUMS.tmp" "$OUT_DIR/SHA256SUMS"

# ── Tar everything up ────────────────────────────────────────────────
echo ""
echo "Creating archive: $ARCHIVE"
tar -czf "$ARCHIVE" -C "$(dirname "$OUT_DIR")" "$(basename "$OUT_DIR")"
# The archive's own checksum, to compare after the transfer.
(cd "$(dirname "$ARCHIVE")" && sha256sum "$(basename "$ARCHIVE")") > "$ARCHIVE.sha256"
ls -lh "$ARCHIVE"
cat "$ARCHIVE.sha256"

echo ""
echo "═══════════════════════════════════════════════════"
echo "  Bundle ready: $ARCHIVE"
echo "  Version:      $PLEXUS_VERSION"
echo ""
echo "  Transfer it and $(basename "$ARCHIVE").sha256 to the VM"
echo "  (USB / SCP / shared folder), then on the VM:"
echo "    sha256sum -c $(basename "$ARCHIVE").sha256"
echo "    tar -xzf $(basename "$ARCHIVE")"
echo "    cd plexus-airgap-bundle"
echo "    sudo bash install.sh"
echo "═══════════════════════════════════════════════════"
