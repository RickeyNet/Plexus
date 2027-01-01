"""F5 BIG-IP collection: the iControl REST client and the collector.

No network: a fake device (``_FakeBigIp``) answers over
``httpx.MockTransport`` from the invented data in
``netcontrol.integrations.bigip.sample``: a token sign-in, collections paged
with ``$top`` / ``$skip`` and a ``nextLink`` that names ``localhost``, and
status answers nested the way the vendor documents.

Covered:
  * the full read: devices, high availability, virtual servers, pools and
    pool members, keyed by full path, with only allow-listed properties
  * paging: every page is read, also short pages; the host of ``nextLink``
    is replaced; a link out of the read-only API is refused; a count that
    changes restarts the collection once, then fails it
  * an expired session: one new sign-in, the request sent again; a device
    that refuses every token cannot use up the token budget
  * a rate limit: ``Retry-After`` is obeyed; one that does not lift ends
    the pass and keeps what was read
  * a missing right: that part only, not retried, ``None`` and not empty
  * a partial failure: a failed part does not lose the others
  * the certificate check, redirects, refused credentials, the token
    budget refusal, an old release, and that only read calls can be sent
"""

from __future__ import annotations

import inspect
import ipaddress
import json
import re
import ssl
from typing import Any

import httpx
import pytest
from netcontrol.integrations.bigip import client as client_module, collector as collector_module, sample
from netcontrol.integrations.bigip.client import (
    KIND_BUSY,
    KIND_CERTIFICATE,
    KIND_CREDENTIALS,
    KIND_FORBIDDEN,
    KIND_INCOMPLETE,
    KIND_NOT_READ_ONLY,
    KIND_RATE_LIMITED,
    KIND_REDIRECT,
    KIND_SIGN_IN_LIMIT,
    KIND_TOKEN_LIMIT,
    LOGIN_PATH,
    MAX_SIGN_INS,
    TOKEN_HEADER,
    TOKEN_PATH,
    BigIpApiError,
    BigIpClient,
    check_call,
    token_lifetime,
    usable_seconds,
    validate_base_url,
)
from netcontrol.integrations.bigip.collector import SECTIONS, collect_bigip, entry_key, statistics_tree

# Properties a device can send that must never be kept.
_SECRET_MARK = "MUST-NOT-BE-KEPT"


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"code": status, "message": message, "errorStack": []})


class _FakeBigIp:
    """A BIG-IP that answers from the sample data."""

    def __init__(self) -> None:
        self.collections = sample.collections()
        self.statistics = sample.statistics()
        for device in self.collections[sample.DEVICE_PATH]:
            device["key"] = _SECRET_MARK
            device["cert"] = _SECRET_MARK
        self.tokens: set[str] = set()
        self.issued = 0
        self.deleted: list[str] = []
        self.requests: list[httpx.Request] = []
        # Answers served first for a path, in order.
        self.script: dict[str, list[httpx.Response]] = {}
        self.refused: set[str] = set()
        self.missing: set[str] = set()
        # Forget every token once, after this many reads.
        self.expire_after_reads: int | None = None
        self.reject_every_token = False
        self.reads = 0
        # The most items a page holds, whatever ``$top`` asks (0: as asked).
        self.max_page = 0
        # ``totalItems`` to claim for a path, one per page request.
        self.totals: dict[str, list[int]] = {}

    def paths(self, method: str = "GET") -> list[str]:
        return [request.url.path for request in self.requests if request.method == method]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path == LOGIN_PATH:
            wanted = {
                "username": sample.SAMPLE_USERNAME,
                "password": sample.SAMPLE_PASSWORD,
                "loginProviderName": "tmos",
            }
            if json.loads(request.content) != wanted:
                return _error(401, "Authentication failed.")
            self.issued += 1
            token = f"TOKEN-{self.issued}"
            self.tokens.add(token)
            return httpx.Response(
                200,
                json={
                    "username": sample.SAMPLE_USERNAME,
                    "token": {"token": token, "timeout": 1200, "expirationMicros": 4102444800000000},
                },
            )
        if self.reject_every_token or request.headers.get(TOKEN_HEADER, "") not in self.tokens:
            return _error(401, "X-F5-Auth-Token does not exist.")
        if request.method == "DELETE" and path.startswith(TOKEN_PATH):
            gone = path[len(TOKEN_PATH) :]
            self.tokens.discard(gone)
            self.deleted.append(gone)
            return httpx.Response(200, json={})
        if request.method != "GET":
            return _error(405, "Method not allowed.")
        self.reads += 1
        if self.expire_after_reads is not None and self.reads > self.expire_after_reads:
            self.expire_after_reads = None
            self.tokens.clear()
            return _error(401, "X-F5-Auth-Token does not exist.")
        if self.script.get(path):
            return self.script[path].pop(0)
        if path in self.refused:
            return _error(403, "Authorization failed: no access to this resource.")
        if path in self.missing:
            return _error(404, "Object not found.")
        if path in self.statistics:
            return httpx.Response(200, json=self.statistics[path])
        if path in self.collections:
            return self._page(request, path)
        return _error(404, "Object not found.")

    def _page(self, request: httpx.Request, path: str) -> httpx.Response:
        params = request.url.params
        top = int(params["$top"])
        skip = int(params.get("$skip", "0"))
        items = self.collections[path]
        size = min(top, self.max_page) if self.max_page else top
        page = items[skip : skip + size]
        total = self.totals[path].pop(0) if self.totals.get(path) else len(items)
        body: dict[str, Any] = {
            "kind": "tm:collectionstate",
            "items": page,
            "totalItems": total,
            "startIndex": skip,
            "currentItemCount": len(page),
            "itemsPerPage": top,
        }
        following = skip + len(page)
        if following < len(items):
            expand = "&expandSubcollections=true" if params.get("expandSubcollections") else ""
            body["nextLink"] = f"https://localhost{path}?$top={top}&$skip={following}{expand}&ver=17.1.1"
        return httpx.Response(200, json=body)


