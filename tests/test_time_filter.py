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


def test_hourly_utc_cron_hits_half_hour_ist_slot():
    # 23:30 UTC == 05:00 IST -> both topics scheduled at 05:00 are due, separately
    assert ids(datetime(2026, 12, 11, 23, 30, tzinfo=timezone.utc)) == ["ai", "mkt"]


def test_run_at_0000_utc_is_0530_ist_matches_0500_slot_once():
    assert ids(datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)) == ["ai", "mkt"]
    assert ids(datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)) == []  # 06:30 IST


def test_slot_across_midnight():
    # 18:00 UTC == 23:30 IST: only the 23:30 slot is due
    assert ids(datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)) == ["mkt"]
    # 18:30 UTC == 00:00 IST: 00:00 slot due now, yesterday's 23:30 slot is 30 min old -> also due
    assert ids(datetime(2026, 12, 12, 18, 30, tzinfo=timezone.utc)) == ["ai", "mkt"]
    # 19:00 UTC == 00:30 IST: 23:30 slot is exactly 60 min old -> not due; 00:00 slot 30 min old -> due
    assert ids(datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)) == ["ai"]


def test_nothing_due_returns_empty():
    assert ids(datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)) == []  # 08:30 IST


def test_each_time_matches_exactly_one_hourly_run():
    runs = [datetime(2026, 12, 12, h, 0, tzinfo=timezone.utc) for h in range(24)]
    hits = sum("other" in ids(r) for r in runs)
    assert hits == 1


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
