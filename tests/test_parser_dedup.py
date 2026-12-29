"""Тесты дедупликации и мёрджа событий."""

import pytest

from parser import (
    deduplicate_events,
    _merge_events,
    _merge_group,
    _bare_artist_key,
    _artist_parts,
    _artist_set,
    is_generic_artist,
    _split_artist_field,
    _venue_match,
    reconcile_source_updates,
    resolve_city,
)


def test_venue_match_handles_russian_case_endings():
    assert _venue_match("Лабиринт", "пространство лабиринта в Краснолесье")


class TestMergeEvents:
    def test_basic_merge(self):
        events = [
            {
                "date": "2026-01-15",
                "time": "20:00",
                "artist": "Би-2",
                "event_type": "концерт",
                "venue": "Jam Club",
                "price": "500",
                "description": "desc1",
                "source_city": "Симферополь",
                "source_channel": "ch1",
                "post_date": "2026-01-10",
                "source_url": "https://t.me/ch1/1",
            },
            {
                "date": "2026-01-15",
                "time": None,
                "artist": None,
                "event_type": "концерт",
                "venue": None,
                "price": None,
                "description": "desc2",
                "source_city": None,
                "source_channel": "ch2",
                "post_date": "2026-01-11",
                "source_url": "https://t.me/ch2/1",
            },
        ]
        merged = _merge_events(events)
        assert merged["date"] == "2026-01-15"
        assert merged["artist"] == "Би-2"
        assert merged["venue"] == "Jam Club"
        assert merged["price"] == "500"

    def test_most_recent_source_url(self):
        events = [
            {"post_date": "2026-01-10", "source_url": "url1"},
            {"post_date": "2026-01-12", "source_url": "url2", "description": "more info"},
        ]
        merged = _merge_events(events)
        assert merged["source_url"] == "url2"


class TestMergeGroup:
    def test_combine_artists(self):
        group = [
            {"artist": "Би-2", "post_date": "2026-01-10"},
            {"artist": "Сплин", "post_date": "2026-01-11"},
        ]
        merged = _merge_group(group)
        assert "Би-2" in merged["artist"]
        assert "Сплин" in merged["artist"]

    def test_deduplicate_artists(self):
        group = [
            {"artist": "Би-2", "post_date": "2026-01-10"},
            {"artist": "группа Би-2", "post_date": "2026-01-11"},
        ]
        merged = _merge_group(group)
        assert merged["artist"].count("Би") == 1

    def test_single_event(self):
        group = [{"artist": "X", "post_date": "2026-01-10"}]
        merged = _merge_group(group)
        assert merged["artist"] == "X"


class TestBareArtistKey:
    def test_removes_group_prefix(self):
        assert _bare_artist_key("группа Би-2") == "би2"

    def test_removes_band_prefix(self):
        assert _bare_artist_key("band Queen") == "queen"

    def test_normalizes(self):
        assert _bare_artist_key("«Би-2»") == "би2"


