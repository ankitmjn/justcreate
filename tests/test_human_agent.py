import json
import time

import pytest

from replylane.brands import BrandError
from replylane.meta import MetaError
from test_brands import incoming, live_client
from test_media_kit import reel_kit, saved


def prepare(app, age=2 * 86400, approved=True, source='manual'):
    service = app.extensions['brands']
    if approved:
        service.config.meta_human_agent_approved_app_id = service.config.meta_app_id
    service.receive(incoming(app, stamp=time.time() - age))
    deal = service.store.one('SELECT * FROM deals')
    message = service.store.one('SELECT * FROM messages')
    now = time.time()
    service.store.execute('''INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at)
                            VALUES (?,?,?,?,?,?,?)''',
                          ('human-draft', deal['id'], message['id'],
                           'I checked the location you sent. Could you confirm the visit time?', source, now, now))
    return service, deal, message


@pytest.mark.parametrize('age,approved,mode', [
    (86400 - 31, True, 'standard'), (86400 - 30, True, 'human_agent'),
    (2 * 86400, True, 'human_agent'), (7 * 86400 - 31, True, 'human_agent'),
    (7 * 86400 - 30, True, 'closed'), (8 * 86400, True, 'closed'),
    (2 * 86400, False, 'closed'), (60, False, 'standard')])
def test_window_boundaries(live, monkeypatch, age, approved, mode):
    service, deal, _ = prepare(live, approved=approved)
    now = time.time()
    monkeypatch.setattr('replylane.brands.time.time', lambda: now)
    deal['last_inbound'] = now - age
    assert service.reply_window(deal)['mode'] == mode


def test_approval_is_tied_to_exact_meta_app(live):
    service, deal, _ = prepare(live)
    service.config.meta_human_agent_approved_app_id = 'different-app'
    assert service.reply_window(deal)['mode'] == 'closed'
    with pytest.raises(BrandError):
        service.preview('human-draft', 1, True)


def test_manual_reply_uses_tag_and_duplicate_sends_are_idempotent(live):
    service, deal, _ = prepare(live)
    calls = []
    service.meta.request = lambda *args, **kwargs: calls.append(kwargs['body']) or {'message_id': 'human-message'}
    preview = service.preview('human-draft', 1, True)
    assert preview['reply_mode'] == 'human_agent'
    result = service.send(preview['review_token'])
    assert service.send(preview['review_token'])['id'] == result['id']
    assert result['status'] == 'accepted'
    assert 'Human Agent' in result['detail']
    assert len(calls) == 1
    assert calls[0]['messaging_type'] == 'MESSAGE_TAG'
    assert calls[0]['tag'] == 'HUMAN_AGENT'
    assert calls[0]['recipient'] == {'id': deal['contact']}


@pytest.mark.parametrize('confirmation', [None, False, 'true', 1])
def test_human_composition_requires_explicit_confirmation(live, confirmation):
    service, _, _ = prepare(live)
    with pytest.raises(BrandError, match='Confirm'):
        service.preview('human-draft', 1, confirmation)
    assert not service.store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('generated_kind', ['source', 'analysis', 'fingerprint'])
def test_saving_unchanged_generated_text_does_not_make_it_manual(live, generated_kind):
    service, deal, message = prepare(live, source='local_qwen' if generated_kind == 'source' else 'edited')
    draft = service.store.one('SELECT * FROM drafts')
    if generated_kind == 'analysis':
        service.store.execute('UPDATE messages SET analysis=?', (json.dumps({'draft_reply': draft['body']}),))
    if generated_kind == 'fingerprint':
        with service.store.connect() as db:
            service.reply_voice.generated(db, draft['body'])
    with pytest.raises(BrandError, match='manual reply'):
        service.preview(draft['id'], draft['version'], True)
    assert not service.store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('change', ['revoke', 'expiry', 'incoming', 'edit'])
def test_human_send_rechecks_approved_preview(live, change):
    service, deal, _ = prepare(live)
    token = service.preview('human-draft', 1, True)['review_token']
    if change == 'revoke':
        service.config.meta_human_agent_approved_app_id = ''
    elif change == 'expiry':
        service.store.execute('UPDATE deals SET last_inbound=?', (time.time() - 7 * 86400,))
    elif change == 'incoming':
        service.receive(incoming(live, mid='new-human-message'))
    else:
        service.store.execute("UPDATE drafts SET body='Changed reply',version=version+1")
    with pytest.raises(BrandError):
        service.send(token)
    assert not service.store.all('SELECT * FROM outbox')


def test_standard_preview_cannot_silently_become_human_agent(live):
    service, _, _ = prepare(live, age=60)
    token = service.preview('human-draft', 1)['review_token']
    service.store.execute('UPDATE deals SET last_inbound=?', (time.time() - 2 * 86400,))
    with pytest.raises(BrandError):
        service.send(token)
    assert not service.store.all('SELECT * FROM outbox')


def test_standard_sends_do_not_include_tag(live):
    service, _, _ = prepare(live, age=60)
    calls = []
    service.meta.request = lambda *args, **kwargs: calls.append(kwargs['body']) or {'message_id': 'standard-message'}
    service.send(service.preview('human-draft', 1)['review_token'])
    assert calls[0]['messaging_type'] == 'RESPONSE'
    assert 'tag' not in calls[0]


@pytest.mark.parametrize('tag,recipient,approved', [
    ('OTHER_TAG', {'id': 'person'}, True), ('HUMAN_AGENT', {'comment_id': 'comment'}, True),
    ('HUMAN_AGENT', {'id': 'person'}, False)])
def test_provider_rejects_ineligible_tag(live, tag, recipient, approved):
    service, _, _ = prepare(live, approved=approved)
    service.meta.request = lambda *args, **kwargs: pytest.fail('No provider call allowed')
    with pytest.raises(MetaError):
        service.meta.send_message('account', recipient, {'text': 'Reply'}, 'token', tag=tag)


def test_manual_window_api_exposes_mode_and_requires_confirmation(live):
    service, deal, _ = prepare(live)
    client = live_client(live)
    saved(client, reel_kit())
    detail = client.get('/api/brands/' + deal['id']).json
    assert detail['reply_window']['mode'] == 'human_agent'
    assert detail['send_blocker'] == ''
    assert client.post('/api/brands/drafts/human-draft/preview', json={'version': 1}).status_code == 409
    assert client.post('/api/brands/drafts/human-draft/preview', json={'version': 1, 'human_confirmed': True}).status_code == 200
    assert client.post('/api/brands/' + deal['id'] + '/personalize', json={}).status_code == 409
    assert not service.store.all('SELECT * FROM outbox')


def test_background_review_does_not_create_a_reply_for_human_window(live):
    service, _, _ = prepare(live)
    service.store.execute('DELETE FROM drafts')
    class AI:
        def analyze(self, *args, **kwargs):
            return dict(is_campaign_request=True, brand='Aster Studio', draft_reply='A generated reply.')
    service.assistant_factory = AI
    assert service.analyze_one()
    assert not service.store.all('SELECT * FROM drafts')
    assert json.loads(service.store.one('SELECT analysis FROM messages')['analysis'])['human_agent_manual']
