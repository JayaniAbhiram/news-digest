from datetime import datetime, timedelta, timezone

import pytest

from app.config import AppConfig
from app.main import due_topics
from app.models import Article, parse_timestamp
from app.relevance import filter_by_window

NOW = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)


def art(ts, title="t"):
    return Article(title=title, url=f"https://reuters.com/{title}", publisher="Reuters", domain="reuters.com", published_at=ts)


def kept(ts):
    return len(filter_by_window([art(ts)], NOW, 5)[0]) == 1


def test_inside_window_kept():
    assert kept(NOW - timedelta(hours=1))


def test_exactly_five_hours_is_kept():
    assert kept(NOW - timedelta(hours=5))


def test_one_second_past_five_hours_rejected():
    assert not kept(NOW - timedelta(hours=5, seconds=1))


def test_just_inside_boundary_kept():
    assert kept(NOW - timedelta(hours=4, minutes=59, seconds=59))


def test_far_future_rejected_small_skew_tolerated():
    assert not kept(NOW + timedelta(hours=2))
    assert kept(NOW + timedelta(minutes=2))


def test_missing_timestamp_rejected_and_counted():
    result, rejected = filter_by_window([art(None, "a"), art(NOW, "b")], NOW, 5)
    assert [a.title for a in result] == ["b"]
    assert rejected == 1


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", "not a date", "2026-13-45 99:99:99 +0000", True, [], {}, float("inf"), "0000-00-00"],
)
def test_malformed_timestamps_return_none(value):
    assert parse_timestamp(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-12 09:00:00 +0000",  # Currents format
        "2026-12-12T09:00:00Z",
        "2026-12-12T14:30:00+05:30",
        "2026-12-12T09:00:00",  # naive -> UTC
        "Sat, 12 Dec 2026 09:00:00 GMT",
    ],
)
def test_timestamp_formats_normalise_to_utc(value):
    assert parse_timestamp(value) == datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ IST slot matching
CFG = AppConfig.model_validate(
    {
        "timezone": "Asia/Kolkata",
        "window_hours": 5,
        "topics": [
            {"id": "ai", "name": "AI", "query": "ai", "times": ["00:00", "05:00"]},
            {"id": "mkt", "name": "Markets", "query": "m", "times": ["05:00", "23:30"]},
            {"id": "other", "name": "Other", "query": "o", "times": ["12:00"]},
        ],
    }
)


def ids(now_utc):
    return sorted(t.id for t, _ in due_topics(CFG, now_utc))


def test_due_exactly_on_time_in_ist():
    # 23:30 UTC == 05:00 IST -> both topics scheduled at 05:00 are due, separately
    assert ids(datetime(2026, 12, 11, 23, 30, tzinfo=timezone.utc)) == ["ai", "mkt"]
    assert ids(datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)) == []  # 05:30 IST: next slot


def test_time_between_runs_is_sent_by_the_next_run():
    cfg = AppConfig.model_validate({"topics": [{"id": "a", "name": "A", "query": "q", "times": ["07:16"]}]})
    at = lambda h, m: [t.id for t, _ in due_topics(cfg, datetime(2026, 12, 12, h, m, tzinfo=timezone.utc))]
    assert at(1, 30) == []      # 07:00 IST
    assert at(2, 0) == ["a"]    # 07:30 IST
    assert at(2, 30) == []      # 08:00 IST


def test_slot_across_midnight():
    cfg = AppConfig.model_validate({"topics": [{"id": "a", "name": "A", "query": "q", "times": ["23:45"]}]})
    due = due_topics(cfg, datetime(2026, 12, 12, 18, 30, 20, tzinfo=timezone.utc))  # 00:00:20 IST
    assert [(t.id, slot.day) for t, slot in due] == [("a", 12)]


def test_nothing_due_returns_empty():
    assert ids(datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)) == []  # 08:30 IST


def test_each_time_matches_exactly_one_half_hourly_run():
    runs = [datetime(2026, 12, 12, h, m, 40, tzinfo=timezone.utc) for h in range(24) for m in (0, 30)]
    assert sum("other" in ids(r) for r in runs) == 1


def test_forced_topic_ignores_schedule():
    due = due_topics(CFG, datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc), {"other"})
    assert [t.id for t, _ in due] == ["other"]


def test_config_rejects_duplicate_ids_and_bad_times():
    base = {"id": "a", "name": "A", "query": "q", "times": ["10:00"]}
    with pytest.raises(ValueError):
        AppConfig.model_validate({"topics": [base, base]})
    with pytest.raises(ValueError):
        AppConfig.model_validate({"topics": [{**base, "times": ["25:00"]}]})


def test_forced_free_text_topic_becomes_one_off_topic():
    from app.main import resolve_forced

    [t] = resolve_forced(CFG, ["Ai Tech"], words=80)
    assert (t.name, t.query, t.words) == ("Ai Tech", "Ai Tech", 80)
    assert CFG.topics[0].words == 150  # config untouched


def test_forced_matches_saved_topic_by_id_or_name():
    from app.main import resolve_forced

    assert resolve_forced(CFG, ["AI"])[0].query == "ai"
    assert resolve_forced(CFG, ["markets"])[0].id == "mkt"
