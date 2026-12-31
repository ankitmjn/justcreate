"""An opening reply starts the flow; only a verified inbound action unlocks a follow check."""
import hashlib
import json
import math
import re
import time

from .meta import MetaError
from .follow_copy import saved_copy
from . import demo_mode


FOLLOW_DECISION_TTL = 60


def button_message(text, buttons):
    return {'attachment': {'type': 'template', 'payload': {
        'template_type': 'button', 'text': text, 'buttons': buttons}}}


def check_button(event_id, title):
    return {'type': 'postback', 'title': title, 'payload': 'replylane:follow:' + event_id}


def interaction_receipt(account_id, sender_id, mid):
    return hashlib.sha256((account_id + ':' + sender_id + ':' + mid).encode()).hexdigest()


def receive_interaction(store, account_id, item):
    """Persist only actions tied to this account, person and flow; never treat a tap as proof."""
    if not isinstance(item, dict):
        return False
    sender, recipient = item.get('sender'), item.get('recipient')
    if not isinstance(sender, dict) or not isinstance(recipient, dict):
        return False
    sender_id = sender.get('id')
    if recipient.get('id') != account_id or not isinstance(sender_id, str) or sender_id == account_id:
        return False
    message, postback = item.get('message', {}), item.get('postback', {})
    if not isinstance(message, dict) or not isinstance(postback, dict):
        return False
    if item.get('is_self') or any(message.get(key) for key in ('is_echo', 'is_deleted', 'is_self', 'is_unsupported')):
        return False
    quick = message.get('quick_reply', {})
    payload = postback.get('payload') or (quick.get('payload') if isinstance(quick, dict) else None)
    mid = postback.get('mid') or message.get('mid') or item.get('mid')
    if not isinstance(payload, str) or not re.fullmatch(r'replylane:follow:[a-f0-9]{32}', payload):
        return False
    stamp = item.get('timestamp')
    if type(stamp) not in (int, float) or not math.isfinite(stamp):
        return False
    # Messaging events use milliseconds. Do not substitute receipt time for a delayed event.
    happened = stamp / 1000 if stamp > 1e11 else stamp
    now = time.time()
    if happened > now + 60 or happened < now - 86400:
        return False
    event_id = payload.rsplit(':', 1)[1]
    # A signed postback can identify the button and event without a message ID.
    # Keep retries idempotent using the provider timestamp, never receipt time.
    if mid is None and postback.get('payload') == payload:
        mid = 'postback:' + event_id + ':' + str(round(happened * 1000))
    if not isinstance(mid, str) or not mid or len(mid) > 2000:
        return False
    receipt = interaction_receipt(account_id, sender_id, mid)
    with store.connect() as db:
        event = db.execute('''SELECT e.* FROM events e JOIN account a ON a.id=e.account_id
            WHERE e.id=? AND e.account_id=? AND e.sender_id=? AND e.require_follow=1''',
                           (event_id, account_id, sender_id)).fetchone()
        if not event or happened < event['received_at'] - 1 or event['status'] in ('accepted', 'resolved', 'unknown', 'skipped'):
            return False
        if not demo_mode.allowed(db, event, 'follow'):
            return False
        return db.execute('INSERT OR IGNORE INTO follow_interactions(id,event_id,happened_at) VALUES (?,?,?)',
                          (receipt, event_id, min(happened, now))).rowcount > 0


def promote_interactions(db, now, cooldown_until=0):
    rows = db.execute("""SELECT e.id,e.status,e.last_interaction_at,MAX(i.happened_at) AS stamp
        FROM follow_interactions i JOIN events e ON e.id=i.event_id
        WHERE i.consumed=0 AND e.require_follow=1 AND e.flow_step='check'
          AND e.status IN ('waiting','failed','queued','retry') GROUP BY e.id""").fetchall()
    for row in rows:
        event = db.execute('SELECT * FROM events WHERE id=?', (row['id'],)).fetchone()
        if not demo_mode.allowed(db, event, 'follow'):
            db.execute('UPDATE follow_interactions SET consumed=1 WHERE event_id=?', (row['id'],))
            continue
        db.execute('UPDATE follow_interactions SET consumed=1 WHERE event_id=?', (row['id'],))
        if row['stamp'] <= now - 86400 or row['stamp'] < (row['last_interaction_at'] or 0):
            continue
        if row['status'] in ('queued', 'retry'):
            # A newer tap invalidates an old decision, but cannot bypass retry pacing.
            db.execute("UPDATE events SET last_interaction_at=?,follow_response='{}' WHERE id=?",
                       (row['stamp'], row['id']))
        else:
            detail = ('Button tap received. Waiting for Instagram to allow sending again.'
                      if cooldown_until > now else 'Checking whether this person follows you.')
            db.execute("""UPDATE events SET status='queued',detail=?,
                last_interaction_at=?,attempts=0,next_attempt_at=?,follow_response='{}' WHERE id=?""",
                       (detail, row['stamp'], max(now, cooldown_until), row['id']))


