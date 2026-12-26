---
name: bump-dependencies
description: Use when updating Plexus Python or npm dependencies, merging or replacing a Dependabot pull request, answering a pip-audit or npm audit failure, or bumping a GitHub Action, base image or Node/Python version.
---

# Bump dependencies

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/operations.md`: "Image (`Dockerfile`)", "`scripts/` and `tools/`",
  "Gotchas" (`agent-index/generated/sections/operations.md`).
- `agent-index/testing-and-ci.md`: "`ci.yml` jobs and steps"
  (`agent-index/generated/sections/testing-and-ci.md`).
- Files: `DEVSETUP.md` "Updating dependencies", `.github/dependabot.yml`,
  `tests/test_supply_chain.py`, `tools/check_requirements_lock.py`.

## Python

1. Edit `requirements.txt` (runtime), `requirements-dev.txt` (tools, mypy
   stubs) or `requirements-cloud.txt`. A transitive pin raised for an advisory
   gets a floor with a comment naming the advisory: in `requirements.txt`
   when the app pulls it in, in `requirements-dev.txt` when only a dev tool
   does (`pygments`, for pytest). pip-audit has no ignore list: fix it, never
   excuse it.
2. Unless only `requirements-dev.txt` changed (dev tools have no lock),
   regenerate `requirements-lock.txt`, then `requirements-cloud-lock.txt`, with
   the commands in their headers (also in `DEVSETUP.md`). uv keeps existing
   pins; pass `--upgrade-package <name>` to move one.
3. Both locks must pin a shared package the same; if a cloud SDK refuses the
   base version, cap it in `requirements.txt`. Run
   `python tools/check_requirements_lock.py`.
4. Locks target Python 3.14 (`Dockerfile`, `mypy.ini`, the ci.yml matrix):
   check a compiled package has a 3.14 Linux wheel.
5. `requirements-pip.txt` is pip itself, hash-pinned for the image.

## Frontend

1. In `netcontrol/static/frontend`: edit `package.json`, run `npm install` to
   update `package-lock.json`, then `npm ci`, `npm run audit:gate`, `npm run
   lint`, `npm run typecheck`, `npm test`, `npm run build`.
2. An advisory with no fix goes in
   `netcontrol/static/frontend/audit-allowlist.json` with id, package, reason
   and recheck_by; remove an entry npm audit no longer reports (the gate fails).
3. Node is 26 in the `Dockerfile` build stage, `setup-node` in ci.yml and
   `DEVSETUP.md`; move them together.

## Actions and images

1. Every `uses:` in `.github/workflows/*.yml` is a 40-hex SHA with a `# vX.Y.Z`
   comment; Dockerfile and `docker-compose.yml` images are `tag@sha256:`.
   `tests/test_supply_chain.py` enforces both and `--require-hashes` installs.
2. A Dependabot group that fails one package: apply the rest, add an
   `ignore` with its reason to `.github/dependabot.yml`.

## Major versions

Read the upstream changelog, grep the usages, run the covering tests. A
deliberate hold (a `<N` cap) gets its reason next to it.

Record bumps in the commit body (`build(deps): ...`), not `CHANGELOG.md`.

Finish: `python tools/verify.py` (it rebuilds the agent index).
