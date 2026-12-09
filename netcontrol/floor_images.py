"""Floor plan image storage, shared by the image upload route
(``netcontrol/routes/geolocation.py``) and the Meraki floor plan import
(``netcontrol/ap_planner.py``), so an imported image is stored exactly like
an uploaded one.

Images live in a folder outside the web-served static tree (the
``floor_plans`` folder of the installation, or ``GEO_FLOOR_PLAN_DIR``) and
are served by ``GET /api/geo/floors/{floor_id}/image``. A file is named
``floor_<id>_<sha256 prefix><ext>`` from its content; the name is never
taken from a caller, and every path is confined to the folder.
"""

from __future__ import annotations

import asyncio
import hashlib
import os

import routes.database as db

from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.geolocation")

_DEFAULT_IMAGE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "floor_plans",
)
IMAGE_DIR = os.getenv("GEO_FLOOR_PLAN_DIR", _DEFAULT_IMAGE_DIR)

MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB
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


async def save_floor_image(floor_id: int, data: bytes, content_type: str, old_filename: str | None = None) -> str:
    """Store ``data`` as the image of floor ``floor_id``, delete its previous
    file ``old_filename`` (when another name), record the new name on the
    floor and return it. ``FloorImageError`` for a type that is not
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
    if old_filename and old_filename != filename:
        remove_floor_image(old_filename)

    # Write off the event loop: floor-plan images can be up to ~20 MB and a
    # synchronous write blocks every other request for its duration.
    def _write_image() -> None:
        with open(dest, "wb") as f:
            f.write(data)

    await asyncio.to_thread(_write_image)
    await db.update_geo_floor(floor_id, image_filename=filename)
    return filename
