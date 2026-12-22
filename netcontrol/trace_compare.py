"""Two results of one path trace compared (``docs/path-trace.md``, "Saved
paths"): whether the verdict or the hops changed, and where.

Pure (no I/O). A result is what ``pathtrace.engine.Tracer.trace`` returns.

- ``differs``: the test the change alert uses: the verdict of the trace or of
  a direction, or the hops of a direction. A hop is its device with the
  interfaces the flow comes in and goes out on. The equal-cost paths of a
  direction count as a set, so which of them is shown first is no change.
- ``fingerprint``: equal for two results that say the same, rules and texts
  included, so an unchanged run is not stored twice.
- ``compare``: the hops of both results side by side, with the rules, routes
  and links that only one of them has.
- ``change_text``: the difference in a sentence, for the alert.
"""

from __future__ import annotations

import hashlib
import json
from difflib import SequenceMatcher
from typing import Any

__all__ = [
    "DIRECTIONS",
    "LINK_STATE_NOT_KEPT",
    "VERDICT_WORDS",
    "change_text",
    "compare",
    "differs",
    "fingerprint",
    "verdict_of",
]

DIRECTIONS = ("request", "reply")
# The state a trace as of a past date shows of a link: none is kept (``routes.past_paths``).
LINK_STATE_NOT_KEPT = "its state then is not kept"
_DIRECTION_WORDS = {"request": "request", "reply": "replies"}
# The words of the Path card (``pathTrace.ts``).
VERDICT_WORDS = {
    "allowed": "Allowed",
    "blocked": "Blocked",
    "unreachable": "No path",
    "partial": "Allowed in part",
    "unknown": "Check incomplete",
    "not_traced": "Not traced",
}
# The hops an alert names of each way: a longer way is cut in the middle.
_MAX_NAMED = 12


def verdict_of(result: dict[str, Any]) -> str:
    """The verdict of a trace; ``not_traced`` when neither end is on the map."""
    return str(result.get("verdict") or "unknown") if result.get("applies") else "not_traced"


def _direction(result: dict[str, Any], name: str) -> dict[str, Any]:
    found = result.get(name)
    return found if isinstance(found, dict) else {}


def _device(hop: dict) -> tuple[str, ...]:
    """What a hop is at: its label and site. Not its node id, which changes
    when a device is deleted and added again."""
    return (str(hop.get("label") or "").lower(), str(hop.get("site") or "").lower())


def _step(hop: dict) -> tuple[str, ...]:
    return (*_device(hop), str(hop.get("in") or ""), str(hop.get("out") or ""))


def _ways(direction: dict) -> frozenset[tuple]:
    """Every path of a direction, each the steps of its hops."""
    paths = [direction, *(direction.get("paths") or [])]
    return frozenset(tuple(_step(h) for h in path.get("hops") or []) for path in paths)


def _verdicts(result: dict) -> tuple[str, ...]:
    return (verdict_of(result), *(str(_direction(result, d).get("verdict") or "") for d in DIRECTIONS))


