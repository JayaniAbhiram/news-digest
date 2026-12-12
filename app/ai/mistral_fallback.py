"""Mistral: fallback for relevance filtering, verification and summarisation."""

from __future__ import annotations

import httpx

from app.ai.openai_compat import chat, classify_relevance, verify_events
from app.ai.prompts import build_summary_user, summary_system
from app.config import Settings, TopicConfig
from app.models import Article, RawEvent, RelevanceResult

MISTRAL_BASE_URL = "https://api.mistral.ai/v1"


async def classify_with_mistral(
    client: httpx.AsyncClient, settings: Settings, topic: TopicConfig, articles: list[Article]
) -> list[RelevanceResult]:
    return await classify_relevance(
        client, provider="mistral", base_url=MISTRAL_BASE_URL, api_key=settings.mistral_api_key,
        model=settings.mistral_model, topic=topic, articles=articles,
    )


async def verify_with_mistral(
    client: httpx.AsyncClient, settings: Settings, topic: TopicConfig, articles: list[Article]
) -> list[RawEvent]:
    return await verify_events(
        client, provider="mistral", base_url=MISTRAL_BASE_URL, api_key=settings.mistral_api_key,
        model=settings.mistral_model, topic=topic, articles=articles,
    )


async def summarize_with_mistral(
    client: httpx.AsyncClient,
    settings: Settings,
    topic: TopicConfig,
    events: list[dict],
    words: int,
    feedback: str | None,
) -> str:
    return await chat(
        client, provider="mistral", base_url=MISTRAL_BASE_URL, api_key=settings.mistral_api_key,
        model=settings.mistral_model, system=summary_system(words),
        user=build_summary_user(topic, events, words, feedback), json_mode=False, temperature=0.2,
    )
