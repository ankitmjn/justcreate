"""All identities are synthetic. Every Instagram read and write is mocked."""
import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import time
import uuid

import pytest

from replylane import demo_mode, dm_shares, follow, older_invites, public_replies
from replylane.config import Settings
from replylane.meta import MetaClient, MetaError
from replylane.web import create_app

ACCOUNT, PERSON, POST = '1000001', '2000001', '3000001'
USERNAME = 'synthetic_demo_person'


class DemoMeta(MetaClient):
    def __init__(self, config):
        super().__init__(config)
        self.details, self.sends, self.reads = {}, [], []
        self.callback = None
        self.error = None

    def request(self, *args, **kwargs):
        raise AssertionError('Real API requests are forbidden in this test')

    def demo_comment(self, comment_id, token):
        self.reads.append(comment_id)
        if self.callback:
            callback, self.callback = self.callback, None
            callback()
        return copy.deepcopy(self.details.get(comment_id, {}))

    def comment(self, comment_id, token, **kwargs):
        return {'timestamp': time.time()}

    def send(self, account, comment, message, token, **kwargs):
        self.sends.append(('private', account, comment, message))
        if self.error:
            raise self.error
        return 'sent-' + comment

    def send_message(self, *args, **kwargs):
        self.sends.append(('message', args))
        return 'sent-message'

    def reply_to_comment(self, comment, message, token, **kwargs):
        self.sends.append(('public', comment, message))
        return 'public-' + comment

    def comments(self, *args, **kwargs):
        raise AssertionError('Demo comments cannot be recovered in a bulk scan')


@pytest.fixture
def demo(tmp_path):
    config = Settings(mode='live', data_dir=tmp_path, secret='synthetic-demo-test-secret-long-enough',
                      admin_password='synthetic-test-password', base_url='http://localhost',
                      meta_app_id='4000001', meta_app_secret='synthetic-webhook-secret')
    meta = DemoMeta(config)
    app = create_app(config, start_worker=False, meta_client=meta)
    app.testing = True
    store = app.extensions['store']
    store.execute('INSERT INTO account(singleton,id,username,token,status,connected_at,subscribed) VALUES(1,?,?,?,\'connected\',?,1)',
                  (ACCOUNT, 'synthetic_creator', meta.encrypt('synthetic-token'), time.time()))
    for mid in (POST, '3000002', '3000003'):
        store.execute('INSERT INTO media VALUES(?,?,\'VIDEO\',\'\',?,?)',
                      (mid, 'Synthetic demo post ' + mid, 'https://www.instagram.com/reel/' + mid + '/', time.time()))
    client = app.test_client()
    csrf = client.get('/api/session').json['csrf']
    login = client.post('/api/login', json={'password': config.admin_password}, headers={'X-CSRF-Token': csrf})
    assert login.status_code == 200
    client.environ_base['HTTP_X_CSRF_TOKEN'] = login.json['csrf']
    return app, client, store, app.extensions['engine'], meta


def settings(**changes):
    return dict(username=USERNAME, media_id=POST, match_mode='keywords', keywords=['demo'],
                message='Synthetic demo response', link='https://example.com/demo',
                public_reply_enabled=True, public_reply_options=['Check your messages.', 'Sent the demo details.'], **changes)


def save(demo, **changes):
    response = demo[1].put('/api/demo', json={**settings(), **changes})
    assert response.status_code == 200, response.json
    return response.json


