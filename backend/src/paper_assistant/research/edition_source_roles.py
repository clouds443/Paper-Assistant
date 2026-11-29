"""Context that distinguishes typesetting, author names and addresses from technical codes."""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

ADDRESS = re.compile(
    r"(?:https?://|www\.)(?:[A-Za-z0-9!#$%&'*+,./:;=?@_~\-]|\([A-Za-z0-9._-]+\))+(?<![.,;:!?])"
    r"|[A-Za-z0-9!#$%&'*+=?^_\x60{|}~.-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    re.IGNORECASE,
)
ARCHIVE_REFERENCE = re.compile(r"(?<![\w/])abs/\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}(?:v[1-9]\d*)?(?![\w/]|\.\d)")
_REFERENCE_TITLE = re.compile(
    r"\.\s+(?:18|19|20)\d{2}[a-z]?\.\s+(?P<name>[A-Z][A-Za-z0-9-]{2,})\s*:\s+(?P<subtitle>[^.;\n]{4,300})"
)
_MODEL_FAMILY = re.compile(r"[A-Za-z0-9-]{2,}(?:net|bert|gan|vae|lstm|gnn|cnn|rnn)", re.I)
_MODEL_SUBTITLE = re.compile(
    r"\b(?:neural|convolution(?:al)?|(?:self-)?attention|encoders?|transformers?|"
    r"object detection|image segmentation|language model(?:s|ing)?)\b", re.I
)
_ORDINARY_NET_WORDS = {"internet", "intranet", "ethernet", "planet", "magnet", "cabinet", "clarinet",
                       "sonnet", "bonnet", "bayonet", "cornet", "gannet", "fishnet", "telnet"}

_SPLIT_EXPANSION = re.compile(
    r"\b(?P<code>[A-Z][A-Z0-9]{1,9})\s*[:(]\s*(?P<words>(?:[A-Za-z]\s+[a-z]{2,}\b\s*){2,10})"
)
_AUTHOR_TOKEN = r"(?:[A-Z](?:\.|[A-Za-z’'-]+)|[A-Z][a-z]*-[A-Za-z]+)"
_FULL_NAME = rf"{_AUTHOR_TOKEN}(?:[ \t]+{_AUTHOR_TOKEN}){{1,4}}"
_AUTHORS_YEAR = re.compile(
    rf"\b{_FULL_NAME}(?:(?:,\s*(?:and\s+)?|\s+and\s+){_FULL_NAME})*"
    r"(?=\.\s+(?:18|19|20)\d{2}[a-z]?\.)"
)
_COUNTRIES = {
    "US": ("美国", "美利坚合众国"), "USA": ("美国", "美利坚合众国"),
    "UK": ("英国", "联合王国"), "UAE": ("阿联酋", "阿拉伯联合酋长国"),
    "PRC": ("中国", "中华人民共和国"),
}
# US postal abbreviations have geographic meaning only in an address ending in US/USA.
_STATES = dict(item.split(":") for item in (
    "AL:阿拉巴马 AK:阿拉斯加 AZ:亚利桑那 AR:阿肯色 CA:加利福尼亚 CO:科罗拉多 CT:康涅狄格 "
    "DE:特拉华 DC:哥伦比亚 FL:佛罗里达 GA:佐治亚 HI:夏威夷 ID:爱达荷 IL:伊利诺伊 IN:印第安纳 "
    "IA:艾奥瓦 KS:堪萨斯 KY:肯塔基 LA:路易斯安那 ME:缅因 MD:马里兰 MA:马萨诸塞 MI:密歇根 "
    "MN:明尼苏达 MS:密西西比 MO:密苏里 MT:蒙大拿 NE:内布拉斯加 NV:内华达 NH:新罕布什尔 "
    "NJ:新泽西 NM:新墨西哥 NY:纽约 NC:北卡罗来纳 ND:北达科他 OH:俄亥俄 OK:俄克拉何马 "
    "OR:俄勒冈 PA:宾夕法尼亚 RI:罗得岛 SC:南卡罗来纳 SD:南达科他 TN:田纳西 TX:得克萨斯 "
    "UT:犹他 VT:佛蒙特 VA:弗吉尼亚 WA:华盛顿 WV:西弗吉尼亚 WI:威斯康星 WY:怀俄明"
).split())
_STATE_ALIASES = {"CA": ("加州",), "PA": ("宾州", "宾夕法尼亚", "宾夕法尼亚州"), "TX": ("德州", "德克萨斯"),
                  "MA": ("麻省", "麻萨诸塞"), "VA": ("维吉尼亚",), "IA": ("爱荷华",)}
