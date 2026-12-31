import json
import time
from unittest.mock import Mock, patch

import pytest

from conftest import ingest
from replylane.engine import Engine
from replylane.meta import MetaError
from replylane.store import Store
from test_follow import tap


OPTIONS = ['Check your DMs 💌', 'Just sent you a message ✨', 'A little note is waiting in your inbox!']
RULE = {'media_id': 'sample-edit', 'keywords': ['link'], 'message': 'Here are the details',
        'public_reply_enabled': True, 'public_reply_options': OPTIONS}


def enable(app, follow=False):
    app.extensions['store'].execute('UPDATE rules SET public_reply_enabled=1,public_reply_options=?,require_follow=?', (json.dumps(OPTIONS), follow))
    app.extensions['meta'].reply_to_comment = Mock(return_value='public-1')


def task(app, eid):
    return app.extensions['store'].one('SELECT * FROM public_replies WHERE event_id=?', (eid,))


def test_default_off_and_options_saved_per_post(client):
    basic = {key: value for key, value in RULE.items() if not key.startswith('public_')}
    assert client.post('/api/rules', json=basic).status_code == 200
    assert client.get('/api/state').json['rules'][0]['public_reply_enabled'] is False
    assert client.post('/api/rules', json=RULE).status_code == 200
    assert client.post('/api/rules', json={**basic, 'media_id': 'sample-morning'}).status_code == 200
    by_post = {r['media_id']: r for r in client.get('/api/state').json['rules']}
    assert by_post['sample-edit']['public_reply_options'] == OPTIONS
    assert by_post['sample-morning']['public_reply_enabled'] is False
    assert client.post('/api/rules', json=basic).status_code == 200
    assert next(r for r in client.get('/api/state').json['rules'] if r['media_id'] == 'sample-edit')['public_reply_enabled'] is True


@pytest.mark.parametrize('overrides', [
    {'public_reply_enabled': 'true'}, {'public_reply_options': None}, {'public_reply_options': 'hello'},
    {'public_reply_options': []}, {'public_reply_options': ['Only one']}, {'public_reply_options': ['Hi', ' hi ']},
    {'public_reply_options': ['Hi', '']}, {'public_reply_options': ['Hi', 1]},
    {'public_reply_options': ['x' * 501, 'Hi']}, {'public_reply_options': ['💌' * 251, 'Hi']},
    {'public_reply_options': ['Hi', '\ud800']}, {'public_reply_options': ['Hi', '\x00test']},
    {'public_reply_options': [str(i) for i in range(11)]},
])
def test_invalid_options_do_not_change_rules(client, overrides):
    result = client.post('/api/rules', json={**RULE, **overrides})
    assert result.status_code == 400
    assert client.get('/api/state').json['rules'] == []


def test_maximum_unicode_options(client):
    options = ['💌' * 250, 'न' * 500] + [str(i) for i in range(8)]
    assert client.post('/api/rules', json={**RULE, 'public_reply_options': options}).status_code == 200
    assert client.get('/api/state').json['rules'][0]['public_reply_options'] == options


def test_waits_for_dm_then_posts_selected_reply_once(live):
    enable(live)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    with patch('replylane.public_replies.secrets.choice', return_value=OPTIONS[1]) as choice:
        eid = ingest(live)['id']
        assert ingest(live)['id'] == eid
        choice.assert_called_once_with(OPTIONS)
    assert task(live, eid)['text'] == OPTIONS[1]
    assert not engine.process_public_reply()
    assert task(live, eid)['status'] == 'waiting'
    engine.process_one()
    assert engine.process_public_reply()
    meta.reply_to_comment.assert_called_once_with('comment-1', OPTIONS[1], 'test-access-token', immediate=True)
    assert task(live, eid)['reply_id'] == 'public-1'
    assert not engine.process_public_reply()
    assert ingest(live, comment_id='same-person-second-comment')['status'] == 'skipped'
    assert live.extensions['store'].one('SELECT COUNT(*) AS n FROM public_replies')['n'] == 1


