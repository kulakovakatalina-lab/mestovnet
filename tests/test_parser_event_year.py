"""Тесты страховки от неверно угаданного года события."""

from parser import fix_event_year, _post_date_str


class TestFixEventYear:
    def test_wrong_year_two_back(self):
        # Реальный кейс из базы: пост от 2026-05-25, модель поставила 2024
        event = {"date": "2024-06-07"}
        fix_event_year(event, "2026-05-25T10:00:00+00:00")
        assert event["date"] == "2026-06-07"

    def test_wrong_year_same_day(self):
        event = {"date": "2024-05-20"}
        fix_event_year(event, "2026-05-20T10:00:00+00:00")
        assert event["date"] == "2026-05-20"

    def test_december_post_january_event(self):
        # Анонс январского концерта в декабре: год публикации не подходит — берём следующий
        event = {"date": "2026-01-15"}
        fix_event_year(event, "2026-12-20T10:00:00+00:00")
        assert event["date"] == "2027-01-15"

    def test_future_date_untouched(self):
        event = {"date": "2026-08-01"}
        fix_event_year(event, "2026-05-25T10:00:00+00:00")
        assert event["date"] == "2026-08-01"

    def test_recently_past_untouched(self):
        # Пост о только что прошедшем событии — не переносим на год вперёд
        event = {"date": "2026-05-20"}
        fix_event_year(event, "2026-05-25T10:00:00+00:00")
        assert event["date"] == "2026-05-20"

    def test_null_date(self):
        event = {"date": None}
        fix_event_year(event, "2026-05-25T10:00:00+00:00")
        assert event["date"] is None

    def test_garbage_date(self):
        event = {"date": "скоро"}
        fix_event_year(event, "2026-05-25T10:00:00+00:00")
        assert event["date"] == "скоро"

    def test_empty_post_date(self):
        event = {"date": "2024-06-07"}
        fix_event_year(event, "")
        assert event["date"] == "2024-06-07"

    def test_feb_29_to_non_leap_year(self):
        event = {"date": "2024-02-29"}
        fix_event_year(event, "2026-02-01T10:00:00+00:00")
        assert event["date"] == "2026-02-28"


class TestPostDateStr:
    def test_iso_datetime(self):
        assert _post_date_str({"date": "2026-05-25T10:00:00+00:00"}) == "2026-05-25"

    def test_missing_date(self):
        assert _post_date_str({}) == ""


def test_new_year_announcement_keeps_confirmed_date_and_restaurant():
    from parser import apply_source_corrections

    raw = {"source_url": "https://vk.com/wall-233167471_1150",
           "date": "2027-12-31", "venue": "г. Севастополь, ул. Ленина, 8"}
    event = raw.copy()
    apply_source_corrections(event)
    assert event["date"] == "2026-12-31"
    assert event["time"] == "22:00"
    assert event["venue"] == "Ресторан «У Чёрного моря»"
    for change in ({"source_url": "https://example.org/other"},
                   {"date": "2026-12-30", "venue": "Другой зал"}):
        other = {**raw, **change}
        apply_source_corrections(other)
        assert other == {**raw, **change}


def test_irey_monthly_announcement_keeps_city_and_fills_missing_ticket_facts():
    from parser import apply_source_corrections

    event = {"source_url": "https://t.me/sevastopol_jazz/1346", "date": "2026-12-25",
             "venue": "джаз-клуб «Ирей»", "artist": "Анна Шакель, трио «А3»",
             "source_city": "Севастополь"}
    apply_source_corrections(event)
    assert (event["source_city"], event["time"], event["price"]) == ("Симферополь", "19:30", "от 1 000 ₽")
