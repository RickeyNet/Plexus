#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
# Plexus Upgrade Script
#
# One command to upgrade a running Plexus deployment.  Two modes:
#
#   git mode (default):
#     git fetch + checkout <ref>, then docker compose build, then up -d.
#     Works on any branch / tag / commit SHA.
#
#   image mode (--image):
#     docker pull <image>, move this checkout (docker-compose.yml, deploy/)
#     to the commit the image was built from, then up -d.  No local build.
#     Use this when consuming pre-built images from a registry.
#
#   bundle mode (--bundle <dir>):
#     an unpacked air-gapped bundle (deploy/airgap/bundle.sh): docker load
#     its images, copy its host files (docker-compose.yml, the airgap
#     override, deploy/) over this install, then up -d. No network. The
#     bundle's install.sh runs this on a host where Plexus already runs.
#
# All modes start the whole stack from docker-compose.yml: compose
# recreates the services whose image or settings changed (nginx and
# postgres too, when their pinned image or their settings moved) and leaves
# the others running. nginx is recreated when deploy/nginx.conf changed.
#
# Safety:
#   • Snapshots the database before doing anything destructive.
#   • Captures the old ref / image and host files. When the new version
#     does not start, or nginx does not reach it, the previous one is put
#     back and the script exits with code 3 (--no-auto-rollback: stop and
#     print the rollback command instead).
#   • Host files move only when no tracked file of the checkout was edited
#     and the image's commit is on the remote's default branch or a tag.
#     Otherwise they stay, a WARN line says why, and only the app image is
#     updated. --no-host-files never moves them.
#   • --forward-only (what plexus-updater.sh passes for a request from the
#     web UI) never moves the checkout to a commit behind the one it is
#     on: a --ref that is not ahead is refused before anything changes,
#     and an older image leaves the host files as they are.
#   • After a healthy upgrade, older untagged app images are removed; the
#     running one and the one --rollback goes back to stay.
#   • --dry-run prints the plan without touching anything.
#   • Migrations are idempotent (routes/migrations/runner.py) and run on
#     app startup, so a partial restart will not re-apply anything.
#
# Usage:
#   bash deploy/upgrade.sh                           # latest of current branch
#   bash deploy/upgrade.sh --ref v1.2.3              # specific tag/branch/SHA
#   bash deploy/upgrade.sh --image ghcr.io/x/p:v1.2  # registry mode
#   bash deploy/upgrade.sh --dry-run                 # show plan, do nothing
#   bash deploy/upgrade.sh --rollback                # roll back to previous
#   bash deploy/upgrade.sh --rollback --restore-db   # ...and its database snapshot
#   bash deploy/upgrade.sh --restore-db state/backups/upgrades/db-<stamp>.sql.gz
#   bash deploy/upgrade.sh --skip-backup             # skip the db snapshot
#   bash deploy/upgrade.sh --image <ref> --no-host-files   # app image only
#   bash deploy/upgrade.sh --no-auto-rollback        # leave a failed upgrade as it is
#   bash deploy/upgrade.sh --ref <ref> --forward-only      # refuse a ref behind this checkout
#   bash deploy/upgrade.sh --bundle /path/to/plexus-airgap-bundle   # offline
#   --project-dir <dir> runs against the install in <dir> instead of the
#   checkout this script is in. --install (bundle mode only) is a first
#   install: nothing runs yet, so no snapshot and nothing to roll back to,
#   and deploy/setup.sh makes .env and the certificate. The bundle's
#   install.sh runs this script with both.
#
# Database restore (--restore-db):
#   loads a snapshot of this script (pg_dump, gzip) into a new database
#   while the app keeps running, then stops the app, puts the new database
#   in place of the old one, starts the app and checks it. The old database
#   is kept as <POSTGRES_DB>_before_restore until the next restore. With
#   --rollback and no file it takes the snapshot of the upgrade being
#   rolled back, and the database is swapped before the previous version
#   starts: that version finds the schema it knows.
# ═══════════════════════════════════════════════════════════════════════

# -E so the ERR trap below also fires for failures inside functions; without
# it a failed `compose build` in apply_git would exit silently.
set -Eeuo pipefail

# ── Defaults ──────────────────────────────────────────────────────────
MODE="git"
REF=""
IMAGE=""
BUNDLE=""
PROJECT_DIR=""
FIRST_INSTALL=false
DRY_RUN=false
ROLLBACK=false
RESTORE_DB=false
RESTORE_FILE=""
# The snapshot this run took, and the database a restore set aside.
DB_SNAPSHOT=""
KEPT_DB=""
SKIP_BACKUP=false
SYNC_HOST_FILES=true
AUTO_ROLLBACK=true
# Never move the checkout to a commit behind the one it is on.
FORWARD_ONLY=false
# Set once containers may have been replaced: a failure from then on puts
# the previous version back.
CUTOVER_STARTED=false
# Seconds to wait for the app and for nginx. A slow host that needs longer
# for its migrations can raise them in the environment.
HEALTHCHECK_TIMEOUT="${PLEXUS_HEALTHCHECK_TIMEOUT:-120}"
PROXY_TIMEOUT="${PLEXUS_PROXY_TIMEOUT:-60}"
# Exit code of an upgrade that failed and was rolled back.
EXIT_ROLLED_BACK=3

# ── Args ──────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --ref) REF="$2"; shift 2 ;;
        --image) MODE="image"; IMAGE="$2"; shift 2 ;;
        --bundle) MODE="bundle"; BUNDLE="${2:-}"; shift 2 ;;
        --project-dir) PROJECT_DIR="${2:-}"; shift 2 ;;
        --install) FIRST_INSTALL=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        --rollback) ROLLBACK=true; shift ;;
        --restore-db)
            # The file is optional (with --rollback the record names one).
            RESTORE_DB=true
            if [[ $# -gt 1 && "$2" != -* ]]; then RESTORE_FILE="$2"; shift; fi
            shift
            ;;
        --skip-backup) SKIP_BACKUP=true; shift ;;
        --no-host-files) SYNC_HOST_FILES=false; shift ;;
        --no-auto-rollback) AUTO_ROLLBACK=false; shift ;;
        --forward-only) FORWARD_ONLY=true; shift ;;
        -h|--help)
            sed -n '3,/^# ═/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
    esac
done

# ── Project root ──────────────────────────────────────────────────────
# Paths given on the command line are taken from where the script was
# started, before the cd below.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -n "${PROJECT_DIR}" ]]; then
    PROJECT_ROOT="$(cd "${PROJECT_DIR}" && pwd)" || { echo "ERROR: --project-dir ${PROJECT_DIR} is not a directory" >&2; exit 2; }
else
    PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi
if [[ "${MODE}" == "bundle" ]]; then
    [[ -n "${BUNDLE}" && -d "${BUNDLE}" ]] || { echo "ERROR: --bundle needs the unpacked bundle directory" >&2; exit 2; }
    BUNDLE="$(cd "${BUNDLE}" && pwd)"
elif $FIRST_INSTALL; then
    echo "ERROR: --install goes with --bundle" >&2
    exit 2
