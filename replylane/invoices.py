"""Private creator invoicing. No external API calls or automatic sending."""
import base64
import hashlib
import io
import json
import re
import time
import uuid
import warnings
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from cryptography.fernet import Fernet, InvalidToken
from flask import Blueprint, jsonify, request, send_file
from PIL import Image, ImageOps, UnidentifiedImageError

from .invoice_pdf import render_pdf


SCHEMA = '''
CREATE TABLE IF NOT EXISTS invoice_profile (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL,
 version INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice_series (
 prefix TEXT NOT NULL, fiscal_year TEXT NOT NULL, next_number INTEGER NOT NULL,
 PRIMARY KEY(prefix,fiscal_year)
);
CREATE TABLE IF NOT EXISTS invoices (
 id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('draft','issued','sent','void','archived')),
 number TEXT UNIQUE, payload BLOB NOT NULL, pdf BLOB,
 version INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS invoice_updated ON invoices(updated_at);
CREATE TABLE IF NOT EXISTS invoice_revisions (
 invoice_id TEXT NOT NULL REFERENCES invoices(id), revision INTEGER NOT NULL,
 payload BLOB NOT NULL, pdf BLOB NOT NULL, saved_at REAL NOT NULL,
 PRIMARY KEY(invoice_id,revision)
);
'''
PROFILE_FIELDS = ('legal_name', 'display_name', 'address', 'email', 'phone', 'pan', 'gst_status',
                  'gstin', 'account_name', 'bank_name', 'account_number', 'ifsc', 'bank_branch', 'upi_id', 'prefix')
TEXT_FIELDS = {'campaign': 180, 'client_name': 200, 'client_address': 1000, 'client_gstin': 15,
               'client_pan': 10, 'client_cin': 21, 'client_email': 200,
               'description_note': 1000, 'terms': 2000, 'source': 12000, 'date_reason': 300}
MAX_CENTS = 10_000_000_000


class InvoiceError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


def fiscal_year(value):
    parsed = date.fromisoformat(value)
    year = parsed.year if parsed.month >= 4 else parsed.year - 1
    return '%04d-%02d' % (year, (year + 1) % 100)


def text(value, label, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in '\n\t\r' for c in value):
        raise InvoiceError('%s must be text within %s characters.' % (label, limit))
    value = value.strip()
    if required and not value:
        raise InvoiceError('Enter %s.' % label)
    return value


def iso_date(value, label, required=False):
    value = text(value, label, 10, required)
    if value:
        try:
            parsed = date.fromisoformat(value)
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) or not 2000 <= parsed.year <= 2100:
                raise ValueError()
        except ValueError:
            raise InvoiceError('Enter a valid %s.' % label) from None
    return value


def cents(value, label='amount', allow_empty=False):
    if allow_empty and value in ('', None):
        return 0
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise InvoiceError('Enter a valid %s.' % label)
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or number > MAX_CENTS / 100:
            raise InvalidOperation()
        scaled = number * 100
        if scaled != scaled.to_integral_value():
            raise InvalidOperation()
        return int(scaled)
    except (ValueError, InvalidOperation):
        raise InvoiceError('%s must be nonnegative with at most two decimal places.' % label.capitalize()) from None


