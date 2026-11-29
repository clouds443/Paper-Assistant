"""Conservative PDF line-wrap repair with reversible source-character offsets."""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def lexical_words() -> frozenset[str]:
    data = Path(__file__).with_name("data")
    receipt = json.loads((data / "lexicon.json").read_text(encoding="utf-8"))
    raw = (data / "cmudict-words.txt").read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["words_sha256"]:
        raise ValueError("Pinned line-wrap lexicon checksum mismatch")
    return frozenset(raw.decode("utf-8").splitlines())


def lexicon_sha256() -> str:
    data = Path(__file__).with_name("data") / "lexicon.json"
    return str(json.loads(data.read_text(encoding="utf-8"))["words_sha256"])


def normalization_omissions(raw: str) -> set[int]:
    # Soft hyphens are layout controls. A semantic minus sign is never removed.
    omitted = {i for i, character in enumerate(raw) if character == "\u00ad"}
    for match in re.finditer(r"\u00ad[ \t]*\r?\n[ \t]*(?=[a-z])", raw):
        omitted.update(range(match.start(), match.end()))
    if "-" not in raw:
        return omitted
    origin = [i for i in range(len(raw)) if i not in omitted]
    visible = "".join(raw[i] for i in origin)
    for match in re.finditer(r"(?P<left>[A-Za-z]{2,})-(?P<space>[ \t]*\r?\n[ \t]*)(?P<right>[a-z]{2,})", visible):
        left, right = match["left"].lower(), match["right"].lower()
        # An uncertain hard hyphen stays; only the physical wrap whitespace goes.
        omitted.update(origin[i] for i in range(match.start("space"), match.end("space")))
        words = lexical_words()
        if left+right in words and left+"-"+right not in words:
            omitted.add(origin[match.start("space")-1])
    return omitted
