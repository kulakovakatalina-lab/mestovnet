"""Editorial operation contract and repeated collection against real parser code."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import uuid

import pytest
from event_edits import snapshot, revision, apply_decisions, apply_overrides
from parser import deduplicate_events, _preserve_editorial_fields


def event(**extra):
    return dict(id='12345678', artist='Квартет', date='2026-12-26', time='19:00',
                venue='Клуб', source_city='Севастополь', price='500 ₽',
                description='Концерт квартета', source_url='https://t.me/artist/1', **extra)


def decision(row, changes, **edit_extra):
    return dict(event_id=row['id'], source_url=row['source_url'], status='approved',
                decided_at='2026-12-17T20:00:00Z', edit=dict(operation_id=str(uuid.uuid4()),
                base_revision=revision(row), before=snapshot(row), changes=changes, **edit_extra))


def apply(row, changes):
    out, ledger, result = apply_decisions([row], [decision(row, changes)], {'version':1,'operations':[]})
    assert result[0]['status'] == 'applied', result
    return out[0], ledger


def test_multiple_fields_and_replay_are_one_immutable_operation():
    original = event(); request = decision(original, {'date':'2026-12-27','price':'Бесплатно','title':'Зимний джаз'})
    ledger = {'version':1,'operations':[]}
    rows, saved, results = apply_decisions([original], [request], ledger)
    assert original == event() and ledger['operations'] == []
    assert rows[0]['id'] == original['id'] and rows[0]['artist'] == original['artist']
    assert saved['operations'][0]['before'] == snapshot(original)
    assert saved['operations'][0]['after']['price'] == 'Бесплатно'
    assert results[0]['revision'] == revision(rows[0])
    again, same, replay = apply_decisions(rows, [request], saved)
    assert (again, same) == (rows, saved) and replay == results


@pytest.mark.parametrize('bad', [{'date':'2026-02-30'}, {'time':'24:00'}, {'price':''},
                                {'source_url':'https://user:password@example.org/post'},
                                {'source_url':'javascript:alert(1)'}, {'source_url':None}, {'ticket_url':'https://example.test/ticket'}, {'unknown':'value'},
                                {'source_city':'Ялта'}, {'description':None}, {'artist':'SHAMAN'}])
def test_invalid_changes_never_touch_event_or_ledger(bad):
    original = event(); old = deepcopy(original); ledger = {'version':1,'operations':[]}
    rows, after, results = apply_decisions([original], [decision(original, bad)], ledger,
                                        cities=[{'name':'Севастополь','slug':'sevastopol'}])
    assert rows == [old] and after == ledger and results[0]['status'] == 'rejected'


def test_stale_source_or_version_and_operation_reuse_are_rejected():
    original = event(); req = decision(original, {'price':'700 ₽'})
    fresh = {**original,'price':'600 ₽'}
    assert apply_decisions([fresh],[req],{'version':1,'operations':[]})[2][0]['status']=='rejected'
    rows, saved, _ = apply_decisions([original],[req],{'version':1,'operations':[]})
    malicious = deepcopy(req); malicious['edit']['changes']['price']='800 ₽'
    assert apply_decisions(rows,[malicious],saved)[2][0]['status']=='rejected'
    req['source_url']='https://evil.test'
    assert apply_decisions([original],[req],{'version':1,'operations':[]})[2][0]['status']=='rejected'


def test_edited_session_survives_reparse_without_changing_another_show():
    original = event()
    edited, ledger = apply(original, {'date':'2026-12-27','time':'20:00','artist':'Новый квартет',
                                      'price':None,'title':'Зимний концерт'})
    fresh = {k:v for k,v in original.items() if k != 'id'}
    other = {**fresh,'date':'2026-12-28'}  # Same weekly source, a different show.
    raw = apply_overrides([deepcopy(edited),fresh,other], ledger)
    merged = deduplicate_events(raw)
    assert len(merged)==2
    checked = next(row for row in merged if row.get('id')=='12345678')
    assert (checked['date'],checked['time'],checked['artist'])==('2026-12-27','20:00','Новый квартет')
    assert checked['price'] is None
    assert checked['title']=='Зимний концерт'
    assert next(row for row in merged if row['date']=='2026-12-28')['artist']=='Квартет'


def test_multiple_edits_keep_cumulative_fields_and_historical_identities():
    original = event()
    one, ledger = apply(original, {'date':'2026-12-27','price':None})
    rows, ledger, result = apply_decisions([one],[decision(one,{'artist':'Новое имя'})],ledger)
    assert result[0]['status']=='applied'
    for incoming in [deepcopy(original),deepcopy(one),deepcopy(rows[0])]:
        apply_overrides([incoming],ledger)
        assert (incoming['artist'],incoming['date'],incoming['price'])==('Новое имя','2026-12-27',None)
    incoming = deepcopy(original)
    apply_overrides([incoming],ledger,redirects={'12345678':'87654321'})
    assert incoming['id']=='87654321'


def test_null_and_new_fields_survive_parser_merge():
    before = event(); before.update(price=None,title='Программа',ticket_url=None,
                                    editorial_fields=['date','price','title','ticket_url'])
    result = dict(price='900 ₽', title='Old', ticket_url='https://example.test')
    _preserve_editorial_fields(result,[before])
    assert result['price'] is None and result['ticket_url'] is None
    assert result['title']=='Программа' and result['date']==before['date']


def test_python_and_javascript_revisions_match_for_unicode_and_null(tmp_path):
    node=shutil.which('node')
    if not node: pytest.skip('Node required')
    row = event(); row.update(title='Музыка 🎷\n«Зима»', price=None)
    js = "import {createHash} from 'node:crypto'; const row="+json.dumps(snapshot(row),ensure_ascii=False)+"; console.log(createHash('sha256').update(JSON.stringify(row)).digest('hex'));"
    path=tmp_path/'revision.mjs';path.write_text(js)
    actual=subprocess.check_output([node,str(path)],text=True).strip()
    assert actual==revision(row)


def test_invalid_fresh_identity_does_not_match_an_edited_session():
    original=event(); _,ledger=apply(original, {'price':None})
    incoming={**original,'id':None,'artist':['Квартет']}
    assert apply_overrides([deepcopy(incoming)],ledger)==[incoming]


def test_approval_is_rebased_only_for_exact_applied_edit():
    from event_edits import publication_decision
    from moderation_queue import event_fingerprint
    original=event(); request=decision(original, {'price':'700 ₽'})
    empty={'version':1,'operations':[]}
    assert publication_decision(request, original, [], 'old', empty)['status'] is None
    rows,ledger,_=apply_decisions([original],[request],empty)
    edited=rows[0]; issues=['нет постера']; fp=event_fingerprint(edited,issues)
    approved=publication_decision(request,edited,issues,fp,ledger)
    assert approved['status']=='approved' and approved['fingerprint']==fp
    assert approved['reasons']==issues
    assert publication_decision(request,{**edited,'time':'20:00'},issues,fp,ledger)['status'] is None
    tampered=deepcopy(request);tampered['edit']['changes']['price']='800 ₽'
    assert publication_decision(tampered,edited,issues,fp,ledger)['status'] is None


def test_title_fingerprint_preserves_legacy_cards_but_tracks_new_heading():
    from moderation_queue import event_fingerprint
    original=event(); fp=event_fingerprint(original,[])
    assert event_fingerprint({**original,'title':None},[])==fp
    assert event_fingerprint({**original,'title':'Новая программа'},[])!=fp


def test_source_change_is_explicit_audited_and_survives_old_and_new_sources():
    from event_edits import publication_decision
    from moderation_queue import event_fingerprint
    original=event(); original['ticket_url']='https://example.test/foreign-ticket'
    request=decision(original, {'source_url':'https://t.me/artist/2', 'price':None})
    rows,ledger,result=apply_decisions([original],[request],{'version':1,'operations':[]})
    edited=rows[0];op=ledger['operations'][0]
    assert result[0]['status']=='applied'
    assert edited['source_url']=='https://t.me/artist/2'
    assert edited['ticket_url']==original['ticket_url']
    assert op['before']['source_url']==original['source_url']
    assert op['after']['source_url']==edited['source_url']
    issues=['нет постера'];fp=event_fingerprint(edited,issues)
    assert publication_decision(request,edited,issues,fp,ledger)['status']=='approved'
    external={**edited,'source_url':'https://t.me/artist/999'}
    assert publication_decision(request,external,issues,fp,ledger)['status'] is None
    for url in [original['source_url'],edited['source_url']]:
        fresh={**original,'source_url':url};fresh.pop('id')
        other={**fresh,'date':'2026-12-28'};before_other=deepcopy(other)
        restored=apply_overrides([fresh,other],ledger)
        assert restored[0]['source_url']==edited['source_url']
        assert restored[0]['id']==original['id'] and restored[0]['price'] is None
        assert restored[1]==before_other and restored[1]['source_url']==url
    fresh={**original,'id':'99887766'}
    restored=apply_overrides([edited,fresh],ledger)
    merged=deduplicate_events(restored)
    assert len(merged)==1 and merged[0]['source_url']==edited['source_url']
    # A previous draft cannot treat a later external source replacement as its own change.
    assert apply_decisions([external],[request],{'version':1,'operations':[]})[2][0]['status']=='rejected'
    assert apply_decisions(rows,[request],ledger)[2]==result


def test_new_source_and_later_edits_restore_all_historical_urls():
    original=event(); edited,ledger=apply(original,{'source_url':'https://t.me/artist/2'})
    request=decision(edited,{'source_url':'https://t.me/artist/3','title':'Зимний джаз'})
    rows,ledger,result=apply_decisions([edited],[request],ledger)
    assert result[0]['status']=='applied'
    for url in ['https://t.me/artist/1','https://t.me/artist/2','https://t.me/artist/3']:
        incoming={**original,'source_url':url};incoming.pop('id')
        apply_overrides([incoming],ledger)
        assert incoming['source_url']=='https://t.me/artist/3' and incoming['title']=='Зимний джаз'
        assert incoming['id']==original['id']


@pytest.mark.parametrize('changes', [{'price':'700 ₽'}, {'source_url':'https://t.me/artist/2'}])
def test_existing_crlf_description_allows_other_edits_without_normalization(changes):
    original=event();original['description']='Первая строка\r\nВторая строка\nТретья 🎷\r\n'
    expected=original['description'].encode('utf-8');before_revision=revision(original)
    rows,ledger,result=apply_decisions([original],[decision(original,changes)],{'version':1,'operations':[]})
    assert result[0]['status']=='applied'
    assert rows[0]['description'].encode('utf-8')==expected
    assert ledger['operations'][0]['before']['description'].encode('utf-8')==expected
    assert ledger['operations'][0]['after']['description'].encode('utf-8')==expected
    assert ledger['operations'][0]['base_revision']==before_revision
    assert snapshot(original)['description'].encode('utf-8')==expected
    assert revision(original)==before_revision
    assert revision({**original,'description':original['description'].replace('\r\n','\n')})!=before_revision


@pytest.mark.parametrize('description', ['Строка\r\nДругая','Строка\nДругая'])
def test_description_line_endings_are_valid_without_mutation(description):
    original=event();edited,ledger=apply(original,{'description':description})
    assert edited['description']==description
    assert ledger['operations'][0]['after']['description']==description


@pytest.mark.parametrize('control', ['\r','\t','\x00','\x0b','\x0c','\x1f','\x7f'])
def test_description_lone_cr_and_other_controls_remain_rejected(control):
    original=event();request=decision(original,{'description':'До'+control+'После'})
    rows,ledger,result=apply_decisions([original],[request],{'version':1,'operations':[]})
    assert result[0]['status']=='rejected' and rows==[original] and ledger['operations']==[]
