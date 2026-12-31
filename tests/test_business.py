import base64
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock, patch

import pytest

from replylane.brand_email import EmailError
from replylane.business import Business, clean_plan, forecast, now_local
from test_brands import live_client
from test_invoices import create, draft_data, issue, save_profile


def deal(app, **updates):
    store = app.extensions['brands'].store
    ident = uuid.uuid4().hex
    did, _ = store.ingest('manual', 'workspace', ident, '', 'Example contact', 'Example campaign',
                          ident, 'Please create a paid Reel for Example Brand.', time.time())
    fields = dict(stage='confirmed', brand='Example Brand', value='100000', user_edited=1, **updates)
    store.execute('UPDATE deals SET ' + ','.join(k + '=?' for k in fields) + ' WHERE id=?', (*fields.values(), did))
    return did


def body(app, did, **plan):
    current = app.extensions['business'].read_deal(did)
    return dict(version=current['version'], deal_version=current['deal']['version'], value=current['deal']['value'],
                currency=current['deal']['currency'], invoice_ids=[i['id'] for i in current['invoices']],
                plan={**current['plan'], **plan})


def save(app, client, did, **plan):
    response = client.put('/api/business/deals/' + did, json=body(app, did, **plan))
    assert response.status_code == 200, response.json
    return response.json


def date(days=0):
    return (now_local().date() + timedelta(days=days)).isoformat()


def task(client, **changes):
    data = dict(version=0, title='GST return for November', due=date(), kind='gst_return', completed=False, notes='Confirmed with accountant')
    data.update(changes)
    response = client.put('/api/business/tasks/' + str(uuid.uuid4()), json=data)
    assert response.status_code == 200, response.json
    return response.json


def test_reel_example_and_separate_agency_expense():
    p = clean_plan(dict(agency_mode='percent', agency_value='20', tds_rate='10', gst_rate='18'))
    values = forecast('100000', p)
    assert values == dict(agreed=10000000, gross=10000000, agency=2000000, invoice_base=8000000,
                         tds=800000, gst=1440000, invoice_total=9440000, bank_receipt=8640000,
                         after_gst_and_agency=7200000)
    p['agency_treatment'] = 'separate_expense'
    values = forecast('100000', p)
    assert values['invoice_total'] == 11800000
    assert values['bank_receipt'] == 10800000
    assert values['after_gst_and_agency'] == 7000000


@pytest.mark.parametrize('amount', ['0.01', '0.03', '1.23', '118000'])
def test_inclusive_gst_preserves_total_to_the_paisa(amount):
    p = clean_plan(dict(gst_rate='18', gst_inclusive=True))
    values = forecast(amount, p)
    assert values['invoice_total'] == values['agreed']


def test_tds_never_includes_gst_and_fixed_agency_rounding():
    p = clean_plan(dict(agency_mode='fixed', agency_value='100', tds_rate='10', gst_rate='18', tds_base='gross'))
    f = forecast('1000', p)
    assert f['tds'] == 10000 and f['gst'] == 16200 and f['bank_receipt'] == 96200
    p = clean_plan(dict(agency_mode='percent', agency_value='2.5'))
    assert forecast('1', p)['agency'] == 3


@pytest.mark.parametrize('changes', [dict(agency_value='NaN'), dict(tds_rate='Infinity'), dict(gst_rate='-1'),
    dict(agency_mode='percent', agency_value='101'), dict(gst_inclusive='true'), dict(tds_status='done'),
    dict(publication_url='javascript:alert(1)'), dict(publication_url='https://me:pass@example.com'),
    dict(approval_due='2026-02-30'), dict(submitted_on='2099-01-01')])
def test_invalid_plans_are_atomic(sandbox, client, changes):
    did = deal(sandbox)
    response = client.put('/api/business/deals/' + did, json=body(sandbox, did, **changes))
    assert response.status_code == 400
    assert sandbox.extensions['business'].read_deal(did)['version'] == 0


def test_excess_agency_and_withholding_rejected(client):
    assert client.post('/api/business/calculate', json=dict(value='100', plan=dict(agency_mode='fixed', agency_value='101'))).status_code == 400
    assert client.post('/api/business/calculate', json=dict(value='100', plan=dict(agency_mode='fixed', agency_value='90', tds_base='gross', tds_rate='20'))).status_code == 400


def test_saved_plans_are_encrypted_versioned_and_survive_restart(sandbox, client):
    did = deal(sandbox)
    stale = body(sandbox, did)
    result = save(sandbox, client, did, notes='PRIVATE_NEGOTIATION_NOTE')
    assert result['version'] == 1
    raw = sandbox.extensions['brands'].store.one('SELECT payload FROM business_plans')['payload']
    assert b'PRIVATE_NEGOTIATION_NOTE' not in raw
    assert client.put('/api/business/deals/' + did, json=stale).status_code == 409
    service = Business(sandbox.extensions['brands'], sandbox.extensions['invoices'], sandbox.extensions['settings'])
    assert service.read_deal(did)['plan']['notes'] == 'PRIVATE_NEGOTIATION_NOTE'
    payload = body(sandbox, did)
    sandbox.extensions['brands'].store.execute('UPDATE deals SET version=version+1 WHERE id=?', (did,))
    assert client.put('/api/business/deals/' + did, json=payload).status_code == 409


