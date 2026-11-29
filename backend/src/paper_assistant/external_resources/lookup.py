"""Bounded deterministic lookups. Network access is restricted to the injected Reach client."""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from time import monotonic

from paper_assistant.core.time import utcnow

from .cli import AgentReachClient
from .evidence import (
    RANK,
    RESOURCES,
    body,
    candidate_card,
    kind_of,
    paper_anchor,
    resource_links,
    same_paper,
)
from .types import (
    Action,
    Cancelled,
    Channel,
    Item,
    PaperMetadata,
    Progress,
    ReachClient,
    ReachFailure,
    SourceLink,
    public_url,
)

MAX_CALLS, MAX_SECONDS, CALL_SECONDS, MAX_CANDIDATES = 12, 90, 15, 5
_BLOCK_BACKEND = {"NEED_SETUP", "RATE_LIMITED", "NEED_LOGIN"}


def _single_line(value: str, limit: int) -> str:
    return " ".join((value or "").splitlines()[:1]).strip()[:limit]


def _queries(paper: PaperMetadata) -> list[tuple[Channel, str]]:
    title = _single_line(paper.title, 220)
    doi = paper.doi if re.fullmatch(r"10\.\d{4,9}/[-._;()/:a-zA-Z0-9]+", paper.doi or "") else ""
    arxiv = paper.arxiv_id if re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", paper.arxiv_id or "") else ""
    arxiv = re.sub(r"v\d+$", "", arxiv or "")
    identifier = doi or arxiv
    if not title and not identifier:
        return []
    title = re.sub(r"[\x00-\x1f\x7f\"\\]", " ", title).strip()
    author = _single_line(paper.authors[0], 75) if paper.authors and title else ""
    github_queries: list[tuple[Channel, str]] = [
        ("github", f'"{term}" in:readme') for term in dict.fromkeys((title, doi, arxiv)) if term
    ]
    web_terms = " ".join(x for x in (title, author, identifier, "official code project repository") if x)
    return [*github_queries, ("web", web_terms)]


@dataclass
class Entry:
    url: str
    links: list[SourceLink] = field(default_factory=list)
    via: list[Item] = field(default_factory=list)
    via_official: bool = False
    found: Item | None = None
    read: Item | None = None
    stamp: str = ""


