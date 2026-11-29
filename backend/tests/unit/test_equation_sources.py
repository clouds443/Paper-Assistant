from reportlab.pdfgen.canvas import Canvas

from paper_assistant.documents.parser import PdfParser
from paper_assistant.research.equation_sources import extract_equation_sources


def test_repeated_labels_in_columns_and_pages_keep_each_physical_identity(tmp_path):
    path = tmp_path / "repeated.pdf"
    c = Canvas(str(path), pagesize=(600, 800))
    for _ in range(2):
        for left, expression in [(40, "x = y"), (335, "u = v")]:
            c.setFont("Times-Roman", 10)
            c.drawString(left, 700, "The model has this characteristic relation.")
            c.drawString(left + 30, 675, expression)
            c.drawString(left + 154, 675, "(1)")
            c.drawString(left, 650, "where both terms denote scalars.")
        c.showPage()
    c.save()
    parsed = PdfParser().parse(path, "v1")
    refs = extract_equation_sources(path, parsed, "paper")
    assert [r.equation_locator.latex for r in refs] == ["x=y", "u=v"] * 2
    assert [r.page_index for r in refs] == [0, 0, 1, 1]
    assert len({r.evidence_id for r in refs}) == 4
    for ref in refs:
        assert all((parsed.block(k).bbox.x0 < 300) == (ref.bbox.x0 < 300)
                   for k in ref.equation_locator.context_block_ids)
    second_version = parsed.model_copy(update={"document_version_id": "v2"})
    other = extract_equation_sources(path, second_version, "paper")
    assert refs[0].evidence_id.replace("eq:v1:", "eq:v2:") != other[0].evidence_id
    assert not extract_equation_sources(path, parsed.model_copy(update={"ocr_pages": [0, 1]}), "paper")


def test_raster_display_beside_native_number_preserves_pixels_without_guessing_math(tmp_path):
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader

    path = tmp_path / "raster-display.pdf"
    image = Image.new("RGB", (225, 40), "white")
    ImageDraw.Draw(image).text((8, 8), "y = x + 1", fill="black")
    c = Canvas(str(path), pagesize=(600, 800))
    c.drawString(40, 710, "The model uses the following equation for this quantity.")
    c.drawImage(ImageReader(image), 100, 664, 155, 24)
    c.drawString(278, 672, "(3)")
    c.drawString(40, 635, "Here the variable x is the observed signal.")
    c.save()
    parsed = PdfParser().parse(path, "frozen-v1")
    (ref,) = extract_equation_sources(path, parsed, "paper")
    assert ref.equation_locator.label == "3" and ref.equation_locator.precision == "region"
    assert not ref.equation_locator.latex
    assert ref.bbox.x0 <= 100 and ref.bbox.x1 > 278
    assert ref.bbox.y0 <= 112 and ref.bbox.y1 >= 136
