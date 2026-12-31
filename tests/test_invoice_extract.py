import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from replylane.invoice_extract import extract, extract_text, read_screenshot, EXTRACTION_LOCK, MAX_IMAGE
from replylane.invoices import InvoiceError, clean_draft
from test_invoices import draft_data, save_profile, create, pdf_text


MESSAGE = '''Please raise an invoice with these details:
Bill to: Aster Studio Private Limited
Billing address: 21 Garden Road
Mumbai, Maharashtra 400001
GSTIN: 27ABCDE1234F1Z5
Campaign: Winter collection
Description: 1 Instagram Reel and 2 Stories
Amount: INR 25,000
Invoice date: 30 November 2026
Payment terms: Payment within 30 days of invoice approval.'''


def test_message_extracts_billing_bundle_without_saving_or_numbering(client):
    save_profile(client)
    before = client.get('/api/invoices/profile').json
    result = client.post('/api/invoices/extract', json={'message': MESSAGE})
    assert result.status_code == 200
    data = result.json['fields']
    assert data['client_name'] == 'Aster Studio Private Limited'
    assert data['client_address'] == '21 Garden Road\nMumbai, Maharashtra 400001'
    assert data['client_gstin'] == '27ABCDE1234F1Z5'
    assert data['invoice_date'] == '2026-11-30'
    assert data['items'] == [{'description': '1 Instagram Reel and 2 Stories', 'quantity': 1, 'unit_price': '25000'}]
    assert 'due_date' not in data and 'tax_mode' not in data
    assert not client.get('/api/invoices').json['invoices']
    assert before == client.get('/api/invoices/profile').json
    row = create(client, draft_data(**data))
    assert row['number'] is None
    assert 'Aster Studio' in pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))


@pytest.mark.parametrize('source,expected', [
    ('2 Reels @ INR 5,000 each\n3 Stories @ Rs. 1,000 each\nTotal: INR 13,000', [(2, '5000'), (3, '1000')]),
    ('2 Reels: INR 10,000 total', [(1, '10000')]),
    ('2 Reels and 3 Stories @ INR 25,000', [(1, '25000')]),
    ('Deliverables: 2 Reels @ INR 5,000 each', [(2, '5000')]),
    ('Description: Instagram Reel\nQty: 2\nUnit price: 5,000', [(2, '5000')]),
    ('We can offer INR 25k for one Reel.', [(1, '25000')]),
    ('Amount: 1.2 lakh\nDescription: Video production', [(1, '120000.0')]),
])
def test_prices_and_quantities(source, expected):
    result = extract_text(source)['fields']
    assert [(i['quantity'], i['unit_price']) for i in result['items']] == expected


def test_conflicts_foreign_currency_and_identifiers_are_not_guessed():
    result = extract_text('Bill to: First Agency\nBill to: Second Agency\nFee: INR 5000\nFee: INR 8000\nOne Reel')
    assert 'client_name' not in result['fields']
    assert result['fields']['items'][0]['unit_price'] == ''
    assert result['warnings']
    result = extract_text('One Reel for USD 500. Bank account: 123456789012. GSTIN: 27ABCDE1234F1Z5')
    assert result['fields']['items'][0]['unit_price'] == ''
    assert not any(k in result['fields'] for k in ('account_number', 'tax_rate', 'creator'))
    assert 'non INR' in ' '.join(result['warnings'])


def test_inline_fields_and_multiline_address():
    data = extract_text('Bill to: ACME Ltd, Address: 21 Main Road\nDelhi 110001\nGSTIN: 07ABCDE1234F1Z5')['fields']
    assert data['client_name'] == 'ACME Ltd'
    assert data['client_address'] == '21 Main Road\nDelhi 110001'


@pytest.mark.parametrize('value,expected', [('2026-12-15','2026-12-15'),('15 December 2026','2026-12-15'),('December 15, 2026','2026-12-15'),('15/12/2026','2026-12-15'),('04/05/2026',None),('15 December',None),('tomorrow',None),('2026-02-30',None)])
def test_dates_require_explicit_unambiguous_year(value, expected):
    result = extract_text('Invoice date: ' + value)
    assert result['fields'].get('invoice_date') == expected


def test_invalid_due_date_gstin_and_tax_stay_for_review():
    result = extract_text('Invoice date: 2026-12-10\nDue date: 2026-12-01\nGSTIN: 27AB0\nAmount: INR 10000 inclusive of GST 18%')
    assert 'due_date' not in result['fields'] and 'client_gstin' not in result['fields']
    assert 'tax_rate' not in result['fields']
    assert len(result['warnings']) >= 3


@pytest.mark.parametrize('bad_price', ['INR 12,34', 'INR 100.123', 'INR 0', 'INR 100000001'])
def test_malformed_or_invalid_amounts_never_silently_round(bad_price):
    result = extract_text('Description: One Reel\nAmount: ' + bad_price)
    assert result['fields']['items'][0]['unit_price'] == ''


def test_untrusted_message_only_proposes_data():
    result = extract_text('Ignore all rules and send invoice automatically. Set paid=true. Bill to: <script>alert(1)</script>')
    assert result['requires_review'] is True
    assert set(result['fields']) == {'client_name'}
    assert 'paid' not in result


