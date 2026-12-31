import json
import time
from unittest.mock import Mock

import pytest

from replylane import rate_limits
from replylane.engine import Engine
from replylane.meta import MetaClient, MetaError
from replylane.store import Store
from test_follow import gated, tap, event
from test_meta import response
from test_earlier_comments import service, comment


def test_successful_send_is_not_lost_when_usage_triggers_pause(live):
    meta, store = live.extensions['meta'], live.extensions['store']
    meta.http.request = Mock(return_value=response({'message_id':'confirmed'}, headers={
        'X-App-Usage':json.dumps({'call_count':100,'total_time':40})}))
    assert meta.send_message('account', {'id':'person'}, {'text':'details'}, 'token') == 'confirmed'
    assert rate_limits.active(store)['proactive'] is True
    assert store.get_setting('meta_usage')['app']['call_count'] == 100
    with pytest.raises(MetaError):
        meta.request('GET','some-comment','token')
    assert meta.http.request.call_count == 1


def test_distinct_usage_scopes_and_existing_cooldown_are_preserved(live):
    store = live.extensions['store']
    deadline = time.time() + 3600
    store.set_setting('meta_cooldown', {'until':deadline, 'code':4})
    rate_limits.observe(store, {'X-App-Usage':'{"call_count":97,"total_time":163}'})
    rate_limits.observe(store, {'X-Business-Use-Case-Usage':'{"private-account-id":[{"call_count":1,"total_time":1}]}'})
    assert store.get_setting('meta_usage')['app']['total_time'] == 163
    assert store.get_setting('meta_usage')['business']['call_count'] == 1
    assert 'private-account-id' not in json.dumps(store.get_setting('meta_usage'))
    assert rate_limits.active(store) == {'until':deadline, 'code':4}


@pytest.mark.parametrize('value', ['bad','null','[]','{"call_count":"100"}','{"call_count":NaN}','{"call_count":true}'])
def test_invalid_usage_headers_do_not_break_confirmed_send(live, value):
    meta = live.extensions['meta']
    meta.http.request = Mock(return_value=response({'message_id':'confirmed'}, headers={'X-App-Usage':value}))
    assert meta.send_message('account', {'id':'person'}, {'text':'details'}, 'token') == 'confirmed'
    assert not rate_limits.active(live.extensions['store'])


def test_request_spacing_survives_client_restart(live, monkeypatch):
    store = live.extensions['store']
    clock = [time.time()]
    monkeypatch.setattr('replylane.meta.time.time', lambda:clock[0])
    sleeps = []
    def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay
    monkeypatch.setattr('replylane.meta.time.sleep',sleep)
    starts = []
    def network(*args, **kwargs):
        starts.append(clock[0])
        return response({'id':'ok'})
    for unused in range(3):
        meta = MetaClient(live.extensions['settings'])
        meta.rate_store = Store(store.path)
        meta.http.request = Mock(side_effect=network)
        meta.request('GET','comment','token')
    assert sleeps == [2,2]
    assert [b-a for a,b in zip(starts,starts[1:])] == [2,2]


def fail_follow_send(live, following=False, kind='retry'):
    eid = gated(live)
    meta = live.extensions['meta']
    meta.follows.return_value = following
    meta.send_message.side_effect = MetaError('Temporary send rejection', kind)
    tap(live,eid)
    live.extensions['engine'].process_one()
    return eid


@pytest.mark.parametrize('following',[False,True])
def test_failed_follow_send_resumes_saved_decision_after_restart(live, following):
    eid = fail_follow_send(live,following)
    store,meta = live.extensions['store'],live.extensions['meta']
    assert event(live,eid)['status'] == 'retry'
    assert json.loads(event(live,eid)['follow_response'])['following'] is following
    original = event(live,eid)['last_interaction_at']
    meta.send_message.side_effect = None
    store.execute('UPDATE events SET next_attempt_at=0')
    engine = Engine(Store(store.path), live.extensions['settings'],meta)
    engine.process_one()
    assert meta.follows.call_count == 1
    assert event(live,eid)['status'] == ('accepted' if following else 'waiting')
    assert event(live,eid)['last_interaction_at'] == original
    assert event(live,eid)['follow_response'] == '{}'
    assert meta.send_message.call_args.args[1] == {'id':'person-1'}
    assert engine.process_one() is False
    assert meta.send_message.call_count == 3 # Opening, rejected response, confirmed response.


def test_stale_positive_follow_decision_is_rechecked(live):
    eid = fail_follow_send(live,True)
    store,meta = live.extensions['store'],live.extensions['meta']
    pending = json.loads(event(live,eid)['follow_response'])
    pending['checked_at'] -= 61
    store.execute('UPDATE events SET follow_response=?,next_attempt_at=0',(json.dumps(pending),))
    meta.follows.return_value = False
    meta.send_message.side_effect = None
    live.extensions['engine'].process_one()
    assert meta.follows.call_count == 2
    assert event(live,eid)['status'] == 'waiting'
    assert event(live,eid)['follow_verified_at'] is None
    assert 'attachment' in meta.send_message.call_args.args[2]


def test_new_tap_refreshes_pending_decision_without_bypassing_backoff(live):
    eid = fail_follow_send(live)
    store,meta,engine = (live.extensions[k] for k in ('store','meta','engine'))
    before = event(live,eid)
    tap(live,eid,mid='new-tap')
    assert engine.process_one() is False
    pending = event(live,eid)
    assert pending['follow_response'] == '{}'
    assert pending['attempts'] == before['attempts']
    assert pending['next_attempt_at'] == before['next_attempt_at']
    meta.follows.return_value = True
    meta.send_message.side_effect = None
    store.execute('UPDATE events SET next_attempt_at=0')
    engine.process_one()
    assert event(live,eid)['status'] == 'accepted'
    assert meta.follows.call_count == 2


