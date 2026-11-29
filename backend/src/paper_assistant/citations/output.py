"""Bound prompt-visible citation output without changing stored source facts."""
from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.schemas.citation_tools import CitationChainResult
from paper_assistant.schemas.citations import CitationMentionView


def _thin_mention(mention: CitationMentionView) -> bool:
    if mention.page_rects:
        mention.page_rects = []
    elif len(mention.context_spans) > 1:
        mention.context_spans.pop()
    elif mention.context_spans and len(mention.context_spans[0].quote) > 1600:
        span = mention.context_spans[0]
        mention.context_spans[0] = span.model_copy(update={
            "quote": span.quote[:1600], "end_char": span.start_char+1600})
    elif mention.context_spans:
        mention.context_spans = []
    elif mention.diagnostics:
        mention.diagnostics = []
    else:
        return False
    return True


def bound_result(result: CitationChainResult, max_chars: int = 11000) -> CitationChainResult:
    bounded = result.model_copy(deep=True)
    if bounded.network:
        for edge in bounded.network.edges:
            if len(edge.mention_ids) > 50 or len(edge.reference_entry_ids) > 50:
                edge.mention_ids = edge.mention_ids[:50]
                edge.reference_entry_ids = edge.reference_entry_ids[:50]
                kept_mentions = set(edge.mention_ids)
                edge.bibliography = {
                    ref_id: entry for ref_id, entry in edge.bibliography.items()
                    if ref_id in edge.reference_entry_ids
                }
                for entry in edge.bibliography.values():
                    entry.mention_ids = [item for item in entry.mention_ids if item in kept_mentions]
                bounded.truncated = bounded.network.truncated = True
        # Preserve the traversal within the Agent's text budget. Complete raw
        # entries remain available by reference id through the reader API.
        if len(bounded.model_dump_json()) > max_chars and any(edge.bibliography for edge in bounded.network.edges):
            for edge in bounded.network.edges:
                edge.bibliography = {}
            bounded.truncated = bounded.network.truncated = True
    while len(bounded.model_dump_json()) > max_chars:
        bounded.truncated = True
        if len(bounded.mentions) > 1:
            bounded.mentions.pop()
        elif bounded.mentions and _thin_mention(bounded.mentions[0]):
            pass
        elif bounded.network and bounded.network.edges:
            bounded.network.truncated = True
            bounded.network.edges.pop()
            used = {id for edge in bounded.network.edges for id in (edge.source, edge.target)}
            bounded.network.nodes = [n for n in bounded.network.nodes if n.id in used]
        elif bounded.network and bounded.network.nodes:
            bounded.network.truncated = True
            bounded.network.nodes.pop()
        elif bounded.detail and _thin_mention(bounded.detail.mention):
            pass
        elif bounded.detail and len(bounded.detail.links) > 1:
            bounded.detail.links.pop()
        elif bounded.detail and bounded.detail.links:
            item = bounded.detail.links[0]
            if item.locations:
                item.locations = []
            elif item.match and item.match.candidate_papers:
                item.match.candidate_papers = []
            elif item.reference:
                # Omit an oversize entry; never silently edit its raw source text.
                item.reference = None
            elif item.match:
                item.match = None
            else:
                bounded.detail.links.pop()
        elif bounded.candidates:
            bounded.candidates.pop()
        elif bounded.locations and bounded.locations[-1].candidate_locations:
            bounded.locations[-1].candidate_locations = []
        elif bounded.locations:
            bounded.locations.pop()
        elif bounded.source.diagnostics:
            bounded.source.diagnostics = []
            if bounded.detail:
                bounded.detail.source.diagnostics = []
        elif bounded.limitations:
            bounded.limitations = []
        else:
            raise ValidationFailedError("citation output identity exceeds its safe budget")
    if bounded.detail and bounded.selected_link_id not in {item.link.id for item in bounded.detail.links}:
        bounded.selected_link_id = None
        bounded.selected_target_paper_id = None
        bounded.selected_target_document_version_id = None
    return bounded