def deliver(demo, cid='5000001', sender=PERSON, username=USERNAME, media=POST, created=None,
            signed=True, raw_change=None, graph_change=None):
    app, client, store, engine, meta = demo
    value = {'id': cid, 'from': {'id': sender, 'username': username}, 'media': {'id': media}, 'text': 'DEMO please'}
    if raw_change:
        raw_change(value)
    details = copy.deepcopy(value)
    details['timestamp'] = datetime.fromtimestamp(time.time() if created is None else created, timezone.utc).isoformat()
    if graph_change:
        graph_change(details)
    meta.details[cid] = details
    body = json.dumps({'object': 'instagram', 'entry': [{'id': ACCOUNT, 'time': int(time.time()),
                       'changes': [{'field': 'comments', 'value': value}]}]}).encode()
    signature = 'sha256=' + hmac.new(engine.config.meta_app_secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post('/webhooks/instagram', data=body, content_type='application/json',
                       headers={'X-Hub-Signature-256': signature if signed else 'invalid'})


def enable(demo):
    save(demo)
    before = demo[2].all('SELECT * FROM events ORDER BY id')
    assert deliver(demo).status_code == 200
    assert demo_mode.process_receipt(demo[3])
    assert demo[2].all('SELECT * FROM events ORDER BY id') == before
    state = demo[1].get('/api/demo').json
    assert state['identity_verified'] and not state['enabled']
    result = demo[1].post('/api/demo/enabled', json={'enabled': True, 'revision': state['revision']})
    assert result.status_code == 200, result.json
    return result.json


def queued(demo):
    enable(demo)
    assert deliver(demo, '5000002').status_code == 200
    assert demo_mode.process_receipt(demo[3])
    return demo[2].one("SELECT * FROM events WHERE source='demo_webhook'")


def test_default_off_requires_authorized_workspace_and_csrf(demo):
    app, client, store, engine, meta = demo
    assert client.get('/api/demo').json['enabled'] is False
    stranger = app.test_client()
    assert stranger.get('/api/demo').status_code == 401
    assert stranger.put('/api/demo', json=settings()).status_code == 401
    assert client.put('/api/demo', json=settings(), headers={'X-CSRF-Token': ''}).status_code == 403
    assert client.put('/api/demo', json=settings(), headers={'Origin': 'https://elsewhere.invalid'}).status_code == 403
    assert not store.one('SELECT * FROM demo_config') and not meta.sends


def test_settings_cannot_forge_identity_or_enable_early(demo):
    state = save(demo, sender_id=PERSON, verified_at=time.time(), identity_verified=True)
    assert not state['identity_verified']
    result = demo[1].post('/api/demo/enabled', json={'enabled': True, 'revision': state['revision']})
    assert result.status_code == 400 and not demo[4].sends
    assert demo[1].put('/api/demo', json={**settings(), 'enabled': True}).status_code == 400


def test_verified_binding_and_new_comment_produce_only_matching_replies(demo):
    event = queued(demo)
    assert event and event['sender_id'] == PERSON
    assert demo[3].process_one()
    assert demo[3].process_public_reply()
    assert [send[0] for send in demo[4].sends] == ['private', 'public']
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'accepted'
    state = demo[1].get('/api/demo').json
    assert 'sender_id' not in state and 'verified_at' not in state
    assert not demo[1].get('/api/state').json['rules']


@pytest.mark.parametrize('sender,username', [('2000002', 'another_person'), ('2000002', 'synthetic_demo_person.fake'),
                                           (None, USERNAME), ('', USERNAME), ('None', USERNAME),
                                           (PERSON, None), (PERSON, ''), (PERSON, 'another_person')])
def test_nonmatching_and_missing_identity_never_enqueue(demo, sender, username):
    enable(demo)
    deliver(demo, '5000002', sender=sender, username=username)
    assert not demo_mode.process_receipt(demo[3])
    assert not demo[2].all('SELECT * FROM events') and not demo[4].sends


def test_display_name_and_keyword_alone_cannot_verify(demo):
    save(demo)
    deliver(demo, raw_change=lambda value: value.update({'from': {'id': PERSON, 'name': USERNAME}}))
    assert not demo_mode.process_receipt(demo[3])
    assert not demo[1].get('/api/demo').json['identity_verified']


def test_unsigned_and_internal_unverified_webhooks_cannot_bind(demo):
    save(demo)
    assert deliver(demo, signed=False).status_code == 403
    demo[3].receive_webhook({'object': 'instagram', 'entry': [{'id': ACCOUNT, 'changes': [{'field': 'comments',
        'value': {'id': '5000002', 'from': {'id': PERSON, 'username': USERNAME}, 'media': {'id': POST},
                  'text': 'demo', 'signature_verified': True}}]}]})
    assert not demo_mode.process_receipt(demo[3])
    assert not demo[1].get('/api/demo').json['identity_verified']


@pytest.mark.parametrize('field', ['from', 'media', 'timestamp', 'id'])
def test_graph_lookup_must_confirm_all_identity_fields(demo, field):
    save(demo)
    deliver(demo, graph_change=lambda value: value.pop(field))
    assert demo_mode.process_receipt(demo[3])
    assert not demo[1].get('/api/demo').json['identity_verified']
    assert not demo[2].all('SELECT * FROM events')


@pytest.mark.parametrize('change', [lambda v: v['from'].update(id='2000002'),
                                  lambda v: v['from'].update(username='another_person'),
                                  lambda v: v['media'].update(id='3000002'),
                                  lambda v: v.update(id='5000099'),
                                  lambda v: v.update(timestamp='not a time'),
                                  lambda v: v.update(parent_id='6000001')])
def test_mismatched_graph_evidence_blocks_before_enqueue(demo, change):
    enable(demo)
    deliver(demo, '5000002', graph_change=change)
    assert demo_mode.process_receipt(demo[3])
    assert not demo[2].all('SELECT * FROM events') and not demo[4].sends


def test_old_comment_replayed_after_enable_is_not_new(demo):
    state = enable(demo)
    deliver(demo, '5000002', created=time.time() - 3600)
    assert demo_mode.process_receipt(demo[3])
    deliver(demo, '5000001')  # The original verification receipt is never a send trigger.
    assert not demo_mode.process_receipt(demo[3])
    assert not demo[2].all('SELECT * FROM events')


def test_scope_changes_and_ambiguous_binding_fail_closed(demo):
    event = queued(demo)
    deliver(demo, '5000003', sender='2000099')
    assert demo[1].get('/api/demo').json['status'] == 'identity_ambiguous'
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'skipped'
    demo[3].process_one()
    assert not demo[4].sends


def test_app_scope_change_blocks_delivery(demo):
    event = queued(demo)
    demo[3].config.meta_app_id = '4000099'
    assert demo[3].process_one()
    assert not demo[4].sends


def test_connected_account_change_blocks_delivery(demo):
    queued(demo)
    demo[2].execute("UPDATE account SET id='1000099' WHERE singleton=1")
    assert demo[3].process_one()
    assert not demo[4].sends


@pytest.mark.parametrize('phase', ['verify', 'reply'])
@pytest.mark.parametrize('scope', ['account', 'app'])
def test_connection_change_during_receipt_read_cannot_verify_or_enqueue(demo, phase, scope):
    if phase == 'reply':
        enable(demo)
    else:
        save(demo)
    deliver(demo, '5000002')
    def change_connection():
        if scope == 'account':
            demo[2].execute("UPDATE account SET id='1000099' WHERE singleton=1")
        else:
            demo[3].config.meta_app_id = '4000099'
    demo[4].callback = change_connection
    assert demo_mode.process_receipt(demo[3])
    state = demo[1].get('/api/demo').json
    assert not state['enabled'] and not state['identity_verified']
    assert state['status'] == 'connection_changed'
    assert not demo[2].all('SELECT * FROM events') and not demo[4].sends


def test_provider_time_in_the_future_cannot_qualify(demo):
    enable(demo)
    deliver(demo, '5000002', created=time.time() + 5)
    assert demo_mode.process_receipt(demo[3])
    assert not demo[2].all('SELECT * FROM events') and not demo[4].sends


@pytest.mark.parametrize('action', ['disable', 'username', 'post', 'copy'])
def test_changes_invalidate_private_public_and_retry_jobs(demo, action):
    event = queued(demo)
    store, client = demo[2], demo[1]
    store.execute("UPDATE events SET status='failed' WHERE id=?", (event['id'],))
    store.execute("UPDATE public_replies SET status='failed' WHERE event_id=?", (event['id'],))
    old = client.get('/api/demo').json
    if action == 'disable':
        result = client.post('/api/demo/enabled', json={'enabled': False, 'revision': old['revision']})
        assert result.status_code == 200
    else:
        save(demo, **({'username': 'second_synthetic_user'} if action == 'username' else
                      {'media_id': '3000002'} if action == 'post' else {'message': 'Changed synthetic reply'}))
    assert client.post('/api/events/' + event['id'] + '/retry').status_code == 400
    assert client.post('/api/events/' + event['id'] + '/public-reply/retry').status_code == 400
    assert not demo[3].process_one() and not demo[3].process_public_reply() and not demo[4].sends
    assert client.post('/api/demo/enabled', json={'enabled': True, 'revision': old['revision']}).status_code == 400


def test_disable_between_comment_lookup_and_send_blocks_response(demo):
    event = queued(demo)
    current = demo[1].get('/api/demo').json
    demo[4].callback = lambda: demo_mode.set_enabled(demo[3], {'enabled': False, 'revision': current['revision']})
    assert demo[3].process_one()
    assert not demo[4].sends


def test_public_reply_rechecks_identity_after_private_reply(demo):
    event = queued(demo)
    assert demo[3].process_one()
    demo[4].details[event['comment_id']]['from']['id'] = '2000099'
    assert demo[3].process_public_reply()
    assert [x[0] for x in demo[4].sends] == ['private']
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'accepted'


def test_retry_rechecks_current_identity(demo):
    event = queued(demo)
    demo[4].error = MetaError('Synthetic retry', 'retry')
    assert demo[3].process_one()
    demo[4].error = None
    demo[4].details[event['comment_id']].pop('from')
    demo[2].execute('UPDATE events SET next_attempt_at=0 WHERE id=?', (event['id'],))
    assert demo[3].process_one()
    assert len(demo[4].sends) == 1


def test_used_campaign_posts_and_queued_jobs_are_preserved(demo):
    app, client, store, engine, meta = demo
    regular = client.post('/api/rules', json={**settings(), 'media_id': '3000002', 'public_reply_enabled': False})
    assert regular.status_code == 200
    engine.ingest(ACCOUNT, '7000001', '3000002', '2000002', 'ordinary_person', 'demo', time.time())
    before_rule = store.one('SELECT * FROM rules WHERE id=?', (regular.json['id'],))
    before_event = store.one('SELECT * FROM events WHERE comment_id=?', ('7000001',))
    assert client.put('/api/demo', json={**settings(), 'media_id': '3000002'}).status_code == 400
    state = save(demo)
    assert store.one('SELECT * FROM rules WHERE id=?', (regular.json['id'],)) == before_rule
    assert store.one('SELECT * FROM events WHERE comment_id=?', ('7000001',)) == before_event
    assert engine.process_one()
    assert meta.sends[0][2] == '7000001'
    assert client.post('/api/demo/enabled', json={'enabled': False, 'revision': state['revision']}).status_code == 200


def test_verified_demo_uses_next_slot_without_changing_existing_jobs_or_order(demo):
    app, client, store, engine, meta = demo
    result = client.post('/api/rules', json={**settings(), 'media_id': '3000002', 'public_reply_enabled': False})
    assert result.status_code == 200
    for cid, sender, source in [('7000001', '2000002', 'reconciliation'), ('7000002', '2000003', 'webhook')]:
        engine.ingest(ACCOUNT, cid, '3000002', sender, 'synthetic_other', 'demo', time.time(), source=source)
    ordinary = store.all("SELECT * FROM events WHERE demo_revision='' ORDER BY id")
    event = queued(demo)
    assert engine.process_one()
    assert [s[2] for s in meta.sends] == [event['comment_id']]
    assert store.all("SELECT * FROM events WHERE demo_revision='' ORDER BY id") == ordinary
    assert engine.process_one() and engine.process_one()
    assert [s[2] for s in meta.sends] == [event['comment_id'], '7000002', '7000001']


@pytest.mark.parametrize('limit', ['provider_pause', 'hourly_allowance'])
def test_demo_priority_does_not_bypass_sending_limits(demo, limit):
    event = queued(demo)
    app, client, store, engine, meta = demo
    if limit == 'provider_pause':
        store.set_setting('meta_quota_pauses', {'app': {'until': time.time() + 600, 'scope': 'app'}})
    else:
        engine.config.hourly_limit = 1
        store.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES(?,?,?)',
                      ('synthetic-other-send', ACCOUNT, time.time()))
    assert not engine.process_one()
    assert not meta.sends
    saved = store.one('SELECT status,attempts FROM events WHERE id=?', (event['id'],))
    assert saved['status'] in ('queued', 'retry') and saved['attempts'] == 0


