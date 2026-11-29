"""One pinned CJK font on every platform, with an auditable receipt.

Renderer revision 8 picked SimSun on Windows and WenQuanYi on Linux, so the same
translation produced different PDFs and "the layout matches" could not be checked
across machines. Revision 9 embeds one bundled, licence-carrying font whose
SHA-256 is pinned in code; these tests pin the asset, the refusal paths and the
packaging that has to carry it.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

import pdfplumber
import pytest
from reportlab.pdfgen.canvas import Canvas
from tests.unit.test_translation_selection import block, document

from paper_assistant.exports import fonts
from paper_assistant.exports.fonts import (
    BUNDLED_FONT_SHA256,
    FONT_ENV,
    FontAssetError,
    font_receipt,
    register_primary_font,
    resolve_font,
)
from paper_assistant.exports.translated_pdf import RENDERER_REVISION, render_translation

REPO = Path(__file__).resolve().parents[3]


def source_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "source.pdf"
    canvas = Canvas(str(path), pagesize=(400, 300))
    canvas.setFont("Helvetica", 10)
    canvas.drawString(30, 260, "Original English sentence.")
    canvas.save()
    return path


def test_bundled_font_bytes_match_the_pinned_digest():
    path, source = resolve_font()
    assert source == "bundled"
    assert path == fonts.bundled_font_path()
    assert path.stat().st_size == fonts.BUNDLED_FONT_BYTES
    receipt = font_receipt()
    assert receipt.sha256 == BUNDLED_FONT_SHA256
    assert receipt.deterministic is True
    assert receipt.family == "WenQuanYi Zen Hei"
    assert {entry["file"] for entry in receipt.licence} == {"WQY-ZenHei-COPYRIGHT", "GPL-2.txt"}
    assert "embedding exception" in receipt.embedding_permission
    assert register_primary_font() == "TranslationCJK"


def test_a_tampered_bundled_asset_is_refused(monkeypatch, tmp_path):
    broken = tmp_path / "wqy-zenhei.ttc"
    broken.write_bytes(b"not a font at all")
    monkeypatch.setattr(fonts, "bundled_font_path", lambda: broken)
    with pytest.raises(FontAssetError, match="SHA-256"):
        resolve_font()


def test_missing_bundled_asset_names_the_override_variable(monkeypatch, tmp_path):
    monkeypatch.setattr(fonts, "bundled_font_path", lambda: tmp_path / "absent.ttc")
    with pytest.raises(FontAssetError, match=FONT_ENV):
        resolve_font()


def test_override_records_its_own_digest_and_is_not_called_deterministic(monkeypatch):
    from matplotlib import font_manager

    override = Path(font_manager.findfont("DejaVu Sans"))
    monkeypatch.setenv(FONT_ENV, str(override))
    path, source = resolve_font()
    assert (path, source) == (override, "override")
    receipt = font_receipt()
    assert receipt.source == "override"
    assert receipt.deterministic is False
    assert receipt.sha256 != BUNDLED_FONT_SHA256
    assert receipt.sha256 == fonts._sha256(override)


def test_override_pointing_at_a_missing_file_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv(FONT_ENV, str(tmp_path / "missing.ttf"))
    with pytest.raises(FontAssetError, match=FONT_ENV):
        resolve_font()


def test_rendered_pdf_carries_the_receipt_and_embeds_the_subset(tmp_path):
    source = source_pdf(tmp_path)
    parsed = document(block("b", "Original English sentence."))
    pdf, mapping = render_translation(source, parsed, {"b": "中文译文可复制。"})
    assert RENDERER_REVISION == "9"
    assert mapping["renderer_revision"] == "9"
    assert mapping["font_receipt"]["sha256"] == BUNDLED_FONT_SHA256
    assert mapping["font_receipt"]["deterministic"] is True
    # A TrueType subset must actually be embedded, not merely referenced.
    assert b"/FontFile2" in pdf
    with pdfplumber.open(__import__("io").BytesIO(pdf)) as rendered:
        text = "".join(page.extract_text() or "" for page in rendered.pages)
    assert "中文译文可复制" in text.replace(" ", "")


def test_a_character_no_font_supplies_is_refused(tmp_path):
    source = source_pdf(tmp_path)
    parsed = document(block("b", "Original English sentence."))
    # U+0F00 (Tibetan) is absent from both the bundled CJK font and the DejaVu
    # symbol fallback, so it must be refused rather than drawn as .notdef.
    with pytest.raises(ValueError, match="字体缺少字符"):
        render_translation(source, parsed, {"b": "无法排版的字符 \u0f00"})


def test_wheel_packaging_keeps_shiping_the_font_assets():
    """Hatchling only honours ``data/`` ignore rules when a repository is present.

    With ``.git`` the bundled font was dropped from the wheel; without ``.git`` (the
    Docker build context) a force-include duplicated it and the build failed. VCS
    filtering must stay off so the package walk ships the assets exactly once.
    """
    config = tomllib.loads((REPO / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    build = config["tool"]["hatch"]["build"]
    assert build.get("ignore-vcs") is True
    assert "force-include" not in build.get("targets", {}).get("wheel", {})
    assert (REPO / "backend/src/paper_assistant/exports/data/wqy-zenhei.ttc").is_file()
