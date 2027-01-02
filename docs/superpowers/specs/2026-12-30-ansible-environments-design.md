# Ansible environments: pinned versions, and a run apart from the server

Status: the Built-in environment supports isolated runs (the stream, run
image, runner service and app path). See `agent-index/backend/ansible-isolation.md`
for the differences from this design and remaining steps.

An Ansible task ([Jobs](../../jobs.md#managing-tasks)) runs today inside the
Plexus server, with the one Ansible the image carries. This design gives
each task an **environment** (an exact Ansible version, collections and
Python packages) and runs every playbook in a container of its own that
holds nothing of Plexus. It compares the ways to do that on the compose
install, picks one, and splits the work into steps.

Words used here: the **app** is the Plexus server process in the
`plexus-app` container. The **host** is the machine that runs Docker. A
**run** is one execution of one playbook for one job. The **broker** is the
new host service this design adds.

## What happens today

Read from `routes/ansible_runner_backend.py`, `netcontrol/routes/jobs.py`,
`Dockerfile` and `docker-compose.yml`:

- `execute_ansible_playbook` calls `ansible_runner.run` in a thread of the
  app (`run_long_blocking("ansible", ...)`). Ansible is a child process of
  the app, with the app's user (`plexus`, uid 1000), file system, network
  and environment variables.
- So a playbook can read the encryption key and the session key
  (`/app/state/netcontrol.key`, `session.key`), the database address with
  its password (`APP_DATABASE_URL`, and everything else of `.env`, which
  compose passes with `env_file`), reach Postgres on the compose network,
  and read the run directory of another run (`/tmp/plexus_ansible_*`, same
  user), which holds an inventory file with a device password.
- That is why creating a task and launching an Ansible task are admin only
  (`docs/jobs.md`, "who can do what"). This design does not change who may
  do what.
- One Ansible for every task: `ansible-core` from the hashed lock and the
  collections of `requirements-ansible.yml`, in the app image.
- No time limit. Memory is the app container's own limit
  (`PLEXUS_APP_MEMORY_LIMIT`, default 3g), shared with everything else.
- Cancel cancels the job's asyncio task, but the playbook runs in a thread
  that cannot be stopped: it goes on to its end with its output dropped
  (`_EventStream`: "a run still going after its job was cut off").
- Live output works: ansible-runner's `event_handler` hands each event to
  the loop, then `_JobOutputScrubber`, `_JobEventWriter` and the job
  WebSocket.
- The app never gets the Docker socket. An update is asked for by a file
  the app writes; a host systemd unit does the work
  (`deploy/DEPLOYMENT.md`, "Update from the web UI").

## What must hold

| # | Requirement |
|---|---|
| R1 | A run cannot read Plexus's keys, database, environment variables or files |
| R2 | A run cannot read another run's files, processes or network traffic |
| R3 | The app gets no control of the host's Docker: it cannot start a container of its choosing, mount a host path, or pick an image |
| R4 | Each environment has its own exact Ansible, collections and Python packages; two environments never share an install |
| R5 | A run has a memory limit, a time limit and a network limit that hold when the app is down |
| R6 | It installs and builds with no internet |
| R7 | A runner that dies is noticed, named in the job, and leaves nothing behind |
| R8 | Output still arrives line by line, scrubbed before it is stored |
| R9 | Secrets reach the run and nothing else: not a disk, a process list, an image or a log |
| R10 | Cancel stops the playbook, not only the job |
| R11 | An install of today keeps running its Ansible tasks through the upgrade |

## The ways to do it on the compose install

| | Way | R1 keys, DB, env | R2 other runs | R3 no Docker control | R5 limits per run | Verdict |
|---|---|---|---|---|---|---|
| A | A virtual environment per environment inside the app container, run as today | No: same user, same files, same variables | No | Yes | No | Solves R4 only |
| B | A, with each run in a namespace sandbox (bubblewrap) inside the app container | Partly: needs user namespaces, which Docker's default seccomp profile refuses to an unprivileged process, so the app container would have to be loosened | Partly | Yes | No memory or network limit per run | Rejected: it weakens the container that holds the keys |
| C | Mount the Docker socket in the app and `docker run` per job | Yes | Yes | **No**: the socket is root on the host | Yes | Rejected by R3 |
| D | C behind a filtering socket proxy | Yes | Yes | **No** in practice: "create container" stays allowed, and a create request carries the mounts and the privileged flag in its body, which an endpoint filter does not read | Yes | Rejected by R3 |
| E | A second long-lived compose service that holds the environments and runs every playbook; the app sends it jobs | Yes: it has no state volume and no `.env` | Weak: every run is a process in one container. Separate users per run need the service to run as root with the right to switch user; one memory limit and one network for all runs; a run that fills the temp space or the process table hits the others | Yes | Time only | Rejected: R2 and R5 |
| F | Docker inside a compose service (nested, or a rootless engine in a container) | Yes | Yes | Yes for the host's Docker, but the service must be privileged or needs a special runtime, and a privileged container is root on the host | Yes | Rejected: it trades the socket for `--privileged` |
| G | A host service (the broker) starts one container per run with flags it fixes itself; the app can only ask for "run environment X" | Yes | Yes: a container, file system and address per run | Yes: the app holds a narrow request channel, never the socket | Yes: enforced by Docker and the host firewall | **Chosen** |
| H | A separate runner machine | Yes | Depends on what runs there | Yes | Yes | Not for this install: a second machine is not "the present compose install". G's protocol does not prevent it later |

### Why G

- It is the only way in the table that meets R1, R2, R3 and R5 together
  without making the app container or a new container privileged.
- The shape exists already and is accepted: the updater is a host unit
  that takes requests from the app and does Docker work the app may not
  do. `bootstrap.sh` installs such units; the air-gap bundle carries them.
- The trust line is short. The broker decides the image (from its own
  list), the flags, the limits and the network. A request can name an
  environment and hand over a payload for the inside of the container,
  nothing else.
- What it costs: a new root service on the host to write, harden and
  review; one more thing `bootstrap.sh` must install (and an existing
  install must run it once, see [Upgrade](#upgrade-from-today)); and a
  container start per run (to be measured in step 3; expected about a
  second, against playbooks that run for minutes).

What G does not protect against: a kernel or Docker escape from the run
container. The flags below shrink that surface; a stronger runtime (a
user-space kernel or a micro-VM runtime registered with Docker) can be
named in the broker's settings later without another design.

## The parts

```
 plexus-app container                host                       run container
 ───────────────────                 ────                       ─────────────
 job runner ── unix socket ──▶ plexus-runner-broker ── stdin ─▶ ansible-runner worker
            ◀─ event lines ───  (systemd, root)     ◀─ stdout ─  └ ansible-playbook
                                 │ docker run/stop/build              │
                                 │ nft rules per run                  ▼
                                 ▼                               target devices
                           environment images
```

### Environments

An environment is a named, versioned record (admin only, new table
`ansible_environments` with `ansible_environment_versions`):

| Field | Rule |
|---|---|
| Name, description | Free text; the name is unique |
| `ansible-core` | One exact version (`2.22.1`), from the versions the base image's Python can run |
| Collections | `namespace.name` and one exact version each. Dependencies must be listed too; the build installs with `--no-deps`, as the image does today, and fails naming a missing one |
| Python packages | `name==version` each. No URLs, paths, options or version ranges |
| Memory, time, network | See [Limits](#limits) |

Not in the first release, and said so in the form: system packages (they
need root in the build), private package sources that need a password, and
more than one file per playbook (a task is one YAML file today; roles and
project folders are a separate piece of work).

- **A version never changes.** Saving different pins makes version *n+1*.
  A job stores the environment id, the version and the image id it ran
  with, so an old job always says what it ran on.
- **The first build resolves, later builds repeat.** The packages the pins
  pull in are resolved once, at the version's first build. The build stores
  the full list with the hash of every archive (pip's install report) and
  the collection list as the version's **lock**. A build of the same
  version on another server, or after the image was removed, installs from
  the lock with `--require-hashes` and fails if a hash differs.
- **Built-in** is the environment every install has: the pins the release
  ships (`requirements-ansible.yml` and the `ansible-core` of the lock).
  Its image is built by the release, not on the host, and it cannot be
  edited. A new release brings a new version of it. An admin who needs it
  to stay still copies it to an environment of their own.
- A task names one environment and, by default, "latest version"; it may
  be fixed to one version. Tasks of today get Built-in. Changing a task's
  environment is part of changing its code: admin only.
- Deleting an environment is refused while a task names it. Its images are
  removed from every host by the broker at its next contact.

### Environment images

- A **base image** per release: the same pinned `python:3.14-slim` digest
  as the app, `openssh-client`, a user `runner` (uid 1000), the pinned
  `ansible-runner` and nothing of Plexus. Every environment must carry the
  `ansible-runner` minor version the app speaks to (2.4 today); the broker
  refuses an image that does not.
- **Built-in** = base + the release's pins, built in CI next to the app
  image with the existing collection check
  (`tools/check_ansible_collections.py --installed`).
- Both are listed in `docker-compose.yml` as services under a profile that
  is never started (`profiles: [environment]`), so `upgrade.sh` pulls or
  builds them, Dependabot sees the pin, and `bundle.sh` saves them like
  postgres and nginx.
- A **custom** environment is built on the host by the broker, as a run of
  the base image with the same sandbox flags as a playbook run (below),
  except: a writable file system, the build network, and no payload. The
  commands are fixed in the broker; the pins reach them as two files
  (a pip requirements file and a collections file), never as command
  text. The result is committed as a local image, then checked in a
  container with no network (`pip check`, `ansible --version`, the
  collection list against the pins). Only then does the broker add the
  image id to its list.
- The broker's list (`state/runner-status/environments.json`, root-owned)
  is the only source of images a run may use: environment id, version,
  spec digest, image id. A request never carries an image name.

### The broker

`plexus-runner-broker.service`, installed by `bootstrap.sh` and by the
air-gap `install.sh`, hardened like `plexus-updater.service`. One Python
file using only the standard library (`deploy/plexus-runner-broker.py`),
run by the host's `python3`.

- It listens on a unix socket in `state/runner/`, a root-owned directory
  the app container mounts read-only (connecting to a socket works on a
  read-only mount; the updater's unit relies on the same). The socket is
  mode 0660 with the group of the container user. No TCP port.
- One connection per request. Requests: `hello` (versions, limits,
  whether the firewall tool is present), `environments` (the list),
  `build`, `remove`, `run`. The first line is a JSON header of at most
  64 KiB, checked field by field against fixed patterns (ids are integers,
  digests are 64 hex characters, package names and versions match the
  rules above). Nothing from a request reaches a shell: Docker is called
  with an argument list.
- It keeps **no secret and no playbook on disk** and writes none to the
  journal. The journal gets run ids, environment ids and outcomes.
- It is the only new holder of Docker rights. It never runs an image
  outside its list, never mounts a host path into a run, never passes a
  flag from a request.
- Root is needed for the firewall rules; Docker access is root-equivalent
  anyway. The unit drops everything else (`NoNewPrivileges`,
  `ProtectSystem=full`, `ProtectHome`, `PrivateTmp`, the kernel and clock
  protections of the updater's unit).

### A run, step by step

1. The queue starts the job as today (`_start_queued_job`: every check
   against the stored launcher, the credential decrypted, secrets
   resolved). Nothing here changes.
2. The app builds the same three files as `_write_run_files` (playbook,
   inventory, `ansible.cfg`) **in memory** and writes them as
   ansible-runner's transmit stream: a line of settings, the run folder
   as a zip, an end mark. The app writes the stream itself. The library's
   own `Transmitter` zips a folder on disk through a temporary file, and
   the inventory with the device password should no longer touch the
   app's disk. Step 1 proves the worker accepts the app's stream.
3. The app opens a connection to the broker and sends the header
   (`run`, job id, environment id and version, the target addresses for
   the network limit, the limits the task asks for) and then the stream,
   length first (at most 64 MiB).
4. The broker looks the environment up in its list (if the version is not
   built on this host, see [Two servers](#two-servers)), clamps the limits
   to its own maxima, picks a free address on the run network, installs
   the firewall rules for that address, and starts the container:

   ```
   docker run -i --init
     --name plexus-run-<job id>-<random>   --label plexus.run=<job id>
     --user 1000:1000  --read-only  --cap-drop ALL
     --security-opt no-new-privileges
     --tmpfs /runner:rw,noexec,nosuid,size=<n>,uid=1000,mode=0700
     --tmpfs /tmp:rw,nosuid,size=<n>,uid=1000,mode=0700
     --memory <m> --memory-swap <m> --pids-limit <p> --cpus <c>
     --network plexus-runs --ip <address>
     --log-driver none
     <image id>  ansible-runner worker --private-data-dir /runner
                                       --keepalive-seconds 30
   ```

   No volume, no environment variable from Plexus, no published port.
   The run image sets `HOME=/tmp` and gives uid 1000 the same home in
   `/etc/passwd`, which Ansible's local connection reads instead. Ansible uses its defaults under that
   home: `ANSIBLE_LOCAL_TEMP=/tmp/.ansible/tmp` for local temporary files
   and `ANSIBLE_SSH_CONTROL_PATH_DIR=/tmp/.ansible/cp` for SSH control
   sockets (`/tmp/.ansible/cp/<hash>`). All three paths are in the run's
   private memory folder, writable by uid 1000 even with a read-only root.

   `--log-driver none` matters: the output can hold a secret before the
   app has scrubbed it, and the default driver would write it to the
   host's disk.
5. The broker copies the stream to the container's stdin and closes it.
   The worker unpacks it under `/runner` (memory, not disk) and runs
   `ansible-playbook`.
6. The worker writes one JSON line per event to stdout. The broker passes
   each line to the app as it comes, unread, and adds lines of its own
   kind for what only it knows (`started`, and at the end `ended` with the
   exit code and the reason).
7. The app reads the lines with **its own small reader**, not
   ansible-runner's `Processor`: the lines come from a container that runs
   the playbook author's code, so they are data. It takes `event` and
   `status` lines, feeds events to the existing `_translate_event` and
   `on_event`, and skips the zip of artifacts the worker sends at the end
   (never unpacked: a zip from an untrusted side is a path-traversal
   risk, and Plexus needs nothing from it).
8. When the container exits, its memory file systems disappear. The broker
   keeps the stopped container long enough to read `State.ExitCode` and
   `State.OOMKilled` with `docker inspect`. The exit code alone cannot
   distinguish a memory kill from a manual kill. The broker then removes
   the container with `docker rm -f -v`, removes the firewall rules, frees
   the address, sends `ended` and closes. The app finishes the job from
   the events, as `_host_results` does today.

**A run lives no longer than its connection.** If the connection closes
before `ended` (the app stopped, crashed or was replaced by an update), the
broker stops the container. Nobody would read its output, and the app's
start-up already marks every `running` job `failed` with
`end_reason = interrupted` (`reap_orphaned_running_jobs`). This rule keeps
those two in step and needs no re-attach logic. Carrying a run across an
app restart is left out on purpose.

## Limits

Each has three levels: what the task's environment asks for, the
environment's default, and the host's maximum in the broker's settings
(`state/runner-status/broker.conf`, root-owned, shown read-only in
**Settings**). The broker applies the smallest. The numbers are starting
values; step 3 measures a real run and corrects them and
[the sizing guide](../../../deploy/DEPLOYMENT.md#sizing-the-server).

| Limit | Default | Host maximum (default) | Enforced by | What the job says |
|---|---|---|---|---|
| Memory (no swap on top) | 1 GiB | 2 GiB | Docker (cgroup) | "The run used more than 1024 MiB of memory and was stopped" when the broker reads `State.OOMKilled = true` before removing the container |
| Memory file systems (`/runner`, `/tmp`) | 256 MiB together | 1 GiB | Docker; counted in the memory limit | Ansible's own "no space" error |
| Processes | 512 | 2048 | Docker `--pids-limit` | Ansible's own fork error |
| CPU | 2 | all | Docker `--cpus` | Nothing: the run is slower |
| Time, from container start | 60 minutes | 24 hours | A timer in the broker: stop, then kill after 10 seconds | "The run passed its time limit of 60 minutes and was stopped" |
| Output | 256 MiB a run, 4 MiB a line | Same | The broker counts while it relays | "The run wrote more output than allowed and was stopped" |
| Runs at once on a host | 8 | Same | The broker refuses the ninth | "The runner is busy" (see below) |
| Network | Devices only | See below | The host firewall | Ansible's own "unreachable" |

- `APP_MAX_CONCURRENT_JOBS` (default 4) still decides how many jobs run.
  The broker's count is a backstop for two servers sharing a host or a
  wrong setting; a refused run fails its job with the message, it does not
  queue a second time.
- Memory for runs is **new memory on the host**: up to jobs × limit beside
  the app's 3g and Postgres's 2g. The sizing guide and `setup.sh` must say
  so; on an 8 GiB host the defaults fit two runs at their limit.
- A run stopped by a limit fails with `end_reason = interrupted`: a device
  may be half changed, so a workflow holds at that step, as for a restart.

### Network

Runs get a Docker network of their own (`plexus-runs`, a subnet beside the
compose one, set like `PLEXUS_NETWORK_SUBNET`), created by the broker with
container-to-container traffic turned off. They are never on the `plexus`
network, so the names `postgres` and `plexus` do not resolve and the
database port, which is not published on the host, is not reachable.

The broker owns one nftables table. Its forward chain drops everything
from the run network except replies and what a run's own rule allows; its
input chain drops everything from the run network to the host itself. A
rule is added for a run's address before its container starts and removed
after it ends. Docker's own rules are not edited.

| Mode | A run may open connections to | For |
|---|---|---|
| **Devices only** (default for a new environment) | The addresses of the job's targets, any port | Playbooks that only talk to their devices |
| **Devices and listed** | The same, plus addresses, networks and ports the environment lists (a proxy, a jump host, an API, DNS servers) | Playbooks that also call one known service |
| **Open** | Anything the host can reach, except the host itself and the compose network | Playbooks that cannot be listed; an install upgraded from today (below) |

- No DNS in **Devices only**: the inventory holds addresses
  (`ansible_host` is the stored IP). A listed DNS server is handed to the
  container (`--dns`) in the other modes.
- IPv6 targets get the same rule for their family when the run network
  has IPv6; otherwise the job says the target cannot be reached from an
  isolated run.
- **The firewall tool is missing or the rule cannot be installed:** the
  broker refuses the run and says why (`hello` reports it too, and
  **Settings** shows it). It never starts a limited run without its rule.
  An admin may set an environment to **Open** knowingly; even then the
  run stays off the compose network.
- The build network is separate: package index and collection server
  addresses from the broker's settings only, or none (see offline).

## Secrets

What a run needs: the device user name, password and enable secret (in the
inventory), secret inputs (as extra variables), and any secret the job
resolved into the playbook text. Their path:

| Place | Holds a secret? |
|---|---|
| App memory, as today | Yes |
| The app's disk | **No longer** (today: the inventory file in the run directory) |
| The unix socket | In transit; only the app and root can open it |
| The broker | In memory while it relays; it does not parse the zip, store it or log it |
| The host's disk, the journal, Docker's logs | No (`--log-driver none`, no file) |
| The container's command line, environment and labels (all visible in `docker inspect`) | No: the payload comes through stdin only |
| The environment image | No: it is built before any job and has no payload |
| The run container | Yes, in a memory file system that only its user can read, gone with the container |
| The event lines on the way back | Possibly (a task may print one): scrubbed by `_JobOutputScrubber` in the app before a line is stored or sent to a browser, as today |

- A run holds only the secrets of its own job. It cannot get another: no
  key, no database, no API token of Plexus is inside, and R2 keeps it from
  other runs.
- A playbook can still send its own job's secrets wherever its network
  mode lets it. That is the reason **Devices only** is the default, and
  the reason task code stays admin only.
- The build log of an environment comes from package installers and is
  stored as text for admins, capped at 1 MiB. A build never gets a secret,
  so there is nothing to scrub; it is still shown as plain text only.

## Live output

Nothing changes after the reader of step 7: `on_event`, the scrubber, the
batched writer, the WebSocket with its replay, `job_complete`.

- The worker flushes each event line as Ansible emits it; the broker
  relays without buffering more than one line.
- Back-pressure is real: if the app reads slowly the broker stops reading
  the container, and the playbook waits. The time limit still runs.
- The worker's keep-alive lines (`--keepalive-seconds 30` in the broker's
  fixed command) tell a quiet playbook from a dead one. The app treats a connection with no line for three intervals as
  lost and closes it, which stops the run.
- The end-of-run read of ansible-runner's artifact files
  (`runner.events`) goes away for isolated runs. The stream's own end
  mark (`{"eof": true}`) says every event was sent; without it the run
  counts as cut short (next section).
- The start line of the log names the environment, its version and the
  network mode, so the stored output says what ran.

## A runner that dies

"Runner" can be four things. Each has one detector and one outcome, and
every outcome ends the job; none leaves it `running`.

| What dies | Who notices | Job | Left behind |
|---|---|---|---|
| The run container: out of memory, a crash, killed by hand | The broker: the container exits without the end mark. It inspects the stopped container for the exit code and `State.OOMKilled` before removal | `failed`, `end_reason = interrupted`, a line naming the cause. Hosts without a result count as failed | The broker removes the container and its firewall rules and frees the address |
| The broker: crash, `systemctl restart`, an update of its file | The app: the connection closes without `ended` | The same, with "the runner service stopped" | The containers outlive the broker for a moment. On start the broker removes every container labelled `plexus.run`, its rules and its addresses before it listens. The unit has `Restart=on-failure` |
| Docker itself, or the host | Docker restart: the broker sees `docker run` exit and sends `ended`. Host reboot: nobody; the app's start-up reap marks the jobs, as today | The same | The broker retries cleanup for that run when Docker returns. After a reboot the broker's start-up sweep takes over |
| The app (the reader) | The broker: the connection closes | The app's start-up reap, as today | The broker stops the container (the connection rule) |

- **Only cleanup is retried.** A playbook that changed half its devices must
  not run again by itself; the operator reruns. This is the existing rule
  of the reap.
- **Broker not there at job start** (not installed, stopped, socket
  missing): the job fails before `running` with `end_reason =
  not_started` and "the runner service does not answer on this server",
  or runs in the app where the upgrade setting still allows that (below).
- **A build that dies** leaves the version `failed` with its log; the
  half-made container is removed by the same sweep (label `plexus.build`).
  A build is safe to start again.
- The stale-directory sweep of today (`sweep_stale_run_dirs`) stays only
  as long as runs in the app exist.

## Cancelling

- Cancel is the existing route and rights. `_cancel_job` cancels the job's
  task; the task's handler sends `cancel` on the run's connection and
  waits for `ended`.
- The broker stops the container: the stop signal, 5 seconds, then kill.
  It answers `ended` with reason `cancelled`. If the app's wait
  (`_CANCEL_WIND_DOWN_SECONDS`, 5) runs out first, the job is `cancelled`
  all the same and the broker finishes the stop alone; closing the
  connection has the same effect as `cancel`.
- New against today: the playbook really stops. A device session is cut
  where it is, so the cancel dialog for a live Ansible job says a device
  may be left half changed.
- A cancel while the job is queued or awaiting approval never reaches the
  broker. A cancel between "connection opened" and "container started" is
  kept by the broker and applied before the start: no container is made.
- Two people cancel at once, or one cancels as the run ends: the job's
  final state is decided by the database update that exists
  (`db.cancel_job` refuses a job that is over); the broker treats a second
  `cancel` and a `cancel` after the end as nothing to do.

## Offline installs

| Need | Without internet |
|---|---|
| Built-in environment and the base image | In the air-gap bundle as image files beside `plexus.tar`; `install.sh` loads them. A registry install pulls them with the app image |
| The broker | A file and a unit in the bundle; `install.sh` installs them. `python3` and `nft` are checked by `install.sh`; `nftables` is added to the bundle's packages |
| A custom environment, with an internal mirror | Put the mirror's package index and collection server addresses in the broker's settings. The build network allows those addresses only |
| A custom environment, with no mirror | Build it on a Plexus that has internet, then on that host `deploy/plexus-environment.sh export <name> <version>` writes one file: the image and a manifest (pins, lock, image id, hash). Carry it over and run `deploy/plexus-environment.sh import <file>` on the offline host |
| The same environment on the standby | The same export and import, or a build there from the lock |

- Import is a host command on purpose, not an upload in the browser:
  loading an image file can replace an image **tag** on the host, and the
  air-gap install starts postgres and nginx by tag. The import reads the
  file's list of names first, refuses any name outside
  `plexus-environment/`, checks the hash, loads, then records the image
  id in the broker's list. The app is told at its next `environments`
  request and matches it to the environment by spec digest, creating the
  record if it is new.
- With no index configured, **Build** is disabled with the reason, and
  the page offers the import instructions.
- A run never downloads anything: `ansible.cfg` gets no collection server
  and the run network has no route to one in the default mode.

## Two servers

An active and a standby server share the database
(`deploy/DEPLOYMENT.md`); each host has its own Docker and its own broker.

- An environment record is shared; **an image is per host**. A table
  `ansible_environment_builds` keeps one row per version and server
  (state, image id, log), keyed by a server name each broker reports in
  `hello`.
- A job runs on the server whose queue started it. If the version is not
  built there, the run request starts the build from the lock first, when
  an index is configured, with a line in the job log; otherwise the job
  fails with `not_started` and "this environment is not built on server
  *name*".
- Two admins press **Build** for one version on one host: the broker
  holds one build per spec digest and attaches the second request to the
  first's log. On two hosts the builds are independent and, from the
  lock, equal.
- An admin saves new pins while a job runs: the job keeps the version it
  started with. A job still queued takes the version current when it
  **starts**, unless its task is fixed to one; the start line says which.

## Screens and rights

- **Change > Delegator > Tasks** gets an **Environments** list for admins:
  name, current version, pins, limits, network mode, and per server
  "built", "building", "failed" or "not built", with the build log.
  Actions: **New environment**, **Edit** (makes a version), **Build**,
  **Copy**, **Delete**. Others do not see the list.
- The task form shows **Environment** for an Ansible task (admin, with the
  code). The job page shows the environment, version and "Isolated" or
  "In the Plexus server".
- **Settings > System** shows the broker of this server: present, its
  version, its maxima, whether the firewall tool is there, and the state
  of the upgrade setting below.
- API: `/api/ansible-environments` (list, create, edit, delete, build,
  build log), admin only, in `AUTHORIZATION_MATRIX.md` and
  `docs/api-reference.md`. No new feature key.
- Audit: create, edit, build, delete and import of an environment, and a
  change of the upgrade setting.

## Upgrade from today

One setting decides where an Ansible task runs: `APP_ANSIBLE_ISOLATION`.

| Value | Broker answers | Broker missing |
|---|---|---|
| `auto` | Isolated | In the app, as today, with a warning line at the top of the job log and a notice in **Settings** |
| `required` | Isolated | The job fails with `not_started` |

1. **The release that brings this** ships the broker, the base and
   Built-in images, and the in-app code unchanged. An upgraded install has
   no setting in `.env` and gets `auto`; a new install gets `required`
   written by `setup.sh`.
2. **The host step.** The updater cannot install systemd units (its unit
   has `/etc` read-only), the same limit as for its own units. So after
   the update the admin runs `sudo bash deploy/bootstrap.sh` once; the
   update log and **Settings** say so until the broker answers. Then
   `docker compose up -d` picks up the new read-only mount of
   `state/runner/`. Until both are done, Ansible tasks run as today:
   nothing breaks on the day of the update (R11).
3. **The migration** adds the tables and columns, creates Built-in and
   points every Ansible task at it. Jobs stored earlier have no
   environment and show "In the Plexus server".
4. **What a playbook notices** when it becomes isolated, listed in the
   changelog and the guide:
   - It no longer sees the app's files or variables. A playbook that read
     one (a `lookup('env', ...)`, a file under `/app`) fails; that is the
     point.
   - Tasks on `localhost` run in the run container, which has a read-only
     file system and two memory folders.
   - The network mode. So that no playbook loses a connection on upgrade
     day, the migration sets Built-in to **Open** when the install already
     has an Ansible task, and to **Devices only** when it has none.
     **Settings** recommends tightening it; the choice is the admin's.
   - A time limit exists. The default of 60 minutes is shown on the task;
     a longer playbook needs its environment's limit raised.
5. **Turning it on for good.** When the broker answers, **Settings**
   offers **Require isolation**, which stores `required` (a database
   setting that wins over a missing `.env` line). It is never switched by
   itself: an admin must have seen their playbooks run isolated first.
6. **A later release** removes the in-app path, `ansible-core` and the
   collections from the app image, the stale-directory sweep and the
   `auto` value. Its upgrade refuses to start, with the reason, on an
   install whose broker does not answer. `ansible-runner` can leave the
   app image too, since the app writes and reads the stream itself.

- A task with a **custom** environment never falls back to the app: the
  app has other versions. Without a broker it fails with `not_started`.
- A development run without Docker (and Windows, where Ansible does not
  run) has no broker: `auto` leaves it as today.
- Going back to the previous release: the new tables and columns are
  ignored by the old code; the broker stays installed and idle.

## Cases this design must handle

| Case | Answer |
|---|---|
| A restart partway through a run | App restart: the connection rule stops the run, the start-up reap marks the job. Broker restart: its sweep. Host restart: both. Never a retry |
| A restart partway through a build | The version is `building` with no live build: the broker's `environments` answer does not list it, so the app sets it `failed` ("interrupted"), and **Build** starts it again |
| Changing an environment and confirming it | A new version; earlier versions, their images, and the jobs and tasks fixed to them are untouched. Queued jobs take the version current at start and say so |
| One admin edits while another builds or a job runs | Builds and runs are tied to a version, which never changes. Two saves at once: the second is refused on a stale version number and shown the newer pins |
| Two cancels, or cancel as the run ends | One final state from the existing database update; the broker ignores the extra `cancel` |
| Someone else's unfinished work | A half-built container or image of an interrupted build is removed by the sweep; nothing of it reaches the list, because the list is written last |
| Several servers on one database | Images and build states per server; a missing build is built from the lock or named in the failure |
| Several installs on one host | The socket, the status folder, the network name and the container labels carry the install's directory hash, so two installs' brokers do not sweep each other's runs |
| A missing program: Docker stopped, `python3`, `nft`, the broker itself, the base image | Each has a named refusal: `hello` fails or reports it, **Settings** shows it, a job fails with `not_started` and the reason. Never a run with a limit left out |
| Old data | Jobs without an environment are shown as run in the app. Tasks get Built-in. Run directories of the in-app path are swept by today's code until it is removed; the app container's `/tmp` goes with the container anyway |
| A hostile playbook | It has its job's secrets and its network mode, and nothing else. It can fake its own events (it can already print anything); how the run *ended* comes from the broker, which it cannot reach |
| A hostile or broken app | It can ask for runs of listed environments and builds of well-formed pins from the configured sources. It cannot name an image, a mount, a flag or a host path |

## Implementation steps

Each step is one change that can be reviewed and shipped alone. The order
keeps every release working.

1. **The stream, proven.** The app-side writer of the transmit stream,
   and a test that pipes its output to the pinned `ansible-runner
   worker` and reads the lines back: the line kinds, the end mark, the
   keep-alive, the size of the artifact zip. The app-side reader
   (`netcontrol/ansible_stream.py`, pure: bytes in, events out, with the
   size limits) and its tests, including hostile input. No behaviour
   change. This step confirms the one thing this design takes from
   reading the library and not from running it.
2. **The images.** A base image and the Built-in image (`deploy/` and the
   `Dockerfile`), built and checked in CI, listed in compose under the
   unused profile, saved by `bundle.sh`, pulled or built by `upgrade.sh`.
   `ci.yml` and the air-gap workflow change with it.
3. **The broker, runs only.** `deploy/plexus-runner-broker.py`, its unit,
   `bootstrap.sh` and `install.sh`; `hello`, `environments` (Built-in
   only) and `run` with every flag, the time and output limits, the
   start-up sweep, the connection rule and cancel. Tests drive it with a
   fake `docker` program. In a real container with the flags above, one
   CI job runs a single playbook that executes a command on `localhost`
   and connects over SSH to a test host. Check that both tasks succeed
   and that SSH creates its control socket under `/tmp/.ansible/cp`.
   Measure start time and memory and correct the defaults and the sizing
   guide.
4. **The app uses it.** `execute_ansible_playbook` gets the isolated path
   behind `APP_ANSIBLE_ISOLATION`; the job columns and the migration;
   the outcomes of [A runner that dies](#a-runner-that-dies); the start
   line; **Settings** status. The in-app path is untouched. Tests use a
   fake broker on a socket.
5. **The network limit.** The run network, the nftables table, the three
   modes, the refusal when the tool is missing, the migration's choice for
   Built-in. A CI job proves a run cannot reach the compose network, the
   host or another run, and can reach a listed address.
6. **Environments.** Tables, routes, the admin pages, versions, the task's
   environment field, `build` and `remove` in the broker, the lock, the
   per-server build state. Guide: a new `docs/ansible-environments.md`,
   with `docs/jobs.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`
   and the docs catalog.
7. **Offline.** Index and collection server settings and the build
   network; `deploy/plexus-environment.sh` export and import with the
   name check; the bundle's packages; `deploy/airgap/README.md`.
8. **Require isolation.** The **Settings** action, `required` for new
   installs in `setup.sh`, the upgrade notes in `deploy/DEPLOYMENT.md`
   and the changelog.
9. **Remove the in-app path** in a later release: the code, the packages
   from the app image and its lock, the sweep, `auto`, and the upgrade
   check that the broker answers.

## Open points for the person

- The defaults in [Limits](#limits) are starting values until step 3
  measures them.
- Whether launching an Ansible task can be opened to non-admins once
  `required` is on is a separate decision; this design keeps it admin
  only.
