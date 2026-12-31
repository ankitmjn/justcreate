import json

import pytest

from replylane.media_reply import personalize, requested_contacts
from test_beta import beta, join
from test_brands import incoming, live_client
from test_invoices import pdf_text, save_profile
from test_media_kit import reel_kit, saved
from test_reply_voice import add_example, enquiry, save, suggestion


PHONE = '+91 90000 00001'
ENQUIRY = ('I am reaching out for potential brand collaboration with Big Basket.\n\n'
           'Deliverables: 1 non Collab reel\n\n'
           'Kindly help me with your commercials, current city and contact number.\n\nThank You!')


def contact_kit():
    kit = reel_kit()
    kit['location'] = 'Mumbai'
    kit['rates'][1]['amount'] = '15000'
    return kit


@pytest.mark.parametrize('message,expected', [
    (ENQUIRY, {'city', 'phone'}),
    ('Please share the following:\n1. Current city\n2. Contact number', {'city', 'phone'}),
    ('Can you share your city/location and WhatsApp number?', {'city', 'phone'}),
    ('Where are you currently based?', {'city'}),
    ('Please share your current city and rates.', {'city'}),
    ('What is your phone number?', {'phone'}),
    ('Could we have your mobile no. please?', {'phone'}),
    ('Share your number.', {'phone'}),
    ('Please share your contact number, no need for your city.', {'phone'}),
    ('Please share your city, not your phone number.', {'city'}),
    ('Do not share your phone number. Where are you based?', {'city'}),
    ('Please share your rates. My phone number is 9000000000.', set()),
    ('Please send the rates to our contact number.', set()),
    ('We will send the details to your phone number.', set()),
    ("Can you share your manager's contact number?", set()),
    ('Please share your phone model and your number of followers.', set()),
    ('Please send rates.\nRegards,\nPlease contact my number.\nPhone number: +91 9000000000', set()),
    ('Please share rates.\n> Can you share your current city and contact number?', set()),
    ('Please share rates.\nOn Monday, Asha wrote:\nPlease share your phone number.', set()),
])
def test_detect_requests_independently(message, expected):
    assert requested_contacts(message) == expected


def test_contacts_in_suggestion_keep_rate_style_and_review(sandbox, client):
    save_profile(client, phone=PHONE)
    kit = saved(client, contact_kit())
    add_example(client, *enquiry(sandbox))
    deal, msg = enquiry(sandbox, text=ENQUIRY)
    original = save(client, deal, msg, 'My own wording')
    result = suggestion(client, deal, msg)
    body = result['draft_reply']
    assert body.startswith('hey, thank you for reaching out.')
    assert body.endswith('would love to talk further!')
    assert '₹15,000 for 1 Instagram Non collab Reel' in body
    assert body.count('Mumbai') == body.count(PHONE) == body.count('?') == 1
    assert not any(secret in body for secret in ('New Delhi', 'Example studio', 'ABCDE1234F', '1234567890'))
    assert result['requires_review'] and not result['can_auto_send']
    assert client.get('/api/brands/' + deal).json['drafts'][0]['body'] == original['body']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')
    sample = client.post('/api/media-kit/preview-reply', json={'version': kit['version'], 'message': ENQUIRY})
    assert sample.json['draft_reply'] == body
    assert PHONE not in json.dumps(client.get('/api/media-kit').json)
    assert PHONE not in pdf_text(client.get('/api/media-kit/pdf?version=1'))


def test_new_and_legacy_kits_default_to_phone_without_rewriting_saved_data(sandbox, client):
    assert client.get('/api/media-kit').json['kit']['preferences']['use_billing_phone'] is True
    save_profile(client, phone=PHONE)
    kit = contact_kit()
    del kit['preferences']['use_billing_phone']
    kit = saved(client, kit)
    assert kit['preferences']['use_billing_phone'] is True
    # Simulate a stored kit from before the phone preference existed.
    kits = sandbox.extensions['brands'].media_kits
    row = kits.store.one('SELECT * FROM media_kit')
    legacy = json.loads(kits.cipher.decrypt(row['payload'].encode()))
    del legacy['preferences']['use_billing_phone']
    encrypted = kits.cipher.encrypt(json.dumps(legacy).encode()).decode()
    kits.store.execute('UPDATE media_kit SET payload=?', (encrypted,))
    assert client.get('/api/media-kit').json['kit'] == kit
    assert PHONE in suggestion(client, *enquiry(sandbox, text=ENQUIRY))['draft_reply']
    assert kits.store.one('SELECT * FROM media_kit') == dict(row, payload=encrypted)


