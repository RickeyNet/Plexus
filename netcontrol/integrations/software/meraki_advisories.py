"""Meraki advisories: affected-version specifications per ``meraki-*`` platform.

A Cisco advisory about Meraki products names product families (MX, MS, MR,
MG, MV, MT) and, in its CSAF 2.0 document, the affected and first fixed
firmware. :func:`meraki_affected` turns the advisory (as
``psirt.normalize_advisory`` returns it) and its CSAF document into, per
platform, ``affected_versions`` in the tracker's own specification format
(``versions.version_matches``: ``<18.107.2``, ``18.1..18.106.9``, ``18.*``)
and ``fixed_versions``.

* A family with a range gets that range; a family with only a first fixed
  release gets one specification per release train, ``18.*,<18.107.2``: a
  device below the fix of its own train is affected, a device on a train
  with no fix is not.
* A family the advisory names but gives no usable version for gets the
  *unconfirmed* form: ``["*"]`` with ``match_confidence = "unconfirmed"``
  (the matcher then shows "Affected version not stated by Cisco").
* A missing, unreadable or malformed CSAF document never raises: the
  families come from the advisory's product names, all unconfirmed.

How Cisco spells Meraki ranges in CSAF is unconfirmed (see the design
document), so the reader accepts ``vers:`` strings, product names that carry
a version ("18.107.2 and earlier", "18.1 through 18.106.9", "18.x") and
Meraki firmware names ("wired-18-107-2"), and ignores what it cannot read.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from netcontrol.integrations.software.cve_enrichment import CveFeedError, cve_ids
from netcontrol.integrations.software.versions import (
    CONFIRMED,
    EVERY_VERSION,
    UNCONFIRMED,
    canonical_version,
    validate_version_spec,
    version_tokens,
)
from netcontrol.routes import outbound_http

# Product family letters -> tracker platform (the platforms of
# ``versions.PLATFORMS``; ``meraki`` is the family-unknown platform).
FAMILY_PLATFORMS = {
    "mx": "meraki-mx",
    "ms": "meraki-ms",
    "mr": "meraki-mr",
    "mg": "meraki-mg",
    "mv": "meraki-mv",
    "mt": "meraki-mt",
}

# The CSAF location pattern is unconfirmed; an advisory's own ``csaf_url``
# wins when it has one.
CSAF_URL_TEMPLATE = (
    "https://sec.cloudapps.cisco.com/security/center/contentxml/CiscoSecurityAdvisory/{id}/csaf/{id}.json"
)
CSAF_MAX_BYTES = 8 * 1024 * 1024
CSAF_TIMEOUT_SECONDS = 30.0

_ADVISORY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_FAMILY_RE = re.compile(r"\b(mx|ms|mr|mg|mv|mt)(?:\d[\w-]*)?\b", re.IGNORECASE)
_FIRMWARE_NAME_RE = re.compile(
    r"\b(?:wired|wireless|camera|sensor|cellular-gateway|appliance|switch)-(\d+(?:-\d+)+)",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"\d+(?:\.\d+)+(?:\.[x*])?|\d+\.[x*]", re.IGNORECASE)
_OPERATOR_RE = re.compile(r"^\s*(<=|>=|!=|==|<|>|=)\s*(" + _VERSION_RE.pattern + ")", re.IGNORECASE)
_RANGE_WORDS_RE = re.compile(r"\b(?:through|thru|(?<!prior\s)to)\b|\s-\s")
_PRIOR_TO_RE = re.compile(r"\bprior\s+to\b")
_AND_EARLIER_RE = re.compile(r"\b(?:and|or)\s+(?:earlier|prior|below|older|lower)\b")
_AND_LATER_RE = re.compile(r"\b(?:and|or)\s+(?:later|above|newer|higher)\b")
_BEFORE_RE = re.compile(r"\b(?:before|prior\s+to|earlier\s+than|older\s+than|below|less\s+than)\b")
_AFTER_RE = re.compile(r"\b(?:after|later\s+than|newer\s+than|above|greater\s+than)\b")
_MAX_NODES = 5000
_MAX_DEPTH = 20


# ── Families ─────────────────────────────────────────────────────────────────


def families_in_text(text: Any) -> list[str]:
    """The ``meraki-*`` platforms a product text names, in order, without
    repeats. The text must say Meraki: a bare "MS" is not a family."""
    raw = str(text or "")
    if "meraki" not in raw.lower():
        return []
    found: list[str] = []
    for match in _FAMILY_RE.finditer(raw):
        platform = FAMILY_PLATFORMS[match.group(1).lower()]
        if platform not in found:
            found.append(platform)
    return found


def families_or_unknown(text: Any) -> list[str]:
    """``families_in_text``, or ``["meraki"]`` (the family-unknown platform)
    for a text that names Meraki without any product family, such as the CW
    access points and gateways."""
    return families_in_text(text) or (["meraki"] if "meraki" in str(text or "").lower() else [])


# ── Version text ─────────────────────────────────────────────────────────────


def _dotted(text: str) -> str:
    """``wired-18-107-2`` written as ``wired 18.107.2`` so the version finder sees it."""
    return _FIRMWARE_NAME_RE.sub(lambda m: " " + m.group(1).replace("-", "."), text)


def _prefix_spec(version: str) -> str:
    return version[:-1] + "*" if version[-1].lower() == "x" else version


def _vers_specs(text: str) -> list[str]:
    """Specifications from a ``vers:<scheme>/<constraint>|...`` string."""
    body = text.split("/", 1)[1] if "/" in text else ""
    specs: list[str] = []
    lower: str | None = None
    for raw in body.split("|"):
        part = raw.strip()
        if not part:
            continue
        if part == "*":
            specs.append(EVERY_VERSION)
        elif part.startswith((">=", ">")):
            if lower:
                specs.append(lower)
            lower = part
        elif part.startswith(("<=", "<")):
            specs.append(f"{lower},{part}" if lower else part)
            lower = None
        elif part.startswith("!="):
            continue
        else:
            specs.append(part.lstrip("=").strip())
    if lower:
        specs.append(lower)
    return specs


def version_specs_from_text(text: Any) -> list[str]:
    """Affected-version specifications a piece of product text states, or
    ``[]`` when it states none.

    ``"18.107.2 and earlier"`` -> ``["<=18.107.2"]``; ``"before 18.107.2"``
    -> ``["<18.107.2"]``; ``"18.1 through 18.106.9"`` ->
    ``["18.1..18.106.9"]``; ``"18.x"`` -> ``["18.*"]``; ``"wired-18-107-2"``
    -> ``["18.107.2"]``; ``"vers:generic/>=18.1|<18.107.2"`` ->
    ``["18.1,<18.107.2"]`` in the tracker's form. A name with no dotted
    number ("MX64") states none.
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    if raw.lower().startswith("vers:"):
        candidates = _vers_specs(raw)
    else:
        candidates = _spec_from_words(_dotted(raw))
    return [spec for spec in candidates if spec and not validate_version_spec(spec)]


