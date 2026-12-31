"""Invoice PDFs in the creator's reference layout, from saved invoice facts."""
import base64
import io
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path

import reportlab
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas


_font_lock = threading.Lock()
NAVY = colors.HexColor('#1c3659')
MUTED = colors.HexColor('#5c6571')
LINE = colors.HexColor('#d5dde5')
PALE = colors.HexColor('#eef3f8')
LEFT, RIGHT, BOTTOM = 42, 553, 96
WIDTH = RIGHT - LEFT
REGULAR, BOLD = 'InvoiceReference', 'InvoiceReferenceBold'


def fonts():
    with _font_lock:
        # The media kit retains its existing font names and appearance.
        if 'Invoice' not in pdfmetrics.getRegisteredFontNames():
            folder = Path(reportlab.__file__).parent / 'fonts'
            pdfmetrics.registerFont(TTFont('Invoice', str(folder / 'Vera.ttf')))
            pdfmetrics.registerFont(TTFont('InvoiceBold', str(folder / 'VeraBd.ttf')))
        if REGULAR not in pdfmetrics.getRegisteredFontNames():
            folder = Path(__file__).parent / 'static/fonts'
            pdfmetrics.registerFont(TTFont(REGULAR, str(folder / 'DejaVuSans.ttf')))
            pdfmetrics.registerFont(TTFont(BOLD, str(folder / 'DejaVuSans-Bold.ttf')))


def money(cents):
    whole, paise = divmod(int(cents), 100)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ','.join(groups + [tail])
    return '₹' + digits + '.%02d' % paise


