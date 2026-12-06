#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus host updater - applies upgrade requests queued from the web UI
#
# Run by systemd (deploy/systemd/plexus-updater.{path,service}) whenever
# the app writes state/updates/request.json. The app container has no
# Docker socket; this script is the only thing that acts on a request.
#
# Flow:
#   state/updates/request.json -> state/update-status/request.inprogress.json
#   -> validate -> deploy/upgrade.sh -> result.json (running, then
#   success/failed), output in upgrade.log, rollback target mirrored into
#   rollback.json (all in state/update-status).
#
# upgrade.sh updates the whole stack: the app image, this checkout
# (docker-compose.yml, deploy/, this script included, which the next request
# then runs) and the containers whose image or settings changed. It puts
# the previous version back by itself when the new one does not start
# (exit code 3). What it cannot reach from here are the two systemd units
# in /etc/systemd/system (this service has /etc read-only): when they
# differ from deploy/systemd, the log says to run deploy/bootstrap.sh once.
#
# Two directories, because this script runs as root:
#   state/updates        the container writes request.json here. Nothing
#                        else is read from or written to it; the request is
#                        claimed with O_NOFOLLOW and must be a regular file.
#   state/update-status  root-owned (0755), mounted read-only into the
#                        container. Every file this script writes lives here.
#
# Requests are untrusted input: the action, image and ref are re-validated
# here. Image refs must live under PLEXUS_UPDATE_IMAGE_REPO from .env
# (default ghcr.io/rickeynet/plexus).
#
# Forward only: the deploy scripts of this checkout run as root at the next
# request, so a request never moves the checkout to a commit behind the one
# it is on. A git target is compared with HEAD after a fetch and handed to
# upgrade.sh as a commit id; an image is compared by the commit it was built
# from. A rollback request is refused when the recorded previous version
# has an updater from before the status directory. An older version is
# installed by hand, with deploy/upgrade.sh on the host.
#
# Usage:
#   bash deploy/plexus-updater.sh                 # process a queued request
#   bash deploy/plexus-updater.sh --sync-rollback # only refresh rollback.json
#
# upgrade.sh runs as the owner of the install directory (the account
# bootstrap.sh set up, which is in the docker group) so git objects, .env
# and state/backups keep their ownership. JSON is handled with python3,
# which Ubuntu ships by default.
# ═══════════════════════════════════════════════════════════════════════

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="${PLEXUS_INSTALL_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
cd "${INSTALL_DIR}"

# Container-writable: requests only.
UPDATES_DIR="${INSTALL_DIR}/state/updates"
REQUEST="${UPDATES_DIR}/request.json"
# Root-owned, read-only in the container: everything the updater writes.
STATUS_DIR="${INSTALL_DIR}/state/update-status"
INPROGRESS="${STATUS_DIR}/request.inprogress.json"
RESULT="${STATUS_DIR}/result.json"
LOG_FILE="${STATUS_DIR}/upgrade.log"
ROLLBACK_JSON="${STATUS_DIR}/rollback.json"
AGENT_MARKER="${STATUS_DIR}/.agent-installed"
# Files older updaters wrote into the request directory. Its .agent-installed
# marker stays: an app image from before the split still reads it there.
LEGACY_STATUS_FILES=(request.inprogress.json result.json upgrade.log rollback.json)
UPGRADE_PREVIOUS="${INSTALL_DIR}/state/.upgrade-previous"
DEFAULT_IMAGE_REPO="ghcr.io/rickeynet/plexus"

log() { echo "[plexus-updater $(date -Iseconds)] $*"; }

# Same idiom as upgrade.sh: `|| true` keeps a missing key from tripping
# pipefail.
env_get() {
    local key="$1"
    [[ -f .env ]] || return 0
    { grep -E "^${key}=" .env || true; } | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'"
}

# Write result.json atomically. Values are passed through the environment
# so nothing from the request is ever interpolated into code.
#   write_result <status> <exit_code|""> <message>
write_result() {
    R_STATUS="$1" R_EXIT="$2" R_MESSAGE="$3" \
    R_STARTED="${STARTED_AT:-}" R_FINISHED="${FINISHED_AT:-}" \
    R_REQUEST_FILE="${INPROGRESS}" R_OUT="${RESULT}" \
    python3 - <<'PY'
import json, os

def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None

req = load(os.environ["R_REQUEST_FILE"])
exit_raw = os.environ.get("R_EXIT", "")
out = {
    "id": (req or {}).get("id") if isinstance((req or {}).get("id"), str) else None,
    "status": os.environ["R_STATUS"],
    "started_at": os.environ.get("R_STARTED") or None,
    "finished_at": os.environ.get("R_FINISHED") or None,
    "exit_code": int(exit_raw) if exit_raw.lstrip("-").isdigit() else None,
    "message": os.environ.get("R_MESSAGE", ""),
    "request": req,
}
path = os.environ["R_OUT"]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=2)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
}

