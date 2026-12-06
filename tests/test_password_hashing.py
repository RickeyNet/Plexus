"""Local password hashes: one output block, and hashes stored by an older
release (two blocks) still sign in.
"""

from __future__ import annotations

import hashlib

import netcontrol.app as app_module
import pytest
from netcontrol import password_hashing

SALT = "0123456789abcdef0123456789abcdef"
PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def cheap_work_factor(monkeypatch):
    """The checks below are about the output length, not the cost."""
    monkeypatch.setattr(password_hashing, "ITERATIONS", 1000)


def _two_block_hash(password: str, salt: str) -> str:
    """What releases up to 1.0.1 stored: the same function, 64 bytes."""
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode(), f"{salt}:".encode(), password_hashing.ITERATIONS, dklen=64
    ).hex()


def test_a_new_hash_is_one_sha256_block():
    stored = password_hashing.hash_password(PASSWORD, SALT)
    assert len(stored) == 64
    assert stored == _two_block_hash(PASSWORD, SALT)[:64]


def test_the_app_hashes_with_the_shared_function():
    assert app_module._hash_password(PASSWORD, SALT) == password_hashing.hash_password(PASSWORD, SALT)


def test_a_hash_of_either_length_matches_its_password_only():
    computed = password_hashing.hash_password(PASSWORD, SALT)
    other = password_hashing.hash_password("another password", SALT)

    assert password_hashing.stored_hash_matches(computed, computed)
    assert password_hashing.stored_hash_matches(computed, _two_block_hash(PASSWORD, SALT))
    assert not password_hashing.stored_hash_matches(other, computed)
    assert not password_hashing.stored_hash_matches(other, _two_block_hash(PASSWORD, SALT))


@pytest.mark.parametrize("stored", ["", None, "00", "zz" * 64, "0" * 127])
def test_a_stored_value_that_is_no_hash_matches_nothing(stored):
    computed = password_hashing.hash_password(PASSWORD, SALT)
    assert not password_hashing.stored_hash_matches(computed, stored)


def test_the_second_block_of_an_old_hash_is_not_a_password_hash():
    """Only the first half of a two-block hash is compared: its second half
    stored alone must not sign anyone in."""
    computed = password_hashing.hash_password(PASSWORD, SALT)
    assert not password_hashing.stored_hash_matches(computed, _two_block_hash(PASSWORD, SALT)[64:])


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_form", ["one block", "two blocks"])
async def test_sign_in_accepts_a_hash_of_either_length(monkeypatch, stored_form):
    stored = (
        password_hashing.hash_password(PASSWORD, SALT)
        if stored_form == "one block"
        else _two_block_hash(PASSWORD, SALT)
    )
    user = {"id": 7, "username": "alice", "salt": SALT, "password_hash": stored, "auth_provider": ""}

    async def get_user(username: str):
        return user if username == "alice" else None

    monkeypatch.setattr(app_module.db, "get_user_by_username", get_user)

    assert await app_module.verify_user("alice", PASSWORD) == user
    assert await app_module.verify_user("alice", "a wrong password") is None
    assert await app_module.verify_user("nobody", PASSWORD) is None
