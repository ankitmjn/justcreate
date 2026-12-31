"""Preview earlier comments, then explicitly queue the reviewed recipients once."""
import hashlib
import json
import math
import threading
import time
import uuid

from .follow_copy import saved_copy
from .meta import MetaError
from . import public_replies, older_invites

WINDOW = 7 * 86400
PREVIEW_LIFETIME = 15 * 60
MAX_PAGES = 10
MAX_COMMENTS = 1000
MAX_WEBHOOK_LOOKUPS = 10


def version(rule):
    return hashlib.sha256(json.dumps(dict(rule), sort_keys=True).encode()).hexdigest()


def authorized(db, event, rule):
    """A persisted confirmation permits an earlier creation time, never a new rule generation."""
    if dict(rule).get('demo_rule') or dict(event).get('demo_revision'):
        return False
    preview = db.execute('SELECT * FROM earlier_previews WHERE id=?', (event['earlier_preview_id'],)).fetchone()
    return bool(preview and preview['confirmed_at'] is not None
                and preview['action'] == ('invite' if event['source'] == 'older_invite' else 'private_reply')
                and preview['account_id'] == event['account_id']
                and preview['media_id'] == event['media_id']
                and preview['rule_id'] == rule['id']
                and event['rule_activated_at'] == rule['activated_at'])


def normalize_comment(item):
    from .engine import timestamp
    item = item if isinstance(item, dict) else {}
    sender = item.get('from') if isinstance(item.get('from'), dict) else {}
    def identifier(value):
        return value if isinstance(value, str) and 0 < len(value) <= 128 else ''
    try:
        created = timestamp(item.get('timestamp'), 0)
        if not math.isfinite(created):
            created = 0
    except (ValueError, TypeError, OverflowError):
        created = 0
    return {'id': identifier(item.get('id')), 'sender_id': identifier(sender.get('id')),
            'username': str(sender.get('username') or 'Instagram user')[:100],
            'text': item['text'][:4000] if isinstance(item.get('text'), str) else '',
            'created_at': created}


def reusable(db, event):
    if not event:
        return True
    if (event['status'] != 'skipped' or event['attempts'] or event['started_at']
            or event['message_id'] or event['accepted_at']):
        return False
    if db.execute('SELECT 1 FROM attempts WHERE event_id=?', (event['id'],)).fetchone():
        return False
    if db.execute('SELECT 1 FROM follow_interactions WHERE event_id=?', (event['id'],)).fetchone():
        return False
    public = db.execute('SELECT * FROM public_replies WHERE event_id=?', (event['id'],)).fetchone()
    return not public or (public['status'] in ('waiting', 'skipped') and not public['attempts']
                          and not public['started_at'] and not public['reply_id'])


def candidates(db, preview, rule, now):
    from .engine import matches
    custom_keywords = preview['filter_keywords']
    keywords = json.loads(custom_keywords if custom_keywords is not None else rule['keywords'])
    keyword_mode = custom_keywords is not None or rule['match_mode'] == 'keywords'
    counts = dict.fromkeys(('eligible', 'already_handled', 'repeated_person', 'outside_window',
                           'no_match', 'own_comment', 'unavailable', 'newer_comment'), 0)
    people, seen = [], set()
    comments = sorted(json.loads(preview['comments']), key=lambda c: (-c['created_at'], c['id']))
    for comment in comments:
        reason = None
        if not comment['id'] or not comment['sender_id'] or not comment['created_at']:
            reason = 'unavailable'
        elif comment['sender_id'] == preview['account_id']:
            reason = 'own_comment'
        elif ((preview['action'] == 'private_reply' and comment['created_at'] <= now - WINDOW)
              or (preview['action'] == 'invite' and comment['created_at'] > preview['created_at'] - WINDOW)):
            reason = 'outside_window'
        elif comment['created_at'] > preview['created_at']:
            reason = 'newer_comment'
        elif keyword_mode and not matches(comment['text'], keywords):
            reason = 'no_match'
        else:
            existing = db.execute('SELECT * FROM events WHERE account_id=? AND comment_id=?',
                                  (preview['account_id'], comment['id'])).fetchone()
            prior = db.execute('''SELECT e.id FROM events e WHERE account_id=? AND media_id=? AND sender_id=?
                AND (status IN ('queued','retry','sending','blocked','unknown','accepted','resolved','waiting')
                OR message_id IS NOT NULL OR accepted_at IS NOT NULL OR started_at IS NOT NULL OR attempts>0
                OR (require_follow=1 AND flow_step!='opening')
                OR EXISTS (SELECT 1 FROM attempts a WHERE a.event_id=e.id)) LIMIT 1''',
                               (preview['account_id'], preview['media_id'], comment['sender_id'])).fetchone()
            if prior or not reusable(db, existing):
                reason = 'already_handled'
            elif comment['sender_id'] in seen:
                reason = 'repeated_person'
        if reason:
            counts[reason] += 1
        else:
            counts['eligible'] += 1
            seen.add(comment['sender_id'])
            people.append(comment)
    return people, counts


