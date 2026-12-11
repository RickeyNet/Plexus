"""Compile regular expressions typed by users.

Config backup search, compliance ``regex_match`` rules and path-trace sweep
filters all take a pattern from a user and run it against device configs or
names. Python's ``re`` backtracks, so a crafted pattern such as
``(a+)+b`` or ``a*a*a*a*b`` can take exponential or polynomial time and stall
the event loop (ReDoS). These patterns go through RE2 instead, which matches
in time linear in the input for every pattern.

RE2 does not support lookarounds (``(?=``, ``(?!``, ``(?<=``, ``(?<!``) or
backreferences (``\\1``); such patterns are rejected as invalid.
"""

from __future__ import annotations

from typing import Protocol

import re2


class UserMatch(Protocol):
    """The part of a match callers use."""

    def start(self) -> int: ...

    def end(self) -> int: ...


class UserRegex(Protocol):
    """The part of a compiled pattern callers use (``re.Pattern`` fits too)."""

    def search(self, text: str) -> UserMatch | None: ...


def compile_user_regex(pattern: str, *, ignore_case: bool = True, multiline: bool = False) -> UserRegex:
    """Compile a user-supplied ``pattern`` with RE2.

    ``multiline`` makes ``^`` and ``$`` match at line boundaries, like
    ``re.MULTILINE``. Raises ``ValueError`` carrying RE2's reason when the
    pattern is invalid or uses syntax RE2 does not support.
    """
    options = re2.Options()
    options.case_sensitive = not ignore_case
    # RE2 otherwise writes every rejected pattern to stderr.
    options.log_errors = False
    try:
        return re2.compile(f"(?m){pattern}" if multiline else pattern, options)
    except re2.error as exc:
        reason = exc.args[0] if exc.args else ""
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", errors="replace")
        raise ValueError(str(reason) or "invalid regular expression") from exc


def compile_whole_value_regex(pattern: str) -> UserRegex:
    """``pattern`` compiled with RE2 to match the whole value, case
    sensitively (``re.fullmatch`` semantics: RE2's ``$`` matches only at the
    very end). Used by job input fields and data validation rules. Raises
    ``ValueError`` for an invalid or unsupported pattern."""
    return compile_user_regex(f"^(?:{pattern})$", ignore_case=False)