def test_existing_inactive_campaign_cannot_be_repurposed(demo):
    response = demo[1].post('/api/rules', json=settings())
    demo[1].patch('/api/rules/' + response.json['id'], json={'active': False})
    assert demo[1].put('/api/demo', json=settings()).status_code == 400


def test_ignored_comments_do_not_hide_unused_post_or_get_replayed(demo):
    app, client, store, engine, meta = demo
    for cid, sender in [('7000001', PERSON), ('7000002', ACCOUNT)]:
        engine.ingest(ACCOUNT, cid, POST, sender, USERNAME, 'demo', time.time() - 86400)
    old_events = store.all('SELECT * FROM events ORDER BY id')
    assert all(e['status'] == 'skipped' and not e['rule_id'] for e in old_events)
    assert POST in {p['id'] for p in client.get('/api/demo').json['posts']}
    event = queued(demo)
    assert engine.process_one() and engine.process_public_reply()
    assert [(x[0], x[2] if x[0] == 'private' else x[1]) for x in meta.sends] == [
        ('private', event['comment_id']), ('public', event['comment_id'])]
    assert all(store.one('SELECT * FROM events WHERE id=?', (old['id'],)) == old for old in old_events)
    assert len(store.all('SELECT * FROM events')) == 3


@pytest.mark.parametrize('evidence', [
    'queued', 'retry', 'waiting', 'failed', 'blocked', 'sending', 'accepted', 'unknown', 'resolved',
    'deleted_rule', 'rule_activated_at', 'message', 'message_id', 'attempts', 'started_at', 'accepted_at',
    'follow', 'earlier', 'other_source', 'attempt_record', 'public_job', 'follow_interaction', 'dm_request',
])
def test_campaign_or_delivery_evidence_still_hides_post_and_blocks_save(demo, evidence):
    app, client, store, engine, meta = demo
    event = engine.ingest(ACCOUNT, '7000001', POST, PERSON, USERNAME, 'demo', time.time() - 86400)
    eid = event['id']
    if evidence in ('queued', 'retry', 'waiting', 'failed', 'blocked', 'sending', 'accepted', 'unknown', 'resolved'):
        store.execute('UPDATE events SET status=? WHERE id=?', (evidence, eid))
    elif evidence == 'deleted_rule':
        store.execute("UPDATE events SET rule_id='deleted-campaign' WHERE id=?", (eid,))
    elif evidence in ('rule_activated_at', 'started_at', 'accepted_at'):
        store.execute('UPDATE events SET ' + evidence + '=? WHERE id=?', (time.time(), eid))
    elif evidence in ('message', 'message_id'):
        store.execute('UPDATE events SET ' + evidence + "='synthetic' WHERE id=?", (eid,))
    elif evidence == 'attempts':
        store.execute('UPDATE events SET attempts=1 WHERE id=?', (eid,))
    elif evidence == 'follow':
        store.execute('UPDATE events SET require_follow=1 WHERE id=?', (eid,))
    elif evidence == 'earlier':
        store.execute("UPDATE events SET earlier_preview_id='synthetic-preview' WHERE id=?", (eid,))
    elif evidence == 'other_source':
        store.execute("UPDATE events SET source='dm_share' WHERE id=?", (eid,))
    elif evidence == 'attempt_record':
        store.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES(?,?,?)', (eid, ACCOUNT, time.time()))
    elif evidence == 'public_job':
        with store.connect() as db:
            public_replies.enqueue(db, eid, ['Synthetic acknowledgement'], time.time())
    elif evidence == 'follow_interaction':
        store.execute('INSERT INTO follow_interactions(id,event_id,happened_at) VALUES(?,?,?)', ('synthetic-tap', eid, time.time()))
    elif evidence == 'dm_request':
        store.execute('INSERT INTO dm_requests(id,account_id,sender_id,happened_at,text,event_id,next_attempt_at) VALUES(?,?,?,?,?,?,?)',
                      ('synthetic-request', ACCOUNT, PERSON, time.time(), 'demo', eid, time.time()))
    before = store.one('SELECT * FROM events WHERE id=?', (eid,))
    assert POST not in {p['id'] for p in client.get('/api/demo').json['posts']}
    assert client.put('/api/demo', json=settings()).status_code == 400
    assert store.one('SELECT * FROM events WHERE id=?', (eid,)) == before
    assert not store.one('SELECT * FROM demo_config') and not meta.sends