class EarlierComments:
    def __init__(self, engine):
        self.engine = engine
        self.store, self.config, self.meta = engine.store, engine.config, engine.meta
        self.scan_lock = threading.Lock()

    def recover_webhook_comments(self, preview, account, comments):
        """Verify missed recent comments individually before adding them to a preview."""
        known = {item['id'] for item in comments}
        with self.store.connect() as db:
            rows = db.execute('''SELECT * FROM events WHERE account_id=? AND media_id=?
                AND source='webhook' AND status='skipped' AND created_at>? AND received_at<=?
                ORDER BY received_at DESC LIMIT ?''',
                (account['id'], preview['media_id'], preview['created_at'] - WINDOW,
                 preview['created_at'], MAX_COMMENTS + 1)).fetchall()
            missing = [dict(row) for row in rows if row['comment_id'] not in known
                       and row['sender_id'] != account['id'] and reusable(db, row)]
        limited = len(rows) > MAX_COMMENTS or len(missing) > MAX_WEBHOOK_LOOKUPS
        token = self.meta.decrypt(account['token'])
        for row in missing[:MAX_WEBHOOK_LOOKUPS]:
            if len(comments) >= MAX_COMMENTS:
                return True
            try:
                raw = self.meta.comment_details(row['comment_id'], token)
            except MetaError as exc:
                if exc.provider_code == 100 and exc.provider_subcode == 33:
                    limited = True
                    continue
                raise
            item = normalize_comment(raw)
            media = raw.get('media') if isinstance(raw, dict) else None
            if (item['id'] != row['comment_id'] or item['sender_id'] != row['sender_id']
                    or not isinstance(media, dict) or media.get('id') != preview['media_id']
                    or not item['created_at']):
                limited = True
                continue
            item['recovered_from_webhook'] = True
            comments.append(item)
        return limited

    def current(self, db, preview):
        if not preview or preview['expires_at'] <= time.time():
            raise ValueError('This preview expired. Check earlier comments again.')
        account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
        rule = db.execute('SELECT * FROM rules WHERE id=?', (preview['rule_id'],)).fetchone()
        if rule and rule['demo_rule']:
            raise ValueError('Demo mode does not allow earlier comment recovery.')
        if not account or account['id'] != preview['account_id'] or account['status'] != 'connected':
            raise ValueError('Reconnect Instagram, then check earlier comments again.')
        if not rule or not rule['active'] or version(rule) != preview['rule_version']:
            raise ValueError('The automation changed or was paused. Check earlier comments again.')
        return dict(account), dict(rule)

    def start(self, rule_id):
        now, preview_id = time.time(), uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
            rule = db.execute('SELECT * FROM rules WHERE id=?', (rule_id,)).fetchone()
            if rule and rule['demo_rule']:
                raise ValueError('Demo mode only accepts new verified comments. Earlier comments are blocked.')
            if not account or account['status'] != 'connected':
                raise ValueError('Connect Instagram before checking earlier comments.')
            if not rule or not rule['active']:
                raise ValueError('Save and activate this automation before checking earlier comments.')
            db.execute('DELETE FROM earlier_previews WHERE confirmed_at IS NULL AND (expires_at<? OR rule_id=?)', (now, rule_id))
            db.execute('''INSERT INTO earlier_previews(id,account_id,rule_id,media_id,rule_version,created_at,expires_at)
                VALUES (?,?,?,?,?,?,?)''', (preview_id, account['id'], rule_id, rule['media_id'], version(rule), now, now + PREVIEW_LIFETIME))
        return self.scan(preview_id)

    def scan(self, preview_id):
        with self.scan_lock:
            preview = self.store.one('SELECT * FROM earlier_previews WHERE id=?', (preview_id,))
            with self.store.connect() as db:
                account, rule = self.current(db, preview)
            if preview['confirmed_at'] is not None:
                raise ValueError('These earlier replies have already been started.')
            if not preview['complete']:
                if self.config.live:
                    if account.get('expires_at') and account['expires_at'] <= time.time():
                        raise ValueError('Reconnect Instagram before checking earlier comments.')
                    response = self.meta.comments(preview['media_id'], self.meta.decrypt(account['token']), preview['cursor'])
                else:
                    # Realistic examples for trying the preview without Instagram access.
                    response = {'data': [
                        {'id': 'earlier-' + preview['media_id'] + '-' + str(i),
                         'from': {'id': 'earlier-person-' + str(i), 'username': name},
                         'text': text, 'timestamp': preview['created_at'] - age * 86400}
                        for i, (name, text, age) in enumerate((('sample_asha', 'LINK please', 1),
                            ('sample_neha', 'Link', 2), ('sample_mira', 'Love this!', 1),
                            ('sample_old', 'LINK', 9), ('sample_asha', 'Link again', 1.5))) ]}
                    response['data'][-1]['from']['id'] = 'earlier-person-0'
                if not isinstance(response, dict) or not isinstance(response.get('data'), list):
                    raise ValueError('Instagram returned an unreadable comment list. Try the preview again.')
                comments = json.loads(preview['comments'])
                known = {c['id'] for c in comments if c['id']}
                overflow = False
                for item in response['data']:
                    comment = normalize_comment(item)
                    if comment['id'] and comment['id'] in known:
                        continue
                    if len(comments) >= MAX_COMMENTS:
                        overflow = True
                        break
                    comments.append(comment)
                    known.add(comment['id'])
                paging = response.get('paging') or {}
                cursors = paging.get('cursors') if isinstance(paging, dict) else None
                cursor = cursors.get('after') if isinstance(cursors, dict) else None
                more = isinstance(paging, dict) and bool(paging.get('next'))
                pages = preview['pages'] + 1
                limited = overflow or (more and (pages >= MAX_PAGES or len(comments) >= MAX_COMMENTS or not isinstance(cursor, str) or not cursor or cursor == preview['cursor']))
                complete = not more or limited
                if self.config.live and not more:
                    limited = self.recover_webhook_comments(preview, account, comments) or limited
                with self.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    latest = db.execute('SELECT * FROM earlier_previews WHERE id=?', (preview_id,)).fetchone()
                    self.current(db, latest)
                    if latest['confirmed_at'] is not None:
                        raise ValueError('These earlier replies have already been started.')
                    db.execute('UPDATE earlier_previews SET comments=?,cursor=?,pages=?,complete=?,limited=? WHERE id=?',
                               (json.dumps(comments), cursor if isinstance(cursor, str) else None, pages, complete, limited, preview_id))
            return self.summary(preview_id)

    def update_filter(self, preview_id, keywords, revision, action=None, invite_text=None):
        from .engine import validate_keywords
        if keywords is not None:
            keywords = validate_keywords(keywords)
        with self.scan_lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            preview = db.execute('SELECT * FROM earlier_previews WHERE id=?', (preview_id,)).fetchone()
            self.current(db, preview)
            if preview['confirmed_at'] is not None:
                raise ValueError('These earlier replies have already been started.')
            if not preview['complete']:
                raise ValueError('Wait for the comment preview to finish before filtering.')
            if revision != preview['filter_revision']:
                raise ValueError('This preview changed. Close it and check earlier comments again.')
            action = preview['action'] if action is None else action
            if action not in ('private_reply', 'invite'):
                raise ValueError('Choose a reply method.')
            invite_text = preview['invite_text'] if invite_text is None else invite_text
            if action == 'invite':
                if keywords is None:
                    raise ValueError('Choose comment keywords for these invitations, such as LINK and LINKS.')
                invite_text = older_invites.validate_text(invite_text)
            db.execute('UPDATE earlier_previews SET filter_keywords=?,filter_revision=?,action=?,invite_text=? WHERE id=?',
                       (json.dumps(keywords) if keywords is not None else None, uuid.uuid4().hex, action, invite_text, preview_id))
        return self.summary(preview_id)

    def summary(self, preview_id):
        with self.store.connect() as db:
            preview = db.execute('SELECT * FROM earlier_previews WHERE id=?', (preview_id,)).fetchone()
            account, rule = self.current(db, preview)
            people, counts = candidates(db, preview, rule, time.time())
            custom_keywords = json.loads(preview['filter_keywords']) if preview['filter_keywords'] is not None else None
            return {'id': preview_id, 'complete': bool(preview['complete']), 'limited': bool(preview['limited']),
                    'scanned': len(json.loads(preview['comments'])), 'expires_at': preview['expires_at'],
                    'recovered': sum(bool(c.get('recovered_from_webhook')) for c in json.loads(preview['comments'])),
                    'action': preview['action'], 'invite_text': preview['invite_text'] or older_invites.DEFAULT_TEXT,
                    'filter': {'keywords': custom_keywords, 'revision': preview['filter_revision']},
                    'counts': counts, 'people': [{'username': c['username'], 'text': c['text'][:300],
                                                 'created_at': c['created_at']} for c in people],
                    'settings': {'match_mode': 'keywords' if custom_keywords is not None else rule['match_mode'],
                                 'keywords': custom_keywords if custom_keywords is not None else json.loads(rule['keywords']),
                                 'require_follow': preview['action'] != 'invite' and bool(rule['require_follow']),
                                 'message': rule['message'] + ('\n\n' + rule['link'] if rule['link'] else ''),
                                 'follow_copy': saved_copy(rule['follow_copy'], account['username']),
                                 'public_reply_enabled': preview['action'] != 'invite' and bool(rule['public_reply_enabled']),
                                 'public_reply_options': json.loads(rule['public_reply_options'])}}

    def confirm(self, preview_id, confirmed, filter_revision=None):
        if confirmed != 'send':
            raise ValueError('Confirm that you want to send replies to the listed people.')
        now = time.time()
        with self.engine.operation_lock, self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            preview = db.execute('SELECT * FROM earlier_previews WHERE id=?', (preview_id,)).fetchone()
            if preview and preview['confirmed_at'] is not None:
                return json.loads(preview['result'])
            account, rule = self.current(db, preview)
            if (preview['filter_revision'] or filter_revision is not None) and filter_revision != preview['filter_revision']:
                raise ValueError('The comment filter changed. Review the updated preview before sending.')
            if not preview['complete']:
                raise ValueError('Wait for the comment preview to finish before sending.')
            if (self.config.live and (rule['require_follow'] or preview['action'] == 'invite')
                    and not (self.store.get_setting('follow_app_ready') and self.store.get_setting('follow_account_ready'))):
                raise ValueError('Restore the messaging connection before sending these replies.')
            people, counts = candidates(db, preview, rule, now)
            message = rule['message'] + ('\n\n' + rule['link'] if rule['link'] else '')
            for comment in people:
                existing = db.execute('SELECT * FROM events WHERE account_id=? AND comment_id=?', (account['id'], comment['id'])).fetchone()
                event_id = existing['id'] if existing else uuid.uuid4().hex
                if existing:
                    db.execute('DELETE FROM public_replies WHERE event_id=?', (event_id,))
                    db.execute('DELETE FROM events WHERE id=?', (event_id,))
                db.execute('''INSERT INTO events(id,account_id,comment_id,media_id,sender_id,username,comment,
                    created_at,received_at,rule_id,rule_activated_at,message,status,detail,source,next_attempt_at,
                    require_follow,flow_step,follow_copy,earlier_preview_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'queued','Earlier comment approved. Waiting to send.','earlier_comments',?,?,?,?,?)''',
                           (event_id, account['id'], comment['id'], rule['media_id'], comment['sender_id'], comment['username'],
                            comment['text'], comment['created_at'], now, rule['id'], rule['activated_at'], message, now,
                            rule['require_follow'], 'opening' if rule['require_follow'] else 'reply',
                            json.dumps(saved_copy(rule['follow_copy'], account['username'])), preview_id))
                if preview['action'] == 'invite':
                    db.execute("""UPDATE events SET status='waiting',detail='Waiting to post the invitation to DM LINKS.',
                        source='older_invite',require_follow=0,flow_step='invite',follow_copy='{}' WHERE id=?""", (event_id,))
                    db.execute("""INSERT INTO public_replies(event_id,text,status,detail,next_attempt_at)
                        VALUES (?,?,'queued','Waiting to post the invitation to DM LINKS.',?)""",
                               (event_id, preview['invite_text'], now))
                elif rule['public_reply_enabled']:
                    public_replies.enqueue(db, event_id, json.loads(rule['public_reply_options']), now)
            result = {'action': preview['action'], 'queued': len(people), 'skipped': sum(counts.values()) - len(people), 'preview_id': preview_id}
            db.execute("UPDATE earlier_previews SET confirmed_at=?,result=?,comments='[]',cursor=NULL WHERE id=?", (now, json.dumps(result), preview_id))
        self.engine.wake.set()
        return result
