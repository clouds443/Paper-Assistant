"""Deterministic checks for explicit prose identifiers, not semantic validation."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_MANTISSA = r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
_EXPONENT = r"(?:[eE]\s*[+-]?\d+|\s*[×x*·]\s*10\s*\^?\s*[+-]?\d+)"
_NUMBER = rf"{_MANTISSA}(?:{_EXPONENT})?"
_NUMBER_TOKEN = re.compile(rf"(?<![A-Za-z0-9_.]){_NUMBER}(?![A-Za-z0-9_])")
_UNIT_ALIASES = {
    "m/s": (r"m\s*/\s*s", r"meters?\s+per\s+second", r"metres?\s+per\s+second",
            r"米\s*(?:/|每)\s*秒"),
    "kg": (r"kg", r"kilograms?", r"千克", r"公斤"),
    "cm": (r"cm", r"centimeters?", r"centimetres?", r"厘米"),
    "mm": (r"mm", r"millimeters?", r"millimetres?", r"毫米"),
    "s": (r"s", r"seconds?", r"秒"),
    "Hz": (r"Hz", r"hertz", r"赫兹"),
    "%": (r"%", r"percent", r"per\s+cent"),
    "degrees": (r"°", r"degrees?", r"度"),
}
_UNIT_PATTERNS = [
    (unit, re.compile(rf"(?<![A-Za-z0-9_.])(?P<value>{_NUMBER})\s*\(?\s*"
                      rf"(?:{'|'.join(aliases)})(?![A-Za-z])", re.IGNORECASE))
    for unit, aliases in _UNIT_ALIASES.items()
]
_CHINESE_PERCENT = re.compile(rf"百分之\s*(?P<value>{_NUMBER})")
_CITATION = re.compile(r"\[\s*(\d+(?:\s*(?:,|-)\s*\d+)*)\s*\]")
_VARIABLE = re.compile(
    r"\b(?:variable|time\s*step)\s+[\"'`]?([A-Za-z](?:_[A-Za-z0-9]+|\d+)?)"
    r"(?![A-Za-z0-9_])|\b([A-Za-z](?:_[A-Za-z0-9]+|\d+)?)[-\s]beam\b",
    re.IGNORECASE,
)


def _normalise(text: str) -> str:
    # PDF word extraction spaces decimal points; Chinese list punctuation
    # must remain a separator even after NFKC converts it to an ASCII comma.
    text = re.sub(r"(?<=\d)[ \t]+\.[ \t]+(?=\d)", ".", text)
    text = re.sub(r"[，、]", ", ", text)
    return (unicodedata.normalize("NFKC", text)
            .replace("−", "-").replace("–", "-").replace("‑", "-")
            .replace("【", "[").replace("】", "]"))


def _value(text: str) -> Decimal | None:
    cleaned = re.sub(r"\s+", "", text).replace(",", "")
    cleaned = re.sub(r"[×x*·]10\^?", "e", cleaned)
    try:
        # Decimal comparisons preserve exact decimal/scientific equivalence.
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def normalise_scientific(text: str) -> str:
    """Compare equivalent exponent spellings without splitting exponent digits."""
    def replace(match: re.Match[str]) -> str:
        raw = match[0]
        value = _value(raw)
        # Limit decimal expansion for untrusted model text.
        if re.search(_EXPONENT, raw) and value is not None and abs(value.adjusted()) <= 1000:
            return format(value, "f")
        return raw
    return re.sub(rf"(?<![A-Za-z0-9_.]){_NUMBER}", replace, _normalise(text))


def numeric_prose(text: str) -> str:
    """Citations have their own set guard, separate from numerical quantities."""
    text = _CITATION.sub(" ", normalise_scientific(text))
    scales = {"k": 1000, "M": 1000000, "万": 10000, "亿": 100000000}
    def expand(match: re.Match[str]) -> str:
        value = _value(match[1])
        if value is None:
            return match[0]
        return format(value * scales[match[2]], "f")
    # Require an attached suffix. SI units such as kg, ms and MHz remain intact.
    return re.sub(rf"(?<![A-Za-z0-9_.])({_MANTISSA})([kM万亿])(?![A-Za-z0-9])", expand, text)


def _quantities(text: str) -> set[tuple[Decimal, str]]:
    found = set()
    for unit, pattern in _UNIT_PATTERNS:
        for match in pattern.finditer(text):
            value = _value(match["value"])
            if value is not None:
                found.add((value, unit))
    for match in _CHINESE_PERCENT.finditer(text):
        value = _value(match["value"])
        if value is not None:
            found.add((value, "%"))
    return found


def _citations(text: str) -> set[int]:
    indices = set()
    for match in _CITATION.finditer(text):
        for group in match[1].split(","):
            bounds = [int(item.strip()) for item in group.split("-")]
            if len(bounds) == 1:
                indices.add(bounds[0])
            elif bounds[0] <= bounds[1] <= bounds[0] + 1000:
                # Bound expansion to prevent malformed input from allocating
                # an unbounded range; ambiguous ranges are left for review.
                indices.update(range(bounds[0], bounds[1] + 1))
    return indices


def citation_mismatch(original: str, translated: str) -> str | None:
    source = _citations(_normalise(original))
    target = _citations(_normalise(translated))
    if source != target:
        return "citation indices changed or missing: source " + str(sorted(source)) + "; translation " + str(sorted(target))
    return None


def guard_fidelity(original: str, translated: str) -> list[str]:
    """Flag explicit source identifiers absent from formula-masked prose.

    Callers must remove protected formulas and their translated references first.
    Only a small unit whitelist and explicitly named variable tokens are checked;
    silence cannot establish general translation faithfulness. Equivalent decimal
    and scientific spellings are accepted without inferring a unit conversion.
    """
    original, translated = _normalise(original), _normalise(translated)
    problems = []
    missing_units = _quantities(original) - _quantities(translated)
    if missing_units:
        problems.append("unit quantities changed or missing: " + ", ".join(
            f"{value} {unit}" for value, unit in sorted(missing_units)))

    if issue := citation_mismatch(original, translated):
        problems.append(issue)

    variables = {next(token for token in match.groups() if token)
                 for match in _VARIABLE.finditer(original)}
    missing_variables = [token for token in sorted(variables)
                         if not re.search(r"(?<![A-Za-z0-9_])" + re.escape(token)
                                          + r"(?![A-Za-z0-9_])", translated)]
    if missing_variables:
        problems.append("explicit variable identifiers changed or missing: " + ", ".join(missing_variables))

    target_values = ({_value(match[0]) for match in _NUMBER_TOKEN.finditer(translated)}
                     | {value for value, _ in _quantities(translated)})
    missing_scientific = {match[0] for match in _NUMBER_TOKEN.finditer(original)
                          if re.search(_EXPONENT, match[0]) and _value(match[0]) not in target_values}
    if missing_scientific:
        problems.append("scientific notation values changed or missing: " + ", ".join(sorted(missing_scientific)))
    return problems