def differs(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether the verdict or the hops of two results differ."""
    return _verdicts(before) != _verdicts(after) or any(
        _ways(_direction(before, d)) != _ways(_direction(after, d)) for d in DIRECTIONS
    )


def fingerprint(result: dict[str, Any]) -> str:
    """A digest of what a result says. What DNS answered for a name is left
    out, the ``lookup`` part and the address traced: it changes from one
    lookup to the next."""
    said = {key: value for key, value in result.items() if key != "lookup"}
    text = json.dumps(said, sort_keys=True, default=str)
    looked_up = result.get("destination_app") or result.get("destination_name") or {}
    address = str(looked_up.get("address") or "")
    if address:
        text = text.replace(address, "-")
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _side(hop: dict | None) -> dict[str, Any] | None:
    if hop is None:
        return None
    return {key: hop.get(key) for key in ("node", "label", "site", "in", "out", "status")}


def _items(before: dict, after: dict) -> list[dict[str, Any]]:
    """The items (rule sets, NAT, routes, links) only one of two hops has. A
    link whose state one of them does not know is no difference."""
    unknown = {
        item.get("where")
        for item in [*(before.get("items") or []), *(after.get("items") or [])]
        if item.get("stage") == "link" and LINK_STATE_NOT_KEPT in str(item.get("text") or "")
    }

    def keyed(hop: dict) -> dict[tuple, dict]:
        return {
            tuple(str(i.get(k) or "") for k in ("stage", "where", "status", "text")): i
            for i in hop.get("items") or []
            if i.get("stage") != "link" or i.get("where") not in unknown
        }

    old, new = keyed(before), keyed(after)
    return [
        {"change": change, **{k: entry.get(k) for k in ("stage", "where", "status", "text")}}
        for change, mine, other in (("removed", old, new), ("added", new, old))
        for key, entry in mine.items()
        if key not in other
    ]


def _row(old: dict | None, new: dict | None) -> dict[str, Any]:
    items = _items(old, new) if old is not None and new is not None else []
    if old is None or new is None:
        change = "added" if old is None else "removed"
    else:
        same = _step(old) == _step(new) and old.get("status") == new.get("status") and not items
        change = "same" if same else "changed"
    return {"change": change, "before": _side(old), "after": _side(new), "items": items}


def _rows(before: list[dict], after: list[dict]) -> list[dict[str, Any]]:
    """The hops side by side: ``change`` is ``same``, ``changed`` (the same
    device, with other interfaces, another status or other items), ``added``
    or ``removed``."""
    rows: list[dict[str, Any]] = []
    matcher = SequenceMatcher(None, [_device(h) for h in before], [_device(h) for h in after], autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            rows += [_row(old, new) for old, new in zip(before[a1:a2], after[b1:b2], strict=True)]
        else:
            rows += [_row(old, None) for old in before[a1:a2]]
            rows += [_row(None, new) for new in after[b1:b2]]
    return rows


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """``before`` against ``after``: ``changed`` (``differs``), the verdicts
    and summaries, and per direction its verdicts, whether its hops changed,
    the hops side by side and how many equal-cost paths it has."""
    directions = []
    for name in DIRECTIONS:
        old, new = _direction(before, name), _direction(after, name)
        directions.append(
            {
                "name": name,
                "verdict_before": old.get("verdict") or "unknown",
                "verdict_after": new.get("verdict") or "unknown",
                "hops_changed": _ways(old) != _ways(new),
                "rows": _rows(old.get("hops") or [], new.get("hops") or []),
                "paths_before": 1 + len(old.get("paths") or []),
                "paths_after": 1 + len(new.get("paths") or []),
            }
        )
    return {
        "changed": differs(before, after),
        "verdict_before": verdict_of(before),
        "verdict_after": verdict_of(after),
        "summary_before": str(before.get("summary") or ""),
        "summary_after": str(after.get("summary") or ""),
        "directions": directions,
    }


def _way(direction: dict) -> str:
    """``branch-fw (Vlan10 to wan1) → core-sw1``, for a sentence."""
    names = []
    for each in direction.get("hops") or []:
        ports = " to ".join(p for p in (str(each.get("in") or ""), str(each.get("out") or "")) if p)
        names.append(f"{each.get('label') or 'Internet'}{f' ({ports})' if ports else ''}")
    if len(names) > _MAX_NAMED:
        half = _MAX_NAMED // 2
        names = [*names[:half], f"{len(names) - 2 * half} more", *names[-half:]]
    return " → ".join(names) or "nowhere"


def _word(verdict: Any) -> str:
    return VERDICT_WORDS.get(str(verdict or "unknown"), str(verdict))


def change_text(before: dict[str, Any], after: dict[str, Any]) -> str:
    """What changed from ``before`` to ``after``; ``""`` when nothing that
    ``differs`` looks at did."""
    parts = []
    old, new = verdict_of(before), verdict_of(after)
    if old != new:
        parts.append(
            f"The verdict was {_word(old)} and is now {_word(new)}: {after.get('summary') or 'no reason given.'}"
        )
    for name in DIRECTIONS:
        one, other = _direction(before, name), _direction(after, name)
        if old == new and one.get("verdict") != other.get("verdict"):
            parts.append(
                f"The verdict of the {_DIRECTION_WORDS[name]} was {_word(one.get('verdict'))} "
                f"and is now {_word(other.get('verdict'))}."
            )
        if _ways(one) == _ways(other):
            continue
        ways = _way(one), _way(other)
        if ways[0] == ways[1]:
            parts.append(f"The other equal-cost paths of the {_DIRECTION_WORDS[name]} changed.")
        else:
            parts.append(f"The {_DIRECTION_WORDS[name]} went {ways[0]} and now {ways[1]}.")
    return " ".join(parts)
