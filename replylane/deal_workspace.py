"""A daily work queue and reviewed agreements over the existing deal records."""
import json
import re
import time
import uuid
from decimal import Decimal

from flask import Blueprint, jsonify, request

from .business import ACTIVE_STAGES, forecast, now_local
from .invoices import InvoiceError, cents, iso_date, text
from .deal_payments import DealPayments
from .reel_scripts import register_reel_scripts


SCHEMA = '''
CREATE TABLE IF NOT EXISTS deal_agreements (
 deal_id TEXT PRIMARY KEY REFERENCES deals(id), payload BLOB NOT NULL,
 version INTEGER NOT NULL, confirmed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deal_agreement_history (
 deal_id TEXT NOT NULL REFERENCES deals(id), version INTEGER NOT NULL,
 payload BLOB NOT NULL, confirmed_at REAL NOT NULL, PRIMARY KEY(deal_id,version)
);
'''
EARLY_STAGES = ('inbox', 'new', 'negotiating')
SENT_STATES = ('accepted', 'simulated', 'reviewed_sent')


def deal_name(deal):
    return deal['brand'] or deal['subject'] or deal['name'] or 'New enquiry'


class DealWorkspace:
    def __init__(self, business):
        self.business = business
        self.store = business.store
        self.invoices = business.invoices
        with self.store.connect() as db:
            db.executescript(SCHEMA)
        self.payments = DealPayments(self)
        self.business.brands.deal_payments = self.payments

    @staticmethod
    def current_terms(deal, plan, saved=None):
        saved = saved or {}
        return dict(brand=deal['brand'], value=deal['value'], currency=deal['currency'],
                    deliverables=deal['deliverables'], usage_rights=saved.get('usage_rights', ''),
                    submission_due=plan['submission_due'] or deal['deadline'],
                    publication_due=plan['publication_due'], payment_due=plan['payment_due'],
                    payment_terms=saved.get('payment_terms', ''))

    def agreement(self, db, deal, plan):
        row = db.execute('SELECT * FROM deal_agreements WHERE deal_id=?', (deal['id'],)).fetchone()
        saved = self.invoices.unpack(row['payload']) if row else {}
        terms = self.current_terms(deal, plan, saved)
        changed = [key for key, value in terms.items() if row and value != saved.get(key)
                   and not (key == 'value' and value and saved.get(key)
                            and cents(value) == cents(saved[key]))]
        return dict(version=row['version'] if row else 0,
                    status='needs_review' if changed else 'confirmed' if row else 'unconfirmed',
                    confirmed_at=row['confirmed_at'] if row else None,
                    terms=terms, confirmed_terms=saved if row else None, changed_fields=changed)

    def read(self, deal_id):
        result = self.business.read_deal(deal_id)
        with self.store.connect() as db:
            deal = dict(db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone())
            result['agreement'] = self.agreement(db, deal, result['plan'])
            latest = db.execute('SELECT id,body,happened_at,analysis,analysis_status FROM messages '
                                'WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            result['latest_message'] = dict(latest) if latest else None
            if latest:
                result['latest_message']['analysis'] = json.loads(latest['analysis'])
        result['deal'] = deal
        result['today'] = now_local().date().isoformat()
        return result

    def confirm_agreement(self, deal_id, body):
        if body.get('confirmed') is not True:
            raise InvoiceError('Review the agreement and confirm that these terms were agreed with the brand.')
        raw = body.get('terms')
        if not isinstance(raw, dict):
            raise InvoiceError('Enter the agreement details.')
        terms = {key: text(raw.get(key, ''), label, limit, True) for key, label, limit in (
            ('brand', 'brand name', 200), ('value', 'agreed fee', 30),
            ('currency', 'currency', 3), ('deliverables', 'deliverables', 2000),
            ('usage_rights', 'agreed usage rights', 2000), ('payment_terms', 'payment terms', 2000))}
        terms['value'] = format(Decimal(cents(terms['value'], 'agreed fee')) / 100, '.2f')
        terms['currency'] = terms['currency'].upper()
        if not re.fullmatch('[A-Z]{3}', terms['currency']):
            raise InvoiceError('Use a three letter currency.')
        for key in ('submission_due', 'publication_due', 'payment_due'):
            terms[key] = iso_date(raw.get(key, ''), key.replace('_', ' '))
        if terms['submission_due'] and terms['publication_due'] and terms['submission_due'] > terms['publication_due']:
            raise InvoiceError('The submission date must be on or before publication.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not row:
                raise InvoiceError('Campaign not found.', 404)
            deal = dict(row)
            plan, plan_version = self.business.read_plan(db, deal_id)
            agreement = self.agreement(db, deal, plan)
            for key, expected in (('version', agreement['version']), ('deal_version', deal['version']), ('plan_version', plan_version)):
                if type(body.get(key)) is not int or body[key] != expected:
                    raise InvoiceError('This deal changed. Reload and review the latest details before confirming.', 409)
            latest = db.execute('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if body.get('message_id') != (latest['id'] if latest else None):
                raise InvoiceError('A new message arrived. Review it before confirming the agreement.', 409)
            if deal['dismissed_at'] or deal['stage'] in ('declined', 'archived', 'paid', 'not_campaign'):
                raise InvoiceError('Restore this deal to an active stage before confirming its agreement.', 409)
            if db.execute("SELECT 1 FROM outbox WHERE deal_id=? AND status='sending'", (deal_id,)).fetchone():
                raise InvoiceError('A reply is sending. Wait for it to finish before confirming.', 409)
            if terms['currency'] != 'INR' and db.execute('SELECT 1 FROM business_invoice_links WHERE deal_id=?', (deal_id,)).fetchone():
                raise InvoiceError('Unlink INR invoices before changing the campaign currency.')
            forecast(terms['value'], plan)
            # Confirmation synchronizes shared terms without changing invoice
            # records, actual milestones, financial assumptions or payment status.
            plan.update({key: terms[key] for key in ('submission_due', 'publication_due', 'payment_due')})
            now = time.time()
            snapshot = {**terms, 'source_message_id': body.get('message_id')}
            payload = self.invoices.pack(snapshot)
            revision = agreement['version'] + 1
            db.execute('INSERT INTO deal_agreements VALUES (?,?,?,?) ON CONFLICT(deal_id) DO UPDATE '
                       'SET payload=excluded.payload,version=excluded.version,confirmed_at=excluded.confirmed_at',
                       (deal_id, payload, revision, now))
            db.execute('INSERT INTO deal_agreement_history VALUES (?,?,?,?)', (deal_id, revision, payload, now))
            db.execute('INSERT INTO business_plans VALUES (?,?,?,?) ON CONFLICT(deal_id) DO UPDATE '
                       'SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at',
                       (deal_id, self.invoices.pack(plan), plan_version + 1, now))
            stage = 'confirmed' if deal['stage'] in EARLY_STAGES else deal['stage']
            db.execute('UPDATE deals SET brand=?,value=?,currency=?,deliverables=?,deadline=?,stage=?, '
                       'user_edited=1,version=version+1,updated_at=? WHERE id=?',
                       (terms['brand'], terms['value'], terms['currency'], terms['deliverables'],
                        terms['submission_due'], stage, now, deal_id))
        return self.read(deal_id)

    def follow_up(self, deal_id, body):
        due = iso_date(body.get('follow_up', ''), 'follow up date')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not row:
                raise InvoiceError('Campaign not found.', 404)
            if type(body.get('version')) is not int or body['version'] != row['version']:
                raise InvoiceError('This deal changed. Reload before updating its follow up.', 409)
            if row['dismissed_at']:
                raise InvoiceError('Restore the deal before setting a follow up.', 409)
            db.execute('UPDATE deals SET follow_up=?,version=version+1,user_edited=1,updated_at=? WHERE id=?',
                       (due, time.time(), deal_id))
        return self.read(deal_id)

    def record_external_reply(self, deal_id, body):
        if body.get('confirmed') is not True:
            raise InvoiceError('Confirm that you sent this exact reply in the original inbox.')
        with self.store.connect() as db:
            self.payments.attach(db)
            db.execute('BEGIN IMMEDIATE')
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            draft = db.execute('SELECT * FROM drafts WHERE id=? AND deal_id=? AND suppressed=0',
                               (body.get('draft_id'), deal_id)).fetchone()
            if not deal or not draft:
                raise InvoiceError('Save the reply in this conversation before recording it.', 404)
            if deal['channel'] not in ('instagram', 'whatsapp', 'manual') or deal['dismissed_at']:
                raise InvoiceError('Use an active conversation with the copy reply action.', 409)
            if type(body.get('draft_version')) is not int or body['draft_version'] != draft['version']:
                raise InvoiceError('The reply changed. Review the exact text you sent.', 409)
            previous = db.execute('SELECT id,status FROM outbox WHERE draft_id=? AND draft_version=?',
                                  (draft['id'], draft['version'])).fetchone()
            if previous:
                if previous['status'] in SENT_STATES:
                    return dict(id=previous['id'], recorded=True)
                raise InvoiceError('This reply has a send attempt. Check and resolve its result in the conversation.', 409)
            if db.execute("SELECT 1 FROM outbox WHERE deal_id=? AND status IN ('sending','unknown')", (deal_id,)).fetchone():
                raise InvoiceError('Resolve the previous send result before recording another reply.', 409)
            latest = db.execute('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if (type(body.get('deal_version')) is not int or body['deal_version'] != deal['version']
                    or not latest or latest['id'] != draft['message_id']):
                raise InvoiceError('The conversation changed. Review the latest message before recording your reply.', 409)
            self.payments.validate_draft(draft, db)
            ident, now = uuid.uuid4().hex, time.time()
            db.execute('INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,channel,status,detail,created_at,updated_at) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       (ident, deal_id, draft['id'], draft['version'], draft['body'], deal['contact'], deal['subject'],
                        deal['channel'], 'reviewed_sent', 'You recorded this reply as sent from the original inbox.', now, now))
            self.business.brands.advance_after_reply(db, deal_id, False, deal['stage'])
        return dict(id=ident, recorded=True)

    def attention(self):
        today = now_local().date().isoformat()
        notifications = self.business.notifications()
        by_deal, items, waiting = {}, [], []
        for note in notifications:
            if note['deal_id']:
                by_deal.setdefault(note['deal_id'], []).append(note)
            elif note['invoice_id']:
                items.append(dict(id='invoice:' + note['invoice_id'], deal_id='', name=note['title'],
                    channel='invoice', stage='', reasons=[self.reminder_reason(note)], updated_at=0))
        with self.store.connect() as db:
            rows = db.execute('''SELECT d.*,
                (SELECT id FROM messages WHERE deal_id=d.id ORDER BY happened_at DESC,id DESC LIMIT 1) AS message_id,
                (SELECT analysis_status FROM messages WHERE deal_id=d.id ORDER BY happened_at DESC,id DESC LIMIT 1) AS analysis_status,
                (SELECT MAX(created_at) FROM outbox WHERE deal_id=d.id AND status IN ('accepted','simulated','reviewed_sent')) AS replied_at,
                (SELECT status FROM outbox WHERE deal_id=d.id AND status IN ('sending','unknown') ORDER BY created_at DESC LIMIT 1) AS pending_send
                FROM deals d ORDER BY updated_at DESC''').fetchall()
            active = 0
            for row in rows:
                d = dict(row)
                open_deal = not d['dismissed_at'] and d['stage'] in (*ACTIVE_STAGES, 'inbox')
                reasons = [self.reminder_reason(n) for n in by_deal.get(d['id'], [])
                           if open_deal or n['invoice_id']]
                p, _ = self.business.read_plan(db, d['id'])
                a = self.agreement(db, d, p)
                if open_deal:
                    active += 1
                    if d['pending_send'] == 'unknown':
                        reasons.append(dict(kind='send_unknown', label='Check the send result',
                            detail='The last send is unconfirmed. Check the original inbox before replying again.',
                            priority=0, target='conversation', action='Check conversation', due=''))
                    elif d['pending_send'] != 'sending':
                        latest_unanswered = not d['replied_at'] or d['last_inbound'] > d['replied_at']
                        new_after_agreement = bool(a['confirmed_terms'] and d['message_id'] != a['confirmed_terms'].get('source_message_id')
                                                   and d['last_inbound'] > a['confirmed_at'])
                        if latest_unanswered and (d['stage'] in EARLY_STAGES or new_after_agreement
                                                 or d['replied_at'] and d['last_inbound'] > d['replied_at']):
                            unreviewed = d['stage'] == 'inbox'
                            detail = 'The latest incoming message needs your review.'
                            if unreviewed:
                                detail = ('Classification is pending. You can review the message now.'
                                          if d['analysis_status'] in ('pending', 'processing', 'deferred')
                                          else 'Check whether this is a brand enquiry.')
                            elif d['stage'] == 'new' and not (d['brand'] or d['subject'] or d['name']):
                                # Distinguish unnamed DMs even if the draft assistant
                                # could not extract a brand. Never save a guessed name.
                                brief = db.execute("""SELECT substr(body,1,180) FROM messages
                                    WHERE deal_id=? AND json_extract(analysis,'$.is_campaign_request')=1
                                    ORDER BY happened_at DESC,id DESC LIMIT 1""", (d['id'],)).fetchone()
                                if brief:
                                    excerpt = ' '.join(brief[0].split())
                                    detail = excerpt[:120].rstrip() + ('…' if len(excerpt) > 120 else '')
                            reasons.append(dict(kind='enquiry' if unreviewed else 'reply',
                                label='Review this enquiry' if unreviewed else 'Reply needed',
                                detail=detail,
                                priority=3 if unreviewed else 2, target='conversation',
                                action='Review enquiry' if unreviewed else 'Review reply', due=''))
                    if d['stage'] not in EARLY_STAGES and a['status'] != 'confirmed':
                        reasons.append(dict(kind='agreement', label='Review the agreement',
                            detail='Saved terms changed after confirmation.' if a['status'] == 'needs_review'
                            else 'Confirm the fee, scope, usage rights, and payment terms together.',
                            priority=4, target='agreement', action='Review agreement', due=''))
                item = dict(id=d['id'], deal_id=d['id'], name=deal_name(d), channel=d['channel'], stage=d['stage'],
                            account=d['account'] if d['channel'] == 'email' else '',
                            value=d['value'], currency=d['currency'], reasons=reasons, updated_at=d['updated_at'])
                if reasons:
                    reasons.sort(key=lambda r: (r['priority'], r.get('due') or '9999', r['label']))
                    items.append(item)
                elif open_deal and (d['pending_send'] == 'sending' or d['replied_at'] and d['stage'] in EARLY_STAGES
                                    or p['approval_status'] in ('pending', 'submitted')):
                    item['waiting_reason'] = ('Reply is sending' if d['pending_send'] == 'sending' else
                                              'Waiting for approval' if p['approval_status'] in ('pending', 'submitted') else
                                              'Waiting for a brand reply')
                    item['follow_up'] = d['follow_up']
                    waiting.append(item)
        items.sort(key=lambda r: (r['reasons'][0]['priority'], r['reasons'][0].get('due') or '9999', -r['updated_at']))
        return dict(items=items, waiting=waiting, counts=dict(attention=len(items), waiting=len(waiting), active=active), today=today)

    @staticmethod
    def reminder_reason(note):
        return dict(kind=note['kind'], label=note['title'].split(': ', 1)[0], detail=note['detail'],
                    priority=1 if note['phase'] == 'overdue' else 3 if note['phase'] == 'today' else 5,
                    due=note['due'], phase=note['phase'], target='invoice' if note['invoice_id'] else
                    'overview' if note['title'].startswith('Follow up:') else 'plan',
                    invoice_id=note['invoice_id'], action='Open invoice' if note['invoice_id'] else
                    'Review follow up' if note['title'].startswith('Follow up:') else 'Review plan')


def register_deal_workspace(app, business):
    service = DealWorkspace(business)
    app.extensions['deal_workspace'] = service
    bp = Blueprint('deal_workspace', __name__, url_prefix='/api/deal-workspace')

    @bp.errorhandler(InvoiceError)
    def invalid(error):
        return jsonify(error=str(error)), error.status

    app.register_error_handler(InvoiceError, invalid)

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise InvoiceError('Send a JSON object.')
        return value

    @bp.get('/attention')
    def attention():
        return jsonify(service.attention())

    @bp.get('/<deal_id>')
    def read(deal_id):
        return jsonify(service.read(deal_id))

    @bp.post('/<deal_id>/agreement')
    def agreement(deal_id):
        return jsonify(service.confirm_agreement(deal_id, body()))

    @bp.post('/<deal_id>/invoice')
    def invoice(deal_id):
        return jsonify(service.payments.create_invoice(deal_id, body()))

    @bp.post('/<deal_id>/payment-follow-up')
    def payment_follow_up(deal_id):
        return jsonify(service.payments.propose(deal_id, body()))

    @bp.post('/<deal_id>/payment-follow-up/check')
    def check_payment_follow_up(deal_id):
        data = body()
        draft, deal, _ = business.brands.draft_context(data.get('draft_id'))
        if deal['id'] != deal_id or draft['version'] != data.get('draft_version'):
            raise InvoiceError('The reply changed. Review it again.', 409)
        return jsonify(current=True)

    @bp.put('/<deal_id>/follow-up')
    def follow_up(deal_id):
        return jsonify(service.follow_up(deal_id, body()))

    @bp.post('/<deal_id>/external-reply')
    def external_reply(deal_id):
        return jsonify(service.record_external_reply(deal_id, body()))

    app.register_blueprint(bp)
    register_reel_scripts(app, service)
    return service
