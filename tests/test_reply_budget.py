import json
from decimal import Decimal

import pytest

from replylane.media_reply import REPLY_REVISION, personalize
from replylane.reply_budget import fixed_amount, read_offer
from test_beta import beta, join
from test_brands import incoming, live_client
from test_media_kit import reel_kit, saved
from test_reply_voice import add_example, enquiry, save, suggestion


OFFER = """Paid Collaboration Opportunity
Deliverable: 1 UGC Video
Budget: ₹1,000 (Fixed)
Our team will handle scripting and editing.
Reference Reel: https://example.org/reel/123
Please share your availability if you are comfortable with the mentioned budget."""


def rate(kind, amount, quantity=1):
    return {'format': kind, 'amount': str(amount), 'quantity': quantity, 'notes': ''}


def creator_kit(*extra):
    kit = reel_kit()
    kit['preferences']['opening_line'] = "I'd love to collaborate with you and the brand."
    kit['rates'] = [rate('instagram_non_collab_reel', 15000), rate('instagram_collab_reel', 18000),
                    rate('usage', 5000, 30), *extra]
    return kit


def draft(message, kit):
    return personalize({'is_campaign_request': True}, message, dict(kit, version=1))


@pytest.mark.parametrize('text,currency,value', [
    ('Budget: ₹1,000 (Fixed)', 'INR', 1000),
    ('Fixed budget of Rs. 1,000/-', 'INR', 1000),
    ('We can offer 1000 rs fixed.', 'INR', 1000),
    ('Fixed fee: INR 1.5k', 'INR', 1500),
    ('Budget fixed at ₹1,00,000', 'INR', 100000),
    ('Our fee is 1,000 rupees and it is fixed.', 'INR', 1000),
    ('Budget: 500 USD (non-negotiable)', 'USD', 500),
    ('£250.50, firm', 'GBP', '250.50'),
    ('Final offer: €1,000', 'EUR', 1000),
    ('Maximum budget is AED 900', 'AED', 900),
    ('Budget capped at C$250', 'CAD', 250),
    ('Fixed offer: AUD 100', 'AUD', 100),
])
def test_unambiguous_fixed_offer(text, currency, value):
    assert fixed_amount(text, currency) == Decimal(value)


@pytest.mark.parametrize('text', [
    'Budget: ₹1,000', 'We are not fixed at ₹1,000.',
    'Budget: ₹1,000 (Fixed) but we can stretch a little.',
    'Budget: ₹1,000 (Fixed). Open to negotiation.',
    'Budget: ₹1,000. The event date is fixed.', 'Budget: 1000 (fixed)',
    'Fixed fee: USD 1000', '₹1,000 to ₹10,000 (fixed)', 'Fixed budget: ₹1,000 to 20,000',
    'Fixed budget: ₹1,000 + ₹4,000 for usage', 'Fixed budget: ₹1,000 + incentives',
    'Gift card: ₹1,000 fixed', 'Fixed budget of ₹1,000 for travel',
    'Fixed ad budget: ₹1,000', 'Usage rights fee: ₹1,000 (fixed)',
    'Fixed fee: ₹1,000 per view', 'Advance: ₹1,000 (fixed)', 'Fixed budget ₹1,00',
    'Fixed budget: 1000 followers', 'Fixed budget: ₹1 million', 'The fixed budget is TBD.',
    'Can we collaborate? \n> Fixed budget: ₹1,000',
    'Please share availability.\nOn Monday, Someone wrote:\nFixed budget: ₹1,000',
])
def test_unclear_fees_do_not_suggest_passing(text):
    result = draft('Deliverable: 1 UGC Video\n' + text, creator_kit())
    assert not result['personalization']['budget_check']
    assert 'pass' not in result['draft_reply']


FLEXIBLE = OFFER.replace('(Fixed)', '(Negotiable)')


