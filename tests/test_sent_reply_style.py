"""Provider calls are stubbed. Only the approved, sent text can teach a reply style."""
import time
import uuid

import pytest

from replylane.brand_email import EmailError
from replylane.meta import MetaError
from test_beta import beta, join
from test_brands import live_client
from test_media_kit import saved, reel_kit
from test_reply_stage import prepared
from test_reply_voice import CUSTOM, INCOMING, save, suggestion, voice


def connected(app, channel='instagram', message=INCOMING):
    service = app.extensions['brands']
    if channel == 'email':
        account = 'creator@example.com'
        service.store.put('gmail_email', account)
        service.store.put('gmail_tokens', 'fake-test-tokens')
    else:
        account = service.automation.one('SELECT id FROM account')['id']
    ident = uuid.uuid4().hex
    deal, _ = service.store.ingest(channel, account, ident, 'brand', 'Brand', 'Campaign',
                                   ident, message, time.time())
    return deal, service.store.one('SELECT * FROM messages WHERE deal_id=?', (deal,))


def preview(client, draft):
    response = client.post('/api/brands/drafts/' + draft['id'] + '/preview',
                           json={'version': draft['version']})
    assert response.status_code == 200, response.json
    assert response.json['body'] == draft['body']
    return response.json['review_token']


def send(client, token):
    response = client.post('/api/brands/send', json={'review_token': token, 'confirmed': True})
    assert response.status_code == 200, response.json
    return response.json


@pytest.mark.parametrize('channel', ['instagram', 'email'])
def test_only_final_approved_edit_teaches_next_similar_enquiry(live, channel):
    client = live_client(live)
    saved(client)
    service = live.extensions['brands']
    delivered = []
    service.meta.send_message = lambda *args: delivered.append(args[2]['text']) or 'accepted'
    service.email.send = lambda *args: delivered.append(args[2]) or 'accepted'
    deal, msg = connected(live, channel)
    generated = suggestion(client, deal, msg)
    first = save(client, deal, msg, generated['draft_reply'] + ' Just an unfinished edit.')
    old_preview = preview(client, first)
    final = save(client, deal, msg, CUSTOM, first['version'])
    assert client.post('/api/brands/send', json={'confirmed': True, 'review_token': old_preview}).status_code == 409
    token = preview(client, final)
    assert voice(client, channel)['count'] == 0 and not delivered
    result = send(client, token)
    assert result['status'] == 'accepted' and delivered == [CUSTOM]
    state = voice(client, channel)
    assert [e['body'] for e in state['examples']] == [CUSTOM]
    assert send(client, token) == result and delivered == [CUSTOM]
    assert voice(client, channel) == state
    next_reply = suggestion(client, *connected(live, channel))
    assert next_reply['draft_reply'] == CUSTOM and next_reply['reply_voice']['method'] == 'example'
    assert next_reply['requires_review'] and not next_reply['can_auto_send']
    assert voice(client, 'email' if channel == 'instagram' else 'instagram')['count'] == 0
    client.post('/api/reply-voice/forget', json={'channel': channel, 'draft_id': final['id'], 'version': state['version']})
    assert send(client, token) == result and voice(client, channel)['count'] == 0


def test_unchanged_suggestion_is_never_a_style_example_even_after_cache_rotation(live):
    client = live_client(live)
    saved(client)
    service = live.extensions['brands']
    service.meta.send_message = lambda *args: 'accepted'
    deal, msg = connected(live)
    generated = suggestion(client, deal, msg)
    unedited = save(client, deal, msg, generated['draft_reply'], kit_version=1)
    service.store.execute('DELETE FROM reply_voice_generated')
    unedited = save(client, deal, msg, unedited['body'], unedited['version'], 1)
    assert send(client, preview(client, unedited))['status'] == 'accepted'
    assert voice(client)['total'] == 0


def test_later_draft_edits_never_replace_the_approved_text(live):
    client = live_client(live)
    service, deal, msg, token = prepared(live, text=CUSTOM)
    def provider(*args):
        save(client, deal['id'], msg, 'An unrelated version that has not been sent.', 1)
        return 'accepted'
    service.meta.send_message = provider
    assert service.send(token)['status'] == 'accepted'
    assert voice(client)['examples'][0]['body'] == CUSTOM
    save(client, deal['id'], msg, 'Here is another edit for next week.', 2)
    assert voice(client)['examples'][0]['body'] == CUSTOM


