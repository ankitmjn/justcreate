import json
import time
from unittest.mock import Mock
from email.utils import formatdate

import pytest

from conftest import ingest
from test_meta import response
from test_earlier_comments import service, comment
from test_older_invites import setup as setup_invite, dm
from replylane import rate_limits
from replylane.meta import MetaError, MetaClient
from replylane.engine import Engine
from replylane.store import Store


def limit():
    return MetaError('Instagram limited requests (code 613). Waiting for a shared cooldown.', 'retry',
                     1800, rate_limited=True, provider_code=613, provider_subcode=1996, endpoint='messages')


@pytest.mark.parametrize('headers, minimum', [
    ({},1800), ({'Retry-After':'bad'},1800), ({'Retry-After':'nan'},1800),
    ({'Retry-After':'7200'},7200),
    ({'X-Business-Use-Case-Usage':json.dumps({'account':[{'estimated_time_to_regain_access':70}]})},4200),
])
def test_provider_delay_and_recovery_estimates_are_honored(headers, minimum):
    assert rate_limits.wait_seconds(headers)>=minimum


def test_http_date_retry_after_uses_request_time(monkeypatch):
    now = 2_000_000_000
    monkeypatch.setattr(rate_limits.time, 'time', lambda: now)
    assert rate_limits.wait_seconds({'Retry-After': formatdate(now + 7200, usegmt=True)}) == 7200


def test_rate_limit_cause_persists_without_private_provider_content(live):
    store,meta=(live.extensions[k] for k in ('store','meta'))
    meta.http.request=Mock(return_value=response({'error':{'code':613,'error_subcode':1996,'message':'secret-token and private message'}},400))
    with pytest.raises(MetaError) as exc:meta.request('POST','live-account/messages','private-token',sending=True)
    assert exc.value.rate_limited and exc.value.kind=='retry'
    record=store.get_setting('last_meta_limit')
    assert record['code']==613 and record['subcode']==1996 and record['endpoint']=='messages'
    assert record['until']>time.time()+1790
    assert 'secret-token' not in json.dumps(record) and 'private message' not in json.dumps(record)
    # A process restart keeps the pause and does not touch Meta again.
    restarted=MetaClient(live.extensions['settings']);restarted.rate_store=Store(store.path)
    restarted.http.request=Mock()
    with pytest.raises(MetaError):restarted.request('GET','a-comment','private-token')
    restarted.http.request.assert_not_called()
    assert store.get_setting('meta_cooldown')['until']==record['until']


def test_http_429_with_unreadable_body_still_pauses_requests(live):
    meta=live.extensions['meta'];r=response({},429,{'Retry-After':'3600'});r.json.side_effect=ValueError
    meta.http.request=Mock(return_value=r)
    with pytest.raises(MetaError) as exc:meta.request('POST','account/messages','token',sending=True)
    assert exc.value.rate_limited and exc.value.retry_after>=3600


def test_one_throttled_person_pauses_all_queues_without_exhausting_attempts(live):
    store,engine,meta=(live.extensions[k] for k in ('store','engine','meta'))
    first=ingest(live);second=ingest(live,comment_id='second',sender='other')
    store.execute('UPDATE events SET attempts=5 WHERE id=?',(first['id'],))
    meta.send_error=limit();meta.health=Mock();meta.comments=Mock()
    engine.process_one()
    event=store.one('SELECT * FROM events WHERE id=?',(first['id'],))
    assert event['status']=='retry' and event['attempts']==5
    assert 'code 613' in event['detail']
    engine.check_connection();engine.reconcile()
    assert not engine.process_one() and not engine.process_public_reply() and not engine.process_incoming_dm()
    meta.health.assert_not_called();meta.comments.assert_not_called()
    assert len(meta.sends)==1
    assert store.one('SELECT attempts FROM events WHERE id=?',(second['id'],))['attempts']==0
    store.set_setting('meta_cooldown',{'until':time.time()-1})
    store.execute('UPDATE events SET next_attempt_at=0 WHERE id=?',(first['id'],))
    meta.send_error=None
    assert engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?',(first['id'],))['status']=='accepted'


