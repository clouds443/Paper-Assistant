"""Source-bound terms and exact address spellings for a Chinese-only edition."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import count, pairwise

from paper_assistant.exports.chinese_edition import english_words
from paper_assistant.research.edition_identifiers import SourceIdentifiers, map_prose, unprotected_text
from paper_assistant.research.edition_source_roles import ADDRESS as _ADDRESS
from paper_assistant.research.edition_source_roles import (
    postal_mentions,
    publication_imprints,
    reference_authors,
    restore_archive_references,
    split_expansions,
    training_value_problems,
)
from paper_assistant.research.translation_guards import citation_mismatch

_LETTERS = (
    "诶", "比", "西", "迪", "伊", "艾弗", "吉", "艾尺", "艾", "杰", "凯", "艾勒", "艾姆",
    "恩", "欧", "皮", "丘", "阿尔", "艾斯", "提", "优", "维", "达布尔优", "艾克斯", "歪", "泽德",
)
_ADDRESS_MARKER = re.compile(r"〔址([1-9][0-9]*)〕")
_MAILBOX = r"[A-Za-z0-9][A-Za-z0-9_.+-]*"
_MAILBOX_LIST = rf"{_MAILBOX}(?:\s*,\s*{_MAILBOX})+"
_SHARED_DOMAIN = re.compile(
    rf"(?:\{{\s*(?P<braced>{_MAILBOX_LIST})\s*\}}\s*|^\s*(?P<line>{_MAILBOX_LIST})\s+)"
    r"@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?(line)(?=\s*$))"
)
_BROKEN_URL_QUERY = re.compile(
    r"((?:https?://|www\.)[^\s<>()]+/)\s+(?=[A-Za-z0-9._~-]+\?[A-Za-z0-9_-]+=)", re.I
)
_WORD = re.compile(r"(?<![A-Za-z])[A-Za-z]+(?![A-Za-z])")
_HAN = re.compile(r"[\u3400-\u9fff]")
_CAPITALIZED_WORD = re.compile(r"[A-Z][a-z]+")
_LATIN_TOKEN = re.compile(r"[\u00c0-\u024f\u1e00-\u1eff]\s+[a-z]+|[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")
_MODEL_SERIES = r"(?:[A-Z]{2,}|[A-Z][a-z]+[A-Z][A-Za-z]*)\s+[A-Z][A-Za-z]*[a-z][A-Za-z]*\s+[A-Z]{2,}"
_NUMBERED_PRODUCT = re.compile(r"(?<![A-Za-z])(" + _MODEL_SERIES + r")\s+(\d{2,})(?![A-Za-z0-9])")
_RESIDUAL_TERM = re.compile(_MODEL_SERIES + r"(?=\s+\d{2,})|" + _LATIN_TOKEN.pattern)
_SPLIT_ACCENT = re.compile(r"(?<![A-Za-z\u00c0-\u024f\u1e00-\u1eff])([\u00c0-\u024f\u1e00-\u1eff])\s+([a-z]{2,})")
_SURNAME = re.compile(
    r"\b((?:(?:[Vv]an|[Vv]on|[Dd]e|[Dd]el|[Dd]er|[Dd]en|[Ll]a)\s+)*"
    r"[A-Z][a-z]+(?:[-’']\s*[A-Z]?[a-z]+)*)\s*,\s*(?=[A-Z]\.)")
_AUTHOR_WORD = r"[A-Z][a-z]+(?:[-’']\s*[A-Z]?[a-z]+)*"
_AUTHOR_YEAR = re.compile(
    rf"(?:^|[(;])\s*(?P<names>{_AUTHOR_WORD}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_AUTHOR_WORD})*)"
    r"(?:\s+et\s+al\.?)?\s*,?\s*(?:18|19|20)\d{2}\b")
_ET_AL = re.compile(r"(?<![A-Za-z])et\s+al(?![A-Za-z])\.?", re.IGNORECASE)
_METRIC_LABELS = {
    "Time": "时间", "Speed": "速度", "Accuracy": "准确率", "Latency": "延迟",
    "Energy": "能耗", "Memory": "内存", "Cost": "成本",
}
_SHORTHAND = (
    (r"w/o", "不含"), (r"w/(?!o)", "含"), (r"e\.\s*g\.", "例如"), (r"i\.\s*e\.", "即"),
)
_DUPLICATE_GLOSS = re.compile(r"([\u3400-\u9fff][\u3400-\u9fff‐‑–-]{0,43}[\u3400-\u9fff])\s*[(（]\s*\1\s*[)）]")
_DUPLICATE_METRIC = re.compile(r"([（(])\s*([\u3400-\u9fff/／]{2,50})\s*[,，]\s*\2\s*([)）])")
_VENUE_WITH_COMPOUND = re.compile(
    r"(?:^|[.:]\s+)(?P<venue>(?P<first>[A-Z][a-z]+(?:-[A-Z][a-z]+)+)"
    r"(?:\s+[A-Z][a-z]+)+)\s+(?P<volume>\d+)\b"
)
_ROMAN_LABELS = {"part": "部分", "volume": "卷", "section": "节", "chapter": "章"}


def _readable_prose(source: str, translated: str) -> str:
    for pattern, meaning in _SHORTHAND:
        token = r"(?<![A-Za-z0-9/])" + pattern + r"(?![A-Za-z0-9/])"
        if re.search(token, source):
            translated = re.sub(token, meaning, translated)
    for field, label in re.findall(r"\b(Sections?|Parts?|Volumes?|Chapters?)\s+([IVXLCDM]+)\b(?!-)",
                                   source, re.IGNORECASE):
        if not re.fullmatch(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})", label):
            continue
        values = [{"I":1,"V":5,"X":10,"L":50,"C":100,"D":500,"M":1000}[ch] for ch in label]
        total = sum(-v if v < following else v for v, following in zip(values, values[1:] + [0]))
        unit = _ROMAN_LABELS[field.lower().removesuffix("s")]
        translated = re.sub(r"第\s*" + re.escape(spell_identifier(label)) + r"\s*" + unit,
                            f"第{total}{unit}", translated)
    return _DUPLICATE_GLOSS.sub(r"\1", _DUPLICATE_METRIC.sub(r"\1\2\3", translated))


def spell_identifier(value: str) -> str:
    """Each letter is delimited, lowercase by default, and punctuation is literal."""
    def spell(match: re.Match[str]) -> str:
        return "·".join(("大写" if ch.isupper() else "") + _LETTERS[ord(ch.lower()) - 97]
                        for ch in match[0])
    return _WORD.sub(spell, value)


def _address_source(source: str) -> str:
    def mailboxes(match: re.Match[str]) -> str:
        names = match["braced"] or match["line"]
        return ", ".join(name.strip() + "@" + match["domain"] for name in names.split(","))

    return _BROKEN_URL_QUERY.sub(r"\1", _SHARED_DOMAIN.sub(mailboxes, source))


def source_addresses(source: str) -> list[str]:
    return [match[0] for match in _ADDRESS.finditer(_address_source(source))]


def address_tokens(source: str) -> str:
    if _ADDRESS_MARKER.search(source):
        raise ValueError("源文与保留的地址占位符冲突。")
    matches = count(1)
    return _ADDRESS.sub(lambda _: f"〔址{next(matches)}〕", _address_source(source))


def restore_addresses(source: str, translated: str) -> str:
    addresses = source_addresses(source)
    expected = Counter(str(i) for i in range(1, len(addresses) + 1))
    if Counter(_ADDRESS_MARKER.findall(translated)) != expected:
        raise ValueError("地址占位符缺失、重复或未知，请逐字保留各地址占位符。")
    return _ADDRESS_MARKER.sub(lambda m: addresses[int(m[1]) - 1], translated)


def _cited_surnames(text: str) -> set[str]:
    names = set(_SURNAME.findall(text))
    for group in _AUTHOR_YEAR.finditer(text):
        names.update(re.findall(_AUTHOR_WORD, group["names"]))
    return names


def bibliography_surnames(text: str) -> set[str]:
    names = _cited_surnames(text)
    words = {word for name in names for word in _WORD.findall(name)}
    return words | {re.sub(r"-\s*", "", name) for name in names}


def _outside_addresses(source: str, translated: str) -> list[str]:
    addresses = sorted({value for a in source_addresses(source) for value in (a, spell_identifier(a))},
                       key=len, reverse=True)
    return re.split("(" + "|".join(map(re.escape, addresses)) + ")", translated) if addresses else [translated]


class EditionAuthorNames:
    """Match spelled-out surnames only when both the source and the cached translation contain them."""

    def __init__(self, corpus: str) -> None:
        citations = {re.sub(r"-\s*", "-", name) for name in _cited_surnames(corpus)}
        author_words = {word for author in reference_authors(corpus)
                        for word in re.sub(r"-\s*", "-", author).split() if len(word) > 1 and not word.isupper()}
        self.reference_only = author_words - citations
        self.publishers = publication_imprints(corpus)
        aliases: dict[str, set[str]] = defaultdict(set)
        for name in citations | author_words | self.publishers:
            joined = name.replace("-", "")
            aliases[joined if joined in citations else name].add(name)
        self.patterns = []
        # A middle dot can also separate a Chinese given name and family name.
        # Only a neighbouring *spelled letter* belongs to the same spelling.
        left_edge = "".join(rf"(?<!{letter}·)" for letter in _LETTERS)
        right_edge = r"(?!·(?:大写)?(?:" + "|".join(_LETTERS) + "))"
        for name in sorted(aliases, key=lambda s: (-len(s), s)):
            spellings = "|".join(re.escape(spell_identifier(a)) for a in sorted(aliases[name] | {name}))
            spelled = re.compile(left_edge + "(?:" + spellings + ")" + right_edge)
            # PDF line breaks sometimes split the middle of an otherwise continuous surname.
            source_word = re.compile(r"(?<![a-z])" + re.escape(name.casefold()) + r"(?![a-z])")
            self.patterns.append((name, source_word, spelled))

    def _matches(self, source: str, prose: str):
        normalized = re.sub(r"(?<=[A-Za-z])-\s*(?=[a-z])", "", source)
        normalized = re.sub(r"-\s+", "-", normalized).casefold()
        reference_words = re.sub(r"-\s*", "-", " ".join(reference_authors(source))).casefold()
        for name, source_word, spelled in self.patterns:
            if name in self.publishers and name not in publication_imprints(source):
                continue
            where = reference_words if name in self.reference_only else normalized
            if source_word.search(where) and spelled.search(prose):
                yield name, spelled

    def needed(self, source: str, translated: str) -> set[str]:
        prose = "\n".join(_outside_addresses(source, translated)[::2])
        return {name for name, _ in self._matches(source, prose)}

    def apply(self, source: str, translated: str, glossary: dict[str, str]) -> str:
        parts = _outside_addresses(source, translated)
        for index in range(0, len(parts), 2):
            for name, spelled in self._matches(source, parts[index]):
                if name in glossary:
                    parts[index] = spelled.sub(glossary[name], parts[index])
        return "".join(parts)


def _term_words(source: str) -> set[str]:
    words = set(_WORD.findall(source))
    return words | {word[:-1] for word in words if re.fullmatch(r"[A-Z]{2,}s", word)}


def _definitions(text: str) -> dict[str, str]:
    """Find acronym definitions whose preceding words have matching initials."""
    candidates: dict[str, set[str]] = defaultdict(set)
    for marker in re.finditer(r"\(\s*([A-Z][A-Za-z]{1,9})\s*\)", text):
        acronym = marker[1].removesuffix("s")
        if not acronym.isupper():
            continue
        count_words = len(acronym)
        previous = re.search(r"([A-Za-z-]+(?:\s+[A-Za-z-]+){0,12})\s*$",
                             text[max(0, marker.start() - 200):marker.start()])
        if previous:
            words = previous[1].split()[-count_words:]
            if "".join(word[0].upper() for word in words) == acronym:
                candidates[acronym].add(" ".join(words).casefold())
    return {key: next(iter(values)) for key, values in candidates.items() if len(values) == 1}


class EditionTerminology:
    """Anchor abbreviations to this document's definitions and its paid bilingual glossary."""

    def __init__(self, text: str, entries: Iterable[tuple[str, str]]) -> None:
        self.identifiers = SourceIdentifiers(text)
        self.definitions = _definitions(text)
        self.preferred: dict[str, str] = {}
        variants: dict[str, set[str]] = defaultdict(set)
        full_terms: dict[str, str] = {}
        for source, target in entries:
            source, target = source.strip(), target.strip()
            if source in self.identifiers.names:
                continue
            if not _HAN.search(target) or re.search(r"[A-Za-z]", target):
                continue
            self.preferred.setdefault(source, target)
            variants[source].add(target)
            full_terms.setdefault(" ".join(source.split()).casefold(), target)
        self.conflicts: dict[str, set[str]] = {}
        self.variants = variants
        self.reference_titles = set()
        for ref in re.finditer(r"\[(\d+)\]\s+([A-Z][^\[\]]{4,1200}?\.\s+)([A-Z][A-Za-z]{2,})\s*:", text):
            if ("," in ref[2] or " and " in ref[2]) and len(variants.get(ref[3], ())) == 1:
                self.reference_titles.add((ref[3], ref[1]))
        for acronym, expanded in self.definitions.items():
            if expanded in full_terms:
                meaning = full_terms[expanded]
                self.preferred[acronym] = meaning
                self.conflicts[acronym] = variants[acronym] - {meaning}

    def _cited_titles(self, source: str):
        for match in re.finditer(r"\b([A-Z][A-Za-z]{2,})\s*\[(\d+)\]", source):
            if (match[1], match[2]) in self.reference_titles:
                yield match[1], match[2], self.preferred[match[1]]

    def instructions(self, source: str) -> str:
        lines = [f"文献 [{ref}] 标题和模型的同一专名 {name} 请统一使用“{meaning}”"
                 for name, ref, meaning in self._cited_titles(source)]
        for word in sorted(_term_words(source)):
            if word in self.identifiers.names:
                continue
            if word in self.definitions:
                expansion = self.definitions[word]
                lines.append(f"{word} = {expansion.title()}" + (f" = {self.preferred[word]}" if word in self.preferred else ""))
            elif word in self.preferred and any(ch.isupper() for ch in word) and not _CAPITALIZED_WORD.fullmatch(word):
                lines.append(f"{word} = {self.preferred[word]}")
        names = tuple(dict.fromkeys(self.identifiers.in_source(source)))
        if names:
            lines.append("下列原文标识在每次出现处须完全匹配原拼写和大小写：" + "、".join(names))
        return "；".join(lines)

    def problems(self, source: str, translated: str) -> list[str]:
        words = sorted(_term_words(source))
        issues = [f"术语与原文定义不符：{word} = {self.definitions[word]}，应核对“{self.preferred[word]}”"
                  for word in words if word in self.conflicts
                  if self.preferred[word] not in translated and any(t in translated for t in self.conflicts[word])]
        normalized = re.sub(r"\s+", "", unicodedata.normalize("NFKC", translated))
        for name, ref, meaning in self._cited_titles(source):
            if re.sub(r"\s+", "", meaning) not in normalized:
                issues.append(f"模型 {name} 与文献 [{ref}] 标题为同一专名，请统一使用词表中的“{meaning}”")
        word_count = len(_WORD.findall(source))
        if word_count >= 14 and len(_HAN.findall(translated)) <= word_count * 1.6:
            for word in words:
                if word in self.identifiers.names or not (word in self.preferred and len(word) >= 3 and word.isupper()):
                    continue
                aliases = {self.preferred[word], spell_identifier(word), *self.variants[word]}
                if not any(alias in translated for alias in aliases):
                    issues.append(f"压缩的译文可能漏掉专名 {word}（{self.preferred[word]}）或其所在分句，请保留主语与比较对象")
        return issues + self.identifiers.problems(source, translated)

    def restore_identifiers(self, source: str, translated: str) -> str:
        for address in sorted(set(source_addresses(source)), key=len, reverse=True):
            translated = translated.replace(spell_identifier(address), address)
        translated = restore_archive_references(source, translated)
        names = self.identifiers.in_source(source)
        if names and re.fullmatch(r"[\s,，、/|;；]*", unprotected_text(source, names)):
            # Pure label lists have no prose or inference to repair.
            return source.strip()
        parts = _outside_addresses(source, translated)
        for name in sorted(set(names), key=lambda n: (-len(n), n)):
            spelling = re.compile(r"(?<!·)" + re.escape(spell_identifier(name)) + r"(?!·)")
            for index in range(0, len(parts), 2):
                parts[index] = spelling.sub(lambda _: name, parts[index])
        for index in range(0, len(parts), 2):
            parts[index] = self.identifiers.restore_missing_numbers(source, parts[index])
        return "".join(parts)

    def readable_spellings(self, source: str, translated: str) -> str:
        parts = _outside_addresses(source, self.restore_identifiers(source, translated))
        prose = _ADDRESS.sub(" ", source)
        if re.match(r"^\s*(?:\[\d+\]|\d+[.)])\s+", prose):
            for venue in _VENUE_WITH_COMPOUND.finditer(prose):
                first, full = venue["first"], venue["venue"]
                if self.identifiers.in_source(first):
                    continue
                spell = re.compile(r"(?<!·)" + re.escape(spell_identifier(first)) + r"(?!·)")
                meanings = self.variants.get(full, set())
                for i in range(0, len(parts), 2):
                    # Expose old letter encodings to the existing English-term
                    # gate if a whole-field glossary repair cannot be verified.
                    parts[i] = spell.sub(first, parts[i])
                    if len(meanings) != 1:
                        continue
                    meaning = next(iter(meanings))
                    tail = full[len(first):].strip()
                    phrase = (rf"(?<![A-Za-z]){re.escape(first)}\s*(?P<tail>{re.escape(tail)}|[\u3400-\u9fff]+)"
                              rf"(?=\s*[》】]?\s*{venue['volume']}(?!\d))")
                    parts[i] = re.sub(phrase, lambda m: meaning if (
                        m["tail"] == tail or meaning.endswith(m["tail"])) else m[0], parts[i])
        for name, ref, meaning in self._cited_titles(prose):
            cited = re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?=\s*\[" + ref + r"\])")
            for index in range(0, len(parts), 2):
                parts[index] = cited.sub(lambda _: meaning, parts[index])
        for product in _NUMBERED_PRODUCT.finditer(prose):
            name, number = product.groups()
            printed = re.compile(re.escape(spell_identifier(name)) + r"(?=\s*" + number + r"(?!\d))")
            target = self.preferred.get(name, name)
            for index in range(0, len(parts), 2):
                parts[index] = printed.sub(lambda _: target, parts[index])
                if target != name:
                    for variant in self.variants[name] - {target}:
                        parts[index] = re.sub(re.escape(variant) + r"(?=\s*" + number + r"(?!\d))",
                                              lambda _: target, parts[index])
        for word in _term_words(prose):
            if word in self.preferred and len(word) >= 2 and any(ch.isupper() for ch in word):
                spelling = re.compile(r"(?<!·)" + re.escape(spell_identifier(word)) + r"(?!·)")
                for index in range(0, len(parts), 2):
                    parts[index] = spelling.sub(lambda _, meaning=self.preferred[word]: meaning, parts[index])
        for index in range(0, len(parts), 2):
            parts[index] = _readable_prose(prose, parts[index])
        return "".join(parts)


