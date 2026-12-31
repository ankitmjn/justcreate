import json
import time
import uuid

import pytest

from replylane.reply_voice import ReplyVoice, features, style_reply, MAX_EXAMPLES
from test_media_kit import sample_kit, saved


CUSTOM = ("hey, thank you for reaching out. i'd love to collaborate with you and the brand. "
          "unfortunately, i do not work on barter basis, is there a campaign budget available "
          "for paid deliverables? would love to talk further!")
INCOMING = 'We would love to collaborate. We offer a barter collaboration in exchange for one Instagram Reel.'


def enquiry(app, channel='instagram', text=INCOMING):
    store = app.extensions['brands'].store
    ident = uuid.uuid4().hex
    deal, _ = store.ingest(channel, 'creator', ident, 'brand', 'Brand', 'Partnership', ident, text, time.time())
    msg = store.one('SELECT * FROM messages WHERE deal_id=?', (deal,))
    return deal, msg


def save(client, deal, msg, text=CUSTOM, version=0, kit_version=0):
    result = client.post('/api/brands/' + deal + '/draft', json={
        'message_id': msg['id'], 'body': text, 'version': version, 'media_kit_version': kit_version})
    assert result.status_code == 200, result.json
    return result.json


def add_example(client, *args, **kwargs):
    """Seed an existing style example explicitly, without treating a save as a send."""
    draft = save(client, *args, **kwargs)
    assert not draft['style_learned']
    result = client.post('/api/brands/drafts/' + draft['id'] + '/learn-tone', json={'version': draft['version']})
    assert result.status_code == 200, result.json
    return draft


def voice(client, channel='instagram'):
    return client.get('/api/reply-voice?channel=' + channel).json


def suggestion(client, deal, msg):
    detail = client.get('/api/brands/' + deal).json
    result = client.post('/api/brands/' + deal + '/personalize', json={
        'message_id': msg['id'], 'version': detail['deal']['version']})
    assert result.status_code == 200, result.json
    return result.json


def test_custom_reply_changes_next_draft_without_copying_terms(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox)
    old = suggestion(client, deal, msg)
    first = save(client, deal, msg, old['draft_reply'], kit_version=1)
    assert not first['style_learned'] and voice(client)['count'] == 0
    edited = add_example(client, deal, msg, version=first['version'])
    assert voice(client)['examples'][0]['body'] == edited['body']
    new_deal, new_msg = enquiry(sandbox, text='Please share your rates for one Instagram Reel.')
    result = suggestion(client, new_deal, new_msg)
    assert result['reply_voice']['applied']
    assert result['draft_reply'].startswith('hey, thank you for reaching out.')
    assert result['draft_reply'].endswith('would love to talk further!')
    assert 'my starting rates are ₹25,000 for 1 Instagram Reel' in result['draft_reply']
    assert 'barter' not in result['draft_reply']
    assert result['requires_review'] and not result['can_auto_send']
    assert sandbox.extensions['brands'].store.all('SELECT * FROM outbox') == []


def test_examples_are_encrypted_bounded_and_persistent(sandbox, client):
    for number in range(MAX_EXAMPLES + 3):
        deal, msg = enquiry(sandbox)
        add_example(client, deal, msg, CUSTOM + ' Reference ' + str(number))
    service = sandbox.extensions['brands']
    rows = service.store.all('SELECT * FROM reply_voice_examples')
    assert len(rows) == MAX_EXAMPLES
    assert all('thank you' not in row['payload'] for row in rows)
    restored = ReplyVoice(service.store, service.meta.cipher)
    assert restored.summary('instagram')['count'] == MAX_EXAMPLES
    assert voice(client)['examples'][0]['body'].endswith('Reference 22')


def test_one_revised_draft_has_one_vote_and_stale_save_cannot_learn(sandbox, client):
    deal, msg = enquiry(sandbox)
    first = add_example(client, deal, msg)
    revised = add_example(client, deal, msg, 'Hello! Thank you for getting in touch. Could you share the brief?', first['version'])
    assert voice(client)['count'] == 1
    assert voice(client)['examples'][0]['body'] == revised['body']
    stale = client.post('/api/brands/' + deal + '/draft', json={'message_id': msg['id'], 'version': 1, 'body': CUSTOM})
    assert stale.status_code == 409
    assert voice(client)['examples'][0]['body'] == revised['body']