def test_linked_invoice_actuals_track_partial_receipts_and_reversals(sandbox, client):
    save_profile(client)
    invoice = issue(client, create(client, draft_data(invoice_date=date(-5), due_date=date(-1), publication_date='')))
    did = deal(sandbox)
    payload = body(sandbox, did, payment_due=date(-1))
    payload['invoice_ids'] = [invoice['id']]
    assert client.put('/api/business/deals/' + did, json=payload).status_code == 200
    pid = str(uuid.uuid4())
    response = client.post('/api/invoices/' + invoice['id'] + '/actions', json=dict(action='payment', version=invoice['version'],
            payment_id=pid, amount='5000', withheld='1000', date=date(), reference='Part payment'))
    assert response.status_code == 200
    row = client.get('/api/business/deals/' + did).json
    assert row['actual']['cash'] == 500000 and row['actual']['withheld'] == 100000 and row['actual']['balance'] == 600000
    notes = client.get('/api/business/reminders').json['notifications']
    assert len(notes) == 1 and notes[0]['invoice_id'] == invoice['id'] and '6000.00' in notes[0]['detail']
    assert client.post('/api/invoices/' + invoice['id'] + '/actions', json=dict(action='reverse_payment', version=response.json['version'], payment_id=pid, reason='Incorrect reference')).status_code == 200
    assert client.get('/api/business/deals/' + did).json['actual']['balance'] == 1200000


def test_unique_invoice_links_currency_and_invalid_link_rollback(sandbox, client):
    invoice = create(client)
    a, b = deal(sandbox), deal(sandbox)
    payload = body(sandbox, a); payload['invoice_ids'] = [invoice['id']]
    assert client.put('/api/business/deals/' + a, json=payload).status_code == 200
    payload = body(sandbox, b); payload['invoice_ids'] = [invoice['id']]
    assert client.put('/api/business/deals/' + b, json=payload).status_code == 409
    payload = body(sandbox, a); payload['currency'] = 'USD'
    assert client.put('/api/business/deals/' + a, json=payload).status_code == 400
    payload = body(sandbox, a); payload['invoice_ids'].append(str(uuid.uuid4()))
    assert client.put('/api/business/deals/' + a, json=payload).status_code == 400
    assert len(client.get('/api/business/deals/' + a).json['invoices']) == 1
    original = sandbox.extensions['brands'].detail(a)['deal']
    assert client.patch('/api/brands/' + a, json={**original, 'currency': 'USD'}).status_code == 400


def test_paid_invoices_resolve_reminders_and_drafts_do_not_count(sandbox, client):
    save_profile(client)
    draft = create(client, draft_data(invoice_date=date(-3), due_date=date(-1), publication_date=''))
    assert not client.get('/api/business/reminders').json['notifications']
    invoice = issue(client, draft)
    assert len(client.get('/api/business/reminders').json['notifications']) == 1
    response = client.post('/api/invoices/' + invoice['id'] + '/actions', json=dict(action='payment', version=invoice['version'],
        payment_id=str(uuid.uuid4()), amount='12000', withheld='0', date=date(), reference='Full payment'))
    assert response.status_code == 200
    assert not client.get('/api/business/reminders').json['notifications']
    assert client.get('/api/business').json['ledger']['cash'] == 1200000


def test_unconfirmed_import_balances_excluded(sandbox, client):
    save_profile(client)
    row = issue(client, create(client, draft_data(invoice_date=date(-3), due_date=date(-1), publication_date='')))
    service = sandbox.extensions['invoices']
    with service.store.connect() as db:
        record = service.row(db, row['id']); data = service.unpack(record['payload']); data['payment_unconfirmed'] = True
        db.execute('UPDATE invoices SET payload=? WHERE id=?', (service.pack(data), row['id']))
    assert not client.get('/api/business/reminders').json['notifications']
    ledger = client.get('/api/business').json['ledger']
    assert ledger['balance'] == 0 and ledger['unconfirmed'] == 1


def test_milestones_tds_window_completion_and_removed_deal(sandbox, client):
    did = deal(sandbox)
    save(sandbox, client, did, approval_status='pending', approval_due=date(-1), submission_due=date(2),
         publication_due=date(10), tds_status='pending', tds_due=date(), payment_due=date(3))
    notes = client.get('/api/business/reminders').json['notifications']
    assert len(notes) == 4 and notes[0]['phase'] == 'overdue'
    save(sandbox, client, did, approval_status='approved', submitted_on=date(), tds_status='confirmed')
    assert len(client.get('/api/business/reminders').json['notifications']) == 1
    sandbox.extensions['brands'].store.execute('UPDATE deals SET dismissed_at=? WHERE id=?', (time.time(), did))
    assert not client.get('/api/business/reminders').json['notifications']


