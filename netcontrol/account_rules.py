"""Rules for account names and local passwords.

One place for every path that creates or renames an account or sets a local
password: admin user management, self-registration, the change-password
form and the accounts an external sign-in creates.
"""

from __future__ import annotations

import unicodedata

from netcontrol.sso import CONTROL_CHARS, USERNAME_MAX_LENGTH

# Username the server API token acts as (``require_auth``). Objects it
# creates are stored under this owner name, so no account may carry it.
API_TOKEN_USER = "api-token"

# What the upgrade pages record as the creator of a campaign the server API
# token created (``netcontrol.routes.upgrades``). It is read back as "no
# user, admins only", so no account may carry it either.
UNKNOWN_USER = "unknown"

# Names no account may take, compared without regard to case.
RESERVED_USERNAMES = frozenset({API_TOKEN_USER, UNKNOWN_USER})

# How the owner of an object is stored once the account is gone
# (``former_user_name``). No account may take a name of this form, so what a
# deleted user owned never becomes somebody else's.
FORMER_USER_PREFIX = "(deleted"

USERNAME_MIN_LENGTH = 3
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 256


def former_user_name(username: str, user_id: int | None = None) -> str:
    """The owner name stored in place of ``username`` when its account is
    gone: ``(deleted #7) alice``, or ``(deleted) alice`` when the id of the
    account is not known. See ``routes.db.users.USERNAME_OWNER_COLUMNS``."""
    tag = f"{FORMER_USER_PREFIX} #{int(user_id)})" if user_id is not None else f"{FORMER_USER_PREFIX})"
    return f"{tag} {username}"


def is_former_user_name(name: str) -> bool:
    return name.strip().lower().startswith(FORMER_USER_PREFIX)


def is_reserved_username(username: str) -> bool:
    return username.strip().lower() in RESERVED_USERNAMES or is_former_user_name(username)


def has_format_characters(name: str) -> bool:
    """Whether ``name`` holds a Unicode format character (category ``Cf``):
    text-direction controls, zero-width characters, the byte order mark, the
    soft hyphen. They are invisible or reorder the text around them, so a
    name that holds one can read as another account's name."""
    return any(unicodedata.category(ch) == "Cf" for ch in name)


def username_problem(username: str) -> str | None:
    """Why ``username`` (already trimmed) cannot be an account name, or
    ``None``. Uniqueness is the caller's check (it needs the database)."""
    if len(username) < USERNAME_MIN_LENGTH:
        return f"Username must be at least {USERNAME_MIN_LENGTH} characters"
    if len(username) > USERNAME_MAX_LENGTH:
        return f"Username must be at most {USERNAME_MAX_LENGTH} characters"
    if CONTROL_CHARS.search(username):
        return "Username must not contain control characters or line breaks"
    if has_format_characters(username):
        return "Username must not contain invisible formatting characters (text-direction or zero-width characters)"
    if is_reserved_username(username):
        return "This username is reserved"
    return None


def password_problem(password: str, username: str = "") -> str | None:
    """Why ``password`` cannot be the local password of ``username``, or
    ``None``."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters"
    if len(password) > PASSWORD_MAX_LENGTH:
        return f"Password must be at most {PASSWORD_MAX_LENGTH} characters"
    if username and password.strip().lower() == username.strip().lower():
        return "Password must differ from the username"
    return None
