"""Seed of monitoring-drilldown.md, through the API as the dev admin.

Run with the repo .venv Python after a fresh start (16 demo hosts):

    .venv/Scripts/python.exe .claude/skills/verify-plexus/features/monitoring-drilldown-seed.py http://127.0.0.1:<api>

It builds the demo Meraki and Cato sources, a manual certificate on WAN-RTR1
that ends in 5 days, a ping probe on WAN-RTR1 to a documentation address
(it fails: a probe alert on a device), a path test, a service of WAN-RTR1 and
the probe, an uptime SLA target on the WAN Routers group, two access groups
and their users (``reader``: every group, read only; ``wanops``: WAN Routers
only), runs the probe and the path test, polls twice and evaluates the SLA.
Then load monitoring-drilldown.sql (events, IDS events, a rule alert).
A second run on the same database skips or is refused what exists and goes on.
"""

import json
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta
from http.cookiejar import CookieJar

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8091"
PASSWORD = "journey-pass-123"  # gitleaks:allow (an invented password for the journey's test users)
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
_token = ""


def call(method: str, path: str, body: object | None = None) -> tuple[int, object]:
    request = urllib.request.Request(
        BASE + path, data=None if body is None else json.dumps(body).encode(), method=method
    )
    request.add_header("Content-Type", "application/json")
    if _token:
        request.add_header("X-CSRF-Token", _token)
    try:
        with _opener.open(request, timeout=180) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")[:300]


def post(path: str, body: object | None = None) -> object:
    status, answer = call("POST", path, {} if body is None else body)
    print(status, "POST", path)
    return answer


def listed(path: str, name: str) -> bool:
    """True when GET path lists a record of that name (a list, or a dict of one list)."""
    rows = call("GET", path)[1]
    if isinstance(rows, dict):
        rows = next((v for v in rows.values() if isinstance(v, list)), [])
    return any(isinstance(row, dict) and row.get("name") == name for row in rows or [])


def host_id(name: str) -> int:
    for group in call("GET", "/api/inventory")[1]:  # type: ignore[union-attr]
        for host in call("GET", f"/api/inventory/{group['id']}")[1].get("hosts", []):  # type: ignore[union-attr]
            if host["hostname"] == name:
                return int(host["id"])
    raise SystemExit(f"no demo host {name}")


def main() -> None:
    global _token
    status, login = call("POST", "/api/auth/login", {"username": "admin", "password": "netcontrol"})
    if status != 200:
        raise SystemExit(f"sign-in failed: {status} {login}")
    _token = login["csrf_token"]  # type: ignore[index]
    groups = {g["name"]: g["id"] for g in call("GET", "/api/inventory")[1]}  # type: ignore[union-attr]
    wan = groups["WAN Routers"]
    rtr1 = host_id("WAN-RTR1")

    post("/api/sources/sample")
    post("/api/sources/sample?provider=cato")
    ends = (date.today() + timedelta(days=5)).isoformat()
    if not listed("/api/monitoring/certificates", "Journey portal cert"):
        post("/api/monitoring/certificates", {"name": "Journey portal cert", "not_after": ends, "host_id": rtr1})
    post(
        "/api/monitoring/probes",
        {"name": "Journey portal probe", "probe_type": "icmp", "target": "192.0.2.80", "host_id": rtr1},
    )
    post("/api/monitoring/path-tests", {"name": "Journey to DC", "target": "203.0.113.10", "max_hops": 4})
    probes = call("GET", "/api/monitoring/probes")[1]
    probe = next(
        p
        for p in (probes.get("probes", probes) if isinstance(probes, dict) else probes)
        if p["name"] == "Journey portal probe"
    )  # type: ignore[union-attr]
    post(
        "/api/monitoring/services",
        {
            "name": "Journey WAN service",
            "members": [{"member_type": "host", "host_id": rtr1}, {"member_type": "probe", "probe_id": probe["id"]}],
        },
    )
    if not listed("/api/sla/targets", "Journey WAN uptime"):
        post(
            "/api/sla/targets",
            {
                "name": "Journey WAN uptime",
                "metric": "uptime",
                "target_value": 99.9,
                "warning_value": 99,
                "group_id": wan,
                "window_days": 7,
            },
        )
    features = ["dashboard", "monitoring", "inventory", "topology"]
    post(
        "/api/admin/access-groups",
        {
            "name": "Journey readers",
            "feature_keys": features,
            "object_scope": "groups",
            "inventory_scopes": [{"inventory_group_id": g, "can_write": False} for g in groups.values()],
        },
    )
    post(
        "/api/admin/access-groups",
        {
            "name": "Journey WAN team",
            "feature_keys": [*features, "monitoring.write", "inventory.write"],
            "object_scope": "groups",
            "inventory_scopes": [{"inventory_group_id": wan, "can_write": True}],
        },
    )
    access = {g["name"]: g["id"] for g in call("GET", "/api/admin/access-groups")[1]}  # type: ignore[union-attr]
    post("/api/admin/users", {"username": "reader", "password": PASSWORD, "group_ids": [access["Journey readers"]]})
    post("/api/admin/users", {"username": "wanops", "password": PASSWORD, "group_ids": [access["Journey WAN team"]]})

    post(f"/api/monitoring/probes/{probe['id']}/run")
    post(f"/api/monitoring/probes/{probe['id']}/run")
    tests = call("GET", "/api/monitoring/path-tests")[1]
    for test in tests.get("path_tests", []) if isinstance(tests, dict) else []:
        if test["name"] == "Journey to DC":
            post(f"/api/monitoring/path-tests/{test['id']}/run")
    post("/api/monitoring/poll-now")
    post("/api/monitoring/poll-now")
    post("/api/sla/evaluate")


if __name__ == "__main__":
    main()
