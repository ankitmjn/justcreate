import json
import time
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import pytest

from conftest import ingest
from replylane.meta import MetaClient, MetaError
from replylane.store import Store
from test_meta import response
from test_public_replies import RULE, enable, task


@pytest.mark.parametrize('code,subcode', [(-1, 2534023), (100, 2534023), (100, 33)])
@pytest.mark.parametrize('follow', [False, True])
def test_terminal_comment_errors_close_both_tasks_without_another_send(live, code, subcode, follow):
    enable(live, follow=follow)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    meta.comment = MetaClient.comment.__get__(meta)
    meta.send = MetaClient.send.__get__(meta)
    rejected = response({'error': {'code': code, 'error_subcode': subcode,
                                  'message': 'PRIVATE provider text', 'is_transient': True}}, 400)
    replies = [rejected] if subcode == 33 else [
        response({'timestamp': datetime.now(timezone.utc).isoformat()}), rejected]
    meta.http.request = Mock(side_effect=replies)
    eid = ingest(live)['id']
    with patch('replylane.meta.time.sleep'):
        assert engine.process_one()
        assert not engine.process_one()
        assert not engine.process_public_reply()
    event = store.one('SELECT * FROM events WHERE id=?', (eid,))
    assert event['status'] == 'skipped' and event['message_id'] is None
    assert str(subcode) in event['detail'] and 'PRIVATE' not in event['detail']
    assert task(live, eid)['status'] == 'skipped' and task(live, eid)['attempts'] == 0
    assert meta.http.request.call_count == len(replies)
    meta.reply_to_comment.assert_not_called()
    assert store.one('SELECT status FROM account')['status'] == 'connected'
    assert ingest(live)['id'] == eid


@pytest.mark.parametrize('operation', ['profile', 'normal_dm', 'public_reply'])
@pytest.mark.parametrize('code,subcode', [(100, 33), (-1, 2534023)])
def test_comment_classification_does_not_swallow_unrelated_failures(live, operation, code, subcode):
    meta = live.extensions['meta']
    meta.http.request = Mock(return_value=response({'error': {'code': code, 'error_subcode': subcode}}, 400))
    with pytest.raises(MetaError) as exc:
        if operation == 'profile':
            meta.request('GET', 'person', 'token', {'fields': 'is_user_follow_business'})
        elif operation == 'normal_dm':
            meta.send_message('account', {'id': 'person'}, {'text': 'Hi'}, 'token')
        else:
            meta.request('POST', 'comment/replies', 'token', body={'message': 'Hi'}, sending=True)
    assert exc.value.kind == 'failed'


@pytest.mark.parametrize('status', ['failed', 'blocked', 'unknown', 'resolved', 'skipped'])
def test_old_waiting_tasks_are_closed_even_during_cooldown(live, status):
    enable(live)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    eid = ingest(live)['id']
    store.execute('UPDATE events SET status=? WHERE id=?', (status, eid))
    store.set_setting('meta_cooldown', {'until': time.time() + 900})
    assert not engine.process_public_reply()
    result = task(live, eid)
    assert result['status'] == ('skipped' if status == 'skipped' else 'not_sent')
    assert result['attempts'] == 0 and result['next_attempt_at'] == 0
    meta.reply_to_comment.assert_not_called()


def test_manual_dm_retry_restores_public_reply_only_after_acceptance(sandbox, client):
    client.post('/api/rules', json=RULE)
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    eid = ingest(sandbox)['id']
    engine.finish(eid, 'failed', 'A fixable rejection.')
    original = task(sandbox, eid)['text']
    assert task(sandbox, eid)['status'] == 'not_sent'
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 400
    assert client.post(f'/api/events/{eid}/retry', json={}).status_code == 200
    assert task(sandbox, eid)['status'] == 'waiting'
    assert not engine.process_public_reply()
    assert engine.process_one()
    assert task(sandbox, eid)['status'] == 'queued'
    assert engine.process_public_reply()
    assert not engine.process_public_reply()
    assert task(sandbox, eid)['text'] == original
    assert task(sandbox, eid)['attempts'] == 1
    assert store.one('SELECT message_id FROM events WHERE id=?', (eid,))['message_id']


def test_uncertain_dm_resolution_never_posts_or_retries(sandbox, client):
    client.post('/api/rules', json=RULE)
    engine = sandbox.extensions['engine']
    eid = ingest(sandbox)['id']
    engine.finish(eid, 'unknown', 'No confirmation.')
    assert task(sandbox, eid)['status'] == 'not_sent'
    assert client.post(f'/api/events/{eid}/resolve', json={}).status_code == 200
    assert 'closed' in task(sandbox, eid)['detail']
    assert client.post(f'/api/events/{eid}/retry', json={}).status_code == 400
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 400
    assert not engine.process_public_reply()


