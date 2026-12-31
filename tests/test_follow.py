import json
import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane.meta import MetaError


def gated(app):
    store = app.extensions['store']
    store.execute('UPDATE rules SET require_follow=1')
    meta = app.extensions['meta']
    meta.send_message = Mock(return_value='opening-confirmed')
    meta.follows = Mock(return_value=False)
    result = ingest(app)
    app.extensions['engine'].process_one()
    return result['id']


def tap(app, event_id, mid='tap-1', sender='person-1', stamp=None):
    return app.extensions['engine'].receive_webhook({
        'object': 'instagram', 'entry': [{'id': 'live-account', 'messaging': [{
            'sender': {'id': sender}, 'recipient': {'id': 'live-account'},
            'timestamp': int((time.time() if stamp is None else stamp) * 1000),
            'postback': {'mid': mid, 'payload': 'replylane:follow:' + event_id},
        }]}]})


def event(app, identifier):
    return app.extensions['store'].one('SELECT * FROM events WHERE id=?', (identifier,))


def test_opening_withholds_details_until_verified_follow(live):
    eid = gated(live)
    meta, engine = live.extensions['meta'], live.extensions['engine']
    assert event(live, eid)['status'] == 'waiting'
    opening = meta.send_message.call_args.args
    assert opening[1] == {'comment_id': 'comment-1'}
    assert 'https://example.com' not in json.dumps(opening[2])
    assert opening[2]['attachment']['payload']['buttons'][0]['payload'].endswith(eid)
    meta.follows.assert_not_called()
    assert tap(live, eid) == 1
    engine.process_one()
    assert event(live, eid)['status'] == 'waiting'
    nudge = meta.send_message.call_args.args
    assert nudge[1] == {'id': 'person-1'}
    assert nudge[2]['attachment']['payload']['buttons'][0]['url'] == 'https://www.instagram.com/creator/'
    assert 'https://example.com' not in json.dumps(nudge[2])
    meta.follows.return_value = True
    tap(live, eid, 'tap-2')
    engine.process_one()
    assert event(live, eid)['status'] == 'accepted'
    assert event(live, eid)['follow_verified_at']
    assert meta.send_message.call_args.args[2] == {'text': 'Here is the link\n\nhttps://example.com'}
    assert tap(live, eid, 'tap-3') == 0
    assert engine.process_one() is False
    assert meta.send_message.call_count == 3


def test_existing_follower_gets_details_after_first_tap(live):
    eid = gated(live)
    live.extensions['meta'].follows.return_value = True
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert live.extensions['meta'].send_message.call_count == 2
    assert event(live, eid)['status'] == 'accepted'


def test_duplicate_taps_and_comments_do_not_resend(live):
    eid = gated(live)
    assert ingest(live, comment_id='another-comment')['status'] == 'skipped'
    assert tap(live, eid) == 1
    assert tap(live, eid) == 0
    live.extensions['engine'].process_one()
    assert tap(live, eid) == 0
    assert live.extensions['engine'].process_one() is False
    assert live.extensions['meta'].send_message.call_count == 2


@pytest.mark.parametrize('kind', ['failed', 'retry', 'blocked'])
def test_profile_errors_never_release_details(live, kind):
    eid = gated(live)
    live.extensions['meta'].follows.side_effect = MetaError('Follow check unavailable', kind)
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert live.extensions['meta'].send_message.call_count == 1
    assert event(live, eid)['status'] == kind


def test_missing_boolean_fails_closed(live):
    eid = gated(live)
    live.extensions['meta'].follows.return_value = None
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'failed'
    assert live.extensions['meta'].send_message.call_count == 1


def test_unknown_send_is_not_retried_by_button(live):
    eid = gated(live)
    meta = live.extensions['meta']
    meta.follows.return_value = True
    meta.send_message.side_effect = MetaError('No confirmation', 'unknown')
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'unknown'
    assert tap(live, eid, 'second') == 0
    assert live.extensions['engine'].process_one() is False
    assert meta.send_message.call_count == 2


@pytest.mark.parametrize('sender,offset', [('somebody-else', 0), ('person-1', -86410), ('person-1', 3600)])
def test_unrelated_or_stale_interaction_rejected(live, sender, offset):
    eid = gated(live)
    assert tap(live, eid, sender=sender, stamp=time.time() + offset) == 0
    assert live.extensions['engine'].process_one() is False
    live.extensions['meta'].follows.assert_not_called()


def test_follow_check_window_rechecked_after_lookup(live):
    eid = gated(live)
    tap(live, eid)
    store = live.extensions['store']
    original = time.time
    with __import__('unittest.mock', fromlist=['patch']).patch('replylane.follow.time.time', side_effect=lambda: original() + 86401):
        live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'waiting'
    assert live.extensions['meta'].send_message.call_count == 1


def test_pause_during_follow_lookup_prevents_send(live):
    eid = gated(live)
    def pause(*args):
        live.extensions['store'].execute('UPDATE rules SET active=0')
        return True
    live.extensions['meta'].follows.side_effect = pause
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'skipped'
    assert live.extensions['meta'].send_message.call_count == 1


