"""A real Ansible run through Plexus's own Ansible backend.

Nothing is mocked: ``execute_ansible_playbook`` writes the playbook and the
inventory it builds from a Plexus host, starts the real ``ansible-playbook``
program through ansible-runner and reads the run's events back. The play
targets the inventory group Plexus generates and runs on this machine itself
(connection ``local``), so no device and no SSH server is needed.

This is the check that the packages Plexus installs are enough to run an
Ansible task: ansible-runner only drives Ansible, the ``ansible-playbook``
program comes from ansible-core. Where it is installed (every platform but
Windows) a missing program fails this test; it does not skip.
"""

from __future__ import annotations

import shutil
import sys

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Ansible cannot run on a Windows control node, so ansible-core is not installed there "
    "(requirements.txt); this test runs on Linux and macOS.",
)

_PLAYBOOK = """\
- name: Plexus Ansible backend check
  hosts: plexus_targets
  gather_facts: false
  tasks:
    - name: Run a module on the target
      ansible.builtin.ping:

    - name: Read an inventory value
      ansible.builtin.debug:
        msg: "target address {{ ansible_host }}"
"""


async def test_localhost_playbook_succeeds_through_the_backend():
    assert shutil.which("ansible-playbook"), (
        "The ansible-playbook program is not installed. It comes from ansible-core in "
        "requirements.txt and the hashed locks; without it no Ansible task can run."
    )
    from routes import ansible_runner_backend as backend

    messages: list[tuple[str, str, str]] = []

    async def on_event(event) -> None:
        messages.append((event.level, event.host, event.message))

    result = await backend.execute_ansible_playbook(
        _PLAYBOOK,
        hosts=[{"hostname": "plexus-check", "ip_address": "127.0.0.1", "device_type": "linux"}],
        credentials={"username": "plexus-check", "password": "not-used-by-a-local-run"},
        # The inventory gives a Linux host the ssh connection; run on this
        # machine instead, with the interpreter the tests themselves use.
        extra_vars={"ansible_connection": "local", "ansible_python_interpreter": sys.executable},
        event_callback=on_event,
    )

    log = "\n".join(f"{level} [{host}] {message}" for level, host, message in messages)
    assert result.status == "success", log
    assert (result.hosts_ok, result.hosts_failed, result.hosts_skipped) == (1, 0, 0), log
    # Both tasks ran on the inventory host and reported back.
    ok_tasks = [message for level, host, message in messages if level == "success" and host == "plexus-check"]
    assert any("Run a module on the target" in message for message in ok_tasks), log
    assert any("Read an inventory value" in message for message in ok_tasks), log
    assert any(message.startswith("Playbook finished: successful") for _, _, message in messages), log
    # The run directory, which holds the inventory, is gone again.
    assert not backend._ACTIVE_RUN_DIRS