def amount_in_words(cents):
    small = 'Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen'.split()
    tens = ['', '', 'Twenty', 'Thirty', 'Forty', 'Fifty', 'Sixty', 'Seventy', 'Eighty', 'Ninety']

    def words(number):
        if number < 20:
            return small[number]
        if number < 100:
            return tens[number // 10] + (' ' + small[number % 10] if number % 10 else '')
        for scale, label in ((10000000, 'Crore'), (100000, 'Lakh'), (1000, 'Thousand'), (100, 'Hundred')):
            if number >= scale:
                return words(number // scale) + ' ' + label + (' ' + words(number % scale) if number % scale else '')
    rupees, paise = divmod(int(cents), 100)
    return words(rupees) + (' Rupee' if rupees == 1 else ' Rupees') + ((' and ' + words(paise) + (' Paisa' if paise == 1 else ' Paise')) if paise else '') + ' Only'


def invoice_date(value):
    try:
        parsed = date.fromisoformat(value)
        months = 'January February March April May June July August September October November December'.split()
        return '%s %s %s' % (parsed.day, months[parsed.month - 1], parsed.year)
    except (ValueError, TypeError):
        return value or 'Not provided'


def wrap(text, font, size, width):
    """Wrap plain text, preserving explicit lines and even long unbroken values."""
    result = []
    for original in str(text or '').split('\n'):
        if pdfmetrics.stringWidth(original, font, size) <= width:
            result.append(original)
            continue
        line = ''
        for word in original.split():
            proposed = (line + ' ' + word).strip()
            if pdfmetrics.stringWidth(proposed, font, size) <= width:
                line = proposed
                continue
            if line:
                result.append(line)
                line = ''
            while pdfmetrics.stringWidth(word, font, size) > width:
                low, high = 1, len(word)
                while low < high:
                    middle = (low + high + 1) // 2
                    if pdfmetrics.stringWidth(word[:middle], font, size) <= width:
                        low = middle
                    else:
                        high = middle - 1
                result.append(word[:low])
                word = word[low:]
            line = word
        result.append(line)
    return result


class InvoiceCanvas:
    def __init__(self, output, data, number, status, sandbox):
        self.data, self.number, self.status, self.sandbox = data, number, status, sandbox
        self.pdf = canvas.Canvas(output, pagesize=A4)
        self.pdf.setTitle(status.title() + ' ' + number)
        self.pdf.setAuthor(data['creator'].get('legal_name') or 'JustCreate')
        self.header()

    def text(self, value, x, y, font=REGULAR, size=10, color=NAVY, align='left', width=None):
        if width:
            measured = pdfmetrics.stringWidth(str(value), font, size)
            if measured > width:
                size *= width / measured
        self.pdf.setFont(font, size)
        self.pdf.setFillColor(color)
        draw = {'left': self.pdf.drawString, 'right': self.pdf.drawRightString, 'center': self.pdf.drawCentredString}[align]
        draw(x, y, str(value))

    def header(self):
        self.text(self.status, LEFT, 785, BOLD, 28)
        self.text(self.number, RIGHT, 789, BOLD, 11, align='right', width=230)
        self.text('Date: ' + invoice_date(self.data.get('invoice_date')), RIGHT, 769, align='right')
        self.pdf.setStrokeColor(NAVY)
        self.pdf.setLineWidth(2)
        self.pdf.line(LEFT, 749, RIGHT, 749)
        self.y = 724
        if self.sandbox:
            self.block('SANDBOX SAMPLE · NOT FOR PAYMENT', BOLD, 9, 16)
            self.y -= 6

    def footer(self):
        self.pdf.setStrokeColor(LINE)
        self.pdf.setLineWidth(.6)
        self.pdf.line(LEFT, 77, RIGHT, 77)
        if self.pdf.getPageNumber() > 1:
            self.text('Page ' + str(self.pdf.getPageNumber()), RIGHT, 60, size=8, color=MUTED, align='right')

    def next_page(self):
        self.footer()
        self.pdf.showPage()
        self.header()

    def ensure(self, height):
        if self.y - height < BOTTOM:
            self.next_page()

    def block(self, value, font=REGULAR, size=10, leading=16, color=NAVY):
        for line in wrap(value, font, size, WIDTH):
            self.ensure(leading)
            self.text(line, LEFT, self.y, font, size, color)
            self.y -= leading

    def section(self, label, name, rows, name_size):
        height = 23 + len(wrap(name, BOLD, name_size, WIDTH)) * 20
        height += sum(len(wrap(value, font, size, WIDTH)) * 16 + gap for value, font, size, gap in rows)
        self.ensure(min(height, 724 - BOTTOM))
        self.block(label, BOLD, 9, 23, MUTED)
        self.block(name, BOLD, name_size, 20)
        for value, font, size, gap in rows:
            self.y -= gap
            self.block(value, font, size)

    def table_header(self):
        self.pdf.setFillColor(NAVY)
        self.pdf.rect(LEFT, self.y - 30, WIDTH, 30, fill=1, stroke=0)
        for label, x in [('DESCRIPTION', 53), ('QTY', 348), ('RATE', 394), ('AMOUNT', 475)]:
            self.text(label, x, self.y - 19, BOLD, 9, colors.white)
        self.y -= 30

    def items(self, items):
        prepared = []
        for item in items:
            lines = []
            for index, value in enumerate((item['description'] or 'Description needed').split('\n')):
                font, size = (BOLD, 11) if index == 0 else (REGULAR, 10)
                lines.extend((text, font, size) for text in wrap(value, font, size, 273))
            prepared.append((item, lines))
        # Keep the header with the first row, including after long addresses.
        first_height = max(59, 41 + (len(prepared[0][1]) - 1) * 18)
        self.ensure(30 + min(first_height, 598))
        self.table_header()
        for item, lines in prepared:
            first = True
            while lines:
                height = max(59, 41 + (len(lines) - 1) * 18)
                if self.y - min(height, 598) < BOTTOM:
                    self.next_page()
                    self.table_header()
                count = max(1, int((self.y - BOTTOM - 41) // 18) + 1)
                part, lines = lines[:count], lines[count:]
                height = max(59, 41 + (len(part) - 1) * 18)
                for index, (text, font, size) in enumerate(part):
                    self.text(text, 53, self.y - 23 - index * 18, font, size)
                if first:
                    unit = int(Decimal(item['unit_price'] or '0') * 100)
                    self.text(item['quantity'], 360, self.y - 23, align='center')
                    self.text(money(unit), 449, self.y - 23, align='right', width=64)
                    self.text(money(unit * item['quantity']), 542, self.y - 23, align='right', width=78)
                first = False
                self.y -= height
                self.pdf.setStrokeColor(LINE)
                self.pdf.setLineWidth(.6)
                self.pdf.line(LEFT, self.y, RIGHT, self.y)

    def total(self, amounts):
        rows = []
        if self.data['tax_mode'] != 'none':
            rows.append(('Subtotal', amounts['subtotal']))
        if self.data['tax_mode'] == 'igst':
            rows.append(('IGST (' + self.data['tax_rate'] + '%)', amounts['igst']))
        elif self.data['tax_mode'] == 'cgst_sgst':
            rate = str(Decimal(self.data['tax_rate']) / 2)
            rows.extend([('CGST (' + rate + '%)', amounts['cgst']), ('SGST (' + rate + '%)', amounts['sgst'])])
        words = 'Amount in words: ' + amount_in_words(amounts['total'])
        self.ensure(11 + len(rows) * 22 + 38 + 23 + len(wrap(words, BOLD, 10, WIDTH)) * 15)
        self.y -= 11
        for label, value in rows:
            self.text(label, 53, self.y - 15)
            self.text(money(value), 542, self.y - 15, align='right')
            self.y -= 22
        self.pdf.setFillColor(PALE)
        self.pdf.rect(LEFT, self.y - 38, WIDTH, 38, fill=1, stroke=0)
        self.text('TOTAL AMOUNT', 53, self.y - 25, BOLD, 11)
        self.text(money(amounts['total']), 542, self.y - 26, BOLD, 16, align='right', width=235)
        self.y -= 61
        self.block(words, BOLD, 10, 15)

    def payment(self):
        creator = self.data['creator']
        rows = [('Account holder', creator.get('account_name') or 'Not provided'),
                ('Bank', creator.get('bank_name') or 'Not provided'),
                ('Account number', creator.get('account_number') or 'Not provided'),
                ('IFSC', creator.get('ifsc') or 'Not provided')]
        rows += [(label, creator[key]) for label, key in [('Branch', 'bank_branch'), ('UPI ID', 'upi_id')] if creator.get(key)]
        bank = [(label, wrap(value, BOLD, 10, 225)) for label, value in rows]
        bank_height = sum(max(19, len(lines) * 15 + 4) for _, lines in bank)
        signature, image_height, caption = None, 0, []
        if self.data.get('include_signature') and creator.get('signature'):
            signature = ImageReader(io.BytesIO(base64.b64decode(creator['signature'])))
            w, h = signature.getSize()
            scale = min(150 / w, 68 / h)
            image_width, image_height = w * scale, h * scale
            caption = wrap('For ' + creator.get('legal_name', ''), BOLD, 10, 150)
        height = max(23 + bank_height, 68 + max(0, len(caption) - 1) * 14 + image_height if signature else 0)
        self.ensure(min(height, 724 - BOTTOM))
        top = self.y
        self.text('BANK DETAILS FOR PAYMENT', LEFT, top, BOLD)
        y = top - 23
        for label, lines in bank:
            first = True
            while lines:
                if y - min(len(lines) * 15 + 4, 582) < BOTTOM:
                    self.next_page()
                    self.text('BANK DETAILS FOR PAYMENT', LEFT, self.y, BOLD)
                    y = self.y - 23
                count = max(1, int((y - BOTTOM - 4) // 15))
                part, lines = lines[:count], lines[count:]
                self.text(label if first else label + ' (cont.)', LEFT, y, size=9, color=MUTED)
                for index, text in enumerate(part):
                    self.text(text, 163, y - index * 15, BOLD)
                y -= max(19, len(part) * 15 + 4)
                first = False
        if signature:
            # On an unusually long bank section, keep the signature on the last
            # page with its payment details instead of using an earlier page's y.
            top = min(top, self.y)
            y = top - 33
            for text in caption:
                self.text(text, RIGHT, y, BOLD, align='right')
                y -= 14
            image_top = y + 4
            self.pdf.drawImage(signature, RIGHT - image_width, image_top - image_height,
                               width=image_width, height=image_height, mask='auto')
            self.text('Authorized Signatory', RIGHT, image_top - image_height - 16, size=9, align='right')
        self.y = min(y, top - height)


def render_pdf(data, number, amounts, draft=False, void=False, sandbox=False):
    fonts()
    output = io.BytesIO()
    layout = InvoiceCanvas(output, data, number, 'VOID' if void else 'DRAFT' if draft else 'INVOICE', sandbox)
    if draft:
        layout.block('Draft preview. No invoice number has been assigned.', size=9, color=MUTED)
        layout.y -= 8
    if data.get('import_info'):
        layout.block('Imported copy. Recreated from an existing invoice with its recorded number and date.', size=9, color=MUTED)
        layout.y -= 8
    if void:
        layout.block('Voided invoice. Do not pay. Reason: ' + data.get('void_reason', ''), BOLD)
        layout.y -= 8
    creator = data['creator']
    sender = [(creator.get('address') or 'Creator address needed', REGULAR, 10, 0)]
    sender += [(label + ': ' + creator[key], REGULAR, 10, 0) for label, key in
               [('PAN', 'pan'), ('GSTIN', 'gstin'), ('Phone', 'phone'), ('Email', 'email')] if creator.get(key)]
    layout.section('BILLED BY', creator.get('legal_name') or 'Creator name needed', sender, 15)
    layout.y -= 22
    recipient = [(data.get('client_address') or 'Billing address needed', REGULAR, 10, 0)]
    if data.get('client_gstin'):
        recipient.append(('GSTIN: ' + data['client_gstin'], BOLD, 10, 2))
    identifiers = [label + ': ' + data[key] for label, key in [('PAN', 'client_pan'), ('CIN', 'client_cin')] if data.get(key)]
    if identifiers:
        recipient.append(('  |  '.join(identifiers), REGULAR, 9, 0))
    if data.get('client_email'):
        recipient.append((data['client_email'], REGULAR, 9, 0))
    layout.section('BILLED TO', data.get('client_name') or 'Billing name needed', recipient, 13)
    layout.y -= 13
    if data.get('show_campaign') and data.get('campaign'):
        layout.block(data['campaign'], BOLD)
        layout.y -= 10
    layout.items(data['items'])
    layout.total(amounts)
    if data.get('description_note'):
        layout.y -= 16
        layout.block(data['description_note'])
    if data.get('show_terms') and (data.get('terms') or data.get('due_date')):
        layout.y -= 16
        layout.block('PAYMENT TERMS', BOLD, 9)
        if data.get('terms'):
            layout.block(data['terms'])
        if data.get('due_date'):
            layout.block('Due date: ' + invoice_date(data['due_date']))
    layout.y -= 30
    layout.payment()
    layout.footer()
    layout.pdf.save()
    return output.getvalue()
