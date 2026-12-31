"""PDF uploads only propose billing fields, including native text and scanned pages."""
import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import reportlab
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from replylane.invoice_extract import extract, read_pdf, OCR_BINARY, MAX_UPLOAD, EXTRACTION_LOCK
from replylane.invoices import InvoiceError
from test_invoice_extract import MESSAGE


def pdf_bytes(pages, *, scanned=(), password=None):
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792), encrypt=password)
    for index, text in enumerate(pages):
        if index in scanned:
            image = Image.new('RGB', (1530, 1980), 'white')
            draw = ImageDraw.Draw(image)
            font = ImageFont.truetype(str(Path(reportlab.__file__).parent / 'fonts/Vera.ttf'), 30)
            draw.multiline_text((100, 120), text, font=font, fill='black', spacing=20)
            pdf.drawImage(ImageReader(image), 0, 0, width=612, height=792)
        else:
            block = pdf.beginText(40, 740)
            block.setFont('Helvetica', 12)
            block.setLeading(20)
            for line in text.splitlines():
                block.textLine(line)
            pdf.drawText(block)
        pdf.showPage()
    pdf.save()
    return output.getvalue()


def upload(client, raw, name='billing.pdf', mime='application/pdf', message='', field='attachment'):
    return client.post('/api/invoices/extract', data={
        'message': message, field: (io.BytesIO(raw), name, mime)})


@pytest.mark.parametrize('name,mime,field', [
    ('billing.pdf', 'application/pdf', 'attachment'),
    ('billing.PDF', 'application/octet-stream', 'attachment'),
    ('document', 'application/octet-stream', 'attachment'),
    ('billing.pdf', 'application/pdf', 'screenshot'),
])
def test_pdf_routing_combines_message_and_keeps_review_only(client, name, mime, field):
    profile = client.get('/api/invoices/profile').json
    with patch('replylane.invoice_extract.read_pdf', return_value=('Bill to: PDF Agency\nAmount: INR 5000', False)):
        result = upload(client, b'%PDF-1.7', name, mime, 'Description: One Reel', field)
    assert result.status_code == 200
    assert result.json['method'] == 'local_pdf'
    assert result.json['requires_review'] is True
    assert result.json['fields']['client_name'] == 'PDF Agency'
    assert result.json['fields']['items'] == [{'description': 'One Reel', 'quantity': 1, 'unit_price': '5000'}]
    assert 'PDF' in result.json['warnings'][0]
    assert client.get('/api/invoices/profile').json == profile
    assert client.get('/api/invoices').json['invoices'] == []


def test_pdf_limits_and_false_extension(client):
    assert upload(client, b'%PDF-' + b'x' * MAX_UPLOAD).status_code == 400
    result = upload(client, b'not a pdf')
    assert result.status_code == 400 and 'not a readable PDF' in result.json['error']
    result = client.post('/api/invoices/extract', data={
        'attachment': (io.BytesIO(b'%PDF-1.7'), 'billing.pdf'),
        'screenshot': (io.BytesIO(b'image'), 'billing.png')})
    assert result.status_code == 400 and 'one PDF or screenshot' in result.json['error']
    result = client.post('/api/invoices/extract', data={
        'attachment': [(io.BytesIO(b'%PDF-1.7'), 'one.pdf'), (io.BytesIO(b'%PDF-1.7'), 'two.pdf')]})
    assert result.status_code == 400


def test_pdf_upload_requires_same_auth_and_csrf(client, sandbox):
    result = client.post('/api/invoices/extract', data={'attachment': (io.BytesIO(b'%PDF-1.7'), 'billing.pdf')}, headers={'X-CSRF-Token': ''})
    assert result.status_code == 403
    sandbox.extensions['settings'].admin_password = 'test-password'
    assert upload(sandbox.test_client(), b'%PDF-1.7').status_code == 401


def test_combined_text_limit_and_lock_release():
    with patch('replylane.invoice_extract.read_pdf', return_value=('x' * 12000, False)):
        with pytest.raises(InvoiceError, match='combined billing details'):
            extract('More text', pdf=b'%PDF-1.7')
    assert not EXTRACTION_LOCK.locked()
    with pytest.raises(InvoiceError, match='one PDF or screenshot'):
        extract(pdf=b'%PDF-1.7', screenshot=b'image')


