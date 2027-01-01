"""Check that the image holds an Ansible collection for every mapped device type.

Plexus turns a host's Netmiko ``device_type`` into an ``ansible_network_os``
(``netcontrol/ansible_device_types.py``), and that value names the Ansible
collection a playbook for the host needs. The Docker image installs the
collections of ``requirements-ansible.yml``; nothing is downloaded when a job
runs, so a device type added to the table without its collection would fail
on every install with an error that does not say why.

With no arguments (the CI step) this script fails when:

* a mapped device type has neither a collection pinned in
  ``requirements-ansible.yml`` nor an entry in ``UNSUPPORTED_DEVICE_TYPES``
  (built-in SSH types such as ``linux`` need none);
* a pinned version is not exact, a collection is listed twice, or the
  collection of the network connection plugin is missing;
* an unsupported entry names a device type that is not mapped, or has no
  reason;
* ``docs/jobs.md`` ("Ansible collections in the image") does not list a
  pinned collection with its version, or a mapped device type with its
  collection or as not supported;
* ``requirements-ansible-git.yml``, the Git fallback for Ansible Galaxy,
  does not list the same collections and versions in its release comments,
  or an entry is not a full commit of an https Git repository;
* the ``Dockerfile`` no longer installs the file, or no longer falls back.

With ``--installed DIR`` (a step of the image build, DIR being the
collections path) it checks the table and, in place of the guide and the
Dockerfile, what was really installed: exactly the
pinned collections at the pinned versions, every dependency a collection
declares met by another installed one, a connection plugin for every
supported device type, and files the app's own user can read.

Usage:
  python tools/check_ansible_collections.py
  python tools/check_ansible_collections.py --installed /usr/share/ansible/collections
  python tools/check_ansible_collections.py --root DIR     # another checkout
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import stat
import sys
from pathlib import Path
from types import ModuleType

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

REPO_ROOT = Path(__file__).resolve().parent.parent

DEVICE_TYPES_FILE = "netcontrol/ansible_device_types.py"
PINS_FILE = "requirements-ansible.yml"
# The same releases from their Git repositories: what the image build uses
# when Ansible Galaxy does not answer.
GIT_PINS_FILE = "requirements-ansible-git.yml"
GUIDE_FILE = "docs/jobs.md"
GUIDE_HEADING = "## Ansible collections in the image"
# What the guide says in the row of a device type that is not supported.
GUIDE_UNSUPPORTED = "Not supported"
# What it says for a device type that needs no collection.
GUIDE_BUILT_IN = "built in"

_EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_COLLECTION_NAME = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_GIT_URL = re.compile(r"^https://[^\s,#]+\.git$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_GIT_RELEASE = re.compile(r"\s*#\s+(\S+)\s+(\S+)\s+\(tag (\S+)\)\s*")

# Review the SSH helper when updating arubanetworks.aoscx. This is the
# 4.4.0 file after the Dockerfile removes automatic device provisioning.
_AOSCX_SSH_SHA256 = "22156d775a36333cbdd184972ac679723c0e2b1b73f9d8b496c1e44b62ac2a79"


def load_device_types(root: Path) -> ModuleType:
    """The device type module, loaded by path: it imports nothing, so this
    works where the application's dependencies are not installed."""
    path = root / DEVICE_TYPES_FILE
    spec = importlib.util.spec_from_file_location("plexus_ansible_device_types", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_pins(root: Path, errors: list[str]) -> dict[str, str]:
    """``{collection: version}`` of the pin file; problems go to ``errors``."""
    path = root / PINS_FILE
    if not path.is_file():
        errors.append(f"{PINS_FILE} is missing")
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = data.get("collections") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        errors.append(f"{PINS_FILE} has no 'collections' list")
        return {}
    pins: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"name", "version"}:
            errors.append(f"{PINS_FILE}: every entry has exactly 'name' and 'version', not {entry!r}")
            continue
        name, version = entry["name"], entry["version"]
        if not isinstance(name, str) or not _COLLECTION_NAME.match(name):
            errors.append(f"{PINS_FILE}: {name!r} is not a collection name (namespace.name)")
            continue
        if name in pins:
            errors.append(f"{PINS_FILE}: {name} is listed twice")
        if not isinstance(version, str) or not _EXACT_VERSION.match(version):
            errors.append(f'{PINS_FILE}: {name} must be pinned to one exact version in quotes ("1.2.3"), not {version!r}')
            continue
        pins[name] = version
    return pins


