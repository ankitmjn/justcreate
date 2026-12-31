"""Public acknowledgements, selected once and sent after the opening DM."""
import json
import re
import secrets
import time

from . import rate_limits, demo_mode
from .meta import MetaError
from .comment_delivery import sync_public_replies

MAX_OPTIONS, MAX_LENGTH = 10, 500


def validate_public_replies(payload, existing):
    enabled = payload.get('public_reply_enabled', bool(existing and existing['public_reply_enabled']))
    options = payload.get('public_reply_options', json.loads(existing['public_reply_options']) if existing else [])
    if type(enabled) is not bool:
        raise ValueError('Choose whether to reply publicly to comments.')
    if not isinstance(options, list) or len(options) > MAX_OPTIONS:
        raise ValueError('Use up to 10 public reply options.')
    clean = []
    for option in options:
        if not isinstance(option, str) or not option.strip():
            raise ValueError('Write something in each public reply option or remove it.')
        option = option.strip()
        try:
            length = len(option.encode('utf-16-le')) // 2
        except UnicodeEncodeError:
            raise ValueError('A public reply contains an unsupported character.') from None
        if length > MAX_LENGTH or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', option):
            raise ValueError('Keep each public reply within 500 characters, without unsupported characters.')
        clean.append(option)
    if len({option.casefold() for option in clean}) != len(clean):
        raise ValueError('Make each public reply option different.')
    if enabled and len(clean) < 2:
        raise ValueError('Add at least two different public replies so we can vary the wording.')
    return enabled, clean


def enqueue(db, event_id, options, now):
    event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
    if event and not demo_mode.allowed(db, event, 'public'):
        return
    db.execute('''INSERT INTO public_replies(event_id,text,status,detail,next_attempt_at)
        VALUES (?,?,'waiting','Waiting for Instagram to accept the opening DM.',?)''',
               (event_id, secrets.choice(options), now))


def finish(store, event_id, status, detail, **fields):
    columns = ['status=?', 'detail=?'] + [key + '=?' for key in fields]
    with store.connect() as db:
        if status in ('queued', 'retry'):
            event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
            if event and not demo_mode.allowed(db, event, 'public'):
                current = db.execute('SELECT status FROM public_replies WHERE event_id=?', (event_id,)).fetchone()
                if current and current['status'] in ('accepted', 'resolved', 'unknown'):
                    return
                status, detail = 'skipped', demo_mode.BLOCKED
        db.execute('UPDATE public_replies SET ' + ','.join(columns) + ' WHERE event_id=?',
                   (status, detail, *fields.values(), event_id))


def cancel_for_rule(db, rule_id, include_invites=True):
    db.execute("""UPDATE public_replies SET status='skipped',detail='Public replies were paused or turned off.'
        WHERE event_id IN (SELECT id FROM events WHERE rule_id=? AND (? OR source!='older_invite'))
          AND status IN ('waiting','not_sent','queued','retry','blocked')""", (rule_id, include_invites))


