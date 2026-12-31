"""Opted in, read only style learning from known campaign threads.

No direct message body goes into the ledger. Each accepted sample contains
only neutral presentation traits, the enquiry type and a duplicate check.
"""
import json
import logging
import re
import threading
import time
from email.utils import getaddresses

from .brand_email import GmailInbox, body_text
from .campaign_filter import campaign_evidence
from .follow_recovery import provider_time
from .reply_voice import MAX_EXAMPLES, ReplyVoiceError, features, fingerprint, reply_context

WINDOW = 30 * 86400
QUOTE = re.compile(
    r'^\s*(?:>|--\s*$|(?:from|sent|to|subject):\s|sent from my\b|get outlook for\b|'
    r'-{2,}\s*(?:original|forwarded) message|begin forwarded message:|'
    r'on [^\n]{1,400}(?:\n[^\n]{1,300}){0,2} wrote:\s*$)', re.I | re.M)
AUTOMATIC = re.compile(
    r'\b(?:automated (?:response|reply|message)|auto[ -]?reply|out of (?:the )?office|'
    r'do not reply|unmonitored mailbox|away from (?:my |the )?office)\b', re.I)


def mailbox(headers, name):
    values = getaddresses([headers.get(name, '')])
    return values[0][1].casefold() if len(values) == 1 else ''


def gmail_pairs(thread, deal):
    """Only a sent reply to the exact original message in this one to one thread."""
    if thread.get('id') != deal['thread']:
        return
    parents = {}
    for msg in sorted(thread.get('messages', []), key=lambda item: int(item.get('internalDate', 0))):
        if msg.get('threadId') != deal['thread'] or not msg.get('id'):
            continue
        payload = msg.get('payload', {})
        headers = {}
        for header in payload.get('headers', []):
            name = header.get('name', '').lower()
            if name in headers and name in ('to', 'from', 'message-id', 'in-reply-to'):
                headers = {}
                break
            headers[name] = header.get('value', '')
        labels = set(msg.get('labelIds', []))
        if labels.intersection({'DRAFT', 'TRASH', 'SPAM', 'SCHEDULED'}) or not headers:
            continue
        sender = mailbox(headers, 'from')
        if any(headers.get(k) for k in ('cc', 'bcc', 'list-id', 'list-unsubscribe')):
            continue
        if 'SENT' not in labels:
            parent = headers.get('message-id', '').strip()
            if sender == deal['contact'].casefold() and parent:
                parents[parent] = msg['id'] if parent not in parents else None
            continue
        parent = parents.get(headers.get('in-reply-to', '').strip())
        if (not parent or sender != deal['account'].casefold()
                or mailbox(headers, 'to') != deal['contact'].casefold()
                or any(headers.get(k) for k in ('x-autoreply', 'x-autorespond', 'precedence'))
                or headers.get('auto-submitted', 'no').lower() != 'no'
                or re.match(r'^(?:fwd?:|automatic reply:|out of office:)', headers.get('subject', ''), re.I)):
            continue
        text = QUOTE.split(body_text(payload, reply_only=True), maxsplit=1)[0].strip()
        yield parent, msg['id'], int(msg.get('internalDate', 0)) / 1000, text


def instagram_pairs(messages, deal):
    """Graph returns newest first. Never pair across another message or a gap."""
    for reply, parent in zip(messages, messages[1:]):
        if (reply.get('from', {}).get('id') != deal['account']
                or parent.get('from', {}).get('id') != deal['contact']
                or not reply.get('id') or not parent.get('id')
                or any(reply.get(key) for key in ('is_deleted', 'is_unsupported', 'attachments',
                                                  'shares', 'quick_reply', 'app_id', 'is_self'))
                or (reply.get('reply_to') and reply['reply_to'].get('mid') != parent['id'])):
            continue
        sent = provider_time(reply.get('created_time'))
        if 0 < provider_time(parent.get('created_time')) <= sent:
            yield parent['id'], reply['id'], sent, reply.get('message')


