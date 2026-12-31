import json
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

from .meta import MetaError
from .comment_delivery import sync_public_replies
from .follow import receive_interaction, promote_interactions, process_follow
from .follow_copy import saved_copy
from . import follow_recovery, public_replies, older_invites, rate_limits, dm_shares, demo_mode, send_queue
from .earlier import authorized as earlier_authorized


def timestamp(value, fallback=None):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            pass
    return time.time() if fallback is None else fallback


def normalize(value):
    return unicodedata.normalize('NFKC', value).casefold().strip()


def matches(comment, keywords):
    text = normalize(comment)
    return any(re.search(r'(?<!\w)' + re.escape(normalize(word)) + r'(?!\w)', text)
               for word in keywords if normalize(word))


def validate_keywords(raw, required=True):
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError('Keywords must be a list of words or phrases.')
    keywords = list(dict.fromkeys(normalize(item) for item in raw if normalize(item)))
    if len(keywords) > 20 or any(len(word) > 50 for word in keywords):
        raise ValueError('Use up to 20 keywords, each at most 50 characters.')
    if required and not keywords:
        raise ValueError('Add at least one keyword.')
    return keywords


def validate_rule(payload):
    if not isinstance(payload, dict):
        raise ValueError('Enter the details for your automation.')
    if type(payload.get('require_follow', False)) is not bool:
        raise ValueError('Choose whether people must follow you.')
    if 'dm_share_enabled' in payload and type(payload['dm_share_enabled']) is not bool:
        raise ValueError('Choose whether sharing this post in a DM starts the reply flow.')
    mode = payload.get('match_mode', 'keywords')
    if mode not in ('keywords', 'any'):
        raise ValueError('Choose keywords or any comment.')
    keywords = validate_keywords(payload.get('keywords', []), required=mode == 'keywords')
    message = payload.get('message', '')
    link = payload.get('link', '')
    if not isinstance(message, str) or not isinstance(link, str):
        raise ValueError('Enter a message and an optional link.')
    message, link = message.strip(), link.strip()
    if not message:
        raise ValueError('Write the message you want to send.')
    if link:
        parsed = urlparse(link)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or re.search(r'\s', link):
            raise ValueError('Use a complete http or https link without spaces or login details.')
    composed = message + ('\n\n' + link if link else '')
    if len(composed.encode('utf-8')) > 1000:
        raise ValueError('Your message and link must fit within 1,000 UTF-8 bytes. Shorten the text or link.')
    return mode, keywords, message, link, composed


