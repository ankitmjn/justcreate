import json
import time

import pytest

from replylane.media_reply import REPLY_REVISION, signals
from test_beta import beta, join
from test_media_kit import reel_kit, saved
from test_reply_voice import CUSTOM, add_example, enquiry, save, suggestion
from test_brands import incoming, live_client


ENQUIRY = ("Hi, I am reaching out from Whole Foods, a health-based outfit of Haldiram's.\n\n"
           "We would love to Collab with you for our new cafe.\n\n"
           "Deliverables: Store visit + 1 Collab reel\n\n"
           "Please let me know your commercials and availability between dec 1 to 9")

STORE_ENQUIRY = ("We’re looking to collaborate with local creators for a reel collaboration at our store. "
                 "We'd love to invite you to visit the store, explore the collection, and create "
                 "a reel in exchange for your commercials.")


def test_commercial_exchange_suggests_options_instead_of_reusing_barter_reply(client, sandbox):
    saved(client, reel_kit())
    add_example(client, *enquiry(sandbox))
    deal, msg = enquiry(sandbox, text=STORE_ENQUIRY)
    original = save(client, deal, msg, 'My own draft for this brand.')
    result = suggestion(client, deal, msg)
    reply = result['draft_reply']
    assert result['personalization']['reply_context']['intent'] == 'discuss_rates'
    assert result['reply_voice']['method'] == 'style'
    assert '₹35,000 for 1 Instagram Collab Reel or ₹25,000 for 1 Instagram Non collab Reel.' in reply
    assert 'travel' not in reply.lower() and 'INR' not in reply
    assert 'barter' not in reply and 'budget' not in reply and '60,000' not in reply
    assert reply.count('?') == 1
    assert result['requires_review'] and not result['can_auto_send']
    assert client.get('/api/brands/' + deal).json['drafts'][0]['body'] == original['body']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('request_text', [
    'Create a non collab Reel in exchange for your commercials.',
    'One non collab Reel in exchange for your usual rates.',
    'One non collab Reel IN EXCHANGE FOR\nyour fee.',
    'What are your commercials for one non collab Reel?',
    'Please send us your best commercials for one non collab Reel.',
    'Please share commercials for one non collab Reel.',
    'Could you share your rate card for a non collab Reel?',
    'Commercials for one non collab Reel?',
    'How much would you charge for one non collab Reel?',
    'This is not a barter deal. Please share your commercials for one non collab Reel.',
    'Please share your commercials for one non collab Reel.\n> We previously offered barter.',
])
def test_direct_commercial_requests_quote_only_the_matching_format(client, request_text):
    saved(client, reel_kit())
    r = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': request_text})
    assert r.status_code == 200, r.json
    assert '₹25,000 for 1 Instagram Non collab Reel' in r.json['draft_reply']
    assert '35,000' not in r.json['draft_reply']


@pytest.mark.parametrize('offer', [
    'We offer our product in exchange for one Reel. Please also share your commercials for future work.',
    'A Reel in exchange for a voucher. Can you share your rates for future campaigns?',
    'This is a barter collaboration. Please share your commercials too.',
    'This is a gifted collaboration in exchange for one Reel. Please share your rate card.',
    'We offer a product in return for one Reel. Please send your commercials for future work.',
    'We offer a gift in exchange for one Reel. A second Reel in exchange for your commercials is possible.',
])
def test_separate_barter_terms_are_not_erased_by_a_rate_request(client, offer):
    saved(client, reel_kit())
    r = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': offer})
    assert r.status_code == 200, r.json
    assert r.json['personalization']['reply_context']['intent'] == 'gifted_to_paid'
    assert 'INR' not in r.json['draft_reply'] and '₹' not in r.json['draft_reply']


def test_commercial_exchange_uses_each_workspace_and_respects_quote_preferences(beta):
    one, _, _ = join(beta)
    two, _, _ = join(beta, 'second@example.com', 'Second')
    saved(one, reel_kit())
    kit = reel_kit()
    kit['currency'] = 'USD'
    kit['rates'] = [dict(kit['rates'][1], amount='850')]
    kit['preferences']['collaborations'].append('gifted')
    kit = saved(two, kit)

    def preview(client, version):
        response = client.post('/api/media-kit/preview-reply', json={'version': version, 'message': STORE_ENQUIRY})
        assert response.status_code == 200, response.json
        return response.json['draft_reply']

    first, second = preview(one, 1), preview(two, 1)
    assert '₹35,000' in first and '₹25,000' in first and 'USD' not in first
    assert 'USD 850 for 1 Instagram Non collab Reel' in second and 'INR' not in second and '₹' not in second
    kit['preferences']['quote_rates'] = 'ask_first'
    saved(two, kit)
    assert 'USD' not in preview(two, 2)


def test_commercial_options_skip_conflicting_rates_and_unrequested_bundles(client):
    kit = reel_kit()
    kit['rates'].append(dict(kit['rates'][0], amount='41000'))
    kit['rates'].append(dict(kit['rates'][1], quantity=3, amount='62000'))
    saved(client, kit)
    result = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': STORE_ENQUIRY}).json
    assert '₹25,000' in result['draft_reply'] and result['draft_reply'].count('₹') == 1
    assert 'More than one saved package' in ' '.join(result['personalization']['notes'])


