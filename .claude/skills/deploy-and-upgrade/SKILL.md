---
name: deploy-and-upgrade
description: Use when changing how Plexus is deployed or upgraded - Dockerfile, compose, nginx, deploy/ scripts, rollback, the air-gap bundle, in-app Install updates, first-boot defaults, an env var - or bumping the version and cutting a release.
---

# Change the deployment, upgrade or release path

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/operations.md`: "Image", "Compose", "deploy/", "In-app updates",
  "Environment variables", "Versioning and release notes", "Gotchas"
  (`agent-index/generated/sections/operations.md`).
- Operator docs: `deploy/DEPLOYMENT.md`, `deploy/airgap/README.md`.
- Code: `deploy/upgrade.sh`, `deploy/plexus-updater.sh`, `deploy/setup.sh`,
  `deploy/airgap/bundle.sh`, `deploy/airgap/install.sh`,
  `netcontrol/routes/admin_updates.py`, `netcontrol/version.py`.

## Steps

1. A new env var: add it to `.env.example`, the compose `environment:` if the
   container needs it, "Full .env Reference" in `deploy/DEPLOYMENT.md`, and the
   operations.md table. A new service, volume or directory: also the
   entrypoint `deploy/docker-entrypoint.sh`, `.dockerignore`, and `ci.yml`.
2. Upgrade safety: `deploy/upgrade.sh` snapshots the DB under
   state/backups/upgrades before it migrates, gates on health, writes a
   rollback record and rolls back to the image that ran, not a rebuild.
   Keep `--rollback` and `--restore-db` working.
3. In-app updates: the app only writes request.json; `deploy/plexus-updater.sh`
   runs as root and calls `upgrade.sh`. Never give the app a Docker socket.
4. First boot lives in `_ensure_default_admin()`; the self-signed cert in
   `deploy/setup.sh` keeps its CN within 64 chars.
5. Run the CI deploy checks: `docker compose config --no-env-resolution --quiet`
   (also `--profile geoip` and with `deploy/ubuntu-host-monitor.compose.yml`),
   `shellcheck --severity=warning deploy/*.sh deploy/airgap/*.sh`, and
   `systemd-analyze verify` on the units under `deploy/systemd/`. Name the ones
   not run here. CI's update check is `tools/upgrade_check.py --from-ref <ref>`.
6. Tests: `tests/test_upgrade_script.py`, `tests/test_airgap_install.py` (bash
   via `tests/shell_harness.py`), `tests/test_admin_updates.py`,
   `tests/test_deploy_hardening.py`, `tests/test_supply_chain.py`.
   `.github/workflows/airgap.yml` runs the full offline install when deploy
   files change.
7. Version bump (`chore(release)`): change `VERSION`, `_FALLBACK_VERSION` and
   the version comment in `Dockerfile` together; rename `## Unreleased` in
   `CHANGELOG.md` to `## X.Y.Z - YYYY-MM-DD`. Run
   `python tools/check_release_consistency.py`.
8. Release: tag `vX.Y.Z` on a commit CI passed. `.github/workflows/release.yml`
   waits for CI, runs trivy (fixed HIGH or CRITICAL fails), publishes the
   image and attaches the air-gap bundle. Fix a scan failure in the
   `Dockerfile` (base digest, apt upgrade).
9. Add a `CHANGELOG.md` line under `## Unreleased`; operators read it.

Finish: `python tools/verify.py`.
