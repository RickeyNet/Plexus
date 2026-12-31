"""VMware vSphere SOAP client (vCenter or one ESXi host) - paced, read-only.

Every request is ``POST https://<host>/sdk`` with a SOAP envelope in the
``urn:vim25`` namespace. The first call, ``RetrieveServiceContent``, needs no
session and says what answers at the address (a vCenter or an ESXi host, its
version and, for a vCenter, its instance UUID) and where its managers are.
``Login`` then opens a session, which the server keeps in a cookie: the
cookie lives in this client's memory for one pass and ``Logout`` ends it.

Scope
-----
Read-only. :data:`READ_METHODS` is the whole list of operations this client
will send: the service content, the session, a container view over the
inventory and the property collector's paged reads. Any other operation is
refused here, before a request is built, so no caller can change, power,
move or snapshot anything through it.

Trust
-----
The certificate is always checked, against the system trust store or the CA
bundle given as ``ca_pem``; there is no switch to turn the check off. A
redirect is refused, so the credentials only ever reach the validated host.
The user name, the password, the session cookie and the SOAP bodies are
never logged and never put in an error message.

Failures
--------
A SOAP fault is a :class:`VsphereApiError` whose ``fault`` is the vendor's
fault name: ``NotAuthenticated`` for a session that expired, ``NoPermission``
for a right the account lacks (with the privilege in ``privilege``),
``InvalidLogin`` for refused credentials. ``stop`` is set on the failures
after which the pass must not go on (certificate, credentials, unreachable).

The XML comes from the operator-configured server;
``netcontrol.integrations.safe_xml`` parses it, and a body that declares a
DTD or entities is refused by the parser.
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ElementTree  # nosec B405 - types and ParseError only; parsing goes through safe_xml
from typing import Any, NamedTuple
from xml.sax.saxutils import escape, quoteattr  # nosec B406 - writes XML, parses none

import httpx

from netcontrol.integrations.http_common import (
    RequestPacer,
    certificate_refusal,
    connect_failure,
    guard_api_host,
    retry_delay,
    validate_https_host,
)
from netcontrol.integrations.safe_xml import DoctypeRefused, parse_xml
from netcontrol.routes.outbound_http import guarded_transport, tls_verify

# The design budget: 20 seconds a call.
DEFAULT_TIMEOUT_SECONDS = 20.0
# The management service is shared with the vendor's own console; a few
# requests a second keeps a collection from loading it.
DEFAULT_REQUESTS_PER_SECOND = 4.0
DEFAULT_MAX_RETRIES = 2

SDK_PATH = "/sdk"
USER_AGENT = "Plexus-Virtualization/1.0"
VIM_NAMESPACE = "urn:vim25"
# The API release the requests are written for: every property and call used
# here exists in it, and later releases accept it.
SOAP_ACTION = '"urn:vim25/6.7"'
_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
_ENVELOPE_OPEN = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"'
    ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soapenv:Body>'
)
_ENVELOPE_CLOSE = "</soapenv:Body></soapenv:Envelope>"

# Every operation this client sends. None changes the inventory: the session
# and the view are the collection's own, and the rest only read.
READ_METHODS = frozenset(
    {
        "RetrieveServiceContent",
        "Login",
        "Logout",
        "CreateContainerView",
        "DestroyView",
        "RetrievePropertiesEx",
        "ContinueRetrievePropertiesEx",
        "CancelRetrievePropertiesEx",
        # Disk latency and network traffic (``perf.collect_performance``).
        "QueryPerfProviderSummary",
        "QueryPerf",
    }
)

API_TYPE_VCENTER = "VirtualCenter"
API_TYPE_ESXI = "HostAgent"

FAULT_NOT_AUTHENTICATED = "NotAuthenticated"
FAULT_NO_PERMISSION = "NoPermission"
FAULT_INVALID_LOGIN = "InvalidLogin"

_TRANSIENT_STATUS = (429, 502, 503, 504)
_MAX_DETAIL_CHARS = 300
_INT_TYPES = ("int", "long", "short", "byte")

# How error messages name the server.
DEVICE = "the vSphere server"
# ``connect_failure`` wants the name of a checkbox that turns the certificate
# check off; there is none here (a refused certificate gets its own message).
_NO_CERTIFICATE_OPTION = ""


class Ref(NamedTuple):
    """A managed object reference: the object's type and its opaque id,
    which means something only to the server that gave it."""

    type: str
    value: str

    @property
    def key(self) -> str:
        return f"{self.type}:{self.value}"


SERVICE_INSTANCE = Ref("ServiceInstance", "ServiceInstance")


class VsphereApiError(RuntimeError):
    """A vSphere API request failed.

    ``status_code`` is the HTTP status (``None`` when there was no HTTP
    answer), ``fault`` the vendor's fault name of a SOAP fault, ``detail``
    its message and ``privilege`` the right a ``NoPermission`` fault names.
    ``stop`` says the pass must end here: trying the next part would only
    repeat the failure (or, for credentials, lock the account).
    ``certificate`` says the server's TLS certificate was not trusted.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        fault: str = "",
        detail: str = "",
        privilege: str = "",
        stop: bool = False,
        certificate: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.fault = fault
        self.detail = detail
        self.privilege = privilege
        self.stop = stop
        self.certificate = certificate

    @property
    def invalid_login(self) -> bool:
        return self.fault == FAULT_INVALID_LOGIN

    @property
    def not_authenticated(self) -> bool:
        return self.fault == FAULT_NOT_AUTHENTICATED

    @property
    def no_permission(self) -> bool:
        return self.fault == FAULT_NO_PERMISSION