fi
if $RESTORE_DB; then
    if [[ "${MODE}" != "git" || -n "${REF}" ]]; then
        echo "ERROR: --restore-db goes with --rollback or alone, not with an upgrade" >&2
        exit 2
    fi
    if [[ -n "${RESTORE_FILE}" ]]; then
        [[ -f "${RESTORE_FILE}" ]] || { echo "ERROR: --restore-db ${RESTORE_FILE}: no such file" >&2; exit 2; }
        RESTORE_FILE="$(cd "$(dirname "${RESTORE_FILE}")" && pwd)/$(basename "${RESTORE_FILE}")"
    elif ! $ROLLBACK; then
        echo "ERROR: --restore-db needs a snapshot (state/backups/upgrades/db-*.sql.gz) when it does not go with --rollback" >&2
        exit 2
    fi
    # A restore that does not come up has nothing to roll back to; a
    # rollback would put back the code, not the database.
    AUTO_ROLLBACK=false
fi
if $FIRST_INSTALL; then
    # Nothing to snapshot, nothing to go back to.
    SKIP_BACKUP=true
    AUTO_ROLLBACK=false
fi
cd "${PROJECT_ROOT}"
ROLLBACK_FILE="${PROJECT_ROOT}/state/.upgrade-previous"
# The host files a bundle upgrade replaced, for the way back.
ROLLBACK_FILES="${PROJECT_ROOT}/state/.upgrade-previous-files.tar"
BACKUP_DIR="${PROJECT_ROOT}/state/backups/upgrades"

# The ref is passed to git as an argument, through `run` (eval): it must
# not read as an option or carry shell syntax. Branch, tag and commit names
# and the HEAD~1 / tag^ forms pass; plexus-updater.sh applies a narrower
# check of its own before it calls this script.
if [[ -n "${REF}" && ! "${REF}" =~ ^[A-Za-z0-9._/][A-Za-z0-9._/@~^+-]{0,199}$ ]]; then
    echo "ERROR: --ref '${REF}' is not a git ref this script accepts" >&2
    exit 2
fi

# ── Helpers ───────────────────────────────────────────────────────────
log() { echo "[$(date -Iseconds)] $*"; }
# Something the operator has to know although the upgrade goes on. The
# host updater looks for "WARN:" in the log and says so in its result.
warn() { echo "[$(date -Iseconds)] WARN: $*"; }
# Progress for the web UI (netcontrol/routes/admin_updates.py reads these
# lines from the log): `STAGES:` names the steps of this run once, in
# order, and `STAGE:` the step that starts. Step names: snapshot, download,
# host_files, build, restart, health, restore; `STAGE: rollback` says that
# a failed upgrade is being undone.
STAGES_QUIET=false
stages() { echo "[$(date -Iseconds)] STAGES: $*"; }
stage() { if ! $STAGES_QUIET; then echo "[$(date -Iseconds)] STAGE: $1"; fi; }
run() {
    if $DRY_RUN; then
        echo "  DRY-RUN: $*"
    else
        # Every caller passes one string (with its own quoting).
        eval "$*"
    fi
}
# `exit` does not trigger the ERR trap, so handle the failure here too.
die() { echo "ERROR: $*" >&2; fail 1; }

# Read a value from .env. Returns empty string if missing. The `|| true`
# matters: grep exits 1 on no match and pipefail would turn that into a
# script-ending error under set -e.
env_get() {
    local key="$1"
    [[ -f .env ]] || return 0
    { grep -E "^${key}=" .env || true; } | head -n1 | cut -d= -f2- | tr -d '"' | tr -d "'"
}

# Set KEY=value in .env, replacing an existing line or appending. Compose
# reads .env for ${VAR} interpolation, so this is how image-mode deploys
# persist PLEXUS_IMAGE across later `docker compose up` / `restart` calls.
env_set() {
    local key="$1" value="$2"
    touch .env
    if grep -qE "^${key}=" .env; then
        # A temp file keeps this portable across GNU/BSD sed. Written back
        # into the same file, not moved over it: .env holds secrets, and its
        # mode (600 from setup.sh) and owner stay.
        (umask 077; sed "s|^${key}=.*|${key}=${value}|" .env > .env.tmp)
        cat .env.tmp > .env
        rm -f .env.tmp
    else
        printf '%s=%s\n' "${key}" "${value}" >> .env
    fi
}

compose() { docker compose "$@"; }

# ── Pre-flight ────────────────────────────────────────────────────────
preflight() {
    log "Pre-flight checks"
    # A bundle brings its own (a first install has none yet).
    [[ "${MODE}" == "bundle" || -f docker-compose.yml ]] || die "docker-compose.yml not found in ${PROJECT_ROOT}"
    command -v docker >/dev/null || die "docker not on PATH"
    docker compose version >/dev/null 2>&1 || die "'docker compose' plugin not installed"
    docker info >/dev/null 2>&1 || die "docker daemon not reachable (need sudo?)"

    # --rollback goes back the way the record says and --restore-db touches
    # only the database (an air-gapped install has no git checkout).
    if [[ "${MODE}" == "git" ]] && ! $ROLLBACK && ! $RESTORE_DB; then
        [[ -d .git ]] || die "not a git repo - use --image mode for registry deploys"
    fi
    if [[ "${MODE}" == "bundle" ]]; then
        preflight_bundle
    fi

    mkdir -p "${BACKUP_DIR}"
    # The dumps hold password hashes and the encrypted credentials: for the
    # install owner only, also the ones an earlier version left readable.
    chmod 700 "${BACKUP_DIR}" 2>/dev/null || warn "could not narrow ${BACKUP_DIR} to its owner"
    find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'db-*.sql.gz' -exec chmod 600 {} + 2>/dev/null || true
    mkdir -p "$(dirname "${ROLLBACK_FILE}")"
}

# The rollback record is KEY=VALUE lines. It is read, never run: only PREV_
# names are set, each to the text after its `=`.
load_rollback_record() {
    local key value
    while IFS='=' read -r key value || [[ -n "${key}" ]]; do
        value="${value%$'\r'}"
        if [[ "${key}" =~ ^PREV_[A-Z0-9_]+$ ]]; then printf -v "${key}" '%s' "${value}"; fi
    done < "${ROLLBACK_FILE}"
}