def process_one(engine):
    # Caller holds the same operation lock used by DMs and disconnect.
    store, meta, now = engine.store, engine.meta, time.time()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("""UPDATE public_replies SET status='unknown',
            detail='The worker stopped before confirming this public reply. Check the post before closing it.'
            WHERE status='sending' AND started_at<?""", (now - 120,))
        sync_public_replies(db)
        # Dependency cleanup is local and must also work during provider pauses.
        if engine.cooling_down('public replies'):
            return False
        account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
        if not account or account['status'] != 'connected':
            return False
        row = db.execute('''SELECT p.*,e.account_id,e.comment_id,e.rule_id,e.rule_activated_at,e.created_at,e.source,e.earlier_preview_id,e.media_id,e.message_id,e.status AS event_status
            FROM public_replies p JOIN events e ON e.id=p.event_id
            WHERE p.status IN ('queued','retry') AND p.next_attempt_at<=? ORDER BY e.received_at LIMIT 1''', (now,)).fetchone()
        if not row:
            return False
        task, account = dict(row), dict(account)
        event = db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone()
        if not event or not demo_mode.allowed(db, event, 'public', app_id=engine.config.meta_app_id):
            db.execute("UPDATE public_replies SET status='skipped',detail=? WHERE event_id=?", (demo_mode.BLOCKED, task['event_id']))
            return True
        if task['source'] != 'older_invite' and not task['message_id']:
            db.execute("UPDATE public_replies SET status='waiting',detail='Waiting for Instagram to accept the opening DM.' WHERE event_id=?", (task['event_id'],))
            return False
        rule = db.execute('SELECT * FROM rules WHERE id=?', (task['rule_id'],)).fetchone()
        invite = task['source'] == 'older_invite'
        from .earlier import authorized
        invite_ok = bool(invite and rule and authorized(db, task, rule) and task['event_status'] == 'waiting')
        if (not rule or not rule['active'] or (invite and not invite_ok) or (not invite and not rule['public_reply_enabled'])
                or rule['activated_at'] != task['rule_activated_at'] or task['account_id'] != account['id']
                or (not invite and task['created_at'] < now - 7 * 86400)):
            db.execute("UPDATE public_replies SET status='skipped',detail='This comment is no longer eligible for a public reply.' WHERE event_id=?", (task['event_id'],))
            return True
        if invite and engine.config.live:
            # Bulk invitations and earlier private replies share one persisted budget.
            ready = rate_limits.bulk_ready_at(store,now)
            if now < ready:
                db.execute('UPDATE public_replies SET next_attempt_at=? WHERE event_id=?', (ready,task['event_id']))
                return False
            for key in ('last_older_invitation_at','last_bulk_send_at'):
                db.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(now)))
        recent = db.execute('SELECT COUNT(*) AS n,MIN(attempted_at) AS first FROM attempts WHERE account_id=? AND attempted_at>?', (account['id'], now - 3600)).fetchone()
        if recent['n'] >= engine.config.hourly_limit:
            db.execute("UPDATE public_replies SET status='retry',detail='Sending allowance reached. Waiting safely.',next_attempt_at=? WHERE event_id=?", (recent['first'] + 3601, task['event_id']))
            return False
        db.execute("UPDATE public_replies SET status='sending',started_at=?,attempts=attempts+1,detail='Posting your public reply.' WHERE event_id=?", (now, task['event_id']))
        db.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES (?,?,?)', (task['event_id'], account['id'], now))
    try:
        if engine.config.live:
            if account.get('expires_at') and account['expires_at'] <= now:
                raise MetaError('Instagram access expired. Reconnect your account.', 'blocked')
            token = meta.decrypt(account['token'])
            if not demo_mode.enforce(engine, task['event_id'], 'public', token=token, fresh_identity=True):
                return True
            current = store.one('SELECT active,activated_at,public_reply_enabled FROM rules WHERE id=?', (task['rule_id'],))
            if not current or not current['active'] or (not invite and not current['public_reply_enabled']) or current['activated_at'] != task['rule_activated_at']:
                finish(store, task['event_id'], 'skipped', 'Public replies were paused or turned off.')
                return True
            immediate = task['source'] == 'webhook' and task['attempts'] == 0
            reply_id = meta.reply_to_comment(task['comment_id'], task['text'], token, immediate=immediate)
            detail = 'Instagram accepted this public reply.'
        else:
            reply_id, detail = 'sandbox-public-' + task['event_id'], 'Sandbox public reply completed. Nothing was posted to Instagram.'
        finish(store, task['event_id'], 'accepted', detail, reply_id=reply_id, accepted_at=time.time())
        if invite:
            engine.finish(task['event_id'], 'waiting', 'Invitation posted. Waiting for this person to DM LINKS.' if engine.config.live else 'Sandbox invitation posted. Simulate their DM of LINKS below.')
    except MetaError as exc:
        if exc.kind == 'skipped':
            finish(store, task['event_id'], 'skipped', str(exc))
            if invite:
                engine.finish(task['event_id'], 'skipped', str(exc))
        elif exc.rate_limited:
            finish(store, task['event_id'], 'retry', str(exc), next_attempt_at=engine.defer_limit(exc), attempts=task['attempts'])
        elif exc.kind == 'retry' and task['attempts'] + 1 < 6:
            finish(store, task['event_id'], 'retry', str(exc), next_attempt_at=time.time() + max(exc.retry_after, min(900, 15 * 2 ** (task['attempts'] + 1))))
        elif exc.kind == 'unknown':
            finish(store, task['event_id'], 'unknown', 'Instagram did not confirm the public reply. Check the post before closing it. We will not repost automatically.')
        else:
            finish(store, task['event_id'], 'failed' if exc.kind == 'retry' else exc.kind,
                   'Public reply retries were exhausted. Last error: ' + str(exc) if exc.kind == 'retry' else str(exc))
        # A comment permission failure must not stop a working DM flow.
    except Exception:
        finish(store, task['event_id'], 'unknown', 'The public reply result could not be confirmed. Check the post before closing it.')
    return True