@pytest.mark.parametrize('fee', [
    'Budget: ₹1,000, negotiable', 'Budget: ₹1,000 (Negotiable)', 'Flexible budget of INR 1k',
    "Our budget is ₹1,000 but we're flexible.", "Budget: INR 1k. There's room to negotiate.",
    'Negotiable fee: Rs. 1,000', 'We can offer ₹1000 for one Reel, negotiable.',
    'Our budget is 1000 rupees. We are open to negotiation.',
    'We can pay ₹1000 but there is room for negotiation.', '₹1,000 (slightly flexible)',
    'We have a budget of ₹1000. There is flexibility in our budget.',
    'Our budget is flexible at ₹1k.', '₹1,000. We can stretch the budget.',
    'Budget: 1,000 INR. We are open to counteroffers.',
    '₹1000 and we are flexible on budget.', '₹1,000 and the fee can be negotiated.',
])
def test_explicitly_negotiable_fees(fee):
    assert read_offer(fee, 'INR') == (Decimal('1000'), 'negotiable')
    assert fixed_amount(fee, 'INR') is None


@pytest.mark.parametrize('terms', ['non-negotiable', 'not negotiable', 'not flexible', 'not open to negotiation',
                                   'firm', 'no room for negotiation', 'non negotiable'])
def test_firm_offer_never_counters(terms):
    result = draft(OFFER.replace('Fixed', terms), creator_kit())
    check = result['personalization']['budget_check']
    assert check['suggest_pass'] and not check['suggest_counter']
    assert 'pass' in result['draft_reply'] and '15,000' not in result['draft_reply']


@pytest.mark.parametrize('fee', [
    'Budget: ₹1,000. Flexible dates.', 'Budget ₹1,000 flexible on timelines.',
    'Budget ₹1,000. Flexible payment terms.', 'Budget ₹1k, flexible on the delivery date.',
    'Budget: ₹1,000. Is your rate negotiable?', 'Budget: ₹1,000. The deadline is flexible.',
    'Budget: ₹1000 to ₹9000 (negotiable)', 'Budget: USD 1,000 (negotiable)',
    'Budget: ₹1000 + incentives (negotiable)', 'Budget: ₹1000, fixed. Open to negotiation.',
    'Our ad budget is ₹1000 (flexible)', 'Our offer is ₹1000. The delivery schedule is negotiable.',
    'Draft payment: ₹1000 advance, negotiable.', 'Here is the brief.\n> Budget ₹1000, negotiable.',
])
def test_no_counter_from_unrelated_or_ambiguous_terms(fee):
    result = draft('Deliverable: 1 UGC Video\n' + fee, creator_kit())
    assert result['personalization']['budget_check'] is None
    assert '15,000' not in result['draft_reply']


@pytest.mark.parametrize('amount,expected', [('9,999.99', True), ('10,000', False), ('20,000', False)])
def test_counter_uses_exact_rate_once_and_only_if_low(amount, expected):
    kit = creator_kit(rate('ugc_video', 10000), rate('ugc_video', 19000, 2))
    result = draft(FLEXIBLE.replace('1,000', amount), kit)
    check = result['personalization']['budget_check']
    body = result['draft_reply']
    assert check['exact'] and check['suggest_counter'] is expected and not check['suggest_pass']
    assert body.count('₹10,000') == int(expected)
    assert '19,000' not in body and '15,000' not in body and 'pass' not in body
    if expected:
        assert '1 UGC video' in body and 'meet that rate?' in body
        assert body.count('?') == 1 and 'reference' not in body
        assert '9,999' not in body and 'below' not in body


@pytest.mark.parametrize('amount,expected', [('7,499.99', True), ('7,500', False), ('14,999', False)])
def test_negotiable_fallback_names_comparable_format_and_never_quotes_as_requested_work(amount, expected):
    result = draft(FLEXIBLE.replace('1,000', amount), creator_kit(rate('instagram_story', 500)))
    body = result['draft_reply']
    check = result['personalization']['budget_check']
    assert not check['exact'] and check['suggest_counter'] is expected and not check['suggest_pass']
    assert ('₹15,000' in body) is expected
    if expected:
        assert 'For reference' in body and '1 Instagram Non collab Reel' in body
        assert 'closer to that amount?' in body and body.count('?') == 1
        assert not any(word in body for word in ('UGC', 'half', 'lowest', '7,500', '7,499', 'pass'))


