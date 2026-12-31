import pytest

from replylane.brand_email import EmailError
from replylane.brand_store import BrandStore
from replylane.brands import suggests_pass
from replylane.meta import MetaError
from test_brand_removal import conversation
from test_brands import live_client
from test_reply_budget import FLEXIBLE, OFFER, creator_kit, draft
from test_reply_stage import prepared


PASS = ("hey, thank you for reaching out. i'll have to pass on this one as the fixed budget "
        "is below my usual rates. i hope we can work together on a future campaign.")


@pytest.mark.parametrize('body', [
    PASS, 'I’ll pass.', 'Thank you! I will have to pass on this campaign.',
    'Thanks, but I’ll pass on this.', 'I’ll pass on this deal as it’s below my rates.',
    'Unfortunately, I have to decline your offer.', 'We’re going to pass this time.',
    'Thanks for reaching out. I am not taking on event appearances at the moment.',
    'I’m not taking on gifted or barter collaborations at the moment.',
])
def test_declines_are_recognized_from_reviewed_text(body):
    assert suggests_pass(body)


@pytest.mark.parametrize('body', [
    "I'll pass this on to my manager.", "I'll pass on this brief to our team.",
    "I won't pass on this one.", "If that's the limit, I'll pass.",
    "I may have to pass.", "I'll pass on this one unless you can revise the fee.",
    "I'll have to pass on this one. Could you increase the budget?",
    "I'll pass on this one, but I can do a story.", "I'll pass on this one to my manager.",
    "I’ll pass on this. I’m open to a revised offer.", "I’ll pass on this one. My rate is INR 15,000.",
    "They said I'll pass on this one.", 'Can you send the brief?',
    'Thanks. I’m currently prioritizing paid collaborations. Is there a fixed campaign budget available?',
])
def test_ambiguous_mentions_and_counters_do_not_remove(body):
    assert not suggests_pass(body)


@pytest.mark.parametrize('channel', ['instagram', 'email'])
@pytest.mark.parametrize('stage', ['inbox', 'new', 'negotiating'])
def test_pass_is_removed_only_after_acceptance_and_stays_removed_until_restored(live, channel, stage):
    service, before, message, token = prepared(live, channel, stage, text=PASS)
    client = live_client(live)
    route = '/api/brands/' + before['id']
    assert service.preview('draft1', 1)['remove_on_send'] is True
    assert client.get(route).json['deal'] == before
    assert not service.store.all('SELECT * FROM outbox')
    result = service.send(token)
    assert result['status'] == 'accepted'
    assert 'Removed from the board.' in result['detail'] and 'In conversation' not in result['detail']
    assert service.send(token) == result
    assert not client.get('/api/brands').json['deals']
    assert not client.get('/api/brands?view=other').json['deals']
    removed, = client.get('/api/brands?view=removed').json['deals']
    assert removed['stage'] == 'declined' and removed['version'] == before['version'] + 1
    service.store.ingest(channel, before['account'], before['thread'], before['contact'],
                         before['name'], before['subject'], 'later', 'Can we revisit?', message['happened_at'] + 1)
    BrandStore(service.store.path)
    assert not client.get('/api/brands').json['deals']
    assert not client.get('/api/brands?view=other').json['deals']
    data = client.get(route).json
    assert len(data['messages']) == 2 and len(data['sent']) == 1
    assert data['sent'][0]['body'] == PASS and data['drafts'][0]['body'] == PASS
    assert data['deal']['dismissed_at'] > 0
    assert client.post(route + '/restore', json={'version': removed['version']}).status_code == 409
    restored = client.post(route + '/restore', json={'version': data['deal']['version']})
    assert restored.status_code == 200
    assert not client.get('/api/brands?view=removed').json['deals']
    row, = client.get('/api/brands').json['deals']
    assert row['stage'] == ('new' if stage == 'inbox' else stage)
    assert not row['stage_before_pass']


@pytest.mark.parametrize('enquiry,remove', [(OFFER, True), (FLEXIBLE, False)])
def test_real_media_kit_budget_decision_carries_through_preview_and_send(sandbox, client, enquiry, remove):
    body = draft(enquiry, creator_kit())['draft_reply']
    service, before, _, _ = prepared(sandbox, text=body)
    preview = client.post('/api/brands/drafts/draft1/preview', json={'version': 1}).json
    assert preview['remove_on_send'] is remove
    assert client.post('/api/brands/send', json={'review_token': preview['review_token']}).status_code == 400
    assert client.get('/api/brands').json['deals'][0]['stage'] == 'new'
    result = client.post('/api/brands/send', json={'confirmed': True,
                         'review_token': preview['review_token'], 'remove_on_send': remove}).json
    assert result['status'] == 'simulated'
    assert bool(client.get('/api/brands?view=removed').json['deals']) is remove
    if not remove:
        assert client.get('/api/brands').json['deals'][0]['stage'] == 'negotiating'


@pytest.mark.parametrize('body,choice', [(PASS, False), ('The timing doesn’t work for us.', True)])
def test_creator_can_override_default_and_retries_cannot_reverse_it(live, body, choice):
    service, before, _, token = prepared(live, text=body)
    client = live_client(live)
    payload = dict(confirmed=True, review_token=token)
    assert client.post('/api/brands/send', json=dict(payload, remove_on_send='false')).status_code == 400
    first = client.post('/api/brands/send', json=dict(payload, remove_on_send=choice)).json
    assert first['status'] == 'accepted'
    if choice:
        current = client.get('/api/brands?view=removed').json['deals'][0]
        assert client.post('/api/brands/' + before['id'] + '/restore',
                           json={'version': current['version']}).status_code == 200
    assert client.post('/api/brands/send', json=dict(payload, remove_on_send=not choice)).json == first
    assert client.get('/api/brands').json['deals'][0]['stage'] == ('new' if choice else 'negotiating')
    assert len(service.store.all('SELECT * FROM outbox')) == 1


