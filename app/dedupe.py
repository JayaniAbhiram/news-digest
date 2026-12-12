"""In-batch deduplication (exact URL and fuzzy title). Nothing is persisted."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit

from app.models import Article, CoverageRef

SIMILARITY_THRESHOLD = 0.85
_TRACKING_PARAMS = {"fbclid", "gclid", "ref", "ref_src", "cmpid", "ocid"}
_WS = re.compile(r"\s+")


def normalize_title(title: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    lowered = title.lower()
    no_punct = "".join(ch for ch in lowered if not unicodedata.category(ch).startswith("P"))
    return _WS.sub(" ", no_punct).strip()


def normalize_url(url: str) -> str:
    """Canonical form for exact-duplicate detection (case, www, tracking params, fragment)."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    )
    return f"{host}{parts.path.rstrip('/')}" + (f"?{urlencode(query)}" if query else "")


def dedupe_articles(articles: list[Article], threshold: float = SIMILARITY_THRESHOLD) -> list[Article]:
    """Drop duplicate URLs and near-duplicate titles, keeping the earliest published copy.

    A near-duplicate from a *different* domain is not discarded outright: it is attached to
    the kept article as ``also_covered_by`` so the verifier can still see corroboration.
    """
    ordered = sorted(
        articles,
        key=lambda a: (a.published_at is None, a.published_at.timestamp() if a.published_at else 0.0),
    )
    kept: list[Article] = []
    kept_titles: list[str] = []
    seen_urls: set[str] = set()
    for article in ordered:
        url_key = normalize_url(article.url)
        if url_key in seen_urls:
            continue
        seen_urls.add(url_key)

        title_key = normalize_title(article.title)
        match_idx = None
        if title_key:
            for i, other in enumerate(kept_titles):
                if other and SequenceMatcher(None, title_key, other).ratio() >= threshold:
                    match_idx = i
                    break
        if match_idx is None:
            kept.append(article.model_copy(deep=True))
            kept_titles.append(title_key)
            continue

        winner = kept[match_idx]
        if article.domain != winner.domain and all(c.url != article.url for c in winner.also_covered_by):
            winner.also_covered_by.append(
                CoverageRef(
                    publisher=article.publisher,
                    domain=article.domain,
                    url=article.url,
                    published_at=article.published_at,
                )
            )
    return kept