def integer(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InvoiceError('%s must be a whole number from %s to %s.' % (label, low, high))
    return value


def identifier(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise InvoiceError('Use a valid request identifier.') from None


def flag(body, key, default=False):
    value = body.get(key, default)
    if not isinstance(value, bool):
        raise InvoiceError('%s must be on or off.' % key.replace('_', ' '))
    return value


def clean_draft(body):
    if not isinstance(body, dict):
        raise InvoiceError('Enter invoice details.')
    result = {key: text(body.get(key, ''), key.replace('_', ' '), limit) for key, limit in TEXT_FIELDS.items()}
    if len(result['client_address'].splitlines()) > 20:
        raise InvoiceError('Keep the billing address within 20 lines.')
    result['client_gstin'] = result['client_gstin'].upper()
    if result['client_gstin'] and not re.fullmatch(r'[0-9]{2}[A-Z0-9]{13}', result['client_gstin']):
        raise InvoiceError('Client GSTIN must contain 15 letters and digits, starting with the state code.')
    for key, pattern in [('client_pan', r'[A-Z]{5}[0-9]{4}[A-Z]'), ('client_cin', r'[A-Z0-9]{21}')]:
        result[key] = result[key].upper()
        if result[key] and not re.fullmatch(pattern, result[key]):
            raise InvoiceError('Enter a valid billing ' + key.removeprefix('client_').upper() + '.')
    if result['client_email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', result['client_email']):
        raise InvoiceError('Enter a valid billing email.')
    for key in ('publication_date', 'invoice_date', 'due_date'):
        result[key] = iso_date(body.get(key, ''), key.replace('_', ' '))
    if result['due_date'] and result['invoice_date'] and result['due_date'] < result['invoice_date']:
        raise InvoiceError('The due date cannot be before the invoice date.')
    result['tax_mode'] = body.get('tax_mode', 'none')
    if result['tax_mode'] not in ('none', 'igst', 'cgst_sgst'):
        raise InvoiceError('Choose the tax treatment.')
    rate = cents(body.get('tax_rate', '0'), 'tax rate')
    if rate > 5000 or (result['tax_mode'] == 'none' and rate):
        raise InvoiceError('Use a tax rate from 0 to 50 percent, or zero when no tax applies.')
    result['tax_rate'] = str(Decimal(rate) / 100)
    for key, default in [('tax_inclusive', False), ('show_campaign', False), ('show_terms', False), ('include_signature', True)]:
        result[key] = flag(body, key, default)
    items = body.get('items', [])
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise InvoiceError('Add between 1 and 20 invoice items.')
    result['items'] = []
    for item in items:
        if not isinstance(item, dict):
            raise InvoiceError('Enter a valid invoice item.')
        amount = cents(item.get('unit_price', ''), 'unit price', allow_empty=True)
        quantity = integer(item.get('quantity', 1), 'Quantity', 1, 999)
        description = text(item.get('description', ''), 'item description', 1000)
        if len(description.splitlines()) > 20:
            raise InvoiceError('Keep each item description within 20 lines. Add another item for more detail.')
        result['items'].append({'description': description,
                                'quantity': quantity, 'unit_price': str(Decimal(amount) / 100)})
    if totals(result)['total'] > MAX_CENTS:
        raise InvoiceError('The invoice amount is too large.')
    return result


def rounded(value):
    return int(value.quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def totals(data):
    subtotal = sum(cents(item['unit_price']) * item['quantity'] for item in data['items'])
    rate = Decimal(data['tax_rate']) / 100 if data['tax_mode'] != 'none' else Decimal(0)
    if data['tax_inclusive']:
        base = rounded(Decimal(subtotal) / (1 + rate))
        tax = subtotal - base
    else:
        base = subtotal
        tax = rounded(Decimal(base) * rate)
    cgst = rounded(Decimal(tax) / 2) if data['tax_mode'] == 'cgst_sgst' else 0
    return {'items_total': subtotal, 'subtotal': base, 'tax': tax, 'cgst': cgst,
            'sgst': tax - cgst if data['tax_mode'] == 'cgst_sgst' else 0,
            'igst': tax if data['tax_mode'] == 'igst' else 0, 'total': base + tax}


def clean_profile(body, previous):
    result = dict(previous)
    for key in PROFILE_FIELDS:
        default = previous.get(key, '') if key in ('bank_branch', 'upi_id', 'phone') else ''
        result[key] = text(body.get(key, default), key.replace('_', ' '), 1000 if key == 'address' else 200)
    for key in ('pan', 'gstin', 'ifsc', 'prefix'):
        result[key] = result[key].upper()
    if len(result['address'].splitlines()) > 20:
        raise InvoiceError('Keep the creator address within 20 lines.')
    if result['gst_status'] not in ('unknown', 'not_registered', 'registered'):
        raise InvoiceError('Choose the creator GST registration status.')
    patterns = {'pan': r'[A-Z]{5}[0-9]{4}[A-Z]', 'gstin': r'[0-9]{2}[A-Z0-9]{13}',
                'ifsc': r'[A-Z]{4}0[A-Z0-9]{6}', 'account_number': r'[0-9]{6,34}',
                'prefix': r'[A-Z0-9]{1,10}', 'email': r'[^\s@]+@[^\s@]+\.[^\s@]+'}
    for key, pattern in patterns.items():
        if result[key] and not re.fullmatch(pattern, result[key]):
            raise InvoiceError('Enter a valid %s.' % key.replace('_', ' '))
    if any(c in result['bank_branch'] for c in '\n\r\t'):
        raise InvoiceError('Enter the bank branch on one line.')
    if result['phone'] and not re.fullmatch(r'[+\d][\d ()-]{5,39}', result['phone']):
        raise InvoiceError('Enter a valid creator phone number.')
    if result['upi_id'] and not re.fullmatch(r'[A-Za-z0-9._-]+@[A-Za-z0-9][A-Za-z0-9.-]*', result['upi_id']):
        raise InvoiceError('Enter a UPI ID such as name@bank, without spaces.')
    return result


def profile_missing(profile):
    missing = [key.replace('_', ' ') for key in ('legal_name', 'address', 'pan', 'account_name', 'bank_name', 'account_number', 'ifsc', 'prefix') if not profile.get(key)]
    if profile.get('gst_status', 'unknown') == 'unknown':
        missing.append('GST registration status')
    if profile.get('gst_status') == 'registered' and not profile.get('gstin'):
        missing.append('creator GSTIN')
    return missing


def validate_generated(data, profile):
    missing = profile_missing(profile)
    if missing:
        raise InvoiceError('Complete the creator profile: ' + ', '.join(missing) + '.')
    for key in ('client_name', 'client_address', 'invoice_date'):
        if not data[key]:
            raise InvoiceError('Enter the ' + key.replace('_', ' ') + '.')
    if any(not item['description'] or cents(item['unit_price']) <= 0 for item in data['items']):
        raise InvoiceError('Every item needs a description and a positive unit price.')
    if data['publication_date'] and data['publication_date'] != data['invoice_date'] and not data['date_reason']:
        raise InvoiceError('Enter a reason why the invoice date differs from the publication date.')
    if data['include_signature'] and not profile.get('signature'):
        raise InvoiceError('Upload a signature in Creator profile, or turn off the signature for this invoice.')
    if data['tax_mode'] != 'none' and (profile['gst_status'] != 'registered' or Decimal(data['tax_rate']) <= 0):
        raise InvoiceError('To charge GST, add your creator GST registration and a positive tax rate.')


def normalized_signature(raw):
    if not raw or len(raw) > 900_000:
        raise InvoiceError('Choose a PNG or JPG signature smaller than 900 KB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ('PNG', 'JPEG') or image.width * image.height > 8_000_000:
                    raise InvoiceError('Use a PNG or JPG signature up to 8 megapixels.')
                image.load()
                image = ImageOps.exif_transpose(image).convert('RGBA')
                image.thumbnail((1000, 400))
                output = io.BytesIO()
                image.save(output, format='PNG', optimize=True)
                return base64.b64encode(output.getvalue()).decode('ascii')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise InvoiceError('The signature could not be read. Choose a PNG or JPG image.') from None


class Invoices:
    def __init__(self, store, config):
        self.store = store
        self.config = config
        key = hashlib.sha256(('replylane:invoices:' + config.secret).encode()).digest()
        self.cipher = Fernet(base64.urlsafe_b64encode(key))
        with store.connect() as db:
            db.executescript(SCHEMA)

    def pack(self, data):
        return self.cipher.encrypt(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode())

    def unpack(self, value):
        try:
            return json.loads(self.cipher.decrypt(value))
        except InvalidToken:
            raise InvoiceError('Invoice data cannot be unlocked. Restore the original workspace secret.', 503) from None

    def profile(self, db):
        row = db.execute('SELECT * FROM invoice_profile WHERE singleton=1').fetchone()
        if not row:
            return {**{key: '' for key in PROFILE_FIELDS}, 'gst_status': 'unknown', 'signature': ''}, 0
        return {'phone': '', 'bank_branch': '', 'upi_id': '', **self.unpack(row['payload'])}, row['version']

    def reply_phone(self):
        """Expose only this workspace's current creator phone to the reply composer."""
        with self.store.connect() as db:
            profile, _ = self.profile(db)
        return profile.get('phone', '')

    def profile_response(self, db):
        profile, version = self.profile(db)
        return {**{k: v for k, v in profile.items() if k != 'signature'}, 'version': version,
                'has_signature': bool(profile.get('signature')), 'missing': profile_missing(profile),
                'series': [dict(row) for row in db.execute('SELECT * FROM invoice_series ORDER BY fiscal_year DESC,prefix')],
                'today': today().isoformat(), 'fiscal_year': fiscal_year(today().isoformat())}

    def check_version(self, body, version):
        if type(body.get('version')) is not int or body['version'] != version:
            raise InvoiceError('This record changed in another tab. Reopen it before saving.', 409)

    def save_profile(self, body):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous, version = self.profile(db)
            self.check_version(body, version)
            profile = clean_profile(body, previous)
            series = body.get('series')
            if series is not None:
                if not isinstance(series, dict) or series.get('confirmed') is not True or not profile['prefix']:
                    raise InvoiceError('Confirm your existing invoice history before setting the next number.')
                year = text(series.get('fiscal_year', ''), 'financial year', 7, True)
                if not re.fullmatch(r'20\d{2}-\d{2}', year) or int(year[-2:]) != (int(year[:4]) + 1) % 100:
                    raise InvoiceError('Use a financial year such as 2026-27.')
                number = integer(series.get('next_number'), 'Next invoice number', 1, 999999)
                current = db.execute('SELECT next_number FROM invoice_series WHERE prefix=? AND fiscal_year=?', (profile['prefix'], year)).fetchone()
                if current and number < current['next_number']:
                    raise InvoiceError('Invoice numbers cannot be moved backwards or reused.')
                db.execute('INSERT INTO invoice_series VALUES (?,?,?) ON CONFLICT(prefix,fiscal_year) DO UPDATE SET next_number=excluded.next_number', (profile['prefix'], year, number))
            db.execute('INSERT INTO invoice_profile VALUES (1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at', (self.pack(profile), version + 1, time.time()))
            return self.profile_response(db)

    def save_signature(self, encoded, version):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            profile, current = self.profile(db)
            self.check_version({'version': version}, current)
            profile['signature'] = encoded
            db.execute('INSERT INTO invoice_profile VALUES (1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at', (self.pack(profile), current + 1, time.time()))
            return self.profile_response(db)

    def row(self, db, invoice_id):
        row = db.execute('SELECT * FROM invoices WHERE id=?', (invoice_id,)).fetchone()
        if not row:
            raise InvoiceError('Invoice not found.', 404)
        return row

    def public(self, row, detail=True):
        data = self.unpack(row['payload'])
        amounts = totals(data)
        payments = data.get('payments', [])
        cash = sum(p['amount'] for p in payments if not p.get('reversed'))
        withheld = sum(p['withheld'] for p in payments if not p.get('reversed'))
        balance = amounts['total'] - cash - withheld
        payment_confirmed = not data.get('payment_unconfirmed', False)
        status = row['state']
        if status in ('issued', 'sent'):
            status = ('payment_unknown' if not payment_confirmed else
                      'paid' if balance == 0 else 'part_paid' if cash + withheld else status)
        overdue = bool(payment_confirmed and row['state'] in ('issued', 'sent') and balance > 0 and data['due_date'] and data['due_date'] < today().isoformat())
        result = {'id': row['id'], 'number': row['number'], 'state': row['state'], 'status': status,
                  'version': row['version'], 'created_at': row['created_at'], 'updated_at': row['updated_at'],
                  'campaign': data['campaign'], 'client_name': data['client_name'], 'invoice_date': data['invoice_date'],
                  'due_date': data['due_date'], 'totals': amounts, 'cash_received': cash, 'withheld': withheld,
                  'balance': balance, 'overdue': overdue, 'payment_confirmed': payment_confirmed,
                  'imported': bool(data.get('import_info'))}
        if detail:
            creator = data.get('creator')
            result['data'] = {**data}
            if creator:
                result['data']['creator'] = {k: v for k, v in creator.items() if k != 'signature'}
                result['data']['creator']['has_signature'] = bool(creator.get('signature'))
        return result

    def import_existing(self, body):
        """Import reviewed historical records without issuing or renumbering them."""
        entries = body.get('invoices')
        if body.get('reviewed') is not True or not isinstance(entries, list) or not 1 <= len(entries) <= 10:
            raise InvoiceError('Review between 1 and 10 existing invoices before importing.')
        prepared = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise InvoiceError('Enter an existing invoice record.')
            invoice_id = identifier(entry.get('id'))
            number = text(entry.get('number', ''), 'original invoice number', 80, True)
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/._-]{0,79}', number):
                raise InvoiceError('Use the letters, numbers, slashes, dots, or hyphens in the original invoice number.')
            data = clean_draft(entry.get('data'))
            for key in ('client_name', 'client_address', 'invoice_date'):
                if not data[key]:
                    raise InvoiceError('Enter the original ' + key.replace('_', ' ') + '.')
            if any(not item['description'] or cents(item['unit_price']) <= 0 for item in data['items']):
                raise InvoiceError('Every imported item needs a description and a positive unit price.')
            provenance = text(entry.get('source_reference', ''), 'import source', 2000, True)
            extras = entry.get('creator_extras', {})
            if not isinstance(extras, dict) or set(extras) - {'phone', 'bank_branch', 'upi_id'}:
                raise InvoiceError('Use only original phone, bank branch, and UPI details as creator extras.')
            extras = {k: text(v, k.replace('_', ' '), 200) for k, v in extras.items()}
            fingerprint = hashlib.sha256(json.dumps([number, data, provenance, extras], sort_keys=True).encode()).hexdigest()
            prepared.append((invoice_id, number, data, provenance, extras, fingerprint))
        if len({p[0] for p in prepared}) != len(prepared) or len({p[1] for p in prepared}) != len(prepared):
            raise InvoiceError('Every imported invoice needs a different identifier and number.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            profile, version = self.profile(db)
            if type(body.get('profile_version')) is not int or body['profile_version'] != version:
                raise InvoiceError('Your creator profile changed. Review the import again.', 409)
            if profile_missing(profile):
                raise InvoiceError('Complete the creator profile before importing existing invoices.')
            for invoice_id, number, data, provenance, extras, fingerprint in prepared:
                old = db.execute('SELECT * FROM invoices WHERE id=? OR number=?', (invoice_id, number)).fetchone()
                if old:
                    if old['id'] != invoice_id or self.unpack(old['payload']).get('import_info', {}).get('fingerprint') != fingerprint:
                        raise InvoiceError('An invoice already uses this identifier or number. No records were changed.', 409)
                    continue
                if data['include_signature'] and not profile.get('signature'):
                    raise InvoiceError('Save the original signature before importing signed invoices.')
                if data['tax_mode'] != 'none' and (profile['gst_status'] != 'registered' or Decimal(data['tax_rate']) <= 0):
                    raise InvoiceError('Confirm the creator GST registration before importing an invoice that charges GST.')
                stamp = time.time()
                data['creator'] = {**profile, **extras}
                data['payments'] = []
                data['payment_unconfirmed'] = True
                data['import_info'] = {'source_reference': provenance, 'imported_at': stamp,
                                       'document_kind': 'recreated_copy', 'fingerprint': fingerprint}
                data['history'] = [{'action': 'Existing invoice imported', 'at': stamp, 'number': number,
                                    'reason': 'Original invoice date retained. PDF recreated from reviewed source details. Payment status unconfirmed.'}]
                pdf = render_pdf(data, number, totals(data), sandbox=not self.config.live)
                db.execute("INSERT INTO invoices(id,state,number,payload,pdf,created_at,updated_at) VALUES (?,'issued',?,?,?,?,?)",
                           (invoice_id, number, self.pack(data), self.cipher.encrypt(pdf), stamp, stamp))
                # Legacy campaign identifiers do not consume the current numeric series.
                match = re.fullmatch(r'([A-Z0-9]{1,10})/(20\d{2}-\d{2})/(\d{1,6})', number)
                if match:
                    prefix, year, sequence = match.groups()
                    if year != fiscal_year(data['invoice_date']) or int(sequence) < 1:
                        raise InvoiceError('The original invoice number and date must use the same financial year.')
                    db.execute('INSERT INTO invoice_series VALUES (?,?,?) ON CONFLICT(prefix,fiscal_year) DO UPDATE SET next_number=MAX(next_number,excluded.next_number)',
                               (prefix, year, int(sequence) + 1))
            return [self.public(self.row(db, entry[0])) for entry in prepared]

    def create_batch(self, body):
        drafts = body.get('drafts')
        if not isinstance(drafts, list) or not 1 <= len(drafts) <= 10:
            raise InvoiceError('Create between 1 and 10 separate invoice drafts.')
        prepared = [(identifier(item.get('id')), clean_draft(item.get('data'))) for item in drafts if isinstance(item, dict)]
        if len(prepared) != len(drafts) or len({i for i, _ in prepared}) != len(prepared):
            raise InvoiceError('Every draft needs a different identifier.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for invoice_id, data in prepared:
                old = db.execute('SELECT * FROM invoices WHERE id=?', (invoice_id,)).fetchone()
                if old:
                    old_data = self.unpack(old['payload'])
                    if old['state'] != 'draft' or any(old_data.get(k) != v for k, v in data.items()):
                        raise InvoiceError('This draft already exists with different details. Reopen it.', 409)
                    continue
                data['payments'] = []
                data['history'] = [{'action': 'Draft created', 'at': time.time()}]
                now = time.time()
                db.execute("INSERT INTO invoices(id,state,payload,created_at,updated_at) VALUES (?,'draft',?,?,?)", (invoice_id, self.pack(data), now, now))
            return [self.public(self.row(db, invoice_id)) for invoice_id, _ in prepared]

    def update_draft(self, invoice_id, body):
        data = clean_draft(body.get('data'))
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.row(db, invoice_id)
            self.check_version(body, row['version'])
            if row['state'] != 'draft':
                raise InvoiceError('Use Edit invoice to review and save changes to a generated invoice.', 409)
            old = self.unpack(row['payload'])
            data['payments'] = old.get('payments', [])
            if old.get('deal_origin'):
                data['deal_origin'] = old['deal_origin']
            data['history'] = old['history'] + [{'action': 'Draft updated', 'at': time.time()}]
            db.execute('UPDATE invoices SET payload=?,version=version+1,updated_at=? WHERE id=?', (self.pack(data), time.time(), invoice_id))
            return self.public(self.row(db, invoice_id))

    def issue(self, invoice_id, body):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.row(db, invoice_id)
            if row['state'] in ('issued', 'sent'):
                return self.public(row)  # A retry returns the current generated document.
            self.check_version(body, row['version'])
            if row['state'] != 'draft':
                raise InvoiceError('Only a draft can be issued.', 409)
            if body.get('reviewed') is not True:
                raise InvoiceError('Review and confirm the invoice details before generating.')
            data = self.unpack(row['payload'])
            profile, profile_version = self.profile(db)
            if type(body.get('profile_version')) is not int or body['profile_version'] != profile_version:
                raise InvoiceError('Your creator profile changed. Reopen the draft to review the latest details.', 409)
            validate_generated(data, profile)
            year = fiscal_year(data['invoice_date'])
            series = db.execute('SELECT next_number FROM invoice_series WHERE prefix=? AND fiscal_year=?', (profile['prefix'], year)).fetchone()
            if not series:
                raise InvoiceError('Confirm the starting invoice number for %s in Creator profile.' % year)
            if series['next_number'] > 999999:
                raise InvoiceError('This numbering series is full. Configure another prefix.')
            number = '%s/%s/%02d' % (profile['prefix'], year, series['next_number'])
            data['creator'] = profile
            data['issued_at'] = time.time()
            data['history'].append({'action': 'Invoice issued', 'at': data['issued_at'], 'number': number})
            pdf = render_pdf(data, number, totals(data), sandbox=not self.config.live)
            db.execute('UPDATE invoice_series SET next_number=next_number+1 WHERE prefix=? AND fiscal_year=?', (profile['prefix'], year))
            db.execute("UPDATE invoices SET state='issued',number=?,payload=?,pdf=?,version=version+1,updated_at=? WHERE id=?", (number, self.pack(data), self.cipher.encrypt(pdf), time.time(), invoice_id))
            return self.public(self.row(db, invoice_id))

    def revise(self, invoice_id, body):
        changes = clean_draft(body.get('data'))
        refresh_creator = flag(body, 'use_current_profile')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.row(db, invoice_id)
            self.check_version(body, row['version'])
            if row['state'] not in ('issued', 'sent'):
                raise InvoiceError('Only a generated invoice that has not been voided can be edited.', 409)
            if body.get('reviewed') is not True:
                raise InvoiceError('Review and confirm the invoice changes before saving.')
            old = self.unpack(row['payload'])
            creator = old['creator']
            if refresh_creator:
                profile, version = self.profile(db)
                if type(body.get('profile_version')) is not int or body['profile_version'] != version:
                    raise InvoiceError('Your creator profile changed. Reopen Edit invoice to review the latest details.', 409)
                # Preserve original extras such as an imported phone number.
                creator = {**creator, **profile}
            validate_generated(changes, creator)
            if fiscal_year(changes['invoice_date']) != fiscal_year(old['invoice_date']):
                raise InvoiceError('Keep the invoice date within its original financial year to retain this invoice number.')
            paid = sum(p['amount'] + p['withheld'] for p in old.get('payments', []) if not p.get('reversed'))
            if totals(changes)['total'] < paid:
                raise InvoiceError('The invoice total cannot be less than recorded payments and withholding. Review the payment records first.')
            if changes == clean_draft(old) and creator == old['creator']:
                return self.public(row)
            stamp = time.time()
            revision = old.get('revision', 1)
            data = {**old, **changes, 'creator': creator, 'revision': revision + 1}
            data['history'] = old['history'] + [{'action': 'Invoice edited', 'at': stamp,
                                               'revision': revision + 1, 'previous_revision': revision,
                                               'creator_updated': creator != old['creator']}]
            pdf = render_pdf(data, row['number'], totals(data), sandbox=not self.config.live)
            db.execute('INSERT INTO invoice_revisions VALUES (?,?,?,?,?)',
                       (invoice_id, revision, row['payload'], row['pdf'], stamp))
            db.execute('UPDATE invoices SET payload=?,pdf=?,version=version+1,updated_at=? WHERE id=?',
                       (self.pack(data), self.cipher.encrypt(pdf), stamp, invoice_id))
            return self.public(self.row(db, invoice_id))

    def revision_pdf(self, invoice_id, revision):
        with self.store.connect() as db:
            invoice = self.row(db, invoice_id)
            saved = db.execute('SELECT pdf FROM invoice_revisions WHERE invoice_id=? AND revision=?',
                               (invoice_id, revision)).fetchone()
            if not saved:
                raise InvoiceError('Invoice version not found.', 404)
            name = re.sub(r'[^A-Za-z0-9_.-]+', '_', invoice['number'])
            return self.cipher.decrypt(saved['pdf']), '%s.pdf' % name

    def action(self, invoice_id, body):
        action = body.get('action')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.row(db, invoice_id)
            data = self.unpack(row['payload'])
            payment_id = identifier(body.get('payment_id')) if action == 'payment' else None
            if payment_id and any(p['id'] == payment_id for p in data.get('payments', [])):
                return self.public(row)
            self.check_version(body, row['version'])
            state = row['state']
            stamp = time.time()
            event = {'at': stamp}
            if action == 'archive' and state == 'draft':
                state = 'archived'
                event['action'] = 'Draft archived'
            elif action == 'restore' and state == 'archived':
                state = 'draft'
                event['action'] = 'Draft restored'
            elif action == 'sent' and state == 'issued':
                state = 'sent'
                data['sent_date'] = iso_date(body.get('date', ''), 'sent date', True)
                if data['sent_date'] > today().isoformat():
                    raise InvoiceError('A sent date cannot be in the future.')
                event.update(action='Marked as sent', date=data['sent_date'])
            elif action == 'confirm_unpaid' and state in ('issued', 'sent') and data.get('payment_unconfirmed'):
                data['payment_unconfirmed'] = False
                event['action'] = 'Confirmed no payments received'
            elif action == 'void' and state in ('issued', 'sent'):
                if any(not p.get('reversed') for p in data.get('payments', [])):
                    raise InvoiceError('Reverse recorded payments before voiding an invoice.')
                data['void_reason'] = text(body.get('reason', ''), 'reason for voiding', 300, True)
                state = 'void'
                event.update(action='Invoice voided', reason=data['void_reason'])
            elif action == 'payment' and state in ('issued', 'sent'):
                amount = cents(body.get('amount', ''), 'payment amount')
                withheld = cents(body.get('withheld', '0'), 'withholding amount')
                balance = self.public(row, detail=False)['balance']
                if amount + withheld <= 0 or amount + withheld > balance:
                    raise InvoiceError('Payment plus withholding must be positive and no greater than the outstanding balance.')
                paid_date = iso_date(body.get('date', ''), 'payment date', True)
                if paid_date > today().isoformat():
                    raise InvoiceError('A payment date cannot be in the future.')
                payment = {'id': payment_id, 'amount': amount, 'withheld': withheld, 'date': paid_date,
                           'reference': text(body.get('reference', ''), 'payment reference', 200), 'reversed': False}
                data['payments'].append(payment)
                data['payment_unconfirmed'] = False
                event.update(action='Payment recorded', payment_id=payment_id)
            elif action == 'reverse_payment' and state in ('issued', 'sent'):
                payment = next((p for p in data.get('payments', []) if p['id'] == body.get('payment_id')), None)
                if not payment or payment['reversed']:
                    raise InvoiceError('Choose a payment that has not been reversed.')
                reason = text(body.get('reason', ''), 'reversal reason', 300, True)
                payment.update(reversed=True, reversal_reason=reason, reversed_at=stamp)
                event.update(action='Payment reversed', payment_id=payment['id'], reason=reason)
            else:
                raise InvoiceError('This action is not available for the current invoice status.', 409)
            data['history'].append(event)
            db.execute('UPDATE invoices SET state=?,payload=?,version=version+1,updated_at=? WHERE id=?', (state, self.pack(data), stamp, invoice_id))
            return self.public(self.row(db, invoice_id))

    def pdf(self, invoice_id):
        with self.store.connect() as db:
            row = self.row(db, invoice_id)
            data = self.unpack(row['payload'])
            draft = row['state'] in ('draft', 'archived')
            if draft:
                profile, _ = self.profile(db)
                data['creator'] = profile
            if row['state'] == 'void':
                result = render_pdf(data, row['number'], totals(data), void=True, sandbox=not self.config.live)
            elif draft:
                result = render_pdf(data, 'DRAFT', totals(data), draft=True, sandbox=not self.config.live)
            else:
                result = self.cipher.decrypt(row['pdf'])
            name = '_'.join((data['creator'].get('display_name') or data['creator'].get('legal_name') or 'Creator', data['campaign'] or 'Invoice', row['number'] or 'Draft'))
            name = re.sub(r'[^A-Za-z0-9_.-]+', '_', name)[:160].strip('._') or 'Invoice'
            if row['state'] == 'void':
                name += '_VOID'
            if not self.config.live:
                name += '_SANDBOX'
            return result, name + '.pdf'


def register_invoices(app, store, config):
    service = Invoices(store, config)
    app.extensions['invoices'] = service
    bp = Blueprint('invoices', __name__, url_prefix='/api/invoices')

    @bp.errorhandler(InvoiceError)
    def invalid(error):
        return jsonify(error=str(error)), error.status

    def body():
        result = request.get_json(silent=True)
        if not isinstance(result, dict):
            raise InvoiceError('Send invoice details as an object.')
        return result

    @bp.get('/profile')
    def get_profile():
        with store.connect() as db:
            return jsonify(service.profile_response(db))

    @bp.put('/profile')
    def put_profile():
        return jsonify(service.save_profile(body()))

    @bp.get('/profile/signature')
    def get_signature():
        with store.connect() as db:
            profile, _ = service.profile(db)
        if not profile.get('signature'):
            raise InvoiceError('No signature is saved.', 404)
        return send_file(io.BytesIO(base64.b64decode(profile['signature'])), mimetype='image/png')

    @bp.post('/profile/signature')
    def upload_signature():
        image = request.files.get('signature')
        if image is None:
            raise InvoiceError('Choose a PNG or JPG signature.')
        try:
            version = int(request.form.get('version', ''))
        except ValueError:
            raise InvoiceError('Reopen the creator profile before uploading.') from None
        return jsonify(service.save_signature(normalized_signature(image.read(900_001)), version))

    @bp.delete('/profile/signature')
    def delete_signature():
        return jsonify(service.save_signature('', body().get('version')))

    @bp.get('')
    def listing():
        with store.connect() as db:
            records = [service.public(row, detail=False) for row in db.execute('SELECT * FROM invoices ORDER BY updated_at DESC,id')]
        return jsonify(invoices=records, today=today().isoformat(), mode=config.mode)

    @bp.post('/batch')
    def batch():
        return jsonify(invoices=service.create_batch(body()))

    @bp.post('/import')
    def import_existing():
        return jsonify(invoices=service.import_existing(body()))

    @bp.post('/calculate')
    def calculate():
        return jsonify(totals=totals(clean_draft(body())))

    @bp.post('/extract')
    def extract_details():
        from .invoice_extract import extract, MAX_UPLOAD
        if request.mimetype == 'multipart/form-data':
            uploads = request.files.getlist('attachment') + request.files.getlist('screenshot')
            if len(uploads) > 1:
                raise InvoiceError('Read one PDF or screenshot at a time.')
            raw = uploads[0].read(MAX_UPLOAD + 1) if uploads else None
            if raw is not None and (raw.lstrip().startswith(b'%PDF-') or uploads[0].mimetype == 'application/pdf'
                                    or (uploads[0].filename or '').lower().endswith('.pdf')):
                return jsonify(extract(request.form.get('message', ''), pdf=raw))
            return jsonify(extract(request.form.get('message', ''), raw))
        return jsonify(extract(body().get('message', '')))

    @bp.get('/<invoice_id>')
    def detail(invoice_id):
        with store.connect() as db:
            return jsonify(service.public(service.row(db, invoice_id)))

    @bp.put('/<invoice_id>')
    def update(invoice_id):
        return jsonify(service.update_draft(invoice_id, body()))

    @bp.post('/<invoice_id>/issue')
    def issue(invoice_id):
        return jsonify(service.issue(invoice_id, body()))

    @bp.post('/<invoice_id>/actions')
    def actions(invoice_id):
        return jsonify(service.action(invoice_id, body()))

    @bp.post('/<invoice_id>/revise')
    def revise(invoice_id):
        return jsonify(service.revise(invoice_id, body()))

    @bp.get('/<invoice_id>/revisions/<int:revision>/pdf')
    def revision_pdf(invoice_id, revision):
        result, filename = service.revision_pdf(invoice_id, revision)
        return send_file(io.BytesIO(result), mimetype='application/pdf', as_attachment=True, download_name=filename)

    @bp.get('/<invoice_id>/pdf')
    def pdf(invoice_id):
        result, filename = service.pdf(invoice_id)
        return send_file(io.BytesIO(result), mimetype='application/pdf', as_attachment=True, download_name=filename)

    @bp.get('/<invoice_id>/signature')
    def invoice_signature(invoice_id):
        with store.connect() as db:
            row = service.row(db, invoice_id)
            data = service.unpack(row['payload'])
        signature = data.get('creator', {}).get('signature')
        if not data.get('include_signature') or not signature:
            raise InvoiceError('This invoice has no saved signature.', 404)
        return send_file(io.BytesIO(base64.b64decode(signature)), mimetype='image/png')

    app.register_blueprint(bp)
