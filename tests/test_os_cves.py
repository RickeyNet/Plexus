"""Server-side Linux package CVE check (netcontrol/integrations/os_cves,
docs/os-cve-feeds.md): version ordering, the parser child run for real on
small invented feeds and on hostile input, the check of its output, the
guarded download, storing, matching and the admin routes."""

from __future__ import annotations

import asyncio
import bz2
import gzip
import io
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from netcontrol.integrations import os_cves
from netcontrol.integrations.os_cves import assessment, feed_parser, feeds, records, sandbox, sync
from netcontrol.integrations.os_cves.versions import dpkg_compare, pacman_compare
from netcontrol.routes import outbound_http
from routes.db import os_cves as store
from starlette.testclient import TestClient

# ── Version ordering ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1.0", "1.0", 0),
        ("1.0", "1.1", -1),
        ("1.10", "1.9", 1),
        ("1:0.1", "2.0", 1),
        ("0:1.0", "1.0", 0),
        ("1.0~rc1", "1.0", -1),
        ("1.0~rc1", "1.0~rc2", -1),
        ("1.0~~", "1.0~", -1),
        ("1.0", "1.0+b1", -1),
        ("1.0-1", "1.0-1ubuntu0.1", -1),
        ("1.0-0", "1.0", 0),
        ("1.00", "1.0", 0),
        ("1.a", "1.+", -1),
        ("1.0-1.1", "1.0-1", 1),
        ("2.36-9+deb12u4", "2.36-9+deb12u10", -1),
        ("3.0.13-0ubuntu3.5", "3.0.13-0ubuntu3.10", -1),
        ("6.8.0-45", "6.8.0-100", -1),
    ],
)
def test_dpkg_ordering(a, b, expected):
    assert dpkg_compare(a, b) == expected
    assert dpkg_compare(b, a) == -expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1.0", "1.0", 0),
        ("1.0", "1.1", -1),
        ("1.0-1", "1.0-2", -1),
        ("1.0", "1.0-2", 0),
        ("1:1.0", "2.0", 1),
        ("1.0a", "1.0", -1),
        ("1.0.a", "1.0", 1),
        ("1.0rc1", "1.0.1", -1),
        ("1.0.1", "1.0rc1", 1),
        ("1..0", "1.0", 1),
        ("1.0_a", "1.0.a", 0),
        ("r1", "1", -1),
        ("1.2.3-1", "1.2.3-1.1", -1),
        ("2:1", "10:0", -1),
        ("20240101", "2.1", 1),
    ],
)
def test_pacman_ordering(a, b, expected):
    assert pacman_compare(a, b) == expected
    assert pacman_compare(b, a) == -expected


@pytest.mark.parametrize("bad", ["", "abc", "1.0 2", "1.0\n", "é1.0", "1" * 200])
def test_versions_that_do_not_parse_raise(bad):
    with pytest.raises(ValueError):
        dpkg_compare(bad, "1.0")
    if bad != "abc":
        with pytest.raises(ValueError):
            pacman_compare(bad, "1.0")


# ── Sample feeds (invented packages and CVE ids) ─────────────────────────────

_NS = (
    'xmlns="http://oval.mitre.org/XMLSchema/oval-definitions-5" '
    'xmlns:linux-def="http://oval.mitre.org/XMLSchema/oval-definitions-5#linux" '
    'xmlns:unix-def="http://oval.mitre.org/XMLSchema/oval-definitions-5#unix" '
    'xmlns:ind-def="http://oval.mitre.org/XMLSchema/oval-definitions-5#independent"'
)
_P = "oval:com.ubuntu.noble"


def _definition(number: str, cve: str | None, rating: str, criteria: str) -> str:
    ref = f'<reference source="CVE" ref_id="{cve}" ref_url="https://example.com/{cve}"/>' if cve else ""
    return (
        f'<definition id="{_P}:def:{number}" class="vulnerability" version="1"><metadata><title>t</title>{ref}'
        f"<advisory><severity>{rating}</severity></advisory></metadata>"
        f'<criteria><extend_definition definition_ref="{_P}:def:100" applicability_check="true"/>{criteria}</criteria>'
        "</definition>"
    )


def _criterion(test: str) -> str:
    return f'<criterion test_ref="{_P}:tst:{test}" comment="c"/>'


