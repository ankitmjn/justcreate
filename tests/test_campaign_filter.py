import json
import time

import pytest

from replylane.brand_store import BrandStore
from replylane.campaign_filter import retail_promotion
from replylane.local_ai import LocalAIDeferred


PROMOTIONS = [
    ('Cyber Monday just got better', 'SALE ENDS TOMORROW 9AM ET. Free accessory and a $10 Gift Card. '
     '25% off everything. Shop Cyber Monday. Unsubscribe'),
    ('Final Hours: Cyber Monday', 'Cos Bar Cyber Monday exclusives: Enjoy 25% off select beauty favorites. '
     'Shop now. ' + 'Beauty products. ' * 350 + 'Unsubscribe'),
    ('Cyber Monday: Last Few Hours', 'Up to 50% off new season fashion with an extra 10% off '
     'using code BLACK10 at checkout. Unsubscribe'),
]


def email(store, subject, body, thread='thread1', mid='message1', metadata=None):
    return store.ingest('email', 'creator@example.com', thread, 'brand@example.com',
                        'Brand', subject, mid, body, time.time(), metadata)[0]


@pytest.mark.parametrize('subject,body', PROMOTIONS)
def test_retail_never_waits_for_qwen_or_appears_as_an_enquiry(sandbox, client, subject, body):
    service = sandbox.extensions['brands']
    ident = email(service.store, subject, body)
    assert not service.analyze_one()
    assert client.get('/api/brands').json['deals'] == []
    rows = client.get('/api/brands?view=other').json['deals']
    assert [r['id'] for r in rows] == [ident]
    detail = client.get('/api/brands/' + ident).json
    assert detail['messages'][0]['body'] == body
    assert detail['messages'][0]['analysis_status'] == 'ready'
    assert detail['messages'][0]['analysis']['provider'] == 'retail_filter'
    assert not detail['drafts'] and not detail['sent']


@pytest.mark.parametrize('body', [
    'Can we collaborate on our Black Friday campaign? 25% off. Shop now. Unsubscribe',
    'We would love to gift you a product for two Reels. Cyber Monday. Unsubscribe',
    'Please share your rates to promote our Cyber Monday sale. Unsubscribe',
    'Can we work with you? 25% off. Shop now.',
    'We would like to discuss a paid partnership. Shop now. Unsubscribe',
])
def test_creator_requests_are_kept_even_in_promotions_category(body):
    assert retail_promotion('Cyber Monday', body, {
        'gmail_labels': ['CATEGORY_PROMOTIONS'], 'list_unsubscribe': True}) is None


def test_categories_and_unsubscribe_alone_never_hide_an_enquiry():
    assert retail_promotion('Hello', 'Would you be interested? Unsubscribe', {
        'gmail_labels': ['CATEGORY_PROMOTIONS'], 'list_unsubscribe': True}) is None
    assert retail_promotion('Hello', 'https://example.com/25%off/shop/unsubscribe') is None


def test_unavailable_ai_keeps_unknown_message_in_other_and_reports_reason(sandbox, client, monkeypatch):
    service = sandbox.extensions['brands']
    ident = email(service.store, 'An opportunity', 'Could we discuss working together?')

    class DeferredAI:
        def check_ready(self):
            raise LocalAIDeferred('low_disk', 'AI is paused to preserve disk space for automations.')

        def analyze(self, *args, **kwargs):
            raise LocalAIDeferred('low_disk', 'AI is paused to preserve disk space for automations.')

    service.assistant_factory = DeferredAI
    monkeypatch.setattr('replylane.brands.LocalBrandAssistant', DeferredAI)
    service.analyze_one()
    overview = client.get('/api/brands').json
    assert overview['deals'] == []
    assert 'disk space' in overview['classification_notice']
    other = client.get('/api/brands?view=other').json['deals']
    assert [row['id'] for row in other] == [ident]
    assert other[0]['stage'] == 'inbox'
    assert client.get('/api/brands/' + ident).json['messages'][0]['body'] == 'Could we discuss working together?'


def test_qwen_negative_is_filtered_but_later_opportunity_returns(sandbox, client):
    service = sandbox.extensions['brands']
    ident = email(service.store, 'Hello', 'I like your photos.')

    class AI:
        campaign = False

        def analyze(self, *args, **kwargs):
            return {'is_campaign_request': self.campaign, 'draft_reply': None}

    service.assistant_factory = AI
    service.analyze_one()
    assert not client.get('/api/brands').json['deals']
    email(service.store, 'A collaboration', 'Can we work on a paid campaign?', mid='message2')
    assert client.get('/api/brands').json['deals'][0]['stage'] == 'new'
    assert not client.get('/api/brands?view=other').json['deals']
    AI.campaign = True
    service.analyze_one()
    assert service.store.one('SELECT stage FROM deals WHERE id=?', (ident,))['stage'] == 'new'
    assert client.get('/api/brands').json['deals'][0]['id'] == ident
    assert not client.get('/api/brands?view=other').json['deals']


