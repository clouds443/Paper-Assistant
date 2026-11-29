"""Confirm PDF link targets, printed fallbacks and consent through the preview API."""

from io import BytesIO

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from paper_assistant.agent.resource_requests import preview_resources


def test_preview_restores_annotated_code_and_only_same_column_declarations(
    client, project, document_stack,
):
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter)
    pdf.setTitle("")
    pdf.setFont("Helvetica-Bold", 21)
    pdf.drawCentredString(306, 730, "A Survey of")
    pdf.drawCentredString(306, 705, "Island Habitats")
    pdf.setFont("Helvetica", 10)
    repo = "https://github.com/island-lab/coastal-fields"
    baseline = "https://github.com/example/baseline"
    cited = "https://github.com/example/cited"
    printed = "https://github.com/example/printed"
    wrong = "https://github.com/other/visible"
    pdf.drawString(45, 610, "Our code is available at")
    pdf.drawString(45, 598, wrong)
    pdf.linkURL(repo, (45, 596, 45+pdf.stringWidth(wrong), 607))
    pdf.drawString(330, 610, "We used the baseline from")
    pdf.drawString(330, 598, "this repository.")
    pdf.linkURL(baseline, (330, 596, 402, 607))
    pdf.drawString(45, 560, "Code is available at https://github.com/example")
    pdf.drawString(45, 548, "/printed.")
    pdf.drawString(45, 525, "Their code is available at https://github.com/example/prior-study.")
    pdf.drawString(45, 490, "References")
    pdf.drawString(45, 470, "Our project page: here")
    pdf.linkURL(cited, (127, 468, 155, 478))
    pdf.showPage()
    pdf.save()
    ids = document_stack.ingest(project, output.getvalue())
    response = client.get(
        f"/api/v1/projects/{project}/papers/{ids['paper_id']}/external-resources/preview",
        params={"document_version_id": ids["document_version_id"]},
    )
    assert response.status_code == 200
    preview, links = preview_resources(
        client.app.state.application_runtime, project, ids["paper_id"], ids["document_version_id"]
    )
    assert preview.title == "A Survey of Island Habitats"
    assert preview.source_urls == [repo, printed]
    assert wrong not in {item["url"] for item in links}
    assert {item["url"] for item in links if item["is_reference"]} == {
        baseline, cited, "https://github.com/example/prior-study",
    }
    assert all(item["page"] == 1 for item in links)
    assert preview.requires_confirmation