def test_commercial_request_on_inbound_analysis_uses_saved_rates_only(sandbox, client):
    kit = reel_kit()
    kit['rates'] = [dict(kit['rates'][0], quantity=2, amount='56800'), kit['rates'][1]]
    saved(client, kit)
    service = sandbox.extensions['brands']
    deal, msg = enquiry(sandbox, text='Create two Reels in exchange for your commercials.')

    class Assistant:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Is this a barter offer?'}

    service.assistant_factory = Assistant
    assert service.analyze_one()
    detail = client.get('/api/brands/' + deal).json
    assert detail['drafts'][0]['message_id'] == msg['id']
    body = detail['drafts'][0]['body']
    assert '₹56,800 for 2 Instagram Collab Reels' in body
    assert '25,000' not in body and 'barter' not in body
    assert detail['messages'][0]['analysis']['drafting_revision'] == REPLY_REVISION
    assert detail['preview_required'] and not detail['sent']


def test_commercial_request_uses_saved_rate_and_style_without_inventing_package_or_availability(client, sandbox):
    kit = reel_kit()
    kit['preferences'].update(collaborations=['paid', 'affiliate'], quote_rates='when_asked')
    saved(client, kit)
    source, message = enquiry(sandbox)
    add_example(client, source, message, CUSTOM)
    deal, msg = enquiry(sandbox, text=ENQUIRY)
    result = suggestion(client, deal, msg)
    assert '₹35,000 for 1 Instagram Collab Reel' in result['draft_reply']
    assert '25,000' not in result['draft_reply']
    assert result['draft_reply'].startswith('hey, thank you for reaching out.')
    assert result['draft_reply'].endswith('would love to talk further!')
    assert 'travel' not in result['draft_reply'].lower() and 'INR' not in result['draft_reply']
    assert 'check availability' in result['draft_reply']
    assert any('travel' in note for note in result['personalization']['notes'])
    assert 'campaign brief' not in result['draft_reply']
    assert result['draft_reply'].count('?') == 1
    assert result['reply_voice']['method'] == 'style'
    assert result['drafting_revision'] == REPLY_REVISION
    assert result['can_auto_send'] is False
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('visit', ['Store visit', 'Cafe visit', 'Restaurant visit', 'Visit our cafe'])
def test_visit_plus_reel_does_not_trigger_standalone_event_decline(client, visit):
    kit = reel_kit()
    kit['preferences']['collaborations'] = ['paid']
    saved(client, kit)
    result = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': visit + ' + 1 collab Reel. Please share your commercials.'}).json
    assert '₹35,000' in result['draft_reply']
    assert 'not taking' not in result['draft_reply']
    assert signals(visit + ' + 1 collab Reel')['event'] is False


def test_scope_first_setting_is_respected_and_explained(client):
    kit = reel_kit()
    kit['preferences']['quote_rates'] = 'ask_first'
    saved(client, kit)
    result = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': ENQUIRY}).json
    assert 'INR' not in result['draft_reply'] and '₹' not in result['draft_reply']
    assert 'even when rates are requested' in ' '.join(result['personalization']['notes'])
    assert client.get('/api/media-kit').json['kit']['preferences']['quote_rates'] == 'ask_first'


def test_standalone_visit_does_not_quote_an_unrelated_reel(client):
    saved(client, reel_kit())
    result = client.post('/api/media-kit/preview-reply', json={'version': 1, 'message': 'Please share your rates for a store visit.'}).json
    assert 'INR' not in result['draft_reply'] and '₹' not in result['draft_reply']
    assert 'Instagram Collab Reel' not in result['draft_reply']


def test_new_rate_preference_refreshes_suggestion_without_replacing_saved_edits(client, sandbox):
    kit = reel_kit()
    kit['preferences']['quote_rates'] = 'ask_first'
    first = saved(client, kit)
    deal, msg = enquiry(sandbox, text=ENQUIRY)
    original = save(client, deal, msg, 'My own draft for this brand.')
    first['preferences']['quote_rates'] = 'when_asked'
    updated = saved(client, first)
    result = suggestion(client, deal, msg)
    assert '₹35,000' in result['draft_reply'] and result['media_kit_version'] == updated['version']
    detail = client.get('/api/brands/' + deal).json
    assert detail['drafts'][0]['body'] == original['body']
    assert detail['media_kit']['drafting_revision'] == REPLY_REVISION


@pytest.mark.parametrize('age', [86401, 3*86400, 8*86400])
def test_old_messages_can_save_and_personalize_without_unapproved_api_sends(live, age):
    client = live_client(live)
    service = live.extensions['brands']
    saved(client, reel_kit())
    service.receive(incoming(live, ENQUIRY, stamp=time.time()-age))
    deal = service.store.one('SELECT * FROM deals')
    msg = service.store.one('SELECT * FROM messages')
    result = suggestion(client, deal['id'], msg)
    assert '₹35,000' in result['draft_reply']
    draft = save(client, deal['id'], msg, result['draft_reply'], kit_version=1)
    detail = client.get('/api/brands/' + deal['id']).json
    assert 'copy your reply' in detail['send_blocker']
    assert 'Wait for a new message' not in detail['send_blocker']
    preview = client.post('/api/brands/drafts/' + draft['id'] + '/preview', json={'version': draft['version']})
    assert preview.status_code == 409
    assert not service.store.all('SELECT * FROM outbox')
    assert not live.extensions['meta'].sends
