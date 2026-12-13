"""Редакционный стоп-лист артистов: исключение карточек и повторного импорта."""

import json
from pathlib import Path

import parser as parser_module
from parser import (
    drop_excluded_artists,
    load_excluded_artist_keys,
    validate_events,
)


def _event(**overrides):
    event = {
        "date": "2027-07-19",
        "time": "20:00",
        "artist": "SHAMAN",
        "venue": "Театр Чехова",
        "source_city": "Ялта",
        "source_url": "https://example.com/event",
        "description": "Юбилейная программа.",
    }
    event.update(overrides)
    return event


def test_variants_of_excluded_artist_are_matched():
    keys = load_excluded_artist_keys()
    for name in ("SHAMAN", "Шаман", "шаман", "ШАМАН", "Ярослав Дронов"):
        artist_keys = parser_module._artist_name_keys(name)
        assert artist_keys & keys, name


def test_partial_name_is_not_excluded():
    keys = load_excluded_artist_keys()
    assert not parser_module._artist_name_keys("Шаманский оркестр") & keys
    assert not parser_module._artist_name_keys("Ярослав Дронов-младший") & keys


def test_combined_lineup_with_excluded_artist_is_rejected():
    events, rejected = validate_events([
        _event(artist="Трио «А3», Ярослав Дронов")
    ])
    assert not events
    assert rejected == {"excluded_artist": 1}


def test_regular_artist_is_accepted():
    events, rejected = validate_events([_event(artist="Елена Голофеева")])
    assert len(events) == 1
    assert not rejected


def test_retained_archive_rows_are_removed_too():
    stored = [_event(artist="SHAMAN"), _event(artist="Елена Голофеева")]
    kept, removed = drop_excluded_artists(stored)
    assert [e["artist"] for e in kept] == ["Елена Голофеева"]
    assert [e["artist"] for e in removed] == ["SHAMAN"]


def test_custom_stop_list_path(tmp_path, monkeypatch):
    stop_list = tmp_path / "excluded_artists.json"
    stop_list.write_text(json.dumps({"artists": [{"name": "Тестовый Артист"}]},
                                    ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(parser_module, "load_excluded_artist_keys",
                        lambda path=None: load_excluded_artist_keys(str(stop_list)))
    events, rejected = validate_events([_event(artist="Тестовый Артист")])
    assert not events
    assert rejected == {"excluded_artist": 1}


def test_published_data_has_no_excluded_artists():
    root = Path(__file__).resolve().parent.parent
    events = json.loads((root / "events.json").read_text(encoding="utf-8"))
    leftover = [e["id"] for e in events if parser_module._is_excluded_artist(e)]
    assert not leftover, f"На сайте остались карточки исключённых артистов: {leftover}"
