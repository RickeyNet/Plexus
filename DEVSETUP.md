# Developer Setup (Docker + Postgres)

How to run Plexus locally so that what you test matches what the VM runs.
PostgreSQL in Docker is the only supported way to run or develop Plexus, on
Windows (Docker Desktop) or in WSL2.

## Why this exists

The deployed stack (`docker-compose.yml`) is PostgreSQL 16 + nginx (TLS, HSTS,
Secure cookies, `FORWARDED_ALLOW_IPS` trusting nginx only) + the hashed `requirements-lock.txt` +
the cloud SDKs (`INSTALL_CLOUD_SDKS=true`). A bare `python templates/run.py`
without that setup differs from it in ways that hide real bugs:

- **Framework versions.** A local `pip install` can lag the lock (for example
  starlette 0.52 locally vs 1.6.0 pinned).
- **The SQL translation layer.** Queries are written in a portable
  SQLite-style dialect and translated for Postgres in `routes/database.py`:
  `lastrowid` only works for tables listed in `_INSERT_ID_TABLES`, `LIKE` is
  case-sensitive, and datetime math goes through the translator. Plexus has no
  SQLite engine any more (only `tools/migrate_sqlite_to_postgres.py` reads
  legacy SQLite files), so the app and the test suite both need Postgres.
- **Missing cloud SDKs.** Cloud Visibility Discover and pulls take the
  "SDK not installed" branch.
- **No reverse proxy.** No HTTPS/HSTS/CSP, and the client IP is always
  `127.0.0.1`, so rate limits and lockouts behave differently.
- **Vite dev server is not the built bundle.** `tsc` errors fail the Docker
  build but not `npm run dev`.

So develop against the same pieces, using two loops: Loop A (the full stack)
and Loop B (Postgres in Docker, app from source). On Windows use Docker Desktop
with a Windows venv (next section); WSL2 (Ubuntu 24.04) is the alternative.

**Pick one path per checkout:**

- **Windows path:** Docker Desktop + a Windows venv + PowerShell. The repo,
  venv, Node and editor all live on the Windows side. No Ubuntu distro needed.
- **WSL2 path:** clone again inside Ubuntu and use the Linux toolchain there
  (Python, Node, Docker all inside WSL).

Don't mix them for one checkout (for example a Windows venv plus WSL Node on
the same `node_modules`).

## Windows: Docker Desktop + Windows venv

Everything here runs on the Windows side. Ubuntu (or any other WSL distro) is
not needed: Docker Desktop runs its engine in its own hidden WSL2 distro,
`docker-desktop`, which is what `wsl -l -v` lists. The
`wsl --install --no-distribution` step below only installs the WSL2 kernel for
that backend. Installing Ubuntu is only for the separate WSL2 path.

### One-time prerequisites

In PowerShell **as Administrator**:

```powershell
wsl --install --no-distribution     # WSL2 kernel for Docker Desktop's backend
winget install -e --id Docker.DockerDesktop
```

Reboot, start Docker Desktop, then check from a normal PowerShell:

```powershell
docker compose version
```

Docker Desktop needs a paid subscription at larger companies; Podman Desktop is
the free alternative.

Install Python 3.14 and Node 26 if they are missing. Node is only needed for
the frontend (Vite, `npm run build`). After `winget install`, open a new
terminal so `python` and `node` are on PATH.

```powershell
winget install -e --id Python.Python.3.14
winget install -e --id OpenJS.NodeJS.LTS
```

You also need Git for Windows (it provides Git Bash for `deploy/setup.sh`).

Create the venv (skip the first line if `.venv` already exists) and install
the dependencies with pip. `uv` is not needed on Windows; `requirements-dev.txt`
installs it into the venv for regenerating the lock.

```powershell
python3.14 -m venv .venv     # classic installer with the py launcher: py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --require-hashes -r requirements-lock.txt
python -m pip install -r requirements-dev.txt -r requirements-cloud.txt
```

The lock is compiled with `--universal`, so it installs on Windows as is
(`python-ldap` and `uvloop` carry Linux-only markers and are skipped).