def _client(fake: _FakeBigIp, **options: Any) -> BigIpClient:
    return BigIpClient(
        sample.BIGIP_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        requests_per_second=1000,
        transport=httpx.MockTransport(fake.handler),
        **options,
    )


async def _collect(fake: _FakeBigIp, **options: Any) -> dict[str, Any]:
    client = _client(fake)
    try:
        return await collect_bigip(client, **options)
    finally:
        await client.close()


def _by_path(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(item["fullPath"]): item for item in items}


@pytest.fixture
def delays(monkeypatch) -> list[float]:
    """The waits the client asked for, none of them slept."""
    asked: list[float] = []

    async def _no_sleep(delay: float) -> None:
        asked.append(delay)

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)
    return asked


# ── The full read ────────────────────────────────────────────────────────────


async def test_a_pass_reads_devices_high_availability_virtual_servers_pools_and_members():
    fake = _FakeBigIp()
    phases: list[str] = []
    raw = await _collect(fake, progress=phases.append)

    assert raw["complete"] is True and raw["errors"] == []
    assert set(raw["sections"]) == set(SECTIONS)
    assert all(section["complete"] and section["attempted_at"] for section in raw["sections"].values())
    assert {name: section["items"] for name, section in raw["sections"].items()} == {
        "devices": 2,
        "high_availability": 4,
        "virtual_servers": 5,
        "pools": 3,
    }
    assert phases[0] == "big-ip devices" and "big-ip pools and members" in phases

    # The device that answered, with its version, read before anything else.
    assert raw["source"]["fullPath"] == sample.DEVICE_A
    assert raw["source"]["version"] == sample.SAMPLE_VERSION
    assert fake.paths()[0] == sample.DEVICE_PATH
    assert sample.VOLUME_PATH not in fake.paths()
    devices = _by_path(raw["devices"])
    assert devices[sample.DEVICE_B]["failoverState"] == "standby"

    groups = _by_path(raw["device_groups"])
    assert [device["fullPath"] for device in groups[sample.FAILOVER_GROUP]["devices"]] == [
        sample.DEVICE_A,
        sample.DEVICE_B,
    ]
    assert sample.TRAFFIC_GROUP in _by_path(raw["traffic_groups"])
    assert raw["sync_status"]["0"]["fields"]["status"] == "In Sync"
    assert raw["failover_status"]["0"]["fields"]["status"] == "ACTIVE"
    assert len(raw["traffic_group_status"]) == 2

    virtuals = _by_path(raw["virtual_servers"])
    assert virtuals[sample.VS_SHOP]["pool"] == sample.POOL_SHOP_WEB
    assert virtuals[sample.VS_SHOP]["sourceAddressTranslation"] == {"type": "automap"}
    assert virtuals[sample.VS_SHOP]["profiles"] == [
        {"name": "tcp", "partition": "Common", "fullPath": "/Common/tcp", "context": "all"}
    ]
    assert virtuals[sample.VS_PARKED]["disabled"] is True
    assert raw["virtual_server_status"][sample.VS_API]["fields"]["status.availabilityState"] == "offline"

    # Two partitions hold a pool named "web": both are kept, by full path.
    pools = _by_path(raw["pools"])
    assert set(pools) == {sample.POOL_COMMON_WEB, sample.POOL_SHOP_WEB, sample.POOL_API}
    assert [member["name"] for member in pools[sample.POOL_SHOP_WEB]["members"]] == [
        "198.51.100.21:8080",
        "198.51.100.22:8080",
        "198.51.100.23:8080",
    ]
    assert pools[sample.POOL_SHOP_WEB]["members"][2]["session"] == "user-disabled"
    shop = raw["pool_status"][sample.POOL_SHOP_WEB]
    assert shop["fields"]["memberCnt"] == 3
    members = shop["children"]["members"]["children"]
    assert members["/Common/198.51.100.22:8080"]["fields"]["monitorStatus"] == "down"
    assert len(raw["pool_status"][sample.POOL_COMMON_WEB]["children"]["members"]["children"]) == 2