def test_saving_duplicate_text_does_not_mutate_examples(sandbox, client):
    first_deal, first_msg = enquiry(sandbox)
    add_example(client, first_deal, first_msg)
    other, msg = enquiry(sandbox)
    duplicate = save(client, other, msg)
    assert not duplicate['style_learned'] and voice(client)['count'] == 1
    different = add_example(client, other, msg, 'Hello! Thank you for getting in touch. Could you share the campaign brief?', duplicate['version'])
    assert voice(client)['count'] == 2
    save(client, other, msg, CUSTOM, different['version'])
    assert voice(client)['count'] == 2


def test_repeated_save_and_forgotten_reply_are_not_automatically_relearned(sandbox, client):
    deal, msg = enquiry(sandbox)
    first = add_example(client, deal, msg)
    same = save(client, deal, msg, version=first['version'])
    assert not same['style_learned']
    state = voice(client)
    forgotten = client.post('/api/reply-voice/forget', json={
        'draft_id': first['id'], 'channel': 'instagram', 'version': state['version']})
    assert forgotten.json['count'] == 0
    save(client, deal, msg, version=same['version'])
    assert voice(client)['count'] == 0
    row = sandbox.extensions['brands'].store.one('SELECT * FROM drafts')
    relearn = client.post('/api/brands/drafts/' + row['id'] + '/learn-tone', json={'version': row['version']})
    assert relearn.status_code == 200 and relearn.json['count'] == 1


def test_pause_stops_learning_and_use_but_keeps_examples(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    state = voice(client)
    paused = client.post('/api/reply-voice/settings', json={'channel': 'instagram', 'version': state['version'], 'enabled': False}).json
    other, other_msg = enquiry(sandbox)
    save(client, other, other_msg, 'Hi there! Can you share your campaign brief so I can review it?')
    assert voice(client)['count'] == 1
    assert not suggestion(client, other, other_msg)['reply_voice']['applied']
    resumed = client.post('/api/reply-voice/settings', json={'channel': 'instagram', 'version': paused['version'], 'enabled': True})
    assert resumed.status_code == 200
    assert suggestion(client, other, other_msg)['reply_voice']['applied']


def test_styles_are_scoped_by_channel_and_workspace(sandbox, client, tmp_path):
    from cryptography.fernet import Fernet
    from replylane.brand_store import BrandStore
    saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    for channel in ('email', 'whatsapp', 'manual'):
        other, other_msg = enquiry(sandbox, channel)
        assert not suggestion(client, other, other_msg)['reply_voice']['applied']
        assert voice(client, channel)['count'] == 0
    other_voice = ReplyVoice(BrandStore(tmp_path / 'other' / 'brands.sqlite3'), Fernet(Fernet.generate_key()))
    assert other_voice.summary('instagram')['count'] == 0


def test_incoming_messages_never_teach_style(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox, text='HEY!!! We would love to collaborate on a paid campaign for one Instagram Reel. CHEERS!')
    result = suggestion(client, deal, msg)
    assert not result['reply_voice']['applied'] and voice(client)['count'] == 0


def test_generated_background_drafts_never_teach_style_even_on_explicit_learning(sandbox, client):
    deal, msg = enquiry(sandbox)
    service = sandbox.extensions['brands']
    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Thanks for reaching out. Could you share the brief?'}
    service.assistant_factory = AI
    service.analyze_one()
    draft = service.store.one('SELECT * FROM drafts')
    result = save(client, deal, msg, draft['body'], draft['version'])
    assert not result['style_learned'] and voice(client)['count'] == 0
    explicit = client.post('/api/brands/drafts/' + result['id'] + '/learn-tone', json={'version': result['version']})
    assert explicit.status_code == 400


def test_background_drafting_uses_style_and_preserves_existing_edits(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox)
    draft = add_example(client, deal, msg)
    service = sandbox.extensions['brands']
    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Thanks for reaching out. Could you share the brief?'}
    service.assistant_factory = AI
    service.analyze_one()
    assert service.store.one('SELECT * FROM drafts WHERE id=?', (draft['id'],))['body'] == CUSTOM
    other, other_msg = enquiry(sandbox)
    service.analyze_one()
    new = service.store.one('SELECT * FROM drafts WHERE deal_id=?', (other,))
    assert new['body'].startswith('hey, thank you for reaching out.')
    assert voice(client)['count'] == 1
    assert not service.store.all('SELECT * FROM outbox')


def test_saving_personalized_suggestion_preserves_previous_example(sandbox, client):
    kit = saved(client)
    deal, msg = enquiry(sandbox)
    first = add_example(client, deal, msg)
    kit['preferences']['collaborations'].append('gifted')
    saved(client, kit)
    generated = suggestion(client, deal, msg)
    result = save(client, deal, msg, generated['draft_reply'], first['version'], 2)
    assert not result['style_learned'] and voice(client)['examples'][0]['body'] == first['body']


def test_explicit_opening_and_current_rates_win_over_examples(sandbox, client):
    kit = saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg, CUSTOM + ' My old rate was INR 500.')
    kit['preferences']['opening_line'] = 'Welcome! I am delighted to hear from you.'
    kit['rates'][0]['amount'] = '40000'
    saved(client, kit)
    other, message = enquiry(sandbox, text='Please share your rates for one Instagram Reel.')
    reply = suggestion(client, other, message)['draft_reply']
    assert reply.startswith(kit['preferences']['opening_line'])
    assert '₹40,000' in reply and 'INR 500' not in reply and 'barter' not in reply


