"""SQLite FTS5 lexical retrieval with CJK-aware tokenisation.

FTS5's ``unicode61`` tokeniser splits on whitespace/punctuation, which treats a
Chinese sentence as one token. To keep Chinese recall usable without shipping a
segmentation model, the indexed column stores latin words plus CJK unigrams and
bigrams; queries are tokenised the same way and OR-ed together.

Rows are scoped by ``index_id`` so a published snapshot never mixes with rows from
another (possibly failed) build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from sqlalchemy import text
from sqlalchemy.orm import Session

from paper_assistant.infra.database import Database

_CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_WORD = re.compile(r"[a-z0-9][a-z0-9._-]*")
MAX_TOKENS = 64


@dataclass(frozen=True)
class LexicalHit:
    chunk_id: str
    score: float


def tokenize_for_fts(value: str) -> str:
    """Produce the indexed/tokenised form used on both sides of the match."""
    lowered = value.lower()
    latin = _LATIN_WORD.findall(lowered)
    cjk = _CJK_CHAR.findall(value)
    bigrams = [first + second for first, second in pairwise(cjk)]
    tokens = latin[:MAX_TOKENS] + cjk[:MAX_TOKENS] + bigrams[:MAX_TOKENS]
    seen: set[str] = set()
    ordered: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            ordered.append(token)
    return " ".join(ordered)


def build_match_query(query: str) -> str | None:
    tokenized = tokenize_for_fts(query)
    if not tokenized:
        return None
    parts = [f'"{token}"' for token in tokenized.split(" ") if token]
    return " OR ".join(parts)


class LexicalIndex:
    """Reads/writes the ``chunk_fts`` virtual table."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def replace_version(
        self,
        *,
        document_version_id: str,
        project_id: str,
        index_id: str,
        rows: list[tuple[str, str]],
    ) -> None:
        """Replace this build's FTS rows for one version."""
        with self._database.session() as session:
            session.execute(
                text(
                    "DELETE FROM chunk_fts"
                    " WHERE document_version_id = :version_id AND index_id = :index_id"
                ),
                {"version_id": document_version_id, "index_id": index_id},
            )
            for chunk_id, chunk_text in rows:
                session.execute(
                    text(
                        "INSERT INTO chunk_fts"
                        " (chunk_id, document_version_id, project_id, index_id, tokens)"
                        " VALUES (:chunk_id, :version_id, :project_id, :index_id, :tokens)"
                    ),
                    {
                        "chunk_id": chunk_id,
                        "version_id": document_version_id,
                        "project_id": project_id,
                        "index_id": index_id,
                        "tokens": tokenize_for_fts(chunk_text),
                    },
                )

    @staticmethod
    def delete_index_in_session(
        session: Session, index_id: str, *, project_id: str | None = None,
    ) -> None:
        """Join the caller's transaction when deleting Chunk and FTS together."""
        query = "DELETE FROM chunk_fts WHERE index_id = :index_id"
        parameters = {"index_id": index_id}
        if project_id is not None:
            query += " AND project_id = :project_id"
            parameters["project_id"] = project_id
        session.execute(text(query), parameters)

    def delete_index(self, index_id: str) -> None:
        with self._database.session() as session:
            self.delete_index_in_session(session, index_id)

    def search(
        self,
        query: str,
        *,
        project_id: str,
        index_id: str,
        allowed_version_ids: list[str],
        limit: int = 30,
    ) -> list[LexicalHit]:
        """BM25 search restricted to one index snapshot and the allowed versions."""
        match = build_match_query(query)
        if match is None or not allowed_version_ids:
            return []
        placeholders = ", ".join(f":v{index}" for index in range(len(allowed_version_ids)))
        parameters: dict[str, object] = {
            "match": match,
            "project_id": project_id,
            "index_id": index_id,
            "limit": limit,
        }
        for index, version_id in enumerate(allowed_version_ids):
            parameters[f"v{index}"] = version_id

        statement = text(
            "SELECT chunk_id, bm25(chunk_fts) AS score FROM chunk_fts"
            " WHERE chunk_fts MATCH :match AND project_id = :project_id"
            " AND index_id = :index_id"
            f" AND document_version_id IN ({placeholders})"
            " ORDER BY score LIMIT :limit"
        )
        with self._database.session() as session:
            rows = session.execute(statement, parameters).all()
        return [LexicalHit(chunk_id=str(row[0]), score=float(row[1])) for row in rows]
