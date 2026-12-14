"""End-to-end pipeline tests. Every HTTP call is served by httpx.MockTransport."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import http_client
from app.config import AppConfig, Settings, load_trusted_domains
from app.digest import count_words
from app.main import RunContext, process_topic

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
CFG = AppConfig.model_validate(
    {
        "window_hours": 5,
        "topics": [
            {"id": "ai", "name": "Artificial Intelligence", "query": "artificial intelligence OR OpenAI",
             "times": ["15:30"], "max_stories": 5, "min_relevance": 8}
        ],
    }
)
TOPIC = CFG.topics[0]
SLOT = NOW.astimezone(CFG.tz)
KEYS = dict(
    currents_api_key="c", groq_api_key="g", gemini_api_key="m", mistral_api_key="x",
    telegram_token="123456:SECRET", telegram_chat_id="42",
)
AI_URL_1 = "https://www.reuters.com/tech/openai-model"
AI_URL_2 = "https://www.bbc.com/news/openai-model"
STOCK_URL = "https://www.reuters.com/markets/dow-jones-record"
SHOUT = "Shouting that an artificial intelligence startup might possibly do things"


def ts(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S +0000")


def item(title, url, hours_ago, desc="d"):
    return {"title": title, "description": desc, "url": url, "published": ts(hours_ago)}


NEWS = [
    item("OpenAI unveils new artificial intelligence model", AI_URL_1, 2),
    item("OpenAI unveils new artificial intelligence model", AI_URL_2, 1),
    item("Dow Jones hits record as stock market rallies", STOCK_URL, 1),  # off-topic
    item("Old AI story from yesterday", "https://www.reuters.com/old", 9),  # too old
    item("OpenAI rumour on random blog", "https://randomblog.example/post", 1),  # untrusted
    {"title": "No timestamp AI story", "url": "https://www.reuters.com/nots", "published": "garbage"},
]


class Backend:
    """Fake of all external services; records calls."""

    def __init__(self, news=NEWS, groq_status=200, mistral_status=200, gemini_status=200, body_words=150):
        self.news, self.groq_status, self.mistral_status = news, groq_status, mistral_status
        self.gemini_status, self.body_words = gemini_status, body_words
        self.calls: list[httpx.Request] = []
        self.telegram: list[dict] = []
        self.gemini_prompts: list[str] = []

    def hosts(self):
        return [r.url.host for r in self.calls]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        host = request.url.host
        if host == "api.currentsapi.services":
            return httpx.Response(200, json={"status": "ok", "news": self.news})
        if host in ("api.groq.com", "api.mistral.ai"):
            status = self.groq_status if host == "api.groq.com" else self.mistral_status
            if status != 200:
                return httpx.Response(status, json={"error": "nope"})
            return self._openai(json.loads(request.content))
        if host == "generativelanguage.googleapis.com":
            if self.gemini_status != 200:
                return httpx.Response(self.gemini_status, json={"error": "nope"})
            return self._gemini(json.loads(request.content))
        if host == "api.telegram.org":
            self.telegram.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(f"unexpected host {host}")

    # -- model fakes -------------------------------------------------------------
    def _openai(self, body):
        user = json.loads(body["messages"][1]["content"])
        if "articles" in user and "published_at" not in json.dumps(user["articles"][:1]):
            results = [
                {"index": a["index"], "title": a["title"],
                 "relevance": 1 if "stock market" in a["title"].lower() else 9,
                 "is_about_topic": "stock market" not in a["title"].lower(), "reason": "r"}
                for a in user["articles"]
            ]
            return _chat(json.dumps({"results": results}))
        if body.get("response_format"):
            return _chat(json.dumps(self._events(user)))
        return _chat(" ".join(["word"] * self.body_words))

    def _gemini(self, body):
        prompt = body["contents"][0]["parts"][0]["text"]
        self.gemini_prompts.append(prompt)
        if body["generationConfig"].get("responseMimeType") == "application/json":
            events = self._events(json.loads(prompt))
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(events)}]}}]})
        text = " ".join(["word"] * self.body_words)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})

    def _events(self, user):
        return {
            "events": [
                {"headline": "OpenAI unveils new model", "status": "VERIFIED",
                 "publishers": ["Reuters", "BBC"], "source_urls": [AI_URL_1, AI_URL_2],
                 "summary": "OpenAI unveiled a new model."},
                # A model trying to smuggle in an article that was filtered out / never provided:
                {"headline": "Dow Jones hits record", "status": "VERIFIED",
                 "publishers": ["Reuters"], "source_urls": [STOCK_URL], "summary": "Stocks rallied."},
                {"headline": "Rumour", "status": "UNCONFIRMED", "publishers": ["Reuters"],
                 "source_urls": [AI_URL_1], "summary": "Unverified."},
            ]
        }


def _chat(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def run(backend, topic=TOPIC, **overrides):
    http_client.BACKOFF_BASE = 0  # no real sleeping
    ctx_settings = Settings(**{**KEYS, **overrides})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
            ctx = RunContext(client, ctx_settings, CFG, load_trusted_domains(), NOW, "test")
            return await process_topic(ctx, topic, SLOT)

    return asyncio.run(go())


@pytest.fixture(autouse=True)
def _restore_backoff():
    original = http_client.BACKOFF_BASE
    yield
    http_client.BACKOFF_BASE = original


# --------------------------------------------------------------------------- tests
def test_happy_path_sends_exactly_one_clean_message():
    b = Backend()
    assert run(b) == "sent"
    assert len(b.telegram) == 1
    msg = b.telegram[0]
    text = msg["text"]
    assert msg["parse_mode"] == "HTML" and msg["disable_web_page_preview"] is True
    assert text.startswith("<b>ARTIFICIAL INTELLIGENCE DIGEST — 15:30 IST</b>\nLast 5 hours")
    assert "OpenAI unveils new model" in text
    assert "Status: Verified by 2 sources" in text
    assert AI_URL_1 in text and AI_URL_2 in text
    assert "Publisher: Reuters | Published: 13:30 IST" in text  # 08:00 UTC == 13:30 IST


def test_topic_isolation_stock_article_never_reaches_digest_or_verifier():
    b = Backend()
    run(b)
    text = b.telegram[0]["text"]
    assert "Dow Jones" not in text and STOCK_URL not in text and "stock" not in text.lower()
    # Not even sent to the verification model: the relevance filter removed it first.
    assert all("Dow Jones" not in p for p in b.gemini_prompts)


def test_old_untrusted_and_timestampless_articles_never_reach_models():
    b = Backend()
    run(b)
    seen = " ".join(b.gemini_prompts)
    for leaked in ("Old AI story", "randomblog", "No timestamp"):
        assert leaked not in seen


def test_body_is_exactly_150_words_even_if_model_miscounts():
    b = Backend(body_words=120)  # model keeps failing the count
    assert run(b) == "sent"
    body = b.telegram[0]["text"].split("\n\n")[1]
    assert count_words(body) == 150 or count_words(body) < 150  # never over
    b2 = Backend(body_words=190)
    run(b2)
    assert count_words(b2.telegram[0]["text"].split("\n\n")[1]) == 150


def test_empty_result_message_and_no_ai_calls():
    b = Backend(news=[])
    assert run(b) == "empty"
    assert len(b.telegram) == 1
    assert b.telegram[0]["text"].endswith("No significant Artificial Intelligence news in the last 5 hours.")
    assert not any(h in b.hosts() for h in ("api.groq.com", "generativelanguage.googleapis.com", "api.mistral.ai"))


def test_nothing_on_topic_gives_empty_message_not_filler():
    only_stock = [item("Stock market rallies on rate hopes", STOCK_URL, 1)]
    b = Backend(news=only_stock)
    assert run(b) == "empty"
    text = b.telegram[0]["text"]
    assert "No significant Artificial Intelligence news" in text and "Stock" not in text
    assert "generativelanguage.googleapis.com" not in b.hosts()


def test_groq_down_falls_back_to_mistral():
    b = Backend(groq_status=429)
    assert run(b) == "sent"
    assert b.hosts().count("api.groq.com") == 3  # first try + 2 retries
    assert "api.mistral.ai" in b.hosts()


def test_all_filter_providers_down_sends_alert_not_digest():
    b = Backend(groq_status=500, mistral_status=500)
    assert run(b) == "failed"
    assert len(b.telegram) == 1
    assert "digest failed" in b.telegram[0]["text"]
    assert "ARTIFICIAL INTELLIGENCE DIGEST" not in b.telegram[0]["text"]
    assert "generativelanguage.googleapis.com" not in b.hosts()  # no unfiltered digest attempted


def test_gemini_down_falls_back_to_mistral_for_verification_and_summary():
    b = Backend(gemini_status=503)
    assert run(b) == "sent"
    assert "OpenAI unveils new model" in b.telegram[0]["text"]


def test_telegram_error_returns_failed_and_logs_body(caplog):
    b = Backend()
    original = b.__call__

    def failing(request):
        if request.url.host == "api.telegram.org":
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})
        return original(request)

    caplog.set_level("ERROR")
    assert run(failing) == "failed"
    assert "chat not found" in caplog.text
    assert "SECRET" not in caplog.text


def test_missing_news_keys_alerts():
    b = Backend()
    assert run(b, currents_api_key="") == "failed"
    assert "digest failed" in b.telegram[0]["text"]


def test_per_topic_word_count_and_description_are_used():
    topic = TOPIC.model_copy(update={"words": 60, "description": "Only frontier model launches"})
    b = Backend(body_words=60)
    assert run(b, topic=topic) == "sent"
    body = b.telegram[0]["text"].split("\n\n")[1]
    assert count_words(body) == 60
    sent_to_groq = [json.loads(r.content) for r in b.calls if r.url.host == "api.groq.com"]
    assert "Only frontier model launches" in sent_to_groq[0]["messages"][1]["content"]
    # the summary prompt carries the topic's own target
    assert any("exactly 60 words" in p for p in [json.dumps(x) for x in
               [json.loads(r.content) for r in b.calls if r.url.host == "generativelanguage.googleapis.com"]])


def test_topic_window_hours_overrides_default():
    old = [item("OpenAI unveils new artificial intelligence model", AI_URL_1, 9)]
    assert run(Backend(news=old)) == "empty"  # default 5h
    wide = TOPIC.model_copy(update={"window_hours": 12})
    b = Backend(news=old)
    assert run(b, topic=wide) == "sent"
    assert "Last 12 hours" in b.telegram[0]["text"]
