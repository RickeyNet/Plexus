"""deploy/upgrade.sh, run for real against a throwaway checkout.

The script is what the in-app **Install** button runs on the host. Here it
runs with a ``docker`` that records its calls and answers the few questions
the script asks, and with a git checkout made for the test: ``seed`` is the
remote, ``install`` is the host's clone of it. Every name is invented.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import netcontrol.routes.admin_updates as admin_updates
import pytest

from shell_harness import bash_path, write_script

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "deploy" / "upgrade.sh"
IMAGE_REPO = "registry.example.com/acme/plexus"
OLD_IMAGE = f"{IMAGE_REPO}:edge"
NEW_IMAGE = f"{IMAGE_REPO}:sha-0123456789ab"
OLD_IMAGE_ID = "sha256:" + "a" * 64
NEW_IMAGE_ID = "sha256:" + "b" * 64

BASH = bash_path()
pytestmark = pytest.mark.skipif(BASH is None or shutil.which("git") is None, reason="needs bash and git")

# What the script asks docker, and the answers. Health follows the image in
# .env: an image listed in STUB_DIR/bad_image never becomes healthy.
DOCKER_STUB = r"""#!/bin/bash
args="$*"
echo "${args}" >> "${STUB_DIR}/docker.log"
case "${args}" in
    "compose version"*|"info"*) exit 0 ;;
    "compose exec -T postgres pg_dump"*) echo "-- dump"; exit 0 ;;
    # A restore: the snapshot loads into plexus_restore (kept in
    # STUB_DIR/loaded; STUB_DIR/load_fails makes it fail), the rest are
    # statements against the maintenance database.
    "compose exec -T postgres createdb"*|"compose stop plexus") exit 0 ;;
    "compose exec -T postgres psql"*" -d plexus_restore")
        cat > "${STUB_DIR}/loaded"
        if [[ -f "${STUB_DIR}/load_fails" ]]; then echo 'ERROR:  syntax error' >&2; exit 3; fi
        exit 0 ;;
    "compose exec -T postgres psql"*" -d postgres -c "*) exit 0 ;;
    "inspect --format={{.Config.Image}} plexus-app") cat "${STUB_DIR}/running_image"; exit 0 ;;
    # The app runs the old image until the stack is started.
    "inspect --format={{.Image}} plexus-app")
        if [[ -f "${STUB_DIR}/up" ]]; then echo "__NEW_IMAGE_ID__"; else echo "__OLD_IMAGE_ID__"; fi; exit 0 ;;
    "inspect plexus-nginx") exit 0 ;;
    # Untagged images (STUB_DIR/dangling): app images unless listed in
    # STUB_DIR/foreign; one listed in STUB_DIR/in_use cannot be removed.
    "images --no-trunc --quiet --filter dangling=true") cat "${STUB_DIR}/dangling" 2>/dev/null; exit 0 ;;
    "image inspect --format"*" sha256:"*)
        if grep -qxF "${args##* }" "${STUB_DIR}/foreign" 2>/dev/null; then echo "PATH=/usr/bin"; else echo "PLEXUS_GIT_SHA="; fi
        exit 0 ;;
    "image rm "*) if grep -qxF "${args#image rm }" "${STUB_DIR}/in_use" 2>/dev/null; then exit 1; fi; exit 0 ;;
    "image inspect --format"*) echo "PLEXUS_GIT_SHA=$(cat "${STUB_DIR}/image_sha")"; exit 0 ;;
    # Every image is on the host unless listed in STUB_DIR/gone.
    "image inspect "*) if grep -qxF "${args#image inspect }" "${STUB_DIR}/gone" 2>/dev/null; then exit 1; fi; exit 0 ;;
    "pull "*|"tag "*) exit 0 ;;
    "compose up -d --force-recreate --no-deps nginx")
        sha256sum deploy/nginx.conf | cut -d' ' -f1 > "${STUB_DIR}/nginx_conf"; exit 0 ;;
    "compose up -d") touch "${STUB_DIR}/up"; exit 0 ;;
    "compose build plexus") exit 0 ;;
    "exec plexus-nginx sha256sum"*) echo "$(cat "${STUB_DIR}/nginx_conf")  default.conf"; exit 0 ;;
    "exec plexus-nginx nginx -s reload") exit 0 ;;
    "exec plexus-app python -c"*)
        image="$(grep '^PLEXUS_IMAGE=' .env | cut -d= -f2-)"
        if grep -qxF "${image}" "${STUB_DIR}/bad_image" 2>/dev/null; then exit 1; fi
        exit 0 ;;
    "logs --tail 40 plexus-app") echo 'column "auto_clear" does not exist'; exit 0 ;;