async def test_only_allow_listed_properties_are_kept():
    fake = _FakeBigIp()
    raw = await _collect(fake)

    kept = json.dumps({key: raw[key] for key in ("source", "devices", "device_groups", "virtual_servers", "pools")})
    assert _SECRET_MARK not in kept
    for dropped in ('"kind"', '"selfLink"', '"generation"', '"key"', '"cert"', "Reference"):
        assert dropped not in kept
    # The device collection, which can carry a key, is also asked by field.
    request = next(r for r in fake.requests if r.url.path == sample.DEVICE_PATH)
    selected = request.url.params["$select"].split(",")
    assert "chassisId" in selected and "key" not in selected and "cert" not in selected


async def test_ssl_profiles_keep_only_certificate_references_even_on_later_pages():
    fake = _FakeBigIp()
    fake.max_page = 1
    fake.collections[sample.CLIENT_SSL_PATH][1]["certKeyChain"][0]["key"] = _SECRET_MARK
    fake.collections[sample.SERVER_SSL_PATH][0]["passphrase"] = _SECRET_MARK
    async with _client(fake) as client:
        extras = await collector_module.collect_extras(client)
    assert _SECRET_MARK not in json.dumps(extras)
    profiles = _by_path(extras["certificates"]["client_ssl_profiles"])
    assert profiles[sample.PROFILE_WWW]["certKeyChain"] == [
        {"name": "www", "cert": sample.CERT_WWW, "chain": sample.CERT_CHAIN}
    ]
    assert profiles[sample.PROFILE_API]["defaultsFrom"] == sample.PROFILE_WWW
    assert not fake.tokens


async def test_only_read_calls_are_sent_and_the_token_is_given_back():
    fake = _FakeBigIp()
    raw = await _collect(fake)

    assert raw["complete"] is True
    assert {request.url.host for request in fake.requests} == {"bigip-a.example.com"}
    assert fake.paths("POST") == [LOGIN_PATH]
    assert all(path.startswith("/mgmt/tm/") for path in fake.paths("GET"))
    assert {request.method for request in fake.requests} == {"POST", "GET", "DELETE"}
    # One sign-in, its token on every read, no basic authentication, and the
    # password nowhere but in the sign-in body.
    assert fake.issued == 1 and raw["stats"]["logins"] == 1
    for request in fake.requests:
        assert "authorization" not in request.headers
        if request.method == "GET":
            assert request.headers[TOKEN_HEADER] == "TOKEN-1"
            assert "$top" in request.url.params
        if request.method != "POST":
            assert sample.SAMPLE_PASSWORD.encode() not in request.content
    # Closing deleted the token on the device.
    assert fake.deleted == ["TOKEN-1"] and fake.tokens == set()


