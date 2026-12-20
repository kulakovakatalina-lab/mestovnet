"""A confirmed description lock does not freeze unrelated genuine source updates."""
from copy import deepcopy
from pathlib import Path
import json
from datetime import date

from parser import deduplicate_events, reconcile_source_updates
from moderation_queue import reasons

VERIFIED_DESCRIPTION='Концерт солистов камерного оркестра «Новая гармония».'
VERIFIED_SOURCE='https://sim.afishagoroda.ru/events/koncert-kosmos-v-muzyke-nauchnyj-2026'
FALLBACK='Космос в музыке — концерт в Астрофизическая обсерватория РАН (Научный), Симферополь.'


def records():
    row=next(e for e in json.loads((Path(__file__).resolve().parents[1]/'events.json').read_text()) if e['id']=='481da8da')
    locked=deepcopy(row);locked['description']=VERIFIED_DESCRIPTION
    locked.setdefault('field_sources',{})['description']=VERIFIED_SOURCE
    locked['editorial_fields']=list(dict.fromkeys([*locked.get('editorial_fields',[]),'description']))
    fresh=deepcopy(row);fresh['description']=FALLBACK
    fresh['source_fetched_at']='2026-12-21T02:19:49+00:00'
    fresh.pop('editorial_fields',None)
    fresh.setdefault('field_sources',{})['description']=fresh['source_url']
    return locked,fresh


def assert_description(row):
    assert row['description']==VERIFIED_DESCRIPTION
    assert row['field_sources']['description']==VERIFIED_SOURCE
    assert 'description' in row['editorial_fields']
    assert 'город в описании не совпадает с карточкой' not in reasons(row)


def test_description_survives_fresh_yandex_dedup_without_reverting_other_facts():
    locked,fresh=records();merged=deduplicate_events([deepcopy(locked),fresh])
    assert len(merged)==1;result=merged[0];assert_description(result)
    for key in ['date','time','source_url','venue','price','source_city']:
        assert result[key]==locked[key]


def test_description_survives_same_source_reconcile_and_real_date_time_price_change():
    locked,fresh=records()
    fresh.update(date='2027-01-05',time='18:15',price='от 2000 ₽')
    existing,new=reconcile_source_updates([locked],[fresh],{fresh['source_url']:{'cancelled':False}},today=date(2026,12,20).isoformat())
    assert not new and len(existing)==1;result=existing[0];assert_description(result)
    assert result['id']=='481da8da'
    assert (result['date'],result['time'],result['price'])==('2027-01-05','18:15','от 2000 ₽')
    assert result['source_url']==fresh['source_url'] and result['venue']==fresh['venue']
    assert result['auto_updated'] and 'description' not in result['auto_updated_fields']


def test_description_lock_does_not_ignore_explicit_cancellation():
    locked,fresh=records()
    existing,new=reconcile_source_updates([locked],[fresh],{fresh['source_url']:{'cancelled':True}},today='2026-12-20')
    assert len(existing)==1 and not new;result=existing[0];assert_description(result)
    assert result['cancelled'] and result['source_status']=='cancelled'
