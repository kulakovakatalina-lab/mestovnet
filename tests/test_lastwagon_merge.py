from copy import deepcopy
import json
from pathlib import Path
from parser import deduplicate_events
from generate_pages import write_event_redirects, cleanup_unpublished_event_pages
ROOT=Path(__file__).resolve().parents[1]

def pair():
    current=next(e for e in json.loads((ROOT/'events.json').read_text()) if e['id']=='307d44d4')
    old=dict(id='22e45ef0',date='2027-01-02',time='21:30',artist='дуэт «Последний вагон»',venue='Рок-н-рольщики (Симферополь)',source_city='Симферополь',source_url='https://t.me/rocknroll_82/1440')
    return old,current

def test_lastwagon_weekly_announcement_does_not_restore_old_time_or_duplicate():
    old,current=pair()
    for value in [None,'21:00','21:30']:
        candidate=dict(old,id='reparsed-weekly-slot',time=value)
        assert deduplicate_events([candidate,deepcopy(current)])==[current]
        assert deduplicate_events([deepcopy(current),candidate])==[current]
    assert current['time']=='21:00' and '22e45ef0' in current['merged_ids']

def test_lastwagon_rule_preserves_other_weekly_events_and_known_slots():
    old,current=pair()
    other_day=dict(old,id='other-day',date='2027-01-03')
    other_artist=dict(old,id='other-artist',artist='Алексей Гаркуша')
    other_time=dict(old,id='other-slot',time='18:00')
    assert deduplicate_events([other_day,other_artist,other_time,current])==[other_day,other_artist,other_time,current]

def test_lastwagon_old_public_url_remains_redirect_after_cleanup(tmp_path):
    write_event_redirects(tmp_path,{'307d44d4'})
    cleanup_unpublished_event_pages(tmp_path,{'307d44d4'})
    assert 'content="0;url=/event/307d44d4"' in (tmp_path/'22e45ef0').read_text()
