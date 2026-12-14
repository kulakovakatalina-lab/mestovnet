from generate_pages import write_event_redirects, cleanup_unpublished_event_pages
from parser import deduplicate_events


def test_new_year_duplicate_cannot_return_or_replace_updated_terms(tmp_path):
    current = dict(id="0c6fc9b2", date="2026-12-31", source_url="https://vk.com/wall-233167471_1150")
    for date in ("2027-01-01", "2026-12-31"):
        old = dict(date=date, source_url="https://vk.ru/wall-233167471_1000/", price="старый тариф")
        assert deduplicate_events([old, current]) == [current]
    ids = {current["id"]}
    write_event_redirects(tmp_path, ids)
    cleanup_unpublished_event_pages(tmp_path, ids)
    page = tmp_path / "9dd6645a"
    assert 'content="0;url=/event/0c6fc9b2"' in page.read_text()
    write_event_redirects(tmp_path, set())
    assert not page.exists()


def test_merging_one_concert_preserves_other_weekly_slots():
    post = "https://t.me/rocknroll_82/1272"
    wrong = dict(source_url=post, date="2026-12-13", artist="Группа «САБ»")
    singer = dict(wrong, artist="Евгений Громов")
    other_day = dict(wrong, date="2026-12-12")
    assert deduplicate_events([wrong, singer, other_day]) == [singer, other_day]


def test_corrected_source_can_be_shared_with_a_retired_card():
    event = dict(id="1a41305e", date="2026-12-13", artist="Гоша Солнцев, Анна Степанова",
                 source_url="https://t.me/crimea_event/5718")
    assert deduplicate_events([event, dict(event, id="b5440607")]) == [event]


def test_archived_silver_age_wrong_month_cannot_return():
    current = dict(id="196a1c6e", date="2026-09-05", artist="Серебряный век",
                   source_url="https://t.me/artcafesnezhinka/1991")
    wrong_month = dict(id="f4cad0ef", date="2026-08-05", artist="Снежинки",
                       source_url="https://t.me/afisha_payberry/1623")
    duplicate = dict(wrong_month, id="09a6f1c9", date="2026-09-05", artist="Серебряный век")
    assert deduplicate_events([wrong_month, duplicate, current]) == [current]


def test_archived_nauchny_merge_keeps_other_dates_in_weekly_post():
    current = dict(id="b9c1c3d4", date="2026-11-01", artist="ENWAY, джаз-трио «А3»",
                   source_url="https://vk.com/wall-214055536_2430")
    for url in ("https://vk.com/wall-214055536_2413", "https://t.me/sevastopol_jazz/1329"):
        duplicate = dict(id="5e3be212", date="2026-11-01", artist="Энвер Каримов", source_url=url)
        other = dict(duplicate, id="other", date="2026-10-27")
        assert deduplicate_events([duplicate, other, current]) == [other, current]


def test_archived_paranormal_duplicate_redirect_survives_cleanup(tmp_path):
    current = dict(id="e1411024", date="2026-10-02", artist="Paranormal Jazz Trio",
                   source_url="https://t.me/artcafesnezhinka/2034")
    duplicate = dict(current, id="7940ff36", source_url="https://vk.com/wall-221587243_2489")
    assert deduplicate_events([duplicate, current]) == [current]
    published = {"e1411024", "196a1c6e", "b9c1c3d4"}
    write_event_redirects(tmp_path, published)
    cleanup_unpublished_event_pages(tmp_path, published)
    for old, target in {"7940ff36": "e1411024", "f4cad0ef": "196a1c6e",
                        "09a6f1c9": "196a1c6e", "5e3be212": "b9c1c3d4"}.items():
        assert f'content="0;url=/event/{target}"' in (tmp_path / old).read_text()


def test_control_run_duplicates_do_not_return_and_old_archive_url_redirects(tmp_path):
    pairs = [
        ({"id": "d3082b62", "date": "2026-12-18", "artist": "Оркестр «Атмосфера»", "source_url": "https://afisha.yandex.ru/simferopol/concert/atmosfera-shou-estetika-zhivoi-muzyki"},
         {"id": "5b62f6cb", "date": "2026-12-18", "artist": "«Атмосфера»: великие хиты столетий. Оркестр в сиянии свечей", "source_url": "https://sim.afishagoroda.ru/events/atmosfera-velikie-hity-stoletij-orkestr-v-siyanii-svechej-2026"}),
        ({"id": "3d50442e", "date": "2027-02-19", "artist": "АнимациЯ", "source_url": "https://afisha.yandex.ru/sevastopol/concert/animatsiya-elektrichestvo-tour"},
         {"id": "d0d52f36", "date": "2027-02-19", "artist": "группа «АнимациЯ», Костя Кулясов", "source_url": "https://sev.afishagoroda.ru/events/animaciia"}),
    ]
    for current, duplicate in pairs:
        assert deduplicate_events([duplicate, current]) == [current]
    write_event_redirects(tmp_path, {"b9c1c3d4"})
    cleanup_unpublished_event_pages(tmp_path, {"b9c1c3d4"})
    assert 'content="0;url=/event/b9c1c3d4"' in (tmp_path / '0e3c71f6').read_text()


def test_boombox_transliteration_does_not_create_second_concert():
    from parser import _events_same_physical_event
    first = dict(date='2027-02-19', time='20:00', artist='АнимациЯ',
                 venue='Boombox', source_city='Севастополь')
    second = dict(first, venue='Бар «Бумбокс»')
    assert _events_same_physical_event(first, second)
    assert not _events_same_physical_event(first, dict(second, date='2027-02-20'))