To have Topology HTML exports carry the offline path tracer, vendor the
Pyodide runtime once (`netcontrol/static/vendor/`, not committed; see
`deploy/DEPLOYMENT.md`, "Pyodide runtime for the Topology HTML export"):

```powershell
python scripts/fetch_pyodide.py
```

### One command: `scripts\dev-up.ps1`

Once `.env`, `.venv` and Docker Desktop exist (steps below), the whole loop is:

```powershell
.\scripts\dev-up.ps1              # add -Port 8081 if 8080 is taken
```

It starts the dev Postgres and waits for its healthcheck, dot-sources
`scripts\dev-env.ps1`, runs `npm ci` if `node_modules` is missing, then opens
two windows: `python templates/run.py --reload` (backend hot-reloads on save)
and `npm run dev` (Vite HMR at `http://localhost:5173/`). No image build is
involved; rebuild the container only to re-verify the full stack before
shipping. `-NoFrontend` / `-NoBackend` skip a window. Before pushing, run
`.\scripts\check.ps1` (see "Tests and checks"). The manual steps it wraps:

### Loop (Postgres in Docker, app from source)

1. Run `deploy/setup.sh` once to create `.env` (it holds `POSTGRES_PASSWORD`)
   and `certs/`. Run it from **Git Bash** (Start menu "Git Bash", or
   right-click the repo folder > "Open Git Bash here"):
   ```bash
   bash deploy/setup.sh
   ```
   Do not type `bash` in PowerShell: there it resolves to
   `C:\Windows\System32\bash.exe`, the WSL launcher, which tries to start a
   WSL distro instead. To run it from PowerShell, call Git's bash by full path
   (per-user Git install; a machine-wide install is under
   `C:\Program Files\Git` instead):
   ```powershell
   & "$env:LOCALAPPDATA\Programs\Git\bin\bash.exe" deploy/setup.sh
   ```
   If Git Bash fails with `Permission denied` / `Exit 126` or "Access is
   denied", endpoint policy is blocking `bash.exe`; see Troubleshooting.
   The script is idempotent: it skips `.env` and `certs/` if they already
   exist, so rerunning is harmless. If Docker is not installed yet it stops at
   its Docker check, but `.env` and `certs/` are already created.
2. Start Postgres, load the dev environment and run the app (PowerShell, repo
   root):
   ```powershell
   docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
   . .\scripts\dev-env.ps1
   python templates/run.py
   ```
   Use `scripts\dev-env.ps1`; `scripts/dev-env.sh` is for Linux shells. It
   reads `POSTGRES_PASSWORD` (and `POSTGRES_USER` / `POSTGRES_DB`) from
   `.env`, sets `APP_DB_ENGINE=postgres`, `APP_ENV=dev` and
   `APP_DATABASE_URL` (host `127.0.0.1`), and activates `.venv`. Dot-source it
   (the leading `. `) so the variables stay in your session. If PowerShell
   refuses to run scripts, run
   `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

   If port 8080 is taken (other Windows software can hold it; Adobe Connect
   is one example), run the backend on another port:
   ```powershell
   python templates/run.py --port 8081
   ```

   The output can go to a file or a pipe
   (`python templates/run.py *> plexus.log`). Windows Python then writes
   in the ANSI code page, which has no box-drawing characters, so the
   startup banner is drawn with `+`, `=` and `|` there; in a terminal it
   keeps its box. No `PYTHONUTF8` or `PYTHONIOENCODING` setting is needed.
3. In a second PowerShell, start the Vite dev server (repo root):
   ```powershell
   cd netcontrol\static\frontend
   $env:PLEXUS_BACKEND_URL = 'http://127.0.0.1:8081'   # only if backend is not on 8080
   npm ci
   npm run dev
   ```
   Open `http://localhost:5173/` and log in as `admin` /
   `netcontrol` (no forced password change under `APP_ENV=dev`). Vite proxies
   `/api`, `/static` and `/ws` to `PLEXUS_BACKEND_URL` (default
   `http://127.0.0.1:8080`).

### Full stack on Windows

`docker compose up --build -d` works the same as in WSL2 or on a VM; follow
Loop A. Run `setup.sh` from Git Bash as in step 1 above. The other Loop A
commands are plain `docker compose` and run from PowerShell too. Instead of
the `sed` line, edit `.env` by hand and set
`APP_CORS_ORIGINS=https://localhost`.

