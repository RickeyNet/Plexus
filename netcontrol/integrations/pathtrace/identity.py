"""Who a flow is from, as the rules of an account decide it.

A rule can name the user a flow is from or a group that holds the user, and
narrow by how that user is connected: Cato's firewall and network rules name
users, users groups and system groups (``All SDP Users``), and match on the
connection's origin (a site, or a remote user's Client), the device's
operating system and the country it connects from. ``Who`` is what is known
of all that for one flow: the user a trace was asked about by name, or the
one whose Client holds the address the flow starts at, and the facts of the
connection the flow comes in by.

``apps.identity_match`` decides the users and groups a rule names with it,
``system_group`` the groups an account has built in, and ``conditions`` what
a rule matches on beside them. A fact that was not collected decides
nothing: the criterion that rests on it is one that may match, never a guess.

``Directory`` finds the users of an account in its collected user list by
id, name or e-mail, so that a user typed by name is matched by id as well,
and a name two users share is not taken for either.

Pure, standard library only: the HTML export runs this module in the browser
(``pathtrace.offline.MODULES``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# How much of the flow a criterion covers: ``model.FULL`` and ``NONE`` (not
# imported, as in ``apps``).
_FULL, _NONE = 2, 0

# Where a connection comes from: Cato's ``ConnectionOriginsEnum``. ``REMOTE``
# is a remote connection of a kind that is not known.
SITE = "SITE"
REMOTE = "REMOTE"
REMOTE_CLIENT = "REMOTE_CLIENT"
REMOTE_KINDS = ("REMOTE_BROWSER", REMOTE_CLIENT, "REMOTE_EXTENSION")
ORIGINS = (*REMOTE_KINDS, SITE)

# Condition kinds (``condition``).
ORIGIN = "origin"
OS = "os"
COUNTRY = "country"


def user_key(name: Any) -> str:
    """A user's name, e-mail or id as it is compared: trimmed, lower case."""
    return str(name or "").strip().lower()


class Members:
    """The users a rule's names stand for (its own names, or those of a
    group's members, of which there can be thousands). A name is a user's
    when it is the same ``user_key``, or the same name after a ``domain\\``
    prefix only one of them carries (``example\\alice`` is ``alice``;
    ``corp\\alice`` is not ``example\\alice``)."""

    def __init__(self, names: Iterable[Any]) -> None:
        self._keys = {key for key in map(user_key, names) if key}
        parts = [key.rpartition("\\") for key in self._keys]
        self._plain = {name for domain, _sep, name in parts if name and not domain}
        self._qualified = {name for domain, _sep, name in parts if name and domain}

    def __contains__(self, user: object) -> bool:
        key = user_key(user)
        domain, _sep, name = key.rpartition("\\")
        return key in self._keys or name in (self._plain if domain else self._qualified)


def same_user(name: Any, user: Any) -> bool:
    """Whether a rule's user ``name`` is ``user`` (``Members``)."""
    return user in Members([name])


