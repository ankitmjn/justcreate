import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from test_follow import event, tap
from test_follow_recovery import conversation


@pytest.mark.parametrize('age,peak,interval', [
    (100,0,30), (600,0,120), (1800,0,300),
    (100,50,60), (1800,50,300), (1800,85,600),
])
def test_scan_interval_matches_card_activity_and_quota(live, monkeypatch, age, peak, interval):
    engine, meta, eid = conversation(live)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    engine.store.execute('UPDATE events SET started_at=? WHERE id=?', (now-age, eid))
    engine.store.set_setting('meta_usage', {'app': {'total_time':peak,'observed_at':now}})
    meta.recent_threads.return_value = []
    engine.next_follow_scan = 0
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert engine.next_follow_scan == now+interval
    meta.recent_threads.assert_called_once()


def test_unchanged_old_cards_make_only_twelve_backup_reads_per_hour(live, monkeypatch):
    engine, meta, eid = conversation(live)
    start = time.time()
    clock = [start]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    engine.store.execute('UPDATE events SET started_at=? WHERE id=?', (start-1800, eid))
    meta.recent_threads.return_value = []
    engine.next_follow_scan = 0
    for elapsed in range(0,3600,15):
        clock[0] = start+elapsed
        engine.service_follow_actions()
        engine.scan_thread.join(timeout=2)
    assert meta.recent_threads.call_count == 12
    meta.thread_messages.assert_not_called()
    # The idle timer never gates a verified tap or the resulting final reply.
    meta.follows.return_value = True
    assert tap(live, eid) == 1
    engine.service_follow_actions()
    assert event(live, eid)['status'] == 'accepted'
    assert meta.recent_threads.call_count == 12


def test_signed_text_hint_bypasses_idle_delay_but_still_needs_verified_conversation(live, monkeypatch):
    engine, meta, eid = conversation(live)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    engine.store.execute('UPDATE events SET started_at=? WHERE id=?', (now-1800, eid))
    engine.next_follow_scan = now+300
    item = {'sender':{'id':'person-1'}, 'recipient':{'id':'live-account'},
            'timestamp':int(now*1000), 'message':{'mid':'label-hint','text':'Send me the details'}}
    assert engine.receive_webhook({'object':'instagram','entry':[{'id':'live-account','messaging':[item]}]}, signature_verified=True) == 0
    assert engine.follow_lookup.is_set()
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    meta.recent_threads.assert_called_once()
    meta.thread_messages.assert_called_once()
    meta.follows.assert_not_called()
    assert engine.follow_pending.is_set()
    assert event(live, eid)['status'] == 'waiting'


def test_new_opening_during_idle_scan_keeps_its_fast_backup_deadline(live, monkeypatch):
    engine, meta, eid = conversation(live)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    engine.store.execute('UPDATE events SET started_at=? WHERE id=?', (now-1800, eid))
    def during_read(*args):
        ingest(live, comment_id='new-card', sender='new-person')
        assert engine.process_one()
        return []
    meta.recent_threads = Mock(side_effect=during_read)
    engine.next_follow_scan = 0
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert engine.next_follow_scan == now+30
    assert engine.store.get_setting('follow_recovery_warning') is None


def test_expired_high_reading_is_not_current_usage_or_proof_of_headroom(live, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    store = live.extensions['store']
    store.set_setting('meta_usage', {
        'app': {'call_count':6,'total_cputime':0,'total_time':50,'observed_at':now-3601},
        'business': {'call_count':1,'total_cputime':1,'total_time':1,'observed_at':now},
    })
    store.set_setting('meta_quota_routes', {
        'messages':['app'], 'comment lookup':['business'], 'public replies':['business']})
    assert rate_limits.usage_peak(store) == 1
    assert rate_limits.bulk_interval(store) == 300
    # Fresh real response telemetry is required before accelerating catchup.
    rate_limits.observe(store, {'X-App-Usage':'{"call_count":1,"total_cputime":0,"total_time":10}'}, 'messages')
    assert rate_limits.bulk_interval(store) == 60