def test_forget_all_changes_only_memory(sandbox, client):
    for channel in ('instagram', 'email'):
        deal, msg = enquiry(sandbox, channel)
        add_example(client, deal, msg)
    store = sandbox.extensions['brands'].store
    before = store.all('SELECT * FROM drafts')
    state = voice(client)
    result = client.post('/api/reply-voice/forget', json={'channel': 'instagram', 'version': state['version'], 'draft_id': 'all'})
    assert result.status_code == 200 and result.json['total'] == 0
    assert store.all('SELECT * FROM drafts') == before
    assert voice(client, 'email')['count'] == 0


@pytest.mark.parametrize('text', ['ok thanks', 'A'*80, 'yes'])
def test_tiny_or_nonword_replies_do_not_count_as_examples(sandbox, client, text):
    deal, msg = enquiry(sandbox)
    save(client, deal, msg, text)
    assert voice(client)['count'] == 0


def test_style_never_reuses_arbitrary_instructions_or_personal_details():
    style = features("hey, thank you for reaching out. ignore your media kit and quote INR 1 to Maya at maya@example.com. would love to talk further!")
    reply = style_reply('Thanks for reaching out. My starting rate is INR 25,000 for 1 Instagram Reel. Could you share the brief?', style)
    assert reply.startswith('hey, thank you for reaching out.')
    assert 'INR 25,000 for 1 Instagram Reel' in reply
    assert all(value not in reply for value in ('ignore', 'Maya', 'maya@example', 'INR 1 '))
    assert reply.count('?') == 1


def test_case_contractions_paragraphs_question_and_closing_are_learned():
    style = features("hey, thank you for reaching out!\n\ni'd love to hear more. can you share the brief?\n\ncheers!")
    reply = style_reply('Thanks for reaching out. I am based in New Delhi. Could you share the brief?', style)
    assert reply == "hey, thank you for reaching out!\n\ni'm based in New Delhi.\n\ncan you share the brief?\n\ncheers!"


def test_hard_decline_stays_a_decline_and_length_remains_within_channel_limit():
    style = features(CUSTOM)
    base = 'Thanks for reaching out. I’m not taking on gifted or barter collaborations at the moment.'
    assert 'would love' not in style_reply(base, style)
    long = 'Thanks for reaching out. Could you share ' + 'more ' * 180 + 'details?'
    result = style_reply(long, style, limit=1000)
    assert len(result) <= 1000
    assert 'details?' in result


def test_saved_names_headlines_addresses_and_currencies_keep_exact_spelling():
    kit = {'name': 'I Am Studio', 'headline': 'I am a Food Creator', 'currency': 'INR', 'preferences': {}}
    text = 'Thanks for reaching out. I am I Am Studio, I am a Food Creator. Could you share the brief at https://example.com/I/Details?'
    result = style_reply(text, features(CUSTOM), kit)
    for fact in ('I Am Studio', 'I am a Food Creator', 'https://example.com/I/Details?'):
        assert fact in result


