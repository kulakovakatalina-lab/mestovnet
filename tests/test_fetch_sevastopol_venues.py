from datetime import date

import httpx
import pytest

from fetch_sevastopol_venues import DKR, MKC, fetch_venue_events, parse_dkr, parse_mkc_detail, process_sevastopol_venues

TODAY = date(2026, 12, 13)
FIRST = MKC + "test/rus/"
ALIAS = MKC + "concerts/rus/"
NEXT = MKC + "?PAGEN_1=2"
NEW_YEAR = MKC + "test/new-year/"
TICKET = "https://mkcsev.tn-cloud.ru/scheme/123abc/2026-12-28/18:30"

def listing(*pages, nxt=None):
    text = ''.join(f'<h3 class="wt-post-title"><a href="{link}">Название</a></h3>' for link in pages)
    if nxt:
        text += f'<a href="{nxt}">Вперед</a>'
    return text

def mkc_card(body, title="Праздничный концерт", tickets=(), published="13 декабря 2026"):
    links = ''.join(f'<a href="{x}">Купить</a>' for x in tickets)
    stamp = f'<li class="post-date">{published}</li>' if published else ''
    return ('<div class="blog-detail">' + stamp + '<h2 class="wt-post-title">' + title +
            '</h2><div class="wt-post-text">' + body + '</div>' + links +
            '<div class="wt-post-media"><img src="/upload/poster.jpg"></div></div>')

def dkr_card(title, body, schedule):
    return '<section class="elementor-top-section">' + ''.join(
        f'<div class="elementor-widget-text-editor"><div class="elementor-widget-container">{text}</div></div>'
        for text in [f"<strong>{title}</strong><p>{body}</p>", schedule]
    ) + '</section>'

def test_mkc_deduplicates_two_announcements_and_keeps_distinct_ticket_sessions():
    another = TICKET.replace('18:30', '20:00')
    january = TICKET.replace('2026-12-28', '2027-01-03')
    pages = {MKC: listing(FIRST, ALIAS, nxt=NEXT), NEXT: listing(NEW_YEAR),
             FIRST: mkc_card("28 декабря в 18:30 состоится концерт.", tickets=[TICKET, another]),
             ALIAS: mkc_card("28 декабря в 18:30 концерт.", tickets=[TICKET]),
             NEW_YEAR: mkc_card("3 января в 18:30 концерт.", tickets=[january])}
    rows = fetch_venue_events("mkc_sev", today=TODAY, fetch_html=pages.__getitem__)
    by_date = {(r["date"], r["time"]): r for r, _ in rows}
    assert sorted(by_date) == [('2026-12-28', '18:30'), ('2026-12-28', '20:00'), ('2027-01-03', '18:30')]
    assert by_date['2026-12-28', '18:30']['additional_sources'] == [FIRST]
    assert by_date['2026-12-28', '20:00']['source_url'] == FIRST

def test_mkc_rejects_mismatched_ticket_schedule_and_dance_show():
    warnings = []
    assert parse_mkc_detail(mkc_card("28 декабря в 19:30 концерт.", tickets=[TICKET]), FIRST, TODAY, warnings.append) == []
    assert "различаются" in warnings[0]
    assert parse_mkc_detail(mkc_card("28 декабря в 18:30 — концертный зал.", title="Танцевальная сказка"), FIRST, TODAY) == []

def test_dkr_excludes_past_theatre_and_ranges_and_keeps_explicit_future_slots():
    pages = {DKR: dkr_card("Песни русской души", "Юбилейный концерт", "12 ДЕКАБРЯ 15:00")
                  + dkr_card("Зимняя программа", "Любовная драма", "18 ДЕКАБРЯ 18:30")
                  + dkr_card("Фестиваль хора", "Концерт", "21 — 30 ДЕКАБРЯ 10:00")
                  + dkr_card("Вечер джаза", "Концерт ансамбля", "19 ДЕКАБРЯ 17:00, 19 декабря 20:00")}
    parsed = fetch_venue_events("sev_dkr", today=TODAY, fetch_html=pages.__getitem__, warn=lambda _: None)
    assert [(r["date"],r["time"]) for r, _ in parsed] == [('2026-12-19', '17:00'), ('2026-12-19', '20:00')]
    assert {r["artist"] for r, _ in parsed} == {"Вечер джаза"}

def test_dkr_distinguishes_empty_or_changed_markup_from_no_music():
    with pytest.raises(ValueError):
        parse_dkr("<p>Недоступно</p>", DKR, TODAY)
    assert parse_dkr(dkr_card("Театр", "Спектакль", "17 ДЕКАБРЯ 12:00"), DKR, TODAY) == []

