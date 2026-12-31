import hashlib
import hmac
import json
import time
from unittest.mock import Mock

import pytest
from conftest import add_rule
from test_beta import Browser, beta, connect, join
from test_follow import gated, tap, event
from test_follow_recovery import conversation


@pytest.mark.parametrize('envelope', ['messaging', 'changes'])
def test_signed_creator_button_immediately_processed_once(beta, envelope, caplog):
    browser, _, app = join(beta)
    assert 'success' in connect(browser, app).location
    engine, meta = app.extensions['engine'], app.extensions['meta']
    engine.store.execute("INSERT INTO media VALUES ('sample-edit','A post','IMAGE','','',?)", (time.time(),))
    add_rule(app)
    meta.comment = Mock(return_value={'timestamp': time.time()})
    eid = gated(app)
    meta.follows.return_value = True
    meta.recent_threads = Mock(side_effect=AssertionError('Direct taps do not require polling'))
    item = {'sender': {'id': 'person-1'}, 'recipient': {'id': meta.account_id},
            'timestamp': int(time.time()*1000), 'postback': {'mid': 'tap-id', 'payload': 'replylane:follow:' + eid}}
    entry = {'id': meta.account_id, envelope: [item] if envelope == 'messaging' else [
        {'field': 'messaging_postbacks', 'value': item}]}
    raw = json.dumps({'object': 'instagram', 'entry': [entry]}).encode()
    sig = 'sha256=' + hmac.new(beta.config.meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
    for _ in range(2):
        response = Browser(beta).post('/webhooks/instagram', data=raw, content_type='application/json',
                                      headers={'X-Hub-Signature-256': sig})
        assert response.status_code == 200
    assert engine.follow_pending.is_set()
    engine.service_follow_actions()
    assert event(app, eid)['status'] == 'accepted'
    assert meta.send_message.call_count == 2
    assert not beta.owner.extensions['store'].one('SELECT id FROM follow_interactions')
    assert 'routed=True' in caplog.text and eid not in caplog.text and 'person-1' not in caplog.text


def test_tap_preempts_comment_pages(live):
    eid = gated(live)
    engine = live.extensions['engine']
    engine.meta.follows.return_value = True
    def page(media_id, token, after):
        if not after:
            assert tap(live, eid) == 1
            return {'paging': {'next': 'next', 'cursors': {'after': '2'}}}
        assert event(live, eid)['status'] == 'accepted'
        return {}
    engine.meta.comments = page
    engine.reconcile()
    engine.meta.follows.assert_called_once()


def test_label_triggers_immediate_scoped_read_without_authorizing_send(live):
    engine, meta, eid = conversation(live)
    engine.next_follow_scan = time.time() + 30
    item = {'sender': {'id': 'person-1'}, 'recipient': {'id': 'live-account'},
            'timestamp': int(time.time()*1000), 'message': {'mid': 'tap-2', 'text': 'Send me the details'}}
    payload = {'object': 'instagram', 'entry': [{'id': 'live-account', 'messaging': [item]}]}
    assert engine.receive_webhook(payload) == 0
    assert engine.follow_lookup.is_set()
    meta.thread_messages.return_value[-1]['id'] = 'other-card'
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    meta.thread_messages.assert_called_once()
    meta.follows.assert_not_called()
    assert event(live, eid)['status'] == 'waiting'


def test_fresh_card_schedules_fast_backup(live):
    engine = live.extensions['engine']
    engine.next_follow_scan = time.time()+30
    gated(live)
    assert 0 < engine.next_follow_scan - time.time() <= 30
    engine.next_follow_scan = 0
    engine.meta.recent_threads = Mock(return_value=[])
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert 0 < engine.next_follow_scan - time.time() <= 30
