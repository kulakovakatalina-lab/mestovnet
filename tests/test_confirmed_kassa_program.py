"""A manually confirmed concert keeps its real performer and is not imported twice."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import fetch_kassa24 as source
import parser
from moderation_queue import reasons


def test_confirmed_program_matches_catalogue_after_title_performer_separation(monkeypatch):
    row=next(e for e in json.loads((Path(__file__).resolve().parents[1]/'events.json').read_text()) if e['id']=='1ca24134')
    assert row['title']=='Время чудес' and 'Камерата Крыма' in row['artist']
    assert row['price']=='700-1500 ₽' and not row['needs_review']
    assert not row.get('editorial_review') and not reasons(row)
    fresh={**deepcopy(row),'artist':'Время чудес','description':'Предновогодний вечер камерного оркестра филармонии'}
    fresh.pop('title');fresh.pop('editorial_fields')
    venue_match=lambda a,b: parser._venue_match(a['venue'],b['venue'])
    assert source._match_session(fresh,[row],parser._events_are_duplicates,venue_match)==[row]
    card={'url':row['source_url'],'dates':'27 дек. 2026','price':'700-1500 ₽','city':'Севастополь','title':'Время чудес'}
    monkeypatch.setattr(source,'_catalog_rows',lambda fetch:[card])
    monkeypatch.setattr(source,'_detail_events',lambda *args:[deepcopy(fresh)])
    before=deepcopy(row);out=[]
    source.process_kassa24([row],out,{},same_event=parser._events_are_duplicates,same_venue=venue_match,
        now=datetime(2026,12,20,12,tzinfo=source.MOSCOW),fetch_catalog=lambda *a:None,fetch_detail=lambda url:'stub')
    assert not out and row==before