@pytest.mark.parametrize('channel', ['instagram', 'email'])
@pytest.mark.parametrize('outcome', ['sent', 'not_sent'])
def test_unconfirmed_result_requires_inbox_confirmation_and_uses_original_body(live, channel, outcome):
    client = live_client(live)
    service, deal, msg, token = prepared(live, channel, text=CUSTOM)
    def fail(*args):
        if channel == 'email':
            raise EmailError('Rejected', unknown=False)
        raise MetaError('Unconfirmed', 'unknown')
    service.meta.send_message = service.email.send = fail
    result = service.send(token)
    assert result['status'] in ('failed', 'unknown') and voice(client, channel)['total'] == 0
    save(client, deal['id'], msg, 'This different version is still a draft.', 1)
    path = '/api/brands/outbox/' + result['id'] + '/resolve'
    data = {'confirmed': True, 'outcome': outcome}
    assert client.post(path, json=data).status_code == 200
    assert [row['body'] for row in voice(client, channel)['examples']] == ([CUSTOM] if outcome == 'sent' else [])
    assert client.post(path, json=data).status_code == 409


@pytest.mark.parametrize('when', ['before', 'during'])
def test_learning_pause_is_respected_at_claim_and_at_acceptance(live, when):
    client = live_client(live)
    service, _, _, token = prepared(live, text=CUSTOM)
    def toggle(enabled):
        response = client.post('/api/reply-voice/settings', json={
            'channel': 'instagram', 'version': voice(client)['version'], 'enabled': enabled})
        assert response.status_code == 200
    if when == 'before':
        toggle(False)
    def provider(*args):
        toggle(when == 'before')
        return 'accepted'
    service.meta.send_message = provider
    assert service.send(token)['status'] == 'accepted'
    assert voice(client)['total'] == 0


def test_simulated_send_does_not_teach_style(sandbox, client):
    service, _, _, token = prepared(sandbox, text=CUSTOM)
    assert service.send(token)['status'] == 'simulated' and voice(client)['total'] == 0


def test_learning_failure_cannot_undo_or_retry_an_accepted_reply(live, monkeypatch):
    service, _, _, token = prepared(live, text=CUSTOM)
    def broken(db, *args):
        db.execute('UPDATE reply_voice_state SET enabled=0')
        raise RuntimeError('Failed to store style example')
    monkeypatch.setattr(service.reply_voice, 'learn', broken)
    first = service.send(token)
    assert first['status'] == 'accepted' and service.send(token) == first
    assert len(service.store.all('SELECT * FROM outbox')) == 1
    assert voice(live_client(live))['enabled']


def test_similar_commercials_use_sent_tone_but_current_prices_and_only_in_this_workspace(beta):
    alice, _, app = join(beta)
    bob, _, _ = join(beta, 'other@example.com', 'Other')
    kit = saved(alice, reel_kit())
    service = app.extensions['brands']
    service.email.send = lambda *args: 'accepted'
    brief = 'Can you share your commercials for a non collab Reel?'
    deal, msg = connected(app, 'email', brief)
    reply = 'hey, thanks for reaching out! i charge ₹25,000 for this. cheers!'
    assert send(alice, preview(alice, save(alice, deal, msg, reply)))['status'] == 'accepted'
    for i in range(2):
        other, message = connected(app, 'email', INCOMING)
        text = 'Hello! Thank you for getting in touch. Can we discuss a paid budget for project %d?' % i
        assert send(alice, preview(alice, save(alice, other, message, text)))['status'] == 'accepted'
    kit['rates'][1]['amount'] = '19500'
    saved(alice, kit)
    result = suggestion(alice, *connected(app, 'email', brief))['draft_reply']
    assert result.startswith('hey, thanks for reaching out!') and result.endswith('cheers!')
    assert '₹19,500' in result and '25,000' not in result
    assert voice(bob, 'email')['total'] == 0