def test_normal_campaign_api_cannot_edit_copy_resume_or_delete_demo_rule(demo):
    save(demo)
    rid = demo[2].one('SELECT rule_id FROM demo_config')['rule_id']
    assert demo[1].post('/api/rules', json=settings()).status_code == 400
    assert demo[1].post('/api/rules/' + rid + '/duplicate', json={'media_id': '3000002'}).status_code == 400
    assert demo[1].patch('/api/rules/' + rid, json={'active': True}).status_code == 400
    assert demo[1].delete('/api/rules/' + rid, json={'confirm': 'delete'}).status_code == 400
    assert demo[1].post('/api/rules/' + rid + '/earlier-comments').status_code == 400


@pytest.mark.parametrize('source', ['reconciliation', 'earlier_comments', 'webhook', 'dm_share'])
def test_direct_ingest_and_recovery_cannot_create_demo_jobs(demo, source):
    enable(demo)
    assert demo[3].ingest(ACCOUNT, '5000002', POST, PERSON, USERNAME, 'demo', time.time(), source=source) is None
    demo[3].reconcile()
    assert not demo[2].all('SELECT * FROM events')


def test_shares_followups_and_old_invites_cannot_send_demo(demo):
    event = queued(demo)
    app, client, store, engine, meta = demo
    account = store.one('SELECT * FROM account')
    rule = store.one('SELECT * FROM rules WHERE id=?', (event['rule_id'],))
    # Even accidentally changed rule flags cannot bypass the dedicated policy.
    store.execute('UPDATE rules SET require_follow=1,dm_share_enabled=1 WHERE id=?', (rule['id'],))
    assert dm_shares.receive(store, ACCOUNT, {'sender': {'id': PERSON, 'username': USERNAME},
        'recipient': {'id': ACCOUNT}, 'timestamp': time.time(),
        'message': {'mid': 'synthetic-share', 'text': 'https://www.instagram.com/reel/' + POST + '/'}}) == []
    store.execute("UPDATE events SET require_follow=1,flow_step='check',status='waiting',message_id='synthetic-opening' WHERE id=?", (event['id'],))
    assert not follow.receive_interaction(store, ACCOUNT, {'sender': {'id': PERSON}, 'recipient': {'id': ACCOUNT},
        'timestamp': time.time(), 'postback': {'mid': 'synthetic-tap', 'payload': 'replylane:follow:' + event['id']}})
    with engine.operation_lock:
        follow.process_follow(engine, event, account, rule, 'synthetic-token')
        dm_shares.process(engine, event, account, 'synthetic-token')
    with store.connect() as db:
        assert not older_invites.eligible(db, event, ACCOUNT)
    assert not meta.sends


