"""Stable identifier helpers.

All externally visible identifiers are UUID4 strings so that the local SQLite
build can be swapped for a networked database later without changing IDs.
"""

from __future__ import annotations

import uuid


def new_id() -> str:
    """Return a new opaque identifier."""
    return str(uuid.uuid4())


_SAFE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"


def is_safe_identifier(value: str) -> bool:
    """True when ``value`` can be embedded in a path or storage key."""
    import re

    return bool(re.fullmatch(_SAFE_ID_PATTERN, value))
