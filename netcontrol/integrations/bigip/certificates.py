"""The certificates of a BIG-IP and which of them a virtual server presents.

Pure mapping, no storage. ``certificate_records`` joins what
``collector.collect_extras`` kept (``raw["certificates"]``: the
client and server SSL profiles and the certificate files) with the virtual
servers of the pass, by full path:

    virtual server -> its attached profiles -> an SSL profile (through the
    profile it inherits from, ``defaultsFrom``, when it names no
    certificate itself) -> the certificates and chains it names

A certificate a virtual server reaches that way is ``tracked``: the
availability tracker follows it and alerts before it ends
(``availability.certificate_entity_states``). Every other certificate on
the device is listed, not tracked. A disabled virtual server still counts:
its certificate is one somebody will present again.

The join needs every part. When the profiles, the certificate files or the
virtual servers with their profiles were not read, there are no records at
all (``None``): a certificate that was not seen is not one that is gone, and
one that cannot be joined must not lose its alert.

The expiry is ``expirationDate`` (Unix seconds; a value too large for
seconds is read as milliseconds), else the text ``expirationString``. A
certificate without a readable date has the tier ``unknown``. A bundle
reports one date, which is the one tracked; it is marked as a bundle. The
field names are the vendor's as its reference pages give them, not recorded
from a device (the design's ``[lab]`` mark).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.availability import CERTIFICATE_TIER_RANK, certificate_tier
from netcontrol.integrations.bigip.collector import CERTIFICATE_READS, is_true

__all__ = ["certificate_records", "read_complete", "unmatched_profiles"]

_PROFILE_KEYS = ("client_ssl_profiles", "server_ssl_profiles")
_CERTIFICATES_KEY = "ssl_certificates"
_NO_NAME = frozenset({"", "none"})
# Larger than any date in seconds this century: such a value is milliseconds.
_MILLISECONDS_FROM = 1e11
_DATE_FORMATS = ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y")
_MAX_INHERITANCE = 16


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _path(row: Any) -> str:
    if not isinstance(row, dict):
        return ""
    path = _text(row.get("fullPath"))
    if not path and row.get("partition") and row.get("name"):
        path = f"/{row['partition']}/{row['name']}"
    return path


def read_complete(raw: dict[str, Any]) -> bool:
    """Whether the collection read everything the join needs."""
    found = raw.get("certificates")
    if not isinstance(found, dict):
        return False
    for read in CERTIFICATE_READS:
        rows = found.get(read.key)
        if not isinstance(rows, list) or not all(_path(row) for row in rows):
            return False
    virtuals = raw.get("virtual_servers")
    return isinstance(virtuals, list) and all(
        _path(v) and isinstance(v.get("profiles"), list) and all(_path(p) for p in v["profiles"]) for v in virtuals
    )


def _iso_epoch(text: str) -> float | None:
    try:
        moment = datetime.fromisoformat(text)
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()
    except ValueError, OverflowError, OSError:
        return None


def _epoch(row: dict[str, Any]) -> float | None:
    value = row.get("expirationDate")
    if value is not None and not isinstance(value, bool) and value != "":
        try:
            number = float(value)
        except TypeError, ValueError, OverflowError:
            number = 0.0
        if number >= _MILLISECONDS_FROM:
            number /= 1000.0
        if 0 < number < 253402300800:  # Before year 10000, safe for datetime.
            return number
    text = " ".join(_text(row.get("expirationString")).split())
    for pattern in _DATE_FORMATS:
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=UTC).timestamp()
        except ValueError, OverflowError, OSError:
            continue
    return _iso_epoch(text)


def _common_name(subject: str) -> str:
    for part in subject.replace("/", ",").split(","):
        key, _, value = part.strip().partition("=")
        if key.strip().upper() == "CN" and value.strip():
            return value.strip()
    return ""


def _own_names(profile: dict[str, Any]) -> set[str]:
    # The deprecated single cert can still name the factory default when
    # the profile actually presents one or more certKeyChain entries.
    names: set[str] = set()
    for entry in profile.get("certKeyChain") or [profile]:
        if isinstance(entry, dict):
            names.update((_text(entry.get("cert")), _text(entry.get("chain"))))
    return {name for name in names if name.lower() not in _NO_NAME}


def _profile_names(path: str, profiles: dict[str, dict[str, Any]]) -> set[str] | None:
    """The certificates profile ``path`` presents: its own, else those of
    the profile it inherits from."""
    seen: set[str] = set()
    while path.lower() not in _NO_NAME:
        if path in seen or len(seen) >= _MAX_INHERITANCE:
            return None
        profile = profiles.get(path)
        if profile is None:
            # An attached profile can be TCP or HTTP. A missing parent
            # of a known SSL profile, however, leaves inheritance unknown.
            return None if seen else set()
        seen.add(path)
        names = _own_names(profile)
        if names or _text(profile.get("cert")).lower() == "none":
            return names
        path = _text(profile.get("defaultsFrom"))
    return set()


def _users(
    raw: dict[str, Any], profiles: dict[str, dict[str, Any]]
) -> tuple[dict[str, set[str]], dict[str, set[str]]] | None:
    """Index each file by its virtual servers and direct SSL attachments."""
    users: dict[str, set[str]] = {}
    attachments: dict[str, set[str]] = {}
    for virtual in raw.get("virtual_servers") or []:
        path = _path(virtual)
        for attached in virtual.get("profiles") or []:
            profile = _path(attached)
            names = _profile_names(profile, profiles)
            if names is None:
                return None
            for name in names:
                users.setdefault(name, set()).add(path)
                attachments.setdefault(name, set()).add(profile)
    return users, attachments


def unmatched_profiles(raw: dict[str, Any]) -> list[str]:
    """An attachment outside the SSL lists can be TCP or HTTP, unless a
    prior collection positively identified that full path as SSL."""
    attached = {_path(p) for v in raw["virtual_servers"] for p in v["profiles"]}
    known = {_path(p) for key in _PROFILE_KEYS for p in raw["certificates"][key]}
    return sorted(attached - known)


def certificate_records(raw: dict[str, Any], device: str) -> list[dict[str, Any]] | None:
    """The certificates of the collection as records: ``id``
    (``cert:<full path>``: it stays when the file is replaced in place),
    ``kind`` (``certificate``), ``name`` (the full path), ``common_name``,
    ``issuer``, ``valid_to`` (UTC ISO), ``days_left`` (whole days, negative
    once expired), ``tier`` (``availability.certificate_tier`` at the time
    of the read), ``bundle``, ``used_by`` (the virtual servers that present
    it), ``ssl_profiles`` (their attached profiles), ``tracked`` (at least one does), ``device`` (the node that holds
    it) and ``model``. ``None`` when not everything was read. Ordered:
    tracked first, soonest expiry first."""
    if not read_complete(raw):
        return None
    found = raw["certificates"]
    now = _iso_epoch(_text(found.get("read_at")))
    profiles = {_path(profile): profile for key in _PROFILE_KEYS for profile in found[key]}
    usage = _users(raw, profiles)
    if usage is None:
        return None
    users, attachments = usage
    if users.keys() - {_path(row) for row in found[_CERTIFICATES_KEY]}:
        return None  # The profiles and certificate files disagree; do not retire tracked files.
    records: list[dict[str, Any]] = []
    for row in found[_CERTIFICATES_KEY]:
        path = _path(row)
        valid_to = _epoch(row)
        bundle = is_true(row.get("isBundle"))
        used_by = sorted(users.get(path, set()))
        records.append(
            {
                "id": f"cert:{path}",
                "kind": "certificate",
                "name": path,
                "common_name": _common_name(_text(row.get("subject"))),
                "issuer": _common_name(_text(row.get("issuer"))) or _text(row.get("issuer")),
                "valid_to": datetime.fromtimestamp(valid_to, UTC).isoformat(timespec="seconds") if valid_to else "",
                # Toward zero, as the other tracked certificates count.
                "days_left": int((valid_to - now) / 86400) if valid_to is not None and now is not None else None,
                "tier": certificate_tier(valid_to, now),
                "bundle": bundle,
                "used_by": used_by,
                "ssl_profiles": sorted(attachments.get(path, set())),
                "tracked": bool(used_by),
                "device": device,
                "model": "Certificate bundle" if bundle else "Certificate",
            }
        )
    records.sort(key=lambda r: (not r["tracked"], -CERTIFICATE_TIER_RANK.get(r["tier"], 0), r["valid_to"] or "~"))
    return records
