import base64
import io

import pytest
from pypdf import PdfReader

from replylane.invoice_pdf import amount_in_words, money, render_pdf
from replylane.invoices import clean_draft, totals
from test_invoices import create, draft_data, issue, pdf_text, profile_data, save_profile, signature


@pytest.mark.parametrize('cents,formatted,words', [
    (0, '₹0.00', 'Zero Rupees Only'),
    (100, '₹1.00', 'One Rupee Only'),
    (1, '₹0.01', 'Zero Rupees and One Paisa Only'),
    (800000, '₹8,000.00', 'Eight Thousand Rupees Only'),
    (1250050, '₹12,500.50', 'Twelve Thousand Five Hundred Rupees and Fifty Paise Only'),
    (12345678, '₹1,23,456.78', 'One Lakh Twenty Three Thousand Four Hundred Fifty Six Rupees and Seventy Eight Paise Only'),
    (1000000000, '₹1,00,00,000.00', 'One Crore Rupees Only'),
])
def test_indian_amount_format_and_words(cents, formatted, words):
    assert money(cents) == formatted
    assert amount_in_words(cents) == words


def reference_data(**updates):
    data = clean_draft(draft_data(
        publication_date='', invoice_date='2026-11-16',
        client_gstin='27ABCDE1234F1Z5', client_pan='ABCDE1234F',
        client_cin='U73100MH2024PTC434887', client_email='billing@example.com',
        include_signature=True,
        items=[dict(description='1 Collab Reel\nIncludes 1 month Boosting Rights', quantity=1, unit_price='8000')],
        **updates))
    data['creator'] = profile_data(phone='+91 90000 00000', bank_branch='Example branch', upi_id='creator@bank')
    data['creator']['signature'] = base64.b64encode(signature()).decode()
    return data


def read(data):
    return PdfReader(io.BytesIO(render_pdf(data, 'SM/2026-27/05', totals(data))))


def test_reference_layout_and_single_page_metadata():
    doc = read(reference_data())
    assert len(doc.pages) == 1
    page = doc.pages[0]
    text = page.extract_text()
    for value in ['INVOICE', 'Date: 16 November 2026', 'BILLED BY', 'BILLED TO', 'QTY', 'RATE',
                  'TOTAL AMOUNT', 'Amount in words: Eight Thousand Rupees Only',
                  'Phone: +91 90000 00000', 'billing@example.com', 'PAN: ABCDE1234F  |  CIN:',
                  'BANK DETAILS FOR PAYMENT', 'For Example Creator', 'Authorized Signatory']:
        assert value in text
    assert 'Subtotal' not in text
    assert len(page.images) == 1
    positions = {}
    page.extract_text(visitor_text=lambda text, cm, tm, font, size: positions.update({text.strip(): (tm[4], tm[5])}) if text.strip() else None)
    assert positions['INVOICE'] == pytest.approx((42, 785))
    assert positions['BILLED BY'] == pytest.approx((42, 724))
    assert positions['BILLED TO'] == pytest.approx((42, 579))
    assert positions['DESCRIPTION'] == pytest.approx((53, 422))
    assert positions['TOTAL AMOUNT'] == pytest.approx((53, 316))
    assert positions['BANK DETAILS FOR PAYMENT'] == pytest.approx((42, 235))


@pytest.mark.parametrize('mode,labels', [('igst', ['IGST (18%)']), ('cgst_sgst', ['CGST (9%)', 'SGST (9%)'])])
def test_tax_rows_and_words_match_total(mode, labels):
    data = reference_data(tax_mode=mode, tax_rate='18')
    text = '\n'.join(p.extract_text() for p in read(data).pages)
    assert 'Subtotal' in text
    for label in labels:
        assert label in text
    assert '₹9,440.00' in text and 'Nine Thousand Four Hundred Forty Rupees Only' in text


def test_long_content_keeps_rows_and_payment_details_inside_pages():
    data = reference_data(description_note='Additional notes. ' * 50, show_terms=True)
    data['items'] = [dict(description='Service %02d\n' % i + ('Detailed deliverable description ' * 28), quantity=1, unit_price='8000') for i in range(20)]
    for key in ('account_name', 'bank_name', 'bank_branch', 'upi_id'):
        data['creator'][key] = 'W' * 200
    doc = read(data)
    assert len(doc.pages) > 2
    all_text = '\n'.join(p.extract_text() for p in doc.pages)
    for i in range(20):
        assert all_text.count('Service %02d' % i) == 1
    assert all_text.count('Amount in words:') == 1
    assert all_text.count('Authorized Signatory') == 1
    for page in doc.pages:
        positions = []
        page.extract_text(visitor_text=lambda text, cm, tm, font, size: positions.append((text.strip(), tm[4], tm[5])) if text.strip() else None)
        assert all(42 <= x <= 553 and 96 <= y <= 789 for text, x, y in positions if not text.startswith('Page '))
        if 'Service ' in page.extract_text():
            assert 'DESCRIPTION' in page.extract_text()
        if 'DESCRIPTION' in page.extract_text():
            assert 'Service ' in page.extract_text() or 'Detailed deliverable' in page.extract_text()


def test_optional_billing_fields_and_phone_save_reload_and_revision(client, sandbox):
    save_profile(client, phone='+91 90000 00000')
    details = draft_data(client_pan='abcde1234f', client_cin='u73100mh2024ptc434887', client_email='billing@example.com')
    draft = create(client, details)
    from replylane.web import create_app
    restarted = create_app(sandbox.extensions['settings'], start_worker=False).test_client()
    saved = restarted.get('/api/invoices/' + draft['id']).json
    assert saved['data']['client_pan'] == 'ABCDE1234F'
    assert saved['data']['client_cin'] == 'U73100MH2024PTC434887'
    assert saved['data']['client_email'] == 'billing@example.com'
    issued = issue(client, draft)
    original = client.get('/api/invoices/' + draft['id'] + '/pdf')
    assert 'Phone: +91 90000 00000' in pdf_text(original)
    details['client_email'] = 'new@example.com'
    revised = client.post('/api/invoices/' + draft['id'] + '/revise', json=dict(version=issued['version'], data=details, reviewed=True))
    assert revised.status_code == 200
    assert 'new@example.com' in pdf_text(client.get('/api/invoices/' + draft['id'] + '/pdf'))
    assert client.get('/api/invoices/' + draft['id'] + '/revisions/1/pdf').data == original.data
    older_client = client.put('/api/invoices/profile', json=profile_data(version=1, series=None))
    assert older_client.status_code == 200 and older_client.json['phone'] == '+91 90000 00000'


def test_old_profiles_get_empty_optional_phone(client, sandbox):
    save_profile(client)
    service = sandbox.extensions['invoices']
    with sandbox.extensions['store'].connect() as db:
        profile, version = service.profile(db)
        profile.pop('phone')
        db.execute('UPDATE invoice_profile SET payload=?', (service.pack(profile),))
    assert client.get('/api/invoices/profile').json['phone'] == ''
