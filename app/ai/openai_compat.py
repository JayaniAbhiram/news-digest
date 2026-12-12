"""Client for OpenAI-compatible chat endpoints (Groq and Mistral)."""

from __future__ import annotations

import httpx

from app.ai.prompts import (
    RELEVANCE_SYSTEM,
    VERIFY_SYSTEM,
    build_relevance_user,
    build_verify_user,
    call_and_parse,
    parse_events,
    parse_relevance,
)
from app.config import TopicConfig
from app.http_client import ProviderError, request_with_retry
from app.models import Article, RawEvent, RelevanceResult


async def chat(
    client: httpx.AsyncClient,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    system: str,
    user: str,
    json_mode: bool,
    temperature: float = 0.1,
) -> str:
    body: dict = {
        "model": model,
        "temperature": temperature,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    resp = await request_with_retry(
        client,
        provider,
        "POST",
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
    )
    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ProviderError(provider, "unexpected response shape") from exc
    if not isinstance(content, str) or not content.strip():
        raise ProviderError(provider, "empty completion")
    return content


async def classify_relevance(
    client: httpx.AsyncClient,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    topic: TopicConfig,
    articles: list[Article],
) -> list[RelevanceResult]:
    user = build_relevance_user(topic, articles)

    async def call() -> str:
        return await chat(
            client, provider=provider, base_url=base_url, api_key=api_key, model=model,
            system=RELEVANCE_SYSTEM, user=user, json_mode=True,
        )

    return await call_and_parse(provider, call, parse_relevance)


async def verify_events(
    client: httpx.AsyncClient,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    topic: TopicConfig,
    articles: list[Article],
) -> list[RawEvent]:
    user = build_verify_user(topic, articles)

    async def call() -> str:
        return await chat(
            client, provider=provider, base_url=base_url, api_key=api_key, model=model,
            system=VERIFY_SYSTEM, user=user, json_mode=True,
        )

    return await call_and_parse(provider, call, parse_events)
