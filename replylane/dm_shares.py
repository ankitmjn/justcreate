"""Start an opted in automation from a fresh DM sharing its exact media."""
import hashlib
import json
import math
import re
import time
import uuid
from urllib.parse import urlsplit

from .follow import process_follow
from .follow_copy import saved_copy


SHARE_TYPES = ('ig_post', 'ig_reel', 'reel', 'share')
WINDOW = 86400


def post_code(url):
    if not isinstance(url, str) or len(url) > 4000:
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or parsed.username or parsed.password
                or parsed.hostname not in ('instagram.com', 'www.instagram.com', 'm.instagram.com')
                or parsed.port not in (None, 80, 443)):
            return None
    except ValueError:
        return None
    match = re.fullmatch(r'/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)/?', parsed.path)
    return match.group(1) if match else None


def references(message):
    """Use provider media IDs or exact permalinks, never captions or CDN guesses."""
    # Meta sometimes labels a native share unsupported and omits all identity.
    # A person can instead paste the exact post URL as the whole DM. Do not
    # trigger on links embedded in campaign enquiries or other ordinary text.
    text = message.get('text')
    direct_code = (post_code(text.strip()) if isinstance(text, str)
                   and not re.search(r'\s', text.strip()) else None)
    refs = [(None, direct_code)] if direct_code else []
    if message.get('is_unsupported'):
        return refs
    attachments = message.get('attachments')
    if not isinstance(attachments, list):
        return refs
    for attachment in attachments:
        if not isinstance(attachment, dict) or attachment.get('type') not in SHARE_TYPES:
            continue
        payload = attachment.get('payload')
        if not isinstance(payload, dict):
            continue
        media_id = payload.get('ig_post_media_id')
        if not isinstance(media_id, str) or not 0 < len(media_id) <= 100:
            media_id = None
        code = post_code(payload.get('url'))
        if media_id or code:
            refs.append((media_id, code))
    return refs


def unreadable(message):
    return bool(message.get('is_unsupported') or any(
        isinstance(a, dict) and a.get('type') in SHARE_TYPES
        for a in (message.get('attachments') if isinstance(message.get('attachments'), list) else [])))


def record_unreadable(db, account_id, person, mid, sender, message, happened, now):
    """An informational receipt never reserves a post or queues a reply."""
    active = db.execute('''SELECT 1 FROM rules WHERE active=1 AND dm_share_enabled=1
        AND activated_at<=? AND COALESCE(dm_share_enabled_at,activated_at)<=? LIMIT 1''',
        (happened, happened)).fetchone()
    if not active or not unreadable(message):
        return
    username = sender.get('username')
    unsupported = bool(message.get('is_unsupported'))
    detail = ('Instagram marked this message unsupported and did not provide a readable post ID or link.'
              if unsupported else 'Instagram provided a shared attachment without a readable post ID or Instagram permalink.')
    detail += ' No reply was sent. The sender can paste the post or Reel’s direct Instagram link as a separate DM to start its enabled flow.'
    db.execute('''INSERT OR IGNORE INTO events
        (id,account_id,comment_id,media_id,sender_id,username,comment,created_at,received_at,
         message,status,detail,source,next_attempt_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,'skipped',?,'dm_unreadable',?)''',
        (uuid.uuid4().hex, account_id, receipt_prefix(account_id, person, mid) + 'unidentified', '', person,
         username[:100] if isinstance(username, str) and username else 'Instagram user',
         'Unsupported Instagram DM' if unsupported else 'Shared post could not be identified',
         happened, now, '', detail, now))


def receipt_prefix(account_id, sender_id, mid):
    value = json.dumps([account_id, sender_id, mid], separators=(',', ':'))
    return 'dm-share:' + hashlib.sha256(value.encode()).hexdigest() + ':'


def handled(store, account_id, item):
    """Keep a recognized share out of the separate brand enquiry inbox."""
    sender, message = item.get('sender'), item.get('message')
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return False
    prefix = receipt_prefix(account_id, sender.get('id'), message.get('mid'))
    return bool(store.one("SELECT 1 FROM events WHERE account_id=? AND comment_id LIKE ? AND source='dm_share' LIMIT 1",
                          (account_id, prefix + '%')))


