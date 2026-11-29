"""Build visible prose exclusively from validated, explicitly classified claims."""

from paper_assistant.schemas.evidence import Claim, ClaimParagraph

INSUFFICIENT_TEXT = "证据不足：当前选定论文中没有可支撑该问题的原文片段。"


def claim_paragraphs(claims: list[Claim]) -> list[ClaimParagraph]:
    return [ClaimParagraph(text=claim.text, claim_ids=[claim.id], kind=claim.kind,
                           support_status=claim.support_status) for claim in claims]


def render_claims(claims: list[Claim], *, limit: int = 8000) -> str:
    lines: list[str] = []
    used = 0
    for claim in claims:
        labels = []
        if claim.kind == "interpretation":
            labels.append("解释")
        elif claim.kind == "hypothesis":
            labels.append("假设")
        if claim.support_status == "partial":
            labels.append("部分支持")
        text = (f"[{' / '.join(labels)}] " if labels else "") + claim.text
        if used + len(text) + 2 > limit:
            break
        lines.append(text)
        used += len(text) + 2
    return "\n\n".join(lines) or INSUFFICIENT_TEXT