UBUNTU_OVAL = f"""<?xml version="1.0"?>
<oval_definitions {_NS}>
 <definitions>
  <definition id="{_P}:def:100" class="inventory" version="1"><metadata><title>release</title></metadata>
   <criteria><criterion test_ref="{_P}:tst:100"/></criteria></definition>
  {_definition("1", "CVE-2099-0001", "High", f'<criteria operator="OR">{_criterion("1")}</criteria>')}
  {_definition("2", "CVE-2099-0002", "Medium", _criterion("2"))}
  {
    _definition(
        "3",
        "CVE-2099-0003",
        "Low",
        '<criteria operator="OR">'
        f'<criteria operator="AND">{_criterion("10")}{_criterion("11")}</criteria>'
        f'<criteria operator="AND">{_criterion("12")}{_criterion("13")}</criteria></criteria>',
    )
}
  {_definition("4", "CVE-2099-0004", "Untriaged", _criterion("4"))}
  {_definition("5", None, "High", _criterion("2"))}
  {_definition("6", "CVE-2099-0006", "Critical", '<criteria negate="true">' + _criterion("2") + "</criteria>")}
  {_definition("7", "CVE-2099-0007", "Medium", _criterion("1"))}
 </definitions>
 <tests>
  <ind-def:textfilecontent54_test id="{_P}:tst:100" version="1" check="at least one">
   <ind-def:object object_ref="{_P}:obj:100"/></ind-def:textfilecontent54_test>
  <linux-def:dpkginfo_test id="{_P}:tst:1" version="1" check="at least one" check_existence="at_least_one_exists">
   <linux-def:object object_ref="{_P}:obj:1"/><linux-def:state state_ref="{_P}:ste:1"/></linux-def:dpkginfo_test>
  <linux-def:dpkginfo_test id="{_P}:tst:2" version="1" check="at least one" check_existence="at_least_one_exists">
   <linux-def:object object_ref="{_P}:obj:2"/></linux-def:dpkginfo_test>
  <linux-def:rpminfo_test id="{_P}:tst:4" version="1" check="at least one">
   <linux-def:object object_ref="{_P}:obj:2"/></linux-def:rpminfo_test>
  <unix-def:uname_test id="{_P}:tst:10" version="1" check="at least one" check_existence="at_least_one_exists">
   <unix-def:object object_ref="{_P}:obj:200"/><unix-def:state state_ref="{_P}:ste:10"/></unix-def:uname_test>
  <ind-def:variable_test id="{_P}:tst:11" version="1" check="all" check_existence="all_exist">
   <ind-def:object object_ref="{_P}:obj:210"/><ind-def:state state_ref="{_P}:ste:11"/></ind-def:variable_test>
  <unix-def:uname_test id="{_P}:tst:12" version="1" check="at least one" check_existence="at_least_one_exists">
   <unix-def:object object_ref="{_P}:obj:200"/><unix-def:state state_ref="{_P}:ste:12"/></unix-def:uname_test>
  <ind-def:variable_test id="{_P}:tst:13" version="1" check="all" check_existence="all_exist">
   <ind-def:object object_ref="{_P}:obj:210"/><ind-def:state state_ref="{_P}:ste:13"/></ind-def:variable_test>
 </tests>
 <objects>
  <unix-def:uname_object id="{_P}:obj:200" version="1"/>
  <ind-def:variable_object id="{_P}:obj:210" version="1"><ind-def:var_ref>{
    _P
}:var:200</ind-def:var_ref></ind-def:variable_object>
  <linux-def:dpkginfo_object id="{_P}:obj:1" version="1">
   <linux-def:name var_ref="{_P}:var:1" var_check="at least one"/></linux-def:dpkginfo_object>
  <linux-def:dpkginfo_object id="{
    _P
}:obj:2" version="1"><linux-def:name>demo-unfixed</linux-def:name></linux-def:dpkginfo_object>
 </objects>
 <states>
  <linux-def:dpkginfo_state id="{_P}:ste:1" version="1">
   <linux-def:evr datatype="debian_evr_string" operation="less than">0:1.2-3</linux-def:evr></linux-def:dpkginfo_state>
  <unix-def:uname_state id="{_P}:ste:10" version="1">
   <unix-def:os_release operation="pattern match">6\\.8\\.0\\-\\d+(\\-generic|\\-generic\\-64k)</unix-def:os_release></unix-def:uname_state>
  <ind-def:variable_state id="{_P}:ste:11" version="1">
   <ind-def:value datatype="debian_evr_string" operation="less than">0:6.8.0-50</ind-def:value></ind-def:variable_state>
  <unix-def:uname_state id="{_P}:ste:12" version="1"><unix-def:machine_class>riscv64</unix-def:machine_class>
   <unix-def:os_release operation="pattern match">6\\.8\\.0\\-\\d+(\\-generic)</unix-def:os_release></unix-def:uname_state>
  <ind-def:variable_state id="{_P}:ste:13" version="1">
   <ind-def:value datatype="debian_evr_string" operation="less than">0:6.8.0-60</ind-def:value></ind-def:variable_state>
 </states>
 <variables>
  <local_variable id="{_P}:var:200" version="1" datatype="debian_evr_string" comment="kernel">
   <concat><literal_component>0:</literal_component>
    <regex_capture pattern="^([\\d|\\.]+-\\d+)[-|\\w]+$"><object_component object_ref="{
    _P
}:obj:200" item_field="os_release"/></regex_capture>
   </concat></local_variable>
  <constant_variable id="{
    _P
}:var:1" version="1" datatype="string"><value>libdemo1</value><value>demo-bin</value></constant_variable>
 </variables>
</oval_definitions>
"""

DEBIAN_TRACKER = {
    "demo": {
        "CVE-2099-1001": {
            "releases": {"bookworm": {"status": "resolved", "fixed_version": "1.2-1", "urgency": "high"}}
        },
        "CVE-2099-1002": {"releases": {"bookworm": {"status": "open", "urgency": "low**"}}},
        "CVE-2099-1003": {"releases": {"bookworm": {"status": "undetermined", "urgency": "not yet assigned"}}},
        "CVE-2099-1004": {"releases": {"bookworm": {"status": "resolved", "fixed_version": "0", "urgency": "medium"}}},
        "CVE-2099-1005": {"releases": {"trixie": {"status": "open", "urgency": "high"}}},
        "TEMP-0000000-ABCDEF": {"releases": {"bookworm": {"status": "open", "urgency": "low"}}},
    },
    "other": {"CVE-2099-1100": {"releases": {"bookworm": {"status": "open", "urgency": "high"}}}},
}

ARCH_GROUPS = [
    {
        "name": "AVG-1",
        "packages": ["demo"],
        "status": "Vulnerable",
        "severity": "High",
        "affected": "1.0-1",
        "fixed": "1.2-1",
        "issues": ["CVE-2099-2001", "CVE-2099-2002"],
    },
    {
        "name": "AVG-2",
        "packages": ["demo"],
        "status": "Fixed",
        "severity": "Critical",
        "affected": "1.0-1",
        "fixed": "1.1-1",
        "issues": ["CVE-2099-2001"],
    },
    {
        "name": "AVG-3",
        "packages": ["demo"],
        "status": "Unknown",
        "severity": "High",
        "affected": "0.1-1",
        "fixed": None,
        "issues": ["CVE-2099-2003"],
    },
    {
        "name": "AVG-4",
        "packages": ["nofix"],
        "status": "Vulnerable",
        "severity": "Low",
        "affected": "2.0-1",
        "fixed": None,
        "issues": ["CVE-2099-2004"],
    },
]