def test_read_snooze_across_phase_and_reopen_tax_task(sandbox, client):
    t = task(client)
    note = client.get('/api/business/reminders').json['notifications'][0]
    assert client.post('/api/business/reminders/actions', json=dict(ids=[note['id']], action='read')).status_code == 200
    assert client.get('/api/business/reminders').json['unread'] == 0
    assert client.post('/api/business/reminders/actions', json=dict(ids=[note['id']], action='snooze', days=3)).status_code == 200
    assert not client.get('/api/business/reminders').json['notifications']
    with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=1)):
        assert not client.get('/api/business/reminders').json['notifications']
    with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=3)):
        assert client.get('/api/business/reminders').json['notifications'][0]['phase'] == 'overdue'
    assert client.put('/api/business/tasks/' + t['id'], json={**t, 'completed': True}).status_code == 200
    assert client.put('/api/business/tasks/' + t['id'], json={**t, 'completed': False}).status_code == 409
    assert client.put('/api/business/tasks/' + t['id'], json={**t, 'version': 2, 'completed': False}).status_code == 200


def prepare_digest(app):
    service = app.extensions['business']; brands = app.extensions['brands']
    brands.store.put('gmail_email', 'creator@example.com'); brands.store.put('gmail_tokens', 'test-placeholder')
    brands.email.access_token = Mock(return_value='mock-token')
    brands.email.call = Mock(return_value={'id': 'gmail-accepted'})
    service.save_task(str(uuid.uuid4()), dict(version=0, title='GST payment', kind='gst_payment', due=date(-1)))
    return service, brands


def test_digest_off_by_default_and_sandbox_never_sends(sandbox, client):
    service, brands = prepare_digest(sandbox)
    service.send_due_digest(); brands.email.call.assert_not_called()
    response = client.put('/api/business/preferences', json=dict(version=0, enabled=True, hour=0, lead_days=5, account='creator@example.com'))
    assert response.status_code == 400
    preview = client.get('/api/business/digest-preview').json
    assert preview['count'] == 1 and 'GST payment' in preview['body']
    brands.email.call.assert_not_called()


def test_digest_account_bound_and_at_most_once_under_concurrency(live):
    service, brands = prepare_digest(live)
    assert not service.preferences()['enabled']
    service.save_preferences(dict(version=0, enabled=True, hour=0, lead_days=5, account='creator@example.com'))
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: service.send_due_digest(), range(3)))
    assert brands.email.call.call_count == 1
    content = base64.urlsafe_b64decode(brands.email.call.call_args.kwargs['json']['raw']).decode()
    assert 'To: creator@example.com' in content and 'GST payment' in content
    assert service.reminder_state()['last_digest']['status'] == 'accepted'
    brands.store.put('gmail_email', 'other@example.com')
    with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=1)):
        service.send_due_digest()
    assert brands.email.call.call_count == 1
    assert service.reminder_state()['account_changed']


@pytest.mark.parametrize('unknown', [True, False])
def test_digest_failure_does_not_retry_or_report_delivery(live, unknown):
    service, brands = prepare_digest(live)
    service.save_preferences(dict(version=0, enabled=True, hour=0, lead_days=5, account='creator@example.com'))
    brands.email.call.side_effect = EmailError('Simulated failure', unknown)
    service.send_due_digest(); service.send_due_digest()
    assert brands.email.call.call_count == 1
    assert service.reminder_state()['last_digest']['status'] == ('unknown' if unknown else 'failed')


def test_interrupted_digest_is_unknown_and_never_retried(live):
    service, brands = prepare_digest(live)
    service.save_preferences(dict(version=0, enabled=True, hour=0, lead_days=5, account='creator@example.com'))
    service.store.execute("INSERT INTO business_digests VALUES (?,?,'sending','',?)", (date(), 'creator@example.com', time.time()))
    restarted = Business(brands, live.extensions['invoices'], live.extensions['settings'])
    restarted.send_due_digest(); brands.email.call.assert_not_called()
    assert restarted.reminder_state()['last_digest']['status'] == 'unknown'


def test_schedule_and_empty_digest_do_not_send(live):
    service, brands = prepare_digest(live)
    service.save_preferences(dict(version=0, enabled=True, hour=23, lead_days=5, account='creator@example.com'))
    with patch('replylane.business.now_local', return_value=now_local().replace(hour=10)):
        service.send_due_digest()
    brands.email.call.assert_not_called()
    t = service.tasks()[0]; service.save_task(t['id'], {**t, 'completed': True})
    with patch('replylane.business.now_local', return_value=now_local().replace(hour=23)):
        service.send_due_digest()
    brands.email.call.assert_not_called()


def test_new_routes_require_auth_csrf_and_correct_origin(live):
    client = live.test_client()
    assert client.get('/api/business', base_url='https://localhost').status_code == 401
    assert client.get('/api/business/reminders', base_url='https://localhost').status_code == 401
    client = live_client(live)
    assert client.post('/api/business/calculate', json={'value': '100', 'plan': {}}, base_url='https://localhost', headers={'X-CSRF-Token': ''}).status_code == 403
    assert client.post('/api/business/calculate', json={'value': '100', 'plan': {}}, base_url='https://localhost', headers={'Origin': 'https://evil.example'}).status_code == 403
