"""GNews API client (optional fallback news source)."""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from app.http_client import ProviderError, request_with_retry
from app.models import Article, normalize_domain, parse_timestamp

logger = logging.getLogger(__name__)

SEARCH_URL = "https://gnews.io/api/v4/search"


async def fetch_gnews(
    client: httpx.AsyncClient, api_key: str, query: str, start: datetime, end: datetime
) -> list[Article]:
    params = {
        "q": query.strip(),
        "lang": "en",
        "max": 10,
        "sortby": "publishedAt",
        "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "apikey": api_key,
    }
    resp = await request_with_retry(client, "gnews", "GET", SEARCH_URL, params=params)
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError("gnews", "response was not JSON") from exc
    items = data.get("articles") if isinstance(data, dict) else None
    articles: list[Article] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        domain = normalize_domain(url)
        if not title or not url.startswith(("http://", "https://")) or not domain:
            logger.debug("gnews: skipped item without usable title/url")
            continue
        articles.append(
            Article(
                title=title,
                description=str(item.get("description") or "").strip(),
                url=url,
                publisher=domain,
                domain=domain,
                published_at=parse_timestamp(item.get("publishedAt")),
                source_api="gnews",
            )
        )
    return articles