def localize_terms(source: str, translated: str, glossary: dict[str, str], surnames: set[str],
                   names: tuple[str, ...] = ()) -> str:
    """Prefer a semantic gloss. Spell only source-backed names/technical identifiers in Chinese prose."""
    if not _HAN.search(translated):
        return translated
    source_words = _term_words(source)
    hyphenated = re.findall(r"\b[A-Z][a-z]+(?:-\s*[a-z]+)+\b", source)
    source_words.update(re.sub(r"-\s*", "", name) for name in hyphenated)
    if _ET_AL.search(source):
        translated = _ET_AL.sub("等", translated)
    running_prose = bool(re.search(r"\b[a-z]{2,}\b", source))
    # A copied capitalised heading or sentence must go back for translation.
    caps_phrases = {word for phrase in re.findall(r"\b[A-Z]{2,}(?:\s+[A-Z]{2,})+\b", source)
                    for word in phrase.split()}
    model_parts = {word for phrase in re.findall(r"\b[A-Z][A-Za-z]+-\s*[A-Z][A-Za-z]+\b", source)
                   if any(w.isupper() for w in _WORD.findall(phrase)) for word in _WORD.findall(phrase)}
    model_numbers = set(re.findall(r"\b([A-Z]{2,})[\s-]+\d", source))
    def replace(match: re.Match[str]) -> str:
        word = match[0]
        if word not in source_words or len(word) < 2 or not english_words(word):
            return word
        meaning = glossary.get(word, "").strip()
        if (meaning and _HAN.search(meaning) and not re.search(r"[A-Za-z]", meaning)
                and not _CAPITALIZED_WORD.fullmatch(word)):
            return meaning
        if word in _METRIC_LABELS and re.search(r"\(\s*" + word + r"\s*\)", source):
            return _METRIC_LABELS[word]
        if (word in surnames or word in model_parts or word in model_numbers
                or (running_prose and word not in caps_phrases and sum(c.isupper() for c in word) >= 2)):
            return spell_identifier(word)
        return word
    postal = tuple(entry[0] for entry in postal_mentions(source))
    return _readable_prose(source, map_prose(translated, names + postal, lambda part: _WORD.sub(replace, part)))


