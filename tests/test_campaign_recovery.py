import json
import time

import pytest

from replylane.brand_store import BrandStore
from replylane.campaign_filter import campaign_evidence
from replylane.local_ai import LocalAIDeferred, LocalAIError, validate_analysis


FORMATS = '1 Instagram Collab Reel\n\n1 Instagram Non-Collab Reel'
BRIEF = ('Hi! We have a potential collaboration.\nBrand : @samplebrand\n'
         'Could you please share your commercials for the following:\n\n' + FORMATS)


def capture(store, text=BRIEF, channel='instagram', thread='one', mid='first', age=0):
    return store.ingest(channel, 'creator', thread, 'sender', '', '', mid, text, time.time()-age)[0]


@pytest.mark.parametrize('channel', ['instagram', 'email', 'whatsapp', 'manual'])
def test_request_is_on_board_before_any_inference(sandbox, client, channel):
    store = sandbox.extensions['brands'].store
    ident = capture(store, channel=channel)
    assert capture(store, channel=channel) == ident
    assert not client.get('/api/brands?view=other').json['deals']
    [deal] = client.get('/api/brands').json['deals']
    assert (deal['id'], deal['stage'], deal['brand']) == (ident, 'new', '@samplebrand')
    [item] = client.get('/api/deal-workspace/attention').json['items']
    assert item['id'] == ident and item['reasons'][0]['kind'] == 'reply'
    [message] = client.get('/api/brands/' + ident).json['messages']
    assert message['analysis_status'] == 'pending'
    assert message['analysis']['campaign_evidence'] == 'share your commercials'
    assert message['analysis']['can_auto_send'] is False
    assert message['analysis']['draft_reply'] is None


@pytest.mark.parametrize('failure', ['invalid', 'negative', 'deferred', 'offline', 'personalization', 'long'])
def test_failed_draft_cannot_hide_or_reply_to_an_enquiry(sandbox, client, failure):
    service = sandbox.extensions['brands']
    body = BRIEF + ('x' * 5000 if failure == 'long' else '')
    ident = capture(service.store, body)

    class Assistant:
        def analyze(self, *args, **kwargs):
            if failure == 'invalid':
                return validate_analysis('invalid json', body)
            if failure == 'deferred':
                raise LocalAIDeferred('busy', 'Please try again.')
            if failure == 'offline':
                raise RuntimeError('offline')
            if failure == 'long':
                pytest.fail('Overlong messages must not go to the model')
            return dict(is_campaign_request=failure != 'negative', draft_reply='Should never be used')

    def broken_reply(*args):
        raise RuntimeError('personalization failed')

    service.assistant_factory = Assistant
    if failure == 'personalization':
        service.draft_reply = broken_reply
    assert service.analyze_one()
    detail = client.get('/api/brands/' + ident).json
    assert detail['deal']['stage'] == 'new'
    assert not detail['drafts'] and not detail['sent']
    [message] = detail['messages']
    assert message['analysis_status'] == ('deferred' if failure == 'deferred' else 'manual')
    assert message['analysis']['is_campaign_request'] is True
    assert message['analysis']['campaign_evidence'] in body
    assert not message['analysis']['draft_reply'] and message['analysis']['requires_review']


def test_model_list_is_restored_from_actual_source_only():
    data = dict(is_campaign_request=True, reason_quote='share your commercials', brand='@samplebrand',
                budget=None, deadline=None, deliverables=FORMATS.replace('\n\n', ', '),
                draft_reply='Could you share the brief?')
    result = validate_analysis(json.dumps(data), BRIEF)
    assert result['deliverables'] == FORMATS
    assert result['requires_review'] and not result['can_auto_send']
    for source in (BRIEF.replace('1 Instagram Non', '2 Instagram Non'),
                   BRIEF.replace('\n\n1 Instagram Non', '\nNot included:\n1 Instagram Non'),
                   BRIEF.replace('1 Instagram Collab', '11 Instagram Collab')):
        with pytest.raises(LocalAIError):
            validate_analysis(json.dumps(data), source)


def test_unnamed_brief_is_identifiable_in_attention(sandbox, client):
    store = sandbox.extensions['brands'].store
    capture(store, 'A summer launch!\nPlease share your rates for an Instagram Reel.')
    capture(store, 'Still interested?', mid='followup')
    [item] = client.get('/api/deal-workspace/attention').json['items']
    assert 'A summer launch!' in item['reasons'][0]['detail']
    assert not store.one('SELECT brand FROM deals')['brand']


