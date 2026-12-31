"""Explicit public invitations, followed by a response to the invited person's fresh DM."""
import hashlib
import math
import re
import time

from .meta import MetaError

DEFAULT_TEXT = 'Sorry I missed this! DM me LINKS and I’ll send you the details 💌'
CLARIFY = 'Which post did you mean? Please send LINKS followed by the Instagram post link (use Copy link on the post).'
WINDOW = 86400


def validate_text(text):
    from .engine import matches
    from .public_replies import validate_public_replies
    _, clean = validate_public_replies({'public_reply_enabled': False, 'public_reply_options': [text]}, None)
    if not matches(clean[0], ['links']):
        raise ValueError('Include LINKS in the invitation so people know what to DM.')
    return clean[0]


def eligible(db, event, account_id):
    from .earlier import authorized
    from .demo_mode import allowed
    if not allowed(db, event, 'older_invite'):
        return False
    rule = db.execute('SELECT * FROM rules WHERE id=?', (event['rule_id'],)).fetchone()
    return bool(event['account_id'] == account_id and rule and rule['active']
                and event['source'] == 'older_invite' and authorized(db, event, rule)
                and event['status'] not in ('skipped', 'accepted', 'resolved', 'unknown'))


def receive(store, account_id, item):
    from .engine import matches
    if not isinstance(item, dict):
        return False
    sender, recipient, message = item.get('sender'), item.get('recipient'), item.get('message')
    if not all(isinstance(value, dict) for value in (sender, recipient, message)):
        return False
    person = sender.get('id')
    if not isinstance(person, str) or not person or person == account_id or recipient.get('id') != account_id:
        return False
    if any(message.get(key) for key in ('is_echo', 'is_deleted', 'is_self', 'is_unsupported', 'quick_reply')) or item.get('postback'):
        return False
    mid, text, stamp = message.get('mid'), message.get('text'), item.get('timestamp')
    if not isinstance(mid, str) or not 0 < len(mid) <= 2000 or not isinstance(text, str) or len(text) > 4000:
        return False
    if not matches(text, ['links']) or type(stamp) not in (int, float) or not math.isfinite(stamp):
        return False
    happened = stamp / 1000 if stamp > 1e11 else stamp
    now = time.time()
    if not now - WINDOW < happened <= now + 60:
        return False
    receipt = hashlib.sha256((account_id + ':' + person + ':' + mid).encode()).hexdigest()
    with store.connect() as db:
        account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
        if not account or account['id'] != account_id or account['status'] != 'connected':
            return False
        # Accept an inbound webhook racing the public API response, but never one before posting began.
        events = db.execute('''SELECT e.*,p.started_at AS invitation_at FROM events e
            JOIN public_replies p ON p.event_id=e.id WHERE e.account_id=? AND e.sender_id=?
            AND e.source='older_invite' AND e.status IN ('waiting','queued','retry','sending','failed','blocked')
            AND p.status IN ('accepted','sending')''', (account_id, person)).fetchall()
        if not any(e['invitation_at'] and happened >= e['invitation_at'] - 1 and eligible(db, e, account_id) for e in events):
            return False
        return db.execute('''INSERT OR IGNORE INTO dm_requests(id,account_id,sender_id,happened_at,text,next_attempt_at)
            VALUES (?,?,?,?,?,?)''', (receipt, account_id, person, min(happened, now), text, now)).rowcount > 0


def post_codes(text):
    # Only Instagram post URLs disambiguate details, never arbitrary numbers or captions.
    return set(re.findall(r'https?://(?:www\.)?instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?=[/?#\s]|$)', text, re.I))


