import threading
from unittest.mock import Mock

import pytest

from conftest import ingest


RULE = {'media_id':'sample-edit', 'keywords':['link'], 'message':'The details',
        'require_follow':True, 'public_reply_enabled':True,
        'public_reply_options':['Check your DMs', 'A note is waiting for you']}


def test_delete_cancels_follow_and_public_work_but_preserves_other_data(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    other = client.post('/api/rules', json={**RULE, 'media_id':'sample-morning'}).json['id']
    eid = ingest(sandbox)['id']
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'waiting'
    assert client.post('/api/simulate/follow', json={'event_id':eid, 'following':True}).status_code == 200
    result = client.delete('/api/rules/' + rid, json={'confirm':'delete'})
    assert result.status_code == 200
    assert store.one('SELECT id FROM rules WHERE id=?', (rid,)) is None
    assert store.one('SELECT id FROM rules WHERE id=?', (other,))
    assert store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'skipped'
    assert store.one('SELECT status FROM public_replies WHERE event_id=?', (eid,))['status'] == 'skipped'
    assert store.one('SELECT consumed FROM follow_interactions WHERE event_id=?', (eid,))['consumed'] == 1
    assert not engine.process_one()
    assert not engine.process_public_reply()
    state = client.get('/api/state').json
    assert state['account'] and len(state['media']) == 3
    assert state['events'][0]['automation_deleted'] == 1
    assert client.post('/api/simulate/follow', json={'event_id':eid,'following':True}).status_code == 400
    assert client.post('/api/events/' + eid + '/public-reply/retry', json={}).status_code == 400
    assert ingest(sandbox, comment_id='after-delete', sender='new-person')['status'] == 'skipped'
    new_id = client.post('/api/rules', json=RULE).json['id']
    assert new_id != rid
    assert ingest(sandbox, comment_id='fresh-comment', sender='another-person')['status'] == 'queued'


@pytest.mark.parametrize('status', ['queued','retry','blocked','failed'])
def test_delete_cancels_pending_plain_dm_and_public_reply(sandbox, client, status):
    rid = client.post('/api/rules', json={**RULE,'require_follow':False}).json['id']
    eid = ingest(sandbox)['id']
    store = sandbox.extensions['store']
    store.execute('UPDATE events SET status=? WHERE id=?', (status,eid))
    store.execute('UPDATE public_replies SET status=? WHERE event_id=?', (status,eid))
    assert client.delete('/api/rules/' + rid, json={'confirm':'delete'}).status_code == 200
    assert store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'skipped'
    assert store.one('SELECT status FROM public_replies WHERE event_id=?', (eid,))['status'] == 'skipped'


@pytest.mark.parametrize('status', ['accepted','unknown','resolved','sending'])
def test_delete_retains_results_and_duplicate_protection(sandbox, client, status):
    rid = client.post('/api/rules', json={**RULE,'require_follow':False}).json['id']
    eid = ingest(sandbox)['id']
    store = sandbox.extensions['store']
    store.execute("UPDATE events SET status=?,message_id='dm-id' WHERE id=?", (status,eid))
    store.execute("UPDATE public_replies SET status=?,reply_id='public-id' WHERE event_id=?", (status,eid))
    assert client.delete('/api/rules/' + rid, json={'confirm':'delete'}).status_code == 200
    expected = 'unknown' if status == 'sending' else status
    assert store.one('SELECT status,message_id FROM events WHERE id=?', (eid,)) == {'status':expected,'message_id':'dm-id'}
    assert store.one('SELECT status,reply_id FROM public_replies WHERE event_id=?', (eid,)) == {'status':expected,'reply_id':'public-id'}
    client.post('/api/rules', json=RULE)
    assert ingest(sandbox,comment_id='repeat')['status'] == 'skipped'


@pytest.mark.parametrize('body', [None, {}, [], {'confirm':False}, {'confirm':'yes'}])
def test_delete_needs_explicit_confirmation(sandbox, client, body):
    rid = client.post('/api/rules', json=RULE).json['id']
    assert client.delete('/api/rules/' + rid, json=body).status_code == 400
    assert sandbox.extensions['store'].one('SELECT id FROM rules WHERE id=?', (rid,))


def test_delete_missing_and_repeated_rule(client):
    assert client.delete('/api/rules/missing', json={'confirm':'delete'}).status_code == 404
    rid = client.post('/api/rules', json=RULE).json['id']
    assert client.delete('/api/rules/' + rid, json={'confirm':'delete'}).status_code == 200
    assert client.delete('/api/rules/' + rid, json={'confirm':'delete'}).status_code == 404


def test_delete_requires_session_csrf_and_same_origin(live):
    client = live.test_client()
    url = '/api/rules/rule-1'
    assert client.delete(url,json={'confirm':'delete'},base_url='https://localhost').status_code == 401
    with client.session_transaction() as session:
        session.update(authenticated=True,csrf='test-csrf')
    assert client.delete(url,json={'confirm':'delete'},base_url='https://localhost').status_code == 403
    assert client.delete(url,json={'confirm':'delete'},base_url='https://localhost',headers={'X-CSRF-Token':'test-csrf','Origin':'https://elsewhere.example'}).status_code == 403
    assert live.extensions['store'].one('SELECT id FROM rules WHERE id=?', ('rule-1',))


def test_delete_waits_for_inflight_send_and_does_not_cancel_confirmed_result(live):
    engine, meta, store = (live.extensions[key] for key in ('engine','meta','store'))
    eid = ingest(live)['id']
    entered, release, deleting, deleted = (threading.Event() for _ in range(4))
    result = {}
    def send(*args, immediate=False):
        entered.set()
        assert release.wait(5)
        return 'confirmed-before-delete'
    meta.send = Mock(side_effect=send)
    def delete():
        client = live.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True,csrf='test-csrf')
        deleting.set()
        result['response'] = client.delete('/api/rules/rule-1',json={'confirm':'delete'},base_url='https://localhost',headers={'X-CSRF-Token':'test-csrf'})
        deleted.set()
    worker = threading.Thread(target=engine.process_one)
    worker.start()
    assert entered.wait(2)
    deletion = threading.Thread(target=delete)
    deletion.start()
    try:
        assert deleting.wait(2)
        assert not deleted.wait(0.1)
    finally:
        release.set()
        worker.join(5)
        deletion.join(5)
    assert not worker.is_alive() and not deletion.is_alive()
    assert result['response'].status_code == 200
    assert store.one('SELECT status,message_id FROM events WHERE id=?', (eid,)) == {'status':'accepted','message_id':'confirmed-before-delete'}
    assert store.one('SELECT id FROM rules') is None
