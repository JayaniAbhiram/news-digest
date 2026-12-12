"""HTTP helper: explicit timeouts, retries with exponential backoff, 429 handling."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 20.0
MAX_RETRIES = 2  # retries after the first attempt
BACKOFF_BASE = 1.0  # seconds; delays are 1s, 2s (tests set this to 0)
MAX_RETRY_AFTER = 20.0
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class ProviderError(Exception):
    """A provider call failed after retries. Never carries secrets."""

    def __init__(self, provider: str, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.status = status
        self.body = body


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS))


def _retry_after(resp: httpx.Response) -> float | None:
    header = resp.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    if resp.status_code == 429:  # Telegram reports it in the JSON body
        try:
            value = resp.json()["parameters"]["retry_after"]
            return float(value)
        except (ValueError, KeyError, TypeError):
            return None
    return None


async def request_with_retry(
    client: httpx.AsyncClient, provider: str, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """Send a request; retry transport errors, 429 and 5xx up to MAX_RETRIES times.

    Raises ProviderError for non-retryable statuses or when retries are exhausted.
    Only exception class names are logged, since messages may embed URLs.
    """
    kwargs.setdefault("timeout", TIMEOUT_SECONDS)
    attempt = 0
    while True:
        status: int | None = None
        body = ""
        wait: float | None = None
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            reason = type(exc).__name__
        else:
            if resp.status_code < 400:
                return resp
            status, body = resp.status_code, resp.text[:1000]
            reason = f"HTTP {status}"
            if status not in RETRYABLE_STATUS:
                raise ProviderError(provider, reason, status, body)
            wait = _retry_after(resp)

        if attempt >= MAX_RETRIES:
            raise ProviderError(provider, f"{reason} after {attempt + 1} attempts", status, body)
        delay = BACKOFF_BASE * (2**attempt)
        if wait is not None:
            delay = max(delay, min(wait, MAX_RETRY_AFTER)) if BACKOFF_BASE else 0.0
        attempt += 1
        logger.warning("%s: %s, retry %d/%d in %.1fs", provider, reason, attempt, MAX_RETRIES, delay)
        await asyncio.sleep(delay)