def validate_base_url(url: str) -> str:
    """Normalise and validate the vCenter or ESXi address.

    Accepts ``https://host[:port]`` (a bare host is taken as https; a pasted
    ``/sdk`` or ``/ui`` path is dropped) and returns just that: the URL
    decides where the credentials are sent, so no other path, no query and
    no embedded user is allowed, and ``http`` is refused. Raises
    ``ValueError`` otherwise.
    """
    return validate_https_host(url, "vSphere", ignored_paths=(SDK_PATH, "/ui"))


# ── data -> XML (requests) ───────────────────────────────────────────────────


def render(tag: str, value: Any) -> str:
    """``value`` as the XML of one request argument named ``tag``.

    ``None`` is left out, a list repeats the tag, a :class:`Ref` is a
    managed object reference, and a dict is a structure whose keys are its
    members in order (a key starting with ``@`` is an attribute, which is how
    ``xsi:type`` is set). Text and attribute values are escaped."""
    if value is None:
        return ""
    if isinstance(value, list):
        return "".join(render(tag, item) for item in value)
    if isinstance(value, Ref):
        return f"<{tag} type={quoteattr(value.type)}>{escape(value.value)}</{tag}>"
    if isinstance(value, dict):
        attributes = "".join(f" {key[1:]}={quoteattr(str(item))}" for key, item in value.items() if key.startswith("@"))
        members = "".join(render(key, item) for key, item in value.items() if not key.startswith("@"))
        return f"<{tag}{attributes}>{members}</{tag}>"
    if isinstance(value, bool):
        return f"<{tag}>{'true' if value else 'false'}</{tag}>"
    return f"<{tag}>{escape(str(value))}</{tag}>"


def envelope(method: str, this: Ref, arguments: dict[str, Any]) -> bytes:
    """The SOAP envelope of ``method`` called on ``this``."""
    body = render("_this", this) + "".join(render(name, value) for name, value in arguments.items())
    return f'{_ENVELOPE_OPEN}<{method} xmlns="{VIM_NAMESPACE}">{body}</{method}>{_ENVELOPE_CLOSE}'.encode()


# ── XML -> data (answers) ────────────────────────────────────────────────────


def local_name(tag: str) -> str:
    """An element's name without its namespace."""
    return tag.rsplit("}", 1)[-1]


def _type_name(element: ElementTree.Element) -> str:
    """The ``xsi:type`` of an element without its prefix (``""`` if unset)."""
    return (element.get(_XSI_TYPE) or "").rsplit(":", 1)[-1]


