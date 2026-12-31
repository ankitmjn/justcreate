import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from replylane.invoices import InvoiceError
from test_business import body, date, deal, save
from test_deal_workspace import confirm
from test_invoices import create, draft_data, issue, save_profile


def invoice_request(client, did, **changes):
    record = client.get('/api/deal-workspace/' + did).json
    return dict(agreement_version=record['agreement']['version'], deal_version=record['deal']['version'],
                plan_version=record['version'], message_id=record['latest_message']['id'], tax_mode='none', **changes)


def make_invoice(client, did):
    response = client.post('/api/deal-workspace/' + did + '/invoice', json=invoice_request(client, did))
    assert response.status_code == 200, response.json
    return response.json['invoice']


def linked_sent(app, client, did, **changes):
    row = issue(client, create(client, draft_data(**changes)))
    response = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(action='sent', version=row['version'], date=date()))
    assert response.status_code == 200, response.json
    data = body(app, did)
    data['invoice_ids'].append(row['id'])
    assert client.put('/api/business/deals/' + did, json=data).status_code == 200
    return response.json


def propose(client, did):
    record = client.get('/api/deal-workspace/' + did).json
    return client.post('/api/deal-workspace/' + did + '/payment-follow-up', json=dict(
        deal_version=record['deal']['version'], message_id=record['latest_message']['id']))


def save_followup(client, did, proposal=None):
    proposal = proposal or propose(client, did).json
    detail = client.get('/api/brands/' + did).json
    old = next((d for d in detail['drafts'] if d['message_id'] == proposal['message_id']), None)
    response = client.post('/api/brands/' + did + '/draft', json=dict(body=proposal['body'],
        message_id=proposal['message_id'], version=old['version'] if old else 0, payment_context=proposal['payment_context']))
    assert response.status_code == 200, response.json
    return response.json


def payment(client, row, amount='4000', withheld='1200'):
    response = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(action='payment',
        version=row['version'], payment_id=str(uuid.uuid4()), amount=amount, withheld=withheld, date=date()))
    assert response.status_code == 200, response.json
    return response.json


def test_confirmed_terms_create_linked_reviewable_draft_without_issuing(sandbox, client):
    did = deal(sandbox)
    confirm(client, did, deliverables='One Reel and two Stories', payment_due=date(30))
    old_plan = body(sandbox, did)
    request = invoice_request(client, did)
    response = client.post('/api/deal-workspace/' + did + '/invoice', json=request)
    assert response.status_code == 200, response.json
    row = response.json['invoice']
    assert row['state'] == 'draft' and row['number'] is None
    assert row['totals']['total'] == 1200000
    assert row['data']['items'] == [dict(description='One Reel and two Stories', quantity=1, unit_price='12000')]
    assert row['data']['client_address'] == ''
    assert row['data']['due_date'] == date(30)
    assert row['data']['terms'].startswith('4000 advance')
    assert row['data']['deal_origin']['agreement_version'] == 1
    current = client.get('/api/deal-workspace/' + did).json
    assert [i['id'] for i in current['invoices']] == [row['id']]
    assert current['payment_summary']['balance'] == 0
    assert client.put('/api/business/deals/' + did, json=old_plan).status_code == 409
    retry = client.post('/api/deal-workspace/' + did + '/invoice', json=request)
    assert retry.json['invoice']['id'] == row['id'] and retry.json['existing'] is True
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')
    assert client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=1)).status_code == 400


@pytest.mark.parametrize('inclusive,agency,expected', [(False,'0',1416000),(True,'0',1200000),(False,'10',1274400),(True,'10',1080000)])
def test_invoice_uses_explicit_gst_and_agency_without_deducting_expected_tds(sandbox, client, inclusive, agency, expected):
    did = deal(sandbox)
    save(sandbox, client, did, gst_rate='18', gst_inclusive=inclusive,
         agency_mode='percent', agency_value=agency, tds_rate='10')
    confirm(client, did)
    request = invoice_request(client, did)
    assert client.post('/api/deal-workspace/' + did + '/invoice', json=request).status_code == 400
    request['tax_mode'] = 'igst'
    result = client.post('/api/deal-workspace/' + did + '/invoice', json=request)
    assert result.status_code == 200, result.json
    assert result.json['invoice']['totals']['total'] == expected
    assert result.json['invoice']['withheld'] == 0


