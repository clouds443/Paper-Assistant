"""Immutable local input and the narrow, public read-only transport contract."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import unquote, urlsplit, urlunsplit

_RESOURCE_NOUN = r"(?:(?:source\s+)?code|(?:pre[- ]?trained\s+)?models?|weights|datasets?|implementation)"
# A paper can introduce multiple released resources before giving their shared URL.
PAPER_RESOURCE_STATEMENT = re.compile(
    rf"^(?:our\s+)?{_RESOURCE_NOUN}(?:\s*(?:,|and|&)\s*{_RESOURCE_NOUN})+"
    r"\s+(?:are|is)\s+(?:publicly\s+)?(?:available|released)\s+(?:at|from|on)\s*[:\uFF1A]?\s*$",
    re.I,
)


@dataclass(frozen=True)
class PaperMetadata:
    title: str
    authors: tuple[str, ...] = ()
    doi: str = ""
    arxiv_id: str = ""
    year: int | None = None
    # These two fields support attribution when only a URL/identifier may leave the app.
    local_title: str = ""
    local_authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceLink:
    url: str
    page: int | None = None
    quote: str = ""
    is_reference: bool = False
    user_provided: bool = False


Channel = Literal["github", "web"]
Action = Literal["read", "search"]
Item = dict[str, Any]
Cancelled = Callable[[], bool]
Progress = Callable[[dict[str, Any]], None]


class ReachFailure(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class ReachClient(Protocol):
    def call(self, channel: Channel, action: Action, target: str, *,
             timeout: float, cancelled: Cancelled) -> list[Item]: ...


_GITHUB_PATH = re.compile(r"/[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[\w.-]+(?:/(?:issues|pull)/[1-9]\d*)?/?", re.ASCII)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]+)")
_PRIVATE_SUFFIXES = (".local", ".localdomain", ".internal", ".localhost", ".lan", ".home.arpa",
                     ".onion", ".test", ".invalid", ".example", ".nip.io", ".sslip.io")
_GITHUB_NON_REPO = frozenset({"features", "settings", "login", "orgs", "users", "search",
                               "topics", "collections", "marketplace", "sponsors", "apps", "about",
                               "notifications", "codespaces", "enterprise", "organizations"})


def public_url(value: str) -> str | None:
    """Only public HTTP(S) resource pages. Never transmit query credentials or fragments."""
    if not isinstance(value, str) or len(value) > 1200:
        return None
    value = value.strip()
    if "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme not in {"http", "https"} or parsed.username is not None
            or parsed.password is not None or parsed.query or port not in {None, 80, 443}
            or not _HOST.fullmatch(host) or host.endswith(_PRIVATE_SUFFIXES)
            or host in {"home.arpa", "nip.io", "sslip.io"}):
        return None
    path = parsed.path
    clean = unquote(path)
    if ("\\" in clean or "%" in clean or "//" in clean or any(c in {".", ".."} for c in clean.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in clean)):
        return None
    if host in {"github.com", "www.github.com"}:
        if not _GITHUB_PATH.fullmatch(path) or path.split("/")[1].lower() in _GITHUB_NON_REPO:
            return None
        return "https://github.com" + path.rstrip("/").removesuffix(".git")
    return urlunsplit((parsed.scheme, host if port is None else f"{host}:{port}", path.rstrip("/"), "", ""))

