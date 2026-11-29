"""Multi-paper review: cards, matrix, themes, blueprints and sections.

Rules (design section 11.3):

* the corpus is frozen: only the selected papers/versions are retrieved;
* numbers from different datasets or protocols are never ranked against each other;
  the matrix records a comparability status instead of a leaderboard;
* section prose is rendered from validated claims; discarded draft prose is
  never used as an independent path to the reader or export.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import Field

from paper_assistant.core.ids import new_id
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.providers.protocols import (
    GenerationBudget,
    LLMProvider,
    ModelMessage,
)
from paper_assistant.research.citations import CitationService
from paper_assistant.research.comparison import regroup_matrix
from paper_assistant.research.context import build_context
from paper_assistant.research.presentation import INSUFFICIENT_TEXT, claim_paragraphs, render_claims
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import Claim, EvidenceRef
from paper_assistant.schemas.review import (
    CardDraft,
    MatrixRow,
    PaperCard,
    ReviewDocument,
    ReviewSection,
    SectionDraft,
    ThemeDraft,
)

logger = get_logger(__name__)

MAX_CARDS = 12
MAX_THEMES = 5
MAX_THEME_EVIDENCE = 12


class ThemeListDraft(Contract):
    themes: list[ThemeDraft] = Field(default_factory=list)


@dataclass
class _Context:
    cards: list[PaperCard] = field(default_factory=list)
    evidence: list[EvidenceRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    snapshot_id: str | None = None
    version_ids: set[str] = field(default_factory=set)
    source_by_version: dict[str, str] = field(default_factory=dict)
    usage: dict[str, int] = field(
        default_factory=lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "llm_calls": 0,
        }
    )


class ReviewService:
    def __init__(
        self,
        retrieval: RetrievalService,
        provider: LLMProvider,
        *,
        citations: CitationService | None = None,
        documents: DocumentService | None = None,
        retry_unknown_evidence: bool = True,
    ) -> None:
        self._retrieval = retrieval
        self._provider = provider
        self._citations = citations or CitationService(documents)
        # Real models sometimes cite ids from memory; one bounded retry with the valid id
        # list recovers the card. Tests that pin "invalid card is dropped" disable it.
        self._retry_unknown_evidence = retry_unknown_evidence

    def build(
        self,
        topic: str,
        *,
        project_id: str,
        paper_ids: list[str],
        revision: int = 1,
    ) -> ReviewDocument:
        context = self._collect(project_id, paper_ids, topic)
        if not context.cards:
            return ReviewDocument(
                review_id=new_id(),
                project_id=project_id,
                topic=topic,
                corpus_snapshot_id=context.snapshot_id,
                revision=revision,
                evidence=context.evidence,
                warnings=[
                    *context.warnings,
                    "no paper cards could be built from the selected corpus",
                ],
            )

        matrix = self._matrix(context.cards)
        themes = self._themes(topic, context)
        sections = self._sections(themes, context, topic)
        evidence_map = {
            claim.id: list(claim.evidence_ids)
            for section in sections
            for claim in section.claims
        }

        warnings = list(context.warnings)
        if any(row.comparability == "not_comparable" for row in matrix):
            warnings.append(
                "some papers report different datasets/protocols; they are marked not_comparable"
            )

        return ReviewDocument(
            review_id=new_id(),
            project_id=project_id,
            topic=topic,
            corpus_snapshot_id=context.snapshot_id,
            revision=revision,
            matrix=matrix,
            themes=[theme.title for theme in themes],
            evidence_map=evidence_map,
            sections=sections,
            evidence=context.evidence,
            warnings=warnings,
            usage=context.usage,
        )

    # --- cards ------------------------------------------------------------
    def _collect(self, project_id: str, paper_ids: list[str], topic: str) -> _Context:
        context = _Context()
        context.source_by_version = self._retrieval.allowed_versions(project_id, paper_ids)
        for paper_id in paper_ids[:MAX_CARDS]:
            bundle = self._retrieval.search(
                topic, project_id=project_id, paper_ids=[paper_id], top_k=4
            )
            card_context = build_context(bundle)
            if card_context.insufficient:
                context.warnings.append(f"{paper_id}: no evidence retrieved; card skipped")
                continue
            context.snapshot_id = context.snapshot_id or card_context.snapshot_id
            context.version_ids |= card_context.version_ids
            context.evidence.extend(card_context.evidence)

            valid_ids = [item.evidence_id for item in card_context.evidence][:20]
            reminder = ""
            for _attempt in range(2):
                response = self._provider.generate_structured(
                    [
                        ModelMessage.system(
                            "Build a comparison card from the evidence. Cite evidence ids for "
                            "every field you fill; leave a field null when the text does not say. "
                            "Use only ids that appear in the evidence block, never ids from memory."
                        ),
                        ModelMessage.user(
                            f"Topic: {topic}\nPaper: {paper_id}\n"
                            f"Evidence:\n{card_context.prompt_block()}{reminder}"
                        ),
                    ],
                    CardDraft,
                    budget=GenerationBudget(max_output_tokens=900, max_repairs=1),
                    schema_name="CardDraft",
                )
                context.usage = _add_usage(context.usage, response.usage.model_dump())
                draft = response.data
                fields = {name: getattr(draft, name) for name in (
                    "question", "method", "dataset", "metric", "headline_result",
                )}
                field_claims = [Claim(id=name, text=value, kind="reported_fact",
                                      evidence_ids=draft.evidence_ids,
                                      support_status="supported" if draft.evidence_ids else "unsupported")
                                for name, value in fields.items() if value]
                field_check = self._citations.validate(
                    field_claims, card_context.evidence, corpus_version_ids=card_context.version_ids,
                    source_by_version=context.source_by_version,
                )
                cited_unknown = any(
                    "unknown evidence ids" in finding
                    for finding in field_check.report.findings
                )
                if (
                    not cited_unknown
                    or _attempt == 1
                    or not self._retry_unknown_evidence
                ):
                    break
                reminder = (
                    "\n\nYour previous answer cited ids that are not in the evidence. "
                    "Use ONLY these ids: " + ", ".join(valid_ids)
                )
            valid_fields = set(field_check.valid_claim_ids)
            field_evidence = {name: list(draft.evidence_ids) for name in valid_fields}
            context.warnings.extend(field_check.report.findings)
            evidence_ids = list(draft.evidence_ids) if valid_fields else []
            context.cards.append(
                PaperCard(
                    paper_id=paper_id,
                    question=draft.question if "question" in valid_fields else None,
                    method=draft.method if "method" in valid_fields else None,
                    dataset=draft.dataset if "dataset" in valid_fields else None,
                    metric=draft.metric if "metric" in valid_fields else None,
                    headline_result=draft.headline_result if "headline_result" in valid_fields else None,
                    limitations=[],
                    evidence_ids=evidence_ids,
                    field_evidence_ids=field_evidence,
                )
            )
        return context

    # --- matrix -----------------------------------------------------------
    def _matrix(self, cards: list[PaperCard]) -> list[MatrixRow]:
        rows: list[MatrixRow] = []
        for card in cards:
            rows.append(
                MatrixRow(
                    paper_id=card.paper_id,
                    cells={
                        "question": card.question or "-",
                        "method": card.method or "-",
                        "dataset": card.dataset or "-",
                        "metric": card.metric or "-",
                        "result": card.headline_result or "-",
                    },
                    field_evidence_ids={
                        ("result" if key == "headline_result" else key): value
                        for key, value in card.field_evidence_ids.items()
                    },
                )
            )
        return regroup_matrix(rows)

    # --- themes -----------------------------------------------------------
    def _themes(self, topic: str, context: _Context) -> list[ThemeDraft]:
        summaries = "\n".join(
            f"- {card.paper_id}: question={card.question} method={card.method}"
            for card in context.cards
        )
        response = self._provider.generate_structured(
            [
                ModelMessage.system(
                    "Group the papers into at most five themes by research route, not one "
                    "theme per paper. Do not invent papers or paper ids."
                ),
                ModelMessage.user(f"Topic: {topic}\nCards:\n{summaries}"),
            ],
            ThemeListDraft,
            budget=GenerationBudget(max_output_tokens=800, max_repairs=1),
            schema_name="ThemeListDraft",
        )
        context.usage = _add_usage(context.usage, response.usage.model_dump())
        known = {card.paper_id for card in context.cards}
        themes: list[ThemeDraft] = []
        for index, theme in enumerate(response.data.themes[:MAX_THEMES], start=1):
            themes.append(
                ThemeDraft(
                    title=f"主题 {index}",
                    summary=theme.summary,
                    paper_ids=[item for item in theme.paper_ids if item in known],
                )
            )
        return themes or [
            ThemeDraft(title="Overview", summary=topic, paper_ids=sorted(known))
        ]

    # --- sections ---------------------------------------------------------
    def _sections(
        self, themes: list[ThemeDraft], context: _Context, topic: str
    ) -> list[ReviewSection]:
        sections: list[ReviewSection] = []
        for index, theme in enumerate(themes):
            theme_papers = set(theme.paper_ids)
            theme_evidence = [
                item
                for item in context.evidence
                if not theme_papers or item.source_id in theme_papers
            ]
            if not theme_evidence:
                sections.append(
                    ReviewSection(
                        title=theme.title,
                        blueprint=[],
                        text=INSUFFICIENT_TEXT,
                        warnings=["no evidence for this theme; section kept as a note"],
                    )
                )
                continue

            evidence_text = "\n".join(
                f"[{item.evidence_id}] paper={item.source_id} page={item.page_index}\n"
                f"{item.quote[:300]}"
                for item in theme_evidence[:MAX_THEME_EVIDENCE]
            )
            response = self._provider.generate_structured(
                [
                    ModelMessage.system(
                        "Write one review section for this theme, synthesising the papers "
                        "instead of summarising them one by one. Every reported fact must "
                        "cite the evidence ids provided. Never compare numbers from "
                        "different datasets as if they came from the same experiment."
                    ),
                    ModelMessage.user(
                        f"Topic: {topic}\nTheme: {theme.title}\nSummary: {theme.summary}\n"
                        f"Evidence:\n{evidence_text}"
                    ),
                ],
                SectionDraft,
                # 1500 tokens was truncated on real papers (live: char 4822); the prompt asks for a
            # compact section, the budget gives it room.
            budget=GenerationBudget(max_output_tokens=3000, max_repairs=1),
                schema_name="SectionDraft",
            )
            context.usage = _add_usage(context.usage, response.usage.model_dump())
            draft = response.data
            claims: list[Claim] = [
                claim.model_copy(update={"id": f"sec{index}-{position}"})
                for position, claim in enumerate(draft.claims, start=1)
            ]
            check = self._citations.validate(
                claims,
                theme_evidence,
                corpus_version_ids=context.version_ids,
                source_by_version=context.source_by_version,
            )
            supported = [claim for claim in claims if claim.id in set(check.valid_claim_ids)]
            warnings = list(check.report.findings)
            if len(supported) < len(claims):
                warnings.append(
                    f"{len(claims) - len(supported)} claim(s) dropped: citations did not validate"
                )
            sections.append(
                ReviewSection(
                    title=theme.title,
                    blueprint=[f"papers: {', '.join(theme.paper_ids) or '-'}"],
                    text=render_claims(supported, limit=6000),
                    claims=supported,
                    paragraphs=claim_paragraphs(supported),
                    warnings=warnings,
                )
            )
        return sections


def _add_usage(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
    keys = set(left) | set(right)
    return {key: int(left.get(key, 0)) + int(right.get(key, 0)) for key in keys}
