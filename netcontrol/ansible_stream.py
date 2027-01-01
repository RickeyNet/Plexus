"""The byte streams of an isolated Ansible run. Pure: bytes in, values out.

Three formats, none of them read from or written to disk here:

- **The transmit stream** (``build_transmit_stream``): what the
  ``ansible-runner worker`` in the run container reads on its standard input.
  One JSON line of settings, the run folder as a zip (a JSON line with its
  size, then the zip in base64 with no line break), and an end mark. It is the
  format of ansible-runner's own ``Transmitter`` (2.4), written from memory so
  the inventory with the device password never touches the app's disk.
- **The worker stream** (``WorkerStreamReader``): what the worker writes back.
  One JSON line per event or status, a zip of its artifacts and an end mark.
  The lines come from a container that runs the playbook author's code, so
  they are data: sizes are bounded, shapes are checked, and the zip is skipped
  without being decoded.
- **Broker frames** (``encode_frame``, ``decode_frame_head``): how the runner
  service (``deploy/plexus-runner-broker.py``, which holds a copy of this
  framing) wraps what it sends to the app. A frame is one kind byte, a
  four-byte length and the payload. Worker output travels in ``FRAME_OUTPUT``
  frames and the service's own messages in ``FRAME_BROKER`` frames, so
  nothing a playbook prints can pass for a message of the service.
"""

from __future__ import annotations

import base64
import io
import json
import struct
import zipfile

# The longest line of the worker stream the app accepts.
MAX_LINE_BYTES = 4 * 1024 * 1024
# The largest artifact zip the worker may announce (it is skipped, not kept).
MAX_ARTIFACT_BYTES = 1024 * 1024 * 1024
# The largest transmit stream the runner service accepts.
MAX_TRANSMIT_BYTES = 64 * 1024 * 1024

FRAME_OUTPUT = b"O"
FRAME_BROKER = b"B"
_FRAME_HEAD = struct.Struct(">cI")
FRAME_HEAD_BYTES = _FRAME_HEAD.size
# The service sends worker output in chunks far below this.
MAX_FRAME_BYTES = 1024 * 1024

# The event fields the job log reads as text.
_TEXT_FIELDS = ("host", "task", "play", "role")


class StreamError(ValueError):
    """The stream is not what the protocol allows."""


# ── The transmit stream ──────────────────────────────────────────────────────


def build_transmit_stream(files: dict[str, bytes], settings: dict) -> bytes:
    """The transmit stream for a run folder holding ``files`` (path inside
    the folder, with ``/``, to content) and the worker's run ``settings``
    (``playbook``, ``inventory``, ``extravars``, ``cmdline``)."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path, content in files.items():
            # A name given as text is stored with mode 0600, which the worker
            # restores on the file it unpacks.
            bundle.writestr(path, content)
    packed = archive.getvalue()
    stream = b"".join(
        (
            json.dumps({"kwargs": settings}).encode("utf-8") + b"\n",
            json.dumps({"zipfile": len(packed)}).encode("utf-8") + b"\n",
            # No line break after the zip: the worker reads the next line
            # straight behind the last base64 character.
            base64.b64encode(packed),
            json.dumps({"eof": True}).encode("utf-8") + b"\n",
        )
    )
    if len(stream) > MAX_TRANSMIT_BYTES:
        raise StreamError("The playbook and its inventory are larger than a run accepts (64 MiB).")
    return stream


# ── The worker stream ────────────────────────────────────────────────────────


def _encoded_length(raw_bytes: int) -> int:
    """How many base64 characters a zip of ``raw_bytes`` takes."""
    return 4 * ((raw_bytes + 2) // 3)


def _checked_event(event: dict) -> dict:
    """``event`` with the shapes the job log relies on: ``event_data`` and
    its ``res`` are objects, names are text, the id can be compared."""
    data = event.get("event_data")
    if not isinstance(data, dict):
        data = {}
    else:
        data = dict(data)
        if "res" in data and not isinstance(data["res"], dict):
            del data["res"]
        for field in _TEXT_FIELDS:
            if field in data and not isinstance(data[field], str):
                data[field] = str(data[field])
    checked = dict(event)
    checked["event"] = str(event.get("event") or "")
    checked["event_data"] = data
    if "uuid" in checked and not isinstance(checked["uuid"], str):
        checked["uuid"] = str(checked["uuid"])
    return checked


class WorkerStreamReader:
    """Turns the bytes of a worker stream into items, as they arrive.

    ``feed`` returns the items completed by the bytes given: ``("event",
    event)``, ``("status", status)``, ``("keepalive", {})`` and, once,
    ``("eof", {})``. Everything behind the end mark is dropped. A line longer
    than ``max_line_bytes``, a line that is not a JSON object, or an artifact
    zip of an impossible size raises ``StreamError``."""

    def __init__(self, max_line_bytes: int = MAX_LINE_BYTES):
        self._max_line = max_line_bytes
        self._buffer = bytearray()
        self._skip = 0
        self.ended = False

    def feed(self, data: bytes) -> list[tuple[str, dict]]:
        items: list[tuple[str, dict]] = []
        if self.ended:
            return items
        self._buffer += data
        while not self.ended:
            if self._skip:
                dropped = min(self._skip, len(self._buffer))
                del self._buffer[:dropped]
                self._skip -= dropped
                if self._skip:
                    break
            end = self._buffer.find(b"\n")
            if end < 0:
                if len(self._buffer) > self._max_line:
                    raise StreamError("The run sent a line longer than a run may send.")
                break
            if end > self._max_line:
                raise StreamError("The run sent a line longer than a run may send.")
            line = bytes(self._buffer[:end])
            del self._buffer[: end + 1]
            if not line.strip():
                continue
            item = self._item(line)
            if item is not None:
                items.append(item)
        if self.ended:
            self._buffer.clear()
        return items

    def _item(self, line: bytes) -> tuple[str, dict] | None:
        try:
            value = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise StreamError("The run sent a line that is not JSON.") from exc
        if not isinstance(value, dict):
            raise StreamError("The run sent a line that is not a JSON object.")
        if "status" in value:
            return "status", {**value, "status": str(value["status"])}
        if "zipfile" in value:
            size = value["zipfile"]
            if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_ARTIFACT_BYTES:
                raise StreamError("The run announced an artifact archive of an impossible size.")
            # Never decoded or unpacked: Plexus needs nothing from it.
            self._skip = _encoded_length(size)
            return None
        if value.get("eof") is True:
            self.ended = True
            return "eof", {}
        if value.get("event") == "keepalive":
            return "keepalive", {}
        if "event" in value:
            return "event", _checked_event(value)
        return None


# ── Broker frames ────────────────────────────────────────────────────────────


def encode_frame(kind: bytes, payload: bytes) -> bytes:
    return _FRAME_HEAD.pack(kind, len(payload)) + payload


def decode_frame_head(head: bytes) -> tuple[bytes, int]:
    """The kind and payload length of a frame, from its first
    ``FRAME_HEAD_BYTES`` bytes."""
    kind, length = _FRAME_HEAD.unpack(head)
    if kind not in (FRAME_OUTPUT, FRAME_BROKER) or length > MAX_FRAME_BYTES:
        raise StreamError("The runner service sent a frame Plexus does not know.")
    return kind, length


def decode_broker_message(payload: bytes) -> dict:
    """The JSON object of a ``FRAME_BROKER`` frame."""
    try:
        value = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise StreamError("The runner service sent a message that is not JSON.") from exc
    if not isinstance(value, dict):
        raise StreamError("The runner service sent a message that is not a JSON object.")
    return value
