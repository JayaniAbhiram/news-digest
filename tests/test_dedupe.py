from datetime import datetime, timedelta, timezone

from app.dedupe import dedupe_articles, normalize_title, normalize_url
from app.models import Article

T0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)


def art(title, url, minutes=0, domain="reuters.com", publisher="Reuters"):
    return Article(
        title=title, url=url, publisher=publisher, domain=domain,
        published_at=T0 + timedelta(minutes=minutes),
    )


def test_normalize_title():
    assert normalize_title("  OpenAI   Launches   GPT-5!!  ") == "openai launches gpt5"
    assert normalize_title("A,\tB\nC.") == "a b c"


def test_exact_url_duplicates_removed_keep_earliest():
    late = art("Same story", "https://reuters.com/a", minutes=30)
    early = art("Same story, different title entirely", "https://www.reuters.com/a/?utm_source=x#frag", minutes=5)
    out = dedupe_articles([late, early])
    assert len(out) == 1
    assert out[0].published_at == early.published_at


def test_normalize_url_ignores_tracking_and_case():
    assert normalize_url("https://WWW.Example.com/a/?utm_medium=z&id=1#x") == normalize_url("http://example.com/a?id=1")


def test_fuzzy_duplicates_removed_keep_earliest():
    a = art("OpenAI launches new model GPT-5 today", "https://reuters.com/1", minutes=20)
    b = art("OpenAI launches new model GPT-5 today.", "https://bbc.com/2", minutes=2, domain="bbc.com", publisher="BBC")
    out = dedupe_articles([a, b])
    assert len(out) == 1
    assert out[0].publisher == "BBC"  # earliest wins


def test_distinct_titles_kept():
    a = art("OpenAI launches new model", "https://reuters.com/1")
    b = art("EU parliament votes on chip subsidies", "https://reuters.com/2", minutes=1)
    assert len(dedupe_articles([a, b])) == 2


def test_threshold_is_085():
    a = art("abcdefghij" * 2, "https://x.com/1")
    close = art("abcdefghij" * 2 + "k", "https://x.com/2", minutes=1)  # ratio ~0.98
    far = art("abcdefghij" * 3, "https://x.com/3", minutes=2)  # ratio 0.80
    assert len(dedupe_articles([a, close])) == 1
    assert len(dedupe_articles([a, far])) == 2


def test_cross_publisher_duplicate_is_recorded_as_coverage():
    a = art("Anthropic releases new Claude model", "https://reuters.com/1", minutes=1)
    b = art("Anthropic releases new Claude model", "https://bbc.com/2", minutes=9, domain="bbc.com", publisher="BBC")
    out = dedupe_articles([a, b])
    assert len(out) == 1
    assert [c.url for c in out[0].also_covered_by] == ["https://bbc.com/2"]


def test_same_domain_duplicate_not_counted_as_coverage():
    a = art("Anthropic releases new Claude model", "https://reuters.com/1", minutes=1)
    b = art("Anthropic releases new Claude model", "https://reuters.com/2", minutes=9)
    assert dedupe_articles([a, b])[0].also_covered_by == []


def test_input_not_mutated_and_empty_ok():
    a = art("Anthropic releases new Claude model", "https://reuters.com/1")
    b = art("Anthropic releases new Claude model", "https://bbc.com/2", minutes=3, domain="bbc.com")
    dedupe_articles([a, b])
    assert a.also_covered_by == []
    assert dedupe_articles([]) == []
