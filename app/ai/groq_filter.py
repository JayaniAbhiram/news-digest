"""Fast relevance classification via Groq (OpenAI-compatible endpoint)."""

from __future__ import annotations

import httpx

from app.ai.openai_compat import classify_relevance
from app.config import Settings, TopicConfig
from app.models import Article, RelevanceResult

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


async def classify_with_groq(
    client: httpx.AsyncClient, settings: Settings, topic: TopicConfig, articles: list[Article]
) -> list[RelevanceResult]:
    return await classify_relevance(
        client,
        provider="groq",
        base_url=GROQ_BASE_URL,
        api_key=settings.groq_api_key,
        model=settings.groq_model,
        topic=topic,
        articles=articles,
    )