def process_follow(engine, event, account, rule, token):
    """Called under the worker operation lock after validating the opening trigger window."""
    if not demo_mode.enforce(engine, event['id'], 'follow'):
        return
    store, meta, live = engine.store, engine.meta, engine.config.live
    event_id = event['id']
    copy = saved_copy(event['follow_copy'], account['username'])
    if event['flow_step'] == 'opening':
        message = button_message(copy['opening_text'], [check_button(event_id, copy['opening_button'])])
        event['_send_started'] = True
        recipient = {'id': event['sender_id']} if event['source'] == 'dm_share' else {'comment_id': event['comment_id']}
        immediate = event['source'] == 'webhook' and event['attempts'] == 0
        mid = (meta.send_message(account['id'], recipient, message, token, immediate=immediate)
               if live else 'sandbox-opening-' + event_id)
        engine.finish(event_id, 'waiting', 'Opening message accepted. Waiting for the person to tap the opening button.' if live else 'Sandbox opening message ready. Simulate a tap below.',
                      flow_step='check', message_id=mid, attempts=0, follow_response='{}')
        return
    if not event['last_interaction_at'] or time.time() >= event['last_interaction_at'] + 86400:
        engine.finish(event_id, 'waiting', 'The 24 hour response window closed. A fresh button tap is needed.')
        return
    try:
        pending = json.loads(event['follow_response'])
    except (ValueError, TypeError):
        pending = {}
    reusable = (isinstance(pending, dict) and type(pending.get('following')) is bool
                and pending.get('interaction_at') == event['last_interaction_at']
                and type(pending.get('checked_at')) in (int, float)
                and 0 <= time.time() - pending['checked_at']
                and time.time() - pending['checked_at'] < FOLLOW_DECISION_TTL)
    if reusable:
        follows = pending['following']
    else:
        follows = meta.follows(event['sender_id'], token) if live else store.get_setting('sandbox_follow:' + event['sender_id'], False)
        if type(follows) is not bool:
            raise MetaError('Instagram could not confirm follow status. No reminder or details were sent. Review this conversation.')
        checked_at = time.time()
        pending = {'following': follows is True, 'checked_at':checked_at,
                   'interaction_at':event['last_interaction_at']}
        store.execute('UPDATE events SET follow_response=?,follow_verified_at=? WHERE id=?',
                      (json.dumps(pending), checked_at if follows is True else None, event_id))
    # Recheck pause and time after the network lookup, before sending anything.
    current = store.one('SELECT active,activated_at,dm_share_enabled,dm_share_enabled_at FROM rules WHERE id=?', (event['rule_id'],))
    if (not current or not current['active'] or current['activated_at'] != event['rule_activated_at']
            or (event['source'] == 'dm_share' and (not current['dm_share_enabled']
                or event['created_at'] < (current['dm_share_enabled_at'] or current['activated_at'])))):
        engine.finish(event_id, 'skipped', 'The automation was paused or restarted. No details were sent.')
        return
    if time.time() >= event['last_interaction_at'] + 86400:
        engine.finish(event_id, 'waiting', 'The 24 hour response window closed. Tap again to continue.')
        return
    if follows is True:
        message = {'text': event['message']}
    else:
        username = account['username']
        if not re.fullmatch(r'[A-Za-z0-9._]{1,30}', username):
            raise MetaError('The connected Instagram username needs attention. The details were withheld.')
        message = button_message(copy['follow_text'], [
            {'type': 'web_url', 'title': copy['profile_button'], 'url': 'https://www.instagram.com/' + username + '/'},
            check_button(event_id, copy['check_button']),
        ])
    event['_send_started'] = True
    mid = meta.send_message(account['id'], {'id': event['sender_id']}, message, token) if live else 'sandbox-follow-' + event_id
    if follows is True:
        engine.finish(event_id, 'accepted', 'Follow verified. Instagram accepted the details message; inbox delivery is not confirmed.' if live else 'Sandbox follow verified and details released. No real message was sent.',
                      message_id=mid, accepted_at=time.time(), flow_step='complete', follow_response='{}')
    else:
        engine.finish(event_id, 'waiting', 'Not following yet. Follow reminder and buttons sent. Details are withheld.',
                      message_id=mid, attempts=0, follow_response='{}')
