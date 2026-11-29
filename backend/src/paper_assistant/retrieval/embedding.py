"""Embedding providers.

The interface deliberately keeps model identity, revision and dimension explicit:
two models with the same dimension must never share an index (design section 8.1).
"""

from __future__ import annotations

import hashlib
import math
from threading import Lock
from typing import Any, Protocol

from paper_assistant.core.logging import get_logger

logger = get_logger(__name__)
# Transformers temporarily changes module initialization while loading weights.
# Keep concurrent cold loads in this process out of each other's initialization.
_MODEL_LOAD_LOCK = Lock()

# E5-family models expect task prefixes; they are recorded so a rebuild is forced
# if the convention changes.
E5_PREFIXES = ("e5", "multilingual-e5", "intfloat/e5", "intfloat/multilingual-e5")


def uses_e5_prefix(model_id: str) -> bool:
    lowered = model_id.lower()
    return any(marker in lowered for marker in E5_PREFIXES)


class EmbeddingProvider(Protocol):
    """What retrieval needs from an embedding backend."""

    @property
    def model_id(self) -> str: ...

    @property
    def revision(self) -> str | None: ...

    @property
    def dimension(self) -> int: ...

    @property
    def normalized(self) -> bool: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FakeEmbeddingProvider:
    """Deterministic, dependency-free embeddings for tests.

    Bag-of-token hashing into ``dimension`` buckets, L2 normalised, so identical
    text always yields identical vectors and lexical overlap produces similarity.
    """

    model_id = "fake-hashing-embedding"
    revision: str | None = "test"
    normalized = True

    def __init__(self, dimension: int = 64) -> None:
        if dimension <= 0:
            raise ValueError("dimension must be positive")
        self.dimension = dimension

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = _tokens(text)
        if not tokens:
            # Avoid zero vectors: FAISS inner product would score everything 0.
            vector[0] = 1.0
            return vector
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]


class SentenceTransformerEmbeddingProvider:
    """Local sentence-transformers model, loaded lazily.

    Import and model load happen on first use so that importing the API never
    downloads anything.
    """

    normalized = True

    def __init__(
        self,
        model_id: str = "intfloat/multilingual-e5-small",
        *,
        revision: str | None = None,
        device: str = "cpu",
        batch_size: int = 32,
        query_prefix: str | None = None,
        document_prefix: str | None = None,
    ) -> None:
        self.model_id = model_id
        self.revision = revision
        self._device = device
        self._batch_size = batch_size
        if uses_e5_prefix(model_id):
            self._query_prefix = "query: " if query_prefix is None else query_prefix
            self._document_prefix = "passage: " if document_prefix is None else document_prefix
        else:
            self._query_prefix = query_prefix or ""
            self._document_prefix = document_prefix or ""
        self._model: Any = None
        self._dimension: int | None = None

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        with _MODEL_LOAD_LOCK:
            if self._model is not None:
                return self._model
            from sentence_transformers import SentenceTransformer

            logger.info(
                "embedding_model_loading",
                extra={"event_type": "embedding.load", "skill_id": self.model_id},
            )
            model = SentenceTransformer(
                self.model_id,
                revision=self.revision,
                device=self._device,
            )
            dimension = model.get_sentence_embedding_dimension()
            if dimension is None:  # pragma: no cover - defensive
                raise RuntimeError(f"could not determine embedding dimension for {self.model_id}")
            self._dimension = int(dimension)
            self._model = model
        return self._model

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self._load()
        assert self._dimension is not None
        return self._dimension

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        prepared = [f"{self._document_prefix}{text}" for text in texts]
        vectors = model.encode(
            prepared,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [list(map(float, vector)) for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        model = self._load()
        vector = model.encode(
            [f"{self._query_prefix}{text}"],
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )[0]
        return list(map(float, vector))

    def fingerprint(self) -> dict[str, str | int | bool | None]:
        return {
            "model_id": self.model_id,
            "revision": self.revision,
            "dimension": self.dimension,
            "normalized": self.normalized,
            "query_prefix": self._query_prefix,
            "document_prefix": self._document_prefix,
        }


def build_embedding_provider(settings, *, fake: bool = False) -> EmbeddingProvider:  # type: ignore[no-untyped-def]
    """Construct the provider described by settings (never loads the model here)."""
    if fake or settings.embedding_provider == "fake":
        return FakeEmbeddingProvider()
    return SentenceTransformerEmbeddingProvider(
        settings.embedding_model,
        revision=settings.embedding_revision,
        device=settings.embedding_device,
        batch_size=settings.embedding_batch_size,
    )


def _tokens(text: str) -> list[str]:
    import re

    latin = re.findall(r"[a-z0-9]+", text.lower())
    cjk = re.findall(r"[\u4e00-\u9fff]", text)
    return latin + cjk
