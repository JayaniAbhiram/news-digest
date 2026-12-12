from datetime import datetime, timezone

import pytest

from app.ai.prompts import InvalidOutput, parse_events, parse_relevance
from app.config import load_trusted_domains
from app.models import Article, RelevanceResult, normalize_domain
from app.relevance import filter_by_relevance, filter_trusted, match_trusted

TRUSTED = {"reuters.com": "Reuters", "bbc.co.uk": "BBC", "timesofindia.indiatimes.com": "The Times of India"}


def art(domain, title="t"):
    return Article(
        title=title, url=f"https://{domain}/{title}", publisher=domain, domain=domain,
        published_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
    )


# ------------------------------------------------------------------ domain allowlist
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://www.Reuters.com/world/x", "reuters.com"),
        ("WWW.BBC.CO.UK", "bbc.co.uk"),
        ("m.reuters.com:443", "reuters.com"),
        ("amp.example.org", "example.org"),
        ("", ""),
    ],
)
def test_normalize_domain(raw, expected):
    assert normalize_domain(raw) == expected


def test_allowlist_keeps_trusted_and_sets_publisher_name():
    kept, rejected = filter_trusted([art("www.reuters.com"), art("blog.example.com")], TRUSTED)
    assert [a.publisher for a in kept] == ["Reuters"]
    assert rejected == 1


def test_subdomains_match_but_lookalikes_do_not():
    assert match_trusted("feeds.reuters.com", TRUSTED) == "Reuters"
    assert match_trusted("timesofindia.indiatimes.com", TRUSTED) == "The Times of India"
    assert match_trusted("indiatimes.com", TRUSTED) is None  # parent of an allowlisted subdomain
    assert match_trusted("notreuters.com", TRUSTED) is None
    assert match_trusted("reuters.com.evil.io", TRUSTED) is None
    assert match_trusted("com", TRUSTED) is None


def test_rejected_domains_logged_at_debug(caplog):
    with caplog.at_level("DEBUG", logger="app.relevance"):
        filter_trusted([art("sketchy.example")], TRUSTED)
    assert "sketchy.example" in caplog.text


def test_shipped_allowlist_loads_and_has_core_outlets():
    trusted = load_trusted_domains()
    for d in ("reuters.com", "apnews.com", "bbc.com", "theguardian.com"):
        assert d in trusted


# ------------------------------------------------------------------ relevance threshold
def res(i, score, about=True):
    return RelevanceResult(index=i, relevance=score, is_about_topic=about)


def test_threshold_is_inclusive():
    arts = [art("reuters.com", str(i)) for i in range(4)]
    kept, rejected = filter_by_relevance(arts, [res(0, 10), res(1, 8), res(2, 7), res(3, 0)], 8)
    assert [a.title for a in kept] == ["0", "1"]
    assert rejected == 2
    assert [a.relevance for a in kept] == [10, 8]


def test_off_topic_flag_overrides_high_score():
    kept, _ = filter_by_relevance([art("reuters.com")], [res(0, 9, about=False)], 8)
    assert kept == []


def test_missing_result_is_rejected():
    kept, rejected = filter_by_relevance([art("reuters.com", "a"), art("reuters.com", "b")], [res(0, 9)], 8)
    assert [a.title for a in kept] == ["a"]
    assert rejected == 1


def test_out_of_range_scores_are_clamped():
    assert RelevanceResult(index=0, relevance=14, is_about_topic=True).relevance == 10
    assert RelevanceResult(index=0, relevance="7.6", is_about_topic=True).relevance == 8


# ------------------------------------------------------------------ strict model-output parsing
def test_parse_relevance_accepts_fenced_json():
    text = '```json\n{"results":[{"index":0,"title":"x","relevance":9,"is_about_topic":true,"reason":"r"}]}\n```'
    assert parse_relevance(text)[0].relevance == 9


@pytest.mark.parametrize("bad", ["", "nope", '{"results": []}', '{"results":[{"index":"a"}]}', "[1,2]"])
def test_parse_relevance_rejects_garbage(bad):
    with pytest.raises(InvalidOutput):
        parse_relevance(bad)


def test_unknown_event_status_becomes_unconfirmed():
    ev = parse_events('{"events":[{"headline":"h","status":"maybe","source_urls":[]}]}')[0]
    assert ev.status.value == "UNCONFIRMED"
