from __future__ import annotations

import json

import pytest

from paper_assistant.external_resources import (
    PaperMetadata,
    ReachFailure,
    SourceLink,
    lookup_resources,
)

TITLE = "Tidal Fields for Coastal Forecasting"
PAGE = "https://coastal-research.org/projects/tidal-fields"
REPO = "https://github.com/coastal-research/tidal-fields"
PAPER = PaperMetadata(TITLE, ("Alex Marin",), "10.1234/tidal", "2401.12345", 2024)


def item(url, text, title=TITLE, author=None, **raw):
    return {"url": url, "text": text, "title": title, "author": author, "raw": raw}


class FixtureReach:
    def __init__(self, replies=None):
        self.replies = replies or {}
        self.calls = []

    def call(self, channel, action, target, *, timeout, cancelled):
        self.calls.append((channel, action, target, timeout))
        response = self.replies.get((action, target), self.replies.get((channel, action), []))
        if isinstance(response, Exception):
            raise response
        return response


def test_paper_project_release_chain_and_separate_availability():
    paper_link = SourceLink(PAGE, 1, f"Our project page: {PAGE}. LOCAL_SECRET")
    repo_read = f"# Tidal Fields\nOfficial implementation of {TITLE} (arXiv:2401.12345).\nPretrained weights are available [here](https://huggingface.co/coastal/tidal).\nTraining data is not released."
    reach = FixtureReach({
        ("read", PAGE): [item(PAGE, f"{TITLE}\nWe release our [code]({REPO}).")],
        ("read", REPO): [item(REPO, repo_read, title="coastal-research/tidal-fields", license="MIT")],
    })
    logs = []
    result = lookup_resources(PAPER, [paper_link], client=reach, progress=logs.append)
    repo = next(c for c in result["candidates"] if c["url"] == REPO)
    assert result["status"] == "completed"
    assert result["verdict"] == repo["classification"] == "official"
    assert result["availability"] == {"code": "confirmed", "weights": "confirmed", "data": "unreleased"}
    assert {e["source"] for e in repo["evidence"]} >= {"paper", "project_page", "repository"}
    assert next(e for e in repo["evidence"] if e["source"] == "paper")["page"] == 1
    assert all(e["checked_at"] and e["quote"] for e in repo["evidence"])
    assert logs == result["calls"]
    assert "LOCAL_SECRET" not in json.dumps(reach.calls)
    assert all(0 < call[-1] <= 15 for call in reach.calls)


def test_reference_and_negated_release_are_never_official_or_available():
    borrowed = "https://github.com/baseline/benchmark"
    unrelated = "https://github.com/who/tidal"
    unoff = "https://github.com/community/tidal"
    reach = FixtureReach({
        ("github", "search"): [item(unrelated, TITLE), item(unoff, TITLE), item(borrowed, TITLE)],
        ("read", unrelated): [item(unrelated, f"# Tidal Fields\nUnrelated simulation tool.\n## References\n{TITLE} 10.1234/tidal")],
        ("read", unoff): [item(unoff, f"An unofficial implementation of {TITLE}. Code is provided. Weights will be released.")],
        ("read", borrowed): [item(borrowed, f"The official implementation of {TITLE}.")],
    })
    result = lookup_resources(PAPER, [SourceLink(borrowed, 7, "Baseline introduced in [4].", True)], client=reach)
    assert result["verdict"] == "third_party"
    assert result["availability"] == dict.fromkeys(("code", "data", "weights"), "unknown")
    assert next(c for c in result["candidates"] if c["url"] == unoff)["classification"] == "third_party"
    assert not any(c["classification"] in ("likely", "official") for c in result["candidates"])
    assert not any(call[2] == borrowed for call in reach.calls)


def test_search_alone_cannot_verify_and_partial_is_not_an_absence_claim():
    reach = FixtureReach({
        ("github", "search"): [item(REPO, f"Official implementation of {TITLE}")],
        ("web", "search"): ReachFailure("RATE_LIMITED"),
        ("read", REPO): ReachFailure("TIMEOUT"),
    })
    result = lookup_resources(PAPER, [], client=reach)
    assert (result["status"], result["verdict"]) == ("partial", "uncertain")
    assert {c.get("code") for c in result["calls"]} >= {"RATE_LIMITED", "TIMEOUT"}
    assert result["warnings"]


