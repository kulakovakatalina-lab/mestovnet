import json
from fetch_yandex_afisha import parse_apollo_listing


def test_only_single_session_in_requested_city_with_explicit_year():
    event = {"title": "Оркестр", "url": "/sevastopol/concert/orchestra",
             "type": {"code": "concert"}}
    schedule = {"onlyPlace": {"__ref": "p"}, "dates": ["2027-01-04"],
                "regularity": {"singleShowtime": "2027-01-04T17:00:00"},
                "prices": [{"currency": "rub", "value": 50000}]}
    state = {"ROOT_QUERY": {"actualEventsById:1": [
        {"event": {"__ref": "e"}, "scheduleInfo": schedule},
        {"event": {"__ref": "e"}, "scheduleInfo": {**schedule, "onlyPlace": None}},
    ]}, "e": event, "p": {"title": "Зал"}}
    html = "<script>window['__APOLLO_STATE__'] = " + json.dumps(state) + ";</script>"
    posts = parse_apollo_listing(html, "sevastopol", "Севастополь")
    assert len(posts) == 1
    assert posts[0]["_prefilled"]["date"] == "2027-01-04"
    assert posts[0]["_prefilled"]["time"] == "17:00"
    assert posts[0]["_prefilled"]["price"] == "от 500 ₽"
    assert parse_apollo_listing(html, "yalta", "Ялта") == []
    assert parse_apollo_listing("<p>legacy</p>", "yalta", "Ялта") is None


def test_event_day_is_not_used_as_yandex_publication_time(monkeypatch):
    from datetime import datetime, timezone
    import parser
    import fetch_yandex_afisha
    post = {"date": "2099-01-05", "_city": "Симферополь", "text": "Концерт",
            "image": None, "_prefilled": {"date": "2099-01-05", "time": "18:00",
            "artist": "Оркестр", "venue": "Зал", "event_type": "концерт", "price": "900 ₽",
            "description": "Программа", "source_url": "https://afisha.yandex.ru/simferopol/concert/test"}}
    monkeypatch.setattr(fetch_yandex_afisha, 'fetch_all_crimea', lambda: [post])
    monkeypatch.setattr(parser, 'download_image', lambda _: None)
    before = datetime.now(timezone.utc)
    events = []
    parser.process_yandex_afisha(events)
    after = datetime.now(timezone.utc)
    assert events[0]['date'] == '2099-01-05'
    assert events[0]['post_date'] is None
    assert before <= datetime.fromisoformat(events[0]['source_fetched_at']) <= after


def test_future_event_day_cannot_outrank_fresher_source():
    from parser import _merge_events
    legacy = dict(date='2099-01-05', post_date='2099-01-05', time='18:00', price='2000 ₽',
                  source_channel='yandex_afisha', source_url='https://afisha.yandex.ru/test',
                  source_last_checked_at='2026-12-12T10:00:00+00:00')
    fresh = dict(date=legacy['date'], post_date='2026-12-14T10:00:00+00:00', time='19:00',
                 price='1000 ₽', source_channel='afisha_goroda', source_url='https://sim.afishagoroda.ru/test')
    row = _merge_events([legacy, fresh])
    assert row['time'] == '19:00'
    assert row['price'] == '1000 ₽'
    assert row['date'] == '2099-01-05'
    assert row['post_date'] == fresh['post_date']
    without_check = {k:v for k,v in legacy.items() if k != 'source_last_checked_at'}
    assert _merge_events([without_check, fresh])['time'] == '19:00'


def test_fetched_at_survives_merge_without_inventing_publication_date():
    from parser import _merge_events
    current = dict(date='2099-01-05', post_date=None, source_fetched_at='2026-12-14T10:00:00+00:00',
                   source_channel='yandex_afisha', source_url='https://afisha.yandex.ru/test', time='19:00')
    old = dict(current, post_date='2099-01-05', source_fetched_at=None,
               source_last_checked_at='2026-12-12T10:00:00+00:00', time='18:00')
    merged = _merge_events([old, current])
    assert merged['time'] == '19:00'
    assert merged['post_date'] is None
    assert merged['source_fetched_at'] == current['source_fetched_at']
    assert _merge_events([merged, old])['time'] == '19:00'


def test_venue_locality_overrides_yandex_catalog_city(monkeypatch):
    import parser
    import fetch_yandex_afisha
    post = {"_city": "Симферополь", "text": "Концерт", "image": None,
            "_prefilled": {"date": "2026-12-25", "time": "19:00", "artist": "Two Violins",
            "venue": "Концертный зал КРаО (Научный)", "event_type": "концерт", "price": None,
            "description": "Программа", "source_url": "https://afisha.yandex.ru/simferopol/concert/test"}}
    monkeypatch.setattr(fetch_yandex_afisha, 'fetch_all_crimea', lambda: [post])
    monkeypatch.setattr(parser, 'download_image', lambda _: None)
    events = []
    parser.process_yandex_afisha(events)
    assert events[0]['source_city'] == 'Научный'
    assert events[0]['source_url'] == post['_prefilled']['source_url']


def test_verified_yandex_city_survives_reparse():
    from parser import _preserve_editorial_fields
    old = dict(id='2fa200ef', source_city='Научный', description='Проверенная программа',
               editorial_fields=['source_city', 'description'])
    incoming = dict(source_city='Симферополь', description='Старая сводка каталога')
    result = dict(incoming)
    _preserve_editorial_fields(result, [old, incoming])
    assert result['source_city'] == 'Научный'
    assert result['description'] == old['description']


def test_merged_krao_show_does_not_return_from_yandex():
    from parser import deduplicate_events
    canonical = dict(id='68d8abd9', date='2026-12-25', time='19:00', source_city='Научный',
                     artist='Концерт «Космос внутри. Симфо-рок на скрипках. Мировые хиты»',
                     venue='Концертный зал КРаО (Научный)',
                     source_url='https://sim.afishagoroda.ru/events/simfo-rok-na-skripkah-mirovye-hity-nauchnyj-2026')
    incoming = dict(date='2026-12-25', time='19:00', source_city='Научный',
                    artist='Космос внутри. Симфо-рок на скрипках. Мировые хиты',
                    venue='Концертный зал КРаО (Научный)',
                    source_url='https://afisha.yandex.ru/simferopol/concert/kosmos-vnutri-simfo-rok-na-skripkakh-mirovye-khity')
    assert [row['id'] for row in deduplicate_events([canonical, incoming])] == ['68d8abd9']
    # Другой сеанс того же тура не подпадает под точечное объединение.
    incoming['date'] = '2027-01-25'
    assert len(deduplicate_events([canonical, incoming])) == 2