FEED_BYTES = {
    feeds.UBUNTU_FEED_URL.format(codename="noble"): bz2.compress(UBUNTU_OVAL.encode()),
    feeds.DEBIAN_FEED_URL: json.dumps(DEBIAN_TRACKER).encode(),
    feeds.ARCH_FEED_URL: json.dumps(ARCH_GROUPS).encode(),
}


def _write(tmp_path: Path, data: bytes, name: str = sync.INPUT_NAME) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


async def _parse(tmp_path: Path, fmt: str, data: bytes, argument: str = "") -> list[tuple]:
    _write(tmp_path, data)
    output = await sandbox.run_parser(tmp_path, fmt, sync.INPUT_NAME, argument)
    family = {"ubuntu-oval": "ubuntu", "debian-tracker": "debian", "arch-json": "arch"}[fmt]
    return list(records.read_records(str(output), family))


# ── The parser child, run for real ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_ubuntu_oval_is_read_into_tests_clauses_and_definitions(tmp_path):
    rows = await _parse(tmp_path, "ubuntu-oval", FEED_BYTES[feeds.UBUNTU_FEED_URL.format(codename="noble")], "noble")
    tests = {(r[2], r[3], r[4], r[5]) for r in rows if r[0] == "T"}
    assert ("dpkg_lt", "libdemo1", "0:1.2-3", "") in tests
    assert ("dpkg_lt", "demo-bin", "0:1.2-3", "") in tests
    assert ("dpkg_any", "demo-unfixed", "", "") in tests
    assert ("uname", "", "6.8.0", "-generic|-generic-64k") in tests
    assert ("uname", "riscv64", "6.8.0", "-generic") in tests
    assert ("kernel_lt", "", "0:6.8.0-50", "") in tests
    assert ("unknown", "", "", "") in tests  # the rpminfo test and the negated criteria
    definitions = {r[2]: r[3] for r in rows if r[0] == "D"}
    # A definition without a CVE reference is left out.
    assert definitions == {
        "CVE-2099-0001": "high",
        "CVE-2099-0002": "medium",
        "CVE-2099-0003": "low",
        "CVE-2099-0004": "unknown",
        "CVE-2099-0006": "critical",
        "CVE-2099-0007": "medium",
    }


@pytest.mark.asyncio
async def test_debian_and_arch_feeds_are_read(tmp_path):
    (tmp_path / "d").mkdir()
    debian = await _parse(tmp_path / "d", "debian-tracker", FEED_BYTES[feeds.DEBIAN_FEED_URL], "bookworm")
    kinds = sorted((r[2], r[3], r[4]) for r in debian if r[0] == "T")
    assert (
        ("src_lt", "demo", "1.2-1") in kinds
        and ("src_any", "demo", "") in kinds
        and ("src_unknown", "demo", "") in kinds
    )
    severities = {r[2]: r[3] for r in debian if r[0] == "D"}
    assert severities["CVE-2099-1001"] == "high" and severities["CVE-2099-1002"] == "unknown"
    assert "CVE-2099-1005" not in severities  # another release
    (tmp_path / "a").mkdir()
    arch = await _parse(tmp_path / "a", "arch-json", FEED_BYTES[feeds.ARCH_FEED_URL])
    assert {(r[2], r[3], r[4], r[5]) for r in arch if r[0] == "T"} == {
        ("pacman_range", "demo", "1.0-1", "1.2-1"),
        ("pacman_range", "demo", "1.0-1", "1.1-1"),
        ("pacman_range", "nofix", "2.0-1", ""),
    }


