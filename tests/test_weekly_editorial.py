import pytest
import parser

POST = {"url": "https://t.me/rocknroll_82/1272", "date": "2026-12-08T19:22:10+00:00",
        "text": """10 декабря, четверг,  20:00
Стендап-вечер. Ведущий — учредитель бара «Рок-н-рольщики».
11 декабря, пятница, 21:00
Большой акустический трибьют «Зверей» в исполнении Игоря Симдянкина
12 декабря, суббота, 21:00
Рок-поп хиты в полном живом звучании группы «САБ».
13 декабря, воскресенье, 21:00
Русский рок в акустике в исполнении Евгения Громова
Работаем с 18:00"""}
CHANNEL = {"type": "venue", "username": "rocknroll_82", "title": "Рок-н-рольщики", "city": "Симферополь"}


def test_weekly_headings_keep_music_in_its_own_day():
    sections = parser._schedule_music_sections(POST, "2026-12-08")
    assert [s["date"] for s in sections] == ["2026-12-11", "2026-12-12", "2026-12-13"]
    assert "САБ" in sections[1]["text"] and "Громова" not in sections[1]["text"]


@pytest.mark.parametrize("album", [False, True])
def test_last_weekly_concert_still_uses_only_its_own_text_and_poster(monkeypatch, album):
    monkeypatch.setattr(parser, "moscow_today", lambda: "2026-12-13")
    monkeypatch.setattr(parser, "download_image", lambda url: url)
    monkeypatch.setattr(parser, "_ocr_image_text", lambda url: {
        "sab": "12 декабря САБ 21:00", "gromov": "13 декабря 21:00 Евгений Громов"}[url])
    monkeypatch.setattr(parser, "_call_llm", lambda *a: pytest.fail("whole schedule sent to model"))

    def extract(post, *args):
        assert "Громова" in post["text"] and "САБ" not in post["text"]
        return [{"date": "2026-12-13", "artist": "Евгений Громов", "time": "18:00"}]

    monkeypatch.setattr(parser, "extract_events_single", extract)
    events, updates = [], {}
    post = dict(POST, images=["sab", "gromov"] if album else None)
    parser.process_channels([CHANNEL], events, lambda _: [post], source_updates=updates)
    assert [(e["artist"], e["date"], e["time"]) for e in events] == [
        ("Евгений Громов", "2026-12-13", "21:00")]
    if album:
        assert events[0]["image"] == "gromov"
    before = [dict(events[0], id="a", artist="Иное выступление", date="2026-12-14")]
    assert parser.reconcile_source_updates(before, events, updates, today="2026-12-13") == (before, events)


def test_past_music_is_not_assigned_to_standup(monkeypatch):
    monkeypatch.setattr(parser, "moscow_today", lambda: "2026-12-13")
    monkeypatch.setattr(parser, "_call_llm", lambda *a: pytest.fail("no future concerts"))
    post = dict(POST, text="""12 декабря, суббота, 21:00
Русскоязычные рок-поп хиты в исполнении группы «Домино».
13 декабря, воскресенье, 19:00
Открытый микрофон! Вечер стендапа.""")
    events = []
    parser.process_channels([CHANNEL], events, lambda _: [post])
    assert not events


def test_editorial_metadata_survives_merge_and_source_update():
    source = "https://example.test/a"
    old = dict(id="id", artist="Трио", venue="Клуб", date="2026-12-27", time="18:00", source_url=source,
               source_city="Научный", ticket_url="https://example.test/tickets",
               additional_sources=["https://example.test/b"], merged_ids=["a"],
               description="Проверено", editorial_fields=["description"])
    fresh = dict(artist="Трио", venue="Клуб", date="2026-12-27", time="18:00", source_url=source,
                 source_city="Научный", description="Заново", post_date="2026-12-12")
    merged, = parser.deduplicate_events([old, fresh])
    updated, new = parser.reconcile_source_updates([old], [dict(fresh, time="20:00")],
                                                   {source: {}}, today="2026-12-13")
    assert not new and updated[0]["time"] == "20:00"
    assert updated[0]["auto_updated_fields"] == ["time"]
    for row in (merged, updated[0]):
        for key in ("additional_sources", "merged_ids", "ticket_url", "editorial_fields", "description"):
            assert row[key] == old[key]
