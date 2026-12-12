"""Floor plan image storage, shared by the plan and image upload routes
(``netcontrol/routes/geolocation.py``) and the Meraki floor plan import
(``netcontrol/ap_planner.py``), so an imported image is stored exactly like
an uploaded one.

A floor holds up to ``MAX_PLANS_PER_FLOOR`` plans (``geo_floor_plans``),
each showing one image file; its main plan's file is also the floor's
``image_filename``. Images live in a folder outside the web-served static
tree (the ``floor_plans`` folder of the installation, or
``GEO_FLOOR_PLAN_DIR``) and are served by
``GET /api/geo/floors/{floor_id}/plans/{plan_id}/image`` (and the main
plan's by ``GET /api/geo/floors/{floor_id}/image``). A file is named
``floor_<id>_<sha256 prefix><ext>`` from its content; the name is never
taken from a caller, and every path is confined to the folder. Two plans of
a floor with the same bytes share a file, so a file is removed only when no
plan names it any more (``remove_unused_floor_image``).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import unicodedata
from collections.abc import Iterable

import routes.database as db

from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.geolocation")

_DEFAULT_IMAGE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "floor_plans",
)
IMAGE_DIR = os.getenv("GEO_FLOOR_PLAN_DIR", _DEFAULT_IMAGE_DIR)

MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_PLANS_PER_FLOOR = 50
PLAN_NAME_MAX = db.GEO_FLOOR_PLAN_NAME_MAX
# Content type -> stored file extension.
EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}
ALLOWED_CONTENT_TYPES = frozenset(EXTENSIONS)
# Stored file extension -> the media type it is served as.
MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
UNSUPPORTED_TYPE = "Unsupported image type - use JPEG, PNG, GIF, WebP, or SVG"
TOO_LARGE = "Image exceeds 20 MB limit"


class FloorImageError(ValueError):
    """An image that cannot be stored; ``status_code`` is the HTTP answer
    the upload route gives (400 type, 413 size)."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def content_type_of(value: str | None) -> str:
    """A ``Content-Type`` header value without its parameters, lower case."""
    return (value or "").split(";")[0].strip().lower()


def sniff_image_type(data: bytes) -> str | None:
    """The image type the bytes start with (PNG, JPEG, GIF, WebP, SVG), or
    ``None``. For a download whose server names no image type."""
    head = data[:512]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if (text.startswith(b"<?xml") or text.startswith(b"<svg")) and b"<svg" in data[:4096].lower():
        return "image/svg+xml"
    return None


def image_path(filename: str) -> str:
    """The safe absolute path for a stored image file name."""
    safe = os.path.basename(filename)
    return os.path.realpath(os.path.join(IMAGE_DIR, safe))


def media_type_for(filename: str) -> str:
    return MEDIA_TYPES.get(os.path.splitext(filename)[1].lower(), "application/octet-stream")


def remove_floor_image(filename: str | None) -> None:
    """Delete a stored image file; a missing file or an error is logged only."""
    if not filename:
        return
    try:
        path = image_path(filename)
        if os.path.isfile(path):
            os.remove(path)
    except Exception as exc:
        LOGGER.debug("geo: failed to remove floor image %s: %s", filename, exc)


def plan_name_from_filename(filename: str | None) -> str:
    """A plan's name from an upload's file name: the base name without its
    extension, control characters removed, trimmed, at most
    ``PLAN_NAME_MAX`` characters; '' when nothing is left. Display text
    only, never used in a path."""
    base = re.split(r"[\\/]", filename or "")[-1]
    stem = os.path.splitext(base)[0]
    cleaned = "".join(ch for ch in stem if unicodedata.category(ch) != "Cc").strip()
    return cleaned[:PLAN_NAME_MAX].strip()


