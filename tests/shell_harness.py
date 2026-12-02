"""Running the deploy scripts (bash) from the tests, on Linux and Windows."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def bash_path() -> str | None:
    """The bash to run deploy/*.sh with, or None."""
    if sys.platform != "win32":
        return shutil.which("bash")
    # Not C:\Windows\System32\bash.exe (WSL): the bash that comes with git,
    # <git folder>\bin\bash.exe. git.exe is in cmd\ or mingw64\bin\ below it.
    git = shutil.which("git")
    if not git:
        return None
    for folder in Path(git).resolve().parents:
        candidate = folder / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def write_script(path: Path, text: str) -> None:
    """Write a file as bash reads it (LF line ends), executable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    path.chmod(0o755)
