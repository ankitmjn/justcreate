"""Synthetic GST certificates exercise billing identity extraction without private fixtures."""
import sys

import pytest
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
import reportlab
from pathlib import Path
import io

from replylane.invoice_extract import extract_text, OCR_BINARY
from test_invoice_pdf_upload import upload

CERTIFICATE = '''Government of India
Form GST REG-06
Registration Certificate
Registration Number: 07ABCDE123401Z5
1. Legal Name\tASTER COMMUNICATION LLP
2. Trade Name, if any\tAster Agency
3. Additional trade names, if any\tBrand Studio
4. Constitution of Business\tLimited Liability Partnership
5. Address of Principal Place of Floor No.: 1ST FLOOR
Business\tBuilding No./Flat No.: A-12
Name Of Premises/Building: CENTRAL MALL
Road/Street: GARDEN ROAD
Locality/Sub Locality: GREEN PARK
City/Town/Village: New Delhi
District: South Delhi
State: Delhi
PIN Code: 110001
6. Date of Liability
7. Date of Validity\tFrom\t06/02/2025\tNot Applicable
8. Type of Registration\tRegular
9. Particulars of Approving\tCentre Goods and Services Tax Act, 2017
Signature\nName\tOfficer Name
Date of issue of Certificate\t18/07/2025
Annexure A
Goods and Services Tax Identification Number: 07ABCDE1234F1Z5
Details of Additional Place of Business(s)
Legal Name\tASTER COMMUNICATION LLP
Trade Name, if any\tAster Agency
Total Number of Additional Places of Business(s) in the State\t0'''
ADDRESS = '1ST FLOOR\nA-12\nCENTRAL MALL\nGARDEN ROAD\nGREEN PARK\nNew Delhi\nSouth Delhi\nDelhi\n110001'


def test_certificate_prefers_legal_name_complete_gstin_and_principal_address():
    result = extract_text(CERTIFICATE)
    assert result['fields'] == {'client_name': 'ASTER COMMUNICATION LLP', 'client_gstin': '07ABCDE1234F1Z5', 'client_address': ADDRESS}
    assert set(result['review_fields']) == set(result['fields'])
    assert all('GST certificate' in text for text in result['evidence'].values())
    assert 'One GSTIN reading was unclear' in ' '.join(result['warnings'])
    assert 'More than one client gstin' not in ' '.join(result['warnings'])
    assert 'Officer Name' not in result['fields']['client_address']
    assert result['source_text'] == CERTIFICATE


def test_message_fee_and_deliverables_combine_with_certificate_without_registration_dates():
    result = extract_text('Deliverables: One Reel\nCollaboration Fee: INR 10,000 (with ad right)\n\n' + CERTIFICATE)
    assert result['fields']['items'] == [{'description': 'One Reel', 'quantity': 1, 'unit_price': '10000'}]
    assert result['fields']['client_name'] == 'ASTER COMMUNICATION LLP'
    assert not {'campaign', 'invoice_date', 'publication_date', 'due_date', 'tax_rate', 'terms'} & result['fields'].keys()
    assert 'Registration' not in result['evidence']['items']


def test_certificate_saved_as_source_can_be_parsed_again():
    result = extract_text('Fee: INR 10000\n\n' + CERTIFICATE)
    assert extract_text(result['source_text']) == result


@pytest.mark.parametrize('message', ['Bill to: Different Agency', 'GSTIN: 27ABCDE1234F1Z5'])
def test_conflicting_message_identity_does_not_mix_in_certificate_address(message):
    result = extract_text(message + '\n\n' + CERTIFICATE)
    assert 'client_address' not in result['fields']
    assert 'differs from the GST certificate' in ' '.join(result['warnings'])
    assert result['review_fields']


def test_existing_message_values_are_preserved():
    result = extract_text('Bill to: Aster Communication LLP\nBilling address: 20 Main Street\nGSTIN: 07ABCDE1234F1Z5\nInvoice date: 2026-12-05\n\n' + CERTIFICATE)
    assert result['fields']['client_name'] == 'Aster Communication LLP'
    assert result['fields']['client_address'] == '20 Main Street'
    assert result['fields']['invoice_date'] == '2026-12-05'


@pytest.mark.parametrize('source', [CERTIFICATE.replace('07ABCDE123401Z5', '27ABCDE1234F1Z5'), CERTIFICATE.replace('Legal Name\tASTER COMMUNICATION LLP', 'Legal Name\tDifferent Agency', 1)])
def test_conflicting_certificates_do_not_produce_combined_identity(source):
    result = extract_text(source)
    assert result['fields'] == {}
    assert 'different business identities' in ' '.join(result['warnings'])