def test_invoice_creation_is_concurrent_idempotent_and_rolls_back_link_failure(sandbox, client):
    did = deal(sandbox)
    confirm(client, did)
    service = sandbox.extensions['deal_workspace'].payments
    request = invoice_request(client, did)
    with sandbox.extensions['brands'].store.connect() as db:
        db.execute("CREATE TRIGGER fail_link BEFORE INSERT ON business_invoice_links BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(Exception, match='test failure'):
        service.create_invoice(did, request)
    assert sandbox.extensions['invoices'].store.one('SELECT COUNT(*) AS n FROM invoices')['n'] == 0
    with sandbox.extensions['brands'].store.connect() as db:
        db.execute('DROP TRIGGER fail_link')
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda _: service.create_invoice(did, request), range(2)))
    assert rows[0]['invoice']['id'] == rows[1]['invoice']['id']
    assert len(sandbox.extensions['brands'].store.all('SELECT * FROM business_invoice_links')) == 1


@pytest.mark.parametrize('change', ['unconfirmed','stale','currency','closed','existing','new_message'])
def test_invoice_rejects_unreviewed_or_conflicting_deal(sandbox, client, change):
    did = deal(sandbox)
    if change != 'unconfirmed':
        confirm(client, did, currency='USD' if change == 'currency' else 'INR')
    request = invoice_request(client, did)
    store = sandbox.extensions['brands'].store
    if change == 'stale':
        save(sandbox, client, did, gst_rate='18')
    elif change == 'closed':
        store.execute("UPDATE deals SET stage='paid' WHERE id=?", (did,))
    elif change == 'existing':
        row = create(client)
        store.execute('INSERT INTO business_invoice_links VALUES (?,?)', (row['id'], did))
    elif change == 'new_message':
        request['message_id'] = 'old-message'
    result = client.post('/api/deal-workspace/' + did + '/invoice', json=request)
    assert result.status_code in (400,409), result.json
    assert not store.all('SELECT * FROM deal_invoice_origins')


def test_followup_counts_partial_cash_and_recorded_withholding_across_invoices(sandbox, client):
    save_profile(client)
    did = deal(sandbox)
    first = linked_sent(sandbox, client, did, due_date=date(-1))
    second = linked_sent(sandbox, client, did, due_date=date(10))
    payment(client, first)
    # Expected TDS in the plan is a forecast, not a receipt.
    save(sandbox, client, did, tds_rate='20')
    response = propose(client, did)
    assert response.status_code == 200, response.json
    result = response.json
    assert result['balance'] == 1880000
    assert 'INR 6800.00' in result['body'] and 'INR 18800.00' in result['body']
    assert 'overdue since '+date(-1) in result['body'] and 'due on '+date(10) in result['body']
    assert first['number'] in result['body'] and second['number'] in result['body']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM drafts')
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('condition', ['draft','unshared','paid','unknown','void','archived'])
def test_followup_requires_confirmed_outstanding_shared_invoices(sandbox, client, condition):
    save_profile(client)
    did = deal(sandbox)
    row = linked_sent(sandbox, client, did)
    if condition == 'paid':
        payment(client, row, '12000', '0')
    else:
        service = sandbox.extensions['invoices']
        with service.store.connect() as db:
            if condition == 'unknown':
                data = service.unpack(service.row(db, row['id'])['payload'])
                data['payment_unconfirmed'] = True
                db.execute('UPDATE invoices SET payload=? WHERE id=?', (service.pack(data), row['id']))
            else:
                db.execute('UPDATE invoices SET state=? WHERE id=?', ('issued' if condition == 'unshared' else condition, row['id']))
    assert propose(client, did).status_code == 409


def test_payment_after_preview_blocks_approval_and_requires_fresh_draft(sandbox, client):
    save_profile(client)
    did = deal(sandbox, channel='email', contact='brand@example.com')
    row = linked_sent(sandbox, client, did)
    draft = save_followup(client, did)
    brands = sandbox.extensions['brands']
    with patch.object(brands, 'blocker', return_value=None):
        preview = client.post('/api/brands/drafts/' + draft['id'] + '/preview', json=dict(version=draft['version']))
        assert preview.status_code == 200, preview.json
        assert client.post('/api/brands/send', json=dict(review_token=preview.json['review_token'])).status_code == 400
        payment(client, row)
        response = client.post('/api/brands/send', json=dict(review_token=preview.json['review_token'], confirmed=True))
        assert response.status_code == 409, response.json
        assert not brands.store.all('SELECT * FROM outbox')
        refreshed = save_followup(client, did)
        assert '6800.00' in refreshed['body']
        preview = brands.preview(refreshed['id'], refreshed['version'])
        sent = brands.send(preview['review_token'])
        assert sent['status'] == 'simulated'
        assert len(brands.store.all('SELECT * FROM outbox')) == 1
        assert brands.send(preview['review_token'])['id'] == sent['id']


