"""Monthly licence fees and compact legal entity contact details."""
from decimal import Decimal

import pytest

from replylane.invoice_extract import extract_text
from replylane.invoices import clean_draft, totals
from test_invoices import draft_data


MESSAGE = '''15nov- 15jan (2 months) we need to play it -- as per social tweebs your ad rights renewal were 7k/month

Theater Apparel Pvt. Ltd. 1st Floor, Plot No 33 Industrial Area Phase 1 Chandigarh, 160002 Phone: 6000000000 GST: 04AAJCT9124A4ZK'''


@pytest.mark.parametrize('message', [MESSAGE, MESSAGE.replace('\n\n', '\n')])
def test_renewal_message_extracts_entity_address_and_monthly_item(message):
    result = extract_text(message)
    fields = result['fields']
    assert fields['client_name'] == 'Theater Apparel Pvt. Ltd.'
    assert fields['client_address'] == '1st Floor, Plot No 33 Industrial Area Phase 1 Chandigarh, 160002'
    assert fields['client_gstin'] == '04AAJCT9124A4ZK'
    assert fields['items'] == [{'description': 'ad rights renewal (per month), 15nov to 15jan',
                               'quantity': 2, 'unit_price': '7000'}]
    assert totals(clean_draft(draft_data(**fields)))['total'] == 1400000
    assert MESSAGE.splitlines()[0] in result['evidence']['items']
    assert result['source_text'] == message and result['requires_review']
    assert not {'invoice_date', 'due_date', 'publication_date', 'tax_rate', 'tax_mode', 'creator', 'paid'} & fields.keys()


@pytest.mark.parametrize('rate', ['7k/month', '7k / month', '7k per month', '₹7,000/month', 'INR 7000 per month', 'seven thousand per month'])
@pytest.mark.parametrize('duration', ['2 months', 'two months'])
def test_monthly_rates_use_stated_duration(rate, duration):
    result = extract_text('Ad rights renewal for '+duration+' at '+rate)
    item = result['fields']['items'][0]
    assert (item['quantity'], Decimal(item['unit_price'])) == (2, Decimal(7000))
    assert 'per month' in item['description']


@pytest.mark.parametrize('duration', ['', '15nov to 15jan', '2 or 3 months', '2-3 months',
                                      'about 2 months', '2.5 months', '-2 months', '0 months',
                                      'two or three months', 'twenty one months or 3 months'])
def test_unclear_duration_never_becomes_a_one_month_or_guessed_total(duration):
    result = extract_text('Ad rights renewal for '+duration+' at ₹7k/month')
    assert not result['fields'].get('items', [{}])[0].get('unit_price')
    assert 'monthly rate' in ' '.join(result['warnings']).lower()


def test_full_month_count_and_bundle_meaning():
    monthly = extract_text('Usage rights for twenty one months at 1k/month')['fields']['items'][0]
    assert monthly['quantity'] == 21
    bundled = extract_text('Ad rights renewal for 2 months at 14k total')['fields']['items'][0]
    assert bundled['quantity'] == 1 and bundled['unit_price'] == '14000'


@pytest.mark.parametrize('fee', ['USD 700/month', '7k or 8k/month', 'around 7k/month', '-7k/month', '7.555k/month'])
def test_unconfirmed_monthly_fee_is_not_used(fee):
    result = extract_text('Ad rights renewal for 2 months at '+fee)
    assert not result['fields'].get('items', [{}])[0].get('unit_price')


@pytest.mark.parametrize('company', ['Theater Apparel Pvt. Ltd.', 'Example Private Limited', 'Example LLP', 'Example Ltd', 'Example LLC'])
@pytest.mark.parametrize('separator', [' ', '\n'])
def test_unlabelled_billing_contact_block(company, separator):
    result = extract_text(company+separator+'1st Floor, 33 Industrial Road, Chandigarh 160002 Phone: 6000000000 GST: 04AAJCT9124A4ZK')
    assert result['fields']['client_name'] == company
    assert result['fields']['client_address'] == '1st Floor, 33 Industrial Road, Chandigarh 160002'
    assert '6000000000' not in str(result['fields'])


@pytest.mark.parametrize('source', [
    'Bank name: Example Ltd 1st Floor, 33 Industrial Road, Chandigarh 160002',
    'Creator: Example Ltd 1st Floor, 33 Industrial Road, Chandigarh 160002',
    'Please ask Example Ltd 1st Floor, 33 Industrial Road, Chandigarh 160002',
    'We worked with Example Ltd 1st Floor, 33 Industrial Road, Chandigarh 160002',
    'Example Ltd Phone: 6000000000 GST: 04AAJCT9124A4ZK',
    'Example Ltd offered a deal worth 160002',
])
def test_bank_creator_and_prose_are_not_billing_contact_blocks(source):
    fields = extract_text(source)['fields']
    assert 'client_name' not in fields and 'client_address' not in fields


def test_other_company_address_is_not_combined_with_explicit_recipient():
    result = extract_text('Bill to: Correct LLP\n\nOther LLP 1st Floor, 33 Industrial Road, Chandigarh 160002')
    assert result['fields']['client_name'] == 'Correct LLP'
    assert 'client_address' not in result['fields']


def test_ambiguous_company_blocks_require_manual_choice():
    result = extract_text('First LLP 1st Floor, 33 Industrial Road, Chandigarh 160002\n\nSecond LLP 2nd Floor, 11 Main Road, Chandigarh 160002')
    assert not {'client_name', 'client_address'} & result['fields'].keys()
    assert 'Different company' in ' '.join(result['warnings'])


def test_monthly_extraction_endpoint_does_not_save_invoice_or_profile(client):
    before = client.get('/api/invoices').json
    profile = client.get('/api/invoices/profile').json
    response = client.post('/api/invoices/extract', json={'message': MESSAGE})
    assert response.status_code == 200
    assert response.json['fields']['items'][0]['quantity'] == 2
    assert client.get('/api/invoices').json == before
    assert client.get('/api/invoices/profile').json == profile


def test_monthly_rate_and_labelled_total_must_agree():
    message = 'Ad rights renewal for 2 months at 7k/month\nTotal: 14k'
    result = extract_text(message)
    assert result['fields']['items'][0]['quantity'] == 2
    assert result['fields']['items'][0]['unit_price'] == '7000'
    conflict = extract_text(message.replace('14k', '15k'))
    assert not conflict['fields'].get('items', [{}])[0].get('unit_price')
    assert 'conflict' in ' '.join(conflict['warnings'])