_LOCATION = re.compile(
    r"\b[A-Z][a-z][\w'-]*(?:\s+[A-Z][a-z][\w'-]*)*,\s*"
    r"(?:(?P<state>[A-Z]{2}),\s*)?(?P<country>" + "|".join(_COUNTRIES) +
    r")\b(?:,\s*(?P=country)\b)?(?=\s*[,.;)\n]|$)"
)


def split_expansions(source: str):
    for match in _SPLIT_EXPANSION.finditer(source):
        pairs = re.findall(r"([A-Za-z])\s+([a-z]{2,})", match["words"])
        if "".join(head.upper() for head, _ in pairs) == match["code"]:
            yield match, pairs


def join_expansions(source: str) -> str:
    for match, pairs in reversed(list(split_expansions(source))):
        end = match.start("words") + len(match["words"].rstrip())
        source = source[:match.start("words")] + " ".join(a + b for a, b in pairs) + source[end:]
    return source


def author_ranges(source: str):
    return (m.span() for m in _AUTHORS_YEAR.finditer(source))


def named_reference_titles(source: str):
    """A colon separates ordinary titles too. Require independent evidence of a model name."""
    named = set(re.findall(r"\b([A-Z][A-Za-z0-9-]{2,})\s+(?:model|architecture|framework)\b", source))
    for _, end in author_ranges(source):
        title = _REFERENCE_TITLE.match(source, end)
        if not title:
            continue
        name = title["name"]
        if name in named or (_MODEL_FAMILY.fullmatch(name) and name.casefold() not in _ORDINARY_NET_WORDS
                             and _MODEL_SUBTITLE.search(title["subtitle"])):
            yield name


def restore_archive_references(source: str, target: str) -> str:
    """A localized abstract prefix is reversible only with its exact source ID."""
    for reference in ARCHIVE_REFERENCE.finditer(source):
        number = reference[0].split("/", 1)[1]
        target = re.sub(r"摘要\s*[/／]\s*" + re.escape(number) + r"(?![A-Za-z0-9/]|\.\d)",
                        lambda _: reference[0], target)
    return target


def reference_authors(source: str) -> list[str]:
    """Full names in the author field that precedes an author–year reference title."""
    names = []
    for a, b in author_ranges(source):
        authors = source[a:b]
        names.extend(re.split(r",\s*(?:and\s+)?|\s+and\s+", authors))
    return names


def postal_mentions(source: str):
    for m in _LOCATION.finditer(source):
        country, state = m["country"], m["state"]
        if state and state != country and (country not in {"US", "USA"} or state not in _STATES):
            continue
        if state and state != country:
            yield state, _STATES[state], *_STATE_ALIASES.get(state, ())
        yield country, *_COUNTRIES[country]


def publication_imprints(source: str) -> set[str]:
    """A standalone publishing house immediately following a bibliographic location."""
    publishers = set()
    for location in _LOCATION.finditer(source):
        imprint = re.match(
            r"[.]\s+((?:[A-Z][A-Za-z’'-]*[- ]){1,5}(?:Press|Publishers|Publishing|Verlag|Editions))\s*\.",
            source[location.end():],
        )
        if imprint:
            publishers.add(imprint[1])
    return publishers


def postal_ranges(source: str):
    for m in _LOCATION.finditer(source):
        state, country = m["state"], m["country"]
        if not state or state == country or (country in {"US", "USA"} and state in _STATES):
            yield m.start("state") if state else m.start("country"), m.end()


def training_value_problems(source: str, target: str) -> list[str]:
    """Repeated explicit training quantities must survive even in two similar layer descriptions."""
    source = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", source)
    number = r"(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)(?![\d.]\d)"
    required = Counter()
    for regex in (rf"({number})\s+epochs?\b",
                  rf"({number})\s+(?:[A-Z][A-Za-z\d-]+\s+|hidden\s+)?(?:units?|cells?)\b"):
        required.update(Decimal(m[1]) for m in re.finditer(regex, source))
    if re.search(r"\bdropout\b", source, re.I):
        required.update(Decimal(m[1]) for m in re.finditer(rf"\bp\s*=\s*({number})", source))
    if not required:
        return []
    visible = re.sub(r"〔式\d+〕", " ", target)
    printed = Counter(Decimal(m[0]) for m in re.finditer(number, visible))
    missing = required - printed
    return ["训练配置中的数值及其出现次数必须保留：" + "、".join(map(str, missing.elements()))] if missing else []