def test_check_call_refuses_everything_but_the_read_calls():
    check_call("GET", "/mgmt/tm/ltm/pool")
    check_call("GET", "/mgmt/tm/ltm/pool/~Shop~web/members/stats")
    check_call("POST", LOGIN_PATH)
    check_call("DELETE", TOKEN_PATH + "TOKEN-1")
    refused = [
        ("POST", "/mgmt/tm/ltm/pool"),
        ("PATCH", "/mgmt/tm/ltm/pool/~Shop~web"),
        ("PUT", "/mgmt/tm/ltm/pool/~Shop~web"),
        ("DELETE", "/mgmt/tm/ltm/pool/~Shop~web"),
        ("DELETE", TOKEN_PATH),
        ("GET", "/mgmt/tm/util/bash"),
        ("POST", "/mgmt/tm/util/bash"),
        ("GET", "/mgmt/tm/auth/user"),
        ("GET", "/mgmt/shared/authz/tokens"),
        ("GET", "/mgmt/tm/ltm/../../shared/authz/tokens"),
        ("GET", "/mgmt/tm/ltm/pool?x=1"),
    ]
    for method, path in refused:
        with pytest.raises(BigIpApiError) as excinfo:
            check_call(method, path)
        assert excinfo.value.kind == KIND_NOT_READ_ONLY


async def test_a_call_that_is_not_a_read_is_never_sent():
    fake = _FakeBigIp()
    client = _client(fake)
    with pytest.raises(BigIpApiError) as excinfo:
        await client.get_collection("/mgmt/tm/util/bash")
    await client.close()
    assert excinfo.value.kind == KIND_NOT_READ_ONLY
    assert fake.requests == []


# ── Paging ───────────────────────────────────────────────────────────────────


async def test_every_page_is_read_and_the_next_link_host_is_replaced():
    fake = _FakeBigIp()
    raw = await _collect(fake, page_size=2)

    assert raw["complete"] is True
    assert len(raw["virtual_servers"]) == 5 and len(raw["pools"]) == 3 and len(raw["devices"]) == 2
    assert raw["parts"]["virtual_servers"]["pages"] == 3
    assert raw["parts"]["pools"]["pages"] == 2
    # ``nextLink`` names localhost: every request still went to the source.
    assert {request.url.host for request in fake.requests} == {"bigip-a.example.com"}
    skips = [r.url.params.get("$skip") for r in fake.requests if r.url.path == sample.VIRTUAL_PATH]
    assert skips == [None, "2", "4"]
    # The expansion asked for on the first page is kept on the next ones.
    assert all(
        r.url.params.get("expandSubcollections") == "true" for r in fake.requests if r.url.path == sample.POOL_PATH
    )


async def test_a_short_page_is_not_taken_for_the_last_one():
    fake = _FakeBigIp()
    fake.max_page = 1
    raw = await _collect(fake, page_size=50)

    assert raw["complete"] is True
    assert len(raw["virtual_servers"]) == 5 and raw["parts"]["virtual_servers"]["pages"] == 5
    assert len(raw["pools"]) == 3


async def test_a_count_that_changes_between_pages_starts_the_collection_again_once():
    fake = _FakeBigIp()
    # The first reading sees the count move from 5 to 6; the second is steady.
    fake.totals[sample.VIRTUAL_PATH] = [5, 6]
    raw = await _collect(fake, page_size=2)

    assert raw["complete"] is True
    assert len(raw["virtual_servers"]) == 5
    skips = [r.url.params.get("$skip") for r in fake.requests if r.url.path == sample.VIRTUAL_PATH]
    assert skips == [None, "2", None, "2", "4"]


async def test_a_collection_that_keeps_changing_is_not_kept_and_the_rest_is():
    fake = _FakeBigIp()
    # Both readings end with fewer items than the device says there are.
    fake.totals[sample.VIRTUAL_PATH] = [9] * 6
    raw = await _collect(fake, page_size=2)

    assert raw["complete"] is False
    assert raw["virtual_servers"] is None
    part = raw["parts"]["virtual_servers"]
    assert part["complete"] is False and part["reason"] == KIND_INCOMPLETE
    assert raw["sections"]["virtual_servers"]["complete"] is False
    assert len([path for path in fake.paths() if path == sample.VIRTUAL_PATH]) == 6
    # The other parts were still read.
    assert raw["virtual_server_status"] is not None
    assert len(raw["pools"]) == 3 and raw["sections"]["pools"]["complete"] is True
    assert raw["sections"]["devices"]["complete"] is True