@pytest.mark.parametrize('mutation', ['payment','unlink','revision','void'])
def test_changed_ledger_blocks_saving_copying_and_external_record(sandbox, client, mutation):
    save_profile(client)
    did = deal(sandbox)
    row = linked_sent(sandbox, client, did)
    proposal = propose(client, did).json
    draft = save_followup(client, did, proposal)
    if mutation == 'payment':
        payment(client, row)
    elif mutation == 'unlink':
        sandbox.extensions['brands'].store.execute('DELETE FROM business_invoice_links WHERE invoice_id=?', (row['id'],))
    elif mutation == 'revision':
        sandbox.extensions['invoices'].store.execute('UPDATE invoices SET version=version+1 WHERE id=?', (row['id'],))
    else:
        assert client.post('/api/invoices/' + row['id'] + '/actions', json=dict(action='void',version=row['version'],reason='Cancelled')).status_code == 200
    check = client.post('/api/deal-workspace/' + did + '/payment-follow-up/check', json=dict(draft_id=draft['id'],draft_version=draft['version']))
    assert check.status_code == 409
    saved = client.post('/api/brands/' + did + '/draft', json=dict(message_id=draft['message_id'],version=draft['version'],body=draft['body']+' Thanks.'))
    assert saved.status_code == 409
    external = client.post('/api/deal-workspace/' + did + '/external-reply', json=dict(confirmed=True,
        deal_version=client.get('/api/brands/' + did).json['deal']['version'],draft_id=draft['id'],draft_version=draft['version']))
    assert external.status_code == 409
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


def test_payment_context_is_bound_to_deal_and_persists_after_restart(sandbox, client):
    save_profile(client)
    did = deal(sandbox)
    row = linked_sent(sandbox, client, did)
    proposal = propose(client, did).json
    draft = save_followup(client, did, proposal)
    other = deal(sandbox)
    linked_sent(sandbox, client, other)
    other_message = client.get('/api/brands/' + other).json['messages'][0]['id']
    result = client.post('/api/brands/' + other + '/draft', json=dict(message_id=other_message,version=0,
        body=proposal['body'],payment_context=proposal['payment_context']))
    assert result.status_code == 409
    from replylane.web import create_app
    restarted = create_app(sandbox.extensions['settings'], start_worker=False)
    payment(client, row)
    with pytest.raises(InvoiceError):
        restarted.extensions['brands'].draft_context(draft['id'])


def test_send_rechecks_payment_at_claim_after_initial_validation(sandbox, client):
    save_profile(client)
    did = deal(sandbox, channel='email', contact='brand@example.com')
    row = linked_sent(sandbox, client, did)
    draft = save_followup(client, did)
    brands = sandbox.extensions['brands']
    with patch.object(brands, 'blocker', return_value=None):
        preview = brands.preview(draft['id'], draft['version'])
    calls = []

    def intervening_payment(_):
        if not calls:
            payment(client, row)
        calls.append(True)
        return None

    with patch.object(brands, 'blocker', side_effect=intervening_payment):
        with pytest.raises(InvoiceError, match='changed'):
            brands.send(preview['review_token'])
    assert not brands.store.all('SELECT * FROM outbox')


def test_invoice_origin_survives_edits_and_another_confirmed_revision_cannot_duplicate(sandbox, client):
    did = deal(sandbox)
    confirm(client, did)
    row = make_invoice(client, did)
    response = client.put('/api/invoices/' + row['id'], json=dict(version=row['version'],
        data={**row['data'], 'client_name': 'Reviewed billing entity', 'deal_origin': {'deal_id':'forged'}}))
    assert response.status_code == 200
    assert response.json['data']['deal_origin'] == row['data']['deal_origin']
    confirm(client, did, value='15000')
    response = client.post('/api/deal-workspace/' + did + '/invoice', json=invoice_request(client, did))
    assert response.status_code == 409
    assert len(sandbox.extensions['brands'].store.all('SELECT * FROM business_invoice_links')) == 1


def test_new_payment_routes_require_auth_and_csrf(live):
    from test_brands import live_client
    did = deal(live)
    for endpoint in ('invoice','payment-follow-up','payment-follow-up/check'):
        url = '/api/deal-workspace/' + did + '/' + endpoint
        assert live.test_client().post(url, json={}).status_code == 401
        client = live_client(live)
        client.environ_base.pop('HTTP_X_CSRF_TOKEN')
        assert client.post(url, json={}).status_code == 403


def test_generated_payment_reply_cannot_use_human_agent_window(sandbox, client):
    save_profile(client)
    did = deal(sandbox, channel='instagram')
    linked_sent(sandbox, client, did)
    brands = sandbox.extensions['brands']
    with patch.object(brands, 'reply_window', return_value={'mode':'human_agent'}):
        assert propose(client, did).status_code == 409
