from datetime import date

import httpx
import pytest

from fetch_sckii import LISTING, ORIGIN, VENUE, fetch_all_crimea, process_sckii

TODAY = date(2026, 12, 13)
URL = ORIGIN + "/?post_type=afisha&p=61723"
POSTER = ORIGIN + "/wp-content/uploads/2026/12/афиша.jpg"
TITLE = "Концерт «По волнам нашей памяти»"
CARD = f"""<div class="item afisha"><h3 class="post-title">
<a href="/?post_type=afisha&amp;p=61723">{TITLE}</a></h3>
<div class="post-date">27 Декабря 26</div></div>"""
DETAIL = f"""<meta property="og:image" content="{POSTER}">
<div class="title"><h1>{TITLE}</h1></div>
<div class="post-content"><h1>27 декабря в Севастопольском центре культуры и искусств.
Начало в 18.00.</h1><p>Стоимость билетов: 1000 – 1200 рублей.</p></div>"""
OLD = dict(id="3ead6621", date="2026-12-27", time="18:00", price="1 000–1 200 ₽",
           artist="Группа «Мюзик-экс», Марина Соколенко", venue=VENUE,
           description="«По волнам нашей памяти» — авторское описание.",
           source_url=URL, image_locked=True, image="/images/events/local.jpg",
           ticket_url="https://quicktickets.ru/sevastopol-cki/e279")


def run(existing, detail=DETAIL, listing=CARD):
    rows, stats, updates = [], {}, {}
    warnings = process_sckii(existing, rows, stats, updates, lambda link: "/img.jpg",
                             today=TODAY, fetch_html={LISTING: listing, URL: detail}.__getitem__)
    return rows, warnings, updates


def test_pagination_year_boundary_and_one_fetch_per_card():
    second = LISTING + "page/2/"
    pages = {
        LISTING: CARD + '<a class="next page-numbers" href="page/2/">Далее</a>',
        second: CARD + CARD.replace("61723", "80992").replace("27 Декабря 26", "3 Января 27"),
        URL: DETAIL,
        URL.replace("61723", "80992"): DETAIL.replace("27 декабря", "3 января").replace("18.00", "17:30"),
    }
    rows = fetch_all_crimea(today=TODAY, fetch_html=pages.pop)
    assert not pages
    assert [r["date"] for r in rows] == ["2026-12-27", "2027-01-03"]
    assert rows[0]["image"] == POSTER
    assert rows[1]["_prefilled"]["time"] == "17:30"
    assert rows[0]["_prefilled"]["price"] == OLD["price"]


def test_manual_row_is_not_resubmitted_and_new_rows_are_idempotent():
    assert run([OLD]) == ([], [], {})
    rows, warnings, updates = run([])
    assert not warnings and updates == {URL: {"cancelled": False}}
    assert rows[0]["image"] == "/img.jpg"
    assert run(rows) == ([], [], {})


def test_confirmed_price_and_time_only():
    rows, warnings, _ = run([OLD], DETAIL.replace("18.00", "19:00").replace("1200", "1500"))
    assert not warnings
    assert rows == [{**OLD, "price": "1 000–1 500 ₽", "time": "19:00"}]
    assert OLD["time"] == "18:00"


def test_january_conflict_keeps_verified_editorial_date():
    old = dict(OLD, date="2027-01-16")
    rows, warnings, updates = run([old], DETAIL.replace("27 декабря", "16 января"),
                                  CARD.replace("27 Декабря 26", "15 Января 27"))
    assert not rows and not updates and "2027-01-16" in warnings[0]
    assert old["date"] == "2027-01-16"


@pytest.mark.parametrize("detail", [
    DETAIL.replace("18.00", "18:00 и 20:00"), DETAIL.replace(TITLE, "Другой концерт"),
    DETAIL.replace("Стоимость", "Концерт отменён. Стоимость"), "<html></html>",
])
def test_ambiguous_details_are_reported(detail):
    rows, warnings, updates = run([OLD], detail)
    assert warnings and not rows and not updates


def test_empty_listing_and_pagination_loop_warn_without_cancellation():
    for listing in ("", CARD + f'<a rel="next" href="{LISTING}">Далее</a>'):
        rows, warnings, updates = run([OLD], listing=listing)
        assert not rows and warnings and not updates


def test_failed_fetch_does_not_remove_existing():
    def offline(url):
        raise httpx.ReadTimeout("timeout")
    rows, updates = [], {}
    warnings = process_sckii([OLD], rows, {}, updates, None, today=TODAY, fetch_html=offline)
    assert not rows and not updates and warnings == ["timeout"]