def _spec_from_words(text: str) -> list[str]:
    lower = text.lower()
    leading = _OPERATOR_RE.match(text)
    if leading:
        symbol = "==" if leading.group(1) == "=" else leading.group(1)
        return [symbol + _prefix_spec(leading.group(2))]
    found = _VERSION_RE.findall(text)
    if not found:
        return []
    first = _prefix_spec(found[0])
    if len(found) >= 2 and _PRIOR_TO_RE.search(lower) and not _RANGE_WORDS_RE.search(lower):
        # "18.1 releases prior to 18.107.2": the second release is the fix, so it stays out.
        return [f">={found[0]},<{found[1]}"]
    if len(found) >= 2 and _RANGE_WORDS_RE.search(lower):
        return [f"{found[0]}..{found[1]}"]
    if first.endswith("*"):
        return [first]
    if _AND_EARLIER_RE.search(lower):
        return [f"<={first}"]
    if _AND_LATER_RE.search(lower):
        return [f">={first}"]
    if _BEFORE_RE.search(lower):
        return [f"<{first}"]
    if _AFTER_RE.search(lower):
        return [f">{first}"]
    return [first]


def _fixed_version(text: Any) -> str:
    """The one release a first-fixed product text names (``""`` if none)."""
    found = [v for v in _VERSION_RE.findall(_dotted(str(text or ""))) if v[-1] not in "xX*"]
    return canonical_version(found[0]) if found else ""


