"""Small, independent ledger for campaign enquiries and reviewed replies."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .campaign_filter import (MISSING_EVIDENCE, campaign_evidence, move_non_campaigns,
                              retail_promotion, source_campaign)


SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deals(
 id TEXT PRIMARY KEY, channel TEXT NOT NULL, account TEXT NOT NULL,
 thread TEXT NOT NULL, contact TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
 subject TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
 stage TEXT NOT NULL DEFAULT 'inbox', value TEXT NOT NULL DEFAULT '',
 currency TEXT NOT NULL DEFAULT 'INR', deliverables TEXT NOT NULL DEFAULT '',
 deadline TEXT NOT NULL DEFAULT '', follow_up TEXT NOT NULL DEFAULT '',
 payment TEXT NOT NULL DEFAULT 'not_agreed', notes TEXT NOT NULL DEFAULT '',
 version INTEGER NOT NULL DEFAULT 1, user_edited INTEGER NOT NULL DEFAULT 0, last_inbound REAL NOT NULL,
 dismissed_at REAL NOT NULL DEFAULT 0, stage_before_pass TEXT,
 created_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(channel,account,thread));
CREATE TABLE IF NOT EXISTS messages(
 id TEXT PRIMARY KEY, deal_id TEXT NOT NULL REFERENCES deals(id),
 external_id TEXT NOT NULL, channel TEXT NOT NULL, account TEXT NOT NULL,
 body TEXT NOT NULL, happened_at REAL NOT NULL, metadata TEXT NOT NULL DEFAULT '{}',
 analysis_status TEXT NOT NULL DEFAULT 'pending', analysis TEXT NOT NULL DEFAULT '{}',
 analysis_error TEXT NOT NULL DEFAULT '', next_attempt REAL NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0,
 UNIQUE(channel,account,external_id));
CREATE TABLE IF NOT EXISTS drafts(
 id TEXT PRIMARY KEY, deal_id TEXT NOT NULL REFERENCES deals(id),
 message_id TEXT NOT NULL UNIQUE REFERENCES messages(id), body TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1, source TEXT NOT NULL,
 suppressed INTEGER NOT NULL DEFAULT 0,
 media_kit_version INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
 id TEXT PRIMARY KEY, deal_id TEXT NOT NULL REFERENCES deals(id),
 draft_id TEXT NOT NULL, draft_version INTEGER NOT NULL, body TEXT NOT NULL,
 recipient TEXT NOT NULL, subject TEXT NOT NULL, channel TEXT NOT NULL,
 status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', provider_id TEXT, remove_on_send INTEGER,
 learn_style INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(draft_id,draft_version));
CREATE INDEX IF NOT EXISTS brand_jobs ON messages(analysis_status,next_attempt);
CREATE INDEX IF NOT EXISTS brand_message_deal ON messages(deal_id,happened_at);
CREATE TABLE IF NOT EXISTS classification_audit(
 message_id TEXT NOT NULL REFERENCES messages(id), revision TEXT NOT NULL,
 analysis_status TEXT NOT NULL, analysis TEXT NOT NULL, analysis_error TEXT NOT NULL,
 created_at REAL NOT NULL, PRIMARY KEY(message_id,revision));
'''


def admit_campaign(db, deal_id, detection):
    """Only promote an untouched conversation. Never reset a later pipeline stage."""
    return db.execute("""UPDATE deals SET stage='new',version=version+1,
            brand=CASE WHEN brand='' THEN ? ELSE brand END
        WHERE id=? AND stage IN ('inbox','not_campaign')
          AND user_edited=0 AND dismissed_at=0
          AND NOT EXISTS (SELECT 1 FROM outbox WHERE deal_id=deals.id)""",
        (detection.get('brand') or '', deal_id)).rowcount


def recover_campaigns(db):
    """Recheck captured messages once per workspace, with no provider or model calls."""
    revision = 'campaign_recovery_v1'
    if db.execute('SELECT 1 FROM settings WHERE key=?', (revision,)).fetchone():
        return
    now = time.time()
    counts = dict(checked=0, recovered=0, queued=0)
    candidates = db.execute("""SELECT m.*,
            (SELECT id FROM messages WHERE deal_id=d.id ORDER BY happened_at DESC,rowid DESC LIMIT 1) latest
        FROM messages m JOIN deals d ON d.id=m.deal_id
        WHERE d.dismissed_at=0 AND d.user_edited=0
          AND d.stage IN ('inbox','not_campaign')
          AND NOT EXISTS (SELECT 1 FROM outbox WHERE deal_id=d.id)
        ORDER BY m.happened_at DESC,m.rowid DESC""")
    # Use the newest clear brief, even when the latest message is a follow up.
    # Do not draft a response to an old brief or replace an existing draft.
    for row in candidates:
        counts['checked'] += 1
        detection = source_campaign(row['body'])
        if not detection or not admit_campaign(db, row['deal_id'], detection):
            continue
        counts['recovered'] += 1
        if db.execute('SELECT 1 FROM drafts WHERE deal_id=?', (row['deal_id'],)).fetchone():
            continue
        db.execute('INSERT INTO classification_audit VALUES (?,?,?,?,?,?)',
                   (row['id'], revision, row['analysis_status'], row['analysis'], row['analysis_error'], now))
        status, error = 'manual', ''
        if row['channel'] == 'whatsapp' and row['analysis_status'] == 'manual' and not row['attempts']:
            # Keep the review requirement for inaccessible attachments.
            error = row['analysis_error']
        elif row['id'] == row['latest'] and row['happened_at'] > now - 86400:
            status = 'pending'
            counts['queued'] += 1
        db.execute('UPDATE messages SET analysis_status=?,analysis=?,analysis_error=?,next_attempt=0 WHERE id=?',
                   (status, json.dumps(detection), error, row['id']))
    db.execute('INSERT INTO settings VALUES (?,?)', (revision, json.dumps(counts)))
    return counts


class BrandStore:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            if 'user_edited' not in {r['name'] for r in db.execute('PRAGMA table_info(deals)')}:
                db.execute('ALTER TABLE deals ADD COLUMN user_edited INTEGER NOT NULL DEFAULT 0')
            if 'dismissed_at' not in {r['name'] for r in db.execute('PRAGMA table_info(deals)')}:
                db.execute('ALTER TABLE deals ADD COLUMN dismissed_at REAL NOT NULL DEFAULT 0')
            if 'stage_before_pass' not in {r['name'] for r in db.execute('PRAGMA table_info(deals)')}:
                db.execute('ALTER TABLE deals ADD COLUMN stage_before_pass TEXT')
            if 'remove_on_send' not in {r['name'] for r in db.execute('PRAGMA table_info(outbox)')}:
                db.execute('ALTER TABLE outbox ADD COLUMN remove_on_send INTEGER')
            if 'learn_style' not in {r['name'] for r in db.execute('PRAGMA table_info(outbox)')}:
                # Older sends have no recorded authorship decision. The history
                # import verifies those against the original draft separately.
                db.execute('ALTER TABLE outbox ADD COLUMN learn_style INTEGER NOT NULL DEFAULT 0')
            if 'suppressed' not in {r['name'] for r in db.execute('PRAGMA table_info(drafts)')}:
                db.execute('ALTER TABLE drafts ADD COLUMN suppressed INTEGER NOT NULL DEFAULT 0')
            if 'media_kit_version' not in {r['name'] for r in db.execute('PRAGMA table_info(drafts)')}:
                db.execute('ALTER TABLE drafts ADD COLUMN media_kit_version INTEGER NOT NULL DEFAULT 0')
            # A crash after a provider call is ambiguous, never an automatic resend.
            db.execute("UPDATE outbox SET status='unknown',detail='Sending was interrupted. Check the inbox before sending again.' WHERE status='sending'")
            db.execute("UPDATE messages SET analysis_status='pending' WHERE analysis_status='processing'")
            self._filter_existing(db)
            self._recheck_campaigns(db)
            recover_campaigns(db)
        os.chmod(path, 0o600)

    def _filter_existing(self, db):
        if db.execute("SELECT 1 FROM settings WHERE key='retail_filter_v1'").fetchone():
            return
        # Upgrade previously imported mail, including long messages and jobs
        # deferred while Qwen is unavailable. Keep original messages and edits.
        for row in db.execute("""SELECT m.*,d.subject FROM messages m
                JOIN deals d ON d.id=m.deal_id WHERE m.channel='email'
                AND m.analysis_status IN ('pending','deferred','manual')""").fetchall():
            result = retail_promotion(row['subject'], row['body'], json.loads(row['metadata']))
            if result:
                db.execute("""UPDATE messages SET analysis_status='ready',analysis=?,
                    analysis_error='' WHERE id=?""", (json.dumps(result), row['id']))
        move_non_campaigns(db)
        db.execute("INSERT INTO settings VALUES ('retail_filter_v1','true')")

    def _recheck_campaigns(self, db):
        if db.execute("SELECT 1 FROM settings WHERE key='campaign_admission_v2'").fetchone():
            return
        for row in db.execute('''SELECT m.*,d.subject FROM messages m
                JOIN deals d ON d.id=m.deal_id WHERE m.channel!='manual' ''').fetchall():
            previous = json.loads(row['analysis'])
            metadata = json.loads(row['metadata'])
            result = (retail_promotion(metadata.get('subject', row['subject']), row['body'], metadata)
                      if row['channel'] == 'email' else None)
            unsupported = previous.get('is_campaign_request') is True and not campaign_evidence(row['body'])
            if not result and not unsupported:
                continue
            if result == previous and row['analysis_status'] == 'ready':
                continue
            db.execute('INSERT INTO classification_audit VALUES (?,?,?,?,?,?)',
                       (row['id'], 'campaign_admission_v2', row['analysis_status'], row['analysis'],
                        row['analysis_error'], time.time()))
            # Retain the original generated text for audit, but remove invalid
            # suggestions from the UI and invalidate any outstanding previews.
            # Human edits and any reply with send history are always preserved.
            db.execute('''UPDATE drafts SET suppressed=1,version=version+1
                WHERE message_id=? AND source IN ('local_qwen','claude_haiku') AND version=1
                AND body=? AND NOT EXISTS (SELECT 1 FROM outbox WHERE draft_id=drafts.id)''',
                (row['id'], previous.get('draft_reply')))
            db.execute('''UPDATE messages SET analysis_status=?,analysis=?,analysis_error=?,next_attempt=0
                WHERE id=?''', ('ready' if result else 'manual', json.dumps(result or {
                    'provider': 'campaign_admission', 'is_campaign_request': None,
                    'draft_reply': None, 'requires_review': True, 'can_auto_send': False}),
                    '' if result else MISSING_EVIDENCE, row['id']))
        # Only undo automatic promotion. A genuine earlier invitation keeps its
        # thread in the pipeline even when a later follow up has no new brief.
        db.execute('''UPDATE deals SET stage='inbox',version=version+1
            WHERE stage='new' AND user_edited=0 AND channel!='manual'
            AND NOT EXISTS (SELECT 1 FROM outbox WHERE deal_id=deals.id)
            AND NOT EXISTS (SELECT 1 FROM drafts WHERE deal_id=deals.id AND suppressed=0)
            AND NOT EXISTS (SELECT 1 FROM messages WHERE deal_id=deals.id
                AND analysis_status='ready' AND json_extract(analysis,'$.is_campaign_request')=1)''')
        move_non_campaigns(db)
        db.execute("INSERT INTO settings VALUES ('campaign_admission_v2','true')")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def one(self, sql, args=()):
        with self.connect() as db:
            row = db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, args=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def execute(self, sql, args=()):
        with self.connect() as db:
            return db.execute(sql, args).rowcount

    def get(self, key, default=None):
        row = self.one('SELECT value FROM settings WHERE key=?', (key,))
        return json.loads(row['value']) if row else default

    def put(self, key, value):
        self.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, json.dumps(value)))

    def ingest(self, channel, account, thread, contact, name, subject, external_id,
               body, happened_at, metadata=None, *, manual_review=''):
        now, deal_id, message_id = time.time(), uuid.uuid4().hex, uuid.uuid4().hex
        metadata = dict(metadata or {})
        metadata.setdefault('subject', subject)
        body = body[:20000]
        detection = source_campaign(body)
        analysis = retail_promotion(subject, body, metadata) if channel == 'email' and not detection else None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            exists = db.execute('SELECT deal_id FROM messages WHERE channel=? AND account=? AND external_id=?',
                                (channel, account, external_id)).fetchone()
            if exists:
                return exists['deal_id'], False
            row = db.execute('SELECT id FROM deals WHERE channel=? AND account=? AND thread=?',
                             (channel, account, thread)).fetchone()
            if row:
                deal_id = row['id']
                db.execute('''UPDATE deals SET contact=CASE WHEN ?>=last_inbound THEN ? ELSE contact END,
                              name=CASE WHEN name='' AND ?>=last_inbound THEN ? ELSE name END,
                              last_inbound=MAX(last_inbound,?),updated_at=?,version=version+1 WHERE id=?''',
                           (happened_at, contact, happened_at, name, happened_at, now, deal_id))
            else:
                db.execute('''INSERT INTO deals(id,channel,account,thread,contact,name,subject,last_inbound,created_at,updated_at)
                              VALUES (?,?,?,?,?,?,?,?,?,?)''',
                           (deal_id, channel, account, thread, contact, name, subject, happened_at, now, now))
            db.execute('''INSERT INTO messages(id,deal_id,external_id,channel,account,body,happened_at,metadata,analysis)
                          VALUES (?,?,?,?,?,?,?,?,?)''',
                       (message_id, deal_id, external_id, channel, account, body, happened_at,
                        json.dumps(metadata), json.dumps(detection or {})))
            if manual_review:
                db.execute("UPDATE messages SET analysis_status='manual',analysis_error=? WHERE id=?",
                           (manual_review, message_id))
            if detection:
                # Commit the source evidence and board entry with message capture.
                # Drafting runs in another transaction and can fail independently.
                admit_campaign(db, deal_id, detection)
            elif analysis and not manual_review:
                db.execute("UPDATE messages SET analysis_status='ready',analysis=? WHERE id=?",
                           (json.dumps(analysis), message_id))
                move_non_campaigns(db, deal_id)
            else:
                # A later message can turn a previously unrelated thread into an
                # opportunity. Explicit user decisions are never reversed.
                db.execute("""UPDATE deals SET stage='inbox',version=version+1
                    WHERE id=? AND stage='not_campaign' AND user_edited=0 AND dismissed_at=0""", (deal_id,))
        return deal_id, True