## WSL2 prerequisites (Ubuntu 24.04)

1. **Clone into the WSL filesystem** (`~/code/plexus`), not `/mnt/c/...`. Bind
   mounts and file watching across the Windows boundary are slow, and you risk
   picking up Windows-built `node_modules`.
2. **Docker Engine + compose plugin** from Docker's apt repository; follow
   `deploy/DEPLOYMENT.md`, "Step 1: Install Docker" (Ubuntu's `docker.io`
   package lacks compose). Then add yourself to the `docker` group and re-login
   (or run `newgrp docker`):
   ```bash
   sudo usermod -aG docker $USER
   ```
   Docker Engine inside WSL needs systemd. Add this to `/etc/wsl.conf`:
   ```ini
   [boot]
   systemd=true
   ```
   then run `wsl --shutdown` from Windows, reopen the shell and check with
   `systemctl is-system-running`. Alternative: Docker Desktop with WSL
   integration enabled for your distro.
3. **Python 3.14** (Ubuntu 24.04 ships 3.12; the code uses 3.14-only syntax):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   uv python install 3.14
   ```
4. **Node 26 via nvm inside WSL.** Never run `npm ci` with the Windows `node`
   from `/mnt/c` (it is first on PATH in a default WSL shell):
   ```bash
   curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
   exec bash
   nvm install 26
   ```

## Loop A: full stack (what the VM runs)

1. Generate `.env` (random secrets) and self-signed certs in `certs/`, point
   CORS at localhost, then build and start:
   ```bash
   bash deploy/setup.sh
   sed -i 's|^APP_CORS_ORIGINS=.*|APP_CORS_ORIGINS=https://localhost|' .env
   docker compose up --build -d
   docker compose logs -f plexus
   ```
2. Open `https://localhost`, accept the certificate warning, log in as
   `admin` with the one-time password `setup.sh` printed (also
   `PLEXUS_INITIAL_ADMIN_PASSWORD` in `.env`) and change it (forced).
3. Rebuild after code changes, or reset everything including the database:
   ```bash
   docker compose up --build -d plexus
   docker compose down -v
   ```

Notes:

- `.env` sets `APP_COOKIE_SECURE=true`, so logging in over plain
  `http://127.0.0.1:8080` silently fails (the browser drops the Secure
  cookie). Use `https://localhost`, or set `APP_COOKIE_SECURE=false`.
- Compose always runs on Postgres: its `environment:` block overrides `.env`.
- By default the container has its own encryption key, not the one a run
  from source uses. See "One database, two key files" below before switching
  loops; two lines in `.env` give both loops one key.

## Loop B: fast loop (Postgres in Docker, app from source)

1. Run `bash deploy/setup.sh` once so `.env` exists (it holds
   `POSTGRES_PASSWORD`).
2. Start Postgres, create the venv, install dependencies and run the app:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
   uv venv --python 3.14 .venv && source .venv/bin/activate
   uv pip install --require-hashes -r requirements-lock.txt
   uv pip install -r requirements-dev.txt -r requirements-cloud.txt
   source scripts/dev-env.sh
   python templates/run.py
   ```
   `scripts/dev-env.sh` exports `APP_DB_ENGINE=postgres`, `APP_ENV=dev` and
   `APP_DATABASE_URL` (built from `.env`, host `127.0.0.1`) and activates
   `.venv`. `scripts/dev-env.ps1` is the PowerShell equivalent.
3. In a second shell, start the Vite dev server:
   ```bash
   cd netcontrol/static/frontend && npm ci && npm run dev
   ```
   Open `http://localhost:5173/`; `/api`, `/static` and `/ws` are
   proxied to the backend on 8080. Without Vite, run `npm run build` and open
   `http://127.0.0.1:8080/`.

Why it looks like this:

- `templates/run.py` does not read `.env`; the variables must be exported,
  which is what `scripts/dev-env.sh` and `scripts/dev-env.ps1` do.
- `.env` sets `APP_DATABASE_URL` with host `postgres` (the compose network
  name); from the host the database is at `127.0.0.1`.