def _train(version: str) -> str:
    tokens = version_tokens(version)
    return str(tokens[0][1]) if tokens and tokens[0][0] == 1 else ""


# ── CSAF reading ─────────────────────────────────────────────────────────────


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _name(node: dict[str, Any]) -> str:
    value = node.get("name")
    return value.strip() if isinstance(value, str) else ""


def _product_paths(tree: dict[str, Any]) -> dict[str, list[str]]:
    """``product_id`` -> the names from the root branch down to the product's own name."""
    paths: dict[str, list[str]] = {}
    budget = [_MAX_NODES]

    def add(product: Any, trail: list[str]) -> None:
        node = _dict(product)
        pid = node.get("product_id")
        if isinstance(pid, str) and pid:
            paths[pid] = [*trail, _name(node)]

    def walk(branches: Any, trail: list[str], depth: int) -> None:
        if depth > _MAX_DEPTH:
            return
        for branch in _list(branches):
            budget[0] -= 1
            if budget[0] < 0:
                return
            node = _dict(branch)
            here = [*trail, _name(node)]
            if "product" in node:
                add(node["product"], here)
            walk(node.get("branches"), here, depth + 1)

    walk(tree.get("branches"), [], 0)
    for product in _list(tree.get("full_product_names")):
        add(product, [])
    return paths


def _ids(value: Any) -> list[str]:
    return [item for item in _list(value) if isinstance(item, str)]


