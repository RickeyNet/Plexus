"""The byte streams of an isolated Ansible run (``netcontrol.ansible_stream``):
the stream the app writes for the worker, and the reading of what comes back,
hostile input included. No database, no Docker."""

from __future__ import annotations

import base64
import io
import json
import zipfile

import pytest
from netcontrol import ansible_stream as stream


def _line(value: dict) -> bytes:
    return json.dumps(value).encode("utf-8") + b"\n"


def test_transmit_stream_is_settings_then_the_zip_then_the_end_mark():
    built = stream.build_transmit_stream(
        {"project/playbook.yml": b"- hosts: all\n", "inventory/hosts.json": b"{}"},
        {"playbook": "playbook.yml", "extravars": {"name": "value"}},
    )

    first, rest = built.split(b"\n", 1)
    assert json.loads(first) == {"kwargs": {"playbook": "playbook.yml", "extravars": {"name": "value"}}}
    second, rest = rest.split(b"\n", 1)
    size = json.loads(second)["zipfile"]
    encoded = 4 * ((size + 2) // 3)
    # The end mark follows the last base64 character with no line break.
    assert rest[encoded:] == b'{"eof": true}\n'
    packed = base64.b64decode(rest[:encoded])
    assert len(packed) == size
    with zipfile.ZipFile(io.BytesIO(packed)) as bundle:
        assert sorted(bundle.namelist()) == ["inventory/hosts.json", "project/playbook.yml"]
        assert bundle.read("project/playbook.yml") == b"- hosts: all\n"
        # Only the run's user may read the inventory the worker unpacks.
        assert bundle.getinfo("inventory/hosts.json").external_attr >> 16 == 0o600


def test_reader_gives_events_and_statuses_and_skips_the_artifact_zip():
    artifacts = base64.b64encode(b"z" * 10)
    data = (
        _line({"status": "starting", "command": ["ansible-playbook"]})
        + _line({"event": "runner_on_ok", "uuid": "a", "event_data": {"host": "edge-1", "res": {"changed": False}}})
        + _line({"event": "keepalive", "counter": 0, "uuid": 0})
        + _line({"status": "successful"})
        + _line({"zipfile": 10})
        + artifacts
        + _line({"eof": True})
        + b"anything behind the end mark is dropped"
    )
    reader = stream.WorkerStreamReader()

    # One byte at a time: an item is given once its line is complete.
    items = [item for index in range(len(data)) for item in reader.feed(data[index : index + 1])]

    assert [kind for kind, _ in items] == ["status", "event", "keepalive", "status", "eof"]
    assert items[1][1]["event_data"]["host"] == "edge-1"
    assert reader.ended
    assert reader.feed(_line({"event": "runner_on_ok"})) == []


def test_reader_makes_an_event_of_any_shape_safe_to_read():
    reader = stream.WorkerStreamReader()

    items = reader.feed(
        _line({"event": "runner_on_ok", "uuid": 5, "event_data": {"host": ["x"], "task": 3, "res": "text"}})
        + _line({"event": "runner_on_failed", "event_data": "not an object"})
        + _line({"neither": "an event nor a status"})
    )

    assert [kind for kind, _ in items] == ["event", "event"]
    first = items[0][1]
    assert first["uuid"] == "5"
    assert first["event_data"] == {"host": "['x']", "task": "3"}
    assert items[1][1]["event_data"] == {}


@pytest.mark.parametrize(
    "data",
    [
        b"not json\n",
        b"[1, 2]\n",
        b'{"zipfile": -1}\n',
        b'{"zipfile": "many"}\n',
        b'{"zipfile": true}\n',
        _line({"zipfile": stream.MAX_ARTIFACT_BYTES + 1}),
        b"[" * 200000 + b"\n",
    ],
)
def test_reader_refuses_what_the_protocol_does_not_allow(data):
    with pytest.raises(stream.StreamError):
        stream.WorkerStreamReader().feed(data)


def test_reader_refuses_a_line_longer_than_allowed():
    reader = stream.WorkerStreamReader(max_line_bytes=64)
    with pytest.raises(stream.StreamError):
        reader.feed(b"x" * 65)
    with pytest.raises(stream.StreamError):
        stream.WorkerStreamReader(max_line_bytes=64).feed(b'{"event": "' + b"x" * 80 + b'"}\n')


def test_frames_keep_the_services_messages_apart_from_output():
    frame = stream.encode_frame(stream.FRAME_OUTPUT, b'{"type": "ended"}')

    kind, length = stream.decode_frame_head(frame[: stream.FRAME_HEAD_BYTES])

    assert (kind, length) == (stream.FRAME_OUTPUT, 17)
    assert stream.decode_broker_message(b'{"type": "ended"}') == {"type": "ended"}
    with pytest.raises(stream.StreamError):
        stream.decode_frame_head(b"X\x00\x00\x00\x01")
    with pytest.raises(stream.StreamError):
        stream.decode_frame_head(stream.encode_frame(stream.FRAME_OUTPUT, b"")[:1] + b"\xff\xff\xff\xff")
    with pytest.raises(stream.StreamError):
        stream.decode_broker_message(b"[]")
