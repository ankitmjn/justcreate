import time

import pytest

from replylane.brand_email import EmailError
from replylane.brands import BrandError
from replylane.meta import MetaError
from test_brands import draft, ingest, incoming, live_client


def prepared(app, channel='instagram', stage='new', text=None):
    service = app.extensions['brands']
    if channel == 'instagram':
        service, deal, message = ingest(app)
    else:
        service.store.put('gmail_email', 'creator@example.com')
        service.store.put('gmail_tokens', 'fake-test-tokens')
        ident, _ = service.store.ingest('email', 'creator@example.com', 'email-thread',
            'brand@example.com', 'Brand', 'Campaign', 'email-message',
            'Can we collaborate on a paid campaign?', time.time())
        deal = service.store.one('SELECT * FROM deals WHERE id=?', (ident,))
        message = service.store.one('SELECT * FROM messages WHERE deal_id=?', (ident,))
    service.store.execute('UPDATE deals SET stage=? WHERE id=?', (stage, deal['id']))
    deal = service.store.one('SELECT * FROM deals WHERE id=?', (deal['id'],))
    service.meta.send_message = lambda *args: 'instagram-accepted'
    service.email.send = lambda *args: 'gmail-accepted'
    token = draft(service, deal, message, text) if text else draft(service, deal, message)
    return service, deal, message, token


@pytest.mark.parametrize('channel', ['instagram', 'email'])
@pytest.mark.parametrize('stage', ['new', 'inbox'])
def test_accepted_reply_moves_card_into_conversation(live, channel, stage):
    service, before, _, token = prepared(live, channel, stage)
    result = service.send(token)
    after = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    assert result['status'] == 'accepted'
    assert after['stage'] == 'negotiating'
    assert after['version'] == before['version'] + 1
    assert after['user_edited'] == 1
    assert after['updated_at'] >= before['updated_at']
    assert 'Moved to In conversation.' in result['detail']
    board = live_client(live).get('/api/brands').json['deals']
    assert next(row for row in board if row['id'] == before['id'])['stage'] == 'negotiating'


def test_sandbox_reply_demonstrates_the_same_transition(sandbox):
    service, before, _, token = prepared(sandbox)
    service.meta.send_message = lambda *args: pytest.fail('Sandbox must never contact Instagram')
    result = service.send(token)
    assert result['status'] == 'simulated'
    assert service.store.one('SELECT stage FROM deals WHERE id=?', (before['id'],))['stage'] == 'negotiating'


@pytest.mark.parametrize('stage', ['negotiating', 'confirmed', 'content_due', 'posted',
                                   'payment_pending', 'paid', 'declined', 'archived', 'not_campaign'])
def test_reply_never_advances_or_reopens_other_stages(live, stage):
    service, before, _, token = prepared(live, stage=stage)
    assert service.send(token)['status'] == 'accepted'
    after = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    assert after == before


@pytest.mark.parametrize('channel', ['instagram', 'email'])
@pytest.mark.parametrize('status', ['failed', 'unknown'])
def test_provider_failure_keeps_original_stage_and_version(live, channel, status):
    service, before, _, token = prepared(live, channel)
    def fail(*args):
        if channel == 'instagram':
            raise MetaError('Test send failure', 'unknown' if status == 'unknown' else 'rejected')
        raise EmailError('Test send failure', unknown=status == 'unknown')
    if channel == 'instagram':
        service.meta.send_message = fail
    else:
        service.email.send = fail
    assert service.send(token)['status'] == status
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == before


def test_saving_and_previewing_a_reply_do_not_move_the_card(live):
    service, before, message, _ = prepared(live)
    client = live_client(live)
    response = client.post('/api/brands/' + before['id'] + '/draft', json={
        'message_id': message['id'], 'version': 1,
        'body': 'Thanks for reaching out. Can you share the campaign details?'})
    assert response.status_code == 200
    assert client.post('/api/brands/drafts/draft1/preview', json={'version': response.json['version']}).status_code == 200
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == before
    assert not service.store.all('SELECT * FROM outbox')


def test_retry_does_not_move_a_manually_returned_card_or_send_again(live):
    service, before, _, token = prepared(live)
    calls = []
    service.meta.send_message = lambda *args: calls.append(args) or 'accepted'
    first = service.send(token)
    service.store.execute("UPDATE deals SET stage='new',version=version+1 WHERE id=?", (before['id'],))
    edited = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    second = service.send(token)
    assert second == first
    assert len(calls) == 1
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == edited


@pytest.mark.parametrize('stage', ['inbox', 'confirmed', 'declined', 'archived'])
def test_stage_changed_during_provider_call_is_preserved(live, stage):
    service, before, _, token = prepared(live)
    edited = []
    def send(*args):
        service.store.execute('UPDATE deals SET stage=?,version=version+1,user_edited=1 WHERE id=?', (stage, before['id']))
        edited.append(service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)))
        return 'accepted'
    service.meta.send_message = send
    assert service.send(token)['status'] == 'accepted'
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == edited[0]


def test_new_inbound_during_send_still_starts_the_conversation(live):
    service, before, _, token = prepared(live)
    def send(*args):
        service.receive(incoming(live, mid='later-message', stamp=time.time() + .1))
        return 'accepted'
    service.meta.send_message = send
    service.send(token)
    after = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    assert after['stage'] == 'negotiating'
    assert after['version'] == before['version'] + 2


@pytest.mark.parametrize('outcome', ['sent', 'not_sent'])
def test_reviewing_an_uncertain_send_moves_only_when_confirmed_sent(live, outcome):
    service, before, _, token = prepared(live)
    def fail(*args):
        raise MetaError('Unconfirmed result', 'unknown')
    service.meta.send_message = fail
    result = service.send(token)
    client = live_client(live)
    response = client.post('/api/brands/outbox/' + result['id'] + '/resolve', json={
        'confirmed': True, 'outcome': outcome})
    assert response.status_code == 200
    after = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    assert after['stage'] == ('negotiating' if outcome == 'sent' else 'new')
    assert after['version'] == before['version'] + (1 if outcome == 'sent' else 0)
    assert client.post('/api/brands/outbox/' + result['id'] + '/resolve', json={
        'confirmed': True, 'outcome': outcome}).status_code == 409
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == after


@pytest.mark.parametrize('stage,removed', [('paid', 0), ('new', 123)])
def test_resolving_send_preserves_later_and_removed_cards(live, stage, removed):
    service, before, _, token = prepared(live)
    def fail(*args):
        raise MetaError('Unconfirmed result', 'unknown')
    service.meta.send_message = fail
    result = service.send(token)
    service.store.execute('UPDATE deals SET stage=?,dismissed_at=?,version=version+1 WHERE id=?',
                          (stage, removed, before['id']))
    edited = service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],))
    client = live_client(live)
    assert client.post('/api/brands/outbox/' + result['id'] + '/resolve', json={
        'confirmed': True, 'outcome': 'sent'}).status_code == 200
    assert service.store.one('SELECT * FROM deals WHERE id=?', (before['id'],)) == edited