def test_empty_clean_search_and_cancellation():
    assert lookup_resources(PAPER, [], client=FixtureReach())["verdict"] == "not_found"
    reach = FixtureReach()
    res = lookup_resources(PAPER, [], client=reach, cancelled=lambda: True)
    assert res["status"] == "cancelled" and res["verdict"] == "uncertain" and not reach.calls


def test_deadline_and_results_are_bounded(monkeypatch):
    import paper_assistant.external_resources.lookup as engine

    elapsed = [0.0]
    monkeypatch.setattr(engine, "monotonic", lambda: elapsed[0])
    observations = []
    links = [SourceLink(f"https://coastal-research.org/project-{i}", 1, "Our project page.") for i in range(40)]

    class Slow(FixtureReach):
        def call(self, *args, **kwargs):
            result = super().call(*args, **kwargs)
            observations.append(kwargs["timeout"])
            elapsed[0] += kwargs["timeout"]
            return result

    result = lookup_resources(PAPER, links, client=Slow())
    assert result["status"] == "partial"
    assert sum(observations) <= 90
    assert len(result["calls"]) <= 12 and len(result["candidates"]) <= 5


@pytest.mark.parametrize("bad", [
    "file:///etc/passwd", "http://127.0.0.1/a", "http://2130706433/a",
    "https://user:p@foo.com/a", "https://metadata.google.internal/",
    "https://example.org/a?access_token=secret", "http://[::1]/", "http://10.1.2.3/",
    "https://github.com/bad/../private", "https://github.com/x/r/discussions/2",
    "https://host.localdomain/path", "https://github.com.evil.org/o/r?token=secret",
])
def test_private_or_unsupported_links_do_not_reach_adaptor(bad):
    reach = FixtureReach({("web", "search"): [item(bad, "Official source code.")]})
    result = lookup_resources(PAPER, [SourceLink(bad, 1, "Our code")], client=reach)
    assert not any(call[2] == bad for call in reach.calls)
    assert not any(c["url"] == bad for c in result["candidates"])


def test_paper_metadata_does_not_forward_raw_multiline_text():
    reach = FixtureReach()
    lookup_resources(PaperMetadata("Tidal Fields\nLOCAL_PRIVATE_PARAGRAPH", ("Alex\nPRIVATE_NAME",)), [], client=reach)
    assert "PRIVATE" not in json.dumps(reach.calls)


@pytest.mark.parametrize("consent", [True, False])
def test_github_queries_use_only_granted_title_and_versionless_arxiv(consent):
    paper = PaperMetadata(TITLE if consent else "", arxiv_id="2401.12345v4", local_title=TITLE)
    reach = FixtureReach()
    lookup_resources(paper, [], client=reach)
    terms = [target for channel, action, target, _ in reach.calls
             if (channel, action) == ("github", "search")]
    assert terms == ([f'"{TITLE}" in:readme'] if consent else []) + ['"2401.12345" in:readme']
    if not consent:
        assert TITLE not in json.dumps(reach.calls)


def test_retrieved_project_may_link_unrelated_baselines():
    reach = FixtureReach({
        ("read", PAGE): [item(PAGE, f"{TITLE}\nOur project page.\nRelated work: [baseline]({REPO}).")],
        ("read", REPO): [item(REPO, f"Official implementation of another method.\nReferences: {TITLE}.")],
    })
    result = lookup_resources(PAPER, [SourceLink(PAGE, 1, "Our project page.")], client=reach)
    assert result["availability"]["code"] == "unknown"
    assert not any(c["url"] == REPO and c["classification"] == "official" for c in result["candidates"])


