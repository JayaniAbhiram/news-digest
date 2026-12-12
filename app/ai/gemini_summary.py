"""Gemini: cross-source verification and digest-body generation."""

from __future__ import annotations

import httpx

from app.ai.prompts import (
    VERIFY_SYSTEM,
    build_summary_user,
    build_verify_user,
    call_and_parse,
    parse_events,
    summary_system,
)
from app.config import Settings, TopicConfig
from app.http_client import ProviderError, request_with_retry
from app.models import Article, RawEvent

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


async def _generate(
    client: httpx.AsyncClient, settings: Settings, system: str, user: str, json_mode: bool, temperature: float
) -> str:
    config: dict = {"temperature": temperature}
    if json_mode:
        config["responseMimeType"] = "application/json"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": config,
    }
    resp = await request_with_retry(
        client,
        "gemini",
        "POST",
        f"{GEMINI_BASE_URL}/{settings.gemini_model}:generateContent",
        headers={"x-goog-api-key": settings.gemini_api_key},  # header, so it never appears in a URL
        json=body,
    )
    try:
        parts = resp.json()["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ProviderError("gemini", "no usable candidate in response") from exc
    if not text.strip():
        raise ProviderError("gemini", "empty completion")
    return text


async def verify_with_gemini(
    client: httpx.AsyncClient, settings: Settings, topic: TopicConfig, articles: list[Article]
) -> list[RawEvent]:
    user = build_verify_user(topic, articles)

    async def call() -> str:
        return await _generate(client, settings, VERIFY_SYSTEM, user, json_mode=True, temperature=0.1)

    return await call_and_parse("gemini", call, parse_events)


async def summarize_with_gemini(
    client: httpx.AsyncClient,
    settings: Settings,
    topic: TopicConfig,
    events: list[dict],
    words: int,
    feedback: str | None,
) -> str:
    return await _generate(
        client, settings, summary_system(words), build_summary_user(topic, events, words, feedback),
        json_mode=False, temperature=0.2,
    )