def residual_term_spans(source: str, translated: str, names: tuple[str, ...] = ()) -> list[re.Match[str]]:
    """Isolated, source-attested words in otherwise Chinese prose, in occurrence order."""
    printable = names + tuple(entry[0] for entry in postal_mentions(source)) + tuple(source_addresses(source))
    check = unprotected_text(translated, printable, preserve_offsets=True)
    if not _HAN.search(translated) or re.search(
        r"(?<![A-Za-z])[A-Z]{2,}(?:\s+[A-Z]{2,})+(?![A-Za-z])", check
    ):
        return []
    words = set(english_words(check))
    if not words:
        return []
    source_tokens = _LATIN_TOKEN.findall(_ADDRESS.sub(" ", source))
    source_tokens.extend(m[1] for m in _NUMBERED_PRODUCT.finditer(_ADDRESS.sub(" ", source)))
    attested = {"".join(token.split()).casefold() for token in source_tokens}
    attested.update(token[:-1] for token in tuple(attested) if re.fullmatch(r"[a-z]{3,}s", token))
    # PDF generators sometimes output an accented initial and the rest of a name as two words.
    broken_tails = {
        token.split()[1]
        for token in source_tokens
        if len(token.split()) == 2 and token[0].isupper()
    }
    # Source-written expansions are one semantic unit, even when the model has
    # separated their words or has kept the publisher's hyphens.
    expansions = set()
    for defined in re.finditer(r"([A-Za-z0-9-]+)\s*\(([A-Za-z]+(?:[-\s]+[A-Za-z]+){1,7})\)", source):
        if defined[1] in names:
            expansions.add(tuple(re.findall(r"[A-Za-z]+", defined[2])))
    phrase_patterns = [r"[-\s]+".join(map(re.escape, phrase)) for phrase in sorted(expansions, key=lambda v: -len(v))]
    pattern = re.compile("(?:" + "|".join(phrase_patterns) + ")|" + _RESIDUAL_TERM.pattern) if expansions else _RESIDUAL_TERM
    spans = [m for m in pattern.finditer(check) if words.intersection(english_words(m[0]))]
    if not all("".join(m[0].split()).casefold() in attested or m[0] in broken_tails
               or tuple(re.findall(r"[A-Za-z]+", m[0])) in expansions for m in spans):
        return []
    # Isolated ordinary terms can be repaired in place. A run of English
    # words needs sentence-level translation to preserve syntax and meaning.
    if any(m[0].islower() and not _HAN.search(translated[: m.start()]) for m in spans):
        return []
    if any(
        translated[a.end() : b.start()].isspace() and (a[0].islower() or b[0].islower())
        for a, b in pairwise(spans)
    ):
        return []
    return spans if len(spans) <= 32 else []