def test_reconnect_resumes_dependency_but_only_confirmed_dm_unlocks_it(live):
    enable(live)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    eid = ingest(live)['id']
    meta.send_error = MetaError('Reconnect.', 'blocked')
    engine.process_one()
    assert task(live, eid)['status'] == 'not_sent'
    store.execute("UPDATE account SET status='connected'")
    store.execute("UPDATE events SET status='queued',next_attempt_at=0 WHERE id=?", (eid,))
    assert not engine.process_public_reply()
    assert task(live, eid)['status'] == 'waiting'
    meta.send_error = None
    engine.process_one()
    assert engine.process_public_reply()
    meta.reply_to_comment.assert_called_once()


@pytest.mark.parametrize('cancel', ['pause', 'disable', 'delete'])
def test_cancelled_public_work_is_not_revived_by_a_later_dm(sandbox, client, cancel):
    rid = client.post('/api/rules', json=RULE).json['id']
    engine = sandbox.extensions['engine']
    eid = ingest(sandbox)['id']
    engine.finish(eid, 'failed', 'DM failed.')
    assert task(sandbox, eid)['status'] == 'not_sent'
    if cancel == 'pause':
        assert client.patch(f'/api/rules/{rid}', json={'active': False}).status_code == 200
    elif cancel == 'disable':
        assert client.post('/api/rules', json={**RULE, 'public_reply_enabled': False}).status_code == 200
    else:
        assert client.delete(f'/api/rules/{rid}', json={'confirm': 'delete'}).status_code == 200
    assert task(sandbox, eid)['status'] == 'skipped'
    engine.finish(eid, 'accepted', 'Confirmed later.', message_id='confirmed')
    assert not engine.process_public_reply()
    assert task(sandbox, eid)['status'] == 'skipped'


def test_followup_failure_does_not_cancel_confirmed_opening_acknowledgement(live):
    enable(live, follow=True)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    meta.send_message = Mock(return_value='opening-confirmed')
    eid = ingest(live)['id']
    engine.process_one()
    engine.finish(eid, 'failed', 'Later follow lookup failed.')
    assert engine.process_public_reply()
    meta.reply_to_comment.assert_called_once()


def test_public_queue_requires_opening_confirmation_even_if_misqueued(live):
    enable(live)
    eid = ingest(live)['id']
    live.extensions['store'].execute("UPDATE public_replies SET status='queued'")
    assert not live.extensions['engine'].process_public_reply()
    assert task(live, eid)['status'] == 'waiting'
    live.extensions['meta'].reply_to_comment.assert_not_called()


def test_startup_repair_is_idempotent_and_preserves_attempted_work(live):
    enable(live)
    store = live.extensions['store']
    old = 'Instagram rejected this request (code -1, subcode 2534023). Check account settings and message eligibility.'
    cases = [('failed', None, 'waiting', 0, None, 'webhook'),
             ('failed', None, 'unknown', 1, None, 'webhook'),
             ('unknown', None, 'waiting', 0, None, 'webhook'),
             ('failed', 'opening', 'accepted', 1, 'public', 'webhook'),
             ('waiting', None, 'queued', 0, None, 'older_invite')]
    ids = []
    for i, (status, message_id, public_status, attempts, reply_id, source) in enumerate(cases):
        eid = ingest(live, comment_id=f'c{i}', sender=f'p{i}')['id']
        ids.append(eid)
        store.execute('UPDATE events SET status=?,detail=?,message_id=?,attempts=1,source=? WHERE id=?',
                      (status, old, message_id, source, eid))
        store.execute('UPDATE public_replies SET status=?,attempts=?,reply_id=? WHERE event_id=?',
                      (public_status, attempts, reply_id, eid))
    Store(store.path)
    assert [store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] for eid in ids] == [
        'skipped', 'skipped', 'unknown', 'failed', 'waiting']
    assert [task(live, eid)['status'] for eid in ids] == ['skipped', 'unknown', 'not_sent', 'accepted', 'queued']
    before = json.dumps(store.all('SELECT * FROM events') + store.all('SELECT * FROM public_replies'), sort_keys=True)
    Store(store.path)
    assert json.dumps(store.all('SELECT * FROM events') + store.all('SELECT * FROM public_replies'), sort_keys=True) == before
    assert live.extensions['meta'].sends == []
    live.extensions['meta'].reply_to_comment.assert_not_called()


@pytest.mark.parametrize('code,subcode', [(-1, 2534023), (100, 2534023), (100, 33)])
def test_legacy_terminal_failure_has_no_manual_retry(sandbox, client, code, subcode):
    client.post('/api/rules', json=RULE)
    eid = ingest(sandbox)['id']
    store = sandbox.extensions['store']
    detail = f'Instagram rejected this request (code {code}, subcode {subcode}). Check account settings and message eligibility.'
    store.execute("UPDATE events SET status='failed',detail=? WHERE id=?", (detail, eid))
    Store(store.path)
    assert client.post(f'/api/events/{eid}/retry', json={}).status_code == 400
    assert client.post(f'/api/events/{eid}/public-reply/retry', json={}).status_code == 400
    assert task(sandbox, eid)['status'] == 'skipped'
