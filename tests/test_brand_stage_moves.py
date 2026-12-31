import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from replylane.brands import PIPELINE_STAGES
from test_brand_removal import conversation
from test_brands import live_client


def move(client, deal, stage, version=None, **extra):
    return client.patch('/api/brands/' + deal['id'] + '/stage', json={
        'stage': stage, 'version': deal['version'] if version is None else version, **extra})


@pytest.mark.parametrize('stage', sorted(PIPELINE_STAGES))
def test_move_changes_only_stage_and_preserves_campaign_details(sandbox, client, stage):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    store.execute("UPDATE deals SET value='25000',payment='part_paid',notes='Keep these notes',deadline='2026-12-15',follow_up='2026-12-10' WHERE id=?", (deal['id'],))
    before = store.one('SELECT * FROM deals WHERE id=?', (deal['id'],))
    result = move(client, deal, stage)
    assert result.status_code == 200
    after = store.one('SELECT * FROM deals WHERE id=?', (deal['id'],))
    assert after['stage'] == stage
    assert after['version'] == before['version'] + (stage != before['stage'])
    allowed = {'stage', 'version', 'updated_at', 'user_edited'}
    if stage == 'declined':
        allowed.update({'dismissed_at', 'stage_before_pass'})
        assert result.json['dismissed_at'] > 0 and after['stage_before_pass'] == before['stage']
    assert {k:v for k,v in before.items() if k not in allowed} == {k:v for k,v in after.items() if k not in allowed}
    assert not store.all('SELECT * FROM outbox')
    board = client.get('/api/brands').json['deals']
    if stage == 'declined':
        assert not board
        board = client.get('/api/brands?view=removed').json['deals']
    assert next(row for row in board if row['id'] == deal['id'])['stage'] == stage


def test_same_column_drop_is_a_noop(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    assert move(client, deal, deal['stage']).status_code == 200
    assert store.one('SELECT * FROM deals') == deal


def test_undo_is_versioned_and_cannot_overwrite_a_newer_change(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    moved = move(client, deal, 'negotiating').json
    undone = move(client, moved, 'new')
    assert undone.status_code == 200 and undone.json['stage'] == 'new'
    again = move(client, undone.json, 'confirmed').json
    store.execute("UPDATE deals SET stage='content_due',version=version+1 WHERE id=?", (deal['id'],))
    assert move(client, again, 'new').status_code == 409
    assert store.one('SELECT stage FROM deals')['stage'] == 'content_due'


@pytest.mark.parametrize('stage', ['inbox', 'not_campaign', 'unknown', '', None, [], 5])
def test_invalid_destinations_cannot_move_a_card(sandbox, client, stage):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    assert move(client, deal, stage).status_code == 400
    assert store.one('SELECT * FROM deals') == deal


@pytest.mark.parametrize('version', [None, True, '1', 1.0, -1, 0, 999])
def test_invalid_or_stale_version_does_not_overwrite_the_card(sandbox, client, version):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    result = client.patch('/api/brands/' + deal['id'] + '/stage', json={'stage': 'negotiating', 'version': version})
    assert result.status_code == (400 if type(version) is not int else 409)
    assert store.one('SELECT * FROM deals') == deal


@pytest.mark.parametrize('payload', [None, [], {}, {'stage': 'new'}])
def test_malformed_move_is_rejected(sandbox, client, payload):
    deal = conversation(sandbox.extensions['brands'].store)
    assert client.patch('/api/brands/' + deal['id'] + '/stage', json=payload).status_code == 400


def test_stage_endpoint_rejects_financial_or_destination_edits(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    assert move(client, deal, 'paid', payment='paid').status_code == 400
    assert move(client, deal, 'negotiating', contact='other@example.com').status_code == 400
    assert store.one('SELECT * FROM deals') == deal


@pytest.mark.parametrize('stage,removed', [('inbox', 0), ('not_campaign', 0), ('new', 123)])
def test_non_board_cards_must_be_reviewed_or_restored_first(sandbox, client, stage, removed):
    store = sandbox.extensions['brands'].store
    deal = conversation(store, stage=stage)
    store.execute('UPDATE deals SET dismissed_at=?', (removed,))
    assert move(client, deal, 'negotiating').status_code == 409
    assert store.one('SELECT stage,dismissed_at FROM deals') == {'stage': stage, 'dismissed_at': removed}


def test_move_cannot_race_an_active_send(sandbox, client):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    store.execute('''INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,channel,status,created_at,updated_at)
        VALUES ('sending',?,'draft',1,'Approved reply','brand@example.com','','email','sending',?,?)''',
        (deal['id'], time.time(), time.time()))
    assert move(client, deal, 'negotiating').status_code == 409
    assert store.one('SELECT * FROM deals') == deal


def test_two_tabs_cannot_both_overwrite_the_same_version(sandbox):
    store = sandbox.extensions['brands'].store
    deal = conversation(store)
    def attempt(stage):
        client = sandbox.test_client()
        token = client.get('/api/session').json['csrf']
        client.environ_base['HTTP_X_CSRF_TOKEN'] = token
        return move(client, deal, stage).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(attempt, ['negotiating', 'confirmed']))
    assert sorted(responses) == [200, 409]
    assert store.one('SELECT version FROM deals')['version'] == deal['version'] + 1


def test_move_invalidates_a_previously_approved_send_preview(sandbox, client):
    service = sandbox.extensions['brands']; store = service.store
    deal = conversation(store)
    message = store.one('SELECT id FROM messages')
    saved = client.post('/api/brands/' + deal['id'] + '/draft', json={
        'message_id': message['id'], 'body': 'Thanks for reaching out. Can you share your brief?', 'version': 0}).json
    store.put('gmail_email', deal['account']); store.put('gmail_tokens', {'test': True})
    preview = client.post('/api/brands/drafts/' + saved['id'] + '/preview', json={'version': saved['version']}).json
    assert move(client, deal, 'confirmed').status_code == 200
    assert client.post('/api/brands/send', json={'confirmed': True, 'review_token': preview['review_token']}).status_code == 409
    assert not store.all('SELECT * FROM outbox')


def test_authentication_csrf_and_unknown_card(live):
    client = live.test_client()
    assert client.patch('/api/brands/missing/stage', json={'stage': 'new', 'version': 1}).status_code == 401
    client = live_client(live)
    assert client.patch('/api/brands/missing/stage', json={'stage': 'new', 'version': 1}, headers={'X-CSRF-Token': ''}).status_code == 403
    assert client.patch('/api/brands/missing/stage', json={'stage': 'new', 'version': 1}).status_code == 404