def test_store_visit_counter_uses_rupee_amounts_without_travel_terms():
    message = 'Store visit and one non collab Reel. Budget: INR 1,000 (negotiable).'
    kit = creator_kit()
    kit['rates'][0]['amount'] = '15000.50'
    result = draft(message, kit)
    body = result['draft_reply']
    assert result['personalization']['reply_context']['intent'] == 'counter_budget'
    assert '₹15,000.50' in body and 'INR' not in body and 'travel' not in body.lower()
    assert '₹1,000' in result['personalization']['notes'][0]
    assert '₹15,000.50' in result['personalization']['notes'][0]
    assert result['requires_review'] and not result['can_auto_send']


def test_ask_first_ambiguous_and_missing_commercials_do_not_disclose_a_rate():
    kit = creator_kit()
    kit['preferences']['quote_rates'] = 'ask_first'
    result = draft(FLEXIBLE + '\nPlease share your rates.', kit)
    assert '15,000' not in result['draft_reply'] and 'scope' in result['personalization']['notes'][0]
    for rates in [[], [rate('usage', 5000)], [rate('ugc_video', 7000), rate('ugc_video', 9000)]]:
        result = draft(FLEXIBLE, {**creator_kit(), 'rates': rates})
        assert not result['personalization']['budget_check']
        assert 'INR' not in result['draft_reply'] and '₹' not in result['draft_reply']


def test_counter_for_package_quotes_exact_saved_quantity_preserving_requested_contacts():
    kit = dict(creator_kit(rate('ugc_video', 9000), rate('ugc_video', 16000, 2)), version=1)
    kit['preferences']['quote_rates'] = 'always'
    message = ('Deliverables: 2 UGC videos, including paid usage. Budget: ₹10,000 (negotiable). '
               'Please share your commercials, current city and phone number.')
    result = personalize({'is_campaign_request': True}, message, kit, reply_phone=lambda: '+91 90000 00001')
    body = result['draft_reply']
    assert '2 UGC videos' in body and body.count('₹16,000') == 1
    assert '9,000' not in body and 'Usage rights are quoted separately' in body
    assert 'New Delhi' in body and '+91 90000 00001' in body and body.count('?') == 1
    kit['preferences']['use_billing_phone'] = False
    result = personalize({'is_campaign_request': True}, message, kit, reply_phone=lambda: pytest.fail('Phone disabled'))
    assert '+91' not in result['draft_reply']


@pytest.mark.parametrize('message', [
    'We can offer ₹1,000 (negotiable) for 1 UGC video.',
    'One UGC video for a flexible fee of Rs. 1,000.',
    'Our negotiable budget is INR 1k for one non collab Reel.',
])
def test_short_negotiable_briefs_in_media_kit(client, message):
    saved(client, creator_kit())
    reply = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': message})
    assert reply.status_code == 200
    assert reply.json['personalization']['budget_check']['suggest_counter']
    assert '₹15,000' in reply.json['draft_reply']


def test_counter_uses_current_workspace_commercials(beta):
    first, _, _ = join(beta)
    second, _, _ = join(beta, 'second@example.com', 'Second')
    first_kit = saved(first, creator_kit())
    saved(second, creator_kit(rate('ugc_video', 12000)))
    endpoint = '/api/media-kit/preview-reply'
    data = {'version': 1, 'message': FLEXIBLE}
    first_text = first.post(endpoint, json=data).json['draft_reply']
    second_text = second.post(endpoint, json=data).json['draft_reply']
    assert '15,000' in first_text and '12,000' not in first_text
    assert '12,000' in second_text and '15,000' not in second_text
    first_kit['rates'].append(rate('ugc_video', 8500))
    saved(first, first_kit)
    new_text = first.post(endpoint, json={**data, 'version': 2}).json['draft_reply']
    assert '8,500' in new_text and '15,000' not in new_text