# Mirror state/.upgrade-previous (KEY=VALUE lines written by upgrade.sh)
# into rollback.json so the app can offer "Roll back". Parsed, never sourced.
sync_rollback() {
    RB_SRC="${UPGRADE_PREVIOUS}" RB_OUT="${ROLLBACK_JSON}" python3 - <<'PY'
import json, os

src, path = os.environ["RB_SRC"], os.environ["RB_OUT"]
vals = {}
try:
    with open(src, encoding="utf-8") as fh:
        for line in fh:
            key, sep, value = line.strip().partition("=")
            if sep:
                vals[key] = value
except OSError:
    pass
mode = vals.get("PREV_MODE", "")
target = vals.get("PREV_REF" if mode == "git" else "PREV_IMAGE", "")
out = {
    "available": bool(mode in ("git", "image") and target),
    "mode": mode or None,
    "target": target or None,
    "recorded_at": vals.get("PREV_AT") or None,
}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=2)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
}

# Print action, mode, image, ref of the in-progress request, one per line.
# Non-string or multi-line values come out empty and fail validation below.
read_request() {
    REQ_FILE="${INPROGRESS}" python3 - <<'PY'
import json, os

try:
    with open(os.environ["REQ_FILE"], encoding="utf-8") as fh:
        data = json.load(fh)
except (OSError, ValueError):
    data = None
if not isinstance(data, dict):
    data = {}
for key in ("action", "mode", "image", "ref"):
    value = data.get(key)
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        value = ""
    print(value)
PY
}

# Create the root-owned status directory (0755) and refuse to use it if it
# is a symlink. The container mounts it read-only, so it cannot plant links
# here; everything this script writes goes into it.
prepare_status_dir() {
    if [[ -L "${STATUS_DIR}" || ( -e "${STATUS_DIR}" && ! -d "${STATUS_DIR}" ) ]]; then
        log "${STATUS_DIR} is not a plain directory; refusing to run"
        exit 1
    fi
    if [[ "$(id -u)" -eq 0 ]]; then
        install -d -m 0755 -o root -g root "${STATUS_DIR}"
        chown root:root "${STATUS_DIR}"
        chmod 0755 "${STATUS_DIR}"
    else
        mkdir -p "${STATUS_DIR}"
    fi
}

# Older updaters wrote their status files into the container-writable
# request directory. Remove them (unlink never follows a symlink) so the app
# reads only the status directory from now on.
remove_legacy_status_files() {
    local name
    for name in "${LEGACY_STATUS_FILES[@]}"; do
        rm -f -- "${UPDATES_DIR:?}/${name}" 2>/dev/null || true
    done
}

