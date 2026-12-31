import json
import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from replylane.engine import Engine
from replylane.meta import MetaClient, MetaError
from replylane.store import Store
from test_meta import response
from test_follow import event, tap
from test_follow_recovery import conversation
from test_immediate_comments import delivery


def usage(store, value):
    rate_limits.observe(store, {'X-App-Usage': json.dumps({'total_time': value})})


@pytest.mark.parametrize('peak, gap', [(49, 0), (50, 0), (70, 0), (85, 0), (99, 0)])
def test_live_comment_completes_without_added_delays_at_usage_warning(live, monkeypatch, peak, gap):
    meta, engine, eid = delivery(live)
    clock = [time.time()]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    monkeypatch.setattr(time, 'sleep', lambda delay: clock.__setitem__(0, clock[0] + delay))
    engine.store.set_setting('last_meta_request_at', clock[0])
    usage(engine.store, peak)
    starts = []
    responses = iter([{'timestamp': clock[0]}, {'message_id': 'confirmed'}, {'id': 'public'}])
    def request(*args, **kwargs):
        starts.append(clock[0])
        return response(next(responses))
    meta.http.request = Mock(side_effect=request)
    before = clock[0]
    assert engine.process_one()
    assert engine.process_public_reply()
    assert starts == [before + gap, before + 2*gap, before + 3*gap]
    assert event(live, eid)['message_id'] == 'confirmed'
    assert not engine.cooling_down()
    assert engine.store.one('SELECT attempts,status FROM public_replies') == {'attempts': 1, 'status': 'accepted'}


@pytest.mark.parametrize('peak, wait', [(100, 60), (120, 60)])
def test_exhausted_quota_still_stops_affected_requests(live, monkeypatch, peak, wait):
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    meta, store = (live.extensions[k] for k in ('meta', 'store'))
    usage(store, peak)
    assert rate_limits.active(store)['until'] == now + wait
    meta.http.request = Mock()
    with pytest.raises(MetaError):
        meta.request('GET', 'comment', 'token', immediate=True)
    meta.http.request.assert_not_called()


def test_quiet_other_scope_does_not_hide_app_pressure_from_background_scans(live):
    store = live.extensions['store']
    usage(store, 86)
    rate_limits.observe(store, {'X-Business-Use-Case-Usage': '{"account":[{"total_time":1}]}'})
    restarted = Store(store.path)
    assert rate_limits.request_interval(restarted, immediate=True) == 0
    assert rate_limits.recovery_interval(restarted) == 600


@pytest.mark.parametrize('peak', [49, 50, 70, 85, 99])
def test_usage_warning_does_not_invent_a_minute_long_dm_wait_after_restart(live, monkeypatch, peak):
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    usage(store, peak)
    store.set_setting('last_meta_message_at', now)
    queued = ingest(live)
    restarted = Engine(Store(store.path), engine.config, meta)
    assert restarted.process_one()
    assert event(live, queued['id'])['status'] == 'accepted'


def test_public_acknowledgement_does_not_wait_for_next_dm_slot(live, monkeypatch):
    meta, engine, eid = delivery(live)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    monkeypatch.setattr(time, 'sleep', lambda delay: None)
    usage(engine.store, 86)
    meta.http.request = Mock(side_effect=[response({'timestamp': now}),
        response({'message_id': 'confirmed'}), response({'id': 'public'})])
    assert engine.process_one()
    assert engine.store.get_setting('last_meta_message_at') == now
    second = ingest(live, comment_id='second', sender='other')
    assert event(live, second['id'])['attempts'] == 0
    assert engine.process_public_reply()
    assert meta.http.request.call_count == 3
    assert engine.store.one('SELECT status FROM public_replies WHERE event_id=?', (eid,))['status'] == 'accepted'


