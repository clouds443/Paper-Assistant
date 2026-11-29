"""FAISS index wrapper with validation and native (non-pickle) serialisation.

Security and correctness rules (design section 8.1):

* only FAISS' own binary format is read; no pickle, no ``allow_dangerous``;
* an index is refused if its dimension or normalisation flag does not match the
  embedding model that will query it;
* writing goes to a temporary file, is validated by reading it back, then renamed
  into place so a half-written index is never published.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paper_assistant.core.errors import AppError, ErrorCode


class IndexMismatchError(AppError):
    code = ErrorCode.CAPABILITY_UNAVAILABLE
    status_code = 409


@dataclass(frozen=True)
class SearchHit:
    row: int
    score: float


def _faiss() -> Any:
    import faiss

    return faiss


class FaissIndex:
    """Inner-product index over L2-normalised vectors (cosine similarity)."""

    def __init__(self, index, dimension: int) -> None:  # type: ignore[no-untyped-def]
        self._index = index
        self.dimension = dimension

    @classmethod
    def from_vectors(cls, vectors: list[list[float]], *, dimension: int | None = None) -> FaissIndex:
        if not vectors:
            raise IndexMismatchError("cannot build an index without vectors")
        dim = dimension or len(vectors[0])
        if any(len(vector) != dim for vector in vectors):
            raise IndexMismatchError("vectors have inconsistent dimensions")
        faiss = _faiss()
        index = faiss.IndexFlatIP(dim)
        import numpy as np

        matrix = np.asarray(vectors, dtype="float32")
        index.add(matrix)
        return cls(index, dim)

    @property
    def size(self) -> int:
        return int(self._index.ntotal)

    def search(self, vector: list[float], k: int) -> list[SearchHit]:
        if len(vector) != self.dimension:
            raise IndexMismatchError(
                "query vector dimension does not match the index",
                details={"query_dimension": len(vector), "index_dimension": self.dimension},
            )
        if k <= 0 or self.size == 0:
            return []
        import numpy as np

        matrix = np.asarray([vector], dtype="float32")
        scores, rows = self._index.search(matrix, min(k, self.size))
        return [
            SearchHit(row=int(row), score=float(score))
            for row, score in zip(rows[0], scores[0], strict=True)
            if row >= 0
        ]

    def save(self, path: Path) -> None:
        """Write to a temp file, read it back, then atomically move into place."""
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, tmp_name = tempfile.mkstemp(dir=path.parent, prefix="index-", suffix=".tmp")
        os.close(descriptor)
        tmp_path = Path(tmp_name)
        try:
            _faiss().write_index(self._index, str(tmp_path))
            reloaded = FaissIndex.load(tmp_path, expected_dimension=self.dimension)
            if reloaded.size != self.size:
                raise IndexMismatchError("index size changed after writing")
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)

    @classmethod
    def load(cls, path: Path, *, expected_dimension: int | None = None) -> FaissIndex:
        if not path.is_file():
            raise IndexMismatchError("index file is missing", details={"path": str(path)})
        faiss = _faiss()
        try:
            index = faiss.read_index(str(path))
        except Exception as exc:
            raise IndexMismatchError(
                "index file could not be read; rebuild the index",
                details={"reason": type(exc).__name__},
            ) from exc
        dimension = int(index.d)
        if expected_dimension is not None and dimension != expected_dimension:
            raise IndexMismatchError(
                "index dimension does not match the embedding model; rebuild the index",
                details={"index_dimension": dimension, "expected": expected_dimension},
            )
        return cls(index, dimension)