@pytest.mark.parametrize(
    "link",
    [
        "https://localhost/mgmt/shared/authz/tokens?$top=2&$skip=2",
        "https://localhost/mgmt/tm/util/bash?$top=2&$skip=2",
        "https://localhost/mgmt/tm/ltm/../../shared/authz/tokens",
        "http://localhost/mgmt/tm/ltm/pool?$top=2&$skip=2",
        "https://someone:secret@localhost/mgmt/tm/ltm/pool?$top=2&$skip=2",
    ],
)
async def test_a_next_link_out_of_the_read_only_api_fails_the_read(link):
    fake = _FakeBigIp()
    items = fake.collections[sample.POOL_PATH]
    fake.script[sample.POOL_PATH] = [httpx.Response(200, json={"items": items[:2], "totalItems": 3, "nextLink": link})]
    raw = await _collect(fake, page_size=2)

    assert raw["pools"] is None
    assert "outside its read-only API" in raw["parts"]["pools"]["error"]
    # Nothing was asked of the named page, and the pass went on.
    assert fake.paths().count(sample.POOL_PATH) == 1
    assert not any("authz" in path or "util" in path for path in fake.paths())
    assert raw["pool_status"] is not None


# ── An expired session ───────────────────────────────────────────────────────


async def test_an_expired_session_signs_in_once_more_and_repeats_the_request():
    fake = _FakeBigIp()
    fake.expire_after_reads = 4
    raw = await _collect(fake)

    assert raw["complete"] is True and raw["errors"] == []
    assert fake.issued == 2
    assert raw["stats"]["logins"] == 2 and raw["stats"]["relogins"] == 1
    # The refused read was sent again with the new token, and nothing is lost.
    refused = fake.paths()[4]
    assert fake.paths().count(refused) == 2
    assert len(raw["virtual_servers"]) == 5 and len(raw["pools"]) == 3
    tokens = [r.headers[TOKEN_HEADER] for r in fake.requests if r.method == "GET"]
    assert tokens[:5] == ["TOKEN-1"] * 5 and set(tokens[5:]) == {"TOKEN-2"}


async def test_a_device_that_refuses_every_token_cannot_use_up_the_token_budget():
    fake = _FakeBigIp()
    fake.reject_every_token = True
    raw = await _collect(fake)

    assert raw["complete"] is False
    assert fake.issued == MAX_SIGN_INS
    assert any(part["reason"] == KIND_SIGN_IN_LIMIT for part in raw["parts"].values())
    # The pass ended there: the later parts were not asked.
    assert raw["parts"]["pools"]["reason"] == "not_read"
    assert raw["parts"]["pools"]["error"].startswith("not read: ")
    assert sample.POOL_PATH not in fake.paths()
    assert all(raw[key] is None for key in ("devices", "virtual_servers", "pools"))


async def test_a_token_near_its_end_is_given_back_and_replaced():
    fake = _FakeBigIp()
    client = _client(fake)
    now = [1000.0]
    client._clock = lambda: now[0]
    await client.get_collection(sample.DEVICE_PATH)
    # The device gave the token 1200 seconds; it is replaced a minute early.
    now[0] += 1200 - 61
    await client.get_collection(sample.DEVICE_PATH)
    assert fake.issued == 1
    now[0] += 2
    await client.get_collection(sample.DEVICE_PATH)
    assert fake.issued == 2 and fake.deleted == ["TOKEN-1"]
    await client.close()
    assert fake.deleted == ["TOKEN-1", "TOKEN-2"]


def test_the_token_lifetime_is_read_from_the_sign_in_answer():
    assert token_lifetime({"timeout": 1200, "expirationMicros": 1}, 0.0) == 1200
    assert token_lifetime({"expirationMicros": 2_000_000_000}, 1400.0) == 600
    # A time already past on our clock says nothing: only a 401 ends the token.
    assert token_lifetime({"expirationMicros": 2_000_000_000}, 5000.0) is None
    assert token_lifetime({}, 0.0) is None
    assert usable_seconds(1200) == 1140
    # A short lifetime never makes every request sign in.
    assert usable_seconds(40) == 20


# ── A rate limit ─────────────────────────────────────────────────────────────


async def test_a_rate_limit_is_waited_out_as_the_device_asks(delays):
    fake = _FakeBigIp()
    fake.script[sample.VIRTUAL_PATH] = [httpx.Response(429, headers={"Retry-After": "7"}, json={"code": 429})]
    raw = await _collect(fake)

    assert raw["complete"] is True and len(raw["virtual_servers"]) == 5
    assert 7.0 in delays
    assert raw["stats"]["rate_limited"] == 1 and raw["stats"]["retries"] == 1
    assert fake.paths().count(sample.VIRTUAL_PATH) == 2