def test_process_keeps_existing_artist_source_and_image_and_only_adds_venue_link():
    pages = {MKC: listing(FIRST), FIRST: mkc_card("28 декабря в 18:30 концерт.", tickets=[TICKET]),
             DKR: dkr_card("Театр", "Спектакль", "17 ДЕКАБРЯ 12:00")}
    existing = [{"id": "abc", "source_url": "https://vk.com/wall-142764067_817", "date": "2026-12-28", "time": "18:30",
                 "venue": "Бухта Казачья", "ticket_url": TICKET, "image": "manual.jpg", "image_locked": True}]
    rows, stats = [], {}
    process_sevastopol_venues(existing, rows, stats, lambda _: pytest.fail("don't redownload"), fetch_html=pages.__getitem__, today=TODAY)
    assert not rows
    assert existing[0]["id"] == "abc"
    assert existing[0]["image"] == "manual.jpg"
    assert existing[0]["additional_sources"] == [FIRST]
    assert stats['mkc_sev']['posts'] == 1

def test_failed_fetch_not_reported_as_success(capsys):
    stats = {}
    def failed(_):
        raise httpx.TimeoutException("timeout")
    process_sevastopol_venues([], [], stats, lambda _: None, fetch_html=failed, today=TODAY)
    assert not stats
    assert capsys.readouterr().out.count("Ошибка: timeout") == 2


def _dated_listing(link, stamp, nxt):
    return ('<div class="wt-post-info">' + listing(link, nxt=nxt)
            + f'<li class="post-date"><span>{stamp}</span></li></div>')


def test_mkc_reads_page_five_including_cutoff_and_stops_before_old_archive():
    urls = [MKC] + [MKC + f"?PAGEN_1={i}" for i in range(2, 8)]
    pages = {FIRST: mkc_card("2 декабря в 18:30 концерт."),
             NEW_YEAR: mkc_card("25 декабря в 18:30 концерт.")}
    for i in range(4):
        pages[urls[i]] = _dated_listing(FIRST, "1 декабря 2026", urls[i + 1])
    pages[urls[4]] = _dated_listing(NEW_YEAR, "29 октября 2026", urls[5])
    # Страница 6 и все более ранние публикации вне окна. Карточку
    # без года из прошлого декабря нельзя принять за предстоящий концерт.
    pages[urls[5]] = _dated_listing(ALIAS, "4 декабря 2025", urls[6])
    rows = fetch_venue_events("mkc_sev", today=TODAY, fetch_html=pages.__getitem__, warn=pytest.fail)
    assert [(e["date"], e["source_url"]) for e, _ in rows] == [("2026-12-25", NEW_YEAR)]


def test_mkc_mixed_or_unknown_dates_keep_pagination_and_warn_at_safety_limit():
    pages = {
        MKC: _dated_listing(FIRST, "28 октября 2026", NEXT) + listing(ALIAS),
        NEXT: _dated_listing(NEW_YEAR, "нет даты", MKC + "?PAGEN_1=3"),
        FIRST: mkc_card("2 декабря в 18:30 концерт."),
        ALIAS: mkc_card("2 декабря в 18:30 концерт."),
        NEW_YEAR: mkc_card("25 декабря в 18:30 концерт."),
    }
    warnings = []
    rows = fetch_venue_events("mkc_sev", today=TODAY, fetch_html=pages.__getitem__,
                              warn=warnings.append, max_pages=2)
    assert [e["source_url"] for e, _ in rows] == [NEW_YEAR]
    assert len(warnings) == 1 and "есть продолжение" in warnings[0]


def test_mkc_yearless_dates_follow_detail_publication_across_new_year():
    html = mkc_card("25 декабря в 18:30 концерт, 3 января в 19:00 концерт.")
    html = html.replace('<div class="blog-detail">',
                        '<div class="blog-detail"><li class="post-date"><strong>4 декабря 2025</strong></li>')
    rows = parse_mkc_detail(html, FIRST, TODAY, warn=pytest.fail)
    assert [row["date"] for row, _ in rows] == ["2025-12-25", "2026-01-03"]
    pages = {MKC: listing(FIRST), FIRST: html}
    assert fetch_venue_events("mkc_sev", today=TODAY, fetch_html=pages.__getitem__) == []
    pages[FIRST] = html.replace("4 декабря 2025", "4 декабря 2026")
    rows = fetch_venue_events("mkc_sev", today=TODAY, fetch_html=pages.__getitem__)
    assert [row["date"] for row, _ in rows] == ["2026-12-25", "2027-01-03"]


def test_yearless_mkc_date_requires_publication_or_dated_ticket():
    warnings = []
    unknown = mkc_card("3 января в 18:30 концерт.", published=None)
    assert parse_mkc_detail(unknown, FIRST, TODAY, warn=warnings.append) == []
    assert "нет года" in warnings[0]
    explicit = mkc_card("3 января 2027 в 18:30 концерт.", published=None)
    assert parse_mkc_detail(explicit, FIRST, TODAY, warn=pytest.fail)[0][0]["date"] == "2027-01-03"