- The hashed lock goes in its own install: `--require-hashes` cannot be mixed
  with the unhashed dev/cloud requirement files.
- `APP_ENV=dev` bootstraps `admin` / `netcontrol` without a forced password
  change.
- `docker-compose.dev.yml` publishes Postgres on `127.0.0.1:5432` and mounts
  the repository's `netcontrol.key` into the app container. `up -d postgres`
  starts Postgres only, so the mount has no effect in this loop. The file is
  never auto-loaded: pass it with `-f`, or name it in `COMPOSE_FILE` (see
  "One database, two key files").

Optionally, keep a shortcut in `~/.bashrc` (run it from the repo root):

```bash
plexus-dev() { source scripts/dev-env.sh; }
```

Loop B skips nginx and HTTPS, so run Loop A before shipping.

## One database, two key files

Both loops use the same Postgres (the `plexus-postgres` container), but by
default each has its own encryption key for stored secrets (source API keys,
device credentials, SNMP and notification secrets):

| Loop | Key file |
|---|---|
| App from source (`scripts\dev-up.ps1`, `python templates/run.py`) | `netcontrol.key` in the repository root |
| App in the container (`docker compose up --build -d`) | `/app/state/netcontrol.key` in the `plexus-db` volume |

A secret saved in one loop cannot be decrypted in the other. After a switch,
sources report `The stored API key cannot be decrypted`, jobs fail with
`Failed to decrypt credential`, and nothing is lost: the values are still in
the database, readable with the key they were saved with.

### One key for both loops

`docker-compose.dev.yml` mounts the repository's `netcontrol.key` read-only
over the container's key, so both loops encrypt and decrypt with the same
key. Add these two lines to `.env`, and every plain `docker compose` command
loads the override (the same two lines work on Windows, Linux and macOS):

```ini
COMPOSE_PATH_SEPARATOR=:
COMPOSE_FILE=docker-compose.yml:docker-compose.dev.yml
```

Then start the stack as usual; the app container is recreated with the mount:

```bash
docker compose up --build -d
```

Without the two lines, pass both files on each command:
`docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d`.

Before the first start with the override, choose the key both loops keep.
Secrets saved with the other key have to be entered again.

- **The key of the run from source:** nothing to do, it is the one that gets
  mounted.
- **The key of the container:** put it in the repository first (PowerShell or
  bash, repository root, stack running without the override):
  ```bash
  cp netcontrol.key netcontrol.source.key     # keep the key of the run from source
  docker cp plexus-app:/app/state/netcontrol.key netcontrol.key
  ```

What to know:

- `netcontrol.key` must exist in the repository root before the container
  starts. A run from source creates it; the commands above copy the
  container's key there. When the file is missing, Docker Engine on Linux
  refuses to start the container (`bind source path does not exist`), but
  Docker Desktop creates a **directory** named `netcontrol.key` and the app
  stops with `Encryption key path ... is a directory, not a key file`. Remove
  the directory, create the file and start again.
- The key in the `plexus-db` volume is hidden by the mount, not changed. Take
  the two lines out of `.env`, run `docker compose up -d`, and the container
  uses it again.
- A `plexus-db` volume first created under the override holds an empty
  placeholder, not a key. Without the override the app then stops with
  `Encryption key file ... is corrupt (expected 44 bytes, got 0)`. Remove the
  placeholder and the app creates a key at the next start:
  ```bash
  docker compose run --rm --no-deps --entrypoint rm plexus /app/state/netcontrol.key
  ```
- On Docker Desktop the mounted file shows mode 777 inside the container, so
  the app logs `Encryption key file ... is readable by group/other` at start.
  That is how the Windows file share presents the file. On Linux the file must
  be readable by uid 1000, the user the app runs as in the container.
- The override also publishes Postgres on `127.0.0.1:5432`, as Loop B needs.
- The override is for development only. On a deployment the key stays in the
  `plexus-db` volume and in its backup (`deploy/DEPLOYMENT.md`, "Backups").
- `*.key` is in `.gitignore` and `.dockerignore`; never commit a key file.
  The key in the volume survives `docker compose up --build -d`; only
  `docker compose down -v` (or removing the `plexus-db` volume) deletes it,
  together with the database.

