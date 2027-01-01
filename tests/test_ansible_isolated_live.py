"""Real isolated Ansible runs: the runner service, Docker and a real playbook.

Nothing is mocked. Each test starts the runner service of this checkout
(``deploy/plexus-runner-broker.py``) on a socket of its own, and
``execute_ansible_playbook`` hands it a playbook, which runs in a container of
the run image (``deploy/runner/Dockerfile``) against the container itself
(connection ``local``).

The tests need Docker and the built image, named in
``PLEXUS_TEST_RUNNER_IMAGE``. The CI job ``ansible-isolation`` builds the
image and sets it; everywhere else these tests are skipped.
"""

from __future__ import annotations

import asyncio
import glob
import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from shell_harness import write_script

_IMAGE = os.environ.get("PLEXUS_TEST_RUNNER_IMAGE", "").strip()

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not _IMAGE,
    reason="Needs Linux, Docker and the Ansible run image named in PLEXUS_TEST_RUNNER_IMAGE "
    "(the CI job ansible-isolation).",
)

_REPO = Path(__file__).resolve().parent.parent
_BROKER = _REPO / "deploy" / "plexus-runner-broker.py"

_HOSTS = [{"hostname": "plexus-check", "ip_address": "127.0.0.1", "device_type": "linux"}]
_CREDENTIALS = {"username": "plexus-check", "password": "not-used-by-a-local-run"}
# The inventory gives a Linux host the ssh connection; run in the container.
_LOCAL = {"ansible_connection": "local", "ansible_python_interpreter": "/usr/local/bin/python3"}
# What only Plexus may know. Set for the app (this process) and, to prove
# that the runner service hands nothing on, for the service as well.
_DATABASE_ADDRESS = "postgresql://plexus:plexus@only-plexus-knows-this.example.com:5432/plexus"
_KEY_TEXT = "only-plexus-holds-this-key"
_UP_LINE = "OK: Say the run is up"

_LOOK_PLAYBOOK = """\
- name: Look for what belongs to Plexus
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Run a module in the run
      ansible.builtin.ping:

    - name: Look around
      ansible.builtin.shell: |
        echo "DB=[${APP_DATABASE_URL:-}]"
        if cat "{{ key_path }}" 2>/dev/null; then echo "KEY=readable"; else echo "KEY=unreadable"; fi
        if ls /app >/dev/null 2>&1; then echo "APP=present"; else echo "APP=absent"; fi
        echo "PLEXUS_VARIABLES=$(env | grep -c -E '^(APP_|PLEXUS_)' || true)"
        echo "USER=$(id -u)"
        if touch /usr/plexus-write-check 2>/dev/null; then echo "ROOT=writable"; else echo "ROOT=read-only"; fi
      changed_when: false
"""

_DRY_RUN_PLAYBOOK = """\
- name: A dry run changes nothing
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Run a module in the run
      ansible.builtin.ping:

    - name: Change something
      ansible.builtin.command: touch /tmp/changed-by-the-run
"""

_WAITING_PLAYBOOK = """\
- name: A playbook that does not end by itself
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Say the run is up
      ansible.builtin.debug:
        msg: "up"

    - name: Wait
      ansible.builtin.command: sleep 600
"""

_MASK_PLAYBOOK = """\
- name: A job that prints its own credential
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Print a secret
      ansible.builtin.command: echo "masked={{ ansible_password }}"
      changed_when: false

    - name: Wait
      ansible.builtin.command: sleep 600
"""

_FIRST_RUN_PLAYBOOK = """\
- name: A run that keeps a file
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Write files
      ansible.builtin.shell: |
        echo "kept-by-the-first-run" > /tmp/first-run-marker
        echo "kept-by-the-first-run" > /runner/first-run-marker
      changed_when: false

    - name: Say the run is up
      ansible.builtin.debug:
        msg: "up"

    - name: Wait
      ansible.builtin.command: sleep 600
"""

_SECOND_RUN_PLAYBOOK = """\
- name: A run that looks for the other run's files
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Search every folder
      ansible.builtin.shell: |
        echo "FOUND=$(find / -name 'first-run-marker' 2>/dev/null | grep -c . || true)"
        if [ -f /runner/inventory/hosts.json ]; then echo "OWN=present"; fi
      changed_when: false
"""


