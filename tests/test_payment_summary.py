import uuid

from test_business import body, date, deal
from test_invoices import create, draft_data, issue, save_profile


def linked_invoice(sandbox, client):
    save_profile(client)
    row = issue(client, create(client, draft_data(invoice_date=date(-3), due_date=date(-1), publication_date='')))
    did = deal(sandbox, payment='paid')
    payload = body(sandbox, did)
    payload['invoice_ids'] = [row['id']]
    assert client.put('/api/business/deals/' + did, json=payload).status_code == 200
    return did, row


def read_summary(client, did):
    conversation = client.get('/api/brands/' + did).json['payment_summary']
    plan = client.get('/api/business/deals/' + did).json['payment_summary']
    assert conversation == plan
    return conversation


def test_linked_payments_override_manual_label_and_follow_reversals(sandbox, client):
    did, row = linked_invoice(sandbox, client)
    summary = read_summary(client, did)
    assert summary['source'] == 'invoices'
    assert summary['status'] == 'unpaid'
    assert summary['balance'] == 1200000 and summary['overdue']
    pid = str(uuid.uuid4())
    paid = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(
        action='payment', version=row['version'], payment_id=pid, amount='5000', withheld='1000', date=date(), reference='Test receipt'))
    assert paid.status_code == 200
    summary = read_summary(client, did)
    assert summary['status'] == 'part_paid'
    assert (summary['cash'], summary['withheld'], summary['balance']) == (500000, 100000, 600000)
    assert client.post('/api/invoices/' + row['id'] + '/actions', json=dict(
        action='reverse_payment', version=paid.json['version'], payment_id=pid, reason='Incorrect receipt')).status_code == 200
    assert read_summary(client, did)['status'] == 'unpaid'
    assert sandbox.extensions['brands'].store.one('SELECT payment,stage FROM deals WHERE id=?', (did,)) == {'payment': 'paid', 'stage': 'confirmed'}


def test_fully_settled_invoice_includes_withholding(sandbox, client):
    did, row = linked_invoice(sandbox, client)
    response = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(
        action='payment', version=row['version'], payment_id=str(uuid.uuid4()), amount='10000', withheld='2000', date=date(), reference='Test settlement'))
    assert response.status_code == 200
    summary = read_summary(client, did)
    assert summary['status'] == 'paid' and summary['balance'] == 0
    assert summary['cash'] == 1000000 and not summary['overdue']


def test_unconfirmed_invoice_never_looks_paid(sandbox, client):
    did, row = linked_invoice(sandbox, client)
    service = sandbox.extensions['invoices']
    with service.store.connect() as db:
        record = service.row(db, row['id'])
        data = service.unpack(record['payload'])
        data['payment_unconfirmed'] = True
        db.execute('UPDATE invoices SET payload=? WHERE id=?', (service.pack(data), row['id']))
    summary = read_summary(client, did)
    assert summary['status'] == 'payment_unknown'
    assert summary['balance'] is None


def test_manual_and_draft_only_campaigns_are_distinct(sandbox, client):
    did = deal(sandbox, payment='part_paid')
    summary = read_summary(client, did)
    assert summary['source'] == 'manual' and summary['status'] == 'part_paid'
    draft = create(client)
    payload = body(sandbox, did)
    payload['invoice_ids'] = [draft['id']]
    assert client.put('/api/business/deals/' + did, json=payload).status_code == 200
    summary = read_summary(client, did)
    assert summary['source'] == 'invoices' and summary['status'] == 'not_invoiced'
    assert summary['count'] == 0 and summary['cash'] == 0
