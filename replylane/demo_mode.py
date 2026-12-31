"""Private demo configuration and fail closed authorization for every demo send.

Only signature verified comment webhooks can create receipts. A separate Graph
read must confirm the same scoped identity, post and original comment time before
binding or enqueueing. Existing campaign events never acquire demo privileges.
"""
import json
import math
import re
import time
import uuid

BLOCKED = 'Demo authorization is no longer valid. No demo response was sent.'
UNSUPPORTED = 'Demo mode supports new comment replies only. Shares, recovery and followups are blocked.'

# A webhook ignored before any rule existed is receipt history, not campaign
# activity. Unknown or partial records remain ineligible. Never rewrite them.
CAMPAIGN_EVENT = """e.demo_revision='' AND (
    e.source='webhook' AND e.status='skipped'
    AND e.rule_id IS NULL AND e.rule_activated_at IS NULL
    AND e.message IS NULL AND e.message_id IS NULL
    AND e.attempts=0 AND e.started_at IS NULL AND e.accepted_at IS NULL
    AND e.require_follow=0 AND e.flow_step='reply' AND e.earlier_preview_id IS NULL
    AND e.last_interaction_at IS NULL AND e.follow_verified_at IS NULL
    AND e.follow_prompt_sent_at IS NULL AND e.follow_check_count=0
    AND NOT EXISTS(SELECT 1 FROM attempts a WHERE a.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM public_replies p WHERE p.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM follow_interactions f WHERE f.event_id=e.id)
    AND NOT EXISTS(SELECT 1 FROM dm_requests d WHERE d.event_id=e.id)
) IS NOT TRUE"""


def handle(value):
    if not isinstance(value, str):
        return None
    value = value.strip().removeprefix('@')
    return value.lower() if re.fullmatch(r'[A-Za-z0-9._]{1,30}', value) else None


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9]{1,100}', value))


def config(db):
    row = db.execute('SELECT * FROM demo_config WHERE singleton=1').fetchone()
    return dict(row) if row else None


def reserved(db, media_id):
    return bool(db.execute('SELECT 1 FROM rules WHERE media_id=? AND demo_rule=1', (media_id,)).fetchone())


def cancel(db):
    # These statements deliberately target demo records only. Accepted and
    # uncertain sends retain their history and cannot be represented as unsent.
    db.execute("UPDATE events SET status='skipped',detail=?,next_attempt_at=0 WHERE demo_revision!='' AND status IN ('queued','retry','blocked','waiting','failed')", (BLOCKED,))
    db.execute("UPDATE events SET status='unknown',detail='Demo changed during an unconfirmed send. Check Instagram; it will not be replayed.' WHERE demo_revision!='' AND status='sending'")
    db.execute("UPDATE public_replies SET status='skipped',detail=? WHERE event_id IN (SELECT id FROM events WHERE demo_revision!='') AND status IN ('waiting','not_sent','queued','retry','blocked','failed')", (BLOCKED,))
    db.execute("UPDATE public_replies SET status='unknown',detail='Demo changed during an unconfirmed public send. Check Instagram; it will not be replayed.' WHERE event_id IN (SELECT id FROM events WHERE demo_revision!='') AND status='sending'")
    db.execute("UPDATE demo_receipts SET status='cancelled' WHERE status='pending'")
    db.execute('UPDATE rules SET active=0 WHERE demo_rule=1')