async def test_a_rate_limit_that_does_not_lift_ends_the_pass_and_keeps_what_was_read(delays):
    fake = _FakeBigIp()
    fake.script[sample.VIRTUAL_PATH] = [httpx.Response(429, json={"code": 429}) for _ in range(5)]
    raw = await _collect(fake)

    assert raw["complete"] is False
    part = raw["parts"]["virtual_servers"]
    assert part["reason"] == KIND_RATE_LIMITED and "HTTP 429" in part["error"]
    # Three tries, then nothing more is asked of a device that said to slow down.
    assert fake.paths().count(sample.VIRTUAL_PATH) == 3
    assert fake.paths()[-1] == sample.VIRTUAL_PATH
    assert raw["parts"]["pools"]["reason"] == "not_read" and raw["pools"] is None
    # What was read before is kept.
    assert len(raw["devices"]) == 2 and raw["sections"]["high_availability"]["complete"] is True
    assert [delay for delay in delays if delay >= 1.0] == [2.0, 4.0]


# ── A missing right ──────────────────────────────────────────────────────────


async def test_a_missing_right_fails_its_part_only_and_is_not_retried(delays):
    fake = _FakeBigIp()
    fake.refused = {sample.FAILOVER_STATUS_PATH, sample.POOL_PATH}
    raw = await _collect(fake)

    assert raw["complete"] is False
    for key in ("failover_status", "pools"):
        part = raw["parts"][key]
        assert part["complete"] is False and part["reason"] == KIND_FORBIDDEN
        assert "lacks the right" in part["error"] and "HTTP 403" in part["error"]
        assert "Authorization failed" in part["error"]
        # Not read is not the same as empty.
        assert raw[key] is None
    assert fake.paths().count(sample.POOL_PATH) == 1
    assert fake.paths().count(sample.FAILOVER_STATUS_PATH) == 1
    assert raw["stats"]["retries"] == 0 and fake.issued == 1
    # Everything the account may read was read.
    assert raw["sync_status"] is not None and len(raw["device_groups"]) == 2
    assert len(raw["virtual_servers"]) == 5 and raw["sections"]["virtual_servers"]["complete"] is True
    assert raw["pool_status"] is not None
    assert raw["sections"]["pools"]["complete"] is False
    assert raw["sections"]["high_availability"]["complete"] is False
    assert len(raw["errors"]) == 2


async def test_a_right_refused_with_401_costs_one_sign_in_and_fails_its_part_only():
    fake = _FakeBigIp()
    fake.script[sample.SYNC_STATUS_PATH] = [
        _error(401, "Authorization failed: user may not read this.") for _ in range(2)
    ]
    raw = await _collect(fake)

    assert raw["parts"]["sync_status"]["reason"] == KIND_FORBIDDEN and raw["sync_status"] is None
    assert fake.issued == 2
    assert len(raw["pools"]) == 3 and raw["sections"]["pools"]["complete"] is True


# ── A partial failure ────────────────────────────────────────────────────────


async def test_a_failed_part_does_not_lose_the_others(delays):
    fake = _FakeBigIp()
    fake.script[sample.VIRTUAL_STATUS_PATH] = [_error(500, "java.net.SocketTimeoutException") for _ in range(3)]
    fake.script[sample.TRAFFIC_GROUP_PATH] = [_error(503, "Service unavailable")]
    raw = await _collect(fake)

    assert raw["complete"] is False
    part = raw["parts"]["virtual_server_status"]
    assert part["reason"] == KIND_BUSY and "HTTP 500" in part["error"]
    assert raw["virtual_server_status"] is None
    assert fake.paths().count(sample.VIRTUAL_STATUS_PATH) == 3
    # The configuration of the same section, and every other part, is kept.
    assert len(raw["virtual_servers"]) == 5
    assert raw["sections"]["virtual_servers"]["complete"] is False
    assert "virtual server status" in raw["sections"]["virtual_servers"]["error"]
    # A failure that passed on a second try loses nothing.
    assert len(raw["traffic_groups"]) == 2 and raw["sections"]["high_availability"]["complete"] is True
    assert len(raw["pools"]) == 3 and raw["sections"]["pools"]["complete"] is True
    assert raw["errors"] == [f"virtual server status: {part['error']}"]