esac
echo "docker stub: unexpected call: ${args}" >&2
exit 97
""".replace("__OLD_IMAGE_ID__", OLD_IMAGE_ID).replace("__NEW_IMAGE_ID__", NEW_IMAGE_ID)


class Host:
    """A host with Plexus installed from ``seed`` at its first commit."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.seed = tmp / "seed"
        self.install = tmp / "install"
        self.stub = tmp / "stub"
        self.bin = tmp / "bin"
        gitconfig = tmp / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = Test\n\temail = test@example.com\n[core]\n\tautocrlf = false\n"
            "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n",
            encoding="utf-8",
        )
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "STUB_DIR": self.stub.as_posix(),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            # The stub answers at once; no need to wait for a real container.
            "PLEXUS_HEALTHCHECK_TIMEOUT": "3",
            "PLEXUS_PROXY_TIMEOUT": "3",
        }
        for directory in (self.seed, self.stub, self.bin):
            directory.mkdir()
        self._write(self.bin / "docker", DOCKER_STUB)
        self._write(self.bin / "sleep", "#!/bin/bash\nexit 0\n")

        self._write(self.seed / ".gitignore", ".env\n.env.tmp\nstate/\n")
        self._write(self.seed / "docker-compose.yml", "services: {}  # first\n")
        self._write(self.seed / "deploy" / "nginx.conf", "# first\n")
        self._write(self.seed / "deploy" / "upgrade.sh", SCRIPT.read_text(encoding="utf-8"))
        self.git(self.seed, "init", "--quiet", "-b", "main")
        self.first = self.commit("first")
        self.git(tmp, "clone", "--quiet", str(self.seed), str(self.install))

        # The remote moves on: new compose file and nginx.conf.
        self._write(self.seed / "docker-compose.yml", "services: {}  # second\n")
        self._write(self.seed / "deploy" / "nginx.conf", "# second\n")
        self.second = self.commit("second")

        self._write(self.install / ".env", f"POSTGRES_USER=plexus\nPLEXUS_IMAGE={OLD_IMAGE}\n")
        self._write(self.stub / "running_image", OLD_IMAGE + "\n")
        self._write(self.stub / "image_sha", self.second + "\n")
        self._write(self.stub / "nginx_conf", self._sha256(self.install / "deploy" / "nginx.conf") + "\n")

    @staticmethod
    def _write(path: Path, text: str) -> None:
        write_script(path, text)

    @staticmethod
    def _sha256(path: Path) -> str:
        import hashlib

        return hashlib.sha256(path.read_bytes()).hexdigest()

    def git(self, cwd: Path, *args: str) -> str:
        done = subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit(self, message: str) -> str:
        self.git(self.seed, "add", "-A")
        self.git(self.seed, "commit", "--quiet", "-m", message)
        return self.git(self.seed, "rev-parse", "HEAD")

    def upgrade(self, *args: str) -> subprocess.CompletedProcess[str]:
        assert BASH is not None
        return subprocess.run(
            [BASH, "deploy/upgrade.sh", *args],
            cwd=self.install,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )

    def head(self) -> str:
        return self.git(self.install, "rev-parse", "HEAD")

    def branch(self) -> str:
        """The branch HEAD is on, or "" when it is detached."""
        done = subprocess.run(
            ["git", "symbolic-ref", "-q", "--short", "HEAD"],
            cwd=self.install,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.stdout.strip()

    def docker_calls(self) -> list[str]:
        return (self.stub / "docker.log").read_text(encoding="utf-8").splitlines()

    def env_image(self) -> str:
        lines = (self.install / ".env").read_text(encoding="utf-8").splitlines()
        return next(line.split("=", 1)[1] for line in lines if line.startswith("PLEXUS_IMAGE="))

    def rollback_record(self) -> dict[str, str]:
        text = (self.install / "state" / ".upgrade-previous").read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def _stage(host: Host, done: subprocess.CompletedProcess[str]) -> dict[str, object] | None:
    """What Settings > System shows for this output: the script writes the
    step markers, the app reads them from the updater's log."""
    log = host.tmp / "upgrade.log"
    log.write_text(done.stdout + done.stderr, encoding="utf-8")
    return admin_updates._read_stage(log)


def test_an_image_upgrade_moves_the_host_files_and_restarts_what_changed(host: Host) -> None:
    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr

    # The checkout is at the commit the image was built from, still on its branch.
    assert host.head() == host.second
    assert host.branch() == "main"
    assert (host.install / "docker-compose.yml").read_text(encoding="utf-8") == "services: {}  # second\n"
    assert host.env_image() == NEW_IMAGE

    calls = host.docker_calls()
    assert f"pull {NEW_IMAGE}" in calls
    # The whole stack, not only the app; nginx again because its file changed.
    assert "compose up -d" in calls
    assert "compose up -d plexus" not in calls
    assert calls.index("compose up -d") < calls.index("compose up -d --force-recreate --no-deps nginx")
    # The app is asked directly, then through nginx.
    probes = [call for call in calls if call.startswith("exec plexus-app python -c")]
    assert any("localhost:8080/api/health" in call for call in probes)
    assert any("https://nginx/api/health" in call for call in probes)

    snapshot = next((host.install / "state" / "backups" / "upgrades").glob("db-*.sql.gz"))
    assert host.rollback_record() | {"PREV_AT": ""} == {
        "PREV_MODE": "image",
        "PREV_IMAGE": OLD_IMAGE,
        "PREV_IMAGE_ID": OLD_IMAGE_ID,
        "PREV_HOST_REF": host.first,
        "PREV_HOST_BRANCH": "main",
        "PREV_DB_SNAPSHOT": f"state/backups/upgrades/{snapshot.name}",
        "PREV_AT": "",
    }
    assert "WARN" not in done.stdout
    assert _stage(host, done) == {
        "steps": ["snapshot", "download", "host_files", "restart", "health"],
        "current": "health",
        "rolling_back": False,
    }
    markers = [line.split("] ", 1)[1] for line in done.stdout.splitlines() if "] STAGE: " in line]
    assert markers == [f"STAGE: {step}" for step in ("snapshot", "download", "host_files", "restart", "health")]


def test_a_healthy_upgrade_removes_old_app_images_but_not_the_rollback_one(host: Host) -> None:
    older, foreign, in_use = ("sha256:" + c * 64 for c in "cde")
    # Untagged after the pull: the image that ran (the rollback target), one
    # from an upgrade before, another program's image and one a stopped
    # container still uses. The running image is listed too, to be sure.
    dangling = [OLD_IMAGE_ID, older, foreign, in_use, NEW_IMAGE_ID]
    # LF only, as docker prints them.
    (host.stub / "dangling").write_bytes(("\n".join(dangling) + "\n").encode())
    (host.stub / "foreign").write_bytes((foreign + "\n").encode())
    (host.stub / "in_use").write_bytes((in_use + "\n").encode())

    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr

    calls = host.docker_calls()
    removals = [call for call in calls if call.startswith("image rm ")]
    assert removals == [f"image rm {older}", f"image rm {in_use}"]
    # Only once the new version is up and reachable.
    assert calls.index(removals[0]) > max(i for i, call in enumerate(calls) if "https://nginx/api/health" in call)
    assert "Removed 1 old app image(s)" in done.stdout
    assert host.rollback_record()["PREV_IMAGE_ID"] == OLD_IMAGE_ID


def test_a_failed_upgrade_removes_no_image(host: Host) -> None:
    (host.stub / "dangling").write_bytes(("sha256:" + "c" * 64 + "\n").encode())
    (host.stub / "bad_image").write_text(NEW_IMAGE, encoding="utf-8")

    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 3, done.stdout + done.stderr
    assert not [call for call in host.docker_calls() if call.startswith(("images ", "image rm "))]


def test_nginx_is_left_alone_when_its_file_did_not_change(host: Host) -> None:
    (host.stub / "image_sha").write_text(host.first + "\n", encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Host files are at" in done.stdout
    assert not [call for call in host.docker_calls() if "--force-recreate" in call]


def test_edited_host_files_stay_and_the_log_says_so(host: Host) -> None:
    (host.install / "docker-compose.yml").write_text("services: {}  # edited here\n", encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    assert (host.install / "docker-compose.yml").read_text(encoding="utf-8") == "services: {}  # edited here\n"
    assert "WARN: files of this checkout were edited" in done.stdout
    assert "docker-compose.yml" in done.stdout
    # The app image is still updated.
    assert host.env_image() == NEW_IMAGE


def test_host_files_do_not_move_to_a_commit_outside_the_default_branch(host: Host) -> None:
    # A commit the remote has, on a branch that is not its default one.
    host.git(host.seed, "checkout", "--quiet", "-b", "side")
    host._write(host.seed / "deploy" / "nginx.conf", "# from a side branch\n")
    side = host.commit("side")
    host.git(host.seed, "checkout", "--quiet", "main")
    (host.stub / "image_sha").write_text(side + "\n", encoding="utf-8")

    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    assert f"WARN: commit {side[:12]} of {NEW_IMAGE} is not on origin/main or a tag" in done.stdout


def test_a_branch_that_left_the_remote_history_is_not_touched(host: Host) -> None:
    # The remote was rewritten, or somebody committed on the host.
    host.git(host.install, "commit", "--quiet", "--allow-empty", "-m", "only here")
    local = host.head()

    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.second
    assert host.branch() == ""  # detached
    assert host.git(host.install, "rev-parse", "main") == local


def test_the_rollback_record_takes_no_branch_name_a_shell_would_run(host: Host) -> None:
    # git allows this name.
    host.git(host.install, "checkout", "--quiet", "-b", "x$(touch${IFS}pwned)")
    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.rollback_record()["PREV_HOST_BRANCH"] == ""

    done = host.upgrade("--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    assert not (host.install / "pwned").exists()


def test_the_rollback_record_takes_no_image_name_a_shell_would_run(host: Host) -> None:
    (host.stub / "running_image").write_text("x$(touch${IFS}pwned)\n", encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "rollback will not work" in done.stdout + done.stderr
    assert not (host.install / "state" / ".upgrade-previous").exists()
    assert not (host.install / "pwned").exists()


def test_the_rollback_record_is_read_and_not_run(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    record = host.install / "state" / ".upgrade-previous"
    # Lines a shell would run, and a name the script does not own.
    with record.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("PREV_NOTE=$(touch pwned)\ntouch pwned\nPATH=/nowhere\n")

    done = host.upgrade("--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.env_image() == OLD_IMAGE
    assert host.head() == host.first
    assert not (host.install / "pwned").exists()


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")
def test_the_database_snapshot_is_for_the_owner_only(host: Host) -> None:
    folder = host.install / "state" / "backups" / "upgrades"
    folder.mkdir(parents=True)
    earlier = folder / "db-20200101-000000.sql.gz"
    earlier.write_bytes(b"")
    earlier.chmod(0o644)
    folder.chmod(0o755)

    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    assert folder.stat().st_mode & 0o777 == 0o700
    snapshots = sorted(folder.glob("db-*.sql.gz"))
    assert len(snapshots) == 2
    assert all(path.stat().st_mode & 0o077 == 0 for path in snapshots)


def test_host_files_stay_when_asked(host: Host) -> None:
    done = host.upgrade("--image", NEW_IMAGE, "--no-host-files", "--skip-backup")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    # The plan names only the steps this run has.
    assert _stage(host, done) == {
        "steps": ["download", "restart", "health"],
        "current": "health",
        "rolling_back": False,
    }


def test_a_version_that_does_not_start_is_rolled_back(host: Host) -> None:
    (host.stub / "bad_image").write_text(NEW_IMAGE, encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE)
    output = done.stdout + done.stderr
    assert done.returncode == 3, output

    # Why it failed, from the new version's own log.
    assert 'column "auto_clear" does not exist' in output
    assert "Upgrade failed and the previous version was put back." in output
    # And how to put the database back too, should the old version need it.
    snapshot = next((host.install / "state" / "backups" / "upgrades").glob("db-*.sql.gz"))
    assert f"bash deploy/upgrade.sh --restore-db state/backups/upgrades/{snapshot.name}" in output

    # The image that ran before, by its id (the tag may name the new one by
    # now), the host files and the branch are back.
    calls = host.docker_calls()
    assert f"tag {OLD_IMAGE_ID} {OLD_IMAGE}" in calls
    assert f"pull {OLD_IMAGE}" not in calls
    assert host.env_image() == OLD_IMAGE
    assert host.head() == host.first
    assert host.branch() == "main"
    assert calls.count("compose up -d") == 2
    # The page shows the step that failed and that the way back began; the
    # steps of the rollback are not steps of this run.
    assert _stage(host, done) == {
        "steps": ["snapshot", "download", "host_files", "restart", "health"],
        "current": "health",
        "rolling_back": True,
    }
    # Nothing is left to roll back to: what runs is the previous version.
    assert not (host.install / "state" / ".upgrade-previous").exists()


def test_a_rollback_that_fails_too_says_so_and_keeps_its_record(host: Host) -> None:
    (host.stub / "bad_image").write_text(f"{NEW_IMAGE}\n{OLD_IMAGE}\n", encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE)
    output = done.stdout + done.stderr
    assert done.returncode == 1, output
    assert "the previous version could not be put back either" in output
    assert "previous version was put back." not in output
    # Still there for another try by hand.
    assert host.rollback_record()["PREV_IMAGE"] == OLD_IMAGE


def test_a_failed_upgrade_is_left_as_it_is_when_asked(host: Host) -> None:
    (host.stub / "bad_image").write_text(NEW_IMAGE, encoding="utf-8")
    done = host.upgrade("--image", NEW_IMAGE, "--no-auto-rollback")
    output = done.stdout + done.stderr
    assert done.returncode == 1, output
    assert "bash deploy/upgrade.sh --rollback" in output
    assert "bash deploy/upgrade.sh --rollback --restore-db" in output
    assert host.env_image() == NEW_IMAGE
    assert host.head() == host.second


def test_rollback_on_request_restores_the_image_and_the_host_files(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    done = host.upgrade("--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.env_image() == OLD_IMAGE
    assert host.head() == host.first
    assert host.branch() == "main"
    calls = host.docker_calls()
    assert f"tag {OLD_IMAGE_ID} {OLD_IMAGE}" in calls
    assert _stage(host, done) == {"steps": ["restore", "restart", "health"], "current": "health", "rolling_back": False}
    # nginx gets its old file back as well.
    assert "compose up -d --force-recreate --no-deps nginx" in calls


def test_a_git_update_of_an_image_install_rolls_back_to_that_image(host: Host) -> None:
    # The app ran a pulled image (its version baked in); the update builds
    # the commit locally. The way back is the image, not a build.
    done = host.upgrade()
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.second
    assert host.env_image() == ""
    record = host.rollback_record()
    assert (record["PREV_MODE"], record["PREV_REF"]) == ("git", host.first)
    assert (record["PREV_IMAGE_ID"], record["PREV_PLEXUS_IMAGE"]) == (OLD_IMAGE_ID, OLD_IMAGE)
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    done = host.upgrade("--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    assert host.env_image() == OLD_IMAGE
    calls = host.docker_calls()
    assert f"tag {OLD_IMAGE_ID} {OLD_IMAGE}" in calls
    assert "compose build plexus" not in calls


@pytest.mark.parametrize("gone", [False, True])
def test_a_git_rollback_of_a_local_build_reuses_the_image_that_ran(host: Host, gone: bool) -> None:
    host._write(host.install / ".env", "POSTGRES_USER=plexus\n")
    assert host.upgrade().returncode == 0
    assert host.rollback_record()["PREV_PLEXUS_IMAGE"] == ""
    if gone:
        (host.stub / "gone").write_bytes((OLD_IMAGE_ID + "\n").encode())
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    done = host.upgrade("--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    calls = host.docker_calls()
    if gone:
        # Removed since: build the commit, as before.
        assert "compose build plexus" in calls
        assert not [call for call in calls if call.startswith("tag ")]
    else:
        assert f"tag {OLD_IMAGE_ID} plexus-app:local" in calls
        assert "compose build plexus" not in calls


def _restore_calls(host: Host) -> list[str]:
    """The database steps of a restore and the start after it, in order."""
    marks = ("compose exec -T postgres createdb", "compose exec -T postgres psql", "compose stop", "compose up -d")
    return [call for call in host.docker_calls() if call.startswith(marks)]


def test_rollback_puts_the_upgrade_snapshot_back_before_the_previous_version_starts(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    snapshot = host.rollback_record()["PREV_DB_SNAPSHOT"]
    assert snapshot.startswith("state/backups/upgrades/db-")
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    done = host.upgrade("--rollback", "--restore-db")
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert host.env_image() == OLD_IMAGE
    # The snapshot of the upgrade went into a new database while the app
    # ran; the app stopped only for the swap, and the previous version
    # started on the restored database.
    assert (host.stub / "loaded").read_text(encoding="utf-8") == "-- dump\n"
    admin = "compose exec -T postgres psql -q -X -v ON_ERROR_STOP=1 -U plexus -d postgres -c"
    assert _restore_calls(host) == [
        f'{admin} DROP DATABASE IF EXISTS "plexus_restore"',
        "compose exec -T postgres createdb -U plexus -O plexus -T template0 plexus_restore",
        "compose exec -T postgres psql -q -X -v ON_ERROR_STOP=1 -U plexus -d plexus_restore",
        "compose stop plexus",
        f'{admin} DROP DATABASE IF EXISTS "plexus_before_restore"',
        f"{admin} SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE datname IN ('plexus', 'plexus_restore') AND pid <> pg_backend_pid()",
        f'{admin} ALTER DATABASE "plexus" RENAME TO "plexus_before_restore"',
        f'{admin} ALTER DATABASE "plexus_restore" RENAME TO "plexus"',
        "compose up -d",
        # The previous nginx.conf is back as well.
        "compose up -d --force-recreate --no-deps nginx",
    ]
    assert "kept as plexus_before_restore" in output
    assert _stage(host, done) == {"steps": ["restore", "restart", "health"], "current": "health", "rolling_back": False}


def test_a_snapshot_that_does_not_load_leaves_the_database_alone(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    snapshot = host.install / host.rollback_record()["PREV_DB_SNAPSHOT"]
    (host.stub / "load_fails").write_text("", encoding="utf-8")
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    # A relative path, as the hint after a failed upgrade prints it.
    done = host.upgrade("--restore-db", os.path.relpath(snapshot, host.install))
    output = done.stdout + done.stderr
    assert done.returncode == 1, output
    assert "the snapshot did not load (above) - plexus is unchanged" in output
    calls = _restore_calls(host)
    assert "compose stop plexus" not in calls
    assert not [call for call in calls if "RENAME" in call]
    # The half-loaded copy goes.
    assert calls[-1].endswith('DROP DATABASE IF EXISTS "plexus_restore"')
    # A restore has no upgrade to undo.
    assert "--rollback" not in output


def test_a_damaged_snapshot_is_refused_before_anything_moves(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE).returncode == 0
    snapshot = host.install / host.rollback_record()["PREV_DB_SNAPSHOT"]
    snapshot.write_bytes(snapshot.read_bytes()[:-6])
    (host.stub / "docker.log").write_text("", encoding="utf-8")

    done = host.upgrade("--rollback", "--restore-db")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "is not a complete gzip file - nothing was changed" in done.stderr
    assert host.docker_calls() == ["compose version", "info"]
    assert host.env_image() == NEW_IMAGE
    assert host.head() == host.second


def test_rollback_of_an_upgrade_without_a_snapshot_names_the_way_out(host: Host) -> None:
    assert host.upgrade("--image", NEW_IMAGE, "--skip-backup").returncode == 0
    assert host.rollback_record()["PREV_DB_SNAPSHOT"] == ""

    done = host.upgrade("--rollback", "--restore-db")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "no database snapshot on record" in done.stderr
    assert host.env_image() == NEW_IMAGE


@pytest.mark.parametrize(
    "args",
    [("--restore-db",), ("--image", NEW_IMAGE, "--restore-db", "x.sql.gz"), ("--restore-db", "missing.sql.gz")],
)
def test_restore_db_is_refused_where_it_does_not_belong(host: Host, args: tuple[str, ...]) -> None:
    done = host.upgrade(*args)
    assert done.returncode == 2, done.stdout + done.stderr
    assert not (host.stub / "docker.log").exists()


def test_a_dry_run_changes_nothing(host: Host) -> None:
    done = host.upgrade("--image", NEW_IMAGE, "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head() == host.first
    assert host.env_image() == OLD_IMAGE
    assert "DRY-RUN: move docker-compose.yml and deploy/" in done.stdout
    assert not [call for call in host.docker_calls() if call.startswith(("pull", "compose up", "tag"))]
