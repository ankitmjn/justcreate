"""Opted in device notifications. Business state remains the source of truth."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlencode, urlparse

import requests
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import Blueprint, jsonify, request, session
from pywebpush import WebPushException, webpush

from .business import now_local


SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, subscription TEXT NOT NULL,
 brand INTEGER NOT NULL, payment INTEGER NOT NULL,
 brand_since REAL NOT NULL, updated REAL NOT NULL, last_test REAL NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS push_owner ON devices(owner);
CREATE TABLE IF NOT EXISTS deliveries(
 device TEXT NOT NULL, owner TEXT NOT NULL, event TEXT NOT NULL,
 status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt REAL NOT NULL DEFAULT 0, updated REAL NOT NULL,
 PRIMARY KEY(device,owner,event));
'''


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode()


def subscription_data(value):
    if not isinstance(value, dict):
        raise ValueError('Choose this device to manage notifications.')
    endpoint, keys = value.get('endpoint'), value.get('keys')
    if not isinstance(endpoint, str) or len(endpoint) > 4096 or not isinstance(keys, dict):
        raise ValueError('This device subscription is invalid. Enable notifications again.')
    parsed = urlparse(endpoint)
    # Never let a submitted URL turn the notification sender into an HTTP proxy.
    host = parsed.hostname or ''
    allowed = host in ('fcm.googleapis.com', 'updates.push.services.mozilla.com', 'web.push.apple.com')
    allowed = allowed or host.endswith('.push.services.mozilla.com') or host.endswith('.notify.windows.com')
    if (not allowed or parsed.scheme != 'https' or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment or not parsed.path
            or any(ord(char) < 33 for char in endpoint)):
        raise ValueError('This browser push service is not supported. Use Safari, Chrome, Firefox or Edge.')
    cleaned = {}
    for name, length in [('p256dh', 65), ('auth', 16)]:
        encoded = keys.get(name, '')
        if not isinstance(encoded, str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}={0,2}', encoded):
            raise ValueError('This device subscription is invalid. Enable notifications again.')
        try:
            decoded = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
            if len(decoded) != length:
                raise ValueError()
            if name == 'p256dh':
                ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded)
        except ValueError:
            raise ValueError('This device subscription is invalid. Enable notifications again.') from None
        cleaned[name] = b64(decoded)
    return dict(endpoint=endpoint, keys=cleaned)


class NoRedirectSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs['allow_redirects'] = False
        return super().request(*args, **kwargs)


class PushHub:
    """One origin, one VAPID key, and one current workspace per device endpoint."""
    def __init__(self, config):
        self.config, self.lock = config, threading.RLock()
        self.path = config.data_dir / 'push.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(config.secret.encode()).digest()))
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT value FROM settings WHERE key='vapid'").fetchone()
            if not row:
                key = ec.generate_private_key(ec.SECP256R1())
                private = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption())
                value = self.cipher.encrypt(base64.urlsafe_b64encode(private)).decode()
                db.execute("INSERT INTO settings VALUES ('vapid', ?)", (value,))
            else:
                private = base64.urlsafe_b64decode(self.cipher.decrypt(row['value'].encode()))
                key = serialization.load_der_private_key(private, password=None)
            # A crash after an HTTP call cannot safely be assumed to have failed.
            db.execute("UPDATE deliveries SET status='unknown' WHERE status='sending'")
        self.private_key = b64(private)
        self.public_key = b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                                          serialization.PublicFormat.UncompressedPoint))
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def devices(self, owner):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM devices WHERE owner=? AND (brand=1 OR payment=1)', (owner,))]

    def disable(self, device, owner):
        with self.lock, self.connect() as db:
            db.execute('UPDATE devices SET brand=0,payment=0 WHERE id=? AND owner=?', (device, owner))

    def inspect(self, owner, subscription):
        ident = hashlib.sha256(subscription['endpoint'].encode()).hexdigest()
        with self.lock, self.connect() as db:
            row = db.execute('SELECT * FROM devices WHERE id=?', (ident,)).fetchone()
            if row and row['owner'] != owner:
                # A browser changing accounts revokes its former workspace. It
                # must explicitly opt in before the new workspace can send.
                if json.loads(self.cipher.decrypt(row['subscription'].encode())) == subscription:
                    db.execute('UPDATE devices SET brand=0,payment=0 WHERE id=?', (ident,))
                return ident, None
            return ident, dict(row) if row else None

    def subscribe(self, owner, subscription, brand, payment):
        ident = hashlib.sha256(subscription['endpoint'].encode()).hexdigest()
        now = time.time()
        with self.lock, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM devices WHERE id=?', (ident,)).fetchone()
            if not row and db.execute('SELECT COUNT(*) FROM devices WHERE owner=?', (owner,)).fetchone()[0] >= 30:
                raise ValueError('This workspace has reached its device limit. Contact the operator.')
            since = row['brand_since'] if row and row['owner'] == owner and row['brand'] and brand else now
            encrypted = self.cipher.encrypt(json.dumps(subscription).encode()).decode()
            db.execute('''INSERT INTO devices(id,owner,subscription,brand,payment,brand_since,updated)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET owner=excluded.owner,
                subscription=excluded.subscription,brand=excluded.brand,payment=excluded.payment,
                brand_since=excluded.brand_since,updated=excluded.updated,error='' ''',
                (ident, owner, encrypted, int(brand), int(payment), since, now))
        return ident

    def send(self, owner, device, event, kind, payload, *, test=False):
        # This lock also guards account switching and revocation. No delivery
        # waiting for the lock can send using an old workspace's subscription.
        with self.lock:
            now = time.time()
            with self.connect() as db:
                row = db.execute('SELECT * FROM devices WHERE id=? AND owner=?', (device, owner)).fetchone()
                if not row or not (row['brand'] or row['payment']) or (not test and not row[kind]):
                    return 'disabled'
                if test and row['last_test'] > now - 60:
                    raise ValueError('Wait a minute before sending another test notification.')
                previous = db.execute('SELECT * FROM deliveries WHERE device=? AND owner=? AND event=?',
                                      (device, owner, event)).fetchone()
                if previous and (previous['status'] != 'retry' or previous['next_attempt'] > now):
                    return previous['status']
                attempts = (previous['attempts'] if previous else 0) + 1
                db.execute('''INSERT INTO deliveries VALUES (?,?,?,'sending',?,0,?)
                    ON CONFLICT(device,owner,event) DO UPDATE SET status='sending',attempts=excluded.attempts,updated=excluded.updated''',
                    (device, owner, event, attempts, now))
                if test:
                    db.execute('UPDATE devices SET last_test=? WHERE id=?', (now, device))
            status, delay, error = 'accepted', 0, ''
            try:
                with NoRedirectSession() as http:
                    result = webpush(subscription_info=json.loads(self.cipher.decrypt(row['subscription'].encode())),
                                     data=json.dumps(payload), vapid_private_key=self.private_key,
                                     vapid_claims={'sub': self.config.push_subject},
                                     ttl=300, timeout=10, requests_session=http)
                if not 200 <= result.status_code < 300:
                    raise WebPushException('Push service rejected the request.', response=result)
            except WebPushException as exc:
                code = exc.response.status_code if exc.response is not None else None
                if code in (404, 410):
                    status, error = 'expired', 'This device subscription expired. Enable notifications again.'
                elif code == 429 or (code is not None and code >= 500):
                    status = 'retry' if attempts < 4 else 'failed'
                    delay = min(3600, 60 * 2 ** attempts)
                    retry_after = exc.response.headers.get('Retry-After', '')
                    if retry_after.isdigit():
                        delay = max(delay, min(86400, int(retry_after)))
                    error = 'The push service is temporarily unavailable.'
                else:
                    status, error = 'failed', 'Notifications could not be sent. Try enabling this device again.'
            except requests.RequestException:
                status, error = 'unknown', 'The push service did not confirm the notification.'
            except Exception:
                status, error = 'failed', 'Notifications could not be sent. Try enabling this device again.'
            with self.connect() as db:
                db.execute('UPDATE deliveries SET status=?,next_attempt=?,updated=? WHERE device=? AND owner=? AND event=?',
                           (status, now + delay, now, device, owner, event))
                db.execute('UPDATE devices SET error=? WHERE id=? AND owner=?', (error, device, owner))
                if status == 'expired':
                    db.execute('UPDATE devices SET brand=0,payment=0 WHERE id=?', (device,))
            return status


class PushService:
    def __init__(self, hub, owner, brands, business, config):
        self.hub, self.owner, self.brands, self.business, self.config = hub, owner, brands, business, config
        self.thread = None
        self.error = ''

    @property
    def available(self):
        return self.config.live and self.config.base_url.startswith('https://')

    def payload(self, event, title, body, target=None):
        query = dict(push_workspace=self.owner, **(target or {}))
        return dict(title=title, body=body, tag=hashlib.sha256((self.owner + event).encode()).hexdigest()[:32],
                    url='/?' + urlencode(query), timestamp=int(time.time() * 1000), expires=int(time.time()) + 300)

    def scan(self):
        if not self.available:
            return
        devices = self.hub.devices(self.owner)
        if not devices:
            return
        now = time.time()
        # Only newly captured, recognised enquiries. Imported notes and historical
        # inbox sync are not new enquiries. Later classification remains eligible.
        since = max(now - 86400, min(d['brand_since'] for d in devices))
        enquiries = self.brands.store.all('''SELECT d.id,d.created_at,m.id AS message_id
            FROM deals d JOIN messages m ON m.deal_id=d.id
            WHERE d.created_at>? AND m.happened_at>? AND d.dismissed_at=0
              AND d.stage='new' AND d.channel IN ('instagram','email','whatsapp')
              AND NOT EXISTS (SELECT 1 FROM outbox WHERE deal_id=d.id)
              AND m.rowid=(SELECT MIN(rowid) FROM messages WHERE deal_id=d.id)
            ORDER BY d.created_at''', (since, since))
        payments = [note for note in self.business.notifications() if note['kind'] == 'payment' and not note['read']]
        # Payment alerts arrive during the existing workspace digest hour, India
        # time. Brand enquiries are immediate and use the device's Focus settings.
        payment_hour = self.business.preferences()['hour']
        for device in devices:
            if self.brands.stop_event.is_set():
                break
            if device['brand']:
                for enquiry in enquiries:
                    if self.brands.stop_event.is_set():
                        return
                    if enquiry['created_at'] <= device['brand_since']:
                        continue
                    event = 'brand:' + enquiry['id']
                    self.hub.send(self.owner, device['id'], event, 'brand', self.payload(event,
                        'New brand enquiry', 'A brand enquiry is ready to review in JustCreate.', {'push_deal': enquiry['id']}))
            if device['payment'] and now_local().hour >= payment_hour:
                for note in payments:
                    if self.brands.stop_event.is_set():
                        return
                    # Recheck immediately before claiming a delivery, including
                    # invoices paid or snoozed since this scan began.
                    fresh = next((n for n in self.business.notifications() if n['id'] == note['id'] and not n['read']), None)
                    if not fresh:
                        continue
                    event = 'payment:' + note['id']
                    target = {'push_invoice': note['invoice_id']} if note['invoice_id'] else {'push_deal': note['deal_id']} if note['deal_id'] else {'push_view': 'reminders'}
                    title = {'upcoming': 'Payment coming up', 'today': 'Payment due today', 'overdue': 'Payment overdue'}[note['phase']]
                    self.hub.send(self.owner, device['id'], event, 'payment', self.payload(event, title,
                        'Open JustCreate to review your current payment reminders.', target))

    def scheduled_tick(self):
        if self.brands.stop_event.is_set():
            return None
        try:
            self.scan()
            self.error = ''
        except Exception:
            self.error = 'Notification checks are temporarily unavailable.'
        return 30

    def start(self, scheduler=None):
        if scheduler:
            self.thread = scheduler.add('maintenance', self.scheduled_tick)
            return
        def run():
            while not self.brands.stop_event.is_set():
                try:
                    self.scan()
                    self.error = ''
                except Exception:
                    self.error = 'Notification checks are temporarily unavailable.'
                self.brands.stop_event.wait(30)
        self.thread = threading.Thread(target=run, name='justcreate-push', daemon=True)
        self.thread.start()


def register_push(app, brands, business, config, hub=None, owner='owner'):
    service = PushService(hub or PushHub(config), owner, brands, business, config)
    app.extensions['push'] = service
    bp = Blueprint('push', __name__, url_prefix='/api/push')

    def state(device=None):
        return dict(available=service.available, public_key=service.hub.public_key, workspace=owner,
                    enabled=bool(device and (device['brand'] or device['payment'])),
                    brand_enquiries=bool(device and device['brand']), payment_reminders=bool(device and device['payment']),
                    payment_hour=business.preferences()['hour'], timezone='Asia/Kolkata',
                    error=(device or {}).get('error', '') or service.error)

    @bp.get('')
    def status():
        return jsonify(state())

    @bp.post('/device')
    def device():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError('Choose your notification settings.')
        action = data.get('action')
        if action not in ('inspect', 'subscribe', 'unsubscribe', 'test'):
            raise ValueError('Choose a notification action.')
        subscription = subscription_data(data.get('subscription'))
        ident, current = service.hub.inspect(owner, subscription)
        if action == 'subscribe':
            if not service.available:
                return jsonify(error='Notifications are available in your live HTTPS workspace.'), 409
            if any(type(data.get(key)) is not bool for key in ('brand_enquiries', 'payment_reminders')):
                raise ValueError('Choose which notifications to receive.')
            service.hub.subscribe(owner, subscription, data['brand_enquiries'], data['payment_reminders'])
        elif action == 'unsubscribe':
            service.hub.disable(ident, owner)
        elif action == 'test':
            if not service.available or not current or not (current['brand'] or current['payment']):
                raise ValueError('Enable notifications on this device first.')
            event = 'test:' + str(time.time_ns())
            result = service.hub.send(owner, ident, event, 'brand', service.payload(event,
                'JustCreate notifications are ready', 'Brand enquiries and payment reminders will appear here.',
                {'push_view': 'notifications'}), test=True)
            return jsonify(status=result, ok=result == 'accepted')
        ident, current = service.hub.inspect(owner, subscription)
        if current:
            session['push_device'] = ident
        return jsonify(state(current))

    app.register_blueprint(bp)
    return service
