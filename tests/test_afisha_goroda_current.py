from datetime import date
from fetch_afisha_goroda import CITIES, _parse_date_time, parse_listing

HTML = '''<div class="events-elem"><img class="img" src="/poster.jpg"><div class="events-elem_content"><a class="title" href="/events/jazz">Джазовый вечер</a><div class="date date--date-start">09 сентября | 19:00</div><div class="place"><a>Дом культуры «Корабел»</a></div><div class="price">800 - 2200 ₽</div></div></div>'''


def test_parses_listing_card_with_absolute_urls():
    posts = parse_listing(HTML, "Керчь", "https://kerch.afishagoroda.ru", date(2026, 8, 30))
    assert len(posts) == 1
    assert posts[0]["_prefilled"]["date"] == "2026-09-09"
    assert posts[0]["_prefilled"]["source_url"] == "https://kerch.afishagoroda.ru/events/jazz"


def test_rolls_date_to_next_year_and_rejects_bad_date():
    assert _parse_date_time("1 января | 18:00", date(2026, 8, 30)) == ("2027-01-01", "18:00")
    assert _parse_date_time("99 января | 18:00", date(2026, 8, 30)) == (None, None)


def test_covers_all_supported_afisha_goroda_cities():
    assert {city["city"] for city in CITIES} == {
        "Симферополь", "Севастополь", "Ялта", "Алушта", "Коктебель", "Судак",
        "Керчь", "Феодосия", "Евпатория",
    }


def test_skips_standup_card():
    standup = HTML.replace("Джазовый вечер", "Андрей Атлас. Стендап")
    assert parse_listing(standup, "Евпатория", "https://evp.afishagoroda.ru", date(2026, 8, 30)) == []


def _detail(url, start, city="Феодосия", category="Концерт", sessions=(), status="EventScheduled"):
    import json
    schema = {"@type": "Event", "url": url, "name": "В гостях у Айвазовского",
              "eventStatus": "https://schema.org/" + status, "startDate": start,
              "location": {"name": "Галерея им. Айвазовского", "address": {"streetAddress": f"г. {city}, ул. Галерейная, 2"}},
              "image": ["https://afishagoroda.ru/storage/media/original.jpeg"]}
    days = "".join(f'<div class="k-co"><time datetime="{day}"></time><b class="k-co__p">1 200–2 300 ₽</b></div>'
                   for day in sessions)
    return (f'<script type="application/ld+json">{json.dumps(schema)}</script>'
            f'<p class="hero__kind"><span>{category}</span></p>{days}')


def test_current_card_uses_explicit_year_city_and_original_image():
    from fetch_afisha_goroda import parse_card_links, parse_detail

    base = "https://feo.afishagoroda.ru"
    url = base + "/events/art"
    listing = '<li class="k-rich" data-event-card><h3 class="k-rich__t"><a href="/events/art">Афиша</a></h3></li>'
    assert parse_card_links(listing, base) == [(url, None)]
    rows = parse_detail(_detail(url, "2026-12-25T18:30+03:00",
                                sessions=["2026-12-25T18:30:00", "2027-01-09T18:30:00"]), url, "Феодосия")
    assert [r["date"] for r in rows] == ["2026-12-25", "2027-01-09"]
    assert {r["_city"] for r in rows} == {"Феодосия"}
    assert {r["_prefilled"]["time"] for r in rows} == {"18:30"}
    assert {r["_prefilled"]["price"] for r in rows} == {"1 200–2 300 ₽"}
    assert {r["image"] for r in rows} == {"https://afishagoroda.ru/storage/media/original.jpeg"}


def test_wrong_city_cancelled_shows_and_non_music_are_excluded():
    from fetch_afisha_goroda import parse_detail

    url = "https://feo.afishagoroda.ru/events/art"
    errors = []
    for options in ({"city": "Керчь"}, {"status": "EventCancelled"}, {"category": "Стендап"}):
        assert parse_detail(_detail(url, "2026-12-25T18:30+03:00", **options), url, "Феодосия", warn=errors.append) == []
    assert len(errors) == 2


def test_empty_listing_warning_differs_from_legitimately_empty():
    from fetch_afisha_goroda import parse_card_links

    notes = []
    assert parse_card_links('<h1 id="h-list">Концерты</h1><div class="k-empty">Нет событий</div>',
                            "https://yalta.afishagoroda.ru", warn=notes.append) == []
    assert notes == []
    assert parse_card_links("<div>Изменилась разметка</div>", "https://yalta.afishagoroda.ru", warn=notes.append) == []
    assert len(notes) == 1


def test_integration_keeps_only_future_sessions(monkeypatch):
    import fetch_afisha_goroda as module

    city = {"subdomain": "feo", "city": "Феодосия"}
    monkeypatch.setattr(module, "CITIES", (city,))
    base = "https://feo.afishagoroda.ru"
    url = base + "/events/art"
    listing = '<li class="k-rich" data-event-card><h3 class="k-rich__t"><a href="/events/art">Афиша</a></h3></li>'
    detail = _detail(url, "2026-12-12T18:30:00+03:00",
                     sessions=["2026-12-12T18:30:00", "2026-12-25T18:30:00", "2027-01-09T18:30:00", "2027-07-23T18:30:00"])
    pages = {base + "/events/koncert": listing, url: detail}
    rows = module.fetch_all_crimea(today=date(2026, 12, 13), fetch_html=pages.__getitem__)
    assert [row["date"] for row in rows] == ["2026-12-25", "2027-01-09"]


def test_nauchny_uses_verified_location_instead_of_listing_city():
    from fetch_afisha_goroda import parse_detail

    url = "https://sim.afishagoroda.ru/events/concert"
    body = _detail(url, "2026-12-25T18:30+03:00", city="Научный")
    body = body.replace('"streetAddress":', '"addressLocality": "Научный", "streetAddress":')
    rows = parse_detail(body, url, "Симферополь")
    assert rows[0]["_city"] == "Научный"
    assert parse_detail(body.replace(r'\u041d\u0430\u0443\u0447\u043d\u044b\u0439,', 'Anytown,'),
                        url, "Симферополь", warn=lambda _: None) == []


def test_single_session_uses_detail_price_and_verified_venue_alias():
    from fetch_afisha_goroda import parse_detail
    import json
    from bs4 import BeautifulSoup

    url = "https://sev.afishagoroda.ru/events/concert"
    soup = BeautifulSoup(_detail(url, "2027-01-22T18:00+03:00", city="Севастополь"), "html.parser")
    tag = soup.select_one('script[type="application/ld+json"]')
    schema = json.loads(tag.string)
    schema["location"] = {"name": "Центр Культуры и Искусства",
                          "address": {"streetAddress": "г. Севастополь, ул. Ленина, 25"}}
    tag.string = json.dumps(schema)
    html = str(soup) + '<div class="k-co"><b class="k-co__p">1 500–4 200 ₽</b></div>'
    rows = parse_detail(html, url, "Севастополь", listing_price="от 1 500 ₽")
    assert rows[0]["_prefilled"]["price"] == "1 500–4 200 ₽"
    assert rows[0]["_prefilled"]["venue"] == "Севастопольский ЦКиИ"


def test_invalid_status_is_reported_as_warning():
    from fetch_afisha_goroda import parse_detail
    errors = []
    url = "https://feo.afishagoroda.ru/events/art"
    html = _detail(url, "2026-12-25T18:30+03:00").replace(
        '"eventStatus": "https://schema.org/EventScheduled"', '"eventStatus": null')
    assert parse_detail(html, url, "Феодосия", warn=errors.append) == []
    assert len(errors) == 1
