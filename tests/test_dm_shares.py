import hashlib
import hmac
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import dm_shares
from replylane.meta import MetaError
from replylane.store import Store
from test_follow import tap


RULE = {'media_id': 'sample-edit', 'keywords': ['LINK'], 'message': 'Your details',
        'link': 'https://example.com/details', 'dm_share_enabled': True}


def enable(app, follow=False):
    store = app.extensions['store']
    store.execute('UPDATE rules SET dm_share_enabled=1,dm_share_enabled_at=?,require_follow=?',
                  (time.time() - 10, follow))
    store.execute("UPDATE media SET permalink='https://www.instagram.com/reel/AbC_123/'")
    app.extensions['meta'].send_message = Mock(return_value='shared-message')
    app.extensions['meta'].follows = Mock(return_value=False)
    app.extensions['meta'].comment = Mock(side_effect=AssertionError('DM shares must not fetch a comment'))


def item(mid='share-1', person='person-1', attachment=None):
    return {'sender': {'id': person, 'username': 'reader'}, 'recipient': {'id': 'live-account'},
            'timestamp': time.time() * 1000,
            'message': {'mid': mid, 'attachments': [attachment or {
                'type': 'ig_post', 'payload': {'ig_post_media_id': 'sample-edit',
                                             'url': 'https://lookaside.fbsbx.com/ig_messaging_cdn/?asset_id=opaque'}}]}}


def payload(message):
    return {'object': 'instagram', 'entry': [{'id': 'live-account', 'messaging': [message]}]}


def receive(app, message=None):
    return app.extensions['engine'].receive_webhook(payload(message or item()))


def event(app):
    return app.extensions['store'].one("SELECT * FROM events WHERE source='dm_share' ORDER BY received_at LIMIT 1")


@pytest.mark.parametrize('kind', ['ig_post', 'ig_reel', 'reel', 'share'])
def test_share_starts_same_reply_without_keyword_or_comment_lookup(live, kind):
    enable(live)
    message = item()
    message['message']['attachments'][0]['type'] = kind
    assert receive(live, message) == 1
    assert event(live)['status'] == 'queued'
    live.extensions['engine'].process_one()
    assert event(live)['status'] == 'accepted'
    account, recipient, body, token = live.extensions['meta'].send_message.call_args.args
    assert account == 'live-account' and recipient == {'id': 'person-1'}
    assert body == {'text': 'Here is the link\n\nhttps://example.com'}
    assert not live.extensions['meta'].sends
    live.extensions['meta'].comment.assert_not_called()


@pytest.mark.parametrize('url', ['https://www.instagram.com/reel/AbC_123/?igsh=tracking',
                                'https://instagram.com/p/AbC_123', 'https://www.instagram.com/reels/AbC_123/'])
def test_exact_permalink_fallback(live, url):
    enable(live)
    assert receive(live, item(attachment={'type': 'ig_reel', 'payload': {'url': url}})) == 1


@pytest.mark.parametrize('unsupported', [False, True])
def test_standalone_post_link_runs_existing_follow_flow(live, unsupported):
    enable(live, follow=True)
    message = item()
    message['message'] = {'mid': 'pasted-link', 'text': ' https://www.instagram.com/reel/AbC_123/?igsh=tracking ',
                          'is_unsupported': unsupported}
    assert receive(live, message) == 1
    engine, meta = live.extensions['engine'], live.extensions['meta']
    engine.process_one()
    assert event(live)['status'] == 'waiting' and event(live)['flow_step'] == 'check'
    assert 'Here is the link' not in json.dumps(meta.send_message.call_args.args[2])
    meta.follows.assert_not_called()
    tap(live, event(live)['id'])
    meta.follows.return_value = True
    engine.process_one()
    assert event(live)['status'] == 'accepted'
    assert meta.send_message.call_args.args[2]['text'] == 'Here is the link\n\nhttps://example.com'
    assert ingest(live)['status'] == 'skipped'
    assert receive(live, message) == 1
    assert meta.send_message.call_count == 2


@pytest.mark.parametrize('body', [
    'Can you collaborate on https://instagram.com/reel/AbC_123/',
    'https://instagram.com/reel/AbC_123/ Please share your rates',
    'https://instagram.com/reel/AbC_123/?igsh=x please share rates',
    'https://instagram.com/reel/AbC_123/\nhttps://instagram.com/reel/other/',
    'https://instagram.com.evil.test/reel/AbC_123/', 'https://instagram.com/reel/another/',
    'https://instagram.com/yourstudio/', 'https://instagram.com/stories/yourstudio/123/',
    'https://example.com/reel/AbC_123/', 'https://instagram.com@evil.test/reel/AbC_123/',
])
def test_link_fallback_does_not_match_ordinary_messages_or_other_posts(live, body):
    enable(live)
    message = item();message['message'] = {'mid': 'text-link', 'text': body}
    assert receive(live, message) == 0
    assert event(live) is None
    live.extensions['meta'].send_message.assert_not_called()