def test_counter_saved_style_and_draft_protection(sandbox, client):
    saved(client, creator_kit())
    add_example(client, *enquiry(sandbox))
    deal, msg = enquiry(sandbox, text=FLEXIBLE)
    original = save(client, deal, msg, 'My own wording')
    result = suggestion(client, deal, msg)
    text = result['draft_reply']
    assert 'for reference' in text and '₹15,000' in text and 'Reel' in text
    assert text.endswith('would love to talk further!')
    assert result['requires_review'] and not result['can_auto_send']
    assert client.get('/api/brands/' + deal).json['drafts'][0]['body'] == original['body']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('amount,should_pass', [('7,499.99', True), ('7,500', False), ('14,999', False)])
def test_fallback_is_strictly_below_half_lowest_comparable_single_rate(amount, should_pass):
    kit = creator_kit(rate('instagram_story', 800), rate('youtube_video', 8000, 3),
                      rate('custom', 100), rate('event', 200))
    result = draft(OFFER.replace('1,000', amount), kit)
    check = result['personalization']['budget_check']
    assert not check['exact'] and check['suggest_pass'] is should_pass
    assert check['reference'] == {'format': 'instagram_non_collab_reel', 'quantity': 1, 'amount': '15000'}
    assert ('pass' in result['draft_reply']) is should_pass


@pytest.mark.parametrize('amount,should_pass', [('9,999', True), ('10,000', False), ('12,000', False)])
def test_exact_scope_overrides_fallback_and_does_not_need_a_rate_request(amount, should_pass):
    kit = creator_kit(rate('ugc_video', 10000), rate('ugc_video', 18000, 2))
    kit['preferences']['quote_rates'] = 'ask_first'
    result = draft(OFFER.replace('1,000', amount), kit)
    check = result['personalization']['budget_check']
    assert check['exact'] and check['suggest_pass'] is should_pass
    assert check['reference']['amount'] == '10000'
    if should_pass:
        assert 'below your saved rate' in result['personalization']['notes'][0]
        assert '10,000' not in result['draft_reply']


def test_no_invented_package_or_cross_format_price():
    kit = creator_kit(rate('ugc_video', 18000, 2), rate('instagram_post', 6000))
    two = draft('Deliverables: Two UGC videos. Fixed budget: ₹15,000', kit)
    assert two['personalization']['budget_check']['exact'] and 'pass' in two['draft_reply']
    per_video = draft('Deliverables: Two UGC videos. Fixed budget: ₹15,000 per video', kit)
    assert not per_video['personalization']['budget_check']['exact'] and 'pass' not in per_video['draft_reply']
    for item in ('1 UGC video', '1 TikTok video', 'one Reel', 'one Story', 'one Reel and 1 Story'):
        result = draft(f'Deliverables: {item}. Fixed fee: ₹1,000', kit)
        assert not result['personalization']['budget_check']['exact']
        assert 'pass' in result['draft_reply']
    kit['rates'] = [rate('instagram_story', 8000), rate('usage', 5000), rate('ugc_video', 18000, 2)]
    assert draft(OFFER, kit)['personalization']['budget_check'] is None
    assert draft('Usage rights only for an existing reel. Fixed fee ₹500.', creator_kit())['personalization']['budget_check'] is None


@pytest.mark.parametrize('message', [
    'Our fixed budget is ₹1,000 for 1 UGC video.',
    'We can offer ₹1,000 (fixed) for 1 UGC video.',
    '1 UGC video for a fixed fee of ₹1,000.',
    'We offer ₹1,000 for 1 UGC video. This budget is fixed.',
    'We love your content! We will pay ₹1,000 for a Reel (fixed fee).',
])
def test_short_fixed_briefs_reach_preview(client, message):
    saved(client, creator_kit())
    response = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': message})
    assert response.status_code == 200
    assert 'pass' in response.json['draft_reply']