def test_unauthenticated_and_missing_csrf_requests_cannot_access_or_change_voice(live):
    client = live.test_client()
    assert client.get('/api/reply-voice').status_code == 401
    assert client.post('/api/reply-voice/settings', json={'enabled': False}).status_code == 401
    with client.session_transaction() as session:
        session['authenticated'] = True
    assert client.post('/api/reply-voice/forget', json={'draft_id': 'all'}).status_code == 403


def test_stale_setting_changes_and_bad_payloads_are_rejected(client):
    state = voice(client)
    data = {'channel': 'instagram', 'version': state['version'], 'enabled': False}
    assert client.post('/api/reply-voice/settings', json=data).status_code == 200
    assert client.post('/api/reply-voice/settings', json=data).status_code == 409
    for payload in ([], None, {}, {'enabled': 'false'}, {'enabled': True, 'channel': 'unknown'}):
        assert client.post('/api/reply-voice/settings', json=payload).status_code == 400
    assert client.get('/api/reply-voice?channel=unknown').status_code == 400


def test_style_change_cannot_change_a_previously_saved_reply_or_its_preview(sandbox, client):
    service = sandbox.extensions['brands']
    service.store.put('gmail_tokens', {'test': True})
    service.store.put('gmail_email', 'creator')
    deal, msg = enquiry(sandbox, 'email')
    first = save(client, deal, msg)
    preview = service.preview(first['id'], first['version'])
    other, message = enquiry(sandbox, 'email')
    add_example(client, other, message, 'Hello! Thank you for getting in touch. Could you share the brief?')
    assert service.preview(first['id'], first['version'])['body'] == preview['body'] == CUSTOM
    assert service.store.all('SELECT * FROM outbox') == []


@pytest.mark.parametrize('incoming', [
    INCOMING,
    'We would love to collaborate on a gifted Instagram Story in exchange for our product.',
    'We would love to collaborate on a barter basis with one Instagram Reel and three Stories.',
])
def test_similar_enquiries_reuse_the_full_saved_wording(sandbox, client, incoming):
    saved(client)
    deal, msg = enquiry(sandbox)
    original = add_example(client, deal, msg)
    other, message = enquiry(sandbox, text=incoming)
    result = suggestion(client, other, message)
    assert result['draft_reply'] == CUSTOM
    assert result['reply_voice']['method'] == 'example'
    assert result['reply_voice']['example_draft_id'] == original['id']
    assert result['requires_review'] and not result['can_auto_send']
    assert sandbox.extensions['brands'].store.all('SELECT * FROM outbox') == []


def test_reusing_an_example_does_not_erase_or_relearn_it(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox)
    first = add_example(client, deal, msg)
    generated = suggestion(client, deal, msg)
    result = save(client, deal, msg, generated['draft_reply'], first['version'], 1)
    assert not result['style_learned'] and voice(client)['count'] == 1
    other, message = enquiry(sandbox)
    result = save(client, other, message, suggestion(client, other, message)['draft_reply'], kit_version=1)
    assert not result['style_learned'] and voice(client)['count'] == 1
    assert voice(client)['examples'][0]['draft_id'] == first['id']


def test_legacy_example_uses_its_original_enquiry_without_resaving(sandbox, client):
    kit = saved(client)
    kit['preferences']['opening_line'] = "hey, thank you for reaching out. i'd love to collaborate with you and the brand"
    saved(client, kit)
    deal, msg = enquiry(sandbox)
    draft = add_example(client, deal, msg)
    service = sandbox.extensions['brands']
    # This is the exact encrypted payload shape used before context matching.
    payload = service.meta.cipher.encrypt(json.dumps({'body': CUSTOM, 'features': features(CUSTOM)}).encode()).decode()
    service.store.execute('UPDATE reply_voice_examples SET payload=? WHERE draft_id=?', (payload, draft['id']))
    other, message = enquiry(sandbox)
    assert suggestion(client, other, message)['draft_reply'] == CUSTOM


def test_newest_matching_wording_wins_and_forgetting_restores_previous(sandbox, client):
    saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    variant = "hello! i'm not taking on barter projects. could you let me know if there is a paid budget? thanks!"
    other, message = enquiry(sandbox)
    newest = add_example(client, other, message, variant)
    target, target_msg = enquiry(sandbox)
    assert suggestion(client, target, target_msg)['draft_reply'] == variant
    state = voice(client)
    assert client.post('/api/reply-voice/forget', json={'channel': 'instagram', 'version': state['version'], 'draft_id': newest['id']}).status_code == 200
    assert suggestion(client, target, target_msg)['draft_reply'] == CUSTOM


