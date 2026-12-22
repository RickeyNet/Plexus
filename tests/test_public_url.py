"""The public base URL (``netcontrol/public_url.py``): which values the
check accepts and how it writes them, ``absolute_url``, the stored setting
and ``GET/PUT /api/admin/public-url`` (admin only, 400 with the reason,
audited)."""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol import public_url
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, user_client

URL = "/api/admin/public-url"


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("", ""),
        ("   ", ""),
        ("https://plexus.example.com", "https://plexus.example.com"),
        ("https://plexus.example.com/", "https://plexus.example.com"),
        ("  https://plexus.example.com//  ", "https://plexus.example.com"),
        ("HTTPS://Plexus.Example.COM", "https://plexus.example.com"),
        ("http://plexus.example.com:8080/", "http://plexus.example.com:8080"),
        ("http://192.0.2.10", "http://192.0.2.10"),
        ("https://[2001:db8::10]:8443/", "https://[2001:db8::10]:8443"),
        ("https://xn--plxus-bsa.example.com", "https://xn--plxus-bsa.example.com"),
    ],
)
def test_normalize_accepts_a_site_address(value, stored):
    assert public_url.normalize(value) == stored


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("javascript:alert(1)", "must start with http:// or https://"),
        ("ftp://plexus.example.com", "must start with http:// or https://"),
        ("plexus.example.com", "must start with http:// or https://"),
        ("http:/plexus.example.com", "must start with http:// or https://"),
        ("https://user:secret@plexus.example.com", "user name or password"),
        ("https://user@plexus.example.com", "user name or password"),
        ("https://plexus.example.com/?site=3", "query (?) or a fragment (#)"),
        ("https://plexus.example.com#top", "query (?) or a fragment (#)"),
        ("https://plexus .example.com", "spaces or control characters"),
        ("https://plexus.example.com/\nBcc: x", "spaces or control characters"),
        ("https://plexus.example.com\x00", "spaces or control characters"),
        ("https://plexus.example.com\\@example.net", "backslash"),
        ("https://plexus.example.com/plexus", "without a path"),
        ("https://", "must include a host name"),
        ("https://:8443", "must include a host name"),
        ("https://plexus_1.example.com", "letters, digits, dots and hyphens"),
        ("https://plexüs.example.com", "xn-- form"),
        ("https://<b>.example.com", "letters, digits, dots and hyphens"),
        ("https://plexus.example.com:99999", "not a valid address"),
        ("https://plexus.example.com:0", "invalid port"),
        ("https://[fe80::1%25eth0]", "IPv6 zone"),
        ("https://" + "a" * 250 + ".com", "at most 255 characters"),
        (42, "must be text"),
        (None, "must be text"),
    ],
)
def test_normalize_refuses_with_a_reason(value, reason):
    with pytest.raises(ValueError, match="public base URL") as caught:
        public_url.normalize(value)
    assert reason in str(caught.value)


def test_absolute_url_puts_the_path_under_the_base():
    path = "/network-tools/ap-planner?site=3&floor=7"
    assert public_url.absolute_url("", path) == path
    assert public_url.absolute_url("https://plexus.example.com", path) == (
        "https://plexus.example.com/network-tools/ap-planner?site=3&floor=7"
    )
    assert public_url.absolute_url("https://plexus.example.com/", "network-tools") == (
        "https://plexus.example.com/network-tools"
    )


def test_setting_is_stored_and_a_bad_stored_value_reads_as_unset():
    async def flow() -> tuple[str, str, str, str]:
        unset = await public_url.load_base_url()
        saved = await public_url.save_base_url("https://Plexus.example.com/")
        loaded = await public_url.load_base_url()
        # A value stored by hand (or before a stricter check) that no
        # longer passes is never written into a message.
        await db.set_auth_setting(public_url.SETTING_KEY, {"base_url": "https://u:p@example.com"})
        return unset, saved, loaded, await public_url.load_base_url()

    assert asyncio.run(flow()) == ("", "https://plexus.example.com", "https://plexus.example.com", "")


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def test_route_round_trip_is_admin_only_validated_and_audited(admin):
    assert admin.get(URL).json() == {"base_url": ""}

    saved = admin.put(URL, json={"base_url": "https://plexus.example.com/"})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"base_url": "https://plexus.example.com"}
    assert admin.get(URL).json() == {"base_url": "https://plexus.example.com"}

    bad = admin.put(URL, json={"base_url": "https://user:secret@plexus.example.com"})
    assert bad.status_code == 400
    assert "must not contain a user name or password" in bad.text
    # A refused value leaves the stored one as it was.
    assert admin.get(URL).json() == {"base_url": "https://plexus.example.com"}

    cleared = admin.put(URL, json={"base_url": ""})
    assert cleared.status_code == 200 and cleared.json() == {"base_url": ""}
    assert admin.get(URL).json() == {"base_url": ""}

    events = asyncio.run(db.get_audit_events(limit=50, category="system"))
    details = [e["detail"] for e in events if e["action"] == "public_url.update"]
    assert "base_url=https://plexus.example.com" in details and "base_url=(unset)" in details
    assert len(details) == 2  # the refused value wrote no line

    plain = user_client(admin, "example-url-user")
    assert plain.get(URL).status_code == 403
    assert plain.put(URL, json={"base_url": "https://example.net"}).status_code == 403
    anonymous = TestClient(app_module.app, raise_server_exceptions=False)
    assert anonymous.get(URL).status_code == 401
    assert admin.get(URL).json() == {"base_url": ""}
