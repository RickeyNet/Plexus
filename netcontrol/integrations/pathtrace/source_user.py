"""The user a traced flow is from, as a request names it.

``Tracer.trace`` ``source_user`` decides rules that name users or users
groups for one user (a name or an e-mail, ``apps.user_key``). Every caller
that takes it from a person checks it here first: Path Mode
(``GET /api/topology/path`` and the HTML export's path), the Reachability
sweep (``GET /api/topology/reachability``), the Software page's
feed connectivity check, the ``trace_path`` MCP tool and the ChatOps
``trace`` command.

Server-side only: the offline export does not import it.
"""

from __future__ import annotations

import unicodedata

# The longest source user name or e-mail taken.
MAX_SOURCE_USER_CHARS = 128


def clean_source_user(value: str | None) -> str:
    """``value`` trimmed, ``""`` for none. Raises ``ValueError`` when it is
    longer than ``MAX_SOURCE_USER_CHARS`` or holds a control character."""
    text = (value or "").strip()
    if len(text) > MAX_SOURCE_USER_CHARS:
        raise ValueError(f"The source user must be at most {MAX_SOURCE_USER_CHARS} characters")
    if any(unicodedata.category(char) == "Cc" for char in text):
        raise ValueError("The source user must not contain control characters")
    return text
