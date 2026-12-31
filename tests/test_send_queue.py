"""Real queue claims and mocked deliveries, with no provider traffic."""
import time

import pytest

from conftest import ingest
from replylane import send_queue
from replylane.engine import Engine
from replylane.store import Store
from test_follow import gated, tap, event
from test_measured_pacing import history


@pytest.fixture(autouse=True)
def campaign_predates_backlog(live):
    live.extensions['store'].execute('UPDATE rules SET activated_at=?', (time.time() - 86400,))


def job(app, name, *, old=False, source='webhook'):
    store = app.extensions['store']
    result = ingest(app, comment_id=name, sender='person-' + name)
    saved = store.get_setting(send_queue.POLICY_KEY)
    stamp = saved['live_since'] - 60 if old else time.time()
    store.execute('UPDATE events SET source=?,created_at=?,received_at=? WHERE id=?',
                  (source, stamp, stamp, result['id']))
    return result['id']


def sent(app):
    return [call[1] for call in app.extensions['meta'].sends]


def test_new_comment_overtakes_old_webhooks_without_mutating_old_jobs(live):
    store, engine = (live.extensions[k] for k in ('store', 'engine'))
    old = [job(live, 'old-' + str(i), old=True) for i in range(20)]
    snapshots = [event(live, eid) for eid in old]
    new = job(live, 'fresh')
    assert engine.process_one() and sent(live) == ['fresh']
    assert event(live, new)['status'] == 'accepted'
    assert [event(live, eid) for eid in old] == snapshots


def test_live_and_catchup_both_progress_and_fifo_is_preserved(live):
    engine = live.extensions['engine']
    for name in ('old-1', 'old-2'):
        job(live, name, old=True)
    # Give the two historical jobs distinct receipt times for deterministic FIFO.
    live.extensions['store'].execute("UPDATE events SET received_at=received_at-1 WHERE comment_id='old-1'")
    for i in range(7):
        job(live, 'fresh-' + str(i))
    for _ in range(9):
        assert engine.process_one()
    assert sent(live) == ['fresh-0', 'fresh-1', 'fresh-2', 'old-1',
                          'fresh-3', 'fresh-4', 'fresh-5', 'old-2', 'fresh-6']


def test_fairness_and_live_cutoff_survive_restart_and_long_provider_pause(live, monkeypatch):
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    job(live, 'old', old=True)
    for i in range(4):
        job(live, 'fresh-' + str(i))
    for _ in range(3):
        assert engine.process_one()
    saved = store.get_setting(send_queue.POLICY_KEY)
    later = time.time() + 3600
    monkeypatch.setattr(time, 'time', lambda: later)
    restarted = Engine(Store(store.path), engine.config, meta)
    assert store.get_setting(send_queue.POLICY_KEY) == saved
    assert restarted.process_one() and sent(live)[-1] == 'old'
    assert restarted.process_one() and sent(live)[-1] == 'fresh-3'


@pytest.mark.parametrize('source,old,expected', [('webhook', False, True), ('dm_share', False, True),
    ('webhook', True, False), ('dm_share', True, False), ('reconciliation', False, False)])
def test_live_lane_uses_event_origin_and_original_age(live, source, old, expected):
    store = live.extensions['store']
    job(live, 'candidate', source=source, old=old)
    with store.connect() as db:
        row, _ = send_queue.next_event(db, time.time(), 0)
        assert bool(row['_queue_live']) == expected


def test_delayed_old_comment_does_not_become_fresh_on_new_receipt(live):
    store = live.extensions['store']
    job(live, 'old', old=True)
    store.execute('UPDATE events SET received_at=?', (time.time(),))
    with store.connect() as db:
        row, _ = send_queue.next_event(db, time.time(), 0)
        assert not row['_queue_live']


def test_follow_tap_is_prompt_and_backlog_still_gets_a_regular_turn(live):
    eid = gated(live)
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    old = job(live, 'old', old=True)
    fresh = job(live, 'fresh')
    assert tap(live, eid)
    assert engine.process_one()
    assert meta.send_message.call_count == 2
    assert event(live, old)['attempts'] == event(live, fresh)['attempts'] == 0
    saved = store.get_setting(send_queue.POLICY_KEY)
    saved['live_claims'] = send_queue.LIVE_BURST
    store.set_setting(send_queue.POLICY_KEY, saved)
    assert tap(live, eid, 'next-tap')
    assert engine.process_one()
    assert meta.send_message.call_count == 3
    assert meta.send_message.call_args.args[1] == {'comment_id': 'old'}
    assert event(live, old)['status'] == 'waiting'
    assert event(live, eid)['status'] == 'queued'
    assert event(live, fresh)['attempts'] == 0


@pytest.mark.parametrize('kind', ['provider', 'measured_pacing', 'hourly'])
def test_scheduling_never_bypasses_limits_or_consumes_fairness_while_paused(live, kind):
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    job(live, 'old', old=True); job(live, 'fresh')
    if kind == 'provider':
        store.set_setting('meta_quota_pauses', {'app': {'scope': 'app', 'until': time.time() + 600}})
    elif kind == 'measured_pacing':
        history(store, time.time())
    else:
        engine.config.hourly_limit = 1
        store.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES(?,?,?)',
                      ('other', 'live-account', time.time()))
    before = store.get_setting(send_queue.POLICY_KEY)
    assert not engine.process_one() and not meta.sends
    assert store.get_setting(send_queue.POLICY_KEY) == before


def test_retry_deadline_and_earlier_comment_spacing_are_respected(live):
    store, engine = (live.extensions[k] for k in ('store', 'engine'))
    future = job(live, 'retry')
    store.execute("UPDATE events SET status='retry',next_attempt_at=? WHERE id=?", (time.time() + 600, future))
    earlier = job(live, 'earlier', source='earlier_comments')
    store.set_setting('last_earlier_send_at', time.time())
    assert not engine.process_one()
    assert event(live, future)['attempts'] == event(live, earlier)['attempts'] == 0


def test_skipped_and_unknown_jobs_cannot_be_replayed(live):
    store, engine = (live.extensions[k] for k in ('store', 'engine'))
    for status in ('accepted', 'unknown', 'skipped', 'failed', 'blocked', 'waiting'):
        eid = job(live, status)
        store.execute('UPDATE events SET status=? WHERE id=?', (status, eid))
    assert not engine.process_one() and not sent(live)


@pytest.mark.parametrize('value', ['invalid', 'null', '[]', '{"live_since": "bad"}',
    '{"live_since": 0, "live_claims": -1}'])
def test_invalid_scheduler_metadata_recovers_without_editing_jobs(live, value):
    store = live.extensions['store']
    job(live, 'fresh')
    before = store.all('SELECT * FROM events')
    store.execute('UPDATE settings SET value=? WHERE key=?', (value, send_queue.POLICY_KEY))
    Engine(Store(store.path), live.extensions['settings'], live.extensions['meta'])
    assert store.all('SELECT * FROM events') == before
    saved = store.get_setting(send_queue.POLICY_KEY)
    assert saved['live_since'] >= 0 and saved['live_claims'] == 0
