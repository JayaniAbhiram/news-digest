"""Entry point: ``python -m app.main``.

Stateless: reads config from the repo, secrets from the environment, keeps
everything in memory and writes nothing to disk.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TypeVar

import httpx

from app.ai.gemini_summary import summarize_with_gemini, verify_with_gemini
from app.ai.groq_filter import classify_with_groq
from app.ai.mistral_fallback import classify_with_mistral, summarize_with_mistral, verify_with_mistral
from pydantic import ValidationError

from app.config import AppConfig, Settings, TopicConfig, load_config, load_dotenv, load_trusted_domains
from app.dedupe import dedupe_articles
from app.digest import (
    body_problem,
    count_words,
    finalize_body,
    format_digest,
    format_empty,
    format_failure,
    resolve_events,
)
from app.http_client import ProviderError, make_client
from app.logging_config import setup_logging
from app.models import Article, Event
from app.relevance import filter_by_relevance, filter_by_window, filter_trusted
from app.sources.currents import fetch_currents
from app.sources.gnews import fetch_gnews
from app.telegram import TelegramError, send_message

logger = logging.getLogger("app.main")

MAX_ARTICLES = 20
SLOT_MINUTES = 30  # must equal the external timer interval
T = TypeVar("T")


class PipelineFailure(Exception):
    """A stage could not complete; the message is safe to show in a Telegram alert."""


@dataclass
class RunContext:
    client: httpx.AsyncClient
    settings: Settings
    config: AppConfig
    trusted: dict[str, str]
    now: datetime
    run_id: str
    dry_run: bool = False


# --------------------------------------------------------------------------- scheduling
def due_topics(
    config: AppConfig, now_utc: datetime, only: set[str] | None = None
) -> list[tuple[TopicConfig, datetime]]:
    """Topics whose configured IST time fell within the current 30-minute slot.

    A time ``t`` is due when ``0 <= now - t < SLOT_MINUTES``. The workflow is triggered
    every 30 minutes (at :00 and :30), so each configured time matches exactly one run.
    ``only`` forces the named topics regardless of schedule (manual runs).
    """
    now_local = now_utc.astimezone(config.tz)
    result: list[tuple[TopicConfig, datetime]] = []
    for topic in config.topics:
        if only is not None:
            if topic.id in only:
                result.append((topic, now_local))
            continue
        slots = []
        for t in topic.times:
            hh, mm = (int(x) for x in t.split(":"))
            for day_offset in (0, -1):  # -1 handles slots just before midnight
                slot = (now_local + timedelta(days=day_offset)).replace(hour=hh, minute=mm, second=0, microsecond=0)
                if timedelta(0) <= now_local - slot < timedelta(minutes=SLOT_MINUTES):
                    slots.append(slot)
        if slots:
            result.append((topic, max(slots)))
    return result


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def resolve_forced(
    config: AppConfig, names: list[str], words: int | None = None, hours: float | None = None
) -> list[TopicConfig]:
    """Turn ``--topic`` values into topics.

    A value matching a configured topic (by id or name, case/spacing-insensitive) uses that
    topic's settings. Anything else becomes a one-off topic: the text is both its name and its
    search keywords, with default settings. Nothing is saved.
    """
    resolved: list[TopicConfig] = []
    for raw in names:
        key = slugify(raw)
        known = next((t for t in config.topics if t.id.lower() == raw.lower() or slugify(t.name) == key or t.id == key), None)
        topic = known or TopicConfig(id=key or "adhoc", name=raw.strip(), query=raw.strip(), times=["00:00"])
        if words is not None:
            topic = topic.model_copy(update={"words": words})
        if hours is not None:
            topic = topic.model_copy(update={"window_hours": hours})
        resolved.append(TopicConfig.model_validate(topic.model_dump()))
    return resolved


# --------------------------------------------------------------------------- stages
async def run_with_fallback(stage: str, providers: list[tuple[str, Callable[[], Awaitable[T]]]]) -> T:
    """Try providers in order; raise PipelineFailure if none is configured or all fail."""
    if not providers:
        raise PipelineFailure(f"No AI provider is configured for {stage}.")
    for name, call in providers:
        try:
            return await call()
        except ProviderError as exc:
            logger.warning("%s via %s failed: %s", stage, name, exc)
    raise PipelineFailure(f"All AI providers failed during {stage}.")


async def gather_articles(ctx: RunContext, topic: TopicConfig, counts: dict[str, int]) -> list[Article]:
    """Fetch -> time filter -> domain filter -> dedupe -> cap, using GNews only as a fallback."""
    window = topic.window_hours or ctx.config.window_hours
    start = ctx.now - timedelta(hours=window)
    s = ctx.settings
    sources: list[tuple[str, Callable[[], Awaitable[list[Article]]]]] = []
    if s.currents_api_key:
        sources.append(("currents", lambda: fetch_currents(ctx.client, s.currents_api_key, topic.query, start, ctx.now)))
    if s.gnews_api_key:
        sources.append(("gnews", lambda: fetch_gnews(ctx.client, s.gnews_api_key, topic.query, start, ctx.now)))
    if not sources:
        raise PipelineFailure("No news source API key is configured.")

    failures = 0
    eligible: list[Article] = []
    for name, fetch in sources:
        try:
            raw = await fetch()
        except ProviderError as exc:
            failures += 1
            logger.warning("news source %s failed: %s", name, exc)
            continue
        in_window, old = filter_by_window(raw, ctx.now, window)
        trusted, untrusted = filter_trusted(in_window, ctx.trusted)
        counts["fetched"] = counts.get("fetched", 0) + len(raw)
        counts["rejected_time"] = counts.get("rejected_time", 0) + old
        counts["rejected_domain"] = counts.get("rejected_domain", 0) + untrusted
        if trusted:
            eligible = trusted
            break
    if failures == len(sources):
        raise PipelineFailure("All news sources failed.")

    deduped = dedupe_articles(eligible)
    counts["rejected_duplicate"] = len(eligible) - len(deduped)
    deduped.sort(key=lambda a: a.published_at or ctx.now, reverse=True)
    capped = deduped[:MAX_ARTICLES]
    counts["candidates"] = len(capped)
    return capped


async def filter_relevance(
    ctx: RunContext, topic: TopicConfig, articles: list[Article], counts: dict[str, int]
) -> list[Article]:
    s, c = ctx.settings, ctx.client
    providers: list[tuple[str, Callable]] = []
    if s.groq_api_key:
        providers.append(("groq", lambda: classify_with_groq(c, s, topic, articles)))
    if s.mistral_api_key:
        providers.append(("mistral", lambda: classify_with_mistral(c, s, topic, articles)))
    results = await run_with_fallback("relevance filtering", providers)
    kept, rejected = filter_by_relevance(articles, results, topic.min_relevance)
    counts["rejected_relevance"] = rejected
    counts["relevant"] = len(kept)
    return kept


async def verify(ctx: RunContext, topic: TopicConfig, articles: list[Article]) -> list[Event]:
    s, c = ctx.settings, ctx.client
    providers: list[tuple[str, Callable]] = []
    if s.gemini_api_key:
        providers.append(("gemini", lambda: verify_with_gemini(c, s, topic, articles)))
    if s.mistral_api_key:
        providers.append(("mistral", lambda: verify_with_mistral(c, s, topic, articles)))
    raw = await run_with_fallback("verification", providers)
    return resolve_events(raw, articles, topic.max_stories)


async def write_body(ctx: RunContext, topic: TopicConfig, events: list[Event]) -> str:
    """Ask Gemini (then Mistral) for an exactly-N-word body; correct once, then finalize."""
    s, c = ctx.settings, ctx.client
    payload = [
        {"headline": e.headline, "status": e.status.value, "summary": e.summary, "publishers": e.publishers}
        for e in events
    ]
    writers: list[tuple[str, Callable[[str | None], Awaitable[str]]]] = []
    if s.gemini_api_key:
        writers.append(("gemini", lambda fb: summarize_with_gemini(c, s, topic, payload, topic.words, fb)))
    if s.mistral_api_key:
        writers.append(("mistral", lambda fb: summarize_with_mistral(c, s, topic, payload, topic.words, fb)))
    if not writers:
        raise PipelineFailure("No AI provider is configured for summarisation.")

    for name, write in writers:
        feedback: str | None = None
        candidate: str | None = None
        try:
            for _ in range(2):
                text = await write(feedback)
                candidate = text
                feedback = body_problem(text, events, topic.words)
                if feedback is None:
                    return " ".join(text.split())
        except ProviderError as exc:
            logger.warning("summarisation via %s failed: %s", name, exc)
            if candidate is None:
                continue
        if candidate is not None:
            return finalize_body(candidate, events, topic.words)
    raise PipelineFailure("All AI providers failed during summarisation.")


# --------------------------------------------------------------------------- delivery
async def deliver(ctx: RunContext, text: str) -> None:
    if ctx.dry_run:
        print(text, flush=True)
        return
    await send_message(ctx.client, ctx.settings.telegram_token, ctx.settings.telegram_chat_id, text)


async def process_topic(ctx: RunContext, topic: TopicConfig, slot: datetime) -> str:
    """Run the pipeline for ONE topic and send ONE message. Returns sent|empty|failed."""
    counts: dict[str, int] = {}
    status = "failed"
    window = topic.window_hours or ctx.config.window_hours
    try:
        text: str | None = None
        articles = await gather_articles(ctx, topic, counts)
        if articles:
            relevant = await filter_relevance(ctx, topic, articles, counts)
            events = await verify(ctx, topic, relevant) if relevant else []
            counts["events"] = len(events)
            if events:
                body = await write_body(ctx, topic, events)
                counts["body_words"] = count_words(body)
                text = format_digest(topic, slot, window, body, events, ctx.config.tz)
                status = "sent"
        if text is None:
            text = format_empty(topic, slot, window)
            status = "empty"
        await deliver(ctx, text)
    except PipelineFailure as exc:
        status = "failed"
        await _alert(ctx, topic, str(exc))
    except TelegramError:
        status = "failed"  # cannot alert through the channel that is failing
    except Exception as exc:  # last-resort guard; log class only (messages may embed URLs)
        status = "failed"
        logger.error("unexpected %s while processing topic", type(exc).__name__)
        await _alert(ctx, topic, "An unexpected error occurred.")
    finally:
        logger.info("topic=%s status=%s counts=%s", topic.id, status, counts)
    return status


async def _alert(ctx: RunContext, topic: TopicConfig, reason: str) -> None:
    try:
        await deliver(ctx, format_failure(topic, reason))
    except TelegramError:
        logger.error("could not deliver failure alert for topic=%s", topic.id)


# --------------------------------------------------------------------------- CLI
def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m app.main", description="Stateless news digest")
    p.add_argument("--topic", action="append", default=[], help="run now, ignoring the schedule: a configured topic id/name, or any free text for a one-off topic (repeatable)")
    p.add_argument("--words", type=int, help="digest length in words for this run (30-400)")
    p.add_argument("--hours", type=float, help="look back this many hours for this run (up to 48)")
    p.add_argument("--dry-run", action="store_true", help="print messages instead of sending to Telegram")
    return p.parse_args(argv)


async def amain(argv: list[str] | None = None, now: datetime | None = None) -> int:
    args = parse_args(argv)
    load_dotenv()  # local runs only; no-op when .env is absent
    run_id = os.environ.get("GITHUB_RUN_ID") or uuid.uuid4().hex[:8]
    setup_logging(run_id)
    now = now or datetime.now(timezone.utc)

    try:
        config = load_config()
        trusted = load_trusted_domains()
    except Exception as exc:
        logger.error("invalid configuration (%s)", type(exc).__name__)
        return 2

    forced = [t.strip() for t in args.topic if t.strip()]
    if forced:
        try:
            topics = resolve_forced(config, forced, args.words, args.hours)
        except ValidationError as exc:
            logger.error("invalid topic, --words or --hours value (%s)", "; ".join(e["loc"][-1] + ": " + e["msg"] for e in exc.errors()))
            return 2
        now_local = now.astimezone(config.tz)
        due = [(t, now_local) for t in topics]
    else:
        due = due_topics(config, now)
    if not due:
        logger.info("no topic due at %s; nothing to do", now.astimezone(config.tz).strftime("%Y-%m-%d %H:%M %Z"))
        return 0

    settings = Settings.from_env()
    if not args.dry_run:
        missing = [n for n, v in (("TELEGRAM_TOKEN", settings.telegram_token), ("TELEGRAM_CHAT_ID", settings.telegram_chat_id)) if not v]
        if missing:
            logger.error("missing environment variables: %s", ", ".join(missing))
            return 2

    failed = 0
    async with make_client() as client:
        ctx = RunContext(client, settings, config, trusted, now, run_id, args.dry_run)
        for topic, slot in due:  # sequential: friendlier to free-tier rate limits
            logger.info("processing topic=%s slot=%s", topic.id, slot.strftime("%H:%M"))
            if await process_topic(ctx, topic, slot) == "failed":
                failed += 1
    return 1 if failed else 0


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
