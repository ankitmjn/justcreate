import json
import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from replylane.meta import MetaError
from replylane.store import Store
from test_meta import response


def exhausted(headers=None):
    return response({'error':{'code':4}}, 403,
                    {'X-App-Usage':'{"call_count":17,"total_time":102}', **(headers or {})})


def test_real_app_rejection_pauses_messages_but_allows_business_reads(live, monkeypatch):
    now = time.time();monkeypatch.setattr(time, 'time', lambda:now)
    meta,store=(live.extensions[k] for k in ('meta','store'))
    meta.http.request=Mock(side_effect=[exhausted(), response({'timestamp':now}, headers={
        'X-Business-Use-Case-Usage':'{"a":[{"total_time":1}]}'})])
    with pytest.raises(MetaError) as rejected:
        meta.request('POST','account/messages','token',sending=True,immediate=True)
    assert rejected.value.provider_scope == 'app'
    assert rate_limits.active(store)['until'] == now+60
    assert meta.request('GET','comment','token',{'fields':'timestamp'},immediate=True)['timestamp'] == now
    assert meta.http.request.call_count == 2
    assert store.get_setting('meta_cooldown') is None
    restarted=Store(store.path)
    assert rate_limits.active(restarted)['code'] == 4
    assert not rate_limits.active(restarted,'public replies')


def test_repeated_rejections_back_off_without_repeating_blocked_requests(live, monkeypatch):
    clock=[time.time()];monkeypatch.setattr(time,'time',lambda:clock[0])
    meta,store,engine=(live.extensions[k] for k in ('meta','store','engine'))
    meta.http.request=Mock(side_effect=lambda *a,**kw:exhausted())
    for attempt,delay in enumerate((60,120,240,480,900,900),1):
        with pytest.raises(MetaError) as rejected:
            meta.request('POST','account/messages','token',sending=True,immediate=True)
        until=clock[0]+delay
        assert rate_limits.active(store)['until'] == until
        assert rate_limits.active(store)['failure_count'] == min(attempt,5)
        for _ in range(3):
            # The worker records the same rejection, then sees a local deferral.
            assert engine.defer_limit(rejected.value) == until
            with pytest.raises(MetaError) as blocked:
                meta.request('POST','account/messages','token',sending=True,immediate=True)
            assert engine.defer_limit(blocked.value) == until
        assert meta.http.request.call_count == attempt
        assert rate_limits.active(store)['failure_count'] == min(attempt,5)
        clock[0]=until+1


def test_success_resets_recovery_but_an_unrelated_read_does_not(live,monkeypatch):
    clock=[time.time()];monkeypatch.setattr(time,'time',lambda:clock[0])
    meta,store=(live.extensions[k] for k in ('meta','store'))
    meta.http.request=Mock(side_effect=[exhausted(),response({'timestamp':clock[0]}),
        exhausted(),response({'message_id':'confirmed'}),exhausted()])
    with pytest.raises(MetaError):meta.request('POST','account/messages','token',sending=True,immediate=True)
    meta.request('GET','comment','token',{'fields':'timestamp'},immediate=True)
    clock[0]+=61
    with pytest.raises(MetaError):meta.request('POST','account/messages','token',sending=True,immediate=True)
    assert rate_limits.active(store)['until'] == clock[0]+120
    clock[0]+=121
    assert meta.request('POST','account/messages','token',sending=True,immediate=True)['message_id']=='confirmed'
    with pytest.raises(MetaError):meta.request('POST','account/messages','token',sending=True,immediate=True)
    assert rate_limits.active(store)['until'] == clock[0]+60


def test_provider_retry_after_overrides_the_short_recovery_interval(live,monkeypatch):
    now=time.time();monkeypatch.setattr(time,'time',lambda:now)
    meta,store=(live.extensions[k] for k in ('meta','store'))
    meta.http.request=Mock(return_value=exhausted({'Retry-After':'7200'}))
    with pytest.raises(MetaError):meta.request('POST','account/messages','token',sending=True,immediate=True)
    assert rate_limits.active(store)['until'] == now+7200