def read(store):
    with store.connect() as db:
        saved = config(db)
        result = {'enabled': False, 'status': 'not_configured', 'username': '', 'media_id': '',
                  'identity_verified': False, 'revision': '', 'message': '', 'link': '',
                  'match_mode': 'keywords', 'keywords': [], 'public_reply_enabled': False,
                  'public_reply_options': [], 'supported': 'new_comment_replies'}
        if saved:
            rule = db.execute('SELECT * FROM rules WHERE id=? AND demo_rule=1', (saved['rule_id'],)).fetchone()
            result.update({key: saved[key] for key in ('username', 'media_id', 'revision', 'status')})
            result.update(enabled=bool(saved['enabled']), identity_verified=bool(saved['sender_id'] and saved['verified_at']))
            if rule:
                result.update({key: rule[key] for key in ('message', 'link', 'match_mode')})
                result.update(keywords=json.loads(rule['keywords']), public_reply_enabled=bool(rule['public_reply_enabled']),
                              public_reply_options=json.loads(rule['public_reply_options']))
        # Scoped identity IDs and raw webhook evidence are never returned to UI.
        result['posts'] = [dict(row) for row in db.execute(f'''SELECT m.id,m.caption,m.kind FROM media m
            WHERE NOT EXISTS(SELECT 1 FROM rules r WHERE r.media_id=m.id AND r.demo_rule=0)
              AND NOT EXISTS(SELECT 1 FROM events e WHERE e.media_id=m.id AND {CAMPAIGN_EVENT})
            ORDER BY published_at DESC''')]
        return result


def save(engine, payload):
    from .engine import validate_rule
    from .public_replies import validate_public_replies
    if not isinstance(payload, dict) or payload.get('enabled') is True:
        raise ValueError('Save the demo settings and verify the account before enabling.')
    username = handle(payload.get('username'))
    if not username:
        raise ValueError('Enter your personal Instagram username privately here.')
    if payload.get('require_follow') or payload.get('dm_share_enabled'):
        raise ValueError(UNSUPPORTED)
    mode, keywords, message, link, _ = validate_rule(payload)
    public, options = validate_public_replies(payload, None)
    media_id = payload.get('media_id')
    if not isinstance(media_id, str) or not media_id:
        raise ValueError('Choose a dedicated post or Reel.')
    now = time.time()
    if not identifier(engine.config.meta_app_id):
        raise ValueError('Configure the Instagram app before verifying a demo identity.')
    with engine.operation_lock, engine.store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        account = db.execute("SELECT * FROM account WHERE singleton=1 AND status='connected'").fetchone()
        if not account or not identifier(account['id']):
            raise ValueError('Connect an Instagram account before configuring a demo.')
        if handle(account['username']) == username:
            raise ValueError('Use a separate personal account for the demo comment.')
        if not db.execute('SELECT 1 FROM media WHERE id=?', (media_id,)).fetchone():
            raise ValueError('Choose a post from this workspace’s connected account.')
        rule = db.execute('SELECT * FROM rules WHERE media_id=?', (media_id,)).fetchone()
        if (rule and not rule['demo_rule']) or db.execute(
                f'SELECT 1 FROM events e WHERE e.media_id=? AND {CAMPAIGN_EVENT}', (media_id,)).fetchone():
            raise ValueError('This post already has campaign activity. Choose an unused post or Reel.')
        cancel(db)
        revision, rule_id = uuid.uuid4().hex, rule['id'] if rule else uuid.uuid4().hex
        db.execute('''INSERT INTO rules(id,media_id,keywords,match_mode,message,link,active,activated_at,updated_at,
                      public_reply_enabled,public_reply_options,demo_rule) VALUES (?,?,?,?,?,?,0,?,?,?,?,1)
            ON CONFLICT(media_id) DO UPDATE SET keywords=excluded.keywords,match_mode=excluded.match_mode,
                message=excluded.message,link=excluded.link,active=0,activated_at=excluded.activated_at,
                updated_at=excluded.updated_at,public_reply_enabled=excluded.public_reply_enabled,
                public_reply_options=excluded.public_reply_options,require_follow=0,dm_share_enabled=0''',
                   (rule_id, media_id, json.dumps(keywords), mode, message, link, now, now, public, json.dumps(options)))
        db.execute('''INSERT INTO demo_config(singleton,revision,account_id,media_id,rule_id,username,verify_after,app_id)
            VALUES(1,?,?,?,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision,app_id=excluded.app_id,
            account_id=excluded.account_id,media_id=excluded.media_id,rule_id=excluded.rule_id,
            username=excluded.username,verify_after=excluded.verify_after,sender_id='',verified_at=NULL,
            enabled=0,activated_at=NULL,status='awaiting_identity' ''',
                   (revision, account['id'], media_id, rule_id, username, now, engine.config.meta_app_id))
    return read(engine.store)