class Engine:
    def __init__(self, store, config, meta):
        self.store, self.config, self.meta = store, config, meta
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.thread = None
        self.last_reconcile = store.get_setting('last_reconcile_attempt_at', 0)
        last_scan = store.get_setting('last_follow_scan_at', 0)
        self.next_follow_scan = last_scan + rate_limits.recovery_interval(store) if last_scan else 0
        self.scan_thread = None
        self.scan_lock = threading.Lock()
        self.follow_pending = threading.Event()
        self.follow_lookup = threading.Event()
        self.operation_lock = threading.RLock()
        self.loop_error = None
        self.last_heartbeat_written = 0
        self.scheduler = None
        self.reconcile_job = None
        self.scheduled_idle = 1
        with self.store.connect() as db:
            send_queue.policy(db, time.time())

    def ingest(self, account_id, comment_id, media_id, sender_id, username, text,
               created_at, source='webhook'):
        if not all(isinstance(value, str) and value for value in (account_id, comment_id, media_id, sender_id)):
            return None
        if not isinstance(text, str) or not isinstance(username, str):
            return None
        now = time.time()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
            if not account or account['id'] != account_id:
                return None
            existing = db.execute('SELECT id,status FROM events WHERE account_id=? AND comment_id=?', (account_id, comment_id)).fetchone()
            if existing:
                return dict(existing)
            rule = db.execute('SELECT * FROM rules WHERE media_id=?', (media_id,)).fetchone()
            if rule and rule['demo_rule']:
                # Demo events are admitted only by verified receipt processing.
                return None
            status, detail = 'queued', 'Waiting to send.'
            message = None
            if sender_id == account_id:
                status, detail = 'skipped', 'This comment is from your own account.'
            elif not rule or not rule['active']:
                status, detail = 'skipped', 'No active automation for this post.'
            elif created_at < rule['activated_at']:
                status, detail = 'skipped', 'This comment was posted before the automation was activated.'
            elif created_at < now - 7 * 86400:
                status, detail = 'skipped', 'The seven day private reply window has closed.'
            elif rule['match_mode'] == 'keywords' and not matches(text, json.loads(rule['keywords'])):
                status, detail = 'skipped', 'No keyword matched.'
            else:
                prior = db.execute("SELECT id FROM events WHERE account_id=? AND media_id=? AND sender_id=? AND (status IN ('queued','retry','sending','blocked','unknown','accepted','resolved','waiting') OR (require_follow=1 AND flow_step!='opening'))",
                                   (account_id, media_id, sender_id)).fetchone()
                if prior:
                    status, detail = 'skipped', 'This person already has a reply for this post.'
                else:
                    message = rule['message'] + ('\n\n' + rule['link'] if rule['link'] else '')
            event_id = uuid.uuid4().hex
            db.execute('''INSERT INTO events
                (id,account_id,comment_id,media_id,sender_id,username,comment,created_at,received_at,
                 rule_id,rule_activated_at,message,status,detail,source,next_attempt_at,require_follow,flow_step,follow_copy)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                       (event_id, account_id, comment_id, media_id, sender_id, username[:100], text[:4000],
                        created_at, now, rule['id'] if rule else None, rule['activated_at'] if rule else None,
                        message, status, detail, source, now, int(bool(rule and rule['require_follow'])),
                        'opening' if rule and rule['require_follow'] else 'reply',
                        json.dumps(saved_copy(rule['follow_copy'], account['username'])) if rule and rule['require_follow'] else '{}'))
            if status == 'queued' and rule['public_reply_enabled']:
                public_replies.enqueue(db, event_id, json.loads(rule['public_reply_options']), now)
        self.wake.set()
        return {'id': event_id, 'status': status}

    def receive_webhook(self, payload, *, signature_verified=False, verified_app_id=None):
        if not isinstance(payload, dict) or payload.get('object') != 'instagram':
            return 0
        count = 0
        entries = payload.get('entry', [])
        if not isinstance(entries, list):
            return 0
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('changes', []), list):
                continue
            messaging = entry.get('messaging', [])
            if isinstance(messaging, list):
                for item in messaging:
                    accepted = receive_interaction(self.store, str(entry.get('id', '')), item)
                    count += int(accepted)
                    if accepted:
                        self.follow_pending.set()
                        self.wake.set()
                    elif follow_recovery.is_label_reply(self.store, str(entry.get('id', '')), item):
                        self.follow_lookup.set()
                        self.wake.set()
                    if isinstance(item, dict) and isinstance(item.get('postback'), dict):
                        postback = item['postback']
                        self.store.set_setting('last_postback', {
                            'at': time.time(), 'has_mid': bool(postback.get('mid')),
                            'has_payload': bool(postback.get('payload')), 'new_follow_receipt': accepted,
                        })
                    shares = dm_shares.receive(self.store, str(entry.get('id', '')), item)
                    count += len(shares)
                    if not shares:
                        count += int(older_invites.receive(self.store, str(entry.get('id', '')), item))
            for change in entry.get('changes', []):
                if not isinstance(change, dict) or change.get('field') != 'comments':
                    continue
                value = change.get('value', {})
                if not isinstance(value, dict):
                    continue
                candidate = value.get('media')
                if (isinstance(candidate, dict) and self.store.one(
                        'SELECT 1 FROM rules WHERE media_id=? AND demo_rule=1', (candidate.get('id'),))):
                    # Identity ambiguity disables demo sends. Serialize that
                    # change with send calls, without delaying normal webhooks.
                    with self.operation_lock, self.store.connect() as db:
                        db.execute('BEGIN IMMEDIATE')
                        if demo_mode.receive(db, entry.get('id'), value, signature_verified=signature_verified,
                                             app_id=verified_app_id):
                            count += 1
                            continue
                sender, media = value.get('from', {}), value.get('media', {})
                if not isinstance(sender, dict) or not isinstance(media, dict):
                    continue
                result = self.ingest(str(entry.get('id', '')), str(value.get('id', '')),
                                     str(media.get('id', '')), str(sender.get('id', '')),
                                     sender.get('username', 'Instagram user'), value.get('text', ''),
                                     timestamp(value.get('timestamp'), timestamp(entry.get('time'))))
                count += int(result is not None)
        if count:
            self.store.set_setting('last_webhook_at', time.time())
            self.wake.set()
        return count

    def finish(self, event_id, status, detail, **fields):
        columns = ['status=?', 'detail=?'] + [key + '=?' for key in fields]
        with self.store.connect() as db:
            if status in ('queued', 'retry'):
                event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
                if event and not demo_mode.allowed(db, event, app_id=self.config.meta_app_id):
                    if event['status'] in ('accepted', 'resolved', 'unknown'):
                        return
                    status, detail = 'skipped', demo_mode.BLOCKED
            db.execute('UPDATE events SET ' + ','.join(columns) + ' WHERE id=?',
                       (status, detail, *fields.values(), event_id))
            sync_public_replies(db, event_id)

        if status == 'waiting' and fields.get('message_id'):
            self.schedule_scan(rate_limits.recovery_interval(self.store, fresh=True))

    def cooling_down(self, category='messages'):
        return bool(rate_limits.active(self.store, category))

    def defer_limit(self, error):
        return rate_limits.record(self.store, error)

    def process_one(self):
        # Connection deletion and sends must not race with each other in this single process pilot.
        with self.operation_lock:
            self.follow_pending.clear()
            return self._process_one()

    def process_public_reply(self):
        with self.operation_lock:
            return public_replies.process_one(self)

    def process_incoming_dm(self):
        with self.operation_lock:
            return older_invites.process_one(self)

    def _process_one(self):
        cooldown = rate_limits.active(self.store)
        if cooldown:
            # Receiving a tap is local work. Keep Activity accurate while DM
            # requests remain paused, preserving the original tap time.
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                promote_interactions(db, time.time(), cooldown_until=cooldown['until'])
            return False
        now = time.time()
        earlier_ready = rate_limits.bulk_ready_at(self.store,now) if self.config.live else 0
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # A crash after an HTTP send may have delivered the message. Never blindly replay it.
            db.execute("UPDATE events SET status='unknown',detail='The worker stopped before confirming this reply. Check the conversation.' WHERE status='sending' AND started_at<?", (now - 120,))
            account = db.execute('SELECT * FROM account WHERE singleton=1').fetchone()
            if not account or account['status'] != 'connected':
                return False
            promote_interactions(db, now)
            row, queue_policy = send_queue.next_event(db, now, earlier_ready)
            if not row:
                return False
            event = dict(row)
            if not demo_mode.allowed(db, event, app_id=self.config.meta_app_id):
                db.execute("UPDATE events SET status='skipped',detail=? WHERE id=?", (demo_mode.BLOCKED, event['id']))
                sync_public_replies(db, event['id'])
                return True
            # Retired picker jobs must never reach any sending path, even after a retry.
            if event['source'] == 'dm_picker':
                db.execute("UPDATE events SET status='skipped',detail='The Reel picker was removed. This pending menu was cancelled.' WHERE id=?", (event['id'],))
                return True
            rule = db.execute('SELECT * FROM rules WHERE id=?', (event['rule_id'],)).fetchone()
            earlier_ok = bool(rule and event['earlier_preview_id'] and earlier_authorized(db, event, rule))
            if (not rule or not rule['active']
                    or (event['earlier_preview_id'] and not earlier_ok)
                    or (event['source'] == 'dm_share' and (not rule['dm_share_enabled']
                        or rule['activated_at'] != event['rule_activated_at']
                        or event['created_at'] < (rule['dm_share_enabled_at'] or rule['activated_at'])))
                    or (not earlier_ok and event['created_at'] < rule['activated_at'])):
                db.execute("UPDATE events SET status='skipped',detail='The automation was paused or restarted before this reply was sent.' WHERE id=?", (event['id'],))
                return True
            if event['source'] == 'dm_share' and event['flow_step'] != 'check' and event['created_at'] <= now - dm_shares.WINDOW:
                db.execute("UPDATE events SET status='skipped',detail='The 24 hour response window for this DM share has closed.' WHERE id=?", (event['id'],))
                return True
            if event['source'] != 'dm_share' and event['flow_step'] != 'check' and event['created_at'] < now - 7 * 86400:
                db.execute("UPDATE events SET status='skipped',detail='The seven day reply window has closed.' WHERE id=?", (event['id'],))
                return True
            recent = db.execute('SELECT COUNT(*) AS n,MIN(attempted_at) AS first FROM attempts WHERE account_id=? AND attempted_at>?', (account['id'], now - 3600)).fetchone()
            if recent['n'] >= self.config.hourly_limit:
                db.execute("UPDATE events SET status='retry',detail='Hourly sending allowance reached. Waiting safely in the queue.',next_attempt_at=? WHERE id=?", (recent['first'] + 3601, event['id']))
                return False
            db.execute("UPDATE events SET status='sending',started_at=?,attempts=attempts+1,detail='Sending your reply.' WHERE id=?", (now, event['id']))
            send_queue.record_claim(db, event, queue_policy)
            if event['source'] == 'earlier_comments' and event['flow_step'] != 'check':
                for key in ('last_earlier_send_at','last_bulk_send_at'):
                    db.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key,json.dumps(now)))
            # Reserve a sending slot before leaving the transaction.
            db.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES (?,?,?)', (event['id'], account['id'], now))
            account = dict(account)
        try:
            if self.config.live:
                if account.get('expires_at') and account['expires_at'] <= now:
                    raise MetaError('Your Instagram connection expired. Reconnect your account.', 'blocked')
                token = self.meta.decrypt(account['token'])
                if not demo_mode.enforce(self, event['id'], token=token, fresh_identity=True):
                    return True
                if event['source'] == 'dm_share':
                    dm_shares.process(self, event, account, token)
                    return True
                if event['require_follow'] and event['flow_step'] == 'check':
                    process_follow(self, event, account, rule, token)
                    return True
                immediate = event['source'] == 'webhook' and event['attempts'] == 0
                comment = ({'timestamp': event['created_at']} if event.get('demo_revision') else
                           self.meta.comment(event['comment_id'], token, immediate=immediate))
                # A webhook's timestamp describes the notification, not necessarily the original comment.
                if not comment.get('timestamp'):
                    raise MetaError('Instagram did not provide the comment time, so this reply was held for review.')
                actual_time = timestamp(comment['timestamp'], 0)
                minimum_time = now - 7 * 86400 if earlier_ok else max(rule['activated_at'], now - 7 * 86400)
                if actual_time <= minimum_time or actual_time > now + 300:
                    self.finish(event['id'], 'skipped', 'The original comment is outside this automation’s reply window.')
                    return True
                # A pause during the comment lookup still cancels the pending send.
                current = self.store.one('SELECT active,activated_at FROM rules WHERE id=?', (event['rule_id'],))
                if (not current or not current['active']
                        or (earlier_ok and current['activated_at'] != event['rule_activated_at'])
                        or (not earlier_ok and actual_time < current['activated_at'])):
                    self.finish(event['id'], 'skipped', 'The automation was paused before sending.')
                    return True
                if event['require_follow']:
                    process_follow(self, event, account, rule, token)
                    return True
                event['_send_started'] = True
                message_id = self.meta.send(account['id'], event['comment_id'], event['message'], token,
                                            immediate=immediate)
                detail = 'Instagram accepted this reply. This does not confirm it was read or delivered to the inbox.'
            else:
                if not demo_mode.enforce(self, event['id']):
                    return True
                if event['source'] == 'dm_share':
                    dm_shares.process(self, event, account, None)
                    return True
                if event['require_follow']:
                    process_follow(self, event, account, rule, None)
                    return True
                message_id = 'sandbox-' + event['id']
                detail = 'Sandbox reply completed. No Instagram message was sent.'
            self.finish(event['id'], 'accepted', detail, message_id=message_id, accepted_at=time.time())
        except MetaError as exc:
            status = exc.kind
            attempts = event['attempts'] + 1
            if exc.rate_limited:
                deadline = self.defer_limit(exc)
                self.finish(event['id'], 'retry', str(exc), next_attempt_at=deadline, attempts=event['attempts'])
            elif status == 'retry' and attempts >= 6:
                self.finish(event['id'], 'failed', 'Retries were exhausted. Last error: ' + str(exc))
            elif status == 'retry':
                self.finish(event['id'], 'retry', str(exc), next_attempt_at=time.time() + max(exc.retry_after, min(900, 15 * 2 ** attempts)))
            else:
                self.finish(event['id'], status, str(exc))
                if status == 'blocked':
                    self.store.execute("UPDATE account SET status='needs_attention',detail=?,checked_at=? WHERE singleton=1", (str(exc), time.time()))
        except Exception as exc:
            # A lookup or local database failure cannot have sent a message. Keep
            # the duplicate protection for any failure once a send was invoked.
            sending_started = bool(event.get('_send_started'))
            diagnostic = {'at': time.time(), 'event_id': event['id'],
                          'phase': 'send_or_confirmation' if sending_started else 'before_send',
                          'error_type': type(exc).__name__}
            if isinstance(exc, sqlite3.Error):
                diagnostic['sqlite_code'] = getattr(exc, 'sqlite_errorcode', None)
                diagnostic['sqlite_name'] = getattr(exc, 'sqlite_errorname', None)
            try:
                # Never persist raw exception text, which may contain request data.
                self.store.set_setting('last_send_internal_error', diagnostic)
            except Exception:
                pass
            if sending_started:
                self.finish(event['id'], 'unknown', 'The result could not be confirmed. Check the conversation before resolving this reply.')
                self.store.set_setting('worker_error', 'An unexpected send error needs review in Activity.')
            elif event['attempts'] + 1 >= 6:
                self.finish(event['id'], 'failed', 'Internal errors before sending exhausted the retries. No message was submitted in these attempts.')
            else:
                self.finish(event['id'], 'retry', 'An internal error occurred before sending. No message was submitted. A retry is scheduled.',
                            next_attempt_at=time.time() + max(60, min(900, 15 * 2 ** (event['attempts'] + 1))))
        return True

    def check_connection(self, *, scheduled=False):
        if self.cooling_down('account subscriptions'):
            return
        now = time.time()
        if scheduled and now - self.store.get_setting('last_connection_check_at', 0) < 1800:
            return
        account = self.store.one('SELECT * FROM account WHERE singleton=1')
        if not account:
            return
        self.store.set_setting('last_connection_check_at', now)
        if not self.config.live:
            self.store.execute('UPDATE account SET checked_at=? WHERE singleton=1', (time.time(),))
            return
        try:
            if account.get('expires_at') and account['expires_at'] <= time.time():
                raise MetaError('The connection expired. Reconnect Instagram.', 'blocked')
            fields = self.meta.health(account['id'], self.meta.decrypt(account['token'])) or []
            self.store.set_setting('follow_account_ready', all(field in fields for field in ('messages', 'messaging_postbacks')))
            # A healthy lookup does not prove a previously denied sending permission was restored.
            self.store.execute('UPDATE account SET checked_at=? WHERE singleton=1', (time.time(),))
            self.store.set_setting('health_warning', None)
        except MetaError as exc:
            if exc.rate_limited:
                self.defer_limit(exc)
                return
            if exc.kind == 'blocked':
                self.store.execute("UPDATE account SET status='needs_attention',detail=?,checked_at=? WHERE singleton=1", (str(exc), time.time()))
            self.store.set_setting('health_warning', str(exc))
        try:
            self.store.set_setting('follow_app_ready', self.meta.follow_app_ready())
        except MetaError as exc:
            if exc.rate_limited:
                self.defer_limit(exc)
            else:
                self.store.set_setting('follow_app_ready', False)
                self.store.set_setting('health_warning', str(exc))

    def reconcile(self):
        from .comment_recovery import reconcile
        reconcile(self)

    def heartbeat(self):
        now = time.time()
        # Keep long operations observable without four identical writes per loop.
        if now < self.last_heartbeat_written or now - self.last_heartbeat_written >= 5:
            self.store.set_setting('worker_heartbeat', now)
            self.last_heartbeat_written = now

    def record_loop_error(self, key, message):
        self.loop_error = message
        try:
            self.store.set_setting(key, message)
        except Exception:
            # A full or unavailable disk can also prevent recording the error.
            # Keep the worker alive so it can recover when storage returns.
            pass

    def schedule_scan(self, delay):
        with self.scan_lock:
            self.next_follow_scan = min(self.next_follow_scan or float('inf'), time.time() + delay)

    def service_follow_actions(self):
        """Only the foreground worker performs sends. Recovery never joins it inline."""
        if not self.config.live or self.stopped.is_set():
            return
        if self.follow_pending.is_set():
            self.process_one()
            self.heartbeat()
            return
        if time.time() < self.next_follow_scan and not self.follow_lookup.is_set():
            return
        if self.cooling_down('conversation list'):
            return
        # Text hints can expedite a scan, but repeated hints/cards cannot create
        # an unbounded polling loop. Verified taps were handled above.
        last = self.store.get_setting('last_follow_scan_at', 0)
        if time.time() < last + rate_limits.recovery_hint_interval(self.store):
            return
        with self.scan_lock:
            if self.stopped.is_set() or (self.scan_thread and self.scan_thread.is_alive()):
                return
            self.follow_lookup.clear()
            self.store.set_setting('last_follow_scan_at', time.time())
            # The scan shortens this when it finds recent cards. Setting the
            # idle deadline first lets a new opening arriving during I/O keep
            # its earlier deadline instead of being overwritten by the scan.
            self.next_follow_scan = time.time() + rate_limits.recovery_interval(self.store, idle=True)
            if self.scheduler:
                self.scan_thread = self.scheduler.add('scans', self._scan_inbox)
            else:
                self.scan_thread = threading.Thread(target=self._scan_inbox, name='replylane-inbox', daemon=True)
                self.scan_thread.start()

    def _scan_inbox(self):
        try:
            if follow_recovery.recover(self):
                self.follow_pending.set()
                self.wake.set()
            self.store.set_setting('follow_recovery_warning', None)
        except MetaError as exc:
            try:
                if exc.rate_limited:
                    self.defer_limit(exc)
                self.store.set_setting('follow_recovery_warning', str(exc))
            except (OSError, sqlite3.Error):
                pass
        except Exception:
            # Isolate recovery failures without logging private API response data.
            try:
                self.store.set_setting('follow_recovery_warning', 'The backup inbox check failed. It will run again automatically.')
            except (OSError, sqlite3.Error):
                pass

    def perform_reconcile(self):
        self.last_reconcile = time.time()
        self.store.set_setting('last_reconcile_attempt_at', self.last_reconcile)
        self.check_connection(scheduled=True)
        self.heartbeat()
        self.reconcile()
        self.store.execute('DELETE FROM attempts WHERE attempted_at<?', (time.time() - 86400,))

    def scheduled_reconcile(self):
        if self.stopped.is_set():
            return None
        if not self.operation_lock.acquire(blocking=False):
            return 1
        try:
            if not self.stopped.is_set():
                self.perform_reconcile()
        except MetaError as exc:
            if exc.rate_limited:
                self.defer_limit(exc)
            else:
                self.record_loop_error('reconcile_warning', str(exc))
        except Exception:
            self.record_loop_error('worker_error', 'The background reconciliation needs attention.')
        finally:
            self.operation_lock.release()
        return None

    def iteration(self):
        loop_failure = 'The background worker encountered an error. Check the connection and server configuration.'
        self.wake.clear()
        try:
            self.heartbeat()
            self.service_follow_actions()
            worked = self.process_incoming_dm()
            self.heartbeat()
            worked = self.process_one() or worked
            self.heartbeat()
            if self.follow_pending.is_set() or self.follow_lookup.is_set():
                self.service_follow_actions()
            worked = self.process_public_reply() or worked
            worked = demo_mode.process_receipt(self) or worked
            self.heartbeat()
            self.service_follow_actions()
            interval = rate_limits.reconciliation_interval(self.store, self.config.reconcile_interval)
            if not worked and not self.cooling_down('comments') and time.time() - self.last_reconcile > interval:
                if self.scheduler:
                    if not self.reconcile_job or not self.reconcile_job.is_alive():
                        self.reconcile_job = self.scheduler.add('scans', self.scheduled_reconcile)
                else:
                    self.perform_reconcile()
            if self.loop_error and self.store.get_setting('worker_error') == loop_failure:
                self.store.set_setting('worker_error', None)
            self.loop_error = None
            return worked
        except MetaError as exc:
            if exc.rate_limited:
                try:
                    self.defer_limit(exc)
                except Exception:
                    self.record_loop_error('worker_error', loop_failure)
            else:
                self.record_loop_error('reconcile_warning', str(exc))
        except Exception:
            self.record_loop_error('worker_error', loop_failure)
        return False

    def scheduled_tick(self):
        if self.stopped.is_set():
            return None
        worked = self.iteration()
        if worked:
            self.scheduled_idle = 1
            return 0
        delay = 5 if self.loop_error else self.scheduled_idle
        self.scheduled_idle = min(15, self.scheduled_idle * 2)
        return delay

    def run(self):
        idle_wait = 1
        while not self.stopped.is_set():
            if self.iteration():
                idle_wait = 1
                continue
            notified = self.wake.wait(5 if self.loop_error else idle_wait)
            idle_wait = 1 if notified else min(5, idle_wait * 2)

    def start(self, scheduler=None):
        if self.config.live and self.store.get_setting('follow_recovery_since') is None:
            self.store.set_setting('follow_recovery_since', time.time())
        self.scheduler = scheduler
        if scheduler:
            from .scheduler import WakeEvent
            self.scheduled_idle = 1
            self.thread = scheduler.add('replies', self.scheduled_tick)
            self.wake = WakeEvent(self.thread.wake)
        else:
            self.thread = threading.Thread(target=self.run, name='replylane-worker', daemon=True)
            self.thread.start()

    def stop(self):
        self.stopped.set()
        self.wake.set()
        if self.scheduler:
            for job in (self.thread, self.scan_thread, self.reconcile_job):
                if job:
                    job.cancel()
        if self.thread:
            self.thread.join(timeout=2)
        if self.scan_thread:
            self.scan_thread.join(timeout=2)