def test_transient_retry_exhaustion_keeps_the_actual_cause(live):
    event=ingest(live);store=live.extensions['store']
    store.execute('UPDATE events SET attempts=5')
    live.extensions['meta'].send_error=MetaError('Instagram reported a temporary error.','retry')
    live.extensions['engine'].process_one()
    record=store.one('SELECT status,detail FROM events WHERE id=?',(event['id'],))
    assert record['status']=='failed' and 'temporary error' in record['detail']


def test_batch_pacing_does_not_delay_a_new_live_comment(live):
    api=service(live,[comment(),comment('second','other')]);p=api.start('rule-1');api.confirm(p['id'],'send')
    store,engine,meta=(live.extensions[k] for k in ('store','engine','meta'))
    meta.comment_time=time.time()-86400
    assert engine.process_one()
    assert not engine.process_one()
    new=ingest(live,comment_id='new-live-comment',sender='new-person')
    meta.comment_time=time.time()
    assert engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?',(new['id'],))['status']=='accepted'
    assert len(meta.sends)==2


def test_public_reply_throttling_keeps_it_queued(live):
    store,engine,meta=(live.extensions[k] for k in ('store','engine','meta'))
    store.execute('UPDATE rules SET public_reply_enabled=1,public_reply_options=?',(json.dumps(['Check your DM','Sent the details']),))
    event=ingest(live);engine.process_one()
    store.execute('UPDATE public_replies SET attempts=5')
    meta.reply_to_comment=Mock(side_effect=limit())
    assert engine.process_public_reply()
    public=store.one('SELECT status,attempts FROM public_replies')
    assert public=={'status':'retry','attempts':5}
    assert not engine.process_public_reply()
    assert meta.reply_to_comment.call_count==1


def test_invited_dm_throttling_preserves_window_and_never_duplicates(live):
    store,engine,meta=setup_invite(live)
    assert dm(live);meta.send_message.side_effect=limit()
    assert engine.process_incoming_dm()
    request=store.one('SELECT * FROM dm_requests')
    assert request['status']=='retry' and request['attempts']==0
    assert store.one('SELECT attempts FROM events')['attempts']==0
    assert not engine.process_incoming_dm()
    # A long cooldown never grants a new 24 hour response window.
    store.set_setting('meta_cooldown',{'until':time.time()-1})
    store.execute('UPDATE dm_requests SET happened_at=?,next_attempt_at=0',(time.time()-86401,))
    assert engine.process_incoming_dm()
    assert store.one('SELECT status FROM dm_requests')['status']=='expired'
    assert store.one('SELECT status FROM events')['status']=='waiting'
    assert meta.send_message.call_count==1


def test_cooldown_remains_visible_and_connection_readiness_is_preserved(client,sandbox):
    store=sandbox.extensions['store'];store.set_setting('follow_app_ready',True);store.set_setting('follow_account_ready',True)
    rate_limits.record(store,limit());before=store.get_setting('meta_cooldown')
    sandbox.extensions['engine'].check_connection()
    body=client.get('/api/state').json
    assert body['health']['meta_cooldown']==before
    assert store.get_setting('follow_app_ready') and store.get_setting('follow_account_ready')


def test_longer_pause_is_not_shortened_or_extended_by_blocked_calls(live):
    store,meta=(live.extensions[k] for k in ('store','meta'))
    deadline=rate_limits.record(store,MetaError('Limited.','retry',7200,rate_limited=True))
    assert rate_limits.record(store,limit())==deadline
    with pytest.raises(MetaError) as exc:meta.request('GET','account','token')
    assert rate_limits.record(store,exc.value)==deadline


def test_limit_during_connection_check_keeps_existing_permissions(live):
    store,engine,meta=(live.extensions[k] for k in ('store','engine','meta'))
    store.set_setting('follow_app_ready',True);store.set_setting('follow_account_ready',True)
    meta.health=Mock(side_effect=limit());meta.follow_app_ready=Mock()
    engine.check_connection()
    assert engine.cooling_down()
    assert store.get_setting('follow_app_ready') and store.get_setting('follow_account_ready')
    meta.follow_app_ready.assert_not_called()