def required_collections(device_types: ModuleType) -> dict[str, list[str]]:
    """``{collection: [device types that need it]}`` for the supported
    device types, the collection of the connection plugin included."""
    needed: dict[str, list[str]] = {}
    unsupported = device_types.UNSUPPORTED_DEVICE_TYPES
    for device_type, network_os in device_types.DEVICE_TYPE_MAP.items():
        if device_type in unsupported:
            continue
        collection = device_types.collection_of(network_os)
        if collection is not None:
            needed.setdefault(collection, []).append(device_type)
            connection = device_types.collection_of(device_types.ansible_connection(device_type))
            if connection is not None:
                needed.setdefault(connection, []).append(device_type)
    return needed


def check_table(device_types: ModuleType, pins: dict[str, str]) -> list[str]:
    """Every mapped device type has a pinned collection or is listed as
    unsupported."""
    errors: list[str] = []
    mapped = device_types.DEVICE_TYPE_MAP
    unsupported = device_types.UNSUPPORTED_DEVICE_TYPES
    for device_type, reason in unsupported.items():
        if device_type not in mapped:
            errors.append(f"UNSUPPORTED_DEVICE_TYPES names {device_type}, which DEVICE_TYPE_MAP does not map")
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"UNSUPPORTED_DEVICE_TYPES[{device_type!r}] has no reason")
    for device_type, network_os in mapped.items():
        if device_type in unsupported or device_type in device_types.SSH_DEVICE_TYPES:
            continue
        if device_types.collection_of(network_os) is None:
            errors.append(
                f"device type {device_type} maps to {network_os!r}, which names no collection: map it to a "
                f"plugin of a collection, add it to SSH_DEVICE_TYPES, or list it in UNSUPPORTED_DEVICE_TYPES"
            )
    for collection, users in required_collections(device_types).items():
        if collection not in pins:
            errors.append(
                f"device type(s) {', '.join(users)} need the collection {collection}: pin it in {PINS_FILE}, or "
                f"list the device type(s) in UNSUPPORTED_DEVICE_TYPES ({DEVICE_TYPES_FILE}) with the reason"
            )
    return errors


def guide_section(root: Path) -> str | None:
    """The text of the guide's collections section, or None without one."""
    path = root / GUIDE_FILE
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        start = lines.index(GUIDE_HEADING)
    except ValueError:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start + 1 : end])


def _rows_with(section: str, cell: str) -> list[str]:
    """Table rows of ``section`` whose first cell is ``cell`` in backticks."""
    return [line for line in section.splitlines() if line.startswith(f"| `{cell}` |")]


def check_guide(root: Path, device_types: ModuleType, pins: dict[str, str]) -> list[str]:
    """The user guide lists what is included and what is not supported."""
    section = guide_section(root)
    if section is None:
        return [f"{GUIDE_FILE} has no section '{GUIDE_HEADING}'"]
    errors: list[str] = []
    for collection, version in pins.items():
        rows = _rows_with(section, collection)
        if not any(f"| {version} |" in row for row in rows):
            errors.append(f"{GUIDE_FILE}: no table row starts with `{collection}` and gives version {version}")
    unsupported = device_types.UNSUPPORTED_DEVICE_TYPES
    for device_type, network_os in device_types.DEVICE_TYPE_MAP.items():
        rows = _rows_with(section, device_type)
        if device_type in unsupported:
            wanted = GUIDE_UNSUPPORTED
        else:
            collection = device_types.collection_of(network_os)
            wanted = f"`{collection}`" if collection is not None else GUIDE_BUILT_IN
        if len(rows) != 1:
            errors.append(f"{GUIDE_FILE}: expected one table row starting with `{device_type}`, found {len(rows)}")
            continue
        row = rows[0]
        if wanted not in row:
            errors.append(f"{GUIDE_FILE}: the row of `{device_type}` does not say {wanted}")
        if (GUIDE_UNSUPPORTED in row) != (device_type in unsupported):
            errors.append(
                f"{GUIDE_FILE}: the row of `{device_type}` and UNSUPPORTED_DEVICE_TYPES disagree on whether it is supported"
            )
    return errors


