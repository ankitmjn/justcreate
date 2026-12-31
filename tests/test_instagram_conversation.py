from unittest.mock import Mock

import pytest

from replylane.meta import MetaError
from test_brands import ingest, live_client


def setup_link(app):
    service, deal, message = ingest(app)
    service.meta.request = Mock(return_value={'id': deal['contact'], 'username': 'actual.sender_1'})
    return service, deal, '/api/brands/' + deal['id'] + '/instagram-conversation'


def test_link_uses_verified_sender_without_changing_draft_or_send_window(live):
    service, deal, path = setup_link(live)
    message = service.store.one('SELECT id FROM messages WHERE deal_id=?', (deal['id'],))
    service.store.execute('''INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at)
        VALUES ('saved-draft',?,?,?,'manual',1,1)''', (deal['id'], message['id'], 'Keep this exact reply.'))
    service.store.execute("UPDATE deals SET name='A different display name',last_inbound=1 WHERE id=?", (deal['id'],))
    before = service.detail(deal['id'])
    result = live_client(live).get(path)
    assert result.status_code == 200
    assert result.json == {'url': 'https://ig.me/m/actual.sender_1',
                           'username': 'actual.sender_1', 'account_username': 'creator'}
    service.meta.request.assert_called_once_with('GET', deal['contact'], 'test-access-token', {'fields': 'id,username'})
    assert service.detail(deal['id']) == before
    assert before['reply_window']['mode'] == 'closed'
    assert result.headers['Cache-Control'] == 'no-store'


def test_link_cache_refreshes_changed_username_and_checks_connection_first(live):
    service, deal, path = setup_link(live)
    client = live_client(live)
    assert client.get(path).status_code == 200
    assert client.get(path).status_code == 200
    assert service.meta.request.call_count == 1
    key = (deal['account'], deal['contact'])
    service.instagram_links[key]['expires'] = 0
    service.meta.request.return_value['username'] = 'updated.sender'
    assert client.get(path).json['url'] == 'https://ig.me/m/updated.sender'
    assert service.meta.request.call_count == 2
    live.extensions['store'].execute("UPDATE account SET id='another-account'")
    assert client.get(path).status_code == 409
    assert service.meta.request.call_count == 2


@pytest.mark.parametrize('profile', [
    {}, {'id': 'another-person', 'username': 'valid'},
    {'id': 'brand-person', 'username': None},
    {'id': 'brand-person', 'username': ''},
    {'id': 'brand-person', 'username': '../other'},
    {'id': 'brand-person', 'username': 'person?redirect=elsewhere'},
    {'id': 'brand-person', 'username': 'x' * 31},
])
def test_unverified_or_invalid_profile_never_produces_a_link(live, profile):
    service, deal, path = setup_link(live)
    service.meta.request.return_value = profile
    result = live_client(live).get(path)
    assert result.status_code == 502
    assert 'url' not in result.json
    assert not service.instagram_links


def test_provider_error_can_be_retried_without_cached_failure(live):
    service, deal, path = setup_link(live)
    service.meta.request.side_effect = [MetaError('Instagram requests are on cooldown.', 'retry'),
                                        {'id': deal['contact'], 'username': 'recovered'}]
    client = live_client(live)
    assert client.get(path).status_code == 502
    assert client.get(path).json['url'] == 'https://ig.me/m/recovered'
    assert not service.meta.sends


@pytest.mark.parametrize('change', ['dismissed', 'channel', 'disconnected', 'missing-account'])
def test_ineligible_conversations_do_not_call_meta(live, change):
    service, deal, path = setup_link(live)
    if change == 'dismissed':
        service.store.execute('UPDATE deals SET dismissed_at=1')
    elif change == 'channel':
        service.store.execute("UPDATE deals SET channel='email'")
    elif change == 'disconnected':
        live.extensions['store'].execute("UPDATE account SET status='disconnected'")
    else:
        live.extensions['store'].execute('DELETE FROM account')
    assert live_client(live).get(path).status_code == 409
    service.meta.request.assert_not_called()


def test_link_requires_authentication_and_an_existing_deal(live):
    service, deal, path = setup_link(live)
    assert live.test_client().get(path).status_code == 401
    assert live_client(live).get('/api/brands/missing/instagram-conversation').status_code == 404
    service.meta.request.assert_not_called()


def test_sample_conversations_never_link_to_real_people(sandbox, client):
    service, deal, path = setup_link(sandbox)
    result = client.get(path)
    assert result.status_code == 409
    assert 'Sample conversations' in result.json['error']
    service.meta.request.assert_not_called()