def enqueue(db, account, rule, person, mid, username, comment, happened, now):
    """Reserve the same person/post once across comments and identifiable DM shares."""
    if rule['demo_rule']:
        return {'status': 'skipped'}
    prior = db.execute("""SELECT id FROM events WHERE account_id=? AND media_id=? AND sender_id=?
        AND (status IN ('queued','retry','sending','blocked','unknown','accepted','resolved','waiting')
             OR (require_follow=1 AND flow_step!='opening'))""", (account['id'], rule['media_id'], person)).fetchone()
    status = 'skipped' if prior else 'queued'
    detail = ('This person already has a reply for this post.' if prior
              else 'Post identified in a DM. Waiting to start the reply flow.')
    identifier = uuid.uuid4().hex
    db.execute('''INSERT INTO events
        (id,account_id,comment_id,media_id,sender_id,username,comment,created_at,received_at,
         rule_id,rule_activated_at,message,status,detail,source,next_attempt_at,require_follow,
         flow_step,follow_copy,last_interaction_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (identifier, account['id'], receipt_prefix(account['id'], person, mid) + rule['media_id'],
         rule['media_id'], person, username[:100] if isinstance(username, str) and username else 'Instagram user',
         comment, happened, now, rule['id'], rule['activated_at'],
         rule['message'] + ('\n\n' + rule['link'] if rule['link'] else ''), status, detail,
         'dm_share', now, rule['require_follow'], 'opening' if rule['require_follow'] else 'reply',
         json.dumps(saved_copy(rule['follow_copy'], account['username'])), happened))
    return {'id': identifier, 'status': status}


def receive(store, account_id, item):
    if not isinstance(item, dict):
        return []
    sender, recipient, message = item.get('sender'), item.get('recipient'), item.get('message')
    if not all(isinstance(value, dict) for value in (sender, recipient, message)):
        return []
    person, mid, stamp = sender.get('id'), message.get('mid'), item.get('timestamp')
    if (not isinstance(person, str) or not 0 < len(person) <= 100 or person == account_id
            or recipient.get('id') != account_id or item.get('postback')
            or any(message.get(key) for key in ('is_echo', 'is_self', 'is_deleted', 'quick_reply'))
            or not isinstance(mid, str) or not 0 < len(mid) <= 2000
            or type(stamp) not in (int, float) or not math.isfinite(stamp)):
        return []
    now = time.time()
    happened = stamp / 1000 if stamp > 1e11 else stamp
    if not now - WINDOW < happened <= now + 60:
        return []
    happened = min(happened, now)
    refs = references(message)
    results = []
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
        if not account or account['id'] != account_id:
            return []
        if not refs:
            record_unreadable(db, account_id, person, mid, sender, message, happened, now)
            return []
        prefix = receipt_prefix(account_id, person, mid)
        # Replay protection survives edits, disabling the option and deleting a rule.
        existing = db.execute("SELECT id,status FROM events WHERE account_id=? AND comment_id LIKE ? AND source='dm_share'",
                              (account_id, prefix + '%')).fetchall()
        if existing:
            return [dict(row) for row in existing]
        rules = db.execute('''SELECT r.*,m.permalink FROM rules r JOIN media m ON m.id=r.media_id
            WHERE r.active=1 AND r.dm_share_enabled=1 AND r.demo_rule=0''').fetchall()
        for rule in rules:
            if happened < max(rule['activated_at'], rule['dm_share_enabled_at'] or rule['activated_at']):
                continue
            code = post_code(rule['permalink'])
            # An explicit provider ID takes precedence over a conflicting URL.
            if not any(media_id == rule['media_id'] if media_id else code and code == shared_code
                       for media_id, shared_code in refs):
                continue
            text = message.get('text')
            # A DM share has no comment to reply to publicly.
            results.append(enqueue(db, account, rule, person, mid, sender.get('username'),
                'Shared this post in a DM' + (': ' + text[:3900] if isinstance(text, str) and text else '.'),
                happened, now))
    return results


def process(engine, event, account, token):
    from .demo_mode import enforce
    if not enforce(engine, event['id'], 'share'):
        return
    rule = engine.store.one('SELECT * FROM rules WHERE id=?', (event['rule_id'],))
    if (not rule or not rule['active'] or not rule['dm_share_enabled']
            or rule['activated_at'] != event['rule_activated_at']
            or event['created_at'] < (rule['dm_share_enabled_at'] or rule['activated_at'])):
        engine.finish(event['id'], 'skipped', 'The DM share trigger was disabled or the automation was restarted.')
        return
    if event['flow_step'] != 'check' and time.time() >= event['created_at'] + WINDOW:
        engine.finish(event['id'], 'skipped', 'The 24 hour response window for this DM share has closed.')
        return
    if event['require_follow']:
        process_follow(engine, event, account, rule, token)
        return
    event['_send_started'] = True
    mid = (engine.meta.send_message(account['id'], {'id': event['sender_id']}, {'text': event['message']}, token)
           if engine.config.live else 'sandbox-share-' + event['id'])
    detail = ('Instagram accepted the DM share reply. Inbox delivery is not confirmed.' if engine.config.live
              else 'Sandbox DM share reply completed. No Instagram message was sent.')
    engine.finish(event['id'], 'accepted', detail, message_id=mid, accepted_at=time.time())