def test_private_choice_and_latest_billing_phone(sandbox, client):
    save_profile(client, phone=PHONE)
    kit = contact_kit()
    kit['preferences']['use_billing_phone'] = False
    kit = saved(client, kit)
    assert kit['preferences']['use_billing_phone'] is False
    deal, msg = enquiry(sandbox, text=ENQUIRY)
    result = suggestion(client, deal, msg)
    assert 'Mumbai' in result['draft_reply'] and PHONE not in result['draft_reply']
    assert 'Private reply preferences' in str(result['personalization']['notes'])
    del kit['preferences']['use_billing_phone']
    kit = saved(client, kit)
    assert kit['preferences']['use_billing_phone'] is False
    assert PHONE not in suggestion(client, deal, msg)['draft_reply']
    kit['preferences']['use_billing_phone'] = 'false'
    assert client.put('/api/media-kit', json=kit).status_code == 400
    kit['preferences']['use_billing_phone'] = True
    kit = saved(client, kit)
    assert PHONE in suggestion(client, deal, msg)['draft_reply']
    save_profile(client, version=1, phone='+91 90000 00002')
    result = suggestion(client, deal, msg)
    assert '+91 90000 00002' in result['draft_reply'] and PHONE not in result['draft_reply']
    assert client.get('/api/media-kit').json['kit'] == kit
    kit['preferences']['use_billing_phone'] = False
    saved(client, kit)
    assert '90000' not in suggestion(client, deal, msg)['draft_reply']


def test_missing_details_do_not_guess_from_inquiry_or_address(sandbox, client):
    save_profile(client, phone='')
    kit = contact_kit()
    kit['location'] = ''
    saved(client, kit)
    result = suggestion(client, *enquiry(sandbox, text=ENQUIRY + '\nOur office is in Goa. Call us at ' + PHONE))
    assert not any(value in result['draft_reply'] for value in ('Goa', PHONE, 'New Delhi', 'based in', 'reach me at'))
    assert 'current city' in str(result['personalization']['notes'])
    assert 'Billing details' in str(result['personalization']['notes'])


def test_creator_details_are_isolated_per_workspace(beta):
    first, _, _ = join(beta)
    second, _, _ = join(beta, 'second@example.com', 'Second')
    for creator in (first, second):
        assert creator.get('/api/media-kit').json['kit']['preferences']['use_billing_phone'] is True
    save_profile(first, phone=PHONE)
    other_phone = '+91 90000 00002'
    save_profile(second, phone=other_phone)
    saved(first, contact_kit())
    saved(second, {**contact_kit(), 'location': 'Pune'})
    data = {'message': ENQUIRY, 'version': 1}
    first_body = first.post('/api/media-kit/preview-reply', json=data).json['draft_reply']
    second_body = second.post('/api/media-kit/preview-reply', json=data).json['draft_reply']
    assert PHONE in first_body and 'Mumbai' in first_body
    assert other_phone not in first_body and 'Pune' not in first_body
    assert other_phone in second_body and 'Pune' in second_body
    assert PHONE not in second_body and 'Mumbai' not in second_body


def test_only_read_phone_when_needed():
    kit = dict(contact_kit(), version=1)
    def forbidden():
        pytest.fail('Should not read the billing profile')
    campaign = {'is_campaign_request': True}
    city = personalize(campaign, 'Please share your current city.', kit, reply_phone=forbidden)
    assert 'Mumbai' in city['draft_reply']
    phone = personalize(campaign, 'Please share your phone number.', kit, reply_phone=lambda: PHONE)
    assert PHONE in phone['draft_reply'] and 'Mumbai' not in phone['draft_reply']
    personalize(campaign, 'Barter collaboration. Please share your contact number.', kit, reply_phone=forbidden)
    personalize(campaign, 'Please share rates. Contact number: 55555', kit, reply_phone=forbidden)
    personalize({'is_campaign_request': False}, ENQUIRY, kit, reply_phone=forbidden)
    personalize(campaign, ENQUIRY, dict(kit, use_for_replies=False), reply_phone=forbidden)
    kit['preferences']['use_billing_phone'] = False
    personalize(campaign, ENQUIRY, kit, reply_phone=forbidden)


def test_incoming_campaign_uses_contacts_after_analysis_and_allows_removal(live):
    client = live_client(live)
    save_profile(client, phone=PHONE)
    saved(client, contact_kit())
    service = live.extensions['brands']
    class AI:
        def analyze(self, *args, **kwargs):
            assert PHONE not in str((args, kwargs))
            return {'is_campaign_request': True, 'draft_reply': 'Could you share the brief?'}
    service.assistant_factory = AI
    service.receive(incoming(live, ENQUIRY))
    assert service.analyze_one()
    draft = service.store.one('SELECT * FROM drafts')
    assert draft['source'] == 'local_qwen'
    assert PHONE in draft['body'] and 'Mumbai' in draft['body']
    msg = service.store.one('SELECT * FROM messages')
    assert json.loads(msg['analysis'])['personalization']['requested_contacts'] == ['city', 'phone']
    edited = save(client, draft['deal_id'], msg, 'I’m based in Mumbai.', draft['version'])
    review = client.post('/api/brands/drafts/' + draft['id'] + '/preview', json={'version': edited['version']})
    assert review.status_code == 200
    assert review.json['body'] == 'I’m based in Mumbai.'
    assert not service.store.all('SELECT * FROM outbox')
