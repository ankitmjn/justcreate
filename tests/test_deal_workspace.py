import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from replylane.deal_workspace import DealWorkspace
from replylane.invoices import InvoiceError
from test_business import body, date, deal, save
from test_brands import live_client
from test_invoices import create, draft_data, issue, save_profile


def agreement(client, did, **terms):
    current = client.get('/api/deal-workspace/' + did).json
    return dict(version=current['agreement']['version'], deal_version=current['deal']['version'],
                plan_version=current['version'], message_id=current['latest_message']['id'], confirmed=True,
                terms={**current['agreement']['terms'], 'brand': 'Example Brand', 'value': '12000',
                       'deliverables': 'One Reel', 'usage_rights': 'Organic posting only. No paid usage.',
                       'payment_terms': '4000 advance, balance 30 days after publication.', **terms})


def confirm(client, did, **terms):
    result = client.post('/api/deal-workspace/' + did + '/agreement', json=agreement(client, did, **terms))
    assert result.status_code == 200, result.json
    return result.json


def outgoing(app, did, status='accepted'):
    ident = uuid.uuid4().hex
    now = time.time()
    store = app.extensions['brands'].store
    store.execute('INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,channel,status,created_at,updated_at) '
                  'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                  (ident, did, ident, 1, 'Reviewed reply', 'brand', '', 'manual', status, now, now))
    return ident


def attention(client):
    response = client.get('/api/deal-workspace/attention')
    assert response.status_code == 200
    return response.json


def test_confirmation_syncs_shared_terms_and_preserves_existing_records(sandbox, client):
    did = deal(sandbox)
    invoice = create(client)
    plan_body = body(sandbox, did, agency_mode='fixed', agency_value='100', notes='Keep this note',
                     approval_status='approved', submitted_on=date(-2), publication_url='https://example.com/post')
    plan_body['invoice_ids'] = [invoice['id']]
    assert client.put('/api/business/deals/' + did, json=plan_body).status_code == 200
    result = confirm(client, did, submission_due=date(1), publication_due=date(3), payment_due=date(33))
    assert result['agreement']['status'] == 'confirmed'
    assert result['deal']['value'] == '12000.00' and result['deal']['deliverables'] == 'One Reel'
    assert result['deal']['deadline'] == result['plan']['submission_due'] == date(1)
    assert result['plan']['publication_due'] == date(3) and result['plan']['payment_due'] == date(33)
    assert result['plan']['agency_value'] == '100' and result['plan']['notes'] == 'Keep this note'
    assert result['plan']['submitted_on'] == date(-2) and result['plan']['approval_status'] == 'approved'
    assert result['invoices'][0]['id'] == invoice['id']
    assert client.get('/api/invoices/' + invoice['id']).json == invoice
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


def test_confirmation_promotes_enquiry_without_recording_payment(sandbox, client):
    did = deal(sandbox)
    sandbox.extensions['brands'].store.execute("UPDATE deals SET stage='negotiating',payment='part_paid' WHERE id=?", (did,))
    result = confirm(client, did)
    assert result['deal']['stage'] == 'confirmed'
    assert result['deal']['payment'] == 'part_paid'


def test_agreement_history_encrypted_and_survives_restart(sandbox, client):
    did = deal(sandbox)
    confirm(client, did, usage_rights='CONFIDENTIAL_RIGHTS_ONE')
    confirm(client, did, usage_rights='CONFIDENTIAL_RIGHTS_TWO')
    rows = sandbox.extensions['brands'].store.all('SELECT * FROM deal_agreement_history ORDER BY version')
    assert [r['version'] for r in rows] == [1, 2]
    assert all(b'CONFIDENTIAL' not in r['payload'] for r in rows)
    service = DealWorkspace(sandbox.extensions['business'])
    assert service.read(did)['agreement']['confirmed_terms']['usage_rights'] == 'CONFIDENTIAL_RIGHTS_TWO'


@pytest.mark.parametrize('change', ['deal', 'plan', 'agreement', 'message'])
def test_conflicting_confirmation_is_atomic(sandbox, client, change):
    did = deal(sandbox)
    payload = agreement(client, did)
    store = sandbox.extensions['brands'].store
    if change == 'deal':
        store.execute('UPDATE deals SET version=version+1 WHERE id=?', (did,))
    elif change == 'plan':
        save(sandbox, client, did, notes='Changed elsewhere')
    elif change == 'agreement':
        confirm(client, did)
    else:
        row = store.one('SELECT * FROM deals WHERE id=?', (did,))
        store.ingest(row['channel'], row['account'], row['thread'], row['contact'], '', '', uuid.uuid4().hex,
                     'Revised offer', time.time())
    before = client.get('/api/deal-workspace/' + did).json
    response = client.post('/api/deal-workspace/' + did + '/agreement', json=payload)
    assert response.status_code == 409
    assert client.get('/api/deal-workspace/' + did).json == before


@pytest.mark.parametrize('changes', [dict(confirmed=False), dict(confirmed='true'), dict(version=True),
                                    dict(plan_version=None), dict(terms=[]), dict(terms={})])
def test_confirmation_requires_review_and_valid_versions(sandbox, client, changes):
    did = deal(sandbox)
    payload = {**agreement(client, did), **changes}
    response = client.post('/api/deal-workspace/' + did + '/agreement', json=payload)
    assert response.status_code in (400, 409)
    assert client.get('/api/deal-workspace/' + did).json['agreement']['version'] == 0


@pytest.mark.parametrize('terms', [dict(value='NaN'), dict(value='-1'), dict(value='1.001'), dict(currency='₹'),
                                 dict(usage_rights=''), dict(payment_terms=''), dict(deliverables=''),
                                 dict(submission_due='2026-02-30'), dict(submission_due=date(4), publication_due=date(2))])
def test_invalid_agreement_does_not_change_campaign(sandbox, client, terms):
    did = deal(sandbox)
    before = client.get('/api/deal-workspace/' + did).json
    response = client.post('/api/deal-workspace/' + did + '/agreement', json=agreement(client, did, **terms))
    assert response.status_code == 400, response.json
    assert client.get('/api/deal-workspace/' + did).json == before


def test_invoice_currency_constraints_and_inflight_send(sandbox, client):
    did = deal(sandbox)
    invoice = create(client)
    data = body(sandbox, did); data['invoice_ids'] = [invoice['id']]
    client.put('/api/business/deals/' + did, json=data)
    assert client.post('/api/deal-workspace/' + did + '/agreement', json=agreement(client, did, currency='USD')).status_code == 400
    outgoing(sandbox, did, 'sending')
    assert client.post('/api/deal-workspace/' + did + '/agreement', json=agreement(client, did)).status_code == 409


def test_two_confirmations_cannot_overwrite_each_other(sandbox, client):
    did = deal(sandbox); payload = agreement(client, did)
    service = sandbox.extensions['deal_workspace']
    def attempt():
        try:
            return service.confirm_agreement(did, payload)['agreement']['version']
        except InvoiceError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == [1, 409]


def test_changed_terms_need_review_but_actual_delivery_does_not(sandbox, client):
    did = deal(sandbox); confirm(client, did, submission_due=date())
    save(sandbox, client, did, submitted_on=date())
    assert client.get('/api/deal-workspace/' + did).json['agreement']['status'] == 'confirmed'
    save(sandbox, client, did, publication_due=date(3))
    current = client.get('/api/deal-workspace/' + did).json
    assert current['agreement']['status'] == 'needs_review'
    assert current['agreement']['confirmed_terms']['publication_due'] == ''
    assert attention(client)['items'][0]['reasons'][0]['kind'] == 'agreement'


def test_unclassified_enquiries_remain_visible_and_retail_is_excluded(sandbox, client):
    store = sandbox.extensions['brands'].store
    did = deal(sandbox)
    store.execute("UPDATE deals SET stage='inbox' WHERE id=?", (did,))
    store.execute("UPDATE messages SET analysis_status='deferred' WHERE deal_id=?", (did,))
    data = attention(client)
    assert data['items'][0]['deal_id'] == did
    assert data['items'][0]['reasons'][0]['kind'] == 'enquiry'
    store.execute("UPDATE deals SET stage='not_campaign' WHERE id=?", (did,))
    assert attention(client)['items'] == []


def test_sent_reply_waits_and_new_inbound_returns_to_attention(sandbox, client):
    did = deal(sandbox)
    store = sandbox.extensions['brands'].store
    store.execute("UPDATE deals SET stage='negotiating' WHERE id=?", (did,))
    mid = store.one('SELECT id FROM messages WHERE deal_id=?', (did,))['id']
    store.execute('INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                  (uuid.uuid4().hex, did, mid, 'Old saved draft', 'manual', time.time(), time.time()))
    outgoing(sandbox, did)
    assert attention(client)['items'] == []
    assert attention(client)['waiting'][0]['deal_id'] == did
    row = store.one('SELECT * FROM deals WHERE id=?', (did,))
    store.ingest(row['channel'], row['account'], row['thread'], row['contact'], '', '', uuid.uuid4().hex,
                 'Here is the brief', time.time() + 1)
    assert attention(client)['items'][0]['reasons'][0]['kind'] == 'reply'
    assert attention(client)['waiting'] == []


def test_copying_or_saving_does_not_mark_reply_sent(sandbox, client):
    did = deal(sandbox)
    sandbox.extensions['brands'].store.execute("UPDATE deals SET stage='new' WHERE id=?", (did,))
    assert attention(client)['items'][0]['reasons'][0]['kind'] == 'reply'
    assert attention(client)['waiting'] == []


def test_unknown_send_is_first_and_sending_is_waiting(sandbox, client):
    did = deal(sandbox)
    sandbox.extensions['brands'].store.execute("UPDATE deals SET stage='negotiating' WHERE id=?", (did,))
    ident = outgoing(sandbox, did, 'sending')
    assert attention(client)['items'] == []
    assert attention(client)['waiting'][0]['waiting_reason'] == 'Reply is sending'
    sandbox.extensions['brands'].store.execute("UPDATE outbox SET status='unknown' WHERE id=?", (ident,))
    assert attention(client)['items'][0]['reasons'][0]['kind'] == 'send_unknown'


def test_due_followup_returns_waiting_deal_and_can_be_cleared(sandbox, client):
    did = deal(sandbox)
    store = sandbox.extensions['brands'].store
    store.execute("UPDATE deals SET stage='negotiating' WHERE id=?", (did,))
    outgoing(sandbox, did)
    version = store.one('SELECT version FROM deals WHERE id=?', (did,))['version']
    response = client.put('/api/deal-workspace/' + did + '/follow-up', json=dict(version=version, follow_up=date()))
    assert response.status_code == 200
    reason = attention(client)['items'][0]['reasons'][0]
    assert reason['target'] == 'overview' and reason['phase'] == 'today'
    assert client.put('/api/deal-workspace/' + did + '/follow-up', json=dict(version=version, follow_up='')).status_code == 409
    assert client.put('/api/deal-workspace/' + did + '/follow-up', json=dict(version=response.json['deal']['version'], follow_up='')).status_code == 200
    assert attention(client)['items'] == []


def test_payment_and_campaign_deadlines_group_without_hiding_closed_debt(sandbox, client):
    save_profile(client)
    invoice = issue(client, create(client, draft_data(invoice_date=date(-4), due_date=date(-1), publication_date='')))
    did = deal(sandbox); confirm(client, did, submission_due=date())
    data = body(sandbox, did); data['invoice_ids'] = [invoice['id']]
    client.put('/api/business/deals/' + did, json=data)
    rows = attention(client)['items']
    assert len(rows) == 1
    assert rows[0]['reasons'][0]['target'] == 'invoice'
    assert len(rows[0]['reasons']) == 2
    sandbox.extensions['brands'].store.execute("UPDATE deals SET stage='paid',dismissed_at=? WHERE id=?", (time.time(), did))
    rows = attention(client)['items']
    assert len(rows) == 1 and len(rows[0]['reasons']) == 1
    assert rows[0]['reasons'][0]['invoice_id'] == invoice['id']


def test_unlinked_invoice_obligation_is_visible(sandbox, client):
    save_profile(client)
    invoice = issue(client, create(client, draft_data(invoice_date=date(-4), due_date=date(-1), publication_date='')))
    rows = attention(client)['items']
    assert rows[0]['deal_id'] == '' and rows[0]['reasons'][0]['invoice_id'] == invoice['id']


def test_routes_require_workspace_authentication_and_csrf(live):
    did = deal(live)
    anonymous = live.test_client()
    assert anonymous.get('/api/deal-workspace/attention').status_code == 401
    client = live_client(live)
    payload = agreement(client, did)
    client.environ_base.pop('HTTP_X_CSRF_TOKEN')
    assert client.post('/api/deal-workspace/' + did + '/agreement', json=payload).status_code == 403


@pytest.mark.parametrize('stage', ['paid', 'declined', 'archived', 'not_campaign'])
def test_closed_deal_requires_reopening(sandbox, client, stage):
    did = deal(sandbox)
    sandbox.extensions['brands'].store.execute('UPDATE deals SET stage=? WHERE id=?', (stage, did))
    assert client.post('/api/deal-workspace/' + did + '/agreement', json=agreement(client, did)).status_code == 409


def external_payload(app, did):
    store = app.extensions['brands'].store
    row = store.one('SELECT * FROM deals WHERE id=?', (did,))
    message = store.one('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC', (did,))
    ident = uuid.uuid4().hex
    store.execute('INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                  (ident, did, message['id'], 'The exact reply sent externally.', 'manual', time.time(), time.time()))
    return dict(confirmed=True, deal_version=row['version'], draft_id=ident, draft_version=1)


def test_external_reply_requires_confirmation_and_records_once(sandbox, client):
    did = deal(sandbox)
    sandbox.extensions['brands'].store.execute("UPDATE deals SET stage='new' WHERE id=?", (did,))
    payload = external_payload(sandbox, did)
    url = '/api/deal-workspace/' + did + '/external-reply'
    assert client.post(url, json={**payload, 'confirmed': False}).status_code == 400
    first = client.post(url, json=payload)
    assert first.status_code == 200
    assert client.post(url, json=payload).json == first.json
    records = sandbox.extensions['brands'].store.all('SELECT * FROM outbox WHERE deal_id=?', (did,))
    assert len(records) == 1 and records[0]['status'] == 'reviewed_sent'
    assert records[0]['body'] == 'The exact reply sent externally.'
    assert attention(client)['items'] == [] and len(attention(client)['waiting']) == 1


def test_external_reply_cannot_bypass_new_message_or_uncertain_send(sandbox, client):
    did = deal(sandbox)
    payload = external_payload(sandbox, did)
    store = sandbox.extensions['brands'].store
    row = store.one('SELECT * FROM deals WHERE id=?', (did,))
    store.ingest(row['channel'], row['account'], row['thread'], '', '', '', uuid.uuid4().hex, 'New brief', time.time())
    url = '/api/deal-workspace/' + did + '/external-reply'
    assert client.post(url, json=payload).status_code == 409
    payload = external_payload(sandbox, did)
    outgoing(sandbox, did, 'unknown')
    assert client.post(url, json=payload).status_code == 409
    assert len(store.all('SELECT * FROM outbox WHERE deal_id=?', (did,))) == 1


def test_cleared_submission_date_is_shared_and_requires_review(sandbox, client):
    did = deal(sandbox); confirm(client, did, submission_due=date(3))
    save(sandbox, client, did, submission_due='')
    current = client.get('/api/deal-workspace/' + did).json
    assert current['deal']['deadline'] == current['agreement']['terms']['submission_due'] == ''
    assert current['agreement']['status'] == 'needs_review'