HOSTILE = [
    ("ubuntu-oval", bz2.compress(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><oval_definitions/>'), "noble"),
    ("ubuntu-oval", b"not bzip2 at all", "noble"),
    ("ubuntu-oval", bz2.compress(b"<oval_definitions><definitions>"), "noble"),
    ("ubuntu-oval", bz2.compress(UBUNTU_OVAL.encode()), "jammy"),  # not this release's feed
    ("debian-tracker", b'{"demo": [1, 2]}', "bookworm"),
    ("debian-tracker", b'{"demo": {} "x"', "bookworm"),
    ("arch-json", b"{}", ""),
    ("arch-json", b"[1, 2]", ""),
    ("arch-json", b"\xff\xfe", ""),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("fmt", "data", "argument"), HOSTILE)
async def test_hostile_feeds_are_rejected_by_the_child(tmp_path, fmt, data, argument):
    _write(tmp_path, data)
    with pytest.raises(sandbox.ParserError, match="rejected the feed"):
        await sandbox.run_parser(tmp_path, fmt, sync.INPUT_NAME, argument)


def test_decompression_and_size_caps_stop_the_parser(tmp_path, monkeypatch, capsys):
    bomb = bz2.compress(b"<" + b"a" * (4 * 1024 * 1024) + b">")
    _write(tmp_path, bomb, "bomb.bz2")
    monkeypatch.setattr(feed_parser, "MAX_XML_BYTES", 1024 * 1024)
    assert feed_parser.main(["ubuntu-oval", str(tmp_path / "bomb.bz2"), "noble"], io.StringIO()) == 2
    _write(tmp_path, json.dumps(ARCH_GROUPS).encode(), "arch.json")
    monkeypatch.setattr(feed_parser, "MAX_JSON_BYTES", 100)
    assert feed_parser.main(["arch-json", str(tmp_path / "arch.json")], io.StringIO()) == 2
    assert feed_parser.main(["debian-tracker", str(tmp_path / "arch.json"), "bookworm"], io.StringIO()) == 2
    assert feed_parser.main(["nothing"], io.StringIO()) == 64
    # Only the exception type reaches standard error, never feed text.
    assert set(capsys.readouterr().err.split()) <= {"FeedError", "ParseError"}


@pytest.mark.parametrize(
    ("fmt", "url", "argument"),
    [
        ("ubuntu-oval", feeds.UBUNTU_FEED_URL.format(codename="noble"), "noble"),
        ("debian-tracker", feeds.DEBIAN_FEED_URL, "bookworm"),
        ("arch-json", feeds.ARCH_FEED_URL, ""),
    ],
)
def test_the_parser_gives_the_same_output_in_process(tmp_path, fmt, url, argument):
    """The child's code run in this process (as the child does, minus the limits)."""
    path = _write(tmp_path, FEED_BYTES[url])
    out = io.StringIO()
    assert feed_parser.main([fmt, str(path), *([argument] if argument else [])], out) == 0
    (tmp_path / "out.tsv").write_bytes(out.getvalue().encode())
    family = {"ubuntu-oval": "ubuntu", "debian-tracker": "debian", "arch-json": "arch"}[fmt]
    summary = records.Summary()
    assert list(records.read_records(str(tmp_path / "out.tsv"), family, summary))
    assert summary.definitions > 0


def test_parser_fields_are_printable_ascii_only():
    assert feed_parser.field("1.2-3") == "1.2-3"
    assert feed_parser.field("a\tb") == "?"
    assert feed_parser.field("é") == "?"
    assert feed_parser.field("") == "?"
    assert feed_parser.label("Not Yet Assigned!") == "notyetassigned"
    assert feed_parser.label("low**") == "low**"
    assert feed_parser.label("") == "unknown"


@pytest.mark.asyncio
async def test_the_child_is_stopped_at_its_deadline(tmp_path):
    _write(tmp_path, FEED_BYTES[feeds.DEBIAN_FEED_URL])
    with pytest.raises(sandbox.ParserError, match="did not finish in time"):
        await sandbox.run_parser(tmp_path, "debian-tracker", sync.INPUT_NAME, "bookworm", wall_seconds=0.0001)


def test_the_child_command_and_environment():
    args = sandbox.command("arch-json", sync.INPUT_NAME, "")
    assert args[:4] == [sys.executable, "-I", "-B", str(sandbox.PARSER)]
    assert args[4].startswith("--limits=") and args[5] == "--confine"
    env = sandbox._environment()
    assert set(env) <= {"LC_ALL", "PYTHONUTF8", "SYSTEMROOT"}
    assert not any("DATABASE" in key or "SECRET" in key or "PROXY" in key.upper() for key in env)


@pytest.mark.skipif(os.name == "nt", reason="resource limits are POSIX only")
@pytest.mark.asyncio
async def test_the_childs_output_size_limit_is_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "OUTPUT_LIMIT_BYTES", 256)
    _write(tmp_path, FEED_BYTES[feeds.DEBIAN_FEED_URL])
    # Python ignores SIGXFSZ: the write past the limit fails and the child gives up.
    with pytest.raises(sandbox.ParserError, match="rejected the feed"):
        await sandbox.run_parser(tmp_path, "debian-tracker", sync.INPUT_NAME, "bookworm")


@pytest.mark.skipif(os.name == "nt", reason="resource limits are POSIX only")
def test_the_child_lowers_its_own_limits():
    import resource
    import subprocess

    code = (
        "import resource, sys; sys.path.insert(0, sys.argv[1]); import feed_parser; "
        "feed_parser.limit('1073741824,7,4096,16'); "
        "print(resource.getrlimit(resource.RLIMIT_CPU), resource.getrlimit(resource.RLIMIT_FSIZE), "
        "resource.getrlimit(resource.RLIMIT_NOFILE), resource.getrlimit(resource.RLIMIT_CORE))"
    )
    out = subprocess.run(  # noqa: S603 - the test's own interpreter and code
        [sys.executable, "-I", "-c", code, str(sandbox.PARSER.parent)], capture_output=True, text=True, check=True
    ).stdout
    assert out.split() == "(7, 7) (4096, 4096) (16, 16) (0, 0)".split()
    assert resource.getrlimit(resource.RLIMIT_CORE) is not None


# ── Landlock confinement of the child ────────────────────────────────────────

# Run in a child of its own: confine as a parse does, then try what the
# parser must not do. Prints one word per attempt.
_INSIDE = """
import os, socket, sys
sys.path.insert(0, sys.argv[1])
import feed_parser
level, abi = feed_parser.confine(sys.argv[2])
print("level", level)
def attempt(name, action):
    try:
        action()
        print(name, "allowed")
    except PermissionError:
        print(name, "denied")
    except OSError:
        print(name, "failed")
attempt("input", lambda: open(sys.argv[2], "rb").read())
attempt("outside", lambda: open(sys.argv[3], "rb").read())
attempt("parser", lambda: open(feed_parser.__file__, "rb").read())
attempt("environ", lambda: open("/proc/self/environ", "rb").read())
attempt("write", lambda: open(os.path.join(os.path.dirname(sys.argv[2]), "new"), "w").close())
attempt("import", lambda: __import__("decimal"))
def connect():
    with socket.socket() as sock:
        sock.settimeout(2)
        sock.connect(("127.0.0.1", int(sys.argv[4])))
attempt("connect", connect)
print("stdout", "written")
"""


def _confinement() -> dict:
    sandbox._confinement = None
    return asyncio.run(sandbox.confinement())


def test_the_probe_reports_a_known_level():
    found = _confinement()
    assert found["level"] in feed_parser.LEVELS and found["label"] == feed_parser.LEVELS[found["level"]]
    if os.name == "nt":
        assert found == {"level": "none", "abi": 0, "label": feed_parser.LEVELS["none"]}


def test_landlock_rights_follow_the_abi():
    assert feed_parser._rights(feed_parser._FS_RIGHTS, 1) == (1 << 13) - 1
    assert feed_parser._rights(feed_parser._FS_RIGHTS, 3) == (1 << 15) - 1
    assert feed_parser._rights(feed_parser._FS_RIGHTS, 5) == (1 << 16) - 1
    assert feed_parser._rights(feed_parser._NET_RIGHTS, 3) == 0
    assert feed_parser._rights(feed_parser._NET_RIGHTS, 4) == 3
    assert feed_parser._rights(feed_parser._SCOPES, 5) == 0
    assert feed_parser._rights(feed_parser._SCOPES, 6) == 3


def test_python_dirs_never_include_the_application_directory():
    app = feed_parser._app_dir()
    assert (Path(app) / "netcontrol").is_dir()
    dirs = feed_parser.python_dirs()
    assert dirs
    for path in dirs:
        assert os.path.commonpath([path, app]) != path
    # No rule inside another one.
    assert not any(a != b and os.path.commonpath([a, b]) == a for a in dirs for b in dirs)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Landlock is Linux only")
def test_the_confined_child_reads_its_input_and_nothing_else(tmp_path):
    import socket
    import subprocess

    if _confinement()["level"] not in ("files", "network"):
        pytest.skip("Landlock is not available on this kernel")
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    (work / "feed.download").write_bytes(b"feed")
    (elsewhere / "key").write_bytes(b"not for the parser")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        out = subprocess.run(  # noqa: S603 - the test's own interpreter and code
            [
                sys.executable,
                "-I",
                "-c",
                _INSIDE,
                str(sandbox.PARSER.parent),
                str(work / "feed.download"),
                str(elsewhere / "key"),
                str(port),
            ],
            capture_output=True,
            text=True,
            check=True,
            cwd=work,
            env=sandbox._environment(),
        ).stdout
    result = dict(line.split(" ", 1) for line in out.splitlines())
    assert result["input"] == "allowed" and result["stdout"] == "written"
    assert result["outside"] == result["parser"] == result["environ"] == result["write"] == "denied"
    assert result["import"] == "allowed"  # a lazy import from Python's own directories
    if result["level"] == "network":
        assert result["connect"] == "denied"
    else:
        assert result["level"] == "files" and result["connect"] == "allowed"


# ── The check of the child's output ──────────────────────────────────────────


def _records(tmp_path: Path, text: str, family: str = "ubuntu") -> tuple[list[tuple], records.Summary]:
    path = tmp_path / "out.tsv"
    path.write_bytes(text.encode())
    summary = records.Summary()
    return list(records.read_records(str(path), family, summary)), summary


GOOD = "T\t2\tdpkg_lt\tlibdemo1\t1.0-1\t\nC\t1\t2\nS\t1\t1\nD\tCVE-2099-0001\thigh\t1\t\nE\t1\t1\n"


def test_well_formed_output_is_accepted(tmp_path):
    rows, summary = _records(tmp_path, GOOD)
    assert rows == [
        ("T", 2, "dpkg_lt", "libdemo1", "1.0-1", ""),
        ("C", 1, 2),
        ("S", 1, 1),
        ("D", 1, "CVE-2099-0001", "high", 1, ""),
    ]
    assert (summary.definitions, summary.tests, summary.rejected) == (1, 1, 0)


@pytest.mark.parametrize(
    "text",
    [
        GOOD.replace("E\t1\t1\n", ""),  # cut short
        GOOD + "T\t3\tdpkg_any\tx\t\t\n",  # after the end
        GOOD.replace("dpkg_lt", "shell"),  # unknown kind
        GOOD.replace("C\t1\t2", "C\t1\t9"),  # a test never written
        GOOD.replace("S\t1\t1", "S\t1\t4"),  # a clause never written
        GOOD.replace("D\tCVE-2099-0001\thigh\t1", "D\tCVE-2099-0001\thigh\t7"),  # a set never written
        GOOD.replace("T\t2", "T\t5"),  # numbers out of order
        GOOD.replace("high", "HIGH; DROP"),  # severity outside its pattern
        GOOD.replace("C\t1\t2", "C\tone\t2"),  # not a number
        GOOD.replace("E\t1\t1", "E\t2\t1"),  # end record does not match
        GOOD.replace("libdemo1", "libé"),  # not ASCII
        "T\t2\tdpkg_lt\t" + "a" * 2000 + "\t1\t\n",  # line too long
        GOOD.rstrip("\n"),  # unterminated
        GOOD.replace("S\t1\t1\n", "S\t1\t1\textra\n"),  # wrong field count
        "T\t0\tunknown\t\t\t\nT\t0\tunknown\t\t\t\nE\t0\t0\n",  # a special test twice
    ],
)
def test_malformed_output_rejects_the_whole_feed(tmp_path, text):
    with pytest.raises(records.RecordError):
        _records(tmp_path, text)


def test_bad_fields_are_dropped_or_made_undecided(tmp_path):
    text = (
        "T\t2\tdpkg_lt\tlibdemo1\tnot a version\t\n"
        "T\t3\tsrc_lt\tdemo\t?\t\n"
        "T\t4\tpacman_range\tdemo\t1.0-1\tbad version\n"
        "T\t5\tdpkg_any\tbad name!\t\t\n"
        "T\t6\tuname\t\t6.8.0\t-generic|;rm\n"
        "C\t1\t2\nC\t2\t3\nC\t3\t4\nC\t4\t5\nC\t5\t6\nS\t1\t1\n"
        "D\tTEMP-0000000-ABCDEF\tlow\t1\tdemo\n"
        "D\tCVE-2099-0001\tlow\t1\tdemo\n"
        "E\t2\t5\n"
    )
    rows, summary = _records(tmp_path, text, "debian")
    tests = [r for r in rows if r[0] == "T"]
    assert tests == [
        ("T", 2, "dpkg_unknown", "libdemo1", "", ""),
        ("T", 3, "src_unknown", "demo", "", ""),
        ("T", 4, "pacman_unknown", "demo", "", ""),
        ("T", 5, "unknown", "", "", ""),
        ("T", 6, "unknown", "", "", ""),
    ]
    assert [r for r in rows if r[0] == "D"] == [("D", 1, "CVE-2099-0001", "low", 1, "demo")]
    assert summary.rejected == 6


def test_row_caps_reject_the_feed(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_TEST_ROWS", 1)
    with pytest.raises(records.RecordError, match="more rows"):
        _records(tmp_path, "T\t2\tdpkg_any\ta\t\t\nT\t3\tdpkg_any\tb\t\t\nE\t0\t2\n")


# ── The guarded download ─────────────────────────────────────────────────────


def _transport(handler):
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_download_streams_to_a_new_file(tmp_path):
    body = b"x" * (3 * outbound_http.DOWNLOAD_BUFFER_BYTES // 2)

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=httpx.ByteStream(body))

    path = tmp_path / "f"
    size = await outbound_http.download_to_file(
        "https://feeds.example.com/f", str(path), max_bytes=len(body), total_timeout_s=10, transport=_transport(handler)
    )
    assert size == len(body) and path.read_bytes() == body
    with pytest.raises(FileExistsError):
        await outbound_http.download_to_file(
            "https://feeds.example.com/f",
            str(path),
            max_bytes=len(body),
            total_timeout_s=10,
            transport=_transport(handler),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(301, headers={"location": "https://elsewhere.example.com/"}), outbound_http.DownloadError),
        (httpx.Response(404), outbound_http.DownloadError),
        (
            httpx.Response(200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"zz")),
            outbound_http.DownloadError,
        ),
        (httpx.Response(200, headers={"content-length": "999999"}, content=b"x"), outbound_http.ResponseTooLargeError),
        (httpx.Response(200, stream=httpx.ByteStream(b"x" * 2048)), outbound_http.ResponseTooLargeError),
    ],
)
async def test_download_refuses_redirects_errors_compression_and_size(tmp_path, response, error):
    with pytest.raises(error):
        await outbound_http.download_to_file(
            "https://feeds.example.com/f",
            str(tmp_path / "f"),
            max_bytes=1024,
            total_timeout_s=10,
            transport=_transport(lambda request: response),
        )