def set_enabled(engine, payload):
    if not isinstance(payload, dict) or type(payload.get('enabled')) is not bool:
        raise ValueError('Choose whether demo mode is enabled.')
    with engine.operation_lock, engine.store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        saved = config(db)
        if not saved or payload.get('revision') != saved['revision']:
            raise ValueError('Demo settings changed. Refresh before continuing.')
        account = db.execute('SELECT id,status FROM account WHERE singleton=1').fetchone()
        if payload['enabled'] and (saved['app_id'] != engine.config.meta_app_id or not saved['sender_id'] or not saved['verified_at'] or saved['status'] != 'verified'
                                   or not account or account['id'] != saved['account_id'] or account['status'] != 'connected'):
            raise ValueError('A verified new comment from that account is required before enabling demo mode.')
        cancel(db)
        now, revision = time.time(), uuid.uuid4().hex
        db.execute('UPDATE demo_config SET enabled=?,revision=?,activated_at=?,status=? WHERE singleton=1',
                   (payload['enabled'], revision, now if payload['enabled'] else None,
                    'enabled' if payload['enabled'] else ('verified' if saved['sender_id'] else 'awaiting_identity')))
        db.execute('UPDATE rules SET active=?,activated_at=?,updated_at=? WHERE id=? AND demo_rule=1',
                   (payload['enabled'], now, now, saved['rule_id']))
    return read(engine.store)


def receive(db, account_id, value, *, signature_verified=False, app_id=None):
    """Return True when this reserved post consumes the webhook, even if denied."""
    media, sender = value.get('media'), value.get('from')
    if not isinstance(media, dict) or not reserved(db, media.get('id')):
        return False
    saved = config(db)
    if not saved or media.get('id') != saved['media_id'] or account_id != saved['account_id']:
        return True
    if not signature_verified or app_id != saved['app_id'] or not isinstance(sender, dict):
        return True
    sid, cid, username = sender.get('id'), value.get('id'), handle(sender.get('username'))
    if (not identifier(sid) or not identifier(cid) or sid == account_id or username != saved['username']
            or value.get('parent_id') or any(media.get(k) for k in ('ad_id', 'original_media_id'))):
        return True
    if saved['sender_id'] and sid != saved['sender_id']:
        invalidate(db, 'identity_ambiguous')
        return True
    if saved['status'] not in ('awaiting_identity', 'verified', 'enabled'):
        return True
    db.execute('''INSERT OR IGNORE INTO demo_receipts(account_id,comment_id,media_id,sender_id,username,
                   revision,received_at,purpose) VALUES(?,?,?,?,?,?,?,?)''',
               (account_id, cid, saved['media_id'], sid, username, saved['revision'], time.time(),
                'reply' if saved['enabled'] else 'verify'))
    return True


def invalidate(db, reason):
    cancel(db)
    db.execute("UPDATE demo_config SET enabled=0,revision=?,sender_id='',verified_at=NULL,status=? WHERE singleton=1",
               (uuid.uuid4().hex, reason))


def verified_comment(data, receipt, after):
    from .engine import timestamp
    if not isinstance(data, dict):
        return None
    sender, media = data.get('from'), data.get('media')
    if not isinstance(sender, dict) or not isinstance(media, dict):
        return None
    when = timestamp(data.get('timestamp'), 0)
    if (data.get('id') != receipt['comment_id'] or sender.get('id') != receipt['sender_id']
            or handle(sender.get('username')) != receipt['username'] or media.get('id') != receipt['media_id']
            or not math.isfinite(when) or not after < when <= receipt['received_at']
            or not isinstance(data.get('text'), str) or data.get('parent_id')
            or any(media.get(k) for k in ('ad_id', 'original_media_id'))):
        return None
    return when, data['text']


