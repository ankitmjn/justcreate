import json
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from replylane.meta import MetaClient, MetaError
from replylane.store import Store
from test_meta import response


def history(store, now, *, count=30, peak=90, proven=True):
    usage = json.dumps({'app': {'total_time': peak, 'call_count': 16}})
    for i in range(count):
        at = now - 1800 + i * 1800 / count
        store.execute('''INSERT INTO meta_requests(started_at,completed_at,endpoint,method,
            sending,duration_ms,status_code,usage) VALUES (?,?,'messages','POST',1,3000,200,?)''',
            (at-3, at, usage))
    store.execute('''INSERT INTO meta_requests(started_at,completed_at,endpoint,method,
        sending,duration_ms,status_code,usage) VALUES (?,?,'messages','POST',1,100,403,?)''',
        (now-1.1, now-1, usage))
    store.set_setting('meta_usage', {'app': {'total_time': peak, 'observed_at': now-1}})
    if proven:
        store.set_setting('last_meta_limit', {'code': 4, 'scope': 'app', 'until': now-10})


def test_measured_pacing_preserves_queued_jobs_and_resumes_without_sleeping(live, monkeypatch):
    clock = [time.time()]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    history(store, clock[0])
    event = ingest(live)
    pause = rate_limits.active(store)
    assert pause['pacing'] and pause['interval_seconds'] == 144
    assert not engine.process_one()
    assert store.one('SELECT status,attempts FROM events WHERE id=?', (event['id'],)) == {'status':'queued','attempts':0}
    assert not meta.sends
    assert not rate_limits.active(store, 'comments')
    assert not rate_limits.active(store, 'public replies')
    assert rate_limits.active(Store(store.path))['until'] == pause['until']
    clock[0] = pause['until'] + 1
    assert engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'accepted'


def test_provider_deadline_cannot_be_shortened_by_pacing(live):
    store = live.extensions['store'];now=time.time()
    history(store, now)
    deadline = now + 3600
    store.set_setting('meta_quota_pauses', {'app':{'until':deadline,'scope':'app','code':4}})
    assert rate_limits.active(store)['until'] == deadline
    with pytest.raises(MetaError) as deferred:
        live.extensions['meta'].check_cooldown()
    assert live.extensions['engine'].defer_limit(deferred.value) == deadline
    assert store.get_setting('meta_quota_pauses')['app']['until'] == deadline


@pytest.mark.parametrize('change', ['no_rejection','sparse','stale','low_usage','business_route'])
def test_pacing_requires_relevant_current_evidence(live, change):
    store=live.extensions['store'];now=time.time()
    history(store, now-3601 if change == 'stale' else now,
            count=4 if change == 'sparse' else 30,
            peak=40 if change == 'low_usage' else 90, proven=change != 'no_rejection')
    if change == 'business_route':
        store.set_setting('meta_quota_routes', {'messages':['business']})
    assert rate_limits.message_pacing(store) is None


def test_same_app_workspaces_share_pacing_and_rejections_without_sharing_business_quota(live,tmp_path):
    store=live.extensions['store'];config=live.extensions['settings'];now=time.time()
    peer=Store(tmp_path/'peer.sqlite3');other=Store(tmp_path/'other.sqlite3')
    registry=rate_limits.AppQuotaRegistry()
    registry.register(store,config)
    registry.register(peer,replace(config,data_dir=tmp_path/'peer'))
    registry.register(other,replace(config,meta_app_id='unrelated'))
    history(store,now)
    assert rate_limits.active(peer)['pacing']
    assert rate_limits.active(other) is None
    assert rate_limits.message_lock(store,'messages') is rate_limits.message_lock(peer,'messages')
    deadline=now+600
    store.set_setting('meta_quota_pauses',{'app':{'until':deadline,'scope':'app','code':4},
                                         'business':{'until':deadline,'scope':'business'}})
    assert rate_limits.active(peer)['until']==deadline
    assert not rate_limits.active(peer,'comments')
    meta=MetaClient(replace(config));meta.rate_store=peer;meta.http.request=Mock()
    with pytest.raises(MetaError):meta.send('account','comment','approved reply','token',immediate=True)
    meta.http.request.assert_not_called()


def test_comment_recovery_continues_while_dm_queue_is_throttled(live):
    engine,store,meta=(live.extensions[k] for k in ('engine','store','meta'))
    event=ingest(live);now=time.time()
    store.set_setting('meta_quota_pauses',{'app':{'until':now+900,'scope':'app','code':4}})
    meta.comments=Mock(return_value={'data':[{'id':'missed','timestamp':now,
        'from':{'id':'another','username':'another'},'text':'link'}]})
    engine.reconcile()
    meta.comments.assert_called_once()
    assert store.one("SELECT status FROM events WHERE comment_id='missed'")['status']=='queued'
    assert store.one('SELECT attempts FROM events WHERE id=?',(event['id'],))['attempts']==0
    assert store.get_setting('last_reconcile_at')>=now
    assert not meta.sends


@pytest.mark.parametrize('callback', ['https://old.example/webhooks/instagram',None])
def test_subscribed_fields_do_not_hide_a_broken_callback(live,callback):
    engine,meta,store=(live.extensions[k] for k in ('engine','meta','store'))
    meta.http.request=Mock(return_value=response({'data':[{'object':'instagram','active':True,
        'callback_url':callback,'fields':[{'name':n} for n in ['comments','messages','messaging_postbacks']]}]}))
    meta.follow_app_ready=lambda:MetaClient.follow_app_ready(meta)
    engine.check_connection()
    assert store.get_setting('follow_app_ready') is False
    assert 'webhook address' in store.get_setting('health_warning')


def test_verified_callback_is_ready(live):
    meta=live.extensions['meta']
    meta.http.request=Mock(return_value=response({'data':[{'object':'instagram','active':True,
        'callback_url':meta.config.base_url+'/webhooks/instagram',
        'fields':[{'name':n} for n in ['comments','messages','messaging_postbacks']]}]}))
    assert MetaClient.follow_app_ready(meta)
