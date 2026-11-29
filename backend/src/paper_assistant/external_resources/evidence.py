"""Attribute resources using document anchors, release context and public source text."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import urlsplit

from .types import PAPER_RESOURCE_STATEMENT, Item, PaperMetadata, SourceLink, public_url

RANK = {"official": 0, "likely": 1, "third_party": 2, "uncertain": 3}
RESOURCES = ("code", "weights", "data")
_URL = re.compile(r"https?://[^\s)>\]\"']+", re.I)
_TOKENS = {
    "code": r"source code|code|implementation|repository|software|代码|源码|实现",
    "weights": r"weights?|checkpoints?|model parameters|模型权重|检查点",
    "data": r"datasets?|training data|evaluation data|数据集|训练数据",
}
_RELEASE = r"available|released?|publish(?:ed)?|download|obtain|access|check out|开放|发布|下载|提供"
_PUBLISH_VERB = r"(?:availab\w*|releas\w*|publish\w*|provid\w*|shar\w*|distribut\w*|download\w*|includ\w*|public(?:ly)?|open[- ]sourc\w*)"
_PENDING = re.compile(
    r"\b(?:(?:not|never|cannot)\s+(?:(?:yet|be|been|made|currently)\s+)*" + _PUBLISH_VERB
    + r"|(?:will|plan to|intend to|to be)\s+(?:(?:be|make|soon)\s+)*(?:release[ds]?|publish(?:ed)?|share[ds]?)"
    + r"|unavailable|coming soon|upon request|on request)\b"
      r"|(?:暂未|尚未|未|即将|计划)(?:正式)?(?:公开|发布|提供|开放)|不公开", re.I,
)
_FOREIGN = re.compile(r"\b(?:unofficial|third[- ]party|not (?:the )?official|independent(?:ly)? (?:re)?implementation|community[- ](?:driven|maintained)|reimplementation|not affiliated|fan[- ]made)\b|非官方|第三方|复现版", re.I)
_OTHER = re.compile(r"\b(?:baseline|related work|inspired by|based on|dependenc(?:y|ies)|we (?:use|compare)|built (?:on|upon)|prior work|borrowed|credit to|acknowledg\w*|reference implementation of another)\b|基线|依赖|参考文献|对比方法", re.I)
_IMPLEMENT = re.compile(r"\b(?:(?:official|reference|our|pytorch|jax) (?:code|implementation|repository)|implement(?:s|ation) (?:of|for)|code for|codebase (?:for|contains)|we (?:introduce|release|provide) (?:our |the )?(?:implementation|code|model))\b|官方实现|代码实现|本文实现", re.I)
_OWN = re.compile(r"\b(?:(?:our|the official|our official) (?:project(?: page| website)?|code(?:base)?|repository|implementation|website|model|dataset)|(?:code|implementation|project (?:page|website)) (?:is |can be )?(?:available|found)|we (?:release|provide|open.source|publish)|this (?:paper|work)'?s? (?:project|code))\b|项目主页|本文.{0,8}(?:代码|项目)|我们的(?:代码|项目)", re.I)
_SECTION_END = re.compile(r"(?im)^\s*(?:#{1,6}\s*)?(?:references|related work|bibliography|acknowledg(?:e)?ments|参考文献)\s*(?::|$)")
_ABSENT_AUTHOR = re.compile(r"\b(?:not|never)\s+(?:our|the|an?)?\s*(?:official|implementation|authors?)\b", re.I)
_ARCHIVE = re.compile(r"\.(?:zip|tar|tgz|gz|pdf|pt|pth|bin|onnx|safetensors|ckpt|exe|jpg|png|svg|mp4)$", re.I)


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("π", "pi")
    return " ".join(re.findall(r"\w+", text, re.UNICODE))


def _local_title(paper: PaperMetadata) -> str:
    return paper.local_title or paper.title


def same_paper(paper: PaperMetadata, text: str) -> bool:
    corpus = normalized(text)
    if paper.doi and re.search(r"(?<![\w.])" + re.escape(paper.doi) + r"(?![\w./-])", text, re.I):
        return True
    arxiv = re.sub(r"v\d+$", "", paper.arxiv_id or "")
    if arxiv and re.search(r"(?<![\w.])" + re.escape(arxiv) + r"(?:v\d+)?(?!\w|\.\d)", text, re.I):
        return True
    title = normalized(_local_title(paper))
    return bool(len(title) >= 7 and " " + title + " " in " " + corpus + " ")


def paper_anchor(paper: PaperMetadata, link: SourceLink) -> bool:
    if link.is_reference or link.user_provided or not link.page or link.page < 1:
        return False
    quote = link.quote
    if _FOREIGN.search(quote) or _OTHER.search(quote) or _ABSENT_AUTHOR.search(quote):
        return False
    if _OWN.search(quote) or PAPER_RESOURCE_STATEMENT.fullmatch(quote.partition(link.url)[0].strip()):
        return True
    if re.search(r"(?:^|[.!?]\s+)\s*(?:source code|code|project page|项目主页|代码)\s*[:\u2014\u2013-]\s*$",
                 quote.partition(link.url)[0].strip(), re.I):
        return True
    if link.page != 1:
        return False
    # A bare cover-page project URL can carry an abbreviated method name (π0 → pi0)
    # or the author/laboratory name. Require that identity on the cover as well.
    parsed = urlsplit(link.url)
    host_name = (parsed.hostname or "").removeprefix("www.").split(".")[0]
    author_line = re.sub(r"\W", "", quote.partition(link.url)[0].casefold())
    authors = list(paper.local_authors or paper.authors)
    author_host = any(len(n := re.sub(r"\W", "", a.casefold())) >= 5 and n == host_name for a in authors)
    return bool(len(host_name) > 5 and (author_host or host_name in author_line) and link.url in quote)


def kind_of(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "github.com":
        return "community_report" if re.search(r"/(?:issues|pull)/\d+$", parsed.path) else "repository"
    if parsed.hostname in {"huggingface.co", "www.huggingface.co"}:
        return "dataset" if parsed.path.startswith("/datasets/") else "model"
    return "project_page"


def body(item: Item | None) -> str:
    if not item or not isinstance(item.get("text"), str):
        return ""
    return _SECTION_END.split(item["text"][:50_000], maxsplit=1)[0].strip()


def detail(item: Item | None, key: str) -> str:
    val = (item or {}).get(key)
    return val if isinstance(val, str) else ""


def snippet(text: str, pattern: re.Pattern[str] | None = None) -> str:
    match = pattern.search(text) if pattern else None
    start = max(0, match.start() - 80) if match else 0
    return " ".join(text[start:start + 420].split())[:360]


def evidence(source: str, url: str, quote: str, stamp: str, page: int | None = None) -> Item:
    return {"source": source, "url": url, "page": page, "quote": snippet(quote), "checked_at": stamp}


def urls(text: str) -> Iterable[str]:
    for m in _URL.finditer(text):
        url = public_url(m.group().rstrip(".,;:"))
        if url:
            yield url


def repository_asset(repo: str, line: str, category: str) -> str | None:
    """Resolve a README asset listing against its own repo, without guessing file paths."""
    match = re.search(r"\[[^\]\n]+\]\((?:\./)?([\w.-]+(?:/[\w.-]+)*/?)\)", line)
    if not match or not (line.lstrip().startswith("|") or re.search(_RELEASE, line, re.I)):
        return None
    path = match.group(1)
    if any(part in {".", ".."} for part in path.split("/")):
        return None
    relevant = {"weights": r"checkpoints?|weights?|\.(?:pth|ckpt|safetensors)$",
                "data": r"(?:^|/)(?:data(?:sets?)?)(?:/|\.|$)|\.(?:npz|csv|parquet)$"}
    if category not in relevant or not re.search(relevant[category], path, re.I):
        return None
    action = "tree" if path.endswith("/") else "blob"
    return f"{repo}/{action}/HEAD/{path.rstrip('/')}"


def resource_links(candidate: Item, read: Item) -> Iterable[tuple[str, Item]]:
    """Follow only resource-labelled links on an attributable project page."""
    if candidate["kind"] != "project_page" or candidate["classification"] not in {"official", "likely"}:
        return
    for line in body(read).splitlines():
        if _OTHER.search(line) or _FOREIGN.search(line) or _PENDING.search(line):
            continue
        for match in _URL.finditer(line):
            target = public_url(match.group().rstrip(".,;:"))
            if not target or target == candidate["url"] or _ARCHIVE.search(urlsplit(target).path):
                continue
            # Isolate the label for this specific link, even on a row of navbar links.
            prefix = line[:match.start()].rsplit(")", 1)[-1][-120:]
            if not re.search(r"\b(?:source|code|github|implementation|repository|weights|checkpoint|dataset|open.source|release)\b|源码|权重|代码|数据集", prefix, re.I):
                continue
            quote = line[max(0, match.start()-140):match.end()+35]
            yield target, evidence("project_page", candidate["url"], quote, candidate["checked_at"])


def candidate_card(
    paper: PaperMetadata, url: str, links: list[SourceLink], via: list[Item],
    read: Item | None, found: Item | None, stamp: str, via_official: bool = False,
) -> Item:
    kind = kind_of(url)
    text = body(read)
    title = detail(read, "title") or detail(found, "title") or url
    ev = [evidence("user_link" if link.user_provided else "paper", url, link.quote or url, stamp, link.page)
          for link in links[:3]]
    ev.extend(via)
    anchored = any(paper_anchor(paper, link) for link in links)
    identity = same_paper(paper, text) or same_paper(paper, title)
    implements = _IMPLEMENT.search(text)
    authored = _OWN.search(text)
    third_party = _FOREIGN.search(text[:2200])
    classification, reason = "uncertain", "尚缺论文作者与当前资源归属相符的证据。"
    if read and text:
        source = kind if kind in {"repository", "community_report"} else "project_page"
        sample = snippet(text, _FOREIGN if third_party else _IMPLEMENT)
        ev.append(evidence(source, url, sample, stamp))
        if kind == "community_report":
            reason = "GitHub Issue 或 PR 的内容属于社区报告。"
        elif third_party and (identity or anchored):
            classification, reason = "third_party", "资源作者标明这是社区或第三方实现。"
        elif (anchored or via_official) and not _ABSENT_AUTHOR.search(text[:1200]) and (
            identity or via_official or (kind == "project_page" and
                any(token in normalized(title + " " + text[:500]).split() for token in
                    normalized(urlsplit(url).path).split() if len(token) >= 3 and token not in {"blog","page","projects","project","papers","paper","code","index","html"}))
        ):
            classification, reason = "official", "论文中的作者链接或其项目发布页指向此资源。已读取对应页面。"
        elif identity and (implements or authored) and not _OTHER.search(text[:240]):
            classification, reason = "likely", "页面同时指认本文和实现关系。尚缺论文作者发布页的独立链接。"
    elif found:
        ev.append(evidence("search", url, detail(found, "text") or title, stamp))
    availability = dict.fromkeys(RESOURCES, "unknown")
    if text and kind != "community_report" and classification in {"official", "likely", "third_party"}:
        if kind == "repository" and (implements or via or (anchored and identity)):
            availability["code"] = "confirmed"
        for line in text.splitlines():
            # Scope availability to its sentence; omit a trailing citation list.
            for sentence in re.split(r"(?<=[.!?。])\s+(?=[A-Z\u4e00-\u9fff])|,?\s+\b(?:but|whereas)\b\s+|;\s*", line):
                if _OTHER.search(sentence):
                    continue
                linked_urls = list(urls(sentence))
                for category, pattern in _TOKENS.items():
                    if not re.search(r"(?<!\w)(?:" + pattern + r")(?!\w)", sentence, re.I):
                        continue
                    pending = bool(_PENDING.search(sentence))
                    # A task/variant row marked "Coming soon" describes only that
                    # row. A dataset in its benchmark name is not a release claim.
                    if pending and line.lstrip().startswith("|") and not any(
                        re.fullmatch(pattern, cell.strip(), re.I) for cell in sentence.split("|")
                    ):
                        continue
                    asset = repository_asset(url, sentence, category) if kind == "repository" else None
                    released = bool(asset or (linked_urls and re.search(_RELEASE, sentence, re.I)))
                    if not pending and not released:
                        continue
                    availability[category] = "unreleased" if pending else "confirmed"
                    record = evidence("repository" if kind == "repository" else "project_page", url, sentence, stamp)
                    record["resource"] = category
                    if released and not pending:
                        record["resource_url"] = asset or linked_urls[0]
                    if len(ev) < 16:
                        ev.append(record)
    meta = (read or {}).get("raw")
    meta = meta if isinstance(meta, dict) else {}
    license_id = meta.get("license")
    revision = next((meta[k] for k in ("commit", "sha", "revision", "tag_name") if
                     isinstance(meta.get(k), str) and re.fullmatch(r"[\w./-]{1,128}", meta[k])), None)
    start_url = None
    if kind == "repository" and text:
        heading = re.search(r"(?im)^#{1,4}\s+(installation|install|quick\s*start|getting started|setup|usage|复现步骤|快速开始)\s*#*\s*$", text)
        if heading:
            start_url = url + "#" + "-".join(heading.group(1).lower().split())
    return {"url": url, "title": title[:240], "kind": kind, "classification": classification,
            "reason": reason, "evidence": ev, "availability": availability, "checked_at": stamp,
            "start_url": start_url, "revision": revision, "license": license_id[:72] if isinstance(license_id, str) else None}