def _docker(*args: str) -> str:
    # In particular, a failed `ps` is not evidence that cleanup succeeded.
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=True)
    return done.stdout.strip()


class _Service:
    """The runner service of one test: a folder, a socket and a process."""

    def __init__(self, folder: str, docker: str = "docker", **settings: int):
        self.folder = folder
        self.docker = docker
        self.socket = os.path.join(folder, "broker.sock")
        self.conf = os.path.join(folder, "broker.conf")
        with open(self.conf, "w", encoding="utf-8") as handle:
            handle.write(f"image = {_IMAGE}\n")
            for name, value in settings.items():
                handle.write(f"{name} = {value}\n")
        self.process: subprocess.Popen | None = None
        self.install = ""

    def start(self) -> None:
        self.process = subprocess.Popen(
            [
                sys.executable, str(_BROKER), "--install-dir", self.folder, "--socket", self.socket,
                "--conf", self.conf, "--docker", self.docker,
            ]
        )
        deadline = time.monotonic() + 30
        while True:
            assert self.process.poll() is None, "the runner service ended at once"
            assert time.monotonic() < deadline, "the runner service did not open its socket"
            # A dead broker leaves a socket path. Its replacement must
            # sweep, replace that socket and actually accept connections.
            with socket.socket(socket.AF_UNIX) as probe:
                try:
                    probe.connect(self.socket)
                    return
                except (FileNotFoundError, ConnectionRefusedError, PermissionError):
                    time.sleep(0.1)

    def kill(self) -> None:
        assert self.process is not None
        self.process.kill()
        self.process.wait(30)

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(90)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(30)

    def containers(self) -> list[str]:
        """The run containers of this service, running or not."""
        return _docker("ps", "-aq", "--filter", f"label=plexus.install={self.install}").split()

    def wait_until_no_container(self, seconds: float = 40) -> None:
        deadline = time.monotonic() + seconds
        while self.containers():
            assert time.monotonic() < deadline, f"run containers are still there: {self.containers()}"
            time.sleep(0.5)


@pytest.fixture
def service_factory(monkeypatch):
    """Starts runner services; each is stopped, and its network removed,
    after the test."""
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "required")
    started: list[_Service] = []

    def make(*, docker: str = "docker", **settings: int) -> _Service:
        # A short path: a unix socket's name is limited to about 100 bytes.
        folder = os.path.realpath(tempfile.mkdtemp(prefix="plx-run-"))
        service = _Service(folder, docker=docker, **settings)
        service.install = hashlib.sha256(folder.encode("utf-8")).hexdigest()[:12]
        monkeypatch.setenv("APP_ANSIBLE_BROKER_SOCKET", service.socket)
        started.append(service)
        service.start()
        return service

    yield make
    for service in started:
        service.stop()
        ids = service.containers()
        if ids:
            _docker("rm", "-f", "-v", *ids)
        _docker("network", "rm", "--force", f"plexus-runs-{service.install}")
        shutil.rmtree(service.folder, ignore_errors=True)


