import copy
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from replylane.invoices import InvoiceError, today
from test_invoices import create, draft_data, issue, pdf_text, save_profile


def revise(client, row, data=None, **options):
    return client.post('/api/invoices/' + row['id'] + '/revise', json={
        'version': row['version'], 'data': data or draft_data(description_note='Updated invoice'),
        'reviewed': True, **options})


def test_edit_keeps_number_and_archives_exact_encrypted_pdf(client, sandbox):
    save_profile(client)
    row = issue(client, create(client))
    path = '/api/invoices/' + row['id']
    original = client.get(path + '/pdf').data
    original_row = sandbox.extensions['store'].one('SELECT * FROM invoices WHERE id=?', (row['id'],))
    edited = revise(client, row, draft_data(client_address='Updated billing address', items=[
        dict(description='Reel with one month of usage rights', quantity=1, unit_price='15000')]))
    assert edited.status_code == 200, edited.json
    new = edited.json
    assert (new['id'], new['number'], new['state']) == (row['id'], row['number'], row['state'])
    assert new['version'] == row['version'] + 1 and new['data']['revision'] == 2
    assert new['data']['issued_at'] == row['data']['issued_at']
    assert new['balance'] == 1500000
    document = client.get(path + '/pdf')
    assert 'Version 2' not in pdf_text(document) and 'one month of usage rights' in pdf_text(document)
    assert '_v2' not in document.headers['Content-Disposition']
    assert client.get(path + '/revisions/1/pdf').data == original
    stored = sandbox.extensions['store'].one('SELECT * FROM invoice_revisions WHERE invoice_id=?', (row['id'],))
    assert stored['pdf'] == original_row['pdf'] and stored['payload'] == original_row['payload']
    assert not stored['pdf'].startswith(b'%PDF') and b'Example' not in stored['payload']
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 8
    second_pdf = document.data
    third = revise(client, new)
    assert third.status_code == 200 and third.json['data']['revision'] == 3
    assert client.get(path + '/revisions/2/pdf').data == second_pdf
    assert client.get(path + '/revisions/1/pdf').data == original
    assert client.get(path + '/revisions/3/pdf').status_code == 404
    other = issue(client, create(client))
    assert client.get('/api/invoices/' + other['id'] + '/revisions/1/pdf').status_code == 404


def test_profile_refresh_is_explicit_and_versioned(client):
    save_profile(client)
    row = issue(client, create(client))
    original = copy.deepcopy(row['data']['creator'])
    save_profile(client, version=1, series=None, bank_branch='Example branch', upi_id='creator@bank')
    kept = revise(client, row).json
    assert kept['data']['creator'] == original
    assert 'Example branch' not in pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert revise(client, kept, use_current_profile=True, profile_version=1).status_code == 409
    refreshed = revise(client, kept, use_current_profile=True, profile_version=2)
    assert refreshed.status_code == 200
    assert refreshed.json['data']['creator']['upi_id'] == 'creator@bank'
    text = pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert 'Example branch' in text and 'creator@bank' in text
    assert 'creator@bank' not in pdf_text(client.get('/api/invoices/' + row['id'] + '/revisions/2/pdf'))


def test_sent_and_paid_invoices_keep_ledger_and_reject_total_below_receipts(client):
    save_profile(client)
    row = issue(client, create(client))
    path = '/api/invoices/' + row['id'] + '/actions'
    row = client.post(path, json=dict(action='sent', version=row['version'], date=today().isoformat())).json
    stale = copy.deepcopy(row)
    row = client.post(path, json=dict(action='payment', version=row['version'], payment_id=str(uuid.uuid4()),
                                    amount='10000', withheld='2000', date=today().isoformat(), reference='Bank')).json
    assert row['status'] == 'paid'
    assert revise(client, stale).status_code == 409
    too_low = draft_data(items=[dict(description='Corrected reel', quantity=1, unit_price='11999')])
    assert revise(client, row, too_low).status_code == 400
    edited = revise(client, row).json
    assert edited['state'] == 'sent' and edited['status'] == 'paid'
    assert edited['data']['payments'] == row['data']['payments']
    assert edited['data']['sent_date'] == row['data']['sent_date']
    raised = revise(client, edited, draft_data(items=[dict(description='Corrected reel', quantity=1, unit_price='13000')])).json
    assert raised['balance'] == 100000 and raised['status'] == 'part_paid'
    assert (raised['cash_received'], raised['withheld']) == (1000000, 200000)