# ── Rollback flow ─────────────────────────────────────────────────────
do_rollback() {
    [[ -f "${ROLLBACK_FILE}" ]] || die "no previous upgrade recorded - nothing to roll back to"
    stage restore
    log "Rolling back using ${ROLLBACK_FILE}"
    load_rollback_record
    if $RESTORE_DB; then
        if [[ -z "${RESTORE_FILE}" ]]; then
            # record_rollback writes this form only.
            [[ "${PREV_DB_SNAPSHOT:-}" =~ ^state/backups/upgrades/db-[0-9-]+\.sql\.gz$ ]] \
                || die "no database snapshot on record for this upgrade (it ran with --skip-backup?) - name one: --restore-db <file>"
            RESTORE_FILE="${PROJECT_ROOT}/${PREV_DB_SNAPSHOT}"
        fi
        # Before anything moves.
        check_snapshot
    fi
    if [[ "${PREV_MODE:-}" == "git" ]]; then
        # record_rollback writes the commit id of `git rev-parse HEAD`.
        [[ "${PREV_REF:-}" =~ ^[0-9a-f]{7,64}$ ]] || die "the recorded git ref is not a commit id - check ${ROLLBACK_FILE}"
        log "Restoring git ref ${PREV_REF}"
        run "git checkout '${PREV_REF}'"
        # Put back the image that ran, not a new build of the commit: the
        # app before may have run a pulled or loaded image (its version is
        # baked in), and a build is slower and not the same image.
        if [[ -n "${PREV_PLEXUS_IMAGE:-}" ]]; then
            [[ "${PREV_PLEXUS_IMAGE}" =~ ^[A-Za-z0-9._/:@-]+$ ]] || die "the recorded image is not an image reference - check ${ROLLBACK_FILE}"
            log "Restoring image ${PREV_PLEXUS_IMAGE}"
            restore_image "${PREV_PLEXUS_IMAGE}" "${PREV_IMAGE_ID:-}" \
                || docker image inspect "${PREV_PLEXUS_IMAGE}" >/dev/null 2>&1 \
                || run "docker pull '${PREV_PLEXUS_IMAGE}'"
            if ! $DRY_RUN; then env_set PLEXUS_IMAGE "${PREV_PLEXUS_IMAGE}"; fi
        elif restore_image plexus-app:local "${PREV_IMAGE_ID:-}"; then
            log "The image that ran before is still here - no build needed"
        else
            run "compose build plexus"
        fi
    else
        # The value goes through `run` (eval): an image reference only.
        [[ "${PREV_IMAGE:-}" =~ ^[A-Za-z0-9._/:@-]+$ ]] || die "the recorded image is not an image reference - check ${ROLLBACK_FILE}"
        log "Restoring image ${PREV_IMAGE}"
        if ! restore_image "${PREV_IMAGE}" "${PREV_IMAGE_ID:-}"; then
            if [[ "${PREV_MODE:-}" == "bundle" ]]; then
                warn "the image that ran before (${PREV_IMAGE_ID:-no id on record}) is no longer on this host; ${PREV_IMAGE} stays as it is"
            else
                # No image id on record (written by an older upgrade.sh) or
                # the image was pruned: all that is left is the tag.
                run "docker pull '${PREV_IMAGE}' || true"
            fi
        fi
        if ! $DRY_RUN; then env_set PLEXUS_IMAGE "${PREV_IMAGE}"; fi
        if [[ "${PREV_MODE:-}" == "bundle" ]]; then
            restore_image "${PREV_POSTGRES_IMAGE:-}" "${PREV_POSTGRES_IMAGE_ID:-}" || true
            restore_image "${PREV_NGINX_IMAGE:-}" "${PREV_NGINX_IMAGE_ID:-}" || true
            restore_image plexus-environment/builtin:local "${PREV_RUNNER_ID:-}" || true
            restore_image plexus-environment/base:local "${PREV_RUNNER_BASE_ID:-}" || true
            restore_bundle_files
            if [[ "${PREV_BROKER:-}" == installed ]] && ! $DRY_RUN; then
                install_bundle_runner
            elif [[ "${PREV_BROKER:-}" == absent ]] && ! $DRY_RUN && \
                grep -Fxq "WorkingDirectory=$PROJECT_ROOT" /etc/systemd/system/plexus-runner-broker.service 2>/dev/null; then
                systemctl disable --now plexus-runner-broker.service
                rm -f /etc/systemd/system/plexus-runner-broker.service
                systemctl daemon-reload
            fi
        else
            restore_host_files
        fi
    fi
    if $RESTORE_DB; then restore_db; fi
    cutover
    wait_healthy
    verify_proxy
    log "Rollback complete"
}

