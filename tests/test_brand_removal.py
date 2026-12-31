import json
import time

import pytest

from replylane.brand_store import BrandStore


def conversation(store, channel='email', stage='new'):
    ident = store.ingest(channel, 'creator@example.com', 'campaign-thread', 'brand@example.com',
                         'Acme Studio', 'A collaboration', 'message-1',
                         'Can we collaborate on a paid campaign?', time.time())[0]
    store.execute('UPDATE deals SET stage=? WHERE id=?', (stage, ident))
    return store.one('SELECT * FROM deals WHERE id=?', (ident,))


def remove(client, deal):
    response = client.post('/api/brands/' + deal['id'] + '/dismiss', json={'version': deal['version']})
    assert response.status_code == 200
    return response.json


@pytest.mark.parametrize('channel,stage', [('email', 'new'), ('instagram', 'negotiating'),
                                          ('manual', 'confirmed'), ('email', 'inbox'), ('email', 'not_campaign')])
def test_remove_and_restore_preserve_conversation_and_stage(sandbox, client, channel, stage):
    store = sandbox.extensions['brands'].store
    deal = conversation(store, channel, stage)
    store.execute("UPDATE deals SET notes='Keep my notes',value='25000',user_edited=1 WHERE id=?", (deal['id'],))
    message = store.one('SELECT * FROM messages')
    store.execute('''INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at)
        VALUES ('draft',?,?, 'My edited response','edited',?,?)''',
        (deal['id'], message['id'], time.time(), time.time()))
    before = {table: store.all('SELECT * FROM ' + table) for table in ('messages', 'drafts', 'outbox')}
    removed = remove(client, deal)
    assert removed['dismissed_at'] > 0 and removed['stage'] == stage
    assert client.get('/api/brands').json['deals'] == []
    assert client.get('/api/brands?view=other').json['deals'] == []
    assert [r['id'] for r in client.get('/api/brands?view=removed').json['deals']] == [deal['id']]
    assert client.get('/api/brands/' + deal['id']).json['messages'][0]['body'] == message['body']
    restored = client.post('/api/brands/' + deal['id'] + '/restore', json={'version': removed['version']})
    assert restored.status_code == 200 and restored.json['dismissed_at'] == 0
    assert restored.json['stage'] == stage
    assert client.get('/api/brands?view=removed').json['deals'] == []
    assert store.one('SELECT notes,value,user_edited FROM deals') == {'notes': 'Keep my notes', 'value': '25000', 'user_edited': 1}
    for table, rows in before.items():
        assert store.all('SELECT * FROM ' + table) == rows


def test_removed_thread_stays_removed_after_new_mail_and_restart(sandbox, client):
    service = sandbox.extensions['brands']
    deal = conversation(service.store, stage='not_campaign')
    remove(client, deal)
    service.store.ingest('email', 'creator@example.com', 'campaign-thread', 'brand@example.com',
                         'Acme', 'A collaboration', 'message-2', 'Please share your rates for one Reel.', time.time())
    BrandStore(service.store.path)
    assert client.get('/api/brands').json['deals'] == []
    assert client.get('/api/brands?view=other').json['deals'] == []
    assert client.get('/api/brands?view=removed').json['deals'][0]['stage'] == 'not_campaign'
    service.assistant_factory = lambda: pytest.fail('Removed conversations must not run inference')
    assert not service.analyze_one()
    assert client.post('/api/brands/' + deal['id'] + '/analyze').status_code == 409
    current = service.store.one('SELECT * FROM deals')
    assert client.post('/api/brands/' + deal['id'] + '/restore', json={'version': current['version']}).status_code == 200

    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Could you share the brief?'}

    service.assistant_factory = AI
    assert service.analyze_one()
    assert service.store.one('SELECT * FROM deals')['stage'] == 'new'


def test_removal_during_inference_cannot_promote_or_create_draft(sandbox, client):
    service = sandbox.extensions['brands']
    deal = conversation(service.store, stage='inbox')

    class AI:
        def analyze(self, *args, **kwargs):
            remove(client, deal)
            return {'is_campaign_request': True, 'draft_reply': 'Could you share the brief?'}

    service.assistant_factory = AI
    assert service.analyze_one()
    assert not service.analyze_one()
    assert service.store.one('SELECT * FROM deals')['stage'] == 'inbox'
    assert service.store.all('SELECT * FROM drafts') == []
    assert service.store.one('SELECT * FROM messages')['analysis_status'] == 'pending'


def test_removal_invalidates_preview_and_blocks_send_until_restored(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    message = store.one('SELECT id FROM messages')
    draft = client.post('/api/brands/' + deal['id'] + '/draft',
                        json={'message_id': message['id'], 'body': 'My reply', 'version': 0}).json
    store.put('gmail_email', deal['account'])
    store.put('gmail_tokens', {'test': True})
    preview = client.post('/api/brands/drafts/' + draft['id'] + '/preview', json={'version': draft['version']})
    assert preview.status_code == 200
    removed = remove(client, deal)
    assert client.post('/api/brands/drafts/' + draft['id'] + '/preview', json={'version': draft['version']}).status_code == 409
    assert client.post('/api/brands/send', json={'confirmed': True, 'review_token': preview.json['review_token']}).status_code == 409
    assert client.post('/api/brands/' + deal['id'] + '/restore', json={'version': removed['version']}).status_code == 200
    assert client.post('/api/brands/send', json={'confirmed': True, 'review_token': preview.json['review_token']}).status_code == 409
    assert store.all('SELECT * FROM outbox') == []


@pytest.mark.parametrize('version', [None, True, 0, '1'])
def test_removal_rejects_stale_or_invalid_version(sandbox, client, version):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    assert client.post('/api/brands/' + deal['id'] + '/dismiss', json={'version': version}).status_code == 409
    assert store.one('SELECT dismissed_at FROM deals')['dismissed_at'] == 0


def test_stale_restore_cannot_override_new_changes(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    removed = remove(client, deal)
    assert client.post('/api/brands/' + deal['id'] + '/restore', json={'version': deal['version']}).status_code == 409
    assert store.one('SELECT dismissed_at FROM deals')['dismissed_at'] == removed['dismissed_at']
    assert client.post('/api/brands/missing/dismiss', json={'version': 1}).status_code == 404


def test_removed_rows_do_not_take_space_in_active_limit(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    with store.connect() as db:
        db.executemany('''INSERT INTO deals(id,channel,account,thread,contact,stage,dismissed_at,last_inbound,created_at,updated_at)
            VALUES (?,'email','creator@example.com',?,'shop@example.com','new',1,?,?,?)''',
            [(str(i), str(i), time.time(), time.time(), time.time()) for i in range(501)])
    assert [r['id'] for r in client.get('/api/brands').json['deals']] == [deal['id']]


def test_old_database_upgrade_keeps_every_conversation_visible(sandbox):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    store.execute('ALTER TABLE deals DROP COLUMN dismissed_at')
    upgraded = BrandStore(store.path)
    assert upgraded.one('SELECT * FROM deals')['id'] == deal['id']
    assert upgraded.one('SELECT * FROM deals')['dismissed_at'] == 0
    assert upgraded.one('SELECT * FROM deals')['stage'] == 'new'
