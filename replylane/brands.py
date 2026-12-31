"""Campaign inbox, local drafting and explicit, versioned send approval."""
import atexit
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import uuid
from datetime import date

from flask import jsonify, redirect, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .brand_store import BrandStore, admit_campaign
from .campaign_filter import MISSING_EVIDENCE, campaign_evidence, move_non_campaigns, retail_promotion
from .brand_email import GmailInbox, EmailError, reply_subject
from .local_ai import LocalBrandAssistant, LocalAIError, LocalAIDeferred
from .meta import MetaError
from .media_kit import MediaKits, MediaKitError, register_media_kit
from .media_reply import personalize, REPLY_REVISION
from .reply_voice import ReplyVoice, register_reply_voice
from .direct_replies import DirectReplies
from .whatsapp import WhatsAppInbox, register_whatsapp
from . import rate_limits, dm_shares


STAGES = {'inbox': 'Needs a look', 'new': 'New enquiry', 'negotiating': 'Negotiating',
          'confirmed': 'Confirmed', 'content_due': 'Content due', 'posted': 'Posted',
          'payment_pending': 'Payment pending', 'paid': 'Paid', 'declined': 'Declined', 'archived': 'Archived',
          'not_campaign': 'Not a campaign'}
PAYMENTS = ('not_agreed', 'unpaid', 'part_paid', 'paid')
PIPELINE_STAGES = set(STAGES) - {'inbox', 'not_campaign'}
PASS_STAGES = {'inbox', 'new', 'negotiating'}


def configured_assistant():
    provider = os.getenv('ENQUIRY_AI_PROVIDER', 'local_qwen')
    if provider == 'haiku':
        from .enquiry_ai import HaikuBrandAssistant
        return HaikuBrandAssistant()
    if provider == 'local_qwen':
        return LocalBrandAssistant()
    raise LocalAIError('api_not_configured', 'Choose a supported enquiry assistant in the server configuration.')


def suggests_pass(body):
    """Default the preview from the final wording, never from an earlier suggestion."""
    text = ' '.join(body.casefold().replace('’', "'").split())
    # Leave questions, conditional declines, referrals and counteroffers on the board.
    if re.search(r"\?|\b(?:if|unless|instead|however|negotiate|counteroffer)\b"
                 r"|\b(?:pass|decline)\b.*\bbut\b|\b(?:my|our) (?:starting )?rates? (?:is|are|starts?)\b"
                 r"|\b(?:i|we) (?:can|could) do\b|\b(?:open to|consider) (?:a )?revised (?:budget|offer)\b"
                 r"|\b(?:wrote|forwarded message):", text):
        return False
    return bool(re.search(
        r"(?:^|[.!;,]\s+)(?:unfortunately,? |sorry,? |so |but )?"
        r"(?:(?:i|we)(?:'ll| will| am going to|'m going to| are going to|'re going to)? "
        r"(?:(?:have|need) to )?(?:politely )?"
        r"(?:pass|decline|(?:pass on|decline) (?:this|the|your)"
        r"(?: (?:one|campaign|deal|offer|collaboration|opportunity))?)"
        r"(?: this time| for now)?(?=$|[.!;,]| (?:as|because|due to) )"
        r"|(?:i'm|i am|we're|we are) not taking on (?:affiliate partnerships|gifted or barter "
        r"collaborations|event appearances|paid collaborations) at the moment\b)", text))


def stage_fields(deal, stage, now):
    """Keep the previous pipeline position so Restore can undo a pass."""
    fields = dict(stage=stage, updated_at=now, user_edited=1)
    if stage == 'declined' and not deal['dismissed_at']:
        previous = deal['stage']
        fields.update(dismissed_at=now, stage_before_pass=(
            previous if previous in PIPELINE_STAGES and previous != 'declined' else 'new'))
    elif stage != 'declined' and deal['stage_before_pass']:
        fields['stage_before_pass'] = None
    return fields


def update_deal(db, deal_id, version, fields):
    # Field names are constructed by the callers, never taken from request keys.
    columns = ','.join(k + '=?' for k in fields)
    return db.execute(f'UPDATE deals SET {columns},version=version+1 WHERE id=? AND version=?',
                      (*fields.values(), deal_id, version)).rowcount


class BrandError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def clean(value, label, limit=500, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in '\n\r\t' for c in value):
        raise BrandError('Enter valid %s within %s characters.' % (label, limit))
    value = value.strip()
    if required and not value:
        raise BrandError('Enter %s.' % label)
    return value


def body():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise BrandError('Enter the requested details.')
    return value