# Point a tag at the image it named before the upgrade. A tag like `edge`
# or `plexus:airgap` moves: after the upgrade it names the new image, and a
# pull would not go back (an offline host has nothing to pull from). The
# image that ran before is still on this host (a pull or a load does not
# remove it). Fails when there is no id on record or the image is gone.
restore_image() {
    local image="$1" id="$2"
    [[ "${image}" =~ ^[A-Za-z0-9._/:@-]+$ && "${id}" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    docker image inspect "${id}" >/dev/null 2>&1 || return 1
    run "docker tag '${id}' '${image}'"
}

# Put back the host files a bundle upgrade replaced (record_bundle_rollback).
# tar replaces each file with a new one, so this script, which may be one
# of them, goes on reading the copy it started from.
restore_bundle_files() {
    [[ -f "${ROLLBACK_FILES}" ]] || return 0
    log "Putting back the host files the bundle replaced"
    if $DRY_RUN; then
        echo "  DRY-RUN: tar -xf ${ROLLBACK_FILES}"
    else
        tar -xf "${ROLLBACK_FILES}" --no-same-owner
    fi
}

# Put docker-compose.yml and deploy/ back where they were before an image
# upgrade moved them (PREV_HOST_REF, PREV_HOST_BRANCH of the rollback file).
restore_host_files() {
    [[ -d .git && "${PREV_HOST_REF:-}" =~ ^[0-9a-f]{40,64}$ ]] || return 0
    if [[ "$(git rev-parse HEAD)" == "${PREV_HOST_REF}" ]]; then return 0; fi
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        warn "files of this checkout were edited, so docker-compose.yml and deploy/ are not moved back to ${PREV_HOST_REF:0:12}"
        return 0
    fi
    log "Moving host files back to ${PREV_HOST_REF:0:12}"
    # Back onto the branch it was on, so `git pull` keeps working there.
    local branch=""
    if [[ "${PREV_HOST_BRANCH:-}" =~ ^[A-Za-z0-9._/][A-Za-z0-9._/-]*$ ]]; then
        branch="${PREV_HOST_BRANCH}"
    fi
    if [[ -n "${branch}" && "$(git rev-parse -q --verify "refs/heads/${branch}" 2>/dev/null || true)" == "${PREV_HOST_REF}" ]]; then
        # The branch still names that commit (the upgrade detached HEAD).
        run "git checkout --quiet '${branch}'"
    elif [[ -n "${branch}" && "$(git symbolic-ref -q --short HEAD 2>/dev/null || true)" == "${branch}" ]] \
        && git merge-base --is-ancestor "${PREV_HOST_REF}" HEAD 2>/dev/null \
        && git merge-base --is-ancestor HEAD "origin/$(default_branch)" 2>/dev/null; then
        # The upgrade moved the branch forward, and every commit it has is
        # on the remote: move it back. --keep refuses to lose a local edit.
        run "git reset --quiet --keep '${PREV_HOST_REF}'"
    else
        # A branch with commits of its own is not moved.
        run "git checkout --quiet --detach '${PREV_HOST_REF}'"
    fi
}

# ── Database snapshot ─────────────────────────────────────────────────
snapshot_db() {
    if $SKIP_BACKUP; then
        log "Skipping database snapshot (--skip-backup)"
        return
    fi
    stage snapshot
    # PostgreSQL is the only supported backend. A legacy SQLite install must
    # migrate first: the new app refuses to start on APP_DB_ENGINE=sqlite.
    local engine
    engine="$(env_get APP_DB_ENGINE)"
    engine="${engine:-postgres}"
    if [[ "${engine}" != "postgres" ]]; then
        die "APP_DB_ENGINE=${engine} in .env: Plexus runs on PostgreSQL only. Migrate with tools/migrate_sqlite_to_postgres.py (see docs/database-backends.md) and set APP_DB_ENGINE=postgres before upgrading"
    fi

    local stamp user db dest
    stamp="$(date +%Y%m%d-%H%M%S)"
    user="$(db_user)"
    db="$(db_name)"
    dest="${BACKUP_DIR}/db-${stamp}.sql.gz"
    log "Snapshotting Postgres → ${dest}"
    if $DRY_RUN; then
        echo "  DRY-RUN: docker compose exec -T postgres pg_dump -U ${user} ${db} | gzip > ${dest}"
    else
        # Created for the owner only (no subshell: a failure in one would
        # run the ERR trap twice).
        local mask
        mask="$(umask)"
        umask 077
        compose exec -T postgres pg_dump -U "${user}" "${db}" | gzip > "${dest}"
        umask "${mask}"
        log "  $(du -h "${dest}" | cut -f1)"
        DB_SNAPSHOT="${dest}"
    fi

    # Retain the last 10 upgrade snapshots; older ones go.
    if ! $DRY_RUN; then
        ls -1t "${BACKUP_DIR}" 2>/dev/null | tail -n +11 | while read -r old; do
            rm -f "${BACKUP_DIR}/${old}"
        done
    fi
}

# The database and its owner, as docker-compose.yml gives them to postgres.
db_user() { local v; v="$(env_get POSTGRES_USER)"; printf '%s\n' "${v:-plexus}"; }
db_name() { local v; v="$(env_get POSTGRES_DB)"; printf '%s\n' "${v:-plexus}"; }

# One statement against the maintenance database.
pg_admin() {
    compose exec -T postgres psql -q -X -v ON_ERROR_STOP=1 -U "$(db_user)" -d postgres -c "$1" >/dev/null
}

# ── Database restore ──────────────────────────────────────────────────
check_snapshot() {
    [[ -f "${RESTORE_FILE}" ]] || die "database snapshot ${RESTORE_FILE} not found"
    gzip -t "${RESTORE_FILE}" 2>/dev/null \
        || die "${RESTORE_FILE} is not a complete gzip file - nothing was changed"
}

# Load RESTORE_FILE into <db>_restore while the app runs on <db>, then stop
# the app and swap the names. The old database stays as <db>_before_restore,
# so a snapshot that is wrong costs no data. The caller starts the app.
restore_db() {
    local user db staging
    user="$(db_user)"
    db="$(db_name)"
    # Both go into SQL as quoted identifiers; the suffixes must fit in 63.
    [[ "${user}" =~ ^[A-Za-z_][A-Za-z0-9_]{0,62}$ && "${db}" =~ ^[A-Za-z_][A-Za-z0-9_]{0,47}$ ]] \
        || die "POSTGRES_USER / POSTGRES_DB in .env are not plain names - restore by hand (deploy/DEPLOYMENT.md, \"Restore\")"
    staging="${db}_restore"
    log "Loading ${RESTORE_FILE} into a new database (${staging}); the app stays on ${db} until it is complete"
    if $DRY_RUN; then
        echo "  DRY-RUN: createdb ${staging}, load the snapshot, stop plexus, rename ${db} to ${db}_before_restore and ${staging} to ${db}"
        return 0
    fi
    pg_admin "DROP DATABASE IF EXISTS \"${staging}\""
    compose exec -T postgres createdb -U "${user}" -O "${user}" -T template0 "${staging}"
    if ! gunzip -c "${RESTORE_FILE}" \
        | compose exec -T postgres psql -q -X -v ON_ERROR_STOP=1 -U "${user}" -d "${staging}" >/dev/null; then
        pg_admin "DROP DATABASE IF EXISTS \"${staging}\"" || true
        die "the snapshot did not load (above) - ${db} is unchanged"
    fi

    log "Stopping the app and putting the restored database in place"
    compose stop plexus
    pg_admin "DROP DATABASE IF EXISTS \"${db}_before_restore\""
    pg_admin "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('${db}', '${staging}') AND pid <> pg_backend_pid()"
    pg_admin "ALTER DATABASE \"${db}\" RENAME TO \"${db}_before_restore\""
    KEPT_DB="${db}_before_restore"
    if ! pg_admin "ALTER DATABASE \"${staging}\" RENAME TO \"${db}\""; then
        pg_admin "ALTER DATABASE \"${KEPT_DB}\" RENAME TO \"${db}\"" && KEPT_DB=""
        die "could not rename ${staging} to ${db}"
    fi
    log "Database restored from ${RESTORE_FILE##*/}. The one it replaced is kept as ${KEPT_DB}; once the app works, drop it:"
    log "  docker compose exec postgres dropdb -U ${user} ${KEPT_DB}"
}

# ── Record rollback target ────────────────────────────────────────────
record_rollback() {
    if $DRY_RUN; then return; fi
    # The snapshot of this upgrade, for --rollback --restore-db: relative to
    # the install, in the one form do_rollback accepts.
    local snapshot=""
    if [[ -n "${DB_SNAPSHOT}" ]]; then snapshot="state/backups/upgrades/${DB_SNAPSHOT##*/}"; fi
    if [[ "${MODE}" == "git" ]]; then
        # The commit, and what ran: the image id, and the image .env named
        # when the app did not run a local build (an --image or a bundle
        # install that is now updated from git). A rollback puts that image
        # back instead of building the commit again.
        local prev_ref prev_image_id prev_plexus_image
        prev_ref="$(git rev-parse HEAD)"
        prev_image_id="$(docker inspect --format='{{.Image}}' plexus-app 2>/dev/null || true)"
        prev_plexus_image="$(env_get PLEXUS_IMAGE)"
        [[ "${prev_image_id}" =~ ^sha256:[0-9a-f]{64}$ ]] || prev_image_id=""
        [[ "${prev_plexus_image}" =~ ^[A-Za-z0-9._/:@-]+$ ]] || prev_plexus_image=""
        cat > "${ROLLBACK_FILE}" <<EOF
PREV_MODE=git
PREV_REF=${prev_ref}
PREV_IMAGE_ID=${prev_image_id}
PREV_PLEXUS_IMAGE=${prev_plexus_image}
PREV_DB_SNAPSHOT=${snapshot}
PREV_AT=$(date -Iseconds)
EOF
    else
        # Capture the image the running container was created from: its
        # tag and its id (a tag like `edge` names another image after the
        # pull), and where the host files are.
        local prev_image prev_image_id prev_host_ref="" prev_host_branch=""
        prev_image="$(docker inspect --format='{{.Config.Image}}' plexus-app 2>/dev/null || true)"
        prev_image_id="$(docker inspect --format='{{.Image}}' plexus-app 2>/dev/null || true)"
        # Empty, or not an image reference (the test do_rollback applies).
        if [[ ! "${prev_image}" =~ ^[A-Za-z0-9._/:@-]+$ ]]; then
            warn "could not determine current image - rollback will not work"
            return
        fi
        if [[ -d .git ]]; then
            prev_host_ref="$(git rev-parse HEAD 2>/dev/null || true)"
            prev_host_branch="$(git symbolic-ref -q --short HEAD 2>/dev/null || true)"
        fi
        # Nothing goes in that is not plainly an image id, a commit id or a
        # simple branch name (git allows `$`, `;` and quotes in a branch
        # name), though the file is read as text at rollback, not run.
        [[ "${prev_image_id}" =~ ^sha256:[0-9a-f]{64}$ ]] || prev_image_id=""
        [[ "${prev_host_ref}" =~ ^[0-9a-f]{40,64}$ ]] || prev_host_ref=""
        [[ "${prev_host_branch}" =~ ^[A-Za-z0-9._/][A-Za-z0-9._/-]*$ ]] || prev_host_branch=""
        cat > "${ROLLBACK_FILE}" <<EOF
PREV_MODE=${MODE}
PREV_IMAGE=${prev_image}
PREV_IMAGE_ID=${prev_image_id}
PREV_HOST_REF=${prev_host_ref}
PREV_HOST_BRANCH=${prev_host_branch}
PREV_DB_SNAPSHOT=${snapshot}
PREV_AT=$(date -Iseconds)
EOF
        if [[ "${MODE}" == "bundle" ]]; then
            record_bundle_rollback
        fi
    fi
}

# A bundle can bring other postgres and nginx images and replaces the host
# files, and an offline host has no registry and no git to get the old ones
# back from: keep the ids of the images that run now (a loaded tag may name
# another image by now) and a copy of each file the bundle replaces.
record_bundle_rollback() {
    local service image id
    if [[ -n "$(bundle_info RUNNER_IMAGE)" ]]; then
        for service in builtin base; do
            id="$(docker image inspect --format '{{.Id}}' "plexus-environment/${service}:local" 2>/dev/null || true)"
            [[ "${id}" =~ ^sha256:[0-9a-f]{64}$ ]] || continue
            if [[ "$service" == builtin ]]; then
                echo "PREV_RUNNER_ID=$id" >> "${ROLLBACK_FILE}"
            else
                echo "PREV_RUNNER_BASE_ID=$id" >> "${ROLLBACK_FILE}"
            fi
        done
        if [[ -f /etc/systemd/system/plexus-runner-broker.service && -f deploy/plexus-runner-broker.py && -f deploy/systemd/plexus-runner-broker.service ]]; then
            echo PREV_BROKER=installed >> "${ROLLBACK_FILE}"
        elif [[ ! -f /etc/systemd/system/plexus-runner-broker.service ]]; then
            echo PREV_BROKER=absent >> "${ROLLBACK_FILE}"
        fi
    fi
    for service in postgres nginx; do
        image="$(docker inspect --format='{{.Config.Image}}' "plexus-${service}" 2>/dev/null || true)"
        id="$(docker inspect --format='{{.Image}}' "plexus-${service}" 2>/dev/null || true)"
        [[ "${image}" =~ ^[A-Za-z0-9._/:@-]+$ && "${id}" =~ ^sha256:[0-9a-f]{64}$ ]] || continue
        printf 'PREV_%s_IMAGE=%s\nPREV_%s_IMAGE_ID=%s\n' "${service^^}" "${image}" "${service^^}" "${id}" >> "${ROLLBACK_FILE}"
    done
    local files=() path
    while IFS= read -r path; do
        if [[ -f "${path}" ]]; then files+=("${path}"); fi
    done < <(bundle_files)
    rm -f "${ROLLBACK_FILES}"
    if (( ${#files[@]} )); then
        tar -cf "${ROLLBACK_FILES}" "${files[@]}"
    fi
}

# ── Apply the new code ────────────────────────────────────────────────
apply_git() {
    stage download
    log "Fetching from origin"
    run "git fetch --tags --prune origin"

    if [[ -z "${REF:-}" ]]; then
        # No --ref given: fast-forward the current branch to its upstream.
        # Stay *on* the branch (merge --ff-only) rather than checking out
        # origin/<branch>, which detaches HEAD and breaks the next
        # `git pull` in bootstrap.sh.
        local branch
        branch="$(git symbolic-ref -q --short HEAD || true)"
        if [[ -z "${branch}" ]]; then
            # Detached HEAD - earlier versions of this script left repos this
            # way. Re-attach to the remote's default branch.
            branch="$(git symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null || true)"
            branch="${branch#origin/}"
            [[ -n "${branch}" ]] || die "HEAD is detached and origin/HEAD is unset - run 'git checkout <branch>' or pass --ref"
            log "HEAD is detached - re-attaching to ${branch}"
            run "git checkout '${branch}'"
        fi
        log "No --ref given - fast-forwarding ${branch} to origin/${branch}"
        run "git merge --ff-only 'origin/${branch}'"
    elif $FORWARD_ONLY; then
        # The deploy scripts of this checkout run as root at the updater's
        # next request: the target is compared before the checkout moves,
        # and the checkout moves to that commit and no other (a branch of
        # the remote by its fetched tip, else a tag or a commit id).
        local target=""
        if ! $DRY_RUN; then
            target="$(git rev-parse -q --verify "refs/remotes/origin/${REF}^{commit}" 2>/dev/null                 || git rev-parse -q --verify "${REF}^{commit}" 2>/dev/null || true)"
            [[ -n "${target}" ]] || die "--ref '${REF}' names no commit of this repository"
            git merge-base --is-ancestor HEAD "${target}" 2>/dev/null                 || die "--forward-only: ${REF} is not ahead of the commit this checkout is on"
        fi
        # On a branch: move it forward, so `git pull` keeps working there.
        if git symbolic-ref -q HEAD >/dev/null 2>&1; then
            run "git merge --ff-only '${target:-${REF}}'"
        else
            run "git checkout --detach '${target:-${REF}}'"
        fi
    else
        run "git checkout '${REF}'"
        # If --ref named a branch, also ff to its tip. A tag/SHA checkout is
        # detached by design and there is nothing to pull.
        if git symbolic-ref -q HEAD >/dev/null 2>&1; then
            run "git pull --ff-only"
        fi
    fi

    # A previous --image deploy may have pinned PLEXUS_IMAGE in .env; clear
    # it so the build below is tagged plexus-app:local and `up` uses it.
    if [[ -n "$(env_get PLEXUS_IMAGE)" ]]; then
        log "Clearing PLEXUS_IMAGE from .env (switching back to local build)"
        if ! $DRY_RUN; then env_set PLEXUS_IMAGE ""; fi
    fi

    stage build
    log "Building plexus image"
    run "compose build plexus"
    # An existing runner image may still be tagged if this build fails.
    log "Building the Ansible run image"
    run "compose --profile environment build runner-environment" || warn "The Ansible run image did not build"
    if [[ ! -S state/runner/broker.sock ]]; then
        warn "For isolated Ansible runs, run sudo bash deploy/bootstrap.sh on the host to install the runner service"
    fi
}

apply_image() {
    [[ -n "${IMAGE}" ]] || die "--image requires a value"
    stage download
    log "Pulling ${IMAGE}"
    run "docker pull '${IMAGE}'"
    # docker-compose.yml sets `image: ${PLEXUS_IMAGE:-plexus-app:local}`.
    # Persisting the tag in .env (compose's interpolation source) means a
    # later plain `docker compose up -d` or `restart` keeps the pulled image
    # instead of falling back to a local build.
    if $DRY_RUN; then
        echo "  DRY-RUN: set PLEXUS_IMAGE=${IMAGE} in .env"
    else
        env_set PLEXUS_IMAGE "${IMAGE}"
    fi
    export PLEXUS_IMAGE="${IMAGE}"
    sync_host_files
}

# ── Host files of an image ────────────────────────────────────────────
# An image is the app only. The stack around it is described by files of
# this checkout: docker-compose.yml (ports, mounts, the network, the pinned
# nginx and postgres images), deploy/nginx.conf and the deploy scripts. An
# image built from a newer commit expects that commit's files.

# The commit an image was built from (PLEXUS_GIT_SHA, set by the CI build),
# or nothing.
image_commit() {
    local sha
    sha="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null \
        | sed -n 's/^PLEXUS_GIT_SHA=//p' | head -n1 || true)"
    if [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then printf '%s\n' "${sha}"; fi
}

default_branch() {
    local branch
    branch="$(git symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null || true)"
    branch="${branch#origin/}"
    printf '%s\n' "${branch:-main}"
}

# Move the checkout to the commit of ${IMAGE}. Never fatal: when the files
# cannot be moved safely they stay, a WARN line says why, and the upgrade
# goes on with the app image alone (what this script did before).
sync_host_files() {
    local sha edited branch
    if ! $SYNC_HOST_FILES; then
        log "Host files stay as they are (--no-host-files)"
        return 0
    fi
    stage host_files
    if [[ ! -d .git ]]; then
        log "Not a git checkout - docker-compose.yml and deploy/ stay as they are"
        return 0
    fi
    if $DRY_RUN; then
        echo "  DRY-RUN: move docker-compose.yml and deploy/ to the commit ${IMAGE} was built from"
        return 0
    fi
    sha="$(image_commit "${IMAGE}")"
    if [[ -z "${sha}" ]]; then
        warn "${IMAGE} does not name the commit it was built from - docker-compose.yml and deploy/ stay as they are"
        return 0
    fi
    if [[ "$(git rev-parse HEAD)" == "${sha}" ]]; then
        log "Host files are at ${sha:0:12} already"
        return 0
    fi
    edited="$(git status --porcelain --untracked-files=no)"
    if [[ -n "${edited}" ]]; then
        warn "files of this checkout were edited, so docker-compose.yml and deploy/ stay as they are and only the app image is updated. Edited:"
        printf '%s\n' "${edited}" | head -n 20 | sed 's/^/    /'
        warn "keep local settings in .env, undo the edits (git stash), then run: bash deploy/upgrade.sh --image ${IMAGE}"
        return 0
    fi
    log "Fetching from origin"
    if ! git fetch --quiet --prune --tags origin; then
        warn "could not fetch from origin - docker-compose.yml and deploy/ stay as they are"
        return 0
    fi
    # Only a commit of the remote's default branch or of a tag: the deploy
    # scripts of this checkout run as root at the next update, and a commit
    # id alone can name a commit that is on neither.
    branch="$(default_branch)"
    if ! git merge-base --is-ancestor "${sha}" "origin/${branch}" 2>/dev/null \
        && [[ -z "$(git tag --points-at "${sha}" 2>/dev/null || true)" ]]; then
        warn "commit ${sha:0:12} of ${IMAGE} is not on origin/${branch} or a tag - docker-compose.yml and deploy/ stay as they are"
        return 0
    fi
    if $FORWARD_ONLY && ! git merge-base --is-ancestor HEAD "${sha}" 2>/dev/null; then
        warn "commit ${sha:0:12} of ${IMAGE} is behind this checkout, and --forward-only never moves it back - docker-compose.yml and deploy/ stay as they are"
        return 0
    fi
    log "Moving host files (docker-compose.yml, deploy/) to ${sha:0:12}"
    # Stay on the branch when this is a fast-forward of it, so `git pull`
    # keeps working there. A branch that left the remote's history (a
    # rewritten remote, local commits) is not touched: HEAD is detached.
    if git symbolic-ref -q HEAD >/dev/null && git merge-base --is-ancestor HEAD "${sha}" 2>/dev/null; then
        if ! git merge --quiet --ff-only "${sha}"; then
            warn "could not move the checkout to ${sha:0:12} - docker-compose.yml and deploy/ stay as they are"
        fi
    elif ! git checkout --quiet --detach "${sha}"; then
        warn "could not move the checkout to ${sha:0:12} - docker-compose.yml and deploy/ stay as they are"
    fi
}

# ── Air-gapped bundle ─────────────────────────────────────────────────
# deploy/airgap/bundle.sh makes the bundle: images/*.tar, repo/ (the host
# files), BUNDLE_INFO (what it holds) and SHA256SUMS.

# A value of the bundle's BUNDLE_INFO, or nothing.
bundle_info() {
    { sed -n "s/^$1=//p" "${BUNDLE}/BUNDLE_INFO" 2>/dev/null || true; } | head -n1
}

# The host files of the bundle, relative to repo/ (and to this install).
bundle_files() {
    (cd "${BUNDLE}/repo" && find . -type f | sed 's|^\./||' | sort)
}

preflight_bundle() {
    [[ -f "${BUNDLE}/images/plexus.tar" && -f "${BUNDLE}/repo/docker-compose.yml" ]] \
        || die "${BUNDLE} is not an unpacked air-gapped bundle (no images/plexus.tar or repo/docker-compose.yml)"
    # The bundle's install.sh checked them already; run by hand, check here.
    if [[ "${PLEXUS_BUNDLE_VERIFIED:-}" != "1" ]]; then
        [[ -f "${BUNDLE}/SHA256SUMS" ]] || die "${BUNDLE} has no SHA256SUMS - build it again with deploy/airgap/bundle.sh"
        log "Checking the bundle's files against SHA256SUMS"
        (cd "${BUNDLE}" && sha256sum --quiet -c SHA256SUMS) \
            || die "files of ${BUNDLE} are damaged or were changed (SHA256SUMS) - copy the archive again"
    fi
    # Older bundles predate isolated runs. A new bundle must include both
    # the image archive and the host tools in the verified file list.
    if [[ -n "$(bundle_info RUNNER_IMAGE)" ]]; then
        local file
        for file in images/runner.tar repo/deploy/plexus-runner-broker.py \
            repo/deploy/systemd/plexus-runner-broker.service repo/deploy/plexus-environment.{py,sh}; do
            [[ -f "$BUNDLE/$file" ]] && awk -v path="$file" '$2 == path {found=1} END {exit !found}' "$BUNDLE/SHA256SUMS" \
                || die "Missing Ansible runner file or checksum: $file"
        done
        [[ "$PROJECT_ROOT" =~ ^/[a-zA-Z0-9_./-]+$ ]] || die "Unsupported install path for the runner service"
        if [[ -f /etc/systemd/system/plexus-runner-broker.service ]] && \
            ! grep -Fxq "WorkingDirectory=$PROJECT_ROOT" /etc/systemd/system/plexus-runner-broker.service; then
            die "The runner service belongs to another installation"
        fi
    elif [[ -e "$BUNDLE/images/runner.tar" ]]; then
        die "The bundle does not identify its Ansible runner image"
    fi
    # The tag bundle.sh saved the app image under.
    IMAGE="$(bundle_info PLEXUS_IMAGE)"
    IMAGE="${IMAGE:-plexus:airgap}"
    [[ "${IMAGE}" =~ ^[A-Za-z0-9._/:-]+$ ]] || die "BUNDLE_INFO names no usable image: ${IMAGE}"
    # docker load unpacks the layers next to the ones in use: about the size
    # of the tars again.
    local root need free
    root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
    if [[ -n "${root}" && -d "${root}" ]]; then
        need="$(du -sk "${BUNDLE}/images" | cut -f1)"
        free="$(df -Pk "${root}" | awk 'NR == 2 {print $4}')"
        if [[ "${need}" =~ ^[0-9]+$ && "${free}" =~ ^[0-9]+$ ]] && (( free < need )); then
            die "${root} has $((free / 1024)) MiB free, the bundle's images need about $((need / 1024)) MiB - free space (docker image prune) and run again"
        fi
    fi
}

install_bundle_runner() {
    local unit=plexus-runner-broker.service target stamp fingerprint
    target="/etc/systemd/system/$unit"
    stamp=state/runner-status/installed.sha256
    install -d -m 0755 -o root -g root state/runner state/runner-status
    sed "s|@INSTALL_DIR@|${PROJECT_ROOT}|g" "deploy/systemd/$unit" > "$target.tmp"
    chmod 0644 "$target.tmp"
    fingerprint="$(sha256sum deploy/plexus-runner-broker.py "$target.tmp")"
    # A repeated install must not interrupt jobs already in progress.
    if cmp -s "$target.tmp" "$target" && [[ -f "$stamp" && "$(<"$stamp")" == "$fingerprint" ]] \
        && systemctl is-active --quiet "$unit" && [[ -S state/runner/broker.sock ]]; then
        rm -f "$target.tmp"
        return
    fi
    mv -f "$target.tmp" "$target"
    systemctl daemon-reload
    systemctl enable "$unit"
    systemctl restart "$unit"
    for _ in {1..60}; do
        if [[ -S state/runner/broker.sock ]] && systemctl is-active --quiet "$unit"; then
            echo "$fingerprint" > "$stamp"
            return
        fi
        sleep 1
    done
    die "Ansible runner did not start; see journalctl -u $unit"
}

apply_bundle() {
    local tar
    stage download
    for tar in "${BUNDLE}"/images/*.tar; do
        log "Loading ${tar##*/}"
        if $DRY_RUN; then
            echo "  DRY-RUN: docker load -i ${tar}"
        else
            docker load -i "${tar}"
        fi
    done

    stage host_files
    log "Copying the bundle's host files (docker-compose.yml, the airgap override, deploy/)"
    if $DRY_RUN; then
        bundle_files | sed 's/^/  DRY-RUN: copy /'
    else
        # Files only (not the directory entries, whose owner and mode
        # would land on this install's folders), each as a new file (see
        # restore_bundle_files).
        local files=()
        mapfile -t files < <(bundle_files)
        tar -cf - -C "${BUNDLE}/repo" "${files[@]}" | tar -xf - --no-same-owner
    fi

    if $FIRST_INSTALL; then
        # .env (random database password) and the self-signed certificate,
        # each only when it does not exist yet.
        local new_env=false
        if [[ ! -f .env ]]; then new_env=true; fi
        log "Running deploy/setup.sh"
        run "bash deploy/setup.sh"
        if $new_env && ! $DRY_RUN && [[ -n "$(bundle_info RUNNER_IMAGE)" ]]; then
            env_set APP_ANSIBLE_ISOLATION required
        fi
    fi
    if $DRY_RUN; then
        echo "  DRY-RUN: set PLEXUS_IMAGE=${IMAGE}, COMPOSE_FILE and PLEXUS_UPDATE_CHANNEL in .env"
        return 0
    fi
    # The loaded app image: compose builds only when the named image is
    # absent, and it is there.
    env_set PLEXUS_IMAGE "${IMAGE}"
    # docker-compose.yml names postgres and nginx by digest, which a loaded
    # tar does not carry; the bundle's override names the loaded tags.
    # Compose reads COMPOSE_FILE from .env, so a plain `docker compose` in
    # this folder uses both.
    if [[ -f docker-compose.airgap.yml ]]; then
        env_set COMPOSE_FILE docker-compose.yml:docker-compose.airgap.yml
    fi
    # Nothing to check for updates offline (netcontrol/routes/admin_updates.py).
    # A value the operator set stays; an empty one (from .env.example)
    # counts as none.
    if [[ -z "$(env_get PLEXUS_UPDATE_CHANNEL)" ]]; then
        env_set PLEXUS_UPDATE_CHANNEL disabled
        log "Update checks disabled (PLEXUS_UPDATE_CHANNEL in .env)"
    fi
}

# ── Cutover + health wait ─────────────────────────────────────────────
cutover() {
    CUTOVER_STARTED=true
    stage restart
    log "Starting the stack from docker-compose.yml"
    # All services, not only plexus: compose recreates those whose image or
    # settings changed and leaves the others running, so with an unchanged
    # docker-compose.yml only the app container is replaced. nginx depends
    # on a healthy app (docker-compose.yml) and serves 502 during the swap.
    run "compose up -d"
    refresh_nginx_conf
}

# deploy/nginx.conf is mounted as one file. git replaces a changed file
# with a new one, the running container keeps the old one, and compose sees
# no change in the service. Compare what nginx has with what is on disk.
refresh_nginx_conf() {
    if $DRY_RUN || [[ ! -f deploy/nginx.conf ]]; then return 0; fi
    local in_container on_host
    in_container="$(docker exec plexus-nginx sha256sum /etc/nginx/conf.d/default.conf 2>/dev/null | cut -d' ' -f1 || true)"
    on_host="$(sha256sum deploy/nginx.conf | cut -d' ' -f1)"
    if [[ -n "${in_container}" && "${in_container}" != "${on_host}" ]]; then
        log "deploy/nginx.conf changed - recreating nginx"
        compose up -d --force-recreate --no-deps nginx
    fi
}

# One request to the app through nginx, sent from the app container (it
# has Python; the host may have no curl). Over the compose network, so a
# changed host port does not matter; the certificate is for the public
# name, not for "nginx", so it is not checked.
PROXY_PROBE="import ssl, urllib.request; urllib.request.urlopen('https://nginx/api/health', timeout=4, context=ssl._create_unverified_context())"

verify_proxy() {
    if $DRY_RUN; then return 0; fi
    # An install that fronts the app with something else has no such container.
    docker inspect plexus-nginx >/dev/null 2>&1 || return 0
    log "Checking the app through nginx (up to ${PROXY_TIMEOUT}s)"
    local elapsed=0 reloaded=false
    while (( elapsed < PROXY_TIMEOUT )); do
        if docker exec plexus-app python -c "${PROXY_PROBE}" >/dev/null 2>&1; then
            log "  nginx reaches the app after ${elapsed}s"
            return 0
        fi
        if ! $reloaded && (( elapsed >= 9 )); then
            # nginx looked the app's address up when it started; a replaced
            # app container can have another one.
            log "  not yet - reloading nginx"
            docker exec plexus-nginx nginx -s reload >/dev/null 2>&1 || true
            reloaded=true
        fi
        sleep 3
        elapsed=$((elapsed + 3))
    done
    die "nginx does not reach the app within ${PROXY_TIMEOUT}s - check 'docker compose logs nginx'"
}

wait_healthy() {
    if $DRY_RUN; then return; fi
    stage health
    log "Waiting for /api/health (up to ${HEALTHCHECK_TIMEOUT}s)"
    local elapsed=0
    while (( elapsed < HEALTHCHECK_TIMEOUT )); do
        if docker exec plexus-app python -c \
            "import urllib.request,sys; urllib.request.urlopen('http://localhost:8080/api/health', timeout=4)" \
            >/dev/null 2>&1; then
            log "  healthy after ${elapsed}s"
            return 0
        fi
        sleep 3
        elapsed=$((elapsed + 3))
    done
    die "plexus did not report healthy within ${HEALTHCHECK_TIMEOUT}s - check 'docker compose logs plexus'"
}

# ── Old app images ────────────────────────────────────────────────────
# A load, a pull or a build moves the tag to the new image; the one before
# stays on disk without a tag (about 1 GB each) and nothing else removes
# it. After a healthy upgrade, remove the untagged app images (those with
# PLEXUS_GIT_SHA in their environment, see the Dockerfile) except the one
# that runs and the one the rollback record goes back to. postgres, nginx
# and every other image stay. Never fatal.
prune_app_images() {
    if $DRY_RUN || $FIRST_INSTALL; then return 0; fi
    local running keep="" id env removed=0
    running="$(docker inspect --format='{{.Image}}' plexus-app 2>/dev/null || true)"
    # Without the id of what runs there is no telling what is unused.
    [[ "${running}" =~ ^sha256:[0-9a-f]{64}$ ]] || return 0
    if [[ -f "${ROLLBACK_FILE}" ]]; then
        keep="$({ sed -n 's/^PREV_IMAGE_ID=//p' "${ROLLBACK_FILE}" || true; } | head -n1)"
    fi
    while IFS= read -r id; do
        [[ "${id}" =~ ^sha256:[0-9a-f]{64}$ && "${id}" != "${running}" && "${id}" != "${keep}" ]] || continue
        env=$'\n'"$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${id}" 2>/dev/null || true)"
        [[ "${env}" == *$'\n'PLEXUS_GIT_SHA=* ]] || continue
        # Not forced: an image a container still uses stays.
        if docker image rm "${id}" >/dev/null 2>&1; then
            removed=$((removed + 1))
        fi
    done < <(docker images --no-trunc --quiet --filter dangling=true 2>/dev/null || true)
    if (( removed )); then
        log "Removed ${removed} old app image(s); kept the running one and the one --rollback goes back to"
    fi
}

# ── Failure handler ───────────────────────────────────────────────────
rollback_hint() {
    local rc="$1"
    # Only meaningful once record_rollback has run and we are not rolling
    # back already (a failed rollback has nothing further to offer), and
    # not after a restore, which changed no code.
    if [[ -f "${ROLLBACK_FILE}" ]] && ! $DRY_RUN && ! $ROLLBACK && ! $RESTORE_DB; then
        echo "" >&2
        echo "════════════════════════════════════════════════════════════════" >&2
        echo "  Upgrade failed (exit ${rc}). Rollback target captured at:" >&2
        echo "    ${ROLLBACK_FILE}" >&2
        echo "  To roll back:" >&2
        echo "    bash deploy/upgrade.sh --rollback" >&2
        if [[ -n "${DB_SNAPSHOT}" ]]; then
            echo "  --rollback restores the code/image only. If the new version already" >&2
            echo "  changed the database, put this upgrade's snapshot back as well:" >&2
            echo "    bash deploy/upgrade.sh --rollback --restore-db" >&2
        fi
        echo "════════════════════════════════════════════════════════════════" >&2
    fi
}
# Every failure ends here (the ERR trap and die). Once containers may have
# been replaced, the previous version is put back: an update started from
# the web UI has nobody at a shell, and the UI is down with the app.
fail() {
    local rc="$1" rollback_rc
    trap - ERR
    if $CUTOVER_STARTED && $AUTO_ROLLBACK && ! $ROLLBACK && ! $DRY_RUN && [[ -f "${ROLLBACK_FILE}" ]]; then
        CUTOVER_STARTED=false
        echo "" >&2
        log "The new version did not come up. The end of its log:"
        docker logs --tail 40 plexus-app 2>&1 | sed 's/^/    /' || true
        # One marker for the whole way back: the steps of the rollback are
        # not steps of this run's plan.
        stage rollback
        STAGES_QUIET=true
        log "Putting the previous version back"
        # A subshell: a failure in there (die, set -e) must come back here.
        # Not as the condition of an `if`, where set -e would be off.
        set +e
        ( set -e; ROLLBACK=true; do_rollback )
        rollback_rc=$?
        set -e
        if [[ ${rollback_rc} -eq 0 ]]; then
            # What runs now is what the record names: nothing to go back to.
            rm -f "${ROLLBACK_FILE}" "${ROLLBACK_FILES}"
            echo "" >&2
            echo "════════════════════════════════════════════════════════════════" >&2
            echo "  Upgrade failed and the previous version was put back." >&2
            if [[ -n "${DB_SNAPSHOT}" ]]; then
                echo "  If the new version changed the database before it stopped and" >&2
                echo "  the previous one misbehaves, put the snapshot from before the" >&2
                echo "  upgrade back:" >&2
                echo "    bash deploy/upgrade.sh --restore-db state/backups/upgrades/${DB_SNAPSHOT##*/}" >&2
            fi
            echo "════════════════════════════════════════════════════════════════" >&2
            exit "${EXIT_ROLLED_BACK}"
        fi
        echo "ERROR: the previous version could not be put back either (exit ${rollback_rc})" >&2
    fi
    if $FIRST_INSTALL; then
        # Nothing ran before: what is there to see is why this did not start.
        if $CUTOVER_STARTED; then
            docker compose ps -a 2>&1 | sed 's/^/    /' || true
            log "The end of the app's log:"
            docker logs --tail 60 plexus-app 2>&1 | sed 's/^/    /' || true
        fi
        exit "${rc}"
    fi
    if [[ -n "${KEPT_DB}" ]]; then
        echo "The database from before the restore is kept as ${KEPT_DB}." >&2
    fi
    rollback_hint "${rc}"
    exit "${rc}"
}
on_failure() {
    fail $?
}
trap on_failure ERR

# ── Main ──────────────────────────────────────────────────────────────
preflight

if $ROLLBACK; then
    stages restore restart health
    do_rollback
    exit 0
fi
if $RESTORE_DB; then
    stages restore restart health
    check_snapshot
    stage restore
    restore_db
    cutover
    wait_healthy
    verify_proxy
    log "Database restore complete"
    exit 0
fi

if [[ "${MODE}" == "bundle" ]]; then
    BUNDLE_VERSION="$(bundle_info PLEXUS_VERSION)"
fi
echo ""
echo "═══════════════════════════════════════════════════"
if $FIRST_INSTALL; then echo "  Plexus Install"; else echo "  Plexus Upgrade"; fi
echo "  mode:    ${MODE}"
[[ "${MODE}" == "git" ]] && echo "  ref:     ${REF:-<latest of current branch>}"
[[ "${MODE}" == "image" ]] && echo "  image:   ${IMAGE}"
[[ "${MODE}" == "bundle" ]] && echo "  bundle:  ${BUNDLE} (${BUNDLE_VERSION:-version unknown})"
echo "  dry-run: ${DRY_RUN}"
echo "═══════════════════════════════════════════════════"
echo ""

plan=()
if ! $SKIP_BACKUP; then plan+=(snapshot); fi
plan+=(download)
if [[ "${MODE}" == "git" ]]; then
    plan+=(build)
elif [[ "${MODE}" == "bundle" ]] || $SYNC_HOST_FILES; then
    plan+=(host_files)
fi
stages "${plan[@]}" restart health

snapshot_db
if ! $FIRST_INSTALL; then record_rollback; fi

case "${MODE}" in
    git) apply_git ;;
    image) apply_image ;;
    bundle) apply_bundle ;;
esac

cutover
wait_healthy
verify_proxy
if [[ "$MODE" == bundle && -n "$(bundle_info RUNNER_IMAGE)" ]] && ! $DRY_RUN; then
    docker image inspect plexus-environment/builtin:local plexus-environment/base:local >/dev/null
    install_bundle_runner
fi
prune_app_images

echo ""
echo "═══════════════════════════════════════════════════"
if $FIRST_INSTALL; then echo "  Install complete"; else echo "  Upgrade complete"; fi
[[ "${MODE}" == "git" ]] && echo "  now at: $(git rev-parse --short HEAD) ($(git log -1 --format=%s | head -c 80))"
[[ "${MODE}" == "image" ]] && echo "  now at: ${IMAGE}"
[[ "${MODE}" == "bundle" ]] && echo "  now at: ${BUNDLE_VERSION:-${IMAGE}}"
if ! $FIRST_INSTALL; then echo "  rollback: bash deploy/upgrade.sh --rollback"; fi
echo "═══════════════════════════════════════════════════"