@pytest.mark.parametrize('protection', ['user_edit', 'campaign', 'draft', 'unknown_message', 'manual_import'])
def test_filter_preserves_existing_work(sandbox, protection):
    store = sandbox.extensions['brands'].store
    if protection == 'manual_import':
        store.ingest('manual', 'workspace', 'thread1', '', '', PROMOTIONS[0][0], 'message1',
                     PROMOTIONS[0][1], time.time())
    else:
        ident = email(store, 'Hello', 'An earlier message')
        store.execute("UPDATE messages SET analysis_status='ready',analysis=?",
                      (json.dumps({'is_campaign_request': protection == 'campaign'}),))
        if protection == 'user_edit':
            store.execute("UPDATE deals SET user_edited=1")
        elif protection == 'draft':
            message = store.one('SELECT id FROM messages')['id']
            store.execute("INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                          ('draft1', ident, message, 'My saved reply', 'manual', time.time(), time.time()))
        elif protection == 'unknown_message':
            store.execute("UPDATE messages SET analysis_status='pending',analysis='{}'")
        email(store, *PROMOTIONS[0], mid='message2')
    assert store.one('SELECT stage FROM deals')['stage'] == 'inbox'


def test_existing_backlog_is_filtered_once_without_deleting_messages(tmp_path):
    path = tmp_path / 'brands.sqlite3'
    store = BrandStore(path)
    for i, (subject, body) in enumerate(PROMOTIONS):
        email(store, subject, body, thread=str(i), mid=str(i))
    store.execute("DELETE FROM settings WHERE key='retail_filter_v1'")
    store.execute("UPDATE deals SET stage='inbox'")
    store.execute("UPDATE messages SET analysis='{}',analysis_status='manual',analysis_error='Too long'")
    upgraded = BrandStore(path)
    assert all(r['stage'] == 'not_campaign' for r in upgraded.all('SELECT * FROM deals'))
    assert all(r['analysis_status'] == 'ready' and not r['analysis_error']
               for r in upgraded.all('SELECT * FROM messages'))
    versions = upgraded.all('SELECT id,version FROM deals ORDER BY id')
    assert BrandStore(path).all('SELECT id,version FROM deals ORDER BY id') == versions
    assert len(upgraded.all('SELECT * FROM messages')) == len(PROMOTIONS)


def test_restore_filtered_email_is_a_persistent_user_choice(sandbox, client):
    store = sandbox.extensions['brands'].store
    ident = email(store, *PROMOTIONS[0])
    deal = client.get('/api/brands/' + ident).json['deal']
    deal['stage'] = 'new'
    assert client.patch('/api/brands/' + ident, json=deal).status_code == 200
    email(store, *PROMOTIONS[0], mid='message2')
    assert client.get('/api/brands').json['deals'][0]['stage'] == 'new'
    assert not client.get('/api/brands?view=other').json['deals']


def test_filtered_rows_do_not_consume_enquiry_limit(sandbox, client):
    store = sandbox.extensions['brands'].store
    old = email(store, 'Campaign', 'Could we collaborate?', thread='real', mid='real')
    store.execute("UPDATE deals SET stage='new' WHERE id=?", (old,))
    pending = email(store, 'Awaiting classification', 'Can we discuss something?', thread='pending', mid='pending')
    before = store.one('SELECT * FROM deals WHERE id=?', (pending,))
    # Insert enough unrelated conversations to push an older enquiry past the
    # former 500 row limit, without calling Gmail or the local model.
    with store.connect() as db:
        db.executemany('''INSERT INTO deals(id,channel,account,thread,contact,stage,last_inbound,created_at,updated_at)
            VALUES (?,'email','creator@example.com',?,'shop@example.com','not_campaign',?,?,?)''',
            [(str(i), str(i), time.time(), time.time(), time.time()) for i in range(501)])
    assert [r['id'] for r in client.get('/api/brands').json['deals']] == [old]
    other = client.get('/api/brands?view=other').json['deals']
    assert len(other) == 500 and other[0]['id'] == pending
    assert store.one('SELECT * FROM deals WHERE id=?', (pending,)) == before
    store.execute('UPDATE deals SET dismissed_at=1 WHERE id=?', (pending,))
    assert pending not in {row['id'] for row in client.get('/api/brands?view=other').json['deals']}
    assert client.get('/api/brands?view=removed').json['deals'][0]['id'] == pending
