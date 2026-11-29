"""Recompute comparison groups using only the surviving validated cells."""

import re
from collections import Counter

from paper_assistant.schemas.review import MatrixRow


def regroup_matrix(rows: list[MatrixRow]) -> list[MatrixRow]:
    def group(row: MatrixRow) -> str | None:
        values = [re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "-", row.cells.get(key, "").strip().lower()).strip("-")
                  for key in ("dataset", "metric")]
        return "|".join(values) if all(values) else None

    keys = [group(row) for row in rows]
    counts = Counter(key for key in keys if key)
    return [row.model_copy(update={
        "group_key": key,
        "comparability": "unknown" if key is None else (
            "comparable" if counts[key] >= 2 else "not_comparable"
        ),
    }) for row, key in zip(rows, keys, strict=True)]
