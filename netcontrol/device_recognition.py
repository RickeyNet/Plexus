"""Recognising a device's make and kind from what it reports over SNMP.

Discovery, the SNMP test and adding a device read ``sysDescr`` and
``sysObjectID``. :func:`recognise` holds them against the ``match`` of every
device definition (``netcontrol.device_definitions``) and says which one
fits, how sure that is and why:

- ``certain``: one definition fits best and the device's ``sysObjectID``
  (assigned by its maker) or an object only that kind answers says so;
- ``uncertain``: one fits best, but only by words in ``sysDescr``, a text an
  administrator of the device can change;
- ``conflict``: two definitions fit equally well, or a definition and the
  built-in rules name different device types;
- ``unknown``: nothing fits.

Only a certain match sets the device type, and only of a device that is new
to the inventory and that the built-in rules could not name. Everything
else is kept on the host as a suggestion (``hosts.type_recognition``,
:func:`for_host`) that a person accepts or dismisses (:func:`answered`): a
host already in the inventory, and a type a person chose, is never changed
by a match.

Design: docs/superpowers/specs/2026-12-29-device-definitions-design.md
("Recognition", "Conflicts between two definitions").
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from netcontrol.device_categories import DEVICE_CATEGORIES
from netcontrol.telemetry import configure_logging, redact_value

if TYPE_CHECKING:
    from netcontrol.device_definitions import Definition

LOGGER = configure_logging("plexus.device_recognition")

SYS_OBJECT_ID_OID = "1.3.6.1.2.1.1.2.0"

CERTAIN, UNCERTAIN, CONFLICT, UNKNOWN = "certain", "uncertain", "conflict", "unknown"
OUTCOMES = (CERTAIN, UNCERTAIN, CONFLICT, UNKNOWN)
# Where the device type of a recognition comes from: a device definition, or
# the built-in rules on the description (``snmp._infer_vendor_os_from_text``).
BY_DEFINITION, BY_DESCRIPTION = "definition", "description"
# What became of a recognition on a host.
APPLIED = "applied"  # the host was added with this type
MATCHES = "matches"  # the host already had this type
SUGGESTED = "suggested"  # waits for a person
ACCEPTED = "accepted"  # a person set the type from it
DISMISSED = "dismissed"  # a person said no; not offered again while it says the same
STATES = (APPLIED, MATCHES, SUGGESTED, ACCEPTED, DISMISSED)

# OIDs of ``answers`` asked of one device in one discovery.
MAX_ANSWER_OIDS = 8
MAX_CHOICES = 4
MAX_WHY = 400
MAX_STORED = 4000
NOTHING_SUGGESTED_TYPES = frozenset({"icmp_only"})

_OID_VALUE_RE = re.compile(r"^\d+(?:\.\d+)+$")
_DEVICE_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")


def object_id(value: Any) -> str:
    """A device's ``sysObjectID`` as dotted numbers; "" for anything else
    (no answer, a "no such object" text)."""
    text = str(value or "").strip().lstrip(".")
    return text if _OID_VALUE_RE.match(text) else ""


def _under(oid: str, prefix: str) -> bool:
    """``oid`` is ``prefix`` or lies below it, on a component boundary."""
    return oid == prefix or oid.startswith(prefix + ".")


@dataclass(frozen=True)
class Candidate:
    """A definition whose ``match`` fits a device, and by what."""

    definition: Definition
    prefix: str = ""  # the longest sys_object_id prefix that fits
    word: str = ""  # the longest sys_descr_any word that fits

    @property
    def rank(self) -> tuple[int, int, int, int, int]:
        """The better fit has the higher rank; equal ranks are a conflict."""
        match = self.definition.match
        return (
            int(self.definition.custom),
            len(self.prefix.split(".")) if self.prefix else 0,
            len(match.sys_descr_all),
            len(match.answers),
            len(self.word),
        )

    @property
    def sure(self) -> bool:
        """Fits by more than words of the description."""
        return bool(self.prefix or self.definition.match.answers)


def _loaded_definitions() -> tuple[Definition, ...]:
    # Imported here: the definitions module imports the poll engine, which
    # imports the SNMP module that calls this one.
    from netcontrol import device_definitions

    return device_definitions.loaded().definitions


def shortlist(sys_object_id: str, sys_descr: str, definitions: Iterable[Definition] | None = None) -> list[Candidate]:
    """The definitions whose ``sys_object_id`` and ``sys_descr`` parts fit
    the device, best fit first. Their ``answers`` are not yet checked
    (:func:`answer_oids` names the objects to ask)."""
    oid = object_id(sys_object_id)
    descr = str(sys_descr or "").lower()
    found: list[Candidate] = []
    for definition in _loaded_definitions() if definitions is None else definitions:
        match = definition.match
        prefix = max((p for p in match.sys_object_id if oid and _under(oid, p)), key=len, default="")
        word = max((w for w in match.sys_descr_any if w.lower() in descr), key=len, default="")
        if match.sys_object_id and not prefix:
            continue
        if match.sys_descr_any and not word:
            continue
        if not all(w.lower() in descr for w in match.sys_descr_all):
            continue
        if any(w.lower() in descr for w in match.sys_descr_none):
            continue
        found.append(Candidate(definition, prefix, word))
    return sorted(found, key=lambda c: (tuple(-n for n in c.rank), c.definition.key))


def answer_oids(candidates: Iterable[Candidate]) -> tuple[str, ...]:
    """The ``answers`` objects to ask the device for, in the candidates'
    order and at most ``MAX_ANSWER_OIDS``: a definition whose objects no
    longer fit is not tried."""
    asked: list[str] = []
    for candidate in candidates:
        new = [oid for oid in candidate.definition.match.answers if oid not in asked]
        if len(asked) + len(new) > MAX_ANSWER_OIDS:
            continue
        asked.extend(new)
    return tuple(asked)


@dataclass(frozen=True)
class Recognition:
    """What the definitions make of a device."""

    outcome: str = UNKNOWN
    # One definition for a certain or uncertain match, the tied ones for a conflict.
    choices: tuple[Definition, ...] = ()
    why: str = ""

    @property
    def definition(self) -> Definition | None:
        return self.choices[0] if self.outcome in (CERTAIN, UNCERTAIN) and self.choices else None


def recognise(
    sys_object_id: str,
    sys_descr: str,
    answered: Iterable[str] = (),
    definitions: Iterable[Definition] | None = None,
) -> Recognition:
    """The definition that fits a device reporting ``sys_object_id`` and
    ``sys_descr`` and giving a value for the ``answered`` objects. Never
    raises: a fault in a definition gives ``unknown``."""
    try:
        return _recognise(sys_object_id, sys_descr, frozenset(answered), definitions)
    except Exception as exc:  # recognition must never fail a discovery
        LOGGER.error("device recognition failed: %s", redact_value(str(exc)))
        return Recognition()


def _recognise(
    sys_object_id: str, sys_descr: str, answered: frozenset[str], definitions: Iterable[Definition] | None
) -> Recognition:
    candidates = [
        c
        for c in shortlist(sys_object_id, sys_descr, definitions)
        if all(oid in answered for oid in c.definition.match.answers)
    ]
    if not candidates:
        return Recognition()
    best = candidates[0]
    tied = [c for c in candidates if c.rank == best.rank]
    if len(tied) > 1:
        names = _names([c.definition.title for c in tied[:MAX_CHOICES]])
        return Recognition(
            CONFLICT,
            tuple(c.definition for c in tied[:MAX_CHOICES]),
            f"{names} fit what it reports equally well, so none was chosen.",
        )
    title = best.definition.title
    if best.prefix:
        why = f"Its SNMP object ID {object_id(sys_object_id)} is under {best.prefix}, which is {title}."
    elif best.definition.match.answers:
        why = f"It answers the SNMP objects only {title} has."
    else:
        words = [best.word, *best.definition.match.sys_descr_all]
        quoted = _names([f'"{w}"' for w in dict.fromkeys(w for w in words if w)])
        why = (
            f"Its SNMP description holds {quoted}, as {title} does. A description can be changed on the "
            "device and its SNMP object ID did not confirm it, so this is not certain."
        )
    return Recognition(CERTAIN if best.sure else UNCERTAIN, (best.definition,), why)


def _names(names: list[str]) -> str:
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _choice(definition: Definition) -> dict[str, str]:
    return {
        "key": definition.key,
        "title": definition.title,
        "device_type": definition.device_type,
        "vendor": definition.vendor,
        "os": definition.os,
        "category": definition.category,
    }


def discovery_entry(detected_type: str, vendor: str, recognition: Recognition) -> dict[str, Any]:
    """The ``recognition`` of a discovery or SNMP test result: the device
    type it names (``device_type``, "" when it names none or several), how
    sure and why. ``detected_type`` and ``vendor`` are what the built-in
    rules made of the description ("unknown": nothing), which stands over
    any definition. ``sets_type``: the result's device type was taken from
    this recognition."""
    known = str(detected_type or "").strip().lower()
    known = "" if known == "unknown" else known
    definition = recognition.definition
    choices = [_choice(d) for d in recognition.choices]
    if known:
        entry: dict[str, Any] = {
            "outcome": CERTAIN,
            "source": BY_DESCRIPTION,
            "device_type": known,
            "title": vendor if vendor and vendor != "unknown" else known,
            "why": "Its SNMP description names it.",
            "choices": [],
            "sets_type": True,
        }
        if definition is not None and known in definition.device_types:
            entry["title"] = definition.title
            entry["key"] = definition.key
        elif definition is not None and recognition.outcome == CERTAIN:
            # A maker's object ID against the words of the description:
            # the built-in rules stand, and a person may choose.
            # ``device_type`` is emptied: the entry names no single type
            # (the result's own device type still carries the built-in one).
            entry.update(
                outcome=CONFLICT,
                device_type="",
                title="",
                sets_type=False,
                choices=choices,
                why=(
                    f"Its SNMP description reads as {known}, but its SNMP object ID is that of "
                    f"{definition.title}. The device type was left as {known}."
                ),
            )
        return entry
    if definition is None:
        why = recognition.why or "Nothing Plexus knows fits what it reports over SNMP."
        return {
            "outcome": recognition.outcome if recognition.outcome == CONFLICT else UNKNOWN,
            "source": BY_DEFINITION,
            "device_type": "",
            "title": "",
            "why": why,
            "choices": choices if recognition.outcome == CONFLICT else [],
            "sets_type": False,
        }
    return {
        "outcome": recognition.outcome,
        "source": BY_DEFINITION,
        "device_type": definition.device_type,
        "title": definition.title,
        "key": definition.key,
        "why": recognition.why,
        "choices": choices,
        "sets_type": recognition.outcome == CERTAIN,
    }


# ── A recognition as it travels and as a host keeps it ───────────────────────


def _short(value: Any, most: int) -> str:
    return str(value if value is not None else "").strip()[:most]


def _type(value: Any) -> str:
    text = _short(value, 64).lower()
    return text if _DEVICE_TYPE_RE.match(text) else ""


def clean(value: Any) -> dict[str, Any] | None:
    """A recognition that came back from a browser or out of the database,
    held to its fields and limits; None when it is not one. A discovery
    result passes through the browser before it is onboarded, so nothing in
    it is taken on trust."""
    if isinstance(value, str):
        if not value or len(value) > MAX_STORED:
            return None
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, Mapping) or value.get("outcome") not in OUTCOMES:
        return None
    choices: list[dict[str, str]] = []
    raw_choices = value.get("choices")
    for raw in raw_choices if isinstance(raw_choices, list) else []:
        if not isinstance(raw, Mapping) or len(choices) >= MAX_CHOICES:
            continue
        device_type = _type(raw.get("device_type"))
        key = _short(raw.get("key"), 48)
        if not device_type or not _KEY_RE.match(key):
            continue
        category = _short(raw.get("category"), 64).lower()
        choices.append(
            {
                "key": key,
                "title": _short(raw.get("title"), 255) or device_type,
                "device_type": device_type,
                "vendor": _short(raw.get("vendor"), 255),
                "os": _short(raw.get("os"), 64),
                "category": category if category in DEVICE_CATEGORIES else "",
            }
        )
    outcome = str(value["outcome"])
    device_type = _type(value.get("device_type")) if outcome in (CERTAIN, UNCERTAIN) else ""
    if outcome in (CERTAIN, UNCERTAIN) and not device_type:
        return None
    cleaned: dict[str, Any] = {
        "outcome": outcome,
        "source": BY_DESCRIPTION if value.get("source") == BY_DESCRIPTION else BY_DEFINITION,
        "device_type": device_type,
        "title": _short(value.get("title"), 255),
        "why": _short(value.get("why"), MAX_WHY),
        "choices": choices,
        "sets_type": bool(value.get("sets_type")) and outcome == CERTAIN,
    }
    key = _short(value.get("key"), 48)
    if _KEY_RE.match(key):
        cleaned["key"] = key
    state = value.get("state")
    if state in STATES:
        cleaned["state"] = state
    return cleaned


def set_by_definition(recognition: Mapping[str, Any] | None) -> bool:
    """The device type of a discovery result was taken from a definition,
    not from the built-in rules: such a type never replaces the type of a
    host already in the inventory."""
    return bool(recognition and recognition.get("sets_type") and recognition.get("source") == BY_DEFINITION)


def offered_types(recognition: Mapping[str, Any] | None) -> list[str]:
    """The device types a recognition names: its one type, or the types of
    a conflict's choices."""
    if not recognition:
        return []
    if recognition.get("device_type"):
        return [str(recognition["device_type"])]
    if recognition.get("outcome") != CONFLICT:
        return []
    return list(dict.fromkeys(str(c["device_type"]) for c in recognition.get("choices") or []))