def test_unknown_follow_response_is_never_replayed(live):
    eid = fail_follow_send(live,True,'unknown')
    store,meta = live.extensions['store'],live.extensions['meta']
    assert json.loads(event(live,eid)['follow_response'])['following'] is True
    assert tap(live,eid,mid='another-tap') == 0
    engine = Engine(Store(store.path),live.extensions['settings'],meta)
    assert engine.process_one() is False
    assert meta.send_message.call_count == 2


def test_expired_window_cannot_send_saved_follow_response(live):
    eid = fail_follow_send(live)
    store,meta = live.extensions['store'],live.extensions['meta']
    store.execute('UPDATE events SET last_interaction_at=?,next_attempt_at=0',(time.time()-86401,))
    live.extensions['engine'].process_one()
    assert event(live,eid)['status'] == 'waiting'
    assert meta.send_message.call_count == 2


def test_paused_rule_cannot_send_saved_follow_response(live):
    eid = fail_follow_send(live)
    store,meta = live.extensions['store'],live.extensions['meta']
    store.execute('UPDATE rules SET active=0')
    store.execute('UPDATE events SET next_attempt_at=0')
    live.extensions['engine'].process_one()
    assert event(live,eid)['status'] == 'skipped'
    assert meta.send_message.call_count == 2


def test_follow_lookup_failure_cannot_create_send_checkpoint(live):
    eid = gated(live)
    meta = live.extensions['meta']
    meta.follows.side_effect = MetaError('Lookup unavailable','retry')
    tap(live,eid)
    live.extensions['engine'].process_one()
    assert event(live,eid)['follow_response'] == '{}'
    assert meta.send_message.call_count == 1


def test_high_usage_during_follow_lookup_keeps_prompt_for_after_cooldown(live, monkeypatch):
    eid = gated(live)
    meta,store,engine = (live.extensions[k] for k in ('meta','store','engine'))
    meta.follows = lambda sender, token: MetaClient.follows(meta,sender,token)
    meta.send_message = lambda *args: MetaClient.send_message(meta,*args)
    meta.http.request = Mock(side_effect=[
        response({'is_user_follow_business':False},headers={'X-App-Usage':'{"total_time":100}'}),
        response({'message_id':'prompt-confirmed'})])
    tap(live,eid)
    engine.process_one()
    assert event(live,eid)['status'] == 'retry'
    assert event(live,eid)['attempts'] == 0
    assert json.loads(event(live,eid)['follow_response'])['following'] is False
    assert meta.http.request.call_count == 1
    store.set_setting('meta_cooldown',{'until':time.time()-1})
    store.set_setting('meta_quota_pauses',{})
    store.set_setting('last_meta_request_at',0)
    store.execute('UPDATE events SET next_attempt_at=0')
    engine.process_one()
    assert event(live,eid)['status'] == 'waiting'
    assert meta.http.request.call_count == 2
    assert meta.http.request.call_args.args[0] == 'POST'
    assert len(meta.http.request.call_args.kwargs['json']['message']['attachment']['payload']['buttons']) == 2


def test_earlier_openings_wait_five_minutes_and_checks_take_priority(live):
    eid = gated(live)
    live.extensions['store'].set_setting('follow_app_ready',True)
    live.extensions['store'].set_setting('follow_account_ready',True)
    api = service(live,[comment('batch','batch-person')])
    preview = api.start('rule-1');api.confirm(preview['id'],'send')
    store,engine,meta = (live.extensions[k] for k in ('store','engine','meta'))
    store.set_setting('last_earlier_send_at',time.time()-240)
    assert engine.process_one() is False
    tap(live,eid)
    assert engine.process_one()
    assert meta.follows.call_count == 1
    assert store.one("SELECT status FROM events WHERE comment_id='batch'")['status'] == 'queued'


def test_concurrent_request_waits_and_observes_first_response_pause(live):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    meta = live.extensions['meta']
    entered, release, second_started = Event(), Event(), Event()
    def network(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return response({'message_id':'confirmed'},headers={'X-App-Usage':'{"call_count":100}'})
    meta.http.request = Mock(side_effect=network)
    def second():
        second_started.set()
        return meta.request('GET','comment','token')
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(meta.send_message,'account',{'id':'person'},{'text':'details'},'token')
        try:
            assert entered.wait(2)
            other = pool.submit(second)
            assert second_started.wait(2)
        finally:
            release.set()
        assert first.result(timeout=3) == 'confirmed'
        with pytest.raises(MetaError) as exc:other.result(timeout=3)
        assert exc.value.rate_limited
    assert meta.http.request.call_count == 1


def test_worker_survives_storage_error_while_recording_cooldown(live):
    engine = live.extensions['engine']
    engine.process_incoming_dm = Mock(side_effect=MetaError('Limited','retry',rate_limited=True))
    engine.defer_limit = Mock(side_effect=OSError('Storage unavailable'))
    def stop_after_recovery(*args):
        engine.stopped.set()
    engine.wake.wait = Mock(side_effect=stop_after_recovery)
    engine.run()
    assert engine.loop_error
    engine.wake.wait.assert_called_once_with(5)