@pytest.mark.asyncio
async def test_download_goes_through_the_outbound_guard(tmp_path, monkeypatch):
    from netcontrol.routes import net_guard

    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [(2, 1, 6, "", ("169.254.169.254", 0))])
    with pytest.raises(net_guard.OutboundRequestError):
        await outbound_http.download_to_file(
            "https://feeds.example.com/f", str(tmp_path / "f"), max_bytes=1, total_timeout_s=5
        )
    assert sync.download_error(net_guard.OutboundRequestError("x"), feeds.FEEDS["arch"]) == (
        "the outbound address guard refused the feed host"
    )


# ── Sync, store and assess ───────────────────────────────────────────────────

UBUNTU_PACKAGES = {
    "status": "ok",
    "manager": "dpkg",
    "total": 4,
    "rows": [
        ["libdemo1", "1.2-1", "demo", "1.2-1"],
        ["demo-unfixed", "0.5-1", "demo-unfixed", "0.5-1"],
        ["zlib1g", "1:1.3.dfsg-3.1ubuntu2.1", "zlib", "1:1.3.dfsg-3.1ubuntu2.1"],
        ["broken", "not a version", "broken", "x"],
    ],
}
DEBIAN_PACKAGES = {
    "status": "ok",
    "manager": "dpkg",
    "total": 2,
    "rows": [["libdemo1", "1.1-1", "demo", "1.1-1"], ["demo-tools", "1.1-1", "demo", "1.1-1"]],
}
ARCH_PACKAGES = {"status": "ok", "manager": "pacman", "total": 2, "rows": [["demo", "1.0-5"], ["nofix", "2.1-1"]]}


