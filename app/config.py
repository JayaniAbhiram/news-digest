"""Configuration loading: topics.json, trusted_domains.json and environment secrets."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models import normalize_domain

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = ROOT / "config"
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class TopicConfig(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1)
    query: str = Field(min_length=1)
    description: str = Field(default="", max_length=500)
    words: int = Field(default=150, ge=30, le=400)
    window_hours: float | None = Field(default=None, gt=0, le=48)  # None = global setting
    times: list[str] = Field(min_length=1)
    max_stories: int = Field(default=5, ge=1, le=10)
    min_relevance: int = Field(default=8, ge=0, le=10)

    @field_validator("times")
    @classmethod
    def _times(cls, v: list[str]) -> list[str]:
        for t in v:
            if not _TIME_RE.match(t):
                raise ValueError(f"invalid time {t!r}; expected HH:MM (24h)")
        if len(set(v)) != len(v):
            raise ValueError("duplicate times")
        return v


class AppConfig(BaseModel):
    timezone: str = "Asia/Kolkata"
    window_hours: float = Field(default=5, gt=0, le=48)
    topics: list[TopicConfig] = Field(min_length=1)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)  # raises if unknown
        return v

    @model_validator(mode="after")
    def _unique_ids(self) -> "AppConfig":
        ids = [t.id for t in self.topics]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate topic ids: {sorted(dupes)}")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_config(config_dir: Path = DEFAULT_CONFIG_DIR) -> AppConfig:
    data = json.loads((config_dir / "topics.json").read_text(encoding="utf-8"))
    return AppConfig.model_validate(data)


def load_trusted_domains(config_dir: Path = DEFAULT_CONFIG_DIR) -> dict[str, str]:
    """Return ``{normalized_domain: publisher display name}``."""
    data = json.loads((config_dir / "trusted_domains.json").read_text(encoding="utf-8"))
    raw = data["domains"]
    if isinstance(raw, list):  # tolerate a plain list of domains
        raw = {d: d for d in raw}
    return {normalize_domain(d): name for d, name in raw.items() if normalize_domain(d)}


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Load KEY=VALUE lines from a local .env into os.environ (never overrides non-empty env vars).

    Read-only and optional: in GitHub Actions there is no .env and secrets come from the environment.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip().strip("\"'")
        if key and value and not os.environ.get(key):
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    currents_api_key: str = ""
    gnews_api_key: str = ""
    groq_api_key: str = ""
    gemini_api_key: str = ""
    mistral_api_key: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    gemini_model: str = "gemini-2.5-flash"
    mistral_model: str = "mistral-small-latest"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return (e.get(name) or default).strip()

        d = cls()
        return cls(
            currents_api_key=get("CURRENTS_API_KEY"),
            gnews_api_key=get("GNEWS_API_KEY"),
            groq_api_key=get("GROQ_API_KEY"),
            gemini_api_key=get("GEMINI_API_KEY"),
            mistral_api_key=get("MISTRAL_API_KEY"),
            telegram_token=get("TELEGRAM_TOKEN"),
            telegram_chat_id=get("TELEGRAM_CHAT_ID"),
            groq_model=get("GROQ_MODEL", d.groq_model),
            gemini_model=get("GEMINI_MODEL", d.gemini_model),
            mistral_model=get("MISTRAL_MODEL", d.mistral_model),
        )
