from types import SimpleNamespace

import pytest

from paper_assistant.retrieval import reranker


def test_ranks_only_first_sixteen(monkeypatch):
    ids = [str(i) for i in range(21)]
    calls = []

    def predict(pairs, **kwargs):
        calls.append(pairs)
        return list(range(len(pairs)))

    monkeypatch.setattr(reranker, "_available_bytes", lambda: 4 * 1024**3)
    monkeypatch.setattr(reranker, "_model", lambda: SimpleNamespace(predict=predict))
    result, state = reranker.rank_candidates("表三", ids, lambda key: "text " + key)
    assert result == list(reversed(ids[:16])) + ids[16:]
    assert state == "applied"
    assert calls == [[("表三", "text " + i) for i in ids[:16]]]


@pytest.mark.parametrize("failure", ["memory", "unavailable", "invalid_scores"])
def test_fallback_preserves_order(failure, monkeypatch):
    def model():
        if failure == "unavailable":
            raise OSError("missing snapshot")
        return SimpleNamespace(predict=lambda *args, **kwargs: [float("nan"), 1])

    monkeypatch.setattr(reranker, "_model", model)
    monkeypatch.setattr(reranker, "_available_bytes", lambda: 0 if failure == "memory" else 4*1024**3)
    result, state = reranker.rank_candidates("query", ["a","b"], str)
    assert result == ["a","b"] and state == failure