class _Log:
    """The lines of a run, and a signal for the line that says it is up."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.up = asyncio.Event()

    async def on_event(self, event) -> None:
        self.lines.append(event.message)
        if event.message.startswith(_UP_LINE):
            self.up.set()

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


async def _run(playbook: str, log: _Log, **more):
    from routes import ansible_runner_backend as backend

    extra_vars = {**_LOCAL, **more.pop("extra_vars", {})}
    return await backend.execute_ansible_playbook(
        playbook, hosts=_HOSTS, credentials=_CREDENTIALS, extra_vars=extra_vars, event_callback=log.on_event, **more
    )


def _run_dirs() -> set[str]:
    from routes import ansible_runner_backend as backend

    return set(glob.glob(os.path.join(tempfile.gettempdir(), backend.RUN_DIR_PREFIX + "*")))


async def test_builtin_and_copies_refuse_stale_and_retagged_runner_images(service_factory, tmp_path, monkeypatch):
    from netcontrol import ansible_isolation as runner
    from netcontrol.ansible_environments import builtin_pins

    from routes import ansible_runner_backend as backend

    service = service_factory()
    service.stop()
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "auto")
    monkeypatch.setattr(backend, "_verified_builtin", None)
    tag = f"plexus-environment/current:{service.install}"
    older = f"plexus-environment/older:{service.install}"
    # Same runner 2.4, earlier collection. The broker's compatibility
    # label alone cannot distinguish this from the release we just installed.
    (tmp_path / "Dockerfile").write_text(
        f"FROM {_IMAGE}\nUSER root\n"
        'RUN python -c "import json, pathlib; '
        "p = pathlib.Path('/usr/share/ansible/collections/ansible_collections/ansible/utils/MANIFEST.json'); "
        "m = json.loads(p.read_text()); m['collection_info']['version'] = '6.0.0'; "
        'p.write_text(json.dumps(m))"\nUSER runner\n',
        encoding="utf-8",
    )
    _docker("build", "--network", "none", "-t", older, str(tmp_path))
    try:
        _docker("tag", _IMAGE, tag)
        with open(service.conf, "w", encoding="utf-8") as handle:
            handle.write(f"image = {tag}\n")
        service.start()
        builtin = {"id": 0, "name": "Built-in", "version": 2, "pins": builtin_pins(), "check_result": {}}
        copy = {**builtin, "id": 12, "name": "Release copy"}
        log = _Log()
        result = await _run(_DRY_RUN_PLAYBOOK, log, dry_run=True, selected_environment=builtin)
        assert result.status == "success", log.text
        assert "Built-in version 2" in log.text
        failed = {**copy, "check_result": {"ok": False}}
        assert (await _run(_DRY_RUN_PLAYBOOK, _Log(), dry_run=True, selected_environment=failed)).end_reason == "not_started"

        # Retag after verification, immediately before the real run request.
        original_open = runner.RunConnection.open

        async def replace_before_start(header, payload):
            _docker("tag", older, tag)
            return await original_open(header, payload)

        with monkeypatch.context() as patch:
            patch.setattr(runner.RunConnection, "open", replace_before_start)
            log = _Log()
            swapped = await _run(_DRY_RUN_PLAYBOOK, log, dry_run=True, selected_environment=copy)
            assert swapped.end_reason == "not_started" and "checked runner image changed" in log.text, log.text

        # Now the old image is already tagged at hello, as after a failed rebuild.
        advertised = runner.environment_of(await runner.hello())
        assert advertised and advertised["image"] == _docker("image", "inspect", "--format", "{{.Id}}", older)
        for selected in (builtin, copy):
            log = _Log()
            stale = await _run(_DRY_RUN_PLAYBOOK, log, dry_run=True, selected_environment=selected)
            assert stale.end_reason == "not_started" and "could not be verified" in log.text, log.text
    finally:
        service.wait_until_no_container()
        _docker("image", "rm", tag, older)


async def test_custom_run_needs_the_checked_image_on_the_run_list(service_factory, monkeypatch):
    from netcontrol.ansible_environments import builtin_pins, check_environment, spec_digest

    service = service_factory()
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "auto")
    builtin = builtin_pins()
    image = (await check_environment(0, builtin))["image"]
    # The release image also satisfies a smaller set of required Python packages.
    pins = {**builtin, "packages": []}
    assert pins != builtin
    digest = spec_digest(pins)
    service.stop()
    with open(service.conf, "a", encoding="utf-8") as handle:
        handle.write(f"check_image.{digest} = {image}\n")
    service.start()
    checked = await check_environment(1, pins)
    assert checked["ok"], checked
    selected = {"id": 1, "name": "Network", "version": 3, "pins": pins, "check_result": checked}
    refused = await _run(_DRY_RUN_PLAYBOOK, _Log(), dry_run=True, selected_environment=selected)
    assert refused.end_reason == "not_started"

    service.stop()
    with open(service.conf, "a", encoding="utf-8") as handle:
        handle.write(f"run_image.{digest} = {image}\n")
    service.start()
    wrong = {**selected, "check_result": {**checked, "image": "sha256:" + "0" * 64}}
    assert (await _run(_DRY_RUN_PLAYBOOK, _Log(), dry_run=True, selected_environment=wrong)).end_reason == "not_started"
    log = _Log()
    result = await _run(_DRY_RUN_PLAYBOOK, log, dry_run=True, selected_environment=selected)
    assert result.status == "success", log.text
    assert "Isolated run: environment Network version 3" in log.text
    service.wait_until_no_container()
    service.stop()
    offline = await _run(_DRY_RUN_PLAYBOOK, _Log(), dry_run=True, selected_environment=selected)
    assert offline.end_reason == "not_started"


async def test_poller_runs_named_environment_and_cancels_real_playbook(service_factory, monkeypatch, tmp_path):
    from netcontrol import job_ansible, job_channel, job_worker
    from netcontrol.ansible_environments import builtin_pins, spec_digest

    client = tmp_path / "docker-client"
    blocked = tmp_path / "block-removal"
    write_script(client, """#!/bin/sh
