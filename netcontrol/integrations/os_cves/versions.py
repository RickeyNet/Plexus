"""Package version ordering of dpkg and pacman, without their tools.

The server cannot run ``dpkg --compare-versions`` or ``vercmp`` (it is not
the host, and may not be Debian or Arch), so both orderings are written
out here from their definitions:

- ``dpkg_compare``: Debian Policy 5.6.12 as dpkg implements it
  (``verrevcmp`` in ``lib/dpkg/version.c``): an optional numeric epoch,
  the upstream version and the Debian revision, each compared as
  alternating non-digit and digit runs; ``~`` sorts before everything,
  even the end of the string, letters before other characters.
- ``pacman_compare``: libalpm's ``alpm_pkg_vercmp`` (``lib/libalpm/version.c``):
  epoch, version and pkgrel, each compared with ``rpmvercmp`` segments.

Both answer -1, 0 or 1. They take only versions that match
``DPKG_VERSION`` / ``PACMAN_VERSION`` (ASCII, bounded length); anything
else raises ``ValueError``, and a caller treats that version as one it
cannot judge, never as fixed.
"""

from __future__ import annotations

import re

# An optional numeric epoch, then a version that starts with a digit
# (Debian Policy 5.6.12). Bounded, ASCII only.
DPKG_VERSION = re.compile(r"(?:[0-9]{1,10}:)?[0-9][A-Za-z0-9.+~:-]{0,127}")
# pacman: [epoch:]pkgver[-pkgrel]; pkgver may hold letters, digits, '.', '_', '+', '~'.
PACMAN_VERSION = re.compile(r"(?:[0-9]{1,10}:)?[A-Za-z0-9._+~][A-Za-z0-9._+~:-]{0,127}")


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _dpkg_order(char: str) -> int:
    if not char:
        return 0
    if char.isdigit():
        return 0
    if char.isalpha():
        return ord(char)
    if char == "~":
        return -1
    return ord(char) + 256


def _verrevcmp(a: str, b: str) -> int:
    i = j = 0
    while i < len(a) or j < len(b):
        first_diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _dpkg_order(a[i] if i < len(a) else "")
            bc = _dpkg_order(b[j] if j < len(b) else "")
            if ac != bc:
                return _sign(ac - bc)
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and j < len(b) and a[i].isdigit() and b[j].isdigit():
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if first_diff:
            return _sign(first_diff)
    return 0


def _dpkg_parts(version: str) -> tuple[int, str, str]:
    if not DPKG_VERSION.fullmatch(version):
        raise ValueError("not a Debian package version")
    epoch, colon, rest = version.partition(":")
    if not colon:
        epoch, rest = "0", version
    upstream, dash, revision = rest.rpartition("-")
    if not dash:
        upstream, revision = rest, ""
    return int(epoch), upstream, revision


def dpkg_compare(a: str, b: str) -> int:
    """``dpkg --compare-versions``: -1 when ``a`` is older than ``b``, 0
    when equal, 1 when newer. Raises ``ValueError`` for a malformed version."""
    epoch_a, upstream_a, revision_a = _dpkg_parts(a)
    epoch_b, upstream_b, revision_b = _dpkg_parts(b)
    if epoch_a != epoch_b:
        return _sign(epoch_a - epoch_b)
    return _verrevcmp(upstream_a, upstream_b) or _verrevcmp(revision_a, revision_b)


def _ascii_digit(char: str) -> bool:
    return "0" <= char <= "9"


def _ascii_alpha(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _rpmvercmp(a: str, b: str) -> int:
    """libalpm's ``rpmvercmp`` on the ASCII strings ``a`` and ``b``."""
    if a == b:
        return 0
    one = ptr1 = 0
    two = ptr2 = 0
    while one < len(a) and two < len(b):
        while one < len(a) and not (_ascii_digit(a[one]) or _ascii_alpha(a[one])):
            one += 1
        while two < len(b) and not (_ascii_digit(b[two]) or _ascii_alpha(b[two])):
            two += 1
        if not (one < len(a) and two < len(b)):
            break
        if (one - ptr1) != (two - ptr2):
            return -1 if (one - ptr1) < (two - ptr2) else 1
        ptr1, ptr2 = one, two
        if _ascii_digit(a[ptr1]):
            while ptr1 < len(a) and _ascii_digit(a[ptr1]):
                ptr1 += 1
            while ptr2 < len(b) and _ascii_digit(b[ptr2]):
                ptr2 += 1
            numeric = True
        else:
            while ptr1 < len(a) and _ascii_alpha(a[ptr1]):
                ptr1 += 1
            while ptr2 < len(b) and _ascii_alpha(b[ptr2]):
                ptr2 += 1
            numeric = False
        if two == ptr2:
            # The segments are of different types: a number is newer.
            return 1 if numeric else -1
        seg1, seg2 = a[one:ptr1], b[two:ptr2]
        if numeric:
            seg1, seg2 = seg1.lstrip("0"), seg2.lstrip("0")
            if len(seg1) != len(seg2):
                return 1 if len(seg1) > len(seg2) else -1
        if seg1 != seg2:
            return -1 if seg1 < seg2 else 1
        one, two = ptr1, ptr2
    rest1, rest2 = a[one:], b[two:]
    if not rest1 and not rest2:
        return 0
    # A remaining alpha segment never beats an empty string.
    if (not rest1 and not _ascii_alpha(rest2[0])) or (rest1 and _ascii_alpha(rest1[0])):
        return -1
    return 1


def _pacman_parts(version: str) -> tuple[str, str, str | None]:
    if not PACMAN_VERSION.fullmatch(version):
        raise ValueError("not a pacman package version")
    digits = 0
    while digits < len(version) and _ascii_digit(version[digits]):
        digits += 1
    dash = version.rfind("-", digits)
    release = version[dash + 1 :] if dash >= 0 else None
    head = version[:dash] if dash >= 0 else version
    if digits < len(head) and head[digits] == ":":
        return head[:digits] or "0", head[digits + 1 :], release
    return "0", head, release


def pacman_compare(a: str, b: str) -> int:
    """``vercmp a b``: -1, 0 or 1. Raises ``ValueError`` for a malformed version."""
    epoch_a, version_a, release_a = _pacman_parts(a)
    epoch_b, version_b, release_b = _pacman_parts(b)
    if a == b:
        return 0
    result = _rpmvercmp(epoch_a, epoch_b)
    if result == 0:
        result = _rpmvercmp(version_a, version_b)
        if result == 0 and release_a is not None and release_b is not None:
            result = _rpmvercmp(release_a, release_b)
    return result


# Windows: an exact build is the family (``10.0.20348``, one per release)
# and the update revision, which every cumulative update raises.
WINDOWS_FAMILY = re.compile(r"10\.0\.[0-9]{1,6}")
WINDOWS_BUILD = re.compile(r"(10\.0\.[0-9]{1,6})\.([0-9]{1,6})")
# A Microsoft update article number, without its ``KB``.
WINDOWS_UPDATE = re.compile(r"[0-9]{4,9}")


def windows_build(build: str) -> tuple[str, int]:
    """The family and the update revision of an exact Windows build
    (``10.0.20348.2227``). Raises ``ValueError`` for anything else, such as
    a build without its revision."""
    match = WINDOWS_BUILD.fullmatch(build)
    if match is None:
        raise ValueError("not an exact Windows build")
    return match[1], int(match[2])
