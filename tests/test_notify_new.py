import json

import pytest

from notify_new import build_message


def snapshot(path, events, pages=()):
    path.mkdir()
    (path / "events.json").write_text(json.dumps(events), encoding="utf-8")
    (path / "event").mkdir()
    for event_id in pages:
        (path / "event" / event_id).write_text("event page", encoding="utf-8")
    return path


@pytest.mark.parametrize("fields", [
    {"needs_review": True}, {"moderation_status": "rejected"},
])
def test_unpublished_event_is_not_announced_even_with_old_page(tmp_path, fields):
    before = snapshot(tmp_path / "before", [])
    event = {"id": "957d09e0", "date": "2099-12-31", **fields}
    after = snapshot(tmp_path / "after", [event], pages=[event["id"]])
    assert build_message(before, after) is None


def test_missing_page_is_not_linked(tmp_path):
    before = snapshot(tmp_path / "before", [])
    after = snapshot(tmp_path / "after", [{"id": "missing"}])
    assert build_message(before, after) is None


def test_approved_event_is_announced_with_corrected_title(tmp_path):
    event = {"id": "957d09e0", "date": "2099-12-31", "artist": "СПЛИН", "source_url": "https://t.me/clubjam/1146"}
    before = snapshot(tmp_path / "before", [{**event, "needs_review": True}])
    after = snapshot(tmp_path / "after", [{**event, "artist": "Трибьют Сплина"}], pages=[event["id"]])
    message = build_message(before, after)
    assert "https://mestov.net/event/957d09e0" in message
    assert "Трибьют Сплина" in message
    assert "Новое на Местов.Нет (1)" in message


def test_previously_published_event_is_not_announced_again(tmp_path):
    event = {"id": "957d09e0", "date": "2099-12-31", "moderation_status": "archived"}
    before = snapshot(tmp_path / "before", [event])
    after = snapshot(tmp_path / "after", [event], pages=[event["id"]])
    assert build_message(before, after) is None


def test_newly_approved_event_is_announced(tmp_path):
    event = {"id": "957d09e0", "date": "2099-12-31", "source_url": "https://t.me/clubjam/1146"}
    before = snapshot(tmp_path / "before", [{**event, "needs_review": True}])
    after = snapshot(tmp_path / "after", [event], pages=[event["id"]])
    assert "https://mestov.net/event/957d09e0" in build_message(before, after)


@pytest.mark.parametrize("fields", [
    {"date": "2020-01-01"}, {"date": None}, {"date": "not-a-date"},
    {"date": "2099-12-31", "moderation_status": "archived"},
    {"date": "2099-12-31", "source_status": "cancelled"},
])
def test_old_or_unconfirmed_dates_are_not_announced_after_approval(tmp_path, fields):
    event = {"id": "old", **fields}
    before = snapshot(tmp_path / "before", [{**event, "needs_review": True}])
    after = snapshot(tmp_path / "after", [event], pages=["old"])
    assert build_message(before, after) is None


def test_moscow_calendar_day_is_used_for_notifications(tmp_path, monkeypatch):
    import notify_new
    monkeypatch.setattr(notify_new.parser_mod, "moscow_today", lambda: "2027-01-01")
    before = snapshot(tmp_path / "before", [])
    events = [{"id": "yesterday", "date": "2026-12-31"},
              {"id": "today", "date": "2027-01-01"}]
    after = snapshot(tmp_path / "after", events, pages=["yesterday", "today"])
    message = build_message(before, after)
    assert "/event/today" in message
    assert "/event/yesterday" not in message
