import json
import threading
import time

import pytest

from conftest import ingest


RULE = {
    'media_id': 'sample-edit', 'match_mode': 'keywords',
    'keywords': ['LINK', 'links please'], 'message': 'The outfit details 💌',
    'link': 'https://example.com/outfit', 'require_follow': True,
    'public_reply_enabled': True, 'public_reply_options': ['Check your inbox 💌', 'Your next step is in your DMs ✨'],
    'follow_copy': {'opening_text': 'Tap for my outfit links.', 'opening_button': 'Get outfit links',
                    'follow_text': 'Follow me, then tap Check again.', 'profile_button': 'My profile',
                    'check_button': 'Check again'},
}


def test_duplicate_copies_settings_without_history_or_source_changes(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    store = sandbox.extensions['store']
    store.execute('UPDATE rules SET activated_at=? WHERE id=?', (time.time() - 100, rid))
    ingest(sandbox)
    source = store.one('SELECT * FROM rules WHERE id=?', (rid,))
    events = store.all('SELECT * FROM events')
    public = store.all('SELECT * FROM public_replies')
    before = time.time()
    result = client.post('/api/rules/' + rid + '/duplicate', json={'media_id': 'sample-morning'})
    assert result.status_code == 201
    copied = store.one('SELECT * FROM rules WHERE id=?', (result.json['id'],))
    assert copied['id'] != rid and copied['media_id'] == 'sample-morning'
    assert copied['active'] == 1 and copied['activated_at'] >= before
    for key in ('keywords', 'match_mode', 'message', 'link', 'require_follow', 'follow_copy',
                'public_reply_enabled', 'public_reply_options'):
        assert copied[key] == source[key]
    assert store.one('SELECT * FROM rules WHERE id=?', (rid,)) == source
    assert store.all('SELECT * FROM events') == events
    assert store.all('SELECT * FROM public_replies') == public
    engine = sandbox.extensions['engine']
    account = store.one('SELECT id FROM account')['id']
    old = engine.ingest(account, 'older-comment', 'sample-morning', 'older-person', 'older_person', 'LINK', before - 10)
    assert old['status'] == 'skipped'
    fresh = engine.ingest(account, 'new-comment', 'sample-morning', 'new-person', 'new_person', 'LINK', time.time())
    assert fresh['status'] == 'queued'
    assert store.one('SELECT rule_id FROM events WHERE id=?', (fresh['id'],))['rule_id'] == copied['id']


def test_copy_can_be_edited_and_activated_from_paused_source(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    client.patch('/api/rules/' + rid, json={'active': False})
    store = sandbox.extensions['store']
    source = store.one('SELECT * FROM rules WHERE id=?', (rid,))
    result = client.post('/api/rules/' + rid + '/duplicate', json={
        'media_id': 'sample-morning', 'message': 'Different outfit', 'link': 'https://example.com/new',
        'match_mode': 'any', 'keywords': [], 'require_follow': False, 'public_reply_enabled': False})
    assert result.status_code == 201
    copy = store.one('SELECT * FROM rules WHERE id=?', (result.json['id'],))
    assert copy['message'] == 'Different outfit' and copy['link'] == 'https://example.com/new'
    assert copy['active'] == 1 and copy['require_follow'] == copy['public_reply_enabled'] == 0
    assert copy['match_mode'] == 'any' and json.loads(copy['keywords']) == []
    assert copy['follow_copy'] == source['follow_copy']
    assert copy['public_reply_options'] == source['public_reply_options']
    assert store.one('SELECT * FROM rules WHERE id=?', (rid,)) == source


@pytest.mark.parametrize('active', [True, False])
def test_destination_conflict_never_overwrites_existing(sandbox, client, active):
    rid = client.post('/api/rules', json=RULE).json['id']
    other = client.post('/api/rules', json={**RULE, 'media_id': 'sample-morning', 'message': 'Keep this'}).json['id']
    client.patch('/api/rules/' + other, json={'active': active})
    before = sandbox.extensions['store'].all('SELECT * FROM rules ORDER BY id')
    result = client.post('/api/rules/' + rid + '/duplicate', json={'media_id': 'sample-morning'})
    assert result.status_code == 409
    assert sandbox.extensions['store'].all('SELECT * FROM rules ORDER BY id') == before


@pytest.mark.parametrize('body', [None, [], {}, {'media_id': []}, {'media_id': 'missing'},
                                {'media_id': 'sample-edit'}, {'media_id': 'sample-morning', 'message': ''},
                                {'media_id': 'sample-morning', 'follow_copy': {'check_button': ''}},
                                {'media_id': 'sample-morning', 'public_reply_options': ['Only one']}])
def test_invalid_copy_creates_nothing(sandbox, client, body):
    rid = client.post('/api/rules', json=RULE).json['id']
    result = client.post('/api/rules/' + rid + '/duplicate', json=body)
    assert result.status_code == 400
    assert len(sandbox.extensions['store'].all('SELECT * FROM rules')) == 1


def test_deleted_source_and_repeated_submit(client):
    assert client.post('/api/rules/missing/duplicate', json={'media_id': 'sample-morning'}).status_code == 404
    rid = client.post('/api/rules', json=RULE).json['id']
    url = '/api/rules/' + rid + '/duplicate'
    assert client.post(url, json={'media_id': 'sample-morning'}).status_code == 201
    assert client.post(url, json={'media_id': 'sample-morning'}).status_code == 409
    client.delete('/api/rules/' + rid, json={'confirm': 'delete'})
    assert client.post(url, json={'media_id': 'sample-guide'}).status_code == 404


def test_simultaneous_copies_create_only_one(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    barrier = threading.Barrier(2)
    responses = []
    def copy():
        c = sandbox.test_client()
        token = c.get('/api/session').json['csrf']
        barrier.wait(timeout=5)
        responses.append(c.post('/api/rules/' + rid + '/duplicate',
                                json={'media_id': 'sample-morning'}, headers={'X-CSRF-Token': token}).status_code)
    threads = [threading.Thread(target=copy) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert sorted(responses) == [201, 409]
    assert len(sandbox.extensions['store'].all('SELECT * FROM rules')) == 2


def test_duplicate_auth_csrf_and_connection_requirements(live):
    client = live.test_client()
    url = '/api/rules/rule-1/duplicate'
    body = {'media_id': 'sample-new'}
    assert client.post(url, json=body, base_url='https://localhost').status_code == 401
    with client.session_transaction() as session:
        session.update(authenticated=True, csrf='test-csrf')
    assert client.post(url, json=body, base_url='https://localhost').status_code == 403
    assert client.post(url, json=body, base_url='https://localhost',
                       headers={'X-CSRF-Token': 'test-csrf', 'Origin': 'https://elsewhere.example'}).status_code == 403
    store = live.extensions['store']
    store.execute("INSERT INTO media VALUES ('sample-new','Another Reel','VIDEO','','',?)", (time.time(),))
    store.execute("UPDATE account SET status='needs_attention'")
    assert client.post(url, json=body, base_url='https://localhost', headers={'X-CSRF-Token': 'test-csrf'}).status_code == 400
    assert len(store.all('SELECT * FROM rules')) == 1


def test_batch_copies_all_settings_and_edits_to_independent_automations(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    ingest(sandbox)
    store = sandbox.extensions['store']
    source = store.one('SELECT * FROM rules WHERE id=?', (rid,))
    history = store.all('SELECT * FROM events')
    before = time.time()
    result = client.post('/api/rules/' + rid + '/duplicate', json={
        'media_ids': ['sample-morning', 'sample-guide'], 'message': 'Updated details for both posts'})
    assert result.status_code == 201 and result.json['count'] == 2
    copies = result.json['copies']
    assert {r['media_id'] for r in copies} == {'sample-morning', 'sample-guide'}
    assert len({rid, *(r['id'] for r in copies)}) == 3
    for copy in copies:
        row = store.one('SELECT * FROM rules WHERE id=?', (copy['id'],))
        assert row['message'] == 'Updated details for both posts'
        assert row['active'] == 1 and row['activated_at'] >= before
        for key in ('keywords', 'match_mode', 'link', 'require_follow', 'follow_copy',
                    'public_reply_enabled', 'public_reply_options'):
            assert row[key] == source[key]
    assert store.one('SELECT * FROM rules WHERE id=?', (rid,)) == source
    assert store.all('SELECT * FROM events') == history
    client.patch('/api/rules/' + copies[0]['id'], json={'active': False})
    assert store.one('SELECT active FROM rules WHERE id=?', (copies[1]['id'],))['active'] == 1


@pytest.mark.parametrize('media_ids', [None, [], 'sample-morning', [None], [{}], [''],
    ['sample-morning', 'sample-morning'], ['sample-morning', 'sample-edit'],
    ['sample-morning', 'missing'], [str(i) for i in range(101)]])
def test_invalid_batch_never_creates_partial_copies(sandbox, client, media_ids):
    rid = client.post('/api/rules', json=RULE).json['id']
    before = sandbox.extensions['store'].all('SELECT * FROM rules')
    result = client.post('/api/rules/' + rid + '/duplicate', json={'media_ids': media_ids})
    assert result.status_code == 400
    assert sandbox.extensions['store'].all('SELECT * FROM rules') == before


def test_batch_rejects_mixed_destination_formats(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    result = client.post('/api/rules/' + rid + '/duplicate', json={
        'media_id': 'sample-morning', 'media_ids': ['sample-guide']})
    assert result.status_code == 400
    assert len(sandbox.extensions['store'].all('SELECT * FROM rules')) == 1


@pytest.mark.parametrize('active', [True, False])
def test_batch_conflict_on_last_destination_creates_nothing(sandbox, client, active):
    rid = client.post('/api/rules', json=RULE).json['id']
    other = client.post('/api/rules', json={**RULE, 'media_id': 'sample-guide'}).json['id']
    client.patch('/api/rules/' + other, json={'active': active})
    before = sandbox.extensions['store'].all('SELECT * FROM rules ORDER BY id')
    result = client.post('/api/rules/' + rid + '/duplicate', json={'media_ids': ['sample-morning', 'sample-guide']})
    assert result.status_code == 409 and 'No copies were created' in result.json['error']
    assert sandbox.extensions['store'].all('SELECT * FROM rules ORDER BY id') == before


def test_overlapping_batch_requests_cannot_leave_partial_copies(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    store = sandbox.extensions['store']
    store.execute("INSERT INTO media VALUES ('extra-post','Another Reel','VIDEO','','',?)", (time.time(),))
    barrier = threading.Barrier(2)
    responses = []
    def copy(destinations):
        c = sandbox.test_client()
        token = c.get('/api/session').json['csrf']
        barrier.wait(timeout=5)
        r = c.post('/api/rules/' + rid + '/duplicate', json={'media_ids': destinations},
                   headers={'X-CSRF-Token': token})
        responses.append((destinations, r.status_code))
    threads = [threading.Thread(target=copy, args=(ids,)) for ids in
               (['sample-morning', 'sample-guide'], ['extra-post', 'sample-guide'])]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert sorted(status for _, status in responses) == [201, 409]
    winners = next(ids for ids, status in responses if status == 201)
    assert {r['media_id'] for r in store.all('SELECT media_id FROM rules')} == {'sample-edit', *winners}


def test_batch_transaction_rolls_back_an_unexpected_insert_failure(sandbox, client):
    rid = client.post('/api/rules', json=RULE).json['id']
    store = sandbox.extensions['store']
    store.execute("""CREATE TRIGGER fail_second_copy BEFORE INSERT ON rules WHEN NEW.media_id='sample-guide'
        BEGIN SELECT RAISE(ABORT, 'simulated storage failure'); END""")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        client.post('/api/rules/' + rid + '/duplicate', json={'media_ids': ['sample-morning', 'sample-guide']})
    assert len(store.all('SELECT * FROM rules')) == 1


def test_batch_with_one_selection_and_repeated_submission(client):
    rid = client.post('/api/rules', json=RULE).json['id']
    url = '/api/rules/' + rid + '/duplicate'
    body = {'media_ids': ['sample-morning']}
    result = client.post(url, json=body)
    assert result.status_code == 201 and result.json['count'] == 1
    assert result.json['copies'][0]['media_id'] == 'sample-morning'
    assert client.post(url, json=body).status_code == 409