def test_missing_demo_tag_cannot_turn_reserved_post_into_regular_send(demo):
    event = queued(demo)
    demo[2].execute("UPDATE events SET demo_revision='',source='webhook' WHERE id=?", (event['id'],))
    assert demo[3].process_one()
    assert not demo[4].sends


def test_beta_workspace_isolation_and_signed_webhook_routing(tmp_path):
    from replylane.beta import create_beta_app
    from test_beta import join
    configuration = Settings(mode='live', data_dir=tmp_path, secret='synthetic-beta-secret-long-enough',
                             admin_password='synthetic-owner-password', base_url='https://localhost',
                             meta_app_id='4000001', meta_app_secret='synthetic-beta-webhook-secret')
    gateway = create_beta_app(configuration, start_worker=False, meta_factory=DemoMeta)
    try:
        alice, _, app_a = join(gateway, 'alice@example.com', 'Alice')
        bob, _, app_b = join(gateway, 'bob@example.com', 'Bob')
        store = app_a.extensions['store']
        meta = app_a.extensions['meta']
        store.execute("INSERT INTO account(singleton,id,username,token,status,connected_at) VALUES(1,?,?,?,'connected',?)",
                      (ACCOUNT, 'synthetic_creator', meta.encrypt('synthetic-token'), time.time()))
        store.execute("INSERT INTO media VALUES(?,?,'VIDEO','','',?)", (POST, 'Synthetic private post', time.time()))
        assert alice.put('/api/demo', json=settings()).status_code == 200
        assert alice.get('/api/demo').json['username'] == USERNAME
        assert bob.get('/api/demo?workspace=owner').json['username'] == ''
        value = {'id': '5000001', 'from': {'id': PERSON, 'username': USERNAME}, 'media': {'id': POST}, 'text': 'demo'}
        meta.details['5000001'] = dict(value, timestamp=datetime.now(timezone.utc).isoformat())
        body = json.dumps({'object': 'instagram', 'entry': [{'id': ACCOUNT,
                           'changes': [{'field': 'comments', 'value': value}]}]}).encode()
        signature = 'sha256=' + hmac.new(configuration.meta_app_secret.encode(), body, hashlib.sha256).hexdigest()
        assert alice.post('/webhooks/instagram', data=body, content_type='application/json',
                          headers={'X-Hub-Signature-256': signature}).status_code == 200
        assert demo_mode.process_receipt(app_a.extensions['engine'])
        assert alice.get('/api/demo').json['identity_verified']
        assert not bob.get('/api/demo').json['identity_verified']
        assert not app_b.extensions['store'].all('SELECT * FROM demo_receipts')
        assert not gateway.owner.extensions['store'].all('SELECT * FROM demo_receipts')
    finally:
        gateway.stop()


