"""One deterministic, licence-audited CJK font for the translated-PDF renderer.

Before this module the renderer picked ``SimSun`` on Windows and ``WQY Zen Hei`` on
Linux, so identical input produced different PDF bytes per platform and the "same
layout everywhere" claim could not be verified. A single bundled TrueType asset is
now embedded on every platform, its SHA-256 is pinned in code, and every render can
emit a receipt that names the exact bytes that were used.

The bundled family is WenQuanYi Zen Hei (GPL-2 with the font embedding exception):
shipping it inside a document, and embedding subsets of it, is permitted by that
exception; the full copyright notice and licence text ship next to the bytes.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

PRIMARY_FONT_NAME = "TranslationCJK"
FONT_ENV = "PAPER_ASSISTANT_TRANSLATION_FONT"
SUBFONT_INDEX = 0

FONT_FAMILY = "WenQuanYi Zen Hei"
FONT_PACKAGE = "fonts-wqy-zenhei"
FONT_PACKAGE_VERSION = "0.9.45-8"
BUNDLED_FONT_FILE = "wqy-zenhei.ttc"
BUNDLED_FONT_BYTES = 16791251
BUNDLED_FONT_SHA256 = "79c18ebe7b811951e8311bad7103ebeae8c337ed9988ea69e8a78a66cfe029b9"
LICENCE_FILES = ("WQY-ZenHei-COPYRIGHT", "GPL-2.txt")
EMBEDDING_PERMISSION = (
    "GPL-2 font embedding exception: embedding this font in a document does not "
    "make the document subject to the GPL."
)


class FontAssetError(ValueError):
    """The configured or bundled font cannot be used or cannot be trusted."""


@dataclass(frozen=True)
class FontReceipt:
    family: str
    font_name: str
    source: str
    path: str
    sha256: str
    bytes: int
    subfont_index: int
    package: str | None
    package_version: str | None
    licence: list[dict[str, Any]]
    embedding_permission: str
    deterministic: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "font_name": self.font_name,
            "source": self.source,
            "path": self.path,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "subfont_index": self.subfont_index,
            "package": self.package,
            "package_version": self.package_version,
            "licence": self.licence,
            "embedding_permission": self.embedding_permission,
            "deterministic": self.deterministic,
        }


def data_directory() -> Path:
    """Directory that holds the bundled font bytes inside the installed package."""
    return Path(__file__).resolve().parent / "data"


def bundled_font_path() -> Path:
    return data_directory() / BUNDLED_FONT_FILE


def _sha256(path: Path) -> str:
    stat = path.stat()
    return _sha256_cached(str(path), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=16)
def _sha256_cached(path_text: str, _mtime_ns: int, _size: int) -> str:
    """Hash once per (path, mtime, size); a 16 MB font is hashed on every receipt."""
    digest = hashlib.sha256()
    with Path(path_text).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _licence_entries() -> list[dict[str, Any]]:
    directory = data_directory()
    entries: list[dict[str, Any]] = []
    for name in LICENCE_FILES:
        path = directory / name
        if not path.is_file():
            raise FontAssetError(f"字体许可文件缺失：{path}")
        entries.append({"file": name, "bytes": path.stat().st_size, "sha256": _sha256(path)})
    return entries


def _override_path() -> Path | None:
    value = os.environ.get(FONT_ENV)
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_file():
        raise FontAssetError(f"{FONT_ENV} 指向的文件不存在：{path}")
    return path


def resolve_font() -> tuple[Path, str]:
    """Return the font file plus whether it came from the env override."""
    override = _override_path()
    if override is not None:
        return override, "override"
    path = bundled_font_path()
    if not path.is_file():
        raise FontAssetError(
            f"内置中文字体缺失：{path}；如需使用系统字体，请显式设置 {FONT_ENV}。")
    digest = _sha256(path)
    size = path.stat().st_size
    if digest != BUNDLED_FONT_SHA256 or size != BUNDLED_FONT_BYTES:
        raise FontAssetError(
            "内置中文字体与固定 SHA-256 不符，拒绝排版以免产生不可复现的 PDF："
            f"{path} sha256={digest} bytes={size}")
    return path, "bundled"


_registered_path: str | None = None


def _register(path_text: str) -> str:
    """Register the font once per resolved path; an override replaces an earlier one."""
    global _registered_path
    if _registered_path == path_text and PRIMARY_FONT_NAME in pdfmetrics.getRegisteredFontNames():
        return PRIMARY_FONT_NAME
    pdfmetrics.registerFont(TTFont(PRIMARY_FONT_NAME, path_text, subfontIndex=SUBFONT_INDEX))
    _registered_path = path_text
    return PRIMARY_FONT_NAME


def register_primary_font() -> str:
    """Register and return the reportlab font name used for translated text."""
    path, _ = resolve_font()
    return _register(str(path))


def font_receipt() -> FontReceipt:
    """Describe the exact font bytes a render used, including licence provenance."""
    path, source = resolve_font()
    digest = _sha256(path)
    bundled = source == "bundled"
    return FontReceipt(
        family=FONT_FAMILY,
        font_name=PRIMARY_FONT_NAME,
        source=source,
        path=str(path),
        sha256=digest,
        bytes=path.stat().st_size,
        subfont_index=SUBFONT_INDEX,
        package=FONT_PACKAGE,
        package_version=FONT_PACKAGE_VERSION,
        licence=_licence_entries(),
        embedding_permission=EMBEDDING_PERMISSION,
        deterministic=bundled and digest == BUNDLED_FONT_SHA256,
    )


__all__ = [
    "BUNDLED_FONT_SHA256",
    "FONT_ENV",
    "PRIMARY_FONT_NAME",
    "FontAssetError",
    "FontReceipt",
    "bundled_font_path",
    "font_receipt",
    "register_primary_font",
    "resolve_font",
]