async def store_floor_image_file(floor_id: int, data: bytes, content_type: str) -> str:
    """Write ``data`` as an image file of floor ``floor_id`` and return its
    name (no row names it yet). ``FloorImageError`` for a type that is not
    allowed or more than ``MAX_IMAGE_BYTES``."""
    content_type = content_type_of(content_type)
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise FloorImageError(400, UNSUPPORTED_TYPE)
    if len(data) > MAX_IMAGE_BYTES:
        raise FloorImageError(413, TOO_LARGE)
    os.makedirs(IMAGE_DIR, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:16]
    filename = f"floor_{int(floor_id)}_{digest}{EXTENSIONS[content_type]}"
    dest = image_path(filename)
    # Confirm the path is confined to the image directory.
    if not dest.startswith(os.path.realpath(IMAGE_DIR)):
        raise FloorImageError(400, "Invalid filename")

    # Write off the event loop: floor-plan images can be up to ~20 MB and a
    # synchronous write blocks every other request for its duration.
    def _write_image() -> None:
        with open(dest, "wb") as f:
            f.write(data)

    await asyncio.to_thread(_write_image)
    return filename


async def remove_unused_floor_image(filename: str | None) -> None:
    """Delete a stored image file unless a plan (or a floor) still names it.
    Called after the row change that let go of it."""
    if filename and not await db.geo_floor_image_in_use(filename):
        remove_floor_image(filename)


async def remove_unused_floor_images(filenames: Iterable[str | None]) -> None:
    for filename in filenames:
        await remove_unused_floor_image(filename)


async def add_floor_plan(floor_id: int, data: bytes, content_type: str, name: str, *, auto_name: bool) -> dict | None:
    """Store an image and add it as a new plan of the floor (last in order;
    the floor's first plan takes its unplaced pins). ``auto_name``: ``name``
    is made free (`` (2)`` ...; ``Plan N`` when empty), else a used name is
    refused. ``None`` when the floor does not exist; ``FloorImageError``
    400/413 for the image, 409 for a used name or a full floor."""
    filename = await store_floor_image_file(floor_id, data, content_type)
    try:
        plan = await db.create_geo_floor_plan(
            floor_id, name, filename, auto_name=auto_name, max_plans=MAX_PLANS_PER_FLOOR
        )
    except ValueError as exc:
        await remove_unused_floor_image(filename)
        # The database layer's own messages (a used name, a full floor).
        raise FloorImageError(409, str(exc)) from None
    except BaseException:
        await remove_unused_floor_image(filename)
        raise
    if plan is None:
        await remove_unused_floor_image(filename)
    return plan


async def replace_floor_plan_image(floor_id: int, plan_id: int, data: bytes, content_type: str) -> dict | None:
    """Show a new image on a plan (its pins stay) and remove the file it
    showed when no plan names that any more; ``None`` when it is not a plan
    of the floor. ``FloorImageError`` for the image."""
    filename = await store_floor_image_file(floor_id, data, content_type)
    try:
        result = await db.set_geo_floor_plan_image(floor_id, plan_id, filename)
    except BaseException:
        await remove_unused_floor_image(filename)
        raise
    if result is None:
        await remove_unused_floor_image(filename)
        return None
    plan, old = result
    if old != filename:
        await remove_unused_floor_image(old)
    return plan


async def save_floor_image(
    floor_id: int, data: bytes, content_type: str, old_filename: str | None = None, *, plan_name: str = ""
) -> str:
    """Store ``data`` as the image of floor ``floor_id``'s main plan, or of
    its first plan when it has none (named ``plan_name`` made free, ``Plan 1``
    when empty), remove the file the main plan showed before (and
    ``old_filename``, the caller's idea of it) when no plan names it any
    more, and return the new file's name. ``FloorImageError`` for a type
    that is not allowed, more than ``MAX_IMAGE_BYTES`` or (404) a floor
    that does not exist."""
    filename = await store_floor_image_file(floor_id, data, content_type)
    try:
        result = await db.set_geo_floor_main_plan_image(floor_id, filename, plan_name)
    except BaseException:
        await remove_unused_floor_image(filename)
        raise
    if result is None:
        await remove_unused_floor_image(filename)
        raise FloorImageError(404, "Floor not found")
    _plan, old = result
    for previous in {old, old_filename} - {filename, None}:
        await remove_unused_floor_image(previous)
    return filename


async def delete_floor_plan(floor_id: int, plan_id: int) -> dict | None:
    """Delete a plan and its pins (the next plan becomes the main one) and
    its image file when no other plan shows it; the deleted plan, ``None``
    when it is not a plan of the floor."""
    plan = await db.delete_geo_floor_plan(floor_id, plan_id)
    if plan is not None:
        await remove_unused_floor_image(plan.get("image_filename"))
    return plan
