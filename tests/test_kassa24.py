from datetime import datetime
import json
from pathlib import Path

import pytest

import fetch_kassa24 as source
import parser
from source_health import configured_sources, parse_parser_log

URL = "https://sevastopol.kassa24.ru/event/city"
NOW = datetime(2026, 12, 15, 11, tzinfo=source.MOSCOW)


def catalogue(urls, offset=0, total=None):
    body = "".join(f'<li class="grid-block--event"><a class="event-inner" href="{url}">'
                   '<h3>Джазовый оркестр City Big Band</h3><span class="text--date">30 дек.</span>'
                   '<p class="text--price">1500-2000 ₽</p></a></li>' for url in urls)
    return dict(status="success", total=total if total is not None else len(urls),
                limit=str(source.PAGE_SIZE), offset=str(offset), response=body)


def detail(*, title="Джазовый оркестр City Big Band", street="ул. Ленина, 25", venue="СЦКИ",
           first="2026-12-30T19:00:00+03:00", last=None, slots=(), locality="Севастополь",
           description="Оркестр сыграет джазовые произведения.", clear_url="https://kassa24.ru/event/view?path=city"):
    data = {"@type": "Event", "url": clear_url, "name": title, "startDate": first,
            "eventStatus": "https://schema.org/EventScheduled", "description": description,
            "location": {"name": venue, "address": {"addressLocality": locality, "streetAddress": street}}}
    if last:
        data["endDate"] = last
    visible = "".join(f'<li class="event-dates"><strong>{day}</strong><span class="text--time">{time}</span></li>'
                      for day, time in slots)
    return f'<main><h1>{title}</h1>{visible}</main><script type="application/ld+json">{json.dumps(data)}</script>'


def run(html, existing=(), catalogue_serve=None, earlier=()):
    all_events, stats = list(earlier), {}
    source.process_kassa24(list(existing), all_events, stats, now=NOW, same_event=parser._events_are_duplicates,
                           same_venue=parser._same_curated_venue, fetch_detail=lambda _: html,
                           fetch_catalog=catalogue_serve or (lambda offset: catalogue([URL], offset)))
    return all_events, stats


def test_catalogue_traverses_pages_and_filters_foreign_hosts(monkeypatch):
    monkeypatch.setattr(source, "PAGE_SIZE", 1)
    pages = {0: catalogue(["//krasnodar.kassa24.ru/event/abroad"], 0, 2), 1: catalogue([URL], 1, 2)}
    assert [row["url"] for row in source._catalog_rows(pages.__getitem__)] == [URL]