## Updating dependencies

Regenerate `requirements-lock.txt` after changing `requirements.txt` (needs `uv`,
included in `requirements-dev.txt`; `--universal` keeps Linux-only markers such as
`python-ldap` and `uvloop` so the lock is valid on every platform):

```bash
uv pip compile requirements.txt --universal --generate-hashes --python-version 3.14 -o requirements-lock.txt
```

The Docker image and the SBOM are built from this lock, so a changed
`requirements.txt` without a regenerated lock does not reach the deployment.

The image built with the cloud SDKs (`INSTALL_CLOUD_SDKS=true`, the compose
default and the published images) installs `requirements-cloud-lock.txt`
instead: one hashed lock of `requirements.txt` plus `requirements-cloud.txt`,
compiled with the base lock's pins as constraints so both images carry the
same versions. Regenerate it after changing either file or the base lock:

```bash
python tools/check_requirements_lock.py --constraints requirements-lock.txt > lock-constraints.txt
uv pip compile requirements.txt requirements-cloud.txt --universal --generate-hashes --python-version 3.14 -c lock-constraints.txt -o requirements-cloud-lock.txt
rm lock-constraints.txt
```

`python tools/check_requirements_lock.py` (a CI step) fails when either lock
misses a requirement or the cloud lock pins a shared package differently.
When a cloud SDK cannot take the base lock's version of a shared package,
cap that package in `requirements.txt` (as `python-dateutil<3` is, for
botocore) rather than letting the locks differ: a package pinned two ways
flips version each time one set is installed over the other, and pip then
reports a broken dependency.

## Tests and checks

These mirror `.github/workflows/ci.yml`. On Windows, one script runs them all
and prints a pass/fail table (every check runs even if an earlier one fails;
exit code 1 on any failure):

```powershell
.\scripts\check.ps1                                   # ruff, mypy, eslint, tsc, vitest
.\scripts\check.ps1 -Tests tests\test_foo.py          # ...plus targeted pytest files
.\scripts\check.ps1 -SkipFrontend                     # Python side only
.\scripts\check.ps1 -Build                            # also npm run build (what the image build runs)
```

With `-Tests` it needs the dev Postgres running (`scripts\dev-up.ps1` starts
it), derives `PLEXUS_TEST_PG_URL` from `.env` and creates the `plexus_test`
database on first use. Pass specific files; the full suite belongs in CI.
Local mypy may report Azure SDK typing errors that CI does not: CI installs
only `requirements-dev.txt`, so the cloud SDK stubs are absent there.

The individual commands, for other shells:

Python (repo root, venv active):

```bash
ruff check .
mypy netcontrol templates
pytest tests/test_meraki_topology.py   # needs PLEXUS_TEST_PG_URL, see below
```

### Running the test suite

The suite always runs on Postgres and needs `PLEXUS_TEST_PG_URL`; there is no
default database. Point it at a database the suite may **destroy**. Its name
must end in `_test` and must not be `plexus` (pytest refuses to start
otherwise), so the dev database is never touched. The easiest way is to
derive it from the URL the dev-env scripts build; the suite points
`APP_DATABASE_URL` at `PLEXUS_TEST_PG_URL` itself.

PowerShell:

```powershell
docker exec plexus-postgres psql -U plexus -d postgres -c "CREATE DATABASE plexus_test"   # once
. .\scripts\dev-env.ps1
$env:PLEXUS_TEST_PG_URL = ($env:APP_DATABASE_URL -replace '/[^/]+$', '/plexus_test')
.venv\Scripts\python.exe -m pytest tests/test_meraki_topology.py -rA
```

bash:

```bash
docker exec plexus-postgres psql -U plexus -d postgres -c "CREATE DATABASE plexus_test"   # once
source scripts/dev-env.sh
export PLEXUS_TEST_PG_URL="${APP_DATABASE_URL%/*}/plexus_test"
pytest tests/test_meraki_topology.py -rA
```