if [ "$1" = rm ] && [ -f "$(dirname "$0")/block-removal" ]; then exit 1; fi
exec docker "$@"
""")
    service = service_factory(docker=str(client))
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "auto")
    pins = {**builtin_pins(), "packages": []}
    selection = {"id": 12, "version": 4, "pins": pins, "digest": spec_digest(pins)}
    # The installed Built-in image satisfies these requirements too. It must
    # not be used in place of a missing or check-only site registration.
    assert await job_ansible.prepare(selection) == "environment_missing"
    image = _docker("image", "inspect", "--format", "{{.Id}}", _IMAGE).strip()
    for permission in ("check_image", "run_image"):
        service.stop()
        with open(service.conf, "a", encoding="utf-8") as handle:
            handle.write(f"{permission}.{selection['digest']} = {image}\n")
        service.start()
        runner = await job_ansible.prepare(selection)
        if permission == "check_image":
            assert runner == "environment_missing"
    assert runner == {"id": 12, "version": 4, "expected_image": image, "digest": selection["digest"]}
    payload = {
        "runner": runner, "job_id": 37, "target": {"ip_address": "192.0.2.21", "device_type": "cisco_ios", "port": 2222},
        "login": _CREDENTIALS, "dry_run": True,
        "playbook": job_ansible.device_tasks("""- hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Poller check
      ansible.builtin.debug:
        msg: not-used-by-a-local-run
"""),
    }
    frames = []
    assert await job_ansible.run(payload, frames.append) == 0
    assert frames == ["ansible_task", "ansible_ok"]
    service.wait_until_no_container()
    changed = {**payload, "runner": {**runner, "expected_image": "sha256:" + "0" * 64}}
    assert await job_ansible.run(changed, frames.append) == 3
    assert not service.containers()

    payload["dry_run"] = False
    payload["playbook"].append({"ansible.builtin.pause": {"seconds": 600}})
    spawn = asyncio.create_subprocess_exec

    async def controller_only(*args, **kwargs):
        # This CI host need not have the device worker's no-swap/Landlock
        # profile. Exercise the real signal handler and pipe in a child,
        # with no device or preconnected sockets.
        return await spawn(sys.executable, "-B", "-c",
                           "import asyncio,json,sys; from netcontrol.job_worker import run_site; "
                           "sys.exit(asyncio.run(run_site(json.loads(sys.stdin.buffer.readline()))))", **kwargs)

    async def available(*, ansible):
        return ansible

    monkeypatch.setattr(job_channel, "available", available)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", controller_only)
    for stop_on, block_removal in (("progress", False), ("renew", False), ("progress", True)):
        paused = False
        receipts = []

        async def send(action, attempt, **updates):
            nonlocal paused
            if action == "claim":
                assert updates["environment_digest"] == selection["digest"]
                return {"payload": {**payload, "contract": job_worker.CONTRACT, "environment": selection}}
            if action == "renew":
                return {"lease": 0 if paused and stop_on == "renew" else 30}
            if action == "progress":
                if "ansible_ok" in updates["codes"]:
                    paused = True
                    container, = service.containers()
                    assert _docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", container) == "none"
                    if block_removal:
                        blocked.touch()
                return {"ack": updates["sequence"] + len(updates["codes"]) - 1,
                        "stop": paused and stop_on == "progress"}
            receipts.append((action, service.containers()))
            return {}

        try:
            await asyncio.wait_for(job_channel.supervise("site-attempt", send, selection), 75)
            assert paused
            if block_removal:
                assert not receipts and service.containers()
            else:
                assert receipts == [("cancelled", [])]
        finally:
            blocked.unlink(missing_ok=True)
        service.wait_until_no_container()


async def test_poller_device_run_has_only_the_confirmed_connection(service_factory):
    from netcontrol import job_ansible
    from netcontrol.ansible_environments import builtin_pins, spec_digest
    from routes.ansible_runner_backend import _execute_isolated

    service = service_factory()
    pins = builtin_pins()
    runner = await job_ansible.prepare({"id": 0, "version": 1, "pins": pins, "digest": spec_digest(pins), "device": True})
    assert isinstance(runner, dict), runner
    # A fixed test play exercises the same channel as the pinned SSH client.
    # The broker must refuse a different peer, even on the right machine.
    play = """\
- hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Check the only route to the device
      ansible.builtin.command:
        argv:
          - /usr/local/bin/python3
          - -c
          - |
            import socket
            assert {name for _, name in socket.if_nameindex()} == {"lo"}
            with socket.create_connection(("127.0.0.1", 2222), timeout=5) as channel:
                assert channel.makefile("rb").readline() == b"device ready\\n"
                channel.sendall(b"received\\n")
"""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        address, port = listener.getsockname()
        with socket.create_connection((address, port)) as device:
            peer, _ = listener.accept()
            with peer:
                async def run(ip, ssh_port):
                    return await _execute_isolated(
                        play, [{**_HOSTS[0], "ip_address": ip, "port": ssh_port}], _CREDENTIALS, "plexus_targets",
                        False, _LOCAL, None, runner, 38, pinned=True, device_socket=device,
                    )

                for ip, wrong_port in (("192.0.2.21", port), (address, 22)):
                    assert (await run(ip, wrong_port)).end_reason == "not_started"
                    assert not service.containers()
                peer.sendall(b"device ready\n")
                result = await run(address, port)
                assert result.status == "success" and result.hosts_ok == 1
                peer.settimeout(5)
                with peer.makefile("rb") as stream:
                    assert stream.readline() == b"received\n"
                assert not service.containers()


async def test_check_reads_the_isolated_image_and_refuses_unlisted_content(service_factory):
    from netcontrol.ansible_environments import builtin_pins, check_environment, spec_digest

    service = service_factory()
    pins = builtin_pins()
    result = await check_environment(0, pins)
    assert result["ok"], result
    assert result["ansible_core"] == pins["ansible_core"]
    assert result["collections"] == pins["collections"]
    service.wait_until_no_container()

    different = {**pins, "collections": []}
    refused = await check_environment(1, different)
    assert not refused["ok"] and "registered" in refused["error"]
    service.stop()
    with open(service.conf, "a", encoding="utf-8") as handle:
        handle.write(f"check_image.{spec_digest(different)} = {result['image']}\n")
    service.start()
    mismatch = await check_environment(1, different)
    assert not mismatch["ok"] and mismatch["collections"] == pins["collections"]
    service.wait_until_no_container()


async def test_check_rejects_broken_dependencies_even_when_every_pin_matches(service_factory, tmp_path):
    from netcontrol.ansible_environments import builtin_pins, check_environment, spec_digest

    # Leave netcommon installed but omit its dependency from both image and
    # pins. Add a pinned distribution with missing and incompatible libraries.
    service = service_factory()
    service.stop()
    tag = f"plexus-environment/check:{service.install}"
    (tmp_path / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: example-probe\nVersion: 1.0\n"
        "Requires-Dist: example-library>=1\nRequires-Dist: requests<1\n"
        'Requires-Dist: optional-library; extra == "optional"\n\n',
        encoding="utf-8",
    )
    (tmp_path / "Dockerfile").write_text(
        f"FROM {_IMAGE}\nUSER root\n"
        "RUN rm -rf /usr/share/ansible/collections/ansible_collections/ansible/utils\n"
        "COPY METADATA /usr/local/lib/python3.14/site-packages/example_probe-1.0.dist-info/METADATA\n"
        "USER runner\n",
        encoding="utf-8",
    )
    _docker("build", "--network", "none", "-t", tag, str(tmp_path))
    try:
        shipped = builtin_pins()
        pins = {
            **shipped,
            "collections": [item for item in shipped["collections"] if not item.startswith("ansible.utils==")],
            "packages": sorted([*shipped["packages"], "example-probe==1.0"]),
        }
        image = _docker("image", "inspect", "--format", "{{.Id}}", tag)
        with open(service.conf, "a", encoding="utf-8") as handle:
            handle.write(f"check_image.{spec_digest(pins)} = {image}\n")
        service.start()
        result = await check_environment(1, pins)
        assert not result["ok"], result
        assert result["ansible_core"] == pins["ansible_core"]
        assert result["collections"] == pins["collections"]
        assert "ansible.utils" in result["error"] and "example-library" in result["error"]
        assert "Incompatible dependencies: requests" in result["error"]
        assert "optional-library" not in result["error"] and "Missing packages" not in result["error"]
    finally:
        service.wait_until_no_container()
        _docker("image", "rm", tag)


async def test_a_real_playbook_runs_apart_from_plexus(service_factory, monkeypatch, tmp_path):
    # Both the app and the service inherit these, but the run must not.
    key_path = tmp_path / "state" / "netcontrol.key"
    key_path.parent.mkdir()
    key_path.write_text(_KEY_TEXT, encoding="utf-8")
    monkeypatch.setenv("APP_DATABASE_URL", _DATABASE_ADDRESS)
    monkeypatch.setenv("APP_ENCRYPTION_KEY_FILE", str(key_path))
    service = service_factory()
    run_dirs_before = _run_dirs()
    log = _Log()

    result = await _run(_LOOK_PLAYBOOK, log, extra_vars={"key_path": str(key_path)}, job_id=7)

    assert result.status == "success", log.text
    assert (result.hosts_ok, result.hosts_failed, result.hosts_skipped) == (1, 0, 0), log.text
    assert result.ok_hosts == ["plexus-check"] and result.end_reason is None
    # The same lines as a run inside the server, in the order Ansible gave them.
    assert log.lines[0].startswith("Launching Ansible playbook (1 host(s)"), log.text
    assert any(line.startswith("Isolated run: environment Built-in") for line in log.lines), log.text
    assert any(line.startswith("OK: Run a module in the run") for line in log.lines), log.text
    assert any(line.startswith("Playbook finished: successful (ok=1 failed=0 skipped=0)") for line in log.lines)
    # The run saw nothing of Plexus: not its database address, not its key
    # file, not its folder, not one of its variables.
    assert "DB=[]" in log.text, log.text
    assert "KEY=unreadable" in log.text, log.text
    assert "APP=absent" in log.text, log.text
    assert "PLEXUS_VARIABLES=0" in log.text, log.text
    assert _KEY_TEXT not in log.text and "only-plexus-knows-this" not in log.text
    # It ran as an unprivileged user on a read-only file system.
    assert "USER=1000" in log.text and "ROOT=read-only" in log.text, log.text
    # Nothing is left: no run directory on the app's disk, no container.
    assert _run_dirs() == run_dirs_before
    service.wait_until_no_container()


async def test_a_dry_run_changes_nothing(service_factory):
    service_factory()
    log = _Log()

    result = await _run(_DRY_RUN_PLAYBOOK, log, dry_run=True)

    assert result.status == "success", log.text
    assert "check_mode=True" in log.lines[0]
    assert any(line.startswith("SKIPPED: Change something") for line in log.lines), log.text
    assert not any(line.startswith("CHANGED:") for line in log.lines), log.text


async def test_a_run_cannot_read_another_runs_files(service_factory):
    service = service_factory()
    first_log, second_log = _Log(), _Log()
    first = asyncio.ensure_future(_run(_FIRST_RUN_PLAYBOOK, first_log))
    try:
        await asyncio.wait_for(first_log.up.wait(), 45)
        (container,) = service.containers()
        for folder in ("/tmp", "/runner"):
            assert _docker("exec", container, "cat", f"{folder}/first-run-marker") == "kept-by-the-first-run"

        result = await _run(_SECOND_RUN_PLAYBOOK, second_log)

        assert result.status == "success", second_log.text
        # Its own files are there; the first run's are nowhere.
        assert "FOUND=0" in second_log.text, second_log.text
        assert "OWN=present" in second_log.text, second_log.text
        assert not first.done(), first_log.text
    finally:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    service.wait_until_no_container()


@pytest.mark.parametrize("callback_fails", [False, True], ids=["healthy-log", "first-event-raises"])
async def test_cancel_stops_the_playbook_and_removes_the_run(service_factory, callback_fails):
    service = service_factory()

    class CancelLog(_Log):
        async def on_event(self, event) -> None:
            await super().on_event(event)
            if callback_fails and event.message.startswith(_UP_LINE):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as exc:
                    raise RuntimeError("log unavailable during cancellation") from exc

    log = CancelLog()
    run = asyncio.ensure_future(_run(_WAITING_PLAYBOOK, log))
    await asyncio.wait_for(log.up.wait(), 45)
    assert len(service.containers()) == 1

    cancelled_at = time.monotonic()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    if callback_fails:
        assert log.lines[-1] == _UP_LINE
    # The job's own wait for a cancelled runner is 5 seconds.
    assert time.monotonic() - cancelled_at < 5, "the cancel held the job longer than its wind-down wait"
    # The playbook really stopped: its container is gone, not left to finish.
    service.wait_until_no_container(30)


async def test_a_failed_log_stops_an_isolated_run_without_another_callback(service_factory):
    service = service_factory()

    class BrokenLog(_Log):
        async def on_event(self, event) -> None:
            await super().on_event(event)
            if self.up.is_set():
                raise RuntimeError("log unavailable")

    log = BrokenLog()
    result = await asyncio.wait_for(_run(_WAITING_PLAYBOOK, log), 45)
    assert result.status == "failed" and result.end_reason == "interrupted"
    assert log.lines[-1] == _UP_LINE
    service.wait_until_no_container(30)


async def test_isolated_job_masks_live_and_saved_output_before_cancellation(service_factory, monkeypatch):
    import routes.database as db
    from netcontrol.routes import jobs

    service = service_factory()
    await db.init_db()
    playbook = await db.create_playbook("isolated-log", "isolated-log.yml", content=_MASK_PLAYBOOK, type="ansible")
    job_id = await db.create_job(playbook, None, dry_run=False)
    await db.start_job(job_id)
    await jobs._open_job_backlog(job_id)
    backlog = jobs._job_live_backlogs[job_id]
    secret = _CREDENTIALS["password"]
    task = asyncio.create_task(
        jobs._run_ansible_job(job_id, _MASK_PLAYBOOK, _HOSTS, _CREDENTIALS, "plexus_targets", False, _LOCAL, {secret})
    )
    monkeypatch.setitem(jobs._running_job_tasks, job_id, task)
    try:
        async with asyncio.timeout(45):
            while not any("masked=" in e["message"] for e in backlog):
                assert not task.done(), list(backlog)
                await asyncio.sleep(0.05)
        live = "".join(e["message"] for e in backlog)
        assert secret not in live and "masked=********" in live
        assert await jobs._cancel_job(job_id, "operator")
        await task
        assert not await jobs._cancel_job(job_id, "other-operator")
        job = await db.get_job(job_id)
        assert job and job["status"] == "cancelled"
        saved = "".join(e["message"] for e in await db.get_job_events(job_id))
        assert secret not in saved and "masked=********" in saved
        assert saved.endswith(jobs._JOB_CANCELLED_LINE)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    service.wait_until_no_container()


async def test_a_run_past_its_time_limit_is_stopped(service_factory):
    service = service_factory(default_time_seconds=8)
    log = _Log()

    result = await asyncio.wait_for(_run(_WAITING_PLAYBOOK, log), 60)

    assert result.status == "failed" and result.end_reason == "interrupted", log.text
    assert "The run passed its time limit of 8 seconds and was stopped." in log.lines, log.text
    assert any(line.startswith("Playbook interrupted") for line in log.lines), log.text
    service.wait_until_no_container()


async def test_a_run_whose_container_dies_fails_and_leaves_nothing(service_factory):
    service = service_factory()
    log = _Log()
    run = asyncio.ensure_future(_run(_WAITING_PLAYBOOK, log))
    await asyncio.wait_for(log.up.wait(), 45)
    (container,) = service.containers()

    _docker("kill", container)
    result = await asyncio.wait_for(run, 30)

    assert result.status == "failed" and result.end_reason == "interrupted", log.text
    assert result.hosts_ok == 0 and result.failed_hosts == ["plexus-check"]
    assert any(line.startswith("The run's container stopped before the playbook finished") for line in log.lines)
    service.wait_until_no_container()


async def test_cleanup_retries_after_docker_recovers_without_stopping_another_run(service_factory, tmp_path):
    # Simulate an outage for this broker only. Killing the attached CLI
    # leaves the real run alive, as with Docker live restore.
    client = tmp_path / "docker-client"
    outage = tmp_path / "offline"
    attempts = tmp_path / "attempts"
    write_script(
        client,
        """#!/bin/sh
