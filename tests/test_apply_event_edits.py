from copy import deepcopy
import json
from pathlib import Path

from apply_event_edits import run, verified_results
from event_edits import revision
from tests.test_event_edits import event, decision


def setup(root):
    row = event()
    data = {'events.json':[row], 'event_edits.json':{'version':1,'operations':[]},
            'cities.json':[{'name':'Севастополь','slug':'sevastopol'}],
            'venues.json':[{'name':'Клуб','city':'Севастополь','aliases':[]}]}
    for name,value in data.items():
        (root/name).write_text(json.dumps(value,ensure_ascii=False))
    return row


def test_executor_changes_only_requested_event_and_is_idempotent(tmp_path):
    original=setup(tmp_path); request=decision(original, {'price':'Бесплатно'})
    output=tmp_path/'results.json'
    result=run(tmp_path,[request],output)
    assert result[0]['status']=='applied'
    after=json.loads((tmp_path/'events.json').read_text())
    assert after[0]['price']=='Бесплатно' and after[0]['artist']==original['artist']
    assert len(json.loads((tmp_path/'event_edits.json').read_text())['operations'])==1
    assert run(tmp_path,[request],output)==result
    assert json.loads((tmp_path/'events.json').read_text())==after


def test_stale_operation_does_not_rewrite_data_or_ledger(tmp_path):
    row=setup(tmp_path);request=decision(row,{'price':'700 ₽'});request['edit']['base_revision']='stale'
    before={n:(tmp_path/n).read_bytes() for n in ['events.json','event_edits.json']}
    results=run(tmp_path,[request],tmp_path/'results.json')
    assert results[0]['status']=='rejected'
    assert all((tmp_path/n).read_bytes()==content for n,content in before.items())


def test_live_verification_requires_exact_release_revision_and_public_card():
    row=event(); operation={'operation_id':'op','event_id':row['id'],'status':'applied','revision':revision(row)}
    sha='a'*40
    assert verified_results([operation],[row],sha,sha)[0]['status']=='published'
    for records,actual in [([row],'b'*40),([],sha),([{**row,'price':'900 ₽'}],sha),
                           ([{**row,'needs_review':True}],sha),([{**row,'cancelled':True}],sha)]:
        assert verified_results([operation],records,actual,sha)[0]['status']=='rejected'
    assert verified_results([operation],[row],None,None)[0]['status']=='rejected'
    assert operation['status']=='applied'  # The workflow artifact remains immutable.


def test_offline_fallback_is_explicit_and_never_claims_new_operations(tmp_path, monkeypatch):
    import sys
    import pytest
    import moderation_queue
    import apply_event_edits
    setup(tmp_path)
    monkeypatch.setattr(moderation_queue,'load_decisions',lambda:None)
    monkeypatch.setattr(moderation_queue,'load_cached_decisions',lambda:[])
    args=['apply_event_edits.py','--root',str(tmp_path),'--results',str(tmp_path/'result.json')]
    monkeypatch.setattr(sys,'argv',args)
    with pytest.raises(SystemExit,match='Cannot read'):
        apply_event_edits.main()
    monkeypatch.setattr(sys,'argv',args+['--allow-offline'])
    apply_event_edits.main()
    assert json.loads((tmp_path/'result.json').read_text())==[]