def to_data(element: ElementTree.Element) -> Any:
    """An answer element as plain data.

    - an element with a ``type`` attribute and no children is a :class:`Ref`
    - a leaf typed ``xsd:boolean`` is a bool, an integer type an int, any
      other leaf its text (an untyped ``true`` stays text: read nested
      members through the tolerant readers of the collector)
    - an ``ArrayOf...`` is a list
    - anything else is a dict of its members, a repeated member as a list,
      with the ``xsi:type`` (if any) kept as ``"_type"``; an empty element
      of a vendor type is such a dict with no members
    """
    children = list(element)
    kind = _type_name(element)
    text = (element.text or "").strip()
    if not children:
        if element.get("type") is not None:
            return Ref(str(element.get("type")), text)
        if kind.startswith("ArrayOf"):
            return []
        if kind and not text and not (element.get(_XSI_TYPE) or "").startswith(("xsd:", "xs:")):
            # A structure with no members set (a fault with no details).
            return {"_type": kind}
        if kind == "boolean":
            return text == "true"
        if kind in _INT_TYPES:
            try:
                return int(text)
            except ValueError:
                return text
        return text
    if kind.startswith("ArrayOf"):
        return [to_data(child) for child in children]
    out: dict[str, Any] = {"_type": kind} if kind else {}
    names = [local_name(child.tag) for child in children]
    for name, child in zip(names, children, strict=True):
        if names.count(name) > 1:
            out.setdefault(name, []).append(to_data(child))
        else:
            out[name] = to_data(child)
    return out


def as_list(value: Any) -> list[Any]:
    """A member that may repeat, as a list: the vendor's XML repeats an
    element for an array inside a structure, so one item reads as a single
    value and none as an absent member."""
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def _parse(body: bytes) -> ElementTree.Element:
    try:
        return parse_xml(body)
    except DoctypeRefused:
        raise VsphereApiError(f"{DEVICE} answered with a document type declaration, which is refused") from None
    except ElementTree.ParseError:
        raise VsphereApiError(f"{DEVICE} answered with a body that is not XML") from None


def _body_child(root: ElementTree.Element) -> ElementTree.Element | None:
    """The one element inside the SOAP body: the answer or the fault."""
    for part in root:
        if local_name(part.tag) == "Body":
            return next(iter(part), None)
    return None