@pytest.mark.parametrize("second", ["repeat", "short", "foreign_redirect", "changing_total", "wrong_offset"])
def test_incomplete_catalogue_is_source_error_without_creating_candidates(second, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(source, "PAGE_SIZE", 1)
    next_url = "https://sevastopol.kassa24.ru/event/next"
    next_data = {
        "repeat": catalogue([URL], 1, 2), "short": catalogue([], 1, 2),
        "foreign_redirect": catalogue(["https://fake.kassa24.ru.invalid/event/next"], 1, 2),
        "changing_total": catalogue([next_url], 1, 3), "wrong_offset": catalogue([next_url], 0, 2),
    }[second]
    all_events, stats = run(detail(), catalogue_serve={0: catalogue([URL], 0, 2), 1: next_data}.__getitem__)
    assert all_events == []
    assert stats["kassa24"]["posts"] == 0
    path = tmp_path / "parser.log"
    path.write_text(capsys.readouterr().out)
    assert "kassa24" in parse_parser_log(path)[1]


def test_distinct_explicit_sessions_cross_year_and_desktop_mobile_duplicate_is_removed():
    slots = [("30 декабря", "19:00"), ("2 января", "17:00"), ("9 января", "19:00")]
    rows, _ = run(detail(last="2027-01-09T19:00:00+03:00", slots=slots * 2))
    assert [(r["date"], r["time"]) for r in rows] == [("2026-12-30", "19:00"), ("2027-01-02", "17:00"), ("2027-01-09", "19:00")]
    assert all(r["editorial_review"] and r["needs_review"] and not r.get("image") for r in rows)
    assert all(r["price"] is None for r in rows)


@pytest.mark.parametrize("html", [detail(first="2026-12-30"), detail(last="2027-01-09T19:00:00+03:00"),
                                 detail(last="2027-01-09T19:00:00+03:00", slots=[("30 декабря", "19:00"), ("9 января", "17:00")]),
                                 detail(clear_url="https://kassa24.ru/event/view?path=other")])
def test_unverified_year_time_or_source_is_a_detail_warning(html, capsys):
    rows, _ = run(html)
    assert not rows
    assert "Проверить источник kassa24:" in capsys.readouterr().out


def test_same_program_runs_same_day_at_two_different_times():
    rows, _ = run(detail(last="2026-12-30T21:00:00+03:00", slots=[("30 декабря", "19:00"), ("30 декабря", "21:00")]))
    assert [row["time"] for row in rows] == ["19:00", "21:00"]


def test_ticket_match_and_different_time_or_city_preserves_existing_fields():
    old = dict(id="stable", date="2026-12-30", time="19:00", source_city="Севастополь",
               artist="Исполнители", venue="Севастопольский ЦКиИ", description="Прямой анонс",
               source_url="https://t.me/artist/123", ticket_url="https://kassa24.ru/event/view?path=city", price="4 000 ₽")
    later = {**old, "time": "21:00", "ticket_url": None}
    other = {**old, "source_city": "Ялта", "ticket_url": None}
    rows, _ = run(detail(), (old, later, other))
    assert not rows
    assert old["price"] == "4 000 ₽" and old["source_url"] == "https://t.me/artist/123"
    assert old["ticket_url"] == "https://kassa24.ru/event/view?path=city"
    assert old["additional_sources"] == [URL]
    assert later["ticket_url"] is None and other["ticket_url"] is None


def test_semantic_program_match_uses_venue_aliases_and_keeps_other_showtime():
    old = dict(date="2026-12-30", time="19:00", source_city="Севастополь", venue="Севастопольский ЦКиИ",
               artist="Aura Show. Новогодняя сказка", description="Выступление оркестра.",
               source_url="https://t.me/artist/123")
    title = "Новогодняя сказка. Aura Show"
    rows, _ = run(detail(title=title, last="2027-01-09T19:00:00+03:00",
                         slots=[("30 декабря", "19:00"), ("9 января", "19:00")]), (old,))
    assert old["ticket_url"] == URL
    assert [e["date"] for e in rows] == ["2027-01-09"]


def test_rejected_event_is_not_changed_or_readded():
    old = dict(date="2026-12-30", time="19:00", source_city="Севастополь", venue="СЦКИ",
               artist="Джазовый оркестр City Big Band", source_url="https://t.me/artist/123", moderation_status="rejected")
    assert not run(detail(), (old,))[0]
    assert "ticket_url" not in old


@pytest.mark.parametrize("html,reason", [
    (detail(street="г. Керчь, ул. Ленина, 4"), "населённый пункт"),
    (detail(locality="Симферополь"), "город витрины"),
    (detail(title="Музыкальный спектакль", description="Актёры, оркестр и музыка"), "сценический"),
    (detail(title="Закрытая встреча", description="Вход по регистрации"), "insufficient_live_evidence"),
])
def test_conflicting_geography_or_uncertain_music_is_held(html, reason, capsys):
    assert not run(html)[0]
    output = capsys.readouterr().out
    assert "Отложено kassa24" in output and reason in output


def test_archive_and_today_elapsed_showtimes_are_not_candidates():
    assert not run(detail(first="2026-12-15T10:00:00+03:00"))[0]


def test_source_registry_has_separate_operator_key():
    registry = configured_sources(Path("channels.json"))
    assert registry["kassa24"]["mode"] == "discovery"
    assert {"krim_gf", "denys_karlov", "sckii"} <= registry.keys()