# Move request.json out of the container-writable directory into
# request.inprogress.json in the status directory. The request directory
# must resolve to <install>/state/updates; request.json must be a regular
# file with one link, opened with O_NOFOLLOW relative to the directory, and
# no larger than 64 KiB. Anything else (symlink, directory, FIFO, device)
# is removed without being opened; the function then prints the reason and
# returns 3.
claim_request() {
    CLAIM_DIR="${UPDATES_DIR}" CLAIM_STATE="${INSTALL_DIR}/state" CLAIM_OUT="${INPROGRESS}" python3 - <<'PY'
import os, stat, sys, time

MAX_BYTES = 64 * 1024
NAME = "request.json"
updates = os.environ["CLAIM_DIR"]
expected = os.path.join(os.path.realpath(os.environ["CLAIM_STATE"]), "updates")
out = os.environ["CLAIM_OUT"]


def discard(dfd):
    try:
        os.unlink(NAME, dir_fd=dfd)
    except IsADirectoryError:
        os.rename(NAME, "request.rejected.%d" % time.time_ns(), src_dir_fd=dfd, dst_dir_fd=dfd)
    except FileNotFoundError:
        pass


def reject(dfd, reason):
    if dfd is not None:
        discard(dfd)
    print(reason)
    sys.exit(3)


if os.path.islink(updates) or os.path.realpath(updates) != expected:
    reject(None, "request directory does not resolve to " + expected)
dfd = os.open(updates, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try:
    try:
        st = os.stat(NAME, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        reject(None, "request.json disappeared")
    if not stat.S_ISREG(st.st_mode):
        reject(dfd, "request.json is not a regular file")
    if st.st_nlink != 1:
        reject(dfd, "request.json has more than one link")
    if st.st_size > MAX_BYTES:
        reject(dfd, "request.json is larger than 64 KiB")
    try:
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=dfd)
    except OSError:
        reject(dfd, "request.json could not be opened safely")
    try:
        fst = os.fstat(fd)
        if (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino) or not stat.S_ISREG(fst.st_mode):
            reject(dfd, "request.json changed while it was read")
        data = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        reject(dfd, "request.json is larger than 64 KiB")
    os.unlink(NAME, dir_fd=dfd)
finally:
    os.close(dfd)

tmp = out + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
with os.fdopen(fd, "wb") as fh:
    fh.write(data)
os.chmod(tmp, 0o644)
os.replace(tmp, out)
PY
}

# Run a command as the install dir's owner (root installs run it directly).
run_as_owner() {
    local owner owner_home
    owner="$(stat -c %U "${INSTALL_DIR}")"
    if [[ "$(id -u)" -ne 0 || "${owner}" == "root" ]]; then
        "$@"
    else
        # runuser keeps the caller's environment, so HOME would still be
        # /root (or unset under systemd). git then fails reading
        # /root/.gitconfig as the owner and docker cannot find its config;
        # point HOME at the owner's home instead.
        owner_home="$(getent passwd "${owner}" | cut -d: -f6)"
        runuser -u "${owner}" -- env HOME="${owner_home:-/tmp}" USER="${owner}" LOGNAME="${owner}" "$@"
    fi
}

# The commit a git request names, after a fetch: the remote's branch of that
# name, else a tag or a commit id. Prints the commit id, or prints why there
# is none and returns 1.
resolve_git_target() {
    local ref="$1" sha
    if [[ ! -d .git ]]; then
        echo "this install is not a git checkout"
        return 1
    fi
    if ! run_as_owner git fetch --quiet --tags --prune origin >> "${LOG_FILE}" 2>&1 < /dev/null; then
        echo "origin could not be fetched (see upgrade.log)"
        return 1
    fi
    sha="$(run_as_owner git rev-parse --quiet --verify "refs/remotes/origin/${ref}^{commit}" 2>/dev/null \
        || run_as_owner git rev-parse --quiet --verify "${ref}^{commit}" 2>/dev/null || true)"
    if [[ ! "${sha}" =~ ^[0-9a-f]{40,64}$ ]]; then
        echo "origin has no branch, tag or commit of that name"
        return 1
    fi
    printf '%s\n' "${sha}"
}

# The commit an image was built from, when this checkout knows it: pulls the
# image, reads the commit id its build recorded (as image_commit in
# upgrade.sh) and fetches. Prints nothing for an install that is not a git
# checkout, an image without the id and a commit that is not in the
# repository: upgrade.sh leaves the host files as they are for all three.
# Returns 1 when the image cannot be pulled.
image_target() {
    local image="$1" sha
    [[ -d .git ]] || return 0
    run_as_owner docker pull "${image}" >> "${LOG_FILE}" 2>&1 < /dev/null || return 1
    sha="$(run_as_owner docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${image}" 2>/dev/null \
        | sed -n 's/^PLEXUS_GIT_SHA=//p' | head -n1 || true)"
    [[ "${sha}" =~ ^[0-9a-f]{40}$ ]] || return 0
    run_as_owner git fetch --quiet --tags --prune origin >> "${LOG_FILE}" 2>&1 < /dev/null || true
    if run_as_owner git cat-file -e "${sha}^{commit}" 2>/dev/null; then
        printf '%s\n' "${sha}"
    fi
}

# A value of state/.upgrade-previous (KEY=VALUE lines), or nothing.
previous_get() {
    [[ -f "${UPGRADE_PREVIOUS}" ]] || return 0
    { grep -E "^$1=" "${UPGRADE_PREVIOUS}" || true; } | head -n1 | cut -d= -f2-
}

# Whether the version --rollback goes back to has an updater that keeps its
# status files in the root-owned directory. The ones before it wrote them,
# as root, into the directory the container writes to. True when the
# rollback does not move the checkout (no git checkout, no commit on record).
rollback_keeps_status_dir() {
    local commit text
    [[ -d .git ]] || return 0
    if [[ "$(previous_get PREV_MODE)" == "git" ]]; then
        commit="$(previous_get PREV_REF)"
    else
        commit="$(previous_get PREV_HOST_REF)"
    fi
    [[ -n "${commit}" ]] || return 0
    [[ "${commit}" =~ ^[0-9a-f]{7,64}$ ]] || return 1
    text="$(run_as_owner git show "${commit}:deploy/plexus-updater.sh" 2>/dev/null || true)"
    [[ "${text}" == *$'\n''prepare_status_dir() {'* ]]
}