def _find(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    return next((child for child in element if local_name(child.tag) == name), None)


def _fault_error(fault: ElementTree.Element, method: str, status_code: int) -> VsphereApiError:
    """The error of a SOAP ``Fault`` element. The vendor's fault name is the
    ``xsi:type`` of the element under ``detail`` (its tag is that name plus
    ``Fault``)."""
    text = _find(fault, "faultstring")
    detail = " ".join("".join(text.itertext()).split())[:_MAX_DETAIL_CHARS] if text is not None else ""
    name = ""
    privilege = ""
    detail_node = _find(fault, "detail")
    specific = next(iter(detail_node), None) if detail_node is not None else None
    if specific is not None:
        name = _type_name(specific) or local_name(specific.tag).removesuffix("Fault")
        privilege_node = _find(specific, "privilegeId")
        privilege = (privilege_node.text or "").strip() if privilege_node is not None else ""
    if name == FAULT_NOT_AUTHENTICATED:
        message = f"The session on {DEVICE} is no longer valid ({method})"
    elif name == FAULT_NO_PERMISSION:
        message = f"The account lacks a right on {DEVICE} ({method}" + (f", {privilege}" if privilege else "") + ")"
    elif name == FAULT_INVALID_LOGIN:
        message = f"{DEVICE[0].upper()}{DEVICE[1:]} rejected the user name or password"
    else:
        message = f"{DEVICE[0].upper()}{DEVICE[1:]} refused {method}" + (f": {name}" if name else "")
    return VsphereApiError(
        message,
        status_code=status_code,
        fault=name,
        detail=detail,
        privilege=privilege,
        stop=name == FAULT_INVALID_LOGIN,
    )


class VsphereClient:
    """One read-only session on a vCenter or an ESXi host.

    Use as an async context manager, or call :meth:`close` when done:
    closing logs the session out. ``ca_pem`` is a PEM bundle to trust
    instead of the system store (a private CA). ``expected_instance_uuid``
    is the vCenter identity pinned at setup: a different server behind the
    same address is refused before the credentials are sent.
    """

    def __init__(
        self,
        base_url: str,
        *,
        username: str,
        password: str,
        ca_pem: str = "",
        expected_instance_uuid: str = "",
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        requests_per_second: float = DEFAULT_REQUESTS_PER_SECOND,
        max_retries: int = DEFAULT_MAX_RETRIES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = validate_base_url(base_url)
        self._username = (username or "").strip()
        self._password = password or ""
        self._ca_pem = ca_pem or ""
        self._expected_uuid = (expected_instance_uuid or "").strip().lower()
        self._timeout = timeout
        self._max_retries = max(0, int(max_retries))
        self._transport = transport  # injectable for tests (httpx.MockTransport)
        self._client: httpx.AsyncClient | None = None
        self._pacer = RequestPacer(requests_per_second)
        # One request in flight per source.
        self._lock = asyncio.Lock()
        self._logged_in = False
        # What ``RetrieveServiceContent`` answered: the managers and ``about``.
        self.content: dict[str, Any] = {}
        self.about: dict[str, str] = {}
        # Counters surfaced in the collection report.
        self.stats = {"requests": 0, "retries": 0, "logins": 0}

    async def __aenter__(self) -> VsphereClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    @property
    def is_vcenter(self) -> bool:
        return self.about.get("apiType") == API_TYPE_VCENTER

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            await guard_api_host(self.base_url, "vSphere", self._guard_error)
            # The certificate check cannot be turned off, and redirects are
            # never followed: the credentials only reach the validated host.
            verify = tls_verify(True, self._ca_pem)
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self._timeout,
                verify=verify,
                follow_redirects=False,
                transport=self._transport or guarded_transport(self.base_url, verify),
            )
        return self._client

    @staticmethod
    def _guard_error(message: str) -> VsphereApiError:
        return VsphereApiError(message, stop=True)

    @staticmethod
    def _no_answer(exc: BaseException) -> VsphereApiError:
        """Why a request got no HTTP answer. A refused certificate is told
        apart: it is never retried and never worked around."""
        refusal = certificate_refusal(exc)
        if refusal is not None:
            check = str(getattr(refusal, "verify_message", "") or "")
            return VsphereApiError(
                f"Plexus reached {DEVICE} but does not trust its TLS certificate"
                + (f" ({check})" if check else "")
                + ". Give this source the CA certificate that signed it, or install a certificate"
                " for this host name from a trusted CA",
                stop=True,
                certificate=True,
            )
        return VsphereApiError(connect_failure(exc, DEVICE, _NO_CERTIFICATE_OPTION), stop=True)

    # ── Requests ───────────────────────────────────────────────────────────

    async def _send(self, method: str, this: Ref, arguments: dict[str, Any], *, retry: bool) -> ElementTree.Element:
        """One operation, answering its ``<...Response>`` element. A fault
        raises. A call that may have been consumed by the server
        (``retry=False``) is never sent twice."""
        if method not in READ_METHODS:
            raise VsphereApiError(f"{method} is not a read-only operation and is never sent")
        content = envelope(method, this, arguments)
        attempt = 0
        while True:
            await self._pacer.wait()
            self.stats["requests"] += 1
            failure: VsphereApiError
            rate_limited = False
            retry_after: str | None = None
            try:
                resp = await (await self._ensure_client()).post(
                    SDK_PATH,
                    content=content,
                    headers={
                        "Content-Type": "text/xml; charset=utf-8",
                        "SOAPAction": SOAP_ACTION,
                        "User-Agent": USER_AGENT,
                    },
                )
            except httpx.HTTPError as exc:
                failure = self._no_answer(exc)
                if certificate_refusal(exc) is not None:
                    raise failure from None
            else:
                if 300 <= resp.status_code < 400:
                    raise VsphereApiError(
                        f"{DEVICE[0].upper()}{DEVICE[1:]} answered with a redirect, which is refused",
                        status_code=resp.status_code,
                        stop=True,
                    )
                if resp.status_code not in _TRANSIENT_STATUS:
                    return self._answer(resp, method)
                failure = VsphereApiError(
                    f"{DEVICE[0].upper()}{DEVICE[1:]} is busy or unavailable ({method} -> HTTP {resp.status_code})",
                    status_code=resp.status_code,
                    stop=True,
                )
                # The server's own retry guidance is honoured when it gives one.
                retry_after = resp.headers.get("Retry-After")
                rate_limited = resp.status_code == 429 or retry_after is not None
            if not retry or attempt >= self._max_retries:
                raise failure
            attempt += 1
            self.stats["retries"] += 1
            await asyncio.sleep(retry_delay(attempt, rate_limited=rate_limited, retry_after=retry_after))

    @staticmethod
    def _answer(resp: httpx.Response, method: str) -> ElementTree.Element:
        """The answer element of an HTTP response, or the error it carries."""
        if resp.status_code in (401, 403):
            raise VsphereApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} refused the request (HTTP {resp.status_code})",
                status_code=resp.status_code,
                stop=True,
            )
        try:
            answer = _body_child(_parse(resp.content)) if resp.content else None
        except VsphereApiError:
            if resp.status_code >= 400:
                answer = None
            else:
                raise
        if answer is not None and local_name(answer.tag) == "Fault":
            raise _fault_error(answer, method, resp.status_code)
        if resp.status_code >= 400:
            raise VsphereApiError(f"vSphere {method} -> HTTP {resp.status_code}", status_code=resp.status_code)
        if answer is None:
            raise VsphereApiError(f"{DEVICE[0].upper()}{DEVICE[1:]} answered {method} with an empty SOAP body")
        return answer

    async def call(self, method: str, this: Ref, arguments: dict[str, Any] | None = None, *, retry: bool = True) -> Any:
        """The ``returnval`` of ``method`` called on ``this``, as plain data
        (``None`` when the operation returns nothing). One request at a
        time. Only the operations in :data:`READ_METHODS` are sent."""
        async with self._lock:
            answer = await self._send(method, this, arguments or {}, retry=retry)
        value = _find(answer, "returnval")
        return to_data(value) if value is not None else None

    async def call_all(
        self, method: str, this: Ref, arguments: dict[str, Any] | None = None, *, retry: bool = True
    ) -> list[Any]:
        """Every ``returnval`` of ``method`` called on ``this``, as plain
        data: an operation that returns an array answers with one element
        per item (``QueryPerf``), none for an empty array."""
        async with self._lock:
            answer = await self._send(method, this, arguments or {}, retry=retry)
        return [to_data(child) for child in answer if local_name(child.tag) == "returnval"]

    # ── Session ────────────────────────────────────────────────────────────

    async def connect(self) -> dict[str, str]:
        """Identify the server, then log in. Returns ``about`` (``apiType``,
        ``name``, ``version``, ``build``, ``apiVersion`` and, for a vCenter,
        ``instanceUuid``).

        Raises :class:`VsphereApiError` when the server is neither a vCenter
        nor an ESXi host, lacks a manager the collection needs, is not the
        vCenter that was pinned, or refuses the credentials."""
        content = await self.call("RetrieveServiceContent", SERVICE_INSTANCE)
        if not isinstance(content, dict):
            raise VsphereApiError(f"{DEVICE[0].upper()}{DEVICE[1:]} did not describe its service", stop=True)
        described = content.get("about")
        about: dict[str, Any] = described if isinstance(described, dict) else {}
        self.about = {k: v for k, v in about.items() if isinstance(v, str) and not k.startswith("_")}
        api_type = self.about.get("apiType", "")
        if api_type not in (API_TYPE_VCENTER, API_TYPE_ESXI):
            raise VsphereApiError(
                "The address is neither a vCenter nor an ESXi host" + (f" (it says {api_type[:40]})" if api_type else ""),
                stop=True,
            )
        missing = [
            name
            for name in ("sessionManager", "viewManager", "rootFolder", "propertyCollector")
            if not isinstance(content.get(name), Ref)
        ]
        if missing:
            raise VsphereApiError(
                f"{DEVICE[0].upper()}{DEVICE[1:]} does not offer what the collection needs: {', '.join(missing)}",
                stop=True,
            )
        uuid = self.about.get("instanceUuid", "").lower()
        if api_type == API_TYPE_VCENTER and not uuid:
            raise VsphereApiError("The vCenter did not give its instance identity", stop=True)
        if self._expected_uuid and uuid != self._expected_uuid:
            raise VsphereApiError(
                "A different server answers at this address than the one this source was set up with",
                stop=True,
            )
        self.content = content
        await self.login()
        return dict(self.about)

    async def login(self) -> None:
        """Open a session (again, after one expired). The server answers
        with a session cookie, which stays in this client's memory."""
        if not self.content:
            raise VsphereApiError("The vSphere server has not been identified yet", stop=True)
        if not self._username or not self._password:
            raise VsphereApiError("No vSphere user name or password is set", stop=True)
        self._logged_in = False
        self.stats["logins"] += 1
        await self.call(
            "Login",
            self.content["sessionManager"],
            {"userName": self._username, "password": self._password},
            retry=False,
        )
        self._logged_in = True

    async def close(self) -> None:
        """Log out (best effort) and close the connection."""
        if self._client is not None:
            if self._logged_in and self.content:
                try:
                    await self.call("Logout", self.content["sessionManager"], retry=False)
                except VsphereApiError:
                    pass
            await self._client.aclose()
            self._client = None
        self._logged_in = False
