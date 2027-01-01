# Isolated Ansible runs

An Ansible task runs in a container of its own, started by a host service, so a
playbook cannot read Plexus's keys, database address, files or another run's
files. Jobs in general: [jobs-and-playbooks.md](jobs-and-playbooks.md). User
docs: `docs/jobs.md` ("Isolated Ansible runs"), `deploy/DEPLOYMENT.md`. Design:
`docs/superpowers/specs/2026-12-30-ansible-environments-design.md`.

## Key files

| File | What it owns |
|---|---|
| `routes/ansible_runner_backend.py` | `_isolation_choice` (isolated, in the app with a warning, or refused), `_execute_isolated` (sends the run folder in memory, reads events, same `PlaybookResult`; `end_reason` `not_started` or `interrupted` for a refused or cut-short run), `_run_file_contents` (the files of both paths) |
| `netcontrol/ansible_stream.py` | Pure. `build_transmit_stream` (what the `ansible-runner worker` reads), `WorkerStreamReader` (the worker's lines as data: size limits, checked shapes, the artifact zip skipped), the frames of the runner service |
| `netcontrol/ansible_isolation.py` | `APP_ANSIBLE_ISOLATION` (`auto`, `required`), `APP_ANSIBLE_BROKER_SOCKET`, `hello`, `RunConnection` (one unix-socket connection per run; `cancel` or closing it stops the run) |
| `netcontrol/ansible_environments.py`, `netcontrol/routes/ansible_environments.py`, `routes/db/ansible_environments.py` | Admin Settings catalogue, release pins, immutable versions and the last check. `RunConnection.check` asks for a fixed offline probe of Built-in or a host-listed content digest. See `docs/ansible-environments.md`. |
| `netcontrol/routes/jobs.py`, `routes/db/jobs.py` | `plan_launch` selects the environment id from a saved override or the task. `start_ansible_job` snapshots the name and version when claiming the queue entry. Custom selections require isolation; different pins require a checked image approved by the host (`run_image` or signed import). |
| `netcontrol/remote_jobs.py`, `netcontrol/job_ansible.py` | Assigned-poller plans freeze the playbook hash and environment at confirmation. `prepare` uses `check_run` (offline probe of a locally run-approved image) before claim. `run` rebuilds one allowlisted play, pins the device key and calls `_execute_isolated` with the checked local image ID, never the app fallback. |
| `deploy/plexus-environment.sh`, `deploy/plexus-environment.py`, `netcontrol/ansible_transfer.py` | Host-only signed transfer. Verify the signature, hashes and config-derived tag before Docker load, then the config and uncompressed layer digests by immutable local id. Engine ids can differ between hosts. The app matches current pins or creates a catalogue row. `approved_image` reads a root-owned local id in `state/runner-status/imports/` by digest unless explicit broker policy applies. Bootstrap skips this policy tree when changing checkout ownership. |
| `deploy/plexus-runner-broker.py`, `deploy/systemd/plexus-runner-broker.service` | The runner service on the host: one container per run with the flags of `run_command`, output relayed unread, time and output limits, the run stopped when its connection closes, run containers removed at start and stop. Settings: `state/runner-status/broker.conf` (`read_settings`) |
| `deploy/runner/Dockerfile`, `tools/runner_requirements.py` | The run image: the entries of `requirements-lock.txt` Ansible needs (`ROOTS` and what they pull in) and the collections. Compose service `runner-environment` (profile `environment`, never started) |
| `tests/test_ansible_isolated_live.py`, `tests/test_ansible_stream.py` | Real playbooks in real containers (CI job `ansible-isolation` only; skipped without `PLEXUS_TEST_RUNNER_IMAGE`), and the stream module |

## Rules

- **The service runs on the host's `python3`**: standard library only, no
  syntax newer than Python 3.10, and no `ruff format` on it (the formatter
  writes Python 3.14 syntax).
- **The framing exists twice** (`ansible_stream.py` and the service): change
  both together.
- **Nothing from a request reaches Docker.** The image, every flag, the limits
  and the network are decided in the service; a request names an environment id
  and hands over a payload for the container's standard input. Custom pins
  identify a host entry by digest; the checked image id is compared only.
  For Built-in and exact copies, `_builtin_image_problem` verifies the
  installed pins by immutable image id. `run_checked` binds the launch to
  that id even across a tag change and is refused by an older broker.
- **Assigned jobs** use `run_site`, always `--network none`. The broker
  verifies the peer of a passed TCP descriptor before mounting a private
  single-connection relay. A controller-only run gets no relay. A stop
  requires the broker's removal confirmation; without it the supervisor
  lets the lease expire. A failed live play after a configuration step
  began has an unknown outcome.
- **Worker output is data.** It comes from a container that runs the playbook
  author's code: read it only through `WorkerStreamReader`, never unpack its
  zip, and take how a run *ended* from the service's `ended` message only.
- **No secret on disk or in a log**: the app writes no run directory for an
  isolated run, the service logs run names and outcomes only, and the
  container runs with `--log-driver none`.
- **A new library for playbooks** goes in `ROOTS` of
  `tools/runner_requirements.py` (it must be in the app's lock).
- Both images run `tools/prepare_ansible_collections.sh` after either
  collection source, then check the reviewed SSH helper's digest.
- **Docker outage:** `retry_cleanup` holds the run's slot and retries by
  exact name and installation labels. Only startup and shutdown sweep
  all this install's runs.

## Not built yet

| Issue | Where |
|-------|-------|
| No network limit for ordinary central runs (design step 5): they can reach the host and what it reaches. `hello` reports `firewall: false`, mode `open`. Assigned jobs bypass this network. | `deploy/plexus-runner-broker.py` (`ensure_network`) |
| A registry (`--image`) update alone carries neither the run image nor the service. Fresh bootstrap and air-gap installs include both and write `required`. | `deploy/airgap/`, `deploy/upgrade.sh`, `.github/workflows/release.yml` |
| No custom image builds yet; **Settings** does not show the service status. | `routes/ansible_runner_backend.py` |
| Against the design's text: the container starts without `--rm` (the service reads its out-of-memory state, then removes it) and without a fixed address. | `deploy/plexus-runner-broker.py` (`run_command`) |