def test_invalid_gstin_is_not_silently_repaired():
    result = extract_text(CERTIFICATE.replace('07ABCDE1234F1Z5', '07ABCDE123401Z5'))
    assert 'client_gstin' not in result['fields']
    assert result['fields']['client_name'] == 'ASTER COMMUNICATION LLP'
    assert 'could not be read confidently' in ' '.join(result['warnings'])


def test_officer_and_trade_names_never_replace_missing_legal_name():
    result = extract_text(CERTIFICATE.replace('Legal Name\tASTER COMMUNICATION LLP', 'Legal Name'))
    assert 'client_name' not in result['fields']
    assert 'campaign' not in result['fields']


def test_plain_address_and_label_on_separate_line():
    source = '''Form GST REG-06
Registration Certificate
Legal Name
ASTER COMMUNICATION LLP
Trade Name, if any
Aster Agency
Address of Principal Place of Business
20 Main Road
New Delhi 110001
Date of Liability
Invoice date: 2025-01-01
Registration Number: 07ABCDE1234F1Z5'''
    result = extract_text(source)
    assert result['fields']['client_name'] == 'ASTER COMMUNICATION LLP'
    assert result['fields']['client_address'] == '20 Main Road\nNew Delhi 110001'
    assert 'invoice_date' not in result['fields']


def test_address_components_can_share_a_line():
    result = extract_text(CERTIFICATE.replace('State: Delhi\nPIN Code:', 'State: Delhi PIN Code:'))
    assert result['fields']['client_address'] == ADDRESS


def test_certificate_fields_are_not_general_unlabelled_billing_identity():
    result = extract_text('Legal Name: My Creator\nRegistration Number: 12345\nFee: INR 10000')
    assert 'client_name' not in result['fields']
    assert result['fields']['items'][0]['unit_price'] == '10000'


@pytest.mark.skipif(sys.platform != 'darwin' or not OCR_BINARY.is_file(), reason='Requires the macOS document reader.')
def test_native_scanned_table_keeps_labels_with_values(client):
    image = Image.new('RGB', (1530, 1980), 'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(Path(reportlab.__file__).parent / 'fonts/Vera.ttf'), 26)
    for index, text in enumerate(['Government of India', 'Form GST REG-06', 'Registration Certificate', 'Registration Number: 07ABCDE1234F1Z5']):
        draw.text((100, 100 + index * 50), text, font=font, fill='black')
    for index, (label, value) in enumerate([
        ('1. Legal Name', 'ASTER COMMUNICATION LLP'),
        ('2. Trade Name, if any', 'Aster Agency'),
        ('3. Additional trade names', 'Brand Studio'),
        ('4. Constitution of Business', 'Limited Liability Partnership'),
        ('5. Address of Principal Place of', 'Floor No.: 1ST FLOOR'),
        ('Business', 'Building No./Flat No.: A-12'),
        ('', 'Road/Street: GARDEN ROAD'),
        ('', 'City/Town/Village: New Delhi'),
        ('', 'State: Delhi'),
        ('', 'PIN Code: 110001'),
        ('6. Date of Liability', ''),
        ('7. Date of Validity', 'From 06/02/2025'),
    ]):
        y = 370 + index * 55
        draw.text((100, y), label, font=font, fill='black')
        draw.text((650, y), value, font=font, fill='black')
        draw.line((90, y + 40, 1420, y + 40), fill='black', width=1)
    output = io.BytesIO(); pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.drawImage(ImageReader(image), 0, 0, width=612, height=792); pdf.showPage(); pdf.save()
    before = client.get('/api/invoices').json
    response = upload(client, output.getvalue(), message='Deliverables: One Reel\nFee: INR 10000')
    assert response.status_code == 200, response.json
    result = response.json
    assert result['fields']['client_name'] == 'ASTER COMMUNICATION LLP'
    assert result['fields']['client_gstin'] == '07ABCDE1234F1Z5'
    assert result['fields']['client_address'] == '1ST FLOOR\nA-12\nGARDEN ROAD\nNew Delhi\nDelhi\n110001'
    assert result['fields']['items'][0]['unit_price'] == '10000'
    assert 'invoice_date' not in result['fields']
    assert result['requires_review'] is True
    assert client.get('/api/invoices').json == before