def process_receipt(engine):
    from .engine import matches
    from .public_replies import enqueue
    with engine.operation_lock:
        if engine.cooling_down('comments'):
            return False
        with engine.store.connect() as db:
            saved = config(db)
            if not saved or saved['app_id'] != engine.config.meta_app_id:
                return False
            row = db.execute("SELECT * FROM demo_receipts WHERE revision=? AND status='pending' ORDER BY received_at LIMIT 1", (saved['revision'],)).fetchone()
            account = db.execute("SELECT * FROM account WHERE singleton=1 AND status='connected'",).fetchone()
            if not row or not account or account['id'] != saved['account_id']:
                return False
            receipt = dict(row)
        # No sends occur here. Missing fields or API support leave the receipt held.
        try:
            details = engine.meta.demo_comment(receipt['comment_id'], engine.meta.decrypt(account['token']))
            checked = verified_comment(details, receipt, saved['activated_at'] if receipt['purpose'] == 'reply' else saved['verify_after'])
        except Exception:
            checked = None
        with engine.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = config(db)
            if not current or current['revision'] != receipt['revision']:
                return True
            connected = db.execute('SELECT id,status FROM account WHERE singleton=1').fetchone()
            if (current['app_id'] != engine.config.meta_app_id or not connected
                    or connected['id'] != current['account_id'] or connected['status'] != 'connected'):
                invalidate(db, 'connection_changed')
                return True
            if not checked:
                db.execute("UPDATE demo_receipts SET status='identity_unverified' WHERE account_id=? AND comment_id=?", (receipt['account_id'], receipt['comment_id']))
                return True
            when, text = checked
            if current['sender_id'] and current['sender_id'] != receipt['sender_id']:
                invalidate(db, 'identity_ambiguous')
                return True
            if receipt['purpose'] == 'verify':
                db.execute("UPDATE demo_config SET sender_id=?,verified_at=?,status='verified' WHERE singleton=1 AND enabled=0",
                           (receipt['sender_id'], time.time()))
                db.execute("UPDATE demo_receipts SET status='verified',actual_time=? WHERE account_id=? AND comment_id=?",
                           (when, receipt['account_id'], receipt['comment_id']))
                return True
            rule = db.execute('SELECT * FROM rules WHERE id=?', (current['rule_id'],)).fetchone()
            if (not current['enabled'] or current['sender_id'] != receipt['sender_id'] or not rule
                    or not rule['active'] or not rule['demo_rule'] or rule['require_follow'] or rule['dm_share_enabled']
                    or (rule['match_mode'] == 'keywords' and not matches(text, json.loads(rule['keywords'])))
                    or db.execute('SELECT 1 FROM events WHERE account_id=? AND comment_id=?', (receipt['account_id'], receipt['comment_id'])).fetchone()
                    or db.execute("SELECT 1 FROM events WHERE account_id=? AND media_id=? AND sender_id=? AND (status IN ('queued','retry','sending','blocked','unknown','accepted','resolved','waiting') OR (require_follow=1 AND flow_step!='opening'))", (receipt['account_id'], receipt['media_id'], receipt['sender_id'])).fetchone()):
                db.execute("UPDATE demo_receipts SET status='ineligible' WHERE account_id=? AND comment_id=?", (receipt['account_id'], receipt['comment_id']))
                return True
            event_id, now = uuid.uuid4().hex, time.time()
            db.execute('''INSERT INTO events(id,account_id,comment_id,media_id,sender_id,username,comment,
                created_at,received_at,rule_id,rule_activated_at,message,status,detail,source,next_attempt_at,demo_revision)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued','Verified demo comment. Waiting to send.','demo_webhook',?,?)''',
                       (event_id, receipt['account_id'], receipt['comment_id'], receipt['media_id'], receipt['sender_id'],
                        receipt['username'], text[:4000], when, receipt['received_at'], rule['id'], rule['activated_at'],
                        rule['message'] + ('\n\n' + rule['link'] if rule['link'] else ''), now, current['revision']))
            db.execute("UPDATE demo_receipts SET status='enqueued',actual_time=?,comment=?,event_id=? WHERE account_id=? AND comment_id=?",
                       (when, text[:4000], event_id, receipt['account_id'], receipt['comment_id']))
            if rule['public_reply_enabled']:
                enqueue(db, event_id, json.loads(rule['public_reply_options']), now)
        engine.wake.set()
        return True


