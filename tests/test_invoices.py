import base64
import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader

from replylane.invoices import InvoiceError, clean_draft, fiscal_year, today, totals


def profile_data(version=0, **updates):
    data = dict(version=version, legal_name='Example Creator', display_name='Shivangi',
                address='Example studio\nNew Delhi, India', email='creator@example.com', pan='ABCDE1234F',
                gst_status='not_registered', gstin='', account_name='Example Creator', bank_name='Example Bank',
                account_number='1234567890', ifsc='ABCD0123456', prefix='SM',
                series=dict(fiscal_year='2026-27', next_number=7, confirmed=True))
    data.update(updates)
    return data


def draft_data(**updates):
    data = dict(campaign='Skincare reel', client_name='Example Agency Private Limited',
                client_address='Example building\nNew Delhi, India', client_gstin='',
                publication_date='2026-11-20', invoice_date='2026-11-20', due_date='', date_reason='',
                items=[dict(description='Non Collab Reel', quantity=1, unit_price='12000')],
                tax_mode='none', tax_rate='0', tax_inclusive=False,
                include_signature=False, show_campaign=False, show_terms=False,
                source='Private brand brief', terms='Payment within 30 days of publication.', description_note='')
    data.update(updates)
    return data


def save_profile(client, **updates):
    response = client.put('/api/invoices/profile', json=profile_data(**updates))
    assert response.status_code == 200, response.json
    return response.json


def create(client, data=None, invoice_id=None):
    response = client.post('/api/invoices/batch', json={'drafts': [{'id': invoice_id or str(uuid.uuid4()), 'data': data or draft_data()}]})
    assert response.status_code == 200, response.json
    return response.json['invoices'][0]


def issue(client, row, profile_version=1):
    response = client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=row['version'], profile_version=profile_version, reviewed=True))
    assert response.status_code == 200, response.json
    return response.json


def pdf_text(response):
    assert response.status_code == 200
    return '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(response.data)).pages)


def signature(color='black'):
    image = Image.new('RGBA', (300, 90), 'white')
    ImageDraw.Draw(image).text((20, 30), 'SAMPLE SIGNATURE', fill=color)
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def test_drafts_do_not_consume_numbers_and_survive_new_app(client, sandbox):
    save_profile(client)
    row = create(client)
    assert row['number'] is None
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7
    from replylane.web import create_app
    restarted = create_app(sandbox.extensions['settings'], start_worker=False).test_client()
    assert restarted.get('/api/invoices/' + row['id']).json['data']['source'] == 'Private brand brief'
    assert 'DRAFT' in pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7


def test_batch_is_atomic_and_creation_retry_is_idempotent(client):
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    body = {'drafts': [{'id': ids[0], 'data': draft_data()}, {'id': ids[1], 'data': draft_data(items=[])}]}
    assert client.post('/api/invoices/batch', json=body).status_code == 400
    assert not client.get('/api/invoices').json['invoices']
    body['drafts'][1]['data'] = draft_data(campaign='Second reel')
    for _ in range(2):
        assert client.post('/api/invoices/batch', json=body).status_code == 200
    assert len(client.get('/api/invoices').json['invoices']) == 2


def test_missing_fields_and_tax_status_block_issuance(client):
    row = create(client, draft_data(client_name=''))
    response = client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=1, profile_version=0, reviewed=True))
    assert response.status_code == 400 and 'creator profile' in response.json['error']
    save_profile(client)
    response = client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=1, profile_version=1, reviewed=True))
    assert response.status_code == 400 and 'client name' in response.json['error']
    row = create(client, draft_data(tax_mode='igst', tax_rate='18'))
    response = client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=1, profile_version=1, reviewed=True))
    assert response.status_code == 400 and 'GST registration' in response.json['error']
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7


