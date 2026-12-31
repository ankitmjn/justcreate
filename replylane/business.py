"""Creator business plans and reminders, connected to the existing invoice ledger."""
import base64
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import EmailMessage

from flask import Blueprint, jsonify, request

from .brand_email import EmailError
from .invoices import InvoiceError, cents, flag, identifier, integer, iso_date, rounded, text


IST = timezone(timedelta(hours=5, minutes=30))
SCHEMA = '''
CREATE TABLE IF NOT EXISTS business_plans (
 deal_id TEXT PRIMARY KEY REFERENCES deals(id), payload BLOB NOT NULL,
 version INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS business_invoice_links (
 invoice_id TEXT PRIMARY KEY, deal_id TEXT NOT NULL REFERENCES deals(id)
);
CREATE INDEX IF NOT EXISTS business_links_deal ON business_invoice_links(deal_id);
CREATE TABLE IF NOT EXISTS business_tasks (
 id TEXT PRIMARY KEY, payload BLOB NOT NULL, version INTEGER NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS business_notifications (
 id TEXT PRIMARY KEY, read_at REAL NOT NULL DEFAULT 0, snooze_until TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS business_preferences (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS business_digests (
 day TEXT NOT NULL, account TEXT NOT NULL, status TEXT NOT NULL,
 detail TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL, PRIMARY KEY(day,account)
);
'''
DEFAULT_PLAN = dict(agency_mode='none', agency_value='0', agency_treatment='before_invoice',
                    tds_rate='0', tds_base='invoice', gst_rate='0', gst_inclusive=False,
                    payment_due='', approval_status='not_required', approval_due='',
                    submission_due='', submitted_on='', publication_due='', published_on='',
                    publication_url='', tds_status='not_expected', tds_due='', notes='')
DEFAULT_PREFS = dict(enabled=False, account='', hour=9, lead_days=5)
TASK_KINDS = {'gst_return': 'GST return', 'gst_payment': 'GST payment',
              'tds': 'TDS confirmation', 'other': 'Other reminder'}
ACTIVE_STAGES = ('new', 'negotiating', 'confirmed', 'content_due', 'posted', 'payment_pending')


def payment_summary(deal, invoices):
    """Display recorded invoice payments without changing the campaign lifecycle."""
    labels = {'not_agreed': 'Not agreed', 'unpaid': 'Unpaid', 'part_paid': 'Partly paid', 'paid': 'Paid'}
    if not invoices:
        status = deal.get('payment', 'not_agreed')
        return dict(source='manual', status=status, label=labels.get(status, 'Not agreed'),
                    count=0, cash=None, withheld=None, balance=None, overdue=False, currency=deal['currency'])
    issued = [i for i in invoices if i['state'] in ('issued', 'sent')]
    confirmed = [i for i in issued if i['payment_confirmed']]
    unknown = len(confirmed) != len(issued)
    cash = sum(i['cash_received'] for i in confirmed)
    withheld = sum(i['withheld'] for i in confirmed)
    balance = sum(i['balance'] for i in confirmed)
    if not issued:
        status, label = 'not_invoiced', 'Not invoiced'
    elif unknown:
        status, label = 'payment_unknown', 'Payment unconfirmed'
    elif balance == 0:
        status, label = 'paid', 'Paid'
    elif cash + withheld:
        status, label = 'part_paid', 'Partly paid'
    else:
        status, label = 'unpaid', 'Unpaid'
    return dict(source='invoices', status=status, label=label, count=len(issued),
                cash=cash, withheld=withheld, balance=None if unknown else balance,
                overdue=any(i['overdue'] for i in confirmed), currency='INR')


def now_local():
    return datetime.now(IST)


def choice(body, key, options, default):
    value = body.get(key, default)
    if not isinstance(value, str) or value not in options:
        raise InvoiceError('Choose a valid %s.' % key.replace('_', ' '))
    return value