def test_distinct_comments_can_choose_different_options(live):
    enable(live)
    with patch('replylane.public_replies.secrets.choice', side_effect=OPTIONS):
        ids = [ingest(live, comment_id=f'c{i}', sender=f'p{i}')['id'] for i in range(3)]
    assert [task(live, eid)['text'] for eid in ids] == OPTIONS


@pytest.mark.parametrize('comment,sender,created', [('unrelated','person-1',None), ('LINK','live-account',None), ('LINK','person-1',1)])
def test_ignored_comments_do_not_create_public_replies(live, comment, sender, created):
    enable(live)
    eid = ingest(live, comment=comment, sender=sender, created=created)['id']
    assert task(live, eid) is None


def test_retry_and_restart_reuse_snapshot_without_resending_dm(live):
    enable(live)
    engine, meta, store = (live.extensions[key] for key in ('engine', 'meta', 'store'))
    eid = ingest(live)['id']
    original = task(live, eid)['text']
    store.execute('UPDATE rules SET public_reply_options=?', (json.dumps(['New one','New two']),))
    engine.process_one()
    meta.reply_to_comment.side_effect = MetaError('Limited', 'retry', 60)
    engine.process_public_reply()
    assert task(live, eid)['status'] == 'retry'
    store.execute('UPDATE public_replies SET next_attempt_at=0')
    meta.reply_to_comment.side_effect = None
    restarted = Engine(Store(store.path), live.extensions['settings'], meta)
    restarted.process_public_reply()
    assert [call.args[1] for call in meta.reply_to_comment.call_args_list] == [original, original]
    assert len(meta.sends) == 1
    assert task(live, eid)['status'] == 'accepted'


def test_public_failure_does_not_stop_follow_flow(live):
    enable(live, follow=True)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    meta.send_message = Mock(return_value='opening-confirmed')
    meta.follows = Mock(return_value=True)
    eid = ingest(live)['id']
    engine.process_one()
    meta.reply_to_comment.side_effect = MetaError('Comment permission denied', 'blocked')
    engine.process_public_reply()
    assert task(live, eid)['status'] == 'blocked'
    assert live.extensions['store'].one('SELECT status FROM account')['status'] == 'connected'
    tap(live, eid)
    engine.process_one()
    assert live.extensions['store'].one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'accepted'
    assert meta.send_message.call_count == 2


@pytest.mark.parametrize('kind', ['failed','unknown','blocked'])
def test_unaccepted_dm_never_posts_public_acknowledgement(live, kind):
    enable(live)
    eid = ingest(live)['id']
    live.extensions['meta'].send_error = MetaError('DM not accepted', kind)
    live.extensions['engine'].process_one()
    assert not live.extensions['engine'].process_public_reply()
    assert task(live, eid)['status'] == 'not_sent'
    live.extensions['meta'].reply_to_comment.assert_not_called()


@pytest.mark.parametrize('crash', [False, True])
def test_uncertain_public_send_never_reposts(live, crash):
    enable(live)
    engine, meta, store = (live.extensions[key] for key in ('engine', 'meta', 'store'))
    eid = ingest(live)['id']
    engine.process_one()
    if crash:
        store.execute("UPDATE public_replies SET status='sending',started_at=?", (time.time() - 200,))
    else:
        meta.reply_to_comment.side_effect = MetaError('No confirmation', 'unknown')
    engine.process_public_reply()
    assert task(live, eid)['status'] == 'unknown'
    assert not engine.process_public_reply()
    assert meta.reply_to_comment.call_count == (0 if crash else 1)


def test_shared_sending_allowance(live):
    enable(live)
    live.extensions['settings'].hourly_limit = 1
    eid = ingest(live)['id']
    live.extensions['engine'].process_one()
    assert not live.extensions['engine'].process_public_reply()
    assert task(live, eid)['status'] == 'retry'
    live.extensions['meta'].reply_to_comment.assert_not_called()


