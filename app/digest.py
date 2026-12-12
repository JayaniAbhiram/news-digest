"""Server-side validation of model output and Telegram message formatting."""

from __future__ import annotations

import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import TopicConfig
from app.dedupe import normalize_url
from app.models import Article, Event, RawEvent, SourceRef, Status

logger = logging.getLogger(__name__)

TARGET_WORDS = 150
TELEGRAM_LIMIT = 4096


# --------------------------------------------------------------------------- events
def resolve_events(raw_events: list[RawEvent], articles: list[Article], max_stories: int) -> list[Event]:
    """Turn untrusted model events into validated ones.

    * Sources must be URLs that were actually in the filtered batch (so nothing
      off-topic or invented can enter the digest).
    * Publishers/times come from our own article data, not the model.
    * VERIFIED needs >= 2 distinct publishers, otherwise it is downgraded.
    * UNCONFIRMED events are dropped.
    """
    lookup: dict[str, SourceRef] = {}
    for a in articles:
        lookup.setdefault(
            normalize_url(a.url),
            SourceRef(publisher=a.publisher, domain=a.domain, url=a.url, published_at=a.published_at),
        )
        for c in a.also_covered_by:
            lookup.setdefault(
                normalize_url(c.url),
                SourceRef(publisher=c.publisher, domain=c.domain, url=c.url, published_at=c.published_at),
            )

    events: list[Event] = []
    for raw in raw_events:
        if raw.status is Status.UNCONFIRMED:
            continue
        sources: list[SourceRef] = []
        seen: set[str] = set()
        for url in raw.source_urls:
            key = normalize_url(url)
            if key in lookup and key not in seen:
                seen.add(key)
                sources.append(lookup[key])
        if not sources or not raw.headline.strip():
            logger.debug("dropped event without valid sources: %r", raw.headline[:60])
            continue
        sources.sort(key=lambda s: (s.published_at is None, s.published_at.timestamp() if s.published_at else 0.0))
        status = raw.status
        event = Event(headline=raw.headline.strip(), status=status, summary=raw.summary.strip(), sources=sources)
        if status is Status.VERIFIED and len(event.publishers) < 2:
            logger.info("downgraded VERIFIED to DEVELOPING (single publisher): %r", raw.headline[:60])
            event.status = Status.DEVELOPING
        events.append(event)

    def rank(e: Event) -> tuple:
        newest = max((s.published_at.timestamp() for s in e.sources if s.published_at), default=0.0)
        return (e.status is not Status.VERIFIED, -len(e.publishers), -newest)

    events.sort(key=rank)
    return events[:max_stories]


# --------------------------------------------------------------------------- words
def count_words(text: str) -> int:
    return len(text.split())


def fit_words(text: str, words: int = TARGET_WORDS) -> str:
    """Truncate to at most ``words`` words, ending on a full stop."""
    tokens = text.split()
    if len(tokens) > words:
        tokens = tokens[:words]
    if not tokens:
        return ""
    tokens[-1] = tokens[-1].rstrip(",;:-–—")
    if not tokens[-1].endswith((".", "!", "?")):
        tokens[-1] += "."
    return " ".join(tokens)


def fallback_body(events: list[Event]) -> str:
    """Deterministic body built only from the verified one-sentence summaries."""
    parts = []
    for e in events:
        sentence = e.summary or e.headline
        parts.append(f"Developing: {sentence}" if e.status is Status.DEVELOPING else sentence)
    return " ".join(parts)


def body_problem(text: str, events: list[Event], words: int = TARGET_WORDS) -> str | None:
    """Return a correction message for the model, or None if the body is acceptable."""
    n = count_words(text)
    if n != words:
        return f"Your text had {n} words but it must be exactly {words} words. Rewrite it with exactly {words} words."
    if any(e.status is Status.DEVELOPING for e in events) and "developing" not in text.lower():
        return 'Developing events must be introduced with the word "Developing". Rewrite the text.'
    return None


def finalize_body(text: str, events: list[Event], words: int = TARGET_WORDS) -> str:
    """Best-effort exact-length body when the model could not hit the count itself."""
    candidate = " ".join(text.split())
    needs_label = any(e.status is Status.DEVELOPING for e in events) and "developing" not in candidate.lower()
    if needs_label or count_words(candidate) < words:
        fb = " ".join(fallback_body(events).split())
        if count_words(fb) >= words or needs_label:
            candidate = fb
    if count_words(candidate) > words:
        candidate = fit_words(candidate, words)
    if count_words(candidate) != words:
        logger.warning("could not reach exactly %d words from verified content (got %d)", words, count_words(candidate))
    return candidate


# --------------------------------------------------------------------------- formatting
def _hours(window_hours: float) -> str:
    return f"{window_hours:g}"


def _header(topic: TopicConfig, slot: datetime, window_hours: float) -> str:
    return f"<b>{html.escape(topic.name.upper())} DIGEST — {slot:%H:%M} IST</b>\nLast {_hours(window_hours)} hours"


def format_empty(topic: TopicConfig, slot: datetime, window_hours: float) -> str:
    msg = f"No significant {topic.name} news in the last {_hours(window_hours)} hours."
    return f"{_header(topic, slot, window_hours)}\n\n{html.escape(msg)}"


def format_failure(topic: TopicConfig, reason: str) -> str:
    return (
        f"⚠️ <b>{html.escape(topic.name)} digest failed</b>\n"
        f"{html.escape(reason)}\nNo digest was sent for this slot."
    )


def _status_text(e: Event) -> str:
    if e.status is Status.VERIFIED:
        return f"Verified by {len(e.publishers)} sources"
    return "Developing"


def _item(i: int, e: Event, tz: ZoneInfo, with_extras: bool) -> str:
    p = e.primary
    when = p.published_at.astimezone(tz).strftime("%H:%M IST") if p.published_at else "time unknown"
    lines = [
        f"{i}. <b>{html.escape(e.headline)}</b>",
        f"Publisher: {html.escape(p.publisher)} | Published: {when}",
        f"Status: {_status_text(e)}",
        html.escape(p.url),
    ]
    if with_extras:
        lines += [f"Also: {html.escape(s.publisher)} — {html.escape(s.url)}" for s in e.sources[1:]]
    return "\n".join(lines)


def format_digest(
    topic: TopicConfig, slot: datetime, window_hours: float, body: str, events: list[Event], tz: ZoneInfo
) -> str:
    """Header, 150-word body, then the numbered source list. Always <= Telegram's limit."""
    head = f"{_header(topic, slot, window_hours)}\n\n{html.escape(body)}\n\n<b>Sources</b>\n"
    for extras in (True, False):
        shown = list(events)
        while shown:
            text = head + "\n\n".join(_item(i, e, tz, extras) for i, e in enumerate(shown, 1))
            if len(text) <= TELEGRAM_LIMIT:
                return text
            if not extras or len(shown) == 1:
                shown.pop()
            else:
                break  # retry without the extra source lines first
    return head.rstrip()