@pytest.mark.parametrize('outcome', ['sent', 'not_sent'])
@pytest.mark.parametrize('choice', [True, False])
@pytest.mark.parametrize('failure', ['unknown', 'rejected'])
def test_uncertain_pass_uses_the_reviewed_choice_only_when_confirmed(live, outcome, choice, failure):
    service, before, _, token = prepared(live, text=PASS)
    def fail(*args):
        raise MetaError('Check your inbox', failure)
    service.meta.send_message = fail
    result = service.send(token, choice)
    assert result['status'] in ('unknown', 'failed')
    assert service.store.one('SELECT * FROM deals') == before
    service.store.execute("UPDATE drafts SET body='Other wording',version=version+1")
    client = live_client(live)
    checked = client.post('/api/brands/outbox/' + result['id'] + '/resolve',
                          json={'confirmed': True, 'outcome': outcome})
    assert checked.status_code == 200
    after = service.store.one('SELECT * FROM deals')
    assert bool(after['dismissed_at']) == (choice and outcome == 'sent')
    assert after['stage'] == ('new' if outcome == 'not_sent' else 'declined' if choice else 'negotiating')


@pytest.mark.parametrize('stage', ['confirmed', 'content_due', 'posted', 'payment_pending', 'paid', 'archived'])
def test_pass_does_not_hide_existing_commitments_or_closed_deals(live, stage):
    service, before, _, token = prepared(live, stage=stage, text=PASS)
    assert service.preview('draft1', 1)['remove_on_send'] is None
    assert service.send(token)['status'] == 'accepted'
    assert service.store.one('SELECT * FROM deals') == before


def test_final_edit_overrides_prior_pass_suggestion(live):
    service, deal, message, old = prepared(live, text=PASS)
    client = live_client(live)
    saved = client.post('/api/brands/' + deal['id'] + '/draft', json={
        'message_id': message['id'], 'version': 1, 'body': 'Could you meet my rate instead?'}).json
    assert client.post('/api/brands/send', json={'confirmed': True, 'review_token': old,
                                                'remove_on_send': True}).status_code == 409
    preview = service.preview('draft1', saved['version'])
    assert preview['remove_on_send'] is False
    assert service.send(preview['review_token'])['status'] == 'accepted'
    assert client.get('/api/brands').json['deals'][0]['stage'] == 'negotiating'


def test_manual_decline_from_partnership_form_and_restore(sandbox, client):
    service = sandbox.extensions['brands']
    deal = conversation(service.store, stage='negotiating')
    route = '/api/brands/' + deal['id']
    updated = client.patch(route, json=dict(deal, stage='declined', notes='Timing conflict')).json['deal']
    assert updated['dismissed_at'] and not client.get('/api/brands').json['deals']
    assert client.post(route + '/restore', json={'version': updated['version']}).status_code == 200
    restored, = client.get('/api/brands').json['deals']
    assert restored['stage'] == 'negotiating' and restored['notes'] == 'Timing conflict'
    assert not service.store.all('SELECT * FROM outbox')


def test_pass_preserves_a_stage_changed_while_sending(live):
    service, _, _, token = prepared(live, text=PASS)
    def send(*args):
        service.store.execute("UPDATE deals SET stage='confirmed',user_edited=1,version=version+1")
        return 'accepted'
    service.meta.send_message = send
    result = service.send(token)
    assert 'Removed' not in result['detail']
    assert service.store.one('SELECT stage,dismissed_at FROM deals') == {'stage': 'confirmed', 'dismissed_at': 0}


def test_legacy_unknown_pass_uses_the_actual_outbound_body_after_upgrade(live):
    service, _, _, token = prepared(live, text=PASS)
    def fail(*args):
        raise MetaError('Check your inbox', 'unknown')
    service.meta.send_message = fail
    result = service.send(token)
    service.store.execute('ALTER TABLE deals DROP COLUMN stage_before_pass')
    service.store.execute('ALTER TABLE outbox DROP COLUMN remove_on_send')
    service.store.execute("UPDATE drafts SET body='Can you share your timing?',version=version+1")
    store = BrandStore(service.store.path)
    assert not store.one('SELECT dismissed_at FROM deals')['dismissed_at']
    response = live_client(live).post('/api/brands/outbox/' + result['id'] + '/resolve',
                                     json={'confirmed': True, 'outcome': 'sent'})
    assert response.status_code == 200
    assert store.one('SELECT stage_before_pass FROM deals')['stage_before_pass'] == 'new'


def test_confirming_old_failed_pass_cannot_hide_a_newer_conversation(live):
    service, before, message, token = prepared(live, channel='email', text=PASS)
    def fail(*args):
        raise EmailError('Test refusal', unknown=False)
    service.email.send = fail
    result = service.send(token)
    assert result['status'] == 'failed'
    client = live_client(live)
    saved = client.post('/api/brands/' + before['id'] + '/draft', json={
        'message_id': message['id'], 'version': 1, 'body': 'Can you share the new brief?'}).json
    service.email.send = lambda *args: 'accepted'
    assert service.send(service.preview('draft1', saved['version'])['review_token'])['status'] == 'accepted'
    checked = client.post('/api/brands/outbox/' + result['id'] + '/resolve',
                          json={'confirmed': True, 'outcome': 'sent'})
    assert checked.status_code == 200
    assert client.get('/api/brands').json['deals'][0]['stage'] == 'negotiating'
