import json
import httpx
import pytest
from event_edits import revision
from notify_event_edits import deliver
from tests.test_event_edits import event


def test_callback_is_based_on_live_revision_not_dispatch_success():
    row=event();sha='a'*40;calls=[]
    results=[{'event_id':row['id'],'operation_id':'operation','status':'applied','revision':revision(row)}]
    def handler(request):
        if request.url.path=='/deployment.json':return httpx.Response(200,json={'revision':sha})
        if request.url.path=='/events.json':return httpx.Response(200,json=[row])
        assert request.url.host=='worker.test'
        assert request.headers['Authorization']=='Bearer test-token'
        calls.append(json.loads(request.content));return httpx.Response(200,json={'ok':True})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        delivered=deliver(results,sha,'https://worker.test','test-token',client=client)
        assert delivered[0]['status']=='published'
        deliver(results,'b'*40,'https://worker.test','test-token',client=client)
        assert calls[-1]['status']=='rejected'
        deliver(results,sha,'https://worker.test','test-token',failed=True,client=client)
        assert calls[-1]['status']=='rejected'
    assert results[0]['status']=='applied'


def test_no_operations_make_no_external_requests():
    assert deliver([], '', '', '')==[]


def test_callback_failure_is_not_reported_as_success():
    row=event();result={'event_id':row['id'],'operation_id':'op','status':'applied','revision':revision(row)}
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(503))) as client:
        with pytest.raises(RuntimeError,match='HTTP 503'):
            deliver([result],'a'*40,'https://worker.test','test-token',failed=True,client=client)