How it works (`tests/conftest.py`): the engine is pinned to `postgres`, the
schema is built once per session into `plexus_test_template` (`init_db()`,
including its seed rows; no test's timeout counts this), and before each test
that follows a test which touched the database, `plexus_test` is dropped and
re-cloned from the
template (about 0.2 s). With `pytest -n auto` each xdist worker uses its own
`plexus_test_<worker>` database.

The full suite takes roughly 14 minutes with `-n 6`, so while developing run
the test files that cover your change and leave the full run to CI or a final
check.

Frontend (`netcontrol/static/frontend`):

```bash
npm run lint
npm run typecheck
npm test
npm run build         # tsc + vite + viewer bundle, exactly what the Docker build runs
```

Run `npm run build` before Loop A to catch type errors early instead of in the
image build.

## Before calling a change done

Re-verify in Loop A:

- WebSocket streams (job output, deployments, upgrades) through nginx over `wss`.
- Login, CSRF and cookies over HTTPS with the dev bootstrap off.
- Any new `INSERT` / `LIKE` / datetime SQL on Postgres.
- Cloud Visibility with the real SDKs.
- A clean `npm run build`.

## Troubleshooting

- `docker: permission denied` → not in the `docker` group yet; run
  `sudo usermod -aG docker $USER` and re-login (or `newgrp docker`).
- `Cannot connect to the Docker daemon` → Docker Desktop is not running, or in
  WSL2 systemd is not enabled or Docker Desktop WSL integration is off.
- Sources say `The stored API key cannot be decrypted`, or a job fails with
  `Failed to decrypt credential`, after a switch between the run from source
  and the container → the two use different key files; see "One database,
  two key files" for the two `.env` lines that give both loops one key.
- The app container stops with `Encryption key path ... is a directory, not a
  key file` → `netcontrol.key` was missing when the container started with
  `docker-compose.dev.yml`, and Docker Desktop created a directory in its
  place. Remove the directory and create the key file; see "One key for both
  loops".
- Port 8080, 5432 or 443 already in use (a Windows-side Plexus or Postgres,
  or other Windows software such as Adobe Connect on 8080) → stop it, or
  change the published port in the compose override. Find the owner in
  PowerShell:
  ```powershell
  Get-NetTCPConnection -LocalPort 8080 -State Listen | Select-Object OwningProcess
  Get-Process -Id <pid>
  ```
  For Loop B, run the backend on another port and point Vite at it (set the
  variable in the Vite shell before `npm run dev`):
  ```powershell
  python templates/run.py --port 8081
  $env:PLEXUS_BACKEND_URL = 'http://127.0.0.1:8081'
  ```
- `Failed to run '/usr/bin/bash': Permission denied` / `Exit 126` when
  opening Git Bash, or "Access is denied" running `bash.exe` from PowerShell,
  while `git.exe` works → an application-control / EDR rule on the machine
  blocks `bash.exe`; it is not a Git problem. Git's `usr\bin\sh.exe` is the
  same program under another name and is usually not blocked, and
  `deploy/setup.sh` uses no bash-only syntax. Put Git's `usr\bin` on PATH
  first (it holds `dirname`, `cat` and `openssl`; without it the script
  cannot find the repo root and tries to write `.env` into the Git install
  folder), then run it from PowerShell at the repo root:
  ```powershell
  $env:PATH = "$env:LOCALAPPDATA\Programs\Git\usr\bin;$env:PATH"
  sh deploy/setup.sh
  ```
  (machine-wide Git: `C:\Program Files\Git\usr\bin`). Long term, ask IT for
  an exception for Git's `bash.exe`.
- `bash` in PowerShell starts (or complains about) a WSL distro → that is
  `C:\Windows\System32\bash.exe`, the WSL launcher, not Git Bash. Use Git
  Bash, or call Git's `bash.exe` by full path (Windows Loop, step 1).
- `POSTGRES_PASSWORD must be set` → `.env` is missing; run
  `bash deploy/setup.sh`.
- Login works, then you are logged out immediately → Secure cookie over plain
  HTTP; use `https://localhost` or set `APP_COOKIE_SECURE=false`.
- `npm run build` fails with native-module errors → Windows `node_modules`
  copied in; `rm -rf node_modules && npm ci` with the WSL node.
- `SyntaxError` on `except A, B:` → Python older than 3.14; use the uv venv.
