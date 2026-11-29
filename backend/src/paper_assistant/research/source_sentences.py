"""Sentence offsets refer to the uploaded text, including PDF typography spacing."""

import re

_FRACTION_POINT = re.compile(r"(?<=\d)[ \t\u00a0\u202f]+(\.)[ \t\u00a0\u202f]+(?=\d)")
_SENTENCE_END = re.compile(r"""[。！？]|[.!?]["”’)\]]*(?=\s|$)""")


def normalize_decimal_spacing(text: str) -> str:
    """Only for comparing values. Preserve the original quote for display and navigation."""
    return _FRACTION_POINT.sub(".", text)


def sentence_ends(text: str) -> list[int]:
    decimal_points = {match.start(1) for match in _FRACTION_POINT.finditer(text)}
    abbreviations = {m.end()-1 for m in re.finditer(r"\b(?:e\.\s*g|i\.\s*e)\.", text,re.I)}
    return [match.end() for match in _SENTENCE_END.finditer(text) if match.start() not in decimal_points|abbreviations]
