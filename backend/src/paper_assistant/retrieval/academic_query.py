"""Recognise academic reference labels and translate *query cues* to searchable English.

Document text, evidence offsets, and the question shown to the reader stay verbatim.
"""

from __future__ import annotations

import re
import unicodedata

_DIGITS = "零一二三四五六七八九"
_CN = rf"[{_DIGITS}\u3007两十百千]+"
_ROMAN = r"[IVXLCDM]+"
_LABEL = rf"(?:[0-9]+(?:\.[0-9]+)*[a-z]?|{_CN}|{_ROMAN})(?![0-9a-z])"
TABLE_LABEL = re.compile(rf"(?:\btable\s*|表\s*)[(\uff08]?\s*({_LABEL})", re.I)
_EQUATION = re.compile(
    rf"(?:公式|方程|等式|算式|原式|式|\b(?:equations?|eqs?\.?|formulas?))\s*\(?\s*({_LABEL})\s*\)?",
    re.I,
)
_NEXT = re.compile(
    rf"\s*(、|,\s*(?:and\s+)?|和|与|以及|及|and|[-\u2013—至到]|(?=\())\s*(?:式\s*)?\(?\s*({_LABEL})\s*\)?",
    re.I,
)
_ROMAN_VALUE = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_METRICS = {
    "碰撞率": "collision rate",
    "成功率": "success rate",
    "错误率": "error rate",
    "准确率": "accuracy",
    "增长率": "growth rate",
    "增长速率": "growth rate",
    "召回率": "recall",
    "精确率": "precision",
    "延迟": "latency",
    "耗时": "elapsed time",
    "验证集": "validation set",
    "测试集": "test set",
    "百分点": "percentage points",
    "百分比": "percent",
}
_TABLE_CUE = re.compile(
    r"\btable\b|表格|表中|数值|\d+\s*%|(?:\d+\.\d+)|\b(?:accuracy|error rate|growth rate|collision rate|success rate)\b",
    re.I,
)
_COMPARISON = re.compile(
    r"更低|更高|最高|最低|相比|比较|相差|差值|\b(?:lower|higher|lowest|highest|compare|difference)\b",
    re.I,
)


def canonical_label(label: str) -> str:
    label = unicodedata.normalize("NFKC", label).strip()
    if re.fullmatch(_CN, label):
        label = label.replace("\u3007", "零").replace("两", "二")
        if all(c in _DIGITS for c in label):
            return str(int("".join(str(_DIGITS.index(c)) for c in label)))
        total, digit = 0, 0
        for c in label:
            if c in _DIGITS:
                digit = _DIGITS.index(c)
            else:
                total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[c]
                digit = 0
        return str(total + digit)
    roman = label.upper()
    if roman and re.fullmatch(r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})", roman):
        values = [_ROMAN_VALUE[c] for c in roman]
        return str(
            sum(-v if v < nxt else v for v, nxt in zip(values, [*values[1:], 0], strict=True))
        )
    return label.casefold()


def table_labels(text: str) -> list[str]:
    return list(
        dict.fromkeys(
            canonical_label(s) for s in TABLE_LABEL.findall(unicodedata.normalize("NFKC", text))
        )
    )


def equation_labels(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text)
    labels = []
    for match in _EQUATION.finditer(text):
        previous = canonical_label(match[1])
        labels.append(previous)
        position = match.end()
        while following := _NEXT.match(text, position):
            current = canonical_label(following[2])
            if (
                following[1] in {"-", "\u2013", "—", "至", "到"}
                and previous.isdigit()
                and current.isdigit()
                and 0 < int(current) - int(previous) <= 16
            ):
                labels.extend(str(i) for i in range(int(previous) + 1, int(current)))
            labels.append(current)
            previous, position = current, following.end()
    return list(dict.fromkeys(labels))


def academic_anchors(text: str) -> set[str]:
    return {
        *(f"table:{label}" for label in table_labels(text)),
        *(f"equation:{label}" for label in equation_labels(text)),
    }


def table_question(text: str) -> bool:
    return bool(
        table_labels(text) or _TABLE_CUE.search(text) or any(key in text for key in _METRICS)
    )


def comparison_question(text: str) -> bool:
    return bool(_COMPARISON.search(text))


def academic_terms(text: str) -> list[str]:
    cues = [
        *(f"Table {n}" for n in table_labels(text)),
        *(f"Equation {n}" for n in equation_labels(text)),
        *(en for zh, en in _METRICS.items() if zh in text),
    ]
    return list(dict.fromkeys(cue for cue in cues if cue.casefold() not in text.casefold()))
