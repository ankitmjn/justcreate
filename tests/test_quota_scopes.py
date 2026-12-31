import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from replylane.meta import MetaError
from replylane.store import Store
from test_meta import response
from test_immediate_comments import delivery


def test_app_warning_keeps_a_second_queued_dm_moving_without_minute_delay(live, monkeypatch):
    meta, engine, eid = delivery(live, follow=False)
    calls = []
    def request(method, path, **kwargs):
        calls.append((method, path.rsplit('/', 1)[-1]))
        if method == 'GET':return response({'timestamp': time.time()})
        return response({'message_id': 'dm-'+str(len(calls))}, headers={'X-App-Usage':'{"total_time":97,"call_count":16}'})
    meta.http.request = Mock(side_effect=request)
    sleep = Mock()
    monkeypatch.setattr('replylane.meta.time.sleep', sleep)
    assert engine.process_one()
    ingest(live, comment_id='next', sender='next-person')
    assert engine.process_one()
    assert [p for m,p in calls if m == 'POST'] == ['messages', 'messages']
    sleep.assert_not_called()
    assert not engine.cooling_down()


def test_app_exhaustion_allows_public_acknowledgement_and_business_reads(live):
    meta, engine, eid = delivery(live)
    meta.http.request = Mock(side_effect=[response({'timestamp': time.time()}),
        response({'message_id':'confirmed'}, headers={'X-App-Usage':'{"total_time":100}'}),
        response({'id':'posted'}, headers={'X-Business-Use-Case-Usage':'{"a":[{"total_time":1}]}'}),
        response({'timestamp':time.time()})])
    assert engine.process_one()
    assert engine.cooling_down()
    assert engine.process_public_reply()
    assert meta.comment('other', 'token', immediate=True)
    assert engine.store.one('SELECT status FROM public_replies WHERE event_id=?', (eid,))['status'] == 'accepted'
    assert engine.cooling_down()


def test_scoped_deferral_does_not_create_global_pause_or_spend_retry(live):
    store, meta, engine = (live.extensions[k] for k in ('store','meta','engine'))
    rate_limits.observe(store, {'X-App-Usage':'{"total_time":100}'}, 'messages')
    queued = ingest(live)
    assert not engine.process_one()
    assert store.one('SELECT attempts FROM events WHERE id=?', (queued['id'],))['attempts'] == 0
    with pytest.raises(MetaError) as exc:
        meta.check_cooldown('messages')
    engine.defer_limit(exc.value)
    assert store.get_setting('meta_cooldown') is None
    assert store.get_setting('last_meta_limit') is None
    assert not engine.cooling_down('public replies')


def test_business_quota_precedes_app_metric_on_same_response(live):
    store = live.extensions['store']
    rate_limits.observe(store, {'X-App-Usage':'{"total_time":120}',
        'X-Business-Use-Case-Usage':'{"a":[{"total_time":1}]}'}, 'messages')
    assert store.get_setting('meta_usage')['app']['total_time'] == 120
    assert store.get_setting('meta_quota_routes')['messages'] == ['business']
    assert not rate_limits.active(store)


def test_quiet_business_read_does_not_clear_an_exhausted_app_quota(live):
    store = live.extensions['store']
    rate_limits.observe(store, {'X-App-Usage':'{"total_time":100}'}, 'messages')
    rate_limits.observe(store, {'X-Business-Use-Case-Usage':'{"a":[{"total_time":1}]}'}, 'comments')
    restarted = Store(store.path)
    assert rate_limits.active(restarted, 'messages')
    assert not rate_limits.active(restarted, 'comments')


def test_exhausted_quota_honors_provider_recovery_hint(live, monkeypatch):
    now = time.time();monkeypatch.setattr(time, 'time', lambda:now)
    store = live.extensions['store']
    rate_limits.observe(store, {'X-Business-Use-Case-Usage':
        '{"a":[{"total_time":100,"estimated_time_to_regain_access":4}]}'}, 'comments')
    assert rate_limits.active(store, 'comments')['until'] == now+240
    assert not rate_limits.active(store, 'messages')


def test_dashboard_explains_a_public_reply_pause_even_while_dms_can_send(live):
    store = live.extensions['store']
    rate_limits.observe(store, {'X-Business-Use-Case-Usage':
        '{"a":[{"total_time":100}]}'}, 'public replies')
    client = live.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True
    state = client.get('/api/state').get_json()
    assert state['health']['meta_cooldown']['scope'] == 'business'
    assert not rate_limits.active(store, 'messages')


@pytest.mark.parametrize('peak', [97, 100])
def test_upgrade_removes_warning_pause_but_scopes_exhaustion(live, peak):
    store = live.extensions['store'];now=time.time();until=now+600
    queued = ingest(live)
    store.execute('UPDATE events SET next_attempt_at=? WHERE id=?', (until,queued['id']))
    store.set_setting('meta_usage', {'app':{'total_time':peak,'observed_at':now}})
    store.set_setting('meta_cooldown', {'until':until,'recorded_at':now,'proactive':True})
    restarted = Store(store.path)
    assert restarted.get_setting('meta_cooldown') is None
    assert restarted.one('SELECT next_attempt_at FROM events WHERE id=?', (queued['id'],))['next_attempt_at'] == 0
    assert bool(rate_limits.active(restarted, 'messages')) == (peak == 100)
    assert not rate_limits.active(restarted, 'public replies')
    assert restarted.one('SELECT attempts FROM events WHERE id=?', (queued['id'],))['attempts'] == 0
    # The migration is idempotent and does not create another pause.
    assert Store(store.path).get_setting('meta_quota_pauses') == restarted.get_setting('meta_quota_pauses')


def test_upgrade_preserves_real_provider_rejection_for_every_route(live):
    store = live.extensions['store'];until=time.time()+1800
    original={'until':until,'code':4,'reason':'Instagram limited requests.'}
    store.set_setting('meta_cooldown',original)
    restarted=Store(store.path)
    for category in ('messages','public replies','comments','conversation list'):
        assert rate_limits.active(restarted,category) == original


def test_rejected_send_updates_quota_diagnostics_and_keeps_provider_cooldown(live):
    meta, store = (live.extensions[k] for k in ('meta', 'store'))
    rate_limits.observe(store, {'X-App-Usage':'{"total_time":97}'}, 'messages')
    meta.http.request = Mock(return_value=response({'error':{'code':4}}, 403,
        {'X-App-Usage':'{"call_count":17,"total_time":102}'}))
    with pytest.raises(MetaError) as exc:
        meta.request('POST', 'account/messages', 'token', sending=True, immediate=True)
    assert exc.value.provider_code == 4
    assert store.get_setting('meta_usage')['app']['total_time'] == 102
    assert time.time()+50 <= rate_limits.active(store)['until'] <= time.time()+60
    assert rate_limits.active(store)['code'] == 4
    assert not rate_limits.active(store, 'public replies')
    meta.http.request.reset_mock()
    with pytest.raises(MetaError):
        meta.request('POST', 'account/messages', 'token', sending=True, immediate=True)
    meta.http.request.assert_not_called()
