from datetime import datetime, timezone
import time
from unittest.mock import Mock

import pytest

from replylane.follow_recovery import provider_time, recover
from test_follow import gated, tap, event


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S%z')


@pytest.mark.parametrize('value', [
    '2026-12-20T08:30:00+0000', '2026-12-20T08:30:00+00:00', '2026-12-20T08:30:00Z',
    '2026-12-20T14:00:00+0530', '2026-12-20T14:00:00+05:30',
    '2026-12-20T03:30:00-0500', '2026-12-20T03:30:00-05:00',
])
def test_provider_time_preserves_timezone_offsets(value):
    expected = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc).timestamp()
    assert provider_time(value) == expected


@pytest.mark.parametrize('value', ['2026-12-20T08:30:00.123456+0000',
                                  '2026-12-20T14:00:00.123456+0530'])
def test_provider_time_preserves_fractional_seconds(value):
    expected = datetime(2026, 12, 20, 8, 30, 0, 123456, tzinfo=timezone.utc).timestamp()
    assert provider_time(value) == expected


@pytest.mark.parametrize('value', [None, 0, {}, [], '', 'not a timestamp',
                                  '2026-12-20', '2026-12-20T08:30:00',
                                  '2026-02-30T08:30:00+0000', '2026-12-20T08:30:00+2500'])
def test_provider_time_rejects_invalid_or_timezone_free_values(value):
    assert provider_time(value) == 0


def conversation(app):
    engine, meta = app.extensions['engine'], app.extensions['meta']
    eid = gated(app)
    now = time.time()
    engine.store.set_setting('follow_recovery_since', now - 200)
    engine.store.execute('UPDATE events SET started_at=?,received_at=? WHERE id=?', (now-100, now-102, eid))
    thread = {'id': 'thread', 'updated_time': iso(now-10),
              'participants': {'data': [{'id': 'live-account'}, {'id': 'person-1'}]}}
    meta.recent_threads = Mock(return_value=[thread])
    meta.thread_messages = Mock(return_value=[
        {'id': 'tap-2', 'created_time': iso(now-10), 'from': {'id': 'person-1'}, 'message': 'Send me the details'},
        {'id': 'tap-1', 'created_time': iso(now-23), 'from': {'id': 'person-1'}, 'message': 'Send me the details'},
        {'id': 'opening-confirmed', 'created_time': iso(now-76), 'from': {'id': 'live-account'}},
    ])
    return engine, meta, eid


def test_two_replies_one_check_and_no_duplicate_after_webhook(live):
    engine, meta, eid = conversation(live)
    meta.follows.return_value = True
    assert recover(engine) == 2
    assert not tap(live, eid, 'tap-1')
    assert not recover(engine)
    assert engine.process_one()
    assert event(live, eid)['status'] == 'accepted'
    assert not engine.process_one()
    meta.follows.assert_called_once()
    assert meta.send_message.call_count == 2


def test_recovered_reply_still_requires_follow(live):
    engine, meta, eid = conversation(live)
    assert recover(engine) == 2
    engine.process_one()
    assert event(live, eid)['status'] == 'waiting'
    assert 'attachment' in meta.send_message.call_args.args[2]
    assert not recover(engine)
    meta.thread_messages.assert_called_once()


@pytest.mark.parametrize('change', ['other_sender', 'other_card', 'other_thread', 'unrelated', 'no_card',
                                   'paused', 'deleted', 'expired', 'future', 'unknown', 'before_feature'])
def test_recovery_rejects_unrelated_or_unsafe_replies(live, change):
    engine, meta, eid = conversation(live)
    messages = meta.thread_messages.return_value
    if change == 'other_sender':
        messages[0]['from']['id'] = 'other'
    if change == 'other_card':
        messages[2]['id'] = 'other'
    if change == 'other_thread':
        meta.recent_threads.return_value[0]['participants']['data'][0]['id'] = 'other'
    if change == 'unrelated':
        messages[1]['message'] = 'another question'
    if change == 'no_card':
        messages.pop()
    if change == 'paused':
        engine.store.execute('UPDATE rules SET active=0')
    if change == 'deleted':
        engine.store.execute('DELETE FROM rules')
    if change == 'expired':
        messages[1]['created_time'] = iso(time.time()-86410)
    if change == 'future':
        messages[0]['created_time'] = iso(time.time()+3600)
    if change == 'unknown':
        engine.store.execute("UPDATE events SET status='unknown'")
    if change == 'before_feature':
        engine.store.set_setting('follow_recovery_since', time.time())
    assert not recover(engine)
    assert not engine.process_one()
    meta.follows.assert_not_called()


def test_webhook_wins_during_graph_lookup(live):
    engine, meta, eid = conversation(live)
    def callback(*args):
        assert tap(live, eid)
        return meta.thread_messages.return_value
    meta.thread_messages.side_effect = callback
    assert not recover(engine)
    assert engine.process_one()
    meta.follows.assert_called_once()
    assert not engine.process_one()


def test_postback_without_mid_is_deduplicated_by_provider_time(live):
    eid = gated(live)
    engine = live.extensions['engine']
    item = {'sender': {'id': 'person-1'}, 'recipient': {'id': 'live-account'},
            'timestamp': int(time.time()*1000), 'postback': {'payload': 'replylane:follow:' + eid}}
    payload = {'object': 'instagram', 'entry': [{'id': 'live-account', 'messaging': [item]}]}
    assert engine.receive_webhook(payload) == 1
    assert engine.receive_webhook(payload) == 0
    assert engine.store.get_setting('last_postback')['has_mid'] is False
    assert engine.process_one()
    live.extensions['meta'].follows.assert_called_once()