def test_failed_demo_public_retry_cannot_be_revived_after_change(demo):
    event = queued(demo)
    demo[3].process_one()
    demo[2].execute("UPDATE public_replies SET status='failed' WHERE event_id=?", (event['id'],))
    save(demo, message='New synthetic text')
    assert demo[1].post('/api/events/' + event['id'] + '/public-reply/retry').status_code == 400
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'accepted'
    assert not demo[3].process_public_reply()
    assert len(demo[4].sends) == 1


def test_public_send_reentrant_disable_during_identity_read(demo):
    event = queued(demo)
    demo[3].process_one()
    current = demo[1].get('/api/demo').json
    demo[4].callback = lambda: demo_mode.set_enabled(demo[3], {'enabled': False, 'revision': current['revision']})
    demo[3].process_public_reply()
    assert len(demo[4].sends) == 1


def test_duplicate_delivery_and_verification_receipts_do_not_replay(demo):
    event = queued(demo)
    original = copy.deepcopy(demo[4].details['5000002'])
    deliver(demo, '5000002')
    demo[4].details['5000002'] = original
    assert not demo_mode.process_receipt(demo[3])
    demo[3].process_one()
    deliver(demo, '5000003')
    assert demo_mode.process_receipt(demo[3])
    assert len(demo[2].all('SELECT * FROM events')) == 1
    assert len(demo[4].sends) == 1