def clean_plan(body):
    if not isinstance(body, dict):
        raise InvoiceError('Enter campaign plan details.')
    p = dict(DEFAULT_PLAN)
    p['agency_mode'] = choice(body, 'agency_mode', ('none', 'percent', 'fixed'), 'none')
    p['agency_treatment'] = choice(body, 'agency_treatment', ('before_invoice', 'separate_expense'), 'before_invoice')
    p['tds_base'] = choice(body, 'tds_base', ('invoice', 'gross'), 'invoice')
    for key in ('agency_value', 'tds_rate', 'gst_rate'):
        amount = cents(body.get(key, '0'), key.replace('_', ' '))
        if (key != 'agency_value' or p['agency_mode'] == 'percent') and amount > 10000:
            raise InvoiceError('Rates must be between zero and 100 percent.')
        p[key] = str(Decimal(amount) / 100)
    p['gst_inclusive'] = flag(body, 'gst_inclusive')
    p['approval_status'] = choice(body, 'approval_status', ('not_required', 'pending', 'submitted', 'changes', 'approved'), 'not_required')
    p['tds_status'] = choice(body, 'tds_status', ('not_expected', 'pending', 'confirmed'), 'not_expected')
    for key in ('payment_due', 'approval_due', 'submission_due', 'submitted_on', 'publication_due', 'published_on', 'tds_due'):
        p[key] = iso_date(body.get(key, ''), key.replace('_', ' '))
    for key in ('submitted_on', 'published_on'):
        if p[key] and p[key] > now_local().date().isoformat():
            raise InvoiceError('Actual submission and publication dates cannot be in the future.')
    p['publication_url'] = text(body.get('publication_url', ''), 'publication link', 2000)
    if p['publication_url']:
        from urllib.parse import urlsplit
        url = urlsplit(p['publication_url'])
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise InvoiceError('Use an HTTPS publication link without account credentials.')
    p['notes'] = text(body.get('notes', ''), 'plan notes', 3000)
    return p


def forecast(value, p):
    """All amounts are integer minor units. Rates are explicitly chosen, never inferred."""
    agreed = cents(value or '0', 'agreed fee')
    gst_rate = Decimal(p['gst_rate']) / 100
    gross = rounded(Decimal(agreed) / (1 + gst_rate)) if p['gst_inclusive'] else agreed
    agency = (rounded(Decimal(gross) * Decimal(p['agency_value']) / 100)
              if p['agency_mode'] == 'percent' else cents(p['agency_value']) if p['agency_mode'] == 'fixed' else 0)
    if agency > gross:
        raise InvoiceError('The agency fee cannot exceed the agreed fee before GST.')
    invoice_base = gross - agency if p['agency_treatment'] == 'before_invoice' else gross
    withholding_base = invoice_base if p['tds_base'] == 'invoice' else gross
    tds = rounded(Decimal(withholding_base) * Decimal(p['tds_rate']) / 100)
    if tds > invoice_base:
        raise InvoiceError('Expected TDS cannot exceed the invoice fee before GST.')
    gst = agreed - gross if p['gst_inclusive'] and invoice_base == gross else rounded(Decimal(invoice_base) * gst_rate)
    invoice_total = invoice_base + gst
    bank = invoice_total - tds
    separate_fee = agency if p['agency_treatment'] == 'separate_expense' else 0
    return dict(agreed=agreed, gross=gross, agency=agency, invoice_base=invoice_base, tds=tds,
                gst=gst, invoice_total=invoice_total, bank_receipt=bank,
                after_gst_and_agency=bank - gst - separate_fee)