def test_pause_off_and_disconnect_cancel_public_work(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    eid = ingest(sandbox)['id']
    sandbox.extensions['engine'].process_one()
    assert client.patch('/api/rules/' + rid, json={'active': False}).status_code == 200
    assert task(sandbox, eid)['status'] == 'skipped'
    assert client.patch('/api/rules/' + rid, json={'active': True}).status_code == 200
    assert not sandbox.extensions['engine'].process_public_reply()
    second = ingest(sandbox, comment_id='second', sender='second')['id']
    assert client.post('/api/rules', json={**RULE, 'public_reply_enabled': False}).status_code == 200
    assert task(sandbox, second)['status'] == 'skipped'
    assert client.post('/api/connection/disconnect', json={'confirm':'disconnect'}).status_code == 200
    assert sandbox.extensions['store'].all('SELECT * FROM public_replies') == []


def test_manual_retry_and_resolution_preserve_dm(sandbox, client):
    client.post('/api/rules', json=RULE)
    eid = ingest(sandbox)['id']
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    engine.process_one()
    store.execute("UPDATE public_replies SET status='unknown'")
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 400
    assert client.post(f'/api/events/{eid}/public-reply/resolve', json={}).status_code == 200
    assert not engine.process_public_reply()
    store.execute("UPDATE public_replies SET status='failed'")
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 200
    engine.process_public_reply()
    state = client.get('/api/state').json
    assert state['events'][0]['public_reply']['status'] == 'accepted'
    assert state['events'][0]['status'] == 'accepted'
    assert state['public_reply_counts'] == {'accepted':1}
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 400


@pytest.mark.parametrize('lookup,expected', [
    ({'error': {'code': 100, 'error_subcode': 33}}, 'skipped'),
    ({'id': 'comment-1'}, 'failed'),
    ({'error': {'code': 100, 'error_subcode': 99}}, 'failed'),
    ({'error': {'code': 190}}, 'failed'),
    ({'error': {'code': 613}}, 'failed'),
])
def test_code_100_verifies_original_comment_without_reposting(live, lookup, expected):
    from replylane.meta import MetaClient
    from test_meta import response
    enable(live)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    eid = ingest(live)['id']
    engine.process_one()
    meta.reply_to_comment = MetaClient.reply_to_comment.__get__(meta)
    meta.http.request = Mock(side_effect=[
        response({'error': {'code': 100, 'error_subcode': 123, 'message': 'private data'}}, 400),
        response(lookup, 400 if 'error' in lookup else 200)])
    with patch('replylane.meta.time.sleep'):
        assert engine.process_public_reply()
    result = task(live, eid)
    assert result['status'] == expected
    assert 'private data' not in result['detail']
    assert ('no longer accessible' in result['detail']) == (expected == 'skipped')
    assert ('subcode 33' if expected == 'skipped' else 'subcode 123') in result['detail']
    assert [c.args[:2] for c in meta.http.request.call_args_list] == [
        ('POST', meta.base + '/comment-1/replies'), ('GET', meta.base + '/comment-1')]
    assert not engine.process_public_reply()
    assert len(meta.sends) == 1
    assert engine.store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'accepted'


def test_confirmed_opening_gets_public_reply_before_due_inbox_scan(live):
    enable(live, follow=True)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    engine.last_reconcile = time.time()
    engine.next_follow_scan = time.time() + 30
    order = []
    def opening(*args, immediate=False):
        order.append('opening')
        engine.next_follow_scan = time.time() - 1
        return 'opening-confirmed'
    def scan(*args):
        order.append('scan')
        engine.stopped.set()
        return []
    meta.send_message = opening
    meta.reply_to_comment.side_effect = lambda *args, immediate=False: order.append('public') or 'public-id'
    meta.recent_threads = scan
    eid = ingest(live)['id']
    engine.run()
    assert order == ['opening', 'public', 'scan']
    assert task(live, eid)['status'] == 'accepted'