def continued_reference_clause(left: str, right: str, identifiers: SourceIdentifiers) -> str:
    """Find an adjoining method phrase that belongs exclusively to the second title fragment."""
    if not re.match(r"^\s*(?:\d+\.|\[\d+\])\s+", left) or not re.search(r"\.\s*:\s*\S", left):
        return ""
    if not re.match(r"^(?:based on|using|via|with|by)\b", right, re.I):
        return ""
    title = left.split(":", 1)[1]
    if re.search(r"\b(?:based on|using|via|with|by)\b", title, re.I):
        return ""
    clause = re.split(r"[.;]\s|\n", right, maxsplit=1)[0]
    return clause if identifiers.in_source(title) or identifiers.in_source(clause) else ""


def reference_prefix_and_title(target: str) -> tuple[str, str]:
    boundary = re.search(r"[:：]\s*", target)
    return (target[:boundary.end()], target[boundary.end():]) if boundary else ("", target)


def borrowed_reference_clause(target: str, next_clause: str) -> str:
    _, title = reference_prefix_and_title(target)
    if next_clause and re.search(r"基于|采用|使用|借助|利用|通过", title):
        return (f"下一个来源块单独翻译题名修饰语 {next_clause!r}。请只译本块题名，去掉预译的修饰语，"
                "保留文献号、作者、首字母和作者后面的冒号。")
    return ""


