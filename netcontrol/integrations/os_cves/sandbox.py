"""Run the feed parser in a separate, short-lived, limited process.

What this enforces (docs/os-cve-feeds.md, "The parser sandbox"):

- The parser is ``feed_parser.py`` run as ``sys.executable -I -B``:
  isolated mode ignores every ``PYTHON*`` variable, the user site
  directory and the script's own directory on ``sys.path``; nothing of
  the web process (its modules, settings, database pool) is in it.
- Its environment is built from nothing: ``LC_ALL`` and ``PYTHONUTF8``
  (and on Windows ``SYSTEMROOT``, without which Python does not start), so
  it has no secret key, database URL, credential or proxy variable.
- Its working directory is the feed's private directory (mode 0700); it is
  given a relative file name to read and writes records to its standard
  output, which is a file in that directory. Its standard input is empty
  and its standard error is discarded.
- On POSIX, the parser lowers its own resource limits before it opens the
  feed (``feed_parser.limit``): address space, CPU seconds, the size of a
  file it writes (its output), open files, and no core dump. The values
  are passed here and are hard limits it cannot raise again. On Windows
  (no ``resource`` module) it runs without them.
- On Linux the parser then confines itself with Landlock
  (``feed_parser.confine``), still before any feed byte is read: with
  ``no_new_privs`` set, every file system right of the kernel's ABI is
  handled and only reading the input file and read-only access to
  Python's own directories (never one holding the application directory)
  are allowed; on ABI 4 and later TCP bind and connect are denied; on 6
  and later abstract unix sockets and signals are scoped; on 9 and later
  unix sockets by path are denied; on 10 and later UDP. Where Landlock is
  missing or refused the parser runs with the limits alone.
- A wall-clock timeout kills it; the parent then reads only the output
  file, through ``records.read_records``.

``confinement`` reports the level a parse really gets (``network``,
``files``, ``limits``, ``none``), learned once per process from a
``--probe`` run of the parser that confines itself as a parse does and
checks from inside that it holds.

What it never does: the child runs as the same operating-system user as
Plexus, in the same namespaces, with no seccomp filter of its own. Without
Landlock it can read what that user can read and open network connections;
below ABI 4 it can open network connections; below ABI 9 / 10 it can use
unix sockets by path and UDP. The rest of the protection is that it runs
only code from this package (the parser, the standard library and
``defusedxml``), on data it parses without evaluating, under resource
limits and a deadline (docs/os-cve-feeds.md, "The parser sandbox").
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess  # nosec B404 - one fixed command vector, no shell
import sys
from pathlib import Path

from netcontrol.integrations.os_cves.feed_parser import LEVELS

PARSER = Path(__file__).with_name("feed_parser.py")
OUTPUT_NAME = "records.tsv"
WALL_SECONDS = 600
CPU_SECONDS = 480
ADDRESS_SPACE_BYTES = 2 * 1024 * 1024 * 1024
OPEN_FILES = 32
OUTPUT_LIMIT_BYTES = 256 * 1024 * 1024
PROBE_SECONDS = 30
_PROBE_ANSWER = re.compile(r"(network|files|limits|none) ([0-9]{1,3})")
_confinement: tuple[str, int] | None = None


class ParserError(RuntimeError):
    """The parser did not finish with a complete output. ``str`` is a
    short message of this module's own."""


def _environment() -> dict[str, str]:
    env = {"LC_ALL": "C.UTF-8", "PYTHONUTF8": "1"}
    if os.name == "nt":  # pragma: no cover - Windows development machines
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return env


def _limits() -> str:
    return f"--limits={ADDRESS_SPACE_BYTES},{CPU_SECONDS},{OUTPUT_LIMIT_BYTES},{OPEN_FILES}"


def command(fmt: str, input_name: str, argument: str) -> list[str]:
    limits = [_limits()]
    return [
        sys.executable,
        "-I",
        "-B",
        str(PARSER),
        *limits,
        "--confine",
        fmt,
        input_name,
        *([argument] if argument else []),
    ]


def _probe() -> tuple[str, int]:
    args = [sys.executable, "-I", "-B", str(PARSER), _limits(), "--probe"]
    try:
        completed = subprocess.run(  # nosec B603 - fixed interpreter and parser path, no input
            args,
            cwd=PARSER.parent,
            env=_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_SECONDS,
            check=False,
            close_fds=True,
        )
    except OSError, subprocess.TimeoutExpired:
        return "limits" if os.name != "nt" else "none", 0
    match = _PROBE_ANSWER.fullmatch(completed.stdout.decode("ascii", "replace").strip())
    if completed.returncode != 0 or not match:
        return "limits" if os.name != "nt" else "none", 0
    return match.group(1), int(match.group(2))


async def confinement() -> dict[str, object]:
    """The confinement a parse gets on this host: ``level`` (``network``,
    ``files``, ``limits`` or ``none``), the Landlock ``abi`` version (0
    without Landlock) and a ``label``. Learned once per process from a
    ``--probe`` run of the parser, which confines itself as a parse does
    and checks from inside that it holds."""
    global _confinement
    if _confinement is None:
        _confinement = await asyncio.to_thread(_probe)
    level, abi = _confinement
    return {"level": level, "abi": abi, "label": LEVELS[level]}


def _run(workdir: Path, output: Path, args: list[str], timeout: float) -> int:
    with open(output, "xb") as stdout:
        try:
            completed = subprocess.run(  # nosec B603 - fixed interpreter and parser path, validated arguments
                args,
                cwd=workdir,
                env=_environment(),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
                close_fds=True,
            )
        except subprocess.TimeoutExpired:
            raise ParserError("the feed parser did not finish in time and was stopped") from None
    return completed.returncode


async def run_parser(
    workdir: Path,
    fmt: str,
    input_name: str,
    argument: str = "",
    *,
    output_name: str = OUTPUT_NAME,
    wall_seconds: float = WALL_SECONDS,
) -> Path:
    """Parse ``workdir / input_name`` in the child and return the path of
    its output, ``workdir / output_name`` (a new file). Raises
    ``ParserError`` when the child fails, is stopped or writes more than
    its limit. Runs in a worker thread; the event loop only waits."""
    output = workdir / output_name
    returncode = await asyncio.to_thread(_run, workdir, output, command(fmt, input_name, argument), wall_seconds)
    if returncode == 2:
        raise ParserError("the feed parser rejected the feed (malformed or over a limit)")
    if returncode < 0:
        raise ParserError(f"the feed parser was stopped by a resource limit (signal {-returncode})")
    if returncode != 0:
        raise ParserError(f"the feed parser failed (exit status {returncode})")
    if output.stat().st_size > OUTPUT_LIMIT_BYTES:
        raise ParserError("the feed parser output exceeds its limit")
    return output