def test_late_retry_result_cannot_revive_cancelled_demo_jobs(demo):
    event = queued(demo)
    current = demo[1].get('/api/demo').json
    demo_mode.set_enabled(demo[3], {'enabled': False, 'revision': current['revision']})
    demo[3].finish(event['id'], 'retry', 'Synthetic late failure', next_attempt_at=0)
    public_replies.finish(demo[2], event['id'], 'retry', 'Synthetic late failure', next_attempt_at=0)
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'skipped'
    assert demo[2].one('SELECT status FROM public_replies WHERE event_id=?', (event['id'],))['status'] == 'skipped'
    assert not demo[3].process_one() and not demo[3].process_public_reply()
    assert not demo[4].sends


def test_demo_cancellation_preserves_uncertain_send_history(demo):
    event = queued(demo)
    demo[2].execute("UPDATE events SET status='sending' WHERE id=?", (event['id'],))
    demo[2].execute("UPDATE public_replies SET status='sending' WHERE event_id=?", (event['id'],))
    current = demo[1].get('/api/demo').json
    demo_mode.set_enabled(demo[3], {'enabled': False, 'revision': current['revision']})
    demo[3].finish(event['id'], 'retry', 'Synthetic late failure')
    public_replies.finish(demo[2], event['id'], 'retry', 'Synthetic late failure')
    assert demo[2].one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'unknown'
    assert demo[2].one('SELECT status FROM public_replies WHERE event_id=?', (event['id'],))['status'] == 'unknown'