def allowed(db, event, channel='private', app_id=None):
    event = dict(event)
    rule = db.execute('SELECT * FROM rules WHERE id=?', (event.get('rule_id'),)).fetchone()
    is_demo = event.get('demo_revision') or (rule and rule['demo_rule']) or reserved(db, event.get('media_id'))
    if not is_demo:
        return True
    saved = config(db)
    account = db.execute('SELECT id,status FROM account WHERE singleton=1').fetchone()
    if (not saved or not saved['enabled'] or not saved['sender_id'] or not saved['verified_at']
            or not account or account['status'] != 'connected' or account['id'] != saved['account_id']
            or (app_id is not None and saved['app_id'] != app_id)
            or channel not in ('private', 'public') or event.get('source') != 'demo_webhook'
            or event.get('require_follow') or event.get('flow_step') != 'reply' or not rule
            or not rule['demo_rule'] or not rule['active'] or rule['require_follow'] or rule['dm_share_enabled']):
        return False
    proof = db.execute("SELECT * FROM demo_receipts WHERE event_id=? AND status='enqueued'", (event.get('id'),)).fetchone()
    return bool(proof and event.get('demo_revision') == saved['revision'] == proof['revision']
                and event.get('account_id') == saved['account_id'] == proof['account_id']
                and event.get('media_id') == saved['media_id'] == proof['media_id']
                and event.get('sender_id') == saved['sender_id'] == proof['sender_id']
                and event.get('comment_id') == proof['comment_id']
                and handle(event.get('username')) == saved['username'] == proof['username']
                and event.get('rule_id') == saved['rule_id']
                and event.get('rule_activated_at') == saved['activated_at'] == rule['activated_at']
                and event.get('created_at') == proof['actual_time'] > saved['activated_at']
                and event.get('received_at') >= saved['activated_at'])


def enforce(engine, event_id, channel='private', token=None, fresh_identity=False):
    with engine.store.connect() as db:
        row = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
        if not row:
            return False
        event = dict(row)
        ok = allowed(db, event, channel, app_id=engine.config.meta_app_id)
        is_demo = bool(event['demo_revision'] or reserved(db, event['media_id']))
        saved = config(db) if is_demo else None
        if is_demo and (not saved or saved['app_id'] != engine.config.meta_app_id):
            ok = False
    if ok and is_demo and fresh_identity:
        try:
            value = engine.meta.demo_comment(event['comment_id'], token)
            verified = verified_comment(value, event, saved['activated_at'])
            from .engine import matches
            rule = engine.store.one('SELECT * FROM rules WHERE id=?', (event['rule_id'],))
            ok = bool(verified and verified[0] == event['created_at'] and rule
                      and (rule['match_mode'] != 'keywords' or matches(verified[1], json.loads(rule['keywords']))))
        except Exception:
            ok = False
    # Recheck the revision after the lookup, even when a test or another caller
    # changed configuration reentrantly while the operation lock was held.
    with engine.store.connect() as db:
        ok = ok and allowed(db, event, channel, app_id=engine.config.meta_app_id)
        if not ok:
            if channel != 'public':
                db.execute("UPDATE events SET status='skipped',detail=? WHERE id=? AND status IN ('queued','retry','sending','blocked','waiting','failed')", (BLOCKED, event_id))
            db.execute("UPDATE public_replies SET status='skipped',detail=? WHERE event_id=? AND status IN ('waiting','not_sent','queued','retry','sending','blocked','failed')", (BLOCKED, event_id))
    return ok