@pytest.fixture
def served(monkeypatch):
    """The sample feeds, served by a mock transport; ``served["fail"]``
    names URLs that answer 503."""
    state: dict = {"fail": set(), "requests": []}

    def handler(request):
        url = str(request.url)
        state["requests"].append(url)
        if url in state["fail"] or url not in FEED_BYTES:
            return httpx.Response(503, content=b"<html>remote error text</html>")
        return httpx.Response(200, stream=httpx.ByteStream(FEED_BYTES[url]))

    monkeypatch.setattr(sync, "TRANSPORT", _transport(handler))
    monkeypatch.setattr(os_cves, "_wanted_written", type(os_cves._wanted_written)(64))
    assessment._CACHE.clear()
    return state


async def _want_all():
    await os_cves.want("ubuntu", "24.04", "noble")
    await os_cves.want("debian", "12", "bookworm")
    await os_cves.want("arch", "", "")


@pytest.mark.asyncio
async def test_feeds_are_downloaded_only_when_wanted_and_then_matched(served):
    assert (await sync.sync())["feeds"] == {}
    assert served["requests"] == []
    await _want_all()
    await os_cves.want("rhel", "9.4", "")  # no feed: nothing noted
    result = await sync.sync()
    assert result == {"status": "completed", "feeds": {"ubuntu:noble": "ok", "debian:bookworm": "ok", "arch": "ok"}}
    assert len(served["requests"]) == 3
    # Not due again until the refresh interval has passed.
    assert (await sync.sync())["feeds"] == {}

    ubuntu = await os_cves.assess(
        distro="ubuntu", release="24.04", codename="noble", kernel="6.8.0-45-generic", packages=UBUNTU_PACKAGES
    )
    assert ubuntu["status"] == "ok"
    ids = {f["id"]: f for f in ubuntu["findings"]}
    # libdemo1 1.2-1 < 1.2-3; demo-unfixed installed with no fix; the kernel 6.8.0-45 < 6.8.0-50.
    assert set(ids) == {"CVE-2099-0001", "CVE-2099-0002", "CVE-2099-0003", "CVE-2099-0007"}
    assert ids["CVE-2099-0001"] == {"id": "CVE-2099-0001", "severity": "high"}
    # The rpminfo test and the negated criteria are undecided, and one package row is unreadable.
    assert ubuntu["incomplete"] == 3
    assert ubuntu["counts"] == {"high": 1, "medium": 2, "low": 1}
    assert ubuntu["feed_fetched_at"].endswith("Z")

    patched = await os_cves.assess(
        distro="ubuntu", release="24.04", codename="noble", kernel="6.8.0-55-generic", packages=UBUNTU_PACKAGES
    )
    # Above the generic fix; the riscv64-only condition is undecided (no machine class reported).
    assert "CVE-2099-0003" not in {f["id"] for f in patched["findings"]}
    assert patched["incomplete"] == 4
    other_flavour = await os_cves.assess(
        distro="ubuntu", release="24.04", codename="noble", kernel="6.8.0-45-aws", packages=UBUNTU_PACKAGES
    )
    assert "CVE-2099-0003" not in {f["id"] for f in other_flavour["findings"]}
    assert other_flavour["incomplete"] == 3

    debian = await os_cves.assess(
        distro="debian", release="12", codename="bookworm", kernel="", packages=DEBIAN_PACKAGES
    )
    assert debian["status"] == "ok"
    assert {(f["id"], f["severity"], f["fixed"]) for f in debian["findings"]} == {
        ("CVE-2099-1001", "high", "1.2-1"),
        ("CVE-2099-1002", "unknown", None),
    }
    assert all(f["package"] == "demo" and f["installed"] == "1.1-1" for f in debian["findings"])
    assert debian["incomplete"] == 1  # undetermined

    arch = await os_cves.assess(distro="arch", release="", codename="", kernel="6.12.1-arch1-1", packages=ARCH_PACKAGES)
    by_id = {f["id"]: f for f in arch["findings"]}
    # 1.0-5 is in AVG-1 (<1.2-1) and AVG-2 (<1.1-1): the higher severity wins.
    assert by_id["CVE-2099-2001"]["severity"] == "critical"
    assert by_id["CVE-2099-2002"] == {
        "id": "CVE-2099-2002",
        "severity": "high",
        "package": "demo",
        "installed": "1.0-5",
        "fixed": "1.2-1",
    }
    assert by_id["CVE-2099-2004"]["fixed"] is None
    assert "CVE-2099-2003" not in by_id  # status Unknown