def finish(engine, task, status, detail, **fields):
    with engine.store.connect() as db:
        columns = ['status=?', 'detail=?'] + [key + '=?' for key in fields]
        db.execute('UPDATE dm_requests SET ' + ','.join(columns) + ' WHERE id=?',
                   (status, detail, *fields.values(), task['id']))
        if not task.get('event_id') and status == 'accepted':
            db.execute("""UPDATE events SET detail=? WHERE account_id=? AND sender_id=?
                AND source='older_invite' AND status='waiting'""", (detail, task['account_id'], task['sender_id']))
        if task.get('event_id'):
            if status == 'accepted':
                db.execute("""UPDATE events SET status='accepted',detail=?,flow_step='complete',
                    message_id=?,accepted_at=? WHERE id=?""", (detail, fields['message_id'], time.time(), task['event_id']))
            else:
                event_status = 'waiting' if status == 'expired' else status
                db.execute('UPDATE events SET status=?,detail=? WHERE id=? AND status NOT IN (\'skipped\',\'resolved\')',
                           (event_status, detail, task['event_id']))


def process_one(engine):
    if engine.cooling_down():
        return False
    store, now = engine.store, time.time()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        abandoned = db.execute("SELECT * FROM dm_requests WHERE status='sending' AND started_at<?", (now - 120,)).fetchall()
        for request in abandoned:
            db.execute("UPDATE dm_requests SET status='unknown',detail='Unconfirmed send. Check the conversation.' WHERE id=?", (request['id'],))
            if request['event_id']:
                db.execute("UPDATE events SET status='unknown',detail='Unconfirmed details message. Check the conversation.' WHERE id=? AND status NOT IN ('accepted','resolved','skipped')", (request['event_id'],))
        account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
        if not account or account['status'] != 'connected':
            return False
        row = db.execute("SELECT * FROM dm_requests WHERE status IN ('queued','retry') AND next_attempt_at<=? ORDER BY happened_at,id LIMIT 1", (now,)).fetchone()
        if not row:
            return False
        task, account = dict(row), dict(account)
        if task['account_id'] != account['id']:
            db.execute("UPDATE dm_requests SET status='skipped',detail='Account changed.' WHERE id=?", (task['id'],))
            return True
        if task['happened_at'] <= now - WINDOW:
            db.execute("UPDATE dm_requests SET status='expired',detail='A fresh DM is needed.' WHERE id=?", (task['id'],))
            if task['event_id']:
                db.execute("UPDATE events SET status='waiting',detail='The response window closed. Waiting for a fresh DM of LINKS.' WHERE id=? AND status IN ('queued','retry','blocked','failed')", (task['event_id'],))
            return True
        events = db.execute('''SELECT e.*,p.started_at AS invitation_at,p.status AS invitation_status,m.permalink
            FROM events e JOIN public_replies p ON p.event_id=e.id LEFT JOIN media m ON m.id=e.media_id
            WHERE e.account_id=? AND e.sender_id=? AND e.source='older_invite' ''', (account['id'], task['sender_id'])).fetchall()
        pending = [dict(e) for e in events if eligible(db, e, account['id'])
                   and e['invitation_status'] == 'accepted' and e['invitation_at'] <= task['happened_at'] + 1]
        if task['event_id']:
            chosen = next((e for e in pending if e['id'] == task['event_id']), None)
            if not chosen:
                db.execute("UPDATE dm_requests SET status='skipped',detail='Automation or invitation is no longer active.' WHERE id=?", (task['id'],))
                return True
        elif task['response'] is None:
            # Hold a later DM until the earlier one finishes, so it cannot double send the same details.
            busy = db.execute("SELECT 1 FROM dm_requests WHERE account_id=? AND sender_id=? AND id!=? AND status IN ('retry','sending') LIMIT 1", (account['id'], task['sender_id'], task['id'])).fetchone()
            if busy or any(e['invitation_status'] == 'sending' for e in events):
                db.execute('UPDATE dm_requests SET next_attempt_at=? WHERE id=?', (now + 5, task['id']))
                return False
            if not pending:
                db.execute("UPDATE dm_requests SET status='skipped',detail='No pending invitation.' WHERE id=?", (task['id'],))
                return True
            codes = post_codes(task['text'])
            matched = [e for e in pending if codes & post_codes(e['permalink'] or '')] if codes else pending
            chosen = matched[0] if len(matched) == 1 else None
            # Even one pending post must not override a different post explicitly named in their DM.
            task['event_id'] = chosen['id'] if chosen else None
            task['response'] = chosen['message'] if chosen else CLARIFY
            db.execute('UPDATE dm_requests SET event_id=?,response=? WHERE id=?', (task['event_id'], task['response'], task['id']))
        else:
            # A clarification retry must still have at least one eligible invitation.
            if not pending:
                db.execute("UPDATE dm_requests SET status='skipped',detail='No pending invitation.' WHERE id=?", (task['id'],))
                return True
        recent = db.execute('SELECT COUNT(*) n,MIN(attempted_at) first FROM attempts WHERE account_id=? AND attempted_at>?', (account['id'], now - 3600)).fetchone()
        if recent['n'] >= engine.config.hourly_limit:
            db.execute('UPDATE dm_requests SET next_attempt_at=? WHERE id=?', (recent['first'] + 3601, task['id']))
            return False
        db.execute("UPDATE dm_requests SET status='sending',started_at=?,attempts=attempts+1 WHERE id=?", (now, task['id']))
        if task['event_id']:
            db.execute("UPDATE events SET status='sending',started_at=?,attempts=attempts+1,last_interaction_at=?,detail='Sending the requested details.' WHERE id=?", (now, task['happened_at'], task['event_id']))
        db.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES (?,?,?)', (task['event_id'] or 'dm:' + task['id'], account['id'], now))
    try:
        if engine.config.live:
            if account.get('expires_at') and account['expires_at'] <= time.time():
                raise MetaError('Instagram access expired. Reconnect your account.', 'blocked')
            token = engine.meta.decrypt(account['token'])
            # Pausing is serialized by operation_lock, and time is checked again before the API call.
            if time.time() >= task['happened_at'] + WINDOW:
                finish(engine, task, 'expired', 'The response window closed. Waiting for a fresh DM of LINKS.')
                return True
            mid = engine.meta.send_message(account['id'], {'id': task['sender_id']}, {'text': task['response']}, token)
            detail = 'Instagram accepted the requested details. No follow check was required.' if task['event_id'] else 'Asked which post they meant. Waiting for LINKS and the post link.'
        else:
            mid, detail = 'sandbox-dm-' + task['id'], 'Sandbox details sent immediately. No follow check or real Instagram message.' if task['event_id'] else 'Sandbox clarification sent. Waiting for LINKS and the post link.'
        finish(engine, task, 'accepted', detail, message_id=mid)
    except MetaError as exc:
        if exc.rate_limited:
            finish(engine, task, 'retry', str(exc), next_attempt_at=engine.defer_limit(exc), attempts=task['attempts'])
            if task['event_id']:
                store.execute('UPDATE events SET attempts=MAX(0,attempts-1) WHERE id=?', (task['event_id'],))
        elif exc.kind == 'retry' and task['attempts'] + 1 < 6:
            finish(engine, task, 'retry', str(exc), next_attempt_at=time.time() + max(exc.retry_after, min(900, 15 * 2 ** (task['attempts'] + 1))))
        elif exc.kind == 'unknown':
            finish(engine, task, 'unknown', 'Instagram did not confirm the details message. Check the conversation. It will not be resent automatically.')
        else:
            finish(engine, task, 'failed' if exc.kind == 'retry' else exc.kind, str(exc) + ' A fresh DM of LINKS is needed to try again.')
            if exc.kind == 'blocked':
                store.execute("UPDATE account SET status='needs_attention',detail=? WHERE singleton=1", (str(exc),))
    except Exception:
        finish(engine, task, 'unknown', 'The DM result could not be confirmed. Check the conversation before resolving it.')
    return True