class BrandService:
    def __init__(self, config, automation_store, meta, engine, *, reply_phone):
        self.config, self.automation, self.meta, self.engine = config, automation_store, meta, engine
        self.reply_phone = reply_phone
        self.store = BrandStore(config.data_dir / (config.mode + '-brands.sqlite3'))
        self.media_kits = MediaKits(self.store, meta.cipher)
        self.reply_voice = ReplyVoice(self.store, meta.cipher)
        if config.live:
            try:
                self.reply_voice.learn_history_once(self.media_kits)
            except Exception as exc:
                # A failed import rolls back and retries at the next startup.
                # Keep this workspace and the other creators' inboxes available.
                logging.getLogger(__name__).warning('Deferred reply history update (%s)', type(exc).__name__)
        self.email = GmailInbox(self.store, meta, config.base_url, config.live)
        if config.live:
            self.reply_voice.direct = DirectReplies(self)
        self.signer = URLSafeTimedSerializer(config.secret, salt='replylane-reviewed-brand-reply-v1')
        self.stop_event, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.send_lock, self.email_lock = threading.Lock(), threading.Lock()
        self.instagram_link_lock = threading.Lock()
        self.instagram_links = {}
        self.assistant_factory = configured_assistant
        self.whatsapp = WhatsAppInbox(self)

    def draft_reply(self, analysis, message, channel, kit, db=None, account=None):
        result = personalize(analysis, message, kit, reply_phone=self.reply_phone)
        return self.reply_voice.apply(result, channel, kit, db, message=message, account=account)

    def receive(self, payload):
        if payload.get('object') != 'instagram':
            return
        account = self.automation.one('SELECT id FROM account WHERE singleton=1')
        if not account:
            return
        entries = payload.get('entry', [])
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or str(entry.get('id')) != account['id']:
                continue
            items = entry.get('messaging', [])
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                message, sender, recipient = item.get('message', {}), item.get('sender', {}), item.get('recipient', {})
                if not all(isinstance(x, dict) for x in (message, sender, recipient)):
                    continue
                if item.get('postback') or message.get('quick_reply') or any(message.get(k) for k in ('is_echo', 'is_self', 'is_deleted', 'is_unsupported')):
                    continue
                if dm_shares.handled(self.automation, account['id'], item):
                    continue
                text, mid, person = message.get('text'), message.get('mid'), sender.get('id')
                if (recipient.get('id') != account['id'] or person == account['id']
                    or not all(isinstance(x, str) and x for x in (text, mid, person))
                    or len(mid) > 2000 or len(person) > 100):
                    continue
                # Existing comment flows retain sole ownership of their buttons and keywords.
                if re.fullmatch(r'\s*(links?|send me the details|i[’\']?m following\s*✅?)\s*[!.]*\s*', text, re.I):
                    continue
                stamp = item.get('timestamp')
                if type(stamp) not in (float, int) or not math.isfinite(stamp):
                    continue
                happened = stamp / 1000 if stamp > 1e11 else stamp
                if happened > time.time() + 60 or happened < time.time() - 30 * 86400:
                    continue
                self.store.ingest('instagram', account['id'], person, person,
                    str(sender.get('username', ''))[:100], '', mid, text, min(happened, time.time()))
                self.store.put('instagram_last_received', time.time())
                self.wake.set()

    def analyze_one(self):
        now = time.time()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("""SELECT m.* FROM messages m JOIN deals d ON d.id=m.deal_id
                WHERE m.analysis_status IN ('pending','deferred') AND m.next_attempt<=?
                AND d.dismissed_at=0 ORDER BY m.happened_at DESC LIMIT 1""", (now,)).fetchone()
            if not row:
                return False
            incoming = dict(row)
            db.execute("UPDATE messages SET analysis_status='processing',attempts=attempts+1 WHERE id=?", (incoming['id'],))
        deal = self.store.one('SELECT * FROM deals WHERE id=?', (incoming['deal_id'],))
        try:
            metadata = json.loads(incoming['metadata'])
            result = (retail_promotion(metadata.get('subject', deal['subject']), incoming['body'], metadata)
                      if deal['channel'] == 'email' else None)
            if result is None:
                if len(incoming['body']) > 4000:
                    raise LocalAIError('input_too_long', 'This message needs manual review because it exceeds the enquiry processing limit.')
                account = self.automation.one('SELECT username FROM account WHERE singleton=1')
                result = self.assistant_factory().analyze(incoming['body'],
                    creator_name=account['username'] if account else 'Creator',
                    channel=deal['channel'] if deal['channel'] in ('instagram', 'whatsapp') else 'email')
            evidence = campaign_evidence(incoming['body'])
            if result.get('is_campaign_request'):
                if not evidence:
                    raise LocalAIError('campaign_evidence_missing', MISSING_EVIDENCE)
                result['campaign_evidence'] = evidence
            elif evidence:
                # A model disagreement can't erase a captured request or
                # authorize a draft. Keep the original evidence for review.
                raise LocalAIError('campaign_disagreement',
                    'Campaign detected. Review the brief and write a reply or draft with your media kit.')
            now = time.time()
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                # The creator can remove a conversation while inference runs.
                # Keep it queued for restoration without promoting it or drafting.
                if db.execute('SELECT dismissed_at FROM deals WHERE id=?', (deal['id'],)).fetchone()['dismissed_at']:
                    db.execute("UPDATE messages SET analysis_status='pending' WHERE id=?", (incoming['id'],))
                    return True
                kit = self.media_kits.read(db)
                if self.reply_window(deal)['mode'] == 'human_agent':
                    result['draft_reply'] = ''
                    result['human_agent_manual'] = True
                else:
                    result = self.draft_reply(result, incoming['body'], deal['channel'], kit, db, deal['account'])
                db.execute("UPDATE messages SET analysis_status='ready',analysis=?,analysis_error='' WHERE id=?",
                           (json.dumps(result), incoming['id']))
                if result.get('is_campaign_request'):
                    # Drafting may fill missing details. It never decides board membership.
                    db.execute("""UPDATE deals SET brand=CASE WHEN brand='' THEN :brand ELSE brand END,
                                  deliverables=CASE WHEN deliverables='' THEN :work ELSE deliverables END,
                                  version=version+1 WHERE id=:deal AND user_edited=0
                                  AND ((brand='' AND :brand!='') OR (deliverables='' AND :work!=''))""",
                               dict(brand=result.get('brand') or '', work=result.get('deliverables') or '',
                                    deal=deal['id']))
                    if result.get('draft_reply'):
                        db.execute('''INSERT OR IGNORE INTO drafts(id,deal_id,message_id,body,source,media_kit_version,created_at,updated_at)
                                      VALUES (?,?,?,?,?,?,?,?)''',
                                   (uuid.uuid4().hex, deal['id'], incoming['id'], result['draft_reply'],
                                    'claude_haiku' if result.get('provider') == 'claude_haiku' else 'local_qwen',
                                    result.get('media_kit_version', 0), now, now))
                elif result.get('is_campaign_request') is False:
                    move_non_campaigns(db, deal['id'])
            return True
        except LocalAIDeferred as exc:
            self.store.execute("UPDATE messages SET analysis_status='deferred',analysis_error=?,next_attempt=? WHERE id=?",
                               (str(exc), time.time() + 300, incoming['id']))
        except LocalAIError as exc:
            self.store.execute("UPDATE messages SET analysis_status='manual',analysis_error=? WHERE id=?", (str(exc), incoming['id']))
        except Exception:
            self.store.execute("UPDATE messages SET analysis_status='manual',analysis_error='Enquiry drafting could not complete. You can write a reply manually.' WHERE id=?", (incoming['id'],))
        return True

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.store.put('worker_heartbeat', time.time())
                with self.email_lock:
                    self.email.poll()
                if self.reply_voice.direct:
                    self.reply_voice.direct.schedule()
                if not self.stop_event.is_set():
                    self.analyze_one()
                self.store.put('worker_error', '')
            except Exception:
                self.store.put('worker_error', 'The campaign inbox needs attention. Existing comment automations are independent.')
            self.wake.wait(15)
            self.wake.clear()

    def scheduled_tick(self):
        if self.stop_event.is_set():
            return None
        try:
            self.store.put('worker_heartbeat', time.time())
            with self.email_lock:
                self.email.poll()
            if self.reply_voice.direct:
                self.reply_voice.direct.schedule()
            worked = not self.stop_event.is_set() and self.analyze_one()
            error = ''
        except Exception:
            worked = False
            error = 'The campaign inbox needs attention. Existing comment automations are independent.'
        if getattr(self, 'scheduled_error', None) != error:
            self.store.put('worker_error', error)
            self.scheduled_error = error
        return 0 if worked else 60

    def start(self, scheduler=None):
        if scheduler:
            from .scheduler import WakeEvent
            self.thread = scheduler.add('campaigns', self.scheduled_tick)
            self.wake = WakeEvent(self.thread.wake)
        else:
            self.thread = threading.Thread(target=self.run, name='replylane-brand-drafts', daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        if hasattr(self.thread, 'cancel'):
            self.thread.cancel()

    def classification_status(self):
        # Per-message deferrals record past attempts, not current worker health.
        # Use the same runtime and resource checks as the next inference request.
        state, code, notice = 'ready', '', ''
        if self.thread is not None and not self.thread.is_alive():
            state, code, notice = ('paused', 'worker_stopped',
                'Campaign processing has stopped. Restart JustCreate to resume classification.')
        else:
            try:
                configured_assistant().check_ready()
            except LocalAIDeferred as exc:
                state, code, notice = 'paused', exc.code, str(exc)
            except LocalAIError as exc:
                state, code, notice = 'unavailable', exc.code, str(exc)
            except (OSError, ValueError):
                state, code, notice = ('paused', 'health_unknown',
                    'Enquiry AI availability could not be checked. Try again shortly.')
        return dict(state=state, ready=state == 'ready', code=code, notice=notice,
                    checked_at=time.time(), requires_review=True,
                    provider='claude_haiku' if os.getenv('ENQUIRY_AI_PROVIDER') == 'haiku' else 'local_qwen')

    def detail(self, deal_id):
        deal = self.store.one('SELECT * FROM deals WHERE id=?', (deal_id,))
        if not deal:
            raise BrandError('This enquiry was not found.', 404)
        messages = self.store.all('SELECT * FROM messages WHERE deal_id=? ORDER BY happened_at DESC', (deal_id,))
        for message in messages:
            message['analysis'] = json.loads(message['analysis'])
            message['metadata'] = json.loads(message['metadata'])
            message.pop('external_id', None)
        drafts = self.store.all('SELECT * FROM drafts WHERE deal_id=? AND suppressed=0 ORDER BY created_at DESC', (deal_id,))
        sent = self.store.all('SELECT id,body,recipient,subject,channel,status,detail,created_at,updated_at,remove_on_send FROM outbox WHERE deal_id=? ORDER BY created_at DESC', (deal_id,))
        kit = self.media_kits.read()
        return dict(deal=deal, messages=messages, drafts=drafts, sent=sent,
                    payment_summary=self.business.payment_for_deal(deal) if hasattr(self, 'business') else None,
                    reply_voice=self.reply_voice.summary(deal['channel'], account=deal['account']),
                    media_kit={'version': kit['version'], 'enabled': kit['use_for_replies'],
                               'drafting_revision': REPLY_REVISION,
                               'private_notes': kit['preferences']['private_notes']},
                    reply_window=self.reply_window(deal),
                    send_blocker=self.blocker(deal), preview_required=True)

    def instagram_conversation(self, deal_id):
        deal = self.store.one('SELECT * FROM deals WHERE id=?', (deal_id,))
        if not deal:
            raise BrandError('This enquiry was not found.', 404)
        if deal['channel'] != 'instagram' or deal['dismissed_at']:
            raise BrandError('Open an active Instagram enquiry to view its conversation.', 409)
        if not self.config.live:
            raise BrandError('Sample conversations do not link to real Instagram accounts.', 409)
        account = self.automation.one('SELECT * FROM account WHERE singleton=1')
        if not account or account['status'] != 'connected' or account['id'] != deal['account']:
            raise BrandError('Connect the Instagram account that received this enquiry first.', 409)
        key = (account['id'], deal['contact'])
        with self.instagram_link_lock:
            now = time.time()
            self.instagram_links = {k: v for k, v in self.instagram_links.items() if v['expires'] > now}
            cached = self.instagram_links.get(key)
            if not cached:
                username = self.meta.instagram_username(deal['contact'], self.meta.decrypt(account['token']))
                cached = {'username': username, 'expires': now + 300}
                self.instagram_links[key] = cached
        return dict(url='https://ig.me/m/' + cached['username'], username=cached['username'],
                    account_username=account['username'])

    def reply_window(self, deal):
        if deal['channel'] != 'instagram':
            return {'mode': 'standard', 'notice': ''}
        standard_until = deal['last_inbound'] + 86400
        human_until = deal['last_inbound'] + 7 * 86400
        now = time.time()
        approved = self.config.human_agent_approved
        if now < standard_until - 30:
            mode = 'standard'
            notice = 'Send here within 24 hours of their latest message.'
            if approved:
                notice += ' Manual replies to unresolved enquiries remain available for up to seven days.'
        elif approved and now < human_until - 30:
            mode = 'human_agent'
            notice = ('You can reply here until ' + time.strftime('%d %b %Y at %H:%M UTC', time.gmtime(human_until))
                      + '. Write a manual response to their unresolved enquiry. Automated and promotional messages are not allowed in this window.')
        else:
            mode = 'closed'
            notice = ('The seven day reply window has closed. A new message from this person is needed to reply here.' if approved else
                      'The 24 hour window for sending from JustCreate has closed. Human Agent approval is needed for manual replies within seven days. You can still copy your reply and send it from your Instagram inbox.')
        return dict(mode=mode, notice=notice, standard_until=standard_until,
                    human_until=human_until, human_agent_approved=approved)

    def check_human_reply(self, draft, incoming, confirmed):
        if confirmed is not True:
            raise BrandError('Confirm that you wrote this manual response to the unresolved enquiry before previewing.', 409)
        with self.store.connect() as db:
            generated = self.reply_voice.is_generated(db, draft['body'], incoming, draft)
        if draft['source'] not in ('manual', 'edited') or generated:
            raise BrandError('Write a manual reply for this older enquiry. An unchanged generated draft cannot use Human Agent.', 409)

    def blocker(self, deal):
        if deal['dismissed_at']:
            return 'Restore this conversation to the board before sending a reply.'
        if deal['channel'] == 'manual':
            return 'Imported notes cannot send messages. Copy the draft to the original conversation.'
        if deal['channel'] == 'whatsapp':
            return 'WhatsApp captures incoming enquiries. Review and copy your draft to reply from your WhatsApp inbox.'
        if deal['channel'] not in ('email', 'instagram'):
            return 'Sending is not available for this channel.'
        if self.store.one("SELECT id FROM outbox WHERE deal_id=? AND status IN ('sending','unknown')", (deal['id'],)):
            return 'A previous send has an unconfirmed result. Check the original inbox before another reply.'
        if deal['channel'] == 'email':
            if deal['account'] not in self.email.accounts():
                return 'Reconnect ' + deal['account'] + ' in Inbox connections to reply.'
        else:
            account = self.automation.one('SELECT * FROM account WHERE singleton=1')
            if not account or account['id'] != deal['account'] or account['status'] != 'connected':
                return 'Connect the original Instagram account before sending.'
            if account.get('expires_at') and account['expires_at'] < time.time():
                return 'The Instagram connection expired. Reconnect in Instagram connection.'
            window = self.reply_window(deal)
            if window['mode'] == 'closed':
                return window['notice']
            pause = rate_limits.active(self.automation)
            if pause:
                return 'Instagram is on cooldown. Your draft is saved for review after the cooldown.'
        return ''

    def draft_context(self, draft_id):
        draft = self.store.one('SELECT * FROM drafts WHERE id=? AND suppressed=0', (draft_id,))
        if not draft:
            raise BrandError('Save a reply draft first.', 404)
        if draft['media_kit_version'] and draft['media_kit_version'] != self.media_kits.read()['version']:
            raise BrandError('Your media kit changed. Draft with your latest kit, or edit and save a manual reply before previewing.', 409)
        deal = self.store.one('SELECT * FROM deals WHERE id=?', (draft['deal_id'],))
        incoming = self.store.one('SELECT * FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal['id'],))
        if incoming['id'] != draft['message_id']:
            raise BrandError('A newer message arrived. Review that message and save a new draft.', 409)
        if hasattr(self, 'deal_payments'):
            self.deal_payments.validate_draft(draft)
        return draft, deal, incoming

    def snapshot(self, draft, deal, incoming, human_confirmed=False):
        return {'draft': draft['id'], 'version': draft['version'], 'deal_version': deal['version'],
                'incoming': incoming['id'], 'body_hash': hashlib.sha256(draft['body'].encode()).hexdigest(),
                'recipient': deal['contact'], 'account': deal['account'], 'channel': deal['channel'],
                'reply_mode': self.reply_window(deal)['mode'], 'human_confirmed': human_confirmed is True}

    def preview(self, draft_id, version, human_confirmed=False):
        draft, deal, incoming = self.draft_context(draft_id)
        if draft['version'] != version:
            raise BrandError('The draft changed. Reload it before previewing.', 409)
        if not draft['body'].strip():
            raise BrandError('Write a reply before previewing.')
        limit = 1000 if deal['channel'] == 'instagram' else 10000
        if len(draft['body']) > limit:
            raise BrandError('Keep this reply within %s characters.' % limit)
        blocker = self.blocker(deal)
        if blocker:
            raise BrandError(blocker, 409)
        window = self.reply_window(deal)
        if window['mode'] == 'human_agent':
            self.check_human_reply(draft, incoming, human_confirmed)
        else:
            human_confirmed = False
        return dict(review_token=self.signer.dumps(self.snapshot(draft, deal, incoming, human_confirmed)),
                    recipient=deal['name'] or deal['contact'], recipient_address=deal['contact'],
                    account=deal['account'], channel=deal['channel'], body=draft['body'],
                    remove_on_send=suggests_pass(draft['body']) if deal['stage'] in PASS_STAGES else None,
                    subject=reply_subject(deal['subject']) if deal['channel'] == 'email' else '',
                    reply_mode=window['mode'], reply_window=window, sandbox=not self.config.live)

    def advance_after_reply(self, db, deal_id, remove, expected_stage=None):
        """Called inside the same write transaction as the confirmed send result."""
        deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
        if (deal['dismissed_at'] or deal['stage'] not in PASS_STAGES
                or (expected_stage is not None and deal['stage'] != expected_stage)):
            return ''
        if not remove and deal['stage'] == 'negotiating':
            return ''
        fields = stage_fields(deal, 'declined' if remove else 'negotiating', time.time())
        update_deal(db, deal_id, deal['version'], fields)
        return ' Removed from the board.' if remove else ' Moved to In conversation.'

    def learn_sent_reply(self, db, outgoing_id):
        """Keep style updates atomic with the result, without risking a second send."""
        db.execute('SAVEPOINT learn_reply')
        try:
            # Drafts are editable during a provider call or inbox check. The
            # outbox owns the approved text and eligibility for that version.
            sent = db.execute("""SELECT o.draft_id AS id, o.channel, o.body, m.body AS enquiry
                FROM outbox o JOIN drafts d ON d.id=o.draft_id AND d.deal_id=o.deal_id
                JOIN messages m ON m.id=d.message_id
                WHERE o.id=? AND o.learn_style=1 AND o.status IN ('accepted','reviewed_sent')""",
                (outgoing_id,)).fetchone()
            if sent:
                self.reply_voice.learn(db, sent, sent['enquiry'], self.media_kits.read(db))
        except Exception as exc:
            db.execute('ROLLBACK TO learn_reply')
            # A learning error must never undo the recorded provider result.
            logging.getLogger(__name__).warning('Skipped reply style update (%s)', type(exc).__name__)
        finally:
            db.execute('RELEASE learn_reply')

    def send(self, token, remove_on_send=None):
        try:
            approved = self.signer.loads(token, max_age=600)
        except (BadSignature, SignatureExpired, TypeError):
            raise BrandError('This preview expired. Preview your reply again.', 409) from None
        with self.send_lock:
            draft, deal, incoming = self.draft_context(approved.get('draft'))
            existing = self.store.one('SELECT id,status,detail FROM outbox WHERE draft_id=? AND draft_version=?', (draft['id'], approved.get('version')))
            if existing:
                return existing
            if approved != self.snapshot(draft, deal, incoming, approved.get('human_confirmed')):
                raise BrandError('The draft or conversation changed. Preview it again.', 409)
            if remove_on_send is not None and type(remove_on_send) is not bool:
                raise BrandError('Choose whether to remove this campaign after sending.')
            if remove_on_send and deal['stage'] not in PASS_STAGES:
                raise BrandError('This deal cannot be passed on from the reply preview.', 409)
            if remove_on_send is None:
                remove_on_send = deal['stage'] in PASS_STAGES and suggests_pass(draft['body'])
            blocker = self.blocker(deal)
            if blocker:
                raise BrandError(blocker, 409)
            # Share the existing Meta lock, quota and cooldown. Qwen never holds this lock.
            lock = self.engine.operation_lock if deal['channel'] == 'instagram' else self.email_lock
            with lock:
                blocker = self.blocker(deal)
                if blocker:
                    raise BrandError(blocker, 409)
                # Never silently promote a standard preview to a tagged send.
                if approved != self.snapshot(draft, deal, incoming, approved.get('human_confirmed')):
                    raise BrandError('The reply window changed. Preview your reply again.', 409)
                human_agent = approved['reply_mode'] == 'human_agent'
                if human_agent:
                    self.check_human_reply(draft, incoming, approved.get('human_confirmed'))
                now, outgoing = time.time(), uuid.uuid4().hex
                if deal['channel'] == 'instagram':
                    recent = self.automation.one('SELECT COUNT(*) AS n FROM attempts WHERE account_id=? AND attempted_at>?', (deal['account'], now - 3600))
                    if recent['n'] >= self.config.hourly_limit:
                        raise BrandError('Instagram’s sending allowance is in use. Your draft is saved; try later.', 429)
                    if self.store.get('last_instagram_send', 0) + 30 > now:
                        raise BrandError('Wait thirty seconds between campaign replies.', 429)
                # The claim and approved state check are atomic with draft edits and inbound capture.
                with self.store.connect() as db:
                    if hasattr(self, 'deal_payments'):
                        self.deal_payments.attach(db)
                    db.execute('BEGIN IMMEDIATE')
                    current = dict(db.execute('SELECT * FROM drafts WHERE id=?', (draft['id'],)).fetchone())
                    current_deal = dict(db.execute('SELECT * FROM deals WHERE id=?', (deal['id'],)).fetchone())
                    if current['version'] != draft['version'] or current_deal['version'] != deal['version']:
                        raise BrandError('New changes arrived. Preview again.', 409)
                    if current['media_kit_version'] and current['media_kit_version'] != self.media_kits.read(db)['version']:
                        raise BrandError('Your media kit changed. Review a new draft before sending.', 409)
                    if approved != self.snapshot(current, current_deal, incoming, approved.get('human_confirmed')):
                        raise BrandError('The reply window changed. Preview your reply again.', 409)
                    payment_reply = hasattr(self, 'deal_payments') and self.deal_payments.validate_draft(current, db)
                    learn_style = self.config.live and not payment_reply and self.reply_voice.eligible(db, current, incoming)
                    db.execute('''INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,channel,status,created_at,updated_at,remove_on_send,learn_style)
                                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                               (outgoing, deal['id'], draft['id'], draft['version'], draft['body'], deal['contact'],
                                reply_subject(deal['subject']) if deal['channel'] == 'email' else '', deal['channel'], 'sending', now, now, remove_on_send, learn_style))
                try:
                    if not self.config.live:
                        provider_id, status, detail = 'sandbox', 'simulated', 'Sandbox reply only. Nothing was sent.'
                    elif deal['channel'] == 'instagram':
                        self.store.put('last_instagram_send', now)
                        self.automation.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES (?,?,?)', ('brand:' + outgoing, deal['account'], now))
                        account = self.automation.one('SELECT * FROM account WHERE singleton=1')
                        options = {'tag': 'HUMAN_AGENT'} if human_agent else {}
                        provider_id = self.meta.send_message(account['id'], {'id': deal['contact']}, {'text': draft['body']}, self.meta.decrypt(account['token']), **options)
                        status, detail = 'accepted', 'Accepted by Instagram. Inbox delivery is not independently confirmed.'
                    else:
                        provider_id = self.email.send(deal, incoming, draft['body'])
                        status, detail = 'accepted', 'Accepted by Gmail. Recipient delivery is not independently confirmed.'
                except MetaError as exc:
                    provider_id, status, detail = None, 'unknown' if exc.kind == 'unknown' else 'failed', str(exc)
                except EmailError as exc:
                    provider_id, status, detail = None, 'unknown' if exc.unknown else 'failed', str(exc)
                except Exception:
                    provider_id, status, detail = None, 'unknown', 'The send result is unconfirmed. Check the original inbox before sending again.'
                # Persist the send result and card movement together. Failed or
                # ambiguous sends stay put until the creator checks their inbox.
                with self.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if human_agent:
                        detail += ' Manually composed Human Agent reply approved by the workspace user.'
                    if status in ('accepted', 'simulated'):
                        detail += self.advance_after_reply(db, deal['id'], remove_on_send, deal['stage'])
                    db.execute('UPDATE outbox SET status=?,detail=?,provider_id=?,updated_at=? WHERE id=?',
                               (status, detail, provider_id, time.time(), outgoing))
                    if status == 'accepted' and learn_style:
                        self.learn_sent_reply(db, outgoing)
                return {'id': outgoing, 'status': status, 'detail': detail}


def register_brands(app, automation_store, config, meta, engine, start_worker):
    service = BrandService(config, automation_store, meta, engine, reply_phone=app.extensions['invoices'].reply_phone)
    store = service.store
    app.extensions['brands'] = service
    register_media_kit(app, service)
    register_reply_voice(app, service)
    register_whatsapp(app, service)

    @app.errorhandler(BrandError)
    def brand_error(exc):
        return jsonify(error=str(exc)), exc.status

    @app.errorhandler(EmailError)
    def email_error(exc):
        return jsonify(error=str(exc)), 502

    @app.get('/api/brands')
    def overview():
        account = automation_store.one('SELECT id,username,status FROM account WHERE singleton=1')
        ai = service.classification_status()
        other = request.args.get('view') == 'other'
        removed = request.args.get('view') == 'removed'
        deals = store.all('''SELECT d.*,
            (SELECT COUNT(*) FROM drafts r WHERE r.deal_id=d.id AND r.suppressed=0 AND NOT EXISTS
             (SELECT 1 FROM outbox o WHERE o.draft_id=r.id AND o.draft_version=r.version AND o.status IN ('accepted','simulated','reviewed_sent'))) AS drafts,
            (SELECT body FROM messages m WHERE m.deal_id=d.id ORDER BY happened_at DESC LIMIT 1) AS excerpt,
            (SELECT analysis_status FROM messages m WHERE m.deal_id=d.id ORDER BY happened_at DESC LIMIT 1) AS analysis_status
            FROM deals d WHERE (d.dismissed_at>0)=?
                AND (? OR (d.stage IN ('inbox','not_campaign'))=?)
            ORDER BY CASE WHEN ? THEN (d.stage!='inbox') ELSE (d.stage='inbox') END,
                updated_at DESC LIMIT 500''', (int(removed), int(removed), int(other), int(other)))
        for deal in deals:
            deal['excerpt'] = (deal['excerpt'] or '')[:200]
        return jsonify(deals=deals, stages=STAGES,
            classification_notice=ai['notice'], connections={
            'instagram': {'account': account['username'] if account else None,
                          'connected': bool(account and account['status'] == 'connected'),
                          'last_received': store.get('instagram_last_received')},
            'gmail': service.email.status(),
            'qwen': ai,
            'whatsapp': service.whatsapp.status(),
        }, worker_error=store.get('worker_error', ''), sandbox=not config.live)

    @app.get('/api/brands/status')
    def status():
        ai = service.classification_status()
        return jsonify(classification_notice=ai['notice'], connections={'qwen': ai},
                       worker_error=store.get('worker_error', ''))

    @app.get('/api/brands/<deal_id>')
    def detail(deal_id):
        return jsonify(service.detail(deal_id))

    @app.get('/api/brands/<deal_id>/instagram-conversation')
    def instagram_conversation(deal_id):
        return jsonify(service.instagram_conversation(deal_id))

    def set_removed(deal_id, removed):
        data = body()
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not deal:
                raise BrandError('This conversation was not found.', 404)
            if type(data.get('version')) is not int or deal['version'] != data['version']:
                raise BrandError('This conversation changed. Refresh it before trying again.', 409)
            if db.execute("SELECT 1 FROM outbox WHERE deal_id=? AND status='sending'", (deal_id,)).fetchone():
                raise BrandError('A reply is currently sending. Try again when it finishes.', 409)
            now = time.time()
            fields = dict(dismissed_at=now if removed else 0, updated_at=now)
            if not removed and deal['stage_before_pass']:
                fields.update(stage=deal['stage_before_pass'], stage_before_pass=None)
            update_deal(db, deal_id, deal['version'], fields)
            if not removed and deal['stage'] in ('inbox', 'not_campaign') and not deal['user_edited']:
                # Messages received while removed never resurface the thread
                # until the creator explicitly restores it.
                captured = db.execute("""SELECT analysis FROM messages WHERE deal_id=?
                    AND json_extract(analysis,'$.is_campaign_request')=1
                    ORDER BY happened_at DESC,id DESC LIMIT 1""", (deal_id,)).fetchone()
                if captured:
                    admit_campaign(db, deal_id, json.loads(captured['analysis']))
            result = dict(db.execute('SELECT id,stage,version,dismissed_at FROM deals WHERE id=?', (deal_id,)).fetchone())
        if not removed:
            service.wake.set()
        return jsonify(result)

    @app.post('/api/brands/<deal_id>/dismiss')
    def dismiss(deal_id):
        return set_removed(deal_id, True)

    @app.post('/api/brands/<deal_id>/restore')
    def restore(deal_id):
        return set_removed(deal_id, False)

    @app.post('/api/brands/manual')
    def manual():
        data = body()
        text = clean(data.get('body'), 'the enquiry', 20000, True)
        name = clean(data.get('name', ''), 'a contact name', 200)
        title = clean(data.get('subject', ''), 'a campaign title', 500)
        ident, _ = store.ingest('manual', 'workspace', uuid.uuid4().hex, '', name, title,
                               uuid.uuid4().hex, text, time.time())
        service.wake.set()
        return jsonify(id=ident), 201

    @app.patch('/api/brands/<deal_id>/stage')
    def move_stage(deal_id):
        data = body()
        if (set(data) != {'stage', 'version'} or not isinstance(data.get('stage'), str)
                or data['stage'] not in PIPELINE_STAGES or type(data.get('version')) is not int):
            raise BrandError('Choose a board stage and use the current card version.')
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not row:
                raise BrandError('This enquiry was not found.', 404)
            if row['dismissed_at'] or row['stage'] not in PIPELINE_STAGES:
                raise BrandError('Restore or review this enquiry before moving it on the board.', 409)
            if row['version'] != data['version']:
                raise BrandError('This card changed. Refresh the board before moving it.', 409)
            if db.execute("SELECT 1 FROM outbox WHERE deal_id=? AND status='sending'", (deal_id,)).fetchone():
                raise BrandError('A reply is sending. Move the card after it finishes.', 409)
            if row['stage'] != data['stage']:
                update_deal(db, deal_id, row['version'], stage_fields(row, data['stage'], time.time()))
            current = dict(db.execute('SELECT id,stage,version,user_edited,updated_at,dismissed_at FROM deals WHERE id=?', (deal_id,)).fetchone())
        return jsonify(current)

    @app.patch('/api/brands/<deal_id>')
    def update(deal_id):
        data = body()
        if data.get('stage') not in STAGES or data.get('payment') not in PAYMENTS:
            raise BrandError('Choose a valid deal stage and payment status.')
        fields = {key: clean(data.get(key, ''), key.replace('_', ' '), limit) for key, limit in
                  [('brand', 200), ('name', 200), ('subject', 500), ('value', 30), ('currency', 3),
                   ('deliverables', 2000), ('deadline', 10), ('follow_up', 10), ('notes', 5000)]}
        if fields['value'] and not re.fullmatch(r'\d{1,9}(\.\d{1,2})?', fields['value']):
            raise BrandError('Enter a positive deal value with at most two decimal places.')
        if not re.fullmatch('[A-Z]{3}', fields['currency']):
            raise BrandError('Use a three letter currency, such as INR or USD.')
        for key in ('deadline', 'follow_up'):
            if fields[key]:
                try:
                    date.fromisoformat(fields[key])
                except ValueError:
                    raise BrandError('Choose a valid date.') from None
        # Subject and destination are immutable for connected inbox replies.
        original = service.detail(deal_id)['deal']
        if (fields['currency'] != 'INR' and hasattr(service, 'business') and
                store.one('SELECT 1 FROM business_invoice_links WHERE deal_id=?', (deal_id,))):
            raise BrandError('Unlink INR invoices in the campaign plan before changing its currency.')
        if original['channel'] != 'manual':
            fields['subject'] = original['subject']
        fields.update(stage_fields(original, data['stage'], time.time()), payment=data['payment'])
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if original['stage'] != data['stage'] and db.execute(
                    "SELECT 1 FROM outbox WHERE deal_id=? AND status='sending'", (deal_id,)).fetchone():
                raise BrandError('A reply is sending. Move the card after it finishes.', 409)
            if (original['version'] != data.get('version')
                    or not update_deal(db, deal_id, original['version'], fields)):
                raise BrandError('This enquiry changed. Reload it before saving.', 409)
        return jsonify(service.detail(deal_id))

    @app.post('/api/brands/<deal_id>/draft')
    def save_draft(deal_id):
        data = body()
        text = clean(data.get('body'), 'a reply', 10000, True)
        message_id = data.get('message_id')
        now = time.time()
        with store.connect() as db:
            if hasattr(service, 'deal_payments'):
                service.deal_payments.attach(db)
            db.execute('BEGIN IMMEDIATE')
            kit_version = data.get('media_kit_version', 0)
            if type(kit_version) is not int or kit_version < 0:
                raise BrandError('Choose a valid media kit version.')
            if kit_version and kit_version != service.media_kits.read(db)['version']:
                raise BrandError('Your media kit changed. Generate a fresh reply before saving.', 409)
            incoming = db.execute('SELECT * FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if not incoming or incoming['id'] != message_id:
                raise BrandError('A newer message arrived. Reload the conversation before replying.', 409)
            previous = db.execute('SELECT * FROM drafts WHERE message_id=?', (message_id,)).fetchone()
            # Preserve the origin of refreshed suggestions beyond the bounded
            # fingerprint cache. Saving or previewing never teaches a style.
            generated = service.reply_voice.is_generated(db, text, incoming, previous)
            source = 'suggested' if generated else ('edited' if previous else 'manual')
            if previous:
                expected_version = 0 if previous['suppressed'] else previous['version']
                if expected_version != data.get('version'):
                    raise BrandError('The draft changed. Reload it before saving.', 409)
                db.execute('UPDATE drafts SET body=?,version=version+1,source=?,suppressed=0,media_kit_version=?,updated_at=? WHERE id=?', (text, source, kit_version, now, previous['id']))
                draft_id = previous['id']
            else:
                if data.get('version') not in (None, 0):
                    raise BrandError('Reload this draft before saving.', 409)
                draft_id = uuid.uuid4().hex
                db.execute('INSERT INTO drafts(id,deal_id,message_id,body,source,media_kit_version,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)',
                           (draft_id, deal_id, message_id, text, source, kit_version, now, now))
            draft = dict(db.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone())
            if hasattr(service, 'deal_payments'):
                service.deal_payments.save_context(db, draft, data)
                draft = dict(db.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone())
            voice = service.reply_voice.summary(incoming['channel'], db, incoming['account'])
        return jsonify({**draft, 'reply_voice': voice, 'style_learned': False})

    @app.post('/api/brands/<deal_id>/personalize')
    def personalize_existing(deal_id):
        data = body()
        with store.connect() as db:
            deal = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
            if not deal:
                raise BrandError('This enquiry was not found.', 404)
            if deal['dismissed_at']:
                raise BrandError('Restore this conversation before drafting a reply.', 409)
            if service.reply_window(deal)['mode'] == 'human_agent':
                raise BrandError('Write a manual reply for this older enquiry. Generated replies are unavailable in the Human Agent window.', 409)
            messages = db.execute('SELECT * FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC', (deal_id,)).fetchall()
            if not messages or messages[0]['id'] != data.get('message_id') or deal['version'] != data.get('version'):
                raise BrandError('This conversation changed. Refresh it before drafting.', 409)
            if not any(campaign_evidence(message['body']) for message in messages):
                raise BrandError('No creator request was found in this conversation. You can write a reply manually.')
            kit = service.media_kits.read(db)
        if not kit['version'] or not kit['use_for_replies']:
            raise MediaKitError('Save your media kit and enable personalized replies first.')
        # This returns an editable suggestion only. Existing drafts stay saved
        # until the creator chooses Save draft, then previews before sending.
        return jsonify(service.draft_reply({'is_campaign_request': True}, messages[0]['body'], deal['channel'],
                                           kit, account=deal['account']))

    @app.post('/api/brands/<deal_id>/analyze')
    def analyze(deal_id):
        deal = store.one('SELECT dismissed_at FROM deals WHERE id=?', (deal_id,))
        if deal and deal['dismissed_at']:
            raise BrandError('Restore this conversation to the board before asking Qwen to review it.', 409)
        incoming = store.one('SELECT * FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,))
        if not incoming:
            raise BrandError('Enquiry not found.', 404)
        if incoming['analysis_status'] == 'processing':
            raise BrandError('Qwen is already working on this enquiry.', 409)
        store.execute("UPDATE messages SET analysis_status='pending',next_attempt=0 WHERE id=?", (incoming['id'],))
        service.wake.set()
        return jsonify(queued=True)

    @app.post('/api/brands/drafts/<draft_id>/preview')
    def preview(draft_id):
        data = body()
        return jsonify(service.preview(draft_id, data.get('version'), data.get('human_confirmed')))

    @app.post('/api/brands/send')
    def send():
        data = body()
        if data.get('confirmed') is not True:
            raise BrandError('Review the preview and confirm sending.')
        return jsonify(service.send(data.get('review_token'), data.get('remove_on_send')))

    @app.post('/api/brands/gmail/configure')
    def configure_gmail():
        data = body()
        with service.email_lock:
            service.email.configure(data.get('client_id'), data.get('client_secret'))
        return jsonify(configured=True)

    @app.post('/api/brands/outbox/<outgoing_id>/resolve')
    def resolve_result(outgoing_id):
        data = body()
        if data.get('confirmed') is not True or data.get('outcome') not in ('sent', 'not_sent'):
            raise BrandError('Check the original inbox and choose the result before continuing.')
        with service.send_lock, store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM outbox WHERE id=?', (outgoing_id,)).fetchone()
            if not previous or previous['status'] not in ('failed', 'unknown'):
                raise BrandError('This result no longer needs review. Reload the conversation.', 409)
            status = 'reviewed_sent' if data['outcome'] == 'sent' else 'reviewed_not_sent'
            detail = ('You confirmed this reply in the original inbox.' if data['outcome'] == 'sent' else
                      'You confirmed this reply was not sent. A new preview is required before another attempt.')
            learn_style = False
            if data['outcome'] == 'sent':
                # Older sends predate the preview option. Never consult a newer draft.
                remove = previous['remove_on_send']
                if remove is None:
                    remove = suggests_pass(previous['body'])
                newer = db.execute("""SELECT 1 FROM outbox WHERE deal_id=? AND created_at>?
                    AND status IN ('accepted','simulated','reviewed_sent')""",
                    (previous['deal_id'], previous['created_at'])).fetchone()
                if not newer:
                    detail += service.advance_after_reply(db, previous['deal_id'], remove)
                    learn_style = previous['learn_style']
            db.execute('UPDATE outbox SET status=?,detail=?,updated_at=? WHERE id=?', (status, detail, time.time(), outgoing_id))
            if learn_style:
                service.learn_sent_reply(db, outgoing_id)
            if data['outcome'] == 'not_sent':
                db.execute('UPDATE drafts SET version=version+1 WHERE id=? AND version=?',
                           (previous['draft_id'], previous['draft_version']))
        return jsonify(ok=True)

    @app.post('/api/brands/gmail/connect')
    def gmail_connect():
        if not config.live:
            raise BrandError('Connect Gmail from the live workspace.')
        data = body() if request.data else {}
        accounts = service.email.accounts()
        reconnect = data.get('account')
        if reconnect is not None and reconnect not in accounts:
            raise BrandError('Refresh your Gmail accounts before reconnecting.', 409)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        session['brand_gmail_oauth'] = dict(state=state, verifier=verifier, started=time.time(),
                                            additional=bool(accounts) and not reconnect, reconnect=reconnect)
        return jsonify(url=service.email.authorize_url(state, verifier))

    @app.get('/auth/brands/gmail/callback')
    def gmail_callback():
        pending = session.pop('brand_gmail_oauth', {})
        workspace = getattr(config, 'workspace_id', None)
        authenticated = (request.environ.get('replylane.workspace_id') == workspace
                         if workspace else session.get('authenticated'))
        if not authenticated or not pending or time.time() - pending.get('started', 0) > 600 or not secrets.compare_digest(request.args.get('state', ''), pending.get('state', '')):
            return 'This connection request expired. Sign in to JustCreate and try again.', 400
        if not request.args.get('code'):
            store.put('gmail_connect_error', 'Google sign in was not completed. Existing accounts are unchanged.')
            return redirect('/#brands-connections')
        with service.email_lock:
            try:
                service.email.exchange(request.args['code'], pending['verifier'],
                                       additional=pending.get('additional'), reconnect=pending.get('reconnect'))
                store.put('gmail_connect_error', '')
            except EmailError as exc:
                store.put('gmail_connect_error', str(exc))
        service.wake.set()
        return redirect('/#brands-connections')

    @app.post('/api/brands/gmail/disconnect')
    def gmail_disconnect():
        data = body() if request.data else {}
        with service.email_lock, store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            accounts = service.email.accounts(db)
            account = data.get('account')
            if not data and len(accounts) == 1 and accounts[0] == store.get('gmail_email'):
                account = accounts[0]  # Previously loaded single mailbox clients.
            if account not in accounts:
                raise BrandError('Choose a connected Gmail account to disconnect.', 409)
            if service.reply_voice.direct:
                service.reply_voice.direct.disconnect('email', account, db)
            service.email.disconnect(db, account)
            db.execute("DELETE FROM settings WHERE key='gmail_connect_error'")
        return jsonify(disconnected=True)

    if start_worker:
        service.start()
        atexit.register(service.stop)
    return service