async def test_a_page_that_fails_loses_its_collection_not_the_pass(delays):
    fake = _FakeBigIp()
    first = fake.collections[sample.POOL_PATH][:2]
    fake.script[sample.POOL_PATH] = [
        httpx.Response(
            200,
            json={"items": first, "totalItems": 3, "nextLink": f"https://localhost{sample.POOL_PATH}?$top=2&$skip=2"},
        ),
        *[_error(502, "Bad gateway") for _ in range(3)],
    ]
    raw = await _collect(fake, page_size=2)

    # Two of three pools were received: none of them is kept.
    assert raw["pools"] is None and raw["parts"]["pools"]["items"] == 0
    assert raw["parts"]["pools"]["reason"] == KIND_BUSY
    assert raw["pool_status"] is not None and len(raw["virtual_servers"]) == 5


async def test_a_status_path_the_release_does_not_have_falls_back_to_the_other_one():
    fake = _FakeBigIp()
    other = "/mgmt/tm/ltm/pool/stats"
    fake.statistics[other] = fake.statistics.pop(sample.POOL_STATUS_PATH)
    raw = await _collect(fake)

    assert raw["complete"] is True
    assert sample.POOL_SHOP_WEB in raw["pool_status"]
    assert fake.paths()[-2:] == [sample.POOL_STATUS_PATH, other]


async def test_a_call_the_release_does_not_have_fails_its_part_only():
    fake = _FakeBigIp()
    del fake.statistics[sample.FAILOVER_STATUS_PATH]
    raw = await _collect(fake)

    assert raw["parts"]["failover_status"]["reason"] == "not_found" and raw["failover_status"] is None
    assert len(raw["pools"]) == 3


# ── The version ──────────────────────────────────────────────────────────────


async def test_the_version_comes_from_the_software_volumes_when_the_device_entry_has_none():
    fake = _FakeBigIp()
    for device in fake.collections[sample.DEVICE_PATH]:
        del device["version"]
    raw = await _collect(fake)

    assert raw["complete"] is True
    assert raw["source"]["version"] == sample.SAMPLE_VERSION
    assert fake.paths()[:2] == [sample.DEVICE_PATH, sample.VOLUME_PATH]
    assert raw["software_volumes"][0] == {
        "name": "HD1.1",
        "active": True,
        "product": "BIG-IP",
        "version": sample.SAMPLE_VERSION,
        "build": "0.0.6",
        "basebuild": "0.0.6",
        "status": "complete",
    }


async def test_a_release_older_than_the_oldest_supported_is_not_read():
    fake = _FakeBigIp()
    for device in fake.collections[sample.DEVICE_PATH]:
        device["version"] = "12.1.6"
    raw = await _collect(fake)

    assert raw["complete"] is False
    assert fake.paths() == [sample.DEVICE_PATH]
    assert "older than 13.1" in raw["errors"][0]
    assert raw["parts"]["pools"]["reason"] == "not_read" and raw["pools"] is None
    assert len(raw["devices"]) == 2


# ── Trust and sign-in ────────────────────────────────────────────────────────


async def test_an_untrusted_certificate_stops_before_the_password_is_sent(delays):
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ConnectError("TLS handshake failed") from ssl.SSLCertVerificationError(
            1, "certificate verify failed: self-signed certificate"
        )

    client = BigIpClient(
        sample.BIGIP_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BigIpApiError) as excinfo:
        await collect_bigip(client)
    await client.close()

    assert excinfo.value.kind == KIND_CERTIFICATE and excinfo.value.stop is True
    assert "does not trust its TLS certificate" in str(excinfo.value)
    # Not tried again, and nothing after it.
    assert len(attempts) == 1
    assert sample.SAMPLE_PASSWORD not in str(excinfo.value)


def test_the_certificate_check_cannot_be_turned_off():
    parameters = inspect.signature(BigIpClient).parameters
    assert not any(name.startswith("verify") or "insecure" in name for name in parameters)
    assert "ca_pem" in parameters