class Business:
    def __init__(self, brands, invoices, config):
        self.brands, self.invoices, self.config = brands, invoices, config
        self.store = brands.store
        self.lock = threading.RLock()
        self.thread = None
        with self.store.connect() as db:
            db.executescript(SCHEMA)
            db.execute("UPDATE business_digests SET status='unknown', detail='Sending was interrupted. Check Sent; this digest will not be retried.' WHERE status='sending'")

    def read_plan(self, db, deal_id):
        row = db.execute('SELECT * FROM business_plans WHERE deal_id=?', (deal_id,)).fetchone()
        return ({**DEFAULT_PLAN, **self.invoices.unpack(row['payload'])}, row['version']) if row else (dict(DEFAULT_PLAN), 0)

    def invoice_records(self):
        with self.invoices.store.connect() as db:
            return [self.invoices.public(row, detail=False) for row in db.execute('SELECT * FROM invoices ORDER BY updated_at DESC')]

    def payment_for_deal(self, deal):
        links = self.store.all('SELECT invoice_id FROM business_invoice_links WHERE deal_id=?', (deal['id'],))
        if not links:
            return payment_summary(deal, [])
        ids = [row['invoice_id'] for row in links]
        with self.invoices.store.connect() as db:
            rows = db.execute('SELECT * FROM invoices WHERE id IN (' + ','.join('?' for _ in ids) + ')', ids)
            records = [self.invoices.public(row, detail=False) for row in rows]
        return payment_summary(deal, records)

    def summarize(self, deal, plan, version, invoices):
        actual = [i for i in invoices if i['state'] in ('issued', 'sent')]
        confirmed = [i for i in actual if i['payment_confirmed']]
        amounts, warning = None, ''
        try:
            amounts = forecast(deal['value'], plan)
        except InvoiceError as exc:
            warning = str(exc)
        return dict(deal={key: deal[key] for key in ('id', 'brand', 'name', 'subject', 'channel', 'stage', 'value', 'currency', 'version', 'deadline', 'follow_up', 'payment', 'dismissed_at')},
                    plan=plan, version=version, forecast=amounts, warning=warning, invoices=invoices,
                    payment_summary=payment_summary(deal, invoices),
                    actual=dict(invoiced=sum(i['totals']['total'] for i in actual),
                                cash=sum(i['cash_received'] for i in confirmed),
                                withheld=sum(i['withheld'] for i in confirmed),
                                balance=sum(i['balance'] for i in confirmed),
                                unconfirmed=sum(not i['payment_confirmed'] for i in actual),
                                count=len(actual)))

    def read_deal(self, deal_id):
        records = self.invoice_records()
        with self.store.connect() as db:
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not deal:
                raise InvoiceError('Campaign not found.', 404)
            p, version = self.read_plan(db, deal_id)
            links = {r['invoice_id']: r['deal_id'] for r in db.execute('SELECT * FROM business_invoice_links')}
        result = self.summarize(dict(deal), p, version, [i for i in records if links.get(i['id']) == deal_id])
        result['available_invoices'] = [i for i in records if i['state'] not in ('void', 'archived') and (i['id'] not in links or links[i['id']] == deal_id)]
        return result

    def validate_currency(self, deal_id, currency):
        if currency != 'INR' and self.store.one('SELECT 1 FROM business_invoice_links WHERE deal_id=?', (deal_id,)):
            raise InvoiceError('Unlink INR invoices before changing the campaign currency.')

    def save_plan(self, deal_id, body):
        p = clean_plan(body.get('plan'))
        ids = body.get('invoice_ids', [])
        if not isinstance(ids, list) or len(ids) > 100 or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise InvoiceError('Choose distinct invoices, up to 100 per campaign.')
        records = {i['id']: i for i in self.invoice_records()}
        fee = text(body.get('value', ''), 'agreed fee', 30)
        if fee:
            cents(fee, 'agreed fee')
        currency = text(body.get('currency', 'INR'), 'currency', 3).upper()
        if not re.fullmatch('[A-Z]{3}', currency):
            raise InvoiceError('Use a three letter currency.')
        forecast(fee, p)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not deal:
                raise InvoiceError('Campaign not found.', 404)
            _, version = self.read_plan(db, deal_id)
            self.invoices.check_version(body, version)
            if type(body.get('deal_version')) is not int or body['deal_version'] != deal['version']:
                raise InvoiceError('The partnership changed. Reload before saving the plan.', 409)
            old_ids = {r['invoice_id'] for r in db.execute('SELECT invoice_id FROM business_invoice_links WHERE deal_id=?', (deal_id,))}
            if ids and currency != 'INR':
                raise InvoiceError('Existing invoices are in INR. Link them only to an INR campaign.')
            for invoice_id in ids:
                if invoice_id not in records or (invoice_id not in old_ids and records[invoice_id]['state'] in ('void', 'archived')):
                    raise InvoiceError('Choose an existing active invoice.')
                link = db.execute('SELECT deal_id FROM business_invoice_links WHERE invoice_id=?', (invoice_id,)).fetchone()
                if link and link['deal_id'] != deal_id:
                    raise InvoiceError('An invoice is already linked to another campaign.', 409)
            db.execute('DELETE FROM business_invoice_links WHERE deal_id=?', (deal_id,))
            db.executemany('INSERT INTO business_invoice_links VALUES (?,?)', [(i, deal_id) for i in ids])
            db.execute('INSERT INTO business_plans VALUES (?,?,?,?) ON CONFLICT(deal_id) DO UPDATE SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at',
                       (deal_id, self.invoices.pack(p), version + 1, time.time()))
            db.execute('UPDATE deals SET value=?,currency=?,deadline=?,user_edited=1,version=version+1,updated_at=? WHERE id=?',
                       (fee, currency, p['submission_due'], time.time(), deal_id))
        return self.read_deal(deal_id)

    def preferences(self, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.preferences(connection)
        row = db.execute('SELECT * FROM business_preferences WHERE singleton=1').fetchone()
        data = {**DEFAULT_PREFS, **self.invoices.unpack(row['payload'])} if row else dict(DEFAULT_PREFS)
        return {**data, 'version': row['version'] if row else 0}

    def save_preferences(self, body):
        data = dict(enabled=flag(body, 'enabled'), hour=integer(body.get('hour', 9), 'Digest hour', 0, 23),
                    lead_days=integer(body.get('lead_days', 5), 'Reminder lead days', 1, 30), account='')
        with self.brands.email_lock, self.lock, self.store.connect() as db:
            current = self.preferences(db)
            self.invoices.check_version(body, current['version'])
            if data['enabled']:
                accounts = self.brands.email.accounts(db)
                account = body.get('account')
                if not self.config.live or not accounts:
                    raise InvoiceError('Connect Gmail in the live workspace before enabling daily email.')
                if account not in accounts:
                    raise InvoiceError('The connected mailbox changed. Review the recipient again.', 409)
                data['account'] = account
            db.execute('INSERT INTO business_preferences VALUES (1,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,version=excluded.version',
                       (self.invoices.pack(data), current['version'] + 1))
        return self.preferences()

    def tasks(self):
        return [dict(id=r['id'], version=r['version'], **self.invoices.unpack(r['payload']))
                for r in self.store.all('SELECT * FROM business_tasks ORDER BY updated_at DESC')]

    def save_task(self, task_id, body):
        task_id = identifier(task_id)
        data = dict(title=text(body.get('title', ''), 'reminder title', 180, True),
                    kind=choice(body, 'kind', TASK_KINDS, 'other'),
                    due=iso_date(body.get('due', ''), 'due date', True),
                    completed=flag(body, 'completed'), notes=text(body.get('notes', ''), 'reminder notes', 1000))
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM business_tasks WHERE id=?', (task_id,)).fetchone()
            self.invoices.check_version(body, row['version'] if row else 0)
            version = row['version'] + 1 if row else 1
            db.execute('INSERT INTO business_tasks VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at',
                       (task_id, self.invoices.pack(data), version, time.time()))
        return dict(id=task_id, version=version, **data)

    def overview(self):
        records = self.invoice_records()
        with self.store.connect() as db:
            links = {r['invoice_id']: r['deal_id'] for r in db.execute('SELECT * FROM business_invoice_links')}
            deals = []
            for row in db.execute("SELECT * FROM deals WHERE dismissed_at=0 AND stage NOT IN ('inbox','not_campaign','declined','archived') ORDER BY updated_at DESC"):
                p, version = self.read_plan(db, row['id'])
                deals.append(self.summarize(dict(row), p, version, [i for i in records if links.get(i['id']) == row['id']]))
        confirmed = [i for i in records if i['state'] in ('issued', 'sent') and i['payment_confirmed']]
        forecasts = {}
        for row in deals:
            if row['deal']['stage'] in ACTIVE_STAGES and row['forecast']:
                currency = row['deal']['currency']
                forecasts[currency] = forecasts.get(currency, 0) + row['forecast']['bank_receipt']
        return dict(deals=deals, forecasts=forecasts,
                    ledger=dict(balance=sum(i['balance'] for i in confirmed), cash=sum(i['cash_received'] for i in confirmed),
                                overdue=sum(i['balance'] for i in confirmed if i['overdue']),
                                unconfirmed=sum(i['state'] in ('issued', 'sent') and not i['payment_confirmed'] for i in records)),
                    today=now_local().date().isoformat(), sandbox=not self.config.live)

    def notifications(self):
        today = now_local().date()
        prefs, entries = self.preferences(), []
        records = self.invoice_records()
        with self.store.connect() as db:
            states = {r['id']: dict(r) for r in db.execute('SELECT * FROM business_notifications')}
            links = {r['invoice_id']: r['deal_id'] for r in db.execute('SELECT * FROM business_invoice_links')}
            plans = [(dict(r), *self.read_plan(db, r['id'])) for r in db.execute('SELECT * FROM deals WHERE dismissed_at=0')]

        def add(kind, entity, due, title, detail='', destination='business', deal_id='', invoice_id='', task_id=''):
            if not due:
                return
            delta = (datetime.fromisoformat(due).date() - today).days
            if delta > prefs['lead_days']:
                return
            phase = 'overdue' if delta < 0 else 'today' if delta == 0 else 'upcoming'
            stable_id = hashlib.sha256(json.dumps([kind, entity, due]).encode()).hexdigest()[:32]
            ident = hashlib.sha256(json.dumps([kind, entity, due, phase]).encode()).hexdigest()[:32]
            state = states.get(ident, {})
            if states.get(stable_id, {}).get('snooze_until', '') > today.isoformat():
                return
            entries.append(dict(id=ident, kind=kind, due=due, phase=phase, title=title, detail=detail,
                                read=bool(state.get('read_at')), destination=destination, deal_id=deal_id,
                                invoice_id=invoice_id, task_id=task_id, snooze_id=stable_id))

        for invoice in records:
            if invoice['state'] not in ('issued', 'sent') or not invoice['payment_confirmed'] or invoice['balance'] <= 0:
                continue
            label = invoice['number'] or invoice['campaign'] or invoice['client_name']
            add('payment', invoice['id'], invoice['due_date'], 'Payment: ' + label,
                'INR %.2f outstanding with %s' % (invoice['balance'] / 100, invoice['client_name']),
                'invoice-editor', links.get(invoice['id'], ''), invoice['id'])
        for deal, p, version in plans:
            if deal['stage'] not in ACTIVE_STAGES:
                continue
            label = deal['brand'] or deal['subject'] or deal['name'] or 'Campaign'
            args = dict(destination='business-deal', deal_id=deal['id'])
            if p['approval_status'] not in ('not_required', 'approved'):
                add('campaign', deal['id'] + ':approval', p['approval_due'], 'Brand approval: ' + label, **args)
            if not p['submitted_on']:
                add('campaign', deal['id'] + ':submission', p['submission_due'] or deal['deadline'], 'Content submission: ' + label, **args)
            if not p['published_on'] and deal['stage'] not in ('posted', 'payment_pending'):
                add('campaign', deal['id'] + ':publication', p['publication_due'], 'Publication: ' + label, **args)
            if p['tds_status'] == 'pending':
                add('tds', deal['id'], p['tds_due'], 'Confirm TDS: ' + label, 'Check the deduction against your tax records.', **args)
            add('campaign', deal['id'] + ':followup', deal['follow_up'], 'Follow up: ' + label, **args)
            issued = [i for i in records if links.get(i['id']) == deal['id'] and i['state'] in ('issued', 'sent')]
            if not issued and deal['payment'] != 'paid':
                add('payment', deal['id'], p['payment_due'], 'Expected payment: ' + label,
                    'Based on your campaign plan. No issued invoice is linked.', **args)
        for task in self.tasks():
            if not task['completed']:
                add('tax' if task['kind'].startswith('gst_') else task['kind'], task['id'], task['due'],
                    task['title'], TASK_KINDS[task['kind']], 'reminders', task_id=task['id'])
        entries.sort(key=lambda r: (r['due'], r['title'], r['id']))
        return entries

    def notification_action(self, body):
        ids = body.get('ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 1000 or not all(isinstance(i, str) for i in ids):
            raise InvoiceError('Choose reminders to update.')
        action = choice(body, 'action', ('read', 'unread', 'snooze'), 'read')
        until = ''
        if action == 'snooze':
            days = integer(body.get('days'), 'Snooze days', 1, 30)
            until = (now_local().date() + timedelta(days=days)).isoformat()
        valid = {n['id']: n for n in self.notifications()}
        if not set(ids) <= set(valid):
            raise InvoiceError('These reminders changed. Refresh the reminder centre.', 409)
        with self.store.connect() as db:
            for ident in set(ids):
                if action == 'snooze':
                    ident = valid[ident]['snooze_id']
                db.execute('INSERT OR IGNORE INTO business_notifications(id) VALUES (?)', (ident,))
                if action == 'snooze':
                    db.execute('UPDATE business_notifications SET snooze_until=? WHERE id=?', (until, ident))
                else:
                    db.execute('UPDATE business_notifications SET read_at=? WHERE id=?', (time.time() if action == 'read' else 0, ident))
        return dict(ok=True)

    def digest_preview(self):
        notes = self.notifications()
        prefs = self.preferences()
        lines = ['Your JustCreate reminders for ' + now_local().date().isoformat(), '']
        for i, note in enumerate(notes, 1):
            lines.append('%s. %s, due %s (%s)' % (i, note['title'], note['due'], note['phase']))
            if note['detail']:
                lines.append('   ' + note['detail'])
        if not notes:
            lines.append('Nothing needs your attention in the reminder window.')
        lines += ['', 'Open your workspace: ' + self.config.base_url + '/#reminders',
                  'Manage the daily digest in JustCreate, Reminders. Times use Asia/Kolkata.']
        return dict(recipient=prefs['account'] or next(iter(self.brands.email.accounts()), ''),
                    subject='JustCreate: %s reminders for %s' % (len(notes), now_local().date().isoformat()),
                    body='\n'.join(lines), count=len(notes))

    def reminder_state(self):
        notes = self.notifications()
        prefs = self.preferences()
        accounts = self.brands.email.accounts()
        gmail = prefs['account'] if prefs['account'] in accounts else next(iter(accounts), '')
        last = self.store.one('SELECT day,status,detail FROM business_digests ORDER BY updated_at DESC LIMIT 1')
        return dict(notifications=notes, unread=sum(not n['read'] for n in notes), preferences=prefs,
                    gmail_account=gmail, gmail_accounts=accounts, gmail_connected=bool(accounts),
                    account_changed=bool(prefs['enabled'] and prefs['account'] not in accounts),
                    tasks=self.tasks(), last_digest=last, sandbox=not self.config.live,
                    today=now_local().date().isoformat())

    def send_due_digest(self):
        # One account-bound digest per IST day. An ambiguous send is never retried.
        if not self.config.live:
            return
        with self.brands.email_lock, self.lock:
            prefs, now = self.preferences(), now_local()
            if (not prefs['enabled'] or now.hour < prefs['hour'] or
                    prefs['account'] not in self.brands.email.accounts()):
                return
            preview = self.digest_preview()
            if not preview['count']:
                return
            # Resolve token refresh failures before claiming a delivery.
            day, account = now.date().isoformat(), prefs['account']
            if self.store.one('SELECT 1 FROM business_digests WHERE day=? AND account=?', (day, account)):
                return
            token = self.brands.email.access_token(account)
            message = EmailMessage()
            message['From'] = message['To'] = account
            message['Subject'] = preview['subject']
            message['Message-ID'] = '<replylane-digest-%s-%s@replylane.local>' % (day, hashlib.sha256(account.encode()).hexdigest()[:16])
            message.set_content(preview['body'])
            with self.store.connect() as db:
                changed = db.execute("INSERT OR IGNORE INTO business_digests VALUES (?,?,'sending','',?)", (day, account, time.time())).rowcount
            if not changed:
                return
            try:
                result = self.brands.email.call('POST', 'messages/send', token=token, account=account,
                    json={'raw': base64.urlsafe_b64encode(message.as_bytes()).decode()})
                if not result.get('id'):
                    raise EmailError('Gmail did not confirm this digest. Check Sent.', True)
                status, detail = 'accepted', 'Gmail accepted the daily digest.'
            except EmailError as exc:
                status, detail = ('unknown' if exc.unknown else 'failed'), str(exc)
            except Exception:
                status, detail = 'unknown', 'Gmail did not confirm this digest. Check Sent. No automatic retry.'
            self.store.execute('UPDATE business_digests SET status=?,detail=?,updated_at=? WHERE day=? AND account=?',
                               (status, detail, time.time(), day, account))

    def run(self):
        while not self.brands.stop_event.is_set():
            try:
                self.send_due_digest()
                self.store.put('business_digest_error', '')
            except Exception:
                self.store.put('business_digest_error', 'The daily digest needs attention. Check the Gmail connection.')
            self.brands.stop_event.wait(60)

    def scheduled_tick(self):
        if self.brands.stop_event.is_set():
            return None
        try:
            self.send_due_digest()
            error = ''
        except Exception:
            error = 'The daily digest needs attention. Check the Gmail connection.'
        if getattr(self, 'scheduled_error', None) != error:
            self.store.put('business_digest_error', error)
            self.scheduled_error = error
        return 60

    def start(self, scheduler=None):
        if scheduler:
            self.thread = scheduler.add('maintenance', self.scheduled_tick)
        else:
            self.thread = threading.Thread(target=self.run, name='replylane-business-reminders', daemon=True)
            self.thread.start()


def register_business(app, brands, invoices, config):
    service = Business(brands, invoices, config)
    app.extensions['business'] = brands.business = service
    bp = Blueprint('business', __name__, url_prefix='/api/business')

    @bp.errorhandler(InvoiceError)
    def invalid(error):
        return jsonify(error=str(error)), error.status

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise InvoiceError('Send business details as an object.')
        return value

    @bp.get('')
    def overview():
        return jsonify(service.overview())

    @bp.get('/deals/<deal_id>')
    def deal(deal_id):
        return jsonify(service.read_deal(deal_id))

    @bp.put('/deals/<deal_id>')
    def save_deal(deal_id):
        return jsonify(service.save_plan(deal_id, body()))

    @bp.post('/calculate')
    def calculate():
        data = body()
        return jsonify(forecast=forecast(data.get('value', ''), clean_plan(data.get('plan'))))

    @bp.get('/reminders')
    def reminders():
        return jsonify(**service.reminder_state(), error=service.store.get('business_digest_error', ''))

    @bp.post('/reminders/actions')
    def reminder_action():
        return jsonify(service.notification_action(body()))

    @bp.put('/tasks/<task_id>')
    def task(task_id):
        return jsonify(service.save_task(task_id, body()))

    @bp.put('/preferences')
    def preferences():
        return jsonify(service.save_preferences(body()))

    @bp.get('/digest-preview')
    def preview():
        return jsonify(service.digest_preview())

    app.register_blueprint(bp)
    return service
