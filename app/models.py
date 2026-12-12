"""Shared data models and small parsing helpers."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

_OFFSET_AFTER_SPACE = re.compile(r"\s+([+-]\d{2}:?\d{2})$")
_STRIPPABLE_PREFIXES = ("www.", "m.", "amp.")


def normalize_domain(value: str) -> str:
    """Return a bare lowercase host: no scheme, port, path, ``www.``/``m.``/``amp.``."""
    raw = (value or "").strip().lower()
    if not raw:
        return ""
    if "//" not in raw:
        raw = "//" + raw
    try:
        host = urlsplit(raw).hostname or ""
    except ValueError:
        return ""
    host = host.rstrip(".")
    changed = True
    while changed:
        changed = False
        for prefix in _STRIPPABLE_PREFIXES:
            rest = host[len(prefix):]
            if host.startswith(prefix) and "." in rest:
                host = rest
                changed = True
    return host


def parse_timestamp(value: Any) -> datetime | None:
    """Parse a timestamp into an aware UTC datetime; return None if unusable.

    Accepts ISO-8601 (``Z`` or offsets), Currents' ``2024-01-01 10:00:00 +0000``,
    RFC-2822, datetimes and epoch seconds/milliseconds. Naive values are taken as UTC.
    """
    if value is None or isinstance(value, bool):
        return None
    dt: datetime
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)):
            seconds = value / 1000 if value > 1e11 else value
            dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            text = _OFFSET_AFTER_SPACE.sub(r"\1", text)
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                dt = parsedate_to_datetime(text)
        else:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError, OverflowError, OSError):
        return None


class CoverageRef(BaseModel):
    """A near-duplicate article removed by dedupe, kept as possible corroboration."""

    publisher: str
    domain: str
    url: str
    published_at: datetime | None = None


class Article(BaseModel):
    title: str
    description: str = ""
    url: str
    publisher: str
    domain: str
    published_at: datetime | None = None
    source_api: str = ""
    relevance: int | None = None
    also_covered_by: list[CoverageRef] = Field(default_factory=list)


class RelevanceResult(BaseModel):
    index: int
    title: str = ""
    relevance: int
    is_about_topic: bool
    reason: str = ""

    @field_validator("relevance", mode="before")
    @classmethod
    def _clamp(cls, v: Any) -> int:
        return max(0, min(10, int(round(float(v)))))


class Status(str, Enum):
    VERIFIED = "VERIFIED"
    DEVELOPING = "DEVELOPING"
    UNCONFIRMED = "UNCONFIRMED"


class RawEvent(BaseModel):
    """An event exactly as returned by the verification model (untrusted)."""

    headline: str
    status: Status
    publishers: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    summary: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, v: Any) -> str:
        text = str(v).strip().upper()
        # Anything unrecognised is treated conservatively.
        return text if text in Status.__members__ else Status.UNCONFIRMED.value


class SourceRef(BaseModel):
    publisher: str
    domain: str
    url: str
    published_at: datetime | None = None


class Event(BaseModel):
    """A verified/developing event after server-side validation."""

    headline: str
    status: Status
    summary: str
    sources: list[SourceRef]

    @property
    def publishers(self) -> list[str]:
        seen: list[str] = []
        for s in self.sources:
            if s.publisher not in seen:
                seen.append(s.publisher)
        return seen

    @property
    def primary(self) -> SourceRef:
        return self.sources[0]
