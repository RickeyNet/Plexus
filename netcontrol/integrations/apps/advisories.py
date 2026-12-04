"""GitHub repository security advisories of the monitored applications
(docs/app-monitoring.md, docs/software-versions.md).

Home Assistant and Jellyfin publish their security advisories as GitHub
repository security advisories (``home-assistant/core``,
``jellyfin/jellyfin``). ``fetch_repository_advisories`` lists the published
ones of a repository (``GET /repos/{owner}/{repo}/security-advisories``,
https://docs.github.com/en/rest/security-advisories/repository-advisories;
public repositories answer without a token, at GitHub's unauthenticated
rate of 60 requests an hour), through the outbound path
(``outbound_http.send_request``), following the ``Link`` header's ``next``
page on api.github.com only.

``map_advisories`` turns them into software tracker advisories, and only
where that is faithful:

- **Product.** A vulnerability's ``package`` must name a component the
  tracker follows (``REPO_PRODUCTS``): Home Assistant Core, Operating
  System or Supervisor in ``home-assistant/core``; the server in
  ``jellyfin/jellyfin`` (where an advisory without a package name is the
  repository's own product). Companion apps, libraries and actions filed in
  the same repository are skipped.
- **Versions.** ``vulnerable_version_range`` is free text the maintainers
  type. It is mapped only when every comma-separated part is one operator
  (``<``, ``<=``, ``>``, ``>=``, ``=``, or the ``≤`` / ``≥`` signs) and a
  plain dotted number, and the range has an upper bound (an open-ended
  ``>= 10.8.0`` with a patched version would flag the fixed releases). A
  plain patched version that the mapped range would still match is a
  contradiction: skipped too. Anything else (``2025.02 to 2026.01``,
  ``<= 12.0-RC5``, ``2025.1.4<``) is skipped and counted, never
  approximated; such an advisory stays "manual / import".

The result is one advisory per GHSA id and platform (the id itself for the
application, ``<ghsa>:os`` / ``<ghsa>:supervisor`` for the other
components), source ``github-ghsa``.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from netcontrol.integrations.apps import APPS
from netcontrol.integrations.software.versions import normalize_severity, version_matches
from netcontrol.routes import outbound_http

ADVISORY_SOURCE = "github-ghsa"
API_BASE = "https://api.github.com"
PER_PAGE = 100
MAX_PAGES = 10
PAGE_MAX_BYTES = 8 * 1024 * 1024
TIMEOUT_SECONDS = 20.0

# Repository -> {normalized package name (or ecosystem when the name is
# empty) -> (platform, advisory id suffix)}.
REPO_PRODUCTS: dict[str, dict[str, tuple[str, str]]] = {
    "home-assistant/core": {
        "home assistant core": ("home-assistant", ""),
        "homeassistant": ("home-assistant", ""),
        "home assistant": ("home-assistant", ""),
        "home assistant operating system": ("home-assistant-os", "os"),
        "home assistant os": ("home-assistant-os", "os"),
        "home assistant supervisor": ("home-assistant-supervisor", "supervisor"),
    },
    "jellyfin/jellyfin": {
        "": ("jellyfin", ""),
        "jellyfin": ("jellyfin", ""),
        "jellyfin server": ("jellyfin", ""),
    },
}

_CONSTRAINT_RE = re.compile(r"^(<=|>=|==|=|<|>|≤|≥)?\s*v?(\d+(?:\.\d+)*)$")
_OPERATOR = {"≤": "<=", "≥": ">=", "=": "==", "": "=="}
_PLAIN_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")
_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class GithubAdvisoryError(RuntimeError):
    """A repository's advisories could not be listed; the message is safe
    to show."""


def repositories() -> list[str]:
    """The repositories of the registered applications."""
    return sorted({app.advisory_repo for app in APPS.values() if app.advisory_repo in REPO_PRODUCTS})


def map_range(text: Any) -> str | None:
    """A ``vulnerable_version_range`` as a tracker version specification
    (``version_matches`` grammar), or ``None`` when it cannot be mapped
    faithfully (see the module text)."""
    if not isinstance(text, str) or not text.strip():
        return None
    parts = [part.strip() for part in text.split(",")]
    out: list[str] = []
    bounded = False
    for part in parts:
        match = _CONSTRAINT_RE.match(part)
        if not match:
            return None
        op = _OPERATOR.get(match.group(1) or "", match.group(1) or "")
        if op in ("<", "<=", "=="):
            bounded = True
        out.append(f"{op}{match.group(2)}")
    return ",".join(out) if bounded else None


def _patched(text: Any) -> list[str]:
    """The plain versions of ``patched_versions`` (others are ignored)."""
    if not isinstance(text, str):
        return []
    found = []
    for part in text.split(","):
        match = _PLAIN_VERSION_RE.match(part.strip())
        if match:
            found.append(match.group(1))
    return found


def _product(repo: str, package: Any) -> tuple[str, str] | None:
    package = package if isinstance(package, dict) else {}
    name = " ".join(str(package.get("name") or "").lower().split())
    ecosystem = " ".join(str(package.get("ecosystem") or "").lower().split())
    products = REPO_PRODUCTS.get(repo, {})
    if name:
        return products.get(name)
    # No package name: the ecosystem field sometimes holds the product
    # ("home assistant core"); empty means the repository's own product,
    # which only a repository listing "" accepts.
    return products.get(ecosystem) if ecosystem not in ("", "other") else products.get("")


def _score(advisory: dict) -> float | None:
    for source in (
        ((advisory.get("cvss_severities") or {}).get("cvss_v3") or {}),
        ((advisory.get("cvss_severities") or {}).get("cvss_v4") or {}),
        advisory.get("cvss") or {},
    ):
        score = source.get("score") if isinstance(source, dict) else None
        if isinstance(score, (int, float)) and not isinstance(score, bool) and 0 <= score <= 10:
            return float(score)
    return None


def _cves(advisory: dict) -> list[str]:
    found: list[str] = []
    for value in [advisory.get("cve_id")] + [
        i.get("value") for i in advisory.get("identifiers") or [] if isinstance(i, dict) and i.get("type") == "CVE"
    ]:
        text = str(value or "").strip().upper()
        if re.fullmatch(r"CVE-\d{4}-\d{4,}", text) and text not in found:
            found.append(text)
    return found


def map_advisories(repo: str, advisories: list[Any]) -> tuple[list[dict[str, Any]], int]:
    """``(tracker advisories, vulnerabilities skipped)`` of one
    repository's published advisories (withdrawn ones and other states give
    nothing: they are withdrawn from the tracker by the caller)."""
    out: dict[str, dict[str, Any]] = {}
    skipped = 0
    for advisory in advisories:
        if not isinstance(advisory, dict):
            continue
        ghsa = str(advisory.get("ghsa_id") or "").strip()
        if not re.fullmatch(r"GHSA(-[0-9a-z]{4}){3}", ghsa):
            continue
        if advisory.get("state") != "published" or advisory.get("withdrawn_at"):
            continue
        for vulnerability in advisory.get("vulnerabilities") or []:
            if not isinstance(vulnerability, dict):
                continue
            product = _product(repo, vulnerability.get("package"))
            if product is None:
                continue  # not a component the tracker follows
            spec = map_range(vulnerability.get("vulnerable_version_range"))
            fixed = _patched(vulnerability.get("patched_versions"))
            if spec is None or any(version_matches(v, spec) for v in fixed):
                skipped += 1
                continue
            platform, suffix = product
            advisory_id = f"{ghsa}:{suffix}" if suffix else ghsa
            entry = out.get(advisory_id)
            if entry is None:
                url = str(advisory.get("html_url") or "")
                severity = advisory.get("severity")
                entry = out[advisory_id] = {
                    "advisory_id": advisory_id,
                    "source": ADVISORY_SOURCE,
                    "title": " ".join(str(advisory.get("summary") or ghsa).split())[:300],
                    "severity": normalize_severity(severity),
                    # GitHub's severity is the vendor's: CVE enrichment keeps it.
                    "severity_source": "vendor" if severity else "default",
                    "cvss": _score(advisory),
                    "platform": platform,
                    "product_match": "",
                    "affected_versions": [],
                    "fixed_versions": [],
                    "cves": _cves(advisory),
                    "url": url if url.startswith("https://github.com/") else "",
                    "published": str(advisory.get("published_at") or "")[:10],
                    "summary": "",
                }
            if spec not in entry["affected_versions"]:
                entry["affected_versions"].append(spec)
            entry["fixed_versions"].extend(v for v in fixed if v not in entry["fixed_versions"])
    return list(out.values()), skipped


def _next_page(response: httpx.Response) -> str:
    match = _NEXT_RE.search(response.headers.get("link") or "")
    url = match.group(1) if match else ""
    return url if url.startswith(API_BASE + "/") else ""


async def fetch_repository_advisories(
    repo: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[dict[str, Any]]:
    """Every published security advisory of ``repo``. Raises
    ``GithubAdvisoryError``."""
    url = f"{API_BASE}/repos/{repo}/security-advisories?state=published&per_page={PER_PAGE}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Plexus",
    }
    found: list[dict[str, Any]] = []
    for _page in range(MAX_PAGES):
        try:
            response = await outbound_http.send_request(
                "GET",
                url,
                headers=headers,
                timeout_s=TIMEOUT_SECONDS,
                transport=transport,
                max_bytes=PAGE_MAX_BYTES,
            )
        except outbound_http.OutboundRequestError as exc:
            raise GithubAdvisoryError(f"{repo}: refused by the outbound address guard") from exc
        except httpx.HTTPError as exc:
            raise GithubAdvisoryError(f"{repo}: GitHub did not answer ({type(exc).__name__})") from exc
        if response.status_code in (403, 429):
            raise GithubAdvisoryError(
                f"{repo}: GitHub refused the request (HTTP {response.status_code}); "
                "without a token GitHub allows 60 requests an hour"
            )
        if response.status_code != 200:
            raise GithubAdvisoryError(f"{repo}: GitHub answered HTTP {response.status_code}")
        try:
            page = response.json()
        except ValueError as exc:
            raise GithubAdvisoryError(f"{repo}: the answer is not JSON") from exc
        if not isinstance(page, list):
            raise GithubAdvisoryError(f"{repo}: the answer is not a list of advisories")
        found.extend(item for item in page if isinstance(item, dict))
        url = _next_page(response)
        if not url:
            break
    return found


def platforms_of(repo: str) -> set[str]:
    return {platform for platform, _suffix in REPO_PRODUCTS.get(repo, {}).values()}
