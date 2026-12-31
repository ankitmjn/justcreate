"""Reviewed invoice creation and ledger backed payment reply drafts."""
import time
import uuid
from decimal import Decimal

from itsdangerous import BadSignature, URLSafeTimedSerializer

from .business import forecast
from .invoices import InvoiceError, clean_draft, today, totals


SCHEMA = '''
CREATE TABLE IF NOT EXISTS deal_invoice_origins (
 deal_id TEXT NOT NULL REFERENCES deals(id), agreement_version INTEGER NOT NULL,
 invoice_id TEXT NOT NULL UNIQUE, PRIMARY KEY(deal_id,agreement_version)
);
CREATE TABLE IF NOT EXISTS payment_reply_contexts (
 draft_id TEXT PRIMARY KEY REFERENCES drafts(id), payload BLOB NOT NULL
);
'''


def amount(value):
    return format(Decimal(value) / 100, '.2f')


class DealPayments:
    def __init__(self, workspace):
        self.workspace = workspace
        self.business = workspace.business
        self.brands = self.business.brands
        self.store, self.invoices = workspace.store, workspace.invoices
        self.signer = URLSafeTimedSerializer(self.business.config.secret, salt='payment-follow-up')
        with self.store.connect() as db:
            db.executescript(SCHEMA)

    def attach(self, db):
        """Use one transaction to check the ledger and claim a reviewed reply."""
        db.execute('ATTACH DATABASE ? AS payment_ledger', (str(self.invoices.store.path),))

    def records(self, db, deal_id):
        return [self.invoices.public(row, detail=False) for row in db.execute('''
            SELECT i.* FROM payment_ledger.invoices i
            JOIN business_invoice_links l ON l.invoice_id=i.id
            WHERE l.deal_id=? ORDER BY i.id''', (deal_id,))]

    def create_invoice(self, deal_id, body):
        if any(type(body.get(key)) is not int for key in ('agreement_version', 'deal_version', 'plan_version')):
            raise InvoiceError('Reload the deal before creating its invoice.', 409)
        with self.store.connect() as db:
            self.attach(db)
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not row:
                raise InvoiceError('Deal not found.', 404)
            deal = dict(row)
            plan, plan_version = self.business.read_plan(db, deal_id)
            agreement = self.workspace.agreement(db, deal, plan)
            origin = db.execute('SELECT invoice_id FROM deal_invoice_origins WHERE deal_id=? AND agreement_version=?',
                                (deal_id, body.get('agreement_version'))).fetchone()
            if origin:
                invoice = db.execute('SELECT * FROM payment_ledger.invoices WHERE id=?', (origin['invoice_id'],)).fetchone()
                link = db.execute('SELECT deal_id FROM business_invoice_links WHERE invoice_id=?', (origin['invoice_id'],)).fetchone()
                if invoice and link and link['deal_id'] == deal_id:
                    return dict(invoice=self.invoices.public(invoice), existing=True)
                raise InvoiceError('This agreement already created an invoice. Review its existing invoice link.', 409)
            for key, expected in (('agreement_version', agreement['version']), ('deal_version', deal['version']), ('plan_version', plan_version)):
                if type(body.get(key)) is not int or body[key] != expected:
                    raise InvoiceError('This deal changed. Reload before creating its invoice.', 409)
            latest = db.execute('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if body.get('message_id') != (latest['id'] if latest else None):
                raise InvoiceError('A new message arrived. Review it before creating the invoice.', 409)
            if agreement['status'] != 'confirmed':
                raise InvoiceError('Confirm the current agreement before creating its invoice.', 409)
            if deal['dismissed_at'] or deal['stage'] in ('declined', 'archived', 'paid', 'not_campaign'):
                raise InvoiceError('Restore this deal to an active stage before creating an invoice.', 409)
            if deal['currency'] != 'INR':
                raise InvoiceError('Deal invoices currently support INR only.')
            if any(i['state'] in ('draft', 'issued', 'sent') for i in self.records(db, deal_id)):
                raise InvoiceError('This deal already has an active invoice. Review it before creating another.', 409)
            terms = agreement['confirmed_terms']
            estimate = forecast(terms['value'], plan)
            if estimate['invoice_base'] <= 0:
                raise InvoiceError('The invoice fee must be greater than zero.')
            mode = body.get('tax_mode')
            charges_gst = Decimal(plan['gst_rate']) > 0
            if (charges_gst and mode not in ('igst', 'cgst_sgst')) or (not charges_gst and mode != 'none'):
                raise InvoiceError('Choose the GST treatment matching the saved campaign plan.')
            # A single agreed bundle must not multiply the fee by the number of deliverables.
            # Preserve inclusive totals exactly, including rounding to the paisa.
            inclusive = bool(plan['gst_inclusive'])
            description = terms['deliverables']
            if len(description) > 1000 or len(description.splitlines()) > 20:
                raise InvoiceError('The agreed scope is too long for one invoice line. Shorten it in the agreement or create and link an invoice manually.')
            invoice_date = today().isoformat()
            due = terms['payment_due']
            source = '\n\n'.join('%s: %s' % (label, terms.get(key) or 'Not agreed') for key, label in (
                ('brand', 'Brand'), ('value', 'Agreed fee in INR'), ('deliverables', 'Deliverables'),
                ('usage_rights', 'Usage rights'), ('payment_terms', 'Payment terms'),
                ('submission_due', 'Submission date'), ('publication_due', 'Publication date'),
                ('payment_due', 'Payment date')))
            data = clean_draft(dict(
                campaign=terms['brand'][:180], client_name=terms['brand'], client_address='',
                items=[dict(description=description, quantity=1,
                            unit_price=amount(estimate['invoice_total'] if inclusive else estimate['invoice_base']))],
                tax_mode=mode, tax_rate=plan['gst_rate'], tax_inclusive=inclusive,
                invoice_date='' if due and due < invoice_date else invoice_date,
                publication_date=plan['published_on'], due_date=due,
                terms=terms['payment_terms'], show_terms=True, show_campaign=True,
                source=source))
            if totals(data)['total'] != estimate['invoice_total']:
                raise InvoiceError('Review the tax rounding in the campaign plan before creating this invoice.')
            invoice_id, now = str(uuid.uuid4()), time.time()
            data.update(payments=[], history=[dict(action='Draft created from confirmed agreement', at=now)],
                        deal_origin=dict(deal_id=deal_id, agreement_version=agreement['version'], terms=terms))
            db.execute('INSERT INTO payment_ledger.invoices(id,state,payload,created_at,updated_at) VALUES (?,?,?,?,?)',
                       (invoice_id, 'draft', self.invoices.pack(data), now, now))
            db.execute('INSERT INTO business_invoice_links(invoice_id,deal_id) VALUES (?,?)', (invoice_id, deal_id))
            db.execute('INSERT INTO deal_invoice_origins VALUES (?,?,?)', (deal_id, agreement['version'], invoice_id))
            # Stale plan forms must not silently unlink the new invoice when saved.
            db.execute('INSERT OR REPLACE INTO business_plans VALUES (?,?,?,?)',
                       (deal_id, self.invoices.pack(plan), plan_version + 1, now))
            invoice = db.execute('SELECT * FROM payment_ledger.invoices WHERE id=?', (invoice_id,)).fetchone()
            return dict(invoice=self.invoices.public(invoice), existing=False)

    def ledger_snapshot(self, db, deal_id):
        records = self.records(db, deal_id)
        issued = [i for i in records if i['state'] in ('issued', 'sent')]
        if any(not i['payment_confirmed'] for i in issued):
            raise InvoiceError('Confirm the imported invoices’ payment records before drafting a follow up.', 409)
        outstanding = [i for i in issued if i['balance'] > 0]
        if not outstanding:
            raise InvoiceError('There is no outstanding balance on an issued invoice for this deal.', 409)
        if any(i['state'] != 'sent' for i in outstanding):
            raise InvoiceError('Share the issued invoice and mark it as sent before drafting a payment follow up.', 409)
        return dict(deal_id=deal_id, date=today().isoformat(),
                    invoices=[dict(id=i['id'], version=i['version']) for i in records]), outstanding

    def propose(self, deal_id, body):
        with self.store.connect() as db:
            self.attach(db)
            db.execute('BEGIN IMMEDIATE')
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not deal:
                raise InvoiceError('Deal not found.', 404)
            if deal['dismissed_at']:
                raise InvoiceError('Restore this deal before drafting a payment follow up.', 409)
            if deal['currency'] != 'INR':
                raise InvoiceError('Payment follow ups currently support INR only.')
            latest = db.execute('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if (not latest or body.get('message_id') != latest['id']
                    or type(body.get('deal_version')) is not int or body['deal_version'] != deal['version']):
                raise InvoiceError('The conversation changed. Reload before drafting a follow up.', 409)
            if self.brands.reply_window(deal)['mode'] == 'human_agent':
                raise InvoiceError('Generated payment replies are unavailable in the Instagram Human Agent window.', 409)
            snapshot, outstanding = self.ledger_snapshot(db, deal_id)
            snapshot['message_id'] = latest['id']
            balance = sum(i['balance'] for i in outstanding)
            parts = []
            for i in outstanding:
                timing = ('overdue since ' if i['due_date'] < snapshot['date'] else 'due on ') + i['due_date'] if i['due_date'] else 'no due date recorded'
                parts.append('%s: INR %s outstanding, %s.' % (i['number'], amount(i['balance']), timing))
            text = 'Hi, following up on payment for %s.\n\n%s\n\nThe total outstanding balance is INR %s after recorded payments and withholding. Could you confirm the expected payment date? Thank you.' % (deal['brand'] or 'our campaign', '\n'.join(parts), amount(balance))
            limit = 1000 if deal['channel'] == 'instagram' else 10000
            if len(text) > limit:
                raise InvoiceError('This payment summary is too long for the conversation. Review the invoices and write a shorter reply.')
            return dict(body=text, payment_context=self.signer.dumps(snapshot), balance=balance,
                        invoices=outstanding, message_id=latest['id'])

    def validate(self, db, context, deal_id, message_id):
        current, _ = self.ledger_snapshot(db, deal_id)
        current['message_id'] = message_id
        if context != current:
            raise InvoiceError('Payment records or invoice links changed. Draft a new payment follow up and review the current balance.', 409)

    def save_context(self, db, draft, body):
        existing = db.execute('SELECT payload FROM payment_reply_contexts WHERE draft_id=?', (draft['id'],)).fetchone()
        if body.get('clear_payment_context') is True:
            db.execute('DELETE FROM payment_reply_contexts WHERE draft_id=?', (draft['id'],))
            return False
        if body.get('payment_context'):
            if not isinstance(body['payment_context'], str):
                raise InvoiceError('Draft a new payment follow up before saving.', 409)
            try:
                context = self.signer.loads(body['payment_context'], max_age=3600)
            except (BadSignature, TypeError):
                raise InvoiceError('This payment draft expired. Draft a new follow up.', 409) from None
        elif existing:
            context = self.invoices.unpack(existing['payload'])
        else:
            return False
        self.validate(db, context, draft['deal_id'], draft['message_id'])
        db.execute('INSERT OR REPLACE INTO payment_reply_contexts VALUES (?,?)', (draft['id'], self.invoices.pack(context)))
        # Generated financial templates must not teach a personal reply style.
        db.execute("UPDATE drafts SET source='payment_follow_up',media_kit_version=0 WHERE id=?", (draft['id'],))
        return True

    def validate_draft(self, draft, db=None):
        if db is None:
            with self.store.connect() as connection:
                self.attach(connection)
                return self.validate_draft(draft, connection)
        row = db.execute('SELECT payload FROM payment_reply_contexts WHERE draft_id=?', (draft['id'],)).fetchone()
        if row:
            self.validate(db, self.invoices.unpack(row['payload']), draft['deal_id'], draft['message_id'])
        return bool(row)