class DirectReplies:
    def __init__(self, service):
        self.service, self.voice = service, service.reply_voice
        self.store = service.store
        self.thread = None

    def connection(self, db, channel, account=None, key=None):
        if channel == 'instagram':
            row = self.service.automation.one(
                "SELECT id,username FROM account WHERE singleton=1 AND status='connected' AND token IS NOT NULL")
            if row:
                return row['id'], '@' + row['username']
        elif channel == 'email':
            accounts = self.service.email.accounts(db)
            if key is not None:
                accounts = [a for a in accounts if fingerprint('email:' + a) == key]
            if account is not None:
                accounts = [a for a in accounts if a == account]
            if len(accounts) == 1:
                return accounts[0], accounts[0]
        return None, None

    def status(self, db, channel, account=None):
        account, label = self.connection(db, channel, account)
        if not account:
            return None
        key = fingerprint(channel + ':' + account)
        row = db.execute('SELECT * FROM reply_direct_settings WHERE channel=? AND account_key=?',
                         (channel, key)).fetchone()
        return dict(account=label, key=key, enabled=bool(row and row['enabled']),
                    offered=row is None, failed=bool(row and row['failed']))

    def active_key(self, db, channel, account=None):
        status = self.status(db, channel, account)
        return status['key'] if status and status['enabled'] else None

    def advance_floor(self, db):
        # Pausing, resuming or forgetting must also invalidate in-flight reads.
        now = time.time()
        db.execute("INSERT OR REPLACE INTO settings VALUES ('reply_direct_floor',?)", (json.dumps(now),))
        db.execute('UPDATE reply_direct_settings SET since=?,next_check=0', (now,))

    def configure(self, db, channel, data):
        account, _ = self.connection(db, channel, data.get('account'), data.get('key'))
        status = self.status(db, channel, account) if account else None
        if not status or data.get('key') != status['key']:
            raise ReplyVoiceError('The connected account changed. Refresh and try again.', 409)
        enabled = data['enabled']
        if enabled and (not self.voice.state(db)['enabled'] or data.get('confirmed') is not True):
            raise ReplyVoiceError('Turn on learning and approve this account first.', 409)
        if status['enabled'] and enabled:
            return account
        floors = db.execute("SELECT value FROM settings WHERE key IN ('reply_direct_floor',?)",
                            ('reply_direct_floor:' + status['key'],))
        now = time.time()
        since = max(now - WINDOW, max((json.loads(floor[0]) for floor in floors), default=0))
        if not status['offered']:
            since = now
        db.execute('DELETE FROM reply_direct_examples WHERE channel=? AND account_key=?', (channel, status['key']))
        db.execute('''INSERT OR REPLACE INTO reply_direct_settings(channel,account_key,enabled,since)
                      VALUES (?,?,?,?)''', (channel, status['key'], enabled, since))
        db.execute('UPDATE reply_voice_state SET version=version+1')
        return account

    def disconnect(self, channel, account=None, db=None):
        if db is None:
            with self.store.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.disconnect(channel, account, connection)
        key = fingerprint(channel + ':' + account) if account else None
        rows = db.execute('''SELECT account_key FROM reply_direct_settings
            WHERE channel=? AND (? IS NULL OR account_key=?)''', (channel, key, key)).fetchall()
        for row in rows:
            params = (channel, row[0])
            db.execute('DELETE FROM reply_direct_settings WHERE channel=? AND account_key=?', params)
            db.execute('DELETE FROM reply_direct_examples WHERE channel=? AND account_key=?', params)
            db.execute('UPDATE reply_voice_state SET version=version+1')
            db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                       ('reply_direct_floor:' + row[0], json.dumps(time.time())))

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def schedule(self):
        # Keep network reads off the drafting, send and automation workers.
        if self.running() or self.service.stop_event.is_set():
            return
        due = self.store.one('''SELECT channel,account_key FROM reply_direct_settings,reply_voice_state
            WHERE reply_direct_settings.enabled=1 AND reply_voice_state.enabled=1 AND next_check<=?
            ORDER BY next_check LIMIT 1''', (time.time(),))
        if due:
            self.thread = threading.Thread(target=self.poll, args=(due['channel'], due['account_key']),
                                           name='replylane-direct-style', daemon=True)
            self.thread.start()

    def _claim(self, channel, key):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now = time.time()
            row = db.execute('''SELECT * FROM reply_direct_settings WHERE channel=? AND enabled=1 AND next_check<=?
                AND (? IS NULL OR account_key=?) ORDER BY next_check LIMIT 1''', (channel, now, key, key)).fetchone()
            if not row or not self.voice.state(db)['enabled']:
                return None
            account, _ = self.connection(db, channel, key=row['account_key'])
            if not account or row['account_key'] != fingerprint(channel + ':' + account):
                db.execute('UPDATE reply_direct_settings SET next_check=? WHERE channel=? AND account_key=?',
                           (now + 300, channel, row['account_key']))
                return None
            # Rotate through known campaign conversations. Never search the
            # mailbox, enumerate personal DMs or create brand deals here.
            db.create_function('campaign_evidence', 1, campaign_evidence)
            deals = db.execute("""SELECT d.id,d.channel,d.account,d.contact,d.thread FROM deals d
                WHERE d.channel=? AND d.account=?
                AND d.dismissed_at=0 AND d.stage NOT IN ('inbox','not_campaign','declined','archived')
                AND d.last_inbound>=? AND EXISTS
                 (SELECT 1 FROM messages m WHERE m.deal_id=d.id AND m.analysis_status='ready'
                  AND m.account=d.account AND m.channel=d.channel AND m.happened_at>=?
                  AND json_extract(m.analysis,'$.is_campaign_request')=1 AND campaign_evidence(m.body) IS NOT NULL)
                ORDER BY d.last_inbound DESC,d.id""", (channel, account, now - WINDOW, now - WINDOW)).fetchall()
            index = next((i+1 for i,d in enumerate(deals) if d['id'] == row['cursor']), 0)
            deal = deals[index % len(deals)] if deals else None
            delay = max(60, 600 / max(1, len(deals))) if deal else 120
            db.execute('UPDATE reply_direct_settings SET next_check=?,cursor=? WHERE channel=? AND account_key=?',
                       (now + delay, deal['id'] if deal else '', channel, row['account_key']))
            if deal:
                return dict(deal), dict(row), self.voice.state(db)['version']

    def _current(self, db, job):
        deal, settings, version = job
        state = self.voice.state(db)
        return (not self.service.stop_event.is_set() and state['enabled'] and state['version'] == version
                and self.active_key(db, deal['channel'], deal['account']) == settings['account_key']
                and db.execute('''SELECT 1 FROM deals WHERE id=? AND account=? AND thread=? AND contact=?
                    AND dismissed_at=0 AND stage NOT IN ('inbox','not_campaign','declined','archived')''',
                    (deal['id'], deal['account'], deal['thread'], deal['contact'])).fetchone())

    def _read(self, job):
        deal = job[0]
        service = self.service
        if deal['channel'] == 'email':
            if not re.fullmatch(r'[A-Za-z0-9_-]+', deal['thread']):
                return []
            with service.email_lock, self.store.connect() as db:
                if not self._current(db, job):
                    return []
                token = service.email.access_token(deal['account'])
            # A thread read should never hold the send lock while waiting on Google.
            reader = GmailInbox(self.store, service.meta, service.config.base_url)
            try:
                result = reader.call('GET', 'threads/' + deal['thread'], token=token, params={'format': 'full'})
                return list(gmail_pairs(result, deal))
            finally:
                reader.http.close()
        with self.store.connect() as db:
            if not self._current(db, job):
                return []
        account = service.automation.one("SELECT * FROM account WHERE status='connected' AND id=?", (deal['account'],))
        if not account or deal['thread'] != deal['contact'] or deal['contact'] == deal['account']:
            return []
        token = service.meta.decrypt(account['token'])
        tid = service.meta.campaign_thread(account['id'], deal['contact'], token)
        with self.store.connect() as db:
            if not tid or not self._current(db, job):
                return []
        messages = service.meta.thread_messages(tid, token)
        return list(instagram_pairs(messages, deal))

    def _automated(self, deal, mid, happened):
        params = (deal['account'], deal['contact'], mid, happened - 2)
        for table in ('events', 'dm_requests'):
            if self.service.automation.one('SELECT 1 FROM ' + table + ''' WHERE account_id=? AND sender_id=?
                    AND (message_id=? OR started_at>=?) LIMIT 1''', params):
                return True
        return False

    def _learn(self, db, job, parent, mid, sent_at, text):
        deal, settings, _ = job
        channel = deal['channel']
        now = time.time()
        if (not isinstance(mid, str) or not 0 < len(mid) <= 2000 or not isinstance(text, str)
                or not max(now - WINDOW, settings['since']) < sent_at <= now
                or not 30 <= len(text.strip()) <= 10000 or len(text.split()) < 6 or AUTOMATIC.search(text)):
            return False
        text = text.strip()
        key = 'direct:' + fingerprint(settings['account_key'] + ':' + mid)
        if db.execute('SELECT 1 FROM reply_direct_examples WHERE id=?', (key,)).fetchone():
            return False
        msg = db.execute("""SELECT * FROM messages WHERE deal_id=? AND channel=? AND account=?
            AND external_id=? AND analysis_status='ready' AND happened_at BETWEEN ? AND ?
            AND json_extract(analysis,'$.is_campaign_request')=1""",
            (deal['id'], channel, deal['account'], parent, now - WINDOW, sent_at + 1)).fetchone()
        if not msg or not campaign_evidence(msg['body']) or fingerprint(msg['body']) == fingerprint(text):
            return False
        draft = db.execute('SELECT source,body FROM drafts WHERE message_id=?', (msg['id'],)).fetchone()
        if self.voice.is_generated(db, text, msg, draft) or self.voice.duplicate(db, channel, text, deal['account']):
            return False
        if db.execute("""SELECT 1 FROM outbox o JOIN deals d ON d.id=o.deal_id
                WHERE o.channel=? AND d.account=? AND (o.provider_id=? OR
                (o.deal_id=? AND (trim(o.body)=? OR o.status IN ('sending','unknown'))))""",
                (channel, deal['account'], mid, deal['id'], text)).fetchone():
            return False
        if channel == 'instagram' and self._automated(deal, mid, msg['happened_at']):
            return False
        # Older history must not displace more recent examples on every pass.
        oldest, count = db.execute('SELECT min(updated_at),count(*) FROM reply_style_entries').fetchone()
        if count >= MAX_EXAMPLES and sent_at <= oldest:
            return False
        context = reply_context(msg['body'], self.service.media_kits.read(db))
        sample = dict(direct=True, features=features(text), context=context, digest=fingerprint(text))
        encrypted = self.voice.cipher.encrypt(json.dumps(sample, ensure_ascii=False).encode()).decode()
        db.execute('INSERT INTO reply_direct_examples VALUES (?,?,?,?,?)',
                   (key, channel, settings['account_key'], encrypted, sent_at))
        self.voice.trim(db)
        return True

    def poll(self, channel, key=None):
        job = None
        try:
            job = self._claim(channel, key)
            if not job or self.service.stop_event.is_set():
                return
            pairs = self._read(job)
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not self._current(db, job):
                    return
                changed = False
                for pair in sorted(pairs, key=lambda p: p[2], reverse=True):
                    changed |= self._learn(db, job, *pair)
                if changed:
                    db.execute('UPDATE reply_voice_state SET version=version+1')
                db.execute('UPDATE reply_direct_settings SET failed=0 WHERE channel=? AND account_key=?',
                           (channel, job[1]['account_key']))
        except Exception as exc:
            # Keep provider bodies, addresses and credentials out of logs.
            logging.getLogger(__name__).warning('Direct %s reply check deferred (%s)', channel, type(exc).__name__)
            if job:
                with self.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if self._current(db, job):
                        db.execute('''UPDATE reply_direct_settings SET failed=1,next_check=?
                            WHERE channel=? AND account_key=?''', (time.time() + 900, channel, job[1]['account_key']))
