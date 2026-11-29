"""Reciprocal Rank Fusion for hybrid retrieval.

RRF combines ranked lists without needing comparable scores:

    score(d) = sum_over_lists 1 / (k + rank_i(d))

``k = 60`` is a starting point to be evaluated, not a promise.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_RRF_K = 60


@dataclass(frozen=True)
class RankedItem:
    chunk_id: str
    rank: int
    score: float


def rrf_fuse(
    ranked_lists: dict[str, list[str]],
    *,
    k: int = DEFAULT_RRF_K,
    weights: dict[str, float] | None = None,
) -> list[RankedItem]:
    """Fuse ``{source_name: [chunk_id, ...]}`` into one ranking.

    Rank starts at 1. Items appearing in several lists accumulate score, which is
    how a vector hit and a lexical hit reinforce each other.
    """
    if k <= 0:
        raise ValueError("rrf k must be positive")

    totals: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    for source, items in ranked_lists.items():
        weight = (weights or {}).get(source, 1.0)
        seen: set[str] = set()
        for rank, chunk_id in enumerate(items, start=1):
            if chunk_id in seen:
                continue  # a source may return the same chunk twice; count once
            seen.add(chunk_id)
            totals[chunk_id] = totals.get(chunk_id, 0.0) + weight / (k + rank)
            best_rank[chunk_id] = min(best_rank.get(chunk_id, rank), rank)

    ordered = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    return [
        RankedItem(chunk_id=chunk_id, rank=index, score=round(score, 8))
        for index, (chunk_id, score) in enumerate(ordered, start=1)
    ]