dir=$(dirname "$0")
if [ -f "$dir/offline" ]; then
    case "$1" in
        ps|rm) echo "$1" >> "$dir/attempts" ;;
    esac
    exit 1
fi
if [ "$1" = run ]; then echo "$$" > "$dir/attached"; fi
exec docker "$@"
""",
    )
    service = service_factory(docker=str(client))
    assert service.process is not None
    other_log, log = _Log(), _Log()
    other = asyncio.create_task(_run(_WAITING_PLAYBOOK, other_log))
    tasks = [other]
    try:
        await asyncio.wait_for(other_log.up.wait(), 35)
        (survivor,) = service.containers()
        run = asyncio.create_task(_run(_WAITING_PLAYBOOK, log))
        tasks.append(run)
        await asyncio.wait_for(log.up.wait(), 35)
        (abandoned,) = set(service.containers()) - {survivor}
        outage.touch()
        os.kill(int((tmp_path / "attached").read_text()), signal.SIGKILL)
        result = await asyncio.wait_for(run, 10)
        assert result.status == "failed" and result.end_reason == "interrupted", log.text
        async with asyncio.timeout(10):
            while not attempts.exists() or len(attempts.read_text().splitlines()) < 3:
                assert service.process.poll() is None, "the broker exited during the outage"
                await asyncio.sleep(0.1)
        assert _docker("inspect", "--format", "{{.State.Running}}", abandoned) == "true"
        outage.unlink()
        async with asyncio.timeout(15):
            while abandoned in service.containers():
                assert not other.done(), other_log.text
                await asyncio.sleep(0.25)
        assert service.containers() == [survivor]
        assert _docker("inspect", "--format", "{{.State.Running}}", survivor) == "true"
        assert not other.done()
    finally:
        outage.unlink(missing_ok=True)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    service.wait_until_no_container()


async def test_a_dead_runner_service_fails_the_run_and_its_restart_cleans_up(service_factory):
    service = service_factory()
    log = _Log()
    run = asyncio.ensure_future(_run(_WAITING_PLAYBOOK, log))
    await asyncio.wait_for(log.up.wait(), 45)
    assert len(service.containers()) == 1

    service.kill()
    result = await asyncio.wait_for(run, 30)

    assert result.status == "failed" and result.end_reason == "interrupted", log.text
    assert "The runner service stopped before the run finished." in log.lines, log.text
    # The service removes what a crash left behind before it listens again.
    service.start()
    assert service.containers() == []


async def test_without_the_runner_service_a_required_run_is_not_started(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ANSIBLE_ISOLATION", "required")
    monkeypatch.setenv("APP_ANSIBLE_BROKER_SOCKET", str(tmp_path / "nobody-listens.sock"))
    log = _Log()

    result = await _run(_WAITING_PLAYBOOK, log)

    assert result.status == "failed" and result.end_reason == "not_started"
    assert len(log.lines) == 1 and "the runner service does not answer on this server" in log.lines[0]