@pytest.mark.asyncio
async def test_a_reported_inventory_is_assessed_through_the_report_models(served):
    """The seam with the collectors (netcontrol.routes.host_monitor): an
    inventory the report model accepts, assessed by the check both
    collectors share, gives an answer the report model accepts, and the
    alert conditions read it."""
    from netcontrol.routes import host_monitor

    await _want_all()
    await sync.sync()
    for subject, facts, sample in (
        ("seam-arch", {"distro": "arch", "kernel": "6.12.1-arch1-1"}, ARCH_PACKAGES),
        ("seam-debian", {"distro": "debian", "release": "12", "codename": "bookworm"}, DEBIAN_PACKAGES),
    ):
        reported = host_monitor.PackagesCheck.model_validate(sample)
        stored = reported.model_dump(mode="json", exclude_none=True)

        async def rows(stored=stored):
            return stored

        host_monitor.forget_assessment(subject)
        # As the agent stores it: the posture keeps the count, the rows are loaded for the assessment.
        check = await host_monitor.cve_check(subject, "report-1", facts, reported.public(), rows)
        assert check["status"] == "ok", check
        assert check["total"] == len(check["findings"]) and check["feed_fetched_at"]
        conditions = host_monitor.cve_conditions(check)
        assert conditions["server_cves_high"][1] == float(check["counts"]["high"])
        host_monitor.forget_assessment(subject)


@pytest.mark.asyncio
async def test_assess_states(served, monkeypatch):
    kwargs = {"distro": "ubuntu", "release": "24.04", "codename": "noble", "kernel": "6.8.0-45-generic"}
    assert await os_cves.assess(distro="rocky", release="9", codename="", kernel="", packages=None) == {
        "status": "unsupported"
    }
    assert await os_cves.assess(distro="ubuntu", release="20.04", codename="focal", kernel="", packages=None) == {
        "status": "unsupported"
    }
    assert await os_cves.assess(**kwargs, packages=None) == {"status": "unavailable"}
    assert await os_cves.assess(**kwargs, packages=UBUNTU_PACKAGES) == {"status": "unavailable"}  # not downloaded yet
    await _want_all()
    await sync.sync()
    assert await os_cves.assess(**kwargs, packages={"status": "error"}) == {"status": "unavailable"}
    assert await os_cves.assess(**kwargs, packages={**UBUNTU_PACKAGES, "total": 9}) == {"status": "error"}  # cut
    assert await os_cves.assess(**kwargs, packages={**UBUNTU_PACKAGES, "manager": "pacman"}) == {"status": "error"}
    assert (await os_cves.assess(**kwargs, packages=UBUNTU_PACKAGES))["status"] == "ok"
    # A feed older than the bound is never a clean result.
    feed = feeds.FEEDS["ubuntu:noble"]
    later = datetime.now(UTC) + assessment.MAX_FEED_AGE + timedelta(minutes=1)
    assert await assessment.assess_feed(feed, "6.8.0-45-generic", UBUNTU_PACKAGES, now=later) == {"status": "error"}
    # Debian: a feed that knows none of the installed source packages is an error.
    unknown = {"status": "ok", "manager": "dpkg", "total": 1, "rows": [["x", "1.0", "unrelated", "1.0"]]}
    assert await os_cves.assess(distro="debian", release="12", codename="bookworm", kernel="", packages=unknown) == {
        "status": "error"
    }
    await sync.set_enabled(False)
    assert await os_cves.assess(**kwargs, packages=UBUNTU_PACKAGES) == {"status": "disabled"}
    assert await sync.sync() == {"status": "disabled", "feeds": {}}


