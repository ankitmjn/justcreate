import json
import time

import pytest

from replylane.brand_store import BrandStore
from replylane.campaign_filter import campaign_evidence, retail_promotion
from replylane.local_ai import LocalAIError, validate_analysis


RETAIL = [
    ('Studs', '40% off earrings. Best Sellers. Shop now. Discount excludes accessories, collaboration, '
     'or final sale styles. No code is necessary to redeem. Unsubscribe.'),
    ('YesStyle', 'Black Friday extended! Kpop Demon Hunters Collaboration Serum US$ 18.60. '
     'Prices and availability are subject to change. Unsubscribe.'),
    ('New collection', 'We would love to share our new collaboration collection. 40% off. Shop now. Unsubscribe.'),
    ('Confirm you want to receive email marketing', 'Confirm subscription.'),
    ('Sign in', 'Your verification code expires in 15 minutes.'),
    ('You left items at checkout', 'Complete your purchase.'),
]
INVITATION = 'We would love to collaborate with you on a fun Reel for our new collection.'


def ingest(store, body, thread='one', mid='one', channel='email'):
    return store.ingest(channel, 'creator@example.com', thread, 'brand@example.com',
                        'Brand', '', mid, body, time.time())[0]


def previous_positive(store, deal_id, body, mid='one', source='local_qwen', version=1):
    message = store.one('SELECT * FROM messages WHERE deal_id=? AND external_id=?', (deal_id, mid))
    result = {'is_campaign_request': True, 'reason_quote': None, 'draft_reply': body, 'provider': 'local_qwen'}
    store.execute("UPDATE messages SET analysis_status='ready',analysis=?,analysis_error='' WHERE id=?",
                  (json.dumps(result), message['id']))
    store.execute("UPDATE deals SET stage='new' WHERE id=?", (deal_id,))
    store.execute('''INSERT INTO drafts(id,deal_id,message_id,body,source,version,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?)''', (mid, deal_id, message['id'], body, source, version, time.time(), time.time()))
    return message['id']


def migrate(store):
    store.execute("DELETE FROM settings WHERE key='campaign_admission_v2'")
    return BrandStore(store.path)


@pytest.mark.parametrize('subject,body', RETAIL)
def test_product_collaboration_and_transactional_mail_are_not_creator_requests(subject, body):
    assert campaign_evidence(body) is None
    assert retail_promotion(subject, body)['is_campaign_request'] is False


@pytest.mark.parametrize('body', [
    INVITATION,
    'Deliverables: 1 collab reel and multiple stories. Please help me with the commercials for the same.',
    "We'd love to host you in exchange for one Reel and a few Instagram Stories.",
    'Reaching out to you for an upcoming brand campaign. Deliverable: 1 Reel.',
    'We are inviting select creators for a complimentary meal.',
    'We love your content and think you would be a great fit for us.',
    'We can offer $500 for two Reels, due by 20 January.',
])
def test_actual_creator_requests_retain_source_evidence(body):
    evidence = campaign_evidence(body)
    assert evidence and evidence in body
    assert retail_promotion('Black Friday 40% off', body + ' Shop now. Unsubscribe.',
                            {'gmail_labels': ['CATEGORY_PROMOTIONS']}) is None


def test_tracking_urls_do_not_supply_campaign_evidence():
    assert campaign_evidence('Hello https://example.com/collaboration?text=Please%20share%20your%20rates') is None


@pytest.mark.parametrize('source', [RETAIL[0][1], RETAIL[1][1], 'Was this email useful?', 'Can my friends subscribe to your channel?'])
def test_positive_model_output_requires_creator_request_evidence(source):
    output = {k: None for k in ('reason_quote', 'brand', 'budget', 'deliverables', 'deadline')}
    output.update(is_campaign_request=True, reason_quote=source[:40], draft_reply='Could you share the brief?')
    with pytest.raises(LocalAIError) as error:
        validate_analysis(json.dumps(output), source)
    assert error.value.code == 'campaign_evidence_missing'


