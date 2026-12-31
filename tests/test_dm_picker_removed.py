"""Retired menus must not send, revive from the queue, or consume new enquiries."""
import hashlib
import hmac
import json
import time
import uuid

import pytest

from conftest import ingest
from replylane.store import Store
from test_brands import live_client
from test_dm_shares import enable, event, item, payload, receive


def request(text='Link please?', mid='link-request'):
    message = item(mid=mid)
    message['message'] = {'mid': mid, 'text': text}
    return message


def legacy_menu(app, status='accepted'):
    store = app.extensions['store']
    identifier, now = uuid.uuid4().hex, time.time()
    store.execute('''INSERT INTO events
        (id,account_id,comment_id,media_id,sender_id,username,comment,created_at,
         received_at,message,status,detail,source,next_attempt_at,started_at)
        VALUES (?,'live-account',?,?,'person-1','reader','Link please?',?,?,'',?,
                'Existing picker history','dm_picker',0,?)''',
        (identifier, 'legacy:' + identifier, 'dm-picker:' + identifier, now, now, status, now))
    rule = store.one('SELECT * FROM rules WHERE id=?', ('rule-1',))
    options = json.dumps([{key: rule[key] for key in
                         ('id', 'media_id', 'activated_at', 'dm_share_enabled_at')}])
    store.execute('''INSERT INTO dm_picker_sessions
        (id,account_id,sender_id,happened_at,options)
        VALUES (?,'live-account','person-1',?,?)''', (identifier, now, options))
    store.execute('''INSERT INTO dm_picker_pages(event_id,session_id,offset,shown,next_offset)
        VALUES (?,?,0,'[0]',1)''', (identifier, identifier))
    return identifier


@pytest.mark.parametrize('text', [
    'Link please?', 'LINK', 'LINKKKKK', 'liiinnnkkk',
    'Hey can I get the link for this outfit?', 'ＬＩＮＫ',
    'Please share your media kit link and collaboration rates.',
])
@pytest.mark.parametrize('unsupported', [False, True])
def test_link_requests_do_not_queue_or_send_menus(live, text, unsupported):
    enable(live)
    message = request(text)
    message['message']['is_unsupported'] = unsupported
    assert receive(live, message) == 0
    assert not live.extensions['engine'].process_one()
    store, meta = live.extensions['store'], live.extensions['meta']
    assert not store.all("SELECT * FROM events WHERE source='dm_picker'")
    assert not store.all('SELECT * FROM dm_picker_sessions')
    assert not store.all('SELECT * FROM attempts')
    meta.send_message.assert_not_called()
    meta.comment.assert_not_called()
    assert not meta.sends
    if unsupported:
        receipt = store.one("SELECT detail FROM events WHERE source='dm_unreadable'")
        assert 'picker' not in receipt['detail']
        assert 'direct Instagram link' in receipt['detail']


@pytest.mark.parametrize('action', ['choose:0', 'more:1'])
@pytest.mark.parametrize('quick_reply', [False, True])
def test_existing_menu_buttons_are_inert(live, action, quick_reply):
    enable(live)
    identifier = legacy_menu(live)
    value = 'replylane:reel:' + identifier + ':' + action
    message = request('Send me the links', mid='legacy-tap')
    if quick_reply:
        message['message']['quick_reply'] = {'payload': value}
    else:
        del message['message']
        message['postback'] = {'mid': 'legacy-tap', 'payload': value}
    assert receive(live, message) == 0
    live.extensions['brands'].receive(payload(message))
    assert not live.extensions['engine'].process_one()
    assert event(live) is None
    assert not live.extensions['brands'].store.all('SELECT * FROM messages')
    live.extensions['meta'].send_message.assert_not_called()


@pytest.mark.parametrize('status', ['queued', 'retry', 'blocked', 'failed', 'waiting',
                                   'sending', 'accepted', 'unknown', 'resolved', 'skipped'])
def test_upgrade_retires_pending_menus_and_preserves_history(live, status):
    enable(live)
    identifier = legacy_menu(live, status)
    store = live.extensions['store']
    original = store.one('SELECT * FROM events WHERE id=?', (identifier,))
    ordinary = ingest(live, sender='another-person')
    original_ordinary = store.one('SELECT * FROM events WHERE id=?', (ordinary['id'],))
    Store(store.path)
    first_upgrade = store.one('SELECT * FROM events WHERE id=?', (identifier,))
    Store(store.path)
    assert store.one('SELECT * FROM events WHERE id=?', (identifier,)) == first_upgrade
    if status in ('queued', 'retry', 'blocked', 'failed', 'waiting'):
        assert first_upgrade['status'] == 'skipped'
        assert 'removed' in first_upgrade['detail']
    elif status == 'sending':
        assert first_upgrade['status'] == 'unknown'
    else:
        assert first_upgrade == original
    assert store.one('SELECT * FROM events WHERE id=?', (ordinary['id'],)) == original_ordinary
    assert store.one('SELECT id FROM dm_picker_sessions WHERE id=?', (identifier,))
    assert store.one('PRAGMA user_version')['user_version'] == 16
    live.extensions['meta'].send_message.assert_not_called()


@pytest.mark.parametrize('status', ['queued', 'retry'])
def test_worker_rejects_legacy_menu_without_using_a_sending_slot(live, status):
    enable(live)
    identifier = legacy_menu(live, status)
    assert live.extensions['engine'].process_one()
    store = live.extensions['store']
    assert store.one('SELECT status FROM events WHERE id=?', (identifier,))['status'] == 'skipped'
    assert not store.all('SELECT * FROM attempts')
    live.extensions['meta'].send_message.assert_not_called()
    live.extensions['meta'].comment.assert_not_called()


def test_failed_legacy_menu_cannot_be_manually_retried(live):
    enable(live)
    identifier = legacy_menu(live, 'failed')
    response = live_client(live).post('/api/events/' + identifier + '/retry', json={})
    assert response.status_code == 400
    assert 'removed' in response.json['error']
    assert not live.extensions['engine'].process_one()
    live.extensions['meta'].send_message.assert_not_called()


def test_new_campaign_enquiry_is_not_suppressed_by_old_menu(live):
    enable(live)
    legacy_menu(live)
    message = request('Please share your media kit link and collaboration rates.')
    raw = json.dumps(payload(message)).encode()
    signature = 'sha256=' + hmac.new(b'test-meta-secret', raw, hashlib.sha256).hexdigest()
    response = live.test_client().post('/webhooks/instagram', data=raw,
        content_type='application/json', headers={'X-Hub-Signature-256': signature})
    assert response.status_code == 200
    stored = live.extensions['brands'].store.all('SELECT body FROM messages')
    assert [row['body'] for row in stored] == [message['message']['text']]
    assert not live.extensions['engine'].process_one()
    live.extensions['meta'].send_message.assert_not_called()


def test_identifiable_share_still_replies_after_plain_link_request(live):
    enable(live)
    assert receive(live, request()) == 0
    assert receive(live, item()) == 1
    assert live.extensions['engine'].process_one()
    assert event(live)['status'] == 'accepted'
    assert live.extensions['meta'].send_message.call_count == 1
    assert live.extensions['meta'].send_message.call_args.args[2] == {
        'text': 'Here is the link\n\nhttps://example.com'}
    assert not live.extensions['store'].all("SELECT * FROM events WHERE source='dm_picker'")