def test_new_webhook_is_processed_before_older_recovered_comment(live):
    old = ingest(live)
    store, engine = (live.extensions[k] for k in ('store', 'engine'))
    store.execute("UPDATE events SET source='reconciliation',received_at=received_at-60 WHERE id=?", (old['id'],))
    fresh = ingest(live, comment_id='new', sender='new-person')
    engine.process_one()
    assert event(live, fresh['id'])['status'] == 'accepted'
    assert event(live, old['id'])['attempts'] == 0


def test_scheduled_health_checks_are_cached_across_restart_but_manual_check_works(live, monkeypatch):
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    meta.health = Mock(return_value=['comments', 'messages', 'messaging_postbacks'])
    meta.follow_app_ready = Mock(return_value=True)
    engine.check_connection(scheduled=True)
    restarted = Engine(Store(store.path), engine.config, meta)
    now += 1799
    restarted.check_connection(scheduled=True)
    meta.health.assert_called_once()
    now += 1
    restarted.check_connection(scheduled=True)
    assert meta.health.call_count == 2
    restarted.check_connection()
    assert meta.health.call_count == 3


def test_high_pressure_scan_coalesces_hints_without_delaying_verified_tap(live, monkeypatch):
    engine, meta, eid = conversation(live)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    usage(engine.store, 86)
    meta.thread_messages.return_value = []
    engine.next_follow_scan = 0
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert engine.next_follow_scan == now + 300
    assert meta.recent_threads.call_count == 1
    engine.follow_lookup.set()
    for _ in range(10):
        engine.service_follow_actions()
    assert meta.recent_threads.call_count == 1
    assert engine.follow_lookup.is_set()
    meta.follows.return_value = True
    assert tap(live, eid)
    engine.service_follow_actions()
    assert event(live, eid)['status'] == 'accepted'
    assert meta.recent_threads.call_count == 1


def test_comment_pages_resume_after_restart_and_rotate_between_posts(live):
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    store.execute("INSERT INTO media SELECT 'second-post',caption,kind,image_url,permalink,published_at FROM media LIMIT 1")
    store.execute("""INSERT INTO rules(id,media_id,keywords,match_mode,message,link,active,activated_at,updated_at)
        SELECT 'rule-2','second-post',keywords,match_mode,message,link,active,activated_at,updated_at FROM rules LIMIT 1""")
    usage(store, 86)
    calls = []
    def page(media, token, after):
        calls.append((media, after))
        return {'paging': {'next': 'next', 'cursors': {'after': str(int(after or 0) + 1)}}}
    meta.comments = Mock(side_effect=page)
    engine.reconcile()
    assert calls == [('sample-edit', None), ('second-post', None)]
    restarted = Engine(Store(store.path), engine.config, meta)
    restarted.reconcile()
    assert calls[2:] == [('sample-edit', '1'), ('second-post', '1')]
    assert store.get_setting('comment_scan_progress')['rules']['rule-1']['page'] == 2
    # Restarting an automation invalidates its old cursor.
    store.execute("UPDATE rules SET activated_at=activated_at+1 WHERE id='rule-1'")
    restarted.reconcile()
    assert calls[4:] == [('sample-edit', None), ('second-post', '2')]


def test_scan_total_budget_and_ten_page_cap_survive_restart(live):
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    calls = []
    def page(media, token, after):
        calls.append(after)
        return {'paging': {'next': 'next', 'cursors': {'after': str(len(calls))}}}
    meta.comments = Mock(side_effect=page)
    engine.reconcile()
    assert len(calls) == 6
    restarted = Engine(Store(store.path), engine.config, meta)
    restarted.reconcile()
    assert len(calls) == 10 and calls[6] == '6'
    assert 'incomplete' in store.get_setting('reconcile_warning')


def test_expired_cursor_restarts_post_without_repeating_a_send(live):
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    usage(store, 86)
    meta.comments = Mock(side_effect=[{'paging': {'next': 'next', 'cursors': {'after': 'expired'}}},
        MetaError('Cursor unavailable', provider_code=100)])
    with pytest.raises(MetaError):
        engine.reconcile()
    assert store.get_setting('comment_scan_progress')['rules']['rule-1']['after'] is None
    assert not meta.sends