def _git_entries(text: str) -> list[tuple[int, object]]:
    """Keep the zero-based line of each entry so only its own comment counts."""
    loader = yaml.SafeLoader(text)
    try:
        document = loader.get_single_node()
        if not isinstance(document, yaml.MappingNode):
            return []
        lists = [value for key, value in document.value if key.value == "collections"]
        if len(lists) != 1 or not isinstance(lists[0], yaml.SequenceNode):
            return []
        return [(item.start_mark.line, loader.construct_document(item)) for item in lists[0].value]
    finally:
        loader.dispose()


def check_git_pins(root: Path, pins: dict[str, str]) -> list[str]:
    """Each fallback commit must be labelled with its collection and pinned release."""
    path = root / GIT_PINS_FILE
    if not path.is_file():
        return [f"{GIT_PINS_FILE} is missing"]
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    entries = _git_entries(text)
    if not entries:
        return [f"{GIT_PINS_FILE} has no 'collections' list"]
    errors: list[str] = []
    urls: set[str] = set()
    names: set[str] = set()
    for line, entry in entries:
        release = _GIT_RELEASE.fullmatch(lines[line - 1]) if line else None
        if release is None:
            errors.append(f"{GIT_PINS_FILE}:{line + 1}: expected '# namespace.name 1.2.3 (tag v1.2.3)' above entry")
        else:
            name, version, tag = release.groups()
            if name in names:
                errors.append(f"{GIT_PINS_FILE}: {name} is listed twice")
            names.add(name)
            if name not in pins:
                errors.append(f"{GIT_PINS_FILE}: {name} is not pinned in {PINS_FILE}")
            elif version != pins[name]:
                errors.append(f"{GIT_PINS_FILE}: {name} lists {version}, but {PINS_FILE} pins {pins[name]}")
            if tag not in (version, f"v{version}"):
                errors.append(f"{GIT_PINS_FILE}: {name} tag {tag} does not match version {version}")

        if not isinstance(entry, dict) or set(entry) != {"name", "type", "version"}:
            errors.append(f"{GIT_PINS_FILE}: every entry has exactly 'name', 'type' and 'version', not {entry!r}")
            continue
        url, commit = entry["name"], entry["version"]
        if entry["type"] != "git" or not isinstance(url, str) or not _GIT_URL.match(url):
            errors.append(f"{GIT_PINS_FILE}: {url!r} must be an https URL ending in .git, with 'type: git'")
            continue
        if url in urls:
            errors.append(f"{GIT_PINS_FILE}: {url} is listed twice")
        urls.add(url)
        if not isinstance(commit, str) or not _COMMIT.match(commit):
            errors.append(f"{GIT_PINS_FILE}: {url} must be pinned to a full commit hash, not {commit!r}")
    for name in sorted(pins.keys() - names):
        errors.append(f"{GIT_PINS_FILE}: missing Git source for {name} {pins[name]}")
    return errors


def check_dockerfile(root: Path) -> list[str]:
    """The image build installs the pin file and checks the result."""
    path = root / "Dockerfile"
    if not path.is_file():
        return ["Dockerfile is missing"]
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    if not re.search(rf"ansible-galaxy collection install\b[^\n]*--no-deps[^\n]*-r {re.escape(PINS_FILE)}", text):
        errors.append(f"Dockerfile does not run 'ansible-galaxy collection install --no-deps -r {PINS_FILE}'")
    if not re.search(rf"ansible-galaxy collection install\b[^\n]*--no-deps[^\n]*-r {re.escape(GIT_PINS_FILE)}", text):
        errors.append(
            f"Dockerfile does not fall back to 'ansible-galaxy collection install --no-deps -r {GIT_PINS_FILE}'"
        )
    if "tools/check_ansible_collections.py --installed" not in text:
        errors.append("Dockerfile does not run 'tools/check_ansible_collections.py --installed' on the result")
    return errors


def _manifest(path: Path) -> dict:
    info = json.loads(path.read_text(encoding="utf-8")).get("collection_info")
    return info if isinstance(info, dict) else {}


