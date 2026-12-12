"""Logging setup: stdout only, run-id tagged, with secret redaction."""

from __future__ import annotations

import logging
import os
import re
import sys

_SECRET_ENV_NAMES = (
    "CURRENTS_API_KEY",
    "GNEWS_API_KEY",
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "TELEGRAM_TOKEN",
)
_BOT_URL = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
_QUERY_KEY = re.compile(r"(apikey|api_key|key)=[^&\s]+", re.IGNORECASE)


class _RunIdFilter(logging.Filter):
    def __init__(self, run_id: str) -> None:
        super().__init__()
        self.run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = self.run_id
        return True


class _RedactingFormatter(logging.Formatter):
    """Scrub known secret values (and token-looking URLs) from every line."""

    def __init__(self, fmt: str, secrets: list[str]) -> None:
        super().__init__(fmt)
        self._secrets = [s for s in secrets if len(s) >= 6]

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self._secrets:
            text = text.replace(secret, "***")
        text = _BOT_URL.sub("/bot***", text)
        return _QUERY_KEY.sub(r"\1=***", text)


def setup_logging(run_id: str) -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    secrets = [os.environ.get(n, "") for n in _SECRET_ENV_NAMES]
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RunIdFilter(run_id))
    handler.setFormatter(
        _RedactingFormatter("%(asctime)s %(levelname)s [run=%(run_id)s] %(name)s: %(message)s", secrets)
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level if level in logging.getLevelNamesMapping() else "INFO")
    # httpx logs full request URLs at INFO, which would include tokens/keys.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
