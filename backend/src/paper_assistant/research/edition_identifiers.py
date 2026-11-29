"""Identify and check literal scientific names using this paper's own text."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from functools import lru_cache

from paper_assistant.research.edition_source_roles import ADDRESS as _ADDRESS
from paper_assistant.research.edition_source_roles import (
    ARCHIVE_REFERENCE,
    author_ranges,
    named_reference_titles,
    postal_mentions,
    postal_ranges,
    split_expansions,
)

_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-‐‑][A-Za-z0-9]+)*")
_INITIAL = re.compile(r"\b[A-Z][a-z]+\s+([A-Z]{2,3})(?=\s+[A-Z][a-z]+\s*[,.;])")
_CAP_PHRASE = re.compile(r"\b[A-Z]{2,}(?:[ \t]+[A-Z]{2,})+\b")
_ROMAN = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_HAN = r"[\u3400-\u9fff]"
_UNITS = {"GHz", "MHz", "kHz", "Hz", "kW", "Pa", "kPa", "MPa", "mV", "dB", "mL"}
_HEADINGS = {"THE", "AND", "OR", "OF", "FOR", "IN", "ON", "WITH", "METHOD", "METHODS", "RESULTS",
             "ABSTRACT", "INTRODUCTION", "CONCLUSION", "DISCUSSION", "REFERENCES", "ACKNOWLEDGMENTS",
             "TABLE", "FIGURE", "APPENDIX", "EXPERIMENTS", "COMPARISON", "BASELINE"}
_WRAPPED = re.compile(r"\b([A-Za-z0-9]+[-‐‑])\s+([A-Za-z0-9]+)\b")
_ROLE = re.compile(r"\b([A-Z][a-z]{2,})\s+(?:optimizer|algorithm|activation function)\b")
_NAMED_COMPONENT = re.compile(
    r"\b(?:(adamw?|adagrad|adadelta|adamax|rmsprop|nadam)\s+optimi[sz]er|"
    r"(softmax|relu|gelu|sigmoid|tanh|swish)\s+(?:output layer|activation(?: function)?))\b",
    re.I,
)
_ROLE_MODIFIERS = {"An", "The", "This", "Our", "That", "Each", "New", "Proposed", "Standard",
                   "First", "Second", "Simple", "Previous", "Existing", "Learning"}
_LOWER_ACRONYM = re.compile(r"\(\s*([a-z]{2,8})\s*\)")
_SLOT = re.compile(r"〔名([1-9]\d*)〕")


def _prose(text: str) -> str:
    text = _ADDRESS.sub(lambda m: " " * len(m[0]), text)
    return _INITIAL.sub(lambda m: m[0][:-len(m[1])] + " " * len(m[1]), text)


@lru_cache(maxsize=2048)
def _pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    expression = "|".join(re.escape(name) for name in sorted(set(names), key=lambda n: (-len(n), n)))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + expression + r")(?![A-Za-z0-9])")


def unprotected_text(text: str, names: tuple[str, ...], *, preserve_offsets: bool = False) -> str:
    """Remove only exact, token-bounded names attested in this source block."""
    if not names:
        return text
    return _pattern(names).sub(lambda m: " " * len(m[0]) if preserve_offsets else " ", text)


def map_prose(text: str, names: tuple[str, ...], transform: Callable[[str], str]) -> str:
    if not names:
        return transform(text)
    result = []
    start = 0
    for match in _pattern(names).finditer(text):
        result.extend((transform(text[start:match.start()]), match[0]))
        start = match.end()
    return "".join(result) + transform(text[start:])


class SourceIdentifiers:
    def __init__(self, corpus: str) -> None:
        prose = _prose(corpus)
        plain = _CAP_PHRASE.sub(" ", prose)
        candidates: set[str] = set()
        for match in _TOKEN.finditer(plain):
            name = match[0]
            if (name in _UNITS or name in _HEADINGS or _ROMAN.fullmatch(name)
                    or re.fullmatch(r"\d+(?:st|nd|rd|th)", name, re.I)
                    or len(name) < 2 or not re.search("[A-Za-z]", name)):
                continue
            parts = re.split(r"[-‐‑]", name)
            if len(parts) > 1 and any(p.islower() for p in parts):
                # e.g. GAN-based: "based" is prose; U-net can be a title variant.
                candidates.update(p for p in parts if len(p) >= 2 and p.isupper())
                continue
            if (re.search(r"[a-z][A-Z]", name) or re.search(r"[A-Z]{2}", name)
                    or re.search(r"[A-Z][0-9]|[0-9][A-Z]", name)
                    or (len(parts) > 1 and (len(parts[0]) == 1 or
                        re.match(r"\s+(?:model|method|network|dataset|corpus|benchmark)\b", plain[match.end():], re.I)))):
                candidates.add(name)
        # A string of adjacent capitals may be a heading. Isolated abbreviations
        # elsewhere in the paper or an explicit definition supply independent evidence.
        candidates.update(re.findall(r"\(([A-Z]{2,}[0-9]*)\)", prose))
        candidates.update(m[0] for m in ARCHIVE_REFERENCE.finditer(prose))
        candidates.update(named_reference_titles(prose))
        # Conference prose gives positive evidence even for adjacent capitals
        # (which elsewhere can be an untranslatable all-caps heading) or a
        # venue whose letters happen to be Roman-numeral characters.
        if any(author_ranges(prose)):
            for venue in re.finditer(
                r"\b([A-Z]{2,}(?:[ \t]+[A-Z]{2,})*)\s+(?:(?:International|Annual)\s+)?(?:Conference|Symposium|Workshop)\b"
                r"|\bIn\s+([A-Z]{2,})\s*\.", prose
            ):
                candidates.update(set((venue[1] or venue[2]).split()) - _HEADINGS)
        # Numbered reference titles such as "Smith, J.: Name: A new method".
        candidates.update(re.findall(r"\.\s*:\s*([A-Z][a-zA-Z0-9-]{2,})\s*:\s+[A-Z]", prose))
        self.role_names = set(_ROLE.findall(prose)) - _ROLE_MODIFIERS
        self.role_names.update((m[1] or m[2]) for m in _NAMED_COMPONENT.finditer(prose))
        candidates.update(self.role_names)
        for match in _LOWER_ACRONYM.finditer(prose):
            letters = match[1]
            words = re.findall(r"[A-Za-z]+", prose[max(0, match.start()-180):match.start()])
            if len(words) >= len(letters) and "".join(w[0].lower() for w in words[-len(letters):]) == letters:
                candidates.add(letters)
        # A shortened modality in a slash list can share a compound prefix, e.g.
        # "MR-T1/Gad" when MR-Gad is independently printed in the same paper.
        for prefix, short in re.findall(r"\b([A-Z]+)-[A-Za-z0-9]+/([A-Z][a-z]+)\b", prose):
            if prefix + "-" + short in candidates:
                candidates.add(short)
        for stem in re.findall(r"\b([a-z]{3,})\s+transformer\b", prose):
            if any(n.casefold().startswith(stem) and n.casefold() != stem for n in candidates):
                candidates.add(stem)
        self.names = candidates
        # Preserve the printed case of a reference title, even when its authors
        # use lower case there. Short plain acronyms can be English homographs.
        distinctive = {n.casefold() for n in candidates if len(n) >= 4
                       and not n.isupper() and (not n.istitle() or "-" in n)}
        for match in _TOKEN.finditer(prose):
            name = match[0]
            if (name.casefold() in distinctive or
                    (name.istitle() and name.upper() in candidates and prose[match.end():].startswith(":"))):
                self.names.add(name)
        self._match = _pattern(tuple(sorted(self.names))) if self.names else None

    def join_wrapped(self, text: str) -> str:
        return _WRAPPED.sub(lambda m: "".join(m.groups()) if "".join(m.groups()) in self.names else m[0], text)

    def in_source(self, source: str) -> tuple[str, ...]:
        return tuple(m[0] for m in self._matches(self.join_wrapped(source)))

    def _matches(self, source: str):
        if self._match:
            excluded = [*author_ranges(source), *postal_ranges(source)]
            for match in self._match.finditer(_prose(source)):
                if any(start <= match.start() < end for start, end in excluded):
                    continue
                if match[0] in self.role_names and re.match(r"\s*(?:,\s*[A-Z]\.|et al\.)", source[match.end():]):
                    continue
                yield match

    def mark(self, source: str) -> tuple[str, list[str]]:
        if _SLOT.search(source):
            raise ValueError("标识校验：原文与专名占位符冲突")
        source = self.join_wrapped(source)
        # The formula service owns these slots, including the F1-style aliases.
        protected = tuple((m.start(), m.end()) for m in re.finditer(r"\[\[PA_FORMULA:[^\]]+\]\]", source))
        parts, names = [], []
        offset = 0
        for match in self._matches(source):
            if any(start <= match.start() < end for start, end in protected):
                continue
            separator = source[offset:match.start()]
            if names and re.fullmatch(r"[ \t]+(?:\d+(?:\.\d+)?[ \t]+)?", separator):
                # Adjacent slots tend to lose the spaces that distinguish codes.
                names[-1] += separator + match[0]
                offset = match.end()
                continue
            names.append(match[0])
            parts.extend((separator, f"〔名{len(names)}〕"))
            offset = match.end()
        return "".join(parts) + source[offset:], names

    def _numbered_groups(self, source: str) -> Counter[str]:
        # Only numbers embedded between attested identifiers belong to this
        # rule. Measurements, citations and ordinary prose use their own guards.
        if not re.search(r"[ \t]\d+(?:\.\d+)?[ \t]", source):
            return Counter()
        source = self.join_wrapped(source)
        matches = list(self._matches(source))
        groups: Counter[str] = Counter()
        start = 0
        for index, match in enumerate(matches):
            if index + 1 < len(matches):
                gap = source[match.end():matches[index + 1].start()]
                if re.fullmatch(r"[ \t]+(?:\d+(?:\.\d+)?[ \t]+)?", gap):
                    continue
            words = source[matches[start].start():match.end()].split()
            if any(re.fullmatch(r"\d+(?:\.\d+)?", w) for w in words):
                groups[" ".join(words)] += 1
            start = index + 1
        return groups

    def restore_missing_numbers(self, source: str, target: str) -> str:
        groups = self._numbered_groups(source)
        variants: dict[str, set[str]] = {}
        for group in groups:
            short = re.sub(r" \d+(?:\.\d+)? ", " ", group)
            variants.setdefault(short, set()).add(group)
        for short, choices in variants.items():
            if len(choices) != 1:
                continue
            group = next(iter(choices))
            if groups[group] == 1 and not _pattern((group,)).search(target):
                # Match one exact numberless name; a different printed model
                # number or competing source variants require retranslation.
                pattern = _pattern((short,))
                if len(pattern.findall(target)) == 1:
                    target = pattern.sub(lambda _: group, target)
        return target

    @staticmethod
    def restore_marked(target: str, names: list[str]) -> str:
        if not _SLOT.search(target):
            return target  # Direct exact spellings are also checked against the source.
        expected = Counter(str(i) for i in range(1, len(names)+1))
        actual = Counter(_SLOT.findall(target))
        if actual != expected:
            issues = [f"缺失〔名{i}〕" for i in expected - actual]
            issues.extend(f"多出〔名{i}〕" for i in actual - expected)
            raise ValueError("标识校验：每个原文专名占位符〔名N〕必须原样复制一次；" + "、".join(issues))
        return _SLOT.sub(lambda m: names[int(m[1])-1], target)

    def glossary_entry_allowed(self, source: str, target: str) -> bool:
        word = source.strip()
        if _TOKEN.fullmatch(word) and re.search(r"[a-z][A-Z]|[A-Z]{2}|[A-Z][0-9]", word):
            return word in self.names and word == target.strip()
        names = self.in_source(source)
        if word in self.names:
            return word == target.strip()
        return not names or not self.problems(source, target)

    def problems(self, source: str, target: str) -> list[str]:
        target = _ADDRESS.sub(" ", target)
        postal = Counter(postal_mentions(source))
        issues = []
        # A country may be printed twice within one postal suffix. Distinct
        # addresses still need distinct mentions; a technical homograph elsewhere
        # in the same block must remain literal.
        names = self.in_source(source)
        wanted = Counter(names)
        codes = tuple(wanted) + tuple(entry[0] for entry in postal)
        printed = Counter(_pattern(codes).findall(target)) if codes else Counter()
        for (code, *aliases), count in postal.items():
            written = len(re.findall("|".join(map(re.escape, sorted(set(aliases), key=len, reverse=True))), target))
            literal = min(count, max(0, printed[code] - wanted[code]))
            if written + literal < count:
                issues.append(f"地址中的 {code} 须保留原地名，可译作{aliases[0]}")
            printed[code] -= literal
        defined_codes = {match["code"] for match, _ in split_expansions(source)}
        normalized = " ".join(target.split())
        for group, occurrences in self._numbered_groups(source).items():
            if len(_pattern((group,)).findall(normalized)) != occurrences:
                issues.append(f"复合专名 {group} 的型号数字及前后原始标识必须按原文完整保留")
        for name, count in wanted.items():
            if count != printed[name]:
                issues.append(f"专名 {name} 原文出现 {count} 次，请逐处原样保留，勿音译、展开或省略")
                continue
            literal = re.escape(name)
            parenthetical = rf"[（(]\s*{literal}\s*[)）]"
            source_def = re.search(r"[A-Za-z][A-Za-z-]+\s*" + parenthetical, source)
            if source_def and not re.search(_HAN + r"\s*" + parenthetical, target):
                issues.append(f"请译出 {name} 前原文给出的说明，并在其后的括号中保留 {name}")
            elif name not in defined_codes and not re.search(rf"\(\s*{literal}\s*\)|{literal}\s*\(", source) and (
                re.search(_HAN + r"\s*" + parenthetical, target)
                or re.search(rf"{literal}\s*[（(]\s*{_HAN}{{2,}}\s*[)）]", target)
            ):
                issues.append(f"专名 {name} 在本块未附释义，请去掉额外括注")
        return issues