# The systemd units of this checkout, as bootstrap.sh installs them,
# against the installed ones. Prints a WARN line into the log when they
# differ (an upgrade moved deploy/systemd to a newer version).
SYSTEMD_DIR="${PLEXUS_SYSTEMD_DIR:-/etc/systemd/system}"
check_units() {
    local unit owner owner_home changed=false
    owner="$(stat -c %U "${INSTALL_DIR}")"
    owner_home="$(getent passwd "${owner}" | cut -d: -f6 || true)"
    for unit in plexus-updater.service plexus-updater.path; do
        [[ -f "deploy/systemd/${unit}" && -f "${SYSTEMD_DIR}/${unit}" ]] || continue
        if ! sed -e "s|@INSTALL_DIR@|${INSTALL_DIR}|g" -e "s|@OWNER_HOME@|${owner_home:-/root}|g" "deploy/systemd/${unit}" \
            | cmp -s - "${SYSTEMD_DIR}/${unit}"; then
            changed=true
        fi
    done
    if ${changed}; then
        echo "[plexus-updater $(date -Iseconds)] WARN: this version changed the updater's systemd units. Run 'sudo bash ${INSTALL_DIR}/deploy/bootstrap.sh' on the host once to install them; updates keep working with the old ones until then." >> "${LOG_FILE}"
    fi
}

# "", or a sentence for the result when the log has WARN lines.
warnings_note() {
    local count
    count="$(grep -c ' WARN: ' "${LOG_FILE}" 2>/dev/null || true)"
    if [[ "${count:-0}" -gt 0 ]]; then
        printf ' %s warning(s) in the log: read them, the update may be incomplete.' "${count}"
    fi
}

command -v python3 >/dev/null || { log "python3 is required"; exit 1; }
prepare_status_dir
remove_legacy_status_files
# Started by systemd (plexus-updater.path), so the units are installed:
# tell the app the in-app Install button can be offered.
if [[ -n "${INVOCATION_ID:-}" ]]; then
    : > "${AGENT_MARKER}"
    chmod 0644 "${AGENT_MARKER}"
fi

if [[ "${1:-}" == "--sync-rollback" ]]; then
    sync_rollback
    exit 0
fi

# A leftover in-progress file means a previous run was killed (reboot,
# systemd timeout). Close it out so the UI is not stuck on "running".
if [[ -f "${INPROGRESS}" ]]; then
    log "Found stale ${INPROGRESS}; marking it failed"
    FINISHED_AT="$(date -Iseconds)"
    write_result failed "" "Updater was interrupted before this request finished; check the host and retry."
    rm -f "${INPROGRESS}"
fi

# -e and -L: a dangling symlink is still a request to reject.
if [[ ! -e "${REQUEST}" && ! -L "${REQUEST}" ]]; then
    sync_rollback
    exit 0
fi

# Claim the request first so the PathExists watcher does not re-trigger.
STARTED_AT="$(date -Iseconds)"
if ! CLAIM_MSG="$(claim_request)"; then
    FINISHED_AT="$(date -Iseconds)"
    write_result failed 2 "Rejected request: ${CLAIM_MSG:-it could not be read safely}."
    log "Rejected request: ${CLAIM_MSG:-it could not be read safely}"
    exit 0
fi
FINISHED_AT=""
FINALIZED=false
: > "${LOG_FILE}"
chmod 0644 "${LOG_FILE}"

finish() {
    local status="$1" code="$2" message="$3"
    FINISHED_AT="$(date -Iseconds)"
    write_result "${status}" "${code}" "${message}"
    rm -f "${INPROGRESS}"
    sync_rollback || true
    FINALIZED=true
    log "${status}: ${message}"
}

on_exit() {
    local rc=$?
    if ! ${FINALIZED}; then
        finish failed "${rc}" "Updater failed unexpectedly (exit ${rc}); see upgrade.log."
    fi
}
trap on_exit EXIT

write_result running "" "Update started"

mapfile -t FIELDS < <(read_request)
ACTION="${FIELDS[0]:-}"; ACTION="${ACTION%$'\r'}"
MODE="${FIELDS[1]:-}"; MODE="${MODE%$'\r'}"
IMAGE="${FIELDS[2]:-}"; IMAGE="${IMAGE%$'\r'}"
REF="${FIELDS[3]:-}"; REF="${REF%$'\r'}"

