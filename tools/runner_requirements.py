"""The Python packages of the Ansible run image, taken from the app's lock.

``python tools/runner_requirements.py requirements-lock.txt`` prints the
entries of the hashed lock that Ansible needs: ``ROOTS`` and everything they
pull in, copied line for line with their versions, markers and hashes. The
run image (``deploy/runner/Dockerfile``) installs that list with
``--require-hashes``, so an isolated run has the same Ansible and the same
libraries as a run inside the server had, and none of the server's own
packages (the web framework, the database driver).

The lock is written by ``uv pip compile``: an entry is a ``name==version``
line, its hash lines, and a ``# via`` comment naming what requires it.
"""

from __future__ import annotations

import re
import sys

# What a playbook run needs: Ansible and its runner, and the libraries the
# network collections of requirements-ansible.yml call (SSH, parsing).
ROOTS = (
    "ansible-core",
    "ansible-runner",
    "paramiko",
    "scp",
    "netaddr",
    "textfsm",
    "ntc-templates",
    "lxml",
    "requests",
    "jsonschema",
    "six",
)
# A root the lock must hold: without it the image cannot run a playbook.
REQUIRED = ("ansible-core", "ansible-runner")

_ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock(text: str) -> dict[str, tuple[str, set[str]]]:
    """Each package of the lock: its entry, line for line, and the names
    that require it."""
    entries: dict[str, tuple[list[str], set[str]]] = {}
    current: tuple[list[str], set[str]] | None = None
    in_via = False
    for line in text.splitlines():
        match = _ENTRY.match(line)
        if match:
            current = ([line], set())
            entries[_key(match.group(1))] = current
            in_via = False
            continue
        if current is None or not line.startswith(" "):
            current = None if not line.startswith(" ") else current
            continue
        current[0].append(line)
        comment = line.strip()
        if comment.startswith("# via"):
            in_via = True
            comment = comment[len("# via") :]
        elif in_via and comment.startswith("#"):
            comment = comment[1:]
        else:
            continue
        parent = comment.strip()
        if parent and not parent.startswith("-r "):
            current[1].add(_key(parent))
    return {name: ("\n".join(lines), parents) for name, (lines, parents) in entries.items()}


def select(entries: dict[str, tuple[str, set[str]]]) -> list[str]:
    """The names of ``ROOTS`` found in the lock and of everything they pull
    in, sorted."""
    missing = [name for name in REQUIRED if name not in entries]
    if missing:
        raise SystemExit(f"The lock does not hold {', '.join(missing)}: the run image cannot be built from it.")
    chosen = {name for name in ROOTS if name in entries}
    grown = True
    while grown:
        grown = False
        for name, (_, parents) in entries.items():
            if name not in chosen and parents & chosen:
                chosen.add(name)
                grown = True
    return sorted(chosen)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: runner_requirements.py <hashed lock file>", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as handle:
        entries = parse_lock(handle.read())
    print(f"# The entries of {argv[1].rsplit('/', 1)[-1]} an Ansible run needs (tools/runner_requirements.py).")
    for name in select(entries):
        print(entries[name][0])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