def test_profile_and_draft_conflicts_are_detected(client):
    save_profile(client)
    assert client.put('/api/invoices/profile', json=profile_data()).status_code == 409
    row = create(client)
    update = client.put('/api/invoices/' + row['id'], json={'version': 1, 'data': draft_data(campaign='Updated')})
    assert update.status_code == 200 and update.json['version'] == 2
    assert client.put('/api/invoices/' + row['id'], json={'version': 1, 'data': draft_data()}).status_code == 409
    assert client.post('/api/invoices/' + row['id'] + '/issue', json=dict(version=2, profile_version=0, reviewed=True)).status_code == 409


def test_issue_retries_and_concurrent_calls_never_reuse_numbers(client, sandbox):
    save_profile(client)
    rows = [create(client, draft_data(campaign='Campaign ' + str(i))) for i in range(4)]
    service = sandbox.extensions['invoices']
    body = dict(version=1, profile_version=1, reviewed=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        result = list(pool.map(lambda row: service.issue(row['id'], body), rows + [rows[0]]))
    assert len({r['number'] for r in result}) == 4
    assert result[0]['number'] == result[-1]['number']
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 11
    assert client.put('/api/invoices/' + rows[0]['id'], json={'version': 2, 'data': draft_data()}).status_code == 409


def test_render_failure_rolls_back_number_and_invoice(client, sandbox):
    save_profile(client)
    row = create(client)
    with patch('replylane.invoices.render_pdf', side_effect=RuntimeError('test renderer failure')):
        with pytest.raises(RuntimeError):
            sandbox.extensions['invoices'].issue(row['id'], dict(version=1, profile_version=1, reviewed=True))
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7
    assert client.get('/api/invoices/' + row['id']).json['state'] == 'draft'


def test_pdf_content_and_creator_snapshot_are_immutable(client):
    save_profile(client)
    row = issue(client, create(client))
    assert row['number'] == 'SM/2026-27/07'
    first = client.get('/api/invoices/' + row['id'] + '/pdf')
    text = pdf_text(first)
    assert 'Example Creator' in text and 'Non Collab Reel' in text and '₹12,000.00' in text
    assert 'SANDBOX SAMPLE' in text and 'Private brand brief' not in text
    assert 'Payment within' not in text and 'Skincare reel' not in text
    assert 'Shivangi' in first.headers['Content-Disposition']
    assert first.headers['Cache-Control'] == 'no-store'
    save_profile(client, version=1, legal_name='Changed name', account_number='9999999999', series=None)
    second = client.get('/api/invoices/' + row['id'] + '/pdf')
    assert first.data == second.data
    assert client.get('/api/invoices/' + row['id']).json['data']['creator']['legal_name'] == 'Example Creator'


def test_signature_upload_snapshot_replacement_and_validation(client):
    save_profile(client)
    assert client.post('/api/invoices/profile/signature', data={'version': '1', 'signature': (io.BytesIO(b'<svg>unsafe</svg>'), 'signature.png')}).status_code == 400
    uploaded = client.post('/api/invoices/profile/signature', data={'version': '1', 'signature': (io.BytesIO(signature()), 'signature.png')})
    assert uploaded.status_code == 200 and uploaded.json['has_signature']
    row = issue(client, create(client, draft_data(include_signature=True)), profile_version=2)
    snapshot = client.get('/api/invoices/' + row['id'] + '/signature').data
    assert client.delete('/api/invoices/profile/signature', json={'version': 2}).status_code == 200
    assert client.get('/api/invoices/profile/signature').status_code == 404
    assert client.get('/api/invoices/' + row['id'] + '/signature').data == snapshot
    doc = PdfReader(io.BytesIO(client.get('/api/invoices/' + row['id'] + '/pdf').data))
    assert len(doc.pages[0].images) == 1


def test_sensitive_data_is_encrypted_and_not_in_general_state(client, sandbox):
    save_profile(client)
    row = issue(client, create(client))
    db = sandbox.extensions['store']
    raw = db.one('SELECT payload,pdf FROM invoices WHERE id=?', (row['id'],))
    for value in ('Private brand brief', 'ABCDE1234F', '1234567890'):
        assert value.encode() not in raw['payload']
        assert value.encode() not in raw['pdf']
        assert value not in client.get('/api/state').text
        assert value not in client.get('/api/invoices').text
    assert not raw['pdf'].startswith(b'%PDF')
    assert b'1234567890' not in db.one('SELECT payload FROM invoice_profile')['payload']


def test_payments_withholding_partial_balance_reversal_and_void(client):
    save_profile(client)
    row = issue(client, create(client, draft_data(due_date=(today()-timedelta(days=1)).isoformat(), invoice_date=(today()-timedelta(days=2)).isoformat(), publication_date='')))
    assert row['overdue']
    path = '/api/invoices/' + row['id'] + '/actions'
    pid = str(uuid.uuid4())
    payload = dict(action='payment', version=row['version'], payment_id=pid, amount='5000', withheld='1000', date=today().isoformat(), reference='Example transfer')
    partial = client.post(path, json=payload)
    assert partial.status_code == 200, partial.json
    assert partial.json['status'] == 'part_paid' and partial.json['balance'] == 600000
    assert partial.json['cash_received'] == 500000 and partial.json['withheld'] == 100000
    assert client.post(path, json=payload).json['version'] == partial.json['version']
    assert client.post(path, json=dict(action='void', version=partial.json['version'], reason='Correction')).status_code == 400
    too_much = dict(payload, version=partial.json['version'], payment_id=str(uuid.uuid4()), amount='7000', withheld='0')
    assert client.post(path, json=too_much).status_code == 400
    paid = client.post(path, json=dict(too_much, amount='6000')).json
    assert paid['status'] == 'paid' and paid['balance'] == 0 and not paid['overdue']
    for payment in paid['data']['payments']:
        paid = client.post(path, json=dict(action='reverse_payment', version=paid['version'], payment_id=payment['id'], reason='Test reversal')).json
    voided = client.post(path, json=dict(action='void', version=paid['version'], reason='Reissued with correct billing details'))
    assert voided.status_code == 200 and voided.json['state'] == 'void'
    assert 'Voided invoice. Do not pay.' in pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 8


def test_number_series_cannot_go_backwards_and_fiscal_year_needs_setup(client):
    save_profile(client)
    row = issue(client, create(client))
    response = client.put('/api/invoices/profile', json=profile_data(version=1))
    assert response.status_code == 400
    next_year = create(client, draft_data(publication_date='2027-04-01', invoice_date='2027-04-01'))
    response = client.post('/api/invoices/' + next_year['id'] + '/issue', json=dict(version=1, profile_version=1, reviewed=True))
    assert response.status_code == 400 and '2027-28' in response.json['error']
    assert fiscal_year('2027-03-31') == '2026-27' and fiscal_year('2027-04-01') == '2027-28'


@pytest.mark.parametrize('amount,rate,inclusive,expected', [('100','18',False,11800),('118','18',True,11800),('0.03','18',False,4),('7000','18',True,700000)])
def test_integer_money_tax_rounding(amount, rate, inclusive, expected):
    d = clean_draft(draft_data(items=[dict(description='Reel',quantity=1,unit_price=amount)], tax_mode='cgst_sgst', tax_rate=rate, tax_inclusive=inclusive))
    result = totals(d)
    assert result['total'] == expected
    assert result['subtotal'] + result['tax'] == result['total']
    assert result['cgst'] + result['sgst'] == result['tax']


@pytest.mark.parametrize('changes', [dict(items=[]), dict(items=[dict(description='x',quantity=True,unit_price='1')]),dict(items=[dict(description='x',quantity=1,unit_price='NaN')]),dict(items=[dict(description='x',quantity=1,unit_price='1.001')]),dict(invoice_date='2026-02-31'),dict(tax_rate='18',tax_mode='none'),dict(include_signature='true')])
def test_invalid_financial_payloads_are_rejected(changes):
    with pytest.raises(InvoiceError):
        clean_draft(draft_data(**changes))


def test_dates_require_reason_and_review_confirmation(client):
    save_profile(client)
    row = create(client, draft_data(invoice_date='2026-11-21'))
    path = '/api/invoices/' + row['id'] + '/issue'
    assert client.post(path, json=dict(version=1,profile_version=1,reviewed=False)).status_code == 400
    assert 'reason' in client.post(path,json=dict(version=1,profile_version=1,reviewed=True)).json['error']


def test_invoice_routes_use_existing_auth_and_csrf(live, client, sandbox):
    unauth = live.test_client()
    for route in ('/api/invoices','/api/invoices/profile','/api/invoices/profile/signature','/api/invoices/anything/pdf','/api/invoices/anything/signature'):
        assert unauth.get(route, base_url='https://localhost').status_code == 401
    assert sandbox.test_client().put('/api/invoices/profile',json=profile_data()).status_code == 403
    assert client.put('/api/invoices/profile',json=profile_data(),headers={'Origin':'https://other.example'}).status_code == 403
    assert unauth.post('/api/invoices/import', json={}, base_url='https://localhost').status_code in (401, 403)
    assert sandbox.test_client().post('/api/invoices/import', json={}).status_code == 403
    assert client.post('/api/invoices/import', json={}, headers={'Origin':'https://other.example'}).status_code == 403


def historical(number='SM/2026-27/GS-01', **data):
    return dict(id=str(uuid.uuid4()), number=number, data=draft_data(**data),
                source_reference='https://example.com/existing-invoice',
                creator_extras={'phone': '+91 9000000000', 'bank_branch': 'Example branch', 'upi_id': 'sample@example'})


def import_records(client, entries, **updates):
    body = dict(invoices=entries, reviewed=True, profile_version=1)
    body.update(updates)
    return client.post('/api/invoices/import', json=body)


def test_import_preserves_legacy_numbers_dates_and_next_number(client):
    save_profile(client)
    entries = [historical('SM/2026-27/GS-01'), historical('SM/2026-27/LM-01', invoice_date='2026-10-17', publication_date=''), historical('SM/2026-27/04')]
    response = import_records(client, entries)
    assert response.status_code == 200, response.json
    rows = response.json['invoices']
    assert [r['number'] for r in rows] == [e['number'] for e in entries]
    assert rows[1]['invoice_date'] == '2026-10-17'
    assert all(r['imported'] and not r['payment_confirmed'] and r['status'] == 'payment_unknown' for r in rows)
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7
    content = pdf_text(client.get('/api/invoices/' + rows[1]['id'] + '/pdf'))
    assert all(value in content for value in ('SM/2026-27/LM-01', '17 October 2026', 'Imported copy', 'Example branch', 'sample@example'))
    assert issue(client, create(client))['number'] == 'SM/2026-27/07'


def test_import_retry_preserves_pdf_payments_and_profile_snapshot(client):
    save_profile(client)
    entry = historical()
    row = import_records(client, [entry]).json['invoices'][0]
    path = '/api/invoices/' + row['id']
    original_pdf = client.get(path + '/pdf').data
    updated = client.post(path + '/actions', json=dict(action='payment', version=row['version'], payment_id=str(uuid.uuid4()), amount='5000', withheld='0', date=today().isoformat(), reference='Historical receipt')).json
    assert updated['status'] == 'part_paid' and updated['payment_confirmed']
    save_profile(client, version=1, legal_name='Updated creator')
    retry = import_records(client, [entry], profile_version=2)
    assert retry.status_code == 200
    assert retry.json['invoices'][0]['cash_received'] == 500000
    assert retry.json['invoices'][0]['data']['creator']['legal_name'] == 'Example Creator'
    assert client.get(path + '/pdf').data == original_pdf
    assert len(client.get('/api/invoices').json['invoices']) == 1


def test_import_conflicts_roll_back_entire_batch(client):
    save_profile(client)
    existing = historical()
    assert import_records(client, [existing]).status_code == 200
    fresh = historical('SM/2026-27/15')
    duplicate_number = historical(existing['number'])
    response = import_records(client, [fresh, duplicate_number])
    assert response.status_code == 409
    assert len(client.get('/api/invoices').json['invoices']) == 1
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 7
    existing['data']['items'][0]['unit_price'] = '100'
    assert import_records(client, [existing]).status_code == 409


def test_import_advances_number_only_when_needed_and_rolls_back_invalid_year(client):
    save_profile(client)
    assert import_records(client, [historical('SM/2026-27/09')]).status_code == 200
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 10
    assert import_records(client, [historical('SM/2025-26/11')]).status_code == 400
    assert len(client.get('/api/invoices').json['invoices']) == 1
    assert client.get('/api/invoices/profile').json['series'][0]['next_number'] == 10


def test_imported_balances_need_confirmation_before_overdue_status(client):
    save_profile(client)
    date = (today() - timedelta(days=3)).isoformat()
    entry = historical(invoice_date=date, publication_date='', due_date=date)
    row = import_records(client, [entry]).json['invoices'][0]
    assert row['payment_confirmed'] is False and row['overdue'] is False
    path = '/api/invoices/' + row['id'] + '/actions'
    confirmed = client.post(path, json=dict(action='confirm_unpaid', version=row['version']))
    assert confirmed.status_code == 200
    assert confirmed.json['payment_confirmed'] and confirmed.json['overdue']
    assert confirmed.json['status'] == 'issued'
    assert client.post(path, json=dict(action='confirm_unpaid', version=confirmed.json['version'])).status_code == 409


@pytest.mark.parametrize('changes,status', [({'reviewed':False},400), ({'profile_version':0},409), ({'invoices':[]},400)])
def test_import_requires_review_profile_version_and_records(client, changes, status):
    save_profile(client)
    assert import_records(client, [historical()], **changes).status_code == status
    assert not client.get('/api/invoices').json['invoices']


@pytest.mark.parametrize('data', [dict(client_address=''), dict(invoice_date=''), dict(items=[]), dict(include_signature=True), dict(tax_mode='igst',tax_rate='18')])
def test_import_rejects_incomplete_or_invalid_records(client, data):
    save_profile(client)
    assert import_records(client, [historical(**data)]).status_code == 400
    assert not client.get('/api/invoices').json['invoices']


def test_instagram_disconnect_keeps_invoices_and_profile(client):
    save_profile(client)
    row = issue(client, create(client))
    assert client.post('/api/connection/disconnect', json={'confirm':'disconnect'}).status_code == 200
    assert client.get('/api/invoices/' + row['id']).status_code == 200
    assert client.get('/api/invoices/profile').json['legal_name'] == 'Example Creator'


def test_archive_restore_and_mark_sent_do_not_send_anything(client):
    save_profile(client)
    row = create(client)
    path = '/api/invoices/' + row['id'] + '/actions'
    archived = client.post(path,json=dict(action='archive',version=1)).json
    restored = client.post(path,json=dict(action='restore',version=archived['version'])).json
    assert restored['state'] == 'draft' and restored['number'] is None
    issued = issue(client, restored)
    sent = client.post(path,json=dict(action='sent',version=issued['version'],date=today().isoformat())).json
    assert sent['state'] == 'sent' and sent['data']['sent_date'] == today().isoformat()


def test_long_invoice_renders_all_lines_across_pages(client):
    save_profile(client)
    items=[dict(description='Item %02d. ' % i + 'Detailed reel deliverable and usage permission. '*12,quantity=1,unit_price='1') for i in range(20)]
    row = create(client,draft_data(items=items,show_terms=True,terms='Payment terms\n'+'Agency confirmation required. '*40))
    row = issue(client,row)
    response=client.get('/api/invoices/'+row['id']+'/pdf')
    reader=PdfReader(io.BytesIO(response.data))
    text='\n'.join(p.extract_text() for p in reader.pages)
    assert len(reader.pages)>1
    assert all('Item %02d.' % i in text for i in range(20))


def test_unbounded_address_and_item_lines_are_rejected_before_rendering(client):
    with pytest.raises(InvoiceError):
        clean_draft(draft_data(client_address='line\n' * 21))
    with pytest.raises(InvoiceError):
        clean_draft(draft_data(items=[dict(description='line\n' * 21,quantity=1,unit_price='1')]))
    assert client.put('/api/invoices/profile',json=profile_data(address='line\n' * 21)).status_code == 400