def test_existing_shared_provider_deadline_is_preserved_on_upgrade(live):
    store=live.extensions['store'];until=time.time()+1800
    original={'code':4,'until':until,'endpoint':'messages'}
    store.set_setting('meta_cooldown',original)
    restarted=Store(store.path)
    assert rate_limits.active(restarted)==original
    assert rate_limits.active(restarted,'public replies')==original


def test_queue_deferral_preserves_attempts_and_opening_dependency(live,monkeypatch):
    now=time.time();monkeypatch.setattr(time,'time',lambda:now)
    meta,store,engine=(live.extensions[k] for k in ('meta','store','engine'))
    queued=ingest(live)
    meta.http.request=Mock(return_value=exhausted())
    with pytest.raises(MetaError):meta.request('POST','account/messages','token',sending=True,immediate=True)
    for _ in range(3):assert not engine.process_one()
    assert store.one('SELECT attempts,status FROM events WHERE id=?',(queued['id'],))=={'attempts':0,'status':'queued'}
    assert meta.http.request.call_count==1


def test_missing_or_conflicting_quota_evidence_retains_shared_policy(live):
    store=live.extensions['store']
    for code,headers in ((4,{}),(613,{'X-App-Usage':'{"total_time":102}'}),
            (4,{'X-App-Usage':'{"total_time":102}',
                'X-Business-Use-Case-Usage':'{"a":[{"total_time":1}]}' } )):
        scope,attempt,wait=rate_limits.rejection_recovery(store,code,headers)
        assert scope is None and wait==1800


def test_delivery_health_excludes_people_waiting_for_a_tap(live):
    store=live.extensions['store'];now=time.time()
    old=ingest(live);fresh=ingest(live,comment_id='other',sender='other')
    store.execute("UPDATE events SET status='waiting',flow_step='check',received_at=? WHERE id=?",(now-3600,old['id']))
    store.execute("UPDATE events SET flow_step='check',received_at=?,last_interaction_at=? WHERE id=?",(now-7200,now-10,fresh['id']))
    client=live.test_client()
    with client.session_transaction() as session:session['authenticated']=True
    backlog=client.get('/api/state').get_json()['health']['delivery_backlog']
    assert backlog=={'pending_dm_jobs':1,'oldest_pending_at':now-10}


def test_delivery_health_includes_pending_direct_message_requests(live):
    store=live.extensions['store'];now=time.time()
    store.execute("INSERT INTO dm_requests(id,account_id,sender_id,happened_at,text,status,next_attempt_at) VALUES ('request','live-account','person',?,'LINKS','retry',?)",(now-300,now+60))
    client=live.test_client()
    with client.session_transaction() as session:session['authenticated']=True
    assert client.get('/api/state').get_json()['health']['delivery_backlog']=={'pending_dm_jobs':1,'oldest_pending_at':now-300}


@pytest.mark.parametrize('code,trace,expected', [(4,'MetaTrace_1234','MetaTrace_1234'),
    (613,'MetaTrace_5678','MetaTrace_5678'), (4,'https://private.example/?token=secret',None)])
def test_rate_limit_evidence_keeps_bounded_trace_but_not_raw_error(live,code,trace,expected):
    meta,store=(live.extensions[k] for k in ('meta','store'))
    meta.http.request=Mock(return_value=response({'error':{'code':code,'fbtrace_id':trace,
        'message':'private token and message text'}},403,{'X-App-Usage':'{"total_time":102}'}))
    with pytest.raises(MetaError):meta.request('POST','private-account/messages','private-token',sending=True,immediate=True)
    saved=store.get_setting('last_meta_limit')
    assert saved.get('trace_id')==expected
    assert 'private' not in json.dumps(saved)