ARGS=()
case "${ACTION}" in
    rollback)
        if ! rollback_keeps_status_dir; then
            finish failed 2 "Rejected rollback: the previous version is from before the updater kept its files out of the application's reach, and it is not put back on a request from the web UI. To go back to it, run 'bash deploy/upgrade.sh --rollback' on the host."
            exit 0
        fi
        ARGS=(--rollback)
        ;;
    upgrade)
        case "${MODE}" in
            image)
                ALLOWED_REPO="$(env_get PLEXUS_UPDATE_IMAGE_REPO)"
                ALLOWED_REPO="${ALLOWED_REPO:-${DEFAULT_IMAGE_REPO}}"
                TAG="${IMAGE#"${ALLOWED_REPO}:"}"
                if [[ "${IMAGE}" != "${ALLOWED_REPO}:"* || ! "${TAG}" =~ ^[A-Za-z0-9._-]{1,128}$ ]]; then
                    finish failed 2 "Rejected image '${IMAGE}': must be ${ALLOWED_REPO}:<tag> (set PLEXUS_UPDATE_IMAGE_REPO in .env to allow another repository)."
                    exit 0
                fi
                # Forward only: upgrade.sh moves this checkout to the commit
                # the image was built from (its PLEXUS_GIT_SHA).
                if ! TARGET="$(image_target "${IMAGE}")"; then
                    finish failed 2 "Rejected image '${IMAGE}': it could not be pulled (see upgrade.log)."
                    exit 0
                fi
                if [[ -n "${TARGET}" ]] && ! run_as_owner git merge-base --is-ancestor HEAD "${TARGET}"; then
                    finish failed 2 "Rejected image '${IMAGE}': it was built from a commit that is not ahead of the version this host runs. To install an older version, run deploy/upgrade.sh on the host."
                    exit 0
                fi
                ARGS=(--image "${IMAGE}" --forward-only)
                ;;
            git)
                # No leading "-": the ref is passed to git as an argument and
                # must never be read as an option (same rule as the app).
                if [[ ! "${REF}" =~ ^[A-Za-z0-9._/][A-Za-z0-9._/-]{0,127}$ ]]; then
                    finish failed 2 "Rejected git ref '${REF}': invalid characters."
                    exit 0
                fi
                # Forward only. upgrade.sh gets the commit id, so what it
                # checks out is what was compared here.
                if ! TARGET="$(resolve_git_target "${REF}")"; then
                    finish failed 2 "Rejected git ref '${REF}': ${TARGET:-it could not be compared with this checkout}."
                    exit 0
                fi
                if ! run_as_owner git merge-base --is-ancestor HEAD "${TARGET}"; then
                    finish failed 2 "Rejected git ref '${REF}': it is not ahead of the version this host runs. To install an older version, run deploy/upgrade.sh on the host."
                    exit 0
                fi
                ARGS=(--ref "${TARGET}" --forward-only)
                ;;
            *)
                finish failed 2 "Rejected request: mode must be 'image' or 'git'."
                exit 0
                ;;
        esac
        ;;
    *)
        finish failed 2 "Rejected request: action must be 'upgrade' or 'rollback'."
        exit 0
        ;;
esac

log "Running deploy/upgrade.sh ${ARGS[*]}"
{
    echo "[plexus-updater $(date -Iseconds)] deploy/upgrade.sh ${ARGS[*]}"
} >> "${LOG_FILE}"

set +e
run_as_owner bash "${INSTALL_DIR}/deploy/upgrade.sh" "${ARGS[@]}" >> "${LOG_FILE}" 2>&1 < /dev/null
RC=$?
set -e

if [[ ${RC} -eq 0 ]]; then
    check_units || true
    if [[ "${ACTION}" == "rollback" ]]; then
        finish success 0 "Rollback completed.$(warnings_note)"
    else
        finish success 0 "Upgrade completed (${ARGS[*]}).$(warnings_note)"
    fi
elif [[ ${RC} -eq 3 && "${ACTION}" == "upgrade" ]]; then
    # upgrade.sh, EXIT_ROLLED_BACK.
    finish failed 3 "The new version did not start, so the previous version was put back. The log shows why (the end of the new version's own log is in it)."
else
    finish failed "${RC}" "deploy/upgrade.sh exited with code ${RC}; see upgrade.log. Roll back from the UI or with 'bash deploy/upgrade.sh --rollback'."
fi