def test_service_independently_rejects_unsupported_positive_and_draft(sandbox, client):
    service = sandbox.extensions['brands']
    ident = ingest(service.store, 'Try our new feature. Was this email useful?')

    class AI:
        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': True, 'draft_reply': 'Could you share the brief?'}

    service.assistant_factory = AI
    service.analyze_one()
    detail = client.get('/api/brands/' + ident).json
    assert detail['deal']['stage'] == 'inbox'
    assert detail['messages'][0]['analysis_status'] == 'manual'
    assert 'creator work' in detail['messages'][0]['analysis_error']
    assert detail['drafts'] == [] and detail['sent'] == []


def test_reanalysis_of_known_retail_cannot_override_filter(sandbox, client):
    service = sandbox.extensions['brands']
    ident = ingest(service.store, RETAIL[0][1])
    service.assistant_factory = lambda: pytest.fail('Retail must be filtered before model inference')
    assert client.post('/api/brands/' + ident + '/analyze').status_code == 200
    service.analyze_one()
    assert client.get('/api/brands/' + ident).json['deal']['stage'] == 'not_campaign'
    assert not service.store.all('SELECT * FROM drafts')


def test_migration_hides_bad_generated_draft_preserves_original_and_allows_manual_reply(sandbox, client):
    store = sandbox.extensions['brands'].store
    ident = ingest(store, RETAIL[0][1])
    mid = previous_positive(store, ident, 'Generated mistaken reply')
    migrate(store)
    detail = client.get('/api/brands/' + ident).json
    assert detail['deal']['stage'] == 'not_campaign' and detail['drafts'] == []
    assert detail['messages'][0]['body'] == RETAIL[0][1]
    assert client.get('/api/brands?view=other').json['deals'][0]['drafts'] == 0
    assert store.one('SELECT * FROM classification_audit')['analysis_status'] == 'ready'
    archived = store.one('SELECT * FROM drafts')
    assert archived['body'] == 'Generated mistaken reply' and archived['version'] == 2
    assert archived['suppressed'] == 1
    assert client.post('/api/brands/drafts/one/preview', json={'version': 1}).status_code == 404
    reply = client.post('/api/brands/' + ident + '/draft',
                        json={'message_id': mid, 'version': 0, 'body': 'My deliberate reply'})
    assert reply.status_code == 200 and reply.json['suppressed'] == 0
    assert reply.json['source'] == 'edited' and reply.json['version'] == 3
    assert not store.all('SELECT * FROM outbox')
    saved = store.all('SELECT * FROM drafts')
    BrandStore(store.path)
    assert store.all('SELECT * FROM drafts') == saved


@pytest.mark.parametrize('protection', ['edited_draft', 'edited_deal', 'outbox'])
def test_migration_preserves_human_decisions_and_reply_history(sandbox, protection):
    store = sandbox.extensions['brands'].store
    ident = ingest(store, RETAIL[0][1])
    previous_positive(store, ident, 'Saved reply',
                      source='edited' if protection == 'edited_draft' else 'local_qwen',
                      version=2 if protection == 'edited_draft' else 1)
    if protection == 'edited_deal':
        store.execute("UPDATE deals SET user_edited=1,notes='Keep this partnership'")
    if protection == 'outbox':
        store.execute('''INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,
            channel,status,created_at,updated_at) VALUES ('sent',?,'one',1,'Saved reply','brand@example.com',
            '', 'email','accepted',?,?)''', (ident, time.time(), time.time()))
    sent = store.all('SELECT * FROM outbox')
    migrate(store)
    assert store.one('SELECT * FROM deals')['stage'] == 'new'
    assert store.all('SELECT * FROM outbox') == sent
    if protection != 'edited_deal':
        assert store.one('SELECT * FROM drafts')['suppressed'] == 0
    else:
        assert store.one('SELECT * FROM deals')['notes'] == 'Keep this partnership'


def test_generic_followup_does_not_demote_genuine_campaign(sandbox):
    store = sandbox.extensions['brands'].store
    ident = ingest(store, INVITATION)
    previous_positive(store, ident, 'Could you share the brief?')
    ingest(store, 'Hey, please let me know.', mid='two')
    previous_positive(store, ident, 'Another generated reply', mid='two')
    migrate(store)
    assert store.one('SELECT * FROM deals')['stage'] == 'new'
    assert store.one("SELECT * FROM drafts WHERE id='one'")['suppressed'] == 0
    assert store.one("SELECT * FROM drafts WHERE id='two'")['suppressed'] == 1
    assert store.one("SELECT * FROM messages WHERE external_id='two'")['analysis_status'] == 'manual'
