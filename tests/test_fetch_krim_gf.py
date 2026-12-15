from datetime import datetime, timezone
from urllib.parse import quote

import httpx
import pytest

from fetch_krim_gf import HOME, MAX_PAGES, process_krim_gf
import source_health

NOW = datetime(2026, 12, 14, 15, 0)
NAV = '<ul id="kgf-city-list"><span class="is-current">Симферополь</span>{}</ul>'
LINK = '<a href="/ялта/">Ялта</a>'
EMPTY = '<div class="eventon_list_event no_events"><p class="no_events">Нет событий</p></div>'
YALTA = '<title>Ялта - Филармония</title><link rel="canonical" href="https://krim-gf.ru/ялта/">'
URL = HOME + 'events/программа/'


def card(start=datetime(2027, 1, 5, 17), *, city="Симферополь", title="Концерт", desc="Играет оркестр"):
    date = f"{start.year}-{start.month}-{start.day}T{start:%H:%M}+3:00"
    stamp = int(start.replace(tzinfo=timezone.utc).timestamp())
    return f"""
    <div class="eventon_list_event" data-event_id="10880" data-time="{stamp}-{stamp+3600}">
      <div class="evo_event_schema">
        <a itemprop="url" href="{URL}"></a>
        <meta itemprop="startDate" content="{date}">
        <meta itemprop="eventStatus" content="https://schema.org/EventScheduled">
        <item itemprop="location"><span itemprop="name">Концертный зал</span>
        <item itemprop="streetAddress">г. {city}, пр-т. Вернадского, 4</item></item>
      </div>
      <span class="evcal_event_title">{title}</span>
      <div class="eventon_desc_in">+6 600-1000 руб. {desc}</div>
      <a href="https://quicktickets.ru/simferopol-filarmoniya/s3101">Билеты</a>
    </div>"""


def run(html, existing=(), branch=EMPTY):
    pages = {HOME: NAV.format(LINK) + html, HOME + "ялта/": YALTA + branch}
    rows, stats = [], {}
    warnings = process_krim_gf(existing, rows, stats, now=NOW, fetch_html=pages.__getitem__)
    return rows, warnings, stats


def test_city_navigation_and_eventon_wall_clock():
    rows, warnings, stats = run(EMPTY, branch=card(city="Ялта"))
    assert not warnings and len(rows) == stats["krim_gf"]["posts"] == 1
    row = rows[0]
    assert (row["date"], row["time"], row["source_city"]) == ("2027-01-05", "17:00", "Ялта")
    assert row["price"] == "600–1000 ₽" and row["ticket_url"].endswith("/s3101")
    assert row["description"] == "Играет оркестр"
    assert not run(EMPTY, rows, branch=card(city="Ялта"))[0]


def test_editorial_venue_and_title_preserved_even_if_metadata_disagrees(capsys):
    old = dict(id="f25c2578", venue="Ботанический сад КФУ (розовая гостиная)", artist="Проверено",
               source_city="Симферополь", source_url=quote(URL, safe=":/").rstrip("/"),
               date="2026-12-17", time="18:00", ticket_url="manual", moderation_status="approved")
    before = old.copy()
    html = card(datetime(2026, 12, 17, 18), desc="Классические произведения").replace(
        "Концертный зал", "КФУ им. Вернадского (розовый зал)")
    assert run(html, [old])[:2] == ([], [])
    assert "известных сеансов 1" in capsys.readouterr().out
    assert old == before
    for changed in [dict(old, time="17:00"), dict(old, date="2026-12-18"), dict(old, source_city="Ялта")]:
        rows, warnings, _ = run(html, [changed])
        assert not rows and warnings


@pytest.mark.parametrize("when", [NOW, datetime(2026, 12, 14, 12), datetime(2027, 3, 15)])
def test_past_and_beyond_90_days(when):
    assert run(card(when))[:2] == ([], [])


@pytest.mark.parametrize("desc", ["Музыкальная сказка с оркестром", "Детское музыкальное представление",
                                  "Спектакль с оркестром", "Лекция об истории"])
def test_non_concert_is_held(desc, capsys):
    assert run(card(title="Морозко", desc=desc))[:2] == ([], [])
    assert "Отложено krim_gf" in capsys.readouterr().out


@pytest.mark.parametrize("original,replacement", [
    ("2027-1-5T17", "2027-1-5T19"), ("2027-1-5", "1-5"), ("2027-1-5", "2027-2-31"),
    ("data-time", "other"), ("EventScheduled", "EventCancelled"),
    ("Симферополь", "Севастополь"), ("location", "other"), ("Играет", "Отменён"),
    ("krim-gf.ru", "unknown.test"), ("evo_event_schema", "broken"),
])
def test_ambiguous_metadata_never_guessed(original, replacement):
    rows, warnings, _ = run(card().replace(original, replacement))
    assert not rows and warnings


def test_shared_url_and_multiple_branches_held():
    rows, warnings, _ = run(card(), branch=card(city="Ялта"))
    assert not rows and warnings


def test_broken_branch_does_not_hide_working_source():
    rows, warnings, _ = run(card(), branch="<div>сломано</div>")
    assert rows and "Ялта" in warnings[0]


def test_bounded_navigation_only_official_links():
    calls = []

    def get(url):
        calls.append(url)
        assert url.startswith(HOME)
        if url == HOME:
            return NAV.format('<a href="https://outside.test/">Город</a>' + ''.join(
                f'<a href="/город{chr(1072+i)}/">Город {i}</a>' for i in range(24))) + card()
        raise httpx.ReadTimeout("timeout")

    rows = []
    warnings = process_krim_gf([], rows, {}, now=NOW, fetch_html=get)
    assert rows and 1 < len(calls) <= MAX_PAGES
    assert any("лимит" in w for w in warnings)


def test_empty_source_reports_error_to_health(capsys, tmp_path):
    assert run(EMPTY)[1]
    log = tmp_path / "parser.log"
    log.write_text(capsys.readouterr().out)
    assert "krim_gf" in source_health.parse_parser_log(log)[1]


def test_new_candidates_wait_for_editorial_decision(tmp_path, monkeypatch):
    import json
    import moderation_queue

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(moderation_queue, "load_decisions", lambda: [])
    rows, _, _ = run(card())
    candidate = dict(rows[0], id="example", date="2099-01-05", image="/images/example.jpg")
    assert candidate["needs_review"] and candidate["editorial_review"]
    moderation_queue.EVENTS.write_text(json.dumps([candidate]))
    moderation_queue.main()
    [saved] = json.loads(moderation_queue.EVENTS.read_text())
    assert saved["needs_review"] and saved["editorial_review"] in saved["review_reasons"]
    assert saved.get("moderation_status") != "approved"