def join_accented_initials(text: str) -> str:
    return _SPLIT_ACCENT.sub(lambda m: "".join(m.groups()) if m[1].isupper() else m[0], text)


def _author_list_problems(source: str, translated: str) -> list[str]:
    names = re.split(r"\s*,\s*", _ADDRESS.sub("", source).strip(" ,.;\n"))
    if len(names) < 3 or not all(re.fullmatch(r"[A-Z][a-zA-Z-]+(?: [A-Z][a-zA-Z-]+){1,4}", n) for n in names):
        return []
    prose = "".join(_outside_addresses(source, translated)[::2]).strip(" ，、,。；;\n")
    rendered = re.split(r"\s*[、,，;；]\s*|\s+and\s+", prose)
    if len(names) != len(rendered):
        return [f"完整作者列表原文有 {len(names)} 位，译文须逐位保留姓名及次序，以顿号分隔"]
    return [f"请完整保留作者 {name} 的每一部分并按音译用间隔号分开；不要猜测未提供的汉字本名"
            for name, value in zip(names, rendered)
            if len(name.split()) >= 3 and re.fullmatch(r"[\u3400-\u9fff]{1,3}", value)]


def reference_names_with_initials(source: str) -> list[str]:
    """Require a middle initial only inside the unambiguous author list of a numbered reference."""
    result = []
    for item in re.split(r"\[\d+\]\s*", source)[1:]:
        authors = re.split(r"(?<=[a-z])\.\s+", item, maxsplit=1)[0]
        names = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", authors)
        if len(names) < 2:
            continue
        for name in names:
            match = re.fullmatch(r"[A-Z][a-z]+\s+([A-Z]{1,3})\s+[A-Z][a-z][a-zA-Z-]+", name)
            if match:
                result.append(name)
    return result