@pytest.mark.asyncio
async def test_a_failed_sync_keeps_the_stored_feed(served, monkeypatch):
    await _want_all()
    await sync.sync()
    before = await store.get_feed("arch")
    kwargs = {"distro": "arch", "release": "", "codename": "", "kernel": "", "packages": ARCH_PACKAGES}
    first = await os_cves.assess(**kwargs)

    served["fail"].add(feeds.ARCH_FEED_URL)
    result = await sync.sync(force=True)
    assert result["feeds"]["arch"] == "The answer was HTTP 503, not 200"
    assert result["status"] == "partial"
    row = await store.get_feed("arch")
    assert row["state"] == "error" and "remote error text" not in row["error"]
    assert (row["version"], row["fetched_at"]) == (before["version"], before["fetched_at"])
    assert await os_cves.assess(**kwargs) == first

    # A feed the child rejects, and output the check rejects, keep it too.
    served["fail"].clear()
    monkeypatch.setitem(FEED_BYTES, feeds.ARCH_FEED_URL, b"[1, 2]")
    assert "rejected the feed" in (await sync.sync(force=True))["feeds"]["arch"]
    monkeypatch.setitem(FEED_BYTES, feeds.ARCH_FEED_URL, json.dumps(ARCH_GROUPS).encode())

    # A failure in the middle of storing leaves the previous rows whole.
    async def broken(path, family):
        yield "T", [(2, "pacman_range", "demo", "0.1-1", "")]
        raise RuntimeError("storage failure")

    monkeypatch.setattr(sync, "_batches", broken)
    assert (await sync.sync(force=True))["feeds"]["arch"] == "storing the feed failed (RuntimeError)"
    assert (await store.get_feed("arch"))["version"] == before["version"]
    assert await os_cves.assess(**kwargs) == first
    statuses = {feed["feed"]: feed for feed in (await sync.status())["feeds"]}
    assert statuses["arch"]["state"] == "error" and statuses["arch"]["definitions"] == before["definitions"]


@pytest.mark.asyncio
async def test_a_successful_sync_replaces_the_feed_atomically(served):
    await _want_all()
    await sync.sync()
    version = (await store.get_feed("arch"))["version"]
    groups = [{**ARCH_GROUPS[0], "issues": ["CVE-2099-2009"]}]
    FEED_BYTES[feeds.ARCH_FEED_URL], saved = json.dumps(groups).encode(), FEED_BYTES[feeds.ARCH_FEED_URL]
    try:
        assert (await sync.sync(force=True))["feeds"]["arch"] == "ok"
    finally:
        FEED_BYTES[feeds.ARCH_FEED_URL] = saved
    row = await store.get_feed("arch")
    assert row["version"] == version + 1 and row["definitions"] == 1
    arch = await os_cves.assess(distro="arch", release="", codename="", kernel="", packages=ARCH_PACKAGES)
    assert [f["id"] for f in arch["findings"]] == ["CVE-2099-2009"]


def test_sync_is_due_only_for_wanted_feeds_after_the_interval():
    now = datetime(2026, 12, 1, tzinfo=UTC)
    text = lambda delta: (now - delta).isoformat()  # noqa: E731
    assert not sync.due({}, now)
    assert not sync.due({"wanted_at": text(sync.WANTED_FOR + timedelta(days=1))}, now, force=True)
    wanted = {"wanted_at": text(timedelta(hours=1))}
    assert sync.due(wanted, now)
    assert not sync.due({**wanted, "fetched_at": text(timedelta(hours=1))}, now)
    assert sync.due({**wanted, "fetched_at": text(timedelta(hours=13)), "attempted_at": text(timedelta(hours=13))}, now)
    assert not sync.due({**wanted, "attempted_at": text(timedelta(minutes=10))}, now)
    assert sync.due({**wanted, "attempted_at": text(timedelta(minutes=10))}, now, force=True)


def test_feed_catalogue_maps_os_release():
    assert feeds.feed_for("Ubuntu", "24.04", "").key == "ubuntu:noble"
    assert feeds.feed_for("ubuntu", "", "jammy").key == "ubuntu:jammy"
    assert feeds.feed_for("debian", "13", "").key == "debian:trixie"
    assert feeds.feed_for("arch", "", "").key == "arch"
    assert feeds.feed_for("debian", "11", "bullseye") is None
    assert feeds.feed_for("fedora", "41", "") is None
    assert all(feed.url.startswith("https://") for feed in feeds.FEEDS.values())


@pytest.mark.asyncio
async def test_want_writes_at_most_hourly_and_never_raises(served, monkeypatch):
    calls = []
    real = store.note_wanted

    async def note(feed):
        calls.append(feed)
        await real(feed)

    monkeypatch.setattr(store, "note_wanted", note)
    await os_cves.want("ubuntu", "24.04", "noble")
    await os_cves.want("ubuntu", "24.04", "noble")
    assert calls == ["ubuntu:noble"]

    async def failing(feed):
        raise OSError("database down")

    monkeypatch.setattr(store, "note_wanted", failing)
    await os_cves.want("debian", "12", "bookworm")  # logged, not raised
    assert "debian:bookworm" not in os_cves._wanted_written


# ── Admin routes ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_admin_routes(served, monkeypatch):
    import netcontrol.app as app_module

    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    client = TestClient(app_module.app, base_url="https://testserver")
    headers = {"X-API-Token": "general-test-credential"}
    assert client.get("/api/admin/os-cve-feeds").status_code == 401
    started = []

    async def fake_sync(force=False, now=None):
        started.append(force)
        return {"status": "completed", "feeds": {}}

    monkeypatch.setattr(sync, "sync", fake_sync)
    answer = client.get("/api/admin/os-cve-feeds", headers=headers)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["enabled"] is True and {f["feed"] for f in body["feeds"]} == set(feeds.FEEDS)
    assert body["sandbox"]["level"] in feed_parser.LEVELS and body["sandbox"]["label"]
    assert client.post("/api/admin/os-cve-feeds/sync", headers=headers).json() == {"started": True}
    assert client.put("/api/admin/os-cve-feeds/settings", json={"enabled": "no"}, headers=headers).status_code == 422
    off = client.put("/api/admin/os-cve-feeds/settings", json={"enabled": False}, headers=headers)
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert client.post("/api/admin/os-cve-feeds/sync", headers=headers).status_code == 409
