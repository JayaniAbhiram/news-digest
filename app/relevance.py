"""Deterministic filters: time window, trusted domains and relevance threshold."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from app.models import Article, RelevanceResult, normalize_domain

logger = logging.getLogger(__name__)

# Publisher clocks drift; tolerate tiny future timestamps but not obviously wrong ones.
FUTURE_TOLERANCE = timedelta(minutes=5)


def filter_by_window(
    articles: list[Article], now: datetime, window_hours: float
) -> tuple[list[Article], int]:
    """Keep articles published in ``[now - window, now + tolerance]``.

    An article exactly ``window_hours`` old is kept; anything older is rejected.
    Missing/unparseable timestamps are rejected. Returns ``(kept, rejected_count)``.
    """
    cutoff = now - timedelta(hours=window_hours)
    kept: list[Article] = []
    for article in articles:
        ts = article.published_at
        if ts is None:
            logger.debug("time filter: no usable timestamp, rejected %s", article.domain)
            continue
        if ts < cutoff or ts > now + FUTURE_TOLERANCE:
            logger.debug("time filter: %s outside window, rejected", article.domain)
            continue
        kept.append(article)
    return kept, len(articles) - len(kept)


def match_trusted(domain: str, trusted: dict[str, str]) -> str | None:
    """Return the publisher name if ``domain`` or a parent domain is allowlisted."""
    host = normalize_domain(domain)
    labels = host.split(".")
    for i in range(len(labels) - 1):  # never match a bare TLD
        suffix = ".".join(labels[i:])
        if suffix in trusted:
            return trusted[suffix]
    return None


def filter_trusted(articles: list[Article], trusted: dict[str, str]) -> tuple[list[Article], int]:
    """Keep only allowlisted domains and set the publisher display name."""
    kept: list[Article] = []
    for article in articles:
        name = match_trusted(article.domain, trusted)
        if name is None:
            logger.debug("domain filter: rejected %s", normalize_domain(article.domain))
            continue
        kept.append(article.model_copy(update={"publisher": name}))
    return kept, len(articles) - len(kept)


def filter_by_relevance(
    articles: list[Article], results: list[RelevanceResult], min_relevance: int
) -> tuple[list[Article], int]:
    """Keep articles the classifier marked on-topic with score >= ``min_relevance``.

    ``results[i].index`` refers to ``articles[index]``. Articles with no result are rejected.
    """
    by_index = {r.index: r for r in results}
    kept: list[Article] = []
    for i, article in enumerate(articles):
        res = by_index.get(i)
        if res is None or not res.is_about_topic or res.relevance < min_relevance:
            continue
        kept.append(article.model_copy(update={"relevance": res.relevance}))
    return kept, len(articles) - len(kept)