def _status_ids(document: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Product IDs known affected and first fixed, from every vulnerability and remediation."""
    affected: list[str] = []
    fixed: list[str] = []
    for vulnerability in _list(document.get("vulnerabilities")):
        node = _dict(vulnerability)
        status = _dict(node.get("product_status"))
        affected += _ids(status.get("known_affected"))
        fixed += _ids(status.get("fixed")) + _ids(status.get("first_fixed")) + _ids(status.get("recommended"))
        for remediation in _list(node.get("remediations")):
            item = _dict(remediation)
            if item.get("category") == "vendor_fix":
                fixed += _ids(item.get("product_ids"))
    return affected, fixed


def _families_of(path: list[str]) -> list[str]:
    return families_in_text(" ".join(part for part in path if part))


def _specs_of(path: list[str]) -> list[str]:
    """The specifications the product's own name, or the nearest branch above it, states."""
    for text in reversed(path):
        specs = version_specs_from_text(text)
        if specs:
            return specs
    return []


def _add_unique(target: list[str], values: list[str]) -> None:
    for value in values:
        if value and value not in target:
            target.append(value)


def _read_csaf(document: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """Per platform ``{"affected_versions", "fixed_versions"}`` the document states."""
    paths = _product_paths(_dict(document.get("product_tree")))
    affected_ids, fixed_ids = _status_ids(document)
    found: dict[str, dict[str, list[str]]] = {}

    def entry(platform: str) -> dict[str, list[str]]:
        return found.setdefault(platform, {"affected_versions": [], "fixed_versions": []})

    for pid in dict.fromkeys(affected_ids):
        path = paths.get(pid)
        if not path:
            continue
        families = _families_of(path)
        specs = _specs_of(path)
        for platform in families:
            _add_unique(entry(platform)["affected_versions"], specs)
    for pid in dict.fromkeys(fixed_ids):
        path = paths.get(pid)
        if not path:
            continue
        version = next((v for v in (_fixed_version(text) for text in reversed(path)) if v), "")
        for platform in _families_of(path):
            _add_unique(entry(platform)["fixed_versions"], [version])
    for item in found.values():
        if not item["affected_versions"]:
            # Only first fixed releases are stated: below the fix of its own train.
            item["affected_versions"] = [f"{_train(fix)}.*,<{fix}" for fix in item["fixed_versions"] if _train(fix)]
    return found


# ── Result ───────────────────────────────────────────────────────────────────


NO_CSAF_NOTE = "no CSAF document"  # the document could not be had (a failed fetch)


def meraki_affected(advisory: dict[str, Any] | None, csaf: Any = None) -> dict[str, Any]:
    """The affected-version specifications of one Meraki advisory.

    ``advisory`` is the tracker's advisory shape (``product_names`` is used
    for the families); ``csaf`` is the parsed CSAF document or ``None``.
    Returns ``{"platforms": {platform: {"affected_versions": [...],
    "fixed_versions": [...], "match_confidence": "confirmed" | "unconfirmed"}},
    "match_confidence": ..., "note": ""}``; the overall confidence is
    ``confirmed`` only when every family has version data. ``note`` says why
    a document gave nothing. Never raises on a bad document.
    """
    advisory = advisory if isinstance(advisory, dict) else {}
    note = ""
    read: dict[str, dict[str, list[str]]] = {}
    if csaf is None:
        note = NO_CSAF_NOTE
    elif not isinstance(csaf, dict):
        note = "CSAF document is not a JSON object"
    else:
        try:
            read = _read_csaf(csaf)
        except TypeError, ValueError, AttributeError, RecursionError:
            read = {}
        if not read:
            note = "CSAF document has no Meraki version data"

    platforms: dict[str, dict[str, Any]] = {}
    for platform, item in read.items():
        if item["affected_versions"]:
            platforms[platform] = {**item, "match_confidence": CONFIRMED}
        else:
            platforms[platform] = {
                "affected_versions": [EVERY_VERSION],
                "fixed_versions": item["fixed_versions"],
                "match_confidence": UNCONFIRMED,
            }
    for name in _list(advisory.get("product_names")):
        for platform in families_or_unknown(name):
            platforms.setdefault(
                platform,
                {"affected_versions": [EVERY_VERSION], "fixed_versions": [], "match_confidence": UNCONFIRMED},
            )
    confirmed = bool(platforms) and all(p["match_confidence"] == CONFIRMED for p in platforms.values())
    return {
        "platforms": dict(sorted(platforms.items())),
        "match_confidence": CONFIRMED if confirmed else UNCONFIRMED,
        "note": note,
    }


# ── Fetch ────────────────────────────────────────────────────────────────────


def csaf_url(advisory: dict[str, Any]) -> str:
    """Where the advisory's CSAF document is: its own ``csaf_url`` when it
    is an https Cisco address, else the Cisco pattern for its ID; ``""``
    for an advisory with neither."""
    own = str(advisory.get("csaf_url") or "").strip()
    if own:
        parts = urlsplit(own)
        host = (parts.hostname or "").lower()
        if parts.scheme == "https" and (host == "cisco.com" or host.endswith(".cisco.com")):
            return own
        return ""
    advisory_id = str(advisory.get("advisory_id") or "").strip()
    if _ADVISORY_ID_RE.fullmatch(advisory_id):
        return CSAF_URL_TEMPLATE.format(id=advisory_id)
    return ""


async def fetch_csaf(
    advisory: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any] | None:
    """The advisory's CSAF document, or ``None`` when it cannot be had
    (no address, refused by the outbound guard, not answered, not 200, too
    large or not a JSON object). Goes through ``outbound_http.send_request``."""
    url = csaf_url(advisory)
    if not url:
        return None
    try:
        response = await outbound_http.send_request(
            "GET",
            url,
            headers={"Accept": "application/json"},
            timeout_s=CSAF_TIMEOUT_SECONDS,
            transport=transport,
            max_bytes=CSAF_MAX_BYTES,
        )
    except outbound_http.OutboundRequestError, httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    try:
        document = response.json()
    except ValueError:
        return None
    return document if isinstance(document, dict) else None


async def advisory_with_meraki_versions(
    advisory: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """``meraki_affected`` for ``advisory``, fetching its CSAF document first."""
    return meraki_affected(advisory, await fetch_csaf(advisory, transport=transport))


# ── NVD second source ────────────────────────────────────────────────────────
#
# NVD names Meraki firmware in CPEs in three shapes, none of which is assumed:
#   * ``meraki_mx_firmware``       the family, with a version or a range in the
#                                  CPE or its ``versionStart/End`` fields
#                                  (NVD may spell it as a date);
#   * ``meraki_mx_13_firmware``    one release series, version ``13.32``;
#   * ``meraki_mx64_firmware``     one model, usually with no version (``-``).
# A range found here fills only a family the advisory's CSAF gave no version
# for; a vendor range is never replaced.

_CPE_PRODUCT_RE = re.compile(
    r"^meraki_(" + "|".join(FAMILY_PLATFORMS) + r")(?:_(\d+)|(\d[a-z0-9]*))?_firmware$", re.IGNORECASE
)
_DATE_VERSION_RE = re.compile(r"^\d{4}-?\d{2}-?\d{2}$")
_NVD_MAX_FAILURES = 3
_BOUNDS = (
    ("versionStartIncluding", ">="),
    ("versionStartExcluding", ">"),
    ("versionEndIncluding", "<="),
    ("versionEndExcluding", "<"),
)


def _cpe_version_spec(version: str) -> str:
    """A tracker specification for one CPE version (``13.32`` is the release
    series ``13.32.*``; a full release is itself), ``""`` when it is no
    firmware version (a date, ``-``, ``*`` or text)."""
    version = version.strip()
    if not version or version in {"-", "*"} or _DATE_VERSION_RE.match(version):
        return ""
    if not re.fullmatch(r"\d+(?:\.\d+)*", version):
        return ""
    return f"{version}.*" if version.count(".") < 2 else version


def _cpe_range_spec(match: dict[str, Any]) -> str:
    parts = []
    for key, symbol in _BOUNDS:
        bound = str(match.get(key) or "").strip()
        if not bound:
            continue
        if not re.fullmatch(r"\d+(?:\.\d+)*", bound):  # a date or text
            return ""
        parts.append(f"{symbol}{bound}")
    spec = ",".join(parts)
    return spec if spec and not validate_version_spec(spec) else ""


def _cpe_matches(node: Any, depth: int = 0) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not isinstance(node, dict) or depth > _MAX_DEPTH:
        return found
    for match in _list(node.get("cpeMatch")):
        if isinstance(match, dict):
            found.append(match)
    for child in _list(node.get("children")):
        found.extend(_cpe_matches(child, depth + 1))
    return found


def meraki_cpe_versions(body: Any) -> dict[str, dict[str, list[str]]]:
    """What one NVD CVE answer says about Meraki firmware, per platform:
    ``{"meraki-mx": {"affected_versions": [...], "models": ["mx64"]}}``.
    A versioned or ranged CPE gives specifications; a per-model CPE with no
    version gives only the model. A CPE that is not Cisco Meraki firmware,
    names an unknown family, or carries no readable version is ignored.
    Never raises on a bad answer."""
    result: dict[str, dict[str, list[str]]] = {}
    for item in _list(_dict(body).get("vulnerabilities")):
        cve = _dict(_dict(item).get("cve"))
        for config in _list(cve.get("configurations")):
            for node in _list(_dict(config).get("nodes")):
                for match in _cpe_matches(node):
                    if match.get("vulnerable") is False:
                        continue
                    _read_cpe_match(match, result)
    return {platform: item for platform, item in sorted(result.items())}


def _read_cpe_match(match: dict[str, Any], result: dict[str, dict[str, list[str]]]) -> None:
    fields = str(match.get("criteria") or "").split(":")
    # cpe:2.3:<part>:<vendor>:<product>:<version>:...
    if len(fields) < 6 or fields[0] != "cpe" or fields[3].lower() != "cisco":
        return
    product = _CPE_PRODUCT_RE.match(fields[4])
    if not product:
        return
    family, series, model = product.group(1).lower(), product.group(2), product.group(3)
    platform = FAMILY_PLATFORMS[family]
    # A per-model CPE names one model: its version must not become a range for
    # the whole family, so only the model is kept and the family stays open.
    spec = "" if model else (_cpe_range_spec(match) or _cpe_version_spec(fields[5]))
    if not spec and not model:
        return  # a family or series with no readable version says nothing
    entry = result.setdefault(platform, {"affected_versions": [], "models": []})
    if spec:
        _add_unique(entry["affected_versions"], [spec])
    else:
        _add_unique(entry["models"], [f"{family}{model}".lower()])


class NvdVersionSource:
    """NVD's version data for Meraki CVEs during one sync.

    ``fetch`` is an NVD client's ``fetch`` (pacing, key and retries are its
    own); at most ``budget`` CVEs are asked; an answer is kept for the run.
    A failure never raises: the CVE is skipped and told in ``errors``, and
    the source stops after a refusal or repeated failures."""

    def __init__(self, fetch: Callable[[str], Awaitable[Any]], budget: int) -> None:
        self._fetch = fetch
        self._budget = max(0, int(budget))
        self._answers: dict[str, dict[str, dict[str, list[str]]] | None] = {}
        self._failures = 0
        self._stopped = False
        self.errors: list[str] = []

    async def versions(self, cve: str) -> dict[str, dict[str, list[str]]]:
        if cve in self._answers:
            return self._answers[cve] or {}
        if self._stopped or self._budget <= 0:
            return {}
        self._budget -= 1
        try:
            answer: dict[str, dict[str, list[str]]] | None = meraki_cpe_versions(await self._fetch(cve))
            self._failures = 0
        except CveFeedError as exc:
            answer = None
            self._failures += 1
            self.errors.append(f"NVD {cve}: {exc}")
            if exc.rate_limited or self._failures >= _NVD_MAX_FAILURES:
                self._stopped = True
        self._answers[cve] = answer
        return answer or {}


async def fill_ranges_from_nvd(
    found: dict[str, Any], advisory: dict[str, Any], source: NvdVersionSource
) -> dict[str, Any]:
    """``found`` (``meraki_affected``) with the versions NVD gives for the
    advisory's CVEs added to each family the CSAF left unconfirmed. A family
    that already has a range is returned unchanged. A family with only a
    per-model CPE stays unconfirmed, narrowed to the model when one model is
    named (``product_match``). Nothing from NVD leaves it unconfirmed."""
    platforms = found.get("platforms") or {}
    open_platforms = [p for p, item in platforms.items() if item.get("match_confidence") != CONFIRMED]
    cves = cve_ids(advisory.get("cves"))
    if not open_platforms or not cves:
        return found
    gathered: dict[str, dict[str, list[str]]] = {}
    for cve in cves:
        for platform, item in (await source.versions(cve)).items():
            entry = gathered.setdefault(platform, {"affected_versions": [], "models": []})
            _add_unique(entry["affected_versions"], item["affected_versions"])
            _add_unique(entry["models"], item["models"])
    filled = {platform: dict(item) for platform, item in platforms.items()}
    for platform in open_platforms:
        nvd = gathered.get(platform)
        if not nvd:
            continue
        if nvd["affected_versions"]:
            filled[platform].update(affected_versions=nvd["affected_versions"], match_confidence=CONFIRMED)
        elif len(nvd["models"]) == 1:
            filled[platform]["product_match"] = nvd["models"][0]
    confirmed = bool(filled) and all(p["match_confidence"] == CONFIRMED for p in filled.values())
    return {**found, "platforms": filled, "match_confidence": CONFIRMED if confirmed else UNCONFIRMED}
