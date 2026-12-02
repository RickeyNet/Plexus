"""Relay identifier checks. Every ID here is invented."""

from __future__ import annotations

import time

import pytest
from netcontrol.chat_relay import valid_relay_id

SESSION_ID = "05" + "ab" * 32


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("@alice:example.com", True),
        ("@alice:example.com:8448", True),
        ("@a:b", True),
        ("@:example.com", False),
        ("@alice:", False),
        ("@alice", False),
        ("alice:example.com", False),
        ("@al ice:example.com", False),
        ("@alice:exa mple.com", False),
        ("@alicé:example.com", False),
        ("", False),
    ],
)
def test_matrix_sender(value, ok):
    assert valid_relay_id("matrix", value) is ok


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("!roomid:example.com", True),
        ("!x", True),
        ("!", False),
        ("#alias:example.com", False),
        ("!room id:example.com", False),
    ],
)
def test_matrix_room(value, ok):
    assert valid_relay_id("matrix", value, destination=True) is ok


def test_session_and_unknown_platform():
    assert valid_relay_id("session", SESSION_ID)
    assert not valid_relay_id("session", SESSION_ID[:-1])
    assert not valid_relay_id("teams", "@alice:example.com")


def test_matrix_checks_stay_linear_on_hostile_input():
    """No colon and no end match: a backtracking pattern would retry every
    split. Run past the 200-character cap to time the checks themselves."""
    from netcontrol import chat_relay

    hostile = "@" + "a" * 200_000
    started = time.perf_counter()
    assert not chat_relay._valid_matrix_user(hostile)
    assert not chat_relay._valid_matrix_room("!" + " " * 200_000)
    assert time.perf_counter() - started < 1.0
