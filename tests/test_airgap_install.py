"""deploy/airgap/install.sh and deploy/upgrade.sh --bundle, run for real.

The installer runs from a bundle made here (the layout bundle.sh writes,
with small stand-in files for the image tars) against a ``docker`` that
records its calls and keeps a little state: which containers run and which
image the bundle's tag names. The full run, with real images and no
network, is .github/workflows/airgap.yml. Every name is invented.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from shell_harness import bash_path, write_script

REPO = Path(__file__).resolve().parents[1]
BASH = bash_path()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")

APP_IMAGE = "plexus:airgap"
OLD_APP_ID = "sha256:" + "a" * 64
PG_IMAGE = "postgres:16-alpine"
PG_ID = "sha256:" + "b" * 64
NGINX_IMAGE = "nginx:1.31.9-alpine"
NGINX_ID = "sha256:" + "c" * 64

# The tag plexus:airgap names the image of the last `docker load` of
# plexus.tar ("new") until a `docker tag <old id>` points it back ("old").
# The app is unhealthy while it runs "new" and STUB_DIR/bad_new exists.
DOCKER_STUB = r"""#!/bin/bash
args="$*"
echo "${args}" >> "${STUB_DIR}/docker.log"
case "${args}" in
    "--version") echo "Docker version 99.0.0"; exit 0 ;;
    "compose version"*|"info"*) exit 0 ;;
    "inspect plexus-app") [ -f "${STUB_DIR}/running" ]; exit $? ;;
    "inspect plexus-nginx") exit 0 ;;
    "compose exec -T postgres pg_dump"*) echo "-- dump"; exit 0 ;;
    "inspect --format={{.Config.Image}} plexus-app") echo "__APP__"; exit 0 ;;
    "inspect --format={{.Image}} plexus-app") echo "__OLD_APP_ID__"; exit 0 ;;
    "inspect --format={{.Config.Image}} plexus-postgres") echo "__PG__"; exit 0 ;;
    "inspect --format={{.Image}} plexus-postgres") echo "__PG_ID__"; exit 0 ;;
    "inspect --format={{.Config.Image}} plexus-nginx") echo "__NGINX__"; exit 0 ;;
    "inspect --format={{.Image}} plexus-nginx") echo "__NGINX_ID__"; exit 0 ;;
    "load -i "*plexus.tar) echo new > "${STUB_DIR}/app_tag"; exit 0 ;;
    "load -i "*) exit 0 ;;
    "image inspect sha256:"*) exit 0 ;;
    "images --no-trunc --quiet --filter dangling=true") exit 0 ;;
    "tag __OLD_APP_ID__ __APP__") echo old > "${STUB_DIR}/app_tag"; exit 0 ;;
    "tag "*) exit 0 ;;
    "compose up -d")
        # nginx starts with the nginx.conf of this folder.
        touch "${STUB_DIR}/running"
        [ -f "${STUB_DIR}/nginx_conf" ] || sha256sum deploy/nginx.conf | cut -d' ' -f1 > "${STUB_DIR}/nginx_conf"
        exit 0 ;;
    "compose up -d --force-recreate --no-deps nginx")
        sha256sum deploy/nginx.conf | cut -d' ' -f1 > "${STUB_DIR}/nginx_conf"; exit 0 ;;
    "exec plexus-nginx sha256sum"*) echo "$(cat "${STUB_DIR}/nginx_conf" 2>/dev/null)  default.conf"; exit 0 ;;
    "exec plexus-nginx nginx -s reload") exit 0 ;;
    "exec plexus-app python -c"*)
        if [ -f "${STUB_DIR}/bad_new" ] && [ "$(cat "${STUB_DIR}/app_tag")" = new ]; then exit 1; fi
        exit 0 ;;
    "logs --tail "*" plexus-app") echo 'relation "widgets" does not exist'; exit 0 ;;
    "compose ps"*) exit 0 ;;
