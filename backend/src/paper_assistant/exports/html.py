"""Trusted HTML rendering for reports.

Safety decisions (design section 16):

* the template is ours and Jinja2 autoescaping is on; user text is never inserted
  as markup, so ``<script>alert(1)</script>`` becomes visible text;
* there is no remote asset: the stylesheet is local and inline references stay
  relative, so an exported bundle opens offline;
* no JavaScript is generated at all -- formulas/illustrations are static content.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from paper_assistant.schemas.evidence import Claim, EvidenceRef
from paper_assistant.schemas.review import MatrixRow

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"


@dataclass
class SectionView:
    title: str
    paragraphs: list[str] = field(default_factory=list)
    claims: list[dict[str, str]] = field(default_factory=list)


@dataclass
class FigureView:
    path: str
    alt: str
    caption: str


@dataclass
class HtmlBundle:
    html: str
    css: str
    figures: dict[str, bytes] = field(default_factory=dict)


def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(default=True, default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def evidence_locator(evidence: EvidenceRef) -> str:
    page = "摘要级" if evidence.page_index is None else f"第 {evidence.page_index + 1} 页"
    return f"{page} · {evidence.block_id or '-'} · {evidence.evidence_id}"


def claim_view(claim: Claim, evidence_by_id: dict[str, EvidenceRef]) -> dict[str, str]:
    labels = []
    for evidence_id in claim.evidence_ids:
        item = evidence_by_id.get(evidence_id)
        labels.append(
            "摘要级" if item is None or item.page_index is None else f"第 {item.page_index + 1} 页"
        )
    return {
        "kind": claim.kind,
        "support_status": claim.support_status,
        "text": claim.text,
        "evidence_labels": "、".join(dict.fromkeys(labels)) or "无证据",
    }


class HtmlRenderer:
    def __init__(self, template_name: str = "report.html.j2") -> None:
        self._template_name = template_name

    def render(
        self,
        *,
        title: str,
        subtitle: str = "",
        revision_line: str = "",
        summary: str = "",
        sections: list[SectionView] | None = None,
        evidence: list[EvidenceRef] | None = None,
        bibliography: list[str] | None = None,
        warnings: list[str] | None = None,
        figures: list[FigureView] | None = None,
        matrix: list[MatrixRow] | None = None,
        paper_titles: dict[str, str] | None = None,
        language: str = "zh-CN",
        footer: str = "由 Paper Assistant 生成；结论仅基于列出的原文证据。",
    ) -> HtmlBundle:
        environment = _environment()
        template = environment.get_template(self._template_name)
        css = (TEMPLATE_DIR / "report.css").read_text(encoding="utf-8")

        evidence_items = [
            {
                "anchor": f"ev-{index}",
                "quote": item.quote,
                "locator": evidence_locator(item),
            }
            for index, item in enumerate(evidence or [], start=1)
        ]
        markup = template.render(
            language=html.escape(language),
            title=title,
            subtitle=subtitle,
            revision_line=revision_line,
            css_name="report.css",
            summary=summary,
            sections=sections or [],
            evidence=evidence_items,
            bibliography=bibliography or [],
            warnings=warnings or [],
            figures=figures or [],
            matrix=matrix or [],
            paper_titles=paper_titles or {},
            footer=footer,
        )
        return HtmlBundle(html=markup, css=css)
