"""Currents API client (primary news source)."""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from app.http_client import ProviderError, request_with_retry
from app.models import Article, normalize_domain, parse_timestamp

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.currentsapi.services/v1/search"


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def parse_item(item: dict, source: str = "currents") -> Article | None:
    """Convert one API item to an Article; None if title/url are unusable."""
    title = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip()
    domain = normalize_domain(url)
    if not title or not url.startswith(("http://", "https://")) or not domain:
        return None
    return Article(
        title=title,
        description=str(item.get("description") or "").strip(),
        url=url,
        publisher=domain,  # replaced by the display name once the domain is trusted
        domain=domain,
        published_at=parse_timestamp(item.get("published")),
        source_api=source,
    )


async def _search(
    client: httpx.AsyncClient, api_key: str, keywords: str, start: datetime, end: datetime
) -> list[dict]:
    params = {"keywords": keywords, "language": "en", "start_date": _fmt(start), "end_date": _fmt(end)}
    headers = {"Authorization": api_key}
    try:
        resp = await request_with_retry(client, "currents", "GET", SEARCH_URL, params=params, headers=headers)
    except ProviderError as exc:
        if exc.status != 400:
            raise
        # Be tolerant of date-format rejection: the window is enforced client-side anyway.
        params = {"keywords": keywords, "language": "en"}
        resp = await request_with_retry(client, "currents", "GET", SEARCH_URL, params=params, headers=headers)
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError("currents", "response was not JSON") from exc
    if not isinstance(data, dict) or data.get("status") != "ok":
        raise ProviderError("currents", "API returned a non-ok status")
    news = data.get("news")
    return news if isinstance(news, list) else []


async def fetch_currents(
    client: httpx.AsyncClient, api_key: str, query: str, start: datetime, end: datetime
) -> list[Article]:
    """One request per run, using the topic query verbatim as ``keywords``."""
    items = await _search(client, api_key, query.strip(), start, end)
    articles: list[Article] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        article = parse_item(item)
        if article is None:
            logger.debug("currents: skipped item without usable title/url")
            continue
        articles.append(article)
    return articles