def test_unsupported_share_is_visible_without_sending_or_reserving_post(live):
    enable(live, follow=True)
    message = item();message['message'] = {'mid': 'unsupported-share', 'is_unsupported': True}
    assert receive(live, message) == receive(live, message) == 0
    store, engine, meta = live.extensions['store'], live.extensions['engine'], live.extensions['meta']
    receipt = store.one("SELECT * FROM events WHERE source='dm_unreadable'")
    assert receipt['status'] == 'skipped' and receipt['media_id'] == '' and not receipt['rule_id']
    assert 'unsupported' in receipt['detail'] and 'separate DM' in receipt['detail']
    assert len(store.all('SELECT * FROM events')) == 1
    assert not engine.process_one()
    meta.send_message.assert_not_called()
    assert not store.all('SELECT * FROM attempts')
    # Meta may later redeliver usable metadata for the same message ID.
    assert receive(live, item(mid='unsupported-share')) == 1
    assert event(live)['status'] == 'queued'
    engine.process_one()
    assert meta.send_message.call_count == 1


def test_unidentified_cdn_share_is_logged_but_not_guessed(live):
    enable(live)
    message = item(attachment={'type':'ig_reel','payload':{'url':'https://lookaside.fbsbx.com/?asset_id=sample-edit'}})
    assert receive(live, message) == 0
    assert event(live) is None
    assert 'without a readable post ID' in live.extensions['store'].one("SELECT detail FROM events WHERE source='dm_unreadable'")['detail']


@pytest.mark.parametrize('state', ['disabled','paused','before_enabled','wrong_account','echo'])
def test_unreadable_receipts_respect_opt_in_and_inbound_boundaries(live,state):
    enable(live)
    store = live.extensions['store'];message = item();message['message']={'mid':'unreadable','is_unsupported':True}
    if state=='disabled':store.execute('UPDATE rules SET dm_share_enabled=0')
    if state=='paused':store.execute('UPDATE rules SET active=0')
    if state=='before_enabled':store.execute('UPDATE rules SET dm_share_enabled_at=?',(time.time()+60,))
    if state=='wrong_account':message['recipient']['id']='another'
    if state=='echo':message['message']['is_echo']=True
    assert receive(live,message)==0
    assert not store.all("SELECT * FROM events WHERE source='dm_unreadable'")


def test_signed_link_fallback_belongs_to_automation_not_campaign_inbox(live):
    enable(live)
    message=item();message['message']={'mid':'standalone-link','text':'https://instagram.com/reel/AbC_123/'}
    raw=json.dumps(payload(message)).encode()
    signature='sha256='+hmac.new(b'test-meta-secret',raw,hashlib.sha256).hexdigest()
    response=live.test_client().post('/webhooks/instagram',data=raw,content_type='application/json',headers={'X-Hub-Signature-256':signature})
    assert response.status_code==200 and event(live)['status']=='queued'
    assert not live.extensions['brands'].store.all('SELECT * FROM deals')