class TestDeduplicateEvents:
    def test_same_artist_variant_same_city_and_time_merges(self):
        events = [
            {
                "source_url": "https://example.test/yandex",
                "date": "2026-09-03", "time": "19:00",
                "artist": "Олена Уутай", "venue": "Центр культуры и искусства",
                "source_city": "Севастополь",
            },
            {
                "source_url": "https://example.test/afisha",
                "date": "2026-09-03", "time": "19:00",
                "artist": "Олена Уутай. Магия Севера", "venue": "Севастопольский ЦКиИ",
                "source_city": "Севастополь",
            },
        ]
        assert len(deduplicate_events(events)) == 1

    def test_concert_prefix_in_title_merges_cross_source_duplicate(self):
        """АфишаГорода добавляет «Концерт» перед названием программы."""
        base = {
            "date": "2026-09-06",
            "time": "19:00",
            "venue": "Театр им. А. П. Чехова",
            "source_city": "Ялта",
        }
        events = [
            {
                **base,
                "source_url": "https://afisha.yandex.ru/yalta/concert/shanson-parad",
                "artist": "Шансон-парад",
            },
            {
                **base,
                "source_url": "https://yalta.afishagoroda.ru/events/koncert-shanson-parad",
                "artist": "Концерт «Шансон Парад»",
            },
        ]

        result = deduplicate_events(events)
        assert len(result) == 1
        assert result[0]["artist"] == "Шансон-парад"

    def test_same_venue_and_nested_description_merges_crosspost(self):
        events = [
            {
                "source_url": "https://example.test/telegram",
                "date": "2026-08-30", "artist": "Джазовый пикник на закате",
                "venue": "Гольф-поле", "source_city": "Севастополь",
                "description": "Джазовый пикник на закате",
            },
            {
                "source_url": "https://example.test/vk",
                "date": "2026-08-30", "artist": "Дуэт с Анной",
                "venue": "гольф-поле", "source_city": "Севастополь",
                "description": "Джазовый пикник на закате с дуэтом.",
            },
        ]
        assert len(deduplicate_events(events)) == 1

    def test_typo_and_parenthetical_artist_merge_at_same_venue(self):
        base = {
            "date": "2026-08-16",
            "venue": "Рок-н-рольщики (Симферополь)",
            "event_type": "концерт",
            "description": "Акустический концерт",
            "post_date": "2026-08-10",
        }
        events = [
            {**base, "source_url": "https://t.me/a/1", "artist": "Роман Курортный (Парень с пакетом)"},
            {**base, "source_url": "https://t.me/b/1", "artist": "Роман Куротрый"},
        ]
        assert len(deduplicate_events(events)) == 1

    def test_same_url_same_date_merge(self):
        events = [
            {
                "source_url": "https://t.me/ch/1",
                "date": "2026-01-15",
                "artist": "Би-2",
                "venue": "Jam Club",
                "event_type": "концерт",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "https://t.me/ch/1",
                "date": "2026-01-15",
                "artist": None,
                "venue": None,
                "event_type": "концерт",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 1
        assert result[0]["artist"] == "Би-2"
        assert result[0]["venue"] == "Jam Club"

    def test_same_post_merges_artist_and_tribute_title_variant(self):
        base = {
            "source_url": "https://t.me/clubjam/1117",
            "date": "2026-08-30",
            "time": "19:00",
            "venue": "Jam Club",
            "source_city": "Симферополь",
        }
        events = [
            {**base, "artist": "RAMMSTEIN tribute by Rammlied"},
            {**base, "artist": "Rammlied"},
        ]

        assert len(deduplicate_events(events)) == 1

    def test_different_urls_same_date_same_artist_merge(self):
        events = [
            {
                "source_url": "https://t.me/ch1/1",
                "date": "2026-01-15",
                "artist": "Би-2",
                "venue": "Jam Club",
                "event_type": "концерт",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "https://t.me/ch2/1",
                "date": "2026-01-15",
                "artist": "Би-2",
                "venue": "Jam Club",
                "event_type": "концерт",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 1

    def test_same_artist_same_date_different_venues_are_not_merged(self):
        events = [
            {
                "source_url": "https://example.test/concert/1",
                "date": "2026-08-26",
                "time": "19:00",
                "artist": "Любовь Успенская",
                "venue": "Дом офицеров флота",
                "source_city": "Севастополь",
            },
            {
                "source_url": "https://example.test/concert/2",
                "date": "2026-08-26",
                "time": "19:00",
                "artist": "Любовь Успенская",
                "venue": "ДК профсоюзов",
                "source_city": "Севастополь",
            },
        ]
        assert len(deduplicate_events(events)) == 2

    def test_same_artist_same_date_different_cities_are_not_merged(self):
        base = {
            "date": "2026-08-14",
            "time": "21:00",
            "artist": "Игорь Симдянкин",
            "venue": "Рок-н-рольщики",
        }
        events = [
            {**base, "source_url": "https://t.me/simferopol/1", "source_city": "Симферополь"},
            {**base, "source_url": "https://t.me/sevastopol/1", "source_city": "Севастополь"},
        ]
        assert len(deduplicate_events(events)) == 2

    def test_wrong_source_city_merges_only_with_artist_venue_and_time_match(self):
        base = {
            "date": "2026-08-16",
            "time": "18:30",
            "artist": "Jazz Trio А3, Анна Шакель",
            "venue": "Лабиринт Краснолесье",
            "image": "/images/events/shared-poster.jpg",
        }
        events = [
            {**base, "source_url": "https://example.test/1", "source_city": "Симферополь"},
            {**base, "source_url": "https://example.test/2", "source_city": "Севастополь"},
        ]
        assert len(deduplicate_events(events)) == 1

    def test_yasinskiy_reposts_merge_after_city_resolution(self):
        venue = (
            "Круглый зал гостиницы Крымской астрофизической обсерватории, "
            "ул Научная, 56, п Научный, Бахчисарайский р-н"
        )
        channels = ({"city": "Крым"}, {"city": "Бахчисарай"})
        extracted = (
            {"city": "Научный", "source_url": "https://t.me/dlyadushi_Crimea/6621"},
            {"city": "Бахчисарай", "source_url": "https://t.me/belbekma/1377"},
        )
        events = []
        for event, channel in zip(extracted, channels):
            event.update({
                "date": "2026-10-18",
                "time": "18:00",
                "artist": "Андрей Ясинский",
                "venue": venue,
            })
            event["source_city"] = resolve_city(event, channel)
            events.append(event)

        assert {event["source_city"] for event in events} == {"Научный"}
        assert len(deduplicate_events(events)) == 1

    def test_regional_fallback_city_merges_with_specific_city(self):
        """«Крым» у афишного канала — не конкурирующая площадка, а fallback."""
        base = {
            "date": "2026-08-29",
            "artist": "Канальи, Танцующее средневековье",
            "venue": "ДК в парке МО, ул. Свердлова, Ялта",
        }
        events = [
            {**base, "source_url": "https://t.me/yalta/1", "source_city": "Ялта"},
            {**base, "source_url": "https://t.me/crimea/1", "source_city": "Крым"},
        ]
        assert len(deduplicate_events(events)) == 1

    def test_same_url_different_dates_are_not_merged(self):
        base = {
            "source_url": "https://t.me/venue/weekly-poster",
            "artist": "Группа А",
            "venue": "Jam Club",
            "source_city": "Симферополь",
        }
        events = [
            {**base, "date": "2026-08-21", "time": "20:00"},
            {**base, "date": "2026-08-28", "time": "20:00"},
        ]
        assert len(deduplicate_events(events)) == 2

    def test_repeated_run_preserves_existing_id(self):
        existing = {
            "id": "stable123",
            "source_url": "https://t.me/venue/1",
            "date": "2026-08-21",
            "time": "20:00",
            "artist": "Группа А",
            "venue": "Jam Club",
            "post_date": "2026-08-01",
        }
        refreshed = {
            **existing,
            "id": None,
            "price": "1000 ₽",
            "post_date": "2026-08-15",
        }
        result = deduplicate_events([existing, refreshed])
        assert len(result) == 1
        assert result[0]["id"] == "stable123"
        assert result[0]["price"] == "1000 ₽"

    def test_different_artists_same_date_different_events(self):
        events = [
            {
                "source_url": "https://t.me/ch1/1",
                "date": "2026-01-15",
                "artist": "Би-2",
                "venue": "Jam Club",
                "event_type": "концерт",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "https://t.me/ch2/1",
                "date": "2026-01-15",
                "artist": "Сплин",
                "venue": "Markhal",
                "event_type": "концерт",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 2

    def test_no_url_no_date_kept_separate(self):
        events = [
            {
                "source_url": "",
                "date": "",
                "artist": "X",
                "venue": "V1",
                "event_type": "концерт",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "",
                "date": "",
                "artist": "Y",
                "venue": "V2",
                "event_type": "концерт",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 2

    def test_different_artists_at_same_venue_and_time_are_not_merged(self):
        events = [
            {
                "source_url": "https://t.me/ch1/1",
                "date": "2026-01-15",
                "artist": "Артист А",
                "venue": "Jam Club",
                "time": "20:00",
                "event_type": "концерт",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "https://t.me/ch2/1",
                "date": "2026-01-15",
                "artist": "Артист Б",
                "venue": "Jam Club Venue",
                "time": "20:00",
                "event_type": "концерт",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 2

    def test_same_artist_at_same_venue_but_different_times_are_not_merged(self):
        base = {
            "date": "2026-01-15",
            "artist": "Артист А",
            "venue": "Jam Club",
            "source_city": "Симферополь",
        }
        events = [
            {**base, "source_url": "https://t.me/ch1/1", "time": "18:00"},
            {**base, "source_url": "https://t.me/ch2/1", "time": "21:00"},
        ]
        assert len(deduplicate_events(events)) == 2

    def test_same_post_same_date_different_artists_are_not_merged(self):
        base = {
            "source_url": "https://t.me/venue/weekly-poster",
            "date": "2026-08-21",
            "venue": "Jam Club",
            "source_city": "Симферополь",
        }
        events = [
            {**base, "artist": "Группа А", "time": "18:00"},
            {**base, "artist": "Группа Б", "time": "21:00"},
        ]
        assert len(deduplicate_events(events)) == 2

    def test_empty_list(self):
        assert deduplicate_events([]) == []

    def test_single_event(self):
        events = [
            {
                "source_url": "https://t.me/ch/1",
                "date": "2026-01-15",
                "artist": "X",
                "venue": "V",
                "event_type": "концерт",
                "description": "desc",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 1
        assert result[0]["artist"] == "X"

    def test_festival_partial_artists_merge(self):
        events = [
            {
                "source_url": "https://t.me/ch1/1",
                "date": "2026-01-15",
                "artist": "Би-2, Сплин",
                "venue": "Фестиваль",
                "event_type": "фестиваль",
                "description": "desc1",
                "post_date": "2026-01-10",
            },
            {
                "source_url": "https://t.me/ch2/1",
                "date": "2026-01-15",
                "artist": "Сплин, Земфира",
                "venue": "Фестиваль",
                "event_type": "фестиваль",
                "description": "desc2",
                "post_date": "2026-01-10",
            },
        ]
        result = deduplicate_events(events)
        assert len(result) == 1
        merged_artist = result[0]["artist"]
        assert "Би-2" in merged_artist
        assert "Сплин" in merged_artist
        assert "Земфира" in merged_artist


class TestArtistPartsExtendedJoins:
    def test_feat_dot(self):
        assert _artist_parts("Pasha Rhino feat. DJ Sasha") == ["Pasha Rhino", "DJ Sasha"]

    def test_feat_no_dot(self):
        assert _artist_parts("Pasha Rhino feat DJ Sasha") == ["Pasha Rhino", "DJ Sasha"]

    def test_ft_dot(self):
        assert _artist_parts("Иван Иванов ft. Пётр Петров") == ["Иван Иванов", "Пётр Петров"]

    def test_pri_uchastii(self):
        assert _artist_parts("Группа А при участии Группы Б") == ["Группа А", "Группы Б"]

    def test_s_uchastiem(self):
        assert _artist_parts("Соло с участием хора") == ["Соло", "хора"]

    def test_existing_i_join_still_works(self):
        assert _artist_parts("Ирина и Александр Круг") == ["Ирина", "Александр Круг"]


class TestArtistSetTranslit:
    def test_latin_cyrillic_variants_intersect(self):
        latin = _artist_set({"artist": "SHAMAN"})
        cyrillic = _artist_set({"artist": "ШАМАН"})
        assert latin & cyrillic

    def test_distinct_artists_do_not_intersect(self):
        a = _artist_set({"artist": "Би-2"})
        b = _artist_set({"artist": "Сплин"})
        assert not (a & b)


class TestIsGenericArtist:
    def test_flagged_event_is_generic(self):
        assert is_generic_artist({"artist": "DJ-сет", "artist_is_generic": True})

    def test_recomputes_fallback_by_type(self):
        event = {
            "artist": "Музыкальное лото",
            "event_type": "концерт",
            "description": "Сегодня музыкальное лото для всех гостей",
        }
        assert is_generic_artist(event)

    def test_extracted_from_description_is_not_generic(self):
        # _extract_artist_from_description достаёт РЕАЛЬНОЕ имя из текста —
        # это не плейсхолдер, даже если artist совпадает с извлечённым значением.
        event = {
            "artist": "Сплин",
            "description": "Выступление Сплин в клубе",
        }
        assert not is_generic_artist(event)

    def test_real_name_in_quotes_is_not_generic(self):
        # Регрессия: «Концерт «X»»-паттерн в _fallback_artist достаёт название
        # из кавычек — реальное имя (напр. «Скажите Джаз», настоящая джаз-группа)
        # не должно считаться generic только потому, что оно совпало с тем,
        # что вернул бы фолбэк для этого текста.
        event = {
            "artist": "Скажите Джаз",
            "event_type": "концерт",
            "description": "Концерт «Скажите Джаз» на летней веранде",
        }
        assert not is_generic_artist(event)

    def test_real_artist_is_not_generic(self):
        event = {"artist": "SHAMAN", "description": "Большой концерт на набережной"}
        assert not is_generic_artist(event)

    def test_empty_artist_is_not_generic(self):
        assert not is_generic_artist({"artist": None})

    def test_bare_festival_literal_is_generic(self):
        event = {"artist": "Фестиваль", "event_type": "фестиваль", "description": "Большой летний фестиваль"}
        assert is_generic_artist(event)


class TestSplitArtistField:
    def test_comma_inside_parens_not_split(self):
        assert _split_artist_field(
            "Дуэт «МысКрыма», МысКрыма (Дмитрий Ванх, Вета)"
        ) == ["Дуэт «МысКрыма»", " МысКрыма (Дмитрий Ванх, Вета)"]

    def test_comma_inside_guillemets_not_split(self):
        assert _split_artist_field("«Би-2, live», Сплин") == ["«Би-2, live»", " Сплин"]

    def test_plain_comma_list_still_splits(self):
        assert _split_artist_field("Би-2, Сплин, Земфира") == ["Би-2", " Сплин", " Земфира"]

    def test_no_comma(self):
        assert _split_artist_field("Би-2") == ["Би-2"]

    def test_empty(self):
        assert _split_artist_field("") == [""]


def test_curated_venue_alias_requires_same_city_lineup_and_session(monkeypatch):
    from parser import _events_are_duplicates
    import sys

    first = dict(date="2027-01-04", time="17:00", artist="Джедже, Anjelina, Мали",
                 venue="Центр культуры и искусства", source_city="Севастополь")
    other = dict(first, venue="Севастопольский ЦКиИ")
    assert _events_are_duplicates(first, other)
    assert _events_are_duplicates(other, first)
    for change in (dict(time="19:00"), dict(time=None), dict(source_city="Ялта"),
                   dict(source_city="Крым"), dict(source_city=None), dict(artist="Джедже"),
                   dict(venue="Севастопольский ЦКиИ, филиал 2")):
        assert not _events_are_duplicates(first, dict(other, **change))
    assert not _events_are_duplicates(dict(first, source_city="Ялта"), dict(other, source_city="Ялта"))
    monkeypatch.setitem(sys.modules, "build_venues", None)
    assert not _events_are_duplicates(first, other)


def test_merged_session_can_be_limited_to_one_time(monkeypatch):
    import parser

    event = dict(date="2027-01-04", time="17:00", artist="Трио", source_url="https://example.org/program")
    rule = dict(target="keep", url=event["source_url"], date=event["date"],
                time=event["time"], artist=event["artist"])
    monkeypatch.setattr(parser, "MERGED_SESSIONS", [rule])
    assert parser._merged_session(event)
    assert not parser._merged_session(dict(event, id="keep"))
    assert not parser._merged_session(dict(event, time="20:00"))
    rule.pop("time")
    assert parser._merged_session(dict(event, time="20:00"))


def test_explicit_missing_time_rule_is_not_a_wildcard(monkeypatch):
    import parser
    row=dict(date='2026-12-25',time=None,artist='Трио',source_url='https://example.test/weekly')
    rule=dict(target='keep',url=row['source_url'],date=row['date'],artist=row['artist'],time=None)
    monkeypatch.setattr(parser,'MERGED_SESSIONS',[rule])
    assert parser._merged_session(row)
    assert not parser._merged_session({**row,'time':'22:00'})
    assert not parser._merged_session({**row,'id':'keep'})


@pytest.mark.parametrize('old,target',[('a7d2ce06','182c7ffd'),('4c36f870','4c9b5b4e')])
def test_confirmed_jazz_merges_survive_reparse_and_keep_other_sessions(old,target):
    import json
    from copy import deepcopy
    from pathlib import Path
    import parser
    data=json.loads((Path(parser.__file__).parent/'events.json').read_text())
    canonical=deepcopy(next(e for e in data if e['id']==target))
    rule=next(r for r in parser.MERGED_SESSIONS if r['old']==old)
    assert None in rule['times'] and canonical['time'] in rule['times']
    reborn=dict(id=old,date=rule['date'],time=None,artist=rule['artist'],source_url=rule['url'],venue=canonical['venue'],source_city=canonical['source_city'])
    known={**reborn,'time':canonical['time']}
    late={**reborn,'id':'feed0001','time':'22:45'}
    next_day={**reborn,'id':'feed0002','date':'2027-01-15','time':None}
    rows=parser.deduplicate_events([deepcopy(canonical),reborn,known,late,next_day])
    assert len(rows)==3
    assert {row['id'] for row in rows}=={target,'feed0001','feed0002'}
    kept=next(row for row in rows if row['id']==target)
    for key in ['date','time','artist','source_city','venue','price','description','source_url','ticket_url','image','editorial_fields']:
        assert kept.get(key)==canonical.get(key)
    assert old in kept['merged_ids'] and rule['url'] in kept['additional_sources']


def test_program_word_order_dedup_respects_session_and_venue():
    from parser import _events_are_duplicates

    first = {
        "artist": "Аура Шоу. Новогодняя сказка. Оркестр при свечах",
        "date": "2027-01-05", "time": "18:00", "source_city": "Севастополь",
        "source_url": "https://example.com/1", "venue": "Центр культуры и искусства",
    }
    second = {
        **first, "artist": "Оркестр при свечах. Аура шоу. Новогодняя сказка",
        "source_url": "https://example.com/2", "venue": "Севастопольский ЦКиИ",
    }
    assert _events_are_duplicates(first, second)
    assert not _events_are_duplicates(first, dict(second, time="16:30"))
    assert not _events_are_duplicates(first, dict(second, venue="Клуб ДЕПО"))