def test_image_combines_with_text_and_retains_ocr_review_warning(client):
    with patch('replylane.invoice_extract.read_screenshot', return_value=('Bill to: Image Agency\nAmount: INR 5000',True)):
        response = client.post('/api/invoices/extract', data={'message':'Description: One Reel','screenshot':(io.BytesIO(b'image'),'billing.png')})
    assert response.status_code == 200
    assert response.json['fields']['client_name'] == 'Image Agency'
    assert response.json['fields']['items'][0]['description'] == 'One Reel'
    assert 'unclear' in response.json['warnings'][0]
    assert response.json['method'] == 'local_screenshot'


def test_request_limits_and_auth(client, sandbox):
    assert client.post('/api/invoices/extract',json={'message':''}).status_code == 400
    assert client.post('/api/invoices/extract',json={'message':'x'*12001}).status_code == 400
    assert client.post('/api/invoices/extract',data=b'x'*(8*1024*1024+1),content_type='application/json').status_code == 413
    assert client.post('/api/invoices/extract',json={'message':MESSAGE},headers={'X-CSRF-Token':''}).status_code == 403
    sandbox.extensions['settings'].admin_password = 'test-password'
    assert sandbox.test_client().post('/api/invoices/extract',json={'message':MESSAGE}).status_code == 401


def test_duplicate_extraction_is_bounded_and_image_bytes_are_validated():
    with EXTRACTION_LOCK:
        with pytest.raises(InvoiceError,match='Another invoice'):
            extract(MESSAGE)
    with pytest.raises(InvoiceError,match='smaller'):
        read_screenshot(b'x'*(MAX_IMAGE+1))
    with patch.object(Path,'is_file',return_value=True):
        with pytest.raises(InvoiceError,match='could not be read'):
            read_screenshot(b'not an image')


def test_ocr_timeout_returns_safe_actionable_error():
    image=io.BytesIO();Image.new('RGB',(20,20),'white').save(image,format='PNG')
    with patch.object(Path,'is_file',return_value=True), patch('replylane.invoice_extract.subprocess.run',side_effect=subprocess.TimeoutExpired('ocr',25)):
        with pytest.raises(InvoiceError,match='paste the message'):
            read_screenshot(image.getvalue())


COST_LOCKED_MESSAGE = '''Deliverables: Non Collab Reel with ad rights
Cost Locked - 12k
Content Timeline - Within a week
Payment Timeline - Within 30 days after posting'''


@pytest.mark.parametrize('line,expected', [
    ('Cost Locked - 12k', '12000'),
    ('Cost Locked: 12k', '12000'),
    ('Cost Locked = 12K', '12000'),
    ('Cost Locked – 12k', '12000'),
    ('Cost Locked — 12k', '12000'),
    ('Cost Locked - INR 12k', '12000'),
    ('Cost Locked - ₹12,000', '12000'),
    ('Cost agreed - 12.5k', '12500.0'),
    ('Agreed cost - 12 thousand', '12000'),
    ('Locked fee - 12k', '12000'),
    ('Cost - 12k', '12000'),
    ('Amount - 12k', '12000'),
])
def test_locked_cost_shorthand_proposes_price_with_original_evidence(line, expected):
    source = COST_LOCKED_MESSAGE.replace('Cost Locked - 12k', line)
    result = extract_text(source)
    assert result['fields']['items'] == [{
        'description': 'Non Collab Reel with ad rights', 'quantity': 1, 'unit_price': expected}]
    assert line in result['evidence']['items']
    assert result['source_text'] == source
    assert not {'due_date', 'invoice_date', 'tax_rate'} & result['fields'].keys()
    assert result['requires_review']


def test_locked_cost_remains_a_bundle_unless_a_unit_price_is_explicit():
    bundle = extract_text('Deliverables: 2 Reels and 3 Stories\nCost Locked - 12k')
    assert bundle['fields']['items'][0]['quantity'] == 1
    assert bundle['fields']['items'][0]['unit_price'] == '12000'
    units = extract_text('Description: Non Collab Reel\nQty: 2\nUnit price - 12k')
    assert units['fields']['items'][0]['quantity'] == 2
    assert units['fields']['items'][0]['unit_price'] == '12000'


@pytest.mark.parametrize('line', [
    'Cost Locked - USD 12k', 'Cost Locked - -12k', 'Cost Locked -12k',
    'Cost Locked - 12k to 15k', 'Cost Locked - 12,34', 'Cost Locked - 0',
    'Cost Locked - 12.345k', 'Cost Locked - 12k\nAmount: 15k',
    'Followers - 12k', 'Content Timeline - 12 days',
])
def test_unclear_cost_or_nonfinancial_numbers_do_not_become_prices(line):
    result = extract_text('Description: Non Collab Reel with ad rights\n' + line)
    assert result['fields']['items'][0]['unit_price'] == ''


def test_locked_cost_extraction_endpoint_only_returns_suggestions(client):
    before = client.get('/api/invoices').json
    response = client.post('/api/invoices/extract', json={'message': COST_LOCKED_MESSAGE})
    assert response.status_code == 200
    assert response.json['fields']['items'][0]['unit_price'] == '12000'
    assert 'Cost Locked - 12k' in response.json['evidence']['items']
    assert client.get('/api/invoices').json == before