def test_direct_paper_code_label_skips_outbound_search_and_scopes_status_clauses():
    reach = FixtureReach({("read", REPO): [item(REPO, f"Official implementation of {TITLE}.\n"
        f"Our code is available at {REPO}, but pretrained weights will be released later.",
        title="coastal-research/tidal-fields", commit="a" * 40)]})
    result = lookup_resources(PAPER, [SourceLink(REPO, 1, f"Code — {REPO}")], client=reach)
    assert [(c[0], c[1]) for c in reach.calls] == [("github", "read")]
    assert result["verdict"] == "official"
    assert result["availability"] == {"code":"confirmed", "weights":"unreleased", "data":"unknown"}
    assert result["candidates"][0]["revision"] == "a" * 40


def test_current_cover_affiliation_and_method_name_anchor_author_project():
    page = "https://coastalfields.org/blog/pi0"
    paper = PaperMetadata("A Compact Model for Coastal Monitoring")
    link = SourceLink(page, 1, f"π … 0 … Coastal Fields … Authors … {page}")
    reach = FixtureReach({("read",page): [item(page,"We introduce our first coastal estimator, π₀.",
                                               title="π₀: Our First Coastal Estimator")]})
    result = lookup_resources(paper, [link], client=reach)
    assert result["verdict"] == "official"


def test_identifier_only_does_not_send_title_and_manual_url_only_skips_search():
    paper = PaperMetadata("", doi="10.1234/tidal", local_title=TITLE, local_authors=("Alex Marin",))
    reach = FixtureReach()
    lookup_resources(paper, [], client=reach)
    assert "10.1234/tidal" in str(reach.calls) and TITLE not in str(reach.calls)
    reach = FixtureReach({("read",REPO): [item(REPO, f"Our official implementation of {TITLE}.")]})
    result = lookup_resources(PaperMetadata("",local_title=TITLE), [SourceLink(REPO,user_provided=True)], client=reach)
    assert len(reach.calls) == 1 and reach.calls[0][1] == "read"
    assert result["verdict"] == "likely" and result["candidates"][0]["evidence"][0]["source"] == "user_link"


def test_citation_only_in_another_implementation_and_issue_are_not_authority():
    issue = REPO + "/issues/2"
    reach = FixtureReach({("read", REPO):[item(REPO,f"The official implementation of 'Sand Drift'.\nReferences: {TITLE}.",title="coastal/sand")],
                          ("read", issue):[item(issue,f"The official implementation of {TITLE}",title="Porting notes")]})
    result = lookup_resources(PAPER,[SourceLink(REPO,2,f"Our code is available at {REPO}"),
                                     SourceLink(issue,user_provided=True)], client=reach)
    assert result["verdict"] == "uncertain"
    assert next(c for c in result["candidates"] if c["url"] == issue)["evidence"][-1]["source"] == "community_report"


def test_readme_listed_assets_start_link_and_material_checkpoint():
    readme = (f"Official code for {TITLE}\n## Installation\n"
              "| [checkpoints/](checkpoints/) | Model checkpoints |\n"
              "| [data/run.npz](data/run.npz) | Training dataset |")
    checkpoints, events = [], []
    reach = FixtureReach({("read", REPO): [item(REPO, readme)]})
    result = lookup_resources(PAPER, [SourceLink(REPO, 1, f"Code: {REPO}")], client=reach,
                              checkpoint=checkpoints.append, started=events.append)
    assert result["candidates"][0]["start_url"] == REPO+"#installation"
    evidence = result["candidates"][0]["evidence"]
    assert {e.get("resource_url") for e in evidence} >= {
        REPO+"/tree/HEAD/checkpoints", REPO+"/blob/HEAD/data/run.npz"}
    assert len(checkpoints) == len(events) == 1
    assert checkpoints[0]["status"] == "partial" and events[0]["status"] == "running"


def test_variant_table_does_not_declare_the_entire_dataset_unreleased():
    readme = (f"Official code for {TITLE}\n## Pre-trained models\n"
              "| Evaluation task | Download |\n| --- | --- |\n"
              "| 32x32 on the Coastal dataset | Coming soon |")
    reach = FixtureReach({("read", REPO): [item(REPO, readme)]})
    result = lookup_resources(PAPER, [SourceLink(REPO, 1, f"Code: {REPO}")], client=reach)
    assert result["availability"] == {"code": "confirmed", "weights": "unknown", "data": "unknown"}