def edition_language_problems(source: str, translated: str, names: tuple[str, ...] = ()) -> list[str]:
    problems = _author_list_problems(source, translated) + training_value_problems(source, translated)
    for match, pairs in split_expansions(source):
        heads = [head for head, _ in pairs]
        stray = r"(?<![A-Za-z])" + r"(?![A-Za-z])[^。；;（）()]{0,32}?(?<![A-Za-z])".join(
            map(re.escape, heads)) + r"(?![A-Za-z])"
        if re.search(stray, translated):
            problems.append(f"请将 {match['code']} 的完整名称 {' '.join(a+b for a,b in pairs)} 连贯译出，去除排版拆散的首字母")
    for fragment in _SPLIT_ACCENT.finditer(source):
        if fragment[1].isupper() and re.search(re.escape(fragment[1]) + r"\s*(?=[\u3400-\u9fff])", translated):
            problems.append(f"源文把完整词 {''.join(fragment.groups())} 的首字母分开，请按完整发音译成中文")
    if issue := citation_mismatch(source, translated):
        problems.append("引用编号须与本块原文一致，不能补写相邻栏或下一页内容：" + issue)
    if re.search(r"\bnot necessarily\b", source, re.IGNORECASE) and not re.search(r"不|未|难|无|非|欠|仅|只", translated):
        problems.append("原文 not necessarily 限定了结论，请逐句保留该否定性限定及其对象")
    required = Counter(source_addresses(source))
    printable = names + tuple(entry[0] for entry in postal_mentions(source)) + tuple(required)
    words = english_words(unicodedata.normalize("NFKC", unprotected_text(translated, printable)))
    if words:
        problems.append("含未译英文（" + "、".join(words[:35]) + "）")
    if Counter(_ADDRESS.findall(translated)) != required:
        problems.append("源文邮箱或网址缺失、重复或拼写改变，请原样复制每个地址占位符")
    # Only unambiguous bibliography syntax (Surname, J.-M.) supplies required initials.
    initials = Counter(letter for name in reference_names_with_initials(source) for letter in name.split()[1])
    for surname in _SURNAME.finditer(source):
        group = re.match(r"[A-Z]\.(?:\s*-?\s*[A-Z]\.)*", source[surname.end():])
        if group:
            initials.update(re.findall(r"[A-Z]", group[0]))
    printed = Counter(re.findall(r"(?<![A-Za-z])[A-Z](?![A-Za-z])", translated))
    missing = initials - printed
    if missing:
        problems.append("参考文献缺少作者名首字母 " + "、".join(sorted(missing.elements()))
                        + "；请保留原文各作者的姓及首字母，不能猜测名字")
    original = unicodedata.normalize("NFKC", source)
    target = unicodedata.normalize("NFKC", translated)
    if original.count("(") == original.count(")") and target.count("(") != target.count(")"):
        problems.append("译文括号未配对，请核对完整句及括注")
    word_count = len(re.findall(r"\b[A-Za-z]+\b", unprotected_text(source, names)))
    han_count = len(_HAN.findall(translated))
    if ((word_count >= 30 and han_count < word_count * 0.6)
            or (word_count >= 14 and re.search(r"\b[A-Z]{3,}\b", source) and han_count <= word_count * 1.15)):
        problems.append("译文过短，请逐句核对可能遗漏的论述")
    return problems