def test_mixed_scope_does_not_use_exact_video_fee():
    kit = creator_kit(rate('ugc_video', 12000), rate('instagram_story', 5000))
    result = draft('Deliverables: 1 UGC video and 1 Instagram Story. Fixed fee ₹9,000.', kit)
    check = result['personalization']['budget_check']
    assert not check['exact'] and not check['suggest_pass']


def test_budget_pass_is_private_and_does_not_invite_negotiation_or_share_contacts():
    kit = dict(creator_kit(), version=1)
    kit['preferences']['quote_rates'] = 'always'
    message = OFFER + '\nPlease share your rates, current city and contact number.'
    result = personalize({'is_campaign_request': True}, message, kit,
                         reply_phone=lambda: pytest.fail('A pass should not look up contact details'))
    assert result['drafting_revision'] == REPLY_REVISION
    assert result['personalization']['reply_context']['intent'] == 'pass_fixed_budget'
    assert 'below half' in result['personalization']['notes'][0]
    assert result['requires_review'] and not result['can_auto_send']
    assert 'pass' in result['draft_reply']
    assert not any(term in result['draft_reply'] for term in
                   ('?', '15,000', 'Instagram', 'Reel', 'New Delhi', 'collaborate', 'brief', 'contact'))
    original = {'is_campaign_request': True, 'draft_reply': 'Original'}
    assert personalize(original, message, dict(kit, use_for_replies=False)) == original
    kit['preferences']['collaborations'] = ['event']
    assert draft(OFFER, kit)['personalization']['reply_context']['intent'] == 'decline_paid'


def test_multiple_workspaces_use_their_own_current_rates(beta):
    first, _, _ = join(beta)
    second, _, _ = join(beta, 'second@example.com', 'Second')
    first_kit = saved(first, creator_kit())
    saved(second, creator_kit(rate('ugc_video', 800)))
    data = {'version': 1, 'message': OFFER}
    endpoint = '/api/media-kit/preview-reply'
    assert 'pass' in first.post(endpoint, json=data).json['draft_reply']
    assert 'pass' not in second.post(endpoint, json=data).json['draft_reply']
    first_kit['rates'].append(rate('ugc_video', 1000))
    saved(first, first_kit)
    assert 'pass' not in first.post(endpoint, json={**data, 'version': 2}).json['draft_reply']


def test_regenerating_an_older_reply_preserves_creator_edits_and_learned_tone(sandbox, client):
    saved(client, creator_kit())
    add_example(client, *enquiry(sandbox))
    deal, msg = enquiry(sandbox, text=OFFER)
    original = save(client, deal, msg, 'My own custom response')
    result = suggestion(client, deal, msg)
    text = result['draft_reply']
    assert text.startswith('hey, thank you for reaching out.')
    assert 'pass' in text and 'talk further' not in text and 'love to collaborate' not in text
    assert client.get('/api/brands/' + deal).json['drafts'][0]['body'] == original['body']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('message,decision', [(OFFER, 'suggest_pass'), (FLEXIBLE, 'suggest_counter')])
def test_automatic_draft_uses_actual_inbound_fee_and_still_requires_review(live, message, decision):
    client = live_client(live)
    saved(client, creator_kit())
    service = live.extensions['brands']

    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Could you share the brief?', 'budget': None}

    service.assistant_factory = AI
    service.receive(incoming(live, message))
    assert service.analyze_one()
    draft = service.store.one('SELECT * FROM drafts')
    message = service.store.one('SELECT * FROM messages')
    assert json.loads(message['analysis'])['personalization']['budget_check'][decision]
    assert draft['source'] == 'local_qwen'
    if decision == 'suggest_pass':
        assert 'pass' in draft['body']
    else:
        assert 'For reference' in draft['body'] and '₹15,000' in draft['body']
        assert 'lowest' not in draft['body'] and 'half' not in draft['body']
    review = client.post('/api/brands/drafts/' + draft['id'] + '/preview', json={'version': draft['version']})
    assert review.json['body'] == draft['body'] and review.json['review_token']
    assert not service.store.all('SELECT * FROM outbox')
    assert service.store.one('SELECT stage FROM deals')['stage'] == 'new'