def keeps_accepted_type(stored: Any, current_type: str) -> bool:
    """A person set the host's device type from a suggestion and it still
    has that type: a later read does not change it back."""
    old = clean(stored)
    current = str(current_type or "").strip().lower()
    return bool(old and old.get("state") == ACCEPTED and current and old.get("device_type") == current)


def _same_offer(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    return bool(a and b) and sorted(offered_types(a)) == sorted(offered_types(b))


def _dumps(recognition: Mapping[str, Any]) -> str:
    return json.dumps(dict(recognition), sort_keys=True, separators=(",", ":"))


def for_host(
    recognition: Any,
    current_type: str,
    stored: Any = "",
    *,
    new_host: bool = False,
    source_owned: bool = False,
) -> str | None:
    """What a host keeps (``hosts.type_recognition``) after a read of it
    gave ``recognition``; None: leave what is stored.

    ``current_type`` is the device type the host has after the read,
    ``stored`` what it kept before. A host of a vendor source and an
    ICMP-only host are offered nothing. A recognition a person dismissed
    stays dismissed while it names the same types."""
    new = clean(recognition)
    if new is None:
        return None
    new.pop("sets_type", None)
    current = str(current_type or "").strip().lower()
    if source_owned or current in NOTHING_SUGGESTED_TYPES:
        return ""
    offered = offered_types(new)
    if not offered:
        return ""
    old = clean(stored)
    if current in offered:
        # The host has a type the read names: nothing to offer.
        if new_host:
            new["state"] = APPLIED
        elif old and old.get("state") in (APPLIED, ACCEPTED) and old.get("device_type") == current:
            return None
        else:
            new["state"] = MATCHES
    elif old and old.get("state") == DISMISSED and _same_offer(old, new):
        new["state"] = DISMISSED
    else:
        new["state"] = SUGGESTED
    return _dumps(new)


class NoSuggestion(Exception):
    """The answer does not fit what the host holds now: nothing waits for
    one, or it no longer names that device type."""


def answered(stored: Any, device_type: str, *, accept: bool) -> tuple[str, dict[str, str]]:
    """A person's answer to a host's waiting suggestion: the text the host
    keeps next and the choice taken (``device_type``, ``category``,
    ``title``). Raises :class:`NoSuggestion` when ``stored`` holds no
    waiting suggestion of ``device_type`` (another person answered first,
    or a later read changed it)."""
    current = clean(stored)
    wanted = _type(device_type)
    if current is None or current.get("state") != SUGGESTED or wanted not in offered_types(current):
        raise NoSuggestion
    choice = next(
        (c for c in current["choices"] if c["device_type"] == wanted),
        {"device_type": wanted, "title": current["title"] or wanted, "category": ""},
    )
    if not accept:
        current["state"] = DISMISSED
        return _dumps(current), choice
    current.update(
        state=ACCEPTED,
        outcome=CERTAIN if current["outcome"] == CONFLICT else current["outcome"],
        device_type=wanted,
        title=choice["title"],
        choices=[c for c in current["choices"] if c["device_type"] == wanted],
    )
    if choice.get("key"):
        current["key"] = choice["key"]
    return _dumps(current), choice