@dataclass(frozen=True)
class Who:
    """Who a flow is from. ``name`` is how a text calls the user; ``users``
    holds the keys (``user_key`` of the id, name and e-mail) of the user, of
    every user it may be when several share the name asked about, and nothing
    when no user is known (a host behind a site, whose connection alone is).
    ``listed``: the account's own user list has the user. ``origin`` is one
    of ``ORIGINS`` or ``REMOTE``, ``os`` a ``DeviceOS`` value and ``country``
    a two-letter code with its ``country_name``; ``""`` when not known."""

    name: str = ""
    users: tuple[tuple[str, ...], ...] = ()
    listed: bool = False
    origin: str = ""
    os: str = ""
    country: str = ""
    country_name: str = ""
    # What each criterion of a rule decided for them, by its ``id()``, beside
    # the criterion itself so the id stays its own (``apps.identity_match``):
    # a trace asks about the same ones hop by hop, a sweep flow by flow.
    decided: dict[int, tuple[dict, tuple[int, str]]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @property
    def known(self) -> bool:
        """Whether a user is known, not only the connection."""
        return bool(self.users)

    @property
    def remote(self) -> bool:
        return self.origin.startswith(REMOTE)


def who_of(user: Any) -> Who:
    """``user`` as a ``Who``: one already, or the name or e-mail asked about
    with nothing else known of it."""
    if isinstance(user, Who):
        return user
    name = user_key(user)
    return Who(name=name, users=((name,),)) if name else Who()


def _keys(*values: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(k for k in map(user_key, values) if k))


# ── The account's users ─────────────────────────────────────────────────────


class Directory:
    """The users of an account as collected (``remote_users`` entries: name,
    e-mail, user id, status, address)."""

    def __init__(self, entries: Any) -> None:
        self._found: dict[str, list[dict]] = {}
        # Those listed as ``domain\name``, by the name alone.
        self._qualified: dict[str, list[dict]] = {}
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            for key in _keys(entry.get("user_id"), entry.get("name"), entry.get("email")):
                self._found.setdefault(key, []).append(entry)
                domain, _sep, name = key.rpartition("\\")
                if domain and name:
                    self._qualified.setdefault(name, []).append(entry)

    @property
    def collected(self) -> bool:
        """Whether there is a list: a collection may read no users."""
        return bool(self._found)

    def _named(self, text: Any) -> list[dict]:
        """The entries ``text`` names, one per user: those with that very
        name, else those that have it but for a domain only one of the two
        carries (``Members``). Users are told apart by their e-mail, else
        their id: an account made again has a new id, and an earlier
        collection's entry for it comes after the current one."""
        typed = user_key(text)
        domain, _sep, name = typed.rpartition("\\")
        found = self._found.get(typed) or (self._found if domain else self._qualified).get(name) or []
        if len(found) < 2:
            return found
        users: dict[str, dict] = {}
        for entry in sorted(found, key=lambda e: (e.get("source") == "history", not user_key(e.get("user_id")))):
            apart = user_key(entry.get("email")) or user_key(entry.get("user_id"))
            if apart or not users:
                users.setdefault(apart, entry)
        return list(users.values())

    def shared(self, name: Any) -> bool:
        """Whether several users of the account have the name ``name``."""
        return len(self._named(name)) > 1

    def own_name(self, name: Any, ident: Any = "", email: Any = "") -> str:
        """The name of a user with this id and e-mail, ``""`` when it does
        not say who that is and one of the two does: several users of the
        account have the name, or one with another id and e-mail."""
        text, ident, email = str(name or "").strip(), user_key(ident), user_key(email)

        def another(entry: dict) -> bool:
            theirs, same_id = user_key(entry.get("email")), user_key(entry.get("user_id")) == ident != ""
            return bool(email and theirs) and theirs != email and not same_id

        found = self._named(text) if ident or email else []
        return "" if len(found) > 1 or any(map(another, found)) else text

    def _user(self, *values: Any, ident: Any = "", name: Any = "", email: Any = "") -> tuple[str, ...]:
        """The keys of one user, without a name that is someone else's too."""
        name = self.own_name(name, ident, email)
        return tuple(dict.fromkeys([*_keys(*values), *_keys(ident, name, email)]))

    def asked(self, typed: Any) -> Who:
        """The user asked about by name, e-mail or id: every way the account
        knows that user by, one set of keys per user when several have the
        name; the text alone when the list has no such user."""
        name = user_key(typed)
        found = self._named(name)
        if not found:
            return who_of(name)
        if len(found) > 1:
            each = [self._user(ident=e.get("user_id"), name=e.get("name"), email=e.get("email")) for e in found]
            return Who(name=name, users=tuple(each), listed=True)
        entry = found[0]
        keys = self._user(name, ident=entry.get("user_id"), name=entry.get("name"), email=entry.get("email"))
        return Who(name=name, users=(keys,), listed=True)

    def connected(self, identity: Any) -> Who:
        """The user a connection is (``identity``: id, name, e-mail, origin,
        os, country, as the collection recorded them on the user's node),
        blanks filled from the user list."""
        item = identity if isinstance(identity, dict) else {}
        listed: dict = next(iter(self._named(item.get("id"))), {}) if user_key(item.get("id")) else {}
        name = str(item.get("name") or listed.get("name") or "").strip()
        email = str(item.get("email") or listed.get("email") or "").strip()
        ident = str(item.get("id") or "").strip()
        keys = self._user(ident=ident, name=name, email=email)
        shown = name or email or ident
        if name and email and self.shared(name):
            shown = f"{name} ({email})"
        place = item.get("country")
        country: dict = place if isinstance(place, dict) else {}
        return Who(
            name=shown,
            users=(keys,) if keys else (),
            listed=bool(keys),
            origin=str(item.get("origin") or "").strip().upper(),
            os=str(item.get("os") or "").strip().upper(),
            country=str(country.get("id") or "").strip().upper(),
            country_name=str(country.get("name") or "").strip(),
        )


# ── Built-in groups ─────────────────────────────────────────────────────────


def _group(name: Any) -> str:
    return "".join(c for c in str(name or "").casefold() if c.isalnum())


# Cato's system groups, by name: their ids are not documented. Every user of
# the account; its users while they work remotely ("NOT enforced when the
# users are located at the office"); the users with remote access, who have
# it when they are connected remotely; and every site.
_ALL_USERS = "allusers"
_ALL_REMOTE_USERS = "allremoteusers"
_ALL_SDP_USERS = ("allsdpusers", "allvpnusers")
_ALL_SITES = "allsites"


def is_all_sites(name: Any) -> bool:
    """Whether a system group is the one that holds every site."""
    return _group(name) == _ALL_SITES


def is_user_group(name: Any) -> bool:
    """Whether a system group holds users."""
    return _group(name) in (_ALL_USERS, _ALL_REMOTE_USERS, *_ALL_SDP_USERS)


def system_group(name: Any, who: Who) -> tuple[int, str]:
    """Whether the system group ``name`` holds a flow from ``who``:
    ``(cover, reason)``, ``reason`` why it may when that is not known."""
    group = _group(name)
    if group == _ALL_SITES:
        if who.origin == SITE:
            return _FULL, ""
        return (_NONE, "") if who.remote else (_FULL, "and whether the flow comes from a site is not known")
    if group == _ALL_REMOTE_USERS and who.origin == SITE:
        return _NONE, ""
    if not is_user_group(name):
        return _FULL, "whose members are not collected"
    if not who.known:
        return _FULL, "and which user the flow is from is not known"
    if not who.listed:
        return _FULL, f"and {who.name} is not in the account's collected user list"
    if group == _ALL_USERS or who.remote:
        return _FULL, ""
    if who.origin == SITE:
        return _FULL, "and whether that counts a user at a site is not known"
    return _FULL, "and how the user is connected is not known"


# ── Conditions ──────────────────────────────────────────────────────────────


def condition(kind: str, values: Iterable[Any], texts: Iterable[str]) -> dict[str, Any]:
    """One thing a rule matches on beside its source, destination and
    service, any of ``values`` of which matches: the connection's ``origin``
    (``ORIGINS``), the device's ``os``, or the ``country`` it connects from
    (``[code or id, name]`` pairs). ``texts`` are the rule's ``unresolved``
    entries it stands for, which count while it is not decided."""
    return {"kind": kind, "values": list(values), "texts": list(texts)}


def _origin_holds(values: list[Any], who: Who) -> bool | None:
    wanted = {str(v).upper() for v in values}
    if who.origin in wanted:
        return True
    if not who.origin:
        return None
    if who.origin == REMOTE:
        kinds = wanted.intersection(REMOTE_KINDS)
        if len(kinds) == len(REMOTE_KINDS):
            return True
        return None if kinds else False
    # An origin Plexus does not know may be this one by another name.
    return False if wanted.issubset(ORIGINS) else None


def _country_holds(values: list[Any], who: Who) -> bool | None:
    if not who.country and not who.country_name:
        return None
    pairs = [(str(v[0] or "").upper(), user_key(v[1])) for v in values if isinstance(v, (list, tuple)) and len(v) == 2]
    country_name = user_key(who.country_name)
    if any((code and code == who.country) or (name and name == country_name) for code, name in pairs):
        return True
    # Two names of one country can differ; two ISO codes cannot.
    coded = len(pairs) == len(values) and all(len(code) == 2 and code.isalpha() for code, _name in pairs)
    return False if coded and len(who.country) == 2 else None


def _holds(item: dict, who: Who) -> bool | None:
    """Whether a condition holds for ``who``; ``None`` when not known."""
    raw = item.get("values")
    values = raw if isinstance(raw, list) else []
    kind = item.get("kind")
    if kind == ORIGIN:
        return _origin_holds(values, who)
    if kind == OS:
        return who.os in {str(v).upper() for v in values} if who.os else None
    if kind == COUNTRY:
        return _country_holds(values, who)
    return None


def conditions(items: Any, who: Who) -> tuple[bool, list[str]]:
    """Whether the ``conditions`` of a rule let it match a flow from
    ``who``, all of which must hold: ``(may match, settled)``, ``settled``
    the ``unresolved`` entries of those that hold for certain. The entries
    of one that is not decided keep counting, so the rule may match."""
    settled: list[str] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        holds = _holds(item, who)
        if holds is False:
            return False, []
        if holds:
            settled += [str(t) for t in item.get("texts") or []]
    return True, settled


__all__ = [
    "COUNTRY",
    "ORIGIN",
    "ORIGINS",
    "OS",
    "REMOTE",
    "REMOTE_CLIENT",
    "REMOTE_KINDS",
    "SITE",
    "Directory",
    "Members",
    "Who",
    "condition",
    "conditions",
    "is_all_sites",
    "is_user_group",
    "same_user",
    "system_group",
    "user_key",
    "who_of",
]
