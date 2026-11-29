"""Deterministic minimal PDF builder for tests.

The project must not depend on redistributing third-party papers, so fixtures are
generated here: each page is a raw content stream with explicit text coordinates
(and optional rotation or image-only content). That keeps layout assertions exact
and the licence situation trivial.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

PAGE_WIDTH = 612
PAGE_HEIGHT = 792


@dataclass
class PdfTextLine:
    x: float
    y: float  # baseline in PDF coordinates (origin bottom-left)
    text: str
    size: float = 12


@dataclass
class PdfPageSpec:
    lines: list[PdfTextLine] = field(default_factory=list)
    rotation: int = 0
    image_only: bool = False
    # Visible area smaller than the page: used by the abnormal-PDF acceptance tests.
    cropbox: tuple[float, float, float, float] | None = None
    # Draw the text with a CID font whose ToUnicode map was stripped.
    cid_text: bool = False


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def _content_stream(page: PdfPageSpec) -> bytes:
    parts = ["q"]
    if page.image_only:
        # A filled rectangle stands in for a scanned page image: no text at all.
        parts.append("0.25 0.30 0.45 rg 90 320 430 300 re f")
    parts.append("Q")
    if page.lines:
        parts.append("BT")
        for line in page.lines:
            parts.append(f"/F1 {line.size} Tf")
            parts.append(f"1 0 0 1 {line.x} {line.y} Tm")
            parts.append(f"({_escape(line.text)}) Tj")
        parts.append("ET")
    return "\n".join(parts).encode("latin-1")


def build_pdf(pages: list[PdfPageSpec]) -> bytes:
    """Serialise ``pages`` into a valid, uncompressed PDF byte string."""
    objects: list[bytes] = []
    # 1: catalog, 2: pages, 3: font
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"")  # filled in once page object numbers are known
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")

    page_object_numbers: list[int] = []
    for page in pages:
        stream = _content_stream(page)
        content_number = len(objects) + 1
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page_number = len(objects) + 1
        rotate = f" /Rotate {page.rotation}" if page.rotation else ""
        crop = (f" /CropBox [{' '.join(str(value) for value in page.cropbox)}]"
                if page.cropbox else "")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d]%s%s"
            b" /Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>"
            % (PAGE_WIDTH, PAGE_HEIGHT, rotate.encode("latin-1"), crop.encode("latin-1"), content_number)
        )
        page_object_numbers.append(page_number)

    kids = b" ".join(b"%d 0 R" % number for number in page_object_numbers)
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_object_numbers))

    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % index)
        out.write(body)
        out.write(b"\nendobj\n")

    xref_position = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objects) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, xref_position)
    )
    return out.getvalue()


def simple_two_page_pdf() -> bytes:
    """Page 2 (index 1) contains the acceptance sentence used across tests."""
    return build_pdf(
        [
            PdfPageSpec(
                lines=[
                    PdfTextLine(72, 720, "Paper Assistant Test Document", size=16),
                    PdfTextLine(72, 690, "1 Introduction", size=13),
                    PdfTextLine(72, 660, "This is the first page body text."),
                    PdfTextLine(72, 640, "It describes the research question."),
                ]
            ),
            PdfPageSpec(
                lines=[
                    PdfTextLine(72, 720, "2 Experiments", size=13),
                    PdfTextLine(72, 690, "Accuracy is 91.2 percent."),
                    PdfTextLine(72, 660, "We compare against the baseline."),
                ]
            ),
        ]
    )


def two_column_pdf() -> bytes:
    left = [
        PdfTextLine(72, 700, "Left column line one."),
        PdfTextLine(72, 680, "Left column line two."),
        PdfTextLine(72, 660, "Left column line three."),
    ]
    right = [
        PdfTextLine(330, 700, "Right column line one."),
        PdfTextLine(330, 680, "Right column line two."),
        PdfTextLine(330, 660, "Right column line three."),
    ]
    return build_pdf([PdfPageSpec(lines=left + right)])


def rotated_page_pdf() -> bytes:
    return build_pdf(
        [
            PdfPageSpec(
                rotation=90,
                lines=[
                    PdfTextLine(72, 700, "Rotated page heading", size=14),
                    PdfTextLine(72, 670, "Text on a rotated page."),
                ],
            )
        ]
    )


def image_only_page_pdf() -> bytes:
    return build_pdf([PdfPageSpec(image_only=True)])


def mixed_scan_pdf() -> bytes:
    """One text page plus one image-only page: must be reported as partial."""
    return build_pdf(
        [
            PdfPageSpec(lines=[PdfTextLine(72, 700, "Readable page text.")]),
            PdfPageSpec(image_only=True),
        ]
    )


def sectioned_pdf() -> bytes:
    return build_pdf(
        [
            PdfPageSpec(
                lines=[
                    PdfTextLine(72, 720, "Evidence Driven Reading", size=17),
                    PdfTextLine(72, 690, "Abstract", size=13),
                    PdfTextLine(72, 670, "We study evidence tracing in agent workflows."),
                    PdfTextLine(72, 640, "1 Introduction", size=13),
                    PdfTextLine(72, 620, "Retrieval augmented generation is common."),
                    PdfTextLine(72, 590, "1.1 Motivation", size=13),
                    PdfTextLine(72, 570, "Citations must be verifiable."),
                ]
            ),
            PdfPageSpec(
                lines=[
                    PdfTextLine(72, 720, "2 Method", size=13),
                    PdfTextLine(72, 690, "We parse the PDF page by page."),
                    PdfTextLine(72, 660, "3 Results", size=13),
                    PdfTextLine(72, 630, "Accuracy is 91.2 percent."),
                    PdfTextLine(72, 600, "References", size=13),
                    PdfTextLine(72, 570, "[1] A. Author. A Paper. 2020."),
                ]
            ),
        ]
    )


def negation_pdf() -> bytes:
    """Fixture for the translation guard: negation + a specific number."""
    return build_pdf(
        [
            PdfPageSpec(
                lines=[
                    PdfTextLine(72, 720, "4 Results", size=13),
                    PdfTextLine(
                        72,
                        690,
                        "The proposed method is not significantly better than the baseline.",
                    ),
                    PdfTextLine(72, 660, "Accuracy is 91.2 percent on the test split."),
                ]
            )
        ]
    )


def encrypted_pdf() -> bytes:
    """A password-protected PDF (empty user password is NOT accepted as openable)."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(simple_two_page_pdf()))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(user_password="secret", owner_password="secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def corrupted_pdf() -> bytes:
    payload = bytearray(simple_two_page_pdf())
    # Break the cross-reference table and truncate the file.
    return bytes(payload[: len(payload) // 3])


def not_a_pdf() -> bytes:
    return b"GIF89a this is definitely not a pdf"
