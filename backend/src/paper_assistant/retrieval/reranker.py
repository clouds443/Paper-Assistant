"""Optional CPU reranking of already-authorized retrieval candidates."""

import math
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

import psutil  # type: ignore[import-untyped]

MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
CANDIDATES = 16
_INFERENCE_LOCK = threading.Lock()


def _available_bytes() -> int:
    available = int(psutil.virtual_memory().available)
    # Docker's host-level MemAvailable can exceed its own cgroup v2 limit.
    root = Path("/sys/fs/cgroup")
    try:
        limit = (root / "memory.max").read_text().strip()
        if limit != "max":
            available = min(available, int(limit) - int((root / "memory.current").read_text()))
    except (OSError, ValueError):
        pass
    return available


@lru_cache(maxsize=1)
def _load_model() -> Any:
    from sentence_transformers import CrossEncoder

    return CrossEncoder(MODEL, revision=REVISION, device="cpu", local_files_only=True,
                        trust_remote_code=False, max_length=512)


def _model() -> Any:
    return _load_model()


def rank_candidates(query: str, ids: list[str], passage: Callable[[str], str]) -> tuple[list[str], str]:
    """Keep stable tie order, preserve the tail, and fall back atomically on failure."""
    if len(ids) < 2:
        return ids, "too_few_candidates"
    with _INFERENCE_LOCK:
        try:
            # A cached model only needs headroom for the next batch.
            headroom_mib = 512 if _load_model.cache_info().currsize else 1536
            if _available_bytes() < headroom_mib * 1024**2:
                _load_model.cache_clear()
                return ids, "memory"
            head = ids[:CANDIDATES]
            scores = _model().predict([(query, passage(key)) for key in head],
                                      batch_size=4, show_progress_bar=False)
            if len(scores) != len(head) or any(not math.isfinite(score) for score in scores):
                return ids, "invalid_scores"
            order = sorted(range(len(head)), key=lambda i: -float(scores[i]))
            return [head[i] for i in order] + ids[CANDIDATES:], "applied"
        except MemoryError:
            return ids, "memory"
        except (ImportError, OSError, TypeError, ValueError, RuntimeError):
            return ids, "unavailable"
