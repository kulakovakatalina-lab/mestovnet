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