@pytest.mark.parametrize('attachment', [
    {'type': 'ig_post', 'payload': {'ig_post_media_id': 'other-post', 'url': 'https://instagram.com/reel/AbC_123/'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com/reel/abc_123/'}},
    {'type': 'share', 'payload': {'url': 'https://lookaside.fbsbx.com/?asset_id=sample-edit'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com.evil.test/reel/AbC_123/'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com@evil.test/reel/AbC_123/'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com/reel/AbC_123/extra'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com/reel/AbC_123_more/'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://[broken/reel/AbC_123/'}},
    {'type': 'ig_reel', 'payload': {'url': 'https://instagram.com:bad/reel/AbC_123/'}},
    {'type': 'image', 'payload': {'ig_post_media_id': 'sample-edit'}},
    {'type': 'story_mention', 'payload': {'ig_post_media_id': 'sample-edit'}},
    {'type': 'ig_story', 'payload': {'ig_post_media_id': 'sample-edit'}},
    {'type': [], 'payload': {'ig_post_media_id': 'sample-edit'}},
    {'type': 'ig_post', 'payload': None},
    {'type': 'ig_post', 'payload': {'title': 'sample-edit LINK', 'url': None}},
])
def test_unrelated_or_unidentifiable_shares_do_not_trigger(live, attachment):
    enable(live)
    assert receive(live, item(attachment=attachment)) == 0
    assert event(live) is None


@pytest.mark.parametrize('mutation', [
    lambda m: m.update(sender=None), lambda m: m.update(recipient=None), lambda m: m.update(message=None),
    lambda m: m['sender'].update(id=''), lambda m: m['sender'].update(id='live-account'),
    lambda m: m['recipient'].update(id='another-account'), lambda m: m['message'].update(mid=''),
    lambda m: m['message'].update(is_echo=True), lambda m: m['message'].update(is_self=True),
    lambda m: m['message'].update(is_deleted=True), lambda m: m['message'].update(is_unsupported=True),
    lambda m: m['message'].update(quick_reply={'payload': 'something'}), lambda m: m.update(postback={'mid': 'tap'}),
    lambda m: m.update(timestamp=None), lambda m: m.update(timestamp=True),
    lambda m: m.update(timestamp=float('nan')), lambda m: m.update(timestamp=float('inf')),
    lambda m: m.update(timestamp=(time.time() - 86401) * 1000),
    lambda m: m.update(timestamp=(time.time() + 120) * 1000),
    lambda m: m['message'].update(attachments={'payload': {'ig_post_media_id': 'sample-edit'}}),
    lambda m: m['message'].update(attachments=[None, [], 'invalid']),
])
def test_non_inbound_and_malformed_messages_ignored(live, mutation):
    enable(live)
    message = item()
    mutation(message)
    assert receive(live, message) == 0
    assert event(live) is None


@pytest.mark.parametrize('state', ['default', 'paused', 'deleted', 'before_activation', 'before_enabled', 'other_account'])
def test_opt_in_and_activation_boundaries(live, state):
    if state != 'default':
        enable(live)
    store = live.extensions['store']
    if state == 'paused': store.execute('UPDATE rules SET active=0')
    if state == 'deleted': store.execute('DELETE FROM rules')
    if state == 'before_activation': store.execute('UPDATE rules SET activated_at=?', (time.time() + 10,))
    if state == 'before_enabled': store.execute('UPDATE rules SET dm_share_enabled_at=?', (time.time() + 10,))
    if state == 'other_account': store.execute("UPDATE account SET id='another'")
    assert receive(live) == 0
    assert event(live) is None


def test_replayed_shared_attachment_and_repeated_shares_send_once(live):
    enable(live)
    message = item()
    message['message']['attachments'] *= 2
    assert receive(live, message) == receive(live, message) == 1
    assert len(live.extensions['store'].all('SELECT * FROM events')) == 1
    live.extensions['engine'].process_one()
    assert receive(live, item(mid='second-share')) == 1
    assert live.extensions['store'].one("SELECT status FROM events ORDER BY received_at DESC LIMIT 1")['status'] == 'skipped'
    assert live.extensions['engine'].process_one() is False
    assert live.extensions['meta'].send_message.call_count == 1
    assert ingest(live)['status'] == 'skipped'


def test_comment_reservation_prevents_a_second_flow_from_share(live):
    enable(live)
    assert ingest(live)['status'] == 'queued'
    receive(live)
    assert event(live)['status'] == 'skipped'


def test_concurrent_receipts_reserve_one_flow(live):
    enable(live)
    messages = [item(mid='share-' + str(i)) for i in range(8)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda message: receive(live, message), messages))
    assert live.extensions['store'].one("SELECT COUNT(*) n FROM events WHERE status='queued'")['n'] == 1


def test_multiple_shared_posts_start_each_matching_flow_once(live):
    enable(live)
    store = live.extensions['store']
    store.execute("INSERT INTO media VALUES ('second-post','Another reel','VIDEO','','',?)", (time.time(),))
    store.execute('''INSERT INTO rules (id,media_id,keywords,match_mode,message,activated_at,updated_at,dm_share_enabled)
        VALUES ('second-rule','second-post','[]','any','Other details',?,?,1)''', (time.time() - 10,) * 2)
    message = item()
    message['message']['attachments'].extend([
        {'type': 'ig_post', 'payload': {'ig_post_media_id': 'second-post'}},
        {'type': 'share', 'payload': {'ig_post_media_id': 'sample-edit'}},
    ])
    assert receive(live, message) == receive(live, message) == 2
    assert len(store.all('SELECT * FROM events')) == 2
    assert live.extensions['engine'].process_one()
    assert live.extensions['engine'].process_one()
    assert live.extensions['engine'].process_one() is False
    assert live.extensions['meta'].send_message.call_count == 2


def test_replay_after_deletion_does_not_recreate_a_flow(live):
    enable(live)
    message = item()
    receive(live, message)
    live.extensions['store'].execute('DELETE FROM rules')
    assert receive(live, message) == 1
    assert len(live.extensions['store'].all('SELECT * FROM events')) == 1


def test_follow_flow_opens_in_dm_then_checks_and_releases_details(live):
    enable(live, follow=True)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    receive(live)
    engine.process_one()
    eid = event(live)['id']
    assert event(live)['status'] == 'waiting'
    assert meta.send_message.call_args.args[1] == {'id': 'person-1'}
    assert 'Here is the link' not in json.dumps(meta.send_message.call_args.args[2])
    meta.follows.assert_not_called()
    tap(live, eid)
    engine.process_one()
    assert event(live)['status'] == 'waiting'
    assert 'Here is the link' not in json.dumps(meta.send_message.call_args.args[2])
    meta.follows.return_value = True
    tap(live, eid, mid='follow-again')
    engine.process_one()
    assert event(live)['status'] == 'accepted'
    assert meta.send_message.call_args.args[2]['text'] == 'Here is the link\n\nhttps://example.com'


def test_disabling_share_during_follow_lookup_withholds_details(live):
    enable(live, follow=True)
    receive(live)
    engine, meta, store = live.extensions['engine'], live.extensions['meta'], live.extensions['store']
    engine.process_one()
    tap(live, event(live)['id'])
    def disable(*args):
        store.execute('UPDATE rules SET dm_share_enabled=0')
        return True
    meta.follows.side_effect = disable
    engine.process_one()
    assert event(live)['status'] == 'skipped'
    assert meta.send_message.call_count == 1


def test_public_reply_option_never_posts_a_comment_for_dm_share(live):
    enable(live)
    live.extensions['store'].execute('UPDATE rules SET public_reply_enabled=1,public_reply_options=?',
                                     (json.dumps(['Sent!', 'Check your inbox!']),))
    receive(live)
    live.extensions['engine'].process_one()
    assert live.extensions['store'].all('SELECT * FROM public_replies') == []


@pytest.mark.parametrize('change', ['disabled', 'paused', 'deleted', 'restarted', 'expired'])
def test_sending_rechecks_rule_and_response_window(live, change):
    enable(live)
    receive(live)
    store = live.extensions['store']
    if change == 'disabled': store.execute('UPDATE rules SET dm_share_enabled=0')
    if change == 'paused': store.execute('UPDATE rules SET active=0')
    if change == 'deleted': store.execute('DELETE FROM rules')
    if change == 'restarted': store.execute('UPDATE rules SET activated_at=activated_at+1')
    if change == 'expired':
        store.execute('UPDATE rules SET activated_at=?,dm_share_enabled_at=?', (time.time() - 90000,) * 2)
        store.execute('UPDATE events SET created_at=?,rule_activated_at=(SELECT activated_at FROM rules)', (time.time() - 86401,))
    live.extensions['engine'].process_one()
    assert event(live)['status'] == 'skipped'
    live.extensions['meta'].send_message.assert_not_called()


def test_retry_keeps_original_dm_window_and_snapshot(live):
    enable(live)
    engine, meta, store = live.extensions['engine'], live.extensions['meta'], live.extensions['store']
    receive(live)
    original = event(live)
    meta.send_message.side_effect = MetaError('Try later', 'retry')
    engine.process_one()
    assert event(live)['status'] == 'retry'
    store.execute('UPDATE rules SET message=?', ('Changed for future messages',))
    store.execute('UPDATE events SET next_attempt_at=0')
    meta.send_message.side_effect = None
    engine.process_one()
    assert event(live)['created_at'] == original['created_at']
    assert meta.send_message.call_args.args[2]['text'] == original['message']


def test_uncertain_dm_send_is_not_repeated(live):
    enable(live)
    receive(live)
    live.extensions['meta'].send_message.side_effect = MetaError('Unconfirmed', 'unknown')
    live.extensions['engine'].process_one()
    assert event(live)['status'] == 'unknown'
    receive(live, item(mid='second'))
    assert live.extensions['engine'].process_one() is False
    assert live.extensions['meta'].send_message.call_count == 1


def test_existing_send_allowance_applies(live):
    enable(live)
    live.extensions['engine'].config.hourly_limit = 1
    receive(live)
    live.extensions['engine'].process_one()
    receive(live, item(mid='second', person='another-person'))
    assert live.extensions['engine'].process_one() is False
    assert live.extensions['meta'].send_message.call_count == 1


def test_signed_webhook_and_brand_inbox_routing(live):
    enable(live)
    message = item()
    message['message']['text'] = 'Please send the outfit details'
    body = json.dumps(payload(message)).encode()
    client = live.test_client()
    assert client.post('/webhooks/instagram', data=body, content_type='application/json', base_url='https://localhost').status_code == 403
    assert event(live) is None
    signature = 'sha256=' + hmac.new(b'test-meta-secret', body, hashlib.sha256).hexdigest()
    response = client.post('/webhooks/instagram', data=body, content_type='application/json',
                           headers={'X-Hub-Signature-256': signature}, base_url='https://localhost')
    assert response.status_code == 200 and event(live)['status'] == 'queued'
    assert live.extensions['brands'].store.all('SELECT * FROM deals') == []


def test_option_persists_copies_and_cancels_only_shared_flows(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    state = client.get('/api/state').json
    assert state['rules'][0]['dm_share_enabled'] is True
    stamp = sandbox.extensions['store'].one('SELECT dm_share_enabled_at FROM rules')['dm_share_enabled_at']
    result = client.post('/api/simulate/share', json={'media_id': 'sample-edit', 'username': 'shared_reader'})
    assert result.status_code == 200 and result.json['status'] == 'queued'
    comment = ingest(sandbox)
    # Older clients omitting the new setting preserve the saved choice and activation.
    old_client = {k: v for k, v in RULE.items() if k != 'dm_share_enabled'}
    assert client.post('/api/rules', json=old_client).status_code == 200
    assert sandbox.extensions['store'].one('SELECT dm_share_enabled_at FROM rules')['dm_share_enabled_at'] == stamp
    copied = client.post('/api/rules/' + rid + '/duplicate', json={'media_ids': ['sample-morning', 'sample-guide']})
    assert copied.status_code == 201
    assert all(r['dm_share_enabled'] for r in client.get('/api/state').json['rules'])
    assert client.post('/api/rules', json={**RULE, 'dm_share_enabled': False}).status_code == 200
    store = sandbox.extensions['store']
    assert store.one('SELECT status FROM events WHERE id=?', (result.json['id'],))['status'] == 'skipped'
    assert store.one('SELECT status FROM events WHERE id=?', (comment['id'],))['status'] == 'queued'
    assert client.post('/api/simulate/share', json={'media_id': 'sample-edit'}).status_code == 400


@pytest.mark.parametrize('value', [None, 0, 1, 'false', [], {}])
def test_setting_requires_a_boolean(client, value):
    assert client.post('/api/rules', json={**RULE, 'dm_share_enabled': value}).status_code == 400


def test_simulator_runs_shared_follow_flow(sandbox, client):
    assert client.post('/api/rules', json={**RULE, 'require_follow': True}).status_code == 200
    eid = client.post('/api/simulate/share', json={'media_id': 'sample-edit'}).json['id']
    sandbox.extensions['engine'].process_one()
    assert client.post('/api/simulate/follow', json={'event_id': eid, 'following': True}).status_code == 200
    sandbox.extensions['engine'].process_one()
    assert event(sandbox)['status'] == 'accepted'


def test_live_requires_messaging_setup_and_rejects_simulator(live):
    client = live.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True
        session['csrf'] = 'test-csrf'
    kwargs = {'base_url': 'https://localhost', 'headers': {'X-CSRF-Token': 'test-csrf'}}
    assert client.post('/api/rules', json=RULE, **kwargs).status_code == 400
    live.extensions['store'].set_setting('follow_app_ready', True)
    live.extensions['store'].set_setting('follow_account_ready', True)
    assert client.post('/api/rules', json=RULE, **kwargs).status_code == 200
    assert client.post('/api/simulate/share', json={'media_id': 'sample-edit'}, **kwargs).status_code == 403


def test_additive_migration_keeps_existing_automation_off(tmp_path):
    path = tmp_path / 'old.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE rules (id TEXT PRIMARY KEY,media_id TEXT NOT NULL UNIQUE,
            keywords TEXT NOT NULL,match_mode TEXT NOT NULL,message TEXT NOT NULL,link TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,activated_at REAL NOT NULL,updated_at REAL NOT NULL);
            INSERT INTO rules VALUES ('old','post','["link"]','keywords','Keep me','',1,100,100);''')
    store = Store(path)
    row = store.one('SELECT * FROM rules')
    assert row['message'] == 'Keep me' and row['dm_share_enabled'] == 0 and row['dm_share_enabled_at'] is None
    assert Store(path).one('SELECT * FROM rules') == row