async def test_the_connection_checks_the_certificate(monkeypatch):
    seen: dict[str, Any] = {}

    class _Recorder(httpx.AsyncClient):
        def __init__(self, **options: Any) -> None:
            seen.update(options)
            super().__init__(**{**options, "transport": httpx.MockTransport(_FakeBigIp().handler)})

    monkeypatch.setattr(client_module.httpx, "AsyncClient", _Recorder)
    monkeypatch.setattr(client_module, "guarded_transport", lambda url, verify: ("guarded", url, verify))
    client = BigIpClient(sample.BIGIP_URL, username=sample.SAMPLE_USERNAME, password=sample.SAMPLE_PASSWORD)
    await client.sign_in()
    await client.close()

    assert seen["verify"] is True and seen["follow_redirects"] is False
    assert seen["transport"] == ("guarded", sample.BIGIP_URL, True)


async def test_a_redirect_is_refused():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.com/mgmt/shared/authn/login"})

    client = BigIpClient(
        sample.BIGIP_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BigIpApiError) as excinfo:
        await client.sign_in()
    await client.close()
    assert excinfo.value.kind == KIND_REDIRECT
    assert len(requests) == 1 and requests[0].url.host == "bigip-a.example.com"


async def test_a_refused_password_is_one_attempt_and_is_not_echoed():
    fake = _FakeBigIp()
    client = BigIpClient(
        sample.BIGIP_URL,
        username=sample.SAMPLE_USERNAME,
        password="wrong-invented-password",
        transport=httpx.MockTransport(fake.handler),
    )
    with pytest.raises(BigIpApiError) as excinfo:
        await collect_bigip(client)
    await client.close()

    assert excinfo.value.kind == KIND_CREDENTIALS and excinfo.value.stop is True
    assert len(fake.requests) == 1
    assert "wrong-invented-password" not in str(excinfo.value) + excinfo.value.detail


async def test_a_full_token_budget_is_told_apart_from_a_wrong_password():
    def handler(request: httpx.Request) -> httpx.Response:
        return _error(400, f"user {sample.SAMPLE_USERNAME} has reached maximum active login tokens")

    client = BigIpClient(
        sample.BIGIP_URL,
        username=sample.SAMPLE_USERNAME,
        password=sample.SAMPLE_PASSWORD,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BigIpApiError) as excinfo:
        await client.sign_in()
    await client.close()
    assert excinfo.value.kind == KIND_TOKEN_LIMIT
    assert "expire by themselves" in str(excinfo.value)


def test_the_address_is_the_https_host_only():
    assert validate_base_url("bigip-a.example.com") == "https://bigip-a.example.com"
    assert validate_base_url("https://bigip-a.example.com:8443/") == "https://bigip-a.example.com:8443"
    assert validate_base_url("https://bigip-a.example.com/mgmt/") == "https://bigip-a.example.com"
    for bad in (
        "",
        "http://bigip-a.example.com",
        "https://bigip-a.example.com/mgmt/tm/ltm",
        "https://user:secret@bigip-a.example.com",
        "https://bigip-a.example.com?x=1",
    ):
        with pytest.raises(ValueError):
            validate_base_url(bad)


# ── Status answers and the sample data ───────────────────────────────────────


def test_a_status_answer_is_unwrapped_without_renaming_anything():
    assert entry_key("https://localhost/mgmt/tm/ltm/virtual/~Shop~vs_api/stats") == "/Shop/vs_api"
    assert entry_key("https://localhost/mgmt/tm/cm/sync-status/0") == "0"
    assert entry_key("members") == "members"
    tree = statistics_tree(sample.statistics()[sample.VIRTUAL_STATUS_PATH]["entries"])
    assert set(tree) == {sample.VS_WWW_HTTPS, sample.VS_WWW_HTTP, sample.VS_SHOP, sample.VS_API, sample.VS_PARKED}
    assert tree[sample.VS_PARKED]["fields"]["status.enabledState"] == "disabled"
    assert tree[sample.VS_SHOP]["fields"]["clientside.bitsIn"] == 8000
    assert statistics_tree(None) == {} and statistics_tree({"x": "not an entry"}) == {}


def test_the_sample_holds_only_documentation_addresses_and_example_names():
    text = json.dumps([sample.collections(), sample.statistics()])
    documentation = [ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
    allowed = {"0.0.0.0", "255.255.255.255"}
    found = set(re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text))
    assert found - allowed
    for address in found - allowed:
        assert any(ipaddress.ip_address(address) in net for net in documentation), address
    for host in set(re.findall(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org)\b", text)):
        assert host == "example.com" or host.endswith(".example.com"), host
    assert collector_module.MIN_VERSION == (13, 1)
