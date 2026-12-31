"""Recover recent replies to specific Instagram cards when a postback is missing."""
import hashlib
import re
import time
from datetime import datetime

from .follow import interaction_receipt
from .follow_copy import saved_copy
from . import rate_limits


def provider_time(value):
    if isinstance(value, str):
        try:
            # Instagram uses compact offsets such as +0000. Python 3.9's
            # fromisoformat requires the colon, unlike newer runtimes.
            value = re.sub(r'([+-][0-9]{2})([0-9]{2})$', r'\1:\2', value)
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo:
                return parsed.timestamp()
        except (ValueError, OverflowError):
            pass
    return 0


def match_response(event, account, messages, since, now):
    """Graph returns newest first. Require an uninterrupted run back to this card."""
    copy = saved_copy(event['follow_copy'], account['username'])
    label = copy['check_button' if event['last_interaction_at'] else 'opening_button']
    replies = []
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get('from'), dict):
            return None
        sender = message['from'].get('id')
        mid = message.get('id')
        stamp = provider_time(message.get('created_time'))
        if not isinstance(mid, str) or not mid or len(mid) > 2000 or not stamp:
            return None
        if sender == account['id']:
            if mid != event['message_id'] or not replies or stamp > replies[-1][1]:
                return None
            return replies
        if (sender != event['sender_id'] or message.get('message') != label
                or stamp < max(since, now - 86400, event['started_at'] - 1)
                or stamp > now + 60 or (replies and stamp > replies[-1][1])):
            return None
        replies.append((mid, min(stamp, now)))
    return None


def record_responses(store, account, event, replies):
    # Revalidate after network I/O. A webhook, pause or deletion may have won the race.
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        current = db.execute("""SELECT 1 FROM events e JOIN account a ON a.id=e.account_id
            JOIN rules r ON r.id=e.rule_id AND r.active=1 AND r.activated_at=e.rule_activated_at
            WHERE e.id=? AND e.account_id=? AND a.status='connected' AND e.status='waiting'
            AND e.flow_step='check' AND e.message_id=? AND e.sender_id=?
            AND NOT EXISTS (SELECT 1 FROM follow_interactions WHERE event_id=e.id AND consumed=0)""",
            (event['id'], account['id'], event['message_id'], event['sender_id'])).fetchone()
        if not current:
            return 0
        count = 0
        for mid, stamp in replies:
            receipt = interaction_receipt(account['id'], event['sender_id'], mid)
            count += db.execute("""INSERT OR IGNORE INTO follow_interactions(id,event_id,happened_at)
                VALUES (?,?,?)""", (receipt, event['id'], stamp)).rowcount
        return count


def recover(engine):
    store, meta = engine.store, engine.meta
    now = time.time()
    account = store.one("SELECT * FROM account WHERE status='connected' AND singleton=1")
    if not account or not engine.config.live or engine.cooling_down('conversation list'):
        return 0
    since = store.get_setting('follow_recovery_since')
    if since is None:
        # Do not replay old conversations when the feature is deployed.
        since = now
        store.set_setting('follow_recovery_since', since)
    events = store.all("""SELECT e.* FROM events e JOIN rules r ON r.id=e.rule_id
        WHERE r.active=1 AND r.demo_rule=0 AND e.demo_revision='' AND r.activated_at=e.rule_activated_at AND e.require_follow=1
        AND e.account_id=? AND e.status='waiting' AND e.flow_step='check'
        AND e.message_id IS NOT NULL AND e.started_at BETWEEN ? AND ?
        AND NOT EXISTS (SELECT 1 FROM follow_interactions WHERE event_id=e.id AND consumed=0)""",
        (account['id'], now - 86400, now))
    if not events:
        return 0
    # Webhooks are primary. A backup scan slows as cards age or quota fills.
    fresh = any(event['started_at'] >= now - 180 for event in events)
    idle = all(event['started_at'] < now - 900 for event in events)
    engine.schedule_scan(rate_limits.recovery_interval(store, fresh=fresh, idle=idle))
    token = meta.decrypt(account['token'])
    by_sender = {}
    for event in events:
        by_sender.setdefault(event['sender_id'], []).append(event)
    if engine.stopped.is_set():
        return 0
    threads = meta.recent_threads(account['id'], token)
    scanned = store.get_setting('follow_scanned_threads', {})
    recent = {key: stamp for key, stamp in scanned.items() if stamp > now - 86400}
    recovered = reads = 0
    for thread in threads:
        if not isinstance(thread, dict) or not isinstance(thread.get('participants'), dict):
            continue
        participants = thread['participants'].get('data')
        if not isinstance(participants, list) or len(participants) != 2:
            continue
        ids = {p.get('id') for p in participants if isinstance(p, dict) and isinstance(p.get('id'), str)}
        if account['id'] not in ids or len(ids) != 2:
            continue
        sender = (ids - {account['id']}).pop()
        updated = provider_time(thread.get('updated_time'))
        tid = thread.get('id')
        if sender not in by_sender or not isinstance(tid, str) or not tid or updated < since:
            continue
        key = hashlib.sha256(tid.encode()).hexdigest()
        if scanned.get(key) == updated:
            recent[key] = updated
            continue
        if engine.follow_pending.is_set() or engine.stopped.is_set():
            break
        if reads >= 4:
            continue
        reads += 1
        messages = meta.thread_messages(tid, token)
        if engine.stopped.is_set():
            return 0
        if not messages or not isinstance(messages[0], dict) or provider_time(messages[0].get('created_time')) < updated:
            continue
        recent[key] = updated
        for event in by_sender[sender]:
            replies = match_response(event, account, messages, since, time.time())
            if replies:
                recovered += record_responses(store, account, event, replies)
                break
        if recovered:
            break
    store.set_setting('follow_scanned_threads', dict(sorted(recent.items(), key=lambda pair: pair[1])[-100:]))
    if recovered:
        store.set_setting('recovered_follow_replies', store.get_setting('recovered_follow_replies', 0) + recovered)
    return recovered


def is_label_reply(store, account_id, item):
    """A signed text notification can expedite a lookup, never authorize a send."""
    if not isinstance(item, dict) or item.get('is_self'):
        return False
    msg, sender, recipient = (item.get(k) for k in ('message', 'sender', 'recipient'))
    if not all(isinstance(v, dict) for v in (msg, sender, recipient)):
        return False
    if (recipient.get('id') != account_id or not isinstance(sender.get('id'), str)
            or sender['id'] == account_id or not isinstance(msg.get('text'), str)
            or not msg['text'] or len(msg['text']) > 20 or msg.get('quick_reply')
            or any(msg.get(k) for k in ('is_echo', 'is_unsupported', 'is_deleted', 'is_self'))):
        return False
    rows = store.all("""SELECT e.follow_copy,e.last_interaction_at,a.username FROM events e
        JOIN account a ON a.id=e.account_id JOIN rules r ON r.id=e.rule_id
        WHERE e.account_id=? AND e.sender_id=? AND e.require_follow=1 AND r.active=1
        AND e.status='waiting' AND e.flow_step='check' AND e.started_at>?""",
        (account_id, sender['id'], time.time()-86400))
    return any(msg['text'] == saved_copy(row['follow_copy'], row['username'])[
        'check_button' if row['last_interaction_at'] else 'opening_button'] for row in rows)