@pytest.mark.parametrize('changes,error', [
    ({'client_name': ''}, 'client name'),
    ({'items': [dict(description='', quantity=1, unit_price='100')]}, 'description'),
    ({'invoice_date': '2027-04-01', 'publication_date': ''}, 'financial year'),
    ({'invoice_date': '2026-11-21'}, 'reason'),
    ({'tax_mode': 'igst', 'tax_rate': '18'}, 'GST registration'),
    ({'include_signature': True}, 'signature'),
])
def test_revisions_validate_generated_details(client, changes, error):
    save_profile(client)
    row = issue(client, create(client))
    response = revise(client, row, draft_data(**changes))
    assert response.status_code == 400 and error in response.json['error']
    assert client.get('/api/invoices/' + row['id']).json == row


def test_review_states_and_noop(client, sandbox):
    save_profile(client)
    draft = create(client)
    assert revise(client, draft).status_code == 409
    row = issue(client, draft)
    assert revise(client, row, reviewed=False).status_code == 400
    assert revise(client, row, row['data']).json == row
    assert not sandbox.extensions['store'].one('SELECT * FROM invoice_revisions')
    voided = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(
        action='void', version=row['version'], reason='Cancelled')).json
    assert revise(client, voided).status_code == 409


def test_render_failure_and_concurrent_edits_are_atomic(client, sandbox):
    save_profile(client)
    row = issue(client, create(client))
    service = sandbox.extensions['invoices']
    body = dict(version=row['version'], data=draft_data(description_note='Updated'), reviewed=True)
    original_pdf = client.get('/api/invoices/' + row['id'] + '/pdf').data
    with patch('replylane.invoices.render_pdf', side_effect=RuntimeError('renderer failure')):
        with pytest.raises(RuntimeError):
            service.revise(row['id'], body)
    assert client.get('/api/invoices/' + row['id']).json == row
    assert client.get('/api/invoices/' + row['id'] + '/pdf').data == original_pdf
    assert not sandbox.extensions['store'].one('SELECT * FROM invoice_revisions')
    def attempt(_):
        try:
            return service.revise(row['id'], body)['data']['revision']
        except InvoiceError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [2, 409]
    assert len(sandbox.extensions['store'].all('SELECT * FROM invoice_revisions')) == 1


def test_import_metadata_and_reversed_payments_are_preserved(client):
    save_profile(client)
    imported = client.post('/api/invoices/import', json=dict(reviewed=True, profile_version=1, invoices=[dict(
        id=str(uuid.uuid4()), number='OLD/123', data=draft_data(), source_reference='Reviewed source',
        creator_extras={'phone': '123456789', 'upi_id': 'original@bank'})])).json['invoices'][0]
    updated = revise(client, imported).json
    assert updated['payment_confirmed'] is False
    assert updated['data']['import_info'] == imported['data']['import_info']
    assert updated['data']['creator'] == imported['data']['creator']
    path = '/api/invoices/' + imported['id'] + '/actions'
    pid = str(uuid.uuid4())
    paid = client.post(path, json=dict(action='payment', version=updated['version'], payment_id=pid,
        amount='12000', withheld='0', date=today().isoformat(), reference='Transfer')).json
    reversed_row = client.post(path, json=dict(action='reverse_payment', version=paid['version'], payment_id=pid, reason='Correction')).json
    lower = revise(client, reversed_row, draft_data(items=[dict(description='Reel', quantity=1, unit_price='10000')])).json
    assert lower['balance'] == 1000000 and lower['data']['payments'] == reversed_row['data']['payments']


def test_revision_auth_and_csrf(live, client):
    unauth = live.test_client()
    assert unauth.get('/api/invoices/test/revisions/1/pdf').status_code == 401
    assert unauth.post('/api/invoices/test/revise', json={}).status_code in (401,403)
    save_profile(client)
    row = issue(client, create(client))
    client.environ_base.pop('HTTP_X_CSRF_TOKEN')
    assert revise(client, row).status_code == 403
