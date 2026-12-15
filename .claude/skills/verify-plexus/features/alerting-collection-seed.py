"""Seed of alerting-collection.md, through the API as the dev admin: one
webhook notification channel (to a closed loopback port), so Settings >
Notifications can add a routing rule. Run after monitoring-drilldown-seed.py:

    .venv/Scripts/python.exe .claude/skills/verify-plexus/features/alerting-collection-seed.py http://127.0.0.1:<api>

A second run adds a second channel of the same name, which does no harm.
"""

import json
import sys
import urllib.request
from http.cookiejar import CookieJar

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8091"
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def call(method: str, path: str, body: object, token: str = "") -> dict:
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-CSRF-Token", token)
    with _opener.open(request, timeout=60) as response:
        print(response.status, method, path)
        return json.loads(response.read() or b"null")


def main() -> None:
    login = call("POST", "/api/auth/login", {"username": "admin", "password": "netcontrol"})
    channel = {"name": "Journey webhook", "type": "webhook", "webhook_url": "http://127.0.0.1:9/hook"}
    call("POST", "/api/admin/notification-channels", channel, login["csrf_token"])


if __name__ == "__main__":
    main()
