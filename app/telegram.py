"""Telegram Bot API delivery."""

from __future__ import annotations

import logging

import httpx

from app.http_client import ProviderError, request_with_retry

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 4096


class TelegramError(Exception):
    """Telegram rejected or failed to deliver the message."""


async def send_message(client: httpx.AsyncClient, token: str, chat_id: str, text: str) -> None:
    """Send one HTML-formatted message with link previews disabled.

    On failure the response body is logged (it never contains the token) and
    TelegramError is raised.
    """
    if len(text) > MAX_MESSAGE_LENGTH:
        raise TelegramError(f"message too long ({len(text)} chars)")
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = await request_with_retry(
            client, "telegram", "POST", f"https://api.telegram.org/bot{token}/sendMessage", json=payload
        )
    except ProviderError as exc:
        logger.error("Telegram error (status=%s) response body: %s", exc.status, exc.body or "<none>")
        raise TelegramError(f"HTTP {exc.status}") from None
    try:
        ok = bool(resp.json().get("ok"))
    except (ValueError, AttributeError):
        ok = False
    if not ok:
        logger.error("Telegram returned ok=false, response body: %s", resp.text[:1000])
        raise TelegramError("ok=false")