esac
echo "docker stub: unexpected call: ${args}" >&2
exit 97
"""
for name, value in {
    "__APP__": APP_IMAGE,
    "__OLD_APP_ID__": OLD_APP_ID,
    "__PG__": PG_IMAGE,
    "__PG_ID__": PG_ID,
    "__NGINX__": NGINX_IMAGE,
    "__NGINX_ID__": NGINX_ID,
}.items():
    DOCKER_STUB = DOCKER_STUB.replace(name, value)

# deploy/setup.sh makes .env (random secrets) and a certificate with
# openssl; here only .env, the way it does.
SETUP_STUB = """#!/bin/bash
echo setup >> "${STUB_DIR}/setup.log"
if [ ! -f .env ]; then
    (umask 077; cp .env.example .env)
fi
"""


def _arch() -> str:
    machine = platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)


class Site:
    """An unpacked bundle, an empty install folder and the tools around them."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bundle = tmp / "plexus-airgap-bundle"
        self.install_dir = tmp / "opt" / "plexus"
        self.stub = tmp / "stub"
        self.bin = tmp / "bin"
        for directory in (self.stub, self.bin):
            directory.mkdir()
        write_script(self.bin / "docker", DOCKER_STUB)
        self.env = {
            **os.environ,
            "STUB_DIR": self.stub.as_posix(),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "INSTALL_DIR": self.install_dir.as_posix(),
            "PLEXUS_INSTALL_BACKUP_CRON": "false",
            "PLEXUS_HEALTHCHECK_TIMEOUT": "3",
            "PLEXUS_PROXY_TIMEOUT": "3",
            # Exported functions: bash runs them before any command of
            # PATH, and Git for Windows puts /usr/bin ahead of PATH. install.sh
            # runs as root; the tests do not.
            "BASH_FUNC_id%%": "() { echo 0; }",
            "BASH_FUNC_hostname%%": "() { echo plexus.example.com; }",
            "BASH_FUNC_sleep%%": "() { :; }",
            # Not on every test host; where it is, it must not be asked.
            "BASH_FUNC_ufw%%": "() { echo 'Status: inactive'; }",
        }
        self.make_bundle("1.4.0", compose="services: {}  # first\n", nginx="# first\n")

    def make_bundle(self, version: str, *, compose: str, nginx: str) -> None:
        if self.bundle.exists():
            shutil.rmtree(self.bundle)
        files = {
            "install.sh": (REPO / "deploy" / "airgap" / "install.sh").read_text(encoding="utf-8"),
            "images/plexus.tar": f"app {version}\n",
            "images/postgres.tar": "postgres\n",
            "images/nginx.tar": "nginx\n",
            "repo/docker-compose.yml": compose,
            "repo/docker-compose.airgap.yml": f"services:\n  postgres:\n    image: {PG_IMAGE}\n",
            "repo/.env.example": "POSTGRES_USER=plexus\nPLEXUS_UPDATE_CHANNEL=\n",
            "repo/deploy/nginx.conf": nginx,
            "repo/deploy/setup.sh": SETUP_STUB,
            "repo/deploy/upgrade.sh": (REPO / "deploy" / "upgrade.sh").read_text(encoding="utf-8"),
            "BUNDLE_INFO": (
                f"PLEXUS_VERSION={version}\nPLEXUS_IMAGE={APP_IMAGE}\n"
                f"PLATFORM=linux/{_arch()}\nUBUNTU_CODENAME=resolute\n"
            ),
        }
        for path, text in files.items():
            write_script(self.bundle / path, text)
        self.seal()

    def seal(self) -> None:
        """SHA256SUMS of the bundle's files, as bundle.sh writes it."""
        lines = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(self.bundle).as_posix()}"
            for path in sorted(self.bundle.rglob("*"))
            if path.is_file() and path.name != "SHA256SUMS"
        ]
        (self.bundle / "SHA256SUMS").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    def run(self, script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        assert BASH is not None
        return subprocess.run(
            [BASH, script.as_posix(), *args],
            cwd=self.tmp,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )

    def install(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run(self.bundle / "install.sh", *args)

    def calls(self) -> list[str]:
        log = self.stub / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def env_file(self) -> dict[str, str]:
        text = (self.install_dir / ".env").read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def read(self, path: str) -> str:
        return (self.install_dir / path).read_text(encoding="utf-8")

    def rollback_record(self) -> dict[str, str]:
        text = (self.install_dir / "state" / ".upgrade-previous").read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


@pytest.fixture
def installed(site: Site) -> Site:
    """1.4.0 runs; the bundle of 1.5.0 is unpacked next to it."""
    done = site.install()
    assert done.returncode == 0, done.stdout + done.stderr
    (site.stub / "docker.log").write_text("", encoding="utf-8")
    site.make_bundle("1.5.0", compose="services: {}  # second\n", nginx="# second\n")
    return site


def _output(done: subprocess.CompletedProcess[str]) -> str:
    return done.stdout + done.stderr


def test_a_first_install_loads_the_bundle_and_checks_the_app(site: Site) -> None:
    done = site.install()
    assert done.returncode == 0, _output(done)

    calls = site.calls()
    for image in ("nginx", "plexus", "postgres"):
        assert any(call.startswith("load -i ") and call.endswith(f"/images/{image}.tar") for call in calls), image
    # Nothing ran before: no snapshot, nothing to go back to.
    assert not [call for call in calls if "pg_dump" in call]
    assert not (site.install_dir / "state" / ".upgrade-previous").exists()
    # The bundle's files, its .env settings and setup.sh's .env.
    assert site.read("docker-compose.yml") == "services: {}  # first\n"
    assert site.read("deploy/upgrade.sh") == (REPO / "deploy" / "upgrade.sh").read_text(encoding="utf-8")
    assert (site.stub / "setup.log").exists()
    env = site.env_file()
    assert env["PLEXUS_IMAGE"] == APP_IMAGE
    assert env["COMPOSE_FILE"] == "docker-compose.yml:docker-compose.airgap.yml"
    assert env["PLEXUS_UPDATE_CHANNEL"] == "disabled"
    # Started, then asked directly and through nginx.
    assert "compose up -d" in calls
    probes = [call for call in calls if call.startswith("exec plexus-app python -c")]
    assert any("localhost:8080/api/health" in call for call in probes)
    assert any("https://nginx/api/health" in call for call in probes)
    assert "Plexus 1.4.0 is running." in done.stdout
    assert "First login: admin / netcontrol" in done.stdout


def test_a_damaged_bundle_changes_nothing(site: Site) -> None:
    (site.bundle / "images" / "nginx.tar").write_bytes(b"nginx, cut short")
    done = site.install()
    assert done.returncode == 1, _output(done)
    assert "files of the bundle are damaged" in done.stderr
    assert not [call for call in site.calls() if call.startswith(("load", "compose up"))]
    assert not site.install_dir.exists()


def test_a_bundle_for_another_architecture_stops_before_anything_changes(site: Site) -> None:
    info = site.bundle / "BUNDLE_INFO"
    info.write_text(info.read_text(encoding="utf-8").replace(f"linux/{_arch()}", "linux/s390x"), encoding="utf-8")
    site.seal()
    done = site.install()
    assert done.returncode == 1, _output(done)
    assert "the bundle is for linux/s390x" in done.stderr
    assert not site.calls() or not [call for call in site.calls() if call.startswith("load")]


def test_a_newer_bundle_updates_with_a_snapshot_and_a_way_back(installed: Site) -> None:
    site = installed
    env_before = site.env_file()
    done = site.install()
    assert done.returncode == 0, _output(done)

    calls = site.calls()
    assert any(call.startswith("compose exec -T postgres pg_dump") for call in calls)
    [snapshot] = (site.install_dir / "state" / "backups" / "upgrades").glob("db-*.sql.gz")
    # Snapshot and record first, then the new images.
    first_load = next(i for i, call in enumerate(calls) if call.startswith("load -i "))
    assert first_load > next(i for i, call in enumerate(calls) if "pg_dump" in call)
    assert site.rollback_record() | {"PREV_AT": ""} == {
        "PREV_MODE": "bundle",
        "PREV_IMAGE": APP_IMAGE,
        "PREV_IMAGE_ID": OLD_APP_ID,
        "PREV_HOST_REF": "",
        "PREV_HOST_BRANCH": "",
        "PREV_DB_SNAPSHOT": f"state/backups/upgrades/{snapshot.name}",
        "PREV_AT": "",
        "PREV_POSTGRES_IMAGE": PG_IMAGE,
        "PREV_POSTGRES_IMAGE_ID": PG_ID,
        "PREV_NGINX_IMAGE": NGINX_IMAGE,
        "PREV_NGINX_IMAGE_ID": NGINX_ID,
    }
    assert (site.install_dir / "state" / ".upgrade-previous-files.tar").is_file()
    # The new host files; nginx again, because its file changed.
    assert site.read("docker-compose.yml") == "services: {}  # second\n"
    assert "compose up -d --force-recreate --no-deps nginx" in calls
    # .env as it was (setup.sh does not touch an existing one).
    assert site.env_file() == env_before
    assert "Plexus 1.5.0 is running." in done.stdout
    assert "First login" not in done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="file modes")
def test_an_update_keeps_the_mode_of_env(installed: Site) -> None:
    env = installed.install_dir / ".env"
    env.chmod(0o600)
    assert installed.install().returncode == 0
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_a_channel_the_operator_chose_stays(installed: Site) -> None:
    env = installed.install_dir / ".env"
    env.write_text(
        env.read_text(encoding="utf-8").replace("PLEXUS_UPDATE_CHANNEL=disabled", "PLEXUS_UPDATE_CHANNEL=release")
    )
    assert installed.install().returncode == 0
    assert installed.env_file()["PLEXUS_UPDATE_CHANNEL"] == "release"


def test_a_new_version_that_does_not_start_is_rolled_back(installed: Site) -> None:
    site = installed
    (site.stub / "bad_new").touch()
    done = site.install()
    output = _output(done)
    assert done.returncode == 3, output

    assert 'relation "widgets" does not exist' in output
    assert "1.5.0 did not come up; the previous version runs again" in output
    calls = site.calls()
    # The images that ran before, by id: the tags name the loaded ones now.
    for image, image_id in ((APP_IMAGE, OLD_APP_ID), (PG_IMAGE, PG_ID), (NGINX_IMAGE, NGINX_ID)):
        assert f"tag {image_id} {image}" in calls
    assert not [call for call in calls if call.startswith("pull")]
    # The host files of 1.4.0, nginx with its old file.
    assert site.read("docker-compose.yml") == "services: {}  # first\n"
    assert site.read("deploy/nginx.conf") == "# first\n"
    assert calls.count("compose up -d --force-recreate --no-deps nginx") == 2
    assert not (site.install_dir / "state" / ".upgrade-previous").exists()
    assert not (site.install_dir / "state" / ".upgrade-previous-files.tar").exists()


def test_rollback_by_hand_after_a_bundle_update(installed: Site) -> None:
    site = installed
    assert site.install().returncode == 0
    (site.stub / "docker.log").write_text("", encoding="utf-8")

    done = site.run(site.install_dir / "deploy" / "upgrade.sh", "--rollback")
    assert done.returncode == 0, _output(done)
    assert f"tag {OLD_APP_ID} {APP_IMAGE}" in site.calls()
    assert site.read("docker-compose.yml") == "services: {}  # first\n"


def test_upgrade_by_hand_checks_the_bundle_itself(installed: Site) -> None:
    site = installed
    (site.bundle / "repo" / "deploy" / "nginx.conf").write_text("# changed after the build\n", encoding="utf-8")
    done = site.run(site.install_dir / "deploy" / "upgrade.sh", "--bundle", site.bundle.as_posix())
    assert done.returncode == 1, _output(done)
    assert "are damaged or were changed (SHA256SUMS)" in done.stderr
    assert not [call for call in site.calls() if call.startswith(("load", "compose up"))]
    assert site.read("deploy/nginx.conf") == "# first\n"