@pytest.mark.parametrize('code,message', [(3, 'too much text'), (5, 'could not be read'), (6, 'password protected'), (7, 'more than 10 pages')])
def test_native_pdf_errors_are_actionable(code, message):
    with patch.object(Path, 'is_file', return_value=True), patch('replylane.invoice_extract.subprocess.run', side_effect=subprocess.CalledProcessError(code, 'pdf')):
        with pytest.raises(InvoiceError, match=message):
            read_pdf(b'%PDF-1.7')


def test_pdf_reader_unavailable_and_timeout():
    with patch.object(Path, 'is_file', return_value=False):
        with pytest.raises(InvoiceError, match='unavailable'):
            read_pdf(b'%PDF-1.7')
    with patch.object(Path, 'is_file', return_value=True), patch('replylane.invoice_extract.subprocess.run', side_effect=subprocess.TimeoutExpired('pdf', 50)):
        with pytest.raises(InvoiceError, match='paste the billing text'):
            extract(pdf=b'%PDF-1.7')
    assert not EXTRACTION_LOCK.locked()


@pytest.mark.parametrize('rows', [{}, [None], [{'text': 12}], 'not json'])
def test_invalid_reader_output_is_not_trusted(rows):
    output = subprocess.CompletedProcess('pdf', 0, stdout=json.dumps(rows).encode())
    with patch.object(Path, 'is_file', return_value=True), patch('replylane.invoice_extract.subprocess.run', return_value=output):
        with pytest.raises(InvoiceError, match='could not finish'):
            read_pdf(b'%PDF-1.7')


native = pytest.mark.skipif(sys.platform != 'darwin' or not OCR_BINARY.is_file(), reason='Build the macOS document reader to run native PDF checks.')


@native
def test_native_multipage_text_pdf_proposes_billing_fields(client):
    lines = MESSAGE.splitlines()
    result = upload(client, pdf_bytes(['\n'.join(lines[:5]), '\n'.join(lines[5:])]))
    assert result.status_code == 200, result.json
    assert result.json['fields']['client_name'] == 'Aster Studio Private Limited'
    assert result.json['fields']['client_gstin'] == '27ABCDE1234F1Z5'
    assert result.json['fields']['invoice_date'] == '2026-11-30'
    assert result.json['fields']['items'][0]['unit_price'] == '25000'
    assert not client.get('/api/invoices').json['invoices']


@native
@pytest.mark.parametrize('scanned', [(0, 1), (1,)])
def test_native_scanned_and_mixed_pdf_pages(client, scanned):
    raw = pdf_bytes(['Bill to: Aster Studio\nBilling address: 21 Garden Road\nMumbai 400001',
                     'Description: One Reel\nAmount: INR 25000'], scanned=scanned)
    result = upload(client, raw)
    assert result.status_code == 200, result.json
    assert result.json['fields']['client_name'] == 'Aster Studio'
    assert result.json['fields']['items'][0]['unit_price'] == '25000'
    assert 'scanned' in ' '.join(result.json['warnings']).lower()


@native
@pytest.mark.parametrize('case,message', [('locked', 'password protected'), ('pages', 'more than 10 pages'), ('empty', 'No readable text'), ('corrupt', 'could not be read'), ('long', 'too much text')])
def test_native_unusable_pdfs(case, message):
    raw = (pdf_bytes(['Bill to: Aster'], password='secret') if case == 'locked' else
           pdf_bytes(['Bill to: Aster'] * 11) if case == 'pages' else
           pdf_bytes(['']) if case == 'empty' else
           pdf_bytes(['\n'.join(['x' * 50] * 30)] * 10) if case == 'long' else b'%PDF-1.7\ninvalid')
    with pytest.raises(InvoiceError, match=message):
        read_pdf(raw)


@native
def test_native_image_reading_still_works():
    image = Image.new('RGB', (1000, 300), 'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(Path(reportlab.__file__).parent / 'fonts/Vera.ttf'), 35)
    draw.text((40, 40), 'Bill to: Aster Studio', font=font, fill='black')
    output = io.BytesIO(); image.save(output, format='PNG')
    result = extract(screenshot=output.getvalue())
    assert result['fields']['client_name'] == 'Aster Studio'
    assert result['method'] == 'local_screenshot'