def check_installed(collections_dir: Path, device_types: ModuleType, pins: dict[str, str]) -> list[str]:
    """What ``collections_dir`` (a collections path) really holds."""
    base = collections_dir / "ansible_collections"
    if not base.is_dir():
        return [f"{base} does not exist: no collection is installed"]
    errors: list[str] = []
    installed: dict[str, str] = {}
    dependencies: dict[str, dict[str, str]] = {}
    for manifest in sorted(base.glob("*/*/MANIFEST.json")):
        if not manifest.is_file():
            # The readability pass below reports dangling links.
            continue
        name = f"{manifest.parent.parent.name}.{manifest.parent.name}"
        info = _manifest(manifest)
        installed[name] = str(info.get("version", ""))
        deps = info.get("dependencies")
        dependencies[name] = deps if isinstance(deps, dict) else {}

    for name, version in pins.items():
        if name not in installed:
            errors.append(f"{name} {version} is pinned but not installed under {base}")
        elif installed[name] != version:
            errors.append(f"{name} is installed at {installed[name]}, not the pinned {version}")
    for name in installed:
        if name not in pins:
            errors.append(f"{name} {installed[name]} is installed but not pinned in {PINS_FILE}")

    if "arubanetworks.aoscx" in installed:
        utils = base / "arubanetworks/aoscx/plugins/module_utils"
        helper = utils / "aoscx.py"
        if (
            (utils / "aoscx_ztp.py").exists()
            or not helper.is_file()
            or hashlib.sha256(helper.read_bytes()).hexdigest() != _AOSCX_SSH_SHA256
        ):
            errors.append("arubanetworks.aoscx: expected the reviewed SSH helper without automatic device setup")

    for name, deps in dependencies.items():
        for dep, wanted in deps.items():
            if dep not in installed:
                errors.append(f"{name} depends on {dep} ({wanted}), which is not installed: pin it in {PINS_FILE}")
                continue
            if wanted.strip() in ("", "*"):
                continue
            try:
                met = SpecifierSet(wanted).contains(Version(installed[dep]), prereleases=True)
            except (InvalidSpecifier, InvalidVersion):
                errors.append(f"{name} depends on {dep} {wanted!r}, which cannot be compared with {installed[dep]!r}")
                continue
            if not met:
                errors.append(f"{name} depends on {dep} {wanted}, but {installed[dep]} is installed")

    # A supported device type needs a plugin its connection can load: the
    # terminal plugin network_cli looks up by ansible_network_os, or an
    # httpapi plugin for a platform a play reaches over its HTTPS API.
    unsupported = device_types.UNSUPPORTED_DEVICE_TYPES
    for device_type, network_os in device_types.DEVICE_TYPE_MAP.items():
        collection = device_types.collection_of(network_os)
        if device_type in unsupported or collection is None or collection not in installed:
            continue
        namespace, name = collection.split(".")
        plugin = network_os.split(".")[-1]
        plugins = base / namespace / name / "plugins"
        if not any((plugins / kind / f"{plugin}.py").is_file() for kind in ("terminal", "httpapi")):
            errors.append(
                f"device type {device_type}: {collection} {installed[collection]} has no terminal or httpapi "
                f"plugin named {plugin}, so {network_os} cannot connect"
            )

    # The app runs as its own user, not as the root that installed these.
    unreadable = 0
    for path in [base, *base.rglob("*")]:
        try:
            mode = path.stat().st_mode
        except OSError as exc:
            problem = f"cannot inspect {path}: {exc.strerror}"
        else:
            need = stat.S_IROTH | (stat.S_IXOTH if stat.S_ISDIR(mode) else 0)
            if mode & need == need:
                continue
            problem = f"{path} is not readable by other users (mode {stat.filemode(mode)})"
        unreadable += 1
        if unreadable <= 5:
            errors.append(problem)
    if unreadable > 5:
        errors.append(f"... and {unreadable - 5} more paths under {base} other users cannot read")
    return errors


def run(root: Path, installed: Path | None) -> list[str]:
    errors: list[str] = []
    device_types = load_device_types(root)
    pins = read_pins(root, errors)
    errors += check_table(device_types, pins)
    if installed is None:
        errors += check_guide(root, device_types, pins)
        errors += check_git_pins(root, pins)
        errors += check_dockerfile(root)
    else:
        # In the image build: the guide and the Dockerfile are CI's part.
        errors += check_installed(installed, device_types, pins)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="the checkout to check (default: this one)")
    parser.add_argument(
        "--installed",
        type=Path,
        metavar="DIR",
        help="check the collections installed under DIR (a collections path) instead of the guide and the Dockerfile",
    )
    args = parser.parse_args(argv)
    errors = run(args.root, args.installed)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"\n{len(errors)} problem(s) with the Ansible collections of the image.", file=sys.stderr)
        return 1
    if args.installed is not None:
        print(f"OK: {args.installed} holds exactly the pinned Ansible collections, readable by every user.")
    else:
        print("OK: every mapped device type has a pinned Ansible collection or is listed as unsupported.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
