"""The image upload to an AOS-CX switch over its REST API.

``POST /rest/v10.04/firmware?image=primary|secondary`` with the file in the
form field ``fileupload``. The login and logout calls, the REST version per
release and the switch's replies to a refusal are not confirmed on a switch
(see ``docs/superpowers/specs/2026-12-21-upgrade-aruba-aoscx-design.md``).
"""

from __future__ import annotations

import asyncio
import os
import ssl
import threading
from collections.abc import Callable, Coroutine
from typing import IO, Any, cast

import httpx

from netcontrol.drivers.base import ImageUploadError

REST_PATH = "/rest/v10.04"
# The switch answers only after it has written the image to flash.
_TIMEOUT = httpx.Timeout(30.0, read=1800.0, write=300.0)
_REPLY_LIMIT = 300
_STOP_POLL = 0.5  # seconds between looks at the stop flag while a reply is awaited
_LOGOUT_TIMEOUT = 5.0
# Tests set an ``httpx.MockTransport`` here.
_transport: httpx.AsyncBaseTransport | None = None

_REST_SETTINGS = (
    "Check that the HTTPS server and REST API are on for the VRF Plexus reaches (https-server vrf NAME) "
    "and that REST access is read-write (https-server rest access-mode read-write)"
)


def _cancelled() -> ImageUploadError:
    return ImageUploadError("The upload was cancelled", retry=False)


async def _unless_stopped(request: Coroutine[Any, Any, httpx.Response], stop: threading.Event | None) -> httpx.Response:
    """The reply to ``request``; it is given up on once ``stop`` is set."""
    task = asyncio.create_task(request)
    while not (await asyncio.wait({task}, timeout=_STOP_POLL))[0]:
        if stop is not None and stop.is_set():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise _cancelled()
    return task.result()


class _ProgressFile:
    """The image file, counting what is read from it for the upload."""

    def __init__(self, handle, size: int, name: str, progress, stop: threading.Event | None) -> None:
        self._handle = handle
        self._size = size
        self._name = name
        self._progress = progress
        self._stop = stop

    def read(self, amount: int = -1) -> bytes:
        if self._stop is not None and self._stop.is_set():
            raise _cancelled()
        chunk = self._handle.read(amount)
        if chunk and self._progress:
            self._progress(self._name, self._size, self._handle.tell())
        return chunk

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._handle.seek(offset, whence)

    def tell(self) -> int:
        return self._handle.tell()


def _refusal(step: str, response: httpx.Response, password: str) -> ImageUploadError:
    reply = response.text.replace(password, "***") if password else response.text
    reply = " ".join(reply.split())[:_REPLY_LIMIT]
    message = f"The switch refused the {step} (HTTP {response.status_code}{': ' + reply if reply else ''})"
    if response.status_code in (401, 403, 404):
        message += f". {_REST_SETTINGS}"
    return ImageUploadError(message, retry=False)


def _transport_problem(exc: httpx.HTTPError) -> ImageUploadError:
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return ImageUploadError(
                "Plexus does not trust the switch's HTTPS certificate "
                f"({getattr(cause, 'verify_message', '') or 'not verified'}). Trust its certificate authority on the "
                "Plexus server, or turn on 'Skip HTTPS certificate check' in the campaign",
                retry=False,
            )
        cause = cause.__cause__ or cause.__context__
    message = f"The connection to the switch's REST API failed ({type(exc).__name__})"
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        message += f". {_REST_SETTINGS}"
    return ImageUploadError(message, retry=True)


def upload_firmware(
    host: str,
    username: str,
    password: str,
    slot: str,
    name: str,
    file_path: str,
    *,
    verify: bool = True,
    progress: Callable[[str, int, int], None] | None = None,
    stop: threading.Event | None = None,
) -> None:
    """Send the file at ``file_path`` into the image ``slot``. Raises
    ``ImageUploadError``; its text never holds the password. Setting ``stop``
    ends it, also while the switch's reply is awaited. Call it from a thread
    that runs no event loop."""
    asyncio.run(_upload(host, username, password, slot, name, file_path, verify, progress, stop))


async def _upload(
    host: str,
    username: str,
    password: str,
    slot: str,
    name: str,
    file_path: str,
    verify: bool,
    progress: Callable[[str, int, int], None] | None,
    stop: threading.Event | None,
) -> None:
    address = f"[{host}]" if ":" in host else host
    size = os.path.getsize(file_path)
    async with httpx.AsyncClient(
        base_url=f"https://{address}{REST_PATH}",
        verify=verify,
        timeout=_TIMEOUT,
        follow_redirects=False,
        transport=_transport,
    ) as client:
        try:
            response = await _unless_stopped(
                client.post("/login", data={"username": username, "password": password}), stop
            )
            if not response.is_success:
                raise _refusal("login", response, password)
            try:
                with open(file_path, "rb") as handle:
                    body = _ProgressFile(handle, size, name, progress, stop)
                    response = await _unless_stopped(
                        client.post(
                            "/firmware",
                            params={"image": slot},
                            files={"fileupload": (name, cast(IO[bytes], body), "application/octet-stream")},
                        ),
                        stop,
                    )
                if not response.is_success:
                    raise _refusal("upload", response, password)
            finally:
                # A switch allows only a few REST sessions at a time.
                try:
                    await client.post("/logout", timeout=_LOGOUT_TIMEOUT)
                except httpx.HTTPError:
                    pass
        except httpx.HTTPError as exc:
            raise _transport_problem(exc) from exc