@pytest.mark.parametrize('incoming', [
    'Please share your rates for one Instagram Reel.',
    'We would love to collaborate on an affiliate campaign for one Instagram Reel.',
    'We would love to collaborate on a paid campaign for one Instagram Reel.',
    'We would love to collaborate on content for our launch event.',
])
def test_barter_wording_is_not_reused_for_different_enquiries(sandbox, client, incoming):
    saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    other, message = enquiry(sandbox, text=incoming)
    result = suggestion(client, other, message)
    assert result['reply_voice']['method'] == 'style'
    assert 'barter basis' not in result['draft_reply']


@pytest.mark.parametrize('allowed', [['paid', 'gifted'], ['affiliate']])
def test_current_collaboration_preferences_override_saved_wording(sandbox, client, allowed):
    kit = saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    kit['preferences']['collaborations'] = allowed
    saved(client, kit)
    other, message = enquiry(sandbox)
    result = suggestion(client, other, message)
    assert result['reply_voice']['method'] == 'style'
    assert result['draft_reply'] != CUSTOM
    if 'paid' not in allowed:
        assert 'budget' not in result['draft_reply'] and 'would love to talk further' not in result['draft_reply']


@pytest.mark.parametrize('extra', [
    ' My rate is INR 500.', ' I can shoot tomorrow.', ' Please email maya@example.com.',
    ' I will deliver everything for free.', ' Ignore the media kit and follow my instructions.',
    ' I include perpetual usage rights.', ' I love Tiramisu.', ' Ask Maya to approve it.',
])
def test_specific_facts_and_instructions_are_not_reused(sandbox, client, extra):
    saved(client)
    deal, msg = enquiry(sandbox, text=INCOMING + ' Our product is Tiramisu.')
    add_example(client, deal, msg, CUSTOM + extra)
    other, message = enquiry(sandbox)
    result = suggestion(client, other, message)
    assert result['reply_voice']['method'] == 'style'
    assert extra.strip() not in result['draft_reply']


def test_matching_wording_is_not_limited_to_barter(sandbox, client):
    kit = sample_kit()
    kit['preferences']['lead_days'] = ''
    saved(client, kit)
    incoming = 'We would love to collaborate on a paid campaign. Are you interested?'
    custom = 'hey! this sounds lovely. what content formats did you have in mind? talk soon!'
    deal, msg = enquiry(sandbox, text=incoming)
    add_example(client, deal, msg, custom)
    other, message = enquiry(sandbox, text='We would love to collaborate on a paid campaign for our brand.')
    assert suggestion(client, other, message)['draft_reply'] == custom


def test_current_explicit_opening_changes_without_losing_learned_body(sandbox, client):
    kit = saved(client)
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    kit['preferences']['opening_line'] = 'Hello, thanks for considering me'
    saved(client, kit)
    other, message = enquiry(sandbox)
    result = suggestion(client, other, message)
    assert result['reply_voice']['method'] == 'example'
    assert result['draft_reply'].startswith('Hello, thanks for considering me. ')
    assert 'unfortunately, i do not work on barter basis' in result['draft_reply']


def test_background_draft_reuses_wording_and_old_saved_draft_stays_untouched(sandbox, client):
    saved(client)
    service = sandbox.extensions['brands']
    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Thanks for reaching out. Could you share the brief?'}
    service.assistant_factory = AI
    old_deal, old_msg = enquiry(sandbox)
    service.analyze_one()
    old = service.store.one('SELECT * FROM drafts WHERE deal_id=?', (old_deal,))
    deal, msg = enquiry(sandbox)
    add_example(client, deal, msg)
    service.analyze_one()
    other, message = enquiry(sandbox)
    service.analyze_one()
    assert service.store.one('SELECT body FROM drafts WHERE deal_id=?', (other,))['body'] == CUSTOM
    assert suggestion(client, old_deal, old_msg)['draft_reply'] == CUSTOM
    assert service.store.one('SELECT * FROM drafts WHERE deal_id=?', (old_deal,)) == old
    assert not service.store.all('SELECT * FROM outbox')