def test_paper_with_versioned_arxiv_can_match_a_repository_with_unversioned_id():
    paper = PaperMetadata("", local_title=TITLE, arxiv_id="2401.12345v4")
    readme = "# Source release\nImplementation of arXiv:2401.12345."
    reach = FixtureReach({("read", REPO): [item(REPO, readme, title="model-repo")]})
    result = lookup_resources(paper, [SourceLink(REPO, 1, f"Code: {REPO}")], client=reach)
    assert result["verdict"] == "official"
    assert len(reach.calls) == 1


def test_blocked_project_page_keeps_its_paper_anchor_among_search_hits():
    candidates = [item(f"https://github.com/community/repo{i}", TITLE) for i in range(5)]
    reach = FixtureReach({("read", PAGE): ReachFailure("PLATFORM_BLOCKED"),
                          ("web", "search"): candidates})
    result = lookup_resources(PAPER, [SourceLink(PAGE, 1, f"Our project page: {PAGE}")], client=reach)
    assert len(result["candidates"]) == 5
    page = next(c for c in result["candidates"] if c["url"] == PAGE)
    assert page["classification"] == "uncertain" and page["evidence"][0]["page"] == 1


def test_authorship_disclaimer_does_not_make_released_code_unavailable():
    readme = (f"An unofficial implementation of {TITLE}.\n"
              "This repository is unofficial and is not affiliated with the paper authors.\n"
              "The weights have not yet been published.")
    reach = FixtureReach({("github","search"): [item(REPO, TITLE)], ("read", REPO): [item(REPO, readme)]})
    candidate = lookup_resources(PAPER, [], client=reach)["candidates"][0]
    assert candidate["classification"] == "third_party"
    assert candidate["availability"] == {"code":"confirmed", "weights":"unreleased", "data":"unknown"}

def test_published_code_and_models_anchor_bridges_an_availability_line():
    from types import SimpleNamespace
    from paper_assistant.agent.resource_requests import _source_links
    from paper_assistant.external_resources.evidence import paper_anchor

    def parsed_blocks(*texts):
        blocks = [SimpleNamespace(page_index=0, reading_order=i, block_id=str(i), raw_text=value,
                                  bbox=SimpleNamespace(x0=40, x1=240, y0=100+i*10, y1=110+i*10),
                                  text=value, section_path=[]) for i,value in enumerate(texts)]
        return SimpleNamespace(pages=[SimpleNamespace(height=800)], blocks=blocks)

    for texts in [(f"Code and pre-trained models are available at {REPO}.",),
                  ("Models and code are", f"available at {REPO}.")]:
        [entry] = _source_links(parsed_blocks(*texts))
        assert not entry["is_reference"]
        assert paper_anchor(PAPER, SourceLink(**entry))
    [baseline] = _source_links(parsed_blocks(f"The baseline code and models are available at {REPO}."))
    assert baseline["is_reference"]


def test_interleaved_columns_and_wrapped_printed_url_in_adjacent_blocks():
    from types import SimpleNamespace

    from paper_assistant.agent.resource_requests import _source_links
    from paper_assistant.schemas.documents import BBox, ParsedBlock

    right = "https://github.com/another/baseline"
    rows = [
        (40, 100, "Our code is available at"),
        (350, 100, "We rely on the baseline at"),
        (40, 112, "https://github.com/coastal-research"),
        (350, 112, right),
        (40, 124, "/tidal-fields."),
    ]
    blocks = [ParsedBlock(block_id=str(i), page_index=0, reading_order=i, kind="text",
                          bbox=BBox(x0=x, x1=x+200, y0=y, y1=y+10), text=label)
              for i, (x, y, label) in enumerate(rows)]
    links = _source_links(SimpleNamespace(pages=[SimpleNamespace(height=800)], blocks=blocks))
    assert {link["url"]: link["is_reference"] for link in links} == {REPO: False, right: True}