def test_fresh_tap_can_continue_after_seven_day_comment_window(live):
    eid = gated(live)
    store = live.extensions['store']
    past = time.time() - 9 * 86400
    store.execute('UPDATE rules SET activated_at=?', (past,))
    store.execute('UPDATE events SET rule_activated_at=?,created_at=? WHERE id=?', (past, past + 1, eid))
    live.extensions['meta'].follows.return_value = True
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'accepted'


def test_rapid_tap_during_nudge_is_durable(live):
    eid = gated(live)
    meta = live.extensions['meta']
    def send(*args):
        tap(live, eid, 'during-send')
        return 'nudge-confirmed'
    meta.send_message.side_effect = send
    tap(live, eid)
    live.extensions['engine'].process_one()
    meta.send_message.side_effect = None
    meta.follows.return_value = True
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'accepted'
    assert meta.send_message.call_count == 3


def test_quick_reply_and_echo_validation(live):
    eid = gated(live)
    item = {'sender': {'id': 'person-1'}, 'recipient': {'id': 'live-account'},
            'timestamp': int(time.time() * 1000), 'message': {'mid': 'quick-1',
            'quick_reply': {'payload': 'replylane:follow:' + eid}, 'is_echo': True}}
    payload = {'object': 'instagram', 'entry': [{'id': 'live-account', 'messaging': [item]}]}
    assert live.extensions['engine'].receive_webhook(payload) == 0
    item['message']['is_echo'] = False
    assert live.extensions['engine'].receive_webhook(payload) == 1


def test_sandbox_flow_api(client, sandbox):
    rule = {'media_id': 'sample-edit', 'keywords': ['link'], 'message': 'Only for followers', 'require_follow': True}
    assert client.post('/api/rules', json=rule).status_code == 200
    r = client.post('/api/simulate', json={'media_id': 'sample-edit', 'comment': 'link', 'username': 'tester'})
    eid = r.json['id']
    sandbox.extensions['engine'].process_one()
    assert client.post('/api/simulate/follow', json={'event_id': eid, 'following': False}).status_code == 200
    sandbox.extensions['engine'].process_one()
    assert event(sandbox, eid)['status'] == 'waiting'
    assert client.post('/api/simulate/follow', json={'event_id': eid, 'following': True}).status_code == 200
    sandbox.extensions['engine'].process_one()
    assert event(sandbox, eid)['status'] == 'accepted'


def test_follow_setting_is_optional_and_validated(client):
    rule = {'media_id': 'sample-edit', 'keywords': ['link'], 'message': 'Hello'}
    assert client.post('/api/rules', json=rule).status_code == 200
    assert client.get('/api/state').json['rules'][0]['require_follow'] is False
    rule['require_follow'] = 'true'
    assert client.post('/api/rules', json=rule).status_code == 400


def test_failed_check_still_reserves_original_opening(live):
    eid = gated(live)
    live.extensions['meta'].follows.side_effect = MetaError('Unavailable')
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'failed'
    assert ingest(live, comment_id='repeat-comment')['status'] == 'skipped'


def test_rule_edit_does_not_change_waiting_details(live):
    eid = gated(live)
    live.extensions['store'].execute("UPDATE rules SET require_follow=0,message='Different content'")
    live.extensions['meta'].follows.return_value = True
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert live.extensions['meta'].send_message.call_args.args[2]['text'].startswith('Here is the link')


def test_interaction_survives_store_reopen(live):
    from replylane.store import Store
    from replylane.engine import Engine
    eid = gated(live)
    tap(live, eid)
    store = Store(live.extensions['store'].path)
    meta = live.extensions['meta']
    meta.follows.return_value = True
    engine = Engine(store, live.extensions['settings'], meta)
    engine.process_one()
    assert event(live, eid)['status'] == 'accepted'


def test_migration_preserves_existing_account_and_rule(tmp_path):
    import sqlite3
    from replylane.store import SCHEMA, Store
    path = tmp_path / 'old.sqlite3'
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO account(singleton,id,username,status,connected_at) VALUES(1,'a','creator','connected',1)")
    db.execute("INSERT INTO media VALUES('m','Caption','IMAGE','','',1)")
    db.execute("INSERT INTO rules VALUES('r','m','[]','any','Existing content','',1,1,1)")
    db.commit(); db.close()
    store = Store(path)
    assert store.one('SELECT username FROM account')['username'] == 'creator'
    assert store.one('SELECT message,require_follow FROM rules') == {'message': 'Existing content', 'require_follow': 0}
    assert Store(path).one('PRAGMA user_version')['user_version'] == 16
    assert store.one('SELECT demo_rule FROM rules')['demo_rule'] == 0
    assert store.all('SELECT * FROM dm_picker_sessions') == []
    assert store.all('SELECT * FROM dm_picker_pages') == []
    assert store.one('SELECT public_reply_enabled,public_reply_options FROM rules') == {'public_reply_enabled':0, 'public_reply_options':'[]'}
    assert store.one('SELECT follow_copy FROM rules')['follow_copy'] == '{}'
