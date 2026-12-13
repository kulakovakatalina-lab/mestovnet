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

def mkc_card(body, title="Праздничный концерт", tickets=()):
    links = ''.join(f'<a href="{x}">Купить</a>' for x in tickets)
    return ('<div class="blog-detail"><h2 class="wt-post-title">' + title +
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