@pytest.mark.parametrize('text', [
    'Would you like to collaborate with us?',
    'We would like to know your non collab Reel charges and ad rights.',
    'We have an exciting collaboration opportunity for you!',
    'Could you share your commercial for 1 Reel and a story reshare?',
    'We are looking for creators for an upcoming campaign.',
    'For an upcoming UGC campaign. The requirement is for 1 UGC Reel.',
    'We are requesting a reel of your experience.',
    'Our budget is around ₹7K for a non-collab Reel.',
    'Would you be interested in exploring a barter collaboration with us?',
])
def test_more_direct_requests_have_verbatim_evidence(text):
    assert campaign_evidence(text) in text


@pytest.mark.parametrize('text', [
    'Thank you!\nOn Wed, 9 Dec Someone wrote:\nPlease share your rates for one Reel.',
    'No thanks\n> Can we collaborate?',
    'We are not looking to collaborate with creators.',
    'I am not interested in a barter collaboration.',
    'This isn’t a formal collaboration or a paid partnership.',
    'New collaboration collection! 30% off. Shop now. Unsubscribe.',
    'I loved your Reel. How much is the product?',
    'Marketing job alert. Hiring a campaign manager for our creator team.',
    'https://example.com/brand?message=collaborate+with+you',
])
def test_ambiguous_or_quoted_messages_stay_off_board(text):
    assert not campaign_evidence(text)


def test_recovery_checks_older_messages_only_once_per_workspace(tmp_path):
    for name in ('first', 'second'):
        store = BrandStore(tmp_path / name / 'brands.sqlite3')
        capture(store, 'Please share your rates for a Reel.', age=100)
        capture(store, 'Just following up', mid='later')
        capture(store, thread='recent', mid='recent', channel='email')
        capture(store, thread='old', mid='old', channel='whatsapp', age=86401)
        capture(store, 'Shop our new collaboration collection!', thread='shop', mid='shop')
        store.execute("UPDATE deals SET stage='not_campaign',brand=''")
        store.execute("""UPDATE messages SET attempts=1,analysis_status='manual',analysis='{}',
                       analysis_error='failed verification'""")
        store.execute("UPDATE messages SET analysis_status='ready',analysis=? WHERE external_id='recent'",
                      (json.dumps({'is_campaign_request': False}),))
        store.execute("DELETE FROM settings WHERE key='campaign_recovery_v1'")
        store = BrandStore(store.path)
        assert store.get('campaign_recovery_v1') == dict(checked=5, recovered=3, queued=1)
        assert {r['thread'] for r in store.all("SELECT * FROM deals WHERE stage='new'")} == {'old', 'one', 'recent'}
        assert [r['external_id'] for r in store.all("SELECT * FROM messages WHERE analysis_status='pending'")] == ['recent']
        assert store.one("SELECT * FROM messages WHERE external_id='later'")['analysis'] == '{}'
        assert len(store.all("SELECT * FROM classification_audit WHERE revision='campaign_recovery_v1'")) == 3
        snapshot = store.all('SELECT * FROM deals ORDER BY id')
        assert BrandStore(store.path).all('SELECT * FROM deals ORDER BY id') == snapshot
        assert not store.all('SELECT * FROM drafts') and not store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('protection', ['edited', 'removed', 'sent', 'active', 'declined', 'archived', 'draft'])
def test_recovery_preserves_creator_work(tmp_path, protection):
    store = BrandStore(tmp_path / 'brands.sqlite3')
    deal = capture(store)
    msg = store.one('SELECT id FROM messages')['id']
    store.execute("UPDATE deals SET stage='inbox',brand='Keep me',notes='Private'")
    store.execute("UPDATE messages SET analysis='{}',analysis_status='manual'")
    if protection == 'edited':
        store.execute("UPDATE deals SET stage='not_campaign',user_edited=1")
    elif protection == 'removed':
        store.execute('UPDATE deals SET dismissed_at=1')
    elif protection in ('active', 'declined', 'archived'):
        store.execute('UPDATE deals SET stage=?', ('negotiating' if protection == 'active' else protection,))
    else:
        store.execute("""INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at)
                         VALUES ('draft',?,?,'Keep my edits','edited',1,1)""", (deal, msg))
        if protection == 'sent':
            store.execute("""INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,
                channel,status,created_at,updated_at) VALUES ('sent',?,'draft',1,'Keep my edits','sender',
                '', 'instagram','accepted',1,1)""", (deal,))
    prior = {t: store.all('SELECT * FROM ' + t) for t in ('deals','messages','drafts','outbox')}
    store.execute("DELETE FROM settings WHERE key='campaign_recovery_v1'")
    after = BrandStore(store.path)
    if protection == 'draft':
        prior['deals'][0]['stage'] = 'new'
        prior['deals'][0]['version'] += 1
    for table, rows in prior.items():
        assert after.all('SELECT * FROM ' + table) == rows