def lookup_resources(
    paper: PaperMetadata, links: Iterable[SourceLink], *,
    cancelled: Cancelled = lambda: False, progress: Progress = lambda event: None,
    client: ReachClient | None = None, checkpoint: Progress | None = None, started: Progress | None = None,
) -> Item:
    reach = client or AgentReachClient()
    deadline = monotonic() + MAX_SECONDS
    pending: deque[str] = deque()
    rows: dict[str, Entry] = {}
    visited: set[str] = set()
    blocked_backends: set[tuple[Channel, Action]] = set()
    calls: list[Item] = []
    warnings: list[str] = []
    stopped = False
    checked_at = utcnow().isoformat()
    sources = list(links)
    # A legitimate author link can also appear in the bibliography. Keep the
    # independently located positive anchor and ignore the citation occurrence.
    allowed = {public_url(link.url) for link in sources if not link.is_reference}
    excluded = {public_url(link.url) for link in sources if link.is_reference} - allowed
    for link in sorted((link for link in sources if not link.is_reference),
                       key=lambda x: (not x.user_provided, not paper_anchor(paper, x))):
        url = public_url(link.url)
        if url:
            if url not in rows:
                pending.append(url)
                rows[url] = Entry(url)
            rows[url].links.append(link)

    def warn(message: str) -> None:
        if message not in warnings:
            warnings.append(message)

    def invoke(channel: Channel, action: Action, target: str) -> list[Item]:
        nonlocal stopped
        if cancelled():
            stopped = True
            return []
        if stopped or (channel, action) in blocked_backends:
            return []
        remaining = deadline - monotonic()
        if remaining <= 0 or len(calls) >= MAX_CALLS:
            warn("检索时间或外部调用次数已达到上限。")
            return []
        at = utcnow().isoformat()
        begin = monotonic()
        event: Item = {"channel": channel, "action": action, "target": target, "at": at, "status": "ok"}
        if started:
            started({**event, "status": "running"})
        try:
            return reach.call(channel, action, target, timeout=min(CALL_SECONDS, remaining), cancelled=cancelled)
        except ReachFailure as exc:
            event.update(status="error", code=exc.code)
            if exc.code == "CANCELLED":
                stopped = True
                event["status"] = "cancelled"
            else:
                warn(f"{channel} {action} · {exc.code}")
                if exc.code in _BLOCK_BACKEND:
                    blocked_backends.add((channel, action))
            return []
        finally:
            event["elapsed_ms"] = round((monotonic() - begin) * 1000)
            calls.append(event)
            progress(dict(event))

    def card(row: Entry) -> Item:
        return candidate_card(paper, row.url, row.links, row.via, row.read, row.found,
                              row.stamp or checked_at, row.via_official)

    def snapshot(status: str) -> Item:
        # A source supplied by the authors remains useful when its website
        # is unavailable. Reserve space for it before truncating search hits.
        candidates = sorted((card(row) for row in rows.values()), key=lambda c: (
            c["classification"] != "official", not any(e["source"] == "paper" for e in c["evidence"]),
            RANK[c["classification"]], c["kind"] != "repository", c["url"],
        ))[:MAX_CANDIDATES]
        candidates.sort(key=lambda c: RANK[c["classification"]])
        verdict = candidates[0]["classification"] if candidates else (
            "not_found" if status == "completed" else "uncertain")
        availability = {}
        for category in RESOURCES:
            facts = {c["availability"][category] for c in candidates if c["classification"] == "official"}
            availability[category] = next((v for v in ("confirmed", "unreleased") if v in facts), "unknown")
        return {"status": status, "verdict": verdict, "availability": availability,
                "candidates": candidates, "calls": list(calls), "warnings": list(warnings), "checked_at": checked_at}

    def read_candidates() -> None:
        nonlocal stopped
        while pending and len(visited) < MAX_CANDIDATES and not stopped:
            url = pending.popleft()
            if url in visited or url in excluded:
                continue
            if cancelled():
                stopped = True
                return
            row = rows[url]
            channel: Channel = "github" if url.startswith("https://github.com/") else "web"
            visited.add(url)
            items = invoke(channel, "read", url)
            # A response for a different repository/site cannot establish this URL's contents.
            row.read = next((it for it in items if public_url(it.get("url", "")) == url), None)
            row.stamp = utcnow().isoformat()
            if items and row.read is None:
                warn(f"{channel} read · TARGET_MISMATCH")
            if row.read is None or not body(row.read):
                continue
            parent = card(row)
            if checkpoint:
                checkpoint(snapshot("partial"))
            for target, origin in resource_links(parent, row.read):
                if target in excluded:
                    continue
                child = rows.setdefault(target, Entry(target))
                if child is row or origin in child.via or len(child.via) >= 8:
                    continue
                child.via.extend(e for e in parent["evidence"] if e["source"] in {"paper", "user_link"} and e not in child.via)
                child.via.append(origin)
                child.via_official |= parent["classification"] == "official"
                if target not in visited:
                    pending.appendleft(target)

    read_candidates()
    verified_repo = any(kind_of(row.url) == "repository" and card(row)["classification"] == "official"
                        for row in rows.values() if row.read)
    for channel, query in ([] if verified_repo else _queries(paper)):
        for found in invoke(channel, "search", query)[:MAX_CANDIDATES]:
            target = public_url(found.get("url", ""))
            if not target or target in excluded:
                continue
            row = rows.setdefault(target, Entry(target))
            if row.found is None:
                row.found = found
            if target not in visited and target not in pending:
                pending.append(target)
    # Rank verified identifiers and repository links ahead of ambiguous search hits.
    pending = deque(sorted(dict.fromkeys(pending), key=lambda u: (
        not bool(rows[u].links or rows[u].via),
        not same_paper(paper, body(rows[u].found) + " " + str((rows[u].found or {}).get("title", ""))),
        kind_of(u) != "repository",
    )))
    read_candidates()
    if pending:
        warn("已达到候选核对上限。仍有候选未读取。")
    if not calls and not stopped and not cancelled():
        warn("缺少可向外查询的论文标识或公开链接。")
    status = "cancelled" if stopped or cancelled() else ("partial" if warnings else "completed")
    return snapshot(status)

