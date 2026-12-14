from parser import apply_source_corrections


def test_august_monthly_programme_does_not_mix_other_musicians():
    event = {"source_url": "https://t.me/rocknroll_92/7052", "date": "2026-08-07",
             "artist": "Максим Шеремет, Дуэт (Дмитрий Ванх", "source_city": "Симферополь"}
    apply_source_corrections(event)
    assert event["artist"] == "Максим Шеремет"
    assert event["venue"] == "Рок-н-рольщики (Севастополь)"
    other = {**event, "date": "2026-08-09", "artist": "Кавер-бенд"}
    apply_source_corrections(other)
    assert other["artist"] == "Кавер-бенд"


def test_pankratova_surname_does_not_create_punk_genre():
    from parser import detect_genre
    assert detect_genre({"artist": "Ольга Панкратова"}) is None
    assert detect_genre({"artist": "Ольга Панкратова, Максим Перов",
                         "description": "Авторские песни и новогодние хиты"}) == "авторская"
    for description in ("панк-рок концерт", "punk rock concert", "punkrock", "постпанк"):
        assert detect_genre({"description": description}) == "панк-рок"


def test_verified_january_orchestra_survives_generic_aggregator_update(events):
    from parser import _merge_group
    from copy import deepcopy
    current = deepcopy(next(e for e in events if e['id'] == '474a2926'))
    incoming = dict(date=current['date'], venue=current['venue'],
                    artist="Через музыку к свету", genre="поп",
                    description="Концерт в Чистых прудах",
                    source_url=current['source_url'], source_channel="yandex_afisha")
    merged = _merge_group([current, incoming])
    assert merged['artist'] == 'Крымский камерный оркестр «Новая гармония»'
    assert merged['genre'] == 'классика'
    assert 'Дениса Карлова' in merged['description']
